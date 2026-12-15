"""Analytics data assembly service for RoomMind."""

from __future__ import annotations

import logging
import math
import time
from typing import Any, cast

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from ..const import (
    CLIMATE_MODE_COOL_ONLY,
    CLIMATE_MODE_HEAT_ONLY,
    DEFAULT_COMFORT_COOL,
    DEFAULT_COMFORT_HEAT,
    DEFAULT_ECO_COOL,
    DEFAULT_ECO_HEAT,
    DEFAULT_OUTDOOR_COOLING_MIN,
    DEFAULT_OUTDOOR_HEATING_MAX,
    HEATING_SYSTEM_RADIATOR,
    MODE_IDLE,
    PRESENCE_OVERRIDE_PAUSE,
    is_override_active,
    is_override_off,
    presence_override_mode,
)
from ..control.mpc_controller import (
    DEFAULT_OUTDOOR_TEMP_FALLBACK,
    check_acs_can_heat,
    get_can_heat_cool,
    is_mpc_active,
)
from ..control.residual_heat import afterglow_rise_k, get_min_run_blocks, residual_tau
from ..control.solar import compute_q_solar_norm
from ..control.thermal_model import LEARNED_VARIANCE_SHARE, OCCUPANCY_STATE, SOLAR_STATE, p_gain_observed
from ..utils.history_store import MODEL_INPUT_FIELDS
from ..utils.price_utils import PriceSignal
from .analytics_stats import compute_period_stats, compute_rhythm, rhythm_window
from .model_backtest import backtest

_LOGGER = logging.getLogger(__name__)

SOLAR_PEAK_STEP_S = 600


def clear_sky_peak_today(latitude: float, longitude: float, now: float) -> float:
    """Highest clear-sky q_solar (GHI/1000) of the local calendar day containing *now*."""
    start = dt_util.start_of_local_day(dt_util.utc_from_timestamp(now)).timestamp()
    return max(
        compute_q_solar_norm(latitude, longitude, start + i * SOLAR_PEAK_STEP_S)
        for i in range(86400 // SOLAR_PEAK_STEP_S)
    )


def _solar_gain_now(coordinator: Any, area_id: str, q_solar_gain: float) -> float:
    """Solar gain now: the room's sun sensor input, else the weather model behind the covers."""
    live = coordinator.rooms.get(area_id, {})
    if live.get("solar_input") is not None:
        return float(q_solar_gain * live["solar_input"])
    return float(q_solar_gain * coordinator._current_q_solar * live.get("shading_factor", 1.0))


def _afterglow_figures(room_config: dict, est: Any, q_heat: float, acs_can_heat: bool) -> dict:
    """What the radiators' stored heat does after a regular run (radiator rooms only).

    ``afterglow_k``: how far a full-power min run lifts the room after the stop, with the
    learned scale and decay time; ``afterglow_minutes``: that decay time;
    ``afterglow_learned``: whether a run has been measured yet (else the profile's guess).
    Not with a heat-capable AC: the room never learns it there (its heat mixes in), the
    tile would say "not measured yet" for good.
    """
    if acs_can_heat or room_config.get("heating_system_type", "") != HEATING_SYSTEM_RADIATOR:
        return {}
    minutes = get_min_run_blocks(HEATING_SYSTEM_RADIATOR) * 5.0
    return {
        "afterglow_k": round(
            afterglow_rise_k(HEATING_SYSTEM_RADIATOR, q_heat, minutes, est.residual_scale, est.residual_tau), 2
        ),
        "afterglow_minutes": round(residual_tau(HEATING_SYSTEM_RADIATOR, est.residual_tau)),
        "afterglow_learned": est.residual_scale_n > 0,
    }


def _observed(est: Any, state: int) -> bool:
    """Whether the estimator has seen this gain in its data, not just its start value."""
    return p_gain_observed(est._P, state)


def _safe_float(value: str) -> float | None:
    """Convert CSV string to float, or None for empty/invalid values."""
    if not value:
        return None
    try:
        return float(value)
    except (ValueError, TypeError):
        return None


def _safe_int(value: str) -> int | None:
    """Convert CSV string to int, or None for empty/invalid values."""
    if not value:
        return None
    try:
        return int(float(value))
    except (ValueError, TypeError):
        return None


def _csv_to_points(rows: list[dict]) -> list[dict]:
    """Convert CSV rows (string values, 'timestamp' key) to typed points ('ts' key)."""
    result = []
    for row in rows:
        ts = _safe_float(row.get("timestamp", ""))
        if ts is None:
            continue
        result.append(
            {
                "ts": ts,
                "room_temp": _safe_float(row.get("room_temp", "")),
                "outdoor_temp": _safe_float(row.get("outdoor_temp", "")),
                "target_temp": _safe_float(row.get("target_temp", "")),
                "mode": row.get("mode", ""),
                "predicted_temp": _safe_float(row.get("predicted_temp", "")),
                "window_open": row.get("window_open", "") in ("True", "true", "1"),
                "heating_power": _safe_float(row.get("heating_power", "")),
                "solar_irradiance": _safe_float(row.get("solar_irradiance", "")),
                "blind_position": _safe_int(row.get("blind_position", "")),
                "cover_reason": row.get("cover_reason", ""),
                "device_setpoint": _safe_float(row.get("device_setpoint", "")),
                "humidity": _safe_float(row.get("humidity", "")),
                "heat_target": _safe_float(row.get("heat_target", "")),
                "cool_target": _safe_float(row.get("cool_target", "")),
                "target_reason": row.get("target_reason", ""),
                "mold_boost": _safe_float(row.get("mold_boost", "")),
                "price": _safe_float(row.get("price", "")),
                "price_level": row.get("price_level", ""),
                "price_shift": _safe_float(row.get("price_shift", "")),
                "heat_starts": _safe_int(row.get("heat_starts", "")),
                "cool_starts": _safe_int(row.get("cool_starts", "")),
                "room_temp_max": _safe_float(row.get("room_temp_max", "")),
                "room_temp_min": _safe_float(row.get("room_temp_min", "")),
                "co2": _safe_float(row.get("co2", "")),
                "pm25": _safe_float(row.get("pm25", "")),
                "pm10": _safe_float(row.get("pm10", "")),
                "humidity_action": row.get("humidity_action", ""),
                "humidify_target": _safe_float(row.get("humidify_target", "")),
                "dehumidify_target": _safe_float(row.get("dehumidify_target", "")),
                "humidifying_power": _safe_float(row.get("humidifying_power", "")),
                "humidify_starts": _safe_int(row.get("humidify_starts", "")),
                "dehumidify_starts": _safe_int(row.get("dehumidify_starts", "")),
                **{f: _safe_float(row.get(f, "")) for f in MODEL_INPUT_FIELDS},
                "flow_temp": _safe_float(row.get("flow_temp", "")),
            }
        )
    return result


def _plant_csv_to_points(rows: list[dict]) -> list[dict]:
    """Convert heat plant CSV rows into typed analytics series points."""
    result = []
    for row in rows:
        ts = _safe_float(row.get("timestamp", ""))
        if ts is None:
            continue
        result.append(
            {
                "ts": ts,
                "state": row.get("state", ""),
                "supply_temp": _safe_float(row.get("supply_temp", "")),
                "target_supply_temp": _safe_float(row.get("target_supply_temp", "")),
                "return_temp": _safe_float(row.get("return_temp", "")),
                "dhw_temp": _safe_float(row.get("dhw_temp", "")),
                "dhw_supply_temp": _safe_float(row.get("dhw_supply_temp", "")),
                "flue_temp": _safe_float(row.get("flue_temp", "")),
                "feeder_temp": _safe_float(row.get("feeder_temp", "")),
                "delta_t": _safe_float(row.get("delta_t", "")),
                "blower_pct": _safe_float(row.get("blower_pct", "")),
                "feeder_duty_pct": _safe_float(row.get("feeder_duty_pct", "")),
                "real_efficiency_pct": _safe_float(row.get("real_efficiency_pct", "")),
                "thermal_kw": _safe_float(row.get("thermal_kw", "")),
                "burn_rate_per_h": _safe_float(row.get("burn_rate_per_h", "")),
                "burn_rate_per_24h": _safe_float(row.get("burn_rate_per_24h", "")),
                "fuel_consumed_today": _safe_float(row.get("fuel_consumed_today", "")),
                "fuel_remaining_kg": _safe_float(row.get("fuel_remaining_kg", "")),
                "cost_today": _safe_float(row.get("cost_today", "")),
                "avg_radiator_temp": _safe_float(row.get("avg_radiator_temp", "")),
                "distribution_temp_drop_k": _safe_float(row.get("distribution_temp_drop_k", "")),
                "distribution_loss_kw": _safe_float(row.get("distribution_loss_kw", "")),
                "distribution_loss_pct": _safe_float(row.get("distribution_loss_pct", "")),
                "ch_pump_active": row.get("ch_pump_active", "") in ("True", "true", "1"),
                "dhw_pump_active": row.get("dhw_pump_active", "") in ("True", "true", "1"),
            }
        )
    return result


async def _compute_target_forecast(
    hass: HomeAssistant,
    room: dict,
    settings: dict,
    mold_prevention_delta: float = 0.0,
    hours: float = 3.0,
    interval_minutes: int = 5,
    schedule_blocks_cache: dict[str, dict] | None = None,
    room_vacant: bool = False,
    price_signal: PriceSignal | None = None,
) -> list[dict]:
    """Compute target temperature forecast for the next N hours.

    Each point contains ``target_temp`` (chart display, mode-aware),
    ``heat_target`` and ``cool_target`` (for MPC simulator).
    """
    from ..utils.presence_utils import is_presence_away
    from ..utils.schedule_utils import (
        at_home_price_shift,
        cap_cool_only_heat,
        get_active_schedule_entity,
        make_preheat_lead_resolver,
        price_shifted,
        read_schedule_blocks,
        resolve_targets_at_time,
    )
    from ..utils.temp_utils import ha_temp_to_celsius

    comfort_heat = room.get("comfort_heat", room.get("comfort_temp", DEFAULT_COMFORT_HEAT))
    comfort_cool = room.get("comfort_cool", DEFAULT_COMFORT_COOL)
    eco_heat = room.get("eco_heat", room.get("eco_temp", DEFAULT_ECO_HEAT))
    eco_cool = room.get("eco_cool", DEFAULT_ECO_COOL)
    override_until = room.get("override_until")
    override_heat = room.get("override_heat")
    override_cool = room.get("override_cool")
    vacation_until = settings.get("vacation_until")
    vacation_temp = settings.get("vacation_temp")
    climate_mode = room.get("climate_mode", "auto")

    presence_away = not room.get("ignore_presence", False) and is_presence_away(hass, room, settings)

    entity_id = get_active_schedule_entity(hass, room)
    schedule_blocks = await read_schedule_blocks(hass, entity_id, cache=schedule_blocks_cache) if entity_id else None

    _hass = hass
    converter = lambda v: ha_temp_to_celsius(_hass, v)  # noqa: E731
    preheat_lead = make_preheat_lead_resolver(schedule_blocks, room)

    # Generate forecast points
    now = time.time()
    end_ts = now + hours * 3600
    result: list[dict] = []
    ts = now
    while ts <= end_ts:
        targets = resolve_targets_at_time(
            ts,
            schedule_blocks,
            override_until,
            override_heat,
            override_cool,
            vacation_until,
            vacation_temp,
            comfort_heat,
            comfort_cool,
            eco_heat,
            eco_cool,
            presence_away=presence_away,
            block_temp_converter=converter,
            presence_away_action=settings.get("presence_away_action", "eco"),
            schedule_off_action=settings.get("schedule_off_action", "eco"),
            presence_clears_override=presence_override_mode(settings) == PRESENCE_OVERRIDE_PAUSE,
            room_vacant=room_vacant,
            away_heat=room.get("away_heat"),
            away_cool=room.get("away_cool"),
            override_off=is_override_off(room),
            shift_at_home=at_home_price_shift(ts, room, settings, price_signal),
        )
        targets, (shift_heat, shift_cool) = price_shifted(
            targets, ts, room, settings, price_signal, presence_away=presence_away, room_vacant=room_vacant
        )
        heat_target = targets.heat
        cool_target = targets.cool

        # Apply mold prevention delta to heat target only
        if heat_target is not None:
            heat_target = round(heat_target + mold_prevention_delta, 1)
        elif mold_prevention_delta > 0:
            heat_target = round(eco_heat + mold_prevention_delta, 1)
        heat_target, cool_target = cap_cool_only_heat(heat_target, cool_target, climate_mode)

        # Chart display: mode-aware single value
        if climate_mode == CLIMATE_MODE_COOL_ONLY:
            target = cool_target
        elif climate_mode == CLIMATE_MODE_HEAT_ONLY:
            target = heat_target
        else:
            # Auto mode: show heat target (primary for chart line)
            target = heat_target

        point = {
            "ts": round(ts, 1),
            "target_temp": target,
            "heat_target": heat_target,
            "cool_target": cool_target,
            # For the prediction's pre-heat deadline, which ignores the price shift
            "price_shift_heat": shift_heat,
            "price_shift_cool": shift_cool,
        }
        if preheat_lead is not None:
            # How far ahead the simulated controller may pre-heat for this target (s, None: unlimited)
            point["preheat_lead"] = preheat_lead(ts)
        result.append(point)
        ts += interval_minutes * 60
    return result


async def build_analytics_data(
    hass: HomeAssistant,
    area_id: str,
    range_key: str,
    store: Any,
    coordinator: Any,
    custom_start: float | None = None,
    custom_end: float | None = None,
) -> dict:
    """Build analytics response data for a room.

    This is the core data assembly extracted from websocket_get_analytics.
    """
    settings = store.get_settings()
    history_store = getattr(coordinator, "_history_store", None)

    # Read history data -- custom timestamps take precedence over range preset
    detail: list = []
    history: list = []
    now = time.time()
    range_start = custom_start if custom_start is not None else now - 43200
    if history_store:
        if custom_start is not None:
            detail = _csv_to_points(
                await hass.async_add_executor_job(history_store.read_detail, area_id, None, custom_start, custom_end)
            )
            history = _csv_to_points(
                await hass.async_add_executor_job(history_store.read_history, area_id, None, custom_start, custom_end)
            )
        else:
            max_age_map = {
                "12h": 43200,
                "24h": 86400,
                "2d": 172800,
                "7d": 604800,
                "14d": 1209600,
                "30d": 2592000,
                "90d": 7776000,
            }
            max_age = max_age_map.get(range_key, 43200)
            range_start = now - max_age
            detail = _csv_to_points(await hass.async_add_executor_job(history_store.read_detail, area_id, max_age))
            history = _csv_to_points(await hass.async_add_executor_job(history_store.read_history, area_id, max_age))

    room_config = store.get_room(area_id) or {}
    climate_mode = room_config.get("climate_mode", "auto")
    stats = compute_period_stats(sorted(history + detail, key=lambda p: p["ts"]), climate_mode)
    # The model's error one hour ahead on this range; the line replaces the stored 3-min prediction
    backtest_figures: dict | None = None
    if coordinator and area_id in coordinator._model_manager._estimators:
        est = coordinator._model_manager._estimators[area_id]
        merged = sorted(history + detail, key=lambda p: p["ts"])
        result = await hass.async_add_executor_job(backtest, merged, est.get_model(), est.k_window)
        backtest_figures = result.figures()
        for point in merged:
            point["predicted_temp"] = result.predicted.get(point["ts"])
    else:
        for point in history + detail:
            point["predicted_temp"] = None
    # Only the figures need the run starts, bucket extremes and model inputs; 90 days of points would carry them
    for point in history + detail:
        del (
            point["heat_starts"],
            point["cool_starts"],
            point["humidify_starts"],
            point["dehumidify_starts"],
            point["room_temp_max"],
            point["room_temp_min"],
        )
        for f in MODEL_INPUT_FIELDS:
            del point[f]

    rhythm: dict | None = None
    if history_store:
        rhythm_days, rhythm_end = rhythm_window(range_start, custom_end if custom_end is not None else now, now)
        rhythm_start = rhythm_end - (rhythm_days + 1) * 86400
        rhythm_rows = await hass.async_add_executor_job(
            history_store.read_history, area_id, None, rhythm_start, rhythm_end
        )
        rhythm_rows += await hass.async_add_executor_job(
            history_store.read_detail, area_id, None, rhythm_start, rhythm_end
        )
        rhythm = compute_rhythm(
            sorted(_csv_to_points(rhythm_rows), key=lambda p: p["ts"]), climate_mode, rhythm_end, rhythm_days
        )

    # Model info (only if estimator exists -- avoid auto-creating for unknown rooms)
    model_info: dict = {}
    humidity_model_info: dict = {}
    mpc_active = False
    # The controller's path, which the prediction follows; differs from mpc_active only when
    # the outdoor limits close both sides (see is_mpc_active)
    mpc_runs = False
    if coordinator:
        mgr = coordinator._model_manager
        if area_id in mgr._estimators:
            est = mgr._estimators[area_id]
            rc = est.get_model()
            pred_std_idle = est.prediction_std(0.0, 20.0, 15.0, 5.0)
            pred_std_heat = est.prediction_std(rc.Q_heat, 20.0, 10.0, 5.0)
            has_ext_sensor = bool(room_config.get("temperature_sensor"))
            if has_ext_sensor:
                acs_heat = check_acs_can_heat(
                    hass,
                    room_config,
                    outdoor_heating_max=settings.get("outdoor_heating_max", DEFAULT_OUTDOOR_HEATING_MAX),
                )
                can_heat, can_cool = get_can_heat_cool(
                    room_config,
                    coordinator.outdoor_temp_effective,
                    settings.get("outdoor_cooling_min", DEFAULT_OUTDOOR_COOLING_MIN),
                    settings.get("outdoor_heating_max", DEFAULT_OUTDOOR_HEATING_MAX),
                    acs_can_heat=acs_heat,
                    override_active=is_override_active(room_config),
                )
                T_out = (
                    coordinator.outdoor_temp_effective
                    if coordinator.outdoor_temp_effective is not None
                    else DEFAULT_OUTDOOR_TEMP_FALLBACK
                )
                mpc_runs = is_mpc_active(mgr, area_id, can_heat, can_cool, 20.0, T_out, settings=settings)
                mpc_active = mpc_runs and (
                    can_heat
                    or can_cool
                    or is_mpc_active(
                        mgr,
                        area_id,
                        can_heat,
                        can_cool,
                        20.0,
                        T_out,
                        settings=settings,
                        room_sides=get_can_heat_cool(room_config, acs_can_heat=acs_heat),
                    )
                )
            # EKF uncertainty: sqrt(P[0][0]) as proxy for sigma_e
            sigma_proxy = math.sqrt(max(est._P[0][0], 0.0))
            has_occupancy_sensors = len(room_config.get("occupancy_sensors", [])) > 0
            model_info = {
                "confidence": est.confidence,
                "daily_history": [
                    {
                        "date": e[0],
                        "confidence": e[1],
                        "mpc_active": e[3],
                        "error": e[4],
                        "error_steps": e[5],
                    }
                    for e in est.confidence_history
                ],
                "model": rc.to_dict(),
                "n_samples": est._n_updates,
                "n_observations": est._n_updates,
                "last_update_at": est._last_update_at,
                "n_heating": est._n_heating,
                "n_cooling": est._n_cooling,
                "applicable_modes": sorted(est._applicable_modes),
                "mpc_active": mpc_active,
                "sigma_e": round(sigma_proxy, 4),
                "prediction_std_idle": round(pred_std_idle, 4),
                "prediction_std_heating": round(pred_std_heat, 4),
                "has_occupancy_sensors": has_occupancy_sensors,
                "solar_learned": _observed(est, SOLAR_STATE),
                "occupancy_learned": _observed(est, OCCUPANCY_STATE),
                # Q_solar is the gain at full sun (1000 W/m²); these are what it means now and today
                "solar_gain_now": round(_solar_gain_now(coordinator, area_id, rc.Q_solar), 3),
                "solar_gain_today_max": round(
                    rc.Q_solar * clear_sky_peak_today(hass.config.latitude, hass.config.longitude, time.time()),
                    3,
                ),
                **_afterglow_figures(
                    room_config,
                    est,
                    rc.Q_heat,
                    check_acs_can_heat(
                        hass,
                        room_config,
                        outdoor_heating_max=settings.get("outdoor_heating_max", DEFAULT_OUTDOOR_HEATING_MAX),
                    ),
                ),
                "backtest": backtest_figures,
            }
        h_mgr = getattr(coordinator, "_humidity_model_manager", None)
        if h_mgr and area_id in h_mgr._estimators:
            from ..control.humidity_model import HumidityEKF, equivalent_indoor_rh

            h_est = h_mgr._estimators[area_id]
            h_rc = h_est.get_model()
            live = coordinator.rooms.get(area_id, {})
            h_pred_idle = h_est.prediction_std(0.0, 50.0, 40.0, 5.0)
            h_pred_hum = h_est.prediction_std(h_rc.Q_humidify, 40.0, 30.0, 5.0)
            h_pred_dehum = h_est.prediction_std(-h_rc.Q_dehumidify, 65.0, 55.0, 5.0)
            has_occ = len(room_config.get("occupancy_sensors", [])) > 0
            h_occ_learned = (
                len(h_est._P) > 4 and h_est._P[4][4] < LEARNED_VARIANCE_SHARE * HumidityEKF._p_init_diag()[4]
            )
            h_day_err, h_day_n = h_est._day_error()
            outdoor_eq = equivalent_indoor_rh(
                live.get("current_temp"),
                coordinator.outdoor_temp_effective,
                getattr(coordinator, "outdoor_humidity", None),
            )
            humidity_model_info = {
                "confidence": h_est.confidence,
                "model": h_rc.to_dict(),
                "n_samples": h_est._n_updates,
                "n_observations": h_est._n_updates,
                "n_idle": h_est._n_idle,
                "n_humidifying": h_est._n_humidifying,
                "n_dehumidifying": h_est._n_dehumidifying,
                "last_update_at": h_est._last_update_at,
                "applicable_modes": sorted(h_est._applicable_modes),
                "mpc_active": bool(live.get("humidity_mpc_active", False)),
                "prediction_std_idle": round(h_pred_idle, 2),
                "prediction_std_humidify": round(h_pred_hum, 2),
                "prediction_std_dehumidify": round(h_pred_dehum, 2),
                "has_occupancy_sensors": has_occ,
                "occupancy_learned": h_occ_learned,
                "current_humidity": live.get("current_humidity"),
                "outdoor_humidity": getattr(coordinator, "outdoor_humidity", None),
                "outdoor_humidity_eq": round(outdoor_eq, 1),
                "day_error_mae": h_day_err,
                "day_error_steps": h_day_n,
            }

    # Build merged forecast: same format as history points, on a shared 5-min grid
    mold_delta = 0.0
    room_vacant = False
    if coordinator:
        live = coordinator.rooms.get(area_id, {})
        mold_delta = live.get("mold_prevention_delta", 0.0)
        room_vacant = bool(live.get("occupancy_vacant", False))
    try:
        target_forecast = await _compute_target_forecast(
            hass,
            room_config,
            settings,
            mold_prevention_delta=mold_delta,
            schedule_blocks_cache=getattr(coordinator, "_schedule_blocks_cache", None),
            room_vacant=room_vacant,
            price_signal=coordinator.price_signal if coordinator else None,
        )
    except Exception:  # noqa: BLE001
        _LOGGER.debug("Target forecast computation failed for '%s'", area_id)
        target_forecast = []

    # Forward-simulate temperature prediction for the forecast period.
    from ..control.analytics_simulator import (
        build_forecast_outdoor_series,
        build_forecast_solar_series,
        simulate_prediction,
    )

    pred_temps: list[float | None] = list()
    prediction_enabled = settings.get("prediction_enabled", True)
    if prediction_enabled and target_forecast and coordinator:
        mgr = coordinator._model_manager
        if area_id in mgr._estimators:
            model = mgr.get_model(area_id)
            est = mgr._estimators[area_id]
            all_points = detail if detail else history
            current_t: float | None = None
            for p in reversed(all_points):
                if p.get("room_temp") is not None:
                    current_t = p["room_temp"]
                    break
            if current_t is not None:
                outdoor_series = build_forecast_outdoor_series(
                    coordinator._weather_manager._outdoor_forecast,
                    coordinator.outdoor_temp_effective,
                    len(target_forecast),
                )
                # Shading factor from current cover positions
                live = coordinator.rooms.get(area_id, {})
                _shading = 1.0
                if live.get("blind_position") is not None:
                    from ..managers.cover_manager import compute_shading_factor

                    _shading = compute_shading_factor([live["blind_position"]])
                solar_series = build_forecast_solar_series(
                    hass.config.latitude,
                    hass.config.longitude,
                    coordinator._weather_manager._outdoor_forecast,
                    len(target_forecast),
                    shading_factor=_shading,
                    room_solar=coordinator.room_solar(area_id),
                )
                # Residual heat state for analytics simulation
                system_type = room_config.get("heating_system_type", "")
                # The learned residual heat applies to radiator rooms only
                sim_scale = est.residual_scale if system_type == HEATING_SYSTEM_RADIATOR else 1.0
                # Learned afterglow decay time (radiators); None uses the profile's
                sim_tau = est.residual_tau if system_type == HEATING_SYSTEM_RADIATOR else None
                sim_q_residual = 0.0
                sim_heat_dur = 0.0
                # Power of the run in progress or the last one (the prediction weighs its afterglow)
                sim_last_pf = coordinator._residual_tracker._off_power.get(area_id, 1.0)
                if system_type and area_id in getattr(coordinator._residual_tracker, "_off_since", {}):
                    import time as _time

                    off_since = coordinator._residual_tracker._off_since[area_id]
                    elapsed = (_time.time() - off_since) / 60.0
                    sim_heat_dur = (off_since - coordinator._residual_tracker._on_since.get(area_id, off_since)) / 60.0
                    from ..control.residual_heat import compute_residual_heat

                    sim_q_residual = compute_residual_heat(
                        elapsed, system_type, sim_last_pf, sim_heat_dur, sim_scale, sim_tau
                    )

                sim_q_occupancy = 0.0
                for occ_eid in room_config.get("occupancy_sensors", []):
                    occ_state = hass.states.get(occ_eid)
                    if occ_state and occ_state.state == "on":
                        sim_q_occupancy = 1.0
                        break

                # Seed the run in progress: without it the prediction starts idle, and a
                # room inside the start hysteresis predicts a stop RoomMind never makes.
                sim_prev_mode = coordinator._previous_modes.get(area_id, MODE_IDLE)
                mode_on_since = coordinator._mode_on_since.get(area_id)
                sim_mode_elapsed = (time.time() - mode_on_since) / 60.0 if mode_on_since is not None else None

                pred_temps = cast(
                    list[float | None],
                    simulate_prediction(
                        model=model,
                        estimator=est,
                        target_forecast=target_forecast,
                        outdoor_series=outdoor_series,
                        current_temp=current_t,
                        window_open=coordinator._window_manager._paused.get(area_id, False),
                        mpc_active=mpc_runs,
                        room_config=room_config,
                        settings=settings,
                        all_points=all_points,
                        solar_series=solar_series,
                        acs_can_heat=check_acs_can_heat(
                            hass,
                            room_config,
                            outdoor_heating_max=settings.get("outdoor_heating_max", DEFAULT_OUTDOOR_HEATING_MAX),
                        ),
                        q_residual=sim_q_residual,
                        heating_system_type=system_type,
                        heating_duration_minutes=sim_heat_dur,
                        last_power_fraction=sim_last_pf,
                        residual_scale=sim_scale,
                        residual_tau=sim_tau,
                        q_occupancy=sim_q_occupancy,
                        q_rebound=coordinator._rebound_tracker.get_charge(area_id),
                        previous_mode=sim_prev_mode,
                        mode_elapsed_minutes=sim_mode_elapsed,
                        # AC heating alone in an orchestrated UFH room runs on AC rules
                        run_system=("" if coordinator._heat_source_states.get(area_id) == "secondary" else system_type),
                        outdoor_known=(
                            coordinator.outdoor_temp_effective is not None
                            or bool(coordinator._weather_manager._outdoor_forecast)
                        ),
                    ),
                )

    # Merge into unified forecast points on shared 5-min grid
    forecast: list[dict] = []
    grid = 300  # 5 minutes
    for i, tf in enumerate(target_forecast):
        snapped = round(tf["ts"] / grid) * grid
        forecast.append(
            {
                "ts": snapped,
                "room_temp": None,
                "outdoor_temp": None,
                "target_temp": tf["target_temp"],
                "heat_target": tf["heat_target"],
                "cool_target": tf["cool_target"],
                "mode": "forecast",
                "predicted_temp": pred_temps[i] if i < len(pred_temps) else None,
                "window_open": False,
                "device_setpoint": None,
            }
        )

    res_data = {
        "detail": detail,
        "history": history,
        "model": model_info,
        "forecast": forecast,
        "stats": stats,
        "rhythm": rhythm,
        "price_unit": _price_unit(hass, settings),
    }
    if humidity_model_info:
        res_data["humidity_model"] = humidity_model_info

    return res_data


async def build_heat_plants_analytics_data(
    hass: HomeAssistant,
    range_key: str,
    store: Any,
    coordinator: Any,
    custom_start: float | None = None,
    custom_end: float | None = None,
) -> dict:
    """Build dedicated analytics response data for all configured boilers & heat sources."""
    settings = store.get_settings() if store else {}
    configured_plants = settings.get("heat_plants") if isinstance(settings, dict) else []
    if not isinstance(configured_plants, list):
        configured_plants = []

    plants_live = getattr(coordinator, "heat_plants_live", {}) if coordinator else {}
    history_store = getattr(coordinator, "_history_store", None) if coordinator else None
    now = time.time()
    max_age_map = {
        "12h": 43200,
        "24h": 86400,
        "2d": 172800,
        "7d": 604800,
        "14d": 1209600,
        "30d": 2592000,
        "90d": 7776000,
    }
    max_age = max_age_map.get(range_key, 86400)
    plants_history: dict[str, list[dict]] = {}

    if history_store and hasattr(history_store, "read_plant_detail"):
        for p_cfg in configured_plants:
            if not isinstance(p_cfg, dict) or not p_cfg.get("id"):
                continue
            pid = str(p_cfg["id"])
            try:
                if custom_start is not None:
                    p_detail = _plant_csv_to_points(
                        await hass.async_add_executor_job(
                            history_store.read_plant_detail, pid, None, custom_start, custom_end
                        )
                    )
                    p_hist = _plant_csv_to_points(
                        await hass.async_add_executor_job(
                            history_store.read_plant_history, pid, None, custom_start, custom_end
                        )
                    )
                else:
                    p_detail = _plant_csv_to_points(
                        await hass.async_add_executor_job(history_store.read_plant_detail, pid, max_age)
                    )
                    p_hist = _plant_csv_to_points(
                        await hass.async_add_executor_job(history_store.read_plant_history, pid, max_age)
                    )
                plants_history[pid] = sorted(p_hist + p_detail, key=lambda pt: pt["ts"])
            except Exception:  # noqa: BLE001
                plants_history[pid] = []

    return {
        "heat_plants": configured_plants,
        "heat_plants_live": plants_live if isinstance(plants_live, dict) else {},
        "heat_plants_history": plants_history,
        "outdoor_temp": getattr(coordinator, "outdoor_temp_effective", None) if coordinator else None,
        "server_time": now,
    }


def _price_unit(hass: HomeAssistant, settings: dict) -> str:
    """Unit of the price source (ct/kWh, EUR/kWh, ...), empty for a switch or none."""
    entity_id = settings.get("price_entity") or ""
    state = hass.states.get(entity_id) if entity_id else None
    return str(state.attributes.get("unit_of_measurement") or "") if state else ""
