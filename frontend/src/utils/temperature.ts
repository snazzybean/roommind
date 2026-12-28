import { formatNumber } from "./format";
import { HassEntity, HomeAssistant } from "../types";

export function usesFahrenheit(hass: HomeAssistant): boolean {
  return hass.config?.unit_system?.temperature === "°F";
}

export function tempUnit(hass: HomeAssistant): string {
  return usesFahrenheit(hass) ? "°F" : "°C";
}

export function toDisplay(celsius: number, hass: HomeAssistant): number {
  return usesFahrenheit(hass) ? (celsius * 9) / 5 + 32 : celsius;
}

export function toCelsius(display: number, hass: HomeAssistant): number {
  return usesFahrenheit(hass) ? ((display - 32) * 5) / 9 : display;
}

/**
 * A reading of *entity* in Home Assistant's unit. A sensor can report in a unit of its own
 * (a °F sensor in a °C setup); same rule as the backend (ha_temp_to_celsius). Climate
 * attributes carry no unit and are already in Home Assistant's.
 */
export function entityTempToDisplay(
  value: number,
  entity: HassEntity | undefined,
  hass: HomeAssistant,
): number {
  const unit = entity?.attributes?.unit_of_measurement as string | undefined;
  if (!unit || unit === tempUnit(hass)) return value;
  return toDisplay(unit === "°F" ? ((value - 32) * 5) / 9 : value, hass);
}

export function toDisplayDelta(celsiusDelta: number, hass: HomeAssistant): number {
  return usesFahrenheit(hass) ? (celsiusDelta * 9) / 5 : celsiusDelta;
}

export function toCelsiusDelta(displayDelta: number, hass: HomeAssistant): number {
  return usesFahrenheit(hass) ? (displayDelta * 5) / 9 : displayDelta;
}

export function formatTemp(celsius: number, hass: HomeAssistant, decimals = 1): string {
  return toDisplay(celsius, hass).toFixed(decimals);
}

export function tempStep(hass: HomeAssistant): string {
  return usesFahrenheit(hass) ? "1" : "0.5";
}

export function tempRange(
  minC: number,
  maxC: number,
  hass: HomeAssistant,
): { min: string; max: string } {
  return {
    min: String(Math.round(toDisplay(minC, hass))),
    max: String(Math.round(toDisplay(maxC, hass))),
  };
}

/**
 * Plausibility bounds for room target temperatures (°C).
 * Mirrors MIN_TARGET_TEMP/MAX_TARGET_TEMP in the backend's const.py — schedule
 * block temps outside this range are ignored there (#395), so the panel must
 * not present them as the active target either.
 */
export const MIN_TARGET_TEMP_C = 5;
export const MAX_TARGET_TEMP_C = 35;

/** True when a schedule block temperature (in HA display units) is usable. */
export function isPlausibleTargetTemp(displayValue: unknown, hass: HomeAssistant): boolean {
  const num = Number(displayValue);
  if (!Number.isFinite(num)) return false;
  const celsius = toCelsius(num, hass);
  return celsius >= MIN_TARGET_TEMP_C && celsius <= MAX_TARGET_TEMP_C;
}

/** °C value converted to the display unit and formatted in the user's language. */
export function formatTempLocale(
  celsius: number,
  hass: HomeAssistant,
  minDecimals = 1,
  maxDecimals = minDecimals,
): string {
  return formatNumber(toDisplay(celsius, hass), hass, minDecimals, maxDecimals);
}
