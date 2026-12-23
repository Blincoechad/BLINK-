#!/bin/bash
# Run `python -m blink.control.mac <args>` the way BLINK's LaunchAgent runs Python, so macOS checks
# Python.app's permissions (not your terminal's). Runs exactly once, prints its output here.
#
#   scripts/as_blink.sh --inspect --app Calculator
#   scripts/as_blink.sh --demo
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$(mktemp -d)"
LABEL="com.blink.control-run.$$"
PLIST="$OUT/$LABEL.plist"
ARGS_XML=""
for a in "$@"; do
  a="${a//&/&amp;}"; a="${a//</&lt;}"; a="${a//>/&gt;}"
  ARGS_XML="$ARGS_XML<string>$a</string>"
done
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array>
    <string>$ROOT/.venv/bin/python</string><string>-u</string><string>-m</string><string>blink.control.mac</string>$ARGS_XML
  </array>
  <key>WorkingDirectory</key><string>$ROOT</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><false/>
  <key>StandardOutPath</key><string>$OUT/out</string>
  <key>StandardErrorPath</key><string>$OUT/err</string>
</dict></plist>
PL
DOMAIN="gui/$(id -u)"
launchctl bootstrap "$DOMAIN" "$PLIST"
cleanup() { launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true; rm -rf "$OUT"; }
trap cleanup EXIT
shown=0
for _ in $(seq 1 720); do                       # up to 6 minutes (jobs may run 4)
  sleep 0.5
  if [ -f "$OUT/out" ]; then
    total=$(wc -l < "$OUT/out"); if [ "$total" -gt "$shown" ]; then tail -n +$((shown + 1)) "$OUT/out" | head -n $((total - shown)); shown=$total; fi
  fi
  if launchctl print "$DOMAIN/$LABEL" 2>/dev/null | grep -q "state = not running"; then break; fi
done
sleep 0.3
[ -f "$OUT/out" ] && tail -n +$((shown + 1)) "$OUT/out"
code=$(launchctl print "$DOMAIN/$LABEL" 2>/dev/null | awk -F'= ' '/last exit code/ {print $2; exit}')
if [ -s "$OUT/err" ]; then echo "--- errors:"; tail -20 "$OUT/err"; fi
exit "${code:-0}"
