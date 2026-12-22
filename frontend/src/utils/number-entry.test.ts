import { describe, expect, test } from "vitest";
import { acceptEntry, formatEntry, parseEntry, stepOnGrid } from "./number-entry";

describe("formatEntry", () => {
  test("shows up to two decimals in the user's language, no grouping", () => {
    expect(formatEntry(21.75, "de")).toBe("21,75");
    expect(formatEntry(21.75, "en")).toBe("21.75");
    expect(formatEntry(21, "de")).toBe("21");
    expect(formatEntry(70.00000000001, "en")).toBe("70");
    expect(formatEntry(1234.5, "en")).toBe("1234.5");
  });
});

describe("parseEntry", () => {
  test.each([
    ["21,75", 21.75],
    [" 22.3 ", 22.3],
    ["22", 22],
    [".5", 0.5],
    ["-3", -3],
  ])("reads %j", (text, value) => {
    expect(parseEntry(text)).toBe(value);
  });

  test.each(["", " ", "no", "21x", "NaN", "Infinity", "1e2", "21,2,3"])("rejects %j", (text) => {
    expect(parseEntry(text)).toBeNaN();
  });
});

describe("acceptEntry", () => {
  test("takes an exact value in range", () => {
    expect(acceptEntry("21,75", 21, 5, 35, "de")).toBe(21.75);
  });

  test.each(["4.9", "35.1", "abc"])("rejects %j instead of clamping", (text) => {
    expect(acceptEntry(text, 21, 5, 35, "en")).toBeNull();
  });

  test("accepts the bounds", () => {
    expect(acceptEntry("5", 21, 5, 35, "en")).toBe(5);
    expect(acceptEntry("35", 21, 5, 35, "en")).toBe(35);
  });

  test("the unchanged text commits nothing, also for a value off the shown precision", () => {
    // 21.1 °C in °F is 69.98000000000002; the field shows 69.98
    const f = (21.1 * 9) / 5 + 32;
    expect(acceptEntry(formatEntry(f, "en"), f, 41, 95, "en")).toBeNull();
    expect(acceptEntry("21", 21, 5, 35, "en")).toBeNull();
    expect(acceptEntry("21.0", 21, 5, 35, "en")).toBeNull();
  });
});

describe("stepOnGrid", () => {
  test("moves an exact value to the next grid point", () => {
    expect(stepOnGrid(21.75, 0.5, 1, 5, 35)).toBe(22);
    expect(stepOnGrid(21.75, 0.5, -1, 5, 35)).toBe(21.5);
  });

  test("moves a grid value one step", () => {
    expect(stepOnGrid(21.5, 0.5, 1, 5, 35)).toBe(22);
    expect(stepOnGrid(21.5, 0.5, -1, 5, 35)).toBe(21);
  });

  test("tolerates float noise on the grid", () => {
    expect(stepOnGrid(69.99999999, 1, 1, 41, 95)).toBe(71);
    expect(stepOnGrid(70.00000001, 1, -1, 41, 95)).toBe(69);
  });

  test("clamps at the limits", () => {
    expect(stepOnGrid(34.8, 0.5, 1, 5, 35)).toBe(35);
    expect(stepOnGrid(35, 0.5, 1, 5, 35)).toBe(35);
    expect(stepOnGrid(5.2, 0.5, -1, 5, 35)).toBe(5);
  });
});
