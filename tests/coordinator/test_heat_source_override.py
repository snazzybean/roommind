"""Lifecycle tests for independent heat-source overrides."""

from __future__ import annotations

import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from .conftest import _create_coordinator, _make_store_mock


def _room(source="ac", until=None):
    return {
        "area_id": "living",
        "heat_source_override": source,
        "heat_source_override_until": until,
    }


@pytest.mark.asyncio
async def test_expired_override_is_removed_and_cleared(hass, mock_config_entry):
    store = _make_store_mock()
    until = time.time() - 60
    store.get_room.return_value = _room(until=until)
    store.async_update_room = AsyncMock()
    hass.data = {"roommind": {"store": store}}
    coordinator = _create_coordinator(hass, mock_config_entry)
    tasks = []
    hass.async_create_task = MagicMock(side_effect=tasks.append)
    room = _room(until=until)

    expired = coordinator._expire_heat_source_override(room)
    assert expired["heat_source_override"] is None
    assert expired["heat_source_override_until"] is None
    assert len(tasks) == 1
    await tasks[0]
    store.async_update_room.assert_awaited_once_with(
        "living",
        {"heat_source_override": None, "heat_source_override_until": None},
    )


@pytest.mark.asyncio
async def test_expiry_does_not_clear_a_replaced_override(hass, mock_config_entry):
    store = _make_store_mock()
    old_until = time.time() - 10
    store.get_room.return_value = _room(source="auto", until=time.time() + 600)
    store.async_update_room = AsyncMock()
    hass.data = {"roommind": {"store": store}}
    coordinator = _create_coordinator(hass, mock_config_entry)

    await coordinator._async_end_heat_source_override_if_unchanged("living", "ac", old_until)
    store.async_update_room.assert_not_called()


def test_active_override_is_not_expired(hass, mock_config_entry):
    store = _make_store_mock()
    hass.data = {"roommind": {"store": store}}
    coordinator = _create_coordinator(hass, mock_config_entry)
    hass.async_create_task = MagicMock()
    room = _room(until=time.time() + 600)
    assert coordinator._expire_heat_source_override(room) is room
    hass.async_create_task.assert_not_called()
