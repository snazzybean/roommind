"""Tests for DeviceSetpointTracker: setpoints changed on the device itself (#259)."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from homeassistant.core import Context, Event

from custom_components.roommind.const import (
    COMMAND_BACKOFF_MAX_SECONDS,
    DEVICE_SETPOINT_CLAMP_SECONDS,
    DEVICE_SETPOINT_ECHO_SECONDS,
    DEVICE_SETPOINT_GAP_SECONDS,
    DEVICE_SETPOINT_MODE_REPORT_SECONDS,
    DEVICE_SETPOINT_SETTLE_SECONDS,
    make_roommind_context,
)
from custom_components.roommind.managers.device_setpoint_tracker import DeviceSetpointTracker, _mode_switched_to

EID = "climate.trv"
TOL = 0.25
DAIKIN = {"min_temp": 7.0, "max_temp": 35.0}


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def _tracker() -> tuple[DeviceSetpointTracker, Clock]:
    clock = Clock()
    return DeviceSetpointTracker(clock), clock


def _observe(tracker, value, attr="temperature", echo_tolerance=TOL, state="heat"):
    return tracker.observe(EID, state, {attr: value}, TOL, echo_tolerance)


def _send(tracker, value):
    tracker.note_command(EID, "set_temperature", {"entity_id": EID, "temperature": value})


def test_first_reading_is_only_the_baseline():
    tracker, _ = _tracker()
    assert _observe(tracker, 21.0) == {}


def test_a_change_nobody_at_roommind_sent_is_reported():
    tracker, clock = _tracker()
    _observe(tracker, 21.0)
    clock.t += 30
    assert _observe(tracker, 23.0) == {"temperature": (21.0, 23.0)}
    clock.t += 30
    assert _observe(tracker, 23.0) == {}


def test_own_setpoint_reported_late_is_not_a_change():
    tracker, clock = _tracker()
    _observe(tracker, 21.0)
    _send(tracker, 26.3)
    clock.t += 600
    # A device without a known step rounds the unrounded value
    assert _observe(tracker, 26.0, echo_tolerance=0.5) == {}


def test_a_turn_right_after_an_own_setpoint_counts():
    tracker, clock = _tracker()
    _observe(tracker, 28.0)
    _send(tracker, 29.5)
    clock.t += 30
    assert _observe(tracker, 29.5) == {}
    clock.t += 10
    assert _observe(tracker, 22.0) == {"temperature": (29.5, 22.0)}


def test_a_turn_reported_in_steps_counts_every_step():
    tracker, clock = _tracker()
    _observe(tracker, 29.5)
    clock.t += 30
    assert _observe(tracker, 26.0) == {"temperature": (29.5, 26.0)}
    _send(tracker, 27.5)
    clock.t += 30
    # The rest of the turn arrives before the setpoint RoomMind sent for the first part
    assert _observe(tracker, 22.0) == {"temperature": (26.0, 22.0)}


def test_value_restored_with_a_mode_switch_is_ours():
    tracker, clock = _tracker()
    _observe(tracker, 28.0)
    tracker.note_command(EID, "set_hvac_mode", {"entity_id": EID, "hvac_mode": "off"}, switch_to="off")
    clock.t += 30
    # Mode shown first, the stored setpoint follows in a separate update
    assert _observe(tracker, 28.0, state="off") == {}
    clock.t += DEVICE_SETPOINT_MODE_REPORT_SECONDS - 31
    assert _observe(tracker, 5.0, state="off") == {}
    clock.t += 60
    assert _observe(tracker, 7.0, state="off") == {"temperature": (5.0, 7.0)}


def test_mode_and_setpoint_reported_late_together_are_ours():
    tracker, clock = _tracker()
    _observe(tracker, 28.0)
    tracker.note_command(EID, "set_hvac_mode", {"entity_id": EID, "hvac_mode": "off"}, switch_to="off")
    clock.t += DEVICE_SETPOINT_SETTLE_SECONDS - 30
    assert _observe(tracker, 28.0) == {}
    clock.t += 20
    assert _observe(tracker, 5.0, state="off") == {}


def test_a_turn_minutes_after_a_mode_switch_counts():
    tracker, clock = _tracker()
    _observe(tracker, 16.0, state="heat")
    tracker.note_command(EID, "set_hvac_mode", {"entity_id": EID, "hvac_mode": "off"}, switch_to="off")
    clock.t += 30
    _observe(tracker, 16.0, state="off")
    clock.t += DEVICE_SETPOINT_MODE_REPORT_SECONDS + 30
    assert _observe(tracker, 30.0, state="off") == {"temperature": (16.0, 30.0)}


def test_rounding_within_the_tolerance_is_not_a_change():
    tracker, clock = _tracker()
    _observe(tracker, 21.0)
    clock.t += 30
    assert _observe(tracker, 21.2) == {}


def test_a_value_the_device_already_showed_is_no_echo_any_more():
    tracker, clock = _tracker()
    _observe(tracker, 17.0)
    _send(tracker, 21.0)
    clock.t += 30
    _observe(tracker, 21.0)
    _send(tracker, 17.0)
    clock.t += 30
    _observe(tracker, 17.0)
    clock.t += 30
    # Turned back to the earlier value: RoomMind's 21 was shown long ago
    assert _observe(tracker, 21.0) == {"temperature": (17.0, 21.0)}


def test_an_old_send_no_longer_explains_a_value():
    tracker, clock = _tracker()
    _send(tracker, 23.0)
    _observe(tracker, 21.0)
    for _ in range(DEVICE_SETPOINT_ECHO_SECONDS // 60 + 1):
        clock.t += 60
        _observe(tracker, 21.0)
    assert _observe(tracker, 23.0) == {"temperature": (21.0, 23.0)}


def test_a_device_back_from_unavailable_starts_over():
    tracker, clock = _tracker()
    _observe(tracker, 29.5)
    tracker.forget_readings(EID)
    clock.t += 30
    assert _observe(tracker, 20.0) == {}


def test_range_sides_are_tracked_apart_and_missing_values_skipped():
    tracker, clock = _tracker()
    tracker.observe(
        EID, "heat_cool", {"target_temp_low": 20.0, "target_temp_high": 25.0, "temperature": None}, TOL, TOL
    )
    clock.t += 30
    changes = tracker.observe(
        EID, "heat_cool", {"target_temp_low": 20.0, "target_temp_high": 26.0, "temperature": "n/a"}, TOL, TOL
    )
    assert changes == {"target_temp_high": (25.0, 26.0)}


def test_set_temperature_without_setpoint_is_not_an_echo():
    tracker, clock = _tracker()
    _observe(tracker, 21.0)
    tracker.note_command(EID, "set_temperature", {"hvac_mode": "heat"})
    clock.t += 5
    assert _observe(tracker, 22.0) == {"temperature": (21.0, 22.0)}


def test_prune_forgets_removed_devices():
    tracker, clock = _tracker()
    _observe(tracker, 21.0)
    tracker.note_command(EID, "set_hvac_mode", {"hvac_mode": "heat"}, switch_to="heat")
    tracker.prune(set())
    # Baseline gone: the next reading starts over
    assert _observe(tracker, 25.0) == {}
    assert _observe(tracker, 26.0) == {"temperature": (25.0, 26.0)}


@pytest.mark.parametrize(
    ("service", "data", "current", "expected"),
    [
        ("turn_off", {}, "heat", "off"),
        ("turn_off", {}, "off", None),
        ("turn_on", {}, "off", "*on"),
        ("turn_on", {}, "heat", None),
        ("set_hvac_mode", {"hvac_mode": "heat"}, "off", "heat"),
        ("set_temperature", {"temperature": 22, "hvac_mode": "heat"}, "heat", None),
        ("set_temperature", {"temperature": 22}, "heat", None),
        ("set_fan_mode", {"fan_mode": "low"}, "fan_only", None),
    ],
)
def test_mode_switched_to(service, data, current, expected):
    assert _mode_switched_to(service, data, current) == expected


def test_own_range_send_is_no_change():
    tracker, clock = _tracker()
    tracker.observe(EID, "heat_cool", {"target_temp_low": 21.0, "target_temp_high": 24.0}, TOL, TOL)
    tracker.note_command(EID, "set_temperature", {"target_temp_low": 21.0, "target_temp_high": 19.0})
    clock.t += 30
    assert tracker.observe(EID, "heat_cool", {"target_temp_low": 21.0, "target_temp_high": 19.0}, TOL, TOL) == {}


def test_a_mode_someone_else_picks_is_no_restore():
    tracker, clock = _tracker()
    _observe(tracker, 24.0, state="heat")
    tracker.note_command(EID, "set_hvac_mode", {"hvac_mode": "off"}, switch_to="off")
    clock.t += 30
    _observe(tracker, 24.0, state="off")
    clock.t += 90
    # Remote: on to heat at 25 two minutes after RoomMind stopped the unit
    assert _observe(tracker, 25.0, state="heat") == {"temperature": (24.0, 25.0)}


def test_setpoint_reported_before_the_commanded_mode_is_ours():
    tracker, clock = _tracker()
    _observe(tracker, 29.5, state="heat")
    tracker.note_command(EID, "set_hvac_mode", {"hvac_mode": "off"}, switch_to="off")
    clock.t += 30
    assert _observe(tracker, 5.0, state="heat") == {}
    clock.t += 30
    assert _observe(tracker, 5.0, state="off") == {}


def test_turn_on_counts_any_mode_but_off():
    tracker, clock = _tracker()
    _observe(tracker, 5.0, state="off")
    tracker.note_command(EID, "turn_on", {}, switch_to="*on")
    clock.t += 30
    assert _observe(tracker, 21.0, state="heat") == {}


def test_track_records_roommind_climate_calls_only():
    tracker, clock = _tracker()
    hass = MagicMock()
    hass.states.get.return_value = MagicMock(state="heat")
    unsub = tracker.async_track(hass)
    _, record = hass.bus.async_listen.call_args_list[0].args
    event_filter = hass.bus.async_listen.call_args_list[0].kwargs["event_filter"]
    unsub()
    assert hass.bus.async_listen.return_value.call_count == 2
    assert event_filter({"domain": "climate"}) is True
    assert event_filter({"domain": "light"}) is False

    def call(service, data, context):
        record(Event("call_service", {"domain": "climate", "service": service, "service_data": data}, context=context))

    tracker.observe(EID, "heat", {"temperature": 21.0}, TOL, TOL)
    tracker.observe("climate.other", "heat", {"temperature": 21.0}, TOL, TOL)
    # Someone else's call is not RoomMind's command
    call("set_temperature", {"entity_id": EID, "temperature": 24.0}, Context())
    call("set_temperature", {"entity_id": ["climate.other"], "temperature": 22.0}, make_roommind_context())
    call("set_hvac_mode", {"entity_id": "climate.third", "hvac_mode": "off"}, make_roommind_context())
    clock.t += 30
    assert tracker.observe(EID, "heat", {"temperature": 24.0}, TOL, TOL) == {"temperature": (21.0, 24.0)}
    assert tracker.observe("climate.other", "heat", {"temperature": 22.0}, TOL, TOL) == {}
    tracker.observe("climate.third", "heat", {"temperature": 21.0}, TOL, TOL)
    assert tracker.observe("climate.third", "heat", {"temperature": 5.0}, TOL, TOL) == {}


def test_a_reading_from_before_a_gap_is_no_baseline():
    tracker, clock = _tracker()
    _observe(tracker, 29.5)
    # Room rested meanwhile and RoomMind switched the device off long ago
    clock.t += DEVICE_SETPOINT_GAP_SECONDS
    assert _observe(tracker, 5.0) == {}
    clock.t += 30
    assert _observe(tracker, 7.0) == {"temperature": (5.0, 7.0)}


def test_a_mode_switch_resent_every_cycle_keeps_its_start():
    tracker, clock = _tracker()
    _observe(tracker, 21.0, state="auto")
    for _ in range(12):
        # A device that keeps showing "auto" gets "heat" again every cycle
        tracker.note_command(EID, "set_hvac_mode", {"hvac_mode": "heat"}, switch_to="heat")
        clock.t += 30
        _observe(tracker, 21.0, state="auto")
    assert _observe(tracker, 23.0, state="auto") == {"temperature": (21.0, 23.0)}


# A device without target_temp_step: RoomMind sends unrounded values, echo tolerance is a full step
NO_STEP = 0.5


def test_own_value_shown_as_sent_then_rounded_by_the_device_is_no_change():
    """ZHA shows the written 23.9 at once, the TRVZB reports its own 23.5 a minute later (#589)."""
    tracker, clock = _tracker()
    _observe(tracker, 21.0, echo_tolerance=NO_STEP)
    _send(tracker, 23.9)
    clock.t += 30
    assert _observe(tracker, 23.9, echo_tolerance=NO_STEP) == {}
    clock.t += 30
    assert _observe(tracker, 23.5, echo_tolerance=NO_STEP) == {}
    assert tracker.rounded_to(EID, "temperature", 23.9) == 23.5
    clock.t += 30
    # A turn after that counts, also one that lands close to the sent value
    assert _observe(tracker, 24.0, echo_tolerance=NO_STEP) == {"temperature": (23.5, 24.0)}
    assert tracker.rounded_to(EID, "temperature", 23.9) is None


def test_a_send_explains_only_one_rounded_value():
    tracker, clock = _tracker()
    _observe(tracker, 21.0, echo_tolerance=NO_STEP)
    _send(tracker, 23.9)
    clock.t += 30
    _observe(tracker, 23.9, echo_tolerance=NO_STEP)
    clock.t += 30
    _observe(tracker, 23.5, echo_tolerance=NO_STEP)
    clock.t += 30
    assert _observe(tracker, 23.9, echo_tolerance=NO_STEP) == {"temperature": (23.5, 23.9)}


def test_one_step_up_before_the_device_reports_its_rounding_counts():
    tracker, clock = _tracker()
    _observe(tracker, 21.0, echo_tolerance=NO_STEP)
    _send(tracker, 23.7)
    clock.t += 30
    assert _observe(tracker, 23.7, echo_tolerance=NO_STEP) == {}
    clock.t += 30
    # The TRV kept 23.5, one step up is 24.0: less than a full step above the send
    assert _observe(tracker, 24.0, echo_tolerance=NO_STEP) == {"temperature": (23.7, 24.0)}
    assert tracker.rounded_to(EID, "temperature", 23.7) is None


def test_rounding_up_within_the_tolerance_is_remembered():
    tracker, clock = _tracker()
    _observe(tracker, 21.0, echo_tolerance=NO_STEP)
    _send(tracker, 23.8)
    clock.t += 30
    _observe(tracker, 23.8, echo_tolerance=NO_STEP)
    clock.t += 30
    assert _observe(tracker, 24.0, echo_tolerance=NO_STEP) == {}
    assert tracker.rounded_to(EID, "temperature", 23.8) == 24.0


def test_one_step_from_a_value_the_device_keeps_as_sent_counts():
    tracker, clock = _tracker()
    _observe(tracker, 18.0, echo_tolerance=NO_STEP)
    _send(tracker, 21.0)
    clock.t += 30
    assert _observe(tracker, 21.0, echo_tolerance=NO_STEP) == {}
    clock.t += 30
    assert _observe(tracker, 21.5, echo_tolerance=NO_STEP) == {"temperature": (21.0, 21.5)}


def test_own_value_reported_rounded_right_away_is_remembered():
    tracker, clock = _tracker()
    _observe(tracker, 21.0, echo_tolerance=NO_STEP)
    _send(tracker, 23.9)
    clock.t += 30
    assert _observe(tracker, 23.5, echo_tolerance=NO_STEP) == {}
    assert tracker.rounded_to(EID, "temperature", 23.9) == 23.5
    assert tracker.rounded_to(EID, "temperature", 24.0) is None
    tracker.forget_readings(EID)
    assert tracker.rounded_to(EID, "temperature", 23.9) is None


def test_a_value_shown_as_sent_long_ago_explains_no_later_change():
    tracker, clock = _tracker()
    _observe(tracker, 21.0, echo_tolerance=NO_STEP)
    _send(tracker, 23.9)
    clock.t += 30
    _observe(tracker, 23.9, echo_tolerance=NO_STEP)
    for _ in range(DEVICE_SETPOINT_ECHO_SECONDS // 60):
        clock.t += 60
        _observe(tracker, 23.9, echo_tolerance=NO_STEP)
    assert _observe(tracker, 23.5, echo_tolerance=NO_STEP) == {"temperature": (23.9, 23.5)}


def test_fahrenheit_device_rounding_a_shown_value_is_no_change():
    tracker, clock = _tracker()
    tracker.observe(EID, "heat", {"temperature": 68.0}, 0.5, 1.0)
    _send(tracker, 72.7)
    clock.t += 30
    assert tracker.observe(EID, "heat", {"temperature": 72.7}, 0.5, 1.0) == {}
    clock.t += 30
    assert tracker.observe(EID, "heat", {"temperature": 72.0}, 0.5, 1.0) == {}
    clock.t += 30
    assert tracker.observe(EID, "heat", {"temperature": 73.0}, 0.5, 1.0) == {"temperature": (72.0, 73.0)}


def test_a_send_the_device_holds_short_of_is_no_change():
    """A Daikin heats up to 31 while HA reports 7..35: RoomMind's 34 comes back as 31 (#620)."""
    tracker, clock = _tracker()
    tracker.observe(EID, "heat", {"temperature": 24.0, **DAIKIN}, 0.5, 0.5, narrower_range=True)
    _send(tracker, 34.0)
    clock.t += 30
    assert tracker.observe(EID, "heat", {"temperature": 31.0, **DAIKIN}, 0.5, 0.5, narrower_range=True) == {}
    # Not kept as the device's rounding: RoomMind sends its value again, and undoes a turn
    assert tracker.rounded_to(EID, "temperature", 34.0) is None
    clock.t += 60
    assert tracker.observe(EID, "heat", {"temperature": 25.0, **DAIKIN}, 0.5, 0.5, narrower_range=True) == {
        "temperature": (31.0, 25.0)
    }


def test_a_send_shown_first_and_then_held_short_of_is_no_change():
    """A Gree shows the 8 RoomMind sent before its off and reports 16 a minute later (#617)."""
    tracker, clock = _tracker()
    gree = {"min_temp": 8.0, "max_temp": 30.0}
    tracker.observe(EID, "heat", {"temperature": 22.0, **gree}, 0.5, 0.5, narrower_range=True)
    _send(tracker, 8.0)
    clock.t += 5
    assert tracker.observe(EID, "off", {"temperature": 8.0, **gree}, 0.5, 0.5, narrower_range=True) == {}
    clock.t += 60
    assert tracker.observe(EID, "off", {"temperature": 16.0, **gree}, 0.5, 0.5, narrower_range=True) == {}


def test_a_send_shown_first_and_then_dropped_for_the_value_before_is_no_change():
    tracker, clock = _tracker()
    tracker.observe(EID, "heat", {"temperature": 31.0, **DAIKIN}, 0.5, 0.5, narrower_range=True)
    _send(tracker, 34.0)
    clock.t += 5
    assert tracker.observe(EID, "heat", {"temperature": 34.0, **DAIKIN}, 0.5, 0.5, narrower_range=True) == {}
    clock.t += 60
    assert tracker.observe(EID, "heat", {"temperature": 31.0, **DAIKIN}, 0.5, 0.5, narrower_range=True) == {}


def test_a_turn_right_after_a_send_inside_the_range_counts():
    tracker, clock = _tracker()
    limits = {"min_temp": 5.0, "max_temp": 30.0}
    tracker.observe(EID, "heat", {"temperature": 17.0, **limits}, TOL, TOL)
    _send(tracker, 21.0)
    clock.t += 30
    assert tracker.observe(EID, "heat", {"temperature": 21.0, **limits}, TOL, TOL) == {}
    clock.t += 70
    assert tracker.observe(EID, "heat", {"temperature": 19.0, **limits}, TOL, TOL) == {"temperature": (21.0, 19.0)}


def test_a_value_between_long_after_the_send_counts():
    tracker, clock = _tracker()
    tracker.observe(EID, "heat", {"temperature": 24.0, **DAIKIN}, 0.5, 0.5, narrower_range=True)
    _send(tracker, 34.0)
    clock.t += DEVICE_SETPOINT_CLAMP_SECONDS
    assert tracker.observe(EID, "heat", {"temperature": 31.0, **DAIKIN}, 0.5, 0.5, narrower_range=True) == {
        "temperature": (24.0, 31.0)
    }


def test_a_turn_past_the_value_before_the_send_counts():
    tracker, clock = _tracker()
    tracker.observe(EID, "heat", {"temperature": 21.0, **DAIKIN}, 0.5, 0.5, narrower_range=True)
    _send(tracker, 34.0)
    clock.t += 30
    assert tracker.observe(EID, "heat", {"temperature": 19.0, **DAIKIN}, 0.5, 0.5, narrower_range=True) == {
        "temperature": (21.0, 19.0)
    }


@pytest.mark.parametrize("value", [30.0, 5.0])
def test_a_jump_to_the_device_limit_is_no_change(value):
    """A Siterwell TRV jumped to its maximum 30 minutes after a heating start (#605)."""
    tracker, clock = _tracker()
    limits = {"min_temp": 5.0, "max_temp": 30.0}
    tracker.observe(EID, "heat", {"temperature": 20.5, **limits}, TOL, TOL)
    clock.t += 30
    assert tracker.observe(EID, "heat", {"temperature": value, **limits}, TOL, TOL) == {}
    clock.t += 30
    # The device going back to its own value is no turn either
    assert tracker.observe(EID, "heat", {"temperature": 20.5, **limits}, TOL, TOL) == {}
    clock.t += 30
    assert tracker.observe(EID, "heat", {"temperature": value, **limits}, TOL, TOL) == {}
    clock.t += 30
    assert tracker.observe(EID, "heat", {"temperature": 22.0, **limits}, TOL, TOL) == {"temperature": (20.5, 22.0)}


def test_a_thermostat_turned_right_after_a_boost_or_idle_send_counts():
    """A TRV gets RoomMind's boost (one step below its maximum) and idle value at the edge of its range."""
    tracker, clock = _tracker()
    limits = {"min_temp": 5.0, "max_temp": 30.0}
    tracker.observe(EID, "heat", {"temperature": 21.0, **limits}, TOL, TOL)
    _send(tracker, 29.5)
    clock.t += 30
    assert tracker.observe(EID, "heat", {"temperature": 29.5, **limits}, TOL, TOL) == {}
    clock.t += 60
    assert tracker.observe(EID, "heat", {"temperature": 23.0, **limits}, TOL, TOL) == {"temperature": (29.5, 23.0)}
    _send(tracker, 5.0)
    clock.t += 30
    assert tracker.observe(EID, "heat", {"temperature": 5.0, **limits}, TOL, TOL) == {}
    clock.t += 60
    assert tracker.observe(EID, "heat", {"temperature": 22.0, **limits}, TOL, TOL) == {"temperature": (5.0, 22.0)}


# --- Switched off or on on the device (#637) ---

AC = "climate.ac"


def _mode(tracker, state, changed_age=None):
    return tracker.observe_mode(AC, state, changed_age)


def _switch(tracker, service, data, current):
    tracker.note_command(AC, service, {"entity_id": AC, **data}, switch_to=_mode_switched_to(service, data, current))


def test_off_on_the_device_is_reported():
    tracker, clock = _tracker()
    assert _mode(tracker, "heat") is None
    clock.t += 30
    assert _mode(tracker, "off") == "off"
    clock.t += 30
    assert _mode(tracker, "off") is None
    clock.t += 30
    assert _mode(tracker, "cool") == "on"


def test_mode_change_between_on_modes_is_no_switch():
    tracker, clock = _tracker()
    _mode(tracker, "heat")
    clock.t += 30
    assert _mode(tracker, "fan_only") is None


def test_first_mode_reading_and_a_stale_one_are_only_the_baseline():
    tracker, clock = _tracker()
    assert _mode(tracker, "off") is None
    _mode(tracker, "heat")
    clock.t += DEVICE_SETPOINT_GAP_SECONDS
    assert _mode(tracker, "off") is None


def test_back_from_unavailable_in_off_is_no_switch():
    tracker, clock = _tracker()
    _mode(tracker, "heat")
    tracker.forget_readings(AC)
    clock.t += 30
    assert _mode(tracker, "off") is None


def test_own_off_is_no_switch():
    tracker, clock = _tracker()
    _mode(tracker, "heat")
    _switch(tracker, "set_hvac_mode", {"hvac_mode": "off"}, "heat")
    clock.t += 30
    assert _mode(tracker, "off") is None


def test_own_turn_off_shown_late_is_no_switch():
    """A cloud integration reports the off RoomMind keeps sending ten minutes later."""
    tracker, clock = _tracker()
    _mode(tracker, "cool")
    _switch(tracker, "turn_off", {}, "cool")
    for _ in range(20):
        clock.t += 30
        assert _mode(tracker, "cool") is None
        _switch(tracker, "turn_off", {}, "cool")
    clock.t += 30
    assert _mode(tracker, "off") is None


def test_own_switch_on_rolled_back_to_off_is_no_switch():
    """The integration shows RoomMind's heat, the call fails and the device falls back to off (#626)."""
    tracker, clock = _tracker()
    _mode(tracker, "off")
    _switch(tracker, "set_hvac_mode", {"hvac_mode": "heat"}, "off")
    clock.t += 30
    assert _mode(tracker, "heat", changed_age=25) is None
    clock.t += 30
    assert _mode(tracker, "off", changed_age=10) is None


def test_own_switch_on_rolled_back_at_the_next_cloud_poll_is_no_switch():
    """A cloud integration shows RoomMind's heat at once and falls back to off at its next poll (#626)."""
    tracker, clock = _tracker()
    _mode(tracker, "off")
    _switch(tracker, "set_hvac_mode", {"hvac_mode": "heat"}, "off")
    clock.t += 30
    _mode(tracker, "heat", changed_age=25)
    clock.t += 30
    _mode(tracker, "heat", changed_age=55)
    clock.t += 30
    assert _mode(tracker, "off", changed_age=10) is None


def test_switch_on_that_failed_before_and_falls_back_later_is_no_switch():
    """Failed sends of a switch-on (#626 backoff) do not shorten the wait after the one that went through."""
    tracker, clock = _tracker()
    _mode(tracker, "off")
    start = clock.t
    for at in (0, 60, 180, 420):
        clock.t = start + at
        _switch(tracker, "set_hvac_mode", {"hvac_mode": "heat"}, "off")
        _mode(tracker, "off", changed_age=at + 100)
    clock.t = start + 450
    assert _mode(tracker, "heat", changed_age=20) is None
    clock.t = start + 480
    assert _mode(tracker, "heat", changed_age=50) is None
    clock.t = start + 510
    assert _mode(tracker, "heat", changed_age=80) is None
    clock.t = start + 540
    assert _mode(tracker, "off", changed_age=10) is None


def test_own_off_failing_for_half_an_hour_and_shown_late_is_no_switch():
    """RoomMind's off fails with growing backoff gaps; the device shows it more than 15 min after the last try."""
    tracker, clock = _tracker()
    _mode(tracker, "heat")
    start = clock.t
    sends = [0, 60, 180, 420, 900, 1860]
    for at in sends:
        clock.t = start + at
        _switch(tracker, "turn_off", {}, "heat")
    while clock.t < start + 1860 + 1000:
        clock.t += 30
        _mode(tracker, "heat", changed_age=clock.t - start)
    clock.t += 30
    assert _mode(tracker, "off", changed_age=10) is None


def test_switch_on_by_hand_after_a_failing_own_switch_on_counts():
    """A RoomMind switch-on that kept failing does not hide a later switch-on by hand (ends an off override)."""
    tracker, clock = _tracker()
    _mode(tracker, "fan_only")
    start = clock.t
    for at in (0, 60, 180):
        clock.t = start + at
        _switch(tracker, "set_hvac_mode", {"hvac_mode": "heat"}, "fan_only")
    while clock.t < start + 630:
        clock.t += 30
        _mode(tracker, "fan_only", changed_age=clock.t - start)
    assert _mode(tracker, "off", changed_age=10) == "off"
    while clock.t < start + 180 + DEVICE_SETPOINT_ECHO_SECONDS:
        clock.t += 30
        _mode(tracker, "off", changed_age=100)
    clock.t += 30
    assert _mode(tracker, "heat", changed_age=10) == "on"


def test_off_soon_after_an_own_switch_on_is_missed():
    """Within the settle time of a RoomMind start an off cannot be told from a refused start: rather miss it."""
    tracker, clock = _tracker()
    _mode(tracker, "off")
    _switch(tracker, "set_hvac_mode", {"hvac_mode": "heat"}, "off")
    clock.t += 30
    _mode(tracker, "heat", changed_age=25)
    for _ in range(3):
        clock.t += 30
        _mode(tracker, "heat", changed_age=100)
    clock.t += 30
    assert _mode(tracker, "off", changed_age=10) is None


def test_off_after_the_settle_time_of_an_own_switch_on_counts():
    tracker, clock = _tracker()
    _mode(tracker, "off")
    _switch(tracker, "set_hvac_mode", {"hvac_mode": "heat"}, "off")
    sent = clock.t
    clock.t += 30
    _mode(tracker, "heat", changed_age=25)
    while clock.t - sent < DEVICE_SETPOINT_SETTLE_SECONDS:
        clock.t += 30
        _mode(tracker, "heat", changed_age=100)
    clock.t += 30
    assert _mode(tracker, "off", changed_age=10) == "off"


def test_setpoint_reported_right_after_an_off_is_no_turn():
    """An integration reporting mode and setpoint separately: the setpoint belongs to the switch."""
    tracker, clock = _tracker()
    tracker.observe(AC, "heat", {"temperature": 22.0}, TOL, TOL)
    clock.t += 30
    assert tracker.observe(AC, "off", {"temperature": 22.0}, TOL, TOL) == {}
    clock.t += 30
    assert tracker.observe(AC, "off", {"temperature": 18.0}, TOL, TOL) == {}
    clock.t += 60
    assert tracker.observe(AC, "off", {"temperature": 20.0}, TOL, TOL) == {"temperature": (18.0, 20.0)}


def test_mode_change_before_the_device_shows_the_switch_is_no_switch():
    tracker, clock = _tracker()
    _mode(tracker, "heat")
    _switch(tracker, "set_hvac_mode", {"hvac_mode": "cool"}, "heat")
    clock.t += 30
    assert _mode(tracker, "off", changed_age=20) is None


def test_stale_own_off_no_longer_sent_hides_no_later_off():
    """An off RoomMind sent long ago, beyond its retry gap, that never showed explains no later off."""
    tracker, clock = _tracker()
    _mode(tracker, "heat")
    _switch(tracker, "turn_off", {}, "heat")
    for _ in range((COMMAND_BACKOFF_MAX_SECONDS + DEVICE_SETPOINT_ECHO_SECONDS) // 30):
        clock.t += 30
        _mode(tracker, "heat", changed_age=1000)
    clock.t += 30
    assert _mode(tracker, "off", changed_age=10) == "off"


def test_back_from_unavailable_between_two_readings_is_no_switch():
    """A unit restarting after a power cut comes back in off before the next reading."""
    tracker, clock = _tracker()
    hass = MagicMock()
    tracker.async_track(hass)
    _, back = hass.bus.async_listen.call_args_list[1].args
    event_filter = hass.bus.async_listen.call_args_list[1].kwargs["event_filter"]
    _mode(tracker, "heat")
    gone = {"entity_id": AC, "old_state": MagicMock(state="unavailable")}
    assert event_filter(gone) is True
    assert event_filter({"entity_id": AC, "old_state": MagicMock(state="heat")}) is False
    assert event_filter({"entity_id": "sensor.x", "old_state": MagicMock(state="unknown")}) is False
    assert event_filter({"entity_id": AC, "old_state": None}) is False
    back(Event("state_changed", gone))
    clock.t += 30
    assert _mode(tracker, "off", changed_age=5) is None


def test_off_right_after_a_command_is_the_devices_own():
    """A Midea turns itself off on a command shortly after another (#337)."""
    tracker, clock = _tracker()
    _mode(tracker, "heat")
    clock.t += DEVICE_SETPOINT_SETTLE_SECONDS
    tracker.note_command(AC, "set_temperature", {"entity_id": AC, "temperature": 22})
    clock.t += 30
    assert _mode(tracker, "off", changed_age=25) is None


def test_off_long_after_a_command_counts():
    tracker, clock = _tracker()
    _mode(tracker, "heat")
    clock.t += DEVICE_SETPOINT_SETTLE_SECONDS
    tracker.note_command(AC, "set_temperature", {"entity_id": AC, "temperature": 22})
    clock.t += DEVICE_SETPOINT_MODE_REPORT_SECONDS + 30
    _mode(tracker, "heat")
    clock.t += 30
    assert _mode(tracker, "off", changed_age=10) == "off"


def test_off_with_unknown_change_time_after_a_command_is_not_judged():
    tracker, clock = _tracker()
    _mode(tracker, "heat")
    clock.t += DEVICE_SETPOINT_SETTLE_SECONDS
    tracker.note_command(AC, "set_temperature", {"entity_id": AC, "temperature": 22})
    clock.t += 30
    assert _mode(tracker, "off") is None


def test_off_after_an_own_off_was_shown_and_someone_switched_on_counts():
    tracker, clock = _tracker()
    _mode(tracker, "heat")
    _switch(tracker, "set_hvac_mode", {"hvac_mode": "off"}, "heat")
    for _ in range(DEVICE_SETPOINT_SETTLE_SECONDS // 30):
        clock.t += 30
        _mode(tracker, "off")
    clock.t += 30
    assert _mode(tracker, "heat", changed_age=10) == "on"
    clock.t += 30
    assert _mode(tracker, "off", changed_age=10) == "off"


def test_own_switch_on_is_no_switch():
    tracker, clock = _tracker()
    _mode(tracker, "off")
    _switch(tracker, "turn_on", {}, "off")
    for _ in range(DEVICE_SETPOINT_SETTLE_SECONDS // 30):
        clock.t += 30
        _mode(tracker, "off")
    clock.t += 30
    assert _mode(tracker, "heat", changed_age=10) is None


def test_on_in_another_mode_than_sent_counts_after_the_settle_window():
    tracker, clock = _tracker()
    _mode(tracker, "off")
    _switch(tracker, "set_hvac_mode", {"hvac_mode": "heat"}, "off")
    for _ in range(DEVICE_SETPOINT_SETTLE_SECONDS // 30):
        clock.t += 30
        _mode(tracker, "off")
    clock.t += 30
    assert _mode(tracker, "cool", changed_age=10) == "on"


def test_a_shown_own_off_still_settles_setpoint_reports():
    """observe_mode marks the switch shown; observe keeps treating the minute after it as a restore."""
    tracker, clock = _tracker()
    tracker.observe(AC, "heat", {"temperature": 21.0}, TOL, TOL)
    _mode(tracker, "heat")
    _switch(tracker, "set_hvac_mode", {"hvac_mode": "off"}, "heat")
    clock.t += 20
    _mode(tracker, "off")
    assert tracker.observe(AC, "off", {"temperature": 16.0}, TOL, TOL) == {}


def test_prune_forgets_mode_readings():
    tracker, clock = _tracker()
    _mode(tracker, "heat")
    tracker.note_command(AC, "set_temperature", {"entity_id": AC, "temperature": 22})
    tracker.prune(set())
    clock.t += 30
    assert _mode(tracker, "off") is None


def test_a_switch_that_went_through_after_failed_sends_settles_from_that_send():
    """#626 backoff: fails at 0/60/180, goes through at 420; the setpoint the unit restores is no turn (#637)."""
    tracker, clock = _tracker()
    start = clock.t
    _observe(tracker, 21.0, state="off")
    for at in (0, 60, 180, 420):
        clock.t = start + at
        tracker.note_command(
            EID, "set_hvac_mode", {"entity_id": EID, "hvac_mode": "heat"}, switch_to="heat", retry=at > 0
        )
        _observe(tracker, 21.0, state="off")
    clock.t = start + 450
    assert _observe(tracker, 21.0, state="heat") == {}
    clock.t = start + 480
    assert _observe(tracker, 24.0, state="heat") == {}


def test_track_tells_a_send_after_a_failed_one():
    from custom_components.roommind.control import mpc_controller

    tracker, clock = _tracker()
    hass = MagicMock()
    hass.states.get.return_value = MagicMock(state="off")
    tracker.async_track(hass)
    _, record = hass.bus.async_listen.call_args_list[0].args
    data = {"entity_id": EID, "hvac_mode": "heat"}

    def call():
        event = {"domain": "climate", "service": "set_hvac_mode", "service_data": data}
        record(Event("call_service", event, context=make_roommind_context()))

    _observe(tracker, 21.0, state="off")
    call()
    mpc_controller.command_backoff.failed(EID, "set_hvac_mode", data, mpc_controller._now())
    clock.t += DEVICE_SETPOINT_SETTLE_SECONDS
    call()
    mpc_controller.command_backoff.succeeded(EID, "set_hvac_mode")
    clock.t += 30
    _observe(tracker, 21.0, state="heat")
    clock.t += 30
    assert _observe(tracker, 24.0, state="heat") == {}


def _switch_on_with_boost(tracker, boost):
    tracker.note_command(EID, "set_hvac_mode", {"entity_id": EID, "hvac_mode": "heat"}, switch_to="heat")
    tracker.note_command(
        EID, "set_temperature", {"entity_id": EID, "temperature": boost, "hvac_mode": "heat"}, switch_to=None
    )


def test_a_dial_step_after_roommind_switched_the_trv_on_counts():
    """#259: the first step on an off TRV starts a run; the next one must not be taken for a restore."""
    tracker, clock = _tracker()
    _observe(tracker, 5.0, state="off")
    clock.t += DEVICE_SETPOINT_MODE_REPORT_SECONDS
    assert _observe(tracker, 23.0, state="off") == {"temperature": (5.0, 23.0)}
    _switch_on_with_boost(tracker, 29.5)
    clock.t += 30
    assert _observe(tracker, 29.5) == {}
    clock.t += 30
    assert _observe(tracker, 22.0) == {"temperature": (29.5, 22.0)}


def test_falling_back_to_the_value_before_the_switch_after_showing_the_send_is_no_turn():
    """tado X over Matter: takes heat and 29, shows 29, then its old value again."""
    tracker, clock = _tracker()
    _observe(tracker, 5.0, state="off")
    _switch_on_with_boost(tracker, 29.0)
    clock.t += 30
    assert _observe(tracker, 29.0) == {}
    clock.t += 10
    assert _observe(tracker, 5.0) == {}


def test_a_send_shown_before_the_commanded_mode_keeps_the_restore_window():
    tracker, clock = _tracker()
    _observe(tracker, 21.0, state="off")
    _switch_on_with_boost(tracker, 29.5)
    clock.t += 10
    assert _observe(tracker, 29.5, state="off") == {}
    clock.t += 20
    # The heat-mode setpoint the device restores with the switch
    assert _observe(tracker, 24.0) == {}


def test_a_third_value_after_the_switch_and_its_send_were_shown_counts():
    """Accepted: once the device showed the switch and RoomMind's send, a value that is neither
    the send nor the one before the switch is a turn, also within the minute after the switch."""
    tracker, clock = _tracker()
    _observe(tracker, 21.0, state="off")
    _switch_on_with_boost(tracker, 29.5)
    clock.t += 20
    assert _observe(tracker, 29.5) == {}
    clock.t += 20
    assert _observe(tracker, 24.0) == {"temperature": (29.5, 24.0)}
