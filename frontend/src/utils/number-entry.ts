/**
 * Typed number entry shared by the panel's rs-stepper and the dashboard card (#532): exact
 * decimals in the user's language, rejected instead of clamped, buttons on the step grid.
 */

const DECIMAL = /^[-+]?(?:\d+(?:\.\d*)?|\.\d+)$/;

/** The value as the entry field shows it: up to two decimals, no grouping. */
export function formatEntry(value: number, language: string): string {
  return new Intl.NumberFormat(language, { useGrouping: false, maximumFractionDigits: 2 }).format(
    value,
  );
}

/** A typed decimal ("21,75" or "21.75"), NaN for anything else. */
export function parseEntry(text: string): number {
  const normalized = text.trim().replace(",", ".");
  return DECIMAL.test(normalized) ? Number(normalized) : NaN;
}

/**
 * The value to commit for a typed text, or null: out of range or unparseable is rejected, and
 * so is the unchanged text (a °F value converted from °C does not survive the round trip).
 */
export function acceptEntry(
  text: string,
  current: number,
  min: number,
  max: number,
  language: string,
): number | null {
  if (text === formatEntry(current, language)) return null;
  const value = parseEntry(text);
  if (!Number.isFinite(value) || value < min || value > max || value === current) return null;
  return value;
}

/** One step from the value to the next point of the step grid (an exact value moves onto it), clamped. */
export function stepOnGrid(
  value: number,
  step: number,
  direction: 1 | -1,
  min: number,
  max: number,
): number {
  const grid = value / step;
  const index = direction > 0 ? Math.floor(grid + 1e-6) + 1 : Math.ceil(grid - 1e-6) - 1;
  return Math.min(max, Math.max(min, Number((index * step).toFixed(10))));
}
