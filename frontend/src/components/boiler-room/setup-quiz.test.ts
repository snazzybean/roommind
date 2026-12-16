import { describe, expect, it } from "vitest";
import {
  loadAnswers,
  quizDefaults,
  quizToPlant,
  quizToSchematic,
  setAnswer,
  visibleSteps,
} from "./setup-quiz";
import { normalizeSchematic } from "./schematic-model";

const keys = (a: ReturnType<typeof quizDefaults>) => visibleSteps(a).map((s) => s.key);

describe("setup quiz", () => {
  it("asks only what fits the heat source", () => {
    const gas = setAnswer(quizDefaults(), "body", "gas");
    expect(keys(gas)).not.toContain("feeder_side");
    expect(keys(gas)).not.toContain("return_protection");
    expect(keys(gas)).not.toContain("overheat");
    expect(keys(gas)).not.toContain("buffer_l");

    const pellet = quizDefaults("pellet");
    expect(keys(pellet)).toContain("feeder_side");
    expect(keys(pellet)).toContain("return_protection");
    expect(keys(pellet)).toContain("overheat");

    const manual = setAnswer(pellet, "body", "manual");
    expect(keys(manual)).toContain("solid_fuel");
    expect(keys(manual)).toContain("buffer_l");
  });

  it("keeps answers valid when the buffer goes away", () => {
    let a = quizDefaults("heat_pump");
    a = setAnswer(a, "dhw", "buffer_coil");
    a = setAnswer(a, "solar", "buffer");
    a = setAnswer(a, "separation", "none");
    expect(a.dhw).toBe("coil_tank");
    expect(a.solar).toBe("none");
  });

  it("new underfloor circuits are mixed by default", () => {
    const a = setAnswer(quizDefaults(), "circuits", ["radiators", "ufh"]);
    expect(a.mixed).toEqual(["ufh"]);
  });

  it("builds a drawing with only one pump unless a circuit is mixed", () => {
    let a = quizDefaults("pellet");
    a = setAnswer(a, "feeder_side", "right");
    a = setAnswer(a, "circuits", ["radiators", "ufh"]);
    a = setAnswer(a, "dhw_extras", ["circulation"]);
    a = setAnswer(a, "solar", "dhw");
    const s = quizToSchematic(a);
    expect(s.feeder_side).toBe("right");
    expect(s.boiler_pump).toBe("supply");
    expect(s.circuits.map((c) => [c.emitter, c.pump, c.mixing])).toEqual([
      ["radiators", "none", "none"],
      ["ufh", "supply", "valve3_motor"],
    ]);
    expect(s.dhw).toBe("dual_coil_tank"); // solar needs a second coil
    expect(s.dhw_circulation).toBe(true);
    expect(s.quiz?.body).toBe("pellet");
  });

  it("open gravity system with a manual boiler", () => {
    let a = setAnswer(quizDefaults(), "body", "manual");
    a = setAnswer(a, "solid_fuel", "wood");
    a = setAnswer(a, "boiler_pump", "gravity");
    const s = quizToSchematic(a);
    expect(s.expansion).toBe("open");
    expect(s.safety_cooling).toBe(false);
    expect(s.boiler_pump).toBe("none");
    expect(s.separation).toBe("buffer");
    expect(quizToPlant(a)).toMatchObject({
      plant_type: "wood_boiler",
      fuel_type: "wood",
      fuel_price: 600,
    });
  });

  it("re-running keeps rooms, entities and bindings", () => {
    const first = quizToSchematic(setAnswer(quizDefaults(), "circuits", ["radiators"]));
    first.circuits[0].rooms = ["salon"];
    first.circuits[0].entities = { pump: "switch.p" };
    first.bindings = { supply: "sensor.t" };
    const again = quizToSchematic(
      setAnswer(loadAnswers(first.quiz), "circuits", ["radiators", "ufh"]),
      first,
    );
    expect(again.circuits[0]).toMatchObject({ id: first.circuits[0].id, rooms: ["salon"] });
    expect(again.circuits[0].entities).toEqual({ pump: "switch.p" });
    expect(again.bindings.supply).toBe("sensor.t");
  });

  it("answers survive normalisation and bad stored data", () => {
    const s = normalizeSchematic(quizToSchematic(setAnswer(quizDefaults(), "body", "oil")));
    expect(loadAnswers(s.quiz).body).toBe("oil");
    expect(loadAnswers({ body: "gas", power_kw: "x", circuits: "nope" }).power_kw).toBe(20);
    expect(quizToPlant(loadAnswers(s.quiz))).toMatchObject({
      plant_type: "oil_boiler",
      fuel_type: "oil",
    });
  });
});
