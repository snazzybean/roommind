import { LitElement, html, css, nothing, type PropertyValues } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import type { HomeAssistant } from "../../types";
import { localize } from "../../utils/localize";
import { tokens } from "../../styles/tokens";
import {
  DEFAULT_PREHEAT_MINUTES,
  MAX_PREHEAT_MINUTES,
  MIN_PREHEAT_MINUTES,
} from "../../utils/schedule-week";
import { priorityLeadCap, sliderPreheatText } from "../../utils/preheat-sides";
import "../shared/rs-segmented";
import "../shared/rs-number-field";

/**
 * Content of the room's pre-heat lead dialog, while pre-heating is on: no limit, or limited to a
 * number of minutes like a schedule block. Fires `preheat-limit-changed` with `{ value }`
 * (minutes, null = no limit).
 */
@customElement("rs-room-preheat")
export class RsRoomPreheat extends LitElement {
  @property({ attribute: false }) public hass!: HomeAssistant;
  /** The room's lead limit in minutes; null = no limit of its own. */
  @property({ attribute: false }) public minutes: number | null = null;
  /** Intro text for the lead this controls (heating, cooling or both). */
  @property({ type: String }) public intro = "";
  /** Priority slider (settings), which caps the lead without a limit. */
  @property({ type: Number }) public comfortWeight = 70;

  /** Minutes shown for "Limited", kept while switching between the choices. */
  @state() private _minutes = DEFAULT_PREHEAT_MINUTES;

  static styles = [
    tokens,
    css`
      :host {
        display: block;
      }

      .intro,
      .hint {
        margin: 0 0 var(--rs-space-4);
        font-size: var(--rs-font-md);
        line-height: 1.5;
        color: var(--secondary-text-color);
      }

      .hint {
        margin: var(--rs-space-3) 0 0;
        font-size: var(--rs-font-sm);
      }
    `,
  ];

  protected willUpdate(changed: PropertyValues<this>): void {
    if (changed.has("minutes") && this.minutes != null) this._minutes = this.minutes;
  }

  render() {
    const l = this.hass.language;
    const kind = this.minutes != null ? "limit" : "on";
    const cap = kind === "on" ? priorityLeadCap(this.comfortWeight) : null;
    return html`
      <p class="intro">${this.intro}</p>
      <rs-segmented
        wrap
        .label=${localize("schedule.preheat_limit_label", l)}
        .options=${[
          { value: "on", label: localize("schedule_editor.preheat_on", l) },
          { value: "limit", label: localize("schedule_editor.preheat_limit", l) },
        ]}
        .value=${kind}
        @value-changed=${this._onKind}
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
              .value=${this._minutes}
              @value-changed=${this._onMinutes}
            ></rs-number-field>`
          : nothing
      }
      <p class="hint">${localize(`schedule.preheat_limit_hint_${kind}`, l)}</p>
      ${cap !== null ? html`<p class="hint">${sliderPreheatText(cap, l)}</p>` : nothing}
    `;
  }

  private _onKind(e: CustomEvent<{ value: string }>) {
    e.stopPropagation();
    this._fire(e.detail.value === "limit" ? this._minutes : null);
  }

  private _onMinutes(e: CustomEvent<{ value: number | null }>) {
    e.stopPropagation();
    if (e.detail.value == null || e.detail.value <= 0) return;
    this._minutes = Math.max(
      MIN_PREHEAT_MINUTES,
      Math.min(MAX_PREHEAT_MINUTES, Math.round(e.detail.value)),
    );
    this._fire(this._minutes);
  }

  private _fire(value: number | null) {
    this.dispatchEvent(
      new CustomEvent("preheat-limit-changed", {
        detail: { value },
        bubbles: true,
        composed: true,
      }),
    );
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-room-preheat": RsRoomPreheat;
  }
}
