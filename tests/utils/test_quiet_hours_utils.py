"""Fan quiet hours per device: switched on per fan, general or own times, the window over midnight."""

from __future__ import annotations

from datetime import datetime

import pytest

from custom_components.roommind.utils.quiet_hours_utils import in_quiet_hours, quiet_hours

DEVICES = ("ventilation", "room_fan")


def _at(hhmm: str) -> datetime:
    hours, minutes = hhmm.split(":")
    return datetime(2026, 12, 2, int(hours), int(minutes))


def _own(start, end, *, device="ventilation", enabled=True) -> dict:
    """A room whose device has quiet hours of its own."""
    p = f"{device}_quiet"
    return {f"{p}_enabled": enabled, f"{p}_custom": True, f"{p}_start": start, f"{p}_end": end}


def _general(start, end) -> dict:
    return {"fan_quiet_start": start, "fan_quiet_end": end}


def _on(device="ventilation") -> dict:
    return {f"{device}_quiet_enabled": True}


NO_SETTINGS: dict = {}


@pytest.mark.parametrize("device", DEVICES)
@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        ("22:00", "07:00", (1320, 420)),
        ("00:00", "23:59", (0, 1439)),
        ("13:30", "14:15", (810, 855)),
        ("22:00", "22:00", None),
    ],
)
def test_own_times(device, start, end, expected):
    assert quiet_hours(_own(start, end, device=device), _general("01:00", "02:00"), device) == expected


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
    assert quiet_hours(_own(start, end), _general("01:00", "02:30"), "ventilation") == (60, 150)


def test_each_device_apart():
    """Quiet hours of the ventilation say nothing about the room fan, and the other way round."""
    room = {**_own("22:00", "07:00"), **_own("13:00", "14:00", device="room_fan", enabled=False)}
    assert quiet_hours(room, NO_SETTINGS, "ventilation") == (1320, 420)
    assert quiet_hours(room, NO_SETTINGS, "room_fan") is None
    room = {**room, "room_fan_quiet_enabled": True}
    assert quiet_hours(room, NO_SETTINGS, "room_fan") == (780, 840)
    assert in_quiet_hours(room, NO_SETTINGS, "ventilation", _at("13:30")) is False
    assert in_quiet_hours(room, NO_SETTINGS, "room_fan", _at("13:30")) is True


@pytest.mark.parametrize("device", DEVICES)
def test_general_times_from_the_settings(device):
    assert quiet_hours(_on(device), _general("23:00", "06:30"), device) == (1380, 390)
    # The room's stored times count only with <device>_quiet_custom
    room = {**_on(device), f"{device}_quiet_start": "13:00", f"{device}_quiet_end": "14:00"}
    assert quiet_hours(room, _general("23:00", "06:30"), device) == (1380, 390)
    assert quiet_hours({**room, f"{device}_quiet_custom": False}, _general("23:00", "06:30"), device) == (1380, 390)


@pytest.mark.parametrize("device", DEVICES)
@pytest.mark.parametrize(
    "settings",
    [NO_SETTINGS, _general("", ""), _general("22:00", ""), _general("", "07:00")],
)
def test_no_general_times_by_default(device, settings):
    """Without general times (the default) a fan switched on for the general ones has none."""
    assert quiet_hours(_on(device), settings, device) is None
    assert in_quiet_hours(_on(device), settings, device, _at("03:00")) is False
    assert quiet_hours(_own("", "", device=device), settings, device) is None
    assert quiet_hours(_own("13:00", "14:00", device=device), settings, device) == (780, 840)


def test_general_times_the_same_twice_are_none():
    assert quiet_hours(_on(), _general("22:00", "22:00"), "ventilation") is None


def test_old_room_wide_fields_count_for_nothing():
    """The room-wide fields of an unreleased build switch neither fan."""
    room = {"fan_quiet_enabled": True, "fan_quiet_custom": True, "fan_quiet_start": "00:00", "fan_quiet_end": "23:59"}
    for device in DEVICES:
        assert quiet_hours(room, NO_SETTINGS, device) is None


def test_off_keeps_the_times_but_has_no_quiet_hours():
    """Switched off: none, whatever is stored; switched on again: the same times back."""
    room = _own("21:00", "06:00", enabled=False)
    assert quiet_hours(room, NO_SETTINGS, "ventilation") is None
    assert quiet_hours({**room, "ventilation_quiet_enabled": True}, NO_SETTINGS, "ventilation") == (1260, 360)
    assert quiet_hours({}, NO_SETTINGS, "ventilation") is None
    assert in_quiet_hours({}, NO_SETTINGS, "room_fan", _at("23:00")) is False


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
    assert in_quiet_hours(_own("22:00", "07:00"), NO_SETTINGS, "ventilation", _at(now)) is quiet
    assert in_quiet_hours(_on("room_fan"), _general("22:00", "07:00"), "room_fan", _at(now)) is quiet


@pytest.mark.parametrize(
    ("now", "quiet"),
    [("12:59", False), ("13:00", True), ("14:29", True), ("14:30", False), ("23:00", False)],
)
def test_quiet_hours_within_a_day(now, quiet):
    assert in_quiet_hours(_own("13:00", "14:30"), NO_SETTINGS, "ventilation", _at(now)) is quiet


def test_same_start_and_end_is_no_quiet_hours():
    assert in_quiet_hours(_own("22:00", "22:00"), NO_SETTINGS, "ventilation", _at("22:00")) is False
