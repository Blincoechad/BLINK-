#!/bin/bash
# Downloads BLINK's free local models into ./models (safe to re-run; skips what exists).
#   - whisper.cpp speech-to-text: ggml-tiny.en.bin (~75 MB) and ggml-base.en.bin (~142 MB)
#   - Piper British male voices: en_GB-alan-medium and en_GB-northern_english_male-medium (~60 MB each)
#   - openWakeWord's built-in "hey jarvis" stand-in model (via the Python package)
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p models/piper

fetch() {  # fetch URL DEST
  if [ -s "$2" ]; then echo "✓ $(basename "$2") already present"; return; fi
  echo "↓ $(basename "$2")"
  curl -L --fail --progress-bar -o "$2.part" "$1" && mv "$2.part" "$2"
}

WHISPER=https://huggingface.co/ggerganov/whisper.cpp/resolve/main
fetch "$WHISPER/ggml-tiny.en.bin" models/ggml-tiny.en.bin
fetch "$WHISPER/ggml-base.en.bin" models/ggml-base.en.bin

PIPER=https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_GB
for v in "alan/medium/en_GB-alan-medium" "northern_english_male/medium/en_GB-northern_english_male-medium"; do
  name=$(basename "$v")
  fetch "$PIPER/$v.onnx" "models/piper/$name.onnx"
  fetch "$PIPER/$v.onnx.json" "models/piper/$name.onnx.json"
done

if [ -x .venv/bin/python ]; then
  .venv/bin/python -c "from openwakeword.utils import download_models; download_models(['hey_jarvis']); print('✓ openWakeWord models')" || true
fi
echo "Done."
