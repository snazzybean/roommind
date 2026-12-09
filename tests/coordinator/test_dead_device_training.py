"""EKF training while every device of a room is unavailable (#229).

HA drops service calls to unavailable entities, so nothing RoomMind commands reaches
such a device; a TRV with an empty battery keeps its valve where it was. The commanded
mode says nothing about the heat that enters the room then, and the step is skipped.
"""

from __future__ import annotations

import pytest

from custom_components.roommind.const import MODE_HEATING, MODE_IDLE

from .test_ghost_heating_guard import _room_for_guard, _run_and_capture_train_kwargs
from .conftest import make_mock_states_get


def _states(device_state: str, temp: str = "19.5", second: tuple | None = None):
    extra: dict = {"climate.living_room": (device_state, {"hvac_action": "heating", "current_temperature": 19.5})}
    if device_state == "unavailable":
        extra["climate.living_room"] = ("unavailable", {})
    if second is not None:
        extra["climate.living_room_2"] = second
    return make_mock_states_get(temp=temp, humidity="55.0", schedule_state="on", outdoor_temp="5.0", extra=extra)


def _two_trv_room() -> dict:
    room = _room_for_guard(setpoint_mode="proportional")
    room["devices"] = [
        {**room["devices"][0]},
        {**room["devices"][0], "entity_id": "climate.living_room_2"},
    ]
    room["thermostats"] = ["climate.living_room", "climate.living_room_2"]
    return room


@pytest.mark.asyncio
async def test_commanded_heating_with_the_only_device_unavailable_is_not_trained(hass, mock_config_entry):
    kwargs = await _run_and_capture_train_kwargs(
        hass, mock_config_entry, _states("unavailable"), room=_room_for_guard(setpoint_mode="proportional")
    )
    assert kwargs is not None
    assert kwargs["ekf_mode"] is None


@pytest.mark.asyncio
async def test_idle_with_the_only_device_unavailable_is_not_trained(hass, mock_config_entry):
    kwargs = await _run_and_capture_train_kwargs(
        hass, mock_config_entry, _states("unavailable", temp="22.5"), room=_room_for_guard(setpoint_mode="proportional")
    )
    assert kwargs is not None
    assert kwargs["ekf_mode"] is None


@pytest.mark.asyncio
async def test_one_reachable_device_keeps_the_training(hass, mock_config_entry):
    second = ("heat", {"hvac_action": "heating", "current_temperature": 19.5, "temperature": 30})
    kwargs = await _run_and_capture_train_kwargs(
        hass, mock_config_entry, _states("unavailable", second=second), room=_two_trv_room()
    )
    assert kwargs is not None
    assert kwargs["ekf_mode"] == MODE_HEATING


@pytest.mark.asyncio
async def test_a_device_in_unknown_still_trains(hass, mock_config_entry):
    """`unknown` entities are available and take commands (IR units without feedback)."""
    kwargs = await _run_and_capture_train_kwargs(
        hass, mock_config_entry, _states("unknown"), room=_room_for_guard(setpoint_mode="proportional")
    )
    assert kwargs is not None
    assert kwargs["ekf_mode"] in (MODE_HEATING, MODE_IDLE)
    assert kwargs["ekf_mode"] is not None
