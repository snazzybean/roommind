import { describe, expect, test } from "vitest";
import type {
  DeviceConfig,
  HassArea,
  HomeAssistant,
  RoomConfig,
  SharedDevice,
  SharedDeviceRoom,
} from "../types";
import {
  controlsClimate,
  detectHeatMedium,
  deviceChanges,
  deviceForOtherRoom,
  devicesOfSeveralRooms,
  entitiesWithRole,
  heatMediumOf,
  isOwnEntity,
  otherRoomsOf,
  patchSharedDevice,
  roomsToOffer,
  sensorForRoom,
  sharedDeviceHint,
  sharedDeviceIcon,
  sharedDeviceShort,
  sharedDeviceStatus,
  sharedRoomState,
  shortList,
  withHeatMedium,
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
    expect(roomsToOffer("climate.furnace", areas, rooms, nameOf)).toEqual(["bath"]);
    expect(roomsToOffer("climate.other", areas, rooms, nameOf)).toEqual([
      "bath",
      "kitchen",
      "bedroom",
    ]);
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

  test("devices of several rooms, in the order of the rooms", () => {
    const own = { entity_id: "climate.split", type: "ac", role: "auto" } as DeviceConfig;
    const all = { ...rooms, bedroom: { ...rooms.bedroom, devices: [own, furnace] } };
    expect(devicesOfSeveralRooms(all, nameOf)).toEqual([
      { device: furnace, rooms: ["kitchen", "bedroom"] },
    ]);
  });

  test("a changed setting goes to every room, role and dampers stay where they were set", () => {
    const next = patchSharedDevice(
      rooms,
      "climate.furnace",
      "kitchen",
      { idle_action: "setback", damper_entities: ["cover.duct"] },
      true,
    );
    expect(next.kitchen.devices).toEqual([
      { ...furnace, idle_action: "setback", damper_entities: ["cover.duct"] },
    ]);
    expect(next.bedroom.devices).toEqual([{ ...furnace, idle_action: "setback" }]);
    expect(next.bedroom.valve_protection_exclude).toEqual(["climate.furnace"]);
    expect(next.garden).toBe(rooms.garden);
    // null takes a key away, without `exclude` the list stays
    const back = patchSharedDevice(next, "climate.furnace", "kitchen", { idle_action: null });
    expect(back.bedroom.devices).toEqual([furnace]);
    expect(back.bedroom.valve_protection_exclude).toEqual(["climate.furnace"]);
  });

  test("only what differs is sent, a removed key as null", () => {
    const before = { ...furnace, idle_action: "low", setpoint_offset: 1 } as DeviceConfig;
    expect(
      deviceChanges(before, { type: "trv", idle_action: undefined, setpoint_offset: 2 }),
    ).toEqual({ idle_action: null, setpoint_offset: 2 });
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

describe("what a shared device is doing", () => {
  const status = (over: Partial<SharedDevice>, controlling = 2) =>
    sharedDeviceStatus(device(over), controlling);

  test("the sentence of the editor", () => {
    expect(status({}, 1).key).toBe("shared.status_one_room");
    expect(sharedDeviceStatus(undefined, 2).key).toBe("shared.status_pending");
    expect(status({ mode: "heating", lead: "kitchen" })).toEqual({
      key: "shared.status_heating_for",
      room: "kitchen",
    });
    expect(status({ mode: "cooling" })).toEqual({ key: "shared.status_cooling" });
    expect(status({ reason: "held_back", blocker: "kitchen", blocked_mode: "heating" })).toEqual({
      key: "shared.status_too_warm",
      room: "kitchen",
    });
    for (const [reason, key] of [
      ["idle", "shared.status_idle"],
      ["held_back", "shared.status_idle"],
      ["min_off", "shared.status_pause"],
      ["changeover", "shared.status_changeover"],
      ["compressor", "shared.status_compressor"],
      ["damper", "shared.status_damper"],
      ["no_vote", "shared.status_no_vote"],
      ["pending", "shared.status_no_vote"],
      ["self_regulated", "shared.status_self"],
    ])
      expect(status({ reason }).key).toBe(key);
    expect(status({ circulating: true }).key).toBe("shared.status_circulating");
  });

  test("the short form of the pill", () => {
    expect(sharedDeviceShort(device({ mode: "heating", lead: "bedroom" }))).toEqual({
      key: "shared.heats_for",
      params: { room: "Schlafzimmer" },
      tone: "heat",
    });
    expect(sharedDeviceShort(device({ mode: "cooling" }))).toEqual({
      key: "card.state.cooling",
      tone: "cool",
    });
    expect(sharedDeviceShort(device())).toEqual({ key: "shared.idle", tone: "default" });
    expect(sharedDeviceShort(device({ circulating: true })).key).toBe("devices.circulating");
  });
});

describe("what it heats with", () => {
  const trv = { entity_id: "climate.x", type: "trv", role: "auto" } as DeviceConfig;

  test("cooling means air for sure, a fan only probably", () => {
    expect(detectHeatMedium({ hvac_modes: ["off", "cool"] })).toEqual({
      medium: "air",
      sure: true,
    });
    expect(detectHeatMedium({ hvac_modes: ["heat"], fan_modes: ["auto"] })).toEqual({
      medium: "air",
      sure: false,
    });
    expect(detectHeatMedium({ hvac_modes: ["heat"] })).toEqual({ medium: "", sure: false });
    expect(detectHeatMedium(undefined)).toEqual({ medium: "", sure: false });
  });

  test("stored as type and heating system", () => {
    expect(heatMediumOf(trv)).toBe("");
    for (const medium of ["air", "radiator", "underfloor"] as const)
      expect(heatMediumOf(withHeatMedium(trv, medium))).toBe(medium);
  });
});

describe("sensor and icon", () => {
  const hass = {
    states: {
      "sensor.bath": { state: "21", attributes: { device_class: "temperature" } },
      "sensor.hall_a": { state: "20", attributes: { device_class: "temperature" } },
      "sensor.hall_b": { state: "19", attributes: { device_class: "temperature" } },
      "climate.furnace": { state: "heat", attributes: { hvac_modes: ["heat"] } },
      "climate.split": { state: "cool", attributes: { hvac_modes: ["cool"] } },
      "climate.own_icon": { state: "heat", attributes: { icon: "mdi:fireplace" } },
    },
    areas: {
      bath: { area_id: "bath", name: "Bad" },
      hall: { area_id: "hall", name: "Flur" },
      picked: { area_id: "picked", name: "Büro", temperature_entity_id: "sensor.hall_b" },
    },
    entities: {
      "sensor.bath": { entity_id: "sensor.bath", area_id: "bath" },
      "sensor.hall_a": { entity_id: "sensor.hall_a", area_id: "hall" },
      "sensor.hall_b": { entity_id: "sensor.hall_b", area_id: "hall" },
      "climate.kitchen_climate": { entity_id: "climate.kitchen_climate", platform: "roommind" },
    },
    devices: {},
  } as unknown as HomeAssistant;
  const managed = { devices: [{ entity_id: "climate.x" }] } as unknown as RoomConfig;

  test("the area's only sensor or the one picked for it, never a guess", () => {
    expect(sensorForRoom("bath", {}, hass)).toBe("sensor.bath");
    expect(sensorForRoom("hall", {}, hass)).toBe("");
    expect(sensorForRoom("picked", {}, hass)).toBe("sensor.hall_b");
    const own = { bath: { temperature_sensor: "sensor.own" } as RoomConfig };
    expect(sensorForRoom("bath", own, hass)).toBe("sensor.own");
    // A room without sensor on purpose stays without
    expect(sensorForRoom("bath", { bath: managed }, hass)).toBe("");
  });

  test("own entities by platform, by name only without a registry entry", () => {
    expect(isOwnEntity("climate.kitchen_climate", hass)).toBe(true);
    expect(isOwnEntity("climate.roommind_kitchen", hass)).toBe(true);
    expect(isOwnEntity("climate.furnace", hass)).toBe(false);
  });

  test("a furnace gets no air conditioner's icon", () => {
    const icon = (entity_id: string, type: "ac" | "trv") =>
      sharedDeviceIcon({ entity_id, type } as DeviceConfig, hass);
    expect(icon("climate.furnace", "ac")).toBe("mdi:hvac");
    expect(icon("climate.split", "ac")).toBe("mdi:air-conditioner");
    expect(icon("climate.furnace", "trv")).toBe("mdi:thermostat");
    expect(icon("climate.own_icon", "ac")).toBe("mdi:fireplace");
  });
});
