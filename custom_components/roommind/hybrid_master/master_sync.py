"""Master thermostat and master-zone TRV synchronization for Hybrid Master."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

_LOGGER = logging.getLogger(__name__)
_UNAVAILABLE_STATES = {"unavailable", "unknown", "none", ""}


@dataclass
class SyncResult:
    """Summary of actuator calls performed during a synchronization cycle."""

    master_updated: bool = False
    master_target_sent: float | None = None
    trvs_updated: list[str] = field(default_factory=list)
    trv_target_sent: float | None = None
    errors: list[str] = field(default_factory=list)


def _safe_float(value: Any) -> float | None:
    """Safely convert a state or attribute to float, rejecting bool/NaN/inf."""
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if parsed != parsed or parsed in (float("inf"), float("-inf")):
        return None
    return parsed


def _clamp_to_entity_bounds(target: float, attributes: dict[str, Any]) -> float:
    """Clamp target temperature to min_temp / max_temp if exposed on the entity."""
    min_temp = _safe_float(attributes.get("min_temp"))
    max_temp = _safe_float(attributes.get("max_temp"))
    value = target
    if min_temp is not None:
        value = max(min_temp, value)
    if max_temp is not None:
        value = min(max_temp, value)
    return round(value, 1)


def _current_setpoint(state: Any) -> float | None:
    """Read active setpoint from a climate entity (`temperature`, fallback `target_temp_low`)."""
    if state is None or str(getattr(state, "state", "")).lower() in _UNAVAILABLE_STATES:
        return None
    attrs = getattr(state, "attributes", {}) or {}
    sp = _safe_float(attrs.get("temperature"))
    if sp is not None:
        return sp
    return _safe_float(attrs.get("target_temp_low"))


def _needs_setpoint_update(current: float | None, desired: float, tolerance: float = 0.05) -> bool:
    """Return True if the entity setpoint differs meaningfully from desired."""
    if current is None:
        return True
    return abs(current - desired) > tolerance


async def async_sync_master_and_trvs(
    hass: Any,
    *,
    master_thermostat: str | None,
    master_zone_trvs: list[str],
    desired_master_target: float | None,
    hold_master_zone_trvs: bool,
    tado_basis: float | None,
    min_secondary_target: float = 18.0,
    dry_run: bool = False,
) -> SyncResult:
    """Synchronize master thermostat and master-zone TRVs for the current cycle.

    - When `desired_master_target` is provided, updates `master_thermostat` if needed.
    - When `hold_master_zone_trvs` is True and `tado_basis` is known, sets
      `master_zone_trvs` to `tado_basis` so living-room valves do not overheat
      while Tado escalates or boosts for other rooms.
    - When `hold_master_zone_trvs` is False, lets `master_zone_trvs` follow the
      master thermostat's setpoint when above `min_secondary_target`.
    """
    result = SyncResult()
    if hass is None:
        return result

    master_state = hass.states.get(master_thermostat) if master_thermostat else None
    master_sp = _current_setpoint(master_state)

    if master_thermostat and desired_master_target is not None:
        master_attrs = getattr(master_state, "attributes", {}) or {} if master_state is not None else {}
        clamped_master = _clamp_to_entity_bounds(desired_master_target, master_attrs)
        if _needs_setpoint_update(master_sp, clamped_master):
            result.master_updated = True
            result.master_target_sent = clamped_master
            _LOGGER.info(
                "%sset_temperature %s -> %s (was %s)",
                "[dry-run] " if dry_run else "",
                master_thermostat,
                clamped_master,
                master_sp,
            )
            if not dry_run:
                try:
                    await hass.services.async_call(
                        "climate",
                        "set_temperature",
                        {"entity_id": master_thermostat, "temperature": clamped_master},
                        blocking=False,
                    )
                    master_sp = clamped_master
                except Exception as err:  # noqa: BLE001
                    msg = f"Failed to set temperature {clamped_master} on {master_thermostat}: {err}"
                    _LOGGER.warning(msg)
                    result.errors.append(msg)

    # Determine desired setpoint for master-zone TRVs (e.g. living room TRVs).
    trv_desired: float | None = None
    if hold_master_zone_trvs and tado_basis is not None:
        trv_desired = tado_basis
    elif not hold_master_zone_trvs and master_sp is not None and master_sp > 5.0:
        trv_desired = master_sp

    if trv_desired is not None:
        result.trv_target_sent = round(trv_desired, 1)
        for trv_eid in master_zone_trvs:
            trv_state = hass.states.get(trv_eid)
            if trv_state is None or str(getattr(trv_state, "state", "")).lower() in _UNAVAILABLE_STATES:
                continue
            trv_attrs = getattr(trv_state, "attributes", {}) or {}
            clamped_trv = _clamp_to_entity_bounds(trv_desired, trv_attrs)
            current_trv_sp = _current_setpoint(trv_state)
            if _needs_setpoint_update(current_trv_sp, clamped_trv):
                result.trvs_updated.append(trv_eid)
                _LOGGER.info(
                    "%sset_temperature %s -> %s (was %s)",
                    "[dry-run] " if dry_run else "",
                    trv_eid,
                    clamped_trv,
                    current_trv_sp,
                )
                if not dry_run:
                    try:
                        await hass.services.async_call(
                            "climate",
                            "set_temperature",
                            {"entity_id": trv_eid, "temperature": clamped_trv},
                            blocking=False,
                        )
                    except Exception as err:  # noqa: BLE001
                        msg = f"Failed to set temperature {clamped_trv} on {trv_eid}: {err}"
                        _LOGGER.warning(msg)
                        result.errors.append(msg)

    return result
