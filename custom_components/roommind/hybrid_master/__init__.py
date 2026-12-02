"""Hybrid Master orchestration layer for RoomMind."""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from typing import Any

from homeassistant.core import HomeAssistant

from ..const import DOMAIN
from .demand import DemandEvaluationResult, evaluate_trv_demand_groups
from .escalation import (
    EscalationContext,
    EscalationResult,
    EscalationState,
    evaluate_escalation,
    remember_written_target,
)
from .master_sync import SyncResult, async_sync_master_and_trvs
from .models import (
    DemandGroupConfig,
    EconomicBoostConfig,
    EscalationConfig,
    GasPriceUnit,
    HeatSourceDriver,
    HybridMasterConfig,
    HybridMasterDecision,
    SystemMode,
    parse_float,
)
from .persistence import EscalationStateStore

_LOGGER = logging.getLogger(__name__)
_UNAVAILABLE_STATES = {"unavailable", "unknown", "none", ""}

__all__ = [
    "DemandGroupConfig",
    "EconomicBoostConfig",
    "EscalationConfig",
    "GasPriceUnit",
    "HeatSourceDriver",
    "HybridMasterConfig",
    "HybridMasterDecision",
    "HybridMasterManager",
    "SystemMode",
]


class HybridMasterManager:
    """Coordinates demand evaluation, escalation state, and master/TRV sync."""

    def __init__(
        self,
        hass: Any,
        config: HybridMasterConfig | None = None,
        state_store: Any | None = None,
    ) -> None:
        self.hass = hass
        self.config = config or HybridMasterConfig(enabled=False)
        self.state = EscalationState()
        self.last_decision: HybridMasterDecision = HybridMasterDecision()
        # Escalation state survives restarts (persistence.py); only with a real Home Assistant.
        self._state_store = state_store
        if self._state_store is None and isinstance(hass, HomeAssistant):
            self._state_store = EscalationStateStore(hass, DOMAIN)
        self._state_restored = False

    async def _async_restore_state(self) -> None:
        """Load the saved escalation state once, before the first evaluation."""
        if self._state_restored:
            return
        self._state_restored = True
        if self._state_store is not None:
            self.state = await self._state_store.async_load()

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
        return parse_float(getattr(st, "state", None))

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
        sp = parse_float(attrs.get("temperature"))
        if sp is not None:
            return sp
        return parse_float(attrs.get("target_temp_low"))

    def _read_master_measured_temp(self) -> float | None:
        """Read the temperature measured by the master thermostat (`current_temperature`)."""
        if not self.config.master_thermostat or self.hass is None:
            return None
        st = self.hass.states.get(self.config.master_thermostat)
        if st is None or str(getattr(st, "state", "")).lower() in _UNAVAILABLE_STATES:
            return None
        return parse_float((getattr(st, "attributes", {}) or {}).get("current_temperature"))

    async def async_evaluate_and_apply(
        self,
        *,
        now: datetime | None = None,
        fallback_outdoor_temp: float | None = None,
        price_signal: Any | None = None,
        climate_control_active: bool = True,
    ) -> HybridMasterDecision:
        """Evaluate secondary demand, compute escalation/boost, and sync actuators."""
        await self._async_restore_state()
        # Dry-run writes nothing, so it also runs while RoomMind's climate control is off
        # (evaluation mode): that is exactly when you want to compare it with your setup.
        skip_reason = None
        if not self.config.enabled:
            skip_reason = "disabled"
        elif not self.config.master_thermostat:
            skip_reason = "no_master_thermostat"
        elif not climate_control_active and not self.config.dry_run:
            skip_reason = "climate_control_off"
        if skip_reason:
            decision = HybridMasterDecision(active=False, reason=skip_reason)
            self.last_decision = decision
            return decision

        eval_now = now or datetime.now(UTC)

        demand: DemandEvaluationResult = evaluate_trv_demand_groups(
            self.hass,
            self.config.demand_groups,
            max_room_target=self.config.escalation.max_room_target,
        )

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
                elec_price = parse_float(price_signal.price_at(time.time()))
            except Exception:  # noqa: BLE001
                elec_price = None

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
            measured_temp=self._read_master_measured_temp(),
        )
        esc: EscalationResult = evaluate_escalation(self.state, ctx)

        sync: SyncResult = await async_sync_master_and_trvs(
            self.hass,
            master_thermostat=self.config.master_thermostat,
            master_zone_trvs=self.config.master_zone_trvs,
            desired_master_target=esc.master_target,
            hold_master_zone_trvs=esc.hold_master_zone_trvs,
            tado_basis=esc.tado_basis,
            min_secondary_target=self.config.escalation.min_secondary_target,
            dry_run=self.config.dry_run,
        )

        # In dry-run nothing was written, so there is no own echo to ignore next cycle.
        if sync.master_updated and sync.master_target_sent is not None and not self.config.dry_run:
            self.state.last_written_target = sync.master_target_sent
            self.state.last_written_at = eval_now
            remember_written_target(self.state, sync.master_target_sent)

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
                "dry_run": self.config.dry_run,
                "system_mode": self.config.system_mode,
                "heat_pump_capacity_kw": self.config.heat_pump_capacity_kw,
                "heat_source_driver": self.config.heat_source_driver,
                "active_groups": demand.active_group_names,
                "ignored_entities": demand.ignored_entities,
                "measured_temp": ctx.measured_temp,
                "target_mode": self.config.escalation.target_mode,
                "throttled": esc.throttled,
                "master_updated": sync.master_updated,
                "trvs_updated": sync.trvs_updated,
                "errors": sync.errors,
            },
        )
        self.last_decision = decision
        if self._state_store is not None:
            self._state_store.schedule_save(self.state)
        return decision
