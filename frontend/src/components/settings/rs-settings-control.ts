/**
 * rs-settings-control – Control settings: mode, comfort weight, thresholds, prediction, and the
 * general fan quiet hours.
 */
import { html, css, nothing } from "lit";
import { RsSettingsBase } from "./rs-settings-base";
import { numberRow } from "../shared/number-row";
import { customElement, property, state } from "lit/decorators.js";
import type { HomeAssistant } from "../../types";
import { localize } from "../../utils/localize";
import { preheatLeadHours } from "../../utils/constants";
import { formatHours } from "../../utils/format";
import "../shared/rs-segmented";
import "../shared/rs-info-icon";
import "../shared/rs-field";
import { QUIET_TIME, quietTimeField } from "../shared/quiet-time-field";

const CONTROL_DOCS_URL =
  "https://github.com/snazzybean/roommind/blob/main/docs/control-and-devices.md";

@customElement("rs-settings-control")
export class RsSettingsControl extends RsSettingsBase {
  @property({ attribute: false }) public hass!: HomeAssistant;
  @property({ type: String }) public controlMode: "mpc" | "bangbang" = "mpc";
  @property({ type: Number }) public comfortWeight = 70;
  @property({ type: Number }) public outdoorCoolingMin = 16;
  @property({ type: Number }) public outdoorHeatingMax = 22;
  @property({ type: Boolean }) public predictionEnabled = true;
  @property({ type: String }) public scheduleOffAction: "eco" | "off" = "eco";
  /** General fan quiet hours, "HH:MM": for rooms that switch them on without times of their own. */
  /** The general fan quiet hours, "" while not set (the default: none). */
  @property({ type: String }) public fanQuietStart = "";
  @property({ type: String }) public fanQuietEnd = "";
  /** Slider position while dragging, so the pre-heat line follows before the value is saved. */
  @state() private _dragWeight: number | null = null;

  render() {
    const l = this.hass.language;

    return html`
      <div class="settings-section first">
        <rs-field
          .label=${localize("settings.control_mode", l)}
          .info=${localize("settings.control_mode_hint", l)}
        >
          <rs-segmented
            .label=${localize("settings.control_mode", l)}
            .options=${[
              {
                value: "mpc",
                label: localize("settings.control_mode_mpc", l),
                icon: "mdi:brain",
              },
              {
                value: "bangbang",
                label: localize("settings.control_mode_simple", l),
                icon: "mdi:toggle-switch-outline",
              },
            ]}
            .value=${this.controlMode}
            @value-changed=${(e: CustomEvent<{ value: string }>) =>
              this._setControlMode(e.detail.value as "mpc" | "bangbang")}
          ></rs-segmented>
        </rs-field>
      </div>

      ${
        // The weight and the pre-heat lead only act in the MPC
        this.controlMode === "mpc"
          ? html`
              <div class="settings-section">
                <rs-field
                  .label=${localize("settings.comfort_weight", l)}
                  .info=${localize("settings.comfort_weight_hint", l)}
                >
                  <div class="slider-row">
                    <span class="slider-label"
                      >${localize("settings.comfort_weight_efficiency", l)}</span
                    >
                    <input
                      type="range"
                      aria-label=${localize("settings.comfort_weight", l)}
                      min="0"
                      max="100"
                      step="5"
                      .value=${String(this.comfortWeight)}
                      @input=${(e: Event) => {
                        const v = parseInt((e.target as HTMLInputElement).value, 10);
                        this._dragWeight = isNaN(v) ? null : v;
                      }}
                      @change=${(e: Event) => {
                        const v = parseInt((e.target as HTMLInputElement).value, 10);
                        this._dragWeight = null;
                        if (!isNaN(v) && v !== this.comfortWeight) this._fire("comfortWeight", v);
                      }}
                    />
                    <span class="slider-label"
                      >${localize("settings.comfort_weight_comfort", l)}</span
                    >
                  </div>
                </rs-field>
                <p class="preheat-lead">${this._preheatLeadText(l)}</p>
                <a class="helper-link" href=${CONTROL_DOCS_URL} target="_blank" rel="noreferrer">
                  ${localize("common.learn_more", l)}
                </a>
              </div>
            `
          : nothing
      }

      <div class="settings-section">
        <h3 class="section-title">${localize("settings.section_outdoor_limits", l)}</h3>
        ${numberRow({
          hass: this.hass,
          kind: "temperature",
          label: localize("settings.outdoor_cooling_min", l),
          info: localize("settings.outdoor_cooling_min_hint", l),
          min: -10,
          max: 40,
          value: this.outdoorCoolingMin,
          onChange: (v) => this._fire("outdoorCoolingMin", v),
        })}
        ${numberRow({
          hass: this.hass,
          kind: "temperature",
          label: localize("settings.outdoor_heating_max", l),
          info: localize("settings.outdoor_heating_max_hint", l),
          min: 0,
          max: 40,
          value: this.outdoorHeatingMax,
          onChange: (v) => this._fire("outdoorHeatingMax", v),
        })}
      </div>

      <div class="settings-section">
        <rs-list-row
          switch
          wrap
          .heading=${localize("settings.prediction_enabled", l)}
          .checked=${this.predictionEnabled}
          @toggle-changed=${(e: CustomEvent<boolean>) => this._fire("predictionEnabled", e.detail)}
        >
          <rs-info-icon
            slot="end"
            .text=${localize("settings.prediction_enabled_hint", l)}
          ></rs-info-icon>
        </rs-list-row>
      </div>

      <div class="settings-section">
        <span class="field-label">${localize("schedule.off_action_label", l)}</span>
        <rs-segmented
          wrap
          .label=${localize("schedule.off_action_label", l)}
          .options=${[
            { value: "eco", label: localize("schedule.off_action_eco", l), icon: "mdi:leaf" },
            { value: "off", label: localize("schedule.off_action_off", l), icon: "mdi:power" },
          ]}
          .value=${this.scheduleOffAction}
          @value-changed=${(e: CustomEvent<{ value: string }>) => {
            const val = e.detail.value as "eco" | "off";
            if (val && val !== this.scheduleOffAction) this._fire("scheduleOffAction", val);
          }}
        ></rs-segmented>
      </div>

      <div class="settings-section">
        <rs-field
          .label=${localize("settings.section_fan_quiet", l)}
          .info=${localize("settings.fan_quiet_hint", l)}
        >
          <div class="stack">
            <div class="threshold-grid">
              ${quietTimeField({
                hass: this.hass,
                label: localize("sensors.fan_quiet_start", l),
                value: this.fanQuietStart,
                clearable: true,
                onChange: (time) => this._fire("fanQuietStart", time),
              })}
              ${quietTimeField({
                hass: this.hass,
                label: localize("sensors.fan_quiet_end", l),
                value: this.fanQuietEnd,
                clearable: true,
                onChange: (time) => this._fire("fanQuietEnd", time),
              })}
            </div>
            ${
              !QUIET_TIME.test(this.fanQuietStart) || !QUIET_TIME.test(this.fanQuietEnd)
                ? html`<p class="note">${localize("settings.fan_quiet_unset", l)}</p>`
                : this.fanQuietStart === this.fanQuietEnd
                  ? html`<p class="note">${localize("sensors.fan_quiet_same", l)}</p>`
                  : nothing
            }
          </div>
        </rs-field>
      </div>
    `;
  }

  private _preheatLeadText(l: string): string {
    const hours = preheatLeadHours(this._dragWeight ?? this.comfortWeight);
    if (hours <= 0) return localize("settings.preheat_lead_none", l);
    return localize("settings.preheat_lead", l, {
      time: formatHours(hours, l),
    });
  }

  private _setControlMode(mode: "mpc" | "bangbang") {
    if (this.controlMode === mode) return;
    this._fire("controlMode", mode);
  }

  static styles = [
    RsSettingsBase.settingsBaseStyles,
    css`
      .preheat-lead {
        margin: 10px 0 0;
        font-size: 13px;
        font-weight: 500;
        color: var(--primary-text-color);
      }
      .slider-row {
        display: flex;
        align-items: center;
        gap: 8px;
      }
      .slider-row input[type="range"] {
        flex: 1;
        accent-color: var(--primary-color);
      }
      .slider-label {
        font-size: 12px;
        color: var(--secondary-text-color);
        white-space: nowrap;
      }
      .helper-link {
        display: inline-block;
        margin-top: 6px;
        font-size: 12px;
        color: var(--primary-color);
        text-decoration: none;
      }
      .helper-link:hover {
        text-decoration: underline;
      }
    `,
  ];
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-settings-control": RsSettingsControl;
  }
}
