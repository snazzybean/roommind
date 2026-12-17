"""Netatmo: HVAC mode "heat" is a boost, a bare setpoint is manual heating (#562)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.util import dt as dt_util

from custom_components.roommind.const import MODE_HEATING, MODE_IDLE, TargetTemps
from custom_components.roommind.control.mpc_controller import (
    MPCController,
    async_climate_command,
    async_idle_device,
    heat_mode_is_boost,
)
from custom_components.roommind.control.thermal_model import RoomModelManager

from .conftest import build_hass, make_room

TRV = "climate.living_trv"
_NOW = "custom_components.roommind.control.mpc_controller._now"
_REGISTRY = "homeassistant.helpers.entity_registry.async_get"


def _registry(platform: str):
    reg = MagicMock()
    reg.async_get = MagicMock(return_value=SimpleNamespace(platform=platform))
    return reg


def _netatmo_valve(hass, *, manual_state="auto"):
    """A Netatmo valve as HA's integration drives it: heat = boost 30 °C, a setpoint = manual."""
    dev = MagicMock()
    dev.state = "auto"
    dev.attributes = {
        "hvac_modes": ["auto", "heat"],
        "preset_modes": ["away", "boost", "frost_guard", "schedule"],
        "preset_mode": "schedule",
        "temperature": 17.0,
        "min_temp": 7.0,
        "max_temp": 30.0,
        "target_temp_step": 0.5,
        "hvac_action": "idle",
    }
    dev.last_reported = dt_util.utcnow()
    hass.states.get = MagicMock(return_value=dev)

    async def _apply(domain, service, data, **kwargs):
        if service == "set_hvac_mode" and data["hvac_mode"] == "heat":
            dev.state = "heat"
            dev.attributes = {**dev.attributes, "preset_mode": "boost", "temperature": 30.0}
        if service == "set_temperature":
            dev.state = manual_state
            dev.attributes = {**dev.attributes, "preset_mode": "manual", "temperature": data["temperature"]}

    hass.services.async_call = AsyncMock(side_effect=_apply)
    return dev


def _ctrl(hass, **room):
    return MPCController(
        hass,
        make_room(**room),
        model_manager=RoomModelManager(),
        outdoor_temp=0.0,
        settings={},
        has_external_sensor=True,
    )


def _calls(hass, service):
    return [c.args[2] for c in hass.services.async_call.call_args_list if c.args[1] == service]


@pytest.mark.asyncio
@pytest.mark.parametrize("manual_state", ["auto", "heat"])
async def test_a_heating_netatmo_valve_gets_setpoints_only(manual_state):
    """Polled the manual mode reads "auto", pushed by the webhook "heat": no boost either way."""
    hass = build_hass()
    dev = _netatmo_valve(hass, manual_state=manual_state)
    ctrl = _ctrl(hass)
    clock = {"t": 1000.0}
    with patch(_REGISTRY, return_value=_registry("netatmo")), patch(_NOW, side_effect=lambda: clock["t"]):
        for i in range(20):  # 10 min of 30-s cycles, power drifting
            await ctrl.async_apply(
                MODE_HEATING, TargetTemps(heat=20.0, cool=None), power_fraction=0.3 + 0.02 * i, current_temp=19.4
            )
            clock["t"] += 30
    assert _calls(hass, "set_hvac_mode") == []
    setpoints = _calls(hass, "set_temperature")
    assert all("hvac_mode" not in d for d in setpoints)
    # once at the start, once after the dwell: the dwell holds although the valve never shows "heat"
    assert len(setpoints) == 2
    assert dev.attributes["preset_mode"] == "manual"


@pytest.mark.asyncio
async def test_other_devices_still_get_the_heat_mode():
    hass = build_hass()
    _netatmo_valve(hass)
    ctrl = _ctrl(hass)
    with patch(_REGISTRY, return_value=_registry("mqtt")):
        await ctrl.async_apply(MODE_HEATING, TargetTemps(heat=20.0, cool=None), power_fraction=0.5, current_temp=19.4)
    assert [d["hvac_mode"] for d in _calls(hass, "set_hvac_mode")] == ["heat"]
    assert all(d.get("hvac_mode") == "heat" for d in _calls(hass, "set_temperature"))


@pytest.mark.asyncio
async def test_a_netatmo_valve_idles_on_a_setpoint_after_the_run():
    hass = build_hass()
    _netatmo_valve(hass)
    ctrl = _ctrl(hass)
    with patch(_REGISTRY, return_value=_registry("netatmo")):
        await ctrl.async_apply(MODE_HEATING, TargetTemps(heat=20.0, cool=None), power_fraction=1.0, current_temp=19.0)
        await ctrl.async_apply(MODE_IDLE, TargetTemps(heat=20.0, cool=None), power_fraction=0.0, current_temp=20.2)
    assert _calls(hass, "set_hvac_mode") == []
    # no "off" in its modes: the idle setpoint is its minimum
    assert _calls(hass, "set_temperature")[-1]["temperature"] == 7.0


@pytest.mark.asyncio
async def test_setback_on_a_netatmo_valve_keeps_the_heat_side_without_the_mode():
    hass = build_hass()
    _netatmo_valve(hass)
    device = {"entity_id": TRV, "type": "trv", "role": "auto", "idle_action": "setback", "setback_offset": 2.0}
    with patch(_REGISTRY, return_value=_registry("netatmo")):
        assert await async_idle_device(hass, TRV, [device], targets=TargetTemps(heat=21.0, cool=None))
    assert _calls(hass, "set_hvac_mode") == []
    assert _calls(hass, "set_temperature") == [{"entity_id": TRV, "temperature": 19.0}]


@pytest.mark.asyncio
async def test_a_manager_command_drops_the_heat_mode():
    """Valve protection switches to heat first, then sets its boost: only the setpoint goes out."""
    hass = build_hass()
    _netatmo_valve(hass)
    with patch(_REGISTRY, return_value=_registry("netatmo")):
        assert await async_climate_command(hass, TRV, "set_hvac_mode", {"hvac_mode": "heat"})
        assert await async_climate_command(hass, TRV, "set_temperature", {"temperature": 29.5, "hvac_mode": "heat"})
        assert await async_climate_command(hass, TRV, "set_hvac_mode", {"hvac_mode": "off"})
    assert _calls(hass, "set_temperature") == [{"entity_id": TRV, "temperature": 29.5}]
    assert _calls(hass, "set_hvac_mode") == [{"entity_id": TRV, "hvac_mode": "off"}]


def test_no_registry_means_no_boost_platform():
    with patch(_REGISTRY, side_effect=KeyError("entity_registry")):
        assert not heat_mode_is_boost(MagicMock(), TRV)
    reg = MagicMock()
    reg.async_get = MagicMock(return_value=None)
    with patch(_REGISTRY, return_value=reg):
        assert not heat_mode_is_boost(MagicMock(), TRV)
