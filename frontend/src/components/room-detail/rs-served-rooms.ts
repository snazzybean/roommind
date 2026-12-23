import { LitElement, html, css, nothing, type PropertyValues } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import type {
  DeviceConfig,
  HassArea,
  HomeAssistant,
  RoomConfig,
  SharedDevice,
  SharedDeviceRoom,
} from "../../types";
import { localize } from "../../utils/localize";
import { formatPercent } from "../../utils/format";
import { formatTempLocale, tempUnit } from "../../utils/temperature";
import { openEntityInfo } from "../../utils/events";
import {
  controlsClimate,
  entitiesWithRole,
  otherRoomsOf,
  roomsToOffer,
  sharedRoomState,
} from "../../utils/shared-device";
import { roomNameOf } from "../../utils/schedule-usage";
import { formStyles } from "../../styles/form-styles";
import { inputStyles } from "../../styles/input-styles";
import { tokens } from "../../styles/tokens";
import "../shared/rs-icon-button";
import "../shared/rs-info-icon";
import "../shared/rs-list-row";
import "../shared/rs-number-field";

/** Mirrors DEFAULT_DAMPER_MIN_OPEN (const.py). */
const DAMPER_MIN_OPEN = 50;
/** Mirrors DEFAULT_COMFORT_TEMP (const.py), the target a new room starts with. */
const NEW_ROOM_TARGET = 21;
const DAMPER_DOMAINS = ["cover", "switch", "input_boolean"];

/**
 * Which rooms a climate device serves (#276): the rooms with what each one asks for right now,
 * switches to add or drop a room, and what only a device for several rooms has (fan between
 * runs, dampers).
 *
 * Fires `device-room-changed` `{ entityId, areaId, enabled }` for another room's switch and
 * `device-patch` with the changed keys of this room's device entry (undefined removes a key).
 */
@customElement("rs-served-rooms")
export class RsServedRooms extends LitElement {
  @property({ attribute: false }) public hass!: HomeAssistant;
  @property({ attribute: false }) public area!: HassArea;
  @property({ attribute: false }) public device!: DeviceConfig;
  @property({ attribute: false }) public rooms: Record<string, RoomConfig> = {};
  @property({ attribute: false }) public sharedDevices: SharedDevice[] = [];

  /** All rooms are listed, not only the ones the device serves. */
  @state() private _choosing = false;
  /** Rooms switched off here; they stay in the list, so the switch does not vanish under the finger. */
  @state() private _dropped = new Set<string>();

  static styles = [
    tokens,
    inputStyles,
    formStyles,
    css`
      :host {
        display: block;
      }

      .rows {
        display: flex;
        flex-direction: column;
      }
    `,
  ];

  protected willUpdate(changed: PropertyValues): void {
    if (changed.has("rooms")) this._taken = entitiesWithRole(this.rooms);
    const before = changed.get("device") as DeviceConfig | undefined;
    if (before && before.entity_id !== this.device.entity_id) {
      this._choosing = false;
      this._dropped = new Set();
    }
  }

  protected updated(changed: PropertyValues): void {
    // The pressed row is gone once the rooms are open: continue at the first switch
    if (changed.get("_choosing") !== false || !this._choosing) return;
    const row = this.renderRoot.querySelector<LitElement>("rs-list-row[switch]");
    void row?.updateComplete.then(() => row.focus());
  }

  render() {
    const l = this.hass.language;
    const eid = this.device.entity_id;
    const nameOf = roomNameOf(this.rooms, this.hass.areas);
    const own = this.area.area_id;
    const others = otherRoomsOf(eid, this.rooms, own, nameOf);
    const offered = roomsToOffer(eid, this.hass.areas, this.rooms, own, nameOf);
    const listed = this._choosing
      ? offered
      : offered.filter((id) => others.includes(id) || this._dropped.has(id));
    // Fan and dampers only work while several rooms have a say
    const shared = [own, ...others].filter((id) => controlsClimate(this.rooms[id])).length > 1;
    return html`<div class="group">
        <h4 class="group-title">
          ${localize("devices.served_rooms", l)}
          <rs-info-icon .text=${localize("devices.served_rooms_info", l)}></rs-info-icon>
        </h4>
        <div class="rows">
          ${listed.length ? this._renderRoom(this.area.area_id, true, true) : nothing}
          ${listed.map((id) => this._renderRoom(id, others.includes(id), false))}
          ${
            !this._choosing && offered.length > listed.length
              ? html`<rs-list-row
                  clickable
                  plain-icon
                  variant="primary"
                  icon="mdi:plus"
                  .heading=${localize("devices.served_rooms_add", l)}
                  @row-click=${() => {
                    this._choosing = true;
                  }}
                ></rs-list-row>`
              : nothing
          }
        </div>
        ${others.length ? html`<p class="note">${localize("devices.served_rooms_note", l)}</p>` : nothing}
        ${shared || this.device.circulate ? this._renderCirculate() : nothing}
      </div>
      ${shared || this.device.damper_entities?.length ? this._renderDampers(others) : nothing}`;
  }

  private _renderRoom(areaId: string, served: boolean, own: boolean) {
    const l = this.hass.language;
    const live = this.sharedDevices.find((d) => d.entity_id === this.device.entity_id);
    const vote = served ? live?.rooms.find((r) => r.area_id === areaId) : undefined;
    const leads = !!vote && live!.mode !== "idle" && live!.lead === areaId;
    const cooling = live?.mode === "cooling";
    const area = this.hass.areas?.[areaId];
    const name = roomNameOf(this.rooms, this.hass.areas)(areaId);
    const parts = [
      own ? localize("devices.served_rooms_own", l) : "",
      vote ? localize(sharedRoomState(live!, vote), l) : "",
      vote ? this._readings(vote) : "",
      served ? this._noSay(areaId) : this._startsNew(areaId),
      // A room without its own sensor is judged by the thermostat's reading, wherever it hangs
      served && !this.rooms[areaId]?.temperature_sensor
        ? localize("devices.served_rooms_no_sensor", l)
        : "",
    ]
      .filter(Boolean)
      .join(" · ");
    const secondary = parts.charAt(0).toLocaleUpperCase(l) + parts.slice(1);
    const icon = leads
      ? cooling
        ? "mdi:snowflake"
        : "mdi:fire"
      : area?.icon || "mdi:sofa-outline";
    const color = leads ? (cooling ? "var(--rs-cool)" : "var(--rs-heat)") : "";
    if (own) {
      return html`<rs-list-row
        wrap
        .icon=${icon}
        .iconColor=${color}
        .heading=${name}
        .secondary=${secondary}
      ></rs-list-row>`;
    }
    return html`<rs-list-row
      switch
      wrap
      .icon=${icon}
      .iconColor=${color}
      .heading=${name}
      .secondary=${secondary}
      .checked=${served}
      @toggle-changed=${(e: CustomEvent<boolean>) => this._onRoomToggle(areaId, e.detail)}
    ></rs-list-row>`;
  }

  /** Why a room that has the device is not counted for it. */
  private _noSay(areaId: string): string {
    const config = this.rooms[areaId];
    if (!config || controlsClimate(config)) return "";
    return localize(
      config.is_outdoor ? "devices.served_rooms_outdoor" : "devices.served_rooms_control_off",
      this.hass.language,
    );
  }

  /** An area RoomMind does not know yet would ask for heat around the clock. */
  private _startsNew(areaId: string): string {
    if (this.rooms[areaId]) return "";
    const temp = `${formatTempLocale(NEW_ROOM_TARGET, this.hass, 0, 1)}\u00a0${tempUnit(this.hass)}`;
    return localize("devices.served_rooms_new", this.hass.language, { temp });
  }

  private _onRoomToggle(areaId: string, enabled: boolean) {
    if (!enabled) this._dropped = new Set(this._dropped).add(areaId);
    this.dispatchEvent(
      new CustomEvent("device-room-changed", {
        detail: { entityId: this.device.entity_id, areaId, enabled },
        bubbles: true,
        composed: true,
      }),
    );
  }

  /** "19,4 °C, Ziel 21 °C, Klappe 50 %". */
  private _readings(vote: SharedDeviceRoom): string {
    const l = this.hass.language;
    const unit = tempUnit(this.hass);
    const fmt = (c: number) => formatTempLocale(c, this.hass, 0, 1);
    const { heat_target: heat, cool_target: cool } = vote;
    const target =
      heat != null && cool != null && heat !== cool
        ? `${fmt(heat)}–${fmt(cool)}`
        : heat != null
          ? fmt(heat)
          : cool != null
            ? fmt(cool)
            : "";
    return [
      vote.temp != null ? `${formatTempLocale(vote.temp, this.hass)}\u00a0${unit}` : "",
      target ? localize("devices.shared_target", l, { temp: `${target}\u00a0${unit}` }) : "",
      vote.opening != null
        ? localize("devices.shared_opening", l, {
            value: formatPercent(vote.opening * 100, this.hass),
          })
        : "",
    ]
      .filter(Boolean)
      .join(", ");
  }

  /** The fan can run without heating or cooling: as a mode, or as a setting next to it (Ecobee). */
  private _canCirculate(): boolean {
    const attrs = this.hass.states[this.device.entity_id]?.attributes ?? {};
    const modes = (attrs.hvac_modes ?? []) as string[];
    const fans = (attrs.fan_modes ?? []) as string[];
    return modes.includes("fan_only") || fans.some((f) => String(f).toLowerCase() === "on");
  }

  private _renderCirculate() {
    const l = this.hass.language;
    const on = this.device.circulate ?? false;
    if (!on && !this._canCirculate()) return nothing;
    const modes = (this.hass.states[this.device.entity_id]?.attributes?.hvac_modes ??
      []) as string[];
    // Nest takes the fan setting only while it is not off
    const mayRefuse =
      on && !modes.includes("fan_only") && (this.device.idle_action ?? "off") === "off";
    const running = this.sharedDevices.some(
      (d) => d.entity_id === this.device.entity_id && d.circulating,
    );
    return html`<rs-list-row
        switch
        wrap
        .heading=${localize("devices.circulate", l)}
        .secondary=${running ? localize("devices.circulating", l) : ""}
        .checked=${on}
        @toggle-changed=${(e: CustomEvent<boolean>) =>
          this._patch({ circulate: e.detail || undefined })}
      >
        <rs-info-icon slot="end" .text=${localize("devices.circulate_info", l)}></rs-info-icon>
      </rs-list-row>
      ${mayRefuse && !running ? html`<p class="note">${localize("devices.circulate_note", l)}</p>` : nothing}`;
  }

  private _renderDampers(others: string[]) {
    const l = this.hass.language;
    const dampers = this.device.damper_entities ?? [];
    const anyDamper =
      dampers.length > 0 ||
      others.some((id) =>
        this.rooms[id].devices?.some(
          (d) => d.entity_id === this.device.entity_id && d.damper_entities?.length,
        ),
      );
    return html`<div class="group">
      <h4 class="group-title">
        ${localize("devices.dampers", l)}
        <rs-info-icon .text=${localize("devices.dampers_info", l)}></rs-info-icon>
      </h4>
      ${dampers.length ? html`<div class="rows">${dampers.map((id) => this._renderDamper(id))}</div>` : nothing}
      <ha-entity-picker
        .hass=${this.hass}
        .includeDomains=${DAMPER_DOMAINS}
        .entityFilter=${this._damperFilter}
        .value=${""}
        .label=${localize("devices.dampers_add", l)}
        @value-changed=${this._onDamperPicked}
      ></ha-entity-picker>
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
              .value=${this.device.damper_min_open ?? null}
              .min=${0}
              .max=${100}
              @value-changed=${(e: CustomEvent<{ value: number | null }>) =>
                this._patch({ damper_min_open: e.detail.value ?? undefined })}
            ></rs-number-field>`
          : nothing
      }
    </div>`;
  }

  private _renderDamper(entityId: string) {
    const l = this.hass.language;
    const st = this.hass.states[entityId];
    const name = (st?.attributes?.friendly_name as string) || entityId;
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
        @click=${() => this._setDampers(this._dampers().filter((d) => d !== entityId))}
      ></rs-icon-button>
    </rs-list-row>`;
  }

  private _dampers(): string[] {
    return this.device.damper_entities ?? [];
  }

  private _taken = new Set<string>();

  private _damperFilter = (entity: { entity_id: string }): boolean => {
    const id = entity.entity_id;
    return (
      !id.substring(id.indexOf(".") + 1).startsWith("roommind_") &&
      !this._dampers().includes(id) &&
      !this._taken.has(id)
    );
  };

  private _onDamperPicked = (e: CustomEvent) => {
    e.stopPropagation();
    const id = e.detail?.value as string;
    (e.target as HTMLElement & { value: string }).value = "";
    if (id && !this._dampers().includes(id)) this._setDampers([...this._dampers(), id]);
  };

  private _setDampers(dampers: string[]) {
    this._patch({ damper_entities: dampers.length ? dampers : undefined });
  }

  private _patch(changes: Partial<DeviceConfig>) {
    this.dispatchEvent(new CustomEvent("device-patch", { detail: changes }));
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-served-rooms": RsServedRooms;
  }
}
