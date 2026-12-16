"""WebSocket commands of the heat sources: counters, fuel log, maintenance, analytics, quick setpoints."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.roommind.const import DOMAIN
from custom_components.roommind.websocket_api import (
    websocket_heat_plants_analytics,
    websocket_heat_plants_log_fuel,
    websocket_heat_plants_maintenance,
    websocket_heat_plants_reset_stats,
    websocket_heat_plants_set_temperatures,
)

_reset = websocket_heat_plants_reset_stats.__wrapped__.__wrapped__
_log_fuel = websocket_heat_plants_log_fuel.__wrapped__
_maintenance = websocket_heat_plants_maintenance.__wrapped__
_analytics = websocket_heat_plants_analytics.__wrapped__
_set_temps = websocket_heat_plants_set_temperatures.__wrapped__

PLANT = {"id": "p1", "name": "Boiler", "plant_type": "pellet_boiler", "target_supply_temp": 55}


@pytest.fixture
def connection():
    conn = MagicMock()
    conn.user.is_admin = True
    return conn


@pytest.fixture
def ws(hass, store):
    hass.data[DOMAIN] = {"store": store}
    store.async_save_settings = AsyncMock()
    store.get_settings = MagicMock(return_value={"heat_plants": [PLANT], "heat_plant_state": {"p1": {}, "p2": {}}})
    return hass


def _coordinator(ok: bool = True) -> MagicMock:
    coord = MagicMock()
    coord.async_request_refresh = AsyncMock()
    mgr = coord._heat_plant_manager
    mgr.get_state.return_value = {"p1": {}}
    mgr.log_fuel.return_value = ok
    mgr.confirm_maintenance.return_value = ok
    mgr.async_apply_setpoints = AsyncMock()
    return coord


@pytest.mark.asyncio
async def test_reset_stats_with_and_without_coordinator(ws, store, connection):
    await _reset(ws, connection, {"id": 1, "plant_id": "p1"})
    store.async_save_settings.assert_awaited_with({"heat_plant_state": {"p2": {}}})
    await _reset(ws, connection, {"id": 2})
    store.async_save_settings.assert_awaited_with({"heat_plant_state": {}})
    coord = _coordinator()
    ws.data[DOMAIN]["coordinator"] = coord
    await _reset(ws, connection, {"id": 3, "plant_id": "p1"})
    coord._heat_plant_manager.reset_stats.assert_called_once_with("p1")
    coord.async_request_refresh.assert_awaited()
    connection.send_result.assert_called_with(3, {"success": True})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("handler", "msg"),
    [
        (_log_fuel, {"plant_id": "p1", "kg": 25.0, "mode": "refill", "bags": 1.0}),
        (_maintenance, {"plant_id": "p1", "action": "ash_cleaned"}),
    ],
)
async def test_fuel_and_maintenance(ws, store, connection, handler, msg):
    await handler(ws, connection, {"id": 1, **msg})
    connection.send_error.assert_called_once()
    assert connection.send_error.call_args[0][1] == "no_coordinator"

    connection.reset_mock()
    ws.data[DOMAIN]["coordinator"] = _coordinator(ok=False)
    await handler(ws, connection, {"id": 2, **msg})
    assert connection.send_error.call_args[0][1] == "not_found"

    connection.reset_mock()
    ws.data[DOMAIN]["coordinator"] = _coordinator(ok=True)
    await handler(ws, connection, {"id": 3, **msg})
    connection.send_result.assert_called_once_with(3, {"success": True})
    store.async_save_settings.assert_awaited_with({"heat_plant_state": {"p1": {}}})


@pytest.mark.asyncio
async def test_analytics_passes_range(ws, connection):
    with patch(
        "custom_components.roommind.websocket_api.build_heat_plants_analytics_data",
        AsyncMock(return_value={"plants": []}),
    ) as build:
        await _analytics(ws, connection, {"id": 1, "range": "7d", "start_ts": 1.0, "end_ts": 2.0})
    assert build.await_args.args[1] == "7d"
    assert build.await_args.kwargs == {"custom_start": 1.0, "custom_end": 2.0}
    connection.send_result.assert_called_once_with(1, {"plants": []})


@pytest.mark.asyncio
async def test_set_temperatures(ws, store, connection):
    await _set_temps(ws, connection, {"id": 1, "plant_id": "nope", "target_supply_temp": 60})
    assert connection.send_error.call_args[0][1] == "not_found"

    await _set_temps(ws, connection, {"id": 2, "plant_id": "p1", "target_supply_temp": 62, "boiler_mode": "auto"})
    saved = store.async_save_settings.await_args.args[0]["heat_plants"][0]
    assert saved["target_supply_temp"] == 62 and saved["boiler_mode"] == "auto"

    coord = _coordinator()
    ws.data[DOMAIN]["coordinator"] = coord
    await _set_temps(ws, connection, {"id": 3, "plant_id": "p1", "dhw_target_temp": 48})
    coord._heat_plant_manager.async_apply_setpoints.assert_awaited_once()
    assert connection.send_result.call_args[0][1]["plant"]["dhw_target_temp"] == 48
