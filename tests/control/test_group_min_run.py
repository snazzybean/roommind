"""A compressor group allowing shorter runs sets the min run of heating runs the room's ACs carry (#610).

A single-stage furnace behind an AC-type thermostat ran every heating run RoomMind's own
10 min although its group allowed 5, and overheated a small zone at full output.
"""

from __future__ import annotations

import time
from unittest.mock import MagicMock

import pytest

from custom_components.roommind.const import MODE_COOLING, MODE_HEATING, TargetTemps
from custom_components.roommind.control.analytics_simulator import _simulate_bangbang
from custom_components.roommind.control.mpc_controller import MPCController
from custom_components.roommind.control.residual_heat import ac_heat_min_run_blocks
from custom_components.roommind.control.thermal_model import RCModel, RoomModelManager

from .conftest import build_hass, make_room


def _groups(*groups: tuple[list[str], int | None]) -> list[dict]:
    result = []
    for i, (members, minutes) in enumerate(groups):
        group = {"id": f"g{i}", "name": f"g{i}", "members": members}
        if minutes is not None:
            group["min_run_minutes"] = minutes
        result.append(group)
    return result


AC_ROOM = make_room(climate_mode="heat_only", thermostats=[], acs=["climate.ac"])
HYBRID_ROOM = make_room(climate_mode="auto", thermostats=["climate.trv"], acs=["climate.ac"])


@pytest.mark.parametrize(
    ("minutes", "expected"),
    [(1, 1), (5, 1), (6, 2), (9, 2), (10, 2), (15, 2), (None, 2)],
)
def test_the_group_min_run_in_blocks_never_above_the_default(minutes, expected):
    groups = _groups((["climate.ac"], minutes))
    assert ac_heat_min_run_blocks(AC_ROOM["devices"], groups) == expected


def test_every_ac_needs_a_group_and_the_longest_decides():
    room = make_room(thermostats=[], acs=["climate.ac", "climate.ac2"])
    assert ac_heat_min_run_blocks(room["devices"], _groups((["climate.ac"], 5))) is None
    both = _groups((["climate.ac"], 5), (["climate.ac2"], 10))
    assert ac_heat_min_run_blocks(room["devices"], both) == 2
    one_group = _groups((["climate.ac", "climate.ac2"], 5))
    assert ac_heat_min_run_blocks(room["devices"], one_group) == 1


def test_no_group_no_ac_or_no_block_length_keeps_the_rule():
    groups = _groups((["climate.ac"], 5))
    assert ac_heat_min_run_blocks(AC_ROOM["devices"], []) is None
    assert ac_heat_min_run_blocks(make_room()["devices"], _groups((["climate.living_trv"], 5))) is None
    assert ac_heat_min_run_blocks(AC_ROOM["devices"], groups, dt_minutes=0) is None


def test_heating_only_when_the_acs_carry_the_run():
    """TRVs heating along keep their own min run, a boiler group of 5 min is common."""
    groups = _groups((["climate.ac", "climate.trv"], 5))
    devices = HYBRID_ROOM["devices"]
    assert ac_heat_min_run_blocks(devices, groups) is None
    # Orchestration gave the run of a UFH room to the AC alone
    assert ac_heat_min_run_blocks(devices, groups, run_system="", room_system="underfloor") == 1
    assert ac_heat_min_run_blocks(devices, groups, run_system="underfloor", room_system="underfloor") is None
    assert ac_heat_min_run_blocks(AC_ROOM["devices"], groups, run_system="radiator") is None


def _controller(room: dict, settings: dict, mode: str, minutes_ago: float) -> MPCController:
    hass = build_hass()
    ac_state = MagicMock()
    ac_state.state = "off"
    ac_state.attributes = {"hvac_modes": ["off", "heat", "cool"]}
    hass.states.get = MagicMock(return_value=ac_state)
    return MPCController(
        hass,
        room,
        model_manager=RoomModelManager(),
        outdoor_temp=30.0 if mode == MODE_COOLING else 5.0,
        settings=settings,
        has_external_sensor=True,
        previous_mode=mode,
        mode_on_since=time.time() - minutes_ago * 60,
    )


FURNACE = {"compressor_groups": _groups((["climate.ac"], 5))}
COOL_ROOM = make_room(climate_mode="cool_only", thermostats=[], acs=["climate.ac"])


@pytest.mark.parametrize("settings", [{}, {"control_mode": "bangbang"}])
@pytest.mark.asyncio
async def test_learning_run_ends_after_the_group_min_run(settings):
    """Bang-bang (learning phase and Simple mode): past the target, 6 min into the run."""
    targets = TargetTemps(heat=21.0, cool=24.0)
    default = _controller(AC_ROOM, settings, MODE_HEATING, 6)
    assert await default.async_evaluate(21.5, targets) == (MODE_HEATING, 1.0)
    furnace = _controller(AC_ROOM, {**settings, **FURNACE}, MODE_HEATING, 6)
    assert (await furnace.async_evaluate(21.5, targets))[0] != MODE_HEATING


@pytest.mark.asyncio
async def test_cooling_keeps_its_own_min_run():
    """Shorter cooling runs only pulled the air down, the room rebounded past the target (sim)."""
    targets = TargetTemps(heat=None, cool=24.0)
    furnace = _controller(COOL_ROOM, FURNACE, MODE_COOLING, 6)
    assert await furnace.async_evaluate(23.5, targets) == (MODE_COOLING, 1.0)


@pytest.mark.parametrize(("room_system", "expected"), [("underfloor", 1), ("radiator", 1), ("", 2)])
def test_controller_shortens_only_runs_the_ac_heats_alone(room_system, expected):
    """Run system "" in a UFH/radiator room: orchestration gave the run to the AC alone, the group's
    run applies. In a room whose TRVs have no type the TRVs heat along and keep their own."""
    room = make_room(
        climate_mode="heat_only",
        thermostats=["climate.trv"],
        acs=["climate.ac"],
        heating_system_type=room_system,
        heat_source_orchestration=True,
    )
    ctrl = MPCController(
        build_hass(),
        room,
        model_manager=RoomModelManager(),
        outdoor_temp=5.0,
        settings={"compressor_groups": _groups((["climate.ac", "climate.trv"], 5))},
        has_external_sensor=True,
        heating_system_type=room_system,
    )
    assert ctrl._heat_min_run("") == expected
    if room_system:
        assert ctrl._heat_min_run(room_system) > 1


def test_prediction_bangbang_follows_the_group_min_run():
    model = RCModel(C=1.0, U=0.3, Q_heat=40.0, Q_cool=0.0)
    forecast = [{"target_temp": 21.0, "heat_target": 21.0, "cool_target": 24.0}] * 2
    kw = {"previous_mode": MODE_HEATING, "mode_elapsed_minutes": 5.0, "acs_can_heat": True}
    default = _simulate_bangbang(model, forecast, [5.0] * 2, 21.5, AC_ROOM, [], **kw)
    furnace = _simulate_bangbang(
        model, forecast, [5.0] * 2, 21.5, AC_ROOM, [], compressor_groups=FURNACE["compressor_groups"], **kw
    )
    assert furnace[0] < default[0]


def test_a_split_that_only_cools_has_no_say_in_the_heating_run():
    room = make_room(thermostats=[], acs=["climate.ac", "climate.split"])
    room["devices"][1]["cool_only"] = True
    groups = _groups((["climate.ac"], 5), (["climate.split"], 30))
    assert ac_heat_min_run_blocks(room["devices"], groups) == 1
    assert ac_heat_min_run_blocks(room["devices"], groups[:1]) == 1
    assert ac_heat_min_run_blocks(room["devices"][1:], groups) is None
