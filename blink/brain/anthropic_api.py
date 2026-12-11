"""
Anthropic API — PAID, optional upgrade (fastest Claude replies).

Only ever used when BOTH are true:
  - ANTHROPIC_API_KEY is set in .env
  - BLINK_DAILY_BUDGET_USD is above 0.00 and today's spend is under it
Otherwise it reports itself unavailable and the router never calls it.
"""
from __future__ import annotations

import json
from typing import AsyncIterator

import httpx

from blink.brain.base import BrainEvent, BrainProvider, ProviderError, ProviderUnavailable, QuotaExceeded, approx_tokens
from blink.config import Settings, settings as default_settings
from blink.cost.tracker import CostTracker, estimate_cost, get_tracker

API_URL = "https://api.anthropic.com/v1/messages"
API_VERSION = "2023-06-01"


def to_anthropic_messages(messages: list[dict]) -> list[dict]:
    """Convert OpenAI-style history (tool_calls / role=tool) into Anthropic content blocks."""
    out: list[dict] = []
    for m in messages:
        role = m["role"]
        if role == "system":
            out.append({"role": "user", "content": f"[Note: {m.get('content', '')}]"})
        elif role == "user":
            out.append({"role": "user", "content": m.get("content", "")})
        elif role == "assistant":
            blocks = []
            if m.get("content"):
                blocks.append({"type": "text", "text": m["content"]})
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function", tc)
                args = fn.get("arguments", {})
                blocks.append({"type": "tool_use", "id": tc["id"], "name": fn["name"],
                               "input": json.loads(args) if isinstance(args, str) else args})
            out.append({"role": "assistant", "content": blocks or [{"type": "text", "text": "..."}]})
        elif role == "tool":
            block = {"type": "tool_result", "tool_use_id": m.get("tool_call_id", ""), "content": m.get("content", "")}
            # Consecutive tool results belong in one user message.
            if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list):
                out[-1]["content"].append(block)
            else:
                out.append({"role": "user", "content": [block]})
    # Anthropic needs alternating roles: merge neighbours with the same role.
    merged: list[dict] = []
    for m in out:
        if merged and merged[-1]["role"] == m["role"]:
            a, b = merged[-1]["content"], m["content"]
            a = a if isinstance(a, list) else [{"type": "text", "text": a}]
            b = b if isinstance(b, list) else [{"type": "text", "text": b}]
            merged[-1]["content"] = a + b
        else:
            merged.append(dict(m))
    return merged


def to_anthropic_tools(tools: list[dict] | None) -> list[dict]:
    return [
        {"name": t["function"]["name"], "description": t["function"]["description"],
         "input_schema": t["function"].get("parameters", {"type": "object", "properties": {}})}
        for t in tools or []
    ]


class AnthropicAPIProvider(BrainProvider):
    name = "anthropic_api"

    def __init__(self, cfg: Settings | None = None, tracker: CostTracker | None = None,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.cfg = cfg or default_settings
        self._tracker = tracker
        self._transport = transport

    @property
    def tracker(self) -> CostTracker:
        return self._tracker or get_tracker()

    def available(self) -> bool:
        return bool(self.cfg.anthropic_api_key) and self.cfg.daily_budget_usd > 0

    async def stream(self, system: str, messages: list[dict], tools: list[dict] | None = None,
                     fast: bool = False) -> AsyncIterator[BrainEvent]:
        if not self.cfg.anthropic_api_key:
            raise ProviderUnavailable("ANTHROPIC_API_KEY is not set")
        model = self.cfg.anthropic_fast_model if fast else self.cfg.anthropic_smart_model
        est_in = approx_tokens(system + json.dumps(messages))
        if not self.tracker.can_spend(estimate_cost("anthropic_api", model, est_in, 400)):
            raise QuotaExceeded("Daily budget (BLINK_DAILY_BUDGET_USD) would be exceeded")

        body = {
            "model": model, "max_tokens": 600, "system": system, "stream": True,
            "messages": to_anthropic_messages(messages),
        }
        if tools:
            body["tools"] = to_anthropic_tools(tools)
        headers = {"x-api-key": self.cfg.anthropic_api_key, "anthropic-version": API_VERSION,
                   "content-type": "application/json"}

        usage = {"input_tokens": 0, "output_tokens": 0}
        blocks: dict[int, dict] = {}
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=5.0), transport=self._transport) as client:
                async with client.stream("POST", API_URL, headers=headers, json=body) as resp:
                    if resp.status_code == 429:
                        raise QuotaExceeded("Anthropic rate limit")
                    if resp.status_code in (401, 403):
                        raise ProviderUnavailable("Anthropic rejected the API key")
                    if resp.status_code >= 400:
                        await resp.aread()
                        raise ProviderError(f"Anthropic HTTP {resp.status_code}: {resp.text[:300]}")
                    async for line in resp.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        try:
                            ev = json.loads(line[5:].strip())
                        except json.JSONDecodeError:
                            continue
                        t = ev.get("type")
                        if t == "message_start":
                            usage["input_tokens"] = ev["message"].get("usage", {}).get("input_tokens", 0)
                        elif t == "content_block_start":
                            cb = ev["content_block"]
                            blocks[ev["index"]] = {"type": cb["type"], "id": cb.get("id"), "name": cb.get("name"), "json": ""}
                        elif t == "content_block_delta":
                            d = ev["delta"]
                            if d.get("type") == "text_delta":
                                yield BrainEvent("text", text=d["text"])
                            elif d.get("type") == "input_json_delta":
                                blocks[ev["index"]]["json"] += d.get("partial_json", "")
                        elif t == "message_delta":
                            usage["output_tokens"] = ev.get("usage", {}).get("output_tokens", 0)
        except httpx.HTTPError as e:
            raise ProviderError(f"Anthropic network error: {e}") from e

        for i in sorted(blocks):
            b = blocks[i]
            if b["type"] == "tool_use":
                yield BrainEvent("tool_call", tool_call={"id": b["id"], "name": b["name"],
                                                         "arguments": json.loads(b["json"] or "{}")})
        self.tracker.log("anthropic_api", model, "llm", usage["input_tokens"], usage["output_tokens"])
        yield BrainEvent("done", usage=usage, model=model)
