import { describe, expect, test } from "vitest";
import type { DeviceConfig, HassArea, RoomConfig, SharedDevice, SharedDeviceRoom } from "../types";
import {
  controlsClimate,
  deviceForOtherRoom,
  entitiesWithRole,
  otherRoomsOf,
  roomsToOffer,
  sharedDeviceHint,
  sharedRoomState,
  shortList,
  withRoomNames,
} from "./shared-device";

const NAMES: Record<string, string> = { kitchen: "Küche", bedroom: "Schlafzimmer", bath: "Bad" };
const nameOf = (id: string) => NAMES[id] ?? id;

const vote = (area_id: string, over: Partial<SharedDeviceRoom> = {}): SharedDeviceRoom => ({
  area_id,
  mode: "idle",
  abstain: null,
  temp: 21,
  heat_target: 21,
  cool_target: null,
  opening: null,
  ...over,
});

const device = (over: Partial<SharedDevice> = {}): SharedDevice =>
  withRoomNames(
    [
      {
        entity_id: "climate.furnace",
        mode: "idle",
        reason: "idle",
        lead: null,
        blocker: null,
        circulating: false,
        rooms: [vote("kitchen"), vote("bedroom")],
        ...over,
      },
    ],
    nameOf,
  )[0];

describe("sharedDeviceHint", () => {
  test("a room heated along says for whom, the room it runs for says nothing", () => {
    const d = device({
      mode: "heating",
      reason: "demand",
      lead: "bedroom",
      rooms: [vote("kitchen"), vote("bedroom", { mode: "heating" })],
    });
    expect(sharedDeviceHint([d], "kitchen", "heating")).toMatchObject({
      key: "card.hint.shared_heating",
      params: { room: "Schlafzimmer" },
    });
    expect(sharedDeviceHint([d], "bedroom", "heating")).toBeNull();
    expect(sharedDeviceHint([{ ...d, mode: "cooling" }], "kitchen", "cooling")?.key).toBe(
      "card.hint.shared_cooling",
    );
  });

  test("nothing arrives behind a closed damper or valve, so nothing is said", () => {
    const d = device({
      mode: "heating",
      lead: "bedroom",
      rooms: [vote("kitchen"), vote("bedroom", { mode: "heating" })],
    });
    expect(sharedDeviceHint([d], "kitchen", "idle")).toBeNull();
    expect(sharedDeviceHint([d], "kitchen", "heating")).not.toBeNull();
  });

  test("a waiting room names the room that holds the device back", () => {
    const d = device({
      reason: "held_back",
      blocker: "kitchen",
      blocked_mode: "heating" as const,
      rooms: [vote("kitchen"), vote("bedroom", { mode: "heating" })],
    });
    expect(sharedDeviceHint([d], "bedroom", "idle")).toMatchObject({
      key: "card.hint.shared_too_warm",
      params: { room: "Küche" },
    });
    expect(sharedDeviceHint([d], "kitchen", "idle")).toBeNull();
    d.rooms[1].mode = "cooling";
    expect(sharedDeviceHint([d], "bedroom", "idle")).toBeNull();
    d.blocked_mode = "cooling";
    expect(sharedDeviceHint([d], "bedroom", "idle")?.key).toBe("card.hint.shared_too_cold");
  });

  test.each([
    ["changeover", "card.hint.shared_changeover"],
    ["min_off", "card.hint.shared_pause"],
    ["damper", "card.hint.shared_damper"],
  ])("a room waiting for %s says so", (reason, key) => {
    const rooms = [vote("kitchen"), vote("bedroom", { mode: "heating" })];
    expect(sharedDeviceHint([device({ reason, rooms })], "bedroom", "idle")?.key).toBe(key);
  });

  test("nothing for other rooms, quiet devices and reasons shown elsewhere", () => {
    const rooms = [vote("kitchen"), vote("bedroom", { mode: "heating" })];
    expect(sharedDeviceHint(undefined, "kitchen", "idle")).toBeNull();
    expect(sharedDeviceHint([device()], "bath", "idle")).toBeNull();
    expect(sharedDeviceHint([device()], "kitchen", "idle")).toBeNull();
    // The compressor protection has its own hint
    expect(
      sharedDeviceHint([device({ reason: "compressor", rooms })], "bedroom", "idle"),
    ).toBeNull();
  });
});

describe("sharedRoomState", () => {
  const state = (over: Partial<SharedDevice>, area: string) => {
    const d = device(over);
    return sharedRoomState(
      d,
      d.rooms.find((r) => r.area_id === area)!,
    );
  };

  test("a room without a say names the reason", () => {
    for (const [abstain, key] of [
      ["window", "devices.shared_state_window"],
      ["off", "devices.shared_state_off"],
      ["sensor", "devices.shared_state_sensor"],
      ["pending", "devices.shared_state_sensor"],
    ] as const)
      expect(state({ rooms: [vote("kitchen", { abstain })] }, "kitchen")).toBe(key);
  });

  test("lead, need, limit and rest", () => {
    const heating = {
      mode: "heating" as const,
      lead: "bedroom",
      rooms: [vote("kitchen", { mode: "heating" }), vote("bedroom", { mode: "heating" })],
    };
    expect(state(heating, "bedroom")).toBe("devices.shared_state_lead_heating");
    expect(state(heating, "kitchen")).toBe("devices.shared_state_wants_heat");
    const held = {
      reason: "held_back",
      blocker: "kitchen",
      blocked_mode: "heating" as const,
      rooms: [vote("kitchen"), vote("bedroom", { mode: "heating" })],
    };
    expect(state(held, "kitchen")).toBe("devices.shared_state_too_warm");
    expect(state({ ...held, blocked_mode: "cooling" }, "kitchen")).toBe(
      "devices.shared_state_too_cold",
    );
    expect(state({}, "kitchen")).toBe("devices.shared_state_content");
  });
});

describe("rooms of a device", () => {
  const furnace = { entity_id: "climate.furnace", type: "trv", role: "auto" } as DeviceConfig;
  const rooms = {
    kitchen: { area_id: "kitchen", devices: [furnace], covers: ["cover.blind"] },
    bedroom: { area_id: "bedroom", devices: [furnace], ventilation_entity: "switch.fan" },
    garden: { area_id: "garden", is_outdoor: true },
  } as unknown as Record<string, RoomConfig>;
  const areas = Object.fromEntries(
    ["kitchen", "bedroom", "bath", "garden"].map((id) => [id, { area_id: id, name: id }]),
  ) as unknown as Record<string, HassArea>;

  test("other rooms with the device and rooms to offer, by name, without outdoor areas", () => {
    expect(otherRoomsOf("climate.furnace", rooms, "kitchen", nameOf)).toEqual(["bedroom"]);
    expect(otherRoomsOf("climate.other", rooms, "kitchen", nameOf)).toEqual([]);
    const offered = () => roomsToOffer("climate.furnace", areas, rooms, "kitchen", nameOf);
    expect(offered()).toEqual(["bath", "bedroom"]);
    // One that has it already can be switched off here
    rooms.garden.devices = [furnace];
    expect(offered()).toEqual(["bath", "garden", "bedroom"]);
    delete (rooms.garden as Partial<RoomConfig>).devices;
  });

  test("rooms without climate control and outdoor areas have no say", () => {
    expect(controlsClimate(rooms.kitchen)).toBe(true);
    expect(controlsClimate({ ...rooms.kitchen, climate_control_enabled: false })).toBe(false);
    expect(controlsClimate(rooms.garden)).toBe(false);
    expect(controlsClimate(undefined)).toBe(false);
  });

  test("another room gets the device's settings but neither role nor dampers", () => {
    expect(
      deviceForOtherRoom({
        ...furnace,
        role: "primary",
        idle_action: "setback",
        damper_entities: ["cover.duct"],
      }),
    ).toEqual({ ...furnace, idle_action: "setback" });
  });

  test("entities with a job cannot be dampers", () => {
    expect([...entitiesWithRole(rooms)].sort()).toEqual(["cover.blind", "switch.fan"]);
  });

  test("short list of names", () => {
    expect(shortList([])).toBe("");
    expect(shortList(["Bad", "Flur"])).toBe("Bad, Flur");
    expect(shortList(["Bad", "Flur", "Küche", "Büro"])).toBe("Bad, Flur +2");
  });
});
