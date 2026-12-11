"""
A tiny in-process event bus.

Any part of BLINK can `bus.emit("state", {...})`; the WebSocket server (and tests)
subscribe and forward events to the UI. Listeners may be sync or async functions.
Event names used by the UI: state, mic_level, voice_level, transcript, status,
alert, confirm_request.
"""
from __future__ import annotations

import asyncio
import inspect
import logging
from collections import defaultdict
from typing import Any, Callable

log = logging.getLogger("blink.events")

Listener = Callable[[str, dict[str, Any]], Any]


class EventBus:
    def __init__(self) -> None:
        self._listeners: dict[str, list[Listener]] = defaultdict(list)

    def on(self, event: str, fn: Listener) -> None:
        """Subscribe to one event name, or '*' for everything."""
        self._listeners[event].append(fn)

    def off(self, event: str, fn: Listener) -> None:
        if fn in self._listeners.get(event, []):
            self._listeners[event].remove(fn)

    def emit(self, event: str, data: dict[str, Any] | None = None) -> None:
        """Fire-and-forget. Safe to call from sync code or from other threads."""
        data = data or {}
        for fn in list(self._listeners.get(event, [])) + list(self._listeners.get("*", [])):
            try:
                result = fn(event, data)
                if inspect.isawaitable(result):
                    try:
                        loop = asyncio.get_running_loop()
                        loop.create_task(result)
                    except RuntimeError:
                        # Called from a non-async thread: hand it to the main loop if we know it.
                        if _main_loop and _main_loop.is_running():
                            asyncio.run_coroutine_threadsafe(result, _main_loop)
                        else:
                            result.close()
            except Exception:  # a broken listener must never break BLINK
                log.exception("event listener failed for %s", event)


_main_loop: asyncio.AbstractEventLoop | None = None


def set_main_loop(loop: asyncio.AbstractEventLoop) -> None:
    global _main_loop
    _main_loop = loop


bus = EventBus()
