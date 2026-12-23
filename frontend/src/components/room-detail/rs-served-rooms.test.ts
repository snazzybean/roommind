// @vitest-environment happy-dom
import { afterEach, expect, test } from "vitest";
import { RsServedRooms } from "./rs-served-rooms";
import type { DeviceConfig, HassArea, HomeAssistant, RoomConfig } from "../../types";

afterEach(() => document.body.replaceChildren());

const FURNACE = { entity_id: "climate.furnace", type: "trv", role: "auto" } as DeviceConfig;
const AREAS = Object.fromEntries(
  ["kitchen", "bedroom", "guest"].map((id) => [id, { area_id: id, name: id }]),
) as unknown as Record<string, HassArea>;

async function show(bedroom: Partial<RoomConfig>, choosing = false) {
  const room = (area_id: string) => ({
    area_id,
    devices: [FURNACE],
    temperature_sensor: "sensor.x",
  });
  const el = new RsServedRooms();
  el.hass = {
    language: "en",
    states: {
      "climate.furnace": { state: "off", attributes: { hvac_modes: ["heat", "fan_only"] } },
    },
    areas: AREAS,
    config: { unit_system: { temperature: "°C" } },
  } as unknown as HomeAssistant;
  el.area = AREAS.kitchen;
  el.device = FURNACE;
  el.rooms = {
    kitchen: room("kitchen"),
    bedroom: { ...room("bedroom"), ...bedroom },
  } as unknown as Record<string, RoomConfig>;
  if (choosing) (el as unknown as { _choosing: boolean })._choosing = true;
  document.body.append(el);
  await el.updateComplete;
  const rows = [...el.renderRoot.querySelectorAll("rs-list-row")];
  return {
    text: (name: string) => rows.find((r) => r.heading === name)?.secondary,
    damperGroup: el.renderRoot.querySelectorAll(".group").length > 1,
  };
}

test("fan and dampers show once two rooms have a say", async () => {
  expect((await show({})).damperGroup).toBe(true);
});

test.each([
  [{ climate_control_enabled: false }, "Climate control off, has no say"],
  [{ is_outdoor: true }, "Outdoor area, has no say"],
])("a room that is not counted says so", async (config, text) => {
  const page = await show(config);
  expect(page.text("bedroom")).toBe(text);
  expect(page.damperGroup).toBe(false);
});

test("an area that is no room yet says what it starts with", async () => {
  expect((await show({}, true)).text("guest")).toContain("21\u00a0°C");
});
