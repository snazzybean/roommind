"""Hybrid Master orchestration layer for RoomMind."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

SystemMode = Literal["hybrid_heat_pump", "heat_pump_only", "boiler_only"]
HeatSourceDriver = Literal["generic", "quatt_cic", "openquatt"]
GasPriceUnit = Literal["eur_per_m3", "eur_per_kwh"]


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
class HybridMasterConfig:
    """Top-level configuration for the Hybrid Master layer."""

    enabled: bool = False
    system_mode: SystemMode = "hybrid_heat_pump"
    heat_pump_capacity_kw: float = 8.0
    heat_source_driver: HeatSourceDriver = "quatt_cic"
    master_thermostat: str | None = None
    presence_entity: str | None = None
    outdoor_temp_sensor: str | None = None
    season_sensor: str | None = None
    master_zone_trvs: list[str] = field(default_factory=list)
    demand_groups: list[DemandGroupConfig] = field(default_factory=list)
    escalation: EscalationConfig = field(default_factory=EscalationConfig)
    economic_boost: EconomicBoostConfig = field(default_factory=EconomicBoostConfig)


@dataclass
class HybridMasterDecision:
    """Output actions computed for a single evaluation cycle."""

    active: bool = False
    economic_boost_active: bool = False
    reason: str = "idle"
    master_target: float | None = None
    master_zone_trv_target: float | None = None
    step_size: float = 0.5
    highest_secondary_target: float | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class HybridMasterManager:
    """Coordinates demand evaluation, escalation state, and master/TRV sync."""

    def __init__(self, hass: Any, config: HybridMasterConfig) -> None:
        self.hass = hass
        self.config = config
        self.tado_basis: float | None = None
        self.last_written_master_target: float | None = None
        self.last_written_at: datetime | None = None
        self.demand_active_since: datetime | None = None
        self.demand_cleared_since: datetime | None = None
        self.home_since: datetime | None = None
        self.away_since: datetime | None = None
        self._economic_boost_latched: bool = False

    async def async_evaluate_and_apply(self, now: datetime | None = None) -> HybridMasterDecision:
        """Evaluate demand and state transitions, then apply actuator updates."""
        if not self.config.enabled or not self.config.master_thermostat:
            return HybridMasterDecision(active=False, reason="disabled")

        # Deeper sub-modules (demand.py, escalation.py, master_sync.py) will be
        # plugged in step-by-step in the next turns.
        return HybridMasterDecision(active=False, reason="pending_submodules")
