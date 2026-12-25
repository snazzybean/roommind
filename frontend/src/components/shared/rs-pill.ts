import { LitElement, html, css } from "lit";
import { customElement, property } from "lit/decorators.js";
import { tokens } from "../../styles/tokens";

/**
 * Summary pill like HA's badges: icon plus text from the default slot (`<b>` for the value).
 * `tone` colours the icon only (heat, cool, warn, error, ok), the text stays neutral.
 * `clickable` makes it a button (native `click`).
 */
@customElement("rs-pill")
export class RsPill extends LitElement {
  @property({ type: String }) public icon = "";
  @property({ type: String, reflect: true }) public tone:
    "default" | "heat" | "cool" | "warn" | "error" | "ok" = "default";
  @property({ type: Boolean }) public clickable = false;

  static styles = [
    tokens,
    css`
      :host {
        display: inline-flex;
        flex: none;
        --pill-icon: var(--secondary-text-color);
      }

      :host([tone="heat"]) {
        --pill-icon: var(--rs-heat);
      }
      :host([tone="cool"]) {
        --pill-icon: var(--rs-cool);
      }
      :host([tone="warn"]) {
        --pill-icon: var(--rs-warn);
      }
      :host([tone="error"]) {
        --pill-icon: var(--rs-err);
      }
      :host([tone="ok"]) {
        --pill-icon: var(--rs-ok);
      }

      .pill {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        height: 32px;
        box-sizing: border-box;
        padding: 0 12px 0 8px;
        border-radius: 16px;
        border: 1px solid var(--divider-color);
        background: var(--card-background-color, var(--primary-background-color));
        color: var(--primary-text-color);
        font-size: 13px;
        white-space: nowrap;
        font-variant-numeric: tabular-nums;
        --mdc-icon-size: 18px;
      }

      button.pill {
        position: relative;
        margin: 0;
        font-family: inherit;
        cursor: pointer;
      }

      button.pill:hover {
        background: linear-gradient(var(--rs-fill), var(--rs-fill))
          var(--card-background-color, var(--primary-background-color));
      }

      button.pill:focus-visible {
        outline: 2px solid var(--primary-color);
        outline-offset: 1px;
      }

      @media (pointer: coarse) {
        button.pill::before {
          content: "";
          position: absolute;
          inset: -6px 0;
        }
      }

      ha-icon {
        color: var(--pill-icon);
        display: inline-flex;
      }

      ::slotted(b) {
        font-weight: 500;
      }
    `,
  ];

  render() {
    const body = html`<ha-icon .icon=${this.icon} aria-hidden="true"></ha-icon><slot></slot>`;
    return this.clickable
      ? html`<button type="button" class="pill">${body}</button>`
      : html`<span class="pill">${body}</span>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-pill": RsPill;
  }
}
