import { LitElement, html, css, nothing } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import type { ClimateMode, HeatSourceMode, HomeAssistant, RoomConfig } from "../types";
import { localize } from "../utils/localize";
import { errorText } from "../utils/errors";
import { formatHours } from "../utils/format";
import { formatClock } from "../utils/room-state";
import { serverNow } from "../utils/server-clock";
import { timeLocale } from "../utils/time-format";
import { tokens } from "../styles/tokens";
import type { RsSegmentOption } from "./shared/rs-segmented";
import "./shared/rs-segmented";

const DURATIONS_H = [1, 2, 4];
const NEXT = "next";
const PERMANENT = "perm";
const OPTIMISTIC_TIMEOUT_MS = 15000;

type SourceChoice = "schedule" | HeatSourceMode;

/** Independent manual override of the source selected by the weekly source schedule. */
@customElement("rs-heat-source-override-section")
export class RsHeatSourceOverrideSection extends LitElement {
  @property({ attribute: false }) public hass!: HomeAssistant;
  @property({ attribute: false }) public config!: RoomConfig;
  @property() public language = "en";
  @property() public climateMode: ClimateMode = "auto";
  @property({ type: Boolean }) public disabled = false;

  @state() private _pending: Exclude<SourceChoice, "schedule"> | null = null;
  @state() private _error = "";
  @state() private _optimistic: { source: HeatSourceMode; until: number | null } | null = null;
  @state() private _optimisticClear = false;
  private _optimisticSince = 0;

  static styles = [
    tokens,
    css`
      :host {
        display: block;
      }
      .qlabel {
        font-size: var(--rs-font-sm);
        color: var(--secondary-text-color);
        margin: var(--rs-space-4) 0 6px;
      }
      .note,
      .status {
        margin-top: var(--rs-space-2);
        font-size: var(--rs-font-sm);
        color: var(--secondary-text-color);
      }
      .waiting {
        color: var(--warning-color);
      }
      .error {
        color: var(--rs-err-text);
        font-size: var(--rs-font-sm);
        margin-top: var(--rs-space-2);
      }
      ha-button {
        margin-top: var(--rs-space-2);
      }
    `,
  ];

  updated(changed: Map<string, unknown>) {
    if (!changed.has("config") || !this.config?.live) return;
    const live = this.config.live;
    const expired = Date.now() - this._optimisticSince > OPTIMISTIC_TIMEOUT_MS;
    if (
      this._optimistic &&
      ((live.heat_source_override === this._optimistic.source &&
        live.heat_source_override_until === this._optimistic.until) ||
        expired)
    ) {
      this._optimistic = null;
    }
    if (this._optimisticClear && (!live.heat_source_override || expired)) {
      this._optimisticClear = false;
    }
  }

  private get _activeOverride(): { source: HeatSourceMode; until: number | null } | null {
    if (this._optimisticClear) return null;
    if (this._optimistic) return this._optimistic;
    const source = this.config?.live?.heat_source_override;
    return source ? { source, until: this.config.live?.heat_source_override_until ?? null } : null;
  }

  render() {
    const l = this.language;
    const active = this._activeOverride;
    const value: SourceChoice = this._pending ?? active?.source ?? "schedule";
    const options: RsSegmentOption[] = [
      {
        value: "schedule",
        label: localize("heat_source.mode_schedule", l),
        icon: "mdi:calendar-clock",
      },
      { value: "auto", label: localize("heat_source.mode_auto", l), icon: "mdi:autorenew" },
      { value: "ac", label: localize("heat_source.mode_ac", l), icon: "mdi:air-conditioner" },
      {
        value: "radiators",
        label: localize("heat_source.mode_radiators", l),
        icon: "mdi:radiator",
      },
    ].map((option) => ({
      ...option,
      disabled: (this.disabled && !active) || (this.climateMode === "cool_only" && !active),
    }));
    return html`
      <div class="qlabel">${localize("heat_source.override_label", l)}</div>
      <rs-segmented
        wrap
        .label=${localize("heat_source.override_label", l)}
        .options=${options}
        .value=${value}
        @value-changed=${this._onChoice}
      ></rs-segmented>
      ${this._renderConfigurationWarning()} ${this._renderStatus()}
      ${this._pending ? this._renderDurations() : nothing}
      ${
        this.disabled && !active
          ? html`<div class="note">${localize("detail.override.control_off", l)}</div>`
          : nothing
      }
      ${this._error ? html`<div class="error" role="alert">${this._error}</div>` : nothing}
    `;
  }

  private _renderConfigurationWarning() {
    const warning = this.config?.live?.heat_source_configuration_warning;
    return warning ? html`<div class="waiting" role="alert">${warning}</div>` : nothing;
  }

  private _renderStatus() {
    const l = this.language;
    const live = this.config?.live;
    const active = this._activeOverride;
    if (active) {
      const until = active.until
        ? formatClock(active.until, timeLocale(this.hass, l))
        : localize("hero.permanent", l);
      return html`<div class="status">
        ${localize("heat_source.override_active", l, {
          mode: this._modeLabel(active.source),
          time: until,
        })}
        ${
          live?.heat_source_waiting
            ? html`<div class="waiting">${localize("heat_source.waiting", l)}</div>`
            : nothing
        }
      </div>`;
    }
    const mode = this._modeLabel(live?.heat_source_mode ?? "auto");
    const next = live?.heat_source_next_change;
    return html`<div class="status">
      ${
        live?.heat_source_mode_origin === "schedule"
          ? localize("heat_source.following_schedule", l, { mode })
          : localize("heat_source.default_auto", l)
      }
      ${
        next && next > serverNow() / 1000
          ? html`<div>
              ${localize("heat_source.next_change", l, {
                time: formatClock(next, timeLocale(this.hass, l)),
              })}
            </div>`
          : nothing
      }
    </div>`;
  }

  private _renderDurations() {
    const l = this.language;
    const options: RsSegmentOption[] = DURATIONS_H.map((hours) => ({
      value: String(hours),
      label: formatHours(hours, l),
    }));
    const next = this.config?.live?.heat_source_next_change;
    if (next && next > serverNow() / 1000) {
      options.push({
        value: NEXT,
        label: localize("heat_source.until_change", l, {
          time: formatClock(next, timeLocale(this.hass, l)),
        }),
      });
    }
    options.push({ value: PERMANENT, label: localize("hero.permanent", l) });
    return html`
      <div class="qlabel">${localize("detail.override.duration", l)}</div>
      <rs-segmented
        size="sm"
        wrap
        .label=${localize("detail.override.duration", l)}
        .options=${options}
        .value=${null}
        @value-changed=${this._onDuration}
      ></rs-segmented>
    `;
  }

  private _onChoice(event: CustomEvent<{ value: SourceChoice }>) {
    event.stopPropagation();
    this._error = "";
    const value = event.detail.value;
    if (value === "schedule") {
      this._pending = null;
      if (this._activeOverride) void this._clear();
      return;
    }
    this._pending = this._pending === value ? null : value;
  }

  private _onDuration(event: CustomEvent<{ value: string }>) {
    event.stopPropagation();
    const value = event.detail.value;
    if (value === NEXT) void this._activate({ untilScheduleChange: true });
    else if (value === PERMANENT) void this._activate({ permanent: true });
    else void this._activate({ hours: Number(value) });
  }

  private async _activate(end: {
    hours?: number;
    permanent?: boolean;
    untilScheduleChange?: boolean;
  }) {
    if (!this._pending) return;
    const source = this._pending;
    const next = end.untilScheduleChange ? this.config.live?.heat_source_next_change : null;
    const until = next ?? (end.hours ? serverNow() / 1000 + end.hours * 3600 : null);
    const previous = this._optimistic;
    this._optimistic = { source, until };
    this._optimisticClear = false;
    this._optimisticSince = Date.now();
    this._pending = null;
    this._error = "";
    const message: Record<string, unknown> = {
      type: "roommind/heat_source_override/set",
      area_id: this.config.area_id,
      source,
    };
    if (end.hours) message.duration = end.hours;
    if (end.permanent) message.permanent = true;
    if (end.untilScheduleChange) message.until_schedule_change = true;
    try {
      await this.hass.callWS(message);
      this._fireRoomUpdated();
    } catch (error) {
      this._optimistic = previous;
      this._error = errorText(
        error,
        localize("heat_source.error_set", this.language),
        this.language,
      );
    }
  }

  private async _clear() {
    this._optimisticClear = true;
    this._optimistic = null;
    this._optimisticSince = Date.now();
    this._pending = null;
    this._error = "";
    try {
      await this.hass.callWS({
        type: "roommind/heat_source_override/clear",
        area_id: this.config.area_id,
      });
      this._fireRoomUpdated();
    } catch (error) {
      this._optimisticClear = false;
      this._error = errorText(
        error,
        localize("heat_source.error_clear", this.language),
        this.language,
      );
    }
  }

  private _modeLabel(mode: HeatSourceMode): string {
    return localize(`heat_source.mode_${mode}`, this.language);
  }

  private _fireRoomUpdated() {
    this.dispatchEvent(new CustomEvent("room-updated", { bubbles: true, composed: true }));
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-heat-source-override-section": RsHeatSourceOverrideSection;
  }
}
