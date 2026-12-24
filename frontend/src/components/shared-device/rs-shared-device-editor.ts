import { LitElement, html, css, nothing, type PropertyValues } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import type {
  DeviceConfig,
  HomeAssistant,
  RoomConfig,
  SharedDevice,
  SharedDeviceRoom,
} from "../../types";
import { localize } from "../../utils/localize";
import { heatsRoom } from "../../utils/device-utils";
import { formatPercent } from "../../utils/format";
import { formatTempLocale, tempUnit } from "../../utils/temperature";
import { openEntityInfo } from "../../utils/events";
import {
  controlsClimate,
  entitiesWithRole,
  newRoomText,
  readingText,
  roomsToOffer,
  sensorForRoom,
  sharedDeviceIcon,
  sharedDeviceStatus,
  sharedRoomState,
} from "../../utils/shared-device";
import { roomNameOf } from "../../utils/schedule-usage";
import { formStyles } from "../../styles/form-styles";
import { inputStyles } from "../../styles/input-styles";
import { tokens } from "../../styles/tokens";
import type { CoilDryGlobal } from "../rs-device-settings";
import "../rs-device-settings";
import "../shared/rs-confirm-dialog";
import "../shared/rs-edit-dialog";
import "../shared/rs-icon-button";
import "../shared/rs-info-icon";
import "../shared/rs-list-row";
import "../shared/rs-number-field";

/** Mirrors DEFAULT_DAMPER_MIN_OPEN (const.py). */
const DAMPER_MIN_OPEN = 50;
const DAMPER_DOMAINS = ["cover", "switch", "input_boolean"];

/**
 * The one place for a climate device several rooms share (#276): what it does right now and for
 * whom, the rooms with their dampers, the fan between runs and the device's own settings.
 *
 * Only shows and asks, `rs-shared-devices` saves. Fires (not composed) `device-patch`
 * `{ areaId, changes }` (undefined removes a key), `valve-protection-exclude` `{ excluded }`,
 * `rooms-add` / `rooms-remove` `{ areaIds }`, `control-on` `{ areaId }`, `open-room`
 * `{ areaId }` and `closed`.
 */
@customElement("rs-shared-device-editor")
export class RsSharedDeviceEditor extends LitElement {
  @property({ attribute: false }) public hass!: HomeAssistant;
  @property({ type: String }) public entityId = "";
  /** Area ids of the rooms that have the device, by name. */
  @property({ attribute: false }) public served: string[] = [];
  @property({ attribute: false }) public rooms: Record<string, RoomConfig> = {};
  @property({ attribute: false }) public sharedDevices: SharedDevice[] = [];
  @property({ type: Boolean }) public climateControlActive = true;
  @property({ type: Boolean }) public valveProtectionEnabled = false;
  @property({ attribute: false }) public coilDry!: CoilDryGlobal;
  /** Room opened at first (the one the editor was opened from). */
  @property({ type: String }) public focusRoom = "";
  @property({ type: String }) public error = "";

  @state() private _openRoom = "";
  @state() private _adding = false;
  @state() private _settingsOpen = false;
  @state() private _confirmRemove = false;

  private _taken = new Set<string>();
  /** The pressed row is about to go: this room's row takes the focus. */
  private _refocus = "";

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

      .status {
        margin: 0 0 var(--rs-space-5);
        font-size: var(--rs-font-md);
        line-height: 1.5;
      }

      .rows {
        display: flex;
        flex-direction: column;
      }

      .room-open {
        display: flex;
        flex-direction: column;
        gap: var(--rs-space-3);
        margin: 0 calc(-1 * var(--rs-form-inline)) var(--rs-space-2);
        padding: var(--rs-space-2) var(--rs-form-inline) var(--rs-space-2)
          calc(var(--rs-form-inline) + var(--rs-space-5));
      }

      .group .room-open rs-list-row {
        margin-inline: calc(-1 * var(--rs-space-3));
        --rs-list-row-padding: var(--rs-space-3);
      }

      .sub-title {
        display: flex;
        align-items: center;
        gap: var(--rs-space-1);
        margin: var(--rs-space-2) 0 0;
        font-size: var(--rs-font-md);
        font-weight: 500;
      }

      rs-device-settings {
        display: block;
        margin-top: var(--rs-space-3);
      }
    `,
  ];

  protected willUpdate(changed: PropertyValues): void {
    if (changed.has("rooms")) this._taken = entitiesWithRole(this.rooms);
    if (changed.has("entityId")) {
      this._openRoom = this.focusRoom;
      this._adding = this._settingsOpen = this._confirmRemove = false;
    }
  }

  protected updated(changed: PropertyValues): void {
    if (this._refocus && changed.has("rooms")) {
      const row = this.renderRoot.querySelector<LitElement>(
        `rs-list-row[data-room="${CSS.escape(this._refocus)}"]`,
      );
      if (row) {
        this._refocus = "";
        void row.updateComplete.then(() => row.focus());
      }
    }
    // The pressed row is gone once the rooms are listed: continue at the first of them
    if (changed.get("_adding") !== false || !this._adding) return;
    const row = this.renderRoot.querySelector<LitElement>("rs-list-row[data-offer]");
    void row?.updateComplete.then(() => row.focus());
  }

  render() {
    const device = this._entry(this.served[0]);
    if (!device) return nothing;
    const l = this.hass.language;
    const air = device.type === "ac";
    const offered = roomsToOffer(this.entityId, this.hass.areas, this.rooms, this._nameOf());
    return html`<rs-edit-dialog
        open
        .icon=${sharedDeviceIcon(device, this.hass)}
        .heading=${this._name(this.entityId)}
        .error=${this.error}
        @rs-dialog-closed=${this._onClosed}
      >
        <div class="body">
          <p class="status" role="status">${this._status()}</p>
          <section class="group">
            <h4 class="group-title">
              ${localize(
                this.served.length === 1 ? "shared.serves_one" : "shared.serves_rooms",
                l,
                {
                  count: this.served.length,
                },
              )}
              <rs-info-icon .text=${localize("shared.serves_info", l)}></rs-info-icon>
            </h4>
            <div class="rows">
              ${this.served.map((id) => this._renderRoom(id, air))}
              ${offered.length ? this._renderOffered(offered) : nothing}
            </div>
          </section>
          ${air || device.circulate || this._anyDamper() ? this._renderAir(device) : nothing}
          ${this._renderSettings(device)}
          <section class="group">
            <rs-list-row
              clickable
              variant="danger"
              icon="mdi:minus-circle-outline"
              .heading=${localize("shared.remove_all", l)}
              @row-click=${() => (this._confirmRemove = true)}
            ></rs-list-row>
          </section>
        </div>
      </rs-edit-dialog>
      <rs-confirm-dialog
        .open=${this._confirmRemove}
        icon="mdi:minus-circle-outline"
        .heading=${localize("shared.remove_all_title", l, { device: this._name(this.entityId) })}
        .message=${localize("shared.remove_all_confirm", l, { count: this.served.length })}
        .confirmLabel=${localize("detail.devices.remove_action", l)}
        @cancel=${() => (this._confirmRemove = false)}
        @confirm=${() => {
          this._confirmRemove = false;
          this._fire("rooms-remove", { areaIds: this.served });
        }}
      ></rs-confirm-dialog>`;
  }

  // ---- What it does ----

  private _live(): SharedDevice | undefined {
    return this.sharedDevices.find((d) => d.entity_id === this.entityId);
  }

  private _status(): string {
    const l = this.hass.language;
    const st = this.hass.states[this.entityId];
    if (!st || st.state === "unavailable")
      return localize("shared.status_unavailable", l, { entity: this.entityId });
    if (!this.climateControlActive) return localize("card.control_off_global", l);
    const { key, room } = sharedDeviceStatus(
      this._live(),
      this.served.filter((id) => controlsClimate(this.rooms[id])).length,
    );
    return localize(key, l, room ? { room: this._nameOf()(room) } : undefined);
  }

  // ---- Rooms ----

  private _renderRoom(areaId: string, air: boolean) {
    const l = this.hass.language;
    const live = this._live();
    const vote = live?.rooms.find((r) => r.area_id === areaId);
    const leads = !!vote && live!.mode !== "idle" && live!.lead === areaId;
    const cooling = live?.mode === "cooling";
    const config = this.rooms[areaId];
    const text = [
      this._noSay(config) || (vote ? localize(sharedRoomState(live!, vote), l) : ""),
      vote ? this._target(vote) : "",
      vote?.opening != null
        ? localize("devices.shared_opening", l, {
            value: formatPercent(vote.opening * 100, this.hass),
          })
        : "",
      // Judged by the thermostat's reading, wherever that hangs
      config?.temperature_sensor ? "" : localize("devices.served_rooms_no_sensor", l),
    ]
      .filter(Boolean)
      .join(" · ");
    const temp = vote?.temp ?? config?.live?.current_temp ?? null;
    const open = this._openRoom === areaId;
    return html`<rs-list-row
        clickable
        wrap
        data-room=${areaId}
        .icon=${
          leads
            ? cooling
              ? "mdi:snowflake"
              : "mdi:fire"
            : this.hass.areas?.[areaId]?.icon || "mdi:sofa-outline"
        }
        .iconColor=${leads ? (cooling ? "var(--rs-cool)" : "var(--rs-heat)") : ""}
        .heading=${this._nameOf()(areaId)}
        .secondary=${text.charAt(0).toLocaleUpperCase(l) + text.slice(1)}
        .value=${temp != null ? this._temp(temp) : ""}
        .expanded=${open}
        @row-click=${() => (this._openRoom = open ? "" : areaId)}
      ></rs-list-row>
      ${open ? this._renderRoomOpen(areaId, air) : nothing}`;
  }

  private _renderRoomOpen(areaId: string, air: boolean) {
    const l = this.hass.language;
    const config = this.rooms[areaId];
    const entry = this._entry(areaId);
    return html`<div class="room-open">
      ${
        config?.climate_control_enabled === false && !config.is_outdoor
          ? html`<rs-list-row
              clickable
              plain-icon
              variant="primary"
              icon="mdi:power"
              .heading=${localize("shared.control_on", l)}
              @row-click=${() => {
                this._refocus = areaId;
                this._fire("control-on", { areaId });
              }}
            ></rs-list-row>`
          : nothing
      }
      ${air || entry?.damper_entities?.length ? this._renderDampers(areaId) : nothing}
      <div class="rows">
        ${
          // The room this was opened from is right behind it
          areaId === this.focusRoom
            ? nothing
            : html`<rs-list-row
                clickable
                chevron
                plain-icon
                icon="mdi:arrow-right-circle-outline"
                .heading=${localize("detail.open_room", l)}
                @row-click=${() => this._fire("open-room", { areaId })}
              ></rs-list-row>`
        }
        <rs-list-row
          clickable
          plain-icon
          variant="danger"
          icon="mdi:minus-circle-outline"
          .heading=${localize("shared.remove_room", l)}
          @row-click=${() => {
            const at = this.served.indexOf(areaId);
            this._refocus = this.served[at + 1] ?? this.served[at - 1] ?? "";
            this._openRoom = "";
            this._fire("rooms-remove", { areaIds: [areaId] });
          }}
        ></rs-list-row>
      </div>
    </div>`;
  }

  private _renderOffered(offered: string[]) {
    const l = this.hass.language;
    if (!this._adding)
      return html`<rs-list-row
        clickable
        plain-icon
        variant="primary"
        icon="mdi:plus"
        .heading=${localize("shared.add_room", l)}
        @row-click=${() => (this._adding = true)}
      ></rs-list-row>`;
    return html`<h5 class="sub-title">${localize("shared.more_rooms", l)}</h5>
      ${offered.map((id) => {
        const sensor = sensorForRoom(id, this.rooms, this.hass);
        return html`<rs-list-row
          clickable
          data-offer
          .icon=${this.hass.areas[id]?.icon || "mdi:sofa-outline"}
          .heading=${this._nameOf()(id)}
          wrap
          .secondary=${[
            sensor ? readingText(sensor, this.hass) : localize("shared.no_sensor", l),
            this.rooms[id] ? "" : newRoomText(this.hass),
          ]
            .filter(Boolean)
            .join(" · ")}
          .value=${localize("shared.add", l)}
          @row-click=${() => {
            this._refocus = id;
            this._fire("rooms-add", { areaIds: [id] });
          }}
        ></rs-list-row>`;
      })}`;
  }

  /** Why a room that has the device is not counted for it. */
  private _noSay(config: RoomConfig | undefined): string {
    if (!config || controlsClimate(config)) return "";
    return localize(
      config.is_outdoor ? "devices.served_rooms_outdoor" : "devices.served_rooms_control_off",
      this.hass.language,
    );
  }

  private _temp(c: number, digits?: number): string {
    const text =
      digits === undefined
        ? formatTempLocale(c, this.hass)
        : formatTempLocale(c, this.hass, digits, 1);
    return `${text}\u00a0${tempUnit(this.hass)}`;
  }

  private _target({ heat_target: heat, cool_target: cool }: SharedDeviceRoom): string {
    const fmt = (c: number) => formatTempLocale(c, this.hass, 0, 1);
    const value =
      heat != null && cool != null && heat !== cool
        ? `${fmt(heat)}\u2060–\u2060${fmt(cool)}\u00a0${tempUnit(this.hass)}`
        : (heat ?? cool) != null
          ? this._temp((heat ?? cool)!, 0)
          : "";
    return value ? localize("devices.shared_target", this.hass.language, { temp: value }) : "";
  }

  // ---- Dampers and fan: only where the device moves air ----

  private _renderDampers(areaId: string) {
    const l = this.hass.language;
    const dampers = this._entry(areaId)?.damper_entities ?? [];
    const set = (next: string[]) =>
      this._fire("device-patch", {
        areaId,
        changes: { damper_entities: next.length ? next : undefined },
      });
    return html`<h5 class="sub-title">
        ${localize("devices.dampers", l)}
        <rs-info-icon .text=${localize("devices.dampers_info", l)}></rs-info-icon>
      </h5>
      ${
        dampers.length
          ? html`<div class="rows">
              ${dampers.map((id) =>
                this._renderDamper(id, () => set(dampers.filter((d) => d !== id))),
              )}
            </div>`
          : nothing
      }
      <ha-entity-picker
        .hass=${this.hass}
        .includeDomains=${DAMPER_DOMAINS}
        .entityFilter=${this._damperFilter}
        .value=${""}
        .label=${localize("devices.dampers_add", l)}
        @value-changed=${(e: CustomEvent) => {
          e.stopPropagation();
          const id = e.detail?.value as string;
          (e.target as HTMLElement & { value: string }).value = "";
          if (id && !dampers.includes(id)) set([...dampers, id]);
        }}
      ></ha-entity-picker>`;
  }

  private _renderDamper(entityId: string, remove: () => void) {
    const l = this.hass.language;
    const st = this.hass.states[entityId];
    const name = this._name(entityId);
    return html`<rs-list-row
      single-line
      icon="mdi:valve"
      icon-label=${localize("detail.more_info", l)}
      .heading=${name}
      .secondary=${entityId}
      .value=${
        !st || st.state === "unavailable"
          ? localize("detail.devices.unavailable", l)
          : (this.hass.formatEntityState?.(st) ?? st.state)
      }
      @icon-click=${() => openEntityInfo(this, entityId)}
    >
      <rs-icon-button
        slot="end"
        size="sm"
        icon="mdi:close"
        .label=${localize("common.remove_named", l, { name })}
        @click=${remove}
      ></rs-icon-button>
    </rs-list-row>`;
  }

  /** A damper belongs to one room and has no other job. */
  private _damperFilter = (entity: { entity_id: string }): boolean => {
    const id = entity.entity_id;
    return (
      !id.substring(id.indexOf(".") + 1).startsWith("roommind_") &&
      !this._taken.has(id) &&
      !this.served.some((room) => this._entry(room)?.damper_entities?.includes(id))
    );
  };

  private _anyDamper(): boolean {
    return this.served.some((id) => this._entry(id)?.damper_entities?.length);
  }

  private _renderAir(device: DeviceConfig) {
    const l = this.hass.language;
    const on = device.circulate ?? false;
    const circulate = on || this._canCirculate();
    const anyDamper = this._anyDamper();
    if (!circulate && !anyDamper) return nothing;
    const modes = this._attribute("hvac_modes");
    const running = !!this._live()?.circulating;
    // Nest takes the fan setting only while it is not off
    const mayRefuse =
      on && !running && !modes.includes("fan_only") && (device.idle_action ?? "off") === "off";
    return html`<section class="group">
      <h4 class="group-title">${localize("shared.air", l)}</h4>
      ${
        circulate
          ? html`<rs-list-row
              switch
              wrap
              .heading=${localize("devices.circulate", l)}
              .secondary=${running ? localize("devices.circulating", l) : ""}
              .checked=${on}
              @toggle-changed=${(e: CustomEvent<boolean>) =>
                this._patch({ circulate: e.detail || undefined })}
            >
              <rs-info-icon
                slot="end"
                .text=${localize("devices.circulate_info", l)}
              ></rs-info-icon>
            </rs-list-row>`
          : nothing
      }
      ${mayRefuse ? html`<p class="note">${localize("devices.circulate_note", l)}</p>` : nothing}
      ${
        anyDamper
          ? html`<rs-number-field
              .hass=${this.hass}
              allow-empty
              suffix="%"
              .label=${localize("devices.damper_min_open", l)}
              .info=${localize("devices.damper_min_open_info", l, {
                value: formatPercent(DAMPER_MIN_OPEN, this.hass),
              })}
              .value=${device.damper_min_open ?? null}
              .min=${0}
              .max=${100}
              @value-changed=${(e: CustomEvent<{ value: number | null }>) =>
                this._patch({ damper_min_open: e.detail.value ?? undefined })}
            ></rs-number-field>`
          : nothing
      }
    </section>`;
  }

  private _attribute(key: string): string[] {
    return (this.hass.states[this.entityId]?.attributes?.[key] ?? []) as string[];
  }

  /** The fan can run without heating or cooling: as a mode, or as a setting next to it (Ecobee). */
  private _canCirculate(): boolean {
    return (
      this._attribute("hvac_modes").includes("fan_only") ||
      this._attribute("fan_modes").some((f) => String(f).toLowerCase() === "on")
    );
  }

  // ---- The device itself ----

  private _renderSettings(device: DeviceConfig) {
    const l = this.hass.language;
    const served = this.served.map((id) => this.rooms[id]);
    return html`<section class="group">
      <rs-list-row
        clickable
        wrap
        icon="mdi:tune-variant"
        .heading=${localize("shared.settings", l)}
        .secondary=${localize("shared.settings_hint", l)}
        .expanded=${this._settingsOpen}
        @row-click=${() => (this._settingsOpen = !this._settingsOpen)}
      ></rs-list-row>
      ${
        this._settingsOpen
          ? html`<rs-device-settings
              shared
              .hass=${this.hass}
              .device=${device}
              .hasSensor=${served.some((r) => r?.temperature_sensor)}
              .otherHeater=${served.some((r) =>
                r?.devices?.some((d) => d.entity_id !== this.entityId && heatsRoom(d, this.hass)),
              )}
              .valveProtectionEnabled=${this.valveProtectionEnabled}
              .valveProtectionExcluded=${served.some((r) =>
                r?.valve_protection_exclude?.includes(this.entityId),
              )}
              .coilDry=${this.coilDry}
              @device-patch=${(e: CustomEvent<Partial<DeviceConfig>>) => {
                e.stopPropagation();
                this._patch(e.detail);
              }}
              @valve-protection-exclude=${(e: CustomEvent<{ excluded: boolean }>) => {
                e.stopPropagation();
                this._fire("valve-protection-exclude", e.detail);
              }}
            ></rs-device-settings>`
          : nothing
      }
    </section>`;
  }

  private _patch(changes: Partial<DeviceConfig>) {
    this._fire("device-patch", { areaId: this.served[0], changes });
  }

  private _onClosed(e: Event) {
    e.stopPropagation();
    this._fire("closed");
  }

  private _fire(name: string, detail?: unknown) {
    this.dispatchEvent(new CustomEvent(name, { detail }));
  }

  private _entry(areaId: string): DeviceConfig | undefined {
    return this.rooms[areaId]?.devices?.find((d) => d.entity_id === this.entityId);
  }

  private _name(entityId: string): string {
    return (this.hass.states[entityId]?.attributes?.friendly_name as string) || entityId;
  }

  private _nameOf() {
    return roomNameOf(this.rooms, this.hass.areas);
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-shared-device-editor": RsSharedDeviceEditor;
  }
}
