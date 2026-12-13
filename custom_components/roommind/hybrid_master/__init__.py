"""Hybrid Master orchestration layer for RoomMind."""

from __future__ import annotations

import logging
import time
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from homeassistant.core import HomeAssistant

from ..const import DEFAULT_OUTDOOR_HEATING_MAX, DOMAIN, make_roommind_context
from ..utils.device_utils import get_trv_eids
from .circulation import (
    CirculationAction,
    CirculationState,
    evaluate_circulation,
    read_trv_flow,
    release_all,
)
from .demand import DemandEvaluationResult, evaluate_trv_demand_groups
from .escalation import (
    EscalationContext,
    EscalationResult,
    EscalationState,
    evaluate_escalation,
    remember_written_target,
)
from .heat_source import (
    QUATT_PLATFORM,
    HeatLossState,
    HeatSourceReading,
    discover_quatt_entities,
    flow_too_low,
    read_heat_source,
    today_w_per_k,
    update_daily,
    yesterday_record,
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
from .room_demand import RoomDemandResult, evaluate_room_demand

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
        self.circulation = CirculationState()
        self.heat_loss = HeatLossState()
        # Quatt entities by role (heat_source.py), refreshed now and then from the registry.
        self._quatt_entities: dict[str, str] = {}
        self._quatt_checked_at: float | None = None
        # TRVs that are devices of a RoomMind room (from the last cycle's room config).
        self._room_trvs: set[str] = set()
        self._flow_low = False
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
            self.state, self.circulation, self.heat_loss = await self._state_store.async_load()

    def _save_state(self) -> None:
        if self._state_store is not None:
            self._state_store.schedule_save(self.state, self.circulation, self.heat_loss)

    # ---- heat source (heat_source.py) -------------------------------------------------------

    _QUATT_RECHECK_SECONDS = 600

    def quatt_entities(self) -> dict[str, str]:
        """Quatt entities by role; empty unless the driver is Quatt CiC and the integration is there."""
        if self.config.heat_source_driver != "quatt_cic" or not isinstance(self.hass, HomeAssistant):
            return self._quatt_entities if self.config.heat_source_driver == "quatt_cic" else {}
        now = time.monotonic()
        if self._quatt_checked_at is None or now - self._quatt_checked_at > self._QUATT_RECHECK_SECONDS:
            from homeassistant.helpers import entity_registry as er

            registry = er.async_get(self.hass)
            entries = [
                (e.entity_id, e.platform, e.unique_id)
                for e in registry.entities.values()
                if e.platform == QUATT_PLATFORM
            ]
            self._quatt_entities = discover_quatt_entities(entries)
            self._quatt_checked_at = now
        return self._quatt_entities

    def read_heat_source(self) -> HeatSourceReading | None:
        entities = self.quatt_entities()
        if not entities:
            return None
        return read_heat_source(self.hass.states.get, entities)

    # ---- circulation (circulation.py) --------------------------------------------------------

    def _circulation_wanted(self) -> bool:
        """Heat pump modes need flow; boiler only does not."""
        return bool(self.config.circulation.trvs) and self.config.system_mode != "boiler_only"

    def _circulation_missing(self) -> bool:
        """A heat pump mode without circulation TRVs: not safe to run live."""
        return self.config.system_mode != "boiler_only" and not self.config.circulation.trvs

    async def _async_call(self, service: str, data: dict[str, Any], errors: list[str]) -> None:
        """Call a climate service as RoomMind; failures are logged and reported, never swallowed.

        The RoomMind context tells RoomMind's device setpoint tracker that the change is its own,
        so a circulation TRV that is a room device never turns into a manual override.
        """
        try:
            await self.hass.services.async_call(
                "climate", service, data, blocking=False, context=make_roommind_context()
            )
        except Exception as err:  # noqa: BLE001 - reported in the decision and the log
            _LOGGER.error("Hybrid Master: climate.%s %s failed: %s", service, data.get("entity_id"), err)
            errors.append(f"{data.get('entity_id')}: {err}")

    async def _async_apply_circulation(self, action: CirculationAction, errors: list[str]) -> None:
        """Open or hand back circulation TRVs (dry-run: log only)."""
        prefix = "[dry-run] " if self.config.dry_run else ""
        for entity_id, setpoint, mode in action.releases:
            if entity_id in self._room_trvs:
                # RoomMind takes it back next cycle and writes the room's own setpoint.
                _LOGGER.info("%scirculation: hand %s back to its RoomMind room (%s)", prefix, entity_id, action.reason)
                continue
            _LOGGER.info(
                "%scirculation: give %s back (setpoint %s, mode %s; %s)",
                prefix,
                entity_id,
                setpoint,
                mode,
                action.reason,
            )
            if self.config.dry_run:
                continue
            if setpoint is not None:
                await self._async_call("set_temperature", {"entity_id": entity_id, "temperature": setpoint}, errors)
            if mode == "off":
                await self._async_call("set_hvac_mode", {"entity_id": entity_id, "hvac_mode": "off"}, errors)
        for entity_id, setpoint in action.opens:
            _LOGGER.info(
                "%scirculation: open %s fully (setpoint %s); radiators open: %s",
                prefix,
                entity_id,
                setpoint,
                len(action.others_open),
            )
            if self.config.dry_run:
                continue
            held = self.circulation.held.get(entity_id)
            if held is not None and held.restore_hvac_mode == "off":
                await self._async_call("set_hvac_mode", {"entity_id": entity_id, "hvac_mode": "heat"}, errors)
            await self._async_call("set_temperature", {"entity_id": entity_id, "temperature": setpoint}, errors)

    async def _async_release_circulation(self, errors: list[str]) -> None:
        """Hand every held circulation TRV back at once (layer off, boiler only, control off)."""
        action = release_all(self.circulation)
        if action is not None:
            await self._async_apply_circulation(action, errors)

    def held_valves(self) -> set[str]:
        """Circulation TRVs held open live; the coordinator keeps RoomMind's room control off them.

        Fork hook: added to the valve-protection exclusions in `coordinator._async_process_room`.
        Empty in dry-run, where nothing is held for real.
        """
        if self.config.dry_run or not self.config.enabled:
            return set()
        return set(self.circulation.held)

    async def _async_run_circulation(
        self, now: datetime, errors: list[str], heat_source: HeatSourceReading | None = None
    ) -> CirculationAction | None:
        if not self._circulation_wanted():
            await self._async_release_circulation(errors)
            return None
        cfg = self.config.circulation
        self._flow_low = flow_too_low(heat_source, cfg.min_flow_lph)
        if self._flow_low:
            # Flow check: too little water flows while the heat pump runs, keep one more open.
            cfg = replace(cfg, min_open=cfg.min_open + 1)
        candidates = [read_trv_flow(eid, self.hass.states.get(eid)) for eid in cfg.trvs]
        monitored_ids = {t for g in self.config.demand_groups for t in g.trvs} | set(self.config.master_zone_trvs)
        monitored = [read_trv_flow(eid, self.hass.states.get(eid)) for eid in sorted(monitored_ids - set(cfg.trvs))]
        action = evaluate_circulation(
            self.circulation, cfg, now, candidates, monitored, check_takeover=not self.config.dry_run
        )
        await self._async_apply_circulation(action, errors)
        return action

    def _circulation_metadata(self, action: CirculationAction | None) -> dict[str, Any]:
        circ = self.circulation
        return {
            "circulation_entities": list(circ.held),
            "circulation_reason": action.reason if action else "off",
            "circulation_radiators_open": len(action.others_open) if action else None,
            "circulation_min_open": self.config.circulation.min_open,
            "circulation_minutes_today": round(circ.open_seconds_today / 60, 1),
            "circulation_missing": self._circulation_missing(),
            "circulation_flow_low": self._flow_low,
            "circulation_room_devices": sorted(set(circ.held) & self._room_trvs),
        }

    def _track_heat_loss(self, now: datetime, reading: HeatSourceReading | None, outdoor: float | None = None) -> None:
        """Heat delivered vs. indoor (master's measurement) minus outdoor, per day."""
        if reading is None:
            return
        if outdoor is None:
            outdoor = self._read_numeric_entity(self.config.outdoor_temp_sensor)
        if outdoor is None:
            outdoor = reading.outdoor_temp
        update_daily(self.heat_loss, now, reading, self._read_master_measured_temp(), outdoor)

    def _heat_source_metadata(self, reading: HeatSourceReading | None) -> dict[str, Any]:
        return {
            "heat_source": reading.as_dict() if reading else None,
            "heat_loss_today": today_w_per_k(self.heat_loss),
            "heat_loss_yesterday": self.heat_loss.yesterday_w_per_k,
            "heat_delivered_yesterday_kwh": self.heat_loss.yesterday_heat_kwh,
            "heat_day_yesterday": yesterday_record(self.heat_loss),
            "heat_pump_starts_today": self.heat_loss.starts if reading is not None else None,
        }

    def heat_history(self) -> list[dict[str, Any]]:
        """Finished days (heat_source.py), oldest first, for the Analytics trend."""
        return list(self.heat_loss.history)

    def update_config(self, config: HybridMasterConfig) -> None:
        """Hot-reload configuration from RoomMind settings without losing state."""
        if config.heat_source_driver != self.config.heat_source_driver:
            self._quatt_checked_at = None  # look for the Quatt entities again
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
        rooms: dict[str, dict[str, Any]] | None = None,
        room_states: dict[str, dict[str, Any]] | None = None,
        outdoor_heating_max: float = DEFAULT_OUTDOOR_HEATING_MAX,
    ) -> HybridMasterDecision:
        """Evaluate secondary demand, compute escalation/boost, and sync actuators.

        ``rooms`` and ``room_states`` are RoomMind's room config and this cycle's room states:
        rooms RoomMind heats count as demand (room_demand.py), and their TRVs may serve as
        circulation TRVs. ``outdoor_heating_max`` is RoomMind's outdoor heating limit.
        """
        await self._async_restore_state()
        if rooms is not None:
            self._room_trvs = {eid for room in rooms.values() for eid in get_trv_eids(room.get("devices") or [])}
        # Dry-run writes nothing, so it also runs while RoomMind's climate control is off
        # (evaluation mode): that is exactly when you want to compare it with your setup.
        skip_reason = None
        if not self.config.enabled:
            skip_reason = "disabled"
        elif not self.config.master_thermostat:
            skip_reason = "no_master_thermostat"
        elif not climate_control_active and not self.config.dry_run:
            skip_reason = "climate_control_off"
        elif self._circulation_missing() and not self.config.dry_run:
            # A heat pump without a guaranteed open radiator: refuse to steer live.
            skip_reason = "circulation_required"
        if skip_reason:
            skip_errors: list[str] = []
            await self._async_release_circulation(skip_errors)
            skip_reading = self.read_heat_source() if self.config.enabled else None
            self._track_heat_loss(now or datetime.now(UTC), skip_reading)
            decision = HybridMasterDecision(
                active=False,
                reason=skip_reason,
                metadata={
                    "errors": skip_errors,
                    **self._circulation_metadata(None),
                    **self._heat_source_metadata(skip_reading),
                },
            )
            self.last_decision = decision
            self._save_state()
            return decision

        eval_now = now or datetime.now(UTC)

        circulation_errors: list[str] = []
        heat_source = self.read_heat_source()
        circulation_action = await self._async_run_circulation(eval_now, circulation_errors, heat_source)
        held = set(self.circulation.held)

        room_demand: RoomDemandResult = evaluate_room_demand(
            rooms,
            room_states,
            self.config.room_demand,
            climate_control_active=climate_control_active,
            exclude_trvs=held,
            outdoor_heating_max=outdoor_heating_max,
        )
        demand: DemandEvaluationResult = evaluate_trv_demand_groups(
            self.hass,
            self.config.demand_groups,
            max_room_target=self.config.escalation.max_room_target,
            exclude=held | room_demand.covered_trvs,
        )
        demand = _merge_room_demand(demand, room_demand)

        outdoor_temp = self._read_numeric_entity(self.config.outdoor_temp_sensor)
        if outdoor_temp is None and heat_source is not None:
            outdoor_temp = heat_source.outdoor_temp
        if outdoor_temp is None:
            outdoor_temp = fallback_outdoor_temp

        season = self._read_string_entity(self.config.season_sensor)
        is_home = self._read_presence()
        current_master_sp = self._read_master_setpoint()

        eco_cfg = self.config.economic_boost
        cop = self._read_numeric_entity(eco_cfg.cop_sensor) if eco_cfg.enabled else None
        gas_price = self._read_numeric_entity(eco_cfg.gas_price_sensor) if eco_cfg.enabled else None
        elec_price = self._read_numeric_entity(eco_cfg.electricity_price_sensor) if eco_cfg.enabled else None
        if eco_cfg.enabled and heat_source is not None:
            # Not set explicitly: take them from the Quatt integration.
            cop = cop if eco_cfg.cop_sensor else heat_source.cop
            gas_price = gas_price if eco_cfg.gas_price_sensor else heat_source.gas_price
            if not eco_cfg.electricity_price_sensor:
                elec_price = heat_source.electricity_price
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
        self._track_heat_loss(eval_now, heat_source, outdoor_temp)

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
                "demanding_rooms": room_demand.demanding_rooms,
                "room_power": room_demand.room_power,
                "ignored_entities": demand.ignored_entities,
                "measured_temp": ctx.measured_temp,
                "target_mode": self.config.escalation.target_mode,
                "throttled": esc.throttled,
                "master_updated": sync.master_updated,
                "trvs_updated": sync.trvs_updated,
                "errors": [*sync.errors, *circulation_errors],
                **self._circulation_metadata(circulation_action),
                **self._heat_source_metadata(heat_source),
            },
        )
        self.last_decision = decision
        self._save_state()
        return decision


def _merge_room_demand(demand: DemandEvaluationResult, rooms: RoomDemandResult) -> DemandEvaluationResult:
    """Demand groups (threshold rule) plus the rooms RoomMind heats."""
    if rooms.any_demand:
        demand.any_demand = True
        demand.active_group_names.append("roommind_rooms")
    for eid in rooms.demanding_entities:
        if eid not in demand.demanding_entities:
            demand.demanding_entities.append(eid)
    targets = [t for t in (demand.highest_secondary_target, rooms.highest_target) if t is not None]
    demand.highest_secondary_target = max(targets) if targets else None
    return demand
