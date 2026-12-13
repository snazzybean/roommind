"""Escalation of the master thermostat (hybrid_master/escalation.py) and the manager around it."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock

import pytest

from custom_components.roommind.hybrid_master import HybridMasterConfig, HybridMasterManager
from custom_components.roommind.hybrid_master.demand import evaluate_trv_demand_groups
from custom_components.roommind.hybrid_master.escalation import (
    EscalationContext,
    EscalationState,
    evaluate_escalation,
    remember_written_target,
)
from custom_components.roommind.hybrid_master.models import (
    DemandGroupConfig,
    EconomicBoostConfig,
    EscalationConfig,
)

T0 = datetime(2026, 12, 2, 8, 0)
# Placeholder entity ids only.
MASTER = "climate.master_thermostat"
ZONE_TRV = "climate.living_trv"
ROOM_TRV = "climate.bedroom_trv"


def _ctx(minute: float, **kw) -> EscalationContext:
    base = {
        "now": T0 + timedelta(minutes=minute),
        "system_mode": "hybrid_heat_pump",
        "has_demand": True,
        "highest_secondary_target": 20.0,
        "current_master_setpoint": 19.0,
        "outdoor_temp": 5.0,
        "season": "autumn",
        "is_home": True,
        "escalation_cfg": EscalationConfig(
            debounce_start_minutes=0, presence_home_delay_minutes=0, min_change_minutes=0
        ),
        "economic_cfg": EconomicBoostConfig(),
    }
    base.update(kw)
    return EscalationContext(**base)


def _run(state: EscalationState, minute: float, **kw):
    return evaluate_escalation(state, _ctx(minute, **kw))


# --- basis tracking -------------------------------------------------------------------------


def test_own_late_echo_does_not_become_the_basis():
    """Regression: the raised setpoint read back after 30 s used to become the new basis."""
    state = EscalationState()
    first = _run(state, 0)
    assert first.master_target == 19.5 and first.tado_basis == 19.0
    remember_written_target(state, 19.5)

    # Thermostat still reports the old value (cloud lag), then our own value minutes later.
    assert _run(state, 1, current_master_setpoint=19.0).tado_basis == 19.0
    later = _run(state, 10, current_master_setpoint=19.5)
    assert later.tado_basis == 19.0
    assert later.master_target == 19.5  # no ratchet to 20.0, 20.5, ...


def test_schedule_change_becomes_the_new_basis():
    state = EscalationState()
    _run(state, 0)
    remember_written_target(state, 19.5)
    result = _run(state, 5, current_master_setpoint=20.0)  # Tado schedule step, not ours
    assert result.tado_basis == 20.0
    assert result.master_target == 20.5


# --- target modes ---------------------------------------------------------------------------


def _measured_cfg(**kw) -> EscalationConfig:
    cfg = EscalationConfig(
        debounce_start_minutes=0,
        presence_home_delay_minutes=0,
        target_mode="measured_step",
        max_offset_above_basis=5.0,
        max_master_target=24.0,
        min_change_minutes=0,
    )
    return replace(cfg, **kw)


@pytest.mark.parametrize(
    ("measured", "expected"),
    [(19.2, 19.5), (19.8, 20.5), (20.25, 21.0), (23.9, 24.0)],
)
def test_measured_step_rounds_to_half_degrees(measured, expected):
    state = EscalationState()
    result = _run(state, 0, escalation_cfg=_measured_cfg(), measured_temp=measured)
    assert result.reason == "measured_step"
    assert result.master_target == expected


def test_measured_step_ratchets_like_the_template_helper():
    cfg = _measured_cfg()
    state = EscalationState()
    assert _run(state, 0, escalation_cfg=cfg, measured_temp=19.8).master_target == 20.5
    # Room cools a little: new would be 20.0, but 20.5 - 19.6 = 0.9 <= step + 0.5 -> hold.
    assert _run(state, 1, escalation_cfg=cfg, measured_temp=19.6).master_target == 20.5
    # Room cools more: 20.5 - 19.4 = 1.1 > 1.0 -> follow down to 20.0.
    assert _run(state, 2, escalation_cfg=cfg, measured_temp=19.4).master_target == 20.0


def test_measured_step_respects_caps_and_never_goes_below_basis():
    state = EscalationState()
    capped = _run(state, 0, escalation_cfg=_measured_cfg(max_offset_above_basis=2.0), measured_temp=22.0)
    assert capped.master_target == 21.0  # basis 19 + 2
    cold = _run(EscalationState(), 0, escalation_cfg=_measured_cfg(), measured_temp=17.0)
    assert cold.master_target == 19.0  # 17.5 would be below the schedule


def test_measured_step_without_measurement_falls_back_to_basis_step():
    result = _run(EscalationState(), 0, escalation_cfg=_measured_cfg(), measured_temp=None)
    assert result.reason == "step_escalation_no_measurement"
    assert result.master_target == 19.5


# --- stop delay and return to basis ---------------------------------------------------------


def test_stop_delay_then_return_to_basis():
    cfg = EscalationConfig(debounce_start_minutes=0, debounce_stop_minutes=5, presence_home_delay_minutes=0)
    state = EscalationState()
    assert _run(state, 0, escalation_cfg=cfg).master_target == 19.5
    remember_written_target(state, 19.5)

    held = _run(state, 1, escalation_cfg=cfg, has_demand=False, current_master_setpoint=19.5)
    assert held.reason == "stop_delay" and held.master_target == 19.5 and held.hold_master_zone_trvs

    back = _run(state, 7, escalation_cfg=cfg, has_demand=False, current_master_setpoint=19.5)
    assert back.reason == "return_to_basis" and back.master_target == 19.0
    assert not back.hold_master_zone_trvs

    # Thermostat reports the basis again: done, nothing more to write.
    done = _run(state, 8, escalation_cfg=cfg, has_demand=False, current_master_setpoint=19.0)
    assert done.reason == "return_to_basis"
    assert _run(state, 9, escalation_cfg=cfg, has_demand=False).reason == "idle"


def test_return_to_basis_can_be_switched_off():
    cfg = EscalationConfig(
        debounce_start_minutes=0, debounce_stop_minutes=0, presence_home_delay_minutes=0, return_to_basis=False
    )
    state = EscalationState()
    _run(state, 0, escalation_cfg=cfg)
    result = _run(state, 1, escalation_cfg=cfg, has_demand=False)
    assert result.reason == "idle" and result.master_target is None


def test_away_returns_to_basis():
    cfg = EscalationConfig(debounce_start_minutes=0, presence_home_delay_minutes=0, presence_away_delay_minutes=5)
    state = EscalationState()
    _run(state, 0, escalation_cfg=cfg)
    _run(state, 1, escalation_cfg=cfg, is_home=False)
    away = _run(state, 7, escalation_cfg=cfg, is_home=False)
    assert away.reason == "away_reset" and away.master_target == 19.0


def test_frost_switches_to_boost_step():
    cfg = EscalationConfig(debounce_start_minutes=0, presence_home_delay_minutes=0, frost_boost_delay_minutes=30)
    state = EscalationState()
    assert _run(state, 0, escalation_cfg=cfg, outdoor_temp=-2.0).step_size == 0.5
    late = _run(state, 31, escalation_cfg=cfg, outdoor_temp=-2.0)
    assert late.step_size == 1.0 and late.master_target == 20.0


# --- demand ---------------------------------------------------------------------------------


def _hass(states: dict[str, dict]) -> SimpleNamespace:
    objs = {eid: SimpleNamespace(state=attrs.pop("state", "heat"), attributes=attrs) for eid, attrs in states.items()}
    return SimpleNamespace(
        states=SimpleNamespace(get=objs.get),
        services=SimpleNamespace(async_call=AsyncMock()),
    )


def test_boost_setpoint_is_ignored_for_demand():
    hass = _hass(
        {
            ROOM_TRV: {"temperature": 35.0, "current_temperature": 19.0},
            "climate.study_trv": {"temperature": 20.0, "current_temperature": 19.8},
        }
    )
    groups = [DemandGroupConfig(name="rooms", delta=0.5, trvs=[ROOM_TRV, "climate.study_trv"])]
    result = evaluate_trv_demand_groups(hass, groups, max_room_target=25.0)
    assert result.ignored_entities == [ROOM_TRV]
    assert not result.any_demand
    assert result.highest_secondary_target == 20.0


# --- manager --------------------------------------------------------------------------------


def _manager(dry_run: bool) -> tuple[HybridMasterManager, SimpleNamespace]:
    hass = _hass(
        {
            MASTER: {"temperature": 19.0, "current_temperature": 19.2},
            ZONE_TRV: {"temperature": 19.0, "current_temperature": 19.0},
            ROOM_TRV: {"temperature": 20.0, "current_temperature": 18.0},
        }
    )
    cfg = HybridMasterConfig.from_dict(
        {
            "enabled": True,
            "dry_run": dry_run,
            "master_thermostat": MASTER,
            "master_zone_trvs": [ZONE_TRV],
            "demand_groups": [{"name": "rooms", "delta": 0.5, "trvs": [ROOM_TRV]}],
            "escalation": {"debounce_start_minutes": 0, "presence_home_delay_minutes": 0},
            # Escalation only; circulation has its own tests (heat pump modes require it live).
            "system_mode": "boiler_only",
        }
    )
    return HybridMasterManager(hass, cfg), hass


@pytest.mark.asyncio
async def test_dry_run_evaluates_while_climate_control_is_off_and_writes_nothing():
    manager, hass = _manager(dry_run=True)
    decision = await manager.async_evaluate_and_apply(now=T0, climate_control_active=False)
    assert decision.active and decision.master_target == 19.5
    assert decision.metadata["master_updated"] is True  # would be written
    hass.services.async_call.assert_not_called()


@pytest.mark.asyncio
async def test_live_mode_skips_while_climate_control_is_off():
    manager, hass = _manager(dry_run=False)
    decision = await manager.async_evaluate_and_apply(now=T0, climate_control_active=False)
    assert decision.reason == "climate_control_off"
    hass.services.async_call.assert_not_called()


@pytest.mark.asyncio
async def test_live_mode_writes_and_remembers_its_target():
    manager, hass = _manager(dry_run=False)
    decision = await manager.async_evaluate_and_apply(now=T0)
    assert decision.master_target == 19.5
    hass.services.async_call.assert_any_call(
        "climate", "set_temperature", {"entity_id": MASTER, "temperature": 19.5}, blocking=False, context=ANY
    )
    assert manager.state.written_targets == [19.5]


# --- minimum time between changes ------------------------------------------------------------


def test_target_changes_wait_for_the_minimum_interval():
    cfg = _measured_cfg(min_change_minutes=5)
    state = EscalationState()
    assert _run(state, 0, escalation_cfg=cfg, measured_temp=19.2).master_target == 19.5
    held = _run(state, 2, escalation_cfg=cfg, measured_temp=19.8)
    assert held.master_target == 19.5 and held.throttled
    later = _run(state, 6, escalation_cfg=cfg, measured_temp=19.8)
    assert later.master_target == 20.5 and not later.throttled


def test_return_to_basis_is_not_throttled():
    cfg = EscalationConfig(
        debounce_start_minutes=0, debounce_stop_minutes=0, presence_home_delay_minutes=0, min_change_minutes=30
    )
    state = EscalationState()
    _run(state, 0, escalation_cfg=cfg)
    remember_written_target(state, 19.5)
    back = _run(state, 1, escalation_cfg=cfg, has_demand=False, current_master_setpoint=19.5)
    assert back.reason == "return_to_basis" and back.master_target == 19.0


@pytest.mark.asyncio
async def test_heat_pump_mode_without_circulation_trvs_does_not_steer_live():
    manager, hass = _manager(dry_run=False)
    manager.config.system_mode = "hybrid_heat_pump"
    decision = await manager.async_evaluate_and_apply(now=T0)
    assert decision.reason == "circulation_required"
    assert decision.metadata["circulation_missing"] is True
    hass.services.async_call.assert_not_called()
