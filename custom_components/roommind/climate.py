"""Climate platform for RoomMind."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, cast

import voluptuous as vol
from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    ATTR_TARGET_TEMP_HIGH,
    ATTR_TARGET_TEMP_LOW,
    PRESET_COMFORT,
    PRESET_ECO,
    PRESET_NONE,
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, PRECISION_TENTHS, UnitOfTemperature
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_platform
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.temperature import display_temp
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import TemperatureConverter

from .const import (
    CLIMATE_MODE_AUTO,
    CLIMATE_MODE_COOL_ONLY,
    CLIMATE_MODE_HEAT_ONLY,
    DEFAULT_COMFORT_COOL,
    DEFAULT_COMFORT_HEAT,
    DEFAULT_OUTDOOR_HEATING_MAX,
    DOMAIN,
    HEAT_SOURCE_MODE_AC,
    HEAT_SOURCE_MODE_AUTO,
    HEAT_SOURCE_MODES,
    MAX_TARGET_TEMP,
    MIN_TARGET_TEMP,
    MODE_COOLING,
    MODE_HEATING,
    OVERRIDE_BOOST,
    OVERRIDE_CUSTOM,
    OVERRIDE_ECO,
    OVERRIDE_OFF,
    OVERRIDE_TURN_ON_REFRESH_DELAY_S,
    is_heat_source_override_active,
    is_override_active,
    is_override_off,
)
from .control.mpc_controller import check_acs_can_heat
from .coordinator import RoomMindCoordinator, _get_area_name
from .deprecation import warn_deprecated_use
from .utils.area_utils import assign_area_once, rooms_with_area
from .utils.device_utils import get_ac_eids, get_trv_eids
from .utils.schedule_utils import (
    band_in_force,
    heat_source_override_hold_until,
    heat_source_override_until_for_room,
    mask_override_band,
    override_hold_until,
    override_preset_band,
    override_until_for_room,
    without_temporary_shifts,
)

_CLIMATE_MODE_TO_HVAC = {
    CLIMATE_MODE_AUTO: HVACMode.HEAT_COOL,
    CLIMATE_MODE_HEAT_ONLY: HVACMode.HEAT,
    CLIMATE_MODE_COOL_ONLY: HVACMode.COOL,
}
_HVAC_TO_CLIMATE_MODE = {hvac: mode for mode, hvac in _CLIMATE_MODE_TO_HVAC.items()}
# A held temperature from the slider, a display or a voice assistant
PRESET_MANUAL = "manual"
_OVERRIDE_TO_PRESET: dict[str, str] = {
    OVERRIDE_BOOST: PRESET_COMFORT,
    OVERRIDE_ECO: PRESET_ECO,
    OVERRIDE_CUSTOM: PRESET_MANUAL,
    OVERRIDE_OFF: PRESET_MANUAL,
}
_PRESET_TO_OVERRIDE: dict[str, str] = {PRESET_COMFORT: OVERRIDE_BOOST, PRESET_ECO: OVERRIDE_ECO}

# Action for automations: an override on the room climate entity with a chosen end
SERVICE_SET_OVERRIDE = "set_override"
ATTR_PRESET = "preset"
ATTR_DURATION = "duration"
ATTR_UNTIL = "until"
ATTR_UNTIL_NEXT_CHANGE = "until_next_change"
SET_OVERRIDE_SCHEMA: dict[Any, Any] = {
    vol.Optional(ATTR_PRESET): vol.In([PRESET_COMFORT, PRESET_ECO]),
    vol.Optional(ATTR_TEMPERATURE): vol.Coerce(float),
    vol.Optional(ATTR_TARGET_TEMP_LOW): vol.Coerce(float),
    vol.Optional(ATTR_TARGET_TEMP_HIGH): vol.Coerce(float),
    vol.Exclusive(ATTR_DURATION, "override_end"): cv.positive_time_period,
    vol.Exclusive(ATTR_UNTIL, "override_end"): cv.datetime,
    # Not exclusive: the action UI may send it as false next to a duration or a time
    vol.Optional(ATTR_UNTIL_NEXT_CHANGE): cv.boolean,
}

SERVICE_SET_HEAT_SOURCE_OVERRIDE = "set_heat_source_override"
SERVICE_CLEAR_HEAT_SOURCE_OVERRIDE = "clear_heat_source_override"
ATTR_SOURCE = "source"
ATTR_PERMANENT = "permanent"
SET_HEAT_SOURCE_OVERRIDE_SCHEMA: dict[Any, Any] = {
    vol.Required(ATTR_SOURCE): vol.In(HEAT_SOURCE_MODES),
    vol.Exclusive(ATTR_DURATION, "source_override_end"): cv.positive_time_period,
    vol.Exclusive(ATTR_UNTIL, "source_override_end"): cv.datetime,
    vol.Optional(ATTR_UNTIL_NEXT_CHANGE): cv.boolean,
    vol.Optional(ATTR_PERMANENT): cv.boolean,
}


def _create_room_climates(
    coordinator: RoomMindCoordinator,
    area_id: str,
) -> list[ClimateEntity]:
    """Create climate entities for a room."""
    return [RoomMindOverrideClimate(coordinator, area_id), RoomMindRoomClimate(coordinator, area_id)]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up RoomMind climate entities from a config entry."""
    coordinator: RoomMindCoordinator = hass.data[DOMAIN][entry.entry_id]
    store = hass.data[DOMAIN]["store"]
    coordinator.async_add_climate_entities = async_add_entities
    rooms = rooms_with_area(hass, store.get_rooms())
    entities: list[ClimateEntity] = []
    for area_id in rooms:
        entities.extend(_create_room_climates(coordinator, area_id))
        coordinator._climate_entity_areas.add(area_id)
    if entities:
        async_add_entities(entities)

    platform = entity_platform.async_get_current_platform()
    platform.async_register_entity_service(SERVICE_SET_OVERRIDE, SET_OVERRIDE_SCHEMA, _async_handle_set_override)
    platform.async_register_entity_service(
        SERVICE_SET_HEAT_SOURCE_OVERRIDE,
        SET_HEAT_SOURCE_OVERRIDE_SCHEMA,
        _async_handle_set_heat_source_override,
    )
    platform.async_register_entity_service(
        SERVICE_CLEAR_HEAT_SOURCE_OVERRIDE,
        {},
        _async_handle_clear_heat_source_override,
    )


async def _async_handle_set_override(entity: ClimateEntity, call: ServiceCall) -> None:
    """Route roommind.set_override to the room climate entity, the old override entity has no such action."""
    if not isinstance(entity, RoomMindRoomClimate):
        raise ServiceValidationError(f"{entity.entity_id} does not support roommind.{SERVICE_SET_OVERRIDE}")
    await entity.async_set_override_with_end(dict(call.data))


async def _async_handle_set_heat_source_override(entity: ClimateEntity, call: ServiceCall) -> None:
    """Route the independent source override to a room climate entity."""
    if not isinstance(entity, RoomMindRoomClimate):
        raise ServiceValidationError(f"{entity.entity_id} does not support roommind.{SERVICE_SET_HEAT_SOURCE_OVERRIDE}")
    await entity.async_set_heat_source_override_with_end(dict(call.data))


async def _async_handle_clear_heat_source_override(entity: ClimateEntity, call: ServiceCall) -> None:
    """Restore the source schedule through the room climate entity."""
    if not isinstance(entity, RoomMindRoomClimate):
        raise ServiceValidationError(
            f"{entity.entity_id} does not support roommind.{SERVICE_CLEAR_HEAT_SOURCE_OVERRIDE}"
        )
    await entity.async_clear_heat_source_override()


def _current_band(coordinator: RoomMindCoordinator, area_id: str, room: dict) -> tuple[float | None, float | None]:
    """Return the (heat, cool) band currently in force for this room."""
    live = ((coordinator.data or {}).get("rooms") or {}).get(area_id) or {}
    return band_in_force(room, live)


def _band_from_temperature_call(
    kwargs: dict[str, Any],
    climate_mode: str,
    current_band: Callable[[], tuple[float | None, float | None]],
    room: dict,
) -> tuple[float | None, float | None] | None:
    """Turn the arguments of a set_temperature call into an override band, None without targets."""
    low = kwargs.get(ATTR_TARGET_TEMP_LOW)
    high = kwargs.get(ATTR_TARGET_TEMP_HIGH)
    single = kwargs.get(ATTR_TEMPERATURE)
    if low is not None or high is not None:
        # A half-specified range keeps the other side of what is already in
        # force instead of dropping it, so a follow-up call cannot open a
        # one-sided band in between (#447).
        cur_heat, cur_cool = current_band()
        heat = low if low is not None else cur_heat
        cool = high if high is not None else cur_cool
        if (low is None) != (high is None) and heat is not None and cool is not None and cool < heat:
            if high is None:
                cool = heat
            else:
                heat = cool
        return heat, cool
    if single is None:
        return None
    if climate_mode == "cool_only":
        return None, single
    if climate_mode == "heat_only":
        return single, None
    # Auto: a bare `temperature` (legacy/external automation) must NOT
    # collapse to a single point (that is the cycling bug). Derive a
    # dead-band identically to the store migration.
    return single, max(single, room.get("comfort_cool", DEFAULT_COMFORT_COOL))


def _fill_auto_band(heat: float | None, cool: float | None, room: dict) -> tuple[float | None, float | None]:
    """Give a one-sided band its missing side, the way a bare temperature widens in auto."""
    if heat is not None and cool is None:
        cool = max(heat, room.get("comfort_cool", DEFAULT_COMFORT_COOL))
    elif cool is not None and heat is None:
        heat = min(cool, room.get("comfort_heat", room.get("comfort_temp", DEFAULT_COMFORT_HEAT)))
    return heat, cool


class _RoomPerWrite:
    """One room copy per state write: the properties read the room a dozen times, each a deep copy."""

    _room_snapshot: dict | None = None
    _in_write = False
    _load_room: Callable[[], dict | None]  # the subclass's read from the store

    @callback
    def async_write_ha_state(self) -> None:
        self._room_snapshot = self._load_room()
        self._in_write = True
        try:
            super().async_write_ha_state()  # type: ignore[misc]
        finally:
            self._in_write = False
            self._room_snapshot = None

    def _stored_room(self) -> dict | None:
        """The room as the store has it now; during a state write the copy taken for it."""
        return self._room_snapshot if self._in_write else self._load_room()


class RoomMindOverrideClimate(_RoomPerWrite, CoordinatorEntity, ClimateEntity):
    """Climate entity for room override control."""

    _attr_has_entity_name = True
    # Deprecated (#238): only rooms set up before 2.0 keep it enabled; HA applies this to new registry entries only
    _attr_entity_registry_enabled_default = False
    _attr_icon = "mdi:thermometer-alert"
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_target_temperature_step = 0.5
    _attr_min_temp = MIN_TARGET_TEMP
    _attr_max_temp = MAX_TARGET_TEMP

    def __init__(self, coordinator: RoomMindCoordinator, area_id: str) -> None:
        super().__init__(coordinator)
        self._area_id = area_id
        self._attr_unique_id = f"{DOMAIN}_{area_id}_override"
        self._attr_name = f"{area_id} Override"
        self.entity_id = f"climate.{DOMAIN}_{area_id}_override"
        self._cancel_deferred_refresh: Callable[[], None] | None = None

    async def async_will_remove_from_hass(self) -> None:
        self._drop_deferred_refresh()
        await super().async_will_remove_from_hass()

    def _drop_deferred_refresh(self) -> None:
        if self._cancel_deferred_refresh is not None:
            self._cancel_deferred_refresh()
            self._cancel_deferred_refresh = None

    async def _refresh_after_deferral(self, _now: Any) -> None:
        self._cancel_deferred_refresh = None
        self.coordinator.clear_override_seed(self._area_id)
        await self.coordinator.async_request_refresh()

    async def _request_refresh(self) -> None:
        """Refresh now; the stored override holds the caller's values, not a seed."""
        self._drop_deferred_refresh()
        self.coordinator.clear_override_seed(self._area_id)
        await self.coordinator.async_request_refresh()

    def _load_room(self) -> dict | None:
        store = self.coordinator.hass.data[DOMAIN]["store"]
        room: dict | None = store.get_room(self._area_id)
        return room

    def _room(self) -> dict | None:
        return self._stored_room()

    def _climate_mode(self) -> str:
        room = self._room()
        return room.get("climate_mode", "auto") if room else "auto"

    def _is_override_active(self) -> bool:
        room = self._room()
        if room is None:
            return False
        return is_override_active(room)

    def _current_band(self) -> tuple[float | None, float | None]:
        return _current_band(self.coordinator, self._area_id, self._room() or {})

    @property
    def supported_features(self) -> ClimateEntityFeature:
        base = ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF | ClimateEntityFeature.TARGET_TEMPERATURE
        if self._climate_mode() == "auto":
            # A single temperature stays accepted in auto and widens to a band (#471)
            return base | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
        return base

    @property
    def hvac_modes(self) -> list[HVACMode]:
        mode = self._climate_mode()
        if mode == "auto":
            return [HVACMode.OFF, HVACMode.HEAT_COOL]
        if mode == "cool_only":
            return [HVACMode.OFF, HVACMode.COOL]
        return [HVACMode.OFF, HVACMode.HEAT]

    @property
    def hvac_mode(self) -> HVACMode:
        if not self._is_override_active() or is_override_off(self._room() or {}):
            return HVACMode.OFF
        mode = self._climate_mode()
        if mode == "auto":
            return HVACMode.HEAT_COOL
        if mode == "cool_only":
            return HVACMode.COOL
        return HVACMode.HEAT

    @property
    def native_target_temperature(self) -> float | None:
        mode = self._climate_mode()
        if mode == "auto" or not self._is_override_active():
            # None keeps the dual slider in the HA thermostat card
            return None
        room = self._room() or {}
        if mode == "cool_only":
            val = room.get("override_cool")
        else:
            val = room.get("override_heat")
        return float(val) if isinstance(val, (int, float)) else None

    @property
    def native_target_temperature_low(self) -> float | None:
        if not self._is_override_active():
            return None
        val = (self._room() or {}).get("override_heat")
        return float(val) if isinstance(val, (int, float)) else None

    @property
    def native_target_temperature_high(self) -> float | None:
        if not self._is_override_active():
            return None
        val = (self._room() or {}).get("override_cool")
        return float(val) if isinstance(val, (int, float)) else None

    @property
    def native_current_temperature(self) -> float | None:
        """Return the room's current temperature from coordinator data."""
        data = self.coordinator.data
        if not data:
            return None
        room_data = data.get("rooms", {}).get(self._area_id)
        if not room_data:
            return None
        val = room_data.get("current_temp")
        return float(val) if isinstance(val, (int, float)) else None

    # HA before 2026.11 reads the old names; a class providing both makes newer HA use native_*
    current_temperature = native_current_temperature
    target_temperature = native_target_temperature
    target_temperature_low = native_target_temperature_low
    target_temperature_high = native_target_temperature_high

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set override targets from range or single temperature."""
        warn_deprecated_use(self.entity_id, self._area_id)
        store = self.coordinator.hass.data[DOMAIN]["store"]
        band = _band_from_temperature_call(kwargs, self._climate_mode(), self._current_band, self._room() or {})
        if band is None:
            return
        heat, cool = band
        await store.async_update_room(
            self._area_id,
            {
                "override_heat": heat,
                "override_cool": cool,
                "override_until": None,
                "override_type": OVERRIDE_CUSTOM,
            },
        )
        await self._request_refresh()

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set HVAC mode: OFF clears override, any other mode activates it."""
        warn_deprecated_use(self.entity_id, self._area_id)
        store = self.coordinator.hass.data[DOMAIN]["store"]
        if hvac_mode == HVACMode.OFF:
            await store.async_update_room(
                self._area_id,
                {
                    "override_heat": None,
                    "override_cool": None,
                    "override_until": None,
                    "override_type": None,
                },
            )
        elif not self._is_override_active() or is_override_off(self._room() or {}):
            heat, cool = mask_override_band(*self._current_band(), self._climate_mode())
            # Marked before the write so a coordinator tick can never see the seed unflagged.
            self.coordinator.note_override_seed(self._area_id)
            await store.async_update_room(
                self._area_id,
                {
                    "override_heat": heat,
                    "override_cool": cool,
                    "override_until": None,
                    "override_type": OVERRIDE_CUSTOM,
                },
            )
            # The seed only exists so the entity reads as on. Callers switch it on and
            # then send the real targets; evaluating the seed in between can start
            # the AC against the outdoor gate, which an override lifts (#447). The
            # follow-up set_temperature refreshes right away; a bare turn_on still
            # gets its refresh after the grace period.
            self.async_write_ha_state()
            self._drop_deferred_refresh()
            self._cancel_deferred_refresh = async_call_later(
                self.coordinator.hass, OVERRIDE_TURN_ON_REFRESH_DELAY_S, self._refresh_after_deferral
            )
            return
        elif self.coordinator.is_override_seed_pending(self._area_id):
            # A repeated turn_on on the fresh seed must not lift the masking early (#447);
            # the running timer refreshes once the grace period ends.
            return
        await self._request_refresh()


class RoomMindRoomClimate(_RoomPerWrite, CoordinatorEntity, ClimateEntity):
    """The room as one thermostat: mode, presets, target band and what RoomMind is doing (#238).

    Changing the target or picking a preset sets an override that holds for the room's
    override duration: by default until the active schedule's next change, like a
    thermostat's temporary hold.
    """

    _attr_has_entity_name = True
    _attr_icon = "mdi:home-thermometer"
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_target_temperature_step = 0.5
    _attr_min_temp = MIN_TARGET_TEMP
    _attr_max_temp = MAX_TARGET_TEMP
    _attr_translation_key = "room"
    _attr_preset_modes = [PRESET_NONE, PRESET_COMFORT, PRESET_ECO, PRESET_MANUAL]

    def __init__(self, coordinator: RoomMindCoordinator, area_id: str) -> None:
        super().__init__(coordinator)
        self._area_id = area_id
        self._attr_unique_id = f"{DOMAIN}_{area_id}_climate"
        self.entity_id = f"climate.{DOMAIN}_{area_id}"

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._assign_area_once()

    @callback
    def _assign_area_once(self) -> None:
        assign_area_once(self.hass, self.entity_id, self._area_id, DOMAIN)

    def _store(self) -> Any:
        return self.coordinator.hass.data[DOMAIN]["store"]

    def _load_room(self) -> dict | None:
        room: dict | None = self._store().get_room(self._area_id)
        return room

    def _room(self) -> dict:
        return self._stored_room() or {}

    def _live(self) -> dict:
        live: dict = ((self.coordinator.data or {}).get("rooms") or {}).get(self._area_id) or {}
        return live

    def _climate_mode(self) -> str:
        mode: str = self._room().get("climate_mode", CLIMATE_MODE_AUTO)
        return mode

    def _override_in_force(self) -> bool:
        return is_override_active(self._room()) and not self._live().get("override_suppressed", False)

    @property
    def name(self) -> str:
        return self._room().get("display_name") or _get_area_name(self.coordinator.hass, self._area_id)

    @property
    def supported_features(self) -> ClimateEntityFeature:
        if self._room().get("is_outdoor", False):
            return ClimateEntityFeature(0)
        base = (
            ClimateEntityFeature.TURN_ON
            | ClimateEntityFeature.TURN_OFF
            | ClimateEntityFeature.PRESET_MODE
            | ClimateEntityFeature.TARGET_TEMPERATURE
        )
        if self._climate_mode() == CLIMATE_MODE_AUTO:
            # A single temperature stays accepted in auto (Assist only matches that feature) and widens to a band
            return base | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
        return base

    @property
    def hvac_modes(self) -> list[HVACMode]:
        room = self._room()
        if room.get("is_outdoor", False):
            return [HVACMode.OFF]
        devices = room.get("devices", [])
        can_cool = bool(get_ac_eids(devices))
        can_heat = bool(get_trv_eids(devices)) or (
            can_cool
            and check_acs_can_heat(
                self.coordinator.hass,
                room,
                outdoor_heating_max=self._store()
                .get_settings()
                .get("outdoor_heating_max", DEFAULT_OUTDOOR_HEATING_MAX),
            )
        )
        current = _CLIMATE_MODE_TO_HVAC.get(self._climate_mode(), HVACMode.HEAT_COOL)
        modes = [HVACMode.OFF]
        for hvac, available in (
            (HVACMode.HEAT, can_heat),
            (HVACMode.COOL, can_cool),
            (HVACMode.HEAT_COOL, can_heat and can_cool),
        ):
            if available or hvac == current:
                modes.append(hvac)
        return modes

    @property
    def hvac_mode(self) -> HVACMode:
        room = self._room()
        if room.get("is_outdoor", False) or not room.get("climate_control_enabled", True):
            return HVACMode.OFF
        if self._override_in_force() and is_override_off(room):
            return HVACMode.OFF
        return _CLIMATE_MODE_TO_HVAC.get(self._climate_mode(), HVACMode.HEAT_COOL)

    @property
    def hvac_action(self) -> HVACAction | None:
        if self.hvac_mode == HVACMode.OFF:
            return HVACAction.OFF
        if not self._store().get_settings().get("climate_control_active", True):
            return HVACAction.OFF
        live = self._live()
        if not live:
            return None
        if live.get("force_off"):
            return HVACAction.OFF
        mode = live.get("mode")
        if mode == MODE_HEATING:
            return HVACAction.HEATING
        if mode == MODE_COOLING:
            return HVACAction.COOLING
        return HVACAction.IDLE

    @property
    def native_current_temperature(self) -> float | None:
        val = self._live().get("current_temp")
        return float(val) if isinstance(val, (int, float)) else None

    @property
    def current_humidity(self) -> float | None:
        val = self._live().get("current_humidity")
        return float(val) if isinstance(val, (int, float)) else None

    def _band(self) -> tuple[float | None, float | None]:
        """The band the room is held at, without mold prevention and price shift (not the user's band)."""
        room = self._room()
        if self._override_in_force():
            heat, cool = room.get("override_heat"), room.get("override_cool")
        else:
            live = self._live()
            heat, cool = without_temporary_shifts(live.get("heat_target"), live.get("cool_target"), live)
        if self._climate_mode() == CLIMATE_MODE_AUTO:
            # The dual slider sends both sides, HA rejects a call with only one of them
            return _fill_auto_band(heat, cool, room)
        return heat, cool

    @property
    def native_target_temperature(self) -> float | None:
        mode = self._climate_mode()
        if mode == CLIMATE_MODE_AUTO:
            # None keeps the dual slider in the HA thermostat card
            return None
        heat, cool = self._band()
        val = cool if mode == CLIMATE_MODE_COOL_ONLY else heat
        return float(val) if isinstance(val, (int, float)) else None

    @property
    def native_target_temperature_low(self) -> float | None:
        heat, _ = self._band()
        return float(heat) if isinstance(heat, (int, float)) else None

    @property
    def native_target_temperature_high(self) -> float | None:
        _, cool = self._band()
        return float(cool) if isinstance(cool, (int, float)) else None

    # HA before 2026.11 reads the old names; a class providing both makes newer HA use native_*
    current_temperature = native_current_temperature
    target_temperature = native_target_temperature
    target_temperature_low = native_target_temperature_low
    target_temperature_high = native_target_temperature_high

    @property
    def preset_mode(self) -> str | None:
        if not self._override_in_force():
            return str(PRESET_NONE)
        return _OVERRIDE_TO_PRESET.get(self._room().get("override_type") or "")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        room = self._room()
        live = self._live()
        until = room.get("override_until") if self._override_in_force() else None
        source_override_active = is_heat_source_override_active(room)
        source_until = room.get("heat_source_override_until") if source_override_active else None
        vacation_until = self._store().get_settings().get("vacation_until")
        return {
            "override_until": dt_util.utc_from_timestamp(until).isoformat() if until else None,
            "heat_source_mode": live.get("heat_source_mode", "auto"),
            "heat_source_mode_origin": live.get("heat_source_mode_origin", "default"),
            "heat_source_override": room.get("heat_source_override") if source_override_active else None,
            "heat_source_override_until": (
                dt_util.utc_from_timestamp(source_until).isoformat() if source_until else None
            ),
            "heat_source_waiting": bool(live.get("heat_source_waiting", False)),
            "heat_source_configuration_warning": live.get("heat_source_configuration_warning", ""),
            "window_open": bool(live.get("window_open", False)),
            "presence_away": bool(live.get("presence_away", False)),
            "occupancy_vacant": bool(live.get("occupancy_vacant", False)),
            "vacation": vacation_until is not None and time.time() < vacation_until,
            # cheap / normal / expensive, None without a price source
            "price_level": live.get("price_level"),
        }

    async def _async_set_override(
        self, heat: float | None, cool: float | None, override_type: str, end: dict | None = None
    ) -> None:
        """Store the override; *end* sets override_until, default the room's override duration."""
        heat, cool = mask_override_band(heat, cool, self._climate_mode())
        if end is None:
            end = {"override_until": override_until_for_room(self.coordinator.hass, self._room())}
        await self._store().async_update_room(
            self._area_id,
            {"override_heat": heat, "override_cool": cool, "override_type": override_type, **end},
        )
        self.coordinator.clear_override_seed(self._area_id)
        self.async_write_ha_state()
        await self.coordinator.async_request_refresh()

    def _already_in_force(self, kwargs: dict[str, Any]) -> bool:
        """True when every given target equals the band that applies now.

        A wall display mirrored from this entity echoes that band back. Without an
        override it must not become one (an override outranks presence and vacation),
        with one it must keep the override's preset and end time.
        """
        heat, cool = self._band()
        single_side = cool if self._climate_mode() == CLIMATE_MODE_COOL_ONLY else heat
        pairs = [
            (kwargs.get(ATTR_TARGET_TEMP_LOW), heat),
            (kwargs.get(ATTR_TARGET_TEMP_HIGH), cool),
            (kwargs.get(ATTR_TEMPERATURE), single_side),
        ]
        given = [(want, have) for want, have in pairs if want is not None]
        known = [(want, have) for want, have in given if have is not None]
        if not given or len(known) < len(given):
            return False
        unit, precision = UnitOfTemperature.CELSIUS, self.precision
        if unit == self.hass.config.units.temperature_unit:
            return all(abs(want - have) < self._attr_target_temperature_step / 2 for want, have in known)
        # Compared as shown: a °F display rounds to whole degrees, its echo is up to 0.28 K off
        tolerance = max(self._attr_target_temperature_step, precision) / 2

        def shown(value: float, digits: float) -> float:
            return cast(float, display_temp(self.hass, value, unit, digits))

        return all(abs(shown(want, PRECISION_TENTHS) - shown(have, precision)) < tolerance for want, have in known)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Hold the given target for the room's override duration."""
        hvac_mode = kwargs.pop(ATTR_HVAC_MODE, None)
        if hvac_mode is not None:
            # HA passes it through unchecked here, unlike the set_hvac_mode service
            if hvac_mode not in self.hvac_modes:
                raise ServiceValidationError(f"{self.entity_id} does not support hvac_mode {hvac_mode}")
            await self.async_set_hvac_mode(hvac_mode)
        if self._already_in_force(kwargs):
            return
        room = self._room()
        band = _band_from_temperature_call(
            kwargs, self._climate_mode(), lambda: _current_band(self.coordinator, self._area_id, room), room
        )
        if band is not None:
            await self._async_set_override(*band, OVERRIDE_CUSTOM)

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Comfort/eco hold for the override duration, manual holds the band in force, none returns to the schedule."""
        if preset_mode == PRESET_MANUAL:
            heat, cool = self._band()
            if self.preset_mode != PRESET_MANUAL and (heat is not None or cool is not None):
                await self._async_set_override(heat, cool, OVERRIDE_CUSTOM)
            return
        override_type = _PRESET_TO_OVERRIDE.get(preset_mode)
        if override_type is not None:
            await self._async_set_override(*override_preset_band(self._room(), override_type), override_type)
            return
        await self._store().async_update_room(
            self._area_id,
            {"override_heat": None, "override_cool": None, "override_until": None, "override_type": None},
        )
        self.coordinator.clear_override_seed(self._area_id)
        self.async_write_ha_state()
        await self.coordinator.async_request_refresh()

    def _override_end_from_call(self, data: dict[str, Any]) -> dict | None:
        """Turn the end of a set_override call into store fields, None = the room's default end."""
        if data.get(ATTR_UNTIL_NEXT_CHANGE):
            if data.get(ATTR_DURATION) is not None or data.get(ATTR_UNTIL) is not None:
                raise ServiceValidationError("set only one of duration, until and until_next_change")
            return {"override_until": override_hold_until(self.coordinator.hass, self._room())}
        duration: timedelta | None = data.get(ATTR_DURATION)
        if duration is not None:
            if duration.total_seconds() <= 0:
                raise ServiceValidationError("duration must be longer than zero")
            return {"override_until": time.time() + duration.total_seconds()}
        until: datetime | None = data.get(ATTR_UNTIL)
        if until is not None:
            if until.tzinfo is None:
                until = until.replace(tzinfo=dt_util.get_default_time_zone())
            ts = until.timestamp()
            if ts <= time.time():
                raise ServiceValidationError("until must lie in the future")
            return {"override_until": ts}
        return None

    async def async_set_override_with_end(self, data: dict[str, Any]) -> None:
        """Set an override from an automation with its own end (roommind.set_override).

        Targets come from a preset, from temperatures like set_temperature, or, with
        neither, the band in force is held (an active override keeps its type), so a
        call with only an end extends or shortens what is running. The end is a
        duration, a point in time or the next schedule change; without one the room's
        override duration applies.
        """
        room = self._room()
        if room.get("is_outdoor", False):
            raise ServiceValidationError(f"{self.entity_id} is an outdoor room without control")
        preset = data.get(ATTR_PRESET)
        # Given in the HA unit system like climate.set_temperature, stored in °C
        ha_unit = self.coordinator.hass.config.units.temperature_unit
        temps = {
            k: TemperatureConverter.convert(data[k], ha_unit, UnitOfTemperature.CELSIUS)
            for k in (ATTR_TEMPERATURE, ATTR_TARGET_TEMP_LOW, ATTR_TARGET_TEMP_HIGH)
            if k in data
        }
        if preset is not None and temps:
            raise ServiceValidationError("set either a preset or temperatures, not both")
        for value in temps.values():
            if not MIN_TARGET_TEMP <= value <= MAX_TARGET_TEMP:
                raise ServiceValidationError(
                    f"temperatures must lie between {MIN_TARGET_TEMP} and {MAX_TARGET_TEMP} °C, got {value:.1f} °C"
                )
        end = self._override_end_from_call(data)
        heat: float | None
        cool: float | None
        if preset is not None:
            override_type = _PRESET_TO_OVERRIDE[preset]
            heat, cool = override_preset_band(room, override_type)
        elif temps:
            band = _band_from_temperature_call(
                temps, self._climate_mode(), lambda: _current_band(self.coordinator, self._area_id, room), room
            )
            if band is None:
                raise ServiceValidationError(f"{self.entity_id} cannot take these temperatures in its climate mode")
            heat, cool = band
            override_type = OVERRIDE_CUSTOM
        elif self._override_in_force() and is_override_off(room):
            # Only the end of the off held since a device was switched off changes
            await self._async_set_override(
                None,
                None,
                OVERRIDE_OFF,
                {
                    **(end or {"override_until": override_until_for_room(self.coordinator.hass, room)}),
                    "override_home_seen": room.get("override_home_seen", False),
                },
            )
            return
        else:
            heat, cool = self._band()
            if heat is None and cool is None:
                raise ServiceValidationError(f"{self.entity_id} has no target in force to hold")
            override_type = (room.get("override_type") if self._override_in_force() else None) or OVERRIDE_CUSTOM
            if self._override_in_force():
                # Only the end changes: presence_ends_override stays armed as it was
                end = {
                    **(end or {"override_until": override_until_for_room(self.coordinator.hass, room)}),
                    "override_home_seen": room.get("override_home_seen", False),
                }
        heat, cool = mask_override_band(heat, cool, self._climate_mode())
        if heat is not None and cool is not None and cool < heat:
            raise ServiceValidationError("the cooling target must be at least the heating target")
        await self._async_set_override(heat, cool, override_type, end)

    def _heat_source_override_end(self, data: dict[str, Any]) -> float | None:
        """Resolve a source-override end using the source schedule, never the temperature one."""
        duration: timedelta | None = data.get(ATTR_DURATION)
        until: datetime | None = data.get(ATTR_UNTIL)
        until_next = data.get(ATTR_UNTIL_NEXT_CHANGE, False)
        permanent = data.get(ATTR_PERMANENT, False)
        if sum((duration is not None, until is not None, until_next, permanent)) > 1:
            raise ServiceValidationError("set only one of duration, until, until_next_change and permanent")
        if until_next:
            return heat_source_override_hold_until(self.coordinator.hass, self._room())
        if permanent:
            return None
        if duration is not None:
            if duration.total_seconds() <= 0:
                raise ServiceValidationError("duration must be longer than zero")
            return time.time() + duration.total_seconds()
        if until is not None:
            if until.tzinfo is None:
                until = until.replace(tzinfo=dt_util.get_default_time_zone())
            timestamp = until.timestamp()
            if timestamp <= time.time():
                raise ServiceValidationError("until must lie in the future")
            return timestamp
        return heat_source_override_until_for_room(self.coordinator.hass, self._room())

    async def async_set_heat_source_override_with_end(self, data: dict[str, Any]) -> None:
        """Set auto/AC/radiators independently of the temperature override."""
        room = self._room()
        if room.get("is_outdoor", False):
            raise ServiceValidationError(f"{self.entity_id} is an outdoor room without control")
        source = data[ATTR_SOURCE]
        climate_mode = room.get("climate_mode", "auto")
        if climate_mode == CLIMATE_MODE_COOL_ONLY:
            raise ServiceValidationError("A heat-source override cannot be used in cool_only mode")
        if source == HEAT_SOURCE_MODE_AC and climate_mode == CLIMATE_MODE_HEAT_ONLY:
            raise ServiceValidationError("AC-only cannot be selected in heat_only mode")
        if source != HEAT_SOURCE_MODE_AUTO and (
            not get_ac_eids(room.get("devices", []))
            or not get_trv_eids(room.get("devices", []))
            or not room.get("temperature_sensor")
        ):
            raise ServiceValidationError("A forced heat source requires a full-control room with both AC and radiators")
        override_until = self._heat_source_override_end(data)
        await self._store().async_update_room(
            self._area_id,
            {
                "heat_source_override": source,
                "heat_source_override_until": override_until,
            },
        )
        self.async_write_ha_state()
        await self.coordinator.async_request_refresh()

    async def async_clear_heat_source_override(self) -> None:
        """Return to the source schedule without touching the temperature override."""
        await self._store().async_update_room(
            self._area_id,
            {"heat_source_override": None, "heat_source_override_until": None},
        )
        self.async_write_ha_state()
        await self.coordinator.async_request_refresh()

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Off switches the room's devices off and stops control; heat/cool/heat_cool pick the climate mode."""
        if self._room().get("is_outdoor", False):
            return
        if hvac_mode == HVACMode.OFF:
            await self.coordinator.async_turn_room_off(self._area_id)
            self.async_write_ha_state()
            return
        changes: dict[str, Any] = {"climate_control_enabled": True}
        climate_mode = _HVAC_TO_CLIMATE_MODE.get(hvac_mode)
        if climate_mode is not None:
            changes["climate_mode"] = climate_mode
            room = self._room()
            if climate_mode != self._climate_mode() and is_override_active(room):
                # A held band keeps fitting the mode: heat_only drops the cool side, auto needs both again
                heat, cool = room.get("override_heat"), room.get("override_cool")
                if climate_mode == CLIMATE_MODE_AUTO:
                    heat, cool = _fill_auto_band(heat, cool, room)
                changes["override_heat"], changes["override_cool"] = mask_override_band(heat, cool, climate_mode)
                changes["override_home_seen"] = room.get("override_home_seen", False)
        if is_override_off(self._room()):
            # Switching the room on ends an off taken over from a device (#637)
            changes.update(
                {"override_heat": None, "override_cool": None, "override_until": None, "override_type": None}
            )
            self.coordinator.clear_override_seed(self._area_id)
        await self._store().async_update_room(self._area_id, changes)
        self.async_write_ha_state()
        await self.coordinator.async_request_refresh()

    async def async_turn_on(self) -> None:
        await self.async_set_hvac_mode(_CLIMATE_MODE_TO_HVAC.get(self._climate_mode(), HVACMode.HEAT_COOL))

    async def async_turn_off(self) -> None:
        await self.async_set_hvac_mode(HVACMode.OFF)
