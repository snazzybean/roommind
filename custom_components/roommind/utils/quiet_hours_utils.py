"""Quiet hours for a room's fans: the ventilation and the room fan stay off in them.

Switched on per room (``fan_quiet_enabled``). The times ("HH:MM", Home Assistant's time zone)
are the general ``fan_quiet_start`` and ``fan_quiet_end`` of the settings, or with
``fan_quiet_custom`` the room's own fields of the same names. Switching either off keeps the
stored times. The window runs from the start up to the end, over midnight when the end is
earlier (22:00-07:00); the same time twice means no quiet hours.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from ..const import DEFAULT_FAN_QUIET_END, DEFAULT_FAN_QUIET_START, FAN_QUIET_TIME_PATTERN

_TIME = re.compile(FAN_QUIET_TIME_PATTERN)


def _minute_of_day(value: Any) -> int | None:
    if not isinstance(value, str) or not _TIME.match(value):
        return None
    hours, minutes = value.split(":")
    return int(hours) * 60 + int(minutes)


def _times(source: dict, start_default: Any = None, end_default: Any = None) -> tuple[int, int] | None:
    start = _minute_of_day(source.get("fan_quiet_start", start_default))
    end = _minute_of_day(source.get("fan_quiet_end", end_default))
    if start is None or end is None:
        return None
    return start, end


def fan_quiet_hours(room: dict, settings: dict) -> tuple[int, int] | None:
    """The room's quiet hours as (start, end) minute of the day; None while off or without a window.

    The room's own times while it has them (``fan_quiet_custom``), else the general ones; own
    times not filled in fall back to the general ones.
    """
    if not room.get("fan_quiet_enabled", False):
        return None
    times = _times(room) if room.get("fan_quiet_custom", False) else None
    if times is None:
        times = _times(settings, DEFAULT_FAN_QUIET_START, DEFAULT_FAN_QUIET_END)
    if times is None or times[0] == times[1]:
        return None
    return times


def in_fan_quiet_hours(room: dict, settings: dict, now: datetime) -> bool:
    """Whether ``now`` (local wall clock) lies in the room's quiet hours: start included, end not."""
    window = fan_quiet_hours(room, settings)
    if window is None:
        return False
    start, end = window
    minute = now.hour * 60 + now.minute
    if start < end:
        return start <= minute < end
    return minute >= start or minute < end
