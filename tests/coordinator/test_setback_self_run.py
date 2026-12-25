"""The hour without demand of setback_auto_off starts when the unit stops running by itself (#692)."""

from __future__ import annotations

import pytest

from custom_components.roommind.const import MODE_HEATING, MODE_IDLE

from .test_shared_devices import FURNACE, House, device, room

OTHER = "climate.other"


@pytest.mark.asyncio
@pytest.mark.parametrize("areas", [("living",), ("living", "kitchen")], ids=["own", "shared"])
async def test_the_idle_hour_starts_when_the_unit_stops(hass, mock_config_entry, areas):
    unit = device(idle_action="setback", setback_offset=0, setback_auto_off=True, setpoint_mode="direct")
    house = House(hass, mock_config_entry, [room(a, devices=[unit]) for a in areas], **dict.fromkeys(areas, 22.0))
    house.climate(FURNACE, "heat", temperature=21.0, current_temperature=21.5)
    await house.cycle()
    house.climate(FURNACE, "heat", temperature=21.0, current_temperature=20.5, hvac_action="heating")

    def idle_since() -> float:
        if len(areas) > 1:
            return house.coordinator._shared._idle_since[FURNACE]
        return house.coordinator._idle_since["living"]

    for _ in range(4):
        live = await house.cycle(10)
        assert live["living"]["commanded_mode"] == MODE_IDLE
    assert house.states[FURNACE].state == "heat"
    assert idle_since() == house.now

    stopped = house.now
    house.climate(FURNACE, "heat", temperature=21.0, current_temperature=21.5, hvac_action="idle")
    for _ in range(3):
        await house.cycle(10)
    assert idle_since() == stopped


@pytest.mark.asyncio
async def test_a_device_that_stays_on_does_not_hold_the_hour(hass, mock_config_entry):
    """A unit held at its setback for good runs on, the one beside it still has its hour."""
    devices = [
        device(idle_action="setback", setback_auto_off=True),
        device(OTHER, idle_action="setback", setback_offset=0, setpoint_mode="direct"),
    ]
    house = House(hass, mock_config_entry, [room("living", devices=devices)], living=22.0)
    house.climate(FURNACE, "heat", temperature=19.0, current_temperature=22.0)
    house.climate(OTHER, "heat", temperature=21.0, current_temperature=21.5)
    await house.cycle()
    started = house.now
    house.climate(OTHER, "heat", temperature=21.0, current_temperature=20.5, hvac_action="heating")
    live = await house.cycle(10)
    assert set(live["living"]["setback"]["devices"]) == {FURNACE, OTHER}
    assert house.coordinator._idle_since["living"] == started


@pytest.mark.asyncio
async def test_a_unit_held_for_its_group_is_no_pause(hass, mock_config_entry):
    """The hour starts with the end of the compressor minimum run, not in the middle of it."""
    unit = device(idle_action="setback", setback_auto_off=True)
    group = {"id": "g", "name": "Outdoor unit", "members": [FURNACE], "min_run_minutes": 30, "min_off_minutes": 5}
    house = House(
        hass, mock_config_entry, [room("living", devices=[unit])], {"compressor_groups": [group]}, living=18.0
    )
    house.climate(FURNACE, "off", current_temperature=18.0)
    assert (await house.cycle())["living"]["commanded_mode"] == MODE_HEATING
    house.temp("living", 22.5)
    house.coordinator._mode_on_since["living"] -= 3600
    for _ in range(2):
        live = await house.cycle(5)
        assert live["living"]["commanded_mode"] == MODE_IDLE
        assert live["living"]["compressor_protection_reason"] == "min_run"
        assert house.coordinator._idle_since["living"] == house.now
