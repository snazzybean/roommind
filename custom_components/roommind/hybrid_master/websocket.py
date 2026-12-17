"""WebSocket command for the Hybrid Master status shown on the settings page (read-only)."""

from __future__ import annotations

import logging
import time
from dataclasses import asdict
from datetime import datetime
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.components.websocket_api import ActiveConnection
from homeassistant.core import HomeAssistant, callback
from homeassistant.util import dt as dt_util

from ..const import DOMAIN
from . import HybridMasterManager
from .insights import LOOKBACK_DAYS, build_insights
from .radiators import RadiatorConfig

_LOGGER = logging.getLogger(__name__)

STATUS_COMMAND = "roommind/hybrid_master/status"
INSIGHTS_COMMAND = "roommind/hybrid_master/insights"


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def build_status(manager: HybridMasterManager | None) -> dict[str, Any]:
    """JSON-safe snapshot of the last decision and the escalation timers."""
    if manager is None:
        return {"running": False}
    state = manager.state
    reading = manager.read_heat_source()
    return {
        "running": True,
        # Found Quatt entities (also before Hybrid Master is switched on) and their values.
        "heat_source": {
            "entities": manager.quatt_entities(),
            "reading": reading.as_dict() if reading else None,
            "history": manager.heat_history(),
        },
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


def _trv_rooms(rooms: dict[str, Any]) -> dict[str, list[str]]:
    """RoomMind rooms with radiator valves: area id -> TRV entity ids."""
    result: dict[str, list[str]] = {}
    for area_id, room in rooms.items():
        if not isinstance(room, dict):
            continue
        trvs = [
            str(d["entity_id"])
            for d in room.get("devices") or []
            if isinstance(d, dict) and d.get("type") == "trv" and d.get("entity_id")
        ]
        if trvs:
            result[str(area_id)] = trvs
    return result


async def async_build_insights(hass: HomeAssistant, manager: HybridMasterManager | None) -> dict[str, Any]:
    """Energy-saving insights from the heat source days and the rooms' history (read-only)."""
    empty: dict[str, Any] = {"days": 0, "rooms": 0, "insights": []}
    if manager is None:
        return empty
    domain_data = hass.data.get(DOMAIN, {})
    store = domain_data.get("store")
    coordinator = domain_data.get("coordinator")
    history = getattr(coordinator, "_history_store", None)
    trv_rooms = _trv_rooms(store.get_rooms() if store else {})
    start = time.time() - LOOKBACK_DAYS * 86400

    def read_rooms() -> dict[str, list[dict[str, Any]]]:
        if history is None:
            return {}
        # History keeps 5-minute buckets older than 48 hours; the detail file has the rest.
        return {area: history.read_history(area, start_ts=start) + history.read_detail(area) for area in trv_rooms}

    rows = await hass.async_add_executor_job(read_rooms)
    by_trv = {r.entity_id: r for r in manager.config.radiators}
    radiators: dict[str, list[RadiatorConfig]] = {
        area: [by_trv[t] for t in trvs if t in by_trv] for area, trvs in trv_rooms.items()
    }
    settings = store.get_settings() if store else {}
    suggestion = None
    if not settings.get("flow_temp_sensor"):
        suggestion = manager.quatt_entities().get("supply_temp")
    return build_insights(
        manager.heat_history(),
        rows,
        radiators,
        manager.current_prices(),
        tz=dt_util.get_default_time_zone(),
        flow_sensor_suggestion=suggestion,
    )


@websocket_api.websocket_command({vol.Required("type"): INSIGHTS_COMMAND})
@websocket_api.async_response
async def websocket_hybrid_master_insights(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Return the energy-saving insights for the Analytics page."""
    coordinator = hass.data.get(DOMAIN, {}).get("coordinator")
    manager = getattr(coordinator, "_hybrid_master", None)
    try:
        result = await async_build_insights(hass, manager)
    except Exception:  # noqa: BLE001 - a broken file must not break the Analytics page
        _LOGGER.exception("Hybrid Master: building the energy-saving insights failed")
        connection.send_error(msg["id"], "insights_failed", "Could not build the insights, see the log")
        return
    connection.send_result(msg["id"], result)


@callback
def async_register_hybrid_master_commands(hass: HomeAssistant) -> None:
    """Register the Hybrid Master WebSocket commands."""
    websocket_api.async_register_command(hass, websocket_hybrid_master_status)
    websocket_api.async_register_command(hass, websocket_hybrid_master_insights)
