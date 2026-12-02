"""Hybrid Master status sensors (hybrid_master/sensor.py)."""

from __future__ import annotations

from types import SimpleNamespace

from custom_components.roommind.hybrid_master import HybridMasterConfig, HybridMasterManager
from custom_components.roommind.hybrid_master.models import HybridMasterDecision
from custom_components.roommind.hybrid_master.sensor import (
    hybrid_master_sensors,
    sensor_values,
    status_attributes,
)

DECISION = HybridMasterDecision(
    active=True,
    reason="measured_step",
    master_target=20.5,
    tado_basis=19.0,
    step_size=0.5,
    highest_secondary_target=21.0,
    demanding_entities=["climate.bedroom_trv", "climate.study_trv"],
    metadata={"dry_run": True, "measured_temp": 19.9, "throttled": False, "ignored_entities": ["climate.x"]},
)


def test_sensor_values_and_status_attributes():
    assert sensor_values(DECISION) == {"target": 20.5, "basis": 19.0, "status": "measured_step", "demand": 2}
    attrs = status_attributes(DECISION)
    assert attrs["dry_run"] is True and attrs["measured_temp"] == 19.9
    assert attrs["ignored_entities"] == ["climate.x"]


def _coordinator(enabled: bool) -> SimpleNamespace:
    manager = HybridMasterManager(None, HybridMasterConfig(enabled=enabled))
    manager.last_decision = DECISION
    hass = SimpleNamespace(config=SimpleNamespace(units=SimpleNamespace(temperature_unit="°C")))
    return SimpleNamespace(hass=hass, _hybrid_master=manager, last_update_success=True)


def test_sensors_follow_the_last_decision_and_are_unavailable_while_off():
    sensors = {s.entity_id.rsplit("_", 1)[-1]: s for s in hybrid_master_sensors(_coordinator(True))}
    assert set(sensors) == {"target", "basis", "status", "demand"}
    assert sensors["target"].native_value == 20.5
    assert sensors["target"].native_unit_of_measurement == "°C"
    assert sensors["status"].extra_state_attributes["active"] is True
    assert sensors["target"].extra_state_attributes is None
    assert sensors["demand"].available

    off = hybrid_master_sensors(_coordinator(False))
    assert not any(s.available for s in off)


def test_sensors_are_added_once_when_the_platform_is_ready():
    from unittest.mock import MagicMock

    from custom_components.roommind.hybrid_master.sensor import ensure_hybrid_master_sensors

    coordinator = _coordinator(True)
    coordinator.async_add_entities = None
    assert ensure_hybrid_master_sensors(coordinator) is False  # sensor platform not set up yet
    coordinator.async_add_entities = MagicMock()
    assert ensure_hybrid_master_sensors(coordinator) is True
    assert ensure_hybrid_master_sensors(coordinator) is False
    assert len(coordinator.async_add_entities.call_args[0][0]) == 4
