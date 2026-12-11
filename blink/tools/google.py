"""
Gmail + Google Calendar (free for personal use).

Setup once (see README → Google):
  1. Put your OAuth "Desktop app" client file at blink/secrets/credentials.json
  2. Run:  .venv/bin/python -m blink.tools.google --auth   (opens a browser to approve)
     The token is saved to blink/secrets/google_token.json (gitignored).

Gmail: list unread, search, read a thread, draft a reply (safe — drafts aren't sent),
send (`confirm`). Calendar: today/tomorrow/any day, next event, create event (`confirm`).
Email contents are private (never sent to Groq).
"""
from __future__ import annotations

import asyncio
import base64
import logging
import re
import sys
from datetime import datetime, timedelta
from email.mime.text import MIMEText
from zoneinfo import ZoneInfo

from blink.config import settings
from blink.tools.registry import tool

log = logging.getLogger("blink.tools.google")

SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",       # read, label, drafts
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/calendar.events",
]

_services: dict = {}


# ============================================================================ auth
def _creds(interactive: bool = False):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    token_path, cred_path = settings.google_token_path, settings.google_credentials_path
    creds = None
    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            token_path.write_text(creds.to_json())
        except Exception as e:
            log.warning("Google token refresh failed: %s", e)
            creds = None
    if (not creds or not creds.valid) and interactive:
        if not cred_path.exists():
            raise FileNotFoundError(f"Put your OAuth client file at {cred_path} first (see README).")
        from google_auth_oauthlib.flow import InstalledAppFlow
        flow = InstalledAppFlow.from_client_secrets_file(str(cred_path), SCOPES)
        creds = flow.run_local_server(port=0, open_browser=True)
        token_path.parent.mkdir(parents=True, exist_ok=True)
        token_path.write_text(creds.to_json())
        token_path.chmod(0o600)
    if not creds or not creds.valid:
        raise PermissionError("Google isn't authorised yet — run: .venv/bin/python -m blink.tools.google --auth")
    return creds


def google_ready() -> bool:
    return settings.google_token_path.exists()


def _service(name: str, version: str):
    if name not in _services:
        from googleapiclient.discovery import build
        _services[name] = build(name, version, credentials=_creds(), cache_discovery=False)
    return _services[name]


async def _call(fn):
    """Run a blocking Google API call in a thread."""
    try:
        return await asyncio.to_thread(fn)
    except PermissionError as e:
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
      category="google", private=True, available=google_ready)
async def gmail_list_unread(max_results: int = 8, important_only: bool = False):
    def go():
        msgs = list_unread_sync(max(1, min(25, max_results)), important_only)
        return {"count": len(msgs), "emails": msgs}
    return await _call(go)


@tool("gmail_search", "Search Gmail with Gmail search syntax (e.g. 'from:boss newer_than:7d', 'subject:interview').",
      {"query": {"type": "string"}, "max_results": {"type": "integer"}}, required=["query"],
      category="google", private=True, available=google_ready)
async def gmail_search(query: str, max_results: int = 8):
    return await _call(lambda: {"emails": _list(query, max(1, min(25, max_results)))})


@tool("gmail_read_thread", "Read the full text of an email thread (use the thread_id from list/search).",
      {"thread_id": {"type": "string"}}, required=["thread_id"], category="google", private=True,
      available=google_ready)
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
      category="google", private=True, available=google_ready)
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
      available=google_ready,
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
def _tz() -> ZoneInfo:
    return ZoneInfo(settings.timezone)


def _fmt_event(e: dict) -> dict:
    start = e.get("start", {})
    if "dateTime" in start:
        dt = datetime.fromisoformat(start["dateTime"].replace("Z", "+00:00")).astimezone(_tz())
        when, all_day = dt.strftime("%-I:%M %p"), False
    else:
        dt, when, all_day = None, "all day", True
    return {"summary": e.get("summary", "(no title)"), "start": when, "start_iso": dt.isoformat() if dt else start.get("date"),
            "location": e.get("location", ""), "all_day": all_day, "id": e.get("id")}


def events_between(start: datetime, end: datetime, max_results: int = 25) -> list[dict]:
    items = _service("calendar", "v3").events().list(
        calendarId="primary", timeMin=start.isoformat(), timeMax=end.isoformat(), singleEvents=True,
        orderBy="startTime", maxResults=max_results).execute().get("items", [])
    return [_fmt_event(e) for e in items]


def _day_bounds(day: str) -> tuple[datetime, datetime]:
    today = datetime.now(_tz()).replace(hour=0, minute=0, second=0, microsecond=0)
    d = day.lower().strip()
    if d in ("today", ""):
        start = today
    elif d == "tomorrow":
        start = today + timedelta(days=1)
    else:
        start = datetime.fromisoformat(d).replace(tzinfo=_tz())
    return start, start + timedelta(days=1)


async def calendar_today_for_context() -> list[dict]:
    """Used by situational context (cached 10 min there)."""
    start, end = _day_bounds("today")
    result = await asyncio.to_thread(events_between, start, end)
    return result


@tool("calendar_events", "List calendar events for a day: 'today', 'tomorrow', or a date YYYY-MM-DD.",
      {"day": {"type": "string"}}, category="google", available=google_ready)
async def calendar_events(day: str = "today"):
    def go():
        start, end = _day_bounds(day)
        return {"day": start.strftime("%A %B %-d"), "events": events_between(start, end)}
    return await _call(go)


@tool("calendar_next_event", "The next upcoming calendar event.", category="google", available=google_ready)
async def calendar_next_event():
    def go():
        now = datetime.now(_tz())
        events = [e for e in events_between(now, now + timedelta(days=14), 5) if not e["all_day"]]
        return {"next": events[0] if events else None}
    return await _call(go)


@tool("calendar_create_event", "Create a calendar event. Times are local, ISO format like 2026-12-12T15:00.",
      {"summary": {"type": "string"}, "start": {"type": "string"},
       "end": {"type": "string", "description": "optional; default 1 hour after start"},
       "location": {"type": "string"}}, required=["summary", "start"], risk="confirm", category="google",
      available=google_ready,
      readback=lambda a: f"Adding '{a['summary']}' to your calendar on {_spoken_time(a['start'])}. Shall I, sir?")
async def calendar_create_event(summary: str, start: str, end: str = "", location: str = ""):
    def go():
        s = datetime.fromisoformat(start)
        s = s.replace(tzinfo=_tz()) if s.tzinfo is None else s
        e = datetime.fromisoformat(end) if end else s + timedelta(hours=1)
        e = e.replace(tzinfo=_tz()) if e.tzinfo is None else e
        body = {"summary": summary, "location": location,
                "start": {"dateTime": s.isoformat(), "timeZone": settings.timezone},
                "end": {"dateTime": e.isoformat(), "timeZone": settings.timezone}}
        ev = _service("calendar", "v3").events().insert(calendarId="primary", body=body).execute()
        return {"created": ev.get("id"), "spoken": "It's on the calendar, sir."}
    return await _call(go)


def _spoken_time(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso).strftime("%A at %-I:%M %p")
    except ValueError:
        return iso


if __name__ == "__main__":
    if "--auth" in sys.argv:
        _creds(interactive=True)
        print(f"Google authorised. Token saved to {settings.google_token_path}")
