"""A setback device that is still ``unknown`` after a start is not switched off."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import MagicMock

import pytest
from homeassistant.util import dt as dt_util

from custom_components.roommind.const import SETBACK_UNKNOWN_GRACE_SECONDS, TargetTemps
from custom_components.roommind.control.mpc_controller import async_idle_device

from .conftest import build_hass

EID = "climate.trv"
COMFORT = TargetTemps(heat=21.0, cool=None)
DEVICES = [{"entity_id": EID, "type": "trv", "role": "auto", "idle_action": "setback", "idle_fan_mode": ""}]


def _hass(age: float):
    hass = build_hass()
    state = MagicMock()
    state.state = "unknown"
    state.attributes = {"hvac_modes": ["off", "heat"], "min_temp": 4.0, "max_temp": 40.0, "temperature": None}
    state.last_changed = state.last_reported = dt_util.utcnow() - timedelta(seconds=age)
    hass.states.get = MagicMock(return_value=state)
    return hass, state


def _sent(hass):
    return [
        (c.args[1], c.args[2].get("temperature", c.args[2].get("hvac_mode")))
        for c in hass.services.async_call.call_args_list
    ]


@pytest.mark.asyncio
async def test_setback_waits_for_the_first_state():
    hass, state = _hass(age=36)
    assert not await async_idle_device(hass, EID, DEVICES, targets=COMFORT)
    assert _sent(hass) == []

    state.state = "heat"
    state.attributes["temperature"] = 22.5
    assert await async_idle_device(hass, EID, DEVICES, targets=COMFORT)
    assert _sent(hass) == [("set_temperature", 19.0)]


@pytest.mark.asyncio
async def test_device_that_stays_unknown_is_switched_off():
    """An IR device never reports a state; it must not run on after a restart."""
    hass, _ = _hass(age=SETBACK_UNKNOWN_GRACE_SECONDS + 1)
    assert not await async_idle_device(hass, EID, DEVICES, targets=COMFORT)
    assert _sent(hass)[-1] == ("set_hvac_mode", "off")


@pytest.mark.asyncio
async def test_explicit_shutdown_does_not_wait():
    hass, _ = _hass(age=36)
    await async_idle_device(hass, EID, DEVICES, targets=COMFORT, force_off=True)
    assert _sent(hass)[-1] == ("set_hvac_mode", "off")


@pytest.mark.asyncio
@pytest.mark.parametrize("why", [{"window_open": True}, {"release_setback": frozenset({"heat"})}])
async def test_open_window_or_compressor_group_does_not_wait(why):
    hass, _ = _hass(age=36)
    await async_idle_device(hass, EID, DEVICES, targets=COMFORT, **why)
    assert _sent(hass)[-1] == ("set_hvac_mode", "off")


@pytest.mark.asyncio
async def test_off_is_sent_once_an_unavailable_device_is_back_without_a_mode():
    """Home Assistant drops a call to an unavailable device without an error."""
    hass, state = _hass(age=SETBACK_UNKNOWN_GRACE_SECONDS + 1)
    state.state = "unavailable"
    await async_idle_device(hass, EID, DEVICES, targets=COMFORT)
    assert _sent(hass) == []

    state.state = "unknown"
    await async_idle_device(hass, EID, DEVICES, targets=COMFORT)
    assert _sent(hass)[-1] == ("set_hvac_mode", "off")


@pytest.mark.asyncio
async def test_a_released_mode_the_device_does_not_have_changes_nothing():
    hass, _ = _hass(age=36)
    await async_idle_device(hass, EID, DEVICES, targets=COMFORT, release_setback=frozenset({"cool"}))
    assert _sent(hass) == []


@pytest.mark.asyncio
async def test_fan_only_is_sent_once_an_unavailable_device_is_back_without_a_mode():
    hass, state = _hass(age=36)
    state.attributes["hvac_modes"] = ["off", "cool", "fan_only"]
    devices = [{**DEVICES[0], "type": "ac", "idle_action": "fan_only"}]
    state.state = "unavailable"
    await async_idle_device(hass, EID, devices, targets=COMFORT)
    assert _sent(hass) == []

    state.state = "unknown"
    await async_idle_device(hass, EID, devices, targets=COMFORT)
    assert _sent(hass) == [("set_hvac_mode", "fan_only")]
