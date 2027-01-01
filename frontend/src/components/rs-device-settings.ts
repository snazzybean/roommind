import { LitElement, html, nothing } from "lit";
import { customElement, property } from "lit/decorators.js";
import type { DeviceConfig, DeviceType, HomeAssistant } from "../types";
import { localize } from "../utils/localize";
import { getSelectValue } from "../utils/events";
import { tempUnit, toDisplayDelta } from "../utils/temperature";
import { canHeat, fanModeLabel, hasDirectValve } from "../utils/device-utils";
import { formatMinutes, formatNumber } from "../utils/format";
import {
  HEAT_MEDIUMS,
  heatMediumOf,
  withHeatMedium,
  type HeatMedium,
} from "../utils/shared-device";
import { tokens } from "../styles/tokens";
import { inputStyles } from "../styles/input-styles";
import { formStyles } from "../styles/form-styles";
import type { RsSegmentOption } from "./shared/rs-segmented";
import "./shared/rs-field";
import "./shared/rs-info-icon";
import "./shared/rs-list-row";
import "./shared/rs-number-field";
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

const NO_VALVE: Partial<DeviceConfig> = {
  valve_opening_entity: undefined,
  valve_closing_entity: undefined,
  valve_closing_mode: undefined,
  valve_thermostat_off: undefined,
};

/** A new device type drops what only the other one takes; the backend would refuse the device. */
function typePatch(type: DeviceType, device: DeviceConfig): Partial<DeviceConfig> {
  if (type === "ac")
    return {
      type,
      ...NO_VALVE,
      ...(device.idle_action === "low" ? { idle_action: "off" as const } : {}),
    };
  return {
    type,
    cool_only: undefined,
    ...(device.coil_dry === "on" ? { coil_dry: "inherit" as const } : {}),
  };
}

/** Rounded into the backend's range, undefined (= no own value) when emptied. */
const clamped = (value: number | null, min: number, max: number): number | undefined =>
  value === null ? undefined : Math.max(min, Math.min(max, Math.round(value * 100) / 100));

/**
 * Entity pairs recognised by name: the part of the opening entity, the part its sibling has instead,
 * and what the sibling then is. Zigbee2MQTT: *_valve_opening_degree and *_valve_closing_degree
 * (SONOFF TRVZB), *_heating_valve_position and *_idle_valve_position (SONOFF TRV-ZBT).
 */
const VALVE_PAIRS = [
  { opening: "opening", second: "closing", mode: undefined },
  { opening: "heating_valve", second: "idle_valve", mode: "idle_opening" as const },
];

interface ValvePair {
  opening: string;
  second: string;
  mode: "idle_opening" | undefined;
}

function detectValvePair(numbers: string[]): ValvePair | null {
  for (const names of VALVE_PAIRS) {
    for (const opening of numbers) {
      if (!opening.includes(names.opening)) continue;
      const second = opening.replaceAll(names.opening, names.second);
      if (numbers.includes(second)) return { opening, second, mode: names.mode };
    }
  }
  return null;
}

type IdleAction = NonNullable<DeviceConfig["idle_action"]>;

/** The global coil drying settings, for the "as in the settings" options. */
export interface CoilDryGlobal {
  enabled: boolean;
  minutes: number;
  mode: string;
  fanMode: string;
}

/**
 * Everything that describes one climate device itself: what it is, how it gets its setpoint, what
 * it does between runs, direct valve control, coil drying. Used in the room's devices dialog and,
 * for a device of several rooms (`shared`), in its own editor.
 *
 * Fires `device-patch` with the changed keys (undefined removes a key) and
 * `valve-protection-exclude` `{ excluded }`.
 */
@customElement("rs-device-settings")
export class RsDeviceSettings extends LitElement {
  @property({ attribute: false }) public hass!: HomeAssistant;
  @property({ attribute: false }) public device!: DeviceConfig;
  /** A room of the device has its own temperature sensor (Full Control). */
  @property({ type: Boolean }) public hasSensor = false;
  /** Something else heats the device's room as well, so it may be kept to cooling. */
  @property({ type: Boolean }) public otherHeater = false;
  /** The device serves several rooms: asked by what it heats with, that sets the type too. */
  @property({ type: Boolean }) public shared = false;
  @property({ type: Boolean }) public valveProtectionEnabled = false;
  @property({ type: Boolean }) public valveProtectionExcluded = false;
  @property({ attribute: false }) public coilDry: CoilDryGlobal = {
    enabled: false,
    minutes: 20,
    mode: "fan_only",
    fanMode: "low",
  };

  static styles = [tokens, inputStyles, formStyles];

  render() {
    const { device } = this;
    const isTrv = device.type === "trv";
    const hasValve = hasDirectValve(device);
    return html`
      ${this.shared ? this._renderMedium() : this._renderType()}
      ${this.hasSensor && !hasValve ? this._renderControlGroup() : nothing}
      ${hasValve && device.valve_thermostat_off ? nothing : this._renderIdleGroup()}
      ${isTrv && (this._showValveFields() || this.valveProtectionEnabled) ? this._renderValveGroup() : nothing}
      ${isTrv ? nothing : this._renderCoilDryGroup()}
    `;
  }

  private _renderType() {
    const l = this.hass.language;
    return html`<div class="group">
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
        this.device.type,
        (v) => this._patch(typePatch(v as DeviceType, this.device)),
      )}
      ${this.hasSensor ? nothing : html`<p class="note">${localize("devices.managed_note", l)}</p>`}
      ${this._renderCoolOnly()}
    </div>`;
  }

  /** Warm air, radiators or floor: what the device's type and heat storage follow from. */
  private _renderMedium() {
    const l = this.hass.language;
    const label = localize("shared.medium", l);
    return html`<div class="group">
      <h4 class="group-title">
        ${label}
        <rs-info-icon .text=${localize("shared.medium_info", l)}></rs-info-icon>
      </h4>
      ${this._choice(
        label,
        HEAT_MEDIUMS.map((value) => ({ value, label: localize(`shared.medium_${value}`, l) })),
        heatMediumOf(this.device),
        (v) => {
          const next = withHeatMedium(this.device, v as HeatMedium);
          this._patch({
            ...typePatch(next.type, this.device),
            heating_system_type: next.heating_system_type,
          });
        },
      )}
      ${this._renderCoolOnly()}
    </div>`;
  }

  private _renderCoolOnly() {
    const { device } = this;
    if (device.type !== "ac") return nothing;
    const offered = this.otherHeater && canHeat(device.entity_id, this.hass);
    if (!device.cool_only && !offered) return nothing;
    const l = this.hass.language;
    return html`<rs-list-row
      switch
      wrap
      .heading=${localize("devices.cool_only", l)}
      .checked=${device.cool_only ?? false}
      @toggle-changed=${(e: CustomEvent<boolean>) =>
        this._patch({ cool_only: e.detail || undefined })}
    >
      <rs-info-icon slot="end" .text=${localize("devices.cool_only_info", l)}></rs-info-icon>
    </rs-list-row>`;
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

  private _renderControlGroup() {
    const l = this.hass.language;
    const device = this.device;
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
        (v) => this._onSetpointModeChange(v),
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
                this._onSetpointOffsetChange(e.detail.value)}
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
                  this._onMaxBoostChange(e.detail.value)}
              ></rs-number-field>`
            : nothing
      }
    </div>`;
  }

  private _renderIdleGroup() {
    const l = this.hass.language;
    const device = this.device;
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
        (v) => this._onIdleActionChange(v),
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
                  this._onIdleFanModeChange(v === "__keep__" ? "" : v);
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
                delta: `${formatNumber(toDisplayDelta(this._autoSetbackOffset(), this.hass), this.hass)}\u00a0${tempUnit(this.hass)}`,
              })}
              .value=${device.setback_offset ?? null}
              .min=${SETBACK_OFFSET_MIN}
              .max=${SETBACK_OFFSET_MAX}
              @value-changed=${(e: CustomEvent<{ value: number | null }>) =>
                this._onSetbackOffsetChange(e.detail.value)}
            ></rs-number-field>`
          : nothing
      }
      ${
        !isTrv && idle === "setback" && this.hasSensor
          ? html`<rs-list-row
              switch
              wrap
              .heading=${localize("devices.setback_auto_off", l)}
              .checked=${device.setback_auto_off ?? false}
              @toggle-changed=${(e: CustomEvent<boolean>) => this._onSetbackAutoOffChange(e.detail)}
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
  private _showValveFields(): boolean {
    const device = this.device;
    if (device.type !== "trv" || !this.hasSensor) return false;
    return hasDirectValve(device) || this._deviceNumberEntities(device.entity_id).length > 0;
  }

  private _renderValveGroup() {
    const l = this.hass.language;
    const device = this.device;
    const id = device.entity_id;
    const numbers = this._deviceNumberEntities(id);
    const hasValve = hasDirectValve(device);
    // A recognised pair needs no entity picking: one switch, the pickers stay for anything else
    const pair = detectValvePair(numbers);
    const idleOpening = device.valve_closing_mode === "idle_opening";
    // The TRV has one valve position entity and no second value (Bosch BTH-RA pi_heating_demand)
    const single = device.valve_closing_mode === "single";
    const asToggle =
      !!pair &&
      !single &&
      (pair.mode === "idle_opening" || !idleOpening) &&
      (!device.valve_opening_entity ||
        (device.valve_opening_entity === pair.opening &&
          device.valve_closing_entity === pair.second &&
          device.valve_closing_mode === pair.mode));
    const show = this._showValveFields();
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
                this._onValveToggle(e.detail ? pair : null)}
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
                  (v) => this._onValveOpeningChange(v, numbers),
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
                        (v) => this._onValveClosingChange(v),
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
                  (v) => this._onValveClosingModeChange(v),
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
                this._onValveThermostatOffChange(e.detail)}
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
              .checked=${this.valveProtectionExcluded}
              @toggle-changed=${(e: CustomEvent<boolean>) =>
                this._onValveProtectionExcludeToggle(e.detail)}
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

  private _renderCoilDryGroup() {
    const l = this.hass.language;
    const device = this.device;
    const id = device.entity_id;
    const choice = device.coil_dry ?? "inherit";
    const fanModes = (this.hass.states[id]?.attributes?.fan_modes ?? []) as string[];
    const modeLabel = (m: string) =>
      localize(m === "dry" ? "devices.coil_dry_mode_dry" : "devices.coil_dry_mode_fan_only", l);
    const modeInherit = localize("devices.coil_dry_mode_inherit", l, {
      value: modeLabel(this.coilDry.mode),
    });
    const fanInherit = localize("devices.coil_dry_fan_mode_inherit", l, {
      value: this._globalFanModeLabel(l, id),
    });
    const ownMinutes = (device.coil_dry_minutes ?? 0) > 0;
    // Nothing runs for this device: its details would only be noise
    const runs = choice === "on" || (choice === "inherit" && this.coilDry.enabled);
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
              this.coilDry.enabled ? "devices.coil_dry_inherit_on" : "devices.coil_dry_inherit_off",
              l,
            ),
          },
          { value: "on", label: localize("devices.coil_dry_on", l) },
          { value: "off", label: localize("devices.coil_dry_off", l) },
        ],
        choice,
        (v) => this._onCoilDryChange(v),
      )}
      ${
        choice === "inherit" && !this.coilDry.enabled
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
                        value: formatMinutes(this.coilDry.minutes, l),
                      }),
                    },
                    { value: "own", label: localize("devices.coil_dry_minutes_own", l) },
                  ],
                  ownMinutes ? "own" : INHERIT,
                  (v) => this._onCoilDryMinutesChange(v === "own" ? this.coilDry.minutes : 0),
                )}
              </rs-field>
              ${
                ownMinutes
                  ? html`<rs-number-field
                      .label=${localize("devices.coil_dry_minutes_own", l)}
                      suffix="min"
                      .min=${1}
                      .max=${60}
                      .value=${device.coil_dry_minutes ?? this.coilDry.minutes}
                      @value-changed=${(e: CustomEvent<{ value: number }>) =>
                        this._onCoilDryMinutesChange(e.detail.value)}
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
                  (v) => this._onCoilDryModeChange(fromInherit(v)),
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
                    this._onCoilDryFanModeChange(fromInherit(getSelectValue(e)))}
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

  // ---- Changes ----

  private _patch(changes: Partial<DeviceConfig>) {
    this.dispatchEvent(new CustomEvent("device-patch", { detail: changes }));
  }

  private _onValveProtectionExcludeToggle(excluded: boolean) {
    this.dispatchEvent(new CustomEvent("valve-protection-exclude", { detail: { excluded } }));
  }

  private _onIdleActionChange(value: string): void {
    this._patch({
      idle_action: value as IdleAction,
      ...(value === "fan_only" && !this.device.idle_fan_mode ? { idle_fan_mode: "low" } : {}),
    });
  }

  /** Setback distance without an own value, as the backend picks it (device_utils.get_setback_offset). */
  private _autoSetbackOffset(): number {
    const { device } = this;
    const direct = device.setpoint_mode === "direct" && !hasDirectValve(device);
    return device.type === "trv" && direct && this.hasSensor ? 0 : IDLE_SETBACK_OFFSET_C;
  }

  /** Emptied: the key goes, so an older release still accepts the device on save. */
  private _onSetbackOffsetChange(value: number | null): void {
    this._patch({ setback_offset: clamped(value, SETBACK_OFFSET_MIN, SETBACK_OFFSET_MAX) });
  }

  private _onSetbackAutoOffChange(enabled: boolean): void {
    this._patch({ setback_auto_off: enabled || undefined });
  }

  private _onIdleFanModeChange(fanMode: string): void {
    this._patch({ idle_fan_mode: fanMode });
  }

  private _onSetpointModeChange(mode: string): void {
    this._patch({ setpoint_mode: mode as "proportional" | "direct" });
  }

  private _onSetpointOffsetChange(value: number): void {
    this._patch({ setpoint_offset: clamped(value, -10, 10) });
  }

  private _onMaxBoostChange(value: number | null): void {
    this._patch({ max_boost: clamped(value, MAX_BOOST_MIN, MAX_BOOST_MAX) });
  }

  /** Global fan mode as shown in the inherit option ("" means keep current). */
  private _globalFanModeLabel(lang: string, entityId: string): string {
    return this.coilDry.fanMode === ""
      ? localize("devices.coil_dry_fan_mode_keep", lang)
      : this._fanModeLabel(entityId, this.coilDry.fanMode);
  }

  private _onCoilDryChange(value: string) {
    this._patch({ coil_dry: value as "inherit" | "on" | "off" });
  }

  private _onCoilDryMinutesChange(minutes: number) {
    this._patch({ coil_dry_minutes: minutes });
  }

  private _onCoilDryModeChange(value: string) {
    this._patch({ coil_dry_mode: value as "" | "fan_only" | "dry" });
  }

  private _onCoilDryFanModeChange(value: string) {
    this._patch({ coil_dry_fan_mode: value });
  }

  private _onValveToggle(pair: ValvePair | null): void {
    this._patch({
      ...NO_VALVE,
      ...(pair
        ? {
            valve_opening_entity: pair.opening,
            valve_closing_entity: pair.second,
            valve_closing_mode: pair.mode,
          }
        : {}),
    });
  }

  private _onValveOpeningChange(value: string, deviceNumbers: string[]): void {
    if (!value) {
      this._patch(NO_VALVE);
      return;
    }
    const { device } = this;
    // The second entity sits next to the opening one and says which kind it is
    const pair = detectValvePair([value, ...deviceNumbers.filter((eid) => eid !== value)]);
    const takesSecond =
      device.valve_closing_mode !== "single" &&
      !device.valve_closing_entity &&
      pair?.opening === value;
    this._patch({
      valve_opening_entity: value,
      ...(takesSecond
        ? {
            valve_closing_entity: pair.second,
            ...(pair.mode ? { valve_closing_mode: pair.mode } : {}),
          }
        : {}),
    });
  }

  private _onValveClosingChange(value: string): void {
    this._patch({ valve_closing_entity: value || undefined });
  }

  /** The default stays unstored, so devices of everyone else keep their saved form. */
  private _onValveThermostatOffChange(enabled: boolean): void {
    this._patch({ valve_thermostat_off: enabled || undefined });
  }

  private _onValveClosingModeChange(value: string): void {
    if (value !== "closing_degree" && value !== "idle_opening" && value !== "single") return;
    if (value === (this.device.valve_closing_mode ?? "closing_degree")) return;
    this._patch({
      // The default stays unstored, as above
      valve_closing_mode: value === "closing_degree" ? undefined : value,
      // A single valve position entity has no second value; only it offers "Thermostat stays off"
      ...(value === "single"
        ? { valve_closing_entity: undefined }
        : { valve_thermostat_off: undefined }),
    });
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-device-settings": RsDeviceSettings;
  }
}
