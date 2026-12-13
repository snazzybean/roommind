"""Validation of Hybrid Master settings from the settings page (hybrid_master/schema.py)."""

from __future__ import annotations

import pytest

from custom_components.roommind.hybrid_master import HybridMasterConfig, HybridMasterManager
from custom_components.roommind.hybrid_master.schema import (
    HybridMasterSettingsError,
    normalize_hybrid_master_settings,
)
from custom_components.roommind.hybrid_master.websocket import build_status

# Placeholder entity ids only.
MASTER = "climate.master_thermostat"
LIVING_TRV = "climate.living_trv_1"
BED_TRV = "climate.bedroom_trv"


def _valid() -> dict:
    return {
        "enabled": True,
        "dry_run": True,
        "system_mode": "hybrid_heat_pump",
        "heat_pump_capacity_kw": 8,
        "heat_source_driver": "quatt_cic",
        "master_thermostat": MASTER,
        "presence_entity": "person.someone",
        "outdoor_temp_sensor": "",
        "season_sensor": None,
        "master_zone_trvs": [LIVING_TRV],
        "demand_groups": [{"name": "fast", "delta": 0.3, "trvs": [BED_TRV]}],
        "escalation": {"base_step": 0.5, "max_master_target": 22},
        "economic_boost": {"enabled": False, "gas_price_unit": "eur_per_kwh"},
    }


def test_valid_settings_are_normalized_with_defaults():
    out = normalize_hybrid_master_settings(_valid())
    assert out["enabled"] is True
    assert out["dry_run"] is True
    assert out["outdoor_temp_sensor"] is None  # empty string -> None
    assert out["escalation"]["max_master_target"] == 22.0
    assert out["escalation"]["boost_step"] == 1.0  # default filled in
    assert out["economic_boost"]["gas_price_unit"] == "eur_per_kwh"
    # Stored dict round-trips through the coordinator's parser
    assert HybridMasterConfig.from_dict(out).demand_groups[0].trvs == [BED_TRV]


def test_empty_payload_gives_disabled_defaults():
    out = normalize_hybrid_master_settings({})
    assert out["enabled"] is False
    assert out["dry_run"] is False
    assert out["demand_groups"] == []


@pytest.mark.parametrize(
    ("patch", "code"),
    [
        ({"system_mode": "nuclear"}, "invalid_hybrid_master"),
        ({"escalation": {"base_step": 99}}, "invalid_hybrid_master"),
        ({"unknown_key": 1}, "invalid_hybrid_master"),
        ({"master_thermostat": "sensor.not_climate"}, "invalid_entity"),
        ({"master_thermostat": "climate.roommind_living"}, "own_entity"),
        ({"master_zone_trvs": [MASTER]}, "duplicate_entity"),
        (
            {"demand_groups": [{"name": "a", "delta": 0.5, "trvs": [LIVING_TRV]}]},
            "duplicate_entity",
        ),
        (
            {
                "demand_groups": [
                    {"name": "a", "delta": 0.5, "trvs": []},
                    {"name": "a", "delta": 1.0, "trvs": []},
                ]
            },
            "duplicate_group_name",
        ),
        ({"economic_boost": {"cop_sensor": "climate.wrong"}}, "invalid_entity"),
    ],
)
def test_invalid_settings_are_rejected(patch, code):
    raw = {**_valid(), **patch}
    with pytest.raises(HybridMasterSettingsError) as err:
        normalize_hybrid_master_settings(raw)
    assert err.value.code == code


def test_status_without_manager():
    assert build_status(None) == {"running": False}


def test_status_is_json_safe():
    status = build_status(HybridMasterManager(None))
    assert status["running"] is True
    assert status["decision"]["reason"] == "idle"
    assert status["state"]["last_written_at"] is None


@pytest.mark.parametrize(
    ("trvs", "code"),
    [
        ([MASTER], "duplicate_entity"),
        ([LIVING_TRV], "duplicate_entity"),
        (["climate.hall", "climate.hall"], "duplicate_entity"),
        (["sensor.not_a_trv"], "invalid_entity"),
    ],
)
def test_invalid_circulation_trvs_are_rejected(trvs, code):
    with pytest.raises(HybridMasterSettingsError) as err:
        normalize_hybrid_master_settings({**_valid(), "circulation": {"trvs": trvs}})
    assert err.value.code == code


def test_circulation_trv_may_also_be_in_a_demand_group():
    out = normalize_hybrid_master_settings({**_valid(), "circulation": {"trvs": [BED_TRV], "open_delay_minutes": 3}})
    assert out["circulation"] == {
        "trvs": [BED_TRV],
        "open_delay_minutes": 3,
        "close_delay_minutes": 5,
        "min_open": 2,
        "min_flow_lph": 0,
        "only_while_heating": True,
        "open_setpoint": None,
        "prefer_cold_rooms": True,
    }
