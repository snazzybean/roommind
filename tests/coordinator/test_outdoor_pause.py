"""Live `outdoor_pause`: why a room below its target stands still on a warm day (#269)."""

from __future__ import annotations

import time
from unittest.mock import AsyncMock

import pytest

from custom_components.roommind.const import MODE_HEATING

from .conftest import SAMPLE_ROOM, _create_coordinator, _make_store_mock, make_mock_states_get

AREA = "living_room_abc12345"


async def _live(hass, mock_config_entry, room=None, settings=None, **states):
    store = _make_store_mock({AREA: room or SAMPLE_ROOM}, settings=settings)
    hass.data = {"roommind": {"store": store}}
    hass.states.get = make_mock_states_get(**{"temp": "19.0", "outdoor_temp": "24.0", **states})
    hass.services.async_call = AsyncMock()
    coordinator = _create_coordinator(hass, mock_config_entry)
    data = await coordinator._async_update_data()
    return data["rooms"][AREA]


@pytest.mark.asyncio
async def test_a_room_held_back_by_the_outdoor_limit_says_so(hass, mock_config_entry):
    live = await _live(hass, mock_config_entry)
    assert live["mode"] != MODE_HEATING
    assert live["outdoor_pause"] == {"mode": MODE_HEATING, "outdoor": 24.0, "limit": 22.0}


@pytest.mark.asyncio
async def test_the_limit_comes_from_the_settings(hass, mock_config_entry):
    live = await _live(hass, mock_config_entry, settings={"outdoor_heating_max": 25.0})
    assert live["mode"] == MODE_HEATING
    assert live["outdoor_pause"] is None
    live = await _live(hass, mock_config_entry, settings={"outdoor_heating_max": 20.0})
    assert live["outdoor_pause"]["limit"] == 20.0


@pytest.mark.asyncio
async def test_no_pause_under_override(hass, mock_config_entry):
    room = {
        **SAMPLE_ROOM,
        "override_heat": 22.0,
        "override_cool": 25.0,
        "override_until": time.time() + 3600,
        "override_type": "boost",
    }
    live = await _live(hass, mock_config_entry, room=room)
    assert live["mode"] == MODE_HEATING
    assert live["outdoor_pause"] is None


@pytest.mark.asyncio
async def test_no_pause_with_the_window_open(hass, mock_config_entry):
    room = {**SAMPLE_ROOM, "window_sensors": ["binary_sensor.window1"], "window_open_delay": 0}
    live = await _live(hass, mock_config_entry, room=room, window_sensors={"binary_sensor.window1": "on"})
    assert live["window_open"] is True
    assert live["outdoor_pause"] is None


@pytest.mark.asyncio
async def test_no_pause_while_the_room_is_not_controlled(hass, mock_config_entry):
    live = await _live(hass, mock_config_entry, room={**SAMPLE_ROOM, "climate_control_enabled": False})
    assert live["outdoor_pause"] is None


@pytest.mark.asyncio
async def test_the_hint_does_not_flicker_at_the_edge(hass, mock_config_entry):
    """Room 0.05 K below its target: no hint on its own, but it stays once shown, and the state is forgotten when it goes."""
    store = _make_store_mock({AREA: SAMPLE_ROOM})
    hass.data = {"roommind": {"store": store}}
    hass.services.async_call = AsyncMock()
    coordinator = _create_coordinator(hass, mock_config_entry)

    async def cycle(temp):
        hass.states.get = make_mock_states_get(temp=temp, outdoor_temp="24.0")
        return (await coordinator._async_update_data())["rooms"][AREA]["outdoor_pause"]

    assert await cycle("20.95") is None
    assert await cycle("20.5") is not None
    assert await cycle("20.95") is not None
    assert await cycle("21.0") is None
    assert await cycle("20.95") is None
