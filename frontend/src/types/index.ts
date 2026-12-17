/**
 * Core type definitions for RoomMind frontend.
 */

export type ClimateMode = "auto" | "heat_only" | "cool_only";
export type OverrideDurationMode = "schedule" | "minutes" | "permanent";

export type RoomMode = "idle" | "heating" | "cooling";

/** "off": a device was switched off on the device itself (#637); only the backend sets it. */
export type OverrideType = "boost" | "eco" | "custom" | "off";

export interface NotificationTarget {
  entity_id: string;
  person_entity: string;
  notify_when: "always" | "home_only";
}

export interface ScheduleEntry {
  entity_id: string;
}

export interface CoverScheduleEntry {
  entity_id: string;
  mode?: "force" | "gate";
}

/** What RoomMind makes of a room's sun sensor (#303). */
export interface SolarSensorLive {
  kind: "irradiance" | "illuminance" | "percent" | null;
  /** learning: scale not known yet (weather model in use); unavailable: weather model meanwhile. */
  state: "learning" | "active" | "unavailable" | "unsupported";
  position: "inside" | "outside" | null;
}

/** A device whose battery is low or empty; `unreachable` = a battery device unavailable for an hour. */
export interface BatteryIssue {
  entity_id: string;
  name: string;
  state: "low" | "empty" | "unreachable";
  /** Percent, null when only a low flag or nothing is known. */
  level: number | null;
}

export interface RoomLiveData {
  current_temp: number | null;
  current_humidity: number | null;
  target_temp: number | null;
  heat_target: number | null;
  cool_target: number | null;
  mode: RoomMode;
  heating_power: number; // 0-100
  device_setpoint: number | null; // Device target temp in Full Control mode
  override_active: boolean;
  override_type: OverrideType | null;
  override_heat: number | null;
  override_cool: number | null;
  override_until: number | null;
  override_suppressed: boolean;
  active_schedule_index: number;
  window_open: boolean;
  confidence: number | null;
  mpc_active: boolean;
  presence_away: boolean;
  occupancy_vacant?: boolean;
  /** What set the target besides the schedule (backend TARGET_REASON_*), empty for the schedule. */
  target_reason?: string;
  /** Air quality readings (#267), null without sensor or reading. */
  co2?: number | null;
  voc?: number | null;
  air_quality_bad?: boolean;
  air_quality_reason?: "co2" | "voc" | null;
  /** RoomMind runs the room's ventilation entity for bad air. */
  ventilation_active?: boolean;
  /** Past the room's humidity limits (#518, #526), with hysteresis. */
  humidity_high?: boolean;
  humidity_low?: boolean;
  /** Too humid and the outdoor air dries: the room wants its ventilation for humidity. */
  humidity_ventilate?: boolean;
  /** Too humid, but the outdoor air is not drier: no ventilation for humidity. */
  humidity_vent_blocked?: boolean;
  /** RoomMind runs the room's dehumidifier / humidifier. */
  dehumidifier_active?: boolean;
  /** An AC runs in dry for the too humid room (#440). */
  ac_dry_active?: boolean;
  humidifier_active?: boolean;
  /** Sun sensor (#303); null without one. */
  solar_sensor?: SolarSensorLive | null;
  /** RoomMind runs the room fan while the room heats or cools (#266). */
  room_fan_active?: boolean;
  /** Devices with a low or empty battery, worst first (#229). */
  battery?: BatteryIssue[];
  mold_risk_level: "ok" | "warning" | "critical";
  mold_surface_rh: number | null;
  mold_surface_temp: number | null;
  mold_prevention_active: boolean;
  /** Applied electricity price shift per side (K), 0 when none. */
  price_shift_heat?: number;
  price_shift_cool?: number;
  price_level?: "cheap" | "normal" | "expensive" | null;
  /** Stricter target a running pre-heat (pre-cool) aims at and when it starts (Unix s). */
  preheat?: { mode: "heating" | "cooling"; target: number; at: number } | null;
  /** Devices kept on at their setback target while the room is idle; `until` = earliest switch-off (Unix s). */
  setback?: { devices: string[]; until: number | null } | null;
  /** An outdoor limit holds back the side the room needs now (#269); °C. */
  outdoor_pause?: { mode: "heating" | "cooling"; outdoor: number; limit: number } | null;
  mold_prevention_delta: number;
  blind_position: number | null;
  cover_auto_paused: boolean;
  cover_override_until?: number | null;
  cover_forced_reason: string;
  cover_reason?: string;
  active_cover_schedule_index: number;
  active_heat_sources: string | null;
  learning_paused_reason: "outdoor_unavailable" | null;
  /** Model updates so far (one per ~3 min of learning). */
  n_observations?: number;
  /** `n_observations` when "learn faster" was last used, null if never (counts the fade). */
  boost_applied_at?: number | null;
  compressor_protection_active: boolean;
  compressor_protection_reason: "min_off" | "min_run" | "uniform_mode" | null;
  /** While its "All in the same mode" group holds the room: the way the group runs or turns to. */
  uniform_group_mode?: "heat" | "cool" | null;
  compressor_protection_until: number | null;
  coil_dry_active: boolean;
  coil_dry_phase: "drain" | "blow" | null;
  coil_dry_until: number | null;
  coil_dry_entities: string[];
  schedule_temp_warnings: ScheduleTempWarning[];
  /** Last 6 h of room temperature, `[unix_ts, temp, target]`, oldest first (dashboard cards). */
  recent_temps?: [number, number | null, number | null][];
}

/** A schedule block temperature the backend discarded as implausible (#395). */
export interface ScheduleTempWarning {
  day: string; // lowercase English weekday, e.g. "monday"
  from: string; // "HH:MM:SS"
  field: "temperature" | "heat_temperature" | "cool_temperature";
  value: string; // the offending raw value; may not be numeric
}

export type DeviceType = "trv" | "ac";
export type DeviceRole = "primary" | "secondary" | "auto";

export interface DeviceConfig {
  entity_id: string;
  type: DeviceType;
  role: DeviceRole;
  heating_system_type?: string;
  idle_action?: "off" | "fan_only" | "setback" | "low"; // default "off"
  idle_fan_mode?: string; // default "low"
  setback_auto_off?: boolean; // setback ends in off after an hour without demand, default off (#255)
  setpoint_mode?: "proportional" | "direct"; // default "proportional"
  setpoint_offset?: number; // °C added to the room target in direct mode, default 0
  setback_offset?: number | null; // °C from the target while idle in setback, unset = 2 (0 for a direct TRV with room sensor)
  max_boost?: number | null; // °C a proportional AC may be set past the target, unset/null = no own limit (#601)
  coil_dry?: "inherit" | "on" | "off"; // default "inherit"
  coil_dry_minutes?: number; // 0 = inherit global
  coil_dry_mode?: "" | "fan_only" | "dry"; // "" = inherit global
  coil_dry_fan_mode?: string; // "" = inherit global, "__keep__" = keep current
  valve_opening_entity?: string; // number entity for direct valve opening degree (0-100%)
  valve_closing_entity?: string; // number entity for direct valve closing degree (0-100%)
  valve_closing_mode?: "closing_degree" | "idle_opening" | "single"; // idle_opening: the second entity is the opening while idle (SONOFF TRV-ZBT); single: no second entity (Bosch BTH-RA)
  valve_thermostat_off?: boolean; // the TRV stays off while RoomMind holds its valve (Shelly TRV BLE takes a position only while off)
}

export type ConflictResolution =
  "heating_priority" | "cooling_priority" | "majority" | "outdoor_temp";

/** A stored room whose Home Assistant area was deleted; it rests until the area is back (#494). */
export interface RoomWithoutArea {
  area_id: string;
  display_name: string;
}

export interface CompressorGroup {
  id: string;
  name: string;
  members: string[];
  min_run_minutes: number;
  min_off_minutes: number;
  master_entity: string;
  conflict_resolution: ConflictResolution;
  action_script: string;
  enforce_uniform_mode: boolean;
  /** The main device runs only while at least this many member rooms want its action. */
  min_rooms?: number;
  /** Seconds a wanted switch must hold before the main device follows: on, off. */
  start_delay_seconds?: number;
  run_on_seconds?: number;
  /** Climate main device: setpoint when heating and when off (its own unit), null = mode only. */
  on_temperature?: number | null;
  off_temperature?: number | null;
  /** "off": switch the thermostat off, "temperature": keep its heat mode at the off temperature. */
  off_mode?: MasterOffMode;
}

export type RoomFanMode = "heat" | "cool" | "both";

/** What a room does when nobody is home: eco, devices off, or its own away level. */
export type PresenceAwayAction = "eco" | "off" | "away";

export type MasterOffMode = "off" | "temperature";

export interface RoomConfig {
  area_id: string;
  thermostats: string[];
  acs: string[];
  devices?: DeviceConfig[];
  temperature_sensor: string;
  humidity_sensor: string;
  occupancy_sensors?: string[];
  occupancy_eco_enabled?: boolean;
  occupancy_eco_delay?: number;
  co2_sensor?: string;
  /** ppm; good again below 80 % of it. */
  co2_threshold?: number;
  voc_sensor?: string;
  /** In the VOC sensor's unit; null = shown, not judged. */
  voc_threshold?: number | null;
  /** fan.*, switch.* or input_boolean.* RoomMind switches on for bad air. */
  ventilation_entity?: string;
  /** % RH; null = not regulated. Too humid from max on, too dry from min on (#518, #526). */
  humidity_max?: number | null;
  humidity_min?: number | null;
  /** humidifier.*, switch.* or input_boolean.* RoomMind runs past the limits. */
  dehumidifier_entity?: string;
  humidifier_entity?: string;
  /** Sunlight on the room: W/m², lx or % (#303). */
  solar_sensor?: string;
  /** fan.*, switch.* or input_boolean.* RoomMind runs while the room heats or cools (#266). */
  room_fan_entity?: string;
  room_fan_mode?: RoomFanMode;
  /** An AC with `dry` may dry the room past humidity_max (#440); missing = on. */
  ac_dry_enabled?: boolean;
  preheat_enabled?: boolean;
  /** K the schedule target may move with the electricity price, 0 = off. */
  price_shift?: number;
  follow_device_setpoint?: boolean;
  window_sensors: string[];
  window_open_delay: number;
  window_close_delay: number;
  climate_mode: ClimateMode;
  schedules: ScheduleEntry[];
  schedule_selector_entity: string;
  comfort_temp?: number;
  eco_temp?: number;
  comfort_heat: number;
  comfort_cool: number;
  eco_heat: number;
  eco_cool: number;
  /** Levels while nobody is home with presence_away_action "away"; unset or null = eco. */
  away_heat?: number | null;
  away_cool?: number | null;
  override_heat?: number | null;
  override_cool?: number | null;
  override_until?: number | null;
  override_type?: OverrideType | null;
  presence_persons?: string[];
  display_name?: string;
  heating_system_type?: string;
  covers?: string[];
  covers_auto_enabled?: boolean;
  covers_deploy_threshold?: number;
  covers_min_position?: number;
  covers_override_minutes?: number;
  cover_schedules?: CoverScheduleEntry[];
  cover_schedule_selector_entity?: string;
  cover_orientations?: Record<string, number>;
  covers_outdoor_min_temp?: number | null;
  covers_night_close?: boolean;
  covers_night_position?: number;
  covers_night_close_elevation?: number;
  covers_night_close_offset_minutes?: number;
  covers_snap_deploy?: boolean;
  covers_window_hold?: boolean;
  cover_min_positions?: Record<string, number>;
  ignore_presence?: boolean;
  is_outdoor?: boolean;
  valve_protection_exclude?: string[];
  heat_source_orchestration?: boolean;
  heat_source_primary_delta?: number;
  heat_source_outdoor_threshold?: number;
  heat_source_ac_min_outdoor?: number;
  /** Orchestration: expensive electricity prefers the primary source, cheap the AC. */
  heat_source_price_aware?: boolean;
  climate_control_enabled?: boolean;
  override_duration_mode?: OverrideDurationMode;
  override_duration_minutes?: number;
  mold_enabled?: boolean;
  mold_prevention_intensity?: "" | "light" | "medium" | "strong";
  live?: RoomLiveData;
}

/** What RoomMind reads from the price source (rooms/list ``price_status``). */
export interface PriceStatus {
  entity_id: string;
  readable: boolean;
  kind: "forecast" | "history" | "switch" | null;
  price: number | null;
  level: "cheap" | "normal" | "expensive" | null;
  forecast_hours: number;
  history_hours: number;
  history_needed: number;
}

/** Fork extension: settings of the Hybrid Master layer (hybrid_master/models.py). */
export type HybridSystemMode = "hybrid_heat_pump" | "heat_pump_only" | "boiler_only";
export type HybridHeatSourceDriver = "generic" | "quatt_cic" | "openquatt";
export type HybridGasPriceUnit = "eur_per_m3" | "eur_per_kwh";

export interface HybridDemandGroup {
  name: string;
  delta: number;
  trvs: string[];
}

export interface HybridEscalation {
  min_secondary_target: number;
  debounce_start_minutes: number;
  debounce_stop_minutes: number;
  presence_home_delay_minutes: number;
  presence_away_delay_minutes: number;
  base_step: number;
  boost_step: number;
  frost_temp_threshold: number;
  frost_boost_delay_minutes: number;
  winter_boost_delay_minutes: number;
  max_offset_above_basis: number;
  max_master_target: number;
  target_mode: "basis_step" | "measured_step";
  return_to_basis: boolean;
  max_room_target: number;
  min_change_minutes: number;
  /** Most master setpoint writes per day (cloud quota); 0 = no limit. */
  max_master_writes_per_day: number;
}

export interface HybridEconomicBoost {
  enabled: boolean;
  min_cop_threshold: number;
  cop_hysteresis: number;
  max_economic_boost_target: number | null;
  cop_sensor: string | null;
  electricity_price_sensor: string | null;
  gas_price_sensor: string | null;
  gas_price_unit: HybridGasPriceUnit;
  gas_kwh_per_m3: number;
  boiler_efficiency: number;
}

export interface HybridCirculation {
  trvs: string[];
  open_delay_minutes: number;
  close_delay_minutes: number;
  min_open: number;
  min_flow_lph: number;
  /** Hold circulation TRVs only while the heat source heats or pumps. */
  only_while_heating: boolean;
  /** Setpoint to open them to; null = the TRV's maximum. */
  open_setpoint: number | null;
  /** Open the TRVs of the coldest rooms first, swap away from too-warm rooms. */
  prefer_cold_rooms: boolean;
}

export interface HybridMasterSettings {
  enabled: boolean;
  dry_run: boolean;
  system_mode: HybridSystemMode;
  heat_pump_capacity_kw: number;
  heat_source_driver: HybridHeatSourceDriver;
  master_thermostat: string | null;
  presence_entity: string | null;
  outdoor_temp_sensor: string | null;
  season_sensor: string | null;
  compare_entity: string | null;
  master_zone_trvs: string[];
  demand_groups: HybridDemandGroup[];
  escalation: HybridEscalation;
  economic_boost: HybridEconomicBoost;
  circulation: HybridCirculation;
  room_demand: HybridRoomDemand;
  /** Radiator per TRV, optional; for the energy-saving insights (hybrid_master/radiators.py). */
  radiators: HybridRadiator[];
}

export type HybridRadiatorType = "11" | "21" | "22" | "33" | "convector" | "floor";

export interface HybridRadiator {
  entity_id: string;
  type: HybridRadiatorType;
  length_cm: number | null;
  height_mm: number | null;
  /** Rated output at 75/65/20 °C from the datasheet; overrides type and size. */
  rated_w: number | null;
}

/** Heat demand from the rooms RoomMind controls (hybrid_master/room_demand.py). */
export interface HybridRoomDemand {
  enabled: boolean;
  min_power: number;
  exclude_rooms: string[];
  /** At least this many rooms must ask... */
  min_rooms: number;
  /** ...or their heating power must add up to this (%; 0 = off). */
  min_total_power: number;
}

/** One finished day (hybrid_master/heat_source.py). */
export interface HybridHeatDay {
  date: string;
  w_per_k: number | null;
  heat_kwh: number;
  hp_kwh: number;
  boiler_kwh: number;
  elec_kwh: number;
  cop: number | null;
  boiler_share: number | null;
  starts: number;
  avg_run_min: number | null;
  avg_outdoor: number | null;
  avg_supply: number | null;
  /** The day's COP as % of the Carnot COP. */
  carnot_pct?: number | null;
  health: string[];
}

/** Answer of roommind/hybrid_master/status. */
export interface HybridHeatSourceReading {
  mode: number | null;
  mode_name: string | null;
  supply_temp: number | null;
  return_temp: number | null;
  flow_rate: number | null;
  heat_power: number | null;
  boiler_heat_power: number | null;
  electric_power: number | null;
  cop: number | null;
  outdoor_temp: number | null;
  boiler_flame: boolean | null;
  electricity_price: number | null;
  gas_price: number | null;
  total_heat_power: number | null;
  boiler_active: boolean | null;
  /** Live COP as % of the Carnot COP while the heat pump runs. */
  carnot_pct?: number | null;
}

export interface HybridMasterStatus {
  running: boolean;
  decision?: {
    active: boolean;
    economic_boost_active: boolean;
    reason: string;
    master_target: number | null;
    master_zone_trv_target: number | null;
    step_size: number;
    tado_basis: number | null;
    highest_secondary_target: number | null;
    demanding_entities: string[];
    metadata: { dry_run?: boolean; errors?: string[]; [key: string]: unknown };
  };
  /** Quatt integration found by Hybrid Master (heat_source.py), also while it is off. */
  heat_source?: {
    entities: Record<string, string>;
    reading: HybridHeatSourceReading | null;
    history?: HybridHeatDay[];
  };
  state?: {
    tado_basis: number | null;
    last_written_target: number | null;
    last_written_at: string | null;
    demand_active_since: string | null;
    demand_cleared_since: string | null;
    economic_boost_active: boolean;
  };
}

export interface GlobalSettings {
  outdoor_temp_sensor: string;
  /** Boiler flow temperature, shown in the analytics only (#251). */
  flow_temp_sensor?: string;
  price_entity?: string;
  outdoor_humidity_sensor: string;
  outdoor_cooling_min?: number;
  outdoor_heating_max?: number;
  control_mode?: "mpc" | "bangbang";
  comfort_weight?: number;
  weather_entity?: string;
  outdoor_unavailable_notify?: boolean;
  climate_control_active?: boolean;
  learning_disabled_rooms?: string[];
  hidden_rooms?: string[];
  prediction_enabled?: boolean;
  vacation_temp?: number;
  vacation_until?: number | null;
  presence_enabled?: boolean;
  presence_persons?: string[];
  presence_away_action?: PresenceAwayAction;
  presence_clears_override?: boolean;
  presence_ends_override?: boolean;
  schedule_off_action?: "eco" | "off";
  valve_protection_enabled?: boolean;
  valve_protection_interval_days?: number;
  coil_dry_enabled?: boolean;
  coil_dry_minutes?: number;
  coil_dry_mode?: "fan_only" | "dry";
  coil_dry_fan_mode?: string;
  coil_dry_min_cooling_minutes?: number;
  coil_dry_drain_minutes?: number;
  mold_detection_enabled?: boolean;
  mold_humidity_threshold?: number;
  mold_f_rsi?: number;
  mold_sustained_minutes?: number;
  mold_notification_cooldown?: number;
  mold_notifications_enabled?: boolean;
  mold_notification_targets?: NotificationTarget[];
  mold_prevention_enabled?: boolean;
  mold_prevention_intensity?: "light" | "medium" | "strong";
  mold_prevention_notify_enabled?: boolean;
  mold_prevention_notify_targets?: NotificationTarget[];
  battery_notify_enabled?: boolean;
  compressor_groups?: CompressorGroup[];
  room_order?: string[];
  group_by_floor?: boolean;
  floor_order?: string[];
  boost_applied_at?: Record<string, number>;
  hybrid_master?: Partial<HybridMasterSettings>;
}

// HA types for panel integration
export interface HassConnection {
  addEventListener(event: string, callback: () => void): void;
  removeEventListener(event: string, callback: () => void): void;
  /** Resolves with the function that ends the subscription. */
  subscribeMessage?<T>(
    callback: (message: T) => void,
    subscribeMessage: Record<string, unknown>,
  ): Promise<() => void>;
}

export interface HomeAssistant {
  callWS: <T>(msg: Record<string, unknown>) => Promise<T>;
  callService: (domain: string, service: string, data?: Record<string, unknown>) => Promise<void>;
  states: Record<string, HassEntity>;
  areas: Record<string, HassArea>;
  floors?: Record<string, HassFloor>;
  entities: Record<string, HassEntityRegistryEntry>;
  devices: Record<string, HassDeviceRegistryEntry>;
  language: string;
  /** Profile settings; `time_format` is "language", "system", "12" or "24", `time_zone` "local" or "server". */
  locale?: { language: string; time_format?: string; time_zone?: string };
  config: { unit_system: { temperature: string }; time_zone?: string };
  user?: { is_admin: boolean; name?: string };
  connection?: HassConnection;
  /** Translated state as Home Assistant shows it (e.g. "Heizen"); missing in old releases. */
  formatEntityState?: (stateObj: HassEntity) => string;
  formatEntityAttributeValue?: (stateObj: HassEntity, attribute: string, value?: unknown) => string;
  /** HA's own light/dark choice (may differ from the OS). */
  themes?: { darkMode?: boolean };
}

export interface HassArea {
  area_id: string;
  name: string;
  picture: string | null;
  floor_id: string | null;
  icon?: string | null;
}

export interface HassFloor {
  floor_id: string;
  name: string;
  level: number | null;
}

export interface HassEntityRegistryEntry {
  entity_id: string;
  area_id: string | null;
  device_id: string | null;
  platform: string;
}

export interface HassDeviceRegistryEntry {
  id: string;
  area_id: string | null;
  name?: string | null;
  name_by_user?: string | null;
}

export interface HassEntity {
  entity_id: string;
  state: string;
  attributes: Record<string, unknown>;
  last_updated?: string;
}

export interface AnalyticsDataPoint {
  ts: number;
  room_temp: number | null;
  outdoor_temp: number | null;
  target_temp: number | null;
  mode: string;
  predicted_temp: number | null;
  window_open: boolean;
  heating_power: number | null;
  solar_irradiance: number | null;
  blind_position?: number | null;
  cover_reason?: string;
  device_setpoint?: number | null;
  humidity?: number | null;
  /** Room CO2 in ppm (#267). */
  co2?: number | null;
  /** Boiler flow temperature in °C, radiator rooms only (#251). */
  flow_temp?: number | null;
  heat_target?: number | null;
  cool_target?: number | null;
  /** What set the target: "" schedule, else a TargetReason. */
  target_reason?: string;
  mold_boost?: number | null;
  price?: number | null;
  price_level?: string;
  /** Heat-side shift the electricity price applied (cool side moves the other way). */
  price_shift?: number | null;
}

export interface RunOvershoot {
  runs: number;
  mean: number;
  max: number;
}

export interface AnalyticsStats {
  hours: number;
  heating_hours: number;
  cooling_hours: number;
  window_hours: number;
  heating_starts: number;
  cooling_starts: number;
  /** How far past the target the room went after the runs, null without runs. */
  heat_overshoot?: RunOvershoot | null;
  /** Run hours by price level, null without a price source. */
  price?: {
    heating_hours: Partial<Record<"cheap" | "normal" | "expensive", number>>;
    cooling_hours: Partial<Record<"cheap" | "normal" | "expensive", number>>;
    shifted_hours: number;
  } | null;
  cool_overshoot?: RunOvershoot | null;
  comfort: {
    below_pct: number;
    within_pct: number;
    above_pct: number;
    mean_deviation: number;
    /** Mean distance while off target, null when the room never was. */
    miss_deviation: number | null;
  } | null;
}

export interface RhythmDay {
  date: string;
  heat: Array<number | null>;
  cool: Array<number | null>;
  window: Array<number | null>;
  deviation: Array<number | null>;
  /** Share of the judged time too cold / too warm, same tolerance as the period figures. */
  below: Array<number | null>;
  above: Array<number | null>;
  temp: Array<number | null>;
  humidity: Array<number | null>;
  outdoor: Array<number | null>;
  /** The day's judged share on target, null without judged samples. */
  within: number | null;
}

export interface AnalyticsRhythm {
  days: RhythmDay[];
}

export interface ModelDay {
  /** Local date, YYYY-MM-DD. */
  date: string;
  confidence: number;
  mpc_active: boolean;
  /** Mean absolute error of the ~3-min forecast that day (K), null without measurements. */
  error: number | null;
  error_steps: number;
}

export interface AnalyticsData {
  detail: AnalyticsDataPoint[];
  history: AnalyticsDataPoint[];
  forecast?: AnalyticsDataPoint[];
  stats?: AnalyticsStats;
  rhythm?: AnalyticsRhythm | null;
  /** Unit of the price source (ct/kWh, EUR/kWh, ...), empty for a switch or none. */
  price_unit?: string;
  model: {
    confidence: number;
    /** One entry per local day, oldest first. */
    daily_history?: ModelDay[];
    model: {
      C: number;
      U: number;
      Q_heat: number;
      Q_cool: number;
      Q_solar: number;
      Q_occupancy: number;
      Q_fast?: number;
    };
    n_samples: number;
    n_observations: number;
    /** Unix time of the model's last learning step, null before the first or from an older store */
    last_update_at?: number | null;
    n_heating: number;
    n_cooling: number;
    applicable_modes: string[];
    mpc_active: boolean;
    sigma_e: number;
    prediction_std_idle: number;
    prediction_std_heating: number;
    has_occupancy_sensors: boolean;
    /** Sun / occupancy were in the data (variance below its start), else the gain is the start guess */
    solar_learned?: boolean;
    occupancy_learned?: boolean;
    solar_gain_now?: number;
    solar_gain_today_max?: number;
    /** Radiator rooms: rise a regular run's stored heat gives after the stop (°C), its decay time */
    afterglow_k?: number;
    afterglow_minutes?: number;
    afterglow_learned?: boolean;
    /** The model one hour ahead on this range (backend model_backtest), null without a model. */
    backtest?: ModelBacktest | null;
  };
}

export interface BacktestFigures {
  /** Hours (overlapping, one per recorded point) that went into the figure. */
  n: number;
  /** Mean absolute deviation after the horizon (°C), null below the minimum of hours. */
  mae: number | null;
  /** Mean signed deviation: model minus measured, negative = room warmer than the model says. */
  bias: number | null;
}

export interface ModelBacktest {
  horizon_minutes: number;
  idle: BacktestFigures;
  /** Hours with heating or cooling. */
  active: BacktestFigures;
}

export type TimeRange = "12h" | "24h" | "2d" | "7d" | "14d" | "30d" | "90d";
