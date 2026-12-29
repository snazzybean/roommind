"""Commands for a climate device that serves several rooms (#276).

The rooms plan on their own and hand in what they want (``RoomShare``). Once per cycle,
after all rooms, this controller asks the arbiter what the device does and sends it: one
command from all rooms' needs instead of one per room, where the last write won.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from homeassistant.util import dt as dt_util

from ..const import (
    CIRCULATE_AFTER_RUN_S,
    CLIMATE_MODE_COOL_ONLY,
    CLIMATE_MODE_HEAT_ONLY,
    COMPRESSOR_STATE_SETTLE_SECONDS,
    DAMPER_SHUT,
    DAMPER_TOLERANCE,
    DEFAULT_COMFORT_COOL,
    DEFAULT_COMFORT_HEAT,
    DEFAULT_ECO_COOL,
    DEFAULT_ECO_HEAT,
    MAX_SENSOR_STALENESS,
    MODE_COOLING,
    MODE_HEATING,
    MODE_IDLE,
    SHARED_MIN_OFF_S,
    SHARED_MIN_RUN_S,
    SHARED_SETBACK_TOLERANCE_K,
    TargetTemps,
)
from ..control.direct_valve import held_off_opening
from ..control.mpc_controller import PLAN_DT_MINUTES, MPCController, device_max_ha, infer_running_mode
from ..control.residual_heat import ac_heat_min_run_blocks, get_min_run_blocks
from ..utils.device_utils import (
    DEVICE_TYPE_AC,
    IDLE_ACTION_FAN_ONLY,
    SETPOINT_MODE_DIRECT,
    get_dampers,
    get_min_open,
    get_room_heating_system_type,
    is_ac_type,
    is_trv_type,
)
from ..utils.sensor_utils import runs_by_itself
from ..utils.temp_utils import ha_temp_to_celsius
from .ac_coil_dry_manager import CoilDryRoomResult
from .ac_dry_manager import AcDryRoomResult
from .circulation_manager import CirculationController
from .damper_manager import DamperController, DamperRoom
from .head_offset_tracker import HeadOffsetTracker
from .master_setpoint import MasterSetpoints
from .shared_device_arbiter import (
    ABSTAIN_PENDING,
    ABSTAIN_SENSOR,
    REASON_CHANGEOVER,
    REASON_COMPRESSOR,
    REASON_DAMPER,
    REASON_HELD_BACK,
    REASON_IDLE,
    REASON_SELF_REGULATED,
    RoomVote,
    SharedDecision,
    SharedDeviceArbiter,
)

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

    from .compressor_group_manager import CompressorGroupConfig, CompressorGroupManager
    from .heat_source_orchestrator import HeatSourcePlan

_LOGGER = logging.getLogger(__name__)

_NOT_RUNNING = ("off", "unavailable", "unknown")
# Not the short pause between two runs: a radiator would open for five minutes each time
_HELD_REASONS = (REASON_HELD_BACK, REASON_CHANGEOVER, REASON_COMPRESSOR)


@dataclass
class RoomShare:
    """One room's part in the devices it shares, as this cycle computed it."""

    area_id: str
    room: dict
    controller: MPCController
    targets: TargetTemps
    temp: float | None
    votes: dict[str, RoomVote]
    too_humid: bool = False
    has_sensor: bool = True


@dataclass
class SharedOutcome:
    """What the device got this cycle, for the rooms' states and the next cycle's learning."""

    decision: SharedDecision
    votes: list[RoomVote]
    # Mode the device runs in for the rooms: the decision, or the old one while its compressor's min run holds it
    running: str = MODE_IDLE
    # The mode its rooms wanted while a uniform-mode group held the device in the other one (#533)
    wanted: str | None = None
    # The outdoor unit's protection or its group's mode: (reason, until)
    protection: tuple[str, float | None] | None = None
    coil_dry: CoilDryRoomResult = field(default_factory=CoilDryRoomResult)
    ac_dry: AcDryRoomResult = field(default_factory=AcDryRoomResult)
    setback: dict[str, Any] | None = None
    # How far each room's duct is open (0-1), only rooms with a damper
    openings: dict[str, float] = field(default_factory=dict)
    # Only the fan runs, to even out the rooms
    circulating: bool = False
    # The setpoint a master got for its group's rooms instead of its own room's target (°C)
    boiler_setpoint: float | None = None

    @property
    def lead(self) -> str | None:
        return self.decision.lead


def room_vote(
    eid: str,
    *,
    room: dict,
    controller: MPCController,
    mode: str,
    power_fraction: float,
    temp: float | None,
    targets: TargetTemps,
    has_sensor: bool,
    plan: HeatSourcePlan | None = None,
    sitting_out: bool = False,
    abstain: str | None = None,
    can_cool: bool = True,
) -> RoomVote:
    """What *room* wants from the device it shares, from the plan it just made for itself."""
    device: dict = next((d for d in room.get("devices", []) if d.get("entity_id") == eid), {})
    climate_mode = room.get("climate_mode", "auto")
    heat = targets.heat if climate_mode != CLIMATE_MODE_COOL_ONLY else None
    can_cool = can_cool and is_ac_type(device)
    cool = targets.cool if climate_mode != CLIMATE_MODE_HEAT_ONLY and can_cool else None
    if plan is not None and mode == MODE_HEATING:
        # Orchestration decides per device whether the room heats with it
        command = next((c for c in plan.commands if c.entity_id == eid and c.active), None)
        mode, power_fraction = (MODE_HEATING, command.power_fraction) if command is not None else (MODE_IDLE, 0.0)
    if mode == MODE_HEATING and sitting_out and not has_sensor and climate_mode == "auto":
        # A Managed room's heating is a placeholder: the unit cools there on its own meanwhile
        mode = MODE_COOLING if cool is not None and controller.can_heat_cool()[1] else MODE_IDLE
    elif (mode == MODE_HEATING and sitting_out) or (mode == MODE_COOLING and is_trv_type(device)):
        mode, power_fraction = MODE_IDLE, 0.0
    heat_target = controller.direct_target(mode, heat) if heat is not None and not sitting_out else None
    if temp is None and abstain is None:
        abstain = ABSTAIN_SENSOR
    return RoomVote(
        area_id=room.get("area_id", "unknown"),
        mode=mode,
        temp=temp,
        heat_target=heat_target,
        cool_target=controller.direct_target(mode, cool) if cool is not None else None,
        too_warm=_comfort_limit(room, heat, cool, heating=True),
        too_cold=_comfort_limit(room, cool, heat, heating=False),
        power_fraction=power_fraction,
        abstain=abstain,
        self_regulated=not has_sensor,
        resting=_rests(room, heat, cool),
    )


def _comfort(room: dict) -> tuple[float, float]:
    return (
        float(room.get("comfort_heat", room.get("comfort_temp", DEFAULT_COMFORT_HEAT))),
        float(room.get("comfort_cool", DEFAULT_COMFORT_COOL)),
    )


def _rests(room: dict, heat: float | None, cool: float | None) -> bool:
    """The room is on its eco target, or closer to it than to its comfort target."""
    comfort_heat, comfort_cool = _comfort(room)
    eco_heat = float(room.get("eco_heat", room.get("eco_temp", DEFAULT_ECO_HEAT)))
    eco_cool = float(room.get("eco_cool", DEFAULT_ECO_COOL))
    if heat is not None and eco_heat < comfort_heat:
        return heat <= (eco_heat + comfort_heat) / 2
    return cool is not None and eco_cool > comfort_cool and cool >= (eco_cool + comfort_cool) / 2


def _comfort_limit(room: dict, target: float | None, other: float | None, *, heating: bool) -> float | None:
    """Where a room gets uncomfortable while others heat (cool).

    ``other``: its target on the far side of the band, None in a one-sided room. Not at an eco
    target: nobody asked for a cold bedroom while the living room heats, only for no heating of
    its own. Such a room counts from its comfort temperatures: one-sided a little past them, with
    a comfort band narrower than two tolerances up to that width (#728), else the band's far end.
    """
    comfort_heat, comfort_cool = _comfort(room)
    spare = min(max(2 * SHARED_SETBACK_TOLERANCE_K - (comfort_cool - comfort_heat), 0.0), SHARED_SETBACK_TOLERANCE_K)
    if heating:
        if other is not None:
            return max(min(other, comfort_cool + spare), target if target is not None else other)
        if target is None:
            return None
        return comfort_heat + SHARED_SETBACK_TOLERANCE_K if target < comfort_heat else target
    if other is not None:
        return min(max(other, comfort_heat - spare), target if target is not None else other)
    if target is None:
        return None
    return comfort_cool - SHARED_SETBACK_TOLERANCE_K if target > comfort_cool else target


class SharedDeviceController:
    """Runs every shared device from its rooms' votes."""

    def __init__(
        self,
        hass: HomeAssistant,
        *,
        compressor: CompressorGroupManager,
        head_offsets: HeadOffsetTracker,
        held_by_group: Callable[[str, str, set[str]], bool],
        group_keeps_last_mode: Callable[[str], bool],
        make_controller: Callable[..., MPCController],
        dry_coil: Callable[..., Awaitable[CoilDryRoomResult]],
        dry_air: Callable[..., Awaitable[AcDryRoomResult]],
        dampers: DamperController,
        circulation: CirculationController,
        master_setpoints: MasterSetpoints,
    ) -> None:
        self.hass = hass
        self.arbiter = SharedDeviceArbiter()
        self.outcomes: dict[str, SharedOutcome] = {}
        self._compressor = compressor
        self._head_offsets = head_offsets
        self._held_by_group = held_by_group
        self._group_keeps_last_mode = group_keeps_last_mode
        self._make_controller = make_controller
        self._dry_coil = dry_coil
        self._dry_air = dry_air
        self._dampers = dampers
        self._circulation = circulation
        self._master_setpoints = master_setpoints
        self._idle_since: dict[str, float] = {}
        self._reports_idle: set[str] = set()
        self._missing_since: dict[str, float] = {}
        self._dried_at: dict[str, float] = {}
        # The room a drying run began for
        self.dry_lead: dict[str, str] = {}

    def prune(self, shared: set[str]) -> None:
        self.arbiter.prune(shared)
        self._dampers.prune(shared)
        for eid in set(self.outcomes) - shared:
            del self.outcomes[eid]
        for since in (self._idle_since, self._dried_at):
            for eid in set(since) - shared:
                del since[eid]

    async def async_run(
        self,
        eid: str,
        shares: list[RoomShare],
        missing: dict[str, tuple[str, ...]],
        settings: dict,
        *,
        outdoor_heating_max: float,
        startup_ts: float,
        starting_up: bool,
        exclude: bool = False,
        fed: list[RoomVote] | None = None,
        group: CompressorGroupConfig | None = None,
        group_rests: bool = False,
        before_start: Callable[[str], Awaitable[None]] | None = None,
    ) -> SharedOutcome | None:
        """Decide and command one device; ``missing``: rooms whose cycle failed (and their dampers), they keep it.

        ``group``: the device is its master, ``fed`` its rooms, which heat with their own devices from
        what this thermostat calls for (#642). ``group_rests``: the group sends the idle state itself.
        ``before_start`` is awaited before a run for them is sent.
        """
        now = time.time()
        votes = [s.votes[eid] for s in shares]
        for share in shares:
            self._missing_since.pop(share.area_id, None)
        for area_id in missing:
            # A room that keeps failing must not hold a running device on for good
            waited = now - self._missing_since.setdefault(area_id, now)
            abstain = ABSTAIN_PENDING if waited < MAX_SENSOR_STALENESS else ABSTAIN_SENSOR
            votes.append(RoomVote(area_id=area_id, mode=MODE_IDLE, abstain=abstain))
        if not shares:
            return None
        device = next(d for d in shares[0].room["devices"] if d.get("entity_id") == eid)
        adopted = not self.arbiter.known(eid)
        if adopted:
            running = infer_running_mode(
                self.hass,
                {**shares[0].room, "devices": [device], "climate_mode": self._climate_mode(shares)},
                before=startup_ts,
                outdoor_heating_max=outdoor_heating_max,
            )
            if running is None and starting_up:
                return None
            self.arbiter.seed(eid, running or MODE_IDLE, now)

        rooms = [DamperRoom(s.votes[eid], get_dampers(s.room.get("devices", []), eid)) for s in shares]
        rooms += [DamperRoom(v, missing[v.area_id]) for v in votes[len(rooms) :]]
        has_dampers = any(r.dampers for r in rooms)
        min_open = get_min_open(device)
        plans: dict[str, dict[str, float]] = {}
        if has_dampers:
            plans = {m: self._dampers.plan(eid, m, rooms, min_open) for m in (MODE_HEATING, MODE_COOLING)}
            heating, cooling = (self._dampers.expected(rooms, plans[m], now) for m in (MODE_HEATING, MODE_COOLING))
            votes = [replace(v, open_heating=heating[v.area_id], open_cooling=cooling[v.area_id]) for v in votes]
        # Neither the ducts nor the fan of this device reach the rooms behind its boiler
        own_votes = votes
        fed_areas = {v.area_id for v in fed or []}
        votes = [v for v in votes if v.area_id not in fed_areas] + (fed or [])
        decision = self.arbiter.decide(
            eid,
            votes,
            now,
            min_run_s=max(group.min_run_seconds if group else 0.0, self._min_run_s(eid, device, settings)),
            min_off_s=max(group.min_off_seconds if group else 0.0, SHARED_MIN_OFF_S),
        )
        conflicts = self._compressor.conflicting_modes(
            eid, resting=self._group_keeps_last_mode(eid), group_id=group.id if group else None
        )
        before = self.outcomes.get(eid)
        outcome = SharedOutcome(decision, votes, running=self.arbiter.mode(eid))
        self.outcomes[eid] = outcome
        if not decision.send:
            outcome.circulating = before is not None and before.circulating
            return outcome
        by_area = {s.area_id: s for s in shares}
        voting = [s for s in shares if s.votes[eid].abstain is None]
        lead = by_area.get(decision.lead or "") or shares[0]
        fed_lead = next((v for v in fed or [] if v.area_id and v.area_id == decision.lead), None)
        has_sensor = any(s.has_sensor for s in voting or shares)

        if before is not None and before.ac_dry.active:
            self._dried_at[eid] = now
        reached, air = {v.area_id: 1.0 for v in own_votes}, True
        if has_dampers:
            reached = self._dampers.expected(rooms, reached, now)
            air = sum(reached.values()) >= min_open * len(rooms) - DAMPER_TOLERANCE
        outcome.circulating = self._circulation.decide(
            eid,
            [v for v in own_votes if reached[v.area_id] >= DAMPER_SHUT or v.abstain is not None],
            now,
            allowed=bool(device.get("circulate"))
            and air
            and self._fan_allowed(eid, conflicts)
            and not exclude
            and decision.mode == MODE_IDLE
            and decision.reason in (REASON_IDLE, REASON_HELD_BACK)
            and self.arbiter.idle_for(eid, now) >= CIRCULATE_AFTER_RUN_S
            # A coil still wet from drying would give the moisture back
            and now - self._dried_at.get(eid, float("-inf")) >= CIRCULATE_AFTER_RUN_S
            and self._observed(eid) in (None, MODE_IDLE)
            and not (before is not None and (before.coil_dry.active or before.ac_dry.active)),
            hour=dt_util.now().hour,
        )
        passable = True
        if has_dampers:
            humid = {s.area_id for s in voting if s.too_humid and s.room.get("ac_dry_enabled", True)}
            passable = await self._async_move_dampers(eid, outcome, rooms, plans, min_open, now, adopted, humid)
        # After the dampers: a start they hold back must not end the compressor's min run
        forced_on = self._protect(eid, outcome, now)
        decision = outcome.decision
        mode = decision.mode
        if mode == MODE_IDLE and runs_by_itself(self.hass, eid, self._reports_idle):
            self._idle_since[eid] = now
        elif mode == MODE_IDLE:
            self._idle_since.setdefault(eid, now)
        else:
            self._idle_since.pop(eid, None)

        device_room = {**lead.room, "devices": [device], "climate_mode": self._climate_mode(voting or shares)}
        excluded: set[str] = {eid} if exclude else set()
        if is_ac_type(device):
            outcome.coil_dry = await self._dry_coil(
                eid,
                device_room,
                settings,
                decision,
                forced_on=forced_on,
                conflicts=conflicts,
                exclude=excluded,
                group_rests=group_rests,
            )
            outcome.ac_dry = await self._dry_air(
                eid,
                device,
                voting,
                settings,
                decision,
                forced_on=forced_on,
                blocked=excluded
                | outcome.coil_dry.controlled_eids
                | outcome.coil_dry.resumed.keys()
                | (set() if passable else {eid}),
            )
            excluded |= outcome.coil_dry.controlled_eids | outcome.ac_dry.excluded_eids

        if outcome.circulating and eid in excluded:
            self._circulation.cancel(eid, now)
            outcome.circulating = False
        if not outcome.circulating:
            await self._circulation.async_stop(eid, now, idle=mode == MODE_IDLE, conflicts=conflicts)
        elif self._circulation.has_fan_only(eid):
            # The fan speed stays the user's: heating would run on with whatever is sent here
            device_room["devices"] = [{**device, "idle_action": IDLE_ACTION_FAN_ONLY, "idle_fan_mode": ""}]
        targets = TargetTemps(*decision.targets) if voting or fed_lead else lead.targets
        reading, action, setpoint = self.device_state(eid, self.arbiter.mode(eid))
        thermostat_runs = self.thermostat_runs(mode, reading, action, setpoint)
        boiler_setpoint: float | None = None
        for_fed = any(v.mode == mode and v.abstain is None for v in fed or [])
        if group is None:
            pass
        elif mode == MODE_IDLE or decision.reason == REASON_SELF_REGULATED:
            self._master_setpoints.rest(eid, now)
            fan_only = outcome.circulating and self._circulation.has_fan_only(eid)
            if mode == MODE_IDLE and group_rests and not fan_only:
                # The group says how its master stops, and sends it (_async_follow_fed_master)
                excluded.add(eid)
        elif not group.setpoint_from_rooms:
            boiler_setpoint = group.on_temperature if mode == MODE_HEATING else None
        else:
            calling = [v for v in votes if v.mode == mode and v.abstain is None]
            boiler_setpoint = self._master_setpoints.setpoint(
                eid, mode, calling, reading=reading, running=thermostat_runs, now=now
            )
        if group is not None and mode != MODE_IDLE and not self._heats_as_trv(eid, device, mode):
            device_room["devices"] = [{**device, "type": DEVICE_TYPE_AC, "setpoint_mode": SETPOINT_MODE_DIRECT}]
        outcome.boiler_setpoint = boiler_setpoint
        if boiler_setpoint is not None:
            device_room["devices"] = [
                {**d, "setpoint_mode": SETPOINT_MODE_DIRECT, "setpoint_offset": 0.0} for d in device_room["devices"]
            ]
            targets = (
                TargetTemps(boiler_setpoint, None if targets.cool is None else max(targets.cool, boiler_setpoint))
                if mode == MODE_HEATING
                else TargetTemps(None if targets.heat is None else min(targets.heat, boiler_setpoint), boiler_setpoint)
            )
        controller = self._make_controller(
            device_room,
            settings,
            has_external_sensor=has_sensor,
            head_offsets=self._head_offsets.for_room(fed_lead.area_id if fed_lead else lead.area_id),
            previous_mode=mode,
            mode_on_since=self.arbiter.since(eid),
            idle_since=self._idle_since.get(eid),
        )
        controller.run_shared(
            [s.controller for s in voting],
            self.arbiter.setpoint_bound(eid, reading=reading, running=thermostat_runs, now=now)
            if has_sensor and boiler_setpoint is None
            else None,
        )
        limits = self._limits(eid)
        if before_start is not None and for_fed and mode != MODE_IDLE and eid not in excluded:
            await before_start(mode)
        try:
            await controller.async_apply(
                mode,
                targets,
                power_fraction=decision.power_fraction,
                current_temp=fed_lead.temp if fed_lead else lead.temp,
                exclude_eids=excluded or None,
                heating_boost_target=limits[1],
                ac_heating_boost_target=limits[1],
                cooling_boost_target=limits[0],
                compressor_forced_on=forced_on or None,
                compressor_conflicting_modes={eid: conflicts} if conflicts else None,
                compressor_group_modes=self._group_modes(eid, voting, has_sensor),
                force_off=decision.force_off,
                window_open=decision.window_open,
                resumed=outcome.coil_dry.resumed,
            )
        except Exception:  # noqa: BLE001
            _LOGGER.warning("Shared device '%s': climate service call failed", eid, exc_info=True)
        if outcome.circulating:
            outcome.circulating = await self._circulation.async_start(eid, now)
        outcome.setback = controller.setback_display()
        if not exclude:
            self._report_to_group(eid, outcome, forced_on)
        return outcome

    def _heats_as_trv(self, eid: str, device: dict, mode: str) -> bool:
        """False for a master set up as a thermostat that has to cool, or knows heating only as a range."""
        if not is_trv_type(device):
            return True
        state = self.hass.states.get(eid)
        modes = (state.attributes.get("hvac_modes") if state is not None else None) or ["heat"]
        return mode == MODE_HEATING and ("heat" in modes or "auto" in modes)

    def _fan_allowed(self, eid: str, conflicts: frozenset[str]) -> bool:
        """Nothing in its compressor group speaks against the fan running alone."""
        if self._circulation.has_fan_only(eid) and "fan_only" in conflicts:
            return False
        return not self._compressor.check_must_stay_active(eid)

    async def _async_move_dampers(
        self,
        eid: str,
        outcome: SharedOutcome,
        rooms: list[DamperRoom],
        plans: dict[str, dict[str, float]],
        min_open: float,
        now: float,
        adopted: bool,
        humid: set[str],
    ) -> bool:
        """Dampers first, then the device; False while too few of them are open for it to run."""
        decision = outcome.decision
        observed = self._observed(eid)
        ready = True
        if outcome.circulating:
            await self._dampers.async_set(
                eid, rooms, {r.vote.area_id: 1.0 for r in rooms}, min_open, now, starting=False
            )
        elif decision.mode != MODE_IDLE:
            starting = (self.arbiter.since(eid) or 0.0) >= now and observed != decision.mode
            starting = starting and not (adopted and observed is None)
            ready = await self._dampers.async_set(eid, rooms, plans[decision.mode], min_open, now, starting=starting)
            if not ready:
                outcome.decision = self.arbiter.withhold(eid, now, REASON_DAMPER)
                outcome.running = MODE_IDLE
        else:
            self._dampers.rest(eid)
            wanting = max(
                (r.vote for r in rooms if r.vote.mode != MODE_IDLE and r.vote.abstain is None),
                key=lambda v: v.shortfall(v.mode),
                default=None,
            )
            # Also between runs: a damper that did not open keeps its room from getting the next one
            mode = observed if observed not in (None, MODE_IDLE) else wanting.mode if wanting is not None else None
            if mode is not None:
                await self._dampers.async_set(eid, rooms, plans[mode], min_open, now, starting=False)
            elif humid and self._can_dry(eid):
                rooms = [
                    replace(r, vote=replace(r.vote, mode=MODE_COOLING)) if r.vote.area_id in humid else r for r in rooms
                ]
                state = self.hass.states.get(eid)
                ready = self._dampers.enough_air(rooms, min_open)
                # Too humid does not mean it may dry: no moves for it before it does, as long as the air passes
                if not ready or (state is not None and state.state == "dry"):
                    plan = self._dampers.plan(eid, MODE_COOLING, rooms, min_open)
                    await self._dampers.async_set(eid, rooms, plan, min_open, now, starting=False)
        outcome.openings = {r.vote.area_id: self._dampers.opening(r.dampers) for r in rooms if r.dampers}
        return ready

    def _can_dry(self, eid: str) -> bool:
        state = self.hass.states.get(eid)
        return state is not None and "dry" in (state.attributes.get("hvac_modes") or [])

    @staticmethod
    def _climate_mode(shares: list[RoomShare]) -> str:
        """One-sided only when every room is."""
        modes = {s.room.get("climate_mode", "auto") for s in shares}
        return str(modes.pop()) if len(modes) == 1 else "auto"

    def _min_run_s(self, eid: str, device: dict, settings: dict) -> float:
        if self.arbiter.mode(eid) != MODE_HEATING:
            return SHARED_MIN_RUN_S
        if is_trv_type(device):
            return max(
                float(SHARED_MIN_RUN_S),
                get_min_run_blocks(get_room_heating_system_type([device]), PLAN_DT_MINUTES) * PLAN_DT_MINUTES * 60,
            )
        blocks = ac_heat_min_run_blocks([device], settings.get("compressor_groups", []), dt_minutes=PLAN_DT_MINUTES)
        return SHARED_MIN_RUN_S if blocks is None else blocks * PLAN_DT_MINUTES * 60

    def _protect(self, eid: str, outcome: SharedOutcome, now: float) -> set[str]:
        """The compressor group's timers and common mode; returns the device when it has to run on."""
        decision = outcome.decision
        if self._compressor.get_group_for_entity(eid) is None or decision.window_open or decision.force_off:
            return set()
        until: float | None = None
        if decision.mode != MODE_IDLE:
            action = "heat" if decision.mode == MODE_HEATING else "cool"
            if not self._compressor.check_can_activate(eid):
                until = now + self._compressor.min_off_left(eid)
                outcome.protection = ("min_off", until)
            elif self._held_by_group(eid, action, {eid}):
                outcome.protection = ("uniform_mode", None)
                outcome.wanted = decision.mode
            else:
                return set()
            outcome.decision = self.arbiter.withhold(eid, now)
            outcome.running = MODE_IDLE
        if not self._compressor.check_must_stay_active(eid):
            return set()
        outcome.running = self._observed(eid) or MODE_IDLE
        if outcome.protection is None:
            left = self._compressor.min_run_left(eid)
            outcome.protection = ("min_run", now + left if left > 0 else None)
        return {eid}

    def _group_modes(self, eid: str, voting: list[RoomShare], has_sensor: bool) -> dict[str, str] | None:
        """Without any room sensor a device in a uniform-mode group follows its group (#533)."""
        if has_sensor or not self._compressor.is_uniform(eid):
            return None
        if not voting or not all(
            s.room.get("climate_mode", "auto") == "auto" and all(s.controller.can_heat_cool()) for s in voting
        ):
            return None
        mode = self._compressor.managed_mode(eid)
        return {eid: mode} if mode is not None else None

    def _report_to_group(self, eid: str, outcome: SharedOutcome, forced_on: set[str]) -> None:
        if self._compressor.get_group_for_entity(eid) is None:
            return
        if eid in forced_on:
            state = self.hass.states.get(eid)
            runs = (
                (state is not None and state.state not in _NOT_RUNNING)
                or self._compressor.recently_started(eid, COMPRESSOR_STATE_SETTLE_SECONDS)
                or bool(held_off_opening(eid))
            )
        else:
            runs = (
                outcome.decision.mode != MODE_IDLE
                or eid in outcome.coil_dry.compressor_active_eids
                or eid in outcome.ac_dry.drying_eids
            )
        self._compressor.update_member(eid, runs)

    def _limits(self, eid: str) -> tuple[float | None, float | None]:
        state = self.hass.states.get(eid)
        low, high = state.attributes.get("min_temp") if state else None, device_max_ha(self.hass, state)
        return (
            ha_temp_to_celsius(self.hass, low) if low is not None else None,
            ha_temp_to_celsius(self.hass, high) if high is not None else None,
        )

    def device_state(self, eid: str, mode: str) -> tuple[float | None, str | None, float | None]:
        """(reading, hvac_action, setpoint in force), temperatures in °C."""
        state = self.hass.states.get(eid)
        if state is None or state.state in ("unavailable", "unknown"):
            return None, None, None
        attrs = state.attributes
        setpoint = attrs.get("temperature")
        if setpoint is None:
            setpoint = attrs.get(
                "target_temp_low" if mode == MODE_HEATING else "target_temp_high",
            )

        def celsius(value: Any) -> float | None:
            try:
                return ha_temp_to_celsius(self.hass, float(value)) if value is not None else None
            except (TypeError, ValueError):
                return None

        return celsius(attrs.get("current_temperature")), attrs.get("hvac_action"), celsius(setpoint)

    @staticmethod
    def thermostat_runs(mode: str, reading: float | None, action: str | None, setpoint: float | None) -> bool:
        """Whether the device really heats (cools) in this run; without hvac_action from its own reading."""
        if action is not None:
            wanted = ("heating", "preheating", "defrosting") if mode == MODE_HEATING else ("cooling",)
            return action in wanted
        if reading is None or setpoint is None:
            return True
        return reading < setpoint if mode == MODE_HEATING else reading > setpoint

    def _observed(self, eid: str) -> str | None:
        """What the device reports to be doing, None when it does not tell."""
        state = self.hass.states.get(eid)
        if state is None or state.state in ("unavailable", "unknown"):
            return None
        if state.state == "off":
            return MODE_IDLE
        action = state.attributes.get("hvac_action")
        if action in ("heating", "preheating"):
            return MODE_HEATING
        if action == "cooling":
            return MODE_COOLING
        return MODE_IDLE if action is not None else None

    def held_back(self, room: dict, eids: frozenset[str]) -> set[str]:
        """Devices the last cycle kept from running although *room* may want them, or cannot bring it anything."""
        return {
            eid
            for eid in eids
            if (o := self.outcomes.get(eid))
            and ((o.decision.mode == MODE_IDLE and o.decision.reason in _HELD_REASONS) or self.cut_off(room, eid))
        }

    def cut_off(self, room: dict, eid: str) -> bool:
        """The room sits behind a closed damper that does not open."""
        return self._dampers.cut_off(get_dampers(room.get("devices", []), eid))

    def power(self, eids: frozenset[str], mode: str) -> float:
        """Power the devices were last told to run *mode* with, 1.0 when they run on their own."""
        powers = [
            o.decision.power_fraction for eid in eids if (o := self.outcomes.get(eid)) and o.decision.mode == mode
        ]
        return max(powers, default=1.0)

    def can_cool(self, eid: str) -> bool:
        """False only for a device that says so (a furnace, a heating manifold)."""
        state = self.hass.states.get(eid)
        modes = state.attributes.get("hvac_modes") if state is not None else None
        return not modes or modes == ["off"] or not {"cool", "heat_cool", "auto"}.isdisjoint(modes)

    def delivered(self, room: dict, eids: frozenset[str]) -> str | None:
        """What the shared devices bring a room right now, for its model: None when nobody can tell.

        What they report, else what the last cycle commanded. Never the room's own wish: the
        device may run for another room, or stand still although this one wants heat.
        """
        modes: set[str] = set()
        readable = False
        for eid in eids:
            state = self.hass.states.get(eid)
            if state is None or state.state in ("unavailable", "unknown"):
                continue
            readable = True
            observed = self._observed(eid)
            mode = observed if observed is not None else self.arbiter.mode(eid)
            if self._dampers.opening(get_dampers(room.get("devices", []), eid)) < DAMPER_SHUT:
                continue
            if mode != MODE_IDLE and not self._compressor.supply_withheld(
                [eid], "heat" if mode == MODE_HEATING else "cool"
            ):
                modes.add(mode)
        if not readable or len(modes) > 1:
            return None
        return modes.pop() if modes else MODE_IDLE
