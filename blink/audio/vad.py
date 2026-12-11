"""
Voice activity detection (webrtcvad) and utterance recording.

record_utterance() waits for Chad to start talking, then stops after ~700 ms of
silence (VAD_SILENCE_MS) and returns the audio as int16 samples.
"""
from __future__ import annotations

import asyncio
import collections
import logging
import time

import numpy as np

from blink.audio.mic import FRAME_MS, SAMPLE_RATE, rms

log = logging.getLogger("blink.audio.vad")


class VAD:
    """webrtcvad with an energy fallback if the package isn't installed."""

    def __init__(self, aggressiveness: int = 2, energy_threshold: float = 0.012) -> None:
        self.energy_threshold = energy_threshold
        try:
            import webrtcvad
            self._vad = webrtcvad.Vad(max(0, min(3, aggressiveness)))
        except ImportError:
            log.warning("webrtcvad not installed — using a simple energy detector")
            self._vad = None

    def is_speech(self, frame: np.ndarray) -> bool:
        if self._vad is not None:
            try:
                return self._vad.is_speech(frame.tobytes(), SAMPLE_RATE)
            except Exception:
                pass
        return rms(frame) > self.energy_threshold


async def record_utterance(frames: asyncio.Queue, vad: VAD, silence_ms: int = 700, start_timeout: float = 6.0,
                           max_seconds: float = 30.0, preroll_ms: int = 300,
                           min_speech_ms: int = 240) -> np.ndarray | None:
    """
    Read frames from a mic subscription until the end of an utterance.
    Returns None if nobody spoke before `start_timeout`.
    """
    preroll = collections.deque(maxlen=max(1, preroll_ms // FRAME_MS))
    voiced: list[np.ndarray] = []
    speech_frames = 0
    silence_frames = 0
    started = False
    t0 = time.monotonic()
    need_silence = max(1, silence_ms // FRAME_MS)
    need_speech = max(1, min_speech_ms // FRAME_MS)

    while True:
        try:
            frame = await asyncio.wait_for(frames.get(), timeout=1.0)
        except asyncio.TimeoutError:
            frame = np.zeros(SAMPLE_RATE * FRAME_MS // 1000, dtype=np.int16)
        speech = vad.is_speech(frame)
        elapsed = time.monotonic() - t0
        if not started:
            preroll.append(frame)
            speech_frames = speech_frames + 1 if speech else max(0, speech_frames - 1)
            if speech_frames >= 3:                  # ~90 ms of voice starts the recording
                started = True
                voiced.extend(preroll)
                speech_frames = len(preroll)
            elif elapsed > start_timeout:
                return None
            continue
        voiced.append(frame)
        if speech:
            speech_frames += 1
            silence_frames = 0
        else:
            silence_frames += 1
        if silence_frames >= need_silence or elapsed > max_seconds:
            break
    if speech_frames < need_speech:
        return None   # a cough or a click, not speech
    audio = np.concatenate(voiced)
    # Trim the trailing silence (keep a little for whisper).
    trim = max(0, silence_frames - 5) * (SAMPLE_RATE * FRAME_MS // 1000)
    return audio[: len(audio) - trim] if trim else audio


def drain(q: asyncio.Queue) -> None:
    while not q.empty():
        try:
            q.get_nowait()
        except asyncio.QueueEmpty:
            break
