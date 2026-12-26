"""Google Calendar on fake Google data: every switched-on calendar, honest failures, shifts, adding events, and
nothing about the calendar reaching Groq. No network, no real sign-in."""
import asyncio
import json
import stat
import time
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httplib2
import pytest
from google.auth.exceptions import RefreshError, TransportError
from googleapiclient.errors import HttpError

from blink import calendar_feed as cf
from blink.agent import Agent
from blink.brain.router import BrainRouter, classify, is_calendar, redact_private
from blink.calendar_feed import CalendarFeed, CalendarUnavailable, resolve_day
from blink.context import SituationalContext
from blink.memory.short_term import Conversation
from blink.proactive import briefing
from blink.proactive.monitors import CalendarMonitor, SeenStore
from blink.proactive.scheduler import ProactiveScheduler
from blink.tools import google as g
from blink.tools.registry import registry
from tests.fakes import ProviderError, ScriptedProvider, text_turn, tool_turn

TZ = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 24, 13, 0, tzinfo=TZ)             # a Thursday
ME, SHIFTS, OFF = "me@example.com", "shifts@import", "off@example.com"


def http_error(status):
    return HttpError(httplib2.Response({"status": status}), b"{}")


def ev(title, start, end=None, uid=None, **kw):
    timed = "T" in start
    key = "dateTime" if timed else "date"
    zone = "-05:00" if timed else ""
    return {"id": uid or title, "iCalUID": uid or f"{title}-{start}", "summary": title, "start": {key: start + zone},
            "end": {key: (end or start) + zone}, **kw}


class FakeGoogle:
    """calendarList().list / events().list / events().insert, with failures to order."""

    def __init__(self):
        self.calendars = [{"id": SHIFTS, "summary": "Rota", "selected": True},
                          {"id": ME, "summary": ME, "selected": True, "primary": True},
                          {"id": OFF, "summary": "Switched off"}]
        self.items = {ME: [ev("Dentist", "2026-12-28T15:00:00", "2026-12-28T16:00:00", uid="d1")],
                      SHIFTS: [ev("Bar 5p", "2026-12-24T17:00:00", "2026-12-25T01:00:00", location="Main St"),
                               ev("Bar 4p", "2026-12-26T16:00:00", "2026-12-26T22:00:00")],
                      OFF: [ev("Secret other", "2026-12-24T14:00:00", "2026-12-24T15:00:00")]}
        self.fail, self.down, self.inserted, self.reads = {}, None, [], 0

    def __call__(self):
        if self.down:
            raise self.down
        return self

    def calendarList(self):
        return SimpleNamespace(list=lambda pageToken=None, **k: self._run(lambda: (
            {"items": self.calendars[:1], "nextPageToken": "2"} if pageToken is None else {"items": self.calendars[1:]})))

    def events(self):
        return SimpleNamespace(list=self._list, insert=self._insert)

    def _run(self, fn):
        return SimpleNamespace(execute=fn)

    def _list(self, calendarId, timeMin, timeMax, **k):
        def go():
            self.reads += 1
            if calendarId in self.fail:
                raise self.fail[calendarId]
            return {"items": self.items[calendarId]}
        return self._run(go)

    def _insert(self, calendarId, body):
        def go():
            made = {"id": "new", "iCalUID": "new", **body}
            self.inserted.append((calendarId, body))
            self.items[ME].append(made)
            return made
        return self._run(go)


@pytest.fixture
def goog(monkeypatch, tmp_path):
    fake = FakeGoogle()
    monkeypatch.setattr(g, "feed", CalendarFeed(fake, now=lambda: NOW))
    monkeypatch.setattr(g, "_service", lambda *a: fake())
    monkeypatch.setattr(g.settings, "google_token_path", tmp_path / "token.json")
    monkeypatch.setattr(g.settings, "google_gmail", False)
    monkeypatch.setattr(g.settings, "timezone", "America/New_York")
    monkeypatch.setattr(g.settings, "work_calendars", ["rota"])
    monkeypatch.setattr(g.settings, "work_titles", [])
    g._save_token(tmp_path / "token.json", json.dumps({"scopes": g.CALENDAR_SCOPES}))
    return fake


def titles(result):
    return [e["summary"] for e in result["events"]]


# ---------------------------------------------------------------------------- sign-in and permissions
def test_only_calendar_is_asked_for_and_gmail_stays_off(goog, monkeypatch):
    assert not any("gmail" in s or "mail.google" in s for s in g.wanted_scopes()) and len(g.wanted_scopes()) == 2
    assert g.calendar_ready() and not g.gmail_ready()
    names = registry.names()
    assert "calendar_events" in names and not [n for n in names if n.startswith("gmail")]
    monkeypatch.setattr(g.settings, "google_gmail", True)
    assert not g.gmail_ready()                       # needs a new sign-in too
    assert not [n for n in registry.tools if n.startswith("calendar_") and ("delete" in n or "update" in n or "edit" in n)]


def test_token_is_readable_only_by_him(goog, tmp_path):
    p = tmp_path / "secret" / "t.json"
    g._save_token(p, "{}")
    p.chmod(0o644)
    g._save_token(p, "{}")
    assert stat.S_IMODE(p.stat().st_mode) == 0o600


def test_missing_or_broken_token_is_an_expired_sign_in(goog):
    g.settings.google_token_path.write_text("not json")
    assert not g.calendar_ready()
    with pytest.raises(CalendarUnavailable) as e:
        g._creds()
    assert e.value.kind == "expired"


# ---------------------------------------------------------------------------- reading
async def test_every_switched_on_calendar_sorted(goog):
    r = await g.calendar_events("this week")
    assert titles(r) == ["Bar 5p", "Bar 4p"]                          # to Sunday; the switched-off one is ignored
    assert titles(await g.calendar_events("next week")) == ["Dentist"]
    assert (await g.calendar_events("today"))["events"][0]["work_shift"] is True


async def test_duplicates_across_calendars_are_removed(goog):
    goog.items[ME] += [ev("bar 4P", "2026-12-26T16:00:00", "2026-12-26T22:00:00", uid="copy"),       # same title and time
                       ev("Dentist (moved copy)", "2026-12-28T15:00:00", "2026-12-28T15:30:00", uid="d1")]   # same event id
    assert len(titles(await g.calendar_events("saturday"))) == 1
    assert titles(await g.calendar_events("2026-12-28")) == ["Dentist"]


async def test_cancelled_and_declined_events_are_left_out(goog):
    goog.items[ME] += [ev("Off", "2026-12-24T18:00:00", status="cancelled"),
                       ev("No thanks", "2026-12-24T18:00:00", attendees=[{"self": True, "responseStatus": "declined"}])]
    assert titles(await g.calendar_events("today")) == ["Bar 5p"]


async def test_all_day_and_past_midnight_events(goog):
    goog.items[ME].append(ev("Holiday", "2026-12-24", "2026-12-26"))        # Google's end day is exclusive
    assert titles(await g.calendar_events("today")) == ["Holiday", "Bar 5p"]
    assert titles(await g.calendar_events("tomorrow")) == ["Holiday", "Bar 5p"]      # the shift runs to 1 AM
    assert titles(await g.calendar_events("saturday")) == ["Bar 4p"]
    assert "began Thursday" in g.feed.brief()


async def test_one_failing_calendar_still_shows_the_others_and_says_so(goog):
    goog.fail[SHIFTS] = http_error(500)
    r = await g.calendar_events("2026-12-28")
    assert titles(r) == ["Dentist"] and "Rota" in r["warning"]
    r = await g.calendar_events("saturday")                           # empty, but not known to be clear
    assert "could NOT be read" in r["error"] and "Rota" in r["error"]
    assert "error" in await g.calendar_work_shifts() and "error" in await g.calendar_work_shifts("saturday")
    assert "never call a day clear" in g.feed.brief()


async def test_a_calendar_that_fails_later_keeps_its_last_known_events(goog):
    await g.feed.refresh()
    goog.fail[SHIFTS] = http_error(503)
    await g.feed.refresh()
    r = await g.calendar_events("saturday")
    assert titles(r) == ["Bar 4p"] and "Rota" in r["warning"]


@pytest.mark.parametrize("failure,kind,say", [
    (RefreshError("invalid_grant"), "expired", "sign-in has expired"), (http_error(401), "expired", "sign-in has expired"),
    (TransportError("x"), "offline", "can't reach Google"), (TimeoutError(), "offline", "can't reach Google"),
    (httplib2.ServerNotFoundError("x"), "offline", "can't reach Google"), (http_error(403), "error", "Calendar API")])
async def test_failures_are_said_plainly_and_never_mean_a_clear_day(goog, failure, kind, say):
    await g.feed.refresh()
    goog.down = failure
    await g.feed.refresh()                                            # it worked before; now it doesn't
    assert g.feed.problem.kind == kind
    for r in (await g.calendar_events("tomorrow"), await g.calendar_work_shifts(), await g.calendar_next_event()):
        assert "events" not in r and "could NOT be read" in r["error"] and say in r["spoken"]
    assert "NOT readable" in g.feed.brief() and "nothing" not in g.feed.brief()
    ctx = SituationalContext(g.settings)
    ctx.set_calendar_source(g.feed.today)
    assert await ctx.fetch_calendar() is None and ctx.calendar_problem
    assert "never say his day is clear" in ctx.calendar_sentence(None, ctx.calendar_problem)


async def test_old_copy_is_not_passed_off_as_current(goog):
    await g.feed.refresh()
    g.feed.read_at -= cf.FRESH_S + 1
    goog.down = OSError("no route")
    assert "error" in await g.calendar_events("today")


# ---------------------------------------------------------------------------- speed
async def test_answers_come_from_memory(goog):
    await g.feed.refresh()
    reads = goog.reads
    for _ in range(5):
        await g.calendar_events("this week")
        g.feed.brief()
    assert goog.reads == reads


async def test_building_the_prompt_never_waits_for_google(goog):
    goog.calendarList = lambda: (time.sleep(0.5), FakeGoogle.calendarList(goog))[1]
    started = time.monotonic()
    text = g.feed.brief()
    assert time.monotonic() - started < 0.2 and "NOT readable" in text
    await g.feed.refresh()                                            # joins the read brief() started
    assert "Bar 5p" in g.feed.brief()


# ---------------------------------------------------------------------------- days and shifts
@pytest.mark.parametrize("text,first,after", [
    ("today", "2026-12-24", "2026-12-25"), ("Tomorrow", "2026-12-25", "2026-12-26"),
    ("thursday", "2026-12-24", "2026-12-25"), ("Saturday", "2026-12-26", "2026-12-27"),
    ("wednesday", "2026-12-30", "2026-12-31"), ("this week", "2026-12-24", "2026-12-28"),
    ("next week", "2026-12-28", "2027-01-04"), ("this weekend", "2026-12-26", "2026-12-28"),
    ("2027-01-02", "2027-01-02", "2027-01-03")])
def test_days(text, first, after):
    a, b, _ = resolve_day(text, NOW)
    assert (a.isoformat(), b.isoformat()) == (first, after)


def test_sunday_and_nonsense_days():
    sunday = datetime(2026, 12, 27, 9, tzinfo=TZ)
    assert resolve_day("this week", sunday)[:2] == (date(2026, 12, 27), date(2027, 1, 4))
    assert resolve_day("this weekend", sunday)[:2] == (date(2026, 12, 27), date(2026, 12, 28))
    with pytest.raises(ValueError):
        resolve_day("smarch 5th", NOW)


async def test_when_do_i_work(goog):
    r = await g.calendar_work_shifts()
    assert titles(r) == ["Bar 5p", "Bar 4p"] and r["at_work_now"] is False and r["events"][0]["day"] == "Thursday December 24"
    assert (await g.calendar_work_shifts("saturday"))["works"] is True
    assert (await g.calendar_work_shifts("monday"))["works"] is False          # the dentist isn't a shift
    assert titles(await g.calendar_next_event()) == ["Bar 5p"]


async def test_shift_rule_by_title_both_or_unset(goog, monkeypatch):
    monkeypatch.setattr(g.settings, "work_titles", ["4P"])
    assert titles(await g.calendar_work_shifts()) == ["Bar 4p"]
    monkeypatch.setattr(g.settings, "work_calendars", [])
    assert titles(await g.calendar_work_shifts()) == ["Bar 4p"]
    monkeypatch.setattr(g.settings, "work_titles", [])
    assert "hasn't been told" in (await g.calendar_work_shifts())["error"]
    assert "instead of guessing" in g.feed.brief()


@pytest.fixture
def double(goog, monkeypatch):
    """A rota app that only sends start times, as 5-minute events: a double today (now is 1 PM)."""
    monkeypatch.setattr(g.settings, "work_calendars", [])
    monkeypatch.setattr(g.settings, "work_titles", ["Rota:"])
    goog.items[SHIFTS] = [ev("Rota: In", "2026-12-24T11:30:00", "2026-12-24T11:35:00", uid="a"),
                          ev("Rota: In", "2026-12-24T16:30:00", "2026-12-24T16:35:00", uid="b")]
    goog.items[ME].append(ev("Call bank", "2026-12-24T15:00:00", "2026-12-24T15:05:00"))
    return goog


async def test_start_only_shifts_never_give_a_false_end_time(double):
    r = await g.calendar_events("today")
    first, call, second = r["events"]
    assert (first["start"], second["start"]) == ("11:30 AM", "4:30 PM")          # both halves of the double
    assert first["end"] == second["end"] == "" and "isn't listed" in second["note"]
    assert call["end"] == "3:05 PM" and "note" not in call                       # short, but not a shift
    brief = g.feed.brief()
    assert "starts 4:30 PM (end time not listed)" in brief and "call him free" in brief
    assert "4:35" not in brief + json.dumps(r) and "11:35" not in brief + json.dumps(r)
    assert "16:35" not in json.dumps(await g.feed.today())


async def test_after_a_start_only_shift_begins_blink_does_not_say_he_is_off(double, monkeypatch):
    r = await g.calendar_work_shifts()
    assert [e["start"] for e in r["events"]] == ["4:30 PM"]
    assert r["at_work_now"].startswith("unknown") and "11:30 AM" in r["at_work_now"]
    monkeypatch.setattr(g.feed, "_now", lambda: NOW.replace(hour=9))
    assert (await g.calendar_work_shifts())["at_work_now"] is False              # nothing has started yet
    monkeypatch.setattr(g.feed, "_now", lambda: NOW + timedelta(days=1))
    assert (await g.calendar_work_shifts())["at_work_now"] is False              # yesterday's shift


async def test_shifts_with_real_end_times_keep_them(goog):
    r = await g.calendar_work_shifts("saturday")
    assert r["events"][0]["end"] == "10:00 PM" and "note" not in r["events"][0]
    assert "4:00 PM to 10:00 PM Bar 4p" in g.feed.brief() and "not listed" not in g.feed.brief()


# ---------------------------------------------------------------------------- adding
def test_readback_says_the_real_date():
    t = registry.get("calendar_create_event")
    say = t.readback_text({"summary": "Dentist", "start": "2026-12-29T15:00"})
    assert t.risk == "confirm" and say == "Adding 'Dentist' to your calendar on Tuesday, December 29 at 3 PM. Shall I, sir?"
    assert "all day" in t.readback_text({"summary": "Trip", "start": "2026-12-29"})
    assert "until 4:30 PM" in t.readback_text({"summary": "X", "start": "2026-12-29T15:00", "end": "2026-12-29T16:30"})


async def test_new_event_goes_on_the_main_calendar_and_shows_at_once(goog):
    await g.feed.refresh()
    r = await g.calendar_create_event("Vet", "2026-12-29T15:00")
    assert r["created"] and goog.inserted[0][0] == "primary"
    assert goog.inserted[0][1]["end"]["dateTime"].startswith("2026-12-29T16:00")
    assert titles(await g.calendar_events("2026-12-29")) == ["Vet"]
    await g.feed.refresh()
    assert titles(await g.calendar_events("2026-12-29")) == ["Vet"]
    await g.calendar_create_event("Trip", "2026-12-30", "2026-12-31")
    assert goog.inserted[1][1]["end"] == {"date": "2027-01-01"}


async def test_adding_fails_honestly(goog):
    assert "error" in await g.calendar_create_event("X", "Tuesday at 3")
    assert "error" in await g.calendar_create_event("X", "2026-12-29T15:00", "2026-12-29T14:00")
    goog.down = RefreshError("x")
    assert "wasn't added" in (await g.calendar_create_event("X", "2026-12-29T15:00"))["spoken"]
    goog.down = OSError()
    assert "may not have been added" in (await g.calendar_create_event("X", "2026-12-29T15:00"))["spoken"]


# ---------------------------------------------------------------------------- never to Groq
@pytest.mark.parametrize("text", [
    "what's on my calendar today", "what do I have tomorrow", "what's on this week", "when do I work next",
    "do I work Saturday", "add dentist Tuesday at 3", "Am I free tomorrow night?", "when's my next shift",
    "What\u2019s on tomorrow?", "schedule a haircut for Friday at noon", "do I have anything on Monday", "am I off Sunday",
    "what does my week look like", "put lunch with Sam in for December 30"])
def test_calendar_questions_go_to_claude(text):
    assert is_calendar(text) and classify(text) == "private"


@pytest.mark.parametrize("text", [
    "what's the weather tomorrow", "open Safari", "switch Calendar to week view", "open my calendar", "what time is it",
    "add 5 and 7", "does this work", "how do I work this thing out", "tell me a joke", "what's on the news", "volume 40"])
def test_other_requests_are_not_calendar(text):
    assert not is_calendar(text)


def rig(cfg, tracker, claude, groq, brain="claude_first"):
    import dataclasses
    c = dataclasses.replace(cfg, brain=brain)
    providers = {"claude_code": ScriptedProvider("claude_code", claude), "groq": ScriptedProvider("groq", groq)}
    ctx = SituationalContext(c)

    async def weather(force=False):
        return None
    ctx.fetch_weather = weather
    ctx.set_calendar_source(g.feed.today, g.feed.brief)
    agent = Agent(router=BrainRouter(c, tracker, providers), tools=registry, context=ctx, cfg=c, tracker=tracker)
    said = []

    async def speak(s):
        said.append(s)
    return agent, providers, said, speak


def sent(provider):
    return json.dumps([[c["system"], c["messages"]] for c in provider.calls])


async def test_events_reach_claude_but_never_groq(goog, cfg, tracker):
    await g.feed.refresh()
    agent, p, said, speak = rig(cfg, tracker, [
        text_turn("You have Bar 5p at five."), text_turn("Bar 4p on Saturday."), tool_turn("calendar_events", {"day": "saturday"}),
        text_turn("Bar 4p again."), ProviderError("down")], [text_turn("Certainly.")])
    await agent.handle("what's on my calendar today", speak)
    assert "Bar 5p" in p["claude_code"].calls[0]["system"] and "One moment, sir." not in said     # answered in one go
    await agent.handle("and Saturday?", speak)                               # a follow-up is still about the calendar
    await agent.handle("could Sam come round then", speak)                   # the brain looks it up by itself
    await agent.handle("tell me a joke", speak)                              # Claude is down: Groq answers this one
    assert len(p["groq"].calls) == 1 and "Certainly." in said
    assert not [w for w in ("Bar", "Main St", "Dentist", "calendar today", "saturday") if w in sent(p["groq"])]
    assert "tell me a joke" in sent(p["groq"]) and "call calendar_events" in p["groq"].calls[0]["system"]


@pytest.mark.parametrize("brain", ["claude_first", "auto", "groq"])
async def test_calendar_question_with_claude_down_is_not_handed_to_groq(goog, cfg, tracker, brain):
    await g.feed.refresh()
    agent, p, said, speak = rig(cfg, tracker, [ProviderError("down")], [], brain)
    await agent.handle("when do I work next", speak)
    assert not p["groq"].calls and said


async def test_groq_that_looks_at_the_calendar_hands_over_to_claude(goog, cfg, tracker):
    agent, p, said, speak = rig(cfg, tracker, [text_turn("Bar 5p tonight.")],
                                [tool_turn("calendar_events", {}), text_turn("ok")], "auto")
    await agent.handle("could Sam come round later", speak)
    assert len(p["groq"].calls) == 1 and len(p["claude_code"].calls) == 1
    await agent.handle("tell me a joke", speak)
    assert "Bar" not in sent(p["groq"])


async def test_adding_waits_for_yes_and_stays_away_from_groq(goog, cfg, tracker):
    agent, p, said, speak = rig(cfg, tracker, [tool_turn("calendar_create_event", {"summary": "Vet", "start": "2026-12-29T15:00"}),
                                               ProviderError("down")], [text_turn("ok")])
    r = await agent.handle("add vet Tuesday at 3", speak)
    assert r.awaiting_confirmation and "December 29 at 3 PM" in said[-1] and not goog.inserted
    await agent.handle("yes", speak)
    assert len(goog.inserted) == 1 and said[-1] == "It's on the calendar, sir."
    await agent.handle("tell me a joke", speak)
    assert p["groq"].calls and "vet" not in sent(p["groq"]).lower()


async def test_no_means_nothing_is_added(goog, cfg, tracker):
    agent, *_, speak = rig(cfg, tracker, [tool_turn("calendar_create_event", {"summary": "Vet", "start": "2026-12-29T15:00"})], [])
    await agent.handle("add vet Tuesday at 3", speak)
    await agent.handle("no", speak)
    assert not goog.inserted


async def test_a_summary_of_calendar_talk_is_private(goog, cfg, tracker):
    agent, p, said, speak = rig(cfg, tracker, [text_turn("Bar 5p."), text_turn("He asked about Bar 5p."), text_turn("Hi."),
                                               ProviderError("down")], [text_turn("ok")])
    await agent.handle("what's on my calendar today", speak)
    agent.conversation.last_activity -= 3600
    await agent.conversation.maybe_reset()
    await agent.conversation._summary_task
    assert agent.conversation.summary_private and "Bar 5p" in agent.conversation.summary
    await agent.handle("hello there", speak)
    assert "He asked about Bar 5p" in p["claude_code"].calls[-1]["system"]
    await agent.handle("tell me a joke", speak)
    assert p["groq"].calls and "Bar" not in sent(p["groq"]) and "Earlier in this" not in p["groq"].calls[0]["system"]


def test_redacting_hides_what_a_private_tool_was_asked():
    c = Conversation()
    c.add_user("x")
    c.add_assistant("", [{"id": "1", "name": "calendar_create_event", "arguments": {"summary": "Vet"}}])
    c.seal(0)
    out = redact_private(c.history())
    assert "Vet" not in json.dumps(out) and out[0]["content"] == "x" and out[1]["tool_calls"][0]["function"]["name"]
    assert "Vet" in json.dumps(c.history())                     # Claude still sees it


# ---------------------------------------------------------------------------- alerts and briefing
def app(cfg):
    calls, spoken = [], []

    async def complete(system, messages, route="fast", fast_model=True):
        calls.append(route)
        return "YES"

    async def one_shot(prompt, route="fast"):
        calls.append((route, prompt))
        raise RuntimeError("use the template")

    async def speak_alert(text, level="info"):
        spoken.append(text)

    async def weather(force=False):
        return None
    agent = SimpleNamespace(router=SimpleNamespace(complete=complete), one_shot=one_shot,
                            context=SimpleNamespace(fetch_weather=weather))
    return SimpleNamespace(alerts_held=False, speak_alert=speak_alert, agent=agent), calls, spoken


async def test_alerts_use_the_private_brain_and_survive_a_dropped_connection(goog, cfg, tmp_path, monkeypatch):
    monkeypatch.setattr(ProactiveScheduler, "quiet_now", lambda self: False)
    a, calls, spoken = app(cfg)
    s = ProactiveScheduler(a, SeenStore(tmp_path / "seen.json"))
    await g.feed.refresh()
    goog.down = OSError("offline")
    await g.feed.refresh()
    for minutes in (30, 28, 10):
        async def check():
            return await CalendarMonitor(s._events_between, "America/New_York").check(
                datetime(2026, 12, 24, 17, tzinfo=TZ) - timedelta(minutes=minutes))
        await s._run(check)
    assert spoken == ["Sir, Bar 5p starts in 30 minutes at Main St.", "Sir, Bar 5p starts in 10 minutes at Main St."]
    assert calls == ["private"]


async def test_expired_sign_in_is_said_once(goog, cfg, tmp_path, monkeypatch):
    monkeypatch.setattr(ProactiveScheduler, "quiet_now", lambda self: False)
    a, _, spoken = app(cfg)
    s = ProactiveScheduler(a, SeenStore(tmp_path / "seen.json"))
    goog.down = RefreshError("x")
    await s.refresh_calendar()
    await s.refresh_calendar()
    assert len(spoken) == 1 and "expired" in spoken[0]


async def test_briefing_keeps_events_private_and_never_invents_a_clear_day(goog, cfg):
    a, calls, _ = app(cfg)
    text = await briefing.build_briefing(a)
    assert calls[-1][0] == "private" and "Bar 5p" in calls[-1][1] and "starting with Bar 5p" in text
    goog.down = RefreshError("x")
    await g.feed.refresh()
    text = await briefing.build_briefing(a)
    assert calls[-1][0] == "fast" and "Bar" not in calls[-1][1] and "never say his day is clear" in calls[-1][1]
    assert "sign-in has expired" in text and "is clear" not in text


async def test_check_command_lists_calendars_and_next_events(goog, capsys):
    assert await g._check() == 0
    out = capsys.readouterr().out
    assert "Rota: 2 events" in out and f"{ME} (main)" in out and "Switched off" not in out
    assert out.index("Bar 5p") < out.index("Bar 4p") < out.index("Dentist")
