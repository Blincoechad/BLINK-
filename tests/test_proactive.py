"""Proactive alerts: monitors, importance filter, quiet hours, hold mode, briefing."""
import re
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from blink.proactive import scheduler as sched_mod
from blink.proactive.briefing import BRIEFING_INTENT, template_briefing
from blink.proactive.monitors import CalendarMonitor, EmailMonitor, JobMonitor, SeenStore, in_quiet_hours
from blink.proactive.scheduler import ProactiveScheduler, parse_verdict

TZ = ZoneInfo("America/New_York")


def test_quiet_hours_wrap_midnight():
    d = datetime(2026, 12, 11, tzinfo=TZ)
    assert in_quiet_hours(d.replace(hour=23, minute=30), "23:00-07:00")
    assert in_quiet_hours(d.replace(hour=3), "23:00-07:00")
    assert not in_quiet_hours(d.replace(hour=7, minute=1), "23:00-07:00")
    assert not in_quiet_hours(d.replace(hour=14), "23:00-07:00")
    assert in_quiet_hours(d.replace(hour=13), "12:00-14:00")


async def test_calendar_30_and_10_minute_warnings():
    now = datetime(2026, 12, 11, 13, 0, tzinfo=TZ)

    async def events(start, end):
        return [{"id": "a", "summary": "Web Dev class", "start_iso": (now + timedelta(minutes=30)).isoformat(), "location": "Room 4"},
                {"id": "b", "summary": "Work shift", "start_iso": (now + timedelta(minutes=10)).isoformat()},
                {"id": "c", "summary": "Later thing", "start_iso": (now + timedelta(minutes=20)).isoformat()}]
    cands = await CalendarMonitor(events).check(now)
    speech = [c.speech for c in cands]
    assert speech == ["Sir, Web Dev class starts in 30 minutes at Room 4.", "Sir, Work shift starts in 10 minutes."]
    assert cands[1].always and not cands[0].always


async def test_email_candidates_private_and_vip(monkeypatch):
    monkeypatch.setattr(sched_mod.settings, "important_senders", ["boss@work.com"])
    from blink.proactive import monitors
    monkeypatch.setattr(monitors.settings, "important_senders", ["boss@work.com"])

    async def unread():
        return [{"id": "1", "from": '"Pat Boss" <boss@work.com>', "subject": "Shift change", "snippet": "..."},
                {"id": "2", "from": "deals@shop.com", "subject": "50% off", "snippet": "sale"}]
    c = await EmailMonitor(unread).check()
    assert c[0].speech == "Sir, a new email from Pat Boss: Shift change." and c[0].private and c[0].always
    assert not c[1].always and not c[1].default_important


async def test_job_status_change_detected(tmp_path):
    state = [{"id": 7, "company": "Acme", "role": "Junior Dev", "status": "Applied"}]

    async def updates():
        return state
    m = JobMonitor(updates, tmp_path / "jobs.json")
    assert await m.check() == []                     # first run just records
    state[0]["status"] = "Interview"
    c = await m.check()
    assert c and "moved to Interview" in c[0].speech


def test_parse_verdict():
    assert parse_verdict("YES — it's his manager about tomorrow's shift", False) == (True, "it's his manager about tomorrow's shift")
    assert parse_verdict("no. promotional", True)[0] is False
    assert parse_verdict("hmm", True) == (True, "no clear verdict")


class FakeRouter:
    def __init__(self, reply):
        self.reply, self.calls = reply, []

    async def complete(self, system, messages, route="fast", fast_model=True):
        self.calls.append(route)
        return self.reply


def fake_app(reply="YES important"):
    spoken = []

    async def speak_alert(text, level="info"):
        spoken.append(text)
    app = SimpleNamespace(alerts_held=False, speak_alert=speak_alert,
                          agent=SimpleNamespace(router=FakeRouter(reply)))
    return app, spoken


@pytest.fixture
def daytime(monkeypatch):
    monkeypatch.setattr(ProactiveScheduler, "quiet_now", lambda self: False)


async def test_filter_and_delivery(tmp_path, daytime):
    app, spoken = fake_app("NO, just a newsletter")
    s = ProactiveScheduler(app, SeenStore(tmp_path / "seen.json"))

    async def unread():
        return [{"id": "9", "from": "news@x.com", "subject": "Weekly digest", "snippet": ""}]
    s.email = EmailMonitor(unread)
    await s._run(s.email.check)
    assert spoken == [] and app.agent.router.calls == ["private"]     # email never filtered on Groq
    app.agent.router.reply = "YES"
    await s._run(s.email.check)
    assert spoken == []                                               # already seen: no repeat


async def test_hold_and_resume(tmp_path, daytime):
    app, spoken = fake_app()
    s = ProactiveScheduler(app, SeenStore(tmp_path / "seen.json"))
    app.alerts_held = True
    await s.deliver("Sir, Work shift starts in 10 minutes.")
    assert spoken == [] and s.held
    reply = await s.resume()
    assert "1 came in" in reply and "Work shift" in reply and not app.alerts_held


async def test_quiet_hours_hold_alerts(tmp_path, monkeypatch):
    monkeypatch.setattr(ProactiveScheduler, "quiet_now", lambda self: True)
    app, spoken = fake_app()
    s = ProactiveScheduler(app, SeenStore(tmp_path / "seen.json"))
    await s.deliver("late alert")
    assert spoken == [] and s.held == ["late alert"]


def test_briefing_intent_matches():
    for t in ["Good morning, Blink", "good morning", "Blink, brief me", "what's my briefing"]:
        assert re.search(BRIEFING_INTENT, t, re.I), t
    assert not re.search(BRIEFING_INTENT, "good morning to my mom, text her that", re.I)


def test_template_briefing_degrades_gracefully():
    text = template_briefing({"weather": {"temp": 74, "conditions": "sunny", "days": [{"high": 82, "rain_chance": 10}]},
                              "events": None, "emails": None, "jobs": None})
    assert text.startswith("Good morning, sir.") and "74 degrees" in text and "calendar isn't connected" in text
    assert 15 < len(text.split()) < 160
