"""BoostLimits (#624): what proportional AC setpoints a device refuses and takes in a mode, in memory."""

from __future__ import annotations

import logging

from custom_components.roommind.const import SETBACK_CONFIRM_SECONDS as C
from custom_components.roommind.managers.boost_limit_tracker import REFUSE_SECONDS as R
from custom_components.roommind.managers.boost_limit_tracker import RETRY_MAX_SECONDS, RETRY_SECONDS, BoostLimits

E = "climate.hp"


def _judge(b, reported, at, *, mode="cool", now=None, step=1.0):
    b.judge(E, mode=mode, reported=reported, reported_at=at, now=at if now is None else now, step=step)


def _refuse(b, value=8.0, before=24.0, t=0.0, side="cool"):
    """A series of *value* the device ignores, judged at t + R."""
    b.sent(E, side, value, before, t, step=1.0, ok=True)
    _judge(b, before, t + R, mode=side)


def _take(b, value, before, t, side="cool"):
    b.sent(E, side, value, before, t, step=1.0, ok=True)
    _judge(b, value, t + C, mode=side)


def test_nothing_is_limited_before_a_refusal():
    b = BoostLimits()
    assert b.limit(E, "cool", 17.0, 0.0) is None
    assert b.clamp(E, "cool", 8.0, 17.0, 0.0) == 8.0


def test_a_refusal_sends_the_target_and_keeps_it(caplog):
    b = BoostLimits()
    with caplog.at_level(logging.INFO):
        _refuse(b)
    assert "does not take a cool setpoint of 8.0" in caplog.text
    assert b.get_state() == {E: {"cool": [8.0, 24.0]}}
    assert b.clamp(E, "cool", 8.0, 17.0, R) == 17.0
    assert b.clamp(E, "cool", 19.0, 17.0, R) == 19.0  # shallower sends pass
    _take(b, 17.0, 24.0, R)
    assert b.get_state() == {E: {"cool": [8.0, 17.0]}}
    assert b.limit(E, "cool", 17.0, R + C) == 17.0
    assert b.limit(E, "cool", 20.0, R + C) == 17.0  # deepest value taken
    assert b.limit(E, "cool", 15.0, R + C) == 15.0  # a deeper target goes out as before


def test_a_clamping_unit_keeps_its_clamp():
    """Shows 16 for a sent 8: the first series has no answer, the next one is held at 16."""
    b = BoostLimits()
    b.sent(E, "cool", 8.0, 24.0, 0.0, step=1.0, ok=True)
    _judge(b, 16.0, R)
    assert E not in b._probes and b.get_state() == {}
    _refuse(b, 8.0, 16.0, R)
    assert b.get_state() == {E: {"cool": [8.0, 16.0]}}
    assert b.limit(E, "cool", 17.0, 2 * R) == 16.0
    b.sent(E, "cool", 16.0, 16.0, 2 * R, step=1.0, ok=True)  # what it shows: no series
    assert E not in b._probes


def test_the_heat_side_mirrors_it():
    b = BoostLimits()
    _refuse(b, 34.0, 31.0, side="heat")  # Daikin: heats up to 31, shows 31 for 34
    assert b.get_state() == {E: {"heat": [34.0, 31.0]}}
    assert b.clamp(E, "heat", 34.0, 21.0, R) == 31.0
    assert b.clamp(E, "heat", 30.0, 21.0, R) == 30.0


def test_a_refused_target_goes_out_as_before():
    b = BoostLimits()
    _refuse(b)
    _refuse(b, 12.0, 24.0, R)  # custom 12 on a unit taking nothing below 16
    assert b.get_state() == {E: {"cool": [12.0, 24.0]}}
    assert b.limit(E, "cool", 12.0, 2 * R) == 12.0


def test_a_refusal_shallower_than_the_taken_value_falls_back_to_what_it_holds():
    b = BoostLimits()
    _refuse(b)
    _take(b, 15.0, 24.0, R)
    _refuse(b, 15.0, 20.0, R + C)  # changed device: refuses 15 now, holds 20
    assert b.get_state() == {E: {"cool": [15.0, 20.0]}}


def test_the_unlimited_value_goes_out_again_after_an_hour_then_less_often():
    b = BoostLimits()
    _refuse(b)
    retry = R + RETRY_SECONDS
    assert b.limit(E, "cool", 17.0, retry - 1) == 17.0
    gap = RETRY_SECONDS
    for _ in range(8):
        assert b.limit(E, "cool", 17.0, retry - 1) == 17.0
        assert b.limit(E, "cool", 17.0, retry) is None
        assert b.limit(E, "cool", 17.0, retry + 100) is None  # while it is judged
        _refuse(b, 8.0, 17.0, retry + 10)
        assert b.limit(E, "cool", 17.0, retry + 10 + R) == 17.0  # refused: the window ends
        gap = min(gap * 2, RETRY_MAX_SECONDS)
        retry += 10 + R + gap
    assert gap == RETRY_MAX_SECONDS
    assert b.get_state() == {E: {"cool": [8.0, 24.0]}}


def test_a_retry_nobody_judges_keeps_the_hour():
    b = BoostLimits()
    _refuse(b)
    retry = R + RETRY_SECONDS
    assert b.limit(E, "cool", 17.0, retry) is None
    assert b.limit(E, "cool", 17.0, retry + R + 60) == 17.0
    assert b.limit(E, "cool", 17.0, retry + RETRY_SECONDS - 1) == 17.0
    assert b.limit(E, "cool", 17.0, retry + RETRY_SECONDS) is None
    assert b._limits[(E, "cool")].retry_gap == RETRY_SECONDS


def test_a_take_of_the_refused_value_ends_the_limit(caplog):
    b = BoostLimits()
    _refuse(b)
    with caplog.at_level(logging.INFO):
        _take(b, 8.0, 17.0, RETRY_SECONDS)
    assert "proportional setpoints unlimited" in caplog.text
    assert b.get_state() == {}


def test_a_lost_target_send_heals_with_the_next_take():
    """The target moved 22 -> 17 and its send was lost for 10 min: 17 refused, then taken."""
    b = BoostLimits()
    _refuse(b)
    _take(b, 22.0, 24.0, R)
    _refuse(b, 17.0, 22.0, R + C)
    assert b.get_state() == {E: {"cool": [17.0, 22.0]}}
    assert b.limit(E, "cool", 17.0, 2 * R + C) == 17.0
    _take(b, 17.0, 22.0, 2 * R + C)
    assert b.get_state() == {}


def test_only_values_out_long_enough_are_refused():
    """A cloud unit: 8 at 0, the target 21 at 290 s; at 600 s only 8 has had its time."""
    b = BoostLimits()
    b.sent(E, "cool", 8.0, 24.0, 0.0, step=1.0, ok=True)
    b.sent(E, "cool", 21.0, 24.0, 290.0, step=1.0, ok=True)
    _judge(b, 24.0, R)
    assert b.get_state() == {E: {"cool": [8.0, 24.0]}}
    assert b.limit(E, "cool", 21.0, R) == 21.0


def test_a_held_series_waits_while_its_only_values_are_young():
    b = BoostLimits()
    b.sent(E, "cool", 23.0, 24.0, 0.0, step=1.0, ok=True)  # within a step: never refused
    b.sent(E, "cool", 21.0, 24.0, 500.0, step=1.0, ok=True)
    _judge(b, 24.0, R)
    assert E in b._probes
    _judge(b, 24.0, 500.0 + R)
    assert b.get_state() == {E: {"cool": [21.0, 24.0]}}


def test_an_echo_of_a_resend_is_no_take():
    b = BoostLimits()
    b.sent(E, "cool", 8.0, 24.0, 0.0, step=1.0, ok=True)
    b.sent(E, "cool", 8.0, 24.0, 300.0, step=1.0, ok=True)
    _judge(b, 8.0, 300.0 + C - 1)  # the echo of the resend
    _judge(b, 24.0, R)
    assert b.get_state() == {E: {"cool": [8.0, 24.0]}}


def test_an_echo_at_the_end_of_the_window_waits_for_the_device():
    b = BoostLimits()
    b.sent(E, "cool", 8.0, 24.0, 0.0, step=1.0, ok=True)
    b.sent(E, "cool", 8.0, 24.0, R - 10, step=1.0, ok=True)
    _judge(b, 8.0, R)  # echo of the resend: neither take nor answer
    assert E in b._probes
    _judge(b, 24.0, R - 10 + C)
    assert b.get_state() == {E: {"cool": [8.0, 24.0]}}


def test_no_verdict_before_the_window_or_without_a_report():
    b = BoostLimits()
    b.sent(E, "cool", 8.0, 24.0, 0.0, step=1.0, ok=True)
    _judge(b, 24.0, R - 1)
    _judge(b, 24.0, R - 1, now=R + 100)  # no report since the window ended
    b.judge(E, mode="cool", reported=24.0, reported_at=None, now=R + 100, step=1.0)
    b.judge("climate.other", mode="cool", reported=24.0, reported_at=R, now=R, step=1.0)
    assert b.get_state() == {}
    assert E in b._probes


def test_a_late_report_of_the_value_is_a_take():
    b = BoostLimits()
    _refuse(b)
    b.sent(E, "cool", 17.0, 24.0, R, step=1.0, ok=True)
    _judge(b, 24.0, R + 300)
    _judge(b, 17.0, R + 400)
    assert b.get_state() == {E: {"cool": [8.0, 17.0]}}


def test_the_shallowest_ripe_value_of_a_series_is_refused():
    b = BoostLimits()
    for v in (8.0, 10.0, 10.0):
        b.sent(E, "cool", v, 24.0, 0.0, step=1.0, ok=True)
    _judge(b, 24.0, R)
    assert b.get_state() == {E: {"cool": [10.0, 24.0]}}


def test_sends_within_a_step_are_never_refused_but_can_be_taken():
    b = BoostLimits()
    b.sent(E, "cool", 23.5, 24.0, 0.0, step=1.0, ok=True)
    _judge(b, 24.0, R)
    assert b.get_state() == {} and E not in b._probes
    _refuse(b)
    _take(b, 17.5, 18.0, R)
    assert b.get_state() == {E: {"cool": [8.0, 17.5]}}
    b.sent(E, "cool", 18.0, 18.0, R + C, step=1.0, ok=True)  # not beyond what it shows
    assert E not in b._probes


def test_a_rounded_answer_is_a_take():
    b = BoostLimits()
    _refuse(b)
    b.sent(E, "cool", 17.3, 24.0, R, step=1.0, ok=True)
    _judge(b, 17.0, R + C)
    assert b.get_state() == {E: {"cool": [8.0, 17.3]}}


def test_another_mode_or_no_setpoint_drops_the_series_unjudged():
    b = BoostLimits()
    b.sent(E, "cool", 8.0, 24.0, 0.0, step=1.0, ok=True)
    _judge(b, 24.0, R, mode="heat")
    assert E not in b._probes
    b.sent(E, "cool", 8.0, 24.0, 0.0, step=1.0, ok=True)
    _judge(b, None, R)
    assert E not in b._probes and b.get_state() == {}


def test_another_value_is_no_answer():
    b = BoostLimits()
    b.sent(E, "cool", 8.0, 24.0, 0.0, step=1.0, ok=True)
    _judge(b, 21.0, R)  # remote
    assert E not in b._probes and b.get_state() == {}


def test_a_new_value_shown_before_starts_a_new_series():
    b = BoostLimits()
    b.sent(E, "cool", 8.0, 24.0, 0.0, step=1.0, ok=True)
    b.sent(E, "cool", 8.0, 21.0, 300.0, step=1.0, ok=True)
    assert b._probes[E].before == 21.0 and b._probes[E].at == 300.0


def test_errors_alone_never_start_a_limit():
    b = BoostLimits()
    for t in (0.0, 30.0, 60.0):
        b.sent(E, "cool", 8.0, 24.0, t, step=1.0, ok=False)
    assert b.get_state() == {}
    _judge(b, 24.0, R)  # still the old value ten minutes later: refused
    assert b.get_state() == {E: {"cool": [8.0, 24.0]}}


def test_two_errors_in_a_row_on_a_retry_end_it():
    b = BoostLimits()
    _refuse(b)
    retry = R + RETRY_SECONDS
    assert b.limit(E, "cool", 17.0, retry) is None
    b.sent(E, "cool", 7.0, 17.0, retry, step=1.0, ok=False)
    b.sent(E, "cool", 8.0, 17.0, retry + 30, step=1.0, ok=False)  # another value starts over
    b.sent(E, "cool", 8.0, 17.0, retry + 60, step=1.0, ok=True)
    b.sent(E, "cool", 8.0, 17.0, retry + 90, step=1.0, ok=False)
    assert b.limit(E, "cool", 17.0, retry + 90) is None
    b.sent(E, "cool", 8.0, 17.0, retry + 120, step=1.0, ok=False)
    assert b.limit(E, "cool", 17.0, retry + 120) == 17.0
    assert E not in b._probes
    assert b._limits[(E, "cool")].retry_gap == 2 * RETRY_SECONDS


def test_errors_outside_a_retry_or_for_a_shallower_value_refuse_nothing_at_once():
    b = BoostLimits()
    _refuse(b)
    for t in (0.0, 30.0):
        b.sent(E, "cool", 12.0, 24.0, R + t, step=1.0, ok=False)
    retry = R + RETRY_SECONDS
    assert b.limit(E, "cool", 17.0, retry) is None
    for t in (0.0, 30.0):
        b.sent(E, "cool", 12.0, 24.0, retry + t, step=1.0, ok=False)
    assert b.get_state() == {E: {"cool": [8.0, 24.0]}}
    assert E in b._probes


def test_a_deeper_take_than_a_known_one_counts_a_shallower_one_not():
    b = BoostLimits()
    _refuse(b)
    _take(b, 17.0, 24.0, R)
    _take(b, 19.0, 21.0, R + C)
    assert b.get_state() == {E: {"cool": [8.0, 17.0]}}
    _take(b, 16.0, 17.0, R + 2 * C)
    assert b.get_state() == {E: {"cool": [8.0, 16.0]}}


def test_a_take_without_a_limit_learns_nothing():
    b = BoostLimits()
    _take(b, 8.0, 24.0, 0.0)
    assert b.get_state() == {}


def test_forget_probe_prune_and_clear():
    b = BoostLimits()
    b.sent(E, "cool", 8.0, 24.0, 0.0, step=1.0, ok=True)
    b.forget_probe(E)
    assert E not in b._probes
    _refuse(b)
    b.sent(E, "cool", 17.0, 24.0, R, step=1.0, ok=True)
    b.prune({"climate.other"})
    assert b.get_state() == {} and b._probes == {}
    _refuse(b)
    b.prune({E})
    assert b.get_state() != {}
    b.clear()
    assert b.get_state() == {}
