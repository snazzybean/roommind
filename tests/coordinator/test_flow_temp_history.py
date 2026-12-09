"""The boiler flow temperature goes into the history of rooms on the radiators, display only (#251)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.roommind.const import HISTORY_WRITE_CYCLES
from custom_components.roommind.coordinator import RoomMindCoordinator

from .conftest import _create_coordinator, _make_store_mock, make_mock_states_get
from .test_ghost_heating_guard import _room_for_guard

FLOW = "sensor.boiler_flow"
AC_ONLY = [{"entity_id": "climate.living_room", "type": "ac", "role": "auto"}]


async def _recorded(hass, entry, *, flow_state: str | None, room: dict, sensor: str = FLOW, unit=None):
    store = _make_store_mock({room["area_id"]: room})
    store.get_settings.return_value = {"flow_temp_sensor": sensor}
    hass.data = {"roommind": {"store": store}}
    extra = {
        "climate.living_room": (
            "heat",
            {"hvac_action": "heating", "current_temperature": 19.5, "temperature": 21.0},
        ),
    }
    if flow_state is not None:
        extra[FLOW] = (flow_state, {"unit_of_measurement": unit or "°C"})
    hass.states.get = MagicMock(
        side_effect=make_mock_states_get(temp="19.5", schedule_state="on", outdoor_temp="5.0", extra=extra)
    )
    hass.services.async_call = AsyncMock()
    coordinator = _create_coordinator(hass, entry)
    history = MagicMock()
    coordinator._history_store = history
    coordinator._history_write_count = HISTORY_WRITE_CYCLES - 1
    await coordinator._async_update_data()
    records = [c for c in hass.async_add_executor_job.call_args_list if c[0] and c[0][0] is history.record]
    assert len(records) == 1
    return records[0][0][2]


@pytest.mark.asyncio
async def test_a_radiator_room_records_the_flow_temperature(hass, mock_config_entry):
    data = await _recorded(hass, mock_config_entry, flow_state="52.3", room=_room_for_guard())
    assert data["flow_temp"] == 52.3


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("flow_state", "sensor"),
    [("unavailable", FLOW), ("unknown", FLOW), (None, FLOW), ("52.3", "")],
)
async def test_no_reading_or_no_sensor_records_nothing(hass, mock_config_entry, flow_state, sensor):
    data = await _recorded(hass, mock_config_entry, flow_state=flow_state, room=_room_for_guard(), sensor=sensor)
    assert data["flow_temp"] is None


@pytest.mark.asyncio
async def test_an_ac_only_room_gets_no_flow_temperature(hass, mock_config_entry):
    data = await _recorded(hass, mock_config_entry, flow_state="52.3", room=_room_for_guard(devices=AC_ONLY))
    assert data["flow_temp"] is None


def test_only_rooms_with_a_trv_and_not_outdoor_show_the_flow():
    trv = {"entity_id": "climate.a", "type": "trv"}
    ac = {"entity_id": "climate.b", "type": "ac"}
    assert RoomMindCoordinator._shows_flow_temp({"devices": [trv]})
    assert RoomMindCoordinator._shows_flow_temp({"devices": [trv, ac]})
    assert not RoomMindCoordinator._shows_flow_temp({"devices": [ac]})
    assert not RoomMindCoordinator._shows_flow_temp({"devices": []})
    assert not RoomMindCoordinator._shows_flow_temp({"devices": [trv], "is_outdoor": True})


def test_the_flow_reading_is_converted_from_fahrenheit(hass, mock_config_entry):
    hass.data = {"roommind": {"store": _make_store_mock({})}}
    coordinator = _create_coordinator(hass, mock_config_entry)
    hass.states.get = MagicMock(side_effect=make_mock_states_get(extra={FLOW: ("122", {"unit_of_measurement": "°F"})}))
    assert coordinator._read_flow_temp({"flow_temp_sensor": FLOW}) == 50.0
