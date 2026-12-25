"""Heat only keeps the ACs of a room with thermostats off (#476).

The mode promises "only uses thermostats, ACs stay off". Since heat-capable ACs
take part in heating (#23) they heated in heat_only rooms all the same. A room
with ACs only keeps heating with them, it has nothing else to heat with.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from custom_components.roommind.const import TargetTemps
from custom_components.roommind.control.mpc_controller import (
    MPCController,
    ac_heating_excluded,
    acs_not_heating,
    check_acs_can_heat,
    get_can_heat_cool,
)
from custom_components.roommind.control.thermal_model import RoomModelManager
from custom_components.roommind.managers.heat_source_orchestrator import DeviceCommand, HeatSourcePlan

from .conftest import build_hass, make_room

TRV = "climate.living_trv"
AC = "climate.hp"


def _state(state: str, modes: list[str], **attrs):
    s = MagicMock()
    s.state = state
    s.attributes = {"hvac_modes": modes, "min_temp": 16.0, "max_temp": 30.0, "temperature": 21.0, **attrs}
    return s


def _hass(ac_state="off"):
    hass = build_hass()
    states = {
        TRV: _state("off", ["heat", "off"], min_temp=5.0),
        AC: _state(ac_state, ["off", "heat", "cool", "heat_cool", "fan_only"]),
    }
    hass.states.get = MagicMock(side_effect=states.get)
    return hass


def _ctrl(hass, room, *, external=True):
    return MPCController(
        hass,
        room,
        model_manager=RoomModelManager(),
        outdoor_temp=5.0,
        settings={},
        has_external_sensor=external,
    )


def _calls(hass, eid, service=None):
    return [
        c[0][2]
        for c in hass.services.async_call.call_args_list
        if c[0][2].get("entity_id") == eid and (service is None or c[0][1] == service)
    ]


def _heats(hass, eid) -> bool:
    return any(c.get("hvac_mode") in ("heat", "heat_cool", "auto") for c in _calls(hass, eid, "set_hvac_mode"))


def test_excluded_only_in_heat_only_rooms_with_thermostats():
    assert ac_heating_excluded(make_room(climate_mode="heat_only", acs=[AC]), outdoor_heating_max=22.0)
    assert not ac_heating_excluded(make_room(climate_mode="auto", acs=[AC]), outdoor_heating_max=22.0)
    assert not ac_heating_excluded(
        make_room(climate_mode="heat_only", thermostats=[], acs=[AC]), outdoor_heating_max=22.0
    )


def test_orchestration_keeps_the_ac_as_heat_source():
    orchestrated = make_room(climate_mode="heat_only", acs=[AC], heat_source_orchestration=True)
    assert not ac_heating_excluded(orchestrated, outdoor_heating_max=22.0)
    # Without an external sensor orchestration does not run, so the flag changes nothing.
    assert ac_heating_excluded({**orchestrated, "temperature_sensor": ""}, outdoor_heating_max=22.0)


@pytest.mark.parametrize("mode", ["auto", "heat_only"])
def test_ac_limit_at_the_heating_limit_keeps_the_ac_from_heating(mode):
    orchestrated = make_room(climate_mode=mode, acs=[AC], heat_source_orchestration=True)
    assert ac_heating_excluded({**orchestrated, "heat_source_ac_min_outdoor": 22.0}, outdoor_heating_max=22.0)
    assert ac_heating_excluded({**orchestrated, "heat_source_ac_min_outdoor": 30.0}, outdoor_heating_max=22.0)
    assert not ac_heating_excluded({**orchestrated, "heat_source_ac_min_outdoor": 21.5}, outdoor_heating_max=22.0)
    assert not check_acs_can_heat(
        _hass(), {**orchestrated, "heat_source_ac_min_outdoor": 25.0}, outdoor_heating_max=22.0
    )


def test_ac_limit_needs_orchestration_and_thermostats():
    stale = make_room(climate_mode="auto", acs=[AC], heat_source_ac_min_outdoor=30.0)
    assert not ac_heating_excluded(stale, outdoor_heating_max=22.0)
    ac_only = make_room(
        climate_mode="auto", thermostats=[], acs=[AC], heat_source_orchestration=True, heat_source_ac_min_outdoor=30.0
    )
    assert not ac_heating_excluded(ac_only, outdoor_heating_max=22.0)
    unsensored = make_room(
        climate_mode="auto", acs=[AC], heat_source_orchestration=True, heat_source_ac_min_outdoor=30.0
    )
    assert not ac_heating_excluded({**unsensored, "temperature_sensor": ""}, outdoor_heating_max=22.0)


def test_heat_only_room_with_thermostats_does_not_count_the_ac_as_heater():
    hass = _hass()
    mixed = make_room(climate_mode="heat_only", acs=[AC])
    assert not check_acs_can_heat(hass, mixed, outdoor_heating_max=22.0)
    assert check_acs_can_heat(hass, make_room(climate_mode="auto", acs=[AC]), outdoor_heating_max=22.0)
    assert check_acs_can_heat(
        hass, make_room(climate_mode="heat_only", thermostats=[], acs=[AC]), outdoor_heating_max=22.0
    )


def test_ac_only_heat_only_room_can_still_heat():
    hass = _hass()
    room = make_room(climate_mode="heat_only", thermostats=[], acs=[AC])
    can_heat, can_cool = get_can_heat_cool(room, acs_can_heat=check_acs_can_heat(hass, room, outdoor_heating_max=22.0))
    assert can_heat and not can_cool


@pytest.mark.asyncio
@pytest.mark.parametrize("external", [True, False], ids=["full_control", "managed"])
async def test_heating_in_heat_only_room_leaves_the_ac_off(external):
    hass = _hass()
    ctrl = _ctrl(hass, make_room(climate_mode="heat_only", acs=[AC]), external=external)
    await ctrl.async_apply("heating", 21.0, power_fraction=1.0, current_temp=18.0)

    assert _heats(hass, TRV)
    assert not _heats(hass, AC)
    assert not _calls(hass, AC, "set_temperature")


@pytest.mark.asyncio
async def test_heating_switches_off_an_ac_left_heating():
    hass = _hass(ac_state="heat")
    ctrl = _ctrl(hass, make_room(climate_mode="heat_only", acs=[AC]))
    await ctrl.async_apply("heating", 21.0, power_fraction=1.0, current_temp=18.0)

    assert {"entity_id": AC, "hvac_mode": "off"} in _calls(hass, AC, "set_hvac_mode")


@pytest.mark.asyncio
async def test_heating_keeps_the_acs_idle_action():
    """An AC idling in fan_only must not toggle off/fan_only with every heating run."""
    hass = _hass(ac_state="fan_only")
    room = make_room(climate_mode="heat_only", acs=[AC])
    room["devices"][1]["idle_action"] = "fan_only"
    ctrl = _ctrl(hass, room)
    await ctrl.async_apply("heating", 21.0, power_fraction=1.0, current_temp=18.0)

    assert not any(c.get("hvac_mode") == "off" for c in _calls(hass, AC, "set_hvac_mode"))
    assert not _heats(hass, AC)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["heating", "idle"])
async def test_setback_ac_left_heating_ends_in_off(mode):
    """The setback keeps the current hvac mode, so a unit left in heat would go on heating."""
    hass = _hass(ac_state="heat")
    room = make_room(climate_mode="heat_only", acs=[AC])
    room["devices"][1]["idle_action"] = "setback"
    ctrl = _ctrl(hass, room)
    await ctrl.async_apply(mode, 21.0, power_fraction=1.0, current_temp=18.0)

    assert {"entity_id": AC, "hvac_mode": "off"} in _calls(hass, AC, "set_hvac_mode")


@pytest.mark.asyncio
async def test_ac_only_heat_only_room_heats_with_the_ac():
    hass = _hass()
    ctrl = _ctrl(hass, make_room(climate_mode="heat_only", thermostats=[], acs=[AC]))
    await ctrl.async_apply("heating", 21.0, power_fraction=1.0, current_temp=18.0)

    assert _heats(hass, AC)


@pytest.mark.asyncio
async def test_auto_room_still_heats_with_the_ac():
    hass = _hass()
    ctrl = _ctrl(hass, make_room(climate_mode="auto", acs=[AC]))
    await ctrl.async_apply("heating", 21.0, power_fraction=1.0, current_temp=18.0)

    assert _heats(hass, AC)


def _barred_room(**overrides):
    return make_room(
        climate_mode="auto", acs=[AC], heat_source_orchestration=True, heat_source_ac_min_outdoor=25.0, **overrides
    )


@pytest.mark.asyncio
async def test_ac_barred_from_heating_sits_heating_out_but_cools():
    hass = _hass()
    ctrl = _ctrl(hass, _barred_room())
    await ctrl.async_apply("heating", 21.0, power_fraction=1.0, current_temp=18.0)
    assert _heats(hass, TRV)
    assert not _heats(hass, AC)

    hass = _hass()
    ctrl = _ctrl(hass, _barred_room())
    await ctrl.async_apply("cooling", 24.0, power_fraction=1.0, current_temp=26.0)
    assert any(c.get("hvac_mode") == "cool" for c in _calls(hass, AC, "set_hvac_mode"))


@pytest.mark.asyncio
async def test_idle_keeps_the_cooling_setback_of_an_ac_barred_from_heating():
    """In an auto room the barred AC still cools, so its cooling setback must not end in off."""
    hass = _hass(ac_state="cool")
    room = _barred_room()
    room["devices"][1]["idle_action"] = "setback"
    ctrl = _ctrl(hass, room)
    await ctrl.async_apply("idle", 21.0, power_fraction=0.0, current_temp=22.0)

    assert {"entity_id": AC, "hvac_mode": "off"} not in _calls(hass, AC, "set_hvac_mode")


@pytest.mark.asyncio
async def test_idle_ends_a_heating_setback_of_an_ac_barred_from_heating():
    """A unit left in heat (earlier orchestrated run, remote) would go on heating in its setback."""
    hass = _hass(ac_state="heat")
    room = _barred_room()
    room["devices"][1]["idle_action"] = "setback"
    ctrl = _ctrl(hass, room)
    await ctrl.async_apply("idle", 21.0, power_fraction=0.0, current_temp=22.0)

    assert {"entity_id": AC, "hvac_mode": "off"} in _calls(hass, AC, "set_hvac_mode")


SPLIT = "climate.split"


def _cool_only_room(*, thermostats=(TRV,), others=(), **overrides):
    """The split only cools, the room's other devices heat."""
    room = make_room(thermostats=list(thermostats), acs=[*others, AC], **overrides)
    room["devices"][-1]["cool_only"] = True
    return room


def test_a_cool_only_ac_never_counts_as_heater():
    hass = _hass()
    room = _cool_only_room(others=[SPLIT])
    assert acs_not_heating(room, outdoor_heating_max=22.0) == {AC}
    assert acs_not_heating({**room, "climate_mode": "heat_only"}, outdoor_heating_max=22.0) == {AC, SPLIT}
    # The other unit reports nothing yet
    assert not check_acs_can_heat(hass, room, outdoor_heating_max=22.0)
    # Alone in its room it still only cools
    alone = _cool_only_room(thermostats=[])
    assert not check_acs_can_heat(hass, alone, outdoor_heating_max=22.0)
    assert get_can_heat_cool(alone, acs_can_heat=False) == (False, True)


@pytest.mark.asyncio
@pytest.mark.parametrize("idle_action", ["off", "setback"])
async def test_a_cool_only_split_leaves_heating_to_the_furnace(idle_action):
    hass = _hass(ac_state="heat")
    states = {
        SPLIT: _state("off", ["off", "heat"]),
        AC: hass.states.get(AC),
    }
    hass.states.get = MagicMock(side_effect=states.get)
    room = _cool_only_room(thermostats=[], others=[SPLIT])
    room["devices"][-1]["idle_action"] = idle_action
    await _ctrl(hass, room).async_apply("heating", 21.0, power_fraction=1.0, current_temp=18.0)

    assert _heats(hass, SPLIT)
    assert {"entity_id": AC, "hvac_mode": "off"} in _calls(hass, AC, "set_hvac_mode")
    assert not _heats(hass, AC)


@pytest.mark.asyncio
async def test_a_cool_only_split_cools():
    hass = _hass()
    await _ctrl(hass, _cool_only_room()).async_apply("cooling", 24.0, power_fraction=1.0, current_temp=26.0)
    assert any(c.get("hvac_mode") == "cool" for c in _calls(hass, AC, "set_hvac_mode"))


@pytest.mark.asyncio
@pytest.mark.parametrize(("group", "cools"), [(None, True), ("cool", True), ("heat", False)])
async def test_a_cool_only_split_without_room_sensor_waits_in_cool(group, cools):
    """Its own heat_cool would heat; next to an outdoor unit that heats it stays off."""
    hass = _hass()
    ctrl = _ctrl(hass, _cool_only_room(), external=False)
    ctrl.outdoor_temp = 20.0
    await ctrl.async_apply(
        "heating",
        TargetTemps(heat=21.0, cool=24.0),
        power_fraction=1.0,
        current_temp=22.0,
        compressor_group_modes={AC: group} if group else None,
    )
    assert not _heats(hass, AC)
    modes = [c["hvac_mode"] for c in _calls(hass, AC, "set_hvac_mode")]
    temps = [c["temperature"] for c in _calls(hass, AC, "set_temperature")]
    assert (modes == ["cool"], temps == [24.0]) == (cools, cools)


@pytest.mark.asyncio
async def test_orchestrated_heating_leaves_the_cool_only_split_out():
    hass = _hass(ac_state="heat")
    room = _cool_only_room(others=[SPLIT], heat_source_orchestration=True)
    plan = HeatSourcePlan(
        commands=[
            DeviceCommand(entity_id=TRV, role="primary", device_type="trv", active=True, power_fraction=1.0, reason="t")
        ],
        active_sources="primary",
        reason="t",
    )
    await _ctrl(hass, room).async_apply("heating", 21.0, power_fraction=1.0, current_temp=18.0, heat_source_plan=plan)
    assert _heats(hass, TRV)
    assert {"entity_id": AC, "hvac_mode": "off"} in _calls(hass, AC, "set_hvac_mode")

    # Its group still holds the compressor: no off before the min run is over
    hass.services.async_call.reset_mock()
    await _ctrl(hass, room).async_apply(
        "heating",
        21.0,
        power_fraction=1.0,
        current_temp=18.0,
        heat_source_plan=plan,
        compressor_forced_on={AC},
    )
    assert not _calls(hass, AC, "set_hvac_mode")
