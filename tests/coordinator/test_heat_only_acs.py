"""Coordinator side of #476: an AC in a heat only room with thermostats sits heating out."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.roommind.const import MODE_HEATING

from .conftest import SAMPLE_ROOM, _create_coordinator, _make_store_mock, make_mock_states_get
from .test_shared_devices import House, device, room

AREA = "living_room_abc12345"
TRV = "climate.living_room"
AC = "climate.living_room_ac"
NEIGHBOUR_AC = "climate.bedroom_ac"

GROUP = {"id": "g1", "name": "Outdoor unit", "members": [AC, NEIGHBOUR_AC], "min_run_minutes": 15}


def _room(**overrides):
    room = {
        **SAMPLE_ROOM,
        "thermostats": [TRV],
        "acs": [AC],
        "devices": [
            {"entity_id": TRV, "type": "trv", "role": "auto", "heating_system_type": ""},
            {"entity_id": AC, "type": "ac", "role": "auto", "heating_system_type": ""},
        ],
        "climate_mode": "heat_only",
    }
    room.update(overrides)
    return room


def _ac_state():
    s = MagicMock()
    s.state = "off"
    s.attributes = {"hvac_modes": ["off", "heat", "cool"], "min_temp": 16.0, "max_temp": 30.0, "temperature": 21.0}
    return s


async def _run(hass, mock_config_entry, room):
    store = _make_store_mock({AREA: room}, settings={"compressor_groups": [GROUP]})
    hass.data = {"roommind": {"store": store}}
    base = make_mock_states_get(temp="18.0")
    ac = _ac_state()
    hass.states.get = MagicMock(side_effect=lambda eid: ac if eid == AC else base(eid))
    hass.services.async_call = AsyncMock()
    coordinator = _create_coordinator(hass, mock_config_entry)
    coordinator.data = await coordinator._async_update_data()
    return coordinator


def _ac_modes(hass):
    return [
        c.args[2].get("hvac_mode")
        for c in hass.services.async_call.call_args_list
        if c.args[1] == "set_hvac_mode" and c.args[2].get("entity_id") == AC
    ]


@pytest.mark.asyncio
async def test_heating_heat_only_room_keeps_the_ac_out(hass, mock_config_entry):
    coordinator = await _run(hass, mock_config_entry, _room())

    state = coordinator.data["rooms"][AREA]
    assert state["mode"] == MODE_HEATING
    assert "heat" not in _ac_modes(hass)
    # The outdoor unit never started, so it holds nobody to a minimum run.
    assert not coordinator._compressor_manager.check_must_stay_active(AC)
    assert state["compressor_protection_reason"] is None
    # The room's heating is no demand for the AC group.
    modes = coordinator._collect_member_room_modes(
        [AC, NEIGHBOUR_AC], coordinator.data["rooms"], {AREA: _room()}, {"climate_control_active": True}
    )
    assert modes == []


@pytest.mark.asyncio
async def test_heating_auto_room_still_uses_the_ac(hass, mock_config_entry):
    coordinator = await _run(hass, mock_config_entry, _room(climate_mode="auto"))

    assert coordinator.data["rooms"][AREA]["mode"] == MODE_HEATING
    assert "heat" in _ac_modes(hass)
    assert coordinator._compressor_manager.check_must_stay_active(AC)


@pytest.mark.asyncio
async def test_ac_left_running_keeps_its_minimum_run(hass, mock_config_entry):
    """Switching to heat only mid-run does not stop the outdoor unit before its minimum run."""
    room = _room(climate_mode="auto")
    coordinator = await _run(hass, mock_config_entry, room)
    assert coordinator._compressor_manager.check_must_stay_active(AC)

    room["climate_mode"] = "heat_only"
    hass.services.async_call.reset_mock()
    coordinator.data = await coordinator._async_update_data()

    assert "off" not in _ac_modes(hass)
    assert coordinator.data["rooms"][AREA]["compressor_protection_reason"] == "min_run"


@pytest.mark.asyncio
async def test_orchestration_still_routes_heat_only_heating_to_the_ac(hass, mock_config_entry):
    """Orchestration is the explicit choice to heat with the AC too, in heat only as well."""
    coordinator = await _run(hass, mock_config_entry, _room(heat_source_orchestration=True))

    state = coordinator.data["rooms"][AREA]
    assert state["active_heat_sources"] is not None
    assert "heat" in _ac_modes(hass)


@pytest.mark.asyncio
async def test_a_trv_in_a_boiler_group_still_counts_as_demand(hass, mock_config_entry):
    coordinator = await _run(hass, mock_config_entry, _room())

    modes = coordinator._collect_member_room_modes([TRV], coordinator.data["rooms"], {AREA: _room()}, {})
    assert modes == [MODE_HEATING]


@pytest.mark.asyncio
async def test_blocked_trv_idles_the_room_although_the_ac_is_free(hass, mock_config_entry):
    """The sitting-out AC must not keep the room in heating when its only heater is blocked."""
    coordinator = await _run(hass, mock_config_entry, _room())
    store = hass.data["roommind"]["store"]
    store.get_settings.return_value = {
        **store.get_settings.return_value,
        "compressor_groups": [GROUP, {"id": "g2", "name": "Boiler", "members": [TRV], "min_off_minutes": 30}],
    }
    coordinator._compressor_manager.load_groups(store.get_settings.return_value["compressor_groups"])
    coordinator._compressor_manager.update_member(TRV, False)
    with patch.object(coordinator._compressor_manager, "check_can_activate", lambda eid: eid != TRV):
        coordinator.data = await coordinator._async_update_data()

    assert coordinator.data["rooms"][AREA]["mode"] != MODE_HEATING


@pytest.mark.asyncio
async def test_device_setpoint_follows_the_direct_trv_alone(hass, mock_config_entry):
    room = _room()
    room["devices"][0]["setpoint_mode"] = "direct"
    coordinator = await _run(hass, mock_config_entry, room)

    state = coordinator.data["rooms"][AREA]
    assert state["mode"] == MODE_HEATING
    assert state["device_setpoint"] == state["heat_target"]


@pytest.mark.asyncio
async def test_ac_limit_at_the_heating_limit_keeps_the_orchestrated_ac_out(hass, mock_config_entry):
    """An AC heating limit at or above the outdoor heating limit: the AC never heats, like heat only."""
    room = _room(climate_mode="auto", heat_source_orchestration=True, heat_source_ac_min_outdoor=25.0)
    coordinator = await _run(hass, mock_config_entry, room)

    state = coordinator.data["rooms"][AREA]
    assert state["mode"] == MODE_HEATING
    assert state["active_heat_sources"] is None
    assert "heat" not in _ac_modes(hass)
    assert not coordinator._compressor_manager.check_must_stay_active(AC)
    modes = coordinator._collect_member_room_modes(
        [AC, NEIGHBOUR_AC], coordinator.data["rooms"], {AREA: room}, {"climate_control_active": True}
    )
    assert modes == []


@pytest.mark.asyncio
async def test_ac_limit_below_a_raised_heating_limit_keeps_the_ac_as_heat_source(hass, mock_config_entry):
    room = _room(climate_mode="auto", heat_source_orchestration=True, heat_source_ac_min_outdoor=25.0)
    store = _make_store_mock({AREA: room}, settings={"compressor_groups": [GROUP], "outdoor_heating_max": 28.0})
    hass.data = {"roommind": {"store": store}}
    base = make_mock_states_get(temp="18.0")
    ac = _ac_state()
    hass.states.get = MagicMock(side_effect=lambda eid: ac if eid == AC else base(eid))
    hass.services.async_call = AsyncMock()
    coordinator = _create_coordinator(hass, mock_config_entry)
    coordinator.data = await coordinator._async_update_data()

    assert coordinator.data["rooms"][AREA]["active_heat_sources"] is not None


def _cool_only(**overrides):
    room = _room(climate_mode="auto", **overrides)
    room["devices"][1]["cool_only"] = True
    return room


@pytest.mark.asyncio
@pytest.mark.parametrize("orchestration", [False, True])
async def test_a_cool_only_split_sits_heating_out(hass, mock_config_entry, orchestration):
    room = _cool_only(heat_source_orchestration=orchestration)
    coordinator = await _run(hass, mock_config_entry, room)

    state = coordinator.data["rooms"][AREA]
    assert (state["mode"], state["active_heat_sources"]) == (MODE_HEATING, None)
    assert "heat" not in _ac_modes(hass)
    assert not coordinator._compressor_manager.check_must_stay_active(AC)
    modes = coordinator._collect_member_room_modes(
        [AC, NEIGHBOUR_AC], coordinator.data["rooms"], {AREA: room}, {"climate_control_active": True}
    )
    assert modes == []


@pytest.mark.asyncio
async def test_a_heating_split_next_to_a_cool_only_one_stays_a_heat_source(hass, mock_config_entry):
    room = _cool_only(heat_source_orchestration=True)
    room["acs"] = [AC, NEIGHBOUR_AC]
    room["devices"].append({"entity_id": NEIGHBOUR_AC, "type": "ac", "role": "auto", "heating_system_type": ""})
    coordinator = await _run(hass, mock_config_entry, room)

    assert coordinator.data["rooms"][AREA]["active_heat_sources"] is not None
    assert "heat" not in _ac_modes(hass)


@pytest.mark.asyncio
async def test_a_warm_room_cools_with_its_cool_only_split(hass, mock_config_entry):
    store = _make_store_mock({AREA: _cool_only()}, settings={"compressor_groups": [GROUP]})
    hass.data = {"roommind": {"store": store}}
    base = make_mock_states_get(temp="29.0", outdoor_temp="28.0")
    ac = _ac_state()
    hass.states.get = MagicMock(side_effect=lambda eid: ac if eid == AC else base(eid))
    hass.services.async_call = AsyncMock()
    await _create_coordinator(hass, mock_config_entry)._async_update_data()
    assert "cool" in _ac_modes(hass)


def _managed_house(hass, mock_config_entry, *, outdoor, group=None):
    split = device(AC, cool_only=True)
    rooms = [
        room("living", devices=[split, device(TRV, "trv")], climate_mode="auto", temperature_sensor=""),
        room("bedroom", devices=[device(NEIGHBOUR_AC)], climate_mode="auto"),
    ]
    house = House(
        hass, mock_config_entry, rooms, settings={"compressor_groups": [{**GROUP, **(group or {})}]}, bedroom=19.0
    )
    house.states["sensor.outdoor_temp"] = house._state(outdoor)
    return house


@pytest.mark.asyncio
@pytest.mark.parametrize(("outdoor", "runs"), [("5.0", False), ("20.0", True)])
async def test_a_cool_only_split_without_room_sensor_counts_for_its_group_only_while_it_may_cool(
    hass, mock_config_entry, outdoor, runs
):
    """Counted as running while it is off, it ended the neighbour's minimum run early."""
    house = _managed_house(hass, mock_config_entry, outdoor=outdoor)
    await house.cycle()
    manager = house.coordinator._compressor_manager
    assert (house.states[AC].state == "cool", AC in manager.get_state("g1").active_members) == (runs, runs)
    assert manager.check_must_stay_active(NEIGHBOUR_AC) is not runs
    house.temp("bedroom", 24.0)
    await house.cycle(11)
    if not runs:
        assert house.states[NEIGHBOUR_AC].state == "heat"


@pytest.mark.asyncio
@pytest.mark.parametrize(("reading", "wanted"), [(27.0, ["cooling"]), (22.0, [])])
async def test_the_main_device_follows_a_cool_only_split_without_room_sensor(hass, mock_config_entry, reading, wanted):
    house = _managed_house(hass, mock_config_entry, outdoor="20.0")
    house.temp("bedroom", 22.0)
    await house.cycle()
    live = await house.cycle()
    house.climate(AC, state="cool", current_temperature=reading)
    coordinator, settings = house.coordinator, house.store.get_settings()
    assert live["living"]["commanded_mode"] == MODE_HEATING
    assert coordinator._collect_member_room_modes([AC], live, house.rooms, settings) == wanted
    assert coordinator._collect_member_room_modes([TRV], live, house.rooms, settings) == [MODE_HEATING]
    # Off it cools nothing, however warm the room reads
    house.climate(AC, state="off", current_temperature=reading)
    assert coordinator._collect_member_room_modes([AC], live, house.rooms, settings) == []


@pytest.mark.asyncio
async def test_a_cool_only_split_does_not_limit_what_the_furnace_is_sent(hass, mock_config_entry):
    furnace = "climate.furnace"
    rooms = [room("living", devices=[device(furnace), device(AC, cool_only=True)], climate_mode="auto")]
    house = House(hass, mock_config_entry, rooms, living=15.0)
    house.climate(AC, max_temp=22.0)
    await house.cycle()
    assert house.states[furnace].attributes["temperature"] > 22.0


@pytest.mark.asyncio
async def test_a_cool_only_split_without_a_cooling_target_does_not_count_for_its_group(hass, mock_config_entry):
    """Custom override with a heating target only: nothing for the split to do."""
    house = _managed_house(hass, mock_config_entry, outdoor="20.0")
    house.rooms["living"].update(
        override_type="custom", override_heat=22.0, override_cool=None, override_temp=22.0, override_until=None
    )
    await house.cycle()
    assert house.states[AC].state == "off"
    assert AC not in house.coordinator._compressor_manager.get_state("g1").active_members


@pytest.mark.asyncio
async def test_a_cool_only_split_finishes_its_minimum_run_when_it_gets_too_cold_to_cool(hass, mock_config_entry):
    house = _managed_house(hass, mock_config_entry, outdoor="16.5")
    house.temp("bedroom", 22.0)
    await house.cycle()
    assert house.states[AC].state == "cool"
    house.states["sensor.outdoor_temp"] = house._state("15.5")
    await house.cycle(2)
    assert house.states[AC].state == "cool"
    await house.cycle(20)
    assert house.states[AC].state == "off"


@pytest.mark.asyncio
@pytest.mark.parametrize("reading", [21.0, 27.0])
async def test_a_cool_only_split_makes_way_for_a_heating_uniform_group(hass, mock_config_entry, reading):
    house = _managed_house(hass, mock_config_entry, outdoor="20.0", group={"enforce_uniform_mode": True})
    for _ in range(4):
        await house.cycle(3)
        running = house.states[AC].state == "cool" and reading > 24.0
        house.states[AC].attributes.update(current_temperature=reading, hvac_action="cooling" if running else "idle")
    assert (house.states[NEIGHBOUR_AC].state, house.states[AC].state) == ("heat", "off")
    # Sitting out it holds no compressor run
    assert AC not in house.coordinator._compressor_manager.get_state("g1").active_members


@pytest.mark.asyncio
async def test_a_cooling_split_is_no_demand_while_its_room_has_a_sensor(hass, mock_config_entry):
    """Heating is no placeholder there: a unit still in cool is on its way off."""
    rooms = [room("living", devices=[device(AC, cool_only=True), device(TRV, "trv")], climate_mode="auto")]
    house = House(hass, mock_config_entry, rooms, settings={"compressor_groups": [GROUP]}, living=18.0)
    live = await house.cycle()
    house.climate(AC, state="cool", current_temperature=27.0, hvac_action="cooling")
    modes = house.coordinator._collect_member_room_modes([AC], live, house.rooms, house.store.get_settings())
    assert modes == []
