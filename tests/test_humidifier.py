"""Room humidifier entity: state, action, target, modes and the overrides it writes."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.components.humidifier import HumidifierAction, HumidifierDeviceClass
from homeassistant.components.humidifier.const import MODE_COMFORT, MODE_ECO, MODE_NORMAL

from custom_components.roommind.const import DOMAIN, OVERRIDE_BOOST
from custom_components.roommind.humidifier import (
    MODE_MANUAL,
    RoomMindRoomHumidifier,
    _create_room_humidifiers,
    async_setup_entry,
)


class _Store:
    def __init__(self, room: dict, settings: dict | None = None) -> None:
        self.room = room
        self.settings = settings or {}
        self.async_update_room = AsyncMock(side_effect=self._update)

    async def _update(self, _area: str, changes: dict) -> None:
        self.room.update(changes)

    def get_room(self, _area: str) -> dict:
        return self.room

    def get_rooms(self) -> dict:
        return {"bath": self.room}

    def get_settings(self) -> dict:
        return self.settings


def _entity(room: dict, live: dict | None = None, settings: dict | None = None):
    store = _Store(room, settings)
    hass = MagicMock()
    hass.data = {DOMAIN: {"store": store}}
    hass.config.time_zone = "UTC"
    coordinator = MagicMock()
    coordinator.hass = hass
    coordinator.data = {"rooms": {"bath": live or {}}}
    coordinator.async_request_refresh = AsyncMock()
    coordinator.async_turn_room_off = AsyncMock()
    ent = RoomMindRoomHumidifier(coordinator, "bath")
    ent.hass = hass
    ent.async_write_ha_state = MagicMock()
    return ent, store, coordinator


BOTH = {"humidifier_entity": "humidifier.h", "dehumidifier_entity": "humidifier.d", "display_name": "Bath"}


def test_state_and_action():
    ent, _, _ = _entity({**BOTH, "humidity_min": 40, "humidity_max": 60}, {"current_humidity": 45})
    assert ent.name == "Bath Humidity"
    assert ent.device_class == HumidifierDeviceClass.HUMIDIFIER
    assert ent.is_on
    assert ent.current_humidity == 45.0
    assert ent.mode == MODE_NORMAL
    assert ent.action == HumidifierAction.IDLE
    assert ent.extra_state_attributes["humidity_mode"] == "auto"
    ent.coordinator.data["rooms"]["bath"]["humidity_action"] = "humidifying"
    assert ent.action == HumidifierAction.HUMIDIFYING
    ent.coordinator.data["rooms"]["bath"]["humidity_action"] = "dehumidifying"
    assert ent.action == HumidifierAction.DRYING
    assert ent.target_humidity is not None


def test_off_states():
    ent, _, _ = _entity({**BOTH, "is_outdoor": True})
    assert not ent.is_on and ent.action == HumidifierAction.OFF
    ent, _, _ = _entity({**BOTH, "humidity_min": 40}, settings={"climate_control_active": False})
    assert not ent.is_on
    ent, _, _ = _entity({"humidity_min": 40})
    ent.coordinator.data = {}
    assert ent.action == HumidifierAction.IDLE
    assert ent.current_humidity is None


@pytest.mark.parametrize(
    ("room", "cls"),
    [
        ({"dehumidifier_entity": "humidifier.d"}, HumidifierDeviceClass.DEHUMIDIFIER),
        ({**BOTH, "humidity_mode": "dehumidify_only"}, HumidifierDeviceClass.DEHUMIDIFIER),
        ({"humidifier_entity": "humidifier.h"}, HumidifierDeviceClass.HUMIDIFIER),
    ],
)
def test_device_class(room, cls):
    assert _entity(room)[0].device_class == cls


def test_target_by_mode():
    assert _entity({**BOTH, "humidity_mode": "dehumidify_only", "humidity_max": 58})[0].target_humidity == 58.0
    assert _entity({**BOTH, "humidity_mode": "humidify_only", "humidity_min": 42})[0].target_humidity == 42.0
    ent, _, _ = _entity({**BOTH, "humidity_min": 40, "humidity_max": 60}, {"humidity_action": "dehumidifying"})
    assert ent.target_humidity == 60.0


@pytest.mark.asyncio
async def test_set_humidity_writes_an_override():
    ent, store, coord = _entity({**BOTH, "humidity_min": 40, "humidity_max": 60})
    await ent.async_set_humidity(48)
    assert store.room["override_humidify"] == 48.0
    assert store.room["override_dehumidify"] >= 48.0
    coord.async_request_refresh.assert_awaited()
    ent, store, _ = _entity({"dehumidifier_entity": "humidifier.d"})
    await ent.async_set_humidity(55)
    assert store.room["override_dehumidify"] == 55.0 and store.room["override_humidify"] is None
    ent, store, _ = _entity({"humidifier_entity": "humidifier.h"})
    await ent.async_set_humidity(45)
    assert store.room["override_humidify"] == 45.0 and store.room["override_dehumidify"] is None


@pytest.mark.asyncio
async def test_modes():
    ent, store, _ = _entity({**BOTH, "humidity_min": 40, "humidity_max": 60})
    await ent.async_set_mode(MODE_COMFORT)
    assert store.room["override_humidity_type"] == OVERRIDE_BOOST
    assert ent.mode == MODE_COMFORT
    await ent.async_set_mode(MODE_ECO)
    assert ent.mode == MODE_ECO
    await ent.async_set_mode(MODE_MANUAL)  # already overriding: keeps it
    await ent.async_set_mode(MODE_NORMAL)
    assert store.room["override_humidity_type"] is None and ent.mode == MODE_NORMAL
    await ent.async_set_mode(MODE_MANUAL)
    assert ent.mode == MODE_MANUAL


@pytest.mark.asyncio
async def test_turn_on_and_off():
    ent, store, coord = _entity({**BOTH})
    await ent.async_turn_on()
    assert store.room["climate_control_enabled"] is True
    await ent.async_turn_off()
    coord.async_turn_room_off.assert_awaited_once_with("bath")
    assert store.room["override_humidify"] is None
    ent, _, coord = _entity({**BOTH, "devices": [{"entity_id": "climate.x"}]})
    await ent.async_turn_off()
    coord.async_turn_room_off.assert_not_awaited()


@pytest.mark.asyncio
async def test_setup_entry_adds_one_entity_per_room(monkeypatch):
    store = _Store({**BOTH})
    coordinator = MagicMock()
    coordinator._humidifier_entity_areas = set()
    hass = SimpleNamespace(data={DOMAIN: {"store": store, "entry": coordinator}})
    monkeypatch.setattr("custom_components.roommind.humidifier.rooms_with_area", lambda _h, rooms: rooms)
    added: list = []
    await async_setup_entry(hass, SimpleNamespace(entry_id="entry"), added.extend)
    assert len(added) == 1 and coordinator._humidifier_entity_areas == {"bath"}
    assert len(_create_room_humidifiers(coordinator, "bath")) == 1
