"""Radiator per TRV (radiators.py) and its settings."""

from __future__ import annotations

import pytest

from custom_components.roommind.hybrid_master import HybridMasterConfig
from custom_components.roommind.hybrid_master.radiators import (
    RadiatorConfig,
    mean_water_for,
    output_w,
    rated_output_w,
    upgrade_for,
)
from custom_components.roommind.hybrid_master.schema import (
    HybridMasterSettingsError,
    normalize_hybrid_master_settings,
)

TRV = "climate.bedroom_trv"


def test_rated_output_from_type_and_size_or_the_datasheet():
    assert rated_output_w(RadiatorConfig(TRV, "22", length_cm=120, height_mm=600)) == pytest.approx(1848)
    assert rated_output_w(RadiatorConfig(TRV, "11", length_cm=100, height_mm=900)) == pytest.approx(1301, abs=2)
    assert rated_output_w(RadiatorConfig(TRV, "22", length_cm=120, rated_w=2000)) == 2000
    assert rated_output_w(RadiatorConfig(TRV, "convector")) is None  # needs the datasheet value
    assert rated_output_w(RadiatorConfig(TRV, "33")) is None  # no length


def test_output_and_water_temperature_follow_en_442():
    # Type 22, 1.2 m: 1848 W at 75/65/20; at a mean of 45 °C about 794/1152 of it.
    assert output_w(1848, 70, 20) == pytest.approx(1848)
    assert output_w(1848, 45, 20) == pytest.approx(1848 * 0.5**1.3, rel=1e-3)
    assert output_w(1848, 19, 20) == 0
    # Twice the output needs 2^(1/1.3) times the temperature difference.
    assert mean_water_for(2.0, 40, 20) == pytest.approx(20 + 20 * 2 ** (1 / 1.3))
    assert upgrade_for(RadiatorConfig(TRV, "11")) == "21" and upgrade_for(RadiatorConfig(TRV, "33")) is None


def test_radiators_are_validated_and_kept():
    raw = {"radiators": [{"entity_id": TRV, "type": "22", "length_cm": 120, "height_mm": 600}]}
    out = normalize_hybrid_master_settings(raw)
    assert out["radiators"] == [{"entity_id": TRV, "type": "22", "length_cm": 120, "height_mm": 600, "rated_w": None}]
    assert HybridMasterConfig.from_dict(out).radiators[0].type == "22"
    for bad in (
        {"entity_id": TRV, "type": "44"},
        {"entity_id": "lock.front_door", "type": "22"},
        {"entity_id": TRV, "type": "22", "length_cm": 5000},
        {"entity_id": TRV, "type": "22", "note": "<script>"},
    ):
        with pytest.raises(HybridMasterSettingsError):
            normalize_hybrid_master_settings({"radiators": [bad]})
    with pytest.raises(HybridMasterSettingsError):
        normalize_hybrid_master_settings({"radiators": [{"entity_id": TRV, "type": "22"}] * 2})
    # A malformed stored entry is skipped, never a crash.
    assert HybridMasterConfig.from_dict({"radiators": ["x", {"type": "22"}, None]}).radiators == []
