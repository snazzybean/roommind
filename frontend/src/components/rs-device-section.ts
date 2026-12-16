import { LitElement, html, css, nothing, type PropertyValues } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import type { HomeAssistant, HassArea, DeviceConfig, DeviceType, RoomLiveData } from "../types";
import { getEntitiesForArea } from "../utils/room-state";
import { localize } from "../utils/localize";
import { getSelectValue, openEntityInfo } from "../utils/events";
import { tempUnit, toDisplayDelta } from "../utils/temperature";
import { fanModeLabel, hasDirectValve, resolveHeatingSystemType } from "../utils/device-utils";
import { formatMinutes, formatNumber, formatPercent } from "../utils/format";
import {
  DEFAULT_HUMIDITY_MAX,
  DEFAULT_HUMIDITY_MIN,
  HUMIDITY_LIMIT_GAP,
  MAX_HUMIDITY_MAX,
  MAX_HUMIDITY_MIN,
  MIN_HUMIDITY_MAX,
  MIN_HUMIDITY_MIN,
} from "../utils/constants";
import { tokens } from "../styles/tokens";
import { inputStyles } from "../styles/input-styles";
import { formStyles } from "../styles/form-styles";
import type { RsSegmentOption } from "./shared/rs-segmented";
import "./shared/rs-confirm-dialog";
import "./shared/rs-field";
import "./shared/rs-number-field";
import "./shared/rs-info-icon";
import "./shared/rs-list-row";
import "./shared/rs-segmented";

// Mirrors DEFAULT_IDLE_SETBACK_OFFSET in utils/device_utils.py.
const IDLE_SETBACK_OFFSET_C = 2;
/** Range of the per-device setback distance, °C (websocket_api schema). */
const SETBACK_OFFSET_MIN = 0;
const SETBACK_OFFSET_MAX = 10;
// Mirrors MAX_BOOST_MIN/MAX in utils/device_utils.py (#601)
const MAX_BOOST_MIN = 2;
const MAX_BOOST_MAX = 15;
// Below this the info text warns that the unit may stop early (sim, #601)
const MAX_BOOST_ADVISED_C = 3;

/**
 * UI-only sentinel for "inherit the global setting".  ha-select cannot render an
 * option whose value is the empty string, so the stored "" would show up as a
 * blank field.  Mapped back to "" on save; "__keep__" keeps its own meaning
 * (send no fan mode at all) and must not be folded into this.
 */
const INHERIT = "__inherit__";

const fromInherit = (value: string | undefined): string => (value === INHERIT ? "" : (value ?? ""));

/** Below this own width the dialog shows the device list and one device's settings in turn. */
const NARROW_PX = 600;

/** `_returnFocus` value: focus the first entry of the device list (after a removal). */
const LIST_FOCUS = "\u0000list";

type IdleAction = NonNullable<DeviceConfig["idle_action"]>;

@customElement("rs-device-section")
export class RsDeviceSection extends LitElement {
  @property({ attribute: false }) public hass!: HomeAssistant;
  @property({ attribute: false }) public area!: HassArea;
  @property({ attribute: false }) public devices: DeviceConfig[] = [];
  @property({ type: String }) public selectedTempSensor = "";
  @property({ type: String }) public humiditySensor = "";
  @property({ type: String }) public humidifierEntity = "";
  @property({ type: String }) public dehumidifierEntity = "";
  @property({ attribute: false }) public humidityMin: number | null = null;
  @property({ attribute: false }) public humidityMax: number | null = null;
  @property({ attribute: false }) public ecoHumidify: number | null = null;
  @property({ attribute: false }) public ecoDehumidify: number | null = null;
  @property({ type: Boolean }) public prehumidifyEnabled = true;
  @property({ type: String }) public humidifierSetpointMode: "proportional" | "direct" =
    "proportional";
  @property({ type: Number }) public humidifierSetpointOffset = 0;
  @property({ type: String }) public dehumidifierSetpointMode: "proportional" | "direct" =
    "proportional";
  @property({ type: Number }) public dehumidifierSetpointOffset = 0;
  @property({ attribute: false }) public live?: RoomLiveData;
  @property({ attribute: false }) public valveProtectionExclude: Set<string> = new Set();
  @property({ type: Boolean }) public valveProtectionEnabled = false;
  @property({ type: Boolean }) public coilDryEnabledGlobal = false;
  @property({ type: Number }) public coilDryMinutesGlobal = 20;
  @property({ type: String }) public coilDryModeGlobal = "fan_only";
  @property({ type: String }) public coilDryFanModeGlobal = "low";

  @property({ type: Boolean }) public editing = false;
  /** Device the edit view opens with (e.g. the row the user tapped). */
  @property({ type: String }) public focusEntity = "";
  @state() private _showBoostHint = false;
  @state() private _selectedThermostats: Set<string> = new Set();
  @state() private _selectedCoolingDevices: Set<string> = new Set();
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
    if (
      changed.has("devices") ||
      changed.has("humidifierEntity") ||
      changed.has("dehumidifierEntity")
    ) {
      this._selectedThermostats = new Set(
        this.devices.filter((d) => d.type === "trv").map((d) => d.entity_id),
      );
      this._selectedCoolingDevices = new Set(
        this.devices.filter((d) => d.type === "ac").map((d) => d.entity_id),
      );
      this._heatingSystemType = resolveHeatingSystemType(this.devices);

      // Keep _selectedForEdit valid: clear if device was removed,
      // auto-select first device when nothing is selected.
      const inRoom = this._allInRoomIds();
      if (this._selectedForEdit && !inRoom.has(this._selectedForEdit)) {
        this._selectedForEdit = "";
        this._detailOpen = false;
      }
      if (!this._selectedForEdit) {
        if (this.devices.length > 0) {
          this._selectedForEdit = this._orderedDevices()[0].entity_id;
        } else if (this.humidifierEntity) {
          this._selectedForEdit = this.humidifierEntity;
        } else if (this.dehumidifierEntity) {
          this._selectedForEdit = this.dehumidifierEntity;
        }
      }
    }
    if (changed.has("focusEntity") && this._allInRoomIds().has(this.focusEntity)) {
      this._selectedForEdit = this.focusEntity;
      this._detailOpen = true;
    }
  }

  private _allInRoomIds(): Set<string> {
    const ids = new Set(this.devices.map((d) => d.entity_id));
    if (this.humidifierEntity) ids.add(this.humidifierEntity);
    if (this.dehumidifierEntity) ids.add(this.dehumidifierEntity);
    return ids;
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

  private _renderViewMode() {
    const l = this.hass.language;
    const ordered = [
      ...this.devices.filter((d) => d.type === "trv"),
      ...this.devices.filter((d) => d.type !== "trv"),
    ];
    const hasAny =
      ordered.length > 0 || Boolean(this.humidifierEntity) || Boolean(this.dehumidifierEntity);
    return html`
      ${ordered.map((d) => this._renderViewRow(d))}
      ${this.humidifierEntity ? this._renderHumidityDeviceViewRow(this.humidifierEntity, "humidifier") : nothing}
      ${this.dehumidifierEntity ? this._renderHumidityDeviceViewRow(this.dehumidifierEntity, "dehumidifier") : nothing}
      <rs-list-row
        clickable
        plain-icon
        variant="primary"
        icon="mdi:plus"
        .heading=${localize("detail.devices.add", l)}
        .secondary=${hasAny ? "" : localize("detail.devices.none_hint", l)}
        ?wrap=${!hasAny}
        @row-click=${(e: Event) => this._fireEdit(e)}
      ></rs-list-row>
    `;
  }

  private _renderHumidityDeviceViewRow(entityId: string, role: "humidifier" | "dehumidifier") {
    const l = this.hass.language;
    const st = this.hass.states[entityId];
    const friendlyName = (st?.attributes?.friendly_name as string) || entityId;
    const status = this._humidityDeviceLiveStatus(entityId, role);
    const parts: string[] = [
      localize(
        role === "humidifier" ? "detail.sensors.humidifier" : "detail.sensors.dehumidifier",
        l,
      ),
    ];
    const target = role === "humidifier" ? this.humidityMin : this.humidityMax;
    if (target != null) {
      parts.push(
        localize(
          role === "humidifier" ? "sensors.humidity_range_low" : "sensors.humidity_range_high",
          l,
          { value: target },
        ),
      );
    }
    const mode =
      role === "humidifier" ? this.humidifierSetpointMode : this.dehumidifierSetpointMode;
    if (mode === "direct" && this.humiditySensor) {
      parts.push(localize("devices.setpoint_mode_direct", l));
    }
    const value = [status.text, status.humidity].filter(Boolean).join(" · ");

    return html`<rs-list-row
      clickable
      chevron
      .icon=${role === "humidifier" ? "mdi:air-humidifier" : "mdi:water-minus"}
      .iconColor=${status.color}
      icon-label=${localize("detail.more_info", l)}
      .heading=${friendlyName}
      .secondary=${parts.join(" · ")}
      .value=${value}
      @row-click=${(e: Event) => this._fireEdit(e, entityId)}
      @icon-click=${() => openEntityInfo(this, entityId)}
    ></rs-list-row>`;
  }

  private _humidityDeviceLiveStatus(
    entityId: string,
    role: "humidifier" | "dehumidifier",
  ): { text: string; color: string; humidity: string } {
    const l = this.hass.language;
    const st = this.hass.states[entityId];
    if (!st || st.state === "unavailable") {
      return { text: localize("detail.devices.unavailable", l), color: "", humidity: "" };
    }
    const active =
      role === "humidifier" ? !!this.live?.humidifier_active : !!this.live?.dehumidifier_active;
    const isOn = st.state === "on" || st.state === "humidifying" || st.state === "drying";
    let text = "";
    let color = "";
    if (active || isOn) {
      text = localize("detail.on", l);
      color = role === "humidifier" ? "var(--rs-cool)" : "var(--rs-ok)";
    } else if (st.state === "off") {
      text = localize("card.state.off", l);
    } else {
      text = st.state;
    }
    const ch =
      typeof st.attributes?.current_humidity === "number"
        ? st.attributes.current_humidity
        : typeof this.live?.current_humidity === "number"
          ? this.live.current_humidity
          : null;
    const humidity = typeof ch === "number" ? formatPercent(ch, this.hass) : "";
    return { text, color, humidity };
  }

  /** "Thermostat · Heizkörper · Absenkung · Direktes Ventil": type and what is set apart. */
  private _deviceSummary(device: DeviceConfig): string {
    const l = this.hass.language;
    const parts: string[] = [localize(device.type === "trv" ? "card.thermostat" : "card.ac", l)];
    if (device.type === "trv") {
      const hst = device.heating_system_type || this._heatingSystemType;
      if (hst) {
        parts.push(
          hst === "radiator"
            ? localize("devices.system_type_radiator", l)
            : hst === "underfloor"
              ? localize("devices.system_type_underfloor", l)
              : hst,
        );
      }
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
    const entityState = this.hass.states[entityId];
    const friendlyName = (entityState?.attributes?.friendly_name as string) || entityId;
    const attrs = entityState?.attributes ?? {};
    const action = attrs.hvac_action as string | undefined;
    const unavailable = !entityState || entityState.state === "unavailable";

    let status = "";
    let color = "";
    if (unavailable) status = localize("detail.devices.unavailable", l);
    else if (action === "heating" || action === "preheating") {
      status = localize("card.state.heating", l);
      color = "var(--rs-heat)";
    } else if (action === "cooling") {
      status = localize("card.state.cooling", l);
      color = "var(--rs-cool)";
    } else if (entityState.state === "off") status = localize("card.state.off", l);
    const ct = attrs.current_temperature;
    // Device readings are already in Home Assistant's unit.
    const temp =
      typeof ct === "number" ? `${formatNumber(ct, this.hass, 1)}\u00a0${tempUnit(this.hass)}` : "";
    const value = [status, temp].filter(Boolean).join(" · ");

    return html`<rs-list-row
      clickable
      chevron
      .icon=${device.type === "trv" ? "mdi:thermostat" : "mdi:air-conditioner"}
      .iconColor=${color}
      icon-label=${localize("detail.more_info", l)}
      .heading=${friendlyName}
      .secondary=${this._deviceSummary(device)}
      .value=${value}
      @row-click=${(e: Event) => this._fireEdit(e, entityId)}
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

  /** Humidifier and dehumidifier entities of the area (humidifier.* and matching switch.*). */
  private _areaHumidityDeviceIds(): string[] {
    return getEntitiesForArea(this.area.area_id, this.hass?.entities, this.hass?.devices)
      .map((e) => e.entity_id)
      .filter((id) => {
        const afterDot = id.substring(id.indexOf(".") + 1);
        if (afterDot.startsWith("roommind_")) return false;
        if (id.startsWith("humidifier.")) return true;
        if (
          id.startsWith("switch.") &&
          /nawil|humid|osusz|dehum/i.test(id) &&
          !/diod|led|dzwiek|sound|buzzer|display|child_lock|safe_mode/i.test(id)
        ) {
          return true;
        }
        return false;
      });
  }

  private _detectHumidityRole(entityId: string): "humidifier" | "dehumidifier" {
    const dc = this.hass?.states?.[entityId]?.attributes?.device_class as string | undefined;
    if (dc === "dehumidifier" || /osusz|dehum/i.test(entityId)) return "dehumidifier";
    return "humidifier";
  }

  private _humidityRoleOf(entityId: string): "humidifier" | "dehumidifier" | null {
    if (entityId && entityId === this.humidifierEntity) return "humidifier";
    if (entityId && entityId === this.dehumidifierEntity) return "dehumidifier";
    return null;
  }

  private _renderEditMode() {
    const device = this.devices.find((d) => d.entity_id === this._selectedForEdit);
    const humRole = !device ? this._humidityRoleOf(this._selectedForEdit) : null;
    const hasSelection = Boolean(device || humRole);
    const detailContent = device
      ? this._renderDeviceDetail(device)
      : humRole
        ? this._renderHumidityDeviceDetail(this._selectedForEdit, humRole)
        : nothing;
    if (this._narrow) {
      if (this._detailOpen && hasSelection) {
        return html`<button type="button" class="back" @click=${this._onBack}>
            <ha-icon icon="mdi:arrow-left" aria-hidden="true"></ha-icon>
            ${localize("detail.devices.back", this.hass.language)}
          </button>
          <div class="detail flat">${detailContent}</div>`;
      }
      return html`${this._renderList()} ${this._renderRoomSection()}`;
    }
    return html`
      <div class="md ${hasSelection ? "" : "single"}">
        ${this._renderList()}
        ${hasSelection ? html`<div class="detail box">${detailContent}</div>` : nothing}
      </div>
      ${this._renderRoomSection()}
    `;
  }

  private _renderList() {
    const l = this.hass.language;
    const inRoom = this._allInRoomIds();
    const suggestions = [...this._areaClimateIds(), ...this._areaHumidityDeviceIds()].filter(
      (id) => !inRoom.has(id),
    );
    const hasInRoom =
      this.devices.length > 0 || Boolean(this.humidifierEntity) || Boolean(this.dehumidifierEntity);
    return html`<div class="list">
      ${
        hasInRoom
          ? html`<h4 class="group-title">${localize("detail.devices.in_room", l)}</h4>
              ${this._orderedDevices().map((d) => this._renderListRow(d))}
              ${this.humidifierEntity ? this._renderHumidityListRow(this.humidifierEntity, "humidifier") : nothing}
              ${this.dehumidifierEntity ? this._renderHumidityListRow(this.dehumidifierEntity, "dehumidifier") : nothing}`
          : nothing
      }
      ${
        suggestions.length
          ? html`<h4 class="group-title">${localize("detail.devices.in_area", l)}</h4>
              ${suggestions.map((id) => this._renderSuggestion(id))}`
          : nothing
      }
      ${
        !hasInRoom && !suggestions.length
          ? html`<p class="note">${localize("devices.no_climate", l)}</p>`
          : nothing
      }
      <ha-entity-picker
        .hass=${this.hass}
        .includeDomains=${["climate", "humidifier", "switch", "input_boolean"]}
        .entityFilter=${this._entityFilter}
        .value=${""}
        .label=${localize("detail.devices.add", l)}
        @value-changed=${this._onEntityPicked}
      ></ha-entity-picker>
    </div>`;
  }

  private _renderHumidityListRow(entityId: string, role: "humidifier" | "dehumidifier") {
    const l = this.hass.language;
    const status = this._humidityDeviceLiveStatus(entityId, role);
    const areaHumIds = this._areaHumidityDeviceIds();
    const areaAllIds = getEntitiesForArea(
      this.area.area_id,
      this.hass?.entities,
      this.hass?.devices,
    ).map((e) => e.entity_id);
    const external = !areaHumIds.includes(entityId) && !areaAllIds.includes(entityId);
    const secondary = [
      localize(
        role === "humidifier" ? "detail.sensors.humidifier" : "detail.sensors.dehumidifier",
        l,
      ),
      status.text,
      external ? localize("devices.other_area", l) : "",
    ].filter(Boolean);
    return html`<rs-list-row
      clickable
      data-eid=${entityId}
      .chevron=${this._narrow}
      .selected=${!this._narrow && entityId === this._selectedForEdit}
      .icon=${role === "humidifier" ? "mdi:air-humidifier" : "mdi:water-minus"}
      .iconColor=${status.color}
      .heading=${this._name(entityId)}
      .secondary=${secondary.join(" · ")}
      .value=${status.humidity}
      @row-click=${() => this._openDetail(entityId)}
    ></rs-list-row>`;
  }

  private _renderListRow(device: DeviceConfig) {
    const l = this.hass.language;
    const id = device.entity_id;
    const status = this._liveStatus(id, false);
    const external = !this._areaClimateIds().includes(id);
    const secondary = [
      localize(device.type === "trv" ? "devices.type_thermostat" : "devices.type_ac", l),
      status.text,
      external ? localize("devices.other_area", l) : "",
    ].filter(Boolean);
    return html`<rs-list-row
      clickable
      data-eid=${id}
      .chevron=${this._narrow}
      .selected=${!this._narrow && id === this._selectedForEdit}
      .icon=${device.type === "trv" ? "mdi:thermostat" : "mdi:air-conditioner"}
      .iconColor=${status.color}
      .heading=${this._name(id)}
      .secondary=${secondary.join(" · ")}
      .value=${status.temp}
      @row-click=${() => this._openDetail(id)}
    ></rs-list-row>`;
  }

  private _renderSuggestion(entityId: string) {
    const l = this.hass.language;
    const isClimate = entityId.startsWith("climate.");
    const role = isClimate ? null : this._detectHumidityRole(entityId);
    const val = isClimate
      ? this._liveStatus(entityId, false).temp
      : this._humidityDeviceLiveStatus(entityId, role!).humidity;
    const sub = isClimate
      ? localize("detail.devices.add_suggestion", l)
      : `${localize(role === "humidifier" ? "detail.sensors.humidifier" : "detail.sensors.dehumidifier", l)} · ${localize("detail.devices.add_suggestion", l)}`;
    return html`<rs-list-row
      clickable
      plain-icon
      icon="mdi:plus"
      .heading=${this._name(entityId)}
      .secondary=${sub}
      .value=${val}
      @row-click=${() => (isClimate ? this._addDevice(entityId) : this._addHumidityDevice(entityId, role!))}
    ></rs-list-row>`;
  }

  /** Heating system type: one value for all TRVs of the room. */
  private _renderRoomSection() {
    if (this._selectedThermostats.size === 0) return nothing;
    const l = this.hass.language;
    return html`<section class="room-section group">
      <h4 class="group-title">
        ${localize("devices.heating_system_type", l)}
        <rs-info-icon .text=${localize("devices.heating_system_type_info", l)}></rs-info-icon>
      </h4>
      <p class="note">${localize("devices.heating_system_type_scope", l)}</p>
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
    </section>`;
  }

  /** Segmented choice with the stored value kept visible even when it is not offered. */
  private _choice(
    label: string,
    options: RsSegmentOption[],
    value: string,
    onPick: (value: string) => void,
    extra?: RsSegmentOption,
  ) {
    const opts = extra && !options.some((o) => o.value === value) ? [...options, extra] : options;
    return html`<rs-segmented
      wrap
      .label=${label}
      .options=${opts}
      .value=${value}
      @value-changed=${(e: CustomEvent<{ value: string }>) => {
        e.stopPropagation();
        onPick(e.detail.value);
      }}
    ></rs-segmented>`;
  }

  private _renderDeviceDetail(device: DeviceConfig) {
    const l = this.hass.language;
    const id = device.entity_id;
    const isTrv = device.type === "trv";
    const status = this._liveStatus(id, true);
    const external = !this._areaClimateIds().includes(id);
    const hasSensor = !!this.selectedTempSensor;
    const hasValve = hasDirectValve(device);
    const showValve = this._showValveFields(device);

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

      <div class="group">
        <h4 class="group-title">
          ${localize("devices.type_label", l)}
          <rs-info-icon .text=${localize("devices.type_info", l)}></rs-info-icon>
        </h4>
        ${this._choice(
          localize("devices.type_label", l),
          [
            {
              value: "trv",
              label: localize("devices.type_thermostat", l),
              icon: "mdi:thermostat",
            },
            { value: "ac", label: localize("devices.type_ac", l), icon: "mdi:air-conditioner" },
          ],
          device.type,
          (v) => this._onDeviceTypeChange(id, v as DeviceType),
        )}
        ${hasSensor ? nothing : html`<p class="note">${localize("devices.managed_note", l)}</p>`}
      </div>

      ${isTrv ? this._renderDeviceEmitterTypeGroup(device) : nothing}
      ${hasSensor && !hasValve ? this._renderControlGroup(device) : nothing}
      ${hasValve && device.valve_thermostat_off ? nothing : this._renderIdleGroup(device)}
      ${isTrv && (showValve || this.valveProtectionEnabled) ? this._renderValveGroup(device) : nothing}
      ${device.type === "ac" ? this._renderCoilDryGroup(device) : nothing}
      <div class="group">${this._renderRemove(device)}</div>
    `;
  }

  private _renderDeviceEmitterTypeGroup(device: DeviceConfig) {
    const l = this.hass.language;
    const id = device.entity_id;
    const hst = device.heating_system_type ?? this._heatingSystemType ?? "";
    return html`<div class="group">
      <h4 class="group-title">
        ${localize("devices.heating_system_type", l)}
        <rs-info-icon .text=${localize("devices.heating_system_type_info", l)}></rs-info-icon>
      </h4>
      ${this._choice(
        localize("devices.heating_system_type", l),
        [
          { value: "", label: localize("devices.system_type_none", l) },
          {
            value: "radiator",
            label: localize("devices.system_type_radiator", l),
            icon: "mdi:radiator",
          },
          {
            value: "underfloor",
            label: localize("devices.system_type_underfloor", l),
            icon: "mdi:waves",
          },
        ],
        hst,
        (v) => this._onSingleDeviceHeatingSystemTypeChange(id, v),
      )}
    </div>`;
  }

  private _renderControlGroup(device: DeviceConfig) {
    const l = this.hass.language;
    const id = device.entity_id;
    return html`<div class="group">
      <h4 class="group-title">
        ${localize("devices.setpoint_mode", l)}
        <rs-info-icon .text=${localize("devices.setpoint_mode_info", l)}></rs-info-icon>
      </h4>
      ${this._choice(
        localize("devices.setpoint_mode", l),
        [
          { value: "proportional", label: localize("devices.setpoint_mode_proportional", l) },
          { value: "direct", label: localize("devices.setpoint_mode_direct", l) },
        ],
        device.setpoint_mode ?? "proportional",
        (v) => this._onSetpointModeChange(id, v),
      )}
      ${
        device.setpoint_mode === "direct"
          ? html`<rs-number-field
              .hass=${this.hass}
              kind="temperature-delta"
              .label=${localize("devices.setpoint_offset", l)}
              .info=${localize("devices.setpoint_offset_info", l)}
              .value=${device.setpoint_offset ?? 0}
              .min=${-10}
              .max=${10}
              @value-changed=${(e: CustomEvent<{ value: number }>) =>
                this._onSetpointOffsetChange(id, e.detail.value)}
            ></rs-number-field>`
          : device.type === "ac"
            ? html`<rs-number-field
                .hass=${this.hass}
                kind="temperature-delta"
                allow-empty
                .label=${localize("devices.max_boost", l)}
                .info=${localize("devices.max_boost_info", l, {
                  delta: `${formatNumber(toDisplayDelta(MAX_BOOST_ADVISED_C, this.hass), this.hass)}\u00a0${tempUnit(this.hass)}`,
                })}
                .value=${device.max_boost ?? null}
                .min=${MAX_BOOST_MIN}
                .max=${MAX_BOOST_MAX}
                @value-changed=${(e: CustomEvent<{ value: number | null }>) =>
                  this._onMaxBoostChange(id, e.detail.value)}
              ></rs-number-field>`
            : nothing
      }
    </div>`;
  }

  private _renderIdleGroup(device: DeviceConfig) {
    const l = this.hass.language;
    const id = device.entity_id;
    const isTrv = device.type === "trv";
    const st = this.hass.states[id];
    const hvacModes = (st?.attributes?.hvac_modes ?? []) as string[];
    const fanModes = (st?.attributes?.fan_modes ?? []) as string[];
    const idle: IdleAction = device.idle_action ?? "off";
    const option = (value: IdleAction) => ({
      value,
      label: localize(`devices.idle_action_${value}`, l),
    });
    const options = isTrv
      ? [option("off"), option("low"), option("setback")]
      : [
          option("off"),
          ...(hvacModes.includes("fan_only") ? [option("fan_only")] : []),
          option("setback"),
        ];
    return html`<div class="group">
      <h4 class="group-title">
        ${localize("devices.idle_action", l)}
        <rs-info-icon
          .text=${
            isTrv ? localize("devices.idle_info_trv", l) : localize("devices.idle_info_ac", l)
          }
        ></rs-info-icon>
      </h4>
      ${this._choice(
        localize("devices.idle_action", l),
        options,
        idle,
        (v) => this._onIdleActionChange(id, v),
        option(idle),
      )}
      ${
        !isTrv && idle === "fan_only"
          ? html`<rs-field .info=${localize("devices.idle_fan_mode_info", l)}>
              <ha-select
                .label=${localize("devices.idle_fan_mode", l)}
                .value=${device.idle_fan_mode === "" ? "__keep__" : (device.idle_fan_mode ?? "low")}
                .options=${[
                  { value: "__keep__", label: localize("devices.idle_fan_mode_keep", l) },
                  ...fanModes.map((fm) => ({ value: fm, label: this._fanModeLabel(id, fm) })),
                ]}
                @selected=${(e: Event) => {
                  const v = getSelectValue(e);
                  this._onIdleFanModeChange(id, v === "__keep__" ? "" : v);
                }}
                @closed=${(e: Event) => e.stopPropagation()}
                fixedMenuPosition
              >
                <ha-list-item value="__keep__"
                  >${localize("devices.idle_fan_mode_keep", l)}</ha-list-item
                >
                ${fanModes.map(
                  (fm) =>
                    html`<ha-list-item value=${fm}>${this._fanModeLabel(id, fm)}</ha-list-item>`,
                )}
              </ha-select>
            </rs-field>`
          : nothing
      }
      ${
        idle === "setback"
          ? html`<rs-number-field
              .hass=${this.hass}
              kind="temperature-delta"
              allow-empty
              .label=${localize("devices.setback_offset", l)}
              .info=${localize("devices.setback_offset_info", l, {
                delta: `${formatNumber(toDisplayDelta(this._autoSetbackOffset(device), this.hass), this.hass)}\u00a0${tempUnit(this.hass)}`,
              })}
              .value=${device.setback_offset ?? null}
              .min=${SETBACK_OFFSET_MIN}
              .max=${SETBACK_OFFSET_MAX}
              @value-changed=${(e: CustomEvent<{ value: number | null }>) =>
                this._onSetbackOffsetChange(id, e.detail.value)}
            ></rs-number-field>`
          : nothing
      }
      ${
        !isTrv && idle === "setback" && this.selectedTempSensor
          ? html`<rs-list-row
              switch
              wrap
              .heading=${localize("devices.setback_auto_off", l)}
              .checked=${device.setback_auto_off ?? false}
              @toggle-changed=${(e: CustomEvent<boolean>) =>
                this._onSetbackAutoOffChange(id, e.detail)}
            >
              <rs-info-icon
                slot="end"
                .text=${localize("devices.setback_auto_off_info", l)}
              ></rs-info-icon>
            </rs-list-row>`
          : nothing
      }
    </div>`;
  }

  /** Direct valve control needs the room sensor; offered when the TRV has number entities. */
  private _showValveFields(device: DeviceConfig): boolean {
    if (device.type !== "trv" || !this.selectedTempSensor) return false;
    return hasDirectValve(device) || this._deviceNumberEntities(device.entity_id).length > 0;
  }

  private _renderValveGroup(device: DeviceConfig) {
    const l = this.hass.language;
    const id = device.entity_id;
    const numbers = this._deviceNumberEntities(id);
    const hasValve = hasDirectValve(device);
    // A recognised pair needs no entity picking: one switch, the pickers stay for anything else
    const pair = this._detectValvePair(numbers);
    const idleOpening = device.valve_closing_mode === "idle_opening";
    // The TRV has one valve position entity and no second value (Bosch BTH-RA pi_heating_demand)
    const single = device.valve_closing_mode === "single";
    const asToggle =
      !!pair &&
      !idleOpening &&
      !single &&
      (!device.valve_opening_entity ||
        (device.valve_opening_entity === pair[0] && device.valve_closing_entity === pair[1]));
    const show = this._showValveFields(device);
    const picker = (value: string, label: string, onChange: (v: string) => void) =>
      html`<ha-entity-picker
        .hass=${this.hass}
        .includeDomains=${["number"]}
        .includeEntities=${numbers.length ? numbers : undefined}
        .value=${value}
        .label=${label}
        @value-changed=${(e: CustomEvent) => onChange(e.detail.value as string)}
      ></ha-entity-picker>`;

    return html`<div class="group">
      <h4 class="group-title">${localize("devices.group_valve", l)}</h4>
      ${
        show && asToggle
          ? html`<rs-list-row
              switch
              wrap
              .heading=${localize("devices.valve_direct_control", l)}
              .checked=${hasValve}
              @toggle-changed=${(e: CustomEvent<boolean>) =>
                this._onValveToggle(id, e.detail ? pair : null)}
            >
              <rs-info-icon
                slot="end"
                .text=${localize("devices.valve_direct_info", l)}
              ></rs-info-icon>
            </rs-list-row>`
          : nothing
      }
      ${
        show && !asToggle
          ? html`<rs-field
                .info=${localize(single ? "devices.valve_single_info" : "devices.valve_opening_info", l)}
              >
                ${picker(
                  device.valve_opening_entity ?? "",
                  localize(
                    single ? "devices.valve_single_entity" : "devices.valve_opening_entity",
                    l,
                  ),
                  (v) => this._onValveOpeningChange(id, v, numbers),
                )}
              </rs-field>
              ${
                single
                  ? nothing
                  : html`<rs-field
                      .info=${localize(
                        idleOpening
                          ? "devices.valve_idle_opening_info"
                          : "devices.valve_closing_info",
                        l,
                      )}
                    >
                      ${picker(
                        device.valve_closing_entity ?? "",
                        localize(
                          idleOpening
                            ? "devices.valve_idle_opening_entity"
                            : "devices.valve_closing_entity",
                          l,
                        ),
                        (v) => this._onValveClosingChange(id, v),
                      )}
                    </rs-field>`
              }
              <rs-field
                .label=${localize("devices.valve_closing_mode", l)}
                .info=${localize("devices.valve_closing_mode_info", l)}
              >
                ${this._choice(
                  localize("devices.valve_closing_mode", l),
                  [
                    {
                      value: "closing_degree",
                      label: localize("devices.valve_closing_mode_closing_degree", l),
                    },
                    {
                      value: "idle_opening",
                      label: localize("devices.valve_closing_mode_idle_opening", l),
                    },
                    {
                      value: "single",
                      label: localize("devices.valve_closing_mode_single", l),
                    },
                  ],
                  single ? "single" : idleOpening ? "idle_opening" : "closing_degree",
                  (v) => this._onValveClosingModeChange(id, v),
                )}
              </rs-field>`
          : nothing
      }
      ${
        show && hasValve && single
          ? html`<rs-list-row
              switch
              wrap
              .heading=${localize("devices.valve_thermostat_off", l)}
              .checked=${device.valve_thermostat_off ?? false}
              @toggle-changed=${(e: CustomEvent<boolean>) =>
                this._onValveThermostatOffChange(id, e.detail)}
            >
              <rs-info-icon
                slot="end"
                .text=${localize("devices.valve_thermostat_off_info", l)}
              ></rs-info-icon>
            </rs-list-row>`
          : nothing
      }
      ${
        this.valveProtectionEnabled
          ? html`<rs-list-row
              switch
              wrap
              .heading=${localize("devices.valve_protection_exclude", l)}
              .checked=${this.valveProtectionExclude.has(id)}
              @toggle-changed=${(e: CustomEvent<boolean>) =>
                this._onValveProtectionExcludeToggle(id, e.detail)}
            >
              <rs-info-icon
                slot="end"
                .text=${localize("devices.valve_protection_exclude_info", l)}
              ></rs-info-icon>
            </rs-list-row>`
          : nothing
      }
    </div>`;
  }

  private _renderCoilDryGroup(device: DeviceConfig) {
    const l = this.hass.language;
    const id = device.entity_id;
    const coilDry = device.coil_dry ?? "inherit";
    const fanModes = (this.hass.states[id]?.attributes?.fan_modes ?? []) as string[];
    const modeLabel = (m: string) =>
      localize(m === "dry" ? "devices.coil_dry_mode_dry" : "devices.coil_dry_mode_fan_only", l);
    const modeInherit = localize("devices.coil_dry_mode_inherit", l, {
      value: modeLabel(this.coilDryModeGlobal),
    });
    const fanInherit = localize("devices.coil_dry_fan_mode_inherit", l, {
      value: this._globalFanModeLabel(l, id),
    });
    const ownMinutes = (device.coil_dry_minutes ?? 0) > 0;
    // Nothing runs for this device: its details would only be noise
    const runs = coilDry === "on" || (coilDry === "inherit" && this.coilDryEnabledGlobal);
    return html`<div class="group">
      <h4 class="group-title">
        ${localize("devices.group_coil_dry", l)}
        <rs-info-icon .text=${localize("devices.coil_dry_info", l)}></rs-info-icon>
      </h4>
      ${this._choice(
        localize("devices.group_coil_dry", l),
        [
          {
            value: "inherit",
            label: localize(
              this.coilDryEnabledGlobal
                ? "devices.coil_dry_inherit_on"
                : "devices.coil_dry_inherit_off",
              l,
            ),
          },
          { value: "on", label: localize("devices.coil_dry_on", l) },
          { value: "off", label: localize("devices.coil_dry_off", l) },
        ],
        coilDry,
        (v) => this._onCoilDryChange(id, v),
      )}
      ${
        coilDry === "inherit" && !this.coilDryEnabledGlobal
          ? html`<p class="note">${localize("devices.coil_dry_global_off_hint", l)}</p>`
          : nothing
      }
      ${
        runs
          ? html`<rs-field
                .label=${localize("devices.coil_dry_minutes", l)}
                .info=${localize("devices.coil_dry_minutes_info", l)}
              >
                ${this._choice(
                  localize("devices.coil_dry_minutes", l),
                  [
                    {
                      value: INHERIT,
                      label: localize("devices.coil_dry_mode_inherit", l, {
                        value: formatMinutes(this.coilDryMinutesGlobal, l),
                      }),
                    },
                    { value: "own", label: localize("devices.coil_dry_minutes_own", l) },
                  ],
                  ownMinutes ? "own" : INHERIT,
                  (v) =>
                    this._onCoilDryMinutesChange(id, v === "own" ? this.coilDryMinutesGlobal : 0),
                )}
              </rs-field>
              ${
                ownMinutes
                  ? html`<rs-number-field
                      .label=${localize("devices.coil_dry_minutes_own", l)}
                      suffix="min"
                      .min=${1}
                      .max=${60}
                      .value=${device.coil_dry_minutes ?? this.coilDryMinutesGlobal}
                      @value-changed=${(e: CustomEvent<{ value: number }>) =>
                        this._onCoilDryMinutesChange(id, e.detail.value)}
                    ></rs-number-field>`
                  : nothing
              }
              <rs-field
                .label=${localize("devices.coil_dry_mode", l)}
                .info=${localize("devices.coil_dry_mode_info", l)}
              >
                ${this._choice(
                  localize("devices.coil_dry_mode", l),
                  [
                    { value: INHERIT, label: modeInherit },
                    { value: "fan_only", label: modeLabel("fan_only") },
                    { value: "dry", label: modeLabel("dry") },
                  ],
                  device.coil_dry_mode || INHERIT,
                  (v) => this._onCoilDryModeChange(id, fromInherit(v)),
                )}
              </rs-field>
              ${
                device.coil_dry_mode === "dry"
                  ? html`<p class="note warn">
                      <ha-icon icon="mdi:alert-outline" aria-hidden="true"></ha-icon>
                      <span>${localize("coil_dry.mode_dry_warning", l)}</span>
                    </p>`
                  : nothing
              }
              <rs-field .info=${localize("devices.coil_dry_fan_mode_info", l)}>
                <ha-select
                  .label=${localize("devices.coil_dry_fan_mode", l)}
                  .value=${device.coil_dry_fan_mode || INHERIT}
                  .options=${[
                    { value: INHERIT, label: fanInherit },
                    { value: "__keep__", label: localize("devices.coil_dry_fan_mode_keep", l) },
                    ...fanModes.map((fm) => ({ value: fm, label: this._fanModeLabel(id, fm) })),
                  ]}
                  @selected=${(e: Event) =>
                    this._onCoilDryFanModeChange(id, fromInherit(getSelectValue(e)))}
                  @closed=${(e: Event) => e.stopPropagation()}
                  fixedMenuPosition
                >
                  <ha-list-item value=${INHERIT}>${fanInherit}</ha-list-item>
                  <ha-list-item value="__keep__"
                    >${localize("devices.coil_dry_fan_mode_keep", l)}</ha-list-item
                  >
                  ${fanModes.map(
                    (fm) =>
                      html`<ha-list-item value=${fm}>${this._fanModeLabel(id, fm)}</ha-list-item>`,
                  )}
                </ha-select>
              </rs-field>`
          : nothing
      }
    </div>`;
  }

  /** A fan speed as Home Assistant names it for this device ("low" → "Niedrig"). */
  private _fanModeLabel(entityId: string, mode: string): string {
    return fanModeLabel(this.hass, mode, this.hass.states[entityId]);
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

  private _renderHumidityDeviceDetail(entityId: string, role: "humidifier" | "dehumidifier") {
    const l = this.hass.language;
    const isHum = role === "humidifier";
    const status = this._humidityDeviceLiveStatus(entityId, role);
    const areaAllIds = getEntitiesForArea(
      this.area.area_id,
      this.hass?.entities,
      this.hass?.devices,
    ).map((e) => e.entity_id);
    const external = !areaAllIds.includes(entityId);
    const dc = this.hass.states[entityId]?.attributes?.device_class as string | undefined;
    const canSwitchRole =
      !entityId.startsWith("humidifier.") || (dc !== "humidifier" && dc !== "dehumidifier");
    const spMode = isHum ? this.humidifierSetpointMode : this.dehumidifierSetpointMode;
    const spOffset = isHum ? this.humidifierSetpointOffset : this.dehumidifierSetpointOffset;
    const spModeKey = isHum ? "humidifier_setpoint_mode" : "dehumidifier_setpoint_mode";
    const spOffsetKey = isHum ? "humidifier_setpoint_offset" : "dehumidifier_setpoint_offset";
    const targetVal = isHum
      ? (this.humidityMin ?? DEFAULT_HUMIDITY_MIN)
      : (this.humidityMax ?? DEFAULT_HUMIDITY_MAX);
    const ecoVal = isHum ? this.ecoHumidify : this.ecoDehumidify;

    return html`
      <rs-list-row
        class="detail-head"
        wrap
        single-line
        .icon=${isHum ? "mdi:air-humidifier" : "mdi:water-minus"}
        .iconColor=${status.color}
        icon-label=${localize("detail.more_info", l)}
        .heading=${this._name(entityId)}
        .secondary=${[entityId, external ? localize("devices.other_area", l) : ""]
          .filter(Boolean)
          .join(" · ")}
        .value=${[status.text, status.humidity].filter(Boolean).join(" · ")}
        @icon-click=${() => openEntityInfo(this, entityId)}
      ></rs-list-row>

      ${
        canSwitchRole
          ? html`<div class="group">
              <h4 class="group-title">${localize("devices.type_label", l)}</h4>
              ${this._choice(
                localize("devices.type_label", l),
                [
                  {
                    value: "humidifier",
                    label: localize("detail.sensors.humidifier", l),
                    icon: "mdi:air-humidifier",
                  },
                  {
                    value: "dehumidifier",
                    label: localize("detail.sensors.dehumidifier", l),
                    icon: "mdi:water-minus",
                  },
                ],
                role,
                (v) =>
                  this._onHumidityDeviceRoleChange(
                    entityId,
                    role,
                    v as "humidifier" | "dehumidifier",
                  ),
              )}
            </div>`
          : nothing
      }

      <div class="group">
        <h4 class="group-title">
          ${localize("detail.sensors.humidity_control", l)}
          <rs-info-icon .text=${localize("sensors.humidity_control_info", l)}></rs-info-icon>
        </h4>
        ${
          isHum
            ? html`<rs-number-field
                  .label=${localize("sensors.humidity_min", l)}
                  .info=${localize("sensors.humidity_min_info", l)}
                  suffix="%"
                  .min=${MIN_HUMIDITY_MIN}
                  .max=${Math.min(MAX_HUMIDITY_MIN, (this.humidityMax ?? 100) - HUMIDITY_LIMIT_GAP)}
                  .value=${targetVal}
                  @value-changed=${(e: CustomEvent<{ value: number }>) =>
                    this._fireSensorChanged("humidity_min", e.detail.value)}
                ></rs-number-field>
                <rs-number-field
                  .label=${`${localize("sensors.humidity_min", l)} (Eco)`}
                  .info=${localize("sensors.humidity_min_info", l)}
                  suffix="%"
                  allow-empty
                  .min=${MIN_HUMIDITY_MIN}
                  .max=${Math.min(MAX_HUMIDITY_MIN, (this.humidityMax ?? 100) - HUMIDITY_LIMIT_GAP)}
                  .value=${ecoVal}
                  @value-changed=${(e: CustomEvent<{ value: number | null }>) =>
                    this._fireSensorChanged("eco_humidify", e.detail.value)}
                ></rs-number-field>`
            : html`<rs-number-field
                  .label=${localize("sensors.humidity_max", l)}
                  .info=${localize("sensors.humidity_max_info", l)}
                  suffix="%"
                  .min=${Math.max(MIN_HUMIDITY_MAX, (this.humidityMin ?? 0) + HUMIDITY_LIMIT_GAP)}
                  .max=${MAX_HUMIDITY_MAX}
                  .value=${targetVal}
                  @value-changed=${(e: CustomEvent<{ value: number }>) =>
                    this._fireSensorChanged("humidity_max", e.detail.value)}
                ></rs-number-field>
                <rs-number-field
                  .label=${`${localize("sensors.humidity_max", l)} (Eco)`}
                  .info=${localize("sensors.humidity_max_info", l)}
                  suffix="%"
                  allow-empty
                  .min=${Math.max(MIN_HUMIDITY_MAX, (this.humidityMin ?? 0) + HUMIDITY_LIMIT_GAP)}
                  .max=${MAX_HUMIDITY_MAX}
                  .value=${ecoVal}
                  @value-changed=${(e: CustomEvent<{ value: number | null }>) =>
                    this._fireSensorChanged("eco_dehumidify", e.detail.value)}
                ></rs-number-field>`
        }
        <rs-list-row
          switch
          wrap
          .heading=${localize("schedule.preheat_label", l)}
          .checked=${this.prehumidifyEnabled}
          @toggle-changed=${(e: CustomEvent<boolean>) =>
            this._fireSensorChanged("prehumidify_enabled", e.detail)}
        ></rs-list-row>
      </div>

      <div class="group">
        <h4 class="group-title">
          ${localize("devices.setpoint_mode", l)}
          <rs-info-icon .text=${localize("devices.setpoint_mode_info", l)}></rs-info-icon>
        </h4>
        ${this._choice(
          localize("devices.setpoint_mode", l),
          [
            { value: "proportional", label: localize("devices.setpoint_mode_proportional", l) },
            { value: "direct", label: localize("devices.setpoint_mode_direct", l) },
          ],
          spMode,
          (v) => this._fireSensorChanged(spModeKey, v),
        )}
        ${
          spMode === "direct"
            ? html`<rs-number-field
                .label=${localize("devices.setpoint_offset", l)}
                .info=${localize("devices.setpoint_offset_info", l)}
                suffix="%"
                .min=${-20}
                .max=${20}
                .step=${1}
                .value=${spOffset}
                @value-changed=${(e: CustomEvent<{ value: number }>) =>
                  this._fireSensorChanged(spOffsetKey, e.detail.value)}
              ></rs-number-field>`
            : nothing
        }
      </div>

      <div class="group">
        <rs-list-row
          class="remove"
          clickable
          variant="danger"
          icon="mdi:minus-circle-outline"
          .heading=${localize("detail.devices.remove", l)}
          @row-click=${() => {
            this._confirmRemove = entityId;
          }}
        ></rs-list-row>
        <rs-confirm-dialog
          .open=${this._confirmRemove === entityId}
          icon="mdi:minus-circle-outline"
          .heading=${localize("detail.devices.remove", l)}
          .message=${localize("detail.devices.remove_confirm", l, { name: this._name(entityId) })}
          .confirmLabel=${localize("detail.devices.remove_action", l)}
          @cancel=${() => {
            this._confirmRemove = "";
          }}
          @confirm=${() => this._removeHumidityDevice(role)}
        ></rs-confirm-dialog>
      </div>
    `;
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

  private _detectClimateType(entityId: string): "thermostat" | "ac" {
    const state = this.hass.states[entityId];
    const modes = (state?.attributes?.hvac_modes ?? []) as string[];
    // Only explicit heat/cool modes count. "auto" is ambiguous (device self-regulates)
    // and should not influence the initial classification. User can override manually.
    const canCool = modes.some((m) => ["cool", "heat_cool"].includes(m));
    if (canCool) return "ac";
    return "thermostat";
  }

  /** Adds a climate entity with its detected type and opens its settings. */
  private _addDevice(entityId: string) {
    if (this.devices.some((d) => d.entity_id === entityId)) return;
    const type: DeviceType = this._detectClimateType(entityId) === "thermostat" ? "trv" : "ac";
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

  private _onDeviceTypeChange(entityId: string, deviceType: DeviceType) {
    const newDevices = this.devices.map((d) => {
      if (d.entity_id !== entityId) return d;
      const updated: DeviceConfig = { ...d, type: deviceType };
      // idle_action="low" is TRV-only; the backend schema rejects it for ACs.
      // Reset when switching to AC so the next save does not fail.
      if (deviceType === "ac" && updated.idle_action === "low") {
        updated.idle_action = "off";
      }
      // coil_dry="on" is AC-only (no evaporator coil on a TRV); the backend
      // schema rejects it. Reset when switching to TRV so the next save does not fail.
      if (deviceType === "trv" && updated.coil_dry === "on") {
        updated.coil_dry = "inherit";
      }
      // Direct valve control is TRV-only; the backend schema rejects it for ACs.
      if (deviceType === "ac") {
        delete updated.valve_opening_entity;
        delete updated.valve_closing_entity;
        delete updated.valve_closing_mode;
        delete updated.valve_thermostat_off;
      }
      return updated;
    });
    this._fireDeviceChanged(newDevices);
  }

  private _onValveProtectionExcludeToggle(entityId: string, excluded: boolean) {
    this.dispatchEvent(
      new CustomEvent("valve-protection-exclude-toggle", {
        detail: { entityId, excluded },
        bubbles: true,
        composed: true,
      }),
    );
  }

  private _onIdleActionChange(entityId: string, idleAction: string): void {
    const newDevices = this.devices.map((d) => {
      if (d.entity_id !== entityId) return d;
      const updated = { ...d, idle_action: idleAction as "off" | "fan_only" | "setback" | "low" };
      if (idleAction === "fan_only" && !d.idle_fan_mode) {
        updated.idle_fan_mode = "low";
      }
      return updated;
    });
    this._fireDeviceChanged(newDevices);
  }

  /** Setback distance without an own value, as the backend picks it (device_utils.get_setback_offset). */
  private _autoSetbackOffset(device: DeviceConfig): number {
    const direct = device.setpoint_mode === "direct" && !hasDirectValve(device);
    return device.type === "trv" && direct && this.selectedTempSensor ? 0 : IDLE_SETBACK_OFFSET_C;
  }

  private _onSetbackOffsetChange(entityId: string, value: number | null): void {
    this._fireDeviceChanged(
      this.devices.map((d) => {
        if (d.entity_id !== entityId) return d;
        // Emptied: drop the key, so an older release still accepts the device on save
        const next: DeviceConfig = { ...d };
        delete next.setback_offset;
        if (value === null) return next;
        return {
          ...next,
          setback_offset: Math.max(
            SETBACK_OFFSET_MIN,
            Math.min(SETBACK_OFFSET_MAX, Math.round(value * 100) / 100),
          ),
        };
      }),
    );
  }

  private _onSetbackAutoOffChange(entityId: string, enabled: boolean): void {
    const newDevices = this.devices.map((d) => {
      if (d.entity_id !== entityId) return d;
      const updated = { ...d };
      if (enabled) updated.setback_auto_off = true;
      else delete updated.setback_auto_off;
      return updated;
    });
    this._fireDeviceChanged(newDevices);
  }

  private _onIdleFanModeChange(entityId: string, fanMode: string): void {
    const newDevices = this.devices.map((d) =>
      d.entity_id === entityId ? { ...d, idle_fan_mode: fanMode } : d,
    );
    this._fireDeviceChanged(newDevices);
  }

  private _onSetpointModeChange(entityId: string, mode: string): void {
    const newDevices = this.devices.map((d) =>
      d.entity_id === entityId ? { ...d, setpoint_mode: mode as "proportional" | "direct" } : d,
    );
    this._fireDeviceChanged(newDevices);
  }

  private _onSetpointOffsetChange(entityId: string, value: number): void {
    const celsius = Math.max(-10, Math.min(10, Math.round(value * 100) / 100));
    this._fireDeviceChanged(
      this.devices.map((d) => (d.entity_id === entityId ? { ...d, setpoint_offset: celsius } : d)),
    );
  }

  private _onMaxBoostChange(entityId: string, value: number | null): void {
    this._fireDeviceChanged(
      this.devices.map((d) => {
        if (d.entity_id !== entityId) return d;
        // Emptied: drop the key, so an older release still accepts the device on save
        const next: DeviceConfig = { ...d };
        delete next.max_boost;
        if (value === null) return next;
        return {
          ...next,
          max_boost: Math.max(
            MAX_BOOST_MIN,
            Math.min(MAX_BOOST_MAX, Math.round(value * 100) / 100),
          ),
        };
      }),
    );
  }

  /** Global fan mode as shown in the inherit option ("" means keep current). */
  private _globalFanModeLabel(lang: string, entityId: string): string {
    return this.coilDryFanModeGlobal === ""
      ? localize("devices.coil_dry_fan_mode_keep", lang)
      : this._fanModeLabel(entityId, this.coilDryFanModeGlobal);
  }

  private _onCoilDryChange(entityId: string, value: string) {
    this._fireDeviceChanged(
      this.devices.map((d) =>
        d.entity_id === entityId ? { ...d, coil_dry: value as "inherit" | "on" | "off" } : d,
      ),
    );
  }

  private _onCoilDryMinutesChange(entityId: string, minutes: number) {
    this._fireDeviceChanged(
      this.devices.map((d) => (d.entity_id === entityId ? { ...d, coil_dry_minutes: minutes } : d)),
    );
  }

  private _onCoilDryModeChange(entityId: string, value: string) {
    this._fireDeviceChanged(
      this.devices.map((d) =>
        d.entity_id === entityId ? { ...d, coil_dry_mode: value as "" | "fan_only" | "dry" } : d,
      ),
    );
  }

  private _onCoilDryFanModeChange(entityId: string, value: string) {
    this._fireDeviceChanged(
      this.devices.map((d) => (d.entity_id === entityId ? { ...d, coil_dry_fan_mode: value } : d)),
    );
  }

  /** Valve number entities of the TRV's own device (opening/closing degree live there). */
  private _deviceNumberEntities(entityId: string): string[] {
    const deviceId = this.hass.entities?.[entityId]?.device_id;
    if (!deviceId) return [];
    const numbers = Object.values(this.hass.entities)
      .filter((e) => e.device_id === deviceId && e.entity_id.startsWith("number."))
      .map((e) => e.entity_id);
    // Not every number of a TRV is a valve degree (calibration, external temperature input);
    // renamed or translated entity ids fall back to all numbers of the device
    const valve = numbers.filter((eid) =>
      /valve|opening|closing|heating_demand|ventil|vanne/.test(eid),
    );
    return valve.length ? valve : numbers;
  }

  /** Opening and closing degree of the device, recognised by name (Zigbee2MQTT: *_valve_opening_degree). */
  private _detectValvePair(numbers: string[]): [string, string] | null {
    for (const opening of numbers) {
      if (!opening.includes("opening")) continue;
      const closing = opening.replace(/opening/g, "closing");
      if (numbers.includes(closing)) return [opening, closing];
    }
    return null;
  }

  private _onValveToggle(entityId: string, pair: [string, string] | null): void {
    this._fireDeviceChanged(
      this.devices.map((d) => {
        if (d.entity_id !== entityId) return d;
        const updated = { ...d };
        delete updated.valve_opening_entity;
        delete updated.valve_closing_entity;
        delete updated.valve_closing_mode;
        delete updated.valve_thermostat_off;
        if (pair) [updated.valve_opening_entity, updated.valve_closing_entity] = pair;
        return updated;
      }),
    );
  }

  private _onValveOpeningChange(entityId: string, value: string, deviceNumbers: string[]): void {
    // The closing degree sits next to the opening degree (Zigbee2MQTT: *_valve_closing_degree)
    const sibling = value.replace(/opening/g, "closing");
    const closing = sibling !== value && deviceNumbers.includes(sibling) ? sibling : "";
    this._fireDeviceChanged(
      this.devices.map((d) => {
        if (d.entity_id !== entityId) return d;
        const updated = { ...d };
        if (!value) {
          delete updated.valve_opening_entity;
          delete updated.valve_closing_entity;
          delete updated.valve_closing_mode;
          delete updated.valve_thermostat_off;
          return updated;
        }
        updated.valve_opening_entity = value;
        if (updated.valve_closing_mode === "single") return updated;
        if (!updated.valve_closing_entity && closing) updated.valve_closing_entity = closing;
        return updated;
      }),
    );
  }

  private _onValveClosingChange(entityId: string, value: string): void {
    this._fireDeviceChanged(
      this.devices.map((d) => {
        if (d.entity_id !== entityId) return d;
        const updated = { ...d };
        if (value) updated.valve_closing_entity = value;
        else delete updated.valve_closing_entity;
        return updated;
      }),
    );
  }

  private _onValveThermostatOffChange(entityId: string, enabled: boolean): void {
    this._fireDeviceChanged(
      this.devices.map((d) => {
        if (d.entity_id !== entityId) return d;
        const updated = { ...d };
        // The default stays unstored, so devices of everyone else keep their saved form
        if (enabled) updated.valve_thermostat_off = true;
        else delete updated.valve_thermostat_off;
        return updated;
      }),
    );
  }

  private _onValveClosingModeChange(entityId: string, value: string): void {
    const current = this.devices.find((d) => d.entity_id === entityId)?.valve_closing_mode;
    if (value !== "closing_degree" && value !== "idle_opening" && value !== "single") return;
    if (value === (current ?? "closing_degree")) return;
    this._fireDeviceChanged(
      this.devices.map((d) => {
        if (d.entity_id !== entityId) return d;
        const updated = { ...d };
        // The default stays unstored, so devices of everyone else keep their saved form
        if (value === "closing_degree") delete updated.valve_closing_mode;
        else updated.valve_closing_mode = value;
        // A single valve position entity has no second value; only it offers "Thermostat stays off"
        if (value === "single") delete updated.valve_closing_entity;
        else delete updated.valve_thermostat_off;
        return updated;
      }),
    );
  }

  private _onHeatingSystemTypeChange(value: string) {
    this._showBoostHint = true;
    const newDevices = this.devices.map((d) =>
      d.type === "trv" ? { ...d, heating_system_type: value } : d,
    );
    this._fireDeviceChanged(newDevices);
  }

  private _onSingleDeviceHeatingSystemTypeChange(entityId: string, value: string) {
    this._showBoostHint = true;
    const newDevices = this.devices.map((d) =>
      d.entity_id === entityId && d.type === "trv" ? { ...d, heating_system_type: value } : d,
    );
    this._fireDeviceChanged(newDevices);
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

  private _fireSensorChanged(key: string, value: string | number | boolean | null) {
    this.dispatchEvent(
      new CustomEvent("sensor-changed", {
        detail: { key, value },
        bubbles: true,
        composed: true,
      }),
    );
  }

  private _addHumidityDevice(entityId: string, role: "humidifier" | "dehumidifier") {
    this._focusAdded = entityId;
    const key = role === "humidifier" ? "humidifier_entity" : "dehumidifier_entity";
    this._fireSensorChanged(key, entityId);
    if (role === "humidifier" && this.humidityMin == null) {
      this._fireSensorChanged(
        "humidity_min",
        Math.max(
          MIN_HUMIDITY_MIN,
          Math.min(DEFAULT_HUMIDITY_MIN, (this.humidityMax ?? 100) - HUMIDITY_LIMIT_GAP),
        ),
      );
    } else if (role === "dehumidifier" && this.humidityMax == null) {
      this._fireSensorChanged(
        "humidity_max",
        Math.min(
          MAX_HUMIDITY_MAX,
          Math.max(DEFAULT_HUMIDITY_MAX, (this.humidityMin ?? 0) + HUMIDITY_LIMIT_GAP),
        ),
      );
    }
    if (!this.humiditySensor) {
      const areaHumSensor = getEntitiesForArea(
        this.area.area_id,
        this.hass?.entities,
        this.hass?.devices,
      )
        .map((e) => e.entity_id)
        .find(
          (id) =>
            id.startsWith("sensor.") &&
            this.hass?.states?.[id]?.attributes?.device_class === "humidity",
        );
      if (areaHumSensor) {
        this._fireSensorChanged("humidity_sensor", areaHumSensor);
      }
    }
    this._selectedForEdit = entityId;
    this._confirmRemove = "";
    this._detailOpen = true;
  }

  private _removeHumidityDevice(role: "humidifier" | "dehumidifier") {
    this._confirmRemove = "";
    this._returnFocus = LIST_FOCUS;
    const key = role === "humidifier" ? "humidifier_entity" : "dehumidifier_entity";
    this._fireSensorChanged(key, "");
  }

  private _onHumidityDeviceRoleChange(
    entityId: string,
    oldRole: "humidifier" | "dehumidifier",
    newRole: "humidifier" | "dehumidifier",
  ) {
    if (oldRole === newRole) return;
    const oldKey = oldRole === "humidifier" ? "humidifier_entity" : "dehumidifier_entity";
    this._fireSensorChanged(oldKey, "");
    this._addHumidityDevice(entityId, newRole);
  }

  private _entityFilter = (entity: { entity_id: string }): boolean => {
    const id = entity.entity_id;
    const idAfterDot = id.substring(id.indexOf(".") + 1);
    if (idAfterDot.startsWith("roommind_")) return false;
    if (this._allInRoomIds().has(id)) return false;
    return (
      id.startsWith("climate.") ||
      id.startsWith("humidifier.") ||
      id.startsWith("switch.") ||
      id.startsWith("input_boolean.")
    );
  };

  private _onEntityPicked(e: CustomEvent) {
    const entityId = e.detail?.value as string;
    const picker = e.target as HTMLElement & { value: string };
    picker.value = "";
    if (!entityId) return;
    if (entityId.startsWith("climate.")) {
      this._addDevice(entityId);
    } else if (
      entityId.startsWith("humidifier.") ||
      entityId.startsWith("switch.") ||
      entityId.startsWith("input_boolean.")
    ) {
      const role = this._detectHumidityRole(entityId);
      this._addHumidityDevice(entityId, role);
    }
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-device-section": RsDeviceSection;
  }
}
