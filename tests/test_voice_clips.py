"""
Wake word + speech recognition accuracy on Chad's own recorded voice.

The clips come from scripts/voice_check.py and stay on this Mac (tests/voice_clips/ is gitignored),
so this test skips anywhere they don't exist. The first run records tests/voice_clips/baseline.json;
after that, any change that lowers the wake rate or word accuracy fails here.

To accept a new, better baseline:  BLINK_UPDATE_VOICE_BASELINE=1 .venv/bin/python -m pytest tests/test_voice_clips.py
"""
import json
import os

import pytest

from blink.audio.stt import WhisperCppSTT
from blink.config import settings
from blink.voice_check import evaluate_clips

CLIPS = settings.voice_clips_dir
BASELINE = CLIPS / "baseline.json"
TOLERANCE = 0.01     # whisper at temperature 0 is deterministic; this only absorbs rounding


@pytest.mark.skipif(not (CLIPS / "labels.json").exists(), reason="no voice clips recorded on this Mac yet")
async def test_wake_and_stt_accuracy_does_not_drop():
    stt = WhisperCppSTT()
    if not stt.available():
        pytest.skip(f"whisper.cpp not available: {stt.problem()}")
    result = await evaluate_clips(CLIPS, stt=stt)
    if not result["clips"]:
        pytest.skip("labels.json lists no clips that exist")
    now = {"wake_rate": result["wake_rate"], "word_accuracy": result["word_accuracy"],
           "clips": result["clips"], "model": stt.model_name}
    misses = [c for c in result["per_clip"] if c["wake_hit"] is False or (c["accuracy"] or 1) < 0.75]
    if not BASELINE.exists() or os.getenv("BLINK_UPDATE_VOICE_BASELINE") == "1":
        BASELINE.write_text(json.dumps(now, indent=1))
        return
    base = json.loads(BASELINE.read_text())
    for key in ("wake_rate", "word_accuracy"):
        if base.get(key) is not None and now[key] is not None:
            assert now[key] >= base[key] - TOLERANCE, (
                f"{key} dropped from {base[key]} to {now[key]} on your clips. Worst clips: "
                + json.dumps(misses[:5]))
