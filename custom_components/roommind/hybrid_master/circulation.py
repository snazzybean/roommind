"""Circulation TRVs: keep enough radiators open for the heat pump.

A heat pump (hybrid or heat pump only) needs water flow. At least `min_open` radiators must be
open (default 2). When fewer are open, configured circulation TRVs are opened fully (setpoint to
their maximum) until the minimum is met. They do not ask for heat: they are left out of the
demand evaluation while they are held open. When enough other radiators have been open for the
close delay, held TRVs get their own setpoint back, the most recently opened first.

A TRV counts as open when it reports `hvac_action: heating`; TRVs without `hvac_action` count
as open while their setpoint is above the room temperature. Pure logic; the manager applies it.

Only while heating (`only_while_heating`, default on): the manager tells whether the heat source
heats or is about to (master thermostat heating, Hybrid Master raising, Quatt asking, heating or
running its pump). While it does not, held TRVs are handed back after the close delay; when it
starts, the TRVs open at once instead of after the open delay.

Coldest rooms first (`prefer_cold_rooms`, default on): with each TRV's room deficit (target
minus room temperature, from RoomMind) the TRVs of the coldest rooms open first, and a held TRV
whose room is ``SWAP_OVERHEAT`` above its target is swapped for a clearly colder one, at most
once per ``SWAP_INTERVAL``.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from .models import CirculationConfig

_UNAVAILABLE = {"unavailable", "unknown", "none", ""}
_OPEN_ACTIONS = {"heating", "preheating"}
_CLOSED_ACTIONS = {"idle", "off", "cooling", "drying", "fan"}
# Without hvac_action: open while the setpoint is this much above the measured temperature.
_FALLBACK_OPEN_MARGIN = 0.3
# A held TRV still showing its old setpoint is a report delay, not someone taking over.
_SETPOINT_TOLERANCE = 0.25
DEFAULT_MAX_SETPOINT = 30.0
# Swap a held TRV whose room is this far above its target for one at least SWAP_MARGIN colder.
SWAP_OVERHEAT = 1.0
SWAP_MARGIN = 0.5
SWAP_INTERVAL = timedelta(minutes=30)


@dataclass
class TrvFlow:
    """What one TRV looks like right now."""

    entity_id: str
    available: bool
    open: bool
    setpoint: float | None = None
    hvac_mode: str | None = None
    max_setpoint: float = DEFAULT_MAX_SETPOINT


@dataclass
class HeldTrv:
    """A circulation TRV this layer holds open, and what it had before."""

    restore_setpoint: float | None
    restore_hvac_mode: str | None
    forced_setpoint: float
    opened_at: datetime


@dataclass
class CirculationState:
    """Survives restarts (persistence.py)."""

    held: dict[str, HeldTrv] = field(default_factory=dict)
    shortage_since: datetime | None = None
    surplus_since: datetime | None = None
    # Not persisted: since when the heat source heats / stopped heating, last swap.
    heating_since: datetime | None = None
    idle_since: datetime | None = None
    last_swap_at: datetime | None = None
    open_seconds_today: float = 0.0
    day: date | None = None
    last_tick: datetime | None = None


@dataclass
class CirculationAction:
    """What the manager should do this cycle."""

    opens: list[tuple[str, float]] = field(default_factory=list)
    # (entity_id, setpoint to restore or None, hvac mode to restore or None)
    releases: list[tuple[str, float | None, str | None]] = field(default_factory=list)
    reason: str = "idle"
    others_open: list[str] = field(default_factory=list)


def _float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def read_trv_flow(entity_id: str, state: Any) -> TrvFlow:
    """Build a TrvFlow from a Home Assistant state object (or None)."""
    raw_state = str(getattr(state, "state", "")).lower() if state is not None else ""
    if state is None or raw_state in _UNAVAILABLE:
        return TrvFlow(entity_id=entity_id, available=False, open=False)
    attrs = getattr(state, "attributes", {}) or {}
    setpoint = _float(attrs.get("temperature"))
    current = _float(attrs.get("current_temperature"))
    action = str(attrs.get("hvac_action") or "").lower()
    if action in _OPEN_ACTIONS:
        is_open = True
    elif action in _CLOSED_ACTIONS or raw_state == "off":
        is_open = False
    else:
        is_open = setpoint is not None and current is not None and setpoint > current + _FALLBACK_OPEN_MARGIN
    return TrvFlow(
        entity_id=entity_id,
        available=True,
        open=is_open,
        setpoint=setpoint,
        hvac_mode=raw_state,
        max_setpoint=_float(attrs.get("max_temp")) or DEFAULT_MAX_SETPOINT,
    )


def _account_open_time(state: CirculationState, now: datetime) -> None:
    """Add the time since the last cycle to today's open time while any TRV is held."""
    today = now.date()
    if state.day != today:
        state.day = today
        state.open_seconds_today = 0.0
        state.last_tick = None
    if state.held and state.last_tick is not None and now > state.last_tick:
        start = max(state.last_tick, datetime.combine(today, datetime.min.time(), tzinfo=now.tzinfo))
        state.open_seconds_today += (now - start).total_seconds()
    state.last_tick = now


def _release(state: CirculationState, entity_id: str, *, restore: bool = True) -> tuple[str, float | None, str | None]:
    held = state.held.pop(entity_id)
    if not restore:
        return (entity_id, None, None)
    return (entity_id, held.restore_setpoint, held.restore_hvac_mode)


def release_all(state: CirculationState) -> CirculationAction | None:
    """Hand every held TRV back at once (layer switched off, boiler only, ...)."""
    if not state.held:
        return None
    action = CirculationAction(reason="released")
    for entity_id in list(state.held):
        action.releases.append(_release(state, entity_id))
    state.shortage_since = None
    state.surplus_since = None
    return action


def _forced_setpoint(cfg: CirculationConfig, flow: TrvFlow) -> float:
    if cfg.open_setpoint is None:
        return flow.max_setpoint
    return min(cfg.open_setpoint, flow.max_setpoint)


def _hold(state: CirculationState, cfg: CirculationConfig, flow: TrvFlow, now: datetime) -> tuple[str, float]:
    setpoint = _forced_setpoint(cfg, flow)
    state.held[flow.entity_id] = HeldTrv(
        restore_setpoint=flow.setpoint,
        restore_hvac_mode=flow.hvac_mode,
        forced_setpoint=setpoint,
        opened_at=now,
    )
    return (flow.entity_id, setpoint)


def evaluate_circulation(
    state: CirculationState,
    cfg: CirculationConfig,
    now: datetime,
    candidates: Iterable[TrvFlow],
    monitored: Iterable[TrvFlow],
    *,
    check_takeover: bool = True,
    heating: bool | None = None,
    deficits: dict[str, float] | None = None,
) -> CirculationAction:
    """Open or release circulation TRVs so that at least `cfg.min_open` radiators are open.

    `candidates`: the configured circulation TRVs, in order of preference.
    `monitored`: every other radiator that can carry flow (demand groups, master zone).
    `check_takeover`: off in dry-run, where held TRVs were never really set.
    `heating`: the heat source heats or is about to; None = unknown (always keep flow).
    `deficits`: per TRV, its room's target minus its temperature (K); larger = colder room.
    """
    _account_open_time(state, now)
    candidate_list = list(candidates)
    if cfg.prefer_cold_rooms and deficits:
        # Stable: TRVs without a room (0) and ties keep the configured order.
        candidate_list.sort(key=lambda f: -deficits.get(f.entity_id, 0.0))
    by_id = {c.entity_id: c for c in candidate_list}
    action = CirculationAction()
    replaced = False

    # Held TRVs that are gone, unavailable or set to something else by someone else.
    for entity_id, held in list(state.held.items()):
        flow = by_id.get(entity_id)
        if flow is None or not flow.available:
            _release(state, entity_id, restore=False)
            replaced = True
            continue
        sp = flow.setpoint
        if (
            check_takeover
            and sp is not None
            and abs(sp - held.forced_setpoint) > _SETPOINT_TOLERANCE
            and (held.restore_setpoint is None or abs(sp - held.restore_setpoint) > _SETPOINT_TOLERANCE)
        ):
            action.releases.append(_release(state, entity_id, restore=False))
            replaced = True

    seen: set[str] = set()
    others: list[str] = []
    for flow in [*monitored, *candidate_list]:
        if flow.entity_id in seen or flow.entity_id in state.held:
            continue
        seen.add(flow.entity_id)
        if flow.available and flow.open:
            others.append(flow.entity_id)
    action.others_open = others

    # Only while the heat source heats or is about to (heating None: unknown, keep flow).
    if cfg.only_while_heating and heating is False:
        state.heating_since = None
        state.shortage_since = None
        state.surplus_since = None
        if not state.held:
            state.idle_since = None
            action.reason = "not_heating"
            return action
        state.idle_since = state.idle_since or now
        if now - state.idle_since < timedelta(minutes=max(0, cfg.close_delay_minutes)):
            action.reason = "holding_until_heat_stops"
            return action
        for entity_id in list(state.held):
            action.releases.append(_release(state, entity_id))
        state.idle_since = None
        action.reason = "not_heating"
        return action
    state.idle_since = None
    just_started = False
    if heating:
        state.heating_since = state.heating_since or now
        just_started = now - state.heating_since < timedelta(minutes=max(0, cfg.open_delay_minutes))

    needed = max(0, cfg.min_open - len(others))
    held_count = len(state.held)

    if held_count < needed:
        state.surplus_since = None
        state.shortage_since = state.shortage_since or now
        delay = timedelta(minutes=max(0, cfg.open_delay_minutes))
        if not replaced and not just_started and now - state.shortage_since < delay:
            action.reason = "waiting_for_flow"
            return action
        for flow in candidate_list:
            if len(state.held) >= needed:
                break
            if not flow.available or flow.entity_id in state.held or flow.entity_id in others:
                continue
            action.opens.append(_hold(state, cfg, flow, now))
        if len(state.held) < needed:
            action.reason = "not_enough_candidates"
        else:
            action.reason = "opened" if action.opens else "holding_open"
            state.shortage_since = None
        return action

    state.shortage_since = None
    if held_count > needed:
        state.surplus_since = state.surplus_since or now
        if now - state.surplus_since < timedelta(minutes=max(0, cfg.close_delay_minutes)):
            action.reason = "holding_until_flow_stable"
            return action
        # Newest first; among TRVs opened together the least preferred (opened last) first.
        order = list(state.held)
        newest_first = sorted(order, key=lambda eid: (state.held[eid].opened_at, order.index(eid)), reverse=True)
        for entity_id in newest_first[: held_count - needed]:
            action.releases.append(_release(state, entity_id))
        state.surplus_since = None
        action.reason = "other_radiators_open"
        return action

    state.surplus_since = None
    if (
        state.held
        and cfg.prefer_cold_rooms
        and deficits
        and _swap_to_colder(state, cfg, now, candidate_list, others, deficits, action)
    ):
        return action
    action.reason = "holding_open" if state.held else "flow_ok"
    return action


def _swap_to_colder(
    state: CirculationState,
    cfg: CirculationConfig,
    now: datetime,
    candidates: list[TrvFlow],
    others: list[str],
    deficits: dict[str, float],
    action: CirculationAction,
) -> bool:
    """Hand back the held TRV of the warmest too-warm room for the coldest free one."""
    if state.last_swap_at is not None and now - state.last_swap_at < SWAP_INTERVAL:
        return False
    too_warm = [eid for eid in state.held if eid in deficits and deficits[eid] <= -SWAP_OVERHEAT]
    if not too_warm:
        return False
    warmest = min(too_warm, key=lambda eid: deficits[eid])
    for flow in candidates:  # coldest first
        if not flow.available or flow.entity_id in state.held or flow.entity_id in others:
            continue
        if deficits.get(flow.entity_id, 0.0) < deficits[warmest] + SWAP_MARGIN:
            return False  # sorted: nothing colder enough follows
        action.releases.append(_release(state, warmest))
        action.opens.append(_hold(state, cfg, flow, now))
        state.last_swap_at = now
        action.reason = "swapped_to_colder_room"
        return True
    return False
