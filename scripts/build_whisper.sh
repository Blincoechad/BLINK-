#!/bin/bash
# Builds whisper.cpp (speech-to-text) inside the project at vendor/whisper.cpp.
# Used instead of `brew install whisper-cpp`, which compiles a long dependency chain from source on
# Intel Macs running a macOS version without Homebrew bottles. Takes ~2 minutes. Needs Xcode CLT + cmake.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p vendor
[ -d vendor/whisper.cpp ] || git clone --depth 1 https://github.com/ggml-org/whisper.cpp.git vendor/whisper.cpp
cd vendor/whisper.cpp
cmake -B build -DCMAKE_BUILD_TYPE=Release -DGGML_METAL=OFF -DGGML_BLAS=ON -DGGML_BLAS_VENDOR=Apple \
      -DWHISPER_BUILD_TESTS=OFF -DWHISPER_SDL2=OFF
cmake --build build -j "$(sysctl -n hw.ncpu)" --config Release --target whisper-cli whisper-server
echo "✓ Built: vendor/whisper.cpp/build/bin/whisper-cli and whisper-server"
