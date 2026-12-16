/**
 * rs-heat-plants – Dedicated tab for multiple heat sources:
 * boilers (ekogroszek/coal/pellet/wood/gas), fireplaces (kominek),
 * air/water heaters, and heat pumps — which drive room heat emitters/receivers
 * such as radiators (kaloryfery) and underfloor heating (podłogówka).
 *
 * Features:
 * - Multi-source priority & parent/child source linking.
 * - Non-extinguishable solid-fuel safety ("cannot_extinguish"): fire-hold / podtrzymanie ognia mode.
 * - Assigned heat receivers (radiators & underfloor heating loops) + optional dedicated underfloor
 *   receiver circuit control (pump, supply thermometer, max-temperature floor safety cutoff).
 * - Fuel kg tracking via HA kg/g sensor, auger/feeder screw (podajnik), manual kg logging, or calorific estimation.
 * - Maintenance gauges, one-click confirmations, and HA notifications for:
 *   refueling (dołożenie opału), ash tray emptying (popielnik), and chimney cleaning (czyszczenie komina).
 */
import "./boiler-room/rs-setup-quiz";
import {
  type QuizAnswers,
  loadAnswers,
  quizToPlant,
  quizToSchematic,
} from "./boiler-room/setup-quiz";
import { LitElement, html, css, nothing } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import type {
  HomeAssistant,
  RoomConfig,
  HeatPlantConfig,
  HeatPlantLive,
  HeatPlantType,
  FuelType,
  BoilerMode,
  RadiatorSensorConfig,
} from "../types";
import { tokens, alertStyles } from "../styles/tokens";
import { inputStyles } from "../styles/input-styles";
import { formStyles } from "../styles/form-styles";
import { formatTempLocale, tempUnit } from "../utils/temperature";
import { formatNumber } from "../utils/format";
import { fireSaveStatus } from "../utils/events";
import "./shared/rs-list-card";
import "./shared/rs-list-row";
import "./shared/rs-edit-dialog";
import "./shared/rs-icon-button";
import "./shared/rs-confirm-button";
import "./shared/rs-number-field";
import "./shared/rs-field";
import "./shared/rs-segmented";
import "./shared/rs-badge";
import "./boiler-room/rs-boiler-schematic";
import {
  SCHEMATIC_PRESETS,
  emptySchematic,
  applyPreset,
  normalizeSchematic,
  plantTypeForBody,
  type BoilerBody,
} from "./boiler-room/schematic-model";
import { entityFilter, type EntityKind } from "../utils/entity-filter";
import { tr } from "../utils/i18n";

interface CalorificPreset {
  id: string;
  labelPl: string;
  labelEn: string;
  fuelType: FuelType;
  mjKg: number;
  efficiency: number;
  ashPct: number;
}

const COAL_AND_FUEL_PRESETS: CalorificPreset[] = [
  {
    id: "anthracite",
    labelPl: "Węgiel kamienny wysokiej jakości (28 MJ/kg)",
    labelEn: "High-grade hard coal (28 MJ/kg)",
    fuelType: "coal",
    mjKg: 28.0,
    efficiency: 84,
    ashPct: 6.0,
  },
  {
    id: "ekogroszek",
    labelPl: "Ekogroszek (26 MJ/kg)",
    labelEn: "Ekogroszek pea coal (26 MJ/kg)",
    fuelType: "coal",
    mjKg: 26.0,
    efficiency: 86,
    ashPct: 7.0,
  },
  {
    id: "coal_standard",
    labelPl: "Węgiel kamienny standard (24 MJ/kg)",
    labelEn: "Standard hard coal (24 MJ/kg)",
    fuelType: "coal",
    mjKg: 24.0,
    efficiency: 80,
    ashPct: 9.0,
  },
  {
    id: "coal_fine",
    labelPl: "Miał węglowy (21 MJ/kg)",
    labelEn: "Coal fines (21 MJ/kg)",
    fuelType: "coal",
    mjKg: 21.0,
    efficiency: 76,
    ashPct: 12.0,
  },
  {
    id: "pellet",
    labelPl: "Pellet drzewny A1 (18 MJ/kg)",
    labelEn: "Wood pellet A1 (18 MJ/kg)",
    fuelType: "pellet",
    mjKg: 18.0,
    efficiency: 90,
    ashPct: 0.7,
  },
  {
    id: "wood",
    labelPl: "Drewno opałowe sezonowane (14.5 MJ/kg)",
    labelEn: "Seasoned firewood (14.5 MJ/kg)",
    fuelType: "wood",
    mjKg: 14.5,
    efficiency: 78,
    ashPct: 1.5,
  },
];

@customElement("rs-heat-plants")
export class RsHeatPlants extends LitElement {
  @property({ attribute: false }) public hass!: HomeAssistant;
  @property({ attribute: false }) public rooms: Record<string, RoomConfig> = {};
  @property({ attribute: false }) public heatPlants: HeatPlantConfig[] = [];
  @property({ attribute: false }) public heatPlantsLive: Record<string, HeatPlantLive> = {};
  /** Settings tab: render only the advanced settings of one source, inline. */
  @property({ type: Boolean, attribute: "settings-only" }) public settingsOnly = false;

  @state() private _editingId: string | null = null;
  @state() private _draft: HeatPlantConfig | null = null;
  @state() private _fuelInputKg: Record<string, number> = {};
  @state() private _fuelInputBags: Record<string, number> = {};
  @state() private _fuelFilledFull: Record<string, boolean> = {};
  @state() private _newRadSensor = "";
  @state() private _newRadReturnSensor = "";
  @state() private _newRadName = "";
  @state() private _newRadPipeLen = 10;
  /** A just-added source whose schematic should open in edit mode. */
  @state() private _autoEditId: string | null = null;
  /** Layout chooser shown when adding a heat source. */
  @state() private _addOpen = false;
  /** Setup wizard: `{}` for a new source, `{ plantId }` to run it again on an existing one. */
  @state() private _quiz: { plantId?: string } | null = null;
  @state() private _addBody: BoilerBody = "pellet";
  private _lastEditTs = 0;

  static styles = [
    tokens,
    alertStyles,
    inputStyles,
    formStyles,
    css`
      :host {
        display: block;
      }

      .header-bar {
        display: flex;
        align-items: flex-start;
        justify-content: space-between;
        flex-wrap: wrap;
        gap: var(--rs-space-3);
        margin-bottom: var(--rs-space-4);
      }

      .header-title h2 {
        margin: 0;
        font-size: var(--rs-font-lg);
        font-weight: 500;
      }

      .header-title p {
        margin: 4px 0 0;
        font-size: var(--rs-font-sm);
        color: var(--secondary-text-color);
      }

      .quick-add-bar {
        display: flex;
        flex-wrap: wrap;
        gap: 6px;
      }

      .quick-add-btn {
        display: inline-flex;
        align-items: center;
        gap: 5px;
        padding: 7px 12px;
        border-radius: 10px;
        border: 1px solid var(--divider-color);
        background: var(--card-background-color, var(--primary-background-color));
        color: var(--primary-text-color);
        font-size: 13px;
        font-weight: 500;
        font-family: inherit;
        cursor: pointer;
        --mdc-icon-size: 17px;
      }

      .quick-add-btn:hover {
        border-color: var(--primary-color);
        background: var(--rs-fill-primary);
      }

      .quick-add-btn.primary {
        border-color: var(--primary-color);
        color: var(--primary-color);
      }

      .dialog-body.inline {
        padding: 0;
      }
      .settings-pick {
        margin-bottom: 12px;
      }
      .chooser-grid {
        display: grid;
        grid-template-columns: repeat(auto-fill, minmax(230px, 1fr));
        gap: 10px;
      }
      .chooser-card {
        font: inherit;
        text-align: left;
        display: flex;
        flex-direction: column;
        gap: 4px;
        padding: 12px;
        border-radius: 12px;
        border: 1px solid var(--divider-color);
        background: var(--card-background-color);
        color: var(--primary-text-color);
        cursor: pointer;
      }
      .chooser-card.empty {
        cursor: default;
      }
      .chooser-card:hover {
        border-color: var(--primary-color);
      }
      .chooser-card.empty {
        border-style: dashed;
        border-color: var(--primary-color);
      }
      .chooser-card ha-icon {
        color: var(--primary-color);
      }
      .chooser-card span {
        font-size: 12px;
        color: var(--secondary-text-color);
      }
      .chooser-type {
        display: flex;
        flex-direction: column;
        gap: 3px;
        font-size: 12px;
        margin-top: 6px;
      }
      .chooser-type select {
        font: inherit;
        padding: 5px 8px;
        border-radius: 8px;
        border: 1px solid var(--divider-color);
        background: var(--card-background-color);
        color: var(--primary-text-color);
      }
      .guide {
        border: 1px solid var(--divider-color);
        border-radius: 12px;
        padding: 8px 14px;
        margin-bottom: var(--rs-space-4);
        background: var(--card-background-color);
      }
      .guide summary {
        cursor: pointer;
        font-weight: 500;
        display: flex;
        align-items: center;
        gap: 8px;
      }
      .guide summary ha-icon {
        color: var(--primary-color);
        --mdc-icon-size: 20px;
      }
      .guide ol {
        list-style: none;
        padding: 0;
        margin: 10px 0 0;
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
        gap: 10px;
      }
      .guide li {
        display: flex;
        gap: 10px;
        align-items: flex-start;
        font-size: 13px;
      }
      .guide li ha-icon {
        color: var(--primary-color);
        --mdc-icon-size: 22px;
        flex-shrink: 0;
      }
      .guide li div {
        display: flex;
        flex-direction: column;
        gap: 2px;
      }
      .guide li span {
        color: var(--secondary-text-color);
      }
      .guide-legend {
        font-size: 12px;
        color: var(--secondary-text-color);
        margin: 10px 0 4px;
      }

      .plants-grid {
        display: grid;
        grid-template-columns: minmax(0, 1fr);
        gap: var(--rs-space-4);
      }

      .plant-card {
        padding: 18px 20px;
        display: flex;
        flex-direction: column;
        gap: var(--rs-space-4);
      }

      .plant-top {
        display: flex;
        align-items: center;
        gap: var(--rs-space-3);
      }

      .plant-icon {
        width: 44px;
        height: 44px;
        border-radius: 50%;
        display: grid;
        place-items: center;
        background: var(--rs-fill);
        color: var(--secondary-text-color);
        flex: none;
        --mdc-icon-size: 24px;
      }

      .plant-icon.active {
        background: color-mix(in srgb, var(--rs-heat) 18%, transparent);
        color: var(--rs-heat);
      }

      .plant-icon.hold {
        background: color-mix(in srgb, var(--rs-warn) 18%, transparent);
        color: var(--rs-warn);
      }

      .plant-icon.overheat {
        background: color-mix(in srgb, var(--rs-err) 20%, transparent);
        color: var(--rs-err);
      }

      .plant-heading {
        flex: 1;
        min-width: 0;
      }

      .plant-heading h3 {
        margin: 0;
        font-size: var(--rs-font-md);
        font-weight: 500;
        display: flex;
        align-items: center;
        gap: 8px;
        flex-wrap: wrap;
      }

      .plant-sub {
        font-size: var(--rs-font-sm);
        color: var(--secondary-text-color);
        margin-top: 2px;
      }

      .status-pill {
        display: inline-flex;
        align-items: center;
        gap: 4px;
        padding: 3px 10px;
        border-radius: 999px;
        font-size: 12px;
        font-weight: 500;
        background: var(--rs-fill);
        color: var(--secondary-text-color);
      }

      .status-pill.active {
        background: color-mix(in srgb, var(--rs-heat) 16%, transparent);
        color: var(--rs-heat-text);
      }

      .status-pill.hold {
        background: color-mix(in srgb, var(--rs-warn) 18%, transparent);
        color: var(--rs-warn-text);
      }

      .status-pill.overheat {
        background: color-mix(in srgb, var(--rs-err) 18%, transparent);
        color: var(--rs-err-text);
      }

      .status-pill.tag {
        font-size: 11px;
        padding: 2px 8px;
      }

      .metrics-grid {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(155px, 1fr));
        gap: var(--rs-space-3);
      }

      .metric-tile {
        background: var(--rs-fill);
        border-radius: 10px;
        padding: 10px 12px;
        display: flex;
        flex-direction: column;
        gap: 2px;
      }

      .metric-label {
        font-size: 12px;
        color: var(--secondary-text-color);
        display: flex;
        align-items: center;
        gap: 4px;
        --mdc-icon-size: 15px;
      }

      .metric-val {
        font-size: 18px;
        font-weight: 500;
        font-variant-numeric: tabular-nums;
      }

      .metric-sub {
        font-size: 11px;
        color: var(--secondary-text-color);
      }

      .section-box {
        border-top: 1px solid var(--divider-color);
        padding-top: 12px;
      }

      .section-title {
        font-size: 12px;
        font-weight: 600;
        text-transform: uppercase;
        letter-spacing: 0.4px;
        color: var(--secondary-text-color);
        margin: 0 0 10px;
        display: flex;
        align-items: center;
        justify-content: space-between;
        flex-wrap: wrap;
        gap: 8px;
      }

      .maint-grid {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
        gap: var(--rs-space-3);
      }

      .maint-card {
        border: 1px solid var(--divider-color);
        border-radius: 10px;
        padding: 10px 12px;
        display: flex;
        flex-direction: column;
        gap: 6px;
        background: var(--card-background-color, var(--primary-background-color));
      }

      .maint-card.alert {
        border-color: var(--rs-err);
        background: color-mix(in srgb, var(--rs-err) 8%, var(--card-background-color));
      }

      .maint-head {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 6px;
        font-size: 13px;
        font-weight: 500;
        --mdc-icon-size: 17px;
      }

      .maint-head-left {
        display: inline-flex;
        align-items: center;
        gap: 6px;
      }

      .maint-bar {
        height: 7px;
        border-radius: 4px;
        background: var(--rs-fill-strong);
        overflow: hidden;
      }

      .maint-bar > i {
        display: block;
        height: 100%;
        border-radius: 4px;
        background: var(--rs-ok);
        transition: width 0.25s ease;
      }

      .maint-bar > i.warn {
        background: var(--rs-warn);
      }

      .maint-bar > i.err {
        background: var(--rs-err);
      }

      .maint-actions {
        display: flex;
        align-items: center;
        gap: 6px;
        flex-wrap: wrap;
        margin-top: 2px;
      }

      .fuel-log-row {
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        gap: 8px;
        margin-top: 10px;
        padding: 10px 12px;
        border-radius: 10px;
        background: var(--rs-fill);
        font-size: 12px;
      }

      .fuel-log-input {
        width: 72px;
        padding: 4px 8px;
        border-radius: 6px;
        border: 1px solid var(--divider-color);
        background: var(--card-background-color, var(--primary-background-color));
        color: var(--primary-text-color);
        font: inherit;
        font-variant-numeric: tabular-nums;
      }

      .chips-row {
        display: flex;
        flex-wrap: wrap;
        gap: 6px;
      }

      .dev-chip {
        display: inline-flex;
        align-items: center;
        gap: 5px;
        padding: 4px 10px;
        border-radius: 8px;
        font-size: 12px;
        background: var(--rs-fill);
        color: var(--primary-text-color);
        border: 1px solid transparent;
        --mdc-icon-size: 15px;
      }

      .dev-chip.heating {
        background: color-mix(in srgb, var(--rs-heat) 14%, transparent);
        border-color: color-mix(in srgb, var(--rs-heat) 40%, transparent);
        color: var(--rs-heat-text);
        font-weight: 500;
      }

      .dialog-body {
        display: flex;
        flex-direction: column;
        gap: var(--rs-space-4);
      }

      .pair {
        display: grid;
        grid-template-columns: 1fr 1fr;
        gap: var(--rs-space-3);
      }

      @media (max-width: 600px) {
        .pair {
          grid-template-columns: 1fr;
        }
      }

      .preset-bar {
        display: flex;
        flex-wrap: wrap;
        gap: 6px;
        margin-top: 4px;
      }

      .preset-btn {
        background: var(--rs-fill);
        border: 1px solid var(--divider-color);
        border-radius: 6px;
        padding: 4px 9px;
        font-size: 12px;
        color: var(--primary-text-color);
        cursor: pointer;
        font-family: inherit;
      }

      .preset-btn:hover {
        border-color: var(--primary-color);
      }

      .preset-btn.accent {
        border-color: color-mix(in srgb, var(--primary-color) 50%, var(--divider-color));
        color: var(--primary-color);
        font-weight: 500;
      }

      .radiator-list {
        display: flex;
        flex-direction: column;
        gap: 4px;
        max-height: 280px;
        overflow-y: auto;
        border: 1px solid var(--divider-color);
        border-radius: 8px;
        padding: 6px;
      }

      .radiator-item {
        display: flex;
        align-items: center;
        gap: 8px;
        padding: 6px 8px;
        border-radius: 6px;
        cursor: pointer;
        font-size: 13px;
      }

      .radiator-item:hover {
        background: var(--rs-fill);
      }

      .radiator-item input {
        cursor: pointer;
      }

      .radiator-room {
        color: var(--secondary-text-color);
        font-size: 12px;
        margin-left: auto;
      }

      .empty-state {
        text-align: center;
        padding: 48px 20px;
        color: var(--secondary-text-color);
      }

      .empty-state ha-icon {
        --mdc-icon-size: 48px;
        opacity: 0.5;
        margin-bottom: 12px;
      }

      .footer-actions {
        display: flex;
        justify-content: space-between;
        align-items: center;
        margin-top: var(--rs-space-4);
        padding-top: var(--rs-space-3);
        border-top: 1px solid var(--divider-color);
      }

      select.parent-select {
        width: 100%;
        padding: 10px 12px;
        border-radius: 8px;
        border: 1px solid var(--divider-color);
        background: var(--card-background-color, var(--primary-background-color));
        color: var(--primary-text-color);
        font: inherit;
      }

      .warnings-banner {
        display: flex;
        flex-direction: column;
        gap: 6px;
      }

      .warning-item {
        display: flex;
        align-items: flex-start;
        gap: 10px;
        padding: 9px 12px;
        border-radius: 10px;
        border: 1px solid var(--rs-warn);
        background: color-mix(in srgb, var(--rs-warn) 12%, transparent);
        font-size: 12px;
        --mdc-icon-size: 18px;
      }

      .warning-item.critical {
        border-color: var(--rs-err);
        background: color-mix(in srgb, var(--rs-err) 14%, transparent);
      }

      .warning-item.critical ha-icon {
        color: var(--rs-err);
      }

      .warning-item.warning ha-icon {
        color: var(--rs-warn);
      }

      .warning-body {
        display: flex;
        flex-direction: column;
        gap: 2px;
      }

      .metric-tile.warn {
        border: 1px solid color-mix(in srgb, var(--rs-warn) 55%, transparent);
      }

      .metric-tile.err {
        border: 1px solid color-mix(in srgb, var(--rs-err) 65%, transparent);
        background: color-mix(in srgb, var(--rs-err) 9%, var(--rs-fill));
      }

      .metric-tile.clickable {
        cursor: pointer;
      }

      .metric-tile.clickable:hover {
        outline: 1px solid var(--primary-color);
      }

      .temp-control-bar {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 10px 16px;
        padding: 10px 12px;
        border-radius: 10px;
        background: var(--rs-fill);
      }

      .temp-ctrl-group {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        font-size: 12px;
      }

      .temp-ctrl-label {
        color: var(--secondary-text-color);
        font-weight: 500;
      }

      .step-btn {
        width: 26px;
        height: 26px;
        border-radius: 6px;
        border: 1px solid var(--divider-color);
        background: var(--card-background-color, var(--primary-background-color));
        color: var(--primary-text-color);
        font-size: 15px;
        line-height: 1;
        cursor: pointer;
        display: grid;
        place-items: center;
      }

      .step-btn:hover {
        border-color: var(--primary-color);
        color: var(--primary-color);
      }

      .step-val {
        min-width: 44px;
        text-align: center;
        font-weight: 600;
        font-variant-numeric: tabular-nums;
      }

      .mode-pills {
        display: inline-flex;
        flex-wrap: wrap;
        gap: 4px;
      }

      .mode-pill {
        padding: 4px 9px;
        border-radius: 999px;
        border: 1px solid var(--divider-color);
        background: var(--card-background-color, transparent);
        color: var(--secondary-text-color);
        font-size: 11px;
        font-weight: 500;
        font-family: inherit;
        cursor: pointer;
      }

      .mode-pill.active {
        border-color: var(--primary-color);
        background: var(--rs-fill-primary);
        color: var(--primary-color);
      }

      .refill-check {
        display: inline-flex;
        align-items: center;
        gap: 5px;
        font-size: 12px;
        color: var(--secondary-text-color);
        cursor: pointer;
      }

      .rad-sensor-list {
        display: flex;
        flex-direction: column;
        gap: 6px;
      }

      .rad-sensor-row {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 8px;
        padding: 7px 10px;
        border-radius: 8px;
        background: var(--rs-fill);
        font-size: 12px;
      }

      .rad-sensor-meta {
        display: flex;
        flex-direction: column;
        gap: 2px;
        min-width: 0;
      }

      .rad-sensor-meta small {
        color: var(--secondary-text-color);
      }

      .rad-add-box {
        display: flex;
        flex-direction: column;
        gap: 8px;
        padding: 10px;
        border-radius: 8px;
        border: 1px dashed var(--divider-color);
      }
    `,
  ];

  private get _isPl(): boolean {
    return (this.hass?.language ?? "pl").toLowerCase().startsWith("pl");
  }

  /** Entity picker filter for the settings form (none while filtering is off). */
  private _ef(kind: EntityKind) {
    return entityFilter(kind);
  }

  protected willUpdate(changed: Map<string, unknown>): void {
    if (!this.settingsOnly || !changed.has("heatPlants")) return;
    // keep the inline form on the stored values unless the user is typing in it right now
    const id =
      this._editingId && this.heatPlants.some((p) => p.id === this._editingId)
        ? this._editingId
        : this.heatPlants[0]?.id;
    const fresh = this.heatPlants.find((p) => p.id === id);
    if (!fresh) {
      this._editingId = null;
      this._draft = null;
    } else if (
      !this._draft ||
      this._draft.id !== fresh.id ||
      Date.now() - this._lastEditTs > 3000
    ) {
      this._editingId = fresh.id;
      this._draft = {
        ...fresh,
        radiator_sensors: (fresh.radiator_sensors ?? []).map((r) => ({ ...r })),
      };
    }
  }

  private _renderSettingsOnly() {
    if (!this.heatPlants.length || !this._draft) {
      return html`<p class="plant-sub">
        ${this._t("Najpierw dodaj źródło ciepła w zakładce Źródła ciepła.", "Add a heat source on the Heat Sources tab first.")}
      </p>`;
    }
    return html`
      ${
        this.heatPlants.length > 1
          ? html`<div class="mode-pills settings-pick">
              ${this.heatPlants.map(
                (p) =>
                  html`<button
                    type="button"
                    class="mode-pill ${p.id === this._draft?.id ? "active" : ""}"
                    @click=${() => {
                      this._editingId = p.id;
                      this._draft = { ...p };
                    }}
                  >
                    ${p.name || this._plantTypeLabel(p.plant_type)}
                  </button>`,
              )}
            </div>`
          : nothing
      }
      ${this._renderSettingsBody(this._draft, true)}
    `;
  }

  private _t(pl: string, en: string): string {
    return tr(this.hass?.language, pl, en);
  }

  private _plantTypeLabel(type: HeatPlantType): string {
    const map: Record<HeatPlantType, [string, string]> = {
      coal_boiler: ["Piec węglowy / Ekogroszek", "Coal / Pea-coal boiler"],
      pellet_boiler: ["Kocioł na pellet", "Pellet boiler"],
      wood_boiler: ["Kocioł drzewny / zgazowujący", "Wood boiler"],
      fireplace: ["Kominek / Płaszcz wodny", "Fireplace / Water jacket"],
      gas_boiler: ["Kocioł gazowy", "Gas boiler"],
      electric_heater: ["Kocioł / grzałka elektryczna", "Electric boiler"],
      air_heater: ["Nagrzewnica powietrzna / wodna", "Air / water heater"],
      heat_pump: ["Pompa ciepła", "Heat pump"],
      oil_boiler: ["Kocioł olejowy", "Oil boiler"],
    };
    const pair = map[type] ?? map.coal_boiler;
    return this._t(pair[0], pair[1]);
  }

  private _plantIcon(type: HeatPlantType): string {
    switch (type) {
      case "coal_boiler":
      case "pellet_boiler":
      case "wood_boiler":
        return "mdi:fire";
      case "fireplace":
        return "mdi:fireplace";
      case "gas_boiler":
      case "oil_boiler":
        return "mdi:water-boiler";
      case "air_heater":
        return "mdi:fan-chevron-up";
      case "heat_pump":
        return "mdi:heat-pump-outline";
      case "electric_heater":
        return "mdi:heating-coil";
      default:
        return "mdi:fire";
    }
  }

  private _stateLabel(state?: HeatPlantLive["state"], enabled = true): string {
    if (!enabled) return this._t("Wyłączony", "Disabled");
    switch (state) {
      case "heating":
        return this._t("Grzanie C.O.", "Heating C.O.");
      case "dhw":
        return this._t("Ładowanie CWU", "Charging DHW");
      case "heating_and_dhw":
        return this._t("Grzanie C.O. + CWU", "Heating C.O. + DHW");
      case "overheat_protect":
        return this._t("Chłodzenie awaryjne kotła!", "Emergency overheat cooling!");
      case "hold":
        return this._t("Podtrzymanie ognia (nie wygaszać)", "Fire hold (cannot extinguish)");
      case "active":
        return this._t("Praca", "Active");
      default:
        return this._t("Czuwanie", "Standby");
    }
  }

  render() {
    if (!this.hass) return nothing;
    if (this.settingsOnly) return this._renderSettingsOnly();
    return html`
      <div class="header-bar">
        <div class="header-title">
          <h2>${this._t("Źródła ciepła i kotłownia", "Heat Sources & Boiler Room")}</h2>
          <p>
            ${this._t(
              "Każde źródło ma swój schemat kotłowni: typ kotła, pompy, zawory, bufor, CWU i obiegi grzewcze z przypisanymi pokojami. Wszystko ustawisz w „Edytuj schemat”.",
              "Each source has its own boiler-room schematic: boiler type, pumps, valves, buffer, DHW and heating circuits with assigned rooms. Set it all up in “Edit schematic”.",
            )}
          </p>
        </div>
        ${
          // one boiler room is all most homes need: the button goes once a source exists
          this.heatPlants.length === 0
            ? html`<div class="quick-add-bar">
                <button
                  type="button"
                  class="quick-add-btn primary"
                  @click=${() => (this._quiz = {})}
                >
                  <ha-icon icon="mdi:plus"></ha-icon>
                  ${this._t("Dodaj źródło ciepła", "Add heat source")}
                </button>
              </div>`
            : nothing
        }
      </div>
      ${this._renderGuide()} ${this._addOpen ? this._renderAddChooser() : nothing}
      ${this._quiz ? this._renderQuiz() : nothing}
      ${
        this.heatPlants.length === 0
          ? html`<ha-card class="empty-state">
              <ha-icon icon="mdi:water-boiler"></ha-icon>
              <h3>
                ${this._t("Brak skonfigurowanych źródeł ciepła", "No heat sources configured")}
              </h3>
              <p>
                ${this._t(
                  "Dodaj źródło, a potem na schemacie wybierz typ kotła (pellet, ekogroszek, gaz, pompa ciepła…), hydraulikę i pokoje zasilane z każdego obiegu.",
                  "Add a source, then pick the boiler type (pellet, coal, gas, heat pump…), hydraulics and the rooms fed by each circuit on the schematic.",
                )}
              </p>
              <div class="quick-add-bar" style="justify-content: center; margin-top: 14px">
                <button
                  type="button"
                  class="quick-add-btn primary"
                  @click=${() => (this._quiz = {})}
                >
                  <ha-icon icon="mdi:plus"></ha-icon>
                  ${this._t("Dodaj źródło ciepła", "Add heat source")}
                </button>
              </div>
            </ha-card>`
          : html`<div class="plants-grid">
              ${this.heatPlants.map((plant) =>
                this._renderPlantCard(plant, this.heatPlantsLive[plant.id]),
              )}
            </div>`
      }
      ${this._draft && this._editingId && !this.settingsOnly ? this._renderEditDialog(this._draft) : nothing}
    `;
  }

  /** Short how-to, folded by default (opened automatically while nothing is set up). */
  private _renderGuide() {
    const steps: Array<[string, string, string]> = [
      [
        "mdi:plus-circle-outline",
        this._t("Dodaj źródło ciepła", "Add a heat source"),
        this._t(
          "„Dodaj źródło ciepła” zadaje kilka krótkich pytań (kocioł, instalacja, bufor, CWU, solary, obiegi) i rysuje z nich kotłownię. Możesz pominąć pytania i wybrać gotowy układ albo pusty schemat. Ikona różdżki na karcie uruchamia kreator ponownie z Twoimi odpowiedziami.",
          "“Add heat source” asks a few short questions (boiler, system, buffer, hot water, solar, circuits) and draws the boiler room from them. You can skip them and pick a ready layout or an empty schematic. The wand icon on the card runs the wizard again with your answers.",
        ),
      ],
      [
        "mdi:shape-outline",
        this._t("Dodawaj elementy po kolei", "Add parts one by one"),
        this._t(
          "W „Dodaj do schematu” kliknij to, co masz: podajnik, pompę, zawór, bufor, bojler, solary… Element pojawia się na rysunku razem z tym, czego potrzebuje (np. solary dodają bojler z wężownicą).",
          "Under “Add to the schematic” click what you have: feeder, pump, valve, buffer, tank, solar… The part appears with what it needs (e.g. solar adds a coil tank).",
        ),
      ],
      [
        "mdi:gesture-tap",
        this._t("Klikaj elementy i przypisuj encje", "Click elements, bind entities"),
        this._t(
          "Kliknij element na rysunku (kocioł, pompę, zawór, zasobnik, bojler) – po prawej przypiszesz czujnik lub przełącznik z Home Assistant i ustawisz jego parametry.",
          "Click an element in the drawing (boiler, pump, valve, hopper, tank) – on the right bind a sensor or switch from Home Assistant and set its parameters.",
        ),
      ],
      [
        "mdi:radiator",
        this._t("Dodaj obiegi i pokoje", "Add circuits and rooms"),
        this._t(
          "„+ Grzejniki”, „+ Podłogówka”… dodaje obieg w najprostszej postaci. Pompę, zawór mieszający i czujniki dodajesz tylko tam, gdzie naprawdę są. Zaznacz pokoje zasilane z obiegu.",
          "“+ Radiators”, “+ Underfloor”… adds a circuit in its simplest form. Add a pump, mixing valve or sensors only where there really is one. Tick the rooms the circuit feeds.",
        ),
      ],
      [
        "mdi:content-save-outline",
        this._t("Zapisz i obserwuj", "Save and watch"),
        this._t(
          "Po zapisaniu schemat działa na żywo: kolor rur to temperatura, ruch to przepływ (szybszy przy mocniejszej pracy pompy), pulsowanie to alarm. Paliwo, ceny, liczniki prądu i gazu oraz alarmy są w Ustawienia › Kotłownia.",
          "After saving, the schematic is live: pipe colour is temperature, movement is flow (faster with a stronger pump), pulsing is an alarm. Fuel, prices, electricity and gas meters and alarms are under Settings › Boiler room.",
        ),
      ],
    ];
    return html`<details class="guide" ?open=${this.heatPlants.length === 0}>
      <summary>
        <ha-icon icon="mdi:help-circle-outline"></ha-icon>
        ${this._t("Szybki poradnik", "Quick guide")}
      </summary>
      <ol>
        ${steps.map(
          ([icon, title, text]) =>
            html`<li>
              <ha-icon .icon=${icon}></ha-icon>
              <div><strong>${title}</strong><span>${text}</span></div>
            </li>`,
        )}
      </ol>
      <p class="guide-legend">
        ${this._t(
          "Legenda: czerwony – gorąco, fioletowy – ciepło, niebieski – zimno; zielona pompa pracuje, czerwony krzyżyk – pompa zatrzymana przez zabezpieczenie; pulsujące czerwone obramowanie – przegrzanie, niebieskie – zimny powrót lub mróz.",
          "Legend: red – hot, purple – warm, blue – cold; a green pump runs, a red cross – a pump stopped by a safety; pulsing red outline – overheating, blue – cold return or frost.",
        )}
      </p>
    </details>`;
  }

  private _renderPlantCard(plant: HeatPlantConfig, live?: HeatPlantLive) {
    const unit = tempUnit(this.hass);
    const fmtTemp = (v: number | null | undefined) =>
      v != null ? `${formatTempLocale(v, this.hass, 1, 1)}\u00a0${unit}` : "--";
    const isOverheat = live?.overheat_protect ?? false;
    const isHold = live?.state === "hold" || !!live?.in_fire_hold;
    const isActive =
      !isHold &&
      (live?.source_active ||
        live?.state === "heating" ||
        live?.state === "dhw" ||
        live?.state === "heating_and_dhw");
    const statusCls = isOverheat ? "overheat" : isHold ? "hold" : isActive ? "active" : "";
    const isSolidFuel =
      plant.fuel_type === "coal" || plant.fuel_type === "pellet" || plant.fuel_type === "wood";
    const chemKwhKg = plant.calorific_value_mj_kg / 3.6;
    const effUsed = live?.real_efficiency_pct ?? plant.efficiency_pct;
    const usableKwhKg = chemKwhKg * (effUsed / 100);
    const fuelUnit =
      live?.fuel_unit ?? (isSolidFuel ? "kg" : plant.fuel_type === "gas" ? "m³" : "kWh");
    const parentPlant = plant.parent_plant_id
      ? this.heatPlants.find((p) => p.id === plant.parent_plant_id)
      : null;
    const warnings = live?.warnings ?? [];
    const curMode: BoilerMode = (plant.boiler_mode ?? live?.boiler_mode ?? "auto") as BoilerMode;
    const burn24h = live?.burn_rate_per_24h ?? (live?.burn_rate_per_h ?? 0) * 24;

    return html`<ha-card class="plant-card">
      <div class="plant-top">
        <div class="plant-icon ${statusCls}">
          <ha-icon .icon=${this._plantIcon(plant.plant_type)}></ha-icon>
        </div>
        <div class="plant-heading">
          <h3>
            <span>${plant.name || this._plantTypeLabel(plant.plant_type)}</span>
            <span class="status-pill ${statusCls}">
              ${this._stateLabel(live?.state, plant.enabled)}
              ${(isActive || isHold) && live?.mean_power_pct ? ` · ${live.mean_power_pct}%` : ""}
            </span>
            ${
              curMode === "summer_dhw_only"
                ? html`<span class="status-pill tag"
                    >☀ ${this._t("Tryb LATO (CWU)", "SUMMER (DHW)")}</span
                  >`
                : curMode === "heating"
                  ? html`<span class="status-pill tag">❄ ${this._t("Tryb ZIMA", "WINTER")}</span>`
                  : nothing
            }
            ${
              plant.cannot_extinguish
                ? html`<span class="status-pill tag"
                    >${this._t("Stały żar / Podtrzymanie", "Fire-hold safe")}</span
                  >`
                : nothing
            }
            ${
              (plant.priority ?? 1) > 1
                ? html`<span class="status-pill tag"
                    >${this._t("Priorytet", "Priority")} ${plant.priority}</span
                  >`
                : nothing
            }
          </h3>
          <div class="plant-sub">
            ${this._plantTypeLabel(plant.plant_type)}
            ${parentPlant ? ` · ${this._t("Zasilane z", "Fed by")}: ${parentPlant.name}` : ""}
            ${
              live?.assisted_by?.length
                ? ` · ${this._t("Wspomagane przez", "Assisted by")}: ${live.assisted_by.join(", ")}`
                : ""
            }
            ${plant.source_entity ? ` · ${this._entityFriendlyName(plant.source_entity)}` : ""}
          </div>
        </div>
        <rs-icon-button
          icon="mdi:auto-fix"
          .label=${this._t("Kreator kotłowni (pytania od nowa)", "Boiler room wizard (answer again)")}
          @click=${() => (this._quiz = { plantId: plant.id })}
        ></rs-icon-button>
        <rs-icon-button
          icon="mdi:cog-outline"
          .label=${this._t("Ustawienia zaawansowane (zakładka Ustawienia)", "Advanced settings (Settings tab)")}
          @click=${() =>
            this.dispatchEvent(
              new CustomEvent("open-settings", {
                detail: { category: "heat_plants" },
                bubbles: true,
                composed: true,
              }),
            )}
        ></rs-icon-button>
      </div>

      ${
        warnings.length > 0
          ? html`<div class="warnings-banner">
              ${warnings.map(
                (w) => html`
                  <div class="warning-item ${w.severity}">
                    <ha-icon
                      icon=${w.severity === "critical" ? "mdi:alert-octagon" : "mdi:alert-outline"}
                    ></ha-icon>
                    <div class="warning-body">
                      <strong>${w.title}</strong>
                      <span>${w.detail}</span>
                    </div>
                  </div>
                `,
              )}
            </div>`
          : nothing
      }

      <!-- Drawn boiler room: type, hydraulics, sensors, pumps and rooms per heat receiver -->
      <rs-boiler-schematic
        .hass=${this.hass}
        .plant=${plant}
        .live=${live}
        .rooms=${this.rooms}
        .autoEdit=${this._autoEditId === plant.id}
        @schematic-save=${(e: CustomEvent<{ plantId: string; patch: Partial<HeatPlantConfig> }>) =>
          this._onSchematicSave(e.detail.plantId, e.detail.patch)}
        @schematic-edit-started=${() => (this._autoEditId = null)}
      ></rs-boiler-schematic>

      <!-- Quick Boiler Temperature & Mode Control Bar -->
      <div class="temp-control-bar">
        <div class="temp-ctrl-group">
          <span class="temp-ctrl-label">${this._t("Tryb:", "Mode:")}</span>
          <div class="mode-pills">
            ${(
              [
                ["auto", this._t("Auto", "Auto")],
                ["heating", this._t("Zima / Grzanie", "Winter")],
                ["summer_dhw_only", this._t("Lato (CWU)", "Summer")],
                ["hold", this._t("Podtrzymanie", "Hold")],
              ] as Array<[BoilerMode, string]>
            ).map(
              ([m, lbl]) => html`
                <button
                  type="button"
                  class="mode-pill ${curMode === m ? "active" : ""}"
                  @click=${() => this._onSetTemperatures(plant.id, { boiler_mode: m })}
                >
                  ${lbl}
                </button>
              `,
            )}
          </div>
        </div>

        <div class="temp-ctrl-group">
          <span class="temp-ctrl-label">${this._t("Kocioł:", "Boiler:")}</span>
          <button
            type="button"
            class="step-btn"
            @click=${() =>
              this._onSetTemperatures(plant.id, {
                target_supply_temp: Math.max(20, plant.target_supply_temp - 1),
              })}
          >
            −
          </button>
          <span class="step-val"
            >${formatTempLocale(plant.target_supply_temp, this.hass, 0, 1)}${unit}</span
          >
          <button
            type="button"
            class="step-btn"
            @click=${() =>
              this._onSetTemperatures(plant.id, {
                target_supply_temp: Math.min(88, plant.target_supply_temp + 1),
              })}
          >
            +
          </button>
        </div>

        <div class="temp-ctrl-group">
          <span class="temp-ctrl-label">${this._t("Podtrzym.:", "Hold:")}</span>
          <button
            type="button"
            class="step-btn"
            @click=${() =>
              this._onSetTemperatures(plant.id, {
                idle_supply_temp: Math.max(15, plant.idle_supply_temp - 1),
              })}
          >
            −
          </button>
          <span class="step-val"
            >${formatTempLocale(plant.idle_supply_temp, this.hass, 0, 1)}${unit}</span
          >
          <button
            type="button"
            class="step-btn"
            @click=${() =>
              this._onSetTemperatures(plant.id, {
                idle_supply_temp: Math.min(75, plant.idle_supply_temp + 1),
              })}
          >
            +
          </button>
        </div>

        ${
          plant.dhw_temp_sensor || plant.dhw_pump_entity || plant.dhw_target_temp_entity
            ? html`<div class="temp-ctrl-group">
                <span class="temp-ctrl-label">${this._t("CWU:", "DHW:")}</span>
                <button
                  type="button"
                  class="step-btn"
                  @click=${() =>
                    this._onSetTemperatures(plant.id, {
                      dhw_target_temp: Math.max(30, plant.dhw_target_temp - 1),
                    })}
                >
                  −
                </button>
                <span class="step-val"
                  >${formatTempLocale(plant.dhw_target_temp, this.hass, 0, 1)}${unit}</span
                >
                <button
                  type="button"
                  class="step-btn"
                  @click=${() =>
                    this._onSetTemperatures(plant.id, {
                      dhw_target_temp: Math.min(75, plant.dhw_target_temp + 1),
                    })}
                >
                  +
                </button>
              </div>`
            : nothing
        }
        ${
          live?.recommended_supply_temp != null &&
          Math.abs(live.recommended_supply_temp - plant.target_supply_temp) >= 1
            ? html`<button
                type="button"
                class="preset-btn accent"
                @click=${() =>
                  this._onSetTemperatures(plant.id, {
                    target_supply_temp: Math.round(live.recommended_supply_temp!),
                  })}
              >
                MPC: ${formatTempLocale(live.recommended_supply_temp, this.hass, 0, 1)}${unit}
              </button>`
            : nothing
        }
      </div>

      <!-- Energy, Auto-calculated Fuel & Distribution Losses -->
      <div class="section-box">
        <div class="section-title">
          <span>
            ${this._t(
              "Spalanie (auto-wyliczane), kaloryczność, straty przesyłu i koszty",
              "Auto-Calculated Burn, Calorific Value, Pipe Losses & Costs",
            )}
          </span>
          <button type="button" class="preset-btn" @click=${() => this._onResetStats(plant.id)}>
            ${this._t("Zeruj liczniki", "Reset counters")}
          </button>
        </div>

        <div class="metrics-grid">
          ${
            isSolidFuel
              ? html`<div class="metric-tile">
                  <span class="metric-label">
                    <ha-icon icon="mdi:fire-circle"></ha-icon>
                    ${this._t("Kaloryczność i sprawność", "Calorific & Efficiency")}
                  </span>
                  <span class="metric-val">
                    ${formatNumber(plant.calorific_value_mj_kg, this.hass, 1)} MJ/kg
                  </span>
                  <span class="metric-sub">
                    ${formatNumber(usableKwhKg, this.hass, 2)} kWh/kg · η
                    ${formatNumber(effUsed, this.hass, 1)}%
                  </span>
                </div>`
              : plant.plant_type === "heat_pump"
                ? html`<div class="metric-tile">
                    <span class="metric-label">
                      <ha-icon icon="mdi:lightning-bolt"></ha-icon>
                      ${this._t("Sprawność (COP)", "Efficiency (COP)")}
                    </span>
                    <span class="metric-val">COP ${formatNumber(plant.cop, this.hass, 2)}</span>
                    <span class="metric-sub">${plant.nominal_power_kw} kW</span>
                  </div>`
                : html`<div class="metric-tile">
                    <span class="metric-label">
                      <ha-icon icon="mdi:gauge"></ha-icon>
                      ${this._t("Sprawność źródła", "Source Efficiency")}
                    </span>
                    <span class="metric-val">${formatNumber(effUsed, this.hass, 1)}%</span>
                    <span class="metric-sub">${plant.nominal_power_kw} kW</span>
                  </div>`
          }

          <div class="metric-tile">
            <span class="metric-label">
              <ha-icon icon="mdi:flash"></ha-icon>
              ${this._t("Moc chwilowa i spalanie / 24h", "Power & 24h Burn Rate")}
            </span>
            <span class="metric-val">
              ${formatNumber(live?.current_thermal_kw ?? 0, this.hass, 2)} kW ·
              ${formatNumber(burn24h, this.hass, 1)} ${fuelUnit}/24h
            </span>
            <span class="metric-sub">
              ${formatNumber(live?.burn_rate_per_h ?? 0, this.hass, 2)} ${fuelUnit}/h ·
              ${formatNumber(live?.cost_per_hour ?? 0, this.hass, 2)} ${plant.currency}/h
            </span>
          </div>

          <div class="metric-tile">
            <span class="metric-label">
              <ha-icon icon="mdi:scale-balance"></ha-icon>
              ${this._t("Spalony opał (Dziś / Łącznie)", "Fuel Burned (Today / Total)")}
            </span>
            <span class="metric-val">
              ${formatNumber(live?.fuel_consumed_today ?? 0, this.hass, 2)} ${fuelUnit}
            </span>
            <span class="metric-sub">
              ${this._t("Łącznie", "Total")}:
              ${formatNumber(live?.fuel_consumed_total ?? 0, this.hass, 1)} ${fuelUnit} ·
              ${formatNumber(live?.thermal_kwh_today ?? 0, this.hass, 1)} kWh
            </span>
          </div>

          <div class="metric-tile">
            <span class="metric-label">
              <ha-icon icon="mdi:cash-multiple"></ha-icon>
              ${this._t("Koszt (Dzisiaj / Łącznie)", "Cost (Today / Total)")}
            </span>
            <span class="metric-val">
              ${formatNumber(live?.cost_today ?? 0, this.hass, 2)} ${plant.currency}
            </span>
            <span class="metric-sub">
              ${this._t("Łącznie", "Total")}: ${formatNumber(live?.cost_total ?? 0, this.hass, 2)}
              ${plant.currency} · ${formatNumber(live?.cost_per_kwh_thermal ?? 0, this.hass, 2)}
              ${plant.currency}/kWh
            </span>
          </div>
          ${
            plant.dhw_electric_entity || plant.dhw_electric_energy_sensor
              ? html`<div class="metric-tile">
                  <span class="metric-label">
                    <ha-icon icon="mdi:water-boiler"></ha-icon>
                    ${this._t("Bojler / grzałka CWU (prąd)", "Water heater (electricity)")}
                  </span>
                  <span class="metric-val">
                    ${formatNumber(live?.dhw_electric_kwh_today ?? 0, this.hass, 2)} kWh ·
                    ${formatNumber(live?.dhw_electric_cost_today ?? 0, this.hass, 2)}
                    ${plant.currency}
                  </span>
                  <span class="metric-sub">
                    ${this._t("Teraz", "Now")}:
                    ${formatNumber(live?.dhw_electric_power_kw ?? 0, this.hass, 2)} kW ·
                    ${this._t("Łącznie", "Total")}:
                    ${formatNumber(live?.dhw_electric_kwh_total ?? 0, this.hass, 1)} kWh
                  </span>
                </div>`
              : nothing
          }
          ${
            plant.aux_energy_sensor
              ? html`<div class="metric-tile">
                  <span class="metric-label">
                    <ha-icon icon="mdi:flash-outline"></ha-icon>
                    ${this._t("Prąd kotłowni (pompy, sterownik)", "Boiler room electricity")}
                  </span>
                  <span class="metric-val">
                    ${formatNumber(live?.aux_kwh_today ?? 0, this.hass, 2)} kWh ·
                    ${formatNumber(live?.aux_cost_today ?? 0, this.hass, 2)} ${plant.currency}
                  </span>
                  <span class="metric-sub">
                    ${this._t("Łącznie", "Total")}:
                    ${formatNumber(live?.aux_kwh_total ?? 0, this.hass, 1)} kWh ·
                    ${formatNumber(live?.aux_cost_total ?? 0, this.hass, 2)} ${plant.currency}
                  </span>
                </div>`
              : nothing
          }
          ${
            live?.total_cost_today != null && live.total_cost_today !== live.cost_today
              ? html`<div class="metric-tile">
                  <span class="metric-label">
                    <ha-icon icon="mdi:sigma"></ha-icon>
                    ${this._t("Koszt całkowity kotłowni", "Boiler room total cost")}
                  </span>
                  <span class="metric-val"
                    >${formatNumber(live.total_cost_today, this.hass, 2)} ${plant.currency}</span
                  >
                  <span class="metric-sub">
                    ${this._t("Łącznie", "Total")}:
                    ${formatNumber(live.total_cost_total ?? 0, this.hass, 2)} ${plant.currency}
                  </span>
                </div>`
              : nothing
          }
          ${
            (plant.radiator_sensors?.length ?? 0) > 0 || live?.distribution_loss_pct != null
              ? html`<div class="metric-tile ${live?.high_pipe_loss_warning ? "warn" : ""}">
                  <span class="metric-label">
                    <ha-icon icon="mdi:pipe-leak"></ha-icon>
                    ${this._t("Straty piec → kaloryfery", "Pipe Heat Loss")}
                  </span>
                  <span class="metric-val">
                    ${
                      live?.distribution_loss_pct != null
                        ? `${formatNumber(live.distribution_loss_pct, this.hass, 1)}%`
                        : "--"
                    }
                    ${
                      live?.distribution_temp_drop_k != null
                        ? ` (−${formatNumber(live.distribution_temp_drop_k, this.hass, 1)} K)`
                        : ""
                    }
                  </span>
                  <span class="metric-sub">
                    ${this._t("Kaloryfery śr.", "Rads avg")}: ${fmtTemp(live?.avg_radiator_temp)} ·
                    ${formatNumber(live?.distribution_loss_kwh_today ?? 0, this.hass, 1)} kWh
                    ${this._t("dziś", "today")}
                  </span>
                </div>`
              : nothing
          }
        </div>

        ${isSolidFuel ? this._renderFuelLogAndMaintenance(plant, live) : nothing}
      </div>
    </ha-card>`;
  }

  private _renderFuelLogAndMaintenance(plant: HeatPlantConfig, live?: HeatPlantLive) {
    const hopperPct = live?.hopper_pct ?? 100;
    const remKg = live?.fuel_remaining_kg ?? plant.hopper_capacity_kg ?? 100;
    const ashPct = live?.ash_fill_pct ?? 0;
    const chimneyPct = live?.chimney_wear_pct ?? 0;
    const bagWeight = plant.bag_weight_kg && plant.bag_weight_kg > 0 ? plant.bag_weight_kg : 25;
    const bagsInput = this._fuelInputBags[plant.id] ?? 1;
    const kgInput = this._fuelInputKg[plant.id] ?? Math.round(bagsInput * bagWeight * 10) / 10;
    const filledFull = this._fuelFilledFull[plant.id] ?? true;

    return html`
      <div class="fuel-log-row">
        <span>
          <b
            >${this._t(
              "Zgłoś zasyp opału (spalanie liczy i kalibruje się automatycznie):",
              "Report fuel refill (burn rate auto-calculates & calibrates):",
            )}</b
          >
        </span>
        <input
          class="fuel-log-input"
          type="number"
          min="0.5"
          max="50"
          step="0.5"
          style="width: 58px"
          .value=${String(bagsInput)}
          @input=${(e: Event) => {
            const b = parseFloat((e.target as HTMLInputElement).value);
            if (Number.isFinite(b) && b > 0) {
              this._fuelInputBags = { ...this._fuelInputBags, [plant.id]: b };
              this._fuelInputKg = {
                ...this._fuelInputKg,
                [plant.id]: Math.round(b * bagWeight * 10) / 10,
              };
            }
          }}
        />
        <span>${this._t(`worków (×${bagWeight} kg) =`, `bags (×${bagWeight} kg) =`)}</span>
        <input
          class="fuel-log-input"
          type="number"
          min="0.5"
          max="2000"
          step="0.5"
          .value=${String(kgInput)}
          @input=${(e: Event) => {
            const val = parseFloat((e.target as HTMLInputElement).value);
            if (Number.isFinite(val) && val > 0) {
              this._fuelInputKg = { ...this._fuelInputKg, [plant.id]: val };
              this._fuelInputBags = {
                ...this._fuelInputBags,
                [plant.id]: Math.round((val / bagWeight) * 10) / 10,
              };
            }
          }}
        />
        <span>kg</span>
        <button
          type="button"
          class="preset-btn"
          @click=${() => this._onLogRefill(plant.id, bagWeight, 1, filledFull)}
        >
          +1 ${this._t("worek", "bag")}
        </button>
        <button
          type="button"
          class="preset-btn"
          @click=${() => this._onLogRefill(plant.id, bagWeight * 2, 2, filledFull)}
        >
          +2 ${this._t("worki", "bags")}
        </button>
        <label class="refill-check">
          <input
            type="checkbox"
            .checked=${filledFull}
            @change=${(e: Event) => {
              this._fuelFilledFull = {
                ...this._fuelFilledFull,
                [plant.id]: (e.target as HTMLInputElement).checked,
              };
            }}
          />
          <span>${this._t("Do pełna (kalibruj)", "Full hopper (calibrate)")}</span>
        </label>
        <button
          type="button"
          class="preset-btn accent"
          @click=${() => this._onLogRefill(plant.id, kgInput, bagsInput, filledFull)}
        >
          + ${this._t("Zasypano opał", "Log refill")}
        </button>
      </div>

      <div class="maint-grid" style="margin-top: 10px">
        <!-- 1. Hopper / Refill -->
        <div class="maint-card ${live?.refill_needed ? "alert" : ""}">
          <div class="maint-head">
            <span class="maint-head-left">
              <ha-icon icon="mdi:silo"></ha-icon>
              ${this._t("Zasobnik (ubywa automatycznie w czasie)", "Hopper (auto-depletes over time)")}
            </span>
            <b>${formatNumber(remKg, this.hass, 1)} kg (${Math.round(hopperPct)}%)</b>
          </div>
          <div class="maint-bar">
            <i
              class=${live?.refill_needed ? "err" : hopperPct < 35 ? "warn" : ""}
              style="width: ${Math.max(4, Math.min(100, hopperPct))}%"
            ></i>
          </div>
          <div class="metric-sub">
            ${this._t("Auto-spalono od zasypu", "Auto-burned since refill")}:
            ${formatNumber(live?.fuel_since_refill_kg ?? 0, this.hass, 2)} kg
            ${
              live?.hours_until_refill != null
                ? ` · ~${formatNumber(live.hours_until_refill, this.hass, 1)} h`
                : ""
            }
            ${
              live?.total_refilled_bags
                ? ` · ${this._t("Wsypano łącznie", "Refilled total")}: ${formatNumber(live.total_refilled_bags, this.hass, 1)} ${this._t("wor.", "bags")}`
                : ""
            }
          </div>
          <div class="maint-actions">
            <button
              type="button"
              class="preset-btn accent"
              @click=${() => this._onMaintenance(plant.id, "refill")}
            >
              ${this._t("Zasypano zasobnik do pełna", "Hopper refilled to full")}
            </button>
          </div>
        </div>

        <!-- 2. Ash Container -->
        <div class="maint-card ${live?.ash_clean_needed ? "alert" : ""}">
          <div class="maint-head">
            <span class="maint-head-left">
              <ha-icon icon="mdi:delete-variant"></ha-icon>
              ${this._t("Popielnik (zbiera się ciągle podczas palenia)", "Ash Tray (accumulates continuously)")}
            </span>
            <b
              >${Math.round(ashPct)}% (~${formatNumber(live?.estimated_ash_kg ?? 0, this.hass, 2)}
              kg)</b
            >
          </div>
          <div class="maint-bar">
            <i
              class=${live?.ash_clean_needed ? "err" : ashPct >= 75 ? "warn" : ""}
              style="width: ${Math.max(2, Math.min(100, ashPct))}%"
            ></i>
          </div>
          <div class="metric-sub">
            ${this._t("Spalono od czyszczenia", "Burned since cleaning")}:
            ${formatNumber(live?.fuel_since_ash_clean_kg ?? 0, this.hass, 2)} /
            ${plant.ash_clean_interval_kg ?? 150} kg ·
            ${formatNumber(live?.days_since_ash_clean ?? 0, this.hass, 1)} ${this._t("dni", "days")}
          </div>
          <div class="maint-actions">
            <button
              type="button"
              class="preset-btn accent"
              @click=${() => this._onMaintenance(plant.id, "ash_cleaned")}
            >
              ${this._t("Popielnik opróżniony", "Ash tray emptied")}
            </button>
          </div>
        </div>

        <!-- 3. Chimney Cleaning -->
        <div class="maint-card ${live?.chimney_clean_needed ? "alert" : ""}">
          <div class="maint-head">
            <span class="maint-head-left">
              <ha-icon icon="mdi:chimney"></ha-icon>
              ${this._t("Czyszczenie komina", "Chimney Cleaning")}
            </span>
            <b>${Math.round(chimneyPct)}%</b>
          </div>
          <div class="maint-bar">
            <i
              class=${live?.chimney_clean_needed ? "err" : chimneyPct >= 80 ? "warn" : ""}
              style="width: ${Math.max(2, Math.min(100, chimneyPct))}%"
            ></i>
          </div>
          <div class="metric-sub">
            ${this._t("Spalono", "Burned")}:
            ${formatNumber(live?.fuel_since_chimney_clean_kg ?? 0, this.hass, 0)} /
            ${plant.chimney_clean_interval_kg ?? 1000} kg ·
            ${formatNumber(live?.days_since_chimney_clean ?? 0, this.hass, 0)} /
            ${plant.chimney_clean_interval_days ?? 90} ${this._t("dni", "days")}
          </div>
          <div class="maint-actions">
            <button
              type="button"
              class="preset-btn accent"
              @click=${() => this._onMaintenance(plant.id, "chimney_cleaned")}
            >
              ${this._t("Komin wyczyszczony", "Chimney cleaned")}
            </button>
          </div>
        </div>
      </div>
    `;
  }

  private _renderEditDialog(draft: HeatPlantConfig) {
    return html`<rs-edit-dialog
      open
      icon=${this._plantIcon(draft.plant_type)}
      .heading=${draft.name || this._t("Konfiguracja źródła ciepła", "Heat Source Configuration")}
      @rs-dialog-closed=${this._closeDialog}
    >
      ${this._renderSettingsBody(draft, false)}
    </rs-edit-dialog>`;
  }

  /** Advanced settings of a heat source (fuel, costs, electricity, maintenance, alarms). */
  private _renderSettingsBody(draft: HeatPlantConfig, inline: boolean) {
    const isSolidFuel =
      draft.fuel_type === "coal" || draft.fuel_type === "pellet" || draft.fuel_type === "wood";
    const chemKwh = (draft.calorific_value_mj_kg / 3.6).toFixed(2);
    const usableKwh = ((draft.calorific_value_mj_kg / 3.6) * (draft.efficiency_pct / 100)).toFixed(
      2,
    );
    const otherPlants = this.heatPlants.filter((p) => p.id !== draft.id);

    return html`
      <div class="dialog-body ${inline ? "inline" : ""}">
        <!-- Basic identity, type, priority & non-extinguishable protection -->
        <section class="group">
          <h4 class="group-title">
            ${this._t("Podstawowe informacje i współpraca źródeł", "General & Multi-Source Priority")}
          </h4>
          <div class="pair">
            <ha-textfield
              .label=${this._t("Nazwa źródła ciepła", "Heat source name")}
              .value=${draft.name}
              @input=${(e: Event) =>
                this._updateDraft({ name: (e.target as HTMLInputElement).value })}
            ></ha-textfield>

            <rs-number-field
              .label=${this._t("Priorytet źródła (1 = najwyższy, np. kominek)", "Source priority (1 = highest, e.g. fireplace)")}
              .min=${1}
              .max=${20}
              .step=${1}
              .value=${draft.priority ?? 1}
              @value-changed=${(e: CustomEvent<{ value: number }>) =>
                this._updateDraft({ priority: e.detail.value })}
            ></rs-number-field>
          </div>

          ${
            otherPlants.length > 0
              ? html`<rs-field
                  .label=${this._t(
                    "Źródło nadrzędne (np. podłogówka zasilana z pieca na ekogroszek)",
                    "Parent heat source (e.g. underfloor fed by main boiler)",
                  )}
                >
                  <select
                    class="parent-select"
                    .value=${draft.parent_plant_id ?? ""}
                    @change=${(e: Event) =>
                      this._updateDraft({ parent_plant_id: (e.target as HTMLSelectElement).value })}
                  >
                    <option value="">
                      ${this._t("Brak (niezależne źródło)", "None (independent)")}
                    </option>
                    ${otherPlants.map(
                      (p) =>
                        html`<option value=${p.id} ?selected=${draft.parent_plant_id === p.id}>
                          ${p.name}
                        </option>`,
                    )}
                  </select>
                </rs-field>`
              : nothing
          }

          <rs-list-row
            switch
            .heading=${this._t("Aktywne sterowanie tym źródłem", "Enable active control")}
            .checked=${draft.enabled}
            @toggle-changed=${(e: CustomEvent<boolean>) => this._updateDraft({ enabled: e.detail })}
          ></rs-list-row>

          <rs-list-row
            switch
            .heading=${this._t(
              "Nie można całkowicie wygasić (tryb podtrzymania ognia)",
              "Cannot be fully extinguished (fire-hold mode)",
            )}
            .secondary=${this._t(
              "Dla pieca na ekogroszek, kominka i kotłów stałopalnych — RoomMind nigdy nie wyłączy źródła na postoju, lecz przejdzie w bezpieczne podtrzymanie.",
              "For coal boilers, fireplaces, and wood boilers — RoomMind never sends OFF on idle, keeping a safe fire-hold temperature instead.",
            )}
            .checked=${draft.cannot_extinguish ?? false}
            @toggle-changed=${(e: CustomEvent<boolean>) =>
              this._updateDraft({
                cannot_extinguish: e.detail,
                off_mode: e.detail ? "temperature" : draft.off_mode,
              })}
          ></rs-list-row>

          <div class="pair">
            <rs-number-field
              .label=${this._t("Min. liczba pokoi do startu", "Min demanding rooms to start")}
              .min=${1}
              .max=${50}
              .step=${1}
              .value=${draft.min_rooms_demand}
              @value-changed=${(e: CustomEvent<{ value: number }>) =>
                this._updateDraft({ min_rooms_demand: e.detail.value })}
            ></rs-number-field>
            ${
              draft.cannot_extinguish
                ? html`<rs-number-field
                    .label=${this._t("Moc podtrzymania ognia (%)", "Fire-hold standby power (%)")}
                    suffix="%"
                    .min=${0}
                    .max=${50}
                    .step=${1}
                    .value=${draft.min_power_pct ?? 12}
                    @value-changed=${(e: CustomEvent<{ value: number }>) =>
                      this._updateDraft({ min_power_pct: e.detail.value })}
                  ></rs-number-field>`
                : nothing
            }
          </div>
        </section>

        <!-- Main Heat Source Entity & Supply Target -->
        <!-- Main Heat Source Entity & Supply Target -->
        <section class="group">
          <h4 class="group-title">
            ${this._t(
              "Sterowanie źródłem ciepła i nastawy temperatur",
              "Heat Source Control & Temperature Setpoints",
            )}
          </h4>
          <rs-field
            .label=${this._t("Tryb pracy pieca (Zima / Lato / Auto)", "Boiler operating mode")}
          >
            <rs-segmented
              wrap
              .label=${this._t("Tryb pracy", "Boiler mode")}
              .options=${[
                { value: "auto", label: this._t("Auto", "Auto") },
                { value: "heating", label: this._t("Zima / Grzanie", "Winter / Heating") },
                {
                  value: "summer_dhw_only",
                  label: this._t("Lato (tylko CWU)", "Summer (DHW only)"),
                },
                { value: "hold", label: this._t("Podtrzymanie", "Hold") },
              ]}
              .value=${draft.boiler_mode ?? "auto"}
              @value-changed=${(e: CustomEvent<{ value: string }>) =>
                this._updateDraft({ boiler_mode: e.detail.value as BoilerMode })}
            ></rs-segmented>
          </rs-field>
          <ha-entity-picker
            .hass=${this.hass}
            .entityFilter=${this._ef("any")}
            .includeDomains=${["climate", "water_heater", "switch", "input_boolean", "fan"]}
            .label=${this._t(
              "Encja sterująca źródłem (climate, water_heater, switch, fan)",
              "Source control entity (climate, water_heater, switch, fan)",
            )}
            .value=${draft.source_entity}
            @value-changed=${(e: CustomEvent) =>
              this._updateDraft({ source_entity: (e.detail?.value as string) ?? "" })}
          ></ha-entity-picker>
          <div class="pair">
            <ha-entity-picker
              .hass=${this.hass}
              .entityFilter=${this._ef("temperature")}
              .includeDomains=${["number", "input_number", "climate", "water_heater"]}
              .label=${this._t("Encja zadanej temp. kotła (zapis do pieca)", "Boiler target temp entity (writable)")}
              .value=${draft.boiler_target_temp_entity ?? ""}
              @value-changed=${(e: CustomEvent) =>
                this._updateDraft({ boiler_target_temp_entity: (e.detail?.value as string) ?? "" })}
            ></ha-entity-picker>
            <ha-entity-picker
              .hass=${this.hass}
              .entityFilter=${this._ef("temperature")}
              .includeDomains=${["number", "input_number", "water_heater", "climate"]}
              .label=${this._t("Encja zadanej temp. CWU (zapis do pieca)", "DHW target temp entity (writable)")}
              .value=${draft.dhw_target_temp_entity ?? ""}
              @value-changed=${(e: CustomEvent) =>
                this._updateDraft({ dhw_target_temp_entity: (e.detail?.value as string) ?? "" })}
            ></ha-entity-picker>
          </div>
          <div class="pair">
            <rs-number-field
              .label=${this._t("Zadana temp. zasilania (grzanie)", "Target supply temp (heating)")}
              suffix="°C"
              .min=${20}
              .max=${90}
              .step=${1}
              .value=${draft.target_supply_temp}
              @value-changed=${(e: CustomEvent<{ value: number }>) =>
                this._updateDraft({ target_supply_temp: e.detail.value })}
            ></rs-number-field>
            <rs-number-field
              .label=${this._t(
                draft.cannot_extinguish
                  ? "Temp. zasilania w podtrzymaniu ognia"
                  : "Temp. zasilania w czuwaniu",
                draft.cannot_extinguish ? "Fire-hold supply temp" : "Idle supply temp",
              )}
              suffix="°C"
              .min=${15}
              .max=${75}
              .step=${1}
              .value=${draft.idle_supply_temp}
              @value-changed=${(e: CustomEvent<{ value: number }>) =>
                this._updateDraft({ idle_supply_temp: e.detail.value })}
            ></rs-number-field>
          </div>
        </section>

        <!-- Fuel, kg Counting, Feeder Screw & Costs -->
        <section class="group">
          <h4 class="group-title">
            ${this._t(
              "Paliwo, liczenie spalonego opału (kg) i koszty energii",
              "Fuel, Burned Fuel Counting (kg) & Energy Costs",
            )}
          </h4>
          ${
            isSolidFuel
              ? html`<div class="pair">
                  <ha-entity-picker
                    .hass=${this.hass}
                    .entityFilter=${this._ef("fuel")}
                    .includeDomains=${["sensor", "input_number"]}
                    .label=${this._t("Czujnik spalania dobowego (kg/24h)", "Daily fuel burn sensor (kg/24h)")}
                    .value=${draft.daily_fuel_sensor ?? ""}
                    @value-changed=${(e: CustomEvent) =>
                      this._updateDraft({ daily_fuel_sensor: (e.detail?.value as string) ?? "" })}
                  ></ha-entity-picker>
                  <rs-number-field
                    .label=${this._t("Waga 1 worka opału (do szybkich zasypów)", "Weight per fuel bag")}
                    suffix="kg"
                    .min=${5}
                    .max=${100}
                    .step=${1}
                    .value=${draft.bag_weight_kg ?? 25}
                    @value-changed=${(e: CustomEvent<{ value: number }>) =>
                      this._updateDraft({ bag_weight_kg: e.detail.value })}
                  ></rs-number-field>
                </div>`
              : nothing
          }
          <rs-field .label=${this._t("Rodzaj paliwa / energii", "Fuel / energy type")}>
            <rs-segmented
              wrap
              .label=${this._t("Rodzaj paliwa", "Fuel type")}
              .options=${[
                { value: "coal", label: this._t("Węgiel / Ekogroszek", "Coal / Pea coal") },
                { value: "pellet", label: this._t("Pellet", "Pellet") },
                { value: "wood", label: this._t("Drewno", "Firewood") },
                { value: "gas", label: this._t("Gaz", "Natural Gas") },
                { value: "oil", label: this._t("Olej opałowy", "Heating oil") },
                { value: "electricity", label: this._t("Energia elektr.", "Electricity") },
              ]}
              .value=${draft.fuel_type}
              @value-changed=${(e: CustomEvent<{ value: string }>) =>
                this._updateDraft({ fuel_type: e.detail.value as FuelType })}
            ></rs-segmented>
          </rs-field>

          ${
            isSolidFuel
              ? html`
                  <div>
                    <div class="metric-label">
                      ${this._t("Szybki wybór kaloryczności opału:", "Quick fuel calorific presets:")}
                    </div>
                    <div class="preset-bar">
                      ${COAL_AND_FUEL_PRESETS.map(
                        (p) => html`
                          <button
                            type="button"
                            class="preset-btn"
                            @click=${() =>
                              this._updateDraft({
                                fuel_type: p.fuelType,
                                calorific_value_mj_kg: p.mjKg,
                                efficiency_pct: p.efficiency,
                                ash_content_pct: p.ashPct,
                              })}
                          >
                            ${this._t(p.labelPl, p.labelEn)}
                          </button>
                        `,
                      )}
                    </div>
                  </div>
                  <div class="pair">
                    <rs-number-field
                      .label=${this._t("Kaloryczność opału", "Fuel calorific value")}
                      suffix="MJ/kg"
                      .min=${5}
                      .max=${40}
                      .step=${0.5}
                      .value=${draft.calorific_value_mj_kg}
                      @value-changed=${(e: CustomEvent<{ value: number }>) =>
                        this._updateDraft({ calorific_value_mj_kg: e.detail.value })}
                    ></rs-number-field>
                    <rs-number-field
                      .label=${this._t("Sprawność kotła / kominka", "Boiler / fireplace efficiency")}
                      suffix="%"
                      .min=${30}
                      .max=${105}
                      .step=${1}
                      .value=${draft.efficiency_pct}
                      @value-changed=${(e: CustomEvent<{ value: number }>) =>
                        this._updateDraft({ efficiency_pct: e.detail.value })}
                    ></rs-number-field>
                  </div>
                  <p class="note">
                    ${this._t(
                      `1 kg opału (${draft.calorific_value_mj_kg} MJ/kg) = ${chemKwh} kWh energii chemicznej → ${usableKwh} kWh ciepła użytecznego.`,
                      `1 kg of fuel (${draft.calorific_value_mj_kg} MJ/kg) = ${chemKwh} kWh chemical → ${usableKwh} kWh usable heat.`,
                    )}
                  </p>
                  <div class="pair">
                    <ha-entity-picker
                      .hass=${this.hass}
                      .entityFilter=${this._ef("onoff")}
                      .includeDomains=${["switch", "binary_sensor", "input_boolean"]}
                      .label=${this._t("Podajnik ślimakowy (opcjonalnie — dokładne kg)", "Feeder / auger entity (exact kg)")}
                      .value=${draft.feeder_entity ?? ""}
                      @value-changed=${(e: CustomEvent) =>
                        this._updateDraft({ feeder_entity: (e.detail?.value as string) ?? "" })}
                    ></ha-entity-picker>
                    <rs-number-field
                      .label=${this._t("Wydajność podajnika", "Feeder throughput")}
                      suffix="kg/h"
                      .min=${0.5}
                      .max=${100}
                      .step=${0.5}
                      .value=${draft.feeder_kg_per_hour ?? 12}
                      @value-changed=${(e: CustomEvent<{ value: number }>) =>
                        this._updateDraft({ feeder_kg_per_hour: e.detail.value })}
                    ></rs-number-field>
                  </div>
                `
              : draft.fuel_type === "gas"
                ? html`<div class="pair">
                    <rs-number-field
                      .label=${this._t("Kaloryczność gazu", "Gas calorific value")}
                      suffix="kWh/m³"
                      .min=${5}
                      .max=${15}
                      .step=${0.1}
                      .value=${draft.calorific_value_kwh_m3}
                      @value-changed=${(e: CustomEvent<{ value: number }>) =>
                        this._updateDraft({ calorific_value_kwh_m3: e.detail.value })}
                    ></rs-number-field>
                    <rs-number-field
                      .label=${this._t("Sprawność kotła gazowego", "Gas boiler efficiency")}
                      suffix="%"
                      .min=${50}
                      .max=${109}
                      .step=${1}
                      .value=${draft.efficiency_pct}
                      @value-changed=${(e: CustomEvent<{ value: number }>) =>
                        this._updateDraft({ efficiency_pct: e.detail.value })}
                    ></rs-number-field>
                  </div>`
                : draft.fuel_type === "oil"
                  ? html`<div class="pair">
                      <rs-number-field
                        .label=${this._t("Kaloryczność oleju", "Oil calorific value")}
                        suffix="kWh/l"
                        .min=${8}
                        .max=${12}
                        .step=${0.1}
                        .value=${draft.calorific_value_kwh_l ?? 10}
                        @value-changed=${(e: CustomEvent<{ value: number }>) =>
                          this._updateDraft({ calorific_value_kwh_l: e.detail.value })}
                      ></rs-number-field>
                      <rs-number-field
                        .label=${this._t("Sprawność kotła olejowego", "Oil boiler efficiency")}
                        suffix="%"
                        .min=${50}
                        .max=${105}
                        .step=${1}
                        .value=${draft.efficiency_pct}
                        @value-changed=${(e: CustomEvent<{ value: number }>) =>
                          this._updateDraft({ efficiency_pct: e.detail.value })}
                      ></rs-number-field>
                    </div>`
                  : draft.fuel_type === "electricity" && draft.plant_type !== "heat_pump"
                    ? html`<rs-number-field
                        .label=${this._t("Sprawność kotła elektrycznego", "Electric boiler efficiency")}
                        suffix="%"
                        .min=${80}
                        .max=${100}
                        .step=${1}
                        .value=${draft.efficiency_pct}
                        @value-changed=${(e: CustomEvent<{ value: number }>) =>
                          this._updateDraft({ efficiency_pct: e.detail.value })}
                      ></rs-number-field>`
                    : draft.plant_type === "heat_pump"
                      ? html`<rs-number-field
                          .label=${this._t("Średni współczynnik COP pompy ciepła", "Average Heat Pump COP")}
                          .min=${1.0}
                          .max=${8.0}
                          .step=${0.1}
                          .value=${draft.cop}
                          @value-changed=${(e: CustomEvent<{ value: number }>) =>
                            this._updateDraft({ cop: e.detail.value })}
                        ></rs-number-field>`
                      : nothing
          }

          <div class="pair">
            <rs-number-field
              .label=${this._t("Moc nominalna grzewcza", "Nominal heating power")}
              suffix="kW"
              .min=${0.5}
              .max=${200}
              .step=${0.5}
              .value=${draft.nominal_power_kw}
              @value-changed=${(e: CustomEvent<{ value: number }>) =>
                this._updateDraft({ nominal_power_kw: e.detail.value })}
            ></rs-number-field>
            <rs-number-field
              .label=${
                isSolidFuel
                  ? this._t(
                      "Cena za tonę (lub za 1 kg gdy ≤ 20)",
                      "Price per ton (or per kg if ≤ 20)",
                    )
                  : draft.fuel_type === "gas"
                    ? this._t("Cena za 1 m³ gazu", "Price per 1 m³ of gas")
                    : draft.fuel_type === "oil"
                      ? this._t("Cena za 1 litr oleju", "Price per litre of oil")
                      : this._t(
                          "Cena za 1 kWh energii (0 = z encji ceny prądu)",
                          "Price per kWh (0 = from the price entity)",
                        )
              }
              .suffix=${draft.currency}
              .min=${0}
              .max=${10000}
              .step=${isSolidFuel ? 10 : 0.05}
              .value=${draft.fuel_price}
              @value-changed=${(e: CustomEvent<{ value: number }>) =>
                this._updateDraft({ fuel_price: e.detail.value })}
            ></rs-number-field>
          </div>

          <div class="pair">
            <ha-entity-picker
              .hass=${this.hass}
              .includeDomains=${["sensor", "input_number"]}
              .entityFilter=${this._ef("energy")}
              .label=${
                draft.fuel_type === "electricity"
                  ? this._t(
                      "Licznik energii źródła (Wh/kWh) lub moc (W/kW)",
                      "Source energy meter (Wh/kWh) or power (W/kW)",
                    )
                  : this._t(
                      "Moc cieplna (kW) lub energia cieplna (kWh) – opcjonalnie",
                      "Heat output (kW) or heat energy (kWh) – optional",
                    )
              }
              .value=${draft.energy_sensor}
              @value-changed=${(e: CustomEvent) =>
                this._updateDraft({ energy_sensor: (e.detail?.value as string) ?? "" })}
            ></ha-entity-picker>
            <ha-entity-picker
              .hass=${this.hass}
              .includeDomains=${["sensor", "input_number"]}
              .entityFilter=${this._ef(draft.fuel_type === "gas" ? "gas" : draft.fuel_type === "oil" ? "oil" : "fuel")}
              .label=${
                draft.fuel_type === "gas"
                  ? this._t("Licznik gazu (m³, l lub kWh)", "Gas meter (m³, l or kWh)")
                  : draft.fuel_type === "oil"
                    ? this._t("Licznik oleju (l lub m³)", "Oil meter (l or m³)")
                    : this._t(
                        "Licznik spalonego opału (kg / g / t)",
                        "Burned fuel meter (kg / g / t)",
                      )
              }
              .value=${draft.fuel_consumption_sensor}
              @value-changed=${(e: CustomEvent) =>
                this._updateDraft({ fuel_consumption_sensor: (e.detail?.value as string) ?? "" })}
            ></ha-entity-picker>
          </div>
        </section>

        <!-- Electricity: electric DHW tank / heater and the boiler room's own consumption -->
        <section class="group">
          <h4 class="group-title">
            ${this._t("Prąd: bojler elektryczny, grzałki i kotłownia", "Electricity: electric tank, heaters and boiler room")}
          </h4>
          <div class="pair">
            <rs-number-field
              .label=${this._t("Cena prądu (0 = z encji ceny / ceny paliwa)", "Electricity price (0 = price entity / fuel price)")}
              .suffix=${`${draft.currency}/kWh`}
              .min=${0}
              .max=${20}
              .step=${0.01}
              .value=${draft.electricity_price ?? 0}
              @value-changed=${(e: CustomEvent<{ value: number }>) =>
                this._updateDraft({ electricity_price: e.detail.value })}
            ></rs-number-field>
            <ha-entity-picker
              .hass=${this.hass}
              .includeDomains=${["sensor"]}
              .entityFilter=${this._ef("energy")}
              .label=${this._t("Prąd kotłowni: pompy, sterownik, podajnik (kWh lub W)", "Boiler room electricity: pumps, controller (kWh or W)")}
              .value=${draft.aux_energy_sensor ?? ""}
              @value-changed=${(e: CustomEvent) =>
                this._updateDraft({ aux_energy_sensor: (e.detail?.value as string) ?? "" })}
            ></ha-entity-picker>
          </div>
          <div class="pair">
            <ha-entity-picker
              .hass=${this.hass}
              .includeDomains=${["switch", "input_boolean", "water_heater", "binary_sensor", "climate"]}
              .entityFilter=${this._ef("onoff")}
              .label=${this._t("Bojler elektryczny / grzałka CWU (wł./wył.)", "Electric water heater / DHW heater (on/off)")}
              .value=${draft.dhw_electric_entity ?? ""}
              @value-changed=${(e: CustomEvent) =>
                this._updateDraft({ dhw_electric_entity: (e.detail?.value as string) ?? "" })}
            ></ha-entity-picker>
            <rs-number-field
              .label=${this._t("Moc grzałki (gdy brak licznika)", "Heater power (without a meter)")}
              suffix="kW"
              .min=${0}
              .max=${30}
              .step=${0.1}
              .value=${draft.dhw_electric_power_kw ?? 2}
              @value-changed=${(e: CustomEvent<{ value: number }>) =>
                this._updateDraft({ dhw_electric_power_kw: e.detail.value })}
            ></rs-number-field>
          </div>
          <ha-entity-picker
            .hass=${this.hass}
            .includeDomains=${["sensor"]}
            .entityFilter=${this._ef("energy")}
            .label=${this._t("Licznik bojlera / grzałki (kWh) lub moc (W) – opcjonalnie", "Water heater meter (kWh) or power (W) – optional")}
            .value=${draft.dhw_electric_energy_sensor ?? ""}
            @value-changed=${(e: CustomEvent) =>
              this._updateDraft({ dhw_electric_energy_sensor: (e.detail?.value as string) ?? "" })}
          ></ha-entity-picker>
          <p class="note">
            ${this._t(
              "Bez licznika zużycie bojlera liczy się z czasu pracy grzałki × jej moc. Koszty prądu doliczają się do kosztu całkowitego kotłowni.",
              "Without a meter the water heater's use is its run time × its power. Electricity costs are added to the boiler room's total cost.",
            )}
          </p>
        </section>

        <!-- Maintenance & Notifications (Refill, Ash Tray, Chimney Cleaning) -->
        ${
          isSolidFuel
            ? html`<section class="group">
                <h4 class="group-title">
                  ${this._t(
                    "Powiadomienia: Dołożenie opału, Popielnik i Czyszczenie komina",
                    "Maintenance Notifications: Refill, Ash Tray & Chimney Cleaning",
                  )}
                </h4>
                <div class="pair">
                  <rs-number-field
                    .label=${this._t("Pojemność zasobnika / załadunku", "Hopper / load capacity")}
                    suffix="kg"
                    .min=${1}
                    .max=${5000}
                    .step=${5}
                    .value=${draft.hopper_capacity_kg ?? 100}
                    @value-changed=${(e: CustomEvent<{ value: number }>) =>
                      this._updateDraft({ hopper_capacity_kg: e.detail.value })}
                  ></rs-number-field>
                  <rs-number-field
                    .label=${this._t("Zawartość popiołu w opale", "Fuel ash content")}
                    suffix="%"
                    .min=${0}
                    .max=${40}
                    .step=${0.5}
                    .value=${draft.ash_content_pct ?? 7}
                    @value-changed=${(e: CustomEvent<{ value: number }>) =>
                      this._updateDraft({ ash_content_pct: e.detail.value })}
                  ></rs-number-field>
                </div>
                <ha-entity-picker
                  .hass=${this.hass}
                  .entityFilter=${this._ef("percent")}
                  .includeDomains=${["sensor", "input_number"]}
                  .label=${this._t("Opcjonalny czujnik poziomu opału w zasobniku (% lub kg)", "Optional hopper level sensor (% or kg)")}
                  .value=${draft.hopper_level_sensor ?? ""}
                  @value-changed=${(e: CustomEvent) =>
                    this._updateDraft({ hopper_level_sensor: (e.detail?.value as string) ?? "" })}
                ></ha-entity-picker>

                <rs-list-row
                  switch
                  .heading=${this._t("Powiadomienie o dołożeniu opału do pieca", "Refuel / top-up notification")}
                  .checked=${draft.notify_refill_enabled ?? false}
                  @toggle-changed=${(e: CustomEvent<boolean>) =>
                    this._updateDraft({ notify_refill_enabled: e.detail })}
                ></rs-list-row>
                <div class="pair">
                  <rs-number-field
                    .label=${this._t("Alert gdy pozostało mniej niż (kg)", "Alert below remaining (kg)")}
                    suffix="kg"
                    .min=${0}
                    .max=${1000}
                    .step=${1}
                    .value=${draft.refill_alert_kg ?? 20}
                    @value-changed=${(e: CustomEvent<{ value: number }>) =>
                      this._updateDraft({ refill_alert_kg: e.detail.value })}
                  ></rs-number-field>
                  <rs-number-field
                    .label=${this._t("Alert gdy poziom zasobnika ≤ (%)", "Alert below hopper level (%)")}
                    suffix="%"
                    .min=${0}
                    .max=${100}
                    .step=${5}
                    .value=${draft.refill_alert_pct ?? 20}
                    @value-changed=${(e: CustomEvent<{ value: number }>) =>
                      this._updateDraft({ refill_alert_pct: e.detail.value })}
                  ></rs-number-field>
                </div>

                <rs-list-row
                  switch
                  .heading=${this._t("Powiadomienie o posprzątaniu zbiornika na popiół", "Ash container emptying notification")}
                  .checked=${draft.notify_ash_enabled ?? false}
                  @toggle-changed=${(e: CustomEvent<boolean>) =>
                    this._updateDraft({ notify_ash_enabled: e.detail })}
                ></rs-list-row>
                <div class="pair">
                  <rs-number-field
                    .label=${this._t("Interwał popielnika (kg spalonego opału)", "Ash interval (kg burned)")}
                    suffix="kg"
                    .min=${0}
                    .max=${5000}
                    .step=${10}
                    .value=${draft.ash_clean_interval_kg ?? 150}
                    @value-changed=${(e: CustomEvent<{ value: number }>) =>
                      this._updateDraft({ ash_clean_interval_kg: e.detail.value })}
                  ></rs-number-field>
                  <rs-number-field
                    .label=${this._t("Interwał popielnika (dni, 0 = wył.)", "Ash interval (days, 0 = off)")}
                    .suffix=${this._t("dni", "d")}
                    .min=${0}
                    .max=${365}
                    .step=${1}
                    .value=${draft.ash_clean_interval_days ?? 7}
                    @value-changed=${(e: CustomEvent<{ value: number }>) =>
                      this._updateDraft({ ash_clean_interval_days: e.detail.value })}
                  ></rs-number-field>
                </div>

                <rs-list-row
                  switch
                  .heading=${this._t("Powiadomienie o czyszczeniu komina", "Chimney cleaning notification")}
                  .checked=${draft.notify_chimney_enabled ?? false}
                  @toggle-changed=${(e: CustomEvent<boolean>) =>
                    this._updateDraft({ notify_chimney_enabled: e.detail })}
                ></rs-list-row>
                <div class="pair">
                  <rs-number-field
                    .label=${this._t("Interwał komina (kg spalonego opału)", "Chimney interval (kg burned)")}
                    suffix="kg"
                    .min=${0}
                    .max=${20000}
                    .step=${50}
                    .value=${draft.chimney_clean_interval_kg ?? 1000}
                    @value-changed=${(e: CustomEvent<{ value: number }>) =>
                      this._updateDraft({ chimney_clean_interval_kg: e.detail.value })}
                  ></rs-number-field>
                  <rs-number-field
                    .label=${this._t("Interwał komina (dni, np. 90)", "Chimney interval (days, e.g. 90)")}
                    .suffix=${this._t("dni", "d")}
                    .min=${0}
                    .max=${365}
                    .step=${5}
                    .value=${draft.chimney_clean_interval_days ?? 90}
                    @value-changed=${(e: CustomEvent<{ value: number }>) =>
                      this._updateDraft({ chimney_clean_interval_days: e.detail.value })}
                  ></rs-number-field>
                </div>
              </section>`
            : nothing
        }

        <!-- Radiator Temperature Sensors (Pipe / Distribution Heat Loss) -->
        <section class="group">
          <h4 class="group-title">
            ${this._t(
              "Czujniki na kaloryferach — pomiar strat ciepła (piec → odbiór)",
              "Radiator Temperature Sensors — Pipe Heat Loss (Boiler → Delivery)",
            )}
          </h4>
          <p class="note">
            ${this._t(
              "Dodaj czujniki temperatury zamontowane na grzejnikach/kaloryferach, aby obliczać spadek temperatury ΔT po drodze, stratę w % i kW oraz koszt ciepła traconego na rurach (widoczne w zakładce Analityka → Piec / Kotłownia).",
              "Attach temperature sensors placed on radiators to measure pipe ΔT drop, % and kW heat loss, and wasted fuel cost between boiler and emitters (displayed in Analytics → Boiler).",
            )}
          </p>
          ${
            (draft.radiator_sensors?.length ?? 0) > 0
              ? html`<div class="rad-sensor-list">
                  ${(draft.radiator_sensors ?? []).map(
                    (rs, idx) => html`
                      <div class="rad-sensor-row">
                        <div class="rad-sensor-meta">
                          <strong>${rs.name || this._entityFriendlyName(rs.entity_id)}</strong>
                          <small>
                            ${rs.entity_id}
                            ${rs.return_entity_id ? ` · ${this._t("powrót", "return")}: ${rs.return_entity_id}` : ""}
                            ${rs.pipe_length_m ? ` · ${rs.pipe_length_m} m` : ""}
                          </small>
                        </div>
                        <rs-icon-button
                          icon="mdi:close"
                          .label=${this._t("Usuń czujnik", "Remove sensor")}
                          @click=${() => this._removeRadiatorSensor(idx)}
                        ></rs-icon-button>
                      </div>
                    `,
                  )}
                </div>`
              : nothing
          }
          <div class="rad-add-box">
            <div class="pair">
              <ha-entity-picker
                .hass=${this.hass}
                .includeDomains=${["sensor", "input_number"]}
                .label=${this._t("Czujnik zasilania na kaloryferze", "Radiator supply temp sensor")}
                .value=${this._newRadSensor}
                @value-changed=${(e: CustomEvent) => {
                  this._newRadSensor = (e.detail?.value as string) ?? "";
                }}
              ></ha-entity-picker>
              <ha-entity-picker
                .hass=${this.hass}
                .includeDomains=${["sensor", "input_number"]}
                .label=${this._t("Czujnik powrotu grzejnika (opcjonalnie)", "Radiator return sensor (optional)")}
                .value=${this._newRadReturnSensor}
                @value-changed=${(e: CustomEvent) => {
                  this._newRadReturnSensor = (e.detail?.value as string) ?? "";
                }}
              ></ha-entity-picker>
            </div>
            <div class="pair">
              <ha-textfield
                .label=${this._t("Nazwa kaloryfera (np. Salon okno)", "Radiator name (e.g. Living room)")}
                .value=${this._newRadName}
                @input=${(e: Event) => {
                  this._newRadName = (e.target as HTMLInputElement).value;
                }}
              ></ha-textfield>
              <rs-number-field
                .label=${this._t("Długość rur od pieca (m)", "Pipe run length from boiler (m)")}
                suffix="m"
                .min=${0}
                .max=${200}
                .step=${1}
                .value=${this._newRadPipeLen}
                @value-changed=${(e: CustomEvent<{ value: number }>) => {
                  this._newRadPipeLen = e.detail.value;
                }}
              ></rs-number-field>
            </div>
            <div>
              <button
                type="button"
                class="preset-btn accent"
                ?disabled=${!this._newRadSensor}
                @click=${() => this._addRadiatorSensor()}
              >
                + ${this._t("Dodaj czujnik na kaloryferze", "Add radiator sensor")}
              </button>
            </div>
          </div>
        </section>

        <!-- Safety Warnings & Notifications -->
        <section class="group">
          <h4 class="group-title">
            ${this._t(
              "Ostrzeżenia bezpieczeństwa i powiadomienia pieca",
              "Boiler Safety Warnings & Notifications",
            )}
          </h4>
          <rs-list-row
            switch
            .heading=${this._t(
              "Wysyłaj powiadomienia HA przy ostrzeżeniach (przegrzanie, podajnik, spaliny, wygaszenie, straty)",
              "Send HA notifications on warnings (overheat, burn-back, flue, fire-out, pipe loss)",
            )}
            .checked=${draft.notify_warnings_enabled ?? true}
            @toggle-changed=${(e: CustomEvent<boolean>) =>
              this._updateDraft({ notify_warnings_enabled: e.detail })}
          ></rs-list-row>
          <div class="pair">
            <rs-number-field
              .label=${this._t("Alarm temp. podajnika (cofnięcie żaru)", "Feeder burn-back alarm temp")}
              suffix="°C"
              .min=${35}
              .max=${95}
              .step=${1}
              .value=${draft.feeder_max_temp ?? 60}
              @value-changed=${(e: CustomEvent<{ value: number }>) =>
                this._updateDraft({ feeder_max_temp: e.detail.value })}
            ></rs-number-field>
            <rs-number-field
              .label=${this._t("Alarm wysokiej temp. spalin", "High flue temp alarm")}
              suffix="°C"
              .min=${100}
              .max=${450}
              .step=${5}
              .value=${draft.flue_max_temp ?? 220}
              @value-changed=${(e: CustomEvent<{ value: number }>) =>
                this._updateDraft({ flue_max_temp: e.detail.value })}
            ></rs-number-field>
            <rs-number-field
              .label=${this._t("Ostrzeżenie zimnego powrotu (ochrona korozji)", "Cold return warning threshold")}
              suffix="°C"
              .min=${20}
              .max=${65}
              .step=${1}
              .value=${draft.return_min_temp ?? 45}
              @value-changed=${(e: CustomEvent<{ value: number }>) =>
                this._updateDraft({ return_min_temp: e.detail.value })}
            ></rs-number-field>
            <rs-number-field
              .label=${this._t("Alarm wygaszenia / niskiej temp. kotła", "Fire-out / low boiler temp alert")}
              suffix="°C"
              .min=${15}
              .max=${55}
              .step=${1}
              .value=${draft.min_boiler_temp_alert ?? 35}
              @value-changed=${(e: CustomEvent<{ value: number }>) =>
                this._updateDraft({ min_boiler_temp_alert: e.detail.value })}
            ></rs-number-field>
            <rs-number-field
              .label=${this._t("Ostrzeżenie wysokich strat przesyłu (%)", "High pipe heat loss warning (%)")}
              suffix="%"
              .min=${5}
              .max=${60}
              .step=${1}
              .value=${draft.distribution_loss_alert_pct ?? 20}
              @value-changed=${(e: CustomEvent<{ value: number }>) =>
                this._updateDraft({ distribution_loss_alert_pct: e.detail.value })}
            ></rs-number-field>
          </div>
        </section>

        <div class="footer-actions">
          <rs-confirm-button
            destructive
            icon="mdi:delete-outline"
            .label=${this._t("Usuń źródło ciepła", "Delete heat source")}
            .confirmMessage=${this._t(
              `Czy na pewno usunąć "${draft.name}"?`,
              `Delete "${draft.name}"?`,
            )}
            @confirmed=${() => this._onDeletePlant(draft.id)}
          ></rs-confirm-button>
          ${inline ? nothing : html`<ha-button @click=${this._closeDialog}>${this._t("Gotowe", "Done")}</ha-button>`}
        </div>
      </div>
    `;
  }

  private _entityFriendlyName(entityId: string): string {
    return (
      (this.hass.states[entityId]?.attributes?.friendly_name as string | undefined) || entityId
    );
  }

  private _renderQuiz() {
    const plant = this._quiz?.plantId
      ? this.heatPlants.find((p) => p.id === this._quiz!.plantId)
      : undefined;
    const previous = plant ? normalizeSchematic(plant.schematic, plant) : undefined;
    const answers = previous
      ? loadAnswers(previous.quiz, previous.body)
      : loadAnswers(this._lastQuizAnswers());
    return html`<rs-setup-quiz
      .hass=${this.hass}
      .answers=${answers}
      .plant=${plant}
      .previous=${previous}
      ?rerun=${!!plant}
      @quiz-cancel=${() => (this._quiz = null)}
      @quiz-skip=${() => {
        this._quiz = null;
        this._addOpen = true;
      }}
      @quiz-done=${(e: CustomEvent<{ answers: QuizAnswers }>) => this._onQuizDone(e.detail.answers, plant)}
    ></rs-setup-quiz>`;
  }

  /** Answers already given for another source: a new one starts from them. */
  private _lastQuizAnswers(): unknown {
    for (const p of this.heatPlants) {
      const q = (p.schematic as { quiz?: unknown } | undefined)?.quiz;
      if (q) return q;
    }
    return undefined;
  }

  private _onQuizDone(answers: QuizAnswers, plant?: HeatPlantConfig) {
    this._quiz = null;
    if (plant) {
      const schematic = quizToSchematic(answers, normalizeSchematic(plant.schematic, plant));
      this._onSchematicSave(plant.id, {
        ...quizToPlant(answers),
        schematic: schematic as unknown as Record<string, unknown>,
      });
      return;
    }
    const plantPatch = quizToPlant(answers);
    this._onAddPlant(
      plantPatch.plant_type,
      quizToSchematic(answers) as unknown as Record<string, unknown>,
      plantPatch,
    );
  }

  /** Create the source from the chooser: a ready layout, or an empty drawing of one boiler. */
  private _createSource(presetId: string | null) {
    const preset = presetId ? SCHEMATIC_PRESETS.find((p) => p.id === presetId) : undefined;
    const schematic = preset
      ? applyPreset(normalizeSchematic({ body: preset.value.body ?? this._addBody }), preset)
      : emptySchematic(this._addBody);
    this._addOpen = false;
    this._onAddPlant(
      plantTypeForBody(schematic.body),
      schematic as unknown as Record<string, unknown>,
      undefined,
      !preset,
    );
  }

  private _renderAddChooser() {
    const bodies: Array<[BoilerBody, string]> = [
      ["pellet", this._t("kocioł na pellet", "pellet boiler")],
      ["retort", this._t("retortowy / ekogroszek", "retort / pea coal")],
      ["manual", this._t("zasypowy (drewno/węgiel)", "manual-fed (wood/coal)")],
      ["gas", this._t("gazowy", "gas")],
      ["oil", this._t("olejowy", "oil")],
      ["electric", this._t("elektryczny", "electric")],
      ["heat_pump", this._t("pompa ciepła", "heat pump")],
      ["fireplace", this._t("kominek z płaszczem", "water-jacket fireplace")],
    ];
    return html`<rs-edit-dialog
      open
      icon="mdi:water-boiler"
      .heading=${this._t("Nowe źródło ciepła", "New heat source")}
      @rs-dialog-closed=${() => (this._addOpen = false)}
    >
      <div class="dialog-body chooser">
        <p class="note">
          ${this._t(
            "Wybierz gotowy układ podobny do Twojej kotłowni albo zacznij od pustego schematu i dodawaj elementy po kolei.",
            "Pick a ready layout close to your boiler room, or start from an empty schematic and add the parts one by one.",
          )}
        </p>
        <div class="chooser-grid">
          <div class="chooser-card empty">
            <ha-icon icon="mdi:vector-square-plus"></ha-icon>
            <strong
              >${this._t("Pusty schemat – zacznij od zera", "Empty schematic – start from scratch")}</strong
            >
            <span
              >${this._t("Sam kocioł po lewej; resztę dodajesz przyciskami „+”.", "Only the boiler on the left; add the rest with the “+” buttons.")}</span
            >
            <label class="chooser-type">
              ${this._t("Typ kotła", "Boiler type")}
              <select
                .value=${this._addBody}
                @change=${(e: Event) => (this._addBody = (e.target as HTMLSelectElement).value as BoilerBody)}
              >
                ${bodies.map(([v, l]) => html`<option value=${v} ?selected=${v === this._addBody}>${l}</option>`)}
              </select>
            </label>
            <button
              type="button"
              class="quick-add-btn primary"
              @click=${() => this._createSource(null)}
            >
              <ha-icon icon="mdi:arrow-right"></ha-icon
              >${this._t("Zacznij od zera", "Start from scratch")}
            </button>
          </div>
          ${SCHEMATIC_PRESETS.map(
            (p) =>
              html`<button
                type="button"
                class="chooser-card"
                @click=${() => this._createSource(p.id)}
              >
                <ha-icon icon="mdi:sitemap-outline"></ha-icon>
                <strong>${this._t(p.labelPl, p.labelEn)}</strong>
                <span>${this._t(p.descPl, p.descEn)}</span>
              </button>`,
          )}
        </div>
      </div>
    </rs-edit-dialog>`;
  }

  private _onAddPlant(
    presetType: HeatPlantType = "pellet_boiler",
    schematic?: Record<string, unknown>,
    extra?: Partial<HeatPlantConfig>,
    openEditor = false,
  ) {
    const id = `plant_${Date.now().toString(36)}`;
    const isFireplace = presetType === "fireplace";
    const isGas = presetType === "gas_boiler";
    const isCoal = presetType === "coal_boiler";
    const cannotExtinguish = isCoal || isFireplace || presetType === "wood_boiler";

    const newPlant: HeatPlantConfig = {
      id,
      name: isFireplace
        ? this._t("Kominek", "Fireplace")
        : isGas
          ? this._t("Kocioł gazowy", "Gas Boiler")
          : isCoal
            ? this._t("Piec Ekogroszek", "Coal Boiler")
            : presetType === "pellet_boiler"
              ? this._t("Kocioł na pellet", "Pellet boiler")
              : this._t("Źródło ciepła", "Heat Source"),
      plant_type: presetType,
      enabled: true,
      priority: isFireplace ? 1 : this.heatPlants.length + 1,
      parent_plant_id: "",
      cannot_extinguish: cannotExtinguish,
      min_power_pct: cannotExtinguish ? 12 : 0,
      assigned_devices: [],
      assigned_rooms: [],
      source_entity: "",
      target_supply_temp: isFireplace ? 60 : isGas ? 50 : 55,
      idle_supply_temp: cannotExtinguish ? 42 : 30,
      off_mode: cannotExtinguish ? "temperature" : "off",
      min_rooms_demand: 1,
      supply_temp_sensor: "",
      return_temp_sensor: "",
      dhw_temp_sensor: "",
      flue_temp_sensor: "",
      ch_pump_entity: "",
      ch_pump_min_supply_temp: presetType === "heat_pump" ? 20 : isGas ? 30 : 40,
      ch_pump_overrun_temp: 80,
      ufh_pump_entity: "",
      ufh_supply_temp_sensor: "",
      ufh_min_supply_temp: 25,
      ufh_max_supply_temp: 48,
      dhw_pump_entity: "",
      dhw_target_temp: 50,
      dhw_hysteresis: 3,
      dhw_min_supply_delta: 3,
      fuel_type: isFireplace
        ? "wood"
        : isGas
          ? "gas"
          : presetType === "heat_pump"
            ? "electricity"
            : "coal",
      calorific_value_mj_kg: isFireplace ? 14.5 : 26.0,
      calorific_value_kwh_m3: 10.5,
      efficiency_pct: isFireplace ? 75 : isGas ? 96 : 85,
      cop: 3.5,
      nominal_power_kw: isFireplace ? 12.0 : 15.0,
      fuel_price: isFireplace ? 600 : isGas ? 3.5 : presetType === "heat_pump" ? 1.1 : 1500,
      currency: "PLN",
      energy_sensor: "",
      fuel_consumption_sensor: "",
      feeder_entity: "",
      feeder_kg_per_hour: 12.0,
      hopper_capacity_kg: isFireplace ? 20 : 100,
      hopper_level_sensor: "",
      ash_content_pct: isFireplace ? 1.5 : 7.0,
      notify_refill_enabled: isCoal || isFireplace,
      refill_alert_kg: isFireplace ? 5 : 20,
      refill_alert_pct: 20,
      notify_ash_enabled: isCoal || isFireplace,
      ash_clean_interval_kg: isFireplace ? 50 : 150,
      ash_clean_interval_days: 7,
      notify_chimney_enabled: isCoal || isFireplace,
      chimney_clean_interval_kg: isFireplace ? 500 : 1000,
      chimney_clean_interval_days: 90,
      boiler_mode: "auto",
      bag_weight_kg: 25,
      radiator_sensors: [],
      notify_warnings_enabled: true,
      feeder_max_temp: 60,
      flue_max_temp: 220,
      return_min_temp: 45,
      min_boiler_temp_alert: 35,
      distribution_loss_alert_pct: 20,
    };
    Object.assign(newPlant, this._typeDefaults(presetType));
    if (extra) Object.assign(newPlant, extra);
    if (schematic) newPlant.schematic = schematic;
    const next = [...this.heatPlants, newPlant];
    // An empty drawing opens in the editor (parts are added there); a layout from the wizard or a
    // preset is shown running, with a note to assign the entities in "Edit schematic".
    if (openEditor) this._autoEditId = id;
    void this._savePlants(next);
  }

  private _onEditPlant(plant: HeatPlantConfig) {
    this._editingId = plant.id;
    this._draft = {
      ...plant,
      assigned_devices: [...(plant.assigned_devices ?? [])],
      assigned_rooms: [...(plant.assigned_rooms ?? [])],
      radiator_sensors: (plant.radiator_sensors ?? []).map((rs) => ({ ...rs })),
    };
  }

  private _closeDialog = () => {
    this._editingId = null;
    this._draft = null;
  };

  /** A fuel that the drawn boiler cannot burn switches the drawing to a fitting boiler type. */
  private _syncSchematicWithFuel(plant: HeatPlantConfig): HeatPlantConfig {
    const sch = plant.schematic as { body?: string } | undefined;
    const fits: Record<string, string[]> = {
      coal: ["retort", "manual"],
      pellet: ["pellet", "retort", "manual"],
      wood: ["manual", "fireplace"],
      gas: ["gas"],
      oil: ["oil"],
      electricity: ["electric", "heat_pump"],
    };
    const ok = fits[plant.fuel_type] ?? [];
    if (!sch?.body || !ok.length || ok.includes(sch.body)) return plant;
    const body = ok[0];
    const plantType: Record<string, HeatPlantType> = {
      retort: "coal_boiler",
      manual: "wood_boiler",
      pellet: "pellet_boiler",
      gas: "gas_boiler",
      oil: "oil_boiler",
      electric: "electric_heater",
    };
    return {
      ...plant,
      plant_type: plantType[body] ?? plant.plant_type,
      schematic: {
        ...sch,
        body,
        feeder_side: body === "pellet" || body === "retort" ? "left" : "none",
      },
    };
  }

  /** Fuel, efficiency and setpoint defaults that go with a heat source type. */
  private _typeDefaults(plantType: HeatPlantType): Partial<HeatPlantConfig> {
    const fuelDefaults: Record<
      HeatPlantType,
      {
        fuel: FuelType;
        mj: number;
        eff: number;
        price: number;
        cannotExt: boolean;
        ashPct: number;
        supply: number;
        idle: number;
        pumpMin: number;
        overrun: number;
      }
    > = {
      coal_boiler: {
        fuel: "coal",
        mj: 26.0,
        eff: 85,
        price: 1500,
        cannotExt: true,
        ashPct: 7.0,
        supply: 55,
        idle: 42,
        pumpMin: 40,
        overrun: 80,
      },
      pellet_boiler: {
        fuel: "pellet",
        mj: 18.0,
        eff: 90,
        price: 1400,
        cannotExt: false,
        ashPct: 0.7,
        supply: 55,
        idle: 38,
        pumpMin: 40,
        overrun: 80,
      },
      wood_boiler: {
        fuel: "wood",
        mj: 14.5,
        eff: 78,
        price: 600,
        cannotExt: true,
        ashPct: 1.5,
        supply: 60,
        idle: 45,
        pumpMin: 45,
        overrun: 85,
      },
      fireplace: {
        fuel: "wood",
        mj: 14.5,
        eff: 75,
        price: 600,
        cannotExt: true,
        ashPct: 1.5,
        supply: 60,
        idle: 45,
        pumpMin: 40,
        overrun: 85,
      },
      gas_boiler: {
        fuel: "gas",
        mj: 26.0,
        eff: 96,
        price: 3.5,
        cannotExt: false,
        ashPct: 0.0,
        supply: 50,
        idle: 30,
        pumpMin: 30,
        overrun: 80,
      },
      electric_heater: {
        fuel: "electricity",
        mj: 26.0,
        eff: 99,
        price: 1.1,
        cannotExt: false,
        ashPct: 0.0,
        supply: 50,
        idle: 30,
        pumpMin: 25,
        overrun: 80,
      },
      air_heater: {
        fuel: "electricity",
        mj: 26.0,
        eff: 95,
        price: 1.1,
        cannotExt: false,
        ashPct: 0.0,
        supply: 45,
        idle: 25,
        pumpMin: 20,
        overrun: 80,
      },
      oil_boiler: {
        fuel: "oil",
        mj: 26.0,
        eff: 92,
        price: 6.0,
        cannotExt: false,
        ashPct: 0.0,
        supply: 55,
        idle: 30,
        pumpMin: 35,
        overrun: 85,
      },
      heat_pump: {
        fuel: "electricity",
        mj: 26.0,
        eff: 100,
        price: 1.1,
        cannotExt: false,
        ashPct: 0.0,
        supply: 40,
        idle: 25,
        pumpMin: 20,
        overrun: 65,
      },
    };
    const d = fuelDefaults[plantType] ?? fuelDefaults.coal_boiler;
    return {
      plant_type: plantType,
      fuel_type: d.fuel,
      calorific_value_mj_kg: d.mj,
      efficiency_pct: d.eff,
      fuel_price: d.price,
      cannot_extinguish: d.cannotExt,
      off_mode: d.cannotExt ? "temperature" : "off",
      ash_content_pct: d.ashPct,
      target_supply_temp: d.supply,
      idle_supply_temp: d.idle,
      ch_pump_min_supply_temp: d.pumpMin,
      ch_pump_overrun_temp: d.overrun,
    };
  }

  private _updateDraft(changes: Partial<HeatPlantConfig>) {
    if (!this._draft) return;
    this._lastEditTs = Date.now();
    this._draft = { ...this._draft, ...changes };
    // fuel picked in the settings dialog: keep the drawn boiler type in step
    if (changes.fuel_type) this._draft = this._syncSchematicWithFuel(this._draft);
    const next = this.heatPlants.map((p) => (p.id === this._draft!.id ? this._draft! : p));
    void this._savePlants(next);
  }

  private _onDeletePlant(plantId: string) {
    const next = this.heatPlants.filter((p) => p.id !== plantId);
    this._closeDialog();
    void this._savePlants(next);
  }

  private _addRadiatorSensor() {
    if (!this._draft || !this._newRadSensor) return;
    const entry: RadiatorSensorConfig = {
      entity_id: this._newRadSensor,
      name: this._newRadName.trim() || this._entityFriendlyName(this._newRadSensor),
      return_entity_id: this._newRadReturnSensor || undefined,
      pipe_length_m: this._newRadPipeLen > 0 ? this._newRadPipeLen : undefined,
    };
    const nextList = [...(this._draft.radiator_sensors ?? []), entry];
    this._newRadSensor = "";
    this._newRadReturnSensor = "";
    this._newRadName = "";
    this._updateDraft({ radiator_sensors: nextList });
  }

  private _removeRadiatorSensor(index: number) {
    if (!this._draft) return;
    const nextList = (this._draft.radiator_sensors ?? []).filter((_, i) => i !== index);
    this._updateDraft({ radiator_sensors: nextList });
  }

  private async _onSetTemperatures(
    plantId: string,
    payload: {
      target_supply_temp?: number;
      idle_supply_temp?: number;
      dhw_target_temp?: number;
      boiler_mode?: BoilerMode;
    },
  ) {
    fireSaveStatus(this, "saving");
    // Optimistically update local plant list so steppers feel immediate
    this.heatPlants = this.heatPlants.map((p) => (p.id === plantId ? { ...p, ...payload } : p));
    try {
      await this.hass.callWS({
        type: "roommind/heat_plants/set_temperatures",
        plant_id: plantId,
        ...payload,
      });
      fireSaveStatus(this, "saved");
      this.dispatchEvent(new CustomEvent("heat-plants-updated", { bubbles: true, composed: true }));
    } catch {
      fireSaveStatus(this, "error");
    }
  }

  private async _onLogRefill(plantId: string, kg: number, bags: number, filledToFull: boolean) {
    fireSaveStatus(this, "saving");
    try {
      await this.hass.callWS({
        type: "roommind/heat_plants/log_fuel",
        plant_id: plantId,
        kg,
        bags,
        filled_to_full: filledToFull,
        mode: "refill",
      });
      fireSaveStatus(this, "saved");
      this.dispatchEvent(new CustomEvent("heat-plants-updated", { bubbles: true, composed: true }));
    } catch {
      fireSaveStatus(this, "error");
    }
  }

  private async _onMaintenance(
    plantId: string,
    action: "refill" | "ash_cleaned" | "chimney_cleaned",
  ) {
    fireSaveStatus(this, "saving");
    try {
      await this.hass.callWS({
        type: "roommind/heat_plants/maintenance",
        plant_id: plantId,
        action,
      });
      fireSaveStatus(this, "saved");
      this.dispatchEvent(new CustomEvent("heat-plants-updated", { bubbles: true, composed: true }));
    } catch {
      fireSaveStatus(this, "error");
    }
  }

  private async _onResetStats(plantId: string) {
    fireSaveStatus(this, "saving");
    try {
      await this.hass.callWS({
        type: "roommind/heat_plants/reset_stats",
        plant_id: plantId,
      });
      fireSaveStatus(this, "saved");
      this.dispatchEvent(new CustomEvent("heat-plants-updated", { bubbles: true, composed: true }));
    } catch {
      fireSaveStatus(this, "error");
    }
  }

  /**
   * The schematic is the one editor for type, hydraulics, element entities and the rooms fed by
   * each heat receiver; its patch is written straight into the heat source config.
   */
  private _onSchematicSave(plantId: string, patch: Partial<HeatPlantConfig>) {
    const next = this.heatPlants.map((p) => {
      if (p.id !== plantId) return p;
      const typeChanged = !!patch.plant_type && patch.plant_type !== p.plant_type;
      return {
        ...p,
        ...(typeChanged ? this._typeDefaults(patch.plant_type!) : {}),
        ...patch,
      };
    });
    void this._savePlants(next);
  }

  private async _savePlants(next: HeatPlantConfig[]) {
    this.heatPlants = next;
    fireSaveStatus(this, "saving");
    try {
      await this.hass.callWS({
        type: "roommind/settings/save",
        heat_plants: next,
      });
      fireSaveStatus(this, "saved");
      this.dispatchEvent(new CustomEvent("heat-plants-updated", { bubbles: true, composed: true }));
    } catch {
      fireSaveStatus(this, "error");
    }
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-heat-plants": RsHeatPlants;
  }
}
