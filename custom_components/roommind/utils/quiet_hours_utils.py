"""Quiet hours for a room's fans: the ventilation and the room fan stay off in them.

Set per room as ``fan_quiet_start`` and ``fan_quiet_end`` ("HH:MM", Home Assistant's time zone).
The window runs from the start up to the end, over midnight when the end is earlier
(22:00-07:00). Unset, half set or the same time twice: no quiet hours.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from ..const import FAN_QUIET_TIME_PATTERN

_TIME = re.compile(FAN_QUIET_TIME_PATTERN)


def _minute_of_day(value: Any) -> int | None:
    if not isinstance(value, str) or not _TIME.match(value):
        return None
    hours, minutes = value.split(":")
    return int(hours) * 60 + int(minutes)


def fan_quiet_hours(room: dict) -> tuple[int, int] | None:
    """The room's quiet hours as (start, end) minute of the day; None without a usable window."""
    start = _minute_of_day(room.get("fan_quiet_start"))
    end = _minute_of_day(room.get("fan_quiet_end"))
    if start is None or end is None or start == end:
        return None
    return start, end


def in_fan_quiet_hours(room: dict, now: datetime) -> bool:
    """Whether ``now`` (local wall clock) lies in the room's quiet hours: start included, end not."""
    window = fan_quiet_hours(room)
    if window is None:
        return False
    start, end = window
    minute = now.hour * 60 + now.minute
    if start < end:
        return start <= minute < end
    return minute >= start or minute < end
