"""A room thermostat as the main device of a shared system: setpoint from the rooms' needs (#642)."""

from __future__ import annotations

import pytest

from custom_components.roommind.const import MODE_HEATING, MODE_IDLE
from custom_components.roommind.control import mpc_controller

from .test_shared_devices import House, device, room

BOILER = "climate.boiler"


@pytest.fixture(autouse=True)
def _fresh_device_memory():
    mpc_controller.clear_command_cache()
    yield
    mpc_controller.clear_command_cache()


def trv(area: str) -> dict:
    return device(f"climate.{area}_trv", "trv")


def group(*areas: str, **kw) -> dict:
    return {
        "id": "g",
        "name": "Boiler",
        "members": [f"climate.{a}_trv" for a in areas],
        "master_entity": BOILER,
        "min_run_minutes": 1,
        "min_off_minutes": 1,
        "setpoint_source": "rooms",
        "off_temperature": 10,
        **kw,
    }


def build(hass, entry, grp: dict, *rooms: dict, **temps: float) -> House:
    house = House(hass, entry, list(rooms), settings={"compressor_groups": [grp]}, **temps)
    house.climate(BOILER, hvac_modes=["off", "heat"], min_temp=5.0, max_temp=25.0, supported_features=1)
    house.states[BOILER].attributes["current_temperature"] = 19.0
    return house


def boiler(house: House) -> tuple[str, float]:
    state = house.states[BOILER]
    return state.state, state.attributes["temperature"]


# --- the thermostat hangs somewhere RoomMind does not control -----------------------


def _outside(hass, entry, bedroom: float, office: float, **kw) -> House:
    rooms = [room(a, devices=[trv(a)]) for a in ("bedroom", "office")]
    return build(hass, entry, group("bedroom", "office", **kw), *rooms, bedroom=bedroom, office=office)


async def test_the_setpoint_comes_from_the_coldest_room_and_falls_as_it_warms(hass, mock_config_entry):
    house = _outside(hass, mock_config_entry, bedroom=20.0, office=20.6)
    await house.cycle()
    assert boiler(house) == ("heat", 23.0)
    await house.cycle()
    assert house.commands(BOILER) == []
    house.temp("bedroom", 20.6)
    await house.cycle()
    assert boiler(house) == ("heat", 22.0)


async def test_it_rests_on_its_off_temperature(hass, mock_config_entry):
    house = _outside(hass, mock_config_entry, bedroom=20.0, office=20.6)
    await house.cycle()
    for area in ("bedroom", "office"):
        house.temp(area, 22.0)
    await house.cycle(20)
    assert boiler(house) == ("off", 10)


async def test_a_fixed_setpoint_stays_fixed(hass, mock_config_entry):
    house = _outside(hass, mock_config_entry, 20.0, 20.6, setpoint_source="fixed", on_temperature=24)
    await house.cycle()
    assert boiler(house) == ("heat", 24)


# --- the thermostat is also the device of its own room --------------------------------


def _own_room(hass, entry, living: float, bedroom: float, living_kw: dict | None = None, **kw) -> House:
    rooms = [
        room("living", devices=[device(BOILER, "trv")], **(living_kw or {})),
        room("bedroom", devices=[trv("bedroom")]),
    ]
    return build(hass, entry, group("bedroom", **kw), *rooms, living=living, bedroom=bedroom)


async def test_room_and_group_agree_on_one_command(hass, mock_config_entry):
    house = _own_room(hass, mock_config_entry, living=21.2, bedroom=19.0)
    rooms = await house.cycle()
    assert boiler(house) == ("heat", 22.0)
    assert rooms["living"]["mode"] == MODE_HEATING, "its radiator gets hot as well"
    for _ in range(3):
        await house.cycle()
        assert house.commands(BOILER) == []
    live = house.coordinator.shared_devices_live()[0]
    assert (live["entity_id"], live["lead"]) == (BOILER, "bedroom")


async def test_a_too_warm_own_room_holds_the_boiler_back(hass, mock_config_entry):
    house = _own_room(hass, mock_config_entry, living=23.5, bedroom=20.5)
    await house.cycle()
    assert boiler(house)[0] == "off"
    manager = house.coordinator._compressor_manager
    # The bedroom's model must not learn that its open valve brings no heat
    assert manager.supply_withheld(["climate.bedroom_trv"], "heat")
    house.temp("living", 21.0)
    await house.cycle(10)
    assert boiler(house)[0] == "heat"
    assert not manager.supply_withheld(["climate.bedroom_trv"], "heat")


async def test_a_valve_in_the_own_room_ends_its_say(hass, mock_config_entry):
    rooms = [
        room("living", devices=[device(BOILER, "trv"), trv("living")]),
        room("bedroom", devices=[trv("bedroom")]),
    ]
    house = build(hass, mock_config_entry, group("living", "bedroom"), *rooms, living=23.5, bedroom=20.5)
    await house.cycle()
    assert boiler(house)[0] == "heat"


async def test_the_own_room_alone_runs_the_boiler(hass, mock_config_entry):
    house = _own_room(hass, mock_config_entry, living=19.0, bedroom=22.0)
    await house.cycle()
    assert boiler(house) == ("heat", 22.0)
    house.temp("living", 22.0)
    await house.cycle(20)
    assert boiler(house) == ("off", 10)
    assert house.coordinator._compressor_manager.get_state("g").master_action == "idle"


async def test_an_open_window_in_the_own_room_leaves_the_others_their_heat(hass, mock_config_entry):
    kw = {"window_sensors": ["binary_sensor.window"]}
    house = _own_room(hass, mock_config_entry, living=19.0, bedroom=20.0, living_kw=kw)
    house.states["binary_sensor.window"] = house._state("on")
    await house.cycle()
    assert boiler(house)[0] == "heat"
    house.temp("bedroom", 22.0)
    await house.cycle(20)
    assert boiler(house)[0] == "off"


@pytest.mark.parametrize("on_temperature", [24, None])
async def test_a_fixed_or_no_setpoint_no_longer_fights_the_own_room(hass, mock_config_entry, on_temperature):
    kw = {"setpoint_source": "fixed", "on_temperature": on_temperature}
    if on_temperature is None:
        kw["off_temperature"] = None
    house = _own_room(hass, mock_config_entry, living=21.2, bedroom=19.0, **kw)
    await house.cycle()
    assert boiler(house)[0] == "heat"
    if on_temperature is not None:
        assert boiler(house)[1] == on_temperature
    for _ in range(3):
        await house.cycle()
        assert house.commands(BOILER) == []


async def test_the_groups_run_on_still_counts(hass, mock_config_entry):
    house = _own_room(hass, mock_config_entry, living=21.0, bedroom=19.0, run_on_seconds=900)
    await house.cycle()
    house.temp("bedroom", 22.0)
    rooms = await house.cycle(11)
    assert rooms["bedroom"]["commanded_mode"] == MODE_IDLE
    assert boiler(house)[0] == "heat"
    await house.cycle(16)
    assert boiler(house)[0] == "off"


async def test_a_group_waiting_for_its_first_reading_keeps_the_boiler(hass, mock_config_entry):
    house = _own_room(hass, mock_config_entry, living=21.2, bedroom=19.0)
    house.states["sensor.bedroom"] = house._state("unavailable")
    house.climate(BOILER, "heat", hvac_modes=["off", "heat"], hvac_action="heating", temperature=22.0)
    await house.cycle()
    assert house.states[BOILER].state == "heat"


async def test_the_script_follows_the_boiler(hass, mock_config_entry):
    house = _own_room(hass, mock_config_entry, living=21.2, bedroom=19.0, action_script="script.pump")
    house.states["script.pump"] = house._state("off")
    await house.cycle()
    calls = [c.args for c in hass.services.async_call.await_args_list if c.args[0] == "script"]
    assert [c[2]["variables"]["action"] for c in calls] == ["heat"]


# --- review of the own-room path -------------------------------------------------------


async def test_a_furnace_with_dampers_also_runs_for_the_group(hass, mock_config_entry):
    vents = {a: device(BOILER, "ac", damper_entities=[f"cover.{a}"]) for a in ("living", "kitchen")}
    rooms = [room(a, devices=[vents[a]]) for a in vents] + [room("bedroom", devices=[trv("bedroom")])]
    house = build(hass, mock_config_entry, group("bedroom"), *rooms, living=21.2, kitchen=21.2, bedroom=19.0)
    for a in vents:
        house.vent(f"cover.{a}", 100)
    for _ in range(4):
        await house.cycle()
    assert boiler(house)[0] == "heat"


async def test_the_fan_only_counts_rooms_on_its_ducts(hass, mock_config_entry):
    kw = {"idle_action": "off", "circulate": True}
    rooms = [room(a, devices=[device(BOILER, "ac", **kw)]) for a in ("living", "kitchen")]
    rooms.append(room("bedroom", devices=[trv("bedroom")]))
    house = build(hass, mock_config_entry, group("bedroom"), *rooms, living=24.0, kitchen=24.0, bedroom=19.0)
    house.climate(BOILER, hvac_modes=["off", "heat", "fan_only"], supported_features=1)
    await house.cycle()
    await house.cycle(20)
    assert boiler(house)[0] == "off"
    # Its own rooms apart: now the air helps, off temperature or not
    house.temp("kitchen", 20.95)
    house.temp("bedroom", 22.0)
    house.temp("living", 24.5)
    await house.cycle(20)
    assert boiler(house)[0] == "fan_only"


@pytest.mark.parametrize("kw", [{}, {"setpoint_source": "fixed", "on_temperature": 24}])
async def test_an_own_room_without_a_sensor_keeps_its_target(hass, mock_config_entry, kw):
    living = {"temperature_sensor": ""}
    house = _own_room(
        hass, mock_config_entry, living=0, bedroom=22.0, living_kw=living, action_script="script.pump", **kw
    )
    house.states["script.pump"] = house._state("off")
    for _ in range(12):
        await house.cycle(5)
    assert boiler(house) == ("heat", 21.0)
    assert house.coordinator._compressor_manager.get_state("g").master_action == "idle"
    house.temp("bedroom", 19.0)
    await house.cycle()
    assert boiler(house)[1] > 21.0
    house.temp("bedroom", 22.0)
    await house.cycle(20)
    assert boiler(house) == ("heat", 21.0)


async def test_a_room_with_its_own_valve_learns_from_the_valve(hass, mock_config_entry):
    rooms = [
        room("living", devices=[device(BOILER, "trv"), trv("living")]),
        room("bedroom", devices=[trv("bedroom")]),
    ]
    house = build(hass, mock_config_entry, group("living", "bedroom"), *rooms, living=23.0, bedroom=19.0)
    states = {}
    for _ in range(4):
        states = await house.cycle()
    assert boiler(house)[0] == "heat"
    assert states["living"]["mode"] == MODE_IDLE
    assert house.coordinator.previous_delivered_mode("living") == MODE_IDLE
    house.temp("living", 19.0)
    for _ in range(3):
        states = await house.cycle()
    assert states["living"]["mode"] == MODE_HEATING
    assert house.coordinator.previous_delivered_mode("living") == MODE_HEATING


async def test_an_own_room_with_a_valve_counts_like_any_group_room(hass, mock_config_entry):
    rooms = [
        room("living", devices=[device(BOILER, "trv"), trv("living")]),
        room("bedroom", devices=[trv("bedroom")]),
    ]
    house = build(hass, mock_config_entry, group("living", "bedroom", min_rooms=2), *rooms, living=19.0, bedroom=22.0)
    await house.cycle()
    assert boiler(house)[0] == "off"
    house.temp("bedroom", 19.0)
    await house.cycle(10)
    assert boiler(house)[0] == "heat"
    areas = [r["area_id"] for r in house.coordinator.shared_devices_live()[0]["rooms"]]
    assert sorted(areas) == ["bedroom", "living"]


async def test_a_boiler_ignores_a_group_room_that_cools(hass, mock_config_entry):
    bedroom = room("bedroom", devices=[trv("bedroom"), device("climate.bedroom_ac")], climate_mode="auto")
    rooms = [room("living", devices=[device(BOILER, "trv")]), bedroom]
    house = build(
        hass, mock_config_entry, group("bedroom", action_script="script.pump"), *rooms, living=21.5, bedroom=28.0
    )
    house.states["script.pump"] = house._state("off")
    house.states["sensor.outdoor_temp"] = house._state("20.0")
    states = await house.cycle()
    assert states["bedroom"]["mode"] == "cooling"
    assert states["living"]["mode"] == MODE_IDLE
    house.temp("living", 18.0)
    await house.cycle()
    assert boiler(house)[0] == "heat"
    calls = [
        c.args[2]["variables"]["action"] for c in hass.services.async_call.await_args_list if c.args[0] == "script"
    ]
    assert "cool" not in calls


@pytest.mark.parametrize(("turn", "target"), [(-0.5, 20.5), (1.0, 22.0)])
async def test_a_turn_on_a_thermostat_led_by_the_group_counts_from_the_rooms_target(
    hass, mock_config_entry, turn, target
):
    kw = {"follow_device_setpoint": True}
    house = _own_room(hass, mock_config_entry, living=21.2, bedroom=19.0, living_kw=kw)
    for _ in range(3):
        await house.cycle()
    # Without the service events of a real Home Assistant the first own command counts as a turn too
    house.rooms["living"].update(override_heat=None, override_cool=None, override_type=None)
    await house.cycle()
    shown = boiler(house)[1]
    state = house.states[BOILER]
    house.states[BOILER] = house._state(state.state, **{**state.attributes, "temperature": shown + turn})
    await house.cycle()
    assert house.rooms["living"]["override_heat"] == pytest.approx(target)


def _heat_pump(hass, entry, living: float, bedroom: float, *, living_mode: str = "cool_only", **kw) -> House:
    rooms = [
        room("living", devices=[device(BOILER)], climate_mode=living_mode),
        room("bedroom", devices=[device("climate.bedroom_ac")], climate_mode="cool_only"),
    ]
    grp = {**group("bedroom", **kw), "members": ["climate.bedroom_ac"]}
    house = build(hass, entry, grp, *rooms, living=living, bedroom=bedroom)
    house.climate(BOILER, supported_features=1, min_temp=16.0)
    house.states["sensor.outdoor_temp"] = house._state("20.0")
    return house


async def test_a_member_in_another_mode_does_not_stop_a_running_uniform_group(hass, mock_config_entry):
    house = _heat_pump(hass, mock_config_entry, 23.0, 28.0, enforce_uniform_mode=True)
    house.rooms["other"] = room("other", devices=[device("climate.other_ac")], climate_control_enabled=False)
    house.climate("climate.other_ac")
    house.temp("other", 23.0)
    house.store.get_settings()["compressor_groups"][0]["members"].append("climate.other_ac")
    for _ in range(3):
        await house.cycle()
    assert boiler(house)[0] == "cool"
    house.climate("climate.other_ac", "heat", hvac_action="heating")
    for _ in range(6):
        await house.cycle(1)
        assert boiler(house)[0] == "cool"


async def test_the_own_room_does_not_turn_a_uniform_group_that_cools(hass, mock_config_entry):
    kw = {"enforce_uniform_mode": True, "conflict_resolution": "cooling_priority"}
    house = _heat_pump(hass, mock_config_entry, 18.5, 29.0, living_mode="heat_only", **kw)
    for _ in range(4):
        await house.cycle()
        assert boiler(house)[0] == "cool"


async def test_a_drying_member_starts_the_master(hass, mock_config_entry):
    house = _heat_pump(hass, mock_config_entry, 24.0, 23.0)
    wishes = [("bedroom", MODE_IDLE, True)]
    house.coordinator._member_room_wishes = lambda *a: wishes
    await house.cycle()
    assert boiler(house)[0] == "cool"


async def test_a_zone_opens_for_the_group_before_the_master_starts(hass, mock_config_entry):
    house = _heat_pump(hass, mock_config_entry, 28.0, 23.0)
    await house.cycle()
    assert boiler(house)[0] == "cool"
    assert house.states["climate.bedroom_ac"].state == "off", "the own room alone needs no zone"

    house = _heat_pump(hass, mock_config_entry, 23.0, 28.0)
    woken: list[int] = []

    async def wake(*args) -> None:
        woken.append(len(house.commands(BOILER)))

    house.coordinator._async_wake_member_zone = wake
    await house.cycle()
    assert woken == [0]
    assert boiler(house)[0] == "cool"


async def test_a_thermostat_that_heats_only_as_a_range_still_starts(hass, mock_config_entry):
    house = _own_room(hass, mock_config_entry, living=21.2, bedroom=19.0)
    house.climate(BOILER, hvac_modes=["off", "heat_cool"], supported_features=1)
    await house.cycle()
    assert boiler(house)[0] == "heat_cool"


def _uniform_auto(hass, entry, living: float, bedroom: float, **kw) -> House:
    house = _heat_pump(hass, entry, living, bedroom, living_mode="auto", enforce_uniform_mode=True, **kw)
    house.rooms["bedroom"]["climate_mode"] = "auto"
    return house


@pytest.mark.parametrize(
    ("living", "bedroom", "priority", "expected"),
    [
        (18.5, 26.0, "heating_priority", "heat"),
        (18.5, 28.0, "heating_priority", "heat"),
        (18.5, 29.0, "cooling_priority", "cool"),
        # Cooling would take the living room further off than it helps the bedroom
        (17.0, 25.5, "cooling_priority", "heat"),
    ],
)
async def test_a_uniform_group_and_the_own_room_in_conflict_always_run_for_one_of_them(
    hass, mock_config_entry, living, bedroom, priority, expected
):
    house = _uniform_auto(hass, mock_config_entry, living, bedroom, conflict_resolution=priority)
    for i in range(6):
        await house.cycle()
        # The bedroom's unit had started to cool: the group turns once it stopped
        assert boiler(house)[0] == expected or i < 2
        assert boiler(house)[0] in ("off", expected)
    assert house.states["climate.bedroom_ac"].state in ("off", expected)


async def test_a_waiting_own_room_says_why(hass, mock_config_entry):
    house = _uniform_auto(hass, mock_config_entry, 18.5, 26.0)
    rooms = await house.cycle()
    assert rooms["living"]["compressor_protection_reason"] == "uniform_mode"
    assert rooms["living"]["uniform_group_mode"] is None, "the group is turning its way"
    await house.cycle()
    rooms = await house.cycle()
    assert rooms["living"]["compressor_protection_reason"] is None
    assert rooms["bedroom"]["uniform_group_mode"] == "heat"


async def test_the_uniform_group_turns_once_the_own_room_is_warm(hass, mock_config_entry):
    house = _uniform_auto(hass, mock_config_entry, 18.5, 28.0)
    for _ in range(3):
        await house.cycle()
    assert boiler(house)[0] == "heat"
    house.temp("living", 21.5)
    await house.cycle(20)
    for _ in range(4):
        await house.cycle(5)
    assert boiler(house)[0] == "cool"
    assert house.states["climate.bedroom_ac"].state == "cool"


@pytest.mark.parametrize(("uniform", "expected"), [(True, "off"), (False, "cool")])
async def test_a_resting_master_does_not_keep_the_old_mode_while_a_member_heats(
    hass, mock_config_entry, uniform, expected
):
    house = _uniform_auto(hass, mock_config_entry, 26.0, 22.0, off_temperature=None)
    house.store.get_settings()["compressor_groups"][0]["enforce_uniform_mode"] = uniform
    house.rooms["living"]["devices"][0]["idle_action"] = "setback"
    await house.cycle()
    house.temp("living", 22.5)
    await house.cycle(20)
    await house.cycle()
    assert boiler(house)[0] == "cool", "at rest on its setback"
    house.temp("bedroom", 19.0)
    for _ in range(3):
        await house.cycle()
    assert house.states["climate.bedroom_ac"].state == "heat"
    assert boiler(house)[0] == expected


@pytest.mark.parametrize(("uniform", "expected"), [(True, "off"), (False, "fan_only")])
async def test_the_fan_of_a_resting_master_waits_while_its_uniform_group_heats(
    hass, mock_config_entry, uniform, expected
):
    airy = {"devices": [device(BOILER, circulate=True)], "climate_mode": "heat_only"}
    bedroom = room("bedroom", devices=[device("climate.bedroom_ac")], climate_mode="heat_only")
    grp = {**group(enforce_uniform_mode=uniform, off_temperature=None), "members": ["climate.bedroom_ac"]}
    rooms = [room("living", **airy), room("study", **airy), bedroom]
    house = build(hass, mock_config_entry, grp, *rooms, living=24.0, study=20.0, bedroom=20.0)
    house.climate(BOILER, supported_features=1)
    for _ in range(2):
        await house.cycle()
    assert house.states["climate.bedroom_ac"].state == "heat"
    assert house.coordinator.shared_devices_live()[0]["reason"] == "held_back"
    assert boiler(house)[0] == expected


async def test_a_resting_master_without_off_does_not_heat_while_a_member_cools(hass, mock_config_entry):
    house = _uniform_auto(hass, mock_config_entry, 19.0, 22.0, off_temperature=None, start_delay_seconds=1800)
    house.climate(BOILER, "heat", hvac_modes=["heat", "cool"], supported_features=1, min_temp=16.0)
    house.rooms["living"]["devices"][0]["idle_action"] = "setback"
    await house.cycle()
    house.temp("living", 22.0)
    await house.cycle(20)
    house.temp("bedroom", 27.0)
    for _ in range(6):
        await house.cycle(1)
        assert boiler(house)[0] == "cool" or boiler(house)[1] <= 19.0
    assert house.states["climate.bedroom_ac"].state == "cool"


async def test_a_master_set_up_as_thermostat_does_not_cool_on_at_rest(hass, mock_config_entry):
    house = _heat_pump(hass, mock_config_entry, 22.0, 28.0, off_temperature=None)
    house.rooms["living"]["devices"] = [device(BOILER, "trv", idle_action="low")]
    await house.cycle()
    assert boiler(house)[0] == "cool"
    house.temp("bedroom", 22.0)
    await house.cycle(20)
    await house.cycle()
    assert boiler(house)[0] == "off"


@pytest.mark.parametrize(("bedroom", "expected"), [(22.0, "dry"), (19.0, "off")])
async def test_a_humid_own_room_does_not_dry_while_the_uniform_group_heats(hass, mock_config_entry, bedroom, expected):
    house = _uniform_auto(hass, mock_config_entry, 26.0, 22.0, off_temperature=None)
    house.rooms["living"].update(humidity_max=60, humidity_sensor="sensor.rh")
    house.states["sensor.rh"] = house._state("50")
    await house.cycle()
    assert boiler(house)[0] == "cool"
    house.temp("living", 23.0)
    await house.cycle(20)
    house.states["sensor.rh"] = house._state("75")
    house.temp("bedroom", bedroom)
    # Still in the pause between cooling and heating
    for _ in range(4):
        await house.cycle()
    assert boiler(house)[0] == expected


async def test_a_humid_spell_does_not_let_the_master_cool_into_a_later_heating_run(hass, mock_config_entry):
    kw = {"conflict_resolution": "cooling_priority", "min_run_minutes": 15, "start_delay_seconds": 1200}
    house = _uniform_auto(hass, mock_config_entry, 23.0, 22.0, off_temperature=None, **kw)
    house.rooms["bedroom"]["devices"][0]["idle_action"] = "setback"
    house.rooms["living"].update(humidity_max=60, humidity_sensor="sensor.rh")
    house.states["sensor.rh"] = house._state("50")
    await house.cycle()
    # The start delay outlasts the run: the main device has not heated and may dry
    house.temp("bedroom", 19.5)
    await house.cycle(1)
    house.temp("bedroom", 22.0)
    for _ in range(20):
        await house.cycle(1)
    assert house.states["climate.bedroom_ac"].state == "heat", "at rest on its setback"
    house.states["sensor.rh"] = house._state("75")
    for _ in range(8):
        await house.cycle(1)
    assert boiler(house)[0] == "dry"
    assert not house.coordinator._compressor_manager.get_state("g").switch_ignored
    house.states["sensor.rh"] = house._state("50")
    for _ in range(40):
        await house.cycle(1)
    house.temp("bedroom", 19.5)
    await house.cycle(1)
    assert house.states["climate.bedroom_ac"].attributes["temperature"] > 25
    house.temp("living", 28.0)
    for _ in range(12):
        await house.cycle(1)
        assert boiler(house)[0] != "cool"


async def test_a_unit_waited_for_once_is_waited_for_again_in_its_next_min_run(hass, mock_config_entry):
    house = _uniform_auto(hass, mock_config_entry, 23.0, 19.5, min_run_minutes=15)
    await house.cycle()
    manager = house.coordinator._compressor_manager
    manager.get_state("g").switch_ignored["climate.bedroom_ac"] = "heat"
    group_config = manager.get_groups()["g"]
    with house.clock():
        assert house.coordinator._uniform_switch_pending("g", group_config, "cool", set())


async def test_a_thermostat_without_off_rests_on_the_off_temperature(hass, mock_config_entry):
    house = _own_room(
        hass,
        mock_config_entry,
        living=20.0,
        bedroom=20.0,
        setpoint_source="fixed",
        on_temperature=24,
        off_temperature=10,
    )
    house.climate(BOILER, "heat", hvac_modes=["heat"], min_temp=5.0, max_temp=25.0, supported_features=1)
    house.states[BOILER].attributes["current_temperature"] = 19.0
    await house.cycle()
    assert boiler(house) == ("heat", 24)
    for area in ("living", "bedroom"):
        house.temp(area, 23.5)
    await house.cycle(20)
    assert boiler(house) == ("heat", 10)


async def test_a_unit_that_cools_on_its_own_is_not_held_back_by_a_boiler(hass, mock_config_entry):
    bedroom = room("bedroom", devices=[trv("bedroom"), device("climate.bedroom_ac")], climate_mode="auto")
    rooms = [room("living", devices=[device(BOILER, "trv")]), bedroom]
    grp = group("bedroom")
    grp["members"].append("climate.bedroom_ac")
    house = build(hass, mock_config_entry, grp, *rooms, living=21.5, bedroom=28.0)
    house.states["sensor.outdoor_temp"] = house._state("20.0")
    for _ in range(2):
        states = await house.cycle()
    assert states["bedroom"]["mode"] == "cooling"
    assert not house.coordinator._compressor_manager.supply_withheld(["climate.bedroom_ac"], "cool")


async def test_a_turning_group_does_not_cut_the_masters_run_short(hass, mock_config_entry):
    house = _uniform_auto(
        hass, mock_config_entry, 23.5, 18.5, conflict_resolution="cooling_priority", min_run_minutes=15
    )
    for _ in range(4):
        await house.cycle()
    assert boiler(house)[0] == "heat"
    house.temp("living", 24.6)
    for _ in range(20):
        await house.cycle()
        assert boiler(house)[0] == "heat"


async def test_a_room_of_the_group_that_is_done_does_not_end_the_masters_min_run(hass, mock_config_entry):
    house = _own_room(hass, mock_config_entry, living=21.2, bedroom=19.0, min_run_minutes=15)
    await house.cycle()
    assert boiler(house)[0] == "heat"
    house.temp("bedroom", 22.0)
    for _ in range(12):
        await house.cycle(1)
        assert boiler(house)[0] == "heat"
    for _ in range(4):
        await house.cycle(1)
    assert boiler(house)[0] == "off"


async def test_noise_at_a_tie_does_not_turn_the_group_back_and_forth(hass, mock_config_entry):
    house = _uniform_auto(
        hass, mock_config_entry, 18.8, 26.2, conflict_resolution="cooling_priority", min_run_minutes=5
    )
    log: list[str] = []
    for i in range(360):
        noise = 0.1 if i % 3 else -0.1
        house.temp("living", 18.8 + noise)
        house.temp("bedroom", 26.2 - noise)
        await house.cycle(1)
        log.append(boiler(house)[0])
    runs = [i for i in range(1, len(log)) if log[i] != "off" and log[i - 1] != log[i]]
    assert len(runs) <= 12, "at most one run per half hour"
    assert log.count("off") < len(log) * 0.6


async def test_a_member_does_not_start_against_what_only_the_own_room_wants(hass, mock_config_entry):
    house = _uniform_auto(hass, mock_config_entry, 18.5, 23.0)
    for _ in range(3):
        await house.cycle()
    assert boiler(house)[0] == "heat"
    house.temp("bedroom", 24.6)
    for _ in range(6):
        await house.cycle()
        assert house.states["climate.bedroom_ac"].state != "cool"
