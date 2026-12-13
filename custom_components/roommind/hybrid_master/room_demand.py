"""Heat demand from the rooms RoomMind controls (fork extension, roadmap item 2).

The demand groups read a TRV's own setpoint and temperature. For a TRV that RoomMind drives that
is a poor signal: RoomMind writes a proportional setpoint between the room temperature and the
TRV's maximum, so at high heating power the setpoint lands above *Maximum room target* and the TRV
is ignored, and at low power it may not reach the threshold at all. RoomMind itself knows whether
a room heats (its MPC also heats ahead of time), so for those rooms its decision is used instead.

A room counts as demanding when, this cycle,
- RoomMind's climate control is on and the room is enabled (in evaluation mode RoomMind keeps
  every room idle, so the TRVs fall back to the threshold rule of their demand group),
- RoomMind commands heating and the room's TRVs take part in it (heat source orchestration
  may heat with the AC alone, then the central heating is not needed), and
- its heating power reaches ``RoomDemandConfig.min_power``.

The rooms then ask together: Hybrid Master sees demand once at least ``min_rooms`` rooms ask,
or their heating power adds up to ``min_total_power`` (% summed over the rooms; 0 = off), so
one slightly cold room does not raise the master on its own (like Versatile Thermostat's
central boiler threshold).

The TRVs of every room evaluated this way are "covered": the demand groups skip them. Pure
logic on RoomMind's room config and room states; no service calls.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..const import DEFAULT_OUTDOOR_HEATING_MAX, MODE_HEATING
from ..control.mpc_controller import ac_heating_excluded
from ..utils.device_utils import get_trv_eids, room_contributes_to_group
from .models import RoomDemandConfig


@dataclass
class RoomDemandResult:
    """Rooms RoomMind heats through their TRVs this cycle."""

    any_demand: bool = False
    demanding_rooms: list[str] = field(default_factory=list)
    demanding_entities: list[str] = field(default_factory=list)
    # Highest heating target of the demanding rooms.
    highest_target: float | None = None
    # TRVs of the rooms evaluated here; the demand groups' threshold rule skips them.
    covered_trvs: set[str] = field(default_factory=set)
    # Heating power (%) per evaluated room, for the status.
    room_power: dict[str, int] = field(default_factory=dict)
    # Sum of the heating power of the asking rooms.
    total_power: int = 0
    # Rooms asked, but fewer than ``min_rooms`` and below ``min_total_power``.
    below_quorum: bool = False


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed == parsed else None


def _heating_sources(room: dict[str, Any], room_state: dict[str, Any], outdoor_heating_max: float) -> str | None:
    """Which of a heating room's devices run (same reading as the coordinator's)."""
    if ac_heating_excluded(room, outdoor_heating_max=outdoor_heating_max):
        return "primary"
    if room.get("heat_source_orchestration", False):
        return room_state.get("active_heat_sources")
    return None


def evaluate_room_demand(
    rooms: dict[str, dict[str, Any]] | None,
    room_states: dict[str, dict[str, Any]] | None,
    cfg: RoomDemandConfig,
    *,
    climate_control_active: bool,
    exclude_trvs: set[str] | None = None,
    outdoor_heating_max: float = DEFAULT_OUTDOOR_HEATING_MAX,
) -> RoomDemandResult:
    """Demand from RoomMind's rooms; empty when off or while RoomMind does not control rooms.

    ``outdoor_heating_max`` is RoomMind's outdoor heating limit; it decides, as in the
    coordinator, whether a room's ACs sit out heating (upstream 2.2.0, #476).
    """
    result = RoomDemandResult()
    if not cfg.enabled or not climate_control_active or not rooms or room_states is None:
        return result
    excluded_rooms = set(cfg.exclude_rooms)
    targets: list[float] = []
    for area_id, room in sorted(rooms.items()):
        if area_id in excluded_rooms or room.get("is_outdoor", False):
            continue
        if not room.get("climate_control_enabled", True):
            continue
        devices = room.get("devices") or []
        trvs = [eid for eid in get_trv_eids(devices) if not exclude_trvs or eid not in exclude_trvs]
        state = room_states.get(area_id)
        if not trvs or not state:
            continue
        result.covered_trvs.update(trvs)
        power = int(_number(state.get("heating_power")) or 0)
        result.room_power[area_id] = power
        commanded = state.get("commanded_mode", state.get("mode"))
        heats_with_trvs = commanded == MODE_HEATING and room_contributes_to_group(
            devices, set(trvs), _heating_sources(room, state, outdoor_heating_max)
        )
        if heats_with_trvs and power >= cfg.min_power:
            result.total_power += power
            result.demanding_rooms.append(area_id)
            result.demanding_entities.extend(trvs)
            target = _number(state.get("heat_target"))
            if target is None:
                target = _number(state.get("target_temp"))
            if target is not None:
                targets.append(target)
    if result.demanding_rooms:
        enough_rooms = len(result.demanding_rooms) >= max(1, cfg.min_rooms)
        enough_power = cfg.min_total_power > 0 and result.total_power >= cfg.min_total_power
        result.any_demand = enough_rooms or enough_power
        result.below_quorum = not result.any_demand
    if targets and result.any_demand:
        result.highest_target = max(targets)
    return result
