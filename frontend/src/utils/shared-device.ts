import type {
  DeviceConfig,
  HassArea,
  RoomConfig,
  RoomMode,
  SharedDevice,
  SharedDeviceRoom,
} from "../types";
import type { TranslationKey } from "./localize";
import type { RoomHint } from "./room-state";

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

/** Rooms the device could serve as well, by name: every area but outdoor ones without it. */
export function roomsToOffer(
  entityId: string,
  areas: Record<string, HassArea>,
  rooms: Record<string, RoomConfig>,
  exceptArea: string,
  nameOf: (areaId: string) => string,
): string[] {
  return Object.keys(areas)
    .filter(
      (id) => id !== exceptArea && (!rooms[id]?.is_outdoor || usesDevice(rooms[id], entityId)),
    )
    .sort((a, b) => nameOf(a).localeCompare(nameOf(b)));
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
