import asyncio
import time

from blink.memory.short_term import Conversation


async def test_trims_with_summary_keeping_tool_pairs():
    async def summarizer(prev, msgs):
        return f"summary of {len(msgs)}"
    c = Conversation(summarizer=summarizer, max_messages=10)
    for i in range(8):
        c.add_user(f"q{i}")
        c.add_assistant("", [{"id": f"c{i}", "name": "t", "arguments": {}}])
        c.add_tool_result(f"c{i}", "t", "r")
    assert await c.maybe_trim()
    assert c.summary.startswith("summary of")
    assert c.messages[0]["role"] == "user"       # never starts on an orphaned tool result


async def test_idle_reset_keeps_summary():
    c = Conversation(idle_minutes=10)
    c.add_user("what's on tomorrow?")
    c.add_assistant("Two classes.")
    assert not await c.maybe_reset()
    assert await c.maybe_reset(now=time.time() + 11 * 60)
    assert c.messages == [] and "tomorrow" in c.summary


def _old_chat(summarizer):
    c = Conversation(idle_minutes=10, summarizer=summarizer)
    c.summary = "He likes tea."
    c.add_user("what's on tomorrow?")
    c.add_assistant("Two classes.")
    return c


async def _settle(c):
    await asyncio.wait_for(asyncio.gather(c._summary_task, return_exceptions=True), 2)


async def test_idle_reset_does_not_wait_for_the_summary():
    seen = []

    async def slow(prev, msgs):
        await asyncio.sleep(0.2)
        seen.append((prev, [m["content"] for m in msgs]))
        return "Better summary."
    c = _old_chat(slow)
    t = time.perf_counter()
    assert await c.maybe_reset(now=time.time() + 11 * 60)
    assert time.perf_counter() - t < 0.05
    assert c.messages == [] and "tea" in c.summary and "tomorrow" in c.summary      # usable at once
    c.add_user("open Safari")                   # he carries on while it's being written
    await _settle(c)
    assert c.summary == "Better summary."
    assert [m["content"] for m in c.messages] == ["open Safari"]
    assert seen == [("He likes tea.", ["what's on tomorrow?", "Two classes."])]


async def test_late_summary_never_replaces_a_newer_one():
    async def slow(prev, msgs):
        await asyncio.sleep(0.05)
        return "Late summary."
    c = _old_chat(slow)
    await c.maybe_reset(now=time.time() + 11 * 60)
    c.summary = "Newer."
    await _settle(c)
    assert c.summary == "Newer."


async def test_failing_summary_is_harmless():
    async def broken(prev, msgs):
        raise RuntimeError("no brain")
    c = _old_chat(broken)
    await c.maybe_reset(now=time.time() + 11 * 60)
    plain = c.summary
    await _settle(c)
    assert c.summary == plain and "tomorrow" in plain
