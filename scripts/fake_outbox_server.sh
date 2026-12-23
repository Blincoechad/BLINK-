#!/bin/bash
# Serve scripts/fake_outbox.html on this Mac only (127.0.0.1), for testing BLINK's "yes before Send".
# The page sends nothing. Stop with Ctrl+C.
#   scripts/fake_outbox_server.sh   then open http://127.0.0.1:8765/fake_outbox.html
cd "$(dirname "$0")" && exec python3 -m http.server 8765 --bind 127.0.0.1
