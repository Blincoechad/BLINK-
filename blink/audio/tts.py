"""
Text-to-speech and playback.

Engines (each turns text into 16-bit PCM samples):
  - piper       FREE, local neural voice (default; British male voice, e.g. en_GB-alan-medium)
  - say         FREE, macOS built-in (`say -v Daniel`) — always-available fallback
  - elevenlabs  PAID optional upgrade (only if ELEVENLABS_API_KEY is set AND the budget allows)
Fallback order: elevenlabs -> piper -> say.

Speaker plays sentences back-to-back: while sentence 1 plays, sentence 2 is being
synthesised, so the voice flows while the LLM is still writing. stop() cuts audio
instantly (barge-in / "stand down"). Playback amplitude is sent to the orb as voice_level.
"""
from __future__ import annotations

import asyncio
import logging
import subprocess
import tempfile
import threading
import time
import wave
from pathlib import Path

import httpx
import numpy as np

from blink.audio.mic import level_for_ui
from blink.config import Settings, settings as default_settings
from blink.cost.tracker import estimate_cost, get_tracker
from blink.events import EventBus, bus as default_bus
from blink.state import State, StateMachine, machine as default_machine

log = logging.getLogger("blink.audio.tts")


# ============================================================================ engines
class PiperTTS:
    name = "piper"

    def __init__(self, cfg: Settings | None = None, voice: str | None = None) -> None:
        self.cfg = cfg or default_settings
        self.voice_name = voice or self.cfg.piper_voice
        self.model_path = self.cfg.models_dir / "piper" / f"{self.voice_name}.onnx"
        self._voice = None
        self._lock = threading.Lock()

    def available(self) -> bool:
        if not self.model_path.exists():
            return False
        try:
            import piper  # noqa: F401
            return True
        except ImportError:
            return False

    def _load(self):
        if self._voice is None:
            from piper import PiperVoice
            self._voice = PiperVoice.load(str(self.model_path))
        return self._voice

    def _synth_blocking(self, text: str) -> tuple[np.ndarray, int]:
        with self._lock:
            voice = self._load()
            rate = voice.config.sample_rate
            parts: list[np.ndarray] = []
            syn_config = None
            try:  # piper-tts >= 1.3
                from piper import SynthesisConfig
                syn_config = SynthesisConfig(length_scale=1.0 / max(0.5, self.cfg.tts_rate))
            except ImportError:
                pass
            if hasattr(voice, "synthesize") and syn_config is not None:
                for chunk in voice.synthesize(text, syn_config=syn_config):
                    parts.append(np.frombuffer(chunk.audio_int16_bytes, dtype=np.int16))
            else:  # piper-tts 1.2
                for raw in voice.synthesize_stream_raw(text, length_scale=1.0 / max(0.5, self.cfg.tts_rate)):
                    parts.append(np.frombuffer(raw, dtype=np.int16))
            audio = np.concatenate(parts) if parts else np.zeros(1, dtype=np.int16)
            return audio, rate

    async def synthesize(self, text: str) -> tuple[np.ndarray, int]:
        audio, rate = await asyncio.to_thread(self._synth_blocking, text)
        get_tracker().log("piper", self.voice_name, "tts", chars=len(text))
        return audio, rate


class SayTTS:
    name = "say"

    def __init__(self, cfg: Settings | None = None, voice: str | None = None) -> None:
        self.cfg = cfg or default_settings
        self.voice = voice or self.cfg.mac_say_voice

    def available(self) -> bool:
        return Path("/usr/bin/say").exists()

    async def synthesize(self, text: str) -> tuple[np.ndarray, int]:
        rate = 22050
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
            path = f.name
        try:
            proc = await asyncio.create_subprocess_exec(
                "say", "-v", self.voice, "-r", str(int(185 * self.cfg.tts_rate)), "-o", path,
                f"--data-format=LEI16@{rate}", text,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
            )
            _, err = await proc.communicate()
            if proc.returncode != 0:
                # Voice not installed? Try the system default voice.
                proc = await asyncio.create_subprocess_exec("say", "-o", path, f"--data-format=LEI16@{rate}", text)
                await proc.communicate()
            with wave.open(path) as w:
                audio = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
                rate = w.getframerate()
        finally:
            Path(path).unlink(missing_ok=True)
        get_tracker().log("say", self.voice, "tts", chars=len(text))
        return audio, rate


class ElevenLabsTTS:
    """PAID optional upgrade."""
    name = "elevenlabs"

    def __init__(self, cfg: Settings | None = None) -> None:
        self.cfg = cfg or default_settings

    def available(self) -> bool:
        if not (self.cfg.elevenlabs_api_key and self.cfg.elevenlabs_voice_id):
            return False
        return get_tracker().can_spend(estimate_cost("elevenlabs", chars=200))

    async def synthesize(self, text: str) -> tuple[np.ndarray, int]:
        rate = 22050
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.post(
                f"https://api.elevenlabs.io/v1/text-to-speech/{self.cfg.elevenlabs_voice_id}",
                params={"output_format": f"pcm_{rate}"},
                headers={"xi-api-key": self.cfg.elevenlabs_api_key, "Content-Type": "application/json"},
                json={"text": text, "model_id": "eleven_flash_v2_5"},
            )
            r.raise_for_status()
        get_tracker().log("elevenlabs", "eleven_flash_v2_5", "tts", chars=len(text))
        return np.frombuffer(r.content, dtype=np.int16), rate


class TTS:
    """Chooses the configured engine and falls back automatically."""

    def __init__(self, cfg: Settings | None = None) -> None:
        self.cfg = cfg or default_settings
        self.engines = {"elevenlabs": ElevenLabsTTS(self.cfg), "piper": PiperTTS(self.cfg), "say": SayTTS(self.cfg)}

    def order(self) -> list[str]:
        preferred = self.cfg.tts_engine if self.cfg.tts_engine in self.engines else "piper"
        chain = [preferred] + [e for e in ("elevenlabs", "piper", "say") if e != preferred]
        return [e for e in chain if self.engines[e].available()]

    @property
    def active(self) -> str:
        o = self.order()
        return o[0] if o else "none"

    async def warm_up(self) -> None:
        """Load the voice model now (Piper takes ~5 s the first time) so the first reply isn't slow."""
        try:
            await self.synthesize("Ready.")
        except Exception as e:
            log.warning("TTS warm-up failed: %s", e)

    async def synthesize(self, text: str) -> tuple[np.ndarray, int]:
        last: Exception | None = None
        for name in self.order():
            try:
                return await self.engines[name].synthesize(text)
            except Exception as e:
                log.warning("TTS %s failed: %s", name, e)
                last = e
        raise RuntimeError(f"no TTS engine worked: {last}")


# ============================================================================ playback
class _Playback:
    """Plays one int16 buffer through sounddevice, stoppable at any moment."""

    def __init__(self, audio: np.ndarray, rate: int) -> None:
        self.audio = audio
        self.rate = rate
        self.pos = 0
        self.done = threading.Event()
        self.stopped = False
        self._stream = None

    def start(self) -> None:
        import sounddevice as sd

        def callback(outdata, frames, time_info, status):
            if self.stopped:
                outdata[:] = 0
                raise sd.CallbackStop
            chunk = self.audio[self.pos:self.pos + frames]
            outdata[:len(chunk), 0] = chunk
            if len(chunk) < frames:
                outdata[len(chunk):, 0] = 0
                self.pos += len(chunk)
                raise sd.CallbackStop
            self.pos += frames

        self._stream = sd.OutputStream(samplerate=self.rate, channels=1, dtype="int16", callback=callback,
                                       finished_callback=self.done.set, blocksize=1024)
        self._stream.start()

    def level(self) -> float:
        window = self.audio[max(0, self.pos - 1024):self.pos + 1024].astype(np.float32) / 32768.0
        return float(np.sqrt(np.mean(window * window))) if window.size else 0.0

    def stop(self) -> None:
        self.stopped = True
        if self._stream is not None:
            try:
                self._stream.abort()
            except Exception:
                pass
        self.done.set()

    def close(self) -> None:
        if self._stream is not None:
            try:
                self._stream.close()
            except Exception:
                pass


class _AfplayPlayback:
    """Fallback when sounddevice isn't available: macOS `afplay`."""

    def __init__(self, audio: np.ndarray, rate: int) -> None:
        self.audio, self.rate = audio, rate
        self.done = threading.Event()
        self.started_at = 0.0
        self._proc: subprocess.Popen | None = None
        self._path = ""

    def start(self) -> None:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
            self._path = f.name
        with wave.open(self._path, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(self.rate)
            w.writeframes(self.audio.tobytes())
        self._proc = subprocess.Popen(["afplay", self._path])
        self.started_at = time.monotonic()
        threading.Thread(target=self._wait, daemon=True).start()

    def _wait(self) -> None:
        if self._proc:
            self._proc.wait()
        Path(self._path).unlink(missing_ok=True)
        self.done.set()

    def level(self) -> float:
        pos = int((time.monotonic() - self.started_at) * self.rate)
        window = self.audio[max(0, pos - 1024):pos + 1024].astype(np.float32) / 32768.0
        return float(np.sqrt(np.mean(window * window))) if window.size else 0.0

    def stop(self) -> None:
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()
        self.done.set()

    def close(self) -> None:
        pass


class Speaker:
    """
    Queue sentences with `await speaker.speak(text)` (returns immediately).
    `await speaker.wait_idle()` waits until everything has been said.
    `speaker.stop()` cuts off speech instantly and drops anything queued.
    """

    def __init__(self, tts: TTS | None = None, bus: EventBus | None = None, state: StateMachine | None = None) -> None:
        self.tts = tts or TTS()
        self.bus = bus or default_bus
        self.state = state or default_machine
        self._text_q: asyncio.Queue = asyncio.Queue()
        self._audio_q: asyncio.Queue = asyncio.Queue(maxsize=2)
        self._pending = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._gen = 0                 # bumps on stop(): in-flight audio from older generations is dropped
        self._current = None
        self._tasks: list[asyncio.Task] = []
        self.first_audio_at: float | None = None
        self.last_audio_end = 0.0      # time.monotonic() when playback last stopped (echo guard)
        self.silent = False           # --silent: go through every step but don't play audio (testing)
        self.use_sounddevice = True
        try:
            import sounddevice  # noqa: F401
        except (ImportError, OSError):
            self.use_sounddevice = False

    @property
    def speaking(self) -> bool:
        return not self._idle.is_set()

    @property
    def playback_level(self) -> float:
        return self._current.level() if self._current else 0.0

    def start(self) -> None:
        if not self._tasks:
            self._tasks = [asyncio.create_task(self._synth_loop()), asyncio.create_task(self._play_loop())]

    async def close(self) -> None:
        self.stop()
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []

    async def speak(self, text: str) -> None:
        text = text.strip()
        if not text:
            return
        self.start()
        self._pending += 1
        self._idle.clear()
        await self._text_q.put((self._gen, text))

    async def wait_idle(self, timeout: float | None = None) -> None:
        try:
            await asyncio.wait_for(self._idle.wait(), timeout)
        except asyncio.TimeoutError:
            pass

    def stop(self) -> None:
        """Barge-in / stand down: silence now, forget the queue."""
        self._gen += 1
        for q in (self._text_q, self._audio_q):
            while not q.empty():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    break
        if self._current:
            self._current.stop()
        self._pending = 0
        self._idle.set()
        self.last_audio_end = time.monotonic()
        self.bus.emit("voice_level", {"level": 0.0})

    def _done_one(self) -> None:
        self._pending = max(0, self._pending - 1)
        if self._pending == 0:
            self._idle.set()
            self.bus.emit("voice_level", {"level": 0.0})
            self.bus.emit("speech_idle", {})        # nothing left to say (a running screen job takes the orb back)

    async def _synth_loop(self) -> None:
        while True:
            gen, text = await self._text_q.get()
            if gen != self._gen:
                continue
            try:
                audio, rate = await self.tts.synthesize(text)
            except Exception as e:
                log.error("TTS failed: %s", e)
                if gen == self._gen:
                    self._done_one()
                continue
            if gen == self._gen:
                await self._audio_q.put((gen, audio, rate, text))

    async def _play_loop(self) -> None:
        while True:
            gen, audio, rate, text = await self._audio_q.get()
            if gen != self._gen:
                continue
            self.state.set(State.SPEAKING)
            if self.silent:
                log.info("(silent) %s", text)
                if self.first_audio_at is None:
                    self.first_audio_at = time.time()
                await asyncio.sleep(min(0.3, len(audio) / rate))
                if gen == self._gen:
                    self._done_one()
                continue
            pb = _Playback(audio, rate) if self.use_sounddevice else _AfplayPlayback(audio, rate)
            self._current = pb
            try:
                pb.start()
            except Exception as e:
                log.warning("sounddevice playback failed (%s); using afplay", e)
                self.use_sounddevice = False
                pb = _AfplayPlayback(audio, rate)
                self._current = pb
                pb.start()
            if self.first_audio_at is None:
                self.first_audio_at = time.time()
            while not pb.done.is_set():
                self.bus.emit("voice_level", {"level": level_for_ui(pb.level())})
                await asyncio.sleep(0.05)
            pb.close()
            self.last_audio_end = time.monotonic()
            self._current = None
            if gen == self._gen:
                self._done_one()


# ============================================================================ voice comparison
async def _compare() -> None:
    """python -m blink.audio.tts --compare : hear each free British voice, then set PIPER_VOICE / TTS_ENGINE."""
    line = "Good evening, sir. It's seventy-four degrees in Lakeland, and your next class starts at four."
    candidates = [PiperTTS(voice="en_GB-alan-medium"), PiperTTS(voice="en_GB-northern_english_male-medium"),
                  SayTTS(voice="Daniel")]
    speaker = Speaker(TTS())
    for i, eng in enumerate(candidates, 1):
        label = getattr(eng, "voice_name", None) or f"macOS say -v {eng.voice}"
        if not eng.available():
            print(f"{i}. {label}: not available")
            continue
        print(f"{i}. {label}")
        audio, rate = await eng.synthesize(line)
        pb = _Playback(audio, rate) if speaker.use_sounddevice else _AfplayPlayback(audio, rate)
        pb.start()
        while not pb.done.is_set():
            await asyncio.sleep(0.05)
        pb.close()
        await asyncio.sleep(0.6)
    print("\nPick one in .env:  TTS_ENGINE=piper + PIPER_VOICE=<name>   or   TTS_ENGINE=say")


if __name__ == "__main__":
    import sys
    if "--compare" in sys.argv:
        asyncio.run(_compare())
