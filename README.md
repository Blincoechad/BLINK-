# B·L·I·N·K — Blincoe's Intelligent Network Kernel

A J.A.R.V.I.S.-style voice assistant for Chad's Mac. Say the wake word anywhere in the room, ask for something, and BLINK answers out loud — and acts: opens apps, snaps windows, texts and calls through your iPhone, reads and drafts email, checks your calendar, scaffolds projects, runs dev servers, remembers things, and warns you before your next class or shift. A glowing blue holographic orb sits in the corner of your screen; click it for the full HUD.

**It costs $0.** Everything runs on your Mac or on free tiers, plus the Claude subscription you already pay for. Paid services are optional upgrades that stay switched off while `BLINK_DAILY_BUDGET_USD=0.00`.

| Part | Free default | Optional paid upgrade |
|---|---|---|
| Wake word | "Blink" — spotted by the local whisper.cpp server (`WAKE_ENGINE=whisper`); openWakeWord optional | — (Porcupine's free tier ended June 2026) |
| Speech-to-text | whisper.cpp `base.en` (local, ~0.5 s) | Deepgram |
| Voice | Piper `en_GB-alan-medium` (local) → macOS `say -v Daniel` fallback | ElevenLabs |
| Brain | Groq free tier (fast chat) + Claude Code `claude -p` on your subscription (private data, dev jobs, hard questions) | Anthropic API |
| Info | Open-Meteo weather, DuckDuckGo search, BBC/Google News RSS, Yahoo/CoinGecko prices | Tavily / Brave search |
| Memory | SQLite + ChromaDB (local) | — |
| UI | Electron orb + HUD | — |

---

## Quick start
```bash
cd ~/DesktopFolders/WebsiteBuild/B_L_I_N_K
./run_blink.sh
```
That's it once setup is done (below). The orb appears bottom-right; BLINK greets you.

- **Talk:** start with **"Blink"**, either in one breath ("Blink, what time is it?") or on its own and then your request. "Hey Blink" works too. Or press **⌥ Space**, or double-click the orb.
- **HUD:** click the orb, or say *"show the HUD"*.
- **Menu:** right-click the orb → Mute mic · Push to talk · Stop speaking · Open HUD · Settings (.env) · Quit.
- **Stop:** *"Blink, stand down"* / *"Blink, cancel"*, the HUD's **Stop** button, or `Esc` in the HUD.

### Every command
| Command | What it does |
|---|---|
| `./run_blink.sh` | Backend + orb (wake word + push-to-talk + alerts) |
| `./run_blink.sh --ptt` | Push-to-talk only, no always-on wake word |
| `./run_blink.sh --server` | No microphone — type in the HUD, BLINK still speaks |
| `./run_blink.sh --hud` | Also open the HUD at start |
| `./run_blink.sh --no-ui` | Backend only, voice in the terminal |
| `./run_blink.sh --no-scheduler` | No proactive alerts / briefing |
| `./run_blink.sh --silent` | Don't play audio (testing) |
| `.venv/bin/python -m blink.main --text` | Text chat in the terminal |
| `.venv/bin/python -m blink.main --voice` | Voice loop in the terminal, no orb |
| `.venv/bin/python -m blink.tools.google --auth` | One-time Google Calendar sign-in |
| `.venv/bin/python -m blink.tools.google --check` | Your calendars and next three events |
| `.venv/bin/python -m blink.audio.tts --compare` | Hear the British voices and pick one |
| `.venv/bin/python -m blink.audio.stt --benchmark` | Compare whisper tiny.en vs base.en |
| `.venv/bin/python -m pytest -q` | Run the test suite |
| `./scripts/download_models.sh` | Download whisper + Piper + wake-word models |
| `./scripts/build_whisper.sh` | Build whisper.cpp into `vendor/` |
| `open ui/orb/preview.html` | See every orb state |

### Things to say
- *"What's the weather tomorrow?"* · *"What's on my calendar today?"* · *"What's on this week?"* · *"When do I work next?"* · *"Do I work Saturday?"* · *"Add dentist Tuesday at 3."*
- (with Gmail on) *"Any important emails?"* · *"Read the one from my manager."* · *"Draft a reply saying I'll be there."*
- *"Text Mom I'm on my way."* · *"Call Dad."* · *"Read my recent texts from Sam."*
- *"Open Visual Studio Code."* · *"Snap Safari to the right."* · *"Volume 30."* · *"Take a screenshot."* · *"Lock the screen."*
- *"On my screen, what does this error mean?"* · *"What am I looking at?"* · *"Summarise the article on my left monitor."* — BLINK captures every monitor right then and answers (Claude Code, ~6 s).
- *"Create a Vite project called portfolio."* · *"Start the dev server for portfolio."* · *"Git status on JobFisher."* · *"Commit it with the message 'fix nav'."*
- *"Have Claude add a dark-mode toggle to portfolio."* (BLINK reads the job back first; after your yes it runs in the background and BLINK tells you when it's done)
- *"Remember that my mom's birthday is March 3rd."* · *"What do you know about me?"* · *"Forget my coffee order."*
- *"What's Bitcoin at?"* · *"Apple stock?"* · *"Tech headlines."* · *"Search for Vite environment variables."* · *"Summarise this page: …"*
- *"How much quota do I have left?"* · *"What have I spent?"*
- *"Good morning, Blink"* / *"Brief me."* · *"Hold my alerts."* · *"Resume alerts."*
- *"Turn the desk lamp to 40 percent."* (with Home Assistant)

Risky actions — texts, emails, calls, calendar events, deleting, git commit/push, coding jobs, quitting an app with unsaved work, sleep/restart — are **read back first**: *"Texting Mom: 'On my way.' Shall I send it, sir?"* Only a clear **yes / confirmed / do it / send it** runs it; anything else cancels. Every action is logged to `blink/logs/actions.log`.

---

## Setup from scratch
Already done on Chad's Mac during the build — listed so it can be repeated.

1. **Homebrew tools:** `brew install python@3.12 portaudio` (Node 18+ and git are also needed).
2. **Python env:**
   ```bash
   /usr/local/opt/python@3.12/bin/python3.12 -m venv .venv
   .venv/bin/pip install -r requirements.txt
   ```
   Python 3.12 is required: `onnxruntime` stopped shipping Intel-Mac builds after 1.23.2 (Python ≤ 3.13), and `bcrypt` is pinned below 5 for the same reason.
3. **Speech-to-text:** `./scripts/build_whisper.sh` (2 minutes). `brew install whisper-cpp` also works but compiles a long dependency chain on this macOS version.
4. **Models:** `./scripts/download_models.sh`
5. **UI:** `cd ui/electron && npm install`
6. **Config:** `cp .env.example .env`, then add keys (next section).
7. **Permissions:** follow [docs/PERMISSIONS.md](docs/PERMISSIONS.md).

---

## Keys — what they are and where to get them
All go in `.env` (gitignored). Every one is optional; BLINK says what's missing instead of crashing. The HUD's **Setup** panel lists what's still off.

### Groq — FREE, no credit card (recommended)
Makes everyday chat fast (~0.5 s to first word instead of ~2 s).
1. Go to **https://console.groq.com** and sign in with Google, GitHub or email.
2. Left menu → **API Keys** → **Create API Key** → name it `BLINK` → copy it.
3. In `.env`: `GROQ_API_KEY=gsk_…`
4. Never add a payment method — the free tier needs none.
Free limits for `openai/gpt-oss-120b` (Dec 2026; Groq retired the Llama 3.x models): about 30 requests/min, 1,000 requests/day, 12,000 tokens/min. Check **console.groq.com → Settings → Limits** for your account's exact numbers and copy them into `GROQ_*_LIMIT` in `.env`. BLINK warns at 80% and switches to Claude Code at 100%.

### Claude Code — FREE on your subscription
Already installed and logged in. BLINK runs `claude -p` with your subscription for private data (email, texts, contacts, memories), developer jobs and complex questions. `CLAUDE_CODE_DAILY_SOFT_LIMIT=150` is BLINK's own cap to protect your plan's limits; the HUD also shows your plan's 5-hour usage as reported by Claude Code.

### Google Calendar — FREE
BLINK reads every calendar that's switched on in Google Calendar (synced work shifts included) and adds events to your main one, after a spoken yes. It can't edit or delete. It never asks for Gmail unless you turn that on.
1. Open **https://console.cloud.google.com** → project picker → **New Project** → name `BLINK` → Create. No billing needed.
2. **APIs & Services → Library** → enable **Google Calendar API**. Nothing else.
3. **APIs & Services → OAuth consent screen** (Google Auth Platform) → **Get started**: app name `BLINK`, your Gmail as support email, audience **External**, contact email → Create.
4. **Audience → Publish app → Confirm.** Left in **Testing**, Google ends the sign-in every 7 days. Publishing only means the sign-in lasts; nobody can see your calendar through it, and no review is needed for your own use.
5. **Clients → Create client → Desktop app** → name `BLINK Desktop` → Create → **Download JSON**.
6. Move it to `blink/secrets/credentials.json`.
7. Run `.venv/bin/python -m blink.tools.google --auth`. In the browser choose your account, click **Advanced → Go to BLINK** past "Google hasn't verified this app" (it's your own app), tick **both** Calendar boxes and continue. The sign-in is saved to `blink/secrets/google_token.json`, readable only by you.
8. Run `.venv/bin/python -m blink.tools.google --check` to see your calendars and next three events.
9. Tell BLINK which events are work shifts, in `.env`: `BLINK_WORK_CALENDARS=` (calendar names) and/or `BLINK_WORK_TITLES=` (words in the title). Until then it says it doesn't know rather than guess. Some scheduling apps only send a start time, as a 5-minute event: BLINK treats a shift of 15 minutes or less as "starts at", says the end time isn't listed, and doesn't assume you're free afterwards.
10. Restart BLINK.

The calendar is refreshed every 5 minutes in the background, so answers don't wait for Google. If the sign-in expires or Google can't be reached, BLINK says so; it never calls your day clear without having read it.

**Gmail (optional, off):** enable the **Gmail API** in step 2's Library, set `GOOGLE_GMAIL=on` in `.env`, then repeat steps 7 and 10.

### GitHub — FREE
1. **https://github.com/settings/personal-access-tokens** → **Generate new token** (fine-grained).
2. Name `BLINK`, expiration 90 days, **Repository access: All repositories**.
3. Permissions (all **Read-only**): Contents, Issues, Pull requests, Metadata.
4. Generate, then copy into `.env`: `GITHUB_TOKEN=github_pat_…`

### Home Assistant — FREE, optional
`HA_URL=http://homeassistant.local:8123` and `HA_TOKEN=` from your Home Assistant profile → **Security → Long-lived access tokens → Create token**.

### JobFisher & MyBudgetDash
Set `JOBFISHER_API_URL` / `BUDGET_API_URL` when those apps expose an API. The adapters live in `blink/tools/my_apps.py`; each is one method to adjust (expected endpoints are documented at the top of the file).

### Paid upgrades (leave blank; ignored while the budget is 0.00)
`ANTHROPIC_API_KEY` (console.anthropic.com) · `DEEPGRAM_API_KEY` (deepgram.com) · `ELEVENLABS_API_KEY` + `ELEVENLABS_VOICE_ID` (elevenlabs.io) · `TAVILY_API_KEY` / `BRAVE_API_KEY` · `PICOVOICE_ACCESS_KEY`. To enable them, set a key **and** raise `BLINK_DAILY_BUDGET_USD` (e.g. `1.00`). BLINK stops calling paid services once the day's spend reaches the budget.

---

## How the "Blink" wake word works
With `WAKE_ENGINE=whisper` (the default), BLINK cuts the mic audio into bursts of speech and has the local whisper.cpp server transcribe each one (about 0.5 s). It wakes only when **Blink is the first word** (after an optional "hey"/"ok"). "Don't blink", "a blank page" and "link the file" don't trigger it. Nothing leaves the Mac; Deepgram is never used for this. In tests with 7 macOS voices it caught 48 of 49 wake phrases with 0 false triggers in 42 other sentences.
- Change the name with `WAKE_PHRASE=` in `.env`.
- Trade-off: whisper runs on every burst of speech the mic hears, so a TV or a nearby conversation costs some CPU. If that matters, train a tiny always-on model (below) and set `WAKE_ENGINE=openwakeword`.

## Training an openWakeWord model (optional; free, ~1 hour, mostly waiting)
openWakeWord trains a custom model from synthetic speech in a free Google Colab notebook. No recordings are needed.
1. Open **https://github.com/dscripka/openWakeWord** → `notebooks/automatic_model_training.ipynb` → **Open in Colab** (or upload the notebook at colab.research.google.com).
2. **Runtime → Change runtime type → T4 GPU** (free).
3. In the config cell set `target_phrase = "hey blink"` and `model_name = "hey_blink"`. Optional: add near-misses like "hey blank" or "hey link" as negatives.
4. **Runtime → Run all.** It generates thousands of synthetic clips, augments them and trains (~45–60 minutes).
5. Download the resulting `hey_blink.onnx` from the Colab file browser.
6. Move it to `models/hey_blink.onnx` and set `OPENWAKEWORD_MODEL_PATH=models/hey_blink.onnx` and `WAKE_ENGINE=openwakeword` in `.env`.
7. Restart BLINK and say **"Hey Blink"**. Too sensitive or not sensitive enough? Adjust `WAKEWORD_THRESHOLD` (0.3–0.8).

---

## Choosing the voice
`.venv/bin/python -m blink.audio.tts --compare` plays the same line in Piper **Alan** (Southern British), Piper **Northern English Male**, and macOS **Daniel**. Then set `PIPER_VOICE=en_GB-alan-medium` or `en_GB-northern_english_male-medium`, or `TTS_ENGINE=say`. For an even better free macOS voice, download **Daniel (Enhanced)** in System Settings → Accessibility → Spoken Content → System voice → Manage Voices.

## Cost & quota
- `BLINK_DAILY_BUDGET_USD=0.00` means paid providers are never called, even if a key exists.
- Every LLM, STT and TTS call is logged to `blink/data/blink.db` with provider, model, tokens or characters, and estimated cost (always $0.00 for free providers).
- *"How much quota do I have left?"* reads out Groq, Claude Code and your plan's 5-hour window. The HUD shows the same as bars.
- At 80% of a free limit BLINK warns you. At 100% it switches brains automatically.

## Privacy
- No audio leaves the Mac until the wake word fires. Wake word and speech-to-text are 100% local.
- The UI WebSocket is bound to `127.0.0.1` only.
- Calendar events, email bodies, texts, contacts, clipboard and memories are marked **private**: they go to Claude Code or the paid Anthropic API, **never to Groq**. They are also redacted from history before any Groq call.
- Secrets live in `.env` and `blink/secrets/`, both gitignored.
- The mic mute (orb menu or HUD) shows a red ring on the orb.

## Architecture
```
Mic ─► openWakeWord ─► VAD recorder ─► whisper.cpp ─┐
⌥ Space / orb / HUD text ───────────────────────────┤
                                                    ▼
                                Agent: persona + situational context + memories
                                       │ stream                ▲ tool results
                                       ▼                       │
               Router: Groq ⇄ Claude Code ⇄ (Anthropic API)  Tool registry (safe / confirm)
                                       │ sentences
                                       ▼
                     Piper / say / (ElevenLabs) ─► speaker   ◄── barge-in (VAD + echo guard)
State + levels + transcript ─► WebSocket 127.0.0.1:47823 ─► Electron orb + HUD
APScheduler monitors ─► importance filter ─► quiet hours / hold ─► spoken alerts
```
Code map: `blink/main.py` (orchestrator) · `agent.py` (turn loop) · `brain/` · `audio/` · `tools/` · `memory/` · `proactive/` · `cost/tracker.py` · `server.py` · `ui/orb`, `ui/hud`, `ui/electron`. The personality lives in `blink/persona.md`, so edit it to tune BLINK's voice everywhere.

## Start at login (optional)
See [docs/LAUNCH_AT_LOGIN.md](docs/LAUNCH_AT_LOGIN.md). The plist is included but **not installed**.

---

## Troubleshooting
| Symptom | Fix |
|---|---|
| Orb says **Offline** | Backend not running or crashed: check `blink/logs/blink.log`. Port clash? Change `BLINK_WS_PORT` (the orb reads it from `.env`). |
| "No brain available" | Add `GROQ_API_KEY`, or check Claude Code works: `claude -p "hi"`. |
| BLINK doesn't hear anything | Microphone permission for Terminal (PERMISSIONS.md §1). HUD → Systems → Microphone should say `on`. |
| Wake word never fires | Speak clearly at normal volume; lower `WAKEWORD_THRESHOLD` to 0.4. Use ⌥ Space meanwhile. |
| Wake word fires randomly | Raise `WAKEWORD_THRESHOLD` to 0.6–0.7. |
| BLINK interrupts itself | Raise `BARGE_IN_ECHO_FACTOR` (3.5–5), use headphones, or set `BARGE_IN=off`. |
| "Speech recognition unavailable" | Run `./scripts/build_whisper.sh` and `./scripts/download_models.sh`. |
| Robotic voice | Piper model missing → `./scripts/download_models.sh`. The first reply after start is slower while Piper loads (~5 s). |
| ⌥ Space does nothing | Another app owns the shortcut (e.g. Raycast/Alfred). Use double-click on the orb, or change the shortcut in `ui/electron/main.js` (`HOTKEY`). |
| Texts / calls fail | Continuity setup + Automation permission (PERMISSIONS.md). Make sure Messages is signed in. |
| "Can't read texts" | Full Disk Access for Terminal (PERMISSIONS.md §5). |
| Window commands fail | Accessibility for Terminal (PERMISSIONS.md §2). |
| "Your Google sign-in has expired" | Re-run `.venv/bin/python -m blink.tools.google --auth`. If it happens every week, publish the app (Google Calendar step 4). |
| Groq switched off mid-day | Free daily quota reached; BLINK moves to Claude Code automatically; its counter resets at local midnight. |
| `pip install` fails on bcrypt / onnxruntime | Use Python 3.12 and the pinned `requirements.txt` (Intel-Mac wheels). |
| Reset everything | Quit BLINK; delete `blink/data/` (usage, memory, alert history). Settings stay in `.env`. |

Logs: `blink/logs/blink.log` (app) · `blink/logs/actions.log` (every tool action) · `blink/logs/devserver-*.log`.
