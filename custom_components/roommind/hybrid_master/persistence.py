"""Keep the escalation state across Home Assistant restarts.

Without it, a restart while the master is raised loses which setpoints this layer wrote: the
raised value is then read as the new basis and "back to basis" returns to it. The state is a
few numbers and timestamps, saved in `.storage/<domain>_hybrid_master_state` with Home
Assistant's own Store (saves are coalesced, so a write per cycle is cheap).
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from .circulation import CirculationState, HeldTrv
from .escalation import EscalationState
from .heat_source import HISTORY_DAYS, HeatLossState

STATE_VERSION = 1
SAVE_DELAY_SECONDS = 10

_DATETIME_FIELDS = (
    "last_written_at",
    "demand_active_since",
    "demand_cleared_since",
    "home_since",
    "away_since",
    "last_change_at",
)
_FLOAT_FIELDS = ("tado_basis", "last_written_target", "last_target")
_BOOL_FIELDS = ("economic_boost_active", "escalated")


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _parse_dt(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _parse_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def state_to_dict(state: EscalationState) -> dict[str, Any]:
    """JSON-safe snapshot of the fields worth keeping."""
    data: dict[str, Any] = {name: getattr(state, name) for name in _FLOAT_FIELDS + _BOOL_FIELDS}
    data.update({name: _iso(getattr(state, name)) for name in _DATETIME_FIELDS})
    data["written_targets"] = list(state.written_targets)
    return data


def state_from_dict(raw: Any) -> EscalationState:
    """Rebuild a state from a snapshot; anything missing or malformed gets its default."""
    state = EscalationState()
    if not isinstance(raw, dict):
        return state
    for name in _FLOAT_FIELDS:
        setattr(state, name, _parse_float(raw.get(name)))
    for name in _BOOL_FIELDS:
        setattr(state, name, bool(raw.get(name, False)))
    for name in _DATETIME_FIELDS:
        setattr(state, name, _parse_dt(raw.get(name)))
    written = raw.get("written_targets")
    if isinstance(written, list):
        state.written_targets = [v for v in (_parse_float(x) for x in written) if v is not None]
    return state


def circulation_to_dict(state: CirculationState) -> dict[str, Any]:
    """JSON-safe snapshot: which TRVs are held open and what to give them back."""
    return {
        "held": {
            eid: {
                "restore_setpoint": h.restore_setpoint,
                "restore_hvac_mode": h.restore_hvac_mode,
                "forced_setpoint": h.forced_setpoint,
                "opened_at": _iso(h.opened_at),
            }
            for eid, h in state.held.items()
        },
        "shortage_since": _iso(state.shortage_since),
        "surplus_since": _iso(state.surplus_since),
        "open_seconds_today": state.open_seconds_today,
        "day": state.day.isoformat() if state.day else None,
        "last_tick": _iso(state.last_tick),
    }


def circulation_from_dict(raw: Any) -> CirculationState:
    """Rebuild the circulation state; anything missing or malformed gets its default."""
    state = CirculationState()
    if not isinstance(raw, dict):
        return state
    held = raw.get("held")
    if isinstance(held, dict):
        for eid, item in held.items():
            if not isinstance(eid, str) or not isinstance(item, dict):
                continue
            forced = _parse_float(item.get("forced_setpoint"))
            opened = _parse_dt(item.get("opened_at"))
            if forced is None or opened is None:
                continue
            mode = item.get("restore_hvac_mode")
            state.held[eid] = HeldTrv(
                restore_setpoint=_parse_float(item.get("restore_setpoint")),
                restore_hvac_mode=mode if isinstance(mode, str) and mode else None,
                forced_setpoint=forced,
                opened_at=opened,
            )
    state.shortage_since = _parse_dt(raw.get("shortage_since"))
    state.surplus_since = _parse_dt(raw.get("surplus_since"))
    state.last_tick = _parse_dt(raw.get("last_tick"))
    state.open_seconds_today = _parse_float(raw.get("open_seconds_today")) or 0.0
    day = raw.get("day")
    if isinstance(day, str):
        try:
            state.day = date.fromisoformat(day)
        except ValueError:
            state.day = None
    return state


def heat_loss_to_dict(state: HeatLossState) -> dict[str, Any]:
    return {
        "day": state.day.isoformat() if state.day else None,
        "heat_wh": state.heat_wh,
        "degree_hours": state.degree_hours,
        "last_tick": _iso(state.last_tick),
        "yesterday_w_per_k": state.yesterday_w_per_k,
        "yesterday_heat_kwh": state.yesterday_heat_kwh,
        "hp_wh": state.hp_wh,
        "boiler_wh": state.boiler_wh,
        "elec_wh": state.elec_wh,
        "starts": state.starts,
        "run_seconds": state.run_seconds,
        "running": state.running,
        "supply_kh": state.supply_kh,
        "supply_hours": state.supply_hours,
        "outdoor_kh": state.outdoor_kh,
        "hours": state.hours,
        "indoor_kh": state.indoor_kh,
        "indoor_hours": state.indoor_hours,
        "boiler_by_hour": list(state.boiler_by_hour),
        "history": list(state.history),
    }


def heat_loss_from_dict(raw: Any) -> HeatLossState:
    state = HeatLossState()
    if not isinstance(raw, dict):
        return state
    day = raw.get("day")
    if isinstance(day, str):
        try:
            state.day = date.fromisoformat(day)
        except ValueError:
            state.day = None
    state.heat_wh = _parse_float(raw.get("heat_wh")) or 0.0
    state.degree_hours = _parse_float(raw.get("degree_hours")) or 0.0
    state.last_tick = _parse_dt(raw.get("last_tick"))
    state.yesterday_w_per_k = _parse_float(raw.get("yesterday_w_per_k"))
    state.yesterday_heat_kwh = _parse_float(raw.get("yesterday_heat_kwh"))
    for name in (
        "hp_wh",
        "boiler_wh",
        "elec_wh",
        "run_seconds",
        "supply_kh",
        "supply_hours",
        "outdoor_kh",
        "hours",
        "indoor_kh",
        "indoor_hours",
    ):
        setattr(state, name, max(0.0, _parse_float(raw.get(name)) or 0.0))
    by_hour = raw.get("boiler_by_hour")
    if isinstance(by_hour, list) and len(by_hour) == 24:
        state.boiler_by_hour = [max(0.0, _parse_float(v) or 0.0) for v in by_hour]
    starts = raw.get("starts")
    state.starts = starts if isinstance(starts, int) and not isinstance(starts, bool) and starts >= 0 else 0
    state.running = raw.get("running") is True
    history = raw.get("history")
    state.history = [d for d in history if isinstance(d, dict)][-HISTORY_DAYS:] if isinstance(history, list) else []
    return state


def snapshot(
    escalation: EscalationState, circulation: CirculationState, heat_loss: HeatLossState | None = None
) -> dict[str, Any]:
    """What is stored: escalation, circulation and heat-loss state."""
    return {
        "escalation": state_to_dict(escalation),
        "circulation": circulation_to_dict(circulation),
        "heat_loss": heat_loss_to_dict(heat_loss or HeatLossState()),
    }


def restore(raw: Any) -> tuple[EscalationState, CirculationState, HeatLossState]:
    """Inverse of `snapshot`; also reads the earlier format (escalation fields at top level)."""
    if isinstance(raw, dict) and "escalation" in raw:
        return (
            state_from_dict(raw.get("escalation")),
            circulation_from_dict(raw.get("circulation")),
            heat_loss_from_dict(raw.get("heat_loss")),
        )
    return state_from_dict(raw), CirculationState(), HeatLossState()


class EscalationStateStore:
    """Load once, save (delayed) after each cycle."""

    def __init__(self, hass: Any, domain: str) -> None:
        from homeassistant.helpers.storage import Store

        self._store: Any = Store(hass, STATE_VERSION, f"{domain}_hybrid_master_state")

    async def async_load(self) -> tuple[EscalationState, CirculationState, HeatLossState]:
        return restore(await self._store.async_load())

    def schedule_save(
        self, escalation: EscalationState, circulation: CirculationState, heat_loss: HeatLossState
    ) -> None:
        data = snapshot(escalation, circulation, heat_loss)
        self._store.async_delay_save(lambda: data, SAVE_DELAY_SECONDS)
