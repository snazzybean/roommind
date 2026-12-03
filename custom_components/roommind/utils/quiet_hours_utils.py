"""Quiet hours for a room's fans: its ventilation and its room fan, each with its own.

Switched on per device of the room (``ventilation_quiet_enabled``, ``room_fan_quiet_enabled``).
The times ("HH:MM", Home Assistant's time zone) are the general ``fan_quiet_start`` and
``fan_quiet_end`` of the settings, or with ``<device>_quiet_custom`` the room's own
``<device>_quiet_start`` and ``<device>_quiet_end``. Switching either off keeps the stored times.
The window runs from the start up to the end, over midnight when the end is earlier
(22:00-07:00); the same time twice means no quiet hours.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal

from ..const import DEFAULT_FAN_QUIET_END, DEFAULT_FAN_QUIET_START, FAN_QUIET_TIME_PATTERN

QuietDevice = Literal["ventilation", "room_fan"]

_TIME = re.compile(FAN_QUIET_TIME_PATTERN)


def _minute_of_day(value: Any) -> int | None:
    if not isinstance(value, str) or not _TIME.match(value):
        return None
    hours, minutes = value.split(":")
    return int(hours) * 60 + int(minutes)


def _times(source: dict, prefix: str, start_default: Any = None, end_default: Any = None) -> tuple[int, int] | None:
    start = _minute_of_day(source.get(f"{prefix}_start", start_default))
    end = _minute_of_day(source.get(f"{prefix}_end", end_default))
    if start is None or end is None:
        return None
    return start, end


def quiet_hours(room: dict, settings: dict, device: QuietDevice) -> tuple[int, int] | None:
    """The device's quiet hours as (start, end) minute of the day; None while off or without a window.

    The room's own times for the device while it uses them (``<device>_quiet_custom``), else the
    general ones; own times not filled in fall back to the general ones.
    """
    prefix = f"{device}_quiet"
    if not room.get(f"{prefix}_enabled", False):
        return None
    times = _times(room, prefix) if room.get(f"{prefix}_custom", False) else None
    if times is None:
        times = _times(settings, "fan_quiet", DEFAULT_FAN_QUIET_START, DEFAULT_FAN_QUIET_END)
    if times is None or times[0] == times[1]:
        return None
    return times


def in_quiet_hours(room: dict, settings: dict, device: QuietDevice, now: datetime) -> bool:
    """Whether ``now`` (local wall clock) lies in the device's quiet hours: start included, end not."""
    window = quiet_hours(room, settings, device)
    if window is None:
        return False
    start, end = window
    minute = now.hour * 60 + now.minute
    if start < end:
        return start <= minute < end
    return minute >= start or minute < end
