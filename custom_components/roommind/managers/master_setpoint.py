"""Setpoint of a climate master from what the rooms behind it need (#642).

A room thermostat that switches the boiler (Tado, Nest, OpenTherm) hangs in one room and
regulates on its own reading; many modulate by the gap between setpoint and reading. A fixed
setpoint tells it nothing about the rooms. Here the gap it sees comes from the room furthest
from its target, several times what that room lacks: the room's own gap would throttle the
boiler so early that the room stays half a degree short all day. The value is meant in the
thermostat's frame through the learned offset between the two readings, never through the
thermostat's sensor of the moment, which it would run after.
"""

from __future__ import annotations

from collections.abc import Iterable

from ..const import (
    MASTER_FULL_GAP_K,
    MASTER_GAP_GAIN,
    MASTER_SETPOINT_GRID_K,
    MASTER_SETPOINT_HYSTERESIS_K,
    MODE_HEATING,
    MODE_IDLE,
)
from .head_offset_tracker import HeadOffsetTracker
from .shared_device_arbiter import RoomVote, SharedDeviceArbiter


class MasterSetpoints:
    """Per climate master: the room it is set for, and the setpoint that keeps it running."""

    def __init__(self, head_offsets: HeadOffsetTracker) -> None:
        self._head_offsets = head_offsets
        self._runs = SharedDeviceArbiter()
        self._sent: dict[str, float] = {}

    def prune(self, masters: Iterable[str]) -> None:
        masters = set(masters)
        self._runs.prune(masters)
        for eid in set(self._sent) - masters:
            del self._sent[eid]

    def rest(self, eid: str, now: float) -> None:
        self._runs.follow(eid, MODE_IDLE, [], now)
        self._sent.pop(eid, None)

    def setpoint(
        self, eid: str, mode: str, votes: list[RoomVote], *, reading: float | None, running: bool, now: float
    ) -> float | None:
        """Setpoint (°C) while the master heats (cools) for *votes*; without any (run-on) it keeps the last one."""
        heating = mode == MODE_HEATING
        votes = [v for v in votes if (v.heat_target if heating else v.cool_target) is not None]
        lead = self._runs.follow(eid, mode, votes, now)
        target = None if lead is None else lead.heat_target if heating else lead.cool_target
        if lead is None or target is None:
            return self._sent.get(eid)
        sign = 1.0 if heating else -1.0
        setpoint = target
        if lead.temp is not None:
            shortfall = lead.shortfall(mode)
            gap = max(shortfall, min(MASTER_GAP_GAIN * shortfall, MASTER_FULL_GAP_K))
            setpoint = lead.temp + sign * gap
        setpoint += self._head_offsets.for_room(lead.area_id).offset(eid, "heat" if heating else "cool")
        bound = self._runs.setpoint_bound(eid, reading=reading, running=running, now=now)
        if bound is not None:
            setpoint = max(setpoint, bound) if heating else min(setpoint, bound)
        sent = self._sent.get(eid)
        stands_still = bound is not None and sent is not None and sign * (bound - sent) > 0
        if sent is None or stands_still or abs(setpoint - sent) > MASTER_SETPOINT_HYSTERESIS_K:
            sent = round(setpoint / MASTER_SETPOINT_GRID_K) * MASTER_SETPOINT_GRID_K
            if bound is not None and sign * (bound - sent) > 0:
                sent += sign * MASTER_SETPOINT_GRID_K
            self._sent[eid] = sent
        return sent
