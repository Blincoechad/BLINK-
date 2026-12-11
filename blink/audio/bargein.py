"""
Barge-in: interrupt BLINK by talking over it.

While BLINK speaks, we watch the mic with VAD. Echo protection (BLINK hearing itself
through the speakers) works in two layers:
  1. The mic must be clearly LOUDER than what we'd expect from BLINK's own playback
     (mic_rms > BARGE_IN_ECHO_FACTOR x playback_rms, and above an absolute floor).
  2. Voice must be sustained for ~250 ms (speaker echo is bursty; a person talking isn't).
Headphones make this bulletproof; on laptop speakers raise BARGE_IN_ECHO_FACTOR if
BLINK interrupts itself.
"""
from __future__ import annotations

import asyncio
import collections
import logging
from typing import Callable

import numpy as np

from blink.audio.mic import FRAME_MS, rms
from blink.audio.vad import VAD

log = logging.getLogger("blink.audio.bargein")


class BargeInDetector:
    def __init__(self, vad: VAD, echo_factor: float = 2.5, min_rms: float = 0.02, sustain_ms: int = 250) -> None:
        self.vad = vad
        self.echo_factor = echo_factor
        self.min_rms = min_rms
        self.need = max(1, sustain_ms // FRAME_MS)
        self.count = 0
        self.recent: collections.deque = collections.deque(maxlen=20)   # ~600 ms kept for the recorder

    def reset(self) -> None:
        self.count = 0
        self.recent.clear()

    def feed(self, frame: np.ndarray, playback_level: float) -> bool:
        """Returns True when Chad is clearly talking over BLINK."""
        self.recent.append(frame)
        level = rms(frame)
        threshold = max(self.min_rms, playback_level * self.echo_factor)
        if level > threshold and self.vad.is_speech(frame):
            self.count += 1
        else:
            self.count = max(0, self.count - 1)
        return self.count >= self.need


async def watch_for_barge_in(frames: asyncio.Queue, detector: BargeInDetector, is_speaking: Callable[[], bool],
                             playback_level: Callable[[], float]) -> list[np.ndarray] | None:
    """
    Runs while BLINK speaks. Returns the frames heard so far if Chad interrupts,
    or None when BLINK finishes speaking uninterrupted.
    """
    detector.reset()
    while is_speaking():
        try:
            frame = await asyncio.wait_for(frames.get(), timeout=0.2)
        except asyncio.TimeoutError:
            continue
        if detector.feed(frame, playback_level()):
            log.info("barge-in detected")
            return list(detector.recent)
    return None
