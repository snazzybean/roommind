"""Faults found in the review of 2026-12-16, each replayed as it happened.

Placeholder entity ids only.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from custom_components.roommind.hybrid_master import HybridMasterConfig, HybridMasterManager
from custom_components.roommind.hybrid_master.circulation import HeldTrv
from custom_components.roommind.hybrid_master.escalation import (
    EscalationContext,
    EscalationState,
    evaluate_escalation,
)
from custom_components.roommind.hybrid_master.heat_source import HeatSourceReading, read_heat_source
from custom_components.roommind.hybrid_master.master_sync import async_sync_master_and_trvs
from custom_components.roommind.hybrid_master.models import EconomicBoostConfig, EscalationConfig
from custom_components.roommind.hybrid_master.write_guard import GIVE_UP_FOR, MAX_ATTEMPTS, WriteGuard

T0 = datetime(2026, 12, 17, 8, 0)
MASTER = "climate.master_thermostat"
ZONE = "climate.living_trv"
ROOM = "climate.bedroom_trv"
HALL = "climate.hall_trv"


def _state(attrs: dict, state: str = "heat") -> SimpleNamespace:
    return SimpleNamespace(state=state, attributes=attrs, context=None)


def _hass(states: dict) -> SimpleNamespace:
    return SimpleNamespace(states=SimpleNamespace(get=states.get), services=SimpleNamespace(async_call=AsyncMock()))


def _calls(hass: SimpleNamespace, entity: str) -> list:
    return [c for c in hass.services.async_call.call_args_list if c.args[2].get("entity_id") == entity]


# --- write guard: no overflow, gives up on a value the device does not take ------------------------


def test_a_value_the_device_never_shows_is_given_up_instead_of_crashing_after_a_day():
    guard = WriteGuard()
    now = T0
    sends = 0
    for _ in range(24 * 60):  # one day of one-minute cycles
        if guard.should_send(ZONE, 20.3, 20.5, now):
            guard.record_sent(ZONE, 20.3, now)
            sends += 1
        now += timedelta(minutes=1)
    # Before: the backoff overflowed timedelta after ~40 resends (about 18 h) and crashed RoomMind.
    # A round of attempts, then a pause of GIVE_UP_FOR: at most 4 rounds a day (was ~48 sends).
    assert sends <= 4 * MAX_ATTEMPTS
    assert guard.not_accepting() == [ZONE]
    assert guard.pending[ZONE].wait() == GIVE_UP_FOR
    # A new decision is sent at once again.
    assert guard.should_send(ZONE, 21.0, 20.5, now)


@pytest.mark.asyncio
async def test_a_setpoint_is_sent_as_the_trv_can_show_it():
    hass = _hass(
        {
            MASTER: _state({"temperature": 20.3}),
            ZONE: _state({"temperature": 19.0, "target_temp_step": 0.5, "min_temp": 5, "max_temp": 30}),
        }
    )
    guard = WriteGuard()
    result = await async_sync_master_and_trvs(
        hass,
        master_thermostat=MASTER,
        master_zone_trvs=[ZONE],
        desired_master_target=None,
        hold_master_zone_trvs=False,
        tado_basis=20.3,
        guard=guard,
        now=T0,
    )
    assert result.trv_expected == {ZONE: 20.5}
    assert _calls(hass, ZONE)[0].args[2]["temperature"] == 20.5
    hass.states.get(ZONE).attributes["temperature"] = 20.5
    again = await async_sync_master_and_trvs(
        hass,
        master_thermostat=MASTER,
        master_zone_trvs=[ZONE],
        desired_master_target=None,
        hold_master_zone_trvs=False,
        tado_basis=20.3,
        guard=guard,
        now=T0 + timedelta(minutes=5),
    )
    assert again.trvs_updated == [] and len(_calls(hass, ZONE)) == 1


# --- a bad Quatt value -------------------------------------------------------------------------------


@pytest.mark.parametrize("raw", ["nan", "inf", "-inf", "1e999", "2.5"])
def test_a_quatt_mode_that_is_no_whole_number_is_ignored(raw):
    states = {"sensor.mode": SimpleNamespace(state=raw), "sensor.power": SimpleNamespace(state="nan")}
    reading = read_heat_source(states.get, {"mode": "sensor.mode", "heat_power": "sensor.power"})
    assert reading.mode is None and reading.heat_power is None


@pytest.mark.asyncio
async def test_a_fault_in_the_layer_never_reaches_roommind():
    manager = HybridMasterManager(_hass({}))
    manager.async_evaluate_and_apply = AsyncMock(side_effect=OverflowError("boom"))
    decision = await manager.async_run_cycle({"enabled": True, "master_thermostat": MASTER}, now=T0)
    assert decision.reason == "error" and decision.metadata["errors"] == ["boom"]
    await manager.async_prepare({"enabled": True, "dry_run": "not a bool", "master_thermostat": 12})
    broken = HybridMasterManager(_hass({}))
    broken._async_restore_state = AsyncMock(side_effect=RuntimeError("corrupt"))
    await broken.async_shutdown()  # logged, not raised


# --- back on basis --------------------------------------------------------------------------------------


def _ctx(current: float | None, *, demand: bool) -> EscalationContext:
    return EscalationContext(
        now=T0,
        system_mode="boiler_only",
        has_demand=demand,
        highest_secondary_target=21.0 if demand else None,
        current_master_setpoint=current,
        outdoor_temp=5.0,
        season=None,
        is_home=None,
        escalation_cfg=EscalationConfig(debounce_start_minutes=0, debounce_stop_minutes=0, min_change_minutes=0),
        economic_cfg=EconomicBoostConfig(),
    )


def test_a_master_that_is_unavailable_on_the_way_back_does_not_get_a_new_basis():
    state = EscalationState(tado_basis=20.0, escalated=True, written_targets=[20.5], last_target=20.5)
    evaluate_escalation(state, _ctx(None, demand=False))  # cloud outage: the return is lost
    assert state.escalated is True
    evaluate_escalation(state, _ctx(20.5, demand=False))  # back, still showing our raise
    assert state.tado_basis == 20.0 and state.escalated is True
    evaluate_escalation(state, _ctx(20.0, demand=False))
    assert state.escalated is False


def _raised_manager(**master_attrs) -> tuple[HybridMasterManager, SimpleNamespace, dict]:
    states = {MASTER: _state({"temperature": 20.5, **master_attrs})}
    hass = _hass(states)
    cfg = HybridMasterConfig.from_dict({"enabled": False, "master_thermostat": MASTER, "system_mode": "boiler_only"})
    manager = HybridMasterManager(hass, cfg)
    manager.state = EscalationState(tado_basis=20.0, escalated=True, written_targets=[20.5])
    return manager, hass, states


@pytest.mark.asyncio
async def test_the_return_to_basis_leaves_a_master_that_is_off_or_set_by_a_person_alone():
    manager, hass, states = _raised_manager()
    states[MASTER] = _state({"temperature": None}, state="off")
    decision = await manager.async_evaluate_and_apply(now=T0)
    assert decision.metadata["restoring_basis"] is False and manager.state.escalated is False
    hass.services.async_call.assert_not_called()

    manager, hass, _ = _raised_manager()
    manager._on_service_call(
        SimpleNamespace(
            data={"domain": "climate", "service": "set_temperature", "service_data": {"entity_id": MASTER}},
            context=SimpleNamespace(user_id="person", parent_id=None),
        )
    )
    await manager.async_evaluate_and_apply(now=T0)
    assert manager.state.escalated is False
    hass.services.async_call.assert_not_called()


@pytest.mark.asyncio
async def test_the_return_to_basis_stops_when_the_master_does_not_take_it():
    manager, hass, _ = _raised_manager()
    now = T0
    for _ in range(12 * 60):
        await manager.async_evaluate_and_apply(now=now)
        now += timedelta(minutes=1)
    assert manager.state.escalated is False
    assert len(_calls(hass, MASTER)) == MAX_ATTEMPTS


# --- dry-run and live ---------------------------------------------------------------------------------


def _flow_hass() -> SimpleNamespace:
    return _hass(
        {
            MASTER: _state({"temperature": 20.0, "current_temperature": 20.0}),
            HALL: _state({"temperature": 17.0, "current_temperature": 18.0, "max_temp": 30, "hvac_action": "idle"}),
        }
    )


def _circ_settings(dry_run: bool) -> dict:
    return {
        "enabled": True,
        "dry_run": dry_run,
        "master_thermostat": MASTER,
        "circulation": {"trvs": [HALL], "open_delay_minutes": 0, "close_delay_minutes": 0, "min_open": 1},
    }


@pytest.mark.asyncio
async def test_dry_run_holds_are_never_saved_and_dropped_when_going_live():
    hass = _flow_hass()
    manager = HybridMasterManager(hass)
    dry = await manager.async_run_cycle(_circ_settings(True), now=T0)
    assert dry.metadata["circulation_entities"] == [HALL]
    assert manager.circulation.held == {}  # the saved, live state is untouched
    hass.services.async_call.assert_not_called()

    live = await manager.async_run_cycle(_circ_settings(False), now=T0 + timedelta(minutes=1))
    # Before: the dry-run hold counted as open, so the TRV was never actually opened.
    assert live.metadata["circulation_entities"] == [HALL]
    assert _calls(hass, HALL)[0].args[2] == {"entity_id": HALL, "temperature": 30.0}


@pytest.mark.asyncio
async def test_going_from_live_to_dry_run_hands_the_held_trvs_back():
    hass = _flow_hass()
    manager = HybridMasterManager(hass)
    manager.circulation.held[HALL] = HeldTrv(
        restore_setpoint=17.0, restore_hvac_mode="heat", forced_setpoint=30.0, opened_at=T0
    )
    manager.config = HybridMasterConfig.from_dict(_circ_settings(False))
    await manager.async_run_cycle(_circ_settings(True), now=T0)
    assert manager.circulation.held == {}
    assert _calls(hass, HALL)[0].args[2] == {"entity_id": HALL, "temperature": 17.0}


# --- pump protection ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("flow", "min_flow", "heating"),
    [(362.0, 0, False), (362.0, 400, True), (None, 0, True)],
)
def test_pump_protection_needs_the_circulation_only_without_enough_flow(flow, min_flow, heating):
    manager = HybridMasterManager(
        _hass({}),
        HybridMasterConfig.from_dict(
            {"enabled": True, "master_thermostat": MASTER, "circulation": {"trvs": [HALL], "min_flow_lph": min_flow}}
        ),
    )
    assert manager._heating_expected(HeatSourceReading(mode=98, flow_rate=flow)) is heating


# --- security ----------------------------------------------------------------------------------------


def test_live_readings_stay_out_of_the_recorder():
    from custom_components.roommind.hybrid_master.sensor import HybridMasterSensor

    assert {"heat_source", "heat_day_yesterday", "measured_temp"} <= HybridMasterSensor._unrecorded_attributes


def test_settings_refuse_long_lists_and_renamed_roommind_entities():
    from custom_components.roommind.hybrid_master.schema import (
        MAX_TRVS_PER_LIST,
        HybridMasterSettingsError,
        normalize_hybrid_master_settings,
    )

    too_many = [f"climate.trv_{i}" for i in range(MAX_TRVS_PER_LIST + 1)]
    with pytest.raises(HybridMasterSettingsError):
        normalize_hybrid_master_settings({"master_zone_trvs": too_many})
    with pytest.raises(HybridMasterSettingsError):
        normalize_hybrid_master_settings({"master_thermostat": "climate." + "x" * 300})
    with pytest.raises(HybridMasterSettingsError) as err:
        normalize_hybrid_master_settings(
            {"master_thermostat": "climate.living_room"}, is_own=lambda eid: eid == "climate.living_room"
        )
    assert err.value.code == "own_entity"
    assert normalize_hybrid_master_settings({"master_thermostat": MASTER}, is_own=lambda eid: False)


def test_heat_loss_uses_the_heated_rooms_not_the_garden():
    manager = HybridMasterManager(_hass({}))
    rooms = {
        "living": {"devices": [{"entity_id": ZONE, "type": "trv"}]},
        "bedroom": {"devices": [{"entity_id": ROOM, "type": "trv"}]},
        "garden": {"devices": []},
    }
    states = {
        "living": {"current_temp": 21.0, "heat_target": 21.0},
        "bedroom": {"current_temp": 17.0, "heat_target": 18.0},
        "garden": {"current_temp": 4.0},
    }
    manager._update_deficits(rooms, states)
    assert manager._house_temp == 19.0
