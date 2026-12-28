"""Cloud AC commands stay put while ThinQ still shows the previous status."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from custom_components.roommind.const import CLOUD_AC_COMMAND_HOLD_SECONDS, MODE_HEATING, MODE_IDLE, TargetTemps
from custom_components.roommind.control.mpc_controller import (
    MPCController,
    async_idle_device,
    clear_command_cache,
)
from custom_components.roommind.control.thermal_model import RoomModelManager

from .conftest import build_hass, make_room

AC = "climate.air_conditioner"


def _state(mode, temperature=None):
    state = MagicMock()
    state.state = mode
    state.attributes = {
        "hvac_modes": ["off", "heat", "cool", "fan_only"],
        "min_temp": 16.0,
        "max_temp": 30.0,
        "temperature": temperature,
        "fan_mode": "auto",
    }
    return state


def _ctrl(hass):
    return MPCController(
        hass,
        make_room(thermostats=[], acs=[AC], climate_mode="heat_only"),
        model_manager=RoomModelManager(),
        outdoor_temp=5.0,
        settings={},
        has_external_sensor=True,
    )


def _calls(hass):
    return [
        (call[0][1], call[0][2].get("hvac_mode"), call[0][2].get("temperature"))
        for call in hass.services.async_call.call_args_list
    ]


def _registry(platform):
    entry = MagicMock()
    entry.platform = platform
    registry = MagicMock()
    registry.async_get.return_value = entry
    return patch("homeassistant.helpers.entity_registry.async_get", return_value=registry)


@pytest.fixture(autouse=True)
def _fresh_cache():
    clear_command_cache()
    yield
    clear_command_cache()


async def _heat(hass, ctrl):
    hass.services.async_call.reset_mock()
    await ctrl.async_apply(MODE_HEATING, TargetTemps(heat=21.0, cool=24.0), power_fraction=1.0, current_temp=18.0)
    return _calls(hass)


@pytest.mark.asyncio
async def test_same_heat_command_is_not_resent_while_thinq_still_shows_off(mono_clock):
    """A successful heat command stays put while the cloud still reports the previous off."""
    hass = build_hass()
    hass.states.get = MagicMock(return_value=_state("off"))
    ctrl = _ctrl(hass)

    with _registry("lg_thinq"):
        first = await _heat(hass, ctrl)
        second = await _heat(hass, ctrl)

    assert ("set_hvac_mode", "heat", None) in first
    assert second == []


@pytest.mark.asyncio
async def test_heat_command_is_retried_after_the_cloud_hold(mono_clock):
    """Once the hold ends and the unit still shows off, the command goes out again."""
    hass = build_hass()
    hass.states.get = MagicMock(return_value=_state("off"))
    ctrl = _ctrl(hass)

    with _registry("lg_thinq"):
        await _heat(hass, ctrl)
        mono_clock["now"] += CLOUD_AC_COMMAND_HOLD_SECONDS
        retry = await _heat(hass, ctrl)

    assert ("set_hvac_mode", "heat", None) in retry


@pytest.mark.asyncio
async def test_setpoint_waits_until_thinq_reports_the_new_mode(mono_clock):
    """set_temperature while the unit still shows off would power it on a second time."""
    hass = build_hass()
    hass.states.get = MagicMock(return_value=_state("off"))
    ctrl = _ctrl(hass)

    with _registry("lg_thinq"):
        sent = await _heat(hass, ctrl)

    assert [service for service, _, _ in sent] == ["set_hvac_mode"]


@pytest.mark.asyncio
async def test_off_is_not_resent_while_thinq_still_shows_heat(mono_clock):
    hass = build_hass()
    hass.states.get = MagicMock(return_value=_state("heat", 24.5))

    devices = [{"entity_id": AC, "type": "ac", "role": "auto", "idle_action": "off", "idle_fan_mode": ""}]
    with _registry("lg_thinq"):
        await async_idle_device(hass, AC, devices, area_id="obyvak")
        hass.services.async_call.reset_mock()
        await async_idle_device(hass, AC, devices, area_id="obyvak")

    assert hass.services.async_call.call_args_list == []


@pytest.mark.asyncio
async def test_local_ac_still_retries_when_live_state_disagrees(mono_clock):
    """The hold is only for cloud status lag. A local unit that still shows off is commanded again."""
    hass = build_hass()
    hass.states.get = MagicMock(return_value=_state("off"))
    ctrl = _ctrl(hass)

    with _registry("demo"):
        await _heat(hass, ctrl)
        second = await _heat(hass, ctrl)

    assert ("set_hvac_mode", "heat", None) in second


@pytest.mark.asyncio
async def test_idle_off_hold_does_not_block_a_later_heat_start(mono_clock):
    hass = build_hass()
    current = {"state": _state("heat", 24.5)}
    hass.states.get = MagicMock(side_effect=lambda _eid: current["state"])
    ctrl = _ctrl(hass)

    with _registry("lg_thinq"):
        await ctrl.async_apply(MODE_IDLE, TargetTemps(heat=21.0, cool=24.0), power_fraction=0.0, current_temp=22.0)
        current["state"] = _state("off")
        started = await _heat(hass, ctrl)

    assert ("set_hvac_mode", "heat", None) in started


@pytest.mark.asyncio
async def test_ac_idle_off_does_not_send_min_temp():
    """When idle is "turn off", the AC stops. Its idle temperature is the setback action."""
    hass = build_hass()
    hass.states.get = MagicMock(return_value=_state("heat", 24.5))
    devices = [{"entity_id": AC, "type": "ac", "role": "auto", "idle_action": "off", "idle_fan_mode": ""}]

    await async_idle_device(hass, AC, devices, area_id="obyvak")

    calls = [call[0][1] for call in hass.services.async_call.call_args_list]
    assert calls == ["set_hvac_mode"]
