import { MAX_PREHEAT_MINUTES, MIN_PREHEAT_MINUTES } from "./schedule-week";

/**
 * Positions of the maximum-lead slider (minutes): every 5 min up to 2 h, every 15 min up to
 * 6 h, every 30 min up to 12 h. Fine where short leads differ most, coarse for long ones.
 */
export const PREHEAT_LEAD_STEPS: readonly number[] = (() => {
  const steps: number[] = [];
  for (let m = MIN_PREHEAT_MINUTES; m <= 120; m += 5) steps.push(m);
  for (let m = 135; m <= 360; m += 15) steps.push(m);
  for (let m = 390; m <= MAX_PREHEAT_MINUTES; m += 30) steps.push(m);
  return steps;
})();

/** Slider position of a lead: the nearest step (stored values off the steps stay as they are). */
export function leadStepIndex(minutes: number): number {
  let best = 0;
  for (let i = 1; i < PREHEAT_LEAD_STEPS.length; i++) {
    if (Math.abs(PREHEAT_LEAD_STEPS[i] - minutes) < Math.abs(PREHEAT_LEAD_STEPS[best] - minutes)) {
      best = i;
    }
  }
  return best;
}

/** Lead at a slider position. */
export function leadAtStep(index: number): number {
  const last = PREHEAT_LEAD_STEPS.length - 1;
  return PREHEAT_LEAD_STEPS[Math.max(0, Math.min(last, Math.round(index)))];
}

/** Where a lead lies on the slider, 0 (start) to 1 (end); between two steps in proportion. */
export function leadFraction(minutes: number): number {
  const steps = PREHEAT_LEAD_STEPS;
  const last = steps.length - 1;
  if (minutes <= steps[0]) return 0;
  if (minutes >= steps[last]) return 1;
  let i = 0;
  while (steps[i + 1] < minutes) i++;
  return (i + (minutes - steps[i]) / (steps[i + 1] - steps[i])) / last;
}

/**
 * Highest slider position the Priority slider's limit (minutes) allows: the step at or below
 * it, the first step when the limit is shorter than that; the last step without a limit.
 */
export function maxLeadStepIndex(cap: number | null): number {
  if (cap === null) return PREHEAT_LEAD_STEPS.length - 1;
  let i = 0;
  while (i + 1 < PREHEAT_LEAD_STEPS.length && PREHEAT_LEAD_STEPS[i + 1] <= cap) i++;
  return i;
}

/**
 * What the slider shows for a stored lead: its position (held at the limit) and, for a lead
 * beyond the limit, the lead that applies. The stored value itself is left as it is.
 */
export function leadSliderView(
  minutes: number,
  cap: number | null,
): { index: number; applies: number | null } {
  const index = Math.min(leadStepIndex(minutes), maxLeadStepIndex(cap));
  return { index, applies: cap !== null && minutes > cap ? cap : null };
}
