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
import {
  priorityLeadCap,
  sliderPreheatLimit,
  sliderPreheatText,
  type RoomPreheat,
} from "../../utils/preheat-sides";
import "../shared/rs-segmented";
import "../shared/rs-lead-slider";

/**
 * Content of the room's pre-heat dialog: on, limited to a number of minutes, or off, like a
 * schedule block's choice. Fires `preheat-changed` with `{ value }` (a `RoomPreheat`).
 */
@customElement("rs-room-preheat")
export class RsRoomPreheat extends LitElement {
  @property({ attribute: false }) public hass!: HomeAssistant;
  @property({ attribute: false }) public preheat: RoomPreheat = "on";
  /** Intro text for the lead this controls (heating, cooling or both). */
  @property({ type: String }) public intro = "";
  /** What "Off" does for the lead this controls. */
  @property({ type: String }) public offText = "";
  /** Priority slider (settings), which limits the lead on top. */
  @property({ type: Number }) public comfortWeight = 70;

  /** Lead limit shown for "limit", kept while switching between the choices. */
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
    if (changed.has("preheat") && typeof this.preheat === "number") this._minutes = this.preheat;
  }

  render() {
    const l = this.hass.language;
    const kind = typeof this.preheat === "number" ? "limit" : this.preheat;
    const slider = sliderPreheatLimit(this.preheat, this.comfortWeight);
    return html`
      <p class="intro">${this.intro}</p>
      <rs-segmented
        wrap
        .label=${localize("schedule_editor.preheat", l)}
        .options=${[
          { value: "on", label: localize("schedule_editor.preheat_on", l) },
          { value: "limit", label: localize("schedule_editor.preheat_limit", l) },
          { value: "off", label: localize("schedule_editor.preheat_off", l) },
        ]}
        .value=${kind}
        @value-changed=${this._onKind}
      ></rs-segmented>
      ${
        kind === "limit"
          ? html`<rs-lead-slider
              style="margin-top: var(--rs-space-3)"
              .label=${localize("schedule_editor.preheat_minutes", l)}
              .language=${l}
              .value=${this._minutes}
              .cap=${priorityLeadCap(this.comfortWeight)}
              @value-changed=${this._onMinutes}
            ></rs-lead-slider>`
          : nothing
      }
      ${kind === "off" && this.offText ? html`<p class="hint">${this.offText}</p>` : nothing}
      ${
        slider !== null && kind !== "limit"
          ? html`<p class="hint">${sliderPreheatText(slider, l)}</p>`
          : nothing
      }
    `;
  }

  private _onKind(e: CustomEvent<{ value: string }>) {
    e.stopPropagation();
    const kind = e.detail.value;
    this._fire(kind === "limit" ? this._minutes : (kind as RoomPreheat));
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

  private _fire(value: RoomPreheat) {
    this.dispatchEvent(
      new CustomEvent("preheat-changed", { detail: { value }, bubbles: true, composed: true }),
    );
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-room-preheat": RsRoomPreheat;
  }
}
