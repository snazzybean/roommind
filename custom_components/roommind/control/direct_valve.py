"""Direct valve control: hold a TRV valve at a set opening through number entities (#413).

TRVs like the SONOFF TRVZB expose an opening degree (how far the valve opens when the TRV
wants heat) and a closing degree (how far it closes when it does not). Opening X with
closing 100 - X pins the valve at X % whatever the TRV's own controller decides. Both at
their maximum is the device default, a normal TRV.

The SONOFF TRV-ZBT names the second value the opening while idle (#482): X and X pin the
valve, 100 and 0 hand it back as a normal TRV.

TRVs like the Bosch BTH-RA have one entity, the valve position itself (``pi_heating_demand``,
#537), passed here with an empty closing entity. A written position holds only for a while
(BTH-RA: 15 minutes) before the TRV's own controller moves the valve again, so RoomMind
sends a held position again every ``VALVE_SINGLE_RESEND_SECONDS``. There is no device
default to hand back: a release closes the valve and the TRV takes over by itself. A written
position survives a restart of Home Assistant and the TRV being switched off, so a valve
found open after a start is closed once.

Zigbee2MQTT takes a write as done once it is published, also when the delivery to the TRV
fails (#640). Degrees that do not show the held position go out again after the dwell, then
ever more rarely up to ``VALVE_RESEND_MAX_SECONDS``; so does a release, also one sent only
once (room deleted or resting, entities removed): every cycle checks the releases still on
record. For a valve no room configures any more that ends after
``VALVE_RELEASE_UNCONFIGURED_RESENDS`` sends. Not after unload: no cycle runs then.
"""

from __future__ import annotations

import logging
import math
import time
from typing import NamedTuple

from homeassistant.core import HomeAssistant

from ..const import (
    VALVE_DEADBAND_PCT,
    VALVE_DWELL_SECONDS,
    VALVE_RELEASE_UNCONFIGURED_RESENDS,
    VALVE_RESEND_MAX_SECONDS,
    VALVE_SINGLE_RESEND_SECONDS,
    async_device_call,
)
from ..managers.command_backoff import CommandBackoff
from ..utils.device_utils import ValveEntities
from ..utils.temp_utils import celsius_to_ha_temp

_LOGGER = logging.getLogger(__name__)


class _Held(NamedTuple):
    at: float  # monotonic
    pct: int
    target: float | None
    opening_eid: str
    closing_eid: str
    idle_opening: bool = False
    thermostat_off: bool = False  # the TRV stays off while its valve is held (#537)
    resends: int = 0  # sends in a row of a position the degree entities did not show (#640)

    @property
    def valve(self) -> ValveEntities:
        return ValveEntities(self.opening_eid, self.closing_eid, self.idle_opening)


class _Release(NamedTuple):
    at: float  # monotonic
    resends: int
    opening_eid: str
    closing_eid: str
    idle_opening: bool
    before: tuple[float | None, float | None]  # what the degrees showed when the release went out
    held: tuple[int, int]  # opening and closing % RoomMind held them at before
    area_id: str


# climate entity -> last position sent to the device (a write may still get lost on the way, #640)
_valve_sent: dict[str, _Held] = {}
# climate entity -> release sent whose degrees may not have arrived yet (#640)
_releasing: dict[str, _Release] = {}
# climate entity -> closing mode its degrees were checked in since the start without RoomMind holding them
_checked: dict[str, bool] = {}
# climate entities with a single valve position entity (#537) that got a write no release has
# followed yet. A failed write is not remembered as held, but may have reached the device.
_single_written: set[str] = set()
# set on unload: a cycle still running must not pin a valve again
_stopped = False


def _now() -> float:
    return time.monotonic()


# A held position whose write raises goes out again only after a growing wait (#626, as climate commands)
_write_backoff = CommandBackoff()


def held_opening(climate_eid: str) -> float | None:
    """Opening (0-1) RoomMind holds the valve at, None when it does not hold it."""
    held = _valve_sent.get(climate_eid)
    return held.pct / 100.0 if held is not None else None


def held_off_opening(climate_eid: str) -> float | None:
    """Like ``held_opening``, but only for a TRV kept off while its valve is held (#537)."""
    held = _valve_sent.get(climate_eid)
    return held.pct / 100.0 if held is not None and held.thermostat_off else None


def held_valve_state(hass: HomeAssistant, climate_eid: str) -> tuple[bool | None, float | None]:
    """Whether the degree entities show the held position, and the opening entity's reading.

    None for the first without a held position or while an entity has no usable state.
    """
    held = _valve_sent.get(climate_eid)
    if held is None or not held.closing_eid:
        # A single position entity (#537): the TRV's own controller takes the valve back by itself
        return None, None
    shown = _degrees_shown(hass, held)
    return None if None in shown else all(shown), _current(hass, held.opening_eid)


def clear_valve_cache() -> None:
    """Forget sent positions (tests, integration setup)."""
    global _stopped  # noqa: PLW0603
    _valve_sent.clear()
    _checked.clear()
    _releasing.clear()
    _single_written.clear()
    _write_backoff.clear()
    _stopped = False


def _number_range(hass: HomeAssistant, entity_id: str) -> tuple[float, float, float] | None:
    """(min, max, step) of a number entity, None while it has no usable state."""
    state = hass.states.get(entity_id)
    if state is None or state.state in ("unavailable", "unknown"):
        return None
    attrs = state.attributes
    try:
        lo = float(attrs.get("min", 0))
        hi = float(attrs.get("max", 100))
        step = float(attrs.get("step", 1) or 1)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(lo) and math.isfinite(hi)) or hi <= lo:
        return None
    return lo, hi, step


def _scaled(pct: int, lo: float, hi: float, step: float) -> float:
    """Percent of the entity's range, on its step (an entity may run 0-99)."""
    value = lo + (hi - lo) * pct / 100.0
    value = lo + round((value - lo) / step) * step
    return round(min(hi, max(lo, value)), 3)


def _current(hass: HomeAssistant, entity_id: str) -> float | None:
    state = hass.states.get(entity_id)
    try:
        return float(state.state) if state is not None else None
    except (TypeError, ValueError):
        return None


def _shows(hass: HomeAssistant, entity_id: str, pct: int) -> bool | None:
    """Whether the entity shows ``pct`` % of its range, None while it has no usable state.

    Less than a percent of the range off counts as shown: a TRV may report whole degrees
    back for a value written on a finer step.
    """
    limits = _number_range(hass, entity_id)
    current = _current(hass, entity_id)
    if limits is None or current is None:
        return None
    lo, hi, step = limits
    return abs(current - _scaled(pct, lo, hi, step)) < _tolerance(lo, hi, step)


def _still_reads(hass: HomeAssistant, entity_id: str, value: float | None) -> bool | None:
    """Whether the entity still shows ``value``, None while it has no usable state."""
    limits = _number_range(hass, entity_id)
    current = _current(hass, entity_id)
    if limits is None or current is None:
        return None
    return value is not None and abs(current - value) < _tolerance(*limits)


def _tolerance(lo: float, hi: float, step: float) -> float:
    return max(step / 2, (hi - lo) / 100)


def _degrees_shown(hass: HomeAssistant, held: _Held) -> tuple[bool | None, bool | None]:
    """Whether the opening and closing entity show the position ``held``."""
    closing_pct = held.pct if held.idle_opening else 100 - held.pct
    return _shows(hass, held.opening_eid, held.pct), _shows(hass, held.closing_eid, closing_pct)


def _log_resend(resends: int, area_id: str, climate_eid: str, what: str) -> None:
    log = _LOGGER.warning if resends == 0 else _LOGGER.debug
    log("Area '%s': the valve of '%s' does not show the %s sent, sending it again", area_id, climate_eid, what)


def _resend_due(resends: int) -> float:
    """Seconds after a send it goes out again when the degree entities do not show it."""
    return float(min(VALVE_DWELL_SECONDS * 2 ** min(resends, 8), VALVE_RESEND_MAX_SECONDS))


async def _async_set_number(
    hass: HomeAssistant, entity_id: str, pct: int, area_id: str, *, force: bool = False, backoff: bool = False
) -> bool | None:
    """Set a number entity to ``pct`` % of its range.

    True when sent, False when it already holds the value, None when it has no usable
    state or the call failed. ``force`` sends even if the state shows the value: right
    after a send the state may not have caught up with the device yet. ``backoff``: after
    a failed write the next one waits (#626).
    """
    limits = _number_range(hass, entity_id)
    if limits is None:
        return None
    value = _scaled(pct, *limits)
    current = _current(hass, entity_id)
    if not force and current is not None and abs(current - value) < limits[2] / 2:
        return False
    data = {"entity_id": entity_id, "value": value}
    if backoff and _write_backoff.waiting(entity_id, "number.set_value", data, _now()):
        return None
    try:
        await async_device_call(hass, "number", "set_value", data)
    except Exception:  # noqa: BLE001
        _write_backoff.failed(entity_id, "number.set_value", data, _now())
        _LOGGER.warning("Area '%s': number.set_value(%s) failed on '%s'", area_id, value, entity_id, exc_info=True)
        return None
    _write_backoff.succeeded(entity_id, "number.set_value")
    return True


async def async_set_valve(
    hass: HomeAssistant,
    climate_eid: str,
    opening_eid: str,
    closing_eid: str,
    opening_pct: float,
    *,
    area_id: str,
    target: float | None = None,
    urgent: bool = False,
    idle_opening: bool = False,
    thermostat_off: bool = False,
) -> None:
    """Hold the valve at ``opening_pct`` (0-100).

    A position that reached the device stays for ``VALVE_DWELL_SECONDS`` unless the room
    target (``target``) moved or the caller marks the change ``urgent``, and changes below
    ``VALVE_DEADBAND_PCT`` never go out. Every move costs motor noise and battery, while
    the radiator takes minutes to follow anyway; a 0.2 K sensor step alone moves the
    demand by 20 %. ``idle_opening``: the second entity is the opening while idle (#482).

    Without ``closing_eid`` the TRV has a single valve position entity (#537). Its own
    controller takes the valve back some time after a write, so a held position goes out
    again after ``VALVE_SINGLE_RESEND_SECONDS``, also unchanged.

    With two entities, a held position the entities do not show after the dwell goes out
    again: Zigbee2MQTT takes a write it then fails to deliver without an error (#640). The
    wait doubles with every send that did not arrive, up to ``VALVE_RESEND_MAX_SECONDS``.

    ``thermostat_off``: the caller keeps the TRV switched off while the valve is held
    (#537); a hand-back then switches it on again.
    """
    if _stopped:
        return
    single = not closing_eid
    pct = int(round(min(100.0, max(0.0, opening_pct))))
    held = _valve_sent.get(climate_eid)
    resend = False
    resends = 0
    arrived = (False, False)  # degrees a resend leaves alone: they show the held position
    if held is not None and held.valve == (opening_eid, closing_eid, idle_opening):
        target_moved = target is not None and (held.target is None or abs(target - held.target) > 0.05)
        resend = single and _now() - held.at >= VALVE_SINGLE_RESEND_SECONDS
        if not single and _now() - held.at >= _resend_due(held.resends):
            # A write the device never got still reads as sent: send again what the entities do not show.
            # Not while one has no state: half a resend would drop the held position.
            shown = _degrees_shown(hass, held)
            resend = None not in shown and not all(shown)
        if abs(pct - held.pct) < VALVE_DEADBAND_PCT:
            if not resend:
                if target_moved or held.thermostat_off != thermostat_off:
                    # The position stays, the target it is held for does not (hand_back sends it)
                    _valve_sent[climate_eid] = held._replace(
                        target=target if target_moved else held.target, thermostat_off=thermostat_off
                    )
                return
            # Below the deadband the valve keeps its position: the resend must not move the motor
            pct = held.pct
            if not single:
                resends = held.resends + 1
                arrived = (shown[0] is True, shown[1] is True)
                _log_resend(held.resends, area_id, climate_eid, f"opening of {pct} %")
        elif not urgent and not target_moved and _now() - held.at < VALVE_DWELL_SECONDS:
            return
    # Whatever reaches the device from here on has to be released again
    _checked.pop(climate_eid, None)
    _releasing.pop(climate_eid, None)
    if single:
        # Always sent, also when the state already shows the value: only a write keeps the TRV's
        # own controller off the valve, and the state may be the TRV's own position (restart)
        _single_written.add(climate_eid)
        results = [await _async_set_number(hass, opening_eid, pct, area_id, force=True, backoff=True)]
    else:
        results = [
            arrived[0] or await _async_set_number(hass, opening_eid, pct, area_id, backoff=True),
            arrived[1]
            or await _async_set_number(hass, closing_eid, pct if idle_opening else 100 - pct, area_id, backoff=True),
        ]
    if None in results:
        # Try again next cycle; a half-applied position is not remembered as held
        _valve_sent.pop(climate_eid, None)
        return
    _valve_sent[climate_eid] = _Held(
        _now(), pct, target, opening_eid, closing_eid, idle_opening, thermostat_off, resends
    )


async def async_release_valve(
    hass: HomeAssistant,
    climate_eid: str,
    opening_eid: str,
    closing_eid: str,
    *,
    area_id: str,
    hand_back: bool = False,
    idle_opening: bool = False,
    once: bool = False,
) -> None:
    """Hand the valve back to the TRV: both degrees to their maximum, the device default.

    With ``idle_opening`` (#482) the second entity goes to 0 instead: closed while idle.
    A TRV with a single valve position entity (no ``closing_eid``, #537) has no default to
    go back to: its valve is closed, and its own controller moves it again by itself. The
    check once after the start closes a position left from before a restart.

    A valve RoomMind holds is always sent (its state may still show the old degrees or
    lag behind the last send) and stays on record until the entities answered. Degrees
    that after the dwell still show the held position, or what they showed when the release
    went out, get it again with the next call (#640). One it does not hold is checked once
    after the start (a restart forgets what was held), so degrees set by hand while
    RoomMind does not control the TRV stay. ``hand_back``
    (RoomMind lets go for good: climate control off, room removed, unload) also sets the
    TRV to the room target it was pinned for; its proportional setpoint would otherwise
    heat the room flat out once the valve is free. A TRV that was kept off while its valve
    was held (#537) is switched to ``heat`` with that target: off, it would not heat at all.

    A release that failed waits before it goes out again (#626), like a held position.
    ``once``: nobody asks for it again (unload, a save that drops the valve), it goes out now.
    """
    if once:
        _write_backoff.forget(opening_eid)
        _write_backoff.forget(closing_eid)
    held = _valve_sent.get(climate_eid)
    # Checked in the other closing mode does not count: its hand-back would open a TRV-ZBT while idle
    if held is None and _checked.get(climate_eid) == idle_opening:
        await _async_release_again(hass, climate_eid, opening_eid, closing_eid, area_id, idle_opening)
        return
    force = held is not None
    if not closing_eid:
        # A valve RoomMind wrote is always closed. One it did not write is checked once after the
        # start, like the degrees above: a position written before a restart stays on the device
        # until the TRV's timeout, also while the TRV is off, and nothing else would close it.
        written = held is not None or climate_eid in _single_written
        results = [await _async_set_number(hass, opening_eid, 0, area_id, force=written, backoff=True)]
    else:
        before = (_current(hass, opening_eid), _current(hass, closing_eid))
        results = [
            await _async_set_number(hass, opening_eid, 100, area_id, force=force, backoff=True),
            await _async_set_number(hass, closing_eid, 0 if idle_opening else 100, area_id, force=force, backoff=True),
        ]
    if None in results:
        return
    _valve_sent.pop(climate_eid, None)
    _single_written.discard(climate_eid)
    _checked[climate_eid] = idle_opening
    if held is not None and closing_eid:
        held_closing = held.pct if held.idle_opening else 100 - held.pct
        _releasing[climate_eid] = _Release(
            _now(), 0, opening_eid, closing_eid, idle_opening, before, (held.pct, held_closing), area_id
        )
    if hand_back and held is not None and held.target is not None:
        try:
            await async_device_call(
                hass,
                "climate",
                "set_temperature",
                {
                    "entity_id": climate_eid,
                    "temperature": celsius_to_ha_temp(hass, held.target),
                    **({"hvac_mode": "heat"} if held.thermostat_off else {}),
                },
            )
        except Exception:  # noqa: BLE001
            _LOGGER.warning("Area '%s': handing the setpoint back to '%s' failed", area_id, climate_eid, exc_info=True)


async def _async_release_again(
    hass: HomeAssistant, climate_eid: str, opening_eid: str, closing_eid: str, area_id: str, idle_opening: bool
) -> None:
    """Send a release again to the degrees it did not reach (#640).

    Same timing as a lost position in ``async_set_valve``. After that a degree still showing
    the held position or what it showed when the release went out (its state may have lagged
    behind the last position) gets the release again; one that shows anything else got it or
    was set by hand after it and stays. Set by hand to one of those two values, it looks like
    a lost release. The record ends once no degree is left to send.
    """
    record = _releasing.get(climate_eid)
    if record is None:
        return
    if (record.opening_eid, record.closing_eid, record.idle_opening) != (opening_eid, closing_eid, idle_opening):
        _releasing.pop(climate_eid)
        return
    if _now() - record.at < _resend_due(record.resends):
        return
    release = ((opening_eid, 100), (closing_eid, 0 if idle_opening else 100))
    lost: list[tuple[str, int]] = []
    for (eid, pct), before, held in zip(release, record.before, record.held, strict=True):
        old = _still_reads(hass, eid, before)
        if old is None:
            return
        # A degree whose old value reads as its release value gives no sign either way
        if (old or _shows(hass, eid, held)) and not _shows(hass, eid, pct):
            lost.append((eid, pct))
    if not lost:
        _releasing.pop(climate_eid)
        return
    _log_resend(record.resends, area_id, climate_eid, "release")
    for eid, pct in lost:
        await _async_set_number(hass, eid, pct, area_id)
    # Also after a failed call: the wait grows like after a write that got lost
    _releasing[climate_eid] = record._replace(at=_now(), resends=record.resends + 1)


async def async_release_orphaned_valves(hass: HomeAssistant, configured: dict[str, ValveEntities]) -> None:
    """Release valves RoomMind still holds but no longer has in its config, then check pending releases.

    A cycle that started before a save or delete can pin a valve again after the save
    released it; from then on no config names its number entities. A changed closing
    mode alone is no orphan: the next cycle writes the valve in the new mode.
    """
    for climate_eid, held in list(_valve_sent.items()):
        valve = configured.get(climate_eid)
        if valve is None or valve[:2] != (held.opening_eid, held.closing_eid):
            await async_release_valve(
                hass,
                climate_eid,
                held.opening_eid,
                held.closing_eid,
                area_id="unconfigured",
                hand_back=True,
                idle_opening=held.idle_opening,
            )

    await _async_release_pending(hass, configured)


async def _async_release_pending(hass: HomeAssistant, configured: dict[str, ValveEntities]) -> None:
    """Send releases that did not arrive again, also those no room sends every cycle (#640)."""
    for climate_eid, record in list(_releasing.items()):
        if _stopped:
            return
        valve = configured.get(climate_eid)
        if (valve is None or valve[:2] != (record.opening_eid, record.closing_eid)) and (
            record.resends >= VALVE_RELEASE_UNCONFIGURED_RESENDS
        ):
            _releasing.pop(climate_eid)
            continue
        await _async_release_again(
            hass, climate_eid, record.opening_eid, record.closing_eid, record.area_id, record.idle_opening
        )


async def async_release_all_valves(hass: HomeAssistant, configured: dict[str, ValveEntities]) -> None:
    """Unload: stop pinning and hand every configured or still held valve back."""
    global _stopped  # noqa: PLW0603
    _stopped = True
    # A held valve goes back through the entities it was written to. The config wins only when
    # it names the same entities (a changed closing mode alone, #482). Other entities in the
    # config come after it and count as checked once the held ones are back: never written.
    valves: list[tuple[str, ValveEntities]] = []
    for climate_eid, held in _valve_sent.items():
        current = configured.get(climate_eid)
        valves.append((climate_eid, current if current is not None and current[:2] == held.valve[:2] else held.valve))
    for climate_eid, valve in configured.items():
        sent = _valve_sent.get(climate_eid)
        if sent is None or sent.valve[:2] != valve[:2]:
            valves.append((climate_eid, valve))
    for climate_eid, valve in valves:
        try:
            await async_release_valve(
                hass,
                climate_eid,
                valve.opening,
                valve.closing,
                area_id="unload",
                hand_back=True,
                idle_opening=valve.idle_opening,
                once=True,
            )
        except Exception:  # noqa: BLE001
            _LOGGER.warning("Releasing the valve of '%s' on unload failed", climate_eid, exc_info=True)
