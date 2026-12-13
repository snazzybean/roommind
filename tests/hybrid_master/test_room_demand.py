"""Demand from RoomMind rooms (room_demand.py) and circulation TRVs that are room devices."""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from custom_components.roommind.hybrid_master import HybridMasterConfig, HybridMasterManager
from custom_components.roommind.hybrid_master.models import RoomDemandConfig
from custom_components.roommind.hybrid_master.room_demand import evaluate_room_demand

T0 = datetime(2026, 12, 4, 8, 0)
MASTER = "climate.master"
BED_TRV = "climate.bedroom_trv"
STUDY_TRV = "climate.study_trv"
HALL_TRV = "climate.hall_trv"
AC = "climate.study_ac"


def _trv(eid: str) -> dict:
    return {"entity_id": eid, "type": "trv"}


ROOMS = {
    "bedroom": {"devices": [_trv(BED_TRV)]},
    "study": {"devices": [_trv(STUDY_TRV), {"entity_id": AC, "type": "ac"}], "heat_source_orchestration": True},
    "hall": {"devices": [_trv(HALL_TRV)]},
}


def _rs(mode: str = "idle", power: int = 0, target: float | None = 20.0, sources: str | None = None) -> dict:
    return {"commanded_mode": mode, "heating_power": power, "heat_target": target, "active_heat_sources": sources}


def _eval(states: dict, cfg: RoomDemandConfig | None = None, *, active: bool = True, exclude: set | None = None):
    return evaluate_room_demand(
        ROOMS, states, cfg or RoomDemandConfig(), climate_control_active=active, exclude_trvs=exclude
    )


def test_heating_room_counts_from_min_power():
    res = _eval({"bedroom": _rs("heating", 40, 20.5), "hall": _rs("heating", 5, 22.0)})
    assert res.any_demand
    assert res.demanding_rooms == ["bedroom"]
    assert res.demanding_entities == [BED_TRV]
    # Only demanding rooms set the highest target; the hall heats too little.
    assert res.highest_target == 20.5
    assert res.covered_trvs == {BED_TRV, HALL_TRV}
    assert res.room_power == {"bedroom": 40, "hall": 5}


def test_room_heated_by_its_ac_alone_does_not_need_the_central_heating():
    res = _eval({"study": _rs("heating", 80, 21.0, sources="secondary")})
    assert not res.any_demand
    both = _eval({"study": _rs("heating", 80, 21.0, sources="both")})
    assert both.demanding_rooms == ["study"]


def test_nothing_in_evaluation_mode_or_when_off():
    states = {"bedroom": _rs("heating", 60)}
    assert _eval(states, active=False).covered_trvs == set()
    assert _eval(states, RoomDemandConfig(enabled=False)).covered_trvs == set()
    assert evaluate_room_demand(None, states, RoomDemandConfig(), climate_control_active=True).covered_trvs == set()


def test_excluded_rooms_disabled_rooms_and_held_trvs():
    rooms_cfg = RoomDemandConfig(exclude_rooms=["bedroom"])
    assert not _eval({"bedroom": _rs("heating", 60)}, rooms_cfg).any_demand
    held = _eval({"hall": _rs("heating", 60)}, exclude={HALL_TRV})
    assert not held.any_demand and HALL_TRV not in held.covered_trvs
    rooms = {"bedroom": {**ROOMS["bedroom"], "climate_control_enabled": False}}
    off = evaluate_room_demand(rooms, {"bedroom": _rs("heating", 60)}, RoomDemandConfig(), climate_control_active=True)
    assert not off.covered_trvs
    # A room without a state this cycle stays with the threshold rule.
    assert BED_TRV not in _eval({}).covered_trvs


# --- manager --------------------------------------------------------------------------------


def _hass(objs: dict) -> SimpleNamespace:
    return SimpleNamespace(states=SimpleNamespace(get=objs.get), services=SimpleNamespace(async_call=AsyncMock()))


def _states(bed_setpoint: float = 30.0) -> dict:
    # RoomMind drives the bedroom TRV with a proportional setpoint near its maximum: the threshold
    # rule would ignore it (above max room target); the room's own state is used instead.
    return {
        MASTER: SimpleNamespace(state="heat", attributes={"temperature": 19.0, "current_temperature": 19.5}),
        BED_TRV: SimpleNamespace(
            state="heat",
            attributes={"temperature": bed_setpoint, "current_temperature": 18.0, "hvac_action": "heating"},
        ),
        HALL_TRV: SimpleNamespace(
            state="heat",
            attributes={"temperature": 17.0, "current_temperature": 18.0, "hvac_action": "idle", "max_temp": 30},
        ),
    }


def _cfg(**kw) -> HybridMasterConfig:
    raw = {
        "enabled": True,
        "master_thermostat": MASTER,
        "system_mode": "boiler_only",
        "demand_groups": [{"name": "rooms", "delta": 0.5, "trvs": [BED_TRV]}],
        "escalation": {"debounce_start_minutes": 0, "presence_home_delay_minutes": 0},
    }
    raw.update(kw)
    return HybridMasterConfig.from_dict(raw)


@pytest.mark.asyncio
async def test_manager_escalates_on_a_room_roommind_heats():
    manager = HybridMasterManager(_hass(_states()), _cfg())
    rooms = {"bedroom": ROOMS["bedroom"]}
    decision = None
    for minute in (0, 1):
        decision = await manager.async_evaluate_and_apply(
            now=T0 + timedelta(minutes=minute),
            rooms=rooms,
            room_states={"bedroom": _rs("heating", 70, 20.5)},
        )
    assert decision is not None
    assert decision.metadata["demanding_rooms"] == ["bedroom"]
    assert BED_TRV in decision.demanding_entities
    assert "roommind_rooms" in decision.metadata["active_groups"]
    assert decision.highest_secondary_target == 20.5
    assert decision.active

    idle = await manager.async_evaluate_and_apply(
        now=T0 + timedelta(minutes=2), rooms=rooms, room_states={"bedroom": _rs("idle", 0)}
    )
    assert idle.metadata["demanding_rooms"] == []
    assert BED_TRV not in idle.demanding_entities


@pytest.mark.asyncio
async def test_without_room_states_the_threshold_rule_still_applies():
    manager = HybridMasterManager(_hass(_states(bed_setpoint=20.0)), _cfg())
    decision = await manager.async_evaluate_and_apply(now=T0)
    assert decision.demanding_entities == [BED_TRV]
    assert decision.metadata["demanding_rooms"] == []


@pytest.mark.asyncio
async def test_circulation_trv_in_a_room_is_held_via_roommind_and_handed_back_to_it():
    hass = _hass(_states())
    cfg = _cfg(
        system_mode="hybrid_heat_pump",
        circulation={"trvs": [HALL_TRV], "open_delay_minutes": 0, "close_delay_minutes": 0, "min_open": 2},
    )
    manager = HybridMasterManager(hass, cfg)
    rooms = {"hall": ROOMS["hall"]}
    decision = await manager.async_evaluate_and_apply(now=T0, rooms=rooms, room_states={"hall": _rs()})
    assert decision.metadata["circulation_entities"] == [HALL_TRV]
    assert decision.metadata["circulation_room_devices"] == [HALL_TRV]
    # The coordinator leaves it out of the hall's room control while held.
    assert manager.held_valves() == {HALL_TRV}

    # Switched off: no setpoint restore, RoomMind writes the room's own setpoint next cycle.
    manager.config = _cfg(enabled=False)
    hass.services.async_call.reset_mock()
    await manager.async_evaluate_and_apply(now=T0 + timedelta(minutes=1), rooms=rooms, room_states={})
    hass.services.async_call.assert_not_called()
    assert manager.held_valves() == set()


@pytest.mark.asyncio
async def test_dry_run_holds_nothing_for_roommind():
    cfg = _cfg(
        dry_run=True,
        system_mode="hybrid_heat_pump",
        circulation={"trvs": [HALL_TRV], "open_delay_minutes": 0, "min_open": 2},
    )
    manager = HybridMasterManager(_hass(_states()), cfg)
    decision = await manager.async_evaluate_and_apply(now=T0, rooms={"hall": ROOMS["hall"]}, room_states={})
    assert decision.metadata["circulation_entities"] == [HALL_TRV]
    assert manager.held_valves() == set()


def test_ac_that_may_only_cool_follows_the_outdoor_heating_limit():
    """Upstream 2.2.0 (#476): an AC heating limit at or above the outdoor heating limit sits the AC out."""
    rooms = {
        "study": {
            "devices": [_trv(STUDY_TRV), {"entity_id": AC, "type": "ac"}],
            "heat_source_orchestration": True,
            "temperature_sensor": "sensor.study_temp",
            "heat_source_ac_min_outdoor": 18.0,
        }
    }
    # RoomMind reports only the AC running; with the AC out of heating the TRVs carry the room.
    states = {"study": _rs("heating", 80, 21.0, sources="secondary")}
    sat_out = evaluate_room_demand(
        rooms, states, RoomDemandConfig(), climate_control_active=True, outdoor_heating_max=18.0
    )
    assert sat_out.demanding_rooms == ["study"]
    may_heat = evaluate_room_demand(
        rooms, states, RoomDemandConfig(), climate_control_active=True, outdoor_heating_max=22.0
    )
    assert not may_heat.any_demand
