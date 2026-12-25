"""Tests for RoomMind WebSocket API."""

from __future__ import annotations

import time
from datetime import UTC
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.roommind.const import DOMAIN, MASTER_OPTION_DEFAULTS
from custom_components.roommind.websocket_api import (
    _csv_to_points,
    _safe_float,
    websocket_covers_clear_override,
    websocket_delete_room,
    websocket_device_rooms,
    websocket_get_analytics,
    websocket_get_diagnostics,
    websocket_get_settings,
    websocket_heat_source_override_clear,
    websocket_heat_source_override_set,
    websocket_list_rooms,
    websocket_override_clear,
    websocket_override_set,
    websocket_save_room,
    websocket_save_settings,
    websocket_thermal_reset,
    websocket_thermal_reset_all,
    websocket_update_device,
)

# The HA @async_response decorator wraps async handlers into synchronous
# schedulers.  Access the original coroutine via ``__wrapped__`` so we can
# ``await`` them directly in tests without needing a running event-loop task
# factory on the mock hass object.
_list_rooms = websocket_list_rooms.__wrapped__
_save_room = websocket_save_room.__wrapped__
_delete_room = websocket_delete_room.__wrapped__.__wrapped__
_override_set = websocket_override_set.__wrapped__
_override_clear = websocket_override_clear.__wrapped__
_heat_source_override_set = websocket_heat_source_override_set.__wrapped__
_heat_source_override_clear = websocket_heat_source_override_clear.__wrapped__
_get_settings = websocket_get_settings.__wrapped__
_save_settings = websocket_save_settings.__wrapped__.__wrapped__
_thermal_reset = websocket_thermal_reset.__wrapped__.__wrapped__
_thermal_reset_all = websocket_thermal_reset_all.__wrapped__.__wrapped__
_get_analytics = websocket_get_analytics.__wrapped__
_get_diagnostics = websocket_get_diagnostics.__wrapped__.__wrapped__
_covers_clear_override = websocket_covers_clear_override.__wrapped__


@pytest.fixture
def connection():
    """Return a mocked WebSocket connection."""
    conn = MagicMock()
    conn.send_result = MagicMock()
    conn.send_error = MagicMock()
    return conn


@pytest.fixture(autouse=True)
def _empty_entity_registry():
    """The mocked hass has no registry: no entity is registered."""
    registry = MagicMock()
    registry.async_get.return_value = None
    with patch("custom_components.roommind.websocket_api.er.async_get", return_value=registry):
        yield


@pytest.fixture
def ws_hass(hass, store):
    """Return a hass instance with the store wired into hass.data."""
    hass.data[DOMAIN] = {"store": store}
    return hass


@pytest.mark.asyncio
async def test_list_rooms_empty(ws_hass, store, connection):
    """Listing rooms on a fresh store returns an empty dict."""
    await store.async_load()

    msg = {"id": 1, "type": "roommind/rooms/list"}
    with patch("custom_components.roommind.websocket_api.time.time", return_value=1_700_000_000.0):
        await _list_rooms(ws_hass, connection, msg)

    connection.send_result.assert_called_once_with(
        1,
        {
            "rooms": {},
            "rooms_without_area": [],
            "server_time": 1_700_000_000.0,
            "outdoor_temp": None,
            "shared_devices": [],
            "outdoor_humidity": None,
            "vacation_active": False,
            "vacation_temp": None,
            "vacation_until": None,
            "hidden_rooms": [],
            "room_order": [],
            "group_by_floor": False,
            "floor_order": [],
            "ha_floor_order": [],
            "control_mode": "mpc",
            "climate_control_active": True,
            "presence_enabled": False,
            "price_entity": "",
            "price_status": None,
            "outdoor_heating_max": 22,
            "presence_persons": [],
            "presence_away_action": "eco",
            "presence_clears_override": False,
            "presence_ends_override": False,
            "schedule_off_action": "eco",
            "anyone_home": True,
            "valve_protection_enabled": False,
            "coil_dry_enabled": False,
            "coil_dry_minutes": 20,
            "coil_dry_mode": "fan_only",
            "coil_dry_fan_mode": "low",
            "coil_dry_min_cooling_minutes": 10,
            "coil_dry_drain_minutes": 0,
            "compressor_groups": [],
            "mold_detection_enabled": False,
            "mold_prevention_enabled": False,
            "mold_prevention_intensity": "medium",
        },
    )


@pytest.mark.asyncio
async def test_save_room_creates_new(ws_hass, store, connection):
    """Saving a room with a new area_id creates the room with defaults."""
    await store.async_load()

    msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "living_room",
        "thermostats": ["climate.living_room_trv"],
        "temperature_sensor": "sensor.living_room_temp",
    }
    await _save_room(ws_hass, connection, msg)

    connection.send_result.assert_called_once()
    call_args = connection.send_result.call_args
    assert call_args[0][0] == 2
    room = call_args[0][1]["room"]
    assert room["area_id"] == "living_room"
    assert room["thermostats"] == ["climate.living_room_trv"]
    assert room["temperature_sensor"] == "sensor.living_room_temp"
    # Defaults for fields not provided
    assert room["acs"] == []
    assert room["climate_mode"] == "auto"
    assert room["schedules"] == []
    assert room["schedule_selector_entity"] == ""
    assert room["comfort_temp"] == 21.0
    assert room["eco_temp"] == 17.0


@pytest.mark.asyncio
async def test_save_room_updates_existing(ws_hass, store, connection):
    """Saving a room with an existing area_id updates only the provided fields."""
    await store.async_load()

    # First create a room
    create_msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "office",
        "thermostats": ["climate.office_trv"],
        "temperature_sensor": "sensor.office_temp",
        "climate_mode": "heat_only",
    }
    await _save_room(ws_hass, connection, create_msg)
    connection.send_result.reset_mock()

    # Now update it - only change thermostats
    update_msg = {
        "id": 3,
        "type": "roommind/rooms/save",
        "area_id": "office",
        "thermostats": ["climate.office_trv", "climate.office_trv_2"],
    }
    await _save_room(ws_hass, connection, update_msg)

    connection.send_result.assert_called_once()
    call_args = connection.send_result.call_args
    assert call_args[0][0] == 3
    room = call_args[0][1]["room"]
    assert room["area_id"] == "office"
    assert room["thermostats"] == ["climate.office_trv", "climate.office_trv_2"]
    # Fields not in update_msg should be preserved
    assert room["temperature_sensor"] == "sensor.office_temp"
    assert room["climate_mode"] == "heat_only"


@pytest.mark.asyncio
async def test_list_rooms_after_save(ws_hass, store, connection):
    """After saving a room, list_rooms includes it with live state."""
    await store.async_load()

    save_msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "kitchen",
        "thermostats": ["climate.kitchen_trv"],
        "temperature_sensor": "sensor.kitchen_temp",
    }
    await _save_room(ws_hass, connection, save_msg)
    connection.send_result.reset_mock()

    # Add coordinator mock before listing so live state can be merged
    mock_coordinator = MagicMock()
    mock_coordinator.rooms = {}  # No live data yet
    mock_coordinator.async_request_refresh = AsyncMock()
    ws_hass.data[DOMAIN]["coordinator"] = mock_coordinator

    list_msg = {"id": 3, "type": "roommind/rooms/list"}
    await _list_rooms(ws_hass, connection, list_msg)

    connection.send_result.assert_called_once()
    call_args = connection.send_result.call_args
    assert call_args[0][0] == 3
    rooms = call_args[0][1]["rooms"]
    assert len(rooms) == 1
    assert "kitchen" in rooms
    room = rooms["kitchen"]
    assert room["thermostats"] == ["climate.kitchen_trv"]
    assert "live" in room
    assert room["live"]["mode"] == "idle"


@pytest.mark.asyncio
async def test_list_rooms_learning_paused_when_outdoor_unavailable(ws_hass, store, connection):
    """list_rooms surfaces learning_paused_reason='outdoor_unavailable' when
    the coordinator has no effective outdoor temperature (see #301)."""
    await store.async_load()
    save_msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "kitchen",
        "thermostats": ["climate.kitchen_trv"],
        "temperature_sensor": "sensor.kitchen_temp",
    }
    await _save_room(ws_hass, connection, save_msg)
    connection.send_result.reset_mock()

    mock_coordinator = MagicMock()
    mock_coordinator.rooms = {}
    mock_coordinator.async_request_refresh = AsyncMock()
    mock_coordinator.outdoor_temp = None
    mock_coordinator.outdoor_temp_effective = None
    mock_coordinator.outdoor_humidity = None
    ws_hass.data[DOMAIN]["coordinator"] = mock_coordinator

    await _list_rooms(ws_hass, connection, {"id": 3, "type": "roommind/rooms/list"})

    rooms = connection.send_result.call_args[0][1]["rooms"]
    assert rooms["kitchen"]["live"]["learning_paused_reason"] == "outdoor_unavailable"


@pytest.mark.asyncio
async def test_list_rooms_learning_paused_none_when_outdoor_available(ws_hass, store, connection):
    """learning_paused_reason is None as long as the coordinator has any
    effective outdoor temperature (sensor or weather fallback)."""
    await store.async_load()
    save_msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "kitchen",
        "thermostats": ["climate.kitchen_trv"],
        "temperature_sensor": "sensor.kitchen_temp",
    }
    await _save_room(ws_hass, connection, save_msg)
    await store.async_save_settings({"boost_applied_at": {"kitchen": 300}})
    connection.send_result.reset_mock()

    mock_coordinator = MagicMock()
    mock_coordinator.rooms = {}
    mock_coordinator.async_request_refresh = AsyncMock()
    mock_coordinator.outdoor_temp = 5.0
    mock_coordinator.outdoor_temp_effective = 5.0
    mock_coordinator.outdoor_humidity = None
    ws_hass.data[DOMAIN]["coordinator"] = mock_coordinator

    await _list_rooms(ws_hass, connection, {"id": 3, "type": "roommind/rooms/list"})

    rooms = connection.send_result.call_args[0][1]["rooms"]
    assert rooms["kitchen"]["live"]["learning_paused_reason"] is None
    assert rooms["kitchen"]["live"]["boost_applied_at"] == 300


@pytest.mark.asyncio
async def test_list_rooms_learning_paused_respects_learning_disabled(ws_hass, store, connection):
    """Rooms in ``learning_disabled_rooms`` do not get a paused reason — they
    are intentionally not learning regardless of outdoor availability."""
    await store.async_load()
    await store.async_save_settings({"learning_disabled_rooms": ["kitchen"]})
    save_msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "kitchen",
        "thermostats": ["climate.kitchen_trv"],
        "temperature_sensor": "sensor.kitchen_temp",
    }
    await _save_room(ws_hass, connection, save_msg)
    connection.send_result.reset_mock()

    mock_coordinator = MagicMock()
    mock_coordinator.rooms = {}
    mock_coordinator.async_request_refresh = AsyncMock()
    mock_coordinator.outdoor_temp = None
    mock_coordinator.outdoor_temp_effective = None
    mock_coordinator.outdoor_humidity = None
    ws_hass.data[DOMAIN]["coordinator"] = mock_coordinator

    await _list_rooms(ws_hass, connection, {"id": 3, "type": "roommind/rooms/list"})

    rooms = connection.send_result.call_args[0][1]["rooms"]
    assert rooms["kitchen"]["live"]["learning_paused_reason"] is None


@pytest.mark.asyncio
async def test_list_rooms_learning_paused_for_managed_mode(ws_hass, store, connection):
    """Managed Mode rooms (no temperature_sensor) train on the device reading, so they
    pause without an outdoor temperature like every other room."""
    await store.async_load()
    save_msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "kitchen",
        "thermostats": ["climate.kitchen_trv"],
        # no temperature_sensor → Managed Mode
    }
    await _save_room(ws_hass, connection, save_msg)
    connection.send_result.reset_mock()

    mock_coordinator = MagicMock()
    mock_coordinator.rooms = {}
    mock_coordinator.async_request_refresh = AsyncMock()
    mock_coordinator.outdoor_temp = None
    mock_coordinator.outdoor_temp_effective = None
    mock_coordinator.outdoor_humidity = None
    ws_hass.data[DOMAIN]["coordinator"] = mock_coordinator

    await _list_rooms(ws_hass, connection, {"id": 3, "type": "roommind/rooms/list"})

    rooms = connection.send_result.call_args[0][1]["rooms"]
    assert rooms["kitchen"]["live"]["learning_paused_reason"] == "outdoor_unavailable"


@pytest.mark.asyncio
async def test_list_rooms_learning_paused_none_for_outdoor_area(ws_hass, store, connection):
    """is_outdoor rooms disable learning entirely, so learning_paused_reason
    is None even when the outdoor temperature is missing."""
    await store.async_load()
    save_msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "balcony",
        "thermostats": ["climate.balcony_trv"],
        "temperature_sensor": "sensor.balcony_temp",
        "is_outdoor": True,
    }
    await _save_room(ws_hass, connection, save_msg)
    connection.send_result.reset_mock()

    mock_coordinator = MagicMock()
    mock_coordinator.rooms = {}
    mock_coordinator.async_request_refresh = AsyncMock()
    mock_coordinator.outdoor_temp = None
    mock_coordinator.outdoor_temp_effective = None
    mock_coordinator.outdoor_humidity = None
    ws_hass.data[DOMAIN]["coordinator"] = mock_coordinator

    await _list_rooms(ws_hass, connection, {"id": 3, "type": "roommind/rooms/list"})

    rooms = connection.send_result.call_args[0][1]["rooms"]
    assert rooms["balcony"]["live"]["learning_paused_reason"] is None


@pytest.mark.asyncio
async def test_list_rooms_outdoor_temp_uses_effective(ws_hass, store, connection):
    """The rooms/list response surfaces the effective outdoor temperature
    (sensor → weather fallback) rather than only the raw sensor reading."""
    await store.async_load()
    mock_coordinator = MagicMock()
    mock_coordinator.rooms = {}
    mock_coordinator.async_request_refresh = AsyncMock()
    mock_coordinator.outdoor_temp = None
    mock_coordinator.outdoor_temp_effective = 8.5
    mock_coordinator.outdoor_humidity = None
    ws_hass.data[DOMAIN]["coordinator"] = mock_coordinator

    await _list_rooms(ws_hass, connection, {"id": 1, "type": "roommind/rooms/list"})

    payload = connection.send_result.call_args[0][1]
    assert payload["outdoor_temp"] == 8.5


@pytest.mark.asyncio
async def test_save_room_display_name_roundtrip(ws_hass, store, connection):
    """display_name is persisted through save and returned in list."""
    await store.async_load()

    save_msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "bedroom",
        "thermostats": ["climate.bedroom_trv"],
        "display_name": "Schlafzimmer OG",
    }
    await _save_room(ws_hass, connection, save_msg)

    call_args = connection.send_result.call_args
    room = call_args[0][1]["room"]
    assert room["display_name"] == "Schlafzimmer OG"
    connection.send_result.reset_mock()

    # Verify it comes back in list_rooms
    mock_coordinator = MagicMock()
    mock_coordinator.rooms = {}
    mock_coordinator.async_request_refresh = AsyncMock()
    ws_hass.data[DOMAIN]["coordinator"] = mock_coordinator

    list_msg = {"id": 3, "type": "roommind/rooms/list"}
    await _list_rooms(ws_hass, connection, list_msg)

    rooms = connection.send_result.call_args[0][1]["rooms"]
    assert rooms["bedroom"]["display_name"] == "Schlafzimmer OG"


@pytest.mark.asyncio
async def test_save_room_display_name_defaults_empty(ws_hass, store, connection):
    """Rooms created without display_name default to empty string."""
    await store.async_load()

    save_msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "kitchen",
        "thermostats": ["climate.kitchen_trv"],
    }
    await _save_room(ws_hass, connection, save_msg)

    room = connection.send_result.call_args[0][1]["room"]
    assert room["display_name"] == ""


@pytest.mark.asyncio
async def test_save_room_with_schedules(ws_hass, store, connection):
    """Saving a room with schedules persists the reference."""
    await store.async_load()

    msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "bedroom",
        "thermostats": ["climate.bedroom_trv"],
        "temperature_sensor": "sensor.bedroom_temp",
        "schedules": [{"entity_id": "schedule.bedroom_heating"}],
        "schedule_selector_entity": "",
        "comfort_temp": 22.0,
        "eco_temp": 18.0,
    }
    await _save_room(ws_hass, connection, msg)

    connection.send_result.assert_called_once()
    room = connection.send_result.call_args[0][1]["room"]
    assert room["schedules"] == [{"entity_id": "schedule.bedroom_heating"}]
    assert room["schedule_selector_entity"] == ""
    assert room["comfort_temp"] == 22.0
    assert room["eco_temp"] == 18.0


@pytest.mark.asyncio
async def test_list_rooms_reports_resting_rooms_separately(ws_hass, store, connection):
    """A room whose area was deleted is not listed as a room, only as one without area (#494)."""
    await store.async_load()
    await store.async_save_room("kitchen", {})
    await store.async_save_room("old_room", {"display_name": "Old room"})
    registry = MagicMock()
    registry.async_list_areas.return_value = [SimpleNamespace(id="kitchen")]

    with patch("custom_components.roommind.utils.area_utils.ar.async_get", return_value=registry):
        await _list_rooms(ws_hass, connection, {"id": 1, "type": "roommind/rooms/list"})

    result = connection.send_result.call_args[0][1]
    assert set(result["rooms"]) == {"kitchen"}
    assert result["rooms_without_area"] == [{"area_id": "old_room", "display_name": "Old room"}]


@pytest.mark.asyncio
async def test_delete_room(ws_hass, store, connection):
    """Deleting a room removes it from the store."""
    await store.async_load()

    # First create a room
    save_msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "garage",
        "thermostats": ["climate.garage_trv"],
        "temperature_sensor": "sensor.garage_temp",
    }
    await _save_room(ws_hass, connection, save_msg)
    connection.send_result.reset_mock()

    # Now delete it
    delete_msg = {
        "id": 3,
        "type": "roommind/rooms/delete",
        "area_id": "garage",
    }
    await _delete_room(ws_hass, connection, delete_msg)

    connection.send_result.assert_called_once_with(3, {"success": True})

    # Verify room is gone
    assert store.get_rooms() == {}


@pytest.mark.asyncio
async def test_delete_nonexistent_room_sends_error(ws_hass, store, connection):
    """Deleting a room that doesn't exist sends an error."""
    await store.async_load()

    delete_msg = {
        "id": 4,
        "type": "roommind/rooms/delete",
        "area_id": "nonexistent_area",
    }
    await _delete_room(ws_hass, connection, delete_msg)

    connection.send_error.assert_called_once()
    call_args = connection.send_error.call_args
    assert call_args[0][0] == 4
    assert call_args[0][1] == "not_found"


@pytest.mark.asyncio
async def test_save_room_minimal_only_area_id(ws_hass, store, connection):
    """Saving with only area_id creates a room with all defaults."""
    await store.async_load()

    msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "hallway",
    }
    await _save_room(ws_hass, connection, msg)

    connection.send_result.assert_called_once()
    room = connection.send_result.call_args[0][1]["room"]
    assert room["area_id"] == "hallway"
    assert room["thermostats"] == []
    assert room["acs"] == []
    assert room["temperature_sensor"] == ""
    assert room["humidity_sensor"] == ""
    assert room["climate_mode"] == "auto"
    assert room["schedules"] == []
    assert room["schedule_selector_entity"] == ""
    assert room["comfort_temp"] == 21.0
    assert room["eco_temp"] == 17.0


@pytest.mark.asyncio
async def test_save_room_notifies_coordinator(ws_hass, store, connection):
    """Saving a room notifies the coordinator via async_room_added."""
    await store.async_load()

    mock_coordinator = MagicMock()
    mock_coordinator.async_room_added = AsyncMock()
    # hasattr check used by _get_coordinator
    ws_hass.data[DOMAIN]["coordinator"] = mock_coordinator

    msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "balcony",
        "thermostats": ["climate.balcony_trv"],
    }
    await _save_room(ws_hass, connection, msg)

    mock_coordinator.async_room_added.assert_called_once()
    room = mock_coordinator.async_room_added.call_args[0][0]
    assert room["area_id"] == "balcony"


@pytest.mark.asyncio
async def test_delete_room_notifies_coordinator(ws_hass, store, connection):
    """Deleting a room notifies the coordinator via async_room_removed."""
    await store.async_load()

    # First create the room
    save_msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "cellar",
    }
    await _save_room(ws_hass, connection, save_msg)

    mock_coordinator = MagicMock()
    mock_coordinator.async_room_removed = AsyncMock()
    ws_hass.data[DOMAIN]["coordinator"] = mock_coordinator

    delete_msg = {
        "id": 3,
        "type": "roommind/rooms/delete",
        "area_id": "cellar",
    }
    await _delete_room(ws_hass, connection, delete_msg)

    mock_coordinator.async_room_removed.assert_called_once_with("cellar")


@pytest.mark.asyncio
async def test_override_set_boost(ws_hass, store, connection):
    """Setting a boost override uses the room's comfort_temp."""
    await store.async_load()

    # Create room first
    save_msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "living",
        "thermostats": ["climate.living"],
        "temperature_sensor": "sensor.living_temp",
        "comfort_temp": 22.0,
        "eco_temp": 17.0,
    }
    await _save_room(ws_hass, connection, save_msg)
    connection.send_result.reset_mock()

    msg = {
        "id": 3,
        "type": "roommind/override/set",
        "area_id": "living",
        "override_type": "boost",
        "duration": 2.0,
    }
    await _override_set(ws_hass, connection, msg)

    connection.send_result.assert_called_once_with(3, {"success": True})

    room = store.get_room("living")
    assert room["override_heat"] == 22.0
    assert room["override_cool"] == 24.0
    assert room["override_type"] == "boost"
    assert room["override_until"] is not None


@pytest.mark.asyncio
async def test_override_set_eco(ws_hass, store, connection):
    """Setting an eco override uses the room's eco_temp."""
    await store.async_load()

    save_msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "bed",
        "comfort_temp": 22.0,
        "eco_temp": 16.0,
    }
    await _save_room(ws_hass, connection, save_msg)
    connection.send_result.reset_mock()

    msg = {
        "id": 3,
        "type": "roommind/override/set",
        "area_id": "bed",
        "override_type": "eco",
        "duration": 4.0,
    }
    await _override_set(ws_hass, connection, msg)

    connection.send_result.assert_called_once_with(3, {"success": True})
    room = store.get_room("bed")
    assert room["override_heat"] == 16.0
    assert room["override_cool"] == 27.0
    assert room["override_type"] == "eco"


@pytest.mark.asyncio
async def test_override_set_custom(ws_hass, store, connection):
    """Setting a custom override uses the provided temperature."""
    await store.async_load()

    save_msg = {"id": 2, "type": "roommind/rooms/save", "area_id": "office"}
    await _save_room(ws_hass, connection, save_msg)
    connection.send_result.reset_mock()

    msg = {
        "id": 3,
        "type": "roommind/override/set",
        "area_id": "office",
        "override_type": "custom",
        "heat": 21.0,
        "cool": 24.5,
        "duration": 1.0,
    }
    await _override_set(ws_hass, connection, msg)

    connection.send_result.assert_called_once_with(3, {"success": True})
    room = store.get_room("office")
    assert room["override_heat"] == 21.0
    assert room["override_cool"] == 24.5
    assert room["override_type"] == "custom"


@pytest.mark.asyncio
async def test_override_set_custom_without_temp_errors(ws_hass, store, connection):
    """Custom override without temperature sends an error."""
    await store.async_load()

    save_msg = {"id": 2, "type": "roommind/rooms/save", "area_id": "hall"}
    await _save_room(ws_hass, connection, save_msg)
    connection.send_result.reset_mock()
    connection.send_error.reset_mock()

    msg = {
        "id": 3,
        "type": "roommind/override/set",
        "area_id": "hall",
        "override_type": "custom",
        "duration": 1.0,
    }
    await _override_set(ws_hass, connection, msg)

    connection.send_error.assert_called_once()
    assert connection.send_error.call_args[0][1] == "invalid"


@pytest.mark.asyncio
async def test_override_clear(ws_hass, store, connection):
    """Clearing an override removes override fields."""
    await store.async_load()

    save_msg = {"id": 2, "type": "roommind/rooms/save", "area_id": "bath"}
    await _save_room(ws_hass, connection, save_msg)

    # Set override
    set_msg = {
        "id": 3,
        "type": "roommind/override/set",
        "area_id": "bath",
        "override_type": "boost",
        "duration": 2.0,
    }
    await _override_set(ws_hass, connection, set_msg)
    connection.send_result.reset_mock()

    # Clear it
    clear_msg = {
        "id": 4,
        "type": "roommind/override/clear",
        "area_id": "bath",
    }
    await _override_clear(ws_hass, connection, clear_msg)

    connection.send_result.assert_called_once_with(4, {"success": True})
    room = store.get_room("bath")
    assert room.get("override_heat") is None
    assert room.get("override_cool") is None
    assert room.get("override_until") is None
    assert room.get("override_type") is None


@pytest.mark.asyncio
async def test_override_set_without_duration_permanent(ws_hass, store, connection):
    """Setting override without duration creates a permanent override."""
    await store.async_load()

    save_msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "perm",
        "comfort_temp": 22.0,
        "eco_temp": 17.0,
    }
    await _save_room(ws_hass, connection, save_msg)
    connection.send_result.reset_mock()

    msg = {
        "id": 3,
        "type": "roommind/override/set",
        "area_id": "perm",
        "override_type": "custom",
        "heat": 24.0,
    }
    await _override_set(ws_hass, connection, msg)

    connection.send_result.assert_called_once_with(3, {"success": True})
    room = store.get_room("perm")
    assert room["override_heat"] == 24.0
    assert room["override_cool"] is None
    assert room["override_until"] is None
    assert room["override_type"] == "custom"


@pytest.mark.asyncio
async def test_override_set_nonexistent_room_errors(ws_hass, store, connection):
    """Setting override on nonexistent room sends an error."""
    await store.async_load()

    msg = {
        "id": 2,
        "type": "roommind/override/set",
        "area_id": "nope",
        "override_type": "boost",
        "duration": 1.0,
    }
    await _override_set(ws_hass, connection, msg)

    connection.send_error.assert_called_once()
    assert connection.send_error.call_args[0][1] == "not_found"


@pytest.mark.asyncio
async def test_override_set_rejects_cool_below_heat(ws_hass, store, connection):
    """Custom override with cool < heat sends an error."""
    await store.async_load()

    save_msg = {"id": 2, "type": "roommind/rooms/save", "area_id": "study"}
    await _save_room(ws_hass, connection, save_msg)
    connection.send_result.reset_mock()
    connection.send_error.reset_mock()

    msg = {
        "id": 3,
        "type": "roommind/override/set",
        "area_id": "study",
        "override_type": "custom",
        "heat": 24.0,
        "cool": 21.0,
    }
    await _override_set(ws_hass, connection, msg)

    connection.send_error.assert_called_once()
    assert connection.send_error.call_args[0][1] == "invalid"
    room = store.get_room("study")
    assert room.get("override_heat") is None
    assert room.get("override_cool") is None


@pytest.mark.asyncio
async def test_override_set_boost_heat_only_no_cool(ws_hass, store, connection):
    """Boost in a heat_only room sets only the heat target."""
    await store.async_load()

    save_msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "cellar",
        "climate_mode": "heat_only",
        "comfort_temp": 22.0,
    }
    await _save_room(ws_hass, connection, save_msg)
    connection.send_result.reset_mock()

    msg = {
        "id": 3,
        "type": "roommind/override/set",
        "area_id": "cellar",
        "override_type": "boost",
    }
    await _override_set(ws_hass, connection, msg)

    connection.send_result.assert_called_once_with(3, {"success": True})
    room = store.get_room("cellar")
    assert room["override_heat"] == 22.0
    assert room["override_cool"] is None


@pytest.mark.asyncio
async def test_override_set_custom_cool_only_forces_heat_none(ws_hass, store, connection):
    """Custom override in a cool_only room drops any provided heat target."""
    await store.async_load()

    save_msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "server",
        "climate_mode": "cool_only",
    }
    await _save_room(ws_hass, connection, save_msg)
    connection.send_result.reset_mock()

    msg = {
        "id": 3,
        "type": "roommind/override/set",
        "area_id": "server",
        "override_type": "custom",
        "heat": 20.0,
        "cool": 23.0,
    }
    await _override_set(ws_hass, connection, msg)

    connection.send_result.assert_called_once_with(3, {"success": True})
    room = store.get_room("server")
    assert room["override_heat"] is None
    assert room["override_cool"] == 23.0


@pytest.mark.asyncio
async def test_save_room_with_multiple_schedules_and_selector(ws_hass, store, connection):
    """Saving with 2 schedules and a selector entity persists correctly."""
    await store.async_load()

    msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "wohnzimmer",
        "thermostats": ["climate.wz_trv"],
        "temperature_sensor": "sensor.wz_temp",
        "schedules": [
            {"entity_id": "schedule.morning"},
            {"entity_id": "schedule.evening"},
        ],
        "schedule_selector_entity": "input_boolean.schedule_toggle",
    }
    await _save_room(ws_hass, connection, msg)

    connection.send_result.assert_called_once()
    room = connection.send_result.call_args[0][1]["room"]
    assert room["schedules"] == [
        {"entity_id": "schedule.morning"},
        {"entity_id": "schedule.evening"},
    ]
    assert room["schedule_selector_entity"] == "input_boolean.schedule_toggle"


@pytest.mark.asyncio
async def test_list_rooms_includes_active_schedule_index(ws_hass, store, connection):
    """Verify active_schedule_index appears in live data from list_rooms."""
    await store.async_load()

    # Create a room
    save_msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "buero",
        "thermostats": ["climate.buero_trv"],
        "temperature_sensor": "sensor.buero_temp",
        "schedules": [{"entity_id": "schedule.buero"}],
    }
    await _save_room(ws_hass, connection, save_msg)
    connection.send_result.reset_mock()

    # Add coordinator mock with live data including active_schedule_index
    mock_coordinator = MagicMock()
    mock_coordinator.rooms = {
        "buero": {
            "current_temp": 20.0,
            "target_temp": 21.0,
            "mode": "heating",
            "active_schedule_index": 0,
        }
    }
    mock_coordinator.async_request_refresh = AsyncMock()
    ws_hass.data[DOMAIN]["coordinator"] = mock_coordinator

    list_msg = {"id": 3, "type": "roommind/rooms/list"}
    await _list_rooms(ws_hass, connection, list_msg)

    connection.send_result.assert_called_once()
    call_args = connection.send_result.call_args
    rooms = call_args[0][1]["rooms"]
    assert "buero" in rooms
    live = rooms["buero"]["live"]
    assert "active_schedule_index" in live
    assert live["active_schedule_index"] == 0


@pytest.mark.asyncio
async def test_list_rooms_includes_compressor_protection_status(ws_hass, store, connection):
    """Verify compressor_protection_active/reason pass through from the
    coordinator into list_rooms' live data.

    Regression test: these fields were added to the coordinator's room-state
    dict but the websocket_list_rooms handler builds `live` from an explicit
    field allow-list, so they were silently dropped until this handler was
    also updated (#386).
    """
    await store.async_load()

    save_msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "kinderzimmer",
        "thermostats": ["climate.kz_trv"],
        "temperature_sensor": "sensor.kz_temp",
    }
    await _save_room(ws_hass, connection, save_msg)
    connection.send_result.reset_mock()

    mock_coordinator = MagicMock()
    mock_coordinator.rooms = {
        "kinderzimmer": {
            "current_temp": 25.0,
            "target_temp": 25.0,
            "mode": "idle",
            "compressor_protection_active": True,
            "compressor_protection_reason": "min_off",
            "compressor_protection_until": 1_700_000_300.0,
        }
    }
    mock_coordinator.async_request_refresh = AsyncMock()
    ws_hass.data[DOMAIN]["coordinator"] = mock_coordinator

    list_msg = {"id": 3, "type": "roommind/rooms/list"}
    await _list_rooms(ws_hass, connection, list_msg)

    connection.send_result.assert_called_once()
    call_args = connection.send_result.call_args
    live = call_args[0][1]["rooms"]["kinderzimmer"]["live"]
    assert live["compressor_protection_active"] is True
    assert live["compressor_protection_reason"] == "min_off"
    assert live["compressor_protection_until"] == 1_700_000_300.0


@pytest.mark.asyncio
async def test_list_rooms_includes_coil_dry_status(ws_hass, store, connection):
    """Verify the four coil_dry_* fields pass through into live data.

    Same allow-list trap as the compressor fields above (#386): the handler
    builds ``live`` from an explicit field list, so coordinator state that is
    not named here is silently dropped.
    """
    await store.async_load()

    save_msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "kueche",
        "acs": ["climate.kueche_ac"],
        "temperature_sensor": "sensor.kueche_temp",
    }
    await _save_room(ws_hass, connection, save_msg)
    connection.send_result.reset_mock()

    mock_coordinator = MagicMock()
    mock_coordinator.rooms = {
        "kueche": {
            "current_temp": 24.0,
            "target_temp": 24.0,
            "mode": "idle",
            "coil_dry_active": True,
            "coil_dry_phase": "blow",
            "coil_dry_until": 1700.0,
            "coil_dry_entities": ["climate.kueche_ac"],
        }
    }
    mock_coordinator.async_request_refresh = AsyncMock()
    ws_hass.data[DOMAIN]["coordinator"] = mock_coordinator

    list_msg = {"id": 3, "type": "roommind/rooms/list"}
    await _list_rooms(ws_hass, connection, list_msg)

    connection.send_result.assert_called_once()
    live = connection.send_result.call_args[0][1]["rooms"]["kueche"]["live"]
    assert live["coil_dry_active"] is True
    assert live["coil_dry_phase"] == "blow"
    assert live["coil_dry_until"] == 1700.0
    assert live["coil_dry_entities"] == ["climate.kueche_ac"]


@pytest.mark.asyncio
async def test_list_rooms_coil_dry_defaults_without_coordinator_state(ws_hass, store, connection):
    """A room the coordinator has not run yet reports the inactive defaults."""
    await store.async_load()

    save_msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "bad",
        "acs": ["climate.bad_ac"],
        "temperature_sensor": "sensor.bad_temp",
    }
    await _save_room(ws_hass, connection, save_msg)
    connection.send_result.reset_mock()

    mock_coordinator = MagicMock()
    mock_coordinator.rooms = {}
    mock_coordinator.async_request_refresh = AsyncMock()
    ws_hass.data[DOMAIN]["coordinator"] = mock_coordinator

    list_msg = {"id": 3, "type": "roommind/rooms/list"}
    await _list_rooms(ws_hass, connection, list_msg)

    live = connection.send_result.call_args[0][1]["rooms"]["bad"]["live"]
    assert live["coil_dry_active"] is False
    assert live["coil_dry_phase"] is None
    assert live["coil_dry_until"] is None
    assert live["coil_dry_entities"] == []


@pytest.mark.asyncio
async def test_list_rooms_includes_cover_override_until(ws_hass, store, connection):
    """Verify cover_override_until appears in live data from list_rooms."""
    await store.async_load()

    save_msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "schlafzimmer",
        "thermostats": ["climate.sz_trv"],
        "temperature_sensor": "sensor.sz_temp",
        "covers": ["cover.sz_rollo"],
    }
    await _save_room(ws_hass, connection, save_msg)
    connection.send_result.reset_mock()

    mock_coordinator = MagicMock()
    mock_coordinator.rooms = {
        "schlafzimmer": {
            "current_temp": 20.0,
            "target_temp": 21.0,
            "mode": "idle",
            "cover_auto_paused": True,
            "cover_override_until": 1751700000.0,
            "cover_reason": "window_hold",
        }
    }
    mock_coordinator.async_request_refresh = AsyncMock()
    ws_hass.data[DOMAIN]["coordinator"] = mock_coordinator

    list_msg = {"id": 3, "type": "roommind/rooms/list"}
    await _list_rooms(ws_hass, connection, list_msg)

    connection.send_result.assert_called_once()
    live = connection.send_result.call_args[0][1]["rooms"]["schlafzimmer"]["live"]
    assert live["cover_auto_paused"] is True
    assert live["cover_override_until"] == 1751700000.0
    assert live["cover_reason"] == "window_hold"


@pytest.mark.asyncio
async def test_save_room_with_window_sensors(ws_hass, store, connection):
    """Saving a room with window_sensors persists them; default is empty list."""
    await store.async_load()

    # Save a room WITH window_sensors
    msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "kitchen",
        "thermostats": ["climate.kitchen_trv"],
        "temperature_sensor": "sensor.kitchen_temp",
        "window_sensors": ["binary_sensor.kitchen_window"],
    }
    await _save_room(ws_hass, connection, msg)

    connection.send_result.assert_called_once()
    room = connection.send_result.call_args[0][1]["room"]
    assert room["window_sensors"] == ["binary_sensor.kitchen_window"]
    connection.send_result.reset_mock()

    # Save a room WITHOUT window_sensors — should default to []
    msg2 = {
        "id": 3,
        "type": "roommind/rooms/save",
        "area_id": "hallway",
        "thermostats": ["climate.hallway_trv"],
    }
    await _save_room(ws_hass, connection, msg2)

    connection.send_result.assert_called_once()
    room2 = connection.send_result.call_args[0][1]["room"]
    assert room2["window_sensors"] == []


@pytest.mark.asyncio
async def test_list_rooms_includes_window_open(ws_hass, store, connection):
    """Verify window_open appears in live data from list_rooms."""
    await store.async_load()

    # Create a room
    save_msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "wohnzimmer",
        "thermostats": ["climate.wz_trv"],
        "temperature_sensor": "sensor.wz_temp",
        "window_sensors": ["binary_sensor.wz_window"],
    }
    await _save_room(ws_hass, connection, save_msg)
    connection.send_result.reset_mock()

    # Add coordinator mock with live data including window_open
    mock_coordinator = MagicMock()
    mock_coordinator.rooms = {
        "wohnzimmer": {
            "current_temp": 20.0,
            "target_temp": 21.0,
            "mode": "idle",
            "window_open": True,
            "active_schedule_index": 0,
        }
    }
    mock_coordinator.async_request_refresh = AsyncMock()
    ws_hass.data[DOMAIN]["coordinator"] = mock_coordinator

    list_msg = {"id": 3, "type": "roommind/rooms/list"}
    await _list_rooms(ws_hass, connection, list_msg)

    connection.send_result.assert_called_once()
    call_args = connection.send_result.call_args
    rooms = call_args[0][1]["rooms"]
    assert "wohnzimmer" in rooms
    live = rooms["wohnzimmer"]["live"]
    assert "window_open" in live
    assert live["window_open"] is True


@pytest.mark.asyncio
async def test_get_settings_empty(ws_hass, store, connection):
    """Getting settings on a fresh store returns empty dict."""
    await store.async_load()

    msg = {"id": 10, "type": "roommind/settings/get"}
    await _get_settings(ws_hass, connection, msg)

    connection.send_result.assert_called_once_with(10, {"settings": {}})


@pytest.mark.asyncio
async def test_save_settings(ws_hass, store, connection):
    """Saving outdoor_temp_sensor persists and returns updated settings."""
    await store.async_load()

    msg = {
        "id": 11,
        "type": "roommind/settings/save",
        "outdoor_temp_sensor": "sensor.outdoor",
    }
    await _save_settings(ws_hass, connection, msg)

    connection.send_result.assert_called_once()
    result = connection.send_result.call_args[0][1]
    assert result["settings"]["outdoor_temp_sensor"] == "sensor.outdoor"


@pytest.mark.asyncio
async def test_save_settings_presence_ends_override(ws_hass, store, connection):
    """ "End" is its own key, the pause flag stays as stored for older versions."""
    await store.async_load()
    msg = {
        "id": 12,
        "type": "roommind/settings/save",
        "presence_clears_override": False,
        "presence_ends_override": True,
    }
    await _save_settings(ws_hass, connection, msg)
    assert store.get_settings()["presence_ends_override"] is True
    assert store.get_settings()["presence_clears_override"] is False


@pytest.mark.asyncio
async def test_save_settings_keeps_the_floor_order(ws_hass, store, connection):
    """The floor order set in the dashboard's edit mode is stored and listed with the rooms (#541)."""
    await store.async_load()

    msg = {"id": 12, "type": "roommind/settings/save", "floor_order": ["ground", "attic"]}
    await _save_settings(ws_hass, connection, msg)

    assert store.get_settings()["floor_order"] == ["ground", "attic"]
    connection.send_result.reset_mock()
    await _list_rooms(ws_hass, connection, {"id": 13, "type": "roommind/rooms/list"})
    assert connection.send_result.call_args[0][1]["floor_order"] == ["ground", "attic"]


@pytest.mark.asyncio
async def test_save_settings_climate_control_refreshes_at_once(ws_hass, store, connection):
    """The panel toggle stops or resumes control and updates the switch entity now (#291)."""
    await store.async_load()
    coordinator = MagicMock()
    coordinator.async_request_refresh = AsyncMock()
    ws_hass.data[DOMAIN]["coordinator"] = coordinator

    await _save_settings(
        ws_hass, connection, {"id": 13, "type": "roommind/settings/save", "climate_control_active": False}
    )
    coordinator.async_request_refresh.assert_awaited_once()

    await _save_settings(ws_hass, connection, {"id": 14, "type": "roommind/settings/save", "outdoor_temp_sensor": "x"})
    coordinator.async_request_refresh.assert_awaited_once()


# ---------------------------------------------------------------------------
# Vacation mode tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_save_settings_vacation(ws_hass, store, connection):
    """Saving vacation fields persists and returns updated settings."""
    await store.async_load()

    until = 1771900000.0
    msg = {
        "id": 12,
        "type": "roommind/settings/save",
        "vacation_temp": 15.0,
        "vacation_until": until,
    }
    await _save_settings(ws_hass, connection, msg)

    connection.send_result.assert_called_once()
    result = connection.send_result.call_args[0][1]
    assert result["settings"]["vacation_temp"] == 15.0
    assert result["settings"]["vacation_until"] == until


@pytest.mark.asyncio
async def test_save_settings_vacation_clear(ws_hass, store, connection):
    """Setting vacation_until to None clears vacation mode."""
    await store.async_load()

    msg = {
        "id": 13,
        "type": "roommind/settings/save",
        "vacation_until": None,
    }
    await _save_settings(ws_hass, connection, msg)

    connection.send_result.assert_called_once()
    result = connection.send_result.call_args[0][1]
    assert result["settings"]["vacation_until"] is None


# ---------------------------------------------------------------------------
# Thermal model reset tests
# ---------------------------------------------------------------------------


def _make_coordinator_with_model(ws_hass):
    """Create a coordinator mock with public thermal API methods."""
    mock_coordinator = MagicMock()
    mock_coordinator.reset_thermal_room = MagicMock()
    mock_coordinator.reset_thermal_all = MagicMock(return_value=["room_a", "room_b"])
    mock_coordinator.boost_learning = MagicMock(return_value=42)
    mock_history = MagicMock()
    mock_history.remove_room = MagicMock()
    mock_coordinator.history_store = mock_history
    ws_hass.data[DOMAIN]["coordinator"] = mock_coordinator
    return mock_coordinator


@pytest.mark.asyncio
async def test_thermal_reset_room(ws_hass, store, connection):
    """Resetting one room clears its model but keeps others."""
    await store.async_load()
    await store.async_save_room("room_a", {"thermostats": ["climate.a"]})
    await store.async_save_thermal_data({"room_a": {"n_samples": 10}, "room_b": {"n_samples": 5}})

    coordinator = _make_coordinator_with_model(ws_hass)

    msg = {"id": 20, "type": "roommind/thermal/reset", "area_id": "room_a"}
    await _thermal_reset(ws_hass, connection, msg)

    connection.send_result.assert_called_once_with(20, {"success": True})

    # Public API called for room_a
    coordinator.reset_thermal_room.assert_called_once_with("room_a")
    # History cleared for room_a
    coordinator.history_store.remove_room.assert_called_once_with("room_a")
    # Persisted thermal data cleared for room_a
    assert "room_a" not in store.get_thermal_data()
    assert "room_b" in store.get_thermal_data()


@pytest.mark.asyncio
async def test_thermal_reset_all(ws_hass, store, connection):
    """Resetting all rooms clears all models and history."""
    await store.async_load()
    await store.async_save_thermal_data({"room_a": {"n_samples": 10}, "room_b": {"n_samples": 5}})

    coordinator = _make_coordinator_with_model(ws_hass)

    msg = {"id": 21, "type": "roommind/thermal/reset_all"}
    await _thermal_reset_all(ws_hass, connection, msg)

    connection.send_result.assert_called_once_with(21, {"success": True})

    # Public API called
    coordinator.reset_thermal_all.assert_called_once()
    # History cleared for all rooms returned by reset_thermal_all
    assert coordinator.history_store.remove_room.call_count == 2
    # Persisted thermal data empty
    assert store.get_thermal_data() == {}


@pytest.mark.asyncio
async def test_thermal_reset_all_clears_history_of_rooms_without_model(ws_hass, store, connection):
    """An outdoor area learns no model but keeps a history: reset all deletes it too."""
    await store.async_load()
    await store.async_save_room("terrace", {"is_outdoor": True})

    coordinator = _make_coordinator_with_model(ws_hass)

    msg = {"id": 22, "type": "roommind/thermal/reset_all"}
    await _thermal_reset_all(ws_hass, connection, msg)

    removed = sorted(c.args[0] for c in coordinator.history_store.remove_room.call_args_list)
    assert removed == ["room_a", "room_b", "terrace"]


@pytest.mark.asyncio
async def test_thermal_reset_room_without_model(ws_hass, store, connection):
    """Resetting a stored room that has no model data still succeeds (idempotent)."""
    await store.async_load()
    await store.async_save_room("fresh", {"thermostats": ["climate.fresh"]})

    _make_coordinator_with_model(ws_hass)

    msg = {"id": 22, "type": "roommind/thermal/reset", "area_id": "fresh"}
    await _thermal_reset(ws_hass, connection, msg)

    connection.send_result.assert_called_once_with(22, {"success": True})


@pytest.mark.asyncio
@pytest.mark.parametrize("area_id", ["nonexistent", "../../tmp/x", "/config/x"])
async def test_thermal_reset_unknown_room_touches_nothing(ws_hass, store, connection, area_id):
    """An id that is no stored room is rejected before any model or file is touched."""
    await store.async_load()
    await store.async_save_thermal_data({"room_a": {"n_samples": 10}})

    coordinator = _make_coordinator_with_model(ws_hass)

    await _thermal_reset(ws_hass, connection, {"id": 23, "type": "roommind/thermal/reset", "area_id": area_id})

    connection.send_error.assert_called_once()
    assert connection.send_error.call_args.args[1] == "not_found"
    coordinator.reset_thermal_room.assert_not_called()
    coordinator.history_store.remove_room.assert_not_called()
    assert "room_a" in store.get_thermal_data()


# --- Mold risk settings tests ---


@pytest.mark.asyncio
async def test_save_settings_mold_fields(ws_hass, store, connection):
    """Mold detection/prevention settings should be accepted and persisted."""
    await store.async_load()

    msg = {
        "id": 30,
        "type": "roommind/settings/save",
        "mold_detection_enabled": True,
        "mold_humidity_threshold": 65.0,
        "mold_sustained_minutes": 15,
        "mold_notification_cooldown": 30,
        "mold_notifications_enabled": True,
        "mold_notification_targets": [
            {"entity_id": "notify.mobile_app_kevin", "person_entity": "person.kevin", "notify_when": "always"},
        ],
        "mold_prevention_enabled": True,
        "mold_prevention_intensity": "strong",
        "mold_prevention_notify_enabled": True,
        "mold_prevention_notify_targets": [],
    }
    await _save_settings(ws_hass, connection, msg)

    connection.send_result.assert_called_once()
    result = connection.send_result.call_args[0][1]
    settings = result["settings"]
    assert settings["mold_detection_enabled"] is True
    assert settings["mold_humidity_threshold"] == 65.0
    assert settings["mold_sustained_minutes"] == 15
    assert settings["mold_notification_cooldown"] == 30
    assert settings["mold_notifications_enabled"] is True
    assert len(settings["mold_notification_targets"]) == 1
    assert settings["mold_prevention_enabled"] is True
    assert settings["mold_prevention_intensity"] == "strong"


@pytest.mark.asyncio
async def test_save_settings_mold_f_rsi_range(ws_hass, store, connection):
    """mold_f_rsi is stored and limited to the realistic 0.6-0.95."""
    import voluptuous as vol

    await store.async_load()
    await _save_settings(ws_hass, connection, {"id": 30, "type": "roommind/settings/save", "mold_f_rsi": 0.65})
    assert connection.send_result.call_args[0][1]["settings"]["mold_f_rsi"] == 0.65

    schema = websocket_save_settings._ws_schema
    base = {"id": 1, "type": "roommind/settings/save"}
    assert schema({**base, "mold_f_rsi": "0.9"})["mold_f_rsi"] == 0.9
    with pytest.raises(vol.Invalid):
        schema({**base, "mold_f_rsi": 0.5})
    with pytest.raises(vol.Invalid):
        schema({**base, "mold_f_rsi": 1.0})


@pytest.mark.asyncio
async def test_save_settings_flow_temp_sensor(ws_hass, store, connection):
    """The boiler flow sensor is stored like the outdoor sensor (#251)."""
    import voluptuous as vol

    await store.async_load()
    schema = websocket_save_settings._ws_schema
    msg = schema({"id": 40, "type": "roommind/settings/save", "flow_temp_sensor": "sensor.boiler_flow"})
    await _save_settings(ws_hass, connection, msg)
    assert connection.send_result.call_args[0][1]["settings"]["flow_temp_sensor"] == "sensor.boiler_flow"
    await _save_settings(ws_hass, connection, {"id": 41, "type": "roommind/settings/save", "flow_temp_sensor": ""})
    assert connection.send_result.call_args[0][1]["settings"]["flow_temp_sensor"] == ""
    with pytest.raises(vol.Invalid):
        schema({"id": 42, "type": "roommind/settings/save", "flow_temp_sensor": 5})


@pytest.mark.asyncio
async def test_save_settings_mold_partial_update(ws_hass, store, connection):
    """Updating only one mold field should not affect others (merge behavior)."""
    await store.async_load()

    # First save all fields
    msg1 = {
        "id": 31,
        "type": "roommind/settings/save",
        "mold_detection_enabled": True,
        "mold_humidity_threshold": 75.0,
    }
    await _save_settings(ws_hass, connection, msg1)
    connection.send_result.reset_mock()

    # Now save only one field
    msg2 = {
        "id": 32,
        "type": "roommind/settings/save",
        "mold_prevention_enabled": True,
    }
    await _save_settings(ws_hass, connection, msg2)

    result = connection.send_result.call_args[0][1]
    settings = result["settings"]
    # Original fields should still be there
    assert settings["mold_detection_enabled"] is True
    assert settings["mold_humidity_threshold"] == 75.0
    # New field should be set
    assert settings["mold_prevention_enabled"] is True


@pytest.mark.asyncio
async def test_compute_target_forecast_includes_mold_delta(ws_hass):
    """_compute_target_forecast should add mold_prevention_delta to all targets."""
    from custom_components.roommind.websocket_api import _compute_target_forecast

    room = {"comfort_temp": 21.0, "eco_temp": 17.0, "schedules": []}
    settings: dict = {}

    # Without delta
    forecast_base = await _compute_target_forecast(ws_hass, room, settings)
    assert forecast_base[0]["target_temp"] == 21.0

    # With delta
    forecast_mold = await _compute_target_forecast(
        ws_hass,
        room,
        settings,
        mold_prevention_delta=2.0,
    )
    assert forecast_mold[0]["target_temp"] == 23.0

    # All forecast points should have the delta applied
    for point in forecast_mold:
        assert point["target_temp"] == 23.0


# ---------------------------------------------------------------------------
# Helper function tests
# ---------------------------------------------------------------------------


def test_safe_float_valid():
    assert _safe_float("21.5") == 21.5


def test_safe_float_empty():
    assert _safe_float("") is None


def test_safe_float_none():
    assert _safe_float(None) is None


def test_safe_float_invalid():
    assert _safe_float("abc") is None


def test_csv_to_points_normal():
    """Converts CSV rows with string values to typed points."""
    rows = [
        {
            "timestamp": "1000.0",
            "room_temp": "21.5",
            "outdoor_temp": "5.0",
            "target_temp": "21.0",
            "mode": "heating",
            "predicted_temp": "21.3",
            "window_open": "False",
            "heating_power": "75.0",
        },
    ]
    points = _csv_to_points(rows)
    assert len(points) == 1
    p = points[0]
    assert p["ts"] == 1000.0
    assert p["room_temp"] == 21.5
    assert p["outdoor_temp"] == 5.0
    assert p["target_temp"] == 21.0
    assert p["mode"] == "heating"
    assert p["predicted_temp"] == 21.3
    assert p["window_open"] is False
    assert p["heating_power"] == 75.0
    # Rows from before the start columns have none, a counted zero stays zero
    assert p["heat_starts"] is None
    assert _csv_to_points([{**rows[0], "heat_starts": "0", "cool_starts": "2"}])[0]["cool_starts"] == 2
    assert p["room_temp_max"] is None
    bucket = _csv_to_points([{**rows[0], "room_temp_max": "21.9", "room_temp_min": "21.1"}])[0]
    assert (bucket["room_temp_max"], bucket["room_temp_min"]) == (21.9, 21.1)
    assert p["flow_temp"] is None
    assert _csv_to_points([{**rows[0], "flow_temp": "48.5"}])[0]["flow_temp"] == 48.5


def test_csv_to_points_window_open_true():
    rows = [
        {
            "timestamp": "1000",
            "room_temp": "21",
            "outdoor_temp": "5",
            "target_temp": "21",
            "mode": "idle",
            "predicted_temp": "",
            "window_open": "True",
            "heating_power": "",
        },
    ]
    points = _csv_to_points(rows)
    assert points[0]["window_open"] is True


def test_csv_to_points_skips_bad_timestamp():
    rows = [
        {
            "timestamp": "bad",
            "room_temp": "21",
            "outdoor_temp": "5",
            "target_temp": "21",
            "mode": "idle",
            "predicted_temp": "",
            "window_open": "",
            "heating_power": "",
        },
        {
            "timestamp": "1000",
            "room_temp": "21",
            "outdoor_temp": "5",
            "target_temp": "21",
            "mode": "idle",
            "predicted_temp": "",
            "window_open": "",
            "heating_power": "",
        },
    ]
    points = _csv_to_points(rows)
    assert len(points) == 1


def test_csv_to_points_empty():
    assert _csv_to_points([]) == []


# ---------------------------------------------------------------------------
# Analytics handler tests
# ---------------------------------------------------------------------------


def _make_mock_estimator(**overrides):
    """Build a mock ThermalEKF estimator with sensible defaults."""
    est = MagicMock()
    est._n_updates = overrides.get("n_updates", 200)
    est._last_update_at = overrides.get("last_update_at", 1_762_000_000.0)
    est._n_idle = overrides.get("n_idle", 120)
    est._n_heating = overrides.get("n_heating", 60)
    est._n_cooling = overrides.get("n_cooling", 20)
    est._applicable_modes = overrides.get("applicable_modes", {"idle", "heating"})
    est._P = overrides.get("P", [[0.01 * (i == j) for j in range(6)] for i in range(6)])
    est.confidence = overrides.get("confidence", 0.85)
    est.confidence_history = overrides.get(
        "confidence_history", [["2026-11-10", 0.8, 150, False, None, 0], ["2026-11-11", 0.85, 200, True, 0.061, 412]]
    )
    est.prediction_std.return_value = overrides.get("prediction_std", 0.3)
    rc = MagicMock()
    rc.Q_heat = overrides.get("Q_heat", 100.0)
    rc.to_dict.return_value = overrides.get("model_dict", {"alpha": 0.5})
    est.get_model.return_value = rc
    return est


def _make_analytics_coordinator(history_rows=None, estimator=None, rooms_live=None):
    """Build a mock coordinator for analytics tests."""
    coordinator = MagicMock()
    coordinator.rooms = rooms_live or {}
    coordinator.outdoor_temp = 5.0
    coordinator.outdoor_temp_effective = 5.0
    coordinator.outdoor_humidity = 60
    coordinator._weather_manager._outdoor_forecast = []
    coordinator._window_manager._paused = {}
    coordinator.room_solar.return_value = None

    if history_rows is not None:
        hs = MagicMock()
        hs.read_detail.return_value = history_rows
        hs.read_history.return_value = []
        coordinator._history_store = hs
    else:
        coordinator._history_store = None

    from custom_components.roommind.control.thermal_model import RoomModelManager

    mgr = RoomModelManager()
    if estimator:
        mgr._estimators["room_a"] = estimator
    coordinator._model_manager = mgr

    return coordinator


@pytest.mark.asyncio
async def test_analytics_no_history_store(ws_hass, store, connection):
    """Analytics returns empty data when no history store exists."""
    await store.async_load()
    await store.async_save_room("room_a", {"thermostats": ["climate.trv1"]})

    coordinator = _make_analytics_coordinator(history_rows=None)
    ws_hass.data[DOMAIN]["coordinator"] = coordinator

    msg = {"id": 50, "type": "roommind/analytics/get", "area_id": "room_a"}
    await _get_analytics(ws_hass, connection, msg)

    result = connection.send_result.call_args[0][1]
    assert result["detail"] == []
    assert result["history"] == []


@pytest.mark.asyncio
async def test_analytics_with_range_key(ws_hass, store, connection):
    """Analytics reads history with max_age based on range key."""
    await store.async_load()
    await store.async_save_room("room_a", {"thermostats": ["climate.trv1"]})

    csv_rows = [
        {
            "timestamp": "1000",
            "room_temp": "21.0",
            "outdoor_temp": "5.0",
            "target_temp": "21.0",
            "mode": "idle",
            "predicted_temp": "",
            "window_open": "",
            "heating_power": "",
        },
    ]
    coordinator = _make_analytics_coordinator(history_rows=csv_rows)
    ws_hass.data[DOMAIN]["coordinator"] = coordinator

    msg = {"id": 51, "type": "roommind/analytics/get", "area_id": "room_a", "range": "24h"}
    await _get_analytics(ws_hass, connection, msg)

    result = connection.send_result.call_args[0][1]
    assert len(result["detail"]) == 1
    assert result["detail"][0]["ts"] == 1000.0
    assert "stats" in result
    assert "rhythm" in result
    # The run starts feed the figures only, the chart points do not carry them
    assert "heat_starts" not in result["detail"][0]
    assert "room_temp_max" not in result["detail"][0]
    # read_detail was called with max_age=86400
    coordinator._history_store.read_detail.assert_any_call("room_a", 86400)


@pytest.mark.asyncio
async def test_analytics_with_custom_timestamps(ws_hass, store, connection):
    """Analytics reads history with custom start/end timestamps."""
    await store.async_load()
    await store.async_save_room("room_a", {"thermostats": ["climate.trv1"]})

    csv_rows = [
        {
            "timestamp": "1500",
            "room_temp": "21.0",
            "outdoor_temp": "5.0",
            "target_temp": "21.0",
            "mode": "idle",
            "predicted_temp": "",
            "window_open": "",
            "heating_power": "",
        },
    ]
    coordinator = _make_analytics_coordinator(history_rows=csv_rows)
    ws_hass.data[DOMAIN]["coordinator"] = coordinator

    msg = {
        "id": 52,
        "type": "roommind/analytics/get",
        "area_id": "room_a",
        "start_ts": 1000.0,
        "end_ts": 2000.0,
    }
    await _get_analytics(ws_hass, connection, msg)

    result = connection.send_result.call_args[0][1]
    assert len(result["detail"]) == 1
    coordinator._history_store.read_detail.assert_any_call(
        "room_a",
        None,
        1000.0,
        2000.0,
    )


@pytest.mark.asyncio
async def test_analytics_no_estimator(ws_hass, store, connection):
    """Analytics returns empty model info when no estimator exists."""
    await store.async_load()
    await store.async_save_room("room_a", {"thermostats": ["climate.trv1"]})

    coordinator = _make_analytics_coordinator(history_rows=[])
    ws_hass.data[DOMAIN]["coordinator"] = coordinator

    msg = {"id": 53, "type": "roommind/analytics/get", "area_id": "room_a"}
    await _get_analytics(ws_hass, connection, msg)

    result = connection.send_result.call_args[0][1]
    assert result["model"] == {}


@pytest.mark.asyncio
async def test_analytics_with_estimator(ws_hass, store, connection):
    """Analytics includes model info when estimator exists."""
    await store.async_load()
    await store.async_save_room(
        "room_a",
        {
            "thermostats": ["climate.trv1"],
            "temperature_sensor": "sensor.temp",
        },
    )

    est = _make_mock_estimator()

    coordinator = _make_analytics_coordinator(history_rows=[], estimator=est)
    ws_hass.data[DOMAIN]["coordinator"] = coordinator

    msg = {"id": 54, "type": "roommind/analytics/get", "area_id": "room_a"}
    await _get_analytics(ws_hass, connection, msg)

    result = connection.send_result.call_args[0][1]
    model = result["model"]
    assert model["confidence"] == 0.85
    assert model["daily_history"] == [
        {"date": "2026-11-10", "confidence": 0.8, "mpc_active": False, "error": None, "error_steps": 0},
        {"date": "2026-11-11", "confidence": 0.85, "mpc_active": True, "error": 0.061, "error_steps": 412},
    ]
    assert model["n_samples"] == 200
    assert model["last_update_at"] == 1_762_000_000.0
    assert model["n_heating"] == 60
    assert model["n_cooling"] == 20
    assert "mpc_active" in model


@pytest.mark.asyncio
@pytest.mark.parametrize(("control_mode", "expected"), [("bangbang", False), ("mpc", True), (None, True)])
async def test_analytics_mpc_active_follows_control_mode(ws_hass, store, connection, control_mode, expected):
    """A trained model only counts as MPC-active when control_mode allows MPC (missing = mpc)."""
    await store.async_load()
    if control_mode is not None:
        await store.async_save_settings({"control_mode": control_mode})
    await store.async_save_room("room_a", {"thermostats": ["climate.trv1"], "temperature_sensor": "sensor.temp"})

    coordinator = _make_analytics_coordinator(history_rows=[], estimator=_make_mock_estimator(n_cooling=0))
    ws_hass.data[DOMAIN]["coordinator"] = coordinator

    await _get_analytics(ws_hass, connection, {"id": 56, "type": "roommind/analytics/get", "area_id": "room_a"})

    assert connection.send_result.call_args[0][1]["model"]["mpc_active"] is expected


@pytest.mark.asyncio
async def test_analytics_no_external_sensor_mpc_false(ws_hass, store, connection):
    """Without external sensor, mpc_active is always False."""
    await store.async_load()
    await store.async_save_room(
        "room_a",
        {
            "thermostats": ["climate.trv1"],
            "temperature_sensor": "",  # no external sensor
        },
    )

    est = _make_mock_estimator(n_cooling=0)

    coordinator = _make_analytics_coordinator(history_rows=[], estimator=est)
    ws_hass.data[DOMAIN]["coordinator"] = coordinator

    msg = {"id": 55, "type": "roommind/analytics/get", "area_id": "room_a"}
    await _get_analytics(ws_hass, connection, msg)

    result = connection.send_result.call_args[0][1]
    assert result["model"]["mpc_active"] is False


@pytest.mark.asyncio
async def test_analytics_prediction_disabled(ws_hass, store, connection):
    """With prediction_enabled=False, pred_temps is empty."""
    await store.async_load()
    await store.async_save_room("room_a", {"thermostats": ["climate.trv1"]})
    await store.async_save_settings({"prediction_enabled": False})

    csv_rows = [
        {
            "timestamp": "1000",
            "room_temp": "21.0",
            "outdoor_temp": "5.0",
            "target_temp": "21.0",
            "mode": "idle",
            "predicted_temp": "",
            "window_open": "",
            "heating_power": "",
        },
    ]
    coordinator = _make_analytics_coordinator(history_rows=csv_rows)
    ws_hass.data[DOMAIN]["coordinator"] = coordinator

    msg = {"id": 56, "type": "roommind/analytics/get", "area_id": "room_a"}
    await _get_analytics(ws_hass, connection, msg)

    result = connection.send_result.call_args[0][1]
    # Forecast should have target_temp but predicted_temp should be None
    for f in result["forecast"]:
        assert f["predicted_temp"] is None


@pytest.mark.asyncio
async def test_analytics_forecast_grid_alignment(ws_hass, store, connection):
    """Forecast timestamps are snapped to 5-min grid."""
    await store.async_load()
    await store.async_save_room("room_a", {"thermostats": ["climate.trv1"]})

    coordinator = _make_analytics_coordinator(history_rows=[])
    ws_hass.data[DOMAIN]["coordinator"] = coordinator

    msg = {"id": 57, "type": "roommind/analytics/get", "area_id": "room_a"}
    await _get_analytics(ws_hass, connection, msg)

    result = connection.send_result.call_args[0][1]
    for f in result["forecast"]:
        assert f["ts"] % 300 == 0  # all timestamps on 5-min grid
        assert f["mode"] == "forecast"
        assert f["room_temp"] is None
        assert f["window_open"] is False


@pytest.mark.asyncio
async def test_analytics_mold_delta_from_live(ws_hass, store, connection):
    """Mold prevention delta is read from coordinator live state."""
    await store.async_load()
    await store.async_save_room(
        "room_a",
        {
            "thermostats": ["climate.trv1"],
            "comfort_temp": 21.0,
        },
    )

    coordinator = _make_analytics_coordinator(
        history_rows=[],
        rooms_live={"room_a": {"mold_prevention_delta": 2.0}},
    )
    ws_hass.data[DOMAIN]["coordinator"] = coordinator

    msg = {"id": 58, "type": "roommind/analytics/get", "area_id": "room_a"}
    await _get_analytics(ws_hass, connection, msg)

    result = connection.send_result.call_args[0][1]
    # Target forecast should include the mold delta
    assert result["forecast"][0]["target_temp"] == 23.0
    # Both sides go along so the chart can draw the target band ahead of now
    assert result["forecast"][0]["heat_target"] == 23.0
    assert result["forecast"][0]["cool_target"] is not None


@pytest.mark.asyncio
async def test_analytics_model_has_occupancy_sensors_true(ws_hass, store, connection):
    """Analytics model_info reports has_occupancy_sensors=True when room has occupancy sensors."""
    await store.async_load()
    await store.async_save_room(
        "room_a",
        {
            "thermostats": ["climate.trv1"],
            "occupancy_sensors": ["binary_sensor.room_a_occupancy"],
        },
    )

    est = _make_mock_estimator(model_dict={"Q_heat": 3.0, "Q_solar": 0.5, "Q_occupancy": 0.3})
    coordinator = _make_analytics_coordinator(history_rows=[], estimator=est)
    ws_hass.data[DOMAIN]["coordinator"] = coordinator

    msg = {"id": 60, "type": "roommind/analytics/get", "area_id": "room_a"}
    await _get_analytics(ws_hass, connection, msg)

    result = connection.send_result.call_args[0][1]
    assert result["model"]["has_occupancy_sensors"] is True
    assert "Q_occupancy" in result["model"]["model"]


@pytest.mark.asyncio
async def test_analytics_model_has_occupancy_sensors_false(ws_hass, store, connection):
    """Analytics model_info reports has_occupancy_sensors=False when no occupancy sensors configured."""
    await store.async_load()
    await store.async_save_room("room_a", {"thermostats": ["climate.trv1"]})

    est = _make_mock_estimator(model_dict={"Q_heat": 3.0, "Q_solar": 0.5, "Q_occupancy": 0.3})
    coordinator = _make_analytics_coordinator(history_rows=[], estimator=est)
    ws_hass.data[DOMAIN]["coordinator"] = coordinator

    msg = {"id": 61, "type": "roommind/analytics/get", "area_id": "room_a"}
    await _get_analytics(ws_hass, connection, msg)

    result = connection.send_result.call_args[0][1]
    assert result["model"]["has_occupancy_sensors"] is False
    assert "Q_occupancy" in result["model"]["model"]


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


def test_register_websocket_commands(hass):
    """async_register_websocket_commands registers all commands."""
    from unittest.mock import patch

    from custom_components.roommind.websocket_api import async_register_websocket_commands

    with patch("custom_components.roommind.websocket_api.websocket_api.async_register_command") as mock_reg:
        async_register_websocket_commands(hass)
        assert mock_reg.call_count == 17


@pytest.mark.asyncio
async def test_save_room_override_duration_roundtrip(ws_hass, store, connection):
    """The room's override duration is saved with the room."""
    await store.async_load()
    msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "kitchen",
        "thermostats": ["climate.kitchen"],
        "override_duration_mode": "minutes",
        "override_duration_minutes": 45,
    }
    await _save_room(ws_hass, connection, msg)
    room = connection.send_result.call_args[0][1]["room"]
    assert room["override_duration_mode"] == "minutes"
    assert room["override_duration_minutes"] == 45


@pytest.mark.parametrize(
    "field",
    [
        {"override_duration_mode": "forever"},
        {"override_duration_minutes": 4},
        {"override_duration_minutes": 1441},
    ],
)
def test_save_room_override_duration_invalid_rejected(field):
    import voluptuous as vol

    schema = websocket_save_room._ws_schema
    with pytest.raises(vol.Invalid):
        schema({"id": 1, "type": "roommind/rooms/save", "area_id": "kitchen", **field})


def test_save_room_ac_min_outdoor_reaches_the_heating_limit_range():
    import voluptuous as vol

    schema = websocket_save_room._ws_schema
    base = {"id": 1, "type": "roommind/rooms/save", "area_id": "kitchen"}
    assert schema({**base, "heat_source_ac_min_outdoor": 40})["heat_source_ac_min_outdoor"] == 40
    with pytest.raises(vol.Invalid):
        schema({**base, "heat_source_ac_min_outdoor": 41})


# ---------------------------------------------------------------------------
# Heating system type field tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_save_room_heating_system_type_accepted(ws_hass, store, connection):
    """heating_system_type is accepted in rooms/save schema."""
    await store.async_load()
    msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "kitchen",
        "thermostats": ["climate.kitchen"],
        "heating_system_type": "underfloor",
    }
    await _save_room(ws_hass, connection, msg)
    connection.send_result.assert_called_once()
    room = connection.send_result.call_args[0][1]["room"]
    assert room["heating_system_type"] == "underfloor"


@pytest.mark.asyncio
async def test_save_room_heating_system_type_empty(ws_hass, store, connection):
    """Empty string is a valid heating_system_type (default)."""
    await store.async_load()
    msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "bedroom",
        "thermostats": ["climate.bedroom"],
        "heating_system_type": "",
    }
    await _save_room(ws_hass, connection, msg)
    connection.send_result.assert_called_once()
    room = connection.send_result.call_args[0][1]["room"]
    assert room["heating_system_type"] == ""


@pytest.mark.asyncio
async def test_save_room_heating_system_type_radiator(ws_hass, store, connection):
    """'radiator' is a valid heating_system_type."""
    await store.async_load()
    msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "hallway",
        "thermostats": ["climate.hallway"],
        "heating_system_type": "radiator",
    }
    await _save_room(ws_hass, connection, msg)
    connection.send_result.assert_called_once()
    room = connection.send_result.call_args[0][1]["room"]
    assert room["heating_system_type"] == "radiator"


def test_save_room_heating_system_type_invalid_rejected():
    """Invalid heating_system_type value should be rejected by voluptuous schema."""
    import voluptuous as vol

    # Test the vol.In validator directly (matches the schema in websocket_api.py)
    validator = vol.In(["", "radiator", "underfloor"])
    with pytest.raises(vol.Invalid):
        validator("geothermal")
    # Valid values should pass
    assert validator("") == ""
    assert validator("radiator") == "radiator"
    assert validator("underfloor") == "underfloor"


@pytest.mark.asyncio
async def test_save_room_heating_system_type_defaults_empty(ws_hass, store, connection):
    """When heating_system_type is not provided, it defaults to empty string."""
    await store.async_load()
    msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "study",
        "thermostats": ["climate.study"],
    }
    await _save_room(ws_hass, connection, msg)
    connection.send_result.assert_called_once()
    room = connection.send_result.call_args[0][1]["room"]
    assert room.get("heating_system_type", "") == ""


# ---------------------------------------------------------------------------
# Override set: cool_only climate mode paths
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_override_set_boost_cool_only_uses_comfort_cool(ws_hass, store, connection):
    """Boost override in cool_only room uses comfort_cool temperature."""
    await store.async_load()
    await store.async_save_room("room1", {"climate_mode": "cool_only", "comfort_cool": 26.0})
    connection.send_result.reset_mock()

    msg = {
        "id": 1,
        "type": "roommind/override/set",
        "area_id": "room1",
        "override_type": "boost",
        "duration": 1.0,
    }
    await _override_set(ws_hass, connection, msg)

    room = store.get_room("room1")
    assert room["override_heat"] is None
    assert room["override_cool"] == 26.0


@pytest.mark.asyncio
async def test_override_set_eco_cool_only_uses_eco_cool(ws_hass, store, connection):
    """Eco override in cool_only room uses eco_cool temperature."""
    await store.async_load()
    await store.async_save_room("room1", {"climate_mode": "cool_only", "eco_cool": 29.0})
    connection.send_result.reset_mock()

    msg = {
        "id": 1,
        "type": "roommind/override/set",
        "area_id": "room1",
        "override_type": "eco",
        "duration": 1.0,
    }
    await _override_set(ws_hass, connection, msg)

    room = store.get_room("room1")
    assert room["override_heat"] is None
    assert room["override_cool"] == 29.0


@pytest.mark.asyncio
async def test_override_set_triggers_coordinator_refresh(ws_hass, store, connection):
    """override/set notifies coordinator via async_request_refresh."""
    await store.async_load()
    await store.async_save_room("kitchen", {})

    mock_coordinator = MagicMock()
    mock_coordinator.async_request_refresh = AsyncMock()
    ws_hass.data[DOMAIN]["coordinator"] = mock_coordinator

    msg = {
        "id": 1,
        "type": "roommind/override/set",
        "area_id": "kitchen",
        "override_type": "boost",
        "duration": 1.0,
    }
    await _override_set(ws_hass, connection, msg)

    mock_coordinator.async_request_refresh.assert_called_once()
    mock_coordinator.clear_override_seed.assert_called_once_with("kitchen")


@pytest.mark.asyncio
async def test_override_clear_nonexistent_room_errors(ws_hass, store, connection):
    """Clearing override on non-existent room sends an error."""
    await store.async_load()

    msg = {"id": 1, "type": "roommind/override/clear", "area_id": "does_not_exist"}
    await _override_clear(ws_hass, connection, msg)

    connection.send_error.assert_called_once()
    assert connection.send_error.call_args[0][1] == "not_found"


@pytest.mark.asyncio
async def test_override_clear_triggers_coordinator_refresh(ws_hass, store, connection):
    """override/clear notifies coordinator via async_request_refresh."""
    await store.async_load()
    await store.async_save_room("hall", {})

    mock_coordinator = MagicMock()
    mock_coordinator.async_request_refresh = AsyncMock()
    ws_hass.data[DOMAIN]["coordinator"] = mock_coordinator

    msg = {"id": 1, "type": "roommind/override/clear", "area_id": "hall"}
    await _override_clear(ws_hass, connection, msg)

    mock_coordinator.async_request_refresh.assert_called_once()
    mock_coordinator.clear_override_seed.assert_called_once_with("hall")


# ---------------------------------------------------------------------------
# Boost learning
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_boost_learning_no_coordinator_errors(ws_hass, store, connection):
    """boost_learning without coordinator sends an error."""
    from custom_components.roommind.websocket_api import websocket_boost_learning

    _boost_learning = websocket_boost_learning.__wrapped__.__wrapped__

    await store.async_load()
    # No coordinator in hass.data
    msg = {"id": 1, "type": "roommind/model/boost_learning", "area_id": "living_room"}
    await _boost_learning(ws_hass, connection, msg)

    connection.send_error.assert_called_once()
    assert connection.send_error.call_args[0][1] == "no_coordinator"


@pytest.mark.asyncio
async def test_boost_learning_success(ws_hass, store, connection):
    """boost_learning with coordinator boosts EKF and persists cooldown."""
    from custom_components.roommind.websocket_api import websocket_boost_learning

    _boost_learning = websocket_boost_learning.__wrapped__.__wrapped__

    await store.async_load()

    mock_coordinator = MagicMock()
    mock_coordinator.boost_learning = MagicMock(return_value=42)
    ws_hass.data[DOMAIN]["coordinator"] = mock_coordinator

    msg = {"id": 1, "type": "roommind/model/boost_learning", "area_id": "living_room"}
    await _boost_learning(ws_hass, connection, msg)

    mock_coordinator.boost_learning.assert_called_once_with("living_room")
    connection.send_result.assert_called_once_with(1, {"success": True, "n_observations": 42})
    assert store.get_settings()["boost_applied_at"] == {"living_room": 42}


@pytest.mark.asyncio
async def test_boost_learning_without_model_errors_and_stores_nothing(ws_hass, store, connection):
    """A room without a model has nothing to boost: error, no anchor."""
    from custom_components.roommind.websocket_api import websocket_boost_learning

    await store.async_load()
    mock_coordinator = MagicMock()
    mock_coordinator.boost_learning = MagicMock(return_value=None)
    ws_hass.data[DOMAIN]["coordinator"] = mock_coordinator

    msg = {"id": 1, "type": "roommind/model/boost_learning", "area_id": "living_room"}
    await websocket_boost_learning.__wrapped__.__wrapped__(ws_hass, connection, msg)

    assert connection.send_error.call_args[0][1] == "no_model"
    assert "boost_applied_at" not in store.get_settings()


@pytest.mark.asyncio
async def test_resets_and_delete_drop_the_boost_anchor(ws_hass, store, connection):
    """The anchor counts on the model; a reset or delete takes it along."""
    from custom_components.roommind.websocket_api import (
        websocket_delete_room,
        websocket_thermal_reset,
        websocket_thermal_reset_all,
    )

    await store.async_load()
    for area in ("a", "b", "c"):
        await store.async_save_room(area, {"thermostats": [f"climate.{area}"]})
    await store.async_save_settings({"boost_applied_at": {"a": 10, "b": 20, "c": 30}})
    ws_hass.data[DOMAIN]["coordinator"] = None

    await websocket_thermal_reset.__wrapped__.__wrapped__(ws_hass, connection, {"id": 1, "area_id": "b"})
    assert store.get_settings()["boost_applied_at"] == {"a": 10, "c": 30}
    await websocket_delete_room.__wrapped__.__wrapped__(ws_hass, connection, {"id": 2, "area_id": "a"})
    assert store.get_settings()["boost_applied_at"] == {"c": 30}
    await websocket_thermal_reset_all.__wrapped__.__wrapped__(ws_hass, connection, {"id": 3})
    assert store.get_settings()["boost_applied_at"] == {}
    # Nothing left: no further write
    await websocket_thermal_reset.__wrapped__.__wrapped__(ws_hass, connection, {"id": 4, "area_id": "c"})
    assert store.get_settings()["boost_applied_at"] == {}


# ── Cover schedule WS validation ───────────────────────────────────────


@pytest.mark.asyncio
async def test_save_room_with_cover_schedules(ws_hass, store, connection):
    """Cover schedules with valid entity_id are persisted."""
    await store.async_load()
    msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "sunroom",
        "thermostats": ["climate.sunroom"],
        "cover_schedules": [{"entity_id": "schedule.cover_day"}],
        "cover_schedule_selector_entity": "input_boolean.cover_mode",
        "covers_night_close": True,
        "covers_night_position": 10,
        "covers_window_hold": True,
    }
    await _save_room(ws_hass, connection, msg)
    connection.send_result.assert_called_once()
    room = connection.send_result.call_args[0][1]["room"]
    assert room["covers_window_hold"] is True
    assert room["cover_schedules"] == [{"entity_id": "schedule.cover_day"}]
    assert room["cover_schedule_selector_entity"] == "input_boolean.cover_mode"
    assert room["covers_night_close"] is True
    assert room["covers_night_position"] == 10


def test_save_room_cover_night_position_validation():
    """covers_night_position validated by schema: 0-100 range."""
    import voluptuous as vol

    validator = vol.All(vol.Coerce(int), vol.Range(min=0, max=100))
    assert validator(0) == 0
    assert validator(100) == 100
    assert validator(50) == 50
    with pytest.raises(vol.Invalid):
        validator(150)
    with pytest.raises(vol.Invalid):
        validator(-1)


@pytest.mark.asyncio
async def test_save_room_with_is_outdoor(ws_hass, store, connection):
    """Round-trip: save a room with is_outdoor=True and verify it persists."""
    await store.async_load()

    msg = {
        "id": 10,
        "type": "roommind/rooms/save",
        "area_id": "terrasse",
        "is_outdoor": True,
    }
    await _save_room(ws_hass, connection, msg)

    connection.send_result.assert_called_once()
    call_args = connection.send_result.call_args
    room = call_args[0][1]["room"]
    assert room["is_outdoor"] is True

    # Verify it persists in the store
    stored = store.get_room("terrasse")
    assert stored["is_outdoor"] is True


@pytest.mark.asyncio
async def test_save_room_valve_protection_exclude_roundtrip(ws_hass, store, connection):
    """Round-trip: valve_protection_exclude persists through WS save (#110)."""
    await store.async_load()

    msg = {
        "id": 10,
        "type": "roommind/rooms/save",
        "area_id": "living_room",
        "valve_protection_exclude": ["climate.boiler"],
    }
    await _save_room(ws_hass, connection, msg)

    connection.send_result.assert_called_once()
    room = connection.send_result.call_args[0][1]["room"]
    assert room["valve_protection_exclude"] == ["climate.boiler"]

    stored = store.get_room("living_room")
    assert stored["valve_protection_exclude"] == ["climate.boiler"]


@pytest.mark.asyncio
async def test_save_room_with_climate_control_enabled(ws_hass, store, connection):
    """Round-trip: climate_control_enabled persists through WS save."""
    await store.async_load()

    msg = {
        "id": 10,
        "type": "roommind/rooms/save",
        "area_id": "bedroom",
        "climate_control_enabled": False,
    }
    await _save_room(ws_hass, connection, msg)

    connection.send_result.assert_called_once()
    room = connection.send_result.call_args[0][1]["room"]
    assert room["climate_control_enabled"] is False

    stored = store.get_room("bedroom")
    assert stored["climate_control_enabled"] is False


@pytest.mark.asyncio
async def test_save_room_mold_overrides_roundtrip(ws_hass, store, connection):
    """Round-trip: per-room mold switch and prevention intensity persist through WS save."""
    await store.async_load()

    msg = {
        "id": 10,
        "type": "roommind/rooms/save",
        "area_id": "bedroom",
        "mold_enabled": False,
        "mold_prevention_intensity": "strong",
    }
    await _save_room(ws_hass, connection, msg)

    room = connection.send_result.call_args[0][1]["room"]
    assert room["mold_enabled"] is False
    assert room["mold_prevention_intensity"] == "strong"


def test_save_room_mold_prevention_intensity_rejects_unknown():
    """mold_prevention_intensity only takes the three levels or "" for the global one."""
    import voluptuous as vol

    from custom_components.roommind.websocket_api import websocket_save_room

    schema = websocket_save_room._ws_schema
    schema({"id": 1, "type": "roommind/rooms/save", "area_id": "x", "mold_prevention_intensity": ""})
    with pytest.raises(vol.Invalid):
        schema({"id": 1, "type": "roommind/rooms/save", "area_id": "x", "mold_prevention_intensity": "max"})


def test_save_room_cover_deploy_threshold_rejects_negative():
    """covers_deploy_threshold rejects negative values."""
    import voluptuous as vol

    validator = vol.All(vol.Coerce(float), vol.Range(min=0))
    assert validator(0) == 0.0
    assert validator(1.5) == 1.5
    assert validator(5.0) == 5.0
    with pytest.raises(vol.Invalid):
        validator(-1.0)
    with pytest.raises(vol.Invalid):
        validator(-0.1)


# ---------------------------------------------------------------------------
# Self-assignment guard (#86)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field,value",
    [
        ("thermostats", ["climate.roommind_living_room_override"]),
        ("acs", ["climate.roommind_living_room_override"]),
        ("temperature_sensor", "sensor.roommind_living_room_target_temp"),
        ("humidity_sensor", "sensor.roommind_living_room_mode"),
        ("window_sensors", ["binary_sensor.roommind_test"]),
        ("covers", ["cover.roommind_living_room_auto"]),
    ],
)
async def test_save_room_rejects_own_entities(ws_hass, store, connection, field, value):
    """Assigning RoomMind's own entities to a room is rejected."""
    await store.async_load()
    msg = {"id": 2, "type": "roommind/rooms/save", "area_id": "living_room", field: value}
    await _save_room(ws_hass, connection, msg)
    connection.send_error.assert_called_once()
    assert connection.send_error.call_args[0][1] == "invalid_entity"


@pytest.mark.asyncio
async def test_save_room_devices_duplicate_entity_rejected(ws_hass, store, connection):
    """Duplicate entity_ids in devices[] are rejected."""
    await store.async_load()
    msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "living_room",
        "devices": [
            {"entity_id": "climate.trv1", "type": "trv"},
            {"entity_id": "climate.trv1", "type": "ac"},
        ],
    }
    await _save_room(ws_hass, connection, msg)
    connection.send_error.assert_called_once()
    assert connection.send_error.call_args[0][1] == "duplicate_entity"


@pytest.mark.asyncio
async def test_save_room_allows_normal_entities(ws_hass, store, connection):
    """Normal (non-RoomMind) entities are accepted."""
    await store.async_load()
    msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "living_room",
        "thermostats": ["climate.living_room_trv"],
        "temperature_sensor": "sensor.living_room_temp",
    }
    await _save_room(ws_hass, connection, msg)
    connection.send_result.assert_called_once()
    connection.send_error.assert_not_called()


# ---------------------------------------------------------------------------
# Unified Device Model: devices field in WS save
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_save_room_with_devices_accepted(ws_hass, store, connection):
    """WS save with devices array is accepted and stored."""
    await store.async_load()
    msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "living_room",
        "devices": [
            {"entity_id": "climate.trv1", "type": "trv", "role": "auto", "heating_system_type": "radiator"},
            {"entity_id": "climate.ac1", "type": "ac", "role": "auto", "heating_system_type": ""},
        ],
    }
    await _save_room(ws_hass, connection, msg)
    connection.send_result.assert_called_once()
    room = connection.send_result.call_args[0][1]["room"]
    assert room["devices"] == [
        {"entity_id": "climate.trv1", "type": "trv", "role": "auto", "heating_system_type": "radiator"},
        {"entity_id": "climate.ac1", "type": "ac", "role": "auto", "heating_system_type": ""},
    ]
    # Legacy keys should be synced
    assert room["thermostats"] == ["climate.trv1"]
    assert room["acs"] == ["climate.ac1"]


@pytest.mark.asyncio
async def test_save_room_device_type_heat_pump_rejected(ws_hass, store, connection):
    """Sending type: 'heat_pump' in a device should be rejected by the WS schema.

    The voluptuous schema on the websocket_save_room handler only allows
    'trv' and 'ac'.  We rebuild the schema from the decorator definition
    and validate through it to ensure heat_pump is rejected at the WS layer.
    """
    import voluptuous as vol

    # Reproduce the device sub-schema from websocket_api.py
    device_schema = vol.Schema(
        {
            vol.Required("entity_id"): str,
            vol.Required("type"): vol.In(["trv", "ac"]),
            vol.Optional("role", default="auto"): vol.In(["primary", "secondary", "auto"]),
            vol.Optional("heating_system_type", default=""): vol.In(["", "radiator", "underfloor"]),
        }
    )
    save_room_schema = vol.Schema(
        {
            vol.Required("id"): int,
            vol.Required("type"): "roommind/rooms/save",
            vol.Required("area_id"): str,
            vol.Optional("devices"): [device_schema],
        },
        extra=vol.ALLOW_EXTRA,
    )

    msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "living_room",
        "devices": [
            {"entity_id": "climate.hp1", "type": "heat_pump", "role": "auto"},
        ],
    }

    with pytest.raises(vol.Invalid):
        save_room_schema(msg)


@pytest.mark.asyncio
async def test_save_room_devices_self_assignment_rejected(ws_hass, store, connection):
    """Self-assignment check rejects RoomMind's own entities in devices."""
    await store.async_load()
    msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "living_room",
        "devices": [
            {"entity_id": "climate.roommind_living_room_trv", "type": "trv"},
        ],
    }
    await _save_room(ws_hass, connection, msg)
    connection.send_error.assert_called_once()
    assert connection.send_error.call_args[0][1] == "invalid_entity"


@pytest.mark.asyncio
async def test_save_room_accepts_idle_action_low_for_trv(ws_hass, store, connection):
    """TRV with idle_action='low' is accepted and persisted."""
    await store.async_load()
    msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "living_room",
        "devices": [
            {"entity_id": "climate.trv1", "type": "trv", "role": "auto", "idle_action": "low"},
        ],
    }
    await _save_room(ws_hass, connection, msg)
    connection.send_result.assert_called_once()
    room = connection.send_result.call_args[0][1]["room"]
    assert any(d.get("idle_action") == "low" and d["entity_id"] == "climate.trv1" for d in room["devices"])


@pytest.mark.asyncio
async def test_save_room_rejects_ac_with_low_idle_action(ws_hass, store, connection):
    """idle_action='low' is not permitted on AC devices — they would cool continuously.

    Imports the real _validate_device_idle_action so the test catches any regression
    in the production validator, not a local copy.
    """
    import voluptuous as vol

    from custom_components.roommind.websocket_api import _validate_device_idle_action

    device_schema = vol.All(
        vol.Schema(
            {
                vol.Required("entity_id"): str,
                vol.Required("type"): vol.In(["trv", "ac"]),
                vol.Optional("role", default="auto"): vol.In(["primary", "secondary", "auto"]),
                vol.Optional("idle_action", default="off"): vol.In(["off", "fan_only", "setback", "low"]),
            }
        ),
        _validate_device_idle_action,
    )
    save_room_schema = vol.Schema(
        {
            vol.Required("id"): int,
            vol.Required("type"): "roommind/rooms/save",
            vol.Required("area_id"): str,
            vol.Optional("devices"): [device_schema],
        },
        extra=vol.ALLOW_EXTRA,
    )

    msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "living_room",
        "devices": [
            {"entity_id": "climate.ac1", "type": "ac", "role": "auto", "idle_action": "low"},
        ],
    }

    with pytest.raises(vol.Invalid):
        save_room_schema(msg)


@pytest.mark.asyncio
async def test_validate_device_idle_action_unit():
    """Direct unit test of the real validator — catches regressions if the function changes."""
    import voluptuous as vol

    from custom_components.roommind.websocket_api import _validate_device_idle_action

    # TRV + low is allowed
    assert _validate_device_idle_action({"type": "trv", "idle_action": "low"}) == {
        "type": "trv",
        "idle_action": "low",
    }
    # AC + off is allowed
    assert _validate_device_idle_action({"type": "ac", "idle_action": "off"}) == {
        "type": "ac",
        "idle_action": "off",
    }
    # AC + low is rejected
    with pytest.raises(vol.Invalid):
        _validate_device_idle_action({"type": "ac", "idle_action": "low"})


@pytest.mark.asyncio
async def test_save_room_rejects_unknown_idle_action(ws_hass, store, connection):
    """Schema rejects unknown idle_action values (regression guard)."""
    import voluptuous as vol

    device_schema = vol.Schema(
        {
            vol.Required("entity_id"): str,
            vol.Required("type"): vol.In(["trv", "ac"]),
            vol.Optional("idle_action", default="off"): vol.In(["off", "fan_only", "setback", "low"]),
        }
    )
    save_room_schema = vol.Schema(
        {
            vol.Required("id"): int,
            vol.Required("type"): "roommind/rooms/save",
            vol.Required("area_id"): str,
            vol.Optional("devices"): [device_schema],
        },
        extra=vol.ALLOW_EXTRA,
    )

    msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "living_room",
        "devices": [{"entity_id": "climate.trv1", "type": "trv", "idle_action": "sleep"}],
    }

    with pytest.raises(vol.Invalid):
        save_room_schema(msg)


# ---------------------------------------------------------------------------
# Compressor group validation tests (K3)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_save_settings_compressor_groups_valid(ws_hass, store, connection):
    """Saving valid compressor_groups succeeds and persists them."""
    await store.async_load()

    msg = {
        "id": 20,
        "type": "roommind/settings/save",
        "compressor_groups": [
            {
                "id": "outdoor1",
                "name": "Outdoor Unit 1",
                "members": ["climate.ac_living", "climate.ac_bedroom"],
                "min_run_minutes": 10,
                "min_off_minutes": 5,
            },
        ],
    }
    await _save_settings(ws_hass, connection, msg)

    connection.send_result.assert_called_once()
    result = connection.send_result.call_args[0][1]
    groups = result["settings"]["compressor_groups"]
    assert len(groups) == 1
    assert groups[0]["id"] == "outdoor1"
    assert groups[0]["members"] == ["climate.ac_living", "climate.ac_bedroom"]


@pytest.mark.asyncio
async def test_save_settings_compressor_groups_duplicate_member(ws_hass, store, connection):
    """Duplicate entity across compressor groups should be rejected."""
    await store.async_load()

    msg = {
        "id": 21,
        "type": "roommind/settings/save",
        "compressor_groups": [
            {
                "id": "group1",
                "name": "Group 1",
                "members": ["climate.ac_living"],
                "min_run_minutes": 5,
                "min_off_minutes": 5,
            },
            {
                "id": "group2",
                "name": "Group 2",
                "members": ["climate.ac_living"],
                "min_run_minutes": 5,
                "min_off_minutes": 5,
            },
        ],
    }
    await _save_settings(ws_hass, connection, msg)

    connection.send_error.assert_called_once()
    assert connection.send_error.call_args[0][1] == "duplicate_member"


@pytest.mark.asyncio
async def test_save_settings_compressor_groups_invalid_member(ws_hass, store, connection):
    """Non-climate entity in compressor group should be rejected."""
    await store.async_load()

    msg = {
        "id": 22,
        "type": "roommind/settings/save",
        "compressor_groups": [
            {
                "id": "group1",
                "name": "Group 1",
                "members": ["switch.pump_relay"],
                "min_run_minutes": 5,
                "min_off_minutes": 5,
            },
        ],
    }
    await _save_settings(ws_hass, connection, msg)

    connection.send_error.assert_called_once()
    assert connection.send_error.call_args[0][1] == "invalid_member"


# ---------------------------------------------------------------------------
# Compressor group master device validation tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_save_settings_compressor_master_entity_valid(ws_hass, store, connection):
    """Master entity saves successfully."""
    await store.async_load()

    msg = {
        "id": 30,
        "type": "roommind/settings/save",
        "compressor_groups": [
            {
                "id": "g1",
                "name": "Test",
                "members": ["climate.ac1"],
                "master_entity": "climate.boiler",
                "conflict_resolution": "heating_priority",
                "action_script": "",
            },
        ],
    }
    await _save_settings(ws_hass, connection, msg)

    connection.send_result.assert_called_once()
    result = connection.send_result.call_args[0][1]
    saved = result["settings"]["compressor_groups"][0]
    assert saved["master_entity"] == "climate.boiler"
    assert saved["conflict_resolution"] == "heating_priority"
    assert saved["action_script"] == ""


@pytest.mark.asyncio
async def test_save_settings_compressor_master_non_climate(ws_hass, store, connection):
    """Master entity must be a climate, switch or input_boolean entity."""
    await store.async_load()

    msg = {
        "id": 31,
        "type": "roommind/settings/save",
        "compressor_groups": [
            {
                "id": "g1",
                "name": "Test",
                "members": ["climate.ac1"],
                "master_entity": "light.boiler",
            },
        ],
    }
    await _save_settings(ws_hass, connection, msg)

    connection.send_error.assert_called_once()
    assert connection.send_error.call_args[0][1] == "invalid_master_entity"


@pytest.mark.asyncio
@pytest.mark.parametrize("master", ["switch.boiler", "input_boolean.boiler", "climate.boiler"])
async def test_save_settings_compressor_master_switch_and_setpoints(ws_hass, store, connection, master):
    """A switch or input_boolean can be the master; rooms needed, delays and setpoints are saved."""
    await store.async_load()
    group = {
        "id": "g1",
        "name": "Boiler",
        "members": ["climate.trv1"],
        "master_entity": master,
        "min_rooms": 2,
        "start_delay_seconds": 120,
        "run_on_seconds": 600,
        "on_temperature": 60,
        "off_temperature": 10,
        "off_mode": "temperature",
        "setpoint_source": "rooms",
    }
    validated = websocket_save_settings._ws_schema(
        {"id": 31, "type": "roommind/settings/save", "compressor_groups": [group]}
    )
    await _save_settings(ws_hass, connection, validated)

    connection.send_error.assert_not_called()
    saved = connection.send_result.call_args[0][1]["settings"]["compressor_groups"][0]
    assert saved["master_entity"] == master
    assert (saved["min_rooms"], saved["start_delay_seconds"], saved["run_on_seconds"]) == (2, 120, 600)
    assert (saved["on_temperature"], saved["off_temperature"], saved["off_mode"]) == (60.0, 10.0, "temperature")
    assert saved["setpoint_source"] == "rooms"


@pytest.mark.parametrize(
    "change",
    [
        {"min_rooms": 0},
        {"start_delay_seconds": 3601},
        {"run_on_seconds": -1},
        {"on_temperature": 95},
        {"off_temperature": 2},
        {"off_mode": "pause"},
        {"setpoint_source": "guess"},
    ],
)
def test_save_settings_compressor_master_options_invalid(change):
    import voluptuous as vol

    group = {"id": "g1", "name": "Boiler", "members": ["climate.trv1"], "master_entity": "switch.boiler", **change}
    with pytest.raises(vol.Invalid):
        websocket_save_settings._ws_schema({"id": 1, "type": "roommind/settings/save", "compressor_groups": [group]})


def test_save_settings_compressor_master_option_defaults():
    group = {"id": "g1", "name": "Boiler", "members": ["climate.trv1"]}
    validated = websocket_save_settings._ws_schema(
        {"id": 1, "type": "roommind/settings/save", "compressor_groups": [group]}
    )["compressor_groups"][0]
    assert validated["min_rooms"] == 1
    assert (validated["start_delay_seconds"], validated["run_on_seconds"]) == (0, 0)
    assert (validated["on_temperature"], validated["off_temperature"], validated["off_mode"]) == (None, None, "off")


@pytest.mark.asyncio
async def test_save_settings_compressor_master_in_own_members(ws_hass, store, connection):
    """Master entity cannot be a member of its own group."""
    await store.async_load()

    msg = {
        "id": 32,
        "type": "roommind/settings/save",
        "compressor_groups": [
            {
                "id": "g1",
                "name": "Test",
                "members": ["climate.boiler"],
                "master_entity": "climate.boiler",
            },
        ],
    }
    await _save_settings(ws_hass, connection, msg)

    connection.send_error.assert_called_once()
    assert connection.send_error.call_args[0][1] == "master_in_members"


@pytest.mark.asyncio
async def test_save_settings_compressor_master_in_other_members(ws_hass, store, connection):
    """Master entity cannot be a member of another group."""
    await store.async_load()

    msg = {
        "id": 33,
        "type": "roommind/settings/save",
        "compressor_groups": [
            {
                "id": "g1",
                "name": "G1",
                "members": ["climate.ac1"],
            },
            {
                "id": "g2",
                "name": "G2",
                "members": ["climate.ac2"],
                "master_entity": "climate.ac1",
            },
        ],
    }
    await _save_settings(ws_hass, connection, msg)

    connection.send_error.assert_called_once()
    assert connection.send_error.call_args[0][1] == "master_is_other_member"


@pytest.mark.asyncio
async def test_save_settings_compressor_duplicate_masters(ws_hass, store, connection):
    """Same master entity cannot be in multiple groups."""
    await store.async_load()

    msg = {
        "id": 34,
        "type": "roommind/settings/save",
        "compressor_groups": [
            {
                "id": "g1",
                "name": "G1",
                "members": ["climate.ac1"],
                "master_entity": "climate.boiler",
            },
            {
                "id": "g2",
                "name": "G2",
                "members": ["climate.ac2"],
                "master_entity": "climate.boiler",
            },
        ],
    }
    await _save_settings(ws_hass, connection, msg)

    connection.send_error.assert_called_once()
    assert connection.send_error.call_args[0][1] == "duplicate_master"


@pytest.mark.asyncio
async def test_save_settings_compressor_invalid_action_script(ws_hass, store, connection):
    """Action script must be a script entity."""
    await store.async_load()

    msg = {
        "id": 35,
        "type": "roommind/settings/save",
        "compressor_groups": [
            {
                "id": "g1",
                "name": "Test",
                "members": ["climate.ac1"],
                "action_script": "automation.foo",
            },
        ],
    }
    await _save_settings(ws_hass, connection, msg)

    connection.send_error.assert_called_once()
    assert connection.send_error.call_args[0][1] == "invalid_action_script"


@pytest.mark.asyncio
async def test_save_settings_compressor_valid_action_script(ws_hass, store, connection):
    """Valid action script saves successfully."""
    await store.async_load()

    msg = {
        "id": 36,
        "type": "roommind/settings/save",
        "compressor_groups": [
            {
                "id": "g1",
                "name": "Test",
                "members": ["climate.ac1"],
                "action_script": "script.boiler_control",
            },
        ],
    }
    await _save_settings(ws_hass, connection, msg)

    connection.send_result.assert_called_once()
    result = connection.send_result.call_args[0][1]
    saved = result["settings"]["compressor_groups"][0]
    assert saved["action_script"] == "script.boiler_control"


@pytest.mark.asyncio
async def test_save_settings_compressor_backward_compat(ws_hass, store, connection):
    """Groups without new fields save successfully (no validation errors)."""
    await store.async_load()

    msg = {
        "id": 37,
        "type": "roommind/settings/save",
        "compressor_groups": [
            {
                "id": "g1",
                "name": "Test",
                "members": ["climate.ac1"],
            },
        ],
    }
    await _save_settings(ws_hass, connection, msg)

    # No error — old-format groups pass validation
    connection.send_result.assert_called_once()
    result = connection.send_result.call_args[0][1]
    saved = result["settings"]["compressor_groups"][0]
    assert saved["id"] == "g1"
    # New fields not present (schema defaults only applied via decorator)
    assert "master_entity" not in saved or saved["master_entity"] == ""


# ---------------------------------------------------------------------------
# V11: Legacy-only save syncs devices
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_save_room_with_legacy_only_syncs_devices(ws_hass, store, connection):
    """Saving with thermostats/acs but NO devices key creates devices[] from legacy."""
    await store.async_load()

    msg = {
        "id": 30,
        "type": "roommind/rooms/save",
        "area_id": "legacy_room",
        "thermostats": ["climate.trv1"],
        "acs": ["climate.ac1"],
    }
    await _save_room(ws_hass, connection, msg)

    connection.send_result.assert_called_once()
    room = connection.send_result.call_args[0][1]["room"]

    # Store should have synthesized devices from legacy fields
    assert "devices" in room
    assert len(room["devices"]) == 2

    trv_devices = [d for d in room["devices"] if d["type"] == "trv"]
    ac_devices = [d for d in room["devices"] if d["type"] == "ac"]
    assert len(trv_devices) == 1
    assert trv_devices[0]["entity_id"] == "climate.trv1"
    assert len(ac_devices) == 1
    assert ac_devices[0]["entity_id"] == "climate.ac1"


# ---------------------------------------------------------------------------
# Diagnostics WS endpoint
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_diagnostics_returns_full_structure(ws_hass, store, connection):
    """roommind/diagnostics/get returns full integration diagnostics."""
    await store.async_load()

    # Mock config_entries.async_entries to return a fake config entry
    mock_entry = MagicMock()
    mock_entry.entry_id = "test_entry_id"
    ws_hass.config_entries = MagicMock()
    ws_hass.config_entries.async_entries = MagicMock(return_value=[mock_entry])

    # Wire up coordinator
    coordinator = MagicMock()
    coordinator.rooms = {}
    coordinator.outdoor_temp = 10.0
    coordinator.outdoor_humidity = 60.0
    coordinator._previous_modes = {}
    coordinator._mode_on_since = {}
    coordinator._last_valid_temps = {}
    coordinator._residual_tracker = MagicMock()
    coordinator._model_manager = MagicMock()
    coordinator._model_manager._estimators = {}
    coordinator._window_manager = MagicMock()
    coordinator._window_manager._states = {}
    coordinator._cover_orchestrator = MagicMock()
    coordinator._cover_orchestrator._cover_managers = {}
    coordinator._heat_source_states = {}
    coordinator._weather_manager = MagicMock()
    coordinator._weather_manager._outdoor_forecast = []
    coordinator._history_store = None
    coordinator._compressor_manager = MagicMock()
    coordinator._compressor_manager._groups = {}
    coordinator._compressor_manager._member_states = {}
    coordinator._valve_manager = MagicMock()
    coordinator._valve_manager._cycling = {}
    coordinator._valve_manager._last_actuation = {}
    ws_hass.data[DOMAIN]["coordinator"] = coordinator
    ws_hass.config = MagicMock()
    ws_hass.config.units = MagicMock()
    ws_hass.config.units.temperature_unit = "°C"

    await _get_diagnostics(ws_hass, connection, {"id": 1, "type": "roommind/diagnostics/get"})

    connection.send_result.assert_called_once()
    result = connection.send_result.call_args[0][1]
    assert "integration" in result
    assert "settings" in result
    assert "rooms" in result
    assert "outdoor" in result
    assert "presence" in result
    assert result["integration"]["domain"] == "roommind"


@pytest.mark.asyncio
async def test_get_diagnostics_no_config_entry(ws_hass, store, connection):
    """roommind/diagnostics/get returns error when no config entry exists."""
    ws_hass.config_entries = MagicMock()
    ws_hass.config_entries.async_entries = MagicMock(return_value=[])

    await _get_diagnostics(ws_hass, connection, {"id": 1, "type": "roommind/diagnostics/get"})

    connection.send_error.assert_called_once()
    assert connection.send_error.call_args[0][1] == "not_found"


@pytest.mark.asyncio
async def test_covers_clear_override_unknown_room(ws_hass, store, connection):
    await store.async_load()
    msg = {"id": 7, "type": "roommind/covers/clear_override", "area_id": "nope"}
    await _covers_clear_override(ws_hass, connection, msg)
    connection.send_error.assert_called_once()
    assert connection.send_error.call_args[0][1] == "not_found"


@pytest.mark.asyncio
async def test_covers_clear_override_success(ws_hass, store, connection):
    await store.async_load()
    await store.async_save_room("lr", {"covers": ["cover.lr"]})
    coordinator = MagicMock()
    coordinator.clear_cover_override = MagicMock()
    coordinator.async_request_refresh = AsyncMock()
    ws_hass.data[DOMAIN]["coordinator"] = coordinator
    msg = {"id": 8, "type": "roommind/covers/clear_override", "area_id": "lr"}
    await _covers_clear_override(ws_hass, connection, msg)
    coordinator.clear_cover_override.assert_called_once_with("lr")
    coordinator.async_request_refresh.assert_awaited_once()
    connection.send_result.assert_called_once_with(8, {"success": True})


# ---------------------------------------------------------------------------
# Coil dry (evaporator drying) schema tests (Task 2)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_coil_dry_device_schema_defaults():
    """Absent coil dry fields get their inherit defaults."""
    schema = websocket_save_room._ws_schema  # set by the websocket_command decorator
    result = schema(
        {
            "type": "roommind/rooms/save",
            "id": 1,
            "area_id": "living_room",
            "devices": [{"entity_id": "climate.ac", "type": "ac"}],
        }
    )
    dev = result["devices"][0]
    assert dev["coil_dry"] == "inherit"
    assert dev["coil_dry_minutes"] == 0
    assert dev["coil_dry_mode"] == ""
    assert dev["coil_dry_fan_mode"] == ""


@pytest.mark.asyncio
async def test_setpoint_offset_schema_default_and_range():
    """setpoint_offset defaults to 0.0 and is limited to -10..+10 (#369)."""
    import voluptuous as vol

    schema = websocket_save_room._ws_schema

    def _validate(device):
        return schema({"type": "roommind/rooms/save", "id": 1, "area_id": "lr", "devices": [device]})["devices"][0]

    assert _validate({"entity_id": "climate.ac", "type": "ac"})["setpoint_offset"] == 0.0
    assert _validate({"entity_id": "climate.ac", "type": "ac", "setpoint_offset": "1.5"})["setpoint_offset"] == 1.5
    assert _validate({"entity_id": "climate.ac", "type": "ac", "setpoint_offset": -5})["setpoint_offset"] == -5.0
    assert _validate({"entity_id": "climate.ac", "type": "ac", "setpoint_offset": -10})["setpoint_offset"] == -10.0
    assert _validate({"entity_id": "climate.trv", "type": "trv", "setpoint_offset": 8})["setpoint_offset"] == 8.0
    assert _validate({"entity_id": "climate.trv", "type": "trv", "setpoint_offset": 10})["setpoint_offset"] == 10.0
    with pytest.raises(vol.Invalid):
        _validate({"entity_id": "climate.ac", "type": "ac", "setpoint_offset": 10.5})
    with pytest.raises(vol.Invalid):
        _validate({"entity_id": "climate.ac", "type": "ac", "setpoint_offset": -10.5})


@pytest.mark.asyncio
async def test_coil_dry_rejects_on_for_trv():
    """A TRV has no evaporator coil."""
    import voluptuous as vol

    schema = websocket_save_room._ws_schema
    with pytest.raises(vol.Invalid):
        schema(
            {
                "type": "roommind/rooms/save",
                "id": 1,
                "area_id": "living_room",
                "devices": [{"entity_id": "climate.trv", "type": "trv", "coil_dry": "on"}],
            }
        )


@pytest.mark.asyncio
async def test_coil_dry_allows_off_for_trv():
    """'off' and 'inherit' are harmless on a TRV and must not be rejected."""
    schema = websocket_save_room._ws_schema
    result = schema(
        {
            "type": "roommind/rooms/save",
            "id": 1,
            "area_id": "living_room",
            "devices": [{"entity_id": "climate.trv", "type": "trv", "coil_dry": "off"}],
        }
    )
    assert result["devices"][0]["coil_dry"] == "off"


@pytest.mark.asyncio
async def test_validate_device_coil_dry_unit():
    """Direct unit test of the real validator — catches regressions if the function changes."""
    import voluptuous as vol

    from custom_components.roommind.websocket_api import _validate_device_coil_dry

    # TRV + off is allowed
    assert _validate_device_coil_dry({"type": "trv", "coil_dry": "off"}) == {
        "type": "trv",
        "coil_dry": "off",
    }
    # AC + on is allowed
    assert _validate_device_coil_dry({"type": "ac", "coil_dry": "on"}) == {
        "type": "ac",
        "coil_dry": "on",
    }
    # TRV + on is rejected
    with pytest.raises(vol.Invalid):
        _validate_device_coil_dry({"type": "trv", "coil_dry": "on"})


@pytest.mark.asyncio
async def test_coil_dry_settings_schema_ranges():
    """Out-of-range values are rejected."""
    import voluptuous as vol

    schema = websocket_save_settings._ws_schema
    schema({"type": "roommind/settings/save", "id": 1, "coil_dry_minutes": 60})
    with pytest.raises(vol.Invalid):
        schema({"type": "roommind/settings/save", "id": 1, "coil_dry_minutes": 61})
    with pytest.raises(vol.Invalid):
        schema({"type": "roommind/settings/save", "id": 1, "coil_dry_drain_minutes": 16})
    with pytest.raises(vol.Invalid):
        schema({"type": "roommind/settings/save", "id": 1, "coil_dry_mode": "heat"})
    # 0 is valid for drain (= phase disabled)
    schema({"type": "roommind/settings/save", "id": 1, "coil_dry_drain_minutes": 0})


@pytest.mark.asyncio
async def test_coil_dry_state_not_writable_via_ws():
    """coil_dry_state is server-side runtime state, clients must not set it."""
    import voluptuous as vol

    schema = websocket_save_settings._ws_schema
    with pytest.raises(vol.Invalid):
        schema({"type": "roommind/settings/save", "id": 1, "coil_dry_state": {}})


@pytest.mark.asyncio
async def test_save_settings_persists_coil_dry_keys(ws_hass, store, connection):
    """settings/save must actually persist coil_dry_* — schema acceptance alone is not enough.

    _SETTINGS_SAVE_FIELDS is a separate allowlist that filters msg into the changes
    dict handed to the store; a key can pass schema validation and still never reach
    storage if it is missing from that tuple.
    """
    await store.async_load()
    msg = {
        "id": 5,
        "type": "roommind/settings/save",
        "coil_dry_enabled": True,
        "coil_dry_minutes": 30,
        "coil_dry_mode": "dry",
        "coil_dry_fan_mode": "high",
        "coil_dry_min_cooling_minutes": 15,
        "coil_dry_drain_minutes": 5,
    }
    await _save_settings(ws_hass, connection, msg)

    connection.send_result.assert_called_once()
    settings = connection.send_result.call_args[0][1]["settings"]
    assert settings["coil_dry_enabled"] is True
    assert settings["coil_dry_minutes"] == 30
    assert settings["coil_dry_mode"] == "dry"
    assert settings["coil_dry_fan_mode"] == "high"
    assert settings["coil_dry_min_cooling_minutes"] == 15
    assert settings["coil_dry_drain_minutes"] == 5


@pytest.mark.asyncio
async def test_list_rooms_defaults_coil_dry_settings(ws_hass, store, connection):
    """rooms/list surfaces the six global coil dry settings with their documented defaults."""
    await store.async_load()

    msg = {"id": 1, "type": "roommind/rooms/list"}
    await _list_rooms(ws_hass, connection, msg)

    result = connection.send_result.call_args[0][1]
    assert result["coil_dry_enabled"] is False
    assert result["coil_dry_minutes"] == 20
    assert result["coil_dry_mode"] == "fan_only"
    assert result["coil_dry_fan_mode"] == "low"
    assert result["coil_dry_min_cooling_minutes"] == 10
    assert result["coil_dry_drain_minutes"] == 0


@pytest.mark.asyncio
async def test_list_rooms_surfaces_global_mold_settings(ws_hass, store, connection):
    """rooms/list carries the global mold switches the room detail needs for its per-room options."""
    await store.async_load()

    await _list_rooms(ws_hass, connection, {"id": 1, "type": "roommind/rooms/list"})

    result = connection.send_result.call_args[0][1]
    assert result["mold_detection_enabled"] is False
    assert result["mold_prevention_enabled"] is False
    assert result["mold_prevention_intensity"] == "medium"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("override_type", "climate_mode", "expected"),
    [
        ("eco", "auto", (17.0, 27.5)),
        ("boost", "auto", (21.5, 24.0)),
        ("eco", "heat_only", (17.0, None)),
        ("eco", "cool_only", (None, 27.5)),
        ("boost", "heat_only", (21.5, None)),
    ],
)
async def test_override_preset_resolves_to_band_per_climate_mode(
    ws_hass, store, connection, override_type, climate_mode, expected
):
    """Presets keep both sides in auto (never a single point, #284) and mask the unusable side."""
    await store.async_load()
    await _save_room(
        ws_hass,
        connection,
        {
            "id": 2,
            "type": "roommind/rooms/save",
            "area_id": "bed",
            "climate_mode": climate_mode,
            "comfort_heat": 21.5,
            "comfort_cool": 24.0,
            "eco_heat": 17.0,
            "eco_cool": 27.5,
        },
    )
    connection.send_result.reset_mock()

    await _override_set(
        ws_hass,
        connection,
        {"id": 3, "type": "roommind/override/set", "area_id": "bed", "override_type": override_type},
    )

    room = store.get_room("bed")
    assert (room["override_heat"], room["override_cool"]) == expected


@pytest.mark.asyncio
async def test_analytics_model_reports_solar_gain_now_and_today(ws_hass, store, connection):
    """Q_solar is a full-sun value; the panel also gets the current and today's clear-sky effect."""
    await store.async_load()
    await store.async_save_room("room_a", {"thermostats": ["climate.trv1"]})

    est = _make_mock_estimator(model_dict={"Q_heat": 3.0, "Q_solar": 2.0, "Q_occupancy": 0.3})
    est.get_model.return_value.Q_solar = 2.0
    coordinator = _make_analytics_coordinator(
        history_rows=[], estimator=est, rooms_live={"room_a": {"shading_factor": 0.5}}
    )
    coordinator._current_q_solar = 0.4
    ws_hass.data[DOMAIN]["coordinator"] = coordinator

    msg = {"id": 62, "type": "roommind/analytics/get", "area_id": "room_a"}
    with patch("custom_components.roommind.services.analytics_service.clear_sky_peak_today", return_value=0.3):
        await _get_analytics(ws_hass, connection, msg)

    model = connection.send_result.call_args[0][1]["model"]
    assert model["solar_gain_now"] == pytest.approx(0.4)
    assert model["solar_gain_today_max"] == pytest.approx(0.6)


@pytest.mark.asyncio
async def test_analytics_solar_gain_now_uses_the_sun_sensor(ws_hass, store, connection):
    """With a sun sensor the room's own input counts, already behind its covers (#303)."""
    await store.async_load()
    await store.async_save_room("room_a", {"thermostats": ["climate.trv1"]})

    est = _make_mock_estimator(model_dict={"Q_heat": 3.0, "Q_solar": 2.0, "Q_occupancy": 0.3})
    est.get_model.return_value.Q_solar = 2.0
    coordinator = _make_analytics_coordinator(
        history_rows=[], estimator=est, rooms_live={"room_a": {"shading_factor": 0.5, "solar_input": 0.15}}
    )
    coordinator._current_q_solar = 0.4
    ws_hass.data[DOMAIN]["coordinator"] = coordinator

    msg = {"id": 63, "type": "roommind/analytics/get", "area_id": "room_a"}
    await _get_analytics(ws_hass, connection, msg)

    model = connection.send_result.call_args[0][1]["model"]
    assert model["solar_gain_now"] == pytest.approx(0.3)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("system", "learned", "ac_heats", "expected"),
    [
        ("radiator", True, False, {"afterglow_k": 0.95, "afterglow_minutes": 23, "afterglow_learned": True}),
        ("", False, False, None),
        # a heat-capable AC: the room never learns its afterglow, no "not measured yet" for good
        ("radiator", False, True, None),
    ],
)
async def test_analytics_model_reports_the_afterglow(ws_hass, store, connection, system, learned, ac_heats, expected):
    """Radiator rooms: how far a regular run's stored heat lifts the room after the stop
    (learned scale and decay time), so the page shows why a room overshoots."""
    await store.async_load()
    await store.async_save_room(
        "room_a",
        {"devices": [{"entity_id": "climate.trv1", "type": "trv", "heating_system_type": system}]},
    )

    est = _make_mock_estimator(model_dict={"Q_heat": 1.95, "Q_solar": 0.0, "Q_occupancy": 0.0})
    est.get_model.return_value.Q_heat = 1.95
    est.get_model.return_value.Q_solar = 0.0
    est.residual_scale = 8.75
    est.residual_tau = 22.9
    est.residual_scale_n = 3 if learned else 0
    coordinator = _make_analytics_coordinator(
        history_rows=[], estimator=est, rooms_live={"room_a": {"shading_factor": 1.0}}
    )
    coordinator._current_q_solar = 0.0
    ws_hass.data[DOMAIN]["coordinator"] = coordinator

    msg = {"id": 63, "type": "roommind/analytics/get", "area_id": "room_a"}
    with (
        patch("custom_components.roommind.services.analytics_service.clear_sky_peak_today", return_value=0.0),
        patch("custom_components.roommind.services.analytics_service.check_acs_can_heat", return_value=ac_heats),
    ):
        await _get_analytics(ws_hass, connection, msg)

    model = connection.send_result.call_args[0][1]["model"]
    if expected is None:
        assert "afterglow_k" not in model
    else:
        assert {k: model[k] for k in expected} == pytest.approx(expected, abs=0.01)


def test_clear_sky_peak_today_follows_the_season():
    from datetime import datetime

    from custom_components.roommind.services.analytics_service import clear_sky_peak_today

    summer = clear_sky_peak_today(52.5, 13.4, datetime(2026, 6, 21, 9, tzinfo=UTC).timestamp())
    winter = clear_sky_peak_today(52.5, 13.4, datetime(2026, 1, 12, 9, tzinfo=UTC).timestamp())
    assert 0.7 < summer < 1.0
    assert winter < 0.4 * summer


def test_occupancy_eco_schema_range():
    """occupancy_eco_delay is limited to 5..240 minutes (#180)."""
    import voluptuous as vol

    schema = websocket_save_room._ws_schema
    base = {"type": "roommind/rooms/save", "id": 1, "area_id": "office"}
    result = schema({**base, "occupancy_eco_enabled": True, "occupancy_eco_delay": "30"})
    assert result["occupancy_eco_enabled"] is True
    assert result["occupancy_eco_delay"] == 30
    for bad in (0, 4, 241):
        with pytest.raises(vol.Invalid):
            schema({**base, "occupancy_eco_delay": bad})


@pytest.mark.asyncio
async def test_save_room_occupancy_eco_roundtrip(ws_hass, store, connection):
    await store.async_load()
    msg = {
        "id": 10,
        "type": "roommind/rooms/save",
        "area_id": "office",
        "occupancy_eco_enabled": True,
        "occupancy_eco_delay": 5,
    }
    await _save_room(ws_hass, connection, msg)
    stored = store.get_room("office")
    assert stored["occupancy_eco_enabled"] is True
    assert stored["occupancy_eco_delay"] == 5


@pytest.mark.asyncio
async def test_list_rooms_forwards_occupancy_vacant(ws_hass, store, connection):
    """The dashboard shows the empty-room icon from rooms/list (#180)."""
    await store.async_load()
    await _save_room(ws_hass, connection, {"id": 2, "type": "roommind/rooms/save", "area_id": "office"})
    mock_coordinator = MagicMock()
    mock_coordinator.rooms = {"office": {"occupancy_vacant": True}}
    mock_coordinator.async_request_refresh = AsyncMock()
    ws_hass.data[DOMAIN]["coordinator"] = mock_coordinator

    await _list_rooms(ws_hass, connection, {"id": 3, "type": "roommind/rooms/list"})

    rooms = connection.send_result.call_args[0][1]["rooms"]
    assert rooms["office"]["live"]["occupancy_vacant"] is True
    assert rooms["office"]["live"]["target_reason"] == ""


@pytest.mark.asyncio
async def test_save_room_preheat_switch_roundtrip(ws_hass, store, connection):
    """Per-room pre-heat switch (#478) is validated and stored."""
    import voluptuous as vol

    schema = websocket_save_room._ws_schema
    base = {"type": "roommind/rooms/save", "id": 1, "area_id": "bedroom"}
    assert schema({**base, "preheat_enabled": False})["preheat_enabled"] is False
    with pytest.raises(vol.Invalid):
        schema({**base, "preheat_enabled": "maybe"})

    await store.async_load()
    await _save_room(
        ws_hass, connection, {"id": 11, "type": "roommind/rooms/save", "area_id": "bedroom", "preheat_enabled": False}
    )
    assert store.get_room("bedroom")["preheat_enabled"] is False


def test_setback_auto_off_schema_has_no_default():
    """Opt-in per device (#255): absent stays absent, so stored devices keep their form."""
    import voluptuous as vol

    schema = websocket_save_room._ws_schema

    def _validate(device):
        return schema({"type": "roommind/rooms/save", "id": 1, "area_id": "lr", "devices": [device]})["devices"][0]

    assert "setback_auto_off" not in _validate({"entity_id": "climate.ac", "type": "ac", "idle_action": "setback"})
    on = _validate({"entity_id": "climate.ac", "type": "ac", "idle_action": "setback", "setback_auto_off": True})
    assert on["setback_auto_off"] is True
    with pytest.raises(vol.Invalid):
        _validate({"entity_id": "climate.ac", "type": "ac", "setback_auto_off": "yes"})


@pytest.mark.asyncio
async def test_analytics_reports_the_price_unit(ws_hass, store, connection):
    """The price panel labels its axis with the source's unit (ct/kWh, EUR/kWh, ...)."""
    await store.async_load()
    await store.async_save_room("room_a", {"thermostats": ["climate.trv1"]})
    await store.async_save_settings({"price_entity": "sensor.strompreis"})
    price_state = MagicMock()
    price_state.attributes = {"unit_of_measurement": "ct/kWh"}
    ws_hass.states.get = MagicMock(side_effect=lambda eid: price_state if eid == "sensor.strompreis" else None)
    coordinator = _make_analytics_coordinator(history_rows=[])
    ws_hass.data[DOMAIN]["coordinator"] = coordinator

    msg = {"id": 64, "type": "roommind/analytics/get", "area_id": "room_a"}
    await _get_analytics(ws_hass, connection, msg)

    assert connection.send_result.call_args[0][1]["price_unit"] == "ct/kWh"


@pytest.mark.asyncio
async def test_list_rooms_reports_the_heating_limit(ws_hass, store, connection):
    """The room pages need "No heating above" to know when an AC limit locks AC heating (#476)."""
    await store.async_load()
    await store.async_save_settings({"outdoor_heating_max": 18.5})

    await _list_rooms(ws_hass, connection, {"id": 65, "type": "roommind/rooms/list"})

    assert connection.send_result.call_args[0][1]["outdoor_heating_max"] == 18.5


@pytest.mark.asyncio
async def test_list_rooms_includes_recent_temps(ws_hass, store, connection):
    """The dashboard cards draw the short series from rooms/list."""
    from custom_components.roommind.managers.recent_temps import RecentTemps

    await store.async_load()
    await _save_room(
        ws_hass,
        connection,
        {"id": 2, "type": "roommind/rooms/save", "area_id": "kitchen", "thermostats": ["climate.kitchen_trv"]},
    )
    connection.send_result.reset_mock()
    mock_coordinator = MagicMock()
    mock_coordinator.rooms = {}
    mock_coordinator.async_request_refresh = AsyncMock()
    mock_coordinator.recent_temps = RecentTemps()
    mock_coordinator.recent_temps.add("kitchen", 1000.0, 20.5, 21.0)
    ws_hass.data[DOMAIN]["coordinator"] = mock_coordinator

    await _list_rooms(ws_hass, connection, {"id": 3, "type": "roommind/rooms/list"})

    room = connection.send_result.call_args[0][1]["rooms"]["kitchen"]
    assert room["live"]["recent_temps"] == [[1000, 20.5, 21.0]]


async def _save_sched_room(ws_hass, store, connection):
    await store.async_load()
    await _save_room(
        ws_hass,
        connection,
        {"id": 2, "type": "roommind/rooms/save", "area_id": "sched", "comfort_temp": 22.0, "eco_temp": 17.0},
    )
    connection.send_result.reset_mock()


@pytest.mark.asyncio
async def test_override_until_schedule_change_uses_next_block(ws_hass, store, connection):
    """A tap on the dashboard card holds until the schedule's next block boundary."""
    await _save_sched_room(ws_hass, store, connection)
    nxt = time.time() + 5000
    with patch("custom_components.roommind.websocket_api.next_schedule_change", return_value=nxt):
        await _override_set(
            ws_hass,
            connection,
            {
                "id": 3,
                "type": "roommind/override/set",
                "area_id": "sched",
                "override_type": "eco",
                "duration": 4,
                "until_schedule_change": True,
            },
        )
    assert store.get_room("sched")["override_until"] == nxt


@pytest.mark.asyncio
async def test_override_until_schedule_change_falls_back_to_duration(ws_hass, store, connection):
    """Without a schedule the given duration applies, never an indefinite override."""
    await _save_sched_room(ws_hass, store, connection)
    before = time.time()
    with patch("custom_components.roommind.websocket_api.next_schedule_change", return_value=None):
        await _override_set(
            ws_hass,
            connection,
            {
                "id": 3,
                "type": "roommind/override/set",
                "area_id": "sched",
                "override_type": "boost",
                "duration": 4,
                "until_schedule_change": True,
            },
        )
    until = store.get_room("sched")["override_until"]
    assert before + 4 * 3600 - 1 <= until <= time.time() + 4 * 3600 + 1


@pytest.mark.asyncio
async def test_override_until_schedule_change_ignores_past_boundary(ws_hass, store, connection):
    await _save_sched_room(ws_hass, store, connection)
    with patch("custom_components.roommind.websocket_api.next_schedule_change", return_value=time.time() - 10):
        await _override_set(
            ws_hass,
            connection,
            {
                "id": 3,
                "type": "roommind/override/set",
                "area_id": "sched",
                "override_type": "boost",
                "duration": 1,
                "until_schedule_change": True,
            },
        )
    assert store.get_room("sched")["override_until"] > time.time() + 3000


@pytest.mark.asyncio
async def test_list_rooms_passes_price_shift_to_the_hero(ws_hass, store, connection):
    """The hero's price line reads the shift and level from rooms/list."""
    await store.async_load()
    await _save_room(
        ws_hass,
        connection,
        {"id": 2, "type": "roommind/rooms/save", "area_id": "kitchen", "thermostats": ["climate.kitchen_trv"]},
    )
    connection.send_result.reset_mock()
    mock_coordinator = MagicMock()
    mock_coordinator.rooms = {
        "kitchen": {
            "price_level": "cheap",
            "price_shift_heat": 1.0,
            "price_shift_cool": 0.0,
            "preheat": {"mode": "heating", "target": 21.0, "at": 5},
            "setback": {"devices": ["climate.kitchen_ac"], "until": 1234.0},
        }
    }
    mock_coordinator.async_request_refresh = AsyncMock()
    mock_coordinator.recent_temps.get.return_value = []
    ws_hass.data[DOMAIN]["coordinator"] = mock_coordinator

    await _list_rooms(ws_hass, connection, {"id": 3, "type": "roommind/rooms/list"})

    live = connection.send_result.call_args[0][1]["rooms"]["kitchen"]["live"]
    assert live["price_level"] == "cheap"
    assert live["price_shift_heat"] == 1.0
    assert live["price_shift_cool"] == 0.0
    assert live["preheat"] == {"mode": "heating", "target": 21.0, "at": 5}
    assert live["setback"] == {"devices": ["climate.kitchen_ac"], "until": 1234.0}


@pytest.mark.asyncio
async def test_analytics_model_reports_which_gains_were_observed(ws_hass, store, connection):
    """A gain still at its start variance was never seen in the data: the tile must not show it as learned."""
    from custom_components.roommind.control.thermal_model import ThermalEKF

    await store.async_load()
    await store.async_save_room("room_a", {"thermostats": ["climate.trv1"]})
    P = [[0.0] * 6 for _ in range(6)]
    init = ThermalEKF._p_init_diag()
    for i in range(6):
        P[i][i] = init[i]
    P[4][4] = 2.0  # sun seen
    est = _make_mock_estimator(model_dict={"Q_heat": 3.0, "Q_solar": 0.5, "Q_occupancy": 0.3}, P=P)
    coordinator = _make_analytics_coordinator(history_rows=[], estimator=est)
    ws_hass.data[DOMAIN]["coordinator"] = coordinator

    await _get_analytics(ws_hass, connection, {"id": 63, "type": "roommind/analytics/get", "area_id": "room_a"})

    model = connection.send_result.call_args[0][1]["model"]
    assert model["solar_learned"] is True
    assert model["occupancy_learned"] is False


def test_air_quality_schema():
    """CO2 threshold 800..5000 ppm, VOC threshold free in the sensor unit, ventilation fan/switch/input_boolean (#267)."""
    import voluptuous as vol

    schema = websocket_save_room._ws_schema
    base = {"type": "roommind/rooms/save", "id": 1, "area_id": "office"}
    result = schema(
        {
            **base,
            "co2_sensor": "sensor.office_co2",
            "co2_threshold": "1200",
            "voc_sensor": "sensor.office_voc",
            "voc_threshold": 250,
            "ventilation_entity": "fan.office",
        }
    )
    assert result["co2_threshold"] == 1200
    assert result["voc_threshold"] == 250.0
    assert schema({**base, "voc_threshold": None})["voc_threshold"] is None
    for eid in ("", "switch.kwl_boost", "input_boolean.luefter"):
        assert schema({**base, "ventilation_entity": eid})["ventilation_entity"] == eid
    for bad in (
        {"co2_threshold": 799},
        {"co2_threshold": 5001},
        {"voc_threshold": 0},
        {"ventilation_entity": "climate.ac"},
    ):
        with pytest.raises(vol.Invalid):
            schema({**base, **bad})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field,value",
    [
        ("co2_sensor", "sensor.roommind_living_room_target_temp"),
        ("ventilation_entity", "switch.roommind_living_room_climate_control"),
    ],
)
async def test_save_room_rejects_own_air_quality_entities(ws_hass, store, connection, field, value):
    await store.async_load()
    await _save_room(ws_hass, connection, {"id": 2, "type": "roommind/rooms/save", "area_id": "office", field: value})
    assert connection.send_error.call_args[0][1] == "invalid_entity"


@pytest.mark.asyncio
async def test_save_room_air_quality_defaults_and_roundtrip(ws_hass, store, connection):
    await store.async_load()
    await _save_room(ws_hass, connection, {"id": 2, "type": "roommind/rooms/save", "area_id": "office"})
    stored = store.get_room("office")
    assert (stored["co2_sensor"], stored["co2_threshold"], stored["voc_threshold"], stored["ventilation_entity"]) == (
        "",
        1000,
        None,
        "",
    )
    msg = {
        "id": 3,
        "type": "roommind/rooms/save",
        "area_id": "office",
        "co2_sensor": "sensor.co2",
        "co2_threshold": 900,
    }
    await _save_room(ws_hass, connection, msg)
    stored = store.get_room("office")
    assert stored["co2_sensor"] == "sensor.co2" and stored["co2_threshold"] == 900


@pytest.mark.asyncio
async def test_list_rooms_forwards_air_quality(ws_hass, store, connection):
    """Hint, sensor rows and the dashboard card read the air quality from rooms/list (#267)."""
    await store.async_load()
    await _save_room(ws_hass, connection, {"id": 2, "type": "roommind/rooms/save", "area_id": "office"})
    mock_coordinator = MagicMock()
    mock_coordinator.rooms = {
        "office": {
            "co2": 1210.0,
            "voc": None,
            "air_quality_bad": True,
            "air_quality_reason": "co2",
            "ventilation_active": True,
        }
    }
    mock_coordinator.async_request_refresh = AsyncMock()
    ws_hass.data[DOMAIN]["coordinator"] = mock_coordinator

    await _list_rooms(ws_hass, connection, {"id": 3, "type": "roommind/rooms/list"})

    live = connection.send_result.call_args[0][1]["rooms"]["office"]["live"]
    assert {k: live[k] for k in ("co2", "voc", "air_quality_bad", "air_quality_reason", "ventilation_active")} == {
        "co2": 1210.0,
        "voc": None,
        "air_quality_bad": True,
        "air_quality_reason": "co2",
        "ventilation_active": True,
    }


@pytest.mark.asyncio
async def test_list_rooms_forwards_battery_problems(ws_hass, store, connection):
    """Hint in card and hero: devices with a low or empty battery (#229); none known = []."""
    await store.async_load()
    await _save_room(ws_hass, connection, {"id": 2, "type": "roommind/rooms/save", "area_id": "office"})
    await _save_room(ws_hass, connection, {"id": 3, "type": "roommind/rooms/save", "area_id": "bad"})
    issue = {"entity_id": "climate.office_trv", "name": "TRV", "state": "low", "level": 12}
    mock_coordinator = MagicMock()
    mock_coordinator.rooms = {"office": {"battery": [issue]}}
    mock_coordinator.async_request_refresh = AsyncMock()
    ws_hass.data[DOMAIN]["coordinator"] = mock_coordinator

    await _list_rooms(ws_hass, connection, {"id": 4, "type": "roommind/rooms/list"})

    rooms = connection.send_result.call_args[0][1]["rooms"]
    assert rooms["office"]["live"]["battery"] == [issue]
    assert rooms["bad"]["live"]["battery"] == []


@pytest.mark.asyncio
async def test_save_settings_battery_notify(ws_hass, store, connection):
    """Battery messages are off unless switched on, the switch is stored (#229)."""
    await store.async_load()
    await _save_settings(
        ws_hass, connection, {"id": 30, "type": "roommind/settings/save", "battery_notify_enabled": True}
    )
    assert connection.send_result.call_args[0][1]["settings"]["battery_notify_enabled"] is True


def test_humidity_schema():
    """Limits in % RH, dehumidifier/humidifier as humidifier/switch/input_boolean (#518, #526)."""
    import voluptuous as vol

    schema = websocket_save_room._ws_schema
    base = {"type": "roommind/rooms/save", "id": 1, "area_id": "bath"}
    result = schema(
        {
            **base,
            "humidity_max": "65",
            "humidity_min": 35,
            "dehumidifier_entity": "humidifier.cellar",
            "humidifier_entity": "switch.plug",
        }
    )
    assert result["humidity_max"] == 65.0 and result["humidity_min"] == 35.0
    assert schema({**base, "humidity_max": None, "humidity_min": None})["humidity_max"] is None
    for eid in ("", "input_boolean.dehum"):
        assert schema({**base, "dehumidifier_entity": eid})["dehumidifier_entity"] == eid
    for bad in (
        {"humidity_max": 39},
        {"humidity_max": 91},
        {"humidity_min": 19},
        {"humidity_min": 61},
        {"dehumidifier_entity": "fan.bath"},
        {"humidifier_entity": "climate.ac"},
    ):
        with pytest.raises(vol.Invalid):
            schema({**base, **bad})


@pytest.mark.asyncio
async def test_save_room_humidity_defaults_and_roundtrip(ws_hass, store, connection):
    await store.async_load()
    await _save_room(ws_hass, connection, {"id": 2, "type": "roommind/rooms/save", "area_id": "bath"})
    stored = store.get_room("bath")
    assert [stored[k] for k in ("humidity_max", "humidity_min", "dehumidifier_entity", "humidifier_entity")] == [
        None,
        None,
        "",
        "",
    ]
    await _save_room(
        ws_hass,
        connection,
        {
            "id": 3,
            "type": "roommind/rooms/save",
            "area_id": "bath",
            "humidity_max": 70,
            "dehumidifier_entity": "switch.d",
        },
    )
    connection.send_error.assert_not_called()
    stored = store.get_room("bath")
    assert stored["humidity_max"] == 70 and stored["dehumidifier_entity"] == "switch.d"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "first,second",
    [
        ({"humidity_max": 50}, {"humidity_min": 41}),  # the second field alone, against the stored one
        ({"humidity_min": 45}, {"humidity_max": 54}),
        ({}, {"humidity_max": 50, "humidity_min": 45}),
    ],
)
async def test_save_room_limits_keep_their_gap(ws_hass, store, connection, first, second):
    await store.async_load()
    await _save_room(ws_hass, connection, {"id": 2, "type": "roommind/rooms/save", "area_id": "bath", **first})
    connection.send_error.assert_not_called()
    await _save_room(ws_hass, connection, {"id": 3, "type": "roommind/rooms/save", "area_id": "bath", **second})
    assert connection.send_error.call_args[0][1] == "invalid_format"


@pytest.mark.asyncio
async def test_save_room_limits_with_the_gap_and_cleared_ones_pass(ws_hass, store, connection):
    await store.async_load()
    for i, fields in enumerate(
        ({"humidity_max": 50}, {"humidity_min": 40}, {"humidity_max": None}, {"humidity_min": 55})
    ):
        await _save_room(ws_hass, connection, {"id": i, "type": "roommind/rooms/save", "area_id": "bath", **fields})
    connection.send_error.assert_not_called()
    assert store.get_room("bath")["humidity_min"] == 55


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fields",
    [
        {"ventilation_entity": "switch.plug", "dehumidifier_entity": "switch.plug"},
        {"dehumidifier_entity": "switch.plug", "humidifier_entity": "switch.plug"},
        {"ventilation_entity": "fan.ceiling", "room_fan_entity": "fan.ceiling"},
    ],
)
async def test_save_room_one_role_per_entity(ws_hass, store, connection, fields):
    await store.async_load()
    await _save_room(ws_hass, connection, {"id": 2, "type": "roommind/rooms/save", "area_id": "bath", **fields})
    assert connection.send_error.call_args[0][1] == "invalid_entity"


@pytest.mark.asyncio
async def test_save_room_one_role_per_entity_against_the_stored_room(ws_hass, store, connection):
    await store.async_load()
    msg = {"type": "roommind/rooms/save", "area_id": "bath"}
    await _save_room(ws_hass, connection, {**msg, "id": 2, "ventilation_entity": "switch.plug"})
    await _save_room(ws_hass, connection, {**msg, "id": 3, "humidifier_entity": "switch.plug"})
    assert connection.send_error.call_args[0][1] == "invalid_entity"


_FURNACE = {"entity_id": "climate.furnace", "type": "ac"}
_DAMPER = {"devices": [{**_FURNACE, "damper_entities": ["switch.vent"]}]}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "first,second,ok",
    [
        ({"ventilation_entity": "switch.plug"}, {"dehumidifier_entity": "switch.plug"}, False),
        ({"dehumidifier_entity": "switch.plug"}, {"humidifier_entity": "switch.plug"}, False),
        ({"humidifier_entity": "switch.plug"}, {"ventilation_entity": "switch.plug"}, False),
        ({"dehumidifier_entity": "switch.plug"}, {"dehumidifier_entity": "switch.plug"}, True),
        ({"ventilation_entity": "fan.hall"}, {"ventilation_entity": "fan.hall"}, True),
        ({"room_fan_entity": "fan.hall"}, {"ventilation_entity": "fan.hall"}, False),
        ({"dehumidifier_entity": "switch.plug"}, {"room_fan_entity": "switch.plug"}, False),
        ({"room_fan_entity": "fan.hall"}, {"room_fan_entity": "fan.hall"}, True),
        (_DAMPER, {"dehumidifier_entity": "switch.vent"}, False),
        ({"ventilation_entity": "switch.vent"}, _DAMPER, False),
        (_DAMPER, _DAMPER, True),
        ({"covers": ["cover.vent"]}, {"devices": [{**_FURNACE, "damper_entities": ["cover.vent"]}]}, False),
    ],
)
async def test_save_room_one_role_per_entity_across_rooms(ws_hass, store, connection, first, second, ok):
    """Ventilation and humidity devices run on two controllers: one switch keeps one role everywhere."""
    await store.async_load()
    msg = {"type": "roommind/rooms/save"}
    await _save_room(ws_hass, connection, {**msg, "id": 2, "area_id": "bath", **first})
    connection.send_error.assert_not_called()
    await _save_room(ws_hass, connection, {**msg, "id": 3, "area_id": "hall", **second})
    if ok:
        connection.send_error.assert_not_called()
    else:
        assert connection.send_error.call_args[0][1] == "invalid_entity"


async def _command(ws_hass, connection, handler, msg):
    connection.send_result.reset_mock()
    connection.send_error.reset_mock()
    msg = handler._ws_schema({"id": 9, "entity_id": "climate.furnace", **msg})
    await handler.__wrapped__.__wrapped__(ws_hass, connection, msg)
    return connection.send_result.call_args[0][1] if connection.send_result.called else None


async def _device_rooms(ws_hass, connection, *rooms):
    msg = {"type": "roommind/devices/rooms", "rooms": list(rooms)}
    return await _command(ws_hass, connection, websocket_device_rooms, msg)


async def _update_device(ws_hass, connection, area_id, **kw):
    msg = {"type": "roommind/devices/update", "area_id": area_id, **kw}
    return await _command(ws_hass, connection, websocket_update_device, msg)


@pytest.mark.asyncio
async def test_a_device_moves_in_and_out_without_touching_the_rest_of_the_room(ws_hass, store, connection):
    await store.async_load()
    await store.async_save_room("kitchen", {"devices": [{**_FURNACE, "idle_action": "setback"}]})
    own = {**_FURNACE, "role": "secondary", "damper_entities": ["cover.duct"]}
    await store.async_save_room(
        "bedroom",
        {
            "devices": [own, {"entity_id": "climate.trv", "type": "trv"}],
            "valve_protection_exclude": ["climate.furnace"],
        },
    )
    gone = await _device_rooms(ws_hass, connection, {"area_id": "bedroom", "device": None})
    assert gone["removed"][0]["device"]["damper_entities"] == ["cover.duct"]
    assert gone["removed"][0]["valve_protection_exclude"] is True
    assert store.get_room("bedroom")["valve_protection_exclude"] == []
    # Another tab adds a device before the undo
    devices = store.get_room("bedroom")["devices"]
    await store.async_save_room("bedroom", {"devices": [*devices, {"entity_id": "climate.new", "type": "ac"}]})

    await _device_rooms(ws_hass, connection, *gone["removed"])
    room = store.get_room("bedroom")
    assert [d["entity_id"] for d in room["devices"]] == ["climate.trv", "climate.new", "climate.furnace"]
    back = room["devices"][-1]
    assert (back["role"], back["damper_entities"], back["idle_action"]) == ("secondary", ["cover.duct"], "setback")
    assert room["valve_protection_exclude"] == ["climate.furnace"]


@pytest.mark.asyncio
async def test_a_furnace_gets_all_its_rooms_at_once(ws_hass, store, connection):
    await store.async_load()
    await store.async_save_room("kitchen", {"temperature_sensor": "sensor.own", "comfort_heat": 22.0})
    result = await _device_rooms(
        ws_hass,
        connection,
        {"area_id": "kitchen", "device": _FURNACE, "temperature_sensor": "sensor.area"},
        {"area_id": "bedroom", "device": _FURNACE, "temperature_sensor": "sensor.bedroom"},
        {"area_id": "hall", "device": _FURNACE},
    )
    assert result == {"changed": ["kitchen", "bedroom", "hall"], "removed": []}
    rooms = store.get_rooms()
    assert all(r["devices"][0]["entity_id"] == "climate.furnace" for r in rooms.values())
    # What a room has already stays, a new one starts with the defaults
    assert (rooms["kitchen"]["temperature_sensor"], rooms["kitchen"]["comfort_heat"]) == ("sensor.own", 22.0)
    assert (rooms["bedroom"]["temperature_sensor"], rooms["bedroom"]["comfort_heat"]) == ("sensor.bedroom", 21.0)
    assert rooms["hall"]["temperature_sensor"] == ""

    gone = await _device_rooms(ws_hass, connection, *({"area_id": a, "device": None} for a in rooms))
    assert [r["area_id"] for r in gone["removed"]] == ["kitchen", "bedroom", "hall"]
    assert not any(r["devices"] for r in store.get_rooms().values())
    assert store.get_room("bedroom")["temperature_sensor"] == "sensor.bedroom"


@pytest.mark.asyncio
async def test_one_refused_room_keeps_the_device_out_of_all(ws_hass, store, connection):
    await store.async_load()
    await store.async_save_room("bath", {"ventilation_entity": "switch.vent"})
    before = store.get_rooms()
    bad = {**_FURNACE, "damper_entities": ["switch.vent"]}
    assert (
        await _device_rooms(
            ws_hass, connection, {"area_id": "hall", "device": _FURNACE}, {"area_id": "cellar", "device": bad}
        )
        is None
    )
    assert connection.send_error.call_args[0][1] == "invalid_entity"
    assert store.get_rooms() == before


@pytest.mark.asyncio
async def test_moving_a_device_twice_or_wrongly_changes_nothing(ws_hass, store, connection):
    await store.async_load()
    await store.async_save_room("kitchen", {"devices": [{**_FURNACE, "role": "primary"}]})
    before = store.get_rooms()
    nothing = {"changed": [], "removed": []}
    assert await _device_rooms(ws_hass, connection, {"area_id": "kitchen", "device": _FURNACE}) == nothing
    assert await _device_rooms(ws_hass, connection, {"area_id": "hall", "device": None}) == nothing
    # A sensor picked for a room that has the device already is no repetition
    kitchen = {"area_id": "kitchen", "device": _FURNACE, "temperature_sensor": "sensor.kitchen"}
    assert (await _device_rooms(ws_hass, connection, kitchen))["changed"] == ["kitchen"]
    assert await _device_rooms(ws_hass, connection, {**kitchen, "temperature_sensor": "sensor.x"}) == nothing
    before["kitchen"]["temperature_sensor"] = "sensor.kitchen"
    assert store.get_rooms() == before
    hall = {"area_id": "hall", "device": _FURNACE}
    other = {"area_id": "hall", "device": {"entity_id": "climate.other", "type": "ac"}}
    for rooms in ([other], [hall, hall]):
        assert await _device_rooms(ws_hass, connection, *rooms) is None
        assert connection.send_error.call_args[0][1] == "invalid_format"
    assert store.get_rooms() == before


@pytest.mark.asyncio
async def test_a_device_change_reaches_every_room_but_not_its_dampers(ws_hass, store, connection):
    await store.async_load()
    trv = {"entity_id": "climate.trv", "type": "trv"}
    await store.async_save_room("kitchen", {"devices": [trv, {**_FURNACE, "max_boost": 4.0}]})
    await store.async_save_room("bedroom", {"devices": [_FURNACE]})
    changes = {"idle_action": "setback", "max_boost": None, "damper_entities": ["cover.duct"]}
    assert await _update_device(ws_hass, connection, "bedroom", changes=changes) == {"success": True}
    kitchen, bedroom = (store.get_room(a)["devices"] for a in ("kitchen", "bedroom"))
    assert [d["entity_id"] for d in kitchen] == ["climate.trv", "climate.furnace"]
    assert (kitchen[1]["idle_action"], bedroom[0]["idle_action"]) == ("setback", "setback")
    assert "max_boost" not in kitchen[1] and "max_boost" not in bedroom[0]
    assert bedroom[0]["damper_entities"] == ["cover.duct"] and "damper_entities" not in kitchen[1]


@pytest.mark.asyncio
async def test_a_device_change_ends_different_settings_left_in_its_rooms(ws_hass, store, connection):
    """Stored apart by an older release: the panel shows one value for all, so all get it."""
    await store.async_load()
    for area in ("kitchen", "bedroom", "bath"):
        await store.async_save_room(area, {"devices": [_FURNACE]})
    store._data["bedroom"]["devices"] = [{**_FURNACE, "setpoint_mode": "proportional", "role": "secondary"}]
    store._data["kitchen"]["devices"] = [{**_FURNACE, "setpoint_mode": "direct"}]
    await _update_device(ws_hass, connection, "kitchen", changes={"setpoint_mode": "direct", "role": "primary"})
    devices = {a: r["devices"][0] for a, r in store.get_rooms().items()}
    assert {d["setpoint_mode"] for d in devices.values()} == {"direct"}
    assert [devices[a]["role"] for a in ("kitchen", "bedroom", "bath")] == ["primary", "secondary", "auto"]
    # Even the type: what the named room's device takes must not fail in another room
    trv = {"devices": [{"entity_id": "climate.furnace", "type": "trv"}], "thermostats": ["climate.furnace"], "acs": []}
    store._data["kitchen"].update(trv)
    await _update_device(ws_hass, connection, "kitchen", changes={"idle_action": "low"})
    connection.send_error.assert_not_called()
    assert {(d["type"], d["idle_action"]) for r in store.get_rooms().values() for d in r["devices"]} == {("trv", "low")}


@pytest.mark.asyncio
async def test_a_device_in_several_rooms_refreshes_once(ws_hass, store, connection):
    await store.async_load()
    coordinator = MagicMock(async_room_added=AsyncMock())
    ws_hass.data[DOMAIN]["coordinator"] = coordinator
    await _device_rooms(ws_hass, connection, *({"area_id": a, "device": _FURNACE} for a in ("kitchen", "hall")))
    coordinator.async_room_added.assert_awaited_once()
    assert [r["area_id"] for r in coordinator.async_room_added.await_args[0]] == ["kitchen", "hall"]


@pytest.mark.asyncio
async def test_a_device_change_is_checked_like_a_room_save(ws_hass, store, connection):
    await store.async_load()
    await store.async_save_room("kitchen", {"devices": [_FURNACE]})
    before = store.get_rooms()
    for area, changes, code in (
        ("hall", {"idle_action": "off"}, "not_found"),
        ("kitchen", {"idle_action": "low"}, "invalid_format"),
        ("kitchen", {"nonsense": 1}, "invalid_format"),
        ("kitchen", {"damper_entities": ["switch.roommind_x"]}, "invalid_format"),
    ):
        assert await _update_device(ws_hass, connection, area, changes=changes) is None
        assert connection.send_error.call_args[0][1] == code
    assert store.get_rooms() == before


@pytest.mark.asyncio
async def test_valve_protection_is_set_for_every_room_of_the_device(ws_hass, store, connection):
    await store.async_load()
    for area in ("kitchen", "bedroom"):
        await store.async_save_room(area, {"devices": [{"entity_id": "climate.furnace", "type": "trv"}]})
    await store.async_save_room("hall", {"devices": [{"entity_id": "climate.trv", "type": "trv"}]})
    await _update_device(ws_hass, connection, "kitchen", valve_protection_exclude=True)
    excluded = {a: r["valve_protection_exclude"] for a, r in store.get_rooms().items()}
    assert excluded == {"kitchen": ["climate.furnace"], "bedroom": ["climate.furnace"], "hall": []}
    await _update_device(ws_hass, connection, "kitchen", valve_protection_exclude=False)
    assert not any(r["valve_protection_exclude"] for r in store.get_rooms().values())


@pytest.mark.asyncio
async def test_save_room_device_class_only_checked_for_the_field_sent(ws_hass, store, connection):
    """A humidifier that reports its class only later must not block other saves of the room."""
    from types import SimpleNamespace

    await store.async_load()
    msg = {"type": "roommind/rooms/save", "area_id": "bath"}
    ws_hass.states.get = lambda eid: SimpleNamespace(state="off", attributes={})
    await _save_room(ws_hass, connection, {**msg, "id": 2, "dehumidifier_entity": "humidifier.unit"})
    ws_hass.states.get = lambda eid: SimpleNamespace(state="off", attributes={"device_class": "humidifier"})
    await _save_room(ws_hass, connection, {**msg, "id": 3, "comfort_heat": 22.0})
    connection.send_error.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field,device_class,ok",
    [
        ("dehumidifier_entity", "dehumidifier", True),
        ("dehumidifier_entity", "humidifier", False),
        ("humidifier_entity", "dehumidifier", False),
        ("humidifier_entity", "humidifier", True),
        ("humidifier_entity", None, True),
    ],
)
async def test_save_room_humidifier_direction_from_its_device_class(
    ws_hass, store, connection, field, device_class, ok
):
    from types import SimpleNamespace

    await store.async_load()
    ws_hass.states.get = lambda eid: SimpleNamespace(state="off", attributes={"device_class": device_class})
    await _save_room(
        ws_hass, connection, {"id": 2, "type": "roommind/rooms/save", "area_id": "bath", field: "humidifier.unit"}
    )
    if ok:
        connection.send_error.assert_not_called()
    else:
        assert connection.send_error.call_args[0][1] == "invalid_entity"


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["dehumidifier_entity", "humidifier_entity"])
async def test_save_room_rejects_own_humidity_entities(ws_hass, store, connection, field):
    await store.async_load()
    msg = {"id": 2, "type": "roommind/rooms/save", "area_id": "bath", field: "switch.roommind_bath_climate_control"}
    await _save_room(ws_hass, connection, msg)
    assert connection.send_error.call_args[0][1] == "invalid_entity"


@pytest.mark.asyncio
async def test_sun_sensor_roundtrip_and_live_status(ws_hass, store, connection):
    """The sun sensor is a plain room field; rooms/list carries what RoomMind makes of it (#303)."""
    await store.async_load()
    await _save_room(ws_hass, connection, {"id": 2, "type": "roommind/rooms/save", "area_id": "office"})
    assert store.get_room("office")["solar_sensor"] == ""
    msg = {"id": 3, "type": "roommind/rooms/save", "area_id": "office", "solar_sensor": "sensor.office_lux"}
    await _save_room(ws_hass, connection, msg)
    assert store.get_room("office")["solar_sensor"] == "sensor.office_lux"

    status = {"kind": "illuminance", "state": "learning", "position": None}
    mock_coordinator = MagicMock()
    mock_coordinator.rooms = {"office": {"solar_sensor": status}}
    mock_coordinator.async_request_refresh = AsyncMock()
    ws_hass.data[DOMAIN]["coordinator"] = mock_coordinator
    await _list_rooms(ws_hass, connection, {"id": 4, "type": "roommind/rooms/list"})
    assert connection.send_result.call_args[0][1]["rooms"]["office"]["live"]["solar_sensor"] == status


@pytest.mark.asyncio
async def test_save_room_rejects_own_entity_as_sun_sensor(ws_hass, store, connection):
    await store.async_load()
    msg = {
        "id": 2,
        "type": "roommind/rooms/save",
        "area_id": "office",
        "solar_sensor": "sensor.roommind_living_room_target_temp",
    }
    await _save_room(ws_hass, connection, msg)
    assert connection.send_error.call_args[0][1] == "invalid_entity"


@pytest.mark.asyncio
async def test_list_rooms_forwards_humidity_control(ws_hass, store, connection):
    await store.async_load()
    await _save_room(ws_hass, connection, {"id": 2, "type": "roommind/rooms/save", "area_id": "bath"})
    keys = (
        "humidity_high",
        "humidity_low",
        "humidity_ventilate",
        "humidity_vent_blocked",
        "dehumidifier_active",
        "humidifier_active",
        "ac_dry_active",
    )
    mock_coordinator = MagicMock()
    mock_coordinator.rooms = {"bath": dict.fromkeys(keys, True)}
    mock_coordinator.async_request_refresh = AsyncMock()
    ws_hass.data[DOMAIN]["coordinator"] = mock_coordinator

    await _list_rooms(ws_hass, connection, {"id": 3, "type": "roommind/rooms/list"})

    live = connection.send_result.call_args[0][1]["rooms"]["bath"]["live"]
    assert {k: live[k] for k in keys} == dict.fromkeys(keys, True)


# ── Admin-only commands and non-admin room saves ───────────────────────


@pytest.mark.parametrize(
    "handler_name",
    [
        "websocket_delete_room",
        "websocket_save_settings",
        "websocket_thermal_reset",
        "websocket_thermal_reset_all",
        "websocket_boost_learning",
        "websocket_get_diagnostics",
        "websocket_device_rooms",
        "websocket_update_device",
    ],
)
def test_configuration_commands_need_an_admin(handler_name):
    """A non-admin user is turned away before the handler runs."""
    from homeassistant.exceptions import Unauthorized

    from custom_components.roommind import websocket_api as ws

    conn = MagicMock()
    conn.user.is_admin = False
    hass = MagicMock()
    with pytest.raises(Unauthorized):
        getattr(ws, handler_name)(hass, conn, {"id": 1, "type": "x", "area_id": "a"})
    hass.async_create_background_task.assert_not_called()


@pytest.fixture
def user_connection(connection):
    connection.user.is_admin = False
    return connection


@pytest.mark.asyncio
async def test_non_admin_saves_what_the_card_changes(ws_hass, store, user_connection):
    """Targets, climate mode and control of an existing room stay open for the dashboard card."""
    await store.async_load()
    await store.async_save_room("living", {"thermostats": ["climate.living"]})

    msg = {
        "id": 5,
        "type": "roommind/rooms/save",
        "area_id": "living",
        "comfort_heat": 22.0,
        "eco_cool": 28.0,
        "climate_mode": "heat_only",
        "climate_control_enabled": False,
    }
    await _save_room(ws_hass, user_connection, msg)

    user_connection.send_error.assert_not_called()
    room = store.get_room("living")
    assert room["comfort_heat"] == 22.0
    assert room["climate_mode"] == "heat_only"
    assert room["climate_control_enabled"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fields",
    [
        {"ventilation_entity": "switch.anything"},
        {"devices": []},
        {"comfort_heat": 22.0, "window_sensors": ["binary_sensor.w"]},
    ],
)
async def test_non_admin_cannot_change_the_room_setup(ws_hass, store, user_connection, fields):
    """Every other field stays with the admins, also when sent next to a card field."""
    await store.async_load()
    await store.async_save_room("living", {"thermostats": ["climate.living"]})
    before = dict(store.get_room("living"))

    await _save_room(ws_hass, user_connection, {"id": 6, "area_id": "living", **fields})

    assert user_connection.send_error.call_args.args[1] == "unauthorized"
    assert store.get_room("living") == before


@pytest.mark.asyncio
async def test_non_admin_cannot_create_a_room(ws_hass, store, user_connection):
    await store.async_load()

    await _save_room(ws_hass, user_connection, {"id": 7, "area_id": "new_room", "comfort_heat": 21.0})

    assert user_connection.send_error.call_args.args[1] == "unauthorized"
    assert store.get_room("new_room") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("area_id", ["nonexistent", "../../tmp/x"])
async def test_analytics_for_an_unknown_room_is_not_found(ws_hass, store, connection, area_id):
    """No history file is read for an id that is no stored room."""
    await store.async_load()

    with patch("custom_components.roommind.websocket_api.build_analytics_data") as build:
        await _get_analytics(ws_hass, connection, {"id": 8, "area_id": area_id})

    build.assert_not_called()
    assert connection.send_error.call_args.args[1] == "not_found"


@pytest.mark.parametrize("value", [4.9, 35.1, "nan", "inf", -40])
@pytest.mark.parametrize("field", ["comfort_temp", "eco_temp", "comfort_heat", "comfort_cool", "eco_heat", "eco_cool"])
def test_room_targets_stay_within_the_climate_entity_limits(field, value):
    """5-35 °C like the room climate entity; nan/inf never reach the controller."""
    import voluptuous as vol

    schema = websocket_save_room._ws_schema
    with pytest.raises(vol.Invalid):
        schema({"type": "roommind/rooms/save", "id": 1, "area_id": "a", field: value})
    assert schema({"type": "roommind/rooms/save", "id": 1, "area_id": "a", field: 35})[field] == 35.0


@pytest.mark.parametrize("side", ["heat", "cool"])
def test_custom_override_stays_within_the_climate_entity_limits(side):
    import voluptuous as vol

    schema = websocket_override_set._ws_schema
    base = {"type": "roommind/override/set", "id": 1, "area_id": "a", "override_type": "custom"}
    for value in (4.9, 35.1, "nan"):
        with pytest.raises(vol.Invalid):
            schema({**base, side: value})
    assert schema({**base, side: 5})[side] == 5.0


@pytest.mark.asyncio
async def test_save_room_room_fan_fields(ws_hass, store, connection):
    """Room fan (#266): fan/switch/input_boolean and heat/cool/both; stored, defaults for new rooms."""
    await store.async_load()
    msg = {"type": "roommind/rooms/save", "area_id": "living"}
    await _save_room(ws_hass, connection, {**msg, "id": 2, "comfort_heat": 21.0})
    assert store.get_room("living")["room_fan_entity"] == ""
    assert store.get_room("living")["room_fan_mode"] == "both"
    await _save_room(ws_hass, connection, {**msg, "id": 3, "room_fan_entity": "fan.ceiling", "room_fan_mode": "heat"})
    connection.send_error.assert_not_called()
    assert store.get_room("living")["room_fan_entity"] == "fan.ceiling"
    assert store.get_room("living")["room_fan_mode"] == "heat"


@pytest.mark.asyncio
async def test_save_room_ac_dry_enabled(ws_hass, store, connection):
    """AC dry switch (#440): on for new rooms, stored when switched off."""
    import voluptuous as vol

    await store.async_load()
    msg = {"type": "roommind/rooms/save", "area_id": "living"}
    await _save_room(ws_hass, connection, {**msg, "id": 2, "comfort_heat": 21.0})
    assert store.get_room("living")["ac_dry_enabled"] is True
    await _save_room(ws_hass, connection, {**msg, "id": 3, "ac_dry_enabled": False})
    connection.send_error.assert_not_called()
    assert store.get_room("living")["ac_dry_enabled"] is False
    with pytest.raises(vol.Invalid):
        websocket_save_room._ws_schema({**msg, "id": 4, "ac_dry_enabled": "maybe"})


def test_room_fan_schema():
    """Room fan (#266): fan/switch/input_boolean, mode heat/cool/both."""
    import voluptuous as vol

    schema = websocket_save_room._ws_schema
    base = {"type": "roommind/rooms/save", "id": 1, "area_id": "living"}
    for eid in ("", "fan.ceiling", "switch.plug", "input_boolean.fan"):
        assert schema({**base, "room_fan_entity": eid})["room_fan_entity"] == eid
    for mode in ("heat", "cool", "both"):
        assert schema({**base, "room_fan_mode": mode})["room_fan_mode"] == mode
    for bad in ({"room_fan_entity": "climate.living"}, {"room_fan_mode": "dry"}, {"room_fan_mode": ""}):
        with pytest.raises(vol.Invalid):
            schema({**base, **bad})


@pytest.mark.asyncio
async def test_save_room_room_fan_rejects_own_entity(ws_hass, store, connection):
    await store.async_load()
    msg = {"id": 2, "type": "roommind/rooms/save", "area_id": "living"}
    await _save_room(ws_hass, connection, {**msg, "room_fan_entity": "switch.roommind_living_climate_control"})
    connection.send_error.assert_called_once()


@pytest.mark.asyncio
async def test_away_temperature_schema():
    """presence_away_action accepts "away"; a room takes away levels in range, or null for eco."""
    import voluptuous as vol

    settings = websocket_save_settings._ws_schema
    assert (
        settings({"id": 1, "type": "roommind/settings/save", "presence_away_action": "away"})["presence_away_action"]
        == "away"
    )
    room = websocket_save_room._ws_schema
    base = {"id": 1, "type": "roommind/rooms/save", "area_id": "lr"}
    assert room({**base, "away_heat": "16"})["away_heat"] == 16.0
    assert room({**base, "away_heat": None, "away_cool": None})["away_cool"] is None
    with pytest.raises(vol.Invalid):
        room({**base, "away_heat": float("nan")})


@pytest.mark.asyncio
async def test_save_room_stores_away_levels(ws_hass, store, connection):
    await store.async_load()
    await _save_room(ws_hass, connection, {"id": 1, "type": "roommind/rooms/save", "area_id": "lr", "away_heat": 16.0})
    assert store.get_room("lr")["away_heat"] == 16.0
    await _save_room(ws_hass, connection, {"id": 2, "type": "roommind/rooms/save", "area_id": "lr", "away_heat": None})
    assert store.get_room("lr")["away_heat"] is None


@pytest.mark.asyncio
async def test_save_settings_compressor_master_option_defaults_are_not_stored(ws_hass, store, connection):
    """Groups without the master options stay readable for older releases."""
    await store.async_load()
    group = {"id": "g1", "name": "Boiler", "members": ["climate.trv1"], "master_entity": "switch.boiler"}
    validated = websocket_save_settings._ws_schema(
        {
            "id": 32,
            "type": "roommind/settings/save",
            "compressor_groups": [{**group, "min_rooms": 1, "run_on_seconds": 0}],
        }
    )
    await _save_settings(ws_hass, connection, validated)
    saved = store.get_settings()["compressor_groups"][0]
    for key in MASTER_OPTION_DEFAULTS:
        assert key not in saved


@pytest.mark.asyncio
async def test_save_settings_compressor_master_not_roommind_itself(ws_hass, store, connection):
    """RoomMind's own switches cannot be a main device: idle would switch RoomMind off."""
    await store.async_load()
    group = {"id": "g1", "name": "G", "members": ["climate.trv1"], "master_entity": "switch.roommind_climate_control"}
    validated = websocket_save_settings._ws_schema(
        {"id": 33, "type": "roommind/settings/save", "compressor_groups": [group]}
    )
    await _save_settings(ws_hass, connection, validated)
    assert connection.send_error.call_args[0][1] == "invalid_master_entity"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("platform", "master", "error"),
    [
        ("roommind", "switch.climate_control_own", True),
        ("template", "switch.roommind_boiler", False),
        (None, "switch.roommind_climate_control", True),
        (None, "switch.boiler", False),
    ],
)
async def test_save_settings_master_blocked_by_registry_platform(ws_hass, store, connection, platform, master, error):
    """The registry decides which entities are RoomMind's own; the name prefix only without an entry."""
    await store.async_load()
    registry = MagicMock()
    registry.async_get.return_value = MagicMock(platform=platform) if platform else None
    group = {"id": "g1", "name": "G", "members": ["climate.trv1"], "master_entity": master}
    validated = websocket_save_settings._ws_schema(
        {"id": 34, "type": "roommind/settings/save", "compressor_groups": [group]}
    )
    with patch("custom_components.roommind.websocket_api.er.async_get", return_value=registry):
        await _save_settings(ws_hass, connection, validated)
    assert connection.send_error.called is error


@pytest.mark.asyncio
async def test_setback_offset_schema_optional_and_range():
    """setback_offset has no default and is limited to 0..10 K (D490/D594)."""
    import voluptuous as vol

    schema = websocket_save_room._ws_schema

    def _validate(device):
        return schema({"type": "roommind/rooms/save", "id": 1, "area_id": "lr", "devices": [device]})["devices"][0]

    trv = {"entity_id": "climate.trv", "type": "trv", "idle_action": "setback"}
    assert "setback_offset" not in _validate(trv)
    assert _validate({**trv, "setback_offset": None})["setback_offset"] is None
    assert _validate({**trv, "setback_offset": "0"})["setback_offset"] == 0.0
    for bad in (-0.5, 10.5):
        with pytest.raises(vol.Invalid):
            _validate({**trv, "setback_offset": bad})


@pytest.mark.asyncio
async def test_max_boost_schema_optional_and_range():
    """max_boost has no default and is limited to 2..15 K (#601)."""
    import voluptuous as vol

    schema = websocket_save_room._ws_schema

    def _validate(device):
        return schema({"type": "roommind/rooms/save", "id": 1, "area_id": "lr", "devices": [device]})["devices"][0]

    assert "max_boost" not in _validate({"entity_id": "climate.ac", "type": "ac"})
    assert _validate({"entity_id": "climate.ac", "type": "ac", "max_boost": None})["max_boost"] is None
    assert _validate({"entity_id": "climate.ac", "type": "ac", "max_boost": "2.5"})["max_boost"] == 2.5
    for bad in (1.5, 15.5):
        with pytest.raises(vol.Invalid):
            _validate({"entity_id": "climate.ac", "type": "ac", "max_boost": bad})


async def _save_mixed_source_room(ws_hass, store, connection, area_id="living"):
    """Create a full-control room eligible for source forcing."""
    await store.async_load()
    await _save_room(
        ws_hass,
        connection,
        {
            "id": 2,
            "type": "roommind/rooms/save",
            "area_id": area_id,
            "thermostats": ["climate.trv"],
            "acs": ["climate.ac"],
            "temperature_sensor": "sensor.room_temp",
        },
    )
    connection.send_error.assert_not_called()
    connection.send_result.reset_mock()


@pytest.mark.asyncio
async def test_heat_source_override_set_and_clear(ws_hass, store, connection):
    await _save_mixed_source_room(ws_hass, store, connection)
    await _override_set(
        ws_hass,
        connection,
        {"id": 3, "area_id": "living", "override_type": "boost", "permanent": True},
    )
    await _heat_source_override_set(
        ws_hass,
        connection,
        {"id": 4, "area_id": "living", "source": "ac", "duration": 2},
    )
    room = store.get_room("living")
    assert room["heat_source_override"] == "ac"
    assert room["heat_source_override_until"] > time.time()

    await _heat_source_override_clear(ws_hass, connection, {"id": 5, "area_id": "living"})
    room = store.get_room("living")
    assert room["heat_source_override"] is None
    assert room["heat_source_override_until"] is None
    # Restoring the source program does not clear the independent temperature hold.
    assert room["override_type"] == "boost"
    assert room["override_heat"] is not None


@pytest.mark.asyncio
async def test_heat_source_auto_override_can_be_permanent(ws_hass, store, connection):
    await _save_mixed_source_room(ws_hass, store, connection)
    await _heat_source_override_set(
        ws_hass,
        connection,
        {"id": 3, "area_id": "living", "source": "auto", "permanent": True},
    )
    room = store.get_room("living")
    assert room["heat_source_override"] == "auto"
    assert room["heat_source_override_until"] is None


@pytest.mark.asyncio
async def test_forced_source_requires_mixed_full_control_room(ws_hass, store, connection):
    await store.async_load()
    await _save_room(
        ws_hass,
        connection,
        {"id": 2, "type": "roommind/rooms/save", "area_id": "empty"},
    )
    await _heat_source_override_set(
        ws_hass,
        connection,
        {"id": 3, "area_id": "empty", "source": "radiators", "duration": 1},
    )
    assert connection.send_error.call_args.args[1] == "invalid"
    assert store.get_room("empty").get("heat_source_override") is None


@pytest.mark.parametrize(
    ("climate_mode", "source"),
    [("cool_only", "radiators"), ("cool_only", "auto")],
)
@pytest.mark.asyncio
async def test_heat_source_override_rejects_incompatible_climate_modes(
    ws_hass, store, connection, climate_mode, source
):
    await _save_mixed_source_room(ws_hass, store, connection)
    await _save_room(
        ws_hass,
        connection,
        {
            "id": 3,
            "type": "roommind/rooms/save",
            "area_id": "living",
            "climate_mode": climate_mode,
        },
    )
    await _heat_source_override_set(
        ws_hass,
        connection,
        {"id": 4, "area_id": "living", "source": source, "duration": 1},
    )
    assert connection.send_error.call_args.args[1] == "invalid"
    assert store.get_room("living").get("heat_source_override") is None


@pytest.mark.asyncio
async def test_heat_source_override_ac_allowed_in_heat_only(ws_hass, store, connection):
    await _save_mixed_source_room(ws_hass, store, connection)
    await _save_room(
        ws_hass,
        connection,
        {"id": 3, "type": "roommind/rooms/save", "area_id": "living", "climate_mode": "heat_only"},
    )
    await _heat_source_override_set(
        ws_hass,
        connection,
        {"id": 4, "area_id": "living", "source": "ac", "duration": 1},
    )
    connection.send_error.assert_not_called()
    assert store.get_room("living")["heat_source_override"] == "ac"


@pytest.mark.asyncio
async def test_save_room_heat_source_schedules(ws_hass, store, connection):
    await store.async_load()
    await _save_room(
        ws_hass,
        connection,
        {
            "id": 2,
            "type": "roommind/rooms/save",
            "area_id": "living",
            "heat_source_schedules": [{"entity_id": "schedule.sources"}],
            "heat_source_schedule_selector_entity": "input_number.source_program",
        },
    )
    room = store.get_room("living")
    assert room["heat_source_schedules"] == [{"entity_id": "schedule.sources"}]
    assert room["heat_source_schedule_selector_entity"] == "input_number.source_program"
