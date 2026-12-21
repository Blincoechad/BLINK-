"""Brain providers (mocked HTTP / fake CLI) and the router."""
import dataclasses
import json
import stat
import time

import pytest

from blink.brain.anthropic_api import AnthropicAPIProvider, to_anthropic_messages
from blink.brain.base import BrainEvent, ProviderUnavailable, QuotaExceeded, parse_text_tool_calls
from blink.brain.claude_code import ClaudeCodeProvider, ToolTagFilter
from blink.brain.groq_provider import GroqProvider
from blink.brain.router import BrainRouter, classify, redact_private
from tests.conftest import mock_transport, sse
from tests.fakes import ScriptedProvider, text_turn


async def collect(agen):
    return [ev async for ev in agen]


# ----------------------------------------------------------------- Groq
async def test_groq_streams_text_and_logs_usage(cfg, tracker):
    body = sse([
        {"choices": [{"delta": {"content": "Good "}}]},
        {"choices": [{"delta": {"content": "morning, sir."}}]},
        {"choices": [], "x_groq": {"usage": {"prompt_tokens": 50, "completion_tokens": 5}}},
    ])
    captured = []
    p = GroqProvider(cfg, tracker, transport=mock_transport(body=body, capture=captured))
    events = await collect(p.stream("sys", [{"role": "user", "content": "hi"}]))
    assert "".join(e.text for e in events if e.type == "text") == "Good morning, sir."
    assert events[-1].type == "done" and events[-1].usage == {"input_tokens": 50, "output_tokens": 5}
    assert captured[0]["messages"][0] == {"role": "system", "content": "sys"}
    assert tracker.requests("groq", 0) == 1


async def test_groq_assembles_streamed_tool_calls(cfg, tracker):
    body = sse([
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "get_weather", "arguments": ""}}]}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": '{"day": "tom'}}]}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": 'orrow"}'}}]}}]},
    ])
    p = GroqProvider(cfg, tracker, transport=mock_transport(body=body))
    events = await collect(p.stream("s", [{"role": "user", "content": "weather tomorrow"}], tools=[]))
    calls = [e.tool_call for e in events if e.type == "tool_call"]
    assert calls == [{"id": "c1", "name": "get_weather", "arguments": {"day": "tomorrow"}}]


async def test_groq_429_is_quota_exceeded(cfg, tracker):
    p = GroqProvider(cfg, tracker, transport=mock_transport(status=429, body=b'{"error":"rate"}'))
    with pytest.raises(QuotaExceeded):
        await collect(p.stream("s", [{"role": "user", "content": "x"}]))


async def test_groq_refuses_when_daily_quota_spent(cfg, tracker):
    cfg = dataclasses.replace(cfg, groq_rpd_limit=1)
    tracker.cfg = cfg
    tracker.log("groq", "m", "llm", 1, 1, ts=time.time() - 3600)
    p = GroqProvider(cfg, tracker, transport=mock_transport(body=sse([])))
    with pytest.raises(QuotaExceeded):
        await collect(p.stream("s", [{"role": "user", "content": "x"}]))


async def test_groq_without_key_unavailable(cfg, tracker):
    p = GroqProvider(dataclasses.replace(cfg, groq_api_key=""), tracker)
    assert not p.available()
    with pytest.raises(ProviderUnavailable):
        await collect(p.stream("s", []))


# ----------------------------------------------------------------- Anthropic (paid, mocked)
async def test_anthropic_off_while_budget_zero(cfg, tracker):
    p = AnthropicAPIProvider(dataclasses.replace(cfg, anthropic_api_key="k"), tracker)
    assert not p.available()   # budget 0.00 => never used
    with pytest.raises(QuotaExceeded):
        await collect(p.stream("s", [{"role": "user", "content": "x"}]))


async def test_anthropic_streams_with_budget(cfg, tracker):
    cfg = dataclasses.replace(cfg, anthropic_api_key="k", daily_budget_usd=1.0)
    tracker.cfg = cfg
    body = sse([
        {"type": "message_start", "message": {"usage": {"input_tokens": 100}}},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Right away."}},
        {"type": "content_block_start", "index": 1, "content_block": {"type": "tool_use", "id": "t1", "name": "open_app"}},
        {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": '{"app":"Safari"}'}},
        {"type": "message_delta", "usage": {"output_tokens": 20}},
    ], done=False)
    p = AnthropicAPIProvider(cfg, tracker, transport=mock_transport(body=body))
    events = await collect(p.stream("s", [{"role": "user", "content": "open safari"}], tools=[]))
    assert events[0].text == "Right away."
    assert events[1].tool_call == {"id": "t1", "name": "open_app", "arguments": {"app": "Safari"}}
    assert tracker.spent_today() > 0


def test_anthropic_message_conversion():
    msgs = [
        {"role": "user", "content": "open safari"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "a", "type": "function",
                                                             "function": {"name": "open_app", "arguments": {"app": "Safari"}}}]},
        {"role": "tool", "tool_call_id": "a", "content": "ok"},
    ]
    out = to_anthropic_messages(msgs)
    assert [m["role"] for m in out] == ["user", "assistant", "user"]
    assert out[1]["content"][0]["type"] == "tool_use"
    assert out[2]["content"][0] == {"type": "tool_result", "tool_use_id": "a", "content": "ok"}


# ----------------------------------------------------------------- Claude Code
def test_tool_tag_filter_hides_tags():
    f = ToolTagFilter()
    out = ""
    for piece in ["Opening it", " now. <too", 'l_call>{"name": "open_app", ', '"arguments": {"app": "Notes"}}</tool_call>', " Done."]:
        out += f.feed(piece)
    out += f.flush()
    assert "tool_call" not in out and out.startswith("Opening it now.") and out.endswith("Done.")
    clean, calls = parse_text_tool_calls(f.raw)
    assert calls[0]["name"] == "open_app" and calls[0]["arguments"] == {"app": "Notes"}


def test_tool_tag_filter_passes_ordinary_angle_brackets():
    f = ToolTagFilter()
    assert f.feed("3 < 5 is true") + f.flush() == "3 < 5 is true"


def _fake_claude(tmp_path, lines):
    script = tmp_path / "claude"
    payload = "\n".join(json.dumps(x) for x in lines)
    script.write_text(f"#!/bin/sh\ncat > /dev/null\ncat <<'EOF'\n{payload}\nEOF\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return str(script)


async def test_claude_code_stream_and_tool_call(cfg, tracker, tmp_path):
    lines = [
        {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Checking. "}}},
        {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta",
            "text": '<tool_call>{"name": "get_weather", "arguments": {}}</tool_call>'}}},
        {"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "unifiedWindows": {"five_hour": {"utilization": 0.3}}}},
        {"type": "result", "is_error": False, "usage": {"input_tokens": 10, "output_tokens": 4}},
    ]
    cfg = dataclasses.replace(cfg, claude_code_path=_fake_claude(tmp_path, lines))
    p = ClaudeCodeProvider(cfg, tracker)
    events = await collect(p.stream("persona", [{"role": "user", "content": "weather?"}], tools=[
        {"type": "function", "function": {"name": "get_weather", "description": "w", "parameters": {"properties": {}}}}]))
    assert "".join(e.text for e in events if e.type == "text").strip() == "Checking."
    assert [e.tool_call["name"] for e in events if e.type == "tool_call"] == ["get_weather"]
    assert tracker.get_meta("claude_code_rate_limit")["five_hour"] == 0.3
    assert tracker.spent_today() == 0.0


async def test_claude_code_rejected_limit_raises(cfg, tracker, tmp_path):
    lines = [{"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "unifiedWindows": {}}}]
    cfg = dataclasses.replace(cfg, claude_code_path=_fake_claude(tmp_path, lines))
    with pytest.raises(QuotaExceeded):
        await collect(ClaudeCodeProvider(cfg, tracker).stream("s", [{"role": "user", "content": "x"}]))


# ----------------------------------------------------------------- Router
def test_classify():
    assert classify("what's the weather like") == "fast"
    assert classify("read my unread emails") == "private"
    assert classify("text Mom I'm on my way") == "private"
    assert classify("scaffold a new vite project called portfolio") == "dev"
    assert classify("analyze the pros and cons of React versus Vue") == "complex"


def test_router_order(cfg, tracker):
    r = BrainRouter(cfg, tracker, providers={"groq": ScriptedProvider("groq", []),
                                             "claude_code": ScriptedProvider("claude_code", []),
                                             "anthropic_api": ScriptedProvider("anthropic_api", [], available=False)})
    assert r.order("fast") == ["groq", "claude_code"]
    assert r.order("private") == ["claude_code"]          # never Groq
    assert r.order("dev") == ["claude_code"]


async def test_router_falls_back_on_quota_with_notice(cfg, tracker):
    groq = ScriptedProvider("groq", [QuotaExceeded("spent")])
    cc = ScriptedProvider("claude_code", [text_turn("Hello sir.")])
    r = BrainRouter(cfg, tracker, providers={"groq": groq, "claude_code": cc})
    events = await collect(r.stream("s", [{"role": "user", "content": "hi"}]))
    notices = [e.text for e in events if e.type == "notice"]
    assert notices and "Switching to Claude" in notices[0]
    assert r.last_provider == "claude_code"


async def test_router_redacts_private_results_for_groq(cfg, tracker):
    groq = ScriptedProvider("groq", [text_turn("ok")])
    r = BrainRouter(cfg, tracker, providers={"groq": groq, "claude_code": ScriptedProvider("claude_code", [])})
    msgs = [{"role": "tool", "content": "secret email body", "private": True}, {"role": "user", "content": "thanks"}]
    await collect(r.stream("s", msgs))
    assert "secret" not in json.dumps(groq.calls[0]["messages"])
    assert redact_private(msgs)[1]["content"] == "thanks"


async def test_router_no_brain_raises(cfg, tracker):
    r = BrainRouter(cfg, tracker, providers={"groq": ScriptedProvider("groq", [], available=False)})
    with pytest.raises(ProviderUnavailable):
        await collect(r.stream("s", []))


async def test_router_quota_warning_at_80_percent(cfg, tracker):
    cfg = dataclasses.replace(cfg, groq_rpd_limit=10, groq_rpm_limit=1000)
    tracker.cfg = cfg
    for _ in range(8):
        tracker.log("groq", "m", "llm", 1, 1, ts=time.time() - 3600)
    r = BrainRouter(cfg, tracker, providers={"groq": ScriptedProvider("groq", [text_turn("hi")])})
    events = await collect(r.stream("s", [{"role": "user", "content": "x"}]))
    assert any(e.type == "notice" and "80 percent" in e.text for e in events)


# ----------------------------------------------------------------- claude-first routing
def _three(available_paid=False):
    return {"groq": ScriptedProvider("groq", []), "claude_code": ScriptedProvider("claude_code", []),
            "anthropic_api": ScriptedProvider("anthropic_api", [], available=available_paid)}


def test_claude_first_order(cfg, tracker):
    r = BrainRouter(dataclasses.replace(cfg, brain="claude_first"), tracker, providers=_three())
    for route in ("fast", "complex", "dev"):
        assert r.order(route) == ["claude_code", "groq"]
    assert r.order("private") == ["claude_code"]          # private data never goes to Groq


def test_claude_first_paid_only_with_budget(cfg, tracker):
    free = BrainRouter(dataclasses.replace(cfg, brain="claude_first"), tracker, providers=_three(available_paid=False))
    assert "anthropic_api" not in free.order("fast")       # the paid provider reports unavailable at $0
    real = AnthropicAPIProvider(dataclasses.replace(cfg, brain="claude_first", anthropic_api_key="k"), tracker)
    assert not real.available()                             # ...which the real one does when the budget is $0
    paid_cfg = dataclasses.replace(cfg, brain="claude_first", daily_budget_usd=1.0, anthropic_api_key="k")
    paid = BrainRouter(paid_cfg, tracker, providers=_three(available_paid=True))
    assert paid.order("fast") == ["claude_code", "groq", "anthropic_api"]


async def test_claude_first_falls_back_to_groq_with_notice(cfg, tracker):
    from blink.brain.base import ProviderError
    cc = ScriptedProvider("claude_code", [ProviderError("Claude Code timed out before it started answering")])
    groq = ScriptedProvider("groq", [text_turn("Hello sir.")])
    r = BrainRouter(dataclasses.replace(cfg, brain="claude_first"), tracker, providers={"groq": groq, "claude_code": cc})
    events = await collect(r.stream("s", [{"role": "user", "content": "hi"}]))
    notices = [e.text for e in events if e.type == "notice"]
    assert notices and "Claude isn't responding" in notices[0] and "Switching to Groq" in notices[0]
    assert r.last_provider == "groq"


async def test_claude_first_rate_limited_on_both(cfg, tracker):
    cc = ScriptedProvider("claude_code", [QuotaExceeded("5-hour limit")])
    groq = ScriptedProvider("groq", [QuotaExceeded("429 rate limited")])
    r = BrainRouter(dataclasses.replace(cfg, brain="claude_first"), tracker, providers={"groq": groq, "claude_code": cc})
    with pytest.raises(ProviderUnavailable):
        await collect(r.stream("s", [{"role": "user", "content": "hi"}]))


async def test_claude_code_gives_up_fast_when_it_never_starts(cfg, tracker, tmp_path):
    script = tmp_path / "claude"
    script.write_text("#!/bin/sh\ncat > /dev/null\nexec sleep 10\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    c = dataclasses.replace(cfg, claude_code_path=str(script), claude_code_first_token_timeout_s=0.5)
    from blink.brain.base import ProviderError
    t0 = time.time()
    with pytest.raises(ProviderError, match="before it started"):
        await collect(ClaudeCodeProvider(c, tracker).stream("s", [{"role": "user", "content": "x"}]))
    assert time.time() - t0 < 8


async def test_failed_brain_is_skipped_on_the_next_round(cfg, tracker, monkeypatch):
    """A stalled Claude Code costs one timeout per request, not one per tool round."""
    from blink.brain import router as router_mod
    from blink.brain.base import ProviderError
    cc = ScriptedProvider("claude_code", [ProviderError("timed out before it started answering"), text_turn("Back.")])
    groq = ScriptedProvider("groq", [text_turn("Round one."), text_turn("Round two.")])
    r = BrainRouter(dataclasses.replace(cfg, brain="claude_first"), tracker, providers={"groq": groq, "claude_code": cc})
    first = await collect(r.stream("s", [{"role": "user", "content": "hi"}]))
    assert any(e.type == "notice" for e in first)
    second = await collect(r.stream("s", [{"role": "user", "content": "hi"}]))
    assert not any(e.type == "notice" for e in second)          # no repeated "switching" line
    assert len(cc.calls) == 1 and r.last_provider == "groq"
    # after the cool-down Claude is tried first again
    monkeypatch.setattr(router_mod.time, "monotonic", lambda: 10**9)
    await collect(r.stream("s", [{"role": "user", "content": "hi"}]))
    assert len(cc.calls) == 2 and r.last_provider == "claude_code"


async def test_cooling_brain_is_still_used_if_it_is_the_only_one(cfg, tracker):
    from blink.brain.base import ProviderError
    cc = ScriptedProvider("claude_code", [ProviderError("blip"), text_turn("Fine now.")])
    r = BrainRouter(dataclasses.replace(cfg, brain="claude_first"), tracker, providers={"claude_code": cc})
    with pytest.raises(ProviderUnavailable):
        await collect(r.stream("s", [{"role": "user", "content": "x"}]))
    await collect(r.stream("s", [{"role": "user", "content": "x"}]))
    assert r.last_provider == "claude_code"


async def test_private_turn_never_falls_to_groq_even_when_claude_cools(cfg, tracker):
    from blink.brain.base import ProviderError
    cc = ScriptedProvider("claude_code", [ProviderError("down"), ProviderError("down")])
    groq = ScriptedProvider("groq", [text_turn("leak")])
    r = BrainRouter(dataclasses.replace(cfg, brain="claude_first"), tracker, providers={"groq": groq, "claude_code": cc})
    with pytest.raises(ProviderUnavailable):
        await collect(r.stream("s", [{"role": "user", "content": "x"}], route="private"))
    with pytest.raises(ProviderUnavailable):
        await collect(r.stream("s", [{"role": "user", "content": "x"}], route="private"))
    assert groq.calls == []
