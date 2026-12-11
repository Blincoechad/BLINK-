"""Situational context: time/date/location/weather/calendar injected every turn."""
import httpx

from blink.context import SituationalContext

METEO = {
    "current": {"temperature_2m": 78.4, "apparent_temperature": 81.0, "weather_code": 2, "wind_speed_10m": 6,
                "relative_humidity_2m": 60},
    "daily": {"time": ["2026-12-11", "2026-12-12", "2026-12-13"], "temperature_2m_max": [82, 80, 79],
              "temperature_2m_min": [65, 64, 63], "precipitation_probability_max": [10, 40, 0],
              "weather_code": [2, 61, 0]},
}


def meteo_transport(counter=None):
    def handler(req):
        if counter is not None:
            counter.append(1)
        return httpx.Response(200, json=METEO)
    return httpx.MockTransport(handler)


async def test_context_block_contains_everything(cfg):
    ctx = SituationalContext(cfg, transport=meteo_transport())

    async def cal():
        return [{"start": "2:00 PM", "summary": "Web Dev class"}]

    ctx.set_calendar_source(cal)
    block = await ctx.build()
    assert "Lakeland, FL" in block
    assert "Time:" in block and "Date:" in block
    assert "78°F and partly cloudy" in block
    assert "2:00 PM Web Dev class" in block


async def test_weather_cached_for_30_minutes(cfg):
    calls = []
    ctx = SituationalContext(cfg, transport=meteo_transport(calls))
    await ctx.fetch_weather()
    await ctx.fetch_weather()
    assert len(calls) == 1


async def test_offline_weather_degrades(cfg):
    def boom(req):
        raise httpx.ConnectError("offline")
    ctx = SituationalContext(cfg, transport=httpx.MockTransport(boom))
    block = await ctx.build()
    assert "Weather: unavailable" in block
    assert "Calendar: not connected" in block
