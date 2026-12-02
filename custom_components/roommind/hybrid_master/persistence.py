"""Keep the escalation state across Home Assistant restarts.

Without it, a restart while the master is raised loses which setpoints this layer wrote: the
raised value is then read as the new basis and "back to basis" returns to it. The state is a
few numbers and timestamps, saved in `.storage/<domain>_hybrid_master_state` with Home
Assistant's own Store (saves are coalesced, so a write per cycle is cheap).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .escalation import EscalationState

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


class EscalationStateStore:
    """Load once, save (delayed) after each cycle."""

    def __init__(self, hass: Any, domain: str) -> None:
        from homeassistant.helpers.storage import Store

        self._store: Any = Store(hass, STATE_VERSION, f"{domain}_hybrid_master_state")

    async def async_load(self) -> EscalationState:
        return state_from_dict(await self._store.async_load())

    def schedule_save(self, state: EscalationState) -> None:
        snapshot = state_to_dict(state)
        self._store.async_delay_save(lambda: snapshot, SAVE_DELAY_SECONDS)
