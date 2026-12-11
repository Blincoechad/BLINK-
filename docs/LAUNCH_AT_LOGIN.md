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
- macOS asks for Microphone / Accessibility permissions again for processes started this way (they run under `bash`/`python3.12`/`Electron`). Approve them once — see `PERMISSIONS.md`.
- If you move the project folder, edit the three paths in the plist first.
- Prefer push-to-talk at login? Change the program line to `.../run_blink.sh --ptt`.
