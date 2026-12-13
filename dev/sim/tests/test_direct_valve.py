"""Direct valve control: TRVZB opening/closing degree numbers and the valve flow characteristic."""

from __future__ import annotations

import pytest
from helpers import run, scenario, world

from roommind_sim.analysis.invariants import no_commands_when_climate_off
from roommind_sim.analysis.load import RunData
from roommind_sim.analysis.metrics import _device_metrics
from roommind_sim.scenario import load_scenario_dict
from roommind_sim.world import World

OPEN = "number.d_valve_opening_degree"
CLOSE = "number.d_valve_closing_degree"


def _one(profile: str = "sonoff_trvzb", temp: float = 19.0, **dev):  # noqa: ANN003
    w = world(
        {"r": {"initial": {"temperature": temp}, "devices": [{"entity_id": "climate.d", "profile": profile, **dev}]}}
    )
    d = w.devices["climate.d"]
    d.boot_time = w.now - 3600  # past the TRVZB's start-up unavailability
    return w, d


def _heat(d, w, target: float) -> None:  # noqa: ANN001
    assert d.call("set_temperature", {"temperature": target, "hvac_mode": "heat"}, w.now).ok


def test_number_entities_named_after_the_climate_entity():
    w, d = _one()
    assert d.spec.valve_numbers() == {"opening": OPEN, "closing": CLOSE}
    assert w.valve_numbers == {OPEN: ("climate.d", "opening"), CLOSE: ("climate.d", "closing")}
    assert {OPEN, CLOSE} <= w.scn.entity_ids()
    assert (d.valve_opening_deg, d.valve_closing_deg) == (100, 100)


def test_plain_trv_has_no_number_entities():
    w, d = _one("generic_trv")
    assert d.spec.valve_numbers() == {}
    assert not w.valve_numbers
    assert not d.call("set_valve_opening_degree", {"value": 30}, w.now).ok
    assert "valve_open_deg" not in w.sample()["devices"]["climate.d"]


def test_defaults_keep_the_valve_and_room_unchanged():
    def trace(**dev):  # noqa: ANN003
        w, d = _one("generic_trv", **dev)
        out = []
        for target in (22.0, 19.5, 21.0, 18.0, 23.0):
            _heat(d, w, target)
            run(w, 3 * 3600)
            out.append((d.valve, d.t_rad, w.zones["r"].t_air, d.counters.heat_j))
        return out

    plain = trace()
    numbers = trace(capabilities={"valve_numbers": True}, valve_flow_exponent=1.0, valve_dead_zone=0.0)
    assert plain == numbers
    assert any(0.0 < v[0] < 1.0 for v in plain)


def test_pinned_degrees_hold_the_valve_regardless_of_the_setpoint():
    w, d = _one()
    assert w.valve_call(OPEN, 30, w.now).ok
    assert w.valve_call(CLOSE, 70, w.now).ok
    for target in (30.0, 5.0, 21.0):
        _heat(d, w, target)
        run(w, 600)
        assert d.valve == pytest.approx(0.3)
    sample = w.sample()["devices"]["climate.d"]
    assert (sample["valve_open_deg"], sample["valve_close_deg"], sample["valve"]) == (30, 70, 0.3)


def test_opening_degree_caps_full_demand():
    w, d = _one(temp=15.0)
    w.valve_call(OPEN, 40, w.now)
    _heat(d, w, 30.0)
    run(w, 600)
    assert d.valve == pytest.approx(0.4)


def test_off_rests_on_the_closing_degree():
    w, d = _one()
    w.valve_call(CLOSE, 80, w.now)
    d.call("set_hvac_mode", {"hvac_mode": "off"}, w.now)
    run(w, 600)
    assert d.valve == pytest.approx(0.2)
    assert d.hvac_action == "off"
    assert d.heat_output_w() > 0


def test_crossed_degrees_stay_between_both():
    w, d = _one(temp=15.0)
    w.valve_call(OPEN, 20, w.now)
    w.valve_call(CLOSE, 20, w.now)  # crossed: the position follows demand, clamped to 20..80 %
    _heat(d, w, 30.0)
    run(w, 600)
    assert d.valve == pytest.approx(0.8)
    d.call("set_hvac_mode", {"hvac_mode": "off"}, w.now)
    run(w, 600)
    assert d.valve == pytest.approx(0.2)


def test_flow_exponent_and_dead_zone():
    w, d = _one("generic_trv", valve_flow_exponent=0.5, valve_dead_zone=0.1)
    for valve, share in ((0.0, 0.0), (0.1, 0.0), (0.55, 0.5**0.5), (1.0, 1.0)):
        d.valve = valve
        assert d.flow_share() == pytest.approx(share)


def test_dead_zone_blocks_heat_below_it():
    w, d = _one("generic_trv", valve_dead_zone=0.5, capabilities={"valve_numbers": True})
    w.valve_call("number.d_valve_opening_degree", 40, w.now)
    _heat(d, w, 30.0)
    run(w, 1800)
    assert d.valve == pytest.approx(0.4)
    assert d.water_draw_w == 0.0
    assert not d.active


def test_degrees_persist():
    w, d = _one()
    w.valve_call(OPEN, 35, w.now)
    w.valve_call(CLOSE, 90, w.now)
    snap = w.snapshot()
    w2 = World(w.scn)
    w2.restore(snap)
    d2 = w2.devices["climate.d"]
    assert (d2.valve_opening_deg, d2.valve_closing_deg) == (35, 90)


def test_set_is_rejected_while_the_trv_is_unavailable():
    w, d = _one()
    d.boot_time = w.now  # TRVZB: unavailable for 40 s after HA start
    run(w, 10)
    assert not w.is_available(OPEN, w.now)
    res = w.valve_call(OPEN, 30, w.now)
    assert res.status == "rejected:unavailable"
    assert d.valve_opening_deg == 100
    run(w, 60)
    assert w.is_available(OPEN, w.now)
    assert w.valve_call(OPEN, 30, w.now).status == "accepted"
    assert w.valve_call(OPEN, 30, w.now).status == "accepted:no_change"


def test_lost_valve_writes_are_taken_but_never_reach_the_trv():
    """Zigbee2MQTT publishes the write and the delivery fails silently (#640)."""
    w, d = _one(quirks=[{"type": "lost_valve_writes", "after_s": 7200, "for_s": 1800}])
    assert w.valve_call(OPEN, 9, w.now).status == "accepted"
    run(w, 3600)
    assert w.valve_call(OPEN, 100, w.now).status == "accepted:no_change"
    assert w.valve_call(CLOSE, 0, w.now).ok
    assert (d.valve_opening_deg, d.valve_closing_deg) == (9, 100)
    run(w, 1800)
    assert w.valve_call(OPEN, 100, w.now).status == "accepted"
    assert d.valve_opening_deg == 100


def test_valve_writes_can_fail_with_an_error_626():
    """ZHA waits for the answer: the write fails instead of being lost silently."""
    w, d = _one(quirks=[{"type": "lost_valve_writes", "after_s": 7200, "for_s": 1800, "error": "zigbee timeout"}])
    assert w.valve_call(OPEN, 9, w.now).status == "accepted"
    run(w, 3600)
    result = w.valve_call(OPEN, 100, w.now)
    assert not result.ok and "zigbee timeout" in result.status
    assert d.valve_opening_deg == 9
    run(w, 1800)
    assert w.valve_call(OPEN, 100, w.now).ok
    assert d.valve_opening_deg == 100


def test_numbers_change_with_the_device_state():
    w, d = _one()
    assert {OPEN, CLOSE} <= w.step(10, w.now + 10)


def test_unknown_number_entity():
    w, _ = _one()
    assert w.valve_call("number.nope", 10, w.now).reason == "unknown_entity"


def _metrics_run(commands: list[dict], valves: list[float], rooms: dict | None = None) -> RunData:
    devices = [
        {"entity_id": "climate.d", "profile": "sonoff_trvzb"},
        {"entity_id": "climate.k", "profile": "generic_boiler"},
    ]
    scn = load_scenario_dict(scenario({"r": {"devices": devices}}, duration="1d"))
    step = 86400 / (len(valves) - 1)
    samples = [
        {
            "t": scn.start + i * step,
            "devices": {
                "climate.d": {"active": False, "heat_w": 0, "electric_w": 0, "valve": v},
                "climate.k": {"active": False, "heat_w": 0, "electric_w": 0},
            },
        }
        for i, v in enumerate(valves)
    ]
    events = [{"type": "command", "t": scn.start + 60 * i, **c} for i, c in enumerate(commands)]
    return RunData(None, scn, samples, [], events, scn.start + 86400, {"rooms": rooms or {}})  # type: ignore[arg-type]


def test_valve_metrics():
    cmd = {"service": "set_value", "data": {"value": 30.0}, "result": "accepted"}
    run_data = _metrics_run(
        [{"entity_id": OPEN, **cmd}, {"entity_id": CLOSE, **cmd}, {"entity_id": OPEN, **cmd}],
        [0.0, 0.5, 0.2, 1.0, 1.0],
    )
    m = {eid: _device_metrics(run_data, eid, 24.0) for eid in ("climate.d", "climate.k")}
    assert m["climate.d"]["valve_travel_per_day"] == pytest.approx(1.6)
    assert m["climate.d"]["valve_commands_per_hour"] == pytest.approx(round(3 / 24, 2))
    assert m["climate.d"]["commands"] == 0
    assert m["climate.k"]["valve_travel_per_day"] is None
    assert m["climate.k"]["valve_commands_per_hour"] is None
    assert list(m["climate.k"]) == list(m["climate.d"])


def test_valve_commands_count_when_climate_is_off():
    cmd = {"entity_id": OPEN, "service": "set_value", "data": {"value": 0.0}, "result": "accepted"}
    run_data = _metrics_run([cmd], [0.0, 0.0], rooms={"r": {"climate_control_enabled": False}})
    assert len(no_commands_when_climate_off(run_data)) == 1


def test_handing_the_valve_back_is_allowed_when_climate_is_off():
    cmd = {"entity_id": OPEN, "service": "set_value", "data": {"value": 100}, "result": "accepted"}
    run_data = _metrics_run([cmd], [0.0, 0.0], rooms={"r": {"climate_control_enabled": False}})
    assert no_commands_when_climate_off(run_data) == []


def test_trv_zbt_names_its_numbers_like_zigbee2mqtt_and_starts_closed_while_idle():
    w, d = _one("sonoff_trv_zbt")
    assert d.spec.valve_numbers() == {
        "opening": "number.d_heating_valve_position",
        "closing": "number.d_idle_valve_position",
    }
    assert (d.valve_opening_deg, d.valve_closing_deg) == (100, 0)
    assert d.call("set_hvac_mode", {"hvac_mode": "off"}, w.now).ok
    run(w, 600)
    assert d.valve == pytest.approx(0.0)


def test_trv_zbt_idle_position_100_keeps_the_valve_open_in_off():
    """#482: the TRVZB's hand-back (both 100) opens a TRV-ZBT fully while it idles."""
    w, d = _one("sonoff_trv_zbt")
    assert w.valve_call("number.d_idle_valve_position", 100, w.now).ok
    assert d.call("set_hvac_mode", {"hvac_mode": "off"}, w.now).ok
    run(w, 600)
    assert d.valve == pytest.approx(1.0)


def test_trv_zbt_both_positions_at_x_pin_the_valve():
    w, d = _one("sonoff_trv_zbt")
    w.valve_call("number.d_heating_valve_position", 30, w.now)
    w.valve_call("number.d_idle_valve_position", 30, w.now)
    for target in (30.0, 5.0):
        _heat(d, w, target)
        run(w, 600)
        assert d.valve == pytest.approx(0.3)


PI = "number.d_pi_heating_demand"
VP = "number.d_valve_position"


def test_bth_ra_has_one_valve_position_entity():
    w, d = _one("bosch_bth_ra")
    assert d.spec.valve_numbers() == {"opening": PI}
    assert w.valve_numbers == {PI: ("climate.d", "opening")}
    assert not d.call("set_valve_closing_degree", {"value": 30}, w.now).ok


def test_bth_ra_written_position_holds_15_min_then_its_controller_takes_over():
    """#566: the boost setpoint opens the valve fully once the write has timed out."""
    w, d = _one("bosch_bth_ra")
    _heat(d, w, 30.0)
    assert w.valve_call(PI, 30, w.now).ok
    run(w, 840)
    assert d.valve == pytest.approx(0.3)
    run(w, 300)
    assert d.valve > 0.9
    assert d.valve_opening_deg == 100


def test_bth_ra_a_write_again_restarts_the_hold():
    w, d = _one("bosch_bth_ra")
    _heat(d, w, 30.0)
    for _ in range(3):
        assert w.valve_call(PI, 30, w.now).ok
        run(w, 600)
    assert d.valve == pytest.approx(0.3)


def test_bth_ra_written_position_survives_the_trv_being_off():
    w, d = _one("bosch_bth_ra")
    assert w.valve_call(PI, 30, w.now).ok
    assert d.call("set_hvac_mode", {"hvac_mode": "off"}, w.now).ok
    run(w, 600)
    assert d.valve == pytest.approx(0.3)
    run(w, 600)
    assert d.valve == pytest.approx(0.0)


def test_shelly_ble_refuses_a_position_while_on_and_keeps_it_while_off():
    w, d = _one("shelly_trv_ble")
    assert d.spec.valve_numbers() == {"opening": VP}
    _heat(d, w, 30.0)
    assert not w.valve_call(VP, 30, w.now).ok
    assert d.call("set_hvac_mode", {"hvac_mode": "off"}, w.now).ok
    assert w.valve_call(VP, 30, w.now).ok
    run(w, 3 * 3600)
    assert d.valve == pytest.approx(0.3)
    _heat(d, w, 30.0)
    run(w, 600)
    assert d.valve > 0.9


def test_single_position_persists():
    w, d = _one("bosch_bth_ra")
    w.valve_call(PI, 35, w.now)
    state = d._model_state()
    d.valve_written = None
    d._restore_model_state(state)
    assert (d.valve_written, d.valve_opening_deg) == (35, 35)
