import { describe, expect, it } from "vitest";
import {
  DEFAULT_HYBRID_MASTER,
  climateInSameArea,
  hybridForSave,
  hybridWrittenEntities,
  hybridWrittenFrom,
  setHybridSettings,
  usedHybridEntities,
  withHybridDefaults,
} from "./hybrid-master";

describe("withHybridDefaults", () => {
  it("starts in dry-run when nothing is stored", () => {
    expect(withHybridDefaults(undefined)).toEqual(DEFAULT_HYBRID_MASTER);
    expect(withHybridDefaults(undefined).dry_run).toBe(true);
  });

  it("keeps a stored dry_run off and fills nested defaults", () => {
    const cfg = withHybridDefaults({ enabled: true, escalation: { base_step: 0.3 } });
    expect(cfg.dry_run).toBe(false);
    expect(cfg.escalation.base_step).toBe(0.3);
    expect(cfg.escalation.boost_step).toBe(1);
    expect(cfg.economic_boost.gas_price_unit).toBe("eur_per_m3");
  });

  it("does not share arrays with the stored value", () => {
    const stored = { master_zone_trvs: ["climate.a"] };
    withHybridDefaults(stored).master_zone_trvs.push("climate.b");
    expect(stored.master_zone_trvs).toEqual(["climate.a"]);
  });
});

describe("usedHybridEntities / hybridForSave", () => {
  it("collects every entity in use and cleans empties for saving", () => {
    const cfg = withHybridDefaults({
      master_thermostat: "climate.master",
      master_zone_trvs: ["climate.living", ""],
      demand_groups: [{ name: "fast", delta: 0.3, trvs: ["climate.bed", ""] }],
      outdoor_temp_sensor: "",
    });
    expect([...usedHybridEntities(cfg)].sort()).toEqual(
      ["", "climate.bed", "climate.living", "climate.master"].sort(),
    );
    const out = hybridForSave(cfg);
    expect(out.master_zone_trvs).toEqual(["climate.living"]);
    expect(out.demand_groups[0].trvs).toEqual(["climate.bed"]);
    expect(out.outdoor_temp_sensor).toBeNull();
  });
});

describe("one controller per device", () => {
  it("lists master and zone TRVs only while enabled", () => {
    const raw = { enabled: true, master_thermostat: "climate.m", master_zone_trvs: ["climate.z"] };
    expect([...hybridWrittenFrom(raw)].sort()).toEqual(["climate.m", "climate.z"]);
    expect(hybridWrittenFrom({ ...raw, enabled: false }).size).toBe(0);
    setHybridSettings(raw);
    expect(hybridWrittenEntities().has("climate.z")).toBe(true);
    setHybridSettings(undefined);
    expect(hybridWrittenEntities().size).toBe(0);
  });

  it("finds climate entities in the master's area via entity or device", () => {
    const entities = {
      "climate.m": { area_id: "living" },
      "climate.a": { area_id: null, device_id: "d1" },
      "climate.b": { area_id: "bedroom" },
      "sensor.x": { area_id: "living" },
      "climate.roommind_living": { area_id: "living" },
    };
    const devices = { d1: { area_id: "living" } };
    expect(climateInSameArea("climate.m", entities, devices)).toEqual(["climate.a"]);
    expect(climateInSameArea("climate.none", entities, devices)).toEqual([]);
  });
});

describe("circulation", () => {
  it("keeps circulation TRVs; they may stay room devices", () => {
    const raw = { enabled: true, circulation: { trvs: ["climate.hall", ""] } };
    expect(withHybridDefaults(raw).circulation.open_delay_minutes).toBe(5);
    expect(withHybridDefaults(raw).circulation.min_open).toBe(2);
    expect(hybridForSave(withHybridDefaults(raw)).circulation.trvs).toEqual(["climate.hall"]);
    expect(hybridWrittenFrom(raw).has("climate.hall")).toBe(false);
  });
});

describe("room demand", () => {
  it("is on by default with a minimum heating power", () => {
    const cfg = withHybridDefaults({ enabled: true, room_demand: { exclude_rooms: ["living"] } });
    expect(cfg.room_demand).toEqual({
      enabled: true,
      min_power: 10,
      min_rooms: 1,
      min_total_power: 0,
      exclude_rooms: ["living"],
    });
    expect(withHybridDefaults({}).circulation.min_flow_lph).toBe(0);
    expect(withHybridDefaults({}).circulation.only_while_heating).toBe(true);
    expect(withHybridDefaults({}).circulation.open_setpoint).toBeNull();
  });
});
