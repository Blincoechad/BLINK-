"""
Calls and texts through Chad's iPhone (Continuity: iPhone Cellular Calls + Text Message Forwarding).

  lookup_contact(name)          Contacts app via AppleScript -> phone numbers (asks which if several)
  send_text(to, message)        Messages via AppleScript (iMessage, falling back to SMS)   [confirm]
  place_call(to, facetime)      `open tel://NUMBER` (routes through the iPhone)            [confirm]
  read_recent_texts(contact)    ~/Library/Messages/chat.db (needs Full Disk Access; degrades gracefully)

Contacts and messages are private: their results never go to Groq.
"""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from blink.tools.macos import osascript, permission_hint, q, run
from blink.tools.registry import tool

CHAT_DB = Path.home() / "Library" / "Messages" / "chat.db"
APPLE_EPOCH = datetime(2001, 1, 1)


def looks_like_number(s: str) -> bool:
    digits = re.sub(r"\D", "", s or "")
    return 7 <= len(digits) <= 15 and not re.search(r"[a-zA-Z]", s)


def normalize_number(s: str) -> str:
    """'(863) 555-0100' -> '+18635550100' (assumes US for 10-digit numbers)."""
    digits = re.sub(r"\D", "", s)
    if len(digits) == 10:
        return "+1" + digits
    if len(digits) == 11 and digits.startswith("1"):
        return "+" + digits
    return ("+" + digits) if s.strip().startswith("+") else digits


# ============================================================================ contacts
async def find_contacts(name: str) -> list[dict]:
    script = f'''
set needle to {q(name)}
set out to ""
tell application "Contacts"
    set found to (every person whose name contains needle or nickname contains needle or first name is needle)
    repeat with p in found
        set pname to name of p
        repeat with ph in phones of p
            set out to out & pname & "|" & (label of ph as text) & "|" & (value of ph) & linefeed
        end repeat
    end repeat
end tell
return out'''
    r = await osascript(script, timeout=20)
    if not r.ok:
        raise PermissionError(permission_hint(r.err) or r.err or "Contacts lookup failed")
    results = []
    for line in r.out.splitlines():
        parts = line.split("|")
        if len(parts) == 3:
            label = re.sub(r"[_$!<>]", "", parts[1]).strip().lower() or "phone"
            results.append({"name": parts[0].strip(), "label": label, "number": parts[2].strip()})
    return results


@tool("lookup_contact", "Find a contact's phone numbers in the Contacts app by name or nickname (e.g. 'Mom').",
      {"name": {"type": "string"}}, required=["name"], category="phone", private=True)
async def lookup_contact(name: str):
    try:
        matches = await find_contacts(name)
    except PermissionError as e:
        return {"error": str(e)}
    if not matches:
        return {"error": f"no contact matching {name}"}
    if len({m["number"] for m in matches}) > 1:
        return {"matches": matches, "note": "Several numbers — ask Chad which one before texting or calling."}
    return {"match": matches[0]}


async def resolve_recipient(to: str) -> tuple[str | None, str, list[dict]]:
    """Returns (number, display_name, ambiguous_matches)."""
    if looks_like_number(to):
        return normalize_number(to), to, []
    matches = await find_contacts(to)
    if not matches:
        return None, to, []
    mobiles = [m for m in matches if "mobile" in m["label"] or "iphone" in m["label"]]
    pool = mobiles or matches
    if len({m["number"] for m in pool}) > 1:
        return None, to, pool
    return normalize_number(pool[0]["number"]), pool[0]["name"], []


# ============================================================================ texts
def _send_readback(a: dict) -> str:
    msg = str(a.get("message", "")).strip()
    end = "" if msg[-1:] in ".!?" else "."
    return f"Texting {a.get('to')}: '{msg}'{end} Shall I send it, sir?"


@tool("send_text", "Send a text message (iMessage, or SMS through the iPhone) to a contact name or phone number.",
      {"to": {"type": "string", "description": "contact name (e.g. 'Mom') or phone number"},
       "message": {"type": "string", "description": "the exact message text"}},
      required=["to", "message"], risk="confirm", category="phone", readback=_send_readback)
async def send_text(to: str, message: str):
    try:
        number, display, ambiguous = await resolve_recipient(to)
    except PermissionError as e:
        return {"error": str(e)}
    if ambiguous:
        return {"error": "several numbers match", "matches": ambiguous,
                "spoken": f"{to} has more than one number, sir. Which one — " +
                          " or ".join(m["label"] for m in ambiguous[:3]) + "?"}
    if not number:
        return {"error": f"no number for {to}", "spoken": f"I can't find a number for {to}, sir."}
    for service in ("iMessage", "SMS"):
        script = f'''
tell application "Messages"
    set svc to 1st account whose service type = {service}
    set buddy to participant {q(number)} of svc
    send {q(message)} to buddy
end tell'''
        r = await osascript(script, timeout=20)
        if r.ok:
            return {"sent": True, "to": display, "number": number, "service": service,
                    "spoken": f"Sent to {display}, sir."}
    return {"error": f"Messages couldn't send it: {permission_hint(r.err) or r.err[:200]}"}


# ============================================================================ calls
def _call_readback(a: dict) -> str:
    how = "FaceTime audio call to" if a.get("facetime") else "Calling"
    return f"{how} {a.get('to')}. Shall I place the call, sir?"


@tool("place_call", "Place a phone call through the iPhone (Continuity), or a FaceTime audio call.",
      {"to": {"type": "string", "description": "contact name or phone number"},
       "facetime": {"type": "boolean", "description": "use FaceTime audio instead of a cellular call"}},
      required=["to"], risk="confirm", category="phone", readback=_call_readback)
async def place_call(to: str, facetime: bool = False):
    try:
        number, display, ambiguous = await resolve_recipient(to)
    except PermissionError as e:
        return {"error": str(e)}
    if ambiguous:
        return {"error": "several numbers match", "matches": ambiguous,
                "spoken": f"{to} has more than one number, sir. Which one?"}
    if not number:
        return {"error": f"no number for {to}", "spoken": f"I can't find a number for {to}, sir."}
    url = f"facetime-audio://{number}" if facetime else f"tel://{number}"
    r = await run(["open", url])
    if not r.ok:
        return {"error": r.err}
    return {"calling": display, "number": number,
            "spoken": f"Calling {display}. You may need to click Call on the Mac's prompt."}


# ============================================================================ read texts
def decode_attributed_body(blob: bytes | None) -> str:
    """Newer macOS stores message text in an NSAttributedString blob instead of `text`."""
    if not blob:
        return ""
    try:
        body = blob.split(b"NSString", 1)[1][5:]
        length = body[0]
        start = 1
        if length == 0x81:          # 2-byte length
            length = int.from_bytes(body[1:3], "little")
            start = 3
        return body[start:start + length].decode("utf-8", errors="ignore")
    except (IndexError, ValueError):
        return ""


def read_messages_db(identifier_like: str, limit: int = 10, db_path: Path = CHAT_DB) -> list[dict]:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            """SELECT m.date, m.is_from_me, m.text, m.attributedBody, h.id
               FROM message m JOIN handle h ON m.handle_id = h.ROWID
               WHERE h.id LIKE ? ORDER BY m.date DESC LIMIT ?""",
            (identifier_like, limit),
        ).fetchall()
    finally:
        conn.close()
    out = []
    for date, from_me, text, attributed, handle in rows:
        secs = date / 1e9 if date and date > 1e12 else (date or 0)
        when = APPLE_EPOCH + timedelta(seconds=secs)
        out.append({"when": when.strftime("%b %-d %-I:%M %p"), "from": "Chad" if from_me else handle,
                    "text": text or decode_attributed_body(attributed)})
    return list(reversed(out))


@tool("read_recent_texts", "Read the most recent text messages with a contact (needs Full Disk Access).",
      {"contact": {"type": "string"}, "count": {"type": "integer"}}, required=["contact"], category="phone",
      private=True)
async def read_recent_texts(contact: str, count: int = 8):
    if not CHAT_DB.exists():
        return {"error": "Messages database not found"}
    try:
        if looks_like_number(contact):
            like = "%" + re.sub(r"\D", "", contact)[-10:]
        else:
            number, _, ambiguous = await resolve_recipient(contact)
            if ambiguous:
                number = normalize_number(ambiguous[0]["number"])
            if not number:
                return {"error": f"no number for {contact}"}
            like = "%" + re.sub(r"\D", "", number)[-10:]
        msgs = read_messages_db(like, max(1, min(25, count)))
    except sqlite3.OperationalError:
        return {"error": "I can't read Messages without Full Disk Access (System Settings → Privacy & Security → "
                         "Full Disk Access → add the app running BLINK).",
                "spoken": "I'd need Full Disk Access to read your texts, sir. It's in the permissions guide."}
    except PermissionError as e:
        return {"error": str(e)}
    return {"contact": contact, "messages": msgs}
