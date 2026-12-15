/**
 * rs-settings – Global RoomMind settings page (orchestrator).
 * Owns all state, loads/saves settings and shows them as master-detail: grouped categories
 * with a one-line summary each, the selected category's sub-component beside them (`wide`) or
 * alone as a subpage (narrow). The panel owns the selected category (URL) and the width;
 * selecting one fires `settings-category-changed` { category } ("" = back to the list).
 */
import { LitElement, html, css, nothing } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import type {
  HomeAssistant,
  GlobalSettings,
  RoomConfig,
  NotificationTarget,
  CompressorGroup,
  HeatPlantConfig,
  HeatPlantLive,
  RoomWithoutArea,
  PriceStatus,
  PresenceAwayAction,
} from "../types";
import { localize } from "../utils/localize";
import { errorText } from "../utils/errors";
import { fireSaveStatus } from "../utils/events";
import { VACATION_SENTINEL } from "../utils/constants";
import { formatMinutes, formatNumber, formatPercent } from "../utils/format";
import { learningRoomIds } from "../utils/learning";
import { moldDeltaText } from "../utils/mold";
import { formatTempLocale, tempUnit } from "../utils/temperature";
import { describePriceStatus } from "../utils/price-status";
import { fanModeLabel, type FanModeOption } from "../utils/device-utils";
import { formatTimeOfDay, timeLocale } from "../utils/time-format";
import { tokens, alertStyles } from "../styles/tokens";
import {
  SETTINGS_GROUPS,
  getSettingsCategory,
  resolveSettingsCategory,
  type SettingsCategoryId,
} from "./settings/settings-categories";
import "./shared/rs-list-row";
import "./shared/rs-badge";
import "./settings/rs-settings-general";
import "./settings/rs-settings-sensors";
import "./settings/rs-settings-price";
import "./settings/rs-settings-control";
import "./settings/rs-settings-presence";
import "./settings/rs-settings-vacation";
import "./settings/rs-settings-valve";
import { compressorGroupProblem } from "./settings/rs-settings-compressor";
import "./rs-heat-plants";
import { setEntityFilterEnabled } from "../utils/entity-filter";
import "./settings/rs-settings-coil-dry";
import "./settings/rs-settings-mold";
import "./settings/rs-settings-notifications";
import "./settings/rs-settings-learning";
import "./settings/rs-settings-reset";
import "./settings/rs-settings-orphans";
import { trUi } from "../utils/i18n";

/** Compressor groups the backend would reject (no member yet, conflicts), kept for the session. */
let compressorDrafts: CompressorGroup[] = [];

type FieldValues = Record<string, unknown>;

/** One stored setting: the page fields (`setting-changed` keys) it is read into and sent from. */
interface SettingSync {
  fields: readonly string[];
  /** Stored value -> page fields; missing for a setting the page only derives. */
  read?: (value: unknown) => FieldValues;
  write: (v: FieldValues) => unknown;
}

const plain = (field: string, fallback: unknown): SettingSync => ({
  fields: [field],
  read: (value) => ({ [field]: value ?? fallback }),
  write: (v) => v[field],
});

const filledTargets = (v: FieldValues) =>
  (v.moldNotificationTargets as NotificationTarget[]).filter((t) => t.entity_id);

function tsToDatetimeLocal(ts: number): string {
  const d = new Date(ts * 1000);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

/**
 * Every setting the page edits. A save sends only the settings whose fields changed here, so a
 * value switched elsewhere meanwhile (vacation switch, climate control switch #291, dashboard
 * floors) is not written back stale; settings fed by several fields go out together.
 */
const SETTINGS: [keyof GlobalSettings, SettingSync][] = [
  ["group_by_floor", plain("groupByFloor", false)],
  ["entity_filter", plain("entityFilter", true)],
  ["climate_control_active", plain("climateControlActive", true)],
  ["learning_disabled_rooms", plain("learningDisabledRooms", [])],
  ["outdoor_temp_sensor", plain("outdoorTempSensor", "")],
  ["flow_temp_sensor", plain("flowTempSensor", "")],
  ["price_entity", plain("priceEntity", "")],
  ["outdoor_humidity_sensor", plain("outdoorHumiditySensor", "")],
  ["outdoor_cooling_min", plain("outdoorCoolingMin", 16)],
  ["outdoor_heating_max", plain("outdoorHeatingMax", 22)],
  ["control_mode", plain("controlMode", "mpc")],
  ["comfort_weight", plain("comfortWeight", 70)],
  ["weather_entity", plain("weatherEntity", "")],
  ["outdoor_unavailable_notify", plain("outdoorUnavailableNotify", true)],
  ["prediction_enabled", plain("predictionEnabled", true)],
  // Goes out with every switch-on like switch.roommind_vacation: without it vacation does nothing.
  ["vacation_temp", { ...plain("vacationTemp", 15), fields: ["vacationTemp", "vacationActive"] }],
  [
    "vacation_until",
    {
      fields: ["vacationActive", "vacationUntil"],
      read: (value) => {
        const until = typeof value === "number" ? value : 0;
        const active = until > Date.now() / 1000;
        return {
          vacationActive: active,
          vacationUntil: active && until < VACATION_SENTINEL ? tsToDatetimeLocal(until) : "",
        };
      },
      write: (v) =>
        v.vacationActive
          ? v.vacationUntil
            ? new Date(v.vacationUntil as string).getTime() / 1000
            : VACATION_SENTINEL
          : null,
    },
  ],
  ["presence_enabled", plain("presenceEnabled", false)],
  [
    "presence_persons",
    {
      ...plain("presencePersons", []),
      write: (v) => (v.presencePersons as string[]).filter((p) => p),
    },
  ],
  ["presence_away_action", plain("presenceAwayAction", "eco")],
  ["presence_clears_override", plain("presenceClearsOverride", false)],
  ["presence_ends_override", plain("presenceEndsOverride", false)],
  ["schedule_off_action", plain("scheduleOffAction", "eco")],
  ["valve_protection_enabled", plain("valveProtectionEnabled", false)],
  ["valve_protection_interval_days", plain("valveProtectionInterval", 7)],
  [
    "compressor_groups",
    {
      fields: ["compressorGroups"],
      // Drafts that could not be saved yet survive a reload of the page
      read: (value) => {
        const stored = (value as CompressorGroup[] | undefined) ?? [];
        return {
          compressorGroups: [
            ...stored,
            ...compressorDrafts.filter((d) => !stored.some((g) => g.id === d.id)),
          ],
        };
      },
      write: (v) => {
        const groups = v.compressorGroups as CompressorGroup[];
        return groups.filter((g) => compressorGroupProblem(g, groups) === null);
      },
    },
  ],
  ["coil_dry_enabled", plain("coilDryEnabled", false)],
  ["coil_dry_minutes", plain("coilDryMinutes", 20)],
  ["coil_dry_mode", plain("coilDryMode", "fan_only")],
  ["coil_dry_fan_mode", plain("coilDryFanMode", "low")],
  ["coil_dry_min_cooling_minutes", plain("coilDryMinCoolingMinutes", 10)],
  ["coil_dry_drain_minutes", plain("coilDryDrainMinutes", 0)],
  ["humidity_control_enabled", plain("humidityControlEnabled", true)],
  ["humidity_mpc_enabled", plain("humidityMpcEnabled", true)],
  ["default_humidity_min", plain("defaultHumidityMin", 40)],
  ["default_humidity_max", plain("defaultHumidityMax", 60)],
  ["humidity_alerts_enabled", plain("humidityAlertsEnabled", true)],
  ["mold_detection_enabled", plain("moldDetectionEnabled", false)],
  ["mold_humidity_threshold", plain("moldHumidityThreshold", 70)],
  ["mold_f_rsi", plain("moldFRsi", 0.8)],
  ["mold_sustained_minutes", plain("moldSustainedMinutes", 30)],
  ["mold_notification_cooldown", plain("moldNotificationCooldown", 60)],
  ["mold_notifications_enabled", plain("moldNotificationsEnabled", true)],
  ["mold_notification_targets", { ...plain("moldNotificationTargets", []), write: filledTargets }],
  ["mold_prevention_enabled", plain("moldPreventionEnabled", false)],
  ["mold_prevention_intensity", plain("moldPreventionIntensity", "medium")],
  ["mold_prevention_notify_enabled", plain("moldPreventionNotify", false)],
  ["battery_notify_enabled", plain("batteryNotify", false)],
  [
    "mold_prevention_notify_targets",
    {
      fields: ["moldPreventionNotify", "moldNotificationTargets"],
      write: (v) => (v.moldPreventionNotify ? filledTargets(v) : []),
    },
  ],
  ["heat_plant_notifications_enabled", plain("heatPlantNotificationsEnabled", true)],
  ["heat_plant_notification_cooldown", plain("heatPlantNotificationCooldown", 180)],
];

const SETTING_FIELDS = [...new Set(SETTINGS.flatMap(([, sync]) => sync.fields))];

const sameValue = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

/** How often the open page reads the stored settings again to follow changes made elsewhere. */
const REFRESH_MS = 5000;

@customElement("rs-settings")
export class RsSettings extends LitElement {
  @property({ attribute: false }) public hass!: HomeAssistant;
  @property({ attribute: false }) public rooms: Record<string, RoomConfig> = {};
  @property({ attribute: false }) public roomsWithoutArea: RoomWithoutArea[] = [];
  @property({ attribute: false }) public heatPlants: HeatPlantConfig[] = [];
  @property({ attribute: false }) public heatPlantsLive: Record<string, HeatPlantLive> = {};
  @property({ attribute: false }) public priceStatus: PriceStatus | null = null;
  /** Requested category (from the URL); unknown or unavailable ones fall back. */
  @property({ type: String }) public category = "";
  /** List and panel side by side; otherwise list, then the panel as a subpage. */
  @property({ type: Boolean }) public wide = true;
  @state() private _deletedOrphans: ReadonlySet<string> = new Set();

  @state() private _groupByFloor = false;
  @state() private _entityFilter = true;
  @state() private _climateControlActive = true;
  @state() private _learningDisabledRooms: string[] = [];
  @state() private _outdoorTempSensor = "";
  @state() private _flowTempSensor = "";
  @state() private _priceEntity = "";
  @state() private _outdoorHumiditySensor = "";
  @state() private _outdoorCoolingMin = 16;
  @state() private _outdoorHeatingMax = 22;
  @state() private _controlMode: "mpc" | "bangbang" = "mpc";
  @state() private _comfortWeight = 70;
  @state() private _weatherEntity = "";
  @state() private _outdoorUnavailableNotify = true;
  @state() private _predictionEnabled = true;
  @state() private _vacationActive = false;
  @state() private _vacationTemp = 15;
  @state() private _vacationUntil = "";
  @state() private _presenceEnabled = false;
  @state() private _presencePersons: string[] = [];
  @state() private _presenceAwayAction: PresenceAwayAction = "eco";
  @state() private _presenceClearsOverride = false;
  @state() private _presenceEndsOverride = false;
  @state() private _scheduleOffAction: "eco" | "off" = "eco";
  @state() private _valveProtectionEnabled = false;
  @state() private _valveProtectionInterval = 7;
  @state() private _humidityControlEnabled = true;
  @state() private _humidityMpcEnabled = true;
  @state() private _defaultHumidityMin = 40;
  @state() private _defaultHumidityMax = 60;
  @state() private _humidityAlertsEnabled = true;
  @state() private _moldDetectionEnabled = false;
  @state() private _moldHumidityThreshold = 70;
  @state() private _moldFRsi = 0.8;
  @state() private _moldSustainedMinutes = 30;
  @state() private _moldNotificationCooldown = 60;
  @state() private _moldNotificationsEnabled = true;
  @state() private _moldNotificationTargets: NotificationTarget[] = [];
  @state() private _moldPreventionEnabled = false;
  @state() private _moldPreventionIntensity: "light" | "medium" | "strong" = "medium";
  @state() private _moldPreventionNotify = false;
  @state() private _batteryNotify = false;
  @state() private _heatPlantNotificationsEnabled = true;
  @state() private _heatPlantNotificationCooldown = 180;
  @state() private _compressorGroups: CompressorGroup[] = [];
  @state() private _coilDryEnabled = false;
  @state() private _coilDryMinutes = 20;
  @state() private _coilDryMode: "fan_only" | "dry" = "fan_only";
  @state() private _coilDryFanMode = "low";
  @state() private _coilDryMinCoolingMinutes = 10;
  @state() private _coilDryDrainMinutes = 0;
  @state() private _loaded = false;
  // A failed load must not render the forms: the next full-payload save would write defaults.
  @state() private _loadFailed = false;
  @state() private _saveError = "";

  private _saveDebounce?: ReturnType<typeof setTimeout>;
  private _refreshTimer?: ReturnType<typeof setInterval>;
  private _refreshing = false;
  /** Last stored settings the page knows; a refresh adopts only what changed against it. */
  private _stored: GlobalSettings | null = null;
  /** Fields changed here and not saved yet, with the revision of their last change. */
  private _dirty = new Map<string, number>();
  private _revision = 0;
  private _saving = 0;
  /** Bumped when a save starts and ends: a refresh read before that may predate the save. */
  private _saveEpoch = 0;

  connectedCallback() {
    super.connectedCallback();
    this._loadSettings();
    this._refreshTimer = setInterval(() => {
      if (!document.hidden) void this._refresh();
    }, REFRESH_MS);
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    clearInterval(this._refreshTimer);
    this._refreshTimer = undefined;
    if (this._saveDebounce) {
      // Leaving the tab within the debounce: send the change instead of dropping it.
      clearTimeout(this._saveDebounce);
      this._saveDebounce = undefined;
      void this._doSave();
    }
  }

  private async _loadSettings() {
    this._loadFailed = false;
    try {
      const result = await this.hass.callWS<{ settings: GlobalSettings }>({
        type: "roommind/settings/get",
      });
      this._adopt(result.settings, { all: true });
    } catch (err) {
      // eslint-disable-next-line no-console
      console.debug("[RoomMind] loadSettings:", err);
      this._loadFailed = true;
    } finally {
      this._loaded = true;
    }
  }

  /** Reads the stored settings again; values changed elsewhere replace the shown ones. */
  private async _refresh() {
    if (this._refreshing || this._saving || !this._loaded || this._loadFailed) return;
    const epoch = this._saveEpoch;
    this._refreshing = true;
    try {
      const result = await this.hass.callWS<{ settings: GlobalSettings }>({
        type: "roommind/settings/get",
      });
      if (epoch === this._saveEpoch && !this._saving) this._adopt(result.settings);
    } catch (err) {
      // eslint-disable-next-line no-console
      console.debug("[RoomMind] refreshSettings:", err);
    } finally {
      this._refreshing = false;
    }
  }

  /**
   * Shows stored settings: all of them (`all`) or those that changed since the last known state.
   * Fields with an unsaved change here keep it, `keep` lists settings this page just sent.
   */
  private _adopt(
    settings: GlobalSettings,
    { all = false, keep = new Set<string>() }: { all?: boolean; keep?: ReadonlySet<string> } = {},
  ) {
    for (const [key, sync] of SETTINGS) {
      if (!sync.read || keep.has(key) || sync.fields.some((f) => this._dirty.has(f))) continue;
      if (all || !this._stored || !sameValue(settings[key], this._stored[key])) {
        this._setFields(sync.read(settings[key]));
      }
    }
    this._stored = settings;
  }

  private _fields(): FieldValues {
    const self = this as unknown as FieldValues;
    return Object.fromEntries(SETTING_FIELDS.map((f) => [f, self[`_${f}`]]));
  }

  private _setFields(values: FieldValues) {
    const self = this as unknown as FieldValues;
    for (const [field, value] of Object.entries(values)) self[`_${field}`] = value;
  }

  protected willUpdate(changed: Map<string, unknown>) {
    if (
      (changed.has("roomsWithoutArea") || changed.has("_deletedOrphans")) &&
      this.category === "orphans" &&
      this._visibleOrphans().length === 0 &&
      ((changed.get("roomsWithoutArea") as RoomWithoutArea[] | undefined)?.length ||
        changed.has("_deletedOrphans"))
    ) {
      // The last resting room went away (deleted here or its area came back): leave its page.
      this._selectCategory("");
    }
    if (changed.has("roomsWithoutArea") && this._deletedOrphans.size) {
      // The list from the backend is current again; an id resting later must show up again
      const listed = new Set(this.roomsWithoutArea.map((r) => r.area_id));
      this._deletedOrphans = new Set([...this._deletedOrphans].filter((id) => listed.has(id)));
    }
  }

  protected updated(changed: Map<string, unknown>) {
    if (!changed.has("category") || this.wide) return;
    const previous = changed.get("category") as string | undefined;
    if (this.category && resolveSettingsCategory(this.category, this._hasOrphans(), false)) {
      // Subpage opened from a scrolled list: start at its top, focus its heading.
      window.scrollTo({ top: 0 });
      this.renderRoot.querySelector<HTMLElement>("#page-title")?.focus({ preventScroll: true });
    } else if (previous) {
      // Back to the list: return to the entry the subpage was opened from.
      const row = this.renderRoot.querySelector<HTMLElement>(`rs-list-row[data-id="${previous}"]`);
      row?.scrollIntoView({ block: "center" });
      row?.focus();
    }
  }

  protected render() {
    const l = this.hass.language;
    if (!this._loaded) {
      return html`<div class="loading">${localize("panel.loading", l)}</div>`;
    }
    if (this._loadFailed) {
      return html`<ha-card class="load-error">
        <div role="alert">${localize("settings.load_error", l)}</div>
        <ha-button @click=${() => this._loadSettings()}>${localize("common.retry", l)}</ha-button>
      </ha-card>`;
    }

    const selected = resolveSettingsCategory(this.category, this._hasOrphans(), this.wide);
    if (!this.wide && selected) return this._renderPage(selected);

    return html`<div class="layout ${this.wide ? "wide" : ""}">
      ${this._renderNav(selected)} ${this.wide && selected ? this._renderPage(selected) : nothing}
    </div>`;
  }

  private _renderNav(selected: SettingsCategoryId | "") {
    const l = this.hass.language;
    const hasOrphans = this._hasOrphans();
    return html`<nav aria-label=${localize("panel.tab.settings", l)}>
      ${SETTINGS_GROUPS.map((group) => {
        const categories = group.categories.filter((c) => c.id !== "orphans" || hasOrphans);
        if (!categories.length) return nothing;
        return html`<section class="group">
          <h2 class="group-label">${localize(group.label, l)}</h2>
          <ha-card class="nav-card">
            ${categories.map((c) => {
              const summary = this._summary(c.id);
              const attention = c.id === "orphans";
              return html`<rs-list-row
                data-id=${c.id}
                href=${`/roommind/settings/${c.id}`}
                single-line
                .icon=${c.icon}
                .iconColor=${attention ? "var(--rs-warn)" : ""}
                .variant=${attention ? "warn" : "default"}
                .heading=${this._categoryTitle(c.id, c.title)}
                .secondary=${summary.text}
                .status=${summary.on === undefined ? "" : summary.on ? "on" : "off"}
                .selected=${this.wide && selected === c.id}
                .chevron=${!this.wide}
                @click=${(e: MouseEvent) => this._onNavClick(e, c.id)}
              ></rs-list-row>`;
            })}
          </ha-card>
        </section>`;
      })}
    </nav>`;
  }

  private _categoryTitle(
    id: SettingsCategoryId,
    fallbackKey: Parameters<typeof localize>[0],
  ): string {
    const l = this.hass.language;
    if (id === "mold") {
      return trUi(
        "Nawilżanie, pleśń i osuszanie parownika",
        "Humidification, mold & evaporator drying",
      );
    }
    if (id === "compressor") {
      return trUi(
        "Wspólny system (piec, kotłownia, agregat)",
        "Shared system (boiler, outdoor unit)",
      );
    }
    return localize(fallbackKey, l);
  }

  private _categoryIntro(
    id: SettingsCategoryId,
    fallbackKey: Parameters<typeof localize>[0],
  ): string {
    const l = this.hass.language;
    if (id === "mold") {
      return trUi(
        "Globalne ustawienia nawilżania (MPC), ochrony przed pleśnią oraz osuszania parownika klimatyzacji.",
        "Global humidification (MPC), mold risk protection, and AC evaporator drying settings.",
      );
    }
    if (id === "compressor") {
      return trUi(
        "Ustawienia pieców i kotłowni (temperatury, tryb, ostrzeżenia) oraz wspólnych grup agregatów i jednostek zewnętrznych.",
        "Boiler & heat plant settings (temperatures, mode, safety warnings) and shared outdoor unit / compressor groups.",
      );
    }
    return localize(fallbackKey, l);
  }

  private _renderPage(id: SettingsCategoryId) {
    const l = this.hass.language;
    const category = getSettingsCategory(id)!;
    // As its own page the toolbar already shows the title; the heading stays for screen readers
    return html`<ha-card class="page ${this.wide ? "" : "subpage"}">
      <section aria-labelledby="page-title">
        <header class="page-head">
          <span class="page-icon ${id === "orphans" ? "attention" : ""}" aria-hidden="true">
            <ha-icon .icon=${category.icon}></ha-icon>
          </span>
          <div class="page-text">
            <div class="page-title-row">
              <h2 id="page-title" tabindex="-1">${this._categoryTitle(id, category.title)}</h2>
              ${
                id === "notifications"
                  ? html`<rs-badge
                      .label=${localize("badge.beta", l)}
                      .hint=${localize("badge.beta_hint", l)}
                    ></rs-badge>`
                  : nothing
              }
            </div>
            <p>${this._categoryIntro(id, category.intro)}</p>
          </div>
        </header>
        <div class="page-body">
          ${
            this._saveError
              ? html`<p class="rs-alert" role="alert">
                  ${localize("settings.save_error", l, { error: this._saveError })}
                </p>`
              : nothing
          }
          ${this._renderPanel(id)}
        </div>
      </section>
    </ha-card>`;
  }

  private _renderPanel(id: SettingsCategoryId) {
    switch (id) {
      case "orphans":
        return html`<rs-settings-orphans
          .hass=${this.hass}
          .rooms=${this._visibleOrphans()}
          @orphan-deleted=${(e: CustomEvent<string>) => {
            this._deletedOrphans = new Set([...this._deletedOrphans, e.detail]);
          }}
        ></rs-settings-orphans>`;
      case "general":
        return html`<rs-settings-general
          .hass=${this.hass}
          .groupByFloor=${this._groupByFloor}
          .entityFilter=${this._entityFilter}
          .climateControlActive=${this._climateControlActive}
          @setting-changed=${this._onSettingChanged}
        ></rs-settings-general>`;
      case "sensors":
        return html`<rs-settings-sensors
          .hass=${this.hass}
          .outdoorTempSensor=${this._outdoorTempSensor}
          .flowTempSensor=${this._flowTempSensor}
          .outdoorHumiditySensor=${this._outdoorHumiditySensor}
          .weatherEntity=${this._weatherEntity}
          .outdoorUnavailableNotify=${this._outdoorUnavailableNotify}
          @setting-changed=${this._onSettingChanged}
        ></rs-settings-sensors>`;
      case "price":
        return html`<rs-settings-price
          .hass=${this.hass}
          .priceEntity=${this._priceEntity}
          .status=${this.priceStatus}
          @setting-changed=${this._onSettingChanged}
        ></rs-settings-price>`;
      case "control":
        return html`<rs-settings-control
          .hass=${this.hass}
          .controlMode=${this._controlMode}
          .comfortWeight=${this._comfortWeight}
          .outdoorCoolingMin=${this._outdoorCoolingMin}
          .outdoorHeatingMax=${this._outdoorHeatingMax}
          .predictionEnabled=${this._predictionEnabled}
          .scheduleOffAction=${this._scheduleOffAction}
          @setting-changed=${this._onSettingChanged}
        ></rs-settings-control>`;
      case "presence":
        return html`<rs-settings-presence
          .hass=${this.hass}
          .presenceEnabled=${this._presenceEnabled}
          .presencePersons=${this._presencePersons}
          .presenceAwayAction=${this._presenceAwayAction}
          .presenceClearsOverride=${this._presenceClearsOverride}
          .presenceEndsOverride=${this._presenceEndsOverride}
          @setting-changed=${this._onSettingChanged}
        ></rs-settings-presence>`;
      case "vacation":
        return html`<rs-settings-vacation
          .hass=${this.hass}
          .vacationActive=${this._vacationActive}
          .vacationTemp=${this._vacationTemp}
          .vacationUntil=${this._vacationUntil}
          @setting-changed=${this._onSettingChanged}
        ></rs-settings-vacation>`;
      case "valve":
        return html`<rs-settings-valve
          .hass=${this.hass}
          .valveProtectionEnabled=${this._valveProtectionEnabled}
          .valveProtectionInterval=${this._valveProtectionInterval}
          @setting-changed=${this._onSettingChanged}
        ></rs-settings-valve>`;
      case "heat_plants":
        return html`<rs-heat-plants
          settings-only
          .hass=${this.hass}
          .rooms=${this.rooms}
          .heatPlants=${this.heatPlants}
          .heatPlantsLive=${this.heatPlantsLive}
        ></rs-heat-plants>`;
      case "compressor":
        return html`<rs-settings-compressor
          .hass=${this.hass}
          .compressorGroups=${this._compressorGroups}
          .heatPlants=${this.heatPlants}
          .heatPlantsLive=${this.heatPlantsLive}
          @setting-changed=${this._onSettingChanged}
        ></rs-settings-compressor>`;
      case "coil_dry":
      case "mold":
        return html`<rs-settings-mold
          .hass=${this.hass}
          .rooms=${this.rooms}
          .humidityControlEnabled=${this._humidityControlEnabled}
          .humidityMpcEnabled=${this._humidityMpcEnabled}
          .defaultHumidityMin=${this._defaultHumidityMin}
          .defaultHumidityMax=${this._defaultHumidityMax}
          .humidityAlertsEnabled=${this._humidityAlertsEnabled}
          .moldDetectionEnabled=${this._moldDetectionEnabled}
          .moldHumidityThreshold=${this._moldHumidityThreshold}
          .moldFRsi=${this._moldFRsi}
          .moldSustainedMinutes=${this._moldSustainedMinutes}
          .moldPreventionEnabled=${this._moldPreventionEnabled}
          .moldPreventionIntensity=${this._moldPreventionIntensity}
          .coilDryEnabled=${this._coilDryEnabled}
          .coilDryMinutes=${this._coilDryMinutes}
          .coilDryMode=${this._coilDryMode}
          .coilDryFanMode=${this._coilDryFanMode}
          .coilDryMinCoolingMinutes=${this._coilDryMinCoolingMinutes}
          .coilDryDrainMinutes=${this._coilDryDrainMinutes}
          .availableFanModes=${this._availableAcFanModes()}
          @setting-changed=${this._onSettingChanged}
        ></rs-settings-mold>`;
      case "notifications":
        return html`<rs-settings-notifications
          .hass=${this.hass}
          .notificationsEnabled=${this._moldNotificationsEnabled}
          .notificationTargets=${this._moldNotificationTargets}
          .notificationCooldown=${this._moldNotificationCooldown}
          .moldDetectionEnabled=${this._moldDetectionEnabled}
          .moldPreventionEnabled=${this._moldPreventionEnabled}
          .moldPreventionNotify=${this._moldPreventionNotify}
          .batteryNotify=${this._batteryNotify}
          .heatPlantNotificationsEnabled=${this._heatPlantNotificationsEnabled}
          .heatPlantNotificationCooldown=${this._heatPlantNotificationCooldown}
          @setting-changed=${this._onSettingChanged}
        ></rs-settings-notifications>`;
      case "learning":
        return html`<rs-settings-learning
          .hass=${this.hass}
          .rooms=${this.rooms}
          .learningDisabledRooms=${this._learningDisabledRooms}
          .controlMode=${this._controlMode}
          @setting-changed=${this._onSettingChanged}
        ></rs-settings-learning>`;
      case "reset":
        return html`<rs-settings-reset
          .hass=${this.hass}
          .rooms=${this.rooms}
        ></rs-settings-reset>`;
    }
  }

  /** One line per category in the list: what is set right now; `on` only for on/off features. */
  private _summary(id: SettingsCategoryId): { text: string; on?: boolean } {
    const l = this.hass.language;
    const off = localize("settings.summary.off", l);
    const count = (n: number) => formatNumber(n, this.hass);
    switch (id) {
      case "orphans": {
        const names = this._visibleOrphans().map((r) => r.display_name || r.area_id);
        return {
          text: localize(
            names.length === 1 ? "settings.summary.orphans_one" : "settings.summary.orphans",
            l,
            { count: count(names.length), names: new Intl.ListFormat(l).format(names) },
          ),
        };
      }
      case "general": {
        if (!this._climateControlActive) {
          return { text: localize("settings.summary.general_off", l), on: false };
        }
        const n = Object.values(this.rooms).filter(
          (r) =>
            (r.devices?.length ?? 0) > 0 && !r.is_outdoor && r.climate_control_enabled !== false,
        ).length;
        return {
          text: localize(
            n === 1 ? "settings.summary.general_on_one" : "settings.summary.general_on",
            l,
            { count: count(n) },
          ),
          on: true,
        };
      }
      case "vacation": {
        if (!this._vacationActive) return { text: off, on: false };
        const temp = `${formatTempLocale(this._vacationTemp, this.hass, 0, 1)}\u00a0${tempUnit(this.hass)}`;
        const until = this._vacationUntil ? new Date(this._vacationUntil) : null;
        return {
          text:
            until && !isNaN(until.getTime())
              ? localize("settings.summary.vacation_until", l, {
                  temp,
                  date: formatTimeOfDay(until, timeLocale(this.hass), {
                    weekday: "short",
                    day: "numeric",
                    month: "short",
                  }),
                })
              : localize("settings.summary.vacation_open", l, { temp }),
          on: true,
        };
      }
      case "presence": {
        if (!this._presenceEnabled) return { text: off, on: false };
        const n = this._presencePersons.filter((p) => p).length;
        const action = localize(
          this._presenceAwayAction === "off"
            ? "settings.summary.away_off"
            : this._presenceAwayAction === "away"
              ? "settings.summary.away_away"
              : "settings.summary.away_eco",
          l,
        );
        const key =
          n === 0
            ? "settings.summary.presence_none"
            : n === 1
              ? "settings.summary.presence_one"
              : "settings.summary.presence";
        return { text: localize(key, l, { count: count(n), action }), on: true };
      }
      case "control":
        return {
          text:
            this._controlMode === "bangbang"
              ? localize("settings.summary.control_simple", l)
              : localize("settings.summary.control_mpc", l, {
                  weight: formatPercent(this._comfortWeight, this.hass),
                }),
        };
      case "sensors": {
        const parts: string[] = [];
        if (this._outdoorTempSensor) {
          const v = this._sensorValue(this._outdoorTempSensor);
          parts.push(
            v === null
              ? localize("settings.summary.outdoor_waiting", l)
              : localize("settings.summary.outdoor", l, {
                  value: `${formatNumber(v, this.hass, 1)}\u00a0${tempUnit(this.hass)}`,
                }),
          );
        }
        if (this._outdoorHumiditySensor) {
          const v = this._sensorValue(this._outdoorHumiditySensor);
          if (v !== null) parts.push(formatPercent(v, this.hass));
        }
        if (this._weatherEntity) {
          const name =
            this.hass.states[this._weatherEntity]?.attributes?.friendly_name ?? this._weatherEntity;
          parts.push(localize("settings.summary.weather", l, { name: String(name) }));
        }
        return {
          text: parts.length ? parts.join(" · ") : localize("settings.summary.not_set_up", l),
        };
      }
      case "price": {
        if (!this._priceEntity) return { text: localize("settings.summary.not_set_up", l) };
        const s = describePriceStatus(this.priceStatus, this._priceEntity, l);
        if (s.state === "waiting") return { text: localize("settings.price_waiting", l) };
        if (s.state === "unreadable") {
          return { text: localize("settings.summary.price_unreadable", l) };
        }
        return { text: `${localize("settings.price_now", l, { level: s.level })} · ${s.detail}` };
      }
      case "learning": {
        const ids = learningRoomIds(this.rooms);
        const paused = this._learningDisabledRooms.filter((id) => ids.includes(id)).length;
        let text: string;
        if (!ids.length) text = localize("settings.summary.learning_no_rooms", l);
        else if (!paused) {
          text = localize(
            ids.length === 1
              ? "settings.summary.learning_all_one"
              : "settings.summary.learning_all",
            l,
            { count: count(ids.length) },
          );
        } else if (paused === ids.length) {
          text = localize("settings.summary.learning_paused_all", l);
        } else {
          text = localize("settings.summary.learning_some", l, {
            paused: count(paused),
            count: count(ids.length),
          });
        }
        return { text };
      }
      case "mold": {
        const parts: string[] = [];
        if (this._humidityControlEnabled) {
          parts.push(
            `${trUi("Nawilżanie", "Humidity")} ${this._defaultHumidityMin}–${this._defaultHumidityMax}%${this._humidityMpcEnabled ? " (MPC)" : ""}`,
          );
        }
        if (this._moldDetectionEnabled) {
          parts.push(
            localize("settings.summary.mold_detect", l, {
              value: formatPercent(this._moldHumidityThreshold, this.hass),
            }),
          );
        }
        if (this._moldPreventionEnabled) {
          parts.push(
            localize("settings.summary.mold_prevent", l, {
              delta: `${moldDeltaText(this._moldPreventionIntensity, this.hass)}\u00a0${tempUnit(this.hass)}`,
            }),
          );
        }
        if (this._coilDryEnabled) {
          parts.push(`${trUi("Parownik", "Coil dry")} ${formatMinutes(this._coilDryMinutes, l)}`);
        }
        return parts.length ? { text: parts.join(" · "), on: true } : { text: off, on: false };
      }
      case "valve":
        return this._valveProtectionEnabled
          ? {
              text: localize("settings.summary.valve_on", l, {
                days: count(this._valveProtectionInterval),
              }),
              on: true,
            }
          : { text: off, on: false };
      case "heat_plants": {
        const n = this.heatPlants.length;
        if (!n) return { text: localize("settings.summary.not_set_up", l) };
        return {
          text: localize(
            n === 1 ? "settings.summary.heat_plants_one" : "settings.summary.heat_plants",
            l,
            {
              count: count(n),
            },
          ),
          on: true,
        };
      }
      case "compressor": {
        const plants = this.heatPlants.length;
        const groups = this._compressorGroups.length;
        const parts: string[] = [];
        if (plants > 0) {
          parts.push(
            trUi(
              `${count(plants)} ${plants === 1 ? "piec / źródło" : "piece / źródła"}`,
              `${count(plants)} ${plants === 1 ? "boiler / plant" : "boilers / plants"}`,
            ),
          );
        }
        if (groups > 0) {
          const devices = this._compressorGroups.reduce((n, g) => n + g.members.length, 0);
          parts.push(
            localize(groups === 1 ? "settings.summary.groups_one" : "settings.summary.groups", l, {
              count: count(groups),
            }),
          );
          parts.push(
            localize(
              devices === 1 ? "settings.summary.devices_one" : "settings.summary.devices",
              l,
              { count: count(devices) },
            ),
          );
        }
        if (!parts.length) return { text: localize("settings.summary.compressor_none", l) };
        return { text: parts.join(" · "), on: plants > 0 || groups > 0 };
      }
      case "coil_dry":
        return this._coilDryEnabled
          ? {
              text: localize("settings.summary.coil_dry_on", l, {
                time: formatMinutes(this._coilDryMinutes, l),
              }),
              on: true,
            }
          : { text: off, on: false };
      case "notifications": {
        if (!this._moldNotificationsEnabled) return { text: off, on: false };
        // Only mold detection, the prevention notice and battery warnings send anything from this page
        if (
          !this._moldDetectionEnabled &&
          !(this._moldPreventionEnabled && this._moldPreventionNotify) &&
          !this._batteryNotify
        ) {
          return { text: localize("settings.summary.notify_no_source", l), on: false };
        }
        const n = this._moldNotificationTargets.filter((t) => t.entity_id).length;
        const key =
          n === 0
            ? "settings.summary.notify_none"
            : n === 1
              ? "settings.summary.notify_one"
              : "settings.summary.notify";
        return { text: localize(key, l, { count: count(n) }), on: true };
      }
      case "reset":
        return { text: localize("settings.summary.reset", l) };
    }
  }

  private _sensorValue(entityId: string): number | null {
    const st = this.hass.states[entityId];
    if (!st || st.state === "unavailable" || st.state === "unknown") return null;
    const v = parseFloat(st.state);
    return isNaN(v) ? null : v;
  }

  private _visibleOrphans(): RoomWithoutArea[] {
    return this.roomsWithoutArea.filter((r) => !this._deletedOrphans.has(r.area_id));
  }

  private _hasOrphans(): boolean {
    return this._visibleOrphans().length > 0;
  }

  private _onNavClick(e: MouseEvent, id: SettingsCategoryId) {
    // Ctrl/Cmd/Shift/middle click keep the browser's "open in new tab".
    if (e.ctrlKey || e.metaKey || e.shiftKey || e.button === 1) return;
    e.preventDefault();
    this._selectCategory(id);
  }

  private _selectCategory(category: SettingsCategoryId | "") {
    this.dispatchEvent(
      new CustomEvent("settings-category-changed", {
        detail: { category },
        bubbles: true,
        composed: true,
      }),
    );
  }

  private _onSettingChanged(e: CustomEvent<{ key: string; value: unknown }>) {
    const { key, value } = e.detail;
    if (key === "entityFilter") setEntityFilterEnabled(value !== false);
    this._setFields({ [key]: value });
    this._dirty.set(key, ++this._revision);
    this._autoSave();
  }

  /**
   * Union of fan_modes across every configured AC entity, in the order the devices list them.
   *
   * The global setting has no single device to read fan_modes from, so show
   * the speeds the user's actual hardware reports instead of a guessed list.
   */
  private _availableAcFanModes(): FanModeOption[] {
    const modes = new Map<string, string>();
    for (const room of Object.values(this.rooms ?? {})) {
      for (const dev of room.devices ?? []) {
        if (dev.type !== "ac") continue;
        const st = this.hass?.states?.[dev.entity_id];
        for (const fm of (st?.attributes?.fan_modes ?? []) as string[]) {
          if (!modes.has(fm)) modes.set(fm, fanModeLabel(this.hass, fm, st));
        }
      }
    }
    return [...modes].map(([value, label]) => ({ value, label }));
  }

  private _autoSave() {
    if (this._saveDebounce) clearTimeout(this._saveDebounce);
    this._saveDebounce = setTimeout(() => {
      this._saveDebounce = undefined;
      void this._doSave();
    }, 500);
  }

  private async _doSave() {
    const sent = new Map(this._dirty);
    if (!sent.size) return;
    const values = this._fields();
    const groups = values.compressorGroups as CompressorGroup[];
    compressorDrafts = groups.filter((g) => compressorGroupProblem(g, groups) !== null);
    const changes: Record<string, unknown> = {};
    for (const [key, sync] of SETTINGS) {
      if (sync.fields.some((f) => sent.has(f))) changes[key] = sync.write(values);
    }
    fireSaveStatus(this, "saving");
    this._saving++;
    this._saveEpoch++;
    try {
      const result = await this.hass.callWS<{ settings: GlobalSettings }>({
        type: "roommind/settings/save",
        ...changes,
      });
      this._settle(sent);
      this._adopt(result.settings, { keep: new Set(Object.keys(changes)) });
      this._saveError = "";
      fireSaveStatus(this, "saved");
    } catch (err) {
      const l = this.hass.language;
      this._saveError = errorText(err, localize("error.unknown", l), l);
      // Back to the stored values: a rejected value kept as unsaved would fail every later save.
      this._settle(sent);
      if (this._stored) {
        const stored = this._stored;
        for (const [key, sync] of SETTINGS) {
          if (!sync.read || !sync.fields.some((f) => sent.has(f))) continue;
          if (sync.fields.some((f) => this._dirty.has(f))) continue;
          this._setFields(sync.read(stored[key]));
        }
      }
      fireSaveStatus(this, "error");
    } finally {
      this._saving--;
      this._saveEpoch++;
    }
  }

  /** Sent fields are no longer unsaved, unless they changed again while the request was out. */
  private _settle(sent: ReadonlyMap<string, number>) {
    for (const [field, revision] of sent) {
      if (this._dirty.get(field) === revision) this._dirty.delete(field);
    }
  }

  static styles = [
    tokens,
    alertStyles,
    css`
      :host {
        display: block;
      }

      .layout {
        display: flex;
        flex-direction: column;
        gap: var(--rs-space-5);
      }

      .layout.wide {
        display: grid;
        grid-template-columns: 330px minmax(0, 1fr);
        align-items: start;
      }

      nav {
        display: flex;
        flex-direction: column;
        gap: var(--rs-space-4);
        min-width: 0;
      }

      .group-label {
        margin: 0 var(--rs-space-2) var(--rs-space-2);
        font-size: var(--rs-font-sm);
        font-weight: 500;
        color: var(--secondary-text-color);
      }

      .nav-card {
        padding: var(--rs-space-1);
        --rs-list-row-padding: var(--rs-space-3);
      }

      .page {
        min-width: 0;
      }

      .page-head {
        display: flex;
        gap: var(--rs-space-4);
        align-items: flex-start;
        padding: var(--rs-space-5) var(--rs-space-5) var(--rs-space-4);
      }

      .page-icon {
        width: 48px;
        height: 48px;
        border-radius: 50%;
        flex: none;
        display: grid;
        place-items: center;
        background: var(--rs-fill-primary);
        color: var(--primary-color);
        --mdc-icon-size: 26px;
      }

      .page-icon.attention {
        background: color-mix(in srgb, var(--rs-warn) 14%, transparent);
        color: var(--rs-warn);
      }

      .page-text {
        min-width: 0;
      }

      .page-title-row {
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        gap: var(--rs-space-2);
        margin-top: 2px;
      }

      h2 {
        margin: 0;
        font-size: 22px;
        font-weight: 400;
        line-height: 1.3;
        overflow-wrap: anywhere;
      }

      h2:focus {
        outline: none;
      }

      .subpage .page-icon {
        display: none;
      }

      .subpage h2 {
        position: absolute;
        width: 1px;
        height: 1px;
        overflow: hidden;
        clip-path: inset(50%);
        white-space: nowrap;
      }

      .page-text p {
        margin: var(--rs-space-1) 0 0;
        color: var(--secondary-text-color);
        font-size: 13px;
        line-height: 1.5;
        max-width: 70ch;
      }

      .page-body {
        --rs-settings-inline: var(--rs-space-5);
        padding: 0 var(--rs-space-5) var(--rs-space-1);
      }

      @media (max-width: 600px) {
        .page-head {
          padding: var(--rs-space-4) var(--rs-space-4) var(--rs-space-3);
        }

        .page-body {
          --rs-settings-inline: var(--rs-space-4);
          padding: 0 var(--rs-space-4);
        }

        h2 {
          font-size: var(--rs-font-xl);
        }
      }

      .loading {
        padding: 80px 16px;
        text-align: center;
        color: var(--secondary-text-color);
      }

      .load-error {
        display: flex;
        flex-direction: column;
        align-items: flex-start;
        gap: var(--rs-space-3);
        padding: var(--rs-space-4);
        color: var(--primary-text-color);
      }
    `,
  ];
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-settings": RsSettings;
  }
}
