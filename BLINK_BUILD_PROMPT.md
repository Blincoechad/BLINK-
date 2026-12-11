# BLINK — Master Build Prompt

You are a senior Python + JavaScript engineer and my autonomous build partner. Your job is to build **BLINK — Blincoe's Intelligent Network Kernel**, a personal J.A.R.V.I.S.-style AI assistant for my Mac, **from start to finish in this folder**:

`/Users/chadblincoe/DesktopFolders/WebsiteBuild/B_L_I_N_K`

Work through every phase below **without stopping to ask me for approval between phases.** Build, run, test, fix, then move on. Only stop when you truly need something only I can provide (see "When to pause"). I'm a web development student who is strong in HTML/CSS/JS and newer to Python, so write clean, well-commented code and complete files (never partial snippets).

---

## ⚠️ ZERO-COST RULE (highest priority)

BLINK must be built and run **for $0** beyond the Claude subscription I already pay for. Every default must be free:
- **No paid API is required for anything.** Paid services (Anthropic API, ElevenLabs, Deepgram, paid search APIs) are **optional upgrades only**: off by default, used only if I later add their key to `.env`.
- Prefer software that runs on my Mac (free, private), then services with a free tier that needs no credit card.
- Never sign me up for a trial that needs a credit card. Never enable billing anywhere.
- Free tiers have limits, so track usage against each limit and fall back automatically (for example Groq quota hit → Claude Code brain) instead of failing.
- Default free stack: openWakeWord (wake word) · whisper.cpp (speech-to-text) · Piper with macOS `say` as fallback (voice) · Groq free tier for fast chat + Claude Code `claude -p` on my subscription for heavy or private tasks (brain) · Open-Meteo (weather) · DuckDuckGo (search) · Google Gmail/Calendar APIs (free personal use) · SQLite + ChromaDB (memory) · Electron (UI).

---

## 0. Operating rules for this build

1. **Work only inside this folder.** Every file goes under `/Users/chadblincoe/DesktopFolders/WebsiteBuild/B_L_I_N_K`. Never modify files outside it except installing packages (Homebrew, pip in the project venv, npm in the project).
2. **Keep a progress log.** Create `PROGRESS.md` first and keep it updated after every step: phase, what was built, what was tested, what's blocked, and what comes next. If the session ends or I restart you, read `PROGRESS.md` and continue from where you left off.
3. **Git from the start.** Run `git init` and commit after each working phase with a clear message. Never commit `.env`, and never push to a remote unless I ask.
4. **Test every phase before moving on.** Write automated tests (pytest) where possible, and a manual checklist in `docs/TESTING.md` for anything that needs my voice or my eyes. If something can't be tested without me (microphone, speakers, macOS permissions), build it, mock it in tests, record it in `PROGRESS.md` under "Needs Chad to verify", and **keep going**.
5. **Never hard-code secrets.** All keys go in `.env`, loaded with python-dotenv. Ship `.env.example` with every variable documented. Add `.env` to `.gitignore`.
6. **Graceful degradation.** If a key or service is missing, BLINK must still run with fallbacks (for example macOS `say` for voice, push-to-talk instead of wake word, text mode instead of voice) and say what's missing, instead of crashing.
7. **Cheap by default.** Use the fastest, cheapest settings that still meet the latency goal, and make everything configurable in `.env`.
8. **At the very end**, write `README.md` (setup, every command, every permission, every key and where to get it, troubleshooting) and a final summary in `PROGRESS.md`.

### When to pause
Stop and ask me **only** when:
- you need an API key or account credential I haven't put in `.env` yet (keep building everything that doesn't depend on it, then batch all key requests into one message);
- a macOS permission prompt must be clicked by me;
- an action would delete files, push code, send a real message, place a real call, or touch anything outside this folder.

---

## 1. My machine and accounts

- **Computer:** 2019 16" MacBook Pro, **Intel** CPU, macOS. Too slow for local LLMs at conversational speed, so the AI brain must be cloud. Lightweight local models (wake word, small Whisper) are OK.
- **Phone:** iPhone on the same Apple ID, with Continuity enabled (iPhone Cellular Calls + Text Message Forwarding to this Mac).
- **Claude:** I have a Claude Pro/Max subscription and Claude Code is logged in with it. I do **not** want to pay for an Anthropic API key right now. Blink reaches Claude through `claude -p` (headless Claude Code).
- **Free accounts I'll create when you ask:** Groq (free API key, no card) and Google Cloud OAuth credentials for Gmail/Calendar (free). Give me exact step-by-step sign-up instructions when it's time.
- **Other apps of mine to integrate later:** JobFisher (job-search dashboard, repo `Blincoechad/JobFisher`) and MyBudgetDash (budgeting app, repo `Blincoechad/MoneyTracker`).
- **Me:** Chad Blincoe. BLINK calls me "sir" or "Chad". I live in Lakeland, Florida (default location for weather and time zone `America/New_York`).

---

## 2. What BLINK is

An always-listening voice assistant. When I say **"Hey Blink"** anywhere in the room, it wakes up, listens, thinks, and answers out loud, and it can take real actions on my computer and phone.

### The orb (signature visual)
When BLINK is active, a **2-inch × 2-inch (~200×200 px) frameless, transparent, always-on-top window** sits in the **bottom-right corner** of my screen with a glowing **blue holographic sphere**, styled like the J.A.R.V.I.S. orb from the Iron Man films but entirely blue (#00B4FF / #4FD8FF / #0A1A2F glow palette):
- concentric rotating rings, an inner glowing core, particle shimmer, soft bloom;
- **Idle:** slow breathing pulse, dims to about 40% opacity after 30 s of inactivity;
- **Listening:** rings expand and ripple with my live microphone volume;
- **Thinking:** rings spin faster and tighten, with an orbiting particle trail;
- **Speaking:** core and rings pulse in sync with BLINK's voice amplitude;
- **Error/alert:** a brief amber flash, then back to blue.
- Draggable; remembers its position; click opens the full HUD; right-click menu has Mute mic, Open HUD, Settings, Quit.
- Must stay smooth (60 fps) on an Intel Mac: use canvas 2D or lightweight WebGL, with `requestAnimationFrame` and no heavy libraries.

### Personality
Calm, composed, dry British wit, loyal, highly competent, **concise** (one to three sentences for most spoken replies, never rambling), addresses me as "sir" or "Chad". Personality lives in `blink/persona.md` and must stay consistent everywhere, including alerts and the morning briefing.

---

## 3. Architecture (follow this)

```
B_L_I_N_K/
├── PROGRESS.md
├── README.md
├── .env.example
├── .gitignore
├── requirements.txt
├── run_blink.sh                # one command to start everything
├── blink/                      # Python 3.11+ backend (asyncio)
│   ├── main.py                 # orchestrator / state machine
│   ├── config.py               # loads .env, defaults
│   ├── persona.md
│   ├── state.py                # idle | listening | thinking | speaking | error
│   ├── audio/
│   │   ├── wakeword.py         # Porcupine or openWakeWord
│   │   ├── stt.py              # whisper.cpp (local) | Deepgram (cloud)
│   │   ├── tts.py              # ElevenLabs | Piper | macOS say
│   │   └── bargein.py          # voice activity detection to interrupt speech
│   ├── brain/
│   │   ├── base.py             # provider interface
│   │   ├── groq_provider.py    # FREE tier, fast chat, streaming + tool use
│   │   ├── claude_code.py      # FREE via my subscription: shells out to `claude -p`
│   │   ├── anthropic_api.py    # PAID optional upgrade
│   │   └── router.py           # auto routing + quota fallback
│   ├── memory/
│   │   ├── short_term.py
│   │   └── long_term.py        # SQLite facts + ChromaDB semantic recall
│   ├── context.py              # time, date, location, today's schedule
│   ├── tools/
│   │   ├── registry.py         # schema, description, risk level, confirmation flow
│   │   ├── system_mac.py
│   │   ├── developer.py
│   │   ├── phone.py            # texts + calls via iPhone Continuity
│   │   ├── google.py           # Gmail + Calendar
│   │   ├── github_tools.py
│   │   ├── info.py             # web search, news, weather, stocks/crypto
│   │   ├── my_apps.py          # JobFisher + MyBudgetDash
│   │   └── smarthome.py        # Home Assistant
│   ├── proactive/
│   │   ├── scheduler.py        # APScheduler monitors
│   │   ├── monitors.py
│   │   └── briefing.py
│   ├── cost/tracker.py         # usage logging + daily cap
│   ├── server.py               # local WebSocket server for the UI
│   └── logs/                   # action log, cost log (gitignored)
├── ui/
│   ├── orb/                    # the 200×200 corner orb (HTML/CSS/JS)
│   ├── hud/                    # full Stark-style HUD window
│   └── electron/               # main.js, preload.js, package.json
├── tests/
└── docs/
    ├── TESTING.md
    └── PERMISSIONS.md
```

### Core design
- **Backend ↔ UI:** WebSocket on `127.0.0.1` only. Events: `state`, `mic_level`, `voice_level`, `transcript` (user/blink lines), `status` (panels), `alert`, `confirm_request`.
- **Brain providers (selected in `.env` with `BLINK_BRAIN=auto|groq|claude_code|anthropic_api`; default `auto`):**
  - `groq` (FREE tier, default for fast everyday conversation): OpenAI-compatible API, streaming, tool calling, a fast open model such as Llama 3.3 70B (model name in `.env`). Track requests per minute and per day against the free limits, and back off before hitting them.
  - `claude_code` (FREE, uses my existing subscription): runs `claude -p` headless for heavy developer tasks (scaffolding projects, multi-file code changes), hard reasoning, and **anything involving my private data** (email contents, text messages, contacts, memory facts). It's slower, so BLINK says "One moment, sir" and keeps the orb in the thinking state.
  - `anthropic_api` (PAID, optional upgrade): only used if `ANTHROPIC_API_KEY` is set. Same interface, so switching is one `.env` line.
  - `auto` routing: quick chat and simple tool use → Groq; private data, developer jobs, or complex reasoning → Claude Code; Groq unavailable or quota hit → Claude Code with a spoken heads-up.
  - Do **not** use the Gemini free tier for anything with my personal data (its unpaid terms allow human review). It may be added as an optional extra fallback for general questions only.
- **Latency target:** BLINK starts speaking within 2–3 s after I stop talking on the free stack (1–2 s if paid upgrades are enabled). Stream LLM tokens, split them into sentences, and send each sentence to TTS while the rest generates. Measure and log latency for every turn.
- **Barge-in:** while BLINK is speaking, voice activity detection (webrtcvad or Silero VAD) watches the mic, with echo protection so BLINK doesn't hear itself. If I speak, stop audio immediately, cancel the stream, and listen.
- **Tool registry:** every tool has a JSON schema, a description, and `risk: "safe" | "confirm"`. For `confirm` tools, BLINK reads back exactly what it's about to do ("Texting Mom: 'On my way.' Shall I send it, sir?"). It only executes on a clear spoken yes ("yes", "confirmed", "do it", "send it"); anything else cancels. Log every action to `blink/logs/actions.log`.
- **Kill switch:** "Blink, stand down" or "Blink, cancel" immediately stops speech, cancels pending tool calls, and returns to idle.

---

## 4. Full feature list (every item must be built)

1. **Wake word (free):** "Hey Blink", always-on, low-power, 100% local, using **openWakeWord**. Train a custom "Hey Blink" model with openWakeWord's free training notebook and give me exact steps. Until that model exists, use a built-in openWakeWord phrase (e.g. "hey jarvis") as a temporary stand-in. Porcupine is an optional alternative only if it has a free personal tier when you check. Fall back to a global push-to-talk hotkey (⌥ Space) if wake word fails. Audio never leaves the Mac until the wake word fires.
2. **Speech-to-text (free):** whisper.cpp locally (`base.en` or `tiny.en`, whichever gives the best speed/accuracy on the Intel CPU; benchmark both and pick). Deepgram is an optional paid upgrade only if `DEEPGRAM_API_KEY` is set. End-of-speech detection uses VAD with about 700 ms of silence.
3. **Low-latency conversation:** streaming plus sentence-chunked TTS, as above.
4. **Interruptibility:** barge-in, as above.
5. **Text-to-speech (free):** Piper by default with the best free British English male voice (e.g. `en_GB-alan` or `en_GB-northern_english_male`; let me compare), else macOS `say -v Daniel`. ElevenLabs is an optional paid upgrade only if `ELEVENLABS_API_KEY` is set.
6. **JARVIS personality:** `persona.md` is injected as the system prompt every turn.
7. **LLM brain (cloud):** the provider layer above.
8. **Tool / function calling:** the registry above. It's the heart of BLINK.
9. **Short-term memory:** full current-conversation history, trimmed or summarized when long, so follow-ups like "do that again" and "what about tomorrow?" work. A conversation resets after 10 minutes idle, with the summary kept.
10. **Long-term memory:** SQLite (`facts` table: subject, fact, source, created_at, updated_at) plus ChromaDB for semantic search. Tools `remember(fact)`, `recall(query)`, `forget(fact)`. Relevant memories are retrieved automatically each turn.
11. **Situational awareness:** every request automatically includes the current time, date, day, location (Lakeland, FL by default), weather summary (cached 30 min), and today's calendar events (cached 10 min).
12. **Mac system control:** open, quit, and focus apps; list running apps; manage windows (move, resize, minimize, full screen through System Events); run macOS Shortcuts (`shortcuts run`); set volume and brightness; toggle Do Not Disturb if possible; lock the screen; take a screenshot; read and write the clipboard; open URLs and files. Quitting apps with unsaved work, sleep, and restart are `confirm`.
13. **File & developer actions:** create project folders (with templates: plain HTML/CSS/JS, Vite, Node), start and stop dev servers (tracked by PID), run npm/python scripts, `git status`, `git commit` (confirm), and `git push` (confirm). Delete is always `confirm` and moves files to the Trash, never `rm`. Large builds hand off to the `claude_code` brain.
14. **Smart home (optional):** Home Assistant REST API (`HA_URL`, `HA_TOKEN`) for lights on/off/dim, plugs, and thermostat. If not configured, BLINK says smart home isn't set up yet.
15. **Personal integrations:**
    - **Gmail:** list unread, summarize, search, read a thread, draft a reply. **Send is `confirm`.**
    - **Google Calendar:** today's and tomorrow's events, next event, create an event (`confirm`). Use Google OAuth with a local `credentials.json` and token stored in `blink/secrets/` (gitignored).
    - **GitHub:** my repos, open PRs and issues, recent commits (token in `.env`).
    - **JobFisher and MyBudgetDash:** create `my_apps.py` with a clean adapter interface and placeholder endpoints in `.env` (`JOBFISHER_API_URL`, `BUDGET_API_URL`) so I can wire in real endpoints later. Include example tools: "job application updates", "how much do I have left this week".
16. **Information on demand (free):** web search with DuckDuckGo (no key; Tavily/Brave only as optional upgrades), news headlines, weather (Open-Meteo, no key needed), stock and crypto prices (free endpoints), and summarize any URL or email on request.
17. **Proactive alerts:** APScheduler background monitors for upcoming calendar events (classes, work shifts, 30 min and 10 min before), important new emails, and job application status changes. Each candidate alert goes through a cheap LLM check ("is this worth interrupting Chad for? yes/no + one-line reason"). Respect quiet hours (default 11 pm–7 am) and a "Blink, hold my alerts" mode. Alerts flash the orb and are spoken briefly.
18. **Morning briefing:** at a configurable time (default 8:00 am weekdays), or when I say "good morning, Blink" or "brief me", BLINK gives a 45–60 second spoken summary of weather, today's calendar and work schedule, the count of unread important emails with one-line highlights, and any job-search updates.
19. **Holographic HUD:** the corner orb (above) plus a full HUD window that opens on click or "show the HUD". The HUD has a dark navy background, blue holographic panels with thin glowing borders and subtle scanlines, a large central orb, live status panels (time, weather, next event, unread email count, today's API spend, mic and brain status), and a scrolling conversation transcript. Built in HTML/CSS/JS inside Electron.
20. **Calls and texts through my iPhone:**
    - `lookup_contact(name)` searches Contacts by AppleScript and returns phone numbers. If several match, BLINK asks which one.
    - `send_text(contact_or_number, message)` sends through Messages by AppleScript (iMessage service, falling back to SMS). **`confirm`**, with read-back of the recipient and the exact message.
    - `place_call(contact_or_number)` runs `open "tel://NUMBER"` (routes through the iPhone via Continuity), with a FaceTime audio option. **`confirm`.**
    - `read_recent_texts(contact)` reads recent messages from `~/Library/Messages/chat.db` if Full Disk Access is granted, and degrades gracefully if not.
21. **Phased build order:** see section 5.
22. **Privacy & security:** local audio until the wake word; `confirm` on every risky action (sending texts, emails, calls, deleting, pushing code, quitting apps with unsaved work); WebSocket bound to localhost only; secrets in `.env`; full action log; a mic mute toggle that's visible on the orb (red ring when muted).
23. **Cost & quota awareness:** log every LLM, STT, and TTS call (provider, model, tokens or characters, estimated cost — $0 for free providers) to SQLite. Track free-tier usage against each provider's limits (Groq requests/min and /day, Claude Code usage). Commands: "Blink, how much quota do I have left?" and "what have I spent?". At 80% of a free limit BLINK warns me; at 100% it switches providers automatically. `BLINK_DAILY_BUDGET_USD` defaults to **0.00**, meaning paid providers are never called even if a key exists, until I raise it. Show quota usage and spend in the HUD.

---

## 5. Build order — complete, test, and commit each phase, then continue automatically

**Phase 1 – Foundation and text chat with personality**
Project structure, venv, `requirements.txt`, `.env.example`, `.gitignore`, `config.py`, `persona.md`, all brain providers plus the router (Groq + Claude Code working; Anthropic API stubbed and tested with mocks), streaming, short-term memory, cost tracker, situational context, and a terminal chat loop (`python -m blink.main --text`). Tests: provider mocks, cost math, context injection.

**Phase 2 – Voice in/out**
Push-to-talk first, then STT, streaming sentence-chunked TTS (with all three engines and fallback), barge-in, and latency logging. `python -m blink.main --voice`.

**Phase 3 – Wake word (hands-free)**
Porcupine/openWakeWord with the push-to-talk fallback, the always-on listening loop, a low-CPU check (target under 10% CPU idle on the Intel Mac), and the "stand down" kill switch.

**Phase 4 – Tools**
Registry and confirmation flow first. Then in order: time/date, weather, open/quit/focus apps, window control, Shortcuts, volume/brightness, calendar read, contacts lookup, **send_text, place_call**, developer tools, Gmail, GitHub, web search/news/stocks/crypto, my-apps adapters.

**Phase 5 – Long-term memory**
SQLite plus ChromaDB, remember/recall/forget tools, and automatic retrieval each turn.

**Phase 6 – Orb and HUD interface**
Electron app with the 200×200 transparent always-on-top corner orb (all states, mic/voice reactive, draggable, right-click menu), the full HUD window, and the WebSocket wiring. `run_blink.sh` starts the backend and Electron together. Add an optional macOS LaunchAgent (`docs/` instructions plus a plist) so BLINK can start at login, but **don't install it** — tell me how.

**Phase 7 – Proactive alerts and morning briefing**
Scheduler, monitors, the importance filter, quiet hours, and the briefing.

**Phase 8 – Smart home**
Home Assistant tools, fully optional.

**Final – Polish**
Run the full test suite, fix failures, write `README.md`, `docs/TESTING.md` and `docs/PERMISSIONS.md` (Microphone, Accessibility, Automation for Messages/Contacts/System Events/Calendar, Full Disk Access for reading texts, Screen Recording for screenshots, each with exact System Settings steps), and write a final summary in `PROGRESS.md` listing what works, what needs my verification, and the keys I still need to add.

---

## 6. Keys BLINK can use (document all of these in `.env.example`, grouped as FREE vs PAID-OPTIONAL)

**FREE (the default build uses only these):**
- `GROQ_API_KEY`, `GROQ_MODEL` (free tier, no card)
- `BLINK_BRAIN=auto`, `CLAUDE_CODE_PATH` (path to the `claude` CLI; uses my subscription)
- `OPENWAKEWORD_MODEL_PATH` (custom "Hey Blink" model)
- `WHISPER_MODEL=base.en`, `PIPER_VOICE`
- `GITHUB_TOKEN` (free personal access token)
- Google OAuth `credentials.json` path (Gmail + Calendar, free)
- `HA_URL`, `HA_TOKEN` (Home Assistant is free software)
- `JOBFISHER_API_URL`, `BUDGET_API_URL`
- `BLINK_USER_NAME=Chad`, `BLINK_LOCATION=Lakeland, FL`, `BLINK_TIMEZONE=America/New_York`
- `BLINK_DAILY_BUDGET_USD=0.00`, `BLINK_QUIET_HOURS=23:00-07:00`, `BLINK_BRIEFING_TIME=08:00`

**PAID — optional upgrades, leave blank (ignored while budget is 0.00):**
- `ANTHROPIC_API_KEY`, `BLINK_FAST_MODEL`, `BLINK_SMART_MODEL` (fastest Claude replies)
- `DEEPGRAM_API_KEY` (faster speech-to-text)
- `ELEVENLABS_API_KEY`, `ELEVENLABS_VOICE_ID` (movie-quality voice)
- `TAVILY_API_KEY` or `BRAVE_API_KEY` (better web search)
- `PICOVOICE_ACCESS_KEY` (alternative wake word)

---

## 7. Start now

1. Create `PROGRESS.md` with this plan as a checklist, including a "Cost" line confirming the build is running on the free stack.
2. Check my environment (macOS version, Python version, Homebrew, Node/npm, git, ffmpeg, portaudio) and install anything missing (tell me before any `sudo`).
3. Begin Phase 1 and keep going through every phase until BLINK is complete, pausing only for the reasons listed in "When to pause".
