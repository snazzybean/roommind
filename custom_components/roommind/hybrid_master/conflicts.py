"""One controller per device: Hybrid Master versus RoomMind rooms.

Hybrid Master *writes* the master thermostat and the master-zone TRVs. A RoomMind room that
also drives one of them would fight it every cycle, so such a device may be in only one of the
two. The TRVs in demand groups are only *read* and may be room devices as usual.
Pure functions (no Home Assistant imports), used by websocket_api.py and schema.py.
"""

from __future__ import annotations

from typing import Any

from .models import HybridMasterConfig


def hybrid_written_entities(raw_settings: Any) -> set[str]:
    """Entities an enabled Hybrid Master writes to (master thermostat and master-zone TRVs)."""
    config = HybridMasterConfig.from_dict(raw_settings if isinstance(raw_settings, dict) else None)
    if not config.enabled:
        return set()
    written = set(config.master_zone_trvs)
    if config.master_thermostat:
        written.add(config.master_thermostat)
    return written


def room_device_entities(room: dict[str, Any]) -> set[str]:
    """Every entity a room drives (devices plus the legacy thermostat/AC lists)."""
    entities = {str(d["entity_id"]) for d in room.get("devices") or [] if isinstance(d, dict) and d.get("entity_id")}
    entities.update(str(e) for e in room.get("thermostats") or [] if e)
    entities.update(str(e) for e in room.get("acs") or [] if e)
    return entities


def room_conflict_message(room_changes: dict[str, Any], hybrid_raw: Any) -> str | None:
    """Error for a room save that would add a device Hybrid Master already drives."""
    clash = sorted(room_device_entities(room_changes) & hybrid_written_entities(hybrid_raw))
    if not clash:
        return None
    return (
        f"{', '.join(clash)} is controlled by Hybrid Master (master thermostat or master-zone TRV); "
        "remove it there first or leave it out of this room"
    )


def hybrid_conflict_message(hybrid_raw: Any, rooms: dict[str, dict[str, Any]]) -> str | None:
    """Error for Hybrid Master settings that would drive a device a RoomMind room already uses."""
    written = hybrid_written_entities(hybrid_raw)
    clashes = [
        f"{eid} (room {area_id})"
        for area_id, room in sorted(rooms.items())
        for eid in sorted(room_device_entities(room) & written)
    ]
    if not clashes:
        return None
    return f"{', '.join(clashes)} is already a device of a RoomMind room; remove it from the room first"
