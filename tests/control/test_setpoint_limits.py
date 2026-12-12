"""Heating boost setpoints must stay strictly below a device's max_temp (#396)."""

from __future__ import annotations

import math
from unittest.mock import MagicMock

import pytest
from homeassistant.const import UnitOfTemperature

from custom_components.roommind.const import TargetTemps
from custom_components.roommind.control.mpc_controller import (
    MODE_HEATING,
    MPCController,
    _last_commands,
    below_max_temp,
)
from custom_components.roommind.control.thermal_model import RoomModelManager
from custom_components.roommind.managers.heat_source_orchestrator import DeviceCommand, HeatSourcePlan

from .conftest import build_hass, make_room


def _state(max_temp, *, min_temp=1.0, step=1.0, modes=("heat", "fan_only", "off")):
    state = MagicMock()
    state.state = "off"
    state.attributes = {
        "hvac_modes": list(modes),
        "min_temp": min_temp,
        "max_temp": max_temp,
        "target_temp_step": step,
        "temperature": 20.0,
    }
    return state


def _controller(hass, room):
    return MPCController(
        hass,
        room,
        model_manager=RoomModelManager(),
        outdoor_temp=0.0,
        settings={},
        has_external_sensor=True,
    )


def _sent(hass, eid):
    return [
        c[0][2]["temperature"]
        for c in hass.services.async_call.call_args_list
        if c[0][1] == "set_temperature" and c[0][2]["entity_id"] == eid
    ]


@pytest.mark.asyncio
async def test_trv_boost_stays_below_max_temp_by_one_step():
    """A device at max_temp=37 / step 1 gets 36, not the rejected 37.0 (#396)."""
    _last_commands.clear()
    hass = build_hass()
    hass.states.get = MagicMock(return_value=_state(37.0))
    ctrl = _controller(hass, make_room(thermostats=["climate.purifier"]))

    await ctrl.async_apply(
        MODE_HEATING,
        TargetTemps(heat=21.0, cool=None),
        power_fraction=1.0,
        current_temp=15.0,
        heating_boost_target=37.0,
    )

    assert _sent(hass, "climate.purifier") == [36.0]


@pytest.mark.asyncio
async def test_boost_cap_uses_half_degree_without_step_attribute():
    _last_commands.clear()
    hass = build_hass()
    state = _state(37.0)
    del state.attributes["target_temp_step"]
    state.attributes["temperature"] = 20.5  # shows tenths
    hass.states.get = MagicMock(return_value=state)
    ctrl = _controller(hass, make_room(thermostats=["climate.purifier"]))

    await ctrl.async_apply(
        MODE_HEATING,
        TargetTemps(heat=21.0, cool=None),
        power_fraction=1.0,
        current_temp=15.0,
        heating_boost_target=37.0,
    )

    assert _sent(hass, "climate.purifier") == [36.5]


@pytest.mark.asyncio
async def test_target_at_max_temp_gets_the_boost_cap():
    """Exactly max_temp can be rejected (#396, #544): a target there gets the cap, the device's highest value."""
    _last_commands.clear()
    hass = build_hass()
    hass.states.get = MagicMock(return_value=_state(30.0))
    ctrl = _controller(hass, make_room(thermostats=["climate.trv"]))

    await ctrl.async_apply(
        MODE_HEATING,
        TargetTemps(heat=30.0, cool=None),
        power_fraction=1.0,
        current_temp=25.0,
        heating_boost_target=30.0,
    )

    assert _sent(hass, "climate.trv") == [29.0]


@pytest.mark.asyncio
async def test_ac_boost_stays_below_max_temp():
    _last_commands.clear()
    hass = build_hass()
    hass.states.get = MagicMock(return_value=_state(30.0, min_temp=16.0, modes=("heat", "cool", "off")))
    ctrl = _controller(hass, make_room(thermostats=[], acs=["climate.ac"]))

    await ctrl.async_apply(
        MODE_HEATING,
        TargetTemps(heat=21.0, cool=None),
        power_fraction=1.0,
        current_temp=15.0,
        ac_heating_boost_target=30.0,
    )

    assert _sent(hass, "climate.ac") == [29.0]


@pytest.mark.asyncio
async def test_orchestrated_secondary_thermostat_boost_stays_below_max_temp():
    """Dyson-like heater as secondary source behind an AC (#396)."""
    _last_commands.clear()
    hass = build_hass()
    states = {
        "climate.purifier": _state(37.0),
        "climate.ac": _state(30.0, min_temp=16.0, modes=("heat", "cool", "off")),
    }
    hass.states.get = MagicMock(side_effect=states.get)
    room = make_room(thermostats=["climate.purifier"], acs=["climate.ac"])
    ctrl = _controller(hass, room)
    plan = HeatSourcePlan(
        commands=[
            DeviceCommand("climate.ac", "primary", "ac", True, 1.0, "primary heating"),
            DeviceCommand("climate.purifier", "secondary", "thermostat", True, 1.0, "gap too large"),
        ],
        active_sources="both",
        reason="large gap",
    )

    await ctrl.async_apply(
        MODE_HEATING,
        TargetTemps(heat=21.0, cool=None),
        power_fraction=1.0,
        current_temp=15.0,
        heating_boost_target=37.0,
        ac_heating_boost_target=30.0,
        heat_source_plan=plan,
    )

    assert _sent(hass, "climate.purifier") == [36.0]
    assert _sent(hass, "climate.ac") == [29.0]


@pytest.mark.asyncio
async def test_direct_device_target_at_max_temp_gets_the_boost_cap():
    """Direct mode sends the real room target, but never exactly max_temp (#544)."""
    _last_commands.clear()
    hass = build_hass()
    hass.states.get = MagicMock(return_value=_state(30.0))
    room = make_room(thermostats=["climate.heater"])
    room["devices"][0]["setpoint_mode"] = "direct"
    ctrl = _controller(hass, room)

    await ctrl.async_apply(
        MODE_HEATING,
        TargetTemps(heat=30.0, cool=None),
        power_fraction=1.0,
        current_temp=25.0,
        heating_boost_target=30.0,
    )

    assert _sent(hass, "climate.heater") == [29.0]


@pytest.mark.asyncio
async def test_boost_cap_fahrenheit_uses_ha_units():
    """max_temp / step are in °F; the cap is applied in HA units."""
    _last_commands.clear()
    hass = build_hass()
    hass.config.units.temperature_unit = UnitOfTemperature.FAHRENHEIT
    hass.states.get = MagicMock(return_value=_state(98.6, min_temp=34.0, step=1.0))
    ctrl = _controller(hass, make_room(thermostats=["climate.purifier"]))

    await ctrl.async_apply(
        MODE_HEATING,
        TargetTemps(heat=21.0, cool=None),
        power_fraction=1.0,
        current_temp=15.0,
        heating_boost_target=37.0,
    )

    assert _sent(hass, "climate.purifier") == [98.0]
    assert all(t < 98.6 for t in _sent(hass, "climate.purifier"))


@pytest.mark.asyncio
async def test_boost_cap_zero_step_falls_back_to_half_degree():
    _last_commands.clear()
    hass = build_hass()
    state = _state(37.0, step=0)
    state.attributes["temperature"] = 20.5  # shows tenths: keeps the 0.5 margin
    hass.states.get = MagicMock(return_value=state)
    ctrl = _controller(hass, make_room(thermostats=["climate.purifier"]))

    await ctrl.async_apply(
        MODE_HEATING,
        TargetTemps(heat=21.0, cool=None),
        power_fraction=1.0,
        current_temp=15.0,
        heating_boost_target=37.0,
    )

    assert _sent(hass, "climate.purifier") == [36.5]


def test_boost_cap_ignores_unparsable_limits():
    hass = build_hass()
    hass.states.get = MagicMock(return_value=_state("n/a"))
    ctrl = _controller(hass, make_room(thermostats=["climate.trv"]))

    assert ctrl._boost_setpoint_ha("climate.trv", 30.0, 21.0) == 30.0


@pytest.mark.asyncio
async def test_boost_cap_fahrenheit_without_step_survives_whole_degree_snap():
    """Without target_temp_step the cap is 0.5 °C (0.9 °F) and the whole-degree °F snap (#416) stays below max_temp."""
    _last_commands.clear()
    hass = build_hass()
    hass.config.units.temperature_unit = UnitOfTemperature.FAHRENHEIT
    state = _state(86.0, min_temp=34.0)
    del state.attributes["target_temp_step"]
    hass.states.get = MagicMock(return_value=state)
    ctrl = _controller(hass, make_room(thermostats=["climate.purifier"]))

    await ctrl.async_apply(
        MODE_HEATING,
        TargetTemps(heat=21.0, cool=None),
        power_fraction=1.0,
        current_temp=15.0,
        heating_boost_target=30.0,
    )

    sent = _sent(hass, "climate.purifier")
    assert sent
    assert sent[0] == 85.0


def _device_showing_whole_degrees(hass, state, rounding):
    """Make the device read back every setpoint rounded to whole degrees, like an integration with PRECISION_WHOLE."""

    async def _call(domain, service, data, **kwargs):
        if service == "set_temperature":
            state.attributes["temperature"] = float(rounding(data["temperature"]))

    hass.services.async_call.side_effect = _call


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rounding", "label"),
    [
        (lambda v: math.floor(v + 0.5), "half up"),
        (math.floor, "down"),
        (round, "banker"),
        (lambda v: v, "tenths, sitting on a whole value"),
    ],
)
async def test_boost_cap_without_step_on_a_whole_degree_device_does_not_resend(rounding, label):
    """29.5 would read back as 30 (or 29) and mismatch every cycle; the cap must land on what the device shows (#396)."""
    _last_commands.clear()
    hass = build_hass()
    state = _state(30.0, step=None)
    del state.attributes["target_temp_step"]
    state.attributes["temperature"] = 21.0
    hass.states.get = MagicMock(return_value=state)
    _device_showing_whole_degrees(hass, state, rounding)
    sent = []
    for _ in range(10):
        ctrl = _controller(hass, make_room(thermostats=["climate.purifier"]))
        hass.services.async_call.reset_mock()
        await ctrl.async_apply(
            MODE_HEATING,
            TargetTemps(heat=21.0, cool=None),
            power_fraction=1.0,
            current_temp=15.0,
            heating_boost_target=30.0,
        )
        sent += _sent(hass, "climate.purifier")

    assert len(sent) == 1, f"{label}: {sent}"
    assert sent[0] < 30.0
    assert float(sent[0]).is_integer()


@pytest.mark.asyncio
async def test_boost_cap_without_step_on_a_tenth_device_keeps_the_half_degree_margin():
    _last_commands.clear()
    hass = build_hass()
    state = _state(30.0)
    del state.attributes["target_temp_step"]
    state.attributes["temperature"] = 21.5
    hass.states.get = MagicMock(return_value=state)

    ctrl = _controller(hass, make_room(thermostats=["climate.purifier"]))
    await ctrl.async_apply(
        MODE_HEATING,
        TargetTemps(heat=21.0, cool=None),
        power_fraction=1.0,
        current_temp=15.0,
        heating_boost_target=30.0,
    )

    assert _sent(hass, "climate.purifier") == [29.5]


@pytest.mark.asyncio
async def test_boost_cap_whole_ceiling_never_drops_below_the_room_target():
    hass = build_hass()
    state = _state(22.0, step=None)
    del state.attributes["target_temp_step"]
    state.attributes["temperature"] = 21.0
    hass.states.get = MagicMock(return_value=state)
    ctrl = _controller(hass, make_room(thermostats=["climate.purifier"]))

    assert ctrl._boost_setpoint_ha("climate.purifier", 22.0, 21.5) == 21.5


def _homekit_ecobee(hvac: str, *, low=None, high=None):
    """HomeKit thermostat in a °F house: 7.2..33.3 °C shows as 45..92 °F, off falls back to HA's 7..35 °C."""
    state = MagicMock()
    state.state = hvac
    state.attributes = {
        "hvac_modes": ["off", "heat", "cool", "heat_cool"],
        "min_temp": 45.0,
        "max_temp": 95.0 if hvac == "off" else 92.0,
        "temperature": None if low is not None else 79.0,
        "target_temp_low": low,
        "target_temp_high": high,
    }
    return state


@pytest.mark.asyncio
async def test_boost_planned_while_off_stays_below_max_temp_after_switching_on():
    """Off reports max 95 °F, heat 92 °F (33.33 °C > 33.3, rejected): the send gets the cap of the fresh state (#544)."""
    _last_commands.clear()
    hass = build_hass()
    hass.config.units.temperature_unit = UnitOfTemperature.FAHRENHEIT
    off, heat = _homekit_ecobee("off"), _homekit_ecobee("heat")

    def current(_eid):
        modes = [c[0][2].get("hvac_mode") for c in hass.services.async_call.call_args_list]
        return heat if "heat" in modes else off

    hass.states.get = MagicMock(side_effect=current)
    ctrl = _controller(hass, make_room(thermostats=[], acs=["climate.ecobee"]))

    await ctrl.async_apply(
        MODE_HEATING,
        TargetTemps(heat=21.0, cool=None),
        power_fraction=1.0,
        current_temp=15.0,
        ac_heating_boost_target=35.0,
    )

    assert _sent(hass, "climate.ecobee") == [91.0]


@pytest.mark.asyncio
async def test_value_between_cap_and_max_temp_is_kept():
    _last_commands.clear()
    hass = build_hass()
    state = _state(30.0)
    del state.attributes["target_temp_step"]
    state.attributes["temperature"] = 20.5  # shows tenths: cap 29.5
    hass.states.get = MagicMock(return_value=state)
    ctrl = _controller(hass, make_room(thermostats=["climate.trv"]))

    await ctrl._call("set_temperature", {"entity_id": "climate.trv", "temperature": 29.8})

    assert _sent(hass, "climate.trv") == [29.8]


@pytest.mark.asyncio
async def test_range_side_at_max_temp_gets_a_whole_degree_cap_and_is_not_resent():
    """A range device shows its setpoints in target_temp_low/high; their whole degrees set the cap (#544)."""
    _last_commands.clear()
    hass = build_hass()
    hass.config.units.temperature_unit = UnitOfTemperature.FAHRENHEIT
    hass.states.get = MagicMock(return_value=_homekit_ecobee("heat_cool", low=68.0, high=76.0))
    ctrl = _controller(hass, make_room(thermostats=[], acs=["climate.ecobee"]))
    data = {"entity_id": "climate.ecobee", "target_temp_low": 70.0, "target_temp_high": 92.0}

    await ctrl._call("set_temperature", data)
    sent = hass.services.async_call.call_args[0][2]
    assert (sent["target_temp_low"], sent["target_temp_high"]) == (70.0, 91.0)

    hass.states.get = MagicMock(return_value=_homekit_ecobee("heat_cool", low=70.0, high=91.0))
    hass.services.async_call.reset_mock()
    await ctrl._call("set_temperature", data)
    hass.services.async_call.assert_not_called()


def test_below_max_temp_leaves_data_alone_without_a_usable_max():
    hass = build_hass()
    data = {"entity_id": "climate.x", "temperature": 40.0}
    assert below_max_temp(hass, _state("n/a"), data) is data
    state = _state(30.0)
    del state.attributes["max_temp"]
    assert below_max_temp(hass, state, data) is data


def test_capped_high_side_does_not_invert_the_range():
    """Heating 29.8 on a range device with max 30 (tenths shown): high capped to 29.5 pulls low with it."""
    hass = build_hass()
    state = _state(30.0)
    del state.attributes["target_temp_step"]
    state.attributes.update({"temperature": None, "target_temp_low": 20.5, "target_temp_high": 30.0})
    data = {"entity_id": "climate.x", "target_temp_low": 29.8, "target_temp_high": 30.0}

    assert below_max_temp(hass, state, data) == {
        "entity_id": "climate.x",
        "target_temp_low": 29.5,
        "target_temp_high": 29.5,
    }
