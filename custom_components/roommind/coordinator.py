"""DataUpdateCoordinator for RoomMind."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from functools import partial
from typing import Any

from homeassistant.components.climate import ClimateEntityFeature
from homeassistant.components.persistent_notification import async_create as async_create_notification
from homeassistant.components.persistent_notification import async_dismiss as async_dismiss_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .const import (
    AC_COOLING_BOOST_TARGET,
    AC_HEATING_BOOST_TARGET,
    CLIMATE_MODE_COOL_ONLY,
    CLIMATE_MODE_HEAT_ONLY,
    COMPRESSOR_STATE_SETTLE_SECONDS,
    DAMPER_SHUT,
    DEFAULT_CO2_THRESHOLD,
    DEFAULT_COMFORT_COOL,
    DEFAULT_COMFORT_HEAT,
    DEFAULT_ECO_COOL,
    DEFAULT_ECO_HEAT,
    DEFAULT_OUTDOOR_COOLING_MIN,
    DEFAULT_OUTDOOR_HEATING_MAX,
    DOMAIN,
    HEAT_SOURCE_MODE_AC,
    HEATING_BOOST_TARGET,
    HEATING_SYSTEM_RADIATOR,
    HISTORY_ROTATE_CYCLES,
    HISTORY_WRITE_CYCLES,
    HUMIDITY_DEVICE_MIN_OFF_MINUTES,
    HUMIDITY_DEVICE_MIN_RUN_MINUTES,
    MASTER_OFF_MODE_TEMPERATURE,
    MASTER_TEMPERATURE_TOLERANCE,
    MAX_PREDICTION_DELTA,
    MAX_SENSOR_STALENESS,
    MAX_TARGET_TEMP,
    MIN_POWER_FRACTION,
    MIN_TARGET_TEMP,
    MODE_COOLING,
    MODE_HEATING,
    MODE_IDLE,
    OUTDOOR_UNAVAILABLE_NOTIFICATION_ID,
    OUTDOOR_UNAVAILABLE_NOTIFY_CYCLES,
    OVERRIDE_CUSTOM,
    OVERRIDE_OFF,
    OVERRIDE_TURN_ON_REFRESH_DELAY_S,
    PRESENCE_OVERRIDE_END,
    PRESENCE_OVERRIDE_END_DELAY_S,
    PRESENCE_OVERRIDE_PAUSE,
    ROOM_FAN_MIN_OFF_MINUTES,
    ROOM_FAN_MIN_RUN_MINUTES,
    SCHEDULE_STATE_ON,
    SHARED_CHANGEOVER_S,
    SHARED_MIN_OFF_S,
    TARGET_REASON_AWAY,
    TARGET_REASON_AWAY_SCHEDULE,
    TARGET_REASON_OVERRIDE,
    TARGET_REASON_VACANT,
    TARGET_REASON_VACATION,
    THERMAL_SAVE_CYCLES,
    UPDATE_INTERVAL,
    TargetTemps,
    async_device_call,
    build_override_live,
    has_override,
    is_heat_source_override_active,
    is_override_active,
    is_override_off,
    is_override_suppressed,
    make_roommind_context,
    presence_override_mode,
)
from .control.direct_valve import (
    async_release_orphaned_valves,
    async_release_valve,
    held_off_opening,
    held_opening,
)
from .control.mpc_controller import (
    DEFAULT_OUTDOOR_TEMP_FALLBACK,
    MPCController,
    ac_boost_delta,
    ac_boost_limit,
    acs_not_heating,
    async_idle_device,
    boost_cap_ha,
    boost_limits,
    check_acs_can_heat,
    command_backoff,
    device_max_ha,
    get_can_heat_cool,
    infer_running_mode,
    is_hold_throttled,
    is_mpc_active,
    outdoor_pause,
    setback_limits,
)
from .control.residual_heat import compute_residual_heat, mean_rebound, residual_tau
from .control.solar import compute_q_solar_norm
from .control.thermal_model import RoomModelManager
from .managers.ac_coil_dry_manager import AcCoilDryManager, CoilDryRoomResult
from .managers.ac_dry_manager import AcDryManager, AcDryRoomResult, dry_stop_temp
from .managers.air_quality_manager import AirQualityTracker, VentilationController
from .managers.battery_manager import BatteryManager
from .managers.circulation_manager import CirculationController
from .managers.compressor_group_manager import (
    UNIFORM_MODE_CONFLICTS,
    CompressorGroupConfig,
    CompressorGroupManager,
    CompressorGroupState,
    resolve_master_action,
)
from .managers.cover_orchestrator import CoverOrchestrator, CoverResult
from .managers.damper_manager import DamperController
from .managers.device_setpoint_tracker import DeviceSetpointTracker
from .managers.ekf_training_manager import EkfTrainingManager
from .managers.head_offset_tracker import HeadOffsetTracker, shared_offset_key
from .managers.heat_source_orchestrator import HeatSourcePlan, evaluate_heat_sources
from .managers.humidity_manager import (
    HUMIDITY_HIGH,
    HUMIDITY_LOW,
    HumidityTracker,
    humidity_device_claims,
    humidity_limits,
    humidity_regulated,
)
from .managers.master_setpoint import MasterSetpoints
from .managers.mold_manager import MoldManager, room_mold_settings
from .managers.price_manager import PriceManager
from .managers.recent_temps import RECENT_WINDOW_S, RecentTemps
from .managers.residual_heat_tracker import (
    AcReboundTracker,
    AfterglowReading,
    ResidualHeatLearner,
    ResidualHeatTracker,
)
from .managers.room_fan_manager import RoomFanTracker, room_fan_claims
from .managers.shared_device_arbiter import (
    ABSTAIN_OFF,
    ABSTAIN_PENDING,
    ABSTAIN_WINDOW,
    REASON_SELF_REGULATED,
    RoomVote,
    SharedDecision,
    device_drivers,
)
from .managers.shared_device_controller import RoomShare, SharedDeviceController, SharedOutcome, room_vote
from .managers.solar_sensor_manager import RoomSolar, SolarSensorManager
from .managers.valve_manager import ValveManager
from .managers.weather_manager import WeatherManager
from .managers.window_manager import WindowManager
from .utils.area_utils import REST_SWITCHED_OFF, entity_area_id, rooms_with_area
from .utils.device_utils import (
    build_rooms_devices_map,
    configured_valves,
    get_ac_eids,
    get_all_entity_ids,
    get_coil_dry_config,
    get_cool_only_eids,
    get_dampers,
    get_direct_setpoint_eids,
    get_max_boosts,
    get_room_heating_system_type,
    get_setback_auto_off,
    get_setpoint_offset,
    get_setpoint_offsets,
    get_trv_eids,
    get_valve_entities,
    room_contributes_to_group,
    shared_device_entry,
)
from .utils.heat_source_mode import (
    find_rejected_block_sources,
    heat_source_configuration_warning,
    resolve_heat_source_mode,
)
from .utils.history_store import HistoryStore
from .utils.presence_utils import PRESENCE_AWAY, PRESENCE_HOME, is_room_vacant, presence_state
from .utils.price_utils import PriceSignal
from .utils.schedule_utils import (
    away_capped,
    away_target_temps,
    band_in_force,
    cap_to_eco,
    override_until_for_room,
    price_shifted,
    resolve_schedule_index,
    set_band_sides,
)
from .utils.sensor_utils import read_sensor_value, runs_by_itself
from .utils.temp_utils import celsius_delta_to_ha, celsius_to_ha_temp, ha_temp_to_celsius, ha_temp_unit_str

_LOGGER = logging.getLogger(__name__)

_OVERRIDE_CLEARED = {"override_heat": None, "override_cool": None, "override_until": None, "override_type": None}


def _get_area_name(hass: HomeAssistant, area_id: str) -> str:
    """Get human-readable area name from area registry."""
    try:
        area_reg = ar.async_get(hass)
        area = area_reg.async_get_area(area_id)
        return area.name if area else area_id
    except Exception:  # noqa: BLE001
        return area_id


# Per-room entity unique_id suffixes (uid = ``{DOMAIN}_{area_id}{suffix}``).
# All suffixes end differently, so a given uid maps to exactly one
# (area_id, suffix) pair — enabling unambiguous exact matching.
ROOM_ENTITY_SUFFIXES = (
    "_climate",
    "_target_temp",
    "_mode",
    "_override",
    "_climate_control",
    "_cover_auto",
    "_cover_paused",
    "_air_quality",
)
# Suffixes only valid when the room has covers configured.
COVER_ENTITY_SUFFIXES = ("_cover_auto", "_cover_paused")
# Suffixes only valid when the room has a CO2 or VOC sensor (#267).
AIR_QUALITY_ENTITY_SUFFIXES = ("_air_quality",)


def has_air_quality_sensor(room: dict) -> bool:
    """Whether a room judges its air (CO2 or VOC sensor, not outdoor) and gets the air quality entity."""
    return bool(room.get("co2_sensor") or room.get("voc_sensor")) and not room.get("is_outdoor", False)


# Device states in which a compressor can be running (fan_only and off do not run it)
_COMPRESSOR_STATES = ("heat", "cool", "heat_cool", "auto", "dry")
# hvac modes in which an AC's reading teaches the learned sensor offset (HeadOffsetTracker)
_HEAD_OFFSET_HVAC_MODES = ("heat", "cool", "heat_cool", "auto")


def _within_boost_cap(setpoint: float, cap: float | None, floor: float, hi: float | None = None) -> float:
    """A displayed heating setpoint trimmed like the sent one: to the device's cap, never below *floor* (#507).

    A *floor* at or above max_temp (*hi*) still gets the cap, the send does too (``below_max_temp``, #544).
    """
    if cap is None:
        return setpoint
    setpoint = min(setpoint, max(cap, floor))
    return cap if hi is not None and setpoint >= hi else setpoint


def _within_device_range(setpoint: float, lo: float | None, hi: float | None, cap: float | None = None) -> float:
    """A displayed direct setpoint (target + offset) within the device's min_temp/max_temp, as sent.

    At or above max_temp the send gets the device's boost cap (``below_max_temp``, #544).
    """
    if hi is not None and setpoint >= hi:
        setpoint = cap if cap is not None else hi
    if lo is not None:
        setpoint = max(setpoint, lo)
    return setpoint


def _heating_max(settings: dict) -> float:
    """The global outdoor heating limit (°C)."""
    return float(settings.get("outdoor_heating_max", DEFAULT_OUTDOOR_HEATING_MAX))


def _ac_boost_limits(devices: list[dict], direct_eids: set[str], settings: dict) -> dict[str, float]:
    """How far past the target each proportional AC may be set, as async_apply() caps it (#576, #601)."""
    slider = ac_boost_delta(settings.get("comfort_weight", 70))
    own = get_max_boosts(devices)
    return {eid: ac_boost_limit(slider, own.get(eid)) for eid in get_ac_eids(devices) if eid not in direct_eids}


def _uniform_mode(state: Any) -> str | None:
    """The mode a unit holds on the shared circuit; heat_cool/auto by what it is doing (#533)."""
    if state is None:
        return None
    if state.state in ("heat_cool", "auto"):
        action = state.attributes.get("hvac_action")
        return {"heating": "heat", "preheating": "heat", "cooling": "cool", "drying": "dry", "fan": "fan_only"}.get(
            action
        )
    return str(state.state)


def _held_off_acs(room: dict) -> set[str]:
    """ACs of a room held off since a device was switched off on the device (#637)."""
    if not (is_override_active(room) and is_override_off(room)):
        return set()
    return set(get_ac_eids(room.get("devices", [])))


def _changed_age(state: Any) -> float | None:
    """Seconds since the device's state last changed, None if HA does not tell."""
    changed = getattr(state, "last_changed", None)
    if not isinstance(changed, datetime):
        return None
    return max(0.0, time.time() - changed.timestamp())


def _setpoint_side(attr: str, state: Any, device_type: str, climate_mode: str) -> str | None:
    """Which side of the room band a device setpoint stands for: "heat", "cool" or None if unclear."""
    if attr == "target_temp_low":
        return "heat"
    if attr == "target_temp_high":
        return "cool"
    if device_type == "trv" or state.state == "heat":
        return "heat"
    if state.state in ("cool", "dry"):
        return "cool"
    action = state.attributes.get("hvac_action")
    if state.state in ("heat_cool", "auto") and action in ("heating", "preheating"):
        return "heat"
    if state.state in ("heat_cool", "auto") and action == "cooling":
        return "cool"
    if climate_mode == CLIMATE_MODE_HEAT_ONLY:
        return "heat"
    if climate_mode == CLIMATE_MODE_COOL_ONLY:
        return "cool"
    return None


def _match_room_entity(parts: str, rooms: dict) -> tuple[str, str] | None:
    """Match ``parts`` (a uid without the ``{DOMAIN}_`` prefix) to an owning room.

    Returns ``(area_id, suffix)`` when ``parts`` equals ``{area_id}{suffix}`` for
    an existing room and a known per-room suffix, else ``None``.

    Uses exact matching rather than prefix ``startswith`` so a shorter area_id
    (e.g. ``bedroom``) never falsely claims a longer room's entity
    (``bedroom_2_l_override``). (#340)
    """
    for area_id in rooms:
        for suffix in ROOM_ENTITY_SUFFIXES:
            if parts == f"{area_id}{suffix}":
                return area_id, suffix
    return None


_NO_AIR_QUALITY: dict[str, Any] = {
    "co2": None,
    "voc": None,
    "air_quality_bad": False,
    "air_quality_reason": None,
    "ventilation_active": False,
}

_NO_HUMIDITY_CONTROL: dict[str, Any] = {
    "humidity_high": False,
    "humidity_low": False,
    "humidity_ventilate": False,
    "humidity_vent_blocked": False,
    "dehumidifier_active": False,
    "humidifier_active": False,
    "ac_dry_active": False,
    "ac_dry_entities": [],
}


# Modes of a master that runs (or just ran) the cooling side
_MODE_OF_ACTION = {"heat": MODE_HEATING, "cool": MODE_COOLING}
_MASTER_COOLING_MODES = ("cool", "dry", "fan_only")


def _takes_setpoint(state: Any) -> bool:
    """Whether a climate entity takes a target temperature."""
    try:
        return bool(int(state.attributes.get("supported_features") or 0) & ClimateEntityFeature.TARGET_TEMPERATURE)
    except (TypeError, ValueError):
        return False


def _orchestrated_training_power(heat_source_plan: HeatSourcePlan) -> float:
    """Power fraction the EKF trains an orchestrated heating step with.

    Mean over the devices that actually heat. Parked devices (pf 0) used to count
    too, so an AC heating alone next to a parked TRV was booked at half its power
    and the model learned twice its heating rate.
    """
    active = [c.power_fraction for c in heat_source_plan.commands if c.active]
    return sum(active) / len(active) if active else 0.0


# Marks a room without a shared device in _observe_and_train(): it gets what it commands
_OWN_MODE = object()


class RoomMindCoordinator(DataUpdateCoordinator):
    """Central coordinator for RoomMind room data and state."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=UPDATE_INTERVAL),
        )
        self.entry = entry
        self.rooms: dict = {}
        self.outdoor_temp: float | None = None
        self.outdoor_temp_effective: float | None = None
        self.outdoor_temp_source: str = "none"
        self.outdoor_humidity: float | None = None
        self._outdoor_unavailable_cycles: int = 0
        self._outdoor_warning_sent: bool = False
        self._window_manager = WindowManager()
        self._previous_modes: dict[str, str] = {}
        self._model_manager: RoomModelManager = RoomModelManager()
        self._model_loaded = False
        self._thermal_save_count: int = 0
        self._history_store: HistoryStore | None = None
        self._history_write_count: int = 0
        self._history_rotate_count: int = 0
        self._pending_predictions: dict[str, float] = {}
        self._prediction_forecasts: dict[str, list[dict]] = {}
        self._weather_manager = WeatherManager(hass)
        self._current_q_solar: float = 0.0
        # Valve protection (anti-seize)
        self._valve_manager = ValveManager(hass)
        # Mold risk tracking
        self._mold_manager = MoldManager(hass)
        self._batteries = BatteryManager(hass)
        self._price_manager = PriceManager(hass)
        # Residual heat tracking (heating → idle transition)
        self._residual_tracker = ResidualHeatTracker()
        self._afterglow_reading = AfterglowReading()
        # Learns each room's residual scale from the afterglow after every run
        self._residual_learner = ResidualHeatLearner()
        # AC rebound charge (air pulled below the building mass while cooling)
        self._rebound_tracker = AcReboundTracker()
        # Inputs the model learned from this cycle, recorded for the analytics backtest
        self._model_inputs: dict[str, dict[str, float]] = {}
        # Offset of each AC's own sensor from the room sensor while it runs (setpoints in the device's frame)
        self._head_offsets = HeadOffsetTracker()
        # Setpoints changed on the devices themselves, taken over as an override where the room opts in (#259).
        # Kept across reloads: a setpoint sent just before one may be reported just after it.
        self.device_setpoints: DeviceSetpointTracker = hass.data.setdefault(DOMAIN, {}).setdefault(
            "device_setpoints", DeviceSetpointTracker(time.monotonic)
        )
        # EKF training accumulation
        self._ekf_training = EkfTrainingManager(self._model_manager)
        # Cover/blind automatic control
        from .managers.cover_manager import CoverManager

        self._cover_manager = CoverManager()
        self._cover_orchestrator = CoverOrchestrator(hass, self._cover_manager, self._model_manager)
        # Compressor group management (min-run / min-off protection)
        self._compressor_manager = CompressorGroupManager()
        # Refresh when a master's start delay or run-on ends (group id -> cancel)
        self._master_delay_timers: dict[str, Callable[[], None]] = {}
        # Groups whose master refused a setpoint, warned about once
        self._master_setpoint_warned: set[str] = set()
        # Rooms whose group master held back their heat last cycle (residual heat sees them idle)
        self._supply_withheld_rooms: set[str] = set()
        # AC evaporator drying (anti-odour): bounded fan run after cooling
        self._coil_dry_manager = AcCoilDryManager(hass)
        # ACs in dry while a room is too humid and needs neither heating nor cooling (#440)
        self._ac_dry = AcDryManager(hass)
        # Devices several rooms control (#276): which rooms drive each device this cycle, their shares of
        # the shared ones, and what the shared devices brought each room last cycle
        self._drivers: dict[str, list[str]] = {}
        self._shared_shares: dict[str, RoomShare] = {}
        self._delivered_modes: dict[str, str] = {}
        # The room each shared device hangs in, None when that room does not drive it; and what was
        # changed on it since the last cycle, read once for all its rooms (#259)
        self._shared_homes: dict[str, str | None] = {}
        self._shared_changes: dict[str, tuple[str | None, dict[str, tuple[float, float]]]] = {}
        self._dampers = DamperController(hass)
        self._circulation = CirculationController(hass)
        # Setpoints of climate masters from their rooms' needs, and the masters that are also a device of
        # a room: {entity: group}. Those run as a shared device the group's rooms vote on (#642)
        self._master_setpoints = MasterSetpoints(self._head_offsets)
        self._fed_masters: dict[str, str] = {}
        # {group: (direction, since)} of uniform groups whose master has rooms of its own
        self._uniform_turns: dict[str, tuple[str, float]] = {}
        self._shared = SharedDeviceController(
            hass,
            compressor=self._compressor_manager,
            head_offsets=self._head_offsets,
            held_by_group=self._held_by_uniform_group,
            group_keeps_last_mode=self._group_keeps_last_mode,
            make_controller=self._make_shared_controller,
            dry_coil=self._async_dry_shared_coil,
            dry_air=self._async_dry_shared_air,
            dampers=self._dampers,
            circulation=self._circulation,
            master_setpoints=self._master_setpoints,
        )
        # Heat source orchestration state (per room)
        self._heat_source_states: dict[str, str] = {}
        self._heat_source_schedule_blocks_cache: dict[str, dict] = {}
        self._block_source_warned: set[tuple[str, str, str, str]] = set()
        self._heat_source_config_warned: set[tuple[str, str]] = set()
        # Track which rooms already have entity platform entities registered
        self._entity_areas: set[str] = set()
        # Min-run enforcement: timestamp when current non-idle mode started
        self._mode_on_since: dict[str, float] = {}
        # When the room last went idle; a setback device stays on for a while after it (#255)
        self._idle_since: dict[str, float] = {}
        # Devices whose hvac_action is real, not the mode repeated (runs_by_itself, #692)
        self._reports_idle: set[str] = set()
        # Power of each room's last heating/cooling tick; a compressor hold keeps that run's setpoint (#452)
        self._last_run_pf: dict[str, float] = {}
        # Rooms whose previous mode no longer needs seeding from the devices (see infer_running_mode)
        self._mode_seeded: set[str] = set()
        self._outdoor_pause_shown: dict[str, str] = {}
        # Sensor dropout fallback: last valid temperature per room
        self._last_valid_temps: dict[str, tuple[float, float]] = {}  # {area_id: (celsius, monotonic_ts)}
        self.recent_temps = RecentTemps()
        # Startup guard: rooms with at least one valid temperature reading since
        # coordinator start. Full Control rooms send no device commands until then
        # (prevents the off/on bounce after HA restart while sensors are unavailable).
        # Capped at MAX_SENSOR_STALENESS after start so a never-reporting sensor
        # falls back to the same safety shutdown as a mid-operation dropout.
        self._had_valid_temp: set[str] = set()
        self._startup_ts: float = time.monotonic()
        self._startup_guard_warned: set[str] = set()
        # Out-of-range schedule block temps already warned about (#395).
        # Keyed by (area_id, field, raw value) so the coordinator's 30s cycle
        # does not flood the log with the same typo.
        self._block_temp_warned: set[tuple[str, str, str]] = set()
        # monotonic time at which the override entity seeded an override per room (#447)
        self._override_seeded_at: dict[str, float] = {}
        # area_id -> since when the house has been empty under an armed override (presence_ends_override)
        self._override_away_since: dict[str, float] = {}
        # Rooms whose devices the next cycle switches off (room climate entity set to off)
        self._rooms_to_switch_off: set[str] = set()
        # Rooms deleted in the panel: devices and last targets, switched off by the next cycle
        self._deleted_rooms_to_switch_off: dict[str, tuple[list[dict], TargetTemps]] = {}
        # Rooms off through their climate entity: their valves go back without the room target (#413)
        self._rooms_switched_off: set[str] = set()
        # Zone of no room woken for a group's master (#135), per group; switched off with the master
        self._woken_zones: dict[str, str] = {}
        # Per uniform-mode group, the way a room already started it this cycle (#533)
        self._uniform_claims: dict[str, str] = {}
        self._switch_entity_areas: set[str] = set()
        self._climate_control_switch_areas: set[str] = set()
        self._binary_sensor_entity_areas: set[str] = set()
        self._air_quality_entity_areas: set[str] = set()
        self._climate_entity_areas: set[str] = set()
        # Air quality per room (CO2/VOC with hysteresis) and the ventilation RoomMind runs for it (#267)
        self._air_quality = AirQualityTracker()
        self._ventilation = VentilationController(hass)
        # Humidity limits per room and the dehumidifiers/humidifiers RoomMind runs (#518, #526)
        self._humidity = HumidityTracker()
        self._humidity_devices = VentilationController(
            hass,
            label="Humidity device",
            min_run_s=HUMIDITY_DEVICE_MIN_RUN_MINUTES * 60,
            min_off_s=HUMIDITY_DEVICE_MIN_OFF_MINUTES * 60,
        )
        self._humidity_vent_rooms_saved: list[str] = []
        self._solar_sensors = SolarSensorManager(hass)
        self._room_solar: dict[str, RoomSolar] = {}
        # Room fans RoomMind runs while it heats or cools the room (#266)
        self._room_fan = RoomFanTracker()
        self._room_fans = VentilationController(
            hass,
            label="Room fan",
            min_run_s=ROOM_FAN_MIN_RUN_MINUTES * 60,
            min_off_s=ROOM_FAN_MIN_OFF_MINUTES * 60,
        )
        # Per-entity cache of schedule blocks; fallback when schedule.get_schedule fails (#308)
        self._schedule_blocks_cache: dict[str, dict] = {}
        # Entity platform callbacks, set by platform async_setup_entry
        self.async_add_entities: Any = None
        self.async_add_switch_entities: Any = None
        self.async_add_climate_entities: Any = None
        self.async_add_binary_sensor_entities: Any = None

    async def _async_update_data(self) -> dict:
        """Fetch and compute state for all rooms.

        This is the central loop that:
        1. Reads current temperatures from sensor entities
        2. Evaluates active schedule for each room
        3. Determines heating/cooling action per room
        4. Applies climate control commands
        5. Returns state dict consumed by sensor entities
        """
        store = self.hass.data[DOMAIN]["store"]
        stored_rooms = store.get_rooms()
        rooms = rooms_with_area(self.hass, stored_rooms)

        # Read outdoor sensors from global settings
        settings = store.get_settings()
        outdoor_sensor_id = settings.get("outdoor_temp_sensor")
        raw_outdoor = read_sensor_value(self.hass, outdoor_sensor_id, "global", "outdoor temperature")
        self.outdoor_temp = (
            ha_temp_to_celsius(self.hass, raw_outdoor, entity_id=outdoor_sensor_id) if raw_outdoor is not None else None
        )
        self.outdoor_humidity = read_sensor_value(
            self.hass, settings.get("outdoor_humidity_sensor"), "global", "outdoor humidity"
        )

        # Effective outdoor temperature: sensor → weather entity → none.
        # The EKF must not train with a degenerate fallback (e.g. room temp);
        # see _async_process_room where this gates EKF updates.
        self.outdoor_temp_effective, self.outdoor_temp_source = self._resolve_outdoor_temp(settings)
        self._update_outdoor_unavailable_notification(settings)

        # Load compressor groups from settings (every cycle, cheap)
        self._compressor_manager.load_groups(settings.get("compressor_groups", []))
        self._uniform_claims.clear()
        self._seed_uniform_modes()

        # Load thermal model and valve actuation data from store (once)
        if not self._model_loaded:
            thermal_data = store.get_thermal_data()
            if thermal_data:
                self._model_manager = RoomModelManager.from_dict(thermal_data)
                self._ekf_training._model_manager = self._model_manager
                self._cover_orchestrator._model_manager = self._model_manager
            self._valve_manager.load_actuation_data(settings.get("valve_last_actuation", {}))
            self._coil_dry_manager.load_state(settings.get("coil_dry_state", {}))
            self._ac_dry.load_state(settings.get("ac_dry_state", {}))
            self._head_offsets.load_state(settings.get("ac_head_offsets", {}))
            setback_limits.load_state(settings.get("setback_limits", {}), self.hass.config.units.temperature_unit)
            self._ventilation.load_state(settings.get("ventilation_state", {}))
            self._humidity_devices.load_state(settings.get("humidity_device_state", {}))
            self._humidity.load_venting_rooms(settings.get("humidity_vent_rooms", []))
            self._humidity_vent_rooms_saved = self._humidity.vented_rooms()
            self._solar_sensors.load_state(settings.get("solar_sensor_state", {}))
            self._room_fans.load_state(settings.get("room_fan_state", {}))
            self._dampers.load_state(settings.get("held_dampers"))
            self._circulation.load_state(settings.get("circulating_devices"))
            self._mold_manager.load_state(settings.get("mold_notify_state", {}))
            self._batteries.load_state(settings.get("battery_notify_state", {}))
            self._batteries.load_low_state(settings.get("battery_low"))
            self._model_loaded = True

        # Initialize history store (once)
        if self._history_store is None:
            self._history_store = HistoryStore(self.hass.config.path(".storage/roommind_history"))

        room_states: dict[str, dict] = {}

        # Read weather forecast and electricity price once for all rooms
        outdoor_forecast = await self._weather_manager.async_read_forecast(settings)
        await self._price_manager.async_update(settings, self._async_load_price_history)

        # Update cover orchestrator with cloud forecast for solar trajectory prediction
        self._cover_orchestrator.set_cloud_series(WeatherManager.extract_cloud_series(outdoor_forecast))

        # Compute solar irradiance once per cycle
        cloud_coverage = None
        weather_entity = settings.get("weather_entity")
        if weather_entity:
            ws = self.hass.states.get(weather_entity)
            if ws:
                cloud_coverage = ws.attributes.get("cloud_coverage")
        self._current_q_solar = compute_q_solar_norm(
            self.hass.config.latitude,
            self.hass.config.longitude,
            time.time(),
            cloud_coverage,
        )

        await self._async_switch_resting_rooms_off(stored_rooms, rooms, settings)
        await self._async_switch_deleted_rooms_off(settings)
        rooms = self._assign_shared_devices(rooms, settings)
        for area_id, room in rooms.items():
            # Live, not this cycle's snapshot: an area or room deleted while the cycle awaited another room
            if not rooms_with_area(self.hass, {area_id: room}) or store.get_room(area_id) is None:
                continue
            try:
                room_state = await self._async_process_room(room, settings, outdoor_forecast)
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Room '%s': processing failed, skipping", area_id)
                continue
            if not self._room_still_runs(area_id):
                continue
            room_states[area_id] = room_state

        await self._async_control_shared_devices(room_states, rooms, settings)
        await self._async_reconcile_ventilation(settings, room_states)
        await self._async_reconcile_humidity_devices(settings, room_states)
        await self._async_reconcile_room_fans(settings, room_states)
        await self._async_check_batteries(rooms, settings, room_states)

        # Control master devices based on aggregate room demand
        await self._async_control_master_devices(room_states, rooms, settings)
        # Against the live config, not this cycle's snapshot: a save during the cycle released
        # a valve the snapshot may just have pinned again
        try:
            await async_release_orphaned_valves(
                self.hass, configured_valves(rooms_with_area(self.hass, store.get_rooms()))
            )
        except Exception:  # noqa: BLE001
            _LOGGER.warning("Releasing unconfigured valves failed", exc_info=True)

        await self._async_record_recent_temps(room_states)

        # Record to history store (throttled)
        learning_disabled = set(settings.get("learning_disabled_rooms", []))
        self._history_write_count += 1
        if self._history_write_count >= HISTORY_WRITE_CYCLES and self._history_store:
            self._history_write_count = 0
            # From the forecast slot where there is one: an Octopus event entity's state is a time
            price_now = self._price_manager.signal.price_at(time.time()) if self._price_manager.signal else None
            flow_temp = self._read_flow_temp(settings)
            for area_id, rs in room_states.items():
                if area_id in learning_disabled:
                    continue
                room_config = rooms.get(area_id, {})
                current_temp = rs.get("current_temp")
                mode = rs.get("mode", MODE_IDLE)
                target_temp = rs.get("target_temp")
                # Use the prediction made *last* write cycle for the
                # current timestamp — this compares "what the model
                # predicted would happen" vs "what actually happened".
                predicted = self._pending_predictions.pop(area_id, None)
                try:
                    await self.hass.async_add_executor_job(
                        self._history_store.record,
                        area_id,
                        {
                            "room_temp": rs.get("current_temp_raw", current_temp),
                            "outdoor_temp": self.outdoor_temp_effective,
                            "target_temp": target_temp,
                            "mode": mode,
                            "predicted_temp": predicted,
                            "window_open": rs.get("window_open", False),
                            "heating_power": rs.get("heating_power", 0),
                            "solar_irradiance": round(self._current_q_solar, 3),
                            "blind_position": rs.get("blind_position"),
                            "cover_reason": rs.get("cover_reason", ""),
                            "device_setpoint": rs.get("device_setpoint"),
                            "occupancy": rs.get("q_occupancy", 0.0) > 0,
                            "humidity": rs.get("current_humidity"),
                            "heat_target": rs.get("heat_target"),
                            "cool_target": rs.get("cool_target"),
                            "target_reason": rs.get("target_reason", ""),
                            "mold_boost": rs.get("mold_boost") or "",
                            "price": price_now if price_now is not None else "",
                            "price_level": rs.get("price_level") or "",
                            # Signed like the heat side; a cool-only room moves its cool side the other way
                            "price_shift": (rs.get("price_shift_heat") or -(rs.get("price_shift_cool") or 0.0)) or "",
                            "co2": rs.get("co2"),
                            **self._model_inputs.get(area_id, {}),
                            "flow_temp": flow_temp if self._shows_flow_temp(room_config) else None,
                        },
                    )
                except Exception:  # noqa: BLE001
                    _LOGGER.warning("History record failed for '%s'", area_id)
                # Compute prediction for the *next* write cycle (~3 min ahead)
                if (
                    current_temp is not None
                    and self.outdoor_temp_effective is not None
                    and not room_config.get("is_outdoor", False)
                ):
                    try:
                        is_window_open = rs.get("window_open", False)
                        if is_window_open:
                            raw_pred = self._model_manager.predict_window_open(
                                area_id,
                                current_temp,
                                self.outdoor_temp_effective,
                                3.0,
                            )
                        else:
                            model = self._model_manager.get_model(area_id)
                            hp = rs.get("heating_power", 100) / 100.0
                            Q = (
                                hp * model.Q_heat
                                if mode == "heating"
                                else (-hp * model.Q_cool if mode == "cooling" else 0.0)
                            )
                            raw_pred = model.predict(
                                current_temp,
                                self.outdoor_temp_effective,
                                Q,
                                3.0,
                                q_solar=(
                                    self._current_q_solar * rs.get("shading_factor", 1.0)
                                    if rs.get("solar_input") is None
                                    else rs["solar_input"]
                                ),
                                q_rebound=mean_rebound(
                                    self._rebound_tracker.get_charge(area_id), model.cooling_drive(Q), 3.0
                                ),
                            )
                        # Sanity clamp: prevent unrealistic jumps in one prediction step
                        clamped = max(
                            current_temp - MAX_PREDICTION_DELTA, min(current_temp + MAX_PREDICTION_DELTA, raw_pred)
                        )
                        self._pending_predictions[area_id] = round(clamped, 2)
                    except Exception:  # noqa: BLE001
                        pass

        # Save thermal data periodically
        self._thermal_save_count += 1
        if self._thermal_save_count >= THERMAL_SAVE_CYCLES:
            self._thermal_save_count = 0
            self._note_confidence_days(room_states)
            await store.async_save_thermal_data(self._model_manager.to_dict())

        # Rotate history periodically
        self._history_rotate_count += 1
        if self._history_rotate_count >= HISTORY_ROTATE_CYCLES and self._history_store:
            self._history_rotate_count = 0
            for area_id in rooms:
                try:
                    await self.hass.async_add_executor_job(self._history_store.rotate, area_id)
                except Exception:  # noqa: BLE001
                    _LOGGER.warning("History rotation failed for '%s'", area_id)

        # Valve protection: finish active cycles (runs every tick, cheap).
        # Pass a {eid: devices[]} map so idle_action is respected when the
        # cycle closes (idle_action="low" TRVs stay awake instead of being
        # hard-turned-off).
        await self._valve_manager.async_finish_cycles(build_rooms_devices_map(rooms))

        # Valve protection: check for stale valves (throttled)
        if self._valve_manager.should_run_cycle_check():
            await self._valve_manager.async_check_and_cycle(rooms, settings)

        # Persist valve actuation timestamps (piggyback on thermal save cycle)
        if self._valve_manager.actuation_dirty and self._thermal_save_count == 0:
            await store.async_save_settings({"valve_last_actuation": self._valve_manager.get_actuation_data()})
            self._valve_manager.actuation_dirty = False

        # Against every stored room: a resting room keeps what it learned (#494)
        self._head_offsets.prune(
            set(build_rooms_devices_map(stored_rooms))
            | {shared_offset_key(eid, a) for a, r in stored_rooms.items() for eid in get_all_entity_ids(r["devices"])}
            | {
                shared_offset_key(group.master_entity, a)
                for group in self._compressor_manager.get_groups().values()
                if group.setpoint_from_rooms
                for a in stored_rooms
            }
        )
        self._mold_manager.prune(set(stored_rooms))
        if self._mold_manager.dirty:
            await store.async_save_settings({"mold_notify_state": self._mold_manager.get_state()})
            self._mold_manager.dirty = False
        self._batteries.prune(set(build_rooms_devices_map(stored_rooms)))
        if self._batteries.dirty:
            await store.async_save_settings(
                {"battery_notify_state": self._batteries.get_state(), "battery_low": self._batteries.get_low_state()}
            )
            self._batteries.dirty = False
        self.device_setpoints.prune(set(build_rooms_devices_map(stored_rooms)))
        setback_limits.prune(set(build_rooms_devices_map(stored_rooms)))
        if setback_limits.dirty:
            await store.async_save_settings({"setback_limits": setback_limits.get_state()})
            setback_limits.dirty = False
        boost_limits.prune(set(build_rooms_devices_map(stored_rooms)))
        # Persist learned AC sensor offsets (piggyback on thermal save cycle)
        if self._head_offsets.dirty and self._thermal_save_count == 0:
            await store.async_save_settings({"ac_head_offsets": self._head_offsets.get_state()})
            self._head_offsets.dirty = False

        # Coil dry: drop state for devices no longer configured anywhere
        self._coil_dry_manager.prune(set(build_rooms_devices_map(stored_rooms)))

        # Persist coil dry state on change — a 20 min run is far shorter than
        # the 15 min thermal save cycle, so this must not piggyback on it.
        if self._coil_dry_manager.state_dirty:
            await store.async_save_settings({"coil_dry_state": self._coil_dry_manager.get_state()})
            self._coil_dry_manager.state_dirty = False
        await self._ac_dry.async_release_unconfigured(
            set(build_rooms_devices_map(stored_rooms)), send=settings.get("climate_control_active", True)
        )
        if self._ac_dry.state_dirty:
            await store.async_save_settings({"ac_dry_state": self._ac_dry.get_state()})
            self._ac_dry.state_dirty = False

        # Sun sensors: a calibration, a new sensor or a found position is saved at once,
        # the learned profile with the thermal data
        self._solar_sensors.prune(set(stored_rooms))
        if self._solar_sensors.dirty or (self._solar_sensors.learned and self._thermal_save_count == 0):
            await store.async_save_settings({"solar_sensor_state": self._solar_sensors.get_state()})
            self._solar_sensors.dirty = False
            self._solar_sensors.learned = False

        self.rooms = room_states
        return {"rooms": room_states}

    def _read_room_sensors(
        self,
        room: dict,
        area_id: str,
    ) -> tuple[float | None, float | None, float | None, bool]:
        """Read temperature and humidity sensors for a room.

        Returns (current_temp, current_temp_raw, current_humidity, has_external_sensor).
        """
        temp_sensor_id = room.get("temperature_sensor")
        has_external_sensor = bool(temp_sensor_id)

        raw_temp = read_sensor_value(self.hass, temp_sensor_id, area_id, "temperature")
        current_temp = (
            ha_temp_to_celsius(self.hass, raw_temp, entity_id=temp_sensor_id) if raw_temp is not None else None
        )

        # Fallback: read current_temperature from first thermostat/AC if no external sensor
        if current_temp is None and not has_external_sensor:
            raw_dev = self._read_device_temp(room)
            current_temp = ha_temp_to_celsius(self.hass, raw_dev) if raw_dev is not None else None

        # --- Sensor dropout fallback: use cached temp if fresh enough ---
        current_temp_raw = current_temp  # preserve original for EKF/history

        if current_temp is not None:
            self._last_valid_temps[area_id] = (current_temp, time.monotonic())
            self._had_valid_temp.add(area_id)
        elif area_id in self._last_valid_temps:
            cached_temp, cached_ts = self._last_valid_temps[area_id]
            if time.monotonic() - cached_ts < MAX_SENSOR_STALENESS:
                current_temp = cached_temp
                _LOGGER.debug(
                    "Room '%s': sensor unavailable, using cached temp %.1f°C (age %.0fs)",
                    area_id,
                    cached_temp,
                    time.monotonic() - cached_ts,
                )
            else:
                del self._last_valid_temps[area_id]

        current_humidity = read_sensor_value(self.hass, room.get("humidity_sensor"), area_id, "humidity")

        return current_temp, current_temp_raw, current_humidity, has_external_sensor

    def _resolve_outdoor_temp(self, settings: dict) -> tuple[float | None, str]:
        """Return (temp, source) for the current cycle.

        Source is one of:
          - "sensor": primary outdoor_temp_sensor delivered a value
          - "weather": weather_entity attribute "temperature" delivered a value
          - "none": neither source available

        ``self.outdoor_temp`` remains the raw sensor reading for diagnostics;
        the result of this method is stored in ``self.outdoor_temp_effective``
        and is the canonical value all consumers (EKF, MPC, cover, heat-source,
        analytics, mold) use. EKF training is gated on a non-None effective
        temperature so the filter never trains with a degenerate fallback
        (e.g. room temp), which would cause the alpha state to drift to the
        upper bound — see #301.
        """
        if self.outdoor_temp is not None:
            return self.outdoor_temp, "sensor"

        weather_eid = settings.get("weather_entity") or ""
        if weather_eid:
            ws = self.hass.states.get(weather_eid)
            if ws is not None and ws.state not in ("unavailable", "unknown"):
                temp_attr = ws.attributes.get("temperature")
                if isinstance(temp_attr, (int, float)) and not isinstance(temp_attr, bool):
                    converted = ha_temp_to_celsius(self.hass, float(temp_attr), entity_id=weather_eid)
                    if converted is not None:
                        return converted, "weather"

        return None, "none"

    def _update_outdoor_unavailable_notification(self, settings: dict) -> None:
        """Track consecutive cycles without a valid outdoor temperature.

        After OUTDOOR_UNAVAILABLE_NOTIFY_CYCLES (default 60 ≈ 30 min) raise a
        single HA persistent notification informing the user that EKF training
        is paused. The notification clears as soon as a valid outdoor source
        returns. Suppressed entirely when the user disables it via the
        ``outdoor_unavailable_notify`` global setting.
        """
        if self.outdoor_temp_effective is not None:
            self._outdoor_unavailable_cycles = 0
            if self._outdoor_warning_sent:
                self._outdoor_warning_sent = False
                async_dismiss_notification(self.hass, OUTDOOR_UNAVAILABLE_NOTIFICATION_ID)
            return

        self._outdoor_unavailable_cycles += 1

        if self._outdoor_warning_sent:
            return
        if self._outdoor_unavailable_cycles < OUTDOOR_UNAVAILABLE_NOTIFY_CYCLES:
            return
        if not settings.get("outdoor_unavailable_notify", True):
            return

        sensor_id = settings.get("outdoor_temp_sensor") or "(not configured)"
        weather_eid = settings.get("weather_entity") or "(not configured)"
        message = (
            "RoomMind gets no outdoor temperature, so learning is paused in every "
            "room until one arrives again.\n\n"
            f"• Outdoor sensor: `{sensor_id}`\n"
            f"• Weather entity: `{weather_eid}`\n\n"
            "Check that the sensor reports values, or set a weather forecast in "
            "RoomMind under Settings › Sensors & data sources."
        )
        _LOGGER.warning(
            "Outdoor temperature unavailable for %d cycles — EKF learning paused",
            self._outdoor_unavailable_cycles,
        )
        async_create_notification(
            self.hass,
            message,
            title="RoomMind: no outdoor temperature",
            notification_id=OUTDOOR_UNAVAILABLE_NOTIFICATION_ID,
        )
        self._outdoor_warning_sent = True

    async def _evaluate_mold_risk(
        self,
        area_id: str,
        room: dict,
        current_temp: float | None,
        current_humidity: float | None,
        settings: dict,
    ) -> tuple[str, float | None, float | None, bool, float]:
        """Evaluate mold risk for a room.

        Returns (mold_risk_level, mold_surface_rh, mold_surface_temp,
                 mold_prevention_active, mold_prevention_delta).
        """
        mold = await self._mold_manager.evaluate(
            area_id,
            _get_area_name(self.hass, area_id),
            current_temp,
            current_humidity,
            self.outdoor_temp_effective,
            settings,
            celsius_delta_to_ha_fn=lambda d: celsius_delta_to_ha(self.hass, d),  # type: ignore[misc]
            ha_temp_unit_str_fn=lambda: ha_temp_unit_str(self.hass),  # type: ignore[misc]
            can_heat=get_can_heat_cool(
                room, acs_can_heat=check_acs_can_heat(self.hass, room, outdoor_heating_max=_heating_max(settings))
            )[0],
        )
        return (
            mold.risk_level,
            mold.surface_rh,
            mold.surface_temp,
            mold.prevention_active,
            mold.prevention_delta,
        )

    def note_override_seed(self, area_id: str) -> None:
        """Mark an override just seeded by switching the override entity on.

        Until the caller's real targets arrive (or the grace period ends) the seed
        is not evaluated: an override lifts the outdoor gate, so acting on a
        placeholder band can start the AC against it (#447). In memory only.
        """
        self._override_seeded_at[area_id] = time.monotonic()

    def clear_override_seed(self, area_id: str) -> None:
        """Forget the seed marker: the override now holds values the user chose."""
        self._override_seeded_at.pop(area_id, None)

    def is_override_seed_pending(self, area_id: str) -> bool:
        """Return True while a fresh seed is still masked (read-only, unlike the masking itself)."""
        seeded_at = self._override_seeded_at.get(area_id)
        return seeded_at is not None and time.monotonic() - seeded_at < OVERRIDE_TURN_ON_REFRESH_DELAY_S

    def _without_pending_override_seed(self, room: dict) -> dict:
        """Return *room* as if no override existed while a fresh seed is pending."""
        area_id = room.get("area_id", "unknown")
        seeded_at = self._override_seeded_at.get(area_id)
        if seeded_at is None:
            return room
        if time.monotonic() - seeded_at >= OVERRIDE_TURN_ON_REFRESH_DELAY_S:
            del self._override_seeded_at[area_id]
            return room
        return {**room, "override_heat": None, "override_cool": None, "override_until": None, "override_type": None}

    def _end_override_when_everyone_left(self, room: dict, settings: dict) -> dict:
        """End the override once the house has been empty for a while (presence_ends_override).

        Only leaving ends it: the override is armed once someone was home while it
        ran (``override_home_seen``, persisted, so leaving while HA was off counts),
        so one set from away survives the empty house and the arrival. Unknown
        presence counts as home and restarts the wait. Returns the room without the
        override for this cycle, the store is cleared in the background.
        """
        area_id = room.get("area_id", "unknown")
        if not is_override_active(room) or room.get("ignore_presence", False):
            self._override_away_since.pop(area_id, None)
            return room
        state = presence_state(self.hass, room, settings)
        if state != PRESENCE_AWAY:
            self._override_away_since.pop(area_id, None)
            if state == PRESENCE_HOME and not room.get("override_home_seen", False):
                self.hass.async_create_task(
                    self.hass.data[DOMAIN]["store"].async_update_room(area_id, {"override_home_seen": True})
                )
                return {**room, "override_home_seen": True}
            return room
        if presence_override_mode(settings) != PRESENCE_OVERRIDE_END or not room.get("override_home_seen", False):
            self._override_away_since.pop(area_id, None)
            return room
        now = time.time()
        away_since = self._override_away_since.setdefault(area_id, now)
        if now - away_since < PRESENCE_OVERRIDE_END_DELAY_S:
            return room
        del self._override_away_since[area_id]
        _LOGGER.info("Room '%s': everyone left, the temporary temperature ends", area_id)
        self.hass.async_create_task(self._async_end_override_if_unchanged(area_id, room))
        return {**room, **_OVERRIDE_CLEARED, "override_home_seen": False}

    async def _async_end_override_if_unchanged(self, area_id: str, held: dict) -> None:
        """Clear the override that ended, unless one was set or changed since the cycle read the room."""
        store = self.hass.data[DOMAIN]["store"]
        current = store.get_room(area_id)
        if current is None or any(current.get(k) != held.get(k) for k in _OVERRIDE_CLEARED):
            return
        await store.async_update_room(area_id, dict(_OVERRIDE_CLEARED))

    # ------------------------------------------------------------------
    # Devices serving several rooms (#276)
    # ------------------------------------------------------------------

    def _assign_shared_devices(self, rooms: dict[str, dict], settings: dict) -> dict[str, dict]:
        """Note which rooms drive which device; every room of a shared one sees the same device settings.

        Those of the room the device hangs in, else of the first room: with one entry per room a
        setpoint mode or idle action would change with the room that happens to lead.
        """
        self._shared_shares.clear()
        self._shared_homes.clear()
        self._shared_changes.clear()
        self._drivers = device_drivers(rooms) if settings.get("climate_control_active", True) else {}
        self._fed_masters = {
            group.master_entity: gid
            for gid, group in self._compressor_manager.get_groups().items()
            if group.master_domain == "climate" and group.master_entity in self._drivers
        }
        shared = {eid: areas for eid, areas in self._drivers.items() if self._is_shared(eid)}
        self._shared.prune(set(shared))
        if not shared:
            return rooms
        entries: dict[str, dict] = {}
        for eid, areas in shared.items():
            home = entity_area_id(self.hass, eid)
            self._shared_homes[eid] = home if home in areas else None
            source = rooms[home if home in areas else areas[0]]
            entries[eid] = next(d for d in source["devices"] if d.get("entity_id") == eid)
        result: dict[str, dict] = {}
        for area_id, room in rooms.items():
            devices = [shared_device_entry(d, entries.get(d.get("entity_id", ""))) for d in room.get("devices", [])]
            result[area_id] = (
                room
                if devices == room.get("devices", [])
                else {**room, "devices": devices, "heating_system_type": get_room_heating_system_type(devices)}
            )
        return result

    def _is_shared(self, eid: str) -> bool:
        """Several rooms decide on the device: they all control it, or it runs the boiler for a group's rooms."""
        return len(self._drivers.get(eid, ())) > 1 or eid in self._fed_masters

    def _shared_eids(self, area_id: str, room: dict) -> frozenset[str]:
        """The room's devices that other rooms control as well."""
        return frozenset(
            eid
            for eid in get_all_entity_ids(room.get("devices", []))
            if self._is_shared(eid) and area_id in self._drivers[eid]
        )

    def _driven_elsewhere(self, area_id: str, room: dict) -> frozenset[str]:
        """Devices this room only watches while another room controls them."""
        return frozenset(
            eid
            for eid in get_all_entity_ids(room.get("devices", []))
            if (areas := self._drivers.get(eid)) and area_id not in areas
        )

    @staticmethod
    def _without_devices(room: dict, eids: frozenset[str]) -> dict:
        if not eids:
            return room
        return {**room, "devices": [d for d in room.get("devices", []) if d.get("entity_id") not in eids]}

    def _shared_vote(self, eid: str, *, room: dict, **kwargs: Any) -> RoomVote:
        vote = room_vote(eid, room=room, **kwargs)
        if self._only_feeds(eid, room):
            # Its own valve ends the heat, however long the boiler runs for the others, and asks through the group
            return replace(vote, mode=MODE_IDLE, too_warm=None, too_cold=None, self_regulated=False)
        return vote

    def _only_feeds(self, eid: str, room: dict) -> bool:
        """The room's thermostat runs the boiler, but the heat comes through a group unit of the room."""
        group = self._compressor_manager.get_groups().get(self._fed_masters.get(eid, ""))
        return group is not None and bool(set(group.members) & set(get_all_entity_ids(room.get("devices", []))))

    def _shared_coil_drying(self, eids: frozenset[str]) -> bool:
        return any(o.coil_dry.skip_ekf_training for eid in eids if (o := self._shared.outcomes.get(eid)))

    def _shared_air_drying(self, eids: frozenset[str], delivered_mode: str) -> bool:
        return any(
            o.circulating or o.ac_dry.active or (o.ac_dry.settling and delivered_mode == MODE_IDLE)
            for eid in eids
            if (o := self._shared.outcomes.get(eid))
        )

    def _make_shared_controller(self, device_room: dict, settings: dict, **kwargs: Any) -> MPCController:
        return MPCController(
            self.hass,
            device_room,
            model_manager=self._model_manager,
            outdoor_temp=self.outdoor_temp_effective,
            settings=settings,
            heating_system_type=get_room_heating_system_type(device_room["devices"]),
            device_setpoints=self.device_setpoints,
            **kwargs,
        )

    async def _async_dry_shared_coil(
        self,
        eid: str,
        device_room: dict,
        settings: dict,
        decision: SharedDecision,
        *,
        forced_on: set[str],
        conflicts: frozenset[str],
        exclude: set[str],
        group_rests: bool,
    ) -> CoilDryRoomResult:
        """Coil drying once for the device, not once per room: an idle room would end the others' run."""
        held_off = {
            e
            for share in self._shared_shares.values()
            if decision.force_off and eid in share.votes
            for e in _held_off_acs(share.room)
        }
        return await self._coil_dry_manager.async_process_room(
            area_id=eid,
            room=device_room,
            settings=settings,
            mode=decision.mode,
            commandable=True,
            compressor_forced_on=forced_on,
            compressor_forced_off=set(),
            exclude_eids=exclude | held_off,
            force_off=decision.force_off,
            can_activate=self._compressor_manager.check_can_activate,
            group_conflicts={eid: conflicts} if conflicts else {},
            drying_eids={eid} if self._ac_dry.is_running(eid) else set(),
            # The group stops its main device its own way
            stays_off_eids={eid} if group_rests else set(),
        )

    async def _async_dry_shared_air(
        self,
        eid: str,
        device: dict,
        voting: list[RoomShare],
        settings: dict,
        decision: SharedDecision,
        *,
        forced_on: set[str],
        blocked: set[str],
    ) -> AcDryRoomResult:
        """Dry for the most humid room, down to the point where the first of all rooms gets too cool."""
        shares = voting or [s for s in self._shared_shares.values() if eid in s.votes]
        if not shares:
            return AcDryRoomResult()
        humid = next(
            (
                s
                for s in shares
                if s.too_humid and s.room.get("ac_dry_enabled", True) and not self._shared.cut_off(s.room, eid)
            ),
            None,
        )
        # Dry enough now: the room the run began for says when it may end
        limited = [s for s in shares if s.room.get("humidity_max") and s.room.get("ac_dry_enabled", True)]
        began = next((s for s in shares if s.area_id == self._shared.dry_lead.get(eid)), None)
        lead = humid or began or (limited or shares)[0]
        if humid is not None:
            self._shared.dry_lead[eid] = humid.area_id
        margins = []
        for share in shares:
            heat = share.controller.direct_target(MODE_HEATING, share.targets.heat) if share.targets.heat else None
            stop = dry_stop_temp(heat, share.targets.cool, share.room.get("climate_mode", "auto"))
            if share.temp is not None and stop is not None:
                margins.append((share.temp - stop, share.temp, stop))
        coolest = min(margins, default=None)
        return await self._async_process_ac_dry(
            eid,
            {**lead.room, "devices": [device]},
            settings,
            lead.controller,
            lead.targets,
            mode=decision.mode,
            too_humid=humid is not None,
            has_external_sensor=lead.has_sensor,
            climate_active=True,
            waiting_for_data=False,
            window_open=decision.window_open,
            force_off=decision.force_off,
            current_temp=coolest[1] if coolest else None,
            compressor_forced_on=forced_on,
            blocked_eids=blocked,
            stop_temp=coolest[2] if coolest else None,
        )

    async def _async_control_shared_devices(
        self, room_states: dict[str, dict], rooms: dict[str, dict], settings: dict
    ) -> None:
        """One command per shared device from what all its rooms want, then the rooms' states follow it."""
        store = self.hass.data[DOMAIN]["store"]
        for eid, areas in self._drivers.items():
            if not self._is_shared(eid):
                continue
            shares = [s for a in areas if a in room_states and (s := self._shared_shares.get(a)) and eid in s.votes]
            missing = {
                a: get_dampers(room.get("devices", []), eid)
                for a in areas
                if a not in room_states and (room := store.get_room(a)) is not None
            }
            cycling = self._valve_manager.is_entity_cycling(eid)
            group = self._compressor_manager.get_groups().get(self._fed_masters.get(eid, ""))
            fed, wake = None, None
            turned: dict[str, str] = {}
            if group is not None:
                fed = self._fed_votes(group, shares, room_states, rooms, settings)
                turned = self._bind_to_uniform_group(group, shares)
                wake = partial(self._async_wake_for_fed_master, group, room_states, rooms)
            try:
                outcome = await self._shared.async_run(
                    eid,
                    shares,
                    missing,
                    settings,
                    outdoor_heating_max=_heating_max(settings),
                    startup_ts=self._startup_ts,
                    starting_up=time.monotonic() - self._startup_ts < MAX_SENSOR_STALENESS,
                    exclude=cycling,
                    fed=fed,
                    group=group,
                    group_rests=group is not None and self._group_rests_master(group),
                    before_start=wake,
                )
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Shared device '%s': control failed, skipping", eid)
                continue
            if outcome is None:
                continue
            try:
                self._follow_shared_device(eid, shares, outcome, room_states)
                if group is not None:
                    self._show_uniform_wait(group, turned, room_states)
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Shared device '%s': room states not updated", eid)
        await self._async_settle_dampers(store)
        await self._async_settle_circulation(store)

    async def _async_settle_circulation(self, store: Any) -> None:
        """Stop fans of devices that no longer serve several rooms and remember the running ones."""
        shared = {eid for eid in self._drivers if self._is_shared(eid)}
        await self._circulation.async_release(set(self._drivers), shared, time.time())
        if self._circulation.dirty:
            await store.async_save_settings({"circulating_devices": self._circulation.get_state()})
            self._circulation.dirty = False

    def dampers_diagnostics(self) -> dict[str, dict[str, Any]]:
        return self._dampers.diagnostics()

    async def async_release_shared(self) -> None:
        """Without RoomMind nobody opens a closed damper or stops the fan; a reload goes on from there."""
        await self._circulation.async_release(set(), set(), time.time())
        await self._dampers.async_release(set(), time.time())

    async def _async_settle_dampers(self, store: Any) -> None:
        """Open the dampers no shared device uses any more and remember the closed ones."""
        used = {
            damper
            for eid, areas in self._drivers.items()
            if self._is_shared(eid)
            for area_id in areas
            for damper in get_dampers((store.get_room(area_id) or {}).get("devices", []), eid)
        }
        try:
            await self._dampers.async_release(used, time.time())
        except Exception:  # noqa: BLE001
            _LOGGER.warning("Opening released dampers failed", exc_info=True)
        if self._dampers.dirty:
            await store.async_save_settings({"held_dampers": self._dampers.get_state()})
            self._dampers.dirty = False

    def _follow_shared_device(
        self, eid: str, shares: list[RoomShare], outcome: SharedOutcome, room_states: dict[str, dict]
    ) -> None:
        if outcome.decision.mode == MODE_HEATING and eid not in {
            e for s in shares for e in s.room.get("valve_protection_exclude", [])
        }:
            self._valve_manager.record_heating([e for e in [eid] if e in get_trv_eids(shares[0].room["devices"])])
        for share in shares:
            self._show_shared_device(room_states[share.area_id], share, eid, outcome)

    def _show_shared_device(self, rs: dict, share: RoomShare, eid: str, outcome: SharedOutcome) -> None:
        """Bring a room's live state in line with what its shared device does."""
        vote = share.votes[eid]
        decision = outcome.decision
        only_shared = all(e in share.votes for e in get_all_entity_ids(share.room.get("devices", [])))
        shut = outcome.openings.get(share.area_id, 1.0) < DAMPER_SHUT
        running: str | None = MODE_IDLE if shut else outcome.running
        served = not shut and decision.mode != MODE_IDLE
        served = served and (vote.mode == decision.mode or decision.lead == share.area_id)
        if not served:
            rs.setdefault("shared_idle_devices", []).append(eid)
        if only_shared:
            rs["commanded_mode"] = decision.mode if served else MODE_IDLE
        if share.has_sensor and (only_shared or rs["mode"] == MODE_IDLE) and not self._only_feeds(eid, share.room):
            rs["mode"] = running
            power = decision.power_fraction if decision.mode != MODE_IDLE else MIN_POWER_FRACTION
            rs["heating_power"] = round(power * 100) if running != MODE_IDLE else 0
            rs["device_setpoint"] = self._shown_setpoint(eid) if running != MODE_IDLE else None
        if rs.get("preheat") and decision.mode != rs["preheat"]["mode"]:
            rs["preheat"] = None
        if outcome.protection is not None and not rs["compressor_protection_active"] and vote.abstain is None:
            rs["compressor_protection_active"] = True
            rs["compressor_protection_reason"], rs["compressor_protection_until"] = outcome.protection
        if outcome.wanted is not None and vote.mode == outcome.wanted:
            # Held by its group's common mode: the wish still counts for turning the group (#533)
            rs["group_wanted_mode"] = outcome.wanted
            wanted = "heat" if outcome.wanted == MODE_HEATING else "cool"
            running = self._compressor_manager.group_mode(eid, resting=False)
            rs["uniform_group_mode"] = None if running == wanted else running
        if outcome.setback is not None and rs.get("setback") is None:
            rs["setback"] = outcome.setback
        if outcome.coil_dry.active:
            rs["coil_dry_active"] = True
            rs["coil_dry_phase"] = outcome.coil_dry.phase
            rs["coil_dry_until"] = outcome.coil_dry.until
            rs["coil_dry_entities"] = sorted({*rs["coil_dry_entities"], eid})
        if outcome.ac_dry.active:
            rs["ac_dry_active"] = True
            rs["ac_dry_entities"] = sorted({*rs["ac_dry_entities"], eid})

    def previous_delivered_mode(self, area_id: str) -> str:
        """What the room got last cycle: from its shared device, else its own mode."""
        return self._delivered_modes.get(area_id) or self._previous_modes.get(area_id, MODE_IDLE)

    def shared_devices_live(self) -> list[dict[str, Any]]:
        """The devices serving several rooms: what they do, for whom, and what every room wants (#276)."""
        return [
            {
                "entity_id": eid,
                "mode": outcome.running,
                "reason": outcome.decision.reason,
                "lead": outcome.lead,
                "blocker": outcome.decision.blocker,
                "blocked_mode": outcome.decision.blocked_mode,
                "circulating": outcome.circulating,
                "rooms": [
                    {
                        "area_id": vote.area_id,
                        "mode": vote.mode,
                        "abstain": vote.abstain,
                        "temp": vote.temp,
                        "heat_target": vote.heat_target,
                        "cool_target": vote.cool_target,
                        "opening": outcome.openings.get(vote.area_id),
                    }
                    for vote in outcome.votes
                    if vote.area_id
                ],
            }
            for eid, outcome in sorted(self._shared.outcomes.items())
        ]

    def _shown_setpoint(self, eid: str) -> float | None:
        """The setpoint a device shows for the side it works on (°C)."""
        state = self.hass.states.get(eid)
        if state is None:
            return None
        side = "target_temp_low" if self._shared.arbiter.mode(eid) == MODE_HEATING else "target_temp_high"
        value = state.attributes.get("temperature")
        value = state.attributes.get(side) if value is None else value
        try:
            return round(ha_temp_to_celsius(self.hass, float(value)), 1) if value is not None else None
        except (TypeError, ValueError):
            return None
    def _expire_heat_source_override(self, room: dict) -> dict:
        """Return the room without an expired source override and clear it race-safely."""
        source = room.get("heat_source_override")
        if source is None or is_heat_source_override_active(room):
            return room
        until = room.get("heat_source_override_until")
        area_id = room.get("area_id", "unknown")
        self.hass.async_create_task(self._async_end_heat_source_override_if_unchanged(area_id, source, until))
        return {**room, "heat_source_override": None, "heat_source_override_until": None}

    async def _async_end_heat_source_override_if_unchanged(
        self, area_id: str, source: str, until: float | None
    ) -> None:
        """Do not erase a source override replaced while the room cycle was running."""
        store = self.hass.data[DOMAIN]["store"]
        current = store.get_room(area_id)
        if (
            current is None
            or current.get("heat_source_override") != source
            or current.get("heat_source_override_until") != until
        ):
            return
        await store.async_update_room(
            area_id,
            {"heat_source_override": None, "heat_source_override_until": None},
        )

    async def _async_adopt_device_setpoints(self, room: dict, settings: dict) -> dict:
        """Take a change made on a device over until the schedule changes next (#259, #637).

        The setpoint set on the device becomes the target, as with the room climate
        entity; a direct setpoint offset comes off again. An AC switched off on the
        device holds the room off once nothing else in it runs (a radiator that still
        heats keeps the room on); a device switched on again ends that. Every device
        is observed, so its last state is current when the room opts in. Returns the
        room with the override applied.
        """
        area_id = room.get("area_id", "unknown")
        climate_mode = room.get("climate_mode", "auto")
        devices = room.get("devices", [])
        full_control = bool(room.get("temperature_sensor"))
        live = ((self.data or {}).get("rooms") or {}).get(area_id) or {}
        # side -> (size of the change, new target °C); the biggest change wins
        chosen: dict[str, tuple[float, float]] = {}
        changed_on: list[str] = []
        switched_off: list[str] = []
        switched_on: list[str] = []
        running = False
        for device in devices:
            eid = device.get("entity_id", "")
            state = self.hass.states.get(eid)
            if state is None or state.state in ("unavailable", "unknown"):
                self.device_setpoints.forget_readings(eid)
                continue
            shared = eid in self._shared_homes
            if shared and eid in self._shared_changes:
                switch, changes = self._shared_changes[eid]
            else:
                switch = self.device_setpoints.observe_mode(eid, state.state, _changed_age(state))
                changes = self.device_setpoints.observe(
                    eid,
                    state.state,
                    # A boost shows the model's own maximum, below a max_temp that is only HA's default (#687)
                    {**state.attributes, "max_temp": device_max_ha(self.hass, state)},
                    *self._setpoint_tolerances(state),
                    narrower_range=device.get("type") == "ac",
                )
                if shared:
                    self._shared_changes[eid] = (switch, changes)
            if switch == "off" and device.get("type") == "ac":
                switched_off.append(eid)
            elif switch == "on":
                switched_on.append(eid)
            running = running or state.state != "off"
            if shared and not self._takes_shared_setpoint(eid, area_id):
                continue
            if state.state == "dry" and self._ac_dry.is_running(eid):
                # RoomMind's dry runs to its stop point: the remote moves how far it dries, not the room band
                continue
            offset = get_setpoint_offset(devices, eid) if full_control else 0.0
            for attr, (before, after) in changes.items():
                side = _setpoint_side(attr, state, device.get("type", ""), climate_mode)
                if side is None:
                    continue
                size = abs(after - before)
                if size > chosen.get(side, (0.0, 0.0))[0]:
                    taken = self._offset_taken(room, state, side, before, offset, self._setpoint_tolerances(state)[0])
                    value = ha_temp_to_celsius(self.hass, after) - taken
                    led = self._shared.outcomes.get(eid)
                    in_force = band_in_force(room, live)[0 if side == "heat" else 1]
                    if led is not None and led.boiler_setpoint is not None and in_force is not None:
                        # The thermostat shows what the group's rooms need: only how far it was turned means this room
                        value = in_force + ha_temp_to_celsius(self.hass, after) - ha_temp_to_celsius(self.hass, before)
                    chosen[side] = (size, value)
                changed_on.append(eid)
        if not (changed_on or switched_off or switched_on) or not room.get("follow_device_setpoint", False):
            return room
        if not (settings.get("climate_control_active", True) and room.get("climate_control_enabled", True)):
            return room
        store = self.hass.data[DOMAIN]["store"]
        held_off = is_override_active(room) and is_override_off(room)
        if switched_off and not running and not held_off:
            # Off wins over a setpoint the device reports with it
            override = {
                "override_heat": None,
                "override_cool": None,
                "override_until": override_until_for_room(self.hass, room),
                "override_type": OVERRIDE_OFF,
            }
            _LOGGER.info(
                "Room '%s': switched off on %s, holding the room off for the room's override duration",
                area_id,
                ", ".join(sorted(switched_off)),
            )
            await store.async_update_room(area_id, override)
            self.clear_override_seed(area_id)
            return {**room, **override}
        if held_off and switched_on and not changed_on:
            _LOGGER.info("Room '%s': switched on on %s, the room follows its schedule again", area_id, switched_on[0])
            await store.async_update_room(area_id, dict(_OVERRIDE_CLEARED))
            self.clear_override_seed(area_id)
            return {**room, **_OVERRIDE_CLEARED}
        if not changed_on:
            return room
        heat, cool = (chosen[side][1] if side in chosen else None for side in ("heat", "cool"))
        band = set_band_sides(band_in_force(room, live), heat, cool, climate_mode)
        if band is None:
            return room
        override = {
            "override_heat": band[0],
            "override_cool": band[1],
            "override_until": override_until_for_room(self.hass, room),
            "override_type": OVERRIDE_CUSTOM,
        }
        _LOGGER.info(
            "Room '%s': setpoint changed on %s, holding %s/%s for the room's override duration",
            area_id,
            ", ".join(sorted(set(changed_on))),
            band[0],
            band[1],
        )
        await store.async_update_room(area_id, override)
        self.clear_override_seed(area_id)
        return {**room, **override}

    def _takes_shared_setpoint(self, eid: str, area_id: str) -> bool:
        """Whether a setpoint turned on a shared device means this room: the one it hangs in, if that follows it."""
        home = self._shared_homes.get(eid)
        if home is None or home == area_id:
            return True
        room = self.hass.data[DOMAIN]["store"].get_room(home) or {}
        return not room.get("follow_device_setpoint", False)

    def _offset_taken(self, room: dict, state: Any, side: str, before: float, offset: float, tolerance: float) -> float:
        """The offset (°C) that was in effect on the setpoint *before* the turn (#543).

        A send the device clamped at its max_temp (min_temp for a negative offset) carried
        less of the offset than configured; the turn counts from what the device showed.
        """
        if not offset:
            return offset
        live = ((self.data or {}).get("rooms") or {}).get(room.get("area_id", "unknown")) or {}
        band = band_in_force(room, live)
        target = band[0] if side == "heat" else band[1]
        limit = device_max_ha(self.hass, state) if offset > 0 else state.attributes.get("min_temp")
        try:
            limit = float(limit) if limit is not None else None
        except (TypeError, ValueError):
            limit = None
        if target is None or limit is None:
            return offset
        wanted = celsius_to_ha_temp(self.hass, target + offset)
        sign = 1 if offset > 0 else -1
        # One step of margin, as the boost cap sits a step below max_temp; a wanted value beyond the shown one
        # separates a clamp from a send that simply was this value
        if sign * (limit - before) > 2 * tolerance + 0.01 or sign * (wanted - before) <= tolerance:
            return offset
        shown = ha_temp_to_celsius(self.hass, before) - target
        return max(0.0, min(offset, shown)) if offset > 0 else min(0.0, max(offset, shown))

    def _setpoint_tolerances(self, state: Any) -> tuple[float, float]:
        """Smallest setpoint change that counts, and how far a device may round a sent value.

        Half the device's step for both. Without a known step a full default step
        (0.5 °C, 1 °F) for the rounding: RoomMind then sends unrounded values.
        """
        step = state.attributes.get("target_temp_step")
        try:
            step = float(step) if step is not None else None
        except (TypeError, ValueError):
            step = None
        if step and step > 0:
            return step / 2, step / 2
        default = 1.0 if ha_temp_unit_str(self.hass) == "°F" else 0.5
        return default / 2, default

    async def _async_process_room(self, room: dict, settings: dict, outdoor_forecast: list[dict]) -> dict:
        """Process a single room: read sensor, evaluate schedule, apply control."""
        room = self._without_pending_override_seed(room)
        room = self._end_override_when_everyone_left(room, settings)
        area_id = room.get("area_id", "unknown")
        room = self._expire_heat_source_override(room)
        self._model_inputs.pop(area_id, None)
        if not room.get("is_outdoor", False):
            room = await self._async_adopt_device_setpoints(room, settings)

        current_temp, current_temp_raw, current_humidity, has_external_sensor = self._read_room_sensors(room, area_id)

        # --- Outdoor room: skip all control logic ---
        if room.get("is_outdoor", False):
            await self._async_release_valves(area_id, room.get("devices", []))
            return {
                "area_id": area_id,
                "current_temp": current_temp,
                "current_temp_raw": current_temp_raw,
                "current_humidity": current_humidity,
                "target_temp": None,
                "heat_target": None,
                "cool_target": None,
                "mode": MODE_IDLE,
                "heating_power": 0,
                "device_setpoint": None,
                "window_open": False,
                "override_active": False,
                "override_type": None,
                "override_heat": None,
                "override_cool": None,
                "override_until": None,
                "override_suppressed": False,
                "active_schedule_index": -1,
                "confidence": None,
                "mpc_active": False,
                "presence_away": False,
                "occupancy_vacant": False,
                "force_off": False,
                "mold_risk_level": "ok",
                "mold_surface_rh": None,
                "mold_surface_temp": None,
                "mold_prevention_active": False,
                "mold_prevention_delta": 0,
                "shading_factor": 1.0,
                "n_observations": 0,
                "blind_position": None,
                "cover_auto_paused": False,
                "cover_forced_reason": "",
                "active_cover_schedule_index": -1,
                "q_occupancy": 0.0,
                "q_residual": 0.0,
                "active_heat_sources": None,
                "heat_source_mode": "auto",
                "heat_source_mode_origin": "default",
                "heat_source_override": None,
                "heat_source_override_until": None,
                "heat_source_schedule_index": -1,
                "heat_source_next_change": None,
                "heat_source_waiting": False,
                "heat_source_reason": "",
                "heat_source_configuration_warning": "",
                "heat_source_schedule_warnings": [],
                "compressor_protection_active": False,
                "compressor_protection_reason": None,
                "compressor_protection_until": None,
                "setback": None,
                "coil_dry_active": False,
                "coil_dry_phase": None,
                "coil_dry_until": None,
                "coil_dry_entities": [],
                "schedule_temp_warnings": [],
                **_NO_AIR_QUALITY,
                **_NO_HUMIDITY_CONTROL,
            }

        # Devices this room shares with others get their command after all rooms (#276)
        shared_eids = self._shared_eids(area_id, room)
        own_room = self._without_devices(room, shared_eids | self._driven_elsewhere(area_id, room))

        air_quality = self._evaluate_air_quality(area_id, room)
        humidity_control = self._evaluate_humidity(
            area_id, room, current_temp, current_humidity, settings.get("climate_control_active", True)
        )

        if has_external_sensor:
            self._observe_head_offsets(room, current_temp_raw, shared_eids)

        # --- Mold risk calculation ---
        (
            mold_risk_level,
            mold_surface_rh,
            mold_surface_temp,
            mold_prevention_active_room,
            mold_prevention_temp_delta,
        ) = await self._evaluate_mold_risk(
            area_id, room, current_temp, current_humidity, room_mold_settings(room, settings)
        )

        # Load schedule blocks once — used for both target temp resolution and MPC lookahead.
        from .utils.schedule_utils import (
            cap_cool_only_heat,
            find_rejected_block_temps,
            get_active_schedule_entity,
            make_preheat_lead_resolver,
            make_target_resolver,
            next_schedule_change,
            read_schedule_blocks,
            resolve_schedule_index,
        )

        schedule_entity_id = get_active_schedule_entity(self.hass, room)
        schedule_blocks = (
            await read_schedule_blocks(self.hass, schedule_entity_id, cache=self._schedule_blocks_cache)
            if schedule_entity_id
            else None
        )

        # Scan the whole week for unusable block temps so the panel can flag a
        # typo in a block that is not running right now (#395). Only the active
        # schedule is loaded, so a typo in a deselected schedule surfaces once
        # that schedule is picked.
        schedule_temp_warnings = find_rejected_block_temps(schedule_blocks, partial(ha_temp_to_celsius, self.hass))

        heat_source_schedule_index = resolve_schedule_index(
            self.hass,
            room,
            schedules_key="heat_source_schedules",
            selector_key="heat_source_schedule_selector_entity",
        )
        heat_source_schedule_entity_id = get_active_schedule_entity(
            self.hass,
            room,
            schedules_key="heat_source_schedules",
            selector_key="heat_source_schedule_selector_entity",
        )
        heat_source_schedule_blocks = (
            await read_schedule_blocks(
                self.hass,
                heat_source_schedule_entity_id,
                cache=self._heat_source_schedule_blocks_cache,
            )
            if heat_source_schedule_entity_id
            else None
        )
        heat_source_mode = resolve_heat_source_mode(room, heat_source_schedule_blocks, heat_source_schedule_index)
        heat_source_config_warning = heat_source_configuration_warning(room, heat_source_mode.mode)
        if heat_source_mode.mode == HEAT_SOURCE_MODE_AC and ac_heating_excluded(
            room, outdoor_heating_max=_heating_max(settings)
        ):
            heat_source_config_warning = "AC is selected but AC heating is excluded in this room"
        if heat_source_config_warning:
            warning_key = (area_id, heat_source_config_warning)
            if warning_key not in self._heat_source_config_warned:
                self._heat_source_config_warned.add(warning_key)
                _LOGGER.warning("Room '%s': %s", area_id, heat_source_config_warning)
        else:
            self._heat_source_config_warned = {
                (room_id, text) for room_id, text in self._heat_source_config_warned if room_id != area_id
            }
        heat_source_next_change = (
            next_schedule_change(
                self.hass,
                room,
                schedules_key="heat_source_schedules",
                selector_key="heat_source_schedule_selector_entity",
            )
            if heat_source_schedule_entity_id
            else None
        )
        heat_source_schedule_warnings = find_rejected_block_sources(heat_source_schedule_blocks)
        for warning in heat_source_schedule_warnings:
            key = (area_id, warning["day"], warning["from"], warning["value"])
            if key not in self._block_source_warned:
                self._block_source_warned.add(key)
                _LOGGER.warning("Room '%s': rejecting invalid heat source schedule block %s", area_id, warning)

        # Determine dual heat/cool target temperatures
        # Returns TargetTemps(heat, cool). None values mean "force off".
        occupancy_vacant = is_room_vacant(self.hass, room, time.time())
        targets, target_reason = self._resolve_target_temps_and_reason(
            room, settings, schedule_blocks, schedule_entity_id, room_vacant=occupancy_vacant
        )
        # Rooms that opted in move their schedule target with the electricity price; the
        # mold boost below still comes on top
        price_shift = (0.0, 0.0)
        if not target_reason:
            targets, price_shift = price_shifted(
                targets,
                time.time(),
                room,
                settings,
                self._price_manager.signal,
                presence_away=False,
                room_vacant=occupancy_vacant,
            )

        # Apply mold prevention temperature delta (heating target only).
        # Safety: mold prevention overrides "off" to prevent structural damage.
        force_off = targets.heat is None and targets.cool is None
        mold_boost = 0.0
        if mold_prevention_active_room and mold_prevention_temp_delta > 0:
            mold_boost = float(mold_prevention_temp_delta) if force_off or targets.heat is not None else 0.0
            if force_off:
                eco_heat = room.get("eco_heat", room.get("eco_temp", DEFAULT_ECO_HEAT))
                eco_cool = room.get("eco_cool", DEFAULT_ECO_COOL)
                targets = TargetTemps(
                    heat=eco_heat + mold_prevention_temp_delta,
                    cool=eco_cool,
                )
                force_off = False
            elif targets.heat is not None:
                targets = TargetTemps(
                    heat=targets.heat + mold_prevention_temp_delta,
                    cool=targets.cool,
                )
        targets = TargetTemps(*cap_cool_only_heat(targets.heat, targets.cool, room.get("climate_mode", "auto")))
        presence_away = not room.get("ignore_presence", False) and self._is_presence_away(room, settings)
        target_resolver = make_target_resolver(
            schedule_blocks,
            room,
            settings,
            hass=self.hass,
            presence_away=presence_away,
            mold_prevention_delta=mold_prevention_temp_delta,
            room_vacant=occupancy_vacant,
            price_signal=self._price_manager.signal,
        )
        # The pre-heat deadline only pre-heats for a rise of the schedule, not for the
        # target moving with the price (feature-details "Electricity Price")
        schedule_target_resolver = (
            make_target_resolver(
                schedule_blocks,
                room,
                settings,
                hass=self.hass,
                presence_away=presence_away,
                mold_prevention_delta=mold_prevention_temp_delta,
                room_vacant=occupancy_vacant,
            )
            if self._price_manager.signal is not None and float(room.get("price_shift") or 0.0) > 0
            else None
        )

        # After a reload or restart the previous mode is unknown; seed it from what the
        # devices are doing until a cycle has actually controlled the room. The run's
        # start is unknown too: it counts as started now, so a run that began just
        # before the restart still gets its minimum run (at most one extra min run).
        seed_pending = False
        if (
            has_external_sensor
            and settings.get("climate_control_active", True)
            and room.get("climate_control_enabled", True)
            and area_id not in self._mode_seeded
            and self._previous_modes.get(area_id, MODE_IDLE) == MODE_IDLE
        ):
            seeded = infer_running_mode(
                self.hass, own_room, before=self._startup_ts, outdoor_heating_max=_heating_max(settings)
            )
            # A device without a usable state yet (Zigbee after a restart): ask again in
            # the next cycle, within the startup grace period of the temperature sensors.
            if shared_eids and seeded == MODE_IDLE and current_temp is not None:
                # The shared device runs and this room still needs it: within the start hysteresis
                # it would vote idle and end the run
                shared_run = infer_running_mode(
                    self.hass, room, before=self._startup_ts, outdoor_heating_max=_heating_max(settings)
                )
                if (shared_run == MODE_HEATING and targets.heat is not None and current_temp < targets.heat) or (
                    shared_run == MODE_COOLING and targets.cool is not None and current_temp > targets.cool
                ):
                    seeded = shared_run
            seed_pending = seeded is None and time.monotonic() - self._startup_ts < MAX_SENSOR_STALENESS
            if seeded not in (None, MODE_IDLE):
                self._previous_modes[area_id] = seeded
                self._mode_on_since[area_id] = time.time()
                self._idle_since.pop(area_id, None)
                if seeded == MODE_COOLING:
                    # The unit has been cooling for a while: the air already sits below the mass
                    self._rebound_tracker.seed_running(area_id)

        # --- Compute residual heat from previous cycle state ---
        system_type = room.get("heating_system_type", "")
        radiator = system_type == HEATING_SYSTEM_RADIATOR
        residual_scale = self._model_manager.get_residual_scale(area_id) if radiator else 1.0
        # Learned afterglow decay time (radiators); None uses the profile's
        residual_tau_learned = self._model_manager.get_residual_tau(area_id) if radiator else None
        # What the room got last cycle: its own mode, unless a shared device brings the heat
        previous_mode = self._previous_modes.get(area_id, MODE_IDLE)
        if shared_eids:
            previous_mode = self._delivered_modes.get(area_id, MODE_IDLE)
        else:
            self._delivered_modes.pop(area_id, None)
        q_residual = self._residual_tracker.get_q_residual(
            area_id,
            system_type,
            previous_mode,
            residual_scale,
            residual_tau_learned,
        )
        # Heating run in progress: the controller weighs the heat it would leave if it stopped now
        heat_run = self._residual_tracker.get_run_state(area_id, previous_mode) if radiator else None
        q_rebound = self._rebound_tracker.get_charge(area_id)
        planning_temp = None
        if radiator and current_temp is not None:
            self._afterglow_reading.observe(area_id, current_temp)
            if previous_mode != MODE_HEATING:
                planning_temp = self._afterglow_reading.estimate(area_id, current_temp)

        # Read current cover positions for shading factor
        cover_eids: list[str] = room.get("covers", [])
        cover_pos_result = self._cover_orchestrator.read_positions(area_id, room)
        shading_factor = cover_pos_result.shading_factor
        # Sun sensor (#303): None runs the room on the weather model, as without one
        room_solar = self._solar_sensors.update(
            area_id,
            room.get("solar_sensor", ""),
            self._current_q_solar,
            shading_factor,
            time.time(),
            covers_known=not cover_pos_result.unreadable,
        )
        if room_solar is None:
            self._room_solar.pop(area_id, None)
        else:
            self._room_solar[area_id] = room_solar

        # Read occupancy sensors for thermal model (OR logic: any sensor "on" → occupied)
        q_occupancy = 0.0
        for occ_eid in room.get("occupancy_sensors", []):
            occ_state = self.hass.states.get(occ_eid)
            if occ_state and occ_state.state == "on":
                q_occupancy = 1.0
                break
            # unavailable/unknown/off → skip (conservative: no occupancy heat)

        # Determine and apply mode with MPC controller
        controller = MPCController(
            self.hass,
            room,
            model_manager=self._model_manager,
            outdoor_temp=self.outdoor_temp_effective,
            outdoor_forecast=outdoor_forecast,
            settings=settings,
            previous_mode=self._previous_modes.get(area_id, MODE_IDLE),
            mode_on_since=self._mode_on_since.get(area_id),
            idle_since=self._idle_since.get(area_id),
            has_external_sensor=has_external_sensor,
            target_resolver=target_resolver,
            schedule_target_resolver=schedule_target_resolver,
            preheat_lead=make_preheat_lead_resolver(schedule_blocks, room),
            q_solar=self._current_q_solar if room_solar is None else room_solar.q_now,
            room_solar=room_solar,
            latitude=self.hass.config.latitude,
            longitude=self.hass.config.longitude,
            cloud_series=WeatherManager.extract_cloud_series(outdoor_forecast),
            q_residual=q_residual,
            heating_system_type=system_type,
            residual_scale=residual_scale,
            residual_tau=residual_tau_learned,
            heat_run=heat_run,
            shading_factor=shading_factor,
            q_occupancy=q_occupancy,
            q_rebound=q_rebound,
            previous_heat_sources=self._heat_source_states.get(area_id, "none"),
            forced_heat_source=heat_source_mode.forced_source,
            heat_source_origin=heat_source_mode.origin,
            head_offsets=self._head_offsets,
            price_level=self._price_level_for(room),
            planning_temp=planning_temp,
            device_setpoints=self.device_setpoints,
        )
        mode, power_fraction = await controller.async_evaluate(current_temp, targets)
        if radiator:
            if mode == MODE_HEATING:
                self._afterglow_reading.clear(area_id)
            elif (
                previous_mode == MODE_HEATING
                and controller.last_plan is not None
                and current_temp is not None
                and not shared_eids
            ):
                self._afterglow_reading.note_stop(
                    area_id, current_temp, controller.last_plan.temperatures, controller.last_plan.dt_minutes
                )

        # Compute effective single target_temp for display/history (mode + climate_mode aware)
        climate_mode = room.get("climate_mode", "auto")
        if climate_mode == CLIMATE_MODE_COOL_ONLY:
            target_temp = targets.cool
        elif climate_mode == CLIMATE_MODE_HEAT_ONLY:
            target_temp = targets.heat
        else:  # auto
            if mode == MODE_HEATING and targets.heat is not None:
                target_temp = targets.heat
            elif mode == MODE_COOLING and targets.cool is not None:
                target_temp = targets.cool
            else:
                target_temp = targets.heat if targets.heat is not None else targets.cool

        # Force idle when target resolved to "off" (presence away or schedule off)
        if force_off:
            mode = MODE_IDLE
            power_fraction = 0.0

        # Store MPC prediction forecast for analytics
        if controller.last_plan and len(controller.last_plan.temperatures) > 1:
            plan = controller.last_plan
            now_ts = time.time()
            dt_s = plan.dt_minutes * 60
            self._prediction_forecasts[area_id] = [
                {"ts": round(now_ts + i * dt_s, 1), "temp": round(t, 2)} for i, t in enumerate(plan.temperatures)
            ]
        else:
            self._prediction_forecasts.pop(area_id, None)

        # Pause climate control when any window/door is open (with configurable delays)
        window_states = self._read_window_states(room)
        raw_state = self._window_manager.resolve_raw(
            area_id, window_states, self._missing_window_sensors(window_states)
        )
        # Pending: sensors unavailable and no state known yet (typically right after
        # a restart).  Keep the current pause state and send no commands; update()
        # is skipped so the first real reading still counts as the first observation.
        window_pending = raw_state is None
        if raw_state is None:
            raw_open = True  # skips EKF training like an open_delay window
            window_open = self._window_manager.is_paused(area_id)
        else:
            raw_open = raw_state
            window_open = self._window_manager.update(
                area_id,
                raw_state,
                room.get("window_open_delay", 0),
                room.get("window_close_delay", 0),
            )
        if window_open or window_pending:
            mode = MODE_IDLE
            power_fraction = 0.0

        climate_active = settings.get("climate_control_active", True) and room.get("climate_control_enabled", True)
        # Startup guard: Full Control room without any temperature reading yet —
        # leave devices in their current state instead of idling them.
        waiting_for_temp = has_external_sensor and self._waiting_for_first_reading(area_id)
        waiting_for_data = waiting_for_temp or window_pending
        if (
            climate_active
            and has_external_sensor
            and not waiting_for_temp
            and area_id not in self._had_valid_temp
            and area_id not in self._startup_guard_warned
        ):
            self._startup_guard_warned.add(area_id)
            _LOGGER.warning(
                "Room '%s': no temperature reading within %ds after startup, "
                "resuming control (devices stay off until the sensor reports)",
                area_id,
                MAX_SENSOR_STALENESS,
            )

        # Read device temperature limits for dynamic boost targets
        trv_max_temps: list[float] = []
        # The highest proportional heating setpoint each device actually gets (#396), for the display (#507)
        trv_caps: list[float] = []
        for eid in get_trv_eids(room.get("devices", [])):
            st = self.hass.states.get(eid)
            if (max_ha := device_max_ha(self.hass, st)) is not None:
                trv_max_temps.append(ha_temp_to_celsius(self.hass, max_ha))
            if (cap := boost_cap_ha(self.hass, st)) is not None:
                trv_caps.append(ha_temp_to_celsius(self.hass, cap))
        device_max_temp = min(trv_max_temps) if trv_max_temps else None

        ac_min_temps: list[float] = []
        ac_max_temps: list[float] = []
        ac_caps: list[float] = []
        cool_only_eids = get_cool_only_eids(room.get("devices", []))
        for eid in get_ac_eids(room.get("devices", [])):
            st = self.hass.states.get(eid)
            if st:
                if st.attributes.get("min_temp") is not None:
                    ac_min_temps.append(ha_temp_to_celsius(self.hass, st.attributes["min_temp"]))
                if st.attributes.get("max_temp") is not None and eid not in cool_only_eids:
                    ac_max_temps.append(ha_temp_to_celsius(self.hass, st.attributes["max_temp"]))
            if eid not in cool_only_eids and (cap := boost_cap_ha(self.hass, st)) is not None:
                ac_caps.append(ha_temp_to_celsius(self.hass, cap))
        device_min_temp = max(ac_min_temps) if ac_min_temps else None
        ac_device_max_temp = min(ac_max_temps) if ac_max_temps else None

        # Exclude TRVs currently being valve-protection-cycled from normal control
        cycling_eids = {
            eid for eid in get_trv_eids(room.get("devices", [])) if self._valve_manager.is_entity_cycling(eid)
        }

        not_heating = acs_not_heating(room, outdoor_heating_max=_heating_max(settings))
        if heat_source_mode.forced_source == HEAT_SOURCE_MODE_AC:
            # A forced AC override takes the ACs back over even in heat_only; cool-only units stay out.
            not_heating = get_cool_only_eids(room.get("devices", []))

        # Automatic routing keeps its original gate. A forced schedule/override also produces a
        # plan with orchestration disabled, and does not fall through to commanding all devices.
        heat_source_plan = None
        forced_heat_source = heat_source_mode.forced_source
        automatic_heat_source = (
            forced_heat_source is None
            and room.get("heat_source_orchestration", False)
            and has_external_sensor
            and get_trv_eids(room.get("devices", []))
            and get_ac_eids(room.get("devices", []))
            # Without an AC that heats the thermostats do it alone, as in heat only (#476)
            and not not_heating.issuperset(get_ac_eids(room.get("devices", [])))
        )
        if mode == MODE_HEATING and (forced_heat_source is not None or automatic_heat_source):
            heat_source_plan = evaluate_heat_sources(
                # A shared AC the other rooms keep off cannot be the source, the radiators heat then
                room_config=self._without_devices(room, frozenset(self._shared.held_back(room, shared_eids))),
                mode=mode,
                power_fraction=power_fraction,
                current_temp=current_temp,
                target_temp=controller.direct_target(mode, targets.heat) if targets.heat is not None else None,
                outdoor_temp=self.outdoor_temp_effective,
                previous_active_sources=self._heat_source_states.get(area_id, "none"),
                hass=self.hass,
                price_level=self._price_level_for(room),
                forced_source=forced_heat_source,
                source_origin=heat_source_mode.origin,
            )
            if heat_source_plan is not None:
                self._heat_source_states[area_id] = heat_source_plan.active_sources
            else:
                self._heat_source_states.pop(area_id, None)
        else:
            # Orchestration not active for this room — remove stale state
            # so re-enabling starts fresh.
            self._heat_source_states.pop(area_id, None)

        if shared_eids:
            abstain = (
                ABSTAIN_PENDING
                if waiting_for_data
                else ABSTAIN_WINDOW
                if window_open
                else ABSTAIN_OFF
                if force_off
                else None
            )
            self._shared_shares[area_id] = RoomShare(
                area_id=area_id,
                room=room,
                controller=controller,
                targets=targets,
                temp=current_temp,
                votes={
                    eid: self._shared_vote(
                        eid,
                        room=room,
                        controller=controller,
                        mode=mode,
                        power_fraction=power_fraction,
                        temp=current_temp,
                        targets=targets,
                        has_sensor=has_external_sensor,
                        plan=heat_source_plan,
                        sitting_out=eid in not_heating,
                        abstain=abstain,
                        can_cool=self._shared.can_cool(eid),
                    )
                    for eid in sorted(shared_eids)
                },
                too_humid=humidity_control["humidity_high"],
                has_sensor=has_external_sensor,
            )

        # Compressor group constraints, for the devices only this room drives
        all_device_eids = get_all_entity_ids(own_room.get("devices", []))
        compressor_forced_on: set[str] = set()
        compressor_forced_off: set[str] = set()
        compressor_protection_reason: str | None = None
        compressor_protection_until: float | None = None

        # With a plan only devices with an active command run. Everything else is
        # parked, also a device the plan leaves out altogether (unknown state,
        # AC below its minimum outdoor temperature): async_apply never touches it.
        plan_parked_eids: set[str] = set()
        plan_unlisted_eids: set[str] = set()
        if heat_source_plan is not None and mode == MODE_HEATING:
            plan_parked_eids = set(all_device_eids) - {cmd.entity_id for cmd in heat_source_plan.commands if cmd.active}
            plan_unlisted_eids = set(all_device_eids) - {cmd.entity_id for cmd in heat_source_plan.commands}
        # ACs that do not heat sit the heating run out like parked devices (#476). In a Managed room
        # in auto the heating is a placeholder, a cool-only unit cools there on its own meanwhile.
        sitting_out: frozenset[str] = frozenset()
        cools_by_itself = (
            not has_external_sensor
            and room.get("climate_mode", "auto") == "auto"
            and controller.can_heat_cool()[1]
            and targets.cool is not None
        )
        if mode == MODE_HEATING and not cools_by_itself:
            sitting_out = not_heating
            plan_parked_eids |= sitting_out

        # A Managed room in auto with both sides open has no demand of its own: in a
        # uniform-mode group its units follow the group's mode instead of heat_cool (#533)
        managed_follows_group = (
            not has_external_sensor
            and room.get("climate_mode", "auto") == "auto"
            # A room that only its cool-only unit serves makes way as well, though it never heats
            and (all(controller.can_heat_cool()) or (controller.can_heat_cool()[1] and bool(not_heating)))
            and any(self._compressor_manager.is_uniform(eid) for eid in all_device_eids)
        )
        compressor_group_modes: dict[str, str] = {}
        if climate_active and managed_follows_group:
            for eid in all_device_eids:
                if (managed_mode := self._compressor_manager.managed_mode(eid)) is not None:
                    compressor_group_modes[eid] = managed_mode
        compressor_conflicting_modes: dict[str, frozenset[str]] = {}
        if climate_active:
            for eid in all_device_eids:
                conflicting = self._compressor_manager.conflicting_modes(eid, resting=self._group_keeps_last_mode(eid))
                if conflicting:
                    compressor_conflicting_modes[eid] = conflicting

        # The mode a room wanted before its uniform-mode group held it back; it still counts for the group (#533)
        group_wanted_mode: str | None = None
        uniform_held = False
        if all_device_eids and climate_active and not window_open and not force_off:
            group_action = {MODE_HEATING: "heat", MODE_COOLING: "cool"}.get(mode)
            for eid in all_device_eids:
                if self._compressor_manager.get_group_for_entity(eid) is None:
                    continue
                if eid in sitting_out:
                    if self._compressor_manager.check_must_stay_active(eid):
                        compressor_forced_on.add(eid)
                elif mode != MODE_IDLE:
                    if not self._compressor_manager.check_can_activate(eid):
                        compressor_forced_off.add(eid)
                    elif (
                        group_action is not None
                        and not managed_follows_group
                        and eid not in plan_parked_eids
                        and self._held_by_uniform_group(eid, group_action, set(all_device_eids))
                    ):
                        compressor_forced_off.add(eid)
                        group_wanted_mode = mode
                        uniform_held = True
                        # A unit still in its min run in the old mode finishes it there, not reversed
                        if self._compressor_manager.check_must_stay_active(eid):
                            compressor_forced_on.add(eid)
                    # The room still heats, but the heat-source plan parks this
                    # device: for the compressor that is a stop like any other.
                    if eid in plan_parked_eids and self._compressor_manager.check_must_stay_active(eid):
                        compressor_forced_on.add(eid)
                else:
                    if self._compressor_manager.check_must_stay_active(eid):
                        compressor_forced_on.add(eid)

            # Exposed for the UI (#compressor-protection-visibility). Must be
            # captured here, before the "fully blocked" branch below clears
            # compressor_forced_off — otherwise a room idled entirely by the
            # shared-compressor guard would silently look like a normal idle.
            protection_left = 0.0
            if compressor_forced_off:
                compressor_protection_reason = "min_off"
                protection_left = max(self._compressor_manager.min_off_left(e) for e in compressor_forced_off)
            elif compressor_forced_on:
                compressor_protection_reason = "min_run"
                protection_left = max(self._compressor_manager.min_run_left(e) for e in compressor_forced_on)
            if protection_left > 0:
                compressor_protection_until = time.time() + protection_left

            # In cooling mode only ACs can cool, so TRVs must not prevent the IDLE
            # transition when all cooling-capable devices are blocked.  In heating
            # mode both TRVs and ACs can contribute, so the full device set applies.
            _mode_relevant_eids = (
                set(get_ac_eids(own_room.get("devices", [])))
                if mode == MODE_COOLING
                else set(all_device_eids) - sitting_out
            )
            if compressor_forced_off and _mode_relevant_eids and compressor_forced_off >= _mode_relevant_eids:
                mode = MODE_IDLE
                power_fraction = 0.0
                compressor_forced_off.clear()
            else:
                group_wanted_mode = None
            if uniform_held and (group_wanted_mode is not None or protection_left <= 0):
                # Held by the group's mode, not by a compressor timer
                compressor_protection_reason = "uniform_mode"
                compressor_protection_until = None

        # Valves open while the group's boiler waits for more rooms or its start delay: no heat
        # comes, so the residual heat and the model see the room idle (a stop of the boiler ends the run)
        supply_withheld = (
            climate_active
            and has_external_sensor
            and mode in (MODE_HEATING, MODE_COOLING)
            and self._compressor_manager.supply_withheld(
                [
                    eid
                    for eid in self._delivering_eids(room, mode, heat_source_plan, _heating_max(settings))
                    if eid not in shared_eids
                ],
                "heat" if mode == MODE_HEATING else "cool",
            )
        )
        delivered_mode = MODE_IDLE if supply_withheld else mode
        feeding_eids = frozenset(eid for eid in shared_eids if not self._only_feeds(eid, room))
        shared_mode = self._shared.delivered(room, feeding_eids) if feeding_eids else None
        if shared_eids:
            if delivered_mode == MODE_IDLE or not own_room["devices"]:
                delivered_mode = shared_mode or MODE_IDLE
            self._delivered_modes[area_id] = delivered_mode

        # --- Residual heat transition tracking ---
        # After compressor constraints may have changed mode to IDLE.
        # The learner runs first: the tracker forgets the stop once heating restarts.
        sample = self._residual_learner.step(
            area_id,
            model=self._model_manager.get_model(area_id),
            system_type=system_type if radiator else "",
            mode=delivered_mode,
            current_temp=current_temp_raw,
            T_outdoor=self.outdoor_temp_effective,
            dt_minutes=UPDATE_INTERVAL / 60.0,
            minutes_since_stop=self._residual_tracker.minutes_since_stop(area_id),
            run_minutes=self._residual_tracker.last_run_minutes(area_id),
            run_power=self._residual_tracker.last_run_power(area_id),
            q_solar=self._current_q_solar * shading_factor if room_solar is None else room_solar.q_effective,
            q_occupancy=q_occupancy,
            # Only an undisturbed afterglow of RoomMind's own run, measured by the room sensor
            disturbed=(
                window_open
                or raw_open
                or not climate_active
                or not has_external_sensor
                or room.get("is_outdoor", False)
                or area_id in settings.get("learning_disabled_rooms", [])
                or check_acs_can_heat(self.hass, room, outdoor_heating_max=_heating_max(settings))
                # A min-run hold keeps a device running while the room reads idle
                or bool(compressor_forced_on)
            ),
            tau_minutes=residual_tau_learned,
        )
        if sample is not None:
            # The scale sample is measured against the current decay time; a new decay time
            # then rescales it so the learned total heat stays (update_residual_tau)
            self._model_manager.update_residual_scale(area_id, sample)
            tau_sample = self._residual_learner.take_tau_sample(area_id)
            if tau_sample is not None:
                self._model_manager.update_residual_tau(area_id, tau_sample, residual_tau(system_type))
            _LOGGER.debug(
                "Room '%s': residual heat sample %.2f (decay %s min), learned scale %.2f, decay %.1f min",
                area_id,
                sample,
                tau_sample,
                self._model_manager.get_residual_scale(area_id),
                residual_tau(system_type, self._model_manager.get_residual_tau(area_id)),
            )
        if climate_active and system_type:
            # A radiator's stored heat follows how long it ran, not the commanded pf: a TRV
            # with a boosted setpoint opens fully from a low pf on, and many never report
            # hvac_action. Its runs count at full power; the learned scale covers the rest.
            residual_pf = (
                (1.0 if delivered_mode != MODE_IDLE else 0.0)
                if shared_eids
                else 0.0
                if supply_withheld
                else 1.0
                if radiator and mode == MODE_HEATING
                else power_fraction
            )
            self._residual_tracker.update(
                area_id,
                delivered_mode,
                residual_pf,
                previous_mode if shared_eids or area_id not in self._supply_withheld_rooms else MODE_IDLE,
                q_residual=q_residual,
            )

        if supply_withheld:
            self._supply_withheld_rooms.add(area_id)
        else:
            self._supply_withheld_rooms.discard(area_id)

        # AC evaporator drying: bounded fan run after cooling.  Runs even under
        # window pause and force_off — the coordinator already bypasses the
        # compressor timers on those paths, and that is exactly when the coil
        # would otherwise sit wet for hours.  Deliberately before the
        # climate_active / waiting_for_data chain and not inside its else
        # branch: the manager must also run when nothing may be commanded, so
        # it can end phases and hold the pending fan restore.
        coil_dry = await self._coil_dry_manager.async_process_room(
            area_id=area_id,
            room=own_room,
            settings=settings,
            mode=mode,
            commandable=climate_active and not waiting_for_data,
            compressor_forced_on=compressor_forced_on,
            compressor_forced_off=compressor_forced_off,
            # Units switched off by hand stay off, no blow run after the cooling they ended (#637)
            exclude_eids=cycling_eids | _held_off_acs(room),
            force_off=force_off,
            can_activate=self._compressor_manager.check_can_activate,
            group_conflicts=compressor_conflicting_modes,
            drying_eids=self._ac_dry.running_eids(area_id),
        )
        ac_dry = await self._async_process_ac_dry(
            area_id,
            own_room,
            settings,
            controller,
            targets,
            mode=mode,
            too_humid=humidity_control["humidity_high"],
            has_external_sensor=has_external_sensor,
            climate_active=climate_active,
            waiting_for_data=waiting_for_data,
            window_open=window_open,
            force_off=force_off,
            current_temp=current_temp,
            compressor_forced_on=compressor_forced_on,
            blocked_eids=cycling_eids | coil_dry.controlled_eids | coil_dry.resumed.keys(),
        )
        humidity_control["ac_dry_active"] = ac_dry.active
        if compressor_protection_reason == "min_run" and compressor_forced_on <= ac_dry.drying_eids:
            # The group's min run only keeps a unit drying: the room shows dry, not compressor protection
            compressor_protection_reason = None
            compressor_protection_until = None
        humidity_control["ac_dry_entities"] = sorted(ac_dry.drying_eids)

        switch_off = area_id in self._rooms_to_switch_off and self._take_room_switch_off(area_id, climate_active)
        if switch_off:
            self._rooms_switched_off.add(area_id)
        elif climate_active:
            self._rooms_switched_off.discard(area_id)
        if not climate_active:
            # Climate control disabled — do NOT send commands. A pinned valve is handed back
            # all the same, or the TRV could not regulate on its own.
            mode = MODE_IDLE
            power_fraction = 0.0
            if switch_off:
                await self._async_switch_devices_off(area_id, own_room.get("devices", []), targets)
            # The room target would make a TRV switched off or to min_temp heat on by itself
            await self._async_release_valves(
                area_id, own_room.get("devices", []), hand_back=area_id not in self._rooms_switched_off
            )
        elif waiting_for_data:
            mode = MODE_IDLE
            power_fraction = 0.0
            _LOGGER.debug(
                "Room '%s': waiting for first temperature reading or window state, skipping device control",
                area_id,
            )
        else:
            if not seed_pending:
                self._mode_seeded.add(area_id)
            try:
                await controller.async_apply(
                    mode,
                    targets,
                    power_fraction=power_fraction,
                    current_temp=current_temp,
                    exclude_eids=cycling_eids | coil_dry.controlled_eids | ac_dry.excluded_eids,
                    heating_boost_target=device_max_temp,
                    ac_heating_boost_target=ac_device_max_temp,
                    cooling_boost_target=device_min_temp,
                    heat_source_plan=heat_source_plan,
                    compressor_forced_on=compressor_forced_on or None,
                    compressor_forced_off=compressor_forced_off or None,
                    compressor_conflicting_modes=compressor_conflicting_modes or None,
                    compressor_group_modes=compressor_group_modes or None,
                    force_off=force_off,
                    window_open=window_open,
                    shared_eids=shared_eids,
                    resumed=coil_dry.resumed,
                )
            except Exception:  # noqa: BLE001
                _LOGGER.warning(
                    "Room '%s': climate service call failed",
                    area_id,
                    exc_info=True,
                )
            # Update compressor group member states (always, even after failed apply)
            for eid in all_device_eids:
                if self._compressor_manager.get_group_for_entity(eid) is None:
                    continue
                if eid in cycling_eids:
                    continue
                if eid in compressor_forced_off and eid not in compressor_forced_on:
                    self._compressor_manager.update_member(eid, False)
                elif eid in compressor_forced_on:
                    # Verify device is actually running before tracking as active.
                    # If user manually turned it off, respect that.
                    dev_state = self.hass.states.get(eid)
                    actually_on = (
                        (
                            dev_state is not None
                            and dev_state.state
                            not in (
                                "off",
                                "unavailable",
                                "unknown",
                            )
                        )
                        or self._compressor_manager.recently_started(eid, COMPRESSOR_STATE_SETTLE_SECONDS)
                        # A TRV kept off while RoomMind holds its valve open heats all the same (#537)
                        or bool(held_off_opening(eid))
                    )
                    self._compressor_manager.update_member(eid, actually_on)
                elif eid in coil_dry.compressor_active_eids or eid in ac_dry.drying_eids:
                    # coil_dry_mode="dry" and dry for humidity really run the compressor
                    self._compressor_manager.update_member(eid, True)
                elif eid in plan_parked_eids:
                    # A listed device is stopped by the plan; one the plan leaves out
                    # keeps whatever it was doing, so it counts when it really runs.
                    dev_state = self.hass.states.get(eid)
                    runs = eid in plan_unlisted_eids and dev_state is not None and dev_state.state in _COMPRESSOR_STATES
                    self._compressor_manager.update_member(eid, runs)
                elif mode != MODE_IDLE and eid in not_heating and (mode == MODE_HEATING or managed_follows_group):
                    # It cools by itself, unless its uniform-mode group heats. Until a unit that heats has
                    # taken over it still counts: the pause of an empty group would keep that room out for good.
                    counts = compressor_group_modes.get(eid) != "heat" or self._compressor_manager.is_only_active(eid)
                    self._compressor_manager.update_member(eid, counts)
                elif mode != MODE_IDLE:
                    self._compressor_manager.update_member(eid, True)
                else:
                    self._compressor_manager.update_member(eid, False)

        # --- Cover/blind automatic control ---
        # A room held off after a device was switched off keeps its shading: nobody touched the covers
        manual_target = is_override_active(room) and not is_override_off(room)
        cover_result = await self._cover_orchestrator.async_process(
            area_id=area_id,
            room=room,
            targets=targets,
            mode=mode,
            current_temp=current_temp,
            outdoor_temp=self.outdoor_temp_effective,
            q_solar=self._current_q_solar if room_solar is None else room_solar.q_now,
            predicted_peak_temp=controller.predicted_peak_temp,
            has_override=manual_target,
            window_open=raw_open,
            room_solar=room_solar,
        )

        # Track valve actuation during normal heating (skip excluded entities)
        if mode == MODE_HEATING:
            excluded = set(room.get("valve_protection_exclude", []))
            heating_eids = [eid for eid in get_trv_eids(own_room.get("devices", [])) if eid not in excluded]
            self._valve_manager.record_heating(heating_eids)

        mpc_active = False
        if has_external_sensor:
            try:
                _acs_heat = check_acs_can_heat(self.hass, room, outdoor_heating_max=_heating_max(settings))
                _ch, _cc = get_can_heat_cool(
                    room,
                    self.outdoor_temp_effective,
                    settings.get("outdoor_cooling_min", DEFAULT_OUTDOOR_COOLING_MIN),
                    settings.get("outdoor_heating_max", DEFAULT_OUTDOOR_HEATING_MAX),
                    acs_can_heat=_acs_heat,
                    override_active=is_override_active(room),
                )
                _T_out = (
                    self.outdoor_temp_effective
                    if self.outdoor_temp_effective is not None
                    else DEFAULT_OUTDOOR_TEMP_FALLBACK
                )
                mpc_active = is_mpc_active(
                    self._model_manager,
                    area_id,
                    _ch,
                    _cc,
                    current_temp or 20.0,
                    _T_out,
                    settings=settings,
                    room_sides=get_can_heat_cool(room, acs_can_heat=_acs_heat),
                )
            except Exception:  # noqa: BLE001
                mpc_active = False

        display_mode, display_pf = await self._observe_and_train(
            area_id=area_id,
            room=room,
            settings=settings,
            current_temp_raw=current_temp_raw,
            mode=mode,
            power_fraction=power_fraction,
            window_open=window_open,
            raw_open=raw_open,
            q_residual=q_residual,
            shading_factor=shading_factor,
            room_solar=room_solar,
            q_occupancy=q_occupancy,
            q_rebound=q_rebound,
            has_external_sensor=has_external_sensor,
            heat_source_plan=heat_source_plan,
            climate_active=climate_active,
            coil_dry_skip_training=coil_dry.skip_ekf_training or self._shared_coil_drying(shared_eids),
            supply_withheld=supply_withheld,
            ac_drying=ac_dry.active
            or (ac_dry.settling and mode == MODE_IDLE)
            or self._shared_air_drying(shared_eids, delivered_mode),
            compressor_held=compressor_forced_on,
            setback_eids=controller.setback_eids,
            delivered_mode=(delivered_mode if own_room["devices"] or shared_mode is not None else None)
            if shared_eids
            else _OWN_MODE,
            shared_power=self._shared.power(feeding_eids, delivered_mode)
            if shared_eids and (delivered_mode != mode or not own_room["devices"])
            else None,
        )

        room_state = self._build_room_state_dict(
            area_id=area_id,
            room=room,
            settings=settings,
            current_temp=current_temp,
            current_temp_raw=current_temp_raw,
            current_humidity=current_humidity,
            target_temp=target_temp,
            direct_target=controller.direct_target(mode, target_temp) if target_temp is not None else None,
            preheat=controller.preheat if controller.preheat and controller.preheat["mode"] == mode else None,
            setback=controller.setback_display(),
            targets=targets,
            schedule_temp_warnings=schedule_temp_warnings,
            display_mode=display_mode,
            display_pf=display_pf,
            heat_source_plan=heat_source_plan,
            heat_source_live={
                "heat_source_mode": heat_source_mode.mode,
                "heat_source_mode_origin": heat_source_mode.origin,
                "heat_source_override": (
                    room.get("heat_source_override") if is_heat_source_override_active(room) else None
                ),
                "heat_source_override_until": (
                    room.get("heat_source_override_until") if is_heat_source_override_active(room) else None
                ),
                "heat_source_schedule_index": heat_source_schedule_index,
                "heat_source_next_change": heat_source_next_change,
                "heat_source_waiting": bool(
                    heat_source_mode.forced_source
                    and heat_source_plan is not None
                    and heat_source_plan.active_sources == "none"
                ),
                "heat_source_reason": heat_source_plan.reason if heat_source_plan is not None else "",
                "heat_source_configuration_warning": heat_source_config_warning,
                "heat_source_schedule_warnings": heat_source_schedule_warnings,
            },
            device_max_temp=device_max_temp,
            ac_device_max_temp=ac_device_max_temp,
            boost_caps=(min(trv_caps) if trv_caps else None, min(ac_caps) if ac_caps else None),
            device_min_temp=device_min_temp,
            has_external_sensor=has_external_sensor,
            window_open=window_open,
            presence_away=presence_away,
            occupancy_vacant=occupancy_vacant,
            force_off=force_off,
            mode=mode,
            power_fraction=power_fraction,
            mold_risk_level=mold_risk_level,
            mold_surface_rh=mold_surface_rh,
            mold_surface_temp=mold_surface_temp,
            mold_prevention_active_room=mold_prevention_active_room,
            mold_prevention_temp_delta=mold_prevention_temp_delta,
            target_reason=target_reason,
            mold_boost=mold_boost,
            price_shift=price_shift,
            shading_factor=shading_factor,
            q_occupancy=q_occupancy,
            # Radiators only. Heating: what stopping now would leave behind; otherwise the
            # afterglow released now
            q_residual=(
                0.0
                if not radiator
                else compute_residual_heat(
                    0.0, system_type, heat_run[1], heat_run[0], residual_scale, residual_tau_learned
                )
                if mode == MODE_HEATING and heat_run is not None
                else 0.0
                if mode == MODE_HEATING
                else q_residual
            ),
            cover_eids=cover_eids,
            cover_result=cover_result,
            mpc_active=mpc_active,
            compressor_protection_reason=compressor_protection_reason,
            compressor_protection_until=compressor_protection_until,
            coil_dry=coil_dry,
        )
        pause = (
            outdoor_pause(
                room,
                current_temp,
                targets,
                display_mode,
                self.outdoor_temp_effective,
                settings.get("outdoor_cooling_min", DEFAULT_OUTDOOR_COOLING_MIN),
                _heating_max(settings),
                check_acs_can_heat(self.hass, room, outdoor_heating_max=_heating_max(settings)),
                self._outdoor_pause_shown.get(area_id),
            )
            if climate_active and not window_open and not waiting_for_data
            else None
        )
        room_state["outdoor_pause"] = pause
        if pause is None:
            self._outdoor_pause_shown.pop(area_id, None)
        else:
            self._outdoor_pause_shown[area_id] = pause["mode"]
        # Sun sensor (#303), only in rooms with one: what the room gets behind its covers, and the status
        solar_status = self._solar_sensors.status(area_id)
        if solar_status is not None:
            room_state["solar_sensor"] = solar_status
        if room_solar is not None:
            room_state["solar_input"] = room_solar.q_effective
        if group_wanted_mode is not None:
            room_state["group_wanted_mode"] = group_wanted_mode
        if compressor_protection_reason == "uniform_mode":
            # The way the outdoor unit runs; the room's own way still pending reads as switching
            wanted = {MODE_HEATING: "heat", MODE_COOLING: "cool"}.get(group_wanted_mode or "")
            running = next(
                (m for e in all_device_eids if (m := self._compressor_manager.group_mode(e, resting=False))), None
            )
            room_state["uniform_group_mode"] = None if running == wanted else running
        if managed_follows_group:
            room_state["managed_follows_group"] = True
        room_state.update(air_quality)
        room_state.update(humidity_control)
        if waiting_for_data:
            room_state["waiting_for_data"] = True
        return room_state

    def room_solar(self, area_id: str) -> RoomSolar | None:
        """The room's sun sensor input of the last cycle (analytics forecast), None on the weather model."""
        return self._room_solar.get(area_id)

    def _note_model_inputs(
        self,
        area_id: str,
        ekf_mode: str | None,
        ekf_pf: float,
        shading_factor: float | None,
        q_residual: float,
        q_occupancy: float,
        room_solar: RoomSolar | None = None,
    ) -> None:
        """Keep the inputs the EKF learned from this cycle for the history (analytics backtest).

        The history's heating_power is the commanded share; the model learns from the delivered
        one (and from the sun behind the covers), so a backtest needs these to judge the model.
        """
        if ekf_mode not in (MODE_HEATING, MODE_COOLING, MODE_IDLE):
            self._model_inputs.pop(area_id, None)
            return
        sign = 1.0 if ekf_mode == MODE_HEATING else -1.0 if ekf_mode == MODE_COOLING else 0.0
        self._model_inputs[area_id] = {
            "model_power": round(sign * ekf_pf, 3),
            "model_solar": round(
                self._current_q_solar * (shading_factor if shading_factor is not None else 0.0)
                if room_solar is None
                else room_solar.q_effective,
                3,
            ),
            "model_residual": round(q_residual, 3),
            "model_occupancy": q_occupancy,
        }

    async def _observe_and_train(
        self,
        *,
        area_id: str,
        room: dict,
        settings: dict,
        current_temp_raw: float | None,
        mode: str,
        power_fraction: float,
        window_open: bool,
        raw_open: bool,
        q_residual: float,
        shading_factor: float | None,
        q_occupancy: float,
        has_external_sensor: bool,
        heat_source_plan: Any | None,
        room_solar: RoomSolar | None = None,
        q_rebound: float | None = None,
        climate_active: bool,
        coil_dry_skip_training: bool = False,
        supply_withheld: bool = False,
        ac_drying: bool = False,
        compressor_held: set[str] | None = None,
        setback_eids: Iterable[str] = (),
        delivered_mode: Any = _OWN_MODE,
        shared_power: float | None = None,
    ) -> tuple[str, float]:
        """Observe device state, train EKF, compute display mode.

        ``delivered_mode``: what a room with a shared device really gets (#276), None when unknown;
        ``shared_power``: the power that device was told, not the one this room wished for.

        Returns (display_mode, display_pf).
        """
        # observed_mode/observed_pf: only populated when climate control is off
        observed_mode: str | None = None
        observed_pf = 0.0

        if not climate_active:
            # Climate control disabled (learn-only) — observe device state
            # for training and display.
            observed_mode, observed_pf = self._observe_device_action(room)
            if observed_mode is None and self._devices_lack_hvac_action(room):
                # No hvac_action on any device — fall back to temp-vs-setpoint
                # inference for approximate training (better than skipping).
                # Don't infer for other None reasons (conflicts, unavailable).
                inferred = self._infer_device_mode(room)
                observed_mode = inferred
                observed_pf = 1.0 if inferred != MODE_IDLE else 0.0
            if observed_mode is not None and observed_mode != MODE_IDLE:
                _LOGGER.debug(
                    "Room '%s': device self-regulating (%s), using for training",
                    area_id,
                    observed_mode,
                )

        # For Managed Mode rooms, observe actual device state for display + training.
        # The controller's mode is "intent" (device told to heat), but the device
        # self-regulates and may be idle at setpoint.  See #69.
        managed_display_mode: str | None = None
        managed_display_pf = 0.0
        if climate_active and not has_external_sensor:
            obs_mode, obs_pf = self._observe_device_action(room)
            if obs_mode is not None:
                managed_display_mode = obs_mode
                managed_display_pf = obs_pf
            else:
                managed_display_mode = self._infer_device_mode(room)
                managed_display_pf = 1.0 if managed_display_mode != MODE_IDLE else 0.0

        # Determine mode for EKF training: use observed device state when
        # RoomMind doesn't directly control the device (see #36, #69).
        if climate_active:
            if has_external_sensor:
                # Full Control: controller's commanded mode is truth
                ekf_mode: str | None = mode
                ekf_pf = power_fraction
                # When heat source orchestration is active, adjust ekf_pf to
                # reflect the actual power delivered (not all devices may be
                # heating).
                if heat_source_plan is not None and heat_source_plan.commands:
                    ekf_pf = _orchestrated_training_power(heat_source_plan)
                if delivered_mode is not _OWN_MODE and shared_power is not None:
                    ekf_mode = delivered_mode
                    ekf_pf = 0.0 if delivered_mode in (None, MODE_IDLE) else shared_power
            else:
                # Managed Mode: device self-regulates, use observed/inferred
                # state to avoid training "always heating" (#69).
                ekf_mode = managed_display_mode
                ekf_pf = managed_display_pf
        else:
            ekf_mode = observed_mode  # may be None → skip training
            ekf_pf = observed_pf

        # HA drops calls to unavailable entities and a TRV with an empty battery keeps its
        # valve where it was: with every device unavailable the heat input is unknown (#229)
        if ekf_mode is not None and self._devices_unavailable(room):
            ekf_mode = None
            ekf_pf = 0.0

        # --- Observation-based corrections on the training mode (#150, #241) ---
        # Ghost-heating guard: in Full Control the controller's commanded mode
        # can diverge from what the device actually does.  Near target with
        # setpoint_mode="direct" a device's internal hysteresis can block
        # firing even while RoomMind commands heating/cooling.  Without this
        # guard the EKF receives a heating/cooling label for a period where no
        # energy actually entered the room, which drives alpha toward its
        # upper bound via cross-covariance with a negative innovation.
        # We only override to idle when all active devices unambiguously
        # report idle/off — heating/cooling observations keep the commanded
        # power_fraction so MPC throttling (e.g. pf=0.3) is preserved.
        q_residual_training = q_residual
        # A pinned valve heats whatever its TRV reports; the TRVZB says idle once its own sensor is warm
        valve_held = ekf_mode == MODE_HEATING and any(
            held_opening(eid) for eid in get_valve_entities(room.get("devices", []))
        )
        if climate_active and has_external_sensor and ekf_mode in (MODE_HEATING, MODE_COOLING) and not valve_held:
            obs_mode, _ = self._observe_device_action(room)
            if obs_mode == MODE_IDLE:
                _LOGGER.debug(
                    "Room '%s': ghost-heating guard — commanded %s but devices idle, training as idle",
                    area_id,
                    ekf_mode,
                )
                ekf_mode = MODE_IDLE
                ekf_pf = 0.0
                q_residual_training = 0.0

        # Its group's boiler waits for more rooms or its start delay: no heat comes, the
        # radiator's afterglow stays in q_residual (the tracker saw the stop)
        if supply_withheld and ekf_mode in (MODE_HEATING, MODE_COOLING):
            ekf_mode = MODE_IDLE
            ekf_pf = 0.0

        # Delivered power as the training label (not the commanded one): a TRV's own
        # P band or an AC's control loop runs at (nearly) full output from pf ~0.1 on,
        # so commanded-pf labels inflated beta_h 3-30x in the simulation.
        if climate_active and has_external_sensor and ekf_mode in (MODE_HEATING, MODE_COOLING):
            ekf_pf = self._delivered_training_power(room, ekf_mode, ekf_pf, heat_source_plan)

        # Zero-power normalization: heat source orchestration may yield
        # mean(pf)=0 while the commanded mode is still heating/cooling.
        # Without this the predict step inflates Q_BETA_H through a zero
        # Jacobian (F[0][2]=pf=0) — variance grows without an observable
        # signal and destabilises the alpha↔beta coupling.  Downgrade to idle
        # for a consistent training batch.
        if ekf_mode in (MODE_HEATING, MODE_COOLING) and ekf_pf == 0.0:
            ekf_mode = MODE_IDLE
            q_residual_training = 0.0

        # Compressor min-run hold (#436): the room is IDLE but a held unit keeps running.
        # Training that as idle drifts alpha and empties the rebound charge mid-run, so
        # the step is skipped and the charge follows the unit actually running.
        hold_running: str | None = None
        if climate_active and has_external_sensor and compressor_held and ekf_mode == MODE_IDLE:
            obs_mode, _ = self._observe_device_action(room, compressor_held)
            if obs_mode in (MODE_HEATING, MODE_COOLING):
                hold_running = obs_mode

        # Update thermal model with observation (EKF online learning).
        # The filter must NOT train with a degenerate outdoor fallback (e.g.
        # using room temp when the sensor is unavailable): F[0][1] collapses
        # toward 0, alpha drifts under process noise and eventually pegs at
        # the upper bound (see #301).  Skip the update — and flush any
        # accumulated batch — when no real outdoor source is available.
        # Same flush for a coil dry run in "dry" mode: the compressor is really
        # cooling, so training that window as idle would drift alpha (spec 9.3).
        learning_disabled = settings.get("learning_disabled_rooms", [])
        learning_active = area_id not in learning_disabled
        if (
            learning_active
            and not coil_dry_skip_training
            and not ac_drying
            and hold_running is None
            and current_temp_raw is not None
            and self.outdoor_temp_effective is not None
        ):
            can_heat, can_cool = get_can_heat_cool(
                room, acs_can_heat=check_acs_can_heat(self.hass, room, outdoor_heating_max=_heating_max(settings))
            )
            self._ekf_training.process(
                area_id=area_id,
                current_temp=current_temp_raw,
                T_outdoor=self.outdoor_temp_effective,
                ekf_mode=ekf_mode,
                ekf_pf=ekf_pf,
                window_open=window_open,
                raw_open=raw_open,
                q_residual=q_residual_training,
                # A sun sensor's input already sits behind the covers where it should
                shading_factor=(shading_factor if shading_factor is not None else 0.0) if room_solar is None else 1.0,
                q_solar=self._current_q_solar if room_solar is None else room_solar.q_effective,
                can_heat=can_heat,
                can_cool=can_cool,
                dt_minutes=UPDATE_INTERVAL / 60.0,
                q_occupancy=q_occupancy,
                q_rebound=q_rebound,
            )
            self._note_model_inputs(
                area_id, ekf_mode, ekf_pf, shading_factor, q_residual_training, q_occupancy, room_solar
            )
        else:
            self._model_inputs.pop(area_id, None)
            # A held unit or a coil dry run keeps the old resume (learn the change across the
            # pause): in the sim it offsets the air relaxing after a heating run, a resync
            # gave beta_s 3.2 -> 5.0 in compressor-hold-mixed-room.
            # Dry for humidity (#440) runs for hours: learning its whole change as one step dragged
            # alpha up 5x (sim ac-dry-humid-summer), so the model resyncs after it. Idle steps of
            # the first 30 min after it are left out too: the air warming back to the walls went
            # into beta_s (3.1 vs 1.2) and, as rebound charge, into beta_c (ratio 4.7, sim ac-dry-cooling-day)
            device_pause = hold_running is not None or coil_dry_skip_training
            observed = learning_active and current_temp_raw is not None and self.outdoor_temp_effective is not None
            self._ekf_training.clear(area_id, resync=not (device_pause and observed))
        # Same mode the EKF learns from, so the charge matches its labels.
        self._rebound_tracker.update(area_id, hold_running or ekf_mode)

        # Update mode-start tracking for min-run enforcement in the next cycle
        _prev_mode = self._previous_modes.get(area_id, MODE_IDLE)
        if mode != MODE_IDLE and _prev_mode != mode:
            self._mode_on_since[area_id] = time.time()
        elif mode == MODE_IDLE:
            self._mode_on_since.pop(area_id, None)
        if mode == MODE_IDLE and any(
            get_setback_auto_off(room["devices"], eid) and runs_by_itself(self.hass, eid, self._reports_idle)
            for eid in {*setback_eids, *(compressor_held or ())}
        ):
            # The unit still runs by itself or for its group: no pause yet that setback_auto_off could end (#692)
            self._idle_since[area_id] = time.time()
        elif mode == MODE_IDLE:
            self._idle_since.setdefault(area_id, time.time())
        else:
            self._idle_since.pop(area_id, None)
            self._last_run_pf[area_id] = power_fraction
        self._previous_modes[area_id] = mode

        # Compute display mode: show actual device state when RoomMind doesn't
        # directly control the device, without affecting internal tracking
        # (residual heat, valve actuation, _previous_modes).  See #36, #69.
        if climate_active:
            if has_external_sensor:
                # Full Control: controller's mode is authoritative
                display_mode = mode
                display_pf = power_fraction
                if compressor_held and mode == MODE_IDLE:
                    # The room is satisfied, but the held unit keeps running until its min run ends (#452)
                    held_mode, held_pf = self._observe_device_action(room, compressor_held)
                    if held_mode is None:
                        held_mode = self._infer_device_mode(room, compressor_held)
                        held_pf = 1.0 if held_mode != MODE_IDLE else 0.0
                    if held_mode != MODE_IDLE:
                        # A held valve sits at the minimum opening, not at the last run's power
                        if any(is_hold_throttled(eid) for eid in compressor_held) or all(
                            held_opening(eid) is not None for eid in compressor_held
                        ):
                            held_pf = MIN_POWER_FRACTION
                        else:
                            held_pf = self._last_run_pf.get(area_id, held_pf)
                    display_mode, display_pf = held_mode, held_pf
            else:
                # Managed Mode: show observed/inferred device state (#69)
                display_mode = managed_display_mode if managed_display_mode is not None else mode
                display_pf = managed_display_pf if managed_display_mode is not None else power_fraction
        else:
            if observed_mode is not None and observed_mode != MODE_IDLE:
                display_mode = observed_mode
                display_pf = observed_pf
            elif observed_mode is None:
                display_mode = self._infer_device_mode(room)
                display_pf = 1.0 if display_mode != MODE_IDLE else 0.0
            else:
                display_mode = MODE_IDLE
                display_pf = 0.0

        return display_mode, display_pf

    def _build_room_state_dict(
        self,
        *,
        area_id: str,
        room: dict,
        settings: dict,
        current_temp: float | None,
        current_temp_raw: float | None,
        current_humidity: float | None,
        target_temp: float | None,
        direct_target: float | None = None,
        preheat: dict[str, Any] | None = None,
        setback: dict[str, Any] | None = None,
        targets: TargetTemps,
        schedule_temp_warnings: list[dict[str, Any]],
        display_mode: str,
        display_pf: float,
        heat_source_plan: HeatSourcePlan | None,
        device_max_temp: float | None,
        ac_device_max_temp: float | None,
        device_min_temp: float | None,
        has_external_sensor: bool,
        boost_caps: tuple[float | None, float | None] = (None, None),
        window_open: bool,
        presence_away: bool,
        occupancy_vacant: bool,
        force_off: bool,
        mode: str,
        power_fraction: float,
        mold_risk_level: str | None,
        mold_surface_rh: float | None,
        mold_surface_temp: float | None,
        mold_prevention_active_room: bool,
        mold_prevention_temp_delta: float,
        shading_factor: float | None,
        target_reason: str = "",
        mold_boost: float = 0.0,
        price_shift: tuple[float, float] = (0.0, 0.0),
        q_occupancy: float,
        cover_eids: list[str],
        q_residual: float = 0.0,
        cover_result: CoverResult,
        mpc_active: bool,
        compressor_protection_reason: str | None = None,
        compressor_protection_until: float | None = None,
        coil_dry: CoilDryRoomResult | None = None,
        heat_source_live: dict[str, Any] | None = None,
    ) -> dict:
        """Build the final room state dictionary."""
        _room_devices = room.get("devices", [])
        _direct_eids = get_direct_setpoint_eids(_room_devices)
        # Directness is evaluated only over the devices actually driven in the
        # current mode: cooling only ever commands ACs (TRVs are turned off),
        # heating can command both. Including mode-irrelevant devices in the
        # check previously made a room with a direct AC + a proportional TRV
        # display the TRV's proportional boost value for the AC too, even
        # though async_apply() (see mpc_controller) already sends the correct
        # direct target to the AC. (#device_setpoint mixed-mode display bug)
        _mode_relevant_eids: set[str] = (
            set(get_ac_eids(_room_devices)) if mode == MODE_COOLING else set(get_all_entity_ids(_room_devices))
        )
        if mode == MODE_HEATING:
            _mode_relevant_eids -= acs_not_heating(room, outdoor_heating_max=_heating_max(settings))
        _shown_acs = [eid for eid in get_ac_eids(_room_devices) if eid in _mode_relevant_eids]
        _all_direct = bool(_mode_relevant_eids) and _mode_relevant_eids <= _direct_eids
        _direct_offsets = get_setpoint_offsets(_room_devices) if has_external_sensor else {}
        # One shown value only when every driven device agrees on the offset
        _relevant_offsets = {_direct_offsets.get(eid, 0.0) for eid in _mode_relevant_eids}
        _display_offset = _relevant_offsets.pop() if _all_direct and len(_relevant_offsets) == 1 else 0.0
        # Same rule for the learned AC sensor offset: shown only when the room's proportional ACs agree
        _head_shift = 0.0
        if has_external_sensor and mode in (MODE_HEATING, MODE_COOLING):
            _intent = "heat" if mode == MODE_HEATING else "cool"
            _shifts = {self._head_offsets.offset(eid, _intent) for eid in _shown_acs if eid not in _direct_eids}
            _head_shift = _shifts.pop() if len(_shifts) == 1 else 0.0
        _ac_heat_shifts = (
            {
                eid: self._head_offsets.offset(eid, "heat")
                for eid in get_ac_eids(_room_devices)
                if eid not in _direct_eids
            }
            if has_external_sensor
            else {}
        )
        _ac_boosts = _ac_boost_limits(_room_devices, _direct_eids, settings)
        # One shown limit only when the room's proportional ACs agree, like the head offset
        _shown_boosts = {boost for eid, boost in _ac_boosts.items() if eid in _shown_acs}

        return {
            "area_id": area_id,
            "current_temp": current_temp,
            "current_temp_raw": current_temp_raw,
            "current_humidity": current_humidity,
            "target_temp": target_temp,
            "heat_target": targets.heat,
            "cool_target": targets.cool,
            "schedule_temp_warnings": schedule_temp_warnings,
            "mode": display_mode,
            "commanded_mode": mode,
            "heating_power": round(display_pf * 100) if display_mode != MODE_IDLE else 0,
            "device_setpoint": self._compute_device_setpoint_orchestrated(
                heat_source_plan,
                current_temp,
                target_temp,
                device_max_temp,
                ac_device_max_temp,
                direct_eids=_direct_eids,
                direct_offsets=_direct_offsets,
                direct_target=direct_target,
                head_offsets=_ac_heat_shifts,
                boost_caps=boost_caps,
                ac_boosts=_ac_boosts,
            )
            if heat_source_plan is not None
            else self._compute_device_setpoint(
                mode,
                power_fraction,
                current_temp,
                target_temp,
                has_external_sensor,
                device_max_temp=device_max_temp,
                ac_device_max_temp=ac_device_max_temp,
                device_min_temp=device_min_temp,
                has_thermostats=bool(get_trv_eids(_room_devices)),
                has_acs=bool(_shown_acs),
                all_direct=_all_direct,
                direct_offset=_display_offset,
                direct_target=direct_target,
                head_offset=_head_shift,
                boost_caps=boost_caps,
                ac_boost=_shown_boosts.pop() if len(_shown_boosts) == 1 else None,
            ),
            "window_open": window_open,
            **build_override_live(
                room,
                suppressed=is_override_suppressed(room, settings, presence_away),
            ),
            "active_schedule_index": self._get_active_schedule_index(room),
            "confidence": self._model_manager.get_confidence(area_id),
            "mpc_active": mpc_active,
            "preheat": preheat,
            "setback": setback,
            "presence_away": presence_away,
            "occupancy_vacant": occupancy_vacant,
            "force_off": force_off,
            "mold_risk_level": mold_risk_level,
            "mold_surface_rh": (round(mold_surface_rh, 1) if mold_surface_rh is not None else None),
            "mold_surface_temp": (round(mold_surface_temp, 1) if mold_surface_temp is not None else None),
            "mold_prevention_active": mold_prevention_active_room,
            "mold_prevention_delta": mold_prevention_temp_delta,
            "target_reason": target_reason,
            "mold_boost": mold_boost,
            "price_shift_heat": price_shift[0],
            "price_shift_cool": price_shift[1],
            "price_level": self._price_manager.signal.current_level if self._price_manager.signal else None,
            "shading_factor": shading_factor,
            "q_occupancy": q_occupancy,
            "q_residual": q_residual,
            "n_observations": self._model_manager.get_n_observations(area_id),
            "blind_position": (self._cover_orchestrator.get_current_position(area_id) if cover_eids else None),
            "cover_auto_paused": (self._cover_orchestrator.is_user_override_active(area_id) if cover_eids else False),
            "cover_override_until": (self._cover_orchestrator.get_user_override_until(area_id) if cover_eids else None),
            "cover_reason": (cover_result.decision.reason if cover_eids else ""),
            "cover_forced_reason": (cover_result.forced_reason if cover_eids else ""),
            "active_cover_schedule_index": (cover_result.active_cover_schedule_index if cover_eids else -1),
            "active_heat_sources": self._heat_source_states.get(area_id),
            **(
                heat_source_live
                or {
                    "heat_source_mode": "auto",
                    "heat_source_mode_origin": "default",
                    "heat_source_override": None,
                    "heat_source_override_until": None,
                    "heat_source_schedule_index": -1,
                    "heat_source_next_change": None,
                    "heat_source_waiting": False,
                    "heat_source_reason": "",
                    "heat_source_configuration_warning": "",
                    "heat_source_schedule_warnings": [],
                }
            ),
            "compressor_protection_active": compressor_protection_reason is not None,
            "compressor_protection_reason": compressor_protection_reason,
            "compressor_protection_until": compressor_protection_until,
            "coil_dry_active": bool(coil_dry and coil_dry.active),
            "coil_dry_phase": coil_dry.phase if coil_dry else None,
            "coil_dry_until": coil_dry.until if coil_dry else None,
            "coil_dry_entities": sorted(coil_dry.controlled_eids) if coil_dry else [],
        }

    @staticmethod
    def _compute_device_setpoint_orchestrated(
        heat_source_plan: HeatSourcePlan,
        current_temp: float | None,
        target_temp: float | None,
        device_max_temp: float | None,
        ac_device_max_temp: float | None,
        direct_eids: set[str] | None = None,
        direct_offsets: dict[str, float] | None = None,
        direct_target: float | None = None,
        head_offsets: dict[str, float] | None = None,
        boost_caps: tuple[float | None, float | None] = (None, None),
        ac_boosts: dict[str, float] | None = None,
    ) -> float | None:
        """Compute device setpoint from the orchestrated heat source plan.

        ``head_offsets`` are the learned heating offsets of proportional ACs; an AC's value
        is shown in its own frame, as async_apply() sends it. ``boost_caps`` (TRV, AC) are
        the highest heating setpoints the devices get (``boost_cap_ha``, °C). ``ac_boosts``
        is how far past the target each proportional AC may be set (slider, ``max_boost``).
        """
        if current_temp is None or target_temp is None:
            return None
        # Find the most representative active command
        active_cmds = [c for c in heat_source_plan.commands if c.active]
        if not active_cmds:
            return None
        # Pick the first active command (primary preferred, then secondary)
        cmd = active_cmds[0]
        if direct_eids and cmd.entity_id in direct_eids:
            base = direct_target if direct_target is not None else target_temp
            sp = base + (direct_offsets or {}).get(cmd.entity_id, 0.0)
            if cmd.device_type == "thermostat":
                return _within_device_range(sp, None, device_max_temp, boost_caps[0])
            return _within_device_range(sp, None, ac_device_max_temp, boost_caps[1])
        if cmd.device_type == "thermostat":
            boost = device_max_temp if device_max_temp is not None else HEATING_BOOST_TARGET
            cap = boost_caps[0]
        else:
            boost = ac_device_max_temp if ac_device_max_temp is not None else AC_HEATING_BOOST_TARGET
            cap = boost_caps[1]
        sp = round(current_temp + cmd.power_fraction * (boost - current_temp), 1)
        sp = max(target_temp, sp)
        sp = min(boost, sp)
        if cmd.device_type == "ac" and ac_boosts and cmd.entity_id in ac_boosts:
            sp = min(sp, target_temp + ac_boosts[cmd.entity_id])
        shift = 0.0
        if cmd.device_type == "ac" and head_offsets:
            shift = head_offsets.get(cmd.entity_id, 0.0)
            sp = min(boost, round(sp + shift, 1))
        return _within_boost_cap(sp, cap, target_temp + shift, boost)

    @staticmethod
    def _compute_device_setpoint(
        mode: str,
        power_fraction: float,
        current_temp: float | None,
        target_temp: float | None,
        has_external_sensor: bool,
        device_max_temp: float | None = None,
        device_min_temp: float | None = None,
        has_thermostats: bool = True,
        ac_device_max_temp: float | None = None,
        has_acs: bool = False,
        all_direct: bool = False,
        direct_offset: float = 0.0,
        direct_target: float | None = None,
        head_offset: float = 0.0,
        boost_caps: tuple[float | None, float | None] = (None, None),
        ac_boost: float | None = None,
    ) -> float | None:
        """Compute the device setpoint for UI display (Full Control only).

        ``head_offset`` is the learned AC sensor offset; it moves an AC-only room's value
        into the device's frame, as async_apply() sends it. ``boost_caps`` (TRV, AC) are the
        highest heating setpoints the devices get (``boost_cap_ha``, °C). ``ac_boost`` is how
        far past the target the room's proportional ACs may be set (slider, ``max_boost``).
        """
        if not has_external_sensor or current_temp is None or target_temp is None:
            return None
        if all_direct:
            sp = (direct_target if direct_target is not None else target_temp) + direct_offset
            # As _call() clamps it: TRV range while a TRV room heats, else the AC range
            if has_thermostats and mode != MODE_COOLING:
                return _within_device_range(sp, None, device_max_temp, boost_caps[0])
            return _within_device_range(sp, device_min_temp, ac_device_max_temp, boost_caps[1])

        if mode == MODE_HEATING:
            # A room with TRVs shows the TRV setpoint, else the AC heating one (as async_apply sends it, #507)
            if has_thermostats:
                boost = device_max_temp if device_max_temp is not None else HEATING_BOOST_TARGET
            else:
                boost = ac_device_max_temp if ac_device_max_temp is not None else AC_HEATING_BOOST_TARGET
            if not has_thermostats and not has_acs:
                return None
            sp = round(current_temp + power_fraction * (boost - current_temp), 1)
            sp = max(target_temp, sp)
            sp = min(boost, sp)
            if has_thermostats:
                return _within_boost_cap(sp, boost_caps[0], target_temp, boost)
            if ac_boost is not None:
                sp = min(sp, target_temp + ac_boost)
            sp = min(boost, round(sp + head_offset, 1))
            return _within_boost_cap(sp, boost_caps[1], target_temp + head_offset, boost)

        if mode == MODE_COOLING and has_acs:
            boost = device_min_temp if device_min_temp is not None else AC_COOLING_BOOST_TARGET
            sp = round(current_temp - power_fraction * (current_temp - boost), 1)
            sp = max(boost, sp)
            sp = min(target_temp, sp)
            if ac_boost is not None:
                sp = max(sp, target_temp - ac_boost)
            return max(boost, round(sp + head_offset, 1))

        return None

    def _observe_head_offsets(
        self, room: dict, room_temp: float | None, shared_eids: frozenset[str] = frozenset()
    ) -> None:
        """Feed each AC's own reading against a fresh room reading into the offset tracker."""
        now = time.time()
        for device_eid in get_ac_eids(room.get("devices", [])):
            state = self.hass.states.get(device_eid)
            eid = shared_offset_key(device_eid, room["area_id"]) if device_eid in shared_eids else device_eid
            if state is None or state.state in ("unavailable", "unknown"):
                self._head_offsets.observe(eid, None, None, None, now)
                continue
            raw = state.attributes.get("current_temperature")
            try:
                device_temp = ha_temp_to_celsius(self.hass, float(raw)) if raw is not None else None
            except (TypeError, ValueError):
                device_temp = None
            # Only a unit that is on: the idle offset is used for the setback, where the unit stays
            # on, and some integrations stop updating current_temperature while the unit is off
            action = state.attributes.get("hvac_action") if state.state in _HEAD_OFFSET_HVAC_MODES else None
            self._head_offsets.observe(eid, action, device_temp, room_temp, now)

    def _read_device_temp(self, room: dict) -> float | None:
        """Read current_temperature from the first thermostat or AC entity."""
        for entity_id in get_all_entity_ids(room.get("devices", [])):
            state = self.hass.states.get(entity_id)
            if state and state.attributes.get("current_temperature") is not None:
                try:
                    return float(state.attributes["current_temperature"])
                except (ValueError, TypeError):
                    continue
        return None

    def _observe_device_action(self, room: dict, entity_ids: Iterable[str] | None = None) -> tuple[str | None, float]:
        """Observe actual hvac_action from climate devices for model training.

        When climate control is disabled, devices may still self-regulate.
        This method reads the actual device state so the EKF receives
        correct mode information instead of blindly assuming idle.

        Returns (observed_mode, power_fraction):
          - ("heating", 1.0) / ("cooling", 1.0) / ("idle", 0.0) when conclusive
          - (None, 0.0) when state is unobservable (caller should skip training)

        ``entity_ids`` limits the observation to these devices (default: all of the room).
        """
        dominated: str | None = None

        for eid in entity_ids if entity_ids is not None else get_all_entity_ids(room.get("devices", [])):
            state = self.hass.states.get(eid)
            if state is None or state.state in ("unavailable", "unknown"):
                continue

            # Device explicitly off → conclusively idle
            if state.state == "off":
                if dominated is None:
                    dominated = "idle"
                continue

            # Device in an active hvac_mode → need hvac_action to determine firing
            action = state.attributes.get("hvac_action")
            if action is None:
                # No hvac_action attribute → can't tell if firing → unobservable
                return (None, 0.0)

            if action in ("heating", "preheating"):
                if dominated == "cooling":
                    return (None, 0.0)  # conflicting → skip
                dominated = "heating"
            elif action == "cooling":
                if dominated == "heating":
                    return (None, 0.0)  # conflicting → skip
                dominated = "cooling"
            elif action in ("idle", "off"):
                if dominated is None:
                    dominated = "idle"
            else:
                # drying, fan, etc. — unknown thermal effect → skip
                return (None, 0.0)

        if dominated is None:
            return (None, 0.0)  # no devices or all unavailable

        pf = 1.0 if dominated in ("heating", "cooling") else 0.0
        return (dominated, pf)

    def _delivered_training_power(
        self, room: dict, mode: str, commanded_pf: float, heat_source_plan: Any | None
    ) -> float:
        """Share of the driven devices that report running in ``mode`` (EKF training label).

        Driven devices: the plan's active commands with orchestration, else every device
        that is not off (without the ACs of a heat only room with thermostats). A parked
        device still running (compressor hold) delivers, so it counts as well. A heat pump that is defrosting delivers no heat (0.0).
        TRVs with direct valve control count with the opening they are held at, devices
        without a usable ``hvac_action`` with their commanded pf; no observable device at
        all keeps ``commanded_pf``.
        """
        running_actions = ("heating", "preheating") if mode == MODE_HEATING else ("cooling",)
        if heat_source_plan is not None and heat_source_plan.commands:
            driven = {c.entity_id: c.power_fraction for c in heat_source_plan.commands if c.active}
            parked = [c.entity_id for c in heat_source_plan.commands if not c.active]
        else:
            driven = dict.fromkeys(get_all_entity_ids(room.get("devices", [])), commanded_pf)
            parked = []
            if mode == MODE_HEATING:
                # ACs that sit heating out (#476); a fan_only unit would read as delivering nothing
                parked = sorted(acs_not_heating(room, outdoor_heating_max=self._outdoor_heating_max()))
                for eid in parked:
                    driven.pop(eid, None)
        valve_eids = get_valve_entities(room.get("devices", []))
        labels: list[float] = []
        for eid, pf in driven.items():
            state = self.hass.states.get(eid)
            if state is None or state.state in ("unavailable", "unknown"):
                continue
            held = held_opening(eid) if eid in valve_eids and mode == MODE_HEATING else None
            if state.state == "off" and (held is None or held_off_opening(eid) is None):
                continue
            action = state.attributes.get("hvac_action")
            if eid in valve_eids and mode == MODE_HEATING:
                # The valve sits at the opening RoomMind holds; its hvac_action says only that it is
                # open, and a TRV that is kept off while its valve is held (#537) says nothing at all
                labels.append(held if held is not None else pf)
            elif action in running_actions:
                labels.append(1.0)
            elif action in ("idle", "off", "heating", "preheating", "cooling", "defrosting"):
                labels.append(0.0)
            else:
                labels.append(pf)
        for eid in parked:
            state = self.hass.states.get(eid)
            if state is not None and state.attributes.get("hvac_action") in running_actions:
                labels.append(1.0)
        return sum(labels) / len(labels) if labels else commanded_pf

    def _devices_unavailable(self, room: dict) -> bool:
        """Return True when the room has devices and every one of them reports unavailable."""
        eids = get_all_entity_ids(room.get("devices", []))
        return bool(eids) and all(
            (state := self.hass.states.get(eid)) is not None and state.state == "unavailable" for eid in eids
        )

    def _devices_lack_hvac_action(self, room: dict) -> bool:
        """Return True if at least one active device lacks hvac_action.

        Used to distinguish 'missing attribute' from other reasons
        _observe_device_action returns None (conflicts, unavailable, etc.).
        """
        for eid in get_all_entity_ids(room.get("devices", [])):
            state = self.hass.states.get(eid)
            if state is None or state.state in ("unavailable", "unknown", "off"):
                continue
            if state.attributes.get("hvac_action") is None:
                return True
        return False

    def _infer_device_mode(self, room: dict, entity_ids: Iterable[str] | None = None) -> str:
        """Infer heating/cooling from hvac_mode when hvac_action is unavailable.

        Compares current_temperature to the device setpoint to avoid showing
        'Heating' when the thermostat is in heat mode but already at target.
        Used for display and as a fallback for EKF training when hvac_action
        is missing (Managed Mode and learn-only mode).  See #69, #332.

        Handles single-setpoint modes ('heat', 'cool') and range modes
        ('heat_cool', 'auto') — the latter via ``target_temp_low`` /
        ``target_temp_high``.  A range mode without explicit low/high
        setpoints is ambiguous, so it stays idle (conservative, see #332).
        """
        for eid in entity_ids if entity_ids is not None else get_all_entity_ids(room.get("devices", [])):
            state = self.hass.states.get(eid)
            if state is None or state.state in ("unavailable", "unknown", "off"):
                continue
            current = state.attributes.get("current_temperature")
            setpoint = state.attributes.get("temperature")
            if state.state == "heat":
                if current is not None and setpoint is not None and current >= setpoint:
                    continue  # at or above setpoint — not actively heating
                return MODE_HEATING
            if state.state == "cool":
                if current is not None and setpoint is not None and current <= setpoint:
                    continue  # at or below setpoint — not actively cooling
                return MODE_COOLING
            if state.state in ("heat_cool", "auto"):
                # Range mode: the device fires only once the room temp leaves
                # the [low, high] dead-band.  Above high → cooling, below low →
                # heating, within the band (or setpoints missing) → idle.
                low = state.attributes.get("target_temp_low")
                high = state.attributes.get("target_temp_high")
                if current is not None and high is not None and current > high:
                    return MODE_COOLING
                if current is not None and low is not None and current < low:
                    return MODE_HEATING
                continue
        return MODE_IDLE

    def _read_window_states(self, room: dict) -> dict[str, str | None]:
        """Return the raw state of each configured window/door sensor (None if it has no state object)."""
        states: dict[str, str | None] = {}
        for entity_id in room.get("window_sensors", []):
            state = self.hass.states.get(entity_id)
            states[entity_id] = state.state if state else None
        return states

    def _missing_window_sensors(self, states: dict[str, str | None]) -> frozenset[str]:
        """Return sensors without a state that HA also does not know in the entity registry.

        Only once HA is fully running: while it is still starting, entities may
        not be loaded yet, so a missing state means "not yet", not "gone".
        """
        stateless = [entity_id for entity_id, state in states.items() if state is None]
        if not stateless or self.hass.state is not CoreState.running:
            return frozenset()
        from homeassistant.helpers import entity_registry as er

        registry = er.async_get(self.hass)
        return frozenset(entity_id for entity_id in stateless if registry.async_get(entity_id) is None)

    def _is_presence_away(self, room: dict, settings: dict) -> bool:
        """Return True if presence detection says all relevant persons are away."""
        from .utils.presence_utils import is_presence_away

        return is_presence_away(self.hass, room, settings)  # all tracked persons are away

    def _get_active_schedule_index(self, room: dict) -> int:
        """Return the index of the active schedule in room['schedules'].

        Returns -1 if there are no schedules.
        """

        return resolve_schedule_index(self.hass, room)

    def _warn_block_temp_rejected(self, area_id: str, field: str, raw: Any) -> None:
        """Log a rejected schedule block temperature once per distinct value.

        The coordinator re-resolves every 30s, so an unthrottled warning would
        add ~2880 identical lines per day for a single typo.
        """
        key = (area_id, field, str(raw))
        if key in self._block_temp_warned:
            return
        self._block_temp_warned.add(key)
        _LOGGER.warning(
            "Room '%s': schedule block %s=%r is outside the plausible range "
            "%.1f-%.1f C and was ignored - falling back to the comfort target. "
            "Check the schedule helper for a typo.",
            area_id,
            field,
            raw,
            MIN_TARGET_TEMP,
            MAX_TARGET_TEMP,
        )

    @property
    def price_signal(self) -> PriceSignal | None:
        """The electricity price signal of the current cycle, None without a price source."""
        return self._price_manager.signal

    def price_status(self) -> dict | None:
        return self._price_manager.status()

    def _price_level_for(self, room: dict) -> str | None:
        """Price level the heat source orchestration may follow (opt-in per room)."""
        signal = self._price_manager.signal
        if signal is None or not room.get("heat_source_price_aware", False):
            return None
        return signal.current_level

    async def _async_load_price_history(self) -> list[tuple[float, float]]:
        """Prices recorded with the history, so ranking without a forecast survives a restart."""
        if self._history_store is None:
            return []
        store = self.hass.data.get(DOMAIN, {}).get("store")
        area_ids = list(store.get_rooms()) if store else []
        for area_id in area_ids:
            rows = await self.hass.async_add_executor_job(self._history_store.read_detail, area_id)
            rows += await self.hass.async_add_executor_job(self._history_store.read_history, area_id)
            prices = []
            for row in rows:
                try:
                    prices.append((float(row["timestamp"]), float(row["price"])))
                except (KeyError, TypeError, ValueError):
                    continue
            if prices:
                return prices
        return []

    def _resolve_target_temps(
        self,
        room: dict,
        settings: dict,
        schedule_blocks: dict | None = None,
        schedule_entity_id: str | None = None,
        room_vacant: bool = False,
    ) -> TargetTemps:
        """Resolve dual heat/cool target temperatures (see _resolve_target_temps_and_reason)."""
        return self._resolve_target_temps_and_reason(room, settings, schedule_blocks, schedule_entity_id, room_vacant)[
            0
        ]

    def _resolve_target_temps_and_reason(
        self,
        room: dict,
        settings: dict,
        schedule_blocks: dict | None = None,
        schedule_entity_id: str | None = None,
        room_vacant: bool = False,
    ) -> tuple[TargetTemps, str]:
        """Resolve dual heat/cool target temperatures and what set them.

        The reason is one of the TARGET_REASON_* values, empty for the schedule (or
        comfort/eco without one); the analytics chart marks the target line with it.

        Priority: override > vacation > presence away > schedule block temp > comfort/eco.
        Returns TargetTemps(heat, cool). None values mean "force off".
        ``room_vacant`` caps the schedule result at eco (occupancy eco, #180).

        When ``presence_clears_override`` is enabled in settings and the room is
        currently presence-away (and not ``ignore_presence``), the override is
        held in the store but skipped here so the room follows the presence-away
        branch instead.
        """
        # 1. Override — split heat/cool dead-band (suppressed when presence-away clears it)
        override_heat = room.get("override_heat")
        override_cool = room.get("override_cool")
        override_until = room.get("override_until")
        if has_override(room):
            if override_until is None or time.time() < override_until:
                presence_away_now = not room.get("ignore_presence", False) and self._is_presence_away(room, settings)
                if not (presence_away_now and presence_override_mode(settings) == PRESENCE_OVERRIDE_PAUSE):
                    return TargetTemps(heat=override_heat, cool=override_cool), TARGET_REASON_OVERRIDE
            else:
                # Timed override has expired — auto-clear
                area_id = room.get("area_id", "unknown")
                store = self.hass.data[DOMAIN]["store"]
                self.hass.async_create_task(
                    store.async_update_room(
                        area_id,
                        {
                            "override_heat": None,
                            "override_cool": None,
                            "override_until": None,
                            "override_type": None,
                        },
                    )
                )

        # 2. Vacation — heat setback, cooling stays at eco_cool
        vacation_until = settings.get("vacation_until")
        if vacation_until is not None:
            if time.time() < vacation_until:
                vacation_temp = settings.get("vacation_temp")
                if vacation_temp is not None:
                    t = float(vacation_temp)
                    eco_cool = room.get("eco_cool", DEFAULT_ECO_COOL)
                    return TargetTemps(heat=t, cool=max(t, eco_cool)), TARGET_REASON_VACATION
            else:
                self.hass.async_create_task(
                    self.hass.data[DOMAIN]["store"].async_save_settings(
                        {
                            "vacation_until": None,
                        }
                    )
                )

        # 2.5 Presence-based eco or off (skip if room ignores presence)
        if not room.get("ignore_presence", False) and self._is_presence_away(room, settings):
            away_action = settings.get("presence_away_action", "eco")
            if away_action == "off":
                return TargetTemps(heat=None, cool=None), TARGET_REASON_AWAY
            eco_heat = room.get("eco_heat", room.get("eco_temp", DEFAULT_ECO_HEAT))
            eco_cool = room.get("eco_cool", DEFAULT_ECO_COOL)
            if away_action == "away":
                away_heat = room.get("away_heat")
                away_cool = room.get("away_cool")
                targets = away_target_temps(
                    away_heat,
                    away_cool,
                    eco_heat,
                    eco_cool,
                    lambda: self._schedule_targets_at_home(
                        room, settings, schedule_blocks, schedule_entity_id, room_vacant
                    ),
                )
                held_back = away_capped(targets, away_heat, away_cool, eco_heat, eco_cool)
                return targets, TARGET_REASON_AWAY_SCHEDULE if held_back else TARGET_REASON_AWAY
            return TargetTemps(heat=eco_heat, cool=eco_cool), TARGET_REASON_AWAY

        # 3. Schedule / comfort / eco
        targets = self._resolve_schedule_targets(room, settings, schedule_blocks, schedule_entity_id)
        if room_vacant:
            capped = self._cap_vacant(room, targets)
            # Only an empty room that actually lowered the schedule is worth naming
            return capped, TARGET_REASON_VACANT if capped != targets else ""
        return targets, ""

    @staticmethod
    def _cap_vacant(room: dict, targets: TargetTemps) -> TargetTemps:
        return cap_to_eco(
            targets,
            room.get("eco_heat", room.get("eco_temp", DEFAULT_ECO_HEAT)),
            room.get("eco_cool", DEFAULT_ECO_COOL),
        )

    def _schedule_targets_at_home(
        self,
        room: dict,
        settings: dict,
        schedule_blocks: dict | None,
        schedule_entity_id: str | None,
        room_vacant: bool,
    ) -> TargetTemps:
        """What step 3 would resolve if someone were home, the bound for the away level."""
        from .utils.schedule_utils import at_home_price_shift

        targets = self._resolve_schedule_targets(room, settings, schedule_blocks, schedule_entity_id)
        if room_vacant:
            return self._cap_vacant(room, targets)
        now = time.time()
        return at_home_price_shift(now, room, settings, self._price_manager.signal)(targets)

    def _resolve_schedule_targets(
        self,
        room: dict,
        settings: dict,
        schedule_blocks: dict | None,
        schedule_entity_id: str | None,
    ) -> TargetTemps:
        """Targets from the active schedule block, comfort without schedule, eco/off outside blocks."""
        from .utils.schedule_utils import find_active_block, sanitize_block_temp

        comfort_heat = room.get("comfort_heat", room.get("comfort_temp", DEFAULT_COMFORT_HEAT))
        comfort_cool = room.get("comfort_cool", DEFAULT_COMFORT_COOL)
        eco_heat = room.get("eco_heat", room.get("eco_temp", DEFAULT_ECO_HEAT))
        eco_cool = room.get("eco_cool", DEFAULT_ECO_COOL)

        # schedule_entity_id is pre-resolved by the caller (_async_process_room) to avoid
        # a second resolve_schedule_index() call that could diverge if selector state changes.
        if not schedule_entity_id:
            return TargetTemps(heat=comfort_heat, cool=comfort_cool)

        state = self.hass.states.get(schedule_entity_id)
        state_unavailable = state is None or state.state in ("unavailable", "unknown")

        if state_unavailable:
            # #308 follow-up: when the schedule entity briefly flickers to
            # unavailable/unknown, derive on/off from cached blocks instead of
            # jumping to comfort_heat. Without cached blocks we have no signal,
            # so comfort_heat remains the last-resort fallback.
            if schedule_blocks is None:
                return TargetTemps(heat=comfort_heat, cool=comfort_cool)
            if find_active_block(schedule_blocks, time.time()) is None:
                if settings.get("schedule_off_action", "eco") == "off":
                    return TargetTemps(heat=None, cool=None)
                return TargetTemps(heat=eco_heat, cool=eco_cool)
            # Block is active right now: fall through to block resolution below.

        if state_unavailable or state.state == SCHEDULE_STATE_ON:
            if schedule_blocks is not None:
                # Read all temperature fields from block data.
                # HA does not expose custom data keys (heat_temperature, cool_temperature)
                # as entity state attributes, so schedule.get_schedule is required.
                block_data = find_active_block(schedule_blocks, time.time()) or {}
                heat_temp = block_data.get("heat_temperature")
                cool_temp = block_data.get("cool_temperature")
                block_temp = block_data.get("temperature")
            else:
                # Fallback when schedule.get_schedule is unavailable (non-schedule.* entity
                # or service failure). Works for temperature; heat/cool split will not resolve.
                heat_temp = state.attributes.get("heat_temperature")
                cool_temp = state.attributes.get("cool_temperature")
                block_temp = state.attributes.get("temperature")

            # Block values are unvalidated user YAML: a typo (110 instead of 11)
            # would be heated against for hours, so implausible values are
            # dropped in favour of the comfort fallback (#395).
            converter = partial(ha_temp_to_celsius, self.hass)
            area_id = room.get("area_id", "unknown")

            def _read(raw: Any, field: str) -> float | None:
                if raw is None:
                    return None
                val = sanitize_block_temp(raw, converter)
                if val is None:
                    self._warn_block_temp_rejected(area_id, field, raw)
                return val

            if heat_temp is not None or cool_temp is not None:
                h = _read(heat_temp, "heat_temperature")
                c = _read(cool_temp, "cool_temperature")
                return TargetTemps(
                    heat=h if h is not None else comfort_heat,
                    cool=c if c is not None else comfort_cool,
                )
            # Distinct name from the vacation branch's `t`, which is a plain float.
            single = _read(block_temp, "temperature")
            if single is not None:
                return TargetTemps(heat=single, cool=single)  # single-point
            return TargetTemps(heat=comfort_heat, cool=comfort_cool)

        # Schedule is "off" -> eco or off
        if settings.get("schedule_off_action", "eco") == "off":
            return TargetTemps(heat=None, cool=None)
        return TargetTemps(heat=eco_heat, cool=eco_cool)

    async def async_room_added(self, *rooms: dict) -> None:
        """Create entity platform entities for newly added/updated rooms and refresh data."""
        for room in rooms:
            self._add_room_entities(room)
        await self.async_request_refresh()

    def _add_room_entities(self, room: dict) -> None:
        area_id = room["area_id"]
        has_covers = bool(room.get("covers"))

        if area_id not in self._entity_areas and hasattr(self, "async_add_entities") and self.async_add_entities:
            from .sensor import _create_room_entities

            entities = _create_room_entities(self, area_id)
            self.async_add_entities(entities)
            self._entity_areas.add(area_id)

        # Climate entities (override control): always create
        if (
            area_id not in self._climate_entity_areas
            and hasattr(self, "async_add_climate_entities")
            and self.async_add_climate_entities
        ):
            from .climate import _create_room_climates

            self.async_add_climate_entities(_create_room_climates(self, area_id))
            self._climate_entity_areas.add(area_id)

        if (
            area_id not in self._climate_control_switch_areas
            and hasattr(self, "async_add_switch_entities")
            and self.async_add_switch_entities
        ):
            from .switch import RoomMindClimateControlSwitch

            self.async_add_switch_entities([RoomMindClimateControlSwitch(self, area_id)])
            self._climate_control_switch_areas.add(area_id)

        # Cover entities: only create when covers are configured.
        # Not removed on save — cleanup_orphaned_entities() handles that at startup
        # so brief config changes don't break user automations.
        if has_covers:
            if (
                area_id not in self._switch_entity_areas
                and hasattr(self, "async_add_switch_entities")
                and self.async_add_switch_entities
            ):
                from .switch import _create_room_switches

                self.async_add_switch_entities(_create_room_switches(self, area_id))
                self._switch_entity_areas.add(area_id)
            if (
                area_id not in self._binary_sensor_entity_areas
                and hasattr(self, "async_add_binary_sensor_entities")
                and self.async_add_binary_sensor_entities
            ):
                from .binary_sensor import _create_room_binary_sensors

                self.async_add_binary_sensor_entities(_create_room_binary_sensors(self, area_id))
                self._binary_sensor_entity_areas.add(area_id)

        # Not removed on save either, like the cover entities
        if (
            has_air_quality_sensor(room)
            and area_id not in self._air_quality_entity_areas
            and self.async_add_binary_sensor_entities
        ):
            from .binary_sensor import RoomMindAirQualitySensor

            self.async_add_binary_sensor_entities([RoomMindAirQualitySensor(self, area_id)])
            self._air_quality_entity_areas.add(area_id)

    async def async_turn_room_off(self, area_id: str) -> None:
        """Stop controlling the room and have the next cycle switch its devices off (room climate entity off).

        Off is sent from the cycle, where the targets for the idle fallback setpoint are known.
        A cycle already running on an older snapshot leaves the request to the next one.
        """
        store = self.hass.data[DOMAIN]["store"]
        await store.async_update_room(area_id, {"climate_control_enabled": False})
        self._rooms_to_switch_off.add(area_id)
        await self.async_request_refresh()

    def _take_room_switch_off(self, area_id: str, climate_active: bool) -> bool:
        """Return True when this cycle switches the room off; keep the request for a cycle on a stale snapshot."""
        if climate_active:
            current = self.hass.data[DOMAIN]["store"].get_room(area_id) or {}
            if not current.get("climate_control_enabled", True):
                # Switched off after this cycle took its snapshot: the next cycle sends it
                return False
        self._rooms_to_switch_off.discard(area_id)
        return not climate_active

    async def _async_switch_devices_off(self, area_id: str, devices: list[dict], targets: TargetTemps) -> None:
        for entity_id in get_all_entity_ids(devices):
            # Sent once, no later cycle sends it again: it does not wait for an earlier failure (#626)
            command_backoff.forget(entity_id)
            try:
                await async_idle_device(self.hass, entity_id, devices, area_id=area_id, targets=targets, force_off=True)
            except Exception:  # noqa: BLE001
                _LOGGER.warning("Room '%s': switching '%s' off failed", area_id, entity_id, exc_info=True)
                continue
            # Control stays off, so no later cycle reports this member to its compressor group
            self._compressor_manager.update_member(entity_id, False)

    async def _async_release_valves(
        self, area_id: str, devices: list[dict], *, hand_back: bool = True, once: bool = False
    ) -> None:
        """Hand every valve RoomMind pins in this room back to its TRV (#413); ``once``: sent only this time (#626)."""
        for entity_id, valve in get_valve_entities(devices).items():
            try:
                await async_release_valve(
                    self.hass,
                    entity_id,
                    valve.opening,
                    valve.closing,
                    area_id=area_id,
                    hand_back=hand_back,
                    idle_opening=valve.idle_opening,
                    once=once,
                )
            except Exception:  # noqa: BLE001
                _LOGGER.warning("Room '%s': releasing the valve of '%s' failed", area_id, entity_id, exc_info=True)

    def _note_confidence_days(self, room_states: dict[str, dict]) -> None:
        """Daily confidence snapshot per learned room for the analytics model chart."""
        day = dt_util.now().date().isoformat()
        known = set(self._model_manager.get_room_ids())
        for area_id, rs in room_states.items():
            if area_id in known:
                self._model_manager.get_estimator(area_id).note_confidence_day(day, bool(rs.get("mpc_active")))

    def _evaluate_air_quality(self, area_id: str, room: dict) -> dict[str, Any]:
        """CO2/VOC readings and whether the air is bad, with hysteresis (#267).

        Judged whatever climate control does: the binary sensor and the hint are a measurement,
        like the mold risk. Without a VOC threshold the VOC reading is shown, not judged.
        """
        now = time.time()
        result = dict(_NO_AIR_QUALITY)
        bad: list[str] = []
        # A run RoomMind started before a restart or reload: its air was bad then, unless it ran for humidity
        venting = (
            self._ventilation.is_running(room.get("ventilation_entity") or "")
            and not self._humidity.vented_before(area_id)
            and not self._humidity.is_venting(area_id)
        )
        for kind, threshold in (
            ("co2", room.get("co2_threshold") or DEFAULT_CO2_THRESHOLD),
            ("voc", room.get("voc_threshold")),
        ):
            sensor = room.get(f"{kind}_sensor")
            if not sensor:
                continue
            value = read_sensor_value(self.hass, sensor, area_id, kind.upper())
            result[kind] = value
            if self._air_quality.evaluate(area_id, kind, value, threshold, now, assume_bad=venting):
                bad.append(kind)
        result["air_quality_bad"] = bool(bad)
        result["air_quality_reason"] = bad[0] if bad else None
        return result

    def _evaluate_humidity(
        self,
        area_id: str,
        room: dict,
        current_temp: float | None,
        current_humidity: float | None,
        control_active: bool,
    ) -> dict[str, Any]:
        """Whether the room is past its humidity limits, with hysteresis (#518, #526).

        Judged before any device control of the cycle, whatever climate control does (like the air
        quality), so device control later in the cycle can use ``humidity_high``. Ventilation for
        humidity only under climate control and while the outdoor air is drier, if an outdoor
        humidity sensor tells.
        """
        result = dict(_NO_HUMIDITY_CONTROL)
        if not humidity_regulated(room):
            self._humidity.remove_room(area_id)
            return result
        low, high = humidity_limits(room)
        # A device RoomMind runs since before a restart or reload for this room's humidity: the room
        # was past its limit then. The ventilation only if it ran for humidity, not for CO2/VOC
        assume = None
        if self._humidity_devices.is_running(room.get("humidifier_entity") or "") and low is not None:
            assume = HUMIDITY_LOW
        elif high is not None and (
            self._humidity_devices.is_running(room.get("dehumidifier_entity") or "")
            or (
                self._humidity.vented_before(area_id)
                and self._ventilation.is_running(room.get("ventilation_entity") or "")
            )
            or bool(self._ac_dry.running_eids(area_id))
            or any(self._ac_dry.is_running(eid) for eid in self._shared_eids(area_id, room))
        ):
            assume = HUMIDITY_HIGH
        level = self._humidity.evaluate(area_id, current_humidity, low, high, time.time(), assume=assume)
        result["humidity_high"] = level == HUMIDITY_HIGH
        result["humidity_low"] = level == HUMIDITY_LOW
        controlled = control_active and room.get("climate_control_enabled", True)
        if level == HUMIDITY_HIGH and room.get("ventilation_entity") and controlled:
            dries = self._humidity.ventilation_dries(
                area_id, current_temp, current_humidity, self.outdoor_temp_effective, self.outdoor_humidity
            )
            result["humidity_ventilate"] = dries
            result["humidity_vent_blocked"] = not dries
        else:
            self._humidity.stop_venting(area_id)
        return result

    async def _async_process_ac_dry(
        self,
        area_id: str,
        room: dict,
        settings: dict,
        controller: MPCController,
        targets: TargetTemps,
        *,
        mode: str,
        too_humid: bool,
        has_external_sensor: bool,
        climate_active: bool,
        waiting_for_data: bool,
        window_open: bool,
        force_off: bool,
        current_temp: float | None,
        compressor_forced_on: set[str],
        blocked_eids: set[str],
        stop_temp: float | None = None,
    ) -> AcDryRoomResult:
        """Run the room's ACs in dry while it is too humid and needs neither heating nor cooling (#440).

        Only with a room sensor (in Managed mode the unit regulates itself, idle means nothing),
        an upper humidity limit, the room's ``ac_dry_enabled`` (default on) and no dehumidifier
        of the room's own that reads (that one is the tool the user picked; the AC steps in once
        it was unavailable for some minutes), and only where the room may cool now: dry is a cooling cycle, so heat only rooms and an outdoor temperature
        below the cooling minimum keep it off.
        """
        dehumidifier = room.get("dehumidifier_entity") or ""
        dehumidifier_state = self.hass.states.get(dehumidifier) if dehumidifier else None
        dehumidifier_reads = (
            dehumidifier_state is not None and dehumidifier_state.state not in ("unavailable", "unknown")
            if dehumidifier
            else None
        )
        allowed = (
            has_external_sensor
            and humidity_regulated(room)
            and humidity_limits(room)[1] is not None
            and room.get("ac_dry_enabled", True)
            and not force_off
            and room.get("climate_mode", "auto") != CLIMATE_MODE_HEAT_ONLY
        )
        heat = controller.direct_target(MODE_HEATING, targets.heat) if targets.heat is not None else None
        own_eids = set(get_all_entity_ids(room.get("devices", [])))
        group_conflicts = (
            {
                eid: self._compressor_manager.conflicting_modes(eid, resting=False, group_id=self._fed_masters.get(eid))
                for eid in get_ac_eids(room.get("devices", []))
            }
            if climate_active
            else {}
        )
        return await self._ac_dry.async_process_room(
            area_id=area_id,
            room=room,
            mode=mode,
            too_humid=too_humid,
            allowed=allowed,
            may_cool=controller.can_heat_cool()[1],
            control_active=climate_active,
            window_open=window_open,
            dehumidifier_reads=dehumidifier_reads,
            waiting=waiting_for_data,
            room_temp=current_temp,
            stop_temp=stop_temp
            if stop_temp is not None
            else dry_stop_temp(heat, targets.cool, room.get("climate_mode", "auto")),
            compressor_forced_on=compressor_forced_on,
            blocked_eids=blocked_eids,
            group_conflicts=group_conflicts,
            can_start=lambda eid: (
                self._compressor_manager.check_can_activate(eid)
                and not self._held_by_uniform_group(eid, "cool", own_eids)
                and not self._members_run_against(eid, "cool")
            ),
            # Coil dry runs after dry (it wetted the coil) and ends in the idle action
            coil_dry_follows=lambda eid: get_coil_dry_config(room.get("devices", []), eid, settings).enabled,
            switched_off=force_off,
        )

    async def _async_reconcile_ventilation(self, settings: dict, room_states: dict[str, dict]) -> None:
        """Run each room's ventilation entity while its air is bad (#267).

        Against the live store: a room deleted or an entity removed during the cycle no longer
        claims its unit, which then goes off if RoomMind switched it on. Rooms under climate
        control off claim nothing either (#36: nothing switched on; a unit RoomMind runs goes
        off once). One entity in several rooms runs while any of them needs it. A room with an
        upper humidity limit also wants it while too humid and the outdoor air dries (#526): one
        controller for both, so neither trigger switches off what the other still needs.
        """
        rooms = rooms_with_area(self.hass, self.hass.data[DOMAIN]["store"].get_rooms())
        wanted: dict[str, bool] = {}
        if settings.get("climate_control_active", True):
            for area_id, room in rooms.items():
                entity_id = room.get("ventilation_entity")
                if (
                    not entity_id
                    or not (has_air_quality_sensor(room) or humidity_regulated(room))
                    or not room.get("climate_control_enabled", True)
                ):
                    continue
                rs = room_states.get(area_id) or {}
                bad = bool(rs.get("air_quality_bad")) or bool(rs.get("humidity_ventilate"))
                wanted[entity_id] = wanted.get(entity_id, False) or bad
        try:
            await self._ventilation.async_reconcile(wanted, time.time())
        except Exception:  # noqa: BLE001
            _LOGGER.warning("Ventilation control failed", exc_info=True)
        for area_id, rs in room_states.items():
            entity_id = (rooms.get(area_id) or {}).get("ventilation_entity")
            rs["ventilation_active"] = bool(entity_id and self._ventilation.is_running(entity_id))
        if self._ventilation.dirty:
            await self.hass.data[DOMAIN]["store"].async_save_settings(
                {"ventilation_state": self._ventilation.get_state()}
            )
            self._ventilation.dirty = False

    async def _async_reconcile_humidity_devices(self, settings: dict, room_states: dict[str, dict]) -> None:
        """Run each room's dehumidifier while too humid and its humidifier while too dry (#518).

        Like the ventilation: against the live store, nothing for rooms under climate control off
        (an owned device goes off once), an open window switches them off at once. Vacation and
        presence do not matter: the limits guard the building, not a comfort target.
        """
        rooms = rooms_with_area(self.hass, self.hass.data[DOMAIN]["store"].get_rooms())
        controlled = (
            {a: r for a, r in rooms.items() if r.get("climate_control_enabled", True)}
            if settings.get("climate_control_active", True)
            else {}
        )
        wanted, blocked = humidity_device_claims(controlled, room_states, self.hass.states.get)
        try:
            await self._humidity_devices.async_reconcile(wanted, time.time(), blocked)
        except Exception:  # noqa: BLE001
            _LOGGER.warning("Humidity device control failed", exc_info=True)
        for area_id, rs in room_states.items():
            room = rooms.get(area_id) or {}
            for key, field in (
                ("dehumidifier_active", "dehumidifier_entity"),
                ("humidifier_active", "humidifier_entity"),
            ):
                entity_id = room.get(field)
                rs[key] = bool(entity_id and humidity_regulated(room) and self._humidity_devices.is_running(entity_id))
        changes: dict[str, Any] = {}
        if self._humidity_devices.dirty:
            changes["humidity_device_state"] = self._humidity_devices.get_state()
        venting = self._humidity.venting_rooms()
        if venting != self._humidity_vent_rooms_saved:
            changes["humidity_vent_rooms"] = venting
        if changes:
            await self.hass.data[DOMAIN]["store"].async_save_settings(changes)
            self._humidity_devices.dirty = False
            self._humidity_vent_rooms_saved = venting

    async def _async_reconcile_room_fans(self, settings: dict, room_states: dict[str, dict]) -> None:
        """Run each room's fan while the room heats or cools, as set per room (#266).

        Like the humidity devices: against the live store, nothing for rooms under climate control
        off (an owned fan goes off once), an open window switches it off at once.
        """
        rooms = rooms_with_area(self.hass, self.hass.data[DOMAIN]["store"].get_rooms())
        controlled = (
            {a: r for a, r in rooms.items() if r.get("climate_control_enabled", True)}
            if settings.get("climate_control_active", True)
            else {}
        )
        now = time.time()
        wanted, blocked = room_fan_claims(controlled, room_states, self._room_fan, now, self._room_fans.is_running)
        try:
            await self._room_fans.async_reconcile(wanted, now, blocked)
        except Exception:  # noqa: BLE001
            _LOGGER.warning("Room fan control failed", exc_info=True)
        for area_id, rs in room_states.items():
            entity_id = (rooms.get(area_id) or {}).get("room_fan_entity")
            rs["room_fan_active"] = bool(entity_id and self._room_fans.is_running(entity_id))
        if self._room_fans.dirty:
            await self.hass.data[DOMAIN]["store"].async_save_settings({"room_fan_state": self._room_fans.get_state()})
            self._room_fans.dirty = False

    def _read_flow_temp(self, settings: dict) -> float | None:
        """Boiler flow temperature in °C for the analytics history (#251); never a control input."""
        sensor_id = settings.get("flow_temp_sensor")
        raw = read_sensor_value(self.hass, sensor_id, "global", "flow temperature")
        if raw is None:
            return None
        return round(ha_temp_to_celsius(self.hass, raw, entity_id=sensor_id), 2)

    @staticmethod
    def _shows_flow_temp(room: dict) -> bool:
        """Only rooms on the radiators: the boiler's flow says nothing about an AC."""
        return bool(get_trv_eids(room.get("devices", []))) and not room.get("is_outdoor", False)

    async def _async_check_batteries(self, rooms: dict, settings: dict, room_states: dict[str, dict]) -> None:
        """Battery of every room device (#229): live ``battery`` per room and the optional message."""
        try:
            issues = await self._batteries.async_update(
                {area_id: rooms[area_id] for area_id in room_states if area_id in rooms},
                {area_id: _get_area_name(self.hass, area_id) for area_id in room_states},
                settings,
            )
        except Exception:  # noqa: BLE001
            _LOGGER.warning("Battery check failed", exc_info=True)
            issues = {}
        for area_id, rs in room_states.items():
            rs["battery"] = issues.get(area_id, [])

    async def _async_record_recent_temps(self, room_states: dict[str, dict]) -> None:
        """Feed the short series the dashboard cards draw; seeded from the history once per room."""
        now = time.time()
        for area_id, rs in room_states.items():
            if self.recent_temps.needs_seed(area_id) and self._history_store:
                try:
                    rows = await self.hass.async_add_executor_job(
                        self._history_store.read_detail, area_id, RECENT_WINDOW_S
                    )
                except Exception:  # noqa: BLE001
                    _LOGGER.debug("Room '%s': reading recent history failed", area_id, exc_info=True)
                    rows = []
                self.recent_temps.seed(area_id, rows, now)
            target = self.recent_temps.target_for(
                area_id, rs.get("mode"), rs.get("heat_target"), rs.get("target_temp"), rs.get("cool_target")
            )
            self.recent_temps.add(area_id, now, rs.get("current_temp"), target)

    async def async_room_removed(self, area_id: str) -> None:
        """Remove a deleted room's entities, run state, model and history, then refresh."""
        await self._mold_manager.async_dismiss_room(area_id)
        self._forget_room(area_id)
        self._model_manager.remove_room(area_id)
        if self._history_store:
            await self.hass.async_add_executor_job(self._history_store.remove_room, area_id)
        await self.async_request_refresh()

    async def async_room_paused(self, area_id: str) -> None:
        """Let a room whose area was deleted rest: entities and run state go, model and history stay (#494).

        The next cycle switches its devices off. No refresh now: it would reach the removed
        entities before HA has taken them down.
        """
        self._forget_room(area_id)

    def _room_still_runs(self, area_id: str) -> bool:
        """Whether a room just processed still has its area and its stored config.

        A pause or delete while the room awaited a device already dropped its run state; what
        the rest of its processing wrote back goes again, a deleted room's model with it.
        """
        store = self.hass.data[DOMAIN]["store"]
        if store.get_room(area_id) is None:
            self._forget_room(area_id)
            self._model_manager.remove_room(area_id)
            return False
        if not rooms_with_area(self.hass, {area_id: {}}):
            self._forget_room(area_id)
            return False
        return True

    async def _async_switch_resting_rooms_off(
        self, stored_rooms: dict[str, dict], running: dict[str, dict], settings: dict
    ) -> None:
        """Switch the devices of a room that started resting off once (#494).

        As the room climate entity's off does: a TRV left at the proportional boost would heat
        on by itself. Inside the cycle, so no cycle running at the same time sends after it.
        Devices a running room drives stay with it. Climate control off sends nothing (#36) and
        leaves the room for the cycle after it is on again. Marked in the store, so a restart does
        not switch them off again; a room running again loses the mark (its area may have come
        back without an event, e.g. a restored backup).
        """
        for area_id, room in stored_rooms.items():
            if area_id in running:
                if room.get(REST_SWITCHED_OFF):
                    await self._async_mark_rest_switched_off(area_id, False)
                continue
            if room.get(REST_SWITCHED_OFF):
                continue
            if not (settings.get("climate_control_active", True) and room.get("climate_control_enabled", True)):
                continue
            driven = {eid for other in running.values() for eid in get_all_entity_ids(other.get("devices", []))}
            devices = [d for d in room.get("devices", []) if d.get("entity_id") not in driven]
            live = (self.rooms or {}).get(area_id, {})
            targets = TargetTemps(heat=live.get("heat_target"), cool=live.get("cool_target"))
            await self._async_switch_devices_off(area_id, devices, targets)
            await self._async_release_valves(area_id, devices, hand_back=False, once=True)
            await self._async_mark_rest_switched_off(area_id, True)

    def note_room_deleted(self, area_id: str, room: dict) -> bool:
        """Remember a room deleted in the panel, so the next cycle switches its devices off.

        Returns False when RoomMind did not drive them (resting room already off, control off,
        outdoor area), then nothing is sent. Not now: a cycle running at the same time could
        still send the room's last command after it.
        """
        if room.get(REST_SWITCHED_OFF) or room.get("is_outdoor") or not room.get("climate_control_enabled", True):
            return False
        live = (self.rooms or {}).get(area_id, {})
        targets = TargetTemps(heat=live.get("heat_target"), cool=live.get("cool_target"))
        self._deleted_rooms_to_switch_off[area_id] = (room.get("devices", []), targets)
        return True

    async def _async_switch_deleted_rooms_off(self, settings: dict) -> None:
        """Switch the devices of rooms deleted since the last cycle off, as resting does (#494).

        Global climate control off drops them unsent (#36): turning it on later must not reach
        devices no room is configured for anymore. A room created again meanwhile keeps its devices.
        Against the live store, not the cycle's snapshot: a delete while the cycle awaited the
        forecast would still find the room there and skip it.
        """
        if not self._deleted_rooms_to_switch_off:
            return
        pending, self._deleted_rooms_to_switch_off = self._deleted_rooms_to_switch_off, {}
        if not settings.get("climate_control_active", True):
            return
        running = rooms_with_area(self.hass, self.hass.data[DOMAIN]["store"].get_rooms())
        driven = {eid for other in running.values() for eid in get_all_entity_ids(other.get("devices", []))}
        for area_id, (devices, targets) in pending.items():
            if area_id in running:
                continue
            own = [d for d in devices if d.get("entity_id") not in driven]
            await self._async_switch_devices_off(area_id, own, targets)
            await self._async_release_valves(area_id, own, hand_back=False, once=True)

    async def _async_mark_rest_switched_off(self, area_id: str, value: bool) -> None:
        try:
            await self.hass.data[DOMAIN]["store"].async_update_room(area_id, {REST_SWITCHED_OFF: value})
        except KeyError:
            pass  # deleted in the settings panel meanwhile

    def _forget_room(self, area_id: str) -> None:
        """Drop a room's entities and in-memory run state."""
        from homeassistant.helpers import entity_registry as er

        registry = er.async_get(self.hass)

        # Remove entities owned by exactly this area. Exact-match the known
        # per-room suffixes so a shorter area_id (e.g. `bedroom`) does not also
        # remove a longer room's entities (`bedroom_2_l_*`). (#340)
        owned_uids = {f"{DOMAIN}_{area_id}{suffix}" for suffix in ROOM_ENTITY_SUFFIXES}
        entries_to_remove = [
            entity_entry.entity_id
            for entity_entry in registry.entities.values()
            if entity_entry.platform == DOMAIN
            and isinstance(entity_entry.unique_id, str)
            and entity_entry.unique_id in owned_uids
        ]

        for entity_id in entries_to_remove:
            registry.async_remove(entity_id)

        # Clean up in-memory state
        self._window_manager.remove_room(area_id)
        self._previous_modes.pop(area_id, None)
        self._delivered_modes.pop(area_id, None)
        self._override_seeded_at.pop(area_id, None)
        self._rooms_to_switch_off.discard(area_id)
        self._rooms_switched_off.discard(area_id)
        self._last_valid_temps.pop(area_id, None)
        self.recent_temps.forget(area_id)
        self._had_valid_temp.discard(area_id)
        self._startup_guard_warned.discard(area_id)
        self._block_temp_warned = {k for k in self._block_temp_warned if k[0] != area_id}
        self._ekf_training.remove_room(area_id)
        self._pending_predictions.pop(area_id, None)
        self._model_inputs.pop(area_id, None)
        self._residual_tracker.remove_room(area_id)
        self._afterglow_reading.remove_room(area_id)
        self._residual_learner.remove_room(area_id)
        self._rebound_tracker.remove_room(area_id)
        self._cover_orchestrator.remove_room(area_id)
        self._entity_areas.discard(area_id)
        self._mode_on_since.pop(area_id, None)
        self._idle_since.pop(area_id, None)
        self._last_run_pf.pop(area_id, None)
        self._mode_seeded.discard(area_id)
        self._outdoor_pause_shown.pop(area_id, None)
        self._switch_entity_areas.discard(area_id)
        self._climate_control_switch_areas.discard(area_id)
        self._binary_sensor_entity_areas.discard(area_id)
        self._air_quality_entity_areas.discard(area_id)
        self._air_quality.remove_room(area_id)
        self._humidity.remove_room(area_id)
        self._room_fan.remove_room(area_id)
        self._climate_entity_areas.discard(area_id)
        self._heat_source_states.pop(area_id, None)
        self._coil_dry_manager.remove_room(area_id)
        self._room_solar.pop(area_id, None)
        self._ac_dry.remove_room(area_id)
        self._mold_manager.remove_room(area_id)

    def cleanup_orphaned_entities(self) -> None:
        """Remove entities that no longer match any registered entity type.

        Called at startup to clean up entities from removed features.
        """
        from homeassistant.helpers import entity_registry as er

        store = self.hass.data[DOMAIN]["store"]
        rooms = rooms_with_area(self.hass, store.get_rooms())
        registry = er.async_get(self.hass)

        # Global entities (not per-room) that should never be cleaned up
        global_uids = {f"{DOMAIN}_vacation", f"{DOMAIN}_climate_control"}

        to_remove: list[str] = []
        for entity_entry in registry.entities.values():
            # Foreign platforms (e.g. input_boolean helpers) can share the roommind_ prefix (#433).
            if entity_entry.platform != DOMAIN:
                continue
            uid = entity_entry.unique_id
            if not isinstance(uid, str) or not uid.startswith(f"{DOMAIN}_"):
                continue
            if uid in global_uids:
                continue

            # Match uid to an owning room via exact suffix matching (#340).
            parts = uid.removeprefix(f"{DOMAIN}_")
            match = _match_room_entity(parts, rooms)

            if match is None:
                # No room owns this uid — removed room or removed feature.
                to_remove.append(entity_entry.entity_id)
                continue

            area_id, suffix = match
            if suffix in COVER_ENTITY_SUFFIXES and not rooms[area_id].get("covers"):
                # Cover entity for a room without covers configured — orphaned.
                to_remove.append(entity_entry.entity_id)
            elif suffix in AIR_QUALITY_ENTITY_SUFFIXES and not has_air_quality_sensor(rooms[area_id]):
                to_remove.append(entity_entry.entity_id)

        for eid in to_remove:
            _LOGGER.info("Removing orphaned entity: %s", eid)
            registry.async_remove(eid)

    # ------------------------------------------------------------------
    # Public thermal API
    # ------------------------------------------------------------------

    def reset_thermal_room(self, area_id: str) -> None:
        """Reset thermal model, EKF state, and residual tracking for one room."""
        self._model_manager.remove_room(area_id)
        self._ekf_training.last_temps.pop(area_id, None)
        self._residual_tracker.clear_room(area_id)
        self._residual_learner.remove_room(area_id)
        self._afterglow_reading.remove_room(area_id)

    def reset_thermal_all(self) -> list[str]:
        """Reset all thermal models. Returns list of affected room IDs."""
        room_ids = self._model_manager.get_room_ids()
        self._model_manager = RoomModelManager()
        self._ekf_training.set_model_manager(self._model_manager)
        self._cover_orchestrator.set_model_manager(self._model_manager)
        self._ekf_training.last_temps.clear()
        self._residual_tracker.clear_all()
        self._residual_learner.clear_all()
        self._afterglow_reading = AfterglowReading()
        return room_ids

    def boost_learning(self, area_id: str) -> int | None:
        """Boost EKF covariance for a room. Returns n_observations, None without a model."""
        return self._model_manager.boost_learning(area_id)

    def clear_cover_override(self, area_id: str) -> None:
        """Clear a user cover override so automatic cover control resumes."""
        self._cover_orchestrator.clear_user_override(area_id)

    @property
    def history_store(self) -> HistoryStore | None:
        """Access to history store for cleanup operations."""
        return self._history_store

    # ------------------------------------------------------------------
    # Master device control
    # ------------------------------------------------------------------

    def _collect_member_room_modes(
        self,
        members: list[str],
        room_states: dict[str, dict],
        rooms_config: dict[str, dict],
        settings: dict,
    ) -> list[str]:
        """Collect room modes for rooms containing group member devices."""
        wishes = self._member_room_wishes(members, room_states, rooms_config, settings)
        modes = [mode for _, mode, _ in wishes]
        # A unit in dry needs the outdoor unit cooling, but never against a room that heats (#440)
        if any(drying for _, _, drying in wishes) and MODE_HEATING not in modes:
            modes.append(MODE_COOLING)
        return modes

    def _member_room_wishes(
        self,
        members: list[str],
        room_states: dict[str, dict],
        rooms_config: dict[str, dict],
        settings: dict,
    ) -> list[tuple[str, str, bool]]:
        """(room, what it wants from the group, one of its units dries) per room with member devices.

        When heat-source orchestration is active for a room, the room is
        only counted if the orchestration decision includes this group's
        device types.  Prevents a boiler master from activating when only
        the AC (secondary) is heating, and vice versa. (#168) A heat only
        room with thermostats heats through its TRVs alone (#476).
        """
        if not settings.get("climate_control_active", True):
            return []
        member_set = set(members)
        wishes: list[tuple[str, str, bool]] = []
        for area_id, room in rooms_config.items():
            if not room.get("climate_control_enabled", True):
                continue
            if room.get("is_outdoor", False):
                continue
            device_eids = {d.get("entity_id", "") for d in room.get("devices", [])}
            if not (device_eids & member_set):
                continue
            rs = room_states.get(area_id)
            if not rs:
                continue
            commanded = rs.get("group_wanted_mode") or rs.get("commanded_mode", rs.get("mode", MODE_IDLE))
            if not rs.get("group_wanted_mode") and device_eids & member_set <= set(rs.get("shared_idle_devices") or ()):
                # Its other rooms keep the shared device from running for this one (#276)
                commanded = MODE_IDLE
            drying = commanded == MODE_IDLE and bool(member_set & set(rs.get("ac_dry_entities") or ()))
            if rs.get("managed_follows_group"):
                # Its heating is a placeholder: it counts with what its units do or read against its band
                doing = {
                    self._managed_vote(self.hass.states.get(e), rs.get("heat_target"), rs.get("cool_target"))
                    for e in device_eids & member_set
                }
                commanded = (
                    MODE_HEATING if MODE_HEATING in doing else MODE_COOLING if MODE_COOLING in doing else MODE_IDLE
                )

            # Heating only: skip this room when its active heat sources don't
            # include this group's device types.
            if commanded == MODE_HEATING and not self._heats_with_member(room, rs, member_set, _heating_max(settings)):
                if not self._cools_meanwhile(room, rs, member_set):
                    continue
                commanded = MODE_COOLING

            wishes.append((area_id, commanded, drying))
        return wishes

    def _cools_meanwhile(self, room: dict, room_state: dict, members: set[str]) -> bool:
        """Whether a cool-only unit of a Managed room in auto cools while its thermostats heat."""
        if room.get("temperature_sensor") or room.get("climate_mode", "auto") != "auto":
            return False
        states = (self.hass.states.get(eid) for eid in get_cool_only_eids(room.get("devices", [])) & members)
        return any(
            state is not None
            and state.state == "cool"
            and self._managed_vote(state, None, room_state.get("cool_target")) == MODE_COOLING
            for state in states
        )

    @staticmethod
    def _delivering_eids(
        room: dict, mode: str, heat_source_plan: HeatSourcePlan | None, outdoor_heating_max: float
    ) -> list[str]:
        """Devices that bring the room its heating or cooling this cycle."""
        devices = room.get("devices", [])
        if mode == MODE_COOLING:
            return get_ac_eids(devices)
        if heat_source_plan is not None and heat_source_plan.commands:
            return [c.entity_id for c in heat_source_plan.commands if c.active]
        not_heating = acs_not_heating(room, outdoor_heating_max=outdoor_heating_max)
        return [eid for eid in get_all_entity_ids(devices) if eid not in not_heating]

    @staticmethod
    def _member_room_count(members: list[str], rooms_config: dict[str, dict]) -> int:
        """Controlled rooms holding a device of the group: rooms needed never asks for more (at least 1)."""
        member_set = set(members)
        count = sum(
            1
            for room in rooms_config.values()
            if not room.get("is_outdoor", False)
            and room.get("climate_control_enabled", True)
            and member_set & {d.get("entity_id", "") for d in room.get("devices", [])}
        )
        return max(1, count)

    def _managed_vote(self, state: Any, heat_target: float | None, cool_target: float | None) -> str:
        """A Managed unit's vote in its uniform-mode group: what it does, else its reading against the band (#533)."""
        if state is None:
            return MODE_IDLE
        action = state.attributes.get("hvac_action")
        if action in ("heating", "preheating"):
            return MODE_HEATING
        if action in ("cooling", "drying"):
            return MODE_COOLING
        reading = state.attributes.get("current_temperature")
        if reading is None:
            return MODE_IDLE
        try:
            temp = ha_temp_to_celsius(self.hass, float(reading))
        except (TypeError, ValueError):
            return MODE_IDLE
        if cool_target is not None and temp > cool_target:
            return MODE_COOLING
        if heat_target is not None and temp < heat_target:
            return MODE_HEATING
        return MODE_IDLE

    def _seed_uniform_modes(self) -> None:
        """After a restart, read the way each uniform-mode group ran from its master or units (#533)."""
        for gid, group in self._compressor_manager.get_groups().items():
            state = self._compressor_manager.get_state(gid)
            if not group.enforce_uniform_mode or state is None or state.last_mode_action is not None:
                continue
            # A master kept in heat at its off temperature tells nothing about the way the group ran
            master_reads = group.master_entity and not (
                group.off_mode == MASTER_OFF_MODE_TEMPERATURE
                and group.sends_setpoint
                and group.off_temperature is not None
            )
            units = ([group.master_entity] if master_reads else []) + list(group.members)
            modes = [_uniform_mode(self.hass.states.get(e)) for e in units]
            for action in ("heat", "cool"):
                if action in modes or (action == "cool" and "dry" in modes):
                    self._compressor_manager.seed_last_mode(gid, action)
                    break

    def _group_keeps_last_mode(self, eid: str) -> bool:
        """Whether an idle uniform-mode group still counts as running the way it last did (#681).

        While that is recent, and as long as another unit rests in that mode and may start again.
        """
        gid = self._compressor_manager.get_group_for_entity(eid) or self._fed_masters.get(eid)
        group = self._compressor_manager.get_groups().get(gid) if gid is not None else None
        state = self._compressor_manager.get_state(gid) if gid is not None else None
        if gid is None or group is None or state is None or state.last_mode_action is None:
            return False
        if self._compressor_manager.last_mode_recent(gid):
            return True
        resting = {"cool", "dry"} if state.last_mode_action == "cool" else {state.last_mode_action}
        units = set(group.members)
        if group.master_entity in self._fed_masters:
            # A main device with rooms of its own rests like a member; any other only follows the group
            units.add(group.master_entity)
        return any(_uniform_mode(self.hass.states.get(m)) in resting for m in units - {eid})

    def _held_by_uniform_group(self, eid: str, action: str, own_eids: set[str]) -> bool:
        """Whether a uniform-mode group keeps ``eid`` from running ``action`` (#533).

        Against the applied group action, against the one it is turning to (a master refusing
        or delaying the switch), and while another member still runs the other way. A unit in
        its min run in the wanted mode finishes it.
        """
        gid = self._compressor_manager.get_group_for_entity(eid)
        group = self._compressor_manager.get_groups().get(gid) if gid is not None else None
        state = self._compressor_manager.get_state(gid) if gid is not None else None
        if gid is None or group is None or state is None or not group.enforce_uniform_mode:
            return False
        enforced = self._compressor_manager.get_enforced_action(eid)
        conflicting = self._compressor_manager.conflicting_modes(eid, resting=False)
        claimed = self._uniform_claims.get(gid)
        held = (
            (enforced in UNIFORM_MODE_CONFLICTS and enforced != action)
            or action in conflicting
            or (claimed is not None and claimed != action)
        )
        if not held and enforced != action:
            held = self._uniform_switch_pending(gid, group, action, own_eids, clear=False)
        if held and self._compressor_manager.check_must_stay_active(eid):
            # Its own min run in the wanted mode goes on; in the other mode the caller holds it there
            current = _uniform_mode(self.hass.states.get(eid))
            held = current is not None and current != action
        if not held:
            # A later room this cycle must not start the other way before any state shows it
            self._uniform_claims[gid] = action
        return held

    def _members_run_against(self, eid: str, action: str) -> bool:
        """Whether units of the uniform group behind this main device still run the other way (#533)."""
        gid = self._fed_masters.get(eid)
        group = self._compressor_manager.get_groups().get(gid) if gid is not None else None
        state = self._compressor_manager.get_state(gid) if gid is not None else None
        if group is None or state is None or not group.enforce_uniform_mode:
            return False
        # Only a look: _uniform_switch_pending would start the wait for a switch nobody asked the group for
        return any(
            _uniform_mode(self.hass.states.get(m)) in UNIFORM_MODE_CONFLICTS[action] for m in state.active_members
        )

    def _uniform_switch_pending(
        self, gid: str, group: CompressorGroupConfig, action: str, skip: set[str], *, clear: bool = True
    ) -> bool:
        """A member outside ``skip`` still runs the mode ``action`` conflicts with, and the wait is not over (#533).

        Only the master step (``clear``) ends the wait: a room skipping its own unit sees nothing busy
        where the master step still waits for that unit.
        """
        conflicting = UNIFORM_MODE_CONFLICTS.get(action, frozenset())
        state = self._compressor_manager.get_state(gid)
        ignored = state.switch_ignored if state is not None else {}
        modes = {m: _uniform_mode(self.hass.states.get(m)) for m in group.members if m not in skip}
        for m, mode in modes.items():
            if m in ignored and ignored[m] != mode:
                del ignored[m]  # changed its mode: counts again, with a fresh wait
                self._compressor_manager.clear_switch_wait(gid)
        # Waited for once does not count for a unit that has started a new run since
        busy = [
            m
            for m, mode in modes.items()
            if mode in conflicting and (m not in ignored or self._compressor_manager.check_must_stay_active(m))
        ]
        if not busy:
            if clear:
                self._compressor_manager.clear_switch_wait(gid)
            return False
        if any(self._compressor_manager.check_must_stay_active(m) for m in busy):
            return True
        if self._compressor_manager.switch_wait_over(gid, action):
            # Waited once for these: they do not hold the next switch again
            for m in busy:
                ignored[m] = modes[m] or ""
            return False
        return True

    def _outdoor_heating_max(self) -> float:
        """The global outdoor heating limit as stored, for helpers outside the room cycle."""
        return _heating_max(self.hass.data[DOMAIN]["store"].get_settings())

    @staticmethod
    def _heats_with_member(room: dict, room_state: dict, members: set[str], outdoor_heating_max: float) -> bool:
        """Whether a heating room runs one of *members*, a group's units."""
        not_heating = acs_not_heating(room, outdoor_heating_max=outdoor_heating_max)
        heating = [d for d in room.get("devices", []) if d.get("entity_id", "") not in not_heating]
        if not_heating and not members.intersection(d.get("entity_id", "") for d in heating):
            return False
        orchestrated = room.get("heat_source_orchestration", False)
        return room_contributes_to_group(
            heating, members, room_state.get("active_heat_sources") if orchestrated else None
        )

    def _waiting_for_first_reading(self, area_id: str) -> bool:
        """True while a room has had no valid reading since startup, within the grace period."""
        return area_id not in self._had_valid_temp and time.monotonic() - self._startup_ts < MAX_SENSOR_STALENESS

    def _any_member_room_waiting(self, members: list[str], rooms_config: dict[str, dict]) -> bool:
        """Return True when a member room has no temperature reading or window state yet."""
        member_set = set(members)
        for area_id, room in rooms_config.items():
            waiting_for_temp = bool(room.get("temperature_sensor")) and self._waiting_for_first_reading(area_id)
            if not waiting_for_temp and not self._window_manager.is_pending(area_id):
                continue
            if room.get("is_outdoor", False) or not room.get("climate_control_enabled", True):
                continue
            device_eids = {d.get("entity_id", "") for d in room.get("devices", [])}
            if device_eids & member_set:
                return True
        return False

    def _resolve_master_hvac_mode(self, master_entity: str, action: str) -> str | None:
        """Map action to supported hvac_mode for master entity. Returns None if unsupported."""
        state = self.hass.states.get(master_entity)
        if state is None or state.state in ("unavailable", "unknown"):
            return None
        supported = state.attributes.get("hvac_modes", [])
        if action == "idle":
            if "off" in supported:
                return "off"
            _LOGGER.warning(
                "Master '%s': 'off' not supported, cannot turn idle (available: %s)",
                master_entity,
                supported,
            )
            return None
        if action in supported:
            return action
        if "heat_cool" in supported:
            return "heat_cool"
        if "auto" in supported:
            return "auto"
        _LOGGER.warning(
            "Master '%s': mode '%s' not supported (available: %s)",
            master_entity,
            action,
            supported,
        )
        return None

    async def _async_wake_member_zone(
        self,
        group: CompressorGroupConfig,
        room_states: dict[str, dict],
        rooms_config: dict[str, dict],
    ) -> None:
        """Pre-activate a member zone for ducted multi-zone systems.

        Ducted systems (e.g. AirTouch) require at least one active zone
        before the outdoor unit can start.  When all zones are off, set
        one to fan_only (always available) to enable outdoor unit startup.
        """
        for eid in group.members:
            state = self.hass.states.get(eid)
            if state is not None and state.state not in ("off", "unavailable", "unknown"):
                return
            if self._ac_dry.is_running(eid):
                return  # switched to dry this cycle, its state not shown yet

        member_set = set(group.members)
        wake_eid: str | None = None
        # ACs of heat only rooms with thermostats never run there (#476)
        heating_max = self._outdoor_heating_max()
        sitting_out = {
            eid for room in rooms_config.values() for eid in acs_not_heating(room, outdoor_heating_max=heating_max)
        }

        for area_id, room in rooms_config.items():
            if not room.get("climate_control_enabled", True):
                continue
            if room.get("is_outdoor", False):
                continue
            rs = room_states.get(area_id)
            if not rs:
                continue
            commanded = rs.get("commanded_mode", rs.get("mode", MODE_IDLE))
            if commanded == MODE_IDLE:
                continue
            devices = room.get("devices", [])
            for dev in devices:
                eid = dev.get("entity_id", "")
                if (
                    eid not in member_set
                    or eid in (rs.get("shared_idle_devices") or ())
                    or (commanded == MODE_HEATING and not self._heats_with_member(room, rs, {eid}, heating_max))
                ):
                    continue
                zone_state = self.hass.states.get(eid)
                if zone_state and "fan_only" in (zone_state.attributes.get("hvac_modes") or []):
                    wake_eid = eid
                    break
            if wake_eid:
                break

        if not wake_eid:
            # A device of a resting room (#494) or of a room without control (#36)
            # would be woken with no cycle to switch it off again
            stored = self.hass.data[DOMAIN]["store"].get_rooms()
            known = {
                eid
                for room in (*stored.values(), *rooms_config.values())
                for eid in get_all_entity_ids(room.get("devices", []))
            }
            controlled = {
                eid
                for room in rooms_config.values()
                if room.get("climate_control_enabled", True) and not room.get("is_outdoor", False)
                for eid in get_all_entity_ids(room.get("devices", []))
            }
            unruled = known - controlled
            # Switched off by hand: the user's off stays (#637)
            held_off = {
                eid
                for room in rooms_config.values()
                if is_override_active(room) and is_override_off(room)
                for eid in get_all_entity_ids(room.get("devices", []))
            }
            for eid in group.members:
                if eid in sitting_out or eid in unruled or eid in held_off:
                    continue
                zone_state = self.hass.states.get(eid)
                if zone_state and "fan_only" in (zone_state.attributes.get("hvac_modes") or []):
                    wake_eid = eid
                    break

        if not wake_eid:
            _LOGGER.debug(
                "Group '%s': no zone supports fan_only for pre-activation",
                group.name,
            )
            return

        try:
            if not await self._async_backed_off_call(
                "climate", "set_hvac_mode", {"entity_id": wake_eid, "hvac_mode": "fan_only"}
            ):
                return
            # Only a room's own cycle reports the zone stopped again; a zone of no room
            # would stay a running member for good and cancel the group's min run
            if any(wake_eid in get_all_entity_ids(r.get("devices", [])) for r in rooms_config.values()):
                self._compressor_manager.update_member(wake_eid, True)
            else:
                self._woken_zones[group.id] = wake_eid
            _LOGGER.debug(
                "Master '%s' (group '%s'): pre-activated zone '%s' (fan_only)",
                group.master_entity,
                group.name,
                wake_eid,
            )
        except Exception:  # noqa: BLE001
            _LOGGER.warning(
                "Master '%s' (group '%s'): failed to pre-activate zone '%s'",
                group.master_entity,
                group.name,
                wake_eid,
                exc_info=True,
            )

    async def _async_release_woken_zone(self, gid: str, rooms_config: dict[str, dict]) -> None:
        """Switch a zone of no room off again that was woken for the master, once the master is idle.

        No room cycle ever sends that zone anything, so without this it ran fan_only for good.
        Left alone when a room took the zone over or someone switched it to another mode.
        """
        eid = self._woken_zones.pop(gid, None)
        if eid is None or any(eid in get_all_entity_ids(r.get("devices", [])) for r in rooms_config.values()):
            return
        state = self.hass.states.get(eid)
        if state is None or state.state != "fan_only":
            return
        try:
            if not await self._async_backed_off_call(
                "climate", "set_hvac_mode", {"entity_id": eid, "hvac_mode": "off"}
            ):
                self._woken_zones.setdefault(gid, eid)
        except Exception:  # noqa: BLE001
            self._woken_zones.setdefault(gid, eid)
            _LOGGER.warning("Group '%s': failed to switch woken zone '%s' off", gid, eid, exc_info=True)

    async def _async_control_master_devices(
        self,
        room_states: dict[str, dict],
        rooms_config: dict[str, dict],
        settings: dict,
    ) -> None:
        """Control master devices based on aggregate demand from member rooms.

        Groups with master_entity get climate commands + optional script.
        Groups with only action_script (no master_entity) get script-only mode.
        """
        if not settings.get("climate_control_active", True):
            for gid in self._compressor_manager.get_groups():
                self._compressor_manager.set_desired_action(gid, None)
                self._compressor_manager.clear_delay(gid)
            return
        self._master_setpoints.prune(
            g.master_entity for g in self._compressor_manager.get_groups().values() if g.setpoint_from_rooms
        )
        for gid, group in self._compressor_manager.get_groups().items():
            if not group.master_entity and not group.action_script and not group.enforce_uniform_mode:
                continue
            try:
                has_master = bool(group.master_entity)

                # 1. Check master entity availability (only when configured)
                master_state = None
                if has_master:
                    master_state = self.hass.states.get(group.master_entity)
                    if master_state is None or master_state.state in (
                        "unavailable",
                        "unknown",
                    ):
                        _LOGGER.warning(
                            "Master '%s' (group '%s'): entity unavailable, skipping",
                            group.master_entity,
                            group.name,
                        )
                        self._compressor_manager.note_master_readable(gid, False)
                        continue
                    self._compressor_manager.note_master_readable(gid, True)
                if group.master_entity in self._fed_masters:
                    await self._async_follow_fed_master(gid, group, master_state, rooms_config)
                    continue
                self._compressor_manager.set_held_back(gid, False)

                if group.setpoint_from_rooms:
                    self._observe_master_offsets(group, room_states, rooms_config)

                # 2./3. What the member rooms want
                new_action = self._wanted_master_action(gid, group, room_states, rooms_config, settings)

                # Startup guard: don't idle the master while a member room is
                # still waiting for its first temperature reading.
                if new_action == "idle" and self._any_member_room_waiting(group.members, rooms_config):
                    continue

                # Start delay / run-on: a switch the rooms want waits, a wish that returns switches nothing
                new_action, wait = self._compressor_manager.delayed_action(gid, new_action)
                if wait > 0:
                    self._schedule_master_delay_refresh(gid, wait)

                # All in the same mode: master and script switch only once no unit runs the other way (#533)
                if (
                    group.enforce_uniform_mode
                    and new_action != (self._compressor_manager.get_state(gid) or CompressorGroupState()).master_action
                    and self._uniform_switch_pending(gid, group, new_action, set())
                ):
                    _LOGGER.debug(
                        "Group '%s': switch to %s waits for units still in the other mode",
                        group.name,
                        new_action,
                    )
                    continue

                # 4. Get previous state for transition detection
                state = self._compressor_manager.get_state(gid)
                prev_action = state.master_action if state else None
                if new_action == prev_action:
                    self._compressor_manager.clear_switch_wait(gid)

                # 5. Control the master entity (when configured)
                if has_master and master_state is not None:
                    # Min-run/min-off guard: prevent master short-cycling
                    if not self._compressor_manager.check_master_can_switch(gid, new_action):
                        continue

                    votes = (
                        self._member_votes(group, _MODE_OF_ACTION[new_action], room_states, rooms_config, settings)
                        if group.setpoint_from_rooms and new_action in _MODE_OF_ACTION
                        else []
                    )
                    target = self._master_target(group, new_action, votes)
                    if target is None:
                        if new_action != "idle":
                            _LOGGER.warning(
                                "Master '%s' (group '%s'): cannot resolve mode for action '%s', skipping",
                                group.master_entity,
                                group.name,
                                new_action,
                            )
                        continue

                    # Redundancy check — compare with the entity's actual state
                    if self._master_matches(master_state, target):
                        self._compressor_manager.set_master_action(gid, new_action)
                        if new_action == "idle":
                            await self._async_release_woken_zone(gid, rooms_config)
                        # Still call script if action changed
                        if new_action != prev_action and group.action_script:
                            await self._call_action_script(group, state, new_action)
                        continue

                    # Pre-activate a zone for ducted multi-zone systems where
                    # the outdoor unit requires at least one active zone (#135).
                    # Not into fan_only for a uniform-mode group that starts heating (#533).
                    if (
                        new_action != "idle"
                        and (prev_action is None or prev_action == "idle")
                        and not (
                            group.enforce_uniform_mode and "fan_only" in UNIFORM_MODE_CONFLICTS.get(new_action, ())
                        )
                    ):
                        await self._async_wake_member_zone(group, room_states, rooms_config)

                    if not await self._async_command_master(group, master_state, target):
                        continue  # don't update state on failed command
                    if new_action == "idle":
                        await self._async_release_woken_zone(gid, rooms_config)

                # 6. Call action script on transition
                if new_action != prev_action and group.action_script:
                    await self._call_action_script(group, state, new_action)

                # 7. Update state + log transition
                if new_action != prev_action:
                    label = group.master_entity or group.action_script or f"group:{group.id}"
                    _LOGGER.info(
                        "Master '%s' (group '%s'): %s -> %s",
                        label,
                        group.name,
                        prev_action,
                        new_action,
                    )
                self._compressor_manager.set_master_action(gid, new_action)

            except Exception:  # noqa: BLE001
                _LOGGER.warning(
                    "Master device control failed for group '%s'",
                    group.name,
                    exc_info=True,
                )

    def _wanted_master_action(
        self,
        gid: str,
        group: CompressorGroupConfig,
        room_states: dict[str, dict],
        rooms_config: dict[str, dict],
        settings: dict,
    ) -> str:
        action = resolve_master_action(
            self._collect_member_room_modes(group.members, room_states, rooms_config, settings),
            group.conflict_resolution,
            self.outdoor_temp_effective,
            settings.get("outdoor_heating_max", DEFAULT_OUTDOOR_HEATING_MAX),
            min(group.min_rooms, self._member_room_count(group.members, rooms_config)),
        )
        self._compressor_manager.set_desired_action(gid, action)
        return action

    def _member_votes(
        self,
        group: CompressorGroupConfig,
        mode: str,
        room_states: dict[str, dict],
        rooms_config: dict[str, dict],
        settings: dict,
    ) -> list[RoomVote]:
        """The member rooms that want *mode* from their own devices, for the master they hang on."""
        votes = []
        for area_id, wish, _ in self._member_room_wishes(group.members, room_states, rooms_config, settings):
            if wish != mode:
                continue
            rs = room_states[area_id]
            targets = {MODE_HEATING: rs.get("heat_target"), MODE_COOLING: rs.get("cool_target")}
            ahead = rs.get("preheat")
            if ahead and ahead["mode"] == mode:
                targets[mode] = ahead["target"]
            power = rs.get("heating_power") or 0
            votes.append(
                RoomVote(
                    area_id=area_id,
                    mode=mode,
                    temp=rs.get("current_temp"),
                    heat_target=targets[MODE_HEATING],
                    cool_target=targets[MODE_COOLING],
                    power_fraction=max(MIN_POWER_FRACTION, power / 100),
                    fed=True,
                )
            )
        return votes

    def _uniform_master_action(
        self,
        group: CompressorGroupConfig,
        action: str,
        shares: list[RoomShare],
        room_states: dict[str, dict],
        rooms_config: dict[str, dict],
        settings: dict,
    ) -> str:
        """The common mode of a uniform group whose master also has rooms of its own (#533).

        The group's conflict rule decides between them, but not for a mode another room is already
        further past than the winner needs it: the master would rest and nobody got anything.
        """
        votes = [v for s in shares if (v := s.votes[group.master_entity]).abstain is None]
        own = {v.mode for v in votes} - {MODE_IDLE}
        needed = min(group.min_rooms, self._member_room_count(group.members, rooms_config))
        for mode in (MODE_HEATING, MODE_COOLING):
            asking = self._member_votes(group, mode, room_states, rooms_config, settings)
            votes += asking if len(asking) >= needed else []
        modes = [v.mode for v in votes if v.mode != MODE_IDLE]
        if not modes:
            return action
        if not own:
            return self._held_uniform_direction(group, action, set(modes)) if action != "idle" else action
        viable = self._shared.arbiter.viable(group.master_entity, votes)
        action = resolve_master_action(
            viable if len(viable) == 1 else modes,
            group.conflict_resolution,
            self.outdoor_temp_effective,
            _heating_max(settings),
        )
        return self._held_uniform_direction(group, action, set(modes))

    def _held_uniform_direction(self, group: CompressorGroupConfig, action: str, modes: set[str]) -> str:
        """Keep the direction for a run and for the pause before it: near a tie noise would turn it all day."""
        now = time.time()
        held, since = self._uniform_turns.get(group.id, (None, 0.0))
        running = self._shared.arbiter.mode(group.master_entity)
        started = self._shared.arbiter.since(group.master_entity)
        if started is not None and now - started < max(group.min_run_seconds, SHARED_CHANGEOVER_S):
            action = "heat" if running == MODE_HEATING else "cool"
        elif (
            started is None
            and held is not None
            and _MODE_OF_ACTION[held] in modes
            and now - since < SHARED_CHANGEOVER_S + SHARED_MIN_OFF_S
        ):
            action = held
        if action != held:
            self._uniform_turns[group.id] = (action, now)
        return action

    def _fed_votes(
        self,
        group: CompressorGroupConfig,
        shares: list[RoomShare],
        room_states: dict[str, dict],
        rooms_config: dict[str, dict],
        settings: dict,
    ) -> list[RoomVote]:
        """What the group's rooms want from a master that is also a device of a room, after the group's own rules."""
        self._observe_master_offsets(group, room_states, rooms_config)
        wanted = self._wanted_master_action(group.id, group, room_states, rooms_config, settings)
        if wanted == "idle" and self._any_member_room_waiting(group.members, rooms_config):
            return [RoomVote(area_id="", mode=MODE_IDLE, abstain=ABSTAIN_PENDING, fed=True)]
        if group.enforce_uniform_mode:
            common = self._uniform_master_action(group, wanted, shares, room_states, rooms_config, settings)
            # The members hear of a direction only the own rooms want before one of them starts the other way
            self._compressor_manager.set_desired_action(group.id, common)
            wanted = common if wanted in _MODE_OF_ACTION else wanted
        action, wait = self._compressor_manager.delayed_action(group.id, wanted)
        if wait > 0:
            self._schedule_master_delay_refresh(group.id, wait)
        if group.enforce_uniform_mode and wanted in _MODE_OF_ACTION and action not in (wanted, "idle"):
            return []
        if action not in _MODE_OF_ACTION or not self._master_can(group.master_entity, action):
            return []
        if (
            group.enforce_uniform_mode
            and action != (self._compressor_manager.get_state(group.id) or CompressorGroupState()).master_action
            and self._uniform_switch_pending(group.id, group, action, set())
        ):
            return []
        mode = _MODE_OF_ACTION[action]
        votes = self._member_votes(group, mode, room_states, rooms_config, settings)
        if not votes and wanted == action and mode == MODE_COOLING:
            # A unit that dries needs the outdoor unit cooling (#440)
            votes = [
                RoomVote(
                    area_id=area_id,
                    mode=mode,
                    temp=room_states[area_id].get("current_temp"),
                    cool_target=room_states[area_id].get("cool_target") or room_states[area_id].get("current_temp"),
                    power_fraction=MIN_POWER_FRACTION,
                    fed=True,
                )
                for area_id, _, drying in self._member_room_wishes(group.members, room_states, rooms_config, settings)
                if drying
            ]
        if not votes and wanted != action and self._shared.arbiter.mode(group.master_entity) == mode:
            # Run-on: nobody wants it any more, the master runs on as long as its own room allows
            votes = [RoomVote(area_id="", mode=mode, power_fraction=MIN_POWER_FRACTION, fed=True)]
        return votes

    def _master_can(self, eid: str, action: str) -> bool:
        """False only for a master that says it knows neither the mode nor one that includes it."""
        state = self.hass.states.get(eid)
        modes = state.attributes.get("hvac_modes") if state is not None else None
        return not modes or modes == ["off"] or not {action, "heat_cool", "auto"}.isdisjoint(modes)

    def _bind_to_uniform_group(self, group: CompressorGroupConfig, shares: list[RoomShare]) -> dict[str, str]:
        """All in one mode: the master's own rooms wait while the group wants, or still runs, the other one (#533).

        Returns what the waiting rooms want.
        """
        waiting: dict[str, str] = {}
        if not group.enforce_uniform_mode:
            return waiting
        state = self._compressor_manager.get_state(group.id) or CompressorGroupState()
        for share in shares:
            vote = share.votes[group.master_entity]
            action = {MODE_HEATING: "heat", MODE_COOLING: "cool"}.get(vote.mode)
            if action is None:
                continue
            against = state.desired_action in _MODE_OF_ACTION and state.desired_action != action
            if against or (
                action != state.master_action
                and self._uniform_switch_pending(group.id, group, action, set(), clear=False)
            ):
                share.votes[group.master_entity] = replace(vote, mode=MODE_IDLE)
                waiting[share.area_id] = action
        return waiting

    def _show_uniform_wait(
        self, group: CompressorGroupConfig, waiting: dict[str, str], room_states: dict[str, dict]
    ) -> None:
        state = self._compressor_manager.get_state(group.id) or CompressorGroupState()
        turning_to = state.desired_action if state.desired_action in _MODE_OF_ACTION else state.master_action
        for area_id, wanted in waiting.items():
            rs = room_states[area_id]
            if rs["compressor_protection_active"] or rs["mode"] != MODE_IDLE:
                continue
            rs["compressor_protection_active"] = True
            rs["compressor_protection_reason"], rs["compressor_protection_until"] = "uniform_mode", None
            rs["uniform_group_mode"] = turning_to if turning_to in _MODE_OF_ACTION and turning_to != wanted else None

    def _group_rests_master(self, group: CompressorGroupConfig) -> bool:
        """Whether the group's off temperature (not the own room's idle action) is how the master stops."""
        if not group.rests_on_setpoint:
            return False
        state = self.hass.states.get(group.master_entity)
        modes = (state.attributes.get("hvac_modes") if state is not None else None) or ["off"]
        return "off" in modes or self._master_keeps_heat(group, group.off_temperature)

    async def _async_wake_for_fed_master(
        self, group: CompressorGroupConfig, room_states: dict[str, dict], rooms_config: dict[str, dict], mode: str
    ) -> None:
        """A ducted system needs an open zone before its master starts (#135)."""
        state = self._compressor_manager.get_state(group.id)
        action = "heat" if mode == MODE_HEATING else "cool"
        if state is not None and state.master_action not in (None, "idle"):
            return
        if group.enforce_uniform_mode and "fan_only" in UNIFORM_MODE_CONFLICTS.get(action, ()):
            return
        await self._async_wake_member_zone(group, room_states, rooms_config)

    async def _async_follow_fed_master(
        self,
        gid: str,
        group: CompressorGroupConfig,
        master_state: Any,
        rooms_config: dict[str, dict],
    ) -> None:
        """What is left to do for a master the shared device step has commanded: rest, zone, script, state."""
        outcome = self._shared.outcomes.get(group.master_entity)
        if outcome is None or not outcome.decision.send:
            return
        state = self._compressor_manager.get_state(gid)
        previous = state.master_action if state else None
        action = {MODE_HEATING: "heat", MODE_COOLING: "cool"}.get(outcome.running, "idle")
        # Only its own room without a sensor uses it: the thermostat regulates that room itself
        self_regulated = outcome.decision.reason == REASON_SELF_REGULATED
        if self_regulated:
            action = "idle"
        wanted = state.desired_action if state else None
        # A unit that cools on its own while the master only heats is not kept from anything
        needed = wanted in _MODE_OF_ACTION and self._master_can(group.master_entity, str(wanted))
        self._compressor_manager.set_held_back(gid, action == "idle" and needed)
        if action == "idle":
            busy = self_regulated or outcome.coil_dry.active or outcome.ac_dry.active or outcome.circulating
            target = self._master_target(group, action) if group.rests_on_setpoint and not busy else None
            if target is not None and not self._valve_manager.is_entity_cycling(group.master_entity):
                if not self._master_matches(master_state, target):
                    await self._async_command_master(group, master_state, target)
            await self._async_release_woken_zone(gid, rooms_config)
        if action != previous and group.action_script:
            await self._call_action_script(group, state, action)
        self._compressor_manager.set_master_action(gid, action)

    def _observe_master_offsets(
        self, group: CompressorGroupConfig, room_states: dict[str, dict], rooms_config: dict[str, dict]
    ) -> None:
        """Learn how much warmer the master thermostat reads than each room it heats for."""
        members = set(group.members)
        own = set(self._drivers.get(group.master_entity, ()))
        reading, action, _ = self._shared.device_state(group.master_entity, MODE_HEATING)
        for area_id, rs in room_states.items():
            devices = rooms_config.get(area_id, {}).get("devices", [])
            if area_id not in own and members & set(get_all_entity_ids(devices)):
                self._head_offsets.observe(
                    shared_offset_key(group.master_entity, area_id),
                    action,
                    reading,
                    rs.get("current_temp_raw"),
                    time.time(),
                )

    def _master_room_setpoint(self, group: CompressorGroupConfig, mode: str, votes: list[RoomVote]) -> float | None:
        eid = group.master_entity
        reading, action, setpoint = self._shared.device_state(eid, mode)
        running = SharedDeviceController.thermostat_runs(mode, reading, action, setpoint)
        value = self._master_setpoints.setpoint(eid, mode, votes, reading=reading, running=running, now=time.time())
        return value if value is not None else group.on_temperature if mode == MODE_HEATING else None

    def _master_target(
        self, group: CompressorGroupConfig, action: str, votes: Sequence[RoomVote] = ()
    ) -> tuple[str, float | None] | None:
        """State the master entity should be in for *action*: (mode or on/off, setpoint or None).

        A switch or input_boolean is on for heat and cool. A climate master gets the
        mode, heating with its on temperature or, with ``setpoint_source`` rooms, heating and
        cooling with a setpoint from what its rooms need; off sets its off temperature first, or,
        with off mode "temperature", keeps the heat mode at the off temperature (not after
        cooling). The off temperature counts only together with an on temperature.
        None when the climate master supports no fitting mode.
        """
        if group.master_domain != "climate":
            return ("off" if action == "idle" else "on", None)
        if group.setpoint_from_rooms:
            if action == "idle":
                self._master_setpoints.rest(group.master_entity, time.time())
            else:
                hvac_mode = self._resolve_master_hvac_mode(group.master_entity, action)
                room_mode = _MODE_OF_ACTION[action]
                return (hvac_mode, self._master_room_setpoint(group, room_mode, list(votes))) if hvac_mode else None
        if action == "heat":
            mode = self._resolve_master_hvac_mode(group.master_entity, "heat")
            return (mode, group.on_temperature) if mode else None
        if action == "idle":
            # Without an on temperature the off one would stay on the thermostat when heating starts
            off_temperature = group.off_temperature if group.sends_setpoint else None
            keep_heat = self._master_keeps_heat(group, off_temperature)
            mode = self._resolve_master_hvac_mode(group.master_entity, "heat" if keep_heat else "idle")
            # The off temperature is a heating setpoint: a unit that cooled is only switched off
            if not keep_heat and self._master_cooled(group):
                off_temperature = None
            return (mode, off_temperature) if mode else None
        mode = self._resolve_master_hvac_mode(group.master_entity, action)
        return (mode, None) if mode else None

    def _master_keeps_heat(self, group: CompressorGroupConfig, off_temperature: float | None) -> bool:
        """Off mode "temperature", or a thermostat without "off": idle keeps the heat mode at the off temperature.

        Only for a thermostat that takes a setpoint, and only after it last heated, or, before
        RoomMind sent it heat or cool (startup), when it sits in heat or cannot cool at all: a
        heat pump that cooled is switched off.
        """
        state = self.hass.states.get(group.master_entity)
        modes = state.attributes.get("hvac_modes", []) if state is not None else []
        if off_temperature is None or (group.off_mode != MASTER_OFF_MODE_TEMPERATURE and "off" in modes):
            return False
        if state is None or not _takes_setpoint(state) or "heat" not in modes:
            return False
        if _uniform_mode(state) in _MASTER_COOLING_MODES:
            return False
        group_state = self._compressor_manager.get_state(group.id)
        last = group_state.master_last_active if group_state is not None else None
        if last is not None:
            return last == "heat"
        if state.state == "heat":
            return True
        return not any(m in modes for m in ("cool", "heat_cool", "auto"))

    def _master_cooled(self, group: CompressorGroupConfig) -> bool:
        """Whether the master last ran cooling: sent cool last, or sits in a cooling mode."""
        group_state = self._compressor_manager.get_state(group.id)
        if group_state is not None and group_state.master_last_active == "cool":
            return True
        return _uniform_mode(self.hass.states.get(group.master_entity)) in _MASTER_COOLING_MODES

    def _master_setpoint(self, state: Any, temperature: float) -> float:
        """*temperature* (stored in °C) in HA's unit, within the master thermostat's min_temp/max_temp."""
        value = celsius_to_ha_temp(self.hass, temperature)
        for bound, pick in (("min_temp", max), ("max_temp", min)):
            try:
                value = pick(value, float(state.attributes[bound]))
            except (KeyError, TypeError, ValueError):
                pass
        return value

    def _master_matches(self, state: Any, target: tuple[str, float | None]) -> bool:
        """True when the master entity already is in *target* (a switched-off climate ignores its setpoint).

        The setpoint matches within half the thermostat's step, which rounds what it is sent.
        """
        mode, temperature = target
        if state.state != mode:
            return False
        # A thermostat without a setpoint, or one not reporting it (a range in heat_cool): resending changes nothing
        if (
            temperature is None
            or mode == "off"
            or not _takes_setpoint(state)
            or state.attributes.get("temperature") is None
        ):
            return True
        try:
            step = float(
                state.attributes.get("target_temp_step") or (1.0 if ha_temp_unit_str(self.hass) == "°F" else 0.5)
            )
            current = float(state.attributes.get("temperature"))
            return abs(current - self._master_setpoint(state, temperature)) <= max(
                MASTER_TEMPERATURE_TOLERANCE, step / 2
            )
        except (TypeError, ValueError):
            return False

    async def _async_command_master(
        self, group: CompressorGroupConfig, state: Any, target: tuple[str, float | None]
    ) -> bool:
        """Send the master entity into *target*.

        Returns False when switching it failed. A setpoint the thermostat refuses does not
        undo the switch: it is warned about once and tried again on the next change.
        """
        mode, temperature = target
        entity_id = group.master_entity
        domain = group.master_domain
        if domain != "climate":
            return await self._async_master_call(group, domain, "turn_off" if mode == "off" else "turn_on", {})
        setpoint = None if temperature is None else self._master_setpoint(state, temperature)
        needs_setpoint = temperature is not None and not self._master_matches(state, (state.state, temperature))
        if mode == "off":
            if state.state == "off":
                return True
            # The setpoint first: many thermostats take none while off
            if needs_setpoint:
                await self._async_master_call(
                    group, "climate", "set_temperature", {"temperature": setpoint}, quiet=True
                )
            return await self._async_master_call(group, "climate", "set_hvac_mode", {"hvac_mode": "off"})
        if state.state != mode and not await self._async_master_call(
            group, "climate", "set_hvac_mode", {"hvac_mode": mode}
        ):
            return False
        if setpoint is not None and (state.state != mode or needs_setpoint):
            await self._async_master_call(group, "climate", "set_temperature", {"temperature": setpoint}, quiet=True)
        _LOGGER.debug("Master '%s' (group '%s'): %s at %s", entity_id, group.name, mode, setpoint)
        return True

    async def _async_backed_off_call(self, domain: str, service: str, data: dict) -> bool:
        """Device call that waits after a failed one, same wait as the rooms' commands (#626).

        False when it waits; raises when the call fails.
        """
        entity_id = data["entity_id"]
        if command_backoff.waiting(entity_id, service, data, time.monotonic()):
            return False
        try:
            await async_device_call(self.hass, domain, service, data)
        except Exception:
            command_backoff.failed(entity_id, service, data, time.monotonic())
            raise
        command_backoff.succeeded(entity_id, service)
        return True

    async def _async_master_call(
        self, group: CompressorGroupConfig, domain: str, service: str, data: dict, *, quiet: bool = False
    ) -> bool:
        """Call one service on the master; *quiet* warns about a failure only once per group.

        False for a failed call and for one that waits after an earlier failure (#626).
        """
        try:
            if not await self._async_backed_off_call(domain, service, {"entity_id": group.master_entity, **data}):
                return False
        except Exception:  # noqa: BLE001
            if not quiet or group.id not in self._master_setpoint_warned:
                _LOGGER.warning(
                    "Master '%s' (group '%s'): %s.%s %s failed",
                    group.master_entity,
                    group.name,
                    domain,
                    service,
                    data,
                    exc_info=True,
                )
                if quiet:
                    self._master_setpoint_warned.add(group.id)
            return False
        if quiet:
            self._master_setpoint_warned.discard(group.id)
        return True

    def _schedule_master_delay_refresh(self, group_id: str, seconds: float) -> None:
        """Refresh when a group's start delay or run-on ends, so it switches to the second."""
        if (old := self._master_delay_timers.pop(group_id, None)) is not None:
            old()

        async def _due(_now: Any) -> None:
            self._master_delay_timers.pop(group_id, None)
            await self.async_request_refresh()

        self._master_delay_timers[group_id] = async_call_later(self.hass, seconds + 0.1, _due)

    def cancel_master_delay_timers(self) -> None:
        """Stop pending start delay / run-on refreshes (unload)."""
        for cancel in self._master_delay_timers.values():
            cancel()
        self._master_delay_timers.clear()

    async def _call_action_script(
        self,
        group: CompressorGroupConfig,
        state: CompressorGroupState | None,
        new_action: str,
    ) -> None:
        """Call the group's action script with transition variables."""
        script_state = self.hass.states.get(group.action_script)
        if script_state is None:
            _LOGGER.warning(
                "Master group '%s': action script '%s' not found",
                group.name,
                group.action_script,
            )
            return
        try:
            await self.hass.services.async_call(
                "script",
                "turn_on",
                {
                    "entity_id": group.action_script,
                    "variables": {
                        "action": new_action,
                        "master_entity": group.master_entity,
                        "members": group.members,
                        "active_members": [eid for eid in group.members if state and eid in state.active_members],
                    },
                },
                blocking=False,
                context=make_roommind_context(),
            )
        except Exception:  # noqa: BLE001
            _LOGGER.warning(
                "Master group '%s': action script '%s' failed",
                group.name,
                group.action_script,
                exc_info=True,
            )
