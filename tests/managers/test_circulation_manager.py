"""The fan of a shared climate device evens out its rooms (#276)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.roommind.const import MODE_IDLE
from custom_components.roommind.managers.circulation_manager import CirculationController, air_would_help, is_quiet
from custom_components.roommind.managers.shared_device_arbiter import ABSTAIN_OFF, ABSTAIN_WINDOW, RoomVote

EID = "climate.furnace"


def vote(area: str, temp: float | None, heat: float | None = 21.0, cool: float | None = None, **kw) -> RoomVote:
    return RoomVote(area, MODE_IDLE, temp=temp, heat_target=heat, cool_target=cool, **kw)


APART = [vote("a", 24.0), vote("b", 20.0)]
EVEN = [vote("a", 21.4), vote("b", 21.2)]


# --- when -------------------------------------------------------------------


def test_the_mixture_has_to_help_a_room_that_needs_it():
    assert air_would_help(APART, False)
    assert not air_would_help(EVEN, False)
    assert not air_would_help([vote("a", 26.0), vote("b", 22.0)], False), "warm enough, however warm the other one is"
    assert not air_would_help([vote("a", 24.0), vote("b", 18.0, heat=16.0)], False), "its eco target is met"


def test_nobody_gets_worse_off_than_the_worst_room_was():
    eco = [vote("a", 18.3, heat=18.0), vote("b", 21.1, too_warm=21.0), vote("c", 21.1, too_warm=21.0)]
    assert not air_would_help(eco, False), "the bedroom met its eco target, the others would need heat"
    sunny = [vote("a", 21.3), vote("b", 25.0, too_warm=21.0), vote("c", 21.3)]
    assert air_would_help(sunny, False)


def test_a_too_warm_room_gets_the_others_cool_air():
    assert air_would_help([vote("a", 27.0, None, 24.0), vote("b", 23.0, None, 24.0)], False)
    assert not air_would_help([vote("a", 23.0, None, 24.0), vote("b", 20.0, None, 24.0)], False)


def test_it_goes_on_until_the_rooms_are_close():
    closer = [vote("a", 22.0), vote("b", 20.6)]
    assert not air_would_help(closer, False)
    assert air_would_help(closer, True)


def test_no_mixing_with_an_open_window_or_one_known_room():
    assert not air_would_help([*APART, vote("c", 21.0, abstain=ABSTAIN_WINDOW)], False)
    assert not air_would_help([vote("a", 20.0), vote("b", None)], False)
    assert not air_would_help([vote("a", 24.0, self_regulated=True), vote("b", 20.0)], False)


def test_a_room_switched_off_lends_its_air_but_does_not_ask():
    off = vote("a", 24.0, abstain=ABSTAIN_OFF)
    assert air_would_help([off, vote("b", 20.0)], False)
    assert not air_would_help([vote("a", 24.0), vote("b", 20.0, abstain=ABSTAIN_OFF)], False)


def test_quiet_at_night_next_to_a_bed_and_when_everybody_is_away():
    bedroom = [vote("a", 24.0), vote("b", 20.0, resting=True)]
    assert is_quiet(bedroom, 23) and is_quiet(bedroom, 5)
    assert not is_quiet(bedroom, 12)
    assert not is_quiet(APART, 23)
    assert is_quiet([vote("a", 24.0, resting=True), vote("b", 20.0, resting=True)], 12)


# --- the device ---------------------------------------------------------------


class Unit:
    def __init__(self, state="off", hvac_modes=("off", "heat"), fan_modes=("auto", "on"), fan_mode="auto"):
        self.state = SimpleNamespace(
            state=state,
            attributes={"hvac_modes": list(hvac_modes), "fan_modes": list(fan_modes), "fan_mode": fan_mode},
        )
        self.lags = False
        self.calls: list[tuple[str, str | None]] = []
        self.hass = MagicMock()
        self.hass.states.get = lambda eid: self.state if eid == EID else None
        self.hass.services.async_call = AsyncMock(side_effect=self.call)

    async def call(self, _domain, service, data, **_kw) -> None:
        self.calls.append((service, data.get("fan_mode")))
        if self.lags:
            return
        if service == "set_fan_mode":
            self.state.attributes["fan_mode"] = data["fan_mode"]
        elif service == "set_hvac_mode":
            self.state.state = data["hvac_mode"]

    @property
    def fan(self) -> str:
        return self.state.attributes["fan_mode"]


def decide(ctl, votes, now, allowed=True, hour=12) -> bool:
    return ctl.decide(EID, votes, now, allowed=allowed, hour=hour)


def test_a_run_has_a_least_and_a_longest_time_and_a_rest():
    ctl = CirculationController(Unit().hass)
    assert decide(ctl, APART, 0)
    assert decide(ctl, EVEN, 570), "short runs are only noise"
    assert not decide(ctl, EVEN, 600)
    assert not decide(ctl, APART, 1470)
    assert decide(ctl, APART, 1500)
    assert decide(ctl, APART, 5070)
    assert not decide(ctl, APART, 5100)


def test_an_open_window_ends_it_at_once():
    ctl = CirculationController(Unit().hass)
    assert decide(ctl, APART, 0)
    assert not decide(ctl, [*APART, vote("c", 21.0, abstain=ABSTAIN_WINDOW)], 60)


def test_heating_ends_it_at_once():
    ctl = CirculationController(Unit().hass)
    assert decide(ctl, APART, 0)
    assert not decide(ctl, APART, 30, allowed=False)
    assert not ctl.is_on(EID)


@pytest.mark.parametrize(
    "unit",
    [
        Unit(state="unavailable"),
        Unit(fan_modes=("low", "high"), fan_mode="low"),
        Unit(fan_mode="on"),
        Unit(state="fan_only", hvac_modes=("off", "cool", "fan_only")),
    ],
    ids=["unavailable", "no way to blow alone", "fan always on", "blows when idle anyway"],
)
def test_a_fan_that_cannot_or_already_does_is_left_alone(unit):
    assert not decide(CirculationController(unit.hass), APART, 0)


@pytest.mark.asyncio
async def test_a_thermostats_fan_goes_on_and_back_to_what_it_was():
    unit = Unit(fan_modes=("on", "off"), fan_mode="off")
    ctl = CirculationController(unit.hass)
    assert decide(ctl, APART, 0) and await ctl.async_start(EID, 0)
    assert unit.fan == "on" and ctl.get_state() == {EID: "fan:off"} and ctl.dirty
    await ctl.async_start(EID, 30)
    decide(ctl, APART, 60, allowed=False)
    await ctl.async_stop(EID, 60)
    assert unit.fan == "off"
    await ctl.async_stop(EID, 90)
    assert ctl.get_state() == {}
    assert unit.calls == [("set_fan_mode", "on"), ("set_fan_mode", "off")]


@pytest.mark.asyncio
async def test_a_device_that_reports_late_is_not_told_every_cycle_and_still_stopped():
    unit = Unit()
    unit.lags = True
    ctl = CirculationController(unit.hass)
    decide(ctl, APART, 0)
    for now in (0, 30, 60):
        await ctl.async_start(EID, now)
    assert unit.calls == [("set_fan_mode", "on")]
    # Not shown yet, but it was told to: it has to be told back
    await ctl.async_stop(EID, 90)
    unit.state.attributes["fan_mode"] = "on"
    await ctl.async_stop(EID, 120)
    assert unit.calls == [("set_fan_mode", "on"), ("set_fan_mode", "auto")]
    unit.state.attributes["fan_mode"] = "auto"
    await ctl.async_stop(EID, 300)
    assert ctl.get_state() == {}


@pytest.mark.asyncio
async def test_a_fan_mode_chosen_by_hand_stays():
    unit = Unit(fan_modes=("auto", "on", "circulate"))
    ctl = CirculationController(unit.hass)
    decide(ctl, APART, 0)
    await ctl.async_start(EID, 0)
    unit.state.attributes["fan_mode"] = "circulate"
    await ctl.async_stop(EID, 600)
    assert unit.fan == "circulate" and ctl.get_state() == {}


@pytest.mark.asyncio
async def test_a_fan_set_back_by_hand_ends_the_run():
    unit = Unit(fan_modes=("auto", "on", "circulate"))
    ctl = CirculationController(unit.hass)
    decide(ctl, APART, 0)
    await ctl.async_start(EID, 0)
    await ctl.async_start(EID, 30)
    unit.state.attributes["fan_mode"] = "circulate"
    assert not await ctl.async_start(EID, 600)
    await ctl.async_stop(EID, 630)
    assert unit.fan == "circulate" and ctl.get_state() == {} and len(unit.calls) == 1
    assert not decide(ctl, APART, 660)


@pytest.mark.asyncio
async def test_a_fan_refused_while_off_is_asked_again_once_the_thermostat_is_on():
    unit = Unit()
    unit.hass.services.async_call = AsyncMock(side_effect=ValueError("not while off"))
    ctl = CirculationController(unit.hass)
    assert decide(ctl, APART, 0)
    assert not await ctl.async_start(EID, 0)
    for now in (30, 210):
        await ctl.async_stop(EID, now)
    assert ctl.get_state() == {} and unit.hass.services.async_call.await_count == 1
    assert not decide(ctl, APART, 1000)
    unit.state.state = "heat"
    assert decide(ctl, APART, 1030)


@pytest.mark.asyncio
async def test_a_call_that_failed_but_worked_is_taken_back():
    unit = Unit()
    unit.hass.services.async_call = AsyncMock(side_effect=TimeoutError)
    ctl = CirculationController(unit.hass)
    decide(ctl, APART, 0)
    await ctl.async_start(EID, 0)
    unit.hass.services.async_call = AsyncMock(side_effect=unit.call)
    unit.state.attributes["fan_mode"] = "on"
    await ctl.async_stop(EID, 30)
    assert unit.fan == "auto"


@pytest.mark.asyncio
async def test_after_a_restart_the_fan_is_given_back():
    unit = Unit(fan_mode="on")
    ctl = CirculationController(unit.hass)
    ctl.load_state({EID: "fan:auto", "climate.odd": "auto"})
    assert ctl.get_state() == {EID: "fan:auto"}
    unit.state.state = "unavailable"
    await ctl.async_release(set(), set(), 0)
    assert unit.calls == []
    unit.state.state = "off"
    await ctl.async_release(set(), set(), 30)
    assert unit.fan == "auto"
    ctl.load_state({"climate.gone": "fan:auto"})
    unit.hass.is_running = False
    await ctl.async_release(set(), set(), 60)
    assert ctl.get_state()
    unit.hass.is_running = True
    await ctl.async_release(set(), set(), 60)
    assert ctl.get_state() == {}


@pytest.mark.asyncio
async def test_a_released_device_does_not_blow_on():
    unit = Unit(state="off", hvac_modes=("off", "cool", "fan_only"))
    ctl = CirculationController(unit.hass)
    assert decide(ctl, APART, 0) and await ctl.async_start(EID, 0)
    unit.state.state = "fan_only"
    unit.hass.services.async_call = AsyncMock(side_effect=TimeoutError)
    await ctl.async_release(set(), set(), 30)
    unit.hass.services.async_call = AsyncMock(side_effect=unit.call)
    await ctl.async_release(set(), set(), 60)
    assert unit.calls == [], "asked a moment ago"
    await ctl.async_release(set(), set(), 210)
    assert unit.state.state == "off"
    await ctl.async_release(set(), set(), 240)
    assert ctl.get_state() == {}


@pytest.mark.asyncio
async def test_a_thermostat_that_rested_in_heat_goes_back_to_it():
    unit = Unit(state="heat", hvac_modes=("off", "heat", "fan_only"))
    ctl = CirculationController(unit.hass)
    assert decide(ctl, APART, 0)
    unit.state.state = "fan_only"
    assert await ctl.async_start(EID, 0)
    decide(ctl, APART, 30, allowed=False)
    await ctl.async_stop(EID, 30, idle=True)
    assert unit.state.state == "heat"
    await ctl.async_stop(EID, 60)
    assert ctl.get_state() == {} and len(unit.calls) == 1


@pytest.mark.asyncio
async def test_a_device_that_does_not_take_fan_only_does_not_count_as_blowing():
    unit = Unit(state="off", hvac_modes=("off", "cool", "fan_only"))
    ctl = CirculationController(unit.hass)
    assert decide(ctl, APART, 0)
    assert await ctl.async_start(EID, 0) and await ctl.async_start(EID, 150)
    assert not await ctl.async_start(EID, 180)
    assert not decide(ctl, APART, 2000), "asked again only much later"
    assert decide(ctl, APART, 21800)


@pytest.mark.asyncio
@pytest.mark.parametrize(("conflicts", "calls"), [((), [("set_hvac_mode", None)]), (("cool", "fan_only"), [])])
async def test_the_mode_before_the_fan_is_not_given_back_against_the_group(conflicts, calls):
    unit = Unit()
    unit.state.state = "cool"
    unit.state.attributes["hvac_modes"] = ["off", "heat", "cool", "fan_only"]
    ctl = CirculationController(unit.hass)
    assert decide(ctl, APART, 0) and await ctl.async_start(EID, 0)
    unit.state.state = "fan_only"
    decide(ctl, APART, 60, allowed=False)
    await ctl.async_stop(EID, 60, conflicts=frozenset(conflicts))
    assert unit.calls == calls
