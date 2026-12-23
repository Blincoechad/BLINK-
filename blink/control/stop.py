"""
Screen control: stopping a job. Any of these ends it within half a second:

  - "stand down" (the voice layer calls stop())
  - Esc: the orb registers Esc as a global shortcut only while a job runs and tells us
    (escape_pressed); BLINK's own Esc presses are excluded by pausing that shortcut around them
  - Chad moving the mouse: a background thread checks the cursor every 0.1 s against where
    BLINK last put it. Our own moves are announced first, so they never count. Works without the orb.

`check()` raises Stopped; the controller calls it before every step, and stop callbacks
(Phase 3: kill the claude process) run the moment a stop happens, from any thread.
"""
from __future__ import annotations

import logging
import math
import threading
import time
from contextlib import contextmanager
from typing import Callable

log = logging.getLogger("blink.control.stop")


class Stopped(Exception):
    """The job was stopped by Chad (or a limit). str() is the spoken reason."""


class StopMonitor:
    def __init__(self, mouse_position: Callable[[], tuple[float, float] | None], poll: float = 0.1,
                 tolerance: float = 6.0, settle: float = 0.25, clock: Callable[[], float] = time.monotonic,
                 set_escape_watch: Callable[[bool], None] | None = None) -> None:
        self._mouse = mouse_position
        self.poll, self.tolerance, self.settle, self.clock = poll, tolerance, settle, clock
        self._set_escape_watch = set_escape_watch
        self._lock = threading.Lock()
        self._expected: tuple[float, float] | None = None
        self._own_move_until = 0.0
        self._own_escape_until = 0.0
        self._reason = ""
        self._callbacks: list[Callable[[str], None]] = []
        self._thread: threading.Thread | None = None
        self._running = threading.Event()

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        self._expected = self._safe_mouse()
        self._running.set()
        if self._set_escape_watch:
            self._safe_escape_watch(True)
        self._thread = threading.Thread(target=self._watch, name="blink-stop-monitor", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._running.clear()
        if self._set_escape_watch:
            self._safe_escape_watch(False)
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=1)

    def on_stop(self, fn: Callable[[str], None]) -> None:
        self._callbacks.append(fn)

    # ------------------------------------------------------------------ stopping
    def stop(self, reason: str) -> None:
        with self._lock:
            if self._reason:
                return
            self._reason = reason
        log.info("screen control stopped: %s", reason)
        for fn in list(self._callbacks):
            try:
                fn(reason)
            except Exception:
                log.exception("stop callback failed")

    @property
    def stopped(self) -> bool:
        return bool(self._reason)

    @property
    def reason(self) -> str:
        return self._reason

    def check(self) -> None:
        if self._reason:
            raise Stopped(self._reason)

    # ------------------------------------------------------------------ BLINK's own input
    @contextmanager
    def own_mouse_move(self, x: float, y: float):
        """Wrap every mouse event BLINK posts, so the watcher doesn't mistake it for Chad."""
        with self._lock:
            self._own_move_until = math.inf
        try:
            yield
        finally:
            with self._lock:
                self._expected = (x, y)
                self._own_move_until = self.clock() + self.settle

    @contextmanager
    def own_escape(self):
        """BLINK pressing Esc itself: pause the orb's Esc shortcut and ignore Esc reports meanwhile."""
        with self._lock:
            self._own_escape_until = math.inf
        if self._set_escape_watch:
            self._safe_escape_watch(False)
            time.sleep(0.12)
        try:
            yield
        finally:
            if self._set_escape_watch and self._running.is_set():
                time.sleep(0.05)
                self._safe_escape_watch(True)
            with self._lock:
                self._own_escape_until = self.clock() + 0.3

    def escape_pressed(self) -> None:
        with self._lock:
            ours = self.clock() < self._own_escape_until
        if not ours:
            self.stop("you pressed Escape")

    # ------------------------------------------------------------------ mouse watcher
    def check_mouse(self) -> None:
        """One watcher step (the thread calls this every `poll` seconds; tests call it directly)."""
        with self._lock:
            if self.clock() < self._own_move_until or self._expected is None:
                if self._expected is None:
                    self._expected = self._safe_mouse()
                return
            expected = self._expected
        pos = self._safe_mouse()
        if pos is None:
            return
        if math.dist(pos, expected) > self.tolerance:
            self.stop("you moved the mouse")

    def _watch(self) -> None:
        while self._running.is_set() and not self._reason:
            self.check_mouse()
            time.sleep(self.poll)

    def _safe_mouse(self) -> tuple[float, float] | None:
        try:
            return self._mouse()
        except Exception:
            return None

    def _safe_escape_watch(self, on: bool) -> None:
        try:
            self._set_escape_watch(on)
        except Exception:
            log.debug("couldn't %s the orb's Esc shortcut", "register" if on else "release")


def orb_escape_watch(on: bool) -> None:
    """Ask the orb to (un)register Esc as a global shortcut. No orb running: nothing happens."""
    from blink.events import bus
    bus.emit("ui_command", {"command": "esc_watch_on" if on else "esc_watch_off"})


# The job that's running now, so the UI server can deliver Esc from the orb.
_active: StopMonitor | None = None


def set_active(monitor: StopMonitor | None) -> None:
    global _active
    _active = monitor


def escape_from_ui() -> None:
    if _active is not None:
        _active.escape_pressed()
