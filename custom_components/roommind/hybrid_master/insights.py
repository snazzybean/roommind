"""Energy-saving insights: where can this house save energy? (fork extension)

Plain-language tips from what Hybrid Master and RoomMind already record:

- the finished days of the heat source (heat_source.py: heat, boiler per hour, supply, W/K),
- each RoomMind room's history (utils/history_store.py: temperature, target, valve opening,
  window), and
- optionally the radiator per TRV (radiators.py).

Every insight is a small dict ``{"id": ..., "level": "tip" | "info", <numbers>}``; the
frontend turns it into text (en/nl). No free text, no entity state goes out unchecked, and
nothing here controls anything. Pure logic, no Home Assistant imports.

The figures are estimates and say so in the texts ("about"). Rules of thumb used:

- each 1 K lower supply temperature saves about 2.5 % of the heat pump's electricity;
- a radiator running with its valve (nearly) fully open while the room stays below target is
  the room that decides how warm the water must be.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from datetime import datetime, tzinfo
from typing import Any

from .radiators import RadiatorConfig, mean_water_for, rated_output_w, upgrade_for

LOOKBACK_DAYS = 14
MAX_INSIGHTS = 6
COP_GAIN_PCT_PER_K = 2.5
# A history row stands for the time until the next row, at most this long (gaps in the data).
_MAX_ROW_SECONDS = 900
_FULL_OPEN_PCT = 90.0
_BELOW_TARGET_K = 0.3
_BOTTLENECK_SHARE = 0.15
_ALL_FINE_SHARE = 0.05
_MIN_HEATING_HOURS = 12.0
_OVERSHOOT_K = 1.0
_SETBACK_K = 1.0
_SUPPLY_SPREAD_K = 5.0  # supply minus return, typical for a heat pump


@dataclass
class Prices:
    """Current prices; any may be missing (then the insight shows kWh only)."""

    electricity_eur_kwh: float | None = None
    # Price of one kWh of heat from the boiler (gas price over boiler efficiency).
    boiler_heat_eur_kwh: float | None = None
    cop: float | None = None

    @property
    def heat_pump_heat_eur_kwh(self) -> float | None:
        if self.electricity_eur_kwh is None or not self.cop or self.cop <= 0:
            return None
        return self.electricity_eur_kwh / self.cop


@dataclass
class RoomStats:
    """Hours per situation over the look-back period, from one room's history."""

    heating_hours: float = 0.0
    full_open_below_hours: float = 0.0
    window_heating_hours: float = 0.0
    overshoot_hours: float = 0.0
    targets_by_hour: dict[int, list[float]] = field(default_factory=dict)
    mean_target: float | None = None

    @property
    def full_open_share(self) -> float:
        return self.full_open_below_hours / self.heating_hours if self.heating_hours else 0.0

    @property
    def night_setback(self) -> float:
        """Target by day (14-20 h) minus target at night (1-5 h), median per hour; 0 if unknown."""
        night = [t for h in range(1, 6) for t in self.targets_by_hour.get(h, [])]
        day = [t for h in range(14, 21) for t in self.targets_by_hour.get(h, [])]
        if len(night) < 6 or len(day) < 6:
            return 0.0
        return max(0.0, statistics.median(day) - statistics.median(night))


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or value in (None, ""):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def room_stats(rows: list[dict[str, Any]], tz: tzinfo | None = None) -> RoomStats:
    """Hours of heating, of a fully open valve below target, of a window open while heating."""
    stats = RoomStats()
    timed = sorted((ts, row) for row in rows if (ts := _num(row.get("timestamp"))) is not None)
    targets: list[float] = []
    for i, (ts, row) in enumerate(timed):
        following = timed[i + 1][0] if i + 1 < len(timed) else ts + 300
        hours = max(0.0, min(following - ts, _MAX_ROW_SECONDS)) / 3600
        temp, target, power = _num(row.get("room_temp")), _num(row.get("target_temp")), _num(row.get("heating_power"))
        if target is not None:
            targets.append(target)
            hour = datetime.fromtimestamp(ts, tz).hour
            stats.targets_by_hour.setdefault(hour, []).append(target)
        if row.get("mode") != "heating":
            continue
        stats.heating_hours += hours
        if power is not None and power >= _FULL_OPEN_PCT and temp is not None and target is not None:
            if temp < target - _BELOW_TARGET_K:
                stats.full_open_below_hours += hours
        if str(row.get("window_open", "")).lower() in ("true", "1") and (power or 0) > 0:
            stats.window_heating_hours += hours
        if temp is not None and target is not None and temp > target + _OVERSHOOT_K and (power or 0) >= 10:
            stats.overshoot_hours += hours
    stats.mean_target = statistics.fmean(targets) if targets else None
    return stats


def _recent(days: list[dict[str, Any]], count: int) -> list[dict[str, Any]]:
    return [d for d in days if isinstance(d, dict)][-count:]


def _sum(days: list[dict[str, Any]], key: str) -> float:
    return sum(v for d in days if (v := _num(d.get(key))) is not None)


def _round_half(value: float) -> float:
    return round(value * 2) / 2


def _upgrade_gain(
    radiators: list[RadiatorConfig], mean_water: float | None, room_target: float | None
) -> dict[str, Any]:
    """One panel type larger for the room's radiators: how much cooler could the water be?"""
    if not radiators or mean_water is None or room_target is None:
        return {}
    now_w = new_w = 0.0
    for rad in radiators:
        current = rated_output_w(rad)
        bigger = upgrade_for(rad)
        if current is None or bigger is None or rad.rated_w:
            return {}
        now_w += current
        new_w += rated_output_w(RadiatorConfig(rad.entity_id, bigger, rad.length_cm, rad.height_mm)) or 0
    if now_w <= 0 or new_w <= now_w:
        return {}
    drop = mean_water - mean_water_for(now_w / new_w, mean_water, room_target)
    if drop < 1:
        return {}
    return {
        "upgrade_from": radiators[0].type,
        "upgrade_to": upgrade_for(radiators[0]),
        "supply_drop": _round_half(drop),
        "cop_gain_pct": round(COP_GAIN_PCT_PER_K * drop),
    }


def build_insights(
    days: list[dict[str, Any]],
    rooms: dict[str, list[dict[str, Any]]],
    radiators_by_room: dict[str, list[RadiatorConfig]] | None = None,
    prices: Prices | None = None,
    *,
    tz: tzinfo | None = None,
    flow_sensor_suggestion: str | None = None,
) -> dict[str, Any]:
    """At most MAX_INSIGHTS tips, most useful first, plus how much data they rest on."""
    prices = prices or Prices()
    radiators_by_room = radiators_by_room or {}
    recent = _recent(days, LOOKBACK_DAYS)
    stats = {area: room_stats(rows, tz) for area, rows in rooms.items()}
    heated = {area: s for area, s in stats.items() if s.heating_hours >= _MIN_HEATING_HOURS}
    supplies = [v for d in recent if (v := _num(d.get("avg_supply"))) is not None]
    avg_supply = statistics.median(supplies) if supplies else None
    tips: list[dict[str, Any]] = []

    # 1. The room that decides how warm the water must be.
    if heated:
        area, worst = max(heated.items(), key=lambda item: item[1].full_open_share)
        if worst.full_open_share >= _BOTTLENECK_SHARE:
            mean_water = avg_supply - _SUPPLY_SPREAD_K / 2 if avg_supply is not None else None
            tips.append(
                {
                    "id": "bottleneck_room",
                    "level": "tip",
                    "area_id": area,
                    "pct": round(100 * worst.full_open_share),
                    **_upgrade_gain(radiators_by_room.get(area, []), mean_water, worst.mean_target),
                }
            )
        elif avg_supply is not None and all(s.full_open_share < _ALL_FINE_SHARE for s in heated.values()):
            # 2. Every room reaches its target with room to spare: the water can be cooler.
            tips.append(
                {
                    "id": "curve_lower",
                    "level": "tip",
                    "avg_supply": round(avg_supply, 1),
                    "cop_gain_pct": round(2 * COP_GAIN_PCT_PER_K),
                }
            )

    # 3. When the boiler helps, and the night setback that may cause it.
    heat = _sum(recent, "heat_kwh")
    boiler = _sum(recent, "boiler_kwh")
    if heat > 0 and boiler >= 2 and boiler / heat >= 0.05:
        by_hour = [0.0] * 24
        for day in recent:
            hours = day.get("boiler_by_hour")
            if isinstance(hours, list) and len(hours) == 24:
                for h, kwh in enumerate(hours):
                    by_hour[h] += _num(kwh) or 0.0
        hour_total = sum(by_hour)
        morning = sum(by_hour[5:10]) / hour_total if hour_total else 0.0
        weighted = [
            (b, o) for d in recent if (b := _num(d.get("boiler_kwh"))) and (o := _num(d.get("avg_outdoor"))) is not None
        ]
        boiler_outdoor = sum(b * o for b, o in weighted) / sum(b for b, _ in weighted) if weighted else None
        tip: dict[str, Any] = {
            "id": "boiler_hours",
            "level": "info",
            "boiler_kwh": round(boiler, 1),
            "share_pct": round(100 * boiler / heat),
            "peak_hours": sorted(h for h in sorted(range(24), key=lambda h: -by_hour[h])[:3] if by_hour[h] > 0),
            "outdoor": round(boiler_outdoor, 1) if boiler_outdoor is not None else None,
        }
        hp_price, gas_price = prices.heat_pump_heat_eur_kwh, prices.boiler_heat_eur_kwh
        if hp_price is not None and gas_price is not None:
            tip["extra_eur"] = round(boiler * (gas_price - hp_price), 2)
        setbacks = [s.night_setback for s in heated.values()]
        setback = max(setbacks) if setbacks else 0.0
        if morning >= 0.5 and setback >= _SETBACK_K:
            tip.update(
                id="night_setback", level="tip", setback_k=_round_half(setback), morning_pct=round(100 * morning)
            )
        tips.append(tip)

    # 4. The heat pump switching on and off too often.
    week = _recent(days, 7)
    cycling = [d for d in week if "short_cycling" in (d.get("health") or [])]
    if len(cycling) >= 3:
        runs = [v for d in cycling if (v := _num(d.get("avg_run_min"))) is not None]
        tips.append(
            {
                "id": "short_cycling",
                "level": "tip",
                "days": len(cycling),
                "avg_run_min": round(statistics.median(runs)) if runs else None,
            }
        )

    # 5. Heat lost through an open window, or a room heated past its target.
    if heated:
        area, room = max(heated.items(), key=lambda item: item[1].window_heating_hours)
        if room.window_heating_hours >= 1:
            tips.append(
                {"id": "window_heating", "level": "tip", "area_id": area, "hours": round(room.window_heating_hours, 1)}
            )
        area, room = max(heated.items(), key=lambda item: item[1].overshoot_hours)
        if room.overshoot_hours >= 5:
            tips.append({"id": "overshoot", "level": "info", "area_id": area, "hours": round(room.overshoot_hours)})

    if flow_sensor_suggestion:
        tips.append({"id": "flow_sensor", "level": "info", "entity_id": flow_sensor_suggestion})

    # 6. What one degree cooler indoors saves, and how this week compares (weather-corrected).
    per_k = [v for d in week if (v := _num(d.get("w_per_k"))) is not None]
    if per_k:
        w_per_k = statistics.median(per_k)
        kwh_week = w_per_k * 24 * 7 / 1000
        degree: dict[str, Any] = {
            "id": "per_degree",
            "level": "info",
            "w_per_k": round(w_per_k),
            "kwh_per_week": round(kwh_week, 1),
        }
        heat_price = prices.heat_pump_heat_eur_kwh
        if heat_price is not None:
            degree["eur_per_week"] = round(kwh_week * heat_price, 2)
        before = [v for d in _recent(days, 30)[:-7] if (v := _num(d.get("w_per_k"))) is not None]
        if len(before) >= 5:
            change = 100 * (w_per_k / statistics.median(before) - 1)
            if abs(change) >= 10:
                degree["change_pct"] = round(change)
        tips = tips[: MAX_INSIGHTS - 1] + [degree]

    return {"days": len(recent), "rooms": len(heated), "insights": tips[:MAX_INSIGHTS]}
