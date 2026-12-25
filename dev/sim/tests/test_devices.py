"""Device models and quirks from the issue tracker."""

from __future__ import annotations

import pytest
from helpers import run, world

from roommind_sim.devices.base import DeviceEnv


def _one(profile: str, temp: float = 20.0, **dev):  # noqa: ANN003
    w = world(
        {"r": {"initial": {"temperature": temp}, "devices": [{"entity_id": "climate.d", "profile": profile, **dev}]}}
    )
    return w, w.devices["climate.d"]


def test_dyson_rejects_its_own_max_temp_396():
    w, d = _one("dyson_hp")
    assert d.max_temp == 37
    res = d.call("set_temperature", {"temperature": 37, "hvac_mode": "heat"}, w.now)
    assert not res.ok and "274-310" in res.reason
    assert d.call("set_temperature", {"temperature": 36}, w.now).ok


def test_sonoff_rejects_zero_162():
    w, d = _one("sonoff_trvzb")
    assert not d.call("set_temperature", {"temperature": 0}, w.now).ok
    assert d.counters.rejected == 1


def test_a_silent_refusal_keeps_the_setpoint_without_error_619():
    w, d = _one("generic_split_ac", quirks=[{"type": "reject_values", "values": [16], "silent": True}])
    d.call("set_temperature", {"temperature": 29, "hvac_mode": "heat"}, w.now)
    res = d.call("set_temperature", {"temperature": 16}, w.now + 1)
    assert res.ok and not res.changed
    assert d.target == 29 and d.counters.rejected == 0


def test_a_floor_per_mode_below_the_reported_min_temp_624():
    w, d = _one(
        "generic_split_ac",
        capabilities={"min_temp": 8},
        quirks=[{"type": "reject_values", "mode_min": {"cool": 16}, "silent": True}],
    )
    assert d.limits()[0] == 8
    d.call("set_temperature", {"temperature": 24, "hvac_mode": "cool"}, w.now)
    assert d.call("set_temperature", {"temperature": 8}, w.now + 1).ok
    assert d.target == 24
    d.call("set_temperature", {"temperature": 10, "hvac_mode": "heat"}, w.now + 2)
    assert d.target == 10 and d.hvac_mode == "heat"


def test_a_push_integration_reports_only_changes_628():
    w, d = _one(
        "generic_split_ac",
        quirks=[
            {"type": "no_state_feedback", "beep_per_command": False},
            {"type": "reject_values", "mode_min": {"heat": 18}, "validation": True},
            {"type": "report_on_change"},
        ],
    )
    assert d.reports(w.now)
    assert not d.reports(w.now + 30)
    d.call("set_temperature", {"temperature": 20, "hvac_mode": "heat"}, w.now + 60)
    assert d.reports(w.now + 60)
    res = d.call("set_temperature", {"temperature": 16}, w.now + 90)
    assert not res.ok and res.invalid
    assert not d.reports(w.now + 90)
    assert not d.reports(w.now + 900)


def test_midea_set_temperature_right_after_mode_turns_off_337():
    w, d = _one("midea_ac_lan")
    d.call("set_hvac_mode", {"hvac_mode": "cool"}, w.now)
    d.call("set_temperature", {"temperature": 22}, w.now + 1)
    assert d.hvac_mode == "off"
    d.call("set_hvac_mode", {"hvac_mode": "cool"}, w.now + 10)
    d.call("set_temperature", {"temperature": 22}, w.now + 20)
    assert d.hvac_mode == "cool"


def test_ir_ac_beeps_on_every_frame_416():
    w, d = _one("broadlink_ir_ac")
    for i in range(5):
        d.call("set_temperature", {"temperature": 22, "hvac_mode": "heat"}, w.now + i * 30)
    assert d.counters.beeps == 5
    assert d.attributes(w.now)["current_temperature"] is None


def test_homematic_duty_cycle_317():
    w, d = _one("homematic_ip_trv")
    results = [d.call("set_temperature", {"temperature": 20 + (i % 2)}, w.now + i) for i in range(35)]
    assert sum(not r.ok for r in results) == 5
    assert d.call("set_temperature", {"temperature": 19}, w.now + 3700).ok


def test_duty_cycle_refused_frames_cost_airtime_626():
    quirks = [{"type": "duty_cycle", "budget_per_hour": 2, "charge_rejected": True}]
    w, d = _one("generic_trv", quirks=quirks)
    assert d.call("set_hvac_mode", {"hvac_mode": "off"}, w.now).ok
    assert d.call("set_hvac_mode", {"hvac_mode": "heat"}, w.now + 10).ok
    assert not d.call("set_hvac_mode", {"hvac_mode": "off"}, w.now + 3000).ok
    # the first frame aged out, the refused one at +3000 still counts
    assert not d.call("set_hvac_mode", {"hvac_mode": "off"}, w.now + 3605).ok
    assert d.call("set_hvac_mode", {"hvac_mode": "off"}, w.now + 6700).ok


def test_state_lag_shows_old_state():
    w, d = _one("daikin_ac")
    d.call("set_hvac_mode", {"hvac_mode": "cool"}, w.now)
    assert d.state(w.now + 5) == "off"
    assert d.state(w.now + 60) == "cool"


def test_battery_trv_goes_offline_when_held_off_183():
    w, d = _one("battery_trv_deep_sleep")
    d.call("set_hvac_mode", {"hvac_mode": "off"}, w.now)
    run(w, 1900)
    assert not d.available and d.state(w.now) == "unavailable"
    assert not d.call("set_hvac_mode", {"hvac_mode": "heat"}, w.now).ok


def test_lost_off_shows_off_while_the_trv_heats_on():
    w, d = _one("tuya_trv_lost_off", temp=19.0)
    w.ha_started(w.now)
    run(w, 30)
    d.call("set_temperature", {"temperature": 34.5, "hvac_mode": "heat"}, w.now)
    d.call("set_temperature", {"temperature": 5.0}, w.now)
    d.call("set_hvac_mode", {"hvac_mode": "off"}, w.now)
    assert d.state(w.now) == "off"  # first off before after_s goes through
    d.call("set_temperature", {"temperature": 34.5, "hvac_mode": "heat"}, w.now)
    run(w, 108000)
    d.call("set_temperature", {"temperature": 5.0}, w.now)
    d.call("set_hvac_mode", {"hvac_mode": "off"}, w.now)
    run(w, 120)
    attrs = d.attributes(w.now)
    assert d.state(w.now) == "off" and attrs["temperature"] == 5.0
    assert d.hvac_mode == "heat" and d.target == 34.5 and attrs["hvac_action"] == "heating"
    run(w, 2220)
    assert d.attributes(w.now)["temperature"] == 34.5 and d.state(w.now) == "off"
    d.call("set_hvac_mode", {"hvac_mode": "off"}, w.now)
    assert d.hvac_mode == "off" and d.state(w.now) == "off"
    assert d.attributes(w.now)["hvac_mode"] == "off"


def test_lost_off_ends_when_the_trv_is_switched_on():
    w, d = _one("tuya_trv_lost_off", temp=19.0)
    w.ha_started(w.now)
    run(w, 108030)
    d.call("set_temperature", {"temperature": 34.5, "hvac_mode": "heat"}, w.now)
    d.call("set_hvac_mode", {"hvac_mode": "off"}, w.now)
    assert d.state(w.now) == "off" and d.hvac_mode == "heat"
    # Unchanged on the device, still the integration shows it in heat again
    d.call("set_temperature", {"temperature": 34.5, "hvac_mode": "heat"}, w.now)
    assert d.state(w.now) == "heat" and d.attributes(w.now)["hvac_mode"] == "heat"


def test_sonoff_unavailable_after_ha_start():
    w, d = _one("sonoff_trvzb")
    w.ha_started(w.now)
    run(w, 20)
    assert not d.available
    run(w, 60)
    assert d.available


def test_ecobee_fahrenheit_range_and_whole_degrees():
    w, d = _one("ecobee", temp=18.0)
    assert d.unit == "F" and d.range_setpoint
    d.call("set_temperature", {"target_temp_low": 70, "target_temp_high": 76, "hvac_mode": "heat_cool"}, w.now)
    attrs = d.attributes(w.now)
    assert attrs["target_temp_low"] == 70 and attrs["temperature"] is None
    assert attrs["current_temperature"] == round(attrs["current_temperature"])
    run(w, 60)
    assert d.running_mode == "heat"  # 18 °C = 64.4 °F < 70 °F


def test_furnace_heat_output_lags_the_burner_610():
    w, d = _one("ecobee_homekit", temp=18.0, heat_output_tau_s=90, defrost_interval_s=0)
    d.call("set_temperature", {"temperature": 30, "hvac_mode": "heat"}, w.now)
    run(w, 30)
    assert d.running_mode == "heat"
    assert 0 < d.lagged_heat_w < 0.5 * d.spec.params["heat_capacity_w"]  # exchanger still warming up
    run(w, 600)
    d.call("set_hvac_mode", {"hvac_mode": "off"}, w.now)
    run(w, 60)
    assert d.running_mode is None
    assert d.lagged_heat_w > 0.3 * d.spec.params["heat_capacity_w"]  # blower run-on and duct heat


def test_split_ac_holds_internal_min_run_and_reads_warm_while_heating():
    w, d = _one("generic_split_ac", temp=20.5)
    d.call("set_temperature", {"temperature": 21, "hvac_mode": "heat"}, w.now)
    run(w, 30)
    assert d.running_mode == "heat"
    run(w, 120)
    assert d.sensor_c >= 21.5  # return-air offset while heating
    assert d.running_mode == "heat"  # internal min run, although the sensor is past the setpoint
    run(w, 300)
    assert d.running_mode is None
    assert d.counters.starts == 1


def test_split_ac_throttles_to_minimum_past_its_setpoint():
    w, d = _one("generic_split_ac", temp=21.0)
    d.call("set_temperature", {"temperature": 22, "hvac_mode": "heat"}, w.now)
    run(w, 160)
    assert d.running_mode == "heat" and d.sensor_c > 22
    assert d.modulation == pytest.approx(0.3)


def test_split_ac_return_air_offset_builds_up_and_fades():
    w, d = _one("generic_split_ac", temp=17.0)
    d.call("set_temperature", {"temperature": 30, "hvac_mode": "heat"}, w.now)
    run(w, 20)
    assert 0 < d.sensor_offset_k < 0.5
    run(w, 900)
    assert d.sensor_offset_k == pytest.approx(1.5, abs=0.05)
    d.call("set_hvac_mode", {"hvac_mode": "off"}, w.now)
    run(w, 60)
    assert 0.5 < d.sensor_offset_k < 1.5


def test_split_ac_idle_offset_reads_the_warm_layer_once_stopped():
    w, d = _one("generic_split_ac", temp=26.0, sensor_offset_cool_k=1.0, sensor_offset_idle_k=2.0)
    run(w, 900)
    assert d.running_mode is None
    assert d.sensor_offset_k == pytest.approx(2.0, abs=0.05)
    d.call("set_temperature", {"temperature": 20, "hvac_mode": "cool"}, w.now)
    run(w, 900)
    assert d.running_mode == "cool"
    assert d.sensor_offset_k == pytest.approx(1.0, abs=0.05)


def test_split_ac_cooling_dehumidifies():
    w, d = _one("generic_split_ac", temp=28.0)
    w.zones["r"].set_initial(28.0, 70.0)
    rh0 = w.zones["r"].x
    d.call("set_temperature", {"temperature": 22, "hvac_mode": "cool"}, w.now)
    run(w, 1800)
    assert w.zones["r"].x < rh0
    assert d.coil_water_kg > 0
    assert d.electric_w() > 100


def test_boiler_off_means_no_radiator_heat():
    w = world(
        {
            "r": {
                "initial": {"temperature": 18.0},
                "devices": [
                    {"entity_id": "climate.trv", "profile": "generic_trv"},
                    {"entity_id": "climate.boiler", "profile": "generic_boiler"},
                ],
            }
        }
    )
    trv, boiler = w.devices["climate.trv"], w.devices["climate.boiler"]
    trv.call("set_temperature", {"temperature": 22, "hvac_mode": "heat"}, w.now)
    run(w, 900)
    assert trv.heat_output_w() < 20 and not boiler.active
    boiler.call("set_hvac_mode", {"hvac_mode": "heat"}, w.now)
    run(w, 900)
    assert trv.heat_output_w() > 300 and boiler.active
    assert boiler.electric_w() > 300  # fuel, from the draw of the served TRV


def test_snapshot_restore_roundtrip():
    w, d = _one("homematic_ip_trv")
    d.call("set_temperature", {"temperature": 22, "hvac_mode": "heat"}, w.now)
    run(w, 1200)
    snap = w.snapshot()
    w2, _ = _one("homematic_ip_trv")
    w2.restore(snap)
    run(w, 600)
    run(w2, 600)
    assert abs(w.zones["r"].t_air - w2.zones["r"].t_air) < 1e-9
    assert w2.devices["climate.d"].quirks[0].sent


def test_split_ac_output_ramps_up_after_the_compressor_starts():
    w, d = _one("generic_split_ac", temp=28.0, capacity_tau_s=75)
    d.call("set_temperature", {"temperature": 16, "hvac_mode": "cool"}, w.now)
    run(w, 80)
    assert d.running_mode == "cool" and d.modulation == pytest.approx(1.0)
    assert 0.55 < d.output < 0.7  # first-order lag: ~63 % after one time constant
    run(w, 600)
    assert d.output > 0.99


def test_split_ac_coil_stops_cooling_once_switched_off():
    w, d = _one("generic_split_ac", temp=28.0, capacity_tau_s=75)
    d.call("set_temperature", {"temperature": 16, "hvac_mode": "cool"}, w.now)
    run(w, 600)
    d.call("set_hvac_mode", {"hvac_mode": "off"}, w.now)
    run(w, 10)
    assert d.output == 0.0


def test_split_ac_waits_for_its_restart_delay():
    w, d = _one("generic_split_ac", temp=28.0, min_off_s=180)
    d.call("set_temperature", {"temperature": 16, "hvac_mode": "cool"}, w.now)
    run(w, 300)
    d.call("set_hvac_mode", {"hvac_mode": "off"}, w.now)
    run(w, 30)
    d.call("set_hvac_mode", {"hvac_mode": "cool"}, w.now)
    run(w, 60)
    assert d.running_mode is None and d.hvac_action == "idle"
    run(w, 120)
    assert d.running_mode == "cool"
    assert d.counters.starts == 2


def test_heating_curve_supply():
    from roommind_sim.devices.models import curve_supply_c

    assert curve_supply_c({}, -12.0, 55.0) == pytest.approx(55.0)
    assert curve_supply_c({}, 4.0, 55.0) == pytest.approx(40.0)
    assert curve_supply_c({}, 25.0, 55.0) == pytest.approx(25.0)
    assert curve_supply_c({"heating_curve": False}, 10.0, 55.0) == pytest.approx(55.0)
    assert curve_supply_c({"supply_temp_c": 35, "supply_foot_c": 24}, -12.0, 35.0) == pytest.approx(35.0)


def _radiator_output(outdoor: float, **dev):  # noqa: ANN003
    w = world(
        {
            "r": {
                "initial": {"temperature": 20.0},
                "devices": [{"entity_id": "climate.d", "profile": "generic_trv", **dev}],
            }
        },
        weather={"profile": "temperate", "fixed": {"temperature": outdoor, "cloud": 100.0, "humidity": 80.0}},
    )
    d = w.devices["climate.d"]
    d.call("set_temperature", {"temperature": 30, "hvac_mode": "heat"}, w.now)
    run(w, 3600)
    return d.heat_output_w(), d._size(DeviceEnvStub(w.zones["r"])) * d._design_dt(), w.zones["r"].t_air


class DeviceEnvStub:
    def __init__(self, zone):  # noqa: ANN001
        self.zone = zone


def test_radiator_keeps_its_design_output_and_follows_the_curve_in_mild_weather():
    cold, design_w, room = _radiator_output(-12.0)
    # at the design point the warmed-up open radiator gives its rated output (the room warms a little)
    assert 0.95 * design_w < cold <= design_w * 1.02
    assert room > 20.0
    mild, _, _ = _radiator_output(10.0)
    fixed, _, _ = _radiator_output(10.0, heating_curve=False)
    # 33 °C supply instead of 55 °C: a third of the output, not two thirds as with a linear radiator
    assert mild < 0.4 * cold
    assert fixed > 0.85 * cold


def _split_heating(outdoor: float, humidity: float, **dev):  # noqa: ANN003
    w = world(
        {
            "r": {
                "initial": {"temperature": 15.0},
                "devices": [{"entity_id": "climate.d", "profile": "generic_split_ac", **dev}],
            }
        },
        weather={"profile": "temperate", "fixed": {"temperature": outdoor, "cloud": 100.0, "humidity": humidity}},
    )
    d = w.devices["climate.d"]
    d.call("set_temperature", {"temperature": 30, "hvac_mode": "heat"}, w.now)
    cold = []
    run(w, 3 * 3600, every=lambda w_, t: cold.append(d.active and d.heat_output_w() < 1))
    return d, sum(cold) * 10


def test_split_ac_defrosts_in_humid_cold_but_not_in_mild_or_dry_air():
    d, cold_s = _split_heating(1.0, 90.0)
    # 45 min of heating per 5 min defrost: three to four defrosts in three hours
    assert 900 <= cold_s <= 1300
    assert d.hvac_action == "heating" or d.hvac_action == "idle"
    assert _split_heating(10.0, 90.0)[1] == 0
    assert _split_heating(1.0, 50.0)[1] == 0
    assert _split_heating(1.0, 90.0, defrost_interval_s=0)[1] == 0


def test_split_ac_max_output_caps_the_eco_mode():
    w, d = _one("generic_split_ac", 28.0, max_output=0.35)
    d.call("set_temperature", {"temperature": 16, "hvac_mode": "cool"}, w.now)
    run(w, 600)
    assert d.modulation == pytest.approx(0.35)


def test_tado_x_falls_back_to_its_setpoint_after_switching_on():
    w, d = _one("tado_x_matter")
    d.call("set_hvac_mode", {"hvac_mode": "off"}, w.now)
    d.call("set_temperature", {"temperature": 5}, w.now)
    d.call("set_hvac_mode", {"hvac_mode": "heat"}, w.now)
    d.call("set_temperature", {"temperature": 29, "hvac_mode": "heat"}, w.now)
    assert d.target == 29
    run(w, 10)
    assert d.hvac_mode == "heat" and d.target == 5
    d.call("set_temperature", {"temperature": 29}, w.now)
    run(w, 10)
    assert d.target == 29


def test_zha_trvzb_shows_the_written_setpoint_then_its_own_589():
    w, d = _one("sonoff_trvzb_zha")
    assert d.step_size is None and d.attributes(w.now)["target_temp_step"] is None
    d.call("set_temperature", {"temperature": 23.9, "hvac_mode": "heat"}, w.now)
    assert d.target == 23.5 and d.attributes(w.now)["temperature"] == 23.9
    run(w, 70)
    assert d.attributes(w.now)["temperature"] == 23.5
    d.call("set_temperature", {"temperature": 21.0}, w.now)
    w.apply_action("device.manual", {"entity_id": "climate.d", "temperature": 22.5}, w.now)
    assert d.attributes(w.now)["temperature"] == 22.5


def test_daikin_reads_back_the_setpoint_it_holds_620():
    w, d = _one(
        "generic_split_ac", capabilities={"min_temp": 7, "max_temp": 35}, quirks=[{"type": "setpoint_limit", "max": 31}]
    )
    d.call("set_temperature", {"temperature": 34, "hvac_mode": "heat"}, w.now)
    assert d.target == 31 and d.attributes(w.now)["temperature"] == 31
    d.call("set_temperature", {"temperature": 24}, w.now)
    assert d.target == 24


def test_gree_shows_the_sent_setpoint_then_the_one_it_keeps_617():
    w, d = _one(
        "generic_split_ac",
        capabilities={"min_temp": 8},
        quirks=[{"type": "setpoint_limit", "min": 16, "report_after_s": 60}],
    )
    d.call("set_temperature", {"temperature": 8}, w.now)
    d.call("set_hvac_mode", {"hvac_mode": "off"}, w.now)
    assert d.target == 16 and d.attributes(w.now)["temperature"] == 8
    run(w, 70)
    assert d.attributes(w.now)["temperature"] == 16


def test_device_hang_lasts_its_duration_and_survives_a_restart_567():
    w, _ = _one("generic_trv")
    w.apply_action("device.hang", {"entity_id": "climate.d", "for": 600}, w.now)
    assert w.hang_remaining("climate.d", w.now) == 600
    assert w.hang_remaining("climate.d", w.now + 599) == 1
    assert w.hang_remaining("climate.d", w.now + 600) == 0
    w2, _ = _one("generic_trv")
    w2.restore(w.snapshot())
    assert w2.hang_remaining("climate.d", w.now) == 600


def test_device_hang_needs_a_duration_and_a_device_567():
    from roommind_sim.world import WorldError

    w, _ = _one("generic_trv")
    with pytest.raises(WorldError):
        w.apply_action("device.hang", {"entity_id": "climate.d"}, w.now)
    with pytest.raises(WorldError):
        w.apply_action("device.hang", {"entity_id": "climate.none", "for": 60}, w.now)


def _boiler_house(**boiler):  # noqa: ANN003
    return world(
        {
            "r": {
                "initial": {"temperature": 18.0},
                "devices": [
                    {"entity_id": "climate.trv", "profile": "generic_trv"},
                    {"entity_id": "climate.boiler", "profile": "generic_boiler", "initial_mode": "heat", **boiler},
                ],
                "sensors": {"supply": {"entity_id": "sensor.flow", "device": "climate.boiler"}},
            }
        }
    )


def test_supply_sensor_reports_the_boiler_water_251():
    w = _boiler_house()
    trv, boiler = w.devices["climate.trv"], w.devices["climate.boiler"]
    trv.call("set_temperature", {"temperature": 22, "hvac_mode": "heat"}, w.now)
    run(w, 900)
    assert w.sensors["sensor.flow"].value == pytest.approx(boiler.t_water, abs=0.6)
    assert boiler.t_water > 40


def test_demand_controlled_supply_follows_the_most_open_valve_251():
    w = _boiler_house(supply_control="demand", supply_min_c=30)
    trv, boiler = w.devices["climate.trv"], w.devices["climate.boiler"]
    run(w, 900)
    assert boiler.t_water == pytest.approx(30, abs=1)  # no valve open: minimum
    trv.call("set_temperature", {"temperature": 25, "hvac_mode": "heat"}, w.now)
    run(w, 900)
    assert boiler.t_water > 40  # wide open: towards the curve


def test_a_room_thermostat_modulates_the_boiler_by_its_own_gap_642():
    w = _boiler_house(supply_control="thermostat", supply_min_c=30, modulation_band_k=3.0, heating_curve=False)
    trv, boiler = w.devices["climate.trv"], w.devices["climate.boiler"]
    trv.call("set_temperature", {"temperature": 25, "hvac_mode": "heat"}, w.now)
    room = boiler.sensor_c if boiler.sensor_c is not None else 20.0
    boiler.call("set_temperature", {"temperature": round(room) + 6}, w.now)
    run(w, 900)
    assert boiler.hvac_action == "heating" and boiler.t_water > 50
    assert boiler.sensor_c == pytest.approx(w.zones[boiler.spec.room].t_air, abs=0.1)
    boiler.call("set_temperature", {"temperature": 5}, w.now)
    run(w, 1800)
    assert boiler.hvac_action == "idle" and boiler.t_water < 35


def test_supply_sensor_needs_a_boiler_251():
    with pytest.raises(ValueError, match="boiler"):
        world({"r": {"devices": [], "sensors": {"supply": {"entity_id": "sensor.flow", "device": "climate.none"}}}})


def test_netatmo_heat_is_a_boost_and_a_setpoint_manual_562():
    w, d = _one("netatmo_valve")
    assert d.spec.capabilities["integration"] == "netatmo"
    d.call("set_temperature", {"temperature": 21}, w.now)
    assert (d.state(w.now), d.target) == ("auto", 21)
    d.call("set_hvac_mode", {"hvac_mode": "heat"}, w.now)
    d.call("set_temperature", {"temperature": 21, "hvac_mode": "heat"}, w.now)
    assert (d.state(w.now), d.target) == ("auto", 21)
    run(w, 90)
    assert (d.state(w.now), d.target) == ("heat", 30)
    d.call("set_temperature", {"temperature": 20}, w.now)
    assert (d.state(w.now), d.target) == ("auto", 20)


def test_eurotronic_heat_is_a_boost_and_auto_plain_heating_687():
    w, d = _one("eurotronic_spzb0001")
    d.call("set_temperature", {"temperature": 21, "hvac_mode": "heat"}, w.now)
    assert (d.state(w.now), d.target) == ("auto", 21)
    d.call("set_hvac_mode", {"hvac_mode": "heat"}, w.now)
    d.call("set_temperature", {"temperature": 34, "hvac_mode": "heat"}, w.now)  # more than it takes (#688)
    assert (d.state(w.now), d.target) == ("heat", 30)
    run(w, 1000)
    assert (d.state(w.now), d.target) == ("auto", 21)
    d.call("set_hvac_mode", {"hvac_mode": "heat"}, w.now)
    d.call("set_temperature", {"temperature": 20}, w.now)
    assert (d.state(w.now), d.target) == ("auto", 20)
    d.call("set_hvac_mode", {"hvac_mode": "off"}, w.now)
    d.call("set_temperature", {"temperature": 22}, w.now)
    assert d.state(w.now) == "off"


def _ducted(served: object) -> tuple:
    rooms = {
        "kueche": {
            "devices": [
                {"entity_id": "climate.ofen", "profile": "ecobee", "defrost_interval_s": 0, "serves_rooms": served}
            ]
        },
        "wohnen": {},
        "schlafen": {},
    }
    w = world(rooms)
    return w, w.devices["climate.ofen"]


def test_ducted_unit_splits_its_output_by_the_given_shares():
    w, d = _ducted({"wohnen": 0.5, "schlafen": 0.2})
    assert d.spec.room_shares() == pytest.approx({"kueche": 0.3, "wohnen": 0.5, "schlafen": 0.2})
    d.call("set_temperature", {"temperature": 90, "hvac_mode": "heat"}, w.now)
    env = DeviceEnv(now=w.now, zone=w.zones["kueche"], outdoor=w.weather.at(w.now), zones=w.zones)
    gains = d.step(10.0, env)
    total = sum(g.conv_w for g in gains.values())
    assert total > 0
    assert {r: g.conv_w / total for r, g in gains.items()} == pytest.approx(
        {"kueche": 0.3, "wohnen": 0.5, "schlafen": 0.2}
    )


def test_ducted_unit_list_splits_equally():
    _, d = _ducted(["wohnen"])
    assert d.spec.room_shares() == pytest.approx({"kueche": 0.5, "wohnen": 0.5})
    _, d = _ducted([])
    assert d.spec.room_shares() == {"kueche": 1.0}


def test_a_damper_sends_the_heat_to_the_open_rooms_and_can_jam():
    from roommind_sim.world import WorldError

    dampers = {"kueche": "cover.kueche_vent"}
    unit = {"entity_id": "climate.ofen", "profile": "ecobee", "defrost_interval_s": 0, "dampers": dampers}
    vent = {"entity_id": "cover.kueche_vent", "profile": "duct_damper", "windows": []}
    w = world({"kueche": {"devices": [{**unit, "serves_rooms": ["wohnen"]}], "covers": [vent]}, "wohnen": {}})
    d = w.devices["climate.ofen"]
    assert d._room_shares({}) == pytest.approx({"kueche": 0.5, "wohnen": 0.5})
    assert d._room_shares({"cover.kueche_vent": 0.0}) == pytest.approx({"kueche": 0.05 / 1.05, "wohnen": 1 / 1.05})
    assert d.duct_open == pytest.approx(0.525)

    w._set_param("cover.kueche_vent.stuck_at", 0)
    w.covers["cover.kueche_vent"].command("open_cover", {})
    run(w, 60)
    assert w.covers["cover.kueche_vent"].opening == 0.0
    w._set_param("cover.kueche_vent.stuck_at", None)
    run(w, 60)
    assert w.covers["cover.kueche_vent"].opening == 1.0
    with pytest.raises(WorldError):
        w._set_param("cover.unknown.stuck_at", 0)


def test_the_blower_alone_evens_out_the_served_rooms():
    unit = {"entity_id": "climate.ofen", "profile": "ecobee", "defrost_interval_s": 0, "serves_rooms": ["wohnen"]}
    unit |= {"mix_w_per_k": 400, "fan_w": 400, "capabilities": {"fan_modes": ["auto", "on"]}}
    w = world({"kueche": {"devices": [unit]}, "wohnen": {}})
    d = w.devices["climate.ofen"]
    w.zones["kueche"].t_air, w.zones["wohnen"].t_air = 24.0, 20.0

    def gains() -> dict[str, float]:
        env = DeviceEnv(now=w.now, zone=w.zones["kueche"], outdoor=w.weather.at(w.now), zones=w.zones)
        return {r: g.conv_w for r, g in d.step(10.0, env).items()}

    assert gains() == {"kueche": 0.0, "wohnen": 0.0}
    d.call("set_fan_mode", {"fan_mode": "on"}, w.now)
    # 200 W/K per room against the mixture at 22 °C, plus half the blower's own heat
    assert gains() == pytest.approx({"kueche": -200.0, "wohnen": 600.0})
    assert d.hvac_action == "fan"
    d.spec.params["fan_needs_mode"] = True
    assert gains() == {"kueche": 0.0, "wohnen": 0.0}


def test_a_floor_heating_manifold_warms_every_room_it_serves():
    rooms = {
        "wohnen": {"devices": [{"entity_id": "climate.fbh", "profile": "ufh_zone", "serves_rooms": ["bad"]}]},
        "bad": {},
        "flur": {},
    }
    w = world(rooms)
    d = w.devices["climate.fbh"]
    d.call("set_temperature", {"temperature": 28, "hvac_mode": "heat"}, w.now)
    before = {a: z.t_air for a, z in w.zones.items()}
    run(w, 4 * 3600)
    gained = {a: z.t_air - before[a] for a, z in w.zones.items()}
    assert d.t_slab > 23 and d.t_slabs["bad"] > 23
    assert min(gained["wohnen"], gained["bad"]) > gained["flur"] + 0.5
