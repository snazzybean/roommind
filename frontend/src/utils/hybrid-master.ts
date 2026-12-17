/**
 * Fork extension: defaults and helpers for the Hybrid Master settings. The defaults mirror
 * hybrid_master/models.py; the backend fills in and validates everything again on save.
 */
import type { HybridMasterSettings, RoomConfig } from "../types";

export const DEFAULT_HYBRID_MASTER: HybridMasterSettings = {
  enabled: false,
  dry_run: true,
  system_mode: "hybrid_heat_pump",
  heat_pump_capacity_kw: 8,
  heat_source_driver: "quatt_cic",
  master_thermostat: null,
  presence_entity: null,
  outdoor_temp_sensor: null,
  season_sensor: null,
  compare_entity: null,
  master_zone_trvs: [],
  demand_groups: [],
  escalation: {
    min_secondary_target: 18,
    debounce_start_minutes: 5,
    debounce_stop_minutes: 5,
    presence_home_delay_minutes: 2,
    presence_away_delay_minutes: 5,
    base_step: 0.5,
    boost_step: 1,
    frost_temp_threshold: 0,
    frost_boost_delay_minutes: 30,
    winter_boost_delay_minutes: 90,
    max_offset_above_basis: 2,
    max_master_target: 22.5,
    target_mode: "basis_step",
    return_to_basis: true,
    max_room_target: 25,
    min_change_minutes: 5,
    max_master_writes_per_day: 0,
  },
  economic_boost: {
    enabled: false,
    min_cop_threshold: 2.5,
    cop_hysteresis: 0.2,
    max_economic_boost_target: null,
    cop_sensor: null,
    electricity_price_sensor: null,
    gas_price_sensor: null,
    gas_price_unit: "eur_per_m3",
    gas_kwh_per_m3: 9.77,
    boiler_efficiency: 0.95,
  },
  circulation: {
    trvs: [],
    open_delay_minutes: 5,
    close_delay_minutes: 5,
    min_open: 2,
    min_flow_lph: 0,
    only_while_heating: true,
    open_setpoint: null,
    prefer_cold_rooms: true,
  },
  room_demand: {
    enabled: true,
    min_power: 10,
    exclude_rooms: [],
    min_rooms: 1,
    min_total_power: 0,
  },
  radiators: [],
};

/** Stored (possibly partial or missing) settings merged over the defaults. */
export function withHybridDefaults(raw: unknown): HybridMasterSettings {
  const r = (raw && typeof raw === "object" ? raw : {}) as Partial<HybridMasterSettings>;
  // Nothing stored yet: a first switch-on starts in dry-run. Once stored, the stored value wins.
  const stored = Object.keys(r).length > 0;
  return {
    ...DEFAULT_HYBRID_MASTER,
    ...r,
    dry_run: stored ? (r.dry_run ?? false) : DEFAULT_HYBRID_MASTER.dry_run,
    master_zone_trvs: [...(r.master_zone_trvs ?? [])],
    demand_groups: (r.demand_groups ?? []).map((g) => ({ ...g, trvs: [...(g.trvs ?? [])] })),
    escalation: { ...DEFAULT_HYBRID_MASTER.escalation, ...(r.escalation ?? {}) },
    economic_boost: { ...DEFAULT_HYBRID_MASTER.economic_boost, ...(r.economic_boost ?? {}) },
    circulation: {
      ...DEFAULT_HYBRID_MASTER.circulation,
      ...(r.circulation ?? {}),
      trvs: [...(r.circulation?.trvs ?? [])],
    },
    room_demand: {
      ...DEFAULT_HYBRID_MASTER.room_demand,
      ...(r.room_demand ?? {}),
      exclude_rooms: [...(r.room_demand?.exclude_rooms ?? [])],
    },
    radiators: (r.radiators ?? []).map((rad) => ({ ...rad })),
  };
}

/** Every entity id this config already uses (master, master-zone TRVs, demand group TRVs). */
export function usedHybridEntities(cfg: HybridMasterSettings): Set<string> {
  const used = new Set<string>(cfg.master_zone_trvs);
  if (cfg.master_thermostat) used.add(cfg.master_thermostat);
  for (const g of cfg.demand_groups) for (const t of g.trvs) used.add(t);
  return used;
}

/** What goes to the backend: no empty entries, empty pickers as null. */
export function hybridForSave(cfg: HybridMasterSettings): HybridMasterSettings {
  const ent = (v: string | null) => (v ? v : null);
  return {
    ...cfg,
    master_thermostat: ent(cfg.master_thermostat),
    presence_entity: ent(cfg.presence_entity),
    outdoor_temp_sensor: ent(cfg.outdoor_temp_sensor),
    season_sensor: ent(cfg.season_sensor),
    compare_entity: ent(cfg.compare_entity),
    master_zone_trvs: cfg.master_zone_trvs.filter((t) => t),
    demand_groups: cfg.demand_groups.map((g) => ({ ...g, trvs: g.trvs.filter((t) => t) })),
    circulation: { ...cfg.circulation, trvs: cfg.circulation.trvs.filter((t) => t) },
    economic_boost: {
      ...cfg.economic_boost,
      cop_sensor: ent(cfg.economic_boost.cop_sensor),
      electricity_price_sensor: ent(cfg.economic_boost.electricity_price_sensor),
      gas_price_sensor: ent(cfg.economic_boost.gas_price_sensor),
    },
  };
}

// ---- one controller per device ------------------------------------------------------------
// Hybrid Master writes the master thermostat and the master-zone TRVs; a RoomMind room must not
// drive them as well (the backend refuses it too, hybrid_master/conflicts.py). Circulation TRVs
// may be room devices: while one is held open RoomMind leaves it alone. The room pages
// do not load the global settings, so this keeps a small cache of what Hybrid Master writes.

let written: ReadonlySet<string> = new Set();
let current: HybridMasterSettings = DEFAULT_HYBRID_MASTER;
let loading: Promise<void> | null = null;

/** Entities an enabled Hybrid Master writes to, from (partial) stored settings. */
export function hybridWrittenFrom(raw: unknown): Set<string> {
  const cfg = withHybridDefaults(raw);
  if (!cfg.enabled) return new Set();
  const ids = new Set(cfg.master_zone_trvs.filter((t) => t));
  if (cfg.master_thermostat) ids.add(cfg.master_thermostat);
  return ids;
}

/** Update the cache from settings the page already has (settings page load/save). */
export function setHybridSettings(raw: unknown): void {
  written = hybridWrittenFrom(raw);
  current = withHybridDefaults(raw);
}

/** Hybrid Master settings from the cache (defaults until loaded). */
export function hybridSettings(): HybridMasterSettings {
  return current;
}

/** Current cache; empty until `loadHybridWritten` or `setHybridSettings` ran. */
export function hybridWrittenEntities(): ReadonlySet<string> {
  return written;
}

/** Load the cache once per page load (shared by every caller). */
export function loadHybridWritten(hass: {
  callWS: <T>(msg: Record<string, unknown>) => Promise<T>;
}): Promise<void> {
  loading ??= hass
    .callWS<{ settings: { hybrid_master?: unknown } }>({ type: "roommind/settings/get" })
    .then((r) => setHybridSettings(r.settings?.hybrid_master))
    .catch((err: unknown) => {
      loading = null; // try again next time
      // eslint-disable-next-line no-console
      console.debug("[RoomMind Hybrid] settings:", err);
    });
  return loading;
}

/** Every entity a RoomMind room drives (mirrors hybrid_master/conflicts.py). */
export function roomDeviceEntities(rooms: Record<string, RoomConfig>): Set<string> {
  const ids = new Set<string>();
  for (const room of Object.values(rooms ?? {})) {
    for (const d of room.devices ?? []) if (d.entity_id) ids.add(d.entity_id);
    const legacy = room as { thermostats?: string[]; acs?: string[] };
    for (const e of [...(legacy.thermostats ?? []), ...(legacy.acs ?? [])]) if (e) ids.add(e);
  }
  return ids;
}

/** Climate entities in the same Home Assistant area as `entityId` (via entity or device area). */
export function climateInSameArea(
  entityId: string,
  entities: Record<string, { area_id?: string | null; device_id?: string | null }> | undefined,
  devices: Record<string, { area_id?: string | null }> | undefined,
): string[] {
  const areaOf = (id: string) => {
    const e = entities?.[id];
    if (!e) return null;
    return e.area_id ?? (e.device_id ? (devices?.[e.device_id]?.area_id ?? null) : null);
  };
  const area = areaOf(entityId);
  if (!area) return [];
  return Object.keys(entities ?? {})
    .filter(
      (id) => id !== entityId && id.startsWith("climate.") && !id.startsWith("climate.roommind"),
    )
    .filter((id) => areaOf(id) === area)
    .sort();
}
