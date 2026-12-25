import { describe, expect, test } from "vitest";
import {
  blockPreheat,
  withPreheat,
  dayTimes,
  copyDay,
  dayIsValid,
  emptyWeek,
  mergeWeeks,
  type ScheduleBlock,
  parseTime,
  parseWeek,
  serializeWeek,
  splitOverMidnight,
  withTemps,
  blockPosition,
  blockSource,
  withPosition,
  withPositions,
  withSource,
  withSources,
  hasPositions,
  createBlock,
  COVER_TEMPLATES,
  TEMPLATES,
  templateRanges,
  type Week,
} from "./schedule-week";

const both = { heat: true, cool: true };
const heatOnly = { heat: true, cool: false };
const coolOnly = { heat: false, cool: true };

describe("withTemps", () => {
  test("a changed side is written, the stored other side stays", () => {
    expect(withTemps({ heat_temperature: 21, cool_temperature: 26 }, { heat: 20 }, both)).toEqual({
      heat_temperature: 20,
      cool_temperature: 26,
    });
    expect(
      withTemps({ heat_temperature: 21, cool_temperature: 26 }, { heat: 22 }, heatOnly),
    ).toEqual({ heat_temperature: 22, cool_temperature: 26 });
  });

  test("a block with only heat does not get cool pinned to comfort", () => {
    expect(withTemps({ heat_temperature: 21 }, { heat: 20 }, both)).toEqual({
      heat_temperature: 20,
    });
  });

  test("a plain temperature moves to every needed side not given", () => {
    expect(withTemps({ temperature: 22 }, { heat: 20 }, both)).toEqual({
      heat_temperature: 20,
      cool_temperature: 22,
    });
    expect(withTemps({ temperature: 22 }, { cool: 25 }, both)).toEqual({
      heat_temperature: 22,
      cool_temperature: 25,
    });
    expect(withTemps({ temperature: 22 }, { heat: 20 }, heatOnly)).toEqual({
      heat_temperature: 20,
    });
    expect(withTemps({ temperature: 22 }, { cool: 25 }, coolOnly)).toEqual({
      cool_temperature: 25,
    });
    expect(withTemps({ temperature: "22" }, { heat: 20 }, both)).toEqual({
      heat_temperature: 20,
      cool_temperature: 22,
    });
  });

  test("an existing side key wins over the plain temperature", () => {
    expect(withTemps({ temperature: 22, cool_temperature: 27 }, { heat: 20 }, both)).toEqual({
      heat_temperature: 20,
      cool_temperature: 27,
    });
  });

  test("comfort drops all three temperature keys and keeps the rest", () => {
    expect(
      withTemps(
        { temperature: 22, heat_temperature: 20, cool_temperature: 26, mode: "x" },
        null,
        both,
      ),
    ).toEqual({ mode: "x" });
    expect(withTemps({ heat_temperature: 20 }, null, both)).toBeUndefined();
  });

  test("unknown keys stay, a band bump writes both sides", () => {
    expect(
      withTemps(
        { fan: "low", heat_temperature: 20, cool_temperature: 22 },
        { heat: 23, cool: 23 },
        both,
      ),
    ).toEqual({ fan: "low", heat_temperature: 23, cool_temperature: 23 });
  });

  test("switching a comfort block to own writes the given sides", () => {
    expect(withTemps(undefined, { heat: 21, cool: 24 }, both)).toEqual({
      heat_temperature: 21,
      cool_temperature: 24,
    });
  });

  test("the input is not mutated", () => {
    const src = { temperature: 22 };
    withTemps(src, { heat: 20 }, both);
    expect(src).toEqual({ temperature: 22 });
  });
});

describe("parseTime / parseWeek / serializeWeek", () => {
  test("both day-end spellings of Home Assistant read as 1440", () => {
    expect(parseTime("24:00:00")).toBe(1440);
    expect(parseTime("23:59:59.999999")).toBe(1440);
    expect(parseTime("06:30:00")).toBe(390);
    expect(parseTime("06:30")).toBe(390);
  });

  test("round trip keeps blocks and data, sorted, all seven days", () => {
    const week = parseWeek({
      monday: [
        { from: "17:00:00", to: "22:00:00", data: { heat_temperature: 21 } },
        { from: "06:00:00", to: "08:00:00" },
      ],
    });
    expect(week[0]).toEqual([
      { start: 360, end: 480 },
      { start: 1020, end: 1320, data: { heat_temperature: 21 } },
    ]);
    const ha = serializeWeek(week);
    expect(Object.keys(ha)).toHaveLength(7);
    expect(ha.monday).toEqual([
      { from: "06:00:00", to: "08:00:00" },
      { from: "17:00:00", to: "22:00:00", data: { heat_temperature: 21 } },
    ]);
    expect(ha.sunday).toEqual([]);
  });
});

describe("week edits", () => {
  const week = (): Week => {
    const w = emptyWeek();
    w[0] = [{ start: 360, end: 480, data: { heat_temperature: 21 } }];
    w[1] = [{ start: 600, end: 660 }];
    return w;
  };

  test("copyDay replaces the targets with a deep copy and skips the source", () => {
    const w = week();
    const out = copyDay(w, 0, [0, 1, 2]);
    expect(out[1]).toEqual(w[0]);
    expect(out[2]).toEqual(w[0]);
    expect(out[0]).toBe(w[0]);
    expect(out[1][0].data).not.toBe(w[0][0].data);
  });

  test("dayIsValid rejects overlaps and empty blocks", () => {
    expect(
      dayIsValid([
        { start: 0, end: 60 },
        { start: 60, end: 120 },
      ]),
    ).toBe(true);
    expect(
      dayIsValid([
        { start: 0, end: 90 },
        { start: 60, end: 120 },
      ]),
    ).toBe(false);
    expect(dayIsValid([{ start: 60, end: 60 }])).toBe(false);
  });

  test("splitOverMidnight wraps Sunday to Monday and refuses overlaps", () => {
    const w = emptyWeek();
    w[6] = [{ start: 1320, end: 1440, data: { heat_temperature: 19 } }];
    const out = splitOverMidnight(w, 6, 0, 1320, 120);
    expect(out?.[6]).toEqual([{ start: 1320, end: 1440, data: { heat_temperature: 19 } }]);
    expect(out?.[0]).toEqual([{ start: 0, end: 120, data: { heat_temperature: 19 } }]);
    w[0] = [{ start: 60, end: 180 }];
    expect(splitOverMidnight(w, 6, 0, 1320, 120)).toBeNull();
  });
});

describe("cover positions", () => {
  test("blockPosition reads, clamps and ignores what is no number", () => {
    expect(blockPosition({ start: 0, end: 60, data: { position: 40 } })).toBe(40);
    expect(blockPosition({ start: 0, end: 60, data: { position: "70" } })).toBe(70);
    expect(blockPosition({ start: 0, end: 60, data: { position: 140 } })).toBe(100);
    expect(blockPosition({ start: 0, end: 60, data: { position: "x" } })).toBeUndefined();
    expect(blockPosition({ start: 0, end: 60, data: { position: true } })).toBeUndefined();
    expect(blockPosition({ start: 0, end: 60 })).toBeUndefined();
  });

  test("withPosition keeps other keys and rounds", () => {
    expect(withPosition({ note: "x" }, 42.6)).toEqual({ note: "x", position: 43 });
    expect(withPosition(undefined, -5)).toEqual({ position: 0 });
  });

  test("a block drawn in the grid gets a position before it is saved", () => {
    const empty: Week = [[], [], [], [], [], [], []];
    const created = createBlock(empty, 2, 360, 480);
    expect(created).not.toBeNull();
    const week = withPositions(created!.week);
    expect(blockPosition(week[2][0])).toBe(0);
    expect(hasPositions(week)).toBe(true);
  });

  test("set positions stay, an unchanged week is returned as is", () => {
    const week: Week = [[{ start: 0, end: 60, data: { position: 40 } }], [], [], [], [], [], []];
    expect(withPositions(week)).toBe(week);
    const mixed: Week = [
      [
        { start: 0, end: 60, data: { position: 40 } },
        { start: 120, end: 180 },
      ],
      [],
      [],
      [],
      [],
      [],
      [],
    ];
    const filled = withPositions(mixed);
    expect(filled[0].map(blockPosition)).toEqual([40, 0]);
    expect(hasPositions([[], [], [], [], [], [], []])).toBe(false);
  });

  test("the night template closes from 22:00 to 07:00", () => {
    const week = COVER_TEMPLATES[0].make();
    expect(week).toHaveLength(7);
    expect(week[0].map((b) => [b.start, b.end, blockPosition(b)])).toEqual([
      [0, 420, 0],
      [1320, 1440, 0],
    ]);
  });
});

describe("heat source blocks", () => {
  test("blockSource accepts only the three supported modes and defaults to auto", () => {
    expect(blockSource({ start: 0, end: 60, data: { source: "ac" } })).toBe("ac");
    expect(blockSource({ start: 0, end: 60, data: { source: "radiators" } })).toBe("radiators");
    expect(blockSource({ start: 0, end: 60, data: { source: "auto" } })).toBe("auto");
    expect(blockSource({ start: 0, end: 60, data: { source: "heat_pump" } })).toBe("auto");
    expect(blockSource({ start: 0, end: 60 })).toBe("auto");
  });

  test("withSource preserves unrelated data and withSources fills new blocks", () => {
    expect(withSource({ note: "keep" }, "ac")).toEqual({ note: "keep", source: "ac" });
    const week = emptyWeek();
    week[0] = [
      { start: 0, end: 60 },
      { start: 60, end: 120, data: { source: "radiators" } },
    ];
    const filled = withSources(week);
    expect(filled[0].map((block) => blockSource(block))).toEqual(["auto", "radiators"]);
    expect(filled[0][0].data?.source).toBe("auto");
    expect(withSources(filled)).toBe(filled);
  });
});

describe("templateRanges", () => {
  const h24 = { language: "de", time_format: "24" };
  const ranges = (id: string) =>
    templateRanges(
      [...TEMPLATES, ...COVER_TEMPLATES].find((t) => t.id === id)!,
      h24,
    );

  test("weekdays first, the weekend only when it differs", () => {
    expect(ranges("split")).toEqual(["06:00–08:30", "17:00–22:30", "08:00–23:00"]);
    expect(ranges("day")).toEqual(["07:00–22:00"]);
    expect(ranges("home")).toEqual(["07:00–22:00", "08:00–23:00"]);
  });

  test("a night split at midnight reads as one range", () => {
    expect(ranges("night")).toEqual(["22:00–07:00"]);
    expect(
      templateRanges(COVER_TEMPLATES[0], { language: "en", time_format: "12" }).map((r) =>
        r.replace(/\u202f/g, " "),
      ),
    ).toEqual(["10:00 PM–7:00 AM"]);
  });
});

describe("dayTimes", () => {
  test("lists the blocks of a day in order, empty without blocks", () => {
    const week = parseWeek({
      monday: [
        { from: "16:30:00", to: "23:59:59.999999" },
        { from: "06:00:00", to: "08:00:00" },
      ],
    });
    const h24 = { language: "en", time_format: "24" };
    expect(dayTimes(week[0], h24)).toBe("06:00–08:00, 16:30–24:00");
    expect(dayTimes(week[1], h24)).toBe("");
  });

  test("follows the time format of the profile (#657)", () => {
    const week = parseWeek({ monday: [{ from: "16:30:00", to: "23:59:59.999999" }] });
    expect(dayTimes(week[0], { language: "en", time_format: "12" }).replace(/\u202f/g, " ")).toBe(
      "4:30 PM–12:00 AM",
    );
  });
});

describe("block pre-heating", () => {
  const block = (data?: Record<string, string | number | boolean>) => ({
    start: 360,
    end: 480,
    ...(data ? { data } : {}),
  });

  test("reads the preheat key like the backend", () => {
    expect(blockPreheat(block())).toBe("room");
    expect(blockPreheat(block({ preheat: true }))).toBe("on");
    expect(blockPreheat(block({ preheat: false }))).toBe("off");
    expect(blockPreheat(block({ preheat: 0 }))).toBe("off");
    expect(blockPreheat(block({ preheat: 45 }))).toBe(45);
    expect(blockPreheat(block({ preheat: "45" }))).toBe(45);
    expect(blockPreheat(block({ preheat: "On" }))).toBe("on");
    expect(blockPreheat(block({ preheat: "no" }))).toBe("off");
    expect(blockPreheat(block({ preheat: "soon" }))).toBe("room");
  });

  test("writes the key and keeps the other data", () => {
    expect(withPreheat({ temperature: 21 }, "on")).toEqual({ temperature: 21, preheat: true });
    expect(withPreheat({ temperature: 21 }, "off")).toEqual({ temperature: 21, preheat: false });
    expect(withPreheat({ temperature: 21 }, 45)).toEqual({ temperature: 21, preheat: 45 });
    expect(withPreheat({ temperature: 21, preheat: 45 }, "room")).toEqual({ temperature: 21 });
  });

  test("room without other data leaves no data, minutes are clamped", () => {
    expect(withPreheat({ preheat: true }, "room")).toBeUndefined();
    expect(withPreheat(undefined, 5000)).toEqual({ preheat: 720 });
    expect(withPreheat(undefined, 0.2)).toEqual({ preheat: 5 });
  });
});

describe("mergeWeeks", () => {
  const blk = (start: number, end: number, t?: number): ScheduleBlock => ({
    start,
    end,
    ...(t === undefined ? {} : { data: { heat_temperature: t } }),
  });
  const week = (over: Record<number, ScheduleBlock[]> = {}): Week => {
    const w = emptyWeek();
    for (const [d, day] of Object.entries(over)) w[Number(d)] = day;
    return w;
  };

  test("keeps a local change to a day the other side left alone", () => {
    const base = week();
    const { week: merged, lost } = mergeWeeks(
      base,
      week({ 0: [blk(0, 60)] }),
      week({ 3: [blk(60, 120)] }),
    );
    expect(lost).toBe(false);
    expect(merged[0]).toEqual([blk(0, 60)]);
    expect(merged[3]).toEqual([blk(60, 120)]);
  });

  test("takes the remote version of a day both sides changed", () => {
    const { week: merged, lost } = mergeWeeks(
      week(),
      week({ 1: [blk(0, 60)] }),
      week({ 1: [blk(0, 120)] }),
    );
    expect(lost).toBe(true);
    expect(merged[1]).toEqual([blk(0, 120)]);
  });

  test("the same change on both sides is no conflict, data key order does not matter", () => {
    const a: ScheduleBlock = { start: 0, end: 60, data: { a: 1, b: 2 } };
    const b: ScheduleBlock = { start: 0, end: 60, data: { b: 2, a: 1 } };
    expect(mergeWeeks(week(), week({ 2: [a] }), week({ 2: [b] })).lost).toBe(false);
  });
});
