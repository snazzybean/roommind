"""Fan quiet hours in the coordinator cycle: per device, the ventilation or the room fan stays off."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from homeassistant.util import dt as dt_util

from custom_components.roommind.const import DOMAIN

from .conftest import SAMPLE_ROOM, _create_coordinator, _make_store_mock, make_mock_states_get

AREA = "living_room_abc12345"
VENT = "fan.bath"
ROOM_FAN = "fan.living_ceiling"


def _hhmm(offset_hours: int) -> str:
    return (dt_util.now() + timedelta(hours=offset_hours)).strftime("%H:%M")


def _times_now(prefix: str = "fan_quiet") -> dict:
    """Times around now, whatever the clock and Home Assistant's time zone say (general by default)."""
    return {f"{prefix}_start": _hhmm(-1), f"{prefix}_end": _hhmm(1)}


def _times_later(prefix: str = "fan_quiet") -> dict:
    """Times that have not started yet."""
    return {f"{prefix}_start": _hhmm(2), f"{prefix}_end": _hhmm(3)}


def _own(device: str) -> dict:
    return {f"{device}_quiet_enabled": True, f"{device}_quiet_custom": True}


def _quiet_now(device: str = "ventilation") -> dict:
    """The device's own quiet hours in the room, around now."""
    return {**_own(device), **_times_now(f"{device}_quiet")}


def _quiet_later(device: str = "ventilation") -> dict:
    """The device's own quiet hours in the room, not started yet."""
    return {**_own(device), **_times_later(f"{device}_quiet")}


NOT_QUIET = {"ventilation_quiet_enabled": False}

BATH = {**SAMPLE_ROOM, "ventilation_entity": VENT, "humidity_max": 60}
LIVING = {**SAMPLE_ROOM, "room_fan_entity": ROOM_FAN}


def _setup(hass, mock_config_entry, room, *, temp="21.0", humidity="75", settings=None, **states):
    store = _make_store_mock({AREA: room}, settings)
    hass.data = {DOMAIN: {"store": store}}
    base = make_mock_states_get(temp=temp, humidity=humidity)
    extra = {VENT: "off", ROOM_FAN: "off", **states}

    def get(eid):
        if eid in extra:
            return SimpleNamespace(state=extra[eid], attributes={})
        return base(eid)

    hass.states.get = get
    calls = []

    async def _call(domain, service, data, **_kw):
        eid = data.get("entity_id")
        calls.append((domain, service, eid))
        if eid in extra and service in ("turn_on", "turn_off"):
            extra[eid] = "on" if service == "turn_on" else "off"

    hass.services.async_call = AsyncMock(side_effect=_call)
    coordinator = _create_coordinator(hass, mock_config_entry)
    return coordinator, store, extra, calls


def _switch_calls(calls, eid):
    return [c[1] for c in calls if c[2] == eid and c[1] in ("turn_on", "turn_off")]


def _set_room(store, room):
    store.get_rooms.return_value = {AREA: room}
    store.get_room.return_value = room


async def _cycle(coordinator):
    return (await coordinator._async_update_data())["rooms"][AREA]


@pytest.mark.asyncio
async def test_humid_bathroom_in_quiet_hours_keeps_the_fan_off(hass, mock_config_entry):
    coordinator, store, _, calls = _setup(hass, mock_config_entry, {**BATH, **_quiet_now()})
    room = await _cycle(coordinator)
    assert room["ventilation_quiet"] is True
    assert room["humidity_high"] is True
    assert room["ventilation_active"] is False
    assert _switch_calls(calls, VENT) == []
    # Quiet hours over (here: moved later), the room still too humid: the fan starts at once
    _set_room(store, {**BATH, **_quiet_later()})
    room = await _cycle(coordinator)
    assert room["ventilation_quiet"] is False
    assert room["ventilation_active"] is True
    assert _switch_calls(calls, VENT) == ["turn_on"]


@pytest.mark.asyncio
async def test_quiet_hours_switch_the_ventilation_roommind_runs_off_at_once(hass, mock_config_entry):
    coordinator, store, extra, calls = _setup(hass, mock_config_entry, {**BATH, **_quiet_later()})
    await _cycle(coordinator)
    assert extra[VENT] == "on"
    # Quiet hours start within the minimum run: off anyway
    _set_room(store, {**BATH, **_quiet_now()})
    room = await _cycle(coordinator)
    assert room["ventilation_active"] is False
    assert extra[VENT] == "off"
    assert _switch_calls(calls, VENT) == ["turn_on", "turn_off"]
    store.async_save_settings.assert_any_await({"ventilation_state": {}})


@pytest.mark.asyncio
async def test_quiet_hours_leave_a_ventilation_switched_on_by_hand(hass, mock_config_entry):
    coordinator, _, extra, calls = _setup(hass, mock_config_entry, {**BATH, **_quiet_now()}, **{VENT: "on"})
    await _cycle(coordinator)
    await _cycle(coordinator)
    assert extra[VENT] == "on"
    assert _switch_calls(calls, VENT) == []


@pytest.mark.asyncio
async def test_quiet_hours_keep_the_room_fan_off_while_heating(hass, mock_config_entry):
    coordinator, store, extra, calls = _setup(
        hass, mock_config_entry, {**LIVING, **_quiet_later("room_fan")}, temp="18.0"
    )
    room = await _cycle(coordinator)
    assert room["mode"] == "heating" and room["room_fan_active"] is True
    _set_room(store, {**LIVING, **_quiet_now("room_fan")})
    room = await _cycle(coordinator)
    assert room["mode"] == "heating" and room["room_fan_quiet"] is True
    assert room["room_fan_active"] is False
    assert extra[ROOM_FAN] == "off"
    room = await _cycle(coordinator)
    assert _switch_calls(calls, ROOM_FAN) == ["turn_on", "turn_off"]


@pytest.mark.asyncio
async def test_without_quiet_hours_nothing_changes(hass, mock_config_entry):
    coordinator, _, _, calls = _setup(hass, mock_config_entry, {**BATH, **NOT_QUIET})
    room = await _cycle(coordinator)
    assert room["ventilation_quiet"] is False
    assert room["ventilation_active"] is True
    assert _switch_calls(calls, VENT) == ["turn_on"]


@pytest.mark.asyncio
async def test_outdoor_room_has_no_quiet_hours(hass, mock_config_entry):
    room = {**SAMPLE_ROOM, "is_outdoor": True, **_quiet_now(), **_quiet_now("room_fan")}
    coordinator, _, _, _ = _setup(hass, mock_config_entry, room)
    room = await _cycle(coordinator)
    assert room["ventilation_quiet"] is False
    assert room["room_fan_quiet"] is False


@pytest.mark.asyncio
async def test_quiet_hours_judge_the_outdoor_air_as_for_a_start(hass, mock_config_entry, monkeypatch):
    """The fan held off is not running: its looser keep-running margin must not apply."""
    from custom_components.roommind.managers import humidity_manager

    seen: list[bool] = []

    def _dries(*_args, running=False):
        seen.append(running)
        return True

    monkeypatch.setattr(humidity_manager, "outdoor_air_dries", _dries)
    coordinator, store, _, _ = _setup(hass, mock_config_entry, {**BATH, **_quiet_later()})
    await _cycle(coordinator)
    await _cycle(coordinator)
    assert seen == [False, True]
    _set_room(store, {**BATH, **_quiet_now()})
    await _cycle(coordinator)
    await _cycle(coordinator)
    assert seen[2:] == [False, False]


@pytest.mark.asyncio
async def test_a_room_without_own_times_uses_the_general_ones(hass, mock_config_entry):
    """Switched on with the general times of the settings; own times stored meanwhile do not count."""
    room = {**BATH, "ventilation_quiet_enabled": True, **_times_later("ventilation_quiet")}
    coordinator, store, _, calls = _setup(hass, mock_config_entry, room, settings=_times_now())
    assert (await _cycle(coordinator))["ventilation_quiet"] is True
    assert _switch_calls(calls, VENT) == []
    # The general times move on: the fan starts
    store.get_settings.return_value = {**store.get_settings.return_value, **_times_later()}
    room_state = await _cycle(coordinator)
    assert room_state["ventilation_quiet"] is False
    assert _switch_calls(calls, VENT) == ["turn_on"]


@pytest.mark.asyncio
async def test_own_times_win_over_the_general_ones(hass, mock_config_entry):
    room = {**BATH, **_quiet_later()}
    coordinator, _, _, calls = _setup(hass, mock_config_entry, room, settings=_times_now())
    assert (await _cycle(coordinator))["ventilation_quiet"] is False
    assert _switch_calls(calls, VENT) == ["turn_on"]


@pytest.mark.asyncio
async def test_switched_off_keeps_the_times_and_switched_on_brings_them_back(hass, mock_config_entry):
    coordinator, store, _, calls = _setup(
        hass, mock_config_entry, {**BATH, **_quiet_now(), "ventilation_quiet_enabled": False}
    )
    room = await _cycle(coordinator)
    assert room["ventilation_quiet"] is False
    assert _switch_calls(calls, VENT) == ["turn_on"]
    # Switched on again with the same stored times: quiet, the fan RoomMind runs goes off
    _set_room(store, {**BATH, **_quiet_now()})
    room = await _cycle(coordinator)
    assert room["ventilation_quiet"] is True
    assert _switch_calls(calls, VENT) == ["turn_on", "turn_off"]


@pytest.mark.asyncio
async def test_each_device_has_its_own_quiet_hours(hass, mock_config_entry):
    """Quiet hours for the ventilation leave the room fan alone, and the other way round."""
    room = {**BATH, "room_fan_entity": ROOM_FAN, **_quiet_now("ventilation")}
    coordinator, store, extra, calls = _setup(hass, mock_config_entry, room, temp="18.0")
    state = await _cycle(coordinator)
    assert (state["ventilation_quiet"], state["room_fan_quiet"]) == (True, False)
    assert state["mode"] == "heating" and state["room_fan_active"] is True
    assert extra[VENT] == "off" and extra[ROOM_FAN] == "on"
    _set_room(store, {**BATH, "room_fan_entity": ROOM_FAN, **_quiet_now("room_fan")})
    state = await _cycle(coordinator)
    assert (state["ventilation_quiet"], state["room_fan_quiet"]) == (False, True)
    assert extra[VENT] == "on" and extra[ROOM_FAN] == "off"
    assert _switch_calls(calls, VENT) == ["turn_on"]
    assert _switch_calls(calls, ROOM_FAN) == ["turn_on", "turn_off"]
