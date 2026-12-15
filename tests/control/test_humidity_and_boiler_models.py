"""Humidity RC model / EKF / MPC and the boiler thermal model: learning, prediction, persistence."""

from __future__ import annotations

import math
from unittest.mock import MagicMock

import pytest

from custom_components.roommind.const import (
    MODE_DEHUMIDIFYING,
    MODE_HUMIDIFYING,
    MODE_IDLE,
    TargetHumidities,
)
from custom_components.roommind.control.boiler_model import BoilerThermalModel
from custom_components.roommind.control.humidity_model import (
    HumidityEKF,
    HumidityRCModel,
    RoomHumidityModelManager,
    equivalent_indoor_rh,
)
from custom_components.roommind.control.humidity_mpc_controller import (
    HumidityMPCController,
    compute_dehumidifier_target_setpoint,
    compute_humidifier_target_setpoint,
    get_can_humidify_dehumidify,
    is_humidity_mpc_active,
)
from custom_components.roommind.control.humidity_mpc_optimizer import HumidityMPCOptimizer

# ---------------------------------------------------------------------------
# Humidity RC model
# ---------------------------------------------------------------------------


def test_equivalent_indoor_rh_warming_dries_the_air():
    # cold humid outdoor air warmed to room temperature is dry
    assert equivalent_indoor_rh(21.0, -5.0, 90.0) < 30.0
    # missing data falls back
    assert equivalent_indoor_rh(None, None, None, fallback_rh=47.0) == pytest.approx(47.0, abs=10)
    assert 0.0 < equivalent_indoor_rh(None, 5.0, 80.0) <= 100.0


def test_rc_model_relaxes_toward_outdoor_and_is_driven_by_q():
    m = HumidityRCModel()
    assert m.predict(50.0, 30.0, 0.0, 0.0) == 50.0
    idle = m.predict(50.0, 30.0, 0.0, 60.0)
    assert 30.0 < idle < 50.0
    assert m.predict(50.0, 30.0, m.Q_humidify, 60.0) > idle
    assert m.predict(50.0, 30.0, -m.Q_dehumidify, 60.0) < idle
    assert m.Q_heat == m.Q_humidify and m.Q_cool == m.Q_dehumidify
    assert m.Q_solar == 0.0 and m.Q_fast == 0.0
    traj = m.predict_trajectory(50.0, [30.0] * 4, [0.0] * 4, 15.0)
    assert len(traj) == 5 and traj[0] == 50.0
    assert m.predict_window_open(60.0, 30.0, 3.0, 30.0) < 60.0
    assert m.predict_window_open(60.0, 30.0, 3.0, 0.0) == 60.0
    assert HumidityRCModel.from_dict(m.to_dict()) == m
    assert "HumidityRCModel" in repr(m)
    assert m != object()


# ---------------------------------------------------------------------------
# Humidity EKF + manager
# ---------------------------------------------------------------------------


def _train(est: HumidityEKF, steps: int = 80) -> None:
    h = 45.0
    model = HumidityRCModel(U=0.3, Q_humidify=8.0, Q_dehumidify=6.0)
    for i in range(steps):
        mode = MODE_HUMIDIFYING if (i // 10) % 3 == 0 else MODE_DEHUMIDIFYING if (i // 10) % 3 == 1 else MODE_IDLE
        q = model.Q_humidify if mode == MODE_HUMIDIFYING else -model.Q_dehumidify if mode == MODE_DEHUMIDIFYING else 0
        h = model.predict(h, 35.0, q, 5.0)
        est.update(h, 35.0, mode, 5.0, q_occupancy=0.5 if i % 7 == 0 else 0.0)


def test_ekf_learns_and_round_trips():
    est = HumidityEKF()
    est.set_applicable_modes(True, True)
    est.update(45.0, 35.0, MODE_IDLE, 0.0)  # ignored
    _train(est)
    assert est.confidence > 0.0
    model = est.get_model()
    assert model.U > 0 and model.Q_humidify > 0
    std = est.prediction_std(model.Q_humidify, 45.0, 35.0, 15.0)
    assert std > 0 and math.isfinite(std)
    est.update_window_open(50.0, 35.0, 5.0)
    assert est.k_window >= 0
    est.sync_humidity(52.0)
    est.note_confidence_day("2026-12-01", True)
    est.note_confidence_day("2026-12-01", False)
    est.note_confidence_day("2026-12-02", True)
    assert est.confidence_history
    est.boost_covariance()
    restored = HumidityEKF.from_dict(est.to_dict())
    assert restored.get_model().U == pytest.approx(est.get_model().U)
    assert "HumidityEKF" in repr(est)


def test_ekf_from_bad_data_starts_fresh():
    est = HumidityEKF.from_dict({"x": "nope"})
    assert est.get_model().U > 0


def test_manager_per_room():
    mgr = RoomHumidityModelManager()
    assert mgr.get_confidence("x") == 0.0
    assert mgr.get_prediction_std("x", 0.0, 50.0, 40.0, 5.0) == float("inf")
    for i in range(40):
        mgr.update("bath", 60.0 - i * 0.1, 40.0, MODE_DEHUMIDIFYING if i % 2 else MODE_IDLE, 5.0)
    assert mgr.get_room_ids() == ["bath"]
    assert mgr.get_n_observations("bath") > 0
    assert sum(mgr.get_mode_counts("bath")) > 0
    assert 0.0 < mgr.predict("bath", 55.0, 40.0, 0.0, 30.0) <= 100.0
    assert mgr.get_model("bath").U > 0
    assert math.isfinite(mgr.get_prediction_std("bath", 0.0, 55.0, 40.0, 15.0))
    mgr.sync_humidity("bath", 58.0)
    mgr.update_window_open("bath", 57.0, 40.0, 5.0)
    assert mgr.predict_window_open("bath", 57.0, 40.0, 30.0) <= 57.0
    assert mgr.get_k_window("bath") >= 0
    mgr.boost_learning("bath")
    assert mgr.boost_learning("missing") is None
    again = RoomHumidityModelManager.from_dict(mgr.to_dict())
    assert again.get_room_ids() == ["bath"]
    assert "RoomHumidityModelManager" in repr(again)
    mgr.remove_room("bath")
    assert mgr.get_room_ids() == []


# ---------------------------------------------------------------------------
# Humidity MPC
# ---------------------------------------------------------------------------


def test_optimizer_humidifies_a_dry_room_and_idles_a_fine_one():
    model = HumidityRCModel()
    opt = HumidityMPCOptimizer(model, can_humidify=True, can_dehumidify=True)
    dry = opt.optimize(30.0, [25.0], [TargetHumidities(humidify=45.0, dehumidify=60.0)])
    assert dry.actions[0] == MODE_HUMIDIFYING
    fine = opt.optimize(50.0, [50.0], [TargetHumidities(humidify=40.0, dehumidify=60.0)])
    assert fine.actions[0] == MODE_IDLE
    wet = opt.optimize(80.0, [70.0], [TargetHumidities(humidify=40.0, dehumidify=60.0)])
    assert wet.actions[0] == MODE_DEHUMIDIFYING
    # target jumps later: pre-humidify ahead of it
    later = [TargetHumidities(humidify=None)] * 6 + [TargetHumidities(humidify=55.0)] * 30
    plan = opt.optimize(35.0, [30.0], later)
    assert len(plan.actions) == opt.n_blocks
    # no targets / no outdoor data
    assert opt.optimize(50.0, [], []).actions
    power, mode = opt.compute_optimal_power(30.0, 25.0, TargetHumidities(humidify=45.0))
    assert mode == MODE_HUMIDIFYING and 0.0 < power <= 1.0
    power, mode = opt.compute_optimal_power(75.0, 60.0, TargetHumidities(dehumidify=55.0))
    assert mode == MODE_DEHUMIDIFYING and power > 0
    power, mode = opt.compute_optimal_power(50.0, 50.0, TargetHumidities(humidify=40.0, dehumidify=60.0))
    assert mode == MODE_IDLE and power == 0.0


def test_optimizer_with_idle_only():
    opt = HumidityMPCOptimizer(HumidityRCModel(), can_humidify=False, can_dehumidify=False)
    plan = opt.optimize(30.0, [30.0], [TargetHumidities(humidify=45.0)])
    assert set(plan.actions) == {MODE_IDLE}


def test_setpoints_follow_mode_and_power():
    t = TargetHumidities(humidify=45.0, dehumidify=60.0)
    assert compute_humidifier_target_setpoint(MODE_IDLE, 0.0, 40.0, t) == 45
    assert compute_humidifier_target_setpoint(MODE_HUMIDIFYING, 0.0, 40.0, t, setpoint_mode="direct") == 45
    full = compute_humidifier_target_setpoint(MODE_HUMIDIFYING, 1.0, 40.0, t)
    half = compute_humidifier_target_setpoint(MODE_HUMIDIFYING, 0.5, 40.0, t)
    assert full >= half >= 45
    assert compute_humidifier_target_setpoint(MODE_HUMIDIFYING, 1.0, 40.0, TargetHumidities()) is None
    assert compute_dehumidifier_target_setpoint(MODE_IDLE, 0.0, 70.0, t) == 60
    assert compute_dehumidifier_target_setpoint(MODE_DEHUMIDIFYING, 0.0, None, t) == 60
    assert compute_dehumidifier_target_setpoint(MODE_DEHUMIDIFYING, 1.0, 70.0, t) <= 60
    assert compute_dehumidifier_target_setpoint(MODE_DEHUMIDIFYING, 1.0, 70.0, TargetHumidities()) is None


def test_device_sides():
    room = {"humidifier_entity": "humidifier.h", "dehumidifier_entity": "humidifier.d"}
    assert get_can_humidify_dehumidify(room) == (True, True)
    assert get_can_humidify_dehumidify({**room, "humidity_mode": "humidify_only"}) == (True, False)
    assert get_can_humidify_dehumidify({**room, "humidity_mode": "dehumidify_only"}) == (False, True)
    assert get_can_humidify_dehumidify({**room, "humidity_mode": "dehumidify_only"}, override_active=True) == (
        True,
        True,
    )
    assert get_can_humidify_dehumidify({}, has_ac_dry=True) == (False, True)


def _controller(humidity: float, *, trained: bool, **kw) -> HumidityMPCController:
    mgr = RoomHumidityModelManager()
    if trained:
        _train(mgr.get_estimator("r"), 200)
    room = {"area_id": "r", "humidifier_entity": "humidifier.h", "dehumidifier_entity": "humidifier.d"}
    return HumidityMPCController(
        MagicMock(),
        room,
        mgr,
        humidity,
        TargetHumidities(humidify=45.0, dehumidify=60.0),
        indoor_temp=21.0,
        outdoor_temp=2.0,
        outdoor_humidity=85.0,
        outdoor_forecast=[{"temperature": 1.0, "humidity": 90.0}] * 4,
        **kw,
    )


@pytest.mark.parametrize("trained", [False, True])
def test_controller_modes(trained):
    dry = _controller(30.0, trained=trained).evaluate()
    assert dry.mode == MODE_HUMIDIFYING
    wet = _controller(75.0, trained=trained, previous_mode=MODE_DEHUMIDIFYING).evaluate()
    assert wet.mode == MODE_DEHUMIDIFYING
    fine = _controller(52.0, trained=trained, settings={"humidity_mpc_enabled": True}).evaluate()
    assert fine.mode == MODE_IDLE
    resolver = _controller(30.0, trained=trained, target_resolver=lambda _t: TargetHumidities(humidify=40.0))
    assert resolver.evaluate().mode == MODE_HUMIDIFYING


def test_controller_without_reading_or_with_window_open():
    # no room sensor: the humidifier's own humidistat holds the target, RoomMind just runs it
    assert _controller(None, trained=True).evaluate().mode == MODE_HUMIDIFYING
    assert _controller(30.0, trained=True, window_open=True).evaluate().mode == MODE_IDLE


def test_mpc_active_needs_a_trained_model():
    mgr = RoomHumidityModelManager()
    assert not is_humidity_mpc_active(mgr, "r", True, False, settings={"control_mode": "bangbang"})
    assert not is_humidity_mpc_active(mgr, "r", True, False)
    _train(mgr.get_estimator("r"), 300)
    for sides in [(True, False), (False, True), (True, True)]:
        is_humidity_mpc_active(mgr, "r", *sides, current_humidity=50.0, room_sides=sides)


# ---------------------------------------------------------------------------
# Boiler thermal model
# ---------------------------------------------------------------------------


def _feed(model: BoilerThermalModel, n: int = 60) -> None:
    t, supply = 1_000_000.0, 40.0
    for i in range(n):
        heating = (i // 10) % 2 == 0
        hold = not heating and i % 3 == 0
        supply = supply + (3.0 if heating else -1.0)
        t += 300.0
        model.update(
            now=t,
            supply_temp=supply,
            target_supply_temp=60.0,
            return_temp=supply - 12.0,
            delta_t=12.0,
            thermal_kw=12.0 if heating else 1.0,
            burn_rate_kg_h=2.5 if heating else 0.3,
            real_efficiency_pct=84.0,
            is_heating=heating,
            in_fire_hold=hold,
            outdoor_temp=-2.0 + (i % 5),
            pipe_loss_pct=8.0,
            pipe_drop_k=4.0,
        )


def test_boiler_model_learns_and_advises():
    m = BoilerThermalModel()
    assert m.confidence == 0.0 and not m.mpc_ready
    _feed(m)
    assert m.n_heating > 0 and m.n_observations == 60
    assert 0.0 < m.confidence <= 1.0
    assert m.heat_up_rate_c_per_h > 0 and m.cool_down_rate_c_per_h > 0
    # predictions in every state
    assert m.predict_next_supply_temp(50.0, 60.0, 0.0, True, False) == 50.0
    assert m.predict_next_supply_temp(50.0, 60.0, 0.25, True, False) > 50.0
    assert m.predict_next_supply_temp(65.0, 60.0, 0.25, True, False) < 65.0
    assert m.predict_next_supply_temp(65.0, 45.0, 0.25, False, True) < 65.0
    assert m.predict_next_supply_temp(40.0, 45.0, 0.25, False, True) > 40.0
    assert m.predict_next_supply_temp(50.0, 60.0, 1.0, False, False) < 50.0
    # heating curve: colder outside -> hotter supply; no demand -> idle temperature
    cold = m.recommend_supply_temp(-15.0, 55.0, 40.0, demanding_rooms_count=2, max_room_power_pct=90)
    mild = m.recommend_supply_temp(10.0, 55.0, 40.0, demanding_rooms_count=2, max_room_power_pct=10)
    assert cold > mild
    assert m.recommend_supply_temp(None, 55.0, 40.0, demanding_rooms_count=1) == pytest.approx(55.0, abs=5)
    assert m.recommend_supply_temp(0.0, 55.0, 30.0) == 42.0
    # refills calibrate the burn model
    m.record_refill(now=2_000_000.0, kg=0.0, bags=None, estimated_burned_since_last_kg=0.0, last_refill_ts=None)
    m.record_refill(
        now=2_000_000.0, kg=50.0, bags=2.0, estimated_burned_since_last_kg=40.0, last_refill_ts=2_000_000.0 - 86400
    )
    m.record_refill(
        now=2_100_000.0,
        kg=25.0,
        bags=1.0,
        estimated_burned_since_last_kg=30.0,
        last_refill_ts=2_000_000.0,
        filled_to_full=True,
    )
    summary = m.summary_dict(recommended_supply_temp=58.0, cost_per_kwh_thermal=0.3, fuel_remaining_kg=40.0)
    assert summary["n_observations"] == 60 and "confidence" in summary
    again = BoilerThermalModel.from_dict(m.to_dict())
    assert again.n_observations == m.n_observations
    assert BoilerThermalModel.from_dict(None).n_observations == 0
    assert BoilerThermalModel.from_dict({"n_observations": 3, "last_update_at": "x"}).last_update_at is None


def test_boiler_model_ignores_glitches_and_gaps():
    m = BoilerThermalModel()
    kw = {
        "target_supply_temp": 60.0,
        "return_temp": None,
        "delta_t": None,
        "thermal_kw": 0.0,
        "burn_rate_kg_h": 0.0,
        "real_efficiency_pct": None,
        "is_heating": True,
        "in_fire_hold": False,
    }
    m.update(now=0.0, supply_temp=float("nan"), **kw)
    m.update(now=10.0, supply_temp=40.0, **kw)
    m.update(now=20.0, supply_temp=41.0, **kw)  # too soon to learn
    m.update(now=5000.0, supply_temp=90.0, **kw)  # too late to learn
    assert m.n_heat_up == 0
