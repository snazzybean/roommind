"""Notification utilities for RoomMind.

Provides throttled notification sending to HA notify entities with
per-device home/away filtering and persistent-notification fallback.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path

from homeassistant.components.persistent_notification import (
    async_create,
    async_dismiss,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.translation import async_get_translations

from ..const import DOMAIN

_LOGGER = logging.getLogger(__name__)

NOTIF_PREFIX = "roommind_mold_"
# Per target; a phone push that hangs must not hold back the others or the fallback
NOTIFY_TIMEOUT_S = 15
_TRANSLATIONS_DIR = Path(__file__).resolve().parents[1] / "translations"
_NOTIFICATION_ERRORS = (KeyError, ValueError, IndexError, TypeError)


def _language(hass: HomeAssistant) -> str:
    """System language without a region, English when the config has none."""
    raw = getattr(getattr(hass, "config", None), "language", None)
    if isinstance(raw, str) and raw:
        return raw.split("-", 1)[0]
    return "en"


def _common_from_file(language: str) -> dict[str, str]:
    """Notification strings from the integration catalog, empty when the file has none."""
    path = _TRANSLATIONS_DIR / f"{language}.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    common = data.get("common", {})
    if not isinstance(common, dict):
        return {}
    return {key: value for key, value in common.items() if isinstance(value, str)}


async def _common_strings(hass: HomeAssistant, language: str) -> dict[str, str]:
    """HA translations for *language*, or the catalog file when HA has none."""
    prefix = f"component.{DOMAIN}.common."
    try:
        loaded = await async_get_translations(hass, language, "common", [DOMAIN])
    except Exception:  # noqa: BLE001
        loaded = {}
    flat = {
        key[len(prefix) :]: value
        for key, value in loaded.items()
        if isinstance(key, str) and key.startswith(prefix) and isinstance(value, str)
    }
    return flat or _common_from_file(language)


def _format_notification(
    common: dict[str, str], notification: str, *, critical: bool, values: dict[str, str | float | None]
) -> tuple[str, str]:
    """Title and message from one catalog. Raises when a key or format is unusable."""
    missing = common["notification_not_configured"]
    params = {key: missing if value is None else value for key, value in values.items()}
    title_key = f"notification_{notification}_critical_title" if critical else f"notification_{notification}_title"
    title = common[title_key]
    message = common[f"notification_{notification}_message"].format(**params)
    if not isinstance(title, str) or not isinstance(message, str):
        raise TypeError(notification)
    return title, message


async def async_notification_text(
    hass: HomeAssistant, notification: str, *, critical: bool = False, **values: str | float | None
) -> tuple[str, str]:
    """Return a notification title and message in the system language.

    A catalog that cannot be formatted falls back to English, so a bad placeholder
    cannot stop the update cycle.
    """
    language = _language(hass)
    try:
        return _format_notification(
            await _common_strings(hass, language), notification, critical=critical, values=values
        )
    except _NOTIFICATION_ERRORS:
        if language == "en":
            raise
    try:
        return _format_notification(await _common_strings(hass, "en"), notification, critical=critical, values=values)
    except _NOTIFICATION_ERRORS:
        return _format_notification(_common_from_file("en"), notification, critical=critical, values=values)


class NotificationThrottler:
    """Per-key throttling: one message per episode, and messages at least the cooldown apart.

    An episode starts with ``record_sent`` and runs until ``end_episode``. Inside it a key
    sends again only when its severity rises above what it reported, or as a reminder after
    ``remind_after``; a lasting risk sent a message every cooldown, and each one stacked on
    the phone (#592). The state is saved through ``get_state``/``load_state``, a restart in
    the middle of an episode must not send again. ``dirty`` is set on every change and
    reset by the caller.
    """

    def __init__(self) -> None:
        self._last_sent: dict[str, float] = {}
        self._open: dict[str, int] = {}  # key -> highest severity reported in the episode
        self.dirty = False

    def should_send(
        self,
        key: str,
        cooldown_seconds: float,
        now: float | None = None,
        *,
        severity: int = 0,
        remind_after: float | None = None,
    ) -> bool:
        """Return True if *key* may send: a new episode, a worse one, or a due reminder.

        Never within the cooldown of the last message.
        """
        last = self._last_sent.get(key)
        if last is None:
            return True
        now = time.time() if now is None else now
        gap = now - last
        if gap < cooldown_seconds:
            return False
        if key not in self._open:
            return True
        return severity > self._open[key] or (remind_after is not None and gap >= remind_after)

    def record_sent(self, key: str, now: float | None = None, severity: int = 0) -> None:
        """Record that a notification was just sent for *key*; this starts or continues its episode."""
        self._last_sent[key] = time.time() if now is None else now
        self._open[key] = max(severity, self._open.get(key, severity))
        self.dirty = True

    def end_episode(self, key: str) -> None:
        """End the episode of *key*; the next message still waits for the cooldown."""
        if self._open.pop(key, None) is not None:
            self.dirty = True

    def clear(self, key: str) -> None:
        """Clear throttle state for *key* (allows immediate re-send)."""
        if (self._last_sent.pop(key, None), self._open.pop(key, None)) != (None, None):
            self.dirty = True

    def is_open(self, key: str) -> bool:
        """Return True while *key* has an episode running."""
        return key in self._open

    def keys(self) -> list[str]:
        """Return every key with state."""
        return list(self._last_sent)

    def get_state(self) -> dict[str, dict]:
        """Return the state to persist."""
        return {
            key: {"sent": sent, "open": key in self._open, "severity": self._open.get(key, 0)}
            for key, sent in self._last_sent.items()
        }

    def load_state(self, data: dict) -> None:
        """Restore a state from ``get_state``; broken entries are skipped.

        A send time in the future (the clock was ahead) counts as now, else it would block the key.
        """
        self._last_sent = {}
        self._open = {}
        now = time.time()
        for key, entry in (data if isinstance(data, dict) else {}).items():
            try:
                self._last_sent[key] = min(float(entry["sent"]), now)
                severity = int(entry.get("severity", 0))
            except (KeyError, TypeError, ValueError, AttributeError):
                self._last_sent.pop(key, None)
                continue
            if entry.get("open"):
                self._open[key] = severity
        self.dirty = False


def _is_person_home(hass: HomeAssistant, person_entity: str) -> bool:
    """Check if a person entity is home (fail-safe: unknown/unavailable → home)."""
    state = hass.states.get(person_entity)
    if state is None or state.state in ("unavailable", "unknown"):
        return True  # fail-safe: treat as home
    return bool(state.state == "home")


async def async_send_mold_notification(
    hass: HomeAssistant,
    area_id: str,
    area_name: str,
    targets: list[dict],
    message: str,
    title: str,
    tag_suffix: str = "risk",
    prefix: str = NOTIF_PREFIX,
) -> asyncio.Task[None] | None:
    """Send mold notification to configured targets.

    For each target dict ``{entity_id, person_entity, notify_when}``:
    - If ``notify_when == "home_only"`` and *person_entity* is set and the
      person is not home, the target is skipped.
    - Otherwise the notification goes to the notify entity via ``notify.send_message``,
      or to the legacy notify service of that name.

    If *targets* is empty, a persistent HA notification is created as fallback.
    The sends run in a background task (returned), each waits for the delivery,
    so the coordinator cycle does not; the fallback follows when all of them failed.

    Args:
        hass: Home Assistant instance.
        area_id: Room/area identifier (used for deduplication tags).
        area_name: Human-readable area name (for display in notifications).
        targets: List of notification target dicts.
        message: Notification body text.
        title: Notification title.
        tag_suffix: Suffix for deduplication tag (e.g. "risk", "prevention").
        prefix: Start of the tag and notification id (battery messages have their own).
    """
    tag = f"{prefix}{area_id}_{tag_suffix}"
    notification_id = tag

    if not targets:
        # Fallback: persistent notification in HA sidebar
        async_create(hass, message, title=title, notification_id=notification_id)
        return None

    recipients: list[str] = []
    for target in targets:
        entity_id = target.get("entity_id", "")
        if not entity_id:
            continue

        # Home/away filtering
        person_entity = target.get("person_entity", "")
        notify_when = target.get("notify_when", "always")
        if notify_when == "home_only" and person_entity:
            if not _is_person_home(hass, person_entity):
                _LOGGER.debug(
                    "Skipping notification to %s — person %s is away",
                    entity_id,
                    person_entity,
                )
                continue
        recipients.append(entity_id)

    if not recipients:
        # All targets were skipped → persistent fallback
        async_create(hass, message, title=title, notification_id=notification_id)
        return None
    task: asyncio.Task[None] = hass.async_create_background_task(
        _async_deliver(hass, recipients, message, title, tag), name=f"roommind_notify_{tag}"
    )
    return task


async def _async_deliver(hass: HomeAssistant, recipients: list[str], message: str, title: str, tag: str) -> None:
    """Send to every recipient; the sidebar gets the message only when none of them took it."""
    sent_any = False
    for entity_id in recipients:
        try:
            async with asyncio.timeout(NOTIFY_TIMEOUT_S):
                await _async_notify(hass, entity_id, message, title, tag)
            sent_any = True
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Failed to send notification to %s: %s", entity_id, repr(err))
    if not sent_any:
        async_create(hass, message, title=title, notification_id=tag)


async def _async_notify(hass: HomeAssistant, target: str, message: str, title: str, tag: str) -> None:
    """Send to a notify entity, or to a legacy notify service typed in by hand.

    ``notify.send_message`` accepts only message and title and rejects ``data``
    (#502); a legacy service such as ``notify.mobile_app_<phone>`` has no state,
    and an entity service would only log it as missing. An unavailable entity is
    skipped by HA without an error, so it counts as failed here. Only the Companion
    app's services get ``data`` (tag and group, the app replaces the room's older
    alert); other legacy services may reject keys they do not know. A notify entity of the
    Companion app goes to the app's own service of the same phone for the tag (#592).
    """
    state = hass.states.get(target)
    if state is not None:
        if state.state == "unavailable":
            raise ValueError("notify entity is unavailable")
        service = _companion_service(hass, target)
        if service is None:
            await hass.services.async_call(
                "notify", "send_message", {"entity_id": target, "message": message, "title": title}, blocking=True
            )
            return
    else:
        domain, _, service = target.partition(".")
        if domain != "notify" or not hass.services.has_service("notify", service):
            raise ValueError("no notify entity or service with this name")
    data: dict = {"message": message, "title": title}
    if service.startswith("mobile_app_"):
        data["data"] = {"tag": tag, "group": "roommind"}
    await hass.services.async_call("notify", service, data, blocking=True)


def _companion_service(hass: HomeAssistant, entity_id: str) -> str | None:
    """Return the Companion app's notify service of the phone behind its notify entity, if any.

    HA names the service after the app's device name, which two phones can share (the last one
    registered gets it); like HA's own mobile_app device action, it is looked up by the phone's
    webhook id, so a shared name falls back to ``send_message`` instead of reaching the other phone.
    """
    entry = er.async_get(hass).async_get(entity_id)
    if entry is None or entry.platform != "mobile_app" or not entry.config_entry_id:
        return None
    config_entry = hass.config_entries.async_get_entry(entry.config_entry_id)
    webhook_id = config_entry.data.get("webhook_id") if config_entry is not None else None
    targets = getattr((hass.data.get("mobile_app") or {}).get("notify"), "registered_targets", None)
    service: str | None = None
    if webhook_id and isinstance(targets, dict):
        service = next((str(name) for name, hook in targets.items() if hook == webhook_id), None)
    if service and hass.services.has_service("notify", service):
        return service
    _LOGGER.debug("No Companion app service for %s, sending without tag", entity_id)
    return None


def dismiss_mold_notification(
    hass: HomeAssistant,
    area_id: str,
    tag_suffix: str = "risk",
    prefix: str = NOTIF_PREFIX,
) -> None:
    """Dismiss the persistent mold notification for a room."""
    notification_id = f"{prefix}{area_id}_{tag_suffix}"
    async_dismiss(hass, notification_id)


def _mobile_app_service(hass: HomeAssistant, target: str) -> str | None:
    """The Companion app notify service behind a notify entity or a legacy service name, if it is one."""
    if hass.states.get(target) is not None:
        service = _companion_service(hass, target)
    else:
        domain, _, service = target.partition(".")
        if domain != "notify" or not hass.services.has_service("notify", service):
            return None
    return service if service and service.startswith("mobile_app_") else None


async def async_clear_mold_notification(
    hass: HomeAssistant,
    area_id: str,
    targets: list[dict],
    tag_suffix: str = "risk",
    prefix: str = NOTIF_PREFIX,
) -> None:
    """Take the push with this room's tag off the phones of the targets (Companion app ``clear_notification``).

    The home/away filter does not apply: clearing a push that never arrived does nothing.
    """
    tag = f"{prefix}{area_id}_{tag_suffix}"
    for target in targets:
        entity_id = target.get("entity_id", "")
        service = _mobile_app_service(hass, entity_id) if entity_id else None
        if service is None:
            continue
        try:
            async with asyncio.timeout(NOTIFY_TIMEOUT_S):
                await hass.services.async_call(
                    "notify",
                    service,
                    {"message": "clear_notification", "data": {"tag": tag}},
                    blocking=True,
                )
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Failed to clear notification on %s: %s", entity_id, repr(err))
