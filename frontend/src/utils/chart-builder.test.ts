import { describe, expect, test } from "vitest";
import type { AnalyticsDataPoint, HomeAssistant } from "../types";
import { formatPredictionContribTooltip, heatingPeriodLabel } from "./chart-builder";

const celsius = { config: { unit_system: { temperature: "°C" } } } as HomeAssistant;
const fahrenheit = { config: { unit_system: { temperature: "°F" } } } as HomeAssistant;

function point(active_heat_sources?: string | null): AnalyticsDataPoint {
  return { mode: "heating", active_heat_sources } as AnalyticsDataPoint;
}

describe("heatingPeriodLabel", () => {
  test("names the orchestrated source", () => {
    expect(heatingPeriodLabel(point("primary"), "en")).toBe("Heating with: radiators");
    expect(heatingPeriodLabel(point("secondary"), "de")).toBe("Heizt mit: Klimagerät");
    expect(heatingPeriodLabel(point("both"), "en")).toBe("Heating with: radiators and AC");
  });

  test("falls back to plain heating when the room has one source or the row is older", () => {
    expect(heatingPeriodLabel(point(null), "en")).toBe("Heating");
    expect(heatingPeriodLabel(point("none"), "en")).toBe("Heating");
    expect(heatingPeriodLabel(point(), "en")).toBe("Heating");
  });
});

describe("formatPredictionContribTooltip", () => {
  test("shows the rate in the Home Assistant unit", () => {
    const contrib = { envelope: -0.2, hvac_heat: 0.5 };
    expect(formatPredictionContribTooltip(contrib, "en", celsius)).toContain("+0.50\u00A0°C/h");
    expect(formatPredictionContribTooltip(contrib, "en", fahrenheit)).toContain("+0.90\u00A0°F/h");
    expect(formatPredictionContribTooltip(contrib, "en", fahrenheit)).toContain("-0.36\u00A0°F/h");
  });
});
