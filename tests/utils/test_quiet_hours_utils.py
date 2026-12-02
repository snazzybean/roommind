"""Tests for quiet_hours_utils.py: the fan quiet hours of a room."""

from __future__ import annotations

from datetime import datetime

import pytest

from custom_components.roommind.utils.quiet_hours_utils import fan_quiet_hours, in_fan_quiet_hours


def _at(hhmm: str) -> datetime:
    hours, minutes = hhmm.split(":")
    return datetime(2026, 12, 2, int(hours), int(minutes))


def _own(start, end, *, enabled=True) -> dict:
    """A room with quiet hours of its own."""
    return {"fan_quiet_enabled": enabled, "fan_quiet_custom": True, "fan_quiet_start": start, "fan_quiet_end": end}


def _general(start, end) -> dict:
    return {"fan_quiet_start": start, "fan_quiet_end": end}


ON = {"fan_quiet_enabled": True}
NO_SETTINGS: dict = {}


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        ("22:00", "07:00", (1320, 420)),
        ("00:00", "23:59", (0, 1439)),
        ("13:30", "14:15", (810, 855)),
        ("22:00", "22:00", None),
    ],
)
def test_own_times(start, end, expected):
    assert fan_quiet_hours(_own(start, end), _general("01:00", "02:00")) == expected


@pytest.mark.parametrize(
    ("start", "end"),
    [
        ("", "07:00"),
        ("22:00", ""),
        (None, None),
        ("22:00\n", "07:00"),
        ("24:00", "07:00"),
        ("7:00", "08:00"),
        ("22:60", "07:00"),
        (2200, "07:00"),
    ],
)
def test_own_times_not_usable_fall_back_to_the_general_ones(start, end):
    assert fan_quiet_hours(_own(start, end), _general("01:00", "02:30")) == (60, 150)


def test_general_times_from_the_settings():
    assert fan_quiet_hours(ON, _general("23:00", "06:30")) == (1380, 390)
    # The room's stored times count only with fan_quiet_custom
    room = {**ON, "fan_quiet_start": "13:00", "fan_quiet_end": "14:00"}
    assert fan_quiet_hours(room, _general("23:00", "06:30")) == (1380, 390)
    assert fan_quiet_hours({**room, "fan_quiet_custom": False}, _general("23:00", "06:30")) == (1380, 390)


def test_general_times_default_to_the_night():
    assert fan_quiet_hours(ON, NO_SETTINGS) == (1320, 420)


def test_general_times_the_same_twice_are_none():
    assert fan_quiet_hours(ON, _general("22:00", "22:00")) is None


def test_off_keeps_the_times_but_has_no_quiet_hours():
    """Switched off: none, whatever is stored; switched on again: the same times back."""
    room = _own("21:00", "06:00", enabled=False)
    assert fan_quiet_hours(room, NO_SETTINGS) is None
    assert fan_quiet_hours({**room, "fan_quiet_enabled": True}, NO_SETTINGS) == (1260, 360)
    assert fan_quiet_hours({}, NO_SETTINGS) is None
    assert in_fan_quiet_hours({}, NO_SETTINGS, _at("23:00")) is False


@pytest.mark.parametrize(
    ("now", "quiet"),
    [
        ("21:59", False),
        ("22:00", True),
        ("23:59", True),
        ("00:00", True),
        ("06:59", True),
        ("07:00", False),
        ("12:00", False),
    ],
)
def test_quiet_hours_over_midnight(now, quiet):
    assert in_fan_quiet_hours(_own("22:00", "07:00"), NO_SETTINGS, _at(now)) is quiet
    assert in_fan_quiet_hours(ON, _general("22:00", "07:00"), _at(now)) is quiet


@pytest.mark.parametrize(
    ("now", "quiet"),
    [("12:59", False), ("13:00", True), ("14:29", True), ("14:30", False), ("23:00", False)],
)
def test_quiet_hours_within_a_day(now, quiet):
    assert in_fan_quiet_hours(_own("13:00", "14:30"), NO_SETTINGS, _at(now)) is quiet


def test_same_start_and_end_is_no_quiet_hours():
    assert in_fan_quiet_hours(_own("22:00", "22:00"), NO_SETTINGS, _at("22:00")) is False
