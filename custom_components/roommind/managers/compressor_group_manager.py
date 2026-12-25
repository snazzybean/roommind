"""Compressor group manager for short-cycle protection.

Prevents outdoor compressor units from short-cycling by enforcing
minimum run and off times across all indoor units sharing a compressor.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from time import monotonic, time

from ..const import (
    DEFAULT_COMPRESSOR_MIN_OFF_MINUTES,
    DEFAULT_COMPRESSOR_MIN_RUN_MINUTES,
    DEFAULT_CONFLICT_RESOLUTION,
    DEFAULT_OVERHEAT_HOLD_S,
    MASTER_OFF_MODE_OFF,
    MASTER_SETPOINT_FIXED,
    MASTER_SETPOINT_ROOMS,
    UNIFORM_SWITCH_MAX_WAIT_S,
)

_LOGGER = logging.getLogger(__name__)

# An idle uniform-mode group counts as heating/cooling this long after it last wanted to: rooms start and
# stop several times an hour, idle units would otherwise switch between off and fan with each of them (#681)
UNIFORM_LAST_MODE_HOLD_S = 1800.0

# hvac modes an indoor unit must not hold while the shared outdoor unit runs the given way (#533):
# heating takes the whole circuit, cooling shares it with dry and fan (Daikin, Pioneer, Panasonic manuals).
UNIFORM_MODE_CONFLICTS: dict[str, frozenset[str]] = {
    "heat": frozenset({"cool", "dry", "fan_only"}),
    "cool": frozenset({"heat"}),
}


@dataclass
class CompressorGroupConfig:
    """Persisted configuration for a compressor group."""

    id: str
    name: str
    members: list[str]
    min_run_seconds: float
    min_off_seconds: float
    master_entity: str = ""
    conflict_resolution: str = "heating_priority"
    action_script: str = ""
    enforce_uniform_mode: bool = False
    # The master runs only while at least this many member rooms want its action
    min_rooms: int = 1
    # A wanted switch must hold this long before the master follows: on (start delay), off (run-on)
    start_delay_seconds: float = 0.0
    run_on_seconds: float = 0.0
    # Climate master only: setpoint when heating, setpoint when off, and whether off keeps its heat mode
    setpoint_source: str = MASTER_SETPOINT_FIXED
    on_temperature: float | None = None
    off_temperature: float | None = None
    off_mode: str = MASTER_OFF_MODE_OFF
    # Overheat protection (boiler): when the last rooms stop, the master switches off at once (no
    # run-on) and their valves stay open this long, so the boiler can hand its heat on
    overheat_protection: bool = False
    overheat_hold_seconds: float = float(DEFAULT_OVERHEAT_HOLD_S)

    @property
    def master_domain(self) -> str:
        """Domain of the master entity ("" without one)."""
        return self.master_entity.split(".", 1)[0] if self.master_entity else ""

    @property
    def setpoint_from_rooms(self) -> bool:
        return self.setpoint_source == MASTER_SETPOINT_ROOMS and self.master_domain == "climate"

    @property
    def sends_setpoint(self) -> bool:
        """Whether heating sets the master's setpoint; only then its off temperature counts."""
        return self.setpoint_from_rooms or self.on_temperature is not None

    @property
    def rests_on_setpoint(self) -> bool:
        return self.sends_setpoint and self.off_temperature is not None


@dataclass
class CompressorGroupState:
    """In-memory runtime state for a compressor group."""

    active_members: set[str] = field(default_factory=set)
    compressor_on_since: float | None = None
    compressor_off_since: float | None = None
    master_action: str | None = None
    # What the members' rooms ask for, before the master guard and command (#533)
    desired_action: str | None = None
    # The room the master hangs in is too warm to heat for the members (#642)
    held_back: bool = False
    # The way the outdoor unit last ran or was wanted to: units resting in it may restart any time
    last_mode_action: str | None = None
    # When it last did (monotonic)
    last_mode_at: float | None = None
    # A switch to this action waiting for members in the other mode, since (monotonic)
    switch_wait_action: str | None = None
    switch_wait_since: float | None = None
    # Members the group stopped waiting for, with the mode they kept (a unit RoomMind may not touch)
    switch_ignored: dict[str, str] = field(default_factory=dict)
    # Uniform-mode group whose master can't be read: its applied mode is not trusted meanwhile
    master_unreadable: bool = False
    master_on_since: float | None = None
    master_off_since: float | None = None
    member_started_at: dict[str, float] = field(default_factory=dict)
    # The last heat or cool the master was really sent (in memory, None after a restart)
    master_last_active: str | None = None
    # Start delay / run-on: the action the rooms want, and since when (monotonic)
    delay_wanted: str | None = None
    delay_wanted_since: float | None = None
    # Overheat protection: rooms that stopped this cycle while the master heated (left as they are
    # until the master decides), the last rooms waiting for the master to stop (valves open, until
    # a monotonic deadline), and rooms whose valves stay open after it stopped, until (monotonic,
    # wall clock). overheat_changed asks for a refresh, so the valves follow the decision at once.
    overheat_new: set[str] = field(default_factory=set)
    overheat_pending: dict[str, float] = field(default_factory=dict)
    overheat_hold: dict[str, tuple[float, float]] = field(default_factory=dict)
    overheat_changed: bool = False


class CompressorGroupManager:
    """Manage compressor groups and enforce min-run/min-off constraints."""

    def __init__(self) -> None:
        self._groups: dict[str, CompressorGroupConfig] = {}
        self._states: dict[str, CompressorGroupState] = {}
        self._entity_to_group: dict[str, str] = {}

    def load_groups(self, groups: list[dict]) -> None:
        """Load groups from settings. Preserve state for unchanged groups."""
        new_groups: dict[str, CompressorGroupConfig] = {}
        new_entity_map: dict[str, str] = {}
        for g in groups:
            gid = g["id"]
            new_groups[gid] = CompressorGroupConfig(
                id=gid,
                name=g.get("name", ""),
                members=g.get("members", []),
                min_run_seconds=g.get("min_run_minutes", DEFAULT_COMPRESSOR_MIN_RUN_MINUTES) * 60,
                min_off_seconds=g.get("min_off_minutes", DEFAULT_COMPRESSOR_MIN_OFF_MINUTES) * 60,
                master_entity=g.get("master_entity", ""),
                conflict_resolution=g.get("conflict_resolution", DEFAULT_CONFLICT_RESOLUTION),
                action_script=g.get("action_script", ""),
                enforce_uniform_mode=g.get("enforce_uniform_mode", False),
                min_rooms=max(1, int(g.get("min_rooms", 1) or 1)),
                start_delay_seconds=float(g.get("start_delay_seconds", 0) or 0),
                run_on_seconds=float(g.get("run_on_seconds", 0) or 0),
                setpoint_source=g.get("setpoint_source") or MASTER_SETPOINT_FIXED,
                on_temperature=g.get("on_temperature"),
                off_temperature=g.get("off_temperature"),
                off_mode=g.get("off_mode", MASTER_OFF_MODE_OFF) or MASTER_OFF_MODE_OFF,
                overheat_protection=bool(g.get("overheat_protection", False)),
                overheat_hold_seconds=float(g.get("overheat_hold_seconds", DEFAULT_OVERHEAT_HOLD_S) or 0),
            )
            for eid in g.get("members", []):
                new_entity_map[eid] = gid
            if gid not in self._states:
                self._states[gid] = CompressorGroupState()
            else:
                state = self._states[gid]
                state.active_members &= set(g.get("members", []))
                for stale in set(state.member_started_at) - state.active_members:
                    del state.member_started_at[stale]
                if not g.get("overheat_protection", False):
                    state.overheat_new.clear()
                    state.overheat_pending.clear()
                    state.overheat_hold.clear()
        # Remove state for deleted groups
        for old_id in list(self._states):
            if old_id not in new_groups:
                del self._states[old_id]
        self._groups = new_groups
        self._entity_to_group = new_entity_map

    def check_can_activate(self, entity_id: str) -> bool:
        """Can this entity be turned on?

        Returns False if the entity's compressor group is in min-off phase
        (compressor recently turned off and hasn't waited long enough).
        Returns True if entity is not in any group.
        """
        group_id = self._entity_to_group.get(entity_id)
        if group_id is None:
            return True
        state = self._states[group_id]
        if state.active_members:
            return True  # Compressor already running, can join
        if state.compressor_off_since is None:
            return True  # No known off time (e.g. after restart)
        elapsed = monotonic() - state.compressor_off_since
        return elapsed >= self._groups[group_id].min_off_seconds

    def check_must_stay_active(self, entity_id: str) -> bool:
        """Must this entity stay active?

        Returns True if this is the last active member in its group
        AND the compressor hasn't run long enough (min-run not reached).
        Returns False if entity is not in any group.
        """
        group_id = self._entity_to_group.get(entity_id)
        if group_id is None:
            return False
        state = self._states[group_id]
        if entity_id not in state.active_members:
            return False  # Not active, doesn't need to stay active
        if len(state.active_members) > 1:
            return False  # Other members still active, this one can turn off
        if state.compressor_on_since is None:
            return False  # No known on time (e.g. after restart)
        elapsed = monotonic() - state.compressor_on_since
        return elapsed < self._groups[group_id].min_run_seconds

    def min_run_left(self, entity_id: str) -> float:
        """Seconds until the group's compressor may stop (0 when not running or unknown)."""
        group_id = self._entity_to_group.get(entity_id)
        if group_id is None:
            return 0.0
        on_since = self._states[group_id].compressor_on_since
        if on_since is None:
            return 0.0
        return max(0.0, self._groups[group_id].min_run_seconds - (monotonic() - on_since))

    def min_off_left(self, entity_id: str) -> float:
        """Seconds until the group's compressor may start again (0 when running or unknown)."""
        group_id = self._entity_to_group.get(entity_id)
        if group_id is None:
            return 0.0
        state = self._states[group_id]
        if state.active_members or state.compressor_off_since is None:
            return 0.0
        return max(0.0, self._groups[group_id].min_off_seconds - (monotonic() - state.compressor_off_since))

    def update_member(self, entity_id: str, is_active: bool) -> None:
        """Update tracking after commands are sent."""
        group_id = self._entity_to_group.get(entity_id)
        if group_id is None:
            return
        state = self._states[group_id]
        was_running = len(state.active_members) > 0
        if is_active:
            if entity_id not in state.active_members:
                state.member_started_at[entity_id] = monotonic()
            state.active_members.add(entity_id)
        else:
            state.active_members.discard(entity_id)
            state.member_started_at.pop(entity_id, None)
        is_running = len(state.active_members) > 0
        # Track transitions
        if not was_running and is_running:
            state.compressor_on_since = monotonic()
            state.compressor_off_since = None
        elif was_running and not is_running:
            state.compressor_off_since = monotonic()
            state.compressor_on_since = None

    def is_only_active(self, entity_id: str) -> bool:
        """Whether nothing else in its group runs right now."""
        state = self._states.get(self._entity_to_group.get(entity_id, ""))
        return state is not None and state.active_members == {entity_id}

    def recently_started(self, entity_id: str, within_seconds: float) -> bool:
        """True if this member was marked active less than *within_seconds* ago.

        Devices report their new state with a delay (polling integrations), so
        an "off" reading right after a start is not a manual switch-off.
        """
        group_id = self._entity_to_group.get(entity_id)
        if group_id is None:
            return False
        started = self._states[group_id].member_started_at.get(entity_id)
        return started is not None and monotonic() - started < within_seconds

    def get_group_for_entity(self, entity_id: str) -> str | None:
        """Return group ID for an entity, or None."""
        return self._entity_to_group.get(entity_id)

    def is_compressor_running(self, group_id: str) -> bool:
        """True if any member in the group is active."""
        state = self._states.get(group_id)
        return bool(state and state.active_members)

    def get_groups(self) -> dict[str, CompressorGroupConfig]:
        """Return all group configs."""
        return self._groups

    def get_state(self, group_id: str) -> CompressorGroupState | None:
        """Return runtime state for a group."""
        return self._states.get(group_id)

    def get_enforced_action(self, entity_id: str) -> str | None:
        """Return the group's resolved action if uniform mode is enforced, else None."""
        gid = self._entity_to_group.get(entity_id)
        if gid is None:
            return None
        group = self._groups.get(gid)
        if group is None or not group.enforce_uniform_mode:
            return None
        state = self._states.get(gid)
        if state is None or state.master_unreadable:
            return None
        return state.master_action

    def is_uniform(self, entity_id: str) -> bool:
        """Whether the entity belongs to a group with "All in the same mode"."""
        gid = self._entity_to_group.get(entity_id)
        group = self._groups.get(gid) if gid is not None else None
        return group is not None and group.enforce_uniform_mode

    def group_mode(self, entity_id: str, *, resting: bool = True, group_id: str | None = None) -> str | None:
        """The way a uniform-mode group runs or turns to (heat/cool), None without one (#533).

        ``group_id``: the group ``entity_id`` is the main device of, when it is no member itself.
        """
        gid = self._entity_to_group.get(entity_id, group_id)
        group = self._groups.get(gid) if gid is not None else None
        state = self._states.get(gid) if gid is not None else None
        if group is None or state is None or not group.enforce_uniform_mode:
            return None
        applied = None if state.master_unreadable else state.master_action
        for action in (state.desired_action, applied, state.last_mode_action if resting else None):
            if action in UNIFORM_MODE_CONFLICTS:
                return action
        return None

    def managed_mode(self, entity_id: str) -> str | None:
        """What a Managed auto room's unit runs in a uniform-mode group (#533).

        The applied mode once the group runs; "off" while it turns to the other way (no direct
        reversal next to an outdoor unit still in the old mode); None while the group is idle,
        so the room keeps its own way (heat_cool or by the unit's reading).
        """
        gid = self._entity_to_group.get(entity_id)
        group = self._groups.get(gid) if gid is not None else None
        state = self._states.get(gid) if gid is not None else None
        if group is None or state is None or not group.enforce_uniform_mode:
            return None
        applied = state.master_action if not state.master_unreadable else None
        applied = applied if applied in UNIFORM_MODE_CONFLICTS else None
        desired = state.desired_action if state.desired_action in UNIFORM_MODE_CONFLICTS else None
        if desired is not None and desired != applied:
            return "off"
        return applied

    def conflicting_modes(self, entity_id: str, *, resting: bool = True, group_id: str | None = None) -> frozenset[str]:
        """hvac modes a member must not hold while its uniform-mode group runs or turns the other way (#533).

        The wanted action counts before the applied one: a master that refuses the switch while
        a unit still sits in the old mode, or waits out its min off, must not keep that unit there.
        For units at rest (``resting``) an idle group keeps the way it last ran, since it may start
        that way again; a room that wants to run is judged without it.
        """
        return UNIFORM_MODE_CONFLICTS.get(
            self.group_mode(entity_id, resting=resting, group_id=group_id) or "", frozenset()
        )

    def switch_wait_over(self, group_id: str, action: str) -> bool:
        """Whether a switch to ``action`` has waited long enough for members in the other mode (#533)."""
        state = self._states.get(group_id)
        group = self._groups.get(group_id)
        if state is None or group is None:
            return True
        if state.switch_wait_action != action or state.switch_wait_since is None:
            state.switch_wait_action = action
            state.switch_wait_since = monotonic()
        return monotonic() - state.switch_wait_since >= UNIFORM_SWITCH_MAX_WAIT_S

    def clear_switch_wait(self, group_id: str) -> None:
        """No member in the other mode any more: a later switch waits afresh."""
        state = self._states.get(group_id)
        if state is not None:
            state.switch_wait_action = None
            state.switch_wait_since = None

    def note_master_readable(self, group_id: str, readable: bool) -> None:
        """A master that can't be read: no stale wish, and a uniform-mode group follows its members.

        The applied action and its min run/off timers stay, so the master guard holds on its return.
        """
        state = self._states.get(group_id)
        group = self._groups.get(group_id)
        if state is None or group is None:
            return
        if not readable:
            state.desired_action = None
            self._drop_overheat_waiting(state)
            # A start delay or run-on counts only while the master can follow it
            self.clear_delay(group_id)
        state.master_unreadable = not readable and group.enforce_uniform_mode

    def seed_last_mode(self, group_id: str, action: str) -> None:
        """After a restart: the way the group ran before, read from its devices."""
        state = self._states.get(group_id)
        if state is not None and state.last_mode_action is None and action in UNIFORM_MODE_CONFLICTS:
            state.last_mode_action = action
            state.last_mode_at = monotonic()

    def last_mode_recent(self, group_id: str) -> bool:
        """Whether the group ran or wanted its last mode within ``UNIFORM_LAST_MODE_HOLD_S`` (#681)."""
        state = self._states.get(group_id)
        return (
            state is not None
            and state.last_mode_at is not None
            and monotonic() - state.last_mode_at < UNIFORM_LAST_MODE_HOLD_S
        )

    def delayed_action(self, group_id: str, wanted: str) -> tuple[str, float]:
        """Apply the group's start delay and run-on to the action the rooms want.

        Returns the action the master follows now and the seconds until a held-back
        switch is due (0 when none waits). A switch to an active action waits the start
        delay, a switch to idle the run-on; a wish that returns to the applied action
        within the wait switches nothing. Without a known applied action (startup) the
        wish applies at once.
        """
        group = self._groups.get(group_id)
        state = self._states.get(group_id)
        if group is None or state is None:
            return wanted, 0.0
        now = monotonic()
        if wanted != state.delay_wanted:
            state.delay_wanted = wanted
            state.delay_wanted_since = now
        applied = state.master_action
        if applied is None or wanted == applied:
            return wanted, 0.0
        delay = self._delay_seconds(group, wanted)
        since = state.delay_wanted_since if state.delay_wanted_since is not None else now
        left = delay - (now - since)
        if left <= 0:
            return wanted, 0.0
        return applied, left

    @staticmethod
    def _delay_seconds(group: CompressorGroupConfig, wanted: str) -> float:
        """Start delay for a switch on, run-on for a switch off; overheat protection replaces the run-on."""
        if wanted != "idle":
            return group.start_delay_seconds
        return 0.0 if group.overheat_protection else group.run_on_seconds

    def overheat_group(self, entity_ids: Iterable[str]) -> str | None:
        """The group with overheat protection one of these units belongs to, else None."""
        for eid in entity_ids:
            gid = self._entity_to_group.get(eid)
            group = self._groups.get(gid) if gid is not None else None
            if group is not None and group.overheat_protection:
                return gid
        return None

    def room_overheat_hold(
        self, group_id: str, area_id: str, *, was_heating: bool, heating: bool
    ) -> tuple[str, float | None] | None:
        """What overheat protection does with a room's valves in this group this cycle.

        None: nothing, the room runs as usual. ``("wait", None)``: the room stopped while the
        master heated, its valves stay as they are until the master decides (only the last
        rooms are held). ``("open", None)``: one of the last rooms, the valves stay open until
        the master stops. ``("open", until)``: the master stopped, the valves stay open until the
        wall-clock ``until``. A room heating again, or the master heating again, ends it.
        """
        group = self._groups.get(group_id)
        state = self._states.get(group_id)
        if group is None or state is None or not group.overheat_protection:
            return None
        if heating:
            self._drop_room_overheat(state, area_id)
            return None
        now = monotonic()
        hold = state.overheat_hold.get(area_id)
        if hold is not None:
            if now < hold[0] and state.master_action != "heat":
                return ("open", hold[1])
            del state.overheat_hold[area_id]
            return None
        deadline = state.overheat_pending.get(area_id)
        if deadline is not None:
            if now < deadline and state.master_action == "heat":
                return ("open", None)
            # The master did not stop in time (no off mode, a failed call, a skipped cycle)
            del state.overheat_pending[area_id]
            return None
        if area_id in state.overheat_new or (was_heating and state.master_action == "heat"):
            state.overheat_new.add(area_id)
            return ("wait", None)
        return None

    @staticmethod
    def _drop_room_overheat(state: CompressorGroupState, area_id: str) -> None:
        state.overheat_new.discard(area_id)
        state.overheat_pending.pop(area_id, None)
        state.overheat_hold.pop(area_id, None)

    @staticmethod
    def _drop_overheat_waiting(state: CompressorGroupState) -> None:
        if state.overheat_new or state.overheat_pending:
            state.overheat_changed = True
        state.overheat_new.clear()
        state.overheat_pending.clear()

    def note_overheat_wish(self, group_id: str, action: str) -> None:
        """The master's decision for the rooms that stopped this cycle.

        Others still want heat: they close as usual. Nobody does: they are the last rooms and
        keep their valves open until the master stops, at most the master's remaining minimum
        run plus the hold time.
        """
        group = self._groups.get(group_id)
        state = self._states.get(group_id)
        if group is None or state is None:
            return
        if action != "idle":
            self._drop_overheat_waiting(state)
            return
        if not state.overheat_new:
            return
        now = monotonic()
        run_left = 0.0
        if state.master_on_since is not None:
            run_left = max(0.0, group.min_run_seconds - (now - state.master_on_since))
        for area_id in state.overheat_new:
            state.overheat_pending[area_id] = now + run_left + group.overheat_hold_seconds
        state.overheat_new.clear()
        state.overheat_changed = True

    def end_overheat_cycle(self, group_id: str) -> bool:
        """After the master's turn: forget undecided rooms; whether the valves need a refresh now."""
        state = self._states.get(group_id)
        if state is None:
            return False
        if state.overheat_new:
            # The master's turn ended before a decision: the rooms close as usual
            state.overheat_new.clear()
            state.overheat_changed = True
        changed, state.overheat_changed = state.overheat_changed, False
        return changed

    def clear_overheat(self, group_id: str) -> None:
        """Climate control off (or no master to decide): nothing is held open."""
        state = self._states.get(group_id)
        if state is not None:
            self._drop_overheat_waiting(state)
            state.overheat_hold.clear()
            state.overheat_changed = False

    def overheat_hold_left(self, group_id: str) -> float:
        """Seconds until the group's next valve hold or wait for the master ends (0 without one)."""
        state = self._states.get(group_id)
        if state is None:
            return 0.0
        ends = [until for until, _ in state.overheat_hold.values()] + list(state.overheat_pending.values())
        if not ends:
            return 0.0
        return max(0.0, min(ends) - monotonic())

    def supply_withheld(self, entity_ids: Iterable[str], action: str) -> bool:
        """Whether rooms needed or a start delay keeps the master from *action* for all these units.

        Only groups using those options count, or whose master the room it hangs in holds back: when every unit that should bring the room heat or
        cooling waits for such a master, the room gets none of it.
        """
        eids = list(entity_ids)
        for eid in eids:
            gid = self._entity_to_group.get(eid)
            group = self._groups.get(gid) if gid is not None else None
            state = self._states.get(gid) if gid is not None else None
            if group is None or state is None or not (group.master_entity or group.action_script):
                return False
            if group.min_rooms <= 1 and group.start_delay_seconds <= 0 and not state.held_back:
                return False
            # Not judged this cycle (startup, master unreadable, climate control off): unknown
            if state.desired_action is None or state.master_action is None or state.master_action == action:
                return False
        return bool(eids)

    def clear_delay(self, group_id: str) -> None:
        """Forget a pending start delay or run-on: a wish after a pause waits afresh."""
        state = self._states.get(group_id)
        if state is not None:
            state.delay_wanted = None
            state.delay_wanted_since = None

    def delay_pending(self, group_id: str) -> tuple[str, float] | None:
        """The switch a start delay or run-on holds back and its seconds left, else None."""
        group = self._groups.get(group_id)
        state = self._states.get(group_id)
        if group is None or state is None or state.delay_wanted is None or state.delay_wanted_since is None:
            return None
        if state.master_action is None or state.delay_wanted == state.master_action:
            return None
        delay = self._delay_seconds(group, state.delay_wanted)
        left = delay - (monotonic() - state.delay_wanted_since)
        return (state.delay_wanted, left) if left > 0 else None

    def check_master_can_switch(self, group_id: str, new_action: str) -> bool:
        """Check if the master device is allowed to switch to *new_action*.

        Enforces min-run (must stay active long enough) and min-off (must stay
        off long enough) timing constraints, mirroring the member-level guards.
        """
        state = self._states.get(group_id)
        if state is None:
            return True
        group = self._groups.get(group_id)
        if group is None:
            return True
        prev = state.master_action
        if prev == new_action:
            return True  # no transition

        # Min-run: master is active and hasn't run long enough
        if prev is not None and prev != "idle" and new_action == "idle":
            if state.master_on_since is not None:
                elapsed = monotonic() - state.master_on_since
                if elapsed < group.min_run_seconds:
                    return False

        # Min-off: master is idle and hasn't been off long enough
        if (prev is None or prev == "idle") and new_action != "idle":
            if state.master_off_since is not None:
                elapsed = monotonic() - state.master_off_since
                if elapsed < group.min_off_seconds:
                    return False

        return True

    def set_desired_action(self, group_id: str, action: str | None) -> None:
        """Record the action the member rooms ask for this cycle, whether or not the master follows yet."""
        state = self._states.get(group_id)
        if state is not None:
            state.desired_action = action
            if action in UNIFORM_MODE_CONFLICTS:
                state.last_mode_action = action
                state.last_mode_at = monotonic()

    def set_held_back(self, group_id: str, held_back: bool) -> None:
        state = self._states.get(group_id)
        if state is not None:
            state.held_back = held_back

    def set_master_action(self, group_id: str, action: str) -> None:
        """Record the master entity's resolved action after commands are sent."""
        state = self._states.get(group_id)
        if state is None:
            return
        prev = state.master_action
        state.master_action = action
        if action != prev:
            state.switch_wait_action = None
            state.switch_wait_since = None
        if action in UNIFORM_MODE_CONFLICTS:
            state.last_mode_action = action
            state.master_last_active = action
        if action in UNIFORM_MODE_CONFLICTS or prev in UNIFORM_MODE_CONFLICTS:
            state.last_mode_at = monotonic()
        group = self._groups.get(group_id)
        if group is not None and group.overheat_protection:
            if prev == "heat" and action == "idle":
                # The master stopped heating: the rooms that stopped last keep their valves open a while
                now = monotonic()
                for area_id in state.overheat_new | set(state.overheat_pending):
                    state.overheat_hold[area_id] = (
                        now + group.overheat_hold_seconds,
                        time() + group.overheat_hold_seconds,
                    )
                state.overheat_new.clear()
                state.overheat_pending.clear()
                state.overheat_changed = bool(state.overheat_hold)
            elif action == "heat" and prev != "heat" and state.overheat_hold:
                # Heating again for another room: the held valves close while it fires
                state.overheat_hold.clear()
                state.overheat_changed = True
        if action != "idle" and (prev is None or prev == "idle"):
            state.master_on_since = monotonic()
            state.master_off_since = None
        elif action == "idle" and prev is not None and prev != "idle":
            state.master_on_since = None
            state.master_off_since = monotonic()


def resolve_master_action(
    room_modes: list[str],
    conflict_resolution: str,
    outdoor_temp: float | None,
    outdoor_heating_max: float,
    min_rooms: int = 1,
) -> str:
    """Determine master entity action from aggregate room modes.

    A side counts only when at least *min_rooms* rooms want it.
    Returns "heat", "cool", or "idle".
    """
    n_heating = sum(1 for m in room_modes if m == "heating")
    n_cooling = sum(1 for m in room_modes if m == "cooling")
    if n_heating < min_rooms:
        n_heating = 0
    if n_cooling < min_rooms:
        n_cooling = 0

    if n_heating == 0 and n_cooling == 0:
        return "idle"
    if n_heating > 0 and n_cooling == 0:
        return "heat"
    if n_cooling > 0 and n_heating == 0:
        return "cool"

    # Conflict: both heating and cooling rooms exist
    if conflict_resolution == "cooling_priority":
        return "cool"
    if conflict_resolution == "majority":
        if n_cooling > n_heating:
            return "cool"
        return "heat"  # heating wins on tie (frost-safe)
    if conflict_resolution == "outdoor_temp":
        if outdoor_temp is None:
            return "heat"  # no sensor → frost-safe fallback
        return "heat" if outdoor_temp <= outdoor_heating_max else "cool"
    # Default: heating_priority
    return "heat"
