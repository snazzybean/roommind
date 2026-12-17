"""Hybrid Master status as Home Assistant sensors.

Recorded by Home Assistant like any sensor, so they give history graphs (and the Hybrid Master
card in RoomMind's Analytics tab) to compare with the setup Hybrid Master replaces.
Added once through RoomMind's dynamic entity callback (`coordinator.async_add_entities`, set
by the sensor platform), from the Hybrid Master hook in the coordinator cycle; unavailable while
Hybrid Master is off.

- `sensor.<domain>_hybrid_master_target`  target for the master (empty while not raising)
- `sensor.<domain>_hybrid_master_basis`   the master's own (schedule) setpoint
- `sensor.<domain>_hybrid_master_status`  reason of the last decision, details as attributes
- `sensor.<domain>_hybrid_master_demand`  number of TRVs asking for heat
- `sensor.<domain>_hybrid_master_circulation`  number of circulation TRVs held open
- `sensor.<domain>_hybrid_master_heat_loss`  heat loss of the house in W/K (yesterday; with Quatt)
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from ..const import DOMAIN
from .models import HybridMasterDecision

_LOGGER = logging.getLogger(__name__)

SENSOR_KEYS = ("target", "basis", "status", "demand", "circulation", "heat_loss")


def sensor_values(decision: HybridMasterDecision) -> dict[str, Any]:
    """State per sensor key from the last decision."""
    return {
        "target": decision.master_target,
        "basis": decision.tado_basis,
        "status": decision.reason,
        "demand": len(decision.demanding_entities),
        "circulation": len((decision.metadata or {}).get("circulation_entities") or []),
        "heat_loss": (decision.metadata or {}).get("heat_loss_yesterday"),
    }


def status_attributes(decision: HybridMasterDecision) -> dict[str, Any]:
    """Details for the status sensor (what the settings page shows)."""
    meta = decision.metadata or {}
    return {
        "active": decision.active,
        "dry_run": bool(meta.get("dry_run", False)),
        "economic_boost_active": decision.economic_boost_active,
        "step_size": decision.step_size,
        "highest_room_target": decision.highest_secondary_target,
        "measured_temp": meta.get("measured_temp"),
        "throttled": bool(meta.get("throttled", False)),
        "demanding_entities": list(decision.demanding_entities),
        "demanding_rooms": list(meta.get("demanding_rooms") or []),
        "ignored_entities": list(meta.get("ignored_entities") or []),
        "circulation_entities": list(meta.get("circulation_entities") or []),
        "circulation_reason": meta.get("circulation_reason"),
        "circulation_radiators_open": meta.get("circulation_radiators_open"),
        "circulation_min_open": meta.get("circulation_min_open"),
        "circulation_minutes_today": meta.get("circulation_minutes_today", 0),
        "circulation_missing": bool(meta.get("circulation_missing", False)),
        "circulation_flow_low": bool(meta.get("circulation_flow_low", False)),
        "heat_source": meta.get("heat_source"),
        "heat_loss_today": meta.get("heat_loss_today"),
        "heat_loss_yesterday": meta.get("heat_loss_yesterday"),
        "heat_delivered_yesterday_kwh": meta.get("heat_delivered_yesterday_kwh"),
        # Yesterday's figures (energy split, COP, starts, health notes), see heat_source.py.
        "heat_day_yesterday": meta.get("heat_day_yesterday"),
        "heat_pump_starts_today": meta.get("heat_pump_starts_today"),
    }


class HybridMasterSensor(CoordinatorEntity, SensorEntity):
    """One value of the last Hybrid Master decision."""

    _attr_has_entity_name = True
    # Live readings that change every cycle: in the state for the settings page, not in the
    # recorder, where they wrote a new attributes row every 30 s for each sensor.
    _unrecorded_attributes = frozenset(
        {
            "heat_source",
            "heat_day_yesterday",
            "measured_temp",
            "heat_loss_today",
            "circulation_minutes_today",
            "demanding_entities",
            "ignored_entities",
        }
    )

    def __init__(self, coordinator: Any, key: str) -> None:
        super().__init__(coordinator)
        self._key = key
        self._attr_unique_id = f"{DOMAIN}_hybrid_master_{key}"
        self.entity_id = f"sensor.{DOMAIN}_hybrid_master_{key}"
        self._attr_name = f"Hybrid Master {key}"
        self._attr_icon = {
            "target": "mdi:thermometer-chevron-up",
            "basis": "mdi:thermometer",
            "status": "mdi:information-outline",
            "demand": "mdi:radiator",
            "circulation": "mdi:pipe-valve",
            "heat_loss": "mdi:home-thermometer-outline",
        }[key]
        if key in ("target", "basis"):
            self._attr_device_class = SensorDeviceClass.TEMPERATURE
            self._attr_state_class = SensorStateClass.MEASUREMENT
            self._attr_native_unit_of_measurement = coordinator.hass.config.units.temperature_unit
            self._attr_suggested_display_precision = 1
        elif key in ("demand", "circulation"):
            self._attr_state_class = SensorStateClass.MEASUREMENT
        elif key == "heat_loss":
            self._attr_state_class = SensorStateClass.MEASUREMENT
            self._attr_native_unit_of_measurement = "W/K"
            self._attr_suggested_display_precision = 0

    def _manager(self) -> Any:
        # The manager lives on the coordinator (fork hook, see hybrid_master/README.md).
        return getattr(self.coordinator, "_hybrid_master", None)

    @property
    def available(self) -> bool:
        manager = self._manager()
        return bool(super().available and manager is not None and manager.config.enabled)

    @property
    def native_value(self) -> Any:
        manager = self._manager()
        return sensor_values(manager.last_decision)[self._key] if manager is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        manager = self._manager()
        if manager is None or self._key not in ("status", "circulation", "heat_loss"):
            return None
        attrs = status_attributes(manager.last_decision)
        if self._key == "circulation":
            return {k: v for k, v in attrs.items() if k.startswith("circulation_")}
        if self._key == "heat_loss":
            return {k: v for k, v in attrs.items() if k.startswith("heat_")}
        return attrs


def hybrid_master_sensors(coordinator: Any) -> list[SensorEntity]:
    """The Hybrid Master sensors."""
    return [HybridMasterSensor(coordinator, key) for key in SENSOR_KEYS]


def ensure_hybrid_master_sensors(coordinator: Any) -> bool:
    """Add the sensors once, as soon as the sensor platform has set up its callback."""
    if getattr(coordinator, "_hybrid_master_sensors_added", False):
        return False
    add_entities = getattr(coordinator, "async_add_entities", None)
    if add_entities is None:
        return False
    try:
        add_entities(hybrid_master_sensors(coordinator))
    except Exception:  # noqa: BLE001 - a sensor fault must not stop RoomMind's cycle
        _LOGGER.exception("Hybrid Master: adding the status sensors failed")
        return False
    coordinator._hybrid_master_sensors_added = True
    return True
