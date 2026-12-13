"""A range device that keeps a sent low/high rounded is not sent the same values every cycle (#544)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from homeassistant.const import UnitOfTemperature

from custom_components.roommind.const import TargetTemps
from custom_components.roommind.control.mpc_controller import MPCController, clear_command_cache
from custom_components.roommind.control.thermal_model import RoomModelManager
from custom_components.roommind.coordinator import RoomMindCoordinator
from custom_components.roommind.managers.device_setpoint_tracker import DeviceSetpointTracker

from .conftest import build_hass, make_room

EID = "climate.ecobee"


class _Ecobee:
    """HomeKit Ecobee in heat_cool: shows its range in whole °F, or exactly what it got (``rounding=None``)."""

    def __init__(self, hass, tracker, *, rounding=round, low=68.0, high=78.0):
        self.state = MagicMock()
        self.state.state = "heat_cool"
        self.state.attributes = {
            "hvac_modes": ["off", "heat", "cool", "heat_cool"],
            "min_temp": 45.0,
            "max_temp": 92.0,
            "temperature": None,
            "target_temp_low": low,
            "target_temp_high": high,
        }
        self.sent: list[dict] = []

        async def _call(domain, service, data, **kwargs):
            tracker.note_command(data["entity_id"], service, data)
            if service == "set_temperature":
                self.sent.append(data)
                for key in ("target_temp_low", "target_temp_high"):
                    if key in data:
                        value = data[key]
                        self.state.attributes[key] = float(rounding(value)) if rounding else value

        hass.services.async_call.side_effect = _call
        hass.states.get = MagicMock(return_value=self.state)


async def _cycles(hass, tracker, clock, n, *, unit=UnitOfTemperature.FAHRENHEIT, heat=21.0, cool=24.5):
    hass.config.units.temperature_unit = unit
    for _ in range(n):
        clock["t"] += 30
        state = hass.states.get(EID)
        tolerances = RoomMindCoordinator._setpoint_tolerances(SimpleNamespace(hass=hass), state)
        tracker.observe(EID, state.state, state.attributes, *tolerances)
        ctrl = MPCController(
            hass,
            make_room(thermostats=[], acs=[EID], temperature_sensor=""),
            model_manager=RoomModelManager(),
            outdoor_temp=0.0,
            settings={},
            has_external_sensor=False,
            device_setpoints=tracker,
        )
        await ctrl.async_apply("heating", TargetTemps(heat=heat, cool=cool))


def _tracker():
    clock = {"t": 1000.0}
    return DeviceSetpointTracker(lambda: clock["t"]), clock


@pytest.mark.asyncio
async def test_managed_range_device_showing_whole_fahrenheit_gets_its_band_once():
    """21.0/24.5 °C go out as 69.8/76.1 °F, the Ecobee shows 70/76: no second send (#544, 120/h in the sim)."""
    clear_command_cache()
    hass = build_hass()
    tracker, clock = _tracker()
    device = _Ecobee(hass, tracker)

    await _cycles(hass, tracker, clock, 6)

    assert len(device.sent) == 1
    assert device.sent[0]["target_temp_low"] == pytest.approx(69.8)
    assert device.sent[0]["target_temp_high"] == pytest.approx(76.1)


@pytest.mark.asyncio
async def test_range_turned_on_the_device_is_sent_again():
    """The rounding only explains the device's own value: a dial turn afterwards is undone as before."""
    clear_command_cache()
    hass = build_hass()
    tracker, clock = _tracker()
    device = _Ecobee(hass, tracker)
    await _cycles(hass, tracker, clock, 3)

    device.state.attributes["target_temp_low"] = 72.0
    await _cycles(hass, tracker, clock, 1)

    assert len(device.sent) == 2
    assert device.sent[1]["target_temp_low"] == pytest.approx(69.8)


@pytest.mark.asyncio
async def test_new_band_is_sent_although_the_old_one_was_kept_rounded():
    clear_command_cache()
    hass = build_hass()
    tracker, clock = _tracker()
    device = _Ecobee(hass, tracker)
    await _cycles(hass, tracker, clock, 3)

    await _cycles(hass, tracker, clock, 3, heat=19.0)

    assert len(device.sent) == 2
    assert device.sent[1]["target_temp_low"] == pytest.approx(66.2)


@pytest.mark.asyncio
async def test_celsius_range_device_showing_what_it_got_is_unchanged():
    clear_command_cache()
    hass = build_hass()
    tracker, clock = _tracker()
    device = _Ecobee(hass, tracker, rounding=None, low=19.0, high=26.0)
    device.state.attributes.update({"min_temp": 7.0, "max_temp": 33.0})

    await _cycles(hass, tracker, clock, 4, unit=UnitOfTemperature.CELSIUS)

    assert [(d["target_temp_low"], d["target_temp_high"]) for d in device.sent] == [(21.0, 24.5)]


@pytest.mark.asyncio
async def test_half_step_device_showing_halves_gets_a_new_half_degree():
    """A device that does show 70.5 is not taken for rounding: 70.5 after 70.0 still goes out."""
    clear_command_cache()
    hass = build_hass()
    tracker, clock = _tracker()
    device = _Ecobee(hass, tracker, rounding=lambda v: round(v * 2) / 2)
    device.state.attributes["target_temp_step"] = 0.5

    await _cycles(hass, tracker, clock, 3, heat=21.1)
    await _cycles(hass, tracker, clock, 3, heat=21.4)

    assert [d["target_temp_low"] for d in device.sent] == [70.0, 70.5]
