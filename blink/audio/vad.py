"""
Voice activity detection (webrtcvad) and utterance recording.

record_utterance() waits for Chad to start talking, then stops after VAD_SILENCE_MS of
silence and returns the audio as int16 samples. (A sentence that sounds unfinished gets a
little longer: see VoicePipeline._finish_sentence.)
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
                           min_speech_ms: int = 240, noise_tolerance: float = 0.0,
                           pause_voice_ratio: float = 0.0) -> np.ndarray | None:
    """
    Read frames from a mic subscription until the end of an utterance.
    Returns None if nobody spoke before `start_timeout`.

    The utterance ends after `silence_ms` of silence. With noise_tolerance=0 every frame in that
    stretch must be silent (one noisy frame restarts the count). With e.g. 0.1, the stretch counts
    as silence when at most 10% of its frames look like speech, so room noise (a fan, a TV in
    another room) can't keep the recording going; talking again still continues it.

    pause_voice_ratio (e.g. 0.4): once he has spoken, a frame only counts as more speech if it is
    at least that fraction as loud as his voice in this recording (90th percentile level). Quieter
    background sound during the pause is ignored, so the wait ends on time with a TV or music on.
    """
    preroll = collections.deque(maxlen=max(1, preroll_ms // FRAME_MS))
    voiced: list[np.ndarray] = []
    speech_frames = 0
    silence_frames = 0
    started = False
    t0 = time.monotonic()
    need_silence = max(1, silence_ms // FRAME_MS)
    need_speech = max(1, min_speech_ms // FRAME_MS)
    recent: collections.deque[bool] = collections.deque(maxlen=need_silence)   # speech flags, last silence_ms
    allowed_noise = int(need_silence * max(0.0, min(0.5, noise_tolerance)))
    ended_by_window = False
    levels: list[float] = []            # loudness of each recorded frame (for pause_voice_ratio)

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
        if pause_voice_ratio > 0:
            level = rms(frame)
            levels.append(level)
            if speech and len(levels) >= 10:          # ~300 ms of his voice to measure it from
                voice = float(np.percentile(levels, 90))
                speech = level >= voice * pause_voice_ratio
        recent.append(speech)
        if speech:
            speech_frames += 1
            silence_frames = 0
        else:
            silence_frames += 1
        if silence_frames >= need_silence or elapsed > max_seconds:
            break
        if allowed_noise and len(recent) == need_silence and sum(recent) <= allowed_noise:
            ended_by_window = True
            break
    if speech_frames < need_speech:
        return None   # a cough or a click, not speech
    audio = np.concatenate(voiced)
    # Trim the trailing silence (keep a little for whisper).
    tail = _quiet_tail(list(recent)) if ended_by_window else silence_frames
    trim = max(0, tail - 5) * (SAMPLE_RATE * FRAME_MS // 1000)
    return audio[: len(audio) - trim] if trim else audio


def _quiet_tail(flags: list[bool]) -> int:
    """Frames after the last real speech (two speech frames in a row; a lone blip is noise)."""
    for i in range(len(flags) - 1, 0, -1):
        if flags[i] and flags[i - 1]:
            return len(flags) - 1 - i
    return len(flags)


def drain(q: asyncio.Queue) -> None:
    while not q.empty():
        try:
            q.get_nowait()
        except asyncio.QueueEmpty:
            break
