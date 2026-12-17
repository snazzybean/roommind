/**
 * rs-analytics-hybrid – Fork extension: Hybrid Master card in the Analytics tab.
 *
 * Shown while Hybrid Master is on. Draws, for the selected period, the master thermostat's real
 * setpoint and measured temperature, Hybrid Master's target and basis (its status sensors) and
 * optionally a comparison entity, from Home Assistant's own history. Below the chart: the
 * current status and the circulation TRV, the per-day figures and the energy-saving insights
 * (roommind/hybrid_master/insights, fetched at most every 30 minutes: it reads the room files).
 *
 * The chart input is rebuilt only when the data or the period changes. A plain `hass` update
 * (several per second) only re-renders the text, so the chart does not keep redrawing itself.
 */
import { LitElement, html, css, nothing, type PropertyValues } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import type { HomeAssistant } from "../../types";
import { localize, type TranslationKey } from "../../utils/localize";
import { tempUnit } from "../../utils/temperature";
import { panelBase } from "../../utils/panel-path";
import { hybridSettings, loadHybridWritten } from "../../utils/hybrid-master";
import type { HybridHeatDay, HybridMasterStatus } from "../../types";
import {
  buildHybridLines,
  dayColumns,
  hybridHistoryIds,
  hybridSensorIds,
  type HistoryResponse,
  type HybridLine,
  type SeriesKey,
} from "../../utils/hybrid-analytics";
import { insightText, type HybridInsights } from "../../utils/hybrid-insights";
import "../shared/rs-list-card";
import "../shared/rs-info-icon";

const INSIGHTS_REFRESH_MS = 30 * 60 * 1000;

// While the period ends "now", new history is fetched this often.
const LIVE_REFRESH_MS = 5 * 60 * 1000;

const STYLE: Record<SeriesKey, { color: string; dashed?: boolean; step: boolean; width: number }> =
  {
    setpoint: { color: "#ff9800", step: true, width: 2 },
    measured: { color: "#2196f3", step: false, width: 1.5 },
    target: { color: "#e91e63", step: true, width: 2, dashed: true },
    basis: { color: "#9e9e9e", step: true, width: 1 },
    compare: { color: "#4caf50", step: true, width: 2, dashed: true },
    supply: { color: "#f44336", step: false, width: 1 },
    return: { color: "#3f51b5", step: false, width: 1 },
    heat_power: { color: "#00bcd4", step: false, width: 1, dashed: true },
    boiler_power: { color: "#795548", step: false, width: 1, dashed: true },
  };

@customElement("rs-analytics-hybrid")
export class RsAnalyticsHybrid extends LitElement {
  @property({ attribute: false }) public hass!: HomeAssistant;
  @property({ type: Number }) public rangeStart = 0;
  @property({ type: Number }) public rangeEnd = 0;
  @state() private _lines: HybridLine[] = [];
  @state() private _ready = false;
  @state() private _error = false;
  private _request = 0;
  private _series: unknown[] = [];
  private _options: Record<string, unknown> = {};
  private _refreshTimer?: ReturnType<typeof setInterval>;
  private _quatt: Record<string, string> = {};
  @state() private _days: HybridHeatDay[] = [];
  @state() private _insights: HybridInsights | null = null;
  private _insightsAt = 0;
  private _daySeries: unknown[] = [];
  private _dayOptions: Record<string, unknown> = {};

  connectedCallback(): void {
    super.connectedCallback();
    void loadHybridWritten(this.hass).then(() => {
      this._ready = true;
      void this._load();
    });
    this._refreshTimer = setInterval(() => {
      if (!document.hidden && Date.now() - this.rangeEnd < LIVE_REFRESH_MS * 2) void this._load();
    }, LIVE_REFRESH_MS);
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    clearInterval(this._refreshTimer);
    this._refreshTimer = undefined;
  }

  protected willUpdate(changed: PropertyValues): void {
    if (changed.has("_lines") || changed.has("rangeStart") || changed.has("rangeEnd")) {
      this._buildChart();
    }
    if (changed.has("_days") || changed.has("rangeStart") || changed.has("rangeEnd")) {
      this._buildDayChart();
    }
  }

  protected updated(changed: PropertyValues): void {
    if (this._ready && (changed.has("rangeStart") || changed.has("rangeEnd"))) void this._load();
  }

  private _ids() {
    const cfg = hybridSettings();
    if (!cfg.enabled || !cfg.master_thermostat) return null;
    return {
      master: cfg.master_thermostat,
      ...hybridSensorIds(panelBase().slice(1)),
      compare: cfg.compare_entity,
      quatt: this._quatt,
    };
  }

  private async _load() {
    const ids = this._ids();
    if (!ids || !this.rangeStart || !this.rangeEnd) return;
    const request = ++this._request;
    if (hybridSettings().heat_source_driver === "quatt_cic") {
      try {
        const status = await this.hass.callWS<HybridMasterStatus>({
          type: "roommind/hybrid_master/status",
        });
        this._quatt = status.heat_source?.entities ?? {};
        ids.quatt = this._quatt;
        const days = status.heat_source?.history ?? [];
        // Only a new day changes the per-day chart; avoid a redraw otherwise.
        if (
          days.length !== this._days.length ||
          days[days.length - 1]?.date !== this._days[this._days.length - 1]?.date
        ) {
          this._days = days;
        }
      } catch (err) {
        // No Quatt lines then; the rest of the chart still works.
        // eslint-disable-next-line no-console
        console.debug("[RoomMind Hybrid] status:", err);
      }
    }
    if (Date.now() - this._insightsAt > INSIGHTS_REFRESH_MS) {
      this._insightsAt = Date.now();
      this.hass
        .callWS<HybridInsights>({ type: "roommind/hybrid_master/insights" })
        .then((insights) => {
          this._insights = insights;
        })
        .catch((err: unknown) => {
          // The card works without tips; try again at the next refresh.
          this._insightsAt = 0;
          // eslint-disable-next-line no-console
          console.debug("[RoomMind Hybrid] insights:", err);
        });
    }
    const end = Date.now() - this.rangeEnd < LIVE_REFRESH_MS * 2 ? Date.now() : this.rangeEnd;
    try {
      const history = await this.hass.callWS<HistoryResponse>({
        type: "history/history_during_period",
        start_time: new Date(this.rangeStart).toISOString(),
        end_time: new Date(end).toISOString(),
        entity_ids: hybridHistoryIds(ids),
        minimal_response: false,
        no_attributes: false,
        significant_changes_only: false,
      });
      if (request !== this._request) return; // a newer period was asked for meanwhile
      this._lines = buildHybridLines(history, ids);
      this._error = false;
    } catch (err) {
      // eslint-disable-next-line no-console
      console.debug("[RoomMind Hybrid] history:", err);
      this._error = true;
    }
  }

  private _buildChart() {
    const l = this.hass.language;
    const unit = tempUnit(this.hass);
    this._series = this._lines.map((line) => {
      const st = STYLE[line.key];
      return {
        type: "line",
        name: localize(`hybrid.analytics.${line.key}` as TranslationKey, l),
        data: line.points,
        step: st.step ? "end" : false,
        showSymbol: false,
        connectNulls: false,
        color: st.color,
        lineStyle: { width: st.width, type: st.dashed ? "dashed" : "solid" },
        yAxisIndex: line.axis,
      };
    });
    const hasPower = this._lines.some((line) => line.axis === 1);
    const hasWater = this._lines.some((line) => line.axis === 2);
    this._options = {
      animation: false,
      xAxis: { type: "time", min: this.rangeStart, max: Math.max(this.rangeEnd, Date.now()) },
      yAxis: [
        { type: "value", scale: true, axisLabel: { formatter: `{value} ${unit}` } },
        {
          type: "value",
          show: hasPower,
          min: 0,
          splitLine: { show: false },
          axisLabel: { formatter: "{value} W" },
        },
        {
          type: "value",
          show: hasWater,
          scale: true,
          position: "right",
          offset: hasPower ? 56 : 0,
          splitLine: { show: false },
          axisLabel: { formatter: `{value} ${unit}` },
        },
      ],
      tooltip: { trigger: "axis" },
      legend: { show: true, top: 0, type: "scroll" },
      grid: {
        top: 36,
        left: 8,
        right: hasWater && hasPower ? 64 : 16,
        bottom: 8,
        containLabel: true,
      },
    };
  }

  private _buildDayChart() {
    const l = this.hass.language;
    const cols = dayColumns(this._days, 30, { start: this.rangeStart, end: this.rangeEnd });
    this._daySeries = [
      {
        type: "bar",
        stack: "heat",
        name: localize("hybrid.analytics.day_hp", l),
        data: cols.hp,
        color: "#00bcd4",
      },
      {
        type: "bar",
        stack: "heat",
        name: localize("hybrid.analytics.day_boiler", l),
        data: cols.boiler,
        color: "#795548",
      },
      {
        type: "line",
        name: localize("hybrid.analytics.day_elec", l),
        data: cols.elec,
        color: "#ffc107",
        connectNulls: false,
        showSymbol: true,
      },
      {
        type: "line",
        name: localize("hybrid.analytics.day_heat_loss", l),
        data: cols.wPerK,
        yAxisIndex: 1,
        color: "#e91e63",
        connectNulls: false,
        showSymbol: true,
      },
    ];
    this._dayOptions = {
      animation: false,
      xAxis: { type: "category", data: cols.dates },
      yAxis: [
        { type: "value", min: 0, axisLabel: { formatter: "{value} kWh" } },
        {
          type: "value",
          min: 0,
          splitLine: { show: false },
          axisLabel: { formatter: "{value} W/K" },
        },
      ],
      tooltip: { trigger: "axis" },
      legend: { show: true, top: 0, type: "scroll" },
      grid: { top: 36, left: 8, right: 16, bottom: 8, containLabel: true },
    };
  }

  private _renderDays(l: string) {
    if (!this._days.length) return nothing;
    return html`<h4>${localize("hybrid.analytics.days_title", l)}</h4>
      <ha-chart-base
        .hass=${this.hass}
        .data=${this._daySeries}
        .options=${this._dayOptions}
        .height=${"240px"}
        style="height: 240px; --chart-max-height: 240px"
      ></ha-chart-base>`;
  }

  private _renderInsights(l: string) {
    const data = this._insights;
    if (!data) return nothing;
    const names = {
      area: (id: string) => this.hass.areas?.[id]?.name ?? id,
      entity: (id: string) => this._name(id),
    };
    const items = data.insights
      .map((insight) => ({ insight, text: insightText(insight, l, names) }))
      .filter((item) => item.text);
    const tips = items.filter((item) => item.insight.level === "tip").length;
    return html`<h4 class="title">
        ${localize("hybrid.insights.title", l)}
        <rs-info-icon .text=${localize("hybrid.insights.hint", l)}></rs-info-icon>
      </h4>
      ${
        data.days < 3
          ? html`<p class="note">
              ${localize("hybrid.insights.waiting", l, { days: String(data.days) })}
            </p>`
          : nothing
      }
      ${
        data.days >= 3 && !tips
          ? html`<p class="note">
              ${localize("hybrid.insights.none", l, { days: String(data.days) })}
            </p>`
          : nothing
      }
      ${
        items.length
          ? html`<ul class="insights">
              ${items.map(
                (item) =>
                  html`<li class=${item.insight.level}>
                    <ha-icon
                      .icon=${item.insight.level === "tip" ? "mdi:lightbulb-on-outline" : "mdi:information-outline"}
                    ></ha-icon>
                    <span>${item.text}</span>
                  </li>`,
              )}
            </ul>`
          : nothing
      }`;
  }

  private _name(entityId: string): string {
    return (this.hass.states[entityId]?.attributes?.friendly_name as string) || entityId;
  }

  private _renderCirculation(attrs: Record<string, unknown> | undefined, l: string) {
    if (!attrs || !("circulation_entities" in attrs)) return nothing;
    const held = (attrs.circulation_entities as string[] | null) ?? [];
    const minutes = Math.round(Number(attrs.circulation_minutes_today ?? 0));
    const text = held.length
      ? localize("hybrid.circulation.status_open", l, {
          name: held.map((e) => this._name(e)).join(", "),
        })
      : localize("hybrid.circulation.status_closed", l);
    return html`<p class="status">
      ${text} · ${localize("hybrid.circulation.minutes_today", l, { minutes: String(minutes) })}
    </p>`;
  }

  protected render() {
    const ids = this._ready ? this._ids() : null;
    if (!ids) return nothing;
    const l = this.hass.language;
    const status = this.hass.states[ids.status];
    const reason = status?.state;
    const reasonKey = `hybrid.reason.${reason}` as TranslationKey;
    const reasonText =
      reason && localize(reasonKey, l) !== reasonKey ? localize(reasonKey, l) : reason;
    const dryRun = Boolean(status?.attributes?.dry_run);

    return html`<rs-list-card
      .heading=${localize("hybrid.analytics.title", l)}
      .info=${localize("hybrid.analytics.info", l)}
    >
      <div class="wrap">
        ${
          reason
            ? html`<p class="status">
                ${reasonText}${
                  dryRun ? html` · <strong>${localize("hybrid.dry_run", l)}</strong>` : nothing
                }
              </p>`
            : nothing
        }
        ${this._renderCirculation(status?.attributes, l)}
        ${
          this._error
            ? html`<p class="note">${localize("hybrid.analytics.error", l)}</p>`
            : this._series.length
              ? html`<ha-chart-base
                  .hass=${this.hass}
                  .data=${this._series}
                  .options=${this._options}
                  .height=${"300px"}
                  style="height: 300px; --chart-max-height: 300px"
                ></ha-chart-base>`
              : html`<p class="note">${localize("hybrid.analytics.no_data", l)}</p>`
        }
        ${this._renderDays(l)} ${this._renderInsights(l)}
      </div>
    </rs-list-card>`;
  }

  static styles = css`
    .wrap {
      padding: 0 16px 16px;
    }
    .status {
      margin: 0 0 8px;
      font-size: 13px;
      color: var(--secondary-text-color);
    }
    h4 {
      margin: 16px 0 4px;
      font-size: 14px;
      font-weight: 500;
    }
    h4.title {
      display: flex;
      align-items: center;
      gap: 4px;
    }
    .insights {
      list-style: none;
      margin: 4px 0 0;
      padding: 0;
    }
    .insights li {
      display: flex;
      gap: 8px;
      align-items: flex-start;
      padding: 6px 0;
      font-size: 13px;
      line-height: 1.45;
      border-bottom: 1px solid var(--divider-color);
    }
    .insights li:last-child {
      border-bottom: none;
    }
    .insights ha-icon {
      --mdc-icon-size: 18px;
      flex: none;
      color: var(--secondary-text-color);
    }
    .insights li.tip ha-icon {
      color: var(--warning-color, #ff9800);
    }
    .note {
      margin: 8px 0;
      font-size: 13px;
      color: var(--secondary-text-color);
    }
  `;
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-analytics-hybrid": RsAnalyticsHybrid;
  }
}
