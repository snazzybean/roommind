"""Dampers in the ducts of a shared climate device (#276)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.roommind.const import MODE_COOLING, MODE_HEATING, MODE_IDLE
from custom_components.roommind.managers.damper_manager import DamperController, DamperRoom, plan_openings
from custom_components.roommind.managers.shared_device_arbiter import ABSTAIN_PENDING, ABSTAIN_WINDOW, RoomVote

POSITION, TILT = 4, 128
DEVICE = "climate.furnace"


def room(area: str, temp: float, *dampers: str, mode: str = MODE_IDLE, target: float = 21.0, **kw) -> DamperRoom:
    kw.setdefault("too_warm", target)
    return DamperRoom(RoomVote(area_id=area, mode=mode, temp=temp, heat_target=target, **kw), dampers)


class Vents:
    """Dampers with a state; ``frozen`` ones take commands and do nothing, ``mute`` ones never report."""

    def __init__(self, **positions: int) -> None:
        self.states = {f"cover.{k}": [v, POSITION] for k, v in positions.items()}
        self.gone: set[str] = set()
        self.frozen: set[str] = set()
        self.mute: set[str] = set()
        self.moving: set[str] = set()
        self.slow = False
        self.calls: list[tuple[str, str]] = []
        self.hass = MagicMock()
        self.hass.states.get = self.get
        self.hass.services.async_call = AsyncMock(side_effect=self.call)

    def get(self, eid: str):
        if eid not in self.states:
            return None
        state = MagicMock()
        value, features = self.states[eid]
        if eid in self.gone:
            state.state, state.attributes = "unavailable", {}
            return state
        if eid.startswith("switch."):
            state.state, state.attributes = ("on" if value else "off"), {}
            return state
        state.state = "opening" if eid in self.moving else "open" if value else "closed"
        if eid in self.mute:
            state.state = "unknown"
        state.attributes = {"supported_features": features}
        if features & POSITION:
            state.attributes["current_position"] = value
        if features & TILT:
            state.attributes["current_tilt_position"] = value
        return state

    async def call(self, domain, service, data, **_kw) -> None:
        eid = data["entity_id"]
        self.calls.append((eid, service))
        if eid in self.frozen or self.slow:
            return
        if service in ("open_cover", "open_cover_tilt", "turn_on"):
            value = 100
        elif service in ("close_cover", "close_cover_tilt", "turn_off"):
            value = 0
        else:
            value = data.get("position", data.get("tilt_position"))
        self.states[eid][0] = value


# --- plan -------------------------------------------------------------------


def test_the_cold_room_opens_and_the_warm_one_closes():
    plan = plan_openings(
        MODE_HEATING, [room("a", 20.0, "cover.a", mode=MODE_HEATING), room("b", 22.5, "cover.b")], {}, 0.5
    )
    assert plan == {"a": 1.0, "b": 0.0}


def test_enough_ducts_stay_open_and_the_coolest_room_takes_the_rest():
    rooms = [
        room("a", 20.0, "cover.a", mode=MODE_HEATING),
        room("b", 23.0, "cover.b"),
        room("c", 21.5, "cover.c"),
    ]
    assert plan_openings(MODE_HEATING, rooms, {}, 0.5) == {"a": 1.0, "b": 0.0, "c": 0.5}
    assert plan_openings(MODE_HEATING, rooms, {}, 0.0) == {"a": 1.0, "b": 0.0, "c": 0.0}


def test_a_room_without_a_damper_counts_as_open():
    rooms = [room("a", 20.0, "cover.a", mode=MODE_HEATING), room("b", 23.0), room("c", 22.0, "cover.c")]
    assert plan_openings(MODE_HEATING, rooms, {}, 0.6) == {"a": 1.0, "b": 1.0, "c": 0.0}


def test_an_open_window_closes_a_pending_room_stays_open():
    rooms = [
        room("a", 20.0, "cover.a", mode=MODE_HEATING),
        room("b", 20.0, "cover.b", abstain=ABSTAIN_WINDOW),
        room("c", 20.0, "cover.c", abstain=ABSTAIN_PENDING),
    ]
    assert plan_openings(MODE_HEATING, rooms, {}, 0.5) == {"a": 1.0, "b": 0.0, "c": 1.0}


def test_the_window_room_is_the_last_one_to_be_opened_for_the_air_flow():
    rooms = [
        room("a", 20.0, "cover.a", mode=MODE_HEATING),
        room("b", 15.0, "cover.b", abstain=ABSTAIN_WINDOW),
        room("c", 23.0, "cover.c"),
    ]
    assert plan_openings(MODE_HEATING, rooms, {}, 0.6) == {"a": 1.0, "b": 0.0, "c": 1.0}


def test_an_open_room_closes_only_clearly_past_its_target():
    cold = room("a", 20.0, "cover.a", mode=MODE_HEATING)
    current = {"a": 1.0, "b": 1.0}
    assert plan_openings(MODE_HEATING, [cold, room("b", 21.8, "cover.b")], current, 0.5)["b"] == 1.0
    assert plan_openings(MODE_HEATING, [cold, room("b", 22.1, "cover.b")], current, 0.5)["b"] == 0.0


def test_nothing_moves_once_every_room_is_warm():
    current = {"a": 1.0, "b": 0.0}
    rooms = [room("a", 22.5, "cover.a"), room("b", 21.2, "cover.b")]
    assert plan_openings(MODE_HEATING, rooms, current, 0.5) == current


def test_the_tail_of_a_run_does_not_keep_all_ducts_shut():
    rooms = [room("a", 21.5, "cover.a"), room("b", 22.5, "cover.b")]
    assert plan_openings(MODE_HEATING, rooms, {"a": 1.0, "b": 0.0}, 0.5, {"a": 0.0}) == {"a": 1.0, "b": 1.0}


def test_a_stuck_damper_leaves_the_air_to_the_others():
    rooms = [room("a", 18.0, "cover.a", mode=MODE_HEATING), room("b", 22.5, "cover.b"), room("c", 21.4, "cover.c")]
    assert plan_openings(MODE_HEATING, rooms, {}, 0.5, {"a": 0.0}) == {"a": 1.0, "b": 0.5, "c": 1.0}


def test_cooling_is_the_mirror():
    rooms = [
        DamperRoom(RoomVote("a", MODE_COOLING, temp=26.0, cool_target=24.0, too_cold=24.0), ("cover.a",)),
        DamperRoom(RoomVote("b", MODE_IDLE, temp=22.0, cool_target=24.0, too_cold=24.0), ("cover.b",)),
    ]
    assert plan_openings(MODE_COOLING, rooms, {}, 0.5) == {"a": 1.0, "b": 0.0}


# --- moving -----------------------------------------------------------------

ROOMS = [room("a", 20.0, "cover.a", mode=MODE_HEATING), room("b", 23.0, "cover.b")]
PLAN = {"a": 1.0, "b": 0.0}


@pytest.mark.asyncio
async def test_the_device_waits_for_the_open_damper():
    vents = Vents(a=0, b=100)
    vents.frozen.add("cover.a")
    ctl = DamperController(vents.hass)
    assert not await ctl.async_set(DEVICE, ROOMS, PLAN, 0.5, 0, starting=True)
    vents.states["cover.a"][0] = 100
    assert await ctl.async_set(DEVICE, ROOMS, PLAN, 0.5, 30, starting=True)


@pytest.mark.asyncio
async def test_a_start_never_closes_the_only_open_duct():
    vents = Vents(a=0, b=100)
    vents.frozen.add("cover.a")
    ctl = DamperController(vents.hass)
    for t in range(0, 210, 30):
        # In the cycle that gives the damper up the room still counted as reachable: decided anew next time
        assert not await ctl.async_set(DEVICE, ROOMS, PLAN, 0.5, t, starting=True)
    assert ctl.cut_off(("cover.a",))
    assert vents.states["cover.b"][0] == 100
    plan = ctl.plan(DEVICE, MODE_HEATING, ROOMS, 0.5)
    assert plan["b"] == 1.0 and ctl.expected(ROOMS, plan, 210) == {"a": 0.0, "b": 1.0}
    assert await ctl.async_set(DEVICE, ROOMS, plan, 0.5, 210, starting=True)


@pytest.mark.asyncio
async def test_with_too_few_open_ducts_the_device_waits_half_an_hour_and_never_runs_on_none():
    rooms = [room(x, 19.0, f"cover.{x}", mode=MODE_HEATING) for x in "abcd"]
    plan = dict.fromkeys("abcd", 1.0)
    vents = Vents(a=100, b=0, c=0, d=0)
    vents.frozen |= {"cover.b", "cover.c", "cover.d"}
    ctl = DamperController(vents.hass)
    ready = [t for t in range(0, 1830, 30) if await ctl.async_set(DEVICE, rooms, plan, 0.5, t, starting=True)]
    assert ready == [1800]

    vents.states["cover.a"][0] = 0
    vents.frozen.add("cover.a")
    ctl = DamperController(vents.hass)
    assert not [t for t in range(0, 7200, 30) if await ctl.async_set(DEVICE, rooms, plan, 0.5, t, starting=True)]


@pytest.mark.asyncio
async def test_the_long_wait_for_a_known_stuck_damper_is_only_once():
    vents = Vents(a=100, b=0)
    vents.frozen.add("cover.b")
    ctl = DamperController(vents.hass)
    waits = []
    for start in (0, 7200, 14400):
        plan = ctl.plan(DEVICE, MODE_HEATING, ROOMS, 0.75)
        for t in range(start, start + 3600, 30):
            if await ctl.async_set(DEVICE, ROOMS, {**plan, "b": 1.0}, 0.75, t, starting=True):
                break
        waits.append(t - start)
        ctl.rest(DEVICE)
    assert waits == [1800, 0, 0]


@pytest.mark.asyncio
async def test_a_damper_opened_by_hand_counts_as_open_again():
    vents = Vents(a=100, b=100)
    ctl = DamperController(vents.hass)
    await ctl.async_set(DEVICE, ROOMS, PLAN, 0.5, 0, starting=False)
    vents.states["cover.b"][0] = 100
    warm_a = {"a": 0.0, "b": 1.0}
    await ctl.async_set(DEVICE, ROOMS, warm_a, 0.5, 600, starting=False)
    assert vents.states["cover.a"][0] == 0


@pytest.mark.asyncio
async def test_a_damper_turned_around_on_its_way_is_told_so():
    vents = Vents(a=100, b=100)
    vents.slow = True
    ctl = DamperController(vents.hass)
    await ctl.async_set(DEVICE, ROOMS, PLAN, 0.5, 0, starting=False)
    await ctl.async_release(set(), 30)
    assert vents.calls == [("cover.b", "set_cover_position")] * 2
    assert ctl.get_state() == {"cover.b": 1.0}


@pytest.mark.asyncio
async def test_a_damper_lost_while_it_closes_does_not_pass_for_open():
    vents = Vents(a=100, b=100)
    vents.slow = True
    ctl = DamperController(vents.hass)
    await ctl.async_set(DEVICE, ROOMS, PLAN, 0.5, 0, starting=False)
    vents.gone.add("cover.b")
    assert ctl.opening(("cover.b",)) == 0.0


def test_an_open_damper_stays_open_instead_of_opening_another():
    vents = Vents(a=0, b=100, c=0, d=100)
    vents.gone.add("cover.c")
    ctl = DamperController(vents.hass)
    ctl.load_state({"cover.c": 0.0})
    ctl._plans[DEVICE] = {"a": 0.0, "b": 0.0, "c": 1.0, "d": 1.0}
    rooms = [room("a", 22.4, "cover.a"), room("b", 22.5, "cover.b")]
    rooms += [room(x, 19.0, f"cover.{x}", mode=MODE_HEATING) for x in "cd"]
    assert ctl.plan(DEVICE, MODE_HEATING, rooms, 0.5) == {"a": 0.0, "b": 1.0, "c": 1.0, "d": 1.0}


@pytest.mark.asyncio
async def test_a_wait_that_ended_does_not_shorten_the_next_one():
    vents = Vents(a=0, b=0)
    vents.frozen |= {"cover.a", "cover.b"}
    ctl = DamperController(vents.hass)
    assert not await ctl.async_set(DEVICE, ROOMS, PLAN, 0.5, 0, starting=True)
    ctl.rest(DEVICE)
    assert not await ctl.async_set(DEVICE, ROOMS, PLAN, 0.5, 7200, starting=True)


@pytest.mark.asyncio
async def test_two_dampers_do_not_close_on_the_same_spare_air():
    vents = Vents(a=100, b=100, c=100, d=0)
    vents.slow = True
    rooms = [room("a", 23.0, "cover.a"), room("b", 23.0, "cover.b")]
    rooms += [room(x, 19.0, f"cover.{x}", mode=MODE_HEATING) for x in "cd"]
    ctl = DamperController(vents.hass)
    await ctl.async_set(DEVICE, rooms, {"a": 0.0, "b": 0.0, "c": 1.0, "d": 1.0}, 0.5, 0, starting=False)
    assert [eid for eid, _ in vents.calls] == ["cover.d", "cover.a"]


@pytest.mark.asyncio
async def test_a_damper_that_ends_at_98_percent_is_open():
    vents = Vents(a=98, b=100)
    ctl = DamperController(vents.hass)
    assert await ctl.async_set(DEVICE, ROOMS, PLAN, 0.5, 0, starting=True)
    assert vents.calls == [("cover.b", "set_cover_position")]


@pytest.mark.asyncio
async def test_a_damper_that_may_not_close_counts_as_open_after_a_while():
    # No other duct to take the air: the warm room keeps getting heat, so its excess has to count
    vents = Vents(a=50, b=100)
    vents.frozen.add("cover.a")
    ctl = DamperController(vents.hass)
    rooms = [room("a", 20.0, "cover.a", mode=MODE_HEATING), room("b", 23.0, "cover.b")]
    await ctl.async_set(DEVICE, rooms, PLAN, 0.9, 0, starting=False)
    ctl._sent.clear()
    assert ctl.expected(rooms, PLAN, 60)["b"] == 0.0
    assert ctl.expected(rooms, PLAN, 480)["b"] == 1.0


def test_one_damper_for_two_rooms_follows_the_one_that_wants_more():
    vents = Vents(x=100)
    rooms = [room("a", 20.0, "cover.x", mode=MODE_HEATING), room("b", 25.5, "cover.x")]
    ctl = DamperController(vents.hass)
    plan = ctl.plan(DEVICE, MODE_HEATING, rooms, 0.5)
    assert ctl.expected(rooms, plan, 0) == {"a": 1.0, "b": 1.0}


def test_a_switch_is_never_asked_for_half():
    vents = Vents()
    vents.states = {f"switch.{x}": [1, 0] for x in "abc"}
    rooms = [room("a", 19.0, "switch.a", mode=MODE_HEATING), room("b", 23.0, "switch.b"), room("c", 22.6, "switch.c")]
    assert DamperController(vents.hass).plan(DEVICE, MODE_HEATING, rooms, 0.5) == {"a": 1.0, "b": 0.0, "c": 1.0}


def test_after_a_restart_an_unreadable_damper_is_where_it_was_left():
    vents = Vents(b=0)
    vents.gone.add("cover.b")
    ctl = DamperController(vents.hass)
    ctl.load_state({"cover.b": 0.0})
    assert ctl.opening(("cover.b",)) == 0.0 and ctl.opening(("cover.new",)) == 1.0


def test_after_a_restart_the_plan_goes_on_from_the_real_openings():
    vents = Vents(a=100, b=50, c=0)
    rooms = [
        room("a", 19.0, "cover.a", mode=MODE_HEATING),
        room("b", 22.5, "cover.b"),
        room("c", 22.3, "cover.c"),
    ]
    assert DamperController(vents.hass).plan(DEVICE, MODE_HEATING, rooms, 0.5) == {"a": 1.0, "b": 0.5, "c": 0.0}


@pytest.mark.asyncio
async def test_a_damper_without_feedback_is_told_once_and_believed():
    vents = Vents(a=0, b=100)
    vents.states["cover.a"][1] = 3
    vents.mute.add("cover.a")
    ctl = DamperController(vents.hass)
    assert await ctl.async_set(DEVICE, ROOMS, PLAN, 0.5, 0, starting=True)
    assert await ctl.async_set(DEVICE, ROOMS, PLAN, 0.5, 600, starting=True)
    assert [c for c in vents.calls if c[0] == "cover.a"] == [("cover.a", "open_cover")]
    await ctl.async_set(DEVICE, ROOMS, {"a": 0.0, "b": 1.0}, 0.5, 900, starting=False)
    await ctl.async_set(DEVICE, ROOMS, {"a": 0.0, "b": 1.0}, 0.5, 930, starting=False)
    assert ctl.opening(("cover.a",)) == 0.0 and not ctl.stuck("cover.a")
    await ctl.async_release(set(), 960)
    assert vents.calls[-1] == ("cover.a", "open_cover")
    await ctl.async_release(set(), 990)
    assert ctl.get_state() == {}


def test_a_damper_on_its_way_without_a_position_is_not_open_yet():
    vents = Vents(a=0)
    vents.states["cover.a"][1] = 3
    vents.moving.add("cover.a")
    assert DamperController(vents.hass).reported("cover.a") == 0.0


def test_a_broken_position_reads_as_nothing():
    vents = Vents(a=0)
    vents.states["cover.a"][0] = "n/a"
    assert DamperController(vents.hass).reported("cover.a") is None


@pytest.mark.asyncio
async def test_diagnostics_tell_what_a_damper_was_told_and_does():
    vents = Vents(a=0, b=100)
    vents.frozen.add("cover.a")
    ctl = DamperController(vents.hass)
    await ctl.async_set(DEVICE, ROOMS, PLAN, 0.5, 0, starting=True)
    assert ctl.diagnostics()["cover.a"] == {"reported": 0.0, "target": 1.0, "tries": 1, "stuck": False}


@pytest.mark.asyncio
async def test_nothing_closes_in_a_run_before_the_others_are_open():
    vents = Vents(a=0, b=100)
    vents.frozen.add("cover.a")
    ctl = DamperController(vents.hass)
    await ctl.async_set(DEVICE, ROOMS, PLAN, 0.5, 0, starting=False)
    assert vents.calls == [("cover.a", "set_cover_position")]
    vents.states["cover.a"][0] = 100
    await ctl.async_set(DEVICE, ROOMS, PLAN, 0.5, 30, starting=False)
    assert vents.calls[-1] == ("cover.b", "set_cover_position")


@pytest.mark.asyncio
async def test_a_damper_that_just_opened_does_not_close_at_once():
    vents = Vents(a=100, b=0)
    ctl = DamperController(vents.hass)
    await ctl.async_set(DEVICE, ROOMS, {"a": 1.0, "b": 1.0}, 0.5, 0, starting=False)
    await ctl.async_set(DEVICE, ROOMS, PLAN, 0.5, 60, starting=False)
    assert vents.states["cover.b"][0] == 100
    await ctl.async_set(DEVICE, ROOMS, PLAN, 0.5, 300, starting=False)
    assert vents.states["cover.b"][0] == 0


@pytest.mark.asyncio
async def test_an_ignored_command_is_repeated_ever_more_rarely():
    vents = Vents(a=100, b=100)
    vents.frozen.add("cover.b")
    ctl = DamperController(vents.hass)
    sent = []
    for t in range(0, 900, 30):
        before = len(vents.calls)
        await ctl.async_set(DEVICE, ROOMS, PLAN, 0.5, t, starting=True)
        if len(vents.calls) > before:
            sent.append(t)
    assert sent == [0, 60, 180, 420]
    assert ctl.stuck("cover.b")
    assert ctl.expected(ROOMS, PLAN, 900) == {"a": 1.0, "b": 1.0}


@pytest.mark.asyncio
async def test_an_unreachable_damper_gets_no_command_and_counts_as_last_seen():
    vents = Vents(a=100, b=0)
    ctl = DamperController(vents.hass)
    assert ctl.opening(("cover.b",)) == 0.0
    vents.gone.add("cover.b")
    assert ctl.opening(("cover.b",)) == 0.0
    await ctl.async_set(DEVICE, ROOMS, {"a": 1.0, "b": 1.0}, 0.5, 0, starting=False)
    assert vents.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("eid", "features", "target", "service"),
    [
        ("cover.v", POSITION, 0.5, "set_cover_position"),
        ("cover.v", TILT | 16 | 32, 0.5, "set_cover_tilt_position"),
        ("cover.v", 16 | 32, 0.0, "close_cover_tilt"),
        ("cover.v", 1 | 2, 0.0, "close_cover"),
        ("switch.v", 0, 0.0, "turn_off"),
    ],
)
async def test_every_kind_of_damper_gets_its_service(eid, features, target, service):
    vents = Vents()
    vents.states[eid] = [100, features]
    await DamperController(vents.hass).async_set(DEVICE, [room("a", 23.0, eid)], {"a": target}, 0.0, 0, starting=True)
    assert vents.calls == [(eid, service)]


@pytest.mark.asyncio
async def test_a_failing_call_does_not_break_the_cycle():
    vents = Vents(a=0, b=100)
    vents.hass.services.async_call = AsyncMock(side_effect=RuntimeError("offline"))
    assert not await DamperController(vents.hass).async_set(DEVICE, ROOMS, PLAN, 0.5, 0, starting=True)


# --- letting go -------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_released_damper_opens_again_even_after_a_restart():
    vents = Vents(a=100, b=100)
    ctl = DamperController(vents.hass)
    await ctl.async_set(DEVICE, ROOMS, PLAN, 0.5, 0, starting=True)
    assert ctl.dirty and ctl.get_state() == {"cover.b": 0.0}

    after = DamperController(vents.hass)
    after.load_state(ctl.get_state())
    await after.async_release({"cover.a", "cover.b"}, 10)
    assert vents.states["cover.b"][0] == 0
    await after.async_release(set(), 20)
    assert vents.states["cover.b"][0] == 100
    await after.async_release(set(), 50)
    assert after.get_state() == {}


@pytest.mark.asyncio
async def test_a_removed_damper_is_forgotten():
    ctl = DamperController(Vents().hass)
    ctl.load_state({"cover.old": 0.0})
    ctl.hass.is_running = False
    await ctl.async_release(set(), 0)
    assert ctl.get_state() == {"cover.old": 0.0}, "it may only not be there yet"
    ctl.hass.is_running = True
    await ctl.async_release(set(), 30)
    assert ctl.get_state() == {} and ctl.dirty
