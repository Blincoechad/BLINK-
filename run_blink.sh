#!/bin/bash
# Start BLINK: the Python backend (voice, brain, tools, alerts) + the Electron orb/HUD.
#
#   ./run_blink.sh            everything (wake word + push-to-talk)
#   ./run_blink.sh --ptt      push-to-talk only (no always-on wake word)
#   ./run_blink.sh --server   no microphone: type in the HUD, BLINK still talks
#   ./run_blink.sh --hud      also open the HUD window at start
#   ./run_blink.sh --no-ui    backend only (voice in the terminal)
set -uo pipefail
cd "$(dirname "$0")"
ROOT="$(pwd)"

PY="$ROOT/.venv/bin/python"
if [ ! -x "$PY" ]; then
  echo "No virtualenv found. Set it up first:"
  echo "  /usr/local/opt/python@3.12/bin/python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt"
  exit 1
fi
[ -f .env ] || { cp .env.example .env; echo "Created .env from .env.example (edit it to add keys)."; }

BACKEND_ARGS=(); UI=1; ELECTRON_ARGS=()
for a in "$@"; do
  case "$a" in
    --ptt|--server|--no-scheduler|--silent|-v|--verbose) BACKEND_ARGS+=("$a") ;;
    --hud) ELECTRON_ARGS+=("--hud") ;;
    --no-ui) UI=0 ;;
    *) echo "Unknown option: $a"; exit 1 ;;
  esac
done

PORT=$(grep -E '^BLINK_WS_PORT=' .env 2>/dev/null | cut -d= -f2 | cut -d' ' -f1)
PORT=${PORT:-47823}

if [ "$UI" = "0" ]; then
  exec "$PY" -m blink.main --voice "${BACKEND_ARGS[@]+"${BACKEND_ARGS[@]}"}"
fi

if [ ! -d ui/electron/node_modules/electron ]; then
  echo "Installing the Electron UI (first run only)…"
  (cd ui/electron && npm install --silent) || { echo "npm install failed"; exit 1; }
fi

echo "Starting BLINK backend…"
"$PY" -m blink.main "${BACKEND_ARGS[@]+"${BACKEND_ARGS[@]}"}" &
BACKEND=$!

cleanup() {
  kill "$BACKEND" 2>/dev/null
  [ -n "${UI_PID:-}" ] && kill "$UI_PID" 2>/dev/null
  wait 2>/dev/null
}
trap cleanup EXIT INT TERM

# Wait (up to ~40 s) for the WebSocket server; the orb also reconnects by itself.
for _ in $(seq 1 80); do
  nc -z 127.0.0.1 "$PORT" 2>/dev/null && break
  kill -0 "$BACKEND" 2>/dev/null || { echo "Backend exited — see blink/logs/blink.log"; exit 1; }
  sleep 0.5
done

echo "Starting the orb… (right-click it for the menu, ⌥ Space to talk)"
(cd ui/electron && exec ./node_modules/.bin/electron . "${ELECTRON_ARGS[@]+"${ELECTRON_ARGS[@]}"}") &
UI_PID=$!

# Exit when either side stops (e.g. "Quit BLINK" from the orb menu).
while kill -0 "$BACKEND" 2>/dev/null && kill -0 "$UI_PID" 2>/dev/null; do sleep 1; done
