import { LitElement, html, css, nothing, type PropertyValues } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import { tokens } from "../../styles/tokens";
import { formatMinutes } from "../../utils/format";
import {
  PREHEAT_LEAD_STEPS,
  leadAtStep,
  leadFraction,
  leadSliderView,
  maxLeadStepIndex,
} from "../../utils/preheat-lead-scale";
import { localize } from "../../utils/localize";

/**
 * Maximum pre-heat lead in minutes on a slider with finer steps for short leads
 * (`PREHEAT_LEAD_STEPS`), the value as text beside the label. `cap` (minutes) marks the
 * Priority slider's limit: a line at that lead, the track beyond it hatched, and the slider
 * stops at the last step within it. A stored lead past the limit is shown with the lead that
 * applies and left as it is until the slider is moved. Fires `value-changed` `{ value }`
 * (minutes) when the slider is let go.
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

      .raise {
        margin: var(--rs-space-1) 0 0;
        font-size: var(--rs-font-sm);
        color: var(--secondary-text-color);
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
    const l = this.language;
    const view = leadSliderView(this._drag ?? this.value, this.cap);
    const shown = formatMinutes(this._drag ?? this.value, l);
    // A stored lead past the limit stays as it is until the slider is moved
    const text =
      view.applies === null
        ? shown
        : localize("schedule_editor.preheat_applies", l, {
            value: shown,
            effective: formatMinutes(view.applies, l),
          });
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
          .value=${String(view.index)}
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
      ${
        this.cap === null
          ? nothing
          : html`<p class="raise">${localize("schedule_editor.preheat_raise", l)}</p>`
      }
    `;
  }

  /** Position the input may take: held at the Priority slider's limit. */
  private _held(input: HTMLInputElement): number {
    const index = Math.min(Number(input.value), maxLeadStepIndex(this.cap));
    if (Number(input.value) !== index) input.value = String(index);
    return index;
  }

  private _onInput(e: Event) {
    this._drag = leadAtStep(this._held(e.target as HTMLInputElement));
  }

  private _onChange(e: Event) {
    const value = leadAtStep(this._held(e.target as HTMLInputElement));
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
