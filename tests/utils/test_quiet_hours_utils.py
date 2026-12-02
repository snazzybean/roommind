"""Tests for quiet_hours_utils.py: the fan quiet hours of a room."""

from __future__ import annotations

from datetime import datetime

import pytest

from custom_components.roommind.utils.quiet_hours_utils import fan_quiet_hours, in_fan_quiet_hours


def _at(hhmm: str) -> datetime:
    hours, minutes = hhmm.split(":")
    return datetime(2026, 12, 2, int(hours), int(minutes))


def _room(start, end) -> dict:
    return {"fan_quiet_start": start, "fan_quiet_end": end}


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        ("22:00", "07:00", (1320, 420)),
        ("00:00", "23:59", (0, 1439)),
        ("13:30", "14:15", (810, 855)),
        ("", "07:00", None),
        ("22:00", "", None),
        (None, None, None),
        ("22:00", "22:00", None),
        ("22:00\n", "07:00", None),
        ("24:00", "07:00", None),
        ("7:00", "08:00", None),
        ("22:60", "07:00", None),
        (2200, "07:00", None),
    ],
)
def test_fan_quiet_hours(start, end, expected):
    assert fan_quiet_hours(_room(start, end)) == expected


def test_no_quiet_hours_without_the_fields():
    assert fan_quiet_hours({}) is None
    assert in_fan_quiet_hours({}, _at("23:00")) is False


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
    assert in_fan_quiet_hours(_room("22:00", "07:00"), _at(now)) is quiet


@pytest.mark.parametrize(
    ("now", "quiet"),
    [("12:59", False), ("13:00", True), ("14:29", True), ("14:30", False), ("23:00", False)],
)
def test_quiet_hours_within_a_day(now, quiet):
    assert in_fan_quiet_hours(_room("13:00", "14:30"), _at(now)) is quiet


def test_same_start_and_end_is_no_quiet_hours():
    assert in_fan_quiet_hours(_room("22:00", "22:00"), _at("22:00")) is False
