"""Schedule utilities for resolving future target temperatures."""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

from homeassistant.util import dt as dt_util

from ..const import (
    CLIMATE_MODE_COOL_ONLY,
    CLIMATE_MODE_HEAT_ONLY,
    DEFAULT_COMFORT_COOL,
    DEFAULT_COMFORT_HEAT,
    DEFAULT_ECO_COOL,
    DEFAULT_ECO_HEAT,
    DEFAULT_OVERRIDE_DURATION_MINUTES,
    MAX_OVERRIDE_DURATION_MINUTES,
    MAX_TARGET_TEMP,
    MIN_OVERRIDE_DURATION_MINUTES,
    MIN_TARGET_TEMP,
    OVERRIDE_BOOST,
    OVERRIDE_DURATION_MINUTES,
    OVERRIDE_DURATION_PERMANENT,
    OVERRIDE_ECO,
    PRESENCE_OVERRIDE_PAUSE,
    SCHEDULE_UNREADABLE_HOLD_HOURS,
    TargetTemps,
    has_override,
    is_override_active,
    is_override_off,
    presence_override_mode,
)
from .price_utils import PriceSignal, apply_price_shift

_LOGGER = logging.getLogger(__name__)


def find_active_block(schedule_blocks: dict, ts: float) -> dict[str, Any] | None:
    """Find the schedule block active at the given timestamp.

    Returns the block's ``data`` dict, or None if no block matches.
    Caller must check ``schedule_blocks is None`` before calling.
    """
    dt = dt_util.as_local(datetime.fromtimestamp(ts, tz=UTC))
    day_name = WEEKDAYS[dt.weekday()]
    current_time = dt.time()
    day_blocks = schedule_blocks.get(day_name, [])
    for block in day_blocks:
        from_raw = block.get("from", "00:00:00")
        to_raw = block.get("to", "00:00:00")
        from_time = from_raw if hasattr(from_raw, "hour") else datetime.strptime(str(from_raw), "%H:%M:%S").time()
        to_time = to_raw if hasattr(to_raw, "hour") else datetime.strptime(str(to_raw), "%H:%M:%S").time()
        if from_time <= current_time < to_time:
            return dict(block.get("data", {}))
    return None


def sanitize_block_temp(
    raw: Any,
    converter: Callable[[float], float] | None = None,
) -> float | None:
    """Convert a schedule block temperature to °C, or None if unusable.

    Schedule blocks are free-form YAML, so a typo (110 instead of 11) reaches us
    unchecked and would be heated against for hours (#395). Values outside
    ``MIN_TARGET_TEMP``..``MAX_TARGET_TEMP`` are rejected so the caller can fall
    back to comfort/eco.

    The range check runs *after* ``converter``, so the bounds always apply to
    Celsius regardless of the HA display unit (on a °F system the accepted
    window is 41–95 °F).
    """
    try:
        val = float(raw)
    except (ValueError, TypeError):
        return None
    if converter is not None:
        val = converter(val)
    # Negated comparison also rejects NaN, which would pass `MIN <= v <= MAX`.
    if not MIN_TARGET_TEMP <= val <= MAX_TARGET_TEMP:
        return None
    return val


# Weekday order used when reporting rejected blocks, so the panel lists them
# in calendar order rather than dict insertion order.
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")

# Block data keys that carry a target temperature.
_BLOCK_TEMP_FIELDS = ("temperature", "heat_temperature", "cool_temperature")


def find_rejected_block_temps(
    schedule_blocks: dict | None,
    converter: Callable[[float], float] | None = None,
) -> list[dict[str, Any]]:
    """Scan *every* block of a schedule for temperatures the resolver would drop.

    ``sanitize_block_temp`` only sees the block that is running right now, so a
    typo in a block scheduled for 03:00 stays invisible until it fires (#395).
    This walks the whole week so the panel can surface it at any time of day.

    Returns one entry per rejected value, each with ``day``, ``from``, ``field``
    and the offending ``value`` as a string (it may not be numeric at all).
    Only values that are present but unusable are reported — an absent field is
    not a problem, it simply falls back to comfort.
    """
    if not schedule_blocks:
        return []

    rejected: list[dict[str, Any]] = []
    for day in WEEKDAYS:
        for block in schedule_blocks.get(day, []) or []:
            data = block.get("data") or {}
            for field in _BLOCK_TEMP_FIELDS:
                raw = data.get(field)
                if raw is None or sanitize_block_temp(raw, converter) is not None:
                    continue
                rejected.append(
                    {
                        "day": day,
                        "from": str(block.get("from", "")),
                        "field": field,
                        "value": str(raw),
                    }
                )
    return rejected


def override_preset_band(room: dict, override_type: str) -> tuple[float, float]:
    """Return the (heat, cool) band a boost/eco override stands for.

    Both presets are bands in auto rooms, never a single point: collapsing eco
    to ``eco_heat`` on both sides makes an AC cool toward the heating target (#284).
    """
    if override_type == OVERRIDE_ECO:
        return (
            room.get("eco_heat", room.get("eco_temp", DEFAULT_ECO_HEAT)),
            room.get("eco_cool", DEFAULT_ECO_COOL),
        )
    return (
        room.get("comfort_heat", room.get("comfort_temp", DEFAULT_COMFORT_HEAT)),
        room.get("comfort_cool", DEFAULT_COMFORT_COOL),
    )


def mask_override_band(heat: float | None, cool: float | None, climate_mode: str) -> tuple[float | None, float | None]:
    """Drop the side a heat_only/cool_only room cannot act on."""
    if climate_mode == CLIMATE_MODE_HEAT_ONLY:
        return heat, None
    if climate_mode == CLIMATE_MODE_COOL_ONLY:
        return None, cool
    return heat, cool


def band_in_force(room: dict, live: dict) -> tuple[float | None, float | None]:
    """The (heat, cool) band a room is held at: its active override, else the targets resolved last cycle.

    Mold prevention is taken off again (not part of the user's band). Falls back to
    the comfort band when no live targets exist yet or the room is forced off.
    """
    if is_override_active(room) and not is_override_off(room):
        return room.get("override_heat"), room.get("override_cool")
    heat = live.get("heat_target")
    cool = live.get("cool_target")
    if heat is None and cool is None:
        return override_preset_band(room, OVERRIDE_BOOST)
    return without_temporary_shifts(heat, cool, live)


def without_temporary_shifts(heat: float | None, cool: float | None, live: dict) -> tuple[float | None, float | None]:
    """Live targets without mold prevention and the electricity price shift: neither is part of
    the user's band, a slider or wall display mirroring them would echo them back as an override."""
    if heat is not None:
        heat -= live.get("price_shift_heat") or 0
        if live.get("mold_prevention_active"):
            heat -= live.get("mold_prevention_delta") or 0
    if cool is not None:
        cool -= live.get("price_shift_cool") or 0
    return heat, cool


def set_band_sides(
    band: tuple[float | None, float | None], heat: float | None, cool: float | None, climate_mode: str
) -> tuple[float | None, float | None] | None:
    """*band* with the given sides (°C, None = unchanged) set within the target bounds.

    A side the room's climate mode does not use is ignored; None if no usable side is
    given. A set side pushes the other along instead of crossing it, so heat never
    ends above cool.
    """
    cur_heat, cur_cool = mask_override_band(*band, climate_mode)
    heat, cool = mask_override_band(heat, cool, climate_mode)
    if heat is None and cool is None:
        return None

    def bounded(value: float) -> float:
        return round(min(MAX_TARGET_TEMP, max(MIN_TARGET_TEMP, value)), 1)

    if heat is not None:
        cur_heat = bounded(heat)
        if cool is None and cur_cool is not None and cur_cool < cur_heat:
            cur_cool = cur_heat
    if cool is not None:
        cur_cool = bounded(cool)
        if cur_heat is not None and cur_cool < cur_heat:
            cur_heat = cur_cool
    return cur_heat, cur_cool


def cap_cool_only_heat(heat: float | None, cool: float | None, climate_mode: str) -> tuple[float | None, float | None]:
    """Keep the unused heat side of a cool_only room from rising above the cool target.

    A cool_only room configured with the legacy ``comfort_temp`` (API, old configs)
    carried that value on the heat side next to the default ``comfort_cool``, e.g.
    heat 24.5 / cool 24.0. The optimizer lifts the cool target to the heat side and
    the cover target takes the higher one, while guard, hysteresis and the panel use
    the cool target. The cool target is what the panel shows for cool_only rooms.
    """
    if climate_mode == CLIMATE_MODE_COOL_ONLY and heat is not None and cool is not None and heat > cool:
        return cool, cool
    return heat, cool


def resolve_target_at_time(
    ts: float,
    schedule_blocks: dict | None,
    override_until: float | None,
    override_temp: float | None,
    vacation_until: float | None,
    vacation_temp: float | None,
    comfort_temp: float,
    eco_temp: float,
    presence_away: bool = False,
    block_temp_converter: Callable[[float], float] | None = None,
    presence_away_action: str = "eco",
    schedule_off_action: str = "eco",
) -> float | None:
    """Resolve what the target temp would be at a specific timestamp.

    Returns None when the action is "off" (devices should be turned off).
    """
    # 1. Override
    if override_temp is not None and (override_until is None or ts < override_until):
        return float(override_temp)
    # 2. Vacation
    if vacation_until is not None and ts < vacation_until and vacation_temp is not None:
        return float(vacation_temp)
    # 2.5 Presence
    if presence_away:
        if presence_away_action == "off":
            return None
        return eco_temp
    # 3. Schedule blocks
    if schedule_blocks is None:
        return comfort_temp
    data = find_active_block(schedule_blocks, ts)
    if data is not None:
        block_temp = data.get("temperature")
        if block_temp is not None:
            val = sanitize_block_temp(block_temp, block_temp_converter)
            if val is not None:
                return val
        return comfort_temp
    # Not in any block → eco or off
    if schedule_off_action == "off":
        return None
    return eco_temp


def resolve_targets_at_time(
    ts: float,
    schedule_blocks: dict | None,
    override_until: float | None,
    override_heat: float | None,
    override_cool: float | None,
    vacation_until: float | None,
    vacation_temp: float | None,
    comfort_heat: float,
    comfort_cool: float,
    eco_heat: float,
    eco_cool: float,
    presence_away: bool = False,
    block_temp_converter: Callable[[float], float] | None = None,
    presence_away_action: str = "eco",
    schedule_off_action: str = "eco",
    presence_clears_override: bool = False,
    room_vacant: bool = False,
    away_heat: float | None = None,
    away_cool: float | None = None,
    override_off: bool = False,
    shift_at_home: Callable[[TargetTemps], TargetTemps] | None = None,
) -> TargetTemps:
    """Resolve dual heat/cool target temps at a specific timestamp.

    Returns TargetTemps(heat, cool). None values mean "force off".
    ``room_vacant`` caps the schedule result at eco (occupancy eco, #180).
    With presence_away_action "away", nobody home uses away_heat/away_cool (see away_target_temps).
    ``override_off``: the override holds the room off (#637).
    ``shift_at_home`` moves the at-home targets with the electricity price, so the away level is
    bounded by what applies at home right then.
    """
    # 1. Override — split heat/cool dead-band (skipped when presence-away suppresses it)
    held = override_off or override_heat is not None or override_cool is not None
    if held and (override_until is None or ts < override_until):
        if not (presence_away and presence_clears_override):
            return TargetTemps(heat=override_heat, cool=override_cool)
    # 2. Vacation — heat setback, cooling stays at eco_cool
    if vacation_until is not None and ts < vacation_until and vacation_temp is not None:
        t = float(vacation_temp)
        return TargetTemps(heat=t, cool=max(t, eco_cool))

    def at_home() -> TargetTemps:
        targets = _schedule_targets_at_time(
            ts,
            schedule_blocks,
            comfort_heat,
            comfort_cool,
            eco_heat,
            eco_cool,
            block_temp_converter,
            schedule_off_action,
        )
        return cap_to_eco(targets, eco_heat, eco_cool) if room_vacant else targets

    def at_home_shifted() -> TargetTemps:
        targets = at_home()
        return shift_at_home(targets) if shift_at_home is not None and not room_vacant else targets

    # 2.5 Presence
    if presence_away:
        if presence_away_action == "off":
            return TargetTemps(heat=None, cool=None)
        if presence_away_action == "away":
            return away_target_temps(away_heat, away_cool, eco_heat, eco_cool, at_home_shifted)
        return TargetTemps(heat=eco_heat, cool=eco_cool)
    # 3. Schedule blocks
    return at_home()


def away_target_temps(
    away_heat: float | None,
    away_cool: float | None,
    eco_heat: float,
    eco_cool: float,
    schedule_targets: Callable[[], TargetTemps],
) -> TargetTemps:
    """Targets while nobody is home with presence_away_action "away".

    With no side set the room is at eco, exactly as with the "eco" action. Otherwise an unset
    side is eco and a set side never asks for more than the schedule would at home (D480): away
    19 °C during an 18 °C night stays at 18, a side the schedule has off stays off, and a schedule
    that is off entirely stays off (devices off, as at home). ``schedule_targets`` is what applies at home (occupancy eco included) and is only
    called when a side is set.
    """
    if away_heat is None and away_cool is None:
        return TargetTemps(heat=eco_heat, cool=eco_cool)
    sched = schedule_targets()
    if sched.heat is None and sched.cool is None:
        return sched
    if away_heat is None:
        heat: float | None = eco_heat
    else:
        heat = None if sched.heat is None else min(float(away_heat), sched.heat)
    if away_cool is None:
        cool: float | None = eco_cool
    else:
        cool = None if sched.cool is None else max(float(away_cool), sched.cool)
    return TargetTemps(heat=heat, cool=cool)


def away_capped(
    targets: TargetTemps,
    away_heat: float | None,
    away_cool: float | None,
    eco_heat: float,
    eco_cool: float,
) -> bool:
    """True when the schedule held the away level back (``targets`` is not the plain away levels)."""
    heat = eco_heat if away_heat is None else float(away_heat)
    cool = eco_cool if away_cool is None else float(away_cool)
    return targets.heat != heat or targets.cool != cool


def cap_to_eco(targets: TargetTemps, eco_heat: float, eco_cool: float) -> TargetTemps:
    """Lower the demand of *targets* to at most eco; never raise it, "off" sides stay off."""
    return TargetTemps(
        heat=min(targets.heat, eco_heat) if targets.heat is not None else None,
        cool=max(targets.cool, eco_cool) if targets.cool is not None else None,
    )


def _schedule_targets_at_time(
    ts: float,
    schedule_blocks: dict | None,
    comfort_heat: float,
    comfort_cool: float,
    eco_heat: float,
    eco_cool: float,
    block_temp_converter: Callable[[float], float] | None,
    schedule_off_action: str,
) -> TargetTemps:
    if schedule_blocks is None:
        return TargetTemps(heat=comfort_heat, cool=comfort_cool)
    data = find_active_block(schedule_blocks, ts)
    if data is not None:
        heat_temp_raw = data.get("heat_temperature")
        cool_temp_raw = data.get("cool_temperature")
        if heat_temp_raw is not None or cool_temp_raw is not None:
            h = comfort_heat
            c = comfort_cool
            if heat_temp_raw is not None:
                val = sanitize_block_temp(heat_temp_raw, block_temp_converter)
                if val is not None:
                    h = val
            if cool_temp_raw is not None:
                val = sanitize_block_temp(cool_temp_raw, block_temp_converter)
                if val is not None:
                    c = val
            return TargetTemps(heat=h, cool=c)
        block_temp = data.get("temperature")
        if block_temp is not None:
            # Distinct name from the vacation branch's `t`, which is a plain float.
            single = sanitize_block_temp(block_temp, block_temp_converter)
            if single is not None:
                return TargetTemps(heat=single, cool=single)
        return TargetTemps(heat=comfort_heat, cool=comfort_cool)
    # Not in any block → eco or off
    if schedule_off_action == "off":
        return TargetTemps(heat=None, cool=None)
    return TargetTemps(heat=eco_heat, cool=eco_cool)


# Block data key that sets pre-heating for a block: true/false, or the longest lead in
# minutes. Absent: the room's switch (preheat_enabled).
PREHEAT_BLOCK_KEY = "preheat"
_UNSET: Any = object()
_TRUE_WORDS = ("true", "on", "yes")
_FALSE_WORDS = ("false", "off", "no")


def parse_block_preheat(raw: Any) -> Any:
    """Lead a block's ``preheat`` value allows, in seconds: None unlimited, 0 none, _UNSET when absent or unusable."""
    if raw is None:
        return _UNSET
    if isinstance(raw, bool):
        return None if raw else 0.0
    if isinstance(raw, str):
        word = raw.strip().lower()
        if word in _TRUE_WORDS:
            return None
        if word in _FALSE_WORDS:
            return 0.0
    try:
        minutes = float(raw)
    except (TypeError, ValueError):
        return _UNSET
    # inf would overflow the block count and fail the room's whole cycle; the editor reads it as unset too
    if not math.isfinite(minutes):
        return _UNSET
    return max(0.0, minutes) * 60.0


def _schedule_sets_preheat(schedule_blocks: dict) -> bool:
    for day_blocks in schedule_blocks.values():
        for block in day_blocks or []:
            data = block.get("data") if isinstance(block, dict) else None
            if isinstance(data, dict) and parse_block_preheat(data.get(PREHEAT_BLOCK_KEY)) is not _UNSET:
                return True
    return False


def make_preheat_lead_resolver(schedule_blocks: dict | None, room: dict) -> Callable[[float], float | None] | None:
    """How far ahead (seconds) the heat target in force at a time may be pre-heated for.

    None from the resolver: as far as the planner looks; 0: no pre-heat, not even
    within the planner's short lookahead (like the room's switch turned off). A schedule
    block's ``preheat`` overrides the room's ``preheat_enabled`` for that block.
    Returns None when no block sets ``preheat``: the room's switch alone applies.
    """
    if not schedule_blocks or not _schedule_sets_preheat(schedule_blocks):
        return None
    room_lead: float | None = None if room.get("preheat_enabled", True) else 0.0

    def lead(ts: float) -> float | None:
        data = find_active_block(schedule_blocks, ts)
        parsed = parse_block_preheat(data.get(PREHEAT_BLOCK_KEY)) if data is not None else _UNSET
        return room_lead if parsed is _UNSET else cast(float | None, parsed)

    return lead


def resolve_schedule_index(
    hass: HomeAssistant,
    room: dict,
    *,
    schedules_key: str = "schedules",
    selector_key: str = "schedule_selector_entity",
) -> int:
    """Return the 0-based index of the active schedule, or -1 if none.

    This is the single source of truth for schedule selector resolution,
    used by both the coordinator and schedule_utils helpers.

    Supports custom key names for reuse with different schedule types
    (e.g. cover schedules).
    """
    schedules = room.get(schedules_key, [])
    if not schedules:
        return -1

    selector_entity = room.get(selector_key, "")
    if not selector_entity:
        return 0

    state = hass.states.get(selector_entity)
    if state is None or state.state in ("unavailable", "unknown"):
        return 0

    if selector_entity.startswith("input_boolean."):
        return 1 if state.state == "on" else 0

    if selector_entity.startswith("input_number."):
        try:
            idx = int(float(state.state)) - 1  # 1-based → 0-based
        except (ValueError, TypeError):
            return 0
        if 0 <= idx < len(schedules):
            return idx
        return -1

    # Fallback for unknown entity domains
    return 0


def get_active_schedule_entity(
    hass: HomeAssistant,
    room: dict,
    *,
    schedules_key: str = "schedules",
    selector_key: str = "schedule_selector_entity",
) -> str | None:
    """Return the entity_id of the currently active schedule, or None."""
    schedules = room.get(schedules_key, [])
    idx = resolve_schedule_index(hass, room, schedules_key=schedules_key, selector_key=selector_key)
    if 0 <= idx < len(schedules):
        return schedules[idx].get("entity_id", "") or None
    return None


def next_schedule_change(
    hass: HomeAssistant,
    room: dict,
    *,
    schedules_key: str = "schedules",
    selector_key: str = "schedule_selector_entity",
) -> float | None:
    """Return the timestamp of the active schedule's next block boundary, or None without one."""
    entity_id = get_active_schedule_entity(hass, room, schedules_key=schedules_key, selector_key=selector_key)
    state = hass.states.get(entity_id) if entity_id else None
    return _next_event(state)


def _next_event(state: Any) -> float | None:
    raw = state.attributes.get("next_event") if state else None
    if isinstance(raw, str):
        raw = dt_util.parse_datetime(raw)
    if not isinstance(raw, datetime):
        return None
    return raw.timestamp()


def override_hold_until(
    hass: HomeAssistant,
    room: dict,
    now: float | None = None,
    *,
    schedules_key: str = "schedules",
    selector_key: str = "schedule_selector_entity",
) -> float | None:
    """End of an override held until the schedule changes; None holds until changed.

    None without a schedule and under a schedule without blocks (it never changes).
    A schedule that cannot be read (missing, unavailable, a past `next_event`) ends
    the hold after `SCHEDULE_UNREADABLE_HOLD_HOURS`, else it would never end.
    """
    entity_id = get_active_schedule_entity(hass, room, schedules_key=schedules_key, selector_key=selector_key)
    if not entity_id:
        return None
    now = time.time() if now is None else now
    state = hass.states.get(entity_id)
    if state is not None and state.state not in ("unavailable", "unknown"):
        nxt = _next_event(state)
        if nxt is None and not state.attributes.get("next_event"):
            return None
        if nxt is not None and nxt > now:
            return nxt
    return now + SCHEDULE_UNREADABLE_HOLD_HOURS * 3600


def override_until_for_room(
    hass: HomeAssistant,
    room: dict,
    now: float | None = None,
    *,
    schedules_key: str = "schedules",
    selector_key: str = "schedule_selector_entity",
) -> float | None:
    """Return when a manual target set now ends under the room's override duration, None = until changed.

    Default is the active schedule's next change, like a thermostat's temporary hold
    (``override_hold_until``: a schedule that cannot be read ends it after a few hours).
    """
    mode = room.get("override_duration_mode")
    if mode == OVERRIDE_DURATION_PERMANENT:
        return None
    if mode == OVERRIDE_DURATION_MINUTES:
        try:
            minutes = int(room.get("override_duration_minutes", DEFAULT_OVERRIDE_DURATION_MINUTES))
        except (TypeError, ValueError):
            minutes = DEFAULT_OVERRIDE_DURATION_MINUTES
        minutes = max(MIN_OVERRIDE_DURATION_MINUTES, min(MAX_OVERRIDE_DURATION_MINUTES, minutes))
        return (time.time() if now is None else now) + minutes * 60
    return override_hold_until(hass, room, now, schedules_key=schedules_key, selector_key=selector_key)


def heat_source_override_hold_until(hass: HomeAssistant, room: dict, now: float | None = None) -> float | None:
    """End a source override at the next heat-source schedule change."""
    return override_hold_until(
        hass,
        room,
        now,
        schedules_key="heat_source_schedules",
        selector_key="heat_source_schedule_selector_entity",
    )


def heat_source_override_until_for_room(hass: HomeAssistant, room: dict, now: float | None = None) -> float | None:
    """Default source-override end, using the heat-source schedule in schedule mode."""
    return override_until_for_room(
        hass,
        room,
        now,
        schedules_key="heat_source_schedules",
        selector_key="heat_source_schedule_selector_entity",
    )


async def read_schedule_blocks(
    hass: HomeAssistant,
    schedule_entity_id: str,
    cache: dict[str, dict] | None = None,
) -> dict | None:
    """Read weekly schedule blocks via schedule.get_schedule service.

    When ``cache`` is provided, successful reads are stored under the entity ID
    so subsequent failures fall back to the last good blocks. Without a cache,
    transient service failures cause the caller's target resolution to silently
    revert to comfort_temp (see #308).
    """
    if not schedule_entity_id or not schedule_entity_id.startswith("schedule."):
        return None

    blocks: dict | None = None
    error: Exception | None = None
    try:
        response = await hass.services.async_call(
            "schedule",
            "get_schedule",
            {"entity_id": schedule_entity_id},
            blocking=True,
            return_response=True,
        )
        if response and schedule_entity_id in response:
            result = response[schedule_entity_id]
            if isinstance(result, dict):
                blocks = dict(result)
    except Exception as err:  # noqa: BLE001
        error = err

    if blocks is not None:
        if cache is not None:
            cache[schedule_entity_id] = blocks
        return blocks

    cached = cache.get(schedule_entity_id) if cache is not None else None
    if cached is not None:
        _LOGGER.debug(
            "schedule.get_schedule unavailable for %s; using cached blocks (error=%r)",
            schedule_entity_id,
            error,
        )
        return cached

    _LOGGER.warning(
        "schedule.get_schedule unavailable for %s and no cached blocks; "
        "target will fall back to comfort/eco (error=%r)",
        schedule_entity_id,
        error,
    )
    return None


def schedule_sets_target(ts: float, room: dict, settings: dict, *, presence_away: bool, room_vacant: bool) -> bool:
    """Whether the schedule (or comfort/eco without one) sets the target at ``ts``.

    Only then may the electricity price shift it: an override is the user's own choice,
    vacation and absence lower the target on purpose, and an empty room never gets more
    than eco (#180).
    """
    if presence_away or room_vacant:
        return False
    vacation_until = settings.get("vacation_until")
    if vacation_until is not None and settings.get("vacation_temp") is not None and ts < vacation_until:
        return False
    if not has_override(room):
        return True
    override_until = room.get("override_until")
    return override_until is not None and ts >= override_until


def price_shifted(
    targets: TargetTemps,
    ts: float,
    room: dict,
    settings: dict,
    price_signal: PriceSignal | None,
    *,
    presence_away: bool,
    room_vacant: bool,
) -> tuple[TargetTemps, tuple[float, float]]:
    """Targets moved with the price where the room opted in, and the (heat, cool) shift applied."""
    shift = float(room.get("price_shift") or 0.0)
    if price_signal is None or shift <= 0 or room.get("is_outdoor"):
        return targets, (0.0, 0.0)
    if not schedule_sets_target(ts, room, settings, presence_away=presence_away, room_vacant=room_vacant):
        return targets, (0.0, 0.0)
    shifted = apply_price_shift(targets, price_signal.direction_at(ts), shift)

    def delta(new: float | None, old: float | None) -> float:
        return round(new - old, 3) if new is not None and old is not None else 0.0

    return shifted, (delta(shifted.heat, targets.heat), delta(shifted.cool, targets.cool))


def at_home_price_shift(
    ts: float, room: dict, settings: dict, price_signal: PriceSignal | None
) -> Callable[[TargetTemps], TargetTemps]:
    """Moves at-home schedule targets with the price at ``ts``, the bound for the away level.

    Unlike ``price_shifted`` it ignores an override that absence suspends: at home the
    schedule target would be moving with the price. Only an expensive hour moves the bound:
    an empty house is not charged in a cheap one.
    """
    shift = float(room.get("price_shift") or 0.0)
    if price_signal is None or shift <= 0 or room.get("is_outdoor"):
        return lambda targets: targets
    direction = price_signal.direction_at(ts)
    if direction >= 0:
        return lambda targets: targets
    return lambda targets: apply_price_shift(targets, direction, shift)


def make_target_resolver(
    schedule_blocks: dict | None,
    room: dict,
    settings: dict,
    hass: HomeAssistant | None = None,
    presence_away: bool = False,
    mold_prevention_delta: float = 0.0,
    room_vacant: bool = False,
    price_signal: PriceSignal | None = None,
) -> Callable[[float], TargetTemps]:
    """Create a sync target resolver function (schedule blocks pre-fetched).

    Returns TargetTemps with None values for timestamps where devices should
    be turned off.
    """
    comfort_heat = room.get("comfort_heat", room.get("comfort_temp", DEFAULT_COMFORT_HEAT))
    comfort_cool = room.get("comfort_cool", DEFAULT_COMFORT_COOL)
    eco_heat = room.get("eco_heat", room.get("eco_temp", DEFAULT_ECO_HEAT))
    eco_cool = room.get("eco_cool", DEFAULT_ECO_COOL)
    override_until = room.get("override_until")
    override_heat = room.get("override_heat")
    override_cool = room.get("override_cool")
    vacation_until = settings.get("vacation_until")
    vacation_temp = settings.get("vacation_temp")
    presence_away_action = settings.get("presence_away_action", "eco")
    schedule_off_action = settings.get("schedule_off_action", "eco")
    presence_clears_override = presence_override_mode(settings) == PRESENCE_OVERRIDE_PAUSE
    climate_mode = room.get("climate_mode", "auto")

    converter: Callable[[float], float] | None = None
    if hass is not None:
        from .temp_utils import ha_temp_to_celsius

        _hass = hass
        converter = lambda v: ha_temp_to_celsius(_hass, v)  # noqa: E731

    def resolver(ts: float) -> TargetTemps:
        targets = resolve_targets_at_time(
            ts,
            schedule_blocks,
            override_until,
            override_heat,
            override_cool,
            vacation_until,
            vacation_temp,
            comfort_heat,
            comfort_cool,
            eco_heat,
            eco_cool,
            presence_away=presence_away,
            block_temp_converter=converter,
            presence_away_action=presence_away_action,
            schedule_off_action=schedule_off_action,
            presence_clears_override=presence_clears_override,
            room_vacant=room_vacant,
            away_heat=room.get("away_heat"),
            away_cool=room.get("away_cool"),
            override_off=is_override_off(room),
            shift_at_home=at_home_price_shift(ts, room, settings, price_signal),
        )
        if targets.heat is None and targets.cool is None:
            return targets
        targets, _ = price_shifted(
            targets, ts, room, settings, price_signal, presence_away=presence_away, room_vacant=room_vacant
        )
        return TargetTemps(
            *cap_cool_only_heat(
                targets.heat + mold_prevention_delta if targets.heat is not None else None,
                targets.cool,
                climate_mode,
            )
        )

    return resolver
