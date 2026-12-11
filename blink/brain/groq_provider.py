"""
Groq — FREE tier (no credit card). Fast, streaming, OpenAI-compatible, with tool calling.

Free-tier limits are tracked by the CostTracker. Before every call we check them:
  - per-day limit reached    -> raise QuotaExceeded (router switches to Claude Code)
  - per-minute limit reached -> wait briefly (up to ~6 s), otherwise QuotaExceeded
A 429 from Groq is treated the same way.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import AsyncIterator

import httpx

from blink.brain.base import BrainEvent, BrainProvider, ProviderError, ProviderUnavailable, QuotaExceeded, approx_tokens
from blink.config import Settings, settings as default_settings
from blink.cost.tracker import CostTracker, get_tracker

log = logging.getLogger("blink.brain.groq")

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"


class GroqProvider(BrainProvider):
    name = "groq"

    def __init__(self, cfg: Settings | None = None, tracker: CostTracker | None = None,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.cfg = cfg or default_settings
        self._tracker = tracker
        self._transport = transport  # tests inject httpx.MockTransport here

    @property
    def tracker(self) -> CostTracker:
        return self._tracker or get_tracker()

    def available(self) -> bool:
        return bool(self.cfg.groq_api_key)

    async def _respect_limits(self, est_tokens: int) -> None:
        q = self.tracker.quota("groq")
        if q["day_pct"] >= 1.0:
            raise QuotaExceeded("Groq daily free quota reached")
        dims = q["dims"]
        rpm, tpm = dims.get("requests_per_minute"), dims.get("tokens_per_minute")
        minute_full = (rpm and rpm["used"] + 1 > rpm["limit"]) or (tpm and tpm["used"] + est_tokens > tpm["limit"])
        if minute_full:
            # Per-minute window: a short pause is cheaper than switching brains.
            await asyncio.sleep(min(6.0, 60.0 / max(1, self.cfg.groq_rpm_limit) * 2))
            q = self.tracker.quota("groq")
            if q["minute_pct"] >= 1.0:
                raise QuotaExceeded("Groq per-minute limit reached")

    async def stream(self, system: str, messages: list[dict], tools: list[dict] | None = None,
                     fast: bool = False) -> AsyncIterator[BrainEvent]:
        if not self.available():
            raise ProviderUnavailable("GROQ_API_KEY is not set")

        model = self.cfg.groq_fast_model if fast else self.cfg.groq_model
        payload_messages = [{"role": "system", "content": system}] + [_clean(m) for m in messages]
        est = approx_tokens(json.dumps(payload_messages)) + approx_tokens(json.dumps(tools or []))
        if not fast:
            await self._respect_limits(est)

        body: dict = {
            "model": model,
            "messages": payload_messages,
            "stream": True,
            "temperature": 0.6,
            "max_tokens": 600,
        }
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"

        headers = {"Authorization": f"Bearer {self.cfg.groq_api_key}", "Content-Type": "application/json"}
        tool_acc: dict[int, dict] = {}
        usage = {"input_tokens": 0, "output_tokens": 0}
        out_chars = 0
        started = time.time()

        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=5.0), transport=self._transport) as client:
                async with client.stream("POST", GROQ_URL, headers=headers, json=body) as resp:
                    if resp.status_code == 429:
                        await resp.aread()
                        self.tracker.log("groq", model, "llm")  # count the attempt
                        raise QuotaExceeded(f"Groq rate limit: {resp.text[:200]}")
                    if resp.status_code in (401, 403):
                        await resp.aread()
                        raise ProviderUnavailable(f"Groq rejected the API key ({resp.status_code})")
                    if resp.status_code >= 400:
                        await resp.aread()
                        raise ProviderError(f"Groq HTTP {resp.status_code}: {resp.text[:300]}")

                    async for line in resp.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data)
                        except json.JSONDecodeError:
                            continue
                        u = (chunk.get("x_groq") or {}).get("usage") or chunk.get("usage")
                        if u:
                            usage = {"input_tokens": u.get("prompt_tokens", 0), "output_tokens": u.get("completion_tokens", 0)}
                        for choice in chunk.get("choices", []):
                            delta = choice.get("delta", {})
                            if delta.get("content"):
                                out_chars += len(delta["content"])
                                yield BrainEvent("text", text=delta["content"])
                            for tc in delta.get("tool_calls") or []:
                                slot = tool_acc.setdefault(tc.get("index", 0), {"id": "", "name": "", "arguments": ""})
                                slot["id"] = tc.get("id") or slot["id"]
                                fn = tc.get("function") or {}
                                slot["name"] += fn.get("name") or ""
                                slot["arguments"] += fn.get("arguments") or ""
        except httpx.HTTPError as e:
            raise ProviderError(f"Groq network error: {e}") from e

        for i in sorted(tool_acc):
            slot = tool_acc[i]
            try:
                args = json.loads(slot["arguments"]) if slot["arguments"] else {}
            except json.JSONDecodeError:
                args = {}
            yield BrainEvent("tool_call", tool_call={"id": slot["id"] or f"call_{i}", "name": slot["name"], "arguments": args})

        if not usage["input_tokens"]:
            usage = {"input_tokens": est, "output_tokens": max(1, out_chars // 4)}
        # Groq limits are per model: the cheap fast model is tracked separately so it never eats the main quota.
        self.tracker.log("groq_fast" if fast else "groq", model, "llm", usage["input_tokens"], usage["output_tokens"])
        log.debug("groq %s done in %.2fs", model, time.time() - started)
        yield BrainEvent("done", usage=usage, model=model)


def _clean(m: dict) -> dict:
    """Groq is strict about message shape: send only the keys it understands."""
    out = {"role": m["role"], "content": m.get("content") or ""}
    if m.get("tool_calls"):
        out["tool_calls"] = [
            {
                "id": tc["id"],
                "type": "function",
                "function": {
                    "name": tc.get("function", tc)["name"],
                    "arguments": _args_str(tc.get("function", tc).get("arguments", {})),
                },
            }
            for tc in m["tool_calls"]
        ]
        if not out["content"]:
            out["content"] = None
    if m["role"] == "tool":
        out["tool_call_id"] = m.get("tool_call_id", "")
    return out


def _args_str(args) -> str:
    return args if isinstance(args, str) else json.dumps(args)
