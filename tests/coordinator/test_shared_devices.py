"""One climate device in several rooms: one command from all their needs (#276)."""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.roommind.const import MODE_COOLING, MODE_HEATING, MODE_IDLE
from custom_components.roommind.control import mpc_controller
from custom_components.roommind.managers.shared_device_arbiter import SharedDecision

from .conftest import SAMPLE_ROOM, _create_coordinator, _make_store_mock

FURNACE = "climate.furnace"
TRV = "climate.bedroom_trv"


def device(eid: str = FURNACE, kind: str = "ac", **kw) -> dict:
    return {"entity_id": eid, "type": kind, "role": "auto", "heating_system_type": "", **kw}


def room(area: str, *, devices: list[dict] | None = None, **kw) -> dict:
    devices = [device()] if devices is None else devices
    return {
        **SAMPLE_ROOM,
        "area_id": area,
        "devices": devices,
        "thermostats": [d["entity_id"] for d in devices if d["type"] == "trv"],
        "acs": [d["entity_id"] for d in devices if d["type"] == "ac"],
        "temperature_sensor": f"sensor.{area}",
        "humidity_sensor": "",
        "climate_mode": "heat_only",
        "schedules": [],
        **kw,
    }


class House:
    """States a test can change, and climate devices that take what they are sent."""

    def __init__(self, hass, config_entry, rooms: list[dict], settings: dict | None = None, **temps: float) -> None:
        self.hass = hass
        self.now = 1_760_000_000.0
        self.states: dict[str, SimpleNamespace] = {"sensor.outdoor_temp": self._state("5.0")}
        for area, temp in temps.items():
            self.temp(area, temp)
        self.rooms = {r["area_id"]: r for r in rooms}
        for r in rooms:
            for d in r["devices"]:
                self.climate(d["entity_id"])
        self.store = _make_store_mock(self.rooms, settings={"control_mode": "bangbang", **(settings or {})})
        self.store.get_room.side_effect = self.rooms.get

        async def update_room(area_id: str, changes: dict) -> dict:
            self.rooms[area_id] = {**self.rooms[area_id], **changes}
            return self.rooms[area_id]

        self.store.async_update_room = AsyncMock(side_effect=update_room)
        hass.data = {"roommind": {"store": self.store}}
        hass.states.get = MagicMock(side_effect=self._get)
        hass.config.units.temperature_unit = "°C"
        self.sent: list[tuple[str, str, dict]] = []
        self.stuck: set[str] = set()
        hass.services.async_call = AsyncMock(side_effect=self._call)
        with self.clock():
            self.coordinator = _create_coordinator(hass, config_entry)

    def _get(self, eid: str) -> SimpleNamespace | None:
        state = self.states.get(eid)
        if state is not None:
            state.entity_id = eid
        return state

    @staticmethod
    def _state(state: str, **attributes) -> SimpleNamespace:
        return SimpleNamespace(state=state, attributes=attributes, last_changed=None, last_updated=None)

    def temp(self, area: str, value: float) -> None:
        self.states[f"sensor.{area}"] = self._state(str(value))

    def vent(self, eid: str, position: int) -> None:
        self.states[eid] = self._state(
            "open" if position else "closed", supported_features=4, current_position=position
        )

    def climate(self, eid: str, state: str = "off", **attributes) -> None:
        base = {
            "hvac_modes": ["off", "heat", "cool", "dry", "fan_only"],
            "min_temp": 7.0,
            "max_temp": 33.0,
            "target_temp_step": 0.5,
            "temperature": 20.0,
            "current_temperature": 21.0,
            "hvac_action": "off" if state == "off" else "idle",
        }
        self.states[eid] = self._state(state, **{**base, **attributes})

    async def _call(self, domain: str, service: str, data: dict, *args, **kwargs) -> None:
        if service == "turn_off":
            data = {**data, "hvac_mode": "off"}
        eid = data["entity_id"]
        if domain == "cover":
            self.sent.append((eid, service, data))
            if eid not in self.stuck:
                self.vent(eid, data["position"])
            return
        if domain != "climate":
            return
        self.sent.append((eid, service, data))
        # A new object like in Home Assistant: who holds the old state must not see the change
        old = self.states[eid]
        state = self.states[eid] = self._state(old.state, **old.attributes)
        if "hvac_mode" in data:
            state.state = data["hvac_mode"]
            state.attributes["hvac_action"] = {"heat": "heating", "cool": "cooling", "dry": "drying"}.get(
                data["hvac_mode"], "off"
            )
        if data.get("temperature") is not None:
            state.attributes["temperature"] = data["temperature"]
        if "fan_mode" in data:
            state.attributes["fan_mode"] = data["fan_mode"]

    @contextmanager
    def clock(self):
        with (
            patch("time.time", side_effect=lambda: self.now),
            patch("time.monotonic", side_effect=lambda: self.now),
            patch(
                "custom_components.roommind.managers.compressor_group_manager.monotonic", side_effect=lambda: self.now
            ),
        ):
            yield

    async def cycle(self, minutes: float = 0.5) -> dict[str, dict]:
        """Let *minutes* pass, run one cycle, return the rooms' live states."""
        self.now += minutes * 60
        self.sent.clear()
        with self.clock():
            data = await self.coordinator._async_update_data()
        self.coordinator.data = data
        return data["rooms"]

    def commands(self, eid: str = FURNACE) -> list[tuple[str, dict]]:
        return [(service, data) for e, service, data in self.sent if e == eid]


@pytest.fixture(autouse=True)
def _fresh_device_memory():
    mpc_controller.clear_command_cache()
    yield
    mpc_controller.clear_command_cache()


async def test_one_command_from_all_rooms_instead_of_one_each(hass, mock_config_entry):
    house = House(hass, mock_config_entry, [room("kitchen"), room("bedroom")], kitchen=21.3, bedroom=19.5)
    rooms = await house.cycle()
    assert house.states[FURNACE].state == "heat"
    assert not [d for _, d in house.commands() if d.get("hvac_mode") == "off"]
    assert rooms["kitchen"]["mode"] == rooms["bedroom"]["mode"] == MODE_HEATING
    # Only the room it runs for asks a group's master for heat
    assert rooms["bedroom"]["commanded_mode"] == MODE_HEATING
    assert rooms["kitchen"]["commanded_mode"] == MODE_IDLE
    await house.cycle()
    assert house.commands() == []


async def test_a_too_warm_room_holds_the_device_back(hass, mock_config_entry):
    house = House(hass, mock_config_entry, [room("kitchen"), room("bedroom")], kitchen=23.0, bedroom=20.0)
    rooms = await house.cycle()
    assert house.states[FURNACE].state == "off"
    assert rooms["bedroom"]["mode"] == MODE_IDLE
    live = house.coordinator.shared_devices_live()[0]
    assert (live["reason"], live["blocker"], live["blocked_mode"]) == ("held_back", "kitchen", "heating")
    assert {r["area_id"]: r["mode"] for r in live["rooms"]} == {"kitchen": MODE_IDLE, "bedroom": MODE_HEATING}


async def test_the_setpoint_keeps_a_thermostat_in_a_warm_room_running(hass, mock_config_entry):
    direct = device(setpoint_mode="direct")
    rooms = [room("kitchen", devices=[direct]), room("bedroom", devices=[direct])]
    house = House(hass, mock_config_entry, rooms, kitchen=22.0, bedroom=19.0)
    house.states[FURNACE].attributes["current_temperature"] = 23.0
    await house.cycle()
    assert house.states[FURNACE].attributes["temperature"] == 24.0
    # It stands still all the same: one step further, not with every cycle
    house.states[FURNACE].attributes["hvac_action"] = "idle"
    await house.cycle()
    assert house.commands() == []
    house.states[FURNACE].attributes["hvac_action"] = "idle"
    await house.cycle(3)
    assert house.states[FURNACE].attributes["temperature"] == 24.5


async def test_another_leading_room_sends_nothing_within_the_dwell(hass, mock_config_entry):
    house = House(hass, mock_config_entry, [room("living"), room("bedroom")], living=20.0, bedroom=19.0)
    await house.cycle()
    house.temp("living", 18.0)
    await house.cycle()
    assert house.coordinator.shared_devices_live()[0]["lead"] == "living"
    assert house.commands() == []


async def test_a_room_with_climate_control_off_has_no_say(hass, mock_config_entry):
    rooms = [room("kitchen"), room("bedroom", climate_control_enabled=False)]
    house = House(hass, mock_config_entry, rooms, kitchen=21.5, bedroom=17.0)
    await house.cycle()
    assert house.states[FURNACE].state == "off"
    assert house.coordinator.shared_devices_live() == []


async def test_switching_one_room_off_leaves_the_device_to_the_other(hass, mock_config_entry):
    rooms = [room("kitchen"), room("living"), room("bedroom")]
    house = House(hass, mock_config_entry, rooms, kitchen=19.0, living=19.0, bedroom=19.0)
    house.coordinator.async_request_refresh = AsyncMock()
    await house.cycle()
    await house.coordinator.async_turn_room_off("kitchen")
    await house.cycle()
    await house.coordinator.async_turn_room_off("living")
    await house.cycle()
    assert house.states[FURNACE].state == "heat"
    await house.coordinator.async_turn_room_off("bedroom")
    await house.cycle()
    assert house.states[FURNACE].state == "off"


async def test_an_open_window_takes_only_its_room_out(hass, mock_config_entry):
    rooms = [room("kitchen", window_sensors=["binary_sensor.window"]), room("bedroom")]
    house = House(hass, mock_config_entry, rooms, kitchen=17.0, bedroom=20.0)
    house.states["binary_sensor.window"] = house._state("off")
    await house.cycle()
    house.states["binary_sensor.window"].state = "on"
    live = await house.cycle()
    assert house.states[FURNACE].state == "heat"
    assert live["kitchen"]["window_open"] is True
    house.temp("bedroom", 21.2)
    await house.cycle(12)
    assert house.states[FURNACE].state == "off"


async def test_every_window_open_switches_the_device_off_at_once(hass, mock_config_entry):
    rooms = [room(a, window_sensors=[f"binary_sensor.{a}"]) for a in ("kitchen", "bedroom")]
    house = House(hass, mock_config_entry, rooms, kitchen=19.0, bedroom=19.0)
    for a in ("kitchen", "bedroom"):
        house.states[f"binary_sensor.{a}"] = house._state("off")
    await house.cycle()
    for a in ("kitchen", "bedroom"):
        house.states[f"binary_sensor.{a}"].state = "on"
    await house.cycle()
    assert house.states[FURNACE].state == "off"


async def test_a_room_whose_cycle_failed_does_not_switch_the_device_off(hass, mock_config_entry):
    house = House(hass, mock_config_entry, [room("kitchen"), room("bedroom")], kitchen=21.2, bedroom=19.0)
    await house.cycle()
    process = house.coordinator._async_process_room

    async def failing(room, *args):
        if room["area_id"] == "bedroom":
            raise RuntimeError("boom")
        return await process(room, *args)

    with patch.object(house.coordinator, "_async_process_room", side_effect=failing):
        await house.cycle(15)
    assert house.states[FURNACE].state == "heat"


async def test_a_run_going_on_when_the_device_becomes_shared_is_taken_over(hass, mock_config_entry):
    house = House(hass, mock_config_entry, [room("kitchen"), room("bedroom")], kitchen=20.95, bedroom=20.95)
    house.climate(FURNACE, "heat", hvac_action="heating", temperature=24.0)
    await house.cycle()
    assert house.states[FURNACE].state == "heat"
    assert not [c for c in house.commands() if c[1].get("hvac_mode") == "off"]


async def test_after_a_restart_an_unavailable_device_is_waited_for(hass, mock_config_entry):
    house = House(hass, mock_config_entry, [room("kitchen"), room("bedroom")], kitchen=20.0, bedroom=20.0)
    house.states[FURNACE].state = "unavailable"
    await house.cycle()
    assert house.commands() == []
    assert house.coordinator.shared_devices_live() == []


async def test_a_mixed_room_heats_with_its_own_trv_while_the_shared_device_rests(hass, mock_config_entry):
    rooms = [room("kitchen"), room("bedroom", devices=[device(TRV, "trv"), device()], climate_mode="auto")]
    house = House(hass, mock_config_entry, rooms, kitchen=23.0, bedroom=20.0)
    live = await house.cycle()
    assert house.states[TRV].state == "heat"
    assert house.states[FURNACE].state == "off"
    assert live["bedroom"]["mode"] == MODE_HEATING
    assert live["bedroom"]["shared_idle_devices"] == [FURNACE]


async def test_cooling_goes_on_until_a_room_gets_too_cold(hass, mock_config_entry):
    rooms = [room("living", climate_mode="auto"), room("bedroom", climate_mode="cool_only")]
    house = House(hass, mock_config_entry, rooms, living=26.0, bedroom=23.8)
    house.states["sensor.outdoor_temp"].state = "30.0"
    live = await house.cycle()
    assert house.states[FURNACE].state == "cool"
    assert live["bedroom"]["mode"] == MODE_COOLING
    house.temp("bedroom", 21.0)
    await house.cycle()
    assert house.states[FURNACE].state == "off"


async def test_rooms_without_a_sensor_give_the_device_the_strictest_target(hass, mock_config_entry):
    rooms = [
        room("kitchen", temperature_sensor="", comfort_heat=20.0, comfort_temp=20.0),
        room("bedroom", temperature_sensor="", comfort_heat=22.0, comfort_temp=22.0),
    ]
    house = House(hass, mock_config_entry, rooms)
    await house.cycle()
    assert house.states[FURNACE].state == "heat"
    assert house.states[FURNACE].attributes["temperature"] == 22.0
    await house.cycle()
    assert house.commands() == []


# --- device settings, changes on the device -----------------------------------


async def test_every_room_drives_the_device_with_the_settings_of_the_room_it_hangs_in(hass, mock_config_entry):
    rooms = [room("kitchen"), room("bedroom", devices=[device(idle_action="fan_only", role="primary")])]
    house = House(hass, mock_config_entry, rooms, kitchen=22.0, bedroom=22.0)
    with patch("custom_components.roommind.coordinator.entity_area_id", return_value="bedroom"):
        await house.cycle()
    assert house.states[FURNACE].state == "fan_only"
    with patch("custom_components.roommind.coordinator.entity_area_id", return_value=None):
        await house.cycle()
    assert house.states[FURNACE].state == "off"


@pytest.mark.parametrize(
    ("home", "following", "changed"),
    [
        ("kitchen", ("kitchen", "bedroom"), {"kitchen"}),
        ("kitchen", ("bedroom",), {"bedroom"}),
        (None, ("kitchen", "bedroom"), {"kitchen", "bedroom"}),
    ],
)
async def test_a_setpoint_turned_on_the_device_means_the_room_it_hangs_in(
    hass, mock_config_entry, home, following, changed
):
    rooms = [room(a, follow_device_setpoint=a in following) for a in ("kitchen", "bedroom")]
    house = House(hass, mock_config_entry, rooms, kitchen=19.0, bedroom=19.0)
    with patch("custom_components.roommind.coordinator.entity_area_id", return_value=home):
        await house.cycle()
        await house.cycle(5)
        await house.cycle()
        house.states[FURNACE].attributes["temperature"] = 19.5
        await house.cycle()
    assert {a for a, r in house.rooms.items() if r.get("override_heat") == 19.5} == changed


# --- compressor group ---------------------------------------------------------

GROUP = {"id": "g", "name": "Outdoor", "members": [FURNACE], "min_run_minutes": 30, "min_off_minutes": 20}


async def test_the_compressor_min_run_holds_the_device_for_all_rooms(hass, mock_config_entry):
    house = House(
        hass,
        mock_config_entry,
        [room("kitchen"), room("bedroom")],
        {"compressor_groups": [GROUP]},
        kitchen=20.0,
        bedroom=20.0,
    )
    await house.cycle()
    house.temp("kitchen", 21.4)
    house.temp("bedroom", 21.4)
    live = await house.cycle(15)
    assert house.states[FURNACE].state == "heat"
    assert live["kitchen"]["mode"] == MODE_HEATING
    assert live["kitchen"]["compressor_protection_reason"] == "min_run"
    live = await house.cycle(20)
    assert house.states[FURNACE].state == "off"
    house.temp("bedroom", 19.0)
    live = await house.cycle(6)
    assert house.states[FURNACE].state == "off"
    assert live["bedroom"]["compressor_protection_reason"] == "min_off"
    await house.cycle(20)
    assert house.states[FURNACE].state == "heat"


async def test_a_group_counts_only_the_room_the_device_runs_for(hass, mock_config_entry):
    house = House(
        hass,
        mock_config_entry,
        [room("kitchen"), room("bedroom")],
        {"compressor_groups": [GROUP]},
        kitchen=23.0,
        bedroom=20.0,
    )
    live = await house.cycle()
    modes = house.coordinator._collect_member_room_modes([FURNACE], live, house.rooms, {})
    assert modes == [MODE_IDLE, MODE_IDLE]


# --- learning -----------------------------------------------------------------


async def test_every_room_learns_from_what_the_device_does(hass, mock_config_entry):
    house = House(hass, mock_config_entry, [room("kitchen"), room("bedroom")], kitchen=21.5, bedroom=19.0)
    await house.cycle()
    with patch.object(house.coordinator._ekf_training, "process") as process:
        await house.cycle()
    learned = {c.kwargs["area_id"]: (c.kwargs["ekf_mode"], c.kwargs["ekf_pf"]) for c in process.call_args_list}
    assert learned == {"kitchen": (MODE_HEATING, 1.0), "bedroom": (MODE_HEATING, 1.0)}
    house.states[FURNACE].attributes["hvac_action"] = "idle"
    with patch.object(house.coordinator._ekf_training, "process") as process:
        await house.cycle()
    assert {c.kwargs["ekf_mode"] for c in process.call_args_list} == {MODE_IDLE}


async def test_a_device_without_hvac_action_teaches_what_it_was_told(hass, mock_config_entry):
    house = House(hass, mock_config_entry, [room("kitchen"), room("bedroom")], kitchen=21.5, bedroom=19.0)
    await house.cycle()
    del house.states[FURNACE].attributes["hvac_action"]
    with patch.object(house.coordinator._ekf_training, "process") as process:
        await house.cycle()
    assert {c.kwargs["ekf_mode"] for c in process.call_args_list} == {MODE_HEATING}


async def test_each_room_learns_its_own_sensor_offset(hass, mock_config_entry):
    house = House(hass, mock_config_entry, [room("kitchen"), room("bedroom")], kitchen=20.5, bedroom=19.0)
    for _ in range(60):
        await house.cycle()
    offsets = house.coordinator._head_offsets
    assert offsets.for_room("kitchen").offset(FURNACE, "heat") == 0.5
    assert offsets.for_room("bedroom").offset(FURNACE, "heat") == 2.0
    assert offsets.offset(FURNACE, "heat") == 0.0


# --- drying -------------------------------------------------------------------


async def test_coil_drying_runs_once_for_the_device(hass, mock_config_entry):
    rooms = [room(a, climate_mode="cool_only") for a in ("living", "bedroom")]
    settings = {"coil_dry_enabled": True, "coil_dry_minutes": 20, "coil_dry_drain_minutes": 0}
    house = House(hass, mock_config_entry, rooms, settings, living=26.0, bedroom=25.0)
    house.states["sensor.outdoor_temp"].state = "30.0"
    await house.cycle()
    await house.cycle(40)
    house.temp("living", 23.5)
    house.temp("bedroom", 23.5)
    live = await house.cycle()
    assert house.states[FURNACE].state == "fan_only"
    assert live["bedroom"]["coil_dry_active"] and live["living"]["coil_dry_active"]
    await house.cycle(5)
    assert house.commands() == []
    await house.cycle(16)
    assert house.states[FURNACE].state == "off"


async def test_a_humid_room_dries_while_every_room_is_warm_enough(hass, mock_config_entry):
    rooms = [
        room("living", climate_mode="cool_only", humidity_max=60, humidity_sensor="sensor.rh"),
        room("bedroom", climate_mode="cool_only"),
    ]
    house = House(hass, mock_config_entry, rooms, living=23.9, bedroom=23.9)
    house.states["sensor.outdoor_temp"].state = "28.0"
    house.states["sensor.rh"] = house._state("70")
    live = await house.cycle()
    assert house.states[FURNACE].state == "dry"
    assert live["living"]["ac_dry_active"]
    house.temp("bedroom", 20.5)
    await house.cycle(30)
    assert house.states[FURNACE].state == "off"


# --- review findings ----------------------------------------------------------


async def test_a_room_that_keeps_failing_does_not_keep_the_device_on(hass, mock_config_entry):
    house = House(hass, mock_config_entry, [room("kitchen"), room("bedroom")], kitchen=20.0, bedroom=20.0)
    await house.cycle()
    process = house.coordinator._async_process_room

    async def failing(room, *args):
        if room["area_id"] == "bedroom":
            raise RuntimeError("boom")
        return await process(room, *args)

    house.temp("kitchen", 21.3)
    with patch.object(house.coordinator, "_async_process_room", side_effect=failing):
        await house.cycle(12)
        assert house.states[FURNACE].state == "heat"
        await house.cycle(6)
    assert house.states[FURNACE].state == "off"


ECO = {"override_type": "eco", "override_heat": 17.0, "override_cool": 27.0, "override_until": None}


@pytest.mark.parametrize(
    ("modes", "kitchen", "running"),
    [
        # The furnace cannot cool: the room's cool target says nothing about too warm
        (["off", "heat"], 22.5, True),
        (["off", "heat"], 23.5, False),
        # Up to the comfort band's end, not to the eco cool target
        (["off", "heat", "cool"], 24.5, True),
        (["off", "heat", "cool"], 25.5, False),
    ],
)
async def test_an_eco_room_in_auto_counts_from_its_comfort(hass, mock_config_entry, modes, kitchen, running):
    rooms = [room("kitchen", climate_mode="auto", **ECO), room("bedroom", climate_mode="auto")]
    house = House(hass, mock_config_entry, rooms, kitchen=kitchen, bedroom=20.0)
    house.states[FURNACE].attributes["hvac_modes"] = modes
    await house.cycle()
    assert (house.states[FURNACE].state == "heat") is running


@pytest.mark.parametrize(("bedroom", "running"), [(19.5, True), (18.5, False)])
async def test_an_eco_room_in_auto_is_not_cooled_down_to_its_eco_heat_target(hass, mock_config_entry, bedroom, running):
    rooms = [room("bedroom", climate_mode="auto", **ECO), room("living", climate_mode="auto")]
    house = House(hass, mock_config_entry, rooms, bedroom=bedroom, living=26.0)
    house.states["sensor.outdoor_temp"].state = "30.0"
    await house.cycle()
    assert (house.states[FURNACE].state == "cool") is running


@pytest.mark.parametrize(("eco", "running"), [({}, False), ({"override_heat": 18.3, "override_cool": 21.7}, True)])
async def test_a_warm_room_inside_its_eco_band_lets_the_others_heat(hass, mock_config_entry, eco, running):
    """Set to eco, a room must stop holding the device back (#728)."""
    band = {"comfort_heat": 19.5, "comfort_cool": 20.5, "eco_heat": 18.3, "eco_cool": 21.7}
    kitchen = room("kitchen", climate_mode="auto", **band, **({**ECO, **eco} if eco else {}))
    hall = room("hall", climate_mode="auto", comfort_heat=19.5, comfort_cool=22.0)
    house = House(hass, mock_config_entry, [kitchen, hall], kitchen=21.2, hall=18.9)
    await house.cycle()
    assert (house.states[FURNACE].state == "heat") is running


async def test_the_radiator_heats_when_the_others_keep_the_shared_ac_off(hass, mock_config_entry):
    mixed = room("bedroom", devices=[device(TRV, "trv"), device()], climate_mode="auto", heat_source_orchestration=True)
    house = House(hass, mock_config_entry, [room("kitchen"), mixed], kitchen=23.5, bedroom=20.0)
    house.states["sensor.outdoor_temp"].state = "10.0"
    await house.cycle()
    assert house.coordinator.shared_devices_live()[0]["reason"] == "held_back"
    await house.cycle()
    assert house.states[TRV].state == "heat"
    assert house.coordinator.shared_devices_live()[0]["reason"] == "held_back"


async def test_no_afterglow_from_before_a_pause_of_the_control(hass, mock_config_entry):
    house = House(hass, mock_config_entry, [room("kitchen"), room("bedroom")], kitchen=20.0, bedroom=20.0)
    await house.cycle()
    await house.cycle()
    assert house.coordinator.previous_delivered_mode("kitchen") == MODE_HEATING
    house.store.get_settings.return_value = {**house.store.get_settings.return_value, "climate_control_active": False}
    await house.cycle()
    assert "kitchen" not in house.coordinator._delivered_modes


async def test_every_room_learns_the_power_the_device_was_told(hass, mock_config_entry):
    house = House(hass, mock_config_entry, [room("kitchen"), room("bedroom")], kitchen=20.5, bedroom=16.0)
    await house.cycle()
    del house.states[FURNACE].attributes["hvac_action"]
    house.coordinator._shared.outcomes[FURNACE].decision = SharedDecision(MODE_HEATING, "demand", power_fraction=0.4)
    with patch.object(house.coordinator._ekf_training, "process") as learn:
        await house.cycle()
    assert {c.kwargs["area_id"]: c.kwargs["ekf_pf"] for c in learn.call_args_list} == {"kitchen": 0.4, "bedroom": 0.4}


@pytest.mark.parametrize("order", [("living", "bedroom"), ("bedroom", "living")])
async def test_the_drying_min_run_does_not_depend_on_the_room_order(hass, mock_config_entry, order):
    humid = {"humidity_max": 60, "humidity_sensor": "sensor.rh"}
    rooms = [room(a, climate_mode="cool_only", **(humid if a == "living" else {})) for a in order]
    house = House(hass, mock_config_entry, rooms, living=23.9, bedroom=23.9)
    house.states["sensor.outdoor_temp"].state = "28.0"
    house.states["sensor.rh"] = house._state("70")
    await house.cycle()
    assert house.states[FURNACE].state == "dry"
    house.states["sensor.rh"] = house._state("50")
    await house.cycle(2)
    assert house.states[FURNACE].state == "dry"


async def test_a_run_taken_over_inside_the_hysteresis_goes_on_to_the_target(hass, mock_config_entry):
    house = House(hass, mock_config_entry, [room("kitchen"), room("bedroom")], kitchen=21.0, bedroom=20.9)
    house.climate(FURNACE, "heat", hvac_action="heating", temperature=24.0)
    await house.cycle()
    await house.cycle(15)
    assert house.states[FURNACE].state == "heat"
    house.temp("bedroom", 21.1)
    await house.cycle(1)
    assert house.states[FURNACE].state == "off"


# --- dampers ------------------------------------------------------------------


def vented(area: str, **kw) -> dict:
    return room(area, devices=[device(damper_entities=[f"cover.{area}"])], **kw)


async def test_a_too_warm_room_is_closed_off_and_the_cold_one_heated(hass, mock_config_entry):
    house = House(hass, mock_config_entry, [vented("kitchen"), vented("bedroom")], kitchen=23.0, bedroom=19.0)
    house.vent("cover.kitchen", 100)
    house.vent("cover.bedroom", 0)
    house.stuck.add("cover.bedroom")
    await house.cycle()
    # The open command is out, the furnace waits for the position
    assert house.states[FURNACE].state == "off"
    assert house.coordinator.shared_devices_live()[0]["reason"] == "damper"
    house.vent("cover.bedroom", 100)
    await house.cycle()
    assert house.states[FURNACE].state == "heat"
    assert house.states["cover.kitchen"].state == "closed"
    openings = {r["area_id"]: r["opening"] for r in house.coordinator.shared_devices_live()[0]["rooms"]}
    assert openings == {"kitchen": 0.0, "bedroom": 1.0}


async def test_a_closed_off_room_learns_that_nothing_reached_it(hass, mock_config_entry):
    house = House(hass, mock_config_entry, [vented("kitchen"), vented("bedroom")], kitchen=23.0, bedroom=19.0)
    house.vent("cover.kitchen", 0)
    house.vent("cover.bedroom", 100)
    await house.cycle()
    await house.cycle()
    assert house.coordinator.previous_delivered_mode("kitchen") == MODE_IDLE
    assert house.coordinator.previous_delivered_mode("bedroom") == MODE_HEATING


async def test_a_damper_opens_again_once_its_room_leaves(hass, mock_config_entry):
    house = House(hass, mock_config_entry, [vented("kitchen"), vented("bedroom")], kitchen=23.0, bedroom=19.0)
    house.vent("cover.kitchen", 100)
    house.vent("cover.bedroom", 100)
    await house.cycle()
    assert house.states["cover.kitchen"].state == "closed"
    house.rooms["kitchen"] = {**house.rooms["kitchen"], "climate_control_enabled": False}
    await house.cycle()
    assert house.states["cover.kitchen"].state == "open"


async def test_a_damper_stuck_shut_never_leaves_the_furnace_without_air(hass, mock_config_entry):
    house = House(hass, mock_config_entry, [vented("kitchen"), vented("bedroom")], kitchen=21.8, bedroom=19.0)
    house.vent("cover.kitchen", 100)
    house.vent("cover.bedroom", 0)
    house.stuck.add("cover.bedroom")
    for _ in range(60):
        await house.cycle()
        assert house.states["cover.kitchen"].attributes["current_position"] == 100
        # Its heat would only reach the kitchen, which is warm
        assert house.states[FURNACE].state == "off"
    house.stuck.clear()
    heated = 0
    for _ in range(80):
        await house.cycle()
        heated += house.states[FURNACE].state == "heat"
    assert house.states["cover.bedroom"].attributes["current_position"] == 100
    assert heated > 10


async def test_a_running_furnace_goes_on_through_a_restart(hass, mock_config_entry):
    rooms = [vented(x) for x in ("bedroom", "kitchen", "office")]
    house = House(hass, mock_config_entry, rooms, bedroom=19.0, kitchen=22.5, office=22.3)
    for area, position in (("bedroom", 100), ("kitchen", 50), ("office", 0)):
        house.vent(f"cover.{area}", position)
    house.climate(FURNACE, "heat", hvac_action="heating")
    for _ in range(3):
        await house.cycle()
        assert house.states[FURNACE].state == "heat"
        assert not [e for e, _, _ in house.sent if e.startswith("cover.")]


async def test_a_waiting_damper_does_not_end_the_compressors_min_run(hass, mock_config_entry):
    group = {"id": "g", "name": "g", "members": [FURNACE], "min_run_minutes": 30, "min_off_minutes": 5}
    rooms = [vented("kitchen"), vented("bedroom")]
    house = House(hass, mock_config_entry, rooms, {"compressor_groups": [group]}, kitchen=20.5, bedroom=19.0)
    house.vent("cover.kitchen", 100)
    house.vent("cover.bedroom", 100)
    for minute in range(29):
        if minute == 2:
            house.temp("kitchen", 21.5)
            house.temp("bedroom", 22.2)
        if minute == 20:
            house.temp("kitchen", 19.5)
            house.vent("cover.kitchen", 0)
            house.stuck.add("cover.kitchen")
        await house.cycle(1)
        assert house.states[FURNACE].state == "heat"


async def test_the_radiator_heats_a_room_behind_a_dead_damper(hass, mock_config_entry):
    devices = [device(damper_entities=["cover.bedroom"]), device(TRV, "trv")]
    orchestrated = {
        "heat_source_orchestration": True,
        "heat_source_outdoor_threshold": 0.0,
        "heat_source_primary_delta": 3.0,
    }
    rooms = [room("bedroom", devices=devices, **orchestrated), vented("kitchen")]
    house = House(hass, mock_config_entry, rooms, {"held_dampers": {"cover.bedroom": 0.0}}, bedroom=20.0, kitchen=21.5)
    house.vent("cover.kitchen", 100)
    house.states["cover.bedroom"] = house._state("unavailable")
    for _ in range(5):
        await house.cycle()
    assert house.states[TRV].state == "heat"


async def test_a_failed_room_still_counts_with_its_closed_damper(hass, mock_config_entry):
    rooms = [vented(x) for x in ("bedroom", "kitchen", "office")]
    house = House(hass, mock_config_entry, rooms, bedroom=19.0, kitchen=23.0, office=23.0)
    for area, position in (("bedroom", 100), ("kitchen", 0), ("office", 50)):
        house.vent(f"cover.{area}", position)
    process = house.coordinator._async_process_room

    async def broken_kitchen(config, *args):
        if config["area_id"] == "kitchen":
            raise RuntimeError("broken")
        return await process(config, *args)

    house.coordinator._async_process_room = broken_kitchen
    house.stuck.add("cover.kitchen")
    await house.cycle()
    assert house.states["cover.office"].attributes["current_position"] == 50


async def test_a_room_behind_a_closed_damper_shows_idle(hass, mock_config_entry):
    house = House(hass, mock_config_entry, [vented("kitchen"), vented("bedroom")], kitchen=23.0, bedroom=19.0)
    house.vent("cover.kitchen", 100)
    house.vent("cover.bedroom", 100)
    await house.cycle()
    live = await house.cycle()
    assert (live["kitchen"]["mode"], live["kitchen"]["heating_power"]) == (MODE_IDLE, 0)
    assert live["bedroom"]["mode"] == MODE_HEATING


async def test_a_humid_room_moves_no_damper_before_the_unit_dries(hass, mock_config_entry):
    rooms = [vented("office", humidity_sensor="sensor.office_h", humidity_max=60), vented("bedroom")]
    house = House(hass, mock_config_entry, rooms, office=22.0, bedroom=21.5)
    house.states["sensor.office_h"] = house._state("75", unit_of_measurement="%")
    house.vent("cover.office", 0)
    house.vent("cover.bedroom", 100)
    for _ in range(5):
        await house.cycle(5)
        assert house.states["cover.office"].attributes["current_position"] == 0


async def test_drying_waits_for_air_and_opens_the_humid_room(hass, mock_config_entry):
    kw = {"climate_mode": "cool_only", "humidity_max": 60}
    rooms = [vented("office", humidity_sensor="sensor.office_h", **kw), vented("bedroom", **kw)]
    house = House(hass, mock_config_entry, rooms, office=23.6, bedroom=23.9)
    house.states["sensor.outdoor_temp"] = house._state("28")
    house.states["sensor.office_h"] = house._state("75", unit_of_measurement="%")
    house.vent("cover.office", 0)
    house.vent("cover.bedroom", 0)
    house.stuck |= {"cover.office", "cover.bedroom"}
    await house.cycle(1)
    assert house.states[FURNACE].state == "off"
    house.stuck.clear()
    house.vent("cover.bedroom", 100)
    await house.cycle(1)
    assert house.states[FURNACE].state == "dry"
    await house.cycle(1)
    assert house.states[FURNACE].state == "dry"
    assert house.states["cover.office"].attributes["current_position"] == 100


async def test_unloading_opens_the_dampers(hass, mock_config_entry):
    house = House(hass, mock_config_entry, [vented("kitchen"), vented("bedroom")], kitchen=23.0, bedroom=19.0)
    house.vent("cover.kitchen", 100)
    house.vent("cover.bedroom", 100)
    await house.cycle()
    assert house.coordinator.dampers_diagnostics()["cover.kitchen"]["target"] == 0.0
    await house.coordinator.async_release_shared()
    assert house.states["cover.kitchen"].attributes["current_position"] == 100


# --- circulation ----------------------------------------------------------------


def _airy(**kw) -> list[dict]:
    return [room(area, devices=[device(circulate=True, **kw)]) for area in ("kitchen", "bedroom")]


async def test_the_fan_evens_out_rooms_the_furnace_may_not_heat(hass, mock_config_entry):
    house = House(hass, mock_config_entry, _airy(), kitchen=24.0, bedroom=20.0)
    await house.cycle()
    live = house.coordinator.shared_devices_live()[0]
    assert (live["reason"], live["circulating"]) == ("held_back", True)
    assert house.states[FURNACE].state == "fan_only"
    await house.cycle()
    assert house.commands() == []
    # The cold room may be heated now: at once, whatever the fan's least run time
    house.temp("kitchen", 21.0)
    await house.cycle()
    assert house.states[FURNACE].state == "heat"
    assert not house.coordinator.shared_devices_live()[0]["circulating"]


async def test_a_thermostat_without_fan_only_uses_its_fan_setting(hass, mock_config_entry):
    house = House(hass, mock_config_entry, _airy(), kitchen=24.0, bedroom=20.0)
    house.climate(FURNACE, hvac_modes=["off", "heat"], fan_modes=["auto", "on"], fan_mode="auto")
    await house.cycle()
    assert (house.states[FURNACE].state, house.states[FURNACE].attributes["fan_mode"]) == ("off", "on")
    house.temp("kitchen", 21.0)
    await house.cycle()
    assert (house.states[FURNACE].state, house.states[FURNACE].attributes["fan_mode"]) == ("heat", "auto")


async def test_without_the_option_the_fan_stays_off(hass, mock_config_entry):
    house = House(hass, mock_config_entry, [room("kitchen"), room("bedroom")], kitchen=24.0, bedroom=20.0)
    await house.cycle()
    assert house.states[FURNACE].state == "off"


async def test_all_ducts_open_while_the_fan_mixes(hass, mock_config_entry):
    devices = [[device(circulate=True, damper_entities=[f"cover.{a}"])] for a in ("kitchen", "bedroom", "office")]
    rooms = [room(a, devices=d) for a, d in zip(("kitchen", "bedroom", "office"), devices, strict=True)]
    house = House(hass, mock_config_entry, rooms, kitchen=25.0, bedroom=21.3, office=21.3)
    for area, position in (("kitchen", 0), ("bedroom", 100), ("office", 100)):
        house.vent(f"cover.{area}", position)
    await house.cycle()
    assert house.states[FURNACE].state == "fan_only"
    assert house.states["cover.kitchen"].attributes["current_position"] == 100


async def test_a_room_behind_a_jammed_damper_gets_no_air_and_starts_none(hass, mock_config_entry):
    areas = ("kitchen", "bedroom", "office")
    rooms = [room(a, devices=[device(circulate=True, damper_entities=[f"cover.{a}"])]) for a in areas]
    house = House(hass, mock_config_entry, rooms, kitchen=22.0, bedroom=19.0, office=22.0)
    for area, position in (("kitchen", 100), ("bedroom", 0), ("office", 100)):
        house.vent(f"cover.{area}", position)
    house.coordinator._dampers.stuck = lambda eid: eid == "cover.bedroom"
    await house.cycle()
    assert not house.coordinator.shared_devices_live()[0]["circulating"]


async def test_the_fan_keeps_the_speed_the_user_chose(hass, mock_config_entry):
    house = House(hass, mock_config_entry, _airy(), kitchen=24.0, bedroom=20.0)
    house.climate(FURNACE, hvac_modes=["off", "heat", "fan_only"], fan_modes=["auto", "low", "high"], fan_mode="auto")
    await house.cycle()
    assert (house.states[FURNACE].state, house.states[FURNACE].attributes["fan_mode"]) == ("fan_only", "auto")


@pytest.mark.parametrize("block", ["conflict", "min_run"])
async def test_the_compressor_group_may_keep_the_fan_off(hass, mock_config_entry, block):
    house = House(hass, mock_config_entry, _airy(), kitchen=24.0, bedroom=20.0)
    group = {"id": "g", "name": "g", "members": [FURNACE], "min_run_minutes": 5, "min_off_minutes": 1}
    house.store.get_settings.return_value = {**house.store.get_settings.return_value, "compressor_groups": [group]}
    manager = house.coordinator._compressor_manager
    manager.load_groups([group])
    if block == "conflict":
        manager.conflicting_modes = lambda eid, **_kw: frozenset({"cool", "dry", "fan_only"})
    else:
        manager.check_must_stay_active = lambda _eid: True
    await house.cycle()
    assert not house.coordinator.shared_devices_live()[0]["circulating"]
    assert house.states[FURNACE].state != "fan_only"


async def test_no_air_over_a_coil_still_wet_from_drying(hass, mock_config_entry):
    house = House(hass, mock_config_entry, _airy(), kitchen=24.0, bedroom=20.0)
    house.coordinator._shared._dried_at[FURNACE] = house.now - 60
    await house.cycle()
    assert house.states[FURNACE].state != "fan_only"


@pytest.mark.parametrize(
    ("heat", "cool", "rests"),
    [(17.0, 24.0, True), (18.0, None, True), (20.5, 24.0, False), (21.0, None, False), (None, 27.0, True)],
)
def test_a_room_rests_near_its_eco_target(heat, cool, rests):
    from custom_components.roommind.managers.shared_device_controller import _rests

    config = {"comfort_heat": 21.0, "eco_heat": 17.0, "comfort_cool": 24.0, "eco_cool": 24.0 if heat else 27.0}
    assert _rests(config, heat, cool) is rests


async def test_unloading_stops_the_fan(hass, mock_config_entry):
    house = House(hass, mock_config_entry, _airy(), kitchen=24.0, bedroom=20.0)
    await house.cycle()
    await house.coordinator.async_release_shared()
    assert house.states[FURNACE].state == "off"


async def test_the_fan_is_quiet_at_night_next_to_an_eco_bedroom(hass, mock_config_entry):
    rooms = _airy()
    rooms.append(room("office", devices=[device(circulate=True)]))
    rooms[1].update(ECO)
    house = House(hass, mock_config_entry, rooms, kitchen=25.0, bedroom=19.0, office=20.0)
    for hour, state in ((23, "off"), (12, "fan_only")):
        with patch(
            "custom_components.roommind.managers.shared_device_controller.dt_util.now",
            return_value=SimpleNamespace(hour=hour),
        ):
            await house.cycle()
        assert house.states[FURNACE].state == state


async def test_a_shared_unit_that_only_cools_leaves_heating_to_the_radiators(hass, mock_config_entry):
    trvs = {"kitchen": "climate.kitchen_trv", "bedroom": TRV}
    rooms = [
        room(a, devices=[device(cool_only=True), device(eid, "trv")], climate_mode="auto") for a, eid in trvs.items()
    ]
    house = House(hass, mock_config_entry, rooms, kitchen=18.0, bedroom=18.0)
    live = await house.cycle()
    assert [r["mode"] for r in live.values()] == [MODE_HEATING, MODE_HEATING]
    assert not any(c[1].get("hvac_mode") == "heat" for c in house.commands())
    assert all(any(c[1].get("hvac_mode") == "heat" for c in house.commands(eid)) for eid in trvs.values())


def _managed_with_trv(area: str, **unit) -> dict:
    devices = [device(**unit), device(f"climate.{area}_trv", "trv")]
    return room(area, devices=devices, climate_mode="auto", temperature_sensor="")


@pytest.mark.parametrize(("outdoor", "state"), [("20.0", "cool"), ("5.0", "off")])
async def test_a_shared_unit_that_only_cools_regulates_itself_without_room_sensors(
    hass, mock_config_entry, outdoor, state
):
    house = House(hass, mock_config_entry, [_managed_with_trv(a, cool_only=True) for a in ("kitchen", "bedroom")])
    house.states["sensor.outdoor_temp"] = house._state(outdoor)
    await house.cycle()
    assert house.states[FURNACE].state == state
    decided = house.coordinator.shared_devices_live()[0]["reason"]
    assert decided == ("self_regulated" if state == "cool" else "idle")
    if state == "cool":
        assert house.states[FURNACE].attributes["temperature"] == 24.0


async def test_a_heat_only_room_with_radiators_does_not_call_the_shared_unit(hass, mock_config_entry):
    """Its radiators heat it alone (#476): neither its wish nor its target reaches the unit."""
    rooms = [
        room("kitchen", devices=[device(setpoint_mode="direct")], climate_mode="auto"),
        room("bedroom", devices=[device(setpoint_mode="direct"), device(TRV, "trv")], comfort_heat=24.0),
    ]
    house = House(hass, mock_config_entry, rooms, kitchen=21.5, bedroom=19.0)
    await house.cycle()
    assert house.states[FURNACE].state == "off"
    assert house.states[TRV].state == "heat"
    house.temp("kitchen", 19.0)
    house.states[FURNACE].attributes["current_temperature"] = 18.0
    await house.cycle(20)
    assert (house.states[FURNACE].state, house.states[FURNACE].attributes["temperature"]) == ("heat", 21.0)


async def test_a_heat_only_room_without_sensor_does_not_call_the_shared_unit(hass, mock_config_entry):
    rooms = [
        room("kitchen", climate_mode="auto"),
        room("bedroom", devices=[device(), device(TRV, "trv")], temperature_sensor=""),
    ]
    house = House(hass, mock_config_entry, rooms, kitchen=21.5)
    house.climate(FURNACE, current_temperature=18.0)
    await house.cycle()
    assert house.states[FURNACE].state == "off"


async def test_a_setback_device_is_back_in_cool_after_coil_drying(hass, mock_config_entry):
    """The mode given back after the run must not be undone by the idle of the same cycle (#685)."""
    ac = [device(idle_action="setback", setpoint_mode="direct")]
    rooms = [room(area, devices=ac, climate_mode="cool_only") for area in ("living", "bedroom")]
    settings = {"coil_dry_enabled": True, "coil_dry_minutes": 20, "coil_dry_drain_minutes": 0}
    house = House(hass, mock_config_entry, rooms, settings, living=26.0, bedroom=25.0)
    house.states["sensor.outdoor_temp"].state = "30.0"
    await house.cycle()
    assert house.states[FURNACE].state == "cool"
    await house.cycle(40)
    house.temp("living", 23.5)
    house.temp("bedroom", 23.5)
    await house.cycle()
    assert house.states[FURNACE].state == "fan_only"
    # A device that reports its new mode only later
    house.hass.services.async_call = AsyncMock()
    await house.cycle(21)
    calls = [(c.args[1], c.args[2].get("hvac_mode")) for c in house.hass.services.async_call.call_args_list]
    assert [c for c in calls if c[0] in ("set_hvac_mode", "turn_off")] == [("set_hvac_mode", "cool")]


async def test_a_room_with_its_own_trv_off_shows_idle_while_shared_device_heats(hass, mock_config_entry):
    """A room whose own TRV is off does not report heating when a shared device heats another room (#722)."""
    rooms = [
        room("kitchen"),
        room("bedroom", devices=[device(TRV, "trv"), device()], climate_mode="auto"),
    ]
    house = House(hass, mock_config_entry, rooms, kitchen=19.0, bedroom=23.0)
    live = await house.cycle()
    assert house.states[FURNACE].state == "heat"
    assert house.states[TRV].state == "off"
    assert live["kitchen"]["mode"] == MODE_HEATING
    assert (live["bedroom"]["mode"], live["bedroom"]["heating_power"]) == (MODE_IDLE, 0)


async def test_a_room_with_its_own_trv_still_shows_cooling_from_shared_ac(hass, mock_config_entry):
    """A room with its own TRV (no damper) still reports cooling when the shared unit cools (#722)."""
    rooms = [
        room("kitchen", climate_mode="auto"),
        room("bedroom", devices=[device(TRV, "trv"), device()], climate_mode="auto"),
    ]
    house = House(hass, mock_config_entry, rooms, kitchen=27.0, bedroom=23.0)
    house.states["sensor.outdoor_temp"].state = "30.0"
    live = await house.cycle()
    assert house.states[FURNACE].state == "cool"
    assert live["kitchen"]["mode"] == MODE_COOLING
    assert live["bedroom"]["mode"] == MODE_COOLING


VALVE_ROOM = [device(TRV, "trv"), device()]


@pytest.mark.parametrize(
    ("bedroom", "reached"),
    [
        ({"devices": VALVE_ROOM}, False),
        # The unit blows into the room, or is a second source next to the radiator
        ({"devices": [device(TRV, "trv"), device(damper_entities=["cover.bedroom"])]}, True),
        ({"devices": VALVE_ROOM, "heat_source_orchestration": True}, True),
    ],
)
async def test_heat_for_others_reaches_a_room_only_past_its_own_valve(hass, mock_config_entry, bedroom, reached):
    """Shown and learned alike: behind a closed radiator valve the shared run is none (#722)."""
    rooms = [room("kitchen"), room("bedroom", climate_mode="auto", **bedroom)]
    house = House(hass, mock_config_entry, rooms, kitchen=19.0, bedroom=22.0)
    house.vent("cover.bedroom", 100)
    house.stuck.add("cover.bedroom")
    await house.cycle()
    live = await house.cycle()
    assert house.states[FURNACE].state == "heat"
    expected = MODE_HEATING if reached else MODE_IDLE
    assert live["bedroom"]["mode"] == expected
    assert house.coordinator.previous_delivered_mode("bedroom") == expected


@pytest.mark.parametrize(("modes", "running"), [(["off", "heat"], True), (["off", "heat", "cool"], False)])
async def test_a_warm_room_with_a_closed_valve_does_not_hold_the_boiler_back(hass, mock_config_entry, modes, running):
    rooms = [room("kitchen"), room("bedroom", devices=VALVE_ROOM)]
    house = House(hass, mock_config_entry, rooms, kitchen=20.0, bedroom=24.0)
    house.states[FURNACE].attributes["hvac_modes"] = modes
    await house.cycle()
    assert (house.states[FURNACE].state == "heat") is running
