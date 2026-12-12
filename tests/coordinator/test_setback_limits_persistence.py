"""Coordinator persistence of the setback values devices take (#619)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.roommind.control.mpc_controller import setback_limits

from .conftest import SAMPLE_ROOM, _create_coordinator, _make_store_mock, make_mock_states_get

AC = "climate.living_room"


def _room() -> dict:
    return {
        **SAMPLE_ROOM,
        "climate_mode": "heat_only",
        "devices": [
            {"entity_id": AC, "type": "ac", "role": "auto", "heating_system_type": "", "idle_action": "setback"}
        ],
        "thermostats": [],
        "acs": [AC],
        "heating_system_type": "",
    }


def _setup(hass, mock_config_entry, settings):
    room = _room()
    store = _make_store_mock({room["area_id"]: room}, settings=settings)
    hass.data = {"roommind": {"store": store}}
    hass.states.get = MagicMock(
        side_effect=make_mock_states_get(
            temp="21.0",
            outdoor_temp="5.0",
            extra={AC: ("heat", {"temperature": 29.0, "hvac_modes": ["off", "heat"], "min_temp": 16.0})},
        )
    )
    hass.services.async_call = AsyncMock()
    hass.config.units.temperature_unit = "°C"
    return store, _create_coordinator(hass, mock_config_entry)


@pytest.mark.asyncio
async def test_limits_are_loaded_pruned_and_saved_when_learned(hass, mock_config_entry):
    store, coordinator = _setup(
        hass,
        mock_config_entry,
        {"setback_limits": {AC: {"heat": 17.0, "unit": "°C"}, "climate.gone": {"heat": 18.0, "unit": "°C"}}},
    )
    await coordinator._async_update_data()
    assert setback_limits.get_state() == {AC: {"heat": 17.0, "unit": "°C"}}
    saved = [c.args[0] for c in store.async_save_settings.call_args_list if "setback_limits" in c.args[0]]
    assert saved[-1] == {"setback_limits": {AC: {"heat": 17.0, "unit": "°C"}}}
    assert not setback_limits.dirty

    store.async_save_settings.reset_mock()
    await coordinator._async_update_data()
    assert not [c for c in store.async_save_settings.call_args_list if "setback_limits" in c.args[0]]


@pytest.mark.asyncio
async def test_limits_learned_in_another_unit_are_dropped(hass, mock_config_entry):
    _, coordinator = _setup(hass, mock_config_entry, {"setback_limits": {AC: {"heat": 63.0, "unit": "°F"}}})
    await coordinator._async_update_data()
    assert setback_limits.get_state() == {}
