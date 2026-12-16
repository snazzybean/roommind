import { LitElement, html, css, nothing, type PropertyValues } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import type { HomeAssistant } from "../../types";
import { localize } from "../../utils/localize";
import { tokens } from "../../styles/tokens";
import { tempRowStyles } from "../../styles/temp-row-styles";
import {
  MAX_TARGET_TEMP_C,
  MIN_TARGET_TEMP_C,
  tempUnit,
  toDisplay,
  usesFahrenheit,
} from "../../utils/temperature";
import {
  COVER_CLOSED,
  COVER_OPEN,
  DAY_MINUTES,
  DEFAULT_PREHEAT_MINUTES,
  MAX_PREHEAT_MINUTES,
  MIN_PREHEAT_MINUTES,
  SNAP_MINUTES,
  blockPosition,
  blockPreheat,
  blockTemps,
  timeRange,
  usesComfort,
  type BlockPreheat,
  type ScheduleBlock,
} from "../../utils/schedule-week";
import type { PreheatSides } from "../../utils/preheat-sides";
import { formatMinuteOfDay, timeLocale } from "../../utils/time-format";
import "../shared/rs-segmented";
import "../shared/rs-stepper";
import "../shared/rs-number-field";
import { trUi } from "../../utils/i18n";

export interface BlockTempChange {
  heat?: number;
  cool?: number;
  humidify?: number | null;
}

/**
 * Form for one schedule block (desktop popover, phone sheet): from/to, comfort or own
 * temperature, delete. Applies every valid change at once (no save button):
 * `block-times` `{ start, end }`, `block-split` `{ start, endNextDay }` for a range past
 * midnight, `block-temps` `{ temps }` (null = comfort, else only the sides that changed),
 * `block-delete`, `block-done`. A cover schedule's block (`cover`) has a position instead of a
 * temperature: `block-position` `{ position }`. A climate block also sets pre-heating before it:
 * `block-preheat` `{ preheat }` ("room", "on", "off" or a lead limit in minutes).
 * Events bubble but are not composed: the editor listens on the form itself.
 */
const PREHEAT_TITLES = {
  heat: "schedule_editor.preheat",
  cool: "schedule_editor.precool",
  both: "schedule_editor.preheat_precool",
} as const;

@customElement("rs-block-form")
export class RsBlockForm extends LitElement {
  @property({ attribute: false }) public hass!: HomeAssistant;
  @property({ attribute: false }) public block!: ScheduleBlock;
  /** The other blocks of the day, to name the one a new range would run into. */
  @property({ attribute: false }) public others: ScheduleBlock[] = [];
  /** Which own-temperature keys the rooms using this schedule need. */
  @property({ attribute: false }) public sides = { heat: true, cool: true };
  /** Own temperature preset when switching from comfort (HA unit system). */
  @property({ attribute: false }) public defaults = { heat: 21, cool: 24 };
  /** "Wohnzimmer 21–24 °C, Bad 22 °C" for the comfort hint. */
  @property({ type: String }) public comfortText = "";
  @property({ type: String }) public nextDayName = "";
  /** Changes when another block is opened: the draft starts over. */
  @property({ type: String }) public blockKey = "";
  /** Block of a cover schedule: position instead of temperature. */
  @property({ type: Boolean }) public cover = false;
  /** Optional schedule kind hint ("climate" | "ac" | "humidity" | "ventilation" | "cover" | ""). */
  @property({ type: String }) public scheduleKind = "";
  /** Every room uses the cover schedule only to allow shading: the position does not count. */
  @property({ type: Boolean }) public gateOnly = false;
  /** What the block's pre-heat choice controls in the rooms using it; "" hides it (no room starts early). */
  @property({ type: String }) public preheatSides: PreheatSides = "heat";

  @state() private _start = 0;
  @state() private _end = 60;
  @state() private _own = false;
  @state() private _heat = 21;
  @state() private _cool = 24;
  @state() private _humMode: "comfort" | "own" | "off" = "comfort";
  @state() private _humidify = 45;
  @state() private _position: number = COVER_CLOSED;
  @state() private _preheat: BlockPreheat = "room";
  /** Lead limit shown for "limit", kept while switching between the choices. */
  @state() private _preheatMinutes = DEFAULT_PREHEAT_MINUTES;

  static styles = [
    tokens,
    tempRowStyles,
    css`
      :host {
        display: block;
      }

      .times {
        display: grid;
        grid-template-columns: 1fr 1fr;
        gap: var(--rs-space-3);
      }

      label {
        display: flex;
        flex-direction: column;
        gap: var(--rs-space-1);
        font-size: var(--rs-font-sm);
        color: var(--secondary-text-color);
      }

      select {
        height: var(--rs-touch);
        padding: 0 var(--rs-space-2);
        border: 1px solid var(--rs-border);
        border-radius: var(--rs-radius-sm);
        background-color: var(--rs-surface);
        color: var(--primary-text-color);
        font: inherit;
        font-size: 16px;
        font-variant-numeric: tabular-nums;
      }

      /* the open list is drawn by the browser; without its own colours it stays light in dark mode */
      select option {
        background-color: var(--rs-surface);
        color: var(--primary-text-color);
      }

      select:focus-visible {
        outline: 2px solid var(--primary-color);
        outline-offset: 1px;
      }

      select[aria-invalid="true"] {
        border-color: var(--rs-err);
      }

      .error {
        display: flex;
        flex-direction: column;
        align-items: flex-start;
        gap: var(--rs-space-2);
        margin-top: var(--rs-space-2);
        font-size: var(--rs-font-sm);
        line-height: 1.4;
        color: var(--rs-err-text);
      }

      .section {
        margin-top: var(--rs-space-4);
      }

      .section-title {
        margin: 0 0 var(--rs-space-2);
        font-size: var(--rs-font-sm);
        color: var(--secondary-text-color);
      }

      .hint {
        margin: var(--rs-space-2) 0 0;
        font-size: var(--rs-font-sm);
        line-height: 1.4;
        color: var(--secondary-text-color);
      }

      .footer {
        display: flex;
        justify-content: space-between;
        align-items: center;
        gap: var(--rs-space-2);
        margin-top: var(--rs-space-4);
        padding-top: var(--rs-space-3);
        border-top: 1px solid var(--rs-border);
      }
    `,
  ];

  protected willUpdate(changed: PropertyValues<this>): void {
    if (changed.has("blockKey") || (changed.has("block") && !changed.get("block"))) {
      this._reset();
    } else if (changed.has("block") && this.block) {
      // Applied from outside (drag, keyboard) while the form is open.
      this._start = this.block.start;
      this._end = this.block.end;
    }
  }

  private _reset() {
    if (!this.block) return;
    this._start = this.block.start;
    this._end = this.block.end;
    const t = blockTemps(this.block);
    this._own = !usesComfort(this.block);
    this._heat = t.heat ?? t.single ?? this.defaults.heat;
    this._cool = t.cool ?? t.single ?? this.defaults.cool;
    if (t.humidify === 0) {
      this._humMode = "off";
      this._humidify = 45;
    } else if (t.humidify !== undefined) {
      this._humMode = "own";
      this._humidify = t.humidify;
    } else {
      this._humMode = "comfort";
      this._humidify = 45;
    }
    this._position = blockPosition(this.block) ?? COVER_CLOSED;
    this._preheat = blockPreheat(this.block);
    this._preheatMinutes =
      typeof this._preheat === "number" ? this._preheat : DEFAULT_PREHEAT_MINUTES;
  }

  render() {
    if (!this.block) return nothing;
    const l = this.hass.language;
    const error = this._timeError();
    return html`
      <div class="times">
        <label>
          ${localize("schedule_editor.from", l)}
          <select
            style=${`color-scheme: ${this.hass.themes?.darkMode ? "dark" : "light"}`}
            aria-invalid=${error ? "true" : "false"}
            @change=${(e: Event) => this._onTime("start", e)}
          >
            ${this._options(0, DAY_MINUTES - SNAP_MINUTES, this._start)}
          </select>
        </label>
        <label>
          ${localize("schedule_editor.to", l)}
          <select
            style=${`color-scheme: ${this.hass.themes?.darkMode ? "dark" : "light"}`}
            aria-invalid=${error ? "true" : "false"}
            aria-describedby="time-error"
            @change=${(e: Event) => this._onTime("end", e)}
          >
            ${this._options(SNAP_MINUTES, DAY_MINUTES, this._end)}
          </select>
        </label>
      </div>
      ${
        error
          ? html`<div class="error" id="time-error" role="alert">
              <span>${error}</span>
              ${
                this._end < this._start
                  ? html`<ha-button appearance="outlined" @click=${this._onSplit}
                      >${localize("schedule_editor.split", l)}</ha-button
                    >`
                  : nothing
              }
            </div>`
          : nothing
      }
      ${
        this.cover
          ? this._renderPosition()
          : html`${this._renderTemperature()}${this.preheatSides ? this._renderPreheat() : nothing}`
      }
      <div class="footer">
        <ha-button variant="danger" appearance="plain" @click=${this._onDelete}>
          <ha-icon slot="start" icon="mdi:delete-outline"></ha-icon>
          ${localize("schedule_editor.delete_block", l)}
        </ha-button>
        <ha-button @click=${this._onDone}>${localize("schedule.done", l)}</ha-button>
      </div>
    `;
  }

  private _renderTemperature() {
    const l = this.hass.language;
    if (this.scheduleKind === "ventilation") {
      return html`<div class="section">
        <p class="section-title">
          ${trUi("Wentylacja w tym przedziale godzin", "Ventilation in this time block")}
        </p>
        <p class="hint">
          ${trUi("W tym przedziale harmonogram wentylacji jest AKTYWNY (tryb wymuszony włącza wentylację; tryb bramki zezwala na pracę przy złej jakości powietrza).", "During this time block the ventilation schedule is ACTIVE (force mode runs ventilation; gate mode permits ventilation when air quality is bad).")}
        </p>
      </div>`;
    }
    const showTemp = this.scheduleKind !== "humidity";
    const showHumidity = this.scheduleKind !== "ac";
    return html`${
      showTemp
        ? html`<div class="section">
            <p class="section-title" id="temp-title">
              ${
                this.scheduleKind === "ac"
                  ? trUi("Temperatura chłodzenia (AC)", "AC Cooling Temperature")
                  : localize("schedule_editor.temperature", l)
              }
            </p>
            <rs-segmented
              .label=${localize("schedule_editor.temperature", l)}
              .options=${[
                { value: "comfort", label: localize("override.comfort", l), icon: "mdi:sofa" },
                {
                  value: "own",
                  label: localize("schedule_editor.own", l),
                  icon: "mdi:thermometer",
                },
              ]}
              .value=${this._own ? "own" : "comfort"}
              @value-changed=${this._onKind}
            ></rs-segmented>
            ${this._own ? this._renderOwn() : html`<p class="hint">${this._comfortHint()}</p>`}
          </div>`
        : nothing
    }
    ${
      showHumidity
        ? html`<div class="section">
            <p class="section-title">
              ${trUi("Nawilżacz w tym przedziale godzin", "Humidifier in this time block")}
            </p>
            <rs-segmented
              .label=${trUi("Nawilżacz", "Humidifier")}
              .options=${[
                {
                  value: "comfort",
                  label: localize("override.comfort", l),
                  icon: "mdi:air-humidifier",
                },
                {
                  value: "own",
                  label: localize("schedule_editor.own", l),
                  icon: "mdi:water-percent",
                },
                {
                  value: "off",
                  label: trUi("Wyłączony", "Off"),
                  icon: "mdi:air-humidifier-off",
                },
              ]}
              .value=${this._humMode}
              @value-changed=${this._onHumKind}
            ></rs-segmented>
            ${
              this._humMode === "own"
                ? html`<div class="temp-row cool">
                    <span>
                      <ha-icon icon="mdi:air-humidifier" aria-hidden="true"></ha-icon>
                      ${trUi("Nawilżaj poniżej", "Humidify below")}
                    </span>
                    <rs-stepper
                      .language=${l}
                      .label=${trUi("Nawilżaj poniżej", "Humidify below")}
                      .value=${this._humidify}
                      .min=${25}
                      .max=${75}
                      .step=${1}
                      .editable=${true}
                      unit="%"
                      @value-changed=${(e: CustomEvent<{ value: number }>) =>
                        this._onHumValue(e.detail.value)}
                    ></rs-stepper>
                  </div>`
                : this._humMode === "off"
                  ? html`<p class="hint">
                      ${trUi("Nawilżacz będzie całkowicie wyłączony w tych godzinach (np. w nocy).", "The humidifier will stay off during these hours (e.g. at night).")}
                    </p>`
                  : nothing
            }
          </div>`
        : nothing
    }`;
  }

  private _renderPreheat() {
    const l = this.hass.language;
    const kind = typeof this._preheat === "number" ? "limit" : this._preheat;
    const title = localize(PREHEAT_TITLES[this.preheatSides || "heat"], l);
    return html`<div class="section">
      <p class="section-title">${title}</p>
      <rs-segmented
        wrap
        .label=${title}
        .options=${[
          { value: "room", label: localize("schedule_editor.preheat_room", l) },
          { value: "on", label: localize("schedule_editor.preheat_on", l) },
          { value: "limit", label: localize("schedule_editor.preheat_limit", l) },
          { value: "off", label: localize("schedule_editor.preheat_off", l) },
        ]}
        .value=${kind}
        @value-changed=${this._onPreheatKind}
      ></rs-segmented>
      ${
        kind === "limit"
          ? html`<rs-number-field
              style="margin-top: var(--rs-space-3)"
              .label=${localize("schedule_editor.preheat_minutes", l)}
              suffix="min"
              .min=${MIN_PREHEAT_MINUTES}
              .max=${MAX_PREHEAT_MINUTES}
              .step=${5}
              .value=${this._preheatMinutes}
              @value-changed=${this._onPreheatMinutes}
            ></rs-number-field>`
          : nothing
      }
      <p class="hint">${localize(`schedule_editor.preheat_hint_${kind}`, l)}</p>
    </div>`;
  }

  private _renderPosition() {
    const l = this.hass.language;
    return html`<div class="section">
      <rs-number-field
        .label=${localize("schedule_editor.cover_position", l)}
        suffix="%"
        .min=${COVER_CLOSED}
        .max=${COVER_OPEN}
        .step=${1}
        .value=${this._position}
        .hint=${localize(
          this.gateOnly
            ? "schedule_editor.cover_position_gate"
            : "schedule_editor.cover_position_hint",
          l,
        )}
        @value-changed=${this._onPosition}
      ></rs-number-field>
    </div>`;
  }

  private _renderOwn() {
    const l = this.hass.language;
    const step = usesFahrenheit(this.hass) ? 1 : 0.5;
    const min = Math.ceil(toDisplay(MIN_TARGET_TEMP_C, this.hass));
    const max = Math.floor(toDisplay(MAX_TARGET_TEMP_C, this.hass));
    const both = this.sides.heat && this.sides.cool;
    return html`
      ${
        this.sides.heat
          ? html`<div class="temp-row heat">
              <span
                ><ha-icon icon="mdi:fire" aria-hidden="true"></ha-icon>${localize(
                  both ? "schedule_editor.heat_below" : "schedule_editor.target",
                  l,
                )}</span
              >
              <rs-stepper
                .language=${l}
                .label=${localize(both ? "schedule_editor.heat_below" : "schedule_editor.target", l)}
                .value=${this._heat}
                .min=${min}
                .max=${max}
                .step=${step}
                .editable=${true}
                .unit=${tempUnit(this.hass)}
                @value-changed=${(e: CustomEvent<{ value: number }>) =>
                  this._onTemp("heat", e.detail.value)}
              ></rs-stepper>
            </div>`
          : nothing
      }
      ${
        this.sides.cool
          ? html`<div class="temp-row cool">
              <span
                ><ha-icon icon="mdi:snowflake" aria-hidden="true"></ha-icon>${localize(
                  both ? "schedule_editor.cool_above" : "schedule_editor.target",
                  l,
                )}</span
              >
              <rs-stepper
                .language=${l}
                .label=${localize(both ? "schedule_editor.cool_above" : "schedule_editor.target", l)}
                .value=${this._cool}
                .min=${min}
                .max=${max}
                .step=${step}
                .editable=${true}
                .unit=${tempUnit(this.hass)}
                @value-changed=${(e: CustomEvent<{ value: number }>) =>
                  this._onTemp("cool", e.detail.value)}
              ></rs-stepper>
            </div>`
          : nothing
      }
    `;
  }

  private _comfortHint() {
    const l = this.hass.language;
    return this.comfortText
      ? localize("schedule_editor.comfort_hint", l, { rooms: this.comfortText })
      : localize("schedule_editor.comfort_hint_plain", l);
  }

  /** Quarter hours plus the current value when it is off the grid (made elsewhere). */
  private _options(from: number, to: number, current: number) {
    const values: number[] = [];
    for (let m = from; m <= to; m += SNAP_MINUTES) values.push(m);
    if (!values.includes(current)) values.push(current);
    values.sort((a, b) => a - b);
    const clock = timeLocale(this.hass);
    return values.map(
      (m) =>
        html`<option value=${String(m)} ?selected=${m === current}>
          ${formatMinuteOfDay(m, clock)}
        </option>`,
    );
  }

  private _timeError(): string {
    const l = this.hass.language;
    if (this._end < this._start) {
      const clock = timeLocale(this.hass);
      return localize("schedule_editor.error_before_start_midnight", l, {
        end: formatMinuteOfDay(DAY_MINUTES, clock),
        start: formatMinuteOfDay(0, clock),
        day: this.nextDayName,
      });
    }
    if (this._end === this._start) return localize("schedule_editor.error_empty", l);
    const clash = this.others.find((b) => b.start < this._end && this._start < b.end);
    if (clash) {
      return localize("schedule_editor.error_overlap", l, {
        range: timeRange(clash.start, clash.end, timeLocale(this.hass)),
      });
    }
    return "";
  }

  private _onTime(edge: "start" | "end", e: Event) {
    const value = Number((e.target as HTMLSelectElement).value);
    if (edge === "start") this._start = value;
    else this._end = value;
    if (!this._timeError()) this._fire("block-times", { start: this._start, end: this._end });
  }

  private _onSplit() {
    this._fire("block-split", { start: this._start, endNextDay: this._end });
  }

  private _onKind(e: CustomEvent<{ value: string }>) {
    this._own = e.detail.value === "own";
    // Switching to own writes every side the rooms need, with the values the steppers show.
    this._fire("block-temps", {
      temps: this._own
        ? {
            ...(this.sides.heat ? { heat: this._heat } : {}),
            ...(this.sides.cool ? { cool: this._cool } : {}),
          }
        : null,
    });
  }

  private _onHumKind(e: CustomEvent<{ value: string }>) {
    const mode = e.detail.value as "comfort" | "own" | "off";
    this._humMode = mode;
    const humidify = mode === "comfort" ? null : mode === "off" ? 0 : this._humidify;
    this._fire("block-temps", { temps: { humidify } });
  }

  private _onHumValue(v: number) {
    this._humidify = v;
    this._fire("block-temps", { temps: { humidify: v } });
  }

  private _onTemp(side: "heat" | "cool", v: number) {
    const temps: BlockTempChange = {};
    if (side === "heat") {
      this._heat = temps.heat = v;
      // A band never inverts: cooling above stays at or over heating below.
      if (this.sides.cool && this._cool < v) this._cool = temps.cool = v;
    } else {
      this._cool = temps.cool = v;
      if (this.sides.heat && this._heat > v) this._heat = temps.heat = v;
    }
    // Only the sides that moved: the other keeps its stored value or keeps following comfort.
    this._fire("block-temps", { temps });
  }

  private _onPreheatKind(e: CustomEvent<{ value: string }>) {
    const kind = e.detail.value;
    this._preheat = kind === "limit" ? this._preheatMinutes : (kind as BlockPreheat);
    this._fire("block-preheat", { preheat: this._preheat });
  }

  private _onPreheatMinutes(e: CustomEvent<{ value: number | null }>) {
    if (e.detail.value == null || e.detail.value <= 0) return;
    this._preheatMinutes = Math.max(
      MIN_PREHEAT_MINUTES,
      Math.min(MAX_PREHEAT_MINUTES, Math.round(e.detail.value)),
    );
    this._preheat = this._preheatMinutes;
    this._fire("block-preheat", { preheat: this._preheat });
  }

  private _onPosition(e: CustomEvent<{ value: number | null }>) {
    if (e.detail.value == null) return;
    this._position = e.detail.value;
    this._fire("block-position", { position: this._position });
  }

  private _onDelete() {
    this._fire("block-delete", {});
  }

  private _onDone() {
    this._fire("block-done", {});
  }

  private _fire(name: string, detail: unknown) {
    this.dispatchEvent(new CustomEvent(name, { detail, bubbles: true }));
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-block-form": RsBlockForm;
  }
}
