import { describe, expect, it } from "vitest";
import { insightText } from "./hybrid-insights";

const names = { area: (a: string) => `Room ${a}`, entity: (e: string) => `Sensor ${e}` };

describe("insightText", () => {
  it("names the bottleneck room and the radiator upgrade", () => {
    const text = insightText(
      {
        id: "bottleneck_room",
        level: "tip",
        area_id: "bed",
        pct: 40,
        upgrade_from: "11",
        upgrade_to: "21",
        supply_drop: 3.5,
        cop_gain_pct: 9,
      },
      "en",
      names,
    );
    expect(text).toContain("Room bed");
    expect(text).toContain("40");
    expect(text).toContain("3.5");
  });

  it("says whether the boiler cost more or less", () => {
    const more = insightText(
      {
        id: "boiler_hours",
        level: "info",
        boiler_kwh: 12,
        share_pct: 8,
        peak_hours: [6, 7],
        extra_eur: 1.5,
      },
      "en",
      names,
    );
    expect(more).toContain("06:00, 07:00");
    expect(more).toContain("1.50");
    const less = insightText({ id: "boiler_hours", level: "info", extra_eur: -2 }, "en", names);
    expect(less).toContain("2.00");
    expect(less).not.toEqual(more);
  });

  it("never shows odd values or unknown ids", () => {
    expect(insightText({ id: "unknown", level: "tip" }, "en", names)).toBe("");
    const text = insightText(
      { id: "per_degree", level: "info", w_per_k: "x", change_pct: -12 },
      "nl",
      names,
    );
    expect(text).toContain("?");
    expect(text).toContain("12");
  });
});
