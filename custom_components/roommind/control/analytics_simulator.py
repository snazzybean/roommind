"""Analytics temperature prediction simulator for RoomMind."""

from __future__ import annotations

import time
from functools import partial
from typing import TYPE_CHECKING, Any, cast

from ..const import (
    APPROACH_RATE_MIN,
    BANGBANG_COOL_HYSTERESIS,
    BANGBANG_HEAT_HYSTERESIS,
    DEFAULT_COMFORT_WEIGHT,
    DEFAULT_OUTDOOR_COOLING_MIN,
    DEFAULT_OUTDOOR_HEATING_MAX,
    HEATING_SYSTEM_RADIATOR,
    MODE_COOLING,
    MODE_HEATING,
    MODE_IDLE,
    is_override_active,
)
from ..managers.heat_source_orchestrator import evaluate_heat_sources
from ..utils.device_utils import get_ac_eids, get_trv_eids
from .mpc_controller import (
    HARD_OVERSHOOT_CEILING,
    PLAN_DT_MINUTES,
    SAFETY_GUARD_MIN_BLOCKS,
    compute_horizon_blocks,
    decide_mpc_action,
    fill_missing_targets,
    gentle_power,
    get_can_heat_cool,
    heat_start_hysteresis,
    is_mpc_enabled,
    is_slow_heat,
    is_valve_modulating,
    outdoor_gate_limits,
    valve_demand,
)
from .mpc_optimizer import (
    MPCOptimizer,
    preheat_lead_blocks,
    preheat_max_blocks,
    slow_start_penalty,
    visible_heat_cool,
)
from .residual_heat import (
    ac_heat_min_run_blocks,
    advance_rebound,
    build_residual_series,
    compute_residual_heat,
    get_min_run_blocks,
    heat_min_run_blocks,
    mean_rebound,
)
from .thermal_model import RCModel, ThermalEKF

if TYPE_CHECKING:
    from ..managers.solar_sensor_manager import RoomSolar


def _sim_heat_sources(
    room_config: dict,
    mode: str,
    power_fraction: float,
    T: float,
    target: float | None,
    T_out: float | None,
    previous: str,
    hass: Any | None,
    price_level: str | None,
) -> str | None:
    """Which source the orchestrator would pick this step; None when not orchestrated."""
    if hass is None or not room_config.get("heat_source_orchestration"):
        return None
    if mode != MODE_HEATING:
        return None
    plan = evaluate_heat_sources(
        room_config=room_config,
        mode=mode,
        power_fraction=power_fraction,
        current_temp=T,
        target_temp=target,
        outdoor_temp=T_out,
        previous_active_sources=previous or "none",
        hass=hass,
        price_level=price_level,
    )
    return plan.active_sources if plan else None


def _append_step(
    step_meta: list[dict] | None,
    temp: float,
    mode: str,
    sources: str | None,
    contrib: dict[str, float] | None = None,
    heating_power: float | None = None,
) -> None:
    if step_meta is not None:
        step_meta.append(
            {
                "temp": temp,
                "mode": mode,
                "active_heat_sources": sources,
                "pred_contrib": contrib,
                "heating_power": heating_power,
            }
        )


def _rate_per_hour(t0: float, t1: float, dt_minutes: float) -> float:
    """Temperature change rate in °C/h over a step."""
    if dt_minutes <= 0:
        return 0.0
    return (t1 - t0) * (60.0 / dt_minutes)


def compute_step_contributions(
    model: RCModel,
    *,
    t_room: float,
    t_outdoor: float,
    q_active: float,
    dt_minutes: float,
    q_solar: float = 0.0,
    q_residual: float = 0.0,
    q_occupancy: float = 0.0,
    window_k: float | None = None,
) -> dict[str, float]:
    """Decompose one prediction step into °C/h factor contributions for the tooltip.

    Incremental ``RCModel.predict`` / ``predict_window_open`` probes so outdoor
    exchange, solar, occupancy, residual heat and HVAC sum to the step rate.
    """
    if window_k is not None:
        t_env = model.predict_window_open(t_room, t_outdoor, window_k, dt_minutes)
        return {"envelope": round(_rate_per_hour(t_room, t_env, dt_minutes), 3)}

    t_env = model.predict(t_room, t_outdoor, 0.0, dt_minutes)
    envelope = _rate_per_hour(t_room, t_env, dt_minutes)

    t_solar = model.predict(t_room, t_outdoor, 0.0, dt_minutes, q_solar=q_solar)
    solar = _rate_per_hour(t_env, t_solar, dt_minutes)

    t_occ = model.predict(t_room, t_outdoor, 0.0, dt_minutes, q_solar=q_solar, q_occupancy=q_occupancy)
    occupancy = _rate_per_hour(t_solar, t_occ, dt_minutes)

    q_res = q_residual if q_active == 0.0 and q_residual > 0 else 0.0
    t_res = model.predict(
        t_room,
        t_outdoor,
        0.0,
        dt_minutes,
        q_solar=q_solar,
        q_occupancy=q_occupancy,
        q_residual=q_res,
    )
    residual = _rate_per_hour(t_occ, t_res, dt_minutes) if q_res > 0 else 0.0
    t_before_hvac = t_res if q_res > 0 else t_occ

    t_final = model.predict(
        t_room,
        t_outdoor,
        q_active,
        dt_minutes,
        q_solar=q_solar,
        q_occupancy=q_occupancy,
        q_residual=q_res if q_active == 0.0 else 0.0,
    )
    hvac = _rate_per_hour(t_before_hvac, t_final, dt_minutes)

    out: dict[str, float] = {"envelope": round(envelope, 3)}
    if q_active > 0:
        out["hvac_heat"] = round(hvac, 3)
    elif q_active < 0:
        out["hvac_cool"] = round(hvac, 3)
    if abs(solar) >= 1e-4:
        out["solar"] = round(solar, 3)
    if abs(occupancy) >= 1e-4:
        out["occupancy"] = round(occupancy, 3)
    if abs(residual) >= 1e-4:
        out["residual"] = round(residual, 3)
    return out


def _relabel_heating_contrib(contrib: dict[str, float], sources: str | None) -> dict[str, float]:
    """Split ``hvac_heat`` into radiators vs AC for the forecast tooltip."""
    hvac = contrib.get("hvac_heat")
    if hvac is None or not sources or sources in ("none", "primary"):
        return contrib
    out = dict(contrib)
    del out["hvac_heat"]
    if sources == "secondary":
        out["hvac_heat_ac"] = hvac
    elif sources == "both":
        # Equal split for the tooltip when both run (exact PF share is not on the plan here)
        out["hvac_heat"] = round(hvac * 0.5, 3)
        out["hvac_heat_ac"] = round(hvac * 0.5, 3)
    else:
        out["hvac_heat"] = hvac
    return out


def build_forecast_outdoor_series(
    forecast: list[dict] | None,
    current_outdoor: float | None,
    n_blocks: int,
) -> list[float]:
    """Build outdoor temperature series for analytics prediction.

    Block 0 uses ``current_outdoor`` (real-time sensor reading). Subsequent
    blocks expand each hourly forecast entry to ``60 // PLAN_DT_MINUTES`` blocks.
    Padded with the last forecast value when the horizon exceeds the forecast.
    Without a reading (None) block 0 keeps the forecast and only gaps get the
    placeholder, as in ``MPCController._build_outdoor_series``.
    """
    from .mpc_controller import DEFAULT_OUTDOOR_TEMP_FALLBACK, PLAN_DT_MINUTES

    fallback = current_outdoor if current_outdoor is not None else DEFAULT_OUTDOOR_TEMP_FALLBACK
    if not forecast:
        return [fallback] * n_blocks

    blocks_per_hour = 60 // PLAN_DT_MINUTES

    series: list[float] = []
    for f in forecast:
        temp = f.get("temperature", fallback)
        series.extend([temp] * blocks_per_hour)
        if len(series) >= n_blocks:
            break

    if current_outdoor is not None:
        series[0] = current_outdoor

    while len(series) < n_blocks:
        series.append(series[-1])

    return series[:n_blocks]


def build_forecast_solar_series(
    latitude: float,
    longitude: float,
    forecast: list[dict],
    n_blocks: int,
    shading_factor: float = 1.0,
    room_solar: RoomSolar | None = None,
) -> list[float] | None:
    """Build solar series for analytics prediction from forecast cloud coverage.

    Expands hourly ``cloud_coverage`` entries to ``60 // PLAN_DT_MINUTES`` blocks
    before passing to the solar module, matching the MPC controller's solar
    series construction. Returns None if latitude/longitude are not available.
    """
    if latitude == 0.0 and longitude == 0.0:
        return None
    from .mpc_controller import PLAN_DT_MINUTES
    from .solar import build_solar_series

    cloud_series: list[float | None] | None = None
    if forecast:
        blocks_per_hour = 60 // PLAN_DT_MINUTES
        expanded: list[float | None] = []
        for f in forecast:
            cc = f.get("cloud_coverage")
            expanded.extend([cc] * blocks_per_hour)
        cloud_series = expanded[:n_blocks]
        while len(cloud_series) < n_blocks:
            cloud_series.append(cloud_series[-1] if cloud_series else None)

    series = build_solar_series(latitude, longitude, n_blocks, 5.0, cloud_series=cloud_series)
    if room_solar is not None:
        # The room's sun sensor: same profile as the controller's forecast
        series = room_solar.scale(series, time.time(), 5.0)
    if series is not None and shading_factor != 1.0:
        series = [s * shading_factor for s in series]
    return series


def compute_observed_idle_rate(
    all_points: list[dict],
) -> float | None:
    """Compute observed idle cooling/heating rate from recent history.

    Returns the rate in degC per 5 minutes, or None if insufficient data.
    Used to cap the bang-bang fallback simulation so it doesn't predict
    faster change than what we actually observe.
    """
    if not all_points:
        return None
    now_ts = time.time()
    idle_pts: list[tuple[float, float]] = []
    for p in reversed(all_points):
        if now_ts - p["ts"] > 3600:
            break
        mode_str = p.get("mode") or ""
        rt = p.get("room_temp")
        if rt is not None and mode_str in ("", "idle"):
            idle_pts.append((p["ts"], rt))
    if len(idle_pts) < 2:
        return None
    idle_pts.sort(key=lambda x: x[0])
    dt_sec = idle_pts[-1][0] - idle_pts[0][0]
    if dt_sec <= 60:
        return None
    rate_per_sec = (idle_pts[-1][1] - idle_pts[0][1]) / dt_sec
    return rate_per_sec * 300  # per 5 min


def simulate_prediction(
    *,
    model: RCModel,
    estimator: ThermalEKF,
    target_forecast: list[dict],
    outdoor_series: list[float],
    current_temp: float,
    window_open: bool,
    mpc_active: bool,
    room_config: dict,
    settings: dict,
    all_points: list[dict],
    solar_series: list[float] | None = None,
    acs_can_heat: bool = False,
    q_residual: float = 0.0,
    heating_system_type: str = "",
    heating_duration_minutes: float = 0.0,
    last_power_fraction: float = 1.0,
    residual_scale: float = 1.0,
    residual_tau: float | None = None,
    q_occupancy: float = 0.0,
    previous_mode: str = MODE_IDLE,
    mode_elapsed_minutes: float | None = None,
    q_rebound: float | None = None,
    run_system: str | None = None,
    outdoor_known: bool = True,
    hass: Any | None = None,
    previous_active_sources: str | None = None,
    price_level: str | None = None,
    step_meta: list[dict] | None = None,
) -> list[float]:
    """Simulate temperature prediction for the analytics chart.

    Dispatches to the appropriate simulation strategy:
    - Window open: pure heat exchange via window
    - MPC active: rolling-horizon optimizer simulation
    - Fallback: bang-bang with hysteresis
    """
    # Run rules follow the system actually heating (AC alone in a UFH room, as in the controller)
    rules = heating_system_type if run_system is None else run_system
    if window_open:
        return _simulate_window_open(
            model, estimator, target_forecast, outdoor_series, current_temp, step_meta=step_meta
        )

    if mpc_active:
        return _simulate_mpc(
            model,
            target_forecast,
            outdoor_series,
            current_temp,
            room_config,
            settings,
            solar_series=solar_series,
            acs_can_heat=acs_can_heat,
            q_residual=q_residual,
            heating_system_type=heating_system_type,
            heating_duration_minutes=heating_duration_minutes,
            last_power_fraction=last_power_fraction,
            residual_scale=residual_scale,
            residual_tau=residual_tau,
            q_occupancy=q_occupancy,
            previous_mode=previous_mode,
            mode_elapsed_minutes=mode_elapsed_minutes,
            q_rebound=q_rebound,
            run_system=rules,
            outdoor_known=outdoor_known,
            hass=hass,
            previous_active_sources=previous_active_sources,
            price_level=price_level,
            step_meta=step_meta,
        )

    return _simulate_bangbang(
        model,
        target_forecast,
        outdoor_series,
        current_temp,
        room_config,
        all_points,
        solar_series=solar_series,
        acs_can_heat=acs_can_heat,
        q_residual=q_residual,
        heating_system_type=heating_system_type,
        heating_duration_minutes=heating_duration_minutes,
        last_power_fraction=last_power_fraction,
        residual_scale=residual_scale,
        residual_tau=residual_tau,
        q_occupancy=q_occupancy,
        previous_mode=previous_mode,
        mode_elapsed_minutes=mode_elapsed_minutes,
        q_rebound=q_rebound,
        run_system=rules,
        capped=is_mpc_enabled(settings) and not is_slow_heat(get_min_run_blocks(rules, PLAN_DT_MINUTES)),
        compressor_groups=settings.get("compressor_groups", []),
        hass=hass,
        previous_active_sources=previous_active_sources,
        price_level=price_level,
        step_meta=step_meta,
    )


def _group_heat_min_run(room_config: dict, groups: list[dict], rules: str, heating_system_type: str) -> int | None:
    """Heating min run the room's compressor groups set (None: the usual rule), as the controller's."""
    return ac_heat_min_run_blocks(
        room_config.get("devices", []),
        groups,
        run_system=rules,
        room_system=heating_system_type,
        dt_minutes=PLAN_DT_MINUTES,
    )


def _simulate_window_open(
    model: RCModel,
    estimator: ThermalEKF,
    target_forecast: list[dict],
    outdoor_series: list[float],
    current_temp: float,
    *,
    step_meta: list[dict] | None = None,
) -> list[float]:
    """Simulate with window open — HVAC paused, pure heat exchange."""
    k_win = estimator.k_window
    T = current_temp
    pred_temps: list[float] = []
    for i, _tf in enumerate(target_forecast):
        contrib = None
        if step_meta is not None:
            contrib = compute_step_contributions(
                model,
                t_room=T,
                t_outdoor=outdoor_series[i],
                q_active=0.0,
                dt_minutes=5.0,
                window_k=k_win,
            )
        T = model.predict_window_open(T, outdoor_series[i], k_win, 5.0)
        T = max(5.0, min(40.0, T))
        pred_temps.append(round(T, 2))
        _append_step(step_meta, round(T, 2), MODE_IDLE, None, contrib)
    return pred_temps


def _idle_drift(
    model: RCModel,
    T: float,
    T_out: float,
    q_solar: float,
    q_residual: float,
    q_occupancy: float,
    charge: float | None,
    minutes: float,
) -> float:
    return model.predict(
        T,
        T_out,
        0.0,
        minutes,
        q_solar=q_solar,
        q_residual=q_residual,
        q_occupancy=q_occupancy,
        q_rebound=None if charge is None else mean_rebound(charge, 0.0, minutes),
    )


def _continuation_power(
    optimizer: MPCOptimizer,
    T: float,
    T_out: float,
    q_solar: float,
    q_residual: float,
    q_occupancy: float,
    charge: float | None,
    mode: str,
    target: float,
) -> float:
    return gentle_power(
        optimizer,
        mode,
        T,
        T_out,
        target,
        q_solar=q_solar,
        q_residual=q_residual,
        q_occupancy=q_occupancy,
        rebound_charge=charge,
    )


def _schedule_series(window: list[dict], T: float) -> tuple[list[float], list[float]] | None:
    """Heat and cool targets of the window without the price shift, None when nothing is shifted.

    Same series the controller hands the pre-heat and pre-cool deadlines (``schedule_target_resolver``).
    """
    if not any(tf.get("price_shift_heat") or tf.get("price_shift_cool") for tf in window):
        return None

    def unshifted(value: float | None, shift: float | None) -> float | None:
        # Rounded: the forecast's targets are, and float noise would read as a schedule rise
        return round(value - (shift or 0.0), 3) if value is not None else None

    filled = [
        fill_missing_targets(
            unshifted(tf.get("heat_target", tf["target_temp"]), tf.get("price_shift_heat")),
            unshifted(tf.get("cool_target", tf["target_temp"]), tf.get("price_shift_cool")),
            T,
        )
        for tf in window
    ]
    return [h for h, _ in filled], [c for _, c in filled]


def _simulate_mpc(
    model: RCModel,
    target_forecast: list[dict],
    outdoor_series: list[float],
    current_temp: float,
    room_config: dict,
    settings: dict,
    *,
    solar_series: list[float] | None = None,
    acs_can_heat: bool = False,
    q_residual: float = 0.0,
    heating_system_type: str = "",
    heating_duration_minutes: float = 0.0,
    last_power_fraction: float = 1.0,
    residual_scale: float = 1.0,
    residual_tau: float | None = None,
    q_occupancy: float = 0.0,
    previous_mode: str = MODE_IDLE,
    mode_elapsed_minutes: float | None = None,
    q_rebound: float | None = None,
    run_system: str | None = None,
    outdoor_known: bool = True,
    hass: Any | None = None,
    previous_active_sources: str | None = None,
    price_level: str | None = None,
    step_meta: list[dict] | None = None,
) -> list[float]:
    """Rolling-horizon MPC simulation matching the real controller.

    Every 5-min step runs the optimizer over the controller's horizon and then the
    controller's own rules (``decide_mpc_action``: hard ceiling, guard, start
    hysteresis, min-run continuation at gentle power, drift pre-heat only for slow
    heat). ``previous_mode``/``mode_elapsed_minutes`` seed the run in progress, so a
    room inside the hysteresis band keeps heating like the real one. ``outdoor_known=False``
    (no reading, no forecast): the series is the placeholder and gates nothing, as in the controller.
    """
    ocm, ohm = outdoor_gate_limits(
        outdoor_known,
        settings.get("outdoor_cooling_min", DEFAULT_OUTDOOR_COOLING_MIN),
        settings.get("outdoor_heating_max", DEFAULT_OUTDOOR_HEATING_MAX),
    )
    override_active = is_override_active(room_config)
    cw = settings.get("comfort_weight", 70)
    w_comfort = max(1.0, cw / 10.0)
    w_energy = max(1.0, (100 - cw) / 10.0)
    approach_rate = min(1.0, APPROACH_RATE_MIN + (1.0 - APPROACH_RATE_MIN) * cw / DEFAULT_COMFORT_WEIGHT)
    valve_modulating = is_valve_modulating(
        room_config.get("devices", []), acs_can_heat, bool(room_config.get("temperature_sensor"))
    )

    rules = heating_system_type if run_system is None else run_system
    heat_group_run = _group_heat_min_run(room_config, settings.get("compressor_groups", []), rules, heating_system_type)
    min_run = (
        heat_min_run_blocks(
            rules,
            PLAN_DT_MINUTES,
            q_heat=model.Q_heat,
            scale=residual_scale,
            tau_minutes=residual_tau,
            fast_heater=acs_can_heat,
        )
        if heat_group_run is None
        else heat_group_run
    )
    cool_min_run = get_min_run_blocks("", PLAN_DT_MINUTES)
    slow_heat = is_slow_heat(min_run)
    start_penalty = slow_start_penalty(min_run, PLAN_DT_MINUTES)
    has_trvs = bool(get_trv_eids(room_config.get("devices", [])))
    heat_hysteresis = heat_start_hysteresis(acs_can_heat, has_trvs)
    block_seconds = PLAN_DT_MINUTES * 60

    T = current_temp
    prev_action = previous_mode
    # Seconds the current run has been on at the start of the step (None = idle)
    run_seconds: float | None = (
        mode_elapsed_minutes * 60 if previous_mode != MODE_IDLE and mode_elapsed_minutes is not None else None
    )
    # Track residual heat through simulated mode transitions; a run in progress
    # counts, so stopping it at once leaves its afterglow like in the controller
    sim_residual_elapsed = 0.0  # minutes since simulated heating stopped
    # (radiators only, as in the controller)
    sim_was_heating = heating_system_type == HEATING_SYSTEM_RADIATOR and previous_mode == MODE_HEATING
    sim_was_heating = sim_was_heating and run_seconds is not None
    sim_heating_blocks = round(cast(float, run_seconds) / block_seconds) if sim_was_heating else 0
    # Seed with real residual state
    current_q_residual = q_residual
    charge = q_rebound
    sources_prev = previous_active_sources or "none"
    pred_temps: list[float] = []

    for i in range(len(target_forecast)):
        tgt = target_forecast[i]["target_temp"]
        h_tgt = target_forecast[i].get("heat_target", tgt)
        c_tgt = target_forecast[i].get("cool_target", tgt)
        qs = solar_series[i] if solar_series and i < len(solar_series) else 0.0
        T_out = outdoor_series[i]

        # Force idle when both targets are None (devices turned off)
        if h_tgt is None and c_tgt is None:
            action = MODE_IDLE
            pf = 0.0
        else:
            can_heat, can_cool = get_can_heat_cool(
                room_config, T_out, ocm, ohm, acs_can_heat=acs_can_heat, override_active=override_active
            )
            horizon = compute_horizon_blocks(model, T, h_tgt if h_tgt is not None else c_tgt)
            window = target_forecast[i : i + horizon]
            filled = [
                fill_missing_targets(
                    tf.get("heat_target", tf["target_temp"]),
                    tf.get("cool_target", tf["target_temp"]),
                    T,
                )
                for tf in window
            ]
            heat_series = [h for h, _ in filled]
            cool_series = [c for _, c in filled]
            schedule_series = _schedule_series(window, T)
            # Schedule blocks with their own ``preheat`` (see make_preheat_lead_resolver)
            block_leads = window and "preheat_lead" in window[0]
            room_preheat = room_config.get("preheat_enabled", True)
            lead_blocks: list[int | None] | None = None
            if block_leads:
                lead_blocks = [preheat_lead_blocks(tf.get("preheat_lead"), PLAN_DT_MINUTES) for tf in window]
            elif not room_preheat:
                lead_blocks = [0] * len(window)
            remaining_outdoor = outdoor_series[i : i + len(window)]
            remaining_solar = solar_series[i : i + len(window)] if solar_series else None
            # Build residual series for remaining blocks
            remaining_residual = None
            if heating_system_type and current_q_residual > 0:
                remaining_residual = build_residual_series(
                    sim_residual_elapsed,
                    heating_system_type,
                    len(remaining_outdoor),
                    PLAN_DT_MINUTES,
                    last_power_fraction,
                    sim_heating_blocks * PLAN_DT_MINUTES if sim_was_heating else heating_duration_minutes,
                    residual_scale,
                    residual_tau,
                )
            optimizer = MPCOptimizer(
                model=model,
                can_heat=can_heat,
                can_cool=can_cool,
                w_comfort=w_comfort,
                w_energy=w_energy,
                outdoor_cooling_min=ocm,
                outdoor_heating_max=ohm,
                min_run_blocks=min_run,
                cool_min_run_blocks=cool_min_run,
                override_active=override_active,
                heating_system_type=rules,
                approach_rate=approach_rate,
                start_penalty=start_penalty,
                fast_heater_shares_model=acs_can_heat,
                ac_heats_alone=acs_can_heat and not has_trvs,
                preheat_max_blocks=preheat_max_blocks(cw, PLAN_DT_MINUTES, enabled=bool(block_leads) or room_preheat),
                residual_scale=residual_scale,
                residual_tau=residual_tau,
                preheat_lead_blocks=lead_blocks,
            )
            plan = optimizer.optimize(
                T_room=T,
                T_outdoor_series=remaining_outdoor,
                heat_target_series=heat_series,
                cool_target_series=cool_series,
                dt_minutes=PLAN_DT_MINUTES,
                solar_series=remaining_solar,
                residual_series=remaining_residual,
                occupancy_series=[q_occupancy] * len(remaining_outdoor),
                rebound_charge=charge,
                initial_mode=prev_action,
                heat_run=(
                    (cast(float, run_seconds) / 60.0, last_power_fraction)
                    if rules == HEATING_SYSTEM_RADIATOR and prev_action == MODE_HEATING and run_seconds is not None
                    else None
                ),
                schedule_heat_series=schedule_series[0] if schedule_series else None,
                schedule_cool_series=schedule_series[1] if schedule_series else None,
            )
            in_run = run_seconds is not None
            near_heat, near_cool = visible_heat_cool(heat_series, cool_series, lead_blocks, slow_heat=slow_heat)
            action, pf = decide_mpc_action(
                plan.get_current_action(),
                plan.get_current_power_fraction(),
                T,
                near_heat,
                near_cool,
                guard_blocks=max(SAFETY_GUARD_MIN_BLOCKS, min_run, plan.lookahead_blocks, plan.preheat_blocks + 1),
                slow_heat=slow_heat,
                previous_mode=prev_action,
                heat_in_min_run=in_run
                and prev_action == MODE_HEATING
                and cast(float, run_seconds) < min_run * block_seconds,
                cool_in_min_run=in_run
                and prev_action == MODE_COOLING
                and cast(float, run_seconds) < cool_min_run * block_seconds,
                can_heat=can_heat,
                can_cool=can_cool,
                heat_hysteresis=heat_hysteresis,
                idle_drift=partial(_idle_drift, model, T, T_out, qs, current_q_residual, q_occupancy, charge),
                continuation_power=partial(
                    _continuation_power, optimizer, T, T_out, qs, current_q_residual, q_occupancy, charge
                ),
                valve_demand=(
                    partial(valve_demand, model, T, T_out, q_solar=qs, q_occupancy=q_occupancy)
                    if valve_modulating
                    else None
                ),
            )
        if action == MODE_HEATING:
            Q = pf * model.Q_heat
        elif action == MODE_COOLING:
            Q = -(pf * model.Q_cool)
        else:
            Q = 0.0
        q_res_step = current_q_residual if Q == 0.0 else 0.0
        heat_target = h_tgt if h_tgt is not None else tgt
        sources = _sim_heat_sources(room_config, action, pf, T, heat_target, T_out, sources_prev, hass, price_level)
        if sources:
            sources_prev = sources
        contrib = None
        if step_meta is not None:
            contrib = _relabel_heating_contrib(
                compute_step_contributions(
                    model,
                    t_room=T,
                    t_outdoor=T_out,
                    q_active=Q,
                    dt_minutes=PLAN_DT_MINUTES,
                    q_solar=qs,
                    q_residual=q_res_step,
                    q_occupancy=q_occupancy,
                ),
                sources,
            )
        T_new = model.predict(
            T,
            T_out,
            Q,
            PLAN_DT_MINUTES,
            q_solar=qs,
            q_residual=q_res_step,
            q_occupancy=q_occupancy,
            q_rebound=None if charge is None or Q != 0.0 else mean_rebound(charge, 0.0, PLAN_DT_MINUTES),
        )
        if charge is not None:
            charge = advance_rebound(charge, 0.0, PLAN_DT_MINUTES)
        T = max(5.0, min(40.0, T_new))

        # Update simulated residual tracking
        if action == MODE_HEATING:
            sim_heating_blocks += 1
            sim_was_heating = True
            sim_residual_elapsed = 0.0
            current_q_residual = 0.0
        else:
            sim_residual_elapsed += PLAN_DT_MINUTES
            if heating_system_type and sim_was_heating:
                current_q_residual = compute_residual_heat(
                    sim_residual_elapsed,
                    heating_system_type,
                    last_power_fraction,
                    sim_heating_blocks * PLAN_DT_MINUTES,
                    residual_scale,
                    residual_tau,
                )

        if action == MODE_IDLE:
            run_seconds = None
        elif action != prev_action or run_seconds is None:
            run_seconds = block_seconds
        else:
            run_seconds += block_seconds
        prev_action = action

        pred_temps.append(round(T, 2))
        _append_step(
            step_meta,
            round(T, 2),
            action,
            sources,
            contrib,
            heating_power=round(pf * 100) if action == MODE_HEATING else 0,
        )

    return pred_temps


def _past_ceiling(mode: str, T: float, heat: float | None, cool: float | None, capped: bool) -> bool:
    if not capped:
        return False
    if mode == MODE_HEATING:
        return heat is not None and T >= heat + HARD_OVERSHOOT_CEILING
    return mode == MODE_COOLING and cool is not None and T <= cool - HARD_OVERSHOOT_CEILING


def _simulate_bangbang(
    model: RCModel,
    target_forecast: list[dict],
    outdoor_series: list[float],
    current_temp: float,
    room_config: dict,
    all_points: list[dict],
    *,
    solar_series: list[float] | None = None,
    acs_can_heat: bool = False,
    q_residual: float = 0.0,
    heating_system_type: str = "",
    heating_duration_minutes: float = 0.0,
    last_power_fraction: float = 1.0,
    residual_scale: float = 1.0,
    residual_tau: float | None = None,
    q_occupancy: float = 0.0,
    previous_mode: str = MODE_IDLE,
    mode_elapsed_minutes: float | None = None,
    q_rebound: float | None = None,
    run_system: str | None = None,
    capped: bool = True,
    compressor_groups: list[dict] | None = None,
    hass: Any | None = None,
    previous_active_sources: str | None = None,
    price_level: str | None = None,
    step_meta: list[dict] | None = None,
) -> list[float]:
    """Bang-bang fallback simulation with mode stickiness + idle rate cap.

    ``capped``: the learning-phase min run stops at the hard ceiling; Simple mode
    (``control_mode`` bangbang) keeps the plain rule.
    """
    observed_idle_rate = compute_observed_idle_rate(all_points)
    has_heat = bool(get_trv_eids(room_config.get("devices", []))) or acs_can_heat
    has_cool = bool(get_ac_eids(room_config.get("devices", [])))

    rules = heating_system_type if run_system is None else run_system
    heat_group_run = _group_heat_min_run(room_config, compressor_groups or [], rules, heating_system_type)
    min_run = get_min_run_blocks(rules, PLAN_DT_MINUTES) if heat_group_run is None else heat_group_run
    # Cooling always runs on an AC, also in a UFH room
    cool_min_run = get_min_run_blocks("", PLAN_DT_MINUTES)

    T = current_temp
    sim_mode = previous_mode
    # A run without a known start counts as past its min run, like the controller's
    blocks_in_mode = int(mode_elapsed_minutes // PLAN_DT_MINUTES) if mode_elapsed_minutes is not None else min_run
    # Track residual heat through simulated mode transitions
    sim_residual_elapsed = 0.0
    sim_heating_blocks = 0
    sim_was_heating = False
    current_q_residual = q_residual
    charge = q_rebound
    sources_prev = previous_active_sources or "none"
    pred_temps: list[float] = []

    for i, tf in enumerate(target_forecast):
        tgt = tf["target_temp"]
        h_tgt = tf.get("heat_target", tgt)
        c_tgt = tf.get("cool_target", tgt)
        if h_tgt is None and c_tgt is None:
            # Force idle when both targets are None (devices turned off)
            sim_mode = MODE_IDLE
            blocks_in_mode = 0
        elif (
            sim_mode != MODE_IDLE
            and blocks_in_mode < (min_run if sim_mode == MODE_HEATING else cool_min_run)
            and not _past_ceiling(sim_mode, T, h_tgt, c_tgt, capped)
        ):
            pass  # honour minimum run time, up to the hard ceiling like the controller
        elif sim_mode == MODE_HEATING:
            if h_tgt is None or T >= h_tgt:
                sim_mode = MODE_IDLE
                blocks_in_mode = 0
        elif sim_mode == MODE_COOLING:
            if c_tgt is None or T <= c_tgt:
                sim_mode = MODE_IDLE
                blocks_in_mode = 0
        else:
            if has_heat and h_tgt is not None and T < h_tgt - BANGBANG_HEAT_HYSTERESIS:
                sim_mode = MODE_HEATING
                blocks_in_mode = 0
            elif has_cool and c_tgt is not None and T > c_tgt + BANGBANG_COOL_HYSTERESIS:
                sim_mode = MODE_COOLING
                blocks_in_mode = 0

        if sim_mode == MODE_HEATING:
            Q = model.Q_heat
        elif sim_mode == MODE_COOLING:
            Q = -model.Q_cool
        else:
            Q = 0.0

        qs = solar_series[i] if solar_series and i < len(solar_series) else 0.0
        q_res_step = current_q_residual if Q == 0.0 else 0.0
        heat_target = h_tgt if h_tgt is not None else tgt
        sources = _sim_heat_sources(
            room_config,
            sim_mode,
            1.0 if sim_mode == MODE_HEATING else 0.0,
            T,
            heat_target,
            outdoor_series[i],
            sources_prev,
            hass,
            price_level,
        )
        if sources:
            sources_prev = sources
        contrib = None
        if step_meta is not None:
            contrib = _relabel_heating_contrib(
                compute_step_contributions(
                    model,
                    t_room=T,
                    t_outdoor=outdoor_series[i],
                    q_active=Q,
                    dt_minutes=5.0,
                    q_solar=qs,
                    q_residual=q_res_step,
                    q_occupancy=q_occupancy,
                ),
                sources,
            )
        T_new = model.predict(
            T,
            outdoor_series[i],
            Q,
            5.0,
            q_solar=qs,
            q_residual=q_res_step,
            q_occupancy=q_occupancy,
            q_rebound=None if charge is None or Q != 0.0 else mean_rebound(charge, 0.0, 5.0),
        )
        if charge is not None:
            charge = advance_rebound(charge, 0.0, 5.0)
        if Q == 0.0 and observed_idle_rate is not None:
            model_delta = T_new - T
            max_delta = observed_idle_rate * 2.0
            if model_delta < 0 and max_delta < 0 and model_delta < max_delta:
                T_new = T + max_delta
            elif model_delta > 0 and max_delta > 0 and model_delta > max_delta:
                T_new = T + max_delta

        T = max(5.0, min(40.0, T_new))
        blocks_in_mode += 1

        # Update simulated residual tracking
        if sim_mode == MODE_HEATING:
            sim_heating_blocks += 1
            sim_was_heating = True
            sim_residual_elapsed = 0.0
            current_q_residual = 0.0
        else:
            sim_residual_elapsed += 5.0
            if heating_system_type and sim_was_heating:
                current_q_residual = compute_residual_heat(
                    sim_residual_elapsed,
                    heating_system_type,
                    last_power_fraction,
                    sim_heating_blocks * 5.0,
                    residual_scale,
                    residual_tau,
                )

        pred_temps.append(round(T, 2))
        _append_step(
            step_meta,
            round(T, 2),
            sim_mode,
            sources,
            contrib,
            heating_power=100 if sim_mode == MODE_HEATING else 0,
        )

    return pred_temps
