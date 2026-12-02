import { describe, expect, it } from "vitest";
import { buildHybridLines, hybridSensorIds } from "./hybrid-analytics";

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
