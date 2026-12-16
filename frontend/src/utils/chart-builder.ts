/**
 * Pure functions to build ECharts series and options for analytics charts.
 */
import type { AnalyticsDataPoint } from "../types";
import { localize, type TranslationKey } from "./localize";
import { tempUnit, toDisplay, toDisplayDelta } from "./temperature";
import { formatNumber, formatPercent } from "./format";
import { formatClock, formatDayTime, sameDayInZone } from "./analytics-time";
import { timeLocale } from "./time-format";
import type { HomeAssistant } from "../types";
import { HUMIDITY_LEVELS, humidityAxis, humidityLevel } from "./humidity";
import { REASON_LABELS, TARGET_REASON_GROUPS, targetReasons } from "./target-reason";
import { MAX_SAMPLE_GAP_MS } from "./analytics-spans";

const FORECAST_MS = 3 * 3600_000;
const HUMIDITY_COLOR = "rgb(233, 30, 99)";
const CHART_HEIGHT = 300;
const MAIN_PLOT_HEIGHT = 252;
const MAIN_TOP = 22;
const PANEL_GAP = 24;
const PANEL_BOTTOM = 24;

/**
 * Plots below the temperature on the same time axis, each with its own scale (a second y axis
 * on the temperature would be ambiguous, an outdoor line on it squashes the room). A panel
 * shows while its series has data and is not hidden in the legend. A new panel = an entry
 * here plus its series tagged with `panel` in buildChartSeries.
 */
export type SubPanel = "outdoor" | "flow" | "humidity" | "co2" | "pm" | "price";
export const SUB_PANELS: Record<SubPanel, { height: number; series: string }> = {
  outdoor: { height: 68, series: "outdoor_temp" },
  flow: { height: 68, series: "flow_temp" },
  humidity: { height: 84, series: "humidity" },
  co2: { height: 68, series: "co2" },
  pm: { height: 68, series: "pm25" },
  price: { height: 68, series: "price" },
};
export const SUB_PANEL_ORDER: readonly SubPanel[] = [
  "outdoor",
  "flow",
  "humidity",
  "co2",
  "pm",
  "price",
];
// Neutral: the line and area take the level colours (priceVisualMap), gold is the price target
const PRICE_COLOR = "rgb(128, 128, 128)";
/** Mirrors COMFORT_TOLERANCE_K (analytics_stats): the summary counts this far outside as on target. */
const COMFORT_TOLERANCE_K = 0.5;
// Far past any axis: a one-sided band runs off the plot (series are clipped to the grid)
const BAND_OPEN_K = 100;
// The panels share an x axis, so both plots start at a fixed left edge instead of containLabel
const PANEL_LEFT = 56;
// Room for half a date label ("11. Nov.") at the right end. ECharts 6 shrinks a grid whose
// labels leave the canvas (outerBounds); only the bottom panel shows labels, so its time
// axis moved against the others. Panel grids switch that off and keep this margin instead.
const PANEL_RIGHT = 28;
// Visible on light and dark cards alike
const NOW_MARKER_COLOR = "rgba(128, 128, 128, 0.6)";
// Heating and cooling runs as a strip along the bottom of the temperature plot: a full-height
// tint mixed with the target band into grey and pink
const EVENT_STRIP_SHARE = 0.06;

/**
 * Colours resolved from the design tokens (ECharts draws on a canvas and cannot read CSS
 * variables or color-mix); transparency comes from the series' opacity.
 */
export interface ChartColors {
  temp: string;
  prediction: string;
  target: string;
  heat: string;
  cool: string;
  neutral: string;
}

const FALLBACK_COLORS: ChartColors = {
  temp: "#212121",
  prediction: "#727272",
  target: "#4caf50",
  heat: "#ff8100",
  cool: "#2b9af9",
  neutral: "#727272",
};

export interface ChartBuildContext {
  hass: HomeAssistant;
  language: string;
  chartAnchor: number;
  rangeStart: number;
  rangeEnd: number;
  forecast?: AnalyticsDataPoint[];
  isOutdoor?: boolean;
  /** Panels shown below the temperature, top to bottom (see SUB_PANELS). */
  panels?: SubPanel[];
  /**
   * Shade the range the summary counts as on target: between heat and cool target (auto),
   * from the heat target up (heat only) or from the cool target down (cool only), widened by
   * the comfort tolerance. None: no band.
   */
  targetBand?: "both" | "heat" | "cool" | null;
  /** Unit of the price source (ct/kWh, EUR/kWh, ...), empty when unknown or a switch. */
  priceUnit?: string;
  colors?: ChartColors;
  /** Legend entries switched off: their rows stay out of the tooltip. */
  hidden?: ReadonlySet<string>;
  /** The room follows the price: draw the price panel. */
  showPrice?: boolean;
  /** Touch screen: pinch zooms, one finger pans only once zoomed so the page still scrolls. */
  touch?: boolean;
  zoomed?: boolean;
}

/**
 * Zoom like HA's own history charts, on both panels at once: drag a range (the toolbox select,
 * armed by the chart component), Ctrl + wheel or a trackpad pinch zooms, Shift + wheel pans.
 * A plain wheel keeps scrolling the page. Own config, so it is the same on every HA version.
 */
function zoomOptions(axes: number[], touch: boolean, zoomed: boolean): Record<string, unknown> {
  return {
    dataZoom: [
      {
        // HA's zoom handler (reset button, zoom state) reads the component with this id and
        // resets every zoom to 100 % when it is missing
        id: "dataZoom",
        type: "inside",
        xAxisIndex: axes,
        filterMode: "none",
        zoomOnMouseWheel: touch ? true : "ctrl",
        moveOnMouseWheel: touch ? false : "shift",
        moveOnMouseMove: touch && zoomed,
        preventDefaultMouseMove: touch && zoomed,
      },
    ],
    toolbox: {
      show: !touch,
      top: Number.MAX_SAFE_INTEGER,
      left: Number.MAX_SAFE_INTEGER,
      feature: {
        dataZoom: {
          show: true,
          xAxisIndex: axes,
          yAxisIndex: false,
          filterMode: "none",
          showTitle: false,
        },
      },
      iconStyle: { opacity: 0 },
    },
  };
}

const PANEL_TITLE_KEYS: Record<SubPanel | "main", TranslationKey> = {
  main: "analytics.temperature",
  outdoor: "analytics.panel_outdoor",
  flow: "analytics.panel_flow",
  humidity: "analytics.humidity",
  co2: "analytics.co2",
  pm: "analytics.pm",
  price: "analytics.price",
};

/** Heading of a plot, all alike with the unit in brackets. */
export function panelTitle(
  panel: SubPanel | "main",
  language: string,
  units: { temp: string; price: string },
): string {
  const title = localize(PANEL_TITLE_KEYS[panel], language);
  const unit =
    panel === "humidity"
      ? "%"
      : panel === "co2"
        ? "ppm"
        : panel === "pm"
          ? "µg/m³"
          : panel === "price"
            ? units.price
            : units.temp;
  return unit ? `${title} (${unit})` : title;
}

/** Distance from the chart top to the top of each plot: the temperature first, then the panels. */
export function panelTops(panels: readonly SubPanel[]): number[] {
  const total = chartHeight(panels);
  return [
    MAIN_TOP,
    ...panels.map(
      (p, i) => total - PANEL_BOTTOM - panelsHeight(panels.slice(i + 1)) - SUB_PANELS[p].height,
    ),
  ];
}

/**
 * Colours the price line and the area under it by the level RoomMind saw (cheap, normal,
 * expensive), along time like the humidity. Bounds stay finite (see humidityVisualMap).
 */
export function priceVisualMap(
  points: AnalyticsDataPoint[],
  colors: { cheap: string; normal: string; expensive: string },
) {
  const pieces: Array<Record<string, number | string>> = [];
  const priced = points.filter((p) => p.price != null);
  let start = priced.length > 0 ? priced[0].ts * 1000 : 0;
  let current: string | null = null;
  for (const p of priced) {
    const level =
      p.price_level === "cheap" || p.price_level === "expensive" ? p.price_level : "normal";
    const color = colors[level];
    if (color === current) continue;
    if (current !== null) pieces.push({ gte: start, lt: p.ts * 1000, color: current });
    start = p.ts * 1000;
    current = color;
  }
  if (current !== null) {
    pieces.push({ gte: start, lte: priced[priced.length - 1].ts * 1000, color: current });
  }
  return { type: "piecewise", show: false, seriesId: "price", dimension: 0, pieces };
}

export function chartHeight(panels: readonly SubPanel[]): number {
  if (panels.length === 0) return CHART_HEIGHT;
  return MAIN_TOP + MAIN_PLOT_HEIGHT + panelsHeight(panels) + PANEL_BOTTOM;
}

function panelsHeight(panels: readonly SubPanel[]): number {
  return panels.reduce((sum, p) => sum + SUB_PANELS[p].height + PANEL_GAP, 0);
}

/** Panels whose series has data and is not hidden. */
export function visiblePanels(
  series: Array<Record<string, unknown>>,
  hidden: ReadonlySet<string>,
): SubPanel[] {
  return SUB_PANEL_ORDER.filter((p) => {
    if (p === "pm") {
      const hasPm25 = !hidden.has("pm25") && series.some((s) => s.id === "pm25");
      const hasPm10 = !hidden.has("pm10") && series.some((s) => s.id === "pm10");
      return hasPm25 || hasPm10;
    }
    const id = SUB_PANELS[p].series;
    return !hidden.has(id) && series.some((s) => s.id === id);
  });
}

/**
 * Put series tagged with a `panel` on that panel's axes and drop those of panels not shown.
 * The legend keeps working off the untouched list.
 */
export function placeOnPanels(
  series: Array<Record<string, unknown>>,
  panels: readonly SubPanel[],
): Array<Record<string, unknown>> {
  return series.flatMap((s) => {
    const { panel, ...rest } = s;
    if (panel == null) return [rest];
    const index = panels.indexOf(panel as SubPanel) + 1;
    return index > 0 ? [{ ...rest, xAxisIndex: index, yAxisIndex: index }] : [];
  });
}

/**
 * One value per sample, held until the next sample (at most MAX_SAMPLE_GAP_MS) and null where
 * `value` gives null. A sample stands for that time, so a run of a single sample keeps its width.
 */
function stretch(
  points: AnalyticsDataPoint[],
  value: (p: AnalyticsDataPoint) => number | null,
): Array<[number, number | null]> {
  const out: Array<[number, number | null]> = [];
  points.forEach((p, i) => {
    const ts = p.ts * 1000;
    const v = value(p);
    if (v == null) {
      out.push([ts, null]);
      return;
    }
    const next = points[i + 1];
    const nextTs = next ? next.ts * 1000 : ts;
    const end = Math.min(nextTs, ts + MAX_SAMPLE_GAP_MS);
    out.push([ts, v]);
    if (end > ts && (end < nextTs || value(next) !== v)) out.push([end, v], [end, null]);
  });
  return out;
}

const hasValue = (data: Array<[number, number | null]>) => data.some(([, v]) => v != null);

/** Stacked pair: an invisible base, the second series fills from it by its height. */
function bandPair(
  id: string,
  base: Array<[number, number | null]>,
  data: Array<[number, number | null]>,
  style: Record<string, unknown>,
): Array<Record<string, unknown>> {
  const common = {
    stack: id,
    step: "end",
    showSymbol: false,
    lineStyle: { width: 0 },
    tooltip: { show: false },
    yAxisIndex: 0,
    z: -1,
    connectNulls: false,
    silent: true,
  };
  return [
    { ...common, id: `${id}_base`, type: "line", name: "", data: base },
    { ...common, id, type: "line", ...style, data },
  ];
}

export function buildChartSeries(
  points: AnalyticsDataPoint[],
  ctx: ChartBuildContext,
): Array<Record<string, unknown>> {
  const { hass, language: l, chartAnchor, forecast, isOutdoor, targetBand } = ctx;
  const colors = ctx.colors ?? FALLBACK_COLORS;
  const d = (c: number) => toDisplay(c, hass);

  const roomData: Array<[number, number]> = [];
  const targetData: Array<[number, number]> = [];
  const predictedData: Array<[number, number]> = [];
  // The model one hour ahead from the reading an hour before; null breaks the line where it has no inputs
  const backtestData: Array<[number, number | null]> = [];
  const outdoorData: Array<[number, number]> = [];
  const flowData: Array<[number, number]> = [];
  const deviceTargetData: Array<[number, number]> = [];
  const humidityData: Array<[number, number]> = [];
  const humidifyTargetData: Array<[number, number]> = [];
  const dehumidifyTargetData: Array<[number, number]> = [];
  const co2Data: Array<[number, number]> = [];
  const pm25Data: Array<[number, number]> = [];
  const pm10Data: Array<[number, number]> = [];
  const bandBaseData: Array<[number, number | null]> = [];
  const bandData: Array<[number, number | null]> = [];
  // Outside the judged sides: too cold below the heat side, too warm above the cool side
  const coldBaseData: Array<[number, number | null]> = [];
  const coldData: Array<[number, number | null]> = [];
  const warmBaseData: Array<[number, number | null]> = [];
  const warmData: Array<[number, number | null]> = [];
  const tol = toDisplayDelta(COMFORT_TOLERANCE_K, hass);
  const open = toDisplayDelta(BAND_OPEN_K, hass);
  const pushBand = (p: AnalyticsDataPoint) => {
    const ts = p.ts * 1000;
    const heat = targetBand !== "cool" && p.heat_target != null ? d(p.heat_target) - tol : null;
    const cool = targetBand !== "heat" && p.cool_target != null ? d(p.cool_target) + tol : null;
    const low = targetBand === "cool" ? (cool != null ? cool - open : null) : heat;
    const high = targetBand === "heat" ? (heat != null ? heat + open : null) : cool;
    if (low != null && high != null && high >= low) {
      bandBaseData.push([ts, low]);
      bandData.push([ts, high - low]);
    } else {
      bandBaseData.push([ts, null]);
      bandData.push([ts, null]);
    }
    coldBaseData.push([ts, heat != null ? heat - open : null]);
    coldData.push([ts, heat != null ? open : null]);
    warmBaseData.push([ts, cool]);
    warmData.push([ts, cool != null ? open : null]);
  };

  for (const p of points) {
    const ts = p.ts * 1000;
    if (p.room_temp !== null) roomData.push([ts, d(p.room_temp)]);
    if (!isOutdoor && p.target_temp !== null) targetData.push([ts, d(p.target_temp)]);
    if (!isOutdoor) backtestData.push([ts, p.predicted_temp != null ? d(p.predicted_temp) : null]);
    if (p.outdoor_temp !== null) outdoorData.push([ts, d(p.outdoor_temp)]);
    if (p.flow_temp != null) flowData.push([ts, d(p.flow_temp)]);
    if (!isOutdoor && p.device_setpoint != null) deviceTargetData.push([ts, d(p.device_setpoint)]);
    if (p.humidity != null) humidityData.push([ts, p.humidity]);
    if (!isOutdoor && p.humidify_target != null) humidifyTargetData.push([ts, p.humidify_target]);
    if (!isOutdoor && p.dehumidify_target != null)
      dehumidifyTargetData.push([ts, p.dehumidify_target]);
    if (p.co2 != null) co2Data.push([ts, p.co2]);
    if (p.pm25 != null) pm25Data.push([ts, p.pm25]);
    if (p.pm10 != null) pm10Data.push([ts, p.pm10]);
    if (targetBand && !isOutdoor) pushBand(p);
  }

  for (const p of forecast ?? []) {
    const ts = p.ts * 1000;
    if (!isOutdoor && p.target_temp !== null) targetData.push([ts, d(p.target_temp)]);
    if (!isOutdoor && p.predicted_temp !== null) predictedData.push([ts, d(p.predicted_temp)]);
    if (targetBand && !isOutdoor) pushBand(p);
  }

  const series: Array<Record<string, unknown>> = [
    {
      id: "room_temp",
      type: "line",
      name: localize("analytics.temperature", l),
      color: colors.temp,
      data: roomData,
      showSymbol: false,
      smooth: true,
      lineStyle: { width: 2 },
      yAxisIndex: 0,
    },
  ];

  if (!isOutdoor) {
    series.push({
      id: "target_temp",
      type: "line",
      name: localize("analytics.target", l),
      color: colors.target,
      data: targetData,
      showSymbol: false,
      smooth: false,
      // A target holds until the next sample: steps, so the reason overlays sit on it
      step: "end",
      lineStyle: { width: 2, type: "dashed" },
      yAxisIndex: 0,
    });
    // The target line in the colour of what set it, where that was not the schedule
    for (const group of TARGET_REASON_GROUPS) {
      const data = stretch(points, (p) =>
        p.target_temp != null && targetReasons(p).some((r) => group.reasons.includes(r))
          ? d(p.target_temp)
          : null,
      );
      if (!hasValue(data)) continue;
      series.push({
        id: `target_reason_${group.id}`,
        type: "line",
        name: localize(group.label, l),
        color: group.color,
        data,
        showSymbol: false,
        lineStyle: { width: 3 },
        yAxisIndex: 0,
        connectNulls: false,
      });
    }
  }

  if (hasValue(bandData)) {
    series.push(
      ...bandPair("target_band", bandBaseData, bandData, {
        name: localize("analytics.target_band", l),
        color: colors.target,
        areaStyle: { color: colors.target, opacity: 0.1 },
      }),
    );
  }

  for (const [side, base, data, color] of [
    ["cold", coldBaseData, coldData, colors.cool],
    ["warm", warmBaseData, warmData, colors.heat],
  ] as const) {
    if (!hasValue(data)) continue;
    series.push(
      ...bandPair(`target_band_${side}`, base, data, {
        name: "",
        areaStyle: { color, opacity: 0.07 },
      }),
    );
  }

  if (backtestData.some(([, v]) => v !== null)) {
    series.push({
      id: "backtest_temp",
      type: "line",
      name: localize("analytics.backtest", l),
      color: colors.neutral,
      data: backtestData,
      showSymbol: false,
      connectNulls: false,
      lineStyle: { width: 1.5, type: "dashed", opacity: 0.8 },
      yAxisIndex: 0,
    });
  }

  if (predictedData.length > 0) {
    series.push({
      id: "predicted_temp",
      type: "line",
      name: localize("analytics.prediction", l),
      color: colors.prediction,
      data: predictedData,
      showSymbol: false,
      smooth: true,
      lineStyle: { width: 2, type: "dotted" },
      yAxisIndex: 0,
    });
  }

  if (deviceTargetData.length > 0) {
    series.push({
      id: "device_target",
      type: "line",
      name: localize("analytics.device_setpoint", l),
      color: "rgb(156, 39, 176)",
      data: deviceTargetData,
      showSymbol: false,
      smooth: false,
      step: "end",
      lineStyle: { width: 1, type: "dashed" },
      yAxisIndex: 0,
    });
  }

  if (co2Data.length > 0) {
    series.push({
      id: "co2",
      type: "line",
      name: localize("analytics.co2", l),
      color: colors.neutral,
      data: co2Data,
      showSymbol: false,
      smooth: true,
      lineStyle: { width: 1.5 },
      panel: "co2",
    });
  }

  if (pm25Data.length > 0) {
    series.push({
      id: "pm25",
      type: "line",
      name: localize("analytics.pm25", l),
      color: "#e65100",
      data: pm25Data,
      showSymbol: false,
      smooth: true,
      lineStyle: { width: 1.8 },
      panel: "pm",
    });
  }

  if (pm10Data.length > 0) {
    series.push({
      id: "pm10",
      type: "line",
      name: localize("analytics.pm10", l),
      color: "#7e57c2",
      data: pm10Data,
      showSymbol: false,
      smooth: true,
      lineStyle: { width: 1.5, type: "dashed" },
      panel: "pm",
    });
  }

  if (outdoorData.length > 0) {
    series.push({
      id: "outdoor_temp",
      type: "line",
      name: localize("analytics.outdoor", l),
      color: colors.neutral,
      data: outdoorData,
      showSymbol: false,
      smooth: true,
      lineStyle: { width: 1.5 },
      panel: "outdoor",
    });
  }

  if (flowData.length > 0) {
    series.push({
      id: "flow_temp",
      type: "line",
      name: localize("analytics.flow", l),
      color: colors.neutral,
      data: flowData,
      showSymbol: false,
      smooth: true,
      lineStyle: { width: 1.5 },
      panel: "flow",
    });
  }

  const band = (on: (p: AnalyticsDataPoint) => boolean) =>
    stretch(points, (p) => (on(p) ? 999 : null));
  const heatingBandData = band((p) => p.mode === "heating");
  const coolingBandData = band((p) => p.mode === "cooling");
  const windowBandData = band((p) => p.window_open);
  const hasHeating = hasValue(heatingBandData);
  const hasCooling = hasValue(coolingBandData);
  const hasWindow = hasValue(windowBandData);

  if (hasHeating) {
    series.push({
      id: "heating_events",
      type: "line",
      name: localize("analytics.heating_period", l),
      color: colors.heat,
      data: heatingBandData,
      showSymbol: false,
      lineStyle: { width: 0 },
      areaStyle: { color: colors.heat, opacity: 0.55, origin: "start" },
      tooltip: { show: false },
      yAxisIndex: 0,
      z: -1,
      connectNulls: false,
    });
  }

  if (hasCooling) {
    series.push({
      id: "cooling_events",
      type: "line",
      name: localize("analytics.cooling_period", l),
      color: colors.cool,
      data: coolingBandData,
      showSymbol: false,
      lineStyle: { width: 0 },
      areaStyle: { color: colors.cool, opacity: 0.55, origin: "start" },
      tooltip: { show: false },
      yAxisIndex: 0,
      z: -1,
      connectNulls: false,
    });
  }

  if (hasWindow) {
    series.push({
      id: "window_events",
      type: "line",
      name: localize("analytics.window_open_period", l),
      color: colors.neutral,
      data: windowBandData,
      showSymbol: false,
      lineStyle: { width: 0 },
      areaStyle: { color: colors.neutral, opacity: 0.12, origin: "start" },
      tooltip: { show: false },
      yAxisIndex: 0,
      z: -1,
      connectNulls: false,
    });
  }

  if (humidityData.length > 0) {
    series.push({
      id: "humidity",
      type: "line",
      name: localize("analytics.humidity", l),
      color: HUMIDITY_COLOR,
      data: humidityData,
      showSymbol: false,
      smooth: true,
      lineStyle: { width: 2 },
      panel: "humidity",
    });
    const x0 = ctx.rangeStart;
    const x1 = chartAnchor + FORECAST_MS;
    // The good range as a fixed band, like the target range on the temperature: whether the
    // line is inside reads at a glance, an area under the curve said nothing about it
    const goodSpan = HUMIDITY_LEVELS.humid - HUMIDITY_LEVELS.dry;
    series.push(
      {
        id: "humidity_band_base",
        type: "line",
        name: "",
        data: [
          [x0, HUMIDITY_LEVELS.dry],
          [x1, HUMIDITY_LEVELS.dry],
        ],
        stack: "humidity_band",
        showSymbol: false,
        lineStyle: { width: 0 },
        tooltip: { show: false },
        silent: true,
        z: -1,
        panel: "humidity",
      },
      {
        id: "humidity_band",
        type: "line",
        name: "",
        data: [
          [x0, goodSpan],
          [x1, goodSpan],
        ],
        stack: "humidity_band",
        showSymbol: false,
        lineStyle: { width: 0 },
        areaStyle: { color: "rgba(76, 175, 80, 0.12)" },
        tooltip: { show: false },
        silent: true,
        z: -1,
        panel: "humidity",
      },
    );
    series.push({
      id: "humidity_limits",
      type: "line",
      name: "",
      color: "rgba(128, 128, 128, 0.6)",
      data: [
        [x0, HUMIDITY_LEVELS.dry],
        [x1, HUMIDITY_LEVELS.dry],
        [x1, null],
        [x0, HUMIDITY_LEVELS.humid],
        [x1, HUMIDITY_LEVELS.humid],
      ],
      showSymbol: false,
      lineStyle: { width: 1, type: "dashed" },
      panel: "humidity",
      tooltip: { show: false },
      silent: true,
      connectNulls: false,
      z: -1,
    });
    if (humidifyTargetData.length > 0) {
      series.push({
        id: "humidify_target",
        type: "line",
        name: localize("analytics.humidify_target", l),
        color: "#00acc1",
        data: humidifyTargetData,
        showSymbol: false,
        step: "end",
        lineStyle: { width: 1.5, type: "dashed" },
        panel: "humidity",
      });
    }
    if (dehumidifyTargetData.length > 0) {
      series.push({
        id: "dehumidify_target",
        type: "line",
        name: localize("analytics.dehumidify_target", l),
        color: "#9c27b0",
        data: dehumidifyTargetData,
        showSymbol: false,
        step: "end",
        lineStyle: { width: 1.5, type: "dashed" },
        panel: "humidity",
      });
    }
  }

  const priceData = points.flatMap((p): Array<[number, number]> =>
    p.price != null ? [[p.ts * 1000, p.price]] : [],
  );
  if (priceData.length > 0 && ctx.showPrice !== false && !isOutdoor) {
    series.push({
      id: "price",
      type: "line",
      name: localize("analytics.price", l),
      color: PRICE_COLOR,
      data: priceData,
      showSymbol: false,
      step: "end",
      lineStyle: { width: 2 },
      // No colour: line and area take the level colours of priceVisualMap
      areaStyle: { opacity: 0.15, origin: "start" },
      panel: "price",
    });
  }

  const nowMarker = {
    type: "line",
    name: "",
    color: NOW_MARKER_COLOR,
    data: [
      [chartAnchor, -999],
      [chartAnchor, 999],
    ],
    showSymbol: false,
    lineStyle: { width: 1, type: "dashed" },
    tooltip: { show: false },
    z: -2,
  };
  // Open windows and "now" run through every panel; placeOnPanels drops those not shown
  for (const panel of SUB_PANEL_ORDER) {
    if (!series.some((s) => s.panel === panel)) continue;
    if (hasWindow) {
      series.push({
        ...series.find((s) => s.id === "window_events"),
        id: `window_events_${panel}`,
        panel,
      });
    }
    series.push({ ...nowMarker, id: `now_marker_${panel}`, panel });
  }

  series.push({ ...nowMarker, id: "now_marker", yAxisIndex: 0 });

  return series;
}

/** Heating and cooling runs as a strip along the bottom of the temperature plot, once its bounds are known. */
export function placeEventStrips(
  series: Array<Record<string, unknown>>,
  yMin: number,
  yMax: number,
): Array<Record<string, unknown>> {
  const top = yMin + (yMax - yMin) * EVENT_STRIP_SHARE;
  return series.map((s) =>
    s.id === "heating_events" || s.id === "cooling_events"
      ? {
          ...s,
          data: (s.data as Array<[number, number | null]>).map(([t, v]) => [
            t,
            v == null ? null : top,
          ]),
        }
      : s,
  );
}

export function buildChartOptions(
  visibleY: number[],
  points: AnalyticsDataPoint[],
  ctx: ChartBuildContext,
): Record<string, unknown> {
  const { hass, language: l, chartAnchor, rangeStart, rangeEnd } = ctx;
  const panels = ctx.panels ?? [];
  const unit = tempUnit(hass);

  const yAxis: Record<string, unknown> = { type: "value", axisLabel: unitLabel(unit, hass) };

  if (visibleY.length > 0) {
    let minVal = Infinity;
    let maxVal = -Infinity;
    for (const v of visibleY) {
      if (v < minVal) minVal = v;
      if (v > maxVal) maxVal = v;
    }
    const range = maxVal - minVal;
    const pad = Math.max(range * 0.1, 0.5);
    // Whole degrees: half-degree bounds put "24.5" right on top of the "24" tick
    yAxis.min = Math.floor(minVal - pad);
    yAxis.max = Math.ceil(maxVal + pad);
  }

  const isLive = Math.abs(rangeEnd - Date.now()) < 3600_000;

  const timeAxis = {
    type: "time",
    min: rangeStart,
    max: isLive ? chartAnchor + FORECAST_MS : rangeEnd,
  };

  return {
    ...(panels.length > 0
      ? {
          xAxis: [
            { ...timeAxis, axisLabel: { show: false }, axisTick: { show: false } },
            ...panels.map((_, i) => ({
              ...timeAxis,
              gridIndex: i + 1,
              ...(i < panels.length - 1
                ? { axisLabel: { show: false }, axisTick: { show: false } }
                : {}),
            })),
          ],
          yAxis: [
            yAxis,
            ...panels.map((p, i) => panelAxis(p, points, i + 1, hass, ctx.priceUnit ?? "")),
          ],
          axisPointer: { link: [{ xAxisIndex: "all" }] },
          grid: [
            {
              top: MAIN_TOP,
              left: PANEL_LEFT,
              right: PANEL_RIGHT,
              bottom: PANEL_BOTTOM + panelsHeight(panels),
              outerBoundsMode: "none",
            },
            ...panels.map((p, i) => ({
              left: PANEL_LEFT,
              right: PANEL_RIGHT,
              bottom: PANEL_BOTTOM + panelsHeight(panels.slice(i + 1)),
              height: SUB_PANELS[p].height,
              outerBoundsMode: "none",
            })),
          ],
        }
      : {
          xAxis: timeAxis,
          yAxis,
          grid: { top: MAIN_TOP, left: 10, right: 10, bottom: 5, containLabel: true },
        }),
    ...zoomOptions(panels.map((_, i) => i + 1).concat(0), ctx.touch ?? false, ctx.zoomed ?? false),
    tooltip: {
      trigger: "axis",
      axisPointer: { snap: false },
      valueFormatter: (v: number | null) =>
        v == null ? "" : `${formatNumber(v, hass, 1)}\u00A0${unit}`,
      formatter: (
        params: Array<{
          seriesName: string;
          color: string;
          value: [number, number];
          seriesId: string;
        }>,
      ) => {
        if (!Array.isArray(params) || params.length === 0) return "";
        const clock = timeLocale(hass, l);
        // Over more than one day the time alone is ambiguous
        const time = (
          sameDayInZone(rangeStart, rangeEnd, clock.time_zone) ? formatClock : formatDayTime
        )(params[0].value[0], clock);
        const hidden = ctx.hidden ?? new Set<string>();
        let markup = `<div style="font-weight:500;margin-bottom:4px">${time}</div>`;
        // Rows per panel, each panel under its own heading, so a value reads with its plot
        const groups = new Map<SubPanel | "main", string[]>();
        const panelOf = (sid: string): SubPanel | "main" => {
          if (sid === "pm25" || sid === "pm10") return "pm";
          if (sid === "humidify_target" || sid === "dehumidify_target") return "humidity";
          return SUB_PANEL_ORDER.find((p) => SUB_PANELS[p].series === sid) ?? "main";
        };
        let roomVal: number | null = null;
        let predVal: number | null = null;
        const hoverTs = params[0].value[0] / 1000;
        let closest: AnalyticsDataPoint | null = null;
        let minDist = Infinity;
        for (const pt of points) {
          const dist = Math.abs(pt.ts - hoverTs);
          if (dist < minDist) {
            minDist = dist;
            closest = pt;
          }
        }
        for (const p of params) {
          const sid = (p.seriesId as string) ?? "";
          if (
            sid.endsWith("_events") ||
            sid.startsWith("target_band") ||
            sid.startsWith("target_reason_") ||
            sid.startsWith("humidity_band") ||
            sid === "humidity_limits" ||
            hidden.has(sid)
          ) {
            continue;
          }
          const v = p.value?.[1];
          if (v == null) continue;
          let value = `${formatNumber(v, hass, 1)}\u00A0${unit}`;
          if (sid === "humidity") {
            const level = humidityLevel(v);
            value = `${Math.round(v)}\u00A0%`;
            if (level !== "good") value += ` (${localize(`analytics.humidity_${level}`, l)})`;
          }
          if (sid === "humidify_target" || sid === "dehumidify_target") {
            value = `${Math.round(v)}\u00A0%`;
          }
          if (sid === "co2") value = `${formatNumber(v, hass, 0)}\u00A0ppm`;
          if (sid === "pm25" || sid === "pm10") value = `${formatNumber(v, hass, 1)}\u00A0µg/m³`;
          if (sid === "price") {
            value = new Intl.NumberFormat(l, { maximumSignificantDigits: 4 }).format(v);
            if (ctx.priceUnit) value += `\u00A0${ctx.priceUnit}`;
            const level = closest?.price_level;
            if (level === "cheap" || level === "normal" || level === "expensive") {
              value += ` (${localize(`settings.price_level_${level}`, l)})`;
            }
          }
          if (sid === "target_temp" && closest) {
            const reasons = targetReasons(closest).map((r) => localize(REASON_LABELS[r], l));
            if (reasons.length > 0) value += ` (${reasons.join(", ")})`;
          }
          const group = panelOf(sid);
          const rows = groups.get(group) ?? [];
          rows.push(
            `<div>${p.color ? `<span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:${p.color};margin-right:6px"></span>` : ""}${p.seriesName}: ${value}</div>`,
          );
          groups.set(group, rows);
          if (p.seriesId === "room_temp") roomVal = v;
          if (p.seriesId === "backtest_temp") predVal = v;
        }
        markup += (groups.get("main") ?? []).join("");
        if (roomVal !== null && predVal !== null) {
          const delta = roomVal - predVal;
          const sign = delta >= 0 ? "+" : "";
          markup += `<div style="border-top:1px solid rgba(128,128,128,0.3);margin-top:4px;padding-top:4px">${localize("analytics.backtest_delta", l)}: ${sign}${formatNumber(delta, hass, 2)}\u00A0${unit}</div>`;
        }
        for (const panel of SUB_PANEL_ORDER) {
          const rows = groups.get(panel);
          if (!rows) continue;
          markup += `<div style="border-top:1px solid rgba(128,128,128,0.3);margin-top:4px;padding-top:4px">${rows.join("")}</div>`;
        }
        if (closest) {
          const parts: string[] = [];
          // The device setpoint has its own row (legend entry "device setpoint")
          if (closest.mode === "heating") {
            const hp = closest.heating_power;
            if (hp != null && hp > 0 && hp < 100) {
              parts.push(`${localize("analytics.heating_period", l)} ${formatPercent(hp, hass)}`);
            } else {
              parts.push(localize("analytics.heating_period", l));
            }
          } else if (closest.mode === "cooling") {
            parts.push(localize("analytics.cooling_period", l));
          }
          if (closest.humidity_action === "humidifying") {
            const hp = closest.humidifying_power;
            if (hp != null && hp > 0 && hp < 100) {
              parts.push(
                `${localize("analytics.humidifying_period", l)} ${formatPercent(hp, hass)}`,
              );
            } else {
              parts.push(localize("analytics.humidifying_period", l));
            }
          } else if (closest.humidity_action === "dehumidifying") {
            parts.push(localize("analytics.dehumidifying_period", l));
          }
          if (closest.window_open) parts.push(localize("analytics.window_open_period", l));
          if (parts.length > 0) {
            markup += `<div style="border-top:1px solid rgba(128,128,128,0.3);margin-top:4px;padding-top:4px;opacity:0.75">${parts.join(" \u00B7 ")}</div>`;
          }
          if (closest.blind_position != null) {
            // Home Assistant's position (100 = open), as on the room page
            markup += `<div style="opacity:0.75">${localize("analytics.blind_position", l)} ${formatPercent(closest.blind_position, hass)}</div>`;
          }
        }
        // HA 2026.6's ha-chart-base pipes the tooltip formatter result through
        // Lit's render() (wrapLitTooltipFormatter). A returned string is
        // rendered as escaped text — the raw HTML shows up as code. Returning
        // an HTMLElement renders correctly there and is also a valid return
        // value for ECharts' html tooltip on older HA, so both paths work.
        const tooltipEl = document.createElement("div");
        tooltipEl.innerHTML = markup;
        return tooltipEl;
      },
    },
  };
}

/** Axis numbers with their unit, in the user's number format. */
function unitLabel(unit: string, hass: HomeAssistant, digits: Intl.NumberFormatOptions = {}) {
  const fmt = new Intl.NumberFormat(hass.language, { maximumFractionDigits: 1, ...digits });
  return {
    formatter: (v: number) => (unit ? `${fmt.format(v)}\u00A0${unit}` : fmt.format(v)),
  };
}

/** Outdoor or flow temperature on its own scale, in the display unit. */
function tempPanelAxis(
  points: AnalyticsDataPoint[],
  value: (p: AnalyticsDataPoint) => number | null | undefined,
  gridIndex: number,
  hass: HomeAssistant,
): Record<string, unknown> {
  const temps = points
    .map(value)
    .filter((t): t is number => t != null)
    .map((t) => toDisplay(t, hass));
  const min = temps.length > 0 ? temps.reduce((a, b) => Math.min(a, b)) : 0;
  const max = temps.length > 0 ? temps.reduce((a, b) => Math.max(a, b)) : 10;
  return {
    type: "value",
    gridIndex,
    min: Math.floor(min - 1),
    max: Math.ceil(max + 1),
    splitNumber: 2,
    axisLabel: unitLabel(tempUnit(hass), hass),
  };
}

/** From outdoor air (400 ppm) up, in steps of 500 ppm past the highest reading. */
function co2Axis(
  points: AnalyticsDataPoint[],
  gridIndex: number,
  hass: HomeAssistant,
): Record<string, unknown> {
  const high = points.reduce((m, p) => (p.co2 != null ? Math.max(m, p.co2) : m), 1000);
  const max = Math.ceil(high / 500) * 500;
  return {
    type: "value",
    gridIndex,
    min: 400,
    max,
    interval: (max - 400) / 2,
    axisLabel: unitLabel("", hass, { maximumFractionDigits: 0 }),
  };
}

/** Particulate matter (PM2.5 / PM10) in µg/m³ from 0 up to the nearest 25 µg/m³ step. */
function pmAxis(
  points: AnalyticsDataPoint[],
  gridIndex: number,
  hass: HomeAssistant,
): Record<string, unknown> {
  const high = points.reduce((m, p) => {
    let next = m;
    if (p.pm25 != null) next = Math.max(next, p.pm25);
    if (p.pm10 != null) next = Math.max(next, p.pm10);
    return next;
  }, 25);
  const max = Math.max(25, Math.ceil(high / 25) * 25);
  return {
    type: "value",
    gridIndex,
    min: 0,
    max,
    interval: max / 2,
    axisLabel: unitLabel("", hass, { maximumFractionDigits: 0 }),
  };
}

function panelAxis(
  panel: SubPanel,
  points: AnalyticsDataPoint[],
  gridIndex: number,
  hass: HomeAssistant,
  priceUnit: string,
): Record<string, unknown> {
  if (panel === "humidity")
    return { ...humidityAxis(points, gridIndex), axisLabel: unitLabel("%", hass) };
  if (panel === "outdoor") return tempPanelAxis(points, (p) => p.outdoor_temp, gridIndex, hass);
  if (panel === "flow") return tempPanelAxis(points, (p) => p.flow_temp, gridIndex, hass);
  if (panel === "co2") return co2Axis(points, gridIndex, hass);
  if (panel === "pm") return pmAxis(points, gridIndex, hass);
  // Price: whatever unit the source uses; bounds from the prices, the level bands reach far above
  const prices = points.map((p) => p.price).filter((v): v is number => v != null);
  const low = prices.length > 0 ? prices.reduce((a, b) => Math.min(a, b)) : 0;
  const high = prices.length > 0 ? prices.reduce((a, b) => Math.max(a, b)) : 1;
  // Round bounds to the magnitude of the span: 20-38 ct reads 20 / 30 / 40, not 19.2 / 39.9
  const span = Math.max(high - low, Math.abs(high) * 0.1, 1e-6);
  const step = 10 ** Math.floor(Math.log10(span));
  return {
    type: "value",
    gridIndex,
    min: Math.floor(low / step) * step,
    max: Math.ceil(high / step) * step,
    splitNumber: 2,
    // "ct/kWh" reads "38 ct" on the axis, the heading carries the whole unit
    axisLabel: unitLabel(priceUnit.split("/")[0].trim(), hass, {
      maximumFractionDigits: undefined,
      maximumSignificantDigits: 3,
    }),
  };
}
