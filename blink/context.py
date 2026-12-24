"""
Situational awareness — injected into every request automatically:
current time, date, day, location, a weather summary (cached 30 min) and, for questions
about his schedule only, the calendar (kept fresh by blink/calendar_feed.py).

Weather comes from Open-Meteo (free, no key). Calendar events come from whatever
function `set_calendar_source()` registers (the Google tool does this when configured).
"""
from __future__ import annotations

import logging
import time
from datetime import datetime
from typing import Awaitable, Callable
from zoneinfo import ZoneInfo

import httpx

from blink.config import Settings, settings as default_settings

log = logging.getLogger("blink.context")

WEATHER_TTL = 30 * 60

# WMO weather codes -> words (https://open-meteo.com/en/docs)
WMO = {
    0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "foggy", 48: "foggy",
    51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 61: "light rain", 63: "rain", 65: "heavy rain",
    66: "freezing rain", 67: "freezing rain", 71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains",
    80: "rain showers", 81: "rain showers", 82: "violent rain showers", 85: "snow showers", 86: "snow showers",
    95: "thunderstorms", 96: "thunderstorms with hail", 99: "thunderstorms with hail",
}

CalendarSource = Callable[[], Awaitable[list[dict]]]   # today: [{"start": "14:00", "summary": "..."}]; raises if unreadable

CALENDAR_ELSEWHERE = ("Calendar: connected, but not shown here. If the answer depends on his schedule, call "
                      "calendar_events; never guess, and never say he's free or his day is clear without it.")


class _Cache:
    def __init__(self) -> None:
        self.value = None
        self.at = 0.0

    def fresh(self, ttl: float) -> bool:
        return self.value is not None and time.time() - self.at < ttl

    def set(self, value) -> None:
        self.value, self.at = value, time.time()


class SituationalContext:
    def __init__(self, cfg: Settings | None = None, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.cfg = cfg or default_settings
        self.tz = ZoneInfo(self.cfg.timezone)
        self._transport = transport
        self._weather = _Cache()
        self._calendar_source: CalendarSource | None = None
        self._calendar_brief: Callable[[], str] | None = None
        self.calendar_problem = ""          # why the last read failed, in words

    def set_calendar_source(self, source: CalendarSource | None, brief: Callable[[], str] | None = None) -> None:
        """source: today's events. brief: the coming days as text for the brain. Neither may be slow."""
        self._calendar_source, self._calendar_brief = source, brief

    # ------------------------------------------------------------------ pieces
    def now(self) -> datetime:
        return datetime.now(self.tz)

    async def fetch_weather(self, force: bool = False) -> dict | None:
        """Current conditions + today's high/low. Returns None if offline."""
        if not force and self._weather.fresh(WEATHER_TTL):
            return self._weather.value
        params = {
            "latitude": self.cfg.latitude, "longitude": self.cfg.longitude,
            "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m,relative_humidity_2m",
            "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code",
            "temperature_unit": "fahrenheit", "wind_speed_unit": "mph", "timezone": self.cfg.timezone,
            "forecast_days": 3,
        }
        try:
            async with httpx.AsyncClient(timeout=6.0, transport=self._transport) as c:
                r = await c.get("https://api.open-meteo.com/v1/forecast", params=params)
                r.raise_for_status()
                data = r.json()
        except (httpx.HTTPError, ValueError) as e:
            log.info("weather unavailable: %s", e)
            return self._weather.value  # stale is better than nothing
        cur, daily = data.get("current", {}), data.get("daily", {})
        days = []
        for i, date in enumerate(daily.get("time", [])):
            days.append({
                "date": date,
                "high": round(daily["temperature_2m_max"][i]),
                "low": round(daily["temperature_2m_min"][i]),
                "rain_chance": daily.get("precipitation_probability_max", [None] * 3)[i],
                "conditions": WMO.get(daily.get("weather_code", [0] * 3)[i], "mixed"),
            })
        weather = {
            "temp": round(cur.get("temperature_2m", 0)),
            "feels_like": round(cur.get("apparent_temperature", 0)),
            "humidity": cur.get("relative_humidity_2m"),
            "wind_mph": round(cur.get("wind_speed_10m", 0)),
            "conditions": WMO.get(cur.get("weather_code", 0), "mixed"),
            "days": days,
        }
        self._weather.set(weather)
        return weather

    async def fetch_calendar(self) -> list[dict] | None:
        """Today's events; None = not connected or unreadable (then calendar_problem says why)."""
        self.calendar_problem = ""
        if self._calendar_source is None:
            return None
        try:
            return await self._calendar_source()
        except Exception as e:  # sign-in expired, offline, ...
            self.calendar_problem = str(e) or type(e).__name__
            return None

    # ------------------------------------------------------------------ text
    @staticmethod
    def weather_sentence(w: dict | None) -> str:
        if not w:
            return "Weather: unavailable right now."
        today = (w.get("days") or [{}])[0]
        s = f"Weather: {w['temp']}°F and {w['conditions']} (feels like {w['feels_like']}°F)"
        if today:
            s += f"; today high {today.get('high')}°F, low {today.get('low')}°F"
            if today.get("rain_chance") is not None:
                s += f", {today['rain_chance']}% chance of rain"
        days = w.get("days") or []
        if len(days) > 1:   # tomorrow too, so "what about tomorrow?" needs no tool call
            t = days[1]
            s += f". Tomorrow: {t.get('conditions')}, high {t.get('high')}°F, low {t.get('low')}°F"
            if t.get("rain_chance") is not None:
                s += f", {t['rain_chance']}% chance of rain"
        return s + "."

    @staticmethod
    def calendar_sentence(events: list[dict] | None, problem: str = "") -> str:
        if problem:
            note = f"Calendar: couldn't be fully read ({problem}). Say so; never say his day is clear."
            return note + (" " + SituationalContext.calendar_sentence(events) if events else "")
        if events is None:
            return "Calendar: not connected."
        if not events:
            return "Calendar: nothing scheduled today."
        items = [f"{e.get('start', '?')} {e.get('summary', 'event')}" for e in events[:8]]
        return "Today's calendar: " + "; ".join(items) + "."

    async def _calendar_text(self, wanted: bool) -> str:
        if self._calendar_source is None:
            return self.calendar_sentence(None)
        if not wanted:
            return CALENDAR_ELSEWHERE
        if self._calendar_brief:
            return self._calendar_brief()
        events = await self.fetch_calendar()
        return self.calendar_sentence(events, self.calendar_problem)

    async def build(self, calendar: bool = True) -> str:
        """The context block added to the system prompt on every turn. calendar=False leaves his events out:
        only turns that can't reach Groq get them."""
        now = self.now()
        weather = await self.fetch_weather()
        return "\n".join([
            "# Current situation",
            f"Time: {now.strftime('%-I:%M %p')} ({self.cfg.timezone})",
            f"Date: {now.strftime('%A, %B %-d, %Y')}",
            f"Location: {self.cfg.location}",
            self.weather_sentence(weather),
            await self._calendar_text(calendar),
        ])
