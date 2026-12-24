"""One full voice turn with synthetic audio: listen -> STT -> agent -> spoken reply."""
import asyncio

from blink.audio.pipeline import VoicePipeline
from tests.fakes import text_turn
from tests.test_agent import make_agent, reg  # noqa: F401  (fixture)
from tests.test_audio import SILENCE, EnergyVAD, speaker, tone  # noqa: F401  (fixture)


class FakeSTT:
    def __init__(self, text):
        self.text, self.heard = text, []

    def available(self):
        return True

    async def transcribe(self, audio):
        self.heard.append(len(audio))
        return self.text


async def test_voice_turn_end_to_end(cfg, tracker, reg, speaker):  # noqa: F811
    agent, groq, _ = make_agent(cfg, tracker, reg, [text_turn("It's sunny, sir. Seventy-four degrees.")])
    p = VoicePipeline(agent, mic=False, cfg=cfg)
    p.vad = EnergyVAD()
    p.stt = FakeSTT("what's the weather")
    p.speaker = speaker
    frames = asyncio.Queue()

    async def live_mic():   # frames arrive after listening starts, like a real microphone
        await asyncio.sleep(0.05)
        for f in [tone(0.3)] * 25 + [SILENCE] * 30:
            frames.put_nowait(f)

    feeder = asyncio.create_task(live_mic())
    await p._listen_and_respond(frames)
    await feeder
    assert p.stt.heard, "audio should reach STT"
    assert groq.calls[0]["messages"][-1]["content"] == "what's the weather"
    assert speaker.engine.said == ["It's sunny, sir.", "Seventy-four degrees."]   # sentence-chunked
    await speaker.close()


async def test_voice_turn_writes_one_trace_line(cfg, tracker, reg, speaker, tmp_path):  # noqa: F811
    import json

    from blink import trace
    path = tmp_path / "turns.jsonl"
    trace.configure(path, enabled=True)
    trace.reset()
    try:
        agent, _, _ = make_agent(cfg, tracker, reg, [text_turn("It's sunny, sir.")])
        p = VoicePipeline(agent, mic=False, cfg=cfg)
        p.vad, p.stt, p.speaker = EnergyVAD(), FakeSTT("what's the weather"), speaker
        frames = asyncio.Queue()

        async def live_mic():
            await asyncio.sleep(0.05)
            for f in [tone(0.3)] * 25 + [SILENCE] * 30:
                frames.put_nowait(f)

        feeder = asyncio.create_task(live_mic())
        await p._listen_and_respond(frames)
        await feeder
        [row] = [json.loads(x) for x in path.read_text().splitlines()]
        stages = [s["stage"] for s in row["stages"]]
        for want in ("end_of_speech", "audio", "transcript", "brain_start", "reply", "first_audio"):
            assert want in stages, stages
        assert row["transcript"] == "what's the weather" and row["provider"] == "groq"
        assert next(s for s in row["stages"] if s["stage"] == "audio")["audio_s"] > 0.5
    finally:
        trace.configure(None, enabled=True)
        trace.reset()
        await speaker.close()


class SeqSTT(FakeSTT):
    """Returns one transcript per utterance, in order."""

    def __init__(self, texts):
        super().__init__("")
        self.texts = list(texts)

    async def transcribe(self, audio):
        self.heard.append(len(audio))
        return self.texts.pop(0)


async def _talk(frames, stt, after_heard):
    """Speak one utterance once STT has heard `after_heard` clips and BLINK has had time to reply."""
    from blink.state import State, machine
    while len(stt.heard) < after_heard:
        await asyncio.sleep(0.01)
    if after_heard:             # wait for BLINK to finish its reply and open the follow-up window
        while machine.state != State.LISTENING:
            await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    for f in [tone(0.3)] * 25 + [SILENCE] * 30:
        frames.put_nowait(f)


def _follow_up_pipeline(cfg, tracker, reg, speaker, turns, texts, **over):  # noqa: F811
    import dataclasses
    c = dataclasses.replace(cfg, follow_up_seconds=0.6, vad_silence_ms=300, **over)
    agent, groq, _ = make_agent(c, tracker, reg, turns)
    p = VoicePipeline(agent, mic=False, cfg=c)
    p.vad, p.stt, p.speaker = EnergyVAD(), SeqSTT(texts), speaker
    return p, groq


async def test_always_mode_listens_after_a_plain_answer(cfg, tracker, reg, speaker):  # noqa: F811
    p, groq = _follow_up_pipeline(cfg, tracker, reg, speaker,
                                  [text_turn("It's sunny, sir."), text_turn("Rain tomorrow, sir.")],
                                  ["what's the weather", "and tomorrow"], follow_up_mode="always")
    frames = asyncio.Queue()
    feed = asyncio.gather(_talk(frames, p.stt, 0), _talk(frames, p.stt, 1))
    await p._listen_and_respond(frames)
    await feed
    assert [c["messages"][-1]["content"] for c in groq.calls] == ["what's the weather", "and tomorrow"]
    assert speaker.engine.said == ["It's sunny, sir.", "Rain tomorrow, sir."]
    await speaker.close()


async def test_thanks_ends_the_conversation(cfg, tracker, reg, speaker):  # noqa: F811
    p, groq = _follow_up_pipeline(cfg, tracker, reg, speaker, [text_turn("It's sunny, sir.")],
                                  ["what's the weather", "thanks, that's all"], follow_up_mode="always")
    frames = asyncio.Queue()
    feed = asyncio.gather(_talk(frames, p.stt, 0), _talk(frames, p.stt, 1))
    started = asyncio.get_running_loop().time()
    await p._listen_and_respond(frames)
    await feed
    assert len(groq.calls) == 1 and speaker.engine.said[-1] == "Very good, sir."
    assert p.agent.conversation_over
    # it returned right after the dismissal, without opening another listening window
    assert asyncio.get_running_loop().time() - started < 3
    await speaker.close()


async def test_questions_mode_waits_for_wake_word_after_a_statement(cfg, tracker, reg, speaker):  # noqa: F811
    p, groq = _follow_up_pipeline(cfg, tracker, reg, speaker, [text_turn("It's sunny, sir.")],
                                  ["what's the weather"], follow_up_mode="questions")
    frames = asyncio.Queue()
    feed = asyncio.create_task(_talk(frames, p.stt, 0))
    await p._listen_and_respond(frames)
    await feed
    assert not p._wants_follow_up(0)
    await speaker.close()


def test_follow_up_cap_and_off(cfg, tracker, reg, speaker):  # noqa: F811
    p, _ = _follow_up_pipeline(cfg, tracker, reg, speaker, [], [], follow_up_mode="always", follow_up_max=2)
    assert p._wants_follow_up(0) and p._wants_follow_up(1) and not p._wants_follow_up(2)
    p.cfg = __import__("dataclasses").replace(p.cfg, follow_up_mode="off")
    assert not p._wants_follow_up(0)


async def _pending_text(p, texts):
    """A read-back is waiting; `texts` are what STT hears next, one per utterance."""
    from blink.agent import PendingAction
    p.stt.texts = list(texts)
    p.agent.pending = PendingAction(call={"id": "1", "name": "send_text", "arguments": {"to": "Mom", "message": "hi"}},
                                    readback="Shall I send it, sir?", route="private")
    frames = asyncio.Queue()

    async def live():
        for i in range(len(texts)):
            while len(p.stt.heard) < i:
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.05)
            for f in [tone(0.3)] * 25 + [SILENCE] * 15:
                frames.put_nowait(f)
    await asyncio.gather(live(), p._listen_and_respond(frames))


async def test_noise_neither_cancels_nor_confirms(cfg, tracker, reg, speaker):  # noqa: F811
    p, _ = _follow_up_pipeline(cfg, tracker, reg, speaker, [], [])
    await _pending_text(p, ["", "yes, send it"])          # "(door slams)" is cleaned to ""
    assert reg.executed == [("send_text", "Mom", "hi")] and speaker.engine.said == ["Sent, sir."]
    await speaker.close()


async def test_noise_twice_leaves_the_question_open(cfg, tracker, reg, speaker):  # noqa: F811
    p, _ = _follow_up_pipeline(cfg, tracker, reg, speaker, [], [])
    await _pending_text(p, ["", ""])                      # only one extra listen, then back to waiting for "Blink"
    assert reg.executed == [] and speaker.engine.said == [] and p.agent.pending is not None
    await speaker.close()
