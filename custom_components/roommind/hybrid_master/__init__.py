"""Hybrid Master orchestration layer for RoomMind."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal

from .demand import DemandEvaluationResult, evaluate_trv_demand_groups
from .escalation import EscalationContext, EscalationResult, EscalationState, evaluate_escalation
from .master_sync import SyncResult, async_sync_master_and_trvs

_LOGGER = logging.getLogger(__name__)
_UNAVAILABLE_STATES = {"unavailable", "unknown", "none", ""}

SystemMode = Literal["hybrid_heat_pump", "heat_pump_only", "boiler_only"]
HeatSourceDriver = Literal["generic", "quatt_cic", "openquatt"]
GasPriceUnit = Literal["eur_per_m3", "eur_per_kwh"]


def _parse_float(value: Any) -> float | None:
    """Safely parse a float from state/config, rejecting bool/NaN/inf."""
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
        )

        max_eco_target = _parse_float(eco_raw.get("max_economic_boost_target"))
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

        return cls(
            enabled=bool(raw.get("enabled", False)),
            system_mode=raw.get("system_mode", "hybrid_heat_pump"),
            heat_pump_capacity_kw=float(raw.get("heat_pump_capacity_kw", 8.0)),
            heat_source_driver=raw.get("heat_source_driver", "quatt_cic"),
            master_thermostat=raw.get("master_thermostat") or None,
            presence_entity=raw.get("presence_entity") or None,
            outdoor_temp_sensor=raw.get("outdoor_temp_sensor") or None,
            season_sensor=raw.get("season_sensor") or None,
            master_zone_trvs=[str(t) for t in (raw.get("master_zone_trvs") or []) if t],
            demand_groups=demand_groups,
            escalation=escalation,
            economic_boost=economic_boost,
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


class HybridMasterManager:
    """Coordinates demand evaluation, escalation state, and master/TRV sync."""

    def __init__(self, hass: Any, config: HybridMasterConfig | None = None) -> None:
        self.hass = hass
        self.config = config or HybridMasterConfig(enabled=False)
        self.state = EscalationState()
        self.last_decision: HybridMasterDecision = HybridMasterDecision()

    def update_config(self, config: HybridMasterConfig) -> None:
        """Hot-reload configuration from RoomMind settings without losing state."""
        self.config = config

    def _read_numeric_entity(self, entity_id: str | None) -> float | None:
        """Read a numeric state value from Home Assistant safely."""
        if not entity_id or self.hass is None:
            return None
        st = self.hass.states.get(entity_id)
        if st is None or str(getattr(st, "state", "")).lower() in _UNAVAILABLE_STATES:
            return None
        return _parse_float(getattr(st, "state", None))

    def _read_string_entity(self, entity_id: str | None) -> str | None:
        """Read a string state value (such as season) from Home Assistant safely."""
        if not entity_id or self.hass is None:
            return None
        st = self.hass.states.get(entity_id)
        if st is None or str(getattr(st, "state", "")).lower() in _UNAVAILABLE_STATES:
            return None
        return str(getattr(st, "state", ""))

    def _read_presence(self) -> bool | None:
        """Return True if home, False if away, or None if no presence entity is set."""
        if not self.config.presence_entity or self.hass is None:
            return None
        st = self.hass.states.get(self.config.presence_entity)
        if st is None or str(getattr(st, "state", "")).lower() in _UNAVAILABLE_STATES:
            return None
        val = str(getattr(st, "state", "")).lower()
        return val in {"on", "home", "true", "1"}

    def _read_master_setpoint(self) -> float | None:
        """Read current setpoint of the configured master thermostat."""
        if not self.config.master_thermostat or self.hass is None:
            return None
        st = self.hass.states.get(self.config.master_thermostat)
        if st is None or str(getattr(st, "state", "")).lower() in _UNAVAILABLE_STATES:
            return None
        attrs = getattr(st, "attributes", {}) or {}
        sp = _parse_float(attrs.get("temperature"))
        if sp is not None:
            return sp
        return _parse_float(attrs.get("target_temp_low"))

    async def async_evaluate_and_apply(
        self,
        *,
        now: datetime | None = None,
        fallback_outdoor_temp: float | None = None,
        price_signal: Any | None = None,
        climate_control_active: bool = True,
    ) -> HybridMasterDecision:
        """Evaluate secondary demand, compute escalation/boost, and sync actuators."""
        if not self.config.enabled or not self.config.master_thermostat or not climate_control_active:
            decision = HybridMasterDecision(active=False, reason="disabled")
            self.last_decision = decision
            return decision

        eval_now = now or datetime.now(timezone.utc)

        # 1. Evaluate secondary TRV demand groups.
        demand: DemandEvaluationResult = evaluate_trv_demand_groups(
            self.hass,
            self.config.demand_groups,
        )

        # 2. Gather environment, presence, and optional hybrid price/COP telemetry.
        outdoor_temp = self._read_numeric_entity(self.config.outdoor_temp_sensor)
        if outdoor_temp is None:
            outdoor_temp = fallback_outdoor_temp

        season = self._read_string_entity(self.config.season_sensor)
        is_home = self._read_presence()
        current_master_sp = self._read_master_setpoint()

        eco_cfg = self.config.economic_boost
        cop = self._read_numeric_entity(eco_cfg.cop_sensor) if eco_cfg.enabled else None
        gas_price = self._read_numeric_entity(eco_cfg.gas_price_sensor) if eco_cfg.enabled else None
        elec_price = self._read_numeric_entity(eco_cfg.electricity_price_sensor) if eco_cfg.enabled else None
        if elec_price is None and eco_cfg.enabled and price_signal is not None:
            try:
                elec_price = _parse_float(price_signal.price_at(time.time()))
            except Exception:  # noqa: BLE001
                elec_price = None

        # 3. Run escalation & economic boost state machine.
        ctx = EscalationContext(
            now=eval_now,
            system_mode=self.config.system_mode,
            has_demand=demand.any_demand,
            highest_secondary_target=demand.highest_secondary_target,
            current_master_setpoint=current_master_sp,
            outdoor_temp=outdoor_temp,
            season=season,
            is_home=is_home,
            escalation_cfg=self.config.escalation,
            economic_cfg=eco_cfg,
            cop=cop,
            electricity_price_eur_kwh=elec_price,
            gas_price_raw=gas_price,
        )
        esc: EscalationResult = evaluate_escalation(self.state, ctx)

        # 4. Sync master thermostat and master-zone TRVs.
        sync: SyncResult = await async_sync_master_and_trvs(
            self.hass,
            master_thermostat=self.config.master_thermostat,
            master_zone_trvs=self.config.master_zone_trvs,
            desired_master_target=esc.master_target,
            hold_master_zone_trvs=esc.hold_master_zone_trvs,
            tado_basis=esc.tado_basis,
            min_secondary_target=self.config.escalation.min_secondary_target,
        )

        if sync.master_updated and sync.master_target_sent is not None:
            self.state.last_written_target = sync.master_target_sent
            self.state.last_written_at = eval_now

        decision = HybridMasterDecision(
            active=esc.active,
            economic_boost_active=esc.economic_boost_active,
            reason=esc.reason,
            master_target=esc.master_target,
            master_zone_trv_target=sync.trv_target_sent,
            step_size=esc.step_size,
            tado_basis=esc.tado_basis,
            highest_secondary_target=demand.highest_secondary_target,
            demanding_entities=demand.demanding_entities,
            metadata={
                "system_mode": self.config.system_mode,
                "heat_pump_capacity_kw": self.config.heat_pump_capacity_kw,
                "heat_source_driver": self.config.heat_source_driver,
                "active_groups": demand.active_group_names,
                "master_updated": sync.master_updated,
                "trvs_updated": sync.trvs_updated,
                "errors": sync.errors,
            },
        )
        self.last_decision = decision
        return decision
