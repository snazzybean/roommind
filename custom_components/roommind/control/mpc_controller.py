"""MPC-based climate controller for RoomMind."""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any, cast

from homeassistant.components.climate import ClimateEntityFeature
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util

from ..const import (
    AC_BOOST_DELTA_MAX,
    AC_BOOST_DELTA_MIN,
    AC_COOLING_BOOST_TARGET,
    AC_HEATING_BOOST_MAX,
    AC_HEATING_BOOST_TARGET,
    APPROACH_RATE_MIN,
    BANGBANG_COOL_HYSTERESIS,
    BANGBANG_HEAT_HYSTERESIS,
    BOOST_CAP_FALLBACK_STEP,
    CLIMATE_MODE_COOL_ONLY,
    CLIMATE_MODE_HEAT_ONLY,
    CLOUD_AC_COMMAND_HOLD_SECONDS,
    CLOUD_AC_PLATFORMS,
    COMMAND_CACHE_REASSERT_SECONDS,
    COMPRESSOR_HOLD_RETARGET_TOLERANCE,
    CONTROL_MODE_BANGBANG,
    DEFAULT_COMFORT_WEIGHT,
    DEFAULT_CONTROL_MODE,
    DEFAULT_HEAT_SOURCE_AC_MIN_OUTDOOR,
    DEFAULT_OUTDOOR_COOLING_MIN,
    DEFAULT_OUTDOOR_HEATING_MAX,
    HEATING_BOOST_TARGET,
    HOLD_OVERSHOOT_MARGIN,
    MIN_POWER_FRACTION,
    MODE_COOLING,
    MODE_HEATING,
    MODE_IDLE,
    OFF_CONFIRM_SECONDS,
    OFF_RESEND_INTERVAL_SECONDS,
    OFF_RESEND_MAX,
    PROPORTIONAL_DEADBAND_C,
    PROPORTIONAL_DEADBAND_NEAR_TARGET_C,
    PROPORTIONAL_SETPOINT_DWELL_SECONDS,
    PROPORTIONAL_SETPOINT_REPORT_SECONDS,
    PROPORTIONAL_SETPOINT_REPORT_TOLERANCE,
    SETBACK_CONFIRM_SECONDS,
    SETBACK_PROBE_RESEND_SECONDS,
    SETBACK_UNKNOWN_GRACE_SECONDS,
    VALVE_OVERSHOOT_STOP_K,
    VALVE_PROPORTIONAL_BAND_K,
    TargetTemps,
    async_device_call,
    is_override_active,
)
from ..managers.boost_limit_tracker import BoostLimits
from ..managers.command_backoff import CommandBackoff
from ..managers.heat_source_orchestrator import evaluate_heat_sources
from ..managers.setback_limit_tracker import OFF as SETBACK_OFF
from ..managers.setback_limit_tracker import SEND as SETBACK_SEND
from ..managers.setback_limit_tracker import WAIT as SETBACK_WAIT
from ..managers.setback_limit_tracker import SetbackLimits
from ..utils.device_utils import (
    DEFAULT_IDLE_SETBACK_OFFSET,
    DEVICE_TYPE_AC,
    DEVICE_TYPE_TRV,
    IDLE_ACTION_FAN_ONLY,
    IDLE_ACTION_LOW,
    IDLE_ACTION_OFF,
    IDLE_ACTION_SETBACK,
    ValveEntities,
    get_ac_eids,
    get_all_entity_ids,
    get_cool_only_eids,
    get_device_by_eid,
    get_direct_setpoint_eids,
    get_idle_action,
    get_max_boosts,
    get_setback_auto_off,
    get_setback_offset,
    get_setpoint_offset,
    get_setpoint_offsets,
    get_trv_eids,
    get_valve_entities,
    get_valve_off_eids,
    has_reliable_hvac_modes,
)
from ..utils.temp_utils import celsius_delta_to_ha, celsius_to_ha_temp
from .direct_valve import async_release_valve, async_set_valve, clear_valve_cache, held_off_opening
from .mpc_optimizer import (
    MPCOptimizer,
    MPCPlan,
    preheat_lead_blocks,
    preheat_max_blocks,
    slow_start_penalty,
    visible_heat_cool,
    visible_targets,
)
from .residual_heat import ac_heat_min_run_blocks, get_min_run_blocks, heat_min_run_blocks, mean_rebound
from .thermal_model import RoomModelManager

if TYPE_CHECKING:
    from ..managers.device_setpoint_tracker import DeviceSetpointTracker
    from ..managers.head_offset_tracker import HeadOffsetTracker, RoomHeadOffsets
    from ..managers.heat_source_orchestrator import HeatSourcePlan
    from ..managers.solar_sensor_manager import RoomSolar

_LOGGER = logging.getLogger(__name__)

_SENTINEL: object = object()  # default marker for backward-compat keyword detection

# Cache of last successfully sent command per climate entity.
# Fallback for IR devices that don't report temperature attributes.
# Persists across MPCController instances (created fresh each 30s cycle),
# resets on integration reload (module reimport).
_last_commands: dict[str, dict[str, Any]] = {}
# Last successful command per (entity, service).  _last_commands keeps only the
# newest command per entity, so set_hvac_mode and set_temperature would evict
# each other and the IR fallback could never recognise a repeated pair (#416).
_last_by_service: dict[tuple[str, str], dict[str, Any]] = {}
# When each (entity, service) entry was last sent or confirmed.  Kept apart from the
# entries because those are exposed in diagnostics.
_sent_at: dict[tuple[str, str], float] = {}
# Setback sent without a #619 probe (within a step of the target): value, the setpoint shown
# before it, and whether that lay past the target of the last active command (a boost)
_setback_before: dict[str, tuple[float, float, bool]] = {}
# Last setback value each device showed as taken
_setback_shown: dict[str, float] = {}
_setpoint_override_warned: set[str] = set()
# Resolved (heat, cool) targets at each device's last active command, so the compressor
# hold can tell a deliberate target change from a room that merely reached its target.
_active_targets: dict[str, tuple[float | None, float | None]] = {}
# Devices whose overshoot target the hold already passed on; one send per hold, so a device
# that does not take the value is not commanded every cycle until the min-run ends.
_overshoot_sent: set[str] = set()
# Devices the hold already throttled to minimum (room past its target), one send per hold (#416).
_hold_modulated: set[str] = set()
# Last proportional setpoint send per device (#317). Any other command to the device drops the entry.
_proportional_sent: dict[str, _ProportionalSend] = {}
# Switch-on time of a dropped setpoint sent again this cycle: the dwell still ends from there
_dwell_reasserting: dict[str, float] = {}


@dataclass
class _OffSent:
    """An off RoomMind sent, watched until the device stops reporting a run."""

    at: float  # monotonic
    wall: datetime
    was_running: bool
    resends: int = 0
    resent_at: float = 0.0
    gave_up: bool = False


_RUNNING_ACTIONS = ("heating", "preheating", "cooling")
_off_sent: dict[str, _OffSent] = {}
# Devices whose hvac_action went from a run to idle/off after RoomMind's off: theirs follows the mode
_reports_stop: set[str] = set()
# Setback values each device takes (#619); the coordinator persists them
setback_limits = SetbackLimits()
# Proportional AC setpoints each device refuses in a mode (#624), in memory
boost_limits = BoostLimits()
# Failed climate commands, retried after a growing wait (#626)
command_backoff = CommandBackoff()
# hvac states in which a lower setpoint means more cooling, not less output
# Outcome of MPCController._call
_CALL_SENT = "sent"  # a command went to the device
_CALL_CONFIRMED = "confirmed"  # nothing sent: the device state or the sent-command cache already holds the value
_CALL_SKIPPED = "skipped"  # nothing sent: deadband, unsupported mode or handled elsewhere
_CALL_FAILED = "failed"  # the service call raised or timed out
_COOLING_SIDE_STATES = ("cool", "dry")
# states that cool only on devices which offer "cool" (a TRV in them is a heating device)
_COOLING_CAPABLE_STATES = ("heat_cool", "auto")


def _now() -> float:
    return time.monotonic()


def _backed_off(service: str, data: dict) -> bool:
    """Whether this command has to wait after a failed one (#626)."""
    return command_backoff.waiting(data["entity_id"], service, data, _now())


async def _send(hass: HomeAssistant, service: str, data: dict) -> None:
    """``async_device_call`` for a climate command, noting the outcome for the backoff."""
    eid = data.get("entity_id")
    try:
        await async_device_call(hass, "climate", service, data)
    except Exception:
        if eid:
            command_backoff.failed(eid, service, data, _now())
        raise
    if eid:
        command_backoff.succeeded(eid, service)


def _controlled_setpoints(data: dict, temp_intent: str) -> dict[str, float]:
    """The setpoint values of a send that RoomMind computed (a range device's other side is copied)."""
    if data.get("temperature") is not None:
        return {"temperature": float(data["temperature"])}
    keys = {"heat": ("target_temp_low",), "cool": ("target_temp_high",)}.get(
        temp_intent, ("target_temp_low", "target_temp_high")
    )
    return {k: float(data[k]) for k in keys if data.get(k) is not None}


@dataclass(frozen=True)
class _ProportionalSend:
    """A proportional setpoint as sent: when, for which targets, which values.

    ``switched_on``: the send also switched the device on from another mode; only then
    is the value checked for a fallback (``_setpoint_dropped``).
    """

    at: float
    targets: tuple[float | None, float | None]
    values: dict[str, float]
    switched_on: bool = False


def _cache_entry(service: str, data: dict) -> dict[str, Any]:
    """Build a cache entry from a service call."""
    return {
        "service": service,
        "hvac_mode": data.get("hvac_mode"),
        "temperature": data.get("temperature"),
        "target_temp_low": data.get("target_temp_low"),
        "target_temp_high": data.get("target_temp_high"),
        "fan_mode": data.get("fan_mode"),
    }


def _note_applied(entity_id: str, service: str, data: dict) -> None:
    """Record that the device is known to be in the state *data* describes."""
    entry = _cache_entry(service, data)
    if service == "set_hvac_mode":
        previous = _last_by_service.get((entity_id, service))
        if previous is None or previous.get("hvac_mode") != entry["hvac_mode"]:
            # A mode change can reset the device's setpoint, so it must be sent again
            _last_by_service.pop((entity_id, "set_temperature"), None)
            _sent_at.pop((entity_id, "set_temperature"), None)
    _last_by_service[(entity_id, service)] = entry
    _sent_at[(entity_id, service)] = _now()


def _remember_command(
    entity_id: str, service: str, data: dict, *, setback: bool = False, proportional: bool = False
) -> None:
    """Record a successfully sent command in both caches.

    ``setback``: a send of async_idle_device's setback; ``proportional``: a proportional AC
    setpoint whose answer ``boost_limits`` waits for.
    """
    if entity_id not in _last_commands:
        for key in [k for k in _last_by_service if k[0] == entity_id]:
            del _last_by_service[key]
            _sent_at.pop(key, None)
    _proportional_sent.pop(entity_id, None)
    if not setback:
        setback_limits.forget_probe(entity_id)
        _setback_before.pop(entity_id, None)
    if not proportional:
        boost_limits.forget_probe(entity_id)
    if data.get("hvac_mode") not in (None, "off"):
        _off_sent.pop(entity_id, None)
    _last_commands[entity_id] = _cache_entry(service, data)
    _note_applied(entity_id, service, data)


def _cached_command(entity_id: str, service: str) -> dict[str, Any] | None:
    """Last command of *service* sent to the entity, if still believed to be in effect."""
    latest = _last_commands.get(entity_id)
    if latest is not None and latest.get("service") == service:
        return latest
    return _last_by_service.get((entity_id, service)) if latest is not None else None


def _cache_expired(entity_id: str, service: str) -> bool:
    """True when the cached command is old enough to be sent once more.

    Without state feedback the cache is all we know, so it can never notice a
    lost IR frame, a change on the remote or a restarted device.  Re-asserting
    now and then heals that; the interval is far above the 30 s cycle, so the
    beep-every-cycle behaviour of #416 does not return.
    """
    sent = _sent_at.get((entity_id, service))
    return sent is not None and _now() - sent >= COMMAND_CACHE_REASSERT_SECONDS


def _should_use_cache(state: Any) -> bool:
    """Return True when the sent-command cache should be trusted.

    The cache exists for IR-controlled devices that never report state changes.
    When a device has a real HVAC state (not unavailable/unknown), the device's
    actual reported state is authoritative and the cache must not suppress
    retries — a cached "off" must not prevent re-sending when the device
    clearly reports it is still heating.
    """
    if state is None:
        return True
    return state.state in ("unavailable", "unknown")


def _climate_platform(hass: HomeAssistant, entity_id: str) -> str | None:
    """Integration that owns *entity_id*, or None when the registry has no entry."""
    from homeassistant.helpers import entity_registry as er

    try:
        entry = er.async_get(hass).async_get(entity_id)
    except (KeyError, AttributeError, TypeError):
        return None
    platform = getattr(entry, "platform", None)
    return platform if isinstance(platform, str) else None


def _is_cloud_ac(hass: HomeAssistant, entity_id: str) -> bool:
    """Cloud AC whose every command beeps and whose status arrives late (LG ThinQ)."""
    return _climate_platform(hass, entity_id) in CLOUD_AC_PLATFORMS


def _temps_match(current: Any, desired: Any) -> bool:
    try:
        return round(float(current), 1) == round(float(desired), 1)
    except (TypeError, ValueError):
        return False


def _cloud_command_matches(state: Any, service: str, data: dict) -> bool:
    """True when the cloud AC already reports the command that was sent."""
    if state is None or state.state in ("unavailable", "unknown"):
        return False
    if service == "set_hvac_mode":
        return bool(state.state == data.get("hvac_mode"))
    if service == "set_fan_mode":
        return bool(state.attributes.get("fan_mode") == data.get("fan_mode"))
    if service != "set_temperature":
        return False
    desired_mode = data.get("hvac_mode")
    if desired_mode and state.state != desired_mode:
        return False
    if "target_temp_low" in data:
        return _temps_match(state.attributes.get("target_temp_low"), data.get("target_temp_low")) and _temps_match(
            state.attributes.get("target_temp_high"), data.get("target_temp_high")
        )
    return _temps_match(state.attributes.get("temperature"), data.get("temperature"))


def _same_cloud_command(cached: dict[str, Any], service: str, data: dict) -> bool:
    """True when *cached* is the same cloud command as *data*."""
    if service == "set_hvac_mode":
        return cached.get("hvac_mode") == data.get("hvac_mode")
    if service == "set_fan_mode":
        return cached.get("fan_mode") == data.get("fan_mode")
    if service != "set_temperature":
        return False
    if data.get("hvac_mode") and cached.get("hvac_mode") not in (None, data.get("hvac_mode")):
        return False
    if "target_temp_low" in data:
        return _temps_match(cached.get("target_temp_low"), data.get("target_temp_low")) and _temps_match(
            cached.get("target_temp_high"), data.get("target_temp_high")
        )
    return _temps_match(cached.get("temperature"), data.get("temperature"))


def _cloud_command_settling(hass: HomeAssistant, entity_id: str, service: str, data: dict) -> bool:
    """True when this same command was sent and the cloud has not shown the new status yet.

    LG ThinQ keeps reporting the previous mode or setpoint for a while after a
    successful call. Treating that lag as "the device ignored us" sends the
    command again, and the unit beeps on every call.
    """
    if not _is_cloud_ac(hass, entity_id):
        return False
    sent = _sent_at.get((entity_id, service))
    if sent is None or _now() - sent >= CLOUD_AC_COMMAND_HOLD_SECONDS:
        return False
    cached = _cached_command(entity_id, service)
    if cached is None:
        cached = _last_by_service.get((entity_id, service))
    if cached is None or not _same_cloud_command(cached, service, data):
        return False
    return not _cloud_command_matches(hass.states.get(entity_id), service, data)


def match_fan_mode(state: Any, desired: str) -> str | None:
    """The device's own name for fan mode *desired*, or None if it has none.

    The configured value is matched against the advertised ``fan_modes``
    ignoring case and separators, because integrations spell the same speed
    differently ("Low", "low"; "Medium Low", "medium_low") and the panel's
    default ("low") is not taken from the device.
    """
    raw = (state.attributes.get("fan_modes") or []) if state else []
    if not isinstance(raw, (list, tuple)):
        return None
    modes: list[str] = list(raw)
    if desired in modes:
        return desired

    def fold(value: Any) -> str:
        return str(value).casefold()

    def norm(value: Any) -> str:
        return "".join(ch for ch in fold(value) if ch.isalnum())

    # Case first, so "High" wins over "High+" for "high"; separators only after that
    for key in (fold, norm):
        wanted = key(desired)
        match = next((mode for mode in modes if key(mode) == wanted), None)
        if match is not None:
            return match
    return None


def is_hold_throttled(entity_id: str) -> bool:
    """True once the compressor hold throttled this device or passed it the plain target."""
    return entity_id in _hold_modulated


def _target_moved(previous: float | None, current: float | None) -> bool:
    if previous is None or current is None:
        return previous is not current
    return abs(previous - current) > COMPRESSOR_HOLD_RETARGET_TOLERANCE


def _demand_lowered(previous: float | None, current: float | None, *, heating: bool) -> bool:
    """True when the target moved so that the unit has less to do (heat target down, cool target up)."""
    if previous is None:
        return False
    if current is None:
        return True
    return (previous - current if heating else current - previous) > COMPRESSOR_HOLD_RETARGET_TOLERANCE


def _carries_setpoint(data: dict) -> bool:
    """A set_temperature payload with a single setpoint or a low/high range."""
    return "temperature" in data or "target_temp_low" in data


def _snap_to_step(value: float, step: float | None) -> float:
    if step is None or step <= 0:
        return value
    return round(round(value / step) * step, 2)


def _resolve_step(hass: HomeAssistant, attributes: Any) -> float | None:
    """Setpoint step of a device: its ``target_temp_step`` or a °F whole-degree fallback.

    HA reports °F setpoints in whole degrees unless an entity overrides its
    precision, and entities without ``target_temp_step`` give no other hint.
    An unsnapped 75.9 then never equals the displayed 76 and is resent every
    cycle (#416).  The fallback applies only while the device shows a whole
    number, so entities that report tenths keep their resolution.
    """
    step = attributes.get("target_temp_step")
    if step is not None:
        return float(step)
    if hass.config.units.temperature_unit != UnitOfTemperature.FAHRENHEIT:
        return None
    try:
        return 1.0 if float(attributes.get("temperature")).is_integer() else None
    except (TypeError, ValueError):
        return None


def _learned_setback_step(hass: HomeAssistant, attributes: Any) -> float:
    """Snap step for a setback carrying a learned AC sensor offset, on a device without a step.

    Without a snap the setback can land between the values a device can show: one that
    shows whole degrees reads 27.5 back as 28 and gets it again every cycle.
    """
    try:
        if float(attributes.get("temperature")).is_integer():
            return 1.0
    except (TypeError, ValueError):
        pass
    return 1.0 if hass.config.units.temperature_unit == UnitOfTemperature.FAHRENHEIT else 0.5


def _reported_at(state: Any) -> float | None:
    """Monotonic time of the device's last state report, None when unknown."""
    reported = getattr(state, "last_reported", None)
    if not isinstance(reported, datetime):
        return None
    return float(_now() - (dt_util.utcnow() - reported).total_seconds())


def _just_turned_unknown(state: Any) -> bool:
    """True while a device may still report its first state after a start."""
    if state is None or state.state != "unknown" or not isinstance(state.last_changed, datetime):
        return False
    return bool((dt_util.utcnow() - state.last_changed).total_seconds() < SETBACK_UNKNOWN_GRACE_SECONDS)


def clear_command_cache() -> None:
    """Clear the sent-command cache (for tests)."""
    _last_commands.clear()
    _last_by_service.clear()
    _sent_at.clear()
    _proportional_sent.clear()
    _dwell_reasserting.clear()
    _setpoint_override_warned.clear()
    _active_targets.clear()
    _overshoot_sent.clear()
    _hold_modulated.clear()
    _off_sent.clear()
    _setback_before.clear()
    _setback_shown.clear()
    _reports_stop.clear()
    setback_limits.clear()
    boost_limits.clear()
    command_backoff.clear()
    clear_valve_cache()


def _resolve_idle_setpoint(
    state: Any,
    fallback_setpoint: float | None,
    *,
    area_id: str = "unknown",
    entity_id: str = "unknown",
) -> float | None:
    """Pick the best setpoint to idle a device.

    Returns min_temp when available (authoritative device floor),
    otherwise fallback_setpoint. Returns None if neither works.
    """
    min_temp: float | None = None
    if state:
        raw = state.attributes.get("min_temp")
        if raw is not None:
            try:
                val = float(raw)
            except (ValueError, TypeError):
                val = -1.0
            if val > 0:
                min_temp = val
            elif fallback_setpoint is None:
                _LOGGER.warning(
                    "Area '%s': device '%s' reports min_temp=%s (<= 0), "
                    "no fallback available — cannot lower setpoint (Z2M/firmware bug?)",
                    area_id,
                    entity_id,
                    raw,
                )

    return min_temp if min_temp is not None else fallback_setpoint


def _idle_setpoint_key(state: Any, side: str = "heat") -> str:
    """The attribute an idle setpoint goes to: the *side*'s end of the range for a device without a single target.

    HA rejects ``temperature`` for a device that only supports a target range.
    """
    features = int(state.attributes.get("supported_features") or 0)
    if (
        features & ClimateEntityFeature.TARGET_TEMPERATURE
        or not features & ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
    ):
        return "temperature"
    return "target_temp_low" if side == "heat" else "target_temp_high"


def _idle_setpoint_data(hass: HomeAssistant, state: Any, key: str, setpoint: float) -> dict[str, float]:
    """Service data for an idle setpoint; a range keeps its other end unless that would invert it.

    The other end not shown yet (after a start) is the device's own limit.
    """
    if key == "temperature":
        return {key: setpoint}
    other, limit, outer = (
        ("target_temp_high", "max_temp", max) if key == "target_temp_low" else ("target_temp_low", "min_temp", min)
    )
    value = state.attributes.get(other)
    if value is None:
        value = state.attributes.get(limit)
    if value is None:
        value = setpoint
    kept = below_max_temp(hass, state, {other: float(value)})[other]
    if state.attributes.get("min_temp") is not None:
        kept = max(kept, float(state.attributes["min_temp"]))
    return {key: setpoint, other: outer(setpoint, kept)}


async def _send_idle_setpoint(
    hass: HomeAssistant,
    entity_id: str,
    state: Any,
    setpoint: float,
    *,
    area_id: str = "unknown",
) -> None:
    """Lower a device's temperature setpoint during idle. Best-effort."""
    key = _idle_setpoint_key(state)
    current = state.attributes.get(key)
    if current is not None and round(float(current), 1) == round(setpoint, 1):
        _setpoint_override_warned.discard(entity_id)
        return

    dev_min = state.attributes.get("min_temp")
    dev_max = state.attributes.get("max_temp")
    if dev_min is not None:
        try:
            dev_min_f = float(dev_min)
            if setpoint < dev_min_f:
                setpoint = dev_min_f
        except (ValueError, TypeError):
            pass
    if dev_max is not None:
        try:
            dev_max_f = float(dev_max)
            if setpoint > dev_max_f:
                setpoint = dev_max_f
        except (ValueError, TypeError):
            pass
    if current is not None and round(float(current), 1) == round(setpoint, 1):
        return

    cached = _last_commands.get(entity_id)
    if (
        cached
        and cached.get("service") == "set_temperature"
        and cached.get(key) is not None
        and round(cached[key], 1) == round(setpoint, 1)
        and current is not None
    ):
        if entity_id not in _setpoint_override_warned:
            _LOGGER.warning(
                "Area '%s': device '%s' setpoint is %.1f but RoomMind previously sent %.1f — "
                "an external controller may be overriding the setpoint. "
                "Check the device's own schedule/minimum temperature settings",
                area_id,
                entity_id,
                float(current),
                setpoint,
            )
            _setpoint_override_warned.add(entity_id)

    values = _idle_setpoint_data(hass, state, key, setpoint)
    data = {"entity_id": entity_id, **values}
    if _backed_off("set_temperature", data):
        return
    if _cloud_command_settling(hass, entity_id, "set_temperature", data):
        return
    try:
        await _send(hass, "set_temperature", data)
        _remember_command(entity_id, "set_temperature", values)
    except Exception:  # noqa: BLE001
        _LOGGER.warning(
            "Area '%s': climate.set_temperature(%.1f) failed on '%s'",
            area_id,
            setpoint,
            entity_id,
            exc_info=True,
        )


async def _send_off(hass: HomeAssistant, entity_id: str, *, area_id: str) -> bool:
    data = {"entity_id": entity_id, "hvac_mode": "off"}
    if _backed_off("set_hvac_mode", data):
        return False
    if _cloud_command_settling(hass, entity_id, "set_hvac_mode", data):
        return False
    try:
        await _send(hass, "set_hvac_mode", data)
    except Exception:  # noqa: BLE001
        _LOGGER.warning(
            "Area '%s': climate.set_hvac_mode(off) failed on '%s'",
            area_id,
            entity_id,
            exc_info=True,
        )
        return False
    _remember_command(entity_id, "set_hvac_mode", {"hvac_mode": "off"})
    return True


async def _confirm_off(
    hass: HomeAssistant,
    entity_id: str,
    state: Any,
    idle_setpoint: float | None,
    *,
    area_id: str,
) -> None:
    """Send RoomMind's off again when the device shows "off" but keeps reporting the run.

    The state then only says what the integration assumed after sending (Zigbee2MQTT shows
    the off at once); a TRV that never got the command heats on unnoticed. Only devices
    seen to drop a run's ``hvac_action`` after an off qualify, so an integration whose
    ``hvac_action`` does not follow the mode is never sent anything extra.
    """
    sent = _off_sent.get(entity_id)
    if sent is None:
        return
    if held_off_opening(entity_id) is not None:
        # A TRV kept off while RoomMind holds its valve (#537) runs on that valve, not on a lost off
        del _off_sent[entity_id]
        return
    action = state.attributes.get("hvac_action")
    now = _now()
    if action not in _RUNNING_ACTIONS:
        # A stop hours later (room cooled past an action computed from temperatures) proves nothing
        if sent.was_running and now - sent.at < OFF_CONFIRM_SECONDS:
            _reports_stop.add(entity_id)
        if sent.resends:
            _LOGGER.info(
                "Area '%s': '%s' stopped after the off was sent %d more time(s)", area_id, entity_id, sent.resends
            )
        del _off_sent[entity_id]
        return
    if sent.gave_up:
        return
    if entity_id not in _reports_stop:
        if now - sent.at >= OFF_CONFIRM_SECONDS:
            del _off_sent[entity_id]
        return
    changed = getattr(state, "last_changed", None)
    if isinstance(changed, datetime) and changed - sent.wall > timedelta(minutes=1):
        # Switched on and off again by someone else since: not RoomMind's off any more
        del _off_sent[entity_id]
        return
    if now - sent.at < OFF_CONFIRM_SECONDS:
        return
    if sent.resends and now - sent.resent_at < OFF_RESEND_INTERVAL_SECONDS:
        return
    minutes = round((now - sent.at) / 60)
    if sent.resends >= OFF_RESEND_MAX:
        sent.gave_up = True
        # Not a device whose hvac_action can be trusted in off after all: no resends for its next offs
        _reports_stop.discard(entity_id)
        _LOGGER.warning(
            "Area '%s': '%s' still reports %s %d min after RoomMind switched it off, also after "
            "%d more sends; check the device (connection, frost protection)",
            area_id,
            entity_id,
            action,
            minutes,
            sent.resends,
        )
        return
    sent.resends += 1
    sent.resent_at = now
    _LOGGER.log(
        logging.WARNING if sent.resends == 1 else logging.DEBUG,
        "Area '%s': '%s' shows off but still reports %s %d min after RoomMind switched it off; "
        "sending the off again (%d/%d)",
        area_id,
        entity_id,
        action,
        minutes,
        sent.resends,
        OFF_RESEND_MAX,
    )
    # A unit that can cool may still sit in heat_cool/auto behind the "off": min_temp would cool it hard (#388)
    if "cool" not in (state.attributes.get("hvac_modes") or []) and idle_setpoint is not None:
        await _send_idle_setpoint(hass, entity_id, state, idle_setpoint, area_id=area_id)
    await _send_off(hass, entity_id, area_id=area_id)


async def async_turn_off_climate(
    hass: HomeAssistant,
    entity_id: str,
    *,
    area_id: str = "unknown",
    fallback_setpoint: float | None = None,
    park_setpoint: bool = True,
) -> None:
    """Turn off a climate entity, falling back to min_temp for heat-only devices.

    Some TRVs (e.g. Shelly) only support hvac_modes: ["heat"] with no "off".
    For these devices, setting the temperature to min_temp effectively closes
    the valve.  While the device cools, max_temp is used, a range opens to both limits.
    """
    state = hass.states.get(entity_id)
    if state is not None and state.state == "unavailable":
        # HA drops the call without an error: remembered as sent, a device that comes back
        # without reporting a mode (IR) would never get its off
        return
    hvac_modes: list[str] = (state.attributes.get("hvac_modes") or []) if state else []

    # Normal path: "off" is supported (or modes unknown → assume supported)
    if not hvac_modes or "off" in hvac_modes:
        # Permanently-off devices (e.g. Wavin Sentio): hvac_modes only contains
        # "off", meaning there is no real mode transition.  Heating is controlled
        # purely via the temperature setpoint.  Sending set_hvac_mode("off") to
        # these devices can reset the setpoint, undoing the lowering.  Only lower
        # the setpoint for these devices, never send set_hvac_mode.
        permanently_off = bool(hvac_modes) and set(hvac_modes) == {"off"}

        effective_setpoint = _resolve_idle_setpoint(
            state,
            fallback_setpoint,
            area_id=area_id,
            entity_id=entity_id,
        )

        if state and state.state == "off":
            if permanently_off:
                if effective_setpoint is not None:
                    await _send_idle_setpoint(hass, entity_id, state, effective_setpoint, area_id=area_id)
            else:
                await _confirm_off(hass, entity_id, state, effective_setpoint, area_id=area_id)
            return  # already off

        if permanently_off:
            if state and effective_setpoint is not None:
                await _send_idle_setpoint(hass, entity_id, state, effective_setpoint, area_id=area_id)
            return

        # Cache fallback for IR devices (only when device has no reliable state)
        if _should_use_cache(state):
            cached = _last_commands.get(entity_id)
            if cached and cached.get("service") == "set_hvac_mode" and cached.get("hvac_mode") == "off":
                return
        # Cloud status still shows the previous mode after RoomMind switched the unit off
        if _cloud_command_settling(hass, entity_id, "set_hvac_mode", {"entity_id": entity_id, "hvac_mode": "off"}):
            return
        # Defense-in-depth: lower setpoint to min_temp BEFORE sending "off".
        # Some devices (e.g. Wavin AHC9000) claim "off" support but only
        # process temperature changes when in "heat" mode.  Sending the setpoint
        # first (while the device is still active) ensures the valve closes even
        # if set_hvac_mode(off) is later ignored.  Skipped while the device is on
        # the cooling side: min_temp there is the hardest cooling demand, so the
        # unit would ramp up for the seconds before "off" arrives (#388). "heat_cool" and
        # "auto" count when the device can cool; a TRV in them (own schedule) keeps the frame.
        # An AC whose idle action is "off" skips the frame too: its idle temperature is the
        # setback action, and "off" means the unit stops without a second setpoint.
        on_cooling_side = state is not None and (
            state.state in _COOLING_SIDE_STATES or (state.state in _COOLING_CAPABLE_STATES and "cool" in hvac_modes)
        )
        if state and effective_setpoint is not None and not on_cooling_side and park_setpoint:
            await _send_idle_setpoint(hass, entity_id, state, effective_setpoint, area_id=area_id)

        if await _send_off(hass, entity_id, area_id=area_id):
            _off_sent[entity_id] = _OffSent(
                at=_now(),
                wall=dt_util.utcnow(),
                was_running=state is not None and state.attributes.get("hvac_action") in _RUNNING_ACTIONS,
            )
        return

    # Fallback: device does not support "off" → set to min_temp / max_temp
    assert state is not None  # guaranteed: hvac_modes non-empty implies state exists
    # The side it sits in counts: max_temp would heat one that can cool but is in heat
    is_cooling = state.state != "heat" and ("cool" in hvac_modes or "heat_cool" in hvac_modes)
    fallback_temp = state.attributes.get("max_temp") if is_cooling else state.attributes.get("min_temp")

    if fallback_temp is None:
        _LOGGER.warning(
            "Area '%s': device '%s' has no 'off' mode and no %s attribute, cannot turn off reliably",
            area_id,
            entity_id,
            "max_temp" if is_cooling else "min_temp",
        )
        return

    # Same guard as defense-in-depth path above: max_temp <= 0 for cooling devices
    # is equally implausible and indicates a Z2M/firmware bug.
    if float(fallback_temp) <= 0:
        _LOGGER.warning(
            "Area '%s': device '%s' reports %s=%s (<= 0), cannot use as fallback setpoint (Z2M/firmware bug?)",
            area_id,
            entity_id,
            "max_temp" if is_cooling else "min_temp",
            fallback_temp,
        )
        return
    if is_cooling:
        fallback_temp = below_max_temp(hass, state, {"temperature": float(fallback_temp)})["temperature"]

    # Redundancy: skip if already at fallback temp
    is_range = state.attributes.get("target_temp_low") is not None
    if is_range:
        low, high = fallback_temp, fallback_temp
        min_temp = state.attributes.get("min_temp")
        if is_cooling and "heat_cool" in hvac_modes and min_temp is not None:
            # Both ends at max_temp would heat
            low = min_temp
        cur_low, cur_high = state.attributes.get("target_temp_low"), state.attributes.get("target_temp_high")
        cur_check = cur_high if is_cooling else cur_low
        if (
            cur_check is not None
            and round(cur_check, 1) == round(fallback_temp, 1)
            and (low == high or (cur_low is not None and round(cur_low, 1) == round(low, 1)))
        ):
            return
        if cur_check is None and _should_use_cache(state):
            cached = _last_commands.get(entity_id)
            if cached and cached.get("service") == "set_temperature":
                c_low = cached.get("target_temp_low")
                c_high = cached.get("target_temp_high")
                if (
                    c_low is not None
                    and c_high is not None
                    and round(c_low, 1) == round(low, 1)
                    and round(c_high, 1) == round(high, 1)
                ):
                    return
        svc_data: dict = {"entity_id": entity_id, "target_temp_low": low, "target_temp_high": high}
    else:
        current_temp_setting = state.attributes.get("temperature")
        if current_temp_setting is not None and round(current_temp_setting, 1) == round(fallback_temp, 1):
            return
        if current_temp_setting is None and _should_use_cache(state):
            cached = _last_commands.get(entity_id)
            if (
                cached
                and cached.get("service") == "set_temperature"
                and cached.get("temperature") is not None
                and round(cached["temperature"], 1) == round(fallback_temp, 1)
            ):
                return
        svc_data = {"entity_id": entity_id, "temperature": fallback_temp}

    _LOGGER.debug(
        "Area '%s': device '%s' has no 'off' mode, setting temperature to %s as fallback",
        area_id,
        entity_id,
        fallback_temp,
    )
    if _backed_off("set_temperature", svc_data):
        return
    try:
        await _send(hass, "set_temperature", svc_data)
        _remember_command(entity_id, "set_temperature", svc_data)
    except Exception:  # noqa: BLE001
        _LOGGER.warning(
            "Area '%s': climate.set_temperature(%s) fallback failed on '%s'",
            area_id,
            fallback_temp,
            entity_id,
            exc_info=True,
        )


@dataclass(frozen=True)
class ResumedMode:
    """The mode a setback device goes back to after its coil dried (#685)."""

    mode: str
    # Sends it, once; only called when the setback holds and does not end in off
    send: Callable[[], Awaitable[None]]


async def async_idle_device(
    hass: HomeAssistant,
    entity_id: str,
    devices: list[dict],
    *,
    area_id: str = "unknown",
    targets: TargetTemps | None = None,
    force_off: bool = False,
    use_setpoint_offset: bool = True,
    release_setback: frozenset[str] = frozenset(),
    head_offset: float = 0.0,
    window_open: bool = False,
    room_running: bool = False,
    resumed: ResumedMode | None = None,
) -> bool:
    """Idle a climate device per its configured idle_action.

    "off"      -> async_turn_off_climate() (existing behavior)
    "fan_only" -> hvac_mode=fan_only + set_fan_mode(idle_fan_mode)
    "setback"  -> keep current hvac_mode, shift target by the device's setback offset
    "low"      -> lower setpoint to device min_temp, never send set_hvac_mode(off)
    Falls back to off when the configured action is not applicable; a setback first
    waits a while for a device that is ``unknown`` after a start.
    Returns True when the device is held at its setback target (#509).

    ``use_setpoint_offset`` lets the setback keep a direct device's sensor
    offset (#369); the controller turns it off in Managed mode, where a direct
    TRV's setback offset is no longer 0 by default either.

    ``window_open``: a setback goes to the device's limit (min_temp heating,
    max_temp cooling, or the limit learned for it), not into the open window.

    ``room_running``: the room heats or cools without this device (orchestration parks it,
    the room cools, a compressor group holds it off); its setback keeps at least
    ``DEFAULT_IDLE_SETBACK_OFFSET``, so a TRV set to hold the target does not heat along.

    ``release_setback`` lists hvac modes the device must not stay in: those the MPC
    plan expects no run of for ``SETBACK_RELEASE_BLOCKS`` (#255) and those its
    uniform-mode compressor group rules out (#533). A setback device in one of them,
    and a fan_only device when ``"fan_only"`` is listed, is turned off instead.

    ``resumed``: the mode a setback device goes back to after its coil dried; it counts
    until the device reports it, else its fan_only would end in off (#685).

    ``head_offset`` is the learned offset of an AC's own sensor from the room
    while it is stopped. It moves the setback into the device's frame, so a unit
    whose sensor reads the warm layer under the ceiling does not restart while
    the room is still inside the setback.

    ``force_off`` marks an explicit user request to shut the room down
    (schedule_off_action / presence_away_action = "off").  It outranks the
    per-device idle_action, which only expresses "no heat/cool demand right
    now" — e.g. fan_only would keep an AC circulating air after the schedule
    ended (#368).  IDLE_ACTION_LOW is exempt: it exists because some battery
    Zigbee TRVs enter deep sleep in hvac_mode=off and lose later wake-up
    commands (#183), and lowering to min_temp already stops all heat output.
    """
    idle_action, idle_fan_mode = get_idle_action(devices, entity_id)
    if force_off and idle_action != IDLE_ACTION_LOW:
        idle_action = IDLE_ACTION_OFF
    device = get_device_by_eid(devices, entity_id)
    # AC idle temperature is the setback action. "Turn off" stops the unit without min_temp.
    park_setpoint = device is None or device.get("type") != DEVICE_TYPE_AC

    # Fallback low setpoint (in HA display units) for devices where min_temp
    # is not effective (e.g. Wavin Sentio with min_temp=0 or high min_temp).
    fallback_temp: float | None = None
    if targets is not None and targets.heat is not None:
        fallback_temp = celsius_to_ha_temp(hass, targets.heat - DEFAULT_IDLE_SETBACK_OFFSET)

    # --- LOW branch ---
    # Some TRVs (e.g. battery Zigbee valves) enter deep-sleep hibernation after
    # extended time in hvac_mode=off, causing later wake-up commands to be lost.
    # "low" keeps the device out of off-mode by only lowering the setpoint.
    if idle_action == IDLE_ACTION_LOW:
        state = hass.states.get(entity_id)
        if state is None:
            return False
        if state.state == "cool":
            # min_temp is the hardest cooling demand here, and no battery valve cools
            await async_turn_off_climate(
                hass, entity_id, area_id=area_id, fallback_setpoint=fallback_temp, park_setpoint=park_setpoint
            )
            return False
        effective_setpoint = _resolve_idle_setpoint(
            state,
            fallback_temp,
            area_id=area_id,
            entity_id=entity_id,
        )
        if effective_setpoint is not None:
            await _send_idle_setpoint(hass, entity_id, state, effective_setpoint, area_id=area_id)
        return False

    # --- SETBACK branch ---
    if idle_action == IDLE_ACTION_SETBACK:
        state = hass.states.get(entity_id)
        current_hvac = (resumed.mode if resumed else state.state) if state else None
        device = get_device_by_eid(devices, entity_id)
        is_trv = device is not None and device.get("type") == DEVICE_TYPE_TRV
        # A TRV has only the heat side; its auto often runs the head's own program
        set_mode = (
            is_trv
            and current_hvac in ("auto", "heat_cool")
            and "heat" in (state.attributes.get("hvac_modes") or [] if state else [])
        )
        side_hvac = "heat" if set_mode else current_hvac
        if is_trv and current_hvac == "auto" and heat_mode_is_boost(hass, entity_id):
            # Its "auto" is manual heating on the setpoint, its "heat" a boost (#562), which the user may have
            # hidden with customize (#687)
            side_hvac, set_mode = "heat", False

        if side_hvac in release_setback:
            _LOGGER.debug(
                "Area '%s': setback of '%s' in %s ends in off "
                "(no run planned within the hour, or its compressor group runs the other mode)",
                area_id,
                entity_id,
                side_hvac,
            )
            await async_turn_off_climate(
                hass, entity_id, area_id=area_id, fallback_setpoint=fallback_temp, park_setpoint=park_setpoint
            )
            return False

        # Not with a window open or when it may sit in a mode it must not stay in: off right away then
        released = release_setback.intersection(state.attributes.get("hvac_modes") or [] if state else [])
        may_wait = resumed is None and targets is not None and not window_open and not released
        if may_wait and _just_turned_unknown(state):
            _LOGGER.debug("Area '%s': setback of '%s' waits for its first state", area_id, entity_id)
            return False

        if side_hvac not in ("heat", "cool") or targets is None:
            _LOGGER.debug(
                "Area '%s': setback not applicable for '%s' (hvac=%s, targets=%s), falling back to off",
                area_id,
                entity_id,
                current_hvac,
                targets,
            )
            await async_turn_off_climate(
                hass, entity_id, area_id=area_id, fallback_setpoint=fallback_temp, park_setpoint=park_setpoint
            )
            return False

        # Direct devices keep their sensor offset (#369), but only where the active
        # path applies it too (Full Control).
        sensor_offset = get_setpoint_offset(devices, entity_id) if use_setpoint_offset else 0.0
        offset = get_setback_offset(device, external_sensor=use_setpoint_offset)
        if window_open or room_running:
            offset = max(offset, DEFAULT_IDLE_SETBACK_OFFSET)
        if side_hvac == "heat" and targets.heat is not None:
            device_target = targets.heat + sensor_offset + head_offset
            setback_temp = device_target - offset
        elif side_hvac == "cool" and targets.cool is not None:
            device_target = targets.cool + sensor_offset + head_offset
            setback_temp = device_target + offset
        else:
            await async_turn_off_climate(
                hass, entity_id, area_id=area_id, fallback_setpoint=fallback_temp, park_setpoint=park_setpoint
            )
            return False

        # Convert to HA units FIRST, then clamp to device min/max
        # (device attributes min_temp/max_temp are in HA units, not Celsius)
        ha_t = celsius_to_ha_temp(hass, setback_temp)
        min_t = state.attributes.get("min_temp")
        max_t = state.attributes.get("max_temp")
        if window_open and side_hvac == "heat" and min_t is not None:
            ha_t = float(min_t)
        elif window_open and side_hvac == "cool" and max_t is not None:
            ha_t = float(max_t)
        if min_t is not None:
            ha_t = max(ha_t, float(min_t))
        if max_t is not None:
            ha_t = min(ha_t, float(max_t))
        side = "heat" if side_hvac == "heat" else "cool"
        key = _idle_setpoint_key(state, side)
        current_temp_attr = state.attributes.get(key)
        step_attrs = {**state.attributes, "temperature": current_temp_attr}
        step = _resolve_step(hass, step_attrs)
        if step is None and head_offset:
            step = _learned_setback_step(hass, step_attrs)
        if step is not None:
            ha_t = _snap_to_step(ha_t, step)
            if min_t is not None:
                ha_t = max(ha_t, float(min_t))
            if max_t is not None:
                ha_t = min(ha_t, float(max_t))

        probe_start = ha_t
        min_step = 1.0 if hass.config.units.temperature_unit == UnitOfTemperature.FAHRENHEIT else 0.5
        probe_step = max(step, min_step) if step else _learned_setback_step(hass, step_attrs)
        target_ha = celsius_to_ha_temp(hass, device_target)
        # Under an open window a device's own value counts only down to the normal setback
        own_bound = (
            celsius_to_ha_temp(hass, device_target - offset if side == "heat" else device_target + offset)
            if window_open
            else target_ha
        )
        last_allowed = target_ha - probe_step if side == "heat" else target_ha + probe_step
        # Within a step of the target there is nothing to step towards: no probe (#619)
        probing = ha_t <= last_allowed + 1e-6 if side == "heat" else ha_t >= last_allowed - 1e-6
        # TRVs take any setpoint in their range; a sleeping head answers late and the probe
        # would learn off for good (#183), so they hold or end in off below without one.
        # An airing rarely lasts a whole series, so no probe under an open window either.
        if current_temp_attr is not None and probing and not is_trv and not window_open:
            # A setback the device does not take leaves it at its last setpoint, e.g. the boost of
            # the run that just ended (#619): step towards the target, past target - one step off.
            action, ha_t = setback_limits.decide(
                entity_id,
                side,
                ha_t,
                reported=float(current_temp_attr),
                reported_at=_reported_at(state),
                now=_now(),
                step=probe_step,
                last_allowed=last_allowed,
            )
            if action == SETBACK_OFF:
                _LOGGER.debug(
                    "Area '%s': '%s' takes no %s setback short of its target, turning it off",
                    area_id,
                    entity_id,
                    side,
                )
                await async_turn_off_climate(
                    hass, entity_id, area_id=area_id, fallback_setpoint=fallback_temp, park_setpoint=park_setpoint
                )
                return False
            if resumed is not None:
                await resumed.send()
            if action == SETBACK_WAIT:
                return setback_limits.waiting_ok(entity_id)
            if action != SETBACK_SEND:
                return True
        else:
            probing = False
            setback_limits.forget_probe(entity_id)
            learned = setback_limits.limit(entity_id, side) if window_open and not is_trv else None
            if learned is not None:
                if learned > last_allowed + 1e-6 if side == "heat" else learned < last_allowed - 1e-6:
                    await async_turn_off_climate(
                        hass, entity_id, area_id=area_id, fallback_setpoint=fallback_temp, park_setpoint=park_setpoint
                    )
                    return False
                ha_t = max(ha_t, learned) if side == "heat" else min(ha_t, learned)
            if resumed is not None:
                await resumed.send()
            last = _last_commands.get(entity_id)
            last_at = _sent_at.get((entity_id, "set_temperature"))
            tried = last is not None and last.get("service") == "set_temperature" and last.get(key) == ha_t
            # Within half a step: the device rounds the value; a TRV left in auto by its
            # integration keeps the value without the mode, it gets it once
            if (
                current_temp_attr is not None
                and abs(float(current_temp_attr) - ha_t) <= probe_step / 2 + 1e-6
                and (not set_mode or tried)
            ):
                _setback_before.pop(entity_id, None)
                _setback_shown[entity_id] = float(current_temp_attr)
                return True
            if tried and last_at is not None:
                reported_at = _reported_at(state)
                before = _setback_before.get(entity_id)
                kept_beyond = (
                    current_temp_attr is not None
                    and before is not None
                    and before[0] == ha_t
                    and before[2]
                    and abs(float(current_temp_attr) - before[1]) < 1e-6
                    and (
                        float(current_temp_attr) > target_ha + probe_step / 2
                        if side == "heat"
                        else float(current_temp_attr) < target_ha - probe_step / 2
                    )
                )
                if (
                    kept_beyond
                    and not set_mode
                    and _now() - last_at >= SETBACK_CONFIRM_SECONDS
                    and (reported_at is None or reported_at >= last_at + SETBACK_CONFIRM_SECONDS)
                ):
                    # Still on a setpoint past the target (the boost of the run that ended): it would
                    # go on heating, so off as for a setback it does not take (#619)
                    _LOGGER.debug(
                        "Area '%s': '%s' keeps %s past its target instead of the setback, turning it off",
                        area_id,
                        entity_id,
                        current_temp_attr,
                    )
                    await async_turn_off_climate(
                        hass, entity_id, area_id=area_id, fallback_setpoint=fallback_temp, park_setpoint=park_setpoint
                    )
                    return False
                if _now() - last_at < SETBACK_PROBE_RESEND_SECONDS:
                    # Sent already; a device that rounds or reports late shows another value for a while
                    return True
                own_value = (
                    current_temp_attr is not None
                    and before is not None
                    and before[0] == ha_t
                    and abs(float(current_temp_attr) - before[1]) > probe_step / 2
                    and (
                        float(current_temp_attr) <= own_bound + probe_step / 2
                        if side == "heat"
                        else float(current_temp_attr) >= own_bound - probe_step / 2
                    )
                    and (reported_at is None or reported_at >= last_at + SETBACK_CONFIRM_SECONDS)
                )
                if own_value:
                    # Neither the setback nor the value before it, and not past the target: the
                    # device's own limit (firmware minimum under an open window), kept
                    return True

        # Cache check (only for devices without reliable state feedback)
        if _should_use_cache(state):
            cached = _last_commands.get(entity_id)
            if cached and cached.get("service") == "set_temperature" and cached.get(key) == ha_t:
                return True

        _LOGGER.debug(
            "Area '%s': setback on '%s' — target %.1f → %.1f",
            area_id,
            entity_id,
            targets.heat if side == "heat" else targets.cool,
            ha_t,
        )
        values = _idle_setpoint_data(hass, state, key, ha_t)
        svc_data: dict[str, Any] = {"entity_id": entity_id, **values}
        if set_mode:
            svc_data["hvac_mode"] = "heat"
        # Only a boost kept past the target means a device that refuses the setback; a slow head
        # still showing the run's own target or a setback it took (eco drop at night) just gets it again
        active = _active_targets.get(entity_id)
        active_t = None if active is None else (active[0] if side == "heat" else active[1])
        shown = _setback_shown.get(entity_id)
        was_boost = (
            current_temp_attr is not None and (shown is None or abs(float(current_temp_attr) - shown) > 1e-6)
        ) and (
            # No active target known (after a restart): not a boost, a slow head is not switched off for it
            active_t is not None
            and (
                float(current_temp_attr)
                > celsius_to_ha_temp(hass, active_t + sensor_offset + head_offset) + probe_step / 2
                if side == "heat"
                else float(current_temp_attr)
                < celsius_to_ha_temp(hass, active_t + sensor_offset + head_offset) - probe_step / 2
            )
        )
        if _backed_off("set_temperature", svc_data):
            # nothing went out: the probe waits for the next send
            return False
        # Before the call: an integration may write its echo while the call still runs
        sent_at = _now()
        try:
            await _send(hass, "set_temperature", svc_data)
            _remember_command(entity_id, "set_temperature", values, setback=True)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning(
                "Area '%s': climate.set_temperature(%.1f) failed on '%s'",
                area_id,
                ha_t,
                entity_id,
                exc_info=True,
            )
            if isinstance(err, TimeoutError):
                # says nothing about the value: the series starts over
                setback_limits.forget_probe(entity_id)
            elif probing and current_temp_attr is not None:
                # may be the device refusing the value
                setback_limits.sent(
                    entity_id,
                    side,
                    probe_start,
                    ha_t,
                    sent_at,
                    before=float(current_temp_attr),
                    ok=False,
                    invalid=isinstance(err, ServiceValidationError),
                )
            return False
        if probing and current_temp_attr is not None:
            setback_limits.sent(entity_id, side, probe_start, ha_t, sent_at, before=float(current_temp_attr))
        elif current_temp_attr is not None:
            _setback_before[entity_id] = (ha_t, float(current_temp_attr), was_boost)
        return True

    # --- OFF branch ---  (fan_only too while the compressor group heats, #533)
    if idle_action != IDLE_ACTION_FAN_ONLY or "fan_only" in release_setback:
        await async_turn_off_climate(
            hass, entity_id, area_id=area_id, fallback_setpoint=fallback_temp, park_setpoint=park_setpoint
        )
        return False

    state = hass.states.get(entity_id)
    if state is not None and state.state == "unavailable":
        return False  # as in async_turn_off_climate
    hvac_modes: list[str] = (state.attributes.get("hvac_modes") or []) if state else []

    if "fan_only" not in hvac_modes:
        _LOGGER.warning(
            "Area '%s': device '%s' configured for fan_only idle but does not support it, falling back to off",
            area_id,
            entity_id,
        )
        await async_turn_off_climate(
            hass, entity_id, area_id=area_id, fallback_setpoint=fallback_temp, park_setpoint=park_setpoint
        )
        return False

    # A fan mode the device does not have is left alone, like an empty idle_fan_mode:
    # waiting for the device to report it would resend fan_only every cycle.
    fan_mode = match_fan_mode(state, idle_fan_mode) if idle_fan_mode else None
    if idle_fan_mode and fan_mode is None:
        _LOGGER.debug(
            "Area '%s': device '%s' does not support fan_mode '%s' (available: %s)",
            area_id,
            entity_id,
            idle_fan_mode,
            (state.attributes.get("fan_modes") or []) if state else [],
        )

    speed = {"entity_id": entity_id, "fan_mode": fan_mode}
    # Redundancy check: already in fan_only with correct fan_mode (or a speed that waits after failing)
    if state and state.state == "fan_only":
        current_fan = state.attributes.get("fan_mode")
        if fan_mode is None or current_fan == fan_mode or _backed_off("set_fan_mode", speed):
            return False

    # Cache fallback for IR devices (only when device has no reliable state)
    if _should_use_cache(state):
        cached = _last_commands.get(entity_id)
        if cached and cached.get("service") == "set_hvac_mode" and cached.get("hvac_mode") == "fan_only":
            cached_fan = _last_by_service.get((entity_id, "set_fan_mode"))
            if (
                fan_mode is None
                or (cached_fan is not None and cached_fan.get("fan_mode") == fan_mode)
                or _backed_off("set_fan_mode", speed)
            ):
                return False

    fan_only = {"entity_id": entity_id, "hvac_mode": "fan_only"}
    if _backed_off("set_hvac_mode", fan_only):
        return False
    if _cloud_command_settling(hass, entity_id, "set_hvac_mode", fan_only):
        return False
    try:
        await _send(hass, "set_hvac_mode", fan_only)
        _remember_command(entity_id, "set_hvac_mode", {"hvac_mode": "fan_only"})
        # The device may have come back to fan_only on another speed than last time
        _last_by_service.pop((entity_id, "set_fan_mode"), None)
        _sent_at.pop((entity_id, "set_fan_mode"), None)
    except Exception:  # noqa: BLE001
        _LOGGER.warning(
            "Area '%s': climate.set_hvac_mode(fan_only) failed on '%s'",
            area_id,
            entity_id,
            exc_info=True,
        )
        return False

    if (
        fan_mode is not None
        and not _backed_off("set_fan_mode", speed)
        and not _cloud_command_settling(hass, entity_id, "set_fan_mode", speed)
    ):
        try:
            await _send(hass, "set_fan_mode", speed)
            _note_applied(entity_id, "set_fan_mode", {"fan_mode": fan_mode})
        except Exception:  # noqa: BLE001
            _LOGGER.warning(
                "Area '%s': climate.set_fan_mode('%s') failed on '%s'",
                area_id,
                fan_mode,
                entity_id,
                exc_info=True,
            )
    return False


async def async_climate_command(
    hass: HomeAssistant, entity_id: str, service: str, data: dict, *, area_id: str = "unknown"
) -> bool:
    """Send one climate call as RoomMind and note it in the command cache; False if it failed.

    For managers that drive a device outside ``async_apply`` (AC dry, #440): the cache then
    knows the device left its idle state, so an IR unit still gets the idle action afterwards.
    """
    stripped = without_boost_heat_mode(hass, service, {"entity_id": entity_id, **data})
    if stripped is None:
        return True
    payload = stripped
    if _backed_off(service, payload):
        return False
    try:
        await _send(hass, service, payload)
    except Exception:  # noqa: BLE001
        _LOGGER.warning("Area '%s': climate.%s%s failed on '%s'", area_id, service, data, entity_id, exc_info=True)
        return False
    _remember_command(entity_id, service, {k: v for k, v in payload.items() if k != "entity_id"})
    return True


def ac_boost_delta(comfort_weight: float) -> float:
    """Ceiling of a proportional AC setpoint past the room target from the priority slider (°C, #316)."""
    return min(
        AC_BOOST_DELTA_MAX,
        AC_BOOST_DELTA_MIN + (AC_BOOST_DELTA_MAX - AC_BOOST_DELTA_MIN) * comfort_weight / DEFAULT_COMFORT_WEIGHT,
    )


def ac_heating_boost(device_max: float | None) -> float:
    """Heating setpoint of an AC or thermostat at full power, from the max_temp it reports (°C)."""
    return AC_HEATING_BOOST_TARGET if device_max is None else min(device_max, AC_HEATING_BOOST_MAX)


def ac_setpoint_in_head_frame(setpoint: float, shift: float, target: float) -> float:
    """A heating setpoint moved by the learned offset of the unit's own sensor: past 35 °C only as far as the target is."""
    return min(setpoint + shift, max(AC_HEATING_BOOST_MAX, target + shift))


def ac_boost_limit(slider_delta: float, max_boost: float | None) -> float:
    """The tighter of the slider's ceiling and the AC's own ``max_boost`` (#601)."""
    return slider_delta if max_boost is None else min(slider_delta, max_boost)


def device_setpoint_ha(hass: HomeAssistant, state: Any, celsius: float) -> float:
    """A room temperature as setpoint in the device's units: snapped to its step, within its limits."""
    value = celsius_to_ha_temp(hass, celsius)
    attrs = state.attributes if state is not None else {}
    value = _snap_to_step(value, _resolve_step(hass, attrs))
    for limit, pick in (("min_temp", max), ("max_temp", min)):
        if attrs.get(limit) is not None:
            value = pick(value, float(attrs[limit]))
    return value


def boost_cap_ha(hass: HomeAssistant, state: Any) -> float | None:
    """Highest proportional heating setpoint a device gets, in HA units; None without a max_temp.

    One step below max_temp: some integrations validate the upper bound exclusively or
    after a unit round trip, so exactly max_temp can be rejected (#396, #544). The proportional
    boost never goes below the room target with it, but nothing is sent at or above max_temp
    (``below_max_temp``). Without ``target_temp_step`` a device that shows
    whole degrees gets a whole-degree ceiling, so what it reads back equals what was sent;
    devices showing tenths keep the 0.5 K margin. The device_setpoint display uses the same cap (#507).
    """
    max_t = device_max_ha(hass, state)
    if max_t is None:
        return None
    try:
        step = float(state.attributes.get("target_temp_step") or 0.0)
    except (TypeError, ValueError):
        return None
    whole_ceiling = False
    if step <= 0:
        # In HA units so that a whole-degree snap on °F devices (no step reported) still lands below max_temp
        step = celsius_delta_to_ha(hass, BOOST_CAP_FALLBACK_STEP)
        # A range device in heat_cool shows its setpoints in target_temp_low/high, temperature is None
        shown = [state.attributes.get(k) for k in ("temperature", "target_temp_low", "target_temp_high")]
        try:
            values = [float(v) for v in shown if v is not None]
        except (TypeError, ValueError):
            values = []
        whole_ceiling = bool(values) and all(v.is_integer() for v in values)
    cap = max_t - step
    if whole_ceiling:
        # The device shows whole degrees: 29.5 would read back as 30 and be resent every cycle
        cap = math.floor(cap)
    return cap


def below_max_temp(hass: HomeAssistant, state: Any, data: dict[str, Any]) -> dict[str, Any]:
    """*data* with every setpoint at or above the device's max_temp lowered to ``boost_cap_ha``.

    HA shows max_temp rounded in its own unit: a device validating 33.3 °C shows 92 °F, and
    92 °F comes back as 33.33 and is rejected (#544); others reject their exact max (#396).
    A device switched on from off can also report a lower max_temp than the one its setpoint
    was planned against (HomeKit shows HA's default 35 °C while off).
    """
    dev_max = device_max_ha(hass, state)
    cap = boost_cap_ha(hass, state)
    if dev_max is None or cap is None:
        return data
    for key in ("temperature", "target_temp_low", "target_temp_high"):
        value = data.get(key)
        if value is not None and value >= dev_max:
            data = {**data, key: cap}
    low, high = data.get("target_temp_low"), data.get("target_temp_high")
    if low is not None and high is not None and low > high:
        # A capped high side under a low one HA rejects as an inverted range
        data = {**data, "target_temp_low": high}
    return data


# Integrations whose HVAC mode "heat" is a boost to the maximum, not plain heating; their
# devices heat on a bare setpoint (#562)
HEAT_MODE_BOOST_PLATFORMS = frozenset({"netatmo"})
# Eurotronic Spirit Zigbee, Comet Zigbee and Comet Zero: "heat" is the boost flag, "auto" plain
# heating (deCONZ, Zigbee2MQTT). ZHA offers them without "auto", its "heat" is plain (#687)
HEAT_MODE_BOOST_MODELS = frozenset({"SPZB0001", "COZB0001", "CoZB_dha"})
# deCONZ knows no limits of its own and shows HA's default 35 for a Spirit (takes 30) and a Comet
# (28, same model id); both keep their old setpoint when sent more (#688)
UNKNOWN_MAX_ABOVE = 30.0
MODEL_MAX_TEMP = {"SPZB0001": 28.0}


def _registry_entry(hass: HomeAssistant, entity_id: str) -> Any | None:
    from homeassistant.helpers import entity_registry as er

    try:
        return er.async_get(hass).async_get(entity_id)
    except (KeyError, AttributeError, TypeError):
        return None


def _device_model(hass: HomeAssistant, entity_id: str) -> str | None:
    """Model id of the device *entity_id* belongs to; Zigbee2MQTT has it in ``model_id``, others in ``model``."""
    from homeassistant.helpers import device_registry as dr

    entry = _registry_entry(hass, entity_id)
    device_id = getattr(entry, "device_id", None)
    if not device_id:
        return None
    try:
        device = dr.async_get(hass).async_get(device_id)
    except (KeyError, AttributeError, TypeError):
        return None
    return (device.model_id or device.model) if device is not None else None


def device_max_ha(hass: HomeAssistant, state: Any) -> float | None:
    """The device's max_temp in HA units, lowered to what its model takes (#688); None without one."""
    try:
        reported = float(state.attributes["max_temp"])
    except (KeyError, AttributeError, TypeError, ValueError):
        return None
    if reported <= celsius_to_ha_temp(hass, UNKNOWN_MAX_ABOVE):
        return reported
    limit = MODEL_MAX_TEMP.get(_device_model(hass, state.entity_id) or "")
    return reported if limit is None else celsius_to_ha_temp(hass, limit)


def _boosts_on_heat_by_model(hass: HomeAssistant, entity_id: str) -> bool:
    if _device_model(hass, entity_id) not in HEAT_MODE_BOOST_MODELS:
        return False
    state = hass.states.get(entity_id)
    return state is not None and "auto" in (state.attributes.get("hvac_modes") or [])


def heat_mode_is_boost(hass: HomeAssistant, entity_id: str) -> bool:
    """Whether switching *entity_id* to "heat" would boost it instead (Netatmo #562, Eurotronic #687)."""
    entry = _registry_entry(hass, entity_id)
    if entry is None:
        return False
    return entry.platform in HEAT_MODE_BOOST_PLATFORMS or _boosts_on_heat_by_model(hass, entity_id)


def without_boost_heat_mode(hass: HomeAssistant, service: str, data: dict) -> dict | None:
    """*data* without the "heat" mode for a device that boosts on it; None when nothing is left to send.

    Netatmo maps "heat" to its boost preset (valves 30 °C, thermostats max) and a setpoint to
    its manual mode, which it reports as "auto": switching to "heat" every run started a
    boost/manual loop (#562). A setpoint alone switches such a device to manual heating.
    A Eurotronic valve gets "auto" instead, its plain heating: no integration switches it on
    with a setpoint alone (#687).
    """
    eid = data.get("entity_id")
    if not eid or data.get("hvac_mode") != "heat" or not heat_mode_is_boost(hass, eid):
        return data
    if _boosts_on_heat_by_model(hass, eid):
        return {**data, "hvac_mode": "auto"}
    if service == "set_hvac_mode":
        return None
    return {k: v for k, v in data.items() if k != "hvac_mode"}


def resolve_hvac_mode(desired: str, hvac_modes: list[str]) -> str | None:
    """Pick the best available hvac_mode for the desired intent.

    Fallback: heat/cool/heat_cool -> "auto" if desired mode unavailable.
    Returns None if no compatible mode exists.
    """
    if not hvac_modes or desired in hvac_modes:
        return desired
    if desired in ("heat", "cool", "heat_cool") and "auto" in hvac_modes:
        return "auto"
    return None


# Assumed full mode set for devices whose hvac_modes attribute is unreliable.
# Deliberately excludes "heat_cool" so the cascade falls through to separate
# "heat"/"cool" branches which work for more device types.
_ASSUMED_FULL_MODES: list[str] = ["off", "heat", "cool", "fan_only"]


def _effective_ac_modes(state: Any) -> list[str]:
    """Return hvac_modes, assuming full capability when modes appear unreliable.

    When a device reports no active modes (heat/cool/heat_cool/auto),
    the integration likely hides modes or is misconfigured.  Return a
    generous assumed set so the command cascade picks the right mode.  The actual
    service call may still fail — the caller's try/except handles that safely.
    """
    if state is None:
        return []
    modes = state.attributes.get("hvac_modes") or []
    if has_reliable_hvac_modes(state):
        return modes
    return _ASSUMED_FULL_MODES


# Maximum prediction uncertainty (degC) for MPC to be used.
# Physical meaning: "use MPC when the 5-min prediction is accurate to ±0.5°C."
MPC_MAX_PREDICTION_STD = 0.5

# Planning parameters
PLAN_DT_MINUTES = 5
MIN_HORIZON_HOURS = 2
MAX_HORIZON_HOURS = 12
HORIZON_MULTIPLIER = 2.5
DEFAULT_OUTDOOR_TEMP_FALLBACK = 10.0
SAFETY_GUARD_MIN_BLOCKS = 6  # Minimum guard horizon (30 min floor)
# Setback bridges short pauses (#87). After SETBACK_HOLD_MINUTES of idle a setback device with
# setback_auto_off is switched off if the plan has no run of its kind for SETBACK_RELEASE_BLOCKS (#255).
# The plan alone is no gate: after an AC heating run it saw an hour of idle where the
# room called for heat again after 15-30 min (sim multisplit-setback-release).
SETBACK_HOLD_MINUTES = 60
SETBACK_RELEASE_BLOCKS = 12
GUARD_PREDICTION_MARGIN = 0.2  # °C margin for prediction-based guard bypass
HARD_OVERSHOOT_CEILING = 1.0  # °C — model-independent max overshoot before forced idle
# A fast system only starts once the room is this far past the target: the optimizer
# alone switched at the target itself, every other cycle. One sensor step for TRVs and
# for cooling; an AC heating the air node sees it drop back 0.2-0.3 K right after a
# stop, so heating that an AC takes part in (also TRV + heat pump rooms, orchestrated
# or not) uses the bang-bang hysteresis. Cooling with 0.2 K let a sunny room sit above
# the cool target almost three times as long for ~7 % fewer starts (sim ekf-summer-ac).
MPC_START_HYSTERESIS = 0.1
# A direct AC's own run continues at most this far past the target (a typical unit deadband)
DIRECT_RUN_STOP_K = 0.5
_TEMP_EPSILON = 1e-6  # sensor floats like 20.899999999999 still read 20.9

# Minimum sample counts before MPC is allowed.
# Each EKF update covers ~3 min (EKF_UPDATE_MIN_DT), so these correspond
# to real-time requirements of ~3 h idle + ~1 h active-mode data.
MIN_IDLE_UPDATES = 60  # ~3 h of idle data at 3-min EKF intervals
MIN_ACTIVE_UPDATES = 20  # ~1 h of heating or cooling data


_SETBACK_RELEASE_ALL = frozenset(("heat", "cool"))


def acs_not_heating(room_config: dict, *, outdoor_heating_max: float) -> frozenset[str]:
    """The room's ACs that never heat: those set to cool only, all where the thermostats heat alone."""
    devices = room_config.get("devices", [])
    if ac_heating_excluded(room_config, outdoor_heating_max=outdoor_heating_max):
        return frozenset(get_ac_eids(devices))
    return get_cool_only_eids(devices)


def ac_heating_excluded(room_config: dict, *, outdoor_heating_max: float) -> bool:
    """None of the room's ACs heats, its thermostats heat alone.

    Heat only with thermostats (#476): a room with ACs only keeps heating with its heat
    pumps, and heat source orchestration is the explicit choice to heat with the AC as
    well (it runs with an external sensor only). Under orchestration an AC heating limit
    at or above the outdoor heating limit (``outdoor_heating_max``) means the AC may only
    cool: above that limit nothing heats, so the AC could never heat at all.
    """
    if not get_trv_eids(room_config.get("devices", [])):
        return False
    if room_config.get("heat_source_orchestration") and room_config.get("temperature_sensor"):
        ac_min_outdoor = room_config.get("heat_source_ac_min_outdoor", DEFAULT_HEAT_SOURCE_AC_MIN_OUTDOOR)
        return bool(ac_min_outdoor >= outdoor_heating_max)
    return bool(room_config.get("climate_mode") == CLIMATE_MODE_HEAT_ONLY)


def check_acs_can_heat(hass: HomeAssistant, room_config: dict, *, outdoor_heating_max: float) -> bool:
    """Check if any AC entity in the room supports heating and may heat."""
    not_heating = acs_not_heating(room_config, outdoor_heating_max=outdoor_heating_max)
    for eid in get_ac_eids(room_config.get("devices", [])):
        if eid in not_heating:
            continue
        state = hass.states.get(eid)
        if state is None:
            continue
        modes = _effective_ac_modes(state)
        if "heat" in modes or "heat_cool" in modes or "auto" in modes:
            return True
    return False


def get_can_heat_cool(
    room_config: dict,
    outdoor_temp: float | None = None,
    outdoor_cooling_min: float = DEFAULT_OUTDOOR_COOLING_MIN,
    outdoor_heating_max: float = DEFAULT_OUTDOOR_HEATING_MAX,
    acs_can_heat: bool = False,
    *,
    override_active: bool = False,
) -> tuple[bool, bool]:
    """Determine whether heating/cooling are allowed for a room.

    Accounts for climate_mode, device availability, and outdoor temperature
    gating.  This is the single source of truth — used by coordinator,
    controller, and analytics.

    When *acs_can_heat* is True, ACs that support heating (heat pumps)
    contribute to the heating capability of the room.

    When *override_active* is True, outdoor temperature gating is bypassed
    because the user has explicitly requested a specific target temperature.
    """
    climate_mode = room_config.get("climate_mode", "auto")
    can_heat = climate_mode != CLIMATE_MODE_COOL_ONLY and (
        bool(get_trv_eids(room_config.get("devices", []))) or acs_can_heat
    )
    can_cool = climate_mode != CLIMATE_MODE_HEAT_ONLY and bool(get_ac_eids(room_config.get("devices", [])))

    if outdoor_temp is not None and not override_active:
        if outdoor_temp > outdoor_heating_max:
            can_heat = False
        if outdoor_temp < outdoor_cooling_min:
            can_cool = False

    return can_heat, can_cool


def outdoor_pause(
    room_config: dict,
    current_temp: float | None,
    targets: TargetTemps,
    mode: str,
    outdoor_temp: float | None,
    outdoor_cooling_min: float,
    outdoor_heating_max: float,
    acs_can_heat: bool,
    shown: str | None = None,
) -> dict[str, Any] | None:
    """The side an outdoor limit holds back while the room would run it now (#269).

    ``{"mode", "outdoor", "limit"}`` for an idle room below its heat target (above its
    cool target) by the start hysteresis whose devices could heat (cool) but the outdoor
    temperature is past the limit. ``shown`` is the side the hint named last cycle: it stays
    until the room reaches its target, so a room hovering at the edge does not flicker. None under override, which lifts the limits (#198),
    and for a side the room does not have (a cool only room below its target is wanted).
    """
    if current_temp is None or outdoor_temp is None or mode != MODE_IDLE or is_override_active(room_config):
        return None
    can_heat, can_cool = get_can_heat_cool(room_config, acs_can_heat=acs_can_heat)
    heat_margin = 0.0 if shown == MODE_HEATING else MPC_START_HYSTERESIS
    cool_margin = 0.0 if shown == MODE_COOLING else MPC_START_HYSTERESIS
    if (
        can_heat
        and outdoor_temp > outdoor_heating_max
        and targets.heat is not None
        and current_temp < targets.heat - heat_margin - _TEMP_EPSILON
    ):
        return {"mode": MODE_HEATING, "outdoor": round(outdoor_temp, 1), "limit": outdoor_heating_max}
    if (
        can_cool
        and outdoor_temp < outdoor_cooling_min
        and targets.cool is not None
        and current_temp > targets.cool + cool_margin + _TEMP_EPSILON
    ):
        return {"mode": MODE_COOLING, "outdoor": round(outdoor_temp, 1), "limit": outdoor_cooling_min}
    return None


def outdoor_gate_limits(outdoor_known: bool, cooling_min: float, heating_max: float) -> tuple[float, float]:
    """Optimizer outdoor gate as (cooling_min, heating_max), open when the outdoor temperature is unknown.

    Without a reading or forecast the horizon is DEFAULT_OUTDOOR_TEMP_FALLBACK, a placeholder
    below the cooling minimum; gating on it barred the room from cooling (#464).
    get_can_heat_cool() does not gate on a missing reading either.
    """
    if outdoor_known:
        return cooling_min, heating_max
    return float("-inf"), float("inf")


def fill_missing_targets(heat: float | None, cool: float | None, fallback: float) -> tuple[float, float]:
    """Give the optimizer a numeric (heat, cool) pair for a possibly one-sided target.

    ``None`` means "no demand on that side". With both sides missing the room is
    held where it is (``fallback``). A missing heat target must not be filled with
    a room temperature above the cool target: the optimizer raises the cool target
    to at least the heat target, so a cooling-only override (``heat=None``) would
    otherwise be lifted to the current room temperature and never cool (#388).
    """
    if cool is None:
        return (fallback, fallback) if heat is None else (heat, fallback)
    if heat is None:
        return min(fallback, cool), cool
    return heat, cool


def heat_start_hysteresis(ac_heats: bool, has_trvs: bool) -> float:
    """Distance below the heat target a fast heating run starts at (see MPC_START_HYSTERESIS)."""
    return BANGBANG_HEAT_HYSTERESIS if ac_heats or not has_trvs else MPC_START_HYSTERESIS


def is_valve_modulating(devices: list[dict], acs_can_heat: bool, has_external_sensor: bool) -> bool:
    """True when the room heats only through TRVs with direct valve control (#413).

    Such a room holds the valve at the power it needs instead of switching a boosted
    setpoint on and off. A heat-capable AC or a TRV on a setpoint keeps the on/off rules.
    """
    trvs = get_trv_eids(devices)
    return has_external_sensor and not acs_can_heat and bool(trvs) and set(trvs) <= set(get_valve_entities(devices))


def valve_demand(
    model: Any,
    current_temp: float,
    outdoor_temp: float,
    target: float,
    *,
    q_solar: float,
    q_occupancy: float,
) -> float:
    """Valve opening (0-1) for a room with direct valve control (#413), 0.0 without demand.

    The share of full heating power that holds *target* against the learned losses, sun
    and occupancy, plus 100 % per ``VALVE_PROPORTIONAL_BAND_K`` below it. The optimizer's
    closed form is a 5-min deadbeat with an energy bias: it saturates a step below the
    target and finds no demand right at it, so a valve would still switch on and off.
    """
    if model.Q_heat <= 0:
        return 0.0
    hold = model.U * (target - outdoor_temp) - model.Q_solar * q_solar - model.Q_occupancy * q_occupancy
    pf = hold / model.Q_heat + (target - current_temp) / VALVE_PROPORTIONAL_BAND_K
    return min(1.0, pf) if pf > 0.0 else 0.0


def is_slow_heat(min_run_blocks: int) -> bool:
    """A heating system with a longer min run than an AC (UFH) must start before the drift."""
    return min_run_blocks > get_min_run_blocks("", PLAN_DT_MINUTES)


def compute_horizon_blocks(model: Any, current_temp: float, target_temp: float | None) -> int:
    """Adaptive MPC horizon in blocks: long enough to reach the target, at least MIN_HORIZON_HOURS."""
    if target_temp is None:
        return int(MIN_HORIZON_HOURS * 60 / PLAN_DT_MINUTES)
    delta = abs(current_temp - target_temp) + 3.0  # extra margin
    # The slower direction sets the horizon: a heat-only room keeps the untrained default
    # cooling rate, and taking the faster one cut a slow room's pre-heat window to 2 h.
    # Q_fast: the air pull-down of an AC room is part of how fast it reaches the target.
    rates = [q for q in (model.Q_heat, model.Q_cool + model.Q_fast) if q > 0]
    if rates:
        rate = min(rates) / (model.C * 60)  # °C/min approx
        if rate > 0:
            est_minutes = delta / rate
            horizon_minutes = min(MAX_HORIZON_HOURS * 60, max(MIN_HORIZON_HOURS * 60, est_minutes * HORIZON_MULTIPLIER))
            return max(24, int(horizon_minutes / PLAN_DT_MINUTES))
    return int(MIN_HORIZON_HOURS * 60 / PLAN_DT_MINUTES)  # default 24 blocks = 2h


def gentle_power(
    optimizer: MPCOptimizer,
    mode: str,
    current_temp: float,
    outdoor_temp: float,
    target: float,
    *,
    q_solar: float,
    q_residual: float,
    q_occupancy: float,
    rebound_charge: float | None = None,
) -> float:
    """Closed-form power for a min-run continuation of *mode*, at least MIN_POWER_FRACTION."""
    pf, pf_mode = optimizer.compute_optimal_power(
        current_temp,
        outdoor_temp,
        target,
        PLAN_DT_MINUTES,
        q_solar=q_solar,
        q_residual=q_residual,
        q_occupancy=q_occupancy,
        rebound_charge=rebound_charge,
    )
    return max(pf, MIN_POWER_FRACTION) if pf_mode == mode else MIN_POWER_FRACTION


def decide_mpc_action(
    action: str,
    power_fraction: float,
    current_temp: float,
    heat_target_series: list[float],
    cool_target_series: list[float],
    *,
    guard_blocks: int,
    slow_heat: bool,
    previous_mode: str,
    heat_in_min_run: bool,
    cool_in_min_run: bool,
    can_heat: bool,
    can_cool: bool,
    heat_hysteresis: float,
    idle_drift: Callable[[float], float],
    continuation_power: Callable[[str, float], float],
    area_id: str | None = None,
    valve_demand: Callable[[float], float] | None = None,
) -> tuple[str, float]:
    """Apply the controller's rules to the optimizer's first block.

    Shared by ``MPCController._evaluate_mpc`` and the analytics prediction, so the
    prediction line follows what RoomMind actually does. Pure apart from the two
    callbacks: ``idle_drift(minutes)`` predicts the room without HVAC,
    ``continuation_power(mode, target)`` gives the power of a min-run continuation.
    ``area_id`` enables the hard-ceiling log lines (the prediction passes None).
    ``valve_demand(target)`` (holding power plus proportional term, 0.0 without demand,
    see ``valve_demand``) marks a room with direct valve control, see ``_valve_action``.

    Order: hard ceiling, model guard, then the switching hysteresis.
    """
    near_heat = heat_target_series[:guard_blocks]
    near_cool = cool_target_series[:guard_blocks]

    # Hard ceiling: force idle when significantly past target, regardless
    # of model predictions or min-run window.  Prevents runaway
    # heating/cooling from a miscalibrated thermal model (#152).
    if near_heat and action == MODE_HEATING and current_temp > max(near_heat) + HARD_OVERSHOOT_CEILING:
        if area_id is not None:
            _LOGGER.info(
                "Hard ceiling: suppressing HEATING for %s at %.1f°C (target max %.1f°C + %.1f°C ceiling)",
                area_id,
                current_temp,
                max(near_heat),
                HARD_OVERSHOOT_CEILING,
            )
        action = MODE_IDLE
        power_fraction = 0.0
    elif near_cool and action == MODE_COOLING and current_temp < min(near_cool) - HARD_OVERSHOOT_CEILING:
        if area_id is not None:
            _LOGGER.info(
                "Hard ceiling: suppressing COOLING for %s at %.1f°C (target min %.1f°C - %.1f°C ceiling)",
                area_id,
                current_temp,
                min(near_cool),
                HARD_OVERSHOOT_CEILING,
            )
        action = MODE_IDLE
        power_fraction = 0.0

    # Model-based guard: suppress when model predicts temp stays past
    # target, but allow pre-heating when a drift is predicted. Only a slow
    # heating system may start early: a fast one catches the drift once it
    # happens, and an AC's fast air node makes the 1-node model predict steep
    # drifts that would restart it right after every stop.
    elif near_heat and action == MODE_HEATING and current_temp >= max(near_heat):
        if slow_heat and idle_drift(guard_blocks * PLAN_DT_MINUTES) < min(near_heat) - GUARD_PREDICTION_MARGIN:
            pass  # model predicts dip — allow optimizer's HEAT decision
        elif not heat_in_min_run:
            action = MODE_IDLE
            power_fraction = 0.0
    elif near_cool and action == MODE_COOLING and current_temp <= min(near_cool):
        if not cool_in_min_run:
            action = MODE_IDLE
            power_fraction = 0.0

    # Switching hysteresis. The optimizer has no memory: it started the moment the
    # room read below the target and stopped the moment it read above, so a sensor
    # resolution step (or an AC's air node relaxing right after a stop) switched the
    # device every 30 s cycle. A run only starts past the start hysteresis, unless a
    # stricter target is coming up (pre-heating/pre-cooling stays the optimizer's
    # call), and a run the optimizer wants to end stays on until its minimum run time
    # is over, at gentle power. A slow heating system (UFH) keeps the optimizer's
    # heating decisions as they are. The hard ceiling still ends a run at once (it set
    # IDLE above, and the room is then beyond ``target + ceiling``, where nothing here
    # re-enables it).
    heat_now = heat_target_series[0]
    cool_now = cool_target_series[0]
    heat_rising = max(near_heat) > heat_now
    cool_falling = min(near_cool) < cool_now

    if valve_demand is not None and not slow_heat and can_heat and previous_mode == MODE_HEATING:
        if action != MODE_COOLING and current_temp < max(near_heat) + HARD_OVERSHOOT_CEILING:
            return _valve_action(action, power_fraction, current_temp, heat_now, heat_rising, valve_demand)

    if action == MODE_HEATING:
        if not slow_heat and previous_mode != MODE_HEATING and not heat_rising:
            if current_temp > heat_now - heat_hysteresis - _TEMP_EPSILON:
                return MODE_IDLE, 0.0
    elif action == MODE_COOLING:
        if previous_mode != MODE_COOLING and not cool_falling:
            if current_temp < cool_now + MPC_START_HYSTERESIS + _TEMP_EPSILON:
                return MODE_IDLE, 0.0
    elif (
        not slow_heat
        and previous_mode == MODE_HEATING
        and can_heat
        and current_temp < max(near_heat) + HARD_OVERSHOOT_CEILING
        and heat_in_min_run
    ):
        return MODE_HEATING, continuation_power(MODE_HEATING, heat_now)
    elif (
        previous_mode == MODE_COOLING
        and can_cool
        and current_temp > min(near_cool) - HARD_OVERSHOOT_CEILING
        and cool_in_min_run
    ):
        return MODE_COOLING, continuation_power(MODE_COOLING, cool_now)
    if valve_demand is not None and action == MODE_HEATING and not slow_heat and not heat_rising:
        # A valve start runs at what the room needs, not at the optimizer's full-power fallback
        return action, max(valve_demand(heat_now), MIN_POWER_FRACTION)
    return action, power_fraction


def _valve_action(
    action: str,
    power_fraction: float,
    current_temp: float,
    heat_now: float,
    heat_rising: bool,
    valve_demand: Callable[[float], float],
) -> tuple[str, float]:
    """A running room with direct valve control holds the valve at the power it needs (#413).

    Setpoint TRVs open fully or not at all, so their runs stop at the target and restart
    below the start hysteresis. A valve can hold the room instead: below the target at
    least ``MIN_POWER_FRACTION`` (no stop right after a start), above it the demand, which
    falls to zero ``VALVE_PROPORTIONAL_BAND_K`` x holding share past the target. A rising target in the
    guard window keeps the optimizer's own power (pre-heat).
    """
    if current_temp >= heat_now + VALVE_OVERSHOOT_STOP_K and not heat_rising:
        # A model that overrates the holding power would keep the valve open up to the hard ceiling
        return MODE_IDLE, 0.0
    demand = valve_demand(heat_now)
    if action == MODE_HEATING and heat_rising:
        return MODE_HEATING, max(power_fraction, demand)
    if current_temp < heat_now:
        return MODE_HEATING, max(demand, MIN_POWER_FRACTION)
    if demand > 0.0:
        return MODE_HEATING, demand
    return MODE_IDLE, 0.0


def infer_running_mode(
    hass: HomeAssistant, room_config: dict, before: float | None = None, *, outdoor_heating_max: float
) -> str | None:
    """Mode the room's devices run in right now, to seed the controller after a start.

    The previous mode lives in memory only: after a reload or restart a run inside the
    start hysteresis band (20.9 at a 21 target) would read as "idle" and be switched off
    once. A device counts when it reports ``hvac_action`` heating/cooling, unless the last
    command RoomMind sent it (kept across an integration reload) switched it off, which
    marks a manual switch-on; ``before`` (monotonic) limits that to commands sent before
    the start, not the ones of the first cycles. Devices disagreeing on the direction
    seed nothing. None while a device has no usable state yet (Zigbee TRVs are
    unavailable for a while after a restart): the caller asks again in the next cycle.
    """
    heating = cooling = False
    # An AC sitting heating out may still run from an older release; that is no run of this
    # room. Where it still cools (an AC barred from heating in an auto room), its cooling counts.
    sitting_out = acs_not_heating(room_config, outdoor_heating_max=outdoor_heating_max)
    cools = room_config.get("climate_mode") != CLIMATE_MODE_HEAT_ONLY
    for eid in get_all_entity_ids(room_config.get("devices", [])):
        if eid in sitting_out and not cools:
            continue
        state = hass.states.get(eid)
        if state is None:
            continue
        if state.state in ("unavailable", "unknown"):
            return None
        last = _last_commands.get(eid)
        sent = _sent_at.get((eid, "set_hvac_mode"))
        if last is not None and last.get("hvac_mode") == "off" and (before is None or (sent or 0.0) < before):
            continue
        action = state.attributes.get("hvac_action")
        if action in ("heating", "preheating"):
            heating = heating or eid not in sitting_out
        elif action == "cooling":
            cooling = True
    if heating and not cooling:
        return MODE_HEATING
    if cooling and not heating:
        return MODE_COOLING
    return MODE_IDLE


def is_mpc_enabled(settings: dict | None) -> bool:
    """Return False when the user picked simple on/off control (``control_mode``)."""
    return bool((settings or {}).get("control_mode", DEFAULT_CONTROL_MODE) != CONTROL_MODE_BANGBANG)


def is_mpc_active(
    model_manager: RoomModelManager,
    area_id: str,
    can_heat: bool,
    can_cool: bool,
    current_temp: float,
    outdoor_temp: float,
    *,
    settings: dict | None = None,
    room_sides: tuple[bool, bool] | None = None,
) -> bool:
    """Check if MPC control is active for a room (the controller's gate).

    Used by coordinator and analytics. ``room_sides`` = (can_heat, can_cool) without the
    outdoor limits: when those limits close both sides, the sample gates judge the sides
    the room has. Without it a cool-only room in winter that never cooled read as ready
    (only the idle gate was left). The controller itself picks its path without it:
    nothing may run then, its MPC path idles too.
    """
    if not is_mpc_enabled(settings):
        return False
    model = model_manager.get_model(area_id)
    Q_check = model.Q_heat if can_heat else (-model.Q_cool if can_cool else 0.0)
    pred_std = model_manager.get_prediction_std(area_id, Q_check, current_temp, outdoor_temp, PLAN_DT_MINUTES)
    if pred_std >= MPC_MAX_PREDICTION_STD:
        return False

    if not can_heat and not can_cool and room_sides is not None:
        can_heat, can_cool = room_sides
    n_idle, n_heating, n_cooling = model_manager.get_mode_counts(area_id)
    if n_idle < MIN_IDLE_UPDATES:
        return False
    if can_heat and n_heating < MIN_ACTIVE_UPDATES:
        return False
    if can_cool and n_cooling < MIN_ACTIVE_UPDATES:
        return False
    return True


class MPCController:
    """MPC-based climate controller for a single room.

    Falls back to bang-bang with hysteresis when model confidence is low.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        room_config: dict,
        *,
        model_manager: RoomModelManager,
        outdoor_temp: float | None = None,
        outdoor_forecast: list[dict] | None = None,
        settings: dict | None = None,
        previous_mode: str = MODE_IDLE,
        has_external_sensor: bool = True,
        target_resolver: Callable[[float], TargetTemps | float] | None = None,
        schedule_target_resolver: Callable[[float], TargetTemps] | None = None,
        preheat_lead: Callable[[float], float | None] | None = None,
        q_solar: float = 0.0,
        room_solar: RoomSolar | None = None,
        latitude: float = 0.0,
        longitude: float = 0.0,
        cloud_series: list[float | None] | None = None,
        q_residual: float = 0.0,
        heating_system_type: str = "",
        residual_scale: float = 1.0,
        residual_tau: float | None = None,
        heat_run: tuple[float, float] | None = None,
        mode_on_since: float | None = None,
        idle_since: float | None = None,
        shading_factor: float = 1.0,
        q_occupancy: float = 0.0,
        q_rebound: float | None = None,
        previous_heat_sources: str = "none",
        head_offsets: HeadOffsetTracker | RoomHeadOffsets | None = None,
        price_level: str | None = None,
        planning_temp: float | None = None,
        device_setpoints: DeviceSetpointTracker | None = None,
    ) -> None:
        self.hass = hass
        self.room_config = room_config
        self.thermostats: list[str] = get_trv_eids(room_config.get("devices", []))
        self.acs: list[str] = get_ac_eids(room_config.get("devices", []))
        self._devices: list[dict] = room_config.get("devices", [])
        self._direct_eids: set[str] = get_direct_setpoint_eids(self._devices)
        self._direct_offsets: dict[str, float] = get_setpoint_offsets(self._devices)
        self._max_boosts: dict[str, float] = get_max_boosts(self._devices)
        self._valve_entities: dict[str, ValveEntities] = get_valve_entities(self._devices)
        self.climate_mode: str = room_config.get("climate_mode", "auto")
        self.outdoor_temp = outdoor_temp
        # Price level the orchestration follows (heat_source_price_aware), same as the coordinator's
        self.price_level = price_level
        self.outdoor_forecast = outdoor_forecast or []
        self.previous_mode = previous_mode
        self.has_external_sensor = has_external_sensor
        # Direct valve control needs RoomMind's own room sensor; Managed Mode keeps the TRV's setpoint
        self._valve_eids = self._valve_entities if has_external_sensor else {}
        # TRVs that take a valve position only while switched off (#537)
        self._valve_off_eids = get_valve_off_eids(self._devices) & set(self._valve_eids)
        self._model_manager = model_manager
        self._area_id = room_config.get("area_id", "unknown")
        self._target_resolver = target_resolver
        # Targets without the electricity price shift (only for rooms following the price)
        self._schedule_target_resolver = schedule_target_resolver
        # Pre-heat lead (s) a schedule block's ``preheat`` allows at a time; None: the room's switch alone
        self._preheat_lead = preheat_lead
        self.last_plan: MPCPlan | None = None
        self._peak_temps_unoccupied: list[float] | None = None
        self.q_solar = q_solar
        self._latitude = latitude
        self._longitude = longitude
        self._cloud_series = cloud_series or []
        self.q_residual = q_residual
        self._heating_system_type = heating_system_type
        # Learned multiplier on the residual heat profile, and the heating run in
        # progress as (minutes, power fraction): the plan weighs the heat that
        # stopping now would leave in the radiators (ResidualHeatTracker.get_run_state)
        self._residual_scale = residual_scale
        # Learned decay time of that afterglow (minutes); None uses the profile's
        self._residual_tau = residual_tau
        self._heat_run = heat_run
        # Room temperature the plan starts from while the sensor lags a radiator's afterglow
        # (AfterglowReading); None plans from the reading
        self._planning_temp = planning_temp
        # Heating system whose run rules apply this cycle (see _resolve_run_system)
        self._run_system = heating_system_type
        self._previous_heat_sources = previous_heat_sources
        self._mode_on_since = mode_on_since
        self._idle_since = idle_since
        self._shading_factor = shading_factor
        # Sun sensor (#303): its input already sits behind the covers, and forecasts follow its profile
        self._room_solar = room_solar
        self._q_solar_shaded = q_solar * shading_factor if room_solar is None else room_solar.q_effective
        self.q_occupancy = q_occupancy
        # AC rebound charge now (residual_heat); None leaves the air/mass term out
        self.q_rebound = q_rebound
        # Learned AC sensor offsets (device reading - room sensor); None leaves setpoints in the room frame
        self._head_offsets = head_offsets
        self._device_setpoints = device_setpoints
        self._idle_targets: TargetTemps | None = None
        self._force_off = False
        # Strictest heat / cool target within the MPC guard window (set by _evaluate_mpc)
        self._lead_heat: float | None = None
        self._lead_cool: float | None = None
        # What a running pre-heat/pre-cool aims at, for the live display (set by _evaluate_mpc)
        self.preheat: dict[str, Any] | None = None
        # hvac modes whose setback devices may switch off (set by _evaluate_mpc)
        self._setback_release: frozenset[str] = frozenset()
        # Only the MPC path can end a setback in off (set by _evaluate_mpc)
        self._planned = False
        # Devices the idle branch of async_apply holds at their setback target (#509)
        self.setback_eids: list[str] = []
        # A device serving several rooms (#276): lowest heating / highest cooling setpoint (°C) that
        # keeps its thermostat running although its own room is satisfied, see run_shared()
        self._setpoint_bound: float | None = None
        # Per device, the hvac modes its uniform-mode compressor group rules out (#533, set by async_apply)
        self._conflicting_modes: dict[str, frozenset[str]] = {}

        s = settings or {}
        self._mpc_enabled = is_mpc_enabled(s)
        self._compressor_groups: list[dict] = s.get("compressor_groups", [])
        self.outdoor_cooling_min = s.get("outdoor_cooling_min", DEFAULT_OUTDOOR_COOLING_MIN)
        self.outdoor_heating_max = s.get("outdoor_heating_max", DEFAULT_OUTDOOR_HEATING_MAX)

        # Comfort weight from UI slider (0-100, default 70 = comfort-biased).
        # Maps to optimizer w_comfort / w_energy ratio.
        cw = s.get("comfort_weight", 70)
        self._w_comfort = max(1.0, cw / 10.0)
        self._w_energy = max(1.0, (100 - cw) / 10.0)
        # With schedule blocks setting ``preheat`` the room's switch comes in per block
        # through the lead (a block may pre-heat in a room switched off), the slider stays.
        self._preheat_max_blocks = preheat_max_blocks(
            cw, PLAN_DT_MINUTES, enabled=preheat_lead is not None or room_config.get("preheat_enabled", True)
        )
        self._approach_rate = min(1.0, APPROACH_RATE_MIN + (1.0 - APPROACH_RATE_MIN) * cw / DEFAULT_COMFORT_WEIGHT)
        self._valve_modulating = is_valve_modulating(
            self._devices,
            check_acs_can_heat(hass, room_config, outdoor_heating_max=self.outdoor_heating_max),
            self.has_external_sensor,
        )
        self._ac_boost_delta = ac_boost_delta(cw)

    def run_shared(self, plans: Iterable[MPCController], setpoint_bound: float | None) -> None:
        """Drive one device for several rooms (#276): what their plans agree on, and the run's setpoint bound."""
        plans = list(plans)
        self._setpoint_bound = setpoint_bound
        self._planned = bool(plans) and all(p._planned for p in plans)
        if plans:
            self._setback_release = frozenset.intersection(*(p._setback_release for p in plans))

    async def async_evaluate(
        self,
        current_temp: float | None,
        targets: TargetTemps | float | None = None,
        *,
        target_temp: float | None | object = _SENTINEL,
    ) -> tuple[str, float]:
        """Evaluate what action to take. Returns (mode, power_fraction).

        Accepts TargetTemps for dual heat/cool targets or a single float
        for backward compatibility. ``target_temp`` keyword kept for callers
        that haven't migrated yet.
        """
        # Backward compat: accept legacy keyword
        if target_temp is not _SENTINEL:
            targets = target_temp  # type: ignore[assignment]

        # Backward compat: single float → TargetTemps(heat=val, cool=val)
        if not isinstance(targets, TargetTemps):
            t = targets
            targets = TargetTemps(heat=t, cool=t) if t is not None else TargetTemps(heat=None, cool=None)

        self._lead_heat = self._lead_cool = None
        self.preheat = None
        self._setback_release = frozenset()
        self._planned = False
        if not self.has_external_sensor:
            mode = self._evaluate_managed_mode(targets)
            return mode, 1.0  # managed mode: device self-regulates

        if not self._mpc_enabled:
            mode = self._evaluate_bangbang(current_temp, targets)
            return mode, 1.0 if mode != MODE_IDLE else 0.0

        # Use the model's prediction uncertainty to decide MPC vs bang-bang.
        # Compute std for the actual operating conditions (heating power as proxy).
        model = self._model_manager.get_model(self._area_id)
        can_heat, can_cool = self._get_can_heat_cool()
        Q_check = model.Q_heat if can_heat else (-model.Q_cool if can_cool else 0.0)
        T_out = self.outdoor_temp if self.outdoor_temp is not None else DEFAULT_OUTDOOR_TEMP_FALLBACK
        pred_std = self._model_manager.get_prediction_std(
            self._area_id,
            Q_check,
            current_temp or 20.0,
            T_out,
            PLAN_DT_MINUTES,
            q_solar=self.q_solar,
            q_residual=self.q_residual,
            q_occupancy=self.q_occupancy,
        )
        if pred_std < MPC_MAX_PREDICTION_STD and self._has_enough_data(can_heat, can_cool):
            plan_from = (
                self._planning_temp if self._planning_temp is not None and current_temp is not None else current_temp
            )
            return self._evaluate_mpc(plan_from, targets)
        # Bang-bang fallback: binary control (1.0 power) for fast EKF learning
        mode = self._evaluate_bangbang(current_temp, targets)
        return mode, 1.0 if mode != MODE_IDLE else 0.0

    def _has_enough_data(self, can_heat: bool, can_cool: bool) -> bool:
        """Check if the model has enough samples for reliable MPC."""
        n_idle, n_heating, n_cooling = self._model_manager.get_mode_counts(self._area_id)
        if n_idle < MIN_IDLE_UPDATES:
            return False
        # Require active-mode data for the modes this room can actually use
        if can_heat and n_heating < MIN_ACTIVE_UPDATES:
            return False
        if can_cool and n_cooling < MIN_ACTIVE_UPDATES:
            return False
        return True

    def _within_min_run(self, mode: str) -> bool:
        """Return True if the given mode is currently active and within its minimum run window.

        Used to prevent premature shutdown of slow heating systems (e.g. underfloor)
        that need a guaranteed minimum run time before being allowed to idle.
        """
        if self.previous_mode != mode or self._mode_on_since is None:
            return False
        # Cooling always runs on an AC; the UFH profile of a hybrid room is not its run time.
        if mode == MODE_HEATING:
            blocks = self._heat_min_run(self._run_system)
        else:
            blocks = get_min_run_blocks("", PLAN_DT_MINUTES)
        return (time.time() - self._mode_on_since) < blocks * PLAN_DT_MINUTES * 60

    def _heat_min_run(self, system: str) -> int:
        """Heating min run in blocks; one block for radiators whose learned stored heat is large."""
        group_run = ac_heat_min_run_blocks(
            self._devices,
            self._compressor_groups,
            run_system=system,
            room_system=self._heating_system_type,
            dt_minutes=PLAN_DT_MINUTES,
        )
        if group_run is not None:
            return group_run
        if not self._mpc_enabled:
            return get_min_run_blocks(system, PLAN_DT_MINUTES)
        return heat_min_run_blocks(
            system,
            PLAN_DT_MINUTES,
            q_heat=self._model_manager.get_model(self._area_id).Q_heat,
            scale=self._residual_scale,
            tau_minutes=self._residual_tau,
            fast_heater=check_acs_can_heat(self.hass, self.room_config, outdoor_heating_max=self.outdoor_heating_max),
        )

    def _direct_unit_running(self, mode: str, current_temp: float, targets: TargetTemps) -> bool:
        """Whether a run of *mode* is still a direct AC's own compressor run, which it ends itself.

        A direct unit holds the room target in its own deadband: its compressor starts
        past the target and stops on its own once through it. The min run, counted from
        RoomMind's start, ran out while the unit still idled, so the run was cut at the
        target a few minutes in and the starts doubled against the unit alone. Only when
        every AC in the run is direct, no TRV heats along on its boost, never into the target of the
        other side and at most ``DIRECT_RUN_STOP_K`` past the target: a unit reading warm (or
        reporting its mode as action) would otherwise cool on to the hard ceiling.
        """
        acs = set(self.acs)
        if mode == MODE_HEATING:
            acs -= acs_not_heating(self.room_config, outdoor_heating_max=self.outdoor_heating_max)
        if self.previous_mode != mode or not acs or not self._direct_eids.issuperset(acs):
            return False
        # Only an auto room has a target on the other side (cool_only mirrors heat onto cool)
        both_sides = self.climate_mode == "auto"
        if mode == MODE_HEATING:
            if (
                self.thermostats
                or targets.heat is None
                or current_temp >= targets.heat + DIRECT_RUN_STOP_K
                or (both_sides and targets.cool is not None and current_temp >= targets.cool)
            ):
                return False
            running: tuple[str, ...] = ("heating", "preheating", "defrosting")
        else:
            if (
                targets.cool is None
                or current_temp <= targets.cool - DIRECT_RUN_STOP_K
                or (both_sides and targets.heat is not None and current_temp <= targets.heat)
            ):
                return False
            running = ("cooling",)
        for eid in acs:
            state = self.hass.states.get(eid)
            if (
                state is not None
                and state.state not in ("unavailable", "unknown", "off")
                and state.attributes.get("hvac_action") in running
            ):
                return True
        return False

    def _setback_hold_over(self) -> bool:
        """Whether the room has been idle long enough for a setback device to switch off."""
        if self.previous_mode != MODE_IDLE or self._idle_since is None:
            return False
        return time.time() - self._idle_since >= SETBACK_HOLD_MINUTES * 60

    def _resolve_run_system(self, current_temp: float | None, heat_target: float | None) -> str:
        """Heating system whose run rules (min run, drift pre-heat, no start hysteresis) apply.

        Heat source orchestration closes a small gap with the AC alone; the UFH rules of
        the room would then hold that AC for 30 min and let it pre-heat on a predicted
        drift. Asks the orchestrator which sources a heating run would use now (with its
        hysteresis on the sources of the running run; from idle at the target the
        preferred one, so a mild day gets no drift pre-heat the AC would have to carry)
        and falls back to the running sources when it has no answer.
        """
        system = self._heating_system_type
        if (
            system
            and self.room_config.get("heat_source_orchestration", False)
            and self.has_external_sensor
            and self.thermostats
            and self.acs
            and not ac_heating_excluded(self.room_config, outdoor_heating_max=self.outdoor_heating_max)
        ):
            plan = evaluate_heat_sources(
                room_config=self.room_config,
                mode=MODE_HEATING,
                power_fraction=1.0,
                current_temp=current_temp,
                target_temp=heat_target,
                outdoor_temp=self.outdoor_temp,
                previous_active_sources=self._previous_heat_sources,
                hass=self.hass,
                price_level=self.price_level,
            )
            sources = (
                plan.active_sources
                if plan is not None and plan.active_sources != "none"
                else self._previous_heat_sources
            )
            if sources == "secondary":
                system = ""
        self._run_system = system
        return system

    def _predict_idle_drift(self, current_temp: float, dt_minutes: float) -> float:
        """Predict room temperature assuming no active HVAC over *dt_minutes*.

        Used by the safety guard to check whether temperature will drift below
        (or above) target before suppressing optimizer recommendations.
        """
        model = self._model_manager.get_model(self._area_id)
        T_out = self.outdoor_temp if self.outdoor_temp is not None else DEFAULT_OUTDOOR_TEMP_FALLBACK
        return model.predict(
            current_temp,
            T_out,
            Q_active=0.0,
            dt_minutes=dt_minutes,
            q_solar=self._q_solar_shaded,
            q_residual=self.q_residual,
            q_occupancy=self.q_occupancy,
            q_rebound=None if self.q_rebound is None else mean_rebound(self.q_rebound, False, dt_minutes),
        )

    def _evaluate_mpc(
        self,
        current_temp: float | None,
        targets: TargetTemps,
    ) -> tuple[str, float]:
        """MPC evaluation — use optimizer to determine action and power fraction."""
        if current_temp is None or (targets.heat is None and targets.cool is None):
            return MODE_IDLE, 0.0

        model = self._model_manager.get_model(self._area_id)
        can_heat, can_cool = self._get_can_heat_cool()

        # Use heat target for horizon computation (heating is most common)
        horizon_target = targets.heat if targets.heat is not None else targets.cool
        horizon_blocks = self._compute_horizon_blocks(model, current_temp, horizon_target)

        # Build outdoor series from forecast or current temp
        outdoor_series = self._build_outdoor_series(horizon_blocks)

        # Build solar series from forecast cloud coverage
        solar_series = self._build_solar_series(horizon_blocks)

        # Build residual heat series (decaying from current q_residual)
        residual_series = self._build_residual_series(horizon_blocks)

        # Build occupancy heat series (constant over horizon)
        occupancy_series = [self.q_occupancy] * horizon_blocks

        # Build dual target series with schedule lookahead for pre-heating/pre-cooling.
        # None values (from "off" action) are replaced with current_temp so the
        # optimizer sees "no deviation needed = idle optimal".
        # The unfilled series keep None, so the lead target for direct devices never
        # becomes the room temperature a "no target" block was filled with.
        raw_heat: list[float | None] = []
        raw_cool: list[float | None] = []
        # Targets without the price shift, only for naming a pre-heat (a cheap-hour charge is none)
        shown_targets: list[TargetTemps] = []
        shown_resolver: Callable[[float], TargetTemps] | None = None
        schedule_heat_series: list[float] | None = None
        schedule_cool_series: list[float] | None = None
        now = time.time()
        lead_blocks: list[int | None] | None = None
        if self._target_resolver is not None:
            dt_seconds = PLAN_DT_MINUTES * 60
            raw_targets = [self._target_resolver(now + i * dt_seconds) for i in range(horizon_blocks)]
            if self._preheat_lead is not None:
                lead_blocks = [
                    preheat_lead_blocks(self._preheat_lead(now + i * dt_seconds), PLAN_DT_MINUTES)
                    for i in range(horizon_blocks)
                ]
            elif not self.room_config.get("preheat_enabled", True):
                lead_blocks = [0] * horizon_blocks
            # Extract separate heat and cool series from TargetTemps
            if raw_targets and isinstance(raw_targets[0], TargetTemps):
                pairs = cast(list[TargetTemps], raw_targets)
                raw_heat = [t.heat for t in pairs]
                raw_cool = [t.cool for t in pairs]
                filled = [fill_missing_targets(t.heat, t.cool, current_temp) for t in pairs]
                heat_target_series = [h for h, _ in filled]
                cool_target_series = [c for _, c in filled]
                shown_targets = pairs
                shown_resolver = cast(Callable[[float], TargetTemps], self._target_resolver)
                if self._schedule_target_resolver is not None:
                    shown_resolver = self._schedule_target_resolver
                    shown_targets = [
                        self._schedule_target_resolver(now + i * dt_seconds) for i in range(horizon_blocks)
                    ]
                    schedule_filled = [fill_missing_targets(t.heat, t.cool, current_temp) for t in shown_targets]
                    schedule_heat_series = [h for h, _ in schedule_filled]
                    schedule_cool_series = [c for _, c in schedule_filled]
            else:
                # Legacy resolver returning float|None
                float_targets = cast(list[float | None], raw_targets)
                raw_heat = list(float_targets)
                raw_cool = list(float_targets)
                heat_target_series = [t if t is not None else current_temp for t in float_targets]
                cool_target_series = list(heat_target_series)
        else:
            fallback_h, fallback_c = fill_missing_targets(targets.heat, targets.cool, current_temp)
            heat_target_series = [fallback_h] * horizon_blocks
            cool_target_series = [fallback_c] * horizon_blocks

        run_system = self._resolve_run_system(current_temp, targets.heat)
        # A pre-heat towards a stricter upcoming target can run on other sources than the
        # target in force suggests (orchestration: AC alone instead of the floor). Plan once
        # more with the rules of those sources, else the AC was started on the floor's
        # schedule and stopped by its own rules the next cycle.
        for _pass in range(2):
            min_run = self._heat_min_run(run_system)

            cooling_min, heating_max = outdoor_gate_limits(
                self.outdoor_temp is not None or bool(self.outdoor_forecast),
                self.outdoor_cooling_min,
                self.outdoor_heating_max,
            )

            acs_can_heat = check_acs_can_heat(self.hass, self.room_config, outdoor_heating_max=self.outdoor_heating_max)
            optimizer = MPCOptimizer(
                model=model,
                can_heat=can_heat,
                can_cool=can_cool,
                w_comfort=self._w_comfort,
                w_energy=self._w_energy,
                outdoor_cooling_min=cooling_min,
                outdoor_heating_max=heating_max,
                min_run_blocks=min_run,
                cool_min_run_blocks=get_min_run_blocks("", PLAN_DT_MINUTES),
                override_active=is_override_active(self.room_config),
                heating_system_type=run_system,
                approach_rate=self._approach_rate,
                start_penalty=slow_start_penalty(min_run, PLAN_DT_MINUTES),
                fast_heater_shares_model=acs_can_heat,
                ac_heats_alone=acs_can_heat and not self.thermostats,
                preheat_max_blocks=self._preheat_max_blocks,
                residual_scale=self._residual_scale,
                residual_tau=self._residual_tau,
                preheat_lead_blocks=lead_blocks,
            )

            plan = optimizer.optimize(
                T_room=current_temp,
                T_outdoor_series=outdoor_series,
                heat_target_series=heat_target_series,
                cool_target_series=cool_target_series,
                dt_minutes=PLAN_DT_MINUTES,
                solar_series=solar_series,
                residual_series=residual_series,
                occupancy_series=occupancy_series,
                initial_mode=self.previous_mode,
                rebound_charge=self.q_rebound,
                heat_run=self._heat_run,
                schedule_heat_series=schedule_heat_series,
                schedule_cool_series=schedule_cool_series,
            )
            self.last_plan = plan
            # Shading can attenuate solar gain, never the body heat of whoever just
            # walked in, so the cover logic reads a peak computed without it (#418).
            # Replaying the plan keeps the control decision itself untouched.
            _unoccupied = (
                optimizer.simulate_plan(
                    plan,
                    current_temp,
                    outdoor_series,
                    PLAN_DT_MINUTES,
                    solar_series=solar_series,
                    residual_series=residual_series,
                    occupancy_series=None,
                    rebound_charge=self.q_rebound,
                )
                if self.q_occupancy > 0
                else None
            )
            self._peak_temps_unoccupied = _unoccupied if _unoccupied and len(_unoccupied) > 1 else None

            # The guard horizon scales with heating system response time and
            # matches the optimizer's per-system lookahead (read from the plan) so
            # mild-weather UFH pre-heat decisions don't get suppressed by a short
            # drift check.
            guard_blocks = max(SAFETY_GUARD_MIN_BLOCKS, min_run, plan.lookahead_blocks, plan.preheat_blocks + 1)
            slow_heat = is_slow_heat(min_run)
            # A stricter target the lead does not reach yet neither starts nor aims a run (#565)
            near_heat, near_cool = visible_heat_cool(
                heat_target_series, cool_target_series, lead_blocks, slow_heat=slow_heat
            )
            window_heat = raw_heat[:guard_blocks]
            window_cool = visible_targets(raw_cool[:guard_blocks], lead_blocks, heating=False)
            if not slow_heat:
                window_heat = visible_targets(window_heat, lead_blocks, heating=True)
            lead_heat = [h for h in window_heat if h is not None]
            lead_cool = [c for c in window_cool if c is not None]
            self._lead_heat = max(lead_heat) if lead_heat else None
            self._lead_cool = min(lead_cool) if lead_cool else None
            outdoor_now = outdoor_series[0]
            action = decide_mpc_action(
                plan.get_current_action(),
                plan.get_current_power_fraction(),
                current_temp,
                near_heat,
                near_cool,
                guard_blocks=guard_blocks,
                slow_heat=slow_heat,
                previous_mode=self.previous_mode,
                heat_in_min_run=(
                    self._within_min_run(MODE_HEATING) or self._direct_unit_running(MODE_HEATING, current_temp, targets)
                ),
                cool_in_min_run=(
                    self._within_min_run(MODE_COOLING) or self._direct_unit_running(MODE_COOLING, current_temp, targets)
                ),
                can_heat=can_heat,
                can_cool=can_cool,
                heat_hysteresis=heat_start_hysteresis(
                    check_acs_can_heat(self.hass, self.room_config, outdoor_heating_max=self.outdoor_heating_max),
                    bool(self.thermostats),
                ),
                idle_drift=lambda minutes: self._predict_idle_drift(current_temp, minutes),
                continuation_power=partial(self._gentle_power, optimizer, current_temp, outdoor_now),
                area_id=self._area_id,
                valve_demand=(
                    partial(self._valve_demand, model, current_temp, outdoor_now) if self._valve_modulating else None
                ),
            )
            if (
                _pass
                or action[0] != MODE_HEATING
                or targets.heat is None
                or self._lead_heat is None
                or self._lead_heat <= targets.heat
            ):
                break
            lead_system = self._resolve_run_system(current_temp, self._lead_heat)
            if lead_system == run_system:
                break
            run_system = lead_system
        self.preheat = (
            self._preheat_display(
                action[0],
                current_temp,
                self._visible_window(shown_targets[:guard_blocks], lead_blocks, slow_heat),
                now,
                shown_resolver,
            )
            if shown_resolver is not None
            else None
        )
        self._planned = True
        if action[0] == MODE_IDLE and self._setback_hold_over() and len(plan.actions) >= SETBACK_RELEASE_BLOCKS:
            ahead = plan.actions[:SETBACK_RELEASE_BLOCKS]
            self._setback_release = frozenset(
                hvac for hvac, run in (("heat", MODE_HEATING), ("cool", MODE_COOLING)) if run not in ahead
            )
        return action

    @staticmethod
    def _visible_window(
        window: list[TargetTemps], leads: list[int | None] | None, slow_heat: bool
    ) -> list[TargetTemps]:
        if leads is None:
            return window
        heat = [t.heat for t in window]
        if not slow_heat:
            heat = visible_targets(heat, leads, heating=True)
        cool = visible_targets([t.cool for t in window], leads, heating=False)
        return [TargetTemps(heat=h, cool=c) for h, c in zip(heat, cool, strict=True)]

    @staticmethod
    def _preheat_display(
        mode: str,
        current_temp: float,
        window: list[TargetTemps],
        now: float,
        resolve: Callable[[float], TargetTemps],
    ) -> dict[str, Any] | None:
        """The stricter target a run heats (cools) ahead of and when it starts, else None.

        Only while the room already meets the target in force: below it the run would heat
        anyway and naming a later block would be wrong. *window* is the guard window
        without the price shift, sampled by *resolve* every plan block; the start is looked
        up between the two samples, else a 06:00 block read 06:04.
        """
        if mode not in (MODE_HEATING, MODE_COOLING) or not window:
            return None
        heating = mode == MODE_HEATING
        values = [t.heat if heating else t.cool for t in window]
        current = values[0]
        if current is None:
            return None
        if heating and current_temp < current or not heating and current_temp > current:
            return None
        known = [v for v in values if v is not None]
        lead = max(known) if heating else min(known)
        if abs(lead - current) < 0.05:
            return None
        index = values.index(lead)
        step = PLAN_DT_MINUTES * 60
        lo, hi = now + (index - 1) * step, now + index * step
        while hi - lo > 10:
            mid = (lo + hi) / 2
            at_mid = resolve(mid)
            side = at_mid.heat if heating else at_mid.cool
            if side is not None and abs(side - lead) < 0.05:
                hi = mid
            else:
                lo = mid
        return {"mode": mode, "target": lead, "at": math.ceil(hi)}

    def _gentle_power(
        self, optimizer: MPCOptimizer, current_temp: float, outdoor_temp: float, mode: str, target: float
    ) -> float:
        """Closed-form power for *mode*, at least MIN_POWER_FRACTION."""
        return gentle_power(
            optimizer,
            mode,
            current_temp,
            outdoor_temp,
            target,
            q_solar=self._q_solar_shaded,
            q_residual=self.q_residual,
            q_occupancy=self.q_occupancy,
            rebound_charge=self.q_rebound,
        )

    def _valve_demand(self, model: Any, current_temp: float, outdoor_temp: float, target: float) -> float:
        return valve_demand(
            model,
            current_temp,
            outdoor_temp,
            target,
            q_solar=self._q_solar_shaded,
            q_occupancy=self.q_occupancy,
        )

    def _evaluate_bangbang(
        self,
        current_temp: float | None,
        targets: TargetTemps,
    ) -> str:
        """Fallback: bang-bang with hysteresis and dead-band support."""
        if current_temp is None:
            return MODE_IDLE

        self._resolve_run_system(current_temp, targets.heat)
        can_heat, can_cool = self._get_can_heat_cool()
        heat_target = targets.heat
        cool_target = targets.cool

        # Mode stickiness. While the model learns, the min run keeps a run going past the
        # target only up to the hard ceiling: a strong AC in a small room otherwise ran its
        # min run at full boost and overheated by 4-8 K. Power stays binary (an AC does not
        # deliver a throttled fraction, the EKF learned a 3x heating rate from one). Simple
        # mode and slow heating systems keep the plain rule (UFH + split: the shorter
        # learning runs left the screed idle for hours on one seed).
        capped = self._mpc_enabled and not is_slow_heat(get_min_run_blocks(self._run_system, PLAN_DT_MINUTES))
        ceiling = HARD_OVERSHOOT_CEILING if capped else math.inf
        if self.previous_mode == MODE_HEATING and can_heat and heat_target is not None:
            if (
                current_temp < heat_target
                or (self._within_min_run(MODE_HEATING) and current_temp < heat_target + ceiling)
                or self._direct_unit_running(MODE_HEATING, current_temp, targets)
            ):
                return MODE_HEATING
            return MODE_IDLE

        if self.previous_mode == MODE_COOLING and can_cool and cool_target is not None:
            if (
                current_temp > cool_target
                or (self._within_min_run(MODE_COOLING) and current_temp > cool_target - ceiling)
                or self._direct_unit_running(MODE_COOLING, current_temp, targets)
            ):
                return MODE_COOLING
            return MODE_IDLE

        # From idle: threshold to start
        if can_heat and heat_target is not None and current_temp < heat_target - BANGBANG_HEAT_HYSTERESIS:
            return MODE_HEATING

        if can_cool and cool_target is not None and current_temp > cool_target + BANGBANG_COOL_HYSTERESIS:
            return MODE_COOLING

        return MODE_IDLE

    def _evaluate_managed_mode(self, targets: TargetTemps) -> str:
        """Managed Mode: device self-regulates.

        In auto mode with both thermostats and ACs, both device types
        are activated (each with its own target temp) and self-regulate
        independently.  async_apply handles this via has_external_sensor.
        The returned mode is used for display and outdoor gating only.
        """
        if targets.heat is None and targets.cool is None:
            return MODE_IDLE

        can_heat, can_cool = self._get_can_heat_cool()

        if self.climate_mode == CLIMATE_MODE_COOL_ONLY:
            return MODE_COOLING if can_cool else MODE_IDLE

        if self.climate_mode == CLIMATE_MODE_HEAT_ONLY:
            return MODE_HEATING if can_heat else MODE_IDLE

        # Auto mode: activate all available, non-gated device types.
        # Both thermostats and ACs get their respective target temps and self-regulate.
        if can_heat and can_cool:
            # Both available — display mode based on season heuristic
            return MODE_HEATING
        if can_heat:
            return MODE_HEATING
        if can_cool and targets.cool is not None:
            return MODE_COOLING
        return MODE_IDLE

    def can_heat_cool(self) -> tuple[bool, bool]:
        """Whether the room may heat / cool now (climate mode, outdoor limits, override)."""
        return self._get_can_heat_cool()

    def _get_can_heat_cool(self) -> tuple[bool, bool]:
        """Determine whether heating/cooling are allowed based on climate mode."""
        _override = is_override_active(self.room_config)
        can_heat, can_cool = get_can_heat_cool(
            self.room_config,
            self.outdoor_temp,
            self.outdoor_cooling_min,
            self.outdoor_heating_max,
            acs_can_heat=check_acs_can_heat(self.hass, self.room_config, outdoor_heating_max=self.outdoor_heating_max),
            override_active=_override,
        )

        if self.outdoor_temp is not None:
            if _override and (
                self.outdoor_temp < self.outdoor_cooling_min or self.outdoor_temp > self.outdoor_heating_max
            ):
                _LOGGER.debug(
                    "%s: override active, outdoor gate bypassed (outdoor=%.1f, cooling_min=%.1f, heating_max=%.1f)",
                    self._area_id,
                    self.outdoor_temp,
                    self.outdoor_cooling_min,
                    self.outdoor_heating_max,
                )
            elif not _override:
                if self.outdoor_temp < self.outdoor_cooling_min:
                    _LOGGER.debug(
                        "%s: outdoor gate blocking cooling (outdoor=%.1f < cooling_min=%.1f)",
                        self._area_id,
                        self.outdoor_temp,
                        self.outdoor_cooling_min,
                    )
                if self.outdoor_temp > self.outdoor_heating_max:
                    _LOGGER.debug(
                        "%s: outdoor gate blocking heating (outdoor=%.1f > heating_max=%.1f)",
                        self._area_id,
                        self.outdoor_temp,
                        self.outdoor_heating_max,
                    )

        return can_heat, can_cool

    def _compute_horizon_blocks(self, model: Any, current_temp: float, target_temp: float | None) -> int:
        """Compute adaptive horizon in blocks (see ``compute_horizon_blocks``)."""
        return compute_horizon_blocks(model, current_temp, target_temp)

    def _build_outdoor_series(self, n_blocks: int) -> list[float]:
        """Build outdoor temperature series for the MPC horizon.

        Block 0 uses the real-time outdoor sensor reading (most accurate for
        "now"). Subsequent blocks expand each hourly forecast entry to
        ``60 // PLAN_DT_MINUTES`` blocks. The series is padded with the last
        forecast value when the horizon exceeds the available forecast length.
        """
        if not self.outdoor_forecast:
            T = self.outdoor_temp if self.outdoor_temp is not None else DEFAULT_OUTDOOR_TEMP_FALLBACK
            return [T] * n_blocks

        blocks_per_hour = 60 // PLAN_DT_MINUTES
        fallback = self.outdoor_temp if self.outdoor_temp is not None else DEFAULT_OUTDOOR_TEMP_FALLBACK

        series: list[float] = []
        for f in self.outdoor_forecast:
            temp = f.get("temperature", fallback)
            series.extend([temp] * blocks_per_hour)
            if len(series) >= n_blocks:
                break

        if self.outdoor_temp is not None:
            series[0] = self.outdoor_temp

        while len(series) < n_blocks:
            series.append(series[-1])

        return series[:n_blocks]

    def _build_solar_series(self, n_blocks: int) -> list[float]:
        """Build solar irradiance series for MPC horizon from forecast cloud data."""
        from .solar import build_solar_series

        # Expand hourly cloud coverage to 5-min blocks (×12 per hour)
        cloud_per_block: list[float | None] | None = None
        if self._cloud_series:
            expanded: list[float | None] = []
            for cc in self._cloud_series:
                expanded.extend([cc] * 12)
            cloud_per_block = expanded[:n_blocks]
            while len(cloud_per_block) < n_blocks:
                cloud_per_block.append(cloud_per_block[-1] if cloud_per_block else None)

        series = build_solar_series(
            self._latitude,
            self._longitude,
            n_blocks,
            dt_minutes=PLAN_DT_MINUTES,
            cloud_series=cloud_per_block,
        )
        # MPC uses unshaded solar to avoid oscillation feedback loop:
        # covers deployed → low solar prediction → retract → high solar → deploy
        if self._room_solar is not None:
            return self._room_solar.scale(series, time.time(), PLAN_DT_MINUTES)
        return series

    @property
    def predicted_peak_temp(self) -> float | None:
        """Return the maximum predicted temperature over the MPC lookahead horizon.

        Excludes occupancy heat: this value drives shading decisions, and covers
        cannot counteract metabolic gain (#418).

        Available after async_evaluate() has been called.
        Returns None if no MPC plan was computed (bang-bang mode or insufficient data).
        """
        plan = self.last_plan
        if plan is None or not plan.temperatures or len(plan.temperatures) < 2:
            return None
        temperatures = self._peak_temps_unoccupied or plan.temperatures
        return max(temperatures[1:])  # Skip index 0 (current T)

    def _build_residual_series(self, n_blocks: int) -> list[float] | None:
        """Build decaying residual heat series for MPC horizon."""
        if self.q_residual <= 0 or not self._heating_system_type:
            return None
        from ..const import HEATING_SYSTEM_PROFILES, RESIDUAL_HEAT_CUTOFF

        profile = HEATING_SYSTEM_PROFILES.get(self._heating_system_type)
        if not profile:
            return None
        tau = profile["tau_minutes"] if self._residual_tau is None else self._residual_tau
        if tau <= 0:
            return None
        series: list[float] = []
        for i in range(n_blocks):
            q = self.q_residual * math.exp(-i * PLAN_DT_MINUTES / tau)
            series.append(q if q >= RESIDUAL_HEAT_CUTOFF else 0.0)
        return series

    async def async_apply(
        self,
        mode: str,
        targets: TargetTemps | float | None = None,
        power_fraction: float = 1.0,
        current_temp: float | None = None,
        exclude_eids: set[str] | None = None,
        *,
        target_temp: float | None | object = _SENTINEL,
        heating_boost_target: float | None = None,
        ac_heating_boost_target: float | None = None,
        cooling_boost_target: float | None = None,
        heat_source_plan: HeatSourcePlan | None = None,
        compressor_forced_on: set[str] | None = None,
        compressor_forced_off: set[str] | None = None,
        compressor_conflicting_modes: dict[str, frozenset[str]] | None = None,
        compressor_group_modes: dict[str, str] | None = None,
        force_off: bool = False,
        window_open: bool = False,
        shared_eids: frozenset[str] = frozenset(),
        resumed: dict[str, ResumedMode] | None = None,
    ) -> None:
        """Apply the determined mode with proportional valve control.

        ``shared_eids`` also serve other rooms (#276): the room gets no command and no hold state of theirs.

        ``window_open``: the room idles for an open window, a setback device goes to its limit.

        ``force_off`` signals that the room was shut down on purpose
        (schedule_off_action / presence_away_action = "off") rather than merely
        having no demand, so per-device idle_action must not keep devices
        running (#368).

        ``compressor_conflicting_modes`` lists per device the hvac modes its
        uniform-mode compressor group runs against; a setback in one of them
        ends in off, else the unit keeps the whole group from switching (#533).
        ``compressor_group_modes`` gives a Managed auto room's units the group's mode
        instead of heat_cool (#533).
        ``resumed``: setback units going back to their mode after coil drying (#685).
        """
        _forced_on = compressor_forced_on or set()
        _forced_off = compressor_forced_off or set()

        # Backward compat: accept legacy keyword
        if target_temp is not _SENTINEL:
            targets = target_temp  # type: ignore[assignment]

        # Backward compat: single float → TargetTemps
        if not isinstance(targets, TargetTemps):
            t = targets
            targets = TargetTemps(heat=t, cool=t) if t is not None else TargetTemps(heat=None, cool=None)

        # Store targets for _call delegation (setback idle_action) — must be
        # after backward-compat conversion so legacy callers get a TargetTemps.
        self._idle_targets = targets
        self._force_off = force_off
        self._conflicting_modes = compressor_conflicting_modes or {}
        _group_modes = compressor_group_modes or {}
        self.setback_eids = []
        for eid in self.thermostats + self.acs:
            if eid not in _forced_on and eid not in shared_eids:
                _overshoot_sent.discard(eid)
                _hold_modulated.discard(eid)

        # Resolve effective target_temp for the current mode
        if mode == MODE_HEATING:
            target_temp = targets.heat
        elif mode == MODE_COOLING:
            target_temp = targets.cool
        else:
            target_temp = targets.heat if targets.heat is not None else targets.cool

        if mode != MODE_IDLE and target_temp is None:
            mode = MODE_IDLE

        # After the guard above, target_temp is guaranteed non-None for HEATING/COOLING.
        # We assign a typed local for downstream use.
        effective_target: float = target_temp if target_temp is not None else 0.0
        # Only the active branches use it: the hold and the setback keep the current target.
        direct_target = self.direct_target(mode, effective_target)

        # Dynamic boost: use device-reported limits, fall back to constants
        trv_heat_boost = heating_boost_target if heating_boost_target is not None else HEATING_BOOST_TARGET
        ac_heat_boost = ac_heating_boost(ac_heating_boost_target)
        ac_cool_boost = cooling_boost_target if cooling_boost_target is not None else AC_COOLING_BOOST_TARGET

        can_heat, can_cool = self._get_can_heat_cool()

        _exclude = (exclude_eids or set()) | shared_eids
        thermostats = [e for e in self.thermostats if e not in _exclude]
        # ACs were previously never filtered because exclude_eids only ever
        # carried TRVs (valve protection is TRV-only).  Coil dry excludes ACs.
        acs = [e for e in self.acs if e not in _exclude]
        # ACs barred from heating sit heating runs out; in idle their setback ends in off only
        # where they never cool (heat only), a cooling setback of an auto room stays
        no_heat = acs_not_heating(self.room_config, outdoor_heating_max=self.outdoor_heating_max) & set(acs)
        sitting_out: frozenset[str] = (
            no_heat if mode == MODE_HEATING or self.climate_mode == CLIMATE_MODE_HEAT_ONLY else frozenset()
        )

        if not self.has_external_sensor:
            for eid in thermostats:
                await self._async_release_valve(eid)

        # Managed mode (no external sensor) with auto climate mode and
        # both device types: activate each device in its natural mode so
        # both can self-regulate against the target temperature.
        if (
            not self.has_external_sensor
            and self.climate_mode not in (CLIMATE_MODE_HEAT_ONLY, CLIMATE_MODE_COOL_ONLY)
            and mode != MODE_IDLE
        ):
            # In managed auto mode, thermostats get heat target and ACs get cool target
            ha_heat_target = celsius_to_ha_temp(self.hass, targets.heat) if targets.heat is not None else None
            ha_cool_target = celsius_to_ha_temp(self.hass, targets.cool) if targets.cool is not None else None
            for eid in thermostats:
                if eid in _forced_on and eid in _forced_off:
                    # Held by its uniform-mode group in the old mode: the min run ends there (#533)
                    if not await self._async_hold_valve(eid, targets):
                        await self._async_hold_retarget(eid, targets, current_temp)
                    continue
                if eid in _forced_off:
                    await async_idle_device(
                        self.hass,
                        eid,
                        self._devices,
                        area_id=self._area_id,
                        targets=targets,
                        use_setpoint_offset=self.has_external_sensor,
                        head_offset=self._head_offset(eid, "idle"),
                        release_setback=self._group_conflicts(eid),
                        room_running=True,
                    )
                    continue
                if can_heat and ha_heat_target is not None:
                    await self._call("set_hvac_mode", {"entity_id": eid, "hvac_mode": "heat"})
                    await self._call(
                        "set_temperature",
                        {"entity_id": eid, "temperature": ha_heat_target, "hvac_mode": "heat"},
                        temp_intent="heat",
                    )
                else:
                    await self._call("set_hvac_mode", {"entity_id": eid, "hvac_mode": "off"})
            for eid in acs:
                if eid in _forced_on and eid in _forced_off:
                    # Held by its uniform-mode group in the old mode: the min run ends there (#533)
                    if not await self._async_hold_valve(eid, targets):
                        await self._async_hold_retarget(eid, targets, current_temp)
                    continue
                if eid in _forced_off:
                    await async_idle_device(
                        self.hass,
                        eid,
                        self._devices,
                        area_id=self._area_id,
                        targets=targets,
                        use_setpoint_offset=self.has_external_sensor,
                        head_offset=self._head_offset(eid, "idle"),
                        release_setback=self._group_conflicts(eid),
                        room_running=True,
                    )
                    continue
                ac_state = self.hass.states.get(eid)
                ac_modes = _effective_ac_modes(ac_state)
                # A command must never carry the opposite side's target. Single
                # setpoint heat_cool regulates from both sides onto the one value
                # it gets, so a band with only a heating target would make the
                # device cool down to it; the directed branches below have the
                # same problem and now require their own target. Only a range
                # device can express a one-sided band, by parking the unused side
                # on its own limit.
                ac_target = ha_cool_target if ha_cool_target is not None else ha_heat_target
                ac_heat_target = ha_heat_target if ha_heat_target is not None else ha_cool_target
                _group_mode = _group_modes.get(eid)
                if _group_mode == "off":
                    # Its group turns to the other way: no direct reversal (#533)
                    await self._call("set_hvac_mode", {"entity_id": eid, "hvac_mode": "off"})
                    continue
                if eid in no_heat:
                    # Cools on its own; heat_cool, auto or its group's heating would make it heat
                    if _group_mode != "heat" and can_cool and ha_cool_target is not None and "cool" in ac_modes:
                        await self._call("set_hvac_mode", {"entity_id": eid, "hvac_mode": "cool"})
                        await self._call(
                            "set_temperature",
                            {"entity_id": eid, "temperature": ha_cool_target, "hvac_mode": "cool"},
                            temp_intent="cool",
                        )
                    elif eid in _forced_on:
                        await self._async_hold_retarget(eid, targets, current_temp)
                    else:
                        await self._async_sit_out(eid, targets)
                    continue
                _group_target = ha_heat_target if _group_mode == "heat" else ha_cool_target
                if _group_mode in ac_modes and _group_target is not None:
                    await self._call("set_hvac_mode", {"entity_id": eid, "hvac_mode": _group_mode})
                    await self._call(
                        "set_temperature",
                        {"entity_id": eid, "temperature": _group_target, "hvac_mode": _group_mode},
                        temp_intent=_group_mode,
                    )
                    continue
                _both_targets = ha_heat_target is not None and ha_cool_target is not None
                _known_range = bool(ac_state and ac_state.attributes.get("target_temp_low") is not None)
                if ac_target is None:
                    await self._call("set_hvac_mode", {"entity_id": eid, "hvac_mode": "off"})
                elif "heat_cool" in ac_modes and (_both_targets or _known_range):
                    await self._call("set_hvac_mode", {"entity_id": eid, "hvac_mode": "heat_cool"})
                    # Dual-setpoint: send both targets when device uses range mode
                    ac_state_now = self.hass.states.get(eid)
                    is_range = ac_state_now and ac_state_now.attributes.get("target_temp_low") is not None
                    if is_range:
                        _attrs = ac_state_now.attributes if ac_state_now else {}
                        low = ha_heat_target if ha_heat_target is not None else _attrs.get("min_temp")
                        high = ha_cool_target if ha_cool_target is not None else _attrs.get("max_temp")
                    else:
                        low = high = None
                    if low is not None and high is not None:
                        await self._call(
                            "set_temperature",
                            {
                                "entity_id": eid,
                                "target_temp_low": min(low, high),
                                "target_temp_high": max(low, high),
                                "hvac_mode": "heat_cool",
                            },
                        )
                    else:
                        await self._call(
                            "set_temperature",
                            {"entity_id": eid, "temperature": ac_target, "hvac_mode": "heat_cool"},
                        )
                elif not thermostats and can_heat and can_cool and "heat" in ac_modes and "cool" in ac_modes:
                    # AC-only room, device supports heat+cool but not heat_cool:
                    # use device's built-in temperature to pick the right mode.
                    dev_temp = ac_state.attributes.get("current_temperature") if ac_state else None
                    if dev_temp is not None and ha_cool_target is not None and dev_temp > ha_cool_target:
                        await self._call("set_hvac_mode", {"entity_id": eid, "hvac_mode": "cool"})
                        await self._call(
                            "set_temperature",
                            {"entity_id": eid, "temperature": ha_cool_target, "hvac_mode": "cool"},
                            temp_intent="cool",
                        )
                    else:
                        await self._call("set_hvac_mode", {"entity_id": eid, "hvac_mode": "heat"})
                        await self._call(
                            "set_temperature",
                            {"entity_id": eid, "temperature": ac_heat_target, "hvac_mode": "heat"},
                            temp_intent="heat",
                        )
                elif can_cool and ha_cool_target is not None and "cool" in ac_modes:
                    await self._call("set_hvac_mode", {"entity_id": eid, "hvac_mode": "cool"})
                    await self._call(
                        "set_temperature",
                        {"entity_id": eid, "temperature": ha_cool_target, "hvac_mode": "cool"},
                        temp_intent="cool",
                    )
                elif can_heat and ha_heat_target is not None and "heat" in ac_modes:
                    await self._call("set_hvac_mode", {"entity_id": eid, "hvac_mode": "heat"})
                    await self._call(
                        "set_temperature",
                        {"entity_id": eid, "temperature": ha_heat_target, "hvac_mode": "heat"},
                        temp_intent="heat",
                    )
                elif "auto" in ac_modes:
                    await self._call("set_hvac_mode", {"entity_id": eid, "hvac_mode": "auto"})
                    await self._call(
                        "set_temperature",
                        {"entity_id": eid, "temperature": ac_heat_target, "hvac_mode": "auto"},
                        temp_intent="heat",
                    )
                else:
                    await self._call("set_hvac_mode", {"entity_id": eid, "hvac_mode": "off"})
            return

        if mode == MODE_HEATING and heat_source_plan is not None:
            for eid in sorted(sitting_out):
                # Not in the plan, which knows heat sources only
                if eid in _forced_on:
                    await self._async_hold_retarget(eid, targets, current_temp)
                else:
                    await self._async_sit_out(eid, targets)
            # Orchestrated heating: route power to specific devices per plan
            for cmd in heat_source_plan.commands:
                if cmd.entity_id in _exclude:
                    continue
                if cmd.entity_id in _forced_on and (not cmd.active or cmd.entity_id in _forced_off):
                    # Compressor min-run: the plan parked a device that must keep
                    # running. Same rule as the idle hold: the device keeps its last
                    # setpoint unless the target changed on purpose (#436). A device
                    # that reports off (state lag or switched off by hand) is not
                    # switched on again.
                    _LOGGER.debug(
                        "Area '%s': keeping '%s' active (compressor min-run protection)",
                        self._area_id,
                        cmd.entity_id,
                    )
                    if not await self._async_hold_valve(cmd.entity_id, targets):
                        await self._async_hold_retarget(cmd.entity_id, targets, current_temp)
                    continue
                if cmd.entity_id in _forced_off and cmd.active:
                    await async_idle_device(
                        self.hass,
                        cmd.entity_id,
                        self._devices,
                        area_id=self._area_id,
                        targets=targets,
                        use_setpoint_offset=self.has_external_sensor,
                        head_offset=self._head_offset(cmd.entity_id, "idle"),
                        release_setback=self._group_conflicts(cmd.entity_id),
                        room_running=True,
                    )
                    await self._async_release_valve(cmd.entity_id)
                    continue
                if cmd.active:
                    if cmd.device_type == "thermostat":
                        if self.has_external_sensor and current_temp is not None:
                            t = round(
                                current_temp + cmd.power_fraction * (trv_heat_boost - current_temp),
                                1,
                            )
                            t = max(effective_target, t)
                            t = min(trv_heat_boost, t)
                        else:
                            t = trv_heat_boost if self.has_external_sensor else effective_target
                        if await self._async_drive_valve_only(cmd.entity_id, cmd.power_fraction, effective_target):
                            continue
                        ha_t = self._heating_setpoint_ha(cmd.entity_id, t, effective_target, direct_target)
                        await self._call("set_hvac_mode", {"entity_id": cmd.entity_id, "hvac_mode": "heat"})
                        await self._async_drive_valve(cmd.entity_id, cmd.power_fraction, effective_target)
                        await self._call(
                            "set_temperature",
                            {"entity_id": cmd.entity_id, "temperature": ha_t, "hvac_mode": "heat"},
                            temp_intent="heat",
                            deadband=self._proportional_deadband(cmd.entity_id, current_temp, effective_target),
                        )
                    else:  # ac
                        if self.has_external_sensor and current_temp is not None:
                            t = round(
                                current_temp + cmd.power_fraction * (ac_heat_boost - current_temp),
                                1,
                            )
                            t = max(effective_target, t)
                            t = min(ac_heat_boost, effective_target + self._ac_boost_for(cmd.entity_id), t)
                        else:
                            t = effective_target
                        shift = self._head_offset(cmd.entity_id, "heat")
                        ha_t = self._heating_setpoint_ha(
                            cmd.entity_id,
                            ac_setpoint_in_head_frame(t, shift, effective_target),
                            effective_target + shift,
                            direct_target,
                        )
                        ac_state = self.hass.states.get(cmd.entity_id)
                        ac_modes = _effective_ac_modes(ac_state)
                        if "heat" in ac_modes:
                            ac_mode = "heat"
                        elif "heat_cool" in ac_modes:
                            ac_mode = "heat_cool"
                        elif "auto" in ac_modes:
                            ac_mode = "auto"
                        else:
                            ac_mode = ""
                        if ac_mode:
                            await self._call("set_hvac_mode", {"entity_id": cmd.entity_id, "hvac_mode": ac_mode})
                            await self._call(
                                "set_temperature",
                                {"entity_id": cmd.entity_id, "temperature": ha_t, "hvac_mode": ac_mode},
                                temp_intent="heat",
                                deadband=self._proportional_deadband(cmd.entity_id, current_temp, effective_target),
                            )
                        else:
                            await self._call("set_hvac_mode", {"entity_id": cmd.entity_id, "hvac_mode": "off"})
                else:
                    # Inactive device
                    if cmd.device_type == "thermostat":
                        # Idle inactive TRVs via the configured idle_action
                        # (default "off").  Previously the TRV was kept in
                        # heat+setpoint=current_temp, but step snapping
                        # (e.g. 19.3 -> 19.5) could nudge the valve open on
                        # sensor fluctuation, causing a mechanical twitch
                        # and unnecessary heat demand. (#168)
                        await async_idle_device(
                            self.hass,
                            cmd.entity_id,
                            self._devices,
                            area_id=self._area_id,
                            targets=targets,
                            use_setpoint_offset=self.has_external_sensor,
                            head_offset=self._head_offset(cmd.entity_id, "idle"),
                            release_setback=self._group_conflicts(cmd.entity_id),
                            room_running=True,
                        )
                        await self._async_release_valve(cmd.entity_id)
                    else:
                        # ACs can be turned off without boiler cycling concerns
                        await self._call("set_hvac_mode", {"entity_id": cmd.entity_id, "hvac_mode": "off"})
            return

        if mode == MODE_HEATING:
            # Proportional TRV setpoint for Full Control mode
            if self.has_external_sensor and current_temp is not None:
                trv_target = round(
                    current_temp + power_fraction * (trv_heat_boost - current_temp),
                    1,
                )
                # Floor: never below target (TRV must always aim to heat toward target)
                trv_target = max(effective_target, trv_target)
                # Ceiling: never above boost target
                trv_target = min(trv_heat_boost, trv_target)
            else:
                trv_target = trv_heat_boost if self.has_external_sensor else effective_target
            for eid in thermostats:
                if eid in _forced_on and eid in _forced_off:
                    # Held by its uniform-mode group in the old mode: the min run ends there (#533)
                    if not await self._async_hold_valve(eid, targets):
                        await self._async_hold_retarget(eid, targets, current_temp)
                    continue
                if eid in _forced_off:
                    await async_idle_device(
                        self.hass,
                        eid,
                        self._devices,
                        area_id=self._area_id,
                        targets=targets,
                        use_setpoint_offset=self.has_external_sensor,
                        head_offset=self._head_offset(eid, "idle"),
                        release_setback=self._group_conflicts(eid),
                        room_running=True,
                    )
                    await self._async_release_valve(eid)
                    continue
                if await self._async_drive_valve_only(eid, power_fraction, effective_target):
                    continue
                ha_t = self._heating_setpoint_ha(eid, trv_target, effective_target, direct_target)
                await self._call("set_hvac_mode", {"entity_id": eid, "hvac_mode": "heat"})
                await self._async_drive_valve(eid, power_fraction, effective_target)
                await self._call(
                    "set_temperature",
                    {"entity_id": eid, "temperature": ha_t, "hvac_mode": "heat"},
                    temp_intent="heat",
                    deadband=self._proportional_deadband(eid, current_temp, effective_target),
                )
            # ACs: proportional setpoint in Full Control, actual target otherwise
            if self.has_external_sensor and current_temp is not None:
                ac_heat_target = round(
                    current_temp + power_fraction * (ac_heat_boost - current_temp),
                    1,
                )
                ac_heat_target = max(effective_target, ac_heat_target)
                ac_heat_target = min(ac_heat_boost, effective_target + self._ac_boost_delta, ac_heat_target)
            else:
                ac_heat_target = effective_target
            for eid in acs:
                if eid in sitting_out:
                    if eid in _forced_on:
                        await self._async_hold_retarget(eid, targets, current_temp)
                    else:
                        await self._async_sit_out(eid, targets)
                    continue
                if eid in _forced_on and eid in _forced_off:
                    # Held by its uniform-mode group in the old mode: the min run ends there (#533)
                    if not await self._async_hold_valve(eid, targets):
                        await self._async_hold_retarget(eid, targets, current_temp)
                    continue
                if eid in _forced_off:
                    await async_idle_device(
                        self.hass,
                        eid,
                        self._devices,
                        area_id=self._area_id,
                        targets=targets,
                        use_setpoint_offset=self.has_external_sensor,
                        head_offset=self._head_offset(eid, "idle"),
                        release_setback=self._group_conflicts(eid),
                        room_running=True,
                    )
                    continue
                shift = self._head_offset(eid, "heat")
                t = min(ac_heat_target, effective_target + self._ac_boost_for(eid))
                ha_t = self._heating_setpoint_ha(
                    eid, ac_setpoint_in_head_frame(t, shift, effective_target), effective_target + shift, direct_target
                )
                ac_state = self.hass.states.get(eid)
                ac_modes = _effective_ac_modes(ac_state)
                if "heat" in ac_modes:
                    ac_mode = "heat"
                elif "heat_cool" in ac_modes:
                    ac_mode = "heat_cool"
                elif "auto" in ac_modes:
                    ac_mode = "auto"
                else:
                    ac_mode = ""
                if ac_mode:
                    await self._call("set_hvac_mode", {"entity_id": eid, "hvac_mode": ac_mode})
                    await self._call(
                        "set_temperature",
                        {"entity_id": eid, "temperature": ha_t, "hvac_mode": ac_mode},
                        temp_intent="heat",
                        deadband=self._proportional_deadband(eid, current_temp, effective_target),
                    )
                else:
                    await self._call("set_hvac_mode", {"entity_id": eid, "hvac_mode": "off"})
        elif mode == MODE_COOLING:
            if self.has_external_sensor and current_temp is not None:
                ac_cool_target = round(
                    current_temp - power_fraction * (current_temp - ac_cool_boost),
                    1,
                )
                ac_cool_target = max(ac_cool_boost, effective_target - self._ac_boost_delta, ac_cool_target)
                ac_cool_target = min(effective_target, ac_cool_target)
            else:
                ac_cool_target = effective_target
            for eid in acs:
                if eid in _forced_on and eid in _forced_off:
                    # Held by its uniform-mode group in the old mode: the min run ends there (#533)
                    if not await self._async_hold_valve(eid, targets):
                        await self._async_hold_retarget(eid, targets, current_temp)
                    continue
                if eid in _forced_off:
                    await async_idle_device(
                        self.hass,
                        eid,
                        self._devices,
                        area_id=self._area_id,
                        targets=targets,
                        use_setpoint_offset=self.has_external_sensor,
                        head_offset=self._head_offset(eid, "idle"),
                        release_setback=self._group_conflicts(eid),
                        room_running=True,
                    )
                    continue
                direct_t = self._direct_setpoint_ha(eid, direct_target)
                t = max(ac_cool_target, effective_target - self._ac_boost_for(eid))
                ha_t = self._past_bound(
                    eid, direct_t if direct_t is not None else self._cooling_setpoint_ha(eid, t), heating=False
                )
                await self._call("set_hvac_mode", {"entity_id": eid, "hvac_mode": "cool"})
                await self._call(
                    "set_temperature",
                    {"entity_id": eid, "temperature": ha_t, "hvac_mode": "cool"},
                    temp_intent="cool",
                    deadband=self._proportional_deadband(eid, current_temp, effective_target),
                )
            for eid in thermostats:
                if eid in _forced_on and eid in _forced_off:
                    # Held by its uniform-mode group in the old mode: the min run ends there (#533)
                    if not await self._async_hold_valve(eid, targets):
                        await self._async_hold_retarget(eid, targets, current_temp)
                    continue
                if eid in _forced_off:
                    await async_idle_device(
                        self.hass,
                        eid,
                        self._devices,
                        area_id=self._area_id,
                        targets=targets,
                        use_setpoint_offset=self.has_external_sensor,
                        head_offset=self._head_offset(eid, "idle"),
                        release_setback=self._group_conflicts(eid),
                        room_running=True,
                    )
                    await self._async_release_valve(eid)
                    continue
                await self._call("set_hvac_mode", {"entity_id": eid, "hvac_mode": "off"})
                await self._async_release_valve(eid)
        elif mode == MODE_IDLE:
            for eid in thermostats + acs:
                if eid in _forced_on:
                    # Compressor min-run: keep the device running. Its last active
                    # setpoint does that; falling back to the room target at once
                    # would stop units whose own sensor reads the room as already
                    # warm/cold enough (#436). Only a target that changed on purpose
                    # (eco override, vacation, schedule off) is passed on.
                    _LOGGER.debug(
                        "Area '%s': keeping '%s' active (compressor min-run protection)",
                        self._area_id,
                        eid,
                    )
                    if not await self._async_hold_valve(eid, targets):
                        await self._async_hold_retarget(eid, targets, current_temp)
                    continue
                if await async_idle_device(
                    self.hass,
                    eid,
                    self._devices,
                    area_id=self._area_id,
                    targets=targets,
                    use_setpoint_offset=self.has_external_sensor,
                    head_offset=self._head_offset(eid, "idle"),
                    force_off=force_off,
                    release_setback=self._release_setback_for(eid, sitting_out, no_heat),
                    window_open=window_open,
                    resumed=(resumed or {}).get(eid),
                ):
                    self.setback_eids.append(eid)
                await self._async_release_valve(eid)

    def setback_display(self) -> dict[str, Any] | None:
        """Devices held at their setback target, and the earliest time they switch off (#509).

        ``until`` only while every held device has setback_auto_off and the room runs on
        the MPC plan; from then on the plan decides each cycle, so no time is shown.
        """
        if not self.setback_eids:
            return None
        until: float | None = None
        if self._planned and all(get_setback_auto_off(self._devices, eid) for eid in self.setback_eids):
            idle_since = self._idle_since if self._idle_since is not None else time.time()
            until = idle_since + SETBACK_HOLD_MINUTES * 60
            if until <= time.time():
                until = None
        return {"devices": list(self.setback_eids), "until": until}

    def _release_setback_for(self, eid: str, sitting_out: frozenset[str], no_heat: frozenset[str]) -> frozenset[str]:
        """Modes in which ``eid``'s setback ends in off: always while sitting out, heat for an AC barred from heating, else when opted in (#255) or against its group (#533)."""
        if eid in sitting_out:
            return _SETBACK_RELEASE_ALL | self._group_conflicts(eid)
        release = self._setback_release if get_setback_auto_off(self._devices, eid) else frozenset()
        if eid in no_heat:
            release = release | {"heat"}
        return release | self._group_conflicts(eid)

    def _group_conflicts(self, eid: str) -> frozenset[str]:
        """hvac modes ``eid``'s uniform-mode compressor group runs against (#533)."""
        return self._conflicting_modes.get(eid, frozenset())

    async def _async_sit_out(self, eid: str, targets: TargetTemps) -> None:
        """Idle an AC through a heating run it may not take part in (heat only, #476).

        Its idle action applies, so a fan_only unit does not toggle with every run;
        a setback would keep a unit left in heat heating, so it ends in off.
        """
        await async_idle_device(
            self.hass,
            eid,
            self._devices,
            area_id=self._area_id,
            targets=targets,
            use_setpoint_offset=self.has_external_sensor,
            head_offset=self._head_offset(eid, "idle"),
            force_off=self._force_off,
            release_setback=_SETBACK_RELEASE_ALL | self._group_conflicts(eid),
        )

    async def _async_drive_valve(self, eid: str, power_fraction: float, target: float) -> None:
        """Pin the valve of a TRV with direct valve control at ``power_fraction`` of its opening.

        The degrees go out before the caller's setpoint, so a released valve does not open
        fully first. The TRV keeps getting the proportional setpoint, as a TRV without valve
        control; a release that lets go for good hands it the room target instead.
        """
        valve = self._valve_eids.get(eid)
        if valve is not None:
            await async_set_valve(
                self.hass,
                eid,
                valve.opening,
                valve.closing,
                power_fraction * 100,
                area_id=self._area_id,
                target=target,
                idle_opening=valve.idle_opening,
                thermostat_off=eid in self._valve_off_eids,
            )

    async def _async_drive_valve_only(self, eid: str, power_fraction: float, target: float) -> bool:
        """Heat through the valve alone, for a TRV that takes a position only while off (#537).

        The TRV is switched off first and gets no setpoint: in ``heat`` it refuses the
        write. False for every other TRV, the caller then heats it the usual way.
        """
        if eid not in self._valve_off_eids:
            return False
        await self._call("set_hvac_mode", {"entity_id": eid, "hvac_mode": "off"})
        await self._async_drive_valve(eid, power_fraction, target)
        return True

    async def _async_hold_valve(self, eid: str, targets: TargetTemps) -> bool:
        """Compressor min-run hold of a TRV with direct valve control: the minimum opening.

        The setpoint rules of the hold (retarget, overshoot, throttle) do not move a
        pinned valve, so it would stay at its last opening for the whole min run.
        """
        valve = self._valve_eids.get(eid)
        if valve is None:
            return False
        await async_set_valve(
            self.hass,
            eid,
            valve.opening,
            valve.closing,
            MIN_POWER_FRACTION * 100,
            area_id=self._area_id,
            target=targets.heat,
            urgent=True,
            idle_opening=valve.idle_opening,
            thermostat_off=eid in self._valve_off_eids,
        )
        return True

    async def _async_release_valve(self, eid: str) -> None:
        """Give a TRV with direct valve control its own regulation back (also in Managed Mode)."""
        valve = self._valve_entities.get(eid)
        if valve is not None:
            await async_release_valve(
                self.hass, eid, valve.opening, valve.closing, area_id=self._area_id, idle_opening=valve.idle_opening
            )

    async def _call_and_record(
        self, eid: str, record: tuple[float | None, float | None], *args: Any, **kwargs: Any
    ) -> str:
        """``_call`` for the hold: a delivered change, or one the device already shows, is used up."""
        result = await self._call(*args, **kwargs)
        if result == _CALL_CONFIRMED:
            _active_targets[eid] = record
        return result

    def _ac_boost_for(self, eid: str) -> float:
        """How far past the target the proportional setpoint of AC *eid* may go: slider or its own max_boost (#601)."""
        return ac_boost_limit(self._ac_boost_delta, self._max_boosts.get(eid))

    def _hold_setpoint_ha(self, eid: str, target: float, intent: str) -> float:
        """HA-unit setpoint for a held device: direct target (+offset) or the room target in the device's frame."""
        direct = self._direct_setpoint_ha(eid, target)
        return direct if direct is not None else celsius_to_ha_temp(self.hass, target + self._head_offset(eid, intent))

    async def _async_hold_retarget(self, eid: str, targets: TargetTemps, current_temp: float | None) -> None:
        """Pass a deliberately changed target on to a device held by the compressor min-run.

        The hold sends nothing while the resolved target is the one of the last
        active command: the room has only reached it and the unit keeps running on
        its last setpoint (#436). A target that moved since then (eco override,
        vacation, schedule off with eco, presence) would otherwise reach the unit
        only after the min-run, up to an hour of heating against a target several
        degrees too high.  Only the side the device regulates on counts, so
        editing the cooling target does not drop a heating unit.  Mold prevention
        raises the heating target in steps and with hysteresis, so it counts as
        any other change.  The device stays in its mode; one that is off, or has
        no state, is left alone.

        A room that has run past the far side of its band (heating unit, room at or
        above the cooling target) is handled as before the hold: the target goes
        out and the unit stops heating, so the boost cannot flip it to cooling.
        This applies to units in plain ``heat`` or ``cool`` only. "Past" means
        beyond the far target and at least ``HOLD_OVERSHOOT_MARGIN`` from the near
        one, so a single-point target (heat == cool) does not end the hold the
        moment the room reaches it.
        """
        state = self.hass.states.get(eid)
        hvac = state.state if state else None
        if state is None or hvac not in ("heat", "cool", "heat_cool", "auto"):
            return
        previous = _active_targets.get(eid)
        if previous is None:
            # Nothing remembered (reload in the middle of the hold): the current targets become the
            # reference, so that a later reduction is passed on
            _active_targets[eid] = (targets.heat, targets.cool)
        # Only a change that lowers the demand matters: a raised heating target while the unit
        # already heats at full tilt needs no command, and sending the bare target when the room
        # arrives would stop the unit at once (#436).
        heat_moved = (
            previous is not None and hvac != "cool" and _demand_lowered(previous[0], targets.heat, heating=True)
        )
        cool_moved = (
            previous is not None and hvac != "heat" and _demand_lowered(previous[1], targets.cool, heating=False)
        )
        # Past the far side of the band the boost would carry the room over it and
        # flip the unit to the other mode right after the min-run. Only a room that
        # can switch sides cares; heat-only rooms never cool. A heat_cool/auto unit
        # picks its side itself and is left to the rule below.
        heat_overshoot = False
        if hvac == "heat" and self.climate_mode != CLIMATE_MODE_HEAT_ONLY and targets.cool is not None:
            limit = targets.cool if targets.heat is None else max(targets.cool, targets.heat + HOLD_OVERSHOOT_MARGIN)
            heat_overshoot = current_temp is not None and current_temp >= limit
        cool_overshoot = False
        if hvac == "cool" and self.climate_mode != CLIMATE_MODE_COOL_ONLY and targets.heat is not None:
            limit = targets.heat if targets.cool is None else min(targets.heat, targets.cool - HOLD_OVERSHOOT_MARGIN)
            cool_overshoot = current_temp is not None and current_temp <= limit
        overshoot = (heat_overshoot or cool_overshoot) and eid not in _overshoot_sent
        if not (heat_moved or cool_moved or overshoot):
            await self._async_hold_modulate(eid, state, targets, current_temp)
            return
        # Recorded only once something was passed on, so a change that could not be
        # sent yet (single setpoint inside the band) is still pending next cycle.
        new_record = (targets.heat, targets.cool)

        if hvac in ("heat", "cool"):
            target = targets.heat if hvac == "heat" else targets.cool
            if target is not None:
                result = await self._call_and_record(
                    eid,
                    new_record,
                    "set_temperature",
                    {"entity_id": eid, "temperature": self._hold_setpoint_ha(eid, target, hvac)},
                    temp_intent=hvac,
                )
                if result != _CALL_FAILED:
                    # The plain target is below any throttle level: no throttle on top of it this hold
                    _hold_modulated.add(eid)
                    if overshoot:
                        _overshoot_sent.add(eid)
            return

        # heat_cool/auto regulate from both sides onto what they get, so a single
        # side's value would make the device chase it the wrong way (heating target
        # 17 °C under an eco override cools a 21 °C room, #284).
        heat_ha = celsius_to_ha_temp(self.hass, targets.heat) if targets.heat is not None else None
        cool_ha = celsius_to_ha_temp(self.hass, targets.cool) if targets.cool is not None else None
        if state.attributes.get("target_temp_low") is not None:
            try:
                low = heat_ha if heat_ha is not None else float(state.attributes["min_temp"])
                high = cool_ha if cool_ha is not None else float(state.attributes["max_temp"])
            except (KeyError, TypeError, ValueError):
                return
            await self._call_and_record(
                eid,
                new_record,
                "set_temperature",
                {"entity_id": eid, "target_temp_low": min(low, high), "target_temp_high": max(low, high)},
            )
        elif current_temp is not None:
            # Single setpoint: only a side the room is already past is safe to send.
            if targets.heat is not None and current_temp <= targets.heat:
                await self._call_and_record(
                    eid,
                    new_record,
                    "set_temperature",
                    {"entity_id": eid, "temperature": self._hold_setpoint_ha(eid, targets.heat, "heat")},
                    temp_intent="heat",
                )
            elif targets.cool is not None and current_temp >= targets.cool:
                await self._call_and_record(
                    eid,
                    new_record,
                    "set_temperature",
                    {"entity_id": eid, "temperature": self._hold_setpoint_ha(eid, targets.cool, "cool")},
                    temp_intent="cool",
                )

    async def _async_hold_modulate(
        self, eid: str, state: Any, targets: TargetTemps, current_temp: float | None
    ) -> None:
        """Throttle a held unit to minimum once the room is ``HOLD_OVERSHOOT_MARGIN`` past its target.

        The hold keeps the last active setpoint so the unit does not stop (#436). In a
        room without a far side (heat_only / cool_only, or no target on the other side)
        the band rule never ends the boost before the min-run is over, and a strong
        unit carries the room several degrees past the target. Rooms with both sides
        keep the band rule. The unit gets the value its own sensor
        reads, rounded up (heating) or down (cooling) to its step: an inverter there
        modulates to minimum and keeps running, where the plain room target would stop
        a unit whose sensor reads warm. Never past the room target (+ direct offset),
        only ever lowering (raising for cooling) the held value, and once per hold, so
        the setpoint does not follow the room up and down (#416).
        """
        hvac = state.state
        if current_temp is None or eid in _hold_modulated or hvac not in ("heat", "cool"):
            return
        heating = hvac == "heat"
        target = targets.heat if heating else targets.cool
        far_side = targets.cool if heating else targets.heat
        one_sided = self.climate_mode == (CLIMATE_MODE_HEAT_ONLY if heating else CLIMATE_MODE_COOL_ONLY)
        if target is None or (far_side is not None and not one_sided):
            return
        past = (
            current_temp >= target + HOLD_OVERSHOOT_MARGIN
            if heating
            else current_temp <= target - HOLD_OVERSHOOT_MARGIN
        )
        if not past:
            return
        attrs = state.attributes
        held = attrs.get("temperature")
        if held is None:
            cached = _cached_command(eid, "set_temperature")
            held = cached.get("temperature") if cached else None
        reading = attrs.get("current_temperature")
        try:
            held_f = float(held) if held is not None else None
            reading_f = float(reading) if reading is not None else celsius_to_ha_temp(self.hass, current_temp)
        except (TypeError, ValueError):
            return
        if held_f is None:
            return
        step = _resolve_step(self.hass, attrs) or celsius_delta_to_ha(self.hass, BOOST_CAP_FALLBACK_STEP)
        bound = self._hold_setpoint_ha(eid, target, hvac)
        tolerance = celsius_delta_to_ha(self.hass, COMPRESSOR_HOLD_RETARGET_TOLERANCE)
        if heating:
            level = max(bound, math.ceil(reading_f / step - 1e-6) * step)
            if level >= held_f - tolerance:
                return
        else:
            level = min(bound, math.floor(reading_f / step + 1e-6) * step)
            if level <= held_f + tolerance:
                return
        _LOGGER.debug(
            "Area '%s': throttling held '%s' from %s to %s (room %.1f, target %.1f)",
            self._area_id,
            eid,
            held_f,
            level,
            current_temp,
            target,
        )
        result = await self._call(
            "set_temperature", {"entity_id": eid, "temperature": round(level, 2)}, temp_intent=hvac
        )
        if result != _CALL_FAILED:
            _hold_modulated.add(eid)

    def direct_target(self, mode: str, target: float) -> float:
        """Room target (°C, without offset) a direct-mode device gets while *mode* is active.

        A direct device regulates on the value it gets, so while MPC heats ahead of a
        stricter upcoming target it needs that target, not the current one; otherwise
        pre-heating only starts when the block begins. Heat source orchestration picks its
        sources against the same target, else a pre-heat above the eco target parked them
        all. Pre-cooling mirrored. Outside MPC (bang-bang, managed mode) there is no lead
        and the target is returned as is.
        """
        if mode == MODE_HEATING and self._lead_heat is not None:
            return max(target, self._lead_heat)
        if mode == MODE_COOLING and self._lead_cool is not None:
            return min(target, self._lead_cool)
        return target

    def _direct_setpoint_ha(self, eid: str, effective_target: float) -> float | None:
        """HA-unit setpoint for a direct-mode device: room target plus its offset, None if not direct.

        The offset only makes sense against an external reference sensor, so
        managed mode (the device's own reading drives control) ignores it.
        """
        if eid not in self._direct_eids:
            return None
        offset = self._direct_offsets.get(eid, 0.0) if self.has_external_sensor else 0.0
        return celsius_to_ha_temp(self.hass, effective_target + offset)

    def _holds(self, eid: str | None, attr: str, desired: Any, current: Any) -> bool:
        """True when the device shows *desired* for *attr*, or *current* as its own rounding of it (#589, #544).

        A TRV without a reported step keeps 23.9 as 23.5, a HomeKit Ecobee in a °F house
        shows the 69.8 of its range as 70; sending the value again would only repeat that,
        every cycle.
        """
        if round(float(current), 1) == round(float(desired), 1):
            return True
        if self._device_setpoints is None or not eid:
            return False
        kept = self._device_setpoints.rounded_to(eid, attr, float(desired))
        return kept is not None and round(kept, 1) == round(float(current), 1)

    def _head_offset(self, eid: str, intent: str) -> float:
        """Learned offset (K) of an AC's own sensor from the room sensor in state *intent*.

        *intent* is "heat" or "cool" (compressor running that way) or "idle" (stopped).
        A proportional, held or setback setpoint is meant in the room's frame, but the
        unit compares it with its own reading. Adding the offset makes the unit stop and
        restart where the room, not its sensor, is at the setpoint. Only for ACs in
        proportional mode with an external room sensor: a direct device carries the
        user's own offset, and without a room sensor there is nothing to compare with.
        """
        if (
            self._head_offsets is None
            or not self.has_external_sensor
            or eid not in self.acs
            or eid in self._direct_eids
        ):
            return 0.0
        return self._head_offsets.offset(eid, intent)

    def _cooling_setpoint_ha(self, eid: str, celsius: float) -> float:
        """HA-unit proportional AC cooling setpoint in the device's frame, within its range."""
        ha_t = celsius_to_ha_temp(self.hass, celsius + self._head_offset(eid, "cool"))
        state = self.hass.states.get(eid)
        if state is None:
            return ha_t
        try:
            low = float(state.attributes["min_temp"])
            high = float(state.attributes["max_temp"])
        except (KeyError, TypeError, ValueError):
            return ha_t
        return min(max(ha_t, low), high)

    def _heating_setpoint_ha(
        self, eid: str, proportional_celsius: float, effective_target: float, direct_target: float | None = None
    ) -> float:
        """HA-unit heating setpoint: direct target (+offset) or the capped proportional boost."""
        direct = self._direct_setpoint_ha(eid, effective_target if direct_target is None else direct_target)
        if direct is None:
            direct = self._boost_setpoint_ha(eid, proportional_celsius, effective_target)
        return self._past_bound(eid, direct, heating=True)

    def _past_bound(self, eid: str, ha_t: float, *, heating: bool) -> float:
        """*ha_t*, moved to the setpoint bound of a shared device's run where it falls short of it (#276)."""
        if self._setpoint_bound is None:
            return ha_t
        bound = celsius_to_ha_temp(self.hass, self._setpoint_bound)
        state = self.hass.states.get(eid)
        if heating:
            cap = boost_cap_ha(self.hass, state)
            return max(ha_t, bound if cap is None else min(bound, cap))
        low = state.attributes.get("min_temp") if state else None
        return min(ha_t, max(bound, low) if isinstance(low, int | float) else bound)

    def _boost_setpoint_ha(self, eid: str, celsius: float, effective_target: float) -> float:
        """HA-unit proportional heating setpoint, kept below the device's max_temp (``boost_cap_ha``)."""
        ha_t = celsius_to_ha_temp(self.hass, celsius)
        cap = boost_cap_ha(self.hass, self.hass.states.get(eid))
        if cap is None:
            return ha_t
        return min(ha_t, max(cap, celsius_to_ha_temp(self.hass, effective_target)))

    def _proportional_deadband(self, eid: str, current_temp: float | None, effective_target: float) -> float | None:
        """Deadband for a proportional setpoint send; None marks a send that is not proportional.

        Direct-mode devices and managed mode get None. A proportional send gets
        0.0 (exact comparison) in the comfort regime (approach_rate >= 1.0) and a
        threshold in the gentle regime, finer near target so the final approach
        stays regulated. ``_call`` also applies the setpoint dwell to every
        proportional send.
        """
        if eid in self._direct_eids or not self.has_external_sensor or current_temp is None:
            return None
        # A setpoint bound moves in small steps that have to reach the device
        if self._approach_rate >= 1.0 or self._setpoint_bound is not None:
            return 0.0
        if abs(current_temp - effective_target) <= 1.0:
            return PROPORTIONAL_DEADBAND_NEAR_TARGET_C
        return PROPORTIONAL_DEADBAND_C

    def _current_target_pair(self) -> tuple[float | None, float | None]:
        targets = self._idle_targets
        return (targets.heat, targets.cool) if targets is not None else (None, None)

    def _proportional_dwell_active(
        self, eid: str, service: str, data: dict, state: Any, deadband: float | None
    ) -> bool:
        """True when a recomputed proportional setpoint has to wait for the dwell to end.

        The proportional power follows a 5-min deadbeat law, so one 0.1 K sensor
        step moves the setpoint by 2 K or more. Resent every 30 s cycle that
        exhausts radio duty cycles (#317) while a radiator cannot follow anyway.
        The dwell keeps the last value for one MPC block. Never delayed: the
        first setpoint after any other command that was actually sent (mode
        change, idle), a changed room target, a device that is not running in
        the commanded mode, and devices without usable state, whose
        sent-command cache (#416) stays as it is, and a device that dropped the
        value it was switched on with (``_setpoint_dropped``). A compressor hold that sends
        nothing keeps the record; it only matters if the hold ends within the
        dwell, since a hold lasts the group's minimum run. Dual-setpoint devices
        get the proportional value on ``target_temp_low``/``high`` and dwell the same way.
        """
        if service != "set_temperature" or deadband is None or not _carries_setpoint(data):
            return False
        if state is None or _should_use_cache(state):
            return False
        record = _proportional_sent.get(eid)
        if record is None or _now() - record.at >= PROPORTIONAL_SETPOINT_DWELL_SECONDS:
            return False
        sent_heat, sent_cool = record.targets
        heat, cool = self._current_target_pair()
        if _target_moved(sent_heat, heat) or _target_moved(sent_cool, cool):
            return False
        desired_mode = data.get("hvac_mode")
        if desired_mode is not None and state.state != desired_mode:
            return False
        if desired_mode is None and state.state == "off":
            return False
        if self._short_of_bound(record, data):
            return False
        if self._setpoint_dropped(record, state):
            # One more send per switch-on, also when it fails
            _proportional_sent[eid] = replace(record, switched_on=False)
            _dwell_reasserting[eid] = record.at
            return False
        return True

    def _short_of_bound(self, record: _ProportionalSend, data: dict) -> bool:
        """The held value leaves a shared device's thermostat standing still and *data* moves past it."""
        if self._setpoint_bound is None:
            return False
        bound = celsius_to_ha_temp(self.hass, self._setpoint_bound)
        for key, held in record.values.items():
            if key not in data:
                continue
            value = float(data[key])
            if held < min(bound, value) - 0.05 if data.get("hvac_mode") != "cool" else held > max(bound, value) + 0.05:
                return True
        return False

    def _setpoint_dropped(self, record: _ProportionalSend, state: Any) -> bool:
        """True when a device switched on with this setpoint shows another one well after the send.

        Some devices take the value and fall back to their own one moments later
        (tado X over Matter restores its pre-switch-on setpoint), so the dwell held a
        value the device no longer had. Only after a switch-on: a device that clamps
        the value or reports it late is not commanded again within every dwell (#317).
        """
        if not record.switched_on or _now() - record.at < PROPORTIONAL_SETPOINT_REPORT_SECONDS:
            return False
        tolerance = max(
            _resolve_step(self.hass, state.attributes) or 0.0,
            celsius_delta_to_ha(self.hass, PROPORTIONAL_SETPOINT_REPORT_TOLERANCE),
        )
        for key, sent in record.values.items():
            shown = state.attributes.get(key)
            if isinstance(shown, (int, float)) and abs(shown - sent) > tolerance:
                return True
        return False

    def _boost_probed(
        self, eid: str | None, service: str, data: dict, state: Any, temp_intent: str, deadband: float | None
    ) -> bool:
        """True for a proportional AC setpoint whose answer ``boost_limits`` judges (#624)."""
        return bool(
            eid is not None
            and service == "set_temperature"
            and deadband is not None
            and temp_intent in ("heat", "cool")
            and "temperature" in data
            and eid in self.acs
            and state is not None
            and not _should_use_cache(state)
        )

    @staticmethod
    def _held_beyond_limit(eid: str, data: dict, side: str) -> bool:
        """True when the dwell holds a value past the limit just applied: one the device refuses."""
        record = _proportional_sent.get(eid)
        held = record.values.get("temperature") if record is not None else None
        if held is None:
            return False
        value = float(data["temperature"])
        return held > value if side == "heat" else held < value

    def _boost_frame(self, eid: str, state: Any, side: str) -> tuple[float | None, float]:
        """Room target in device units (None without one) and the step a refusal is told from rounding by."""
        step = _resolve_step(self.hass, state.attributes)
        unit_step = 1.0 if self.hass.config.units.temperature_unit == UnitOfTemperature.FAHRENHEIT else 0.5
        # A device without a step that shows whole degrees rounds to them
        rounding = max(step or _learned_setback_step(self.hass, state.attributes), unit_step)
        heat, cool = self._current_target_pair()
        target = heat if side == "heat" else cool
        if target is None:
            return None, rounding
        # The target of the run: a pre-heat or pre-cool aims at the coming block
        target = self.direct_target(MODE_HEATING if side == "heat" else MODE_COOLING, target)
        target_ha = celsius_to_ha_temp(self.hass, target + self._head_offset(eid, side))
        if step is not None:
            target_ha = _snap_to_step(target_ha, step)
        return target_ha, rounding

    def _within_boost_limit(self, eid: str, data: dict, state: Any, side: str) -> dict:
        """*data* after judging the last proportional sends, its setpoint no deeper than the device takes."""
        reported = state.attributes.get("temperature")
        target_ha, step = self._boost_frame(eid, state, side)
        boost_limits.judge(
            eid,
            mode=state.state,
            reported=float(reported) if isinstance(reported, (int, float)) else None,
            reported_at=_reported_at(state),
            now=_now(),
            step=step,
        )
        if target_ha is None:
            return data
        value = boost_limits.clamp(eid, side, float(data["temperature"]), target_ha, _now())
        return data if value == data["temperature"] else {**data, "temperature": value}

    def _note_boost_send(self, eid: str, data: dict, state: Any, side: str, before: float, at: float, ok: bool) -> None:
        _, step = self._boost_frame(eid, state, side)
        boost_limits.sent(eid, side, float(data["temperature"]), before, at, step=step, ok=ok)

    async def _call(self, service: str, data: dict, *, temp_intent: str = "", deadband: float | None = None) -> str:
        """Send a climate service call unless the device already holds the value.

        Returns ``_CALL_SENT``, ``_CALL_CONFIRMED``, ``_CALL_SKIPPED`` or ``_CALL_FAILED``.
        A sent command also remembers the targets it was computed for, which is what
        the compressor hold compares against (``_active_targets``).
        """
        eid = data.get("entity_id")
        state = self.hass.states.get(eid) if eid else None

        # Delegate "turn off" to fallback-aware helper (handles heat-only TRVs)
        if service == "set_hvac_mode" and data.get("hvac_mode") == "off" and eid:
            await async_idle_device(
                self.hass,
                eid,
                self._devices,
                area_id=self._area_id,
                targets=self._idle_targets,
                use_setpoint_offset=self.has_external_sensor,
                head_offset=self._head_offset(eid, "idle"),
                force_off=self._force_off,
                release_setback=self._group_conflicts(eid),
                room_running=True,
            )
            return _CALL_SKIPPED

        # Before redundancy and dwell: a mode the device never shows would otherwise resend every cycle
        if eid:
            stripped = without_boost_heat_mode(self.hass, service, data)
            if stripped is None:
                return _CALL_SKIPPED
            data = stripped

        # Resolve hvac_mode to a supported mode (handles auto-only devices)
        if service == "set_hvac_mode" and state:
            hvac_modes = state.attributes.get("hvac_modes") or []
            resolved = resolve_hvac_mode(data["hvac_mode"], hvac_modes)
            if resolved is None:
                if not has_reliable_hvac_modes(state):
                    if (
                        state.state == "off"
                        and data["hvac_mode"] not in ("off", "fan_only")
                        and "fan_only" in hvac_modes
                    ):
                        resolved = "fan_only"
                        _LOGGER.debug(
                            "Area '%s': device '%s' is off with incomplete modes, pre-activating via fan_only (#135)",
                            self._area_id,
                            eid,
                        )
                    else:
                        resolved = data["hvac_mode"]
                        _LOGGER.debug(
                            "Area '%s': device '%s' has incomplete modes, sending '%s' directly",
                            self._area_id,
                            eid,
                            resolved,
                        )
                else:
                    _LOGGER.debug(
                        "Area '%s': device '%s' does not support '%s' or any fallback, skipping",
                        self._area_id,
                        eid,
                        data["hvac_mode"],
                    )
                    return _CALL_SKIPPED
            if resolved != data["hvac_mode"]:
                _LOGGER.debug(
                    "Area '%s': device '%s' resolved '%s' -> '%s'",
                    self._area_id,
                    eid,
                    data["hvac_mode"],
                    resolved,
                )
                data = {**data, "hvac_mode": resolved}

        # Resolve hvac_mode bundled with set_temperature (#337).  Sending the
        # mode atomically with the temperature prevents integrations that
        # build device commands from a stale power cache (e.g. midea_ac_lan)
        # from turning the device back off right after set_hvac_mode.  When
        # the device reports modes that exclude the desired one with no
        # fallback (e.g. ["off", "fan_only"], #100/#135) the key is dropped
        # and the previous two-call behavior is kept.  An empty hvac_modes
        # list keeps the raw mode, mirroring the set_hvac_mode direct-send
        # path for devices with unreliable mode reporting.
        if service == "set_temperature" and "hvac_mode" in data and state:
            hvac_modes = state.attributes.get("hvac_modes") or []
            resolved = resolve_hvac_mode(data["hvac_mode"], hvac_modes)
            if resolved is None:
                data = {k: v for k, v in data.items() if k != "hvac_mode"}
            elif resolved != data["hvac_mode"]:
                data = {**data, "hvac_mode": resolved}

        # Clamp temperature to device min/max range (before redundancy check
        # so that e.g. 30°C clamped to 25°C is correctly seen as redundant
        # when the device is already at 25°C)
        if service == "set_temperature" and state and "temperature" in data:
            dev_min = state.attributes.get("min_temp")
            dev_max = state.attributes.get("max_temp")
            temp = data["temperature"]
            if dev_max is not None and temp > dev_max:
                data = {**data, "temperature": dev_max}
            if dev_min is not None and temp < dev_min:
                data = {**data, "temperature": dev_min}

        # Adapt for dual-setpoint devices (e.g. Bosch BTH-RM230Z):
        # when device exposes target_temp_low/high, convert single temperature
        # to the appropriate range format based on the caller's intent.
        if (
            service == "set_temperature"
            and state
            and "temperature" in data
            and temp_intent
            and state.attributes.get("target_temp_low") is not None
        ):
            temp = data["temperature"]
            dev_max = state.attributes.get("max_temp", temp)
            dev_min = state.attributes.get("min_temp", temp)
            if temp_intent == "heat":
                cur_high = state.attributes.get("target_temp_high", dev_max)
                data = {k: v for k, v in data.items() if k != "temperature"}
                data["target_temp_low"] = temp
                data["target_temp_high"] = max(temp, cur_high)
            elif temp_intent == "cool":
                cur_low = state.attributes.get("target_temp_low", dev_min)
                data = {k: v for k, v in data.items() if k != "temperature"}
                data["target_temp_low"] = min(temp, cur_low)
                data["target_temp_high"] = temp

        # Clamp dual-setpoint data to device min/max
        if service == "set_temperature" and state and "target_temp_low" in data:
            dev_min = state.attributes.get("min_temp")
            dev_max = state.attributes.get("max_temp")
            if dev_min is not None and data["target_temp_low"] < dev_min:
                data = {**data, "target_temp_low": dev_min}
            if dev_max is not None and data["target_temp_high"] > dev_max:
                data = {**data, "target_temp_high": dev_max}

        # Snap to device's target_temp_step (e.g. 1.0 for ACs that only accept integers)
        if service == "set_temperature" and state:
            step = _resolve_step(self.hass, state.attributes)
            if step is not None:
                dev_min = state.attributes.get("min_temp")
                dev_max = state.attributes.get("max_temp")
                if "temperature" in data:
                    t = _snap_to_step(data["temperature"], step)
                    if dev_max is not None and t > dev_max:
                        t = dev_max
                    if dev_min is not None and t < dev_min:
                        t = dev_min
                    data = {**data, "temperature": t}
                if "target_temp_low" in data:
                    lo = _snap_to_step(data["target_temp_low"], step)
                    if dev_min is not None and lo < dev_min:
                        lo = dev_min
                    data = {**data, "target_temp_low": lo}
                if "target_temp_high" in data:
                    hi = _snap_to_step(data["target_temp_high"], step)
                    if dev_max is not None and hi > dev_max:
                        hi = dev_max
                    data = {**data, "target_temp_high": hi}

        # Unusable state and no step to snap to: the sent-command cache only recognises
        # identical values, so a proportional setpoint that drifts with the room
        # temperature would go out every cycle or two. Quantize it to the unit the
        # device can show anyway (#416). Direct targets and Managed Mode, which send the
        # plain room target, keep their exact value.
        if (
            service == "set_temperature"
            and "temperature" in data
            and eid not in self._direct_eids
            and self.has_external_sensor
            and state
            and _should_use_cache(state)
            and _resolve_step(self.hass, state.attributes) is None
        ):
            unit_step = 1.0 if self.hass.config.units.temperature_unit == UnitOfTemperature.FAHRENHEIT else 0.5
            t = _snap_to_step(data["temperature"], unit_step)
            dev_min = state.attributes.get("min_temp")
            dev_max = state.attributes.get("max_temp")
            if dev_max is not None and t > dev_max:
                t = dev_max
            if dev_min is not None and t < dev_min:
                t = dev_min
            data = {**data, "temperature": t}

        probed = self._boost_probed(eid, service, data, state, temp_intent, deadband)
        limited = False
        if probed and eid is not None:
            limited_data = self._within_boost_limit(eid, data, state, temp_intent)
            limited = limited_data is not data
            data = limited_data

        if service == "set_temperature" and state:
            data = below_max_temp(self.hass, state, data)

        # --- Redundancy: primary (device state) then fallback (sent cache) ---
        skip = False
        cache_checked = False
        # True when the skip proves the device already holds exactly this value
        # (not merely within the proportional deadband)
        confirmed = False
        if state:
            if service == "set_hvac_mode" and state.state == data.get("hvac_mode"):
                skip = confirmed = True
            elif service == "set_temperature":
                # Dual-setpoint (range) devices: proportional deadband is intentionally
                # NOT applied here — it only governs single-setpoint gentle-regime sends.
                if "target_temp_low" in data:
                    cur_low = state.attributes.get("target_temp_low")
                    cur_high = state.attributes.get("target_temp_high")
                    des_low = data.get("target_temp_low")
                    des_high = data.get("target_temp_high")
                    if (
                        cur_low is not None
                        and des_low is not None
                        and cur_high is not None
                        and des_high is not None
                        and self._holds(eid, "target_temp_low", des_low, cur_low)
                        and self._holds(eid, "target_temp_high", des_high, cur_high)
                    ):
                        skip = confirmed = True
                else:
                    current = state.attributes.get("temperature")
                    desired = data.get("temperature")
                    if current is not None and desired is not None:
                        if deadband is not None and deadband > 0.0:
                            ha_deadband = celsius_delta_to_ha(self.hass, deadband)
                            if abs(float(current) - float(desired)) < ha_deadband:
                                skip = True
                        elif self._holds(eid, "temperature", desired, current):
                            skip = confirmed = True

        # Fallback: check sent-command cache (for IR devices without state feedback).
        # Proportional deadband is intentionally NOT applied here — it is anchored to
        # live device state, while this branch handles IR/no-state devices via the cache.
        if not skip and eid and _should_use_cache(state):
            cache_checked = True
            cached = _cached_command(eid, service)
            if cached is not None and not _cache_expired(eid, service):
                if service == "set_hvac_mode":
                    if cached.get("hvac_mode") == data.get("hvac_mode"):
                        skip = True
                elif service == "set_temperature":
                    if "target_temp_low" in data:
                        c_low = cached.get("target_temp_low")
                        c_high = cached.get("target_temp_high")
                        d_low = data.get("target_temp_low")
                        d_high = data.get("target_temp_high")
                        if (
                            c_low is not None
                            and d_low is not None
                            and c_high is not None
                            and d_high is not None
                            and round(c_low, 1) == round(d_low, 1)
                            and round(c_high, 1) == round(d_high, 1)
                        ):
                            skip = True
                    else:
                        c_temp = cached.get("temperature")
                        d_temp = data.get("temperature")
                        if c_temp is not None and d_temp is not None and round(c_temp, 1) == round(d_temp, 1):
                            skip = True

        if (
            not skip
            and eid
            and not (limited and self._held_beyond_limit(eid, data, temp_intent))
            and self._proportional_dwell_active(eid, service, data, state, deadband)
        ):
            _LOGGER.debug(
                "Area '%s': keeping proportional setpoint on '%s' (changed less than %ds ago)",
                self._area_id,
                eid,
                PROPORTIONAL_SETPOINT_DWELL_SECONDS,
            )
            return _CALL_SKIPPED

        # A setpoint sent while the mode command is still unreported turns a cloud AC on again
        if (
            not skip
            and eid
            and service == "set_temperature"
            and data.get("hvac_mode")
            and _cloud_command_settling(
                self.hass, eid, "set_hvac_mode", {"entity_id": eid, "hvac_mode": data["hvac_mode"]}
            )
        ):
            return _CALL_SKIPPED

        # Cloud AC: the previous status is still showing, so the same command is not a retry yet
        if not skip and eid and _cloud_command_settling(self.hass, eid, service, data):
            _LOGGER.debug(
                "Area '%s': '%s' still shows the status from before %s, waiting for the cloud",
                self._area_id,
                eid,
                service,
            )
            return _CALL_SKIPPED

        if skip:
            if confirmed and eid:
                _note_applied(eid, service, data)
            if service == "set_temperature" and eid and self._idle_targets is not None:
                # After a reload nothing has been sent yet although the unit already runs: start the
                # hold reference here, but never replace a remembered one (that is what a send does)
                _active_targets.setdefault(eid, (self._idle_targets.heat, self._idle_targets.cool))
            return _CALL_CONFIRMED if confirmed or cache_checked else _CALL_SKIPPED

        # A switch-on goes out as set_hvac_mode first, then the setpoint with the mode again
        previous = _last_commands.get(eid) if eid else None
        switches_on = bool(data.get("hvac_mode")) and (
            (state.state if state else None) != data["hvac_mode"]
            or (previous is not None and previous.get("service") == "set_hvac_mode")
        )
        # Only a send in the mode the device already runs in is answered by its setpoint
        probe_before = (
            state.attributes.get("temperature") if probed and state is not None and state.state == temp_intent else None
        )
        if not isinstance(probe_before, (int, float)):
            probe_before = None
        if eid and _backed_off(service, data):
            _dwell_reasserting.pop(eid, None)
            return _CALL_FAILED
        sent_at = _now()
        try:
            await _send(self.hass, service, data)
            if eid:
                _remember_command(eid, service, data, proportional=probe_before is not None)
                if probe_before is not None:
                    self._note_boost_send(eid, data, state, temp_intent, float(probe_before), sent_at, True)
                if self._idle_targets is not None:
                    _active_targets[eid] = (self._idle_targets.heat, self._idle_targets.cool)
                if deadband is not None and service == "set_temperature" and _carries_setpoint(data):
                    _proportional_sent[eid] = _ProportionalSend(
                        at=_dwell_reasserting.get(eid, _now()),
                        targets=self._current_target_pair(),
                        values=_controlled_setpoints(data, temp_intent),
                        switched_on=switches_on,
                    )
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning(
                "Area '%s': climate.%s failed on '%s'",
                self._area_id,
                service,
                data.get("entity_id"),
                exc_info=True,
            )
            if eid and probe_before is not None:
                if isinstance(err, TimeoutError):
                    # says nothing about the value
                    boost_limits.forget_probe(eid)
                else:
                    self._note_boost_send(eid, data, state, temp_intent, float(probe_before), sent_at, False)
            return _CALL_FAILED
        finally:
            if eid:
                _dwell_reasserting.pop(eid, None)
        return _CALL_SENT
