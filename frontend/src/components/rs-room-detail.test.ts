// @vitest-environment happy-dom
import { afterEach, expect, test } from "vitest";
import "./rs-room-detail";
import type { RsRoomDetail } from "./rs-room-detail";
import type { DeviceConfig, HassArea, HomeAssistant, RoomConfig } from "../types";

afterEach(() => document.body.replaceChildren());

type Message = Record<string, unknown>;
type Answer = (msg: Message) => unknown;
interface Toast {
  action: { action: () => void };
}

const FURNACE = { entity_id: "climate.furnace", type: "trv", role: "auto" } as DeviceConfig;
const IN_BEDROOM: DeviceConfig = {
  ...FURNACE,
  role: "secondary",
  damper_entities: ["cover.bedroom_duct"],
};
const AREAS = Object.fromEntries(
  ["kitchen", "bedroom"].map((id) => [id, { area_id: id, name: id }]),
) as unknown as Record<string, HassArea>;

const room = (area_id: string, devices: DeviceConfig[]) =>
  ({ area_id, devices, temperature_sensor: `sensor.${area_id}` }) as unknown as RoomConfig;

/** The kitchen's page; every WS message is recorded, `answer` may throw or return a result. */
async function kitchenPage(bedroom: DeviceConfig[], answer: Answer = () => ({ removed: null })) {
  const sent: Message[] = [];
  const toasts: Toast[] = [];
  const el = document.createElement("rs-room-detail") as RsRoomDetail;
  const rooms = { kitchen: room("kitchen", [FURNACE]), bedroom: room("bedroom", bedroom) };
  el.hass = {
    language: "en",
    states: {},
    areas: AREAS,
    entities: {},
    devices: {},
    config: { unit_system: { temperature: "°C" } },
    locale: {},
    callWS: async (msg: Message) => {
      sent.push(structuredClone(msg));
      return answer(msg);
    },
  } as unknown as HomeAssistant;
  Object.assign(el, { rooms, config: rooms.kitchen, area: AREAS.kitchen });
  el.addEventListener("hass-notification", (e) => toasts.push((e as CustomEvent<Toast>).detail));
  document.body.append(el);
  await el.updateComplete;
  const page = el as unknown as {
    _onDeviceRoomChanged(e: CustomEvent): void;
    _onDeviceChanged(e: CustomEvent): void;
    _servedRooms(): Record<string, RoomConfig>;
    _otherRoomQueue: Promise<void>;
    _error: string;
  };
  return {
    el,
    page,
    sent,
    toasts,
    toggle: (enabled: boolean) =>
      page._onDeviceRoomChanged(
        new CustomEvent("device-room-changed", {
          detail: { entityId: FURNACE.entity_id, areaId: "bedroom", enabled },
        }),
      ),
    change: (device: Partial<DeviceConfig>) =>
      page._onDeviceChanged(
        new CustomEvent("device-changed", { detail: { devices: [{ ...FURNACE, ...device }] } }),
      ),
    bedroomHasIt: () => !!page._servedRooms().bedroom.devices?.length,
  };
}

const removal: Answer = (msg) =>
  msg.device === null
    ? { removed: IN_BEDROOM, valve_protection_exclude: true }
    : { removed: null, valve_protection_exclude: false };

test("switching a room off and on again brings its dampers and role back", async () => {
  const { page, sent, toggle, bedroomHasIt } = await kitchenPage([IN_BEDROOM], removal);
  toggle(false);
  expect(bedroomHasIt()).toBe(false);
  await page._otherRoomQueue;
  toggle(true);
  expect(bedroomHasIt()).toBe(true);
  await page._otherRoomQueue;
  const msg = { type: "roommind/rooms/device", area_id: "bedroom", entity_id: FURNACE.entity_id };
  expect(sent).toEqual([
    { ...msg, device: null },
    { ...msg, device: IN_BEDROOM, valve_protection_exclude: true },
  ]);
});

test("switching on again before the answer still brings them back", async () => {
  const { page, sent, toggle } = await kitchenPage([IN_BEDROOM], removal);
  toggle(false);
  toggle(true);
  await page._otherRoomQueue;
  expect(sent[1]).toMatchObject({ device: IN_BEDROOM, valve_protection_exclude: true });
});

test("leaving the page before the answer still offers the undo", async () => {
  const app = document.createElement("home-assistant");
  const toasts: Toast[] = [];
  app.addEventListener("hass-notification", (e) => toasts.push((e as CustomEvent<Toast>).detail));
  document.body.append(app);
  const { el, page, sent, toggle } = await kitchenPage([IN_BEDROOM], removal);
  toggle(false);
  el.remove();
  await page._otherRoomQueue;
  toasts[0].action.action();
  expect(sent[1]).toMatchObject({ device: IN_BEDROOM });
});

test("undo after leaving the page only puts the one device back", async () => {
  const { el, page, sent, toasts, toggle } = await kitchenPage([IN_BEDROOM], removal);
  toggle(false);
  await page._otherRoomQueue;
  expect(toasts).toHaveLength(1);
  el.remove();
  toasts[0].action.action();
  expect(sent[sent.length - 1]).toMatchObject({
    type: "roommind/rooms/device",
    device: IN_BEDROOM,
  });
});

test("a pending change of this room goes first, quick switches in the order they were made", async () => {
  const { page, sent, toggle, change } = await kitchenPage([]);
  change({ idle_action: "low" });
  toggle(true);
  toggle(false);
  await page._otherRoomQueue;
  expect(sent.map((m) => [m.type, m.area_id, m.device === null])).toEqual([
    ["roommind/rooms/save", "kitchen", false],
    ["roommind/rooms/device", "bedroom", false],
    ["roommind/rooms/device", "bedroom", true],
  ]);
});

test("nothing goes to the other room while this one cannot be saved, and the error stays", async () => {
  let broken = true;
  const { page, sent, toggle, change, bedroomHasIt } = await kitchenPage([], (msg) => {
    if (broken && msg.type === "roommind/rooms/save")
      throw Object.assign(new Error("no"), { code: "invalid_entity" });
    return { removed: null };
  });
  change({ damper_entities: ["cover.blind"] });
  toggle(true);
  await page._otherRoomQueue;
  expect(sent.every((m) => m.type === "roommind/rooms/save")).toBe(true);
  expect(page._error).not.toBe("");
  expect(bedroomHasIt()).toBe(false);

  broken = false;
  toggle(true);
  await page._otherRoomQueue;
  expect(sent[sent.length - 1]).toMatchObject({
    type: "roommind/rooms/device",
    area_id: "bedroom",
  });
  expect(page._error).toBe("");
});
