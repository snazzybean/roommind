"""The coordinator remembers when a heating run ended and shows a pause the thermostats set."""

from __future__ import annotations

import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.roommind.const import MODE_HEATING, MODE_IDLE

from .conftest import SAMPLE_ROOM, _create_coordinator, _make_store_mock, make_mock_states_get

AREA = "living_room_abc12345"


@pytest.fixture
def coordinator(hass, mock_config_entry):
    room = {**SAMPLE_ROOM, "devices": [{**SAMPLE_ROOM["devices"][0], "min_off_minutes": 10}]}
    hass.data = {"roommind": {"store": _make_store_mock({AREA: room}, {"control_mode": "bangbang"})}}
    hass.states.get = MagicMock(side_effect=make_mock_states_get(temp="20.6", outdoor_temp="5.0"))
    hass.services.async_call = AsyncMock()
    return _create_coordinator(hass, mock_config_entry)


async def test_pause_after_a_run_is_kept_and_shown(coordinator):
    stopped = time.time() - 120
    coordinator._mode_seeded.add(AREA)
    coordinator._heat_stopped_at[AREA] = stopped
    room = (await coordinator._async_update_data())["rooms"][AREA]
    assert room["mode"] == MODE_IDLE
    assert room["compressor_protection_reason"] == "min_off"
    assert room["compressor_protection_until"] == pytest.approx(stopped + 600)

    coordinator._heat_stopped_at[AREA] = time.time() - 601
    room = (await coordinator._async_update_data())["rooms"][AREA]
    assert room["mode"] == MODE_HEATING
    assert room["compressor_protection_reason"] is None


async def test_end_of_a_run_is_noted_once(coordinator):
    coordinator._previous_modes[AREA] = MODE_HEATING
    coordinator.hass.states.get = MagicMock(side_effect=make_mock_states_get(temp="22.0", outdoor_temp="5.0"))
    with patch("custom_components.roommind.coordinator.time.time", return_value=1_800_000_000.0):
        await coordinator._async_update_data()
    first = coordinator._heat_stopped_at[AREA]
    assert first == 1_800_000_000.0
    await coordinator._async_update_data()
    assert coordinator._heat_stopped_at[AREA] == first


async def test_the_target_a_run_started_for_is_kept_until_it_ends(coordinator):
    coordinator._mode_seeded.add(AREA)
    await coordinator._async_update_data()
    assert coordinator._heat_run_target[AREA] == 21.0
    coordinator._mode_on_since[AREA] -= 601
    coordinator.hass.states.get = MagicMock(side_effect=make_mock_states_get(temp="23.0", outdoor_temp="5.0"))
    await coordinator._async_update_data()
    assert AREA not in coordinator._heat_run_target
