"""SetbackLimits: what setback a device takes, judged from its reports (#619)."""

from __future__ import annotations

import pytest

from custom_components.roommind.const import SETBACK_CONFIRM_SECONDS as C
from custom_components.roommind.const import SETBACK_PROBE_RESEND_SECONDS as RESEND
from custom_components.roommind.managers.setback_limit_tracker import HOLD, OFF, SEND, WAIT, SetbackLimits

EID = "climate.ac"


def _decide(limits, want, reported, now, *, side="heat", reported_at=None, step=1.0, last_allowed=17.0):
    return limits.decide(
        EID, side, want, reported=reported, reported_at=reported_at, now=now, step=step, last_allowed=last_allowed
    )


def _send(limits, want, now, *, side="heat", reported=29.0, ok=True, invalid=False, **kw):
    action, value = _decide(limits, want, reported, now, side=side, **kw)
    assert action == SEND
    limits.sent(EID, side, want, value, now, before=reported, ok=ok, invalid=invalid)
    return value


def _refuse(limits, want, now, *, side="heat", reported=29.0, **kw):
    """The device still shows ``reported`` a confirm window after the last send: the next value goes out."""
    action, value = _decide(limits, want, reported, now, side=side, reported_at=now, **kw)
    if action == SEND:
        limits.sent(EID, side, want, value, now, before=reported)
    return action, value


def test_a_taken_setback_is_held_and_learns_nothing():
    limits = SetbackLimits()
    _send(limits, 16.0, 0.0)
    assert _decide(limits, 16.0, 16.0, C, reported_at=C) == (HOLD, 16.0)
    assert limits.limit(EID, "heat") is None
    assert not limits.dirty


def test_no_verdict_before_the_device_reported_a_window_after_the_send():
    limits = SetbackLimits()
    _send(limits, 16.0, 0.0)
    assert _decide(limits, 16.0, 29.0, 30.0) == (WAIT, 16.0)
    # the window passed, but the last report came right after the send
    assert _decide(limits, 16.0, 29.0, C + 30, reported_at=5.0) == (WAIT, 16.0)
    assert limits.waiting_ok(EID)


def test_an_unreported_send_matching_the_device_after_ten_minutes_is_taken():
    limits = SetbackLimits()
    _send(limits, 16.0, 0.0)
    assert _decide(limits, 16.0, 16.0, RESEND, reported_at=1.0) == (HOLD, 16.0)


def test_a_refused_setback_steps_towards_the_target_and_learns_the_value_taken():
    limits = SetbackLimits()
    _send(limits, 16.0, 0.0)
    assert _refuse(limits, 16.0, C) == (SEND, 17.0)
    # shown at once, taken only once it still shows a window later
    assert _decide(limits, 16.0, 17.0, C + 30) == (WAIT, 17.0)
    assert limits.limit(EID, "heat") is None
    assert _decide(limits, 16.0, 17.0, 2 * C, reported_at=2 * C) == (HOLD, 17.0)
    assert limits.limit(EID, "heat") == 17.0
    assert limits.dirty
    # next night: straight to 17, nothing probed again
    assert _decide(limits, 16.0, 29.0, 9999.0) == (SEND, 17.0)


def test_a_device_holding_its_own_limit_is_taken_at_that_value():
    limits = SetbackLimits()
    _send(limits, 16.0, 0.0)
    assert _decide(limits, 16.0, 17.0, C, reported_at=C) == (HOLD, 17.0)
    assert limits.limit(EID, "heat") == 17.0
    assert _decide(limits, 16.0, 17.0, C + 100) == (HOLD, 17.0)


def test_a_send_shown_at_once_and_clamped_later_is_judged_by_the_later_value():
    """setpoint_limit with a delay: the integration shows 16 first, the device's 17 a minute later."""
    limits = SetbackLimits()
    _send(limits, 16.0, 0.0)
    assert _decide(limits, 16.0, 16.0, 30.0, reported_at=30.0) == (WAIT, 16.0)
    assert _decide(limits, 16.0, 17.0, C, reported_at=C) == (HOLD, 17.0)
    assert limits.limit(EID, "heat") == 17.0


def test_no_setback_short_of_the_target_turns_the_device_off():
    limits = SetbackLimits()
    _send(limits, 16.0, 0.0)
    assert _refuse(limits, 16.0, C) == (SEND, 17.0)
    assert _refuse(limits, 16.0, 2 * C) == (OFF, 18.0)
    assert limits.limit(EID, "heat") == 18.0
    # every later eco night: off at once
    assert _decide(limits, 16.0, 29.0, 5000.0)[0] == OFF
    # comfort 20 keeps its setback of 18
    assert _decide(limits, 18.0, 29.0, 5000.0, last_allowed=19.0) == (SEND, 18.0)


def _fail(limits, want, value, now, before=29.0, invalid=False):
    limits.sent(EID, "heat", want, value, now, before=before, ok=False, invalid=invalid)


def test_off_after_a_failed_call_is_not_kept():
    """A device that errored (offline, busy) may still take the value later: nothing is learned."""
    limits = SetbackLimits()
    _send(limits, 16.0, 0.0, ok=False)
    assert _decide(limits, 16.0, 29.0, C, reported_at=C) == (SEND, 16.0)
    _fail(limits, 16.0, 16.0, C)
    assert _decide(limits, 16.0, 29.0, 2 * C, reported_at=2 * C) == (SEND, 17.0)
    _fail(limits, 16.0, 17.0, 2 * C)
    assert not limits.waiting_ok(EID)
    assert _decide(limits, 16.0, 29.0, 3 * C, reported_at=3 * C) == (SEND, 17.0)
    _fail(limits, 16.0, 17.0, 3 * C)
    assert _decide(limits, 16.0, 29.0, 4 * C, reported_at=4 * C) == (OFF, 18.0)
    assert limits.limit(EID, "heat") is None


def test_one_error_then_recovery_learns_nothing():
    """A connection error on the first send: the same value goes out again and is taken."""
    limits = SetbackLimits()
    _send(limits, 16.0, 0.0, ok=False)
    assert _decide(limits, 16.0, 29.0, C, reported_at=C) == (SEND, 16.0)
    limits.sent(EID, "heat", 16.0, 16.0, C, before=29.0)
    assert _decide(limits, 16.0, 16.0, 2 * C, reported_at=2 * C) == (HOLD, 16.0)
    assert limits.limit(EID, "heat") is None


def test_a_late_report_of_the_next_send_is_taken_without_learning():
    """A cloud showing every value ~200 s late: 16 shows after 17 went out, then 17. No ping-pong."""
    limits = SetbackLimits()
    _send(limits, 16.0, 0.0)
    assert _refuse(limits, 16.0, C) == (SEND, 17.0)
    assert _decide(limits, 16.0, 16.0, C + 20, reported_at=C + 20) == (WAIT, 17.0)
    assert _decide(limits, 16.0, 16.0, 2 * C, reported_at=2 * C) == (HOLD, 16.0)
    assert _decide(limits, 16.0, 17.0, 2 * C + 20, reported_at=2 * C + 20) == (HOLD, 17.0)
    assert _decide(limits, 16.0, 17.0, 3 * C, reported_at=3 * C) == (HOLD, 17.0)
    assert limits.limit(EID, "heat") is None


def test_a_device_silent_for_ten_minutes_is_judged_by_what_it_shows():
    limits = SetbackLimits()
    _send(limits, 16.0, 0.0)
    assert _decide(limits, 16.0, 29.0, RESEND, reported_at=5.0) == (SEND, 17.0)


def test_a_late_report_of_an_earlier_send_counts_as_taken():
    """A slow cloud integration shows the first send only after the second went out."""
    limits = SetbackLimits()
    _send(limits, 16.0, 0.0)
    assert _refuse(limits, 16.0, C) == (SEND, 17.0)
    assert _decide(limits, 16.0, 16.0, 2 * C, reported_at=2 * C) == (HOLD, 16.0)
    assert limits.limit(EID, "heat") is None


def test_a_value_changed_on_the_device_meanwhile_is_no_answer():
    """Turned up on the remote while a setback was open: neither refused nor a limit."""
    limits = SetbackLimits()
    _send(limits, 16.0, 0.0)
    assert _decide(limits, 16.0, 24.0, C, reported_at=C) == (SEND, 16.0)
    assert limits.limit(EID, "heat") is None


def test_cooling_is_mirrored():
    limits = SetbackLimits()
    _send(limits, 26.0, 0.0, side="cool", reported=18.0, last_allowed=25.0)
    assert _refuse(limits, 26.0, C, side="cool", reported=18.0, last_allowed=25.0) == (SEND, 25.0)
    assert _refuse(limits, 26.0, 2 * C, side="cool", reported=18.0, last_allowed=25.0) == (OFF, 24.0)
    assert limits.limit(EID, "cool") == 24.0
    assert limits.limit(EID, "heat") is None


def test_a_new_setback_value_or_side_starts_afresh():
    limits = SetbackLimits()
    _send(limits, 16.0, 0.0)
    # target changed: the open send says nothing about the new value
    assert _decide(limits, 18.0, 29.0, C, reported_at=C, last_allowed=19.0) == (SEND, 18.0)
    limits.sent(EID, "heat", 18.0, 18.0, C, before=29.0)
    assert _decide(limits, 26.0, 18.0, 2 * C, side="cool", reported_at=2 * C, last_allowed=25.0) == (SEND, 26.0)


def test_another_command_drops_the_open_send():
    limits = SetbackLimits()
    _send(limits, 16.0, 0.0)
    limits.forget_probe(EID)
    assert not limits.waiting_ok(EID)
    assert _decide(limits, 16.0, 29.0, C, reported_at=C) == (SEND, 16.0)


def test_a_failed_send_waits_for_the_report_too():
    limits = SetbackLimits()
    _send(limits, 16.0, 0.0, ok=False)
    assert _decide(limits, 16.0, 29.0, 30.0) == (WAIT, 16.0)
    assert not limits.waiting_ok(EID)
    assert _decide(limits, 16.0, 29.0, C, reported_at=C) == (SEND, 16.0)


def test_without_a_learned_limit_a_setback_near_the_target_still_goes_out():
    """Eco 16.5 on a device whose minimum is 16: 16 is sent as before, not off."""
    limits = SetbackLimits()
    assert _decide(limits, 16.0, 29.0, 0.0, step=0.5, last_allowed=16.0) == (SEND, 16.0)
    assert _decide(limits, 16.0, 29.0, 0.0, step=1.0, last_allowed=15.5) == (SEND, 16.0)


def test_a_device_rounding_further_down_is_left_there_without_learning():
    limits = SetbackLimits()
    _send(limits, 16.5, 0.0, step=0.5, last_allowed=17.5)
    assert _decide(limits, 16.5, 16.0, C, reported_at=C, step=0.5, last_allowed=17.5) == (HOLD, 16.0)
    assert _decide(limits, 16.5, 16.0, C + 100, step=0.5, last_allowed=17.5) == (HOLD, 16.0)
    assert limits.limit(EID, "heat") is None


def test_a_device_leaving_the_value_it_held_starts_afresh():
    limits = SetbackLimits()
    _send(limits, 16.0, 0.0)
    assert _decide(limits, 16.0, 17.0, C, reported_at=C) == (HOLD, 17.0)
    # turned up on the remote: the learned 17 goes out again
    assert _decide(limits, 16.0, 22.0, C + 100, reported_at=C + 100) == (SEND, 17.0)


def test_state_round_trip_prune_and_bad_entries():
    limits = SetbackLimits()
    limits.load_state(
        {
            EID: {"heat": 17, "cool": "x", "dry": 3, "foo": True, "unit": "°C"},
            "climate.b": "bad",
            "climate.c": {"cool": 25.0, "unit": "°C"},
            "climate.f": {"heat": 63.0, "unit": "°F"},
            "climate.old": {"heat": 17.0},
        },
        "°C",
    )
    assert limits.get_state() == {EID: {"heat": 17.0, "unit": "°C"}, "climate.c": {"cool": 25.0, "unit": "°C"}}
    limits.sent("climate.c", "cool", 26.0, 26.0, 0.0, before=18.0)
    limits.prune({EID})
    assert limits.get_state() == {EID: {"heat": 17.0, "unit": "°C"}}
    assert limits.dirty
    assert not limits.waiting_ok("climate.c")
    limits.dirty = False
    limits.prune({EID})
    assert not limits.dirty
    limits.load_state(None, "°C")
    assert limits.get_state() == {}


@pytest.mark.parametrize("bad", [{"heat": None, "unit": "°C"}, {"heat": [1], "unit": "°C"}])
def test_unreadable_values_are_skipped(bad):
    limits = SetbackLimits()
    limits.load_state({EID: bad}, "°C")
    assert limits.get_state() == {}


def test_a_device_that_did_not_report_since_the_send_gets_it_again_after_ten_minutes():
    """A slow poller that writes no state after the command: no answer, no verdict."""
    limits = SetbackLimits()
    _send(limits, 16.0, 100.0)
    assert _decide(limits, 16.0, 29.0, 100.0 + RESEND, reported_at=50.0) == (SEND, 16.0)
    assert limits.limit(EID, "heat") is None


def test_a_series_with_an_error_learns_only_once_a_second_series_agrees():
    def night(limits, t):
        _send(limits, 16.0, t, ok=False)
        assert _decide(limits, 16.0, 29.0, t + C, reported_at=t + C) == (SEND, 16.0)
        _fail(limits, 16.0, 16.0, t + C)
        assert _decide(limits, 16.0, 29.0, t + 2 * C, reported_at=t + 2 * C) == (SEND, 17.0)
        limits.sent(EID, "heat", 16.0, 17.0, t + 2 * C, before=29.0)
        assert _decide(limits, 16.0, 17.0, t + 3 * C, reported_at=t + 3 * C) == (HOLD, 17.0)
        limits.forget_probe(EID)  # the next run

    limits = SetbackLimits()
    night(limits, 0.0)
    assert limits.limit(EID, "heat") is None
    night(limits, 10000.0)
    assert limits.limit(EID, "heat") == 17.0
    limits.prune(set())
    assert limits.get_state() == {}


def test_a_value_refused_as_invalid_is_judged_without_a_report():
    """#628: an integration writing state only on change leaves no report for a refused call."""
    limits = SetbackLimits()
    _send(limits, 16.0, 100.0, ok=False, invalid=True)
    assert _decide(limits, 16.0, 29.0, 100.0 + C - 1, reported_at=50.0) == (WAIT, 16.0)
    assert _decide(limits, 16.0, 29.0, 100.0 + C, reported_at=50.0) == (SEND, 16.0)
    _fail(limits, 16.0, 16.0, 100.0 + C, invalid=True)
    assert _decide(limits, 16.0, 29.0, 100.0 + 2 * C, reported_at=50.0) == (SEND, 17.0)
    _fail(limits, 16.0, 17.0, 100.0 + 2 * C, invalid=True)
    assert _decide(limits, 16.0, 29.0, 100.0 + 3 * C, reported_at=50.0) == (SEND, 17.0)
    _fail(limits, 16.0, 17.0, 100.0 + 3 * C, invalid=True)
    assert _decide(limits, 16.0, 29.0, 100.0 + 4 * C, reported_at=50.0) == (OFF, 18.0)


def test_another_error_on_a_silent_device_is_not_judged():
    """An outage on a device that stays silent: the same value again after the resend window, no step."""
    limits = SetbackLimits()
    for series in range(2):
        start = 100.0 + series * 10 * RESEND
        _send(limits, 16.0, start, ok=False)
        assert _decide(limits, 16.0, 29.0, start + C, reported_at=50.0) == (WAIT, 16.0)
        assert _decide(limits, 16.0, 29.0, start + RESEND, reported_at=50.0) == (SEND, 16.0)
        _fail(limits, 16.0, 16.0, start + RESEND)
        assert _decide(limits, 16.0, 29.0, start + 2 * RESEND, reported_at=50.0) == (SEND, 16.0)
        limits.forget_probe(EID)
    assert limits.limit(EID, "heat") is None
    assert not limits.dirty
