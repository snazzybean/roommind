"""Phones as notify entities that record every message RoomMind sends (#592)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.notify import NotifyEntity, NotifyEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .entity import SimEntity


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, add: AddEntitiesCallback) -> None:
    rt = hass.data[DOMAIN]
    add([SimNotify(rt, eid) for eid in rt.scn.notify])


class SimNotify(SimEntity, NotifyEntity):
    _attr_supported_features = NotifyEntityFeature.TITLE

    def __init__(self, rt: Any, entity_id: str) -> None:
        super().__init__(rt, entity_id, entity_id.partition(".")[2])

    async def async_send_message(self, message: str, title: str | None = None) -> None:
        self.rt.log_command(self.entity_id, "send_message", {"title": title, "message": message}, "accepted")
