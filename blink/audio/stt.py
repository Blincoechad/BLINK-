"""
Speech-to-text.

Default (FREE, local): whisper.cpp.
  - Preferred: a long-running `whisper-server` with the model kept in memory (no reload per turn).
  - Fallback: `whisper-cli` per utterance.
Optional (PAID): Deepgram — used only if DEEPGRAM_API_KEY is set AND the daily budget allows.

Models live in models/ (ggml-base.en.bin, ggml-tiny.en.bin). Download them with
`./scripts/download_models.sh` and compare speed with `python -m blink.audio.stt --benchmark`.
"""
from __future__ import annotations

import asyncio
import io
import logging
import re
import shutil
import socket
import tempfile
import time
import wave
from pathlib import Path

import httpx
import numpy as np

from blink.audio.mic import SAMPLE_RATE
from blink.config import Settings, settings as default_settings
from blink.cost.tracker import estimate_cost, get_tracker

log = logging.getLogger("blink.audio.stt")

WHISPER_PORT = 8178
RESTART_DELAYS_S = (2, 10, 30, 60, 300)      # waits before each attempt to bring whisper-server back
HALLUCINATIONS = {"", "you", "thank you.", "thanks for watching!", "[blank_audio]", "(silence)", "[ silence ]",
                  "[music]", "(music)", "bye.", "."}


def to_wav_bytes(audio: np.ndarray, rate: int = SAMPLE_RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(audio.astype(np.int16).tobytes())
    return buf.getvalue()


# Whisper writes sounds as "(door slams)", "[MUSIC]", "*sighs*" or music notes. None of it was said by him.
SOUNDS_RE = re.compile(r"\([^()]*\)|\[[^\[\]]*\]|\*(?=\S)[^*]+(?<=\S)\*|[♩♪♫♬🎵🎶]")


def clean_transcript(text: str) -> str:
    """Only the words he said; "" when there are none (noise, music, whisper's stock phrases for silence)."""
    text = " ".join(text.split())
    if text.lower() in HALLUCINATIONS:
        return ""
    text = re.sub(r"\s+([.,!?])", r"\1", " ".join(SOUNDS_RE.sub(" ", text).split()))
    if text.lower() in HALLUCINATIONS or not any(ch.isalnum() for ch in text):
        return ""
    return text


def _find_bin(name: str) -> str | None:
    """PATH, Homebrew, or the copy built inside the project (vendor/whisper.cpp, see scripts/build_whisper.sh)."""
    if Path(name).is_absolute():
        return name if Path(name).exists() else None
    local = default_settings.root / "vendor" / "whisper.cpp" / "build" / "bin" / name
    candidates = (local, Path("/usr/local/bin") / name, Path("/opt/homebrew/bin") / name)
    return shutil.which(name) or next((str(p) for p in candidates if p.exists()), None)


class WhisperCppSTT:
    name = "whisper_cpp"

    def __init__(self, cfg: Settings | None = None, model: str | None = None) -> None:
        self.cfg = cfg or default_settings
        self.model_name = model or self.cfg.whisper_model
        self.model_path = self.cfg.models_dir / f"ggml-{self.model_name}.bin"
        self.cli = _find_bin(self.cfg.whisper_cpp_path) or _find_bin("whisper-cli") or _find_bin("whisper-cpp")
        self.server_bin = _find_bin("whisper-server")
        self._server: asyncio.subprocess.Process | None = None
        self._server_ok = False
        self._reviver: asyncio.Task | None = None
        self._failures = 0              # in a row; picks the delay

    def available(self) -> bool:
        return self.model_path.exists() and bool(self.cli or self.server_bin)

    def problem(self) -> str:
        if not (self.cli or self.server_bin):
            return "whisper.cpp isn't installed (brew install whisper-cpp)"
        if not self.model_path.exists():
            return f"whisper model missing: {self.model_path.name} (run ./scripts/download_models.sh)"
        return ""

    async def start(self) -> None:
        """Launch whisper-server so the model stays loaded between turns."""
        if not self.server_bin or not self.model_path.exists() or self._server_ok:
            return
        if _port_open(WHISPER_PORT):
            self._server_ok = True   # one is already running (e.g. previous BLINK)
            return
        self._server = await asyncio.create_subprocess_exec(
            self.server_bin, "-m", str(self.model_path), "-t", str(self.cfg.whisper_threads),
            "--host", "127.0.0.1", "--port", str(WHISPER_PORT), "-l", "en", "-nt",
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )
        for _ in range(60):   # wait up to ~6 s for the model to load
            if _port_open(WHISPER_PORT):
                self._server_ok = True
                log.info("whisper-server ready (%s)", self.model_name)
                return
            await asyncio.sleep(0.1)
        log.warning("whisper-server didn't start; using whisper-cli per utterance")
        self._revive_later()

    async def stop(self) -> None:
        if self._reviver:
            self._reviver.cancel()
            await asyncio.gather(self._reviver, return_exceptions=True)
            self._reviver = None
        await self._end_server()

    async def _end_server(self) -> None:
        if self._server and self._server.returncode is None:
            self._server.terminate()
            try:
                await asyncio.wait_for(self._server.wait(), 3)
            except asyncio.TimeoutError:
                self._server.kill()
        self._server_ok = False

    def _revive_later(self) -> None:
        """Bring whisper-server back in the background; whisper-cli (slower) does the work meanwhile."""
        if self.server_bin and (self._reviver is None or self._reviver.done()):
            self._reviver = asyncio.create_task(self._revive())

    async def _revive(self) -> None:
        while not self._server_ok:
            delay = RESTART_DELAYS_S[min(self._failures, len(RESTART_DELAYS_S) - 1)]
            self._failures += 1
            await asyncio.sleep(delay)
            log.info("restarting whisper-server (attempt %d)", self._failures)
            try:
                await self._end_server()
                await self.start()
            except OSError as e:
                log.warning("whisper-server couldn't be restarted: %s", e)

    async def transcribe(self, audio: np.ndarray, prompt: str = "", track: bool = True) -> str:
        """`prompt` biases the vocabulary (e.g. the wake word); `track=False` skips the usage log."""
        started = time.time()
        wav = to_wav_bytes(audio)
        text = ""
        if self._server_ok:
            try:
                async with httpx.AsyncClient(timeout=30) as c:
                    data = {"response_format": "json", "temperature": "0.0"}
                    if prompt:
                        data["prompt"] = prompt
                    r = await c.post(f"http://127.0.0.1:{WHISPER_PORT}/inference",
                                     files={"file": ("audio.wav", wav, "audio/wav")}, data=data)
                    r.raise_for_status()
                    text = r.json().get("text", "")
                    self._failures = 0
            except (httpx.HTTPError, ValueError) as e:
                log.warning("whisper-server failed (%s); falling back to whisper-cli", e)
                self._server_ok = False
                self._revive_later()
        if not self._server_ok and not text:
            text = await self._cli(wav, prompt)
        if track:
            get_tracker().log("whisper_cpp", self.model_name, "stt", seconds=len(audio) / SAMPLE_RATE)
        log.debug("whisper %.0f ms", (time.time() - started) * 1000)
        return clean_transcript(text)

    async def _cli(self, wav: bytes, prompt: str = "") -> str:
        if not self.cli:
            raise RuntimeError(self.problem())
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
            f.write(wav)
            path = f.name
        try:
            args = [self.cli, "-m", str(self.model_path), "-f", path, "-t", str(self.cfg.whisper_threads),
                    "-l", "en", "-nt", "-np"]
            if prompt:
                args += ["--prompt", prompt]
            proc = await asyncio.create_subprocess_exec(
                *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            )
            out, _ = await asyncio.wait_for(proc.communicate(), 60)
            return out.decode(errors="ignore")
        finally:
            Path(path).unlink(missing_ok=True)


class DeepgramSTT:
    """PAID optional upgrade."""
    name = "deepgram"

    def __init__(self, cfg: Settings | None = None) -> None:
        self.cfg = cfg or default_settings

    def available(self) -> bool:
        if not self.cfg.deepgram_api_key:
            return False
        return get_tracker().can_spend(estimate_cost("deepgram", seconds=30))

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    async def transcribe(self, audio: np.ndarray) -> str:
        secs = len(audio) / SAMPLE_RATE
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.post("https://api.deepgram.com/v1/listen", params={"model": "nova-3", "smart_format": "true"},
                             headers={"Authorization": f"Token {self.cfg.deepgram_api_key}", "Content-Type": "audio/wav"},
                             content=to_wav_bytes(audio))
            r.raise_for_status()
            data = r.json()
        get_tracker().log("deepgram", "nova-3", "stt", seconds=secs)
        alt = data["results"]["channels"][0]["alternatives"][0]
        return clean_transcript(alt.get("transcript", ""))


class STT:
    """Picks Deepgram (if paid upgrade enabled) else whisper.cpp, falling back on errors."""

    def __init__(self, cfg: Settings | None = None) -> None:
        self.cfg = cfg or default_settings
        self.whisper = WhisperCppSTT(self.cfg)
        self.deepgram = DeepgramSTT(self.cfg)

    def available(self) -> bool:
        return self.whisper.available() or self.deepgram.available()

    def problem(self) -> str:
        return "" if self.available() else self.whisper.problem()

    async def start(self) -> None:
        await self.whisper.start()

    async def stop(self) -> None:
        await self.whisper.stop()

    async def transcribe(self, audio: np.ndarray) -> str:
        if self.deepgram.available():
            try:
                return await self.deepgram.transcribe(audio)
            except Exception as e:
                log.warning("Deepgram failed (%s); using whisper.cpp", e)
        return await self.whisper.transcribe(audio)


def _port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.1)
        return s.connect_ex(("127.0.0.1", port)) == 0


# ----------------------------------------------------------------------------- benchmark
async def _benchmark() -> None:
    """Compare tiny.en vs base.en on a sample made with macOS `say` (or a WAV you pass)."""
    import subprocess
    import sys
    sample = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(tempfile.gettempdir()) / "blink_bench.wav"
    phrase = "Hey Blink, what's the weather going to be like tomorrow afternoon in Lakeland?"
    if len(sys.argv) <= 2:
        subprocess.run(["say", "-v", "Samantha", "-o", str(sample), "--data-format=LEI16@16000", phrase], check=True)
    with wave.open(str(sample)) as w:
        audio = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    print(f"Sample: {len(audio) / SAMPLE_RATE:.1f}s  reference: {phrase!r}\n")
    for model in ("tiny.en", "base.en"):
        stt = WhisperCppSTT(model=model)
        if not stt.model_path.exists():
            print(f"{model}: model missing ({stt.model_path})")
            continue
        await stt.start()
        await stt.transcribe(audio)           # warm-up
        t = time.time()
        runs = 3
        for _ in range(runs):
            text = await stt.transcribe(audio)
        ms = (time.time() - t) / runs * 1000
        print(f"{model:8s} {ms:6.0f} ms   {text!r}")
        await stt.stop()
        await asyncio.sleep(0.5)


if __name__ == "__main__":
    import sys
    if "--benchmark" in sys.argv:
        asyncio.run(_benchmark())
