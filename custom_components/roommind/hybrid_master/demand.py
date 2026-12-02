"""Tiered TRV demand evaluation for the Hybrid Master orchestration layer."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .models import DemandGroupConfig

_UNAVAILABLE_STATES = {"unavailable", "unknown", "none", ""}


@dataclass
class TrvDemandReading:
    """Evaluation result for a single TRV entity."""

    entity_id: str
    group_name: str
    delta: float
    current_temp: float | None
    target_temp: float | None
    demanding: bool
    ignored: bool = False


@dataclass
class DemandEvaluationResult:
    """Aggregated secondary TRV demand across all configured demand groups."""

    any_demand: bool = False
    fast_group_demand: bool = False
    highest_secondary_target: float | None = None
    active_group_names: list[str] = field(default_factory=list)
    demanding_entities: list[str] = field(default_factory=list)
    ignored_entities: list[str] = field(default_factory=list)
    readings: list[TrvDemandReading] = field(default_factory=list)


def _safe_float(value: Any) -> float | None:
    """Parse a numeric attribute safely, rejecting None, bool, and NaN/inf."""
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if parsed != parsed or parsed in (float("inf"), float("-inf")):
        return None
    return parsed


def _resolve_trv_setpoint(attributes: dict[str, Any]) -> float | None:
    """Resolve TRV setpoint from `temperature`, falling back to `target_temp_low`."""
    setpoint = _safe_float(attributes.get("temperature"))
    if setpoint is not None:
        return setpoint
    return _safe_float(attributes.get("target_temp_low"))


def evaluate_trv_demand_groups(
    hass: Any,
    demand_groups: list[DemandGroupConfig],
    *,
    fast_group_names: set[str] | None = None,
    max_room_target: float | None = None,
) -> DemandEvaluationResult:
    """Evaluate all configured TRV demand groups against Home Assistant states.

    Mirrors the TRV demand logic (`current <= setpoint - delta`, fallback from
    `temperature` to `target_temp_low`, and safe skipping on missing/unavailable
    temperatures or setpoints) while tracking `highest_secondary_target`.

    A setpoint above `max_room_target` (a TRV in boost or forced fully open, e.g. 35 °C) is not
    a comfort target: such a TRV is ignored for demand and for the highest target, otherwise
    it would ask for heat forever.
    """
    fast_names = fast_group_names if fast_group_names is not None else {"precision_rooms"}
    result = DemandEvaluationResult()
    targets_for_max: list[float] = []

    for group in demand_groups:
        delta = _safe_float(group.delta)
        if delta is None or delta < 0:
            continue

        group_triggered = False
        for entity_id in group.trvs:
            state = hass.states.get(entity_id) if hass is not None else None
            if state is None or str(getattr(state, "state", "")).lower() in _UNAVAILABLE_STATES:
                result.readings.append(
                    TrvDemandReading(
                        entity_id=entity_id,
                        group_name=group.name,
                        delta=delta,
                        current_temp=None,
                        target_temp=None,
                        demanding=False,
                    )
                )
                continue

            attrs = getattr(state, "attributes", {}) or {}
            current_temp = _safe_float(attrs.get("current_temperature"))
            target_temp = _resolve_trv_setpoint(attrs)

            if target_temp is not None and max_room_target is not None and target_temp > max_room_target:
                result.readings.append(
                    TrvDemandReading(
                        entity_id=entity_id,
                        group_name=group.name,
                        delta=delta,
                        current_temp=current_temp,
                        target_temp=target_temp,
                        demanding=False,
                        ignored=True,
                    )
                )
                if entity_id not in result.ignored_entities:
                    result.ignored_entities.append(entity_id)
                continue

            if target_temp is not None:
                targets_for_max.append(target_temp)

            demanding = current_temp is not None and target_temp is not None and current_temp <= (target_temp - delta)

            result.readings.append(
                TrvDemandReading(
                    entity_id=entity_id,
                    group_name=group.name,
                    delta=delta,
                    current_temp=current_temp,
                    target_temp=target_temp,
                    demanding=demanding,
                )
            )

            if demanding:
                group_triggered = True
                result.any_demand = True
                if entity_id not in result.demanding_entities:
                    result.demanding_entities.append(entity_id)

        if group_triggered:
            result.active_group_names.append(group.name)
            if group.name in fast_names:
                result.fast_group_demand = True

    if targets_for_max:
        result.highest_secondary_target = max(targets_for_max)

    return result
