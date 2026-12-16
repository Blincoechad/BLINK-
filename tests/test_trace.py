"""Per-turn trace log (blink/logs/turns.jsonl)."""
import dataclasses
import json

import pytest

from blink import trace
from tests.fakes import text_turn, tool_turn
from tests.test_agent import Spoken, make_agent, reg  # noqa: F401  (fixture)
from tests.test_audio import speaker  # noqa: F401  (fixture)


@pytest.fixture
def turns_file(tmp_path):
    path = tmp_path / "turns.jsonl"
    trace.configure(path, enabled=True)
    trace.reset()
    yield path
    trace.configure(None, enabled=True)
    trace.reset()


def rows(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


async def test_tool_turn_records_every_stage(cfg, tracker, reg, turns_file):  # noqa: F811
    agent, _, _ = make_agent(cfg, tracker, reg, [tool_turn("get_time", {}), text_turn("It's three, sir.")])
    await agent.handle("what time is it", Spoken())
    [row] = rows(turns_file)
    assert row["source"] == "text"
    assert row["transcript"] == "what time is it"
    assert row["provider"] == "groq"
    assert row["tools"] == ["get_time"]
    stages = [s["stage"] for s in row["stages"]]
    for want in ("brain_start", "tool_call", "tool_result", "first_token", "reply"):
        assert want in stages
    result = next(s for s in row["stages"] if s["stage"] == "tool_result")
    assert result["ok"] is True and "3:00 PM" in result["result"]
    ms = [s["ms"] for s in row["stages"]]
    assert ms == sorted(ms)


async def test_private_tool_results_are_not_logged(cfg, tracker, reg, turns_file):  # noqa: F811
    agent, _, cc = make_agent(cfg, tracker, reg, [], [tool_turn("read_email", {}), text_turn("Nothing urgent.")])
    await agent.handle("read my email", Spoken())
    text = turns_file.read_text()
    assert "secret plans" not in text and "[private]" in text


async def test_kill_and_confirmation_paths(cfg, tracker, reg, turns_file):  # noqa: F811
    agent, _, cc = make_agent(cfg, tracker, reg, [],
                              [tool_turn("send_text", {"to": "Mom", "message": "On my way"})])
    await agent.handle("text Mom on my way", Spoken())
    await agent.handle("no", Spoken())
    await agent.handle("stand down", Spoken())
    first, second, third = rows(turns_file)
    assert first["awaiting_confirmation"] is True
    assert any(s["stage"] == "confirm_request" for s in first["stages"])
    assert second["path"] == "confirmation" and second["tools"] == []
    assert third["path"] == "kill"


async def test_outer_trace_is_reused_not_split(cfg, tracker, reg, turns_file):  # noqa: F811
    """The voice pipeline opens the turn at the wake word; the agent adds to it rather than starting another."""
    agent, _, _ = make_agent(cfg, tracker, reg, [text_turn("Hello, sir.")])
    trace.begin("voice")
    trace.mark("wake", kind="whisper", raw="Blink, hello")
    await agent.handle("hello", Spoken())
    assert not turns_file.exists() or turns_file.read_text() == ""   # still open: pipeline ends it
    trace.mark("first_audio")
    row = trace.end()
    assert row["source"] == "voice" and row["stages"][0]["raw"] == "Blink, hello"
    assert rows(turns_file)[0]["transcript"] == "hello"


async def test_turned_off_writes_nothing(cfg, tracker, reg, tmp_path):  # noqa: F811
    path = tmp_path / "turns.jsonl"
    trace.configure(path, enabled=False)
    try:
        agent, _, _ = make_agent(cfg, tracker, reg, [text_turn("Hello, sir.")])
        await agent.handle("hello", Spoken())
        assert not path.exists()
    finally:
        trace.configure(None, enabled=True)


def test_unfinished_turn_is_written_as_incomplete(turns_file):
    trace.begin("voice")
    trace.mark("wake", raw="Blink")
    trace.begin("voice")
    trace.end()
    first, second = rows(turns_file)
    assert first["incomplete"] is True and "incomplete" not in second


def test_long_values_are_shortened(turns_file):
    trace.begin("text")
    trace.mark("tool_result", result="x" * 5000)
    row = trace.end()
    assert len(row["stages"][0]["result"]) <= trace.MAX_RESULT_CHARS + 1


async def test_voice_turn_trace_from_pipeline(cfg, tracker, reg, turns_file, speaker):  # noqa: F811
    """A push-to-talk voice turn writes audio length, transcript, provider, reply and first audio."""
    import asyncio

    from blink.audio.pipeline import VoicePipeline
    from tests.test_audio import SILENCE, EnergyVAD, tone
    from tests.test_pipeline import FakeSTT

    agent, _, _ = make_agent(cfg, tracker, reg, [text_turn("It's sunny, sir.")])
    p = VoicePipeline(agent, mic=False, cfg=dataclasses.replace(cfg, follow_up_seconds=0))
    p.vad, p.stt, p.speaker = EnergyVAD(), FakeSTT("what's the weather"), speaker
    frames = asyncio.Queue()

    async def live_mic():
        await asyncio.sleep(0.05)
        for f in [tone(0.3)] * 25 + [SILENCE] * 30:
            frames.put_nowait(f)

    trace.begin("voice")
    trace.mark("wake", kind="ptt")
    feeder = asyncio.create_task(live_mic())
    await p._listen_and_respond(frames)
    await feeder
    await speaker.close()
    [row] = rows(turns_file)
    stages = {s["stage"]: s for s in row["stages"]}
    assert stages["audio"]["audio_s"] > 0.5
    assert stages["transcript"]["text"] == "what's the weather"
    assert row["provider"] == "groq" and "It's sunny" in stages["reply"]["text"]
    assert "first_audio" in stages and "end_of_speech" in stages


async def test_first_token_names_the_provider_that_is_answering(cfg, tracker, reg, turns_file):  # noqa: F811
    from blink.brain.base import ProviderError
    agent, groq, cc = make_agent(cfg, tracker, reg, [ProviderError("down")], [text_turn("Hello from Claude.")])
    agent.router.last_provider = "groq"          # left over from an earlier turn
    await agent.handle("hello there", Spoken())
    [row] = rows(turns_file)
    first = next(s for s in row["stages"] if s["stage"] == "first_token")
    assert first["provider"] == "claude_code" and row["provider"] == "claude_code"


async def test_concurrent_turns_keep_separate_traces(turns_file):
    """A HUD-typed turn and a spoken one running at the same time don't mix their stages."""
    import asyncio

    async def turn(source, stage_name):
        trace.begin(source)
        for _ in range(3):
            trace.mark(stage_name)
            await asyncio.sleep(0.01)
        trace.end()

    await asyncio.gather(turn("hud_text", "typed"), turn("voice", "spoken"))
    by_source = {r["source"]: r for r in rows(turns_file)}
    assert {s["stage"] for s in by_source["hud_text"]["stages"]} == {"typed"}
    assert {s["stage"] for s in by_source["voice"]["stages"]} == {"spoken"}
    assert not any(r.get("incomplete") for r in by_source.values())
