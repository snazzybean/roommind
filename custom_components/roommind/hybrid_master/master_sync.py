"""Master thermostat and master-zone TRV synchronization for Hybrid Master."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from .write_guard import WriteGuard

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
    # A raise was held back by the daily limit on master writes.
    budget_blocked: bool = False
    # Entities whose last write is not shown yet; not resent this cycle (write_guard.py).
    waiting_for_device: list[str] = field(default_factory=list)
    # The setpoint each master-zone TRV should show (after its own step and limits).
    trv_expected: dict[str, float] = field(default_factory=dict)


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
    """The setpoint the entity can show: its ``target_temp_step``, within min_temp / max_temp.

    Sending a value the device rounds (20.3 to a 0.5-step TRV) made it look like the write never
    arrived, so it was resent every few minutes.
    """
    min_temp = _safe_float(attributes.get("min_temp"))
    max_temp = _safe_float(attributes.get("max_temp"))
    step = _safe_float(attributes.get("target_temp_step"))
    value = target
    if step is not None and 0.05 <= step <= 5:
        value = round(round(value / step) * step, 2)
    if min_temp is not None:
        value = max(min_temp, value)
    if max_temp is not None:
        value = min(max_temp, value)
    return round(value, 2)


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


async def _async_set_temperature(hass: Any, entity_id: str, value: float, context: Any | None) -> str | None:
    """Send one setpoint; returns an error message instead of raising."""
    kwargs: dict[str, Any] = {"blocking": False}
    if context is not None:
        kwargs["context"] = context
    try:
        await hass.services.async_call(
            "climate", "set_temperature", {"entity_id": entity_id, "temperature": value}, **kwargs
        )
    except Exception as err:  # noqa: BLE001
        return f"Failed to set temperature {value} on {entity_id}: {err}"
    return None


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
    guard: WriteGuard | None = None,
    now: datetime | None = None,
    max_master_writes_per_day: int = 0,
    context: Any | None = None,
) -> SyncResult:
    """Synchronize master thermostat and master-zone TRVs for the current cycle.

    - When `desired_master_target` is provided, updates `master_thermostat` if needed.
    - When `hold_master_zone_trvs` is True and `tado_basis` is known, sets
      `master_zone_trvs` to `tado_basis` so living-room valves do not overheat
      while Tado escalates or boosts for other rooms.
    - When `hold_master_zone_trvs` is False, lets `master_zone_trvs` follow the
      master thermostat's setpoint when above `min_secondary_target`.

    With a ``guard`` (write_guard.py) a value is not resent while the device may still be
    reporting it, and raises stop at ``max_master_writes_per_day``; a return to the basis
    always goes out. ``context`` marks the calls as RoomMind's own.
    """
    result = SyncResult()
    if hass is None:
        return result
    now = now or datetime.now(UTC)
    prefix = "[dry-run] " if dry_run else ""

    master_state = hass.states.get(master_thermostat) if master_thermostat else None
    master_sp = _current_setpoint(master_state)

    if master_thermostat and desired_master_target is not None:
        master_attrs = getattr(master_state, "attributes", {}) or {} if master_state is not None else {}
        clamped_master = _clamp_to_entity_bounds(desired_master_target, master_attrs)
        is_return = tado_basis is not None and abs(clamped_master - tado_basis) <= 0.05
        if not _needs_setpoint_update(master_sp, clamped_master):
            if guard is not None:
                guard.forget(master_thermostat)
        elif guard is not None and not guard.should_send(master_thermostat, clamped_master, master_sp, now):
            result.waiting_for_device.append(master_thermostat)
        elif (
            guard is not None
            and not dry_run
            and not is_return
            and not guard.budget_left(max_master_writes_per_day, now)
        ):
            result.budget_blocked = True
            _LOGGER.warning(
                "Daily limit of %s master writes reached: %s stays at %s instead of %s",
                max_master_writes_per_day,
                master_thermostat,
                master_sp,
                clamped_master,
            )
        else:
            result.master_updated = True
            result.master_target_sent = clamped_master
            _LOGGER.info("%sset_temperature %s -> %s (was %s)", prefix, master_thermostat, clamped_master, master_sp)
            if not dry_run:
                msg = await _async_set_temperature(hass, master_thermostat, clamped_master, context)
                if guard is not None:
                    guard.record_sent(master_thermostat, clamped_master, now, master=True)
                if msg:
                    _LOGGER.warning(msg)
                    result.errors.append(msg)
                else:
                    master_sp = clamped_master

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
            result.trv_expected[trv_eid] = clamped_trv
            current_trv_sp = _current_setpoint(trv_state)
            if not _needs_setpoint_update(current_trv_sp, clamped_trv):
                if guard is not None:
                    guard.forget(trv_eid)
                continue
            if guard is not None and not guard.should_send(trv_eid, clamped_trv, current_trv_sp, now):
                result.waiting_for_device.append(trv_eid)
                continue
            result.trvs_updated.append(trv_eid)
            _LOGGER.info("%sset_temperature %s -> %s (was %s)", prefix, trv_eid, clamped_trv, current_trv_sp)
            if not dry_run:
                msg = await _async_set_temperature(hass, trv_eid, clamped_trv, context)
                if guard is not None:
                    guard.record_sent(trv_eid, clamped_trv, now)
                if msg:
                    _LOGGER.warning(msg)
                    result.errors.append(msg)

    return result
