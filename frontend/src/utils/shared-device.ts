import type {
  DeviceConfig,
  HassArea,
  HomeAssistant,
  RoomConfig,
  RoomMode,
  SharedDevice,
  SharedDeviceRoom,
} from "../types";
import { localize, type TranslationKey } from "./localize";
import { formatTempLocale, tempUnit } from "./temperature";
import { getEntitiesForArea, type RoomHint } from "./room-state";

/** `rooms/list` names areas by id; the hints need what the user calls them. */
export function withRoomNames(
  devices: readonly SharedDevice[],
  nameOf: (areaId: string) => string,
): SharedDevice[] {
  return devices.map((d) => ({
    ...d,
    rooms: d.rooms.map((r) => ({ ...r, name: nameOf(r.area_id) })),
  }));
}

function nameIn(device: SharedDevice, areaId: string | null): string {
  const room = device.rooms.find((r) => r.area_id === areaId);
  return room?.name ?? "";
}

/**
 * Why a room gets something else from its shared device than it wants: heated for another room,
 * or waiting. Null as long as the device does what the room wants. *shown*: the mode the room
 * shows; behind a closed damper or valve nothing arrives, however long the device runs.
 */
export function sharedDeviceHint(
  devices: readonly SharedDevice[] | undefined,
  areaId: string,
  shown: RoomMode,
): RoomHint | null {
  for (const device of devices ?? []) {
    const own = device.rooms.find((r) => r.area_id === areaId);
    if (!own) continue;
    const hint =
      device.mode === "idle"
        ? waitingHint(device, own)
        : device.mode === shown
          ? runningForOthersHint(device, own)
          : null;
    if (hint) return hint;
  }
  return null;
}

function runningForOthersHint(device: SharedDevice, own: SharedDeviceRoom): RoomHint | null {
  if (own.mode === device.mode || device.lead === own.area_id) return null;
  const room = nameIn(device, device.lead);
  if (!room) return null;
  const cooling = device.mode === "cooling";
  return {
    id: "shared_device",
    icon: cooling ? "mdi:snowflake" : "mdi:fire",
    severity: "info",
    key: cooling ? "card.hint.shared_cooling" : "card.hint.shared_heating",
    params: { room },
  };
}

function waitingHint(device: SharedDevice, own: SharedDeviceRoom): RoomHint | null {
  if (own.mode === "idle") return null;
  const wait = (key: TranslationKey, params?: Record<string, string>): RoomHint => ({
    id: "shared_device",
    icon: "mdi:timer-sand",
    severity: "info",
    key,
    params,
  });
  switch (device.reason) {
    case "held_back": {
      // The other direction is held back, by a room nobody names
      if (device.blocked_mode && own.mode !== device.blocked_mode) return null;
      const room = nameIn(device, device.blocker);
      if (!room || device.blocker === own.area_id) return null;
      return wait(
        device.blocked_mode === "cooling"
          ? "card.hint.shared_too_cold"
          : "card.hint.shared_too_warm",
        { room },
      );
    }
    case "changeover":
      return wait("card.hint.shared_changeover");
    case "min_off":
      return wait("card.hint.shared_pause");
    case "damper":
      return wait("card.hint.shared_damper");
    default:
      return null;
  }
}

/** What a shared device is doing right now or waits for, as a sentence; `room` = area id. */
export function sharedDeviceStatus(
  live: SharedDevice | undefined,
  controlling: number,
): { key: TranslationKey; room?: string } {
  if (controlling < 2) return { key: "shared.status_one_room" };
  if (!live) return { key: "shared.status_pending" };
  if (live.reason === "self_regulated") return { key: "shared.status_self" };
  if (live.mode !== "idle") {
    const cooling = live.mode === "cooling";
    if (!live.lead) return { key: cooling ? "shared.status_cooling" : "shared.status_heating" };
    return {
      key: cooling ? "shared.status_cooling_for" : "shared.status_heating_for",
      room: live.lead,
    };
  }
  if (live.circulating) return { key: "shared.status_circulating" };
  switch (live.reason) {
    case "held_back":
      if (!live.blocker) break;
      return {
        key: live.blocked_mode === "cooling" ? "shared.status_too_cold" : "shared.status_too_warm",
        room: live.blocker,
      };
    case "changeover":
      return { key: "shared.status_changeover" };
    case "min_off":
      return { key: "shared.status_pause" };
    case "compressor":
      return { key: "shared.status_compressor" };
    case "damper":
      return { key: "shared.status_damper" };
    case "pending":
    case "no_vote":
      return { key: "shared.status_no_vote" };
  }
  return { key: "shared.status_idle" };
}

/** The same in two words, for a pill or a list row: "heizt für Küche", "ruht". */
export function sharedDeviceShort(live: SharedDevice): {
  key: TranslationKey;
  params?: Record<string, string>;
  tone: "heat" | "cool" | "default";
} {
  if (live.mode === "idle")
    return { key: live.circulating ? "devices.circulating" : "shared.idle", tone: "default" };
  const cooling = live.mode === "cooling";
  const room = nameIn(live, live.lead);
  const tone = cooling ? "cool" : "heat";
  if (!room) return { key: cooling ? "card.state.cooling" : "card.state.heating", tone };
  return { key: cooling ? "shared.cools_for" : "shared.heats_for", params: { room }, tone };
}

/** What a room asks its shared device for, as a word for the list of served rooms. */
export function sharedRoomState(device: SharedDevice, room: SharedDeviceRoom): TranslationKey {
  switch (room.abstain) {
    case "window":
      return "devices.shared_state_window";
    case "off":
      return "devices.shared_state_off";
    case "sensor":
    case "pending":
      return "devices.shared_state_sensor";
  }
  if (device.mode !== "idle" && device.lead === room.area_id)
    return device.mode === "cooling"
      ? "devices.shared_state_lead_cooling"
      : "devices.shared_state_lead_heating";
  if (room.mode === "heating") return "devices.shared_state_wants_heat";
  if (room.mode === "cooling") return "devices.shared_state_wants_cool";
  if (device.reason === "held_back" && device.blocker === room.area_id)
    return device.blocked_mode === "cooling"
      ? "devices.shared_state_too_cold"
      : "devices.shared_state_too_warm";
  return "devices.shared_state_content";
}

const usesDevice = (config: RoomConfig | null | undefined, entityId: string): boolean =>
  !!config?.devices?.some((d) => d.entity_id === entityId);

/** Rooms (area ids) besides *exceptArea* that have the device, by name. */
export function otherRoomsOf(
  entityId: string,
  rooms: Record<string, RoomConfig>,
  exceptArea: string,
  nameOf: (areaId: string) => string,
): string[] {
  return Object.keys(rooms)
    .filter((id) => id !== exceptArea && usesDevice(rooms[id], entityId))
    .sort((a, b) => nameOf(a).localeCompare(nameOf(b)));
}

/** Rooms that have a say in what their devices do; the others are not counted by the backend. */
export const controlsClimate = (config: RoomConfig | undefined): boolean =>
  !!config && !config.is_outdoor && config.climate_control_enabled !== false;

/** Rooms the device could serve as well, by name: every area without it but outdoor ones. */
export function roomsToOffer(
  entityId: string,
  areas: Record<string, HassArea>,
  rooms: Record<string, RoomConfig>,
  nameOf: (areaId: string) => string,
): string[] {
  return Object.keys(areas)
    .filter((id) => !rooms[id]?.is_outdoor && !usesDevice(rooms[id], entityId))
    .sort((a, b) => nameOf(a).localeCompare(nameOf(b)));
}

/** A climate device in the lists of several rooms, as stored. */
export interface EquipmentDevice {
  device: DeviceConfig;
  /** Area ids by name. */
  rooms: string[];
}

/** Every device that at least two rooms have, in the order of the rooms (#276). */
export function devicesOfSeveralRooms(
  rooms: Record<string, RoomConfig>,
  nameOf: (areaId: string) => string,
): EquipmentDevice[] {
  const found = new Map<string, EquipmentDevice>();
  for (const id of Object.keys(rooms).sort((a, b) => nameOf(a).localeCompare(nameOf(b)))) {
    for (const device of rooms[id].devices ?? []) {
      const entry = found.get(device.entity_id);
      if (entry) entry.rooms.push(id);
      else found.set(device.entity_id, { device, rooms: [id] });
    }
  }
  return [...found.values()].filter((e) => e.rooms.length > 1);
}

/**
 * The temperature sensor of an area: the one picked for it in Home Assistant, else the only one
 * in it. Empty when there is none or nobody can tell which.
 */
export function areaTemperatureSensor(area: HassArea, hass: HomeAssistant): string {
  const picked = area.temperature_entity_id;
  if (picked && hass.states[picked]) return picked;
  const found = getEntitiesForArea(area.area_id, hass.entities, hass.devices)
    .map((e) => e.entity_id)
    .filter(
      (id) =>
        id.startsWith("sensor.") &&
        !id.startsWith("sensor.roommind_") &&
        hass.states[id]?.attributes?.device_class === "temperature",
    );
  return found.length === 1 ? found[0] : "";
}

/** A sensor's state as Home Assistant shows it, empty while it has none. */
export function readingText(entityId: string, hass: HomeAssistant): string {
  const st = hass.states[entityId];
  if (!st || st.state === "unavailable" || st.state === "unknown") return "";
  return hass.formatEntityState?.(st) ?? st.state;
}

/** RoomMind's own climate entities cannot be a room's device. */
export function isOwnEntity(entityId: string, hass: HomeAssistant): boolean {
  const platform = hass.entities?.[entityId]?.platform;
  if (platform) return platform === "roommind";
  return entityId.substring(entityId.indexOf(".") + 1).startsWith("roommind_");
}

/** Mirrors DEFAULT_COMFORT_HEAT (const.py), what a room not set up yet starts with. */
const NEW_ROOM_TARGET = 21;

/** Said before a room is set up by adding a device to it: it heats from then on. */
export function newRoomText(hass: HomeAssistant): string {
  const temp = `${formatTempLocale(NEW_ROOM_TARGET, hass, 0, 1)}\u00a0${tempUnit(hass)}`;
  return localize("shared.new_room", hass.language, { temp });
}

/** What a room of a shared device gets as sensor when it is set up with it; "" = none found. */
export function sensorForRoom(
  areaId: string,
  rooms: Record<string, RoomConfig>,
  hass: HomeAssistant,
): string {
  const room = rooms[areaId];
  // A room running on its devices' own reading (Managed) keeps doing so
  if (room?.temperature_sensor || room?.devices?.length) return room.temperature_sensor ?? "";
  const area = hass.areas?.[areaId];
  return area ? areaTemperatureSensor(area, hass) : "";
}

/** An icon that fits a furnace as well: "ac" only says that the device moves air. */
export function sharedDeviceIcon(device: DeviceConfig, hass: HomeAssistant): string {
  const attrs = hass.states[device.entity_id]?.attributes;
  if (typeof attrs?.icon === "string" && attrs.icon) return attrs.icon;
  if (device.type === "trv") return "mdi:thermostat";
  return detectHeatMedium(attrs).sure ? "mdi:air-conditioner" : "mdi:hvac";
}

/** What a device heats with. Decides its type and the heat that is left after a run. */
export const HEAT_MEDIUMS = ["air", "radiator", "underfloor"] as const;
export type HeatMedium = (typeof HEAT_MEDIUMS)[number];

/** Empty for a thermostat nobody said more about. */
export function heatMediumOf(device: DeviceConfig): HeatMedium | "" {
  if (device.type === "ac") return "air";
  const system = device.heating_system_type;
  return system === "radiator" || system === "underfloor" ? system : "";
}

export function withHeatMedium(device: DeviceConfig, medium: HeatMedium): DeviceConfig {
  return medium === "air"
    ? { ...device, type: "ac", heating_system_type: "" }
    : { ...device, type: "trv", heating_system_type: medium };
}

/**
 * How a climate device heats, as far as it tells: one that cools does it with air, one with a fan
 * most likely (`sure: false`, the user is asked).
 */
export function detectHeatMedium(attributes: Record<string, unknown> | undefined): {
  medium: HeatMedium | "";
  sure: boolean;
} {
  const list = (key: string) => (attributes?.[key] ?? []) as unknown[];
  if (list("hvac_modes").some((m) => m === "cool" || m === "heat_cool"))
    return { medium: "air", sure: true };
  return { medium: list("fan_modes").length ? "air" : "", sure: false };
}

/** What changed from one device entry to the other, null for a key that went. */
export function deviceChanges(
  before: DeviceConfig,
  after: Partial<DeviceConfig>,
): Record<string, unknown> {
  const old = before as unknown as Record<string, unknown>;
  return Object.fromEntries(
    Object.entries(after)
      .filter(([key, value]) => JSON.stringify(value ?? null) !== JSON.stringify(old[key] ?? null))
      .map(([key, value]) => [key, value ?? null]),
  );
}

/** What a device has per room, everything else is one value for all (store.py `_ROOM_DEVICE_KEYS`). */
const ROOM_DEVICE_KEYS = ["role", "damper_entities"];

/** The rooms after `devices/update`: *changes* from `deviceChanges`, *exclude* undefined = as is. */
export function patchSharedDevice(
  rooms: Record<string, RoomConfig>,
  entityId: string,
  areaId: string,
  changes: Record<string, unknown>,
  exclude?: boolean,
): Record<string, RoomConfig> {
  const patched = { ...rooms };
  for (const [id, room] of Object.entries(rooms)) {
    if (!usesDevice(room, entityId)) continue;
    const own = Object.entries(changes).filter(
      ([key]) => id === areaId || !ROOM_DEVICE_KEYS.includes(key),
    );
    const merge = (d: DeviceConfig) =>
      Object.fromEntries(
        Object.entries({ ...d, ...Object.fromEntries(own) }).filter(([, v]) => v !== null),
      ) as unknown as DeviceConfig;
    const others = (room.valve_protection_exclude ?? []).filter((e) => e !== entityId);
    patched[id] = {
      ...room,
      devices: room.devices!.map((d) => (d.entity_id === entityId ? merge(d) : d)),
      ...(exclude === undefined
        ? {}
        : { valve_protection_exclude: exclude ? [...others, entityId] : others }),
    };
  }
  return patched;
}

/** The device as another room gets it: its settings are one per device, role and dampers are not. */
export function deviceForOtherRoom(device: DeviceConfig): DeviceConfig {
  const shared: DeviceConfig = { ...device, role: "auto" };
  delete shared.damper_entities;
  return shared;
}

/** Entities with a job in some room already; none of them can be a duct damper too. */
export function entitiesWithRole(rooms: Record<string, RoomConfig>): Set<string> {
  const taken = new Set<string>();
  for (const room of Object.values(rooms)) {
    for (const eid of room.covers ?? []) taken.add(eid);
    for (const eid of [
      room.ventilation_entity,
      room.dehumidifier_entity,
      room.humidifier_entity,
      room.room_fan_entity,
    ])
      if (eid) taken.add(eid);
  }
  return taken;
}

/** "Küche, Bad" or "Küche, Bad +2". */
export function shortList(names: readonly string[], max = 2): string {
  const rest = names.length - max;
  return rest > 0 ? `${names.slice(0, max).join(", ")} +${rest}` : names.join(", ");
}
