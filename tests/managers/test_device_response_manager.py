"""Devices that do not take RoomMind's commands (dead radio path, hung TRV)."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from custom_components.roommind.managers.device_response_manager import (
    FORGET_AFTER_S,
    UNRESPONSIVE_AFTER_S,
    DeviceResponseManager,
)

EID = "climate.trv"
OFF = ("off", 7.0, None)
HEAT = ("heat", 25.0, None)


def _flagged(manager: DeviceResponseManager) -> bool:
    return manager.unresponsive([EID]) == [EID]


def _unresponsive_manager() -> DeviceResponseManager:
    manager = DeviceResponseManager()
    manager.observe(EID, follows=False, shown=OFF, now=0)
    manager.observe(EID, follows=False, shown=OFF, now=UNRESPONSIVE_AFTER_S)
    return manager


def test_a_short_lag_is_no_fault():
    manager = DeviceResponseManager()
    manager.observe(EID, follows=False, shown=OFF, now=0)
    manager.observe(EID, follows=False, shown=OFF, now=UNRESPONSIVE_AFTER_S - 1)
    assert not _flagged(manager)


def test_not_following_for_long_is_a_fault():
    assert _flagged(_unresponsive_manager())


def test_following_in_between_starts_the_wait_again():
    manager = DeviceResponseManager()
    manager.observe(EID, follows=False, shown=OFF, now=0)
    manager.observe(EID, follows=True, shown=HEAT, now=60)
    manager.observe(EID, follows=False, shown=HEAT, now=UNRESPONSIVE_AFTER_S)
    assert not _flagged(manager)


def test_a_command_that_matches_the_unchanged_state_proves_nothing():
    manager = _unresponsive_manager()
    # RoomMind goes idle: "off" is what the dead device shows anyway
    manager.observe(EID, follows=True, shown=OFF, now=UNRESPONSIVE_AFTER_S + 30)
    assert _flagged(manager)


def test_the_fault_ends_once_the_device_moves_to_what_was_asked():
    manager = _unresponsive_manager()
    manager.observe(EID, follows=True, shown=HEAT, now=UNRESPONSIVE_AFTER_S + 30)
    assert not _flagged(manager)


def test_an_unconfirmed_fault_is_forgotten():
    manager = _unresponsive_manager()
    manager.observe(EID, follows=True, shown=OFF, now=UNRESPONSIVE_AFTER_S + FORGET_AFTER_S + 1)
    assert not _flagged(manager)


def test_forget_drops_the_device():
    manager = _unresponsive_manager()
    manager.forget(EID)
    assert not _flagged(manager)


@pytest.mark.parametrize("state", [None, "unavailable", "unknown"])
def test_a_device_that_is_gone_is_no_longer_reported(state):
    # Home Assistant shows that itself, and the battery hint names it as unreachable
    manager = _unresponsive_manager()
    hass = MagicMock()
    hass.states.get.return_value = None if state is None else MagicMock(state=state)
    manager.check(hass, EID, now=UNRESPONSIVE_AFTER_S + 30)
    assert not _flagged(manager)
