"""Device battery (#229): `battery_pct` adds a battery sensor on the device; `at()` in checks."""

from __future__ import annotations

from helpers import run, scenario, world

from roommind_sim.scenario import load_scenario_dict

TRV = "climate.bad_trv"
BATTERY = "sensor.bad_trv_battery"


def _bath(**dev):  # noqa: ANN003
    return world({"bad": {"devices": [{"entity_id": TRV, "profile": "generic_trv", **dev}]}})


def test_battery_param_adds_a_sensor_named_after_the_device():
    w = _bath(battery_pct=80)
    assert w.devices[TRV].spec.battery_entity() == BATTERY
    assert w.batteries == {BATTERY: TRV}


def test_without_the_param_there_is_no_battery():
    w = _bath()
    assert w.devices[TRV].spec.battery_entity() is None
    assert w.batteries == {}


def test_sim_param_lowers_it_and_every_step_writes_it():
    w = _bath(battery_pct=80)
    w.apply_action("sim.param", {"path": f"device.{TRV}.battery_pct", "value": 12}, w.now)
    assert w.devices[TRV].spec.params["battery_pct"] == 12
    assert BATTERY in w.step(10.0, w.now + 10)


def test_battery_is_unavailable_with_its_device():
    w = _bath(battery_pct=80)
    assert w.is_available(BATTERY, w.now)
    w.apply_action("entity.unavailable", {"entity_id": TRV}, w.now)
    assert not w.is_available(BATTERY, w.now)
    run(w, 60)
    w.apply_action("entity.available", {"entity_id": TRV}, w.now)
    assert w.is_available(BATTERY, w.now)


def test_check_reads_the_live_state_at_another_time():
    from roommind_sim.analysis.evaluate import _check
    from roommind_sim.analysis.load import RunData

    scn = load_scenario_dict(scenario({"bad": {"devices": [{"entity_id": TRV, "profile": "generic_trv"}]}}))
    t0 = scn.start
    observer = [
        {"t": t0, "rooms": {"bad": {"n_observations": 5, "battery": []}}},
        {"t": t0 + 3600, "rooms": {"bad": {"n_observations": 5, "battery": [{"state": "low", "level": 12}]}}},
    ]
    data = RunData(None, scn, [], observer, [], t0 + 7200, {})  # type: ignore[arg-type]
    expr = "room.bad.n_observations == at('+0d00h').bad.n_observations and room.bad.battery[0]['level'] == 12"
    assert _check(data, {"check": expr, "at": "+0d01h"})["passed"]
    assert not _check(data, {"check": "at('+0d00h').bad.battery[0]['level'] == 12", "at": "+0d01h"})["passed"]
