"""One climate device that serves several rooms (#276).

A central furnace behind one thermostat, a zone thermostat for two rooms, an AC
in the hall or a floor heating manifold without zone valves: the same entity is
listed in several rooms, and every room wants something else from it. Each room
still plans on its own, but instead of commanding the device it hands in a vote;
this module decides once per cycle what the device does.

The rule evens out the worst deviation on both sides: the device runs for the
room furthest from its target until another room is as far past the point where
it gets uncomfortable there. The coldest room alone would overheat the room the
thermostat hangs in, an average leaves the coldest room cold.

Run timers belong to the device, not to the room that happens to lead.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field, replace

from ..const import (
    DAMPER_SHUT,
    MIN_POWER_FRACTION,
    MODE_COOLING,
    MODE_HEATING,
    MODE_IDLE,
    SHARED_BALANCE_HYSTERESIS_K,
    SHARED_CHANGEOVER_S,
    SHARED_LEAD_HYSTERESIS_K,
    SHARED_MAX_EXCESS_COOL_K,
    SHARED_MAX_EXCESS_K,
    SHARED_MIN_OFF_S,
    SHARED_MIN_RUN_S,
    SHARED_START_MARGIN_K,
    SHARED_START_MAX_MARGIN_K,
    SHARED_START_STEP_K,
    SHARED_START_WAIT_S,
)

ABSTAIN_WINDOW = "window"
ABSTAIN_OFF = "off"
ABSTAIN_SENSOR = "sensor"
ABSTAIN_PENDING = "pending"

REASON_DEMAND = "demand"
REASON_IDLE = "idle"
REASON_HELD_BACK = "held_back"
REASON_MIN_RUN = "min_run"
REASON_MIN_OFF = "min_off"
REASON_CHANGEOVER = "changeover"
REASON_PENDING = "pending"
REASON_NO_VOTE = "no_vote"
REASON_SELF_REGULATED = "self_regulated"
REASON_COMPRESSOR = "compressor"
REASON_DAMPER = "damper"


@dataclass(frozen=True)
class RoomVote:
    """What one room wants from the device this cycle. Temperatures in °C.

    ``heat_target``/``cool_target`` are what the room aims at, a pre-heat's coming target
    included. ``too_warm``/``too_cold`` is where running the device for others starts to
    bother this room; None: never on that side.
    """

    area_id: str
    mode: str
    temp: float | None = None
    heat_target: float | None = None
    cool_target: float | None = None
    too_warm: float | None = None
    too_cold: float | None = None
    power_fraction: float = 1.0
    # Why the room has no say: window, off, sensor or pending (no data yet)
    abstain: str | None = None
    # A room without a sensor of its own: the device's reading is its temperature
    self_regulated: bool = False
    # How far the room's duct is open while the device heats (cools) for the others (0-1)
    open_heating: float = 1.0
    open_cooling: float = 1.0
    # On its eco target: nobody uses the room, or somebody sleeps there
    resting: bool = False
    # Heats with its own devices from the water this thermostat calls for; they keep it from getting too warm
    fed: bool = False

    def opening(self, mode: str) -> float:
        return self.open_heating if mode == MODE_HEATING else self.open_cooling

    def shortfall(self, mode: str) -> float:
        """How far the room still is from its target on the side *mode* works on (K)."""
        target = self.heat_target if mode == MODE_HEATING else self.cool_target
        if self.temp is None or target is None:
            return 0.0
        return target - self.temp if mode == MODE_HEATING else self.temp - target

    def excess(self, mode: str) -> float | None:
        """How far *mode* has already carried the room past what is comfortable there (K)."""
        limit = self.too_warm if mode == MODE_HEATING else self.too_cold
        if self.temp is None or limit is None:
            return None
        return self.temp - limit if mode == MODE_HEATING else limit - self.temp


@dataclass(frozen=True)
class SharedDecision:
    """What the device does this cycle, and for whom."""

    mode: str
    reason: str
    lead: str | None = None
    # The room whose excess keeps the device from running for another one
    blocker: str | None = None
    # The mode the blocker is past its limit for: heating = it is too warm already
    blocked_mode: str | None = None
    power_fraction: float = 0.0
    # (heat, cool) in force for the device: the strictest among the voting rooms, whoever leads
    targets: tuple[float | None, float | None] = (None, None)
    window_open: bool = False
    force_off: bool = False
    # False: a room still waits for its first reading, the device keeps doing what it does
    send: bool = True


@dataclass
class _DeviceRun:
    mode: str = MODE_IDLE
    since: float = 0.0
    lead: str | None = None
    # The lead is a room of the group behind this master: it is gone once it wants nothing more
    lead_fed: bool = False
    # How far the warmest room already was past its limit when the run started
    start_excess: float = 0.0
    # The last run: its side and its end
    last_mode: str | None = None
    ended: float | None = None
    # Setpoint limit that keeps the thermostat running, see setpoint_bound()
    bound: float | None = None
    stalled_since: float | None = None
    tries: int = 0


@dataclass
class _Side:
    mode: str
    voters: list[RoomVote] = field(default_factory=list)
    shortfall: float = 0.0
    excess: float = 0.0
    blocker: str | None = None

    def wanted(self, running: bool) -> bool:
        if not self.voters:
            return False
        if self.excess <= 0:
            return True
        margin = SHARED_BALANCE_HYSTERESIS_K / 2
        return self.shortfall > self.excess + (-margin if running else margin)


def device_drivers(rooms: dict[str, dict]) -> dict[str, list[str]]:
    """The rooms that control each climate device; a room that only watches one is not among them (#36)."""
    drivers: dict[str, list[str]] = {}
    for area_id, room in rooms.items():
        if room.get("is_outdoor", False) or not room.get("climate_control_enabled", True):
            continue
        for device in room.get("devices", []):
            eid = device.get("entity_id")
            if eid and area_id not in drivers.setdefault(eid, []):
                drivers[eid].append(area_id)
    return drivers


class SharedDeviceArbiter:
    """Decides per shared device from the rooms' votes and keeps the device's run timers."""

    def __init__(self) -> None:
        self._runs: dict[str, _DeviceRun] = {}

    def known(self, eid: str) -> bool:
        return eid in self._runs

    def seed(self, eid: str, mode: str, since: float) -> None:
        """Take over a run that was going before the device was shared or before a restart."""
        self._runs[eid] = _DeviceRun(mode=mode, since=since)

    def prune(self, shared: Iterable[str]) -> None:
        for eid in set(self._runs) - set(shared):
            del self._runs[eid]

    def mode(self, eid: str) -> str:
        run = self._runs.get(eid)
        return run.mode if run is not None else MODE_IDLE

    def since(self, eid: str) -> float | None:
        """Start of the current run, None while idle."""
        run = self._runs.get(eid)
        return run.since if run is not None and run.mode != MODE_IDLE else None

    def decide(
        self,
        eid: str,
        votes: list[RoomVote],
        now: float,
        *,
        min_run_s: float = SHARED_MIN_RUN_S,
        min_off_s: float = SHARED_MIN_OFF_S,
    ) -> SharedDecision:
        """What the device does now."""
        run = self._runs.setdefault(eid, _DeviceRun())
        voters = [v for v in votes if v.abstain is None]
        pending = any(v.abstain == ABSTAIN_PENDING for v in votes)
        if not voters:
            if pending:
                return self._keep(run)
            window = any(v.abstain == ABSTAIN_WINDOW for v in votes)
            off = any(v.abstain == ABSTAIN_OFF for v in votes)
            self._switch(run, MODE_IDLE, now)
            return SharedDecision(MODE_IDLE, REASON_NO_VOTE, window_open=window and not off, force_off=off)

        if all(v.self_regulated for v in voters):
            return self._self_regulated(run, voters, now)
        voters, sides = self._sides(run, voters)
        wanted = [s for s in sides.values() if s.wanted(run.mode == s.mode)]
        best = max(wanted, key=lambda s: (s.shortfall - s.excess, s.mode == run.mode), default=None)
        # The room the run was for left it (window, off): nothing to hold a min run for
        orphaned = run.lead is not None and not run.lead_fed and all(v.area_id != run.lead for v in voters)
        mode, reason, held = self._timed(run, best, sides, now, 0.0 if orphaned else min_run_s, min_off_s)
        if mode == MODE_IDLE and pending and (run.mode == MODE_IDLE or sides[run.mode].excess < SHARED_MAX_EXCESS_K):
            # The room without data may still need it, unless another one is far too warm already
            return self._keep(run)
        if mode != run.mode and mode != MODE_IDLE:
            run.start_excess = sides[mode].excess
        self._switch(run, mode, now)
        decision = self._decision(run, mode, reason, voters)
        return replace(decision, blocker=held.blocker, blocked_mode=held.mode) if held is not None else decision

    def viable(self, eid: str, votes: list[RoomVote]) -> list[str]:
        """The modes some room needs more than another one is past its limit there."""
        run = self._runs.setdefault(eid, _DeviceRun())
        _, sides = self._sides(run, [v for v in votes if v.abstain is None])
        return [m for m, side in sides.items() if side.wanted(run.mode == m)]

    def _sides(self, run: _DeviceRun, voters: list[RoomVote]) -> tuple[list[RoomVote], dict[str, _Side]]:
        voters = [self._judged_by_reading(v, run.mode) if v.self_regulated else v for v in voters]
        return voters, {m: self._side(m, voters) for m in (MODE_HEATING, MODE_COOLING)}

    def withhold(self, eid: str, now: float, reason: str = REASON_COMPRESSOR) -> SharedDecision:
        """Take the run back that decide() just gave: something else keeps the device from it."""
        run = self._runs[eid]
        if run.since >= now:
            # Never started, the pause goes on from the last real run
            run.mode, run.since = MODE_IDLE, now
            run.bound, run.stalled_since, run.tries = None, None, 0
        else:
            self._switch(run, MODE_IDLE, now)
        return SharedDecision(MODE_IDLE, reason, lead=run.lead)

    @staticmethod
    def _judged_by_reading(vote: RoomVote, running: str) -> RoomVote:
        """A room without a sensor next to rooms with one: its reading decides whether it wants anything."""
        for mode in (MODE_HEATING, MODE_COOLING):
            if vote.shortfall(mode) > (0.0 if running == mode else SHARED_LEAD_HYSTERESIS_K):
                return replace(vote, mode=mode)
        return replace(vote, mode=MODE_IDLE)

    def _self_regulated(self, run: _DeviceRun, voters: list[RoomVote], now: float) -> SharedDecision:
        """No room has a sensor: the device regulates itself on the strictest target."""
        modes = {v.mode for v in voters}
        mode = MODE_HEATING if MODE_HEATING in modes else MODE_COOLING if MODE_COOLING in modes else MODE_IDLE
        self._switch(run, mode, now)
        return self._decision(run, mode, REASON_SELF_REGULATED if mode != MODE_IDLE else REASON_IDLE, voters)

    @staticmethod
    def _side(mode: str, voters: list[RoomVote]) -> _Side:
        # A room whose damper is stuck shut gets nothing from a run, its cold must not roast the others
        side = _Side(mode, [v for v in voters if v.mode == mode and v.opening(mode) >= DAMPER_SHUT])
        if side.voters:
            side.shortfall = max(v.shortfall(mode) for v in side.voters)
        for v in voters:
            excess = v.excess(mode)
            if excess is None:
                continue
            # A room behind a closed damper gets nothing more, however warm it is
            excess *= v.opening(mode)
            if excess > side.excess:
                side.excess, side.blocker = excess, v.area_id
        return side

    @staticmethod
    def _timed(
        run: _DeviceRun, best: _Side | None, sides: dict[str, _Side], now: float, min_run_s: float, min_off_s: float
    ) -> tuple[str, str, _Side | None]:
        """The wanted side after the device's min run, pause and changeover, and the side a warm (cold) room blocks."""
        wanted = best.mode if best is not None else MODE_IDLE
        if run.mode != MODE_IDLE:
            if wanted == run.mode:
                return run.mode, REASON_DEMAND, None
            max_excess = SHARED_MAX_EXCESS_COOL_K if run.mode == MODE_COOLING else SHARED_MAX_EXCESS_K
            if now - run.since < min_run_s and sides[run.mode].excess < run.start_excess + max_excess:
                return run.mode, REASON_MIN_RUN, None
            if wanted != MODE_IDLE:
                return MODE_IDLE, REASON_CHANGEOVER, None
        elif wanted != MODE_IDLE:
            if run.ended is None:
                return wanted, REASON_DEMAND, None
            paused = now - run.ended
            if run.last_mode != wanted and paused < SHARED_CHANGEOVER_S:
                return MODE_IDLE, REASON_CHANGEOVER, None
            if paused < min_off_s:
                return MODE_IDLE, REASON_MIN_OFF, None
            return wanted, REASON_DEMAND, None
        held = max((s for s in sides.values() if s.voters), key=lambda s: s.shortfall, default=None)
        if held is not None:
            return MODE_IDLE, REASON_HELD_BACK, held
        return MODE_IDLE, REASON_IDLE, None

    @staticmethod
    def _switch(run: _DeviceRun, mode: str, now: float) -> None:
        if mode == run.mode:
            return
        if run.mode != MODE_IDLE:
            run.last_mode, run.ended = run.mode, now
        run.mode, run.since = mode, now
        run.bound, run.stalled_since, run.tries = None, None, 0

    @staticmethod
    def _keep(run: _DeviceRun) -> SharedDecision:
        return SharedDecision(run.mode, REASON_PENDING, lead=run.lead, send=False)

    @staticmethod
    def _decision(run: _DeviceRun, mode: str, reason: str, voters: list[RoomVote]) -> SharedDecision:
        side = mode if mode != MODE_IDLE else MODE_COOLING if run.last_mode == MODE_COOLING else MODE_HEATING
        if mode == MODE_IDLE:
            # A setpoint for a fed room would start the thermostat again on its own
            voters = [v for v in voters if not v.fed] or voters
        candidates = [v for v in voters if v.mode == mode] or voters
        lead = max(candidates, key=lambda v: v.shortfall(side))
        current = next((v for v in candidates if v.area_id == run.lead), None)
        # Which room leads only sets the setpoint: idle keeps the last one, a run moves on for a clearly worse one
        if current is not None and (
            mode == MODE_IDLE or lead.shortfall(side) - current.shortfall(side) < SHARED_LEAD_HYSTERESIS_K
        ):
            lead = current
        run.lead, run.lead_fed = lead.area_id, lead.fed
        power = 0.0
        if mode != MODE_IDLE:
            power = lead.power_fraction if lead.mode == mode else MIN_POWER_FRACTION
        heat = max((v.heat_target for v in voters if v.heat_target is not None), default=None)
        cool = min((v.cool_target for v in voters if v.cool_target is not None), default=None)
        if heat is not None and cool is not None and heat > cool:
            # One room wants it warmer than another one cold: the side in use counts
            if side == MODE_COOLING:
                heat = cool
            else:
                cool = heat
        return SharedDecision(
            mode,
            reason,
            lead=lead.area_id,
            power_fraction=power,
            targets=(heat, cool),
        )

    def follow(self, eid: str, mode: str, votes: list[RoomVote], now: float) -> RoomVote | None:
        """The room that leads a run somebody else decided on."""
        run = self._runs.setdefault(eid, _DeviceRun())
        self._switch(run, mode, now)
        if mode == MODE_IDLE or not votes:
            return None
        lead = self._decision(run, mode, REASON_DEMAND, votes).lead
        return next(v for v in votes if v.area_id == lead)

    def idle_for(self, eid: str, now: float) -> float:
        """Seconds since the device last heated or cooled, 0 while it does."""
        run = self._runs.get(eid)
        if run is None or run.mode != MODE_IDLE:
            return 0.0
        return now - run.ended if run.ended is not None else float("inf")

    def setpoint_bound(self, eid: str, *, reading: float | None, running: bool, now: float) -> float | None:
        """Lowest heating (highest cooling) setpoint (°C) that keeps the thermostat running in this run.

        The thermostat regulates on its own sensor: a warm kitchen would stop the furnace while
        the bedroom still needs heat. Set once per run above its reading and raised in steps only
        while the thermostat stands still, so the setpoint does not chase the sensor (#642).
        """
        run = self._runs.get(eid)
        if run is None or run.mode == MODE_IDLE or reading is None:
            return run.bound if run is not None else None
        sign = 1.0 if run.mode == MODE_HEATING else -1.0
        if run.bound is None:
            run.bound = reading + sign * SHARED_START_MARGIN_K
            run.stalled_since = now
            return run.bound
        if running:
            run.stalled_since, run.tries = None, 0
            return run.bound
        if run.stalled_since is None:
            run.stalled_since = now
        elif now - run.stalled_since >= SHARED_START_WAIT_S:
            run.stalled_since = now
            run.tries += 1
            margin = min(SHARED_START_MARGIN_K + run.tries * SHARED_START_STEP_K, SHARED_START_MAX_MARGIN_K)
            wanted = reading + sign * margin
            run.bound = max(run.bound, wanted) if sign > 0 else min(run.bound, wanted)
        return run.bound
