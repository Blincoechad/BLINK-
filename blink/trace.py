"""
Per-turn trace log: blink/logs/turns.jsonl, one JSON line per voice/text turn.

Each line records when each stage happened (ms since the turn started) so slow or broken
stages are easy to spot:

    wake (raw whisper text) -> audio length -> transcript -> provider -> tool calls + results
    -> reply -> first audio

Usage (the pipeline and agent do this; anything else may add marks):

    t = trace.begin("voice")
    trace.mark("wake", raw="Blink, what time is it?")
    ...
    trace.end()          # writes the line

All calls are no-ops when no turn is active or TURN_TRACE=0, so callers never need to check.
"""
from __future__ import annotations

import contextvars
import json
import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger("blink.trace")

MAX_RESULT_CHARS = 300


@dataclass
class TurnTrace:
    source: str
    started: float = field(default_factory=time.time)
    stages: list[dict[str, Any]] = field(default_factory=list)
    fields: dict[str, Any] = field(default_factory=dict)

    def mark(self, stage: str, at: float | None = None, **data: Any) -> None:
        entry = {"stage": stage, "ms": round(((at or time.time()) - self.started) * 1000)}
        entry.update({k: _short(v) for k, v in data.items()})
        self.stages.append(entry)

    def set(self, **data: Any) -> None:
        self.fields.update({k: _short(v) for k, v in data.items()})

    def has(self, stage: str) -> bool:
        return any(s["stage"] == stage for s in self.stages)

    def to_dict(self) -> dict[str, Any]:
        return {"ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(self.started)),
                "source": self.source, **self.fields, "stages": self.stages}


_lock = threading.Lock()
# One active turn per asyncio task: a HUD-typed turn and a spoken one can't mix their stages.
_current_var: contextvars.ContextVar[TurnTrace | None] = contextvars.ContextVar("blink_turn", default=None)
_enabled = True
_path: Path | None = None


def configure(path: Path, enabled: bool = True) -> None:
    global _path, _enabled
    _path, _enabled = path, enabled


def begin(source: str) -> TurnTrace | None:
    """Start a new turn (an unfinished previous one is written first, marked incomplete)."""
    if not _enabled:
        return None
    if _current_var.get() is not None:
        _current_var.get().set(incomplete=True)
        end()
    t = TurnTrace(source)
    _current_var.set(t)
    return t


def current() -> TurnTrace | None:
    return _current_var.get()


def reset() -> None:
    """Drop the active turn without writing it (e.g. a follow-up window that heard nothing)."""
    _current_var.set(None)


def mark(stage: str, at: float | None = None, **data: Any) -> None:
    t = _current_var.get()
    if t is not None:
        t.mark(stage, at=at, **data)


def move(stage: str, at: float) -> None:
    """Correct when a stage happened (he went on talking, so his speech ended later than first thought)."""
    t = _current_var.get()
    for s in t.stages if t is not None else []:
        if s["stage"] == stage:
            s["ms"] = round((at - t.started) * 1000)


def set(**data: Any) -> None:  # noqa: A001 - mirrors TurnTrace.set
    t = _current_var.get()
    if t is not None:
        t.set(**data)


def end() -> dict[str, Any] | None:
    """Finish the active turn and append it to turns.jsonl. Returns what was written."""
    t = _current_var.get()
    _current_var.set(None)
    if t is None:
        return None
    t.set(total_ms=round((time.time() - t.started) * 1000))
    row = t.to_dict()
    if _path is not None:
        try:
            with _lock, open(_path, "a") as f:
                f.write(json.dumps(row, default=str) + "\n")
        except OSError as e:
            log.warning("could not write turn trace: %s", e)
    return row


def _short(v: Any) -> Any:
    if isinstance(v, str) and len(v) > MAX_RESULT_CHARS:
        return v[:MAX_RESULT_CHARS] + "…"
    return v


def read(path: Path) -> list[dict[str, Any]]:
    """Load turns.jsonl (bad lines skipped)."""
    rows = []
    if not path.exists():
        return rows
    for line in path.read_text().splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows
