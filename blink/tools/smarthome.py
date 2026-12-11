"""
Smart home (optional) via the Home Assistant REST API (Home Assistant is free software).

Set HA_URL (e.g. http://homeassistant.local:8123) and HA_TOKEN (Profile → Security →
Long-lived access tokens) in .env. Without them every tool answers
"smart home isn't set up yet" instead of failing.

Devices are found by friendly name ("desk lamp", "living room lights"), so no entity ids
need memorising.
"""
from __future__ import annotations

import difflib

import httpx

from blink.config import settings
from blink.tools.registry import tool

NOT_SET_UP = {"error": "Home Assistant not configured",
              "spoken": "Smart home isn't set up yet, sir. Add HA_URL and HA_TOKEN to the .env file."}


async def _request(method: str, path: str, json: dict | None = None):
    headers = {"Authorization": f"Bearer {settings.ha_token}", "Content-Type": "application/json"}
    async with httpx.AsyncClient(timeout=8, headers=headers) as c:
        r = await c.request(method, settings.ha_url + path, json=json)
        r.raise_for_status()
        return r.json() if r.content else {}


async def find_entity(name: str, domains: tuple[str, ...]) -> dict | None:
    """Best match for a spoken device name among entities in the given domains."""
    states = await _request("GET", "/api/states")
    candidates = {}
    for s in states:
        domain = s["entity_id"].split(".")[0]
        if domain in domains:
            friendly = s.get("attributes", {}).get("friendly_name", s["entity_id"]).lower()
            candidates[friendly] = s
            candidates[s["entity_id"].lower()] = s
    want = name.lower().strip()
    if want in candidates:
        return candidates[want]
    contains = [k for k in candidates if want in k]
    if contains:
        return candidates[sorted(contains, key=len)[0]]
    close = difflib.get_close_matches(want, list(candidates), n=1, cutoff=0.5)
    return candidates[close[0]] if close else None


async def _guard(fn):
    if not settings.has_home_assistant:
        return dict(NOT_SET_UP)
    try:
        return await fn()
    except httpx.HTTPError as e:
        return {"error": f"Home Assistant didn't answer: {e}"}


@tool("lights", "Turn a light on or off, or dim it (brightness 0-100).",
      {"name": {"type": "string", "description": "e.g. 'desk lamp', 'living room'"},
       "on": {"type": "boolean"}, "brightness": {"type": "integer", "minimum": 0, "maximum": 100}},
      required=["name"], category="home")
async def lights(name: str, on: bool = True, brightness: int | None = None):
    async def go():
        ent = await find_entity(name, ("light", "switch"))
        if not ent:
            return {"error": f"no light called {name}"}
        domain = ent["entity_id"].split(".")[0]
        if not on or brightness == 0:
            await _request("POST", f"/api/services/{domain}/turn_off", {"entity_id": ent["entity_id"]})
            return {"off": ent["entity_id"]}
        data = {"entity_id": ent["entity_id"]}
        if brightness is not None and domain == "light":
            data["brightness_pct"] = max(1, min(100, int(brightness)))
        await _request("POST", f"/api/services/{domain}/turn_on", data)
        return {"on": ent["entity_id"], "brightness": brightness}
    return await _guard(go)


@tool("smart_plug", "Turn a smart plug / switch on or off.", {"name": {"type": "string"}, "on": {"type": "boolean"}},
      required=["name", "on"], category="home")
async def smart_plug(name: str, on: bool):
    async def go():
        ent = await find_entity(name, ("switch", "input_boolean", "fan"))
        if not ent:
            return {"error": f"no plug called {name}"}
        domain = ent["entity_id"].split(".")[0]
        await _request("POST", f"/api/services/{domain}/turn_{'on' if on else 'off'}", {"entity_id": ent["entity_id"]})
        return {"entity": ent["entity_id"], "on": on}
    return await _guard(go)


@tool("thermostat", "Read the thermostat, or set its target temperature (°F) / mode (heat, cool, auto, off).",
      {"temperature": {"type": "number"}, "mode": {"type": "string", "enum": ["heat", "cool", "heat_cool", "auto", "off"]},
       "name": {"type": "string"}}, category="home")
async def thermostat(temperature: float | None = None, mode: str | None = None, name: str = "thermostat"):
    async def go():
        ent = await find_entity(name, ("climate",))
        if not ent:
            states = [s for s in await _request("GET", "/api/states") if s["entity_id"].startswith("climate.")]
            ent = states[0] if states else None
        if not ent:
            return {"error": "no thermostat found"}
        eid = ent["entity_id"]
        if mode:
            await _request("POST", "/api/services/climate/set_hvac_mode", {"entity_id": eid, "hvac_mode": mode})
        if temperature is not None:
            await _request("POST", "/api/services/climate/set_temperature", {"entity_id": eid, "temperature": temperature})
        attrs = ent.get("attributes", {})
        return {"entity": eid, "mode": mode or ent.get("state"), "current": attrs.get("current_temperature"),
                "target": temperature if temperature is not None else attrs.get("temperature")}
    return await _guard(go)
