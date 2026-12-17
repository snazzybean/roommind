import { describe, expect, it } from "vitest";
import {
  buildHybridLines,
  dayColumns,
  hybridHistoryIds,
  hybridSensorIds,
} from "./hybrid-analytics";

describe("buildHybridLines", () => {
  const ids = {
    master: "climate.master",
    ...hybridSensorIds("roommind_hybrid"),
    compare: "sensor.compare",
  };

  it("reads the master's attributes, the sensors and the comparison entity", () => {
    const lines = buildHybridLines(
      {
        "climate.master": [
          { s: "heat", a: { temperature: 19, current_temperature: 19.2 }, lu: 100 },
          { s: "heat", a: { temperature: 19.5, current_temperature: 19.4 }, lu: 160 },
        ],
        "sensor.roommind_hybrid_hybrid_master_target": [
          { s: "19.5", lu: 100 },
          { s: "unknown", lu: 200 },
        ],
        "sensor.roommind_hybrid_hybrid_master_basis": [{ s: "19.0", lu: 100 }],
        "sensor.compare": [{ s: "unavailable", lu: 100 }],
      },
      ids,
    );
    expect(lines.map((l) => l.key)).toEqual(["setpoint", "measured", "target", "basis"]);
    expect(lines[0].points).toEqual([
      [100000, 19],
      [160000, 19.5],
    ]);
    expect(lines[2].points).toEqual([
      [100000, 19.5],
      [200000, null],
    ]);
  });

  it("builds sensor ids from the domain", () => {
    expect(hybridSensorIds("roommind").status).toBe("sensor.roommind_hybrid_master_status");
  });
});

describe("Quatt lines", () => {
  it("puts supply on the water temperature axis and heat power on the power axis", () => {
    const ids = {
      master: "climate.master",
      ...hybridSensorIds("roommind_hybrid"),
      quatt: { supply_temp: "sensor.supply", heat_power: "sensor.hp_heat" },
    };
    expect(hybridHistoryIds(ids)).toEqual([
      "climate.master",
      ids.target,
      ids.basis,
      "sensor.supply",
      "sensor.hp_heat",
    ]);
    const lines = buildHybridLines(
      { "sensor.supply": [{ s: "38.5", lu: 100 }], "sensor.hp_heat": [{ s: "4200", lu: 100 }] },
      ids,
    );
    expect(lines.map((l) => [l.key, l.axis])).toEqual([
      ["supply", 2],
      ["heat_power", 1],
    ]);
  });
});

describe("dayColumns", () => {
  it("keeps the last days, oldest first, with gaps for unknown heat loss", () => {
    const history = [1, 2, 3].map((n) => ({
      date: `2026-12-0${n}`,
      w_per_k: n === 2 ? null : 150 + n,
      hp_kwh: 20 + n,
      boiler_kwh: n,
    }));
    expect(dayColumns(history, 2)).toEqual({
      dates: ["2026-12-02", "2026-12-03"],
      hp: [22, 23],
      boiler: [2, 3],
      elec: [null, null],
      wPerK: [null, 153],
    });
  });

  it("follows the selected period when it holds enough days", () => {
    const history = Array.from({ length: 9 }, (_, i) => ({
      date: `2026-12-0${i + 1}`,
      w_per_k: 150,
      hp_kwh: 20,
      boiler_kwh: 1,
      elec_kwh: 6,
    }));
    const at = (d: number) => new Date(2026, 11, d, 12).getTime();
    const week = dayColumns(history, 30, { start: at(3), end: at(6) });
    expect(week.dates).toEqual(["2026-12-03", "2026-12-04", "2026-12-05", "2026-12-06"]);
    expect(week.elec).toEqual([6, 6, 6, 6]);
    // A single day: too few finished days, so the last 30 days.
    expect(dayColumns(history, 30, { start: at(9), end: at(9) }).dates).toHaveLength(9);
  });
});
