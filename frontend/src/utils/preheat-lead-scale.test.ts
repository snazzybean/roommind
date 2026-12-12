import { describe, expect, test } from "vitest";
import {
  PREHEAT_LEAD_STEPS,
  leadAtStep,
  leadFraction,
  leadSliderView,
  leadStepIndex,
  maxLeadStepIndex,
} from "./preheat-lead-scale";

describe("preheat lead scale", () => {
  test("5 min steps up to 2 h, then 15 min up to 6 h, then 30 min up to 12 h", () => {
    expect(PREHEAT_LEAD_STEPS[0]).toBe(5);
    expect(PREHEAT_LEAD_STEPS.slice(0, 3)).toEqual([5, 10, 15]);
    expect(PREHEAT_LEAD_STEPS).toContain(120);
    expect(PREHEAT_LEAD_STEPS[PREHEAT_LEAD_STEPS.indexOf(120) + 1]).toBe(135);
    expect(PREHEAT_LEAD_STEPS[PREHEAT_LEAD_STEPS.indexOf(360) + 1]).toBe(390);
    expect(PREHEAT_LEAD_STEPS[PREHEAT_LEAD_STEPS.length - 1]).toBe(720);
    expect(PREHEAT_LEAD_STEPS).toHaveLength(52);
  });

  test("minutes and positions map both ways", () => {
    for (const m of [5, 45, 120, 135, 360, 390, 720]) expect(leadAtStep(leadStepIndex(m))).toBe(m);
    expect(leadAtStep(-3)).toBe(5);
    expect(leadAtStep(999)).toBe(720);
  });

  test("a value off the steps goes to the nearest one", () => {
    expect(leadAtStep(leadStepIndex(47))).toBe(45);
    expect(leadAtStep(leadStepIndex(128))).toBe(135);
    expect(leadAtStep(leadStepIndex(1000))).toBe(720);
  });

  test("the Priority slider's mark: position on the track", () => {
    expect(leadFraction(0)).toBe(0);
    expect(leadFraction(5)).toBe(0);
    expect(leadFraction(720)).toBe(1);
    expect(leadFraction(120)).toBeCloseTo(23 / 51);
    expect(leadFraction(360)).toBeCloseTo(39 / 51);
    expect(leadFraction(125)).toBeCloseTo((23 + 1 / 3) / 51); // between 120 and 135
  });
});

describe("held at the Priority slider's limit", () => {
  test("highest step not past the limit", () => {
    expect(leadAtStep(maxLeadStepIndex(null))).toBe(720);
    expect(leadAtStep(maxLeadStepIndex(50))).toBe(50);
    expect(leadAtStep(maxLeadStepIndex(125))).toBe(120); // between 120 and 135: the one below
    expect(leadAtStep(maxLeadStepIndex(370))).toBe(360);
  });

  test("a limit below the first step keeps the slider at its minimum", () => {
    expect(maxLeadStepIndex(0)).toBe(0);
    expect(maxLeadStepIndex(4)).toBe(0);
  });

  test("a stored lead past the limit shows at the limit, its value untouched", () => {
    expect(leadSliderView(120, 50)).toEqual({ index: maxLeadStepIndex(50), applies: 50 });
    expect(leadSliderView(45, 50)).toEqual({ index: leadStepIndex(45), applies: null });
    expect(leadSliderView(120, null)).toEqual({ index: leadStepIndex(120), applies: null });
  });
});
