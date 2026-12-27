"""Devices that do not take RoomMind's commands: dead radio path, hung TRV.

A device may keep reporting its temperature while nothing sent to it arrives, so it never
turns unavailable. The comparison is between what RoomMind asked for and what the device
shows: hvac mode, setpoint and held valve position. A hint only: nothing here changes the
control.

It is made at the start of a cycle, so the commands had one cycle to show. A fault does not
end with a command the unchanged state matches by itself ("off" for a device that never
left off): the device has to move.
"""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.core import HomeAssistant

from ..control.direct_valve import held_valve_state
from ..control.mpc_controller import commanded_state
from ..utils.temp_utils import celsius_delta_to_ha

UNRESPONSIVE_AFTER_S = 600  # battery TRVs answer within a minute; a few lost frames heal by themselves
FORGET_AFTER_S = 48 * 3600  # not confirmed for this long (no command that differs): drop the hint
SETPOINT_TOLERANCE_K = 1.0  # devices round and clamp setpoints


@dataclass
class _Watch:
    since: float
    confirmed: float
    shown: tuple
    faulty: bool = False


class DeviceResponseManager:
    """Remembers since when each device does not follow."""

    def __init__(self) -> None:
        self._watches: dict[str, _Watch] = {}

    def observe(self, entity_id: str, *, follows: bool, shown: tuple, now: float) -> None:
        """Feed one cycle: whether the device shows what was asked, and what it shows."""
        watch = self._watches.get(entity_id)
        if not follows:
            if watch is None:
                watch = self._watches[entity_id] = _Watch(now, now, shown)
            watch.confirmed, watch.shown = now, shown
            watch.faulty = watch.faulty or now - watch.since >= UNRESPONSIVE_AFTER_S
        elif watch is not None:
            if not watch.faulty or shown != watch.shown or now - watch.confirmed > FORGET_AFTER_S:
                del self._watches[entity_id]

    def forget(self, entity_id: str) -> None:
        """Drop the device: what it was asked for is unknown."""
        self._watches.pop(entity_id, None)

    def unresponsive(self, entity_ids: list[str]) -> list[str]:
        """Those of *entity_ids* that do not take commands."""
        return [eid for eid in entity_ids if (watch := self._watches.get(eid)) and watch.faulty]

    def check(self, hass: HomeAssistant, entity_id: str, now: float) -> None:
        """Compare one device with the last commands sent to it."""
        state = hass.states.get(entity_id)
        if state is None or state.state in ("unavailable", "unknown"):
            # Home Assistant shows that itself, and the battery hint names it
            self.forget(entity_id)
            return
        mode, setpoint = commanded_state(entity_id)
        valve_follows, valve = held_valve_state(hass, entity_id)
        if mode is None and setpoint is None and valve_follows is None:
            return
        reported = state.attributes.get("temperature")
        follows = mode is None or state.state == mode
        # An off device may show its own frost setpoint instead of the one sent before the off
        if setpoint is not None and "off" not in (mode, state.state) and isinstance(reported, int | float):
            follows = follows and abs(reported - setpoint) <= celsius_delta_to_ha(hass, SETPOINT_TOLERANCE_K)
        follows = follows and valve_follows is not False
        self.observe(entity_id, follows=follows, shown=(state.state, reported, valve), now=now)
