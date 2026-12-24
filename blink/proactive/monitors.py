"""
Background monitors. Each returns *candidate* alerts; the scheduler then runs every
candidate through the importance filter, quiet hours and hold mode before speaking.

  CalendarMonitor   events starting in ~30 and ~10 minutes (classes, work shifts, ...)
  EmailMonitor      new unread important / primary emails
  JobMonitor        job-application status changes from JobFisher
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from blink.config import settings

log = logging.getLogger("blink.proactive")


@dataclass
class Candidate:
    kind: str                 # calendar | email | job
    key: str                  # de-duplication key
    speech: str               # what BLINK would say
    detail: str               # what the importance filter sees
    private: bool = False
    default_important: bool = True   # used if the LLM check is unavailable
    always: bool = False             # skip the LLM check (e.g. 10-minute warnings)
    data: dict = field(default_factory=dict)


class SeenStore:
    """Remembers which alerts were already raised (survives restarts)."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or settings.data_dir / "alerts_seen.json"
        try:
            self.data: dict[str, float] = json.loads(self.path.read_text())
        except (OSError, json.JSONDecodeError):
            self.data = {}

    def seen(self, key: str) -> bool:
        return key in self.data

    def mark(self, key: str) -> None:
        self.data[key] = datetime.now().timestamp()
        cutoff = datetime.now().timestamp() - 14 * 86400
        self.data = {k: v for k, v in self.data.items() if v > cutoff}
        try:
            self.path.write_text(json.dumps(self.data))
        except OSError:
            pass


def _short_sender(sender: str) -> str:
    m = re.match(r'\s*"?([^"<]+?)"?\s*<', sender or "")
    return (m.group(1) if m else (sender or "someone").split("@")[0]).strip()


class CalendarMonitor:
    WINDOWS = ((30, 3), (10, 2))          # (minutes before, tolerance)

    def __init__(self, fetch_events=None, tz: str | None = None) -> None:
        self.fetch_events = fetch_events  # async (start, end) -> [event dicts with start_iso]
        self.tz = ZoneInfo(tz or settings.timezone)

    async def check(self, now: datetime | None = None) -> list[Candidate]:
        if self.fetch_events is None:
            return []
        now = now or datetime.now(self.tz)
        events = await self.fetch_events(now, now + timedelta(minutes=40))
        out = []
        for e in events:
            if e.get("all_day") or not e.get("start_iso"):
                continue
            start = datetime.fromisoformat(e["start_iso"])
            mins = (start - now).total_seconds() / 60
            for before, tol in self.WINDOWS:
                if before - tol <= mins <= before + tol:
                    where = f" at {e['location']}" if e.get("location") else ""
                    out.append(Candidate(
                        kind="calendar", key=f"cal:{e['summary']}:{start.isoformat()}:{before}",
                        speech=f"Sir, {e['summary']} starts in {round(mins)} minutes{where}.",
                        detail=f"Calendar event '{e['summary']}' starts in {round(mins)} minutes{where}.",
                        private=True, always=before == 10, data=e))
        return out


class EmailMonitor:
    def __init__(self, list_unread=None) -> None:
        self.list_unread = list_unread    # async () -> [email summaries]

    async def check(self) -> list[Candidate]:
        if self.list_unread is None:
            return []
        out = []
        for m in await self.list_unread():
            sender = _short_sender(m.get("from", ""))
            important_sender = any(s.lower() in (m.get("from", "").lower()) for s in settings.important_senders)
            out.append(Candidate(
                kind="email", key=f"mail:{m['id']}",
                speech=f"Sir, a new email from {sender}: {m.get('subject') or 'no subject'}.",
                detail=f"From: {m.get('from')}\nSubject: {m.get('subject')}\nPreview: {m.get('snippet', '')[:300]}",
                private=True, default_important=important_sender, always=important_sender, data=m))
        return out


class JobMonitor:
    def __init__(self, recent_updates=None, state_path: Path | None = None) -> None:
        self.recent_updates = recent_updates    # async () -> [{"id","company","role","status"}]
        self.state_path = state_path or settings.data_dir / "job_status.json"

    def _load(self) -> dict:
        try:
            return json.loads(self.state_path.read_text())
        except (OSError, json.JSONDecodeError):
            return {}

    async def check(self) -> list[Candidate]:
        if self.recent_updates is None:
            return []
        known = self._load()
        first_run = not known
        out = []
        for app in await self.recent_updates():
            aid = str(app.get("id") or f"{app.get('company')}:{app.get('role')}")
            status = str(app.get("status", "")).strip()
            if known.get(aid) != status and not first_run:
                out.append(Candidate(
                    kind="job", key=f"job:{aid}:{status}",
                    speech=f"Sir, your application at {app.get('company')} for {app.get('role')} moved to {status}.",
                    detail=f"Job application at {app.get('company')} ({app.get('role')}) changed status to '{status}'.",
                    default_important=True, data=app))
            known[aid] = status
        try:
            self.state_path.write_text(json.dumps(known))
        except OSError:
            pass
        return out


def in_quiet_hours(now: datetime, spec: str) -> bool:
    """spec like '23:00-07:00' (may wrap past midnight)."""
    try:
        a, b = spec.split("-")
        start = datetime.strptime(a.strip(), "%H:%M").time()
        end = datetime.strptime(b.strip(), "%H:%M").time()
    except ValueError:
        return False
    t = now.time()
    return (start <= t or t < end) if start > end else (start <= t < end)
