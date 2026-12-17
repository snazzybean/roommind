"""Paced setpoint writes to the master thermostat and master-zone TRVs (fork extension).

A cloud thermostat such as Tado reports a new setpoint seconds to minutes after it was sent, and
its API has a daily quota. Without pacing, every RoomMind cycle that still reads the old value
sends the same setpoint again. Like upstream's retry backoff for room devices (#626, #640):

- after a write, the same value is not sent again to that entity for ``DWELL``; once that has
  passed without the device showing it, it is resent and the wait doubles (up to ``MAX_WAIT``);
- a different value goes out at once (a new decision is never held back by an old one);
- the device showing the value ends the wait;
- after ``MAX_ATTEMPTS`` sends of the same value the device evidently does not take it (it
  rounds, clamps, or the cloud quota is used up): no more resends for ``GIVE_UP_FOR``, and the
  entity is reported as not accepting the value;
- writes to the master are counted per day, for the status and the optional daily limit.

Pure logic, no Home Assistant imports.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

DWELL = timedelta(minutes=3)
MAX_WAIT = timedelta(minutes=30)
MAX_ATTEMPTS = 5
GIVE_UP_FOR = timedelta(hours=6)
_TOLERANCE = 0.05


@dataclass
class PendingWrite:
    """A setpoint sent to one entity that the entity does not show yet."""

    value: float
    sent_at: datetime
    attempts: int = 1

    def wait(self) -> timedelta:
        if self.gave_up:
            return GIVE_UP_FOR
        # Exponent capped: an uncapped one overflows timedelta after ~40 attempts.
        wait: timedelta = DWELL * (2 ** min(max(0, self.attempts - 1), 4))
        return min(wait, MAX_WAIT)

    @property
    def gave_up(self) -> bool:
        return self.attempts >= MAX_ATTEMPTS


@dataclass
class WriteGuard:
    """Pending writes per entity and today's count of master writes."""

    pending: dict[str, PendingWrite] = field(default_factory=dict)
    day: date | None = None
    master_writes_today: int = 0
    resends_today: int = 0

    def _roll_day(self, now: datetime) -> None:
        if self.day != now.date():
            self.day = now.date()
            self.master_writes_today = 0
            self.resends_today = 0

    def should_send(self, entity_id: str, desired: float, current: float | None, now: datetime) -> bool:
        """True when ``desired`` has to go out to ``entity_id`` this cycle."""
        self._roll_day(now)
        if current is not None and abs(current - desired) <= _TOLERANCE:
            self.pending.pop(entity_id, None)  # the device shows it: done
            return False
        pending = self.pending.get(entity_id)
        if pending is None or abs(pending.value - desired) > _TOLERANCE:
            return True  # nothing sent yet, or a new value
        return now - pending.sent_at >= pending.wait()

    def record_sent(self, entity_id: str, value: float, now: datetime, *, master: bool = False) -> None:
        """Remember a write (also a failed one: it waits like a lost one)."""
        self._roll_day(now)
        pending = self.pending.get(entity_id)
        if pending is not None and abs(pending.value - value) <= _TOLERANCE:
            # After the give-up pause a fresh round of attempts starts.
            pending.attempts = 1 if pending.gave_up else pending.attempts + 1
            pending.sent_at = now
            self.resends_today += 1
        else:
            self.pending[entity_id] = PendingWrite(value=value, sent_at=now)
        if master:
            self.master_writes_today += 1

    def budget_left(self, limit: int, now: datetime) -> bool:
        """False once ``limit`` (> 0) master writes went out today."""
        self._roll_day(now)
        return limit <= 0 or self.master_writes_today < limit

    def forget(self, entity_id: str) -> None:
        self.pending.pop(entity_id, None)

    def not_accepting(self) -> list[str]:
        """Entities that did not take a value after ``MAX_ATTEMPTS`` sends."""
        return sorted(eid for eid, p in self.pending.items() if p.gave_up)

    def as_dict(self) -> dict[str, object]:
        return {
            "master_writes_today": self.master_writes_today,
            "resends_today": self.resends_today,
            "pending_writes": {eid: p.value for eid, p in self.pending.items()},
            "not_accepting": self.not_accepting(),
        }
