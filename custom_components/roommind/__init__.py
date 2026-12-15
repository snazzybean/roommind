"""RoomMind – Holistic room climate management for Home Assistant."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from pathlib import Path

import voluptuous as vol
from homeassistant.components.frontend import (
    add_extra_js_url,
    async_register_built_in_panel,
    async_remove_panel,
)
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HomeAssistant, ServiceCall
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN, PLATFORMS, VERSION
from .control.direct_valve import async_release_all_valves, clear_valve_cache
from .coordinator import RoomMindCoordinator
from .deprecation import async_schedule_deprecation_check
from .store import RoomMindStore
from .utils.area_utils import rooms_with_area
from .utils.device_utils import configured_valves
from .websocket_api import async_pause_room, async_register_websocket_commands, async_resume_room

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

CARD_URL = "/roommind/roommind-card.js"

SERVICE_LOG_FUEL = "log_heat_plant_fuel"
SERVICE_CONFIRM_MAINTENANCE = "confirm_heat_plant_maintenance"

_LOG_FUEL_SCHEMA = vol.Schema(
    {
        vol.Optional("plant_id"): cv.string,
        vol.Required("kg"): vol.All(vol.Coerce(float), vol.Range(min=0.1, max=5000.0)),
        vol.Optional("mode", default="refill"): vol.In(["burned", "refill"]),
    }
)

_CONFIRM_MAINTENANCE_SCHEMA = vol.Schema(
    {
        vol.Optional("plant_id"): cv.string,
        vol.Required("action"): vol.In(["refill", "ash_cleaned", "chimney_cleaned"]),
        vol.Optional("kg"): vol.All(vol.Coerce(float), vol.Range(min=0.1, max=5000.0)),
    }
)


def _resolve_plant_id(hass: HomeAssistant, requested_id: str | None) -> str | None:
    """Resolve an explicit plant_id or fall back to the first configured solid-fuel/heat plant."""
    if requested_id:
        return requested_id
    store = hass.data.get(DOMAIN, {}).get("store")
    settings = store.get_settings() if store and hasattr(store, "get_settings") else {}
    plants = settings.get("heat_plants", []) if isinstance(settings, dict) else []
    for p in plants:
        if isinstance(p, dict) and p.get("id") and p.get("fuel_type", "coal") in ("coal", "pellet", "wood"):
            return str(p["id"])
    for p in plants:
        if isinstance(p, dict) and p.get("id"):
            return str(p["id"])
    return None


def _async_register_services(hass: HomeAssistant) -> None:
    """Register RoomMind Home Assistant services for heat plant fuel & maintenance automations."""

    async def _handle_log_fuel(call: ServiceCall) -> None:
        coordinator: RoomMindCoordinator | None = hass.data.get(DOMAIN, {}).get("coordinator")
        store = hass.data.get(DOMAIN, {}).get("store")
        if not coordinator or not store:
            _LOGGER.warning("RoomMind service %s: integration not ready", SERVICE_LOG_FUEL)
            return
        plant_id = _resolve_plant_id(hass, call.data.get("plant_id"))
        if not plant_id:
            _LOGGER.warning("RoomMind service %s: no heat plant configured", SERVICE_LOG_FUEL)
            return
        coordinator._heat_plant_manager.load_configs(store.get_settings().get("heat_plants", []))
        ok = coordinator._heat_plant_manager.log_fuel(
            plant_id, float(call.data["kg"]), mode=str(call.data.get("mode", "refill"))
        )
        if not ok:
            _LOGGER.warning("RoomMind service %s: heat plant '%s' not found", SERVICE_LOG_FUEL, plant_id)
            return
        await store.async_save_settings({"heat_plant_state": coordinator._heat_plant_manager.get_state()})
        await coordinator.async_request_refresh()

    async def _handle_confirm_maintenance(call: ServiceCall) -> None:
        coordinator: RoomMindCoordinator | None = hass.data.get(DOMAIN, {}).get("coordinator")
        store = hass.data.get(DOMAIN, {}).get("store")
        if not coordinator or not store:
            _LOGGER.warning("RoomMind service %s: integration not ready", SERVICE_CONFIRM_MAINTENANCE)
            return
        plant_id = _resolve_plant_id(hass, call.data.get("plant_id"))
        if not plant_id:
            _LOGGER.warning("RoomMind service %s: no heat plant configured", SERVICE_CONFIRM_MAINTENANCE)
            return
        coordinator._heat_plant_manager.load_configs(store.get_settings().get("heat_plants", []))
        ok = coordinator._heat_plant_manager.confirm_maintenance(
            plant_id, str(call.data["action"]), kg=call.data.get("kg")
        )
        if not ok:
            _LOGGER.warning("RoomMind service %s: heat plant '%s' not found", SERVICE_CONFIRM_MAINTENANCE, plant_id)
            return
        await store.async_save_settings({"heat_plant_state": coordinator._heat_plant_manager.get_state()})
        await coordinator.async_request_refresh()

    if not hass.services.has_service(DOMAIN, SERVICE_LOG_FUEL):
        hass.services.async_register(DOMAIN, SERVICE_LOG_FUEL, _handle_log_fuel, schema=_LOG_FUEL_SCHEMA)
    if not hass.services.has_service(DOMAIN, SERVICE_CONFIRM_MAINTENANCE):
        hass.services.async_register(
            DOMAIN,
            SERVICE_CONFIRM_MAINTENANCE,
            _handle_confirm_maintenance,
            schema=_CONFIRM_MAINTENANCE_SCHEMA,
        )


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the RoomMind integration (YAML, runs once)."""
    hass.data.setdefault(DOMAIN, {})
    async_register_websocket_commands(hass)
    _async_register_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up RoomMind from a config entry."""
    # Ensure the store is created and loaded (once across all entries)
    store = hass.data[DOMAIN].get("store")
    if not store:
        await _async_migrate_storage(hass)
        store = RoomMindStore(hass)
        await store.async_load()
        hass.data[DOMAIN]["store"] = store

    clear_valve_cache()  # after an unload, which stopped valve control
    coordinator = RoomMindCoordinator(hass, entry)
    # Before the first refresh: its commands are what later setpoint changes are judged against (#259)
    entry.async_on_unload(coordinator.device_setpoints.async_track(hass))
    await coordinator.async_config_entry_first_refresh()

    hass.data[DOMAIN][entry.entry_id] = coordinator
    hass.data[DOMAIN]["coordinator"] = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(async_track_area_changes(hass))

    # Clean up orphaned entities (e.g. cover entities for rooms without covers)
    coordinator.cleanup_orphaned_entities()
    async_schedule_deprecation_check(hass)

    await _async_register_panel(hass)
    await _async_register_card(hass)
    await _async_check_version_mismatch(hass)

    return True


def async_track_area_changes(hass: HomeAssistant) -> Callable[[], None]:
    """A room rests while its Home Assistant area is deleted and runs again once it is back (#494)."""

    async def _async_area_updated(event: Event[ar.EventAreaRegistryUpdatedData]) -> None:
        area_id = event.data["area_id"]
        if hass.data[DOMAIN]["store"].get_room(area_id) is None:
            return
        if event.data["action"] == "remove":
            _LOGGER.info("Area '%s' was deleted, its room rests until the area is back or it is deleted", area_id)
            await async_pause_room(hass, area_id)
        elif event.data["action"] == "create":
            _LOGGER.info("Area '%s' is back, its room runs again", area_id)
            await async_resume_room(hass, area_id)

    unsub: Callable[[], None] = hass.bus.async_listen(ar.EVENT_AREA_REGISTRY_UPDATED, _async_area_updated)
    return unsub


async def _async_migrate_storage(hass: HomeAssistant) -> None:
    """Migrate storage from old 'roomsense' name if present."""
    storage_dir = Path(hass.config.path(".storage"))
    await hass.async_add_executor_job(_migrate_storage_sync, storage_dir)


def _migrate_storage_sync(storage_dir: Path) -> None:
    """Blocking portion of storage migration — must run in an executor."""
    # Rename main storage file
    old_path = storage_dir / "roomsense"
    new_path = storage_dir / "roommind"
    if old_path.exists() and not new_path.exists():
        old_path.rename(new_path)
        _LOGGER.info("Migrated storage file from 'roomsense' to 'roommind'")
    # Update the internal storage key so HA's Store recognises the data
    if new_path.exists():
        try:
            data = json.loads(new_path.read_text())
            if data.get("key") == "roomsense":
                data["key"] = "roommind"
                new_path.write_text(json.dumps(data, indent=2))
                _LOGGER.info("Migrated storage key from 'roomsense' to 'roommind'")
        except Exception:  # noqa: BLE001
            _LOGGER.warning("Failed to migrate storage key")
    # Migrate history CSV directory
    import shutil

    old_history = storage_dir / "roomsense_history"
    new_history = storage_dir / "roommind_history"
    if old_history.exists():
        if not new_history.exists():
            old_history.rename(new_history)
            _LOGGER.info("Migrated history directory to 'roommind_history'")
        else:
            # Both exist — merge old CSVs into new (append old data before new)
            for old_csv in old_history.iterdir():
                new_csv = new_history / old_csv.name
                if new_csv.exists():
                    old_lines = old_csv.read_text().splitlines()
                    new_lines = new_csv.read_text().splitlines()
                    # old_lines[0] is header, old_lines[1:] is data
                    # new_lines[0] is header, new_lines[1:] is new data
                    merged = old_lines + new_lines[1:]
                    new_csv.write_text("\n".join(merged) + "\n")
                else:
                    old_csv.rename(new_csv)
            shutil.rmtree(old_history)
            _LOGGER.info("Merged old history into 'roommind_history'")


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a RoomMind config entry."""
    unload_ok: bool = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        await _async_release_all_valves(hass)
    if unload_ok:
        coordinator = hass.data[DOMAIN].pop("coordinator", None)
        if coordinator is not None:
            coordinator.cancel_master_delay_timers()
        hass.data[DOMAIN].pop(entry.entry_id)

    # Remove panel if no entries remain
    if not hass.data[DOMAIN]:
        async_remove_panel(hass, "roommind")

    return unload_ok


async def _async_release_all_valves(hass: HomeAssistant) -> None:
    """Hand pinned valves back to their TRVs (#413): without RoomMind nobody would.

    A reload pins them again on the next cycle.
    """
    store = hass.data.get(DOMAIN, {}).get("store")
    await async_release_all_valves(
        hass, configured_valves(rooms_with_area(hass, store.get_rooms())) if store is not None else {}
    )


async def _async_check_version_mismatch(hass: HomeAssistant) -> None:
    """Compare in-memory VERSION (from boot) with manifest.json on disk."""
    manifest_path = Path(__file__).parent / "manifest.json"
    try:
        disk_version: str = await hass.async_add_executor_job(lambda: json.loads(manifest_path.read_text())["version"])
    except Exception:  # noqa: BLE001
        return

    if disk_version != VERSION:
        ir.async_create_issue(
            hass,
            DOMAIN,
            "restart_required",
            is_fixable=True,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="restart_required",
            translation_placeholders={"version": disk_version},
        )
        _LOGGER.warning(
            "RoomMind on disk is %s but running %s – restart required",
            disk_version,
            VERSION,
        )
    else:
        ir.async_delete_issue(hass, DOMAIN, "restart_required")


async def _async_register_card(hass: HomeAssistant) -> None:
    """Load the dashboard card on every frontend page, so it needs no manual resource (#346).

    The version query makes browsers fetch the new card after an update.
    """
    if hass.data[DOMAIN].get("card_registered"):
        return

    card_js = Path(__file__).parent / "frontend" / "roommind-card.js"
    if not card_js.exists():
        _LOGGER.warning("RoomMind card JS not found at %s – dashboard card not available", card_js)
        return

    try:
        await hass.http.async_register_static_paths([StaticPathConfig(CARD_URL, str(card_js), False)])
    except RuntimeError:
        _LOGGER.debug("RoomMind card static path already registered")

    add_extra_js_url(hass, f"{CARD_URL}?v={VERSION}")
    hass.data[DOMAIN]["card_registered"] = True


async def _async_register_panel(hass: HomeAssistant) -> None:
    """Register the RoomMind custom panel in the sidebar.

    The version query makes browsers fetch the new panel after an update instead of a cached one.
    """
    if hass.data[DOMAIN].get("panel_registered"):
        return

    panel_js = Path(__file__).parent / "frontend" / "roommind-panel.js"
    if not panel_js.exists():
        _LOGGER.warning(
            "RoomMind panel JS not found at %s – sidebar panel not registered",
            panel_js,
        )
        return

    try:
        await hass.http.async_register_static_paths(
            [StaticPathConfig("/roommind/roommind-panel.js", str(panel_js), False)]
        )
    except RuntimeError:
        _LOGGER.debug("RoomMind static path already registered")

    try:
        async_register_built_in_panel(
            hass,
            component_name="custom",
            sidebar_title="RoomMind",
            sidebar_icon="mdi:home-thermometer",
            frontend_url_path="roommind",
            require_admin=True,
            config={
                "_panel_custom": {
                    "name": "roommind-panel",
                    "embed_iframe": False,
                    "trust_external": False,
                    "js_url": f"/roommind/roommind-panel.js?v={VERSION}",
                }
            },
        )
    except ValueError:
        _LOGGER.debug("RoomMind panel already registered")

    hass.data[DOMAIN]["panel_registered"] = True
    _LOGGER.info("RoomMind panel registered in sidebar")
