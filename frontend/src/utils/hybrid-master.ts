/**
 * Fork extension: defaults and helpers for the Hybrid Master settings. The defaults mirror
 * hybrid_master/models.py; the backend fills in and validates everything again on save.
 */
import type { HybridMasterSettings } from "../types";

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
    master_zone_trvs: cfg.master_zone_trvs.filter((t) => t),
    demand_groups: cfg.demand_groups.map((g) => ({ ...g, trvs: g.trvs.filter((t) => t) })),
    economic_boost: {
      ...cfg.economic_boost,
      cop_sensor: ent(cfg.economic_boost.cop_sensor),
      electricity_price_sensor: ent(cfg.economic_boost.electricity_price_sensor),
      gas_price_sensor: ent(cfg.economic_boost.gas_price_sensor),
    },
  };
}
