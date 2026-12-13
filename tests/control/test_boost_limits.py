"""A proportional AC setpoint the device does not take in its mode (#624): the room target or the value
it clamps to instead, the unlimited value again after an hour, then less often."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from custom_components.roommind.const import TargetTemps
from custom_components.roommind.control import mpc_controller
from custom_components.roommind.control.mpc_controller import MODE_COOLING, MODE_HEATING, MPCController, boost_limits
from custom_components.roommind.control.thermal_model import RoomModelManager

from .conftest import build_hass, make_room

EID = "climate.hp"


class _Unit:
    """An AC in *mode* that keeps its setpoint for anything below ``floor`` (cool) or above ``ceiling`` (heat).

    ``error``: a refusal raises. ``clamp``: takes the floor/ceiling instead. ``lag``: a taken value
    shows that many seconds later. ``echo``: a refused value shows for 60 s first. ``whole``: shows
    whole degrees and reports no step. ``lost``: (from, to) in monotonic time, commands vanish
    without an error.
    """

    def __init__(self, clock, *, mode="cool", setpoint=24.0, floor=16.0, ceiling=30.0, **kw):
        self.clock = clock
        self.mode = mode
        self.setpoint = setpoint
        self.floor = floor
        self.ceiling = ceiling
        self.error = kw.get("error", False)
        self.clamp = kw.get("clamp", False)
        self.lag = kw.get("lag", 0.0)
        self.echo = kw.get("echo", False)
        self.whole = kw.get("whole", False)
        self.lost = kw.get("lost")
        self.pending: list[tuple[float, float]] = []
        self.echo_until = 0.0
        self.echo_value = 0.0
        self.sent: list[float] = []

    def shown(self) -> float:
        while self.pending and self.pending[0][0] <= self.clock[0]:
            self.setpoint = self.pending.pop(0)[1]
        value = self.echo_value if self.clock[0] < self.echo_until else self.setpoint
        return float(round(value)) if self.whole else value

    def get(self, _eid):
        state = MagicMock()
        state.state = self.mode
        state.attributes = {
            "hvac_modes": ["off", "heat", "cool"],
            "min_temp": 8.0,
            "max_temp": 30.0,
            "temperature": self.shown(),
        }
        if not self.whole:
            state.attributes["target_temp_step"] = 1.0
        state.last_reported = dt_util.utcnow()
        return state

    async def call(self, domain, service, data, **_kw):
        if service != "set_temperature":
            return
        value = data["temperature"]
        self.sent.append(value)
        if self.mode not in ("heat", "cool") or (self.lost and self.lost[0] <= self.clock[0] < self.lost[1]):
            return
        if (self.mode == "cool" and value < self.floor) or (self.mode == "heat" and value > self.ceiling):
            if self.clamp:
                value = self.floor if self.mode == "cool" else self.ceiling
            elif self.error:
                raise HomeAssistantError(f"{value} is out of range for hvac_mode {self.mode}")
            elif self.echo:
                self.echo_value, self.echo_until = value, self.clock[0] + 60
            if not self.clamp:
                return
        self.pending.append((self.clock[0] + self.lag, value))


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(mpc_controller, "_now", lambda: now[0])
    return now


def _setup(unit, *, climate_mode="cool_only", direct=False):
    hass = build_hass()
    hass.states.get = MagicMock(side_effect=unit.get)
    hass.services.async_call.side_effect = unit.call
    room = make_room(thermostats=[], acs=[EID], climate_mode=climate_mode)
    if direct:
        room["devices"][0]["setpoint_mode"] = "direct"
    ctrl = MPCController(
        hass, room, model_manager=RoomModelManager(), outdoor_temp=25.0, settings={}, has_external_sensor=True
    )
    return hass, ctrl


async def _run(ctrl, clock, minutes, *, cool=17.0, heat=None, boost=8.0, current_temp=19.5):
    targets = TargetTemps(heat=heat, cool=cool)
    for _ in range(int(minutes * 2)):
        clock[0] += 30
        if cool is not None:
            await ctrl.async_apply(
                MODE_COOLING, targets, power_fraction=1.0, current_temp=current_temp, cooling_boost_target=boost
            )
        else:
            await ctrl.async_apply(
                MODE_HEATING, targets, power_fraction=1.0, current_temp=current_temp, heating_boost_target=boost
            )


def _refused(side="cool"):
    return boost_limits.get_state()[EID][side][0]


@pytest.mark.asyncio
async def test_a_unit_ignoring_8_in_cool_mode_gets_the_target(clock):
    unit = _Unit(clock)
    hass, ctrl = _setup(unit)
    await _run(ctrl, clock, 9)
    assert unit.setpoint == 24.0  # judged only 10 min after the first send
    assert boost_limits.get_state() == {}
    await _run(ctrl, clock, 3)
    assert unit.setpoint == 17.0
    count = len(unit.sent)
    await _run(ctrl, clock, 30)
    assert set(unit.sent[count:]) <= {17.0}
    assert unit.setpoint == 17.0
    assert boost_limits.get_state() == {EID: {"cool": [8.0, 17.0]}}


@pytest.mark.asyncio
async def test_a_unit_refusing_with_errors_gets_the_target_after_ten_minutes(clock):
    unit = _Unit(clock, error=True)
    hass, ctrl = _setup(unit)
    await _run(ctrl, clock, 9)
    assert boost_limits.get_state() == {}  # an error may be the connection
    await _run(ctrl, clock, 4)
    assert _refused() == 8.0
    assert unit.setpoint == 17.0


@pytest.mark.asyncio
async def test_the_unlimited_value_goes_out_again_after_an_hour(clock):
    unit = _Unit(clock)
    hass, ctrl = _setup(unit)
    await _run(ctrl, clock, 15)
    count = len(unit.sent)
    await _run(ctrl, clock, 60)
    assert 8.0 in unit.sent[count:]
    assert unit.setpoint == 17.0  # the unit keeps what it took meanwhile
    assert _refused() == 8.0
    await _run(ctrl, clock, 12)
    count = len(unit.sent)
    await _run(ctrl, clock, 20)
    assert set(unit.sent[count:]) <= {17.0}


@pytest.mark.asyncio
async def test_lost_commands_heal_with_the_hourly_retry(clock):
    """15 min of commands vanishing without an error read as a refusal, the retry ends it."""
    unit = _Unit(clock, floor=8.0, lost=(1000.0, 1000.0 + 15 * 60))
    hass, ctrl = _setup(unit)
    await _run(ctrl, clock, 20)
    assert _refused() == 8.0
    assert unit.setpoint == 17.0
    await _run(ctrl, clock, 70)
    assert boost_limits.get_state() == {}
    assert unit.setpoint == 8.0


@pytest.mark.asyncio
@pytest.mark.parametrize("floor", [16.0, 18.0])
async def test_a_target_past_the_units_limit_goes_out_as_before(clock, floor):
    """Custom 12, or a floor of 18 under the target 17: the target goes out, the unit holds its value."""
    unit = _Unit(clock, floor=floor)
    hass, ctrl = _setup(unit)
    target = 12.0 if floor == 16.0 else 17.0
    await _run(ctrl, clock, 30, cool=target)
    count = len(unit.sent)
    await _run(ctrl, clock, 20, cool=target)
    assert set(unit.sent[count:]) <= {target}
    assert unit.setpoint == 24.0


@pytest.mark.asyncio
async def test_a_unit_clamping_cool_setpoints_keeps_its_clamp(clock):
    """Shows 16 for a sent 8 (#617/#620 class): the boost stays at 16, not at the target 17."""
    unit = _Unit(clock, clamp=True)
    hass, ctrl = _setup(unit)
    await _run(ctrl, clock, 40)
    assert boost_limits.get_state() == {EID: {"cool": [8.0, 16.0]}}
    count = len(unit.sent)
    await _run(ctrl, clock, 20)
    assert set(unit.sent[count:]) <= {16.0}
    assert unit.setpoint == 16.0


@pytest.mark.asyncio
async def test_a_unit_clamping_heat_setpoints_keeps_its_clamp(clock):
    unit = _Unit(clock, mode="heat", setpoint=18.0, ceiling=27.0, clamp=True)
    hass, ctrl = _setup(unit, climate_mode="heat_only")
    await _run(ctrl, clock, 40, cool=None, heat=21.0, boost=29.0, current_temp=19.0)
    assert unit.setpoint == 27.0
    assert boost_limits.get_state()[EID]["heat"][1] == 27.0


@pytest.mark.asyncio
async def test_a_late_unit_is_judged_only_on_values_out_long_enough(clock):
    """Reports 330 s late; the target moves to 22 290 s after the boost of 8 went out."""
    unit = _Unit(clock, lag=330.0)
    hass, ctrl = _setup(unit)
    await _run(ctrl, clock, 5)
    await _run(ctrl, clock, 35, cool=22.0, boost=21.0, current_temp=23.0)
    await _run(ctrl, clock, 60)
    assert unit.shown() == 17.0


@pytest.mark.asyncio
async def test_a_lost_target_send_heals(clock):
    unit = _Unit(clock)
    hass, ctrl = _setup(unit)
    await _run(ctrl, clock, 15, cool=22.0, current_temp=23.0)
    assert unit.shown() == 22.0 and _refused() == 8.0
    unit.lost = (clock[0], clock[0] + 11 * 60)
    await _run(ctrl, clock, 30)
    assert unit.shown() == 17.0


@pytest.mark.asyncio
async def test_a_limited_unit_still_cools_ahead(clock):
    """Eco 27 with comfort 24 coming: a limited unit gets the coming 24, not 27."""
    unit = _Unit(clock, setpoint=30.0)
    hass, ctrl = _setup(unit)
    await _run(ctrl, clock, 15, cool=27.0, current_temp=28.0)
    assert unit.shown() == 27.0
    ctrl._lead_cool = 24.0
    await _run(ctrl, clock, 10, cool=27.0, current_temp=28.0)
    assert unit.shown() == 24.0


@pytest.mark.asyncio
async def test_the_heat_side_mirrors_it(clock):
    unit = _Unit(clock, mode="heat", setpoint=18.0, ceiling=25.0)
    hass, ctrl = _setup(unit, climate_mode="heat_only")
    await _run(ctrl, clock, 15, cool=None, heat=21.0, boost=29.0, current_temp=19.0)
    assert unit.sent[0] > 25.0
    assert unit.setpoint == 21.0
    assert _refused("heat") == unit.sent[0]


@pytest.mark.asyncio
async def test_an_echo_that_falls_back_is_no_take(clock):
    unit = _Unit(clock, echo=True)
    hass, ctrl = _setup(unit)
    await _run(ctrl, clock, 15)
    assert unit.setpoint == 17.0
    assert _refused() == 8.0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kw", [{}, {"lag": 240.0}, {"lag": 420.0}, {"whole": True}, {"whole": True, "lag": 300.0}], ids=str
)
async def test_a_unit_taking_the_boost_is_not_limited(clock, kw):
    unit = _Unit(clock, floor=8.0, **kw)
    hass, ctrl = _setup(unit)
    await _run(ctrl, clock, 60)
    assert boost_limits.get_state() == {}
    assert unit.setpoint == 8.0


@pytest.mark.asyncio
async def test_a_unit_showing_whole_degrees_near_the_target_is_not_limited(clock):
    """No step, whole degrees: 20.6 shows as 21, between the 22 before and the send."""
    unit = _Unit(clock, setpoint=22.0, floor=0.0, whole=True)
    hass, ctrl = _setup(unit)
    await _run(ctrl, clock, 30, cool=22.0, boost=20.6, current_temp=22.3)
    await _run(ctrl, clock, 30, cool=20.0, boost=17.0, current_temp=21.0)
    assert boost_limits.get_state() == {}
    assert unit.setpoint == 17.0


@pytest.mark.asyncio
async def test_a_short_outage_with_errors_limits_nothing(clock):
    unit = _Unit(clock, floor=8.0)
    hass, ctrl = _setup(unit)
    ok = unit.call

    async def outage(domain, service, data, **_kw):
        if clock[0] < 1000 + 5 * 60:
            raise HomeAssistantError("connection lost")
        await ok(domain, service, data)

    hass.services.async_call.side_effect = outage
    await _run(ctrl, clock, 15)
    assert boost_limits.get_state() == {}
    assert unit.shown() == 8.0


@pytest.mark.asyncio
async def test_a_timeout_is_no_refusal(clock):
    unit = _Unit(clock)
    hass, ctrl = _setup(unit)

    async def hang(domain, service, data, **_kw):
        raise TimeoutError

    hass.services.async_call.side_effect = hang
    await _run(ctrl, clock, 5)
    assert boost_limits.get_state() == {}


@pytest.mark.asyncio
async def test_a_switch_on_send_is_not_judged(clock):
    unit = _Unit(clock)
    unit.mode = "off"
    hass, ctrl = _setup(unit)
    await _run(ctrl, clock, 0.5)
    unit.mode = "cool"  # switched on, kept its old setpoint
    clock[0] += 700
    await _run(ctrl, clock, 0.5)
    assert boost_limits.get_state() == {}


@pytest.mark.asyncio
async def test_direct_units_are_left_alone(clock):
    unit = _Unit(clock)
    hass, ctrl = _setup(unit, direct=True)
    await _run(ctrl, clock, 15)
    assert set(unit.sent) == {17.0}
    assert boost_limits.get_state() == {}
