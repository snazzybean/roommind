"""A setpoint changed on a device becomes an override where the room opts in (#259)."""

from __future__ import annotations

import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.roommind.const import DEVICE_SETPOINT_ECHO_SECONDS, ROOMMIND_CONTEXT_ID
from custom_components.roommind.coordinator import _setpoint_side

from .conftest import SAMPLE_ROOM, _create_coordinator, _make_store_mock, make_mock_states_get

AREA = "living_room_abc12345"
TRV = "climate.living_room"
AC = "climate.living_room_ac"
FOLLOW_ROOM = {**SAMPLE_ROOM, "follow_device_setpoint": True}


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def _setup(hass, mock_config_entry, room, settings=None):
    store = _make_store_mock({AREA: room}, settings)
    store.async_update_room = AsyncMock()
    hass.data = {"roommind": {"store": store}}
    hass.services.async_call = AsyncMock()
    coordinator = _create_coordinator(hass, mock_config_entry)
    clock = Clock()
    coordinator.device_setpoints._now = clock
    return coordinator, store, clock


def _devices(hass, **devices):
    base = make_mock_states_get(temp="20.0")

    def _get(eid):
        if eid in devices:
            state, attrs = devices[eid]
            s = MagicMock()
            s.state = state
            s.attributes = attrs
            return s
        return base(eid)

    hass.states.get = _get


async def _cycle(coordinator, clock, seconds=30.0):
    clock.t += seconds
    data = await coordinator._async_update_data()
    coordinator.data = data
    return data["rooms"][AREA]


@pytest.mark.asyncio
async def test_dial_value_becomes_the_room_target(hass, mock_config_entry):
    coordinator, store, clock = _setup(hass, mock_config_entry, FOLLOW_ROOM)
    _devices(hass, **{TRV: ("heat", {"temperature": 26.0, "target_temp_step": 0.5})})
    first = await _cycle(coordinator, clock)
    assert first["heat_target"] == 21.0

    _devices(hass, **{TRV: ("heat", {"temperature": 28.0, "target_temp_step": 0.5})})
    room = await _cycle(coordinator, clock)

    store.async_update_room.assert_awaited_once()
    area, override = store.async_update_room.await_args.args
    assert area == AREA
    assert override["override_heat"] == 28.0
    assert override["override_cool"] == 28.0
    assert override["override_type"] == "custom"
    assert room["override_active"] is True
    assert room["heat_target"] == 28.0


@pytest.mark.asyncio
async def test_off_by_default(hass, mock_config_entry):
    coordinator, store, clock = _setup(hass, mock_config_entry, SAMPLE_ROOM)
    _devices(hass, **{TRV: ("heat", {"temperature": 26.0})})
    await _cycle(coordinator, clock)
    _devices(hass, **{TRV: ("heat", {"temperature": 28.0})})
    room = await _cycle(coordinator, clock)
    store.async_update_room.assert_not_awaited()
    assert room["override_active"] is False


@pytest.mark.asyncio
async def test_switching_it_on_later_does_not_adopt_an_old_change(hass, mock_config_entry):
    coordinator, store, clock = _setup(hass, mock_config_entry, SAMPLE_ROOM)
    _devices(hass, **{TRV: ("heat", {"temperature": 26.0})})
    await _cycle(coordinator, clock)
    _devices(hass, **{TRV: ("heat", {"temperature": 28.0})})
    await _cycle(coordinator, clock)
    store.get_rooms.return_value = {AREA: FOLLOW_ROOM}
    await _cycle(coordinator, clock)
    store.async_update_room.assert_not_awaited()


@pytest.mark.asyncio
async def test_no_override_while_climate_control_is_off(hass, mock_config_entry):
    coordinator, store, clock = _setup(hass, mock_config_entry, FOLLOW_ROOM, {"climate_control_active": False})
    _devices(hass, **{TRV: ("heat", {"temperature": 21.0})})
    await _cycle(coordinator, clock)
    _devices(hass, **{TRV: ("heat", {"temperature": 23.0})})
    await _cycle(coordinator, clock)
    store.async_update_room.assert_not_awaited()


@pytest.mark.asyncio
async def test_own_command_is_not_taken_over(hass, mock_config_entry):
    coordinator, store, clock = _setup(hass, mock_config_entry, FOLLOW_ROOM)
    _devices(hass, **{TRV: ("heat", {"temperature": 21.0})})
    await _cycle(coordinator, clock)
    coordinator.device_setpoints.note_command(TRV, "set_temperature", {"entity_id": TRV, "temperature": 25.0})
    _devices(hass, **{TRV: ("heat", {"temperature": 25.0})})
    await _cycle(coordinator, clock, DEVICE_SETPOINT_ECHO_SECONDS - 60)
    store.async_update_room.assert_not_awaited()


@pytest.mark.asyncio
async def test_own_command_shown_as_sent_then_rounded_by_the_trv_is_not_taken_over(hass, mock_config_entry):
    """ZHA shows the written 23.9, the TRVZB reports its own 23.5 later (#589)."""
    coordinator, store, clock = _setup(hass, mock_config_entry, FOLLOW_ROOM)
    _devices(hass, **{TRV: ("heat", {"temperature": 21.0})})
    await _cycle(coordinator, clock)
    coordinator.device_setpoints.note_command(TRV, "set_temperature", {"entity_id": TRV, "temperature": 23.9})
    _devices(hass, **{TRV: ("heat", {"temperature": 23.9})})
    await _cycle(coordinator, clock)
    _devices(hass, **{TRV: ("heat", {"temperature": 23.5})})
    await _cycle(coordinator, clock)
    store.async_update_room.assert_not_awaited()
    assert coordinator.device_setpoints.rounded_to(TRV, "temperature", 23.9) == 23.5


@pytest.mark.asyncio
async def test_ac_remote_moves_the_cool_side(hass, mock_config_entry):
    room_cfg = {
        **FOLLOW_ROOM,
        "thermostats": [],
        "acs": [AC],
        "devices": [{"entity_id": AC, "type": "ac", "role": "auto", "heating_system_type": ""}],
    }
    coordinator, store, clock = _setup(hass, mock_config_entry, room_cfg)
    _devices(hass, **{AC: ("cool", {"temperature": 20.0, "target_temp_step": 1})})
    await _cycle(coordinator, clock)
    _devices(hass, **{AC: ("cool", {"temperature": 22.0, "target_temp_step": 1})})
    await _cycle(coordinator, clock)
    _, override = store.async_update_room.await_args.args
    assert (override["override_heat"], override["override_cool"]) == (21.0, 22.0)


@pytest.mark.asyncio
async def test_unclear_side_and_unavailable_devices_are_skipped(hass, mock_config_entry):
    room_cfg = {
        **FOLLOW_ROOM,
        "acs": [AC],
        "devices": [*FOLLOW_ROOM["devices"], {"entity_id": AC, "type": "ac", "role": "auto"}],
    }
    coordinator, store, clock = _setup(hass, mock_config_entry, room_cfg)
    _devices(hass, **{AC: ("off", {"temperature": 20.0}), TRV: ("unavailable", {})})
    await _cycle(coordinator, clock)
    _devices(hass, **{AC: ("off", {"temperature": 23.0}), TRV: ("unavailable", {})})
    await _cycle(coordinator, clock)
    store.async_update_room.assert_not_awaited()


@pytest.mark.asyncio
async def test_outdoor_room_is_not_observed(hass, mock_config_entry):
    coordinator, store, clock = _setup(hass, mock_config_entry, {**FOLLOW_ROOM, "is_outdoor": True})
    _devices(hass, **{TRV: ("heat", {"temperature": 21.0})})
    await _cycle(coordinator, clock)
    _devices(hass, **{TRV: ("heat", {"temperature": 23.0})})
    await _cycle(coordinator, clock)
    store.async_update_room.assert_not_awaited()


def test_setpoint_tolerances(hass, mock_config_entry):
    coordinator, _, _ = _setup(hass, mock_config_entry, FOLLOW_ROOM)
    state = MagicMock()
    state.attributes = {"target_temp_step": 0.1}
    assert coordinator._setpoint_tolerances(state) == pytest.approx((0.05, 0.05))
    state.attributes = {"target_temp_step": "bad"}
    assert coordinator._setpoint_tolerances(state) == (0.25, 0.5)
    hass.config.units.temperature_unit = "°F"
    state.attributes = {}
    assert coordinator._setpoint_tolerances(state) == (0.5, 1.0)


def _state(state, **attrs):
    s = MagicMock()
    s.state = state
    s.attributes = attrs
    return s


@pytest.mark.parametrize(
    ("attr", "state", "dev_type", "mode", "side"),
    [
        ("target_temp_low", _state("heat_cool"), "ac", "auto", "heat"),
        ("target_temp_high", _state("heat_cool"), "ac", "auto", "cool"),
        ("temperature", _state("off"), "trv", "auto", "heat"),
        ("temperature", _state("heat"), "ac", "auto", "heat"),
        ("temperature", _state("dry"), "ac", "auto", "cool"),
        ("temperature", _state("auto", hvac_action="preheating"), "ac", "auto", "heat"),
        ("temperature", _state("heat_cool", hvac_action="cooling"), "ac", "auto", "cool"),
        ("temperature", _state("off"), "ac", "heat_only", "heat"),
        ("temperature", _state("fan_only"), "ac", "cool_only", "cool"),
        ("temperature", _state("auto", hvac_action="idle"), "ac", "auto", None),
    ],
)
def test_setpoint_side(attr, state, dev_type, mode, side):
    assert _setpoint_side(attr, state, dev_type, mode) == side


@pytest.mark.asyncio
async def test_a_side_the_room_does_not_use_is_ignored(hass, mock_config_entry):
    coordinator, store, clock = _setup(hass, mock_config_entry, {**FOLLOW_ROOM, "climate_mode": "cool_only"})
    _devices(hass, **{TRV: ("heat", {"temperature": 21.0})})
    await _cycle(coordinator, clock)
    _devices(hass, **{TRV: ("heat", {"temperature": 23.0})})
    await _cycle(coordinator, clock)
    store.async_update_room.assert_not_awaited()


@pytest.mark.asyncio
async def test_direct_offset_comes_off_and_the_biggest_turn_wins(hass, mock_config_entry):
    trv2 = "climate.living_room_2"
    room_cfg = {
        **FOLLOW_ROOM,
        "thermostats": [TRV, trv2],
        "devices": [
            {"entity_id": TRV, "type": "trv", "setpoint_mode": "direct", "setpoint_offset": 1.0},
            {"entity_id": trv2, "type": "trv"},
        ],
    }
    coordinator, store, clock = _setup(hass, mock_config_entry, room_cfg)
    _devices(hass, **{TRV: ("heat", {"temperature": 22.0}), trv2: ("heat", {"temperature": 26.0})})
    await _cycle(coordinator, clock)
    _devices(hass, **{TRV: ("heat", {"temperature": 24.0}), trv2: ("heat", {"temperature": 26.5})})
    await _cycle(coordinator, clock)
    _, override = store.async_update_room.await_args.args
    assert override["override_heat"] == 23.0


@pytest.mark.asyncio
async def test_direct_split_offsets_subtracted_per_side(hass, mock_config_entry):
    """Adopting a setpoint from a reverse-cycle AC subtracts heat offset on heat side and cool offset on cool side."""
    room_cfg = {
        **FOLLOW_ROOM,
        "thermostats": [],
        "acs": [AC],
        "devices": [
            {
                "entity_id": AC,
                "type": "ac",
                "setpoint_mode": "direct",
                "setpoint_offset_heat": 3.0,
                "setpoint_offset_cool": -2.0,
            }
        ],
    }
    coordinator, store, clock = _setup(hass, mock_config_entry, room_cfg)
    _devices(hass, **{AC: ("heat_cool", {"target_temp_low": 23.0, "target_temp_high": 22.0})})
    await _cycle(coordinator, clock)
    _devices(hass, **{AC: ("heat_cool", {"target_temp_low": 24.0, "target_temp_high": 23.0})})
    await _cycle(coordinator, clock)
    _, override = store.async_update_room.await_args.args
    assert override["override_heat"] == 21.0
    assert override["override_cool"] == 25.0


def _offset_room(offset):
    return {
        **FOLLOW_ROOM,
        "devices": [{"entity_id": TRV, "type": "trv", "setpoint_mode": "direct", "setpoint_offset": offset}],
    }


async def _turn(hass, coordinator, clock, first, second):
    _devices(hass, **{TRV: ("heat", first)})
    await _cycle(coordinator, clock)
    _devices(hass, **{TRV: ("heat", {**first, **second})})
    await _cycle(coordinator, clock)
    return store_override(coordinator)


def store_override(coordinator):
    store = coordinator.hass.data["roommind"]["store"]
    return store.async_update_room.await_args.args[1]["override_heat"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("offset", "first", "second", "expected"),
    [
        # target 21: +10 wants 31, the device holds 30 and gets turned to 29 -> 20, not 19
        (10.0, {"temperature": 30.0, "max_temp": 30.0, "min_temp": 5.0}, {"temperature": 29.0}, 20.0),
        # the boost cap sits a step below max_temp
        (10.0, {"temperature": 29.5, "max_temp": 30.0, "min_temp": 5.0}, {"temperature": 29.0}, 20.5),
        # negative offset clamped at min_temp: wants 11, shown 15
        (-10.0, {"temperature": 15.0, "max_temp": 30.0, "min_temp": 15.0}, {"temperature": 16.0}, 22.0),
        # not clamped: the full offset comes off as before
        (10.0, {"temperature": 31.0, "max_temp": 35.0, "min_temp": 5.0}, {"temperature": 33.0}, 23.0),
        # at max but the wanted value is not beyond it: unchanged
        (9.0, {"temperature": 30.0, "max_temp": 30.0, "min_temp": 5.0}, {"temperature": 28.0}, 19.0),
        # no range reported
        (10.0, {"temperature": 30.0}, {"temperature": 29.0}, 19.0),
    ],
)
async def test_offset_of_a_clamped_send_is_what_the_device_showed(
    hass, mock_config_entry, offset, first, second, expected
):
    coordinator, store, clock = _setup(hass, mock_config_entry, _offset_room(offset))
    assert await _turn(hass, coordinator, clock, first, second) == expected


@pytest.mark.asyncio
async def test_offset_of_a_clamped_send_in_fahrenheit(hass, mock_config_entry):
    hass.config.units.temperature_unit = "°F"
    coordinator, store, clock = _setup(hass, mock_config_entry, _offset_room(10.0))
    # target 21 °C: +10 wants 31 °C = 87.8 °F, the device holds 86 °F (30 °C); turned to 84 °F (28.9 °C)
    first = {"temperature": 86.0, "max_temp": 86.0, "min_temp": 41.0, "target_temp_step": 1.0}
    override = await _turn(hass, coordinator, clock, first, {**first, "temperature": 84.0})
    assert override == 19.9  # 18.9 with the full offset


@pytest.mark.asyncio
async def test_offset_of_a_clamped_range_device_side(hass, mock_config_entry):
    room_cfg = {
        **_offset_room(10.0),
        "devices": [{"entity_id": AC, "type": "ac", "setpoint_mode": "direct", "setpoint_offset": 10.0}],
        "thermostats": [],
        "acs": [AC],
    }
    coordinator, store, clock = _setup(hass, mock_config_entry, room_cfg)
    base = {"max_temp": 30.0, "min_temp": 5.0}
    _devices(hass, **{AC: ("heat_cool", {**base, "target_temp_low": 30.0, "target_temp_high": 30.0})})
    await _cycle(coordinator, clock)
    _devices(hass, **{AC: ("heat_cool", {**base, "target_temp_low": 29.0, "target_temp_high": 30.0})})
    await _cycle(coordinator, clock)
    assert store.async_update_room.await_args.args[1]["override_heat"] == 20.0


class FakeTrv:
    """A TRV that takes RoomMind's commands, so its own sends reach the tracker like on the HA bus."""

    def __init__(self, coordinator, state="heat", temperature=21.0):
        self.state = state
        self.temperature = temperature
        self.coordinator = coordinator

    async def call(self, domain, service, data, blocking=False, context=None, **_):
        if domain != "climate" or data.get("entity_id") != TRV:
            return
        if context is not None and context.parent_id == ROOMMIND_CONTEXT_ID:
            mode = data.get("hvac_mode")
            self.coordinator.device_setpoints.note_command(
                TRV, service, data, switch_to=mode if mode is not None and mode != self.state else None
            )
        self.state = data.get("hvac_mode", "off" if service == "turn_off" else self.state)
        if "temperature" in data:
            self.temperature = data["temperature"]


@pytest.mark.asyncio
async def test_own_commands_over_many_cycles_are_never_taken_over(hass, mock_config_entry):
    coordinator, store, clock = _setup(hass, mock_config_entry, FOLLOW_ROOM)
    trv = FakeTrv(coordinator, state="off", temperature=5.0)
    hass.services.async_call = trv.call
    for minute in range(40):
        _devices(hass, **{TRV: (trv.state, {"temperature": trv.temperature, "target_temp_step": 0.5})})
        await _cycle(coordinator, clock)
        if minute == 20:
            assert trv.state == "heat"
    store.async_update_room.assert_not_awaited()

    # A turn during the run is taken over although RoomMind keeps sending setpoints
    _devices(hass, **{TRV: (trv.state, {"temperature": 23.0, "target_temp_step": 0.5})})
    room = await _cycle(coordinator, clock)
    assert room["heat_target"] == 23.0


@pytest.mark.asyncio
async def test_a_device_back_from_unavailable_is_no_change(hass, mock_config_entry):
    coordinator, store, clock = _setup(hass, mock_config_entry, FOLLOW_ROOM)
    _devices(hass, **{TRV: ("heat", {"temperature": 29.5})})
    await _cycle(coordinator, clock)
    _devices(hass, **{TRV: ("unavailable", {})})
    await _cycle(coordinator, clock)
    _devices(hass, **{TRV: ("heat", {"temperature": 20.0})})
    await _cycle(coordinator, clock)
    store.async_update_room.assert_not_awaited()


@pytest.mark.asyncio
async def test_own_range_send_in_auto_is_not_taken_over(hass, mock_config_entry):
    room_cfg = {
        **FOLLOW_ROOM,
        "thermostats": [],
        "acs": [AC],
        "devices": [{"entity_id": AC, "type": "ac", "role": "auto", "heating_system_type": ""}],
    }
    coordinator, store, clock = _setup(hass, mock_config_entry, room_cfg)
    _devices(hass, **{AC: ("heat_cool", {"target_temp_low": 21.0, "target_temp_high": 24.0})})
    await _cycle(coordinator, clock)
    coordinator.device_setpoints.note_command(
        AC, "set_temperature", {"target_temp_low": 21.0, "target_temp_high": 27.0}
    )
    _devices(hass, **{AC: ("heat_cool", {"target_temp_low": 21.0, "target_temp_high": 27.0})})
    await _cycle(coordinator, clock)
    store.async_update_room.assert_not_awaited()


@pytest.mark.asyncio
async def test_fahrenheit_value_and_schedule_end(hass, mock_config_entry):
    coordinator, store, clock = _setup(hass, mock_config_entry, FOLLOW_ROOM)
    hass.config.units.temperature_unit = "°F"
    _devices(hass, **{TRV: ("heat", {"temperature": 70.0, "target_temp_step": 1})})
    await _cycle(coordinator, clock)
    _devices(hass, **{TRV: ("heat", {"temperature": 74.0, "target_temp_step": 1})})
    until = time.time() + 3600
    with patch("custom_components.roommind.utils.schedule_utils.override_hold_until", return_value=until):
        await _cycle(coordinator, clock)
    _, override = store.async_update_room.await_args.args
    assert override["override_heat"] == 23.3
    assert override["override_until"] == until


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("duration", "minutes"),
    [
        ({"override_duration_mode": "minutes", "override_duration_minutes": 45}, 45),
        ({"override_duration_mode": "permanent"}, None),
    ],
)
async def test_the_room_override_duration_also_applies_to_the_dial(hass, mock_config_entry, duration, minutes):
    coordinator, store, clock = _setup(hass, mock_config_entry, {**FOLLOW_ROOM, **duration})
    _devices(hass, **{TRV: ("heat", {"temperature": 21.0})})
    await _cycle(coordinator, clock)
    _devices(hass, **{TRV: ("heat", {"temperature": 23.0})})
    before = time.time()
    await _cycle(coordinator, clock)
    _, override = store.async_update_room.await_args.args
    assert override["override_heat"] == 23.0
    if minutes is None:
        assert override["override_until"] is None
    else:
        assert before + minutes * 60 <= override["override_until"] <= time.time() + minutes * 60


@pytest.mark.asyncio
async def test_a_send_reported_after_a_reload_is_ours(hass, mock_config_entry):
    coordinator, store, clock = _setup(hass, mock_config_entry, FOLLOW_ROOM)
    _devices(hass, **{TRV: ("heat", {"temperature": 21.0})})
    await _cycle(coordinator, clock)
    coordinator.device_setpoints.note_command(TRV, "set_temperature", {"entity_id": TRV, "temperature": 29.5})

    reloaded = _create_coordinator(hass, mock_config_entry)
    assert reloaded.device_setpoints is coordinator.device_setpoints
    reloaded.data = coordinator.data
    await _cycle(reloaded, clock)
    _devices(hass, **{TRV: ("heat", {"temperature": 29.5})})
    await _cycle(reloaded, clock)
    store.async_update_room.assert_not_awaited()


@pytest.mark.asyncio
async def test_managed_mode_ignores_the_direct_offset(hass, mock_config_entry):
    room_cfg = {
        **FOLLOW_ROOM,
        "temperature_sensor": "",
        "devices": [{"entity_id": TRV, "type": "trv", "setpoint_mode": "direct", "setpoint_offset": 1.0}],
    }
    coordinator, store, clock = _setup(hass, mock_config_entry, room_cfg)
    _devices(hass, **{TRV: ("heat", {"temperature": 21.0})})
    await _cycle(coordinator, clock)
    _devices(hass, **{TRV: ("heat", {"temperature": 22.5})})
    await _cycle(coordinator, clock)
    _, override = store.async_update_room.await_args.args
    assert override["override_heat"] == 22.5


@pytest.mark.asyncio
async def test_no_override_while_the_room_is_switched_off(hass, mock_config_entry):
    coordinator, store, clock = _setup(hass, mock_config_entry, {**FOLLOW_ROOM, "climate_control_enabled": False})
    _devices(hass, **{TRV: ("heat", {"temperature": 21.0})})
    await _cycle(coordinator, clock)
    _devices(hass, **{TRV: ("heat", {"temperature": 23.0})})
    await _cycle(coordinator, clock)
    store.async_update_room.assert_not_awaited()


class BusTrv:
    """A TRV behind HA's service bus: RoomMind's calls reach the tracker through its real listener."""

    def __init__(self, hass, coordinator, state="off", temperature=5.0):
        self.hass = hass
        self.state = state
        self.temperature = temperature
        coordinator.device_setpoints.async_track(hass)
        self.record = hass.bus.async_listen.call_args_list[0].args[1]

    async def call(self, domain, service, data, blocking=False, context=None, **_):
        from homeassistant.core import Context, Event

        self.record(
            Event(
                "call_service",
                {"domain": domain, "service": service, "service_data": data},
                context=context or Context(),
            )
        )
        if domain != "climate" or data.get("entity_id") != TRV:
            return
        self.state = data.get("hvac_mode", "off" if service == "turn_off" else self.state)
        if "temperature" in data:
            self.temperature = data["temperature"]

    def publish(self):
        _devices(self.hass, **{TRV: (self.state, {"temperature": self.temperature, "target_temp_step": 0.5})})


@pytest.mark.asyncio
async def test_own_commands_through_the_service_bus_are_never_taken_over(hass, mock_config_entry):
    coordinator, store, clock = _setup(hass, mock_config_entry, FOLLOW_ROOM)
    trv = BusTrv(hass, coordinator)
    hass.services.async_call = trv.call
    heated = False
    for _ in range(40):
        trv.publish()
        await _cycle(coordinator, clock)
        heated = heated or trv.state == "heat"
    assert heated
    store.async_update_room.assert_not_awaited()


@pytest.mark.asyncio
async def test_max_temp_report_is_not_adopted(hass, mock_config_entry):
    """A device reporting its max_temp (e.g. 30 °C) is ignored rather than adopted as an override (#605)."""
    coordinator, store, clock = _setup(hass, mock_config_entry, FOLLOW_ROOM)
    _devices(hass, **{TRV: ("heat", {"temperature": 21.0, "max_temp": 30.0, "target_temp_step": 0.5})})
    await _cycle(coordinator, clock)

    _devices(hass, **{TRV: ("heat", {"temperature": 30.0, "max_temp": 30.0, "target_temp_step": 0.5})})
    room = await _cycle(coordinator, clock)

    store.async_update_room.assert_not_awaited()
    assert room["override_active"] is False


@pytest.mark.asyncio
async def test_an_ac_holding_a_send_short_of_its_limit_is_not_adopted(hass, mock_config_entry):
    """A Daikin reports 7..35 but heats up to 31: RoomMind's 34 comes back as 31 (#620)."""
    room_cfg = {
        **FOLLOW_ROOM,
        "climate_mode": "heat_only",
        "thermostats": [],
        "acs": [AC],
        "devices": [{"entity_id": AC, "type": "ac", "role": "auto", "heating_system_type": ""}],
    }
    coordinator, store, clock = _setup(hass, mock_config_entry, room_cfg)
    limits = {"min_temp": 7, "max_temp": 35, "target_temp_step": 1}
    _devices(hass, **{AC: ("heat", {"temperature": 24.0, **limits})})
    await _cycle(coordinator, clock)
    coordinator.device_setpoints.note_command(AC, "set_temperature", {"entity_id": AC, "temperature": 34.0})
    _devices(hass, **{AC: ("heat", {"temperature": 31.0, **limits})})
    await _cycle(coordinator, clock)
    store.async_update_room.assert_not_awaited()


# --- Switched off or on on the device (#637) ---

AC_ROOM = {
    **FOLLOW_ROOM,
    "thermostats": [],
    "acs": [AC],
    "devices": [{"entity_id": AC, "type": "ac", "role": "auto", "heating_system_type": ""}],
}
_HOLD_UNTIL = 1_900_000_000.0


async def _ac_switched_off(hass, mock_config_entry, room_cfg=AC_ROOM, settings=None):
    coordinator, store, clock = _setup(hass, mock_config_entry, room_cfg, settings)
    _devices(hass, **{AC: ("heat", {"temperature": 22.0, "target_temp_step": 1})})
    await _cycle(coordinator, clock)
    _devices(hass, **{AC: ("off", {"temperature": 22.0, "target_temp_step": 1})})
    with patch("custom_components.roommind.coordinator.override_until_for_room", return_value=_HOLD_UNTIL):
        room = await _cycle(coordinator, clock)
    return coordinator, store, clock, room


@pytest.mark.asyncio
async def test_ac_switched_off_on_the_device_holds_the_room_off(hass, mock_config_entry):
    coordinator, store, clock, room = await _ac_switched_off(hass, mock_config_entry)
    store.async_update_room.assert_awaited_once()
    area, override = store.async_update_room.await_args.args
    assert area == AREA
    assert override == {
        "override_heat": None,
        "override_cool": None,
        "override_until": _HOLD_UNTIL,
        "override_type": "off",
    }
    assert room["override_active"] is True
    assert room["override_type"] == "off"
    assert room["heat_target"] is None and room["cool_target"] is None
    assert room["mode"] == "idle"


@pytest.mark.asyncio
async def test_ac_switched_off_without_the_option_changes_nothing(hass, mock_config_entry):
    room_cfg = {**AC_ROOM, "follow_device_setpoint": False}
    _, store, _, room = await _ac_switched_off(hass, mock_config_entry, room_cfg)
    store.async_update_room.assert_not_awaited()
    assert room["override_active"] is False


@pytest.mark.asyncio
async def test_ac_switched_off_while_climate_control_is_off_changes_nothing(hass, mock_config_entry):
    _, store, _, _ = await _ac_switched_off(hass, mock_config_entry, settings={"climate_control_active": False})
    store.async_update_room.assert_not_awaited()


@pytest.mark.asyncio
async def test_own_off_is_no_override(hass, mock_config_entry):
    coordinator, store, clock = _setup(hass, mock_config_entry, AC_ROOM)
    _devices(hass, **{AC: ("heat", {"temperature": 22.0})})
    await _cycle(coordinator, clock)
    coordinator.device_setpoints.note_command(AC, "turn_off", {"entity_id": AC}, switch_to="off")
    _devices(hass, **{AC: ("off", {"temperature": 22.0})})
    await _cycle(coordinator, clock)
    store.async_update_room.assert_not_awaited()


@pytest.mark.asyncio
async def test_trv_switched_off_is_no_override(hass, mock_config_entry):
    coordinator, store, clock = _setup(hass, mock_config_entry, FOLLOW_ROOM)
    _devices(hass, **{TRV: ("heat", {"temperature": 21.0})})
    await _cycle(coordinator, clock)
    _devices(hass, **{TRV: ("off", {"temperature": 21.0})})
    await _cycle(coordinator, clock)
    store.async_update_room.assert_not_awaited()


@pytest.mark.asyncio
async def test_ac_switched_off_while_the_radiator_still_heats_keeps_the_room_on(hass, mock_config_entry):
    room_cfg = {**FOLLOW_ROOM, "acs": [AC], "devices": [*FOLLOW_ROOM["devices"], {"entity_id": AC, "type": "ac"}]}
    coordinator, store, clock = _setup(hass, mock_config_entry, room_cfg)
    _devices(hass, **{AC: ("heat", {"temperature": 22.0}), TRV: ("heat", {"temperature": 21.0})})
    await _cycle(coordinator, clock)
    _devices(hass, **{AC: ("off", {"temperature": 22.0}), TRV: ("heat", {"temperature": 21.0})})
    await _cycle(coordinator, clock)
    store.async_update_room.assert_not_awaited()


@pytest.mark.asyncio
async def test_ac_switched_off_next_to_a_radiator_in_off_holds_the_room_off(hass, mock_config_entry):
    room_cfg = {**FOLLOW_ROOM, "acs": [AC], "devices": [*FOLLOW_ROOM["devices"], {"entity_id": AC, "type": "ac"}]}
    coordinator, store, clock = _setup(hass, mock_config_entry, room_cfg)
    _devices(hass, **{AC: ("cool", {"temperature": 22.0}), TRV: ("off", {"temperature": 5.0})})
    await _cycle(coordinator, clock)
    _devices(hass, **{AC: ("off", {"temperature": 22.0}), TRV: ("off", {"temperature": 5.0})})
    await _cycle(coordinator, clock)
    _, override = store.async_update_room.await_args.args
    assert override["override_type"] == "off"


@pytest.mark.asyncio
async def test_off_wins_over_a_setpoint_reported_with_it(hass, mock_config_entry):
    coordinator, store, clock = _setup(hass, mock_config_entry, AC_ROOM)
    _devices(hass, **{AC: ("heat", {"temperature": 22.0, "target_temp_step": 1})})
    await _cycle(coordinator, clock)
    _devices(hass, **{AC: ("off", {"temperature": 18.0, "target_temp_step": 1})})
    await _cycle(coordinator, clock)
    store.async_update_room.assert_awaited_once()
    assert store.async_update_room.await_args.args[1]["override_type"] == "off"


def _held_off(room_cfg=AC_ROOM, until=None):
    return {
        **room_cfg,
        "override_heat": None,
        "override_cool": None,
        "override_until": until,
        "override_type": "off",
    }


@pytest.mark.asyncio
async def test_switched_on_again_on_the_device_ends_the_off(hass, mock_config_entry):
    coordinator, store, clock = _setup(hass, mock_config_entry, _held_off())
    _devices(hass, **{AC: ("off", {"temperature": 22.0})})
    first = await _cycle(coordinator, clock)
    assert first["override_type"] == "off"
    _devices(hass, **{AC: ("heat", {"temperature": 22.0})})
    room = await _cycle(coordinator, clock)
    store.async_update_room.assert_awaited_once_with(
        AREA, {"override_heat": None, "override_cool": None, "override_until": None, "override_type": None}
    )
    assert room["override_active"] is False
    assert room["heat_target"] == 21.0


@pytest.mark.asyncio
async def test_switched_on_without_an_off_override_changes_nothing(hass, mock_config_entry):
    coordinator, store, clock = _setup(hass, mock_config_entry, AC_ROOM)
    _devices(hass, **{AC: ("off", {"temperature": 22.0})})
    await _cycle(coordinator, clock)
    _devices(hass, **{AC: ("heat", {"temperature": 22.0})})
    await _cycle(coordinator, clock)
    store.async_update_room.assert_not_awaited()


@pytest.mark.asyncio
async def test_setpoint_turned_during_the_off_becomes_the_target(hass, mock_config_entry):
    """The band comes from the schedule, not from the off override's empty sides."""
    coordinator, store, clock = _setup(hass, mock_config_entry, _held_off())
    _devices(hass, **{AC: ("heat", {"temperature": 22.0, "target_temp_step": 1})})
    await _cycle(coordinator, clock)
    _devices(hass, **{AC: ("heat", {"temperature": 23.0, "target_temp_step": 1})})
    await _cycle(coordinator, clock)
    _, override = store.async_update_room.await_args.args
    assert override["override_type"] == "custom"
    assert (override["override_heat"], override["override_cool"]) == (23.0, 24.0)


@pytest.mark.asyncio
async def test_expired_off_override_is_cleared(hass, mock_config_entry):
    coordinator, store, clock = _setup(hass, mock_config_entry, _held_off(until=time.time() - 60))
    _devices(hass, **{AC: ("off", {"temperature": 22.0})})
    room = await _cycle(coordinator, clock)
    assert room["override_active"] is False
    # Cleared in a background task
    store.async_update_room.assert_called_once_with(
        AREA, {"override_heat": None, "override_cool": None, "override_until": None, "override_type": None}
    )


def test_changed_age():
    from datetime import UTC, datetime

    from custom_components.roommind.coordinator import _changed_age

    state = MagicMock()
    state.last_changed = datetime.fromtimestamp(time.time() - 42, UTC)
    assert _changed_age(state) == pytest.approx(42, abs=2)
    state.last_changed = None
    assert _changed_age(state) is None
