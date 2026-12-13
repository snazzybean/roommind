"""Setpoint changes made on a device itself (#259).

RoomMind writes a setpoint to every device it controls and sends it again when
the device reports something else, so a turn of the TRV dial or a press on the
AC remote is undone within one cycle. Rooms that opt in take such a change over
as an override instead.

State updates from Zigbee or cloud integrations carry no trace of who changed a
setpoint, not even the echo of RoomMind's own command. The tracker therefore
records every climate command RoomMind sends (``EVENT_CALL_SERVICE`` with the
RoomMind context) and judges by value: a reported setpoint that moved away from
the last one seen, is no value RoomMind sent and the device has not shown yet,
and did not come with a mode switch RoomMind sent was changed by someone else.

Some integrations show a written value at once and the device's own value later
(ZHA caches what it wrote, a TRV keeps 23.9 as 23.5 and reports that a minute
later, #589). A send the device showed therefore also explains the one different
value that follows, if it lies within the rounding tolerance.

Devices also change a setpoint by themselves. One with a narrower range than it
reports holds a send at the edge of that range short (a Daikin heats up to 31
while HA shows 7..35, #620; a Gree takes 8 and keeps 16, #617): a value between
the one before and such a send, reported soon after, is its answer. One that
jumps to its own minimum or maximum (#605) shows a value nobody would want as a
room target. Neither counts; a real turn of that kind is lost, which is the
lesser harm than an override that holds for hours.

A device switched off or on by someone else (#637) is told apart from RoomMind's
own switches the same way: an off RoomMind sent and the device shows for the first
time, a switch-on it sent that the device falls back from (a refused call), a mode
change it sent passing through off and an off right after one of its commands
(a Midea switching itself off, #337) are RoomMind's. A real switch in those
moments is lost.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from homeassistant.const import ATTR_DOMAIN, ATTR_SERVICE, EVENT_CALL_SERVICE, EVENT_STATE_CHANGED
from homeassistant.core import Event, HomeAssistant, callback

from ..const import (
    COMMAND_BACKOFF_MAX_SECONDS,
    DEVICE_SETPOINT_CLAMP_SECONDS,
    DEVICE_SETPOINT_ECHO_SECONDS,
    DEVICE_SETPOINT_GAP_SECONDS,
    DEVICE_SETPOINT_MODE_REPORT_SECONDS,
    DEVICE_SETPOINT_SETTLE_SECONDS,
    ROOMMIND_CONTEXT_ID,
)
from ..control.mpc_controller import command_backoff

SETPOINT_ATTRS = ("temperature", "target_temp_low", "target_temp_high")

_ATTR_SERVICE_DATA = "service_data"
_SAME = 0.01  # float noise between a sent and a reported value


def _as_float(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


_Send = tuple[float, float, float | None]  # (time, value sent, value seen before it)


def _at_limit(attributes: Mapping[str, Any], value: float, margin: float = 0.0) -> bool:
    """True for a value at (within *margin* of) the device's reported min_temp or max_temp."""
    low, high = _as_float(attributes.get("min_temp")), _as_float(attributes.get("max_temp"))
    reach = margin + _SAME
    return (low is not None and value <= low + reach) or (high is not None and value >= high - reach)


def _held_short(
    value: float, sends: list[_Send], attributes: Mapping[str, Any], step: float, now: float
) -> _Send | None:
    """The recent send at the edge of the reported range that *value* holds short of, if any."""
    for at, sent, prior in reversed(sends):
        if prior is None or now - at >= DEVICE_SETPOINT_CLAMP_SECONDS or not _at_limit(attributes, sent, step):
            continue
        if min(prior, sent) <= value <= max(prior, sent):
            return at, sent, prior
    return None


_ANY_ON = "*on"  # turn_on: any mode but off


def _mode_switched_to(service: str, data: Mapping[str, Any], current: str | None) -> str | None:
    """The hvac mode a command switches the device to, None if it keeps the current one."""
    if service == "turn_off":
        return "off" if current != "off" else None
    if service == "turn_on":
        return _ANY_ON if current in (None, "off") else None
    mode = data.get("hvac_mode")
    return mode if mode is not None and mode != current else None


def _shows(mode: str, hvac_state: str) -> bool:
    return hvac_state != "off" if mode == _ANY_ON else hvac_state == mode


def _own_switch_window(mode: str) -> float:
    """How long after its last send an unshown RoomMind switch explains the device showing it.

    Longer for off, rather miss a real off than set a false one; a switch-on held that long
    would hide a switch-on by hand that ends an off override.
    """
    if mode == "off":
        return COMMAND_BACKOFF_MAX_SECONDS + DEVICE_SETPOINT_ECHO_SECONDS
    return DEVICE_SETPOINT_ECHO_SECONDS


class _ModeSwitch:
    """A mode switch RoomMind sent, until the device shows it."""

    def __init__(self, at: float, mode: str, before: dict[str, float]) -> None:
        self.at = at
        self.last = at
        self.mode = mode
        self.shown = False
        # Setpoints seen when it was sent, and the attributes the device has since shown a send of in that mode
        self.before = before
        self.answered: set[str] = set()


class DeviceSetpointTracker:
    """Tells setpoint changes made on a device apart from RoomMind's own commands."""

    def __init__(self, now: Callable[[], float]) -> None:
        self._now = now
        # {entity_id: last mode switch RoomMind sent}
        self._switch: dict[str, _ModeSwitch] = {}
        # {(entity_id, attr): [(time, value, value seen before), ...]} setpoints RoomMind sent and the device
        # has not shown yet
        self._sent: dict[tuple[str, str], list[_Send]] = {}
        # {(entity_id, attr): the last send the device showed as sent, until it shows another value}
        self._shown: dict[tuple[str, str], _Send] = {}
        # {(entity_id, attr): (value sent, value the device keeps of it)} while the device shows the latter
        self._rounded: dict[tuple[str, str], tuple[float, float]] = {}
        # {(entity_id, attr): (value reported at the last observation, its time)}
        self._seen: dict[tuple[str, str], tuple[float, float]] = {}
        # {entity_id: (hvac state at the last observation, when it was first seen)}
        self._state: dict[str, tuple[str, float]] = {}
        # {entity_id: (on at the last observation, its time)} for switches made on the device
        self._power: dict[str, tuple[bool, float]] = {}
        # {entity_id: times of RoomMind's recent commands of any kind}
        self._commands: dict[str, list[float]] = {}

    def async_track(self, hass: HomeAssistant) -> Callable[[], None]:
        """Record every climate command RoomMind sends from now on; returns the unsubscribe."""

        @callback
        def _is_climate_call(event_data: Mapping[str, Any]) -> bool:
            return bool(event_data.get(ATTR_DOMAIN) == "climate")

        @callback
        def _record(event: Event) -> None:
            if event.context.parent_id != ROOMMIND_CONTEXT_ID:
                return
            data = event.data.get(_ATTR_SERVICE_DATA) or {}
            service = event.data.get(ATTR_SERVICE, "")
            eids = data.get("entity_id")
            for eid in [eids] if isinstance(eids, str) else list(eids or []):
                # Fired before the service runs, so the state is still the one the command changes
                state = hass.states.get(eid)
                self.note_command(
                    eid,
                    service,
                    data,
                    switch_to=_mode_switched_to(service, data, state and state.state),
                    retry=command_backoff.failing(eid, service),
                )

        @callback
        def _is_climate_back(event_data: Mapping[str, Any]) -> bool:
            old = event_data.get("old_state")
            return bool(
                str(event_data.get("entity_id", "")).startswith("climate.")
                and old is not None
                and old.state in ("unavailable", "unknown")
            )

        @callback
        def _back(event: Event) -> None:
            # Back between two readings (a unit restarting after a power cut): its next state is no switch
            self.forget_readings(event.data["entity_id"])

        unsubs: list[Callable[[], None]] = [
            hass.bus.async_listen(EVENT_CALL_SERVICE, _record, event_filter=_is_climate_call),
            hass.bus.async_listen(EVENT_STATE_CHANGED, _back, event_filter=_is_climate_back),
        ]

        def _unsub() -> None:
            for unsub in unsubs:
                unsub()

        return _unsub

    def note_command(
        self,
        entity_id: str,
        service: str,
        data: Mapping[str, Any],
        *,
        switch_to: str | None = None,
        retry: bool = False,
    ) -> None:
        """Remember a command RoomMind sent to *entity_id*; *switch_to* is the mode it switches to.

        *retry*: the command before it of the same service failed (#626 backoff).
        """
        now = self._now()
        commands = [t for t in self._commands.get(entity_id, []) if now - t < DEVICE_SETPOINT_ECHO_SECONDS]
        self._commands[entity_id] = [*commands, now]
        pending = self._switch.get(entity_id)
        # Resent while the device does not show it yet; the first send starts the setpoint settling,
        # the last one the own-switch windows. A send after a failed one may be the first to arrive (#637)
        if switch_to is not None and not (pending is not None and pending.mode == switch_to and not pending.shown):
            before = {attr: seen[0] for attr in SETPOINT_ATTRS if (seen := self._seen.get((entity_id, attr)))}
            self._switch[entity_id] = _ModeSwitch(now, switch_to, before)
        elif switch_to is not None and pending is not None:
            pending.last = now
            if retry:
                pending.at = now
        if service != "set_temperature":
            return
        for attr in SETPOINT_ATTRS:
            value = _as_float(data.get(attr))
            if value is not None:
                key = (entity_id, attr)
                recent = [s for s in self._sent.get(key, []) if now - s[0] < DEVICE_SETPOINT_ECHO_SECONDS]
                seen = self._seen.get(key)
                self._sent[key] = [*recent, (now, value, seen[0] if seen is not None else None)]

    def observe_mode(self, entity_id: str, hvac_state: str, changed_age: float | None = None) -> str | None:
        """Fold in the device's hvac mode; "off" or "on" when someone else switched it since the last reading.

        *changed_age*: seconds since the device's state last changed, None if unknown.
        A first reading, one after a gap and the first after unavailable only set the baseline.
        """
        now = self._now()
        on = hvac_state != "off"
        last = self._power.get(entity_id)
        self._power[entity_id] = (on, now)
        switch = self._switch.get(entity_id)
        switched = (
            last is not None
            and now - last[1] < DEVICE_SETPOINT_GAP_SECONDS
            and last[0] != on
            and not self._own_switch(entity_id, hvac_state, switch, now, last[1], changed_age)
        )
        if switch is not None and _shows(switch.mode, hvac_state) and not switch.shown:
            switch.shown = True
        if not switched:
            return None
        return "on" if on else "off"

    def _own_switch(
        self,
        entity_id: str,
        hvac_state: str,
        switch: _ModeSwitch | None,
        now: float,
        last_seen: float,
        changed_age: float | None,
    ) -> bool:
        """True when RoomMind may have caused the switch to *hvac_state* the device shows now."""
        commands = self._commands.get(entity_id, [])
        if (
            switch is not None
            and not switch.shown
            and _shows(switch.mode, hvac_state)
            and now - switch.last < _own_switch_window(switch.mode)
        ):
            # Its own switch, shown for the first time: late, while still being sent, or a failing
            # off that got through after all (#626 retries it up to 30 min apart)
            return True
        if switch is not None and now - switch.last < DEVICE_SETPOINT_SETTLE_SECONDS:
            # A mode change passing through off, or a refused switch the device falls back from
            # after showing it (#626; a cloud poll may take minutes). From the last send: the ones
            # before it may have failed
            return True
        if changed_age is None:
            # Unknown when it switched: any command since shortly before the last reading may have caused it
            return any(t > last_seen - DEVICE_SETPOINT_MODE_REPORT_SECONDS for t in commands)
        changed_at = now - changed_age
        return any(0 <= changed_at - t < DEVICE_SETPOINT_MODE_REPORT_SECONDS for t in commands)

    def _settling(self, entity_id: str, hvac_state: str, now: float) -> bool:
        """True while a setpoint report may still be the device's answer to a mode switch RoomMind sent.

        Until the device shows the commanded mode (it may report the restored setpoint
        first), and for a short while after it does. A mode someone else picked on the
        device does not count, nor does a later report in RoomMind's mode.
        """
        last_state = self._state.get(entity_id)
        if last_state is None or last_state[0] != hvac_state:
            last_state = self._state[entity_id] = (hvac_state, now)
        switch = self._switch.get(entity_id)
        if switch is None or now - switch.at >= DEVICE_SETPOINT_SETTLE_SECONDS:
            return False
        if not switch.shown:
            if not _shows(switch.mode, hvac_state):
                return True
            switch.shown = True
        return _shows(switch.mode, hvac_state) and now - last_state[1] < DEVICE_SETPOINT_MODE_REPORT_SECONDS

    def observe(
        self,
        entity_id: str,
        hvac_state: str,
        attributes: Mapping[str, Any],
        tolerance: float,
        echo_tolerance: float,
        narrower_range: bool = False,
    ) -> dict[str, tuple[float, float]]:
        """Fold in the device's reported state; returns ``{attr: (before, after)}`` changed on the device.

        Values are in the device's unit. *tolerance* is the smallest change that counts,
        *echo_tolerance* how far the device may round a value RoomMind sent. *narrower_range*:
        the device may hold a send at the edge of its reported range short (ACs; a TRV gets
        RoomMind's boost and idle values there on every run, which would hide real turns).
        """
        now = self._now()
        restoring = self._settling(entity_id, hvac_state, now)
        # Just switched off: a setpoint the integration reports separately belongs to the switch
        just_off = hvac_state == "off" and now - self._state[entity_id][1] < DEVICE_SETPOINT_MODE_REPORT_SECONDS
        switch = self._switch.get(entity_id)
        changes: dict[str, tuple[float, float]] = {}
        for attr in SETPOINT_ATTRS:
            value = _as_float(attributes.get(attr))
            if value is None:
                continue
            key = (entity_id, attr)
            last = self._seen.get(key)
            before = last[0] if last is not None and now - last[1] < DEVICE_SETPOINT_GAP_SECONDS else None
            self._seen[key] = (value, now)
            sent = [s for s in self._sent.get(key, []) if now - s[0] < DEVICE_SETPOINT_ECHO_SECONDS]
            echo = next((i for i in range(len(sent) - 1, -1, -1) if abs(value - sent[i][1]) <= echo_tolerance), None)
            # A shown send and everything sent before it can no longer explain a later value
            self._sent[key] = sent if echo is None else sent[echo + 1 :]
            rounded = self._rounded.get(key)
            if rounded is not None and abs(value - rounded[1]) > _SAME:
                del self._rounded[key]
            if echo is not None:
                if switch is not None and sent[echo][0] >= switch.at and _shows(switch.mode, hvac_state):
                    switch.answered.add(attr)
                self._shown.pop(key, None)
                if abs(value - sent[echo][1]) <= _SAME:
                    self._shown[key] = sent[echo]
                else:
                    self._rounded[key] = (sent[echo][1], value)
                continue
            shown = self._shown.get(key)
            if self._rounded_by_device(key, value, tolerance, echo_tolerance, now):
                continue
            restore = restoring
            if restore and switch is not None and attr in switch.answered:
                # The device took the setpoint sent with the switch: only falling back to the one it
                # had before is a restore, any other value is a turn (a dial step on a TRV RoomMind
                # just switched on, #259)
                fallback = switch.before.get(attr)
                restore = fallback is not None and abs(value - fallback) <= tolerance
            if before is None or just_off or restore or abs(value - before) <= tolerance:
                continue
            sends = sent if shown is None else [shown, *sent]
            held = _held_short(value, sends, attributes, 2 * tolerance, now) if narrower_range else None
            if held is not None:
                # Answered like a shown send: it and everything sent before it explain no later value
                self._sent[key] = [s for s in sent if s[0] > held[0]]
                continue
            if _at_limit(attributes, value):
                # Compared with the value before the jump: the device going back to it is no turn either
                self._seen[key] = (before, now)
                continue
            changes[attr] = (before, value)
        return changes

    def _rounded_by_device(
        self, key: tuple[str, str], value: float, tolerance: float, echo_tolerance: float, now: float
    ) -> bool:
        """True for the first value after a shown send that is the device's own rounding of it.

        Down strictly within the echo tolerance (a device rounding down keeps 23.9 as 23.5; one
        step down from a value it kept as sent moves a full default step or more than half a
        known step), up only within *tolerance*: one step up from the rounded-down value lands
        less than a full step above the send.
        """
        shown = self._shown.get(key)
        if shown is None or abs(value - shown[1]) <= _SAME:
            return False
        del self._shown[key]
        if now - shown[0] >= DEVICE_SETPOINT_ECHO_SECONDS or not -echo_tolerance < value - shown[1] <= tolerance:
            return False
        self._rounded[key] = (shown[1], value)
        return True

    def rounded_to(self, entity_id: str, attr: str, sent: float) -> float | None:
        """The value the device keeps of *sent* while it shows it, None if it showed no such rounding."""
        rounded = self._rounded.get((entity_id, attr))
        return rounded[1] if rounded is not None and abs(rounded[0] - sent) <= _SAME else None

    def forget_readings(self, entity_id: str) -> None:
        """Drop the last readings of a device that went unavailable: it may come back with factory values."""
        for attr in SETPOINT_ATTRS:
            for readings in (self._seen, self._shown, self._rounded):
                readings.pop((entity_id, attr), None)
        self._power.pop(entity_id, None)

    def prune(self, keep: set[str]) -> None:
        """Forget devices no room uses any more."""
        self._switch = {eid: s for eid, s in self._switch.items() if eid in keep}
        self._state = {eid: s for eid, s in self._state.items() if eid in keep}
        self._power = {eid: p for eid, p in self._power.items() if eid in keep}
        self._commands = {eid: c for eid, c in self._commands.items() if eid in keep}
        self._sent = {key: s for key, s in self._sent.items() if key[0] in keep}
        self._seen = {key: v for key, v in self._seen.items() if key[0] in keep}
        self._shown = {key: v for key, v in self._shown.items() if key[0] in keep}
        self._rounded = {key: v for key, v in self._rounded.items() if key[0] in keep}
