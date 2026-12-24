"""
Morning briefing — 45-60 seconds (~120-150 spoken words): weather, today's calendar and
work schedule, important unread email count with one-line highlights, job-search updates.

Triggered by the scheduler (BLINK_BRIEFING_TIME on BLINK_BRIEFING_DAYS) or by saying
"good morning, Blink" / "brief me".
"""
from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from blink.context import SituationalContext

if TYPE_CHECKING:
    from blink.main import Blink

log = logging.getLogger("blink.briefing")

BRIEFING_INTENT = r"\bgood morning\b.*\bblink\b|\bblink\b.*\bgood morning\b|^\W*good morning\W*$|\bbrief me\b|\bmorning briefing\b|\b(give me|what'?s) (my|the) briefing\b"


async def gather(app: "Blink") -> dict:
    """Collect every briefing ingredient; each part degrades to None if unavailable."""
    ctx = app.agent.context
    facts: dict = {"weather": await ctx.fetch_weather(force=True), "events": None, "calendar_problem": "",
                   "emails": None, "jobs": None}
    from blink.tools import google
    if google.calendar_ready():
        try:
            await google.feed.ensure_fresh()
            facts["events"] = await google.feed.today()
            facts["calendar_problem"] = google.feed.warning()
        except Exception as e:
            facts["calendar_problem"] = str(e) or type(e).__name__
    if google.gmail_ready():
        try:
            facts["emails"] = await asyncio.to_thread(google.list_unread_sync, 10, True)
        except Exception as e:
            log.info("briefing: email unavailable: %s", e)
    try:
        from blink.tools.my_apps import jobfisher
        if jobfisher.configured:
            facts["jobs"] = await jobfisher.recent_updates(1)
    except Exception as e:
        log.info("briefing: jobfisher unavailable: %s", e)
    return facts


def template_briefing(facts: dict, name: str = "sir") -> str:
    """Plain fallback if no LLM is available — still in BLINK's voice."""
    parts = ["Good morning, sir."]
    w = facts.get("weather")
    if w:
        today = (w.get("days") or [{}])[0]
        parts.append(f"It's {w['temp']} degrees and {w['conditions']} in Lakeland, heading for {today.get('high', w['temp'])}"
                     + (f", with a {today['rain_chance']} percent chance of rain." if today.get("rain_chance") else "."))
    ev, problem = facts.get("events"), facts.get("calendar_problem")
    if problem:
        parts.append(f"I couldn't fully read your calendar: {problem}.")
    if problem and not ev:
        pass                                    # never "clear" when it wasn't read
    elif ev is None:
        parts.append("Your calendar isn't connected yet.")
    elif not ev:
        parts.append("Your calendar is clear today.")
    else:
        first = ev[0]
        parts.append(f"You have {len(ev)} {'thing' if len(ev) == 1 else 'things'} on today, starting with "
                     f"{first['summary']} at {first['start']}.")
    em = facts.get("emails")
    if em is not None:
        if em:
            parts.append(f"{len(em)} important unread {'email' if len(em) == 1 else 'emails'}; the first is from "
                         f"{em[0].get('from', 'someone').split('<')[0].strip()} about {em[0].get('subject', 'something')}.")
        else:
            parts.append("No important email waiting.")
    jobs = facts.get("jobs")
    if jobs:
        parts.append(f"And {len(jobs)} job application {'update' if len(jobs) == 1 else 'updates'} overnight.")
    parts.append("That's the lot.")
    return " ".join(parts)


async def build_briefing(app: "Blink") -> str:
    facts = await gather(app)
    w = SituationalContext.weather_sentence(facts["weather"])
    cal = SituationalContext.calendar_sentence(facts["events"], facts["calendar_problem"])
    emails = facts["emails"]
    mail = ("Email: not connected." if emails is None else
            f"Important unread emails: {len(emails)}. " + " | ".join(
                f"{e.get('from', '')}: {e.get('subject', '')}" for e in emails[:4]))
    jobs = facts["jobs"]
    job = ("Job search: JobFisher not connected." if jobs is None else
           f"Job updates: {jobs[:5]}" if jobs else "Job search: no new updates.")
    prompt = (
        "Give Chad his morning briefing, spoken aloud, 45 to 60 seconds (about 120 to 150 words). "
        "Plain sentences, no lists or markdown. Cover, in order: weather, today's schedule (classes, work shifts), "
        "important emails (count plus a one-line highlight of the top one or two), job-search updates. "
        "Skip anything marked not connected with at most a brief mention. End with a short, dry sign-off.\n\n"
        f"{w}\n{cal}\n{mail}\n{job}"
    )
    try:
        text = await app.agent.one_shot(prompt, route="private" if emails or facts["events"] else "fast")
        if text and len(text.split()) > 25:
            return text
    except Exception as e:
        log.warning("briefing LLM failed, using template: %s", e)
    return template_briefing(facts)


def register_briefing_intent(app: "Blink") -> None:
    async def handler(_text: str) -> str:
        return await build_briefing(app)
    app.agent.add_intent(BRIEFING_INTENT, handler, private=True)
