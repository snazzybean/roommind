// @vitest-environment happy-dom
import { afterEach, expect, test } from "vitest";
import { RsDeviceSettings } from "./rs-device-settings";
import type { DeviceConfig, HomeAssistant } from "../types";

afterEach(() => document.body.replaceChildren());

const ZBT = ["number.he_heating_valve_position", "number.he_idle_valve_position"];

async function view(numbers: string[], device: Partial<DeviceConfig> = {}) {
  const el = new RsDeviceSettings();
  const entities = Object.fromEntries(
    ["climate.he", ...numbers].map((entity_id) => [entity_id, { entity_id, device_id: "d" }]),
  );
  el.hass = { language: "en", states: {}, entities, devices: {} } as unknown as HomeAssistant;
  el.device = { entity_id: "climate.he", type: "trv", ...device } as DeviceConfig;
  el.hasSensor = true;
  const patches: Partial<DeviceConfig>[] = [];
  el.addEventListener("device-patch", (e) => patches.push((e as CustomEvent).detail));
  document.body.append(el);
  await el.updateComplete;
  const toggle = [...el.shadowRoot!.querySelectorAll("rs-list-row")].find(
    (row) => (row as unknown as { heading?: string }).heading === "Direct valve control",
  );
  const pickers = [...el.shadowRoot!.querySelectorAll("ha-entity-picker")];
  return { toggle, pickers, patches };
}

const switchOn = (toggle: Element, on: boolean) =>
  toggle.dispatchEvent(new CustomEvent("toggle-changed", { detail: on }));

test("a heating/idle pair gets one switch that sets the idle mode", async () => {
  const { toggle, pickers, patches } = await view(ZBT);
  expect(pickers).toHaveLength(0);
  switchOn(toggle!, true);
  expect(patches[0]).toMatchObject({
    valve_opening_entity: ZBT[0],
    valve_closing_entity: ZBT[1],
    valve_closing_mode: "idle_opening",
  });
});

test("a configured heating/idle pair shows the switch, not the pickers", async () => {
  const { toggle, pickers } = await view(ZBT, {
    valve_opening_entity: ZBT[0],
    valve_closing_entity: ZBT[1],
    valve_closing_mode: "idle_opening",
  });
  expect(toggle).toBeDefined();
  expect(pickers).toHaveLength(0);
});

test("a heating/idle pair saved as closing degree keeps the pickers", async () => {
  const { toggle, pickers } = await view(ZBT, {
    valve_opening_entity: ZBT[0],
    valve_closing_entity: ZBT[1],
  });
  expect(toggle).toBeUndefined();
  expect(pickers).toHaveLength(2);
});

test("an opening/closing pair still switches to the closing degree", async () => {
  const numbers = ["number.he_valve_opening_degree", "number.he_valve_closing_degree"];
  const { toggle, patches } = await view(numbers);
  switchOn(toggle!, true);
  expect(patches[0]).toMatchObject({
    valve_opening_entity: numbers[0],
    valve_closing_entity: numbers[1],
  });
  expect(patches[0].valve_closing_mode).toBeUndefined();
});
