// @vitest-environment happy-dom
import { afterEach, expect, test } from "vitest";
import type { HassArea, HomeAssistant } from "../types";
import { RsSensorSection } from "./rs-sensor-section";
import { RsSettingsSensors } from "./settings/rs-settings-sensors";

afterEach(() => document.body.replaceChildren());

const hass = {
  language: "en",
  config: { unit_system: { temperature: "°C" } },
  states: {
    "sensor.room": {
      entity_id: "sensor.room",
      state: "69.62",
      attributes: { device_class: "temperature", unit_of_measurement: "°F" },
    },
  },
  entities: {},
  devices: {},
  areas: {},
} as unknown as HomeAssistant;

test("room sensor row shows a °F sensor in the °C of the setup", async () => {
  const el = new RsSensorSection();
  el.hass = hass;
  el.area = { area_id: "hall", name: "Hall" } as HassArea;
  el.temperatureSensor = "sensor.room";
  document.body.append(el);
  await el.updateComplete;
  const values = [...el.shadowRoot!.querySelectorAll("rs-list-row")].map((r) => r.value);
  expect(values).toContain("20.9\u00a0°C");
});

test("outdoor and flow sensor settings show a °F sensor in the °C of the setup", async () => {
  const el = new RsSettingsSensors();
  el.hass = hass;
  el.outdoorTempSensor = "sensor.room";
  el.flowTempSensor = "sensor.room";
  document.body.append(el);
  await el.updateComplete;
  const values = [...el.shadowRoot!.querySelectorAll(".current-value")].map((v) => v.textContent);
  expect(values).toHaveLength(2);
  for (const value of values) expect(value).toContain("20.9\u00a0°C");
});
