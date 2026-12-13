"""Hybrid Master orchestration layer for RoomMind."""

from __future__ import annotations

import logging
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from homeassistant.core import HomeAssistant

from ..const import DEFAULT_OUTDOOR_HEATING_MAX, DOMAIN, ROOMMIND_CONTEXT_ID, make_roommind_context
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
    HEAT_REQUEST_MODES,
    PUMP_MODES,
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
from .write_guard import WriteGuard

_LOGGER = logging.getLogger(__name__)
_UNAVAILABLE_STATES = {"unavailable", "unknown", "none", ""}
# Why the layer does not steer; with these it puts a raised master back on its basis first.
_RESTORE_BASIS_REASONS = {"disabled", "climate_control_off", "circulation_required"}
_TOLERANCE = 0.15
# Log a write by another controller the first time and then every this many times.
_FOREIGN_LOG_EVERY = 10
_FOREIGN_FORGET = timedelta(hours=24)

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
        # Paced writes to the master and master-zone TRVs (write_guard.py).
        self.writes = WriteGuard()
        # Master-zone TRV setpoints this layer expects to read back, and writes by others.
        self._expected_trv: dict[str, float] = {}
        self.foreign_writes: dict[str, int] = {}
        self._foreign_last: dict[str, datetime] = {}
        # Last cycle's heating signal for the circulation (None = unknown).
        self._heating: bool | None = None
        # Room deficit (target - temperature, K) per TRV, from the last cycle's room states.
        self._trv_deficit: dict[str, float] = {}
        self.last_decision: HybridMasterDecision = HybridMasterDecision()
        # Escalation state survives restarts (persistence.py); only with a real Home Assistant.
        self._state_store = state_store
        if self._state_store is None and isinstance(hass, HomeAssistant):
            self._state_store = EscalationStateStore(hass, DOMAIN)
        self._state_restored = False

    async def async_prepare(self) -> None:
        """Load the saved state before RoomMind processes its rooms (fork hook in the coordinator).

        Without this, the first cycle after a restart ran the rooms while ``held_valves()`` was
        still empty: RoomMind wrote its own setpoint to held circulation TRVs, the takeover check
        released them and they opened again after the open delay.
        """
        await self._async_restore_state()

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
        heating = self._heating_expected(heat_source)
        self._heating = heating
        action = evaluate_circulation(
            self.circulation,
            cfg,
            now,
            candidates,
            monitored,
            check_takeover=not self.config.dry_run,
            heating=heating,
            deficits=self._trv_deficit,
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
            "circulation_heating": self._heating,
            "circulation_deficits": {eid: self._trv_deficit[eid] for eid in circ.held if eid in self._trv_deficit},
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

    def _writes_metadata(self) -> dict[str, Any]:
        return {
            **self.writes.as_dict(),
            "foreign_writes": dict(self.foreign_writes),
            "other_controller": bool(self.foreign_writes),
        }

    def heat_history(self) -> list[dict[str, Any]]:
        """Finished days (heat_source.py), oldest first, for the Analytics trend."""
        return list(self.heat_loss.history)

    # ---- heating signal and room deficits (circulation v2) ---------------------------------------

    def _heating_expected(self, heat_source: HeatSourceReading | None) -> bool | None:
        """The heat source heats or is about to; None when nothing tells either way."""
        known = False
        if self.state.escalated:
            return True  # this layer raises the master: heat will be asked for
        st = self.hass.states.get(self.config.master_thermostat) if self.config.master_thermostat else None
        action = str((getattr(st, "attributes", {}) or {}).get("hvac_action") or "").lower() if st else ""
        if action and action not in _UNAVAILABLE_STATES:
            known = True
            if action in {"heating", "preheating"}:
                return True
        if heat_source is not None and heat_source.mode is not None:
            known = True
            if heat_source.mode in HEAT_REQUEST_MODES or heat_source.mode in PUMP_MODES:
                return True
        return False if known else None

    def _update_deficits(
        self, rooms: dict[str, dict[str, Any]] | None, room_states: dict[str, dict[str, Any]] | None
    ) -> None:
        """Target minus temperature of each TRV's RoomMind room (larger = colder)."""
        deficits: dict[str, float] = {}
        for area_id, room in (rooms or {}).items():
            rs = (room_states or {}).get(area_id) or {}
            current = parse_float(rs.get("current_temp"))
            target = parse_float(rs.get("heat_target"))
            if target is None:
                target = parse_float(rs.get("target_temp"))
            if current is None or target is None:
                continue
            for eid in get_trv_eids(room.get("devices") or []):
                deficits[eid] = round(target - current, 2)
        self._trv_deficit = deficits

    def _check_foreign_writes(self) -> None:
        """A master-zone TRV set to something else, not by a person and not by RoomMind.

        That is another controller (an old automation, a blueprint) fighting this layer. An entity
        with no such write for ``_FOREIGN_FORGET`` is dropped from the count again.
        """
        now = datetime.now(UTC)
        for eid, last in list(self._foreign_last.items()):
            if now - last > _FOREIGN_FORGET:
                self._foreign_last.pop(eid, None)
                self.foreign_writes.pop(eid, None)
        for eid, expected in list(self._expected_trv.items()):
            st = self.hass.states.get(eid)
            if st is None or str(getattr(st, "state", "")).lower() in _UNAVAILABLE_STATES:
                continue
            sp = parse_float((getattr(st, "attributes", {}) or {}).get("temperature"))
            if sp is None or abs(sp - expected) <= _TOLERANCE:
                continue
            ctx = getattr(st, "context", None)
            by_person = getattr(ctx, "user_id", None) is not None
            ours = getattr(ctx, "parent_id", None) == ROOMMIND_CONTEXT_ID
            del self._expected_trv[eid]
            if by_person or ours:
                continue
            count = self.foreign_writes.get(eid, 0) + 1
            self.foreign_writes[eid] = count
            self._foreign_last[eid] = datetime.now(UTC)
            if count == 1 or count % _FOREIGN_LOG_EVERY == 0:
                _LOGGER.warning(
                    "Hybrid Master: %s was set to %s by another controller (expected %s, %s times); "
                    "disable the automation that drives it",
                    eid,
                    sp,
                    expected,
                    count,
                )

    async def _async_restore_basis(self, errors: list[str]) -> bool:
        """Put a master this layer raised back on its basis (layer off, control off, unload).

        Returns True while the master still shows a raised setpoint.
        """
        basis = self.state.tado_basis
        if not self.state.escalated or basis is None or not self.config.master_thermostat or self.config.dry_run:
            return False
        current = self._read_master_setpoint()
        if current is not None and abs(current - basis) < _TOLERANCE:
            self.state.escalated = False
            self.state.written_targets.clear()
            self.state.last_target = None
            self.writes.forget(self.config.master_thermostat)
            return False
        sync = await async_sync_master_and_trvs(
            self.hass,
            master_thermostat=self.config.master_thermostat,
            master_zone_trvs=[],
            desired_master_target=basis,
            hold_master_zone_trvs=False,
            tado_basis=basis,
            dry_run=False,
            guard=self.writes,
            now=datetime.now(UTC),
            context=make_roommind_context(),
        )
        errors.extend(sync.errors)
        if sync.master_updated:
            _LOGGER.info("Hybrid Master: master back to its basis %s while not steering", basis)
        return True

    async def async_shutdown(self) -> None:
        """Integration unloaded: hand circulation TRVs back and put the master on its basis."""
        await self._async_restore_state()
        errors: list[str] = []
        await self._async_release_circulation(errors)
        await self._async_restore_basis(errors)
        self._save_state()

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
            self._update_deficits(rooms, room_states)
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
            restoring = False
            if skip_reason in _RESTORE_BASIS_REASONS:
                restoring = await self._async_restore_basis(skip_errors)
            skip_reading = self.read_heat_source() if self.config.enabled else None
            self._track_heat_loss(now or datetime.now(UTC), skip_reading)
            decision = HybridMasterDecision(
                active=False,
                reason=skip_reason,
                metadata={
                    "errors": skip_errors,
                    "restoring_basis": restoring,
                    **self._writes_metadata(),
                    **self._circulation_metadata(None),
                    **self._heat_source_metadata(skip_reading),
                },
            )
            self.last_decision = decision
            self._save_state()
            return decision

        eval_now = now or datetime.now(UTC)
        if not self.config.dry_run:
            self._check_foreign_writes()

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
            guard=self.writes,
            now=eval_now,
            max_master_writes_per_day=self.config.escalation.max_master_writes_per_day,
            context=make_roommind_context(),
        )
        if not self.config.dry_run and sync.trv_target_sent is not None:
            for eid in self.config.master_zone_trvs:
                self._expected_trv[eid] = sync.trv_target_sent
        else:
            self._expected_trv.clear()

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
                "waiting_for_device": sync.waiting_for_device,
                "budget_blocked": sync.budget_blocked,
                "rooms_below_quorum": room_demand.below_quorum,
                "rooms_total_power": room_demand.total_power,
                **self._writes_metadata(),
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
    if not rooms.any_demand:
        return demand  # below the quorum (min_rooms / min_total_power): not asking yet
    demand.any_demand = True
    demand.active_group_names.append("roommind_rooms")
    for eid in rooms.demanding_entities:
        if eid not in demand.demanding_entities:
            demand.demanding_entities.append(eid)
    targets = [t for t in (demand.highest_secondary_target, rooms.highest_target) if t is not None]
    demand.highest_secondary_target = max(targets) if targets else None
    return demand
