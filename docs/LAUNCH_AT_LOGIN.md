# Start BLINK at login (optional)

BLINK ships a macOS LaunchAgent at `docs/com.blink.assistant.plist`. **It is not installed** — do this only if you want BLINK to start every time you log in.

## Install
```bash
cp docs/com.blink.assistant.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.blink.assistant.plist
```
BLINK starts immediately and at every login. Logs: `blink/logs/launchagent.*.log`.

## Remove
```bash
launchctl unload ~/Library/LaunchAgents/com.blink.assistant.plist
rm ~/Library/LaunchAgents/com.blink.assistant.plist
```

## Notes
- **Permissions go to Python, not your terminal.** Started by launchd, the backend is its own "responsible" app: `/usr/local/Cellar/python@3.12/3.12.16/Frameworks/Python.framework/Versions/3.12/Resources/Python.app` (in the **+** file picker press ⌘⇧G and paste that path). Grant it **Microphone** and **Accessibility**; Automation prompts (Messages, Contacts, System Events, Finder) appear on first use. See `PERMISSIONS.md`.
- **Until Microphone is decided the backend waits** inside the call that opens the mic: no orb connection, nothing in the log after the "Off: …" lines. Allow the prompt (or switch Python on under Privacy & Security → Microphone), then restart the agent:
  ```bash
  launchctl kickstart -k gui/$(id -u)/com.blink.assistant
  ```
  If an old backend is still around (`pgrep -fl blink.main`), stop it first — one stuck in the mic call can ignore the normal stop signal.
- launchd starts with a bare PATH, so the plist sets `PATH` itself (nvm's Node for the orb, `~/.local/bin` for Claude Code). If nvm switches Node versions, update the version in the plist and reinstall it.
- A Python upgrade (new Cellar path) counts as a new app to macOS: grant the permissions again.
- If you move the project folder, edit the three paths in the plist first.
- Prefer push-to-talk at login? Change the program line to `.../run_blink.sh --ptt`.
