import type { ClimateMode, DeviceConfig, RoomConfig } from "../types";
import { acHeatingLocked, resolveHeatingSystemType } from "./device-utils";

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
