import { expect, test } from "vitest";
import type { HassEntity, HomeAssistant } from "../types";
import { entityTempToDisplay } from "./temperature";

const hass = (unit: "°C" | "°F") =>
  ({ language: "en", config: { unit_system: { temperature: unit } } }) as unknown as HomeAssistant;
const entity = (unit?: string) =>
  ({ attributes: unit ? { unit_of_measurement: unit } : {} }) as unknown as HassEntity;

test("a sensor with a unit of its own is converted to Home Assistant's", () => {
  expect(entityTempToDisplay(69.62, entity("°F"), hass("°C"))).toBeCloseTo(20.9);
  expect(entityTempToDisplay(20.9, entity("°C"), hass("°F"))).toBeCloseTo(69.62);
});

test("a reading in Home Assistant's unit, or without one, stays as it is", () => {
  expect(entityTempToDisplay(20.9, entity("°C"), hass("°C"))).toBe(20.9);
  expect(entityTempToDisplay(69.62, entity("°F"), hass("°F"))).toBe(69.62);
  expect(entityTempToDisplay(69.62, entity(), hass("°F"))).toBe(69.62);
  expect(entityTempToDisplay(20.9, undefined, hass("°C"))).toBe(20.9);
});
