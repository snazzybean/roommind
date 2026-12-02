"""WebSocket command for the Hybrid Master status shown on the settings page (read-only)."""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.components.websocket_api import ActiveConnection
from homeassistant.core import HomeAssistant, callback

from ..const import DOMAIN
from . import HybridMasterManager

STATUS_COMMAND = "roommind/hybrid_master/status"


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def build_status(manager: HybridMasterManager | None) -> dict[str, Any]:
    """JSON-safe snapshot of the last decision and the escalation timers."""
    if manager is None:
        return {"running": False}
    state = manager.state
    return {
        "running": True,
        "decision": asdict(manager.last_decision),
        "state": {
            "tado_basis": state.tado_basis,
            "last_written_target": state.last_written_target,
            "last_written_at": _iso(state.last_written_at),
            "demand_active_since": _iso(state.demand_active_since),
            "demand_cleared_since": _iso(state.demand_cleared_since),
            "economic_boost_active": state.economic_boost_active,
        },
    }


@websocket_api.websocket_command({vol.Required("type"): STATUS_COMMAND})
@websocket_api.async_response
async def websocket_hybrid_master_status(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Return what Hybrid Master decided in the last coordinator cycle."""
    coordinator = hass.data.get(DOMAIN, {}).get("coordinator")
    # The manager lives on the coordinator (fork hook, see hybrid_master/README.md).
    manager = getattr(coordinator, "_hybrid_master", None)
    connection.send_result(msg["id"], build_status(manager))


@callback
def async_register_hybrid_master_commands(hass: HomeAssistant) -> None:
    """Register the Hybrid Master WebSocket commands."""
    websocket_api.async_register_command(hass, websocket_hybrid_master_status)
