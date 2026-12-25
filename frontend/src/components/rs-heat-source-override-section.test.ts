// @vitest-environment happy-dom
import { afterEach, expect, test } from "vitest";
import { RsHeatSourceOverrideSection } from "./rs-heat-source-override-section";
import type { HomeAssistant, RoomConfig } from "../types";

afterEach(() => document.body.replaceChildren());

function makeHass(): HomeAssistant {
  return {
    language: "en",
    states: {},
    config: { unit_system: { temperature: "°C" } },
    callWS: async () => ({}),
  } as unknown as HomeAssistant;
}

function makeConfig(overrides: Record<string, unknown> = {}): RoomConfig {
  return {
    area_id: "living",
    climate_mode: "auto",
    live: { mode: "heating" },
    ...overrides,
  } as unknown as RoomConfig;
}

test("shows schedule as the default choice and forces the chosen mode", async () => {
  const el = new RsHeatSourceOverrideSection();
  el.hass = makeHass();
  el.config = makeConfig();
  document.body.append(el);
  await el.updateComplete;

  const segmented = el.shadowRoot!.querySelector("rs-segmented")!;
  expect(segmented.value).toBe("schedule");
  expect(segmented.options.map((option: { value: string }) => option.value)).toEqual([
    "schedule",
    "auto",
    "ac",
    "radiators",
  ]);
});

test("selecting schedule while an override is active clears it", async () => {
  const calls: Record<string, unknown>[] = [];
  const el = new RsHeatSourceOverrideSection();
  el.hass = {
    ...makeHass(),
    callWS: async (message: Record<string, unknown>) => {
      calls.push(message);
      return {};
    },
  } as HomeAssistant;
  el.config = makeConfig({
    live: { mode: "heating", heat_source_override: "ac", heat_source_override_until: null },
  });
  document.body.append(el);
  await el.updateComplete;

  const segmented = el.shadowRoot!.querySelector("rs-segmented")!;
  segmented.dispatchEvent(
    new CustomEvent("value-changed", { detail: { value: "schedule" }, bubbles: true }),
  );
  await el.updateComplete;
  expect(calls).toEqual([{ type: "roommind/heat_source_override/clear", area_id: "living" }]);
});
