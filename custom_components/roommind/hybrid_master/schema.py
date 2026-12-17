"""Validation of Hybrid Master settings sent from the RoomMind settings page.

The coordinator rebuilds ``HybridMasterConfig`` from the stored dict on every cycle, so a
malformed value would break each update. Everything is therefore checked here, before it is
stored: types and ranges with voluptuous, then the cross-field rules (entity domains, an
entity used in one role only).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import voluptuous as vol

from .conflicts import hybrid_conflict_message
from .models import HybridMasterConfig
from .radiators import MAX_RADIATORS, RADIATOR_TYPES
from .storage import serialize_hybrid_master_config

SYSTEM_MODES = ("hybrid_heat_pump", "heat_pump_only", "boiler_only")
HEAT_SOURCE_DRIVERS = ("generic", "quatt_cic", "openquatt")
GAS_PRICE_UNITS = ("eur_per_m3", "eur_per_kwh")
TARGET_MODES = ("basis_step", "measured_step")

CLIMATE_DOMAINS = ("climate",)
PRESENCE_DOMAINS = ("person", "device_tracker", "binary_sensor", "input_boolean", "group")
NUMERIC_DOMAINS = ("sensor", "input_number")
SEASON_DOMAINS = ("sensor", "input_select", "select")

# RoomMind's own entities must never be driven by this layer (it would steer itself).
_OWN_OBJECT_PREFIX = "roommind"

MAX_DEMAND_GROUPS = 10


class HybridMasterSettingsError(ValueError):
    """Raised when Hybrid Master settings are invalid; ``code`` is sent to the frontend."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _range(kind: type, lo: float, hi: float) -> vol.All:
    return vol.All(vol.Coerce(kind), vol.Range(min=lo, max=hi))


# Entity ids: plain strings of a sane length; the domain and the role are checked below.
_ENTITY_ID = vol.All(str, vol.Length(max=255))
_ENTITY = vol.Any(None, _ENTITY_ID)
MAX_TRVS_PER_LIST = 30
_ENTITY_LIST = vol.All([_ENTITY_ID], vol.Length(max=MAX_TRVS_PER_LIST))

_DEMAND_GROUP = vol.Schema(
    {
        vol.Required("name"): vol.All(str, vol.Length(min=1, max=50)),
        vol.Required("delta"): _range(float, 0.0, 5.0),
        vol.Optional("trvs", default=list): _ENTITY_LIST,
    }
)

_ESCALATION = vol.Schema(
    {
        vol.Optional("min_secondary_target"): _range(float, 5.0, 30.0),
        vol.Optional("debounce_start_minutes"): _range(int, 0, 120),
        vol.Optional("debounce_stop_minutes"): _range(int, 0, 120),
        vol.Optional("presence_home_delay_minutes"): _range(int, 0, 120),
        vol.Optional("presence_away_delay_minutes"): _range(int, 0, 120),
        vol.Optional("base_step"): _range(float, 0.1, 3.0),
        vol.Optional("boost_step"): _range(float, 0.1, 5.0),
        vol.Optional("frost_temp_threshold"): _range(float, -20.0, 10.0),
        vol.Optional("frost_boost_delay_minutes"): _range(int, 0, 480),
        vol.Optional("winter_boost_delay_minutes"): _range(int, 0, 480),
        vol.Optional("max_offset_above_basis"): _range(float, 0.0, 10.0),
        vol.Optional("max_master_target"): _range(float, 10.0, 30.0),
        vol.Optional("target_mode"): vol.In(TARGET_MODES),
        vol.Optional("return_to_basis"): bool,
        vol.Optional("max_room_target"): _range(float, 15.0, 35.0),
        vol.Optional("min_change_minutes"): _range(int, 0, 60),
        vol.Optional("max_master_writes_per_day"): _range(int, 0, 1000),
    }
)

_ECONOMIC = vol.Schema(
    {
        vol.Optional("enabled"): bool,
        vol.Optional("min_cop_threshold"): _range(float, 1.0, 10.0),
        vol.Optional("cop_hysteresis"): _range(float, 0.0, 2.0),
        vol.Optional("max_economic_boost_target"): vol.Any(None, _range(float, 10.0, 30.0)),
        vol.Optional("cop_sensor"): _ENTITY,
        vol.Optional("electricity_price_sensor"): _ENTITY,
        vol.Optional("gas_price_sensor"): _ENTITY,
        vol.Optional("gas_price_unit"): vol.In(GAS_PRICE_UNITS),
        vol.Optional("gas_kwh_per_m3"): _range(float, 5.0, 15.0),
        vol.Optional("boiler_efficiency"): _range(float, 0.5, 1.1),
    }
)

MAX_CIRCULATION_TRVS = 10

_CIRCULATION = vol.Schema(
    {
        vol.Optional("trvs"): vol.All([_ENTITY_ID], vol.Length(max=MAX_CIRCULATION_TRVS)),
        vol.Optional("open_delay_minutes"): _range(int, 0, 60),
        vol.Optional("close_delay_minutes"): _range(int, 0, 60),
        vol.Optional("min_open"): _range(int, 1, 5),
        vol.Optional("min_flow_lph"): _range(int, 0, 3000),
        vol.Optional("only_while_heating"): bool,
        vol.Optional("open_setpoint"): vol.Any(None, _range(float, 15.0, 35.0)),
        vol.Optional("prefer_cold_rooms"): bool,
    }
)

_ROOM_DEMAND = vol.Schema(
    {
        vol.Optional("enabled"): bool,
        vol.Optional("min_power"): _range(int, 0, 100),
        vol.Optional("exclude_rooms"): vol.All([vol.All(str, vol.Length(max=255))], vol.Length(max=50)),
        vol.Optional("min_rooms"): _range(int, 1, 10),
        vol.Optional("min_total_power"): _range(int, 0, 1000),
    }
)

_RADIATOR = vol.Schema(
    {
        vol.Required("entity_id"): _ENTITY_ID,
        vol.Required("type"): vol.In(RADIATOR_TYPES),
        vol.Optional("length_cm"): vol.Any(None, _range(int, 20, 400)),
        vol.Optional("height_mm"): vol.Any(None, _range(int, 200, 2000)),
        vol.Optional("rated_w"): vol.Any(None, _range(int, 50, 10000)),
    }
)

HYBRID_MASTER_SCHEMA = vol.Schema(
    {
        vol.Optional("enabled"): bool,
        vol.Optional("dry_run"): bool,
        vol.Optional("system_mode"): vol.In(SYSTEM_MODES),
        vol.Optional("heat_pump_capacity_kw"): _range(float, 0.5, 50.0),
        vol.Optional("heat_source_driver"): vol.In(HEAT_SOURCE_DRIVERS),
        vol.Optional("master_thermostat"): _ENTITY,
        vol.Optional("presence_entity"): _ENTITY,
        vol.Optional("outdoor_temp_sensor"): _ENTITY,
        vol.Optional("season_sensor"): _ENTITY,
        vol.Optional("compare_entity"): _ENTITY,
        vol.Optional("master_zone_trvs"): _ENTITY_LIST,
        vol.Optional("demand_groups"): vol.All([_DEMAND_GROUP], vol.Length(max=MAX_DEMAND_GROUPS)),
        vol.Optional("escalation"): _ESCALATION,
        vol.Optional("economic_boost"): _ECONOMIC,
        vol.Optional("circulation"): _CIRCULATION,
        vol.Optional("room_demand"): _ROOM_DEMAND,
        vol.Optional("radiators"): vol.All([_RADIATOR], vol.Length(max=MAX_RADIATORS)),
    }
)


def _check_entity(
    value: str | None, domains: tuple[str, ...], field: str, is_own: Callable[[str], bool] | None = None
) -> None:
    """Empty is allowed; otherwise the entity must be in one of ``domains`` and not RoomMind's.

    ``is_own`` asks the entity registry (a renamed RoomMind entity keeps its platform); without
    it, RoomMind's entities are recognized by their default name.
    """
    if not value:
        return
    domain, sep, object_id = value.partition(".")
    if not sep or not object_id or domain not in domains:
        raise HybridMasterSettingsError(
            "invalid_entity",
            f"'{value}' is not valid for {field} (expected {', '.join(domains)})",
        )
    if object_id.startswith(_OWN_OBJECT_PREFIX) or (is_own is not None and is_own(value)):
        raise HybridMasterSettingsError(
            "own_entity", f"'{value}' belongs to RoomMind itself and cannot be used for {field}"
        )


def _check_roles(config: HybridMasterConfig) -> None:
    """The master thermostat and every TRV may each appear in exactly one role."""
    seen: dict[str, str] = {}
    if config.master_thermostat:
        seen[config.master_thermostat] = "master_thermostat"

    def claim(entity_id: str, role: str) -> None:
        if entity_id in seen:
            raise HybridMasterSettingsError(
                "duplicate_entity",
                f"'{entity_id}' is used as {seen[entity_id]} and as {role}",
            )
        seen[entity_id] = role

    for trv in config.master_zone_trvs:
        claim(trv, "master_zone_trv")
    names: set[str] = set()
    for group in config.demand_groups:
        if group.name in names:
            raise HybridMasterSettingsError("duplicate_group_name", f"Demand group name '{group.name}' is used twice")
        names.add(group.name)
        for trv in group.trvs:
            claim(trv, f"demand group '{group.name}'")

    # Circulation TRVs may also be in a demand group (they are left out of demand while held
    # open), but not be the master thermostat or a master-zone TRV.
    circulation: set[str] = set()
    for trv in config.circulation.trvs:
        if trv in circulation:
            raise HybridMasterSettingsError("duplicate_entity", f"'{trv}' is listed twice as circulation TRV")
        if seen.get(trv) in ("master_thermostat", "master_zone_trv"):
            raise HybridMasterSettingsError(
                "duplicate_entity", f"'{trv}' is used as {seen[trv]} and as circulation TRV"
            )
        circulation.add(trv)


def normalize_hybrid_master_settings(
    raw: Any,
    rooms: dict[str, dict[str, Any]] | None = None,
    is_own: Callable[[str], bool] | None = None,
) -> dict[str, Any]:
    """Validate raw settings from the frontend and return the dict to store.

    Unknown keys are rejected, missing keys get their defaults, empty entity strings become
    ``None``. Raises ``HybridMasterSettingsError`` on anything invalid. With ``rooms``, an enabled
    config may not drive a device that a RoomMind room already uses (see conflicts.py).
    """
    try:
        cleaned = HYBRID_MASTER_SCHEMA(raw if raw is not None else {})
    except vol.Invalid as err:
        raise HybridMasterSettingsError("invalid_hybrid_master", str(err)) from err

    config = HybridMasterConfig.from_dict(cleaned)
    eco = config.economic_boost

    _check_entity(config.master_thermostat, CLIMATE_DOMAINS, "master_thermostat", is_own)
    _check_entity(config.presence_entity, PRESENCE_DOMAINS, "presence_entity", is_own)
    _check_entity(config.outdoor_temp_sensor, NUMERIC_DOMAINS, "outdoor_temp_sensor", is_own)
    _check_entity(config.season_sensor, SEASON_DOMAINS, "season_sensor", is_own)
    _check_entity(config.compare_entity, NUMERIC_DOMAINS, "compare_entity", is_own)
    _check_entity(eco.cop_sensor, NUMERIC_DOMAINS, "cop_sensor", is_own)
    _check_entity(eco.electricity_price_sensor, NUMERIC_DOMAINS, "electricity_price_sensor", is_own)
    _check_entity(eco.gas_price_sensor, NUMERIC_DOMAINS, "gas_price_sensor", is_own)
    for trv in config.master_zone_trvs:
        _check_entity(trv, CLIMATE_DOMAINS, "master_zone_trvs", is_own)
    for group in config.demand_groups:
        for trv in group.trvs:
            _check_entity(trv, CLIMATE_DOMAINS, f"demand group '{group.name}'", is_own)
    for trv in config.circulation.trvs:
        _check_entity(trv, CLIMATE_DOMAINS, "circulation", is_own)
    radiator_ids: set[str] = set()
    for rad in config.radiators:
        _check_entity(rad.entity_id, CLIMATE_DOMAINS, "radiators", is_own)
        if rad.entity_id in radiator_ids:
            raise HybridMasterSettingsError("duplicate_entity", f"'{rad.entity_id}' has two radiators")
        radiator_ids.add(rad.entity_id)
    _check_roles(config)

    normalized = serialize_hybrid_master_config(config)
    clash = hybrid_conflict_message(normalized, rooms or {})
    if clash:
        raise HybridMasterSettingsError("room_conflict", clash)
    return normalized
