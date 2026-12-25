"""Constants for the RoomMind integration."""

import asyncio
import time
from typing import Any, NamedTuple

from homeassistant.const import Platform
from homeassistant.core import Context, HomeAssistant

DOMAIN = "roommind"
VERSION = "2.3.0"

# Platforms
PLATFORMS = [Platform.SENSOR, Platform.SWITCH, Platform.BINARY_SENSOR, Platform.CLIMATE]

# Climate modes
CLIMATE_MODE_AUTO = "auto"
CLIMATE_MODE_HEAT_ONLY = "heat_only"
CLIMATE_MODE_COOL_ONLY = "cool_only"
CLIMATE_MODES = [CLIMATE_MODE_AUTO, CLIMATE_MODE_HEAT_ONLY, CLIMATE_MODE_COOL_ONLY]

# Override types
OVERRIDE_BOOST = "boost"
OVERRIDE_ECO = "eco"
OVERRIDE_CUSTOM = "custom"
OVERRIDE_TYPES = [OVERRIDE_BOOST, OVERRIDE_ECO, OVERRIDE_CUSTOM]
# Devices switched off on the device itself (#637): no targets, the room is off. Only RoomMind sets it,
# so it is not one of OVERRIDE_TYPES (roommind/override/set)
OVERRIDE_OFF = "off"
# How long a target set on the room climate entity or a thermostat holds (per room)
OVERRIDE_DURATION_SCHEDULE = "schedule"
OVERRIDE_DURATION_MINUTES = "minutes"
OVERRIDE_DURATION_PERMANENT = "permanent"
OVERRIDE_DURATION_MODES = [OVERRIDE_DURATION_SCHEDULE, OVERRIDE_DURATION_MINUTES, OVERRIDE_DURATION_PERMANENT]
DEFAULT_OVERRIDE_DURATION_MINUTES = 120
MIN_OVERRIDE_DURATION_MINUTES = 5
MAX_OVERRIDE_DURATION_MINUTES = 1440
# Grace period after the override entity is switched on before the seeded
# override is evaluated; the caller's real targets normally arrive within it (#447).
OVERRIDE_TURN_ON_REFRESH_DELAY_S = 3.0
# "End" in presence_ends_override: the house must stay empty this long, a GPS flap does not end it
PRESENCE_OVERRIDE_END_DELAY_S = 600
# A hold "until the schedule changes" while the schedule cannot be read ends after this
# (h, same as the dashboard card's fallback without a schedule) instead of never
SCHEDULE_UNREADABLE_HOLD_HOURS = 6

# Room modes
MODE_IDLE = "idle"
MODE_HEATING = "heating"
MODE_COOLING = "cooling"

# Global control strategy (settings["control_mode"]). Missing value = MPC, which
# is what every install ran before the setting was read by the controller.
CONTROL_MODE_MPC = "mpc"
CONTROL_MODE_BANGBANG = "bangbang"
DEFAULT_CONTROL_MODE = CONTROL_MODE_MPC

# Schedule states
SCHEDULE_STATE_ON = "on"

# Defaults
DEFAULT_COMFORT_TEMP = 21.0
DEFAULT_ECO_TEMP = 17.0

# Split heat/cool defaults
DEFAULT_COMFORT_HEAT = 21.0
DEFAULT_COMFORT_COOL = 24.0
DEFAULT_ECO_HEAT = 17.0

# What set a room's targets, recorded with the history for the analytics chart; "" = schedule
TARGET_REASON_OVERRIDE = "override"
TARGET_REASON_VACATION = "vacation"
TARGET_REASON_AWAY = "away"
TARGET_REASON_AWAY_SCHEDULE = "away_schedule"
TARGET_REASON_VACANT = "vacant"

# Per room: how far the schedule target may move with the electricity price (0 = off)
MAX_PRICE_SHIFT_K = 2.0
DEFAULT_ECO_COOL = 27.0

# Minutes all occupancy sensors must report "off" before an empty room drops to eco (#180)
DEFAULT_OCCUPANCY_ECO_DELAY_MINUTES = 15
# Shorter delays flip the target on every motion-sensor edge and flood battery TRVs with setpoints
MIN_OCCUPANCY_ECO_DELAY_MINUTES = 5

# Air quality (#267). CO2: UBA rates < 1000 ppm harmless, 1000-2000 ppm ventilate more
DEFAULT_CO2_THRESHOLD = 1000
MIN_CO2_THRESHOLD = 800
MAX_CO2_THRESHOLD = 5000
# Good again below 80 % of the threshold (1000 -> 800 ppm); own hysteresis choice, not a UBA value
AIR_QUALITY_CLEAR_FACTOR = 0.8
VENTILATION_DOMAINS = ("fan", "switch", "input_boolean")
VENTILATION_MIN_RUN_MINUTES = 15

# Humidity limits per room in % RH (#518, #526): too humid from the upper limit on, fine again
# HUMIDITY_HYSTERESIS below it; the lower limit mirrors that. 40-60 % is the usual comfort band
DEFAULT_HUMIDITY_MAX = 60
DEFAULT_HUMIDITY_MIN = 40
MIN_HUMIDITY_MAX = 40
MAX_HUMIDITY_MAX = 90
MIN_HUMIDITY_MIN = 20
MAX_HUMIDITY_MIN = 60
HUMIDITY_HYSTERESIS = 5
# Upper minus lower limit: the two release points never cross, so both devices never run at once
HUMIDITY_LIMIT_GAP = 10
HUMIDITY_DEVICE_DOMAINS = ("humidifier", "switch", "input_boolean")
# Dehumidifiers/humidifiers: a run lasts at least 30 min and RoomMind's own off rests 15 min, so a
# compressor dehumidifier starts at most every 45 min instead of cycling on the 5 % hysteresis
HUMIDITY_DEVICE_MIN_RUN_MINUTES = 30
HUMIDITY_DEVICE_MIN_OFF_MINUTES = 15
# Ventilating for humidity: outdoor air this much drier (g/m³ absolute) to start, the smaller margin to go on
HUMIDITY_VENT_START_MARGIN = 2.0
HUMIDITY_VENT_KEEP_MARGIN = 1.0

# Air conditioner in dry while a room is too humid and needs neither heating nor cooling (#440).
# Dry cools too: it ends AC_DRY_STOP_MARGIN_K above the heat target (and never more than
# AC_DRY_MAX_BELOW_COOL_K below the cool target, so a wide eco band is not cooled through) and
# starts again from AC_DRY_START_MARGIN_K above it
AC_DRY_STOP_MARGIN_K = 0.5
AC_DRY_START_MARGIN_K = 1.0
AC_DRY_MAX_BELOW_COOL_K = 3.0
AC_DRY_MIN_RUN_MINUTES = 10
# Pause after dry reached its stop point: the air warms back to the walls within minutes
AC_DRY_MIN_OFF_MINUTES = 15
# No dry this long after the room heated: it would take back what the heating just brought
AC_DRY_AFTER_HEATING_MINUTES = 60
# The model learns again this long after dry: the air warms back to the walls meanwhile
AC_DRY_SETTLE_MINUTES = 30
# A unit that does not show dry this long after the switch does not take it
AC_DRY_REPORT_SECONDS = 300
# The room's own dehumidifier must be unreadable this long before an AC dries in its place (Wi-Fi dropouts)
AC_DRY_DEHUMIDIFIER_GONE_MINUTES = 10

# Room fan (#266): a ceiling or standing fan that runs while RoomMind heats and/or cools the room
ROOM_FAN_HEAT = "heat"
ROOM_FAN_COOL = "cool"
ROOM_FAN_BOTH = "both"
ROOM_FAN_MODES = (ROOM_FAN_HEAT, ROOM_FAN_COOL, ROOM_FAN_BOTH)
DEFAULT_ROOM_FAN_MODE = ROOM_FAN_BOTH
# No compressor behind it, only noise and relay wear: shorter than the humidity devices
ROOM_FAN_MIN_RUN_MINUTES = 10
ROOM_FAN_MIN_OFF_MINUTES = 5
# After a run the fan goes on this long (the radiator profile's decay time): it bridges the short
# pauses between AC runs and spreads the heat a radiator still gives off. Not after underfloor
# heating (the fan ran through the long run). In radiator rooms up to the cap while the learned
# afterglow lasts; past it the little heat left is not worth a draught in winter
ROOM_FAN_POST_RUN_MINUTES = 10
ROOM_FAN_POST_HEAT_MAX_MINUTES = 30

# Context identifier for RoomMind-initiated service calls.
# Automations can check: trigger.context.parent_id == "roommind"
ROOMMIND_CONTEXT_ID = "roommind"


def make_roommind_context() -> Context:
    """Create a HA Context tagged as originating from RoomMind."""
    return Context(parent_id=ROOMMIND_CONTEXT_ID)


# A device that never answers (a Shelly BLU TRV while its gateway reconnects, #567) must not
# hold up the cycle of every room, nor Home Assistant's startup on the first refresh
DEVICE_CALL_TIMEOUT_S = 30


async def async_device_call(hass: HomeAssistant, domain: str, service: str, data: dict[str, Any]) -> None:
    """Call a device service as RoomMind and wait for it, at most ``DEVICE_CALL_TIMEOUT_S``."""
    timeout = asyncio.timeout(DEVICE_CALL_TIMEOUT_S)
    try:
        async with timeout:
            await hass.services.async_call(domain, service, data, blocking=True, context=make_roommind_context())
    except TimeoutError:
        if not timeout.expired():
            raise
        raise TimeoutError(f"no answer from the device within {DEVICE_CALL_TIMEOUT_S} s") from None


class TargetTemps(NamedTuple):
    """Dual-target temperatures for heating and cooling."""

    heat: float | None = None  # None = don't heat / force off
    cool: float | None = None  # None = don't cool / force off


# Plausibility bounds for resolved room target temperatures (°C).
# Schedule blocks are free-form YAML, so a typo (110 instead of 11) would
# otherwise be heated against for hours (#395). Same range as the override
# climate entity in climate.py, which imports these.
MIN_TARGET_TEMP = 5.0
MAX_TARGET_TEMP = 35.0

# Smart control defaults
BANGBANG_HEAT_HYSTERESIS = 0.2  # °C below target → start heating (bang-bang fallback)
BANGBANG_COOL_HYSTERESIS = 0.2  # °C above target → start cooling (bang-bang fallback)
DEFAULT_OUTDOOR_COOLING_MIN = 16  # Hard block: NEVER cool if outdoor < this
DEFAULT_OUTDOOR_HEATING_MAX = 22  # Don't heat if outdoor > this
HEATING_BOOST_TARGET = 30  # Fallback TRV heating boost (used when entity max_temp unavailable)
AC_HEATING_BOOST_TARGET = 30  # Fallback AC heating boost (used when entity max_temp unavailable)
AC_COOLING_BOOST_TARGET = 16  # Fallback AC cooling boost (used when entity min_temp unavailable)
MIN_POWER_FRACTION = 0.15  # Minimum non-zero power fraction (prevents TRV dead zone)
DEFAULT_COMFORT_WEIGHT = 70  # Default comfort_weight slider value
APPROACH_RATE_MIN = 0.2  # Gentlest gap fraction closed per block, at comfort_weight=0 (full efficiency)
AC_BOOST_DELTA_MIN = 3.0  # Tightest AC setpoint cap (°C above/below target) at comfort_weight=0
AC_BOOST_DELTA_MAX = 50.0  # Comfort-end AC cap (°C); finite value above any real device range so the cap never binds (inf would break the linear slider interpolation)
PROPORTIONAL_DEADBAND_C = 0.5  # Minimum proportional setpoint change (°C) to resend, in the gentle regime
PROPORTIONAL_DEADBAND_NEAR_TARGET_C = 0.2  # Finer proportional deadband (°C) within 1°C of target
PROPORTIONAL_SETPOINT_DWELL_SECONDS = 300  # Minimum time a proportional setpoint stays on the device before a recomputed one replaces it (one MPC block, #317)
PROPORTIONAL_SETPOINT_REPORT_SECONDS = (
    60  # A device still showing another setpoint this long after a send dropped it; sent again once within the dwell
)
PROPORTIONAL_SETPOINT_REPORT_TOLERANCE = (
    0.5  # K a shown setpoint may differ from the sent one (device rounding) before it counts as dropped
)
# A device RoomMind switched off that shows "off" but still reports a run lost the command
# (Zigbee TRV heating for hours behind an optimistic "off"); sent again only to devices seen to drop a run's
# hvac_action after an off, so integrations whose hvac_action ignores the mode get nothing extra
OFF_CONFIRM_SECONDS = 300  # Time a device may keep reporting the run after the off before it is sent again
OFF_RESEND_INTERVAL_SECONDS = 600  # Minimum time between two sends of the same lost off
OFF_RESEND_MAX = 3  # Sends per off before RoomMind gives up and leaves a warning
# A climate command that failed goes out again after this wait, doubled with each further failure up to the
# maximum, and is then retried at that pace (#626: a refused off sent every cycle kept a radio over its duty cycle)
COMMAND_BACKOFF_FIRST_SECONDS = 60
COMMAND_BACKOFF_MAX_SECONDS = 1800
# Another command of a service that keeps failing (a setpoint drifting while the radio is down) waits as well,
# at most this long, so a value the device refuses does not hold up the next one for long (#628, #624)
COMMAND_BACKOFF_SERVICE_MAX_SECONDS = 120
BOOST_CAP_FALLBACK_STEP = 0.5  # Distance kept below a device's max_temp for proportional heating setpoints when it reports no target_temp_step (#396)
# Direct valve control (#413): TRVs whose valve opening RoomMind sets through number entities
VALVE_DWELL_SECONDS = 600  # Minimum time a valve position stays before a small correction moves the motor again
VALVE_DEADBAND_PCT = 5  # Smaller position changes are not sent
# A TRV with a single valve position entity takes the valve back some time after a write (Bosch
# BTH-RA: 15 min), so a held position is sent again before that (#537)
VALVE_SINGLE_RESEND_SECONDS = 600
# A held position the entities do not show goes out again after the dwell, then ever more rarely
# up to this: Zigbee2MQTT reports a write as done when it is published, not when it reached the TRV (#640)
VALVE_RESEND_MAX_SECONDS = 1800
# A release of a valve RoomMind no longer controls (room deleted, entities removed) goes out again at most this
# often: a degree that never shows written values would otherwise get it every 30 min for good
VALVE_RELEASE_UNCONFIGURED_RESENDS = 3
VALVE_OVERSHOOT_STOP_K = 0.5  # A modulating valve closes this far above the target whatever the model says
VALVE_PROPORTIONAL_BAND_K = 1.0  # A modulating valve opens 100 % further per this many K below the target
# AC sensor offset (device reading - room sensor while the compressor runs), see HeadOffsetTracker
HEAD_OFFSET_SETTLE_S = 240  # Running time before readings count: the offset builds up with the airflow after a start
HEAD_OFFSET_ALPHA = 0.05  # EMA weight per reading (one per 30 s cycle: ~10 min of running to follow a change)
HEAD_OFFSET_MIN_SAMPLES = 10  # Readings before the offset is applied to setpoints
HEAD_OFFSET_MAX_K = 4.0  # Larger differences are a misplaced or broken sensor, not a bias to correct
HEAD_OFFSET_GRID_K = 0.5  # Applied offsets are multiples of this; below a quarter of a degree nothing changes
HEAD_OFFSET_HYSTERESIS_K = 0.375  # The applied offset moves only once the learned one is this far from it
# One climate device for several rooms (#276), see SharedDeviceArbiter
SHARED_BALANCE_HYSTERESIS_K = 0.3  # Between starting and stopping while one room is too cold and another too warm
SHARED_LEAD_HYSTERESIS_K = 0.3  # Another room takes the lead only once it is this much further from its target
SHARED_SETBACK_TOLERANCE_K = 1.0  # A room on its eco target may get this much past comfort for the others
SHARED_MIN_RUN_S = 600  # As the rooms' own runs of fast systems (two plan blocks)
SHARED_MAX_EXCESS_K = 1.0  # A room getting this much further past its limit ends the min run
SHARED_MAX_EXCESS_COOL_K = 2.0  # ... while cooling: 1 K is gone in 4 min, too short a run for a compressor
SHARED_MIN_OFF_S = 300  # Pause between two runs of the device
SHARED_CHANGEOVER_S = 900  # Pause between heating and cooling
SHARED_START_MARGIN_K = 1.0  # A run's setpoint starts this far past the thermostat's own reading
SHARED_START_STEP_K = 0.5  # ... and moves on by this while the thermostat does not start
SHARED_START_WAIT_S = 150  # Time the thermostat gets to start before the next step
SHARED_START_MAX_MARGIN_K = 3.0

# Dampers in the ducts of a shared device (managers/damper_manager.py). Positions are 0, 50 or
# 100 %: more steps only cost moves (battery vents), and Flair vents have no others
DAMPER_TOLERANCE = 0.15
DAMPER_KEEP_OPEN_K = 1.0  # An open room closes only this far past its target: fewer moves, hardly warmer
DAMPER_SHUT = 0.25  # Below this opening a room is cut off: it neither gets the device's heat nor asks for it
DAMPER_CONFIRM_S = 60  # Time to report the new position, doubled per repeat up to the max
DAMPER_RETRY_MAX_S = 1800
DAMPER_MIN_DWELL_S = 300  # A damper that just moved closes no earlier than this
DAMPER_START_WAIT_S = 180  # Then the device runs without the last confirmation if enough others are open
DAMPER_CLOSE_GRACE_S = DAMPER_MIN_DWELL_S + DAMPER_START_WAIT_S  # A damper still open after this counts as open
DAMPER_BLIND_S = 1800  # Then one open or unreadable duct is enough: a cold house is worse than a hot furnace

# The fan of a shared device evens out its rooms (#276): opt-in, a furnace blower draws 300-500 W
CIRCULATE_GAIN_START_K = 1.0  # The mixed air must be this much better for a room than its own
CIRCULATE_GAIN_STOP_K = 0.5
CIRCULATE_NEAR_TARGET_K = 0.5  # Only a room closer to its limit than this needs help
CIRCULATE_MIN_RUN_S = 600
CIRCULATE_MAX_RUN_S = 3600  # Mostly the rooms are even before
CIRCULATE_REST_S = 900
CIRCULATE_AFTER_RUN_S = 900  # After heating or cooling: ducts and a wet coil settle first
CIRCULATE_QUIET_HOURS = (21, 7)  # Not next to a room on its eco target
CIRCULATE_CONFIRM_S = 180  # Thermostats in the cloud show a new fan mode minutes later
CIRCULATE_REFUSED_S = 21600  # A fan that refused in this hvac mode (Nest while off) is asked again after this
# Comfort-weighted cost (°C² equivalent) of starting a run, for slow heating systems (UFH) only.
# Fast systems get a start hysteresis in the controller; UFH keeps the optimizer's decisions
# and toggled heat/idle every 30 s cycle at the target without it (#429).
SLOW_SYSTEM_START_PENALTY = 1.0

# Update interval in seconds
UPDATE_INTERVAL = 30

# Sensor dropout: keep using cached temperature for this many seconds
# before falling back to idle (~10 coordinator cycles at 30s).
MAX_SENSOR_STALENESS = 300

# Coordinator throttle intervals (in cycles of UPDATE_INTERVAL)
HISTORY_WRITE_CYCLES = 6  # ~3 min at 30s cycle
THERMAL_SAVE_CYCLES = 30  # ~15 min
HISTORY_ROTATE_CYCLES = 360  # ~3 hours

# EKF update: accumulate observations before updating (better signal-to-noise)
EKF_UPDATE_MIN_DT = 3.0  # minutes — matches HISTORY_WRITE_CYCLES

# Outdoor sensor watchdog: notify when no valid outdoor temperature for this
# many coordinator cycles (60 × 30 s = 30 min).
OUTDOOR_UNAVAILABLE_NOTIFY_CYCLES = 60
OUTDOOR_UNAVAILABLE_NOTIFICATION_ID = "roommind_outdoor_unavailable"

# Prediction clamping: max °C change in one prediction step (prevents unrealistic jumps)
MAX_PREDICTION_DELTA = 3.0

# Valve protection (anti-seize): periodic cycling of idle TRV valves
VALVE_PROTECTION_CHECK_CYCLES = 120  # ~1 hour — how often to scan for stale valves
VALVE_PROTECTION_CYCLE_DURATION = 15  # seconds — minimum before closing (actual ≥ UPDATE_INTERVAL)
DEFAULT_VALVE_PROTECTION_INTERVAL = 7  # days — default idle threshold before cycling

# Mold risk detection & prevention
MOLD_RISK_OK = "ok"
MOLD_RISK_WARNING = "warning"
MOLD_RISK_CRITICAL = "critical"
MOLD_SURFACE_RH_WARNING = 70.0  # estimated surface RH % — warning threshold
MOLD_SURFACE_RH_CRITICAL = 80.0  # estimated surface RH % — critical threshold
DEFAULT_MOLD_HUMIDITY_THRESHOLD = 70.0  # room air RH % — notification trigger
DEFAULT_MOLD_SUSTAINED_MINUTES = 30  # minutes risk must persist before notification
DEFAULT_MOLD_COOLDOWN_MINUTES = 60  # minimum minutes between two notifications per room
MOLD_NOTIFY_REMIND_HOURS = 24  # a lasting risk is reported again after this (or the cooldown if longer)
MOLD_NOTIFY_CLEAR_HOURS = 12  # a risk counts as over (next one notifies anew) after this long clear
MOLD_PREVENTION_DELTAS = {"light": 1.0, "medium": 2.0, "strong": 3.0}
MOLD_HYSTERESIS = 5.0  # surface RH must drop this much below warning to clear
# ...and stay there this long: the estimate follows the air, which a heater warms in minutes
MOLD_PREVENTION_RELEASE_MINUTES = 30
DEFAULT_MOLD_F_RSI = 0.80  # DIN 4108-2 temperature factor; realistic for standard existing buildings

# Device batteries (#229): read from the device's battery entities, no options
BATTERY_LOW_PCT = 15  # low at or below
BATTERY_EMPTY_PCT = 5  # empty at or below
BATTERY_RECOVERED_PCT = 25  # a low battery counts as fine again from here (readings jitter around 15)
# Unavailable this long counts as empty for a device with a battery: Z2M/ZHA mark a quiet battery
# device unavailable only after hours anyway, shorter gaps are reconnects and restarts
BATTERY_UNAVAILABLE_MINUTES = 60
BATTERY_NOTIFY_COOLDOWN_MINUTES = 60  # between two messages for one device (low, then empty)
BATTERY_NOTIFY_REMIND_LOW_HOURS = 168  # a low battery lasts weeks, a daily push would only annoy
BATTERY_NOTIFY_REMIND_EMPTY_HOURS = 24  # an empty one no longer takes commands

# Heating system profiles — residual heat modeling per system type
# tau_minutes: exponential decay time constant of residual heat after heating stops
# initial_fraction: fraction of beta_h at t=0 (fully charged thermal mass)
# tau_charge_minutes: time constant for thermal mass to charge (how long heating must run)
# min_run_minutes: minimum heating run time for the MPC optimizer
HEATING_SYSTEM_PROFILES: dict[str, dict[str, float]] = {
    "radiator": {
        "tau_minutes": 10.0,
        "initial_fraction": 0.3,
        "tau_charge_minutes": 15.0,
        "min_run_minutes": 10.0,
    },
    "underfloor": {
        "tau_minutes": 90.0,
        "initial_fraction": 0.85,
        "tau_charge_minutes": 60.0,
        "min_run_minutes": 30.0,
    },
}
RESIDUAL_HEAT_CUTOFF = 0.02  # below this q_residual is treated as zero
# Only radiator rooms learn their residual heat and stop a run early on it; underfloor
# keeps its own pre-heat synthesis (mpc_optimizer) with the fixed profile.
HEATING_SYSTEM_RADIATOR = "radiator"

# Learned residual heat: after each heating run the room is watched for
# RESIDUAL_LEARN_WINDOW_MINUTES; the rise beyond the model's idle drift, divided by
# the rise the profile predicts, is one sample of the room's residual scale
# (multiplier on the profile's initial_fraction). A run that restarts earlier still
# counts after RESIDUAL_LEARN_MIN_MINUTES. The window is longer than a radiator's
# profile tau on purpose: the scale then matches the total stored heat, which is
# what decides the overshoot, even when the real radiator cools slower than tau.
# The cap is far above the profile's own scale: real rooms (a 7-day HA history, short
# runs on TRVs with boosted setpoints) released 8-25x the profile's heat after a stop,
# mostly because the heating rate learned during a short run trails the radiator.
RESIDUAL_LEARN_WINDOW_MINUTES = 60.0
# Largest sensor reporting step the plan bridges after a radiator stop (AfterglowReading)
AFTERGLOW_READING_MAX_STEP_K = 0.5
RESIDUAL_LEARN_MIN_MINUTES = 15.0
RESIDUAL_LEARN_MIN_EXPECTED_K = 0.03  # profile-predicted rise below this carries no signal
RESIDUAL_SCALE_MIN = 0.0
RESIDUAL_SCALE_MAX = 15.0
RESIDUAL_SCALE_EMA_ALPHA = 0.2
# The profile (scale 1) counts as this many earlier samples: a sample moves the scale by
# 1 / (weight + n + 1) until that reaches the EMA alpha, so one run disturbed by something
# the model does not know cannot set the scale on its own (one sample reached the cap of
# 15 in a real room).
RESIDUAL_SCALE_PRIOR_WEIGHT = 2.0

# Learned decay time of a radiator room's afterglow. The profile's 10 min is a guess; in
# real rooms the sensor kept rising for 40-60 min after a stop (radiator and room air
# release the heat slowly), while a valve that shuts hard showed a short bump. After each
# full observation window the measured rise is fitted against these decay times (same
# total heat), and the best one is one sample. Weighed like the scale (prior: the profile).
RESIDUAL_TAU_GRID = (5.0, 7.5, 10.0, 15.0, 20.0, 25.0, 30.0, 40.0, 50.0, 60.0)
RESIDUAL_TAU_MIN = 5.0
RESIDUAL_TAU_MAX = 60.0
RESIDUAL_TAU_MIN_RISE_K = 0.3  # the shape of a smaller rise is lost in the sensor's 0.1-0.2 K steps
# Radiator decisions look this many decay times past the min run, so the overshoot a
# stored-heat afterglow causes 30-60 min after a stop is inside what the plan weighs.
# At the profile's 10 min this gives the base lookahead (6 blocks).
RADIATOR_LOOKAHEAD_TAUS = 2.0
# A radiator room whose learned afterglow of one regular min run lifts the room more than
# this runs for a single block instead: the stored heat of a 10-min run overshot heavy
# radiators by ~0.5 K even at the lowest power (the TRV opens fully once its head sits below
# a boosted setpoint), so holding the target needs a smaller quantum.
RADIATOR_SHORT_RUN_AFTERGLOW_K = 0.5

# AC rebound: while an AC cools, the air drops below the building mass; after it
# stops the air relaxes back within minutes. Charge relaxes towards the cooling
# power fraction while cooling and decays with this time constant otherwise.
AC_REBOUND_TAU_MINUTES = 10.0
AC_REBOUND_CUTOFF = 0.01  # below this the rebound charge is treated as zero

# Blind/cover control
COVER_SOLAR_MIN: float = 0.15
DEFAULT_COVERS_OUTDOOR_MIN_TEMP: float = 10.0  # °C outdoor below which the sun is not shaded (None = this)
COVER_HYSTERESIS: float = 1.0
COVER_MIN_HOLD_SECONDS: int = 900
COVER_POS_SCALE: float = 50.0
COVER_MAX_EFFECTIVENESS: float = 0.85
COVER_USER_CONFLICT_THRESHOLD: int = 15
COVER_USER_OVERRIDE_MINUTES: int = 60
COVER_TRANSITION_SETTLE_S: int = 90  # seconds after commanding before override detection activates
COVER_DEFAULT_BETA_S: float = 3.0  # °C/h per unit q_solar (default for rooms without learned data)
COVER_LINEAR_LOOKAHEAD_H: float = 1.0  # linear fallback: 1h (no heat-loss correction → keep short)
COVER_COOLING_LOOKAHEAD_H: float = 3.0  # rooms that cool: solar input the learned model counts (unit removes it all)
COVER_COOLING_LINEAR_H: float = 2.0  # same with the default gain (~2x a learned one) while the model is not confident
COVER_DIRECT_SUN_ANGLE_DEG: float = 60.0  # sun within this angle of the facade normal counts fully
COVER_PREDICTION_DT_MINUTES: float = 5.0  # time step for RC trajectory simulation
COVER_MAX_PREDICTION_STD: float = 0.5  # max idle+solar prediction_std to activate RC tier
COVER_CONFIDENCE_REFERENCE_SOLAR: float = 0.5  # reference q_solar for confidence check
COVER_MIN_IDLE_FOR_LEARNED: int = 30  # Min idle observations before trusting EKF's beta_s
COVER_POS_DEADBAND: int = 20  # min position change (%) to trigger motor movement
COVER_REOPEN_STEP: int = 40  # min partial reopening (%) within a shading episode
COVER_REOPEN_HOLD_SECONDS: int = 3600  # min time since the last move before a partial reopening
COVER_REOPEN_SNAP_PCT: int = 5  # a reopening ending this close to open (or the baseline) goes all the way
COVER_DAILY_LOOKAHEAD_H: float = 8.0  # hours ahead to search for daily solar peak (Tier 2)
COVER_SMOOTHING_MINUTES: float = 30.0  # EMA time constant for room temp and shading excess (AC cycles)

# Per-room sun sensor (#303), see managers/solar_sensor_manager.py
SOLAR_SENSOR_LEARN_MIN_Q: float = 0.1  # the model must expect at least this much sun (GHI/1000) to learn the ratio
SOLAR_SENSOR_USE_MIN_Q: float = 0.02  # below it (dawn, dusk) a reading is lamp light as much as sun
SOLAR_SENSOR_CALIBRATION_SUN_H: float = 0.3  # model sun (h at 1000 W/m²) to fix the scale: a clear winter day
SOLAR_SENSOR_OPEN_SHADING: float = 0.9  # shading factor from which the covers count as open (~88 % position)
SOLAR_SENSOR_SHADED: float = 0.75  # shading factor up to which a sample tells where the sensor sits
SOLAR_SENSOR_POSITION_MIN_SUN_H: float = 1.0  # shaded model sun before the sensor position is decided
SOLAR_SENSOR_STALE_S: float = 3600.0  # no report for this long in daylight: the sensor hangs
SOLAR_SENSOR_PROFILE_BINS: int = 24  # profile per 15° of sun azimuth
SOLAR_SENSOR_PROFILE_TAU_H: float = 3.0  # sample hours a profile bin averages over
SOLAR_SENSOR_RATIO_MAX: float = 4.0  # measured/model ratio clamp (a facade gets more than GHI at low sun)
SOLAR_SENSOR_DEVIATION_TAU_MIN: float = 20.0  # smoothing of the current deviation from the profile
SOLAR_SENSOR_DEVIATION_FADE_H: float = 2.0  # forecasts fade the current deviation back to the profile
COVER_SMOOTHING_RISE_MINUTES: float = 10.0  # faster EMA while the shading excess climbs

# Heat source selection: weekly schedule and independent manual override.
# "auto" is a real override mode: it temporarily bypasses a forced schedule block.
HEAT_SOURCE_MODE_AUTO = "auto"
HEAT_SOURCE_MODE_AC = "ac"
HEAT_SOURCE_MODE_RADIATORS = "radiators"
HEAT_SOURCE_MODES = [HEAT_SOURCE_MODE_AUTO, HEAT_SOURCE_MODE_AC, HEAT_SOURCE_MODE_RADIATORS]
HEAT_SOURCE_ORIGIN_OVERRIDE = "override"
HEAT_SOURCE_ORIGIN_SCHEDULE = "schedule"
HEAT_SOURCE_ORIGIN_DEFAULT = "default"

# Heat source orchestration — smart routing for rooms with multiple heating device types
DEFAULT_HEAT_SOURCE_PRIMARY_DELTA = 1.5  # °C gap to engage primary (boiler/radiator)
DEFAULT_HEAT_SOURCE_OUTDOOR_THRESHOLD = 5.0  # °C outdoor: above = prefer AC, below = prefer boiler
DEFAULT_HEAT_SOURCE_AC_MIN_OUTDOOR = -15.0  # °C hard-disable AC heating below this
HEAT_SOURCE_HYSTERESIS = 0.3  # °C hysteresis band to prevent oscillation
HEAT_SOURCE_LARGE_GAP_MULTIPLIER = 2.0  # activate both sources when gap > primary_delta * this
HEAT_SOURCE_SECONDARY_POWER_SCALE = 0.7  # throttle secondary when both active (prevent overshoot)

# Compressor group defaults
DEFAULT_COMPRESSOR_MIN_RUN_MINUTES = 15
DEFAULT_COMPRESSOR_MIN_OFF_MINUTES = 5
# "All in the same mode" (#533): a switch waits for the units still in the other mode to go off,
# at most this long (a unit still in its min run longer): a unit RoomMind may not touch must not block it for good.
UNIFORM_SWITCH_MAX_WAIT_S = 300
# Devices without usable state (IR blasters) get an unchanged command once more after this long.
# Long enough that it is not audible as a beep pattern (#416), short enough to heal a lost frame,
# a change on the remote or a restarted device within one comfortable stretch.
COMMAND_CACHE_REASSERT_SECONDS = 1800
# Setpoint changed on the device itself (#259): after RoomMind switches a device's mode, the device may
# restore a setpoint it stored for that mode. A setpoint change reported up to DEVICE_SETPOINT_MODE_REPORT_SECONDS
# after the device showed the new mode, within DEVICE_SETPOINT_SETTLE_SECONDS of the switch (cloud integrations
# report minutes later), is that restore.
DEVICE_SETPOINT_SETTLE_SECONDS = 300
DEVICE_SETPOINT_MODE_REPORT_SECONDS = 60
# A setpoint RoomMind sent this recently is its own echo when the device reports it late (sleepy TRVs).
DEVICE_SETPOINT_ECHO_SECONDS = 900
# A value between the device's last one and a setpoint RoomMind sent this recently is the device holding the
# send short of its own limit (#620, #617), not a turn: integrations read back at once or with their next poll.
DEVICE_SETPOINT_CLAMP_SECONDS = 180
# A device reading older than this (room resting, processing skipped) says nothing about a change since.
DEVICE_SETPOINT_GAP_SECONDS = 300
# A setback the device reports this long after the send was taken or refused; integrations that clamp
# show the sent value first, cloud integrations report late (#619; same window as #620).
SETBACK_CONFIRM_SECONDS = 180
# A setback send without any device report since is sent again after this long.
SETBACK_PROBE_RESEND_SECONDS = 600
# A resolved target that moved by more than this since the last active command is a deliberate change (°C)
COMPRESSOR_HOLD_RETARGET_TOLERANCE = 0.05
# Compressor hold: a heating unit keeps its boost until the room is this far above the heating target
# (and at least at the cooling target), the cooling side mirrored. With single-point targets (heat == cool)
# the margin keeps "target reached" from ending the hold; 0.5 K is a typical sensor/setpoint resolution.
HOLD_OVERSHOOT_MARGIN = 0.5
COMPRESSOR_STATE_SETTLE_SECONDS = (
    120  # An "off" reading this soon after our own start is state lag, not a manual switch-off
)

# Compressor group master device — conflict resolution strategies
CONFLICT_RESOLUTION_HEATING_PRIORITY = "heating_priority"
CONFLICT_RESOLUTION_COOLING_PRIORITY = "cooling_priority"
CONFLICT_RESOLUTION_MAJORITY = "majority"
CONFLICT_RESOLUTION_OUTDOOR_TEMP = "outdoor_temp"
CONFLICT_RESOLUTIONS = [
    CONFLICT_RESOLUTION_HEATING_PRIORITY,
    CONFLICT_RESOLUTION_COOLING_PRIORITY,
    CONFLICT_RESOLUTION_MAJORITY,
    CONFLICT_RESOLUTION_OUTDOOR_TEMP,
]
DEFAULT_CONFLICT_RESOLUTION = CONFLICT_RESOLUTION_HEATING_PRIORITY
# Master device of a group: a climate entity gets a mode (and optional setpoints), a switch is turned on/off
MASTER_ENTITY_DOMAINS = ("climate", "switch", "input_boolean")
# How a climate master is switched off: hvac_mode off, or only its off temperature in its heat mode
MASTER_OFF_MODE_OFF = "off"
MASTER_OFF_MODE_TEMPERATURE = "temperature"
MASTER_OFF_MODES = [MASTER_OFF_MODE_OFF, MASTER_OFF_MODE_TEMPERATURE]
# Heating setpoint of a climate master: its fixed on temperature, or what the rooms need (#642)
MASTER_SETPOINT_FIXED = "fixed"
MASTER_SETPOINT_ROOMS = "rooms"
# Gap between setpoint and reading at which a modulating room thermostat calls for full power
MASTER_FULL_GAP_K = 3.0
MASTER_GAP_GAIN = 4.0  # Gap per kelvin the leading room lacks, up to the full one
MASTER_SETPOINT_GRID_K = 0.5
MASTER_SETPOINT_HYSTERESIS_K = 0.6  # A tenth in the room is almost half a degree here
MASTER_SETPOINT_SOURCES = [MASTER_SETPOINT_FIXED, MASTER_SETPOINT_ROOMS]
# Start delay and run-on of a master device, in seconds
MAX_MASTER_DELAY_S = 3600
# Setpoints sent to a climate master (its own unit, e.g. a boiler's flow temperature)
MIN_MASTER_TEMPERATURE = 5.0
MAX_MASTER_TEMPERATURE = 90.0
# Setpoints closer than this count as already set
MASTER_TEMPERATURE_TOLERANCE = 0.05
# Master options at these values are not stored: groups without them stay readable for older releases
MASTER_OPTION_DEFAULTS: dict[str, object] = {
    "min_rooms": 1,
    "start_delay_seconds": 0,
    "run_on_seconds": 0,
    "setpoint_source": MASTER_SETPOINT_FIXED,
    "on_temperature": None,
    "off_temperature": None,
    "off_mode": MASTER_OFF_MODE_OFF,
}


# Far-future sentinel: vacation active indefinitely (year 2999)
VACATION_SENTINEL_UNTIL = 32503680000.0


def has_override(room: dict) -> bool:
    """Return True when the room holds an override, running or expired."""
    return (
        room.get("override_heat") is not None
        or room.get("override_cool") is not None
        or room.get("override_type") == OVERRIDE_OFF
    )


def is_override_off(room: dict) -> bool:
    """Return True for an override that holds the room off (switched off on a device, #637)."""
    return room.get("override_type") == OVERRIDE_OFF


def is_override_active(room: dict) -> bool:
    """Return True when a manual override is currently active."""
    if not has_override(room):
        return False
    override_until = room.get("override_until")
    return override_until is None or time.time() < override_until


def is_heat_source_override_active(room: dict, now: float | None = None) -> bool:
    """Return True when an independent heat-source override is active."""
    if room.get("heat_source_override") not in HEAT_SOURCE_MODES:
        return False
    override_until = room.get("heat_source_override_until")
    return override_until is None or (time.time() if now is None else now) < override_until


PRESENCE_OVERRIDE_KEEP = "keep"
PRESENCE_OVERRIDE_PAUSE = "pause"
PRESENCE_OVERRIDE_END = "end"


def presence_override_mode(settings: dict) -> str:
    """What an override does when everyone leaves: keep (default), pause or end.

    ``presence_clears_override`` (pause) stays as it was stored before, ``presence_ends_override``
    only adds "end" and wins when both are set.
    """
    if settings.get("presence_ends_override", False):
        return PRESENCE_OVERRIDE_END
    if settings.get("presence_clears_override", False):
        return PRESENCE_OVERRIDE_PAUSE
    return PRESENCE_OVERRIDE_KEEP


def is_override_suppressed(room: dict, settings: dict, presence_away: bool) -> bool:
    """Return True when an active override should be ignored due to presence."""
    if not presence_away:
        return False
    if room.get("ignore_presence", False):
        return False
    return presence_override_mode(settings) == PRESENCE_OVERRIDE_PAUSE


def build_override_live(room: dict, suppressed: bool = False) -> dict:
    """Build override fields for live data from a room config dict.

    When *suppressed* is True the override is held in the store but currently
    has no effect (e.g. presence-away with presence_clears_override enabled).
    Live data still reports the underlying intent so the UI can render a
    "paused" indicator.
    """
    active = is_override_active(room)
    return {
        "override_active": active,
        "override_type": room.get("override_type") if active else None,
        "override_heat": room.get("override_heat") if active else None,
        "override_cool": room.get("override_cool") if active else None,
        "override_until": room.get("override_until") if active else None,
        "override_suppressed": active and suppressed,
    }
