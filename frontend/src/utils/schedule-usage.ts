import type { RoomConfig } from "../types";
import { localize } from "./localize";

export type ScheduleKind = "climate" | "cover" | "heat_source";

/** Rooms (area ids) using a schedule helper, for the temperature and for the covers. */
export function scheduleUsage(
  rooms: Record<string, RoomConfig>,
  entityId: string,
): Record<ScheduleKind, string[]> {
  const uses = (list: { entity_id: string }[] | undefined) =>
    (list ?? []).some((s) => s.entity_id === entityId);
  const all = Object.values(rooms);
  return {
    climate: all.filter((r) => uses(r.schedules)).map((r) => r.area_id),
    cover: all.filter((r) => uses(r.cover_schedules)).map((r) => r.area_id),
    heat_source: all.filter((r) => uses(r.heat_source_schedules)).map((r) => r.area_id),
  };
}

/**
 * Where a helper is used, seen from a list of `kind`: "Küche, Bad · Rollläden: Wohnzimmer".
 * With `exceptRoom` (a room's own dialog) that room is left out of its own kind and the rest
 * reads "Auch in Küche, Bad". Empty when nobody else uses it.
 */
export function usageText(
  rooms: Record<string, RoomConfig>,
  entityId: string,
  kind: ScheduleKind,
  nameOf: (areaId: string) => string,
  language: string,
  exceptRoom = "",
): string {
  const usage = scheduleUsage(rooms, entityId);
  const others = (["climate", "cover", "heat_source"] as const).filter(
    (candidate) => candidate !== kind,
  );
  const same = usage[kind].filter((id) => id !== exceptRoom).map(nameOf);
  const parts: string[] = [];
  if (same.length) {
    parts.push(
      exceptRoom
        ? localize("schedules.also_in", language, { rooms: same.join(", ") })
        : same.join(", "),
    );
  }
  const labels = {
    climate: "schedules.temperature_in",
    cover: "schedules.covers_in",
    heat_source: "schedules.heat_sources_in",
  } as const;
  for (const other of others) {
    const elsewhere = usage[other].map(nameOf);
    if (elsewhere.length) {
      parts.push(localize(labels[other], language, { rooms: elsewhere.join(", ") }));
    }
  }
  return parts.join(" · ");
}

/** Name of a room as the panel shows it. */
export function roomNameOf(
  rooms: Record<string, RoomConfig>,
  areas: Record<string, { name: string }> | undefined,
): (areaId: string) => string {
  return (id) => rooms[id]?.display_name || areas?.[id]?.name || id;
}
