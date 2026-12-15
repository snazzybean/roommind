import { LitElement, css, html, nothing } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import type { HeatPlantConfig, HomeAssistant } from "../../types";
import { tr } from "../../utils/i18n";
import "../shared/rs-edit-dialog";
import "./rs-boiler-schematic";
import {
  type QuizAnswers,
  type QuizStep,
  type Txt,
  quizDefaults,
  quizSummary,
  quizToPlant,
  quizToSchematic,
  setAnswer,
  visibleSteps,
} from "./setup-quiz";
import type { Schematic } from "./schematic-model";

/**
 * Quick setup quiz: one question per screen, the drawing is built from the answers.
 * Fires `quiz-done` with `{ answers }`, and `quiz-skip` when the user wants a ready layout instead.
 */
@customElement("rs-setup-quiz")
export class RsSetupQuiz extends LitElement {
  @property({ attribute: false }) public hass!: HomeAssistant;
  /** Answers to start from (the user's own when the quiz is run again). */
  @property({ attribute: false }) public answers?: QuizAnswers;
  /** Plant the preview is drawn for (name, entities); answers override its type and drawing. */
  @property({ attribute: false }) public plant?: HeatPlantConfig;
  /** Run again on an existing source: no "skip to layouts", the button says "Apply". */
  @property({ type: Boolean }) public rerun = false;
  @property({ attribute: false }) public previous?: Schematic;

  @state() private _a: QuizAnswers = quizDefaults();
  @state() private _i = 0;
  private _timer?: number;

  static styles = css`
    .quiz {
      display: flex;
      flex-direction: column;
      gap: 14px;
      min-width: min(620px, 86vw);
    }
    .progress {
      display: flex;
      align-items: center;
      gap: 10px;
      font-size: 12px;
      color: var(--secondary-text-color);
    }
    .track {
      flex: 1;
      height: 4px;
      border-radius: 2px;
      background: var(--divider-color, #444);
      overflow: hidden;
    }
    .fill {
      height: 100%;
      background: var(--primary-color);
      transition: width 0.25s ease;
    }
    h3 {
      margin: 0;
      font-size: 20px;
      font-weight: 500;
    }
    .hint {
      margin: -6px 0 0;
      font-size: 13px;
      color: var(--secondary-text-color);
    }
    .opts {
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(180px, 1fr));
      gap: 8px;
    }
    .opt {
      display: flex;
      align-items: center;
      gap: 10px;
      padding: 12px;
      border-radius: 10px;
      border: 1px solid var(--divider-color, #444);
      background: var(--card-background-color, transparent);
      color: var(--primary-text-color);
      font: inherit;
      font-size: 14px;
      text-align: left;
      cursor: pointer;
    }
    .opt:hover {
      border-color: var(--primary-color);
    }
    .opt.on {
      border-color: var(--primary-color);
      background: color-mix(in srgb, var(--primary-color) 16%, transparent);
    }
    .opt ha-icon {
      --mdc-icon-size: 22px;
      color: var(--primary-color);
      flex: none;
    }
    .opt .box {
      width: 16px;
      height: 16px;
      border-radius: 4px;
      border: 2px solid var(--secondary-text-color);
      flex: none;
    }
    .opt.on .box {
      background: var(--primary-color);
      border-color: var(--primary-color);
    }
    .num {
      display: flex;
      align-items: center;
      gap: 8px;
    }
    .num input {
      width: 160px;
      padding: 10px 12px;
      font: inherit;
      font-size: 18px;
      border-radius: 8px;
      border: 1px solid var(--divider-color, #444);
      background: transparent;
      color: var(--primary-text-color);
    }
    .nav {
      display: flex;
      align-items: center;
      gap: 8px;
      border-top: 1px solid var(--divider-color, #444);
      padding-top: 12px;
    }
    .nav .spacer {
      flex: 1;
    }
    button.btn {
      padding: 8px 14px;
      border-radius: 8px;
      border: 1px solid var(--divider-color, #444);
      background: transparent;
      color: var(--primary-text-color);
      font: inherit;
      cursor: pointer;
    }
    button.btn.primary {
      background: var(--primary-color);
      border-color: var(--primary-color);
      color: var(--text-primary-color, #fff);
    }
    button.link {
      border: none;
      background: none;
      color: var(--secondary-text-color);
      font: inherit;
      font-size: 13px;
      text-decoration: underline;
      cursor: pointer;
      padding: 0;
    }
    .summary {
      margin: 0;
      padding-left: 18px;
      font-size: 13px;
      color: var(--secondary-text-color);
      columns: 2 260px;
    }
    .preview {
      max-height: 340px;
      overflow: auto;
      border-radius: 10px;
    }
  `;

  connectedCallback(): void {
    super.connectedCallback();
    this._a = this.answers ? { ...this.answers } : quizDefaults();
    this._i = 0;
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    if (this._timer) window.clearTimeout(this._timer);
  }

  private _t(pl: string, en: string): string {
    return tr(this.hass?.language, pl, en);
  }

  private _x(t: Txt): string {
    return this._t(t.pl, t.en);
  }

  private get _steps(): QuizStep[] {
    return visibleSteps(this._a);
  }

  private _set(step: QuizStep, value: unknown) {
    this._a = setAnswer(this._a, step.key, value);
  }

  private _next = () => {
    if (this._timer) window.clearTimeout(this._timer);
    this._i = Math.min(this._i + 1, this._steps.length);
  };

  private _back = () => {
    if (this._timer) window.clearTimeout(this._timer);
    this._i = Math.max(0, this._i - 1);
  };

  private _pickSingle(step: QuizStep, value: string) {
    this._set(step, value);
    // one tap answers a single-choice question
    if (this._timer) window.clearTimeout(this._timer);
    this._timer = window.setTimeout(this._next, 180);
  }

  private _toggle(step: QuizStep, value: string) {
    const cur = (this._a[step.key] as string[]) ?? [];
    this._set(step, cur.includes(value) ? cur.filter((v) => v !== value) : [...cur, value]);
  }

  private _done = () => {
    this.dispatchEvent(
      new CustomEvent("quiz-done", { detail: { answers: this._a }, bubbles: true, composed: true }),
    );
  };

  private _skip = () => {
    this.dispatchEvent(new CustomEvent("quiz-skip", { bubbles: true, composed: true }));
  };

  private _close = () => {
    this.dispatchEvent(new CustomEvent("quiz-cancel", { bubbles: true, composed: true }));
  };

  private _renderStep(step: QuizStep) {
    const v = this._a[step.key];
    if (step.kind === "number") {
      return html`<div class="num">
        <input
          type="number"
          inputmode="decimal"
          min=${step.min ?? 0}
          max=${step.max ?? 100000}
          step=${step.step ?? 1}
          .value=${String(v)}
          @input=${(e: Event) => {
            const n = parseFloat((e.target as HTMLInputElement).value);
            if (Number.isFinite(n)) this._set(step, n);
          }}
          @keydown=${(e: KeyboardEvent) => e.key === "Enter" && this._next()}
        />
        <span
          >${step.key === "fuel_price" ? `${this.plant?.currency ?? "PLN"}${step.unit?.(this._a) ?? ""}` : (step.unit?.(this._a) ?? "")}</span
        >
      </div>`;
    }
    const opts = step.options?.(this._a) ?? [];
    const multi = step.kind === "multi";
    return html`<div class="opts">
      ${opts.map((o) => {
        const on = multi ? (v as string[]).includes(o.value) : v === o.value;
        return html`<button
          type="button"
          class="opt ${on ? "on" : ""}"
          aria-pressed=${on ? "true" : "false"}
          @click=${() => (multi ? this._toggle(step, o.value) : this._pickSingle(step, o.value))}
        >
          ${multi ? html`<span class="box"></span>` : nothing}
          ${o.icon ? html`<ha-icon icon=${o.icon}></ha-icon>` : nothing}
          <span>${this._x(o.label)}</span>
        </button>`;
      })}
    </div>`;
  }

  private _renderSummary() {
    const schematic = quizToSchematic(this._a, this.previous);
    const plant = {
      ...(this.plant ?? {}),
      ...quizToPlant(this._a),
      id: this.plant?.id ?? "quiz-preview",
      name: this.plant?.name ?? this._t("Źródło ciepła", "Heat source"),
      schematic,
    } as unknown as HeatPlantConfig;
    return html`<h3>
        ${this._t("Gotowe – tak wygląda Twoja kotłownia", "Done – this is your boiler room")}
      </h3>
      <p class="hint">
        ${this._t(
          "Encje (czujniki, pompy, zawory) przypiszesz, klikając elementy schematu w „Edytuj schemat”.",
          "Assign entities (sensors, pumps, valves) by clicking the parts in “Edit schematic”.",
        )}
      </p>
      <div class="preview">
        <rs-boiler-schematic preview .hass=${this.hass} .plant=${plant}></rs-boiler-schematic>
      </div>
      <ul class="summary">
        ${quizSummary(this._a).map((l) => html`<li>${this._x(l)}</li>`)}
      </ul>`;
  }

  protected render() {
    const steps = this._steps;
    const i = Math.min(this._i, steps.length);
    const step = steps[i];
    const last = i >= steps.length;
    const multiOrNum = step && step.kind !== "single";
    return html`<rs-edit-dialog
      open
      icon="mdi:auto-fix"
      .heading=${
        this.rerun
          ? this._t("Kreator kotłowni", "Boiler room wizard")
          : this._t("Nowe źródło ciepła – szybki kreator", "New heat source – quick wizard")
      }
      @rs-dialog-closed=${this._close}
    >
      <div class="dialog-body quiz">
        <div class="progress">
          <div class="track">
            <div class="fill" style="width:${(i / steps.length) * 100}%"></div>
          </div>
          <span
            >${
              last
                ? this._t("Podsumowanie", "Summary")
                : `${this._t("Pytanie", "Question")} ${i + 1} / ${steps.length}`
            }</span
          >
        </div>
        ${
          last
            ? this._renderSummary()
            : html`<h3>${this._x(step.title)}</h3>
                ${step.hint ? html`<p class="hint">${this._x(step.hint)}</p>` : nothing}
                ${this._renderStep(step)}`
        }
        <div class="nav">
          ${
            i > 0
              ? html`<button type="button" class="btn" @click=${this._back}>
                  ${this._t("Wstecz", "Back")}
                </button>`
              : nothing
          }
          ${
            !this.rerun
              ? html`<button type="button" class="link" @click=${this._skip}>
                  ${this._t("Pomiń – gotowy układ lub pusty schemat", "Skip – ready layout or empty schematic")}
                </button>`
              : nothing
          }
          <span class="spacer"></span>
          ${
            last
              ? html`<button type="button" class="btn primary" @click=${this._done}>
                  ${
                    this.rerun
                      ? this._t("Zastosuj", "Apply")
                      : this._t("Utwórz kotłownię", "Create boiler room")
                  }
                </button>`
              : html`<button
                  type="button"
                  class="btn ${multiOrNum ? "primary" : ""}"
                  @click=${this._next}
                >
                  ${this._t("Dalej", "Next")}
                </button>`
          }
        </div>
      </div>
    </rs-edit-dialog>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-setup-quiz": RsSetupQuiz;
  }
}
