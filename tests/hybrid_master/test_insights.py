"""Energy-saving insights (insights.py) and their WebSocket command."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.roommind.hybrid_master import websocket as ws
from custom_components.roommind.hybrid_master.insights import (
    Prices,
    build_insights,
    room_stats,
)
from custom_components.roommind.hybrid_master.radiators import RadiatorConfig
from custom_components.roommind.hybrid_master.websocket import _trv_rooms, async_build_insights

T0 = datetime(2026, 12, 1, tzinfo=UTC).timestamp()


def rows(hours: float, **values):
    """One row per 5 minutes for ``hours`` hours, heating, with the given values."""
    base = {"mode": "heating", "room_temp": 20.0, "target_temp": 20.0, "heating_power": 30, "window_open": "False"}
    base.update(values)
    return [{**base, "timestamp": T0 + i * 300} for i in range(int(hours * 12))]


def day(**values):
    base = {"heat_kwh": 40.0, "boiler_kwh": 0.0, "w_per_k": 150.0, "avg_supply": 38.0, "avg_outdoor": 3.0}
    base.update(values)
    return base


def ids(result):
    return [i["id"] for i in result["insights"]]


def test_room_stats_count_hours_per_situation():
    stats = room_stats(rows(10, room_temp=19.0, heating_power=100) + rows(2, window_open="True")[:0])
    assert stats.heating_hours == pytest.approx(10, abs=0.01)
    assert stats.full_open_share == pytest.approx(1.0)
    gap = [{**rows(1)[0], "timestamp": T0}, {**rows(1)[0], "timestamp": T0 + 86400}]
    assert room_stats(gap).heating_hours == pytest.approx(0.25 + 300 / 3600)  # a gap counts at most 15 min
    assert room_stats([{"timestamp": "x"}, {"timestamp": float("nan")}]).heating_hours == 0


def test_bottleneck_room_with_radiator_upgrade():
    rooms = {"bedroom": rows(20, room_temp=18.5, target_temp=19.0, heating_power=100), "living": rows(20)}
    rad = RadiatorConfig("climate.trv", "11", length_cm=100, height_mm=600)
    result = build_insights([day()] * 7, rooms, {"bedroom": [rad]})
    tip = result["insights"][0]
    assert tip["id"] == "bottleneck_room" and tip["area_id"] == "bedroom" and tip["pct"] == 100
    assert tip["upgrade_to"] == "21" and tip["supply_drop"] >= 1 and tip["cop_gain_pct"] > 0
    # A datasheet value or a convector: no type upgrade to suggest.
    conv = RadiatorConfig("climate.trv", "convector", rated_w=1500)
    assert "upgrade_to" not in build_insights([day()] * 7, rooms, {"bedroom": [conv]})["insights"][0]


def test_curve_lower_when_every_room_is_comfortable():
    result = build_insights([day()] * 7, {"a": rows(20), "b": rows(20)})
    assert ids(result)[0] == "curve_lower" and result["insights"][0]["avg_supply"] == 38.0
    assert result["rooms"] == 2 and result["days"] == 7
    # Too little heating time: no conclusion about the rooms.
    assert "curve_lower" not in ids(build_insights([day()] * 7, {"a": rows(2)}))


def test_boiler_in_the_morning_after_a_night_setback():
    hours = [0.0] * 24
    hours[6] = hours[7] = 2.0
    days = [day(boiler_kwh=4.0, boiler_by_hour=hours)] * 7
    night = [{**r, "target_temp": 16.0} for r in rows(24)]
    for r in night:
        hour = datetime.fromtimestamp(r["timestamp"], UTC).hour
        r["target_temp"] = 16.0 if 1 <= hour <= 5 else 20.0
    prices = Prices(electricity_eur_kwh=0.30, boiler_heat_eur_kwh=0.13, cop=4.0)
    result = build_insights(days, {"a": night}, prices=prices, tz=UTC)
    tip = next(i for i in result["insights"] if i["id"] == "night_setback")
    assert tip["setback_k"] == 4.0 and tip["morning_pct"] == 100 and tip["peak_hours"][:2] == [6, 7]
    assert tip["extra_eur"] == pytest.approx(28 * (0.13 - 0.075))
    # Without a setback it is just the boiler hours.
    assert "boiler_hours" in ids(build_insights(days, {"a": rows(24)}, tz=UTC))


def test_short_cycling_window_overshoot_and_flow_sensor():
    days = [day(health=["short_cycling"], avg_run_min=6)] * 4
    rooms = {
        "a": rows(20, window_open="True"),
        "b": rows(20, room_temp=21.5, target_temp=20.0, heating_power=20),
    }
    result = build_insights(days, rooms, flow_sensor_suggestion="sensor.quatt_supply")
    assert {"short_cycling", "window_heating", "overshoot", "flow_sensor", "per_degree"} <= set(ids(result))
    assert len(result["insights"]) <= 6 and ids(result)[-1] == "per_degree"


def test_per_degree_with_price_and_trend():
    days = [day(w_per_k=100.0)] * 10 + [day(w_per_k=130.0)] * 7
    result = build_insights(days, {}, prices=Prices(electricity_eur_kwh=0.30, cop=4.0))
    tip = result["insights"][-1]
    assert tip["kwh_per_week"] == pytest.approx(130 * 168 / 1000, abs=0.1)
    assert tip["eur_per_week"] == pytest.approx(tip["kwh_per_week"] * 0.075, abs=0.01)
    assert tip["change_pct"] == 30


def test_nothing_known_gives_no_tips():
    assert build_insights([], {}) == {"days": 0, "rooms": 0, "insights": []}
    assert build_insights([None, "x", {"w_per_k": "nan"}], {}) == {"days": 1, "rooms": 0, "insights": []}  # type: ignore[list-item]


def test_trv_rooms_skips_anything_odd():
    rooms = {"a": {"devices": [{"type": "trv", "entity_id": "climate.a"}, {"type": "ac"}, "x"]}, "b": None, "c": {}}
    assert _trv_rooms(rooms) == {"a": ["climate.a"]}


async def test_async_build_insights_reads_history(hass):
    store = MagicMock()
    store.get_rooms.return_value = {"bed": {"devices": [{"type": "trv", "entity_id": "climate.bed"}]}}
    store.get_settings.return_value = {}
    history = MagicMock()
    history.read_history.return_value = rows(20, room_temp=18.0, heating_power=100)
    history.read_detail.return_value = []
    hass.data[ws.DOMAIN] = {"store": store, "coordinator": SimpleNamespace(_history_store=history)}
    manager = MagicMock()
    manager.config.radiators = [RadiatorConfig("climate.bed", "22", length_cm=100)]
    manager.heat_history.return_value = [day()] * 7
    manager.current_prices.return_value = Prices()
    manager.quatt_entities.return_value = {"supply_temp": "sensor.supply"}
    result = await async_build_insights(hass, manager)
    assert ids(result)[0] == "bottleneck_room" and "flow_sensor" in ids(result)
    assert await async_build_insights(hass, None) == {"days": 0, "rooms": 0, "insights": []}


def _price_hass(states: dict):
    get = {k: SimpleNamespace(state=v, attributes={}) for k, v in states.items()}.get
    return SimpleNamespace(states=SimpleNamespace(get=get))


def test_current_prices_from_sensors_and_the_days_cop():
    from custom_components.roommind.hybrid_master import HybridMasterConfig, HybridMasterManager

    cfg = HybridMasterConfig.from_dict(
        {
            "heat_source_driver": "generic",
            "economic_boost": {
                "gas_price_sensor": "sensor.gas",
                "electricity_price_sensor": "sensor.elec",
                "boiler_efficiency": 0.9,
            },
        }
    )
    manager = HybridMasterManager(_price_hass({"sensor.gas": "1.20", "sensor.elec": "0.28"}), cfg)
    manager.heat_loss.history = [{"cop": 4.0}, {"cop": 3.0}, {"cop": None}, {"cop": "bad"}]
    prices = manager.current_prices()
    assert prices.cop == 3.5 and prices.electricity_eur_kwh == 0.28
    assert prices.boiler_heat_eur_kwh == pytest.approx(1.20 / 9.77 / 0.9)
    assert prices.heat_pump_heat_eur_kwh == pytest.approx(0.08)
    assert Prices(electricity_eur_kwh=0.3, cop=0).heat_pump_heat_eur_kwh is None
    nothing = HybridMasterManager(_price_hass({}), HybridMasterConfig.from_dict({"heat_source_driver": "generic"}))
    assert nothing.current_prices() == Prices()


async def test_insights_command_answers_or_reports_an_error(hass):
    connection = MagicMock()
    hass.data[ws.DOMAIN] = {"coordinator": SimpleNamespace(_hybrid_master=None)}
    handler = ws.websocket_hybrid_master_insights.__wrapped__  # without the async_response wrapper
    await handler(hass, connection, {"id": 1, "type": ws.INSIGHTS_COMMAND})
    connection.send_result.assert_called_once_with(1, {"days": 0, "rooms": 0, "insights": []})

    broken = MagicMock()
    broken.heat_history.side_effect = OSError("disk")
    hass.data[ws.DOMAIN] = {"coordinator": SimpleNamespace(_hybrid_master=broken, _history_store=None)}
    await handler(hass, connection, {"id": 2, "type": ws.INSIGHTS_COMMAND})
    assert connection.send_error.call_args.args[:2] == (2, "insights_failed")
