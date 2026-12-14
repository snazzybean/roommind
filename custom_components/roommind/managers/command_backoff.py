"""Climate commands that failed, sent again only after a growing wait (#626).

A call that raises or times out leaves the device as it was, so the next cycle wants the same
command again. Sent every 30 s, a refused off kept a Homematic CCU over its radio duty cycle
for a day, and each timeout held up the room's cycle for 30 s. The same command now goes out
again after ``COMMAND_BACKOFF_FIRST_SECONDS``, then twice as long after every further failure,
at most ``COMMAND_BACKOFF_MAX_SECONDS``, and is retried at that pace for as long as it is
wanted: a device that heats on still gets its off. Another command of the same service (a new
setpoint, heat after a failed off) waits too, from the service's last failure the same growing
wait for the failures in a row, but at most ``COMMAND_BACKOFF_SERVICE_MAX_SECONDS``: a setpoint
drifting while the radio is down does not go out every cycle, and a value the device refuses
does not hold up the next one for long. Other services are not held up. A call of the service
that goes through ends every wait of it; ``forget`` ends them for a command that goes out only
once (a room switched off). In memory only.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from ..const import COMMAND_BACKOFF_FIRST_SECONDS, COMMAND_BACKOFF_MAX_SECONDS, COMMAND_BACKOFF_SERVICE_MAX_SECONDS

_LOGGER = logging.getLogger(__name__)


def _signature(data: dict[str, Any]) -> tuple:
    return tuple(sorted((k, round(v, 1) if isinstance(v, float) else v) for k, v in data.items() if k != "entity_id"))


@dataclass
class _Failed:
    failures: int
    until: float


def _wait(failures: int, cap: float) -> float:
    return float(min(COMMAND_BACKOFF_FIRST_SECONDS * 2 ** (failures - 1), cap))


@dataclass
class _Service:
    last_failure: float
    failures: int = 0  # in a row, any command of the service
    commands: dict[tuple, _Failed] = field(default_factory=dict)


class CommandBackoff:
    """Per device and service: the commands that failed and when they may go out again."""

    def __init__(self) -> None:
        self._failed: dict[tuple[str, str], _Service] = {}

    def waiting(self, entity_id: str, service: str, data: dict[str, Any], now: float) -> bool:
        """Whether this command has to wait before it goes out (again)."""
        entry = self._failed.get((entity_id, service))
        if entry is None:
            return False
        command = entry.commands.get(_signature(data))
        until = max(
            entry.last_failure + _wait(entry.failures, COMMAND_BACKOFF_SERVICE_MAX_SECONDS),
            command.until if command else 0.0,
        )
        if now >= until:
            return False
        _LOGGER.debug("'%s': %s failed before, next try in %d s", entity_id, service, until - now)
        return True

    def failed(self, entity_id: str, service: str, data: dict[str, Any], now: float) -> None:
        entry = self._failed.setdefault((entity_id, service), _Service(now))
        if now - entry.last_failure > COMMAND_BACKOFF_MAX_SECONDS:
            # a failure long after the last one starts a new row
            entry.failures = 0
        entry.last_failure = now
        entry.failures += 1
        # values the room stopped asking for (a setpoint drifting while the device does not answer)
        for stale in [sig for sig, f in entry.commands.items() if f.until < now - COMMAND_BACKOFF_MAX_SECONDS]:
            del entry.commands[stale]
        sig = _signature(data)
        command = entry.commands.get(sig)
        failures = command.failures + 1 if command is not None else 1
        entry.commands[sig] = _Failed(failures, now + _wait(failures, COMMAND_BACKOFF_MAX_SECONDS))

    def failing(self, entity_id: str, service: str) -> bool:
        """Whether the last command of the service failed (none went through since)."""
        return (entity_id, service) in self._failed

    def succeeded(self, entity_id: str, service: str) -> None:
        self._failed.pop((entity_id, service), None)

    def forget(self, entity_id: str) -> None:
        """Every wait of the device ends: the next command goes out at once."""
        for key in [key for key in self._failed if key[0] == entity_id]:
            del self._failed[key]

    def clear(self) -> None:
        self._failed.clear()
