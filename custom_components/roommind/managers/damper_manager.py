"""Dampers in the ducts of a climate device that serves several rooms (#276).

A room may name the damper (register, zone valve) between itself and the shared device. While
the device runs, RoomMind opens the dampers of the rooms that want it and closes the others, so
one room no longer gets too warm because another one is still cold. Rooms without a damper stay
open. Two things always hold: enough air passes (``min_open`` of all rooms) and the dampers are
open before the device starts. Both are judged by where the dampers are, not by where they should
be: a damper on its way to closed counts as closed, one that does not follow as it stands. What
RoomMind closed is opened again once it lets go of a room.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from homeassistant.components.cover import CoverEntityFeature

from ..const import (
    DAMPER_BLIND_S,
    DAMPER_CLOSE_GRACE_S,
    DAMPER_CONFIRM_S,
    DAMPER_KEEP_OPEN_K,
    DAMPER_MIN_DWELL_S,
    DAMPER_RETRY_MAX_S,
    DAMPER_SHUT,
    DAMPER_START_WAIT_S,
    DAMPER_TOLERANCE,
    SHARED_LEAD_HYSTERESIS_K,
    async_device_call,
)
from .shared_device_arbiter import ABSTAIN_OFF, ABSTAIN_WINDOW, RoomVote

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

_CLOSED = 0.0
_HALF = 0.5
_OPEN = 1.0


@dataclass
class _Command:
    """The last position sent to a damper."""

    target: float
    sent_at: float
    moved_at: float  # When the target last changed
    tries: int = 1


@dataclass(frozen=True)
class DamperRoom:
    """A room of the shared device: its vote and its dampers (none = always open)."""

    vote: RoomVote
    dampers: tuple[str, ...] = ()


def plan_openings(
    mode: str,
    rooms: Iterable[DamperRoom],
    current: Mapping[str, float],
    min_open: float,
    stuck: Mapping[str, float] | None = None,
    whole: Iterable[str] = (),
    real: Mapping[str, float] | None = None,
) -> dict[str, float]:
    """How far each room's duct is open (0-1) while the device runs in *mode*.

    ``current``: the openings of the last plan. What is open stays open until the room is clearly
    past its target: most dampers run on batteries, and closing at the target saves no heat.
    ``stuck``: real openings of rooms whose dampers do not follow; they still get their wish, but
    the air has to pass elsewhere. ``whole``: rooms whose dampers know only open and closed.
    ``real``: where the dampers are, to leave an open one open instead of opening another.
    """
    rooms = list(rooms)
    stuck = stuck or {}
    whole = set(whole)
    need = min_open * len(rooms)
    openings: dict[str, float] = {}
    if current.keys() >= {r.vote.area_id for r in rooms} and not any(
        r.vote.abstain is None
        and (r.vote.mode == mode or r.vote.shortfall(mode) > 0)
        and stuck.get(r.vote.area_id, _OPEN) >= DAMPER_SHUT
        for r in rooms
    ):
        # The tail of a min run: sharing out the last minutes anew would only move every damper twice
        openings = {r.vote.area_id: current[r.vote.area_id] for r in rooms}
        if sum(stuck.get(area, opening) for area, opening in openings.items()) >= need - DAMPER_TOLERANCE:
            return openings
        openings.clear()
    for room in rooms:
        vote = room.vote
        if not room.dampers:
            openings[vote.area_id] = _OPEN
        elif vote.abstain is not None:
            # Heat for an open window or a room switched off is lost; a room that cannot tell stays open
            openings[vote.area_id] = _CLOSED if vote.abstain in (ABSTAIN_WINDOW, ABSTAIN_OFF) else _OPEN
        else:
            short = vote.shortfall(mode)
            taking = current.get(vote.area_id, _CLOSED) > 0
            wants = vote.mode == mode or short > (-DAMPER_KEEP_OPEN_K if taking else SHARED_LEAD_HYSTERESIS_K)
            openings[vote.area_id] = _OPEN if wants else _CLOSED

    missing = need - sum(stuck.get(area, opening) for area, opening in openings.items())
    if missing <= 1e-6:
        return openings

    def burden(room: DamperRoom) -> tuple[bool, float]:
        vote = room.vote
        excess = vote.excess(mode) or 0.0
        kept = (real or current).get(vote.area_id, _CLOSED) > 0
        return vote.abstain is not None, excess - vote.shortfall(mode) - (DAMPER_KEEP_OPEN_K if kept else 0.0)

    for room in sorted(
        (r for r in rooms if openings[r.vote.area_id] < _OPEN and r.vote.area_id not in stuck), key=burden
    ):
        if missing <= 1e-6:
            break
        half = missing <= _HALF and room.vote.area_id not in whole
        openings[room.vote.area_id] = _HALF if half else _OPEN
        missing -= openings[room.vote.area_id]
    return openings


class DamperController:
    """Moves the dampers and keeps track of what they really did.

    Kept across restarts: the dampers RoomMind has not left fully open and where it left them. They
    are opened again even when their room no longer uses them by then, and one that cannot be read
    after the restart does not pass for open.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.dirty = False
        self._held: dict[str, float] = {}
        self._sent: dict[str, _Command] = {}
        self._last: dict[str, float] = {}
        self._plans: dict[str, dict[str, float]] = {}
        self._waiting_since: dict[str, float] = {}
        # Dampers a device already started without after the long wait
        self._put_up_with: dict[str, set[str]] = {}
        # Dampers that should be further closed than they are, since when
        self._unmet: dict[str, float] = {}

    # --- state across restarts ------------------------------------------------------------------

    def load_state(self, data: dict[str, float] | None) -> None:
        self._held = {str(eid): float(target) for eid, target in (data or {}).items()}

    def get_state(self) -> dict[str, float]:
        return dict(sorted(self._held.items()))

    def diagnostics(self) -> dict[str, dict[str, Any]]:
        return {
            eid: {
                "reported": self.reported(eid),
                "target": sent.target if (sent := self._sent.get(eid)) else self._held.get(eid),
                "tries": sent.tries if sent else 0,
                "stuck": self.stuck(eid),
            }
            for eid in sorted({*self._sent, *self._held, *self._last})
        }

    # --- where the dampers are ------------------------------------------------------------------

    def _features(self, eid: str) -> int:
        state = self.hass.states.get(eid)
        return int(state.attributes.get("supported_features") or 0) if state is not None else 0

    def _reachable(self, eid: str) -> bool:
        state = self.hass.states.get(eid)
        return state is not None and state.state != "unavailable"

    def _takes_half(self, eid: str) -> bool:
        return eid.startswith("cover.") and bool(
            self._features(eid) & (CoverEntityFeature.SET_POSITION | CoverEntityFeature.SET_TILT_POSITION)
        )

    def reported(self, eid: str) -> float | None:
        """Opening of one damper (0-1), None while it tells nothing."""
        state = self.hass.states.get(eid)
        if state is None or state.state in ("unavailable", "unknown"):
            return None
        if not eid.startswith("cover."):
            return _OPEN if state.state == "on" else _CLOSED
        features = self._features(eid)
        position = None
        if features & CoverEntityFeature.SET_POSITION:
            position = state.attributes.get("current_position")
        elif features & CoverEntityFeature.SET_TILT_POSITION:
            position = state.attributes.get("current_tilt_position")
        if position is None:
            # On its way without a position: not open yet
            return _OPEN if state.state == "open" else _CLOSED
        try:
            value = min(1.0, max(0.0, float(position) / 100))
        except (TypeError, ValueError):
            return None
        # A damper that ends at 98 % is open
        return next((v for v in (_CLOSED, _HALF, _OPEN) if abs(value - v) <= DAMPER_TOLERANCE), value)

    def position(self, eid: str) -> float:
        """Where the damper is as far as anybody can tell."""
        value = self.reported(eid)
        if value is not None:
            self._last[eid] = value
            return value
        sent = self._sent.get(eid)
        if self._reachable(eid) and sent is not None:
            # Takes commands but never reports: it did what it was told
            return sent.target
        last = self._last.get(eid, self._held.get(eid, _OPEN))
        # Lost on its way: it may have closed all the same
        return last if sent is None else min(last, sent.target)

    def opening(self, dampers: Iterable[str]) -> float:
        """How far a room's duct is open."""
        values = [self.position(eid) for eid in dampers]
        return sum(values) / len(values) if values else _OPEN

    def stuck(self, eid: str) -> bool:
        """The damper ignored the last position twice or cannot be reached."""
        if not self._reachable(eid):
            return True
        sent = self._sent.get(eid)
        return sent is not None and sent.tries > 2 and abs(self.position(eid) - sent.target) > DAMPER_TOLERANCE

    def cut_off(self, dampers: tuple[str, ...]) -> bool:
        """The room is behind a closed damper that does not open."""
        return self.opening(dampers) < DAMPER_SHUT and any(self.stuck(e) for e in dampers)

    def _passes(self, eid: str) -> float:
        """The least the damper lets through now: on its way to closed it counts as closed."""
        value = self.position(eid)
        sent = self._sent.get(eid)
        return value if sent is None or self.stuck(eid) else min(value, sent.target)

    def _airflow(self, rooms: list[DamperRoom], changed: Mapping[str, float]) -> float:
        total = 0.0
        for room in rooms:
            flows = [min(changed.get(e, _OPEN), self._passes(e)) for e in room.dampers]
            total += sum(flows) / len(flows) if flows else _OPEN
        return total

    # --- planning -------------------------------------------------------------------------------

    def plan(self, device: str, mode: str, rooms: list[DamperRoom], min_open: float) -> dict[str, float]:
        real = {r.vote.area_id: self.opening(r.dampers) for r in rooms}
        current = self._plans.get(device) or real
        stuck = {r.vote.area_id: real[r.vote.area_id] for r in rooms if any(self.stuck(e) for e in r.dampers)}
        whole = [r.vote.area_id for r in rooms if not all(self._takes_half(e) for e in r.dampers)]
        return plan_openings(mode, rooms, current, min_open, stuck, whole, real)

    @staticmethod
    def _targets(rooms: list[DamperRoom], openings: Mapping[str, float]) -> dict[str, float]:
        """Per damper; one that serves two rooms follows the room that wants more."""
        targets: dict[str, float] = {}
        for room in rooms:
            for eid in room.dampers:
                targets[eid] = max(targets.get(eid, _CLOSED), openings[room.vote.area_id])
        return targets

    def expected(self, rooms: list[DamperRoom], openings: Mapping[str, float], now: float) -> dict[str, float]:
        """The planned openings as the rooms will feel them.

        A damper that does not follow stays where it is, and so does one that should have closed long
        ago but may not, for want of another open duct.
        """
        targets = self._targets(rooms, openings)

        def felt(eid: str) -> float:
            position = self.position(eid)
            late = targets[eid] < position and now - self._unmet.get(eid, now) >= DAMPER_CLOSE_GRACE_S
            return position if late or self.stuck(eid) else targets[eid]

        return {r.vote.area_id: sum(felt(e) for e in r.dampers) / len(r.dampers) if r.dampers else _OPEN for r in rooms}

    # --- moving ---------------------------------------------------------------------------------

    async def async_set(
        self,
        device: str,
        rooms: list[DamperRoom],
        openings: dict[str, float],
        min_open: float,
        now: float,
        *,
        starting: bool,
    ) -> bool:
        """Move the dampers to *openings*; False while a starting device still has to wait for them.

        A damper closes only when the others already let enough air through, whether the device
        runs or not: its fan may blow on.
        """
        self._plans[device] = openings
        targets = self._targets(rooms, openings)
        need = min_open * len(rooms) - DAMPER_TOLERANCE
        given_up = {eid for eid in targets if self.stuck(eid)}
        moves = []
        for eid, target in targets.items():
            if target >= self.position(eid):
                self._unmet.pop(eid, None)
                moves.append(self._command(eid, target, now))
        for eid, target in targets.items():
            if target >= self.position(eid):
                continue
            self._unmet.setdefault(eid, now)
            if self._dwelled(eid, target, now) and self._airflow(rooms, {eid: target}) >= need:
                moves.append(self._command(eid, target, now))
        await asyncio.gather(*(self._async_call(*move) for move in moves if move is not None))

        if not starting:
            self._waiting_since.pop(device, None)
            return True
        if any(self.stuck(eid) for eid in targets.keys() - given_up):
            # Planned as if it opened: the next cycle decides without it
            return False
        enough = self.enough_air(rooms, min_open)
        if enough and all(
            self.position(eid) >= target - DAMPER_TOLERANCE for eid, target in targets.items() if not self.stuck(eid)
        ):
            self._waiting_since.pop(device, None)
            return True
        waited = now - self._waiting_since.setdefault(device, now)
        if enough and waited >= DAMPER_START_WAIT_S:
            return True
        if waited < DAMPER_BLIND_S and (not given_up or self._put_up_with.get(device) != given_up):
            return False
        # Too few dampers open or tell so. One open room is less air than wanted, but a house going cold is worse
        flow = sum(
            sum(self._passes(e) if self._reachable(e) else _OPEN for e in r.dampers) / len(r.dampers)
            if r.dampers
            else _OPEN
            for r in rooms
        )
        if flow < _OPEN:
            return False
        self._put_up_with[device] = given_up
        return True

    def enough_air(self, rooms: list[DamperRoom], min_open: float) -> bool:
        return self._airflow(rooms, {}) >= min_open * len(rooms) - DAMPER_TOLERANCE

    def rest(self, device: str) -> None:
        """The device no longer wants to start."""
        self._waiting_since.pop(device, None)

    async def async_release(self, used: set[str], now: float) -> None:
        """Open the dampers no room under control uses any more."""
        moves = []
        for eid in sorted(self._held.keys() - used):
            if self.hass.states.get(eid) is None:
                # While Home Assistant starts, the damper may only not be there yet
                if self.hass.is_running:
                    self._drop(eid)
            elif self._stays_open(eid):
                self._drop(eid)
            else:
                moves.append(self._command(eid, _OPEN, now))
        await asyncio.gather(*(self._async_call(*move) for move in moves if move is not None))

    def prune(self, devices: set[str]) -> None:
        self._plans = {d: p for d, p in self._plans.items() if d in devices}
        self._waiting_since = {d: t for d, t in self._waiting_since.items() if d in devices}
        self._put_up_with = {d: s for d, s in self._put_up_with.items() if d in devices}

    def _drop(self, eid: str) -> None:
        self._held.pop(eid, None)
        self._sent.pop(eid, None)
        self._unmet.pop(eid, None)
        self.dirty = True

    def _stays_open(self, eid: str) -> bool:
        """Open, and not only because it has not started to close yet."""
        sent = self._sent.get(eid)
        if self.reported(eid) == _OPEN:
            return sent is None or sent.target == _OPEN
        return self._reachable(eid) and self._assumed(eid) == _OPEN

    def _assumed(self, eid: str) -> float | None:
        """What a damper that never reports was told last."""
        sent = self._sent.get(eid)
        return sent.target if sent is not None and self.reported(eid) is None else None

    def _dwelled(self, eid: str, target: float, now: float) -> bool:
        sent = self._sent.get(eid)
        return sent is None or sent.target == target or now - sent.moved_at >= DAMPER_MIN_DWELL_S

    def _command(self, eid: str, target: float, now: float) -> tuple[str, float] | None:
        """Note what the damper is about to be told; None when there is nothing to send."""
        if not self._reachable(eid):
            return None
        sent = self._sent.get(eid)
        value = self.reported(eid)
        if value is None:
            value = self._assumed(eid)
        if value is not None and abs(value - target) <= DAMPER_TOLERANCE:
            if sent is None:
                return None
            if sent.target == target:
                sent.tries = 1
                return None
            if now - sent.sent_at >= DAMPER_CONFIRM_S:
                # Moved by hand or never closed: it stands where it should, the old command is void
                sent.target, sent.tries = target, 1
                self._hold(eid, target)
                return None
            # Told the opposite a moment ago and still on its way there
        if sent is not None and sent.target == target:
            if now - sent.sent_at < min(DAMPER_CONFIRM_S * 2 ** (sent.tries - 1), DAMPER_RETRY_MAX_S):
                return None
            sent.sent_at, sent.tries = now, sent.tries + 1
            if sent.tries == 3:
                _LOGGER.warning(
                    "Damper '%s' does not follow: asked for %d %%, reports %d %%",
                    eid,
                    target * 100,
                    self.position(eid) * 100,
                )
        else:
            self._sent[eid] = _Command(target, now, now)
        self._hold(eid, target)
        return eid, target

    def _hold(self, eid: str, target: float) -> None:
        if self._held.get(eid, _OPEN) != target:
            self._held[eid] = target
            self.dirty = True

    async def _async_call(self, eid: str, target: float) -> None:
        data: dict[str, object] = {"entity_id": eid}
        if eid.startswith("cover."):
            features = self._features(eid)
            if features & CoverEntityFeature.SET_POSITION:
                service, data = "set_cover_position", {**data, "position": round(target * 100)}
            elif features & CoverEntityFeature.SET_TILT_POSITION:
                # Flair vents: 0, 50 or 100 % as tilt, no position
                service, data = "set_cover_tilt_position", {**data, "tilt_position": round(target * 100)}
            elif features & CoverEntityFeature.OPEN_TILT and not features & CoverEntityFeature.OPEN:
                service = "open_cover_tilt" if target > 0 else "close_cover_tilt"
            else:
                service = "open_cover" if target > 0 else "close_cover"
            domain = "cover"
        else:
            domain, service = eid.split(".", 1)[0], "turn_on" if target > 0 else "turn_off"
        try:
            await async_device_call(self.hass, domain, service, dict(data))
        except Exception:  # noqa: BLE001
            _LOGGER.warning("Damper '%s': %s failed", eid, service, exc_info=True)
