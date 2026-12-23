# BLINK — macOS permissions

macOS gives permissions to **the app that launches BLINK**. If you start BLINK with `./run_blink.sh` from **Terminal**, Terminal is the app that needs these (the Python backend inherits them). If you use iTerm, VS Code's terminal, or the LaunchAgent, grant them to that app instead. The orb itself (Electron) only needs to be allowed to run.

Every one is optional — BLINK keeps working without it and tells you what's missing.

All paths below are in **System Settings → Privacy & Security** (Apple menu  → System Settings…).

| Permission | Needed for | What happens without it |
|---|---|---|
| Microphone | Wake word, voice commands | Text-only (type in the HUD or use `--text`) |
| Accessibility | Window control, brightness keys, lock screen, ⌥ Space hotkey in terminal mode | Those tools explain they need it |
| Input Monitoring | ⌥ Space push-to-talk when running without the orb (`--voice`) | Use the orb's ⌥ Space instead (Electron needs no permission) |
| Automation | Messages, Contacts, System Events, Finder | Texts / contacts / app quitting / Trash fail with a hint |
| Full Disk Access | Reading recent texts (`~/Library/Messages/chat.db`) | "I'd need Full Disk Access to read your texts" |
| Screen Recording | Screenshots | Screenshot tool reports it needs it |

---

## 1. Microphone
1. System Settings → **Privacy & Security** → **Microphone**.
2. Turn on **Terminal** (or whichever app launches BLINK).
3. If it isn't listed: start BLINK once (`./run_blink.sh`) — macOS shows a prompt; click **Allow**.
4. Quit and reopen Terminal after changing it.

## 2. Accessibility
1. **Privacy & Security** → **Accessibility**.
2. Click **+**, choose **Applications → Utilities → Terminal**, then switch it on.
3. Restart BLINK.

## 3. Input Monitoring (only for `--voice` terminal mode)
1. **Privacy & Security** → **Input Monitoring** → **+** → Terminal → on.
2. Restart Terminal.

## 4. Automation (Messages, Contacts, System Events, Finder)
These are asked **the first time BLINK uses each app** — a dialog says *"Terminal wants access to control Messages"*. Click **OK**. To review or fix later:
1. **Privacy & Security** → **Automation**.
2. Expand **Terminal** and make sure **Messages**, **Contacts**, **System Events** and **Finder** are on.
3. Contacts may also appear separately under **Privacy & Security → Contacts** — switch Terminal on there too.
4. Calendar: BLINK uses **Google Calendar** through the API, so the macOS Calendar permission isn't needed. (If macOS asks for Calendar anyway, it's safe to allow.)

Tip — trigger all prompts at once: in the HUD type *"look up Mom in my contacts"*, *"list running apps"*, and *"what shortcuts do I have"*.

## 5. Full Disk Access (reading texts)
1. **Privacy & Security** → **Full Disk Access**.
2. **+** → Terminal → on. Restart Terminal.
BLINK only ever opens `chat.db` **read-only**, and text contents are treated as private (never sent to Groq).

## 6. Screen Recording (screenshots and "on my screen" questions)
1. **Privacy & Security** → **Screen & System Audio Recording**.
2. **+** → the app that runs BLINK → on. For the LaunchAgent that's **Python.app** (path in `LAUNCH_AT_LOGIN.md`): in the file picker press **⌘⇧G** (not the search box) and paste the path. From Terminal, pick Terminal.
3. Restart BLINK (`launchctl kickstart -k gui/$(id -u)/com.blink.assistant`).

Without it, macOS hands back only the wallpaper and menu bar, and BLINK says it can't see your windows.

## 7. Screen control (BLINK operating apps: "click the first result", "switch Calendar to week view")
Uses **Accessibility** (section 2) to read and press controls and **Screen Recording** (section 6) for the
occasional screenshot, both for **Python.app**, the LaunchAgent's Python, not Terminal and not bash.
- macOS checks the *responsible* process. Under launchd that is the job's executable, so the LaunchAgent must
  run Python directly (`run_blink.sh` execs it). A bash executable has no permission and screenshots fail with
  "could not create image".
- Check as BLINK sees it: `scripts/inspect_as_blink.sh Calculator` (prints both permissions, then the window).
- Chrome, Edge and Brave expose web pages only after BLINK switches on their accessibility
  (`AXManualAccessibility`). No extra permission is needed.
- Esc stops a job through the orb's global shortcut (no Input Monitoring). Moving the mouse and "stand down"
  work without the orb.
- Off switch: `SCREEN_CONTROL=off` in `.env`, then restart BLINK.

---

## iPhone calls & texts (Continuity)
Calls and SMS go **through your iPhone**. One-time setup (same Apple ID, both on the same Wi-Fi with Bluetooth on):
- **iPhone:** Settings → Apps → Phone → **Calls on Other Devices** → on, and enable your Mac.
- **iPhone:** Settings → Apps → Messages → **Text Message Forwarding** → enable your Mac.
- **Mac:** FaceTime → Settings → **Calls from iPhone** → on.
- **Mac:** Messages → Settings → iMessage → signed in with your Apple ID.

When BLINK places a call, macOS may show a small **Call** prompt — click it (Apple requires that for `tel://` links).

## Do Not Disturb
macOS has no command for Focus, so BLINK runs two Shortcuts you create once:
1. Open **Shortcuts** → **+** → search the action **Set Focus** → *Turn Do Not Disturb On* → name it **`BLINK DND On`**.
2. Repeat with *Turn Do Not Disturb Off* → name it **`BLINK DND Off`**.
Then: *"Blink, turn on do not disturb."*

## Brightness (optional, more precise)
Without extra software BLINK presses the brightness keys (needs Accessibility). For exact levels: `brew install brightness`.
