/**
 * Shared device utilities for the unified device model.
 * Mirrors backend logic from custom_components/roommind/utils/device_utils.py.
 */

import type { ClimateMode, DeviceConfig, HassEntity, HomeAssistant } from "../types";

const HST_PRIORITY: Record<string, number> = { underfloor: 2, radiator: 1, "": 0 };

/**
 * Resolve room-level heating_system_type from devices.
 * Most conservative type wins (longest residual heat tau).
 * Only TRV devices are considered.
 */
export function resolveHeatingSystemType(devices: DeviceConfig[]): string {
  let best = "";
  for (const d of devices) {
    if (d.type !== "trv") continue;
    const hst = d.heating_system_type ?? "";
    if ((HST_PRIORITY[hst] ?? 0) > (HST_PRIORITY[best] ?? 0)) best = hst;
  }
  return best;
}

/**
 * The room's ACs never heat although orchestration is on: the AC limit is at or above the
 * outdoor heating limit, so above it nothing heats and the AC could only cool. Mirrors
 * `ac_heating_excluded` (mpc_controller.py) for orchestrated rooms; the heat-only rule
 * without orchestration never hides anything here (thermostats keep the heat side).
 */
export function acHeatingLocked(room: {
  devices: DeviceConfig[];
  heatSourceOrchestration: boolean;
  tempSensor: string;
  acMinOutdoor: number;
  outdoorHeatingMax: number;
}): boolean {
  return (
    room.heatSourceOrchestration &&
    !!room.tempSensor &&
    room.devices.some((d) => d.type === "trv") &&
    room.acMinOutdoor >= room.outdoorHeatingMax
  );
}

const ACTIVE_HVAC_MODES = ["heat", "cool", "heat_cool", "auto"];

export interface DeviceAbilities {
  heat: boolean;
  cool: boolean;
  /** Thermostats and climate devices in the same room. */
  mixed: boolean;
}

const HEAT_MODES = ["heat", "heat_cool", "auto"];
const COOL_MODES = ["cool", "heat_cool", "auto"];

/** A device without known or usable hvac_modes counts as able. */
function supports(entityId: string, wanted: string[], hass: Pick<HomeAssistant, "states">) {
  const m = hass.states[entityId]?.attributes?.hvac_modes;
  if (!Array.isArray(m)) return true;
  const modes = m as string[];
  // Like the backend (has_reliable_hvac_modes, #100): a list without any active mode hides what the device can do.
  if (!modes.some((x) => ACTIVE_HVAC_MODES.includes(x))) return true;
  return modes.some((x) => wanted.includes(x));
}

/** Whether the climate entity can heat at all, whatever RoomMind lets it do. */
export const canHeat = (entityId: string, hass: Pick<HomeAssistant, "states">): boolean =>
  supports(entityId, HEAT_MODES, hass);

/** Heats the room: thermostats, and climate devices that can and are not kept to cooling. */
export const heatsRoom = (d: DeviceConfig, hass: Pick<HomeAssistant, "states">): boolean =>
  d.type === "trv" || (!d.cool_only && canHeat(d.entity_id, hass));

/** What the room's devices can do. */
export function deviceAbilities(
  devices: DeviceConfig[],
  hass: Pick<HomeAssistant, "states">,
): DeviceAbilities {
  const trvs = devices.filter((d) => d.type === "trv");
  const acs = devices.filter((d) => d.type === "ac");
  return {
    heat: devices.some((d) => heatsRoom(d, hass)),
    cool: acs.some((d) => supports(d.entity_id, COOL_MODES, hass)),
    mixed: trvs.length > 0 && acs.length > 0,
  };
}

/** Whether the devices can run a climate mode; a room without devices fits every mode. */
export function modeFits(
  mode: ClimateMode,
  devices: DeviceConfig[],
  ability: DeviceAbilities,
): boolean {
  if (devices.length === 0 || mode === "auto") return true;
  return mode === "heat_only" ? ability.heat : ability.cool;
}

export interface FanModeOption {
  value: string;
  label: string;
}

/**
 * A fan speed as Home Assistant names it ("low" → "Niedrig"). Without a device the climate
 * domain's names apply; speeds Home Assistant does not know stay as the device reports them.
 */
export function fanModeLabel(hass: HomeAssistant, mode: string, stateObj?: HassEntity): string {
  const st = stateObj ?? { entity_id: "climate.roommind_fan_mode", state: "", attributes: {} };
  return hass.formatEntityAttributeValue?.(st, "fan_mode", mode) || mode;
}

/**
 * A TRV with direct valve control: both valve entities, or the opening entity alone when the
 * TRV has a single valve position entity (`valve_closing_mode: "single"`).
 */
export function hasDirectValve(device: DeviceConfig): boolean {
  return (
    device.type === "trv" &&
    !!device.valve_opening_entity &&
    (!!device.valve_closing_entity || device.valve_closing_mode === "single")
  );
}
