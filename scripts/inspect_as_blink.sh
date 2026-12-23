#!/bin/bash
# Print an app's window elements as BLINK sees them (checks Python.app's permissions).
#   scripts/inspect_as_blink.sh                 # front window, after 5 s to switch apps
#   scripts/inspect_as_blink.sh Calculator      # Calculator's window (must be open)
DIR="$(cd "$(dirname "$0")" && pwd)"
if [ $# -ge 1 ]; then exec "$DIR/as_blink.sh" --inspect --app "$1"; fi
echo "Switch to the app you want to inspect: reading it in 5 s..."
exec "$DIR/as_blink.sh" --inspect --delay 5
