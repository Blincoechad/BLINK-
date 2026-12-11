"""Fake brain providers for tests."""
from __future__ import annotations

from blink.brain.base import BrainEvent, BrainProvider, ProviderError, QuotaExceeded


class ScriptedProvider(BrainProvider):
    """Replays a list of turns. Each turn is a list of BrainEvents (or an exception to raise)."""

    def __init__(self, name: str, turns: list, available: bool = True) -> None:
        self.name = name
        self.turns = list(turns)
        self._available = available
        self.calls: list[dict] = []

    def available(self) -> bool:
        return self._available

    async def stream(self, system, messages, tools=None, fast=False):
        self.calls.append({"system": system, "messages": [dict(m) for m in messages], "tools": tools, "fast": fast})
        turn = self.turns.pop(0) if self.turns else [BrainEvent("text", text="Very good, sir."), BrainEvent("done")]
        if isinstance(turn, Exception):
            raise turn
        for ev in turn:
            yield ev


def text_turn(text: str) -> list:
    return [BrainEvent("text", text=t + " ") for t in text.split(" ")] + [BrainEvent("done")]


def tool_turn(name: str, args: dict, call_id: str = "call_1") -> list:
    return [BrainEvent("tool_call", tool_call={"id": call_id, "name": name, "arguments": args}), BrainEvent("done")]


__all__ = ["ScriptedProvider", "text_turn", "tool_turn", "QuotaExceeded", "ProviderError"]
