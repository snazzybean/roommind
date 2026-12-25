"""A split set to cooling only in a room without sensor makes way in a uniform-mode group (#276, #533)."""

from __future__ import annotations

import pytest

from .test_shared_devices import House, _fresh_device_memory, device, room  # noqa: F401

SPLIT = "climate.split"
NEIGHBOUR = "climate.neighbour"
OUTDOOR_UNIT = "climate.outdoor_unit"


async def _run(house: House, cycles: int, *, reading: float) -> int:
    """Run *cycles*, the split reports what it does at *reading*; cycles the neighbour heated in."""
    heated = 0
    for _ in range(cycles):
        await house.cycle()
        split = house.states[SPLIT]
        action = "off" if split.state == "off" else "cooling" if reading > 24.0 else "idle"
        split.attributes.update(current_temperature=reading, hvac_action=action)
        heated += house.states[NEIGHBOUR].state == "heat"
    return heated


@pytest.mark.asyncio
@pytest.mark.parametrize("reading", [26.0, 22.5], ids=["cooling", "waiting"])
@pytest.mark.parametrize("radiator", [True, False])
@pytest.mark.parametrize("main_device", ["", OUTDOOR_UNIT])
async def test_the_neighbour_that_gets_cold_heats_soon(hass, mock_config_entry, reading, radiator, main_device):
    """The split's stop emptied the group: its pause kept the neighbour out until the split cooled again."""
    devices = [device(SPLIT, cool_only=True), *([device("climate.trv", "trv")] if radiator else [])]
    rooms = [
        room("living", devices=devices, climate_mode="auto", temperature_sensor=""),
        room("bedroom", devices=[device(NEIGHBOUR)], climate_mode="auto"),
    ]
    group = {
        "id": "g",
        "name": "Outdoor unit",
        "members": [SPLIT, NEIGHBOUR],
        "min_run_minutes": 15,
        "min_off_minutes": 5,
        "enforce_uniform_mode": True,
        "master_entity": main_device,
    }
    house = House(hass, mock_config_entry, rooms, settings={"compressor_groups": [group]}, bedroom=22.5)
    house.climate(OUTDOOR_UNIT)
    house.states["sensor.outdoor_temp"] = house._state("18.0")
    house.climate(SPLIT, current_temperature=26.0)
    await _run(house, 60, reading=26.0)
    assert house.states[SPLIT].state == "cool"

    house.temp("bedroom", 18.0)
    assert await _run(house, 60, reading=reading) >= 50
    assert house.states[SPLIT].state == "off"
    assert house.coordinator._compressor_manager.get_state("g").active_members == {NEIGHBOUR}


@pytest.mark.asyncio
async def test_a_split_without_a_cooling_target_is_no_demand(hass, mock_config_entry):
    """Custom override with a heating target only, in a room only this split serves."""
    override = {"override_type": "custom", "override_heat": 21.0, "override_cool": None, "override_until": None}
    rooms = [room("living", devices=[device(SPLIT, cool_only=True)], climate_mode="auto", temperature_sensor="")]
    rooms[0].update(override)
    group = {"id": "g", "name": "Outdoor unit", "members": [SPLIT], "master_entity": OUTDOOR_UNIT}
    house = House(hass, mock_config_entry, rooms, settings={"compressor_groups": [group]})
    house.climate(OUTDOOR_UNIT)
    for _ in range(3):
        await house.cycle(2)
    assert (house.states[SPLIT].state, house.states[OUTDOOR_UNIT].state) == ("off", "off")
    assert not house.coordinator._compressor_manager.get_state("g").active_members
