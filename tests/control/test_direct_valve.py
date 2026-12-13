"""Direct valve control through number entities (#413)."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from custom_components.roommind.const import (
    COMMAND_BACKOFF_MAX_SECONDS,
    VALVE_DWELL_SECONDS,
    VALVE_RELEASE_UNCONFIGURED_RESENDS,
    VALVE_RESEND_MAX_SECONDS,
    VALVE_SINGLE_RESEND_SECONDS,
    TargetTemps,
)
from custom_components.roommind.control import direct_valve
from custom_components.roommind.control.direct_valve import (
    async_release_orphaned_valves,
    async_release_valve,
    async_set_valve,
)
from custom_components.roommind.control.mpc_controller import MODE_COOLING, MODE_HEATING, MODE_IDLE, MPCController
from custom_components.roommind.control.thermal_model import RoomModelManager
from custom_components.roommind.managers.heat_source_orchestrator import DeviceCommand, HeatSourcePlan
from custom_components.roommind.utils.device_utils import (
    ValveEntities,
    get_direct_setpoint_eids,
    get_idle_action,
    get_valve_entities,
    get_valve_off_eids,
    has_direct_valve,
    valve_keeps_thermostat_off,
)

from .conftest import build_hass, make_room

OPEN = "number.trv_valve_opening_degree"
CLOSE = "number.trv_valve_closing_degree"
TRV = "climate.living_trv"


def _number(value=100.0, *, lo=0, hi=100, step=1, state=None):
    s = MagicMock()
    s.state = state if state is not None else str(value)
    s.attributes = {"min": lo, "max": hi, "step": step}
    return s


def _trv(hvac="heat"):
    s = MagicMock()
    s.state = hvac
    s.attributes = {"hvac_modes": ["off", "heat"], "min_temp": 5.0, "max_temp": 30.0, "target_temp_step": 0.5}
    return s


def _hass(states: dict):
    hass = build_hass()
    hass.states.get = MagicMock(side_effect=states.get)
    return hass


def _number_calls(hass):
    return [
        (c[0][2]["entity_id"], c[0][2]["value"])
        for c in hass.services.async_call.call_args_list
        if c[0][0] == "number" and c[0][1] == "set_value"
    ]


def _climate_calls(hass, service):
    return [c[0][2] for c in hass.services.async_call.call_args_list if c[0][0] == "climate" and c[0][1] == service]


def _valve_room(closing=True, **overrides):
    room = make_room(**overrides)
    for d in room["devices"]:
        if d["type"] == "trv":
            d["valve_opening_entity"] = OPEN
            if closing:
                d["valve_closing_entity"] = CLOSE
    return room


def _controller(hass, room, *, has_external_sensor=True):
    return MPCController(
        hass,
        room,
        model_manager=RoomModelManager(),
        outdoor_temp=5.0,
        settings={},
        has_external_sensor=has_external_sensor,
    )


# --- async_set_valve / async_release_valve ---------------------------------------------


@pytest.mark.asyncio
async def test_pins_opening_and_complementary_closing():
    hass = _hass({OPEN: _number(), CLOSE: _number()})

    await async_set_valve(hass, TRV, OPEN, CLOSE, 30.4, area_id="a")

    assert _number_calls(hass) == [(OPEN, 30.0), (CLOSE, 70.0)]


@pytest.mark.asyncio
async def test_scales_to_the_entity_range():
    """Some valves run 0-99: 100 % is their maximum."""
    hass = _hass({OPEN: _number(50, hi=99), CLOSE: _number(50, hi=99)})

    await async_set_valve(hass, TRV, OPEN, CLOSE, 100, area_id="a")

    assert _number_calls(hass) == [(OPEN, 99.0), (CLOSE, 0.0)]


@pytest.mark.asyncio
async def test_value_the_entity_already_holds_is_not_sent():
    hass = _hass({OPEN: _number(30), CLOSE: _number(70)})

    await async_set_valve(hass, TRV, OPEN, CLOSE, 30, area_id="a")

    assert _number_calls(hass) == []
    assert direct_valve._valve_sent[TRV][1] == 30


@pytest.mark.asyncio
async def test_changes_wait_for_the_dwell_unless_the_target_moves():
    """A 0.2 K sensor step moves the demand by 20 %: only a new target skips the dwell."""
    states = {OPEN: _number(), CLOSE: _number()}
    hass = _hass(states)
    with patch.object(direct_valve, "_now", return_value=1000.0):
        await async_set_valve(hass, TRV, OPEN, CLOSE, 30, area_id="a", target=21.0)
    states[OPEN], states[CLOSE] = _number(30), _number(70)
    hass.services.async_call.reset_mock()

    with patch.object(direct_valve, "_now", return_value=1060.0):
        await async_set_valve(hass, TRV, OPEN, CLOSE, 33, area_id="a", target=21.0)  # deadband
        await async_set_valve(hass, TRV, OPEN, CLOSE, 60, area_id="a", target=21.0)  # dwell
    assert _number_calls(hass) == []

    with patch.object(direct_valve, "_now", return_value=1060.0):
        await async_set_valve(hass, TRV, OPEN, CLOSE, 60, area_id="a", target=22.0)
    assert _number_calls(hass) == [(OPEN, 60.0), (CLOSE, 40.0)]

    states[OPEN], states[CLOSE] = _number(60), _number(40)
    hass.services.async_call.reset_mock()
    with patch.object(direct_valve, "_now", return_value=1060.0 + VALVE_DWELL_SECONDS):
        await async_set_valve(hass, TRV, OPEN, CLOSE, 45, area_id="a", target=22.0)
    assert _number_calls(hass) == [(OPEN, 45.0), (CLOSE, 55.0)]
    assert direct_valve.held_opening(TRV) == 0.45


@pytest.mark.asyncio
async def test_other_entities_are_sent_at_once():
    hass = _hass({OPEN: _number(), CLOSE: _number(), "number.other": _number()})
    with patch.object(direct_valve, "_now", return_value=1000.0):
        await async_set_valve(hass, TRV, OPEN, CLOSE, 30, area_id="a")
        hass.services.async_call.reset_mock()
        await async_set_valve(hass, TRV, "number.other", CLOSE, 40, area_id="a")
    assert ("number.other", 40.0) in _number_calls(hass)


@pytest.mark.asyncio
async def test_unavailable_entity_is_retried_next_cycle():
    states = {OPEN: _number(state="unavailable"), CLOSE: _number()}
    hass = _hass(states)

    await async_set_valve(hass, TRV, OPEN, CLOSE, 30, area_id="a")
    assert TRV not in direct_valve._valve_sent

    states[OPEN] = _number(100)
    hass.services.async_call.reset_mock()
    await async_set_valve(hass, TRV, OPEN, CLOSE, 32, area_id="a")
    assert (OPEN, 32.0) in _number_calls(hass)


@pytest.mark.asyncio
async def test_failed_call_is_not_remembered():
    hass = _hass({OPEN: _number(), CLOSE: _number()})
    hass.services.async_call.side_effect = RuntimeError("zigbee timeout")

    await async_set_valve(hass, TRV, OPEN, CLOSE, 30, area_id="a")

    assert TRV not in direct_valve._valve_sent


@pytest.mark.asyncio
async def test_a_write_that_keeps_failing_is_not_sent_every_cycle():
    """A held position whose write raises (ZHA) goes out again after 1, 2 ... min, not every 30 s (#626)."""
    hass = _hass({OPEN: _number(), CLOSE: _number()})
    hass.services.async_call.side_effect = RuntimeError("zigbee timeout")
    sent_at = []
    for t in range(0, 600, 30):
        hass.services.async_call.reset_mock()
        with patch.object(direct_valve, "_now", return_value=1000.0 + t):
            await async_set_valve(hass, TRV, OPEN, CLOSE, 30, area_id="a")
        if _number_calls(hass):
            sent_at.append(t)
    assert sent_at == [0, 60, 180, 420]

    hass.services.async_call.side_effect = None
    hass.services.async_call.reset_mock()
    with patch.object(direct_valve, "_now", return_value=1000.0 + 420 + COMMAND_BACKOFF_MAX_SECONDS):
        await async_set_valve(hass, TRV, OPEN, CLOSE, 30, area_id="a")
    assert _number_calls(hass) == [(OPEN, 30.0), (CLOSE, 70.0)]
    assert direct_valve.held_opening(TRV) == 0.3


@pytest.mark.asyncio
async def test_a_release_that_keeps_failing_is_not_sent_every_cycle():
    """A held valve whose release raises is asked for every cycle (climate control off): it waits (#626)."""
    hass = _hass({OPEN: _number(30), CLOSE: _number(70)})
    with patch.object(direct_valve, "_now", return_value=1000.0):
        await async_set_valve(hass, TRV, OPEN, CLOSE, 30, area_id="a")
    hass.services.async_call.side_effect = RuntimeError("zigbee timeout")
    sent_at = []
    for t in range(30, 300, 30):
        hass.services.async_call.reset_mock()
        with patch.object(direct_valve, "_now", return_value=1000.0 + t):
            await async_release_valve(hass, TRV, OPEN, CLOSE, area_id="a")
        if _number_calls(hass):
            sent_at.append(t)
    assert sent_at == [30, 90, 210]
    assert direct_valve.held_opening(TRV) == 0.3

    # a release nobody asks for again (unload, a save dropping the valve) goes out at once
    hass.services.async_call.side_effect = None
    hass.services.async_call.reset_mock()
    with patch.object(direct_valve, "_now", return_value=1300.0):
        await async_release_valve(hass, TRV, OPEN, CLOSE, area_id="a", once=True)
    assert _number_calls(hass) == [(OPEN, 100.0), (CLOSE, 100.0)]


@pytest.mark.asyncio
async def test_unusable_number_state_counts_as_unavailable():
    broken = _number()
    broken.attributes = {"min": "x"}
    flat = _number(lo=50, hi=50)
    hass = _hass({OPEN: broken, CLOSE: flat})

    await async_set_valve(hass, TRV, OPEN, CLOSE, 30, area_id="a")

    assert _number_calls(hass) == []


@pytest.mark.asyncio
async def test_non_numeric_state_is_sent():
    hass = _hass({OPEN: _number(state="idle"), CLOSE: _number(70)})

    await async_set_valve(hass, TRV, OPEN, CLOSE, 30, area_id="a")

    assert _number_calls(hass) == [(OPEN, 30.0)]


@pytest.mark.asyncio
async def test_release_sets_both_to_their_maximum_and_forgets_the_position():
    hass = _hass({OPEN: _number(30), CLOSE: _number(70)})
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 30, None, OPEN, CLOSE)

    await async_release_valve(hass, TRV, OPEN, CLOSE, area_id="a")

    assert _number_calls(hass) == [(OPEN, 100.0), (CLOSE, 100.0)]
    assert TRV not in direct_valve._valve_sent


@pytest.mark.asyncio
async def test_release_of_an_unavailable_valve_stays_on_record():
    hass = _hass({OPEN: _number(state="unavailable"), CLOSE: _number(70)})
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 30, 21.0, OPEN, CLOSE)

    await async_release_valve(hass, TRV, OPEN, CLOSE, area_id="a")

    assert direct_valve.held_opening(TRV) == 0.3


@pytest.mark.asyncio
async def test_orphaned_valves_are_released():
    hass = _hass({OPEN: _number(30), CLOSE: _number(70), "number.b": _number(30)})
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 30, 21.0, OPEN, CLOSE)
    direct_valve._valve_sent["climate.b"] = direct_valve._Held(0.0, 30, 21.0, "number.b", "number.bc")

    await direct_valve.async_release_orphaned_valves(hass, {"climate.b": ValveEntities("number.b", "number.bc")})

    assert _number_calls(hass) == [(OPEN, 100.0), (CLOSE, 100.0)]
    assert direct_valve.held_opening(TRV) is None
    assert direct_valve.held_opening("climate.b") == 0.3


@pytest.mark.asyncio
async def test_release_of_a_released_valve_sends_nothing():
    hass = _hass({OPEN: _number(100), CLOSE: _number(100)})

    await async_release_valve(hass, TRV, OPEN, CLOSE, area_id="a")

    assert _number_calls(hass) == []


@pytest.mark.asyncio
async def test_idle_opening_holds_both_positions_at_the_opening():
    """SONOFF TRV-ZBT: the second entity is the opening while the TRV does not heat (#482)."""
    hass = _hass({OPEN: _number(), CLOSE: _number(0)})

    await async_set_valve(hass, TRV, OPEN, CLOSE, 30.4, area_id="a", idle_opening=True)

    assert _number_calls(hass) == [(OPEN, 30.0), (CLOSE, 30.0)]


@pytest.mark.asyncio
async def test_idle_opening_release_closes_the_valve_while_idle():
    """Handed back as a normal TRV: open while it heats, closed while it does not (#482)."""
    hass = _hass({OPEN: _number(30), CLOSE: _number(30)})
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 30, None, OPEN, CLOSE, True)

    await async_release_valve(hass, TRV, OPEN, CLOSE, area_id="a", idle_opening=True)

    assert _number_calls(hass) == [(OPEN, 100.0), (CLOSE, 0.0)]
    assert TRV not in direct_valve._valve_sent


@pytest.mark.asyncio
async def test_a_changed_closing_mode_goes_out_within_the_dwell():
    states = {OPEN: _number(), CLOSE: _number()}
    hass = _hass(states)
    with patch.object(direct_valve, "_now", return_value=1000.0):
        await async_set_valve(hass, TRV, OPEN, CLOSE, 30, area_id="a", target=21.0)
    states[OPEN], states[CLOSE] = _number(30), _number(70)
    hass.services.async_call.reset_mock()

    with patch.object(direct_valve, "_now", return_value=1060.0):
        await async_set_valve(hass, TRV, OPEN, CLOSE, 30, area_id="a", target=21.0, idle_opening=True)

    assert _number_calls(hass) == [(CLOSE, 30.0)]


@pytest.mark.asyncio
async def test_a_valve_checked_in_one_closing_mode_is_checked_again_in_the_other():
    """A gen2 user switching to idle opening after the start check must get the idle position closed."""
    states = {OPEN: _number(100), CLOSE: _number(100)}
    hass = _hass(states)
    await async_release_valve(hass, TRV, OPEN, CLOSE, area_id="a")
    assert _number_calls(hass) == []

    await async_release_valve(hass, TRV, OPEN, CLOSE, area_id="a", idle_opening=True)
    assert _number_calls(hass) == [(CLOSE, 0.0)]

    states[CLOSE] = _number(0)
    hass.services.async_call.reset_mock()
    await async_release_valve(hass, TRV, OPEN, CLOSE, area_id="a", idle_opening=True)
    assert _number_calls(hass) == []


@pytest.mark.asyncio
async def test_a_changed_closing_mode_is_no_orphan():
    """Same entities, other mode: the next cycle rewrites the valve, no hand-back in between."""
    hass = _hass({OPEN: _number(30), CLOSE: _number(70)})
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 30, 21.0, OPEN, CLOSE)

    await direct_valve.async_release_orphaned_valves(hass, {TRV: ValveEntities(OPEN, CLOSE, True)})

    assert hass.services.async_call.call_count == 0
    assert direct_valve.held_opening(TRV) == 0.3


@pytest.mark.asyncio
async def test_unload_releases_each_valve_in_its_closing_mode():
    hass = _hass({OPEN: _number(30), CLOSE: _number(30), "number.b": _number(30), "number.bc": _number(70)})
    direct_valve._valve_sent["climate.b"] = direct_valve._Held(0.0, 30, None, "number.b", "number.bc")

    await direct_valve.async_release_all_valves(hass, {TRV: ValveEntities(OPEN, CLOSE, True)})

    assert sorted(_number_calls(hass)) == sorted(
        [(OPEN, 100.0), (CLOSE, 0.0), ("number.b", 100.0), ("number.bc", 100.0)]
    )


@pytest.mark.asyncio
async def test_an_orphan_is_released_in_its_own_closing_mode():
    hass = _hass({OPEN: _number(30), CLOSE: _number(30)})
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 30, 21.0, OPEN, CLOSE, True)

    await direct_valve.async_release_orphaned_valves(hass, {})

    assert _number_calls(hass) == [(OPEN, 100.0), (CLOSE, 0.0)]


@pytest.mark.asyncio
async def test_other_entities_of_a_checked_valve_are_left_alone_as_before():
    """Swapped entities in the same mode keep the once-per-start check of v1.8.0."""
    hass = _hass({OPEN: _number(100), CLOSE: _number(100), "number.other": _number(80)})
    await async_release_valve(hass, TRV, OPEN, CLOSE, area_id="a")

    await async_release_valve(hass, TRV, OPEN, "number.other", area_id="a")

    assert _number_calls(hass) == []


# --- controller ----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_heating_drives_the_valve_instead_of_a_boosted_setpoint():
    hass = _hass({TRV: _trv("off"), OPEN: _number(), CLOSE: _number()})
    ctrl = _controller(hass, _valve_room())

    await ctrl.async_apply(
        MODE_HEATING,
        TargetTemps(heat=21.0, cool=24.0),
        power_fraction=0.35,
        current_temp=20.6,
        heating_boost_target=30.0,
    )

    assert _number_calls(hass) == [(OPEN, 35.0), (CLOSE, 65.0)]
    # The proportional setpoint as on main: a later release without command leaves no boost behind
    [setpoint] = [c["temperature"] for c in _climate_calls(hass, "set_temperature")]
    assert 21.0 <= setpoint < 29.5
    assert [c["hvac_mode"] for c in _climate_calls(hass, "set_hvac_mode")] == ["heat"]


@pytest.mark.asyncio
async def test_idle_opening_trv_holds_both_positions_and_releases_closed():
    room = _valve_room()
    room["devices"][0]["valve_closing_mode"] = "idle_opening"
    states = {TRV: _trv("off"), OPEN: _number(), CLOSE: _number(0)}
    hass = _hass(states)
    ctrl = _controller(hass, room)

    await ctrl.async_apply(
        MODE_HEATING,
        TargetTemps(heat=21.0, cool=24.0),
        power_fraction=0.35,
        current_temp=20.6,
        heating_boost_target=30.0,
    )
    assert _number_calls(hass) == [(OPEN, 35.0), (CLOSE, 35.0)]

    states[OPEN], states[CLOSE] = _number(35), _number(35)
    hass.services.async_call.reset_mock()
    await ctrl.async_apply(MODE_IDLE, TargetTemps(heat=21.0, cool=24.0), power_fraction=0.0, current_temp=21.3)
    assert _number_calls(hass) == [(OPEN, 100.0), (CLOSE, 0.0)]


@pytest.mark.asyncio
async def test_opening_degree_alone_is_no_valve_control():
    """Without the closing degree the TRV's own controller still closes the valve: setpoint path."""
    hass = _hass({TRV: _trv(), OPEN: _number()})
    ctrl = _controller(hass, _valve_room(closing=False))

    await ctrl.async_apply(
        MODE_HEATING,
        TargetTemps(heat=21.0, cool=24.0),
        power_fraction=0.35,
        current_temp=20.6,
        heating_boost_target=30.0,
    )

    assert _number_calls(hass) == []
    assert len(_climate_calls(hass, "set_temperature")) == 1


@pytest.mark.asyncio
async def test_valve_trv_ignores_the_direct_setpoint_mode():
    room = _valve_room()
    room["devices"][0]["setpoint_mode"] = "direct"
    hass = _hass({TRV: _trv(), OPEN: _number(), CLOSE: _number()})
    ctrl = _controller(hass, room)

    await ctrl.async_apply(
        MODE_HEATING,
        TargetTemps(heat=21.0, cool=24.0),
        power_fraction=0.35,
        current_temp=20.6,
        heating_boost_target=30.0,
    )

    [setpoint] = [c["temperature"] for c in _climate_calls(hass, "set_temperature")]
    assert setpoint > 21.0  # proportional, not the direct target


@pytest.mark.asyncio
async def test_idle_hands_the_valve_back():
    hass = _hass({TRV: _trv(), OPEN: _number(35), CLOSE: _number(65)})
    ctrl = _controller(hass, _valve_room())

    await ctrl.async_apply(MODE_IDLE, TargetTemps(heat=21.0, cool=24.0), power_fraction=0.0, current_temp=21.3)

    assert _number_calls(hass) == [(OPEN, 100.0), (CLOSE, 100.0)]
    assert [c["hvac_mode"] for c in _climate_calls(hass, "set_hvac_mode")] == ["off"]


@pytest.mark.asyncio
async def test_cooling_hands_the_valve_back():
    hass = _hass({TRV: _trv(), OPEN: _number(35), CLOSE: _number(65)})
    ctrl = _controller(hass, _valve_room())

    await ctrl.async_apply(MODE_COOLING, TargetTemps(heat=21.0, cool=24.0), power_fraction=0.5, current_temp=25.0)

    assert _number_calls(hass) == [(OPEN, 100.0), (CLOSE, 100.0)]


@pytest.mark.asyncio
async def test_managed_mode_uses_the_setpoint_and_releases_the_valve():
    hass = _hass({TRV: _trv(), OPEN: _number(35), CLOSE: _number(65)})
    ctrl = _controller(hass, _valve_room(climate_mode="heat_only"), has_external_sensor=False)

    await ctrl.async_apply(MODE_HEATING, TargetTemps(heat=21.0, cool=None), power_fraction=1.0, current_temp=None)

    assert _number_calls(hass) == [(OPEN, 100.0), (CLOSE, 100.0)]
    assert [c["temperature"] for c in _climate_calls(hass, "set_temperature")] == [21.0]


@pytest.mark.asyncio
async def test_managed_auto_mode_releases_the_valve():
    hass = _hass({TRV: _trv(), OPEN: _number(35), CLOSE: _number(65)})
    ctrl = _controller(hass, _valve_room(), has_external_sensor=False)

    await ctrl.async_apply(MODE_HEATING, TargetTemps(heat=21.0, cool=24.0), power_fraction=1.0, current_temp=None)

    assert _number_calls(hass) == [(OPEN, 100.0), (CLOSE, 100.0)]


@pytest.mark.asyncio
async def test_compressor_forced_off_trv_is_idled_and_released():
    hass = _hass({TRV: _trv(), OPEN: _number(35), CLOSE: _number(65)})
    ctrl = _controller(hass, _valve_room())

    await ctrl.async_apply(
        MODE_HEATING,
        TargetTemps(heat=21.0, cool=24.0),
        power_fraction=0.5,
        current_temp=20.0,
        compressor_forced_off={TRV},
    )

    assert _number_calls(hass) == [(OPEN, 100.0), (CLOSE, 100.0)]


@pytest.mark.asyncio
async def test_compressor_forced_off_while_cooling_releases():
    hass = _hass({TRV: _trv(), OPEN: _number(35), CLOSE: _number(65)})
    ctrl = _controller(hass, _valve_room())

    await ctrl.async_apply(
        MODE_COOLING,
        TargetTemps(heat=21.0, cool=24.0),
        power_fraction=0.5,
        current_temp=25.0,
        compressor_forced_off={TRV},
    )

    assert _number_calls(hass) == [(OPEN, 100.0), (CLOSE, 100.0)]


def _plan(active: bool, pf: float = 0.4) -> HeatSourcePlan:
    return HeatSourcePlan(
        commands=[
            DeviceCommand(
                entity_id=TRV, role="primary", device_type="thermostat", active=active, power_fraction=pf, reason="t"
            )
        ],
        active_sources="primary" if active else "none",
        reason="test",
    )


@pytest.mark.asyncio
async def test_orchestrated_active_trv_drives_the_valve():
    hass = _hass({TRV: _trv(), OPEN: _number(), CLOSE: _number()})
    ctrl = _controller(hass, _valve_room())

    await ctrl.async_apply(
        MODE_HEATING, TargetTemps(heat=21.0, cool=24.0), current_temp=20.5, heat_source_plan=_plan(True, 0.4)
    )

    assert _number_calls(hass) == [(OPEN, 40.0), (CLOSE, 60.0)]
    assert len(_climate_calls(hass, "set_temperature")) == 1


@pytest.mark.asyncio
async def test_orchestrated_parked_trv_is_released():
    hass = _hass({TRV: _trv(), OPEN: _number(40), CLOSE: _number(60)})
    ctrl = _controller(hass, _valve_room())

    await ctrl.async_apply(
        MODE_HEATING, TargetTemps(heat=21.0, cool=24.0), current_temp=20.5, heat_source_plan=_plan(False)
    )

    assert _number_calls(hass) == [(OPEN, 100.0), (CLOSE, 100.0)]


@pytest.mark.asyncio
async def test_orchestrated_forced_off_trv_is_released():
    hass = _hass({TRV: _trv(), OPEN: _number(40), CLOSE: _number(60)})
    ctrl = _controller(hass, _valve_room())

    await ctrl.async_apply(
        MODE_HEATING,
        TargetTemps(heat=21.0, cool=24.0),
        current_temp=20.5,
        heat_source_plan=_plan(True),
        compressor_forced_off={TRV},
    )

    assert _number_calls(hass) == [(OPEN, 100.0), (CLOSE, 100.0)]


@pytest.mark.asyncio
async def test_trv_without_valve_entities_is_unchanged():
    hass = _hass({TRV: _trv()})
    ctrl = _controller(hass, make_room())

    await ctrl.async_apply(
        MODE_HEATING,
        TargetTemps(heat=21.0, cool=24.0),
        power_fraction=0.35,
        current_temp=20.6,
        heating_boost_target=30.0,
    )

    assert _number_calls(hass) == []
    assert len(_climate_calls(hass, "set_temperature")) == 1


@pytest.mark.asyncio
async def test_compressor_hold_runs_the_valve_at_the_minimum():
    hass = _hass({TRV: _trv(), OPEN: _number(60), CLOSE: _number(40)})
    ctrl = _controller(hass, _valve_room())

    await ctrl.async_apply(
        MODE_IDLE,
        TargetTemps(heat=21.0, cool=24.0),
        power_fraction=0.0,
        current_temp=21.3,
        compressor_forced_on={TRV},
    )

    assert _number_calls(hass) == [(OPEN, 15.0), (CLOSE, 85.0)]
    assert _climate_calls(hass, "set_temperature") == []


@pytest.mark.asyncio
async def test_compressor_hold_of_an_idle_opening_trv_pins_both_at_the_minimum():
    room = _valve_room()
    room["devices"][0]["valve_closing_mode"] = "idle_opening"
    hass = _hass({TRV: _trv(), OPEN: _number(60), CLOSE: _number(60)})
    ctrl = _controller(hass, room)

    await ctrl.async_apply(
        MODE_IDLE,
        TargetTemps(heat=21.0, cool=24.0),
        power_fraction=0.0,
        current_temp=21.3,
        compressor_forced_on={TRV},
    )

    assert _number_calls(hass) == [(OPEN, 15.0), (CLOSE, 15.0)]


@pytest.mark.asyncio
async def test_orchestrated_parked_trv_in_a_hold_runs_at_the_minimum():
    hass = _hass({TRV: _trv(), OPEN: _number(60), CLOSE: _number(40)})
    ctrl = _controller(hass, _valve_room())

    await ctrl.async_apply(
        MODE_HEATING,
        TargetTemps(heat=21.0, cool=24.0),
        current_temp=20.5,
        heat_source_plan=_plan(False),
        compressor_forced_on={TRV},
    )

    assert _number_calls(hass) == [(OPEN, 15.0), (CLOSE, 85.0)]


@pytest.mark.asyncio
async def test_hold_of_a_setpoint_trv_is_unchanged():
    hass = _hass({TRV: _trv()})
    ctrl = _controller(hass, make_room())

    await ctrl.async_apply(
        MODE_IDLE,
        TargetTemps(heat=21.0, cool=24.0),
        power_fraction=0.0,
        current_temp=21.3,
        compressor_forced_on={TRV},
    )

    assert _number_calls(hass) == []


@pytest.mark.asyncio
async def test_a_held_valve_is_released_even_if_its_state_lags():
    """Z2M reports the new degrees only with the device's echo: the state may still say 100."""
    hass = _hass({OPEN: _number(100), CLOSE: _number(100)})
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 30, 21.0, OPEN, CLOSE)

    await async_release_valve(hass, TRV, OPEN, CLOSE, area_id="a")

    assert _number_calls(hass) == [(OPEN, 100.0), (CLOSE, 100.0)]


@pytest.mark.asyncio
async def test_a_valve_not_held_is_checked_once_and_then_left_alone():
    """Degrees set by hand while RoomMind does not control the TRV stay."""
    states = {OPEN: _number(30), CLOSE: _number(70)}
    hass = _hass(states)
    await async_release_valve(hass, TRV, OPEN, CLOSE, area_id="a")
    assert _number_calls(hass) == [(OPEN, 100.0), (CLOSE, 100.0)]

    states[OPEN] = _number(60)
    hass.services.async_call.reset_mock()
    await async_release_valve(hass, TRV, OPEN, CLOSE, area_id="a")
    assert _number_calls(hass) == []


@pytest.mark.asyncio
async def test_hand_back_sets_the_room_target_on_the_trv():
    hass = _hass({OPEN: _number(30), CLOSE: _number(70)})
    hass.config.units.temperature_unit = "°C"
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 30, 21.0, OPEN, CLOSE)

    await async_release_valve(hass, TRV, OPEN, CLOSE, area_id="a", hand_back=True)

    assert [c["temperature"] for c in _climate_calls(hass, "set_temperature")] == [21.0]


@pytest.mark.asyncio
async def test_hand_back_without_a_held_valve_sends_no_setpoint():
    hass = _hass({OPEN: _number(30), CLOSE: _number(70)})

    await async_release_valve(hass, TRV, OPEN, CLOSE, area_id="a", hand_back=True)

    assert _climate_calls(hass, "set_temperature") == []


@pytest.mark.asyncio
async def test_hand_back_failure_is_logged(caplog):
    hass = _hass({OPEN: _number(30), CLOSE: _number(70)})
    hass.config.units.temperature_unit = "°C"
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 30, 21.0, OPEN, CLOSE)

    async def fail_climate(domain, service, data, **kwargs):
        if domain == "climate":
            raise RuntimeError("boom")

    hass.services.async_call.side_effect = fail_climate
    await async_release_valve(hass, TRV, OPEN, CLOSE, area_id="a", hand_back=True)

    assert "handing the setpoint back" in caplog.text


@pytest.mark.asyncio
async def test_after_unload_nothing_is_pinned_until_the_next_setup(caplog):
    hass = _hass({OPEN: _number(30), CLOSE: _number(70), "number.o": _number(30), "number.c": _number(70)})
    hass.config.units.temperature_unit = "°C"
    direct_valve._valve_sent["climate.orphan"] = direct_valve._Held(0.0, 30, 21.0, "number.o", "number.c")

    await direct_valve.async_release_all_valves(hass, {TRV: ValveEntities(OPEN, CLOSE)})
    assert ("number.o", 100.0) in _number_calls(hass) and (OPEN, 100.0) in _number_calls(hass)

    hass.services.async_call.reset_mock()
    await async_set_valve(hass, TRV, OPEN, CLOSE, 30, area_id="a")
    assert _number_calls(hass) == []

    direct_valve.clear_valve_cache()
    await async_set_valve(hass, TRV, OPEN, CLOSE, 40, area_id="a")
    assert (OPEN, 40.0) in _number_calls(hass)

    with patch.object(direct_valve, "async_release_valve", side_effect=RuntimeError("boom")):
        await direct_valve.async_release_all_valves(hass, {TRV: ValveEntities(OPEN, CLOSE)})
    assert "on unload failed" in caplog.text


@pytest.mark.asyncio
async def test_urgent_changes_skip_the_dwell():
    states = {OPEN: _number(), CLOSE: _number()}
    hass = _hass(states)
    with patch.object(direct_valve, "_now", return_value=1000.0):
        await async_set_valve(hass, TRV, OPEN, CLOSE, 80, area_id="a", target=21.0)
        hass.services.async_call.reset_mock()
        await async_set_valve(hass, TRV, OPEN, CLOSE, 15, area_id="a", target=21.0, urgent=True)
    assert _number_calls(hass) == [(OPEN, 15.0), (CLOSE, 85.0)]


@pytest.mark.asyncio
async def test_a_half_applied_position_after_the_idle_check_is_released():
    """Checked while idle, then one degree went out and the other failed: still released."""
    states = {OPEN: _number(100), CLOSE: _number(100)}
    hass = _hass(states)
    await async_release_valve(hass, TRV, OPEN, CLOSE, area_id="a")  # idle check at start

    states[CLOSE] = _number(state="unavailable")
    await async_set_valve(hass, TRV, OPEN, CLOSE, 30, area_id="a")
    states[OPEN], states[CLOSE] = _number(30), _number(100)
    hass.services.async_call.reset_mock()

    await async_release_valve(hass, TRV, OPEN, CLOSE, area_id="a")

    assert (OPEN, 100.0) in _number_calls(hass)


@pytest.mark.asyncio
async def test_the_held_target_follows_a_change_the_position_does_not_need():
    hass = _hass({OPEN: _number(), CLOSE: _number()})
    hass.config.units.temperature_unit = "°C"
    with patch.object(direct_valve, "_now", return_value=1000.0):
        await async_set_valve(hass, TRV, OPEN, CLOSE, 15, area_id="a", target=21.0)
        await async_set_valve(hass, TRV, OPEN, CLOSE, 15, area_id="a", target=17.0)
    hass.services.async_call.reset_mock()

    await async_release_valve(hass, TRV, OPEN, CLOSE, area_id="a", hand_back=True)

    assert [c["temperature"] for c in _climate_calls(hass, "set_temperature")] == [17.0]


# --- single valve position entity (#537) ------------------------------------------------

PI = "number.trv_pi_heating_demand"


def _single_room(**overrides):
    room = _valve_room(closing=False, **overrides)
    for d in room["devices"]:
        if d["type"] == "trv":
            d["valve_opening_entity"] = PI
            d["valve_closing_mode"] = "single"
    return room


@pytest.mark.asyncio
async def test_single_entity_gets_the_opening_only():
    hass = _hass({PI: _number(0)})

    await async_set_valve(hass, TRV, PI, "", 30.4, area_id="a")

    assert _number_calls(hass) == [(PI, 30.0)]
    assert direct_valve.held_opening(TRV) == 0.3


@pytest.mark.asyncio
async def test_single_entity_position_is_sent_again_before_the_trv_takes_over():
    """A Bosch BTH-RA moves the valve itself 15 minutes after a write: the position goes out again, unchanged."""
    states = {PI: _number(0)}
    hass = _hass(states)
    with patch.object(direct_valve, "_now", return_value=1000.0):
        await async_set_valve(hass, TRV, PI, "", 30, area_id="a", target=21.0)
    states[PI] = _number(30)
    hass.services.async_call.reset_mock()

    with patch.object(direct_valve, "_now", return_value=1000.0 + VALVE_SINGLE_RESEND_SECONDS - 1):
        await async_set_valve(hass, TRV, PI, "", 30, area_id="a", target=21.0)
    assert _number_calls(hass) == []

    with patch.object(direct_valve, "_now", return_value=1000.0 + VALVE_SINGLE_RESEND_SECONDS):
        await async_set_valve(hass, TRV, PI, "", 30, area_id="a", target=21.0)
    # Sent although the state still shows 30
    assert _number_calls(hass) == [(PI, 30.0)]

    hass.services.async_call.reset_mock()
    with patch.object(direct_valve, "_now", return_value=1000.0 + VALVE_SINGLE_RESEND_SECONDS + 30):
        await async_set_valve(hass, TRV, PI, "", 30, area_id="a", target=21.0)
    assert _number_calls(hass) == []


@pytest.mark.asyncio
async def test_single_entity_resend_keeps_the_position_within_the_deadband():
    """The resend holds the valve where it is: a demand 3 % off does not move the motor."""
    states = {PI: _number(0)}
    hass = _hass(states)
    with patch.object(direct_valve, "_now", return_value=1000.0):
        await async_set_valve(hass, TRV, PI, "", 30, area_id="a", target=21.0)
    states[PI] = _number(30)
    hass.services.async_call.reset_mock()

    with patch.object(direct_valve, "_now", return_value=1000.0 + VALVE_SINGLE_RESEND_SECONDS):
        await async_set_valve(hass, TRV, PI, "", 33, area_id="a", target=21.0)

    assert _number_calls(hass) == [(PI, 30.0)]
    assert direct_valve.held_opening(TRV) == 0.3


@pytest.mark.asyncio
async def test_two_entity_valve_is_not_sent_again():
    states = {OPEN: _number(), CLOSE: _number()}
    hass = _hass(states)
    with patch.object(direct_valve, "_now", return_value=1000.0):
        await async_set_valve(hass, TRV, OPEN, CLOSE, 30, area_id="a", target=21.0)
    states[OPEN], states[CLOSE] = _number(30), _number(70)
    hass.services.async_call.reset_mock()

    with patch.object(direct_valve, "_now", return_value=1000.0 + 10 * VALVE_SINGLE_RESEND_SECONDS):
        await async_set_valve(hass, TRV, OPEN, CLOSE, 30, area_id="a", target=21.0)

    assert _number_calls(hass) == []


@pytest.mark.asyncio
async def test_two_entity_valve_resends_a_position_that_never_arrived():
    states = {OPEN: _number(9), CLOSE: _number(91)}
    hass = _hass(states)
    with patch.object(direct_valve, "_now", return_value=1000.0):
        await async_set_valve(hass, TRV, OPEN, CLOSE, 100, area_id="a", target=21.0, urgent=True)
    hass.services.async_call.reset_mock()

    with patch.object(direct_valve, "_now", return_value=1000.0 + VALVE_DWELL_SECONDS - 1):
        await async_set_valve(hass, TRV, OPEN, CLOSE, 100, area_id="a", target=21.0)
    assert _number_calls(hass) == []

    with patch.object(direct_valve, "_now", return_value=1000.0 + VALVE_DWELL_SECONDS):
        await async_set_valve(hass, TRV, OPEN, CLOSE, 100, area_id="a", target=21.0)
    assert _number_calls(hass) == [(OPEN, 100.0), (CLOSE, 0.0)]


async def _set_at(hass, t, pct=100, **kwargs):
    with patch.object(direct_valve, "_now", return_value=t):
        await async_set_valve(hass, TRV, OPEN, CLOSE, pct, area_id="a", target=21.0, **kwargs)
    calls = _number_calls(hass)
    hass.services.async_call.reset_mock()
    return calls


@pytest.mark.asyncio
async def test_a_resend_only_writes_the_entity_that_differs():
    states = {OPEN: _number(9), CLOSE: _number(91)}
    hass = _hass(states)
    await _set_at(hass, 1000.0, urgent=True)
    states[OPEN] = _number(100)

    assert await _set_at(hass, 1000.0 + VALVE_DWELL_SECONDS) == [(CLOSE, 0.0)]


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["unavailable", "unknown"])
async def test_no_resend_while_the_degrees_have_no_state(state):
    states = {OPEN: _number(9), CLOSE: _number(91)}
    hass = _hass(states)
    await _set_at(hass, 1000.0, urgent=True)
    states[OPEN], states[CLOSE] = _number(state=state), _number(state=state)

    assert await _set_at(hass, 1000.0 + VALVE_DWELL_SECONDS) == []
    assert direct_valve.held_opening(TRV) == 1.0

    # Back with the old degrees: the position the TRV missed goes out
    states[OPEN], states[CLOSE] = _number(9), _number(91)
    assert await _set_at(hass, 1000.0 + VALVE_DWELL_SECONDS + 30) == [(OPEN, 100.0), (CLOSE, 0.0)]


@pytest.mark.asyncio
async def test_a_resend_within_the_deadband_keeps_the_held_position():
    hass = _hass({OPEN: _number(9), CLOSE: _number(91)})
    await _set_at(hass, 1000.0, urgent=True)

    assert await _set_at(hass, 1000.0 + VALVE_DWELL_SECONDS, pct=97) == [(OPEN, 100.0), (CLOSE, 0.0)]
    assert direct_valve.held_opening(TRV) == 1.0


@pytest.mark.asyncio
async def test_idle_opening_resends_both_positions_at_the_opening():
    states = {OPEN: _number(100), CLOSE: _number(0)}
    hass = _hass(states)
    await _set_at(hass, 1000.0, pct=30, idle_opening=True)

    assert await _set_at(hass, 1000.0 + VALVE_DWELL_SECONDS, pct=30, idle_opening=True) == [
        (OPEN, 30.0),
        (CLOSE, 30.0),
    ]
    states[OPEN], states[CLOSE] = _number(30), _number(30)
    assert await _set_at(hass, 1000.0 + 3 * VALVE_RESEND_MAX_SECONDS, pct=30, idle_opening=True) == []


@pytest.mark.asyncio
async def test_resends_of_a_position_that_keeps_failing_get_rarer():
    """A broken path gets a write every dwell at first, then every VALVE_RESEND_MAX_SECONDS, and never gives up."""
    hass = _hass({OPEN: _number(9), CLOSE: _number(91)})
    await _set_at(hass, 0.0, urgent=True)

    sent = [t for t in range(0, 6 * 3600, 30) if await _set_at(hass, float(t))]

    gaps = [b - a for a, b in zip([0, *sent], sent, strict=False)]
    assert gaps[:2] == [VALVE_DWELL_SECONDS, 2 * VALVE_DWELL_SECONDS]
    assert set(gaps[2:]) == {VALVE_RESEND_MAX_SECONDS}


@pytest.mark.asyncio
async def test_a_new_position_starts_the_resends_from_the_dwell_again():
    hass = _hass({OPEN: _number(9), CLOSE: _number(91)})
    await _set_at(hass, 0.0, urgent=True)
    t = 0.0
    for t in (VALVE_DWELL_SECONDS, 3 * VALVE_DWELL_SECONDS):
        assert await _set_at(hass, float(t))

    assert await _set_at(hass, t + VALVE_DWELL_SECONDS, pct=50) == [(OPEN, 50.0), (CLOSE, 50.0)]
    assert await _set_at(hass, t + 2 * VALVE_DWELL_SECONDS, pct=50) == [(OPEN, 50.0), (CLOSE, 50.0)]


@pytest.mark.asyncio
async def test_a_degree_the_entity_shows_rounded_counts_as_arrived():
    """An entity on 0-99 in 0.01 steps gets 8.91 for 9 %; the TRV reports whole degrees back."""
    states = {OPEN: _number(100, hi=99, step=0.01), CLOSE: _number(100, hi=99, step=0.01)}
    hass = _hass(states)
    assert await _set_at(hass, 1000.0, pct=9) == [(OPEN, 8.91), (CLOSE, 90.09)]
    states[OPEN], states[CLOSE] = _number(9, hi=99, step=0.01), _number(90, hi=99, step=0.01)

    assert await _set_at(hass, 1000.0 + VALVE_DWELL_SECONDS, pct=9) == []


@pytest.mark.asyncio
async def test_no_resend_while_one_degree_has_no_state():
    """Half a resend would drop the held position and retry the other entity every cycle."""
    states = {OPEN: _number(9), CLOSE: _number(91)}
    hass = _hass(states)
    await _set_at(hass, 1000.0, urgent=True)
    states[OPEN] = _number(state="unavailable")

    assert await _set_at(hass, 1000.0 + VALVE_DWELL_SECONDS) == []
    assert direct_valve.held_opening(TRV) == 1.0


@pytest.mark.asyncio
async def test_a_failing_resend_warns_once(caplog):
    hass = _hass({OPEN: _number(9), CLOSE: _number(91)})
    await _set_at(hass, 0.0, urgent=True)

    with caplog.at_level("DEBUG", logger=direct_valve.__name__):
        for t in (VALVE_DWELL_SECONDS, 3 * VALVE_DWELL_SECONDS):
            assert await _set_at(hass, float(t))

    levels = [r.levelname for r in caplog.records if "sending it again" in r.getMessage()]
    assert levels == ["WARNING", "DEBUG"]


async def _release_at(hass, t, **kwargs):
    with patch.object(direct_valve, "_now", return_value=t):
        await async_release_valve(hass, TRV, OPEN, CLOSE, area_id="a", **kwargs)
    calls = _number_calls(hass)
    hass.services.async_call.reset_mock()
    return calls


@pytest.mark.asyncio
async def test_a_release_the_trv_never_got_is_sent_again():
    states = {OPEN: _number(30), CLOSE: _number(70)}
    hass = _hass(states)
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 30, 21.0, OPEN, CLOSE)
    assert await _release_at(hass, 1000.0) == [(OPEN, 100.0), (CLOSE, 100.0)]

    assert await _release_at(hass, 1000.0 + VALVE_DWELL_SECONDS - 1) == []
    assert await _release_at(hass, 1000.0 + VALVE_DWELL_SECONDS) == [(OPEN, 100.0), (CLOSE, 100.0)]
    assert await _release_at(hass, 1000.0 + 2 * VALVE_DWELL_SECONDS) == []
    assert await _release_at(hass, 1000.0 + 3 * VALVE_DWELL_SECONDS) == [(OPEN, 100.0), (CLOSE, 100.0)]

    states[OPEN], states[CLOSE] = _number(100), _number(100)
    assert await _release_at(hass, 1000.0 + 10 * VALVE_DWELL_SECONDS) == []
    assert TRV not in direct_valve._releasing


@pytest.mark.asyncio
async def test_a_lost_release_after_a_lost_position_is_sent_again():
    """The degrees still show the position before the lost one: the release has to go out again too."""
    states = {OPEN: _number(19), CLOSE: _number(81)}
    hass = _hass(states)
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 9, 21.0, OPEN, CLOSE)
    await _release_at(hass, 1000.0)

    assert await _release_at(hass, 1000.0 + VALVE_DWELL_SECONDS) == [(OPEN, 100.0), (CLOSE, 100.0)]


@pytest.mark.asyncio
async def test_a_lost_release_is_sent_again_when_the_position_shows_up_late():
    """The release went out before the state showed the position; then the position arrives, the release not."""
    states = {OPEN: _number(100), CLOSE: _number(100)}
    hass = _hass(states)
    await _set_at(hass, 1000.0, pct=30, urgent=True)
    await _release_at(hass, 1010.0)
    states[OPEN], states[CLOSE] = _number(30), _number(70)

    assert await _release_at(hass, 1040.0) == []
    assert await _release_at(hass, 1010.0 + VALVE_DWELL_SECONDS) == [(OPEN, 100.0), (CLOSE, 100.0)]


@pytest.mark.asyncio
async def test_a_lost_idle_opening_release_goes_out_in_its_mode():
    hass = _hass({OPEN: _number(30), CLOSE: _number(30)})
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 30, None, OPEN, CLOSE, True)
    assert await _release_at(hass, 1000.0, idle_opening=True) == [(OPEN, 100.0), (CLOSE, 0.0)]

    assert await _release_at(hass, 1000.0 + VALVE_DWELL_SECONDS, idle_opening=True) == [(OPEN, 100.0), (CLOSE, 0.0)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("idle_opening", "held", "half_released", "resent"),
    [(False, (30, 70), (100, 70), [(CLOSE, 100.0)]), (True, (30, 30), (100, 30), [(CLOSE, 0.0)])],
)
async def test_only_the_degree_that_missed_the_release_gets_it_again(idle_opening, held, half_released, resent):
    states = {OPEN: _number(held[0]), CLOSE: _number(held[1])}
    hass = _hass(states)
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 30, 21.0, OPEN, CLOSE, idle_opening)
    await _release_at(hass, 1000.0, idle_opening=idle_opening)
    states[OPEN], states[CLOSE] = _number(half_released[0]), _number(half_released[1])

    assert await _release_at(hass, 1000.0 + VALVE_DWELL_SECONDS, idle_opening=idle_opening) == resent

    states[CLOSE] = _number(resent[0][1])
    assert await _release_at(hass, 1000.0 + 10 * VALVE_DWELL_SECONDS, idle_opening=idle_opening) == []
    assert TRV not in direct_valve._releasing


@pytest.mark.asyncio
async def test_a_degree_held_at_its_release_value_does_not_keep_the_release_going():
    """Held fully open: the opening degree is 100 before and after the release."""
    states = {OPEN: _number(100), CLOSE: _number(0)}
    hass = _hass(states)
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 100, 21.0, OPEN, CLOSE)
    await _release_at(hass, 1000.0)

    assert await _release_at(hass, 1000.0 + VALVE_DWELL_SECONDS) == [(CLOSE, 100.0)]
    states[CLOSE] = _number(100)
    assert await _release_at(hass, 1000.0 + 10 * VALVE_DWELL_SECONDS) == []
    assert TRV not in direct_valve._releasing


@pytest.mark.asyncio
async def test_a_failing_release_resend_waits_like_a_lost_one():
    states = {OPEN: _number(30), CLOSE: _number(70)}
    hass = _hass(states)
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 30, 21.0, OPEN, CLOSE)
    await _release_at(hass, 1000.0)
    hass.services.async_call.side_effect = RuntimeError("delivery failed")

    with patch.object(direct_valve, "_now", return_value=1000.0 + VALVE_DWELL_SECONDS):
        await async_release_valve(hass, TRV, OPEN, CLOSE, area_id="a")
    hass.services.async_call.reset_mock()
    hass.services.async_call.side_effect = None

    assert await _release_at(hass, 1000.0 + VALVE_DWELL_SECONDS + 30) == []
    assert await _release_at(hass, 1000.0 + 3 * VALVE_DWELL_SECONDS) == [(OPEN, 100.0), (CLOSE, 100.0)]


@pytest.mark.asyncio
async def test_a_release_that_reads_like_the_held_position_ends():
    """On a 0-10 scale 97 % and 100 % both show as 10: nothing tells them apart, nothing goes out."""
    states = {OPEN: _number(10, hi=10), CLOSE: _number(0, hi=10)}
    hass = _hass(states)
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 97, 21.0, OPEN, CLOSE)
    assert await _release_at(hass, 1000.0) == [(OPEN, 10.0), (CLOSE, 10.0)]
    states[CLOSE] = _number(10, hi=10)

    assert await _release_at(hass, 1000.0 + VALVE_DWELL_SECONDS) == []
    assert TRV not in direct_valve._releasing


@pytest.mark.asyncio
async def test_a_resend_leaves_a_degree_alone_that_shows_the_position_rounded():
    states = {OPEN: _number(100, hi=99, step=0.01), CLOSE: _number(100, hi=99, step=0.01)}
    hass = _hass(states)
    await _set_at(hass, 1000.0, pct=9)
    states[OPEN] = _number(9, hi=99, step=0.01)

    assert await _set_at(hass, 1000.0 + VALVE_DWELL_SECONDS, pct=9) == [(CLOSE, 90.09)]


@pytest.mark.asyncio
async def test_degrees_set_by_hand_after_a_release_stay():
    states = {OPEN: _number(30), CLOSE: _number(70)}
    hass = _hass(states)
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 30, 21.0, OPEN, CLOSE)
    await _release_at(hass, 1000.0)
    states[OPEN], states[CLOSE] = _number(50), _number(80)

    assert await _release_at(hass, 1000.0 + VALVE_DWELL_SECONDS) == []
    assert TRV not in direct_valve._releasing


@pytest.mark.asyncio
async def test_a_new_position_ends_the_release_resend():
    states = {OPEN: _number(30), CLOSE: _number(70)}
    hass = _hass(states)
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 30, 21.0, OPEN, CLOSE)
    await _release_at(hass, 1000.0)
    await _set_at(hass, 1030.0, pct=30)

    assert TRV not in direct_valve._releasing


@pytest.mark.asyncio
async def test_a_release_record_for_other_entities_is_dropped():
    hass = _hass({OPEN: _number(30), CLOSE: _number(70), "number.other": _number(30)})
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 30, 21.0, OPEN, CLOSE)
    await _release_at(hass, 1000.0)

    with patch.object(direct_valve, "_now", return_value=1000.0 + VALVE_DWELL_SECONDS):
        await async_release_valve(hass, TRV, "number.other", CLOSE, area_id="a")
    assert TRV not in direct_valve._releasing


@pytest.mark.asyncio
async def test_no_release_resend_while_the_degrees_have_no_state():
    states = {OPEN: _number(30), CLOSE: _number(70)}
    hass = _hass(states)
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 30, 21.0, OPEN, CLOSE)
    await _release_at(hass, 1000.0)
    states[OPEN] = _number(state="unavailable")

    assert await _release_at(hass, 1000.0 + VALVE_DWELL_SECONDS) == []
    assert TRV in direct_valve._releasing


@pytest.mark.asyncio
async def test_single_entity_release_closes_the_valve():
    """100 % is no device default here, it is a fully open valve."""
    hass = _hass({PI: _number(30)})
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 30, None, PI, "")

    await async_release_valve(hass, TRV, PI, "", area_id="a")

    assert _number_calls(hass) == [(PI, 0.0)]
    assert direct_valve.held_opening(TRV) is None


@pytest.mark.asyncio
async def test_single_entity_left_open_before_a_restart_is_closed_once():
    """A written position survives a restart and the TRV being off: the first release closes it."""
    states = {PI: _number(30)}
    hass = _hass(states)

    await async_release_valve(hass, TRV, PI, "", area_id="a")
    assert _number_calls(hass) == [(PI, 0.0)]

    # Checked once: what the TRV does with its valve afterwards is its own
    states[PI] = _number(45)
    hass.services.async_call.reset_mock()
    await async_release_valve(hass, TRV, PI, "", area_id="a")
    assert _number_calls(hass) == []


@pytest.mark.asyncio
async def test_single_entity_found_closed_after_a_start_is_not_written():
    hass = _hass({PI: _number(0)})

    await async_release_valve(hass, TRV, PI, "", area_id="a")

    assert _number_calls(hass) == []


@pytest.mark.asyncio
async def test_single_entity_check_after_a_start_waits_for_the_entity():
    states = {PI: _number(state="unavailable")}
    hass = _hass(states)

    await async_release_valve(hass, TRV, PI, "", area_id="a")
    assert _number_calls(hass) == []

    states[PI] = _number(30)
    await async_release_valve(hass, TRV, PI, "", area_id="a")
    assert _number_calls(hass) == [(PI, 0.0)]


@pytest.mark.asyncio
async def test_single_entity_hand_back_sets_the_room_target():
    hass = _hass({PI: _number(30), TRV: _trv()})
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 30, 21.0, PI, "")

    await async_release_valve(hass, TRV, PI, "", area_id="a", hand_back=True)

    assert _number_calls(hass) == [(PI, 0.0)]
    assert [c["temperature"] for c in _climate_calls(hass, "set_temperature")] == [21.0]


@pytest.mark.asyncio
async def test_single_entity_trv_heats_through_the_valve():
    hass = _hass({TRV: _trv("off"), PI: _number(0)})
    ctrl = _controller(hass, _single_room())

    await ctrl.async_apply(
        MODE_HEATING,
        TargetTemps(heat=21.0, cool=24.0),
        power_fraction=0.35,
        current_temp=20.6,
        heating_boost_target=30.0,
    )

    assert _number_calls(hass) == [(PI, 35.0)]
    assert [c["hvac_mode"] for c in _climate_calls(hass, "set_hvac_mode")] == ["heat"]


@pytest.mark.asyncio
async def test_single_entity_trv_idle_closes_the_valve():
    hass = _hass({TRV: _trv(), PI: _number(35)})
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 35, 21.0, PI, "")
    ctrl = _controller(hass, _single_room())

    await ctrl.async_apply(MODE_IDLE, TargetTemps(heat=21.0, cool=24.0), power_fraction=0.0, current_temp=21.3)

    assert _number_calls(hass) == [(PI, 0.0)]
    assert [c["hvac_mode"] for c in _climate_calls(hass, "set_hvac_mode")] == ["off"]


def test_single_mode_needs_the_opening_entity_only():
    trv = {"entity_id": TRV, "type": "trv", "valve_opening_entity": PI, "valve_closing_mode": "single"}

    assert get_valve_entities([trv]) == {TRV: ValveEntities(PI, "")}
    # A second entity left over from another mode is ignored
    assert get_valve_entities([{**trv, "valve_closing_entity": CLOSE}]) == {TRV: ValveEntities(PI, "")}
    assert get_valve_entities([{**trv, "valve_closing_mode": "closing_degree"}]) == {}
    assert get_valve_entities([{**trv, "type": "ac"}]) == {}


@pytest.mark.asyncio
async def test_single_entity_is_written_even_if_the_state_shows_the_value():
    """After a restart the state may be the TRV's own position: only a write starts the hold."""
    hass = _hass({PI: _number(30)})

    await async_set_valve(hass, TRV, PI, "", 30, area_id="a")

    assert _number_calls(hass) == [(PI, 30.0)]
    assert direct_valve.held_opening(TRV) == 0.3


@pytest.mark.asyncio
async def test_single_entity_is_sent_again_after_a_failed_write():
    """A failed write drops the hold; the next cycle writes although the state shows the value."""
    states = {PI: _number(0)}
    hass = _hass(states)
    with patch.object(direct_valve, "_now", return_value=1000.0):
        await async_set_valve(hass, TRV, PI, "", 30, area_id="a", target=21.0)
    states[PI] = _number(state="unavailable")
    with patch.object(direct_valve, "_now", return_value=1000.0 + VALVE_SINGLE_RESEND_SECONDS):
        await async_set_valve(hass, TRV, PI, "", 30, area_id="a", target=21.0)
    assert direct_valve.held_opening(TRV) is None
    states[PI] = _number(30)
    hass.services.async_call.reset_mock()

    with patch.object(direct_valve, "_now", return_value=1000.0 + VALVE_SINGLE_RESEND_SECONDS + 30):
        await async_set_valve(hass, TRV, PI, "", 30, area_id="a", target=21.0)

    assert _number_calls(hass) == [(PI, 30.0)]


@pytest.mark.asyncio
async def test_single_entity_is_closed_after_a_failed_write():
    """The hold is forgotten after a failed write, the valve still sits where it was put."""
    states = {PI: _number(0)}
    hass = _hass(states)
    await async_set_valve(hass, TRV, PI, "", 30, area_id="a", target=21.0)
    states[PI] = _number(state="unavailable")
    await async_set_valve(hass, TRV, PI, "", 60, area_id="a", target=22.0)
    assert direct_valve.held_opening(TRV) is None
    states[PI] = _number(30)
    hass.services.async_call.reset_mock()

    await async_release_valve(hass, TRV, PI, "", area_id="a")
    assert _number_calls(hass) == [(PI, 0.0)]

    # Released once: the valve is the TRV's own again
    states[PI] = _number(45)
    hass.services.async_call.reset_mock()
    await async_release_valve(hass, TRV, PI, "", area_id="a")
    assert _number_calls(hass) == []


@pytest.mark.asyncio
async def test_single_entity_release_is_retried_while_the_entity_is_unavailable():
    states = {PI: _number(state="unavailable")}
    hass = _hass(states)
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 30, None, PI, "")

    await async_release_valve(hass, TRV, PI, "", area_id="a")
    assert direct_valve.held_opening(TRV) == 0.3

    states[PI] = _number(30)
    await async_release_valve(hass, TRV, PI, "", area_id="a")
    assert _number_calls(hass) == [(PI, 0.0)]
    assert direct_valve.held_opening(TRV) is None


@pytest.mark.asyncio
async def test_single_entity_orphan_is_closed():
    hass = _hass({PI: _number(30)})
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 30, 21.0, PI, "")

    await direct_valve.async_release_orphaned_valves(hass, {})

    assert _number_calls(hass) == [(PI, 0.0)]
    assert direct_valve.held_opening(TRV) is None


@pytest.mark.asyncio
async def test_unload_closes_a_held_single_entity_and_leaves_checked_ones_alone():
    hass = _hass({PI: _number(30), "number.other_pi": _number(45)})
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 30, None, PI, "")
    direct_valve._checked["climate.other"] = False  # checked after the start, the TRV's own since

    await direct_valve.async_release_all_valves(
        hass, {TRV: ValveEntities(PI, ""), "climate.other": ValveEntities("number.other_pi", "")}
    )

    assert _number_calls(hass) == [(PI, 0.0)]


@pytest.mark.asyncio
async def test_unload_releases_a_held_pair_through_its_own_entities():
    """Config already says single on the same opening entity: the pair that was written goes back."""
    hass = _hass({OPEN: _number(30), CLOSE: _number(70)})
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 30, None, OPEN, CLOSE)

    await direct_valve.async_release_all_valves(hass, {TRV: ValveEntities(OPEN, "")})

    assert _number_calls(hass) == [(OPEN, 100.0), (CLOSE, 100.0)]


@pytest.mark.asyncio
async def test_single_entity_trv_in_managed_mode_is_checked_once():
    """Without the room sensor the TRV regulates by itself; only the check after a start writes."""
    states = {TRV: _trv(), PI: _number(45)}
    hass = _hass(states)
    ctrl = _controller(hass, _single_room(), has_external_sensor=False)

    await ctrl.async_apply(MODE_HEATING, TargetTemps(heat=21.0, cool=24.0), power_fraction=1.0, current_temp=20.0)
    assert _number_calls(hass) == [(PI, 0.0)]

    states[PI] = _number(45)
    hass.services.async_call.reset_mock()
    await ctrl.async_apply(MODE_HEATING, TargetTemps(heat=21.0, cool=24.0), power_fraction=1.0, current_temp=20.0)
    assert _number_calls(hass) == []


def test_single_valve_trv_ignores_the_direct_setpoint_mode():
    trv = {"entity_id": TRV, "type": "trv", "setpoint_mode": "direct"}
    single = {**trv, "valve_opening_entity": PI, "valve_closing_mode": "single"}

    assert get_direct_setpoint_eids([trv]) == {TRV}
    assert get_direct_setpoint_eids([single]) == set()
    assert has_direct_valve(single)
    assert not has_direct_valve(trv)
    assert not has_direct_valve({**single, "valve_opening_entity": ""})


# --- TRV that takes a valve position only while switched off (#537) -----------------------

VP = "number.trv_valve_position"


def _off_room(**overrides):
    room = _valve_room(closing=False, **overrides)
    for d in room["devices"]:
        if d["type"] == "trv":
            d["valve_opening_entity"] = VP
            d["valve_closing_mode"] = "single"
            d["valve_thermostat_off"] = True
    return room


def _hvac_modes(hass):
    return [c["hvac_mode"] for c in _climate_calls(hass, "set_hvac_mode")]


@pytest.mark.asyncio
async def test_valve_only_trv_is_switched_off_before_the_valve_is_written():
    """In heat the TRV refuses the position: off first, then the valve, and no setpoint."""
    hass = _hass({TRV: _trv("heat"), VP: _number(0)})
    ctrl = _controller(hass, _off_room())

    await ctrl.async_apply(
        MODE_HEATING,
        TargetTemps(heat=21.0, cool=24.0),
        power_fraction=0.35,
        current_temp=20.6,
        heating_boost_target=30.0,
    )

    calls = [(c[0][0], c[0][1]) for c in hass.services.async_call.call_args_list]
    assert calls.index(("climate", "set_hvac_mode")) < calls.index(("number", "set_value"))
    assert _hvac_modes(hass) == ["off"]
    assert _number_calls(hass) == [(VP, 35.0)]
    # Switching off lowers the setpoint to the minimum first; no heating setpoint follows
    assert [c["temperature"] for c in _climate_calls(hass, "set_temperature")] == [5.0]
    assert direct_valve._valve_sent[TRV].thermostat_off


@pytest.mark.asyncio
async def test_valve_only_trv_that_is_off_gets_the_valve_only():
    hass = _hass({TRV: _trv("off"), VP: _number(0)})
    ctrl = _controller(hass, _off_room())

    await ctrl.async_apply(
        MODE_HEATING,
        TargetTemps(heat=21.0, cool=24.0),
        power_fraction=0.35,
        current_temp=20.6,
        heating_boost_target=30.0,
    )

    assert "heat" not in _hvac_modes(hass)
    assert _number_calls(hass) == [(VP, 35.0)]
    assert _climate_calls(hass, "set_temperature") == []


@pytest.mark.asyncio
async def test_valve_only_trv_idle_closes_the_valve_and_stays_off():
    hass = _hass({TRV: _trv("off"), VP: _number(35)})
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 35, 21.0, VP, "", False, True)
    ctrl = _controller(hass, _off_room())

    await ctrl.async_apply(MODE_IDLE, TargetTemps(heat=21.0, cool=24.0), power_fraction=0.0, current_temp=21.3)

    assert _number_calls(hass) == [(VP, 0.0)]
    assert "heat" not in _hvac_modes(hass)
    assert _climate_calls(hass, "set_temperature") == []


@pytest.mark.asyncio
async def test_valve_only_trv_ignores_a_low_setpoint_idle_action():
    """A low setpoint would switch the TRV to heat, where it refuses the closing position."""
    room = _off_room()
    room["devices"][0]["idle_action"] = "low"
    hass = _hass({TRV: _trv("heat"), VP: _number(35)})
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 35, 21.0, VP, "", False, True)
    ctrl = _controller(hass, room)

    await ctrl.async_apply(MODE_IDLE, TargetTemps(heat=21.0, cool=24.0), power_fraction=0.0, current_temp=21.3)

    assert _hvac_modes(hass) == ["off"]
    assert [c["temperature"] for c in _climate_calls(hass, "set_temperature")] == [5.0]
    assert _number_calls(hass) == [(VP, 0.0)]


@pytest.mark.asyncio
async def test_valve_only_trv_in_managed_mode_is_a_normal_thermostat():
    """Without the room sensor RoomMind does not hold the valve: the TRV heats by its setpoint."""
    hass = _hass({TRV: _trv("off"), VP: _number(0)})
    ctrl = _controller(hass, _off_room(), has_external_sensor=False)

    await ctrl.async_apply(MODE_HEATING, TargetTemps(heat=21.0, cool=24.0), power_fraction=1.0, current_temp=20.0)

    assert _hvac_modes(hass) == ["heat"]
    assert len(_climate_calls(hass, "set_temperature")) == 1
    assert _number_calls(hass) == []


@pytest.mark.asyncio
async def test_trv_without_the_option_still_heats_in_heat():
    hass = _hass({TRV: _trv("off"), PI: _number(0)})
    ctrl = _controller(hass, _single_room())

    await ctrl.async_apply(
        MODE_HEATING,
        TargetTemps(heat=21.0, cool=24.0),
        power_fraction=0.35,
        current_temp=20.6,
        heating_boost_target=30.0,
    )

    assert _hvac_modes(hass) == ["heat"]
    assert len(_climate_calls(hass, "set_temperature")) == 1
    assert not direct_valve._valve_sent[TRV].thermostat_off


@pytest.mark.asyncio
async def test_hand_back_switches_a_valve_only_trv_on_again():
    """Off, the TRV would not heat at all once RoomMind lets go."""
    hass = _hass({VP: _number(30), TRV: _trv("off")})
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 30, 21.0, VP, "", False, True)

    await async_release_valve(hass, TRV, VP, "", area_id="a", hand_back=True)

    assert _number_calls(hass) == [(VP, 0.0)]
    assert _climate_calls(hass, "set_temperature") == [{"entity_id": TRV, "temperature": 21.0, "hvac_mode": "heat"}]


@pytest.mark.asyncio
async def test_release_without_hand_back_leaves_a_valve_only_trv_off():
    hass = _hass({VP: _number(30), TRV: _trv("off")})
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 30, 21.0, VP, "", False, True)

    await async_release_valve(hass, TRV, VP, "", area_id="a")

    assert _number_calls(hass) == [(VP, 0.0)]
    assert _climate_calls(hass, "set_temperature") == []


@pytest.mark.asyncio
async def test_compressor_hold_of_a_valve_only_trv_keeps_it_off():
    hass = _hass({TRV: _trv("off"), VP: _number(40)})
    ctrl = _controller(hass, _off_room())
    ctrl._compressor_forced_on = {TRV}

    assert await ctrl._async_hold_valve(TRV, TargetTemps(heat=21.0, cool=24.0))

    assert direct_valve._valve_sent[TRV].thermostat_off
    assert _climate_calls(hass, "set_hvac_mode") == []


@pytest.mark.asyncio
async def test_orchestrated_valve_only_trv_is_switched_off_and_gets_the_valve_only():
    hass = _hass({TRV: _trv("heat"), VP: _number(0)})
    ctrl = _controller(hass, _off_room())

    await ctrl.async_apply(
        MODE_HEATING, TargetTemps(heat=21.0, cool=24.0), current_temp=20.5, heat_source_plan=_plan(True, 0.4)
    )

    calls = [(c[0][0], c[0][1]) for c in hass.services.async_call.call_args_list]
    assert calls.index(("climate", "set_hvac_mode")) < calls.index(("number", "set_value"))
    assert _hvac_modes(hass) == ["off"]
    assert _number_calls(hass) == [(VP, 40.0)]
    # Only the minimum that goes out before the off, no heating setpoint
    assert [c["temperature"] for c in _climate_calls(hass, "set_temperature")] == [5.0]
    assert direct_valve._valve_sent[TRV].thermostat_off


@pytest.mark.asyncio
async def test_orchestrated_parked_valve_only_trv_closes_the_valve_and_stays_off():
    hass = _hass({TRV: _trv("off"), VP: _number(40)})
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 40, 21.0, VP, "", False, True)
    ctrl = _controller(hass, _off_room())

    await ctrl.async_apply(
        MODE_HEATING, TargetTemps(heat=21.0, cool=24.0), current_temp=20.5, heat_source_plan=_plan(False)
    )

    assert _number_calls(hass) == [(VP, 0.0)]
    assert "heat" not in _hvac_modes(hass)
    assert _climate_calls(hass, "set_temperature") == []
    assert TRV not in direct_valve._valve_sent


@pytest.mark.asyncio
async def test_orchestrated_parked_valve_only_trv_in_a_hold_stays_off_at_the_minimum():
    hass = _hass({TRV: _trv("off"), VP: _number(40)})
    ctrl = _controller(hass, _off_room())

    await ctrl.async_apply(
        MODE_HEATING,
        TargetTemps(heat=21.0, cool=24.0),
        current_temp=20.5,
        heat_source_plan=_plan(False),
        compressor_forced_on={TRV},
    )

    assert _number_calls(hass) == [(VP, 15.0)]
    assert _climate_calls(hass, "set_hvac_mode") == []
    assert direct_valve._valve_sent[TRV].thermostat_off


@pytest.mark.asyncio
async def test_orchestrated_forced_off_valve_only_trv_closes_the_valve():
    hass = _hass({TRV: _trv("off"), VP: _number(40)})
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 40, 21.0, VP, "", False, True)
    ctrl = _controller(hass, _off_room())

    await ctrl.async_apply(
        MODE_HEATING,
        TargetTemps(heat=21.0, cool=24.0),
        current_temp=20.5,
        heat_source_plan=_plan(True),
        compressor_forced_off={TRV},
    )

    assert _number_calls(hass) == [(VP, 0.0)]
    assert "heat" not in _hvac_modes(hass)


@pytest.mark.asyncio
async def test_valve_protection_ends_a_valve_only_trv_in_off():
    """The cycle heats through the TRV's own control; afterwards it is kept off again, not left in heat."""
    from custom_components.roommind.managers.valve_manager import ValveManager

    room = _off_room()
    room["devices"][0]["idle_action"] = "low"
    hass = _hass({TRV: _trv("heat"), VP: _number(100)})
    vm = ValveManager(hass)
    vm._cycling[TRV] = 0.0

    await vm.async_finish_cycles({TRV: room["devices"]})

    assert _hvac_modes(hass) == ["off"]
    assert _number_calls(hass) == []
    assert TRV not in vm.cycling_eids


def test_valve_keeps_thermostat_off_needs_a_valve():
    trv = {"entity_id": TRV, "type": "trv", "valve_thermostat_off": True}
    single = {**trv, "valve_opening_entity": VP, "valve_closing_mode": "single"}
    pair = {**trv, "valve_opening_entity": OPEN, "valve_closing_entity": CLOSE}

    assert not valve_keeps_thermostat_off(trv)
    assert valve_keeps_thermostat_off(single)
    assert valve_keeps_thermostat_off(pair)
    assert not valve_keeps_thermostat_off({**single, "valve_thermostat_off": False})
    assert get_valve_off_eids([trv, {**single, "entity_id": "climate.b"}]) == {"climate.b"}


def test_valve_only_trv_always_idles_off():
    single = {
        "entity_id": TRV,
        "type": "trv",
        "valve_opening_entity": VP,
        "valve_closing_mode": "single",
        "idle_action": "low",
    }

    assert get_idle_action([single], TRV)[0] == "low"
    assert get_idle_action([{**single, "valve_thermostat_off": True}], TRV)[0] == "off"


@pytest.mark.asyncio
async def test_switching_the_option_on_while_held_reaches_the_hand_back():
    """The position stays within the deadband, the hand-back must still switch the TRV on."""
    hass = _hass({VP: _number(0), TRV: _trv("off")})
    await async_set_valve(hass, TRV, VP, "", 30, area_id="a", target=21.0)
    hass.services.async_call.reset_mock()

    await async_set_valve(hass, TRV, VP, "", 31, area_id="a", target=21.0, thermostat_off=True)
    assert _number_calls(hass) == []
    assert direct_valve._valve_sent[TRV].thermostat_off
    assert direct_valve._valve_sent[TRV].target == 21.0


async def _sweep_at(hass, t, configured=None):
    with patch.object(direct_valve, "_now", return_value=t):
        await async_release_orphaned_valves(hass, configured or {})
    calls = _number_calls(hass)
    hass.services.async_call.reset_mock()
    return calls


@pytest.mark.asyncio
async def test_a_release_sent_once_is_sent_again_by_the_next_cycles():
    """Room deleted while the valve was held: nobody releases it every cycle, the cycle check does (#640)."""
    states = {OPEN: _number(30), CLOSE: _number(70)}
    hass = _hass(states)
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 30, 21.0, OPEN, CLOSE)
    assert await _release_at(hass, 1000.0, once=True) == [(OPEN, 100.0), (CLOSE, 100.0)]

    assert await _sweep_at(hass, 1000.0 + VALVE_DWELL_SECONDS - 1) == []
    assert await _sweep_at(hass, 1000.0 + VALVE_DWELL_SECONDS) == [(OPEN, 100.0), (CLOSE, 100.0)]
    states[OPEN], states[CLOSE] = _number(100), _number(100)
    assert await _sweep_at(hass, 1000.0 + 10 * VALVE_DWELL_SECONDS) == []
    assert TRV not in direct_valve._releasing


@pytest.mark.asyncio
async def test_a_release_of_an_unconfigured_valve_ends_after_a_few_sends():
    """Degrees that never show a written value get no release every 30 min for good once no room has them."""
    hass = _hass({OPEN: _number(30), CLOSE: _number(70)})
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 30, 21.0, OPEN, CLOSE)
    await _release_at(hass, 0.0, once=True)

    sent = [t for t in range(0, 12 * 3600, 30) if await _sweep_at(hass, float(t))]

    assert len(sent) == VALVE_RELEASE_UNCONFIGURED_RESENDS
    assert TRV not in direct_valve._releasing


@pytest.mark.asyncio
async def test_a_configured_valve_keeps_getting_its_lost_release():
    """A resting room still has the valve: its release goes out again like one the room sends every cycle."""
    hass = _hass({OPEN: _number(30), CLOSE: _number(70)})
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 30, 21.0, OPEN, CLOSE)
    await _release_at(hass, 0.0, once=True)
    configured = {TRV: ValveEntities(OPEN, CLOSE, False)}

    sent = [t for t in range(0, 12 * 3600, 30) if await _sweep_at(hass, float(t), configured)]

    assert len(sent) > VALVE_RELEASE_UNCONFIGURED_RESENDS


@pytest.mark.asyncio
async def test_no_release_resend_after_unload():
    hass = _hass({OPEN: _number(30), CLOSE: _number(70)})
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 30, 21.0, OPEN, CLOSE)
    await _release_at(hass, 0.0, once=True)
    direct_valve._stopped = True

    assert await _sweep_at(hass, float(VALVE_RESEND_MAX_SECONDS)) == []


@pytest.mark.asyncio
async def test_overheat_hold_opens_the_valve_fully_although_the_room_is_idle():
    """Overheat protection of the boiler: idle, eco target, the valve still opens fully, no retarget."""
    hass = _hass({OPEN: _number(0), CLOSE: _number(100), TRV: _trv("heat")})
    ctrl = _controller(hass, _valve_room())

    await ctrl.async_apply(
        MODE_IDLE,
        TargetTemps(heat=17.0, cool=None),
        current_temp=21.0,
        heating_boost_target=30.0,
        valves_held_open={TRV},
    )

    assert _number_calls(hass) == [(OPEN, 100.0), (CLOSE, 0.0)]
    # Already in heat: no mode command; the boost stays just below the TRV's max_temp
    assert not any(c["hvac_mode"] == "off" for c in _climate_calls(hass, "set_hvac_mode"))
    assert [c["temperature"] for c in _climate_calls(hass, "set_temperature")] == [29.5]


@pytest.mark.asyncio
async def test_overheat_hold_also_while_the_room_cools():
    hass = _hass({TRV: _trv("heat")})
    ctrl = _controller(hass, make_room())

    await ctrl.async_apply(
        MODE_COOLING,
        TargetTemps(heat=20.0, cool=24.0),
        current_temp=26.0,
        heating_boost_target=30.0,
        valves_held_open={TRV},
    )

    assert {"entity_id": TRV, "hvac_mode": "off"} not in _climate_calls(hass, "set_hvac_mode")
    assert [c["temperature"] for c in _climate_calls(hass, "set_temperature") if c["entity_id"] == TRV] == [29.5]


@pytest.mark.asyncio
async def test_overheat_hold_of_a_valve_only_trv_keeps_it_off():
    """A TRV that takes the position only while off (#537) is not switched to heat, its valve opens."""
    hass = _hass({TRV: _trv("off"), VP: _number(0)})
    ctrl = _controller(hass, _off_room())

    await ctrl.async_apply(
        MODE_IDLE,
        TargetTemps(heat=17.0, cool=None),
        current_temp=21.0,
        heating_boost_target=30.0,
        valves_held_open={TRV},
    )

    assert "heat" not in _hvac_modes(hass)
    assert _number_calls(hass) == [(VP, 100.0)]
    assert _climate_calls(hass, "set_temperature") == []
