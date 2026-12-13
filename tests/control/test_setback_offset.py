"""Setback distance per device (D490/D594), TRV setback, setback into an open window."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import MagicMock

import pytest
from homeassistant.util import dt as dt_util

from custom_components.roommind.const import SETBACK_CONFIRM_SECONDS as C
from custom_components.roommind.const import SETBACK_PROBE_RESEND_SECONDS as R
from custom_components.roommind.const import TargetTemps
from custom_components.roommind.control import mpc_controller
from custom_components.roommind.control.mpc_controller import async_idle_device, setback_limits

from .conftest import build_hass

COMFORT = TargetTemps(heat=21.0, cool=None)


def _device(eid: str = "climate.dev", kind: str = "ac", **extra) -> dict:
    return {"entity_id": eid, "type": kind, "role": "auto", "idle_action": "setback", "idle_fan_mode": "", **extra}


def _hass(mode: str = "heat", setpoint: float = 25.0, **attrs):
    hass = build_hass()
    state = MagicMock()
    state.state = mode
    state.attributes = {
        "hvac_modes": ["heat", "cool", "off"],
        "min_temp": 7.0,
        "max_temp": 30.0,
        "temperature": setpoint,
        **attrs,
    }
    state.last_reported = dt_util.utcnow()
    hass.states.get = MagicMock(return_value=state)
    return hass, state


def _sent(hass, service="set_temperature"):
    return [c.args[2] for c in hass.services.async_call.call_args_list if c.args[1] == service]


@pytest.mark.asyncio
async def test_own_setback_offset():
    hass, _ = _hass()
    dev = _device(setback_offset=0.5)
    assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT)
    assert [d["temperature"] for d in _sent(hass)] == [20.5]


@pytest.mark.asyncio
async def test_cool_setback_offset():
    hass, _ = _hass("cool", 20.0)
    dev = _device(setback_offset=1.0)
    assert await async_idle_device(hass, "climate.dev", [dev], targets=TargetTemps(heat=None, cool=24.0))
    assert [d["temperature"] for d in _sent(hass)] == [25.0]


@pytest.mark.asyncio
async def test_direct_trv_with_room_sensor_keeps_its_target():
    """D594: a direct TRV regulates on its own while RoomMind idles, offset included (#369)."""
    hass, _ = _hass()
    dev = _device(kind="trv", setpoint_mode="direct", setpoint_offset=1.0)
    assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT)
    assert [d["temperature"] for d in _sent(hass)] == [22.0]
    # within a step of the target: no #619 probe
    assert "climate.dev" not in setback_limits._probes


@pytest.mark.asyncio
async def test_direct_trv_without_room_sensor_gets_the_default_setback():
    hass, _ = _hass()
    dev = _device(kind="trv", setpoint_mode="direct")
    assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT, use_setpoint_offset=False)
    assert [d["temperature"] for d in _sent(hass)] == [19.0]


@pytest.mark.asyncio
async def test_setback_at_the_target_is_not_resent():
    hass, _ = _hass(setpoint=21.0)
    dev = _device(kind="trv", setpoint_mode="direct")
    assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT)
    assert _sent(hass) == []


@pytest.mark.asyncio
async def test_trv_in_auto_is_set_to_heat():
    hass, _ = _hass("auto", hvac_modes=["auto", "heat", "off"])
    dev = _device(kind="trv")
    assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT)
    assert _sent(hass) == [{"entity_id": "climate.dev", "temperature": 19.0, "hvac_mode": "heat"}]


@pytest.mark.asyncio
async def test_trv_in_auto_released_like_heat():
    hass, _ = _hass("auto", hvac_modes=["auto", "heat", "off"])
    dev = _device(kind="trv")
    assert not await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT, release_setback=frozenset({"heat"}))
    assert _sent(hass, "set_hvac_mode")[-1]["hvac_mode"] == "off"


@pytest.mark.asyncio
async def test_ac_in_auto_still_falls_back_to_off():
    hass, _ = _hass("auto", hvac_modes=["auto", "heat", "cool", "off"])
    assert not await async_idle_device(hass, "climate.dev", [_device()], targets=COMFORT)
    assert _sent(hass, "set_hvac_mode")[-1]["hvac_mode"] == "off"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "targets", "expected"), [("heat", COMFORT, 7.0), ("cool", TargetTemps(None, 24.0), 30.0)]
)
async def test_open_window_sends_the_device_limit(mode, targets, expected):
    hass, _ = _hass(mode, 22.0)
    dev = _device(kind="trv", setpoint_mode="direct") if mode == "heat" else _device()
    assert await async_idle_device(hass, "climate.dev", [dev], targets=targets, window_open=True)
    assert [d["temperature"] for d in _sent(hass)] == [expected]


@pytest.mark.asyncio
async def test_open_window_keeps_a_learned_limit():
    setback_limits._limits["climate.dev"] = {"heat": 16.0}
    hass, _ = _hass(setpoint=25.0)
    assert await async_idle_device(hass, "climate.dev", [_device()], targets=COMFORT, window_open=True)
    assert [d["temperature"] for d in _sent(hass)] == [16.0]


@pytest.mark.asyncio
async def test_open_window_without_min_temp_uses_at_least_the_default_setback():
    hass, state = _hass()
    del state.attributes["min_temp"]
    dev = _device(kind="trv", setpoint_mode="direct")
    assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT, window_open=True)
    assert [d["temperature"] for d in _sent(hass)] == [19.0]


@pytest.mark.asyncio
async def test_a_refused_small_setback_steps_to_the_target_not_past_it(monkeypatch):
    """#619 judges against the real target: with a 1 K offset it never sends the target or beyond."""
    clock = [1000.0]
    monkeypatch.setattr(mpc_controller, "_now", lambda: clock[0])
    hass, state = _hass(setpoint=29.0, target_temp_step=0.5)

    def _read(_eid):
        state.last_reported = dt_util.utcnow()
        return state

    hass.states.get = MagicMock(side_effect=_read)
    dev = _device(setback_offset=1.0)
    assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT)
    clock[0] += C + 1
    state.last_reported = dt_util.utcnow() + timedelta(seconds=1)
    assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT)
    clock[0] += C + 1
    assert not await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT)
    setbacks = [d["temperature"] for d in _sent(hass)][:2]
    assert setbacks == [20.0, 20.5]
    assert _sent(hass, "set_hvac_mode")[-1]["hvac_mode"] == "off"


@pytest.mark.asyncio
async def test_controller_idles_a_setback_trv_into_an_open_window_at_its_minimum():
    from custom_components.roommind.const import MODE_IDLE
    from custom_components.roommind.control.mpc_controller import MPCController
    from custom_components.roommind.control.thermal_model import RoomModelManager

    from .conftest import make_room

    hass, _ = _hass(setpoint=21.0)
    room = make_room(thermostats=["climate.dev"], acs=[])
    room["devices"] = [_device(kind="trv", heating_system_type="radiator")]
    ctrl = MPCController(
        hass, room, model_manager=RoomModelManager(), outdoor_temp=5.0, settings={}, has_external_sensor=True
    )
    await ctrl.async_apply(MODE_IDLE, COMFORT, window_open=True)
    assert [d["temperature"] for d in _sent(hass)] == [7.0]
    assert ctrl.setback_eids == ["climate.dev"]


def _clocked(monkeypatch, state):
    clock = [1000.0]
    monkeypatch.setattr(mpc_controller, "_now", lambda: clock[0])

    def _read(_eid):
        state.last_reported = dt_util.utcnow()
        return state

    return clock, _read


@pytest.mark.asyncio
async def test_a_setback_the_device_shows_rounded_is_not_resent(monkeypatch):
    hass, state = _hass(setpoint=24.0)
    clock, read = _clocked(monkeypatch, state)
    hass.states.get = MagicMock(side_effect=read)
    dev = _device(kind="trv", setpoint_mode="direct", setpoint_offset=0.3)
    assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT)
    state.attributes["temperature"] = 21.0
    for _ in range(30):
        clock[0] += 60
        assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT)
    assert [d["temperature"] for d in _sent(hass)] == [21.3]


@pytest.mark.asyncio
async def test_a_setback_turned_up_on_the_device_is_sent_again_after_ten_minutes(monkeypatch):
    hass, state = _hass(setpoint=24.0, target_temp_step=0.1)
    clock, read = _clocked(monkeypatch, state)
    hass.states.get = MagicMock(side_effect=read)
    dev = _device(kind="trv", setpoint_mode="direct", setpoint_offset=0.3)
    assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT)
    state.attributes["temperature"] = 23.0
    for _ in range(10):
        clock[0] += 30
        assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT)
    assert [d["temperature"] for d in _sent(hass)] == [21.3]
    clock[0] += 600
    assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT)
    assert [d["temperature"] for d in _sent(hass)] == [21.3, 21.3]


@pytest.mark.asyncio
async def test_an_old_dial_value_matching_the_one_before_a_setback_does_not_switch_off(monkeypatch):
    hass, state = _hass(setpoint=24.0)
    clock, read = _clocked(monkeypatch, state)
    hass.states.get = MagicMock(side_effect=read)
    dev = _device(kind="trv", setpoint_mode="direct")
    assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT)
    state.attributes["temperature"] = 21.0
    clock[0] += 60
    assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT)
    # days later the dial goes back to exactly the value from before the setback
    state.attributes["temperature"] = 24.0
    clock[0] += 86400
    assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT)
    assert _sent(hass, "set_hvac_mode") == []
    assert [d["temperature"] for d in _sent(hass)] == [21.0, 21.0]


@pytest.mark.asyncio
async def test_trv_left_in_auto_gets_the_mode_once(monkeypatch):
    hass, state = _hass("auto", setpoint=24.0, hvac_modes=["auto", "heat", "off"])
    clock, read = _clocked(monkeypatch, state)
    hass.states.get = MagicMock(side_effect=read)
    dev = _device(kind="trv")
    assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT)
    state.attributes["temperature"] = 19.0
    for _ in range(30):
        clock[0] += 60
        assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT)
    assert _sent(hass) == [{"entity_id": "climate.dev", "temperature": 19.0, "hvac_mode": "heat"}]


@pytest.mark.asyncio
async def test_a_trv_refusing_its_setback_is_turned_off_without_learning_a_limit(monkeypatch):
    mpc_controller._active_targets["climate.dev"] = (21.0, None)
    hass, state = _hass(setpoint=29.0)
    clock, read = _clocked(monkeypatch, state)
    hass.states.get = MagicMock(side_effect=read)
    dev = _device(kind="trv")
    assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT)
    clock[0] += C + 1
    assert not await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT)
    assert _sent(hass, "set_hvac_mode")[-1]["hvac_mode"] == "off"
    assert mpc_controller.setback_limits.limit("climate.dev", "heat") is None


@pytest.mark.asyncio
async def test_a_device_keeping_its_boost_instead_of_a_setback_at_the_target_is_turned_off(monkeypatch):
    mpc_controller._active_targets["climate.dev"] = (21.0, None)
    hass, state = _hass(setpoint=29.0)
    clock, read = _clocked(monkeypatch, state)
    hass.states.get = MagicMock(side_effect=read)
    dev = _device(kind="trv", setpoint_mode="direct")
    assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT)
    clock[0] += 60
    assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT)
    clock[0] += C
    assert not await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT)
    assert _sent(hass, "set_hvac_mode")[-1]["hvac_mode"] == "off"


@pytest.mark.asyncio
async def test_a_dial_turn_after_a_setback_at_the_target_does_not_switch_off(monkeypatch):
    hass, state = _hass(setpoint=19.0)
    clock, read = _clocked(monkeypatch, state)
    hass.states.get = MagicMock(side_effect=read)
    dev = _device(kind="trv", setpoint_mode="direct")
    assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT)
    state.attributes["temperature"] = 24.0
    clock[0] += C + 1
    assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT)
    assert _sent(hass, "set_hvac_mode") == []


@pytest.mark.asyncio
async def test_trv_in_auto_without_heat_mode_falls_back_to_off():
    hass, _ = _hass("auto", hvac_modes=["auto", "off"])
    assert not await async_idle_device(hass, "climate.dev", [_device(kind="trv")], targets=COMFORT)
    assert _sent(hass, "set_hvac_mode")[-1]["hvac_mode"] == "off"


def _controller(hass, devices, thermostats, acs):
    from custom_components.roommind.control.mpc_controller import MPCController
    from custom_components.roommind.control.thermal_model import RoomModelManager

    from .conftest import make_room

    room = make_room(thermostats=thermostats, acs=acs)
    room["devices"] = devices
    return MPCController(
        hass, room, model_manager=RoomModelManager(), outdoor_temp=5.0, settings={}, has_external_sensor=True
    )


@pytest.mark.asyncio
async def test_a_trv_holding_the_target_keeps_the_default_distance_while_the_ac_heats():
    from custom_components.roommind.const import MODE_HEATING
    from custom_components.roommind.managers.heat_source_orchestrator import DeviceCommand, HeatSourcePlan

    from .conftest import _make_ac_state_for_plan

    hass, trv_state = _hass(setpoint=24.0)
    ac_state = _make_ac_state_for_plan(["heat", "cool", "off"], current_state="off")
    hass.states.get = MagicMock(side_effect=lambda eid: ac_state if eid == "climate.ac" else trv_state)
    ctrl = _controller(
        hass,
        [_device(kind="trv", setpoint_mode="direct"), _device("climate.ac", idle_action="off")],
        ["climate.dev"],
        ["climate.ac"],
    )
    plan = HeatSourcePlan(
        commands=[
            DeviceCommand("climate.dev", "primary", "thermostat", active=False, power_fraction=0.0, reason="t"),
            DeviceCommand("climate.ac", "secondary", "ac", active=True, power_fraction=0.8, reason="t"),
        ],
        active_sources="secondary",
        reason="t",
    )
    await ctrl.async_apply(MODE_HEATING, COMFORT, power_fraction=0.8, current_temp=20.5, heat_source_plan=plan)
    trv = [c.args[2] for c in hass.services.async_call.call_args_list if c.args[2].get("entity_id") == "climate.dev"]
    assert trv == [{"entity_id": "climate.dev", "temperature": 19.0}]


@pytest.mark.asyncio
async def test_a_trv_holding_the_target_keeps_the_default_distance_while_the_room_cools():
    from custom_components.roommind.const import MODE_COOLING

    hass, _ = _hass(setpoint=24.0)
    ctrl = _controller(
        hass,
        [_device(kind="trv", setpoint_mode="direct"), _device("climate.ac", idle_action="off")],
        ["climate.dev"],
        ["climate.ac"],
    )
    await ctrl.async_apply(MODE_COOLING, TargetTemps(heat=21.0, cool=24.0), power_fraction=0.5, current_temp=25.0)
    trv = [c.args[2] for c in hass.services.async_call.call_args_list if c.args[2].get("entity_id") == "climate.dev"]
    assert trv == [{"entity_id": "climate.dev", "temperature": 19.0}]


@pytest.mark.asyncio
async def test_a_device_keeping_its_own_limit_under_an_open_window_is_not_resent(monkeypatch):
    hass, state = _hass(setpoint=21.0, min_temp=5.0)
    clock, read = _clocked(monkeypatch, state)
    hass.states.get = MagicMock(side_effect=read)
    dev = _device(kind="trv", setpoint_mode="direct")
    assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT, window_open=True)
    state.attributes["temperature"] = 7.0  # firmware floor above the reported min_temp
    for _ in range(40):
        clock[0] += 60
        assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT, window_open=True)
    assert [d["temperature"] for d in _sent(hass)] == [5.0]


@pytest.mark.asyncio
async def test_a_slow_trv_still_on_its_previous_setback_is_resent_not_turned_off(monkeypatch):
    """Eco drop at night: the value shown is the last run's own target, no boost kept."""
    mpc_controller._active_targets["climate.dev"] = (21.0, None)
    hass, state = _hass(setpoint=21.0)
    clock, read = _clocked(monkeypatch, state)
    hass.states.get = MagicMock(side_effect=read)
    dev = _device(kind="trv", setpoint_mode="direct")
    eco = TargetTemps(heat=18.0, cool=None)
    assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT)
    assert await async_idle_device(hass, "climate.dev", [dev], targets=eco)
    clock[0] += C + 1
    assert await async_idle_device(hass, "climate.dev", [dev], targets=eco)
    clock[0] += R
    assert await async_idle_device(hass, "climate.dev", [dev], targets=eco)
    assert _sent(hass, "set_hvac_mode") == []
    assert [d["temperature"] for d in _sent(hass)] == [18.0, 18.0]


@pytest.mark.asyncio
async def test_an_ac_under_an_open_window_is_not_probed():
    hass, _ = _hass(setpoint=25.0)
    assert await async_idle_device(hass, "climate.dev", [_device()], targets=COMFORT, window_open=True)
    assert [d["temperature"] for d in _sent(hass)] == [7.0]
    assert "climate.dev" not in mpc_controller.setback_limits._probes


@pytest.mark.asyncio
async def test_open_window_turns_off_a_device_whose_learned_limit_is_at_the_target():
    mpc_controller.setback_limits._limits["climate.dev"] = {"heat": 21.0}
    hass, _ = _hass(setpoint=25.0)
    assert not await async_idle_device(hass, "climate.dev", [_device()], targets=COMFORT, window_open=True)
    assert _sent(hass, "set_hvac_mode")[-1]["hvac_mode"] == "off"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("dev", "shown", "resent"),
    [
        ({"kind": "trv"}, 19.0, False),
        ({"kind": "trv"}, 20.5, True),
        ({"kind": "trv", "setpoint_mode": "direct"}, 19.0, False),
        ({"kind": "trv", "setpoint_mode": "direct"}, 20.5, True),
    ],
)
async def test_an_own_value_under_an_open_window_counts_only_down_to_the_normal_setback(
    monkeypatch, dev, shown, resent
):
    """At least the default distance, also for a direct TRV that idles at its target."""
    hass, state = _hass(setpoint=24.0, min_temp=5.0)
    clock, read = _clocked(monkeypatch, state)
    hass.states.get = MagicMock(side_effect=read)
    dev = _device(**dev)
    assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT, window_open=True)
    state.attributes["temperature"] = shown
    clock[0] += R
    assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT, window_open=True)
    assert [d["temperature"] for d in _sent(hass)] == ([5.0, 5.0] if resent else [5.0])


@pytest.mark.asyncio
async def test_a_setback_turned_down_on_the_device_is_sent_again_after_ten_minutes(monkeypatch):
    hass, state = _hass(setpoint=24.0)
    clock, read = _clocked(monkeypatch, state)
    hass.states.get = MagicMock(side_effect=read)
    dev = _device(kind="trv")
    assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT)
    state.attributes["temperature"] = 19.0
    clock[0] += 60
    assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT)
    state.attributes["temperature"] = 15.0
    clock[0] += C + 1
    assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT)
    assert [d["temperature"] for d in _sent(hass)] == [19.0]
    clock[0] += R
    assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT)
    assert [d["temperature"] for d in _sent(hass)] == [19.0, 19.0]
    assert _sent(hass, "set_hvac_mode") == []


@pytest.mark.asyncio
async def test_a_slow_trv_on_a_setback_it_took_without_a_run_is_resent_not_turned_off(monkeypatch):
    """Comfort block reached without a run (last run at eco), then eco at night: 21 was a setback."""
    mpc_controller._active_targets["climate.dev"] = (18.0, None)
    hass, state = _hass(setpoint=18.0)
    clock, read = _clocked(monkeypatch, state)
    hass.states.get = MagicMock(side_effect=read)
    dev = _device(kind="trv", setpoint_mode="direct")
    eco = TargetTemps(heat=18.0, cool=None)
    assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT)
    state.attributes["temperature"] = 21.0
    clock[0] += 60
    assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT)
    assert await async_idle_device(hass, "climate.dev", [dev], targets=eco)
    clock[0] += C + 1
    assert await async_idle_device(hass, "climate.dev", [dev], targets=eco)
    clock[0] += R
    assert await async_idle_device(hass, "climate.dev", [dev], targets=eco)
    assert _sent(hass, "set_hvac_mode") == []
    assert [d["temperature"] for d in _sent(hass)] == [21.0, 18.0, 18.0]


@pytest.mark.asyncio
async def test_a_boost_kept_after_an_earlier_taken_setback_still_turns_off(monkeypatch):
    mpc_controller._active_targets["climate.dev"] = (21.0, None)
    hass, state = _hass(setpoint=21.0)
    clock, read = _clocked(monkeypatch, state)
    hass.states.get = MagicMock(side_effect=read)
    dev = _device(kind="trv", setpoint_mode="direct")
    assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT)
    state.attributes["temperature"] = 29.0  # a later run's boost the head keeps
    mpc_controller._remember_command("climate.dev", "set_temperature", {"temperature": 29.0})
    assert await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT)
    clock[0] += C + 1
    assert not await async_idle_device(hass, "climate.dev", [dev], targets=COMFORT)
    assert _sent(hass, "set_hvac_mode")[-1]["hvac_mode"] == "off"


@pytest.mark.asyncio
async def test_after_a_restart_a_slow_head_at_the_first_setback_is_not_turned_off(monkeypatch):
    """_active_targets and _setback_shown are empty: a head still on the old target is no boost."""
    assert "climate.dev" not in mpc_controller._active_targets
    hass, state = _hass(setpoint=21.0)
    clock, read = _clocked(monkeypatch, state)
    hass.states.get = MagicMock(side_effect=read)
    dev = _device(kind="trv", setpoint_mode="direct")
    eco = TargetTemps(heat=18.0, cool=None)
    assert await async_idle_device(hass, "climate.dev", [dev], targets=eco)
    clock[0] += C + 1
    assert await async_idle_device(hass, "climate.dev", [dev], targets=eco)
    clock[0] += R
    assert await async_idle_device(hass, "climate.dev", [dev], targets=eco)
    assert _sent(hass, "set_hvac_mode") == []
