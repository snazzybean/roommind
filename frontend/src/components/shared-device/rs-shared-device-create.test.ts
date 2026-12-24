// @vitest-environment happy-dom
import { afterEach, expect, test } from "vitest";
import "./rs-shared-device-create";
import type { NewSharedDevice, RsSharedDeviceCreate } from "./rs-shared-device-create";
import type { DeviceConfig, HomeAssistant, RoomConfig } from "../../types";

afterEach(() => document.body.replaceChildren());

const HEATER = { state: "heat", attributes: { hvac_modes: ["off", "heat"] } };
const AIRCON = { state: "off", attributes: { hvac_modes: ["off", "cool"] } };

async function dialog(
  climate: Record<string, unknown>,
  { rooms = {}, areaId = "" }: { rooms?: Record<string, RoomConfig>; areaId?: string } = {},
) {
  const sensor = (state: string) => ({ state, attributes: { device_class: "temperature" } });
  const el = document.createElement("rs-shared-device-create") as RsSharedDeviceCreate;
  el.hass = {
    language: "en",
    states: { ...climate, "sensor.kitchen": sensor("20"), "sensor.bath": sensor("22") },
    areas: Object.fromEntries(
      ["kitchen", "bath", "hall", "garden"].map((id) => [id, { area_id: id, name: id }]),
    ),
    entities: Object.fromEntries(
      ["kitchen", "bath"].map((id) => [`sensor.${id}`, { entity_id: `sensor.${id}`, area_id: id }]),
    ),
    devices: {},
    config: { unit_system: { temperature: "°C" } },
    locale: {},
  } as unknown as HomeAssistant;
  el.rooms = { garden: { area_id: "garden", is_outdoor: true } as RoomConfig, ...rooms };
  el.areaId = areaId;
  const created: NewSharedDevice[] = [];
  el.addEventListener("create", (e) => created.push((e as CustomEvent<NewSharedDevice>).detail));
  document.body.append(el);
  await el.updateComplete;
  const root = el.renderRoot as ShadowRoot;
  const row = (name: string) =>
    [...root.querySelectorAll("rs-list-row")].find((r) => r.heading === name)!;
  return {
    root,
    created,
    row,
    foot: () => root.querySelector(".foot p")!.textContent.trim(),
    toggle: async (name: string, on = true) => {
      row(name).dispatchEvent(new CustomEvent("toggle-changed", { detail: on }));
      await el.updateComplete;
    },
    medium: async (value: string) => {
      root
        .querySelector("rs-segmented")!
        .dispatchEvent(new CustomEvent("value-changed", { detail: { value } }));
      await el.updateComplete;
    },
    done: async () => {
      root.querySelector<HTMLElement>(".foot ha-button")!.click();
      await el.updateComplete;
    },
  };
}

test("asks what a thermostat heats with and says what is missing", async () => {
  const d = await dialog({ "climate.furnace": HEATER });
  // The house's only device is picked already
  expect(d.root.querySelector("ha-entity-picker")).toBeNull();
  await d.done();
  expect(d.foot()).toBe("Say what it heats with.");
  await d.medium("underfloor");
  expect(d.foot()).toBe("Pick at least two rooms.");
  await d.toggle("bath");
  await d.toggle("kitchen");
  await d.done();
  expect(d.created).toHaveLength(1);
  expect(d.created[0]).toMatchObject({
    device: { entity_id: "climate.furnace", type: "trv", heating_system_type: "underfloor" },
    rooms: [
      { area_id: "bath", temperature_sensor: "sensor.bath" },
      { area_id: "kitchen", temperature_sensor: "sensor.kitchen" },
    ],
  });
});

test("an air conditioner is not asked, two devices are", async () => {
  const one = await dialog({ "climate.split": AIRCON }, { areaId: "kitchen" });
  expect(one.root.querySelector("rs-segmented")).toBeNull();
  expect(one.row("kitchen").checked).toBe(true);
  const two = await dialog({ "climate.split": AIRCON, "climate.furnace": HEATER });
  expect(two.root.querySelector("ha-entity-picker")).not.toBeNull();
  await two.done();
  expect(two.foot()).toBe("Pick the device first.");
});

test("rooms without a sensor stand apart, outdoor areas are not offered", async () => {
  const d = await dialog({ "climate.split": AIRCON });
  expect(d.row("garden")).toBeUndefined();
  const groups = [...d.root.querySelectorAll(".rows")].map((g) =>
    [...g.querySelectorAll("rs-list-row")].map((r) => r.heading),
  );
  expect(groups).toEqual([["bath", "kitchen"], ["hall"]]);
});

test("a device one room has keeps its settings and that room", async () => {
  const own = {
    entity_id: "climate.furnace",
    type: "trv",
    role: "primary",
    heating_system_type: "radiator",
    idle_action: "low",
  } as DeviceConfig;
  const d = await dialog(
    { "climate.furnace": HEATER },
    {
      rooms: {
        kitchen: {
          area_id: "kitchen",
          devices: [own],
          temperature_sensor: "sensor.kitchen",
        } as unknown as RoomConfig,
      },
    },
  );
  expect(d.root.querySelector("rs-segmented")).toBeNull();
  expect(d.row("kitchen")).toMatchObject({ checked: true, disabled: true });
  await d.toggle("bath");
  await d.done();
  expect(d.created[0].device).toMatchObject({ type: "trv", idle_action: "low" });
});

test("a sensor picked for the room that has the device is sent along", async () => {
  const own = { entity_id: "climate.furnace", type: "trv", role: "auto" } as DeviceConfig;
  const d = await dialog(
    { "climate.furnace": HEATER },
    { rooms: { hall: { area_id: "hall", devices: [own] } as unknown as RoomConfig } },
  );
  await d.toggle("bath");
  d.root
    .querySelector("ha-entity-picker")!
    .dispatchEvent(new CustomEvent("value-changed", { detail: { value: "sensor.kitchen" } }));
  await d.done();
  expect(d.created[0].rooms).toEqual([
    { area_id: "hall", temperature_sensor: "sensor.kitchen" },
    { area_id: "bath", temperature_sensor: "sensor.bath" },
  ]);
});

test("an outdoor area that has the device does not count", async () => {
  const own = { entity_id: "climate.furnace", type: "trv", role: "auto" } as DeviceConfig;
  const garden = { area_id: "garden", is_outdoor: true, devices: [own] } as unknown as RoomConfig;
  const d = await dialog({ "climate.furnace": HEATER }, { rooms: { garden } });
  await d.toggle("bath");
  expect(d.foot()).toBe("Pick at least two rooms.");
});
