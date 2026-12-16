"""
"Working today" items from PROGRESS.md that had no automated test (Dec 2026):
⌥ Space push-to-talk, the orb/HUD WebSocket server, and LaunchAgent start-up.
(Wake word, find_and_open, confirm-before-send, Piper, briefing and memory are covered elsewhere.)
"""
import asyncio
import json
import plistlib
import socket
import sys
import types
from pathlib import Path

import pytest

from blink.audio.wakeword import PushToTalk
from blink.config import ROOT, Settings

PLIST = ROOT / "docs" / "com.blink.assistant.plist"


# ----------------------------------------------------------------- ⌥ Space
def test_push_to_talk_default_hotkey_is_option_space():
    assert Settings().push_to_talk_hotkey == "<alt>+<space>"


async def test_push_to_talk_registers_hotkey_and_fires(monkeypatch):
    registered = {}

    class FakeHotKeys:
        def __init__(self, mapping):
            registered.update(mapping)
            self.daemon = False

        def start(self):
            pass

        def stop(self):
            registered.clear()

    fake = types.SimpleNamespace(keyboard=types.SimpleNamespace(GlobalHotKeys=FakeHotKeys))
    monkeypatch.setitem(sys.modules, "pynput", fake)
    monkeypatch.setitem(sys.modules, "pynput.keyboard", fake.keyboard)
    pressed = asyncio.Event()
    ptt = PushToTalk("<alt>+<space>", pressed.set)
    assert ptt.start(asyncio.get_running_loop())
    registered["<alt>+<space>"]()               # pynput calls this from its own thread
    await asyncio.wait_for(pressed.wait(), 1)
    ptt.stop()


def test_electron_registers_option_space_too():
    main_js = (ROOT / "ui" / "electron" / "main.js").read_text()
    assert "'Alt+Space'" in main_js and "globalShortcut.register(HOTKEY" in main_js


# ----------------------------------------------------------------- orb + HUD WebSocket
class _Voice:
    def __init__(self):
        self.mic_ok, self.status, self.texts, self.ptt, self.muted = True, {"mic": "on"}, [], 0, None
        self.speaker = types.SimpleNamespace(stopped=0)
        self.speaker.stop = lambda: setattr(self.speaker, "stopped", self.speaker.stopped + 1)

    async def handle_text(self, text):
        self.texts.append(text)

    def trigger_listen(self):
        self.ptt += 1

    def set_muted(self, m):
        self.muted = m


def _fake_app():
    async def nothing():
        return None

    ctx = types.SimpleNamespace(fetch_weather=nothing, fetch_calendar=nothing, tz=None)
    agent = types.SimpleNamespace(context=ctx, router=types.SimpleNamespace(status=lambda: {}, last_provider=None),
                                  cancel=lambda: None, pending="x")
    tracker = types.SimpleNamespace(summary=lambda: {}, recent_latency=lambda n: [])
    return types.SimpleNamespace(agent=agent, voice=_Voice(), tracker=tracker, alerts_held=False)


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def test_ui_server_snapshot_and_commands():
    import websockets

    from blink.server import UIServer
    app = _fake_app()
    port = _free_port()
    server = UIServer(app, port=port)
    stop = asyncio.Event()
    task = asyncio.create_task(server.run(stop))
    try:
        for _ in range(50):
            try:
                ws = await websockets.connect(f"ws://127.0.0.1:{port}")
                break
            except OSError:
                await asyncio.sleep(0.05)
        async with ws:
            snap = json.loads(await asyncio.wait_for(ws.recv(), 3))
            assert snap["type"] == "snapshot" and "state" in snap and snap["voice"] == {"mic": "on"}
            await ws.send(json.dumps({"type": "text", "text": "what time is it"}))
            await ws.send(json.dumps({"type": "ptt"}))
            await ws.send(json.dumps({"type": "mute", "muted": True}))
            await ws.send(json.dumps({"type": "stop"}))
            await ws.send("not json")                   # ignored, connection stays up
            await ws.send(json.dumps({"type": "snapshot"}))
            assert json.loads(await asyncio.wait_for(ws.recv(), 3))["type"] == "snapshot"
            server.broadcast({"type": "state", "state": "listening"})
            assert json.loads(await asyncio.wait_for(ws.recv(), 3)) == {"type": "state", "state": "listening"}
        v = app.voice
        assert v.texts == ["what time is it"] and v.ptt == 1 and v.muted is True and v.speaker.stopped == 1
        assert app.agent.pending is None
    finally:
        stop.set()
        await asyncio.wait_for(task, 3)


def test_ui_server_is_local_only():
    from blink.server import UIServer
    assert UIServer(_fake_app()).host == "127.0.0.1"


# ----------------------------------------------------------------- LaunchAgent start-up
def test_launch_agent_plist_starts_run_blink_at_login():
    p = plistlib.loads(PLIST.read_bytes())
    assert p["Label"] == "com.blink.assistant"
    assert p["RunAtLoad"] is True
    script = Path(p["ProgramArguments"][-1])
    assert script.name == "run_blink.sh"
    path = p["EnvironmentVariables"]["PATH"]
    assert "/.local/bin" in path and "/usr/bin" in path          # Claude Code + system tools
    assert "launchagent" in p["StandardErrorPath"]


def test_run_blink_script_is_executable():
    script = ROOT / "run_blink.sh"
    assert script.exists() and script.stat().st_mode & 0o111


@pytest.mark.skipif(not (Path.home() / "Library/LaunchAgents/com.blink.assistant.plist").exists(),
                    reason="LaunchAgent not installed on this machine")
def test_installed_launch_agent_matches_repo_copy():
    installed = plistlib.loads((Path.home() / "Library/LaunchAgents/com.blink.assistant.plist").read_bytes())
    repo = plistlib.loads(PLIST.read_bytes())
    for key in ("ProgramArguments", "RunAtLoad", "WorkingDirectory"):
        assert installed[key] == repo[key], key
