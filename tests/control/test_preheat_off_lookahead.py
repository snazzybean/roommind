"""Pre-heating off: no heating (cooling) ahead of a stricter block, not even within the lookahead (#565)."""

from __future__ import annotations

import time

from custom_components.roommind.const import TargetTemps
from custom_components.roommind.control import analytics_simulator
from custom_components.roommind.control.mpc_controller import (
    MODE_COOLING,
    MODE_HEATING,
    MODE_IDLE,
    MPCController,
)
from custom_components.roommind.control.mpc_optimizer import MPCOptimizer, visible_targets
from custom_components.roommind.control.thermal_model import RCModel, RoomModelManager

from .conftest import build_hass, make_room

# Radiator with reserve: the greedy lookahead alone starts it ahead of a block 20 min away
FAST = RCModel(C=1.0, U=0.05, Q_heat=3.0, Q_cool=3.0)
N = 36


def _heat_plan(leads, *, T_room=17.6, rise_at=4, min_run=2, heat_now=17.5, heat_then=20.0):
    opt = MPCOptimizer(FAST, can_heat=True, can_cool=False, min_run_blocks=min_run, preheat_lead_blocks=leads)
    return opt.optimize(
        T_room=T_room,
        T_outdoor_series=[15.0] * N,
        heat_target_series=[heat_now] * rise_at + [heat_then] * (N - rise_at),
        cool_target_series=[30.0] * N,
        dt_minutes=5,
    )


def _cool_plan(leads, *, fall_at=4):
    opt = MPCOptimizer(FAST, can_heat=False, can_cool=True, cool_min_run_blocks=2, preheat_lead_blocks=leads)
    cool = [27.0] * fall_at + [24.0] * (N - fall_at)
    return opt.optimize(
        T_room=26.8,
        T_outdoor_series=[28.0] * N,
        heat_target_series=[20.0] * N,
        cool_target_series=cool,
        dt_minutes=5,
    )


def test_visible_targets_hide_only_a_stricter_target_out_of_lead():
    assert visible_targets([17.0, 17.0, 21.0], None, heating=True) == [17.0, 17.0, 21.0]
    assert visible_targets([17.0, 17.0, 21.0], [0, 0, 0], heating=True) == [17.0, 17.0, 17.0]
    assert visible_targets([21.0, 17.0, 17.0], [0, 0, 0], heating=True) == [21.0, 17.0, 17.0]
    assert visible_targets([17.0, 21.0, 21.0], [None, 1, 1], heating=True) == [17.0, 21.0, 17.0]
    assert visible_targets([27.0, 24.0], [0, 0], heating=False) == [27.0, 27.0]
    assert visible_targets([24.0, 27.0], [0, 0], heating=False) == [24.0, 27.0]
    # Leads index the whole plan: a slice starting at block 2 reads leads[2:]
    assert visible_targets([17.0, 21.0], [5, 5, 0, 0], start=2, heating=True) == [17.0, 17.0]
    assert visible_targets([None, 21.0, 21.0], [0, 0, 0], heating=True) == [None, None, None]
    assert visible_targets([17.0, None], [0, 0], heating=True) == [17.0, None]


def test_greedy_lookahead_preheats_with_the_switch_on():
    assert _heat_plan(None).actions[0] == MODE_HEATING


def test_switch_off_waits_for_the_block_and_heats_then():
    plan = _heat_plan([0] * N)
    assert plan.actions[:4] == [MODE_IDLE] * 4
    assert plan.actions[4] == MODE_HEATING


def test_switch_off_still_holds_the_target_in_force():
    plan = _heat_plan([0] * N, T_room=17.0)
    assert plan.actions[0] == MODE_HEATING


def test_block_lead_shorter_than_the_lookahead_limits_it():
    leads = [None] * 4 + [2] * (N - 4)  # the block allows 10 min ahead
    plan = _heat_plan(leads)
    assert plan.actions[:2] == [MODE_IDLE] * 2
    assert MODE_HEATING in plan.actions[2:5]


def test_a_coming_setback_stays_visible():
    kw = {"T_room": 20.0, "heat_now": 20.0, "heat_then": 17.5, "rise_at": 3}
    assert _heat_plan([0] * N, **kw).actions == _heat_plan(None, **kw).actions


def test_underfloor_keeps_its_own_preheat():
    """The switch is not offered for underfloor heating; its screed pre-heat stays."""
    kw = {"min_run": 6, "rise_at": 12}
    assert _heat_plan([0] * N, **kw).actions == _heat_plan(None, **kw).actions


def test_precool_mirror():
    assert _cool_plan(None).actions[0] == MODE_COOLING
    plan = _cool_plan([0] * N)
    assert plan.actions[:4] == [MODE_IDLE] * 4
    assert plan.actions[4] == MODE_COOLING


def _controller(room, resolver, **kwargs):
    model_manager = RoomModelManager()
    ctrl = MPCController(
        build_hass(),
        room,
        model_manager=model_manager,
        outdoor_temp=15.0,
        settings={"comfort_weight": 70},
        has_external_sensor=True,
        target_resolver=resolver,
        **kwargs,
    )
    model_manager.get_model = lambda _area: FAST
    return ctrl


def test_controller_with_the_switch_off_neither_heats_nor_aims_ahead(monkeypatch):
    t0 = time.time()

    def resolver(ts):
        return TargetTemps(heat=17.5 if ts < t0 + 1150 else 20.0, cool=None)

    seen = {}
    real = MPCOptimizer.optimize

    def spy(self, **kwargs):
        seen["leads"] = self.preheat_lead_blocks
        return real(self, **kwargs)

    monkeypatch.setattr("custom_components.roommind.control.mpc_controller.MPCOptimizer.optimize", spy)
    room = make_room(preheat_enabled=False, climate_mode="heat_only")
    off = _controller(room, resolver)
    mode, _pf = off._evaluate_mpc(17.3, TargetTemps(heat=17.5, cool=None))
    assert set(seen["leads"]) == {0}
    assert mode == MODE_HEATING  # below the target in force: holds it
    assert off._lead_heat == 17.5  # but sends no comfort setpoint ahead of the block
    assert off.preheat is None

    on = _controller(make_room(climate_mode="heat_only"), resolver)
    on._evaluate_mpc(17.3, TargetTemps(heat=17.5, cool=None))
    assert on._lead_heat == 20.0
    assert seen["leads"] is None


def test_controller_switch_off_at_the_target_idles():
    t0 = time.time()
    room = make_room(preheat_enabled=False, climate_mode="heat_only")
    ctrl = _controller(room, lambda ts: TargetTemps(heat=17.5 if ts < t0 + 1150 else 20.0, cool=None))
    mode, _pf = ctrl._evaluate_mpc(17.5, TargetTemps(heat=17.5, cool=None))
    assert mode == MODE_IDLE


def test_analytics_applies_the_switch_to_the_lookahead():
    seen = []
    real = analytics_simulator.MPCOptimizer

    def spy(*args, **kwargs):
        seen.append(kwargs.get("preheat_lead_blocks"))
        return real(*args, **kwargs)

    eco = {"target_temp": 17.5, "heat_target": 17.5, "cool_target": 30.0}
    comfort = {"target_temp": 20.0, "heat_target": 20.0, "cool_target": 30.0}
    forecast = [eco] * 4 + [comfort] * 8
    from unittest.mock import patch

    def first_actions(room):
        with patch.object(analytics_simulator, "MPCOptimizer", side_effect=spy):
            temps = analytics_simulator._simulate_mpc(
                FAST, forecast, [15.0] * 12, current_temp=17.5, room_config=room, settings={}
            )
        return temps

    on = first_actions(make_room(climate_mode="heat_only"))
    seen.clear()
    off = first_actions(make_room(preheat_enabled=False, climate_mode="heat_only"))
    assert seen[0] == [0] * 12
    # Off: the room stays at eco until the block, on: it rises before it
    assert off[3] <= 17.5 + 0.05 < on[3]


def _radiator_run_plan(leads, rise_at):
    opt = MPCOptimizer(
        FAST,
        can_heat=True,
        can_cool=False,
        min_run_blocks=2,
        heating_system_type="radiator",
        residual_scale=3.0,
        residual_tau=15.0,
        preheat_lead_blocks=leads,
    )
    return opt.optimize(
        T_room=17.45,
        T_outdoor_series=[15.0] * N,
        heat_target_series=[17.5] * rise_at + [20.0] * (N - rise_at),
        cool_target_series=[30.0] * N,
        dt_minutes=5,
        initial_mode=MODE_HEATING,
        heat_run=(20.0, 1.0),
    )


def test_a_radiator_run_is_not_carried_into_the_block():
    """The rule that keeps a radiator run through a short pause must not bridge to the block."""
    assert _radiator_run_plan(None, rise_at=2).actions[0] == MODE_HEATING
    for rise_at in (1, 2):
        assert _radiator_run_plan([0] * N, rise_at=rise_at).actions[0] == MODE_IDLE
