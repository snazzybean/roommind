import { describe, expect, it } from "vitest";
import {
  DEFAULT_HYBRID_MASTER,
  hybridForSave,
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
