"""WebSocket API for RoomMind room CRUD operations."""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er

from .const import (
    CLIMATE_MODE_COOL_ONLY,
    CLIMATE_MODE_HEAT_ONLY,
    CLIMATE_MODES,
    CONFLICT_RESOLUTIONS,
    CONTROL_MODE_BANGBANG,
    CONTROL_MODE_MPC,
    DEFAULT_COMPRESSOR_MIN_OFF_MINUTES,
    DEFAULT_COMPRESSOR_MIN_RUN_MINUTES,
    DEFAULT_CONFLICT_RESOLUTION,
    DEFAULT_CONTROL_MODE,
    DEFAULT_OUTDOOR_HEATING_MAX,
    DOMAIN,
    HEAT_SOURCE_MODE_AC,
    HEAT_SOURCE_MODE_AUTO,
    HEAT_SOURCE_MODES,
    HUMIDITY_DEVICE_DOMAINS,
    HUMIDITY_LIMIT_GAP,
    MASTER_ENTITY_DOMAINS,
    MASTER_OFF_MODE_OFF,
    MASTER_OFF_MODES,
    MASTER_OPTION_DEFAULTS,
    MASTER_SETPOINT_FIXED,
    MASTER_SETPOINT_SOURCES,
    MAX_CO2_THRESHOLD,
    MAX_HUMIDITY_MAX,
    MAX_HUMIDITY_MIN,
    MAX_MASTER_DELAY_S,
    MAX_MASTER_TEMPERATURE,
    MAX_OVERRIDE_DURATION_MINUTES,
    MAX_PRICE_SHIFT_K,
    MAX_TARGET_TEMP,
    MIN_CO2_THRESHOLD,
    MIN_HUMIDITY_MAX,
    MIN_HUMIDITY_MIN,
    MIN_MASTER_TEMPERATURE,
    MIN_OCCUPANCY_ECO_DELAY_MINUTES,
    MIN_OVERRIDE_DURATION_MINUTES,
    MIN_TARGET_TEMP,
    OVERRIDE_CUSTOM,
    OVERRIDE_DURATION_MODES,
    OVERRIDE_TYPES,
    ROOM_FAN_MODES,
    VENTILATION_DOMAINS,
    build_override_live,
    is_heat_source_override_active,
    is_override_suppressed,
)
from .control.direct_valve import async_release_valve
from .services.analytics_service import (
    _compute_target_forecast,  # noqa: F401 - re-exported for tests
    _csv_to_points,  # noqa: F401 - re-exported for tests
    _safe_float,  # noqa: F401 - re-exported for tests
    build_analytics_data,
)
from .utils.area_utils import REST_SWITCHED_OFF, ha_floor_order, rooms_with_area, rooms_without_area
from .utils.device_utils import (
    COIL_DRY_INHERIT,
    COIL_DRY_MODE_FAN_ONLY,
    COIL_DRY_MODES,
    COIL_DRY_ON,
    COIL_DRY_OVERRIDES,
    DEFAULT_COIL_DRY_DRAIN_MINUTES,
    DEFAULT_COIL_DRY_FAN_MODE,
    DEFAULT_COIL_DRY_MIN_COOLING_MINUTES,
    DEFAULT_COIL_DRY_MINUTES,
    MAX_BOOST_MAX,
    MAX_BOOST_MIN,
    ROOM_DEVICE_KEYS,
    SETBACK_OFFSET_MAX,
    SETBACK_OFFSET_MIN,
    SETPOINT_OFFSET_MAX,
    SETPOINT_OFFSET_MIN,
    VALVE_CLOSING_MODES,
    ValveEntities,
    get_device_by_eid,
    get_valve_entities,
)
from .utils.schedule_utils import (
    heat_source_override_hold_until,
    heat_source_override_until_for_room,
    mask_override_band,
    next_schedule_change,
    override_preset_band,
)

_LOGGER = logging.getLogger(__name__)


def _validate_device_idle_action(device: dict) -> dict:
    """Enforce type-specific idle_action constraints.

    idle_action="low" lowers the setpoint to min_temp while keeping the
    device in its active hvac_mode. For ACs this would cool continuously
    toward the minimum, which is never the intent. Restrict "low" to TRVs.
    """
    if device.get("type") == "ac" and device.get("idle_action") == "low":
        raise vol.Invalid("idle_action='low' is only supported for TRVs (type='trv')")
    return device


def _validate_device_coil_dry(device: dict) -> dict:
    """Enforce that coil dry is only enabled on ACs.

    A TRV has no evaporator coil, so "on" is meaningless there. "inherit" and
    "off" stay allowed for both types so a uniform device dict is always valid.
    """
    if device.get("type") == "trv" and device.get("coil_dry") == COIL_DRY_ON:
        raise vol.Invalid("coil_dry='on' is only supported for ACs (type='ac')")
    return device


def _number_entity_or_empty(value: object) -> str:
    """A ``number.*`` entity id, or "" for none."""
    if value is None or value == "":
        return ""
    if not isinstance(value, str) or not value.startswith("number."):
        raise vol.Invalid("must be a number entity")
    return value


def _damper_entity(value: object) -> str:
    """A cover or switch in the duct between the room and a shared device (#276)."""
    entity_id = cv.entity_domain(["cover", "switch", "input_boolean"])(value)
    if entity_id.split(".", 1)[1].startswith("roommind_"):
        raise vol.Invalid("RoomMind entities cannot be used as dampers")
    return str(entity_id)


def _validate_device_valve(device: dict) -> dict:
    """Direct valve control (#413) is for TRVs.

    It takes effect once both degree entities are set, or the opening entity alone with
    ``valve_closing_mode`` ``single`` (#537).
    """
    opening, closing = device.get("valve_opening_entity"), device.get("valve_closing_entity")
    if (opening or closing) and device.get("type") != "trv":
        raise vol.Invalid("direct valve control is only supported for TRVs (type='trv')")
    if device.get("valve_closing_entity") and device.get("valve_closing_entity") == device.get("valve_opening_entity"):
        raise vol.Invalid("valve_opening_entity and valve_closing_entity must differ")
    return device


if TYPE_CHECKING:
    from homeassistant.components.websocket_api import ActiveConnection

    from .coordinator import RoomMindCoordinator
    from .store import RoomMindStore


def _get_coordinator(hass: HomeAssistant) -> RoomMindCoordinator | None:
    """Return the RoomMindCoordinator from hass.data, or None."""
    coordinator: RoomMindCoordinator | None = hass.data.get(DOMAIN, {}).get("coordinator")
    return coordinator


_ROOM_SAVE_FIELDS = (
    "thermostats",
    "acs",
    "devices",
    "temperature_sensor",
    "humidity_sensor",
    "occupancy_sensors",
    "occupancy_eco_enabled",
    "occupancy_eco_delay",
    "preheat_enabled",
    "price_shift",
    "follow_device_setpoint",
    "climate_mode",
    "schedules",
    "schedule_selector_entity",
    "window_sensors",
    "window_open_delay",
    "window_close_delay",
    "comfort_temp",
    "eco_temp",
    "comfort_heat",
    "comfort_cool",
    "eco_heat",
    "eco_cool",
    "away_heat",
    "away_cool",
    "presence_persons",
    "display_name",
    "heating_system_type",
    "covers",
    "covers_auto_enabled",
    "covers_deploy_threshold",
    "covers_min_position",
    "covers_outdoor_min_temp",
    "covers_override_minutes",
    "cover_schedules",
    "cover_schedule_selector_entity",
    "cover_orientations",
    "covers_night_close",
    "covers_night_close_elevation",
    "covers_night_close_offset_minutes",
    "covers_night_position",
    "covers_snap_deploy",
    "covers_window_hold",
    "cover_min_positions",
    "ignore_presence",
    "is_outdoor",
    "heat_source_orchestration",
    "heat_source_primary_delta",
    "heat_source_outdoor_threshold",
    "heat_source_ac_min_outdoor",
    "heat_source_price_aware",
    "heat_source_schedules",
    "heat_source_schedule_selector_entity",
    "valve_protection_exclude",
    "climate_control_enabled",
    "co2_sensor",
    "co2_threshold",
    "voc_sensor",
    "voc_threshold",
    "ventilation_entity",
    "humidity_max",
    "humidity_min",
    "dehumidifier_entity",
    "humidifier_entity",
    "solar_sensor",
    "room_fan_entity",
    "room_fan_mode",
    "ac_dry_enabled",
    "override_duration_mode",
    "override_duration_minutes",
    "mold_enabled",
    "mold_prevention_intensity",
)

# Same limits as the room climate entity; also turns away nan/inf
_TARGET_TEMP = vol.All(vol.Coerce(float), vol.Range(min=MIN_TARGET_TEMP, max=MAX_TARGET_TEMP))

# What the dashboard card saves; the only room fields a non-admin may send
_USER_ROOM_FIELDS = frozenset(
    {
        "comfort_temp",
        "eco_temp",
        "comfort_heat",
        "comfort_cool",
        "eco_heat",
        "eco_cool",
        "climate_mode",
        "climate_control_enabled",
    }
)

_SETTINGS_SAVE_FIELDS = (
    "outdoor_temp_sensor",
    "flow_temp_sensor",
    "price_entity",
    "outdoor_humidity_sensor",
    "outdoor_cooling_min",
    "outdoor_heating_max",
    "control_mode",
    "comfort_weight",
    "weather_entity",
    "outdoor_unavailable_notify",
    "climate_control_active",
    "learning_disabled_rooms",
    "hidden_rooms",
    "vacation_temp",
    "vacation_until",
    "prediction_enabled",
    "presence_enabled",
    "presence_persons",
    "presence_away_action",
    "presence_clears_override",
    "presence_ends_override",
    "schedule_off_action",
    "valve_protection_enabled",
    "valve_protection_interval_days",
    "coil_dry_enabled",
    "coil_dry_minutes",
    "coil_dry_mode",
    "coil_dry_fan_mode",
    "coil_dry_min_cooling_minutes",
    "coil_dry_drain_minutes",
    "mold_detection_enabled",
    "mold_humidity_threshold",
    "mold_f_rsi",
    "mold_sustained_minutes",
    "mold_notification_cooldown",
    "mold_notifications_enabled",
    "battery_notify_enabled",
    "mold_notification_targets",
    "mold_prevention_enabled",
    "mold_prevention_intensity",
    "mold_prevention_notify_enabled",
    "mold_prevention_notify_targets",
    "room_order",
    "group_by_floor",
    "floor_order",
    "compressor_groups",
)


# _safe_float, _csv_to_points and _compute_target_forecast are imported from
# .services.analytics_service (see imports above) and re-exported so that
# existing callers (incl. tests) keep working.


def _compute_anyone_home(hass: HomeAssistant, settings: dict) -> bool:
    """Return True if at least one tracked person is home (or fail-safe)."""
    from .utils.presence_utils import is_presence_away

    return not is_presence_away(hass, {}, settings)  # all away


def _validate_no_own_entities(config: dict, own_prefix: str) -> str | None:
    """Check that no RoomMind-owned entities are assigned. Returns error message or None."""
    for field in ("thermostats", "acs", "window_sensors", "covers", "occupancy_sensors"):
        for eid in config.get(field, []):
            if eid.split(".", 1)[-1].startswith(own_prefix):
                return f"Cannot assign RoomMind's own entity '{eid}' to a room"
    for device in config.get("devices", []):
        eid = device.get("entity_id", "")
        if eid.split(".", 1)[-1].startswith(own_prefix):
            return f"Cannot assign RoomMind's own entity '{eid}' to a room"
    for field in (
        "temperature_sensor",
        "humidity_sensor",
        "co2_sensor",
        "voc_sensor",
        "ventilation_entity",
        *_HUMIDITY_DEVICE_FIELDS,
        "solar_sensor",
        "room_fan_entity",
    ):
        eid = config.get(field, "")
        if eid and eid.split(".", 1)[-1].startswith(own_prefix):
            return f"Cannot assign RoomMind's own entity '{eid}' to a room"
    return None


# Room field -> the humidifier device class that runs the other way and does not fit there
_HUMIDITY_DEVICE_FIELDS = {"dehumidifier_entity": "humidifier", "humidifier_entity": "dehumidifier"}


def _validate_humidity_control(
    hass: HomeAssistant, area_id: str, room: dict, changed: dict, rooms: dict[str, dict]
) -> tuple[str, str] | None:
    """Check the merged room: limits apart by the gap, one role per entity, the right direction (#518).

    Returns ``(error code, message)`` or None. Checked after the merge, because the auto-save sends
    one field at a time. An entity keeps one role across all rooms: the ventilation, the
    humidity devices and the room fans (#266) run on separate controllers, which must not fight
    over one switch. The
    device class is only checked for a field sent now, so a device that reports its class
    later never blocks other saves of the room.
    """
    low, high = room.get("humidity_min"), room.get("humidity_max")
    if low is not None and high is not None and high - low < HUMIDITY_LIMIT_GAP:
        return (
            websocket_api.ERR_INVALID_FORMAT,
            f"The upper humidity limit must be at least {HUMIDITY_LIMIT_GAP} % above the lower one",
        )
    role_fields = ("ventilation_entity", *_HUMIDITY_DEVICE_FIELDS, "room_fan_entity")
    roles = [room.get(f) for f in role_fields if room.get(f)]
    if len(roles) != len(set(roles)):
        return (
            "invalid_entity",
            "An entity can only be the ventilation, the dehumidifier, the humidifier or the room fan",
        )
    for other_id, other in rooms.items():
        if other_id == area_id:
            continue
        for field in role_fields:
            eid = room.get(field)
            if eid and any(other.get(f) == eid for f in role_fields if f != field):
                return "invalid_entity", f"'{eid}' has another role in another room"
    everywhere = [room, *(other for other_id, other in rooms.items() if other_id != area_id)]
    dampers = {e for r in everywhere for d in r.get("devices", []) for e in d.get("damper_entities") or []}
    taken = {r.get(f) for r in everywhere for f in role_fields} | {e for r in everywhere for e in r.get("covers") or []}
    if both := sorted(dampers & taken):
        return "invalid_entity", f"'{both[0]}' cannot be a duct damper and have another role as well"
    for field, wrong_class in _HUMIDITY_DEVICE_FIELDS.items():
        eid = changed.get(field) or ""
        state = hass.states.get(eid) if eid.startswith("humidifier.") else None
        if state is not None and state.attributes.get("device_class") == wrong_class:
            return "invalid_entity", f"'{eid}' is a {wrong_class}"
    return None


def _validate_no_duplicate_devices(config: dict) -> str | None:
    """Check for duplicate entity_ids in devices[]. Returns error message or None."""
    device_eids = [d["entity_id"] for d in config.get("devices", [])]
    if len(device_eids) != len(set(device_eids)):
        return "devices[] contains duplicate entity_ids"
    return None


# ---------------------------------------------------------------------------
# List rooms
# ---------------------------------------------------------------------------


@websocket_api.websocket_command({vol.Required("type"): "roommind/rooms/list"})
@websocket_api.async_response
async def websocket_list_rooms(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Return all rooms with current state."""
    store = hass.data[DOMAIN]["store"]
    stored = store.get_rooms()
    rooms = rooms_with_area(hass, stored)

    # Merge live state from coordinator
    coordinator = _get_coordinator(hass)
    # If coordinator has no data yet but rooms exist, trigger an immediate refresh
    if coordinator and rooms and not coordinator.rooms:
        await coordinator.async_request_refresh()
    live_states = coordinator.rooms if coordinator else {}

    # Outdoor temperature availability gates EKF training (#301).  Surface the
    # paused state per room so the frontend can show an explanatory badge.
    outdoor_available = coordinator is not None and coordinator.outdoor_temp_effective is not None
    settings = store.get_settings()
    learning_disabled = set(settings.get("learning_disabled_rooms", []))
    boost_anchors = settings.get("boost_applied_at", {})

    # Build response: config + live state per room
    # Override fields are computed from the store (always up-to-date) rather
    # than from the coordinator (which refreshes on a 10s cycle).
    result = {}
    for area_id, room_config in rooms.items():
        room_data = dict(room_config)
        live = live_states.get(area_id, {})
        # Managed Mode rooms train too (on the device reading), only outdoor areas never do.
        if not outdoor_available and area_id not in learning_disabled and not room_config.get("is_outdoor", False):
            learning_paused_reason: str | None = "outdoor_unavailable"
        else:
            learning_paused_reason = None

        room_data["live"] = {
            "current_temp": live.get("current_temp"),
            "current_humidity": live.get("current_humidity"),
            "target_temp": live.get("target_temp"),
            "heat_target": live.get("heat_target"),
            "cool_target": live.get("cool_target"),
            "mode": live.get("mode", "idle"),
            "heating_power": live.get("heating_power", 0),
            "device_setpoint": live.get("device_setpoint"),
            "window_open": live.get("window_open", False),
            **build_override_live(
                room_config,
                suppressed=is_override_suppressed(room_config, settings, live.get("presence_away", False)),
            ),
            "active_schedule_index": live.get("active_schedule_index", -1),
            "confidence": live.get("confidence"),
            "mpc_active": live.get("mpc_active", False),
            "presence_away": live.get("presence_away", False),
            "occupancy_vacant": live.get("occupancy_vacant", False),
            "target_reason": live.get("target_reason", ""),
            "co2": live.get("co2"),
            "voc": live.get("voc"),
            "air_quality_bad": live.get("air_quality_bad", False),
            "air_quality_reason": live.get("air_quality_reason"),
            "ventilation_active": live.get("ventilation_active", False),
            "room_fan_active": live.get("room_fan_active", False),
            # Devices with a low or empty battery (#229), worst first
            "battery": live.get("battery", []),
            "humidity_high": live.get("humidity_high", False),
            "humidity_low": live.get("humidity_low", False),
            "humidity_ventilate": live.get("humidity_ventilate", False),
            "humidity_vent_blocked": live.get("humidity_vent_blocked", False),
            "dehumidifier_active": live.get("dehumidifier_active", False),
            "ac_dry_active": live.get("ac_dry_active", False),
            "humidifier_active": live.get("humidifier_active", False),
            # Sun sensor (#303): kind (irradiance/illuminance/percent) and learning/active/unavailable/unsupported
            "solar_sensor": live.get("solar_sensor"),
            "mold_risk_level": live.get("mold_risk_level", "ok"),
            "mold_surface_rh": live.get("mold_surface_rh"),
            "mold_surface_temp": live.get("mold_surface_temp"),
            "mold_prevention_active": live.get("mold_prevention_active", False),
            "mold_prevention_delta": live.get("mold_prevention_delta", 0),
            "n_observations": live.get("n_observations", 0),
            # A paused room does not fade the boost, so no countdown for it
            "boost_applied_at": None if area_id in learning_disabled else boost_anchors.get(area_id),
            "blind_position": live.get("blind_position"),
            "cover_auto_paused": live.get("cover_auto_paused", False),
            "cover_override_until": live.get("cover_override_until"),
            "cover_forced_reason": live.get("cover_forced_reason", ""),
            "cover_reason": live.get("cover_reason", ""),
            "active_cover_schedule_index": live.get("active_cover_schedule_index", -1),
            "active_heat_sources": live.get("active_heat_sources"),
            "heat_source_mode": live.get("heat_source_mode", "auto"),
            "heat_source_mode_origin": live.get("heat_source_mode_origin", "default"),
            "heat_source_override": (
                room_config.get("heat_source_override") if is_heat_source_override_active(room_config) else None
            ),
            "heat_source_override_until": (
                room_config.get("heat_source_override_until") if is_heat_source_override_active(room_config) else None
            ),
            "heat_source_schedule_index": live.get("heat_source_schedule_index", -1),
            "heat_source_next_change": live.get("heat_source_next_change"),
            "heat_source_waiting": live.get("heat_source_waiting", False),
            "heat_source_reason": live.get("heat_source_reason", ""),
            "heat_source_configuration_warning": live.get("heat_source_configuration_warning", ""),
            "heat_source_schedule_warnings": live.get("heat_source_schedule_warnings", []),
            "learning_paused_reason": learning_paused_reason,
            "compressor_protection_active": live.get("compressor_protection_active", False),
            "compressor_protection_reason": live.get("compressor_protection_reason"),
            "uniform_group_mode": live.get("uniform_group_mode"),
            "compressor_protection_until": live.get("compressor_protection_until"),
            "coil_dry_active": live.get("coil_dry_active", False),
            "coil_dry_phase": live.get("coil_dry_phase"),
            "coil_dry_until": live.get("coil_dry_until"),
            "coil_dry_entities": live.get("coil_dry_entities", []),
            "schedule_temp_warnings": live.get("schedule_temp_warnings", []),
            "price_level": live.get("price_level"),
            "preheat": live.get("preheat"),
            "setback": live.get("setback"),
            "outdoor_pause": live.get("outdoor_pause"),
            "price_shift_heat": live.get("price_shift_heat", 0.0),
            "price_shift_cool": live.get("price_shift_cool", 0.0),
            "recent_temps": coordinator.recent_temps.get(area_id) if coordinator else [],
        }
        result[area_id] = room_data

    # Vacation state from settings
    vacation_until = settings.get("vacation_until")
    vacation_active = bool(vacation_until and time.time() < vacation_until)

    connection.send_result(
        msg["id"],
        {
            "rooms": result,
            "rooms_without_area": [
                {"area_id": area_id, "display_name": room.get("display_name", "")}
                for area_id, room in rooms_without_area(hass, stored).items()
            ],
            # Countdowns in the browser compare against this, not against the device's own clock
            "server_time": time.time(),
            "outdoor_temp": coordinator.outdoor_temp_effective if coordinator else None,
            # Devices serving several rooms: what they do, for whom, who holds them back (#276)
            "shared_devices": coordinator.shared_devices_live() if coordinator else [],
            "outdoor_humidity": coordinator.outdoor_humidity if coordinator else None,
            "vacation_active": vacation_active,
            "vacation_temp": settings.get("vacation_temp") if vacation_active else None,
            "vacation_until": vacation_until if vacation_active else None,
            "hidden_rooms": settings.get("hidden_rooms", []),
            "room_order": settings.get("room_order", []),
            "group_by_floor": settings.get("group_by_floor", False),
            "floor_order": settings.get("floor_order", []),
            "ha_floor_order": ha_floor_order(hass),
            "control_mode": settings.get("control_mode", DEFAULT_CONTROL_MODE),
            "climate_control_active": settings.get("climate_control_active", True),
            "presence_enabled": settings.get("presence_enabled", False),
            "price_entity": settings.get("price_entity", ""),
            "price_status": coordinator.price_status() if coordinator else None,
            "outdoor_heating_max": settings.get("outdoor_heating_max", DEFAULT_OUTDOOR_HEATING_MAX),
            "presence_persons": settings.get("presence_persons", []),
            "presence_away_action": settings.get("presence_away_action", "eco"),
            "presence_clears_override": settings.get("presence_clears_override", False),
            "presence_ends_override": settings.get("presence_ends_override", False),
            "schedule_off_action": settings.get("schedule_off_action", "eco"),
            "anyone_home": _compute_anyone_home(hass, settings),
            "valve_protection_enabled": settings.get("valve_protection_enabled", False),
            "coil_dry_enabled": settings.get("coil_dry_enabled", False),
            "coil_dry_minutes": settings.get("coil_dry_minutes", DEFAULT_COIL_DRY_MINUTES),
            "coil_dry_mode": settings.get("coil_dry_mode", COIL_DRY_MODE_FAN_ONLY),
            "coil_dry_fan_mode": settings.get("coil_dry_fan_mode", DEFAULT_COIL_DRY_FAN_MODE),
            "coil_dry_min_cooling_minutes": settings.get(
                "coil_dry_min_cooling_minutes", DEFAULT_COIL_DRY_MIN_COOLING_MINUTES
            ),
            "coil_dry_drain_minutes": settings.get("coil_dry_drain_minutes", DEFAULT_COIL_DRY_DRAIN_MINUTES),
            "compressor_groups": settings.get("compressor_groups", []),
            "mold_detection_enabled": settings.get("mold_detection_enabled", False),
            "mold_prevention_enabled": settings.get("mold_prevention_enabled", False),
            "mold_prevention_intensity": settings.get("mold_prevention_intensity", "medium"),
        },
    )


# ---------------------------------------------------------------------------
# Save room (upsert: create or update)
# ---------------------------------------------------------------------------


_DEVICE_SCHEMA = vol.Schema(
    vol.All(
        {
            vol.Required("entity_id"): str,
            vol.Required("type"): vol.In(["trv", "ac"]),
            vol.Optional("role", default="auto"): vol.In(["primary", "secondary", "auto"]),
            vol.Optional("heating_system_type", default=""): vol.In(["", "radiator", "underfloor"]),
            vol.Optional("idle_action", default="off"): vol.In(["off", "fan_only", "setback", "low"]),
            vol.Optional("idle_fan_mode", default="low"): str,
            # No default: devices without it keep their stored form (#255)
            vol.Optional("setback_auto_off"): bool,
            # No default: missing or None = 2 K, 0 K for a direct TRV with room sensor
            vol.Optional("setback_offset"): vol.Any(
                None, vol.All(vol.Coerce(float), vol.Range(min=SETBACK_OFFSET_MIN, max=SETBACK_OFFSET_MAX))
            ),
            vol.Optional("setpoint_mode", default="proportional"): vol.In(["proportional", "direct"]),
            vol.Optional("setpoint_offset", default=0.0): vol.All(
                vol.Coerce(float), vol.Range(min=SETPOINT_OFFSET_MIN, max=SETPOINT_OFFSET_MAX)
            ),
            # No default: missing or None = no own limit (#601)
            vol.Optional("max_boost"): vol.Any(
                None, vol.All(vol.Coerce(float), vol.Range(min=MAX_BOOST_MIN, max=MAX_BOOST_MAX))
            ),
            vol.Optional("coil_dry", default=COIL_DRY_INHERIT): vol.In(COIL_DRY_OVERRIDES),
            vol.Optional("coil_dry_minutes", default=0): vol.All(vol.Coerce(int), vol.Range(min=0, max=60)),
            vol.Optional("coil_dry_mode", default=""): vol.In(["", *COIL_DRY_MODES]),
            vol.Optional("coil_dry_fan_mode", default=""): str,
            vol.Optional("valve_opening_entity"): _number_entity_or_empty,
            vol.Optional("valve_closing_entity"): _number_entity_or_empty,
            # No default: devices without it keep their stored form (#482)
            vol.Optional("valve_closing_mode"): vol.In(VALVE_CLOSING_MODES),
            # The TRV stays off while its valve is held (#537); no default, as above
            vol.Optional("valve_thermostat_off"): bool,
            # The fan alone evens out the rooms of a shared device; no default, as above
            vol.Optional("circulate"): bool,
            # An AC next to another heat source that never heats; no default, as above
            vol.Optional("cool_only"): bool,
            vol.Optional("damper_entities"): vol.All([_damper_entity], vol.Unique()),
            # Rooms that stay open while the shared device runs, in %; missing = the default
            vol.Optional("damper_min_open"): vol.Any(None, vol.All(vol.Coerce(int), vol.Range(min=0, max=100))),
        },
        _validate_device_idle_action,
        _validate_device_coil_dry,
        _validate_device_valve,
    )
)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "roommind/rooms/save",
        vol.Required("area_id"): str,
        vol.Optional("thermostats"): [str],
        vol.Optional("acs"): [str],
        vol.Optional("devices"): [_DEVICE_SCHEMA],
        vol.Optional("temperature_sensor"): str,
        vol.Optional("humidity_sensor"): str,
        vol.Optional("occupancy_sensors"): [str],
        vol.Optional("occupancy_eco_enabled"): bool,
        vol.Optional("occupancy_eco_delay"): vol.All(
            vol.Coerce(int), vol.Range(min=MIN_OCCUPANCY_ECO_DELAY_MINUTES, max=240)
        ),
        vol.Optional("preheat_enabled"): bool,
        vol.Optional("price_shift"): vol.All(vol.Coerce(float), vol.Range(min=0, max=MAX_PRICE_SHIFT_K)),
        vol.Optional("follow_device_setpoint"): bool,
        vol.Optional("climate_mode"): vol.In(CLIMATE_MODES),
        vol.Optional("schedules"): [{vol.Required("entity_id"): str}],
        vol.Optional("schedule_selector_entity"): str,
        vol.Optional("window_sensors"): [str],
        vol.Optional("window_open_delay"): vol.Coerce(int),
        vol.Optional("window_close_delay"): vol.Coerce(int),
        vol.Optional("comfort_temp"): _TARGET_TEMP,
        vol.Optional("eco_temp"): _TARGET_TEMP,
        vol.Optional("comfort_heat"): _TARGET_TEMP,
        vol.Optional("comfort_cool"): _TARGET_TEMP,
        vol.Optional("eco_heat"): _TARGET_TEMP,
        vol.Optional("eco_cool"): _TARGET_TEMP,
        # Nobody home with presence_away_action "away"; None (or unset) = eco
        vol.Optional("away_heat"): vol.Any(None, _TARGET_TEMP),
        vol.Optional("away_cool"): vol.Any(None, _TARGET_TEMP),
        vol.Optional("presence_persons"): [str],
        vol.Optional("display_name"): str,
        vol.Optional("heating_system_type"): vol.In(["", "radiator", "underfloor"]),
        vol.Optional("covers"): [str],
        vol.Optional("covers_auto_enabled"): bool,
        vol.Optional("covers_deploy_threshold"): vol.All(vol.Coerce(float), vol.Range(min=0)),
        vol.Optional("covers_min_position"): vol.All(vol.Coerce(int), vol.Range(min=0, max=99)),
        vol.Optional("covers_outdoor_min_temp"): vol.Any(None, vol.All(vol.Coerce(float), vol.Range(min=0, max=35))),
        vol.Optional("covers_override_minutes"): vol.All(vol.Coerce(int), vol.Range(min=0, max=480)),
        vol.Optional("cover_schedules"): [
            {
                vol.Required("entity_id"): str,
                vol.Optional("mode", default="force"): vol.In(["force", "gate"]),
            }
        ],
        vol.Optional("cover_schedule_selector_entity"): str,
        vol.Optional("cover_orientations"): {str: vol.All(vol.Coerce(int), vol.Range(min=0, max=359))},
        vol.Optional("covers_night_close"): bool,
        vol.Optional("covers_night_close_elevation"): vol.All(vol.Coerce(float), vol.Range(min=-18, max=10)),
        vol.Optional("covers_night_close_offset_minutes"): vol.All(vol.Coerce(int), vol.Range(min=-120, max=120)),
        vol.Optional("covers_night_position"): vol.All(vol.Coerce(int), vol.Range(min=0, max=100)),
        vol.Optional("covers_snap_deploy"): bool,
        vol.Optional("covers_window_hold"): bool,
        vol.Optional("cover_min_positions"): {str: vol.All(vol.Coerce(int), vol.Range(min=0, max=99))},
        vol.Optional("ignore_presence"): bool,
        vol.Optional("is_outdoor"): bool,
        vol.Optional("valve_protection_exclude"): [str],
        vol.Optional("heat_source_orchestration"): bool,
        vol.Optional("heat_source_primary_delta"): vol.All(vol.Coerce(float), vol.Range(min=0.5, max=5.0)),
        vol.Optional("heat_source_outdoor_threshold"): vol.All(vol.Coerce(float), vol.Range(min=-20, max=25)),
        vol.Optional("heat_source_ac_min_outdoor"): vol.All(vol.Coerce(float), vol.Range(min=-30, max=40)),
        vol.Optional("heat_source_price_aware"): bool,
        vol.Optional("heat_source_schedules"): [{vol.Required("entity_id"): str}],
        vol.Optional("heat_source_schedule_selector_entity"): str,
        vol.Optional("climate_control_enabled"): bool,
        vol.Optional("co2_sensor"): str,
        vol.Optional("co2_threshold"): vol.All(
            vol.Coerce(int), vol.Range(min=MIN_CO2_THRESHOLD, max=MAX_CO2_THRESHOLD)
        ),
        vol.Optional("voc_sensor"): str,
        vol.Optional("solar_sensor"): str,
        # In the sensor's own unit (index, ppb, µg/m³); None = the reading is shown, not judged
        vol.Optional("voc_threshold"): vol.Any(None, vol.All(vol.Coerce(float), vol.Range(min=0.001, max=1e6))),
        vol.Optional("ventilation_entity"): vol.Any(
            "", vol.All(str, vol.Match(rf"^({'|'.join(VENTILATION_DOMAINS)})\.[a-z0-9_]+$"))
        ),
        vol.Optional("humidity_max"): vol.Any(
            None, vol.All(vol.Coerce(float), vol.Range(min=MIN_HUMIDITY_MAX, max=MAX_HUMIDITY_MAX))
        ),
        vol.Optional("humidity_min"): vol.Any(
            None, vol.All(vol.Coerce(float), vol.Range(min=MIN_HUMIDITY_MIN, max=MAX_HUMIDITY_MIN))
        ),
        vol.Optional("dehumidifier_entity"): vol.Any(
            "", vol.All(str, vol.Match(rf"^({'|'.join(HUMIDITY_DEVICE_DOMAINS)})\.[a-z0-9_]+$"))
        ),
        vol.Optional("humidifier_entity"): vol.Any(
            "", vol.All(str, vol.Match(rf"^({'|'.join(HUMIDITY_DEVICE_DOMAINS)})\.[a-z0-9_]+$"))
        ),
        vol.Optional("room_fan_entity"): vol.Any(
            "", vol.All(str, vol.Match(rf"^({'|'.join(VENTILATION_DOMAINS)})\.[a-z0-9_]+$"))
        ),
        vol.Optional("room_fan_mode"): vol.In(ROOM_FAN_MODES),
        vol.Optional("ac_dry_enabled"): bool,
        vol.Optional("override_duration_mode"): vol.In(OVERRIDE_DURATION_MODES),
        vol.Optional("override_duration_minutes"): vol.All(
            vol.Coerce(int), vol.Range(min=MIN_OVERRIDE_DURATION_MINUTES, max=MAX_OVERRIDE_DURATION_MINUTES)
        ),
        vol.Optional("mold_enabled"): bool,
        vol.Optional("mold_prevention_intensity"): vol.In(["", "light", "medium", "strong"]),
    }
)
@websocket_api.async_response
async def websocket_save_room(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Create or update a room configuration."""
    store = hass.data[DOMAIN]["store"]
    area_id = msg["area_id"]

    # Build config dict from optional fields present in the message
    config: dict = {}
    for key in _ROOM_SAVE_FIELDS:
        if key in msg:
            config[key] = msg[key]

    # Non-admins (dashboard card) may change targets, mode and control of an existing room only
    user = connection.user
    if (user is None or not user.is_admin) and (store.get_room(area_id) is None or set(config) - _USER_ROOM_FIELDS):
        connection.send_error(msg["id"], websocket_api.ERR_UNAUTHORIZED, "Only administrators can change this")
        return

    if (room := await _async_apply_room_config(hass, connection, msg["id"], area_id, config)) is not None:
        connection.send_result(msg["id"], {"room": room})


async def _async_apply_room_config(
    hass: HomeAssistant, connection: ActiveConnection, msg_id: int, area_id: str, config: dict
) -> dict | None:
    """Check and store a room change; None after an error was sent."""
    rooms = await _async_apply_room_configs(hass, connection, msg_id, {area_id: config})
    return rooms[area_id] if rooms is not None else None


def _room_config_error(
    hass: HomeAssistant, area_id: str, config: dict, rooms: dict[str, dict]
) -> tuple[str, str] | None:
    """Why this change of a room cannot be stored, as ``(error code, message)``."""
    # Reject RoomMind's own entities to prevent self-assignment (#86)
    if err := _validate_no_own_entities(config, f"{DOMAIN}_"):
        return "invalid_entity", err
    if err := _validate_no_duplicate_devices(config):
        return "duplicate_entity", err
    return _validate_humidity_control(hass, area_id, {**rooms.get(area_id, {}), **config}, config, rooms)


async def _async_apply_room_configs(
    hass: HomeAssistant, connection: ActiveConnection, msg_id: int, changes: dict[str, dict]
) -> dict[str, dict] | None:
    """Check changes of several rooms, then store all of them; None after an error was sent."""
    store = hass.data[DOMAIN]["store"]
    rooms = store.get_rooms()
    for area_id, config in changes.items():
        if err := _room_config_error(hass, area_id, config, rooms):
            connection.send_error(msg_id, *err)
            return None
        rooms[area_id] = {**rooms.get(area_id, {}), **config}
        if ("thermostats" in config or "acs" in config) and "devices" not in config:
            _LOGGER.warning(
                "Room save for '%s' uses legacy thermostats/acs fields without devices. "
                "This is deprecated and will be removed in a future version.",
                area_id,
            )

    before = {area_id: (store.get_room(area_id) or {}).get("devices", []) for area_id in changes}
    saved: dict[str, dict] = await store.async_save_rooms(changes)
    coordinator = _get_coordinator(hass)
    for area_id, room in saved.items():
        await _async_release_dropped_valves(
            hass, area_id, get_valve_entities(before[area_id]), get_valve_entities(room.get("devices", []))
        )
    # Creates the entities of a new room and refreshes, once for all of them
    if coordinator:
        await coordinator.async_room_added(*saved.values())
    return saved


# ---------------------------------------------------------------------------
# One device in several rooms (#276)
# ---------------------------------------------------------------------------


_DEVICE_ROOM_SCHEMA = vol.Schema(
    {
        vol.Required("area_id"): str,
        # None takes the device out of the room
        vol.Required("device"): vol.Any(None, _DEVICE_SCHEMA),
        # Only for a room that has none yet
        vol.Optional("temperature_sensor", default=""): str,
        vol.Optional("valve_protection_exclude", default=False): bool,
    }
)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "roommind/devices/rooms",
        vol.Required("entity_id"): str,
        vol.Required("rooms"): vol.All([_DEVICE_ROOM_SCHEMA], vol.Length(min=1)),
    }
)
@websocket_api.async_response
async def websocket_device_rooms(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Put one device into rooms or take it out of them, all or nothing.

    Unlike rooms/save this leaves the rooms' other devices alone: the caller only knows them as of
    its last poll. The answer has what was taken out per room, in the form this command takes for
    an undo.
    """
    eid = msg["entity_id"]
    stored = hass.data[DOMAIN]["store"].get_rooms()
    changes: dict[str, dict] = {}
    removed: list[dict] = []
    for entry in msg["rooms"]:
        area_id, device = entry["area_id"], entry["device"]
        if device is not None and device["entity_id"] != eid:
            connection.send_error(msg["id"], websocket_api.ERR_INVALID_FORMAT, "The device is another entity")
            return
        if area_id in changes:
            connection.send_error(msg["id"], websocket_api.ERR_INVALID_FORMAT, "A room is listed twice")
            return
        room = stored.get(area_id, {})
        devices = room.get("devices", [])
        excluded = room.get("valve_protection_exclude", [])
        present = get_device_by_eid(devices, eid)
        sensor = entry["temperature_sensor"] if device and not room.get("temperature_sensor") else ""
        if (device is None) == (present is None):
            # Already there or gone, as after the same change in another tab
            if sensor:
                changes[area_id] = {"temperature_sensor": sensor}
            continue
        config: dict = {"devices": [d for d in devices if d.get("entity_id") != eid] + ([device] if device else [])}
        if eid in excluded or (device and entry["valve_protection_exclude"]):
            config["valve_protection_exclude"] = [e for e in excluded if e != eid] + (
                [eid] if device and entry["valve_protection_exclude"] else []
            )
        if sensor:
            config["temperature_sensor"] = sensor
        changes[area_id] = config
        if present is not None:
            removed.append(
                {
                    "area_id": area_id,
                    "device": present,
                    "valve_protection_exclude": eid in excluded,
                }
            )
    if changes and await _async_apply_room_configs(hass, connection, msg["id"], changes) is None:
        return
    connection.send_result(msg["id"], {"changed": list(changes), "removed": removed})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "roommind/devices/update",
        vol.Required("entity_id"): str,
        # The room whose entry changes; what belongs to the device goes to its other rooms too
        vol.Required("area_id"): str,
        # Fields of the device, None removes one
        vol.Optional("changes", default=dict): dict,
        # Kept per room, set here for every room that has the device
        vol.Optional("valve_protection_exclude"): bool,
    }
)
@websocket_api.async_response
async def websocket_update_device(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Change fields of a device a room has, merged into what is stored now."""
    eid, area_id = msg["entity_id"], msg["area_id"]
    stored = hass.data[DOMAIN]["store"].get_rooms()
    present = get_device_by_eid(stored.get(area_id, {}).get("devices", []), eid)
    if present is None:
        connection.send_error(msg["id"], "not_found", f"Room '{area_id}' does not have '{eid}'")
        return
    changes: dict[str, dict] = {}
    if msg["changes"]:
        # Written to every room, also where an older release left the rooms with different settings
        for other_id, room in {area_id: stored[area_id], **stored}.items():
            devices = room.get("devices", [])
            if (entry := get_device_by_eid(devices, eid)) is None:
                continue
            change = {k: v for k, v in msg["changes"].items() if other_id == area_id or k not in ROOM_DEVICE_KEYS}
            if not change:
                continue
            # One device has one type, what else is allowed depends on it
            merged = {**entry, "type": present.get("type"), **change, "entity_id": eid}
            merged = {k: v for k, v in merged.items() if v is not None}
            try:
                device = _DEVICE_SCHEMA(merged)
            except vol.Invalid as err:
                connection.send_error(msg["id"], websocket_api.ERR_INVALID_FORMAT, str(err))
                return
            changes[other_id] = {"devices": [device if d.get("entity_id") == eid else d for d in devices]}
    if (exclude := msg.get("valve_protection_exclude")) is not None:
        for other_id, room in stored.items():
            excluded = room.get("valve_protection_exclude", [])
            if get_device_by_eid(room.get("devices", []), eid) and (eid in excluded) != exclude:
                changes.setdefault(other_id, {})["valve_protection_exclude"] = [e for e in excluded if e != eid] + (
                    [eid] if exclude else []
                )
    if changes and await _async_apply_room_configs(hass, connection, msg["id"], changes) is None:
        return
    connection.send_result(msg["id"], {"success": True})


async def _async_release_dropped_valves(
    hass: HomeAssistant,
    area_id: str,
    old: dict[str, ValveEntities],
    new: dict[str, ValveEntities],
    *,
    hand_back: bool = True,
) -> None:
    """Hand valves RoomMind no longer controls back to their TRVs (#413).

    Nobody else would: without the config RoomMind does not know these number
    entities any more, and the valve would stay pinned where it was last set. A changed
    closing mode alone is left to the next cycle (#482): a release in the old mode would
    open a TRV-ZBT fully while it idles.
    """
    for climate_eid, valve in old.items():
        kept = new.get(climate_eid)
        if kept is not None and kept[:2] == valve[:2]:
            continue
        try:
            await async_release_valve(
                hass,
                climate_eid,
                valve.opening,
                valve.closing,
                area_id=area_id,
                hand_back=hand_back,
                idle_opening=valve.idle_opening,
                once=True,
            )
        except Exception:  # noqa: BLE001
            _LOGGER.warning("Room '%s': releasing the valve of '%s' failed", area_id, climate_eid, exc_info=True)


# ---------------------------------------------------------------------------
# Delete room
# ---------------------------------------------------------------------------


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "roommind/rooms/delete",
        vol.Required("area_id"): str,
    }
)
@websocket_api.async_response
async def websocket_delete_room(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Delete a room."""
    area_id = msg["area_id"]
    if not await async_remove_room(hass, area_id):
        connection.send_error(msg["id"], "not_found", f"Room '{area_id}' not found")
        return
    connection.send_result(msg["id"], {"success": True})


async def _async_drop_boost_anchors(store: RoomMindStore, area_ids: list[str] | None = None) -> None:
    """Forget the boost anchor with the model it counted on (None = every room)."""
    anchors = store.get_settings().get("boost_applied_at", {})
    if not anchors:
        return
    kept = {} if area_ids is None else {a: n for a, n in anchors.items() if a not in area_ids}
    if kept != anchors:
        await store.async_save_settings({"boost_applied_at": kept})


async def _async_forget_in_room_lists(store: RoomMindStore, area_id: str) -> None:
    """Drop a deleted room from the settings lists, else a new room in the same area inherits them."""
    settings = store.get_settings()
    changes = {
        key: [a for a in settings[key] if a != area_id]
        for key in ("hidden_rooms", "room_order", "learning_disabled_rooms")
        if area_id in (settings.get(key) or [])
    }
    if changes:
        await store.async_save_settings(changes)


async def async_remove_room(hass: HomeAssistant, area_id: str) -> bool:
    """Delete a room with its entities, valves, model and history; False if it is not stored."""
    store = hass.data[DOMAIN]["store"]
    room = store.get_room(area_id)
    if room is None:
        return False
    coordinator = _get_coordinator(hass)
    switched_off = bool(coordinator and coordinator.note_room_deleted(area_id, room))
    await store.async_delete_room(area_id)

    # The room target as setpoint would let a TRV that is switched off next cycle heat on by itself
    await _async_release_dropped_valves(
        hass, area_id, get_valve_entities(room.get("devices", [])), {}, hand_back=not switched_off
    )
    await _async_forget_in_room_lists(store, area_id)

    if coordinator:
        await coordinator.async_room_removed(area_id)
    # Stored right away, after the in-memory model is gone: else it only went with the next thermal save
    await store.async_clear_thermal_data_room(area_id)
    await _async_drop_boost_anchors(store, [area_id])
    return True


async def async_pause_room(hass: HomeAssistant, area_id: str) -> None:
    """Stop running a room whose area was deleted, keeping what is stored for it (#494)."""
    coordinator = _get_coordinator(hass)
    if hass.data[DOMAIN]["store"].get_room(area_id) is not None and coordinator:
        await coordinator.async_room_paused(area_id)


async def async_resume_room(hass: HomeAssistant, area_id: str) -> None:
    """Run a resting room again once an area with its id exists (#494)."""
    store = hass.data[DOMAIN]["store"]
    if store.get_room(area_id) is None:
        return
    await store.async_update_room(area_id, {REST_SWITCHED_OFF: False})
    coordinator = _get_coordinator(hass)
    if coordinator:
        await coordinator.async_room_added(store.get_room(area_id))


# ---------------------------------------------------------------------------
# Set override
# ---------------------------------------------------------------------------


@websocket_api.websocket_command(
    {
        vol.Required("type"): "roommind/override/set",
        vol.Required("area_id"): str,
        vol.Required("override_type"): vol.In(OVERRIDE_TYPES),
        vol.Optional("heat"): _TARGET_TEMP,
        vol.Optional("cool"): _TARGET_TEMP,
        vol.Optional("duration"): vol.Coerce(float),  # hours (omit or 0 for permanent)
        # Until the active schedule's next block boundary; `duration` is the fallback without one
        vol.Optional("until_schedule_change", default=False): bool,
    }
)
@websocket_api.async_response
async def websocket_override_set(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Set a temporary override for a room."""
    store = hass.data[DOMAIN]["store"]
    area_id = msg["area_id"]
    override_type = msg["override_type"]
    duration_hours = msg.get("duration")

    room = store.get_room(area_id)
    if room is None:
        connection.send_error(msg["id"], "not_found", f"Room '{area_id}' not found")
        return

    if override_type == OVERRIDE_CUSTOM:
        heat = msg.get("heat")
        cool = msg.get("cool")
        if heat is None and cool is None:
            connection.send_error(msg["id"], "invalid", "Custom override requires heat and/or cool")
            return
    else:
        heat, cool = override_preset_band(room, override_type)

    heat, cool = mask_override_band(heat, cool, room.get("climate_mode", "auto"))

    if heat is not None and cool is not None and cool < heat:
        connection.send_error(msg["id"], "invalid", "Cooling target must be >= heating target")
        return

    override_until = (time.time() + duration_hours * 3600) if duration_hours else None
    if msg.get("until_schedule_change"):
        next_change = next_schedule_change(hass, room)
        if next_change is not None and next_change > time.time():
            override_until = next_change

    await store.async_update_room(
        area_id,
        {
            "override_heat": heat,
            "override_cool": cool,
            "override_until": override_until,
            "override_type": override_type,
        },
    )

    coordinator = _get_coordinator(hass)
    if coordinator:
        coordinator.clear_override_seed(area_id)
        await coordinator.async_request_refresh()

    connection.send_result(msg["id"], {"success": True})


# ---------------------------------------------------------------------------
# Clear override
# ---------------------------------------------------------------------------


@websocket_api.websocket_command(
    {
        vol.Required("type"): "roommind/override/clear",
        vol.Required("area_id"): str,
    }
)
@websocket_api.async_response
async def websocket_override_clear(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Clear an active override for a room."""
    store = hass.data[DOMAIN]["store"]
    area_id = msg["area_id"]

    room = store.get_room(area_id)
    if room is None:
        connection.send_error(msg["id"], "not_found", f"Room '{area_id}' not found")
        return

    await store.async_update_room(
        area_id,
        {
            "override_heat": None,
            "override_cool": None,
            "override_until": None,
            "override_type": None,
        },
    )

    coordinator = _get_coordinator(hass)
    if coordinator:
        coordinator.clear_override_seed(area_id)
        await coordinator.async_request_refresh()

    connection.send_result(msg["id"], {"success": True})


# ---------------------------------------------------------------------------
# Heat source override: independent from the temperature override
# ---------------------------------------------------------------------------


@websocket_api.websocket_command(
    {
        vol.Required("type"): "roommind/heat_source_override/set",
        vol.Required("area_id"): str,
        vol.Required("source"): vol.In(HEAT_SOURCE_MODES),
        vol.Optional("duration"): vol.Coerce(float),
        vol.Optional("permanent", default=False): bool,
        vol.Optional("until_schedule_change", default=False): bool,
    }
)
@websocket_api.async_response
async def websocket_heat_source_override_set(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Force auto, AC-only or radiators-only for a room."""
    store = hass.data[DOMAIN]["store"]
    area_id = msg["area_id"]
    room = store.get_room(area_id)
    if room is None:
        connection.send_error(msg["id"], "not_found", f"Room '{area_id}' not found")
        return
    if room.get("is_outdoor", False):
        connection.send_error(msg["id"], "invalid", "Outdoor rooms do not have heat source control")
        return

    source = msg["source"]
    climate_mode = room.get("climate_mode", "auto")
    if climate_mode == CLIMATE_MODE_COOL_ONLY:
        connection.send_error(msg["id"], "invalid", "A heat-source override cannot be used in cool_only mode")
        return
    if source == HEAT_SOURCE_MODE_AC and climate_mode == CLIMATE_MODE_HEAT_ONLY:
        connection.send_error(msg["id"], "invalid", "AC-only cannot be selected in heat_only mode")
        return
    if source != HEAT_SOURCE_MODE_AUTO:
        devices = room.get("devices", [])
        has_ac = any(device.get("type") == "ac" for device in devices)
        has_trv = any(device.get("type") == "trv" for device in devices)
        if not has_ac or not has_trv or not room.get("temperature_sensor"):
            connection.send_error(
                msg["id"],
                "invalid",
                "A forced heat source requires a full-control room with both AC and radiators",
            )
            return

    duration = msg.get("duration")
    permanent = msg.get("permanent", False)
    until_schedule_change = msg.get("until_schedule_change", False)
    if sum((duration is not None, permanent, until_schedule_change)) > 1:
        connection.send_error(msg["id"], "invalid", "Set only one override end")
        return
    if duration is not None and duration <= 0:
        connection.send_error(msg["id"], "invalid", "Duration must be longer than zero")
        return

    now = time.time()
    if duration is not None:
        override_until = now + duration * 3600
    elif permanent:
        override_until = None
    elif until_schedule_change:
        override_until = heat_source_override_hold_until(hass, room, now)
    else:
        override_until = heat_source_override_until_for_room(hass, room, now)

    await store.async_update_room(
        area_id,
        {"heat_source_override": source, "heat_source_override_until": override_until},
    )
    coordinator = _get_coordinator(hass)
    if coordinator:
        await coordinator.async_request_refresh()
    connection.send_result(msg["id"], {"success": True, "heat_source_override_until": override_until})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "roommind/heat_source_override/clear",
        vol.Required("area_id"): str,
    }
)
@websocket_api.async_response
async def websocket_heat_source_override_clear(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Clear the source override and return to the source schedule."""
    store = hass.data[DOMAIN]["store"]
    area_id = msg["area_id"]
    if store.get_room(area_id) is None:
        connection.send_error(msg["id"], "not_found", f"Room '{area_id}' not found")
        return
    await store.async_update_room(
        area_id,
        {"heat_source_override": None, "heat_source_override_until": None},
    )
    coordinator = _get_coordinator(hass)
    if coordinator:
        await coordinator.async_request_refresh()
    connection.send_result(msg["id"], {"success": True})


# ---------------------------------------------------------------------------
# Get settings
# ---------------------------------------------------------------------------


@websocket_api.websocket_command({vol.Required("type"): "roommind/settings/get"})
@websocket_api.async_response
async def websocket_get_settings(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Return global settings."""
    store = hass.data[DOMAIN]["store"]
    connection.send_result(msg["id"], {"settings": store.get_settings()})


# ---------------------------------------------------------------------------
# Save settings
# ---------------------------------------------------------------------------


def _is_roommind_entity(hass: HomeAssistant, entity_id: str) -> bool:
    """Whether RoomMind registered the entity; by name prefix only when the registry does not know it."""
    entry = er.async_get(hass).async_get(entity_id)
    if entry is not None:
        return bool(entry.platform == DOMAIN)
    return entity_id.partition(".")[2].startswith("roommind_")


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "roommind/settings/save",
        vol.Optional("outdoor_temp_sensor"): str,
        vol.Optional("flow_temp_sensor"): str,
        vol.Optional("price_entity"): str,
        vol.Optional("outdoor_humidity_sensor"): str,
        vol.Optional("outdoor_cooling_min"): vol.Coerce(float),
        vol.Optional("outdoor_heating_max"): vol.Coerce(float),
        vol.Optional("control_mode"): vol.In([CONTROL_MODE_MPC, CONTROL_MODE_BANGBANG]),
        vol.Optional("comfort_weight"): vol.Coerce(float),
        vol.Optional("weather_entity"): str,
        vol.Optional("outdoor_unavailable_notify"): bool,
        vol.Optional("climate_control_active"): bool,
        vol.Optional("learning_disabled_rooms"): [str],
        vol.Optional("hidden_rooms"): [str],
        vol.Optional("prediction_enabled"): bool,
        vol.Optional("vacation_temp"): vol.Coerce(float),
        vol.Optional("vacation_until"): vol.Any(vol.Coerce(float), None),
        vol.Optional("presence_enabled"): bool,
        vol.Optional("presence_persons"): [str],
        vol.Optional("presence_away_action"): vol.In(["eco", "off", "away"]),
        vol.Optional("presence_clears_override"): bool,
        vol.Optional("presence_ends_override"): bool,
        vol.Optional("schedule_off_action"): vol.In(["eco", "off"]),
        vol.Optional("valve_protection_enabled"): bool,
        vol.Optional("valve_protection_interval_days"): vol.All(vol.Coerce(int), vol.Range(min=1, max=90)),
        vol.Optional("coil_dry_enabled"): bool,
        vol.Optional("coil_dry_minutes"): vol.All(vol.Coerce(int), vol.Range(min=1, max=60)),
        vol.Optional("coil_dry_mode"): vol.In(COIL_DRY_MODES),
        vol.Optional("coil_dry_fan_mode"): str,
        vol.Optional("coil_dry_min_cooling_minutes"): vol.All(vol.Coerce(int), vol.Range(min=1, max=240)),
        vol.Optional("coil_dry_drain_minutes"): vol.All(vol.Coerce(int), vol.Range(min=0, max=15)),
        vol.Optional("mold_detection_enabled"): bool,
        vol.Optional("mold_humidity_threshold"): vol.All(vol.Coerce(float), vol.Range(min=50, max=90)),
        vol.Optional("mold_f_rsi"): vol.All(vol.Coerce(float), vol.Range(min=0.6, max=0.95)),
        vol.Optional("mold_sustained_minutes"): vol.All(vol.Coerce(int), vol.Range(min=5, max=120)),
        vol.Optional("mold_notification_cooldown"): vol.All(vol.Coerce(int), vol.Range(min=10, max=1440)),
        vol.Optional("mold_notifications_enabled"): bool,
        vol.Optional("battery_notify_enabled"): bool,
        vol.Optional("mold_notification_targets"): [
            {
                vol.Required("entity_id"): str,
                vol.Optional("person_entity", default=""): str,
                vol.Optional("notify_when", default="always"): vol.In(["always", "home_only"]),
            }
        ],
        vol.Optional("mold_prevention_enabled"): bool,
        vol.Optional("mold_prevention_intensity"): vol.In(["light", "medium", "strong"]),
        vol.Optional("mold_prevention_notify_enabled"): bool,
        vol.Optional("mold_prevention_notify_targets"): [
            {
                vol.Required("entity_id"): str,
                vol.Optional("person_entity", default=""): str,
                vol.Optional("notify_when", default="always"): vol.In(["always", "home_only"]),
            }
        ],
        vol.Optional("room_order"): [str],
        vol.Optional("group_by_floor"): bool,
        vol.Optional("floor_order"): [str],
        vol.Optional("compressor_groups"): [
            {
                vol.Required("id"): str,
                vol.Required("name"): str,
                vol.Required("members"): vol.All([str], vol.Length(min=1)),
                vol.Optional("min_run_minutes", default=DEFAULT_COMPRESSOR_MIN_RUN_MINUTES): vol.All(
                    vol.Coerce(int), vol.Range(min=1, max=60)
                ),
                vol.Optional("min_off_minutes", default=DEFAULT_COMPRESSOR_MIN_OFF_MINUTES): vol.All(
                    vol.Coerce(int), vol.Range(min=1, max=30)
                ),
                vol.Optional("master_entity", default=""): str,
                vol.Optional("conflict_resolution", default=DEFAULT_CONFLICT_RESOLUTION): vol.In(CONFLICT_RESOLUTIONS),
                vol.Optional("action_script", default=""): str,
                vol.Optional("enforce_uniform_mode", default=False): bool,
                vol.Optional("min_rooms", default=1): vol.All(vol.Coerce(int), vol.Range(min=1, max=50)),
                vol.Optional("start_delay_seconds", default=0): vol.All(
                    vol.Coerce(int), vol.Range(min=0, max=MAX_MASTER_DELAY_S)
                ),
                vol.Optional("run_on_seconds", default=0): vol.All(
                    vol.Coerce(int), vol.Range(min=0, max=MAX_MASTER_DELAY_S)
                ),
                vol.Optional("setpoint_source", default=MASTER_SETPOINT_FIXED): vol.In(MASTER_SETPOINT_SOURCES),
                vol.Optional("on_temperature", default=None): vol.Any(
                    None,
                    vol.All(vol.Coerce(float), vol.Range(min=MIN_MASTER_TEMPERATURE, max=MAX_MASTER_TEMPERATURE)),
                ),
                vol.Optional("off_temperature", default=None): vol.Any(
                    None,
                    vol.All(vol.Coerce(float), vol.Range(min=MIN_MASTER_TEMPERATURE, max=MAX_MASTER_TEMPERATURE)),
                ),
                vol.Optional("off_mode", default=MASTER_OFF_MODE_OFF): vol.In(MASTER_OFF_MODES),
            }
        ],
    }
)
@websocket_api.async_response
async def websocket_save_settings(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Save global settings (partial merge)."""
    store = hass.data[DOMAIN]["store"]
    changes: dict = {}
    for key in _SETTINGS_SAVE_FIELDS:
        if key in msg:
            changes[key] = msg[key]

    # Validate compressor groups
    groups = changes.get("compressor_groups")
    if groups:
        group_ids = [g.get("id", "") for g in groups]
        if len(group_ids) != len(set(group_ids)):
            connection.send_error(
                msg["id"],
                "duplicate_group_id",
                "Compressor group IDs must be unique",
            )
            return
        all_members: list[str] = []
        for g in groups:
            for eid in g.get("members", []):
                if not eid.startswith("climate."):
                    connection.send_error(
                        msg["id"],
                        "invalid_member",
                        f"Compressor group member '{eid}' is not a climate entity",
                    )
                    return
            all_members.extend(g.get("members", []))
        if len(all_members) != len(set(all_members)):
            connection.send_error(
                msg["id"],
                "duplicate_member",
                "A climate entity cannot be in multiple compressor groups",
            )
            return

        # Validate master_entity and action_script fields
        all_masters: list[str] = []
        for g in groups:
            master = g.get("master_entity", "")
            if master:
                domain = master.partition(".")[0]
                # RoomMind's own entities (e.g. its climate control switch) would switch RoomMind itself
                if domain not in MASTER_ENTITY_DOMAINS or _is_roommind_entity(hass, master):
                    connection.send_error(
                        msg["id"],
                        "invalid_master_entity",
                        f"Master entity '{master}' must be a climate, switch or input_boolean entity",
                    )
                    return
                if master in g.get("members", []):
                    connection.send_error(
                        msg["id"],
                        "master_in_members",
                        f"Master entity '{master}' cannot also be a group member",
                    )
                    return
                if master in all_members:
                    connection.send_error(
                        msg["id"],
                        "master_is_other_member",
                        f"Master entity '{master}' is a member of another group",
                    )
                    return
                all_masters.append(master)
            script = g.get("action_script", "")
            if script and not script.startswith("script."):
                connection.send_error(
                    msg["id"],
                    "invalid_action_script",
                    f"Action script '{script}' must be a script entity",
                )
                return
        if len(all_masters) != len(set(all_masters)):
            connection.send_error(
                msg["id"],
                "duplicate_master",
                "A master entity cannot be assigned to multiple groups",
            )
            return
        changes["compressor_groups"] = [
            {k: v for k, v in g.items() if k not in MASTER_OPTION_DEFAULTS or v != MASTER_OPTION_DEFAULTS[k]}
            for g in groups
        ]

    settings = await store.async_save_settings(changes)
    connection.send_result(msg["id"], {"settings": settings})
    coordinator = _get_coordinator(hass)
    if "climate_control_active" in changes and coordinator:
        # Stop or resume control now, which also updates switch.roommind_climate_control (#291).
        await coordinator.async_request_refresh()


# ---------------------------------------------------------------------------
# Target temperature forecast (for analytics chart)
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Get analytics data
# ---------------------------------------------------------------------------


@websocket_api.websocket_command(
    {
        vol.Required("type"): "roommind/analytics/get",
        vol.Required("area_id"): str,
        vol.Optional("range"): vol.In(["12h", "24h", "2d", "7d", "14d", "30d", "90d"]),
        vol.Optional("start_ts"): vol.Coerce(float),
        vol.Optional("end_ts"): vol.Coerce(float),
    }
)
@websocket_api.async_response
async def websocket_get_analytics(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Return analytics data for a room."""
    store = hass.data[DOMAIN]["store"]
    if store.get_room(msg["area_id"]) is None:
        connection.send_error(msg["id"], "not_found", f"Room '{msg['area_id']}' not found")
        return
    coordinator = _get_coordinator(hass)
    result = await build_analytics_data(
        hass,
        msg["area_id"],
        msg.get("range", "12h"),
        store,
        coordinator,
        custom_start=msg.get("start_ts"),
        custom_end=msg.get("end_ts"),
    )
    connection.send_result(msg["id"], result)


# ---------------------------------------------------------------------------
# Reset thermal model (per room)
# ---------------------------------------------------------------------------


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "roommind/thermal/reset",
        vol.Required("area_id"): str,
    }
)
@websocket_api.async_response
async def websocket_thermal_reset(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Reset thermal model and history for a single room."""
    store = hass.data[DOMAIN]["store"]
    area_id = msg["area_id"]
    if store.get_room(area_id) is None:
        connection.send_error(msg["id"], "not_found", f"Room '{area_id}' not found")
        return
    coordinator = _get_coordinator(hass)

    # Clear learned model and residual heat tracking
    if coordinator:
        coordinator.reset_thermal_room(area_id)

    # Clear persisted thermal data
    await store.async_clear_thermal_data_room(area_id)
    await _async_drop_boost_anchors(store, [area_id])

    # Clear history CSV files
    if coordinator and coordinator.history_store:
        await hass.async_add_executor_job(coordinator.history_store.remove_room, area_id)

    connection.send_result(msg["id"], {"success": True})


# ---------------------------------------------------------------------------
# Reset thermal model (all rooms)
# ---------------------------------------------------------------------------


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "roommind/thermal/reset_all"})
@websocket_api.async_response
async def websocket_thermal_reset_all(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Reset thermal model and history for all rooms."""
    store = hass.data[DOMAIN]["store"]
    coordinator = _get_coordinator(hass)

    # Clear all learned models — replace entire manager for clean state
    room_ids: list[str] = []
    if coordinator:
        room_ids = coordinator.reset_thermal_all()

    # Clear persisted thermal data
    await store.async_clear_all_thermal_data()
    await _async_drop_boost_anchors(store)

    # Clear history CSV files for all rooms, also those without a model (outdoor areas)
    if coordinator and coordinator.history_store:
        for area_id in sorted(set(room_ids) | set(store.get_rooms())):
            await hass.async_add_executor_job(coordinator.history_store.remove_room, area_id)

    connection.send_result(msg["id"], {"success": True})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "roommind/model/boost_learning",
        vol.Required("area_id"): str,
    }
)
@websocket_api.async_response
async def websocket_boost_learning(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Boost EKF covariance for a room to accelerate re-learning."""
    store = hass.data[DOMAIN]["store"]
    coordinator = _get_coordinator(hass)
    area_id = msg["area_id"]

    if not coordinator:
        connection.send_error(msg["id"], "no_coordinator", "Coordinator not ready")
        return

    n_obs = coordinator.boost_learning(area_id)
    if n_obs is None:
        connection.send_error(msg["id"], "no_model", "Room has no learned model yet")
        return

    # The frontend counts the fade from this anchor
    settings = store.get_settings()
    boost_applied = dict(settings.get("boost_applied_at", {}))
    boost_applied[area_id] = n_obs
    await store.async_save_settings({"boost_applied_at": boost_applied})

    connection.send_result(msg["id"], {"success": True, "n_observations": n_obs})


# ---------------------------------------------------------------------------
# Diagnostics
# ---------------------------------------------------------------------------


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "roommind/diagnostics/get"})
@websocket_api.async_response
async def websocket_get_diagnostics(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict,
) -> None:
    """Return full integration diagnostics via WebSocket."""
    from .diagnostics import async_get_config_entry_diagnostics

    entries = hass.config_entries.async_entries(DOMAIN)
    if not entries:
        connection.send_error(msg["id"], "not_found", "No config entry found")
        return
    result = await async_get_config_entry_diagnostics(hass, entries[0])
    connection.send_result(msg["id"], result)


# ---------------------------------------------------------------------------
# Clear cover user override
# ---------------------------------------------------------------------------


@websocket_api.websocket_command(
    {
        vol.Required("type"): "roommind/covers/clear_override",
        vol.Required("area_id"): str,
    }
)
@websocket_api.async_response
async def websocket_covers_clear_override(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Clear a user cover override so automatic cover control resumes."""
    store = hass.data[DOMAIN]["store"]
    area_id = msg["area_id"]
    if store.get_room(area_id) is None:
        connection.send_error(msg["id"], "not_found", f"Room '{area_id}' not found")
        return

    coordinator = _get_coordinator(hass)
    if coordinator:
        coordinator.clear_cover_override(area_id)
        await coordinator.async_request_refresh()

    connection.send_result(msg["id"], {"success": True})


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


@callback
def async_register_websocket_commands(hass: HomeAssistant) -> None:
    """Register all RoomMind WebSocket commands."""
    websocket_api.async_register_command(hass, websocket_list_rooms)
    websocket_api.async_register_command(hass, websocket_save_room)
    websocket_api.async_register_command(hass, websocket_device_rooms)
    websocket_api.async_register_command(hass, websocket_update_device)
    websocket_api.async_register_command(hass, websocket_delete_room)
    websocket_api.async_register_command(hass, websocket_override_set)
    websocket_api.async_register_command(hass, websocket_override_clear)
    websocket_api.async_register_command(hass, websocket_heat_source_override_set)
    websocket_api.async_register_command(hass, websocket_heat_source_override_clear)
    websocket_api.async_register_command(hass, websocket_get_settings)
    websocket_api.async_register_command(hass, websocket_save_settings)
    websocket_api.async_register_command(hass, websocket_get_analytics)
    websocket_api.async_register_command(hass, websocket_thermal_reset)
    websocket_api.async_register_command(hass, websocket_thermal_reset_all)
    websocket_api.async_register_command(hass, websocket_boost_learning)
    websocket_api.async_register_command(hass, websocket_get_diagnostics)
    websocket_api.async_register_command(hass, websocket_covers_clear_override)
