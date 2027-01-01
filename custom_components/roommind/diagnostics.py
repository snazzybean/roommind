"""Diagnostics support for RoomMind."""

from __future__ import annotations

import time
from datetime import time as dt_time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import __version__ as HA_VERSION
from homeassistant.core import HomeAssistant

from .const import DEFAULT_CONTROL_MODE, DOMAIN, HEATING_SYSTEM_RADIATOR, VERSION
from .control.mpc_controller import _active_targets, _last_commands, _now, _sent_at, boost_limits, setback_limits
from .control.residual_heat import residual_tau
from .utils.device_utils import get_all_entity_ids
from .utils.history_store import DETAIL_FIELDS

# v2 adds what a simulation needs to rebuild a setup (device capabilities, referenced
# entity states, full EKF state, schedule blocks, 48 h history).
DIAGNOSTICS_SCHEMA_VERSION = 2
HISTORY_48H_MAX_ROWS = 1000
_ROOM_ENTITY_KEYS = (
    "temperature_sensor",
    "humidity_sensor",
    "schedule_selector_entity",
    "cover_schedule_selector_entity",
)
# Exports end up in public issues: no person entities, no timing of occupancy.
_ROOM_ENTITY_LIST_KEYS = ("window_sensors", "occupancy_sensors", "covers")
_PRIVATE_DEVICE_CLASSES = ("occupancy", "presence", "motion")
HISTORY_48H_FIELDS = [f for f in DETAIL_FIELDS if f not in ("occupancy", "model_occupancy")]


def _build_model_info(estimator: Any) -> dict[str, Any]:
    """Build model diagnostics from a ThermalEKF estimator."""
    rc = estimator.get_model()
    return {
        "alpha": round(estimator._x[1], 6),
        "beta_h": round(estimator._x[2], 4),
        "beta_c": round(estimator._x[3], 4),
        "beta_f": round(estimator._x[6], 4),
        "n_updates": estimator._n_updates,
        "n_idle": estimator._n_idle,
        "n_heating": estimator._n_heating,
        "n_cooling": estimator._n_cooling,
        "applicable_modes": sorted(estimator._applicable_modes),
        "P_diagonal": [round(estimator._P[i][i], 6) for i in range(len(estimator._x))],
        "prediction_std_idle": round(estimator.prediction_std(0.0, 20.0, 15.0, 5.0), 4),
        "prediction_std_heating": round(estimator.prediction_std(rc.Q_heat, 20.0, 10.0, 5.0), 4),
        "confidence": round(estimator.confidence, 4),
        "model_params": rc.to_dict(),
    }


def _build_device_states(hass: HomeAssistant, devices: list[dict]) -> list[dict[str, Any]]:
    """Build HA entity state snapshot for each device."""
    result = []
    for dev in devices:
        eid = dev.get("entity_id", "")
        state = hass.states.get(eid)
        entry: dict[str, Any] = {
            "entity_id": eid,
            "type": dev.get("type", ""),
            "role": dev.get("role", ""),
            "idle_action": dev.get("idle_action", "off"),
            "idle_fan_mode": dev.get("idle_fan_mode", ""),
            "setback_auto_off": dev.get("setback_auto_off", False),
            "setpoint_mode": dev.get("setpoint_mode", "proportional"),
            "setpoint_offset": dev.get("setpoint_offset", 0.0),
            "max_boost": dev.get("max_boost"),
            "setback_offset": dev.get("setback_offset"),
            "coil_dry": dev.get("coil_dry", "inherit"),
            "coil_dry_minutes": dev.get("coil_dry_minutes", 0),
            "coil_dry_mode": dev.get("coil_dry_mode", ""),
            "coil_dry_fan_mode": dev.get("coil_dry_fan_mode", ""),
            "valve_opening_entity": dev.get("valve_opening_entity", ""),
            "valve_closing_entity": dev.get("valve_closing_entity", ""),
            "valve_closing_mode": dev.get("valve_closing_mode", "closing_degree"),
            "valve_thermostat_off": dev.get("valve_thermostat_off", False),
            "damper_entities": dev.get("damper_entities", []),
            "damper_min_open": dev.get("damper_min_open"),
            "circulate": dev.get("circulate", False),
        }
        if state:
            attrs = state.attributes
            entry["ha_state"] = state.state
            entry["hvac_mode"] = attrs.get("hvac_mode")
            entry["hvac_modes"] = attrs.get("hvac_modes", [])
            entry["current_temperature"] = attrs.get("current_temperature")
            entry["temperature"] = attrs.get("temperature")
            entry["min_temp"] = attrs.get("min_temp")
            entry["max_temp"] = attrs.get("max_temp")
            entry["target_temp_low"] = attrs.get("target_temp_low")
            entry["target_temp_high"] = attrs.get("target_temp_high")
            entry["fan_mode"] = attrs.get("fan_mode")
            entry["fan_modes"] = attrs.get("fan_modes", [])
            entry["target_temp_step"] = attrs.get("target_temp_step")
            entry["supported_features"] = attrs.get("supported_features")
            entry["hvac_action"] = attrs.get("hvac_action")
            entry["preset_mode"] = attrs.get("preset_mode")
            entry["preset_modes"] = attrs.get("preset_modes")
            entry["assumed_state"] = attrs.get("assumed_state", False)
        else:
            entry["ha_state"] = "not_found"
        last_cmd = _last_commands.get(eid)
        if last_cmd:
            entry["last_command"] = dict(last_cmd)
        now = _now()
        ages = {service: round(now - ts) for (cmd_eid, service), ts in _sent_at.items() if cmd_eid == eid}
        if ages:
            entry["command_age_s"] = ages
        if eid in _active_targets:
            entry["active_target"] = list(_active_targets[eid])
        result.append(entry)
    return result


def _plain(value: Any) -> Any:
    """Schedule blocks hold datetime.time objects; export them as "HH:MM:SS" strings."""
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    if isinstance(value, dt_time):
        return value.isoformat()
    return value


def _build_entity_states(hass: HomeAssistant, config: dict) -> dict[str, dict[str, Any]]:
    """State of every entity a room refers to (sensors, windows, schedules, ...)."""
    ids: list[str] = [config.get(k, "") for k in _ROOM_ENTITY_KEYS]
    for key in _ROOM_ENTITY_LIST_KEYS:
        ids.extend(config.get(key) or [])
    for key in ("schedules", "cover_schedules"):
        ids.extend(s.get("entity_id", "") for s in config.get(key) or [])
    now = time.time()
    result: dict[str, dict[str, Any]] = {}
    for eid in ids:
        if not eid or eid in result:
            continue
        state = hass.states.get(eid)
        if state is None:
            result[eid] = {"state": "not_found"}
            continue
        device_class = state.attributes.get("device_class")
        entry = {
            "state": state.state,
            "unit": state.attributes.get("unit_of_measurement"),
            "device_class": device_class,
        }
        if device_class not in _PRIVATE_DEVICE_CLASSES:
            entry["age_s"] = round(now - state.last_changed.timestamp())
        result[eid] = entry
    return result


def _build_window_state(coordinator: Any, area_id: str) -> dict[str, Any]:
    """Build window manager state for a room."""
    wm = coordinator._window_manager
    now = time.time()
    result: dict[str, Any] = {
        "paused": wm._paused.get(area_id, False),
    }
    open_since = wm._open_since.get(area_id)
    if open_since:
        result["open_since"] = round(now - open_since)
    closed_since = wm._closed_since.get(area_id)
    if closed_since:
        result["closed_since"] = round(now - closed_since)
    return result


def _build_cover_state(coordinator: Any, area_id: str) -> dict[str, Any] | None:
    """Build cover manager state for a room."""
    cm = coordinator._cover_manager
    if area_id not in cm._states:
        return None
    cs = cm._states[area_id]
    now = time.time()
    result: dict[str, Any] = {
        "current_position": cs.current_position,
        "last_commanded_position": cs.last_commanded_position,
        "last_was_forced": cs.last_was_forced,
        "owned": cs.owned,
        "baseline_position": cs.baseline_position,
    }
    if cs.last_change_ts:
        result["last_change_ago_s"] = round(now - cs.last_change_ts)
    if cs.last_command_ts:
        result["last_command_ago_s"] = round(now - cs.last_command_ts)
    if cs.user_override_until > now:
        result["user_override_remaining_s"] = round(cs.user_override_until - now)

    return result


def _build_compressor_state(coordinator: Any) -> dict[str, Any]:
    """Build compressor group manager state."""
    cgm = coordinator._compressor_manager
    # CompressorGroupManager stores time.monotonic() stamps, not wall-clock time
    now = time.monotonic()
    groups: dict[str, Any] = {}
    for gid, state in cgm._states.items():
        group_cfg = cgm._groups.get(gid)
        entry: dict[str, Any] = {
            "active_members": sorted(state.active_members),
            "min_run_s": group_cfg.min_run_seconds if group_cfg else None,
            "min_off_s": group_cfg.min_off_seconds if group_cfg else None,
        }
        if state.compressor_on_since:
            entry["on_for_s"] = round(now - state.compressor_on_since)
        if state.compressor_off_since:
            entry["off_for_s"] = round(now - state.compressor_off_since)
        if group_cfg and (group_cfg.master_entity or group_cfg.enforce_uniform_mode):
            entry["master_entity"] = group_cfg.master_entity
            entry["master_action"] = state.master_action
            entry["desired_action"] = state.desired_action
            entry["last_mode_action"] = state.last_mode_action
            if state.switch_wait_action:
                entry["switch_wait_action"] = state.switch_wait_action
            entry["conflict_resolution"] = group_cfg.conflict_resolution
            entry["enforce_uniform_mode"] = group_cfg.enforce_uniform_mode
            if group_cfg.action_script:
                entry["action_script"] = group_cfg.action_script
            if state.master_on_since:
                entry["master_on_for_s"] = round(now - state.master_on_since)
            entry["min_rooms"] = group_cfg.min_rooms
            if group_cfg.start_delay_seconds or group_cfg.run_on_seconds:
                entry["start_delay_s"] = group_cfg.start_delay_seconds
                entry["run_on_s"] = group_cfg.run_on_seconds
                pending = cgm.delay_pending(gid)
                if pending:
                    entry["delay_pending"] = {"action": pending[0], "left_s": round(pending[1])}
            if group_cfg.overheat_protection:
                entry["overheat_hold_s"] = group_cfg.overheat_hold_seconds
                entry["overheat_pending_left_s"] = {
                    area: round(max(0.0, deadline - now)) for area, deadline in state.overheat_pending.items()
                }
                entry["overheat_hold_left_s"] = {
                    area: round(max(0.0, until - now)) for area, (until, _) in state.overheat_hold.items()
                }
            if group_cfg.sends_setpoint or group_cfg.off_temperature is not None:
                entry["setpoint_source"] = group_cfg.setpoint_source
                entry["on_temperature"] = group_cfg.on_temperature
                entry["off_temperature"] = group_cfg.off_temperature
                entry["off_mode"] = group_cfg.off_mode
        groups[gid] = entry
    return groups


def _build_valve_state(coordinator: Any) -> dict[str, Any]:
    """Build valve manager state."""
    vm = coordinator._valve_manager
    now = time.time()
    result: dict[str, Any] = {
        "currently_cycling": {eid: round(now - ts) for eid, ts in vm._cycling.items()},
    }
    if vm._last_actuation:
        result["last_actuation"] = {eid: round(now - ts) for eid, ts in vm._last_actuation.items()}
    return result


def _person_aliases(settings: dict, rooms_config: dict[str, dict]) -> dict[str, str]:
    """person.* entity -> person_1, person_2, ... in the order RoomMind lists them.

    Exports end up in public issues: who is home stays readable, whose name it is does not.
    """
    persons = list(settings.get("presence_persons") or [])
    for room in rooms_config.values():
        persons += [p for p in room.get("presence_persons") or [] if p not in persons]
    return {pid: f"person_{n}" for n, pid in enumerate(dict.fromkeys(persons), start=1)}


def _with_person_aliases(data: dict, aliases: dict[str, str]) -> dict:
    """A copy whose presence_persons list shows the aliases."""
    if "presence_persons" not in data:
        return dict(data)
    persons = data.get("presence_persons") or []
    return {**data, "presence_persons": [aliases.get(p, p) for p in persons]}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, config_entry: ConfigEntry) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    data = hass.data.get(DOMAIN, {})
    store = data.get("store")
    coordinator = data.get("coordinator")

    if not store:
        return {"error": "Integration not loaded"}

    settings = store.get_settings()
    rooms_config = store.get_rooms()
    aliases = _person_aliases(settings, rooms_config)
    live_states = coordinator.rooms if coordinator else {}

    # Build per-room diagnostics
    rooms_diag: dict[str, dict] = {}
    for area_id, config in rooms_config.items():
        live = live_states.get(area_id, {})
        # Expose all room state fields with sensible defaults
        live_diag: dict[str, Any] = {
            "current_temp": None,
            "current_humidity": None,
            "target_temp": None,
            "heat_target": None,
            "cool_target": None,
            "mode": "idle",
            "heating_power": 0,
            "device_setpoint": None,
            "window_open": False,
            "override_active": False,
            "mpc_active": False,
            "confidence": None,
            "presence_away": False,
            "force_off": False,
            "n_observations": 0,
        }
        live_diag.update({k: v for k, v in live.items() if k not in ("area_id", "current_temp_raw")})
        live_diag["ignore_presence"] = config.get("ignore_presence", False)

        # Sensor entity availability
        temp_sensor_id = config.get("temperature_sensor", "")
        if temp_sensor_id:
            ts = hass.states.get(temp_sensor_id)
            live_diag["sensor_state"] = ts.state if ts else "not_found"
        else:
            live_diag["sensor_state"] = "no_sensor"

        # Coordinator internal state for this room
        if coordinator:
            live_diag["previous_mode"] = coordinator._previous_modes.get(area_id, "idle")
            on_since = coordinator._mode_on_since.get(area_id)
            if on_since is not None:
                live_diag["mode_active_for_s"] = round(time.time() - on_since)
            cached = coordinator._last_valid_temps.get(area_id)
            if cached is not None:
                live_diag["cached_temp"] = cached[0]
                live_diag["cached_temp_age_s"] = round(time.monotonic() - cached[1])

        # Residual heat state
        if coordinator:
            # Radiators use the learned size and decay time of their afterglow (as the controller)
            radiator = config.get("heating_system_type", "") == HEATING_SYSTEM_RADIATOR
            scale = coordinator._model_manager.get_residual_scale(area_id) if radiator else 1.0
            tau = coordinator._model_manager.get_residual_tau(area_id) if radiator else None
            live_diag["q_residual"] = round(
                coordinator._residual_tracker.get_q_residual(
                    area_id,
                    config.get("heating_system_type", ""),
                    coordinator.previous_delivered_mode(area_id),
                    scale,
                    tau,
                ),
                4,
            )
            if radiator:
                live_diag["residual_scale"] = round(scale, 3)
                live_diag["residual_decay_minutes"] = round(residual_tau("radiator", tau), 1)
            live_diag["q_rebound"] = round(coordinator._rebound_tracker.get_charge(area_id), 4)

        # Schedule entity state
        schedules = config.get("schedules", [])
        if schedules:
            active_idx = live.get("active_schedule_index", -1)
            if 0 <= active_idx < len(schedules):
                sched_eid = schedules[active_idx].get("entity_id", "")
                if sched_eid:
                    ss = hass.states.get(sched_eid)
                    live_diag["schedule_entity"] = sched_eid
                    live_diag["schedule_state"] = ss.state if ss else "not_found"

        room_diag: dict[str, Any] = {
            "config": _with_person_aliases(config, aliases),
            "live": live_diag,
        }

        # Device entity states
        devices = config.get("devices", [])
        if devices:
            room_diag["device_states"] = _build_device_states(hass, devices)

        room_diag["entities"] = _build_entity_states(hass, config)

        # Model info from EKF estimator
        if coordinator:
            mgr = coordinator._model_manager
            if area_id in mgr._estimators:
                room_diag["model"] = _build_model_info(mgr._estimators[area_id])
                room_diag["model_state"] = mgr._estimators[area_id].to_dict()
            cache = getattr(coordinator, "_schedule_blocks_cache", None) or {}
            blocks = {
                s["entity_id"]: _plain(cache[s["entity_id"]])
                for s in config.get("schedules") or []
                if s.get("entity_id") in cache
            }
            if blocks:
                room_diag["schedule_blocks"] = blocks

        # Window manager state
        if coordinator:
            room_diag["window"] = _build_window_state(coordinator, area_id)

        # Cover manager state
        if coordinator:
            cover = _build_cover_state(coordinator, area_id)
            if cover:
                room_diag["cover"] = cover

        if coordinator:
            battery = coordinator._batteries.describe(get_all_entity_ids(devices))
            if battery:
                room_diag["battery"] = battery

        # Heat source orchestration state
        if coordinator and area_id in coordinator._heat_source_states:
            room_diag["heat_source_routing"] = coordinator._heat_source_states[area_id]

        rooms_diag[area_id] = room_diag

    # Outdoor conditions
    outdoor: dict[str, Any] = {
        "temp": coordinator.outdoor_temp if coordinator else None,
        "humidity": coordinator.outdoor_humidity if coordinator else None,
    }
    if coordinator:
        forecast = coordinator._weather_manager._outdoor_forecast
        outdoor["forecast_available"] = bool(forecast)
        outdoor["forecast_points"] = len(forecast) if forecast else 0

    # Recent history (last 2 hours of detail data per room)
    recent_history: dict[str, list] = {}
    if coordinator and coordinator._history_store:
        for area_id in rooms_config:
            try:
                rows = await hass.async_add_executor_job(coordinator._history_store.read_detail, area_id, 7200)
                recent_history[area_id] = [
                    {
                        "ts": row.get("timestamp", ""),
                        "room_temp": row.get("room_temp", ""),
                        "outdoor_temp": row.get("outdoor_temp", ""),
                        "target_temp": row.get("target_temp", ""),
                        "mode": row.get("mode", ""),
                        "predicted_temp": row.get("predicted_temp", ""),
                    }
                    for row in rows[-240:]  # Cap at ~240 points
                ]
            except Exception:  # noqa: BLE001
                recent_history[area_id] = []

    history_48h: dict[str, list] = {}
    if coordinator and coordinator._history_store:
        for area_id in rooms_config:
            try:
                rows = await hass.async_add_executor_job(coordinator._history_store.read_detail, area_id, 48 * 3600)
                history_48h[area_id] = [
                    {field: row.get(field, "") for field in HISTORY_48H_FIELDS} for row in rows[-HISTORY_48H_MAX_ROWS:]
                ]
            except Exception:  # noqa: BLE001
                history_48h[area_id] = []

    # Compressor group state
    compressor: dict[str, Any] = {}
    if coordinator:
        compressor = _build_compressor_state(coordinator)

    # Valve protection state
    valve: dict[str, Any] = {}
    if coordinator:
        valve = _build_valve_state(coordinator)

    return {
        "schema_version": DIAGNOSTICS_SCHEMA_VERSION,
        "integration": {
            "version": VERSION,
            "domain": DOMAIN,
            "ha_version": HA_VERSION,
            "ha_temp_unit": hass.config.units.temperature_unit,
            "unit_system": "us_customary" if hass.config.units.temperature_unit == "°F" else "metric",
            "time_zone": hass.config.time_zone,
            # Whole degrees: enough for the sun position, not a home address (exports are public).
            "latitude": round(hass.config.latitude),
            "longitude": round(hass.config.longitude),
        },
        "settings": {"control_mode": DEFAULT_CONTROL_MODE, **_with_person_aliases(settings, aliases)},
        "rooms": rooms_diag,
        "outdoor": outdoor,
        "recent_history": recent_history,
        "history_48h": history_48h,
        "compressor_groups": compressor,
        "valve_protection": valve,
        "coil_dry_state": (coordinator._coil_dry_manager.get_state() if coordinator is not None else {}),
        # Live AC sensor offsets {entity: {"heat"|"cool"|"idle": [offset K, readings]}}; settings hold the last save
        "ac_head_offsets": (coordinator._head_offsets.get_state() if coordinator is not None else {}),
        # Devices serving several rooms (#276): decision and votes of the last cycle
        "shared_devices": (coordinator.shared_devices_live() if coordinator is not None else []),
        "dampers": coordinator.dampers_diagnostics() if coordinator is not None else {},
        # Setback values devices take {entity: {"heat"|"cool": value, "unit": HA unit}} (#619)
        "setback_limits": setback_limits.get_state(),
        # Proportional AC setpoints refused/taken since the start {entity: {"heat"|"cool": [refused, taken]}} (#624)
        "boost_limits": boost_limits.get_state(),
        "presence": {
            "enabled": settings.get("presence_enabled", False),
            "persons": [aliases[pid] for pid in settings.get("presence_persons") or []],
            "person_states": {
                aliases[pid]: (s.state if (s := hass.states.get(pid)) else "unavailable")
                for pid in settings.get("presence_persons") or []
            },
        },
    }
