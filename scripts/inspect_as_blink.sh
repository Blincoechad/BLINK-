#!/bin/bash
# Run `python -m blink.control.mac --inspect` the way BLINK's LaunchAgent runs Python, so macOS
# checks Python.app's permissions (not your terminal's). Prints the result here.
#
#   scripts/inspect_as_blink.sh                 # front window, after 5 s to switch apps
#   scripts/inspect_as_blink.sh Calculator      # Calculator's window (must be open)
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$(mktemp -d)"
LABEL="com.blink.inspect.$$"
if [ $# -ge 1 ]; then ARGS="--inspect --app '$1'"; else ARGS="--inspect --delay 5"; fi
launchctl submit -l "$LABEL" -o "$OUT/out" -e "$OUT/err" -- /bin/bash -c "cd '$ROOT' && exec .venv/bin/python -m blink.control.mac $ARGS"
[ $# -ge 1 ] || echo "Switch to the app you want to inspect: reading it in 5 s..."
for _ in $(seq 1 30); do
  sleep 1
  if [ -s "$OUT/out" ] && grep -q "elements in\|isn't running\|Accessibility is off" "$OUT/out"; then break; fi
done
sleep 1
launchctl remove "$LABEL" 2>/dev/null || true
cat "$OUT/out" 2>/dev/null
if [ -s "$OUT/err" ]; then echo "--- errors:"; tail -20 "$OUT/err"; fi
rm -rf "$OUT"
