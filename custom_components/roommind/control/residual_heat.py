"""Residual heat modeling for thermal mass (underfloor heating, radiators).

After heating stops, the thermal mass (floor screed, radiator body) continues
releasing stored energy into the room.  This module provides functions to
compute the decaying residual heat fraction so that the EKF and MPC can
account for it instead of mis-attributing the continued warming to solar
gain or insulation effects.

The AC counterpart is the rebound charge: an AC cools the air, which drops
below the building mass and warms back up after the run (see thermal_model).
"""

from __future__ import annotations

import math

from ..const import (
    AC_REBOUND_CUTOFF,
    AC_REBOUND_TAU_MINUTES,
    DEFAULT_COMPRESSOR_MIN_RUN_MINUTES,
    HEATING_SYSTEM_PROFILES,
    HEATING_SYSTEM_RADIATOR,
    RADIATOR_SHORT_RUN_AFTERGLOW_K,
    RESIDUAL_HEAT_CUTOFF,
)
from ..utils.device_utils import get_ac_eids, get_trv_eids


def _initial_share(profile: dict[str, float], heating_duration_minutes: float, scale: float) -> float:
    """Afterglow share right after the stop at full power, before the cap.

    The charge fraction accounts for how much the thermal mass absorbed during the run;
    an unknown duration counts as fully charged.
    """
    tau_charge = profile.get("tau_charge_minutes", profile["tau_minutes"])
    if heating_duration_minutes > 0 and tau_charge > 0:
        charge_fraction = 1.0 - math.exp(-heating_duration_minutes / tau_charge)
    else:
        charge_fraction = 1.0
    return float(profile["initial_fraction"]) * scale * charge_fraction


def compute_residual_heat(
    elapsed_minutes: float,
    system_type: str,
    last_power_fraction: float = 1.0,
    heating_duration_minutes: float = 0.0,
    scale: float = 1.0,
    tau_minutes: float | None = None,
    capped: bool = True,
) -> float:
    """Compute normalised residual heat fraction after heating stopped.

    The result is in [0, initial_fraction] and represents the fraction of
    ``beta_h`` (learned heating rate) still being delivered by thermal mass.

    The *charge_fraction* accounts for how long heating was active before
    it stopped — a brief 10-minute run barely warms the screed, whereas
    a 4-hour run fully charges it.

    Args:
        elapsed_minutes: Time since heating stopped (must be >= 0).
        system_type: Key into ``HEATING_SYSTEM_PROFILES`` (e.g. "underfloor").
        last_power_fraction: Power fraction that was active before stopping.
        heating_duration_minutes: How long heating was active before stopping.
        scale: Learned per-room multiplier on the profile's ``initial_fraction``
            (see ``ResidualHeatLearner``); 1.0 is the profile as is.
        tau_minutes: Learned per-room decay time of the afterglow; None uses the
            profile's ``tau_minutes``. The charge time stays the profile's.
        capped: Cap the result at *last_power_fraction*; False gives the plain exponential,
            from which the controller rebuilds the capped curve ahead.

    Returns:
        Residual heat fraction in [0, min(initial_fraction * scale, last_power_fraction)].
        Returns 0.0 for unknown or empty system types (backwards-compatible default).
    """
    profile = HEATING_SYSTEM_PROFILES.get(system_type)
    if not profile or elapsed_minutes < 0:
        return 0.0

    tau = profile["tau_minutes"] if tau_minutes is None else tau_minutes

    if tau <= 0:
        return 0.0

    q = (
        _initial_share(profile, heating_duration_minutes, scale)
        * math.exp(-elapsed_minutes / tau)
        * last_power_fraction
    )
    # A closed valve cannot make the emitter give off more than the run delivered. With a
    # learned scale far above the profile (sensor lagging the radiator) the afterglow came out
    # at up to 3x the heating rate, so stopping looked better than heating: short pulses that
    # ended before the reading moved, and idling below the target while the heat faded.
    if capped:
        q = min(q, last_power_fraction)
    return q if q >= RESIDUAL_HEAT_CUTOFF else 0.0


def build_residual_series(
    elapsed_minutes: float,
    system_type: str,
    n_blocks: int,
    dt_minutes: float = 5.0,
    last_power_fraction: float = 1.0,
    heating_duration_minutes: float = 0.0,
    scale: float = 1.0,
    tau_minutes: float | None = None,
) -> list[float]:
    """Build a decaying residual heat series for MPC lookahead.

    Each entry represents the q_residual at the start of the corresponding
    time block, evenly spaced by *dt_minutes*.

    Returns:
        List of length *n_blocks* with decaying residual fractions.
    """
    return [
        compute_residual_heat(
            elapsed_minutes + i * dt_minutes,
            system_type,
            last_power_fraction,
            heating_duration_minutes,
            scale,
            tau_minutes,
        )
        for i in range(n_blocks)
    ]


def residual_tau(system_type: str, learned: float | None = None) -> float:
    """Decay time of *system_type*'s afterglow: the room's learned one, else the profile's (0.0 without one)."""
    if learned is not None:
        return learned
    profile = HEATING_SYSTEM_PROFILES.get(system_type)
    return float(profile["tau_minutes"]) if profile else 0.0


def get_min_run_blocks(system_type: str, dt_minutes: float = 5.0) -> int:
    """Return the minimum number of MPC blocks for a given heating system.

    Falls back to 2 blocks (the existing default) when the system type is
    unknown or empty.
    """
    profile = HEATING_SYSTEM_PROFILES.get(system_type)
    if not profile or dt_minutes <= 0:
        return 2  # existing default
    return max(2, math.ceil(profile["min_run_minutes"] / dt_minutes))


def ac_heat_min_run_blocks(
    devices: list[dict],
    groups: list[dict],
    *,
    run_system: str = "",
    room_system: str = "",
    dt_minutes: float = 5.0,
) -> int | None:
    """Min run in blocks of a heating run the room's ACs carry alone, set by their compressor groups (#610).

    A group allowing runs shorter than RoomMind's default (``get_min_run_blocks("")``) shortens
    the run to its own min run: the default overshot small zones on a full-output furnace behind
    an AC-type thermostat. The longest group min run over the ACs decides, never above the
    default. Only under the rules of ``""`` and without TRVs heating along (none in the room, or
    orchestration gave the run to the ACs). Cooling keeps the default: shorter runs only pulled
    the air down and the room rebounded past the target (sim). None when that does not apply or
    an AC is in no group: the caller keeps its own rule.
    """
    acs = get_ac_eids(devices)
    if not acs or dt_minutes <= 0 or run_system or (get_trv_eids(devices) and not room_system):
        return None
    longest = 0.0
    for eid in acs:
        minutes = [
            g.get("min_run_minutes", DEFAULT_COMPRESSOR_MIN_RUN_MINUTES) for g in groups if eid in g.get("members", [])
        ]
        if not minutes:
            return None
        longest = max(longest, *minutes)
    default = get_min_run_blocks("", dt_minutes)
    return max(1, min(default, math.ceil(longest / dt_minutes)))


def heat_min_run_blocks(
    system_type: str,
    dt_minutes: float = 5.0,
    *,
    q_heat: float = 0.0,
    scale: float = 1.0,
    tau_minutes: float | None = None,
    fast_heater: bool = False,
) -> int:
    """Minimum heating run in blocks, shortened for radiators that store a lot of heat.

    The rise the stored heat of one regular min run gives after the stop (learned
    ``scale`` and decay ``tau_minutes``, full power, losses left out) above
    ``RADIATOR_SHORT_RUN_AFTERGLOW_K`` makes the run a single block: the heat of the
    regular one alone would carry the room past its target. Not with a heat-capable AC
    in the room (``fast_heater``): ``q_heat`` is then the split's, and its compressor
    must not run 5-min cycles (unless its group allows them, ``ac_heat_min_run_blocks``).
    """
    base = get_min_run_blocks(system_type, dt_minutes)
    if fast_heater or system_type != HEATING_SYSTEM_RADIATOR or q_heat <= 0 or dt_minutes <= 0:
        return base
    rise = afterglow_rise_k(system_type, q_heat, base * dt_minutes, scale, tau_minutes)
    return 1 if rise > RADIATOR_SHORT_RUN_AFTERGLOW_K else base


def afterglow_rise_k(
    system_type: str,
    q_heat: float,
    run_minutes: float,
    scale: float = 1.0,
    tau_minutes: float | None = None,
) -> float:
    """How far the stored heat of a full-power run of *run_minutes* lifts the room after the stop.

    The whole afterglow, losses left out: initial share x decay time, and while the share
    is capped at full power it stays there until the uncapped decay falls below it.
    """
    tau = residual_tau(system_type, tau_minutes)
    q0 = compute_residual_heat(0.0, system_type, 1.0, run_minutes, scale, tau_minutes)
    if q0 >= 1.0:
        uncapped = _initial_share(HEATING_SYSTEM_PROFILES[system_type], run_minutes, scale)
        return q_heat * tau * (1.0 + math.log(uncapped)) / 60.0
    return q_heat * q0 * tau / 60.0


def advance_rebound(charge: float, drive: float, dt_minutes: float) -> float:
    """AC rebound charge after *dt_minutes*.

    The charge (0..1) is the air's offset below the building mass relative to a
    long run. It relaxes towards *drive* (1 while the AC cools, 0 otherwise) with
    ``AC_REBOUND_TAU_MINUTES``. On/off, not the power fraction: a unit runs near
    full power until its own sensor is satisfied, a low proportional setpoint
    does not change that.
    """
    if dt_minutes <= 0:
        return charge
    result = drive + (charge - drive) * math.exp(-dt_minutes / AC_REBOUND_TAU_MINUTES)
    return result if result >= AC_REBOUND_CUTOFF else 0.0


def mean_rebound(charge: float, drive: float, dt_minutes: float) -> float:
    """Mean charge over *dt_minutes* starting at *charge* (the ``q_rebound`` of that step)."""
    if dt_minutes <= 0:
        return charge
    tau = AC_REBOUND_TAU_MINUTES
    return drive + (charge - drive) * tau / dt_minutes * (1.0 - math.exp(-dt_minutes / tau))
