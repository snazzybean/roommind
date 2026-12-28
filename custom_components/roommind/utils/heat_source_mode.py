"""Resolve scheduled and manually overridden heat-source modes."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from ..const import (
    HEAT_SOURCE_MODE_AC,
    HEAT_SOURCE_MODE_AUTO,
    HEAT_SOURCE_MODE_RADIATORS,
    HEAT_SOURCE_MODES,
    HEAT_SOURCE_ORIGIN_DEFAULT,
    HEAT_SOURCE_ORIGIN_OVERRIDE,
    HEAT_SOURCE_ORIGIN_SCHEDULE,
    is_heat_source_override_active,
)
from .schedule_utils import WEEKDAYS, find_active_block


@dataclass(frozen=True)
class ResolvedHeatSourceMode:
    """The source mode in force and where that choice came from."""

    mode: str
    origin: str
    schedule_index: int

    @property
    def forced_source(self) -> str | None:
        """Return the forced source, or None when normal orchestration applies."""
        return self.mode if self.mode != HEAT_SOURCE_MODE_AUTO else None


def find_rejected_block_sources(schedule_blocks: dict | None) -> list[dict[str, Any]]:
    """Return every schedule block whose explicit source value is unknown."""
    if not schedule_blocks:
        return []
    rejected: list[dict[str, Any]] = []
    for day in WEEKDAYS:
        for block in schedule_blocks.get(day, []) or []:
            data = block.get("data") or {}
            source = data.get("source")
            if source is not None and source not in HEAT_SOURCE_MODES:
                rejected.append(
                    {
                        "day": day,
                        "from": str(block.get("from", "")),
                        "field": "source",
                        "value": str(source),
                    }
                )
    return rejected


def heat_source_configuration_warning(room: dict, mode: str) -> str:
    """Explain a structurally unusable forced source instead of waiting silently forever."""
    if mode not in (HEAT_SOURCE_MODE_AC, HEAT_SOURCE_MODE_RADIATORS):
        return ""
    if not room.get("temperature_sensor"):
        return f"{mode} is selected but the room has no temperature sensor"
    devices = room.get("devices", [])
    if mode == HEAT_SOURCE_MODE_AC and not any(device.get("type") == "ac" for device in devices):
        return "AC is selected but no AC is configured in the room"
    if mode == HEAT_SOURCE_MODE_RADIATORS and not any(device.get("type") == "trv" for device in devices):
        return "Radiators are selected but no radiator is configured in the room"
    return ""


def resolve_heat_source_mode(
    room: dict,
    schedule_blocks: dict | None,
    schedule_index: int,
    now: float | None = None,
) -> ResolvedHeatSourceMode:
    """Resolve override > source schedule > automatic default.

    An active ``auto`` override is intentionally different from no override:
    it suppresses a forced source selected by the schedule until its own end.
    """
    now = time.time() if now is None else now
    if is_heat_source_override_active(room, now):
        return ResolvedHeatSourceMode(
            mode=room["heat_source_override"],
            origin=HEAT_SOURCE_ORIGIN_OVERRIDE,
            schedule_index=schedule_index,
        )

    source = HEAT_SOURCE_MODE_AUTO
    if schedule_blocks is not None:
        data = find_active_block(schedule_blocks, now) or {}
        candidate = data.get("source", HEAT_SOURCE_MODE_AUTO)
        if candidate in HEAT_SOURCE_MODES:
            source = candidate

    origin = (
        HEAT_SOURCE_ORIGIN_SCHEDULE
        if schedule_index >= 0 and schedule_blocks is not None
        else HEAT_SOURCE_ORIGIN_DEFAULT
    )
    return ResolvedHeatSourceMode(mode=source, origin=origin, schedule_index=schedule_index)
