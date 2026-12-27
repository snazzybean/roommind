"""Idle setpoints on a device that only takes a target range (HA rejects a single ``temperature``)."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from homeassistant.components.climate import ClimateEntityFeature
from homeassistant.util import dt as dt_util

from custom_components.roommind.const import TargetTemps
from custom_components.roommind.control.mpc_controller import async_idle_device

from .conftest import build_hass

EID = "climate.wall"
HEAT = TargetTemps(heat=21.0, cool=None)
RANGE = ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
SINGLE = ClimateEntityFeature.TARGET_TEMPERATURE


def _hass(mode="heat", low=22.5, high=40.0, features=RANGE, **attrs):
    hass = build_hass()
    state = MagicMock()
    state.state = mode
    state.attributes = {
        "hvac_modes": ["off", "heat"],
        "min_temp": 4.0,
        "max_temp": 40.0,
        "supported_features": int(features),
        "target_temp_low": low,
        "target_temp_high": high,
        **attrs,
    }
    state.last_reported = dt_util.utcnow()
    hass.states.get = MagicMock(return_value=state)
    return hass, state


def _device(action="setback", kind="trv"):
    return [{"entity_id": EID, "type": kind, "role": "auto", "idle_action": action, "idle_fan_mode": ""}]


def _sent(hass):
    return [(c.args[1], {k: v for k, v in c.args[2].items() if k != "entity_id"}) for c in _calls(hass)]


def _calls(hass):
    return hass.services.async_call.call_args_list


@pytest.mark.asyncio
@pytest.mark.parametrize(("action", "low"), [("setback", 19.0), ("low", 4.0)])
async def test_heating_idle_goes_to_the_low_end(action, low):
    hass, state = _hass()
    await async_idle_device(hass, EID, _device(action), targets=HEAT)
    assert _sent(hass) == [("set_temperature", {"target_temp_low": low, "target_temp_high": 40.0})]

    # Once the device shows it, nothing is sent again
    state.attributes["target_temp_low"] = low
    hass.services.async_call.reset_mock()
    await async_idle_device(hass, EID, _device(action), targets=HEAT)
    assert _sent(hass) == []


@pytest.mark.asyncio
async def test_setback_is_not_repeated_before_the_device_shows_it():
    hass, _ = _hass()
    for _ in range(2):
        assert await async_idle_device(hass, EID, _device(), targets=HEAT)
    assert len(_sent(hass)) == 1


@pytest.mark.asyncio
async def test_cooling_setback_goes_to_the_high_end():
    hass, _ = _hass("cool", low=18.0, high=22.0, hvac_modes=["off", "cool"])
    assert await async_idle_device(hass, EID, _device(kind="ac"), targets=TargetTemps(heat=None, cool=24.0))
    assert _sent(hass) == [("set_temperature", {"target_temp_low": 18.0, "target_temp_high": 26.0})]


@pytest.mark.asyncio
async def test_other_end_never_inverts_the_range():
    hass, _ = _hass(low=17.0, high=18.0)
    assert await async_idle_device(hass, EID, _device(), targets=HEAT)
    assert _sent(hass) == [("set_temperature", {"target_temp_low": 19.0, "target_temp_high": 19.0})]


@pytest.mark.asyncio
async def test_setpoint_before_off_goes_to_the_low_end():
    hass, _ = _hass()
    await async_idle_device(hass, EID, _device("off"), targets=HEAT)
    assert _sent(hass) == [
        ("set_temperature", {"target_temp_low": 4.0, "target_temp_high": 40.0}),
        ("set_hvac_mode", {"hvac_mode": "off"}),
    ]


@pytest.mark.asyncio
async def test_device_that_also_takes_a_single_target_is_unchanged():
    hass, _ = _hass(features=RANGE | SINGLE)
    await async_idle_device(hass, EID, _device(), targets=HEAT)
    assert _sent(hass) == [("set_temperature", {"temperature": 19.0})]
