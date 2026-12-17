"""Paced writes, back to basis when not steering, circulation v2, room quorum, Carnot.

Placeholder entity ids only.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock

import pytest

from custom_components.roommind.hybrid_master import HybridMasterConfig, HybridMasterManager
from custom_components.roommind.hybrid_master.circulation import CirculationState, TrvFlow, evaluate_circulation
from custom_components.roommind.hybrid_master.heat_source import (
    HeatSourceReading,
    carnot_percent,
    health_notes,
)
from custom_components.roommind.hybrid_master.master_sync import async_sync_master_and_trvs
from custom_components.roommind.hybrid_master.models import CirculationConfig, RoomDemandConfig
from custom_components.roommind.hybrid_master.room_demand import evaluate_room_demand
from custom_components.roommind.hybrid_master.write_guard import DWELL, MAX_WAIT, WriteGuard

T0 = datetime(2026, 12, 14, 8, 0)
MASTER = "climate.master_thermostat"
ZONE = "climate.living_trv"
ROOM = "climate.bedroom_trv"
HALL = "climate.hall_trv"
BATH = "climate.bath_trv"
STUDY = "climate.study_trv"


def _state(attrs: dict, *, state: str = "heat", context=None) -> SimpleNamespace:
    return SimpleNamespace(state=state, attributes=attrs, context=context)


def _hass(states: dict[str, SimpleNamespace]) -> SimpleNamespace:
    return SimpleNamespace(states=SimpleNamespace(get=states.get), services=SimpleNamespace(async_call=AsyncMock()))


def _master_calls(hass: SimpleNamespace, entity: str = MASTER) -> list:
    return [c for c in hass.services.async_call.call_args_list if c.args[2].get("entity_id") == entity]


# --- write_guard -------------------------------------------------------------------------------


def test_guard_sends_a_new_value_at_once_and_resends_the_same_value_after_a_growing_wait():
    guard = WriteGuard()
    assert guard.should_send(MASTER, 20.5, 20.0, T0)
    guard.record_sent(MASTER, 20.5, T0, master=True)
    # The thermostat still shows the old value: no resend within the dwell.
    assert not guard.should_send(MASTER, 20.5, 20.0, T0 + DWELL - timedelta(seconds=1))
    assert guard.should_send(MASTER, 20.5, 20.0, T0 + DWELL)
    guard.record_sent(MASTER, 20.5, T0 + DWELL, master=True)
    assert not guard.should_send(MASTER, 20.5, 20.0, T0 + DWELL + DWELL)  # wait doubled
    assert guard.should_send(MASTER, 20.5, 20.0, T0 + DWELL + 2 * DWELL)
    # A different decision is never held back by the old one.
    assert guard.should_send(MASTER, 21.0, 20.0, T0 + DWELL + timedelta(seconds=1))
    assert guard.master_writes_today == 2 and guard.resends_today == 1


def test_guard_wait_is_capped_and_ends_when_the_device_shows_the_value():
    guard = WriteGuard()
    waits = []
    for i in range(4):
        guard.record_sent(ZONE, 19.0, T0 + timedelta(hours=i))
        waits.append(guard.pending[ZONE].wait())
    assert waits == [DWELL, 2 * DWELL, 4 * DWELL, 8 * DWELL] and max(waits) <= MAX_WAIT
    assert not guard.should_send(ZONE, 19.0, 19.0, T0 + timedelta(hours=10))
    assert ZONE not in guard.pending


def test_guard_budget_counts_master_writes_per_day():
    guard = WriteGuard()
    guard.record_sent(MASTER, 20.5, T0, master=True)
    guard.record_sent(ZONE, 19.0, T0)
    assert guard.master_writes_today == 1
    assert guard.budget_left(2, T0) and not guard.budget_left(1, T0) and guard.budget_left(0, T0)
    assert guard.budget_left(1, T0 + timedelta(days=1))  # new day


# --- master_sync with the guard ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_sync_does_not_resend_while_a_cloud_thermostat_reports_late():
    hass = _hass({MASTER: _state({"temperature": 20.0})})
    guard = WriteGuard()
    kwargs = dict(
        master_thermostat=MASTER,
        master_zone_trvs=[],
        desired_master_target=20.5,
        hold_master_zone_trvs=False,
        tado_basis=20.0,
        guard=guard,
    )
    first = await async_sync_master_and_trvs(hass, now=T0, **kwargs)
    second = await async_sync_master_and_trvs(hass, now=T0 + timedelta(minutes=1), **kwargs)
    assert first.master_updated and not second.master_updated
    assert second.waiting_for_device == [MASTER]
    assert len(_master_calls(hass)) == 1
    third = await async_sync_master_and_trvs(hass, now=T0 + DWELL, **kwargs)
    assert third.master_updated and len(_master_calls(hass)) == 2


@pytest.mark.asyncio
async def test_daily_limit_holds_back_raises_but_never_the_return_to_basis():
    hass = _hass({MASTER: _state({"temperature": 21.0})})
    guard = WriteGuard()
    guard.record_sent(MASTER, 21.0, T0, master=True)
    guard.forget(MASTER)
    common = dict(master_thermostat=MASTER, master_zone_trvs=[], hold_master_zone_trvs=False, tado_basis=20.0)
    raise_ = await async_sync_master_and_trvs(
        hass, desired_master_target=21.5, guard=guard, now=T0, max_master_writes_per_day=1, **common
    )
    assert raise_.budget_blocked and not raise_.master_updated
    back = await async_sync_master_and_trvs(
        hass, desired_master_target=20.0, guard=guard, now=T0, max_master_writes_per_day=1, **common
    )
    assert back.master_updated and back.master_target_sent == 20.0


# --- back to basis while not steering ------------------------------------------------------------


def _manager(**raw) -> tuple[HybridMasterManager, SimpleNamespace, dict]:
    states = {
        MASTER: _state({"temperature": 20.0, "current_temperature": 19.5}),
        ZONE: _state({"temperature": 20.0, "current_temperature": 20.0}),
        ROOM: _state({"temperature": 21.0, "current_temperature": 18.0}),
    }
    hass = _hass(states)
    cfg = {
        "enabled": True,
        "master_thermostat": MASTER,
        "master_zone_trvs": [ZONE],
        "demand_groups": [{"name": "rooms", "delta": 0.5, "trvs": [ROOM]}],
        "escalation": {"debounce_start_minutes": 0, "presence_home_delay_minutes": 0, "min_change_minutes": 0},
        "system_mode": "boiler_only",
    }
    cfg.update(raw)
    return HybridMasterManager(hass, HybridMasterConfig.from_dict(cfg)), hass, states


@pytest.mark.asyncio
async def test_switching_climate_control_off_while_raised_puts_the_master_back_on_basis():
    manager, hass, states = _manager()
    decision = await manager.async_evaluate_and_apply(now=T0)
    assert decision.active and decision.master_target == 20.5
    states[MASTER].attributes["temperature"] = 20.5  # the thermostat shows the raise
    hass.services.async_call.reset_mock()

    off = await manager.async_evaluate_and_apply(now=T0 + timedelta(minutes=1), climate_control_active=False)
    assert off.reason == "climate_control_off" and off.metadata["restoring_basis"] is True
    hass.services.async_call.assert_any_call(
        "climate", "set_temperature", {"entity_id": MASTER, "temperature": 20.0}, blocking=False, context=ANY
    )
    states[MASTER].attributes["temperature"] = 20.0
    done = await manager.async_evaluate_and_apply(now=T0 + timedelta(minutes=2), climate_control_active=False)
    assert done.metadata["restoring_basis"] is False
    assert manager.state.escalated is False and manager.state.written_targets == []


@pytest.mark.asyncio
async def test_shutdown_puts_a_raised_master_back_and_dry_run_never_writes():
    manager, hass, states = _manager()
    await manager.async_evaluate_and_apply(now=T0)
    states[MASTER].attributes["temperature"] = 20.5
    hass.services.async_call.reset_mock()
    await manager.async_shutdown()
    hass.services.async_call.assert_any_call(
        "climate", "set_temperature", {"entity_id": MASTER, "temperature": 20.0}, blocking=False, context=ANY
    )

    dry, dry_hass, _ = _manager(dry_run=True)
    await dry.async_evaluate_and_apply(now=T0)
    await dry.async_evaluate_and_apply(now=T0 + timedelta(minutes=1), climate_control_active=False)
    await dry.async_shutdown()
    dry_hass.services.async_call.assert_not_called()


@pytest.mark.asyncio
async def test_prepare_loads_config_and_held_valves_before_the_rooms_run():
    store = SimpleNamespace(schedule_save=lambda *a: None)
    circulation = CirculationState()
    from custom_components.roommind.hybrid_master.circulation import HeldTrv

    circulation.held[HALL] = HeldTrv(
        restore_setpoint=17.0, restore_hvac_mode="heat", forced_setpoint=30.0, opened_at=T0
    )

    async def async_load():
        from custom_components.roommind.hybrid_master.escalation import EscalationState
        from custom_components.roommind.hybrid_master.heat_source import HeatLossState

        return EscalationState(), circulation, HeatLossState()

    store.async_load = async_load
    # As in the coordinator: built without a config, which only arrives with the settings.
    manager = HybridMasterManager(_hass({}), state_store=store)
    assert manager.held_valves() == set()  # nothing loaded yet: the race after a restart
    await manager.async_prepare({"enabled": True, "master_thermostat": MASTER})
    assert manager.held_valves() == {HALL}


# --- another controller on the master-zone TRVs --------------------------------------------------


def _call(entity_id, *, user_id=None, parent_id=None, service="set_temperature", domain="climate"):
    return SimpleNamespace(
        data={"domain": domain, "service": service, "service_data": {"entity_id": entity_id, "temperature": 21}},
        context=SimpleNamespace(user_id=user_id, parent_id=parent_id),
    )


@pytest.mark.asyncio
async def test_a_service_call_by_an_automation_to_a_master_zone_trv_is_reported():
    manager, _, _ = _manager()
    manager._on_service_call(_call(ZONE, parent_id="01AUTOMATIONCONTEXT"))
    manager._on_service_call(_call([ZONE, ROOM]))  # a script, entity list
    decision = await manager.async_evaluate_and_apply(now=T0)
    assert decision.metadata["foreign_writes"] == {ZONE: 2}
    assert decision.metadata["other_controller"] is True


@pytest.mark.asyncio
async def test_people_roommind_and_other_entities_are_not_another_controller():
    manager, _, _ = _manager()
    manager._on_service_call(_call(ZONE, user_id="person"))
    manager._on_service_call(_call(ZONE, parent_id="roommind"))
    manager._on_service_call(_call(ROOM))
    manager._on_service_call(_call(ZONE, domain="light"))
    manager._on_service_call(SimpleNamespace(data={"domain": "climate", "service": "set_temperature"}, context=None))
    # A TRV that rounds or reports late is no service call at all.
    decision = await manager.async_evaluate_and_apply(now=T0)
    assert decision.metadata["foreign_writes"] == {}


# --- circulation v2 --------------------------------------------------------------------------------


def _flow(eid: str, *, open_: bool = False, sp: float = 17.0, max_sp: float = 30.0) -> TrvFlow:
    return TrvFlow(entity_id=eid, available=True, open=open_, setpoint=sp, hvac_mode="heat", max_setpoint=max_sp)


CIRC = CirculationConfig(trvs=[HALL, BATH, STUDY], open_delay_minutes=5, close_delay_minutes=5, min_open=1)


def test_circulation_opens_at_once_when_heating_starts_and_hands_back_when_it_stops():
    state = CirculationState()
    cands = [_flow(HALL), _flow(BATH)]
    opened = evaluate_circulation(state, CIRC, T0, cands, [], heating=True)
    assert opened.reason == "opened" and opened.opens == [(HALL, 30.0)]  # no open delay at the start

    held = [_flow(HALL, sp=30.0, open_=False), _flow(BATH)]
    stop = evaluate_circulation(state, CIRC, T0 + timedelta(minutes=10), held, [], heating=False)
    assert stop.reason == "holding_until_heat_stops" and HALL in state.held
    gone = evaluate_circulation(state, CIRC, T0 + timedelta(minutes=16), held, [], heating=False)
    assert gone.reason == "not_heating" and gone.releases == [(HALL, 17.0, "heat")]
    idle = evaluate_circulation(state, CIRC, T0 + timedelta(minutes=17), cands, [], heating=False)
    assert idle.reason == "not_heating" and not idle.opens


def test_circulation_keeps_the_old_behaviour_when_heating_is_unknown_or_the_option_is_off():
    state = CirculationState()
    evaluate_circulation(state, CIRC, T0, [_flow(HALL)], [], heating=None)
    assert evaluate_circulation(state, CIRC, T0 + timedelta(minutes=5), [_flow(HALL)], [], heating=None).opens
    always = CirculationConfig(trvs=[HALL], open_delay_minutes=0, min_open=1, only_while_heating=False)
    assert evaluate_circulation(CirculationState(), always, T0, [_flow(HALL)], [], heating=False).opens


def test_circulation_opens_the_coldest_room_first_at_the_configured_setpoint():
    cfg = CirculationConfig(trvs=[HALL, BATH, STUDY], open_delay_minutes=0, min_open=1, open_setpoint=24.0)
    deficits = {HALL: -0.5, BATH: -4.0, STUDY: 1.5}  # the bathroom is 4 K too warm
    action = evaluate_circulation(
        CirculationState(), cfg, T0, [_flow(HALL), _flow(BATH), _flow(STUDY, max_sp=22.0)], [], deficits=deficits
    )
    assert action.opens == [(STUDY, 22.0)]  # coldest room; capped by the TRV's own maximum
    plain = evaluate_circulation(
        CirculationState(),
        CirculationConfig(trvs=[HALL, BATH], open_delay_minutes=0, min_open=1, prefer_cold_rooms=False),
        T0,
        [_flow(HALL), _flow(BATH)],
        [],
        deficits={HALL: -3.0, BATH: 2.0},
    )
    assert plain.opens == [(HALL, 30.0)]  # list order


def test_a_held_trv_in_a_room_that_got_too_warm_is_swapped_for_a_colder_one():
    cfg = CirculationConfig(trvs=[BATH, STUDY], open_delay_minutes=0, close_delay_minutes=0, min_open=1)
    state = CirculationState()
    evaluate_circulation(state, cfg, T0, [_flow(BATH), _flow(STUDY)], [], deficits={BATH: 0.5, STUDY: 0.2})
    assert set(state.held) == {BATH}
    warm = {BATH: -1.5, STUDY: 0.2}
    swap = evaluate_circulation(
        state, cfg, T0 + timedelta(minutes=1), [_flow(BATH, sp=30.0), _flow(STUDY)], [], deficits=warm
    )
    assert swap.reason == "swapped_to_colder_room"
    assert swap.releases == [(BATH, 17.0, "heat")] and swap.opens == [(STUDY, 30.0)]
    # At most once per interval.
    again = evaluate_circulation(
        state,
        cfg,
        T0 + timedelta(minutes=2),
        [_flow(BATH), _flow(STUDY, sp=30.0)],
        [],
        deficits={BATH: 2.0, STUDY: -2.0},
    )
    assert again.reason == "holding_open"


# --- room quorum -----------------------------------------------------------------------------------


def _rooms() -> dict:
    return {
        "bedroom": {"devices": [{"entity_id": ROOM, "type": "trv"}]},
        "study": {"devices": [{"entity_id": STUDY, "type": "trv"}]},
    }


def _rs(power: int, target: float = 20.0) -> dict:
    return {"commanded_mode": "heating", "heating_power": power, "heat_target": target}


def test_rooms_ask_together_by_count_or_by_total_power():
    states = {"bedroom": _rs(40, 20.5)}
    two = RoomDemandConfig(min_rooms=2)
    alone = evaluate_room_demand(_rooms(), states, two, climate_control_active=True)
    assert not alone.any_demand and alone.below_quorum and alone.highest_target is None
    assert alone.demanding_rooms == ["bedroom"]  # still shown

    both = evaluate_room_demand(_rooms(), {**states, "study": _rs(30, 21.0)}, two, climate_control_active=True)
    assert both.any_demand and both.total_power == 70 and both.highest_target == 21.0

    by_power = RoomDemandConfig(min_rooms=3, min_total_power=40)
    strong = evaluate_room_demand(_rooms(), states, by_power, climate_control_active=True)
    assert strong.any_demand and not strong.below_quorum


# --- Carnot --------------------------------------------------------------------------------------------


def test_carnot_percentage_and_its_health_note():
    # Supply 35 °C, outdoor 5 °C: COP_carnot = 310.15 / 38 = 8.16; COP 4.0 is 49 %.
    assert carnot_percent(4.0, 35.0, 5.0) == 49
    assert carnot_percent(None, 35.0, 5.0) is None
    assert carnot_percent(4.0, 20.0, 25.0) is None  # no lift to compare
    assert "low_carnot" in health_notes({"carnot_pct": 30})
    assert "low_carnot" not in health_notes({"carnot_pct": 50})
    running = HeatSourceReading(mode=2, cop=4.0, supply_temp=35.0, outdoor_temp=5.0)
    assert running.as_dict()["carnot_pct"] == 49
    assert HeatSourceReading(mode=0, cop=4.0, supply_temp=35.0, outdoor_temp=5.0).carnot_pct is None
