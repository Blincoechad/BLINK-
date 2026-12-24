"""End of speech: unfinished sentences get more time, a yes/no gets less, stop phrases get none."""
import asyncio
import time

import pytest

from blink.audio.pipeline import sounds_unfinished
from tests.fakes import text_turn
from tests.test_agent import reg  # noqa: F401  (fixture)
from tests.test_audio import SILENCE, speaker, tone  # noqa: F401  (fixture)
from tests.test_pipeline import _follow_up_pipeline


@pytest.mark.parametrize("text, unfinished", [
    ("Close all the windows except", True), ("close all the windows except.", True), ("Open Safari,", True),
    ("Remind me to...", True), ("Text Mom and", True), ("leave the sticky abac-", True), ("So I was thinking…", True),
    ("Open Safari.", False), ("What's that for?", False), ("Yes.", False), ("Turn it on.", False),
    ("Volume 40", False), ("Play some jazz", False), ("stand down...", False), ("Blink, stop.", False),
])
def test_sounds_unfinished(text, unfinished):
    assert sounds_unfinished(text) is unfinished


class Mic:
    """A live microphone: 30 ms frames in real time (sped-up clocks would hide timing bugs)."""

    def __init__(self, *script):            # ("say", seconds) / ("quiet", seconds)
        self.script, self.q, self.said_at = script, asyncio.Queue(), []

    async def run(self):
        for what, secs in self.script:
            for _ in range(int(secs / 0.03)):
                self.q.put_nowait(tone(0.3) if what == "say" else SILENCE)
                await asyncio.sleep(0.03)
            if what == "say":
                self.said_at.append(time.monotonic())


async def _speak_to(p, *script, first_text=None):
    """Play the script to the pipeline; returns the seconds from the last word to the start of the agent's turn."""
    mic, started = Mic(*script), []
    handle = p.agent.handle

    async def timed(text, *a, **kw):
        started.append(time.monotonic())
        return await handle(text, *a, **kw)
    p.agent.handle = timed
    feeder = asyncio.create_task(mic.run())
    try:
        await asyncio.wait_for(p._listen_and_respond(mic.q, first_text=first_text), 20)
    finally:
        feeder.cancel()
    return started[0] - mic.said_at[-1] if mic.said_at else None


def _asked(groq):
    return [c["messages"][-1]["content"] for c in groq.calls]


async def test_unfinished_sentence_waits_for_the_rest(cfg, tracker, reg, speaker):  # noqa: F811
    p, groq = _follow_up_pipeline(cfg, tracker, reg, speaker, [text_turn("Done, sir.")],
                                  ["close all the windows except", "Chrome."])
    await _speak_to(p, ("quiet", .1), ("say", .5), ("quiet", 1.0), ("say", .5), ("quiet", 3))
    assert _asked(groq) == ["close all the windows except Chrome."]
    await speaker.close()


async def test_unfinished_request_said_with_the_wake_word(cfg, tracker, reg, speaker):  # noqa: F811
    p, groq = _follow_up_pipeline(cfg, tracker, reg, speaker, [text_turn("As you wish.")], ["then Mail."])
    await _speak_to(p, ("quiet", .5), ("say", .5), ("quiet", 3), first_text="Open Safari,")
    assert _asked(groq) == ["Open Safari, then Mail."]
    await speaker.close()


async def test_extends_at_most_twice(cfg, tracker, reg, speaker):  # noqa: F811
    p, groq = _follow_up_pipeline(cfg, tracker, reg, speaker, [text_turn("Done, sir.")], ["Mail and", "Notes and", "x"])
    await _speak_to(p, ("say", .4), ("quiet", .6), ("say", .4), ("quiet", .6), ("say", .4), ("quiet", 3),
                    first_text="Safari and")
    assert _asked(groq) == ["Safari and Mail and Notes and"]
    await speaker.close()


async def test_silence_after_an_unfinished_sentence_still_answers(cfg, tracker, reg, speaker):  # noqa: F811
    p, groq = _follow_up_pipeline(cfg, tracker, reg, speaker, [text_turn("Except what, sir.")],
                                  ["close all the windows except"])
    waited = await _speak_to(p, ("quiet", .1), ("say", .5), ("quiet", 5))
    assert _asked(groq) == ["close all the windows except"] and 2.0 < waited < 3.2
    await speaker.close()


async def test_finished_sentence_is_not_delayed(cfg, tracker, reg, speaker):  # noqa: F811
    p, groq = _follow_up_pipeline(cfg, tracker, reg, speaker, [text_turn("Sunny, sir.")], ["what's the weather"])
    waited = await _speak_to(p, ("quiet", .1), ("say", .5), ("quiet", 3))
    assert waited < 0.8 and len(groq.calls) == 1        # 300 ms pause in these tests
    await speaker.close()


async def test_cancel_after_a_pause_cancels(cfg, tracker, reg, speaker):  # noqa: F811
    p, groq = _follow_up_pipeline(cfg, tracker, reg, speaker, [], ["text Mom and", "cancel"])
    await _speak_to(p, ("quiet", .1), ("say", .5), ("quiet", .8), ("say", .5), ("quiet", 3))
    assert groq.calls == [] and speaker.engine.said == ["Standing down."]
    await speaker.close()


async def test_stop_phrase_acts_at_once(cfg, tracker, reg, speaker):  # noqa: F811
    p, groq = _follow_up_pipeline(cfg, tracker, reg, speaker, [], ["stand down..."])
    waited = await _speak_to(p, ("quiet", .1), ("say", .5), ("quiet", 3))
    assert waited < 0.8 and speaker.engine.said == ["Standing down."]
    await speaker.close()


async def test_pending_yes_ends_after_about_a_second(cfg, tracker, reg, speaker):  # noqa: F811
    import dataclasses

    from blink.agent import PendingAction
    p, _ = _follow_up_pipeline(cfg, tracker, reg, speaker, [], ["yes"])
    p.cfg = dataclasses.replace(p.cfg, vad_silence_ms=3000, vad_confirm_silence_ms=1000)
    assert p._listen_silence_ms() == 3000
    p.agent.pending = PendingAction(call={"id": "1", "name": "send_text", "arguments": {"to": "Mom", "message": "hi"}},
                                    readback="Shall I send it, sir?", route="private")
    waited = await _speak_to(p, ("quiet", .1), ("say", .5), ("quiet", 5))
    assert 0.8 < waited < 1.5 and reg.executed == [("send_text", "Mom", "hi")]
    p.agent.pending = PendingAction(call={}, readback="", created=time.time() - 3600)
    assert p._listen_silence_ms() == 3000               # an old, expired question doesn't shorten his pause
    await speaker.close()


def test_own_voice_check_uses_the_real_pause(cfg, tracker, reg, speaker):  # noqa: F811
    import numpy as np
    p, _ = _follow_up_pipeline(cfg, tracker, reg, speaker, [], [])
    clip = np.zeros(16000, dtype=np.int16)              # 1 s clip, BLINK stopped talking 2.5 s ago
    p.speaker.last_audio_end = time.monotonic() - 2.5
    assert p._overlaps_own_voice(clip, silence_ms=3000) and not p._overlaps_own_voice(clip, silence_ms=500)


async def test_trace_uses_the_pause_and_the_real_end_of_speech(cfg, tracker, reg, speaker, tmp_path):  # noqa: F811
    import json

    from blink import trace
    trace.configure(tmp_path / "t.jsonl", enabled=True)
    trace.reset()
    try:
        p, _ = _follow_up_pipeline(cfg, tracker, reg, speaker, [text_turn("Done, sir.")], ["close all but", "Chrome."])
        await _speak_to(p, ("quiet", .1), ("say", .5), ("quiet", 1.0), ("say", .5), ("quiet", 3))
        row = json.loads((tmp_path / "t.jsonl").read_text().splitlines()[0])
        ms = {s["stage"]: s["ms"] for s in row["stages"]}
        assert row["transcript"] == "close all but Chrome."
        assert ms["continued"] - ms["end_of_speech"] < 700          # counted from "Chrome", not from "but"
        assert next(s for s in row["stages"] if s["stage"] == "recorder_stop")["silence_ms"] == 300
    finally:
        trace.configure(None, enabled=True)
        trace.reset()
        await speaker.close()
