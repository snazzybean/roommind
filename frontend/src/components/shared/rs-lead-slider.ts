import { LitElement, html, css, nothing, type PropertyValues } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import { tokens } from "../../styles/tokens";
import { formatMinutes } from "../../utils/format";
import {
  PREHEAT_LEAD_STEPS,
  leadAtStep,
  leadFraction,
  leadStepIndex,
} from "../../utils/preheat-lead-scale";

/**
 * Maximum pre-heat lead in minutes on a slider with finer steps for short leads
 * (`PREHEAT_LEAD_STEPS`), the value as text beside the label. `cap` (minutes) marks the
 * Priority slider's limit: a line at that lead and the track beyond it hatched. Fires
 * `value-changed` `{ value }` (minutes) when the slider is let go.
 */
@customElement("rs-lead-slider")
export class RsLeadSlider extends LitElement {
  @property({ type: String }) public label = "";
  @property({ type: String }) public language = "en";
  @property({ type: Number }) public value = 60;
  /** Lead the Priority slider allows (minutes); null = no mark. */
  @property({ attribute: false }) public cap: number | null = null;

  /** Lead while dragging, shown before it is saved. */
  @state() private _drag: number | null = null;

  static styles = [
    tokens,
    css`
      :host {
        display: block;
        /* Native thumb width: the track's ends sit half a thumb in from the edges */
        --rs-lead-thumb: 16px;
      }

      .head {
        display: flex;
        justify-content: space-between;
        align-items: baseline;
        gap: var(--rs-space-2);
        font-size: var(--rs-font-md);
        color: var(--primary-text-color);
      }

      .value {
        font-weight: 500;
        white-space: nowrap;
      }

      .track {
        position: relative;
        margin-top: var(--rs-space-1);
      }

      input[type="range"] {
        width: 100%;
        margin: 0;
        min-height: 32px;
        accent-color: var(--primary-color);
      }

      .beyond,
      .cap {
        position: absolute;
        top: 50%;
        pointer-events: none;
      }

      .beyond {
        right: calc(var(--rs-lead-thumb) / 2);
        height: 6px;
        transform: translateY(-50%);
        border-radius: 3px;
        background: repeating-linear-gradient(
          -45deg,
          var(--disabled-text-color, #9e9e9e) 0 3px,
          transparent 3px 6px
        );
        opacity: 0.8;
      }

      .cap {
        width: 2px;
        height: 18px;
        transform: translate(-50%, -50%);
        border-radius: 1px;
        background: var(--secondary-text-color);
      }
    `,
  ];

  protected willUpdate(changed: PropertyValues<this>): void {
    if (changed.has("value")) this._drag = null;
  }

  render() {
    const shown = this._drag ?? this.value;
    const text = formatMinutes(shown, this.language);
    const at =
      this.cap === null
        ? null
        : `calc(var(--rs-lead-thumb) / 2 + (100% - var(--rs-lead-thumb)) * ${leadFraction(this.cap)})`;
    return html`
      <div class="head">
        <span id="label">${this.label}</span>
        <span class="value" aria-hidden="true">${text}</span>
      </div>
      <div class="track">
        <input
          type="range"
          aria-labelledby="label"
          aria-valuetext=${text}
          min="0"
          max=${PREHEAT_LEAD_STEPS.length - 1}
          step="1"
          .value=${String(leadStepIndex(shown))}
          @input=${this._onInput}
          @change=${this._onChange}
        />
        ${
          at === null
            ? nothing
            : html`<div class="beyond" style="left: ${at}"></div>
                <div class="cap" style="left: ${at}"></div>`
        }
      </div>
    `;
  }

  private _onInput(e: Event) {
    this._drag = leadAtStep(Number((e.target as HTMLInputElement).value));
  }

  private _onChange(e: Event) {
    const value = leadAtStep(Number((e.target as HTMLInputElement).value));
    this._drag = null;
    if (value === this.value) return;
    this.dispatchEvent(
      new CustomEvent("value-changed", { detail: { value }, bubbles: true, composed: true }),
    );
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-lead-slider": RsLeadSlider;
  }
}
