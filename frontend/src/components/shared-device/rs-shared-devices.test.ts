// @vitest-environment happy-dom
import { afterEach, describe, expect, test } from "vitest";
import "./rs-shared-devices";
import type { RsSharedDevices } from "./rs-shared-devices";
import type { DeviceConfig, HomeAssistant, RoomConfig } from "../../types";

afterEach(() => document.body.replaceChildren());

type Message = Record<string, unknown>;
interface Toast {
  message: string;
  action?: { action: () => void };
}

const ID = "climate.furnace";
const FURNACE = { entity_id: ID, type: "ac", role: "auto" } as DeviceConfig;
const IN_BEDROOM = {
  ...FURNACE,
  role: "secondary",
  damper_entities: ["cover.duct"],
} as DeviceConfig;
const NAMES = { kitchen: "Kitchen", bedroom: "Bedroom", bath: "Bath" };

const room = (area_id: string, devices: DeviceConfig[] = []) =>
  ({ area_id, devices, temperature_sensor: `sensor.${area_id}` }) as unknown as RoomConfig;

async function host(
  rooms: Record<string, RoomConfig>,
  answer: (msg: Message) => unknown = () => ({ changed: [], removed: [] }),
) {
  const sent: Message[] = [];
  const toasts: Toast[] = [];
  const el = document.createElement("rs-shared-devices") as RsSharedDevices;
  el.hass = {
    language: "en",
    states: {
      [ID]: { state: "heat", attributes: { friendly_name: "Furnace", hvac_modes: ["heat"] } },
      "sensor.bath_temp": { state: "20", attributes: { device_class: "temperature" } },
    },
    areas: Object.fromEntries(
      Object.entries(NAMES).map(([id, name]) => [id, { area_id: id, name }]),
    ),
    entities: { "sensor.bath_temp": { entity_id: "sensor.bath_temp", area_id: "bath" } },
    devices: {},
    config: { unit_system: { temperature: "°C" } },
    locale: {},
    callWS: async (msg: Message) => {
      sent.push(structuredClone(msg));
      return answer(msg);
    },
  } as unknown as HomeAssistant;
  el.rooms = rooms;
  el.coilDry = { enabled: false, minutes: 20, mode: "fan_only", fanMode: "low" };
  el.addEventListener("hass-notification", (e) => toasts.push((e as CustomEvent<Toast>).detail));
  document.body.append(el);
  await el.updateComplete;
  const editor = () => el.querySelector("rs-shared-device-editor");
  const creator = () => el.querySelector("rs-shared-device-create");
  const settled = async () => {
    for (let i = 0; i < 20; i++) await Promise.resolve();
    await el.updateComplete;
  };
  return {
    el,
    sent,
    toasts,
    editor,
    creator,
    settled,
    ask: async (type: string, detail: unknown, from: Element | null = editor()) => {
      from!.dispatchEvent(new CustomEvent(type, { detail }));
      await settled();
    },
  };
}

const three = () => ({
  kitchen: room("kitchen", [FURNACE]),
  bedroom: room("bedroom", [IN_BEDROOM]),
  bath: room("bath", [FURNACE]),
});

describe("the editor", () => {
  test("a room taken out comes back with its role and dampers", async () => {
    const removed = [{ area_id: "bedroom", device: IN_BEDROOM, valve_protection_exclude: false }];
    const h = await host(three(), () => ({ changed: ["bedroom"], removed }));
    h.el.edit(ID, "bedroom");
    await h.settled();
    await h.ask("rooms-remove", { areaIds: ["bedroom"] });
    expect(h.sent).toEqual([
      {
        type: "roommind/devices/rooms",
        entity_id: ID,
        rooms: [{ area_id: "bedroom", device: null }],
      },
    ]);
    expect(h.editor()).not.toBeNull();
    expect(h.toasts[0].message).toBe("Bedroom: “Furnace” removed");
    h.toasts[0].action!.action();
    await h.settled();
    expect(h.sent[1].rooms).toEqual(removed);
  });

  test("closes once only one room is left, and says whose device it is now", async () => {
    const h = await host({ kitchen: room("kitchen", [FURNACE]), bath: room("bath", [FURNACE]) });
    h.el.edit(ID);
    await h.settled();
    await h.ask("rooms-remove", { areaIds: ["bath"] });
    expect(h.editor()).toBeNull();
    expect(h.toasts[0].message).toContain("belongs to Kitchen");
  });

  test("a new room gets the device's settings and its area's sensor", async () => {
    const h = await host({
      kitchen: room("kitchen", [{ ...FURNACE, idle_action: "setback" }]),
      bedroom: room("bedroom", [{ ...IN_BEDROOM, idle_action: "setback" }]),
    });
    h.el.edit(ID);
    await h.settled();
    await h.ask("rooms-add", { areaIds: ["bath"] });
    expect(h.sent[0].rooms).toEqual([
      {
        area_id: "bath",
        device: { ...FURNACE, idle_action: "setback" },
        temperature_sensor: "sensor.bath_temp",
      },
    ]);
  });

  test("only what changed is sent; what did not change is not", async () => {
    const h = await host(three());
    h.el.edit(ID);
    await h.settled();
    await h.ask("device-patch", {
      areaId: "bedroom",
      changes: { damper_entities: undefined, type: "ac" },
    });
    await h.ask("device-patch", { areaId: "kitchen", changes: { type: "ac" } });
    expect(h.sent).toEqual([
      {
        type: "roommind/devices/update",
        entity_id: ID,
        area_id: "bedroom",
        changes: { damper_entities: null },
      },
    ]);
  });

  test("quick changes build on each other and go out one after the other", async () => {
    const release: (() => void)[] = [];
    const h = await host(three(), () => new Promise<void>((done) => release.push(done)));
    h.el.edit(ID);
    await h.settled();
    await h.ask("device-patch", { areaId: "kitchen", changes: { circulate: true } });
    await h.ask("device-patch", { areaId: "kitchen", changes: { damper_min_open: 30 } });
    expect(h.sent).toHaveLength(1);
    // Shown at once, although nothing is stored yet
    expect(h.editor()!.rooms.bath.devices![0]).toMatchObject({
      circulate: true,
      damper_min_open: 30,
    });
    release[0]();
    await h.settled();
    expect(h.sent).toHaveLength(2);
    release[1]();
    await h.settled();
    expect(h.editor()!.rooms).toBe(h.el.rooms);
  });

  test("a refused save shows the stored rooms again and the reason", async () => {
    const h = await host(three(), () => {
      throw Object.assign(new Error("no"), { code: "invalid_entity" });
    });
    h.el.edit(ID);
    await h.settled();
    await h.ask("rooms-remove", { areaIds: ["bath"] });
    expect(h.editor()!.served).toEqual(["bath", "bedroom", "kitchen"]);
    expect(h.editor()!.error).not.toBe("");
    expect(h.toasts).toEqual([]);
  });

  test("a device that becomes an air device leaves the valve protection list", async () => {
    const trv = { ...FURNACE, type: "trv" } as DeviceConfig;
    const excluded = { ...room("kitchen", [trv]), valve_protection_exclude: [ID] } as RoomConfig;
    const h = await host({ kitchen: excluded, bath: room("bath", [trv]) });
    h.el.edit(ID);
    await h.settled();
    await h.ask("device-patch", { areaId: "kitchen", changes: { type: "ac" } });
    expect(h.sent[0]).toMatchObject({ changes: { type: "ac" }, valve_protection_exclude: false });
  });
});

describe("setting one up", () => {
  test("all rooms in one call, then its editor", async () => {
    const h = await host({});
    // The panel loads the rooms again after a save
    h.el.refresh = async () => {
      h.el.rooms = three();
    };
    h.el.create(ID, "kitchen");
    await h.settled();
    const rooms = ["kitchen", "bath"].map((area_id) => ({ area_id, temperature_sensor: "" }));
    await h.ask("create", { device: FURNACE, rooms }, h.creator());
    expect(h.sent).toHaveLength(1);
    expect(h.sent[0]).toMatchObject({
      type: "roommind/devices/rooms",
      rooms: [
        { area_id: "kitchen", device: FURNACE },
        { area_id: "bath", device: FURNACE },
      ],
    });
    expect(h.creator()).toBeNull();
    expect(h.editor()).not.toBeNull();
    expect(h.toasts[0].message).toBe("“Furnace” now serves 3 rooms");
  });

  test("a refused one keeps the dialog with what was picked", async () => {
    const h = await host({}, () => {
      throw Object.assign(new Error("no"), { code: "invalid_entity" });
    });
    h.el.create(ID, "kitchen");
    await h.settled();
    await h.ask("create", { device: FURNACE, rooms: [{ area_id: "kitchen" }] }, h.creator());
    expect(h.creator()!.error).not.toBe("");
    expect(h.creator()!.busy).toBe(false);
    expect(h.toasts).toEqual([]);
  });

  test("a room joins and can be taken out again", async () => {
    const h = await host({
      kitchen: room("kitchen", [FURNACE]),
      bedroom: room("bedroom", [IN_BEDROOM]),
    });
    h.el.refresh = async () => {
      h.el.rooms = three();
    };
    await h.el.join(ID, "bath");
    await h.settled();
    expect(h.toasts[0].message).toBe("Bath now uses “Furnace” too");
    h.toasts[0].action!.action();
    await h.settled();
    // Not set up before: the undo leaves no room behind
    expect(h.sent.slice(1)).toEqual([
      {
        type: "roommind/devices/rooms",
        entity_id: ID,
        rooms: [{ area_id: "bath", device: null }],
      },
      { type: "roommind/rooms/delete", area_id: "bath" },
    ]);
  });

  test("the undo takes the sensor back that came with the device", async () => {
    const trv = { entity_id: "climate.own", type: "trv", role: "auto" } as DeviceConfig;
    const managed = { ...room("bath", [trv]), temperature_sensor: "" } as RoomConfig;
    const h = await host({ kitchen: room("kitchen", [FURNACE]), bath: managed });
    h.el.refresh = async () => {
      h.el.rooms = { ...h.el.rooms, bath: { ...managed, temperature_sensor: "sensor.bath_temp" } };
    };
    h.el.create(ID);
    await h.settled();
    const picked = { area_id: "bath", temperature_sensor: "sensor.bath_temp" };
    await h.ask("create", { device: FURNACE, rooms: [picked] }, h.creator());
    h.toasts[0].action!.action();
    await h.settled();
    expect(h.sent.slice(1)).toEqual([
      { type: "roommind/rooms/save", area_id: "bath", temperature_sensor: "" },
    ]);
  });

  test("the undo leaves what was set up in a new room since", async () => {
    const own = { entity_id: "climate.own", type: "trv", role: "auto" } as DeviceConfig;
    const h = await host({
      kitchen: room("kitchen", [FURNACE]),
      bedroom: room("bedroom", [IN_BEDROOM]),
    });
    let bath = room("bath", [FURNACE]);
    h.el.refresh = async () => {
      h.el.rooms = { ...three(), bath };
    };
    await h.el.join(ID, "bath");
    await h.settled();
    bath = room("bath", [FURNACE, own]);
    h.toasts[0].action!.action();
    await h.settled();
    expect(h.sent.slice(1).map((m) => m.type)).toEqual(["roommind/devices/rooms"]);
  });

  test("an undo that is refused says why", async () => {
    let broken = false;
    const h = await host({ kitchen: room("kitchen", [FURNACE]) }, () => {
      if (broken) throw Object.assign(new Error("no"), { code: "invalid_entity" });
      return { changed: [], removed: [] };
    });
    h.el.refresh = async () => {
      h.el.rooms = three();
    };
    await h.el.join(ID, "bath");
    await h.settled();
    broken = true;
    h.toasts[0].action!.action();
    await h.settled();
    expect(h.sent).toHaveLength(2);
    expect(h.toasts).toHaveLength(2);
    expect(h.toasts[1].message).not.toBe("");
  });

  test("joining a device nobody has any more says so", async () => {
    const h = await host({ kitchen: room("kitchen") });
    await h.el.join(ID, "bath");
    expect(h.sent).toEqual([]);
    expect(h.toasts[0].message).not.toBe("");
  });
});
