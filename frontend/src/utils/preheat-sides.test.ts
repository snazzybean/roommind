import { describe, expect, test } from "vitest";
import type { DeviceConfig, RoomConfig } from "../types";
import { acHeatingLocked } from "./device-utils";
import {
  joinPreheatSides,
  preheatSides,
  roomPreheat,
  roomPreheatSides,
  blockSliderPreheatLimit,
  priorityLeadCap,
  sliderPreheatLimit,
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
  acMinOutdoor: -15,
  outdoorHeatingMax: 22,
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

  test("an AC limit at the heating limit takes the heat side away from underfloor heating (#476)", () => {
    const ufh = room({
      devices: [trv("underfloor"), ac],
      climateMode: "auto",
      heatSourceOrchestration: true,
    });
    expect(preheatSides({ ...ufh, acMinOutdoor: 21 })).toBe("both");
    expect(preheatSides({ ...ufh, acMinOutdoor: 22 })).toBe("cool");
    expect(preheatSides({ ...ufh, acMinOutdoor: 22, outdoorHeatingMax: 25 })).toBe("both");
    // Radiators keep the heat side, whatever the AC does
    expect(preheatSides(room({ devices: [trv(), ac], acMinOutdoor: 30 }))).toBe("both");
  });
});

describe("acHeatingLocked", () => {
  const base = {
    devices: [trv(), ac],
    heatSourceOrchestration: true,
    tempSensor: "sensor.t",
    acMinOutdoor: 22,
    outdoorHeatingMax: 22,
  };

  test("only with orchestration, a thermostat and an AC limit at the heating limit", () => {
    expect(acHeatingLocked(base)).toBe(true);
    expect(acHeatingLocked({ ...base, acMinOutdoor: 21 })).toBe(false);
    expect(acHeatingLocked({ ...base, heatSourceOrchestration: false })).toBe(false);
    expect(acHeatingLocked({ ...base, tempSensor: "" })).toBe(false);
    expect(acHeatingLocked({ ...base, devices: [ac] })).toBe(false);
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
    expect(roomPreheatSides(config, "mpc", 22)).toBe("both");
    expect(roomPreheatSides(config, "bangbang", 22)).toBe("");
  });

  test("rooms sharing a schedule add up their sides", () => {
    expect(joinPreheatSides([])).toBe("");
    expect(joinPreheatSides(["", "heat"])).toBe("heat");
    expect(joinPreheatSides(["heat", "cool"])).toBe("both");
    expect(joinPreheatSides(["", ""])).toBe("");
  });
});

describe("roomPreheat", () => {
  test("rooms with only the switch stay on or off", () => {
    expect(roomPreheat(true, undefined)).toBe("on");
    expect(roomPreheat(true, null)).toBe("on");
    expect(roomPreheat(false, undefined)).toBe("off");
  });

  test("a lead limit while on, off wins over stored minutes", () => {
    expect(roomPreheat(true, 45)).toBe(45);
    expect(roomPreheat(false, 45)).toBe("off");
    expect(roomPreheat(true, 0)).toBe("on");
  });
});

describe("sliderPreheatLimit", () => {
  test("nothing to show from the default weight up", () => {
    expect(sliderPreheatLimit("on", 70)).toBeNull();
    expect(sliderPreheatLimit(30, 100)).toBeNull();
  });

  test("on: the slider's lead", () => {
    expect(sliderPreheatLimit("on", 35)).toBe(360);
    expect(sliderPreheatLimit("on", 0)).toBe(0);
  });

  test("minutes set on the room apply as set, the slider does not cap them", () => {
    expect(sliderPreheatLimit(45, 35)).toBeNull();
    expect(sliderPreheatLimit(480, 35)).toBeNull();
    expect(sliderPreheatLimit(120, 0)).toBeNull();
  });

  test("off: nothing to limit", () => {
    expect(sliderPreheatLimit("off", 10)).toBeNull();
  });
});

describe("blockSliderPreheatLimit", () => {
  test("a block's own choice as for a room", () => {
    expect(blockSliderPreheatLimit("on", ["off"], 35)).toBe(360);
    expect(blockSliderPreheatLimit(45, ["on"], 35)).toBeNull();
    expect(blockSliderPreheatLimit(480, ["on"], 35)).toBeNull();
    expect(blockSliderPreheatLimit("off", ["on"], 35)).toBeNull();
  });

  test("like the room: from the rooms' choices", () => {
    expect(blockSliderPreheatLimit("room", [45], 35)).toBeNull(); // the room's 45 min hold
    expect(blockSliderPreheatLimit("room", ["off"], 35)).toBeNull();
    expect(blockSliderPreheatLimit("room", ["on"], 35)).toBe(360);
    expect(blockSliderPreheatLimit("room", [480], 35)).toBeNull(); // minutes win over the slider
    expect(blockSliderPreheatLimit("room", ["off", 45, "on"], 35)).toBe(360); // caps one of them
    expect(blockSliderPreheatLimit("room", [], 35)).toBeNull();
  });
});

describe("priorityLeadCap", () => {
  test("the Priority slider's lead below its default, none from it up", () => {
    expect(priorityLeadCap(70)).toBeNull();
    expect(priorityLeadCap(100)).toBeNull();
    expect(priorityLeadCap(35)).toBe(360);
    expect(priorityLeadCap(0)).toBe(0);
  });
});
