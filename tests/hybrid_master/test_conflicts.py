"""One controller per device: Hybrid Master versus RoomMind rooms (hybrid_master/conflicts.py)."""

from __future__ import annotations

import pytest

from custom_components.roommind.hybrid_master.conflicts import (
    hybrid_conflict_message,
    hybrid_written_entities,
    room_conflict_message,
)
from custom_components.roommind.hybrid_master.schema import (
    HybridMasterSettingsError,
    normalize_hybrid_master_settings,
)

# Placeholder entity ids only.
MASTER = "climate.master_thermostat"
ZONE_TRV = "climate.living_trv"
ROOM_TRV = "climate.bedroom_trv"

HYBRID = {
    "enabled": True,
    "master_thermostat": MASTER,
    "master_zone_trvs": [ZONE_TRV],
    "demand_groups": [{"name": "rooms", "delta": 0.5, "trvs": [ROOM_TRV]}],
}


def test_written_entities_are_master_and_zone_trvs_only_when_enabled():
    assert hybrid_written_entities(HYBRID) == {MASTER, ZONE_TRV}
    assert hybrid_written_entities({**HYBRID, "enabled": False}) == set()
    assert hybrid_written_entities(None) == set()


def test_room_may_not_drive_a_hybrid_written_device():
    msg = room_conflict_message({"devices": [{"entity_id": ZONE_TRV, "type": "trv"}]}, HYBRID)
    assert msg and ZONE_TRV in msg
    assert room_conflict_message({"thermostats": [MASTER]}, HYBRID)


def test_room_may_use_a_demand_group_trv():
    """Demand-group TRVs are only read by Hybrid Master; the room drives them."""
    assert room_conflict_message({"devices": [{"entity_id": ROOM_TRV, "type": "trv"}]}, HYBRID) is None


def test_hybrid_may_not_take_over_a_room_device():
    rooms = {"living_room": {"devices": [{"entity_id": ZONE_TRV, "type": "trv"}]}}
    assert "living_room" in (hybrid_conflict_message(HYBRID, rooms) or "")
    with pytest.raises(HybridMasterSettingsError) as err:
        normalize_hybrid_master_settings(HYBRID, rooms=rooms)
    assert err.value.code == "room_conflict"


def test_disabled_hybrid_does_not_block_rooms():
    rooms = {"living_room": {"devices": [{"entity_id": ZONE_TRV, "type": "trv"}]}}
    assert normalize_hybrid_master_settings({**HYBRID, "enabled": False}, rooms=rooms)["enabled"] is False
