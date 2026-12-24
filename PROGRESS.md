# BLINK — Build Progress

**Cost:** ✅ Running on the 100% free stack: Groq free tier (once its key is added) + Claude Code `claude -p` on the existing subscription, whisper.cpp, Piper / macOS `say`, openWakeWord, Open-Meteo, DuckDuckGo, SQLite + ChromaDB, Electron. `BLINK_DAILY_BUDGET_USD=0.00`, so paid providers are never called. Spend during the build: **$0.00**.

**Status: BUILD COMPLETE.** All phases are built, tested and committed. 130 automated tests pass (after the 2026-12-11 fixes below). What's left needs your voice, your eyes, your permission clicks, or your free keys (below).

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
- [x] Phase 3 – Wake word (now "Blink" via local whisper; openWakeWord optional; ⌥ Space fallback; stand-down kill switch)
- [x] Phase 4 – Tools (registry + confirm flow, 63 tools incl. find_and_open)
- [x] Phase 5 – Long-term memory (SQLite + ChromaDB, auto-retrieval)
- [x] Phase 6 – Orb and HUD (Electron, WebSocket, run_blink.sh; LaunchAgent installed 2026-12-11)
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

### Fixes after the build (2026-12-11)
- **Silent voice turns:** Groq retired `llama-3.3-70b-versatile` and `llama-3.1-8b-instant` (HTTP 404), so every turn fell back to Claude Code (10–20 s). Now `openai/gpt-oss-120b` / `openai/gpt-oss-20b`; tool calls verified live.
- **Wake word "Blink":** `WAKE_ENGINE=whisper` transcribes short bursts locally and wakes when Blink is the first word ("Blink, what time is it?" in one breath). 48/49 wake phrases, 0/42 false triggers on 7 synthetic voices. Speech recorded while BLINK was talking is ignored (its greeting woke it once).
- **Mic diagnostics:** logs push-to-talk, empty listens and blank transcripts; warns on the orb when the mic sends pure digital silence (macOS blocking it).
- **LaunchAgent installed and running.** The plist now sets PATH (nvm Node for the orb, `~/.local/bin` for Claude Code). Under launchd the permissions belong to Python.app, not the terminal; Microphone granted. The backend waits in the mic call until Microphone is decided.
- **Opening folders by name:** the brain guessed literal paths (`~/Desktop/Cleaning Site Build`) for folders really named `CleaningSiteBuild` / `FinalProjectPM`, and once replied without calling a tool. New `find_and_open` tool resolves the spoken name with Spotlight (`mdfind`, home folder only): exact name with spaces/case/punctuation ignored, spelled-out names (`blink` → `B_L_I_N_K`), nested matches drop out, a spoken location narrows, a match used 60+ days more recently wins, otherwise BLINK asks which one; none → says so. The agent now holds back "Opening it" replies to open requests until a tool has actually run, nudges the brain once if it didn't call one, and admits it otherwise. Verified live under the LaunchAgent: "open my B_L_I_N_K folder" → `find_and_open` → Finder in 1.7 s.
- **Tests no longer write to the real `blink/logs/actions.log`** (they were adding fake "texted Mom" entries).
- **Folder access under the LaunchAgent (probe as a launchd job, same Python):** Desktop, Documents, Downloads, Pictures, DesktopFolders and Spotlight are allowed. iCloud Drive didn't answer within 8 s (a permission prompt was probably waiting). `~/Library/Messages` is blocked until Full Disk Access is granted.

## Siri-feel upgrade (branch `feat/siri-feel`, started 2026-12-16)

**Baseline before any change:** 130 tests passed (`.venv/bin/python -m pytest -q`, 15.6 s).

### "Working today" checklist (re-checked after every part)
| Item | Automated test |
|---|---|
| Wake on "Blink", "Blink, <command>" in one breath, "Hey Blink" | `tests/test_audio.py` (wake matcher) + `tests/test_voice_clips.py` (your recorded voice) |
| ⌥ Space push-to-talk | `tests/test_working_today.py` (new: pynput hotkey, Electron registration, WebSocket `ptt`) |
| `find_and_open` | `tests/test_files.py`, `tests/test_agent.py` |
| Confirm-before-send (texts / emails / calls) | `tests/test_agent.py`, `tests/test_tools.py` |
| Piper voice (with `say` fallback) | `tests/test_audio.py` |
| Orb + HUD (WebSocket server) | `tests/test_working_today.py` (new: snapshot, text, ptt, mute, stop, broadcast, local-only) |
| LaunchAgent start-up | `tests/test_working_today.py` (new: plist starts `run_blink.sh` at login, PATH, installed copy matches) |
| Morning briefing | `tests/test_proactive.py` |
| Memory remember / recall | `tests/test_memory.py` |

### Part 1: Reliability
- **Turn trace** (`TURN_TRACE=1`): `blink/logs/turns.jsonl`, one line per turn with stage times counted from end of speech: wake (raw whisper text, clip), audio length, transcript, route, brain order, first token, tool calls + results (private results withheld), fallback notices, reply, first audio.
- **Claude-first brain** (`BLINK_BRAIN=claude_first`, now set in `.env` at Chad's request): Claude Code → Groq (never for private data) → paid API only with a budget. `CLAUDE_CODE_FIRST_TOKEN_TIMEOUT_S=25` hands over quickly if Claude Code stalls. `auto` is unchanged.
- **Voice check:** `scripts/voice_check.py` walks through the 20 commands with the real BLINK running and scores each turn (wake missed / bad transcript / fallback / no tool / wrong tool / wrong path / slow). Clips are saved only while the script runs (flag file), kept in `tests/voice_clips/labeled/` (gitignored), and unlabelled room audio is deleted at the end.
- **Regression test:** `tests/test_voice_clips.py` re-runs wake + STT on those clips and fails if the wake rate or word accuracy drops below `tests/voice_clips/baseline.json`.

## Screen control (branch `feat/screen-control`, 2026-12-21 to 2026-12-23)
BLINK operates Mac apps through Claude Code on the subscription (`claude -p` with only BLINK's own MCP tools).
Every check runs in Python: blocked apps and sites, editors that ask before typing, password fields, spoken yes,
limits, stopping.
- Phase 1, eyes: accessibility reader, `--inspect`. Phase 2, hands: press/click/type/keys/scroll, per-display
  coordinates, keys sent to the checked app's process, `--demo`. Phase 3, brain: MCP relay → owner-only Unix
  socket → job runner, pause for a yes and `--resume`, session files deleted, limits, stand-down listener.
- Part A: `SCREEN_CONTROL_APPS=*` (blocked and view-only still first), stricter yes rules for unfamiliar
  apps and Finder, typing only into real text fields, 40 steps / 240 s.
- Part B: Safari and Chrome: page address re-checked before every action, blocked sites by real domain,
  `open_url` (new tab) and `read_text`, Chrome accessibility switched on, narrower on-screen-orders check.
- Part C: orb Stop works with voice off; the stand-down listener restarts after a crash.
- Part D: on in `.env` (`SCREEN_CONTROL=on`, `SCREEN_CONTROL_APPS=*`); "click the first result" and "scroll down"
  go to `operate_mac`; the startup log says "Screen control: on (operate_mac available ...)".
- Part E: real checks; see docs/TESTING.md → "Screen control: real checks".
- Phase 4: orb state "Controlling your Mac" (green), a ring where BLINK is about to click (click-through overlay
  per display, hidden before the click lands), one line at the start and the job's own line at the end.
- System Settings (branch `feat/screen-control-settings`, 2026-12-23): no longer blocked. "Settings" and
  "System Preferences" open it. Moving between panes, searching and reading never ask; ordinary panes work freely.
  Changes in sensitive panes (Privacy & Security, Touch ID & Password, Lock Screen, Users & Groups, Apple Account /
  iCloud, Sharing, Login Items, VPN / filters, Wallet, Software Update, Transfer or Reset) or unidentified panes need
  a spoken yes, judged from the sidebar section plus the window title; so does turning Wi-Fi off. Terminals and
  editors: read, scroll and click freely; typing, keys and Run/Debug/Build ask with a read-back (kept out of logs).
  Apps are blocked by bundle id or exact name, sites by real domain: words like "Gemini", "Discover" or "Chase"
  no longer block. A system pop-up (password prompt, alert) pauses the job and names whose pop-up it is.
- Found and fixed: screen-control tests were writing fake usage into the real `blink.db`, using up BLINK's daily
  Claude Code soft limit (185 fake rows removed on 2026-12-23; backup kept in the session scratchpad).

## Faster BLINK (branch `feat/faster-blink`, 2026-12-24)
Baseline 486 passed, 1 skipped. Each phase is one commit.
1. **No AI for simple commands** (`blink/local_commands.py`, `LOCAL_COMMANDS=on`): open an app / site / folder, volume,
   mute, time. Anything uncertain goes to Claude unchanged. Short names ("Chrome", "Word", "Zoom") map to the real app,
   and a plain "open X" only opens a folder called exactly X.
2. **No stall after a 10-minute break:** a plain summary at once, the AI's version swapped in later.
3. **Sounds aren't words:** "(door slams)" is dropped; noise while a yes/no waits means one more listen, not "cancelled".
4. **Pause:** a sentence ending in "and", "except", a comma... gets up to 2 s more (twice at most) and is joined up; a
   yes/no uses `VAD_CONFIRM_SILENCE_MS=1000`.
5. **Model picker** (`MODEL_PICKER=off`): measured Haiku 1.42 s vs Sonnet 1.89 s to the first word (15 calls each), but 0 of
   78 logged requests would have qualified, so it stays off. `turns.jsonl` now records tier and model.
6. **Backup:** Groq limit 8000 tokens a minute, 10 s for Claude's first word (25 s when nobody can take over, e.g. private
   data), "We're offline, sir." in about 1.3 s (`blink/net.py`).
7. **Smaller fixes:** unsaved-work check 1 s instead of 3 (no answer = ask first); `dev_build` needs a yes; idle orb ~12
   frames a second; `whisper-server` restarts itself.

## Needs Chad to verify
Full checklist: `docs/TESTING.md` → "Manual checklist". The main items:
1. **Permissions** (docs/PERMISSIONS.md, docs/LAUNCH_AT_LOGIN.md): BLINK runs from the LaunchAgent, so grant them to **Python.app** (path in LAUNCH_AT_LOGIN.md), not Terminal. Microphone ✅. Still to do: Accessibility, iCloud Drive (answer the prompt), Automation (Messages / Contacts / System Events / Finder, asked on first use), Full Disk Access (reading texts), Screen Recording (screenshots).
2. **Real microphone:** wake word from across the room, ⌥ Space, end-of-speech timing, barge-in on laptop speakers (tune `BARGE_IN_ECHO_FACTOR` if BLINK interrupts itself).
3. **Pick a voice:** `.venv/bin/python -m blink.audio.tts --compare`.
4. **Texts and calls through the iPhone** (Continuity settings in PERMISSIONS.md). Test with "no" first, then "yes".
5. **Orb on your desktop:** looks, dimming after 30 s, drag + remembered position, right-click menu, ⌥ Space (another app may already own it).
6. **Wake word in your room:** say "Blink" from across the room; check that conversation and TV don't wake it. Optional: train an openWakeWord model (README) for lower CPU.
7. **Do Not Disturb:** create the two Shortcuts `BLINK DND On` / `BLINK DND Off`.
8. **Opening by name:** "open WebsiteBuild", "open final project" (should ask which one), "open zebra plans" (should say it found nothing).

## Keys still needed (all free; step-by-step instructions in README → Keys)
1. ~~`GROQ_API_KEY`~~ added. Free-tier per-minute limits were hit during heavy use on 2026-12-11; BLINK then falls back to Claude Code.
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
- Screen control: apps that expose little to accessibility (some Electron apps, games, Firefox) fall back to
  screenshots and x/y clicks, which are slower and less reliable. Each job uses Claude Code requests, which count
  toward `CLAUDE_CODE_DAILY_SOFT_LIMIT`. The on-screen-orders check is a tripwire, not the defence.
