# BLINK — Build Progress

**Cost:** ✅ Running on the 100% free stack: Groq free tier (once its key is added) + Claude Code `claude -p` on the existing subscription, whisper.cpp, Piper / macOS `say`, openWakeWord, Open-Meteo, DuckDuckGo, SQLite + ChromaDB, Electron. `BLINK_DAILY_BUDGET_USD=0.00`, so paid providers are never called. Spend during the build: **$0.00**.

**Status: BUILD COMPLETE.** All phases are built, tested and committed. 102 automated tests pass. What's left needs your voice, your eyes, your permission clicks, or your free keys (below).

## Environment (checked 2026-12-11)
- macOS 26.7.1, Intel i9-9880H (x86_64), Homebrew 7.0.9, git 2.55, ffmpeg 9.0.1, Node 25.5 / npm 11.8, Claude Code 2.1.345
- System Python is 3.15, too new for onnxruntime / ChromaDB wheels → `python@3.12` via Homebrew (built from source), venv in `.venv`
- Intel-Mac pins in requirements.txt: `onnxruntime==1.23.2` (last x86_64 wheel), `bcrypt<5` (ChromaDB dep; 5.x needs Rust), plus `scikit-learn`, which openWakeWord 0.6 imports without declaring
- `portaudio` via Homebrew. **whisper.cpp built from source into `vendor/`** (`scripts/build_whisper.sh`, ~2 min). `brew install whisper-cpp` had no bottle and was compiling ggml / llama.cpp / SDL / sphinx-doc, so I stopped it
- Models (`scripts/download_models.sh`): whisper tiny.en + base.en, Piper en_GB-alan-medium + en_GB-northern_english_male-medium, openWakeWord hey_jarvis
- Electron 39.8 in `ui/electron/node_modules`

## Checklist
- [x] Phase 1 – Foundation and text chat with personality
- [x] Phase 2 – Voice in/out (STT, sentence-chunked TTS ×3 engines with fallback, barge-in, latency logging)
- [x] Phase 3 – Wake word (openWakeWord stand-in, ⌥ Space fallback, ~5% CPU, stand-down kill switch)
- [x] Phase 4 – Tools (registry + confirm flow, 52 tools)
- [x] Phase 5 – Long-term memory (SQLite + ChromaDB, auto-retrieval)
- [x] Phase 6 – Orb and HUD (Electron, WebSocket, run_blink.sh, LaunchAgent written but not installed)
- [x] Phase 7 – Proactive alerts and morning briefing
- [x] Phase 8 – Smart home (Home Assistant, optional)
- [x] Final – Full suite green, README, docs/TESTING.md, docs/PERMISSIONS.md, this summary

## Log
- **Phase 1:** config, persona, event bus, state machine, cost tracker (SQLite, free-tier quotas, 80% warn / 100% switch, $0 budget gate), brain providers (Groq streaming + tool calls; Claude Code stream-json with `<tool_call>` tags, which also records your plan's 5-hour utilisation; Anthropic API as a paid stub), router (auto routing, never sends private data to Groq, fallback with a spoken notice), short-term memory, situational context, agent loop, `--text`. Live: real weather via Claude Code in 2.1 s.
- **Session interruption:** the previous session ended mid-install. Resumed: re-applied the bcrypt pin, finished the install, and repaired an incomplete scikit-learn install it left behind.
- **Phase 2:** mic stream, webrtcvad recorder (700 ms end-of-speech), whisper.cpp via a resident whisper-server, Piper/say/ElevenLabs, sentence-pipelined Speaker with instant stop, barge-in with echo guard, voice pipeline with follow-up listening after questions. Benchmark: **tiny.en 259 ms** (misheard "Blink"), **base.en 482 ms** (exact) → base.en is the default. Piper is ~400 ms per sentence once warm and is preloaded at start.
- **Phase 3:** openWakeWord "hey jarvis" loads in ~5 s, uses **~5% of one core**, and detected synthetic "hey jarvis" in two voices. Porcupine is supported, but its free tier ended June 2026, so it's optional and paid.
- **Phase 4:** Mac control, phone (Contacts / Messages / `tel://` / chat.db), developer (templates, dev servers by PID, git, Trash via Finder, background Claude Code builds), Gmail + Calendar, GitHub, info (all free endpoints, verified live), my-apps adapters, every action logged. Read-back matches the spec exactly: *"Texting Mom: 'On my way.' Shall I send it, sir?"*
- **Phase 5:** remember → recall in a fresh process → forget, verified live (database left empty). Relevance cutoff tuned from measured distances.
- **Phase 6:** orb renderer (all states, **61 fps** with six orbs), HUD (live panels, transcript, input, quota bars), localhost WebSocket. Moved the default port to **47823** because Logitech Options+ already listens on 8765 on this Mac. Verified `run_blink.sh` start-up and clean quit of both processes.
- **Phase 7:** calendar 30/10-min alerts, email + JobFisher monitors, LLM importance filter (email checked on a private brain only), quiet hours, hold/resume with a catch-up summary, 45–60 s briefing (verified live, about 125 words, in persona).
- **Phase 8:** lights / plugs / thermostat by friendly name. Without HA configured it says "smart home isn't set up yet."
- **Latency:** an end-to-end voice turn (synthetic speech → whisper → Claude Code → Piper) took **2.2–2.5 s** from end of speech to first audio, inside the 2–3 s target even without Groq. Putting tomorrow's forecast into the context cut a weather turn from 5.0 s to 2.5 s.

## Needs Chad to verify
Full checklist: `docs/TESTING.md` → "Manual checklist". The main items:
1. **Permissions** (docs/PERMISSIONS.md): Microphone, Accessibility, Automation (Messages / Contacts / System Events / Finder), Full Disk Access (reading texts), Screen Recording (screenshots), all for Terminal.
2. **Real microphone:** wake word from across the room, ⌥ Space, end-of-speech timing, barge-in on laptop speakers (tune `BARGE_IN_ECHO_FACTOR` if BLINK interrupts itself).
3. **Pick a voice:** `.venv/bin/python -m blink.audio.tts --compare`.
4. **Texts and calls through the iPhone** (Continuity settings in PERMISSIONS.md). Test with "no" first, then "yes".
5. **Orb on your desktop:** looks, dimming after 30 s, drag + remembered position, right-click menu, ⌥ Space (another app may already own it).
6. **Train "Hey Blink"** (README → free Colab notebook, ~1 hour), then set `OPENWAKEWORD_MODEL_PATH`.
7. **Do Not Disturb:** create the two Shortcuts `BLINK DND On` / `BLINK DND Off`.
8. **Optional:** LaunchAgent for start at login (docs/LAUNCH_AT_LOGIN.md). Not installed.

## Keys still needed (all free; step-by-step instructions in README → Keys)
1. **`GROQ_API_KEY`**: console.groq.com, no card. Makes small talk faster; until then Claude Code handles every turn (works, ~2–2.5 s).
2. **Google OAuth `credentials.json`** → `blink/secrets/credentials.json`, then `.venv/bin/python -m blink.tools.google --auth`. Turns on Gmail, Calendar, calendar alerts, and email in the briefing.
3. **`GITHUB_TOKEN`**: fine-grained, read-only.
4. Later / optional: `HA_URL` + `HA_TOKEN`, `JOBFISHER_API_URL`, `BUDGET_API_URL`.

`.env` already exists (created from `.env.example` by `run_blink.sh`, gitignored). Paste the keys there.

## Known limitations
- Claude Code turns can't be interrupted mid-generation the way Groq streams can. Barge-in still stops the audio instantly.
- Barge-in on laptop speakers depends on volume and room; headphones make it reliable.
- `place_call` may need one click on macOS's **Call** prompt (Apple's rule for `tel://`).
- Brightness without `brew install brightness` uses key presses (16 steps).
- Google OAuth in "Testing" mode expires every 7 days unless you publish the app (README explains).
