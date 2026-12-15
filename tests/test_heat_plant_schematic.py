"""The drawn boiler-room schematic is stored with its heat source."""

from __future__ import annotations

import pytest
import voluptuous as vol

from custom_components.roommind.websocket_api import websocket_save_settings


def _schema() -> vol.Schema:
    return websocket_save_settings._ws_schema


def _plant(**extra):
    return {"id": "p1", "name": "Galmet Glaxia", "plant_type": "pellet_boiler", **extra}


SCHEMATIC = {
    "version": 1,
    "preset": "galmet_glaxia",
    "body": "pellet",
    "feeder_side": "left",
    "return_protection": "valve4",
    "circuits": [
        {"id": "a", "name": "Grzejniki", "emitter": "radiators", "mixing": "none", "pump": "supply"},
        {
            "id": "b",
            "name": "Podłogówka",
            "emitter": "ufh",
            "mixing": "valve3_motor",
            "pump": "supply",
            "entities": {"supply": "sensor.ufh_supply"},
        },
    ],
    "bindings": {"hopper": "sensor.hopper_level"},
}


def test_schematic_is_accepted_and_kept():
    msg = _schema()({"id": 1, "type": "roommind/settings/save", "heat_plants": [_plant(schematic=SCHEMATIC)]})
    assert msg["heat_plants"][0]["schematic"] == SCHEMATIC


def test_plant_without_schematic_stays_without():
    msg = _schema()({"id": 1, "type": "roommind/settings/save", "heat_plants": [_plant()]})
    assert "schematic" not in msg["heat_plants"][0]


def test_schematic_must_be_a_mapping():
    with pytest.raises(vol.Invalid):
        _schema()({"id": 1, "type": "roommind/settings/save", "heat_plants": [_plant(schematic=["x"])]})


def test_oversized_schematic_is_refused():
    big = {**SCHEMATIC, "bindings": {f"k{i}": "sensor." + "x" * 200 for i in range(300)}}
    with pytest.raises(vol.Invalid):
        _schema()({"id": 1, "type": "roommind/settings/save", "heat_plants": [_plant(schematic=big)]})


def test_too_many_circuits_are_refused():
    many = {**SCHEMATIC, "circuits": [{"id": str(i)} for i in range(25)]}
    with pytest.raises(vol.Invalid):
        _schema()({"id": 1, "type": "roommind/settings/save", "heat_plants": [_plant(schematic=many)]})
