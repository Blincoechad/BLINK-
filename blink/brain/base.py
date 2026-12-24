"""
The brain provider interface.

Every provider (Groq, Claude Code, Anthropic API) takes the same input and streams
the same events, so switching providers is one line in `.env`.

Input
    system:   the full system prompt (persona + situational context + memories)
    messages: OpenAI-style chat history:
              {"role": "user"|"assistant"|"tool", "content": str,
               "tool_calls": [...], "tool_call_id": str}
    tools:    OpenAI-style function schemas:
              {"type": "function", "function": {"name", "description", "parameters"}}

Output — an async stream of BrainEvent:
    BrainEvent("text", text="Good morning")                       # token deltas
    BrainEvent("tool_call", tool_call={"id", "name", "arguments"})   # arguments is a dict
    BrainEvent("done", usage={"input_tokens", "output_tokens"}, model="...")
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, AsyncIterator


class ProviderError(Exception):
    """Any failure talking to a provider (network, auth, bad response)."""


class QuotaExceeded(ProviderError):
    """The provider's free quota (or our budget) is used up — the router switches providers."""


class ProviderUnavailable(ProviderError):
    """The provider isn't configured (no key, CLI not installed)."""


class Offline(ProviderUnavailable):
    """The Mac has no network, so no other provider can help either."""


@dataclass
class BrainEvent:
    type: str                       # "text" | "tool_call" | "done"
    text: str = ""
    tool_call: dict[str, Any] | None = None
    usage: dict[str, int] = field(default_factory=dict)
    model: str = ""


class BrainProvider:
    """Base class — subclasses implement `stream()`."""

    name: str = "base"

    def available(self) -> bool:
        return True

    async def stream(self, system: str, messages: list[dict], tools: list[dict] | None = None,
                     fast: bool = False) -> AsyncIterator[BrainEvent]:
        raise NotImplementedError
        yield  # pragma: no cover  (makes this an async generator)

    async def complete(self, system: str, messages: list[dict], fast: bool = True) -> str:
        """Non-streaming convenience used for cheap checks (summaries, alert filter)."""
        out = []
        async for ev in self.stream(system, messages, tools=None, fast=fast):
            if ev.type == "text":
                out.append(ev.text)
        return "".join(out).strip()


# ---------------------------------------------------------------------------
# Helpers shared by providers that have no native tool calling (Claude Code)
# ---------------------------------------------------------------------------
TOOL_TAG_RE = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.DOTALL)


def tools_as_text(tools: list[dict]) -> str:
    """Describe tools in plain text for a model that will reply with <tool_call> tags."""
    lines = [
        "You can call these tools. To call one, reply with ONLY this on its own line and nothing else:",
        '<tool_call>{"name": "tool_name", "arguments": {...}}</tool_call>',
        "You will then receive the result and can answer. Call at most one tool per reply.",
        "",
    ]
    for t in tools:
        f = t["function"]
        params = json.dumps(f.get("parameters", {}).get("properties", {}))
        req = f.get("parameters", {}).get("required", [])
        lines.append(f"- {f['name']}: {f['description']} | params: {params} | required: {req}")
    return "\n".join(lines)


def parse_text_tool_calls(text: str) -> tuple[str, list[dict]]:
    """Pull <tool_call>{...}</tool_call> blocks out of model text. Returns (clean_text, calls)."""
    calls = []
    for i, m in enumerate(TOOL_TAG_RE.finditer(text)):
        try:
            obj = json.loads(m.group(1))
            calls.append({"id": f"call_text_{i}", "name": obj["name"], "arguments": obj.get("arguments", {}) or {}})
        except (json.JSONDecodeError, KeyError):
            continue
    return TOOL_TAG_RE.sub("", text).strip(), calls


def messages_as_transcript(messages: list[dict]) -> str:
    """Flatten OpenAI-style history into a readable transcript (for `claude -p`)."""
    out = []
    for m in messages:
        role = m.get("role")
        if role == "user":
            out.append(f"User: {m.get('content', '')}")
        elif role == "assistant":
            if m.get("content"):
                out.append(f"BLINK: {m['content']}")
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function", tc)
                args = fn.get("arguments", {})
                if not isinstance(args, str):
                    args = json.dumps(args)
                out.append(f"BLINK called tool {fn.get('name')} with {args}")
        elif role == "tool":
            out.append(f"Tool result: {m.get('content', '')}")
        elif role == "system":
            out.append(f"[Note: {m.get('content', '')}]")
    return "\n".join(out)


def approx_tokens(text: str) -> int:
    """Cheap token estimate (~4 characters per token) for quota pre-checks."""
    return max(1, len(text) // 4)
