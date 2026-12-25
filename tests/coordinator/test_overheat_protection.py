"""Overheat protection of a boiler master: the last rooms' valves stay open after it stops."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

import custom_components.roommind.managers.compressor_group_manager as cgm
from custom_components.roommind.const import MODE_HEATING, MODE_IDLE
from custom_components.roommind.managers.shared_device_arbiter import SharedDecision
from custom_components.roommind.managers.shared_device_controller import SharedOutcome

from .conftest import _create_coordinator, _make_store_mock, make_mock_states_get
from .test_master_device import _make_master_state, _room_with_device

LIVING = "living_room_abc12345"
OFFICE = "office_abc12345"


def _group(**overrides):
    return {
        "id": "g1",
        "name": "Kessel",
        "members": ["climate.living_trv", "climate.office_trv"],
        "master_entity": "climate.boiler",
        "min_run_minutes": 1,
        "min_off_minutes": 1,
        "overheat_protection": True,
        "overheat_hold_seconds": 300,
        **overrides,
    }


def _setup(hass, mock_config_entry, *, temps, group=None, settings=None):
    rooms = {
        LIVING: _room_with_device(LIVING, "climate.living_trv", comfort_temp=21.0),
        OFFICE: _room_with_device(
            OFFICE, "climate.office_trv", comfort_temp=21.0, temperature_sensor="sensor.office_temp"
        ),
    }
    store = _make_store_mock(rooms)
    store.get_settings.return_value = {
        "climate_control_active": True,
        "compressor_groups": [group or _group()],
        **(settings or {}),
    }
    master = _make_master_state("heat")
    getters = {
        "living": make_mock_states_get(temp=temps[LIVING]),
        "office": make_mock_states_get(temp=temps[OFFICE]),
    }

    def states_get(eid):
        if eid == "climate.boiler":
            return master
        if eid == "sensor.office_temp":
            return getters["office"]("sensor.living_room_temp")
        return getters["living"](eid)

    hass.states.get = MagicMock(side_effect=states_get)
    hass.services.async_call = AsyncMock()
    hass.data = {"roommind": {"store": store}}
    coordinator = _create_coordinator(hass, mock_config_entry)
    coordinator._compressor_manager.load_groups(store.get_settings.return_value["compressor_groups"])
    coordinator._compressor_manager.set_master_action("g1", "heat")
    # Past the master's min run
    coordinator._compressor_manager.get_state("g1").master_on_since = cgm.monotonic() - 3600
    return coordinator, rooms, master


def _calls(hass, service, eid):
    return [
        c.args[2]
        for c in hass.services.async_call.call_args_list
        if len(c.args) >= 3 and c.args[0] == "climate" and c.args[1] == service and c.args[2].get("entity_id") == eid
    ]


def _closed(hass, eid):
    """Whether *eid* got a command that closes it (off, or a setpoint at room level)."""
    return any(c["hvac_mode"] == "off" for c in _calls(hass, "set_hvac_mode", eid)) or any(
        c["temperature"] < 25 for c in _calls(hass, "set_temperature", eid)
    )


def _was_heating(coordinator, *areas):
    for area in areas:
        coordinator._previous_modes[area] = MODE_HEATING


def _untouched(hass, eid):
    return not _calls(hass, "set_hvac_mode", eid) and not _calls(hass, "set_temperature", eid)


def _opened(hass, eid):
    """Held open: heat mode and a boost setpoint, not the room target."""
    return (
        _calls(hass, "set_hvac_mode", eid)[-1]["hvac_mode"] == "heat"
        and _calls(hass, "set_temperature", eid)[-1]["temperature"] > 25
    )


@pytest.mark.asyncio
async def test_last_room_keeps_its_valve_open_while_the_boiler_stops(hass, mock_config_entry):
    coordinator, rooms, _ = _setup(hass, mock_config_entry, temps={LIVING: "22.0", OFFICE: "22.0"})
    rooms[OFFICE]["devices"] = []  # only the living room is in the group here
    _was_heating(coordinator, LIVING)

    result = await coordinator._async_update_data()

    # The boiler goes off at once; the valve is left as it was until the boiler had its turn
    assert _calls(hass, "set_hvac_mode", "climate.boiler")[-1]["hvac_mode"] == "off"
    assert _untouched(hass, "climate.living_trv")
    assert result["rooms"][LIVING]["mode"] == MODE_IDLE
    state = coordinator._compressor_manager.get_state("g1")
    assert set(state.overheat_hold) == {LIVING}
    # A refresh right away opens the valve fully
    assert coordinator._overheat_timers.get("g1") is not None

    hass.services.async_call.reset_mock()
    result = await coordinator._async_update_data()
    room = result["rooms"][LIVING]
    assert room["mode"] == MODE_IDLE
    assert room["overheat_hold_active"] is True
    assert room["overheat_hold_until"] is not None
    assert _opened(hass, "climate.living_trv")

    # After the hold the valve closes as usual
    until, wall = state.overheat_hold[LIVING]
    state.overheat_hold[LIVING] = (cgm.monotonic() - 1, wall)
    hass.services.async_call.reset_mock()
    result = await coordinator._async_update_data()
    assert result["rooms"][LIVING]["overheat_hold_active"] is False
    assert _closed(hass, "climate.living_trv")
    coordinator.cancel_master_delay_timers()
    assert coordinator._overheat_timers == {}


@pytest.mark.asyncio
async def test_a_room_that_is_not_last_is_not_touched(hass, mock_config_entry):
    coordinator, _, _ = _setup(hass, mock_config_entry, temps={LIVING: "22.0", OFFICE: "18.0"})
    _was_heating(coordinator, LIVING, OFFICE)

    result = await coordinator._async_update_data()

    # The office still heats: the boiler keeps running, the living room gets no boost
    assert not [c for c in _calls(hass, "set_hvac_mode", "climate.boiler") if c["hvac_mode"] == "off"]
    assert result["rooms"][OFFICE]["mode"] == MODE_HEATING
    assert result["rooms"][LIVING]["overheat_hold_active"] is False
    assert _untouched(hass, "climate.living_trv")
    state = coordinator._compressor_manager.get_state("g1")
    assert state.overheat_new == set()
    assert state.overheat_pending == {}

    hass.services.async_call.reset_mock()
    result = await coordinator._async_update_data()
    assert result["rooms"][LIVING]["overheat_hold_active"] is False
    assert _closed(hass, "climate.living_trv")
    coordinator.cancel_master_delay_timers()


@pytest.mark.asyncio
async def test_min_run_keeps_the_valve_open_until_the_boiler_may_stop(hass, mock_config_entry):
    coordinator, rooms, _ = _setup(
        hass, mock_config_entry, temps={LIVING: "22.0", OFFICE: "22.0"}, group=_group(min_run_minutes=15)
    )
    rooms[OFFICE]["devices"] = []
    coordinator._compressor_manager.get_state("g1").master_on_since = cgm.monotonic() - 60
    _was_heating(coordinator, LIVING)

    await coordinator._async_update_data()
    hass.services.async_call.reset_mock()
    result = await coordinator._async_update_data()

    assert not _calls(hass, "set_hvac_mode", "climate.boiler")
    assert result["rooms"][LIVING]["overheat_hold_active"] is True
    assert result["rooms"][LIVING]["overheat_hold_until"] is None
    assert _opened(hass, "climate.living_trv")
    # The boiler still heats the room: its afterglow starts once the boiler stops
    assert coordinator._residual_tracker.minutes_since_stop(LIVING) is None
    # At most the remaining min run (14 min) plus the hold time
    deadline = coordinator._compressor_manager.get_state("g1").overheat_pending[LIVING]
    assert 14 * 60 + 300 - 5 < deadline - cgm.monotonic() <= 14 * 60 + 300
    coordinator.cancel_master_delay_timers()


@pytest.mark.asyncio
async def test_waiting_for_a_boiler_that_does_not_stop_ends(hass, mock_config_entry):
    coordinator, rooms, _ = _setup(
        hass, mock_config_entry, temps={LIVING: "22.0", OFFICE: "22.0"}, group=_group(min_run_minutes=15)
    )
    rooms[OFFICE]["devices"] = []
    coordinator._compressor_manager.get_state("g1").master_on_since = cgm.monotonic() - 60
    _was_heating(coordinator, LIVING)
    await coordinator._async_update_data()
    state = coordinator._compressor_manager.get_state("g1")
    state.overheat_pending[LIVING] = cgm.monotonic() - 1

    hass.services.async_call.reset_mock()
    result = await coordinator._async_update_data()

    assert result["rooms"][LIVING]["overheat_hold_active"] is False
    assert _closed(hass, "climate.living_trv")
    assert state.overheat_pending == {}
    coordinator.cancel_master_delay_timers()


@pytest.mark.asyncio
async def test_hold_ends_when_the_boiler_heats_again(hass, mock_config_entry):
    coordinator, _, master = _setup(hass, mock_config_entry, temps={LIVING: "22.0", OFFICE: "22.0"})
    _was_heating(coordinator, LIVING, OFFICE)
    await coordinator._async_update_data()
    state = coordinator._compressor_manager.get_state("g1")
    assert set(state.overheat_hold) == {LIVING, OFFICE}

    # The office needs heat again after the boiler's min off time
    master.state = "off"
    state.master_off_since = cgm.monotonic() - 3600
    state.overheat_hold.pop(OFFICE)
    coordinator._previous_modes[OFFICE] = MODE_IDLE
    base = hass.states.get.side_effect
    cold = make_mock_states_get(temp="18.0")
    hass.states.get = MagicMock(
        side_effect=lambda eid: cold("sensor.living_room_temp") if eid == "sensor.office_temp" else base(eid)
    )
    hass.services.async_call.reset_mock()
    await coordinator._async_update_data()
    assert _calls(hass, "set_hvac_mode", "climate.boiler")[-1]["hvac_mode"] == "heat"
    assert state.overheat_hold == {}

    hass.services.async_call.reset_mock()
    result = await coordinator._async_update_data()
    assert result["rooms"][LIVING]["overheat_hold_active"] is False
    assert _closed(hass, "climate.living_trv")
    coordinator.cancel_master_delay_timers()


@pytest.mark.asyncio
async def test_hold_applies_with_an_open_window(hass, mock_config_entry):
    coordinator, rooms, _ = _setup(hass, mock_config_entry, temps={LIVING: "18.0", OFFICE: "22.0"})
    rooms[OFFICE]["devices"] = []
    rooms[LIVING]["window_sensors"] = ["binary_sensor.living_window"]
    rooms[LIVING]["window_open_delay"] = 0
    base = hass.states.get.side_effect

    def with_window(eid):
        if eid == "binary_sensor.living_window":
            state = MagicMock()
            state.state = "on"
            state.attributes = {}
            return state
        return base(eid)

    hass.states.get = MagicMock(side_effect=with_window)
    _was_heating(coordinator, LIVING)

    await coordinator._async_update_data()
    result = await coordinator._async_update_data()

    assert result["rooms"][LIVING]["mode"] == MODE_IDLE
    assert result["rooms"][LIVING]["overheat_hold_active"] is True
    assert _calls(hass, "set_hvac_mode", "climate.living_trv")[-1]["hvac_mode"] == "heat"
    coordinator.cancel_master_delay_timers()


@pytest.mark.asyncio
async def test_without_the_option_the_valve_closes_and_run_on_applies(hass, mock_config_entry):
    coordinator, rooms, _ = _setup(
        hass,
        mock_config_entry,
        temps={LIVING: "22.0", OFFICE: "22.0"},
        group=_group(overheat_protection=False, run_on_seconds=600),
    )
    rooms[OFFICE]["devices"] = []
    _was_heating(coordinator, LIVING)

    result = await coordinator._async_update_data()

    assert result["rooms"][LIVING]["overheat_hold_active"] is False
    # Run-on: the boiler keeps running
    assert not _calls(hass, "set_hvac_mode", "climate.boiler")
    coordinator.cancel_master_delay_timers()


@pytest.mark.asyncio
async def test_climate_control_off_forgets_the_hold(hass, mock_config_entry):
    coordinator, rooms, _ = _setup(hass, mock_config_entry, temps={LIVING: "22.0", OFFICE: "22.0"})
    rooms[OFFICE]["devices"] = []
    _was_heating(coordinator, LIVING)
    await coordinator._async_update_data()
    assert coordinator._compressor_manager.get_state("g1").overheat_hold
    await coordinator._async_update_data()

    coordinator.hass.data["roommind"]["store"].get_settings.return_value["climate_control_active"] = False
    result = await coordinator._async_update_data()

    assert coordinator._compressor_manager.get_state("g1").overheat_hold == {}
    assert result["rooms"][LIVING]["overheat_hold_active"] is False
    coordinator.cancel_master_delay_timers()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("decided", "running", "held"),
    [
        (MODE_HEATING, MODE_HEATING, "closes"),  # the boiler's own room still takes its heat
        (MODE_IDLE, MODE_HEATING, "pending"),  # only its min run keeps it on
        (MODE_IDLE, MODE_IDLE, "hold"),
    ],
)
async def test_master_with_rooms_of_its_own(hass, mock_config_entry, decided, running, held):
    """A main device that is a room device too (#642): its own rooms count as others that want heat."""
    coordinator, rooms, master = _setup(hass, mock_config_entry, temps={LIVING: "22.0", OFFICE: "22.0"})
    manager = coordinator._compressor_manager
    state = manager.get_state("g1")
    manager.set_desired_action("g1", "idle")
    assert manager.room_overheat_hold("g1", LIVING, was_heating=True, heating=False) == ("wait", None)
    coordinator._shared.outcomes["climate.boiler"] = SharedOutcome(
        SharedDecision(mode=decided, reason=""), [], running=running
    )

    await coordinator._async_follow_fed_master("g1", manager.get_groups()["g1"], master, rooms)

    assert state.overheat_new == set()
    assert set(state.overheat_pending) == ({LIVING} if held == "pending" else set())
    assert set(state.overheat_hold) == ({LIVING} if held == "hold" else set())
