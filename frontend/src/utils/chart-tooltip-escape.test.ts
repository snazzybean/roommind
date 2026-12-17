// Fork test: entity text in the analytics tooltip is escaped (the tooltip goes through innerHTML).
import { afterEach, describe, expect, test, vi } from "vitest";
import type { AnalyticsDataPoint, HomeAssistant } from "../types";
import { buildChartOptions, escapeHtml } from "./chart-builder";

const EVIL = `<img src=x onerror="alert(1)">`;

describe("escapeHtml", () => {
  test("turns markup into text", () => {
    expect(escapeHtml(EVIL)).toBe("&lt;img src=x onerror=&quot;alert(1)&quot;&gt;");
    expect(escapeHtml("ct/kWh & 'x'")).toBe("ct/kWh &amp; &#39;x&#39;");
    expect(escapeHtml(undefined)).toBe("");
  });
});

describe("analytics tooltip", () => {
  afterEach(() => vi.unstubAllGlobals());

  test("a price unit with markup is shown as text", () => {
    vi.stubGlobal("document", { createElement: () => ({ innerHTML: "" }) });
    const hass = {
      language: "en",
      locale: { language: "en", number_format: "language", time_format: "24" },
      config: { unit_system: { temperature: "°C" }, time_zone: "UTC" },
    } as unknown as HomeAssistant;
    const ts = 1_800_000_000;
    const points = [{ ts, price: 0.3 } as unknown as AnalyticsDataPoint];
    const options = buildChartOptions([20], points, {
      hass,
      language: "en",
      chartAnchor: ts * 1000,
      rangeStart: ts * 1000 - 3600_000,
      rangeEnd: ts * 1000,
      panels: ["price"],
      priceUnit: EVIL,
    }) as { tooltip: { formatter: (p: unknown) => { innerHTML: string } } };
    const el = options.tooltip.formatter([
      { seriesName: EVIL, color: "", value: [ts * 1000, 0.3], seriesId: "price" },
    ]);
    expect(el.innerHTML).not.toContain("<img");
    expect(el.innerHTML).toContain("&lt;img");
  });
});
