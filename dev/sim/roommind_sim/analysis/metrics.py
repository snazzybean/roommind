"""Metrics per room and device, computed from the ground truth and the service log."""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter, deque
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from .load import RunData

ACTIVE_MODES = ("heat", "cool", "heat_cool", "auto", "dry", "on")


def decided_mode(room: dict[str, Any]) -> str | None:
    """RoomMind's own decision; ``mode`` shows what a held unit does (#452)."""
    return room.get("commanded_mode") or room.get("mode")


def compute_metrics(run: RunData) -> dict[str, Any]:
    duration_h = max(1e-9, (run.end - run.start) / 3600)
    return {
        "duration_h": round(duration_h, 3),
        "rooms": {area: _room_metrics(run, area) for area in run.scenario.rooms},
        "devices": {
            eid: _device_metrics(run, eid, duration_h) | _shared_device_metrics(run, eid) for eid in _device_ids(run)
        },
        "covers": {c.entity_id: _cover_metrics(run, c.entity_id, c.room) for c in _covers(run)},
        "model": _model_metrics(run),
        "appliances": {
            a.entity_id: _appliance_metrics(run, a.entity_id, duration_h) for a in run.scenario.all_appliances()
        },
        "notifications": {eid: _notify_metrics(run, eid) for eid in run.scenario.notify},
        "sensors": {
            s.entity_id: _solar_sensor_metrics(run, s.entity_id, s.params)
            for s in run.scenario.all_sensors()
            if s.kind == "solar"
        },
    }


def _device_ids(run: RunData) -> list[str]:
    return [d.entity_id for d in run.scenario.all_devices()]


HEAT_BAND_K = 0.5
COAST_REWARM_K = 0.3
PREHEAT_LOOKAHEAD_S = 3 * 3600
HOLD_REF_LOOKBACK_S = 1800
# A room idle this far below its heat target counts toward idle_below_target_max_h
IDLE_BELOW_TARGET_K = 1.0


def _upcoming_heat(run: RunData, area: str) -> list[tuple[float, float | None]]:
    """``(t, max heat target over [t, t + PREHEAT_LOOKAHEAD_S])`` per observer record."""
    obs = [(o["t"], (o["rooms"].get(area) or {}).get("heat_target")) for o in run.observer]
    out: list[tuple[float, float | None]] = []
    window: deque[tuple[float, float]] = deque()
    for i in range(len(obs) - 1, -1, -1):
        t = obs[i][0]
        while window and window[0][0] > t + PREHEAT_LOOKAHEAD_S:
            window.popleft()
        heat = obs[i][1]
        if heat is not None:
            while window and window[-1][1] <= heat:
                window.pop()
            window.append((t, heat))
        out.append((t, window[0][1] if window else None))
    out.reverse()
    return out


RUN_OVERSHOOT_WINDOW_S = 5400  # after a heating run, the peak within this window (or until the next run)
RUN_PEAK_LOOKAHEAD_S = 3600  # targets this far past the peak count (the block a pre-heat was for)
RUN_MERGE_GAP_S = 600  # idle stretches up to this long inside a run (a one-cycle blip) do not split it


def _run_overshoot(run: RunData, area: str) -> dict[str, Any]:
    """Peak of the reported room temperature after each heating run, past the highest heat
    target of the run itself and from its end to an hour past the peak (a pre-heat is judged
    against the block it was for, a run into a setback against the block it ended in).

    Runs with an open window are left out; a run still going at the end of the scenario is
    none. ``run_overshoot_mean_k`` averages the overshoot over all judged runs, a run that
    stayed below its target counting as 0.
    """
    rows = [(o["t"], o["rooms"].get(area) or {}) for o in run.observer]
    rows = [(t, r) for t, r in rows if r.get("current_temp") is not None]
    peaks: list[float] = []
    i, n = 0, len(rows)
    while i < n:
        if rows[i][1].get("mode") != "heating":
            i += 1
            continue
        j = i
        while True:
            while j < n and rows[j][1].get("mode") == "heating":
                j += 1
            k = j
            while k < n and rows[k][1].get("mode") != "heating" and rows[k][0] - rows[j - 1][0] <= RUN_MERGE_GAP_S:
                k += 1
            if k < n and k > j and rows[k][1].get("mode") == "heating":
                j = k
                continue
            break
        if j >= n:
            break
        end = rows[j][0]
        targets = [r["heat_target"] for _, r in rows[i:j] if r.get("heat_target") is not None]
        window = any(r.get("window_open") for _, r in rows[i:j])
        peak = rows[j][1]["current_temp"]
        k = j
        while k < n and rows[k][0] - end <= RUN_OVERSHOOT_WINDOW_S and rows[k][1].get("mode") != "heating":
            r = rows[k][1]
            window = window or bool(r.get("window_open"))
            if r["current_temp"] > peak:
                peak = r["current_temp"]
            k += 1
        peak_k = max(range(j, k), key=lambda m: rows[m][1]["current_temp"]) if k > j else j
        # up to an hour past the peak: a pre-heat may peak just before its block starts
        m = peak_k
        while m < n and rows[m][0] - rows[peak_k][0] <= RUN_PEAK_LOOKAHEAD_S:
            m += 1
        targets += [r["heat_target"] for _, r in rows[j:m] if r.get("heat_target") is not None]
        if targets and not window:
            peaks.append(peak - max(targets))
        i = j
    return {
        "heat_runs_judged": len(peaks),
        "run_overshoot_max_k": round(max(peaks), 2) if peaks else None,
        "run_overshoot_mean_k": round(sum(max(p, 0.0) for p in peaks) / len(peaks), 2) if peaks else None,
        "runs_over_half_k": sum(1 for p in peaks if p > 0.5),
    }


def _room_metrics(run: RunData, area: str) -> dict[str, Any]:
    """Comfort metrics against the targets RoomMind reported.

    Heat overshoot is measured against the highest heat target of the next
    ``PREHEAT_LOOKAHEAD_S``, so warming up ahead of a comfort block is not overshoot.
    After that reference drops (schedule to eco, presence away), a heat-only room
    can only cool passively; with a long time constant it stays above the new
    target for hours. That excess is booked as ``heat_coast_kh``, not as
    ``heat_overshoot_kh``. The coast ends once the room is back in the band or
    warms ``COAST_REWARM_K`` above its lowest point since the drop, so heating
    during a setback still counts as overshoot. ``heat_above_band_kh`` keeps the
    plain total above the current target + band for comparison with older runs.

    ``hold_heat_over_max_k`` / ``hold_heat_over_kh`` cover only the compressor min-run
    hold (room idle, protection active): how far the held unit carried the room past
    its heat target. The reference is the highest heat target from
    ``HOLD_REF_LOOKBACK_S`` before to ``PREHEAT_LOOKAHEAD_S`` after, so neither a hold
    that runs into a setback nor one during pre-heating is booked against the eco target.

    ``heating_without_source_h``: RoomMind decided to heat, but heat source
    orchestration picked no source, so nothing ran.

    ``mold_prevention_switches`` / ``mold_prevention_h``: how often mold prevention
    switched on or off and how long it ran; a boost that drops right below the
    warning flaps every few minutes.

    ``heating_h_cheap`` / ``_normal`` / ``_expensive``: heating hours by the electricity
    price level RoomMind reported, ``price_shift_h`` how long the price moved the target.
    """
    under = over = over_heat = coast_kh = above_band = in_band = covered = 0.0
    upcoming = _upcoming_heat(run, area)
    upcoming_t = [u[0] for u in upcoming]
    prev_ref: float | None = None
    coast_min: float | None = None
    pred_err: list[float] = []
    hold_max = hold_kh = 0.0
    idle_below_since: float | None = None
    idle_below_max_h = 0.0
    unsourced_h = 0.0
    recent_heat: deque[tuple[float, float]] = deque()
    prev_t = None
    for s in run.samples:
        if prev_t is None:
            prev_t = s["t"]
            continue
        dt_h = (s["t"] - prev_t) / 3600
        prev_t = s["t"]
        obs = run.observer_at(s["t"])
        room = (obs or {}).get("rooms", {}).get(area)
        t_air = s["rooms"][area]["t_air"]
        if not room:
            continue
        if decided_mode(room) == "heating" and room.get("active_heat_sources") == "none":
            unsourced_h += dt_h
        heat = room.get("heat_target")
        cool = room.get("cool_target")
        if heat is not None:
            while recent_heat and recent_heat[-1][1] <= heat:
                recent_heat.pop()
            recent_heat.append((s["t"], heat))
        while recent_heat and recent_heat[0][0] < s["t"] - HOLD_REF_LOOKBACK_S:
            recent_heat.popleft()
        if heat is None and cool is None:
            continue
        covered += dt_h
        if heat is not None and t_air < heat:
            under += (heat - t_air) * dt_h
        if (
            heat is not None
            and t_air < heat - IDLE_BELOW_TARGET_K
            and decided_mode(room) == "idle"
            and not room.get("window_open")
        ):
            idle_below_since = idle_below_since if idle_below_since is not None else s["t"]
            idle_below_max_h = max(idle_below_max_h, (s["t"] - idle_below_since) / 3600)
        else:
            idle_below_since = None
        if heat is not None:
            above_band += max(0.0, t_air - heat - HEAT_BAND_K) * dt_h
            k = bisect_right(upcoming_t, s["t"]) - 1
            ref = max(heat, upcoming[k][1] or heat) if k >= 0 else heat
            if room.get("compressor_protection_active") and decided_mode(room) == "idle":
                hold_ref = max(ref, recent_heat[0][1])
                hold_max = max(hold_max, t_air - hold_ref)
                hold_kh += max(0.0, t_air - hold_ref - HEAT_BAND_K) * dt_h
            if prev_ref is not None and ref < prev_ref and t_air > ref + HEAT_BAND_K:
                coast_min = t_air
            prev_ref = ref
            if coast_min is not None:
                coast_min = min(coast_min, t_air)
                if t_air <= ref + HEAT_BAND_K or t_air > coast_min + COAST_REWARM_K:
                    coast_min = None
            if t_air > ref + HEAT_BAND_K:
                excess = (t_air - ref - HEAT_BAND_K) * dt_h
                if coast_min is not None:
                    coast_kh += excess
                else:
                    over_heat += excess
        if cool is not None and t_air > cool:
            over += (t_air - cool) * dt_h
        if (heat is None or t_air >= heat - 0.5) and (cool is None or t_air <= cool + 0.5):
            in_band += dt_h
    for o in run.observer:
        room = o["rooms"].get(area) or {}
        pred = room.get("predicted_temp")
        if pred is None:
            continue
        later = run.sample_at(o["t"] + 1800)
        if later and later["t"] > o["t"] + 1700:
            pred_err.append(abs(later["rooms"][area]["t_air"] - pred))
    mold_switches = 0
    mold_h = 0.0
    prev_mold: tuple[float, bool] | None = None
    by_level = {"cheap": 0.0, "normal": 0.0, "expensive": 0.0}
    shifted_h = 0.0
    prev_obs: tuple[float, dict[str, Any]] | None = None
    for o in run.observer:
        room_o = o["rooms"].get(area) or {}
        if prev_obs is not None:
            dt = (o["t"] - prev_obs[0]) / 3600
            level = prev_obs[1].get("price_level")
            if decided_mode(prev_obs[1]) == "heating" and level in by_level:
                by_level[level] += dt
            if prev_obs[1].get("price_shift_heat") or prev_obs[1].get("price_shift_cool"):
                shifted_h += dt
        prev_obs = (o["t"], room_o)
    for o in run.observer:
        active = bool((o["rooms"].get(area) or {}).get("mold_prevention_active"))
        if prev_mold is not None:
            if active != prev_mold[1]:
                mold_switches += 1
            if prev_mold[1]:
                mold_h += (o["t"] - prev_mold[0]) / 3600
        prev_mold = (o["t"], active)
    temps = [s["rooms"][area]["t_air"] for s in run.samples]
    return {
        **_run_overshoot(run, area),
        **_air_quality_metrics(run, area),
        **_humidity_metrics(run, area),
        "heating_h_cheap": round(by_level["cheap"], 2),
        "heating_h_normal": round(by_level["normal"], 2),
        "heating_h_expensive": round(by_level["expensive"], 2),
        "price_shift_h": round(shifted_h, 2),
        "mold_prevention_switches": mold_switches,
        "mold_prevention_h": round(mold_h, 2),
        "undershoot_kh": round(under, 3),
        "overshoot_kh": round(over, 3),
        "heat_overshoot_kh": round(over_heat, 3),
        "heat_coast_kh": round(coast_kh, 3),
        "heat_above_band_kh": round(above_band, 3),
        "hold_heat_over_max_k": round(hold_max, 2),
        "hold_heat_over_kh": round(hold_kh, 3),
        "idle_below_target_max_h": round(idle_below_max_h, 2),
        "heating_without_source_h": round(unsourced_h, 2),
        "in_band_pct": round(100 * in_band / covered, 1) if covered else None,
        "temp_min": round(min(temps), 2) if temps else None,
        "temp_max": round(max(temps), 2) if temps else None,
        "prediction_mae_30m": round(sum(pred_err) / len(pred_err), 3) if pred_err else None,
    }


RH_THRESHOLDS = (60, 70, 80)


def _humidity_metrics(run: RunData, area: str) -> dict[str, Any]:
    """True room humidity: ``rh_max`` / ``rh_mean`` and hours at or above 60/70/80 % (``rh_over_<n>_h``)."""
    over = dict.fromkeys(RH_THRESHOLDS, 0.0)
    values: list[float] = []
    prev: tuple[float, float] | None = None
    for s in run.samples:
        rh = s["rooms"][area].get("rh")
        if rh is None:
            continue
        values.append(rh)
        if prev is not None:
            for th in RH_THRESHOLDS:
                if prev[1] >= th:
                    over[th] += (s["t"] - prev[0]) / 3600
        prev = (s["t"], rh)
    return {
        "rh_max": max(values) if values else None,
        "rh_mean": round(sum(values) / len(values), 1) if values else None,
        **{f"rh_over_{th}_h": round(h, 2) for th, h in over.items()},
    }


def _appliance_metrics(run: RunData, eid: str, duration_h: float) -> dict[str, Any]:
    """Fans, dehumidifiers, humidifiers (ground truth from the samples, commands from the log).

    ``on_h`` / ``power_ons``: switched on (what HA shows); ``run_h`` / ``starts`` /
    ``shortest_run_min`` / ``longest_run_min``: actually running (a device hygrostat idles
    an appliance that is on). ``manual_switches``: ``device.manual`` actions on it (a hand at
    the device, no command). ``moisture_removed_kg`` / ``moisture_added_kg``: water taken
    from or given to the room air (an exhaust fan's share is the exchange with outdoor air).
    """
    cmds = [c for c in run.commands if c["entity_id"] == eid]
    manual = sum(
        1
        for e in run.events
        if e.get("type") == "action"
        and e.get("action") == "device.manual"
        and (e.get("args") or {}).get("entity_id") == eid
        and e.get("ok", True)
    )
    on_h = run_h = electric_wh = heat_wh = removed = added = 0.0
    starts = power_ons = 0
    runs: list[float] = []
    run_start: float | None = None
    prev: tuple[float, dict[str, Any]] | None = None
    for s in run.samples:
        a = (s.get("appliances") or {}).get(eid)
        if a is None:
            continue
        if prev is not None:
            dt_h = (s["t"] - prev[0]) / 3600
            p = prev[1]
            on_h += dt_h if p["on"] else 0.0
            run_h += dt_h if p["running"] else 0.0
            electric_wh += p["electric_w"] * dt_h
            heat_wh += p["heat_w"] * dt_h
            water = p["moisture_g_h"] * dt_h / 1000
            removed += max(0.0, -water)
            added += max(0.0, water)
        was_on = prev[1]["on"] if prev else False
        was_running = prev[1]["running"] if prev else False
        if a["on"] and not was_on:
            power_ons += 1
        if a["running"] and not was_running:
            starts += 1
            run_start = s["t"]
        elif not a["running"] and was_running and run_start is not None:
            runs.append((s["t"] - run_start) / 60)
            run_start = None
        prev = (s["t"], a)
    return {
        "commands": len(cmds),
        "commands_per_hour": round(len(cmds) / duration_h, 2),
        "redundant_commands": sum(1 for c in cmds if c.get("result") == "accepted:no_change"),
        "rejected_commands": sum(1 for c in cmds if str(c.get("result", "")).startswith("rejected")),
        "manual_switches": manual,
        "power_ons": power_ons,
        "on_h": round(on_h, 2),
        "starts": starts,
        "run_h": round(run_h, 2),
        "shortest_run_min": round(min(runs), 1) if runs else None,
        "longest_run_min": round(max(runs), 1) if runs else None,
        "electric_kwh": round(electric_wh / 1000, 3),
        "heat_kwh": round(heat_wh / 1000, 3),
        "moisture_removed_kg": round(removed, 3),
        "moisture_added_kg": round(added, 3),
    }


def _solar_sensor_metrics(run: RunData, eid: str, params: dict[str, Any]) -> dict[str, Any]:
    """Reported value of a solar sensor: ``max``, ``mean`` over the hours with sun on it
    (``sun_h``, value > 0) and ``saturated_h`` (at its ``max_value``)."""
    cap = params.get("max_value")
    values: list[float] = []
    sun_h = sat_h = 0.0
    prev: tuple[float, float | None] | None = None
    for s in run.samples:
        v = (s.get("solar_sensors") or {}).get(eid)
        if prev is not None and prev[1] is not None and prev[1] > 0:
            dt_h = (s["t"] - prev[0]) / 3600
            sun_h += dt_h
            if cap is not None and prev[1] >= float(cap):
                sat_h += dt_h
        if v is not None and v > 0:
            values.append(v)
        prev = (s["t"], v)
    return {
        "max": max(values) if values else 0,
        "mean": round(sum(values) / len(values), 1) if values else 0,
        "sun_h": round(sun_h, 2),
        "saturated_h": round(sat_h, 2),
    }


def _air_quality_metrics(run: RunData, area: str) -> dict[str, Any]:
    """Air quality and the ventilation RoomMind runs for it (#267).

    ``air_bad_h``: how long RoomMind judged the air bad. ``ventilation_starts`` /
    ``ventilation_on_h``: runs of the room's ventilation that RoomMind switched on;
    ``ventilation_shortest_run_min`` is the shortest one RoomMind ended itself (min run
    check), None without one; ``ventilation_ended_by_hand``: runs that ended because the
    unit was switched off by someone (it read off while RoomMind still ran it).
    ``co2_max`` / ``co2_over_1000_h`` from the reading RoomMind saw.
    """
    unit = (run.rooms_config().get(area) or {}).get("ventilation_entity")
    bad_h = on_h = over_h = 0.0
    starts = by_hand = 0
    unit_off_while_active = False
    runs: list[float] = []
    run_start: float | None = None
    co2_max: float | None = None
    prev: tuple[float, dict[str, Any]] | None = None
    for o in run.observer:
        room = o["rooms"].get(area) or {}
        if prev is not None:
            dt = (o["t"] - prev[0]) / 3600
            if prev[1].get("air_quality_bad"):
                bad_h += dt
            if prev[1].get("ventilation_active"):
                on_h += dt
            if (prev[1].get("co2") or 0) >= 1000:
                over_h += dt
        active = bool(room.get("ventilation_active"))
        if active and run_start is None:
            starts += 1
            run_start = o["t"]
            unit_off_while_active = False
        elif not active and run_start is not None:
            if unit_off_while_active:
                by_hand += 1
            else:
                runs.append((o["t"] - run_start) / 60)
            run_start = None
        if active and unit and (o.get("states") or {}).get(unit) == "off":
            unit_off_while_active = True
        co2 = room.get("co2")
        if co2 is not None:
            co2_max = co2 if co2_max is None else max(co2_max, co2)
        prev = (o["t"], room)
    return {
        "air_bad_h": round(bad_h, 2),
        "ventilation_starts": starts,
        "ventilation_on_h": round(on_h, 2),
        "ventilation_shortest_run_min": round(min(runs), 1) if runs else None,
        "ventilation_ended_by_hand": by_hand,
        "co2_max": co2_max,
        "co2_over_1000_h": round(over_h, 2),
    }


def _shared_device_metrics(run: RunData, eid: str) -> dict[str, Any]:
    """How evenly a device in several rooms' configs (#276) serves them; empty for any other device.

    A room's deviation: from its heat target (heat only) or cool target (cool only), in auto
    rooms from the band. ``worst_room_p95_k`` is the 95th percentile of the largest one,
    ``rooms_off_target_kh`` all rooms' Kelvin hours more than ``HEAT_BAND_K`` off.
    """
    modes = {
        area: room.get("climate_mode", "auto")
        for area, room in run.rooms_config().items()
        if area in run.scenario.rooms and eid in {d.get("entity_id") for d in room.get("devices", [])}
    }
    if len(modes) < 2 or not run.samples:
        return {}
    worst: list[float] = []
    off_kh = 0.0
    prev_t = run.samples[0]["t"]
    for s in run.samples:
        dt_h, prev_t = (s["t"] - prev_t) / 3600, s["t"]
        observed = (run.observer_at(s["t"]) or {}).get("rooms") or {}
        largest = 0.0
        for area, mode in modes.items():
            live = observed.get(area) or {}
            heat, cool = live.get("heat_target"), live.get("cool_target")
            t_air = s["rooms"][area]["t_air"]
            low = cool if mode == "cool_only" else heat
            high = heat if mode == "heat_only" else cool
            off = max(0.0, low - t_air if low is not None else 0.0, t_air - high if high is not None else 0.0)
            largest = max(largest, off)
            off_kh += max(0.0, off - HEAT_BAND_K) * dt_h
        worst.append(largest)
    worst.sort()
    return {
        "worst_room_p95_k": round(worst[int(len(worst) * 0.95)], 2),
        "rooms_off_target_kh": round(off_kh, 1),
    }


def _device_metrics(run: RunData, eid: str, duration_h: float) -> dict[str, Any]:
    """Per device; ``commands*`` count only the climate entity.

    ``valve_travel_per_day`` (TRVs): summed valve movement in full strokes per day, from the
    samples, so reversals within one sample interval are missed. ``valve_commands_per_hour``
    (TRVs with direct valve control): ``number.set_value`` calls on its opening/closing entities.
    ``setpoint_lost_h``: in heat, RoomMind's last accepted setpoint lies above the room, but the
    device's own setpoint does not (it dropped the value), so the device cannot heat.
    ``restarts_10min``: commanded runs that start within 10 min of the previous run's end
    (a stop RoomMind took back right away).
    ``duct_open_min``: smallest open share of the ducts while it runs (units with ``dampers``).
    ``at_max_h``: the device's own setpoint sits at its max_temp (an integration's boost
    preset, #562); RoomMind's proportional boost stays a step below it.
    ``off_h``/``fan_only_h``: hours the device itself sits in that mode.
    ``shortest_off_min``: shortest time it was off between two other modes.
    """
    cmds = [c for c in run.commands if c["entity_id"] == eid]
    lost_h = 0.0
    at_max_h = 0.0
    mode_h = {"off": 0.0, "fan_only": 0.0}
    offs: list[float] = []
    off_since: float | None = None
    sent_i = -1
    spec = next(d for d in run.scenario.all_devices() if d.entity_id == eid)
    numbers = set(spec.valve_numbers().values())
    unit_f = str(spec.capabilities.get("unit", "C")).upper() == "F"
    max_temp = spec.capabilities.get("max_temp")
    sent_temps = [
        (c["t"], float(c["data"]["temperature"]))
        for c in cmds
        if c["service"] == "set_temperature"
        and c["data"].get("temperature") is not None
        and str(c.get("result", "")).startswith("accepted")
    ]
    valve_cmds = [c for c in run.commands if c["entity_id"] in numbers]
    travel: float | None = None
    last_valve: float | None = None
    rejected = [c for c in cmds if str(c.get("result", "")).startswith("rejected")]
    noop = [c for c in cmds if c.get("result") == "accepted:no_change"]
    modes = run.commanded_modes(eid)
    runs = [iv for iv in modes if iv.value in ACTIVE_MODES]
    electric_wh = heat_wh = active_h = 0.0
    starts = 0
    prev = prev_mode = None
    was_active = False
    for s in run.samples:
        d = s["devices"].get(eid)
        if d is None:
            continue
        while sent_i + 1 < len(sent_temps) and sent_temps[sent_i + 1][0] <= s["t"]:
            sent_i += 1
        if prev is not None:
            dt_h = (s["t"] - prev) / 3600
            if d.get("mode") in mode_h:
                mode_h[d["mode"]] += dt_h
            if d.get("mode") == "off" and prev_mode not in ("off", None):
                off_since = s["t"]
            elif d.get("mode") != "off" and off_since is not None:
                offs.append(s["t"] - off_since)
                off_since = None
            if sent_i >= 0 and d.get("mode") == "heat" and d.get("target") is not None:
                room_t = s["rooms"][spec.room]["t_air"]
                to_c = (lambda v: (v - 32.0) * 5.0 / 9.0) if unit_f else (lambda v: v)
                if to_c(sent_temps[sent_i][1]) > room_t and to_c(float(d["target"])) <= room_t:
                    lost_h += dt_h
            if d.get("target") is not None and max_temp is not None and float(d["target"]) >= max_temp:
                at_max_h += dt_h
            electric_wh += d["electric_w"] * dt_h
            heat_wh += d["heat_w"] * dt_h
            if d["active"]:
                active_h += dt_h
        if d["active"] and not was_active:
            starts += 1
        if "valve" in d:
            if last_valve is not None:
                travel = (travel or 0.0) + abs(d["valve"] - last_valve)
            last_valve = d["valve"]
        was_active = d["active"]
        prev_mode = d.get("mode")
        prev = s["t"]
    days = max(duration_h / 24, 1e-9)
    ducts = [
        d["duct_open"]
        for s in run.samples
        if (d := s.get("devices", {}).get(eid) or {}).get("action") in ("heating", "cooling") and "duct_open" in d
    ]
    return {
        "commands": len(cmds),
        "commands_per_hour": round(len(cmds) / duration_h, 2),
        "redundant_commands": len(noop),
        "rejected_commands": len(rejected),
        "rejections": sorted({c["result"] for c in rejected}),
        "commanded_runs": len(runs),
        "shortest_run_min": round(min(iv.duration for iv in runs) / 60, 1) if runs else None,
        "restarts_10min": sum(1 for a, b in zip(runs, runs[1:], strict=False) if b.start - a.end < 600),
        "device_starts": starts,
        "starts_per_day": round(starts / days, 2),
        "active_h": round(active_h, 2),
        "electric_kwh": round(electric_wh / 1000, 3),
        "heat_kwh": round(heat_wh / 1000, 3),
        # every device gets the keys: the report table takes its columns from the first row
        "valve_travel_per_day": round(travel / days, 2) if travel is not None else None,
        "valve_commands_per_hour": round(len(valve_cmds) / duration_h, 2) if numbers else None,
        "setpoint_lost_h": round(lost_h, 2),
        "at_max_h": round(at_max_h, 2),
        "off_h": round(mode_h["off"], 2),
        "shortest_off_min": round(min(offs) / 60, 1) if offs else None,
        "fan_only_h": round(mode_h["fan_only"], 2),
        "duct_open_min": min(ducts) if ducts else None,
    }


def _notify_metrics(run: RunData, eid: str) -> dict[str, Any]:
    """Messages a recording notify entity got, in total and on the busiest local day (#592)."""
    tz = ZoneInfo(run.scenario.location.time_zone)
    msgs = [c for c in run.commands if c["entity_id"] == eid and c["service"] == "send_message"]
    per_day = Counter(datetime.fromtimestamp(c["t"], tz).date().isoformat() for c in msgs)
    return {"messages": len(msgs), "max_messages_per_day": max(per_day.values(), default=0)}


def _covers(run: RunData) -> list[Any]:
    return [c for r in run.scenario.rooms.values() for c in r.covers]


COVER_SHADED_BELOW = 90  # position (%) below which a cover counts as shading
SUNNY_GHI_W_M2 = 600.0  # daily GHI peak that makes a day "sunny"
SUNNY_HOURS = (11, 17)  # local hours in which a sunny day should see shading


def _cover_metrics(run: RunData, eid: str, area: str) -> dict[str, Any]:
    """Moves RoomMind commanded and how the cover shaded, per local calendar day.

    Manual moves from the timeline are world actions, not service calls, so only
    RoomMind's own commands count; ``earliest_first_move_h`` / ``mean_first_move_h``
    are the local time (decimal hours) of the first command of a day.
    ``max_commands_per_day_unattended`` leaves out days with a timeline
    ``cover.manual`` on this cover (RoomMind reacting to it is expected).
    ``mean_shaded_position`` averages the position while shading (below
    ``COVER_SHADED_BELOW``). ``sunny_days_unshaded`` counts days with a GHI
    peak of at least ``SUNNY_GHI_W_M2`` on which the cover never shaded within
    ``SUNNY_HOURS``; ``shaded_while_heating_h`` the hours a shading cover overlapped
    with RoomMind reporting the room as heating.
    """
    tz = ZoneInfo(run.scenario.location.time_zone)

    def day(t: float) -> str:
        return datetime.fromtimestamp(t, tz).date().isoformat()

    cmds = [c for c in run.commands if c["entity_id"] == eid and str(c.get("result", "")).startswith("accepted")]
    per_day = Counter(day(c["t"]) for c in cmds)
    manual_days = {
        day(e["t"])
        for e in run.events
        if e.get("type") == "action"
        and e.get("action") == "cover.manual"
        and (e.get("args") or {}).get("entity_id") == eid
    }
    first_move: dict[str, float] = {}
    for c in cmds:
        local = datetime.fromtimestamp(c["t"], tz)
        first_move.setdefault(day(c["t"]), local.hour + local.minute / 60)
    shaded_h = heating_h = shaded_pos_h = 0.0
    ghi_peak: dict[str, float] = {}
    shaded_days: set[str] = set()
    prev: tuple[float, bool, float] | None = None
    for s in run.samples:
        d = day(s["t"])
        ghi_peak[d] = max(ghi_peak.get(d, 0.0), s.get("outdoor", {}).get("ghi", 0.0))
        cover = s.get("covers", {}).get(eid)
        shaded = cover is not None and cover["position"] < COVER_SHADED_BELOW
        if shaded and SUNNY_HOURS[0] <= datetime.fromtimestamp(s["t"], tz).hour < SUNNY_HOURS[1]:
            shaded_days.add(d)
        if prev is not None and prev[1]:
            dt_h = (s["t"] - prev[0]) / 3600
            shaded_h += dt_h
            shaded_pos_h += prev[2] * dt_h
            obs = run.observer_at(prev[0])
            if obs is not None and (obs["rooms"].get(area) or {}).get("mode") == "heating":
                heating_h += dt_h
        prev = (s["t"], shaded, cover["position"] if cover is not None else 100.0)
    sunny = [d for d, peak in ghi_peak.items() if peak >= SUNNY_GHI_W_M2]
    days = max((run.end - run.start) / 86400, 1e-9)
    return {
        "commands": len(cmds),
        "commands_per_day": round(len(cmds) / days, 2),
        "max_commands_per_day": max(per_day.values(), default=0),
        "max_commands_per_day_unattended": max((n for d, n in per_day.items() if d not in manual_days), default=0),
        "earliest_first_move_h": round(min(first_move.values()), 2) if first_move else None,
        "mean_first_move_h": round(sum(first_move.values()) / len(first_move), 2) if first_move else None,
        "shaded_h": round(shaded_h, 2),
        "mean_shaded_position": round(shaded_pos_h / shaded_h, 1) if shaded_h else None,
        "shaded_while_heating_h": round(heating_h, 2),
        "sunny_days": len(sunny),
        "sunny_days_unshaded": sum(1 for d in sunny if d not in shaded_days),
    }


def _model_metrics(run: RunData) -> dict[str, Any]:
    """RoomMind's learned EKF parameters next to the simulation's lumped ground truth."""
    from ..physics.zone import ZoneParams

    thermal = run.storage.get("thermal_data") or {}
    out: dict[str, Any] = {}
    for area, room in run.scenario.rooms.items():
        truth = ZoneParams.from_thermal(room.thermal, sum(w.area_m2 for w in room.windows)).equivalent_first_order()
        learned = thermal.get(area) or {}
        x = learned.get("x") or []
        beta_s = _truth_beta_s(run, area, truth["capacity_j_k"])
        beta_h = _truth_beta_device(run, area, truth["capacity_j_k"], "heating")
        beta_c = _truth_beta_device(run, area, truth["capacity_j_k"], "cooling")
        # learned / truth: the expectation form for heating and cooling rates
        ratio = {
            key: round(x[i] / truth_val, 2) if len(x) > i and truth_val else None
            for key, i, truth_val in (("beta_h_ratio", 2, beta_h), ("beta_c_ratio", 3, beta_c))
        }
        out[area] = {
            "truth_alpha_per_h": round(truth["alpha_per_h"], 4),
            "truth_tau_h": round(truth["tau_h"], 1),
            "truth_beta_s": round(beta_s, 3) if beta_s is not None else None,
            "truth_beta_h": round(beta_h, 3) if beta_h is not None else None,
            "truth_beta_c": round(beta_c, 3) if beta_c is not None else None,
            "learned_alpha_per_h": round(x[1], 4) if len(x) > 1 else None,
            "learned_beta_h": round(x[2], 3) if len(x) > 2 else None,
            "learned_beta_c": round(x[3], 3) if len(x) > 3 else None,
            "learned_beta_s": round(x[4], 3) if len(x) > 4 else None,
            **ratio,
            **_power_sensor_metrics(run, area, truth["capacity_j_k"]),
            **_backtest_metrics(run, area),
            "n_updates": learned.get("n_updates"),
        }
    return out


def _delivering_devices(run: RunData, area: str) -> list[tuple[str, float]]:
    """``(entity_id, share of its output this room gets)`` for every device heating or cooling *area*.

    The room's own devices and ducted units of other rooms that serve it (``serves_rooms``).
    """
    found: list[tuple[str, float]] = []
    for room in run.scenario.rooms.values():
        for dev in room.devices:
            shares = dev.room_shares() if hasattr(dev, "room_shares") else {room.area_id: 1.0}
            if area in shares:
                found.append((dev.entity_id, shares[area]))
    return found


def _truth_beta_device(run: RunData, area: str, capacity_j_k: float, action: str) -> float | None:
    """Heating/cooling rate in RoomMind's units (K/h at full label), from the devices serving the room.

    RoomMind labels a step with the share of its devices that report ``action``, so the
    truth is the sensible power the room gets per unit of that share: sum(P x room share) / sum(label).
    """
    devices = _delivering_devices(run, area)
    sign = 1.0 if action == "heating" else -1.0
    power = share = 0.0
    for s in run.samples:
        devs = [(s.get("devices", {}).get(eid) or {}, room_share) for eid, room_share in devices]
        running = sum(1 for d, _ in devs if d.get("action") == action)
        if not devices or not running:
            continue
        power += sum(max(0.0, sign * d.get("heat_w", 0.0)) * room_share for d, room_share in devs)
        share += running / len(devices)
    if share <= 0 or capacity_j_k <= 0:
        return None
    return power / share * 3600.0 / capacity_j_k


def _backtest_metrics(run: RunData, area: str) -> dict[str, Any]:
    """RoomMind's own backtest of the room (one-hour prediction error over its history).

    Read from the last ``roommind.ws`` call of ``roommind/analytics/get`` for the room in the
    timeline: ``backtest_idle_mae`` / ``backtest_active_mae`` [K], ``backtest_idle_n`` windows.
    """
    for event in reversed(run.events):
        args = event.get("args") or {}
        if (
            event.get("type") == "action"
            and event.get("action") == "roommind.ws"
            and args.get("type") == "roommind/analytics/get"
            and args.get("area_id") == area
            and isinstance(event.get("result"), dict)
        ):
            bt = ((event["result"].get("model") or {}).get("backtest")) or {}
            idle, active = bt.get("idle") or {}, bt.get("active") or {}
            return {
                "backtest_idle_mae": idle.get("mae"),
                "backtest_idle_n": idle.get("n"),
                "backtest_active_mae": active.get("mae"),
            }
    return {}


def _power_sensor_metrics(run: RunData, area: str, capacity_j_k: float) -> dict[str, Any]:
    """Per power sensor RoomMind knows: the learned gain, whether it is used, and the truth.

    Keys ``power_<object id>_gain|truth|ratio|active|no_effect|improvement|windows`` (K/h per kW;
    active / no_effect 1 or 0; improvement the share of the prediction error it removes). The truth is the share of the load's power that heats
    the room per lumped capacity, given only for a load without lag.
    """
    sensors = ((run.scenario.roommind.get("rooms") or {}).get(area) or {}).get("power_sensors") or []
    if not sensors:
        return {}
    learned = (run.storage.get("power_gains") or {}).get(area) or {}
    gains = dict(zip(learned.get("sensors") or [], learned.get("gain") or [], strict=False))
    scores = learned.get("state") or {}
    last = run.observer[-1] if run.observer else {}
    status = ((last.get("rooms") or {}).get(area) or {}).get("power_sensor_status") or {}
    out: dict[str, Any] = {}
    for eid in sensors:
        key = "power_" + eid.split(".", 1)[-1]
        gain = gains.get(eid)
        truth = _truth_power_gain(run, area, eid, capacity_j_k)
        out[f"{key}_gain"] = round(gain, 3) if gain is not None else None
        out[f"{key}_truth"] = round(truth, 3) if truth is not None else None
        out[f"{key}_ratio"] = round(gain / truth, 2) if gain is not None and truth else None
        out[f"{key}_active"] = 1 if status.get(eid) == "active" else 0
        score = scores.get(eid) or {}
        without = score.get("sse_without") or 0.0
        # Share of the prediction error the sensor removes, scored by RoomMind before each update
        out[f"{key}_improvement"] = round(1.0 - (score.get("sse_with") or 0.0) / without, 3) if without else None
        out[f"{key}_windows"] = score.get("n")
        out[f"{key}_no_effect"] = 1 if status.get(eid) == "no_effect" else 0
    return out


def _truth_power_gain(run: RunData, area: str, eid: str, capacity_j_k: float) -> float | None:
    """K/h per kW of the load a sensor measures, None with a lag or mixed heat shares."""
    spec = next((s for s in run.scenario.all_sensors() if s.entity_id == eid), None)
    if spec is None or capacity_j_k <= 0:
        return None
    name = spec.params.get("load")
    heats = {
        (float(item.args.get("heat", 1.0)), float(item.args.get("heat_tau", 0.0)))
        for item in run.scenario.timeline
        if item.action == "power.set"
        and item.args.get("room") == area
        and (name is None or str(item.args.get("load", "devices")) == name)
    }
    if len(heats) != 1:
        return None
    heat, lag = heats.pop()
    return heat * 1000.0 * 3600.0 / capacity_j_k if lag == 0 else None


def _truth_beta_s(run: RunData, area: str, capacity_j_k: float) -> float | None:
    """Solar gain in RoomMind's units (K/h per kW/m² GHI, lumped capacity), fitted over the run.

    Uses the simulation's GHI; RoomMind estimates its own from cloud cover, so expect
    some ten percent difference even for a perfect filter.
    """
    sxy = sxx = 0.0
    for s in run.samples:
        ghi = s["outdoor"].get("ghi", 0.0) / 1000.0
        sxy += s["rooms"][area].get("solar_w", 0.0) * ghi
        sxx += ghi * ghi
    if sxx <= 0 or capacity_j_k <= 0:
        return None
    return sxy / sxx * 3600.0 / capacity_j_k
