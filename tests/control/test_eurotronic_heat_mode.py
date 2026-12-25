"""Eurotronic Spirit/Comet Zigbee: "heat" is a boost, "auto" plain heating (#687), max_temp is HA's default (#688)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.roommind.const import MODE_HEATING, MODE_IDLE, TargetTemps
from custom_components.roommind.control.mpc_controller import (
    MPCController,
    async_climate_command,
    async_idle_device,
    boost_cap_ha,
    device_max_ha,
    heat_mode_is_boost,
)
from custom_components.roommind.control.thermal_model import RoomModelManager

from .conftest import build_hass, make_room

TRV = "climate.living_trv"
DECONZ = ("deconz", {"model": "SPZB0001", "model_id": None})
Z2M = ("mqtt", {"model": "Spirit Zigbee wireless heater thermostat", "model_id": "SPZB0001"})


@pytest.fixture
def registries():
    """Put the valve on a device of the given integration and model."""
    entry = SimpleNamespace(platform="deconz", device_id="dev")
    device = SimpleNamespace(model="SPZB0001", model_id=None)
    with (
        patch("homeassistant.helpers.entity_registry.async_get") as ent,
        patch("homeassistant.helpers.device_registry.async_get") as dev,
    ):
        ent.return_value.async_get = MagicMock(return_value=entry)
        dev.return_value.async_get = MagicMock(return_value=device)

        def use(platform: str, ids: dict) -> None:
            entry.platform = platform
            device.model, device.model_id = ids["model"], ids["model_id"]

        yield use


def _valve(hass, *, state="off", modes=("off", "auto", "heat"), max_temp=35.0, temperature=7.0):
    """The valve as deCONZ drives it: "heat" boosts, a mode sent with a setpoint is ignored."""
    dev = MagicMock()
    dev.entity_id = TRV
    dev.state = state
    dev.attributes = {
        "hvac_modes": list(modes),
        "temperature": temperature,
        "min_temp": 7.0,
        "max_temp": max_temp,
        "hvac_action": "idle",
    }
    hass.states.get = MagicMock(return_value=dev)

    async def _apply(domain, service, data, **kwargs):
        if service == "set_hvac_mode":
            dev.state = data["hvac_mode"]
            if dev.state == "heat":
                dev.attributes = {**dev.attributes, "temperature": 30.0}
        elif data["temperature"] <= 30:
            dev.attributes = {**dev.attributes, "temperature": data["temperature"]}

    hass.services.async_call = AsyncMock(side_effect=_apply)
    return dev


def _calls(hass, service):
    return [c.args[2] for c in hass.services.async_call.call_args_list if c.args[1] == service]


def _ctrl(hass):
    return MPCController(
        hass,
        make_room(),
        model_manager=RoomModelManager(),
        outdoor_temp=0.0,
        settings={},
        has_external_sensor=True,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("ids", [DECONZ, Z2M], ids=["deconz", "z2m"])
async def test_a_run_switches_it_to_auto_once_with_a_setpoint_it_takes(registries, ids):
    registries(*ids)
    hass = build_hass()
    dev = _valve(hass)
    ctrl = _ctrl(hass)
    for _ in range(5):
        await ctrl.async_apply(MODE_HEATING, TargetTemps(heat=21.0, cool=None), power_fraction=1.0, current_temp=18.0)
    assert [d["hvac_mode"] for d in _calls(hass, "set_hvac_mode")] == ["auto"]
    assert dev.state == "auto"
    assert dev.attributes["temperature"] == 27.0
    await ctrl.async_apply(MODE_IDLE, TargetTemps(heat=21.0, cool=None), power_fraction=0.0, current_temp=21.5)
    assert dev.state == "off"


@pytest.mark.asyncio
@pytest.mark.parametrize("modes", [("off", "auto", "heat"), ("off", "auto")], ids=["reported", "heat hidden"])
async def test_setback_holds_it_in_auto(registries, modes):
    hass = build_hass()
    dev = _valve(hass, state="auto", modes=modes, temperature=27.0)
    device = {"entity_id": TRV, "type": "trv", "role": "auto", "idle_action": "setback", "setback_offset": 2.0}
    assert await async_idle_device(hass, TRV, [device], targets=TargetTemps(heat=21.0, cool=None))
    assert _calls(hass, "set_hvac_mode") == []
    assert _calls(hass, "set_temperature") == [{"entity_id": TRV, "temperature": 19.0}]
    assert dev.state == "auto"


@pytest.mark.asyncio
async def test_valve_protection_opens_it_in_auto(registries):
    hass = build_hass()
    _valve(hass)
    assert await async_climate_command(hass, TRV, "set_hvac_mode", {"hvac_mode": "heat"})
    assert _calls(hass, "set_hvac_mode") == [{"entity_id": TRV, "hvac_mode": "auto"}]


@pytest.mark.parametrize(
    ("model", "modes", "boost"),
    [
        ("SPZB0001", ["off", "auto", "heat"], True),
        ("COZB0001", ["off", "auto", "heat"], True),
        ("CoZB_dha", ["off", "auto", "heat"], True),
        ("SPZB0001", ["off", "heat"], False),  # ZHA: "heat" is plain heating
        ("TRVZB", ["off", "auto", "heat"], False),  # "auto" is its own schedule
    ],
)
def test_which_devices_boost_on_heat(registries, model, modes, boost):
    registries("mqtt", {"model": "x", "model_id": model})
    hass = build_hass()
    _valve(hass, modes=modes)
    assert heat_mode_is_boost(hass, TRV) is boost


@pytest.mark.parametrize(
    ("model", "reported", "expected"), [("SPZB0001", 35.0, 28.0), ("SPZB0001", 30.0, 30.0), ("TRVZB", 35.0, 35.0)]
)
def test_only_a_default_max_temp_is_replaced(registries, model, reported, expected):
    registries("deconz", {"model": model, "model_id": None})
    hass = build_hass()
    state = _valve(hass, max_temp=reported)
    assert device_max_ha(hass, state) == expected
    assert boost_cap_ha(hass, state) < expected


def test_limit_in_fahrenheit(registries):
    hass = build_hass()
    hass.config.units.temperature_unit = "°F"
    assert device_max_ha(hass, _valve(hass, max_temp=95.0)) == pytest.approx(82.4)
    assert device_max_ha(hass, _valve(hass, max_temp=86.0)) == 86.0


def test_a_device_missing_in_the_registry_keeps_what_it_reports():
    hass = build_hass()
    state = _valve(hass)
    entry = SimpleNamespace(platform="deconz", device_id="dev")
    with (
        patch("homeassistant.helpers.entity_registry.async_get") as ent,
        patch("homeassistant.helpers.device_registry.async_get", side_effect=KeyError),
    ):
        ent.return_value.async_get = MagicMock(return_value=entry)
        assert device_max_ha(hass, state) == 35.0
        assert not heat_mode_is_boost(hass, TRV)
