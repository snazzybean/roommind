"""The rule for one climate device that serves several rooms (#276)."""

from __future__ import annotations

from custom_components.roommind.const import MODE_COOLING, MODE_HEATING, MODE_IDLE
from custom_components.roommind.managers.shared_device_arbiter import (
    RoomVote,
    SharedDeviceArbiter,
    device_drivers,
)

EID = "climate.furnace"
MIN = 60.0


def heat(area: str, temp: float, target: float = 21.0, *, mode: str = MODE_HEATING, **kw) -> RoomVote:
    """A heat only room: warm enough from its target on."""
    kw.setdefault("too_warm", max(target, 21.0))
    return RoomVote(area_id=area, mode=mode, temp=temp, heat_target=target, power_fraction=0.6, **kw)


def auto(area: str, temp: float, mode: str, *, heat_target: float = 21.0, cool_target: float = 24.0) -> RoomVote:
    return RoomVote(
        area_id=area,
        mode=mode,
        temp=temp,
        heat_target=heat_target,
        cool_target=cool_target,
        too_warm=cool_target,
        too_cold=heat_target,
        power_fraction=0.6,
    )


def idle(area: str, temp: float, target: float = 21.0, **kw) -> RoomVote:
    return heat(area, temp, target, mode=MODE_IDLE, **kw)


def run(arbiter: SharedDeviceArbiter, votes: list[RoomVote], minute: float, **kw):
    return arbiter.decide(EID, votes, minute * MIN, **kw)


# --- demand -----------------------------------------------------------------


def test_no_demand_keeps_the_device_idle():
    assert run(SharedDeviceArbiter(), [idle("a", 21.2), idle("b", 21.0)], 0).mode == MODE_IDLE


def test_one_cold_room_starts_the_device_while_nobody_is_too_warm():
    decision = run(SharedDeviceArbiter(), [idle("kitchen", 21.0), heat("bedroom", 20.8)], 0)
    assert decision.mode == MODE_HEATING
    assert decision.lead == "bedroom"
    assert decision.power_fraction == 0.6


def test_the_coldest_room_leads():
    decision = run(SharedDeviceArbiter(), [heat("living", 20.5), heat("bedroom", 19.0)], 0)
    assert decision.lead == "bedroom"


# --- minimax ----------------------------------------------------------------


def test_a_room_as_far_above_its_target_holds_the_device_back():
    decision = run(SharedDeviceArbiter(), [idle("kitchen", 21.8), heat("bedroom", 20.4)], 0)
    assert decision.mode == MODE_IDLE
    assert decision.reason == "held_back"
    assert decision.blocker == "kitchen"


def test_a_bigger_shortfall_than_excess_heats():
    assert run(SharedDeviceArbiter(), [idle("kitchen", 21.8), heat("bedroom", 19.8)], 0).mode == MODE_HEATING


def test_hysteresis_between_starting_and_stopping():
    arbiter = SharedDeviceArbiter()
    even = [idle("kitchen", 21.6), heat("bedroom", 20.4)]
    assert run(arbiter, even, 0).mode == MODE_IDLE
    assert run(arbiter, [idle("kitchen", 21.6), heat("bedroom", 20.0)], 1).mode == MODE_HEATING
    # past the min run the balanced state does not stop it yet, a clear excess does
    assert run(arbiter, even, 20).mode == MODE_HEATING
    assert run(arbiter, [idle("kitchen", 21.8), heat("bedroom", 20.4)], 21).mode == MODE_IDLE


def test_a_room_at_its_eco_target_does_not_block_the_bedroom():
    """20 °C at an eco target of 18 is no discomfort: the living room is not too warm before its comfort temperature."""
    votes = [idle("living", 20.0, 18.0), heat("bedroom", 20.0)]
    assert run(SharedDeviceArbiter(), votes, 0).mode == MODE_HEATING


def test_an_auto_room_inside_its_band_does_not_block():
    votes = [auto("kitchen", 23.5, MODE_IDLE), auto("bedroom", 20.0, MODE_HEATING)]
    assert run(SharedDeviceArbiter(), votes, 0).mode == MODE_HEATING


# --- cooling and both sides ---------------------------------------------------


def test_cooling_mirrors_heating():
    votes = [auto("hall", 24.8, MODE_COOLING), auto("study", 21.5, MODE_IDLE)]
    decision = run(SharedDeviceArbiter(), votes, 0)
    assert (decision.mode, decision.lead) == (MODE_COOLING, "hall")
    votes = [auto("hall", 24.4, MODE_COOLING), auto("study", 20.2, MODE_IDLE)]
    assert run(SharedDeviceArbiter(), votes, 0).mode == MODE_IDLE


def test_the_worse_off_side_wins_and_the_other_waits():
    votes = [auto("attic", 25.5, MODE_COOLING), auto("cellar", 20.5, MODE_HEATING)]
    decision = run(SharedDeviceArbiter(), votes, 0)
    assert (decision.mode, decision.lead) == (MODE_COOLING, "attic")


def test_never_straight_from_heating_to_cooling():
    arbiter = SharedDeviceArbiter()
    run(arbiter, [auto("a", 19.0, MODE_HEATING), auto("b", 23.0, MODE_IDLE)], 0)
    cooling = [auto("a", 21.0, MODE_IDLE), auto("b", 25.5, MODE_COOLING)]
    assert run(arbiter, cooling, 20).mode == MODE_IDLE
    assert run(arbiter, cooling, 25).reason == "changeover"
    assert run(arbiter, cooling, 36).mode == MODE_COOLING


# --- run timers -----------------------------------------------------------------


def test_the_min_run_belongs_to_the_device():
    arbiter = SharedDeviceArbiter()
    run(arbiter, [heat("a", 20.0), idle("b", 21.0)], 0)
    done = [idle("a", 21.1), idle("b", 21.2)]
    decision = run(arbiter, done, 5)
    assert (decision.mode, decision.reason) == (MODE_HEATING, "min_run")
    assert decision.power_fraction < 0.6
    assert run(arbiter, done, 10.5).mode == MODE_IDLE


def test_the_min_run_ends_early_once_a_room_is_far_too_warm():
    arbiter = SharedDeviceArbiter()
    run(arbiter, [heat("a", 20.0), idle("b", 21.0)], 0)
    assert run(arbiter, [idle("a", 21.1), idle("b", 22.2)], 5).mode == MODE_IDLE


def test_a_cooling_min_run_takes_a_deeper_dip_before_it_ends():
    arbiter = SharedDeviceArbiter()
    run(arbiter, [auto("a", 26.0, MODE_COOLING), auto("b", 21.5, MODE_IDLE)], 0)
    assert run(arbiter, [auto("a", 23.8, MODE_IDLE), auto("b", 19.6, MODE_IDLE)], 4).mode == MODE_COOLING
    assert run(arbiter, [auto("a", 23.8, MODE_IDLE), auto("b", 18.9, MODE_IDLE)], 5).mode == MODE_IDLE


def test_a_pause_between_two_runs():
    arbiter = SharedDeviceArbiter()
    run(arbiter, [heat("a", 20.0)], 0)
    run(arbiter, [idle("a", 21.1)], 15)
    decision = run(arbiter, [heat("a", 20.5)], 17)
    assert (decision.mode, decision.reason) == (MODE_IDLE, "min_off")
    assert run(arbiter, [heat("a", 20.5)], 21).mode == MODE_HEATING


def test_a_slow_system_brings_its_own_min_run():
    arbiter = SharedDeviceArbiter()
    run(arbiter, [heat("a", 20.0)], 0, min_run_s=1800)
    assert run(arbiter, [idle("a", 21.1)], 20, min_run_s=1800).mode == MODE_HEATING


# --- lead -----------------------------------------------------------------------


def test_the_lead_changes_only_for_a_clearly_colder_room():
    arbiter = SharedDeviceArbiter()
    assert run(arbiter, [heat("a", 20.0), heat("b", 20.1)], 0).lead == "a"
    assert run(arbiter, [heat("a", 20.2), heat("b", 20.1)], 1).lead == "a"
    assert run(arbiter, [heat("a", 20.6), heat("b", 20.1)], 2).lead == "b"


def test_the_device_targets_do_not_depend_on_the_lead():
    arbiter = SharedDeviceArbiter()
    first = run(arbiter, [heat("a", 19.0, 20.0), heat("b", 20.6)], 0)
    second = run(arbiter, [heat("a", 19.9, 20.0), heat("b", 20.4)], 1)
    assert (first.lead, second.lead) == ("a", "b")
    assert first.targets == second.targets == (21.0, None)


# --- rooms without a vote ---------------------------------------------------------


def test_an_open_window_takes_only_its_room_out():
    votes = [heat("a", 15.0, abstain="window"), heat("b", 20.5)]
    decision = run(SharedDeviceArbiter(), votes, 0)
    assert (decision.mode, decision.lead) == (MODE_HEATING, "b")
    assert run(SharedDeviceArbiter(), [heat("a", 15.0, abstain="window"), idle("b", 21.0)], 0).mode == MODE_IDLE


def test_nobody_votes_the_device_stops_at_once():
    arbiter = SharedDeviceArbiter()
    run(arbiter, [heat("a", 20.0), heat("b", 20.0)], 0)
    decision = run(arbiter, [heat("a", 20.0, abstain="window"), heat("b", 20.0, abstain="window")], 2)
    assert (decision.mode, decision.window_open, decision.force_off) == (MODE_IDLE, True, False)
    decision = run(arbiter, [heat("a", 20.0, abstain="off"), heat("b", 20.0, abstain="window")], 3)
    assert (decision.mode, decision.force_off) == (MODE_IDLE, True)


def test_a_room_that_still_waits_for_data_does_not_stop_the_device():
    arbiter = SharedDeviceArbiter()
    arbiter.seed(EID, MODE_HEATING, 0.0)
    decision = run(arbiter, [idle("a", 21.2), heat("b", 0.0, abstain="pending")], 30)
    assert decision.reason == "pending"
    assert decision.send is False
    # A room that does want heat counts at once
    assert run(arbiter, [heat("a", 20.0), heat("b", 0.0, abstain="pending")], 31).send is True


def test_a_room_without_a_reading_does_not_vote():
    votes = [RoomVote(area_id="a", mode=MODE_IDLE, abstain="sensor"), heat("b", 20.0)]
    assert run(SharedDeviceArbiter(), votes, 0).mode == MODE_HEATING


# --- restart --------------------------------------------------------------------


def test_a_seeded_run_goes_on_inside_the_hysteresis():
    arbiter = SharedDeviceArbiter()
    votes = [idle("kitchen", 21.5), heat("bedroom", 20.5)]
    assert run(SharedDeviceArbiter(), votes, 0).mode == MODE_IDLE
    arbiter.seed(EID, MODE_HEATING, 0.0)
    assert run(arbiter, votes, 20).mode == MODE_HEATING


# --- starting the thermostat ------------------------------------------------------


def test_the_run_floor_sits_above_the_thermostats_own_reading_and_does_not_follow_it():
    arbiter = SharedDeviceArbiter()
    run(arbiter, [heat("bedroom", 19.0)], 0)
    assert arbiter.setpoint_bound(EID, reading=22.0, running=False, now=0.0) == 23.0
    assert arbiter.setpoint_bound(EID, reading=22.4, running=True, now=300.0) == 23.0


def test_the_floor_rises_in_steps_while_the_thermostat_does_not_start():
    arbiter = SharedDeviceArbiter()
    run(arbiter, [heat("bedroom", 19.0)], 0)
    arbiter.setpoint_bound(EID, reading=22.0, running=False, now=0.0)
    assert arbiter.setpoint_bound(EID, reading=22.0, running=False, now=60.0) == 23.0
    assert arbiter.setpoint_bound(EID, reading=22.0, running=False, now=200.0) == 23.5
    # it stopped on its own later in the run: above the reading again
    assert arbiter.setpoint_bound(EID, reading=24.0, running=True, now=600.0) == 23.5
    arbiter.setpoint_bound(EID, reading=24.0, running=False, now=630.0)
    assert arbiter.setpoint_bound(EID, reading=24.0, running=False, now=800.0) >= 25.0


def test_the_bound_mirrors_for_cooling_and_ends_with_the_run():
    arbiter = SharedDeviceArbiter()
    run(arbiter, [auto("hall", 26.0, MODE_COOLING)], 0)
    assert arbiter.setpoint_bound(EID, reading=22.0, running=False, now=0.0) == 21.0
    run(arbiter, [auto("hall", 23.5, MODE_IDLE)], 20)
    assert arbiter.setpoint_bound(EID, reading=22.0, running=False, now=1200.0) is None


# --- which devices are shared -------------------------------------------------------


def _room(*eids: str, **kw) -> dict:
    return {"devices": [{"entity_id": e, "type": "ac"} for e in eids], **kw}


def test_shared_needs_two_rooms_that_control_it():
    rooms = {
        "a": _room(EID, "climate.own"),
        "b": _room(EID),
        "watching": _room(EID, climate_control_enabled=False),
        "terrace": _room(EID, is_outdoor=True),
    }
    assert device_drivers(rooms) == {EID: ["a", "b"], "climate.own": ["a"]}
    rooms["b"]["climate_control_enabled"] = False
    assert device_drivers(rooms)[EID] == ["a"]
    assert device_drivers({"a": _room(EID, EID)}) == {EID: ["a"]}


# --- rooms without a sensor of their own ------------------------------------


def test_only_rooms_without_a_sensor_leave_the_regulation_to_the_device():
    votes = [
        heat("a", 22.0, 20.0, self_regulated=True),
        heat("b", 22.0, 22.0, self_regulated=True),
    ]
    decision = run(SharedDeviceArbiter(), votes, 0)
    assert (decision.mode, decision.reason, decision.targets) == (MODE_HEATING, "self_regulated", (22.0, None))


def test_next_to_a_room_with_a_sensor_the_device_reading_decides_what_the_other_wants():
    arbiter = SharedDeviceArbiter()
    assert run(arbiter, [idle("a", 21.0), heat("b", 20.9, self_regulated=True)], 0).mode == MODE_IDLE
    assert run(arbiter, [idle("a", 21.0), heat("b", 20.5, self_regulated=True)], 1).mode == MODE_HEATING
    assert run(arbiter, [idle("a", 21.0), heat("b", 20.9, self_regulated=True)], 15).mode == MODE_HEATING
    assert run(arbiter, [idle("a", 21.0), heat("b", 21.0, self_regulated=True)], 16).mode == MODE_IDLE


# --- something else keeps the device from running -----------------------------


def test_a_withheld_start_does_not_count_as_a_run():
    arbiter = SharedDeviceArbiter()
    votes = [heat("a", 19.0), heat("b", 19.0)]
    assert run(arbiter, votes, 0).mode == MODE_HEATING
    decision = arbiter.withhold(EID, 0)
    assert (decision.mode, decision.reason) == (MODE_IDLE, "compressor")
    assert run(arbiter, votes, 1).mode == MODE_HEATING


def test_withholding_a_run_going_on_starts_its_pause():
    arbiter = SharedDeviceArbiter()
    votes = [heat("a", 19.0), heat("b", 19.0)]
    run(arbiter, votes, 0)
    run(arbiter, votes, 20)
    arbiter.withhold(EID, 20 * MIN)
    assert run(arbiter, votes, 21).reason == "min_off"


def test_the_min_run_ends_with_the_room_it_was_for():
    arbiter = SharedDeviceArbiter()
    run(arbiter, [idle("a", 21.0), heat("b", 19.0)], 0)
    gone = heat("b", 19.0, abstain="window")
    assert run(arbiter, [idle("a", 21.0), gone], 1).mode == MODE_IDLE


def test_a_room_already_too_warm_at_the_start_does_not_cut_the_min_run():
    arbiter = SharedDeviceArbiter()
    assert run(arbiter, [idle("a", 23.0), heat("b", 18.0)], 0).mode == MODE_HEATING
    assert run(arbiter, [idle("a", 23.4), heat("b", 18.8)], 5).mode == MODE_HEATING
    assert run(arbiter, [idle("a", 24.1), heat("b", 18.8)], 6).mode == MODE_IDLE


def test_opposite_targets_meet_on_the_side_in_use():
    warm = auto("warm", 22.0, MODE_IDLE, heat_target=23.0, cool_target=26.0)
    cold = auto("cold", 25.0, MODE_COOLING, heat_target=19.0, cool_target=22.0)
    decision = run(SharedDeviceArbiter(), [warm, cold], 0)
    assert decision.mode == MODE_COOLING
    assert decision.targets == (22.0, 22.0)


# --- dampers ----------------------------------------------------------------


def test_a_warm_room_behind_a_closed_damper_does_not_hold_the_device_back():
    votes = [idle("kitchen", 24.0, open_heating=0.0), heat("bedroom", 20.0)]
    assert run(SharedDeviceArbiter(), votes, 0).mode == MODE_HEATING


def test_a_cold_room_with_its_damper_stuck_shut_does_not_start_the_device():
    votes = [heat("kitchen", 17.0, open_heating=0.0), idle("bedroom", 21.2)]
    assert run(SharedDeviceArbiter(), votes, 0).mode == MODE_IDLE


def test_a_room_without_data_does_not_hold_a_run_against_a_far_too_warm_one():
    arbiter = SharedDeviceArbiter()
    run(arbiter, [heat("a", 20.0)], 0)
    lost = RoomVote(area_id="b", mode=MODE_IDLE, abstain="pending")
    assert run(arbiter, [idle("a", 21.5), lost], 15).mode == MODE_HEATING
    assert run(arbiter, [idle("a", 22.1), lost], 16).mode == MODE_IDLE
