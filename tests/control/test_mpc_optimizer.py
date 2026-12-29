"""Tests for the MPC optimizer: MPCOptimizer, MPCPlan."""

from __future__ import annotations

import math
import random

import pytest

from custom_components.roommind.const import MIN_POWER_FRACTION, MODE_COOLING, MODE_HEATING
from custom_components.roommind.control.mpc_optimizer import (
    MPCOptimizer,
    MPCPlan,
    _Forecast,
    _Rollout,
    _strictest_after,
)
from custom_components.roommind.control.residual_heat import mean_rebound
from custom_components.roommind.control.thermal_model import RCModel


def test_optimizer_idle_at_target():
    """When at target with no heat loss, plan should be all idle."""
    model = RCModel(C=2.0, U=50.0, Q_heat=1000.0, Q_cool=1500.0)
    opt = MPCOptimizer(model)
    # Outdoor == room temp → no heat loss → idle is cheapest
    plan = opt.optimize(
        T_room=21.0,
        T_outdoor_series=[21.0] * 12,
        heat_target_series=[21.0] * 12,
        dt_minutes=5,
    )
    assert plan.actions[0] == "idle"


def test_optimizer_heats_when_cold():
    """When below target, plan should start heating."""
    model = RCModel(C=2.0, U=50.0, Q_heat=1000.0, Q_cool=1500.0)
    opt = MPCOptimizer(model)
    plan = opt.optimize(
        T_room=17.0,
        T_outdoor_series=[5.0] * 24,
        heat_target_series=[21.0] * 24,
        dt_minutes=5,
    )
    assert plan.actions[0] == "heating"


def test_optimizer_cools_when_hot():
    """When above target, plan should start cooling."""
    # Use moderate Q_cool so one block doesn't overshoot wildly
    model = RCModel(C=2.0, U=50.0, Q_heat=1000.0, Q_cool=200.0)
    opt = MPCOptimizer(model, can_heat=False, can_cool=True)
    plan = opt.optimize(
        T_room=27.0,
        T_outdoor_series=[30.0] * 24,
        heat_target_series=[23.0] * 24,
        dt_minutes=5,
    )
    assert plan.actions[0] == "cooling"


def test_optimizer_preheats():
    """Should start heating BEFORE target time to reach temp on time."""
    # Large thermal mass so pre-heating actually raises temperature that persists
    model = RCModel(C=200.0, U=50.0, Q_heat=1000.0, Q_cool=1500.0)
    opt = MPCOptimizer(model)
    # Target is eco (17°C) for first 6 blocks, then comfort (21°C)
    targets = [17.0] * 6 + [21.0] * 18
    plan = opt.optimize(
        T_room=17.0,
        T_outdoor_series=[17.0] * 24,
        heat_target_series=targets,
        dt_minutes=5,
    )
    # Should start heating before block 6 (pre-heating)
    first_heat = next(i for i, a in enumerate(plan.actions) if a == "heating")
    assert first_heat < 6  # starts before target changes


def test_optimizer_stops_near_target():
    """Should not overshoot far past target; proportional power keeps temp controlled."""
    # Realistic thermal mass: time constant = C/U = 200/50 = 4 hours
    model = RCModel(C=200.0, U=50.0, Q_heat=1000.0, Q_cool=1500.0)
    opt = MPCOptimizer(model)
    plan = opt.optimize(
        T_room=18.0,
        T_outdoor_series=[5.0] * 72,
        heat_target_series=[21.0] * 72,
        dt_minutes=5,
    )
    assert plan.actions[0] == "heating", "Should heat when below target"
    # With proportional control, power fraction decreases as temp approaches target
    # Final temperature should be near target, not wildly overshooting
    assert plan.temperatures[-1] < 22.0
    # Power fractions should decrease over time as room warms up
    assert plan.power_fractions[0] > plan.power_fractions[-1] or plan.actions[-1] == "idle"


def test_optimizer_min_run_time():
    """Should not create runs shorter than min_run_blocks."""
    model = RCModel(C=2.0, U=50.0, Q_heat=1000.0, Q_cool=1500.0)
    opt = MPCOptimizer(model, min_run_blocks=2)
    plan = opt.optimize(
        T_room=20.5,
        T_outdoor_series=[5.0] * 12,
        heat_target_series=[21.0] * 12,
        dt_minutes=5,
    )
    # Any heating run should be at least 2 blocks
    in_run = False
    run_length = 0
    for a in plan.actions:
        if a == "heating":
            run_length += 1
            in_run = True
        elif in_run:
            assert run_length >= 2
            run_length = 0
            in_run = False


def test_optimizer_outdoor_gating():
    """Cooling blocked when outdoor below threshold."""
    model = RCModel(C=2.0, U=50.0, Q_heat=1000.0, Q_cool=1500.0)
    opt = MPCOptimizer(model, can_heat=False, can_cool=True, outdoor_cooling_min=16.0)
    plan = opt.optimize(
        T_room=25.0,
        T_outdoor_series=[10.0] * 12,  # below 16°C
        heat_target_series=[22.0] * 12,
        dt_minutes=5,
    )
    assert all(a == "idle" for a in plan.actions)


def test_optimizer_outdoor_gating_bypassed_by_override():
    """Cooling allowed when outdoor below threshold but override active."""
    model = RCModel(C=1.0, U=0.1, Q_heat=5.0, Q_cool=5.0)
    opt = MPCOptimizer(model, can_heat=False, can_cool=True, outdoor_cooling_min=16.0, override_active=True)
    plan = opt.optimize(
        T_room=25.0,
        T_outdoor_series=[10.0] * 12,
        heat_target_series=[22.0] * 12,
        dt_minutes=5,
    )
    assert any(a == "cooling" for a in plan.actions)


def test_plan_get_current_action():
    """MPCPlan returns correct action for current time."""
    plan = MPCPlan(
        actions=["heating", "heating", "idle", "idle"],
        temperatures=[18.0, 19.0, 20.5, 21.0, 21.0],
        dt_minutes=5,
    )
    assert plan.get_current_action() == "heating"


def test_plan_empty():
    """Empty plan returns idle."""
    plan = MPCPlan(actions=[], temperatures=[20.0], dt_minutes=5)
    assert plan.get_current_action() == "idle"


# ---------------------------------------------------------------------------
# Proportional control tests
# ---------------------------------------------------------------------------


def test_compute_optimal_power_cold_room():
    """Cold room needs high power fraction."""
    model = RCModel(C=2.0, U=50.0, Q_heat=1000.0, Q_cool=1500.0)
    opt = MPCOptimizer(model)
    pf, mode = opt.compute_optimal_power(
        T_room=15.0,
        T_outdoor=5.0,
        target=21.0,
        dt_minutes=5.0,
    )
    assert mode == "heating"
    assert pf >= 0.5  # large error → high power


def test_compute_optimal_power_at_target():
    """At target with matching outdoor → near-zero or idle."""
    model = RCModel(C=2.0, U=50.0, Q_heat=1000.0, Q_cool=1500.0)
    opt = MPCOptimizer(model)
    pf, mode = opt.compute_optimal_power(
        T_room=21.0,
        T_outdoor=21.0,
        target=21.0,
        dt_minutes=5.0,
    )
    assert mode == "idle"
    assert pf == 0.0


def test_power_fractions_in_plan():
    """Optimize returns power_fractions list matching actions length."""
    model = RCModel(C=2.0, U=50.0, Q_heat=1000.0, Q_cool=1500.0)
    opt = MPCOptimizer(model)
    plan = opt.optimize(
        T_room=17.0,
        T_outdoor_series=[5.0] * 12,
        heat_target_series=[21.0] * 12,
        dt_minutes=5,
    )
    assert len(plan.power_fractions) == len(plan.actions)
    # Heating blocks should have positive power fractions
    for i, a in enumerate(plan.actions):
        if a == "heating":
            assert plan.power_fractions[i] > 0.0
        elif a == "idle":
            assert plan.power_fractions[i] == 0.0


def test_get_current_power_fraction_fallback():
    """Empty power_fractions → backward-compatible defaults."""
    plan_heat = MPCPlan(actions=["heating", "idle"], temperatures=[18.0, 19.0, 19.5], dt_minutes=5)
    assert plan_heat.get_current_power_fraction() == 1.0  # active → 1.0

    plan_idle = MPCPlan(actions=["idle"], temperatures=[21.0, 21.0], dt_minutes=5)
    assert plan_idle.get_current_power_fraction() == 0.0  # idle → 0.0

    plan_empty = MPCPlan(actions=[], temperatures=[21.0], dt_minutes=5)
    assert plan_empty.get_current_power_fraction() == 0.0  # no actions → 0.0


def test_power_fraction_clamped():
    """Power fraction should always be in [MIN_POWER_FRACTION, 1.0] when active."""
    from custom_components.roommind.const import MIN_POWER_FRACTION

    model = RCModel(C=2.0, U=50.0, Q_heat=1000.0, Q_cool=1500.0)
    opt = MPCOptimizer(model)
    plan = opt.optimize(
        T_room=17.0,
        T_outdoor_series=[5.0] * 12,
        heat_target_series=[21.0] * 12,
        dt_minutes=5,
    )
    for i, a in enumerate(plan.actions):
        pf = plan.power_fractions[i]
        if a != "idle":
            assert pf >= MIN_POWER_FRACTION
            assert pf <= 1.0


# ---------------------------------------------------------------------------
# Residual heat tests
# ---------------------------------------------------------------------------


def test_optimizer_residual_reduces_heating():
    """With residual heat, optimizer should heat less or stop sooner."""
    model = RCModel(C=2.0, U=50.0, Q_heat=1000.0, Q_cool=1500.0)
    opt = MPCOptimizer(model)
    n = 12
    # Without residual
    plan_no_res = opt.optimize(
        T_room=19.5,
        T_outdoor_series=[10.0] * n,
        heat_target_series=[21.0] * n,
        dt_minutes=5,
    )
    # With significant residual heat
    plan_res = opt.optimize(
        T_room=19.5,
        T_outdoor_series=[10.0] * n,
        heat_target_series=[21.0] * n,
        dt_minutes=5,
        residual_series=[0.5, 0.4, 0.3, 0.2, 0.15, 0.1, 0.05, 0.0, 0.0, 0.0, 0.0, 0.0],
    )
    # With residual, temperatures during idle blocks should be higher
    heating_blocks_no = sum(1 for a in plan_no_res.actions if a == "heating")
    heating_blocks_res = sum(1 for a in plan_res.actions if a == "heating")
    # Residual heat should reduce need for active heating
    assert heating_blocks_res <= heating_blocks_no


def test_compute_optimal_power_with_residual():
    """Residual heat in drift should reduce required heating power."""
    model = RCModel(C=2.0, U=50.0, Q_heat=1000.0, Q_cool=1500.0)
    opt = MPCOptimizer(model)
    pf_no_res, mode_no_res = opt.compute_optimal_power(
        19.5,
        10.0,
        21.0,
        5.0,
        q_residual=0.0,
    )
    pf_res, mode_res = opt.compute_optimal_power(
        19.5,
        10.0,
        21.0,
        5.0,
        q_residual=0.5,
    )
    # With residual, either lower power or idle
    if mode_res == "heating":
        assert pf_res <= pf_no_res
    else:
        assert mode_res == "idle"  # residual is enough


def test_optimizer_min_run_blocks_from_profile():
    """min_run_blocks is respected in the plan."""
    model = RCModel(C=2.0, U=50.0, Q_heat=1000.0, Q_cool=1500.0)
    opt = MPCOptimizer(model, min_run_blocks=6)  # underfloor-like
    plan = opt.optimize(
        T_room=17.0,
        T_outdoor_series=[5.0] * 12,
        heat_target_series=[21.0] * 12,
        dt_minutes=5,
    )
    # If heating starts, it should run for at least 6 blocks
    if plan.actions[0] == "heating":
        heating_count = 0
        for a in plan.actions:
            if a == "heating":
                heating_count += 1
            else:
                break
        assert heating_count >= 6


# ---------------------------------------------------------------------------
# Dead-band tests (split heat/cool targets)
# ---------------------------------------------------------------------------


def test_optimizer_deadband_idle():
    """Inside the dead band (between heat and cool targets) should be idle."""
    model = RCModel(C=2.0, U=50.0, Q_heat=1000.0, Q_cool=1500.0)
    opt = MPCOptimizer(model)
    plan = opt.optimize(
        T_room=22.5,
        T_outdoor_series=[22.5] * 12,
        heat_target_series=[21.0] * 12,
        cool_target_series=[24.0] * 12,
        dt_minutes=5,
    )
    assert plan.actions[0] == "idle"


def test_optimizer_heats_below_heat_target():
    """Below heat target with dead band should heat."""
    model = RCModel(C=2.0, U=50.0, Q_heat=1000.0, Q_cool=1500.0)
    opt = MPCOptimizer(model)
    plan = opt.optimize(
        T_room=19.0,
        T_outdoor_series=[5.0] * 12,
        heat_target_series=[21.0] * 12,
        cool_target_series=[24.0] * 12,
        dt_minutes=5,
    )
    assert plan.actions[0] == "heating"


def test_optimizer_cools_above_cool_target():
    """Above cool target with dead band should cool."""
    model = RCModel(C=2.0, U=50.0, Q_heat=1000.0, Q_cool=200.0)
    opt = MPCOptimizer(model, can_heat=False, can_cool=True)
    plan = opt.optimize(
        T_room=25.0,
        T_outdoor_series=[30.0] * 12,
        heat_target_series=[21.0] * 12,
        cool_target_series=[24.0] * 12,
        dt_minutes=5,
    )
    assert plan.actions[0] == "cooling"


def test_optimizer_inverted_targets_clamped():
    """Inverted heat > cool targets should be clamped to equal."""
    model = RCModel(C=2.0, U=50.0, Q_heat=1000.0, Q_cool=1500.0)
    opt = MPCOptimizer(model)
    # heat=25 > cool=21 is inverted; after clamping cool becomes 25
    # Room at 23 < 25 → should heat
    plan = opt.optimize(
        T_room=23.0,
        T_outdoor_series=[20.0] * 12,
        heat_target_series=[25.0] * 12,
        cool_target_series=[21.0] * 12,
        dt_minutes=5,
    )
    assert plan.actions[0] == "heating"


# ---------------------------------------------------------------------------
# Coverage: uncovered lines
# ---------------------------------------------------------------------------


def test_optimize_empty_series_returns_empty_plan():
    model = RCModel(C=2.0, U=50.0, Q_heat=1000.0, Q_cool=1500.0)
    opt = MPCOptimizer(model)
    plan = opt.optimize(
        T_room=21.0,
        T_outdoor_series=[],
        heat_target_series=[],
        dt_minutes=5,
    )
    assert plan.actions == []
    assert plan.temperatures == [21.0]


def test_optimize_nan_t_room_returns_empty_plan():
    model = RCModel(C=2.0, U=50.0, Q_heat=1000.0, Q_cool=1500.0)
    opt = MPCOptimizer(model)
    plan = opt.optimize(
        T_room=float("nan"),
        T_outdoor_series=[10.0] * 6,
        heat_target_series=[21.0] * 6,
        dt_minutes=5,
    )
    assert plan.actions == []


def test_min_run_forced_idle_when_mode_gated():
    model = RCModel(C=2.0, U=50.0, Q_heat=1000.0, Q_cool=200.0)
    opt = MPCOptimizer(model, can_heat=True, can_cool=True, min_run_blocks=4, outdoor_cooling_min=20.0)
    outdoor = [25.0] * 2 + [10.0] * 10
    targets_heat = [30.0] * 12
    targets_cool = [18.0] * 12
    plan = opt.optimize(
        T_room=27.0,
        T_outdoor_series=outdoor,
        heat_target_series=targets_heat,
        cool_target_series=targets_cool,
        dt_minutes=5,
    )
    cooling_started = False
    for i, a in enumerate(plan.actions):
        if a == "cooling":
            cooling_started = True
        if cooling_started and a == "idle" and i < 4:
            break
    assert len(plan.actions) == 12


def test_compute_optimal_power_nan_inputs():
    model = RCModel(C=2.0, U=50.0, Q_heat=1000.0, Q_cool=1500.0)
    opt = MPCOptimizer(model)
    pf, mode = opt.compute_optimal_power(float("nan"), 10.0, 21.0, 5.0)
    assert pf == 0.0
    assert mode == "idle"
    pf2, mode2 = opt.compute_optimal_power(21.0, 10.0, float("inf"), 5.0)
    assert pf2 == 0.0
    assert mode2 == "idle"


def test_compute_optimal_power_tiny_alpha():
    model = RCModel(C=2.0, U=0.005, Q_heat=1000.0, Q_cool=1500.0)
    opt = MPCOptimizer(model)
    pf, mode = opt.compute_optimal_power(19.0, 10.0, 21.0, 5.0)
    assert mode in ("heating", "idle")


def test_compute_optimal_power_zero_alpha():
    model = RCModel(C=2.0, U=0.0, Q_heat=1000.0, Q_cool=1500.0)
    opt = MPCOptimizer(model)
    pf, mode = opt.compute_optimal_power(19.0, 10.0, 21.0, 5.0)
    assert pf == 0.0
    assert mode == "idle"


def test_compute_optimal_power_solar_with_tiny_alpha():
    model = RCModel(C=2.0, U=0.005, Q_heat=1000.0, Q_cool=1500.0, Q_solar=100.0)
    opt = MPCOptimizer(model)
    pf, mode = opt.compute_optimal_power(20.0, 10.0, 21.0, 5.0, q_solar=0.8)
    assert mode in ("heating", "idle")


def test_compute_optimal_power_residual_with_tiny_alpha():
    model = RCModel(C=2.0, U=0.005, Q_heat=1000.0, Q_cool=1500.0)
    opt = MPCOptimizer(model)
    pf_no, _ = opt.compute_optimal_power(19.0, 10.0, 21.0, 5.0, q_residual=0.0)
    pf_res, _ = opt.compute_optimal_power(19.0, 10.0, 21.0, 5.0, q_residual=0.5)
    assert pf_res <= pf_no or pf_res == pf_no


def test_compute_optimal_power_occupancy_with_tiny_alpha():
    model = RCModel(C=2.0, U=0.005, Q_heat=1000.0, Q_cool=1500.0, Q_occupancy=200.0)
    opt = MPCOptimizer(model)
    pf_no, _ = opt.compute_optimal_power(19.0, 10.0, 21.0, 5.0, q_occupancy=0.0)
    pf_occ, _ = opt.compute_optimal_power(19.0, 10.0, 21.0, 5.0, q_occupancy=1.0)
    assert pf_occ <= pf_no or pf_occ == pf_no


def test_compute_optimal_power_occupancy_with_normal_alpha():
    model = RCModel(C=2.0, U=50.0, Q_heat=1000.0, Q_cool=1500.0, Q_occupancy=200.0)
    opt = MPCOptimizer(model)
    pf_no, _ = opt.compute_optimal_power(19.0, 10.0, 21.0, 5.0, q_occupancy=0.0)
    pf_occ, _ = opt.compute_optimal_power(19.0, 10.0, 21.0, 5.0, q_occupancy=1.0)
    assert pf_occ <= pf_no


def test_get_current_power_fraction_with_fractions():
    plan = MPCPlan(
        actions=["heating", "idle"],
        temperatures=[18.0, 19.0, 19.5],
        dt_minutes=5,
        power_fractions=[0.75, 0.0],
    )
    assert plan.get_current_power_fraction() == 0.75


def test_min_run_forced_idle_outdoor_gate_mid_run():
    model = RCModel(C=200.0, U=50.0, Q_heat=1000.0, Q_cool=200.0)
    opt = MPCOptimizer(
        model,
        can_heat=False,
        can_cool=True,
        min_run_blocks=6,
        outdoor_cooling_min=20.0,
    )
    outdoor = [25.0] + [10.0] * 11
    plan = opt.optimize(
        T_room=28.0,
        T_outdoor_series=outdoor,
        heat_target_series=[22.0] * 12,
        cool_target_series=[22.0] * 12,
        dt_minutes=5,
    )
    if len(plan.actions) > 1 and plan.actions[0] == "cooling":
        assert plan.actions[1] == "idle"


# ---------------------------------------------------------------------------
# Issue #131: UFH proactive pre-heating
# ---------------------------------------------------------------------------


def _first_block_cost(opt, action, T_room, outdoor, heat, cool, residual=()):
    """Cost of *action* in block 0 of a plan over constant weather and targets."""
    forecast = _Forecast(opt.model, 5.0, [outdoor] * 30, [], [], residual, None)
    return opt._evaluate_action(
        action,
        0,
        T_room,
        heat,
        cool,
        [heat] * 30,
        [cool] * 30,
        5.0,
        forecast=forecast,
        residual=forecast.residual,
        idle_eq=forecast.idle,
    )


def _ufh_optimizer(**overrides):
    """Construct an optimizer with UFH heat-only profile settings.

    Default can_cool=False matches pure UFH rooms (primary fix target).
    Override can_cool=True to exercise the hybrid UFH+AC code path.
    """
    model = overrides.pop("model", RCModel(C=2.0, U=50.0, Q_heat=1000.0, Q_cool=1500.0))
    defaults = {
        "can_cool": False,
        "w_comfort": 7.0,
        "w_energy": 3.0,
        "min_run_blocks": 6,
        "heating_system_type": "underfloor",
    }
    defaults.update(overrides)
    return MPCOptimizer(model=model, **defaults)


def test_ufh_proactive_preheat_at_target():
    """UFH room at target with cold outdoor should pre-heat, not wait for drop."""
    opt = _ufh_optimizer()
    n = 30
    plan = opt.optimize(
        T_room=20.0,
        T_outdoor_series=[5.0] * n,
        heat_target_series=[20.0] * n,
        cool_target_series=[20.0] * n,
        dt_minutes=5,
    )
    assert plan.actions[0] == "heating", f"UFH at target should pre-heat, got {plan.actions[0]}"


def test_ufh_afterglow_visible_in_cost():
    """Synthesis reduces HEATING cost vs non-synthesized path at equal lookahead.

    Isolates the synthesis effect by forcing both optimizers to the same
    lookahead. Only the heating_system_type-based synthesis gate differs.
    """
    model = RCModel(C=200.0, U=50.0, Q_heat=300.0, Q_cool=1500.0)
    opt_ufh = MPCOptimizer(
        model=model,
        can_cool=False,
        w_comfort=7.0,
        w_energy=3.0,
        min_run_blocks=6,
        heating_system_type="underfloor",
    )
    opt_empty = MPCOptimizer(
        model=model,
        can_cool=False,
        w_comfort=7.0,
        w_energy=3.0,
        min_run_blocks=6,
        heating_system_type="",
    )
    # Force equal lookahead — isolate synthesis from horizon-size effect.
    opt_ufh._lookahead_blocks = 24
    opt_empty._lookahead_blocks = 24

    cost_ufh = _first_block_cost(opt_ufh, "heating", 20.0, 5.0, 20.0, 20.0)
    cost_empty = _first_block_cost(opt_empty, "heating", 20.0, 5.0, 20.0, 20.0)

    assert cost_ufh < cost_empty, (
        f"UFH heating cost {cost_ufh} should be lower than empty-type {cost_empty} "
        "due to afterglow synthesis reducing post-run comfort penalty"
    )


def test_radiator_plan_matches_empty_plan():
    """Radiator and empty-type plans must be byte-identical (no radiator regression)."""
    model = RCModel(C=2.0, U=50.0, Q_heat=1000.0, Q_cool=1500.0)
    kwargs = {
        "T_room": 19.5,
        "T_outdoor_series": [5.0] * 12,
        "heat_target_series": [21.0] * 12,
        "dt_minutes": 5,
    }
    plan_rad = MPCOptimizer(model=model, heating_system_type="radiator").optimize(**kwargs)
    plan_empty = MPCOptimizer(model=model, heating_system_type="").optimize(**kwargs)
    assert plan_rad.actions == plan_empty.actions
    assert plan_rad.temperatures == plan_empty.temperatures
    assert plan_rad.power_fractions == plan_empty.power_fractions


def test_unknown_system_no_regression():
    """Empty heating_system_type keeps base lookahead and synthesis off."""
    model = RCModel(C=2.0, U=50.0, Q_heat=1000.0, Q_cool=1500.0)
    opt = MPCOptimizer(model=model, heating_system_type="")
    plan = opt.optimize(
        T_room=19.5,
        T_outdoor_series=[5.0] * 12,
        heat_target_series=[21.0] * 12,
        dt_minutes=5,
    )
    assert plan.lookahead_blocks == 6


def test_cooling_lookahead_no_afterglow_synthesis():
    """COOLING uses the provided future_residual; never synthesizes afterglow.

    Exercised on an extended-lookahead UFH setup (can_cool=False keeps the
    extension active). With lookahead=24 and min_run=6, the 18 post-run blocks
    see block_Q=0 and let residual through. Proves residual drives COOLING
    cost, not synthesis.
    """
    model = RCModel(C=2.0, U=50.0, Q_heat=1000.0, Q_cool=200.0)
    opt = _ufh_optimizer(model=model)  # can_cool=False by helper default
    opt.optimize(
        T_room=25.0,
        T_outdoor_series=[28.0] * 30,
        heat_target_series=[22.0] * 30,
        cool_target_series=[22.0] * 30,
        dt_minutes=5,
    )
    cooling = (opt, "cooling", 25.0, 28.0, 22.0, 22.0)
    cost_with_residual = _first_block_cost(*cooling, residual=[0.5] * 30)
    cost_without_residual = _first_block_cost(*cooling, residual=[0.0] * 30)
    assert cost_with_residual != cost_without_residual


def test_lookahead_clamps_to_horizon():
    """Short outer horizon clamps lookahead without errors."""
    opt = _ufh_optimizer()
    plan = opt.optimize(
        T_room=20.0,
        T_outdoor_series=[5.0] * 8,
        heat_target_series=[20.0] * 8,
        cool_target_series=[20.0] * 8,
        dt_minutes=5,
    )
    assert len(plan.actions) == 8  # no crash, plan produced


def test_lookahead_blocks_attribute_exposed():
    """Plan exposes lookahead_blocks for guard integration; covers all setups."""
    model = RCModel(C=2.0, U=50.0, Q_heat=1000.0, Q_cool=1500.0)
    cases = [
        # (heating_system_type, can_cool, min_run_blocks, expected_lookahead)
        ("", False, 2, 6),
        ("", True, 2, 6),
        ("radiator", False, 2, 6),
        ("radiator", True, 2, 6),
        ("underfloor", False, 6, 24),
        ("underfloor", True, 6, 6),  # hybrid UFH+AC keeps base lookahead
    ]
    for hst, can_cool, mrb, exp_blocks in cases:
        opt = MPCOptimizer(
            model=model,
            can_cool=can_cool,
            min_run_blocks=mrb,
            heating_system_type=hst,
        )
        plan = opt.optimize(
            T_room=20.0,
            T_outdoor_series=[10.0] * 30,
            heat_target_series=[20.0] * 30,
            dt_minutes=5,
        )
        assert plan.lookahead_blocks == exp_blocks, (
            f"hst={hst!r} can_cool={can_cool}: expected {exp_blocks}, got {plan.lookahead_blocks}"
        )


def test_hybrid_ufh_ac_cooling_balance_preserved():
    """Hybrid UFH+AC rooms keep base lookahead → cooling plan matches pre-fix."""
    model = RCModel(C=2.0, U=50.0, Q_heat=1000.0, Q_cool=200.0)
    kwargs = {
        "T_room": 25.0,
        "T_outdoor_series": [28.0] * 24,
        "heat_target_series": [21.0] * 24,
        "cool_target_series": [23.0] * 24,
        "dt_minutes": 5,
    }
    # Hybrid: UFH TRV + AC cooling. With the fix gated on not can_cool, the
    # UFH profile must NOT extend the lookahead — cooling stays at base=6.
    plan_hybrid = MPCOptimizer(
        model=model,
        can_heat=True,
        can_cool=True,
        min_run_blocks=6,
        heating_system_type="underfloor",
    ).optimize(**kwargs)
    # Reference: same room without UFH profile — the baseline cooling plan.
    plan_baseline = MPCOptimizer(
        model=model,
        can_heat=True,
        can_cool=True,
        min_run_blocks=6,
        heating_system_type="",
    ).optimize(**kwargs)
    assert plan_hybrid.lookahead_blocks == 6
    assert plan_hybrid.actions == plan_baseline.actions
    assert plan_hybrid.temperatures == plan_baseline.temperatures
    assert plan_hybrid.power_fractions == plan_baseline.power_fractions


# ---------------------------------------------------------------------------
# approach_rate tests
# ---------------------------------------------------------------------------


def test_approach_rate_one_matches_legacy_deadbeat_formula():
    """approach_rate=1.0 must reproduce the original one-block formula exactly."""
    model = RCModel(C=1.0, U=0.3, Q_heat=4.0, Q_cool=6.0)
    opt = MPCOptimizer(model=model, approach_rate=1.0)
    T_room, T_out, target, dt = 19.0, 5.0, 21.0, 5.0
    pf, mode = opt.compute_optimal_power(T_room, T_out, target, dt)

    dt_h = dt / 60.0
    alpha = model.U
    beta = 1.0 - math.exp(-alpha * dt_h)
    T_drift = T_room + beta * (T_out - T_room)
    energy_bias = (opt.w_energy / max(opt.w_comfort, 0.01)) * alpha / beta * 0.1
    q_req = max(0.0, (target - T_drift) * alpha / beta - energy_bias)
    expected = max(min(q_req / max(model.Q_heat, 0.01), 1.0), MIN_POWER_FRACTION)

    assert mode == MODE_HEATING
    assert pf == pytest.approx(expected)


def test_approach_rate_below_one_widens_heating_band():
    """Gentler approach_rate lowers pf for the same gap (less saturation)."""
    model = RCModel(C=1.0, U=0.3, Q_heat=20.0, Q_cool=6.0)
    args = (19.0, 5.0, 21.0, 5.0)
    pf_full, _ = MPCOptimizer(model=model, approach_rate=1.0).compute_optimal_power(*args)
    pf_gentle, _ = MPCOptimizer(model=model, approach_rate=0.3).compute_optimal_power(*args)
    assert pf_full == 1.0
    assert pf_gentle < pf_full
    assert pf_gentle >= MIN_POWER_FRACTION


def test_holding_power_independent_of_approach_rate():
    """At target, only holding power is needed; approach_rate must not change it."""
    model = RCModel(C=1.0, U=0.3, Q_heat=20.0, Q_cool=6.0)
    args = (21.0, 5.0, 21.0, 5.0)
    pf_full, _ = MPCOptimizer(model=model, approach_rate=1.0).compute_optimal_power(*args)
    pf_gentle, _ = MPCOptimizer(model=model, approach_rate=0.2).compute_optimal_power(*args)
    assert pf_full == pytest.approx(pf_gentle)


def test_approach_rate_widens_cooling_band_symmetrically():
    """Cooling path is gentled the same way as heating."""
    model = RCModel(C=1.0, U=0.3, Q_heat=4.0, Q_cool=20.0)
    args = (26.0, 30.0, 23.0, 5.0)
    pf_full, m1 = MPCOptimizer(model=model, approach_rate=1.0).compute_optimal_power(*args)
    pf_gentle, m2 = MPCOptimizer(model=model, approach_rate=0.3).compute_optimal_power(*args)
    assert m1 == MODE_COOLING and m2 == MODE_COOLING
    assert pf_gentle < pf_full
    assert pf_gentle >= MIN_POWER_FRACTION


# ---------------------------------------------------------------------------
# Separate cooling min run (UFH + AC rooms)
# ---------------------------------------------------------------------------


def _first_run_length(actions: list[str], mode: str) -> int:
    length = 0
    for a in actions:
        if a == mode:
            length += 1
        elif length:
            break
    return length


def test_cooling_runs_use_their_own_min_run():
    """UFH + AC room: the 30-min UFH run time must not stretch the AC's cooling runs."""
    model = RCModel(C=1.0, U=0.5, Q_heat=4.0, Q_cool=6.0)
    kwargs = {"can_heat": False, "can_cool": True, "min_run_blocks": 6}
    series = {
        "T_outdoor_series": [20.0] * 24,
        "heat_target_series": [21.0] * 24,
        "cool_target_series": [24.0] * 24,
    }
    ufh_only = MPCOptimizer(model, **kwargs).optimize(T_room=25.5, dt_minutes=5, **series)
    split = MPCOptimizer(model, cool_min_run_blocks=2, **kwargs).optimize(T_room=25.5, dt_minutes=5, **series)
    assert _first_run_length(ufh_only.actions, MODE_COOLING) >= 6
    assert 2 <= _first_run_length(split.actions, MODE_COOLING) < 6


def test_candidates_are_judged_over_their_own_min_run():
    model = RCModel(C=2.0, U=50.0, Q_heat=1000.0, Q_cool=1500.0)
    split = MPCOptimizer(model, min_run_blocks=6, cool_min_run_blocks=2)
    ac_only = MPCOptimizer(model, min_run_blocks=2)
    ufh = MPCOptimizer(model, min_run_blocks=6)
    for opt in (split, ac_only, ufh):
        opt._lookahead_blocks = 6
    cool = (MODE_COOLING, 25.0, 30.0, 21.0, 24.0)
    heat = (MODE_HEATING, 20.0, 5.0, 21.0, 24.0)
    assert _first_block_cost(split, *cool) == _first_block_cost(ac_only, *cool)
    assert _first_block_cost(split, *cool) != _first_block_cost(ufh, *cool)
    assert _first_block_cost(split, *heat) == _first_block_cost(ufh, *heat)


def test_cooling_min_run_defaults_to_the_heating_one():
    opt = MPCOptimizer(RCModel(C=2.0, U=50.0, Q_heat=1000.0, Q_cool=1500.0), min_run_blocks=4)
    assert opt._min_run_for(MODE_COOLING) == 4
    assert opt._min_run_for(MODE_HEATING) == 4
    assert MPCOptimizer(opt.model, min_run_blocks=4, cool_min_run_blocks=2)._min_run_for(MODE_COOLING) == 2


def test_forced_min_run_continuation_plans_gentle_power():
    """Past the target inside the min run the plan uses gentle power like the controller,
    not full power: that predicted the room 1-3 K below the cool target (phantom undercooling)."""
    model = RCModel(C=1.0, U=0.5, Q_heat=6.0, Q_cool=6.0)
    plan = MPCOptimizer(model, can_heat=False, can_cool=True, min_run_blocks=6).optimize(
        T_room=25.5,
        T_outdoor_series=[20.0] * 24,
        heat_target_series=[21.0] * 24,
        cool_target_series=[24.0] * 24,
        dt_minutes=5,
    )
    assert plan.actions[:6] == [MODE_COOLING] * 6
    assert plan.power_fractions[0] == 1.0
    assert all(MIN_POWER_FRACTION <= pf < 1.0 for pf in plan.power_fractions[2:6])
    assert min(plan.temperatures[:7]) > 23.0  # full power reached ~21.4 by the end of the run


def test_ufh_room_with_a_split_learned_rate_still_heats_far_below_target():
    """UFH + split: the EKF shares one heating rate between screed and split (12.7 K/h here,
    read from the sim at the lockout). Judging a UFH run at full power for the whole min run
    plus afterglow predicted a 4 K overshoot, so idle won at 18.9 °C against 21 for hours."""
    model = RCModel(C=1.0, U=0.0108, Q_heat=12.68, Q_cool=4.0, Q_solar=2.48)
    kwargs = {
        "can_heat": True,
        "can_cool": False,
        "w_comfort": 7.0,
        "w_energy": 3.0,
        "min_run_blocks": 6,
        "heating_system_type": "underfloor",
    }
    series = {
        "T_room": 18.9,
        "T_outdoor_series": [-0.73] * 30,
        "heat_target_series": [21.0] * 30,
        "cool_target_series": [24.0] * 30,
        "dt_minutes": 5,
    }
    mixed = MPCOptimizer(model, fast_heater_shares_model=True, **kwargs).optimize(**series)
    assert mixed.actions[0] == MODE_HEATING
    # a pure UFH room keeps the full-power run judgement (rate learned from the screed)
    pure = MPCOptimizer(model, **kwargs).optimize(**series)
    assert pure.actions[0] == "idle"


# ---------------------------------------------------------------------------
# A block without demand in its own direction: heating at full power, cooling at the minimum
# ---------------------------------------------------------------------------


def _near_target_cooling_plan(w_comfort: float, w_energy: float) -> MPCPlan:
    """Plan for a room 0.1 K above a 24 °C cool target, 30 °C outside."""
    model = RCModel(C=1.0, U=0.0139, Q_heat=9.1, Q_cool=3.64)
    opt = MPCOptimizer(model, can_heat=False, can_cool=True, w_comfort=w_comfort, w_energy=w_energy)
    return opt.optimize(
        T_room=24.1,
        T_outdoor_series=[30.0] * 12,
        heat_target_series=[21.0] * 12,
        cool_target_series=[24.0] * 12,
        dt_minutes=5,
    )


def test_cooling_without_demand_runs_at_min_power():
    """With efficiency weights the energy bias removes the small demand; the block must not fall back to full power."""
    plan = _near_target_cooling_plan(w_comfort=2.0, w_energy=8.0)
    assert plan.get_current_action() == MODE_COOLING
    assert plan.get_current_power_fraction() == MIN_POWER_FRACTION


def test_efficiency_weights_cool_no_harder_than_comfort_weights():
    """Moving the weights toward efficiency must not make near-target cooling stronger."""
    efficiency = _near_target_cooling_plan(w_comfort=2.0, w_energy=8.0)
    comfort = _near_target_cooling_plan(w_comfort=7.0, w_energy=3.0)
    assert efficiency.get_current_power_fraction() <= comfort.get_current_power_fraction()


def test_pre_cooling_below_target_runs_at_min_power():
    """The room is 0.2 K below the cool target on a hot day: the plan starts cooling early, at the minimum fraction."""
    model = RCModel(C=1.0, U=0.15, Q_heat=9.1, Q_cool=3.64)
    opt = MPCOptimizer(model, can_heat=True, can_cool=True)
    plan = opt.optimize(
        T_room=23.8,
        T_outdoor_series=[35.0] * 24,
        heat_target_series=[21.0] * 24,
        cool_target_series=[24.0] * 24,
        dt_minutes=5,
    )
    assert plan.get_current_action() == MODE_COOLING
    assert plan.get_current_power_fraction() == MIN_POWER_FRACTION


def _near_target_heating_plan(
    *, ac_heats_alone: bool, heat_series: list[float] | None = None, q_heat: float = 3.0
) -> MPCPlan:
    """Plan for a room 0.1 K below a 21 °C heat target, -5 °C outside, efficiency weights."""
    model = RCModel(C=1.0, U=0.05, Q_heat=q_heat, Q_cool=3.0)
    opt = MPCOptimizer(model, can_heat=True, can_cool=False, w_comfort=2.0, w_energy=8.0, ac_heats_alone=ac_heats_alone)
    return opt.optimize(
        T_room=20.9,
        T_outdoor_series=[-5.0] * 12,
        heat_target_series=heat_series or [21.0] * 12,
        cool_target_series=[24.0] * 12,
        dt_minutes=5,
    )


def test_ac_heating_without_demand_runs_at_min_power():
    """#601: the energy bias swallowed the small gap and the AC got its maximum setpoint."""
    plan = _near_target_heating_plan(ac_heats_alone=True)
    assert plan.get_current_action() == MODE_HEATING
    assert plan.get_current_power_fraction() == MIN_POWER_FRACTION


def test_trv_heating_without_demand_keeps_full_power():
    """Radiators keep the full-power fallback (rejected for TRVs 2026-11-14)."""
    plan = _near_target_heating_plan(ac_heats_alone=False)
    assert plan.get_current_action() == MODE_HEATING
    assert plan.get_current_power_fraction() == 1.0


def test_ac_heating_aims_at_the_stricter_target_ahead():
    """A higher heat target within the lookahead gives the AC the power that reaches it."""
    plan = _near_target_heating_plan(ac_heats_alone=True, heat_series=[21.0] * 3 + [22.0] * 9, q_heat=20.0)
    assert plan.get_current_action() == MODE_HEATING
    assert MIN_POWER_FRACTION < plan.get_current_power_fraction() < 1.0


def test_heating_block_does_not_use_a_cooling_fraction():
    """Pre-heating ahead of a higher heat target plans the same power whether or not the room can also cool."""

    def plan(can_cool: bool) -> MPCPlan:
        opt = MPCOptimizer(RCModel(C=1.0, U=0.05, Q_heat=3.0, Q_cool=4.0), can_cool=can_cool, min_run_blocks=2)
        return opt.optimize(
            T_room=21.0,
            T_outdoor_series=[16.0] * 24,
            heat_target_series=[21.0] * 6 + [23.0] * 18,
            cool_target_series=[21.5] * 6 + [25.0] * 18,
            dt_minutes=5,
        )

    hybrid, heat_only = plan(can_cool=True), plan(can_cool=False)
    assert hybrid.actions == heat_only.actions
    assert hybrid.power_fractions == heat_only.power_fractions


# Rooms already past the plausibility clamp (temp_min / temp_max)
# ---------------------------------------------------------------------------


def _hot_room_plan(t_room: float):
    """Weak AC against a strong solar load: it cannot pull the room below 30 °C within the lookahead."""
    model = RCModel(C=1.0, U=0.0234, Q_heat=3.0, Q_cool=0.97, Q_solar=2.64, Q_occupancy=0.32)
    return MPCOptimizer(model, can_heat=False, can_cool=True, w_comfort=7.0, w_energy=3.0, min_run_blocks=2).optimize(
        T_room=t_room,
        T_outdoor_series=[34.0] * 48,
        heat_target_series=[5.0] * 48,
        cool_target_series=[24.5] * 48,
        dt_minutes=5,
        solar_series=[0.8] * 48,
        occupancy_series=[1.0] * 48,
    )


@pytest.mark.parametrize("t_room", [31.0, 33.0, 37.0])
def test_room_above_temp_max_still_cools(t_room):
    """Every hypothesis clamped to 30 °C at every block made cooling and idle cost the same,
    so idle won and the room heated further (sim ekf-summer-ac with a weakly learned AC)."""
    plan = _hot_room_plan(t_room)
    assert plan.actions[0] == MODE_COOLING
    # the forecast starts where the room is instead of snapping to the clamp
    assert plan.temperatures[1] > 30.0


def test_room_below_temp_min_still_heats():
    """Mirror case: a weak heater that cannot lift a cold room above 5 °C within the lookahead."""
    model = RCModel(C=1.0, U=0.15, Q_heat=1.0, Q_cool=4.0)
    plan = MPCOptimizer(model, can_heat=True, can_cool=False, min_run_blocks=2).optimize(
        T_room=3.0,
        T_outdoor_series=[-15.0] * 48,
        heat_target_series=[21.0] * 48,
        cool_target_series=[30.0] * 48,
        dt_minutes=5,
    )
    assert plan.actions[0] == MODE_HEATING
    assert plan.temperatures[1] < 5.0


def test_clamp_unchanged_for_rooms_inside_the_bounds():
    opt = MPCOptimizer(RCModel(C=1.0, U=0.15, Q_heat=3.0, Q_cool=4.0))
    assert opt._temp_bounds(21.0) == (opt.temp_min, opt.temp_max)


@pytest.mark.parametrize("seed", range(20))
def test_forecast_steps_match_the_model_to_the_last_bit(seed):
    """The plan's shortcut for many futures must stay the same prediction as ``RCModel.predict``."""
    rng = random.Random(seed)
    model = RCModel(
        C=1.0,
        U=rng.uniform(0.01, 0.4),
        Q_heat=rng.uniform(0.5, 12),
        Q_cool=rng.uniform(0.5, 12),
        Q_solar=rng.uniform(0, 3),
        Q_occupancy=rng.uniform(0, 0.5),
    )
    n = 24
    outdoor = [rng.uniform(-15, 35) for _ in range(n)]
    solar = [rng.choice([0.0, rng.random()]) for _ in range(n - 4)]
    occupancy = [rng.choice([0.0, 1.0]) for _ in range(n)]
    residual = [rng.choice([0.0, rng.random()]) for _ in range(n - 8)]
    charge = rng.choice([None, rng.uniform(-1, 1)])
    forecast = _Forecast(model, 5.0, outdoor, solar, occupancy, residual, charge)

    for Q in (0.0, model.Q_heat, -0.3 * model.Q_cool):
        equilibria = forecast.powered(0, n, Q) if Q else forecast.idle
        start = rng.uniform(15, 28)
        rollout = _Rollout(start, forecast.decay, 1.0, 5.0, 40.0)
        T, cost = start, 0.0
        for j in range(n):
            T = model.predict(
                T,
                outdoor[j],
                Q,
                5.0,
                q_solar=solar[j] if j < len(solar) else 0.0,
                q_residual=residual[j] if Q == 0.0 and j < len(residual) else 0.0,
                q_occupancy=occupancy[j],
                q_rebound=mean_rebound(forecast.charge[j], 0.0, 5.0) if forecast.charge and Q == 0.0 else None,
            )
            T = max(5.0, min(T, 40.0))
            cost += (T - 21.0) ** 2 if T < 21.0 else (T - 24.0) ** 2 if T > 24.0 else 0.0
            rollout.advance(equilibria[j : j + 1], [21.0], [24.0])
            assert rollout.T == T
        assert rollout.cost == cost


def test_strictest_after_is_the_hardest_goal_still_to_come():
    goal = [20.0, 22.0, 19.0, 21.0]
    assert _strictest_after(goal, 4, heating=True) == [22.0, 21.0, 21.0, -math.inf]
    assert _strictest_after(goal, 4, heating=False) == [19.0, 19.0, 21.0, math.inf]
    assert _strictest_after(goal, 2, heating=True) == [22.0, 21.0]
