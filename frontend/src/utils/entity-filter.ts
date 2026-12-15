/**
 * Entity filter for pickers: with the setting on, a picker for a temperature shows only
 * temperature sensors, one for an energy meter only energy/power sensors, and so on.
 *
 * The setting is global (Settings › General, asked once on the first start) and kept here so
 * every picker can read it without passing it down through all components.
 */
import type { HassEntity } from "home-assistant-js-websocket";

export type EntityKind =
  | "temperature"
  | "energy" // energy meter or power sensor (electricity)
  | "gas" // gas meter (m³, l, kWh)
  | "oil" // oil meter (l, m³, kWh)
  | "fuel" // solid fuel (kg, g, t)
  | "percent"
  | "flow"
  | "duration"
  | "pressure"
  | "onoff" // pumps, heaters, feeder: switch-like or numeric power
  | "any";

let enabled = true;

export function setEntityFilterEnabled(on: boolean): void {
  enabled = on;
}

export function entityFilterEnabled(): boolean {
  return enabled;
}

const unitOf = (s: HassEntity) => String(s.attributes?.unit_of_measurement ?? "").trim();
const dcOf = (s: HassEntity) => String(s.attributes?.device_class ?? "");
const domainOf = (s: HassEntity) => s.entity_id.split(".")[0];

const TESTS: Record<Exclude<EntityKind, "any">, (s: HassEntity) => boolean> = {
  temperature: (s) =>
    dcOf(s) === "temperature" ||
    ["°C", "°F", "K"].includes(unitOf(s)) ||
    ["climate", "water_heater"].includes(domainOf(s)),
  energy: (s) =>
    ["energy", "power"].includes(dcOf(s)) ||
    ["Wh", "kWh", "MWh", "W", "kW", "MW"].includes(unitOf(s)),
  gas: (s) => dcOf(s) === "gas" || ["m³", "m3", "L", "l", "kWh", "MWh", "ft³"].includes(unitOf(s)),
  oil: (s) =>
    ["volume", "volume_storage"].includes(dcOf(s)) ||
    ["L", "l", "m³", "m3", "kWh"].includes(unitOf(s)),
  fuel: (s) => dcOf(s) === "weight" || ["kg", "g", "t"].includes(unitOf(s)),
  percent: (s) =>
    unitOf(s) === "%" || ["number", "input_number", "valve", "cover", "fan"].includes(domainOf(s)),
  flow: (s) => dcOf(s) === "volume_flow_rate" || /\/(min|h|s)$/.test(unitOf(s)),
  duration: (s) => dcOf(s) === "duration" || ["s", "min", "h"].includes(unitOf(s)),
  pressure: (s) =>
    dcOf(s) === "pressure" || ["bar", "kPa", "hPa", "Pa", "psi", "mbar"].includes(unitOf(s)),
  onoff: (s) =>
    !["sensor"].includes(domainOf(s)) ||
    ["power", "frequency"].includes(dcOf(s)) ||
    unitOf(s) === "%",
};

/** Filter function for `ha-entity-picker.entityFilter`, or undefined while filtering is off. */
export function entityFilter(kind: EntityKind): ((s: HassEntity) => boolean) | undefined {
  if (!enabled || kind === "any") return undefined;
  return TESTS[kind];
}
