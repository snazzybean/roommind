import { describe, expect, test } from "vitest";
import type { DeviceConfig, RoomConfig } from "../types";
import {
  joinPreheatSides,
  preheatSides,
  roomPreheatSides,
  type PreheatRoom,
} from "./preheat-sides";

const trv = (heating_system_type = "radiator"): DeviceConfig =>
  ({ entity_id: "climate.trv", type: "trv", role: "auto", heating_system_type }) as DeviceConfig;
const ac: DeviceConfig = { entity_id: "climate.ac", type: "ac", role: "auto" } as DeviceConfig;

const room = (over: Partial<PreheatRoom> = {}): PreheatRoom => ({
  controlMode: "mpc",
  tempSensor: "sensor.t",
  startsEarly: true,
  climateMode: "auto",
  devices: [trv()],
  heatSourceOrchestration: false,
  ...over,
});

describe("preheatSides", () => {
  test("radiator room pre-heats, an AC adds pre-cooling", () => {
    expect(preheatSides(room())).toBe("heat");
    expect(preheatSides(room({ devices: [trv(), ac] }))).toBe("both");
    expect(preheatSides(room({ devices: [ac], climateMode: "cool_only" }))).toBe("cool");
    expect(preheatSides(room({ devices: [trv(), ac], climateMode: "heat_only" }))).toBe("heat");
  });

  test("no lead without MPC, room sensor or anything to start early for", () => {
    expect(preheatSides(room({ controlMode: "bangbang" }))).toBe("");
    expect(preheatSides(room({ tempSensor: "" }))).toBe("");
    expect(preheatSides(room({ startsEarly: false }))).toBe("");
  });

  test("underfloor heating only pre-heats through an orchestrated AC", () => {
    expect(preheatSides(room({ devices: [trv("underfloor")], climateMode: "heat_only" }))).toBe("");
    expect(
      preheatSides(
        room({
          devices: [trv("underfloor"), ac],
          climateMode: "heat_only",
          heatSourceOrchestration: true,
        }),
      ),
    ).toBe("heat");
  });
});

describe("roomPreheatSides and joinPreheatSides", () => {
  test("a saved room using the schedule", () => {
    const config = {
      area_id: "a",
      temperature_sensor: "sensor.t",
      climate_mode: "auto",
      devices: [trv(), ac],
    } as unknown as RoomConfig;
    expect(roomPreheatSides(config, "mpc")).toBe("both");
    expect(roomPreheatSides(config, "bangbang")).toBe("");
  });

  test("rooms sharing a schedule add up their sides", () => {
    expect(joinPreheatSides([])).toBe("");
    expect(joinPreheatSides(["", "heat"])).toBe("heat");
    expect(joinPreheatSides(["heat", "cool"])).toBe("both");
    expect(joinPreheatSides(["", ""])).toBe("");
  });
});
