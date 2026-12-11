# BLINK — Build Progress

**Cost:** ✅ Running on the 100% free stack (Groq free tier + Claude Code `claude -p` on the existing subscription, whisper.cpp, Piper / macOS `say`, openWakeWord, Open-Meteo, DuckDuckGo, SQLite + ChromaDB, Electron). `BLINK_DAILY_BUDGET_USD=0.00` → paid providers are never called.

## Environment (checked 2026-12-11)
- macOS 26.7.1, Intel i9-9880H (x86_64)
- Homebrew 7.0.9, git 2.55, ffmpeg 9.0.1, Node 25.5 / npm 11.8, Claude Code 2.1.345
- System Python is 3.15 (too new for onnxruntime / ChromaDB wheels) → installed `python@3.12` via Homebrew for the project venv
- Installed via Homebrew: `portaudio`, `python@3.12` (built from source); `whisper-cpp` install in progress
- Python venv `.venv` (3.12). Two Intel-Mac pins in requirements.txt: `onnxruntime==1.23.2` (last x86_64 wheel) and `bcrypt<5` (ChromaDB dependency; 5.x has no x86_64 wheel and needs Rust)
- Models downloaded via `scripts/download_models.sh`: whisper ggml tiny.en + base.en, Piper en_GB-alan-medium + en_GB-northern_english_male-medium

## Checklist
- [x] Phase 1 – Foundation and text chat with personality (46 tests passing; live text chat verified)
- [ ] Phase 2 – Voice in/out (code written: mic, VAD, STT, TTS, barge-in, pipeline — testing next)
- [ ] Phase 3 – Wake word
- [ ] Phase 4 – Tools (registry + confirm flow done; info, system_mac, phone, developer written; google, github, my_apps pending)
- [ ] Phase 5 – Long-term memory
- [ ] Phase 6 – Orb and HUD interface
- [ ] Phase 7 – Proactive alerts and morning briefing
- [ ] Phase 8 – Smart home
- [ ] Final – Polish, README, docs

## Log
- Setup: git init, folder structure, Homebrew installs.
- Phase 1: config.py, persona.md, events/state, cost tracker (SQLite, free-tier quotas, 80% warn / 100% switch, $0 budget gate),
  brain providers (Groq streaming + tool calls, Claude Code `claude -p` stream-json with <tool_call> tags + subscription
  rate-limit tracking, Anthropic API paid stub), router (auto routing, privacy redaction, fallback with spoken notice),
  short-term memory (trim + summary, 10-min idle reset), situational context (Open-Meteo weather cached 30 min, calendar 10 min),
  agent turn loop (sentence streaming, tool rounds, confirm read-back, kill switch, local intents), `python -m blink.main --text`.
  Tested: 46 pytest tests (provider mocks, fake claude CLI, cost math, context injection, confirmation flow).
  Live check: text mode answered with real weather via Claude Code (2.1 s first token); quota command works.
  Interruption: a session ended mid-install; resumed, bcrypt pin re-applied, requirements fully installed.

## Needs Chad to verify
(filled in as phases complete)

## Blocked / keys needed
- GROQ_API_KEY (free) — until added, Claude Code handles every turn (works, ~2-3 s).
- Google OAuth credentials.json, GITHUB_TOKEN — requested at the end in one batch.
