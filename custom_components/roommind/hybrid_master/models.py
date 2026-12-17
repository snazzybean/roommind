"""Data models and configuration types for the Hybrid Master layer."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from .radiators import RadiatorConfig

SystemMode = Literal["hybrid_heat_pump", "heat_pump_only", "boiler_only"]
HeatSourceDriver = Literal["generic", "quatt_cic", "openquatt"]
GasPriceUnit = Literal["eur_per_m3", "eur_per_kwh"]
# basis_step: master target = basis setpoint + step.
# measured_step: master target = measured master-zone temperature + step, rounded to 0.5 and
# ratcheting (rises freely, falls only when it is more than step + 0.5 above the measurement).
TargetMode = Literal["basis_step", "measured_step"]


def parse_float(value: Any) -> float | None:
    """Safely parse a float from state/config, rejecting bool, NaN, and inf."""
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if parsed != parsed or parsed in (float("inf"), float("-inf")):
        return None
    return parsed


@dataclass
class DemandGroupConfig:
    """Configuration for a secondary TRV demand group."""

    name: str
    delta: float
    trvs: list[str] = field(default_factory=list)


@dataclass
class EscalationConfig:
    """Escalation and timing parameters for master thermostat control."""

    min_secondary_target: float = 18.0
    debounce_start_minutes: int = 5
    debounce_stop_minutes: int = 5
    presence_home_delay_minutes: int = 2
    presence_away_delay_minutes: int = 5
    base_step: float = 0.5
    boost_step: float = 1.0
    frost_temp_threshold: float = 0.0
    frost_boost_delay_minutes: int = 30
    winter_boost_delay_minutes: int = 90
    max_offset_above_basis: float = 2.0
    max_master_target: float = 22.5
    target_mode: TargetMode = "basis_step"
    # Put the master back on its basis setpoint once demand has stopped (after the stop delay).
    return_to_basis: bool = True
    # TRV setpoints above this (boost / fully open, e.g. 35 °C) are ignored for demand.
    max_room_target: float = 25.0
    # Minimum minutes between two changes of the raised target (return to basis is immediate).
    min_change_minutes: int = 5
    # Most setpoint writes to the master thermostat per day (cloud API quota, e.g. Tado);
    # a raise past it is held back, a return to basis always goes out. 0 = no limit.
    max_master_writes_per_day: int = 0


@dataclass
class EconomicBoostConfig:
    """Optional hybrid gas-vs-electric economic boost settings."""

    enabled: bool = False
    min_cop_threshold: float = 2.5
    cop_hysteresis: float = 0.2
    max_economic_boost_target: float | None = None
    cop_sensor: str | None = None
    electricity_price_sensor: str | None = None
    gas_price_sensor: str | None = None
    gas_price_unit: GasPriceUnit = "eur_per_m3"
    gas_kwh_per_m3: float = 9.77
    boiler_efficiency: float = 0.95


@dataclass
class CirculationConfig:
    """Keep at least one radiator open for the heat pump (circulation.py)."""

    # Circulation TRVs in order of preference; empty = feature off.
    trvs: list[str] = field(default_factory=list)
    # No radiator open for this long: open a circulation TRV.
    open_delay_minutes: int = 5
    # Enough other radiators open for this long: give circulation TRVs their setpoint back.
    close_delay_minutes: int = 5
    # At least this many radiators must be open (circulation TRVs fill the gap).
    min_open: int = 2
    # Flow check (heat_source.py): while the heat pump runs and the measured flow stays below
    # this many litres per hour, one more radiator is kept open. 0 = off.
    min_flow_lph: int = 0
    # Hold circulation TRVs only while the heat source heats or is about to (master thermostat
    # heating, Hybrid Master raising, Quatt heating or pumping); otherwise hand them back.
    only_while_heating: bool = True
    # Setpoint a circulation TRV is opened to; None = the TRV's own maximum (fully open).
    open_setpoint: float | None = None
    # Among the circulation TRVs, open those whose RoomMind room is furthest below its target
    # first, and swap a held one whose room got too warm for a colder one.
    prefer_cold_rooms: bool = True


@dataclass
class RoomDemandConfig:
    """Heat demand from the rooms RoomMind controls (room_demand.py)."""

    enabled: bool = True
    # A heating room counts once its heating power (0-100 %) reaches this.
    min_power: int = 10
    # Areas whose heat demand Hybrid Master ignores (e.g. the master's own room).
    exclude_rooms: list[str] = field(default_factory=list)
    # Rooms must ask together before they count: at least this many rooms heat with their TRVs,
    # or their heating power adds up to ``min_total_power`` (sum of % per room; 0 = off).
    min_rooms: int = 1
    min_total_power: int = 0


@dataclass
class HybridMasterConfig:
    """Top-level configuration for the Hybrid Master layer."""

    enabled: bool = False
    dry_run: bool = False
    system_mode: SystemMode = "hybrid_heat_pump"
    heat_pump_capacity_kw: float = 8.0
    heat_source_driver: HeatSourceDriver = "quatt_cic"
    master_thermostat: str | None = None
    presence_entity: str | None = None
    outdoor_temp_sensor: str | None = None
    season_sensor: str | None = None
    # Shown next to Hybrid Master in the Analytics chart (e.g. the template helper it replaces).
    compare_entity: str | None = None
    master_zone_trvs: list[str] = field(default_factory=list)
    demand_groups: list[DemandGroupConfig] = field(default_factory=list)
    escalation: EscalationConfig = field(default_factory=EscalationConfig)
    economic_boost: EconomicBoostConfig = field(default_factory=EconomicBoostConfig)
    circulation: CirculationConfig = field(default_factory=CirculationConfig)
    room_demand: RoomDemandConfig = field(default_factory=RoomDemandConfig)
    # Radiator per TRV, optional (radiators.py): for the energy-saving insights only.
    radiators: list[RadiatorConfig] = field(default_factory=list)

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> HybridMasterConfig:
        """Build a typed HybridMasterConfig from a RoomMind settings dictionary."""
        if not raw or not isinstance(raw, dict):
            return cls(enabled=False)

        esc_raw = raw.get("escalation") or {}
        eco_raw = raw.get("economic_boost") or {}
        groups_raw = raw.get("demand_groups") or []

        demand_groups = [
            DemandGroupConfig(
                name=str(g.get("name", f"group_{idx}")),
                delta=float(g.get("delta", 0.5)),
                trvs=[str(t) for t in (g.get("trvs") or []) if t],
            )
            for idx, g in enumerate(groups_raw)
            if isinstance(g, dict)
        ]

        escalation = EscalationConfig(
            min_secondary_target=float(esc_raw.get("min_secondary_target", 18.0)),
            debounce_start_minutes=int(esc_raw.get("debounce_start_minutes", 5)),
            debounce_stop_minutes=int(esc_raw.get("debounce_stop_minutes", 5)),
            presence_home_delay_minutes=int(esc_raw.get("presence_home_delay_minutes", 2)),
            presence_away_delay_minutes=int(esc_raw.get("presence_away_delay_minutes", 5)),
            base_step=float(esc_raw.get("base_step", 0.5)),
            boost_step=float(esc_raw.get("boost_step", 1.0)),
            frost_temp_threshold=float(esc_raw.get("frost_temp_threshold", 0.0)),
            frost_boost_delay_minutes=int(esc_raw.get("frost_boost_delay_minutes", 30)),
            winter_boost_delay_minutes=int(esc_raw.get("winter_boost_delay_minutes", 90)),
            max_offset_above_basis=float(esc_raw.get("max_offset_above_basis", 2.0)),
            max_master_target=float(esc_raw.get("max_master_target", 22.5)),
            target_mode=esc_raw.get("target_mode", "basis_step"),
            return_to_basis=bool(esc_raw.get("return_to_basis", True)),
            max_room_target=float(esc_raw.get("max_room_target", 25.0)),
            min_change_minutes=int(esc_raw.get("min_change_minutes", 5)),
            max_master_writes_per_day=int(esc_raw.get("max_master_writes_per_day", 0)),
        )

        max_eco_target = parse_float(eco_raw.get("max_economic_boost_target"))
        economic_boost = EconomicBoostConfig(
            enabled=bool(eco_raw.get("enabled", False)),
            min_cop_threshold=float(eco_raw.get("min_cop_threshold", 2.5)),
            cop_hysteresis=float(eco_raw.get("cop_hysteresis", 0.2)),
            max_economic_boost_target=max_eco_target,
            cop_sensor=eco_raw.get("cop_sensor") or None,
            electricity_price_sensor=eco_raw.get("electricity_price_sensor") or None,
            gas_price_sensor=eco_raw.get("gas_price_sensor") or None,
            gas_price_unit=eco_raw.get("gas_price_unit", "eur_per_m3"),
            gas_kwh_per_m3=float(eco_raw.get("gas_kwh_per_m3", 9.77)),
            boiler_efficiency=float(eco_raw.get("boiler_efficiency", 0.95)),
        )

        circ_raw = raw.get("circulation") or {}
        circulation = CirculationConfig(
            trvs=[str(t) for t in (circ_raw.get("trvs") or []) if t],
            open_delay_minutes=int(circ_raw.get("open_delay_minutes", 5)),
            close_delay_minutes=int(circ_raw.get("close_delay_minutes", 5)),
            min_open=int(circ_raw.get("min_open", 2)),
            min_flow_lph=int(circ_raw.get("min_flow_lph", 0)),
            only_while_heating=bool(circ_raw.get("only_while_heating", True)),
            open_setpoint=parse_float(circ_raw.get("open_setpoint")),
            prefer_cold_rooms=bool(circ_raw.get("prefer_cold_rooms", True)),
        )
        room_raw = raw.get("room_demand") or {}
        room_demand = RoomDemandConfig(
            enabled=bool(room_raw.get("enabled", True)),
            min_power=int(room_raw.get("min_power", 10)),
            exclude_rooms=[str(a) for a in (room_raw.get("exclude_rooms") or []) if a],
            min_rooms=int(room_raw.get("min_rooms", 1)),
            min_total_power=int(room_raw.get("min_total_power", 0)),
        )

        return cls(
            enabled=bool(raw.get("enabled", False)),
            dry_run=bool(raw.get("dry_run", False)),
            system_mode=raw.get("system_mode", "hybrid_heat_pump"),
            heat_pump_capacity_kw=float(raw.get("heat_pump_capacity_kw", 8.0)),
            heat_source_driver=raw.get("heat_source_driver", "quatt_cic"),
            master_thermostat=raw.get("master_thermostat") or None,
            presence_entity=raw.get("presence_entity") or None,
            outdoor_temp_sensor=raw.get("outdoor_temp_sensor") or None,
            season_sensor=raw.get("season_sensor") or None,
            compare_entity=raw.get("compare_entity") or None,
            master_zone_trvs=[str(t) for t in (raw.get("master_zone_trvs") or []) if t],
            demand_groups=demand_groups,
            escalation=escalation,
            economic_boost=economic_boost,
            circulation=circulation,
            room_demand=room_demand,
            radiators=[r for r in map(RadiatorConfig.from_dict, raw.get("radiators") or []) if r is not None],
        )


@dataclass
class HybridMasterDecision:
    """Output actions and diagnostics computed for a single evaluation cycle."""

    active: bool = False
    economic_boost_active: bool = False
    reason: str = "idle"
    master_target: float | None = None
    master_zone_trv_target: float | None = None
    step_size: float = 0.5
    tado_basis: float | None = None
    highest_secondary_target: float | None = None
    demanding_entities: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
