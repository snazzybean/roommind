/**
 * rs-analytics-hybrid – Fork extension: Hybrid Master card in the Analytics tab.
 *
 * Shown while Hybrid Master is on. Draws, for the selected period, the master thermostat's real
 * setpoint and measured temperature, Hybrid Master's target and basis (its status sensors) and
 * optionally a comparison entity, from Home Assistant's own history.
 */
import { LitElement, html, css, nothing, type PropertyValues } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import type { HomeAssistant } from "../../types";
import { localize, type TranslationKey } from "../../utils/localize";
import { tempUnit } from "../../utils/temperature";
import { panelBase } from "../../utils/panel-path";
import { hybridSettings, loadHybridWritten } from "../../utils/hybrid-master";
import {
  buildHybridLines,
  hybridSensorIds,
  type HistoryResponse,
  type HybridLine,
  type SeriesKey,
} from "../../utils/hybrid-analytics";
import "../shared/rs-list-card";

const STYLE: Record<SeriesKey, { color: string; dashed?: boolean; step: boolean; width: number }> =
  {
    setpoint: { color: "#ff9800", step: true, width: 2 },
    measured: { color: "#2196f3", step: false, width: 1.5 },
    target: { color: "#e91e63", step: true, width: 2, dashed: true },
    basis: { color: "#9e9e9e", step: true, width: 1 },
    compare: { color: "#4caf50", step: true, width: 2, dashed: true },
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

  connectedCallback(): void {
    super.connectedCallback();
    void loadHybridWritten(this.hass).then(() => {
      this._ready = true;
      void this._load();
    });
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
    };
  }

  private async _load() {
    const ids = this._ids();
    if (!ids || !this.rangeStart || !this.rangeEnd) return;
    const request = ++this._request;
    try {
      const history = await this.hass.callWS<HistoryResponse>({
        type: "history/history_during_period",
        start_time: new Date(this.rangeStart).toISOString(),
        end_time: new Date(this.rangeEnd).toISOString(),
        entity_ids: [ids.master, ids.target, ids.basis, ...(ids.compare ? [ids.compare] : [])],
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
    const unit = tempUnit(this.hass);

    const series = this._lines.map((line) => {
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
      };
    });
    const options = {
      xAxis: { type: "time", min: this.rangeStart, max: this.rangeEnd },
      yAxis: { type: "value", scale: true, axisLabel: { formatter: `{value} ${unit}` } },
      tooltip: { trigger: "axis" },
      legend: { show: true, top: 0, type: "scroll" },
      grid: { top: 36, left: 8, right: 16, bottom: 8, containLabel: true },
    };

    return html`<rs-list-card
      .heading=${localize("hybrid.analytics.title", l)}
      .info=${localize("hybrid.analytics.info", l)}
    >
      <div class="wrap">
        ${
          reason
            ? html`<p class="status">
                ${reasonText}${dryRun ? html` · <strong>${localize("hybrid.dry_run", l)}</strong>` : nothing}
              </p>`
            : nothing
        }
        ${
          this._error
            ? html`<p class="note">${localize("hybrid.analytics.error", l)}</p>`
            : series.length
              ? html`<ha-chart-base
                  .hass=${this.hass}
                  .data=${series}
                  .options=${options}
                  .height=${"300px"}
                  style="height: 300px; --chart-max-height: 300px"
                ></ha-chart-base>`
              : html`<p class="note">${localize("hybrid.analytics.no_data", l)}</p>`
        }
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
