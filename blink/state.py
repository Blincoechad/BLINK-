"""
BLINK's top-level state machine: idle | listening | thinking | speaking | controlling | error.

The orb animates from these states, so every change is broadcast on the event bus.
"""
from __future__ import annotations

import enum
import time

from blink.events import EventBus, bus as default_bus


class State(str, enum.Enum):
    IDLE = "idle"
    LISTENING = "listening"
    THINKING = "thinking"
    SPEAKING = "speaking"
    CONTROLLING = "controlling"     # operating apps on his screen (blink/control)
    ERROR = "error"


class StateMachine:
    def __init__(self, bus: EventBus | None = None) -> None:
        self.bus = bus or default_bus
        self.state = State.IDLE
        self.changed_at = time.time()
        self.muted = False

    def set(self, new_state: State | str, detail: str = "") -> None:
        new_state = State(new_state)
        if new_state == self.state and not detail:
            return
        self.state = new_state
        self.changed_at = time.time()
        self.bus.emit("state", {"state": new_state.value, "detail": detail, "muted": self.muted})

    def set_muted(self, muted: bool) -> None:
        self.muted = muted
        self.bus.emit("state", {"state": self.state.value, "detail": "muted" if muted else "unmuted", "muted": muted})

    def error(self, detail: str) -> None:
        """Brief amber flash on the orb; callers return to idle afterwards."""
        self.set(State.ERROR, detail)

    @property
    def idle_seconds(self) -> float:
        return time.time() - self.changed_at if self.state == State.IDLE else 0.0


machine = StateMachine()
