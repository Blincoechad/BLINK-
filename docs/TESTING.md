# BLINK — Testing

## Automated tests (no mic, speakers, network or real apps needed)
```bash
.venv/bin/python -m pytest -q          # whole suite (~15 s)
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
| `test_pipeline.py` | One full voice turn with synthetic audio |
| `test_tools.py` | Every tool's schema, risk levels, AppleScript quoting, Messages iMessage→SMS, ambiguous contacts, `tel://` calls, chat.db reading, project templates, Trash (never `rm`), a real dev-server start/stop |
| `test_memory.py` | SQLite + ChromaDB recall with real local embeddings, de-duplication, forget, keyword fallback |
| `test_proactive.py` | Calendar 30/10-min alerts, email candidates (private), job status changes, importance filter, quiet hours, hold/resume, briefing |
| `test_smarthome.py` | Home Assistant lights / plugs / thermostat (fake HA) |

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
- [ ] It stops listening ~0.7 s after you finish talking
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
- [ ] *"Have Claude add a contact form to test site"* → BLINK announces when Claude Code finishes
- [ ] *"Delete the test site folder"* → read-back → yes → it's in the Trash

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
