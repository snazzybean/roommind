"""What set a room's targets, recorded for the analytics chart."""

from __future__ import annotations

import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.roommind.const import (
    TARGET_REASON_AWAY,
    TARGET_REASON_AWAY_SCHEDULE,
    TARGET_REASON_OVERRIDE,
    TARGET_REASON_VACANT,
    TARGET_REASON_VACATION,
)
from custom_components.roommind.utils.price_utils import LEVEL_EXPENSIVE, PriceSignal

from .conftest import SAMPLE_ROOM, _create_coordinator, _make_store_mock, make_mock_states_get

OVERRIDE = {"override_heat": 25.0, "override_cool": 25.0, "override_until": None, "override_type": "boost"}


def test_schedule_has_no_reason(hass, mock_config_entry):
    coordinator = _create_coordinator(hass, mock_config_entry)
    _, reason = coordinator._resolve_target_temps_and_reason(SAMPLE_ROOM, {})
    assert reason == ""


def test_override_is_named(hass, mock_config_entry):
    coordinator = _create_coordinator(hass, mock_config_entry)
    targets, reason = coordinator._resolve_target_temps_and_reason({**SAMPLE_ROOM, **OVERRIDE}, {})
    assert targets.heat == 25.0
    assert reason == TARGET_REASON_OVERRIDE


def test_override_cleared_by_presence_is_away(hass, mock_config_entry):
    coordinator = _create_coordinator(hass, mock_config_entry)
    coordinator._is_presence_away = lambda room, settings: True
    _, reason = coordinator._resolve_target_temps_and_reason(
        {**SAMPLE_ROOM, **OVERRIDE}, {"presence_clears_override": True}
    )
    assert reason == TARGET_REASON_AWAY


def test_vacation_is_named(hass, mock_config_entry):
    coordinator = _create_coordinator(hass, mock_config_entry)
    settings = {"vacation_until": time.time() + 3600, "vacation_temp": 15.0}
    targets, reason = coordinator._resolve_target_temps_and_reason(SAMPLE_ROOM, settings)
    assert targets.heat == 15.0
    assert reason == TARGET_REASON_VACATION


@pytest.mark.parametrize("action", ["eco", "off", "away"])
def test_presence_away_is_named(hass, mock_config_entry, action):
    coordinator = _create_coordinator(hass, mock_config_entry)
    coordinator._is_presence_away = lambda room, settings: True
    _, reason = coordinator._resolve_target_temps_and_reason(SAMPLE_ROOM, {"presence_away_action": action})
    assert reason == TARGET_REASON_AWAY


def test_empty_room_is_named_only_when_it_lowered_the_target(hass, mock_config_entry):
    coordinator = _create_coordinator(hass, mock_config_entry)
    room = {**SAMPLE_ROOM, "eco_heat": 17.0, "eco_cool": 27.0}
    with patch.object(coordinator, "_resolve_schedule_targets", return_value=_targets(21.0, 24.0)):
        _, lowered = coordinator._resolve_target_temps_and_reason(room, {}, room_vacant=True)
    with patch.object(coordinator, "_resolve_schedule_targets", return_value=_targets(17.0, 27.0)):
        _, already_eco = coordinator._resolve_target_temps_and_reason(room, {}, room_vacant=True)
    assert lowered == TARGET_REASON_VACANT
    assert already_eco == ""


def _targets(heat, cool):
    from custom_components.roommind.utils.schedule_utils import TargetTemps

    return TargetTemps(heat=heat, cool=cool)


async def _run_cycle(hass, mock_config_entry, room, mold_delta=None):
    store = _make_store_mock({"living_room_abc12345": room})
    hass.data = {"roommind": {"store": store}}
    hass.states.get = MagicMock(side_effect=make_mock_states_get(schedule_state="off"))
    hass.services.async_call = AsyncMock()
    coordinator = _create_coordinator(hass, mock_config_entry)
    if mold_delta is not None:
        coordinator._evaluate_mold_risk = AsyncMock(return_value=("critical", 85.0, 12.0, True, mold_delta))
    data = await coordinator._async_update_data()
    return data["rooms"]["living_room_abc12345"]


@pytest.mark.asyncio
async def test_room_state_carries_the_reason(hass, mock_config_entry):
    state = await _run_cycle(hass, mock_config_entry, {**SAMPLE_ROOM, **OVERRIDE})
    assert state["target_reason"] == TARGET_REASON_OVERRIDE
    assert state["mold_boost"] == 0.0


@pytest.mark.asyncio
async def test_room_state_carries_the_mold_boost_on_top_of_the_schedule(hass, mock_config_entry):
    state = await _run_cycle(hass, mock_config_entry, SAMPLE_ROOM, mold_delta=2.0)
    assert state["target_reason"] == ""
    assert state["mold_boost"] == 2.0


@pytest.mark.asyncio
async def test_room_state_without_reason_follows_the_schedule(hass, mock_config_entry):
    state = await _run_cycle(hass, mock_config_entry, SAMPLE_ROOM)
    assert state["target_reason"] == ""


def test_presence_away_uses_the_away_level(hass, mock_config_entry):
    """presence_away_action "away": nobody home uses the room's away levels, eco where unset."""
    coordinator = _create_coordinator(hass, mock_config_entry)
    coordinator._is_presence_away = lambda room, settings: True
    settings = {"presence_away_action": "away"}
    room = {**SAMPLE_ROOM, "eco_heat": 18.0, "eco_cool": 27.0, "away_heat": 16.0}
    targets, reason = coordinator._resolve_target_temps_and_reason(room, settings)
    assert (targets.heat, targets.cool) == (16.0, 27.0)
    assert reason == TARGET_REASON_AWAY
    unset = {**SAMPLE_ROOM, "eco_heat": 18.0, "eco_cool": 27.0}
    targets, _ = coordinator._resolve_target_temps_and_reason(unset, settings)
    assert (targets.heat, targets.cool) == (18.0, 27.0)


def test_presence_away_level_is_capped_by_the_schedule(hass, mock_config_entry):
    """D480: leaving during an 18 °C night must not heat up to an away level of 19."""
    coordinator = _create_coordinator(hass, mock_config_entry)
    coordinator._is_presence_away = lambda room, settings: True
    settings = {"presence_away_action": "away"}
    room = {**SAMPLE_ROOM, "eco_heat": 17.0, "eco_cool": 27.0, "away_heat": 19.0}
    coordinator._resolve_schedule_targets = lambda *a: _targets(18.0, 27.0)
    targets, _ = coordinator._resolve_target_temps_and_reason(room, settings)
    assert targets.heat == 18.0
    coordinator._resolve_schedule_targets = lambda *a: _targets(None, None)
    targets, _ = coordinator._resolve_target_temps_and_reason(room, settings)
    assert (targets.heat, targets.cool) == (None, None)
    coordinator._resolve_schedule_targets = lambda *a: _targets(21.0, 24.0)
    targets, _ = coordinator._resolve_target_temps_and_reason(room, settings, room_vacant=True)
    assert targets.heat == 17.0


def test_presence_away_held_back_by_the_schedule_is_named(hass, mock_config_entry):
    coordinator = _create_coordinator(hass, mock_config_entry)
    coordinator._is_presence_away = lambda room, settings: True
    settings = {"presence_away_action": "away"}
    room = {**SAMPLE_ROOM, "eco_heat": 17.0, "eco_cool": 27.0, "away_heat": 19.0}
    for sched, reason in (
        (_targets(18.0, 27.0), TARGET_REASON_AWAY_SCHEDULE),
        (_targets(None, None), TARGET_REASON_AWAY_SCHEDULE),
        (_targets(21.0, 27.0), TARGET_REASON_AWAY),
    ):
        coordinator._resolve_schedule_targets = lambda *a, sched=sched: sched
        assert coordinator._resolve_target_temps_and_reason(room, settings)[1] == reason


def test_presence_away_level_follows_the_price_shift_at_home(hass, mock_config_entry):
    """#530: an expensive hour lowers home to 20; away 20.5 must not stay above it."""
    coordinator = _create_coordinator(hass, mock_config_entry)
    coordinator._is_presence_away = lambda room, settings: True
    coordinator._price_manager.signal = PriceSignal(current_level=LEVEL_EXPENSIVE, now=time.time())
    settings = {"presence_away_action": "away"}
    room = {**SAMPLE_ROOM, "eco_heat": 17.0, "eco_cool": 27.0, "away_heat": 20.5, "price_shift": 1.0}
    coordinator._resolve_schedule_targets = lambda *a: _targets(21.0, 27.0)
    targets, _ = coordinator._resolve_target_temps_and_reason(room, settings)
    assert targets.heat == 20.0
    targets, _ = coordinator._resolve_target_temps_and_reason({**room, "price_shift": 0}, settings)
    assert targets.heat == 20.5
