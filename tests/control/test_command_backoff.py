"""A command that failed goes out again only after a growing wait (#626)."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.roommind.const import (
    COMMAND_BACKOFF_FIRST_SECONDS,
    COMMAND_BACKOFF_MAX_SECONDS,
    COMMAND_BACKOFF_SERVICE_MAX_SECONDS,
    MODE_HEATING,
    TargetTemps,
)
from custom_components.roommind.control.mpc_controller import (
    _CALL_FAILED,
    MPCController,
    async_climate_command,
    async_idle_device,
    async_turn_off_climate,
    command_backoff,
    setback_limits,
)
from custom_components.roommind.control.thermal_model import RoomModelManager
from custom_components.roommind.managers.command_backoff import CommandBackoff

from .conftest import build_hass, make_room

EID = "climate.bedroom_trv"


@pytest.fixture
def clock(mono_clock):
    return mono_clock


def _trv(hass, mode="heat", temperature=5.0):
    state = MagicMock()
    state.state = mode
    state.attributes = {"hvac_modes": ["heat", "off"], "min_temp": 5.0, "max_temp": 30.0, "temperature": temperature}
    hass.states.get = MagicMock(side_effect=lambda eid: state if eid == EID else None)
    return state


def _refuse(hass, *refused):
    """The integration raises for the given services (a radio over its duty cycle)."""
    calls = []

    async def call(domain, service, data, **kwargs):
        calls.append((service, {k: v for k, v in data.items() if k != "entity_id"}))
        if service in refused:
            raise HomeAssistantError("DUTY_CYCLE")

    hass.services.async_call.side_effect = call
    return calls


# --- CommandBackoff ---------------------------------------------------------------------------


def test_the_wait_doubles_with_every_failure_up_to_the_cap():
    backoff = CommandBackoff()
    data = {"entity_id": EID, "hvac_mode": "off"}
    now, waits = 0.0, []
    for _ in range(12):
        backoff.failed(EID, "set_hvac_mode", data, now)
        wait = 0.0
        while backoff.waiting(EID, "set_hvac_mode", data, now + wait):
            wait += 1.0
        waits.append(wait)
        now += wait
    assert waits[:4] == [COMMAND_BACKOFF_FIRST_SECONDS * f for f in (1, 2, 4, 8)]
    assert waits[-1] == COMMAND_BACKOFF_MAX_SECONDS
    assert max(waits) == COMMAND_BACKOFF_MAX_SECONDS


def test_another_command_of_the_service_waits_with_the_failures_in_a_row():
    backoff = CommandBackoff()
    off = {"entity_id": EID, "hvac_mode": "off"}
    heat = {"entity_id": EID, "hvac_mode": "heat"}
    backoff.failed(EID, "set_hvac_mode", off, 0.0)
    assert backoff.waiting(EID, "set_hvac_mode", heat, COMMAND_BACKOFF_FIRST_SECONDS - 1)
    assert not backoff.waiting(EID, "set_hvac_mode", heat, COMMAND_BACKOFF_FIRST_SECONDS)
    for at in (60.0, 180.0, 420.0):
        backoff.failed(EID, "set_hvac_mode", off, at)
    # four failures in a row: another command waits at most the service cap, the off itself 8 min
    assert backoff.waiting(EID, "set_hvac_mode", heat, 420.0 + COMMAND_BACKOFF_SERVICE_MAX_SECONDS - 1)
    assert not backoff.waiting(EID, "set_hvac_mode", heat, 420.0 + COMMAND_BACKOFF_SERVICE_MAX_SECONDS)
    assert backoff.waiting(EID, "set_hvac_mode", off, 420.0 + COMMAND_BACKOFF_SERVICE_MAX_SECONDS)


def test_a_drifting_setpoint_on_a_dead_radio_goes_out_ever_more_rarely():
    backoff = CommandBackoff()
    sent = []
    for cycle in range(240):  # two hours, a new value every cycle
        now = cycle * 30.0
        data = {"entity_id": EID, "temperature": 20.0 + cycle * 0.1, "hvac_mode": "heat"}
        if not backoff.waiting(EID, "set_temperature", data, now):
            sent.append(now)
            backoff.failed(EID, "set_temperature", data, now)
    gaps = [b - a for a, b in zip(sent, sent[1:], strict=False)]
    assert gaps[:2] == [COMMAND_BACKOFF_FIRST_SECONDS, 2 * COMMAND_BACKOFF_FIRST_SECONDS]
    assert set(gaps[2:]) == {COMMAND_BACKOFF_SERVICE_MAX_SECONDS}
    assert len(sent) <= 7200 / COMMAND_BACKOFF_SERVICE_MAX_SECONDS + 1


def test_a_failure_long_after_the_last_one_starts_a_new_row():
    backoff = CommandBackoff()
    off = {"entity_id": EID, "hvac_mode": "off"}
    heat = {"entity_id": EID, "hvac_mode": "heat"}
    for at in (0.0, 60.0, 180.0):
        backoff.failed(EID, "set_hvac_mode", off, at)
    later = 180.0 + COMMAND_BACKOFF_MAX_SECONDS + 1
    backoff.failed(EID, "set_hvac_mode", off, later)
    assert backoff.waiting(EID, "set_hvac_mode", heat, later + COMMAND_BACKOFF_FIRST_SECONDS - 1)
    assert not backoff.waiting(EID, "set_hvac_mode", heat, later + COMMAND_BACKOFF_FIRST_SECONDS)


def test_other_services_and_devices_do_not_wait():
    backoff = CommandBackoff()
    backoff.failed(EID, "set_hvac_mode", {"entity_id": EID, "hvac_mode": "off"}, 0.0)
    assert not backoff.waiting(EID, "set_temperature", {"entity_id": EID, "temperature": 5.0}, 10.0)
    assert not backoff.waiting(
        "climate.other", "set_hvac_mode", {"entity_id": "climate.other", "hvac_mode": "off"}, 10.0
    )


def test_alternating_values_each_keep_their_wait():
    """While the radio is down the plan switches between boost and proportional value: neither goes out every cycle."""
    backoff = CommandBackoff()
    boost = {"entity_id": EID, "temperature": 30.0, "hvac_mode": "heat"}
    gentle = {"entity_id": EID, "temperature": 26.0, "hvac_mode": "heat"}
    sent = []
    for cycle in range(240):  # two hours
        now = cycle * 30.0
        data = boost if cycle % 2 else gentle
        if not backoff.waiting(EID, "set_temperature", data, now):
            sent.append(now)
            backoff.failed(EID, "set_temperature", data, now)
    assert len(sent) <= 16
    assert all(b - a >= COMMAND_BACKOFF_FIRST_SECONDS for a, b in zip(sent, sent[1:], strict=False))


def test_values_no_longer_asked_for_are_dropped():
    backoff = CommandBackoff()
    backoff.failed(EID, "set_temperature", {"entity_id": EID, "temperature": 26.0}, 0.0)
    later = 10 * COMMAND_BACKOFF_MAX_SECONDS
    backoff.failed(EID, "set_temperature", {"entity_id": EID, "temperature": 27.0}, later)
    assert len(backoff._failed[(EID, "set_temperature")].commands) == 1


def test_a_call_of_the_service_that_goes_through_ends_the_wait():
    backoff = CommandBackoff()
    off = {"entity_id": EID, "hvac_mode": "off"}
    backoff.failed(EID, "set_hvac_mode", off, 0.0)
    backoff.succeeded(EID, "set_hvac_mode")
    assert not backoff.waiting(EID, "set_hvac_mode", off, 1.0)
    # and the next failure starts with the first wait again
    backoff.failed(EID, "set_hvac_mode", off, 1.0)
    assert not backoff.waiting(EID, "set_hvac_mode", off, 1.0 + COMMAND_BACKOFF_FIRST_SECONDS)


def test_a_refused_value_holds_up_the_next_one_only_briefly():
    """A setback series (#619): 16 refused twice 3 min apart, then 17, whose retry 3 min later goes out."""
    backoff = CommandBackoff()
    sixteen = {"entity_id": EID, "temperature": 16.0}
    seventeen = {"entity_id": EID, "temperature": 17.0}
    backoff.failed(EID, "set_temperature", sixteen, 0.0)
    assert not backoff.waiting(EID, "set_temperature", sixteen, 180.0)
    backoff.failed(EID, "set_temperature", sixteen, 180.0)
    assert not backoff.waiting(EID, "set_temperature", seventeen, 360.0)
    backoff.failed(EID, "set_temperature", seventeen, 360.0)
    assert backoff.waiting(EID, "set_temperature", seventeen, 360.0 + COMMAND_BACKOFF_SERVICE_MAX_SECONDS - 1)
    assert not backoff.waiting(EID, "set_temperature", seventeen, 360.0 + COMMAND_BACKOFF_SERVICE_MAX_SECONDS)
    assert COMMAND_BACKOFF_SERVICE_MAX_SECONDS <= 180


def test_forget_ends_every_wait_of_the_device():
    backoff = CommandBackoff()
    backoff.failed(EID, "set_hvac_mode", {"entity_id": EID, "hvac_mode": "off"}, 0.0)
    backoff.failed(EID, "set_temperature", {"entity_id": EID, "temperature": 5.0}, 0.0)
    backoff.failed("climate.other", "set_hvac_mode", {"entity_id": "climate.other", "hvac_mode": "off"}, 0.0)
    backoff.forget(EID)
    assert not backoff.waiting(EID, "set_hvac_mode", {"entity_id": EID, "hvac_mode": "off"}, 1.0)
    assert not backoff.waiting(EID, "set_temperature", {"entity_id": EID, "temperature": 5.0}, 1.0)
    assert backoff.waiting("climate.other", "set_hvac_mode", {"entity_id": "climate.other", "hvac_mode": "off"}, 1.0)


def test_values_compare_at_a_tenth():
    backoff = CommandBackoff()
    backoff.failed(EID, "set_temperature", {"entity_id": EID, "temperature": 21.04}, 0.0)
    assert backoff.waiting(EID, "set_temperature", {"entity_id": EID, "temperature": 21.0}, 1.0)


def test_clear():
    backoff = CommandBackoff()
    backoff.failed(EID, "set_hvac_mode", {"entity_id": EID, "hvac_mode": "off"}, 0.0)
    backoff.clear()
    assert not backoff.waiting(EID, "set_hvac_mode", {"entity_id": EID, "hvac_mode": "off"}, 1.0)


# --- send paths ---------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_refused_off_is_not_sent_every_cycle(clock):
    """#626: the TRV keeps its idle setpoint, only the off is refused; it went out every 30 s."""
    hass = build_hass()
    _trv(hass)
    calls = _refuse(hass, "set_hvac_mode")
    offs = []
    for _ in range(2 * 60 * 2):  # two hours of 30-s cycles
        before = len(calls)
        await async_turn_off_climate(hass, EID)
        if len(calls) > before:
            offs.append(clock["now"])
        clock["now"] += 30
    gaps = [b - a for a, b in zip(offs, offs[1:], strict=False)]
    assert len(offs) <= 8
    assert gaps == sorted(gaps)
    assert gaps[0] == COMMAND_BACKOFF_FIRST_SECONDS


@pytest.mark.asyncio
async def test_a_device_that_heats_on_still_gets_its_off(clock):
    """Setpoint and off both refused, the TRV stays on its boost: RoomMind keeps trying at the cap."""
    hass = build_hass()
    _trv(hass, temperature=30.0)
    _refuse(hass, "set_hvac_mode", "set_temperature")
    offs = []
    end = clock["now"] + 6 * 3600
    while clock["now"] < end:
        before = hass.services.async_call.call_count
        await async_turn_off_climate(hass, EID)
        if any(c[0][1] == "set_hvac_mode" for c in hass.services.async_call.call_args_list[before:]):
            offs.append(clock["now"])
        clock["now"] += 30
    gaps = [b - a for a, b in zip(offs, offs[1:], strict=False)]
    assert gaps[-3:] == [COMMAND_BACKOFF_MAX_SECONDS] * 3


@pytest.mark.asyncio
async def test_heat_after_a_refused_off_waits_at_most_the_first_wait(clock):
    hass = build_hass()
    _trv(hass)
    _refuse(hass, "set_hvac_mode")
    await async_turn_off_climate(hass, EID)
    calls = _refuse(hass)
    clock["now"] += 30
    assert not await async_climate_command(hass, EID, "set_hvac_mode", {"hvac_mode": "heat"})
    clock["now"] += COMMAND_BACKOFF_FIRST_SECONDS - 30
    assert await async_climate_command(hass, EID, "set_hvac_mode", {"hvac_mode": "heat"})
    assert calls == [("set_hvac_mode", {"hvac_mode": "heat"})]


@pytest.mark.asyncio
async def test_a_device_that_answers_again_gets_the_off_with_the_next_try(clock):
    hass = build_hass()
    _trv(hass)
    _refuse(hass, "set_hvac_mode")
    await async_turn_off_climate(hass, EID)
    calls = _refuse(hass)
    clock["now"] += COMMAND_BACKOFF_FIRST_SECONDS - 30
    await async_turn_off_climate(hass, EID)
    assert calls == []
    clock["now"] += 30
    await async_turn_off_climate(hass, EID)
    assert calls == [("set_hvac_mode", {"hvac_mode": "off"})]
    assert not command_backoff.waiting(EID, "set_hvac_mode", {"entity_id": EID, "hvac_mode": "off"}, clock["now"])


@pytest.mark.asyncio
async def test_a_command_from_a_manager_waits_too(clock):
    hass = build_hass()
    _trv(hass)
    _refuse(hass, "set_hvac_mode")
    assert not await async_climate_command(hass, EID, "set_hvac_mode", {"hvac_mode": "dry"})
    calls = _refuse(hass)
    assert not await async_climate_command(hass, EID, "set_hvac_mode", {"hvac_mode": "dry"})
    assert calls == []


@pytest.mark.asyncio
async def test_a_refused_fan_only_waits(clock):
    hass = build_hass()
    state = _trv(hass, mode="cool")
    state.attributes = {**state.attributes, "hvac_modes": ["off", "cool", "fan_only"], "fan_modes": ["low"]}
    devices = [{"entity_id": EID, "type": "ac", "idle_action": "fan_only", "idle_fan_mode": "low"}]
    calls = _refuse(hass, "set_hvac_mode")
    await async_idle_device(hass, EID, devices)
    await async_idle_device(hass, EID, devices)
    assert calls == [("set_hvac_mode", {"hvac_mode": "fan_only"})]


@pytest.mark.asyncio
async def test_a_refused_fan_mode_waits(clock):
    """Neither the speed nor fan_only goes out again while the refused speed waits."""
    hass = build_hass()
    state = _trv(hass, mode="cool")
    state.attributes = {**state.attributes, "hvac_modes": ["off", "cool", "fan_only"], "fan_modes": ["low"]}
    devices = [{"entity_id": EID, "type": "ac", "idle_action": "fan_only", "idle_fan_mode": "low"}]
    calls = _refuse(hass, "set_fan_mode")
    await async_idle_device(hass, EID, devices)
    state.state = "fan_only"
    clock["now"] += 30
    await async_idle_device(hass, EID, devices)
    assert calls == [("set_hvac_mode", {"hvac_mode": "fan_only"}), ("set_fan_mode", {"fan_mode": "low"})]
    clock["now"] += COMMAND_BACKOFF_FIRST_SECONDS
    await async_idle_device(hass, EID, devices)
    assert calls[-2:] == [("set_hvac_mode", {"hvac_mode": "fan_only"}), ("set_fan_mode", {"fan_mode": "low"})]


@pytest.mark.asyncio
async def test_a_refused_fan_mode_waits_on_a_unit_without_state(clock):
    """An IR unit (state unknown): fan_only is not sent again every cycle while the speed waits."""
    hass = build_hass()
    state = _trv(hass, mode="unknown")
    state.attributes = {**state.attributes, "hvac_modes": ["off", "cool", "fan_only"], "fan_modes": ["low"]}
    devices = [{"entity_id": EID, "type": "ac", "idle_action": "fan_only", "idle_fan_mode": "low"}]
    calls = _refuse(hass, "set_fan_mode")
    await async_idle_device(hass, EID, devices)
    clock["now"] += 30
    await async_idle_device(hass, EID, devices)
    assert calls == [("set_hvac_mode", {"hvac_mode": "fan_only"}), ("set_fan_mode", {"fan_mode": "low"})]
    clock["now"] += COMMAND_BACKOFF_FIRST_SECONDS
    await async_idle_device(hass, EID, devices)
    assert calls[-2:] == [("set_hvac_mode", {"hvac_mode": "fan_only"}), ("set_fan_mode", {"fan_mode": "low"})]


@pytest.mark.asyncio
async def test_a_refused_fallback_setpoint_waits(clock):
    """A TRV without off gets min_temp instead; refused, it is not sent every cycle."""
    hass = build_hass()
    state = _trv(hass, temperature=21.0)
    state.attributes = {**state.attributes, "hvac_modes": ["heat"]}
    calls = _refuse(hass, "set_temperature")
    await async_turn_off_climate(hass, EID)
    clock["now"] += 30
    await async_turn_off_climate(hass, EID)
    assert calls == [("set_temperature", {"temperature": 5.0})]


@pytest.mark.asyncio
async def test_a_refused_setback_waits_without_touching_the_probe(clock):
    """An AC setback that has to wait is no send of the #619 series: nothing is noted for it."""
    hass = build_hass()
    state = _trv(hass, temperature=29.0)
    state.attributes = {**state.attributes, "hvac_modes": ["off", "heat", "cool"], "min_temp": 16.0}
    devices = [{"entity_id": EID, "type": "ac", "idle_action": "setback"}]
    calls = _refuse(hass)
    # an earlier setpoint failed: another one waits the first wait
    command_backoff.failed(EID, "set_temperature", {"entity_id": EID, "temperature": 29.0}, clock["now"])
    targets = TargetTemps(heat=18.0, cool=None)
    clock["now"] += 30
    assert not await async_idle_device(hass, EID, devices, targets=targets)
    assert calls == []
    assert EID not in setback_limits._probes
    clock["now"] += 30
    assert await async_idle_device(hass, EID, devices, targets=targets)
    assert calls == [("set_temperature", {"temperature": 16.0})]
    assert EID in setback_limits._probes


@pytest.mark.asyncio
async def test_the_controller_returns_failed_while_its_command_waits(clock):
    hass = build_hass()
    _trv(hass, temperature=21.0)
    ctrl = MPCController(
        hass,
        make_room(thermostats=[EID]),
        model_manager=RoomModelManager(),
        outdoor_temp=5.0,
        settings={},
        has_external_sensor=True,
    )
    _refuse(hass, "set_temperature")
    assert await ctrl._call("set_temperature", {"entity_id": EID, "temperature": 30.0}) == _CALL_FAILED
    calls = _refuse(hass)
    clock["now"] += 30
    assert await ctrl._call("set_temperature", {"entity_id": EID, "temperature": 30.0}) == _CALL_FAILED
    assert calls == []
    # another value waits only the first wait
    clock["now"] += COMMAND_BACKOFF_FIRST_SECONDS - 30
    assert await ctrl._call("set_temperature", {"entity_id": EID, "temperature": 25.0}) != _CALL_FAILED
    assert calls == [("set_temperature", {"temperature": 25.0})]


@pytest.mark.asyncio
async def test_heating_after_a_refused_off_is_sent_by_the_controller(clock):
    hass = build_hass()
    _trv(hass, temperature=5.0)
    ctrl = MPCController(
        hass,
        make_room(thermostats=[EID]),
        model_manager=RoomModelManager(),
        outdoor_temp=5.0,
        settings={},
        has_external_sensor=True,
    )
    _refuse(hass, "set_hvac_mode")
    await async_turn_off_climate(hass, EID)
    calls = _refuse(hass)
    clock["now"] += 30
    await ctrl.async_apply(MODE_HEATING, TargetTemps(heat=21.0, cool=24.0), power_fraction=1.0, current_temp=18.0)
    assert any(service == "set_temperature" for service, _ in calls)
