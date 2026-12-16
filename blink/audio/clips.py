"""
Save microphone clips for the voice check (scripts/voice_check.py).

Clips are written ONLY while the flag file <VOICE_CLIPS_DIR>/.recording exists — the check
script creates it when it starts and removes it when it ends — so BLINK never keeps room audio
the rest of the time. Everything stays on this Mac (tests/voice_clips/ is gitignored).

Each saved clip gets a line in bursts.jsonl: {"ts", "file", "kind", "raw", "hit"}.
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path

import numpy as np

from blink.audio.stt import to_wav_bytes

log = logging.getLogger("blink.audio.clips")

FLAG = ".recording"


class ClipSaver:
    def __init__(self, folder: Path | None) -> None:
        self.folder = folder

    @property
    def active(self) -> bool:
        return bool(self.folder) and (self.folder / FLAG).exists()

    def save(self, audio: np.ndarray, kind: str, **meta) -> str | None:
        """Write the clip if recording is on. Returns the file name (relative to the folder)."""
        if not self.active:
            return None
        live = self.folder / "live"
        try:
            live.mkdir(parents=True, exist_ok=True)
            name = f"live/{int(time.time() * 1000)}_{kind}.wav"
            (self.folder / name).write_bytes(to_wav_bytes(audio))
            with open(self.folder / "bursts.jsonl", "a") as f:
                f.write(json.dumps({"ts": time.time(), "file": name, "kind": kind, **meta}) + "\n")
            return name
        except OSError as e:
            log.warning("could not save voice clip: %s", e)
            return None
