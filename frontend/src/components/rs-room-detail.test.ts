// @vitest-environment happy-dom
import { afterEach, expect, onTestFinished, test, vi } from "vitest";
import "./rs-room-detail";
import type { RsRoomDetail } from "./rs-room-detail";
import type { DeviceConfig, HassArea, HomeAssistant, RoomConfig } from "../types";

afterEach(() => document.body.replaceChildren());

type Message = Record<string, unknown>;

const FURNACE = { entity_id: "climate.furnace", type: "trv", role: "auto" } as DeviceConfig;
const KITCHEN = {
  area_id: "kitchen",
  devices: [FURNACE],
  temperature_sensor: "sensor.kitchen",
} as unknown as RoomConfig;

/** The kitchen's page; every WS message and every request for the shared device is recorded. */
async function kitchenPage(answer: (msg: Message) => unknown = () => ({})) {
  const sent: Message[] = [];
  const asked: { detail: unknown; saved: number }[] = [];
  const el = document.createElement("rs-room-detail") as RsRoomDetail;
  el.hass = {
    language: "en",
    states: {},
    areas: { kitchen: { area_id: "kitchen", name: "Kitchen" } },
    entities: {},
    devices: {},
    config: { unit_system: { temperature: "°C" } },
    locale: {},
    callWS: async (msg: Message) => {
      sent.push(structuredClone(msg));
      return answer(msg);
    },
  } as unknown as HomeAssistant;
  Object.assign(el, {
    rooms: { kitchen: KITCHEN },
    config: KITCHEN,
    area: el.hass.areas.kitchen as HassArea,
  });
  el.addEventListener("open-shared-device", (e) =>
    asked.push({ detail: (e as CustomEvent).detail, saved: sent.length }),
  );
  document.body.append(el);
  await el.updateComplete;
  const page = el as unknown as {
    _onDeviceChanged(e: CustomEvent): void;
    _onSharedDeviceRequest(e: CustomEvent): Promise<void>;
    _devices: DeviceConfig[];
    _error: string;
  };
  return {
    el,
    page,
    sent,
    asked,
    change: (device: Partial<DeviceConfig>) =>
      page._onDeviceChanged(
        new CustomEvent("device-changed", { detail: { devices: [{ ...FURNACE, ...device }] } }),
      ),
    open: () =>
      page._onSharedDeviceRequest(
        new CustomEvent("open-shared-device", {
          detail: { entityId: FURNACE.entity_id, areaId: "kitchen" },
        }),
      ),
  };
}

test("the device's own editor opens once this room's pending change is saved", async () => {
  const { sent, asked, change, open } = await kitchenPage();
  change({ idle_action: "low" });
  await open();
  expect(sent.map((m) => m.type)).toEqual(["roommind/rooms/save"]);
  expect(asked).toEqual([{ detail: { entityId: FURNACE.entity_id, areaId: "kitchen" }, saved: 1 }]);
});

test("it stays shut while this room cannot be saved, and the error shows", async () => {
  let broken = true;
  const { page, sent, asked, change, open } = await kitchenPage(() => {
    if (broken) throw Object.assign(new Error("no"), { code: "invalid_entity" });
    return {};
  });
  change({ idle_action: "low" });
  await open();
  expect(asked).toEqual([]);
  expect(page._error).not.toBe("");
  broken = false;
  await open();
  expect(asked).toHaveLength(1);
  expect(sent[sent.length - 1]).toMatchObject({ devices: [{ idle_action: "low" }] });
});

test("what the device's editor saved replaces what this page saved before", async () => {
  const { el, page, change, open } = await kitchenPage();
  change({ idle_action: "low" });
  await open();
  const poll = async (idle_action: DeviceConfig["idle_action"]) => {
    el.config = { ...KITCHEN, devices: [{ ...FURNACE, idle_action }] };
    await el.updateComplete;
    return page._devices[0].idle_action;
  };
  // A poll read before the save must not bring the old value back
  expect(await poll("off")).toBe("low");
  el.takeOver(["devices"]);
  expect(await poll("setback")).toBe("setback");
});

test("a save waits for the device's editor and leaves what that stored alone", async () => {
  const { el, page, sent } = await kitchenPage();
  const split = { entity_id: "climate.split", type: "ac", role: "auto" } as DeviceConfig;
  el.config = { ...KITCHEN, devices: [FURNACE, split] };
  await el.updateComplete;
  let stored!: (rooms: Record<string, RoomConfig>) => void;
  el.settledRooms = () => new Promise((done) => (stored = done));
  // Own change with the furnace as this page still knows it
  page._onDeviceChanged(
    new CustomEvent("device-changed", {
      detail: { devices: [FURNACE, { ...split, idle_action: "fan_only" }] },
    }),
  );
  el.remove();
  document.body.append(el);
  await Promise.resolve();
  expect(sent).toEqual([]);
  const furnace = { ...FURNACE, idle_action: "setback" } as DeviceConfig;
  stored({ kitchen: { ...KITCHEN, devices: [furnace, split] } });
  await new Promise((done) => setTimeout(done));
  expect(sent[0].devices).toEqual([furnace, { ...split, idle_action: "fan_only" }]);
});

test("a poll with another device changed does not make the page send the old one", async () => {
  const { el, page, change } = await kitchenPage();
  const split = { entity_id: "climate.split", type: "ac", role: "auto" } as DeviceConfig;
  change({ idle_action: "low" });
  el.config = { ...KITCHEN, devices: [FURNACE, split] };
  await el.updateComplete;
  expect(page._devices).toEqual([{ ...FURNACE, idle_action: "low" }, split]);
});

test("a second change right after the first keeps it while the rooms are not read again yet", async () => {
  vi.useFakeTimers();
  onTestFinished(() => void vi.useRealTimers());
  const { el, page, sent } = await kitchenPage();
  const split = { entity_id: "climate.split", type: "ac", role: "auto" } as DeviceConfig;
  const old = { ...KITCHEN, devices: [FURNACE, split] };
  el.config = old;
  await el.updateComplete;
  el.settledRooms = async () => ({ kitchen: old });
  const save = async (devices: DeviceConfig[]) => {
    page._onDeviceChanged(new CustomEvent("device-changed", { detail: { devices } }));
    await vi.advanceTimersByTimeAsync(500);
  };
  const furnace = { ...FURNACE, idle_action: "setback" } as DeviceConfig;
  await save([furnace, split]);
  await save([furnace, { ...split, idle_action: "fan_only" }]);
  expect(sent[1].devices).toEqual([furnace, { ...split, idle_action: "fan_only" }]);
  await save([furnace]);
  expect(sent[2].devices).toEqual([furnace]);
});
