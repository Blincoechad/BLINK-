"""
Proactive scheduler (APScheduler on BLINK's asyncio loop).

Every candidate alert from the monitors goes through:
  1. de-duplication (never the same alert twice),
  2. the importance filter — a cheap LLM yes/no: "is this worth interrupting Chad for?"
     (email and calendar go to a private brain, never Groq),
  3. quiet hours (default 23:00-07:00) and "Blink, hold my alerts" — held alerts are kept
     and summarised when he says "resume alerts",
then it flashes the orb and is spoken briefly.
"""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from blink.config import settings
from blink.events import bus
from blink.proactive.monitors import CalendarMonitor, Candidate, EmailMonitor, JobMonitor, SeenStore, in_quiet_hours

if TYPE_CHECKING:
    from blink.main import Blink

log = logging.getLogger("blink.scheduler")

FILTER_SYSTEM = ("You screen notifications for Chad, a busy web-development student who also works shifts. "
                 "Interrupt him only for things that are time-sensitive or genuinely important: classes, work, "
                 "interviews, job offers, bills, family, his manager, school. Not newsletters, promotions, "
                 "social notifications or receipts.")


def parse_verdict(text: str, default: bool) -> tuple[bool, str]:
    m = re.search(r"\b(YES|NO)\b", text or "", re.I)
    if not m:
        return default, "no clear verdict"
    reason = (text[m.end():].strip(" :.-—\n") or "").split("\n")[0][:160]
    return m.group(1).upper() == "YES", reason


class ProactiveScheduler:
    def __init__(self, app: "Blink", seen: SeenStore | None = None) -> None:
        self.app = app
        self.tz = ZoneInfo(settings.timezone)
        self.seen = seen or SeenStore()
        self.held: list[str] = []
        self.scheduler = None
        self.calendar = CalendarMonitor(self._events_between)
        self.email = EmailMonitor(self._unread)
        self.jobs = JobMonitor(self._job_updates)
        self._email_primed = False
        self._told_expired = False

    # ------------------------------------------------------------------ data sources
    async def _events_between(self, start, end):
        from blink.tools import google
        return await google.feed.upcoming(start, end) if google.calendar_ready() else []

    async def _unread(self):
        from blink.tools import google
        return await asyncio.to_thread(google.list_unread_sync, 10, False) if google.gmail_ready() else []

    async def _job_updates(self):
        from blink.tools.my_apps import jobfisher
        return await jobfisher.recent_updates(2) if jobfisher.configured else []

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        from apscheduler.schedulers.asyncio import AsyncIOScheduler
        from apscheduler.triggers.cron import CronTrigger
        s = AsyncIOScheduler(timezone=self.tz, job_defaults={"misfire_grace_time": 120, "coalesce": True})
        s.add_job(self.check_calendar, "interval", minutes=2, id="calendar", next_run_time=datetime.now(self.tz))
        s.add_job(self.refresh_calendar, "interval", minutes=5, id="calendar_refresh",
                  next_run_time=datetime.now(self.tz))
        s.add_job(self.check_email, "interval", minutes=5, id="email", next_run_time=datetime.now(self.tz))
        s.add_job(self.check_jobs, "interval", minutes=15, id="jobs")
        hh, mm = (settings.briefing_time.split(":") + ["0"])[:2]
        s.add_job(self.morning_briefing, CronTrigger(day_of_week=settings.briefing_days, hour=int(hh), minute=int(mm),
                                                     timezone=self.tz), id="briefing")
        s.start()
        self.scheduler = s
        log.info("proactive scheduler started (briefing %s %s, quiet %s)", settings.briefing_days,
                 settings.briefing_time, settings.quiet_hours)

    def shutdown(self) -> None:
        if self.scheduler:
            self.scheduler.shutdown(wait=False)

    # ------------------------------------------------------------------ monitors
    async def refresh_calendar(self) -> None:
        """Keeps the calendar in memory current. An expired sign-in is said aloud once: alerts depend on it."""
        from blink.tools import google
        if not google.calendar_ready():
            return
        await google.feed.refresh()
        expired = google.feed.problem is not None and google.feed.problem.kind == "expired"
        if expired and not self._told_expired:
            await self.deliver(google.feed.problem.spoken, kind="calendar")
        self._told_expired = expired

    async def check_calendar(self) -> None:
        await self._run(self.calendar.check)

    async def check_email(self) -> None:
        if not self._email_primed:
            # First pass after start-up: remember what's already there, don't announce a backlog.
            for c in await self._safe(self.email.check):
                self.seen.mark(c.key)
            self._email_primed = True
            return
        await self._run(self.email.check)

    async def check_jobs(self) -> None:
        await self._run(self.jobs.check)

    async def _safe(self, fn) -> list[Candidate]:
        try:
            return await fn()
        except Exception as e:
            log.info("monitor %s failed: %s", getattr(fn, "__qualname__", fn), e)
            return []

    async def _run(self, check) -> None:
        for c in await self._safe(check):
            if self.seen.seen(c.key):
                continue
            self.seen.mark(c.key)
            important, reason = await self.importance(c)
            log.info("alert candidate %s -> %s (%s)", c.key, important, reason)
            if important:
                await self.deliver(c.speech, kind=c.kind)

    # ------------------------------------------------------------------ filter & delivery
    async def importance(self, c: Candidate) -> tuple[bool, str]:
        if c.always:
            return True, "always announced"
        prompt = (f"Is this worth interrupting Chad for right now? Answer YES or NO, then a one-line reason.\n\n"
                  f"{c.detail}")
        try:
            text = await self.app.agent.router.complete(FILTER_SYSTEM, [{"role": "user", "content": prompt}],
                                                        route="private" if c.private else "fast", fast_model=True)
        except Exception as e:
            return c.default_important, f"filter unavailable ({e})"
        return parse_verdict(text, c.default_important)

    def quiet_now(self) -> bool:
        return in_quiet_hours(datetime.now(self.tz), settings.quiet_hours)

    async def deliver(self, speech: str, kind: str = "info") -> None:
        if self.app.alerts_held or self.quiet_now():
            self.held.append(speech)
            bus.emit("alert", {"level": "info", "text": f"(held) {speech}", "held": True})
            return
        await self.app.speak_alert(speech, level="alert")

    async def resume(self) -> str:
        self.app.alerts_held = False
        bus.emit("status", {"panel": "alerts", "held": False})
        if not self.held:
            return "Alerts are back on. Nothing came in while they were held."
        n, items = len(self.held), self.held[-3:]
        self.held = []
        return f"Alerts are back on. {n} came in while they were held. " + " ".join(items)

    async def morning_briefing(self) -> None:
        if self.quiet_now():
            return
        from blink.proactive.briefing import build_briefing
        try:
            text = await build_briefing(self.app)
        except Exception as e:
            log.error("briefing failed: %s", e)
            return
        await self.app.speak_alert(text, level="info")
