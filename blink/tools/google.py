"""
Google Calendar, and Gmail when it's switched on (both free for personal use).

Setup once (see README -> Google Calendar):
  1. Put your OAuth "Desktop app" client file at blink/secrets/credentials.json
  2. Run:  .venv/bin/python -m blink.tools.google --auth    (opens a browser to approve)
     The token is saved to blink/secrets/google_token.json (gitignored, readable only by you).
  3. Check: .venv/bin/python -m blink.tools.google --check   (your calendars and next events)

Calendar: any day or week, work shifts, next event, add an event (`confirm`). No editing or deleting.
Reading goes through blink/calendar_feed.py, which refreshes in the background.
Gmail stays off, and isn't asked for at sign-in, unless GOOGLE_GMAIL=on.
Calendar and email contents are private (never sent to Groq).
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import sys
import threading
from datetime import date, datetime, timedelta
from email.mime.text import MIMEText
from pathlib import Path
from zoneinfo import ZoneInfo

from blink.calendar_feed import (CalendarFeed, CalendarUnavailable, EXPIRED, explain, public, resolve_day,
                                 shift_rule_set)
from blink.config import settings
from blink.tools.registry import tool

log = logging.getLogger("blink.tools.google")

CALENDAR_SCOPES = [
    "https://www.googleapis.com/auth/calendar.calendarlist.readonly",     # which calendars he has
    "https://www.googleapis.com/auth/calendar.events",                    # read events, add events
]
GMAIL_SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",       # read, label, drafts
    "https://www.googleapis.com/auth/gmail.send",
]
HTTP_TIMEOUT = 10

_lock = threading.Lock()          # one token refresh at a time
_granted: tuple = (None, frozenset())


def wanted_scopes() -> list[str]:
    return CALENDAR_SCOPES + (GMAIL_SCOPES if settings.google_gmail else [])


# ============================================================================ auth
def _save_token(path: Path, text: str) -> None:
    """Write the token so only this Mac user can ever read it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(tmp, path)


def _creds():
    """The saved sign-in, renewed if needed. Raises CalendarUnavailable("expired") when he must sign in again."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    with _lock:
        path = settings.google_token_path
        try:
            creds = Credentials.from_authorized_user_info(json.loads(path.read_text()))
        except (OSError, ValueError) as e:
            raise CalendarUnavailable(EXPIRED, "expired") from e
        if not creds.valid:
            if not creds.refresh_token:
                raise CalendarUnavailable(EXPIRED, "expired")
            creds.refresh(Request())
            _save_token(path, creds.to_json())
        return creds


def sign_in() -> None:
    """Open the browser for his approval and save the token."""
    cred_path = settings.google_credentials_path
    if not cred_path.exists():
        raise SystemExit(f"Put your OAuth client file at {cred_path} first (see README).")
    cred_path.chmod(0o600)
    from google_auth_oauthlib.flow import InstalledAppFlow
    os.environ["OAUTHLIB_RELAX_TOKEN_SCOPE"] = "1"      # unticked boxes: explained below, not a traceback
    flow = InstalledAppFlow.from_client_secrets_file(str(cred_path), wanted_scopes())
    creds = flow.run_local_server(port=0, open_browser=True, prompt="consent", timeout_seconds=600,
                                  authorization_prompt_message="Your browser is opening: choose your account and approve.",
                                  success_message="BLINK is connected. You can close this tab.")
    granted = creds.granted_scopes or creds.scopes or []
    granted = set(granted.split() if isinstance(granted, str) else granted)
    if not set(wanted_scopes()) <= granted:
        raise SystemExit("Not every permission was ticked, so nothing was saved. Run this again and tick every box.")
    _save_token(settings.google_token_path, creds.to_json())


def _scopes() -> frozenset:
    """Permissions in the saved token (re-read only when the file changes)."""
    global _granted
    path = settings.google_token_path
    try:
        stamp = (str(path), path.stat().st_mtime_ns)
        if _granted[0] != stamp:
            _granted = (stamp, frozenset(json.loads(path.read_text()).get("scopes") or []))
        return _granted[1]
    except (OSError, ValueError, AttributeError):
        return frozenset()


def calendar_ready() -> bool:
    return set(CALENDAR_SCOPES) <= _scopes()


def gmail_ready() -> bool:
    """Off until GOOGLE_GMAIL=on and he has signed in again with the Gmail permissions."""
    return settings.google_gmail and set(GMAIL_SCOPES) <= _scopes()


def _service(name: str, version: str):
    """A Google client. Built per use: its connection isn't safe to share between threads."""
    import httplib2
    from google_auth_httplib2 import AuthorizedHttp
    from googleapiclient.discovery import build
    return build(name, version, http=AuthorizedHttp(_creds(), http=httplib2.Http(timeout=HTTP_TIMEOUT)),
                 cache_discovery=False)


async def _call(fn):
    """Run a blocking Google API call in a thread."""
    try:
        return await asyncio.to_thread(fn)
    except CalendarUnavailable as e:
        return {"error": str(e)}


# ============================================================================ gmail helpers
def _header(msg: dict, name: str) -> str:
    for h in msg.get("payload", {}).get("headers", []):
        if h["name"].lower() == name.lower():
            return h["value"]
    return ""


def _body_text(payload: dict) -> str:
    """Prefer text/plain; fall back to stripped text/html."""
    def walk(p):
        yield p
        for part in p.get("parts", []) or []:
            yield from walk(part)
    plain, html = "", ""
    for part in walk(payload):
        data = part.get("body", {}).get("data")
        if not data:
            continue
        text = base64.urlsafe_b64decode(data + "==").decode("utf-8", errors="ignore")
        if part.get("mimeType") == "text/plain" and not plain:
            plain = text
        elif part.get("mimeType") == "text/html" and not html:
            html = re.sub(r"(?s)<[^>]+>", " ", text)
    body = plain or html
    body = re.sub(r"(?m)^>.*$", "", body)          # drop quoted replies
    return re.sub(r"\s+", " ", body).strip()[:3000]


def _summary(msg: dict) -> dict:
    return {"id": msg["id"], "thread_id": msg.get("threadId"), "from": _header(msg, "From"),
            "subject": _header(msg, "Subject"), "date": _header(msg, "Date"), "snippet": msg.get("snippet", "")[:200]}


def _list(query: str, max_results: int) -> list[dict]:
    g = _service("gmail", "v1")
    ids = g.users().messages().list(userId="me", q=query, maxResults=max_results).execute().get("messages", [])
    return [_summary(g.users().messages().get(userId="me", id=m["id"], format="metadata",
                                               metadataHeaders=["From", "Subject", "Date"]).execute()) for m in ids]


def list_unread_sync(max_results: int = 10, important_only: bool = False) -> list[dict]:
    q = "is:unread in:inbox" + (" (is:important OR is:starred)" if important_only else " category:primary")
    return _list(q, max_results)


# ============================================================================ gmail tools
@tool("gmail_list_unread", "List unread emails in the inbox (sender, subject, snippet).",
      {"max_results": {"type": "integer"}, "important_only": {"type": "boolean"}},
      category="google", private=True, available=gmail_ready)
async def gmail_list_unread(max_results: int = 8, important_only: bool = False):
    def go():
        msgs = list_unread_sync(max(1, min(25, max_results)), important_only)
        return {"count": len(msgs), "emails": msgs}
    return await _call(go)


@tool("gmail_search", "Search Gmail with Gmail search syntax (e.g. 'from:boss newer_than:7d', 'subject:interview').",
      {"query": {"type": "string"}, "max_results": {"type": "integer"}}, required=["query"],
      category="google", private=True, available=gmail_ready)
async def gmail_search(query: str, max_results: int = 8):
    return await _call(lambda: {"emails": _list(query, max(1, min(25, max_results)))})


@tool("gmail_read_thread", "Read the full text of an email thread (use the thread_id from list/search).",
      {"thread_id": {"type": "string"}}, required=["thread_id"], category="google", private=True,
      available=gmail_ready)
async def gmail_read_thread(thread_id: str):
    def go():
        t = _service("gmail", "v1").users().threads().get(userId="me", id=thread_id, format="full").execute()
        return {"thread_id": thread_id, "messages": [
            {**_summary(m), "body": _body_text(m.get("payload", {}))} for m in t.get("messages", [])[-5:]]}
    return await _call(go)


def _raw_message(to: str, subject: str, body: str, thread_headers: dict | None = None) -> str:
    msg = MIMEText(body)
    msg["to"], msg["subject"] = to, subject
    if thread_headers:
        msg["In-Reply-To"] = thread_headers.get("message_id", "")
        msg["References"] = thread_headers.get("message_id", "")
    return base64.urlsafe_b64encode(msg.as_bytes()).decode()


def _reply_context(thread_id: str) -> dict:
    t = _service("gmail", "v1").users().threads().get(userId="me", id=thread_id, format="metadata",
                                                         metadataHeaders=["From", "Subject", "Message-ID"]).execute()
    last = t["messages"][-1]
    subject = _header(last, "Subject")
    return {"to": _header(last, "From"), "subject": subject if subject.lower().startswith("re:") else f"Re: {subject}",
            "message_id": _header(last, "Message-ID")}


@tool("gmail_draft_reply", "Create a draft reply to an email thread (not sent — Chad can review it in Gmail).",
      {"thread_id": {"type": "string"}, "body": {"type": "string"}}, required=["thread_id", "body"],
      category="google", private=True, available=gmail_ready)
async def gmail_draft_reply(thread_id: str, body: str):
    def go():
        ctx = _reply_context(thread_id)
        draft = _service("gmail", "v1").users().drafts().create(userId="me", body={
            "message": {"raw": _raw_message(ctx["to"], ctx["subject"], body, ctx), "threadId": thread_id}}).execute()
        return {"draft_id": draft["id"], "to": ctx["to"], "spoken": "Draft's saved in Gmail, sir."}
    return await _call(go)


@tool("gmail_send", "Send an email (new, or a reply when thread_id is given).",
      {"to": {"type": "string"}, "subject": {"type": "string"}, "body": {"type": "string"},
       "thread_id": {"type": "string"}}, required=["body"], risk="confirm", category="google",
      available=gmail_ready,
      readback=lambda a: f"Emailing {a.get('to') or 'the thread'}: '{a.get('body', '')[:140]}'. Shall I send it, sir?")
async def gmail_send(body: str, to: str = "", subject: str = "", thread_id: str = ""):
    def go():
        ctx = _reply_context(thread_id) if thread_id else {}
        recipient, subj = to or ctx.get("to", ""), subject or ctx.get("subject", "(no subject)")
        if not recipient:
            return {"error": "no recipient"}
        payload = {"raw": _raw_message(recipient, subj, body, ctx or None)}
        if thread_id:
            payload["threadId"] = thread_id
        _service("gmail", "v1").users().messages().send(userId="me", body=payload).execute()
        return {"sent": True, "to": recipient, "spoken": "Sent, sir."}
    return await _call(go)


# ============================================================================ calendar
feed = CalendarFeed(lambda: _service("calendar", "v3"))

DAY = {"type": "string", "description": "today, tomorrow, a weekday ('saturday'), 'this week', 'next week', "
                                        "'weekend', or a date YYYY-MM-DD"}


def _tz() -> ZoneInfo:
    return ZoneInfo(settings.timezone)


def _failed(e: Exception) -> dict:
    if isinstance(e, ValueError):
        return {"error": str(e)}
    e = explain(e)
    return {"error": f"The calendar could NOT be read: {e}. Tell him that; don't say his day is clear or that he's off.",
            "spoken": e.spoken}


def _with_day(e: dict) -> dict:
    out = {"day": e["_start"].strftime("%A %B %-d"), **public(e)}
    for k in ("id", "start_iso", "end_iso"):
        out.pop(k, None)
    return out


def _listing(events: list[dict], **more) -> dict:
    out = {**more, "count": len(events), "events": [_with_day(e) for e in events[:30]]}
    if len(events) > 30:
        out["note"] = f"only the first 30 of {len(events)} are listed"
    if feed.warning():
        out["warning"] = f"{feed.warning()}. Mention this; the list may be missing something."
    return out


@tool("calendar_events", "Chad's calendar (all his calendars, work shifts included) for a day or a week. Use it for "
      "anything about his schedule or whether he's free.", {"day": DAY}, category="core", private=True,
      available=calendar_ready)
async def calendar_events(day: str = "today"):
    try:
        await feed.ensure_fresh()
        first, after, label = resolve_day(day, feed.now())
        return _listing(feed.days(first, after), showing=label)
    except Exception as e:
        return _failed(e)


@tool("calendar_work_shifts", "Chad's work shifts: the next ones ('when do I work next'), or on a given day or week "
      "('do I work Saturday').", {"day": {**DAY, "description": "leave out for the next shifts; or " + DAY["description"]}},
      category="google", private=True, available=calendar_ready)
async def calendar_work_shifts(day: str = ""):
    if not shift_rule_set():
        return {"error": "BLINK hasn't been told which calendar events are his work shifts "
                         "(BLINK_WORK_CALENDARS / BLINK_WORK_TITLES in .env). Say so; don't guess."}
    try:
        await feed.ensure_fresh()
        if day:
            first, after, label = resolve_day(day, feed.now())
            shifts = [e for e in feed.days(first, after) if public(e)["work_shift"]]
            if not shifts and feed.warning():
                raise CalendarUnavailable(feed.warning())
            return _listing(shifts, showing=label, works=bool(shifts))
        shifts = feed.shifts()
        if not shifts and feed.warning():
            raise CalendarUnavailable(feed.warning())
        now = feed.now()
        begun = feed.maybe_at_work()
        at_work = any(e["_start"] <= now and e not in begun for e in shifts)
        if begun and not at_work:
            at_work = f"unknown: a shift started at {begun[-1]['start']} and its end time isn't listed"
        return _listing([e for e in shifts if e["_start"] > now][:5], showing="next shifts", at_work_now=at_work)
    except Exception as e:
        return _failed(e)


@tool("calendar_next_event", "The next timed event on Chad's calendar, whatever it is.", category="google", private=True,
      available=calendar_ready)
async def calendar_next_event():
    try:
        await feed.ensure_fresh()
        now = feed.now()
        events = feed.days(now.date(), now.date() + timedelta(days=30))
        return _listing([e for e in events if not e["all_day"] and e["_start"] > now][:1], showing="next event")
    except Exception as e:
        return _failed(e)


def _event_times(start: str, end: str = "") -> tuple[date | datetime, date | datetime]:
    """'2026-12-29' = all day; '2026-12-29T15:00' = timed (an hour long unless `end` says otherwise)."""
    def parse(text: str) -> date | datetime:
        if len(text.strip()) == 10:
            return date.fromisoformat(text.strip())
        d = datetime.fromisoformat(text.strip())
        return d.replace(tzinfo=_tz()) if d.tzinfo is None else d
    s = parse(start)
    timed = isinstance(s, datetime)
    e = parse(end) if end else s + (timedelta(hours=1) if timed else timedelta(days=1))
    if isinstance(e, datetime) != timed or e < s or (timed and e == s):
        raise ValueError("the end has to come after the start")
    if not timed and end:
        e += timedelta(days=1)                 # Google's last day is exclusive; his isn't
    return s, e


def _spoken_when(start: str, end: str = "") -> str:
    try:
        s, e = _event_times(start, end)
    except ValueError:
        return start
    if not isinstance(s, datetime):
        last = e - timedelta(days=1)
        return s.strftime("%A, %B %-d") + (f" to {last.strftime('%A, %B %-d')}" if last > s else ", all day")
    text = s.strftime("%A, %B %-d at %-I:%M %p").replace(":00 ", " ")
    if end:
        text += " until " + e.strftime("%-I:%M %p" if e.date() == s.date() else "%A at %-I:%M %p").replace(":00 ", " ")
    return text


def _readback(a: dict) -> str:
    where = f" at {a['location']}" if a.get("location") else ""
    return f"Adding '{a['summary']}'{where} to your calendar on {_spoken_when(a['start'], a.get('end') or '')}. Shall I, sir?"


@tool("calendar_create_event", "Add an event to Chad's main calendar. Local time. BLINK reads it back and waits for his "
      "yes by itself, so call this straight away when he gives a title and a day.",
      {"summary": {"type": "string"},
       "start": {"type": "string", "description": "2026-12-29T15:00, or just 2026-12-29 for an all-day event"},
       "end": {"type": "string", "description": "optional, same format; default one hour after start"},
       "location": {"type": "string"}}, required=["summary", "start"], risk="confirm", category="google", private=True,
      available=calendar_ready, readback=_readback,
      log_args=lambda a: {"start": a.get("start"), "summary_len": len(str(a.get("summary", "")))})
async def calendar_create_event(summary: str, start: str, end: str = "", location: str = ""):
    try:
        s, e = _event_times(start, end or "")
    except ValueError as err:
        return {"error": f"I couldn't make sense of that time ({err})"}

    def stamp(d) -> dict:
        return ({"dateTime": d.isoformat(), "timeZone": settings.timezone} if isinstance(d, datetime)
                else {"date": d.isoformat()})
    body = {"summary": summary, "location": location, "start": stamp(s), "end": stamp(e)}
    try:
        made = await asyncio.to_thread(
            lambda: _service("calendar", "v3").events().insert(calendarId="primary", body=body).execute())
    except Exception as err:
        why = explain(err)
        spoken = {"expired": "Your Google sign-in has expired, sir, so it wasn't added. The sign-in command needs running again.",
                  "offline": "I lost Google before it confirmed, sir, so it may not have been added. Check your calendar "
                             "before asking again."}.get(why.kind, f"It wasn't added, sir: {why}.")
        return {"error": str(why), "spoken": spoken}
    feed.add(made)
    return {"created": True, "spoken": "It's on the calendar, sir."}


# ============================================================================ command line
async def _check() -> int:
    """--check: the calendars BLINK reads and his next three events."""
    if not calendar_ready():
        print("Not signed in to Google Calendar yet: run with --auth.")
        return 1
    await feed.refresh()
    if feed.problem:
        print(f"Couldn't read the calendar: {feed.problem}")
        return 1
    r = feed.reading
    print("Calendars switched on:")
    for i, (cid, name) in enumerate(r.names.items()):
        state = "COULD NOT BE READ" if cid in r.failed else f"{len(r.events[cid])} events"
        print(f"  {name}{' (main)' if i == 0 else ''}: {state}")
    now = feed.now()
    print("Next 3 events:")
    for e in [e for e in feed.between(now, now + timedelta(days=60)) if e["_start"] > now and not e["all_day"]][:3]:
        print(f"  {e['_start'].strftime('%A %B %-d')}, {feed.line(e)}   [{e['calendar']}]")
    return 0


if __name__ == "__main__":
    if "--auth" in sys.argv:
        sign_in()
        print("Google Calendar connected. The sign-in is saved.")
    if "--check" in sys.argv:
        raise SystemExit(asyncio.run(_check()))
