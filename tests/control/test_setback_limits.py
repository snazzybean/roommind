"""A setback the device does not take (#619): step towards the target, then off; remember what it takes."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import MagicMock

import pytest
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.util import dt as dt_util

from custom_components.roommind.const import COMMAND_BACKOFF_FIRST_SECONDS, TargetTemps
from custom_components.roommind.const import SETBACK_CONFIRM_SECONDS as C
from custom_components.roommind.control import mpc_controller
from custom_components.roommind.control.mpc_controller import async_idle_device, setback_limits

from .conftest import build_hass

EID = "climate.ac"
DEVICES = [{"entity_id": EID, "type": "ac", "role": "auto", "idle_action": "setback", "idle_fan_mode": ""}]
ECO = TargetTemps(heat=18.0, cool=None)


class _Unit:
    """A heat-mode AC whose reported setpoint the test sets; it reports on every read unless ``reported`` is off."""

    def __init__(self, setpoint: float, clock: list[float], *, reported: bool = True) -> None:
        self.state = MagicMock()
        self.state.state = "heat"
        self.setpoint = setpoint
        self.reported = reported
        self.clock = clock
        self.report_at = clock[0]

    def get(self, _eid):
        self.state.attributes = {
            "hvac_modes": ["heat", "cool", "off"],
            "min_temp": 16.0,
            "max_temp": 30.0,
            "target_temp_step": 1.0,
            "temperature": self.setpoint,
        }
        if self.reported:
            self.report_at = self.clock[0]
        self.state.last_reported = dt_util.utcnow() - timedelta(seconds=self.clock[0] - self.report_at)
        return self.state


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(mpc_controller, "_now", lambda: now[0])
    return now


def _setup(unit):
    hass = build_hass()
    hass.states.get = MagicMock(side_effect=unit.get)
    return hass


def _sent(hass, service="set_temperature"):
    return [c.args[2] for c in hass.services.async_call.call_args_list if c.args[1] == service]


async def _idle(hass, targets=ECO):
    return await async_idle_device(hass, EID, DEVICES, area_id="wz", targets=targets)


@pytest.mark.asyncio
async def test_a_unit_refusing_16_gets_17_and_keeps_it_every_night(clock):
    unit = _Unit(29.0, clock)
    hass = _setup(unit)

    assert await _idle(hass)
    assert [d["temperature"] for d in _sent(hass)] == [16.0]

    clock[0] += 30
    assert await _idle(hass)
    assert len(_sent(hass)) == 1  # no resend while the unit has not answered

    clock[0] += C - 29
    assert await _idle(hass)
    assert [d["temperature"] for d in _sent(hass)] == [16.0, 17.0]

    unit.setpoint = 17.0
    clock[0] += C + 1
    assert await _idle(hass)
    assert setback_limits.limit(EID, "heat") == 17.0

    # the next night: 17 straight away
    unit.setpoint = 29.0
    mpc_controller._remember_command(EID, "set_temperature", {"temperature": 29.0})
    hass.services.async_call.reset_mock()
    clock[0] += 3600
    assert await _idle(hass)
    assert [d["temperature"] for d in _sent(hass)] == [17.0]


@pytest.mark.asyncio
async def test_a_unit_taking_no_setback_short_of_the_target_is_turned_off(clock):
    unit = _Unit(29.0, clock)
    hass = _setup(unit)
    await _idle(hass)
    clock[0] += C + 1
    await _idle(hass)
    clock[0] += C + 1
    assert not await _idle(hass)
    # turning the AC off does not park it on min_temp; that temperature is not its idle action
    assert [d["temperature"] for d in _sent(hass)] == [16.0, 17.0]
    assert _sent(hass, "set_hvac_mode")[-1]["hvac_mode"] == "off"

    # comfort 20 still idles at a setback of 18
    unit.state.state = "heat"
    unit.setpoint = 29.0
    hass.services.async_call.reset_mock()
    clock[0] += 3600
    assert await _idle(hass, TargetTemps(heat=20.0, cool=None))
    assert [d["temperature"] for d in _sent(hass)] == [18.0]


@pytest.mark.asyncio
async def test_a_unit_clamping_to_its_own_limit_is_left_there(clock):
    unit = _Unit(29.0, clock)
    hass = _setup(unit)
    await _idle(hass)
    unit.setpoint = 17.0  # takes 16 as 17
    clock[0] += C + 1
    assert await _idle(hass)
    clock[0] += 30
    assert await _idle(hass)
    assert [d["temperature"] for d in _sent(hass)] == [16.0]


@pytest.mark.asyncio
async def test_a_unit_taking_the_setback_is_unchanged(clock):
    unit = _Unit(29.0, clock)
    hass = _setup(unit)
    await _idle(hass)
    unit.setpoint = 16.0
    for _ in range(5):
        clock[0] += 30
        assert await _idle(hass)
    assert [d["temperature"] for d in _sent(hass)] == [16.0]
    assert setback_limits.limit(EID, "heat") is None


@pytest.mark.asyncio
async def test_no_verdict_without_a_report_after_the_send(clock):
    """A slow cloud integration has not reported yet: neither step nor off."""
    unit = _Unit(29.0, clock)
    hass = _setup(unit)
    await _idle(hass)
    unit.reported = False
    clock[0] += C + 100
    assert await _idle(hass)
    assert [d["temperature"] for d in _sent(hass)] == [16.0]
    # a report after the send that still shows the old value is a refusal
    unit.reported = True
    clock[0] += 30
    await _idle(hass)
    assert [d["temperature"] for d in _sent(hass)] == [16.0, 17.0]


@pytest.mark.asyncio
async def test_a_failed_send_waits_for_the_report_instead_of_resending(clock):
    unit = _Unit(29.0, clock)
    hass = _setup(unit)
    hass.services.async_call.side_effect = Exception("value rejected by device")
    assert not await _idle(hass)
    clock[0] += 30
    assert not await _idle(hass)
    assert len(_sent(hass)) == 1
    hass.services.async_call.side_effect = None
    clock[0] += C - 29
    assert await _idle(hass)
    # once more after an error: it may have been the connection
    assert [d["temperature"] for d in _sent(hass)] == [16.0, 16.0]


@pytest.mark.asyncio
async def test_cooling_is_mirrored(clock):
    unit = _Unit(18.0, clock)
    unit.state.state = "cool"
    hass = _setup(unit)
    targets = TargetTemps(heat=None, cool=27.0)
    await _idle(hass, targets)
    clock[0] += C + 1
    await _idle(hass, targets)
    assert [d["temperature"] for d in _sent(hass)] == [29.0, 28.0]
    clock[0] += C + 1
    assert not await _idle(hass, targets)
    assert setback_limits.limit(EID, "cool") == 27.0


@pytest.mark.asyncio
async def test_a_timeout_on_the_retry_starts_the_series_over(clock):
    unit = _Unit(29.0, clock)
    hass = _setup(unit)
    hass.services.async_call.side_effect = Exception("value rejected by device")
    await _idle(hass)
    clock[0] += C + 1
    hass.services.async_call.side_effect = TimeoutError("no answer")
    await _idle(hass)
    hass.services.async_call.side_effect = None
    # the second failure of the same value doubles its wait (#626)
    clock[0] += 2 * COMMAND_BACKOFF_FIRST_SECONDS
    await _idle(hass)
    assert [d["temperature"] for d in _sent(hass)] == [16.0, 16.0, 16.0]


@pytest.mark.asyncio
async def test_a_timeout_is_no_answer_and_the_setback_goes_out_again(clock):
    unit = _Unit(29.0, clock)
    hass = _setup(unit)
    hass.services.async_call.side_effect = TimeoutError("no answer")
    assert not await _idle(hass)
    hass.services.async_call.side_effect = None
    clock[0] += 30
    assert not await _idle(hass)
    clock[0] += COMMAND_BACKOFF_FIRST_SECONDS - 30
    assert await _idle(hass)
    assert [d["temperature"] for d in _sent(hass)] == [16.0, 16.0]
    assert setback_limits.limit(EID, "heat") is None


@pytest.mark.asyncio
async def test_a_half_degree_device_steps_by_its_own_step(clock):
    unit = _Unit(29.0, clock)
    hass = _setup(unit)
    get = unit.get

    def half_step(eid):
        state = get(eid)
        state.attributes["target_temp_step"] = 0.5
        return state

    hass.states.get = MagicMock(side_effect=half_step)
    await _idle(hass)
    clock[0] += C + 1
    await _idle(hass)
    assert [d["temperature"] for d in _sent(hass)] == [16.0, 16.5]


@pytest.mark.asyncio
async def test_a_retry_held_back_by_the_backoff_is_still_sent_before_the_next_step(clock):
    """#626 holds a value that failed before for longer than the 3-min verdict: its retry comes late, not never."""
    unit = _Unit(29.0, clock)
    hass = _setup(unit)
    hass.services.async_call.side_effect = Exception("value rejected by device")
    sixteen = {"entity_id": EID, "temperature": 16.0}
    mpc_controller.command_backoff.failed(EID, "set_temperature", sixteen, clock[0] - 1000)
    mpc_controller.command_backoff.failed(EID, "set_temperature", sixteen, clock[0] - 900)
    for _ in range(30):
        await _idle(hass)
        clock[0] += 30
    assert [d["temperature"] for d in _sent(hass)][:4] == [16.0, 16.0, 17.0, 17.0]


@pytest.mark.asyncio
async def test_a_unit_rejecting_below_heat_min_without_reporting_steps_and_turns_off(clock):
    """#628: a value refused as invalid leaves no report on some integrations; step to 17, then off."""
    unit = _Unit(20.0, clock, reported=False)
    unit.report_at = clock[0] - 10.0
    hass = _setup(unit)

    async def reject_below_18(_domain, service, data, **_kwargs):
        if service == "set_temperature" and data["temperature"] < 18.0:
            raise ServiceValidationError("below the 18.0 °C minimum for hvac_mode heat")

    hass.services.async_call.side_effect = reject_below_18

    assert not await _idle(hass)
    clock[0] += C + 1
    assert not await _idle(hass)  # retries 16.0 once
    clock[0] += C + 1
    assert not await _idle(hass)  # steps to 17.0
    clock[0] += C + 1
    assert not await _idle(hass)  # retries 17.0 once
    clock[0] += C + 1
    assert not await _idle(hass)  # turns off

    setbacks = [d["temperature"] for d in _sent(hass)][:4]
    assert setbacks == [16.0, 16.0, 17.0, 17.0]
    assert _sent(hass, "set_hvac_mode")[-1]["hvac_mode"] == "off"


@pytest.mark.asyncio
async def test_a_unit_rejecting_16_without_reporting_accepts_17_and_holds(clock):
    """#628: 16 refused as invalid without a report, 17 taken: 17 is held."""
    unit = _Unit(20.0, clock, reported=False)
    unit.report_at = clock[0] - 10.0
    hass = _setup(unit)

    async def reject_below_17(_domain, service, data, **_kwargs):
        if service == "set_temperature" and data["temperature"] < 17.0:
            raise ServiceValidationError("below the 17.0 °C minimum for hvac_mode heat")
        if service == "set_temperature":
            unit.setpoint = data["temperature"]
            unit.report_at = clock[0]

    hass.services.async_call.side_effect = reject_below_17

    assert not await _idle(hass)
    clock[0] += C + 1
    assert not await _idle(hass)
    clock[0] += C + 1
    assert await _idle(hass)
    assert [d["temperature"] for d in _sent(hass)] == [16.0, 16.0, 17.0]
    assert _sent(hass, "set_hvac_mode") == []


@pytest.mark.asyncio
async def test_a_silent_unit_failing_with_another_error_is_not_stepped(clock):
    """An outage, not a refusal: without a report the unit gets the same value again, never off."""
    unit = _Unit(20.0, clock, reported=False)
    unit.report_at = clock[0] - 10.0
    hass = _setup(unit)

    async def unreachable(_domain, service, data, **_kwargs):
        if service == "set_temperature":
            raise HomeAssistantError("connection lost")

    hass.services.async_call.side_effect = unreachable

    for _ in range(12):
        assert not await _idle(hass)
        clock[0] += C + 1
    assert {d["temperature"] for d in _sent(hass)} == {16.0}
    assert _sent(hass, "set_hvac_mode") == []
    assert setback_limits.limit(EID, "heat") is None
