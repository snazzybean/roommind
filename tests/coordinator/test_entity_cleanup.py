"""Tests for orphaned entity cleanup, history management."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from .conftest import (
    _create_coordinator,
)


class TestCoverageGaps:
    """Tests covering uncovered coordinator lines."""

    def test_cleanup_orphaned_entities_removes_orphaned(self, hass, mock_config_entry):
        """cleanup_orphaned_entities removes entities for deleted rooms."""
        from custom_components.roommind.const import DOMAIN

        coordinator = _create_coordinator(hass, mock_config_entry)

        store = MagicMock()
        store.get_rooms.return_value = {"living_room": {"covers": ["cover.x"]}}
        hass.data = {DOMAIN: {"store": store}}

        # Simulate entity registry entries
        entry_valid_temp = MagicMock()
        entry_valid_temp.platform = DOMAIN
        entry_valid_temp.unique_id = f"{DOMAIN}_living_room_target_temp"
        entry_valid_temp.entity_id = "sensor.roommind_living_room_target_temp"

        entry_valid_mode = MagicMock()
        entry_valid_mode.platform = DOMAIN
        entry_valid_mode.unique_id = f"{DOMAIN}_living_room_mode"
        entry_valid_mode.entity_id = "sensor.roommind_living_room_mode"

        entry_valid_cover_auto = MagicMock()
        entry_valid_cover_auto.platform = DOMAIN
        entry_valid_cover_auto.unique_id = f"{DOMAIN}_living_room_cover_auto"
        entry_valid_cover_auto.entity_id = "switch.roommind_living_room_cover_auto"

        entry_valid_cover_paused = MagicMock()
        entry_valid_cover_paused.platform = DOMAIN
        entry_valid_cover_paused.unique_id = f"{DOMAIN}_living_room_cover_paused"
        entry_valid_cover_paused.entity_id = "binary_sensor.roommind_living_room_cover_paused"

        # Orphaned: room no longer exists
        entry_orphaned_room = MagicMock()
        entry_orphaned_room.platform = DOMAIN
        entry_orphaned_room.unique_id = f"{DOMAIN}_deleted_room_target_temp"
        entry_orphaned_room.entity_id = "sensor.roommind_deleted_room_target_temp"

        # Non-roommind entity -- should be ignored
        entry_other = MagicMock()
        entry_other.platform = "other_integration"
        entry_other.unique_id = "other_integration_something"
        entry_other.entity_id = "sensor.other_thing"

        mock_registry = MagicMock()
        # Global entity (not per-room) -- should be kept
        entry_vacation = MagicMock()
        entry_vacation.platform = DOMAIN
        entry_vacation.unique_id = f"{DOMAIN}_vacation"
        entry_vacation.entity_id = "switch.roommind_vacation"

        entry_climate_control = MagicMock()
        entry_climate_control.platform = DOMAIN
        entry_climate_control.unique_id = f"{DOMAIN}_climate_control"
        entry_climate_control.entity_id = "switch.roommind_climate_control"

        entry_learning = MagicMock()
        entry_learning.platform = DOMAIN
        entry_learning.unique_id = f"{DOMAIN}_learning"
        entry_learning.entity_id = "switch.roommind_learning"

        mock_registry.entities.values.return_value = [
            entry_valid_temp,
            entry_valid_mode,
            entry_valid_cover_auto,
            entry_valid_cover_paused,
            entry_orphaned_room,
            entry_other,
            entry_vacation,
            entry_climate_control,
            entry_learning,
        ]

        with patch(
            "homeassistant.helpers.entity_registry.async_get",
            return_value=mock_registry,
        ):
            coordinator.cleanup_orphaned_entities()

        # Only the orphaned entity should be removed (global switches are not orphaned)
        mock_registry.async_remove.assert_called_once_with("sensor.roommind_deleted_room_target_temp")

    def test_cleanup_orphaned_entities_removes_cover_entities_without_covers(self, hass, mock_config_entry):
        """cleanup_orphaned_entities removes cover entities when room has no covers configured."""
        from custom_components.roommind.const import DOMAIN

        coordinator = _create_coordinator(hass, mock_config_entry)

        store = MagicMock()
        # Room exists but has no covers
        store.get_rooms.return_value = {"living_room": {}}
        hass.data = {DOMAIN: {"store": store}}

        entry_cover_auto = MagicMock()
        entry_cover_auto.platform = DOMAIN
        entry_cover_auto.unique_id = f"{DOMAIN}_living_room_cover_auto"
        entry_cover_auto.entity_id = "switch.roommind_living_room_cover_auto"

        entry_cover_paused = MagicMock()
        entry_cover_paused.platform = DOMAIN
        entry_cover_paused.unique_id = f"{DOMAIN}_living_room_cover_paused"
        entry_cover_paused.entity_id = "binary_sensor.roommind_living_room_cover_paused"

        entry_valid = MagicMock()
        entry_valid.platform = DOMAIN
        entry_valid.unique_id = f"{DOMAIN}_living_room_target_temp"
        entry_valid.entity_id = "sensor.roommind_living_room_target_temp"

        mock_registry = MagicMock()
        mock_registry.entities.values.return_value = [
            entry_cover_auto,
            entry_cover_paused,
            entry_valid,
        ]

        with patch(
            "homeassistant.helpers.entity_registry.async_get",
            return_value=mock_registry,
        ):
            coordinator.cleanup_orphaned_entities()

        # Cover entities removed (room has no covers), target_temp kept
        removed_ids = [c.args[0] for c in mock_registry.async_remove.call_args_list]
        assert "switch.roommind_living_room_cover_auto" in removed_ids
        assert "binary_sensor.roommind_living_room_cover_paused" in removed_ids
        assert "sensor.roommind_living_room_target_temp" not in removed_ids

    def test_cleanup_orphaned_entities_no_orphans(self, hass, mock_config_entry):
        """cleanup_orphaned_entities does nothing when all entities are valid."""
        from custom_components.roommind.const import DOMAIN

        coordinator = _create_coordinator(hass, mock_config_entry)

        store = MagicMock()
        store.get_rooms.return_value = {"living_room": {"covers": ["cover.x"]}}
        hass.data = {DOMAIN: {"store": store}}

        entry_valid = MagicMock()
        entry_valid.platform = DOMAIN
        entry_valid.unique_id = f"{DOMAIN}_living_room_target_temp"
        entry_valid.entity_id = "sensor.roommind_living_room_target_temp"

        mock_registry = MagicMock()
        mock_registry.entities.values.return_value = [entry_valid]

        with patch(
            "homeassistant.helpers.entity_registry.async_get",
            return_value=mock_registry,
        ):
            coordinator.cleanup_orphaned_entities()

        mock_registry.async_remove.assert_not_called()

    def test_cleanup_ignores_foreign_platform_with_roommind_prefix(self, hass, mock_config_entry):
        """Entities of other platforms keep their roommind_ unique_id untouched (#433)."""
        from custom_components.roommind.const import DOMAIN

        coordinator = _create_coordinator(hass, mock_config_entry)

        store = MagicMock()
        store.get_rooms.return_value = {"living_room": {}}
        hass.data = {DOMAIN: {"store": store}}

        foreign = MagicMock()
        foreign.platform = "input_boolean"
        foreign.unique_id = f"{DOMAIN}_summer_mode"
        foreign.entity_id = "input_boolean.roommind_summer_mode"

        orphan_no_entry = MagicMock()
        orphan_no_entry.platform = DOMAIN
        orphan_no_entry.config_entry_id = None
        orphan_no_entry.unique_id = f"{DOMAIN}_deleted_room_target_temp"
        orphan_no_entry.entity_id = "sensor.roommind_deleted_room_target_temp"

        mock_registry = MagicMock()
        mock_registry.entities.values.return_value = [foreign, orphan_no_entry]

        with patch(
            "homeassistant.helpers.entity_registry.async_get",
            return_value=mock_registry,
        ):
            coordinator.cleanup_orphaned_entities()

        mock_registry.async_remove.assert_called_once_with("sensor.roommind_deleted_room_target_temp")

    def test_cleanup_orphaned_entities_skips_non_string_unique_id(self, hass, mock_config_entry):
        """cleanup_orphaned_entities skips entities with non-string unique_id (e.g. int)."""
        from custom_components.roommind.const import DOMAIN

        coordinator = _create_coordinator(hass, mock_config_entry)

        store = MagicMock()
        store.get_rooms.return_value = {"living_room": {}}
        hass.data = {DOMAIN: {"store": store}}

        entry_int_uid = MagicMock()
        entry_int_uid.platform = DOMAIN
        entry_int_uid.unique_id = 12345
        entry_int_uid.entity_id = "sensor.some_other_integration"

        entry_none_uid = MagicMock()
        entry_none_uid.platform = DOMAIN
        entry_none_uid.unique_id = None
        entry_none_uid.entity_id = "sensor.no_uid"

        mock_registry = MagicMock()
        mock_registry.entities.values.return_value = [entry_int_uid, entry_none_uid]

        with patch(
            "homeassistant.helpers.entity_registry.async_get",
            return_value=mock_registry,
        ):
            coordinator.cleanup_orphaned_entities()

        mock_registry.async_remove.assert_not_called()

    @pytest.mark.asyncio
    async def test_room_removed_cleans_history_store(self, hass, mock_config_entry):
        """async_room_removed calls history_store.remove_room."""
        coordinator = _create_coordinator(hass, mock_config_entry)
        coordinator.async_request_refresh = AsyncMock()

        mock_history_store = MagicMock()
        mock_history_store.remove_room = MagicMock()
        coordinator._history_store = mock_history_store

        mock_registry = MagicMock()
        mock_registry.entities = MagicMock()
        mock_registry.entities.values.return_value = []
        with patch(
            "homeassistant.helpers.entity_registry.async_get",
            return_value=mock_registry,
        ):
            await coordinator.async_room_removed("test_room")

        mock_history_store.remove_room.assert_called_once_with("test_room")

    @pytest.mark.asyncio
    async def test_a_resting_room_keeps_its_model_and_history(self, hass, mock_config_entry):
        """Its area was deleted (#494): entities go, what it learned stays for the area's return."""
        coordinator = _create_coordinator(hass, mock_config_entry)
        coordinator.async_request_refresh = AsyncMock()
        coordinator._history_store = MagicMock()
        coordinator._model_manager = MagicMock()
        coordinator._entity_areas.add("old_room")

        mock_registry = MagicMock()
        mock_registry.entities.values.return_value = [
            MagicMock(entity_id="climate.roommind_old_room", platform="roommind", unique_id="roommind_old_room_climate")
        ]
        with patch("homeassistant.helpers.entity_registry.async_get", return_value=mock_registry):
            await coordinator.async_room_paused("old_room")

        mock_registry.async_remove.assert_called_once_with("climate.roommind_old_room")
        assert "old_room" not in coordinator._entity_areas
        coordinator._model_manager.remove_room.assert_not_called()
        coordinator._history_store.remove_room.assert_not_called()
        coordinator.async_request_refresh.assert_not_awaited()

    def test_cleanup_keeps_entities_when_area_id_is_prefix_of_another(self, hass, mock_config_entry):
        """A shorter area_id must not claim a longer room's entities (#340).

        Rooms ``bedroom`` and ``bedroom_2_l`` coexist. The entity
        ``roommind_bedroom_2_l_override`` must survive cleanup — previously the
        prefix match against ``bedroom`` deleted it.
        """
        from custom_components.roommind.const import DOMAIN

        coordinator = _create_coordinator(hass, mock_config_entry)

        store = MagicMock()
        store.get_rooms.return_value = {"bedroom": {}, "bedroom_2_l": {}}
        hass.data = {DOMAIN: {"store": store}}

        entries = []
        for area in ("bedroom", "bedroom_2_l"):
            for suffix, domain in (
                ("target_temp", "sensor"),
                ("mode", "sensor"),
                ("override", "climate"),
                ("climate_control", "switch"),
            ):
                e = MagicMock()
                e.platform = DOMAIN
                e.unique_id = f"{DOMAIN}_{area}_{suffix}"
                e.entity_id = f"{domain}.{DOMAIN}_{area}_{suffix}"
                entries.append(e)

        mock_registry = MagicMock()
        mock_registry.entities.values.return_value = entries

        with patch(
            "homeassistant.helpers.entity_registry.async_get",
            return_value=mock_registry,
        ):
            coordinator.cleanup_orphaned_entities()

        # Nothing removed — every entity is owned by an existing room.
        mock_registry.async_remove.assert_not_called()

    @pytest.mark.asyncio
    async def test_room_removed_does_not_remove_prefix_sibling_entities(self, hass, mock_config_entry):
        """Removing ``bedroom`` must not delete ``bedroom_2_l`` entities (#340)."""
        from custom_components.roommind.const import DOMAIN

        coordinator = _create_coordinator(hass, mock_config_entry)
        coordinator.async_request_refresh = AsyncMock()
        coordinator._history_store = None

        entry_bedroom = MagicMock()
        entry_bedroom.platform = DOMAIN
        entry_bedroom.unique_id = f"{DOMAIN}_bedroom_override"
        entry_bedroom.entity_id = "climate.roommind_bedroom_override"

        entry_sibling = MagicMock()
        entry_sibling.platform = DOMAIN
        entry_sibling.unique_id = f"{DOMAIN}_bedroom_2_l_override"
        entry_sibling.entity_id = "climate.roommind_bedroom_2_l_override"

        mock_registry = MagicMock()
        mock_registry.entities.values.return_value = [entry_bedroom, entry_sibling]

        with patch(
            "homeassistant.helpers.entity_registry.async_get",
            return_value=mock_registry,
        ):
            await coordinator.async_room_removed("bedroom")

        removed_ids = [c.args[0] for c in mock_registry.async_remove.call_args_list]
        assert "climate.roommind_bedroom_override" in removed_ids
        assert "climate.roommind_bedroom_2_l_override" not in removed_ids

    @pytest.mark.asyncio
    async def test_room_removed_keeps_foreign_platform_entities(self, hass, mock_config_entry):
        """Removing a room must not delete foreign entities that mimic its unique_id (#433)."""
        from custom_components.roommind.const import DOMAIN

        coordinator = _create_coordinator(hass, mock_config_entry)
        coordinator.async_request_refresh = AsyncMock()
        coordinator._history_store = None

        own = MagicMock()
        own.platform = DOMAIN
        own.unique_id = f"{DOMAIN}_bedroom_override"
        own.entity_id = "climate.roommind_bedroom_override"

        foreign = MagicMock()
        foreign.platform = "input_boolean"
        foreign.unique_id = f"{DOMAIN}_bedroom_override"
        foreign.entity_id = "input_boolean.roommind_bedroom_override"

        mock_registry = MagicMock()
        mock_registry.entities.values.return_value = [own, foreign]

        with patch(
            "homeassistant.helpers.entity_registry.async_get",
            return_value=mock_registry,
        ):
            await coordinator.async_room_removed("bedroom")

        mock_registry.async_remove.assert_called_once_with("climate.roommind_bedroom_override")


class TestRoomClimateEntity:
    """The room climate entity (#238) next to the deprecated per-room entities."""

    @staticmethod
    def _entries(areas):
        from custom_components.roommind.const import DOMAIN

        entries = []
        for area in areas:
            for suffix, domain, object_id in (
                ("climate", "climate", area),
                ("override", "climate", f"{area}_override"),
                ("mode", "sensor", f"{area}_mode"),
            ):
                e = MagicMock()
                e.platform = DOMAIN
                e.unique_id = f"{DOMAIN}_{area}_{suffix}"
                e.entity_id = f"{domain}.{DOMAIN}_{object_id}"
                entries.append(e)
        return entries

    def test_cleanup_keeps_room_climate_next_to_a_room_named_like_an_override(self, hass, mock_config_entry):
        """``climate.roommind_x_override`` of room ``x_override`` and the override of room ``x`` both stay."""
        from custom_components.roommind.const import DOMAIN

        coordinator = _create_coordinator(hass, mock_config_entry)
        store = MagicMock()
        store.get_rooms.return_value = {"x": {}, "x_override": {}}
        hass.data = {DOMAIN: {"store": store}}
        mock_registry = MagicMock()
        mock_registry.entities.values.return_value = self._entries(("x", "x_override"))

        with patch("homeassistant.helpers.entity_registry.async_get", return_value=mock_registry):
            coordinator.cleanup_orphaned_entities()

        mock_registry.async_remove.assert_not_called()

    @pytest.mark.asyncio
    async def test_room_removed_removes_its_room_climate_only(self, hass, mock_config_entry):
        coordinator = _create_coordinator(hass, mock_config_entry)
        coordinator.async_request_refresh = AsyncMock()
        coordinator._history_store = None
        mock_registry = MagicMock()
        mock_registry.entities.values.return_value = self._entries(("x", "x_override"))

        with patch("homeassistant.helpers.entity_registry.async_get", return_value=mock_registry):
            await coordinator.async_room_removed("x")

        removed = sorted(c.args[0] for c in mock_registry.async_remove.call_args_list)
        # climate.roommind_x_override is room x's override, room x_override's entities all stay
        assert removed == ["climate.roommind_x", "climate.roommind_x_override", "sensor.roommind_x_mode"]

    @pytest.mark.asyncio
    async def test_turn_room_off_disables_control_and_queues_switch_off(self, hass, mock_config_entry):
        from custom_components.roommind.const import DOMAIN

        coordinator = _create_coordinator(hass, mock_config_entry)
        coordinator.async_request_refresh = AsyncMock()
        store = MagicMock()
        store.async_update_room = AsyncMock()
        hass.data = {DOMAIN: {"store": store}}

        await coordinator.async_turn_room_off("living_room")

        store.async_update_room.assert_awaited_once_with("living_room", {"climate_control_enabled": False})
        assert coordinator._rooms_to_switch_off == {"living_room"}
        coordinator.async_request_refresh.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_one_time_switch_off_does_not_wait_for_an_earlier_failure(self, hass, mock_config_entry):
        """The room's off goes out once; a refused off before it must not swallow it (#626)."""
        from custom_components.roommind.const import TargetTemps
        from custom_components.roommind.control.mpc_controller import command_backoff

        coordinator = _create_coordinator(hass, mock_config_entry)
        off = {"entity_id": "climate.trv", "hvac_mode": "off"}
        command_backoff.failed("climate.trv", "set_hvac_mode", off, 0.0)
        devices = [{"entity_id": "climate.trv", "type": "trv"}]
        free_at_send = []

        async def _idle(*_a, **_kw):
            free_at_send.append(not command_backoff.waiting("climate.trv", "set_hvac_mode", off, 1.0))
            return False

        with patch("custom_components.roommind.coordinator.async_idle_device", new=AsyncMock(side_effect=_idle)):
            await coordinator._async_switch_devices_off("living_room", devices, TargetTemps(heat=20.0, cool=None))
        assert free_at_send == [True]


def test_cleanup_removes_leftover_residual_heat_switches(hass, mock_config_entry):
    """The per-room residual heat switch is gone: entities a pre-release build created are orphaned."""
    from custom_components.roommind.const import DOMAIN

    coordinator = _create_coordinator(hass, mock_config_entry)
    store = MagicMock()
    store.get_rooms.return_value = {
        "living_room": {"heating_system_type": "radiator"},
        "bathroom": {"heating_system_type": "underfloor"},
    }
    hass.data = {DOMAIN: {"store": store}}

    entries = []
    for area in ("living_room", "bathroom"):
        e = MagicMock()
        e.platform = DOMAIN
        e.unique_id = f"{DOMAIN}_{area}_residual_heat"
        e.entity_id = f"switch.roommind_{area}_residual_heat"
        entries.append(e)
    mock_registry = MagicMock()
    mock_registry.entities.values.return_value = entries

    with patch("homeassistant.helpers.entity_registry.async_get", return_value=mock_registry):
        coordinator.cleanup_orphaned_entities()

    removed_ids = [c.args[0] for c in mock_registry.async_remove.call_args_list]
    assert removed_ids == ["switch.roommind_living_room_residual_heat", "switch.roommind_bathroom_residual_heat"]
