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
