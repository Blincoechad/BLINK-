"""
Local WebSocket server for the orb and HUD — bound to 127.0.0.1 only.

Server -> UI messages: {"type": <event>, ...data}
    state, mic_level, voice_level, transcript, status, alert, confirm_request, ui_command, snapshot

UI -> server messages:
    {"type": "text", "text": "..."}     typed request from the HUD
    {"type": "ptt"}                     push-to-talk (orb click / ⌥ Space in Electron)
    {"type": "mute", "muted": true}     microphone mute toggle
    {"type": "stop"}                    stop speaking / cancel (same as "stand down")
    {"type": "snapshot"}                ask for a full status refresh
    {"type": "quit"}                    shut BLINK down
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from typing import TYPE_CHECKING

from blink.config import settings
from blink.events import bus
from blink.state import machine

if TYPE_CHECKING:
    from blink.main import Blink

log = logging.getLogger("blink.server")

FORWARDED = ("state", "mic_level", "voice_level", "transcript", "status", "alert", "confirm_request", "ui_command",
             "control_highlight")
STATUS_EVERY_S = 60


class UIServer:
    def __init__(self, app: "Blink", host: str = "127.0.0.1", port: int | None = None) -> None:
        self.app = app
        self.host = host           # never 0.0.0.0: the UI is local-only
        self.port = port or settings.ws_port
        self.clients: set = set()
        self.transcript: deque = deque(maxlen=60)
        self._stop: asyncio.Event | None = None
        self._status_cache: dict = {}
        for ev in FORWARDED:
            bus.on(ev, self._on_event)

    # ------------------------------------------------------------------ outgoing
    def _on_event(self, event: str, data: dict) -> None:
        if event == "transcript" and data.get("text"):
            self.transcript.append({**data, "ts": time.time()})
        if event == "status":
            self._status_cache.setdefault(data.get("panel", "misc"), {}).update(data)
        self.broadcast({"type": event, **data})

    def broadcast(self, msg: dict) -> None:
        if not self.clients:
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        loop = getattr(self, "_loop", None)
        if loop is not None and running is not loop:
            # From a worker thread (a screen-control job's highlight or Esc pause): hand it to the server's loop.
            if loop.is_running():
                loop.call_soon_threadsafe(self.broadcast, msg)
            return
        payload = json.dumps(msg, default=str)
        for ws in list(self.clients):
            asyncio.ensure_future(self._send(ws, payload))

    async def _send(self, ws, payload: str) -> None:
        try:
            await ws.send(payload)
        except Exception:
            self.clients.discard(ws)

    async def snapshot(self) -> dict:
        """Everything the HUD panels show."""
        a = self.app
        ctx = a.agent.context
        weather = await ctx.fetch_weather()
        events = await ctx.fetch_calendar()
        next_event = None
        if events:
            from datetime import datetime
            now = datetime.now(ctx.tz).strftime("%H:%M")
            upcoming = [e for e in events if not e.get("all_day") and (e.get("start_iso") or "")[11:16] >= now]
            next_event = (upcoming or [None])[0]
        unread = None
        try:
            from blink.tools.google import gmail_ready, list_unread_sync
            if gmail_ready():
                unread = len(await asyncio.to_thread(list_unread_sync, 25, True))
        except Exception as e:
            log.debug("unread count failed: %s", e)
        voice = a.voice.status if a.voice else {}
        return {
            "type": "snapshot",
            "state": machine.state.value, "muted": machine.muted,
            "user": settings.user_name, "location": settings.location,
            "weather": weather, "next_event": next_event, "events_today": events,
            "calendar_problem": getattr(ctx, "calendar_problem", ""),
            "unread_important": unread,
            "cost": a.tracker.summary(),
            "brains": a.agent.router.status(), "brain_mode": settings.brain,
            "last_provider": a.agent.router.last_provider,
            "voice": voice, "alerts_held": a.alerts_held,
            "missing": settings.missing_report(),
            "transcript": list(self.transcript),
            "latency": a.tracker.recent_latency(5),
        }

    # ------------------------------------------------------------------ incoming
    async def _handle(self, ws) -> None:
        try:
            # Snapshot first, then subscribe, so the UI always starts from a full picture.
            await ws.send(json.dumps(await self.snapshot(), default=str))
            self.clients.add(ws)
            log.info("UI connected (%d clients)", len(self.clients))
            async for raw in ws:
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                await self._command(ws, msg)
        except Exception as e:
            log.debug("client closed: %s", e)
        finally:
            self.clients.discard(ws)

    async def _command(self, ws, msg: dict) -> None:
        t = msg.get("type")
        voice = self.app.voice
        if t == "text" and msg.get("text", "").strip():
            if voice:
                asyncio.create_task(voice.handle_text(msg["text"].strip()))
        elif t == "ptt" and voice:
            if voice.mic_ok:
                voice.trigger_listen()
            else:
                self.broadcast({"type": "alert", "level": "warn", "text": "Microphone unavailable — type in the HUD instead."})
        elif t == "mute" and voice:
            voice.set_muted(bool(msg.get("muted")))
        elif t == "stop":
            # Ends a screen job even with voice off (typed-only mode).
            from blink.control import session as control
            control.stop_current("you pressed stop")
            job = control.current()
            if job is not None and job.state == "paused":
                asyncio.create_task(control.cancel_current("you pressed stop"))
            if voice:
                voice.speaker.stop()
            self.app.agent.cancel()
            self.app.agent.pending = None
            machine.set("idle")
        elif t == "esc":
            from blink.control.stop import escape_from_ui
            escape_from_ui()            # stops a screen-control job if one is running
        elif t == "snapshot":
            await ws.send(json.dumps(await self.snapshot(), default=str))
        elif t == "quit":
            log.info("quit requested from UI")
            if self._stop:
                self._stop.set()

    # ------------------------------------------------------------------ lifecycle
    async def run(self, stop: asyncio.Event) -> None:
        import websockets
        self._stop = stop
        self._loop = asyncio.get_running_loop()
        async with websockets.serve(self._handle, self.host, self.port, max_size=2**20):
            log.info("UI server on ws://%s:%d", self.host, self.port)
            ticker = asyncio.create_task(self._periodic(stop))
            await stop.wait()
            ticker.cancel()

    async def _periodic(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            await asyncio.sleep(STATUS_EVERY_S)
            if self.clients:
                try:
                    self.broadcast(await self.snapshot())
                except Exception as e:
                    log.debug("snapshot failed: %s", e)
