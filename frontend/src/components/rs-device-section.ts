import { LitElement, html, css, nothing, type PropertyValues } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import type {
  HomeAssistant,
  HassArea,
  DeviceConfig,
  DeviceType,
  RoomConfig,
  SharedDevice,
} from "../types";
import { getEntitiesForArea } from "../utils/room-state";
import { localize } from "../utils/localize";
import { openEntityInfo } from "../utils/events";
import { tempUnit } from "../utils/temperature";
import { hasDirectValve, heatsRoom, resolveHeatingSystemType } from "../utils/device-utils";
import { formatNumber } from "../utils/format";
import {
  detectHeatMedium,
  devicesOfSeveralRooms,
  otherRoomsOf,
  sharedDeviceIcon,
  shortList,
  type EquipmentDevice,
} from "../utils/shared-device";
import { roomNameOf } from "../utils/schedule-usage";
import { tokens } from "../styles/tokens";
import { inputStyles } from "../styles/input-styles";
import { formStyles } from "../styles/form-styles";
import type { CoilDryGlobal } from "./rs-device-settings";
import { numberRow } from "./shared/number-row";
import "./rs-device-settings";
import "./shared/rs-confirm-dialog";
import "./shared/rs-info-icon";
import "./shared/rs-list-row";
import "./shared/rs-segmented";

/** Below this own width the dialog shows the device list and one device's settings in turn. */
const NARROW_PX = 600;

/** `_returnFocus` value: focus the first entry of the device list (after a removal). */
const LIST_FOCUS = "\u0000list";

type RunLimit = "min_run_minutes" | "min_off_minutes";
const RUN_LIMITS: RunLimit[] = ["min_run_minutes", "min_off_minutes"];
// Mirrors HEAT_RUN_LIMIT_MAX_MINUTES in utils/device_utils.py
const RUN_LIMIT_MAX = 60;

/** Undefined removes a key, so a default stays unstored. */
const patched = (device: DeviceConfig, changes: Partial<DeviceConfig>): DeviceConfig =>
  Object.fromEntries(
    Object.entries({ ...device, ...changes }).filter(([, v]) => v !== undefined),
  ) as unknown as DeviceConfig;

/**
 * The room's climate devices: view rows and the devices dialog. A device of several rooms is
 * only shown here; its row asks the panel for its own editor.
 *
 * Fires (composed) `device-changed` `{ devices }`, `edit-click` `{ entityId? }`,
 * `valve-protection-exclude-toggle` `{ entityId, excluded }`, `open-shared-device`
 * `{ entityId, areaId }`, `add-shared-device` `{ entityId?, areaId }` and `join-shared-device`
 * `{ entityId, areaId }` for a device another room has already.
 */
@customElement("rs-device-section")
export class RsDeviceSection extends LitElement {
  @property({ attribute: false }) public hass!: HomeAssistant;
  @property({ attribute: false }) public area!: HassArea;
  @property({ attribute: false }) public devices: DeviceConfig[] = [];
  /** All rooms and the devices several of them use (#276). */
  @property({ attribute: false }) public rooms: Record<string, RoomConfig> = {};
  @property({ attribute: false }) public sharedDevices: SharedDevice[] = [];
  @property({ type: String }) public selectedTempSensor = "";
  @property({ attribute: false }) public valveProtectionExclude: Set<string> = new Set();
  @property({ type: Boolean }) public valveProtectionEnabled = false;
  @property({ attribute: false }) public coilDry!: CoilDryGlobal;

  @property({ type: Boolean }) public editing = false;
  /** Device the edit view opens with (e.g. the row the user tapped). */
  @property({ type: String }) public focusEntity = "";
  @state() private _showBoostHint = false;
  @state() private _heatingSystemType = "";
  @state() private _selectedForEdit = "";
  /** Narrow layout: the selected device's settings replace the list. */
  @state() private _detailOpen = false;
  @state() private _narrow = false;
  /** Device whose removal waits for confirmation. */
  @state() private _confirmRemove = "";

  private _resize?: ResizeObserver;
  /** Row to focus after going back from a device's settings (narrow layout). */
  private _returnFocus = "";
  /** Device just added; focus moves to it once it arrived in `devices`. */
  private _focusAdded = "";
  /** Every device that several rooms have, this room's or not. */
  private _shared: EquipmentDevice[] = [];

  connectedCallback(): void {
    super.connectedCallback();
    this._resize = new ResizeObserver((entries) => {
      const width = entries[0]?.contentRect.width ?? 0;
      const narrow = width > 0 && width < NARROW_PX;
      if (narrow !== this._narrow) this._narrow = narrow;
    });
    this._resize.observe(this);
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this._resize?.disconnect();
  }

  protected willUpdate(changed: PropertyValues): void {
    if (changed.has("rooms") || changed.has("devices")) {
      this._shared = devicesOfSeveralRooms(this.rooms, this._nameOf());
      this._heatingSystemType = resolveHeatingSystemType(
        this.devices.filter((d) => !this._isShared(d.entity_id)),
      );
    }
    if (changed.has("devices")) {
      // Keep _selectedForEdit valid: clear if device was removed,
      // auto-select first device when nothing is selected.
      const inRoom = new Set(this.devices.map((d) => d.entity_id));
      if (this._selectedForEdit && !inRoom.has(this._selectedForEdit)) {
        this._selectedForEdit = "";
        this._detailOpen = false;
      }
    }
    if (changed.has("rooms") || changed.has("devices")) {
      if (this._isShared(this._selectedForEdit)) {
        this._selectedForEdit = "";
        this._detailOpen = false;
      }
      if (!this._selectedForEdit) {
        const own = this._orderedDevices().find((d) => !this._isShared(d.entity_id));
        this._selectedForEdit = own?.entity_id ?? "";
      }
    }
    if (changed.has("focusEntity") && this.devices.some((d) => d.entity_id === this.focusEntity)) {
      this._selectedForEdit = this.focusEntity;
      this._detailOpen = true;
    }
  }

  protected updated(changed: PropertyValues): void {
    if (!this.editing) return;
    const root = this.renderRoot;
    if (this._returnFocus === LIST_FOCUS) {
      if (changed.has("devices")) {
        this._returnFocus = "";
        void this._focusWhenReady(".list rs-list-row, .list ha-entity-picker");
      }
      return;
    }
    if (this._focusAdded && changed.has("devices")) {
      // The pressed suggestion is gone: continue at the new device's settings or row
      const id = this._focusAdded;
      this._focusAdded = "";
      void this._focusWhenReady(
        this._narrow ? ".back" : `rs-list-row[data-eid="${CSS.escape(id)}"]`,
      );
      return;
    }
    // Only a switch the user made moves the focus; opening the dialog leaves it to the dialog
    if (!this._narrow || changed.get("_detailOpen") === undefined) return;
    if (this._detailOpen) {
      root.querySelector<HTMLElement>(".back")?.focus();
    } else if (this._returnFocus) {
      const selector = `rs-list-row[data-eid="${CSS.escape(this._returnFocus)}"]`;
      this._returnFocus = "";
      void this._focusWhenReady(selector);
    }
  }

  /** Focus after the element rendered its own content (ha-button focuses an inner button). */
  private async _focusWhenReady(selector: string) {
    const el = this.renderRoot.querySelector<HTMLElement & { updateComplete?: Promise<unknown> }>(
      selector,
    );
    await el?.updateComplete;
    el?.focus();
  }

  static styles = [
    tokens,
    inputStyles,
    formStyles,
    css`
      :host {
        display: block;
      }

      .md {
        display: grid;
        grid-template-columns: minmax(0, 260px) minmax(0, 1fr);
        gap: var(--rs-space-5);
        align-items: start;
      }

      .md.single {
        grid-template-columns: minmax(0, 1fr);
      }

      .list {
        display: flex;
        flex-direction: column;
        gap: var(--rs-space-1);
        min-width: 0;
        --rs-list-row-padding: var(--rs-space-3);
      }

      /* rows reach past the column so their text lines up with the titles */
      .list rs-list-row {
        margin-inline: calc(-1 * var(--rs-space-3));
      }

      .list .group-title {
        margin: var(--rs-space-3) 0 var(--rs-space-1);
      }

      .list .group-title:first-child {
        margin-top: 0;
      }

      .list ha-entity-picker {
        margin-top: var(--rs-space-3);
      }

      .detail {
        --rs-form-inline: var(--rs-space-4);
        min-width: 0;
      }

      .detail.box {
        padding: var(--rs-space-2) var(--rs-space-4) var(--rs-space-4);
        border: 1px solid var(--rs-border);
        border-radius: var(--rs-radius);
      }

      .detail.flat {
        --rs-form-inline: var(--rs-space-6);
      }

      .detail-head {
        margin: 0 calc(-1 * var(--rs-form-inline)) var(--rs-space-3);
        --rs-list-row-padding: var(--rs-form-inline);
      }

      .back {
        display: inline-flex;
        align-items: center;
        gap: var(--rs-space-2);
        min-height: var(--rs-touch);
        margin: calc(-1 * var(--rs-space-2)) 0 var(--rs-space-2) calc(-1 * var(--rs-space-2));
        padding: 0 var(--rs-space-3) 0 var(--rs-space-2);
        border: none;
        border-radius: var(--rs-radius-sm);
        background: none;
        color: var(--primary-color);
        font: inherit;
        font-size: var(--rs-font-md);
        font-weight: 500;
        cursor: pointer;
        --mdc-icon-size: 20px;
      }

      .back:hover {
        background: var(--rs-fill-primary);
      }

      .back:focus-visible {
        outline: 2px solid var(--primary-color);
        outline-offset: 1px;
      }

      .group.last {
        margin-top: var(--rs-space-6);
      }

      .room-section {
        margin-top: var(--rs-space-6);
        padding-top: var(--rs-space-5);
        border-top: 1px solid var(--rs-border);
      }
    `,
  ];

  render() {
    if (!this.editing) {
      return this._renderViewMode();
    }
    return this._renderEditMode();
  }

  private _nameOf() {
    return roomNameOf(this.rooms, this.hass.areas);
  }

  /**
   * Set up in its own editor. Dampers and fan of a device that lost its other rooms are only
   * there too, and a damper left here could get no other job.
   */
  private _isShared(entityId: string): boolean {
    const own = this.devices.find((d) => d.entity_id === entityId);
    if (!own) return false;
    return (
      !!own.damper_entities?.length ||
      !!own.circulate ||
      this._shared.some((e) => e.device.entity_id === entityId)
    );
  }

  private _ask(name: "open-shared-device" | "add-shared-device" | "join-shared-device", id = "") {
    this.dispatchEvent(
      new CustomEvent(name, {
        detail: { ...(id ? { entityId: id } : {}), areaId: this.area.area_id },
        bubbles: true,
        composed: true,
      }),
    );
  }

  /** A device that serves other rooms already, offered for this one. */
  private _renderJoinRow({ device, rooms }: EquipmentDevice, asQuestion: boolean) {
    const l = this.hass.language;
    const id = device.entity_id;
    const name = this._name(id);
    const nameOf = this._nameOf();
    const served = localize("shared.serves_already", l, { rooms: shortList(rooms.map(nameOf)) });
    return html`<rs-list-row
      clickable
      wrap
      .icon=${sharedDeviceIcon(device, this.hass)}
      .heading=${
        asQuestion
          ? localize("shared.join_question", l, { room: nameOf(this.area.area_id), device: name })
          : name
      }
      .secondary=${served}
      .value=${localize("shared.add", l)}
      @row-click=${() => this._ask("join-shared-device", id)}
    ></rs-list-row>`;
  }

  private _renderViewMode() {
    const l = this.hass.language;
    const ordered = [
      ...this.devices.filter((d) => d.type === "trv"),
      ...this.devices.filter((d) => d.type !== "trv"),
    ];
    // A room without any device most likely hangs on what heats the others; with own devices
    // the question would stay for good, there the devices dialog has it
    const offered = ordered.length ? [] : this._shared;
    return html`
      ${ordered.map((d) => this._renderViewRow(d))}
      ${offered.map((e) => this._renderJoinRow(e, true))}
      <rs-list-row
        clickable
        plain-icon
        variant="primary"
        icon="mdi:plus"
        .heading=${localize("detail.devices.add", l)}
        .secondary=${ordered.length ? "" : localize("detail.devices.none_hint", l)}
        ?wrap=${!ordered.length}
        @row-click=${(e: Event) => this._fireEdit(e)}
      ></rs-list-row>
    `;
  }

  /** "Thermostat · Heizkörper · Absenkung · Direktes Ventil": type and what is set apart. */
  private _deviceSummary(device: DeviceConfig): string {
    const l = this.hass.language;
    const others = this._isShared(device.entity_id) && this._sharedWith(device.entity_id);
    if (others) return others;
    const parts: string[] = [localize(device.type === "trv" ? "card.thermostat" : "card.ac", l)];
    if (device.cool_only) parts.push(localize("devices.cool_only", l));
    if (device.type === "trv" && this._heatingSystemType) {
      parts.push(
        this._heatingSystemType === "radiator"
          ? localize("devices.system_type_radiator", l)
          : this._heatingSystemType === "underfloor"
            ? localize("devices.system_type_underfloor", l)
            : this._heatingSystemType,
      );
    }
    if (device.idle_action === "fan_only") {
      parts.push(
        localize("devices.idle_action_fan_only", l) +
          (device.idle_fan_mode ? ` (${device.idle_fan_mode})` : ""),
      );
    } else if (device.idle_action === "low") {
      parts.push(localize("devices.idle_action_low", l));
    } else if (device.idle_action === "setback") {
      parts.push(localize("devices.idle_action_setback", l));
    }
    const hasValve = hasDirectValve(device);
    if (device.setpoint_mode === "direct" && this.selectedTempSensor && !hasValve) {
      parts.push(localize("devices.setpoint_mode_direct", l));
    }
    if (hasValve && this.selectedTempSensor) parts.push(localize("devices.valve_direct_badge", l));
    if (this.valveProtectionEnabled && this.valveProtectionExclude.has(device.entity_id)) {
      parts.push(localize("devices.valve_protection_excluded", l));
    }
    return parts.join(" · ");
  }

  private _renderViewRow(device: DeviceConfig) {
    const l = this.hass.language;
    const entityId = device.entity_id;
    const status = this._liveStatus(entityId, false);
    return html`<rs-list-row
      clickable
      chevron
      .icon=${this._icon(device)}
      .iconColor=${status.color}
      icon-label=${localize("detail.more_info", l)}
      .heading=${this._name(entityId)}
      .secondary=${this._deviceSummary(device)}
      .value=${[status.text, status.temp].filter(Boolean).join(" · ")}
      @row-click=${(e: Event) =>
        this._isShared(entityId)
          ? this._ask("open-shared-device", entityId)
          : this._fireEdit(e, entityId)}
      @icon-click=${() => openEntityInfo(this, entityId)}
    ></rs-list-row>`;
  }

  private _fireEdit(e: Event, entityId?: string) {
    e.stopPropagation();
    this.dispatchEvent(
      new CustomEvent("edit-click", { detail: { entityId }, bubbles: true, composed: true }),
    );
  }

  /** TRVs first, then ACs, each in stored order (as on the room page). */
  private _orderedDevices(): DeviceConfig[] {
    return [
      ...this.devices.filter((d) => d.type === "trv"),
      ...this.devices.filter((d) => d.type !== "trv"),
    ];
  }

  private _name(entityId: string): string {
    return (this.hass.states[entityId]?.attributes?.friendly_name as string) || entityId;
  }

  private _icon(device: DeviceConfig): string {
    if (this._isShared(device.entity_id)) return sharedDeviceIcon(device, this.hass);
    return device.type === "trv" ? "mdi:thermostat" : "mdi:air-conditioner";
  }

  /** "Gemeinsam mit Küche, Bad +2", empty when no other room has the device. */
  private _sharedWith(entityId: string): string {
    const nameOf = this._nameOf();
    const others = otherRoomsOf(entityId, this.rooms, this.area.area_id, nameOf).map(nameOf);
    return others.length
      ? localize("devices.shared_with", this.hass.language, { rooms: shortList(others) })
      : "";
  }

  /** What the device does right now and its own reading, for list rows and the detail head. */
  private _liveStatus(
    entityId: string,
    withMode: boolean,
  ): { text: string; color: string; temp: string } {
    const l = this.hass.language;
    const st = this.hass.states[entityId];
    if (!st || st.state === "unavailable") {
      return { text: localize("detail.devices.unavailable", l), color: "", temp: "" };
    }
    const action = st.attributes?.hvac_action as string | undefined;
    let text = "";
    let color = "";
    if (action === "heating" || action === "preheating") {
      text = localize("card.state.heating", l);
      color = "var(--rs-heat)";
    } else if (action === "cooling") {
      text = localize("card.state.cooling", l);
      color = "var(--rs-cool)";
    } else if (this.sharedDevices.some((d) => d.entity_id === entityId && d.circulating)) {
      text = localize("devices.circulating", l);
    } else if (st.state === "off") {
      text = localize("card.state.off", l);
    } else if (withMode) {
      text = localize("detail.devices.mode", l, {
        mode: this.hass.formatEntityState?.(st) ?? st.state,
      });
    }
    const ct = st.attributes?.current_temperature;
    // Device readings are already in Home Assistant's unit.
    const temp =
      typeof ct === "number" ? `${formatNumber(ct, this.hass, 1)}\u00a0${tempUnit(this.hass)}` : "";
    return { text, color, temp };
  }

  /** Climate entities of the area (RoomMind's own excluded). */
  private _areaClimateIds(): string[] {
    return getEntitiesForArea(this.area.area_id, this.hass?.entities, this.hass?.devices)
      .map((e) => e.entity_id)
      .filter((id) => id.startsWith("climate.") && !id.startsWith("climate.roommind_"));
  }

  private _renderEditMode() {
    const device = this.devices.find((d) => d.entity_id === this._selectedForEdit);
    if (this._narrow) {
      if (this._detailOpen && device) {
        return html`<button type="button" class="back" @click=${this._onBack}>
            <ha-icon icon="mdi:arrow-left" aria-hidden="true"></ha-icon>
            ${localize("detail.devices.back", this.hass.language)}
          </button>
          <div class="detail flat">${this._renderDeviceDetail(device)}</div>`;
      }
      return html`${this._renderList()} ${this._renderRoomSection()}`;
    }
    return html`
      <div class="md ${device ? "" : "single"}">
        ${this._renderList()}
        ${device ? html`<div class="detail box">${this._renderDeviceDetail(device)}</div>` : nothing}
      </div>
      ${this._renderRoomSection()}
    `;
  }

  private _renderList() {
    const l = this.hass.language;
    const inRoom = new Set(this.devices.map((d) => d.entity_id));
    const shared = this._shared.filter((e) => !inRoom.has(e.device.entity_id));
    const suggestions = this._areaClimateIds().filter(
      (id) => !inRoom.has(id) && !shared.some((e) => e.device.entity_id === id),
    );
    return html`<div class="list">
      ${
        this.devices.length
          ? html`<h4 class="group-title">${localize("detail.devices.in_room", l)}</h4>
              ${this._orderedDevices().map((d) => this._renderListRow(d))}`
          : nothing
      }
      ${
        suggestions.length
          ? html`<h4 class="group-title">${localize("detail.devices.in_area", l)}</h4>
              ${suggestions.map((id) => this._renderSuggestion(id))}`
          : nothing
      }
      ${
        shared.length
          ? html`<h4 class="group-title">${localize("shared.serves_others", l)}</h4>
              ${shared.map((e) => this._renderJoinRow(e, false))}`
          : nothing
      }
      ${
        !this.devices.length && !suggestions.length && !shared.length
          ? html`<p class="note">${localize("devices.no_climate", l)}</p>`
          : nothing
      }
      <ha-entity-picker
        .hass=${this.hass}
        .includeDomains=${["climate"]}
        .entityFilter=${this._entityFilter}
        .value=${""}
        .label=${localize("detail.devices.add", l)}
        @value-changed=${this._onEntityPicked}
      ></ha-entity-picker>
      ${this.devices.length ? nothing : this._renderSeveralRooms()}
    </div>`;
  }

  /** The way to a device for several rooms, from where somebody would add it to one. */
  private _renderSeveralRooms(entityId = "") {
    const l = this.hass.language;
    return html`<rs-list-row
      clickable
      chevron
      wrap
      icon="mdi:home-group"
      .heading=${localize("shared.several_rooms", l)}
      .secondary=${localize("shared.several_rooms_hint", l)}
      @row-click=${() => this._ask("add-shared-device", entityId)}
    ></rs-list-row>`;
  }

  private _renderListRow(device: DeviceConfig) {
    const l = this.hass.language;
    const id = device.entity_id;
    const status = this._liveStatus(id, false);
    const shared = this._isShared(id);
    const others = shared && this._sharedWith(id);
    const secondary = others
      ? [others]
      : [
          localize(device.type === "trv" ? "devices.type_thermostat" : "devices.type_ac", l),
          status.text,
          this._areaClimateIds().includes(id) ? "" : localize("devices.other_area", l),
        ].filter(Boolean);
    return html`<rs-list-row
      clickable
      data-eid=${id}
      .chevron=${this._narrow || shared}
      .selected=${!this._narrow && id === this._selectedForEdit}
      .icon=${this._icon(device)}
      .iconColor=${status.color}
      .heading=${this._name(id)}
      .secondary=${secondary.join(" · ")}
      .value=${status.temp}
      @row-click=${() => (shared ? this._ask("open-shared-device", id) : this._openDetail(id))}
    ></rs-list-row>`;
  }

  private _renderSuggestion(entityId: string) {
    const l = this.hass.language;
    const nameOf = this._nameOf();
    const others = otherRoomsOf(entityId, this.rooms, this.area.area_id, nameOf).map(nameOf);
    return html`<rs-list-row
      clickable
      plain-icon
      icon="mdi:plus"
      .heading=${this._name(entityId)}
      .secondary=${
        others.length
          ? localize("devices.suggestion_also_in", l, { rooms: shortList(others) })
          : localize("detail.devices.add_suggestion", l)
      }
      .value=${this._liveStatus(entityId, false).temp}
      @row-click=${() => this._addDevice(entityId)}
    ></rs-list-row>`;
  }

  /** Heating system type: one value for all TRVs of the room. */
  private _renderRoomSection() {
    // A device of several rooms has this in its own editor
    if (!this.devices.some((d) => d.type === "trv" && !this._isShared(d.entity_id))) return nothing;
    const l = this.hass.language;
    return html`<section class="room-section group">
      <h4 class="group-title">
        ${localize("devices.heating_system_type", l)}
        <rs-info-icon .text=${localize("devices.heating_system_type_info", l)}></rs-info-icon>
      </h4>
      <p class="note">
        ${localize(
          this.devices.some((d) => d.type === "trv" && this._isShared(d.entity_id))
            ? "devices.heating_system_type_scope_own"
            : "devices.heating_system_type_scope",
          l,
        )}
      </p>
      <rs-segmented
        wrap
        .label=${localize("devices.heating_system_type", l)}
        .options=${[
          { value: "", label: localize("devices.system_type_none", l) },
          { value: "radiator", label: localize("devices.system_type_radiator", l) },
          { value: "underfloor", label: localize("devices.system_type_underfloor", l) },
        ]}
        .value=${this._heatingSystemType}
        @value-changed=${(e: CustomEvent<{ value: string }>) => {
          e.stopPropagation();
          this._onHeatingSystemTypeChange(e.detail.value);
        }}
      ></rs-segmented>
      ${
        this._showBoostHint
          ? html`<p class="note">${localize("devices.heating_system_type_boost_hint", l)}</p>`
          : nothing
      }
      ${this._hasRunLimits() ? RUN_LIMITS.map((key) => this._renderRunLimit(key)) : nothing}
    </section>`;
  }

  /**
   * The run limits need RoomMind's own switching (room sensor) and thermostats that heat alone:
   * underfloor heating has its own run rules, an AC its compressor protection.
   */
  private _hasRunLimits(): boolean {
    return (
      !!this.selectedTempSensor &&
      this._heatingSystemType !== "underfloor" &&
      !this.devices.some((d) => d.type !== "trv" && heatsRoom(d, this.hass))
    );
  }

  private _renderRunLimit(key: RunLimit) {
    const l = this.hass.language;
    return numberRow({
      hass: this.hass,
      label: localize(`devices.${key}`, l),
      info: localize(`devices.${key}_info`, l),
      unit: localize("compressor.min_run_suffix", l),
      min: 0,
      max: RUN_LIMIT_MAX,
      value: Math.max(0, ...this._ownThermostats().map((d) => d[key] ?? 0)),
      onChange: (value) => this._patchThermostats({ [key]: value || undefined }),
    });
  }

  private _ownThermostats(): DeviceConfig[] {
    return this.devices.filter((d) => d.type === "trv" && !this._isShared(d.entity_id));
  }

  /** One value for all TRVs of the room; undefined removes the key. */
  private _patchThermostats(changes: Partial<DeviceConfig>) {
    const own = new Set(this._ownThermostats());
    this._fireDeviceChanged(this.devices.map((d) => (own.has(d) ? patched(d, changes) : d)));
  }

  private _renderDeviceDetail(device: DeviceConfig) {
    const l = this.hass.language;
    const id = device.entity_id;
    const isTrv = device.type === "trv";
    const status = this._liveStatus(id, true);
    const external = !this._areaClimateIds().includes(id);
    const otherHeater = this.devices.some((d) => d !== device && heatsRoom(d, this.hass));

    return html`
      <rs-list-row
        class="detail-head"
        wrap
        single-line
        .icon=${isTrv ? "mdi:thermostat" : "mdi:air-conditioner"}
        .iconColor=${status.color}
        icon-label=${localize("detail.more_info", l)}
        .heading=${this._name(id)}
        .secondary=${[id, external ? localize("devices.other_area", l) : ""]
          .filter(Boolean)
          .join(" · ")}
        .value=${[status.text, status.temp].filter(Boolean).join(" · ")}
        @icon-click=${() => openEntityInfo(this, id)}
      ></rs-list-row>

      <rs-device-settings
        .hass=${this.hass}
        .device=${device}
        .hasSensor=${!!this.selectedTempSensor}
        .otherHeater=${otherHeater}
        .valveProtectionEnabled=${this.valveProtectionEnabled}
        .valveProtectionExcluded=${this.valveProtectionExclude.has(id)}
        .coilDry=${this.coilDry}
        @device-patch=${(e: CustomEvent<Partial<DeviceConfig>>) => this._patchDevice(id, e.detail)}
        @valve-protection-exclude=${(e: CustomEvent<{ excluded: boolean }>) =>
          this.dispatchEvent(
            new CustomEvent("valve-protection-exclude-toggle", {
              detail: { entityId: id, excluded: e.detail.excluded },
              bubbles: true,
              composed: true,
            }),
          )}
      ></rs-device-settings>
      <div class="group last">${this._renderSeveralRooms(id)} ${this._renderRemove(device)}</div>
    `;
  }

  /** Removing drops the device's own settings, so it asks once. */
  private _renderRemove(device: DeviceConfig) {
    const l = this.hass.language;
    const id = device.entity_id;
    return html`<rs-list-row
        class="remove"
        clickable
        variant="danger"
        icon="mdi:minus-circle-outline"
        .heading=${localize("detail.devices.remove", l)}
        @row-click=${() => {
          this._confirmRemove = id;
        }}
      ></rs-list-row>
      <rs-confirm-dialog
        .open=${this._confirmRemove === id}
        icon="mdi:minus-circle-outline"
        .heading=${localize("detail.devices.remove", l)}
        .message=${localize("detail.devices.remove_confirm", l, { name: this._name(id) })}
        .confirmLabel=${localize("detail.devices.remove_action", l)}
        @cancel=${() => {
          this._confirmRemove = "";
        }}
        @confirm=${() => this._removeDevice(id)}
      ></rs-confirm-dialog>`;
  }

  private _openDetail(entityId: string) {
    this._selectedForEdit = entityId;
    this._confirmRemove = "";
    this._detailOpen = true;
  }

  private _onBack = () => {
    this._returnFocus = this._selectedForEdit;
    this._confirmRemove = "";
    this._detailOpen = false;
  };

  // ---- Event handlers ----

  /** Adds a climate entity with its detected type and opens its settings. */
  private _addDevice(entityId: string) {
    if (this.devices.some((d) => d.entity_id === entityId)) return;
    // Another room has it: from here on it is one device for both, with one place for its settings
    if (otherRoomsOf(entityId, this.rooms, this.area.area_id, String).length) {
      this._ask("join-shared-device", entityId);
      return;
    }
    // "auto" alone says nothing (the device regulates itself), a fan does not make it an AC here
    const { sure } = detectHeatMedium(this.hass.states[entityId]?.attributes);
    const type: DeviceType = sure ? "ac" : "trv";
    this._focusAdded = entityId;
    this._fireDeviceChanged([...this.devices, { entity_id: entityId, type, role: "auto" }]);
    this._selectedForEdit = entityId;
    this._confirmRemove = "";
    this._detailOpen = true;
  }

  private _removeDevice(entityId: string) {
    this._confirmRemove = "";
    this._returnFocus = LIST_FOCUS;
    this._fireDeviceChanged(this.devices.filter((d) => d.entity_id !== entityId));
  }

  private _patchDevice(entityId: string, changes: Partial<DeviceConfig>) {
    this._fireDeviceChanged(
      this.devices.map((d) => (d.entity_id === entityId ? patched(d, changes) : d)),
    );
  }

  private _onHeatingSystemTypeChange(value: string) {
    this._showBoostHint = true;
    this._fireDeviceChanged(
      this.devices.map((d) =>
        d.type === "trv" && !this._isShared(d.entity_id) ? { ...d, heating_system_type: value } : d,
      ),
    );
  }

  private _fireDeviceChanged(devices: DeviceConfig[]) {
    this.dispatchEvent(
      new CustomEvent("device-changed", {
        detail: { devices },
        bubbles: true,
        composed: true,
      }),
    );
  }

  private _entityFilter = (entity: { entity_id: string }): boolean => {
    const id = entity.entity_id;
    const idAfterDot = id.substring(id.indexOf(".") + 1);
    if (idAfterDot.startsWith("roommind_")) return false;
    if (this.devices.some((d) => d.entity_id === id)) return false;
    return id.startsWith("climate.");
  };

  private _onEntityPicked(e: CustomEvent) {
    const entityId = e.detail?.value as string;
    const picker = e.target as HTMLElement & { value: string };
    picker.value = "";
    if (!entityId || !entityId.startsWith("climate.")) return;
    this._addDevice(entityId);
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-device-section": RsDeviceSection;
  }
}
