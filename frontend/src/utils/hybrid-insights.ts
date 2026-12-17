/**
 * Fork extension: text for the energy-saving insights of roommind/hybrid_master/insights
 * (custom_components/roommind/hybrid_master/insights.py). The backend sends only ids and
 * numbers; every word comes from the locales, and lit escapes the result.
 */
import { localize, type TranslationKey } from "./localize";

export interface HybridInsight {
  id: string;
  level: "tip" | "info";
  [key: string]: unknown;
}

export interface HybridInsights {
  /** Finished heat source days the tips rest on. */
  days: number;
  /** Rooms with enough heating time to judge. */
  rooms: number;
  insights: HybridInsight[];
}

export interface InsightNames {
  area: (areaId: string) => string;
  entity: (entityId: string) => string;
}

const num = (value: unknown, digits = 0): string | null => {
  const n = typeof value === "number" && Number.isFinite(value) ? value : null;
  return n === null ? null : n.toFixed(digits);
};

const euro = (value: unknown): string | null =>
  num(typeof value === "number" ? Math.abs(value) : null, 2);

/** Sentences for one insight: the main one, then optional extra ones. */
export function insightText(insight: HybridInsight, l: string, names: InsightNames): string {
  const t = (key: string, params: Record<string, string> = {}) =>
    localize(`hybrid.insights.${key}` as TranslationKey, l, params);
  const room = typeof insight.area_id === "string" ? names.area(insight.area_id) : "";
  const parts: string[] = [];
  switch (insight.id) {
    case "bottleneck_room":
      parts.push(t("bottleneck_room", { room, pct: num(insight.pct) ?? "?" }));
      if (insight.upgrade_to) {
        parts.push(
          t("bottleneck_room_upgrade", {
            from: String(insight.upgrade_from),
            to: String(insight.upgrade_to),
            drop: num(insight.supply_drop, 1) ?? "?",
            gain: num(insight.cop_gain_pct) ?? "?",
          }),
        );
      }
      break;
    case "curve_lower":
      parts.push(
        t("curve_lower", {
          supply: num(insight.avg_supply, 1) ?? "?",
          gain: num(insight.cop_gain_pct) ?? "?",
        }),
      );
      break;
    case "boiler_hours":
    case "night_setback": {
      const hours = Array.isArray(insight.peak_hours)
        ? insight.peak_hours.map((h) => `${String(h).padStart(2, "0")}:00`).join(", ")
        : "";
      parts.push(
        t(insight.id, {
          kwh: num(insight.boiler_kwh, 1) ?? "?",
          share: num(insight.share_pct) ?? "?",
          hours: hours || "?",
          outdoor: num(insight.outdoor, 1) ?? "?",
          setback: num(insight.setback_k, 1) ?? "?",
          morning: num(insight.morning_pct) ?? "?",
        }),
      );
      const eur = euro(insight.extra_eur);
      if (eur !== null) {
        parts.push(
          t((insight.extra_eur as number) >= 0 ? "boiler_cost_more" : "boiler_cost_less", { eur }),
        );
      }
      break;
    }
    case "short_cycling":
      parts.push(
        t("short_cycling", {
          days: num(insight.days) ?? "?",
          minutes: num(insight.avg_run_min) ?? "?",
        }),
      );
      break;
    case "window_heating":
      parts.push(t("window_heating", { room, hours: num(insight.hours, 1) ?? "?" }));
      break;
    case "overshoot":
      parts.push(t("overshoot", { room, hours: num(insight.hours) ?? "?" }));
      break;
    case "flow_sensor":
      parts.push(
        t("flow_sensor", {
          name: typeof insight.entity_id === "string" ? names.entity(insight.entity_id) : "?",
        }),
      );
      break;
    case "per_degree": {
      parts.push(
        t("per_degree", {
          wpk: num(insight.w_per_k) ?? "?",
          kwh: num(insight.kwh_per_week, 1) ?? "?",
        }),
      );
      const eur = euro(insight.eur_per_week);
      if (eur !== null) parts.push(t("per_degree_eur", { eur }));
      const change = num(insight.change_pct);
      if (change !== null) {
        const up = (insight.change_pct as number) > 0;
        parts.push(
          t(up ? "per_degree_up" : "per_degree_down", { pct: String(Math.abs(Number(change))) }),
        );
      }
      break;
    }
    default:
      return "";
  }
  return parts.join(" ");
}
