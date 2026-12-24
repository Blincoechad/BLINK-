"""Voice pipeline pieces, tested with synthetic audio — no microphone or speakers needed."""
import asyncio
import dataclasses
import threading

import numpy as np
import pytest

from blink.audio import tts as tts_mod
from blink.audio.bargein import BargeInDetector
from blink.audio.mic import FRAME_SAMPLES, rms
from blink.audio.stt import clean_transcript, to_wav_bytes
from blink.audio.vad import VAD, record_utterance
from blink.events import EventBus
from blink.state import StateMachine


class EnergyVAD(VAD):
    """Deterministic VAD for tests: loud frame = speech."""
    def __init__(self):
        self._vad = None
        self.energy_threshold = 0.05


def tone(amplitude: float) -> np.ndarray:
    t = np.arange(FRAME_SAMPLES) / 16000
    return (np.sin(2 * np.pi * 220 * t) * amplitude * 32767).astype(np.int16)


SILENCE = np.zeros(FRAME_SAMPLES, dtype=np.int16)


async def test_record_utterance_stops_after_silence():
    q = asyncio.Queue()
    for _ in range(5):
        q.put_nowait(SILENCE)
    for _ in range(30):                 # 900 ms of "speech"
        q.put_nowait(tone(0.3))
    for _ in range(30):                 # 900 ms of silence (> 700 ms)
        q.put_nowait(SILENCE)
    audio = await record_utterance(q, EnergyVAD(), silence_ms=700)
    assert audio is not None
    assert 0.8 < len(audio) / 16000 < 1.6


async def test_record_utterance_times_out_without_speech():
    q = asyncio.Queue()
    for _ in range(40):
        q.put_nowait(SILENCE)
    assert await record_utterance(q, EnergyVAD(), start_timeout=0.01) is None


def test_barge_in_ignores_own_echo_but_hears_chad():
    d = BargeInDetector(EnergyVAD(), echo_factor=2.5, sustain_ms=240)
    # BLINK playing at rms ~0.1; mic hears its echo at similar level -> no trigger
    assert not any(d.feed(tone(0.12), playback_level=0.1) for _ in range(20))
    d.reset()
    # Chad speaks much louder than the echo for > 240 ms -> trigger
    assert any(d.feed(tone(0.6), playback_level=0.1) for _ in range(12))


def test_rms_and_wav():
    assert rms(SILENCE) == 0.0
    assert to_wav_bytes(tone(0.2))[:4] == b"RIFF"


def test_whisper_hallucinations_dropped():
    assert clean_transcript(" [BLANK_AUDIO] ") == ""
    assert clean_transcript("Thank you.") == ""
    assert clean_transcript(" What's the\nweather? ") == "What's the weather?"


# ---------------------------------------------------------------- Speaker (sentence-chunked TTS)
class FakeEngine:
    name = "fake"

    def __init__(self, fail=False):
        self.fail = fail
        self.said = []

    def available(self):
        return True

    async def synthesize(self, text):
        if self.fail:
            raise RuntimeError("boom")
        self.said.append(text)
        return np.full(2205, 1000, dtype=np.int16), 22050    # 0.1 s


class FakePlayback:
    played = []

    def __init__(self, audio, rate):
        self.audio, self.done = audio, threading.Event()

    def start(self):
        FakePlayback.played.append(len(self.audio))
        threading.Timer(0.1, self.done.set).start()

    def level(self):
        return 0.1

    def stop(self):
        self.done.set()

    def close(self):
        pass


@pytest.fixture
def speaker(monkeypatch):
    monkeypatch.setattr(tts_mod, "_Playback", FakePlayback)
    FakePlayback.played = []
    t = tts_mod.TTS()
    eng = FakeEngine()
    t.engines = {"piper": eng, "say": FakeEngine(), "elevenlabs": FakeEngine()}
    t.order = lambda: ["piper", "say"]
    sp = tts_mod.Speaker(t, bus=EventBus(), state=StateMachine(EventBus()))
    sp.use_sounddevice = True
    sp.engine = eng
    return sp


async def test_speaker_plays_sentences_in_order(speaker):
    for s in ["One.", "Two.", "Three."]:
        await speaker.speak(s)
    await speaker.wait_idle(5)
    assert speaker.engine.said == ["One.", "Two.", "Three."]
    assert len(FakePlayback.played) == 3 and not speaker.speaking
    await speaker.close()


async def test_speaker_stop_drops_queue(speaker):
    for s in ["One.", "Two.", "Three.", "Four."]:
        await speaker.speak(s)
    await asyncio.sleep(0.05)
    speaker.stop()
    await asyncio.sleep(0.3)
    assert len(FakePlayback.played) <= 2 and not speaker.speaking
    await speaker.close()


async def test_tts_falls_back_when_engine_fails():
    t = tts_mod.TTS()
    good = FakeEngine()
    t.engines = {"piper": FakeEngine(fail=True), "say": good, "elevenlabs": FakeEngine()}
    t.order = lambda: ["piper", "say"]
    await t.synthesize("hello")
    assert good.said == ["hello"]


def test_paid_tts_off_without_budget(cfg):
    import dataclasses
    el = tts_mod.ElevenLabsTTS(dataclasses.replace(cfg, elevenlabs_api_key="k", elevenlabs_voice_id="v"))
    assert not el.available()


# ----------------------------------------------------------------------------- "Blink" wake word (whisper)
from blink.audio.mic import MicStream  # noqa: E402
from blink.audio.wakeword import WhisperWakeWord, load_wake_word  # noqa: E402


@pytest.mark.parametrize("heard, request_text", [
    ("Blink.", ""),
    ("Blink!", ""),
    ("Blink. What time is it?", "What time is it?"),
    ("Hey Blink, what's the weather?", "What's the weather?"),
    ("Hey, Blink. What's the weather?", "What's the weather?"),
    ("OK Blink open mail", "Open mail"),
    ("bling, open safari", "Open safari"),   # common whisper spelling
])
def test_whisper_wake_word_hears_name_first(cfg, heard, request_text):
    assert WhisperWakeWord(cfg).match(heard) == (True, request_text)


@pytest.mark.parametrize("heard", [
    "Don't blink or you'll miss it.", "I need a blank sheet of paper.", "Link the file to the drive.",
    "What time is it?", "hey", "",
])
def test_whisper_wake_word_ignores_other_speech(cfg, heard):
    assert WhisperWakeWord(cfg).match(heard) == (False, "")


def test_wake_engine_choice(cfg):
    assert isinstance(load_wake_word(dataclasses.replace(cfg, wake_engine="whisper")), WhisperWakeWord)
    custom = WhisperWakeWord(dataclasses.replace(cfg, wake_phrase="hey computer"))
    assert custom.match("Hey computer, lights on.") == (True, "Lights on.")
    assert custom.match("Computer, lights on.") == (False, "")


def test_mic_warns_once_on_digital_silence():
    bus = EventBus()
    alerts = []
    bus.on("alert", lambda _ev, d: alerts.append(d))
    mic = MicStream(bus)
    zero = np.zeros(FRAME_SAMPLES, dtype=np.int16)
    for _ in range(250):
        mic._check_silent(zero)
    assert len(alerts) == 1 and "Microphone" in alerts[0]["text"]
    mic._check_silent(np.ones(FRAME_SAMPLES, dtype=np.int16))
    assert not mic._warned_silent


def test_wake_ignores_blinks_own_voice(cfg):
    """BLINK's greeting ("BLINK online…") from the speakers must not wake it."""
    import time
    import types
    from blink.audio.pipeline import VoicePipeline
    vp = VoicePipeline(types.SimpleNamespace(on_kill=None), cfg=cfg)
    clip = np.zeros(16000 * 2, dtype=np.int16)                    # a 2 s clip that just ended
    vp.speaker.last_audio_end = time.monotonic() - 1.0             # BLINK stopped talking 1 s ago
    assert vp._overlaps_own_voice(clip)
    vp.speaker.last_audio_end = time.monotonic() - 10.0            # long before the clip
    assert not vp._overlaps_own_voice(clip)


# ---- 3 s pause wait + room-noise tolerance (VAD_SILENCE_MS=3000, VAD_NOISE_TOLERANCE=0.1)
async def _record(frames, **kw):
    from blink.audio.vad import record_utterance
    q = asyncio.Queue()
    for f in frames:
        q.put_nowait(f)
    return await record_utterance(q, EnergyVAD(), start_timeout=1.0, **kw)


async def test_pause_shorter_than_the_wait_keeps_one_utterance():
    # "open my ... (2 s pause) ... website folder": with a 3 s wait it is one recording
    frames = [tone(0.3)] * 30 + [SILENCE] * 66 + [tone(0.3)] * 30 + [SILENCE] * 110
    audio = await _record(frames, silence_ms=3000, noise_tolerance=0.1)
    assert audio is not None and len(audio) / 16000 > 3.5        # both halves are in it


async def test_short_wait_still_splits_at_a_pause():
    frames = [tone(0.3)] * 30 + [SILENCE] * 66 + [tone(0.3)] * 30 + [SILENCE] * 30
    audio = await _record(frames, silence_ms=700)
    assert audio is not None and len(audio) / 16000 < 1.6        # only the first half


async def test_room_noise_does_not_keep_the_recording_open():
    # 1 s of speech, then "silence" with a noise blip every 12 frames (a fan / TV)
    noisy = ([SILENCE] * 11 + [tone(0.3)]) * 40
    audio = await _record([tone(0.3)] * 33 + noisy, silence_ms=3000, noise_tolerance=0.1, max_seconds=15)
    assert audio is not None and len(audio) / 16000 < 2.0        # ended ~3 s after speech, trimmed


async def test_without_tolerance_noise_runs_to_the_limit():
    noisy = ([SILENCE] * 11 + [tone(0.3)]) * 40
    audio = await _record([tone(0.3)] * 33 + noisy, silence_ms=3000, noise_tolerance=0.0, max_seconds=6)
    assert audio is not None and len(audio) / 16000 > 5.5        # the old behaviour, kept when tolerance=0


async def test_talking_again_inside_the_window_continues():
    # a pause with real speech resuming at 2.5 s must not be treated as silence
    frames = [tone(0.3)] * 30 + [SILENCE] * 83 + [tone(0.3)] * 20 + [SILENCE] * 110
    audio = await _record(frames, silence_ms=3000, noise_tolerance=0.1)
    assert audio is not None and len(audio) / 16000 > 4.0


def test_noise_tolerance_setting_defaults_on(cfg):
    assert cfg.vad_noise_tolerance == 0.1


# ---- background sound is ignored during the pause (VAD_PAUSE_VOICE_RATIO=0.4)
BACKGROUND = 0.09          # a TV/music level the energy VAD calls "speech" (threshold 0.05)


async def test_background_sound_in_the_pause_is_ignored():
    frames = [tone(0.4)] * 40 + [tone(BACKGROUND)] * 300            # 1.2 s voice, then 9 s of TV
    audio = await _record(frames, silence_ms=3000, noise_tolerance=0.1, pause_voice_ratio=0.4, max_seconds=15)
    assert audio is not None and len(audio) / 16000 < 2.0          # ended 3 s after he stopped


async def test_background_sound_keeps_it_open_when_the_setting_is_off():
    frames = [tone(0.4)] * 40 + [tone(BACKGROUND)] * 300
    audio = await _record(frames, silence_ms=3000, noise_tolerance=0.1, pause_voice_ratio=0.0, max_seconds=6)
    assert audio is not None and len(audio) / 16000 > 5.5


async def test_his_voice_after_a_pause_over_background_still_continues():
    # voice, 2 s of TV only, voice again (a bit quieter), then TV
    frames = ([tone(0.4)] * 40 + [tone(BACKGROUND)] * 66 + [tone(0.3)] * 30 + [tone(BACKGROUND)] * 300)
    audio = await _record(frames, silence_ms=3000, noise_tolerance=0.1, pause_voice_ratio=0.4, max_seconds=15)
    assert audio is not None and 4.0 < len(audio) / 16000 < 5.0    # both parts kept, TV tail trimmed


async def test_background_before_he_speaks_does_not_set_a_low_bar():
    frames = [tone(BACKGROUND)] * 20 + [tone(0.4)] * 40 + [tone(BACKGROUND)] * 300
    audio = await _record(frames, silence_ms=3000, noise_tolerance=0.1, pause_voice_ratio=0.4, max_seconds=15)
    assert audio is not None and len(audio) / 16000 < 2.8


def test_pause_voice_ratio_defaults_on(cfg):
    assert cfg.vad_pause_voice_ratio == 0.4


@pytest.mark.parametrize("heard, said", [
    ("(door slams)", ""), ("(dramatic music)", ""), ("[MUSIC PLAYING]", ""), ("*sighs*", ""), ("♪ ♪", ""),
    ("♪ (upbeat music) ♪", ""), ("...", ""), ("(coughs) Thank you.", ""),
    ("They're all nice. (crowd chattering)", "They're all nice."),
    ("[door closes] Open Safari.", "Open Safari."), ("Open (coughs) Safari .", "Open Safari."),
    ("(music) Blink, what time is it?", "Blink, what time is it?"),
    ("What's 5 * 3 * 2?", "What's 5 * 3 * 2?"), ("Yes.", "Yes."), ("Volume 40%.", "Volume 40%."),
])
def test_sounds_are_not_words(heard, said):
    from blink.audio.stt import clean_transcript
    assert clean_transcript(heard) == said


# ---------------------------------------------------------------- whisper-server comes back by itself
async def _whisper(cfg, monkeypatch, starts):
    """A WhisperCppSTT with no real server: `starts` says whether each start attempt works."""
    from blink.audio import stt
    w = stt.WhisperCppSTT(cfg)
    w.server_bin, w.tries = "whisper-server", 0
    monkeypatch.setattr(stt, "RESTART_DELAYS_S", (0.02, 0.05))

    async def start():
        w.tries += 1
        w._server_ok = starts[min(w.tries, len(starts)) - 1]

    async def cli(wav, prompt=""):
        return "from the slow one"

    class Down:
        def __init__(self, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, *a, **kw): raise stt.httpx.ConnectError("refused")
    monkeypatch.setattr(w, "start", start)
    monkeypatch.setattr(w, "_cli", cli)
    monkeypatch.setattr(stt.httpx, "AsyncClient", Down)
    w._server_ok = True
    return w


async def test_whisper_server_is_restarted_after_a_failure(cfg, monkeypatch):
    w = await _whisper(cfg, monkeypatch, [False, True])
    text = await w.transcribe(np.zeros(1600, dtype=np.int16), track=False)
    assert text == "from the slow one" and w.tries == 0         # he isn't kept waiting for the restart
    await asyncio.wait_for(w._reviver, 2)
    assert w.tries == 2 and w._server_ok
    await w.stop()


async def test_whisper_restarts_end_when_blink_stops(cfg, monkeypatch):
    w = await _whisper(cfg, monkeypatch, [False])
    await w.transcribe(np.zeros(1600, dtype=np.int16), track=False)
    await w.stop()
    tries = w.tries
    await asyncio.sleep(0.15)
    assert w.tries == tries and w._reviver is None
