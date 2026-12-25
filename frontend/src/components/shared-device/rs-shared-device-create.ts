import { LitElement, html, css, nothing, type PropertyValues } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import type { DeviceConfig, HomeAssistant, RoomConfig } from "../../types";
import { localize } from "../../utils/localize";
import {
  deviceForOtherRoom,
  detectHeatMedium,
  HEAT_MEDIUMS,
  isOwnEntity,
  readingText,
  sensorForRoom,
  sharedDeviceIcon,
  withHeatMedium,
  type HeatMedium,
  newRoomText,
  otherRoomsOf,
} from "../../utils/shared-device";
import { roomNameOf } from "../../utils/schedule-usage";
import { formStyles } from "../../styles/form-styles";
import { inputStyles } from "../../styles/input-styles";
import { tokens } from "../../styles/tokens";
import "../shared/rs-edit-dialog";
import "../shared/rs-info-icon";
import "../shared/rs-list-row";
import "../shared/rs-segmented";

/** What "Done" hands over: the device and every room that gets it. */
export interface NewSharedDevice {
  device: DeviceConfig;
  rooms: { area_id: string; temperature_sensor: string }[];
}

/**
 * Sets up one climate device for several rooms in a single step: which device, what it heats
 * with (only if nobody can tell), which rooms. Fires (not composed) `create` with a
 * `NewSharedDevice` and `closed`; `busy` and `error` come back from the caller.
 */
@customElement("rs-shared-device-create")
export class RsSharedDeviceCreate extends LitElement {
  @property({ attribute: false }) public hass!: HomeAssistant;
  @property({ attribute: false }) public rooms: Record<string, RoomConfig> = {};
  /** Device chosen at first, "" = ask. */
  @property({ type: String }) public entityId = "";
  /** Room chosen at first (the one this was opened from). */
  @property({ type: String }) public areaId = "";
  @property({ type: Boolean }) public busy = false;
  @property({ type: String }) public error = "";

  @state() private _entityId = "";
  @state() private _medium: HeatMedium | "" = "";
  @state() private _picked: ReadonlySet<string> = new Set();
  /** Sensors picked here for rooms without one. */
  @state() private _sensors: Readonly<Record<string, string>> = {};
  /** "Done" was pressed with something missing: say what, where it is missing. */
  @state() private _tried = false;

  /** The picker and the picked device replace each other: the one shown takes the focus. */
  private _refocus = false;

  static styles = [
    tokens,
    inputStyles,
    formStyles,
    css`
      :host {
        display: contents;
      }

      .body {
        --rs-form-inline: var(--rs-space-6);
      }

      .title-row {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: space-between;
        gap: var(--rs-space-1) var(--rs-space-3);
      }

      /* the button's text lines up with the edge, not its hidden border */
      .title-row ha-button {
        margin-inline: calc(-1 * var(--rs-space-4));
      }

      .rows {
        display: flex;
        flex-direction: column;
      }

      .rows ha-entity-picker {
        margin: 0 0 var(--rs-space-3);
      }

      .foot {
        display: flex;
        align-items: center;
        gap: var(--rs-space-4);
      }

      .foot p {
        flex: 1;
        min-width: 0;
        margin: 0;
        font-size: var(--rs-font-sm);
        line-height: 1.4;
        color: var(--secondary-text-color);
      }

      .foot p.missing {
        color: var(--rs-err-text);
      }
    `,
  ];

  protected willUpdate(changed: PropertyValues): void {
    if (!this.hasUpdated && this.areaId && !this.rooms[this.areaId]?.is_outdoor)
      this._picked = new Set([this.areaId]);
    if (this.hasUpdated && !changed.has("entityId")) return;
    const id = this.entityId || this._onlyDevice();
    if (id) this._choose(id);
  }

  protected updated(): void {
    if (!this._refocus) return;
    this._refocus = false;
    const target = this.renderRoot.querySelector<LitElement & { open?: () => void }>(
      ".device rs-list-row, .device ha-entity-picker",
    );
    // HA's picker takes no focus() from outside: opened, it puts the focus into its search
    void target?.updateComplete?.then(() => (target.open ? target.open() : target.focus()));
  }

  render() {
    const l = this.hass.language;
    return html`<rs-edit-dialog
      open
      icon="mdi:home-group"
      hasFooter
      .heading=${localize("shared.create_title", l)}
      .error=${this.error}
      @rs-dialog-closed=${this._onClosed}
    >
      <div class="body">
        ${this._renderDevice()} ${this._entityId ? this._renderMedium() : nothing}
        ${this._entityId ? this._renderRooms() : nothing}
      </div>
      ${this._renderFooter()}
    </rs-edit-dialog>`;
  }

  /** The room that has the device already; its entry is where the settings come from. */
  private _ownerId(entityId = this._entityId): string {
    return (
      Object.keys(this.rooms).find((id) =>
        this.rooms[id].devices?.some((d) => d.entity_id === entityId),
      ) ?? ""
    );
  }

  /** A house with one thermostat needs no question which one. */
  private _onlyDevice(): string {
    const found = Object.keys(this.hass.states).filter((entity_id) =>
      this._deviceFilter({ entity_id }),
    );
    return found.length === 1 ? found[0] : "";
  }

  private _choose(entityId: string) {
    this._entityId = entityId;
    this._medium = detectHeatMedium(this.hass.states[entityId]?.attributes).medium;
    const owner = this._ownerId(entityId);
    if (owner && !this.rooms[owner].is_outdoor) this._picked = new Set(this._picked).add(owner);
  }

  private _renderDevice() {
    const l = this.hass.language;
    const id = this._entityId;
    return html`<section class="group device">
      <h4 class="group-title">${localize("shared.which_device", l)}</h4>
      ${
        id
          ? html`<rs-list-row
              clickable
              .icon=${sharedDeviceIcon({ entity_id: id, type: "ac" } as DeviceConfig, this.hass)}
              .heading=${(this.hass.states[id]?.attributes?.friendly_name as string) || id}
              .secondary=${id}
              .value=${localize("shared.change", l)}
              @row-click=${() => {
                this._entityId = "";
                this._refocus = true;
              }}
            ></rs-list-row>`
          : html`<ha-entity-picker
              .hass=${this.hass}
              .includeDomains=${["climate"]}
              .entityFilter=${this._deviceFilter}
              .value=${""}
              .label=${localize("shared.device_label", l)}
              @value-changed=${(e: CustomEvent) => {
                e.stopPropagation();
                const value = (e.detail?.value as string) ?? "";
                if (!value.startsWith("climate.")) return;
                this._choose(value);
                this._refocus = true;
              }}
            ></ha-entity-picker>`
      }
    </section>`;
  }

  /** Devices of several rooms have their entry already. */
  private _deviceFilter = (entity: { entity_id: string }): boolean => {
    const id = entity.entity_id;
    const rooms = Object.values(this.rooms).filter((r) =>
      r.devices?.some((d) => d.entity_id === id),
    );
    return id.startsWith("climate.") && !isOwnEntity(id, this.hass) && rooms.length < 2;
  };

  /** A device that cools does it with air; a device a room has already keeps its settings. */
  private _asksMedium(): boolean {
    return !this._ownerId() && !detectHeatMedium(this.hass.states[this._entityId]?.attributes).sure;
  }

  private _renderMedium() {
    if (!this._asksMedium()) return nothing;
    const l = this.hass.language;
    const label = localize("shared.medium_question", l);
    return html`<section class="group">
      <h4 class="group-title">${label}</h4>
      <rs-segmented
        wrap
        .label=${label}
        .options=${HEAT_MEDIUMS.map((value) => ({
          value,
          label: localize(`shared.medium_${value}`, l),
        }))}
        .value=${this._medium}
        @value-changed=${(e: CustomEvent<{ value: string }>) => {
          e.stopPropagation();
          this._medium = e.detail.value as HeatMedium;
        }}
      ></rs-segmented>
      ${
        this._medium
          ? html`<p class="note">${localize(`shared.medium_${this._medium}_hint`, l)}</p>`
          : nothing
      }
    </section>`;
  }

  /** Every room the device could serve, those with a sensor and those without. */
  private _split(): { ready: string[]; blind: string[] } {
    const nameOf = roomNameOf(this.rooms, this.hass.areas);
    const all = Object.keys(this.hass.areas)
      .filter((id) => !this.rooms[id]?.is_outdoor)
      .sort((a, b) => nameOf(a).localeCompare(nameOf(b)));
    const has = (id: string) => !!sensorForRoom(id, this.rooms, this.hass);
    return { ready: all.filter(has), blind: all.filter((id) => !has(id)) };
  }

  private _renderRooms() {
    const l = this.hass.language;
    const { ready, blind } = this._split();
    const owner = this._ownerId();
    const all = ready.every((id) => this._picked.has(id));
    return html`<section class="group">
        <div class="title-row">
          <h4 class="group-title">${localize("shared.which_rooms", l)}</h4>
          ${
            ready.length > 1
              ? html`<ha-button
                  appearance="plain"
                  @click=${() => {
                    const next = new Set(this._picked);
                    for (const id of ready)
                      if (all && id !== owner) next.delete(id);
                      else next.add(id);
                    this._picked = next;
                  }}
                  >${localize(all ? "shared.select_none" : "shared.select_all", l)}</ha-button
                >`
              : nothing
          }
        </div>
        <div class="rows">${ready.map((id) => this._renderRoom(id, owner))}</div>
      </section>
      ${
        blind.length
          ? html`<section class="group">
              <h4 class="group-title">${localize("shared.without_sensor", l)}</h4>
              <p class="note">${localize("shared.without_sensor_note", l)}</p>
              <div class="rows">
                ${blind.map(
                  (id) =>
                    html`${this._renderRoom(id, owner)}
                    ${this._picked.has(id) ? this._renderSensorPicker(id) : nothing}`,
                )}
              </div>
            </section>`
          : nothing
      }`;
  }

  private _renderRoom(areaId: string, owner: string) {
    const l = this.hass.language;
    const room = this.rooms[areaId];
    const sensor = this._sensors[areaId] || sensorForRoom(areaId, this.rooms, this.hass);
    const others = (room?.devices ?? []).filter(
      (d) =>
        d.entity_id !== this._entityId && !otherRoomsOf(d.entity_id, this.rooms, areaId, String)[0],
    ).length;
    const text = [
      sensor ? readingText(sensor, this.hass) : localize("shared.no_sensor", l),
      room ? "" : newRoomText(this.hass),
      others
        ? localize(others === 1 ? "shared.own_devices_one" : "shared.own_devices", l, {
            count: others,
          })
        : "",
      areaId === owner ? localize("shared.has_device", l) : "",
    ];
    return html`<rs-list-row
      switch
      wrap
      .icon=${this.hass.areas[areaId]?.icon || "mdi:sofa-outline"}
      .heading=${roomNameOf(this.rooms, this.hass.areas)(areaId)}
      .secondary=${text.filter(Boolean).join(" · ")}
      .checked=${this._picked.has(areaId)}
      .disabled=${areaId === owner}
      @toggle-changed=${(e: CustomEvent<boolean>) => {
        const next = new Set(this._picked);
        if (e.detail) next.add(areaId);
        else next.delete(areaId);
        this._picked = next;
      }}
    ></rs-list-row>`;
  }

  private _renderSensorPicker(areaId: string) {
    return html`<ha-entity-picker
      .hass=${this.hass}
      .includeDomains=${["sensor"]}
      .includeDeviceClasses=${["temperature"]}
      .value=${this._sensors[areaId] ?? ""}
      .label=${localize("shared.pick_sensor", this.hass.language)}
      @value-changed=${(e: CustomEvent) => {
        e.stopPropagation();
        this._sensors = { ...this._sensors, [areaId]: (e.detail?.value as string) ?? "" };
      }}
    ></ha-entity-picker>`;
  }

  /** What still keeps "Done" from working, "" = nothing. */
  private _missing(): string {
    const l = this.hass.language;
    if (!this._entityId) return localize("shared.missing_device", l);
    if (this._asksMedium() && !this._medium) return localize("shared.missing_medium", l);
    return this._picked.size < 2 ? localize("shared.missing_rooms", l) : "";
  }

  private _renderFooter() {
    const l = this.hass.language;
    const missing = this._missing();
    const device =
      (this.hass.states[this._entityId]?.attributes?.friendly_name as string) || this._entityId;
    return html`<div slot="footer" class="foot">
      <p class=${missing && this._tried ? "missing" : ""} role="status">
        ${missing || localize("shared.create_summary", l, { count: this._picked.size, device })}
      </p>
      <ha-button .loading=${this.busy} @click=${this._done}
        >${localize("panel.edit.done", l)}</ha-button
      >
    </div>`;
  }

  private _done = () => {
    if (this.busy) return;
    this._tried = true;
    if (this._missing()) return;
    const owner = this._ownerId();
    const known = this.rooms[owner]?.devices?.find((d) => d.entity_id === this._entityId);
    const plain: DeviceConfig = { entity_id: this._entityId, type: "ac", role: "auto" };
    const detail: NewSharedDevice = {
      // Settings are one per device: the room that has it decides, not what this dialog guesses
      device: known ? deviceForOtherRoom(known) : withHeatMedium(plain, this._medium as HeatMedium),
      rooms: [...this._picked]
        // It has the device already, only a sensor picked here is new
        .filter((id) => id !== owner || this._sensors[id])
        .map((id) => ({
          area_id: id,
          temperature_sensor: this._sensors[id] || sensorForRoom(id, this.rooms, this.hass),
        })),
    };
    this.dispatchEvent(new CustomEvent("create", { detail }));
  };

  private _onClosed(e: Event) {
    e.stopPropagation();
    if (!this.busy) this.dispatchEvent(new CustomEvent("closed"));
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-shared-device-create": RsSharedDeviceCreate;
  }
}
