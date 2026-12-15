"""Energy and cost accounting: oil, gas/oil meters, energy units, electric DHW and auxiliary power."""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.roommind.managers.heat_plant_manager import (
    FUEL_TYPE_GAS,
    FUEL_TYPE_OIL,
    PLANT_TYPE_OIL_BOILER,
    HeatPlantConfig,
    HeatPlantManager,
    HeatPlantRuntimeState,
    _normalize_fuel_reading,
)


def _manager(states: dict) -> HeatPlantManager:
    hass = MagicMock()
    hass.states.get = states.get
    return HeatPlantManager(hass)


def _step(mgr, plant, st, now, **kw):
    return mgr._compute_rates_and_accumulate(
        plant=plant,
        st=st,
        is_running=kw.pop("is_running", True),
        in_fire_hold=False,
        effective_pf=kw.pop("pf", 0.5),
        now=now,
        dynamic_elec_price=kw.pop("price", None),
        **kw,
    )


def test_fuel_meter_units_are_normalised():
    # gas meters reporting litres or kWh
    assert _normalize_fuel_reading(1500.0, "L", FUEL_TYPE_GAS, 10.0, 10.0) == pytest.approx(1.5)
    assert _normalize_fuel_reading(105.0, "kWh", FUEL_TYPE_GAS, 10.5, 10.0) == pytest.approx(10.0)
    # oil in m³ or kWh -> litres
    assert _normalize_fuel_reading(0.2, "m³", FUEL_TYPE_OIL, 10.5, 10.0) == pytest.approx(200.0)
    assert _normalize_fuel_reading(50.0, "kWh", FUEL_TYPE_OIL, 10.5, 10.0) == pytest.approx(5.0)
    # solid fuel in grams / tonnes
    assert _normalize_fuel_reading(2500.0, "g", "pellet", 10.5, 10.0) == pytest.approx(2.5)
    assert _normalize_fuel_reading(0.5, "t", "coal", 10.5, 10.0) == pytest.approx(500.0)


def test_oil_boiler_defaults_to_oil_and_costs_per_litre():
    plant = HeatPlantConfig.from_dict(
        {"id": "o", "name": "Oil", "plant_type": PLANT_TYPE_OIL_BOILER, "fuel_price": 6.0, "nominal_power_kw": 20}
    )
    assert plant.fuel_type == FUEL_TYPE_OIL
    mgr = _manager({})
    st = HeatPlantRuntimeState()
    now = time.time()
    _step(mgr, plant, st, now)
    out = _step(mgr, plant, st, now + 3600)
    assert out["fuel_unit"] == "l"
    # 20 kW * 0.5 = 10 kW thermal; input = 10 / eff; litres/h = input / 10 kWh/l
    litres_h = out["current_input_kw"] / plant.calorific_value_kwh_l
    assert out["burn_rate_per_h"] == pytest.approx(litres_h, rel=1e-3)
    assert out["cost_per_hour"] == pytest.approx(litres_h * 6.0, rel=1e-3)
    assert st.cost_today == pytest.approx(litres_h * 6.0, rel=1e-2)


def test_energy_meter_in_wh_is_converted_to_kwh():
    states = {"sensor.e": SimpleNamespace(state="1000", attributes={"unit_of_measurement": "Wh"})}
    plant = HeatPlantConfig.from_dict(
        {"id": "e", "name": "El", "plant_type": "electric_heater", "energy_sensor": "sensor.e", "fuel_price": 1.0}
    )
    mgr = _manager(states)
    st = HeatPlantRuntimeState()
    now = time.time()
    _step(mgr, plant, st, now)
    states["sensor.e"] = SimpleNamespace(state="3000", attributes={"unit_of_measurement": "Wh"})
    _step(mgr, plant, st, now + 600)
    assert st.input_kwh_today == pytest.approx(2.0)
    assert st.cost_today == pytest.approx(2.0)


def test_electric_dhw_heater_without_meter_uses_nominal_power_and_price():
    states = {"switch.dhw_heater": SimpleNamespace(state="on", attributes={})}
    plant = HeatPlantConfig.from_dict(
        {
            "id": "p",
            "name": "Pellet",
            "plant_type": "pellet_boiler",
            "dhw_electric_entity": "switch.dhw_heater",
            "dhw_electric_power_kw": 2.0,
            "electricity_price": 1.2,
        }
    )
    mgr = _manager(states)
    st = HeatPlantRuntimeState()
    now = time.time()
    _step(mgr, plant, st, now)
    out = _step(mgr, plant, st, now + 1800)
    assert out["dhw_electric_power_kw"] == pytest.approx(2.0)
    assert out["dhw_electric_kwh_today"] == pytest.approx(1.0, rel=1e-3)
    assert out["dhw_electric_cost_today"] == pytest.approx(1.2, rel=1e-2)
    assert out["total_cost_today"] == pytest.approx(st.cost_today + 1.2, rel=1e-2)


def test_aux_meter_uses_price_entity_when_no_price_set():
    states = {"sensor.aux": SimpleNamespace(state="10.0", attributes={"unit_of_measurement": "kWh"})}
    plant = HeatPlantConfig.from_dict(
        {"id": "g", "name": "Gas", "plant_type": "gas_boiler", "aux_energy_sensor": "sensor.aux"}
    )
    mgr = _manager(states)
    st = HeatPlantRuntimeState()
    now = time.time()
    _step(mgr, plant, st, now, price=0.8)
    states["sensor.aux"] = SimpleNamespace(state="10.5", attributes={"unit_of_measurement": "kWh"})
    out = _step(mgr, plant, st, now + 3600, price=0.8)
    assert out["aux_kwh_today"] == pytest.approx(0.5)
    assert out["aux_cost_today"] == pytest.approx(0.4)
    assert out["electricity_price"] == pytest.approx(0.8)


def test_runtime_state_round_trips_new_counters():
    st = HeatPlantRuntimeState(dhw_el_kwh_total=3.5, aux_cost_total=1.25, last_aux_reading=10.0)
    back = HeatPlantRuntimeState.from_dict(st.to_dict())
    assert back.dhw_el_kwh_total == pytest.approx(3.5)
    assert back.aux_cost_total == pytest.approx(1.25)
    assert back.last_aux_reading == pytest.approx(10.0)
