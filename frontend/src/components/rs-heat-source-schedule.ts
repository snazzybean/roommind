import { html, css, nothing } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import type { ScheduleEntry } from "../types";
import { localize } from "../utils/localize";
import { isAdmin } from "../utils/schedule-api";
import { inputStyles } from "../styles/input-styles";
import { tokens } from "../styles/tokens";
import { RsScheduleBase } from "./shared/rs-schedule-base";
import "./shared/rs-list-row";
import "./schedule/rs-schedule-create";

/** Independent weekly heat-source schedules assigned to a room. */
@customElement("rs-heat-source-schedule")
export class RsHeatSourceSchedule extends RsScheduleBase {
  @property({ attribute: false }) public schedules: ScheduleEntry[] = [];
  @property({ type: String }) public roomName = "";
  @property({ type: String }) public configurationWarning = "";

  @state() private _creating = false;
  protected readonly _kind = "heat_source";

  static styles = [
    tokens,
    RsScheduleBase.sharedStyles,
    inputStyles,
    css`
      .entries {
        display: flex;
        flex-direction: column;
        gap: var(--rs-space-2);
        margin-bottom: var(--rs-space-3);
      }
      .create-row {
        margin-inline: calc(-1 * var(--rs-form-inline, 16px));
        --rs-list-row-padding: var(--rs-form-inline, 16px);
      }
    `,
  ];

  render() {
    const l = this.hass.language;
    const usedIds = new Set(this.schedules.map((entry) => entry.entity_id));
    return html`
      ${
        this.configurationWarning
          ? html`<div class="inline-warning" role="alert">
              <ha-icon icon="mdi:alert"></ha-icon>
              <span>${this.configurationWarning}</span>
            </div>`
          : nothing
      }
      ${
        this.schedules.length
          ? html`<div class="entries">
              ${this.schedules.map((entry, index) => this._renderEntry(entry, index))}
            </div>`
          : this.editing
            ? html`<div class="no-schedules">${localize("heat_source.schedule_empty", l)}</div>`
            : html`<rs-list-row
                clickable
                plain-icon
                variant="primary"
                icon="mdi:plus"
                .heading=${localize("heat_source.add_schedule", l)}
                .secondary=${localize("heat_source.schedule_empty", l)}
                @row-click=${this._onEditClick}
              ></rs-list-row>`
      }
      ${this.editing && isAdmin(this.hass) ? this._renderCreate() : nothing}
      ${
        this.editing
          ? this._renderAddRow(
              localize("heat_source.add_schedule", l),
              this._getAvailableEntities(usedIds),
              (entityId) => this._addSchedule(entityId),
            )
          : nothing
      }
      ${
        this.editing
          ? this._renderSelectorSection(
              this.schedules.length,
              localize("heat_source.schedule_selector", l),
              localize("heat_source.schedule_selector_hint", l),
              localize("heat_source.schedule_selector_warning", l),
              (value) => this._emitSelectorChanged(value),
            )
          : nothing
      }
    `;
  }

  private _renderEntry(entry: ScheduleEntry, index: number) {
    const l = this.hass.language;
    const count = this.schedules.length;
    const state = this._getScheduleState(index, count);
    const name = this._getFriendlyName(entry.entity_id);
    const secondary = [
      count >= 2 ? `#${index + 1}` : "",
      this._statusText(state, l),
      this._usage(entry.entity_id),
    ]
      .filter(Boolean)
      .join(" · ");
    return html`<rs-list-row
      class=${state}
      clickable
      chevron
      icon="mdi:calendar-clock"
      .heading=${name}
      .secondary=${secondary}
      .status=${state === "active" ? "on" : "off"}
      @row-click=${this.editing ? () => this._openEditor(entry.entity_id) : this._onEditClick}
    >
      ${
        this.editing
          ? html`<span slot="end">
              ${this._renderScheduleControls(
                index,
                count,
                (i, direction) => this._moveSchedule(i, direction),
                (i) => this._removeSchedule(i),
                name,
              )}
            </span>`
          : nothing
      }
    </rs-list-row>`;
  }

  private _statusText(state: "active" | "inactive" | "unreachable", language: string): string {
    if (state === "active") return localize("covers.schedule_state_active", language);
    if (state === "unreachable") return localize("covers.schedule_state_unreachable", language);
    return localize("covers.schedule_state_inactive", language);
  }

  private _renderCreate() {
    const l = this.hass.language;
    if (!this._creating) {
      return html`<rs-list-row
        class="create-row"
        clickable
        plain-icon
        variant="primary"
        icon="mdi:plus"
        .heading=${localize("schedule_editor.create", l)}
        @row-click=${() => (this._creating = true)}
      ></rs-list-row>`;
    }
    return html`<rs-schedule-create
      .hass=${this.hass}
      kind="heat_source"
      .defaultName=${localize("heat_source.schedule_default_name", l, { room: this.roomName })}
      @create-cancelled=${() => (this._creating = false)}
      @schedule-created=${(event: CustomEvent<{ entityId: string }>) => {
        this._creating = false;
        this._addSchedule(event.detail.entityId);
        this._openEditor(event.detail.entityId);
      }}
    ></rs-schedule-create>`;
  }

  private _onEditClick = (event: Event) => {
    event.stopPropagation();
    this.dispatchEvent(new CustomEvent("edit-click", { bubbles: true, composed: true }));
  };

  private _openEditor(entityId: string) {
    this.dispatchEvent(
      new CustomEvent("open-schedule-editor", {
        detail: { entityId, kind: "heat_source" },
        bubbles: true,
        composed: true,
      }),
    );
  }

  private _addSchedule(entityId: string) {
    this._emitSchedules([...this.schedules, { entity_id: entityId }]);
  }

  private _removeSchedule(index: number) {
    this._emitSchedules(this.schedules.filter((_, i) => i !== index));
  }

  private _moveSchedule(index: number, direction: -1 | 1) {
    const target = index + direction;
    if (target < 0 || target >= this.schedules.length) return;
    const next = [...this.schedules];
    [next[index], next[target]] = [next[target], next[index]];
    this._emitSchedules(next);
  }

  private _emitSchedules(value: ScheduleEntry[]) {
    this.dispatchEvent(
      new CustomEvent("heat-source-schedules-changed", {
        detail: { value },
        bubbles: true,
        composed: true,
      }),
    );
  }

  private _emitSelectorChanged(value: string) {
    this.dispatchEvent(
      new CustomEvent("heat-source-schedule-selector-changed", {
        detail: { value },
        bubbles: true,
        composed: true,
      }),
    );
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-heat-source-schedule": RsHeatSourceSchedule;
  }
}
