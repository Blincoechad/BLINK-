"""
Microphone input — one shared stream for wake word, recording and barge-in.

Audio is 16 kHz mono int16, delivered in 30 ms frames (480 samples) — the frame size
webrtcvad wants. openWakeWord wants 80 ms chunks, which wakeword.py builds from these.
Nothing here leaves the Mac.
"""
from __future__ import annotations

import asyncio
import logging
import time

import numpy as np

from blink.events import EventBus, bus as default_bus

log = logging.getLogger("blink.audio.mic")

SAMPLE_RATE = 16000
FRAME_MS = 30
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000   # 480


def rms(frame: np.ndarray) -> float:
    """Loudness 0..1 of an int16 frame."""
    if frame.size == 0:
        return 0.0
    f = frame.astype(np.float32) / 32768.0
    return float(np.sqrt(np.mean(f * f)))


def level_for_ui(value: float) -> float:
    """Map RMS to a 0..1 value that looks lively on the orb (speech RMS is usually 0.01-0.2)."""
    return float(min(1.0, (value * 8) ** 0.7))


class MicStream:
    """
    Opens the default input device and fans frames out to subscribers (asyncio queues).
    If sounddevice/portaudio or the microphone permission is missing, `start()` returns
    False and BLINK falls back to text input.
    """

    def __init__(self, bus: EventBus | None = None) -> None:
        self.bus = bus or default_bus
        self._stream = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._subs: list[asyncio.Queue] = []
        self.muted = False
        self.error: str | None = None
        self._last_level = 0.0
        self._zero_frames = 0
        self._warned_silent = False

    def subscribe(self, maxsize: int = 200) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=maxsize)
        self._subs.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        if q in self._subs:
            self._subs.remove(q)

    def start(self) -> bool:
        try:
            import sounddevice as sd
        except (ImportError, OSError) as e:
            self.error = f"sounddevice unavailable ({e}); install portaudio + sounddevice"
            log.warning(self.error)
            return False
        self._loop = asyncio.get_running_loop()
        try:
            self._stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16",
                                          blocksize=FRAME_SAMPLES, callback=self._callback)
            self._stream.start()
        except Exception as e:  # no device / permission denied
            self.error = f"microphone unavailable: {e}"
            log.warning(self.error)
            return False
        log.info("microphone started")
        return True

    def stop(self) -> None:
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None

    def _callback(self, indata, frames, time_info, status) -> None:  # runs on PortAudio's thread
        frame = indata[:, 0].copy()
        if self.muted:
            frame[:] = 0
        if self._loop:
            self._loop.call_soon_threadsafe(self._dispatch, frame)

    def _dispatch(self, frame: np.ndarray) -> None:
        self._check_silent(frame)
        for q in list(self._subs):
            if q.full():
                try:
                    q.get_nowait()   # drop the oldest frame rather than block audio
                except asyncio.QueueEmpty:
                    pass
            q.put_nowait(frame)
        # mic_level for the orb, ~15 times a second
        now = time.monotonic()
        if now - self._last_level > 0.066:
            self._last_level = now
            self.bus.emit("mic_level", {"level": level_for_ui(rms(frame))})

    def _check_silent(self, frame: np.ndarray) -> None:
        """
        macOS without microphone permission still opens the stream but delivers exact zeros,
        so 'microphone started' alone proves nothing. Warn once after ~3 s of digital silence.
        """
        if self.muted:
            self._zero_frames = 0
            return
        if frame.any():
            if self._warned_silent:
                log.info("microphone is delivering audio again")
                self._warned_silent = False
            self._zero_frames = 0
            return
        self._zero_frames += 1
        if self._zero_frames == 100 and not self._warned_silent:   # 100 x 30 ms
            self._warned_silent = True
            msg = ("The microphone is sending pure silence. macOS has probably blocked it: allow the app "
                   "that runs BLINK (Terminal, iTerm or VS Code) in System Settings → Privacy & Security → "
                   "Microphone, then restart BLINK.")
            log.warning(msg)
            self.bus.emit("alert", {"level": "warn", "text": msg})
