"""Settings normalization and store persistence helpers for Hybrid Master."""

from __future__ import annotations

from typing import Any

from .models import (
    HybridMasterConfig,
)

HYBRID_MASTER_SETTINGS_KEY = "hybrid_master"


def serialize_hybrid_master_config(config: HybridMasterConfig) -> dict[str, Any]:
    """Serialize a HybridMasterConfig dataclass into a JSON-safe dict for HA Store."""
    return {
        "enabled": bool(config.enabled),
        "dry_run": bool(config.dry_run),
        "system_mode": config.system_mode,
        "heat_pump_capacity_kw": float(config.heat_pump_capacity_kw),
        "heat_source_driver": config.heat_source_driver,
        "master_thermostat": config.master_thermostat,
        "presence_entity": config.presence_entity,
        "outdoor_temp_sensor": config.outdoor_temp_sensor,
        "season_sensor": config.season_sensor,
        "compare_entity": config.compare_entity,
        "master_zone_trvs": list(config.master_zone_trvs),
        "demand_groups": [
            {
                "name": g.name,
                "delta": float(g.delta),
                "trvs": list(g.trvs),
            }
            for g in config.demand_groups
        ],
        "escalation": {
            "min_secondary_target": float(config.escalation.min_secondary_target),
            "debounce_start_minutes": int(config.escalation.debounce_start_minutes),
            "debounce_stop_minutes": int(config.escalation.debounce_stop_minutes),
            "presence_home_delay_minutes": int(config.escalation.presence_home_delay_minutes),
            "presence_away_delay_minutes": int(config.escalation.presence_away_delay_minutes),
            "base_step": float(config.escalation.base_step),
            "boost_step": float(config.escalation.boost_step),
            "frost_temp_threshold": float(config.escalation.frost_temp_threshold),
            "frost_boost_delay_minutes": int(config.escalation.frost_boost_delay_minutes),
            "winter_boost_delay_minutes": int(config.escalation.winter_boost_delay_minutes),
            "max_offset_above_basis": float(config.escalation.max_offset_above_basis),
            "max_master_target": float(config.escalation.max_master_target),
            "target_mode": config.escalation.target_mode,
            "return_to_basis": bool(config.escalation.return_to_basis),
            "max_room_target": float(config.escalation.max_room_target),
            "min_change_minutes": int(config.escalation.min_change_minutes),
            "max_master_writes_per_day": int(config.escalation.max_master_writes_per_day),
        },
        "economic_boost": {
            "enabled": bool(config.economic_boost.enabled),
            "min_cop_threshold": float(config.economic_boost.min_cop_threshold),
            "cop_hysteresis": float(config.economic_boost.cop_hysteresis),
            "max_economic_boost_target": (
                float(config.economic_boost.max_economic_boost_target)
                if config.economic_boost.max_economic_boost_target is not None
                else None
            ),
            "cop_sensor": config.economic_boost.cop_sensor,
            "electricity_price_sensor": config.economic_boost.electricity_price_sensor,
            "gas_price_sensor": config.economic_boost.gas_price_sensor,
            "gas_price_unit": config.economic_boost.gas_price_unit,
            "gas_kwh_per_m3": float(config.economic_boost.gas_kwh_per_m3),
            "boiler_efficiency": float(config.economic_boost.boiler_efficiency),
        },
        "circulation": {
            "trvs": list(config.circulation.trvs),
            "open_delay_minutes": int(config.circulation.open_delay_minutes),
            "close_delay_minutes": int(config.circulation.close_delay_minutes),
            "min_open": int(config.circulation.min_open),
            "min_flow_lph": int(config.circulation.min_flow_lph),
            "only_while_heating": bool(config.circulation.only_while_heating),
            "open_setpoint": (
                float(config.circulation.open_setpoint) if config.circulation.open_setpoint is not None else None
            ),
            "prefer_cold_rooms": bool(config.circulation.prefer_cold_rooms),
        },
        "room_demand": {
            "enabled": bool(config.room_demand.enabled),
            "min_power": int(config.room_demand.min_power),
            "exclude_rooms": list(config.room_demand.exclude_rooms),
            "min_rooms": int(config.room_demand.min_rooms),
            "min_total_power": int(config.room_demand.min_total_power),
        },
        "radiators": [r.as_dict() for r in config.radiators],
    }


def load_hybrid_master_config(settings: dict[str, Any] | None) -> HybridMasterConfig:
    """Load and normalize HybridMasterConfig from RoomMind's settings dict."""
    raw = (settings or {}).get(HYBRID_MASTER_SETTINGS_KEY)
    return HybridMasterConfig.from_dict(raw if isinstance(raw, dict) else None)


async def async_save_hybrid_master_config(store: Any, config: HybridMasterConfig) -> None:
    """Persist HybridMasterConfig into RoomMind's store settings."""
    payload = serialize_hybrid_master_config(config)
    await store.async_save_settings({HYBRID_MASTER_SETTINGS_KEY: payload})
