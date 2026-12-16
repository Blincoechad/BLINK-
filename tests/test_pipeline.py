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
    trace._current = None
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
        trace._current = None
        await speaker.close()
