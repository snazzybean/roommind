"""The fan of a central unit evens out its rooms while it neither heats nor cools (#276).

One thermostat cannot split its heat: with a sunny kitchen and a cold bedroom it has to stand
still although the house holds enough warmth. The blower alone draws the air from all rooms and
hands every room the mixture. Opt-in per device: it only helps where ducts connect the rooms, it
can be heard, and a furnace blower draws 300-500 W.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..const import (
    CIRCULATE_CONFIRM_S,
    CIRCULATE_GAIN_START_K,
    CIRCULATE_GAIN_STOP_K,
    CIRCULATE_MAX_RUN_S,
    CIRCULATE_MIN_RUN_S,
    CIRCULATE_NEAR_TARGET_K,
    CIRCULATE_QUIET_HOURS,
    CIRCULATE_REFUSED_S,
    CIRCULATE_REST_S,
    async_device_call,
)
from ..control.mpc_controller import match_fan_mode
from .shared_device_arbiter import ABSTAIN_PENDING, ABSTAIN_WINDOW, RoomVote

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

FAN_ON = "on"
FAN_AUTO = "auto"
# What a held device goes back to: its hvac mode before fan_only, or its fan setting
_MODE = "mode:"
_FAN = "fan:"


def _discomfort(vote: RoomVote, temp: float) -> float:
    """How far *temp* would be from what the room wants (K)."""
    if vote.abstain is not None:
        return 0.0
    off = [0.0]
    if vote.heat_target is not None:
        off.append(vote.heat_target - temp)
    if vote.cool_target is not None:
        off.append(temp - vote.cool_target)
    if vote.too_warm is not None:
        off.append(temp - vote.too_warm)
    if vote.too_cold is not None:
        off.append(vote.too_cold - temp)
    return max(off)


def air_would_help(votes: Iterable[RoomVote], running: bool) -> bool:
    """Whether the rooms' mixed air clearly helps a room that needs it, at no greater cost to another one."""
    votes = list(votes)
    if any(v.abstain in (ABSTAIN_WINDOW, ABSTAIN_PENDING) for v in votes):
        return False
    known = [v for v in votes if v.temp is not None and not v.self_regulated]
    if len(known) < 2:
        return False
    mixed = sum(v.temp for v in known if v.temp is not None) / len(known)
    if max(_discomfort(v, mixed) for v in known) >= max(_discomfort(v, v.temp or 0.0) for v in known):
        # A bedroom at its eco target would only cool the others down until they need heat
        return False
    gain = CIRCULATE_GAIN_STOP_K if running else CIRCULATE_GAIN_START_K
    for vote in known:
        if vote.abstain is not None or vote.temp is None:
            continue
        if vote.heat_target is not None and vote.temp < vote.heat_target + CIRCULATE_NEAR_TARGET_K:
            if mixed - vote.temp >= gain:
                return True
        if vote.cool_target is not None and vote.temp > vote.cool_target - CIRCULATE_NEAR_TARGET_K:
            if vote.temp - mixed >= gain:
                return True
    return False


def is_quiet(votes: Iterable[RoomVote], hour: int) -> bool:
    """Nobody needs even rooms while all rest, and nobody wants to hear the fan next to a bed."""
    resting = [v.resting for v in votes if v.abstain is None]
    start, end = CIRCULATE_QUIET_HOURS
    night = hour >= start or hour < end
    return any(resting) if night else bool(resting) and all(resting)


@dataclass
class _Run:
    since: float | None = None
    ended: float | None = None
    # hvac mode when the run started
    mode: str = "off"


class CirculationController:
    """Decides when a shared device circulates and gives its fan back afterwards."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.dirty = False
        self._runs: dict[str, _Run] = {}
        # Devices left blowing: what to go back to
        self._held: dict[str, str] = {}
        # Last command and when
        self._told: dict[str, tuple[str, float]] = {}
        # Fans that reported to run since they were told to
        self._confirmed: set[str] = set()
        # Fans that refused: the hvac mode they were in, and when
        self._refused: dict[str, tuple[str, float]] = {}

    def load_state(self, data: dict[str, str] | None) -> None:
        self._held = {str(eid): str(b) for eid, b in (data or {}).items() if str(b).startswith((_MODE, _FAN))}

    def get_state(self) -> dict[str, str]:
        return dict(self._held)

    def is_on(self, eid: str) -> bool:
        run = self._runs.get(eid)
        return run is not None and run.since is not None

    def has_fan_only(self, eid: str) -> bool:
        state = self.hass.states.get(eid)
        return state is not None and "fan_only" in (state.attributes.get("hvac_modes") or [])

    def _can_blow(self, eid: str, now: float) -> bool:
        """The fan can be switched and is not on already because somebody wants it so."""
        state = self.hass.states.get(eid)
        if state is None or state.state in ("unavailable", "unknown"):
            return False
        refused = self._refused.get(eid)
        if refused is not None and refused[0] == state.state and now - refused[1] < CIRCULATE_REFUSED_S:
            return False
        if eid in self._held or self.is_on(eid):
            return True
        if self.has_fan_only(eid):
            return bool(state.state != "fan_only")
        fan_on = match_fan_mode(state, FAN_ON)
        return fan_on is not None and state.attributes.get("fan_mode") != fan_on

    def decide(self, eid: str, votes: list[RoomVote], now: float, *, allowed: bool, hour: int) -> bool:
        """Whether the device circulates this cycle."""
        run = self._runs.setdefault(eid, _Run())
        on = run.since is not None
        lasted = now - run.since if run.since is not None else 0.0
        window = any(v.abstain == ABSTAIN_WINDOW for v in votes)
        if not allowed or window or not self._can_blow(eid, now) or is_quiet(votes, hour):
            wanted = False
        elif on:
            helps = lasted < CIRCULATE_MIN_RUN_S or air_would_help(votes, True)
            wanted = helps and lasted < CIRCULATE_MAX_RUN_S
        else:
            wanted = (run.ended is None or now - run.ended >= CIRCULATE_REST_S) and air_would_help(votes, False)
        if wanted and not on:
            state = self.hass.states.get(eid)
            run.since, run.mode = now, state.state if state is not None else "off"
        elif on and not wanted:
            run.since, run.ended = None, now
        return wanted

    def cancel(self, eid: str, now: float) -> None:
        run = self._runs.get(eid)
        if run is not None and run.since is not None:
            run.since, run.ended = None, now

    async def async_start(self, eid: str, now: float) -> bool:
        """Switch the fan on once the device has its idle state; False when it does not blow.

        A device with fan_only took that as its idle state already. A thermostat (Ecobee, Nest) has
        the fan as a setting next to the mode. Nest does not take it while the thermostat is off.
        """
        state = self.hass.states.get(eid)
        run = self._runs[eid]
        if state is None or self.has_fan_only(eid):
            self._hold(eid, _MODE + run.mode)
            started = run.since if run.since is not None else now
            if state is None or state.state == "fan_only" or now - started < CIRCULATE_CONFIRM_S:
                return True
            self._refuse(eid, run.mode, now)
            return False
        fan_on = match_fan_mode(state, FAN_ON)
        current = state.attributes.get("fan_mode")
        if fan_on is None or current == fan_on:
            self._confirmed.add(eid)
            return True
        if eid in self._confirmed:
            # Set back by hand: that choice stays
            self._drop(eid)
            self.cancel(eid, now)
            return False
        self._hold(eid, _FAN + str(current or match_fan_mode(state, FAN_AUTO) or FAN_AUTO))
        if await self._async_send(eid, "set_fan_mode", "fan_mode", fan_on, now):
            return True
        self._refuse(eid, state.state, now)
        return False

    def _refuse(self, eid: str, mode: str, now: float) -> None:
        self._refused[eid] = (mode, now)
        self.cancel(eid, now)

    async def async_stop(
        self, eid: str, now: float, *, idle: bool = True, conflicts: frozenset[str] = frozenset()
    ) -> None:
        """Give the fan back. ``idle``: the device's next command is no heating or cooling, which ends fan_only.

        ``conflicts``: modes its compressor group runs against; the idle state sent next ends the fan then.
        """
        before = self._held.get(eid)
        if before is None:
            return
        state = self.hass.states.get(eid)
        if state is None:
            if self.hass.is_running:
                self._drop(eid)
            return
        if state.state in ("unavailable", "unknown"):
            return
        kind, value = before[: before.index(":") + 1], before[before.index(":") + 1 :]
        if kind == _MODE:
            if (
                idle
                and state.state == "fan_only"
                and value not in ({"off", "fan_only", "unavailable", "unknown"} | conflicts)
            ):
                # Else a thermostat that rests on its setback ends up off, or blows on
                await self._async_send(eid, "set_hvac_mode", "hvac_mode", value, now)
                return
            self._drop(eid)
            return
        fan_on = match_fan_mode(state, FAN_ON)
        current = state.attributes.get("fan_mode")
        told = self._told.get(eid)
        if current != fan_on:
            waiting = told is not None and told[0] == fan_on and eid not in self._confirmed
            if waiting and eid in self._refused:
                # It said no; only a late yes has to be taken back
                if told is None or now - told[1] >= CIRCULATE_CONFIRM_S:
                    self._drop(eid)
                return
            if not waiting or current != value:
                # Given back, or another fan mode was chosen by hand meanwhile
                self._drop(eid)
                return
        await self._async_send(eid, "set_fan_mode", "fan_mode", value, now)

    async def async_release(self, driven: set[str], shared: set[str], now: float) -> None:
        """Stop the fan of devices that no longer serve several rooms under control."""
        self._runs = {eid: run for eid, run in self._runs.items() if eid in shared}
        self._refused = {eid: refused for eid, refused in self._refused.items() if eid in shared}
        for eid in sorted(set(self._held) - shared):
            state = self.hass.states.get(eid)
            blows = state is not None and state.state == "fan_only"
            if blows and eid not in driven and self._held[eid] == _MODE + "off":
                await self._async_send(eid, "set_hvac_mode", "hvac_mode", "off", now)
                continue
            await self.async_stop(eid, now)

    def _hold(self, eid: str, before: str) -> None:
        if eid not in self._held:
            self._held[eid] = before
            self.dirty = True

    def _drop(self, eid: str) -> None:
        self._held.pop(eid, None)
        self._told.pop(eid, None)
        self._confirmed.discard(eid)
        self.dirty = True

    async def _async_send(self, eid: str, service: str, key: str, value: str, now: float) -> bool:
        told = self._told.get(eid)
        if told is not None and told[0] == value and now - told[1] < CIRCULATE_CONFIRM_S:
            return True
        self._told[eid] = (value, now)
        try:
            await async_device_call(self.hass, "climate", service, {"entity_id": eid, key: value})
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Setting the %s of '%s' to '%s' failed: %s", key, eid, value, err)
            return False
        return True
