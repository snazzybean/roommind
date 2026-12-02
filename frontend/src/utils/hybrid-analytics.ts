/**
 * Fork extension: chart lines for the Hybrid Master card in the Analytics tab, built from Home
 * Assistant's own history (`history/history_during_period`) of the master thermostat, the
 * Hybrid Master sensors and an optional comparison entity.
 */

/** One state of HA's compressed history response (`s` state, `a` attributes, `lu` seconds). */
export interface HistoryState {
  s: string;
  a?: Record<string, unknown>;
  lu: number;
}

export type HistoryResponse = Record<string, HistoryState[]>;

export interface HybridChartIds {
  master: string;
  target: string;
  basis: string;
  compare?: string | null;
}

export type SeriesKey = "setpoint" | "measured" | "target" | "basis" | "compare";

export interface HybridLine {
  key: SeriesKey;
  points: [number, number | null][];
}

/** Sensor entity ids for a RoomMind domain (`roommind` upstream, the fork's domain otherwise). */
export function hybridSensorIds(domain: string): { target: string; basis: string; status: string } {
  return {
    target: `sensor.${domain}_hybrid_master_target`,
    basis: `sensor.${domain}_hybrid_master_basis`,
    status: `sensor.${domain}_hybrid_master_status`,
  };
}

function toNumber(value: unknown): number | null {
  if (value === null || value === undefined || value === "" || typeof value === "boolean")
    return null;
  const n = typeof value === "number" ? value : Number(value);
  return Number.isFinite(n) ? n : null;
}

/** Points of one value; unknown/unavailable becomes a gap (null). */
function points(
  states: HistoryState[] | undefined,
  read: (st: HistoryState) => unknown,
): [number, number | null][] {
  return (states ?? []).map((st) => [Math.round(st.lu * 1000), toNumber(read(st))]);
}

/** The lines of the chart; lines without any value are left out. */
export function buildHybridLines(history: HistoryResponse, ids: HybridChartIds): HybridLine[] {
  const master = history[ids.master];
  const lines: HybridLine[] = [
    { key: "setpoint", points: points(master, (st) => st.a?.temperature) },
    { key: "measured", points: points(master, (st) => st.a?.current_temperature) },
    { key: "target", points: points(history[ids.target], (st) => st.s) },
    { key: "basis", points: points(history[ids.basis], (st) => st.s) },
  ];
  if (ids.compare)
    lines.push({ key: "compare", points: points(history[ids.compare], (st) => st.s) });
  return lines.filter((line) => line.points.some(([, v]) => v !== null));
}
