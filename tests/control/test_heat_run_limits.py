"""Min run and min off time a user sets for the thermostats of a room.

Seen in a real radiator room (gas boiler behind one house thermostat): shortly before the
schedule's setback the optimizer stopped a 24 min run on its afterglow and, 30 s later at the
same reading, started a new one, because it weighs a run in progress and a new one differently.
"""

from __future__ import annotations

import types

import pytest

from custom_components.roommind.const import MODE_HEATING, MODE_IDLE, TargetTemps
from custom_components.roommind.control import mpc_controller as mc
from custom_components.roommind.control.analytics_simulator import _simulate_bangbang
from custom_components.roommind.control.mpc_controller import MPCController
from custom_components.roommind.control.residual_heat import compute_residual_heat
from custom_components.roommind.control.thermal_model import RCModel, RoomModelManager
from custom_components.roommind.utils.device_utils import get_heat_run_limits

from .conftest import build_hass, make_room

START = 1_800_000_000.0
TARGETS = TargetTemps(heat=22.5, cool=24.0)
ECO = TargetTemps(heat=20.0, cool=27.0)
SCALE, TAU = 5.525729897495959, 12.928783189342342


def _room(min_run=0, min_off=0, system="radiator", **overrides) -> dict:
    room = make_room(climate_mode="heat_only", heating_system_type=system, **overrides)
    for device in room["devices"]:
        if device["type"] == "trv":
            device.update(min_run_minutes=min_run, min_off_minutes=min_off)
    return room


def _controller(monkeypatch, room, now=START, settings=None, **kwargs) -> MPCController:
    monkeypatch.setattr(mc, "time", types.SimpleNamespace(time=lambda: now, monotonic=lambda: now))
    manager = kwargs.pop("manager", None) or RoomModelManager()
    return MPCController(
        build_hass(),
        room,
        model_manager=manager,
        outdoor_temp=6.0,
        settings=settings or {},
        has_external_sensor=True,
        **kwargs,
    )


def _replay(monkeypatch, min_off: int) -> list[str]:
    """The recorded evening: 22:53:26 to 23:02:56 in 30 s cycles, 22.33 °C, eco from 23:00."""
    model = RCModel(C=1, U=0.04354695847, Q_heat=0.8466502, Q_cool=4, Q_solar=0.2966, Q_occupancy=0.0924867)
    manager = RoomModelManager()
    monkeypatch.setattr(manager, "get_model", lambda _area: model)
    eco_from = START + 394
    prev, on_since, stopped, run_minutes = MODE_HEATING, START - 24 * 60, None, 24.0
    modes = []
    for cycle in range(20):
        now = START + 30 * cycle
        residual = 0.0
        if prev == MODE_IDLE and stopped is not None:
            residual = compute_residual_heat((now - stopped) / 60, "radiator", 1.0, run_minutes, SCALE, TAU)
        ctrl = _controller(
            monkeypatch,
            _room(min_off=min_off),
            now,
            {"comfort_weight": 50, "outdoor_heating_max": 15.0},
            manager=manager,
            previous_mode=prev,
            mode_on_since=on_since,
            heat_stopped_at=stopped,
            heating_system_type="radiator",
            residual_scale=SCALE,
            residual_tau=TAU,
            q_residual=residual,
            q_occupancy=1.0,
            heat_run=((now - on_since) / 60, 1.0) if prev == MODE_HEATING else None,
            target_resolver=lambda ts: TARGETS if ts < eco_from else ECO,
        )
        mode, _ = ctrl._evaluate_mpc(22.33, TARGETS if now < eco_from else ECO)
        if prev == MODE_HEATING and mode == MODE_IDLE:
            stopped, run_minutes = now, (now - on_since) / 60
        elif prev == MODE_IDLE and mode == MODE_HEATING:
            on_since = now
        modes.append(mode)
        prev = mode
    return modes


def _starts(modes: list[str]) -> int:
    return sum(a == MODE_IDLE and b == MODE_HEATING for a, b in zip(modes, modes[1:], strict=False))


def test_recorded_evening_restarts_without_a_min_off_time(monkeypatch):
    modes = _replay(monkeypatch, 0)
    assert modes[:2] == [MODE_IDLE, MODE_HEATING]
    assert _starts(modes) >= 1


def test_min_off_time_keeps_the_recorded_evening_off(monkeypatch):
    assert set(_replay(monkeypatch, 10)) == {MODE_IDLE}


@pytest.mark.parametrize(
    ("temp", "off_minutes", "expected"),
    [
        (20.6, 5, MODE_IDLE),  # cold enough to start, but still resting
        (20.6, 11, MODE_HEATING),  # rest over
        (20.6, None, MODE_HEATING),  # no known run (after a restart)
        (20.4, 5, MODE_HEATING),  # clearly too cold
    ],
)
@pytest.mark.parametrize("control_mode", ["mpc", "bangbang"])
async def test_min_off_time(monkeypatch, control_mode, temp, off_minutes, expected):
    ctrl = _controller(
        monkeypatch,
        _room(min_off=10),
        settings={"control_mode": control_mode},
        previous_mode=MODE_IDLE,
        heat_stopped_at=None if off_minutes is None else START - off_minutes * 60,
        heating_system_type="radiator",
    )
    targets = TargetTemps(heat=21.0, cool=24.0)
    if control_mode == "mpc":
        mode, _ = ctrl._evaluate_mpc(temp, targets)
    else:
        mode, _ = await ctrl.async_evaluate(temp, targets)
    assert mode == expected
    held = expected == MODE_IDLE
    assert ctrl.heat_rest_until == (START + 300 if held else None)


@pytest.mark.parametrize(
    ("temp", "minutes", "expected"),
    [
        (21.3, 15, MODE_HEATING),  # past the target, within the set 20 min
        (21.3, 21, MODE_IDLE),
        (22.1, 15, MODE_IDLE),  # hard ceiling, 1 °C past the target
    ],
)
@pytest.mark.parametrize("control_mode", ["mpc", "bangbang"])
async def test_min_run_time(monkeypatch, control_mode, temp, minutes, expected):
    ctrl = _controller(
        monkeypatch,
        _room(min_run=20),
        settings={"control_mode": control_mode},
        previous_mode=MODE_HEATING,
        mode_on_since=START - minutes * 60,
        heating_system_type="radiator",
        heat_run=(float(minutes), 1.0),
    )
    targets = TargetTemps(heat=21.0, cool=24.0)
    if control_mode == "mpc":
        mode, _ = ctrl._evaluate_mpc(temp, targets)
    else:
        mode, _ = await ctrl.async_evaluate(temp, targets)
    assert mode == expected


@pytest.mark.parametrize(
    ("minutes", "run_target", "temp", "expected"),
    [
        (2, 22.5, 22.3, MODE_HEATING),  # everybody left 2 min after the start
        (11, 22.5, 22.3, MODE_IDLE),  # min run over
        (2, 22.5, 23.6, MODE_IDLE),  # 1 °C past what the run started for
        (2, None, 22.3, MODE_IDLE),  # start unknown (after a restart): the target now counts
    ],
)
@pytest.mark.parametrize("control_mode", ["mpc", "bangbang"])
async def test_a_dropping_target_does_not_cut_the_min_run(
    monkeypatch, control_mode, minutes, run_target, temp, expected
):
    if control_mode == "bangbang" and minutes == 2:
        expected = MODE_HEATING  # Simple mode's own 10 min run has no ceiling
    room = _room(min_run=10)
    room["devices"][0]["setpoint_mode"] = "direct"
    ctrl = _controller(
        monkeypatch,
        room,
        settings={"control_mode": control_mode},
        previous_mode=MODE_HEATING,
        mode_on_since=START - minutes * 60,
        heat_run_target=run_target,
        heating_system_type="radiator",
        heat_run=(float(minutes), 1.0),
    )
    if control_mode == "mpc":
        mode, pf = ctrl._evaluate_mpc(temp, ECO)
    else:
        mode, pf = await ctrl.async_evaluate(temp, ECO)
    assert mode == expected
    if expected == MODE_HEATING and run_target is not None and temp < run_target:
        # A direct thermostat would end the run itself at the lower target
        await ctrl.async_apply(mode, ECO, power_fraction=pf, current_temp=temp)
        calls = [c.args for c in ctrl.hass.services.async_call.call_args_list]
        assert 22.5 in [data.get("temperature") for _, service, data, *_ in calls if service == "set_temperature"]


async def test_no_heat_target_ends_the_min_run(monkeypatch):
    ctrl = _controller(
        monkeypatch,
        _room(min_run=10),
        settings={"control_mode": "bangbang"},
        previous_mode=MODE_HEATING,
        mode_on_since=START - 60,
        heat_run_target=22.5,
        heating_system_type="radiator",
    )
    assert (await ctrl.async_evaluate(22.3, TargetTemps(heat=None, cool=None)))[0] == MODE_IDLE


def test_limits_do_not_apply_while_an_ac_heats_along():
    devices = _room(min_run=20, min_off=10)["devices"]
    assert mc.heat_run_limits(devices, acs_can_heat=False) == (1200.0, 600.0)
    assert mc.heat_run_limits(devices, acs_can_heat=True) == (0.0, 0.0)


def test_get_heat_run_limits():
    trv = {"entity_id": "climate.a", "type": "trv"}
    assert get_heat_run_limits([]) == (0, 0)
    assert get_heat_run_limits([trv]) == (0, 0)
    assert get_heat_run_limits([{**trv, "min_run_minutes": None, "min_off_minutes": "x"}]) == (0, 0)
    assert get_heat_run_limits([{**trv, "min_off_minutes": 5}, {**trv, "min_off_minutes": 10}]) == (0, 10)
    assert get_heat_run_limits([{**trv, "min_run_minutes": 500}]) == (60, 0)
    assert get_heat_run_limits([{**trv, "min_off_minutes": 10, "heating_system_type": "underfloor"}]) == (0, 0)
    assert get_heat_run_limits([{**trv, "type": "ac", "min_off_minutes": 10}]) == (0, 0)


def _bangbang(room: dict, T0: float, **kwargs) -> list[float]:
    model = RCModel(C=1.0, U=0.05, Q_heat=3.0, Q_cool=0.0)
    forecast = [{"target_temp": 21.0, "heat_target": 21.0, "cool_target": 24.0}] * 12
    return _simulate_bangbang(model, forecast, [5.0] * 12, T0, room, [], **kwargs)


def test_simple_mode_prediction_waits_for_the_min_off_time():
    held = _bangbang(_room(min_off=20), 20.7, heat_off_minutes=5.0)
    free = _bangbang(_room(), 20.7, heat_off_minutes=5.0)
    assert free[0] > 20.7
    assert held[2] < held[1] < held[0] < 20.7
    assert held[3] > held[2]


def test_simple_mode_prediction_keeps_the_min_run_time():
    run = {"previous_mode": MODE_HEATING, "mode_elapsed_minutes": 10.0}
    long = _bangbang(_room(min_run=30), 21.0, **run)
    assert _bangbang(_room(), 21.0, **run)[0] < 21.0
    assert long[3] > long[2] > long[1] > long[0] > 21.0
    assert long[4] < long[3]
    # Unknown start: past its min run, like the controller's
    assert _bangbang(_room(min_run=30), 21.0, previous_mode=MODE_HEATING)[0] < 21.0


def test_simple_mode_prediction_keeps_the_run_after_the_target_dropped():
    run = {"previous_mode": MODE_HEATING, "mode_elapsed_minutes": 0.0}
    held = _bangbang(_room(min_run=15), 22.4, heat_run_target=22.5, **run)
    assert held[2] > held[1] > held[0] > 22.4
    assert held[3] < held[2]
