"""
Short-term memory: the current conversation.

- Keeps the full history so follow-ups ("do that again", "what about tomorrow?") work.
- When it grows long, the oldest part is summarised (by a cheap LLM call) and dropped.
- After BLINK_CONVERSATION_IDLE_MIN minutes of silence the conversation resets,
  but its summary is kept and shown to the model as background. The reset never waits for an AI:
  a plain summary is used at once, and a better one replaces it when it's ready.
"""
from __future__ import annotations

import asyncio
import time
from typing import Awaitable, Callable

Summarizer = Callable[[str, list[dict]], Awaitable[str]]   # (previous_summary, messages) -> new summary

MAX_MESSAGES = 30
MAX_CHARS = 14000
KEEP_RECENT = 12


class Conversation:
    def __init__(self, idle_minutes: int = 10, summarizer: Summarizer | None = None,
                 max_messages: int = MAX_MESSAGES, max_chars: int = MAX_CHARS) -> None:
        self.idle_seconds = idle_minutes * 60
        self.summarizer = summarizer
        self.max_messages = max_messages
        self.max_chars = max_chars
        self.messages: list[dict] = []
        self.summary: str = ""
        self.summary_private = False      # it covers private messages: keep it away from Groq
        self.last_activity = time.time()
        self._summary_task: asyncio.Task | None = None      # the better summary being written after a reset

    # ------------------------------------------------------------------ basics
    def add(self, message: dict) -> None:
        self.messages.append(message)
        self.last_activity = time.time()

    def add_user(self, text: str) -> None:
        self.add({"role": "user", "content": text})

    def add_assistant(self, text: str, tool_calls: list[dict] | None = None) -> None:
        msg: dict = {"role": "assistant", "content": text}
        if tool_calls:
            msg["tool_calls"] = [
                {"id": tc["id"], "type": "function", "function": {"name": tc["name"], "arguments": tc["arguments"]}}
                for tc in tool_calls
            ]
        self.add(msg)

    def add_tool_result(self, call_id: str, name: str, content: str, private: bool = False) -> None:
        self.add({"role": "tool", "tool_call_id": call_id, "name": name, "content": content, "private": private})

    def seal(self, start: int, include_user: bool = False) -> None:
        """Mark this turn's messages (from `start` on) private, so later turns keep them away from Groq."""
        for i in range(max(start, 0), len(self.messages)):
            if include_user or self.messages[i]["role"] != "user":
                self.messages[i]["private"] = True

    def _note_private(self, old: list[dict]) -> None:
        self.summary_private = self.summary_private or any(m.get("private") for m in old)

    def history(self) -> list[dict]:
        """Messages to send to the brain (the summary, if any, goes into the system prompt)."""
        return list(self.messages)

    def char_count(self) -> int:
        return sum(len(str(m.get("content") or "")) for m in self.messages)

    def clear(self) -> None:
        self.messages.clear()
        self.summary = ""
        self.summary_private = False

    # ------------------------------------------------------------------ upkeep
    def is_idle(self, now: float | None = None) -> bool:
        return bool(self.messages) and (now or time.time()) - self.last_activity > self.idle_seconds

    async def maybe_reset(self, now: float | None = None) -> bool:
        """Reset after the idle timeout, keeping a summary. Returns True if it reset. Never waits for an AI."""
        if not self.is_idle(now):
            return False
        old, previous = self.messages, self.summary
        self.messages = []
        self._note_private(old)
        self.summary = placeholder = self._plain_summary(previous, old)
        if self.summarizer:
            self._summary_task = asyncio.create_task(self._improve_summary(previous, old, placeholder))
        return True

    async def _improve_summary(self, previous: str, old: list[dict], placeholder: str) -> None:
        """Swap the plain summary for the AI's, unless something newer has replaced it meanwhile."""
        try:
            better = await self.summarizer(previous, old)
        except Exception:
            return                              # the plain summary stays
        if better and better.strip() and self.summary == placeholder:
            self.summary = better.strip()

    async def maybe_trim(self) -> bool:
        """Summarise and drop the oldest messages when the conversation gets long."""
        if len(self.messages) <= self.max_messages and self.char_count() <= self.max_chars:
            return False
        cut = self._safe_cut(len(self.messages) - KEEP_RECENT)
        if cut <= 0:
            return False
        old, self.messages = self.messages[:cut], self.messages[cut:]
        self._note_private(old)
        self.summary = await self._summarize(old)
        return True

    def _safe_cut(self, target: int) -> int:
        """Move the cut forward to a user message so tool calls stay paired with their results."""
        for i in range(max(target, 1), len(self.messages)):
            if self.messages[i]["role"] == "user":
                return i
        return 0

    async def _summarize(self, messages: list[dict]) -> str:
        if not messages:
            return self.summary
        if self.summarizer:
            try:
                result = await self.summarizer(self.summary, messages)
                if result:
                    return result.strip()
            except Exception:
                pass  # fall back to the plain summary below
        return self._plain_summary(self.summary, messages)

    @staticmethod
    def _plain_summary(previous: str, messages: list[dict]) -> str:
        """The last few user requests verbatim (no LLM needed)."""
        asks = [m["content"] for m in messages if m["role"] == "user" and m.get("content")][-5:]
        prefix = (previous + " ") if previous else ""
        return (prefix + "Earlier he asked: " + "; ".join(a[:120] for a in asks)).strip()
