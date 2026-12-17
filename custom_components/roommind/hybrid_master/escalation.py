"""Escalation state machine and target calculation for Hybrid Master."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .models import EconomicBoostConfig, EscalationConfig, SystemMode


@dataclass
class EscalationContext:
    """Inputs needed to evaluate escalation and master setpoint targets."""

    now: datetime
    system_mode: SystemMode
    has_demand: bool
    highest_secondary_target: float | None
    current_master_setpoint: float | None
    outdoor_temp: float | None
    season: str | None
    is_home: bool | None
    escalation_cfg: EscalationConfig
    economic_cfg: EconomicBoostConfig
    cop: float | None = None
    electricity_price_eur_kwh: float | None = None
    gas_price_raw: float | None = None
    # Measured temperature at the master thermostat (for target_mode "measured_step").
    measured_temp: float | None = None


@dataclass
class EscalationState:
    """Mutable state tracked across evaluation cycles."""

    tado_basis: float | None = None
    last_written_target: float | None = None
    last_written_at: datetime | None = None
    demand_active_since: datetime | None = None
    demand_cleared_since: datetime | None = None
    home_since: datetime | None = None
    away_since: datetime | None = None
    economic_boost_active: bool = False
    # Setpoints this layer wrote since the last return to basis. A master setpoint equal to one of
    # them is our own (possibly late-arriving) value, never a new basis.
    written_targets: list[float] = field(default_factory=list)
    # The master is (or was, until it is back on basis) raised by this layer.
    escalated: bool = False
    # Last escalation target, kept during the stop delay and for the measured_step ratchet.
    last_target: float | None = None
    # When the escalation target last changed (minimum time between changes).
    last_change_at: datetime | None = None


@dataclass
class EscalationResult:
    """Calculated escalation decision for the current cycle."""

    active: bool
    economic_boost_active: bool
    reason: str
    step_size: float
    tado_basis: float | None
    master_target: float | None
    hold_master_zone_trvs: bool
    # The new target was held back by the minimum time between changes.
    throttled: bool = False


def _is_gas_cheaper_than_hp(
    cop: float | None,
    electricity_price: float | None,
    gas_price_raw: float | None,
    cfg: EconomicBoostConfig,
) -> bool:
    """Return True when delivered heat from gas is cheaper than from the heat pump."""
    if cop is None or cop <= 0:
        return False
    if electricity_price is None or electricity_price < 0:
        return False
    if gas_price_raw is None or gas_price_raw < 0:
        return False

    hp_cost_per_kwh = electricity_price / cop
    efficiency = cfg.boiler_efficiency if cfg.boiler_efficiency > 0 else 0.95
    if cfg.gas_price_unit == "eur_per_kwh":
        gas_cost_per_kwh = gas_price_raw / efficiency
    else:
        kwh_per_m3 = cfg.gas_kwh_per_m3 if cfg.gas_kwh_per_m3 > 0 else 9.77
        gas_cost_per_kwh = gas_price_raw / (kwh_per_m3 * efficiency)

    return gas_cost_per_kwh < hp_cost_per_kwh


def _evaluate_economic_boost(
    state: EscalationState,
    ctx: EscalationContext,
) -> bool:
    """Determine whether economic gas boost is active (hybrid_heat_pump only)."""
    ecfg = ctx.economic_cfg
    if ctx.system_mode != "hybrid_heat_pump" or not ecfg.enabled:
        state.economic_boost_active = False
        return False

    if ctx.cop is None or ctx.electricity_price_eur_kwh is None or ctx.gas_price_raw is None:
        # Missing telemetry: safely fall back to normal step-wise modulation.
        state.economic_boost_active = False
        return False

    cheaper_gas = _is_gas_cheaper_than_hp(ctx.cop, ctx.electricity_price_eur_kwh, ctx.gas_price_raw, ecfg)
    if not cheaper_gas:
        state.economic_boost_active = False
        return False

    threshold = ecfg.min_cop_threshold
    hysteresis = max(0.0, ecfg.cop_hysteresis)

    if state.economic_boost_active:
        # Stay active until COP recovers above threshold + hysteresis.
        if ctx.cop > (threshold + hysteresis):
            state.economic_boost_active = False
    else:
        if ctx.cop < threshold:
            state.economic_boost_active = True

    return state.economic_boost_active


_SETPOINT_TOLERANCE = 0.15
_MAX_REMEMBERED_WRITES = 20
# measured_step: a lower target is only taken once the previous one is this much above step.
_MEASURED_DROP_MARGIN = 0.5


def _is_own_value(state: EscalationState, current: float) -> bool:
    """True when `current` is a setpoint this layer wrote (thermostats report it with a delay)."""
    return any(abs(current - written) <= _SETPOINT_TOLERANCE for written in state.written_targets)


def remember_written_target(state: EscalationState, target: float) -> None:
    """Record a setpoint written to the master, so its echo is not taken for a new basis."""
    state.written_targets.append(target)
    del state.written_targets[:-_MAX_REMEMBERED_WRITES]


def _reconcile_basis(
    state: EscalationState,
    ctx: EscalationContext,
    demand_sustained: bool,
) -> float | None:
    """Track the master's own (schedule / manual) setpoint as basis.

    A setpoint that differs from the basis is a new basis (schedule step, manual dial), unless
    this layer wrote it: a raised setpoint read back one or several cycles later (slow cloud
    thermostats such as Tado) must not become the basis, or every step would build on the last.
    """
    current = ctx.current_master_setpoint
    if current is not None and not _is_own_value(state, current):
        if state.tado_basis is None or abs(current - state.tado_basis) >= _SETPOINT_TOLERANCE:
            state.tado_basis = current

    if demand_sustained and state.tado_basis is None and current is not None:
        state.tado_basis = current

    return state.tado_basis


def _round_half(value: float) -> float:
    """Round to 0.5, halves up (like Jinja's round on value * 2 / 2)."""
    return math.floor(value * 2 + 0.5) / 2


def _step_target(
    state: EscalationState,
    ctx: EscalationContext,
    basis: float,
    step_size: float,
) -> tuple[float, str]:
    """Escalation target for the configured target mode, capped and never below basis."""
    ecfg = ctx.escalation_cfg
    cap = min(ecfg.max_master_target, basis + ecfg.max_offset_above_basis)
    measured = ctx.measured_temp

    if ecfg.target_mode == "measured_step" and measured is not None:
        new = _round_half(min(measured + step_size, cap))
        previous = state.last_target
        if previous is not None and new < previous and (previous - measured) <= step_size + _MEASURED_DROP_MARGIN:
            new = previous  # ratchet: hold the higher target while the room is still close to it
        target, reason = new, "measured_step"
    else:
        target = basis + step_size
        reason = "step_escalation" if ecfg.target_mode == "basis_step" else "step_escalation_no_measurement"

    return round(max(basis, min(target, cap)), 1), reason


def _back_on_basis(state: EscalationState, ctx: EscalationContext, basis: float | None) -> bool:
    """The master shows its basis again (or there is no basis to go back to).

    An unavailable master is not back: had it counted, a return lost during a cloud outage made
    the raised setpoint, reported once the master was back, the new basis.
    """
    current = ctx.current_master_setpoint
    return basis is None or (current is not None and abs(current - basis) < _SETPOINT_TOLERANCE)


def evaluate_escalation(
    state: EscalationState,
    ctx: EscalationContext,
) -> EscalationResult:
    """Evaluate step-wise or economic-boost target for the master thermostat."""
    ecfg = ctx.escalation_cfg
    now = ctx.now

    # Track presence timers (default to True if no presence entity is configured).
    home_now = True if ctx.is_home is None else bool(ctx.is_home)
    if home_now:
        state.home_since = state.home_since or now
        state.away_since = None
    else:
        state.away_since = state.away_since or now
        state.home_since = None

    home_debounced = state.home_since is not None and (now - state.home_since) >= timedelta(
        minutes=max(0, ecfg.presence_home_delay_minutes)
    )
    away_debounced = state.away_since is not None and (now - state.away_since) >= timedelta(
        minutes=max(0, ecfg.presence_away_delay_minutes)
    )

    # Track demand start / stop debounce timers.
    if ctx.has_demand:
        state.demand_cleared_since = None
        state.demand_active_since = state.demand_active_since or now
    else:
        state.demand_active_since = None
        state.demand_cleared_since = state.demand_cleared_since or now

    demand_sustained = state.demand_active_since is not None and (now - state.demand_active_since) >= timedelta(
        minutes=max(0, ecfg.debounce_start_minutes)
    )
    demand_cleared_debounced = (
        not ctx.has_demand
        and state.demand_cleared_since is not None
        and (now - state.demand_cleared_since) >= timedelta(minutes=max(0, ecfg.debounce_stop_minutes))
    )

    basis = _reconcile_basis(state, ctx, demand_sustained)

    # Determine step size (0.5 -> 1.0 after 30m in frost or 90m in winter).
    step_size = ecfg.base_step
    if demand_sustained and state.demand_active_since is not None:
        elapsed = now - state.demand_active_since
        is_frost = ctx.outdoor_temp is not None and ctx.outdoor_temp < ecfg.frost_temp_threshold
        is_winter = (ctx.season or "").strip().lower() == "winter"

        if is_frost and elapsed >= timedelta(minutes=max(0, ecfg.frost_boost_delay_minutes)):
            step_size = ecfg.boost_step
        elif is_winter and elapsed >= timedelta(minutes=max(0, ecfg.winter_boost_delay_minutes)):
            step_size = ecfg.boost_step

    if demand_cleared_debounced:
        step_size = ecfg.base_step
        state.economic_boost_active = False

    eco_active = _evaluate_economic_boost(state, ctx) if demand_sustained else False

    def finish(result: EscalationResult) -> EscalationResult:
        """Remember what the master is set to, so the next cycle can hold or ratchet it."""
        if result.active:
            previous = state.last_target
            changed = previous is None or result.master_target is None or abs(result.master_target - previous) >= 0.05
            min_gap = timedelta(minutes=max(0, ecfg.min_change_minutes))
            if (
                changed
                and previous is not None
                and state.last_change_at is not None
                and now - state.last_change_at < min_gap
            ):
                # Too soon after the last change: keep the previous target for now.
                result.master_target = previous
                result.throttled = True
            elif changed:
                state.last_change_at = now
            state.escalated = True
            state.last_target = result.master_target
        return result

    def back_to_basis(reason: str) -> EscalationResult:
        """Put the master back on its basis; done once the thermostat reports it."""
        state.economic_boost_active = False
        state.last_target = None
        if _back_on_basis(state, ctx, basis):
            state.escalated = False
            state.written_targets.clear()
        return EscalationResult(
            active=False,
            economic_boost_active=False,
            reason=reason,
            step_size=step_size,
            tado_basis=basis,
            master_target=basis,
            hold_master_zone_trvs=False,
        )

    def idle(reason: str = "idle") -> EscalationResult:
        state.last_target = None
        return EscalationResult(
            active=False,
            economic_boost_active=False,
            reason=reason,
            step_size=step_size,
            tado_basis=basis,
            master_target=None,
            hold_master_zone_trvs=False,
        )

    # If away is debounced, return master to baseline rather than escalating.
    if away_debounced:
        return back_to_basis("away_reset")

    highest_target = ctx.highest_secondary_target
    target_above_min = highest_target is not None and highest_target > ecfg.min_secondary_target

    if not demand_sustained or not home_debounced or not target_above_min or basis is None:
        if state.escalated and not demand_cleared_debounced and ctx.has_demand is False and state.last_target:
            # Demand just stopped: keep the raised target until the stop delay has passed.
            return EscalationResult(
                active=True,
                economic_boost_active=False,
                reason="stop_delay",
                step_size=step_size,
                tado_basis=basis,
                master_target=state.last_target,
                hold_master_zone_trvs=True,
            )
        if state.escalated and ecfg.return_to_basis and basis is not None:
            return back_to_basis("return_to_basis")
        return idle()

    if eco_active and highest_target is not None:
        # Jump directly toward desired secondary target while gas boost is cheaper.
        boost_target = highest_target
        if ctx.economic_cfg.max_economic_boost_target is not None:
            boost_target = min(boost_target, ctx.economic_cfg.max_economic_boost_target)
        raw_target = min(boost_target, ecfg.max_master_target)
        clamped_target = round(max(basis, raw_target), 1)
        return finish(
            EscalationResult(
                active=True,
                economic_boost_active=True,
                reason="economic_gas_boost",
                step_size=step_size,
                tado_basis=basis,
                master_target=clamped_target,
                hold_master_zone_trvs=True,
            )
        )

    final_target, reason = _step_target(state, ctx, basis, step_size)
    return finish(
        EscalationResult(
            active=True,
            economic_boost_active=False,
            reason=reason,
            step_size=step_size,
            tado_basis=basis,
            master_target=final_target,
            hold_master_zone_trvs=True,
        )
    )
