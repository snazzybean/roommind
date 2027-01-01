"""A device that does not take commands: what the coordinator compares and shows."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from .conftest import _create_coordinator, _make_store_mock, make_mock_states_get
from .test_ghost_heating_guard import _room_for_guard

EID = "climate.living_room"
CLOCK = "custom_components.roommind.coordinator.time.monotonic"


def _coordinator(hass, entry, settings: dict | None = None):
    room = _room_for_guard(setpoint_mode="proportional")
    store = _make_store_mock({room["area_id"]: room})
    store.get_settings.return_value = {"outdoor_temp_sensor": "sensor.outdoor_temp", **(settings or {})}
    hass.data = {"roommind": {"store": store}}
    # Stays off whatever it is told, as a TRV that no command reaches
    device = ("off", {"hvac_modes": ["off", "heat"], "current_temperature": 19.5, "temperature": 7})
    hass.states.get = MagicMock(
        side_effect=make_mock_states_get(temp="19.5", outdoor_temp="5.0", schedule_state="on", extra={EID: device})
    )
    hass.services.async_call = AsyncMock()
    return _create_coordinator(hass, entry), room["area_id"]


async def _cycles(coordinator, area_id, *times):
    for now in times:
        with patch(CLOCK, return_value=now):
            data = await coordinator._async_update_data()
    return data["rooms"][area_id]["unresponsive_devices"]


@pytest.mark.asyncio
async def test_a_device_that_stays_off_while_asked_to_heat_is_reported(hass, mock_config_entry):
    coordinator, area_id = _coordinator(hass, mock_config_entry)
    assert await _cycles(coordinator, area_id, 1_000.0, 1_030.0) == []
    shown = await _cycles(coordinator, area_id, 1_700.0)
    assert [d["entity_id"] for d in shown] == [EID]


@pytest.mark.asyncio
async def test_nothing_is_reported_while_roommind_does_not_control(hass, mock_config_entry):
    coordinator, area_id = _coordinator(hass, mock_config_entry, {"climate_control_active": False})
    assert await _cycles(coordinator, area_id, 1_000.0, 1_030.0, 1_700.0) == []
