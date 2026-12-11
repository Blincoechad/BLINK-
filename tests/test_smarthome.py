"""Home Assistant tools against a fake HA API."""
import pytest

from blink.tools import smarthome
from blink.tools.registry import load_all_tools

REG = load_all_tools()

STATES = [
    {"entity_id": "light.desk_lamp", "state": "off", "attributes": {"friendly_name": "Desk Lamp"}},
    {"entity_id": "light.living_room", "state": "on", "attributes": {"friendly_name": "Living Room Lights"}},
    {"entity_id": "switch.coffee_maker", "state": "off", "attributes": {"friendly_name": "Coffee Maker"}},
    {"entity_id": "climate.hallway", "state": "cool",
     "attributes": {"friendly_name": "Hallway Thermostat", "current_temperature": 76, "temperature": 74}},
]


@pytest.fixture
def ha(monkeypatch):
    calls = []

    async def fake(method, path, json=None):
        calls.append((method, path, json))
        return STATES if path == "/api/states" else []
    monkeypatch.setattr(smarthome, "_request", fake)
    monkeypatch.setattr(smarthome.settings, "ha_url", "http://ha.local:8123")
    monkeypatch.setattr(smarthome.settings, "ha_token", "t")
    return calls


async def test_dim_light_by_friendly_name(ha):
    out = await REG.execute("lights", {"name": "desk lamp", "brightness": 40})
    assert out.ok
    assert ha[-1] == ("POST", "/api/services/light/turn_on", {"entity_id": "light.desk_lamp", "brightness_pct": 40})


async def test_light_off_fuzzy(ha):
    await REG.execute("lights", {"name": "living room", "on": False})
    assert ha[-1] == ("POST", "/api/services/light/turn_off", {"entity_id": "light.living_room"})


async def test_plug(ha):
    await REG.execute("smart_plug", {"name": "coffee maker", "on": True})
    assert ha[-1][1] == "/api/services/switch/turn_on"


async def test_thermostat_set(ha):
    out = await REG.execute("thermostat", {"temperature": 72})
    assert ha[-1] == ("POST", "/api/services/climate/set_temperature", {"entity_id": "climate.hallway", "temperature": 72})
    assert '"current": 76' in out.content


async def test_unknown_device(ha):
    out = await REG.execute("lights", {"name": "garage disco ball"})
    assert not out.ok
