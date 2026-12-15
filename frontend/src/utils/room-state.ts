/**
 * Shared utilities for reading and formatting RoomMind room state.
 */
import type {
  BatteryIssue,
  HassDeviceRegistryEntry,
  HassEntity,
  HassEntityRegistryEntry,
  OverrideType,
  RoomConfig,
  RoomLiveData,
  RoomMode,
  PresenceAwayAction,
} from "../types";
import { localize, type TranslationKey } from "./localize";
import type { EffectiveOverride } from "./override";
import { formatMinutes, formatNumber, formatRemaining } from "./format";
import { VACATION_SENTINEL } from "./constants";
import { serverNow } from "./server-clock";
import { sameDayInZone } from "./analytics-time";
import { formatTimeOfDay, type TimeLocale } from "./time-format";

/**
 * Resolve the effective area_id for an entity.
 * Entities may have area_id set directly, or inherit it from their device.
 */
function getEntityAreaId(
  entity: HassEntityRegistryEntry,
  devices: Record<string, HassDeviceRegistryEntry> | undefined,
): string | null {
  if (entity.area_id) return entity.area_id;
  if (entity.device_id && devices) {
    const device = devices[entity.device_id];
    if (device?.area_id) return device.area_id;
  }
  return null;
}

/**
 * Get all entities belonging to a specific area (including device-inherited area).
 */
export function getEntitiesForArea(
  areaId: string,
  entities: Record<string, HassEntityRegistryEntry> | undefined,
  devices: Record<string, HassDeviceRegistryEntry> | undefined,
): HassEntityRegistryEntry[] {
  if (!entities) return [];
  return Object.values(entities).filter((e) => getEntityAreaId(e, devices) === areaId);
}

/**
 * Return the CSS class name corresponding to a room mode.
 */
export function getModeClass(mode: RoomMode | undefined): string {
  switch (mode) {
    case "heating":
      return "mode-heating";
    case "cooling":
      return "mode-cooling";
    case "idle":
      return "mode-idle";
    default:
      return "mode-other";
  }
}

const modeKeys: Record<RoomMode, TranslationKey> = {
  heating: "mode.heating",
  cooling: "mode.cooling",
  idle: "mode.idle",
};

/**
 * Format a room mode for display (localized).
 */
export function formatMode(mode: RoomMode, language: string): string {
  return localize(modeKeys[mode], language);
}

/** Whole minutes until a Unix timestamp, floored at 1 so a badge never reads "0 min". */
export function minutesLeft(until: number | null): number {
  if (until == null) return 1;
  return Math.max(1, Math.ceil((until * 1000 - serverNow()) / 60000));
}

/* ---------- Room kind, state and hints (dashboard card, later the room hero) ---------- */

/**
 * What a room is from the dashboard's point of view:
 * - `controlled`: devices configured, live data present
 * - `waiting`: devices configured, no live data yet
 * - `outdoor`: outdoor area (measurement only)
 * - `sensor`: no devices, but a sensor delivers temperature or humidity
 * - `unconfigured`: climate devices in the area, not set up
 * - `empty`: no climate devices in the area
 */
export type RoomKind = "controlled" | "waiting" | "outdoor" | "sensor" | "unconfigured" | "empty";

export function hasDevices(config: RoomConfig | null | undefined): boolean {
  return (
    (config?.devices?.length ?? 0) > 0 ||
    (config?.thermostats?.length ?? 0) > 0 ||
    (config?.acs?.length ?? 0) > 0 ||
    !!config?.humidifier_entity ||
    !!config?.dehumidifier_entity
  );
}

export function roomKind(config: RoomConfig | null, climateEntityCount: number): RoomKind {
  const live = config?.live;
  const hasReadings = !!live && (live.current_temp !== null || live.current_humidity !== null);
  if (config?.is_outdoor)
    return hasReadings ? "outdoor" : climateEntityCount > 0 ? "unconfigured" : "empty";
  if (config && hasDevices(config)) return live ? "controlled" : "waiting";
  if (hasReadings) return "sensor";
  return climateEntityCount > 0 ? "unconfigured" : "empty";
}

/** RoomMind controls the room: global switch and the room's own switch are on. */
export function isRoomControlled(
  config: RoomConfig | null,
  climateControlActive: boolean,
): boolean {
  return climateControlActive && config?.climate_control_enabled !== false;
}

/** MPC badge state; only for Full Control rooms with MPC selected (Managed never runs MPC). */
export function mpcStatus(
  config: RoomConfig | null,
  controlMode: "mpc" | "bangbang",
): "active" | "learning" | null {
  if (controlMode !== "mpc" || !config?.temperature_sensor || !config.live) return null;
  return config.live.mpc_active ? "active" : "learning";
}

export interface RoomStateInfo {
  key: TranslationKey;
  icon: string;
  tone: "heat" | "cool" | "idle" | "off" | "paused";
  /** Output in percent when partial (0 < p < 100), else null. */
  power: number | null;
}

/** Header state of a controlled room: heats/cools (with output), paused (window), off, standby. */
export function roomStateInfo(config: RoomConfig, climateControlActive: boolean): RoomStateInfo {
  const live = config.live;
  if (!isRoomControlled(config, climateControlActive)) {
    return { key: "card.state.off", icon: "mdi:power-off", tone: "off", power: null };
  }
  if (live?.window_open) {
    return {
      key: "card.state.paused",
      icon: "mdi:pause-circle-outline",
      tone: "paused",
      power: null,
    };
  }
  const p = live?.heating_power ?? 0;
  const power = p > 0 && p < 100 ? Math.round(p) : null;
  if (live?.mode === "heating")
    return { key: "card.state.heating", icon: "mdi:fire", tone: "heat", power };
  if (live?.mode === "cooling") {
    return { key: "card.state.cooling", icon: "mdi:snowflake", tone: "cool", power };
  }
  return { key: "mode.idle", icon: "mdi:circle-small", tone: "idle", power: null };
}

export type RoomHintId =
  | "mold_risk"
  | "air_quality"
  | "humidity"
  | "window_open"
  | "not_controlled"
  | "override"
  | "outdoor_pause"
  | "compressor"
  | "uniform_mode"
  | "setback"
  | "presence_away"
  | "room_vacant"
  | "mold_prevention"
  | "price_shift"
  | "preheat"
  | "learning_paused"
  | "mpc_learning"
  | "room_fan"
  | "battery";

export interface RoomHint {
  id: RoomHintId;
  icon: string;
  severity: "info" | "warn" | "error";
  key: TranslationKey;
  params?: Record<string, string | number>;
}

export interface RoomHintContext {
  climateControlActive: boolean;
  controlMode: "mpc" | "bangbang";
  language: string;
  /** `hass.locale.time_format` (see utils/time-format.ts). */
  timeFormat: string | undefined;
  /** Zone to show times in (`displayTimeZone`), undefined = the browser's. */
  timeZone?: string;
  /** °C delta in the display unit (°F installs). */
  displayDelta: (celsiusDelta: number) => number;
  /** °C as display text without unit (°F installs). */
  formatTemp: (celsius: number) => string;
  unit: string;
  now?: number;
}

const OVERRIDE_TYPE_KEYS: Record<OverrideType, TranslationKey> = {
  boost: "override.comfort",
  eco: "override.eco",
  custom: "override.custom",
  off: "override.off",
};

/** "18:00", or "Fr 18:00" when the time is not today. */
export function formatClock(unixS: number, locale: TimeLocale, now = Date.now()): string {
  const sameDay = sameDayInZone(now, unixS * 1000, locale.time_zone);
  return formatTimeOfDay(unixS * 1000, locale, sameDay ? {} : { weekday: "short" });
}

/**
 * Everything worth a hint for a room, most important first: mold risk, air quality, humidity,
 * device battery, window open, not controlled, override (with end), outdoor limit, compressor
 * protection, away / room empty, mold prevention, price shift, setback, pre-heat, learning, room fan on.
 * Rooms without control only get the measured ones (mold risk, air quality, humidity, battery).
 */
export function roomHints(
  config: RoomConfig | null,
  kind: RoomKind,
  ctx: RoomHintContext,
): RoomHint[] {
  const live = config?.live;
  if (!config || !live) return [];
  const hints: RoomHint[] = [];
  const clock = { language: ctx.language, time_format: ctx.timeFormat, time_zone: ctx.timeZone };
  if (live.mold_risk_level === "warning" || live.mold_risk_level === "critical") {
    const critical = live.mold_risk_level === "critical";
    hints.push({
      id: "mold_risk",
      icon: "mdi:water-alert",
      severity: critical ? "error" : "warn",
      key: critical ? "card.mold_critical" : "card.mold_warning",
    });
  }
  const air = airQualityHint(live, ctx.language);
  if (air) hints.push(air);
  const humidity = humidityHint(live, ctx.language);
  if (humidity) hints.push(humidity);
  const battery = batteryHint(live, ctx.language);
  if (battery) hints.push(battery);
  if (kind !== "controlled") return hints;

  if (live.window_open) {
    hints.push({
      id: "window_open",
      icon: "mdi:window-open-variant",
      severity: "info",
      key: "hero.window_open",
    });
  }
  if (!isRoomControlled(config, ctx.climateControlActive)) {
    hints.push({
      id: "not_controlled",
      icon: "mdi:power-off",
      severity: "info",
      key: "card.hint.not_controlled",
    });
  }
  if (live.override_active && live.override_type) {
    const type = localize(OVERRIDE_TYPE_KEYS[live.override_type], ctx.language);
    const icon = OVERRIDE_ICONS[live.override_type];
    if (live.override_suppressed) {
      hints.push({
        id: "override",
        icon,
        severity: "info",
        key: "card.hint.override_paused",
        params: { type },
      });
    } else if (live.override_until != null) {
      hints.push({
        id: "override",
        icon,
        severity: "info",
        key: "card.hint.override_until",
        params: { type, time: formatClock(live.override_until, clock, ctx.now) },
      });
    } else {
      hints.push({
        id: "override",
        icon,
        severity: "info",
        key: "card.hint.override_permanent",
        params: { type },
      });
    }
  }
  const pause = outdoorPauseHint(live, ctx.formatTemp, ctx.unit);
  if (pause) hints.push(pause);
  if (live.compressor_protection_reason === "uniform_mode") {
    hints.push({
      id: "uniform_mode",
      icon: "mdi:sync",
      severity: "info",
      key: uniformModeKey(live.uniform_group_mode),
    });
  } else if (live.compressor_protection_until != null) {
    hints.push({
      id: "compressor",
      icon: "mdi:timer-sand",
      severity: "info",
      key:
        live.compressor_protection_reason === "min_run"
          ? "card.compressor_min_run"
          : "card.compressor_min_off",
      params: { time: formatMinutes(minutesLeft(live.compressor_protection_until), ctx.language) },
    });
  }
  if (live.presence_away) {
    hints.push({
      id: "presence_away",
      icon: "mdi:home-off-outline",
      severity: "info",
      key: "card.presence_away",
    });
  } else if (live.occupancy_vacant && !live.override_active) {
    hints.push({
      id: "room_vacant",
      icon: "mdi:account-off-outline",
      severity: "info",
      key: "card.hint.vacant",
    });
  }
  if (live.mold_prevention_active) {
    hints.push({
      id: "mold_prevention",
      icon: "mdi:shield-check",
      severity: "info",
      key: "card.mold_prevention",
      params: {
        delta: `${formatNumber(ctx.displayDelta(live.mold_prevention_delta), { language: ctx.language })} ${ctx.unit}`,
      },
    });
  }
  const price = priceShiftInfo(config);
  if (price) {
    hints.push({
      id: "price_shift",
      icon: "mdi:cash-clock",
      severity: "info",
      key: price.charging ? "card.hint.price_cheap" : "card.hint.price_expensive",
      params: {
        delta: `${new Intl.NumberFormat(ctx.language, { signDisplay: "always", maximumFractionDigits: 1 }).format(ctx.displayDelta(price.delta))} ${ctx.unit}`,
      },
    });
  }
  const setback = setbackHint(live, ctx.language);
  if (setback) hints.push(setback);
  if (live.preheat && live.mode === live.preheat.mode) {
    const cooling = live.preheat.mode === "cooling";
    hints.push({
      id: "preheat",
      icon: "mdi:clock-start",
      severity: "info",
      key: cooling ? "card.hint.precool" : "card.hint.preheat",
      params: {
        temp: `${ctx.formatTemp(live.preheat.target)}\u00a0${ctx.unit}`,
        time: formatClock(live.preheat.at, clock, ctx.now),
      },
    });
  }
  if (live.learning_paused_reason) {
    hints.push({
      id: "learning_paused",
      icon: "mdi:school-outline",
      severity: "warn",
      key: "hero.mpc_learning_paused",
    });
  } else if (mpcStatus(config, ctx.controlMode) === "learning") {
    hints.push({
      id: "mpc_learning",
      icon: "mdi:school-outline",
      severity: "info",
      key: "card.mpc_learning",
    });
  }
  if (live.room_fan_active) {
    hints.push({
      id: "room_fan",
      icon: "mdi:ceiling-fan",
      severity: "info",
      key: "card.hint.room_fan",
    });
  }
  return hints;
}

/**
 * The room needs heating (cooling) but the outdoor temperature is past the global limit
 * (#269): "Heating paused: 23 °C outside (limit 22 °C)". The backend leaves it out under
 * override, which lifts the limits.
 */
export function outdoorPauseHint(
  live: RoomLiveData,
  formatTemp: (celsius: number) => string,
  unit: string,
): RoomHint | null {
  const pause = live.outdoor_pause;
  if (!pause) return null;
  const heating = pause.mode === "heating";
  return {
    id: "outdoor_pause",
    icon: heating ? "mdi:sun-thermometer-outline" : "mdi:snowflake-thermometer",
    severity: "info",
    key: heating ? "card.hint.heating_paused_outdoor" : "card.hint.cooling_paused_outdoor",
    params: {
      outdoor: `${formatTemp(pause.outdoor)}\u00a0${unit}`,
      limit: `${formatTemp(pause.limit)}\u00a0${unit}`,
    },
  };
}

/**
 * Devices kept on at their setback target while the room is idle (#509). The time is the
 * earliest switch-off; past it the plan keeps the device as long as it expects a run.
 */
export function setbackHint(live: RoomLiveData, language: string): RoomHint | null {
  if (!live.setback?.devices.length || live.mode !== "idle") return null;
  const until = live.setback.until;
  return {
    id: "setback",
    icon: "mdi:thermometer-chevron-down",
    severity: "info",
    ...(until != null && until * 1000 > serverNow()
      ? {
          key: "card.hint.setback_until",
          params: { time: formatMinutes(minutesLeft(until), language) },
        }
      : { key: "card.hint.setback" }),
  };
}

/** Stale or polluted air (#267): CO2 / PM readings when that is the reason, and whether RoomMind ventilates. */
function airQualityHint(live: NonNullable<RoomConfig["live"]>, language: string): RoomHint | null {
  if (!live.air_quality_bad) return null;
  const venting = !!live.ventilation_active;
  if (live.air_quality_reason === "co2" && live.co2 != null) {
    return {
      id: "air_quality",
      icon: "mdi:molecule-co2",
      severity: "warn",
      key: venting ? "card.hint.air_co2_venting" : "card.hint.air_co2",
      params: { value: formatNumber(Math.round(live.co2), { language }) },
    };
  }
  if (live.air_quality_reason === "pm25" && live.pm25 != null) {
    return {
      id: "air_quality",
      icon: "mdi:blur",
      severity: "warn",
      key: venting ? "card.hint.air_pm25_venting" : "card.hint.air_pm25",
      params: { value: formatNumber(Math.round(live.pm25), { language }) },
    };
  }
  if (live.air_quality_reason === "pm10" && live.pm10 != null) {
    return {
      id: "air_quality",
      icon: "mdi:blur",
      severity: "warn",
      key: venting ? "card.hint.air_pm10_venting" : "card.hint.air_pm10",
      params: { value: formatNumber(Math.round(live.pm10), { language }) },
    };
  }
  if (live.air_quality_reason === "pm1" && live.pm1 != null) {
    return {
      id: "air_quality",
      icon: "mdi:blur",
      severity: "warn",
      key: venting ? "card.hint.air_pm1_venting" : "card.hint.air_pm1",
      params: { value: formatNumber(Math.round(live.pm1), { language }) },
    };
  }
  return {
    id: "air_quality",
    icon: "mdi:air-filter",
    severity: "warn",
    key: venting ? "card.hint.air_venting" : "card.hint.air_bad",
  };
}

const BATTERY_KEYS: Record<BatteryIssue["state"], TranslationKey> = {
  low: "card.hint.battery_low",
  empty: "card.hint.battery_empty",
  unreachable: "card.hint.battery_unreachable",
};
const BATTERY_ICONS: Record<BatteryIssue["state"], string> = {
  low: "mdi:battery-low",
  empty: "mdi:battery-alert-variant-outline",
  unreachable: "mdi:battery-unknown",
};

/**
 * A device with a low or empty battery (#229): the worst one by name and level, the others
 * counted. Empty and unreachable are errors, the device takes no commands anymore.
 */
export function batteryHint(live: RoomLiveData, language: string): RoomHint | null {
  const [worst, ...rest] = live.battery ?? [];
  if (!worst) return null;
  // The level goes before the name: a long device name is what the hint chip cuts off
  const level =
    worst.level != null
      ? `\u00a0(${new Intl.NumberFormat(language, { style: "percent", maximumFractionDigits: 0 }).format(worst.level / 100)})`
      : "";
  return {
    id: "battery",
    icon: BATTERY_ICONS[worst.state],
    severity: worst.state === "low" ? "warn" : "error",
    key: BATTERY_KEYS[worst.state],
    params: {
      level,
      device: rest.length
        ? localize("card.hint.battery_more", language, { device: worst.name, count: rest.length })
        : worst.name,
    },
  };
}

/**
 * Past a humidity limit (#518, #526): the reading and what RoomMind runs against it. Without a
 * running device "outdoor air wetter" tells why the ventilation stays off.
 */
function humidityHint(live: NonNullable<RoomConfig["live"]>, language: string): RoomHint | null {
  if (!live.humidity_high && !live.humidity_low) return null;
  const value =
    live.current_humidity != null
      ? formatNumber(Math.round(live.current_humidity), { language })
      : "–";
  let key: TranslationKey;
  if (live.humidity_high) {
    key = live.dehumidifier_active
      ? "card.hint.humidity_dehumidifying"
      : live.ac_dry_active
        ? "card.hint.humidity_ac_drying"
        : live.ventilation_active && live.humidity_ventilate
          ? "card.hint.humidity_venting"
          : live.humidity_vent_blocked
            ? "card.hint.humidity_outdoor_wetter"
            : "card.hint.humidity_high";
  } else {
    key = live.humidifier_active ? "card.hint.humidity_humidifying" : "card.hint.humidity_low";
  }
  const running =
    key === "card.hint.humidity_dehumidifying" ||
    key === "card.hint.humidity_ac_drying" ||
    key === "card.hint.humidity_venting" ||
    key === "card.hint.humidity_humidifying";
  return {
    id: "humidity",
    icon: "mdi:water-percent-alert",
    severity: running ? "info" : "warn",
    key,
    params: { value },
  };
}

/* ---------- Electricity price shift ---------- */

export interface PriceShiftInfo {
  /** The side of the band the shift moves in this room now. */
  side: "heat" | "cool";
  /** Signed change of that side in K (°C). */
  delta: number;
  /** Cheap power used to heat or cool ahead; false = expensive, the room coasts. */
  charging: boolean;
}

/**
 * How the price moves the room's target, for the side in force: cool_only rooms and auto rooms
 * while cooling show the cool side, all others the heat side. Null without a shift.
 */
export function priceShiftInfo(config: RoomConfig | null): PriceShiftInfo | null {
  const live = config?.live;
  if (!live) return null;
  const heat = live.price_shift_heat ?? 0;
  const cool = live.price_shift_cool ?? 0;
  const mode = config?.climate_mode ?? "auto";
  let side: "heat" | "cool" =
    mode === "cool_only" || (mode === "auto" && live.mode === "cooling") ? "cool" : "heat";
  if ((side === "heat" ? heat : cool) === 0 && mode === "auto")
    side = side === "heat" ? "cool" : "heat";
  const delta = side === "heat" ? heat : cool;
  if (!delta) return null;
  return { side, delta, charging: side === "heat" ? delta > 0 : delta < 0 };
}

export function hintText(hint: RoomHint, language: string): string {
  return localize(hint.key, language, hint.params);
}

/* ---------- Why the room has its target (room hero) ---------- */

/** Unix seconds of the active schedule's next change (`next_event`), null if unknown. */
export function scheduleNextChange(
  config: RoomConfig | null,
  states: Record<string, HassEntity> | undefined,
): number | null {
  const eid = activeScheduleEntity(config);
  const raw = eid ? states?.[eid]?.attributes?.next_event : undefined;
  if (typeof raw !== "string") return null;
  const ms = Date.parse(raw);
  return Number.isFinite(ms) ? ms / 1000 : null;
}

/** Entity of the schedule the room follows now; the first one without a selector. */
export function activeScheduleEntity(config: RoomConfig | null): string | null {
  const schedules = (config?.schedules ?? []).filter((s) => !!s.entity_id);
  if (!schedules.length) return null;
  const idx = config?.live?.active_schedule_index ?? -1;
  return (schedules[idx] ?? schedules[0]).entity_id;
}

export interface TargetReason {
  icon: string;
  /** What sets the target: override type, vacation, away, the schedule's name. */
  label: string;
  /** Until when, or in which state. */
  detail: string;
}

export interface TargetReasonContext {
  language: string;
  /** `hass.locale.time_format` (see utils/time-format.ts). */
  timeFormat: string | undefined;
  /** Zone to show times in (`displayTimeZone`), undefined = the browser's. */
  timeZone?: string;
  states: Record<string, HassEntity> | undefined;
  vacationActive: boolean;
  vacationUntil: number | null;
  /** Global presence_away_action, to name what applies when nobody is home. */
  presenceAwayAction?: PresenceAwayAction;
  now?: number;
}

/** An away temperature is set on either side; without one "away" holds the room at eco. */
function hasAwayTemp(config: RoomConfig): boolean {
  return config.away_heat != null || config.away_cool != null;
}

/**
 * Where the current target comes from, in the backend's order: override > vacation >
 * presence away > schedule (an empty room caps it at eco). The live data carries no reason,
 * so it is derived here; `override` is the effective one (optimistic before the poll).
 */
export function targetReason(
  config: RoomConfig,
  override: EffectiveOverride,
  ctx: TargetReasonContext,
): TargetReason {
  const l = ctx.language;
  const clock = { language: l, time_format: ctx.timeFormat, time_zone: ctx.timeZone };
  const live = config.live;
  const nowMs = ctx.now ?? serverNow();
  const suppressed = !!live?.override_suppressed && !!live?.override_active;
  if (override.active && override.type && !suppressed) {
    const until = override.until;
    let detail: string;
    if (until == null) detail = localize("detail.reason.permanent", l);
    else {
      const left = formatRemaining(until, l, nowMs / 1000);
      detail = left
        ? localize("detail.reason.until_left", l, {
            time: formatClock(until, clock, nowMs),
            left,
          })
        : localize("detail.reason.until", l, { time: formatClock(until, clock, nowMs) });
    }
    return {
      icon: OVERRIDE_ICONS[override.type],
      label: localize(OVERRIDE_TYPE_KEYS[override.type], l),
      detail,
    };
  }
  if (ctx.vacationActive) {
    const until = ctx.vacationUntil;
    return {
      icon: "mdi:airplane",
      label: localize("panel.stat.vacation", l),
      detail:
        until && until < VACATION_SENTINEL
          ? localize("detail.reason.until", l, {
              time: formatTimeOfDay(new Date(until * 1000), clock, {
                day: "numeric",
                month: "short",
              }),
            })
          : localize("detail.reason.permanent", l),
    };
  }
  // schedule_off_action / presence_away_action "off": the backend resolves no target at all
  const devicesOff = !!live && live.heat_target === null && live.cool_target === null;
  if (live?.presence_away) {
    return {
      icon: "mdi:home-off-outline",
      label: localize("card.presence_away", l),
      detail: suppressed
        ? localize("card.hint.override_paused", l, {
            type: localize(OVERRIDE_TYPE_KEYS[live.override_type ?? "custom"], l),
          })
        : localize(
            devicesOff
              ? "detail.reason.nobody_home_off"
              : live.target_reason === "away_schedule"
                ? "detail.reason.nobody_home_schedule"
                : ctx.presenceAwayAction === "away" && hasAwayTemp(config)
                  ? "detail.reason.nobody_home_away"
                  : "detail.reason.nobody_home",
            l,
          ),
    };
  }
  const eid = activeScheduleEntity(config);
  if (!eid) {
    return {
      icon: "mdi:home-thermometer-outline",
      label: localize("detail.reason.no_schedule", l),
      detail: localize("override.comfort", l),
    };
  }
  const st = ctx.states?.[eid];
  const name = (st?.attributes?.friendly_name as string | undefined) || eid;
  const on = st?.state === "on";
  const vacant = !!live?.occupancy_vacant;
  const phase = devicesOff
    ? localize("detail.off", l)
    : localize(on && !vacant ? "override.comfort" : "override.eco", l);
  const next = scheduleNextChange(config, ctx.states);
  let detail = next
    ? localize("detail.reason.phase_until", l, { phase, time: formatClock(next, clock, nowMs) })
    : phase;
  if (vacant && on) detail = `${localize("card.hint.vacant", l)} · ${detail}`;
  return { icon: "mdi:calendar-clock", label: name, detail };
}

const OVERRIDE_ICONS: Record<OverrideType, string> = {
  boost: "mdi:sofa",
  eco: "mdi:leaf",
  custom: "mdi:thermometer",
  off: "mdi:power",
};

/** Hint for a room its "All in the same mode" group holds back: by the way the group runs (#533). */
export function uniformModeKey(mode: "heat" | "cool" | null | undefined): TranslationKey {
  return mode === "heat"
    ? "card.uniform_mode_heat"
    : mode === "cool"
      ? "card.uniform_mode_cool"
      : "card.uniform_mode_switching";
}
