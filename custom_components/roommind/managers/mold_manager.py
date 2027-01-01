"""Mold risk detection and prevention manager for RoomMind."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.core import HomeAssistant

from ..const import (
    DEFAULT_MOLD_COOLDOWN_MINUTES,
    DEFAULT_MOLD_F_RSI,
    DEFAULT_MOLD_HUMIDITY_THRESHOLD,
    DEFAULT_MOLD_SUSTAINED_MINUTES,
    MOLD_HYSTERESIS,
    MOLD_NOTIFY_CLEAR_HOURS,
    MOLD_NOTIFY_REMIND_HOURS,
    MOLD_PREVENTION_RELEASE_MINUTES,
    MOLD_RISK_CRITICAL,
    MOLD_RISK_OK,
    MOLD_RISK_WARNING,
    MOLD_SURFACE_RH_WARNING,
)
from ..utils.mold_utils import calculate_mold_risk, mold_prevention_delta
from ..utils.notification_utils import (
    NotificationThrottler,
    async_clear_mold_notification,
    async_notification_text,
    async_send_mold_notification,
    dismiss_mold_notification,
)

_LOGGER = logging.getLogger(__name__)

_SEVERITY = {MOLD_RISK_OK: 0, MOLD_RISK_WARNING: 1, MOLD_RISK_CRITICAL: 2}


def room_mold_settings(room: dict, settings: dict) -> dict:
    """Apply a room's mold overrides on top of the global settings.

    A room can opt out of mold detection and prevention entirely, and can
    use its own prevention intensity ("" keeps the global one).
    """
    if not room.get("mold_enabled", True):
        return {**settings, "mold_detection_enabled": False, "mold_prevention_enabled": False}
    intensity = room.get("mold_prevention_intensity")
    if intensity:
        return {**settings, "mold_prevention_intensity": intensity}
    return settings


@dataclass
class MoldResult:
    """Result of mold risk evaluation for a room."""

    risk_level: str = MOLD_RISK_OK
    surface_rh: float | None = None
    surface_temp: float | None = None
    prevention_active: bool = False
    prevention_delta: float = 0.0


class MoldManager:
    """Manages mold risk detection and prevention per room."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._risk_since: dict[str, float] = {}
        self._prevention_active: dict[str, bool] = {}
        self._clear_since: dict[str, float] = {}
        self._dry_since: dict[str, float] = {}
        self._throttler = NotificationThrottler()
        # "<area>_<suffix>" of messages that went to notify targets -> those targets (in memory: a restart forgets them)
        self._pushed: dict[str, list[dict]] = {}

    @property
    def dirty(self) -> bool:
        """The notification state changed and wants saving."""
        return self._throttler.dirty

    @dirty.setter
    def dirty(self, value: bool) -> None:
        self._throttler.dirty = value

    def get_state(self) -> dict[str, dict]:
        """Return the notification state to persist (last message, running episode per key)."""
        return self._throttler.get_state()

    def load_state(self, data: dict) -> None:
        """Restore the notification state; a restart during a risk must not notify again (#592)."""
        self._throttler.load_state(data)

    async def evaluate(
        self,
        area_id: str,
        area_name: str,
        current_temp: float | None,
        current_humidity: float | None,
        outdoor_temp: float | None,
        settings: dict,
        celsius_delta_to_ha_fn: Callable[[float], float] | None = None,
        ha_temp_unit_str_fn: Callable[[], str] | None = None,
        *,
        can_heat: bool = True,
    ) -> MoldResult:
        """Evaluate mold risk and prevention for a room.

        Returns a MoldResult with risk level, surface RH, and prevention state.
        Prevention needs a room that can heat; the risk is reported either way.
        """
        result = MoldResult()

        if not (settings.get("mold_detection_enabled") or settings.get("mold_prevention_enabled")):
            # Switched off (globally or for this room): drop a running risk
            # timer and its notifications so they don't outlive the setting;
            # these stay up through a dip or a boost end while their episode runs
            if (
                area_id in self._risk_since
                or self._prevention_active.get(area_id)
                or self._throttler.is_open(f"detect_{area_id}")
                or self._throttler.is_open(f"prevent_{area_id}")
            ):
                await self._dismiss_all(area_id)
            self._forget_run(area_id)
            # Off and on again must not skip the cooldown of the last message
            self._throttler.end_episode(f"detect_{area_id}")
            self._throttler.end_episode(f"prevent_{area_id}")
            return result

        if current_humidity is None or current_temp is None:
            return result

        risk_level, surface_rh, surface_temp = calculate_mold_risk(
            current_temp,
            current_humidity,
            outdoor_temp,
            f_rsi=settings.get("mold_f_rsi", DEFAULT_MOLD_F_RSI),
        )
        result.risk_level = risk_level
        result.surface_rh = surface_rh
        result.surface_temp = surface_temp

        threshold = settings.get(
            "mold_humidity_threshold",
            DEFAULT_MOLD_HUMIDITY_THRESHOLD,
        )

        now = time.time()
        is_risky = current_humidity >= threshold or risk_level in (MOLD_RISK_WARNING, MOLD_RISK_CRITICAL)
        sustained_minutes = settings.get(
            "mold_sustained_minutes",
            DEFAULT_MOLD_SUSTAINED_MINUTES,
        )
        dry_long = self._dry_long(area_id, is_risky, surface_rh, now)

        if is_risky:
            if area_id not in self._risk_since:
                self._risk_since[area_id] = now

            sustained_seconds = now - self._risk_since[area_id]

            # Notify if sustained long enough
            if (
                settings.get("mold_detection_enabled")
                and settings.get("mold_notifications_enabled", True)
                and sustained_seconds >= sustained_minutes * 60
            ):
                cooldown = (
                    settings.get(
                        "mold_notification_cooldown",
                        DEFAULT_MOLD_COOLDOWN_MINUTES,
                    )
                    * 60
                )
                # One message per risk, again when it turns critical or after a day (#592)
                severity = _SEVERITY.get(risk_level, 0)
                if self._throttler.should_send(
                    f"detect_{area_id}",
                    cooldown,
                    now,
                    severity=severity,
                    remind_after=max(cooldown, MOLD_NOTIFY_REMIND_HOURS * 3600),
                ):
                    targets = settings.get("mold_notification_targets", [])
                    title, message = await async_notification_text(
                        self.hass,
                        "mold_risk",
                        critical=severity == 2,
                        area=area_name,
                        room_humidity=current_humidity,
                        surface_humidity=surface_rh,
                    )
                    task = await async_send_mold_notification(
                        self.hass,
                        area_id,
                        area_name,
                        targets,
                        message=message,
                        title=title,
                        tag_suffix="risk",
                    )
                    if task is not None:
                        self._pushed[f"{area_id}_risk"] = targets
                    self._throttler.record_sent(f"detect_{area_id}", now, severity)

        else:
            # Risk cleared -- use hysteresis for deactivation
            if surface_rh < (MOLD_SURFACE_RH_WARNING - MOLD_HYSTERESIS):
                self._risk_since.pop(area_id, None)
                if dry_long:
                    await self._end_episode(area_id, "detect", "risk")

        await self._apply_prevention(
            result,
            area_id,
            area_name,
            risk_level,
            surface_rh,
            settings,
            celsius_delta_to_ha_fn,
            ha_temp_unit_str_fn,
            can_heat,
            dry_long,
        )
        return result

    def _dry_long(self, area_id: str, is_risky: bool, surface_rh: float, now: float) -> bool:
        """Whether the room has been clear for MOLD_NOTIFY_CLEAR_HOURS, which ends its message episodes.

        Clear is below the warning minus the hysteresis: an airing, a heating cycle or a boost lowers
        the estimate for a few hours while the wall stays damp; ending the episode at the first such
        reading sent a new message after every dip (#592). A sensor outage (no evaluation) does not
        restart the hold.
        """
        clear = not is_risky and surface_rh < MOLD_SURFACE_RH_WARNING - MOLD_HYSTERESIS
        if not clear:
            self._dry_since.pop(area_id, None)
            return False
        return now - self._dry_since.setdefault(area_id, now) >= MOLD_NOTIFY_CLEAR_HOURS * 3600

    async def _apply_prevention(
        self,
        result: MoldResult,
        area_id: str,
        area_name: str,
        risk_level: str,
        surface_rh: float | None,
        settings: dict,
        celsius_delta_to_ha_fn: Callable[[float], float] | None,
        ha_temp_unit_str_fn: Callable[[], str] | None,
        can_heat: bool,
        dry_long: bool,
    ) -> None:
        """Raise the target while the wall is at risk, with hysteresis on the way out.

        The boost itself lowers the surface RH; switching it off right below the warning let the
        wall cool back over it within minutes. A running boost holds until the surface RH has been
        MOLD_HYSTERESIS below the warning for MOLD_PREVENTION_RELEASE_MINUTES: the estimate follows
        the room air, which a heater warms in minutes while the wall lags behind.
        """
        enabled = bool(settings.get("mold_prevention_enabled")) and can_heat
        was_active = self._prevention_active.get(area_id, False)
        at_risk = risk_level in (MOLD_RISK_WARNING, MOLD_RISK_CRITICAL)
        in_band = surface_rh is not None and surface_rh >= MOLD_SURFACE_RH_WARNING - MOLD_HYSTERESIS
        wanted = enabled and (at_risk or (was_active and in_band))
        if was_active and enabled and not wanted:
            clear_since = self._clear_since.setdefault(area_id, time.time())
            wanted = time.time() - clear_since < MOLD_PREVENTION_RELEASE_MINUTES * 60
        else:
            self._clear_since.pop(area_id, None)
        if not wanted:
            # The next boost of the same risk sends no new notice, and the messages stay up until
            # the risk is over (#592); not on can_heat, an AC whose state is not there yet reads unable
            if dry_long or not settings.get("mold_prevention_enabled"):
                await self._end_episode(area_id, "prevent", "prevention")
            if was_active:
                self._prevention_active[area_id] = False
                self._clear_since.pop(area_id, None)
            return

        intensity = settings.get("mold_prevention_intensity", "medium")
        result.prevention_delta = mold_prevention_delta(intensity)
        result.prevention_active = True
        if was_active:
            return
        self._prevention_active[area_id] = True
        now = time.time()
        cooldown = settings.get("mold_notification_cooldown", DEFAULT_MOLD_COOLDOWN_MINUTES) * 60
        if (
            settings.get("mold_prevention_notify_enabled")
            and settings.get("mold_notifications_enabled", True)
            and celsius_delta_to_ha_fn is not None
            and ha_temp_unit_str_fn is not None
            and self._throttler.should_send(
                f"prevent_{area_id}", cooldown, now, remind_after=max(cooldown, MOLD_NOTIFY_REMIND_HOURS * 3600)
            )
        ):
            targets = settings.get("mold_prevention_notify_targets", [])
            title, message = await async_notification_text(
                self.hass,
                "mold_prevention",
                area=area_name,
                delta=celsius_delta_to_ha_fn(result.prevention_delta),
                unit=ha_temp_unit_str_fn(),
            )
            task = await async_send_mold_notification(
                self.hass,
                area_id,
                area_name,
                targets,
                message=message,
                title=title,
                tag_suffix="prevention",
            )
            if task is not None:
                self._pushed[f"{area_id}_prevention"] = targets
            self._throttler.record_sent(f"prevent_{area_id}", now)

    def prune(self, area_ids: set[str]) -> None:
        """Drop the notification state of rooms no longer stored (deleted while HA was down)."""
        for key in self._throttler.keys():
            if key.partition("_")[2] not in area_ids:
                self._throttler.clear(key)

    async def _dismiss(self, area_id: str, tag_suffix: str) -> None:
        """Dismiss the sidebar message, and the push only if one went out (to the phones it went to)."""
        dismiss_mold_notification(self.hass, area_id, tag_suffix)
        targets = self._pushed.pop(f"{area_id}_{tag_suffix}", None)
        if targets is not None:
            await async_clear_mold_notification(self.hass, area_id, targets, tag_suffix)

    async def _end_episode(self, area_id: str, key_prefix: str, tag_suffix: str) -> None:
        """End a running message episode and take its message down, sidebar and push."""
        key = f"{key_prefix}_{area_id}"
        if self._throttler.is_open(key):
            self._throttler.end_episode(key)
            await self._dismiss(area_id, tag_suffix)

    async def _dismiss_all(self, area_id: str) -> None:
        await self._dismiss(area_id, "risk")
        await self._dismiss(area_id, "prevention")

    async def async_dismiss_room(self, area_id: str) -> None:
        """Take a deleted room's messages down, sidebar and the pushes that went out."""
        await self._dismiss_all(area_id)

    def _forget_run(self, area_id: str) -> None:
        self._risk_since.pop(area_id, None)
        self._prevention_active.pop(area_id, None)
        self._clear_since.pop(area_id, None)
        self._dry_since.pop(area_id, None)

    def remove_room(self, area_id: str) -> None:
        """Clean up state for a removed room."""
        self._forget_run(area_id)
        self._pushed.pop(f"{area_id}_risk", None)
        self._pushed.pop(f"{area_id}_prevention", None)
        self._throttler.clear(f"detect_{area_id}")
        self._throttler.clear(f"prevent_{area_id}")
