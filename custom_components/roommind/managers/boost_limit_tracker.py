"""Proportional AC setpoints a device does not take in its mode (#624), kept in memory only.

Some units report their range for every mode but take a narrower one in a mode: a heat
pump reports min_temp 8 (its heating range) and keeps its last setpoint when sent 8 in
cool mode, without an error. RoomMind then believes it cools while the unit holds 24.

Proportional sends in the mode the device runs in form a series per value the device
showed before them. Shown as a value of the series at a report at least
``SETBACK_CONFIRM_SECONDS`` after the last send: taken (an echo right after a send proves
nothing). Still the value from before at a report ``REFUSE_SECONDS`` after a value went
out: refused, if it lies more than a step beyond (closer ones could be rounding). After a
refusal the sends go no deeper than the room target or the deepest value the device took
or held, whichever is deeper: a unit that clamps 8 to 16 keeps getting 16. An hour later
the unlimited value goes out again, then after 2, 4, ... up to 24 hours while the device
keeps refusing it; a take ends the limit, so a refusal read from lost commands or a
changed device heals by itself.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from ..const import SETBACK_CONFIRM_SECONDS, SETBACK_PROBE_RESEND_SECONDS

_LOGGER = logging.getLogger(__name__)

_EPS = 0.05
# Cloud integrations report a taken value 180-360 s late (#619)
REFUSE_SECONDS = SETBACK_PROBE_RESEND_SECONDS
RETRY_SECONDS = 3600
RETRY_MAX_SECONDS = 86400


@dataclass
class _Probe:
    side: str
    before: float
    at: float  # monotonic time of the first send of the series
    last: float  # and of its last send
    values: list[float] = field(default_factory=list)
    # Values more than a step beyond ``before`` and when each first went out
    refusable: dict[float, float] = field(default_factory=dict)
    errors: int = 0  # failed calls in a row for ``error_value``
    error_value: float | None = None


@dataclass
class _Limit:
    refused: float  # the shallowest value refused
    taken: float | None  # the deepest value taken or held short of it
    retry_at: float
    retry_until: float = 0.0  # unlimited sends until then (a retry being judged)
    retry_gap: float = RETRY_SECONDS


class BoostLimits:
    """Per device and side: what proportional setpoints the device refuses and takes."""

    def __init__(self) -> None:
        self._limits: dict[tuple[str, str], _Limit] = {}
        self._probes: dict[str, _Probe] = {}

    @staticmethod
    def _deeper(side: str, a: float, b: float, by: float = _EPS) -> bool:
        """a asks the device for more output than b, by more than *by*."""
        return a > b + by if side == "heat" else a < b - by

    def limit(self, entity_id: str, side: str, target: float, now: float) -> float | None:
        """The deepest value a proportional send may take now, None without a limit.

        ``target`` is the room target in device units.
        """
        entry = self._limits.get((entity_id, side))
        if entry is None or now < entry.retry_until:
            return None
        if now >= entry.retry_at:
            entry.retry_at = now + entry.retry_gap
            entry.retry_until = now + REFUSE_SECONDS + 60
            return None
        taken = entry.taken
        return taken if taken is not None and self._deeper(side, taken, target) else target

    def clamp(self, entity_id: str, side: str, value: float, target: float, now: float) -> float:
        """*value* no deeper than ``limit``."""
        bound = self.limit(entity_id, side, target, now)
        if bound is None or not self._deeper(side, value, bound):
            return value
        return bound

    def judge(
        self,
        entity_id: str,
        *,
        mode: str,
        reported: float | None,
        reported_at: float | None,
        now: float,
        step: float,
    ) -> None:
        """Judge the pending series by what the device shows now (mode, setpoint, time of its last report).

        ``step`` is the device's setpoint step, at least 0.5 °C / 1 °F: a value within half of it
        is the same value rounded by the device or by Home Assistant's display precision.
        """
        probe = self._probes.get(entity_id)
        if probe is None:
            return
        if mode != probe.side or reported is None:
            # Switched off or to another mode: what it shows answers no proportional send
            self._probes.pop(entity_id)
            return
        if reported_at is None:
            return
        near = step / 2 + _EPS
        if reported_at >= probe.last + SETBACK_CONFIRM_SECONDS:
            shown = next((v for v in probe.values if abs(reported - v) <= near), None)
            if shown is not None:
                self._probes.pop(entity_id)
                self._taken(entity_id, probe.side, shown)
                return
        if now - probe.at < REFUSE_SECONDS or reported_at < probe.at + REFUSE_SECONDS:
            return
        if abs(reported - probe.before) > near:
            if reported_at < probe.last + SETBACK_CONFIRM_SECONDS:
                # Possibly the echo of the last send
                return
            # Another value (remote, clamp): no answer
            self._probes.pop(entity_id)
            return
        # Only a value out for as long as a cloud unit may take to show it
        ripe = [v for v, at in probe.refusable.items() if reported_at >= at + REFUSE_SECONDS]
        if not ripe and probe.refusable:
            return
        self._probes.pop(entity_id)
        if ripe:
            side = probe.side
            self._refused(entity_id, side, min(ripe) if side == "heat" else max(ripe), probe.before, now)

    def sent(
        self, entity_id: str, side: str, value: float, before: float, now: float, *, step: float, ok: bool
    ) -> None:
        """Note a proportional send in the mode the device runs in (``ok``: the call went through)."""
        if not self._deeper(side, value, before):
            self._probes.pop(entity_id, None)
            return
        probe = self._probes.get(entity_id)
        if probe is None or probe.side != side or abs(probe.before - before) > _EPS:
            probe = self._probes[entity_id] = _Probe(side, before, now, now)
        probe.last = now
        if not any(abs(v - value) < _EPS for v in probe.values):
            probe.values.append(value)
            # Within a step of what it shows, rounding could not be told from a refusal
            if self._deeper(side, value, before, step):
                probe.refusable[value] = now
        if ok:
            probe.errors = 0
            return
        if probe.error_value is None or abs(probe.error_value - value) > _EPS:
            probe.errors, probe.error_value = 0, value
        probe.errors += 1
        entry = self._limits.get((entity_id, side))
        if probe.errors < 2 or entry is None or now >= entry.retry_until:
            # An error may be the connection: a first refusal waits for what the device shows
            return
        if not self._deeper(side, entry.refused, value):
            # A retry the device rejects twice: refused
            self._probes.pop(entity_id)
            self._refused(entity_id, side, value, before, now)

    def forget_probe(self, entity_id: str) -> None:
        """Another command went to the device: what it reports no longer answers the series."""
        self._probes.pop(entity_id, None)

    def _refused(self, entity_id: str, side: str, value: float, held: float, now: float) -> None:
        key = (entity_id, side)
        entry = self._limits.get(key)
        # The value the device holds meanwhile it takes
        held_taken = held if self._deeper(side, value, held) else None
        if entry is None:
            _LOGGER.info(
                "'%s' does not take a %s setpoint of %.1f, proportional setpoints limited for now",
                entity_id,
                side,
                value,
            )
            self._limits[key] = _Limit(value, held_taken, now + RETRY_SECONDS)
            return
        if not self._deeper(side, entry.refused, value):
            # The unlimited value refused again: retry less often
            entry.retry_gap = min(entry.retry_gap * 2, RETRY_MAX_SECONDS)
            entry.retry_at = now + entry.retry_gap
            entry.retry_until = now
            return
        entry.refused = value
        if entry.taken is None or not self._deeper(side, value, entry.taken):
            entry.taken = held_taken

    def _taken(self, entity_id: str, side: str, value: float) -> None:
        key = (entity_id, side)
        entry = self._limits.get(key)
        if entry is None:
            return
        if not self._deeper(side, entry.refused, value):
            # Takes what it refused before: the limit no longer holds
            del self._limits[key]
            _LOGGER.info("'%s' takes a %s setpoint of %.1f, proportional setpoints unlimited", entity_id, side, value)
            return
        if entry.taken is None or self._deeper(side, value, entry.taken):
            entry.taken = value

    def prune(self, known_eids: set[str]) -> None:
        """Drop what is kept for devices that are no longer configured anywhere."""
        for key in [key for key in self._limits if key[0] not in known_eids]:
            del self._limits[key]
        for eid in [eid for eid in self._probes if eid not in known_eids]:
            del self._probes[eid]

    def get_state(self) -> dict:
        """For diagnostics: {entity: {"heat"|"cool": [refused, taken]}}."""
        out: dict[str, dict[str, list[float | None]]] = {}
        for (eid, side), entry in self._limits.items():
            out.setdefault(eid, {})[side] = [entry.refused, entry.taken]
        return out

    def clear(self) -> None:
        self._limits.clear()
        self._probes.clear()
