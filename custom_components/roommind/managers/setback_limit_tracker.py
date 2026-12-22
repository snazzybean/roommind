"""Setback values a device takes, learned from what it reports after a send (#619).

A setback lands on the device's reported ``min_temp`` (heat) or ``max_temp`` (cool)
more often than not, and some units take a narrower range than they report: a split
AC that reports 16 heats on at its last boost setpoint when sent 16, another keeps
17 instead. RoomMind then believes the unit idles while it heats the room for hours.

Every setback send is watched until the device reports again at least
``SETBACK_CONFIRM_SECONDS`` later; a call refused as invalid (``ServiceValidationError``)
is judged after that time even without a report, since an integration writing state
only on change leaves none for it (#628).
Shown as sent: taken. Shown between the send and the target: the unit holds its own
limit, that value is taken. Still the value from
before the send: refused, the next send is one step closer to the target, at most
target - one step; past that the device is turned off. Any other value (a remote, the
device's own program) is no answer. The value a device took after refusing one is kept
per device and side (heat/cool), so it is not probed again every night; "off" is kept
only when the last refusal came from a call that went through. Values are in HA units
and kept with the unit they were learned in.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from ..const import SETBACK_CONFIRM_SECONDS, SETBACK_PROBE_RESEND_SECONDS

_LOGGER = logging.getLogger(__name__)

_SIDES = ("heat", "cool")
_EPS = 0.05

HOLD = "hold"  # the device shows the setback
WAIT = "wait"  # a send is not answered yet
SEND = "send"
OFF = "off"


@dataclass
class _Probe:
    side: str
    start: float  # the setback the series began with
    sent: list[float] = field(default_factory=list)
    at: float = 0.0  # monotonic time of the last send
    ok: bool = True  # the last send's service call went through
    invalid: bool = False  # it was refused as invalid, not lost: no report has to follow
    before: float | None = None  # the device's setpoint when the last value went out
    retried: bool = False  # the last value went out once more after an error
    failed: bool = False  # a call of the series raised: what it learns needs a second series
    held: float | None = None  # the value the device answered with and holds


class SetbackLimits:
    """Per device and side: the setback value closest to the room's need that the device takes."""

    def __init__(self) -> None:
        # {entity_id: {"heat"|"cool": value}}
        self._limits: dict[str, dict[str, float]] = {}
        self._unit = ""
        self._probes: dict[str, _Probe] = {}
        # {(entity_id, side): value} learned by a series with an error, kept once a second one agrees
        self._candidates: dict[tuple[str, str], float] = {}
        self.dirty = False

    def limit(self, entity_id: str, side: str) -> float | None:
        return self._limits.get(entity_id, {}).get(side)

    def decide(
        self,
        entity_id: str,
        side: str,
        want: float,
        *,
        reported: float,
        reported_at: float | None,
        now: float,
        step: float,
        last_allowed: float,
    ) -> tuple[str, float]:
        """What to do with a setback of ``want``: (HOLD | WAIT | SEND | OFF, value).

        ``want`` is the setback before any learned limit; ``sent()`` takes the same value as
        ``start``. ``reported`` is the device's current setpoint, ``reported_at`` the monotonic time of
        its last report (None: unknown, the send's age alone decides). ``last_allowed`` is
        the value closest to the target a setback may take (target - one step).
        """
        heat = side == "heat"

        def deeper(a: float, b: float) -> bool:
            """a lies further from the target than b."""
            return a < b - _EPS if heat else a > b + _EPS

        def same(a: float, b: float) -> bool:
            return abs(a - b) < _EPS

        start = want
        learned = self.limit(entity_id, side)
        if learned is not None and deeper(want, learned):
            want = learned

        probe = self._probes.get(entity_id)
        if probe is not None and probe.held is not None and not same(reported, probe.held):
            # A late report of another send of the series (cloud lag): the device holds that one
            later = next((v for v in probe.sent if same(reported, v)), None)
            if later is not None:
                probe.held = later
        if probe is not None and (
            probe.side != side
            or not same(probe.start, start)
            or (probe.held is not None and not same(reported, probe.held))
        ):
            # another setback, or the device moved off the value it answered with (remote, own program)
            self._probes.pop(entity_id)
            probe = None

        if probe is None:
            if learned is not None and deeper(last_allowed, want):
                return OFF, want
            return (HOLD, want) if same(reported, want) else (SEND, want)
        if probe.held is not None:
            return HOLD, probe.held

        last = probe.sent[-1]
        waited = now - probe.at >= SETBACK_CONFIRM_SECONDS
        fresh = reported_at is None or reported_at >= probe.at + SETBACK_CONFIRM_SECONDS
        if not (waited and (fresh or probe.invalid)):
            # An echo right after the send proves nothing: clamping integrations show the sent value first.
            # After the longer window a device that reported since the send is judged by what it shows.
            # Any other error may be an outage: a device that stays silent is not judged for it.
            if now - probe.at < SETBACK_PROBE_RESEND_SECONDS:
                return WAIT, last
            if reported_at is not None and reported_at <= probe.at:
                return SEND, last

        if any(same(reported, v) for v in probe.sent):
            probe.held = reported
            if not same(reported, probe.sent[0]):
                self._learn(entity_id, side, reported, probe)
            return HOLD, reported

        if deeper(reported, last):
            # Further from the target than sent (a device rounding down): idles all the same
            probe.held = reported
            return HOLD, reported
        if probe.before is None or not same(reported, probe.before):
            if not deeper(last_allowed, reported):
                # Between the send and target - one step: the device holds its own limit there
                probe.held = reported
                self._learn(entity_id, side, reported, probe)
                return HOLD, reported
            # Neither the send nor the value before it: changed on the device, no answer
            self._probes.pop(entity_id)
            return SEND, want
        if not probe.ok and not probe.retried:
            # One error may be the connection, not the device refusing the value; counted once
            # it went out (``sent``), a send held back by the #626 backoff is asked for again
            return SEND, last
        nxt = round(last + step if heat else last - step, 2)
        if deeper(last_allowed, nxt):
            self._probes.pop(entity_id)
            self._learn(entity_id, side, nxt, probe)
            return OFF, nxt
        return SEND, nxt

    def sent(
        self,
        entity_id: str,
        side: str,
        start: float,
        value: float,
        now: float,
        *,
        before: float,
        ok: bool = True,
        invalid: bool = False,
    ) -> None:
        """Note a setback send (also one the device answered with an error: the report decides).

        ``invalid``: the call was refused as invalid (``ServiceValidationError``).
        """
        probe = self._probes.get(entity_id)
        if probe is None or probe.side != side or abs(probe.start - start) >= _EPS:
            probe = self._probes[entity_id] = _Probe(side, start)
        if not probe.sent or abs(probe.sent[-1] - value) >= _EPS:
            probe.sent.append(value)
            probe.before = before
            probe.retried = False
        elif not probe.ok:
            probe.retried = True
        probe.at = now
        probe.ok = ok
        probe.invalid = invalid
        probe.failed = probe.failed or not ok
        probe.held = None

    def waiting_ok(self, entity_id: str) -> bool:
        """Whether the unanswered send went through (the device may hold the setback already)."""
        probe = self._probes.get(entity_id)
        return probe is not None and probe.ok

    def forget_probe(self, entity_id: str) -> None:
        """Another command went to the device: what it reports no longer answers the setback."""
        self._probes.pop(entity_id, None)

    def _learn(self, entity_id: str, side: str, value: float, probe: _Probe) -> None:
        if probe.failed:
            # An outage during the series looks like a refusal: wait for a second series to agree
            key = (entity_id, side)
            if self._candidates.get(key) != value:
                self._candidates[key] = value
                return
        self._candidates.pop((entity_id, side), None)
        _LOGGER.info(
            "'%s' does not take a %s setback beyond %.1f, setback limited to it from now on", entity_id, side, value
        )
        self._limits.setdefault(entity_id, {})[side] = value
        self.dirty = True

    def prune(self, known_eids: set[str]) -> None:
        """Drop limits of devices that are no longer configured anywhere."""
        stale = [eid for eid in self._limits if eid not in known_eids]
        for eid in stale:
            del self._limits[eid]
        for eid in [eid for eid in self._probes if eid not in known_eids]:
            del self._probes[eid]
        for key in [key for key in self._candidates if key[0] not in known_eids]:
            del self._candidates[key]
        if stale:
            self.dirty = True

    def get_state(self) -> dict:
        return {eid: {**sides, "unit": self._unit} for eid, sides in self._limits.items()}

    def load_state(self, data: dict, unit: str) -> None:
        """Restore persisted limits, skipping malformed entries and those learned in another unit."""
        self._limits = {}
        self._unit = unit
        for eid, sides in (data or {}).items():
            if not isinstance(sides, dict) or sides.get("unit") != unit:
                continue
            for side, value in sides.items():
                if side not in _SIDES or isinstance(value, bool):
                    continue
                try:
                    self._limits.setdefault(eid, {})[side] = float(value)
                except (TypeError, ValueError):
                    continue

    def clear(self) -> None:
        self._limits.clear()
        self._probes.clear()
        self._candidates.clear()
        self.dirty = False
