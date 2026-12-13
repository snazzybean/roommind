"""Battery state of the climate devices in a room (#229).

Found without configuration: the battery entities of the same device in the registry
(``sensor`` with device class battery in %, ``binary_sensor`` with device class battery,
on = low), else a ``battery``/``battery_level``/``battery_low`` attribute on the climate entity.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from homeassistant.const import PERCENTAGE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from ..const import (
    BATTERY_EMPTY_PCT,
    BATTERY_LOW_PCT,
    BATTERY_NOTIFY_COOLDOWN_MINUTES,
    BATTERY_NOTIFY_REMIND_EMPTY_HOURS,
    BATTERY_NOTIFY_REMIND_LOW_HOURS,
    BATTERY_RECOVERED_PCT,
    BATTERY_UNAVAILABLE_MINUTES,
)
from ..utils.device_utils import get_all_entity_ids
from ..utils.notification_utils import (
    NotificationThrottler,
    async_send_mold_notification,
    dismiss_mold_notification,
)

_LOGGER = logging.getLogger(__name__)

NOTIF_PREFIX = "roommind_battery_"
BATTERY_LOW = "low"
BATTERY_EMPTY = "empty"
BATTERY_UNREACHABLE = "unreachable"  # a battery device unavailable for BATTERY_UNAVAILABLE_MINUTES
_SEVERITY = {BATTERY_LOW: 1, BATTERY_EMPTY: 2, BATTERY_UNREACHABLE: 2}
# More devices unreachable at once looks like a gateway or integration outage, not batteries
UNREACHABLE_NOTIFY_MAX = 2


@dataclass
class _Reading:
    level: float | None = None  # lowest % reported
    low_flag: bool | None = None  # binary sensor / battery_low attribute, None without one
    has_battery: bool = False  # the device has a battery entity or reported a battery attribute


def _number(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


class BatteryManager:
    """Judges the battery of every room device and sends one message per device and episode."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._low: set[str] = set()  # devices judged low, kept until BATTERY_RECOVERED_PCT
        self._low_dirty = False
        self._last: dict[str, str] = {}  # last problem judged per device, kept while nothing reads
        self._attribute_seen: set[str] = set()  # climate entities that reported a battery attribute
        self._throttler = NotificationThrottler()

    @property
    def dirty(self) -> bool:
        """The notification state changed and wants saving."""
        return self._throttler.dirty or self._low_dirty

    @dirty.setter
    def dirty(self, value: bool) -> None:
        self._throttler.dirty = value
        self._low_dirty = value

    def get_low_state(self) -> list[str]:
        """Return the devices judged low to persist."""
        return sorted(self._low)

    def load_low_state(self, data: object) -> None:
        """Restore the devices judged low: they stay shown after a restart until back above the recovery level."""
        if not isinstance(data, list):
            return
        for eid in data:
            if isinstance(eid, str):
                self._low.add(eid)
                self._last.setdefault(eid, BATTERY_LOW)

    def _mark_low(self, entity_id: str, low: bool) -> None:
        if low and entity_id not in self._low:
            self._low.add(entity_id)
            self._low_dirty = True
        elif not low and entity_id in self._low:
            self._low.discard(entity_id)
            self._low_dirty = True

    def get_state(self) -> dict[str, dict]:
        """Return the notification state to persist."""
        return self._throttler.get_state()

    def load_state(self, data: dict) -> None:
        """Restore the notification state; a restart must not report a known low battery again."""
        self._throttler.load_state(data)
        # An open episode is a problem judged before the restart: keep it until the battery is
        # known to be fine (hysteresis band, attribute not reported yet, device still unavailable)
        for key, entry in self._throttler.get_state().items():
            if entry["open"]:
                self._low.add(key)
                self._last.setdefault(key, BATTERY_LOW if entry["severity"] <= 1 else BATTERY_EMPTY)

    def _read(self, entity_id: str) -> _Reading:
        reading = _Reading()
        levels: list[float] = []
        flags: list[bool] = []
        entries = self._battery_entries(entity_id)
        state = self.hass.states.get(entity_id)
        if not entries and state is not None and state.state != "unavailable":
            for attr in ("battery", "battery_level"):
                raw = state.attributes.get(attr)
                if isinstance(raw, str) and raw.lower() in ("low", "high"):
                    flags.append(raw.lower() == "low")
                elif (value := _number(raw)) is not None and not (attr == "battery" and value <= BATTERY_EMPTY_PCT):
                    # Homematic puts the battery voltage (2.2-3.2 V) into ``battery``
                    levels.append(value)
            if isinstance(low := state.attributes.get("battery_low"), bool):
                flags.append(low)
            if levels or flags:
                self._attribute_seen.add(entity_id)
        # A device judged before that cannot answer now (unavailable, not loaded yet) keeps its
        # battery; one removed from HA or answering without any battery source has none
        unreachable = state.state in ("unavailable", "unknown") if state is not None else self._registered(entity_id)
        reading.has_battery = entity_id in self._attribute_seen or (entity_id in self._last and unreachable)

        for other in entries:
            reading.has_battery = True
            st = self.hass.states.get(other.entity_id)
            if st is None or st.state in ("unavailable", "unknown"):
                continue
            if other.domain == "binary_sensor":
                flags.append(st.state == "on")
            elif st.attributes.get("unit_of_measurement") in (None, PERCENTAGE):
                if (value := _number(st.state)) is not None:
                    levels.append(value)
        if levels:
            reading.level = min(levels)
        if flags:
            reading.low_flag = any(flags)
        return reading

    def _registered(self, entity_id: str) -> bool:
        try:
            entry = er.async_get(self.hass).async_get(entity_id)
        except (KeyError, AttributeError, TypeError):  # no registry loaded (tests)
            return False
        return entry is not None and entry.disabled_by is None

    def _battery_entries(self, entity_id: str) -> list[er.RegistryEntry]:
        """Enabled battery entities (% sensor, binary sensor) of the device behind *entity_id*."""
        try:
            registry = er.async_get(self.hass)
            entry = registry.async_get(entity_id)
            others = er.async_entries_for_device(registry, entry.device_id) if entry and entry.device_id else []
        except (KeyError, AttributeError, TypeError):  # no registry loaded (tests)
            return []
        return [
            other
            for other in others
            if other.disabled_by is None
            and other.domain in ("sensor", "binary_sensor")
            and (other.device_class or other.original_device_class) == "battery"
        ]

    def judge(self, entity_id: str, now: float | None = None) -> tuple[str | None, float | None, bool]:
        """Return (problem, level, known): problem is low/empty/unreachable or None.

        ``known`` is False when nothing could be read, so a running episode must not end.
        """
        now = time.time() if now is None else now
        problem, level, known = self._judge(entity_id, now)
        if known:
            if problem is None:
                self._last.pop(entity_id, None)
            else:
                self._last[entity_id] = problem
        return problem, level, known

    def _judge(self, entity_id: str, now: float) -> tuple[str | None, float | None, bool]:
        reading = self._read(entity_id)
        if not reading.has_battery:
            self._mark_low(entity_id, False)
            return None, None, True
        state = self.hass.states.get(entity_id)
        level = reading.level
        if level is not None and level <= BATTERY_EMPTY_PCT:
            self._mark_low(entity_id, True)
            return BATTERY_EMPTY, level, True
        if (
            state is not None
            and state.state == "unavailable"
            and now - state.last_changed.timestamp() >= BATTERY_UNAVAILABLE_MINUTES * 60
        ):
            return BATTERY_UNREACHABLE, None, True
        if level is not None:
            low = level <= BATTERY_LOW_PCT or (entity_id in self._low and level < BATTERY_RECOVERED_PCT)
            low = low or bool(reading.low_flag)
        elif reading.low_flag is not None:
            low = reading.low_flag
        else:
            # Nothing readable (restart, reconnect): keep what was judged
            return self._last.get(entity_id), None, False
        if low:
            self._mark_low(entity_id, True)
            return BATTERY_LOW, level, True
        self._mark_low(entity_id, False)
        return None, level, True

    def _name(self, entity_id: str) -> str:
        state = self.hass.states.get(entity_id)
        if state is not None and (name := state.attributes.get("friendly_name")):
            return str(name)
        try:
            entry = er.async_get(self.hass).async_get(entity_id)
            device = dr.async_get(self.hass).async_get(entry.device_id) if entry and entry.device_id else None
        except (KeyError, AttributeError, TypeError):
            device = None
        if device is not None and (device.name_by_user or device.name):
            return str(device.name_by_user or device.name)
        return entity_id

    async def async_update(
        self, rooms: dict[str, dict], area_names: dict[str, str], settings: dict, now: float | None = None
    ) -> dict[str, list[dict]]:
        """Judge every device of *rooms*; return the problems per room (worst first) and notify."""
        now = time.time() if now is None else now
        notify = bool(settings.get("battery_notify_enabled")) and settings.get("mold_notifications_enabled", True)
        result: dict[str, list[dict]] = {}
        for area_id, room in rooms.items():
            issues: list[dict] = []
            for eid in get_all_entity_ids(room.get("devices", [])):
                problem, level, known = self.judge(eid, now)
                if problem is None:
                    if known and self._throttler.is_open(eid):
                        self._throttler.end_episode(eid)
                        dismiss_mold_notification(self.hass, area_id, eid.partition(".")[2], prefix=NOTIF_PREFIX)
                    continue
                issues.append(
                    {
                        "entity_id": eid,
                        "name": self._name(eid),
                        "state": problem,
                        "level": round(level) if level is not None else None,
                    }
                )
            issues.sort(key=lambda i: -_SEVERITY[i["state"]])
            result[area_id] = issues
        if notify:
            unreachable = sum(i["state"] == BATTERY_UNREACHABLE for issues in result.values() for i in issues)
            for area_id, issues in result.items():
                for issue in issues:
                    if issue["state"] == BATTERY_UNREACHABLE and unreachable > UNREACHABLE_NOTIFY_MAX:
                        continue
                    await self._async_notify(issue, area_id, area_names.get(area_id, area_id), settings, now)
        return result

    async def _async_notify(self, issue: dict, area_id: str, area_name: str, settings: dict, now: float) -> None:
        severity = _SEVERITY[issue["state"]]
        remind = BATTERY_NOTIFY_REMIND_LOW_HOURS if severity == 1 else BATTERY_NOTIFY_REMIND_EMPTY_HOURS
        eid = issue["entity_id"]
        if not self._throttler.should_send(
            eid, BATTERY_NOTIFY_COOLDOWN_MINUTES * 60, now, severity=severity, remind_after=remind * 3600
        ):
            return
        name = issue["name"]
        level = f" ({issue['level']}%)" if issue["level"] is not None else ""
        if issue["state"] == BATTERY_LOW:
            title = "RoomMind: battery low"
            message = f"Battery low: {name} in {area_name}{level}. Replace it soon."
        elif issue["state"] == BATTERY_EMPTY:
            title = "RoomMind: battery empty"
            message = f"Battery empty: {name} in {area_name}{level}. RoomMind can no longer control it."
        else:
            title = "RoomMind: battery empty?"
            message = (
                f"{name} in {area_name} has not responded for over an hour. "
                "If its battery is empty, RoomMind can no longer control it."
            )
        await async_send_mold_notification(
            self.hass,
            area_id,
            area_name,
            settings.get("mold_notification_targets", []),
            message,
            title,
            tag_suffix=eid.partition(".")[2],
            prefix=NOTIF_PREFIX,
        )
        self._throttler.record_sent(eid, now, severity)

    def describe(self, entity_ids: list[str]) -> list[dict]:
        """What the judgement rests on per device with a battery, for the diagnostics (no names)."""
        result = []
        for eid in entity_ids:
            reading = self._read(eid)
            if not reading.has_battery:
                continue
            result.append(
                {
                    "entity_id": eid,
                    "level": reading.level,
                    "low_flag": reading.low_flag,
                    "judged_low": eid in self._low,
                    "last_problem": self._last.get(eid),
                    "episode_open": self._throttler.is_open(eid),
                }
            )
        return result

    def prune(self, entity_ids: set[str]) -> None:
        """Drop the state of devices no stored room has any more."""
        for key in self._throttler.keys():
            if key not in entity_ids:
                self._throttler.clear(key)
        if self._low - entity_ids:
            self._low &= entity_ids
            self._low_dirty = True
        self._last = {eid: problem for eid, problem in self._last.items() if eid in entity_ids}
        self._attribute_seen &= entity_ids
