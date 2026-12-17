"""Heat source data: the Quatt integration (marcoboers/home-assistant-quatt), found automatically.

The Quatt integration gives its entities unique ids of the form `<hub>:<device>:<key>`, e.g.
`…:cic:qc.supervisoryControlMode`. Hybrid Master looks them up in the entity registry by that
key, so nothing has to be picked by hand. What it uses them for:

- information (status, sensors, Analytics): Quatt mode, supply/return temperature, flow,
  heat pump and boiler heat power, COP;
- fallbacks: the outdoor temperature, and COP / electricity / gas price for the economic boost,
  when those are not set explicitly;
- the heat loss of the house in W/K: heat delivered ÷ (indoor − outdoor), per day;
- daily figures kept for 90 days: heat pump / boiler / electric energy, daily COP, boiler share,
  heat pump starts and average run, average outdoor and supply temperature, with heuristic
  health notes (short cycling, supply temperature high for the outdoor temperature);
- the flow check for circulation (``flow_too_low``).

Pure functions; the manager reads the registry and the states.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from .models import parse_float

QUATT_PLATFORM = "quatt"

# Role -> Quatt sensor keys, in order of preference (the end of the entity's unique id).
QUATT_ROLES: dict[str, tuple[str, ...]] = {
    "mode": ("qc.supervisoryControlMode",),
    "supply_temp": ("flowMeter.waterSupplyTemperature", "hc.distributionSystemSupplyTemperature"),
    "return_temp": ("hp1.temperatureWaterIn",),
    "flow_rate": ("qc.flowRateFiltered",),
    "heat_power": ("computedHeatPower",),
    "boiler_heat_power": ("boiler.computedBoilerHeatPower",),
    "electric_power": ("computedPowerInput",),
    "cop": ("computedQuattCop", "computedCop"),
    "outdoor_temp": ("hp1.temperatureOutside", "temperatureOutside"),
    "boiler_flame": ("boiler.otFbFlameOn", "boilerOn"),
    "electricity_price": ("qc.electricityPriceUsed", "electricityPrice"),
    "gas_price": ("qc.gasPriceUsed", "gasPrice"),
}

# qc.supervisoryControlMode (Quatt's own enum)
MODE_NAMES: dict[int, str] = {
    0: "standby",
    1: "standby_heating",
    2: "heat_pump",
    3: "heat_pump_and_boiler",
    4: "boiler",
    5: "chill_circulation",
    6: "chill_cooling",
    95: "pump_protection",
    96: "antifreeze",
    97: "antifreeze",
    98: "antifreeze",
    99: "fault",
}
BOILER_MODES = {3, 4}
# Quatt asks for heat (1) or heats (2-4): circulation TRVs are needed.
HEAT_REQUEST_MODES = {1, 2, 3, 4}
# Quatt runs its pump without heating (pump protection, antifreeze): water must still flow.
PUMP_MODES = {95, 96, 97, 98}


def carnot_cop(supply: float, outdoor: float) -> float | None:
    """Ideal COP between outdoor air and the supply water (HeatpumpMonitor's convention).

    The condenser runs about 2 K above the supply and the evaporator about 6 K below the
    outdoor air: COP_carnot = T_hot / (T_hot - T_cold) in kelvin.
    """
    hot = supply + 2.0
    cold = outdoor - 6.0
    lift = hot - cold
    if lift < 5.0:
        return None  # too small a lift to compare
    return (hot + 273.15) / lift


def carnot_percent(cop: float | None, supply: float | None, outdoor: float | None) -> int | None:
    """Measured COP as % of the Carnot COP (typical heat pumps: 45-55 %)."""
    if cop is None or cop <= 0 or supply is None or outdoor is None:
        return None
    ideal = carnot_cop(supply, outdoor)
    if ideal is None:
        return None
    return round(100 * cop / ideal)


_UNAVAILABLE = {"unavailable", "unknown", "none", ""}


def discover_quatt_entities(entries: Iterable[tuple[str, str, str | None]]) -> dict[str, str]:
    """Role -> entity_id, from (entity_id, platform, unique_id) registry entries."""
    by_key: dict[str, str] = {}
    for entity_id, platform, unique_id in entries:
        if platform != QUATT_PLATFORM or not unique_id:
            continue
        key = unique_id.rsplit(":", 1)[-1]
        by_key.setdefault(key, entity_id)
    found: dict[str, str] = {}
    for role, keys in QUATT_ROLES.items():
        for key in keys:
            if key in by_key:
                found[role] = by_key[key]
                break
    return found


@dataclass
class HeatSourceReading:
    """Current values (None when unknown)."""

    mode: int | None = None
    mode_name: str | None = None
    supply_temp: float | None = None
    return_temp: float | None = None
    flow_rate: float | None = None
    heat_power: float | None = None
    boiler_heat_power: float | None = None
    electric_power: float | None = None
    cop: float | None = None
    outdoor_temp: float | None = None
    boiler_flame: bool | None = None
    electricity_price: float | None = None
    gas_price: float | None = None

    @property
    def total_heat_power(self) -> float | None:
        """Heat pump plus boiler, in W."""
        if self.heat_power is None and self.boiler_heat_power is None:
            return None
        return (self.heat_power or 0.0) + (self.boiler_heat_power or 0.0)

    @property
    def boiler_active(self) -> bool | None:
        """The boiler burns gas now (mode 3/4 or flame on)."""
        if self.mode is not None:
            return self.mode in BOILER_MODES or bool(self.boiler_flame)
        return self.boiler_flame

    @property
    def carnot_pct(self) -> int | None:
        """The live COP as % of the Carnot COP, while the heat pump runs."""
        if self.mode is not None and self.mode not in HEAT_PUMP_RUNNING_MODES:
            return None
        return carnot_percent(self.cop, self.supply_temp, self.outdoor_temp)

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["total_heat_power"] = self.total_heat_power
        data["boiler_active"] = self.boiler_active
        data["carnot_pct"] = self.carnot_pct
        return data


def _number(state: Any) -> float | None:
    if state is None:
        return None
    raw = str(getattr(state, "state", "")).strip().lower()
    if raw in _UNAVAILABLE:
        return None
    return parse_float(raw)  # also refuses "nan" / "inf": they crashed the mode and the totals


def read_heat_source(get_state: Callable[[str], Any], entities: dict[str, str]) -> HeatSourceReading:
    """Read the current values of the discovered entities."""

    def num(role: str) -> float | None:
        eid = entities.get(role)
        return _number(get_state(eid)) if eid else None

    reading = HeatSourceReading(
        supply_temp=num("supply_temp"),
        return_temp=num("return_temp"),
        flow_rate=num("flow_rate"),
        heat_power=num("heat_power"),
        boiler_heat_power=num("boiler_heat_power"),
        electric_power=num("electric_power"),
        cop=num("cop"),
        outdoor_temp=num("outdoor_temp"),
        electricity_price=num("electricity_price"),
        gas_price=num("gas_price"),
    )
    mode = num("mode")
    if mode is not None and mode.is_integer():
        reading.mode = int(mode)
        reading.mode_name = MODE_NAMES.get(reading.mode, "other")
    flame_eid = entities.get("boiler_flame")
    if flame_eid:
        flame = get_state(flame_eid)
        raw = str(getattr(flame, "state", "")).lower() if flame is not None else ""
        reading.boiler_flame = {"on": True, "off": False}.get(raw)
    return reading


# ---- flow check -----------------------------------------------------------------------------

HEAT_PUMP_RUNNING_MODES = {2, 3}


def heat_pump_running(reading: HeatSourceReading | None) -> bool:
    """The heat pump delivers heat now (Quatt mode 2/3, or heat power without a mode)."""
    if reading is None:
        return False
    if reading.mode is not None:
        return reading.mode in HEAT_PUMP_RUNNING_MODES
    return (reading.heat_power or 0.0) > 0


def flow_too_low(reading: HeatSourceReading | None, min_flow_lph: int) -> bool:
    """Too little water flows (l/h) while the heat pump runs; False when off or unknown."""
    if min_flow_lph <= 0 or reading is None or reading.flow_rate is None:
        return False
    return heat_pump_running(reading) and reading.flow_rate < min_flow_lph


# ---- daily figures: heat loss, energy split, health -----------------------------------------

# A gap longer than this between two cycles (restart, outage) is not integrated.
_MAX_STEP = timedelta(minutes=15)
# A day needs at least this many kelvin-hours (indoor − outdoor) for a meaningful figure.
_MIN_DEGREE_HOURS_DAY = 24.0
_MIN_DEGREE_HOURS_TODAY = 4.0
# Finished days kept for the trend (Analytics).
HISTORY_DAYS = 90
# Health heuristics (see docs/fork.md): many short heat pump runs, and a supply temperature
# well above what a low-temperature system needs (30 °C at 15 °C outdoor, +0.8 K per K colder:
# about 50 °C at -10 °C). The old curve (35 °C, +1 K/K) only warned above 55 °C at 0 °C.
SHORT_CYCLE_MIN_STARTS = 6
SHORT_CYCLE_MAX_AVG_RUN_MIN = 15.0
SUPPLY_CURVE_BASE = 30.0
SUPPLY_CURVE_BASE_OUTDOOR = 15.0
SUPPLY_CURVE_SLOPE = 0.8
SUPPLY_CURVE_MARGIN = 5.0
# The heat pump alone (Quatt mode 2): only then do supply temperature and COP say something
# about the heat pump; with the boiler assisting (mode 3) the supply is the boiler's.
HEAT_PUMP_ALONE_MODES = {2}
# Below this % of Carnot the day's COP points at cycling, hydraulics or a measuring error.
LOW_CARNOT_PCT = 35


@dataclass
class HeatLossState:
    """Today's running sums, yesterday's heat loss and the finished days (``history``)."""

    day: date | None = None
    heat_wh: float = 0.0
    degree_hours: float = 0.0
    last_tick: datetime | None = None
    yesterday_w_per_k: float | None = None
    yesterday_heat_kwh: float | None = None
    hp_wh: float = 0.0
    boiler_wh: float = 0.0
    elec_wh: float = 0.0
    starts: int = 0
    run_seconds: float = 0.0
    running: bool = False
    supply_kh: float = 0.0  # supply temperature × hours while the heat pump runs alone
    supply_hours: float = 0.0
    outdoor_kh: float = 0.0
    hours: float = 0.0
    # House temperature (mean of the RoomMind rooms) × hours, for the day's average.
    indoor_kh: float = 0.0
    indoor_hours: float = 0.0
    # Boiler heat per local hour of the day (Wh): when the boiler helps.
    boiler_by_hour: list[float] = field(default_factory=lambda: [0.0] * 24)
    history: list[dict[str, Any]] = field(default_factory=list)


def _close_day(state: HeatLossState) -> dict[str, Any]:
    """Figures of the finished day (also kept as ``yesterday_*``)."""
    heat_kwh = round(state.heat_wh / 1000, 2)
    w_per_k = round(state.heat_wh / state.degree_hours, 1) if state.degree_hours >= _MIN_DEGREE_HOURS_DAY else None
    run_hours = state.run_seconds / 3600
    record: dict[str, Any] = {
        "date": state.day.isoformat() if state.day else None,
        "w_per_k": w_per_k,
        "heat_kwh": heat_kwh,
        "hp_kwh": round(state.hp_wh / 1000, 2),
        "boiler_kwh": round(state.boiler_wh / 1000, 2),
        "elec_kwh": round(state.elec_wh / 1000, 2),
        "cop": round(state.hp_wh / state.elec_wh, 2) if state.elec_wh >= 100 else None,
        "boiler_share": round(100 * state.boiler_wh / state.heat_wh) if state.heat_wh >= 100 else None,
        "starts": state.starts,
        "avg_run_min": round(state.run_seconds / 60 / state.starts, 1) if state.starts else None,
        "avg_outdoor": round(state.outdoor_kh / state.hours, 1) if state.hours >= 1 else None,
        "avg_supply": round(state.supply_kh / state.supply_hours, 1) if state.supply_hours >= 0.5 else None,
        "avg_indoor": round(state.indoor_kh / state.indoor_hours, 1) if state.indoor_hours >= 1 else None,
        "degree_hours": round(state.degree_hours, 1),
        "run_hours": round(run_hours, 2),
        "boiler_by_hour": [round(wh / 1000, 2) for wh in state.boiler_by_hour],
    }
    record["carnot_pct"] = carnot_percent(record["cop"], record["avg_supply"], record["avg_outdoor"])
    record["health"] = health_notes(record)
    return record


def health_notes(record: dict[str, Any]) -> list[str]:
    """Heuristic warnings for one day: ``short_cycling``, ``supply_high``."""
    notes: list[str] = []
    avg_run = record.get("avg_run_min")
    if (
        record.get("starts", 0) >= SHORT_CYCLE_MIN_STARTS
        and avg_run is not None
        and avg_run < SHORT_CYCLE_MAX_AVG_RUN_MIN
    ):
        notes.append("short_cycling")
    supply, outdoor = record.get("avg_supply"), record.get("avg_outdoor")
    if supply is not None and outdoor is not None:
        curve = SUPPLY_CURVE_BASE + max(0.0, SUPPLY_CURVE_BASE_OUTDOOR - outdoor) * SUPPLY_CURVE_SLOPE
        if supply > curve + SUPPLY_CURVE_MARGIN:
            notes.append("supply_high")
    carnot = record.get("carnot_pct")
    if carnot is not None and carnot < LOW_CARNOT_PCT:
        notes.append("low_carnot")
    return notes


def update_daily(
    state: HeatLossState,
    now: datetime,
    reading: HeatSourceReading | None,
    indoor: float | None,
    outdoor: float | None,
) -> None:
    """Integrate one cycle; at a new day the finished day goes to ``history`` and ``yesterday_*``."""
    today = now.date()
    if state.day != today:
        if state.day is not None:
            record = _close_day(state)
            state.yesterday_heat_kwh = record["heat_kwh"]
            state.yesterday_w_per_k = record["w_per_k"]
            state.history = [*state.history, record][-HISTORY_DAYS:]
        # Start the new day; keep what spans days (history, yesterday, a run past midnight).
        kept = (state.history, state.yesterday_w_per_k, state.yesterday_heat_kwh, state.running)
        for name, value in HeatLossState().__dict__.items():
            setattr(state, name, value)
        state.history, state.yesterday_w_per_k, state.yesterday_heat_kwh, state.running = kept
        state.day = today
    # Unknown (Quatt unavailable): keep the last state, or every outage counted a new start.
    known = reading is not None and (reading.mode is not None or reading.heat_power is not None)
    running = heat_pump_running(reading) if known else state.running
    if running and not state.running:
        state.starts += 1
    state.running = running
    previous, state.last_tick = state.last_tick, now
    if previous is None or reading is None:
        return
    step = now - previous
    if step <= timedelta(0) or step > _MAX_STEP:
        return
    hours = step.total_seconds() / 3600
    heat = reading.total_heat_power
    if heat is not None:
        state.heat_wh += max(0.0, heat) * hours
    state.hp_wh += max(0.0, reading.heat_power or 0.0) * hours
    boiler = max(0.0, reading.boiler_heat_power or 0.0) * hours
    state.boiler_wh += boiler
    if len(state.boiler_by_hour) != 24:
        state.boiler_by_hour = [0.0] * 24
    state.boiler_by_hour[now.hour] += boiler
    state.elec_wh += max(0.0, reading.electric_power or 0.0) * hours
    if running:
        state.run_seconds += step.total_seconds()
        alone = reading.mode in HEAT_PUMP_ALONE_MODES if reading.mode is not None else boiler <= 0
        if alone and reading.supply_temp is not None:
            state.supply_kh += reading.supply_temp * hours
            state.supply_hours += hours
    if outdoor is not None:
        state.outdoor_kh += outdoor * hours
        state.hours += hours
    if indoor is not None:
        state.indoor_kh += indoor * hours
        state.indoor_hours += hours
    if heat is not None and indoor is not None and outdoor is not None:
        state.degree_hours += (indoor - outdoor) * hours


def update_heat_loss(
    state: HeatLossState,
    now: datetime,
    heat_power_w: float | None,
    indoor: float | None,
    outdoor: float | None,
) -> None:
    """Heat loss only (total heat power in W); see ``update_daily``."""
    update_daily(state, now, HeatSourceReading(heat_power=heat_power_w), indoor, outdoor)


def today_w_per_k(state: HeatLossState) -> float | None:
    """Running estimate for today (None until enough data)."""
    if state.degree_hours < _MIN_DEGREE_HOURS_TODAY:
        return None
    return round(state.heat_wh / state.degree_hours, 1)


def yesterday_record(state: HeatLossState) -> dict[str, Any] | None:
    """The last finished day, if it was yesterday."""
    if not state.history or state.day is None:
        return None
    last = state.history[-1]
    return last if last.get("date") == (state.day - timedelta(days=1)).isoformat() else None
