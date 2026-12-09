"""EKF training while every device of a room is unavailable (#229).

HA drops service calls to unavailable entities, so nothing RoomMind commands reaches
such a device; a TRV with an empty battery keeps its valve where it was. The commanded
mode says nothing about the heat that enters the room then, and the step is skipped.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.roommind.const import MODE_HEATING, MODE_IDLE

from .conftest import _create_coordinator, _make_store_mock, make_mock_states_get
from .test_ghost_heating_guard import _room_for_guard, _run_and_capture_train_kwargs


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


@pytest.mark.asyncio
async def test_battery_problems_go_into_the_room_state_and_the_notify_state_is_saved(hass, mock_config_entry):
    """The coordinator hands every processed room its battery problems (#229)."""
    room = _room_for_guard(setpoint_mode="proportional")
    store = _make_store_mock({room["area_id"]: room})
    store.get_settings.return_value = {"battery_notify_enabled": True}
    hass.data = {"roommind": {"store": store}}
    states = make_mock_states_get(
        temp="20.0",
        outdoor_temp="5.0",
        extra={"climate.living_room": ("heat", {"hvac_action": "idle", "battery": 8, "friendly_name": "TRV"})},
    )
    hass.states.get = MagicMock(side_effect=states)
    hass.services.async_call = AsyncMock()

    with patch("custom_components.roommind.managers.battery_manager.async_send_mold_notification") as send:
        coordinator = _create_coordinator(hass, mock_config_entry)
        data = await coordinator._async_update_data()
    issues = data["rooms"][room["area_id"]]["battery"]
    assert issues == [{"entity_id": "climate.living_room", "name": "TRV", "state": "low", "level": 8}]
    send.assert_called_once()
    assert any("battery_notify_state" in c.args[0] for c in store.async_save_settings.await_args_list)


@pytest.mark.asyncio
async def test_a_failing_battery_check_leaves_the_rooms_without_problems(hass, mock_config_entry):
    room = _room_for_guard(setpoint_mode="proportional")
    store = _make_store_mock({room["area_id"]: room})
    hass.data = {"roommind": {"store": store}}
    hass.states.get = MagicMock(side_effect=_states("heat"))
    hass.services.async_call = AsyncMock()
    coordinator = _create_coordinator(hass, mock_config_entry)
    with patch.object(coordinator._batteries, "async_update", side_effect=RuntimeError):
        data = await coordinator._async_update_data()
    assert data["rooms"][room["area_id"]]["battery"] == []
