import type { ClimateMode, DeviceConfig, RoomConfig } from "../types";
import { DEFAULT_COMFORT_WEIGHT, preheatLeadHours } from "./constants";
import { acHeatingLocked, resolveHeatingSystemType } from "./device-utils";
import { formatMinutes } from "./format";
import { localize } from "./localize";
import type { BlockPreheat } from "./schedule-week";

/** Which lead the pre-heat switch controls in a room: none, heating, cooling or both. */
export type PreheatSides = "" | "heat" | "cool" | "both";

export interface PreheatRoom {
  controlMode: string;
  tempSensor: string;
  /** A schedule or a price shift the room could start early for. */
  startsEarly: boolean;
  climateMode: ClimateMode;
  devices: DeviceConfig[];
  heatSourceOrchestration: boolean;
  /** `heat_source_ac_min_outdoor` and the global `outdoor_heating_max`. */
  acMinOutdoor: number;
  outdoorHeatingMax: number;
}

/**
 * Where the pre-heat/pre-cool lead applies: MPC with a room sensor and something to start early
 * for. Heating: not cool_only; underfloor heating pre-heats through its own control, unless an
 * orchestrated AC heats the room (it does not above the heating limit, #476). Cooling: an AC, not heat_only.
 */
export function preheatSides(room: PreheatRoom): PreheatSides {
  if (!room.startsEarly || room.controlMode !== "mpc" || !room.tempSensor) return "";
  const hasAc = room.devices.some((d) => d.type === "ac");
  const acHeats =
    room.heatSourceOrchestration &&
    room.devices.some((d) => d.type === "ac" && !d.cool_only) &&
    !acHeatingLocked(room);
  const heat =
    room.climateMode !== "cool_only" &&
    (resolveHeatingSystemType(room.devices) !== "underfloor" || acHeats);
  const cool = room.climateMode !== "heat_only" && hasAc;
  return heat && cool ? "both" : heat ? "heat" : cool ? "cool" : "";
}

/** Sides of a saved room that uses a schedule. */
export function roomPreheatSides(
  room: RoomConfig,
  controlMode: string,
  outdoorHeatingMax: number,
): PreheatSides {
  return preheatSides({
    controlMode,
    tempSensor: room.temperature_sensor ?? "",
    startsEarly: true,
    climateMode: room.climate_mode ?? "auto",
    devices: room.devices ?? [],
    heatSourceOrchestration: room.heat_source_orchestration ?? false,
    acMinOutdoor: room.heat_source_ac_min_outdoor ?? -15,
    outdoorHeatingMax,
  });
}

/** Sides of several rooms sharing one schedule. */
export function joinPreheatSides(sides: PreheatSides[]): PreheatSides {
  const heat = sides.some((s) => s === "heat" || s === "both");
  const cool = sides.some((s) => s === "cool" || s === "both");
  return heat && cool ? "both" : heat ? "heat" : cool ? "cool" : "";
}

/** A room's pre-heat choice: on without a limit of its own, off, or a lead limit in minutes. */
export type RoomPreheat = "on" | "off" | number;

/** The room's choice from its stored `preheat_enabled` and `preheat_max_minutes`. */
export function roomPreheat(enabled: boolean, maxMinutes: number | null | undefined): RoomPreheat {
  if (!enabled) return "off";
  return maxMinutes != null && maxMinutes > 0 ? maxMinutes : "on";
}

/**
 * Lead the Priority slider allows (minutes, 0 = none) where it is tighter than the chosen one,
 * else null. The slider limits every lead below its default weight (`preheat_max_blocks`).
 */
export function sliderPreheatLimit(choice: RoomPreheat, comfortWeight: number): number | null {
  const slider = priorityLeadCap(comfortWeight);
  if (choice === "off" || slider === null) return null;
  return typeof choice === "number" && choice <= slider ? null : slider;
}

/** Lead the Priority slider allows (minutes, 0 = none); null from its default weight up. */
export function priorityLeadCap(comfortWeight: number): number | null {
  if (comfortWeight >= DEFAULT_COMFORT_WEIGHT) return null;
  return Math.round(preheatLeadHours(comfortWeight) * 60);
}

/**
 * The same for a schedule block. "Like the room" takes the choices of the rooms using the
 * schedule: the slider's lead where it is tighter than at least one of them, none without rooms.
 */
export function blockSliderPreheatLimit(
  choice: BlockPreheat,
  rooms: RoomPreheat[],
  comfortWeight: number,
): number | null {
  if (choice !== "room") return sliderPreheatLimit(choice, comfortWeight);
  for (const room of rooms) {
    const limit = sliderPreheatLimit(room, comfortWeight);
    if (limit !== null) return limit;
  }
  return null;
}

/** Note under a pre-heat choice the slider cuts: "Limited by the Priority slider to 50 min". */
export function sliderPreheatText(minutes: number, l: string): string {
  return minutes > 0
    ? localize("schedule_editor.preheat_slider", l, { time: formatMinutes(minutes, l) })
    : localize("schedule_editor.preheat_slider_none", l);
}
