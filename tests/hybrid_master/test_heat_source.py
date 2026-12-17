"""Quatt integration data (hybrid_master/heat_source.py) and its use in the manager."""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from custom_components.roommind.hybrid_master import HybridMasterConfig, HybridMasterManager
from custom_components.roommind.hybrid_master.heat_source import (
    HISTORY_DAYS,
    HeatLossState,
    HeatSourceReading,
    discover_quatt_entities,
    flow_too_low,
    health_notes,
    read_heat_source,
    today_w_per_k,
    update_daily,
    update_heat_loss,
    yesterday_record,
)
from custom_components.roommind.hybrid_master.persistence import heat_loss_from_dict, heat_loss_to_dict

T0 = datetime(2026, 12, 4, 0, 0)
HUB = "abc123"
# Registry entries as the Quatt integration creates them: <hub>:<device>:<key>. Placeholders.
ENTRIES = [
    ("sensor.cic_mode", "quatt", f"{HUB}:cic:qc.supervisoryControlMode"),
    ("sensor.flow_supply", "quatt", f"{HUB}:flowmeter:flowMeter.waterSupplyTemperature"),
    ("sensor.hp1_water_in", "quatt", f"{HUB}:heatpump_1:hp1.temperatureWaterIn"),
    ("sensor.hp1_outside", "quatt", f"{HUB}:heatpump_1:hp1.temperatureOutside"),
    ("sensor.heat_power", "quatt", f"{HUB}:cic:computedHeatPower"),
    ("sensor.boiler_heat", "quatt", f"{HUB}:boiler:boiler.computedBoilerHeatPower"),
    ("sensor.cop_simple", "quatt", f"{HUB}:cic:computedCop"),
    ("sensor.cop_quatt", "quatt", f"{HUB}:cic:computedQuattCop"),
    ("binary_sensor.flame", "quatt", f"{HUB}:boiler:boiler.otFbFlameOn"),
    ("sensor.gas_price", "quatt", f"{HUB}:cic:qc.gasPriceUsed"),
    ("sensor.other", "other", f"{HUB}:cic:computedHeatPower"),
]
STATES = {
    "sensor.cic_mode": "3",
    "sensor.flow_supply": "38.5",
    "sensor.hp1_water_in": "33.0",
    "sensor.hp1_outside": "2.0",
    "sensor.heat_power": "4200",
    "sensor.boiler_heat": "1800",
    "sensor.cop_quatt": "3.1",
    "binary_sensor.flame": "on",
    "sensor.gas_price": "unavailable",
}


def _get(eid: str):
    return SimpleNamespace(state=STATES[eid], attributes={}) if eid in STATES else None


def test_discovery_by_key_with_preference_order():
    found = discover_quatt_entities(ENTRIES)
    assert found["mode"] == "sensor.cic_mode"
    assert found["cop"] == "sensor.cop_quatt"  # preferred over computedCop
    assert found["heat_power"] == "sensor.heat_power"  # not the non-Quatt entity
    assert "flow_rate" not in found


def test_reading_values_mode_and_boiler():
    reading = read_heat_source(_get, discover_quatt_entities(ENTRIES))
    assert reading.mode == 3 and reading.mode_name == "heat_pump_and_boiler"
    assert reading.total_heat_power == 6000
    assert reading.boiler_active is True and reading.boiler_flame is True
    assert reading.gas_price is None
    assert reading.as_dict()["supply_temp"] == 38.5


def test_heat_loss_per_day():
    state = HeatLossState()
    now = T0
    # 24 h at 3000 W with indoor 20, outdoor 0: 3000 W / 20 K = 150 W/K.
    for _ in range(24 * 6):  # 00:00 .. 23:50
        update_heat_loss(state, now, 3000.0, 20.0, 0.0)
        now += timedelta(minutes=10)
    assert today_w_per_k(state) == pytest.approx(150.0)
    update_heat_loss(state, T0 + timedelta(days=1, minutes=5), 3000.0, 20.0, 0.0)
    assert state.yesterday_w_per_k == pytest.approx(150.0)
    assert state.yesterday_heat_kwh == pytest.approx(72.0, rel=0.01)


def test_heat_loss_skips_gaps_and_missing_values():
    state = HeatLossState()
    update_heat_loss(state, T0, 3000.0, 20.0, 0.0)
    update_heat_loss(state, T0 + timedelta(hours=2), 3000.0, 20.0, 0.0)  # gap > 15 min
    update_heat_loss(state, T0 + timedelta(hours=2, minutes=10), None, 20.0, 0.0)
    assert state.heat_wh == 0.0 and today_w_per_k(state) is None


@pytest.mark.asyncio
async def test_manager_uses_quatt_for_outdoor_and_economic_values():
    master = "climate.master_thermostat"
    objs = {eid: _get(eid) for eid in STATES}
    objs[master] = SimpleNamespace(state="heat", attributes={"temperature": 19.0, "current_temperature": 19.2})
    hass = SimpleNamespace(states=SimpleNamespace(get=objs.get), services=SimpleNamespace(async_call=AsyncMock()))
    cfg = HybridMasterConfig.from_dict(
        {
            "enabled": True,
            "dry_run": True,
            "master_thermostat": master,
            "heat_source_driver": "quatt_cic",
            "economic_boost": {"enabled": True},
        }
    )
    manager = HybridMasterManager(hass, cfg)
    manager._quatt_entities = discover_quatt_entities(ENTRIES)
    decision = await manager.async_evaluate_and_apply(now=T0)
    source = decision.metadata["heat_source"]
    assert source["mode_name"] == "heat_pump_and_boiler" and source["total_heat_power"] == 6000
    assert decision.metadata["circulation_missing"] is True  # dry-run still evaluates

    manager.update_config(HybridMasterConfig.from_dict({"enabled": True, "heat_source_driver": "generic"}))
    assert manager.quatt_entities() == {}


# --- flow check, daily figures, health ------------------------------------------------------


def test_flow_too_low_only_while_the_heat_pump_runs():
    running = HeatSourceReading(mode=2, flow_rate=350.0)
    assert flow_too_low(running, 500)
    assert not flow_too_low(running, 0)  # off
    assert not flow_too_low(HeatSourceReading(mode=4, flow_rate=350.0), 500)  # boiler only
    assert not flow_too_low(HeatSourceReading(mode=2, flow_rate=None), 500)
    assert flow_too_low(HeatSourceReading(heat_power=3000.0, flow_rate=350.0), 500)  # no mode sensor
    assert not flow_too_low(None, 500)


def _day(state: HeatLossState, start: datetime, pattern) -> None:
    """One day in 10-minute steps; pattern(i) -> reading."""
    now = start
    for i in range(24 * 6):
        update_daily(state, now, pattern(i), 20.0, 0.0)
        now += timedelta(minutes=10)


def test_daily_figures_energy_split_starts_and_history():
    state = HeatLossState()

    def pattern(i: int) -> HeatSourceReading:
        # Heat pump runs 50 of every 60 minutes (24 starts), the boiler adds 1000 W all day.
        on = i % 6 != 5
        return HeatSourceReading(
            mode=3 if on else 1,
            heat_power=3000.0 if on else 0.0,
            boiler_heat_power=1000.0,
            electric_power=1000.0 if on else 0.0,
            supply_temp=40.0,
        )

    _day(state, T0, pattern)
    assert state.starts == 24
    update_daily(state, T0 + timedelta(days=1), pattern(0), 20.0, 0.0)  # starts again at midnight
    assert state.starts == 1 and state.running
    rec = yesterday_record(state)
    assert rec is not None and rec["date"] == "2026-12-04"
    assert rec["starts"] == 24 and rec["avg_run_min"] == pytest.approx(50.0, abs=1)
    assert rec["cop"] == pytest.approx(3.0, abs=0.05)
    assert rec["boiler_share"] == pytest.approx(29, abs=1)  # 24 kWh boiler of ~84 kWh
    # The boiler assisted all day (mode 3): the supply says nothing about the heat pump alone.
    assert rec["avg_outdoor"] == 0.0 and rec["avg_supply"] is None
    assert rec["health"] == []
    assert sum(rec["boiler_by_hour"]) == pytest.approx(24.0, abs=0.25) and rec["boiler_by_hour"][7] == pytest.approx(
        1.0
    )
    assert state.yesterday_w_per_k == rec["w_per_k"]

    restored = heat_loss_from_dict(heat_loss_to_dict(state))
    assert restored.history == state.history and restored.running and restored.starts == 1


def test_history_is_capped():
    state = HeatLossState()
    for day in range(HISTORY_DAYS + 5):
        update_daily(state, T0 + timedelta(days=day), HeatSourceReading(heat_power=1000.0), 20.0, 0.0)
    assert len(state.history) == HISTORY_DAYS
    assert heat_loss_from_dict({"history": [{}] * (HISTORY_DAYS + 3), "starts": True}).starts == 0


def test_health_notes():
    assert health_notes({"starts": 20, "avg_run_min": 8.0}) == ["short_cycling"]
    assert health_notes({"starts": 3, "avg_run_min": 8.0}) == []
    assert health_notes({"avg_supply": 43.0, "avg_outdoor": 5.0}) == []  # curve 30 + 8 = 38, margin 5
    assert health_notes({"avg_supply": 44.0, "avg_outdoor": 5.0}) == ["supply_high"]


@pytest.mark.asyncio
async def test_low_flow_keeps_one_more_radiator_open():
    master, hall, bath = "climate.master_thermostat", "climate.hall_trv", "climate.bath_trv"
    objs = {eid: _get(eid) for eid in STATES}
    objs["sensor.flow"] = SimpleNamespace(state="300", attributes={})
    objs["sensor.cic_mode"] = SimpleNamespace(state="2", attributes={})
    objs[master] = SimpleNamespace(state="heat", attributes={"temperature": 19.0, "current_temperature": 19.2})
    for eid in (hall, bath):
        objs[eid] = SimpleNamespace(
            state="heat", attributes={"temperature": 17.0, "current_temperature": 18.0, "hvac_action": "idle"}
        )
    hass = SimpleNamespace(states=SimpleNamespace(get=objs.get), services=SimpleNamespace(async_call=AsyncMock()))
    circulation = {"trvs": [hall, bath], "open_delay_minutes": 0, "min_open": 1, "min_flow_lph": 500}
    cfg = HybridMasterConfig.from_dict(
        {"enabled": True, "master_thermostat": master, "heat_source_driver": "quatt_cic", "circulation": circulation}
    )
    manager = HybridMasterManager(hass, cfg)
    manager._quatt_entities = {**discover_quatt_entities(ENTRIES), "flow_rate": "sensor.flow"}
    decision = await manager.async_evaluate_and_apply(now=T0)
    assert decision.metadata["circulation_flow_low"] is True
    assert decision.metadata["circulation_entities"] == [hall, bath]


def test_supply_counts_only_while_the_heat_pump_runs_alone_and_an_outage_is_no_start():
    state = HeatLossState()
    t = T0
    for i in range(120):
        reading = HeatSourceReading(mode=2, heat_power=3000.0, electric_power=800.0, supply_temp=35.0)
        if i % 10 == 5:
            reading = HeatSourceReading()  # Quatt briefly unavailable
        update_daily(state, t, reading, 20.0, 5.0)
        t += timedelta(minutes=1)
    assert state.starts == 1
    assert state.supply_hours == pytest.approx(108 / 60, abs=0.05)
