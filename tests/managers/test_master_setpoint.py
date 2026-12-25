"""Setpoint of a climate master from what its rooms need (#642)."""

from __future__ import annotations

import pytest

from custom_components.roommind.const import HEAD_OFFSET_MIN_SAMPLES, MODE_COOLING, MODE_HEATING
from custom_components.roommind.managers.head_offset_tracker import HeadOffsetTracker, shared_offset_key
from custom_components.roommind.managers.master_setpoint import MasterSetpoints
from custom_components.roommind.managers.shared_device_arbiter import RoomVote

EID = "climate.boiler"


def vote(area: str, temp: float | None, target: float | None = 21.0, mode: str = MODE_HEATING) -> RoomVote:
    side = {"heat_target": target} if mode == MODE_HEATING else {"cool_target": target}
    return RoomVote(area, mode, temp=temp, fed=True, **side)


def ask(ctl: MasterSetpoints, *votes: RoomVote, reading=None, now=0.0, running=True, mode=MODE_HEATING):
    return ctl.setpoint(EID, mode, list(votes), reading=reading, running=running, now=now)


@pytest.fixture
def ctl() -> MasterSetpoints:
    return MasterSetpoints(HeadOffsetTracker())


def test_the_furthest_room_sets_the_gap(ctl):
    # 0.5 K short: four times that, and never more than full power needs
    assert ask(ctl, vote("a", 20.9), vote("b", 20.5)) == 22.5
    ctl.rest(EID, 10)
    assert ask(ctl, vote("a", 20.0), now=20) == 23.0
    ctl.rest(EID, 30)
    assert ask(ctl, vote("a", 16.0), now=40) == 21.0, "far off, the target itself is gap enough"


def test_small_moves_are_not_sent(ctl):
    assert ask(ctl, vote("a", 20.5)) == 22.5
    assert ask(ctl, vote("a", 20.6), now=30) == 22.5
    assert ask(ctl, vote("a", 20.8), now=60) == 21.5


def test_the_setpoint_is_meant_for_the_thermostats_own_reading():
    offsets = HeadOffsetTracker()
    key = shared_offset_key(EID, "a")
    for i in range(HEAD_OFFSET_MIN_SAMPLES + 2):
        offsets.observe(key, "heating", 18.0, 20.0, i * 300.0)
    assert ask(MasterSetpoints(offsets), vote("a", 20.5)) == 20.5


def test_a_thermostat_in_a_warm_room_is_kept_running(ctl):
    assert ask(ctl, vote("a", 20.5), reading=24.0) == 25.0
    # Its reading may move, the setpoint does not follow; only standing still raises it
    assert ask(ctl, vote("a", 20.5), reading=24.6, now=30) == 25.0
    assert ask(ctl, vote("a", 20.5), reading=25.0, running=False, now=60) == 25.0
    assert ask(ctl, vote("a", 20.5), reading=25.0, running=False, now=240) == 26.5


def test_run_on_keeps_the_last_setpoint_and_a_rest_forgets_it(ctl):
    assert ask(ctl) is None
    ask(ctl, vote("a", 20.5))
    assert ask(ctl, now=30) == 22.5
    ctl.rest(EID, 60)
    assert ask(ctl, now=90) is None


def test_rooms_without_reading_or_target(ctl):
    assert ask(ctl, vote("a", None)) == 21.0
    ctl.rest(EID, 10)
    assert ask(ctl, vote("a", 18.0, None), now=20) is None


def test_cooling_is_the_mirror(ctl):
    assert ask(ctl, vote("a", 24.5, 24.0, MODE_COOLING), mode=MODE_COOLING) == 22.5


def test_a_setpoint_off_the_grid_is_not_rounded_below_the_one_that_keeps_it_running(ctl):
    assert ask(ctl, vote("a", 20.9), reading=22.2) == 23.5


def test_gone_masters_are_forgotten(ctl):
    ask(ctl, vote("a", 20.5))
    ctl.prune(["climate.other"])
    assert ask(ctl, now=30) is None
