"""Heat source entities are named in Home Assistant's language: Polish in Polish, English otherwise."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.roommind.binary_sensor import _HEAT_PLANT_OVERHEAT_SPEC, RoomMindHeatPlantMaintenanceBinarySensor
from custom_components.roommind.const import DOMAIN
from custom_components.roommind.sensor import _HEAT_PLANT_SENSOR_SPECS, RoomMindHeatPlantSensor


def _coordinator(language: str) -> MagicMock:
    store = MagicMock()
    store.get_settings.return_value = {"heat_plants": [{"id": "p1", "name": "Boiler"}]}
    coord = MagicMock()
    coord.hass = SimpleNamespace(config=SimpleNamespace(language=language), data={DOMAIN: {"store": store}})
    coord.heat_plants_live = {"p1": {"overheat_protect": True}}
    return coord


@pytest.mark.parametrize(
    ("language", "sensor", "alarm"),
    [
        ("pl", "Temperatura zasilania", "Alarm przegrzania"),
        ("en", "Supply temperature", "Overheat alarm"),
        ("de", "Supply temperature", "Overheat alarm"),
    ],
)
def test_names_follow_the_language(language, sensor, alarm):
    coord = _coordinator(language)
    spec = next(s for s in _HEAT_PLANT_SENSOR_SPECS if s.suffix == "supply_temp")
    assert RoomMindHeatPlantSensor(coord, "p1", spec).name == f"Boiler — {sensor}"
    binary = RoomMindHeatPlantMaintenanceBinarySensor(coord, "p1", *_HEAT_PLANT_OVERHEAT_SPEC)
    assert binary.name == f"Boiler — {alarm}"
    assert binary.is_on
