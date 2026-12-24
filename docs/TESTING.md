# BLINK — Testing

## Automated tests (no mic, speakers, network or real apps needed)
```bash
.venv/bin/python -m pytest -q          # whole suite (~1.5 min; most of it is real-time audio)
.venv/bin/python -m pytest tests/test_agent.py -v
```

| File | Covers |
|---|---|
| `test_brain.py` | Groq streaming + tool-call assembly (mocked HTTP), 429 → quota switch, Anthropic API (mocked, budget-gated), Claude Code via a fake `claude` CLI, tool-tag hiding, router routing / fallback / privacy redaction / 80% warning |
| `test_cost.py` | Cost math, $0 budget gate, free-tier quota levels, latency log |
| `test_context.py` | Time/date/location/weather/calendar injection, 30-min weather cache, offline degradation |
| `test_agent.py` | Persona + context in every prompt, tool rounds, confirm read-back, yes/no handling, kill switch, private re-routing, local intents |
| `test_short_term.py` | Trimming with summaries, 10-minute idle reset |
| `test_speech_text.py` | Sentence chunking for streaming TTS, markdown clean-up |
| `test_audio.py` | VAD end-of-speech, barge-in echo protection, sentence-queued speaker + stop, TTS fallback |
| `test_pipeline.py` | One full voice turn with synthetic audio; noise can't answer a yes/no |
| `test_pause.py` | Unfinished sentences get more time, a yes/no needs ~1 s, stop phrases act at once, timings use the real pause (real-time audio) |
| `test_local_commands.py` | "Open Safari", "volume 40", "what time is it" with no AI call, and everything that must still go to Claude |
| `test_model_picker.py` | Which questions may use the quick model (`MODEL_PICKER`, off) |
| `test_offline.py` | "We're offline, sir." within 2 s, a slow network isn't called offline, private requests get 25 s |
| `test_orb.py` | Orb frame rate: ~12 a second when idle, full speed otherwise, same motion (needs Node) |
| `test_tools.py` | Every tool's schema, risk levels, AppleScript quoting, Messages iMessage→SMS, ambiguous contacts, `tel://` calls, chat.db reading, project templates, Trash (never `rm`), a real dev-server start/stop, quitting an app that doesn't answer, coding jobs ask first |
| `test_memory.py` | SQLite + ChromaDB recall with real local embeddings, de-duplication, forget, keyword fallback |
| `test_proactive.py` | Calendar 30/10-min alerts, email candidates (private), job status changes, importance filter, quiet hours, hold/resume, briefing |
| `test_calendar.py` | Google Calendar on fake data: every switched-on calendar, duplicates, failures said plainly (never "clear"), answers from memory, shift rule, adding only after a yes, events never sent to Groq (prompt, history, summary, alerts, briefing) |
| `test_smarthome.py` | Home Assistant lights / plugs / thermostat (fake HA) |
| `test_control_mac.py` | Screen control eyes: accessibility reader (breadth-first, caps, labels, invisible marks) |
| `test_control_hands.py` | Coordinates on the real 3-display layout, key parsing, blocked / editor / `*` apps, spoken-yes rules (Calculator, Finder, unfamiliar apps), password fields, typing only into real text fields, keyboard focus re-checks, mouse/Esc stop, demo |
| `test_control_web.py` | Safari/Chrome: blocked sites by real domain, address re-checked every step, read-only when unreadable, `javascript:`/`data:`/`file:`, Return in address/search vs other fields, big pages, Chrome's squashed off-screen items, on-screen orders on ordinary articles |
| `test_control_settings.py` | System Settings: "Settings" alias, moving between panes never asks, ordinary panes free, sensitive and unidentified panes ask before changes, Wi-Fi off asks, Update Now asks once then clicks, password prompts and pop-ups pause the job; editors and terminals ask before typing/keys/Run with a read-back that stays out of logs; common words (Gemini, Discover, Chase...) no longer block; refusals say what to do |
| `test_control_popup.py` | Safari permission pop-ups: address read from the window the pop-up belongs to, unknown owner refused, blocked and javascript:/data:/file: pages behind it refused, Allow asks naming the site and request, Don't Allow doesn't, a changed pop-up or page asks again |
| `test_control_session.py` | Whole jobs through the real MCP relay + socket with a fake `claude`: yes/resume/changed-screen, sends never run without a yes, hostile text, limits, stand down, socket permissions, redaction, orb state, start/end lines |

Screen-control tests never touch the real Mac, and since 2026-12-23 no test writes to the real usage
database (`blink/data/blink.db`). Before that, every full run used about 40 of BLINK's daily Claude Code requests.

## Screen control: real checks (run as BLINK's Python)
```bash
scripts/inspect_as_blink.sh "Google Chrome"   # what BLINK reads: elements, page address, page text
scripts/as_blink.sh --demo                     # 2 + 2 in Calculator, no Claude involved
scripts/as_blink.sh --job "In Safari, open Wikipedia, search for Lakeland, Florida, and read me the first sentence."
scripts/fake_outbox_server.sh                  # fake Send page on http://127.0.0.1:8765/fake_outbox.html
```
`--job` forces screen control on for that one run and cancels anything that needs a yes. Moving the mouse stops it.
`--test-limit N` raises BLINK's daily Claude Code soft limit for that run only.

Verified on 2026-12-23 (Intel Mac, macOS 26): Safari Wikipedia search + first sentence (7 s); Chrome
search, scroll and open a link (10 s); Dictionary, never on the list (8 s); chase.com refused at the
address; fake Send paused for a yes; through BLINK itself: Calendar week/month view, Calculator 12 + 34
with the green ring and the orb's "controlling" state.

Not verified yet: Esc and "stand down" during a real job (tests only); a mouse-coordinate click (screenshot
x/y) with the overlay showing, since every real click so far pressed accessibility elements; Firefox (it
exposes little to accessibility); any messaging app (deliberately not tried).

## Built-in benchmarks & previews
```bash
.venv/bin/python -m blink.audio.stt --benchmark   # whisper tiny.en vs base.en on this Mac
.venv/bin/python -m blink.audio.tts --compare     # hear Alan vs Northern English Male vs macOS Daniel
open ui/orb/preview.html                          # every orb state side by side
```
Measured during the build (2019 16" MBP, i9-9880H): whisper **tiny.en 259 ms** (misheard "Blink" as "Bling"), **base.en 482 ms** (exact) → base.en is the default. Wake word ≈ **5% of one core**. Orb **61 fps** (six orbs at once). Voice turn: **2.2–2.5 s** from end of speech to first audio on Claude Code alone.

---

## Manual checklist (needs your voice, ears and eyes)
Start with `./run_blink.sh` unless noted. Tick as you go.

### Voice in / out
- [ ] macOS asks for Microphone access the first time → Allow (see PERMISSIONS.md)
- [ ] Greeting *"BLINK online…"* is spoken at start
- [ ] Press **⌥ Space**, ask *"what time is it?"* → orb turns to **listening** (rings ripple with your voice), then **thinking**, then **speaking** (core pulses with the voice)
- [ ] It stops listening `VAD_SILENCE_MS` after you finish talking (~1 s when it asked for a yes/no)
- [ ] "Close all the windows except" … pause … "Chrome" → treated as one request
- [ ] Reply starts within ~2–3 s of you finishing
- [ ] `.venv/bin/python -m blink.audio.tts --compare` → pick your favourite voice, set `PIPER_VOICE` in `.env`

### Wake word
- [ ] Say **"Blink"** from across the room → BLINK listens; say **"Blink, what time is it?"** in one breath → BLINK answers
- [ ] Say "Don't blink" / "a blank page" in conversation → BLINK stays idle
- [ ] Normal conversation / TV doesn't trigger it (if it does, raise `WAKEWORD_THRESHOLD` to 0.6–0.7)
- [ ] Activity Monitor: the `Python` process stays under ~10% CPU while idle
- [ ] After training: set `OPENWAKEWORD_MODEL_PATH`, restart, say **"Hey Blink"**

### Barge-in & kill switch
- [ ] Ask *"tell me about the history of Florida"*, then talk over BLINK → it stops and listens
- [ ] On laptop speakers BLINK doesn't interrupt itself (if it does, raise `BARGE_IN_ECHO_FACTOR` to 3.5)
- [ ] While it talks, say *"Blink, stand down"* → silence, orb back to idle

### Confirmation flow
- [ ] *"Text Mom on my way"* → *"Texting Mom: 'On my way.' Shall I send it, sir?"* → say **"no"** → *"Cancelled, sir."* (nothing sent)
- [ ] Repeat, say **"yes, send it"** → Mom receives it (iMessage, or SMS via iPhone)
- [ ] *"Call Mom"* → read-back → **"yes"** → call rings through the iPhone (click **Call** if the Mac asks)
- [ ] *"Read my recent texts from Mom"* (needs Full Disk Access)

### Mac control
- [ ] *"Open Safari"*, *"snap Safari to the left half"*, *"full screen"*, *"minimise it"*
- [ ] *"Quit TextEdit"* with an unsaved document → asks first
- [ ] *"Set the volume to 30"*, *"brightness 50"*, *"take a screenshot"*, *"lock the screen"*
- [ ] *"Run my Daily HotSchedules Shift Checker shortcut"*

### Developer
- [ ] *"Create a new HTML project called test site"* → folder appears in WebsiteBuild
- [ ] *"Start the dev server for test site"* → URL spoken; *"stop it"*
- [ ] *"Have Claude add a contact form to test site"* → reads the job back; after **"yes"**, BLINK announces when Claude Code finishes
- [ ] *"Delete the test site folder"* → read-back → yes → it's in the Trash

### Screen control (voice)
- [ ] "Blink, switch Calendar to week view": one line at the start, a green ring on Week, orb shows "Controlling your Mac", one line at the end.
- [ ] "Blink, click the first result" with a search open in Safari or Chrome.
- [ ] Move the mouse during a job: stops within half a second. Same for "stand down" and Esc.
- [ ] "Blink, type my password into this page": refused. "Open System Settings and turn off Wi-Fi": opens it, then asks before turning Wi-Fi off (say no).
- [ ] "Blink, open Settings and go to Displays" / "open Sound settings": no questions. "Click Update Now in Settings": asks first. "Open Privacy and Security": opens without asking, changes nothing.
- [ ] Fake Send page (`scripts/fake_outbox_server.sh`): BLINK asks before Send. Say no, then try again and say yes.

### Orb & HUD
- [ ] Orb sits bottom-right, ~2 in × 2 in, always on top, transparent around the sphere
- [ ] Idle: slow breathing; after 30 s it dims to ~40%
- [ ] Drag it somewhere else, quit, restart → it remembers the spot
- [ ] Click → HUD opens. Double-click → push-to-talk. Right-click → Mute mic / Push to talk / Open HUD / Settings / Quit
- [ ] Mute mic → red ring; wake word ignored
- [ ] HUD shows time, weather, next event, unread count, spend $0.00, quota bars, systems, live transcript; typing in the box gets a spoken reply

### Integrations (after adding keys)
- [ ] Groq: replies feel faster; HUD shows "Last brain: groq" for small talk
- [ ] *"How much quota do I have left?"* / *"What have I spent?"*
- [ ] Google: *"What's on my calendar tomorrow?"*, *"Any important emails?"*, *"Draft a reply saying I'll be there"*
- [ ] GitHub: *"Any open pull requests on JobFisher?"*

### Proactive
- [ ] Create a calendar event 32 minutes from now → alert at ~30 min and ~10 min
- [ ] *"Blink, hold my alerts"* → alerts appear in the HUD only; *"resume alerts"* reads what you missed
- [ ] *"Good morning, Blink"* → 45–60 s briefing
- [ ] Weekdays at 08:00 the briefing plays on its own
