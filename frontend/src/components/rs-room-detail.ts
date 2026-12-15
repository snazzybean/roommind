import { LitElement, html, css, nothing } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import type {
  HomeAssistant,
  HassArea,
  RoomConfig,
  ClimateMode,
  ScheduleEntry,
  CoverScheduleEntry,
  DeviceConfig,
  DeviceType,
  DeviceRole,
  RoomFanMode,
  PresenceAwayAction,
  OverrideDurationMode,
} from "../types";
import "./room-detail/rs-room-hero";
import "./rs-schedule-settings";
import type { ScheduleCardPart } from "./rs-schedule-settings";
import "./room-detail/rs-target-temps";
import "./room-detail/rs-price-shift";
import "./rs-device-section";
import "./rs-sensor-section";
import "./rs-override-section";
import "./rs-presence-section";
import "./rs-covers-section";
import "./rs-heat-source-section";
import "./shared/rs-edit-dialog";
import "./shared/rs-confirm-dialog";
import "./shared/rs-list-card";
import "./shared/rs-list-row";
import "./shared/rs-segmented";
import "./shared/rs-field";
import "./shared/rs-number-field";
import {
  coversHelp,
  devicesHelp,
  editDialogHelpStyles,
  presenceHelp,
  heatSourceHelp,
  priceHelp,
  scheduleHelp,
  sensorsHelp,
  temperaturesHelp,
} from "./room-detail/edit-dialog-help";
import { localize, type TranslationKey } from "../utils/localize";
import { errorText } from "../utils/errors";
import { showToast } from "../utils/toast";
import { fireSaveStatus } from "../utils/events";
import {
  acHeatingLocked,
  deviceAbilities,
  modeFits,
  resolveHeatingSystemType,
} from "../utils/device-utils";
import { preheatSides, type PreheatSides } from "../utils/preheat-sides";
import {
  DEFAULT_CO2_THRESHOLD,
  DEFAULT_OCCUPANCY_ECO_DELAY,
  DEFAULT_PM10_THRESHOLD,
  DEFAULT_PM25_THRESHOLD,
} from "../utils/constants";
import { NO_OVERRIDE, type EffectiveOverride } from "../utils/override";
import { tokens } from "../styles/tokens";
import { tr, trUi } from "../utils/i18n";

type EditableSection =
  | ScheduleCardPart
  | "extraSchedules"
  | "devices"
  | "sensors"
  | "presence"
  | "covers"
  | "heatSource";

type RoomFields = Record<string, unknown>;

/** One stored room field: the state property it is read into and how it goes out again. */
interface RoomFieldSync {
  prop: string;
  read: (c: RoomConfig | null) => unknown;
  toState?: (value: unknown) => unknown;
  toPayload?: (state: unknown) => unknown;
}

const plain = (prop: string, read: (c: RoomConfig | null) => unknown): RoomFieldSync => ({
  prop,
  read,
});
const asSet = (prop: string, read: (c: RoomConfig | null) => string[]): RoomFieldSync => ({
  prop,
  read,
  toState: (value) => new Set(value as string[]),
  toPayload: (state) => [...(state as Set<string>)],
});

function configDevices(c: RoomConfig): DeviceConfig[] {
  if (c.devices?.length) return [...c.devices];
  return [
    ...(c.thermostats ?? []).map((eid) => ({
      entity_id: eid,
      type: "trv" as DeviceType,
      role: "auto" as DeviceRole,
      heating_system_type: c.heating_system_type ?? "",
    })),
    ...(c.acs ?? []).map((eid) => ({
      entity_id: eid,
      type: "ac" as DeviceType,
      role: "auto" as DeviceRole,
    })),
  ];
}

/**
 * Every room field the page edits. A poll adopts a field changed elsewhere (dashboard card,
 * room climate entity, a second tab) unless it was changed here too, and a save sends only the
 * fields changed here, so neither writes a stale copy back.
 */
const ROOM_FIELDS: [string, RoomFieldSync][] = [
  ["devices", plain("_devices", (c) => (c ? configDevices(c) : []))],
  ["temperature_sensor", plain("_selectedTempSensor", (c) => c?.temperature_sensor ?? "")],
  ["humidity_sensor", plain("_selectedHumiditySensor", (c) => c?.humidity_sensor ?? "")],
  ["occupancy_sensors", asSet("_selectedOccupancySensors", (c) => c?.occupancy_sensors ?? [])],
  [
    "occupancy_eco_enabled",
    plain("_occupancyEcoEnabled", (c) => c?.occupancy_eco_enabled ?? false),
  ],
  [
    "occupancy_eco_delay",
    plain("_occupancyEcoDelay", (c) => c?.occupancy_eco_delay ?? DEFAULT_OCCUPANCY_ECO_DELAY),
  ],
  ["co2_sensor", plain("_co2Sensor", (c) => c?.co2_sensor ?? "")],
  ["co2_threshold", plain("_co2Threshold", (c) => c?.co2_threshold ?? DEFAULT_CO2_THRESHOLD)],
  ["voc_sensor", plain("_vocSensor", (c) => c?.voc_sensor ?? "")],
  ["voc_threshold", plain("_vocThreshold", (c) => c?.voc_threshold ?? null)],
  ["pm25_sensor", plain("_pm25Sensor", (c) => c?.pm25_sensor ?? "")],
  ["pm25_threshold", plain("_pm25Threshold", (c) => c?.pm25_threshold ?? DEFAULT_PM25_THRESHOLD)],
  ["pm10_sensor", plain("_pm10Sensor", (c) => c?.pm10_sensor ?? "")],
  ["pm10_threshold", plain("_pm10Threshold", (c) => c?.pm10_threshold ?? DEFAULT_PM10_THRESHOLD)],
  ["pm1_sensor", plain("_pm1Sensor", (c) => c?.pm1_sensor ?? "")],
  ["pm1_threshold", plain("_pm1Threshold", (c) => c?.pm1_threshold ?? null)],
  ["ventilation_entity", plain("_ventilationEntity", (c) => c?.ventilation_entity ?? "")],
  ["humidity_max", plain("_humidityMax", (c) => c?.humidity_max ?? null)],
  ["humidity_min", plain("_humidityMin", (c) => c?.humidity_min ?? null)],
  ["eco_humidify", plain("_ecoHumidify", (c) => c?.eco_humidify ?? null)],
  ["eco_dehumidify", plain("_ecoDehumidify", (c) => c?.eco_dehumidify ?? null)],
  ["prehumidify_enabled", plain("_prehumidifyEnabled", (c) => c?.prehumidify_enabled ?? true)],
  [
    "humidifier_setpoint_mode",
    plain("_humidifierSetpointMode", (c) => c?.humidifier_setpoint_mode ?? "proportional"),
  ],
  [
    "humidifier_setpoint_offset",
    plain("_humidifierSetpointOffset", (c) => c?.humidifier_setpoint_offset ?? 0),
  ],
  [
    "dehumidifier_setpoint_mode",
    plain("_dehumidifierSetpointMode", (c) => c?.dehumidifier_setpoint_mode ?? "proportional"),
  ],
  [
    "dehumidifier_setpoint_offset",
    plain("_dehumidifierSetpointOffset", (c) => c?.dehumidifier_setpoint_offset ?? 0),
  ],
  ["dehumidifier_entity", plain("_dehumidifierEntity", (c) => c?.dehumidifier_entity ?? "")],
  ["humidifier_entity", plain("_humidifierEntity", (c) => c?.humidifier_entity ?? "")],
  ["solar_sensor", plain("_solarSensor", (c) => c?.solar_sensor ?? "")],
  ["room_fan_entity", plain("_roomFanEntity", (c) => c?.room_fan_entity ?? "")],
  ["room_fan_mode", plain("_roomFanMode", (c) => c?.room_fan_mode ?? "both")],
  ["ac_dry_enabled", plain("_acDryEnabled", (c) => c?.ac_dry_enabled ?? true)],
  ["preheat_enabled", plain("_preheatEnabled", (c) => c?.preheat_enabled ?? true)],
  ["mold_enabled", plain("_moldEnabled", (c) => c?.mold_enabled ?? true)],
  [
    "mold_prevention_intensity",
    plain("_moldPreventionIntensity", (c) => c?.mold_prevention_intensity ?? ""),
  ],
  [
    "override_duration_mode",
    plain("_overrideDurationMode", (c) => c?.override_duration_mode ?? "schedule"),
  ],
  [
    "override_duration_minutes",
    plain("_overrideDurationMinutes", (c) => c?.override_duration_minutes ?? 120),
  ],
  [
    "follow_device_setpoint",
    plain("_followDeviceSetpoint", (c) => c?.follow_device_setpoint ?? false),
  ],
  ["price_shift", plain("_priceShift", (c) => c?.price_shift ?? 0)],
  ["window_sensors", asSet("_selectedWindowSensors", (c) => c?.window_sensors ?? [])],
  ["window_open_delay", plain("_windowOpenDelay", (c) => c?.window_open_delay ?? 0)],
  ["window_close_delay", plain("_windowCloseDelay", (c) => c?.window_close_delay ?? 0)],
  ["climate_mode", plain("_climateMode", (c) => c?.climate_mode ?? "auto")],
  ["schedules", plain("_schedules", (c) => c?.schedules ?? [])],
  [
    "schedule_selector_entity",
    plain("_scheduleSelectorEntity", (c) => c?.schedule_selector_entity ?? ""),
  ],
  ["humidity_schedules", plain("_humiditySchedules", (c) => c?.humidity_schedules ?? [])],
  [
    "humidity_schedule_selector_entity",
    plain("_humidityScheduleSelectorEntity", (c) => c?.humidity_schedule_selector_entity ?? ""),
  ],
  ["ac_schedules", plain("_acSchedules", (c) => c?.ac_schedules ?? [])],
  [
    "ac_schedule_selector_entity",
    plain("_acScheduleSelectorEntity", (c) => c?.ac_schedule_selector_entity ?? ""),
  ],
  ["ventilation_schedules", plain("_ventilationSchedules", (c) => c?.ventilation_schedules ?? [])],
  [
    "ventilation_schedule_selector_entity",
    plain(
      "_ventilationScheduleSelectorEntity",
      (c) => c?.ventilation_schedule_selector_entity ?? "",
    ),
  ],
  [
    "ventilation_schedule_mode",
    plain("_ventilationScheduleMode", (c) => c?.ventilation_schedule_mode ?? "force"),
  ],
  ["comfort_heat", plain("_comfortHeat", (c) => c?.comfort_heat ?? c?.comfort_temp ?? 21.0)],
  ["comfort_cool", plain("_comfortCool", (c) => c?.comfort_cool ?? 24.0)],
  ["eco_heat", plain("_ecoHeat", (c) => c?.eco_heat ?? c?.eco_temp ?? 17.0)],
  ["eco_cool", plain("_ecoCool", (c) => c?.eco_cool ?? 27.0)],
  ["away_heat", plain("_awayHeat", (c) => c?.away_heat ?? null)],
  ["away_cool", plain("_awayCool", (c) => c?.away_cool ?? null)],
  [
    "presence_persons",
    {
      ...plain("_selectedPresencePersons", (c) => c?.presence_persons ?? []),
      toPayload: (state) => (state as string[]).filter((p) => p),
    },
  ],
  ["display_name", plain("_displayName", (c) => c?.display_name ?? "")],
  ["covers", asSet("_selectedCovers", (c) => c?.covers ?? [])],
  [
    "climate_control_enabled",
    plain("_climateControlEnabled", (c) => c?.climate_control_enabled ?? true),
  ],
  ["covers_auto_enabled", plain("_coversAutoEnabled", (c) => c?.covers_auto_enabled ?? false)],
  [
    "covers_deploy_threshold",
    plain("_coversDeployThreshold", (c) => c?.covers_deploy_threshold ?? 1.5),
  ],
  ["covers_min_position", plain("_coversMinPosition", (c) => c?.covers_min_position ?? 0)],
  [
    "covers_override_minutes",
    plain("_coversOverrideMinutes", (c) => c?.covers_override_minutes ?? 60),
  ],
  ["cover_schedules", plain("_coverSchedules", (c) => c?.cover_schedules ?? [])],
  [
    "cover_schedule_selector_entity",
    plain("_coverScheduleSelectorEntity", (c) => c?.cover_schedule_selector_entity ?? ""),
  ],
  ["covers_night_close", plain("_coversNightClose", (c) => c?.covers_night_close ?? false)],
  ["covers_night_position", plain("_coversNightPosition", (c) => c?.covers_night_position ?? 0)],
  ["covers_snap_deploy", plain("_coversSnapDeploy", (c) => c?.covers_snap_deploy ?? false)],
  ["covers_window_hold", plain("_coversWindowHold", (c) => c?.covers_window_hold ?? false)],
  ["cover_orientations", plain("_coverOrientations", (c) => c?.cover_orientations ?? {})],
  [
    "covers_night_close_elevation",
    plain("_coversNightCloseElevation", (c) => c?.covers_night_close_elevation ?? 0),
  ],
  [
    "covers_night_close_offset_minutes",
    plain("_coversNightCloseOffsetMinutes", (c) => c?.covers_night_close_offset_minutes ?? 0),
  ],
  [
    "covers_outdoor_min_temp",
    plain("_coversOutdoorMinTemp", (c) => c?.covers_outdoor_min_temp ?? 10),
  ],
  ["cover_min_positions", plain("_coverMinPositions", (c) => c?.cover_min_positions ?? {})],
  ["ignore_presence", plain("_ignorePresence", (c) => c?.ignore_presence ?? false)],
  ["is_outdoor", plain("_isOutdoor", (c) => c?.is_outdoor ?? false)],
  [
    "valve_protection_exclude",
    asSet("_valveProtectionExclude", (c) => c?.valve_protection_exclude ?? []),
  ],
  [
    "heat_source_orchestration",
    plain("_heatSourceOrchestration", (c) => c?.heat_source_orchestration ?? false),
  ],
  [
    "heat_source_primary_delta",
    plain("_heatSourcePrimaryDelta", (c) => c?.heat_source_primary_delta ?? 1.5),
  ],
  [
    "heat_source_outdoor_threshold",
    plain("_heatSourceOutdoorThreshold", (c) => c?.heat_source_outdoor_threshold ?? 5.0),
  ],
  [
    "heat_source_ac_min_outdoor",
    plain("_heatSourceAcMinOutdoor", (c) => c?.heat_source_ac_min_outdoor ?? -15.0),
  ],
  [
    "heat_source_price_aware",
    plain("_heatSourcePriceAware", (c) => c?.heat_source_price_aware ?? false),
  ],
];

const sameValue = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

/**
 * How long a field saved here ignores polls that still show the old value. Covers a poll read
 * before the save; the backend may also store a value differently (devices get defaults), which
 * is taken over after this time.
 */
const UNCONFIRMED_MS = 15_000;

@customElement("rs-room-detail")
export class RsRoomDetail extends LitElement {
  @property({ attribute: false }) public area!: HassArea;
  @property({ attribute: false }) public config: RoomConfig | null = null;
  /** All rooms, so the schedule lists can say where else a helper is used. */
  @property({ attribute: false }) public rooms: Record<string, RoomConfig> = {};
  @property({ attribute: false }) public hass!: HomeAssistant;
  @property({ type: Boolean }) public presenceEnabled = false;
  /** A price source is set in the settings: shows the per-room price options. */
  @property({ type: Boolean }) public priceConfigured = false;
  @property({ attribute: false }) public presencePersons: string[] = [];
  @property({ type: Boolean }) public climateControlActive = true;
  /** Global: what rooms do while their schedule is off / everybody is away. */
  @property({ type: String }) public scheduleOffAction: "eco" | "off" = "eco";
  @property({ type: String }) public presenceAwayAction: PresenceAwayAction = "eco";

  @property({ type: Boolean }) public valveProtectionEnabled = false;
  @property({ type: String }) public controlMode: "mpc" | "bangbang" = "mpc";
  @property({ type: Boolean }) public coilDryEnabled = false;
  @property({ type: Number }) public coilDryMinutes = 20;
  @property({ type: String }) public coilDryMode = "fan_only";
  @property({ type: String }) public coilDryFanMode = "low";
  @property({ attribute: false }) public outdoorTemp: number | null = null;
  /** Global "No heating above" in °C. */
  @property({ type: Number }) public outdoorHeatingMax = 22;
  @property({ type: Boolean }) public vacationActive = false;
  @property({ attribute: false }) public vacationUntil: number | null = null;
  @property({ type: Boolean }) public moldDetectionEnabled = false;
  @property({ type: Boolean }) public moldPreventionEnabled = false;
  @property({ type: String }) public moldPreventionIntensityGlobal = "medium";

  @state() private _devices: DeviceConfig[] = [];
  @state() private _selectedTempSensor = "";
  @state() private _selectedHumiditySensor = "";
  @state() private _selectedOccupancySensors: Set<string> = new Set();
  @state() private _occupancyEcoEnabled = false;
  @state() private _preheatEnabled = true;
  @state() private _followDeviceSetpoint = false;
  @state() private _overrideDurationMode: OverrideDurationMode = "schedule";
  @state() private _overrideDurationMinutes = 120;
  @state() private _priceShift = 0;
  @state() private _heatSourcePriceAware = false;
  @state() private _occupancyEcoDelay = DEFAULT_OCCUPANCY_ECO_DELAY;
  @state() private _co2Sensor = "";
  @state() private _co2Threshold = DEFAULT_CO2_THRESHOLD;
  @state() private _vocSensor = "";
  @state() private _vocThreshold: number | null = null;
  @state() private _pm25Sensor = "";
  @state() private _pm25Threshold: number | null = DEFAULT_PM25_THRESHOLD;
  @state() private _pm10Sensor = "";
  @state() private _pm10Threshold: number | null = DEFAULT_PM10_THRESHOLD;
  @state() private _pm1Sensor = "";
  @state() private _pm1Threshold: number | null = null;
  @state() private _ventilationEntity = "";
  @state() private _humidityMax: number | null = null;
  @state() private _humidityMin: number | null = null;
  @state() private _ecoHumidify: number | null = null;
  @state() private _ecoDehumidify: number | null = null;
  @state() private _prehumidifyEnabled = true;
  @state() private _humidifierSetpointMode: "proportional" | "direct" = "proportional";
  @state() private _humidifierSetpointOffset = 0;
  @state() private _dehumidifierSetpointMode: "proportional" | "direct" = "proportional";
  @state() private _dehumidifierSetpointOffset = 0;
  @state() private _dehumidifierEntity = "";
  @state() private _humidifierEntity = "";
  @state() private _solarSensor = "";
  @state() private _roomFanEntity = "";
  @state() private _roomFanMode: RoomFanMode = "both";
  @state() private _acDryEnabled = true;
  @state() private _moldEnabled = true;
  @state() private _moldPreventionIntensity = "";
  @state() private _selectedWindowSensors: Set<string> = new Set();
  @state() private _windowOpenDelay = 0;
  @state() private _windowCloseDelay = 0;
  @state() private _climateMode: ClimateMode = "auto";
  @state() private _schedules: ScheduleEntry[] = [];
  @state() private _scheduleSelectorEntity = "";
  @state() private _humiditySchedules: ScheduleEntry[] = [];
  @state() private _humidityScheduleSelectorEntity = "";
  @state() private _acSchedules: ScheduleEntry[] = [];
  @state() private _acScheduleSelectorEntity = "";
  @state() private _ventilationSchedules: ScheduleEntry[] = [];
  @state() private _ventilationScheduleSelectorEntity = "";
  @state() private _ventilationScheduleMode: "force" | "gate" = "force";
  @state() private _comfortHeat = 21.0;
  @state() private _comfortCool = 24.0;
  @state() private _ecoHeat = 17.0;
  @state() private _awayHeat: number | null = null;
  @state() private _awayCool: number | null = null;
  @state() private _ecoCool = 27.0;
  @state() private _error = "";
  @state() private _dirty = false;
  @state() private _editing: EditableSection | null = null;
  @state() private _selectedPresencePersons: string[] = [];
  @state() private _displayName = "";
  @state() private _selectedCovers: Set<string> = new Set();
  @state() private _coversAutoEnabled = false;
  @state() private _coversDeployThreshold = 1.5;
  @state() private _coversMinPosition = 0;
  @state() private _coversOverrideMinutes = 60;
  @state() private _coverSchedules: CoverScheduleEntry[] = [];
  @state() private _coverScheduleSelectorEntity = "";
  @state() private _coversNightClose = false;
  @state() private _coversNightPosition = 0;
  @state() private _coversSnapDeploy = false;
  @state() private _coversWindowHold = false;
  @state() private _coverOrientations: Record<string, number> = {};
  @state() private _coversNightCloseElevation = 0;
  @state() private _coversNightCloseOffsetMinutes = 0;
  @state() private _coversOutdoorMinTemp: number | null = 10;
  @state() private _coverMinPositions: Record<string, number> = {};
  @state() private _ignorePresence = false;
  @state() private _isOutdoor = false;
  @state() private _valveProtectionExclude: Set<string> = new Set();
  @state() private _climateControlEnabled = true;
  @state() private _heatSourceOrchestration = false;
  @state() private _heatSourcePrimaryDelta = 1.5;
  @state() private _heatSourceOutdoorThreshold = 5.0;
  @state() private _heatSourceAcMinOutdoor = -15.0;
  @state() private _optimisticCoverResume = false;
  /** Override as the override control shows it (optimistic until the poll confirms). */
  @state() private _override: EffectiveOverride = NO_OVERRIDE;
  /** Device the device dialog opens with. */
  @state() private _focusDevice = "";
  @state() private _confirmDelete = false;
  @state() private _deleting = false;
  @state() private _deleteError = "";

  private _prevAreaId: string | null = null;
  /** Room fields as last read from the config (null before the room is stored). */
  private _stored: RoomFields | null = null;
  /** Room the `_stored` fields belong to: a save that ends after a room switch must not touch them. */
  private _storedArea: string | null = null;
  /** Fields saved here that no poll has shown yet: an answer read before the save is ignored for them. */
  private _unconfirmed = new Map<string, { value: unknown; at: number }>();
  private _saveDebounce?: ReturnType<typeof setTimeout>;

  static styles = [
    tokens,
    editDialogHelpStyles,
    css`
      :host {
        display: block;
        max-width: 1240px;
        margin: 0 auto;
      }

      .layout {
        display: grid;
        grid-template-columns: minmax(0, 1fr);
        gap: var(--rs-space-4);
        align-items: start;
      }

      .col {
        display: flex;
        flex-direction: column;
        gap: var(--rs-space-4);
        min-width: 0;
      }

      @media (min-width: 960px) {
        .layout {
          grid-template-columns: minmax(320px, 420px) minmax(0, 1fr);
        }

        /* sticky only while it fits; a taller column scrolls with the page */
        .col.left {
          position: sticky;
          top: var(--rs-sticky-top, 72px);
          max-height: calc(100vh - var(--rs-sticky-top, 72px) - 16px);
          overflow-y: auto;
          overscroll-behavior: contain;
          scrollbar-width: thin;
        }
      }

      .mode {
        padding: var(--rs-space-1) var(--rs-space-4) var(--rs-space-4);
      }

      .mode-label {
        font-size: var(--rs-font-sm);
        color: var(--secondary-text-color);
        margin: var(--rs-space-2) 0 6px;
      }

      .mode-desc {
        font-size: var(--rs-font-sm);
        color: var(--secondary-text-color);
        margin-top: var(--rs-space-2);
        line-height: 1.4;
      }

      .error {
        color: var(--rs-err-text);
        font-size: 13px;
      }
    `,
  ];

  connectedCallback() {
    super.connectedCallback();
    this._initFromConfig();
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    // Leaving the room within the debounce: send the change instead of dropping it
    this._flushSave();
  }

  willUpdate() {
    const currentAreaId = this.config?.area_id ?? this.area?.area_id ?? null;
    // The same element shows another room: the old room's pending edits go to the old room
    if (this._prevAreaId && currentAreaId !== this._prevAreaId) this._flushSave(this._prevAreaId);
  }

  updated(changedProps: Map<string, unknown>) {
    const currentAreaId = this.config?.area_id ?? this.area?.area_id ?? null;
    const areaChanged = currentAreaId !== this._prevAreaId;

    if (areaChanged) {
      this._initFromConfig();
      this._prevAreaId = currentAreaId;
    } else if (changedProps.has("config") && this.config) {
      if (this._stored === null && !this._dirty) this._initFromConfig();
      else this._adoptFromConfig();
    }

    if (
      changedProps.has("config") &&
      this._optimisticCoverResume &&
      !this.config?.live?.cover_auto_paused
    ) {
      this._optimisticCoverResume = false;
    }
  }

  private _initFromConfig() {
    const fields = Object.fromEntries(
      ROOM_FIELDS.map(([key, sync]) => [key, sync.read(this.config)]),
    );
    this._applyFields(fields);
    this._stored = this.config ? fields : null;
    this._storedArea = this.config?.area_id ?? this.area?.area_id ?? null;
    this._unconfirmed = new Map();
    this._dirty = false;
  }

  /** Fields changed elsewhere since the last poll and not here are taken over (see ROOM_FIELDS). */
  private _adoptFromConfig() {
    const incoming = Object.fromEntries(
      ROOM_FIELDS.map(([key, sync]) => [key, sync.read(this.config)]),
    );
    const stored: RoomFields = { ...(this._stored ?? {}) };
    const local = this._localFields();
    const adopt: RoomFields = {};
    const now = Date.now();
    for (const [key, value] of Object.entries(incoming)) {
      const sent = this._unconfirmed.get(key);
      if (sent) {
        if (!sameValue(value, sent.value) && now - sent.at < UNCONFIRMED_MS) continue;
        this._unconfirmed.delete(key);
      }
      if (!sameValue(value, stored[key]) && sameValue(local[key], stored[key])) adopt[key] = value;
      stored[key] = value;
    }
    this._applyFields(adopt);
    this._stored = stored;
  }

  private _applyFields(fields: RoomFields) {
    const self = this as unknown as Record<string, unknown>;
    for (const [key, sync] of ROOM_FIELDS) {
      if (!(key in fields)) continue;
      self[sync.prop] = sync.toState ? sync.toState(fields[key]) : fields[key];
    }
  }

  private _localFields(): RoomFields {
    const self = this as unknown as Record<string, unknown>;
    return Object.fromEntries(
      ROOM_FIELDS.map(([key, sync]) => {
        const state = self[sync.prop];
        return [key, sync.toPayload ? sync.toPayload(state) : state];
      }),
    );
  }

  private _openEdit = (section: EditableSection) => (e?: Event) => {
    e?.stopPropagation();
    this._focusDevice = "";
    this._editing = section;
  };

  private _onScheduleEditClick(e: CustomEvent<{ part?: ScheduleCardPart } | undefined>) {
    e.stopPropagation();
    this._focusDevice = "";
    this._editing = e.detail?.part ?? "schedule";
  }

  private _onDevicesEditClick(e: CustomEvent<{ entityId?: string } | undefined>) {
    e.stopPropagation();
    this._focusDevice = e.detail?.entityId ?? "";
    this._editing = "devices";
  }

  private _closeEdit = () => {
    this._editing = null;
    this._focusDevice = "";
  };

  private _onOverrideState(e: CustomEvent<EffectiveOverride>) {
    e.stopPropagation();
    this._override = e.detail;
  }

  private _onOpenAnalytics() {
    this.dispatchEvent(new CustomEvent("open-analytics", { bubbles: true, composed: true }));
  }

  private _onDeleteClick() {
    this._deleteError = "";
    this._confirmDelete = true;
  }

  private _onDeleteCancel = () => {
    if (this._deleting) return;
    this._confirmDelete = false;
  };

  private async _onDeleteConfirm() {
    this._deleting = true;
    this._deleteError = "";
    try {
      await this.hass.callWS({ type: "roommind/rooms/delete", area_id: this.area.area_id });
      this._confirmDelete = false;
      this.dispatchEvent(new CustomEvent("room-deleted", { bubbles: true, composed: true }));
    } catch (err) {
      const l = this.hass.language;
      this._deleteError = errorText(err, localize("detail.delete_error", l), l);
    } finally {
      this._deleting = false;
    }
  }

  render() {
    if (!this.area) return nothing;
    const l = this.hass.language;
    const outdoor = this._isOutdoor;

    return html`
      <div class="layout">
        <div class="col left">
          <rs-room-hero
            .hass=${this.hass}
            .area=${this.area}
            .config=${this.config}
            .isOutdoor=${outdoor}
            .overrideInfo=${this._override}
            .climateControlActive=${this.climateControlActive && this._climateControlEnabled}
            .controlMode=${this.controlMode}
            .outdoorTemp=${this.outdoorTemp}
            .vacationActive=${this.vacationActive}
            .vacationUntil=${this.vacationUntil}
            .presenceAwayAction=${this.presenceAwayAction}
            @display-name-changed=${this._onDisplayNameChanged}
          >
            ${
              this.config && !outdoor
                ? html`<rs-override-section
                    slot="control"
                    .hass=${this.hass}
                    .config=${this.config}
                    .climateMode=${this._climateMode}
                    .comfortHeat=${this._comfortHeat}
                    .comfortCool=${this._comfortCool}
                    .ecoHeat=${this._ecoHeat}
                    .ecoCool=${this._ecoCool}
                    .language=${l}
                    .disabled=${!(this.climateControlActive && this._climateControlEnabled)}
                    @override-state=${this._onOverrideState}
                  ></rs-override-section>`
                : nothing
            }
          </rs-room-hero>
          ${outdoor ? nothing : this._renderControlCard()}
        </div>
        <div class="col right">
          ${outdoor ? this._renderSensorsCard() : this._renderSectionCards()}
          ${this._renderRoomCard()}
          ${
            this._error && this._editing === null
              ? html`<div class="error" role="alert">${this._error}</div>`
              : nothing
          }
        </div>
      </div>
      ${this._renderEditDialog()} ${this._renderDeleteDialog()}
    `;
  }

  private _renderControlCard() {
    const l = this.hass.language;
    const ability = deviceAbilities(this._devices, this.hass);
    const judged = this._devices.length > 0;
    const autoDesc: TranslationKey =
      !judged || (ability.heat && ability.cool)
        ? "mode.auto_desc"
        : ability.heat
          ? "mode.auto_desc_heat"
          : "mode.auto_desc_cool";
    const modes: {
      value: ClimateMode;
      key: TranslationKey;
      icon: string;
      desc: TranslationKey;
      fits: boolean;
    }[] = [
      { value: "auto", key: "mode.auto", icon: "mdi:autorenew", desc: autoDesc, fits: true },
      {
        value: "heat_only",
        key: "mode.heat_only",
        icon: "mdi:fire",
        desc: ability.mixed ? "mode.heat_only_desc" : "mode.heat_only_desc_plain",
        fits: modeFits("heat_only", this._devices, ability),
      },
      {
        value: "cool_only",
        key: "mode.cool_only",
        icon: "mdi:snowflake",
        desc: this._devices.some((d) => d.type === "trv")
          ? "mode.cool_only_desc"
          : "mode.cool_only_desc_plain",
        fits: modeFits("cool_only", this._devices, ability),
      },
    ];
    const current = modes.find((m) => m.value === this._climateMode) ?? modes[0];
    // A stored mode the devices cannot do stays selected and says so; it is not rewritten
    const offered = modes.filter((m) => m.fits || m.value === current.value);
    const secondary = !this.climateControlActive
      ? localize("card.control_off_global", l)
      : localize(this._climateControlEnabled ? "detail.control.on" : "detail.control.off", l);
    return html`<rs-list-card>
      <rs-list-row
        switch
        icon="mdi:power"
        .iconColor=${this._climateControlEnabled && this.climateControlActive ? "var(--primary-color)" : ""}
        .heading=${localize("room.climate_control_toggle", l)}
        .secondary=${secondary}
        .checked=${this._climateControlEnabled}
        @toggle-changed=${this._onClimateControlToggle}
      ></rs-list-row>
      <div class="mode">
        <div class="mode-label">${localize("room.section.climate_mode", l)}</div>
        <rs-segmented
          .label=${localize("room.section.climate_mode", l)}
          .options=${offered.map((m) => ({ value: m.value, label: localize(m.key, l), icon: m.icon }))}
          .value=${this._climateMode}
          @value-changed=${this._onModeChanged}
        ></rs-segmented>
        <div class="mode-desc">
          ${localize(current.fits ? current.desc : "mode.unsupported", l)}
        </div>
      </div>
    </rs-list-card>`;
  }

  private _renderSectionCards() {
    const l = this.hass.language;
    const live = this.config?.live;
    const deviceCount =
      this._devices.length + (this._humidifierEntity ? 1 : 0) + (this._dehumidifierEntity ? 1 : 0);
    return html`
      <rs-list-card
        .heading=${localize("room.section.schedule", l)}
        @edit-click=${this._onScheduleEditClick}
      >
        <rs-schedule-settings
          .hass=${this.hass}
          .rooms=${this.rooms}
          .roomId=${this.area.area_id}
          .schedules=${this._schedules}
          .scheduleSelectorEntity=${this._scheduleSelectorEntity}
          .activeScheduleIndex=${live?.active_schedule_index ?? -1}
          .comfortHeat=${this._comfortHeat}
          .comfortCool=${this._comfortCool}
          .ecoHeat=${this._ecoHeat}
          .ecoCool=${this._ecoCool}
          .awayHeat=${this._awayHeat}
          .awayCool=${this._awayCool}
          .climateMode=${this._climateMode}
          .hasHumidifier=${Boolean(this._humidifierEntity)}
          .hasDehumidifier=${Boolean(this._dehumidifierEntity)}
          .comfortHumidify=${this._humidityMin}
          .comfortDehumidify=${this._humidityMax}
          .ecoHumidify=${this._ecoHumidify}
          .ecoDehumidify=${this._ecoDehumidify}
          .prehumidifyEnabled=${this._prehumidifyEnabled}
          .scheduleTempWarnings=${live?.schedule_temp_warnings ?? []}
          .preheatEnabled=${this._preheatEnabled}
          .followDeviceSetpoint=${this._followDeviceSetpoint}
          .overrideDurationMode=${this._overrideDurationMode}
          .overrideDurationMinutes=${this._overrideDurationMinutes}
          .priceShift=${this._priceShift}
          .priceConfigured=${this.priceConfigured}
          .preheatSides=${this._preheatSides()}
          .scheduleOffAction=${this.scheduleOffAction}
          .presenceAwayAction=${this.presenceAwayAction}
          .presenceActive=${this._presenceActive()}
          .occupancyEco=${this._occupancyEcoEnabled && this._selectedOccupancySensors.size > 0}
          .editing=${false}
          @preheat-changed=${this._onPreheatChanged}
          @follow-device-setpoint-changed=${this._onFollowDeviceSetpointChanged}
          @eco-humidify-changed=${this._onEcoHumidifyChanged}
        ></rs-schedule-settings>
      </rs-list-card>

      ${this._renderExtraSchedulesCard()}

      <rs-list-card
        .heading=${localize("room.section.devices", l)}
        .aside=${deviceCount ? localize(deviceCount === 1 ? "detail.devices.count_one" : "detail.devices.count", l, { count: deviceCount }) : ""}
        @edit-click=${this._onDevicesEditClick}
      >
        <rs-device-section
          .hass=${this.hass}
          .area=${this.area}
          .editing=${false}
          .devices=${this._devices}
          .selectedTempSensor=${this._selectedTempSensor}
          .humiditySensor=${this._selectedHumiditySensor}
          .humidifierEntity=${this._humidifierEntity}
          .dehumidifierEntity=${this._dehumidifierEntity}
          .humidityMin=${this._humidityMin}
          .humidityMax=${this._humidityMax}
          .ecoHumidify=${this._ecoHumidify}
          .ecoDehumidify=${this._ecoDehumidify}
          .prehumidifyEnabled=${this._prehumidifyEnabled}
          .humidifierSetpointMode=${this._humidifierSetpointMode}
          .humidifierSetpointOffset=${this._humidifierSetpointOffset}
          .dehumidifierSetpointMode=${this._dehumidifierSetpointMode}
          .dehumidifierSetpointOffset=${this._dehumidifierSetpointOffset}
          .live=${live}
          .valveProtectionExclude=${this._valveProtectionExclude}
          .valveProtectionEnabled=${this.valveProtectionEnabled}
          .coilDryEnabledGlobal=${this.coilDryEnabled}
          .coilDryMinutesGlobal=${this.coilDryMinutes}
          .coilDryModeGlobal=${this.coilDryMode}
          .coilDryFanModeGlobal=${this.coilDryFanMode}
        ></rs-device-section>
      </rs-list-card>

      ${this._renderSensorsCard()}
      ${
        this.presenceEnabled || this._selectedPresencePersons.length > 0 || this._ignorePresence
          ? html`<rs-list-card
              .heading=${localize("room.section.presence", l)}
              .info=${localize("presence.persons_info", l)}
              @edit-click=${this._openEdit("presence")}
            >
              <rs-presence-section
                .hass=${this.hass}
                .presenceEnabled=${this.presenceEnabled}
                .presencePersons=${this.presencePersons}
                .selectedPresencePersons=${this._selectedPresencePersons}
                .ignorePresence=${this._ignorePresence}
                .awayAction=${this.presenceAwayAction}
                .editing=${false}
                .language=${l}
              ></rs-presence-section>
            </rs-list-card>`
          : nothing
      }

      <rs-list-card
        .heading=${localize("room.section.covers", l)}
        @edit-click=${this._openEdit("covers")}
      >
        <rs-covers-section
          .hass=${this.hass}
          .area=${this.area}
          .editing=${false}
          .selectedCovers=${this._selectedCovers}
          .autoEnabled=${this._coversAutoEnabled}
          .forcedReason=${live?.cover_forced_reason ?? ""}
          .coverReason=${live?.cover_reason ?? ""}
          .autoPaused=${this._optimisticCoverResume ? false : (live?.cover_auto_paused ?? false)}
          .overrideUntil=${live?.cover_override_until ?? null}
          .coverOrientations=${this._coverOrientations}
          .coverMinPositions=${this._coverMinPositions}
          @cover-resume-auto=${this._onCoverResumeAuto}
        ></rs-covers-section>
      </rs-list-card>

      ${
        this._selectedTempSensor &&
        this._climateMode !== "cool_only" &&
        this._devices.some((d) => d.type === "trv") &&
        this._devices.some((d) => d.type === "ac")
          ? html`<rs-list-card
              .heading=${localize("room.section.heat_source", l)}
              @edit-click=${this._openEdit("heatSource")}
            >
              <rs-heat-source-section
                .hass=${this.hass}
                .editing=${false}
                .enabled=${this._heatSourceOrchestration}
                .primaryDelta=${this._heatSourcePrimaryDelta}
                .outdoorThreshold=${this._heatSourceOutdoorThreshold}
                .acMinOutdoor=${this._heatSourceAcMinOutdoor}
                .priceAware=${this._heatSourcePriceAware}
                .priceConfigured=${this.priceConfigured}
                .outdoorTemp=${this.outdoorTemp}
                .climateMode=${this._climateMode}
                .acCoolOnly=${this._acHeatingLocked()}
              ></rs-heat-source-section>
            </rs-list-card>`
          : nothing
      }
    `;
  }

  private _renderSensorsCard() {
    const l = this.hass.language;
    return html`<rs-list-card
      .heading=${localize("room.section.sensors", l)}
      @edit-click=${this._openEdit("sensors")}
    >
      <rs-sensor-section
        .hass=${this.hass}
        .area=${this.area}
        .editing=${false}
        .outdoor=${this._isOutdoor}
        .temperatureSensor=${this._selectedTempSensor}
        .humiditySensor=${this._selectedHumiditySensor}
        .occupancySensors=${this._selectedOccupancySensors}
        .occupancyEcoEnabled=${this._occupancyEcoEnabled}
        .occupancyEcoDelay=${this._occupancyEcoDelay}
        .co2Sensor=${this._co2Sensor}
        .co2Threshold=${this._co2Threshold}
        .vocSensor=${this._vocSensor}
        .vocThreshold=${this._vocThreshold}
        .pm25Sensor=${this._pm25Sensor}
        .pm25Threshold=${this._pm25Threshold}
        .pm10Sensor=${this._pm10Sensor}
        .pm10Threshold=${this._pm10Threshold}
        .pm1Sensor=${this._pm1Sensor}
        .pm1Threshold=${this._pm1Threshold}
        .ventilationEntity=${this._ventilationEntity}
        .humidityMax=${this._humidityMax}
        .humidityMin=${this._humidityMin}
        .ecoHumidify=${this._ecoHumidify}
        .ecoDehumidify=${this._ecoDehumidify}
        .prehumidifyEnabled=${this._prehumidifyEnabled}
        .humidifierSetpointMode=${this._humidifierSetpointMode}
        .humidifierSetpointOffset=${this._humidifierSetpointOffset}
        .dehumidifierSetpointMode=${this._dehumidifierSetpointMode}
        .dehumidifierSetpointOffset=${this._dehumidifierSetpointOffset}
        .dehumidifierEntity=${this._dehumidifierEntity}
        .humidifierEntity=${this._humidifierEntity}
        .solarSensor=${this._solarSensor}
        .roomFanEntity=${this._roomFanEntity}
        .roomFanMode=${this._roomFanMode}
        .roomFanChoice=${this._roomFanChoice()}
        .acDryEnabled=${this._acDryEnabled}
        .acDryChoice=${this._acDryChoice()}
        .acDryHeatOnly=${this._climateMode === "heat_only" && this._devices.some((d) => d.type === "ac")}
        .moldDetectionEnabled=${this.moldDetectionEnabled}
        .moldPreventionEnabled=${this.moldPreventionEnabled}
        .moldPreventionIntensityGlobal=${this.moldPreventionIntensityGlobal}
        .moldEnabled=${this._moldEnabled}
        .moldPreventionIntensity=${this._moldPreventionIntensity}
        .live=${this.config?.live}
        .windowSensors=${this._selectedWindowSensors}
        .windowOpenDelay=${this._windowOpenDelay}
        .windowCloseDelay=${this._windowCloseDelay}
        .heatingSystemType=${resolveHeatingSystemType(this._devices)}
        .language=${l}
      ></rs-sensor-section>
    </rs-list-card>`;
  }

  /** Outdoor flag, analytics and removal: there for every room, outdoor ones included. */
  private _renderRoomCard() {
    const l = this.hass.language;
    return html`<rs-list-card>
      <rs-list-row
        switch
        icon="mdi:tree"
        .heading=${localize("room.outdoor_toggle", l)}
        .secondary=${localize("room.outdoor_hint", l)}
        .checked=${this._isOutdoor}
        @toggle-changed=${this._onOutdoorToggle}
      ></rs-list-row>
      ${
        this.config
          ? html`<rs-list-row
                clickable
                chevron
                icon="mdi:chart-line"
                .heading=${localize("detail.analytics", l)}
                .secondary=${localize(
                  this._isOutdoor ? "detail.analytics_sub_outdoor" : "detail.analytics_sub",
                  l,
                )}
                @row-click=${this._onOpenAnalytics}
              ></rs-list-row>
              <rs-list-row
                clickable
                variant="danger"
                icon="mdi:delete-outline"
                .heading=${localize("detail.delete", l)}
                .secondary=${localize("detail.delete_sub", l)}
                @row-click=${this._onDeleteClick}
              ></rs-list-row>`
          : nothing
      }
    </rs-list-card>`;
  }

  private _renderDeleteDialog() {
    if (!this._confirmDelete) return nothing;
    const l = this.hass.language;
    const name = this.config?.display_name || this.area.name;
    return html`<rs-confirm-dialog
      open
      icon="mdi:delete-outline"
      .heading=${localize("detail.delete_title", l)}
      .message=${localize("detail.delete_body", l, { name })}
      .confirmLabel=${localize("detail.delete_confirm", l)}
      .busy=${this._deleting}
      .error=${this._deleteError}
      @cancel=${this._onDeleteCancel}
      @confirm=${this._onDeleteConfirm}
    ></rs-confirm-dialog>`;
  }

  private _renderEditDialog() {
    if (this._editing === null) return nothing;
    const lang = this.hass.language;

    switch (this._editing) {
      case "schedule":
        return html`<rs-edit-dialog
          open
          icon="mdi:calendar-clock"
          .heading=${localize("detail.schedule.dialog_schedule", lang)}
          hasInfo
          .error=${this._error}
          @rs-dialog-closed=${this._closeEdit}
        >
          ${scheduleHelp(lang)}
          <rs-schedule-settings
            .hass=${this.hass}
            .schedules=${this._schedules}
            .scheduleSelectorEntity=${this._scheduleSelectorEntity}
            .activeScheduleIndex=${this.config?.live?.active_schedule_index ?? -1}
            .comfortHeat=${this._comfortHeat}
            .comfortCool=${this._comfortCool}
            .ecoHeat=${this._ecoHeat}
            .ecoCool=${this._ecoCool}
            .climateMode=${this._climateMode}
            .scheduleTempWarnings=${this.config?.live?.schedule_temp_warnings ?? []}
            .editing=${true}
            .roomName=${this._displayName || this.area.name}
            .rooms=${this.rooms}
            .roomId=${this.area.area_id}
            @schedules-changed=${this._onSchedulesChanged}
            @schedule-selector-changed=${this._onScheduleSelectorChanged}
            @open-schedule-editor=${this._onOpenScheduleEditor}
          ></rs-schedule-settings>
        </rs-edit-dialog>`;
      case "extraSchedules": {
        const t = (pl: string, en: string) => trUi(pl, en);
        const humEid = this._humiditySchedules[0]?.entity_id ?? "";
        const acEid = this._acSchedules[0]?.entity_id ?? "";
        const ventEid = this._ventilationSchedules[0]?.entity_id ?? "";
        return html`<rs-edit-dialog
          open
          icon="mdi:calendar-multiselect"
          .heading=${t(
            "Harmonogramy: Nawilżanie, Klimatyzacja i Wentylacja",
            "Schedules: Humidification, AC & Ventilation",
          )}
          .error=${this._error}
          @rs-dialog-closed=${this._closeEdit}
        >
          <div style="display:flex;flex-direction:column;gap:18px">
            <section class="group">
              <h4 class="group-title">${t("Harmonogram nawilżania", "Humidification schedule")}</h4>
              <ha-entity-picker
                .hass=${this.hass}
                .includeDomains=${["schedule"]}
                .label=${t("Encja harmonogramu nawilżania (schedule.*)", "Humidification schedule entity")}
                .value=${humEid}
                @value-changed=${(e: CustomEvent) => {
                  const v = (e.detail?.value as string) ?? "";
                  this._humiditySchedules = v ? [{ entity_id: v }] : [];
                  this._autoSave();
                }}
              ></ha-entity-picker>
              ${
                humEid
                  ? html`<ha-button
                      appearance="plain"
                      @click=${() =>
                        void this._onOpenScheduleEditor(
                          new CustomEvent("open-schedule-editor", {
                            detail: { entityId: humEid, kind: "humidity" },
                          }),
                        )}
                    >
                      ${t("Edytuj godziny nawilżania", "Edit humidification blocks")}
                    </ha-button>`
                  : nothing
              }
            </section>

            <section class="group">
              <h4 class="group-title">
                ${t("Harmonogram klimatyzacji (AC)", "Air Conditioning (AC) schedule")}
              </h4>
              <ha-entity-picker
                .hass=${this.hass}
                .includeDomains=${["schedule"]}
                .label=${t("Encja harmonogramu klimatyzacji (schedule.*)", "AC cooling schedule entity")}
                .value=${acEid}
                @value-changed=${(e: CustomEvent) => {
                  const v = (e.detail?.value as string) ?? "";
                  this._acSchedules = v ? [{ entity_id: v }] : [];
                  this._autoSave();
                }}
              ></ha-entity-picker>
              ${
                acEid
                  ? html`<ha-button
                      appearance="plain"
                      @click=${() =>
                        void this._onOpenScheduleEditor(
                          new CustomEvent("open-schedule-editor", {
                            detail: { entityId: acEid, kind: "ac" },
                          }),
                        )}
                    >
                      ${t("Edytuj godziny klimatyzacji", "Edit AC blocks")}
                    </ha-button>`
                  : nothing
              }
            </section>

            <section class="group">
              <h4 class="group-title">${t("Harmonogram wentylacji", "Ventilation schedule")}</h4>
              <ha-entity-picker
                .hass=${this.hass}
                .includeDomains=${["schedule"]}
                .label=${t("Encja harmonogramu wentylacji (schedule.*)", "Ventilation schedule entity")}
                .value=${ventEid}
                @value-changed=${(e: CustomEvent) => {
                  const v = (e.detail?.value as string) ?? "";
                  this._ventilationSchedules = v ? [{ entity_id: v }] : [];
                  this._autoSave();
                }}
              ></ha-entity-picker>
              ${
                ventEid
                  ? html`<rs-segmented
                        wrap
                        .label=${t("Tryb harmonogramu wentylacji", "Ventilation schedule mode")}
                        .options=${[
                          {
                            value: "force",
                            label: t("Włączaj wg harmonogramu", "Run on schedule (force)"),
                          },
                          {
                            value: "gate",
                            label: t("Tylko zezwalaj (bramka AQ)", "Allow only in schedule (gate)"),
                          },
                        ]}
                        .value=${this._ventilationScheduleMode}
                        @value-changed=${(e: CustomEvent<{ value: string }>) => {
                          this._ventilationScheduleMode =
                            e.detail.value === "gate" ? "gate" : "force";
                          this._autoSave();
                        }}
                      ></rs-segmented>
                      <ha-button
                        appearance="plain"
                        @click=${() =>
                          void this._onOpenScheduleEditor(
                            new CustomEvent("open-schedule-editor", {
                              detail: { entityId: ventEid, kind: "ventilation" },
                            }),
                          )}
                      >
                        ${t("Edytuj godziny wentylacji", "Edit ventilation blocks")}
                      </ha-button>`
                  : nothing
              }
            </section>
          </div>
        </rs-edit-dialog>`;
      }
      case "temperatures":
        return html`<rs-edit-dialog
          open
          icon="mdi:thermometer"
          .heading=${localize(
            this.presenceAwayAction === "away"
              ? "detail.schedule.dialog_temps_away"
              : "detail.schedule.dialog_temps",
            lang,
          )}
          hasInfo
          .error=${this._error}
          @rs-dialog-closed=${this._closeEdit}
        >
          ${temperaturesHelp(lang)}
          <rs-target-temps
            .hass=${this.hass}
            .comfortHeat=${this._comfortHeat}
            .comfortCool=${this._comfortCool}
            .ecoHeat=${this._ecoHeat}
            .ecoCool=${this._ecoCool}
            .showAway=${this.presenceAwayAction === "away"}
            .awayHeat=${this._awayHeat}
            .awayCool=${this._awayCool}
            .climateMode=${this._climateMode}
            .hasHumidifier=${Boolean(this._humidifierEntity)}
            .hasDehumidifier=${Boolean(this._dehumidifierEntity)}
            .comfortHumidify=${this._humidityMin}
            .comfortDehumidify=${this._humidityMax}
            .ecoHumidify=${this._ecoHumidify}
            .ecoDehumidify=${this._ecoDehumidify}
            @away-heat-changed=${this._onAwayHeatChanged}
            @away-cool-changed=${this._onAwayCoolChanged}
            @comfort-heat-changed=${this._onComfortHeatChanged}
            @comfort-cool-changed=${this._onComfortCoolChanged}
            @eco-heat-changed=${this._onEcoHeatChanged}
            @eco-cool-changed=${this._onEcoCoolChanged}
            @comfort-humidify-changed=${this._onComfortHumidifyChanged}
            @comfort-dehumidify-changed=${this._onComfortDehumidifyChanged}
            @eco-humidify-changed=${this._onEcoHumidifyChanged}
            @eco-dehumidify-changed=${this._onEcoDehumidifyChanged}
          ></rs-target-temps>
        </rs-edit-dialog>`;
      case "price":
        return html`<rs-edit-dialog
          open
          icon="mdi:cash-clock"
          .heading=${localize("schedule.price_shift_label", lang)}
          hasInfo
          .error=${this._error}
          @rs-dialog-closed=${this._closeEdit}
        >
          ${priceHelp(lang)}
          <rs-price-shift
            .hass=${this.hass}
            .priceShift=${this._priceShift}
            .climateMode=${this._climateMode}
            .priceLevel=${this.config?.live?.price_level ?? null}
            .shiftHeat=${this.config?.live?.price_shift_heat ?? 0}
            .shiftCool=${this.config?.live?.price_shift_cool ?? 0}
            @price-shift-changed=${this._onPriceShiftChanged}
          ></rs-price-shift>
        </rs-edit-dialog>`;
      case "manual":
        return html`<rs-edit-dialog
          open
          icon="mdi:hand-back-right-outline"
          .heading=${localize("schedule.manual_title", lang)}
          .error=${this._error}
          @rs-dialog-closed=${this._closeEdit}
        >
          <rs-field
            .label=${localize("schedule.manual_duration_label", lang)}
            .hint=${
              this._overrideDurationMode === "schedule" && this._schedules.length === 0
                ? `${localize("schedule.manual_hint", lang)} ${localize("schedule.manual_no_schedule", lang)}`
                : localize("schedule.manual_hint", lang)
            }
          >
            <rs-segmented
              wrap
              .label=${localize("schedule.manual_duration_label", lang)}
              .options=${(["schedule", "minutes", "permanent"] as const).map((v) => ({
                value: v,
                label: localize(`schedule.manual_duration_${v}`, lang),
              }))}
              .value=${this._overrideDurationMode}
              @value-changed=${(e: CustomEvent<{ value: string }>) => {
                const v = e.detail.value as OverrideDurationMode;
                if (!v || v === this._overrideDurationMode) return;
                this._overrideDurationMode = v;
                this._autoSave();
              }}
            ></rs-segmented>
          </rs-field>
          ${
            this._overrideDurationMode === "minutes"
              ? html`<rs-number-field
                  style="margin-top: 16px"
                  .label=${localize("schedule.manual_minutes_label", lang)}
                  suffix="min"
                  .min=${5}
                  .max=${1440}
                  .step=${5}
                  .value=${this._overrideDurationMinutes}
                  @value-changed=${(e: CustomEvent<{ value: number }>) => {
                    this._overrideDurationMinutes = e.detail.value;
                    this._autoSave();
                  }}
                ></rs-number-field>`
              : nothing
          }
        </rs-edit-dialog>`;
      case "devices":
        return html`<rs-edit-dialog
          open
          icon="mdi:power-plug"
          .heading=${localize("room.section.devices", lang)}
          hasInfo
          .error=${this._error}
          @rs-dialog-closed=${this._closeEdit}
        >
          ${devicesHelp(lang)}
          <rs-device-section
            .hass=${this.hass}
            .area=${this.area}
            .editing=${true}
            .focusEntity=${this._focusDevice}
            .devices=${this._devices}
            .selectedTempSensor=${this._selectedTempSensor}
            .humiditySensor=${this._selectedHumiditySensor}
            .humidifierEntity=${this._humidifierEntity}
            .dehumidifierEntity=${this._dehumidifierEntity}
            .humidityMin=${this._humidityMin}
            .humidityMax=${this._humidityMax}
            .ecoHumidify=${this._ecoHumidify}
            .ecoDehumidify=${this._ecoDehumidify}
            .prehumidifyEnabled=${this._prehumidifyEnabled}
            .humidifierSetpointMode=${this._humidifierSetpointMode}
            .humidifierSetpointOffset=${this._humidifierSetpointOffset}
            .dehumidifierSetpointMode=${this._dehumidifierSetpointMode}
            .dehumidifierSetpointOffset=${this._dehumidifierSetpointOffset}
            .live=${this.config?.live}
            .valveProtectionExclude=${this._valveProtectionExclude}
            .valveProtectionEnabled=${this.valveProtectionEnabled}
            .coilDryEnabledGlobal=${this.coilDryEnabled}
            .coilDryMinutesGlobal=${this.coilDryMinutes}
            .coilDryModeGlobal=${this.coilDryMode}
            .coilDryFanModeGlobal=${this.coilDryFanMode}
            @device-changed=${this._onDeviceChanged}
            @sensor-changed=${this._onSensorChanged}
            @valve-protection-exclude-toggle=${this._onValveProtectionExcludeToggle}
          ></rs-device-section>
        </rs-edit-dialog>`;
      case "sensors":
        return html`<rs-edit-dialog
          open
          icon="mdi:thermometer"
          .heading=${localize("room.section.sensors", lang)}
          hasInfo
          .error=${this._error}
          @rs-dialog-closed=${this._closeEdit}
        >
          ${sensorsHelp(lang)}
          <rs-sensor-section
            .hass=${this.hass}
            .area=${this.area}
            .editing=${true}
            .outdoor=${this._isOutdoor}
            .temperatureSensor=${this._selectedTempSensor}
            .humiditySensor=${this._selectedHumiditySensor}
            .occupancySensors=${this._selectedOccupancySensors}
            .occupancyEcoEnabled=${this._occupancyEcoEnabled}
            .occupancyEcoDelay=${this._occupancyEcoDelay}
            .co2Sensor=${this._co2Sensor}
            .co2Threshold=${this._co2Threshold}
            .vocSensor=${this._vocSensor}
            .vocThreshold=${this._vocThreshold}
            .pm25Sensor=${this._pm25Sensor}
            .pm25Threshold=${this._pm25Threshold}
            .pm10Sensor=${this._pm10Sensor}
            .pm10Threshold=${this._pm10Threshold}
            .pm1Sensor=${this._pm1Sensor}
            .pm1Threshold=${this._pm1Threshold}
            .ventilationEntity=${this._ventilationEntity}
            .humidityMax=${this._humidityMax}
            .humidityMin=${this._humidityMin}
            .dehumidifierEntity=${this._dehumidifierEntity}
            .humidifierEntity=${this._humidifierEntity}
            .solarSensor=${this._solarSensor}
            .roomFanEntity=${this._roomFanEntity}
            .roomFanMode=${this._roomFanMode}
            .roomFanChoice=${this._roomFanChoice()}
            .acDryEnabled=${this._acDryEnabled}
            .acDryChoice=${this._acDryChoice()}
            .acDryHeatOnly=${this._climateMode === "heat_only" && this._devices.some((d) => d.type === "ac")}
            .moldDetectionEnabled=${this.moldDetectionEnabled}
            .moldPreventionEnabled=${this.moldPreventionEnabled}
            .moldPreventionIntensityGlobal=${this.moldPreventionIntensityGlobal}
            .moldEnabled=${this._moldEnabled}
            .moldPreventionIntensity=${this._moldPreventionIntensity}
            .live=${this.config?.live}
            .windowSensors=${this._selectedWindowSensors}
            .windowOpenDelay=${this._windowOpenDelay}
            .windowCloseDelay=${this._windowCloseDelay}
            .heatingSystemType=${resolveHeatingSystemType(this._devices)}
            .language=${this.hass.language}
            @sensor-changed=${this._onSensorChanged}
          ></rs-sensor-section>
        </rs-edit-dialog>`;
      case "presence":
        return html`<rs-edit-dialog
          open
          icon="mdi:home-account"
          .heading=${localize("room.section.presence", lang)}
          hasInfo
          .error=${this._error}
          @rs-dialog-closed=${this._closeEdit}
        >
          ${presenceHelp(lang)}
          <rs-presence-section
            .hass=${this.hass}
            .presenceEnabled=${this.presenceEnabled}
            .presencePersons=${this.presencePersons}
            .selectedPresencePersons=${this._selectedPresencePersons}
            .ignorePresence=${this._ignorePresence}
            .awayAction=${this.presenceAwayAction}
            .editing=${true}
            .language=${this.hass.language}
            @presence-persons-changed=${this._onPresencePersonsChanged}
            @ignore-presence-changed=${this._onIgnorePresenceChanged}
          ></rs-presence-section>
        </rs-edit-dialog>`;
      case "covers":
        return html`<rs-edit-dialog
          open
          icon="mdi:blinds-horizontal"
          .heading=${localize("room.section.covers", lang)}
          hasInfo
          .error=${this._error}
          @rs-dialog-closed=${this._closeEdit}
        >
          ${coversHelp(lang)}
          <rs-covers-section
            @open-schedule-editor=${this._onOpenScheduleEditor}
            .rooms=${this.rooms}
            .hass=${this.hass}
            .area=${this.area}
            .editing=${true}
            .selectedCovers=${this._selectedCovers}
            .autoEnabled=${this._coversAutoEnabled}
            .deployThreshold=${this._coversDeployThreshold}
            .minPosition=${this._coversMinPosition}
            .overrideMinutes=${this._coversOverrideMinutes}
            .coverSchedules=${this._coverSchedules}
            .coverScheduleSelectorEntity=${this._coverScheduleSelectorEntity}
            .activeCoverScheduleIndex=${this.config?.live?.active_cover_schedule_index ?? -1}
            .nightClose=${this._coversNightClose}
            .nightPosition=${this._coversNightPosition}
            .snapDeploy=${this._coversSnapDeploy}
            .forcedReason=${this.config?.live?.cover_forced_reason ?? ""}
            .coverReason=${this.config?.live?.cover_reason ?? ""}
            .windowHold=${this._coversWindowHold}
            .hasWindowSensors=${this._selectedWindowSensors.size > 0}
            .autoPaused=${
              this._optimisticCoverResume ? false : (this.config?.live?.cover_auto_paused ?? false)
            }
            .overrideUntil=${this.config?.live?.cover_override_until ?? null}
            .coverOrientations=${this._coverOrientations}
            .nightCloseElevation=${this._coversNightCloseElevation}
            .nightCloseOffsetMinutes=${this._coversNightCloseOffsetMinutes}
            .outdoorMinTemp=${this._coversOutdoorMinTemp}
            .coverMinPositions=${this._coverMinPositions}
            @covers-toggle=${this._onCoversToggle}
            @setting-changed=${this._onCoverSettingChanged}
            @cover-resume-auto=${this._onCoverResumeAuto}
          ></rs-covers-section>
        </rs-edit-dialog>`;
      case "heatSource":
        return html`<rs-edit-dialog
          open
          icon="mdi:swap-horizontal"
          .heading=${localize("room.section.heat_source", lang)}
          hasInfo
          .error=${this._error}
          @rs-dialog-closed=${this._closeEdit}
        >
          ${heatSourceHelp(lang)}
          <rs-heat-source-section
            .hass=${this.hass}
            .editing=${true}
            .enabled=${this._heatSourceOrchestration}
            .primaryDelta=${this._heatSourcePrimaryDelta}
            .outdoorThreshold=${this._heatSourceOutdoorThreshold}
            .acMinOutdoor=${this._heatSourceAcMinOutdoor}
            .priceAware=${this._heatSourcePriceAware}
            .priceConfigured=${this.priceConfigured}
            .outdoorTemp=${this.outdoorTemp}
            .climateMode=${this._climateMode}
            .acCoolOnly=${this._acHeatingLocked()}
            @setting-changed=${this._onHeatSourceSettingChanged}
          ></rs-heat-source-section>
        </rs-edit-dialog>`;
    }
  }

  // ---- Child event handlers ----

  private _onModeChanged(e: CustomEvent<{ value: ClimateMode }>) {
    e.stopPropagation();
    this._climateMode = e.detail.value;
    this._autoSave();
  }

  /**
   * The schedule dialog opens the editor page: a pending room save (e.g. the just created
   * helper's assignment) goes out first, the page switch unmounts this element.
   */
  private _renderExtraSchedulesCard() {
    const l = this.hass.language;
    const t = (pl: string, en: string) => tr(l, pl, en);
    const hasAc = this._devices.some((d) => d.type === "ac");
    const hasHum = Boolean(
      this._humidifierEntity ||
      this._dehumidifierEntity ||
      this._humidityMin != null ||
      this._humidityMax != null ||
      this._humiditySchedules.length > 0,
    );
    const hasVent = Boolean(this._ventilationEntity || this._ventilationSchedules.length > 0);
    if (!hasAc && !hasHum && !hasVent) return nothing;

    const labelOf = (list: ScheduleEntry[]) => {
      const eid = list[0]?.entity_id;
      if (!eid) return t("Brak (używa głównego lub progów)", "None (uses main schedule or limits)");
      return (this.hass.states[eid]?.attributes?.friendly_name as string) || eid;
    };

    return html`<rs-list-card
      .heading=${t(
        "Harmonogramy: Nawilżanie / Klimatyzacja / Wentylacja",
        "Schedules: Humidification / AC / Ventilation",
      )}
      @edit-click=${this._openEdit("extraSchedules")}
    >
      ${
        hasHum
          ? html`<rs-list-row
              clickable
              chevron
              icon="mdi:air-humidifier"
              .heading=${t("Harmonogram nawilżania", "Humidification schedule")}
              .secondary=${labelOf(this._humiditySchedules)}
              @row-click=${this._openEdit("extraSchedules")}
            ></rs-list-row>`
          : nothing
      }
      ${
        hasAc
          ? html`<rs-list-row
              clickable
              chevron
              icon="mdi:snowflake"
              .heading=${t("Harmonogram klimatyzacji (AC)", "AC cooling schedule")}
              .secondary=${labelOf(this._acSchedules)}
              @row-click=${this._openEdit("extraSchedules")}
            ></rs-list-row>`
          : nothing
      }
      ${
        hasVent
          ? html`<rs-list-row
              clickable
              chevron
              icon="mdi:fan"
              .heading=${t("Harmonogram wentylacji", "Ventilation schedule")}
              .secondary=${`${labelOf(this._ventilationSchedules)}${
                this._ventilationSchedules.length > 0
                  ? ` · ${
                      this._ventilationScheduleMode === "gate"
                        ? t("bramka AQ", "gate")
                        : t("wymuszony", "force")
                    }`
                  : ""
              }`}
              @row-click=${this._openEdit("extraSchedules")}
            ></rs-list-row>`
          : nothing
      }
    </rs-list-card>`;
  }

  private async _onOpenScheduleEditor(
    e: CustomEvent<{
      entityId: string;
      kind?: "climate" | "ac" | "humidity" | "ventilation" | "cover";
    }>,
  ) {
    e.stopPropagation();
    if (this._saveDebounce) {
      clearTimeout(this._saveDebounce);
      this._saveDebounce = undefined;
      await this._doSave();
    }
    this._editing = null;
    this.dispatchEvent(
      new CustomEvent("open-schedule-editor", {
        detail: {
          entityId: e.detail.entityId,
          areaId: this.area.area_id,
          kind: e.detail.kind ?? "climate",
        },
        bubbles: true,
        composed: true,
      }),
    );
  }

  private _onSchedulesChanged(e: CustomEvent<{ value: ScheduleEntry[] }>) {
    const before = this._schedules;
    const next = e.detail.value;
    this._schedules = next;
    this._autoSave();
    // Removing is easily undone, so it asks nothing and offers Undo instead
    const removed = before.find((s) => !next.some((n) => n.entity_id === s.entity_id));
    if (removed && next.length < before.length) {
      const l = this.hass.language;
      const name =
        (this.hass.states[removed.entity_id]?.attributes?.friendly_name as string) ||
        removed.entity_id;
      showToast(
        this,
        localize("schedule.removed", l, { name }),
        l,
        this._undoAction({ schedules: before }, () => (this._schedules = before)),
      );
    }
  }

  private _onScheduleSelectorChanged(e: CustomEvent<{ value: string }>) {
    this._scheduleSelectorEntity = e.detail.value;
    this._autoSave();
  }

  private _onComfortHeatChanged(e: CustomEvent<{ value: number }>) {
    this._comfortHeat = e.detail.value;
    if (this._comfortCool < this._comfortHeat) this._comfortCool = this._comfortHeat;
    this._autoSave();
  }

  private _onComfortCoolChanged(e: CustomEvent<{ value: number }>) {
    this._comfortCool = e.detail.value;
    if (this._comfortHeat > this._comfortCool) this._comfortHeat = this._comfortCool;
    this._autoSave();
  }

  private _onEcoHeatChanged(e: CustomEvent<{ value: number }>) {
    this._ecoHeat = e.detail.value;
    if (this._ecoCool < this._ecoHeat) this._ecoCool = this._ecoHeat;
    this._autoSave();
  }

  private _onComfortHumidifyChanged(e: CustomEvent<{ value: number | null }>) {
    this._humidityMin = e.detail.value;
    this._autoSave();
  }

  private _onComfortDehumidifyChanged(e: CustomEvent<{ value: number | null }>) {
    this._humidityMax = e.detail.value;
    this._autoSave();
  }

  private _onEcoHumidifyChanged(e: CustomEvent<{ value: number | null }>) {
    this._ecoHumidify = e.detail.value;
    this._autoSave();
  }

  private _onEcoDehumidifyChanged(e: CustomEvent<{ value: number | null }>) {
    this._ecoDehumidify = e.detail.value;
    this._autoSave();
  }

  /**
   * Undo for a toast, which outlives the room page. While the page still shows this room the
   * undo goes through the auto-save; a detached page, or one reused for another room, would
   * save its own state, so then only the changed field goes to the store.
   */
  private _undoAction(changes: Record<string, unknown>, restore: () => void): () => void {
    const areaId = this.area.area_id;
    return () => {
      if (this.isConnected && this.area.area_id === areaId) {
        restore();
        this._autoSave();
        return;
      }
      this.hass
        .callWS({ type: "roommind/rooms/save", area_id: areaId, ...changes })
        .catch((err: unknown) => {
          // eslint-disable-next-line no-console
          console.error("Undo failed:", err);
        });
    };
  }

  /**
   * Presence detection switches this room: on globally, someone in the global list (the
   * presence section says the same), not ignored.
   */
  private _presenceActive(): boolean {
    return this.presenceEnabled && !this._ignorePresence && this.presencePersons.length > 0;
  }

  private _preheatSides(): PreheatSides {
    return preheatSides({
      controlMode: this.controlMode,
      tempSensor: this._selectedTempSensor,
      startsEarly: this._schedules.length > 0 || this._priceShift > 0,
      climateMode: this._climateMode,
      devices: this._devices,
      heatSourceOrchestration: this._heatSourceOrchestration,
      acMinOutdoor: this._heatSourceAcMinOutdoor,
      outdoorHeatingMax: this.outdoorHeatingMax,
    });
  }

  /** The AC limit is at the heating limit: the AC only cools, the thermostats heat. */
  private _acHeatingLocked(): boolean {
    return acHeatingLocked({
      devices: this._devices,
      heatSourceOrchestration: this._heatSourceOrchestration,
      tempSensor: this._selectedTempSensor,
      acMinOutdoor: this._heatSourceAcMinOutdoor,
      outdoorHeatingMax: this.outdoorHeatingMax,
    });
  }

  private _onPreheatChanged(e: CustomEvent<{ value: boolean }>) {
    this._preheatEnabled = e.detail.value;
    this._autoSave();
  }

  private _onPriceShiftChanged(e: CustomEvent<{ value: number }>) {
    this._priceShift = e.detail.value;
    this._autoSave();
  }

  private _onFollowDeviceSetpointChanged(e: CustomEvent<{ value: boolean }>) {
    this._followDeviceSetpoint = e.detail.value;
    this._autoSave();
  }

  private _onEcoCoolChanged(e: CustomEvent<{ value: number }>) {
    this._ecoCool = e.detail.value;
    if (this._ecoHeat > this._ecoCool) this._ecoHeat = this._ecoCool;
    this._autoSave();
  }

  /** The away level starts from eco: the first change on one side fixes both. */
  private _onAwayHeatChanged(e: CustomEvent<{ value: number }>) {
    this._awayHeat = e.detail.value;
    this._awayCool ??= this._ecoCool;
    if (this._awayCool < this._awayHeat) this._awayCool = this._awayHeat;
    this._autoSave();
  }

  private _onAwayCoolChanged(e: CustomEvent<{ value: number }>) {
    this._awayCool = e.detail.value;
    this._awayHeat ??= this._ecoHeat;
    if (this._awayHeat > this._awayCool) this._awayHeat = this._awayCool;
    this._autoSave();
  }

  private _onDeviceChanged(e: CustomEvent<{ devices: DeviceConfig[] }>) {
    const oldDeviceIds = new Set(this._devices.map((d) => d.entity_id));
    this._devices = e.detail.devices;
    const newDeviceIds = new Set(this._devices.map((d) => d.entity_id));

    // Clean up valve protection exclude list for removed devices
    for (const eid of oldDeviceIds) {
      if (!newDeviceIds.has(eid) && this._valveProtectionExclude.has(eid)) {
        const nextExclude = new Set(this._valveProtectionExclude);
        nextExclude.delete(eid);
        this._valveProtectionExclude = nextExclude;
      }
    }

    // Moving to non-TRV: remove from valve protection exclude list
    for (const d of this._devices) {
      if (d.type !== "trv" && this._valveProtectionExclude.has(d.entity_id)) {
        const nextExclude = new Set(this._valveProtectionExclude);
        nextExclude.delete(d.entity_id);
        this._valveProtectionExclude = nextExclude;
      }
    }

    this._autoSave();
  }

  /** Heating or cooling only, or both: a choice only where the room can do both (#266). */
  private _roomFanChoice(): boolean {
    return this._climateMode === "auto" && this._devices.some((d) => d.type === "ac");
  }

  /**
   * AC dry is offered where it can run: room sensor, not heat only, an AC listing `dry` (#440).
   * Once switched off it stays visible while the room has an AC, so it can be switched back on.
   */
  private _acDryChoice(): boolean {
    if (!this._selectedTempSensor || this._climateMode === "heat_only") return false;
    return this._devices.some((d) => {
      if (d.type !== "ac") return false;
      const modes = this.hass.states[d.entity_id]?.attributes?.hvac_modes;
      return !this._acDryEnabled || (Array.isArray(modes) && modes.includes("dry"));
    });
  }

  private _onSensorChanged(
    e: CustomEvent<{ key: string; value: string | string[] | number | boolean | null }>,
  ) {
    const { key, value } = e.detail;
    if (key === "temperature_sensor") {
      this._selectedTempSensor = value as string;
    } else if (key === "humidity_sensor") {
      this._selectedHumiditySensor = value as string;
    } else if (key === "occupancy_sensors") {
      this._selectedOccupancySensors = new Set(value as string[]);
    } else if (key === "occupancy_eco_enabled") {
      this._occupancyEcoEnabled = value as boolean;
    } else if (key === "occupancy_eco_delay") {
      this._occupancyEcoDelay = value as number;
    } else if (key === "co2_sensor") {
      this._co2Sensor = value as string;
    } else if (key === "co2_threshold") {
      this._co2Threshold = value as number;
    } else if (key === "voc_sensor") {
      this._vocSensor = value as string;
    } else if (key === "voc_threshold") {
      this._vocThreshold = value as number | null;
    } else if (key === "pm25_sensor") {
      this._pm25Sensor = value as string;
    } else if (key === "pm25_threshold") {
      this._pm25Threshold = value as number | null;
    } else if (key === "pm10_sensor") {
      this._pm10Sensor = value as string;
    } else if (key === "pm10_threshold") {
      this._pm10Threshold = value as number | null;
    } else if (key === "pm1_sensor") {
      this._pm1Sensor = value as string;
    } else if (key === "pm1_threshold") {
      this._pm1Threshold = value as number | null;
    } else if (key === "ventilation_entity") {
      this._ventilationEntity = value as string;
    } else if (key === "humidity_max") {
      this._humidityMax = value as number | null;
    } else if (key === "humidity_min") {
      this._humidityMin = value as number | null;
    } else if (key === "eco_humidify") {
      this._ecoHumidify = value as number | null;
    } else if (key === "eco_dehumidify") {
      this._ecoDehumidify = value as number | null;
    } else if (key === "prehumidify_enabled") {
      this._prehumidifyEnabled = value as boolean;
    } else if (key === "humidifier_setpoint_mode") {
      this._humidifierSetpointMode = value as "proportional" | "direct";
    } else if (key === "humidifier_setpoint_offset") {
      this._humidifierSetpointOffset = value as number;
    } else if (key === "dehumidifier_setpoint_mode") {
      this._dehumidifierSetpointMode = value as "proportional" | "direct";
    } else if (key === "dehumidifier_setpoint_offset") {
      this._dehumidifierSetpointOffset = value as number;
    } else if (key === "dehumidifier_entity") {
      this._dehumidifierEntity = value as string;
    } else if (key === "humidifier_entity") {
      this._humidifierEntity = value as string;
    } else if (key === "solar_sensor") {
      this._solarSensor = value as string;
    } else if (key === "room_fan_entity") {
      this._roomFanEntity = value as string;
    } else if (key === "room_fan_mode") {
      this._roomFanMode = value as RoomFanMode;
    } else if (key === "ac_dry_enabled") {
      this._acDryEnabled = value as boolean;
    } else if (key === "window_sensors") {
      this._selectedWindowSensors = new Set(value as string[]);
    } else if (key === "window_open_delay") {
      this._windowOpenDelay = value as number;
    } else if (key === "window_close_delay") {
      this._windowCloseDelay = value as number;
    } else if (key === "mold_enabled") {
      this._moldEnabled = value as boolean;
    } else if (key === "mold_prevention_intensity") {
      this._moldPreventionIntensity = value as string;
    }
    this._autoSave();
  }

  private _onValveProtectionExcludeToggle(e: CustomEvent<{ entityId: string; excluded: boolean }>) {
    const { entityId, excluded } = e.detail;
    const next = new Set(this._valveProtectionExclude);
    if (excluded) {
      next.add(entityId);
    } else {
      next.delete(entityId);
    }
    this._valveProtectionExclude = next;
    this._autoSave();
  }

  private _onPresencePersonsChanged(e: CustomEvent<string[]>) {
    this._selectedPresencePersons = e.detail;
    this._autoSave();
  }

  private _onIgnorePresenceChanged(e: CustomEvent<boolean>) {
    this._ignorePresence = e.detail;
    this._autoSave();
  }

  // ---- Cover event handlers ----

  private _onCoversToggle(e: CustomEvent<{ entityId: string; checked: boolean }>) {
    const { entityId, checked } = e.detail;
    const next = new Set(this._selectedCovers);
    if (checked) {
      next.add(entityId);
    } else {
      next.delete(entityId);
      if (entityId in this._coverOrientations) {
        const nextOrientations = { ...this._coverOrientations };
        delete nextOrientations[entityId];
        this._coverOrientations = nextOrientations;
      }
      if (entityId in this._coverMinPositions) {
        const nextMinPositions = { ...this._coverMinPositions };
        delete nextMinPositions[entityId];
        this._coverMinPositions = nextMinPositions;
      }
    }
    this._selectedCovers = next;
    this._autoSave();
  }

  /** Lives here, not in the dialog: Undo still works after the dialog was closed. */
  private _onCoverSchedules(next: CoverScheduleEntry[]) {
    const before = this._coverSchedules;
    this._coverSchedules = next;
    const removed = before.find((s) => !next.some((n) => n.entity_id === s.entity_id));
    if (!removed || next.length >= before.length) return;
    const l = this.hass.language;
    const name =
      (this.hass.states[removed.entity_id]?.attributes?.friendly_name as string) ||
      removed.entity_id;
    showToast(
      this,
      localize("covers.schedule_removed", l, { name }),
      l,
      this._undoAction({ cover_schedules: before }, () => (this._coverSchedules = before)),
    );
  }

  private _onCoverSettingChanged(e: CustomEvent<{ key: string; value: unknown }>) {
    const { key, value } = e.detail;
    e.stopPropagation();
    if (key === "covers_auto_enabled") this._coversAutoEnabled = value as boolean;
    else if (key === "covers_deploy_threshold") this._coversDeployThreshold = value as number;
    else if (key === "covers_min_position") this._coversMinPosition = value as number;
    else if (key === "covers_override_minutes") this._coversOverrideMinutes = value as number;
    else if (key === "cover_schedules") this._onCoverSchedules(value as CoverScheduleEntry[]);
    else if (key === "cover_schedule_selector_entity")
      this._coverScheduleSelectorEntity = value as string;
    else if (key === "covers_night_close") this._coversNightClose = value as boolean;
    else if (key === "covers_night_position") this._coversNightPosition = value as number;
    else if (key === "covers_snap_deploy") this._coversSnapDeploy = value as boolean;
    else if (key === "covers_window_hold") this._coversWindowHold = value as boolean;
    else if (key === "cover_orientations")
      this._coverOrientations = value as Record<string, number>;
    else if (key === "covers_night_close_elevation")
      this._coversNightCloseElevation = value as number;
    else if (key === "covers_night_close_offset_minutes")
      this._coversNightCloseOffsetMinutes = value as number;
    else if (key === "covers_outdoor_min_temp") this._coversOutdoorMinTemp = value as number | null;
    else if (key === "cover_min_positions")
      this._coverMinPositions = value as Record<string, number>;
    this._autoSave();
  }

  private async _onCoverResumeAuto() {
    this._optimisticCoverResume = true;
    try {
      await this.hass.callWS({
        type: "roommind/covers/clear_override",
        area_id: this.area.area_id,
      });
    } catch (err) {
      this._optimisticCoverResume = false;
      const l = this.hass.language;
      this._error = errorText(err, localize("room.error_save_fallback", l), l);
    }
  }

  // ---- Heat source orchestration ----

  private _onHeatSourceSettingChanged(e: CustomEvent<{ key: string; value: unknown }>) {
    const { key, value } = e.detail;
    e.stopPropagation();
    if (key === "heat_source_orchestration") this._heatSourceOrchestration = value as boolean;
    else if (key === "heat_source_primary_delta") this._heatSourcePrimaryDelta = value as number;
    else if (key === "heat_source_outdoor_threshold")
      this._heatSourceOutdoorThreshold = value as number;
    else if (key === "heat_source_ac_min_outdoor") this._heatSourceAcMinOutdoor = value as number;
    else if (key === "heat_source_price_aware") this._heatSourcePriceAware = value as boolean;
    this._autoSave();
  }

  // ---- Outdoor toggle ----

  private _onClimateControlToggle(e: CustomEvent) {
    this._climateControlEnabled = e.detail;
    this._autoSave();
  }

  private _onOutdoorToggle(e: CustomEvent<boolean>) {
    this._isOutdoor = e.detail;
    this._autoSave();
  }

  // ---- Auto-save ----

  private _onDisplayNameChanged(e: CustomEvent<{ value: string }>) {
    this._displayName = e.detail.value;
    this._autoSave();
  }

  private _autoSave() {
    this._dirty = true;
    if (this._saveDebounce) clearTimeout(this._saveDebounce);
    this._saveDebounce = setTimeout(() => {
      this._saveDebounce = undefined;
      void this._doSave();
    }, 500);
  }

  private _flushSave(areaId?: string) {
    if (!this._saveDebounce) return;
    clearTimeout(this._saveDebounce);
    this._saveDebounce = undefined;
    void this._doSave(areaId);
  }

  private async _doSave(areaId: string = this.area.area_id) {
    fireSaveStatus(this, "saving");
    this._error = "";

    try {
      const local = this._localFields();
      const stored = this._stored;
      // Only what changed here: a field changed elsewhere since the last poll stays as it is
      const changes = stored
        ? Object.fromEntries(
            Object.entries(local).filter(([key, value]) => !sameValue(value, stored[key])),
          )
        : local;
      await this.hass.callWS({ type: "roommind/rooms/save", area_id: areaId, ...changes });
      // Stored now: changing a field straight back must go out again, even before the next poll
      if (this._storedArea === areaId) {
        this._stored = { ...(this._stored ?? {}), ...changes };
        const at = Date.now();
        for (const [key, value] of Object.entries(changes))
          this._unconfirmed.set(key, { value, at });
      }

      this._dirty = false;
      fireSaveStatus(this, "saved");

      this.dispatchEvent(
        new CustomEvent("room-updated", {
          bubbles: true,
          composed: true,
        }),
      );
    } catch (err: unknown) {
      const l = this.hass.language;
      this._error = errorText(err, localize("room.error_save_fallback", l), l);
      fireSaveStatus(this, "error");
    }
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-room-detail": RsRoomDetail;
  }
}
