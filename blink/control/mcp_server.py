"""
Screen control: the MCP server a job's `claude -p` process talks to (stdio, JSON-RPC 2.0).

It is only a relay. It lists the tools, and forwards every call over a Unix socket to BLINK's own
process (blink/control/session.py), which owns the permissions and makes every decision: app list,
blocked apps, password fields, spoken yes, limits, stopping. Nothing here can act on the Mac.

Environment (set by the session runner in the MCP config):
    BLINK_CONTROL_SOCKET   path of the job's socket (owner-only)
    BLINK_CONTROL_TOKEN    the job's secret; every request carries it

No third-party MCP package: the protocol subset Claude Code uses (initialize, tools/list,
tools/call, ping, notifications) is small, and this keeps the Intel-Mac install simple.
"""
from __future__ import annotations

import json
import os
import socket
import sys

PROTOCOL_VERSION = "2025-06-18"
SERVER_NAME = "blink"

_ELEMENT = {"type": "integer", "description": "Element number from the latest window listing, e.g. 12 for [12]"}
_X = {"type": "number", "description": "Pixel x in the latest screenshot of `display` (only if no element fits)"}
_Y = {"type": "number", "description": "Pixel y in the latest screenshot of `display`"}
_DISPLAY = {"type": "integer", "description": "Display number of that screenshot"}
_LABEL = {"type": "string", "description": "The element's label exactly as listed. BLINK refuses if that number "
          "now points at something else, so always pass it."}

TOOLS = [
    {"name": "read_window", "description": "List the front window's controls as numbered elements. Start here.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "click", "description": "Press a control by element number (preferred), with its label. x/y from a "
     "screenshot only when the listing has no usable element. One step at a time: check each result.",
     "inputSchema": {"type": "object", "properties": {"element": _ELEMENT, "label": _LABEL, "x": _X, "y": _Y,
                                                      "display": _DISPLAY}}},
    {"name": "double_click", "description": "Double-click an element (or screenshot x/y).",
     "inputSchema": {"type": "object", "properties": {"element": _ELEMENT, "label": _LABEL, "x": _X, "y": _Y,
                                                      "display": _DISPLAY}}},
    {"name": "type_text", "description": "Type text into a field: give its element number, or omit to type "
     "into the field that already has focus. Never used for passwords.",
     "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}, "element": _ELEMENT,
                                                      "label": _LABEL}, "required": ["text"]}},
    {"name": "press_keys", "description": "Press keys or shortcuts in order, e.g. 'cmd+n', 'down down return', "
     "'cmd+a, delete'.",
     "inputSchema": {"type": "object", "properties": {"keys": {"type": "string"}}, "required": ["keys"]}},
    {"name": "scroll", "description": "Scroll up/down/left/right over an element (or the front window).",
     "inputSchema": {"type": "object", "properties": {
         "direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
         "amount": {"type": "integer", "description": "1-15 lines, default 3"},
         "element": _ELEMENT, "x": _X, "y": _Y, "display": _DISPLAY}, "required": ["direction"]}},
    {"name": "wait", "description": "Wait up to 5 seconds for something to load, then list the window again.",
     "inputSchema": {"type": "object", "properties": {"seconds": {"type": "number"}}, "required": ["seconds"]}},
    {"name": "open_app", "description": "Open an app by name and bring it to the front.",
     "inputSchema": {"type": "object", "properties": {"app": {"type": "string"}}, "required": ["app"]}},
    {"name": "open_url", "description": "Open a web address in a NEW tab of the browser in front (or the one named: "
     "Safari, Google Chrome). Fastest way to reach a site or a search: e.g. "
     "https://en.wikipedia.org/w/index.php?search=Lakeland%2C+Florida. Banking, payment and password sites are refused.",
     "inputSchema": {"type": "object", "properties": {"url": {"type": "string"}, "browser": {"type": "string"}},
                     "required": ["url"]}},
    {"name": "read_text", "description": "Read the words visible in the front window (the web page, in a browser), "
     "in reading order. Use it to read back what a page says; scroll and call again for more.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "screenshot", "description": "Screenshot one display (default: the one with the front window). Use "
     "when the element listing is thin or unclear.",
     "inputSchema": {"type": "object", "properties": {"display": _DISPLAY}}},
]
TOOL_NAMES = [t["name"] for t in TOOLS]


def call_bridge(sock_path: str, token: str, action: str, args: dict, timeout: float = 60.0) -> dict:
    """One request/response over the job's Unix socket (newline-delimited JSON)."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(sock_path)
        s.sendall((json.dumps({"token": token, "action": action, "args": args}) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(1 << 20)
            if not chunk:
                break
            buf += chunk
    return json.loads(buf.decode() or "{}")


def handle(msg: dict, sock_path: str, token: str) -> dict | None:
    """Answer one JSON-RPC message. Notifications (no id) get no answer."""
    method, mid = msg.get("method"), msg.get("id")
    if mid is None:
        return None
    if method == "initialize":
        version = (msg.get("params") or {}).get("protocolVersion") or PROTOCOL_VERSION
        return _ok(mid, {"protocolVersion": version, "capabilities": {"tools": {"listChanged": False}},
                         "serverInfo": {"name": SERVER_NAME, "version": "1.0"}})
    if method == "ping":
        return _ok(mid, {})
    if method == "tools/list":
        return _ok(mid, {"tools": TOOLS})
    if method == "tools/call":
        params = msg.get("params") or {}
        name, args = params.get("name"), params.get("arguments") or {}
        if name not in TOOL_NAMES:
            return _ok(mid, {"content": [{"type": "text", "text": f"Unknown tool {name}."}], "isError": True})
        try:
            reply = call_bridge(sock_path, token, name, args)
        except (OSError, ValueError) as e:
            reply = {"ok": False, "text": f"BLINK isn't answering ({e}). The job has probably ended: stop."}
        content = [{"type": "text", "text": reply.get("text") or ""}]
        if reply.get("image"):
            content.append({"type": "image", "data": reply["image"], "mimeType": reply.get("mime", "image/jpeg")})
        return _ok(mid, {"content": content, "isError": not reply.get("ok", False)})
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Method not found: {method}"}}


def _ok(mid, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def main() -> int:
    sock_path = os.environ.get("BLINK_CONTROL_SOCKET", "")
    token = os.environ.get("BLINK_CONTROL_TOKEN", "")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        reply = handle(msg, sock_path, token)
        if reply is not None:
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
