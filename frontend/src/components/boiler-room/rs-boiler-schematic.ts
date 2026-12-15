/**
 * rs-boiler-schematic – drawn (SVG, parametric) live schematic of a boiler room.
 *
 * Everything is drawn from a `Schematic` config: boiler body, hopper + screw feeder on the left
 * or right, chimney, blower, expansion vessel, boiler pump (supply/return), return protection
 * (4-way, thermostatic 3-way, motorised 3-way, bypass pump), separation (hydraulic
 * separator, plate heat exchanger, buffer tank), DHW (coil tank, dual coil, tank-in-tank,
 * fresh-water module, coil in buffer) with pump or diverter priority, circulation, electric
 * heaters, solar, a second heat source and any number of heating circuits, each with its own
 * emitter, mixing valve and pump position.
 *
 * Live values come from HeatPlantLive plus any entity bound to a drawn element. In view mode a
 * click on an element opens its entity; in edit mode it selects the element for editing.
 */
import {
  LitElement,
  html,
  css,
  svg,
  nothing,
  type TemplateResult,
  type SVGTemplateResult,
} from "lit";
import { customElement, property, state } from "lit/decorators.js";
import type { HomeAssistant, HeatPlantConfig, HeatPlantLive, RoomConfig } from "../../types";
import { tokens } from "../../styles/tokens";
import { openEntityInfo } from "../../utils/events";
import {
  type Schematic,
  type SchematicCircuit,
  type ElementKey,
  type Emitter,
  type Mixing,
  type PumpPos,
  SCHEMATIC_PRESETS,
  normalizeSchematic,
  applyPreset,
  migrateRooms,
  newCircuitId,
  plantTypeForBody,
  ensureDeps,
  TYPE_SETTINGS,
  typeSetting,
  type TypeSetting,
  isAutoFeed,
  isSolid,
  hasFlame,
} from "./schematic-model";
import { tr } from "../../utils/i18n";
import { entityFilter, type EntityKind } from "../../utils/entity-filter";

const YS = 150; // supply header
const YR = 470; // return header
const H = 600;

type Svg = SVGTemplateResult | typeof nothing;
type CircKey = "pump" | "valve" | "supply" | "return";

interface Live {
  supply: number | null;
  ret: number | null;
  sysSupply: number | null;
  sysReturn: number | null;
  secSupply: number | null;
  secReturn: number | null;
  dhw: number | null;
  flue: number | null;
  feeder: number | null;
  burning: boolean;
  hold: boolean;
  power: number;
  feederOn: boolean;
  blowerOn: boolean;
  blowerPct: number | null;
  hopperPct: number | null;
  hopperKg: number | null;
  primaryFlow: boolean;
  systemFlow: boolean;
  secondaryFlow: boolean;
  dhwFlow: boolean;
  circFlow: boolean;
  solarFlow: boolean;
  secondFlow: boolean;
  boilerPumpOn: boolean;
  rpPumpOn: boolean;
  sepPumpOn: boolean;
  /** Animation durations [s]: shorter = faster (pump speed, power, temperature). */
  primarySpeed: number;
  systemSpeed: number;
  dhwSpeed: number;
  flameSpeed: number;
  smokeSpeed: number;
  blowerSpeed: number;
  /** Safety states. */
  overheat: boolean;
  lowReturn: boolean;
  burnback: boolean;
  flueHigh: boolean;
  fireOut: boolean;
  ufhOverheat: boolean;
  frost: boolean;
  defrost: boolean;
  compressorPct: number | null;
}

interface Warn {
  sev: "critical" | "warning" | "info";
  text: string;
  key?: string;
}

const SECTIONS = [
  "presets",
  "boiler",
  "hydraulics",
  "dhw",
  "extra",
  "circuits",
  "warnings",
] as const;
type SectionId = (typeof SECTIONS)[number];

/** Element metadata: label + which entity domains make sense. */
const ELEMENTS: Record<ElementKey, { pl: string; en: string; domains: string[] }> = {
  boiler: {
    pl: "Kocioł / sterownik",
    en: "Boiler / controller",
    domains: ["climate", "water_heater", "switch", "sensor", "select"],
  },
  supply: { pl: "Temp. zasilania kotła", en: "Boiler supply temp", domains: ["sensor"] },
  return: { pl: "Temp. powrotu kotła", en: "Boiler return temp", domains: ["sensor"] },
  flue: { pl: "Temp. spalin (komin)", en: "Flue gas temp", domains: ["sensor"] },
  feeder: {
    pl: "Podajnik (ślimak)",
    en: "Feeder screw",
    domains: ["switch", "binary_sensor", "sensor", "input_boolean"],
  },
  hopper: {
    pl: "Zasobnik paliwa – poziom",
    en: "Fuel hopper level",
    domains: ["sensor", "number", "input_number"],
  },
  blower: {
    pl: "Wentylator nadmuchu",
    en: "Combustion blower",
    domains: ["sensor", "fan", "number", "switch"],
  },
  boiler_pump: {
    pl: "Pompa kotłowa (CO)",
    en: "Boiler pump",
    domains: ["switch", "binary_sensor", "sensor", "fan", "input_boolean"],
  },
  rp_valve: {
    pl: "Zawór ochrony powrotu",
    en: "Return protection valve",
    domains: ["number", "sensor", "valve", "cover", "input_number"],
  },
  rp_pump: {
    pl: "Pompa przewałowa",
    en: "Bypass pump",
    domains: ["switch", "binary_sensor", "sensor", "input_boolean"],
  },
  sep_top: { pl: "Bufor/sprzęgło – góra", en: "Buffer/separator top", domains: ["sensor"] },
  sep_bottom: { pl: "Bufor/sprzęgło – dół", en: "Buffer/separator bottom", domains: ["sensor"] },
  sep_pump: {
    pl: "Pompa strony wtórnej",
    en: "Secondary pump",
    domains: ["switch", "binary_sensor", "sensor", "input_boolean"],
  },
  dhw_tank: {
    pl: "Zasobnik CWU – temp.",
    en: "DHW tank temp",
    domains: ["sensor", "water_heater"],
  },
  dhw_pump: {
    pl: "Pompa ładująca CWU",
    en: "DHW charging pump",
    domains: ["switch", "binary_sensor", "sensor", "input_boolean"],
  },
  dhw_diverter: {
    pl: "Zawór przełączający CWU",
    en: "DHW diverter valve",
    domains: ["switch", "binary_sensor", "valve", "sensor"],
  },
  dhw_circ: {
    pl: "Pompa cyrkulacji CWU",
    en: "DHW circulation pump",
    domains: ["switch", "binary_sensor", "sensor", "input_boolean"],
  },
  dhw_heater: {
    pl: "Grzałka CWU",
    en: "DHW electric heater",
    domains: ["switch", "binary_sensor", "sensor"],
  },
  buffer_heater: {
    pl: "Grzałka bufora",
    en: "Buffer electric heater",
    domains: ["switch", "binary_sensor", "sensor"],
  },
  solar_temp: { pl: "Kolektor – temp.", en: "Solar collector temp", domains: ["sensor"] },
  solar_pump: {
    pl: "Pompa solarna",
    en: "Solar pump",
    domains: ["switch", "binary_sensor", "sensor"],
  },
  second_temp: {
    pl: "Drugie źródło – temp.",
    en: "Second source temp",
    domains: ["sensor", "climate", "water_heater"],
  },
  second_pump: {
    pl: "Drugie źródło – pompa",
    en: "Second source pump",
    domains: ["switch", "binary_sensor", "sensor"],
  },
  sys_supply: {
    pl: "Zasilanie instalacji (za zaworem)",
    en: "System supply (after valve)",
    domains: ["sensor"],
  },
  sys_return: { pl: "Powrót z instalacji", en: "System return", domains: ["sensor"] },
  boiler_room: { pl: "Temp. kotłowni", en: "Boiler room temp", domains: ["sensor"] },
  hp_compressor: {
    pl: "Sprężarka (moc / częstotliwość %)",
    en: "Compressor (power / frequency %)",
    domains: ["sensor", "number"],
  },
  hp_defrost: { pl: "Odszranianie", en: "Defrost", domains: ["binary_sensor", "sensor", "switch"] },
  expansion: {
    pl: "Naczynie wzbiorcze / ciśnienie instalacji",
    en: "Expansion vessel / system pressure",
    domains: ["sensor"],
  },
};

/** What kind of entity each drawn element takes (for the entity filter). */
const KIND: Partial<Record<string, EntityKind>> = {
  boiler: "any",
  supply: "temperature",
  return: "temperature",
  flue: "temperature",
  feeder: "onoff",
  hopper: "percent",
  blower: "percent",
  rp_valve: "percent",
  sep_top: "temperature",
  sep_bottom: "temperature",
  dhw_tank: "temperature",
  solar_temp: "temperature",
  second_temp: "temperature",
  sys_supply: "temperature",
  sys_return: "temperature",
  boiler_room: "temperature",
  hp_compressor: "percent",
  hp_defrost: "any",
  expansion: "pressure",
  // circuit parts
  valve: "percent",
  // settings fields
  flow_rate_sensor: "flow",
  feeder_temp_sensor: "temperature",
  feeder_work_time_sensor: "duration",
  feeder_pause_time_sensor: "duration",
  blower_mode_sensor: "any",
  dhw_supply_temp_sensor: "temperature",
  boiler_target_temp_entity: "temperature",
  dhw_target_temp_entity: "temperature",
  dhw_electric_energy_sensor: "energy",
  energy_sensor: "energy",
  aux_energy_sensor: "energy",
};
const kindOf = (key: string, domains: string[]): EntityKind =>
  KIND[key] ??
  (domains.some((d) => ["switch", "binary_sensor", "input_boolean"].includes(d)) ? "onoff" : "any");

const CIRC_ELEMENTS: Record<CircKey, { pl: string; en: string; domains: string[] }> = {
  pump: {
    pl: "Pompa obiegu",
    en: "Circuit pump",
    domains: ["switch", "binary_sensor", "sensor", "input_boolean", "fan"],
  },
  valve: {
    pl: "Zawór mieszający / siłownik",
    en: "Mixing valve / actuator",
    domains: ["number", "sensor", "valve", "cover", "input_number", "climate"],
  },
  supply: { pl: "Temp. zasilania obiegu", en: "Circuit supply temp", domains: ["sensor"] },
  return: { pl: "Temp. powrotu obiegu", en: "Circuit return temp", domains: ["sensor"] },
};

/** Drawn elements whose entity is a field of the heat source config (one source of truth). */
const PLANT_FIELD: Partial<Record<ElementKey, keyof HeatPlantConfig>> = {
  boiler: "source_entity",
  supply: "supply_temp_sensor",
  return: "return_temp_sensor",
  flue: "flue_temp_sensor",
  feeder: "feeder_entity",
  hopper: "hopper_level_sensor",
  blower: "blower_sensor",
  boiler_pump: "ch_pump_entity",
  dhw_tank: "dhw_temp_sensor",
  dhw_pump: "dhw_pump_entity",
  dhw_circ: "dhw_circulation_pump_entity",
  boiler_room: "boiler_room_temp_sensor",
  dhw_heater: "dhw_electric_entity",
};

type PlantKey = keyof HeatPlantConfig;
interface ExtraPicker {
  field: PlantKey;
  pl: string;
  en: string;
  domains: string[];
}
interface ExtraNumber {
  field: PlantKey;
  pl: string;
  en: string;
  unit: string;
  min: number;
  max: number;
  step: number;
}
/** Further entities and settings that belong to a drawn element (formerly in the settings dialog). */
const ELEMENT_EXTRAS: Partial<
  Record<ElementKey, { pickers?: ExtraPicker[]; numbers?: ExtraNumber[] }>
> = {
  boiler: {
    pickers: [
      {
        field: "boiler_target_temp_entity",
        pl: "Zadana temp. kotła (zapis do sterownika)",
        en: "Boiler target temp (writable)",
        domains: ["number", "input_number", "climate", "water_heater"],
      },
      {
        field: "dhw_target_temp_entity",
        pl: "Zadana temp. CWU (zapis do sterownika)",
        en: "DHW target temp (writable)",
        domains: ["number", "input_number", "water_heater"],
      },
    ],
  },
  supply: {
    pickers: [
      {
        field: "flow_rate_sensor",
        pl: "Przepływomierz (l/min)",
        en: "Flow meter (l/min)",
        domains: ["sensor"],
      },
    ],
    numbers: [
      {
        field: "flow_rate_l_min",
        pl: "Przepływ stały, gdy brak czujnika",
        en: "Fixed flow without sensor",
        unit: "l/min",
        min: 0,
        max: 200,
        step: 0.5,
      },
    ],
  },
  feeder: {
    pickers: [
      {
        field: "feeder_temp_sensor",
        pl: "Temp. podajnika",
        en: "Feeder temperature",
        domains: ["sensor"],
      },
      {
        field: "feeder_work_time_sensor",
        pl: "Czas pracy podajnika (s)",
        en: "Feeder work time (s)",
        domains: ["sensor", "number", "input_number"],
      },
      {
        field: "feeder_pause_time_sensor",
        pl: "Czas przerwy podajnika (s)",
        en: "Feeder pause time (s)",
        domains: ["sensor", "number", "input_number"],
      },
    ],
    numbers: [
      {
        field: "feeder_work_time_s",
        pl: "Praca podajnika (gdy brak czujnika)",
        en: "Feeder work (no sensor)",
        unit: "s",
        min: 0,
        max: 600,
        step: 1,
      },
      {
        field: "feeder_pause_time_s",
        pl: "Przerwa podajnika (gdy brak czujnika)",
        en: "Feeder pause (no sensor)",
        unit: "s",
        min: 0,
        max: 3600,
        step: 1,
      },
    ],
  },
  blower: {
    pickers: [
      {
        field: "blower_mode_sensor",
        pl: "Tryb nadmuchu",
        en: "Blower mode",
        domains: ["sensor", "select", "input_select"],
      },
    ],
  },
  boiler_pump: {
    numbers: [
      {
        field: "ch_pump_min_supply_temp",
        pl: "Start pompy od temp. kotła",
        en: "Pump start from boiler temp",
        unit: "°C",
        min: 10,
        max: 80,
        step: 1,
      },
      {
        field: "ch_pump_overrun_temp",
        pl: "Wymuszenie pompy (przegrzanie) od",
        en: "Forced run (overheat) from",
        unit: "°C",
        min: 50,
        max: 99,
        step: 1,
      },
    ],
  },
  dhw_heater: {
    pickers: [
      {
        field: "dhw_electric_energy_sensor",
        pl: "Licznik grzałki (kWh) lub moc (W)",
        en: "Heater meter (kWh) or power (W)",
        domains: ["sensor"],
      },
    ],
    numbers: [
      {
        field: "dhw_electric_power_kw",
        pl: "Moc grzałki",
        en: "Heater power",
        unit: "kW",
        min: 0,
        max: 30,
        step: 0.1,
      },
    ],
  },
  dhw_tank: {
    pickers: [
      {
        field: "dhw_supply_temp_sensor",
        pl: "Temp. zasilania wężownicy CWU",
        en: "DHW coil supply temp",
        domains: ["sensor"],
      },
    ],
    numbers: [
      {
        field: "dhw_target_temp",
        pl: "Zadana CWU",
        en: "DHW target",
        unit: "°C",
        min: 30,
        max: 75,
        step: 1,
      },
      {
        field: "dhw_hysteresis",
        pl: "Histereza CWU",
        en: "DHW hysteresis",
        unit: "K",
        min: 1,
        max: 15,
        step: 0.5,
      },
      {
        field: "dhw_min_supply_delta",
        pl: "Kocioł cieplejszy od CWU o min.",
        en: "Boiler above DHW by at least",
        unit: "K",
        min: 0,
        max: 20,
        step: 0.5,
      },
    ],
  },
};

const ON_STATES = new Set([
  "on",
  "heat",
  "heating",
  "open",
  "opening",
  "running",
  "active",
  "auto",
  "true",
]);

/** Temperature → pipe colour (blue 20 °C … red 75 °C). */
const TEMP_STOPS: Array<[number, [number, number, number]]> = [
  [15, [21, 101, 192]], // deep blue
  [30, [30, 136, 229]], // blue
  [40, [92, 107, 192]], // indigo
  [48, [142, 36, 170]], // purple
  [56, [216, 27, 96]], // magenta
  [64, [244, 81, 30]], // orange-red
  [75, [229, 57, 53]], // red
];

/** Temperature → pipe colour (blue = cold … purple … red = hot). */
function tempColor(t: number | null, fallback: string): string {
  if (t == null || Number.isNaN(t)) return fallback;
  if (t <= TEMP_STOPS[0][0]) return `rgb(${TEMP_STOPS[0][1].join(",")})`;
  for (let i = 1; i < TEMP_STOPS.length; i++) {
    const [t1, c1] = TEMP_STOPS[i];
    if (t <= t1) {
      const [t0, c0] = TEMP_STOPS[i - 1];
      const k = (t - t0) / (t1 - t0);
      const c = c0.map((v, j) => Math.round(v + (c1[j] - v) * k));
      return `rgb(${c.join(",")})`;
    }
  }
  return `rgb(${TEMP_STOPS[TEMP_STOPS.length - 1][1].join(",")})`;
}

const fmt = (v: number | null | undefined, d = 0) =>
  v == null || Number.isNaN(v) ? "--" : v.toFixed(d);

@customElement("rs-boiler-schematic")
export class RsBoilerSchematic extends LitElement {
  @property({ attribute: false }) public hass!: HomeAssistant;
  @property({ attribute: false }) public plant!: HeatPlantConfig;
  @property({ attribute: false }) public live?: HeatPlantLive;
  @property({ attribute: false }) public rooms: Record<string, RoomConfig> = {};
  /** Open in edit mode once (a just-added heat source). */
  @property({ type: Boolean }) public autoEdit = false;
  /** Drawing only (no toolbar, editor or legend), e.g. in the setup wizard. */
  @property({ type: Boolean, reflect: true }) public preview = false;

  @state() private _editing = false;
  @state() private _draft: Schematic | null = null;
  @state() private _selected: string | null = null;
  @state() private _big = false;
  /** Heat source fields changed in the editor (entities, settings), saved with the schematic. */
  @state() private _plantDraft: Partial<HeatPlantConfig> = {};
  /** The whole schematic folded to its status bar (remembered per heat source). */
  @state() private _collapsed = false;
  @state() private _sections: Partial<Record<SectionId, boolean>> = {};
  /** Circuit parts the user asked to add (shown before they have a value). */
  @state() private _reveal = new Set<string>();
  /** Element that was just added: highlighted for a moment. */
  @state() private _flash: string | null = null;
  @state() private _warnOpen = false;
  private _flashTimer?: ReturnType<typeof setTimeout>;
  private _collapsedLoadedFor = "";

  private get _isPl(): boolean {
    return (this.hass?.language ?? "en").toLowerCase().startsWith("pl");
  }
  private _lbl(m: { pl: string; en: string }): string {
    return this._t(m.pl, m.en);
  }

  private _t(pl: string, en: string) {
    return tr(this.hass?.language, pl, en);
  }

  /** The heat source as it will be saved (config + unsaved edits). */
  private get _p(): HeatPlantConfig {
    return { ...this.plant, ...this._plantDraft };
  }

  private get _s(): Schematic {
    return this._draft ?? this._stored();
  }

  private _stored(): Schematic {
    return migrateRooms(
      normalizeSchematic(this.plant?.schematic, this.plant),
      this.plant,
      (id) => this._isUnderfloorDevice(id),
      (id) => this._roomOfDevice(id),
    );
  }

  private get _storeKey(): string {
    return `roommind.schematic.collapsed.${this.plant?.id ?? ""}`;
  }

  protected willUpdate(): void {
    if (this.plant && this._collapsedLoadedFor !== this.plant.id) {
      this._collapsedLoadedFor = this.plant.id;
      try {
        this._collapsed = window.localStorage.getItem(this._storeKey) === "1";
      } catch {
        this._collapsed = false;
      }
    }
  }

  private _toggleCollapsed() {
    this._collapsed = !this._collapsed;
    try {
      window.localStorage.setItem(this._storeKey, this._collapsed ? "1" : "0");
    } catch {
      /* storage unavailable: only for this view */
    }
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    if (this._flashTimer) clearTimeout(this._flashTimer);
  }

  protected updated(): void {
    if (this.autoEdit && !this._editing && this.plant) {
      this._collapsed = false;
      this._startEdit();
      this.dispatchEvent(
        new CustomEvent("schematic-edit-started", { bubbles: true, composed: true }),
      );
    }
  }

  // ───────────────────────────── rooms ─────────────────────────────

  private _roomIds(): string[] {
    return Object.entries(this.rooms ?? {})
      .filter(([, r]) => !r.is_outdoor)
      .map(([id]) => id);
  }

  private _roomName(id: string): string {
    return this.rooms?.[id]?.display_name || this.hass?.areas?.[id]?.name || id;
  }

  private _roomDevices(areaId: string): string[] {
    const r = this.rooms?.[areaId];
    if (!r) return [];
    const ids = r.devices?.length
      ? r.devices.filter((d) => d.type !== "ac").map((d) => d.entity_id)
      : [...(r.thermostats ?? [])];
    return ids.filter(Boolean);
  }

  private _roomOfDevice(entityId: string): string {
    for (const [id, r] of Object.entries(this.rooms ?? {})) {
      const ids = r.devices?.map((d) => d.entity_id) ?? [
        ...(r.thermostats ?? []),
        ...(r.acs ?? []),
      ];
      if (ids.includes(entityId)) return id;
    }
    return "";
  }

  private _isUnderfloorDevice(entityId: string): boolean {
    for (const r of Object.values(this.rooms ?? {})) {
      for (const d of r.devices ?? []) {
        if (d.entity_id === entityId)
          return d.heating_system_type === "underfloor" || r.heating_system_type === "underfloor";
      }
      if ((r.thermostats ?? []).includes(entityId)) return r.heating_system_type === "underfloor";
    }
    return false;
  }

  private _friendly(id: string): string {
    return (this.hass?.states?.[id]?.attributes?.friendly_name as string | undefined) || id;
  }

  /** The first underfloor circuit drives the source's own underfloor pump / supply sensor. */
  private _isMainUfh(c: SchematicCircuit, s: Schematic = this._s): boolean {
    return c.emitter === "ufh" && s.circuits.find((x) => x.emitter === "ufh")?.id === c.id;
  }

  // ───────────────────────────── entity helpers ─────────────────────────────

  private _plantField(key: ElementKey): string {
    const field = PLANT_FIELD[key];
    if (!field) return "";
    const v = this._p[field];
    if (typeof v === "string" && v) return v;
    // older plants: feeder known only by its temperature sensor
    if (key === "feeder") return this._p.feeder_temp_sensor ?? "";
    return "";
  }

  private _entity(key: ElementKey): string {
    if (PLANT_FIELD[key]) return this._plantField(key) || this._s.bindings[key] || "";
    return this._s.bindings[key] || "";
  }

  private _circEntity(c: SchematicCircuit, k: CircKey): string {
    if (this._isMainUfh(c) && (k === "pump" || k === "supply")) {
      const v = k === "pump" ? this._p.ufh_pump_entity : this._p.ufh_supply_temp_sensor;
      if (v) return v;
    }
    return c.entities?.[k] ?? "";
  }

  private _setCircEntity(c: SchematicCircuit, k: CircKey, v: string) {
    const entities = { ...(c.entities ?? {}) };
    if (this._isMainUfh(c) && (k === "pump" || k === "supply")) {
      this._setPlant(k === "pump" ? { ufh_pump_entity: v } : { ufh_supply_temp_sensor: v });
      delete entities[k];
    } else if (v) entities[k] = v;
    else delete entities[k];
    this._updCircuit(c.id, { entities });
  }

  private _setPlant(patch: Partial<HeatPlantConfig>) {
    this._plantDraft = { ...this._plantDraft, ...patch };
  }

  private _num(id: string): number | null {
    if (!id) return null;
    const st = this.hass?.states?.[id];
    if (!st) return null;
    const attrTemp = st.attributes?.current_temperature;
    const v = parseFloat(typeof attrTemp === "number" ? String(attrTemp) : st.state);
    return Number.isFinite(v) ? v : null;
  }

  private _on(id: string): boolean | null {
    if (!id) return null;
    const st = this.hass?.states?.[id];
    if (!st) return null;
    const s = String(st.state).toLowerCase();
    if (ON_STATES.has(s)) return true;
    const n = parseFloat(s);
    if (Number.isFinite(n)) return n > 0;
    return false;
  }

  /** Pump speed 0–100 % from a numeric state or a percentage attribute, null if unknown. */
  private _pct(id: string): number | null {
    if (!id) return null;
    const st = this.hass?.states?.[id];
    if (!st) return null;
    const a = st.attributes ?? {};
    for (const k of ["percentage", "speed_pct", "power_pct", "level"]) {
      const v = a[k];
      if (typeof v === "number") return Math.max(0, Math.min(100, v));
    }
    const n = parseFloat(String(st.state));
    if (Number.isFinite(n)) return Math.max(0, Math.min(100, n));
    return null;
  }

  /** Flow animation duration for a pump speed: 1.7 s (slow) … 0.4 s (full speed). */
  private _dur(pct: number | null, fallback = 0.9): number {
    if (pct == null) return fallback;
    return +(1.7 - 1.3 * (pct / 100)).toFixed(2);
  }

  private _circSpeed(c: SchematicCircuit, fallback: number): number {
    return this._dur(this._pct(this._circEntity(c, "pump")), fallback);
  }

  /**
   * No entity assigned anywhere yet: the drawing runs as a working boiler room (burning, pumps on,
   * typical temperatures), assuming the user will assign the entities. The first entity switches
   * the whole drawing to real data.
   */
  private get _demo(): boolean {
    const s = this._s;
    const p = this._p as unknown as Record<string, unknown>;
    if (Object.values(s.bindings).some(Boolean)) return false;
    if (s.circuits.some((c) => Object.values(c.entities ?? {}).some(Boolean))) return false;
    for (const f of Object.values(PLANT_FIELD)) if (f && p[f]) return false;
    for (const f of [
      "source_entity",
      "energy_sensor",
      "fuel_consumption_sensor",
      "hopper_level_sensor",
    ])
      if (p[f]) return false;
    return true;
  }

  private _circFlow(c: SchematicCircuit, systemFlow: boolean): boolean {
    if (this._demo) return true;
    const id = this._circEntity(c, "pump");
    const v = this._on(id);
    if (v != null) return v;
    if (c.pump === "none") return systemFlow;
    if (c.emitter === "ufh" && this.live?.ufh_pump_active != null)
      return !!this.live.ufh_pump_active;
    return !!this.live?.ch_pump_active;
  }

  private _computeLive(s: Schematic): Live {
    if (this._demo) return this._demoLive(s);
    const l = this.live;
    const num = (k: ElementKey, fb: number | null | undefined) =>
      this._num(this._entity(k)) ?? fb ?? null;
    const on = (k: ElementKey, fb: boolean) => this._on(this._entity(k)) ?? fb;
    const supply = num("supply", l?.supply_temp);
    const ret = num("return", l?.return_temp);
    const state = l?.state ?? "idle";
    const hold = state === "hold" || !!l?.in_fire_hold;
    const burning =
      !!l?.source_active ||
      state === "heating" ||
      state === "dhw" ||
      state === "heating_and_dhw" ||
      state === "active";
    const boilerPumpOn =
      s.boiler_pump === "none" ? burning : on("boiler_pump", !!l?.ch_pump_active);
    const primaryFlow = boilerPumpOn || !!l?.overheat_protect;
    const rpPumpOn = on("rp_pump", primaryFlow);
    const sepPumpOn = on("sep_pump", primaryFlow);
    const anyCirc = s.circuits.some((c) => this._circFlow(c, false));
    const systemFlow = s.separation === "none" ? primaryFlow || anyCirc : sepPumpOn || anyCirc;
    const sysSupply = num("sys_supply", null) ?? supply;
    const sysReturn = num("sys_return", null) ?? ret;
    const secSupply = s.separation !== "none" ? (num("sep_top", null) ?? sysSupply) : sysSupply;
    const secReturn = s.separation !== "none" ? (num("sep_bottom", null) ?? sysReturn) : sysReturn;
    const dhwPumpFb = !!l?.dhw_pump_active || state === "dhw" || state === "heating_and_dhw";
    const dhwFlow =
      s.dhw_priority === "diverter" ? on("dhw_diverter", dhwPumpFb) : on("dhw_pump", dhwPumpFb);
    const feederOn = on("feeder", !!l?.feeder_active);
    const blowerPct = num("blower", l?.blower_pct ?? null);
    const blowerOn = blowerPct != null ? blowerPct > 0 : burning;
    return {
      supply,
      ret,
      sysSupply,
      sysReturn,
      secSupply,
      secReturn,
      dhw: num("dhw_tank", l?.dhw_temp),
      flue: num("flue", l?.flue_temp),
      feeder: l?.feeder_temp ?? null,
      burning,
      hold,
      power: l?.mean_power_pct ?? (burning ? 60 : 0),
      feederOn,
      blowerOn,
      blowerPct,
      hopperPct: num("hopper", l?.hopper_pct ?? null),
      hopperKg: l?.fuel_remaining_kg ?? null,
      primaryFlow,
      systemFlow,
      secondaryFlow: systemFlow,
      dhwFlow,
      circFlow: on("dhw_circ", !!l?.dhw_circulation_pump_active),
      solarFlow: on("solar_pump", false),
      secondFlow: on("second_pump", false),
      boilerPumpOn,
      rpPumpOn,
      sepPumpOn,
      ...this._speedsAndSafety(s, {
        supply,
        ret,
        burning,
        flue: num("flue", l?.flue_temp),
        blowerPct,
      }),
    };
  }

  /** Typical values of a running boiler room, for the drawing before any entity is assigned. */
  private _demoLive(s: Schematic): Live {
    const lowTemp = s.body === "heat_pump";
    const supply = lowTemp ? 40 : 62;
    const ret = lowTemp ? 33 : 48;
    const flame = s.body !== "heat_pump" && s.body !== "electric";
    const flue = flame ? (s.body === "gas" ? 65 : 140) : null;
    const tank = s.dhw !== "none" && s.dhw !== "electric_only";
    return {
      supply,
      ret,
      sysSupply: supply - 4,
      sysReturn: ret - 3,
      secSupply: supply - 4,
      secReturn: ret - 3,
      dhw: s.dhw === "none" ? null : 50,
      flue,
      feeder: s.feeder_side !== "none" ? 30 : null,
      burning: true,
      hold: false,
      power: 60,
      feederOn: s.feeder_side !== "none",
      blowerOn: true,
      blowerPct: 60,
      hopperPct: s.feeder_side !== "none" ? 70 : null,
      hopperKg: null,
      primaryFlow: true,
      systemFlow: true,
      secondaryFlow: true,
      dhwFlow: tank,
      circFlow: s.dhw_circulation,
      solarFlow: s.solar !== "none",
      secondFlow: s.second_source !== "none",
      boilerPumpOn: true,
      rpPumpOn: true,
      sepPumpOn: true,
      ...this._speedsAndSafety(s, { supply, ret, burning: true, flue, blowerPct: 60 }),
      // a preview never raises an alarm
      overheat: false,
      lowReturn: false,
      burnback: false,
      flueHigh: false,
      fireOut: false,
      ufhOverheat: false,
      frost: false,
      defrost: false,
      compressorPct: s.body === "heat_pump" ? 60 : null,
    };
  }

  private _speedsAndSafety(
    s: Schematic,
    v: {
      supply: number | null;
      ret: number | null;
      burning: boolean;
      flue: number | null;
      blowerPct: number | null;
    },
  ) {
    const l = this.live;
    const p = this._p;
    // pump speed if the entity reports one, else the measured flow, else a normal pace
    const flow = l?.flow_rate_l_min ?? null;
    const flowPct = flow != null && flow > 0 ? Math.min(100, flow * 4) : null;
    const primarySpeed = this._dur(this._pct(this._entity("boiler_pump")) ?? flowPct);
    const systemSpeed = this._dur(this._pct(this._entity("sep_pump")), primarySpeed);
    const dhwSpeed = this._dur(this._pct(this._entity("dhw_pump")), primarySpeed);
    const power = l?.mean_power_pct ?? (v.burning ? 60 : 0);
    const flameSpeed = +(0.55 - 0.35 * (Math.min(100, power) / 100)).toFixed(2);
    const smokeSpeed = v.flue != null ? +Math.max(1.2, 4 - (v.flue / 250) * 2.8).toFixed(2) : 3;
    const blowerSpeed =
      v.blowerPct != null && v.blowerPct > 0 ? +(1.6 - 1.3 * (v.blowerPct / 100)).toFixed(2) : 0.5;
    const solid = isSolid(s);
    const feederT = l?.feeder_temp ?? null;
    const ufhT = this._num(this._p.ufh_supply_temp_sensor ?? "") ?? l?.ufh_supply_temp ?? null;
    const compressorPct = s.body === "heat_pump" ? this._pct(this._entity("hp_compressor")) : null;
    return {
      primarySpeed,
      systemSpeed,
      dhwSpeed,
      flameSpeed,
      smokeSpeed,
      blowerSpeed,
      overheat:
        !!l?.overheat_protect || (v.supply != null && v.supply >= (p.ch_pump_overrun_temp ?? 90)),
      lowReturn:
        !!l?.low_return_warning ||
        (solid && v.burning && v.ret != null && v.ret < (p.return_min_temp ?? 45)),
      burnback:
        !!l?.feeder_overheat_warning || (feederT != null && feederT > (p.feeder_max_temp ?? 60)),
      flueHigh: !!l?.flue_high_warning || (v.flue != null && v.flue > (p.flue_max_temp ?? 220)),
      fireOut: !!l?.fire_out_warning,
      ufhOverheat:
        !!l?.ufh_overheat_protect || (ufhT != null && ufhT > (p.ufh_max_supply_temp ?? 48) + 2),
      frost: v.supply != null && v.supply < 5,
      defrost: s.body === "heat_pump" && !!this._on(this._entity("hp_defrost")),
      compressorPct,
    };
  }

  // ───────────────────────────── interaction ─────────────────────────────

  private _onEl(key: string) {
    if (this._editing) {
      this._selected = this._selected === key ? null : key;
      return;
    }
    let id = "";
    if (key.startsWith("circ:")) {
      const [, cid, k] = key.split(":");
      const c = this._s.circuits.find((x) => x.id === cid);
      if (c) {
        id =
          this._circEntity(c, (k as CircKey) || "pump") ||
          this._circEntity(c, "supply") ||
          this._circEntity(c, "pump") ||
          this._circEntity(c, "valve");
      }
    } else {
      id = this._entity(key as ElementKey);
    }
    if (id) openEntityInfo(this, id);
  }

  private _startEdit() {
    this._draft = structuredClone(this._stored());
    this._plantDraft = {};
    this._editing = true;
    this._selected = null;
  }

  private _cancelEdit() {
    this._draft = null;
    this._plantDraft = {};
    this._editing = false;
    this._selected = null;
  }

  /** Everything the editor changed, as one patch of the heat source config. */
  private _buildPatch(s: Schematic): Partial<HeatPlantConfig> {
    const patch: Partial<HeatPlantConfig> = { ...this._plantDraft };
    const bindings = { ...s.bindings };
    // entities of drawn elements live on the heat source itself
    for (const [key, field] of Object.entries(PLANT_FIELD) as Array<[ElementKey, PlantKey]>) {
      if (bindings[key]) {
        if (!(field in patch)) (patch as Record<string, unknown>)[field] = bindings[key];
        delete bindings[key];
      }
    }
    const roomSet = new Set<string>();
    const devSet = new Set<string>();
    for (const c of s.circuits) {
      (c.rooms ?? []).forEach((r) => roomSet.add(r));
      (c.devices ?? []).forEach((d) => devSet.add(d));
    }
    patch.assigned_rooms = [...roomSet];
    patch.assigned_devices = [...devSet];
    patch.plant_type = plantTypeForBody(s.body);
    patch.schematic = { ...s, bindings } as unknown as Record<string, unknown>;
    return patch;
  }

  private _save() {
    if (!this._draft) return;
    const patch = this._buildPatch(this._draft);
    this.dispatchEvent(
      new CustomEvent("schematic-save", {
        detail: { plantId: this.plant.id, patch },
        bubbles: true,
        composed: true,
      }),
    );
    this._editing = false;
    this._selected = null;
    // keep showing the saved state until the new config arrives
    this._draft = null;
    this._plantDraft = {};
    this.plant = { ...this.plant, ...patch };
  }

  private _sec(id: SectionId, def: boolean): boolean {
    return this._sections[id] ?? def;
  }

  private _onToggle(id: SectionId, e: Event) {
    const open = (e.target as HTMLDetailsElement).open;
    if (this._sections[id] !== open) this._sections = { ...this._sections, [id]: open };
  }

  /**
   * A newly added element: fold the editor sections, open the element's own small box and bring
   * it to the middle of the drawing, so its entities can be added one by one.
   */
  private async _focus(key: string) {
    this._selected = key;
    this._sections = Object.fromEntries(SECTIONS.map((id) => [id, false]));
    this._flash = key;
    if (this._flashTimer) clearTimeout(this._flashTimer);
    this._flashTimer = setTimeout(() => (this._flash = null), 2600);
    await this.updateComplete;
    const canvas = this.renderRoot.querySelector<HTMLElement>(".canvas");
    const el = this.renderRoot.querySelector(`g.el[data-key="${CSS.escape(key)}"]`);
    if (canvas && el) {
      const er = el.getBoundingClientRect();
      const cr = canvas.getBoundingClientRect();
      canvas.scrollBy({
        left: er.left + er.width / 2 - (cr.left + cr.width / 2),
        behavior: "smooth",
      });
    }
    this.renderRoot.querySelector<HTMLElement>(".editor")?.scrollTo({ top: 0, behavior: "smooth" });
    this.renderRoot
      .querySelector<HTMLElement>(".body")
      ?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }

  /** Apply a change; when it adds something to the drawing, focus that element. */
  private _updFocus(patch: Partial<Schematic>, key: string, added: boolean) {
    this._upd(patch);
    if (added) void this._focus(key);
  }

  private _upd(patch: Partial<Schematic>) {
    if (!this._draft) return;
    // a part that needs another one brings it along, so it shows up in the drawing
    this._draft = ensureDeps({ ...this._draft, ...patch }, patch);
  }

  private _bind(key: string, entityId: string) {
    if (!this._draft) return;
    const field = PLANT_FIELD[key as ElementKey];
    if (field) {
      this._setPlant({ [field]: entityId } as Partial<HeatPlantConfig>);
      if (this._draft.bindings[key]) {
        const b = { ...this._draft.bindings };
        delete b[key];
        this._upd({ bindings: b });
      }
      return;
    }
    const bindings = { ...this._draft.bindings };
    if (entityId) bindings[key] = entityId;
    else delete bindings[key];
    this._upd({ bindings });
  }

  private _updCircuit(id: string, patch: Partial<SchematicCircuit>) {
    if (!this._draft) return;
    this._upd({
      circuits: this._draft.circuits.map((c) => (c.id === id ? { ...c, ...patch } : c)),
    });
  }

  private _addCircuit(emitter: Emitter) {
    if (!this._draft) return;
    const names: Record<Emitter, string> = {
      radiators: this._t("Grzejniki", "Radiators"),
      ufh: this._t("Podłogówka", "Underfloor"),
      wall: this._t("Ogrzewanie ścienne", "Wall heating"),
      fancoil: this._t("Klimakonwektor", "Fan coil"),
      air_heater: this._t("Nagrzewnica", "Air heater"),
      pool: this._t("Basen", "Pool"),
      garage: this._t("Garaż", "Garage"),
      other: this._t("Obieg", "Circuit"),
    };
    // the smallest working circuit: no own pump, no valve, no sensors – added one by one
    const c: SchematicCircuit = {
      id: newCircuitId(),
      name: names[emitter],
      emitter,
      mixing: "none",
      pump: "none",
      entities: {},
      rooms: [],
      devices: [],
    };
    this._upd({ circuits: [...this._draft.circuits, c] });
    void this._focus(`circ:${c.id}`);
  }

  private _moveCircuit(id: string, dir: -1 | 1) {
    if (!this._draft) return;
    const list = [...this._draft.circuits];
    const i = list.findIndex((c) => c.id === id);
    const j = i + dir;
    if (i < 0 || j < 0 || j >= list.length) return;
    [list[i], list[j]] = [list[j], list[i]];
    this._upd({ circuits: list });
  }

  private _removeCircuit(id: string) {
    if (!this._draft) return;
    this._upd({ circuits: this._draft.circuits.filter((c) => c.id !== id) });
    this._selected = null;
  }

  // ───────────────────────────── warnings ─────────────────────────────

  /** Hydraulic and setup checks of the drawn boiler room. */
  private _configWarnings(s: Schematic): Warn[] {
    const w: Warn[] = [];
    const p = this._p;
    const t = (pl: string, en: string) => this._t(pl, en);
    const solid = isSolid(s);
    const dhwDrawn = s.dhw !== "none" && s.dhw !== "buffer_coil" && s.dhw !== "electric_only";
    if (solid && s.expansion === "closed" && !s.safety_cooling)
      w.push({
        sev: "critical",
        key: "boiler",
        text: t(
          "Układ zamknięty z kotłem na paliwo stałe wymaga zabezpieczenia przed przegrzaniem (wężownica schładzająca / zawór STS).",
          "A closed system with a solid-fuel boiler needs overheat protection (cooling coil / thermal discharge valve).",
        ),
      });
    if (solid && s.return_protection === "none" && s.separation !== "buffer")
      w.push({
        sev: "warning",
        key: "boiler",
        text: t(
          "Kocioł na paliwo stałe bez ochrony powrotu: zimny powrót daje kondensację i smołę. Dodaj zawór 4D, zawór termostatyczny lub pompę przewałową.",
          "Solid-fuel boiler without return protection: a cold return causes condensation and tar. Add a 4-way valve, a thermostatic valve or a bypass pump.",
        ),
      });
    if (isAutoFeed(s) && s.feeder_side === "none")
      w.push({
        sev: "info",
        key: "boiler",
        text: t(
          "Kocioł z podajnikiem, ale podajnik nie jest narysowany.",
          "Auto-fed boiler, but no feeder is drawn.",
        ),
      });
    const maxT = Number(
      typeSetting(s, s.body === "heat_pump" ? "max_flow_temp" : "max_supply_temp") ?? 0,
    );
    if (maxT && p.target_supply_temp > maxT)
      w.push({
        sev: "warning",
        key: "boiler",
        text: t(
          `Zadana temperatura kotła ${fmt(p.target_supply_temp)}° jest wyższa niż dopuszczalna ${fmt(maxT)}° dla tego źródła.`,
          `Boiler target ${fmt(p.target_supply_temp)}° is above the ${fmt(maxT)}° this source allows.`,
        ),
      });
    for (const c of s.circuits) {
      const key = `circ:${c.id}`;
      const name = c.name || this._emitterName(c.emitter);
      const lowTemp = c.emitter === "ufh" || c.emitter === "wall";
      if (
        lowTemp &&
        c.mixing === "none" &&
        p.target_supply_temp > (p.ufh_max_supply_temp ?? 48) &&
        s.separation !== "plate_hx"
      )
        w.push({
          sev: "critical",
          key,
          text: t(
            `${name}: ogrzewanie niskotemperaturowe bez zaworu mieszającego, a kocioł grzeje do ${fmt(p.target_supply_temp)}°. Dodaj zawór mieszający.`,
            `${name}: low-temperature heating without a mixing valve while the boiler heats to ${fmt(p.target_supply_temp)}°. Add a mixing valve.`,
          ),
        });
      if (c.mixing !== "none" && c.pump === "none")
        w.push({
          sev: "warning",
          key,
          text: t(
            `${name}: zawór mieszający bez własnej pompy – za zaworem zwykle potrzebna jest pompa obiegu.`,
            `${name}: mixing valve without its own pump – a circuit pump after the valve is usually needed.`,
          ),
        });
      if (!(c.rooms ?? []).length)
        w.push({
          sev: "info",
          key,
          text: t(`${name}: brak przypisanych pokoi.`, `${name}: no rooms assigned.`),
        });
    }
    if (
      (s.separation === "hydraulic_separator" || s.separation === "plate_hx") &&
      !s.secondary_pump &&
      s.circuits.every((c) => c.pump === "none")
    )
      w.push({
        sev: "warning",
        key: "sep_top",
        text: t(
          "Za sprzęgłem / wymiennikiem nie ma żadnej pompy – obiegi nie dostaną wody.",
          "There is no pump after the separator / exchanger – the circuits get no water.",
        ),
      });
    if (s.body === "heat_pump" && s.separation === "none")
      w.push({
        sev: "info",
        key: "boiler",
        text: t(
          `Pompa ciepła bez bufora/sprzęgła: zapewnij min. przepływ ${fmt(Number(typeSetting(s, "min_flow_l_min") ?? 0))} l/min (np. obieg bez zaworów termostatycznych).`,
          `Heat pump without buffer/separator: keep the minimum flow of ${fmt(Number(typeSetting(s, "min_flow_l_min") ?? 0))} l/min (e.g. one circuit without thermostatic valves).`,
        ),
      });
    if (s.body === "gas" && typeSetting(s, "condensing") && p.target_supply_temp > 60)
      w.push({
        sev: "info",
        key: "boiler",
        text: t(
          "Kocioł kondensacyjny przy zasilaniu powyżej 60° rzadko kondensuje – niższa temperatura to mniejsze zużycie gazu.",
          "A condensing boiler above 60° supply rarely condenses – a lower temperature saves gas.",
        ),
      });
    if (!this._entity("supply"))
      w.push({
        sev: "info",
        key: "supply",
        text: t(
          "Przypisz czujnik temperatury kotła (zasilanie).",
          "Assign the boiler supply temperature sensor.",
        ),
      });
    if (s.boiler_pump !== "none" && !this._entity("boiler_pump"))
      w.push({
        sev: "info",
        key: "boiler_pump",
        text: t("Przypisz encję pompy CO.", "Assign the CH pump entity."),
      });
    if (dhwDrawn && s.dhw_priority === "pump" && !this._entity("dhw_pump"))
      w.push({
        sev: "info",
        key: "dhw_pump",
        text: t("Przypisz encję pompy ładującej CWU.", "Assign the DHW charging pump entity."),
      });
    if (s.solar !== "none" && !this._entity("solar_temp"))
      w.push({
        sev: "info",
        key: "solar_temp",
        text: t("Przypisz czujnik temperatury kolektora.", "Assign the solar collector sensor."),
      });
    return w;
  }

  /** Warnings the heat source reports right now. */
  private _liveWarnings(): Warn[] {
    return (this.live?.warnings ?? []).map((w) => ({
      sev: w.severity,
      text: `${w.title}${w.detail ? ` – ${w.detail}` : ""}`,
    }));
  }

  /** Safety states drawn as alarms (pulsing). */
  private _alarms(lv: Live): Array<{ cls: "hot" | "cold" | "info"; text: string; key: string }> {
    const a: Array<{ cls: "hot" | "cold" | "info"; text: string; key: string }> = [];
    const t = (pl: string, en: string) => this._t(pl, en);
    if (lv.overheat)
      a.push({
        cls: "hot",
        key: "boiler",
        text: t(
          "Przegrzanie kotła – pompy wymuszone, schładzanie awaryjne",
          "Boiler overheating – pumps forced, emergency cooling",
        ),
      });
    if (lv.burnback)
      a.push({
        cls: "hot",
        key: "feeder",
        text: t("Cofnięcie żaru do podajnika!", "Burn-back into the feeder!"),
      });
    if (lv.flueHigh)
      a.push({
        cls: "hot",
        key: "flue",
        text: t("Za wysoka temperatura spalin", "Flue gas too hot"),
      });
    if (lv.ufhOverheat)
      a.push({
        cls: "hot",
        key: "boiler",
        text: t("Podłogówka za gorąca – pompa zatrzymana", "Underfloor too hot – pump stopped"),
      });
    if (lv.lowReturn)
      a.push({
        cls: "cold",
        key: "return",
        text: t(
          "Zimny powrót – ryzyko kondensacji i smoły",
          "Cold return – risk of condensation and tar",
        ),
      });
    if (lv.frost)
      a.push({
        cls: "cold",
        key: "boiler",
        text: t("Ryzyko zamarznięcia instalacji", "Risk of the system freezing"),
      });
    if (lv.fireOut)
      a.push({ cls: "cold", key: "boiler", text: t("Kocioł wygasł", "Fire went out") });
    if (lv.defrost)
      a.push({
        cls: "info",
        key: "boiler",
        text: t("Pompa ciepła odszrania parownik", "Heat pump is defrosting"),
      });
    return a;
  }

  private _onWarn(key?: string) {
    if (!key) return;
    if (this._editing) void this._focus(key);
    else {
      this._flash = key;
      if (this._flashTimer) clearTimeout(this._flashTimer);
      this._flashTimer = setTimeout(() => (this._flash = null), 2600);
      void this.updateComplete.then(() => {
        const canvas = this.renderRoot.querySelector<HTMLElement>(".canvas");
        const el = this.renderRoot.querySelector(`g.el[data-key="${CSS.escape(key)}"]`);
        if (canvas && el) {
          const er = el.getBoundingClientRect();
          const cr = canvas.getBoundingClientRect();
          canvas.scrollBy({
            left: er.left + er.width / 2 - (cr.left + cr.width / 2),
            behavior: "smooth",
          });
        }
      });
    }
  }

  private _renderWarnList(list: Warn[]): TemplateResult {
    const icon = {
      critical: "mdi:alert-octagon",
      warning: "mdi:alert-outline",
      info: "mdi:information-outline",
    };
    return html`<ul class="warn-list">
      ${list.map(
        (w) =>
          html`<li class="warn ${w.sev} ${w.key ? "link" : ""}" @click=${() => this._onWarn(w.key)}>
            <ha-icon icon=${icon[w.sev]}></ha-icon><span>${w.text}</span>
          </li>`,
      )}
    </ul>`;
  }

  // ───────────────────────────── svg primitives ─────────────────────────────

  /** A pipe: coloured line + animated flow overlay; `over` draws a gap where it crosses others. */
  private _pipe(
    d: string,
    color: string,
    flowing: boolean,
    opts: {
      w?: number;
      over?: boolean;
      dashed?: boolean;
      speed?: number;
      alarm?: "hot" | "cold";
    } = {},
  ): Svg {
    const w = opts.w ?? 7;
    return svg`
      ${opts.over ? svg`<path d=${d} class="halo" stroke-width=${w + 8}></path>` : nothing}
      ${opts.alarm ? svg`<path d=${d} class="alarm-line ${opts.alarm}" stroke-width=${w + 8}></path>` : nothing}
      <path d=${d} class="pipe ${opts.dashed ? "dashed" : ""}" stroke=${color} stroke-width=${w}></path>
      ${
        flowing
          ? svg`<path d=${d} class="flow" style=${`animation-duration:${opts.speed ?? 0.9}s`} stroke-width=${Math.max(2, w - 4)}></path>`
          : nothing
      }
    `;
  }

  /** Clickable element wrapper with a hit box. */
  private _el(
    key: string,
    box: [number, number, number, number],
    body: Svg | Svg[],
    title: string,
  ): Svg {
    const [x, y, w, h] = box;
    const sel = this._editing && this._selected === key;
    const bound = !this._editing && this._hasEntityFor(key);
    return svg`<g data-key=${key} class="el ${sel ? "sel" : ""} ${this._flash === key ? "flash" : ""} ${this._editing || bound ? "click" : ""}" @click=${(
      e: Event,
    ) => {
      e.stopPropagation();
      this._onEl(key);
    }}>
      <title>${title}</title>
      ${body}
      <rect class="hit" x=${x} y=${y} width=${w} height=${h} rx="8"></rect>
    </g>`;
  }

  private _hasEntityFor(key: string): boolean {
    if (key.startsWith("circ:")) {
      const [, cid] = key.split(":");
      const c = this._s.circuits.find((x) => x.id === cid);
      return (
        !!c &&
        (["pump", "valve", "supply", "return"] as CircKey[]).some((k) => !!this._circEntity(c, k))
      );
    }
    return !!this._entity(key as ElementKey);
  }

  private _pill(x: number, y: number, text: string, cls = ""): Svg {
    const w = Math.max(30, text.length * 6.6 + 12);
    return svg`<g class="pill ${cls}">
      <rect x=${x - w / 2} y=${y - 10} width=${w} height="20" rx="10"></rect>
      <text x=${x} y=${y + 4} text-anchor="middle">${text}</text>
    </g>`;
  }

  private _tempPill(x: number, y: number, t: number | null, cls = ""): Svg {
    if (t == null) return nothing;
    return this._pill(x, y, `${fmt(t, t < 100 ? 1 : 0)}°`, cls);
  }

  private _label(
    x: number,
    y: number,
    text: string,
    anchor: "start" | "middle" | "end" = "middle",
    cls = "",
  ): Svg {
    return svg`<text class="lbl halo-text ${cls}" x=${x} y=${y} text-anchor=${anchor}>${text}</text>`;
  }

  /** Circulation pump symbol; dir = arrow direction. */
  private _pump(
    cx: number,
    cy: number,
    dir: "right" | "left" | "down" | "up",
    active: boolean,
    speed = 0.9,
    blocked = false,
  ): Svg {
    const rot = { right: 0, down: 90, left: 180, up: 270 }[dir];
    return svg`<g class="pump ${active && !blocked ? "on" : ""} ${blocked ? "blocked" : ""}" transform="translate(${cx} ${cy})">
      <circle r="14" class="pump-body"></circle>
      ${blocked ? svg`<path d="M-10 -10 L10 10 M10 -10 L-10 10" class="pump-x"></path>` : nothing}
      <g class=${active && !blocked ? "spin" : ""} style=${`animation-duration:${(speed * 1.3).toFixed(2)}s`}>
        <path d="M0 -9 L0 9 M-9 0 L9 0" class="impeller"></path>
      </g>
      <path d="M-8 -9 L10 0 L-8 9" class="pump-tri" transform="rotate(${rot})"></path>
    </g>`;
  }

  /** Three-way valve: ports left/right (on the line) and bypass port `bp`. */
  private _valve3(
    cx: number,
    cy: number,
    line: "h" | "v",
    bp: "up" | "down" | "left" | "right",
    kind: Mixing | "motor" | "thermo",
    pos: number | null,
  ): Svg {
    const s = 9;
    const tri = (rot: number) =>
      svg`<path d="M0 0 L${-s * 1.5} ${-s} L${-s * 1.5} ${s} Z" class="valve" transform="rotate(${rot})"></path>`;
    const lineRots = line === "h" ? [0, 180] : [90, 270];
    const bpRot = { left: 0, up: 90, right: 180, down: 270 }[bp];
    const isMotor = kind === "valve3_motor" || kind === "valve4_motor" || kind === "motor";
    const isThermo = kind === "valve3_thermo" || kind === "thermo";
    const actX = line === "h" ? 0 : bp === "left" ? 18 : -18;
    const actY = line === "h" ? (bp === "down" ? -20 : 20) : 0;
    return svg`<g transform="translate(${cx} ${cy})">
      ${tri(lineRots[0])}${tri(lineRots[1])}${tri(bpRot)}
      ${
        isMotor
          ? svg`<line x1="0" y1="0" x2=${actX} y2=${actY} class="stem"></line>
             <rect x=${actX - 9} y=${actY - 8} width="18" height="16" rx="3" class="actuator"></rect>
             <text x=${actX} y=${actY + 4} class="act-txt" text-anchor="middle">M</text>`
          : isThermo
            ? svg`<line x1="0" y1="0" x2=${actX} y2=${actY} class="stem"></line>
               <circle cx=${actX} cy=${actY} r="6" class="bulb"></circle>`
            : kind === "manual"
              ? svg`<line x1="0" y1="0" x2=${actX} y2=${actY} class="stem"></line>
                 <line x1=${actX - 8} y1=${actY} x2=${actX + 8} y2=${actY} class="stem" stroke-width="3"></line>`
              : nothing
      }
      ${
        pos != null
          ? svg`<text x=${line === "h" ? 0 : actX + (actX >= 0 ? 14 : -14)} y=${line === "h" ? actY + (actY > 0 ? 22 : -14) : 4}
              class="pos-txt" text-anchor=${line === "h" ? "middle" : actX >= 0 ? "start" : "end"}>${fmt(pos)}%</text>`
          : nothing
      }
    </g>`;
  }

  // ───────────────────────────── drawing ─────────────────────────────

  private _drawHopper(
    x0: number,
    side: "left" | "right",
    bx: number,
    lv: Live,
    s: Schematic,
  ): { svg: Svg; w: number } {
    const w = s.feeder_kind === "external_tank" ? 175 : 150;
    const top = 250;
    const bottom = 440;
    const hx1 = x0 + 12;
    const hx2 = x0 + (s.feeder_kind === "external_tank" ? 150 : 122);
    const neck = (hx1 + hx2) / 2;
    const shape = `M${hx1} ${top} L${hx2} ${top} L${hx2} ${bottom - 55} L${neck + 16} ${bottom} L${neck - 16} ${bottom} L${hx1} ${bottom - 55} Z`;
    const pct = lv.hopperPct;
    const fillTop =
      pct != null ? bottom - ((bottom - top) * Math.max(0, Math.min(100, pct))) / 100 : bottom;
    const clip = `hop-${this.plant.id}`;
    const tubeY = 448;
    const burnerX = side === "left" ? bx + 32 : bx + 108;
    const tubeX1 = side === "left" ? neck - 30 : burnerX;
    const tubeX2 = side === "left" ? burnerX : neck + 30;
    const motorX = side === "left" ? tubeX1 - 28 : tubeX2;
    // screw (auger) zigzag inside the tube
    let screw = "";
    for (let x = tubeX1 + 4; x < tubeX2 - 4; x += 10)
      screw += `M${x} ${tubeY - 7} L${x + 5} ${tubeY + 7} `;
    const vacuum = s.feeder_kind === "vacuum";
    const body = svg`
      <defs><clipPath id=${clip}><path d=${shape}></path></clipPath></defs>
      <path d=${shape} class="hopper"></path>
      ${
        pct != null
          ? svg`<g clip-path="url(#${clip})">
              <rect x=${hx1} y=${fillTop} width=${hx2 - hx1} height=${bottom - fillTop} class="fuel"></rect>
              <rect x=${hx1} y=${fillTop} width=${hx2 - hx1} height=${bottom - fillTop} class="fuel-dots"></rect>
            </g>`
          : svg`<g clip-path="url(#${clip})"><rect x=${hx1} y=${top + 70} width=${hx2 - hx1} height=${bottom - top} class="fuel unknown"></rect></g>`
      }
      <rect x=${hx1 - 4} y=${top - 10} width=${hx2 - hx1 + 8} height="10" rx="3" class="lid"></rect>
      ${this._label(neck, top - 18, vacuum ? this._t("Zasobnik (ssawa)", "Hopper (vacuum)") : s.feeder_kind === "external_tank" ? this._t("Zasobnik zewnętrzny", "External hopper") : this._t("Zasobnik", "Hopper"), "middle", "strong")}
      ${this._pill(neck, top + 30, pct != null ? `${fmt(pct)}%${lv.hopperKg != null ? ` · ${fmt(lv.hopperKg)} kg` : ""}` : "? %", "fuel-pill")}
    `;
    const feederSvg = svg`
      ${lv.burnback ? svg`<rect x=${tubeX1 - 6} y=${tubeY - 16} width=${tubeX2 - tubeX1 + 12} height="32" rx="8" class="alarm-glow hot"></rect>` : nothing}
      <rect x=${tubeX1} y=${tubeY - 10} width=${tubeX2 - tubeX1} height="20" rx="4" class="tube"></rect>
      ${
        lv.burnback
          ? svg`<g class="burnback ${side === "left" ? "to-left" : "to-right"}" style=${`--dist:${Math.abs(tubeX2 - tubeX1) - 20}px`}>
              <path transform=${`translate(${side === "left" ? tubeX2 - 10 : tubeX1 + 10} ${tubeY + 6}) scale(0.28)`} class="flame" d="M0 0 C -26 -8, -24 -40, -6 -70 C -4 -50, 8 -48, 6 -78 C 26 -52, 28 -12, 0 0 Z"></path>
            </g>
            <text x=${side === "left" ? tubeX1 + 56 : tubeX2 - 56} y=${tubeY - 20} text-anchor="middle" class="lbl strong alarm-txt halo-text">${this._t("cofnięcie żaru!", "burn-back!")}</text>`
          : nothing
      }
      <path d=${screw} class="screw ${lv.feederOn ? "turn" : ""}"></path>
      <rect x=${motorX} y=${tubeY - 13} width="28" height="26" rx="4" class="motor ${lv.feederOn ? "on" : ""}"></rect>
      <text x=${motorX + 14} y=${tubeY + 4} text-anchor="middle" class="act-txt">M</text>
      ${this._label(
        (tubeX1 + tubeX2) / 2,
        tubeY + 44,
        this.live?.feeder_work_time_s != null && this.live?.feeder_pause_time_s != null
          ? `${this._t("podajnik", "feeder")} ${fmt(this.live.feeder_work_time_s)}/${fmt(this.live.feeder_pause_time_s)} s`
          : this._t("podajnik", "feeder"),
        "middle",
        "dim",
      )}
      ${lv.feeder != null ? this._tempPill((tubeX1 + tubeX2) / 2, tubeY + 64, lv.feeder, lv.feeder > (this._p.feeder_max_temp ?? 60) ? "err" : "") : nothing}
      ${
        vacuum
          ? svg`<path d="M${neck} ${top - 10} C ${neck} 150, ${burnerX} 130, ${burnerX} 180" class="hose"></path>`
          : nothing
      }
    `;
    return {
      svg: svg`
        ${this._el("hopper", [hx1 - 6, top - 30, hx2 - hx1 + 12, bottom - top + 32], body, this._lbl(ELEMENTS.hopper))}
        ${this._el("feeder", [Math.min(tubeX1, motorX) - 2, tubeY - 16, Math.abs(tubeX2 - tubeX1) + 32, 92], feederSvg, this._lbl(ELEMENTS.feeder))}
      `,
      w,
    };
  }

  private _drawBoiler(bx: number, lv: Live, s: Schematic): Svg {
    const x1 = bx;
    const x2 = bx + 140;
    const y1 = 180;
    const y2 = 520;
    const supC = tempColor(lv.supply, "#e53935");
    const retC = tempColor(lv.ret, "#1e88e5");
    const grad = `bg-${this.plant.id}`;
    const flame = hasFlame(s);
    const burn = lv.burning;
    const scale = 0.55 + Math.min(100, Math.max(0, lv.power)) / 220;
    const chamber = s.body !== "electric" && s.body !== "heat_pump";
    const feederLeft = s.feeder_side === "left";

    let fire: Svg = nothing;
    const fs = `animation-duration:${lv.flameSpeed}s`;
    if (flame && (burn || lv.hold) && !lv.fireOut) {
      const ember = !burn && lv.hold;
      if (s.body === "gas" || s.body === "oil") {
        fire = svg`${[0, 1, 2, 3, 4].map(
          (
            i,
          ) => svg`<path class="flame ${ember ? "ember" : ""}" style=${`animation-delay:${i * 0.07}s;${fs}`}
            transform="translate(${bx + 38 + i * 16} 482) scale(${ember ? 0.3 : scale * 0.7})"
            d="M0 0 C -8 -10, -4 -22, 0 -34 C 4 -22, 8 -10, 0 0 Z"></path>`,
        )}`;
      } else {
        const fx = isAutoFeed(s)
          ? s.body === "retort"
            ? bx + 70
            : feederLeft
              ? bx + 52
              : bx + 88
          : bx + 70;
        fire = svg`<g transform="translate(${fx} ${s.body === "retort" ? 482 : 470}) scale(${ember ? 0.35 : scale})">
          <path class="flame ${ember ? "ember" : ""}" style=${fs} d="M0 0 C -26 -8, -24 -40, -6 -70 C -4 -50, 8 -48, 6 -78 C 26 -52, 28 -12, 0 0 Z"></path>
          <path class="flame inner ${ember ? "ember" : ""}" style=${fs} d="M0 0 C -12 -6, -12 -24, -2 -40 C 0 -28, 8 -28, 6 -44 C 16 -28, 14 -8, 0 0 Z"></path>
        </g>`;
      }
    }

    let burner: Svg = nothing;
    if (s.body === "pellet") {
      const bxs = feederLeft ? bx + 18 : bx + 82;
      burner = svg`<rect x=${bxs} y="478" width="40" height="14" rx="4" class="burner"></rect>`;
    } else if (s.body === "retort") {
      burner = svg`<path d="M${bx + 50} 482 L${bx + 90} 482 L${bx + 84} 498 L${bx + 56} 498 Z" class="burner"></path>`;
    } else if (s.body === "manual" || s.body === "fireplace") {
      burner = svg`<line x1=${bx + 22} y1="486" x2=${bx + 118} y2="486" class="grate"></line>
        <g class="logs"><rect x=${bx + 40} y="472" width="60" height="10" rx="5"></rect><rect x=${bx + 50} y="462" width="44" height="10" rx="5"></rect></g>`;
    } else if (s.body === "gas" || s.body === "oil") {
      burner = svg`<rect x=${bx + 28} y="484" width="84" height="8" rx="3" class="burner"></rect>`;
    }

    const isHp = s.body === "heat_pump";
    const isEl = s.body === "electric";
    const lbl = this._p.name || this._t("Kocioł", "Boiler");

    const bodySvg = svg`
      <defs>
        <linearGradient id=${grad} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stop-color=${supC}></stop>
          <stop offset="1" stop-color=${retC}></stop>
        </linearGradient>
      </defs>
      ${lv.overheat || lv.frost ? svg`<rect x=${x1 - 6} y=${y1 - 6} width="152" height=${y2 - y1 + 12} rx="14" class="alarm-glow ${lv.overheat ? "hot" : "cold"}"></rect>` : nothing}
      <rect x=${x1} y=${y1} width="140" height=${y2 - y1} rx="10" class="boiler-shell"></rect>
      <rect x=${x1 + 6} y=${y1 + 6} width="128" height=${y2 - y1 - 12} rx="7" fill="url(#${grad})" class="jacket"></rect>
      ${
        chamber
          ? svg`
            <rect x=${x1 + 18} y="330" width="104" height="172" rx="6" class="chamber"></rect>
            ${[0, 1, 2, 3, 4, 5].map((i) => svg`<line x1=${x1 + 28 + i * 17} y1="240" x2=${x1 + 28 + i * 17} y2="318" class="hx-tube"></line>`)}
            ${burner}${fire}
            ${isSolid(s) ? svg`<rect x=${x1 + 30} y="503" width="80" height="10" rx="2" class="ashpan"></rect>` : nothing}
            ${s.body === "fireplace" ? svg`<rect x=${x1 + 18} y="330" width="104" height="172" rx="6" class="glass"></rect>` : nothing}`
          : isHp
            ? svg`<circle cx=${bx + 70} cy="380" r="46" class="hp-fan ${lv.defrost ? "frosty" : ""}"></circle>
                <g class=${burn || lv.defrost ? `spin ${lv.defrost ? "reverse" : ""}` : ""} style=${`animation-duration:${lv.compressorPct != null ? (3.2 - 2.6 * (lv.compressorPct / 100)).toFixed(2) : 2.4}s`} transform-origin=${`${bx + 70} 380`}>
                  ${[0, 72, 144, 216, 288].map((r) => svg`<path d="M${bx + 70} 380 q 10 -30 0 -42 q -14 12 0 42" class="blade" transform="rotate(${r} ${bx + 70} 380)"></path>`)}
                </g>
                ${this._label(
                  bx + 70,
                  452,
                  lv.defrost
                    ? this._t("❄ odszranianie", "❄ defrosting")
                    : `${this._t("sprężarka", "compressor")}${lv.compressorPct != null ? ` ${fmt(lv.compressorPct)}%` : ""}`,
                  "middle",
                  lv.defrost ? "cold-txt" : "dim",
                )}
                ${this._p.cop ? this._label(bx + 70, 468, `COP ${fmt(this._p.cop, 1)}`, "middle", "dim") : nothing}`
            : isEl
              ? this._drawElectricStages(bx, lv, s)
              : nothing
      }
      <rect x=${x1 + 14} y=${y1 + 14} width="70" height="30" rx="5" class="lcd"></rect>
      <text x=${x1 + 49} y=${y1 + 35} text-anchor="middle" class="lcd-txt">${fmt(lv.supply)}°C</text>
      <circle cx=${x1 + 104} cy=${y1 + 29} r="6" class="led ${burn ? "on" : lv.hold ? "hold" : ""}"></circle>
      ${
        s.safety_cooling && isSolid(s)
          ? svg`
        <path d=${`M${x2 - 30} 214 q 6 -8 12 0 q 6 8 12 0`} class="sts ${lv.overheat ? "open" : ""}"></path>
        <text x=${x2 - 18} y="234" class="tiny" text-anchor="middle">STS</text>
        ${
          lv.overheat
            ? svg`<path d=${`M${x2 + 2} 150 L${x2 + 2} 206 L${x2 - 30} 206`} class="sts-water"></path>
               <path d=${`M${x2 - 6} 222 L${x2 + 14} 222 L${x2 + 14} 300`} class="sts-water out"></path>
               ${[0, 1, 2].map((i) => svg`<circle class="drop" style=${`animation-delay:${i * 0.33}s`} cx=${x2 + 14} cy="306" r="2.5"></circle>`)}
               <text x=${x2 + 20} y="292" class="tiny alarm-txt">${this._t("zrzut", "dump")}</text>`
            : nothing
        }`
          : nothing
      }
      ${
        lv.fireOut && hasFlame(s) && chamber
          ? svg`<text x=${bx + 70} y="440" text-anchor="middle" class="lbl strong alarm-txt halo-text">${this._t("wygasł", "fire out")}</text>`
          : nothing
      }
      ${this._condensingLabel(bx, lv, s)}
      ${this._label(bx + 70, 545, lbl, "middle", "strong")}
      ${this._label(bx + 70, 562, this._bodyLabel(s), "middle", "dim")}
      ${lv.power > 0 && (burn || lv.hold) ? this._label(bx + 70, 579, `${this._t("moc", "power")} ${fmt(lv.power)}%`, "middle", "dim") : nothing}
    `;
    return this._el(
      "boiler",
      [x1 - 4, y1 - 4, 148, y2 - y1 + 8],
      bodySvg,
      this._lbl(ELEMENTS.boiler),
    );
  }

  private _drawElectricStages(bx: number, lv: Live, s: Schematic): Svg {
    const stages = Math.max(1, Math.min(6, Number(typeSetting(s, "stages") ?? 3)));
    const lit = lv.burning ? Math.max(1, Math.ceil((Math.min(100, lv.power) / 100) * stages)) : 0;
    const w = 104 / stages;
    return svg`${Array.from({ length: stages }, (_, i) => {
      const x0 = bx + 18 + i * w;
      const d =
        `M${x0 + 4} 470 ` +
        Array.from(
          { length: 5 },
          (_, k) => `L${x0 + 4 + ((k + 1) * (w - 8)) / 5} ${k % 2 ? 470 : 340}`,
        ).join(" ");
      return svg`<path d=${d} class="heater ${i < lit ? "on" : ""}"></path>`;
    })}
    ${this._label(bx + 70, 330, `${lit}/${stages} ${this._t("stopni", "stages")}`, "middle", "dim")}`;
  }

  /** Electric water heater: energy and cost today. */
  private _elecLabel(x: number, y: number): Svg {
    const l = this.live;
    if (!l || (!this._p.dhw_electric_entity && !this._p.dhw_electric_energy_sensor)) return nothing;
    return this._label(
      x,
      y,
      `${fmt(l.dhw_electric_kwh_today ?? 0, 1)} kWh · ${fmt(l.dhw_electric_cost_today ?? 0, 2)} ${this._p.currency ?? ""}`,
      "middle",
      "dim",
    );
  }

  /** Condensing gas boiler: shows whether the return is cold enough to condense. */
  private _condensingLabel(bx: number, lv: Live, s: Schematic): Svg {
    if (s.body !== "gas" || !typeSetting(s, "condensing") || lv.ret == null || !lv.burning)
      return nothing;
    const lim = Number(typeSetting(s, "condensing_return_max") ?? 55);
    const ok = lv.ret <= lim;
    return this._label(
      bx + 70,
      322,
      ok
        ? this._t("✓ kondensuje", "✓ condensing")
        : this._t(`brak kondensacji (powrót > ${lim}°)`, `not condensing (return > ${lim}°)`),
      "middle",
      ok ? "ok-txt" : "warn-txt",
    );
  }

  private _bodyLabel(s: Schematic): string {
    const m: Record<string, [string, string]> = {
      pellet: ["kocioł na pellet", "pellet boiler"],
      retort: ["kocioł retortowy / ekogroszek", "retort / pea coal"],
      manual: ["kocioł zasypowy", "manual-fed boiler"],
      gas: ["kocioł gazowy", "gas boiler"],
      oil: ["kocioł olejowy", "oil boiler"],
      electric: ["kocioł elektryczny", "electric boiler"],
      heat_pump: ["pompa ciepła", "heat pump"],
      fireplace: ["kominek z płaszczem wodnym", "water-jacket fireplace"],
    };
    const v = m[s.body];
    return this._t(v[0], v[1]);
  }

  private _drawChimney(bx: number, lv: Live, s: Schematic): Svg {
    if (!s.show_chimney) return nothing;
    const cx = bx + 35;
    const hot = lv.flue != null && lv.flue > (this._p.flue_max_temp ?? 220);
    const body = svg`
      ${lv.flueHigh ? svg`<rect x=${cx - 16} y="16" width="32" height="166" rx="6" class="alarm-glow hot"></rect>` : nothing}
      <rect x=${cx - 10} y="22" width="20" height="158" class="flue-pipe"></rect>
      <rect x=${cx - 15} y="14" width="30" height="8" rx="2" class="flue-cap"></rect>
      ${
        lv.burning
          ? svg`${[0, 1, 2].map((i) => svg`<circle class="smoke" style=${`animation-delay:${(i * lv.smokeSpeed) / 3}s;animation-duration:${lv.smokeSpeed}s`} cx=${cx} cy="8" r=${6 + i * 2}></circle>`)}`
          : nothing
      }
      ${this._label(cx - 16, 60, this._t("spaliny", "flue"), "end", "dim")}
      ${this._tempPill(cx, 100, lv.flue, hot ? "err" : "flue-pill")}
      ${
        this.live?.real_efficiency_pct != null && lv.flue != null
          ? this._label(
              cx + 16,
              124,
              `η ${fmt(this.live.real_efficiency_pct)}%${this.live.flue_loss_pct != null ? ` · ${this._t("strata", "loss")} ${fmt(this.live.flue_loss_pct)}%` : ""}`,
              "start",
              "dim",
            )
          : nothing
      }
    `;
    return this._el("flue", [cx - 18, 0, 36, 180], body, this._lbl(ELEMENTS.flue));
  }

  private _drawBlower(bx: number, lv: Live, s: Schematic): Svg {
    if (!s.show_blower || !hasFlame(s) || s.body === "fireplace") return nothing;
    const left = s.feeder_side !== "right";
    const cx = left ? bx - 2 : bx + 142;
    const cy = 405;
    const body = svg`
      <circle cx=${cx} cy=${cy} r="15" class="blower"></circle>
      <g class=${lv.blowerOn ? "spin" : ""} style=${`animation-duration:${lv.blowerSpeed}s`} transform-origin=${`${cx} ${cy}`}>
        ${[0, 90, 180, 270].map((r) => svg`<path d="M${cx} ${cy} q 6 -6 0 -12" class="blade" transform="rotate(${r} ${cx} ${cy})"></path>`)}
      </g>
      ${lv.blowerPct != null ? svg`<text x=${cx} y=${cy - 20} text-anchor="middle" class="pos-txt">${fmt(lv.blowerPct)}%</text>` : nothing}
      ${this.live?.blower_mode ? svg`<text x=${cx} y=${cy + 28} text-anchor="middle" class="tiny halo-text">${this.live.blower_mode}</text>` : nothing}
    `;
    return this._el("blower", [cx - 18, cy - 32, 36, 52], body, this._lbl(ELEMENTS.blower));
  }

  /** Expansion vessel (open above the boiler, closed hanging from the return). */
  private _drawExpansion(bx: number, zoneX: number, s: Schematic): Svg {
    if (s.expansion === "none") return nothing;
    const p = this._num(this._entity("expansion"));
    const pressure =
      p != null
        ? this._label(
            s.expansion === "open" ? bx + 140 : zoneX + 90,
            s.expansion === "open" ? 70 : 535,
            `${fmt(p, 1)} bar`,
            "start",
            "dim",
          )
        : nothing;
    if (s.expansion === "open") {
      const cx = bx + 105;
      return this._el(
        "expansion",
        [cx - 30, 30, 60, 62],
        svg`${pressure}
        <path d=${`M${cx} ${YS} L${cx} 88`} class="pipe thin"></path>
        <rect x=${cx - 26} y="46" width="52" height="42" rx="4" class="vessel-open"></rect>
        <rect x=${cx - 22} y="64" width="44" height="20" class="vessel-water"></rect>
        ${this._label(cx, 40, this._t("naczynie otwarte", "open vessel"), "middle", "dim")}
      `,
        this._lbl(ELEMENTS.expansion),
      );
    }
    const cx = zoneX + 62;
    return this._el(
      "expansion",
      [cx - 20, 495, 40, 86],
      svg`${pressure}
      <path d=${`M${cx} ${YR} L${cx} 500`} class="pipe thin"></path>
      <rect x=${cx - 15} y="500" width="30" height="58" rx="14" class="vessel"></rect>
      <path d=${`M${cx - 15} 529 L${cx + 15} 529`} class="membrane"></path>
      ${this._label(cx, 574, this._t("przeponowe", "exp. vessel"), "middle", "dim")}
    `,
      this._lbl(ELEMENTS.expansion),
    );
  }

  private _drawRadiator(x: number, y: number, w: number, h: number): Svg {
    const n = Math.max(5, Math.floor(w / 11));
    const step = w / n;
    return svg`<rect x=${x} y=${y} width=${w} height=${h} rx="4" class="emitter"></rect>
      ${Array.from({ length: n - 1 }, (_, i) => svg`<line x1=${x + step * (i + 1)} y1=${y + 4} x2=${x + step * (i + 1)} y2=${y + h - 4} class="fin"></line>`)}`;
  }

  private _drawEmitter(e: Emitter, x: number, y: number, w: number, h: number, color: string): Svg {
    switch (e) {
      case "radiators":
        return this._drawRadiator(x, y, w, h);
      case "garage":
        return svg`${this._drawRadiator(x + 18, y + 18, w - 36, h - 22)}
          <path d=${`M${x} ${y + 16} L${x + w / 2} ${y} L${x + w} ${y + 16}`} class="roof"></path>`;
      case "ufh":
      case "wall": {
        const vertical = e === "wall";
        let d = "";
        if (!vertical) {
          const rows = 5;
          const rh = (h - 12) / (rows - 1);
          d = `M${x + 6} ${y + 6}`;
          for (let i = 0; i < rows; i++) {
            const yy = y + 6 + i * rh;
            const xe = i % 2 === 0 ? x + w - 6 : x + 6;
            d += ` L${xe} ${yy}` + (i < rows - 1 ? ` L${xe} ${yy + rh}` : "");
          }
        } else {
          const cols = 7;
          const cw = (w - 12) / (cols - 1);
          d = `M${x + 6} ${y + 4}`;
          for (let i = 0; i < cols; i++) {
            const xx = x + 6 + i * cw;
            const ye = i % 2 === 0 ? y + h - 4 : y + 4;
            d += ` L${xx} ${ye}` + (i < cols - 1 ? ` L${xx + cw} ${ye}` : "");
          }
        }
        return svg`<rect x=${x} y=${y} width=${w} height=${h} rx="4" class="emitter floor ${vertical ? "wall" : ""}"></rect>
          <path d=${d} class="coil" stroke=${color}></path>`;
      }
      case "fancoil":
      case "air_heater":
        return svg`<rect x=${x} y=${y} width=${w} height=${h} rx="6" class="emitter"></rect>
          <circle cx=${x + 26} cy=${y + h / 2} r="18" class="blower"></circle>
          <path d=${`M${x + 26} ${y + h / 2 - 12} L${x + 26} ${y + h / 2 + 12} M${x + 14} ${y + h / 2} L${x + 38} ${y + h / 2}`} class="blade"></path>
          ${[0, 1, 2].map((i) => svg`<path d=${`M${x + 56} ${y + 18 + i * 16} q 10 -6 20 0 t 20 0`} class="air"></path>`)}`;
      case "pool":
        return svg`<rect x=${x} y=${y} width=${w} height=${h} rx="6" class="emitter pool"></rect>
          ${[0, 1, 2].map((i) => svg`<path d=${`M${x + 8} ${y + 20 + i * 16} q 12 -8 24 0 t 24 0 t 24 0 t 24 0`} class="wave"></path>`)}`;
      default:
        return svg`<rect x=${x} y=${y} width=${w} height=${h} rx="6" class="emitter"></rect>
          <path d=${`M${x + 10} ${y + h / 2} ` + Array.from({ length: 9 }, (_, i) => `L${x + 18 + i * ((w - 28) / 8)} ${y + h / 2 + (i % 2 ? -14 : 14)}`).join(" ")} class="coil" stroke=${color}></path>`;
    }
  }

  private _emitterName(e: Emitter): string {
    const m: Record<Emitter, [string, string]> = {
      radiators: ["grzejniki", "radiators"],
      ufh: ["ogrzewanie podłogowe", "underfloor"],
      wall: ["ogrzewanie ścienne", "wall heating"],
      fancoil: ["klimakonwektor", "fan coil"],
      air_heater: ["nagrzewnica", "air heater"],
      pool: ["basen (wymiennik)", "pool (exchanger)"],
      garage: ["garaż / warsztat", "garage"],
      other: ["inny odbiornik", "other"],
    };
    return this._t(m[e][0], m[e][1]);
  }

  /** One heating circuit column hanging between the headers. */
  private _drawCircuit(x0: number, c: SchematicCircuit, lv: Live): Svg {
    const xs = x0 + 40;
    const xr = x0 + 110;
    const flowing = this._circFlow(c, lv.systemFlow);
    const cs = this._circSpeed(c, lv.systemSpeed);
    // underfloor safety: too hot a supply stops the pump (floor protection)
    const ufhStop = lv.ufhOverheat && this._isMainUfh(c);
    const supT =
      this._num(this._circEntity(c, "supply")) ??
      (c.emitter === "ufh" ? (this.live?.ufh_supply_temp ?? null) : null);
    const retT = this._num(this._circEntity(c, "return"));
    const sysS = lv.secSupply;
    const supEff =
      supT ??
      (c.mixing === "none"
        ? sysS
        : sysS != null && lv.secReturn != null
          ? (sysS + lv.secReturn) / 2
          : sysS);
    const supC = tempColor(supEff, "#e53935");
    const hdrC = tempColor(sysS, "#e53935");
    const retC = tempColor(retT ?? lv.secReturn, "#1e88e5");
    const valvePos = this._num(this._circEntity(c, "valve"));
    const key = `circ:${c.id}`;
    const ey = 322;
    const eh = 66;
    const mixY = 212;
    const pumpY = c.pump === "return" ? 444 : 268;
    const four = c.mixing === "valve4_motor";

    const xe = x0 + 140;
    const mixed = c.mixing !== "none";
    // Mixed circuits: return leaves the emitter at the top, tees into the bypass at valve level,
    // then runs down to the return header along the column edge.
    const pipes = four
      ? svg`
        ${this._pipe(`M${xs} ${YS} L${xs} ${mixY}`, hdrC, flowing, { speed: cs })}
        ${this._pipe(`M${xs} ${mixY} L${xs} ${ey}`, supC, flowing, { speed: cs })}
        ${this._pipe(`M${xr} ${ey} L${xr} ${mixY + 16}`, retC, flowing, { speed: cs })}
        ${this._pipe(`M${xr + 14} ${mixY} L${xe} ${mixY} L${xe} ${YR}`, retC, flowing, { speed: cs })}
      `
      : mixed
        ? svg`
          ${this._pipe(`M${xs} ${YS} L${xs} ${mixY}`, hdrC, flowing, { speed: cs })}
          ${this._pipe(`M${xs} ${mixY} L${xs} ${ey}`, supC, flowing, { speed: cs })}
          ${this._pipe(`M${xr} ${ey} L${xr} ${mixY} L${xe} ${mixY} L${xe} ${YR}`, retC, flowing, { speed: cs })}
          ${this._pipe(`M${xr} ${mixY} L${xs + 12} ${mixY}`, retC, flowing, { w: 5, speed: cs })}
          <circle cx=${xr} cy=${mixY} r="5" class="tee" fill=${retC}></circle>
        `
        : svg`
          ${this._pipe(`M${xs} ${YS} L${xs} ${ey}`, supC, flowing, { speed: cs })}
          ${this._pipe(`M${xr} ${ey + eh} L${xr} ${YR}`, retC, flowing, { speed: cs })}
        `;

    let mixer: Svg = nothing;
    if (four) {
      mixer = svg`<rect x=${xs - 14} y=${mixY - 16} width=${xr - xs + 28} height="32" rx="14" class="valve4"></rect>
        <circle cx=${(xs + xr) / 2} cy=${mixY} r="10" class="rotor"></circle>
        <path d=${`M${(xs + xr) / 2 - 7} ${mixY + 7} L${(xs + xr) / 2 + 7} ${mixY - 7}`} class="rotor-line"></path>
        <text x=${(xs + xr) / 2} y=${mixY - 22} text-anchor="middle" class="tiny">4D${valvePos != null ? ` · ${fmt(valvePos)}%` : ""}</text>`;
    } else if (c.mixing !== "none") {
      mixer = this._valve3(xs, mixY, "v", "right", c.mixing, valvePos);
    }

    const emitterSvg = this._drawEmitter(c.emitter, x0 + 16, ey, 118, eh, supC);
    const rooms = c.rooms ?? [];
    const demanding = new Set(this.live?.demanding_rooms ?? []);
    const activeDevs = new Set(this.live?.active_devices ?? []);
    const hotRooms = rooms.filter((r) => demanding.has(r));
    const heating = hotRooms.length > 0 || (c.devices ?? []).some((d) => activeDevs.has(d));
    let roomsTxt = "";
    if (rooms.length) {
      const names = rooms.map((r) => {
        const t = this.rooms?.[r]?.live?.current_temp;
        return `${this._roomName(r)}${t != null ? ` ${fmt(t, 1)}°` : ""}`;
      });
      roomsTxt = names.slice(0, 2).join(", ") + (names.length > 2 ? ` +${names.length - 2}` : "");
    } else if (this._editing) {
      roomsTxt = this._t("brak pokoi – kliknij, aby przypisać", "no rooms – click to assign");
    }
    const body = svg`
      ${heating ? svg`<rect x=${x0 + 10} y=${ey - 6} width="130" height=${eh + 12} rx="10" class="emit-hot"></rect>` : nothing}
      ${
        ufhStop
          ? svg`<rect x=${x0 + 8} y=${ey - 8} width="134" height=${eh + 16} rx="10" class="alarm-glow hot"></rect>
             <text x=${x0 + 75} y="456" text-anchor="middle" class="lbl strong alarm-txt halo-text">${this._t("STOP – za gorąco dla podłogi", "STOP – too hot for the floor")}</text>`
          : nothing
      }
      ${pipes}
      ${mixer}
      ${
        c.pump === "none"
          ? nothing
          : c.pump === "return"
            ? mixed
              ? this._pump(xe, 420, "down", flowing, cs, ufhStop)
              : this._pump(xr, pumpY, "down", flowing, cs, ufhStop)
            : this._pump(xs, pumpY, "down", flowing, cs, ufhStop)
      }
      ${emitterSvg}
      ${this._tempPill(xs, 298, supT)}
      ${mixed ? this._tempPill(xe, c.pump === "return" ? 300 : 430, retT) : this._tempPill(xr, c.pump === "return" ? 412 : 430, retT)}
      <text x=${x0 + 75} y="408" text-anchor="middle" class="lbl strong halo-text">${c.name || this._emitterName(c.emitter)}</text>
      <text x=${x0 + 75} y="422" text-anchor="middle" class="lbl dim halo-text">${this._emitterName(c.emitter)}</text>
      ${
        roomsTxt
          ? svg`<text x=${x0 + 75} y="438" text-anchor="middle" class="lbl rooms halo-text ${heating ? "hot" : ""} ${rooms.length ? "" : "empty"}">
              ${heating ? "🔥 " : ""}${roomsTxt}<title>${rooms.map((r) => this._roomName(r)).join(", ")}</title></text>`
          : nothing
      }
    `;
    return this._el(
      key,
      [x0 + 4, YS + 12, 142, YR - YS - 24],
      body,
      c.name || this._emitterName(c.emitter),
    );
  }

  /** DHW column (tank/module) hanging off the supply/return lines. */
  private _drawDhw(x0: number, lv: Live, s: Schematic, primary: boolean): { svg: Svg; w: number } {
    const w = 180;
    const supT = primary ? lv.supply : lv.secSupply;
    const supC = tempColor(supT, "#e53935");
    const retC = tempColor(primary ? lv.ret : lv.secReturn, "#1e88e5");
    const flowing = lv.dhwFlow;
    const xs = x0 + 18;
    const xr = x0 + 34;
    const tx1 = x0 + 48;
    const tx2 = x0 + 128;
    const ty1 = 222;
    const ty2 = 440;
    const tank = s.dhw !== "plate_instant";
    const dual = s.dhw === "dual_coil_tank" || s.solar === "dhw";
    const coilTop = dual ? 240 : 320;
    const coilBot = dual ? 310 : 420;
    const dhwC = tempColor(lv.dhw, "#ff7043");
    const diverter = s.dhw_priority === "diverter";
    const parts: Svg[] = [];

    // primary connections
    if (s.dhw === "tank_in_tank") {
      parts.push(
        this._pipe(`M${xs} ${YS} L${xs} 250 L${tx1} 250`, supC, flowing, { speed: lv.dhwSpeed }),
      );
      parts.push(
        this._pipe(`M${tx1} 420 L${xr} 420 L${xr} ${YR}`, retC, flowing, { speed: lv.dhwSpeed }),
      );
    } else if (tank) {
      parts.push(
        this._pipe(`M${xs} ${YS} L${xs} ${coilTop} L${tx1 + 8} ${coilTop}`, supC, flowing, {
          speed: lv.dhwSpeed,
        }),
      );
      parts.push(
        this._pipe(`M${tx1 + 8} ${coilBot} L${xr} ${coilBot} L${xr} ${YR}`, retC, flowing, {
          speed: lv.dhwSpeed,
        }),
      );
    } else {
      parts.push(
        this._pipe(`M${xs} ${YS} L${xs} 290 L${x0 + 60} 290`, supC, flowing, {
          speed: lv.dhwSpeed,
        }),
      );
      parts.push(
        this._pipe(`M${x0 + 60} 370 L${xr} 370 L${xr} ${YR}`, retC, flowing, {
          speed: lv.dhwSpeed,
        }),
      );
    }
    if (diverter) {
      parts.push(
        this._el(
          "dhw_diverter",
          [xs - 22, YS - 34, 44, 52],
          this._valve3(xs, YS, "h", "down", "motor", null),
          this._lbl(ELEMENTS.dhw_diverter),
        ),
      );
    } else if (s.dhw_priority === "pump") {
      parts.push(
        this._el(
          "dhw_pump",
          [xs - 16, 236, 32, 32],
          this._pump(xs, 252, "down", flowing, lv.dhwSpeed),
          this._lbl(ELEMENTS.dhw_pump),
        ),
      );
    }

    // vessel
    let vessel: Svg;
    if (tank) {
      let coil = `M${tx1 + 8} ${coilTop}`;
      const turns = 6;
      for (let i = 0; i <= turns; i++) {
        const yy = coilTop + ((coilBot - coilTop) * i) / turns;
        coil += ` L${i % 2 ? tx1 + 8 : tx2 - 10} ${yy}`;
      }
      coil += ` L${tx1 + 8} ${coilBot}`;
      vessel = svg`
        <rect x=${tx1} y=${ty1} width=${tx2 - tx1} height=${ty2 - ty1} rx="26" class="tank"></rect>
        <rect x=${tx1 + 4} y=${ty1 + 4} width=${tx2 - tx1 - 8} height=${ty2 - ty1 - 8} rx="22" fill=${dhwC} class="tank-water"></rect>
        ${
          s.dhw === "tank_in_tank"
            ? svg`<rect x=${tx1 + 18} y=${ty1 + 22} width=${tx2 - tx1 - 36} height=${ty2 - ty1 - 60} rx="16" class="inner-tank"></rect>`
            : svg`<path d=${coil} class="coil" stroke=${supC}></path>`
        }
        <text x=${(tx1 + tx2) / 2} y=${ty1 + 36} text-anchor="middle" class="lbl strong halo-text">${this._t("CWU", "DHW")}</text>
      `;
    } else {
      vessel = svg`<rect x=${x0 + 60} y="276" width="56" height="108" rx="4" class="phx"></rect>
        ${[0, 1, 2, 3, 4].map((i) => svg`<line x1=${x0 + 66 + i * 11} y1="282" x2=${x0 + 66 + i * 11} y2="378" class="fin"></line>`)}
        <text x=${x0 + 88} y="268" text-anchor="middle" class="lbl dim halo-text">${this._t("moduł świeżej wody", "fresh-water module")}</text>`;
    }
    parts.push(
      this._el(
        "dhw_tank",
        [tx1 - 4, ty1 - 4, tx2 - tx1 + 8, ty2 - ty1 + 8],
        vessel,
        this._lbl(ELEMENTS.dhw_tank),
      ),
    );
    parts.push(this._tempPill((tx1 + tx2) / 2, ty1 + 62, lv.dhw, "dhw-pill"));

    // domestic water: hot out (top) to tap, cold in (bottom)
    const hotX = tank ? tx2 - 24 : x0 + 116;
    const hotFrom = tank ? ty1 : 296;
    parts.push(
      this._pipe(`M${hotX} ${hotFrom} L${hotX} 92 L${hotX + 18} 92`, dhwC, false, {
        w: 5,
        over: true,
      }),
    );
    parts.push(svg`<g class="tap" transform="translate(${hotX + 18} 92)">
      <rect x="0" y="-6" width="16" height="12" rx="2"></rect><rect x="4" y="-14" width="8" height="8" rx="2"></rect>
      <path d="M16 0 L22 0 L22 8"></path>
      ${flowing || lv.circFlow ? svg`<circle class="drop" cx="22" cy="14" r="2.5"></circle>` : nothing}
    </g>`);
    const coldY = tank ? ty2 - 18 : 370;
    const coldFrom = tank ? tx2 : x0 + 116;
    parts.push(
      this._pipe(
        `M${x0 + w - 4} ${coldY + 12} L${coldFrom + 12} ${coldY + 12} L${coldFrom + 12} ${coldY} L${coldFrom} ${coldY}`,
        "#4dd0e1",
        false,
        { w: 5, over: true },
      ),
    );
    parts.push(this._label(x0 + w - 6, coldY + 30, this._t("zimna", "cold"), "end", "dim"));

    if (s.dhw_circulation) {
      const cx = tank ? tx1 + 22 : x0 + 96;
      parts.push(
        this._pipe(
          `M${cx} 84 L${cx} ${tank ? ty1 + 6 : 290}`,
          tempColor(lv.dhw != null ? lv.dhw - 6 : null, "#ff8a65"),
          lv.circFlow,
          { w: 4, over: true },
        ),
      );
      parts.push(
        this._el(
          "dhw_circ",
          [cx - 15, 98, 30, 30],
          this._pump(cx, 113, "down", lv.circFlow),
          this._lbl(ELEMENTS.dhw_circ),
        ),
      );
      parts.push(this._label(cx - 18, 108, this._t("cyrkulacja", "circulation"), "end", "dim"));
    }
    if (s.dhw_heater && tank) {
      const on =
        this._on(this._entity("dhw_heater")) || (this.live?.dhw_electric_power_kw ?? 0) > 0;
      parts.push(
        this._el(
          "dhw_heater",
          [tx2 - 46, 280, 56, 24],
          svg`<path d=${`M${tx2 + 6} 292 L${tx2 - 40} 292`} class="heater ${on ? "on" : ""}"></path>
        <text x=${tx2 + 10} y="296" class="tiny">⚡</text>`,
          this._lbl(ELEMENTS.dhw_heater),
        ),
      );
    }
    if (s.solar === "dhw" && tank) parts.push(this._drawSolar(x0 + 120, tx2, 330, 420, lv));
    return { svg: svg`${parts}`, w };
  }

  /** Solar collector above, feeding a coil at (coilTop..coilBot) entering the vessel at x `entryX`. */
  private _drawSolar(px: number, entryX: number, coilTop: number, coilBot: number, lv: Live): Svg {
    const t = this._num(this._entity("solar_temp"));
    const c = tempColor(t, "#ffb300");
    const sx = px + 30;
    const rx = px + 44;
    let coil = `M${entryX - 6} ${coilTop}`;
    for (let i = 0; i <= 4; i++) {
      const yy = coilTop + ((coilBot - coilTop) * i) / 4;
      coil += ` L${i % 2 ? entryX - 6 : entryX - 50} ${yy}`;
    }
    coil += ` L${entryX - 6} ${coilBot}`;
    const panel = svg`
      <g transform="translate(${px} 18) skewX(-18)">
        <rect x="10" y="0" width="56" height="34" class="solar"></rect>
        ${[1, 2, 3].map((i) => svg`<line x1=${10 + i * 14} y1="0" x2=${10 + i * 14} y2="34" class="solar-line"></line>`)}
      </g>
      ${this._tempPill(px + 38, 64, t)}
    `;
    return svg`
      ${this._pipe(`M${sx} 52 L${sx} ${coilTop} L${entryX - 6} ${coilTop}`, c, lv.solarFlow, { w: 4, over: true })}
      ${this._pipe(`M${entryX - 6} ${coilBot} L${rx} ${coilBot} L${rx} 52`, tempColor(t != null ? t - 10 : null, "#ffa000"), lv.solarFlow, { w: 4, over: true })}
      <path d=${coil} class="coil" stroke=${c}></path>
      ${this._el("solar_temp", [px, 10, 86, 66], panel, this._lbl(ELEMENTS.solar_temp))}
      ${this._el("solar_pump", [rx - 14, 160, 28, 30], this._pump(rx, 175, "up", lv.solarFlow), this._lbl(ELEMENTS.solar_pump))}
    `;
  }

  private _drawSecondSource(
    x0: number,
    s: Schematic,
    lv: Live,
    inX: number,
    inY: number,
    outX: number,
    outY: number,
  ): Svg {
    if (s.second_source === "none") return nothing;
    const t = this._num(this._entity("second_temp"));
    const c = tempColor(t, "#ef6c00");
    const label: Record<string, [string, string]> = {
      fireplace: ["kominek z płaszczem", "water-jacket fireplace"],
      heat_pump: ["pompa ciepła", "heat pump"],
      electric: ["kocioł elektryczny", "electric boiler"],
      gas: ["kocioł gazowy", "gas boiler"],
    };
    const lb = label[s.second_source];
    const bx = x0 + 6;
    const box = svg`
      <rect x=${bx} y="16" width="62" height="56" rx="8" class="second"></rect>
      ${
        s.second_source === "fireplace" || s.second_source === "gas"
          ? svg`<path class="flame ${lv.secondFlow ? "" : "ember"}" transform="translate(${bx + 31} 62) scale(0.45)" d="M0 0 C -26 -8, -24 -40, -6 -70 C -4 -50, 8 -48, 6 -78 C 26 -52, 28 -12, 0 0 Z"></path>`
          : s.second_source === "heat_pump"
            ? svg`<circle cx=${bx + 31} cy="44" r="18" class="hp-fan"></circle>`
            : svg`<path d=${`M${bx + 14} 56 L${bx + 22} 30 L${bx + 30} 56 L${bx + 38} 30 L${bx + 46} 56`} class="heater on"></path>`
      }
      <text x=${bx + 31} y="10" text-anchor="middle" class="lbl dim halo-text">${this._t(lb[0], lb[1])}</text>
      ${this._tempPill(bx + 31, 86, t)}
    `;
    return svg`
      ${this._pipe(`M${bx + 46} 72 L${bx + 46} 104 L${inX} 104 L${inX} ${inY}`, c, lv.secondFlow, { w: 5, over: true })}
      ${this._pipe(`M${outX} ${outY} L${bx + 16} ${outY} L${bx + 16} 72`, tempColor(t != null ? t - 15 : null, "#42a5f5"), lv.secondFlow, { w: 5, over: true, dashed: true })}
      ${this._el("second_temp", [bx - 4, 0, 72, 100], box, this._t(lb[0], lb[1]))}
      ${this._el("second_pump", [bx + 2, 118, 28, 30], this._pump(bx + 16, 134, "up", lv.secondFlow), this._lbl(ELEMENTS.second_pump))}
    `;
  }

  private _drawSeparation(x0: number, lv: Live, s: Schematic): { svg: Svg; w: number } {
    const pS = tempColor(lv.sysSupply, "#e53935");
    const pR = tempColor(lv.sysReturn, "#1e88e5");
    const sS = tempColor(lv.secSupply, "#e53935");
    const sR = tempColor(lv.secReturn, "#1e88e5");
    const pf = lv.primaryFlow;
    const sf = lv.secondaryFlow;
    const top = this._num(this._entity("sep_top"));
    const bot = this._num(this._entity("sep_bottom"));

    if (s.separation === "hydraulic_separator") {
      const w = 120;
      const cx = x0 + 60;
      const g = `sep-${this.plant.id}`;
      const body = svg`
        <defs><linearGradient id=${g} x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color=${tempColor(top ?? lv.sysSupply, "#e53935")}></stop><stop offset="1" stop-color=${tempColor(bot ?? lv.sysReturn, "#1e88e5")}></stop></linearGradient></defs>
        <rect x=${cx - 20} y=${YS - 34} width="40" height=${YR - YS + 68} rx="12" class="tank"></rect>
        <rect x=${cx - 16} y=${YS - 30} width="32" height=${YR - YS + 60} rx="10" fill="url(#${g})" class="tank-water"></rect>
        <path d=${`M${cx} ${YS - 34} L${cx} ${YS - 46} M${cx - 6} ${YS - 46} L${cx + 6} ${YS - 46}`} class="stem"></path>
        <text x=${cx} y=${YS - 54} text-anchor="middle" class="lbl dim halo-text">${this._t("sprzęgło", "separator")}</text>
        ${this._tempPill(cx, YS + 40, top)}${this._tempPill(cx, YR - 40, bot)}
      `;
      return {
        w,
        svg: svg`
          ${this._pipe(`M${x0} ${YS} L${cx - 20} ${YS}`, pS, pf, { speed: lv.primarySpeed })}
          ${this._pipe(`M${cx - 20} ${YR} L${x0} ${YR}`, pR, pf, { speed: lv.primarySpeed })}
          ${this._pipe(`M${cx + 20} ${YS} L${x0 + w} ${YS}`, sS, sf, { speed: lv.systemSpeed })}
          ${this._pipe(`M${x0 + w} ${YR} L${cx + 20} ${YR}`, sR, sf, { speed: lv.systemSpeed })}
          ${this._el("sep_top", [cx - 24, YS - 60, 48, YR - YS + 100], body, this._t("Sprzęgło hydrauliczne", "Hydraulic separator"))}
          ${s.second_source !== "none" && s.second_target === "separator" ? this._drawSecondSource(x0 - 30, s, lv, cx - 6, YS - 34, cx + 6, YR + 34) : nothing}
        `,
      };
    }

    if (s.separation === "plate_hx") {
      const w = 140;
      const hx1 = x0 + 40;
      const hx2 = x0 + 100;
      const body = svg`
        <rect x=${hx1} y="240" width=${hx2 - hx1} height="140" rx="5" class="phx"></rect>
        ${[0, 1, 2, 3, 4, 5].map((i) => svg`<line x1=${hx1 + 6 + i * 10} y1="246" x2=${hx1 + 6 + i * 10} y2="374" class="fin"></line>`)}
        <text x=${(hx1 + hx2) / 2} y="232" text-anchor="middle" class="lbl dim halo-text">${this._t("wymiennik płytowy", "plate HX")}</text>
        ${this._tempPill((hx1 + hx2) / 2, 400, top)}
      `;
      return {
        w,
        svg: svg`
          ${this._pipe(`M${x0} ${YS} L${x0 + 22} ${YS} L${x0 + 22} 255 L${hx1} 255`, pS, pf, { speed: lv.primarySpeed })}
          ${this._pipe(`M${hx1} 365 L${x0 + 22} 365 L${x0 + 22} ${YR} L${x0} ${YR}`, pR, pf, { speed: lv.primarySpeed })}
          ${this._pipe(`M${hx2} 255 L${x0 + 118} 255 L${x0 + 118} ${YS} L${x0 + w} ${YS}`, sS, sf, { speed: lv.systemSpeed })}
          ${this._pipe(`M${x0 + w} ${YR} L${x0 + 118} ${YR} L${x0 + 118} 365 L${hx2} 365`, sR, sf, { speed: lv.systemSpeed })}
          ${this._el("sep_top", [hx1 - 6, 220, hx2 - hx1 + 12, 196], body, this._t("Wymiennik płytowy", "Plate heat exchanger"))}
        `,
      };
    }

    // buffer
    const extraTop = s.second_source !== "none" && s.second_target === "buffer";
    const w = extraTop ? 210 : 180;
    const off = extraTop ? 30 : 0;
    const tx1 = x0 + 45 + off;
    const tx2 = x0 + 135 + off;
    const g = `buf-${this.plant.id}`;
    const parts: Svg[] = [];
    const body = svg`
      <defs><linearGradient id=${g} x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color=${tempColor(top ?? lv.sysSupply, "#e53935")}></stop><stop offset="0.5" stop-color=${tempColor(top != null && bot != null ? (top + bot) / 2 : null, "#ab47bc")}></stop><stop offset="1" stop-color=${tempColor(bot ?? lv.sysReturn, "#1e88e5")}></stop></linearGradient></defs>
      <rect x=${tx1} y="118" width=${tx2 - tx1} height="384" rx="34" class="tank"></rect>
      <rect x=${tx1 + 5} y="123" width=${tx2 - tx1 - 10} height="374" rx="30" fill="url(#${g})" class="tank-water"></rect>
      <text x=${(tx1 + tx2) / 2} y="232" text-anchor="middle" class="lbl strong halo-text">${this._t("Bufor", "Buffer")}</text>
      <text x=${(tx1 + tx2) / 2} y="248" text-anchor="middle" class="lbl dim halo-text">${fmt(s.buffer_volume_l)} l</text>
      ${this._tempPill((tx1 + tx2) / 2, 190, top)}
      ${this._tempPill((tx1 + tx2) / 2, 430, bot)}
    `;
    parts.push(this._pipe(`M${x0} ${YS} L${tx1} ${YS}`, pS, pf, { speed: lv.primarySpeed }));
    parts.push(this._pipe(`M${tx1} ${YR} L${x0} ${YR}`, pR, pf, { speed: lv.primarySpeed }));
    parts.push(this._pipe(`M${tx2} ${YS} L${x0 + w} ${YS}`, sS, sf, { speed: lv.systemSpeed }));
    parts.push(this._pipe(`M${x0 + w} ${YR} L${tx2} ${YR}`, sR, sf, { speed: lv.systemSpeed }));
    parts.push(
      this._el("sep_top", [tx1 - 4, 114, tx2 - tx1 + 8, 392], body, this._t("Bufor", "Buffer")),
    );
    if (s.buffer_heater) {
      const on = this._on(this._entity("buffer_heater"));
      parts.push(
        this._el(
          "buffer_heater",
          [tx1 + 6, 290, tx2 - tx1 - 4, 24],
          svg`<path d=${`M${tx2 + 8} 302 L${tx1 + 24} 302`} class="heater ${on ? "on" : ""}"></path>
        <text x=${tx2 + 10} y="296" class="tiny">⚡</text>`,
          this._lbl(ELEMENTS.buffer_heater),
        ),
      );
    }
    if (s.dhw === "buffer_coil") {
      const dhwC = tempColor(lv.dhw ?? top, "#ff7043");
      let coil = `M${tx1 + 14} 330`;
      for (let i = 0; i <= 6; i++) coil += ` L${i % 2 ? tx1 + 14 : tx2 - 14} ${330 - i * 22}`;
      parts.push(
        this._el(
          "dhw_tank",
          [tx1 + 6, 190, tx2 - tx1 - 12, 150],
          svg`<path d=${coil} class="coil" stroke=${dhwC}></path>`,
          this._lbl(ELEMENTS.dhw_tank),
        ),
      );
      parts.push(
        this._pipe(`M${tx1 + 14} 330 L${tx1 + 14} 118`, "#4dd0e1", false, {
          w: 4,
          over: true,
          dashed: true,
        }),
      );
      parts.push(
        this._pipe(`M${tx2 - 14} 198 L${tx2 - 14} 92 L${tx2 + 6} 92`, dhwC, lv.dhwFlow, {
          w: 4,
          over: true,
          speed: lv.dhwSpeed,
        }),
      );
      parts.push(
        svg`<g class="tap" transform="translate(${tx2 + 6} 92)"><rect x="0" y="-6" width="16" height="12" rx="2"></rect><path d="M16 0 L22 0 L22 8"></path></g>`,
      );
      parts.push(this._label(tx1 + 10, 100, this._t("zimna", "cold"), "end", "dim"));
      parts.push(this._label(tx2 + 30, 82, this._t("CWU", "DHW"), "start", "dim"));
      parts.push(this._tempPill(tx2 + 40, 108, lv.dhw, "dhw-pill"));
    }
    if (extraTop) parts.push(this._drawSecondSource(x0, s, lv, tx1 + 30, 118, tx1, 490));
    if (s.solar === "buffer") parts.push(this._drawSolar(tx2 - 48, tx2, 420, 480, lv));
    return { w, svg: svg`${parts}` };
  }

  private _drawReturnProtection(x0: number, lv: Live, s: Schematic): { svg: Svg; w: number } {
    const w = 150;
    const cx = x0 + 75;
    const pS = tempColor(lv.supply, "#e53935");
    const pR = tempColor(lv.ret, "#1e88e5");
    const sS = tempColor(lv.sysSupply, "#e53935");
    const sR = tempColor(lv.sysReturn, "#1e88e5");
    const f = lv.primaryFlow;
    const sf = lv.systemFlow;
    const pos = this._num(this._entity("rp_valve"));

    if (s.return_protection === "valve4") {
      const vy1 = 262;
      const vy2 = 358;
      const body = svg`
        <rect x=${cx - 36} y=${vy1} width="72" height=${vy2 - vy1} rx="14" class="valve4"></rect>
        <circle cx=${cx} cy=${(vy1 + vy2) / 2} r="22" class="rotor"></circle>
        <path d=${`M${cx - 15} ${(vy1 + vy2) / 2 + 15} L${cx + 15} ${(vy1 + vy2) / 2 - 15}`} class="rotor-line"></path>
        <rect x=${cx + 40} y=${(vy1 + vy2) / 2 - 12} width="26" height="24" rx="4" class="actuator"></rect>
        <text x=${cx + 53} y=${(vy1 + vy2) / 2 + 5} text-anchor="middle" class="act-txt">M</text>
        <text x=${cx} y=${vy1 - 8} text-anchor="middle" class="lbl dim halo-text">${this._t("zawór 4D", "4-way valve")}${pos != null ? ` · ${fmt(pos)}%` : ""}</text>
      `;
      return {
        w,
        svg: svg`
          ${this._pipe(`M${x0} ${YS} L${cx - 22} ${YS} L${cx - 22} ${vy1}`, pS, f, { speed: lv.primarySpeed })}
          ${this._pipe(`M${cx + 22} ${vy1} L${cx + 22} ${YS} L${x0 + w} ${YS}`, sS, sf, { speed: lv.systemSpeed })}
          ${this._pipe(`M${x0 + w} ${YR} L${cx + 22} ${YR} L${cx + 22} ${vy2}`, sR, sf, { speed: lv.systemSpeed })}
          ${this._pipe(`M${cx - 22} ${vy2} L${cx - 22} ${YR} L${x0} ${YR}`, pR, f, { speed: lv.primarySpeed })}
          ${this._el("rp_valve", [cx - 40, vy1 - 24, 110, vy2 - vy1 + 30], body, this._lbl(ELEMENTS.rp_valve))}
          ${this._el("sys_supply", [x0 + w - 40, YS - 28, 40, 24], this._tempPill(x0 + w - 20, YS - 18, this._num(this._entity("sys_supply"))), this._lbl(ELEMENTS.sys_supply))}
        `,
      };
    }

    if (s.return_protection === "bypass_pump") {
      return {
        w,
        svg: svg`
          ${this._pipe(`M${x0} ${YS} L${x0 + w} ${YS}`, pS, f, { speed: lv.primarySpeed })}
          ${this._pipe(`M${x0 + w} ${YR} L${x0} ${YR}`, pR, f, { speed: lv.primarySpeed })}
          ${this._pipe(`M${cx} ${YS} L${cx} ${YR}`, tempColor(lv.supply != null && lv.ret != null ? (lv.supply + lv.ret) / 2 : null, "#ab47bc"), lv.rpPumpOn, { w: 5, speed: lv.primarySpeed })}
          ${this._el("rp_pump", [cx - 18, 290, 36, 40], this._pump(cx, 310, "down", lv.rpPumpOn, lv.primarySpeed), this._lbl(ELEMENTS.rp_pump))}
          <path d=${`M${cx - 8} 384 L${cx + 8} 384 L${cx} 398 Z`} class="check"></path>
          ${this._label(cx + 20, 314, this._t("pompa przewałowa", "bypass pump"), "start", "dim")}
        `,
      };
    }

    // 3-way on return with bypass from supply
    const kind = s.return_protection === "valve3_thermo" ? "thermo" : "motor";
    return {
      w,
      svg: svg`
        ${this._pipe(`M${x0} ${YS} L${x0 + w} ${YS}`, pS, f, { speed: lv.primarySpeed })}
        ${this._pipe(`M${x0 + w} ${YR} L${cx + 12} ${YR}`, sR, f, { speed: lv.primarySpeed })}
        ${this._pipe(`M${cx - 12} ${YR} L${x0} ${YR}`, pR, f, { speed: lv.primarySpeed })}
        ${this._pipe(`M${cx} ${YS} L${cx} ${YR - 12}`, pS, f, { w: 5, speed: lv.primarySpeed })}
        ${this._el("rp_valve", [cx - 26, YR - 42, 52, 70], this._valve3(cx, YR, "h", "up", kind, pos), this._lbl(ELEMENTS.rp_valve))}
        ${this._label(cx + 10, YR - 54, kind === "thermo" ? this._t("zawór termostatyczny", "thermostatic valve") : this._t("zawór 3D + siłownik", "3-way + actuator"), "middle", "dim")}
        ${this._label(cx + 8, 300, this._t("bypass", "bypass"), "start", "dim")}
      `,
    };
  }

  private _drawStraight(
    x0: number,
    w: number,
    supC: string,
    retC: string,
    sf: boolean,
    rf: boolean,
    speed = 0.9,
  ): Svg {
    return svg`
      ${this._pipe(`M${x0} ${YS} L${x0 + w} ${YS}`, supC, sf, { speed })}
      ${this._pipe(`M${x0 + w} ${YR} L${x0} ${YR}`, retC, rf, { speed })}
    `;
  }

  private _drawDiagram(s: Schematic, lv: Live): TemplateResult {
    const parts: Svg[] = [];
    const under: Svg[] = []; // header segments drawn below elements
    let x = 14;
    const pS = tempColor(lv.supply, "#e53935");
    const pR = tempColor(lv.ret, "#1e88e5");

    // hopper left
    const feeder = isAutoFeed(s) && s.feeder_side !== "none";
    let bx = x;
    let hopperLeft: { svg: Svg; w: number } | null = null;
    if (feeder && s.feeder_side === "left") {
      const tmp = this._drawHopper(
        x,
        "left",
        x + (s.feeder_kind === "external_tank" ? 175 : 150),
        lv,
        s,
      );
      hopperLeft = tmp;
      bx = x + tmp.w;
    }
    if (s.show_blower && s.feeder_side !== "right" && !hopperLeft) bx = Math.max(bx, x + 20);
    // boiler
    parts.push(this._drawChimney(bx, lv, s));
    parts.push(this._drawBoiler(bx, lv, s));
    parts.push(this._drawBlower(bx, lv, s));
    if (hopperLeft) parts.push(hopperLeft.svg);
    // supply stub + return inlet
    under.push(
      this._pipe(`M${bx + 105} 180 L${bx + 105} ${YS}`, pS, lv.primaryFlow, {
        speed: lv.primarySpeed,
      }),
    );
    parts.push(
      this._el(
        "supply",
        [bx + 112, YS - 26, 50, 24],
        this._tempPill(bx + 136, YS - 16, lv.supply, "sup-pill"),
        this._lbl(ELEMENTS.supply),
      ),
    );
    x = bx + 140;
    if (feeder && s.feeder_side === "right") {
      const tmp = this._drawHopper(x + 10, "right", bx, lv, s);
      parts.unshift(tmp.svg);
      under.push(
        this._drawStraight(
          bx + 105,
          x - bx - 105 + tmp.w + 10,
          pS,
          pR,
          lv.primaryFlow,
          lv.primaryFlow,
          lv.primarySpeed,
        ),
      );
      x += tmp.w + 10;
    } else {
      under.push(
        this._pipe(`M${bx + 105} ${YS} L${x} ${YS}`, pS, lv.primaryFlow, {
          speed: lv.primarySpeed,
        }),
      );
    }
    parts.push(
      this._el(
        "return",
        [x + 6, YR + 14, 50, 24],
        this._tempPill(x + 30, YR + 26, lv.ret, "ret-pill"),
        this._lbl(ELEMENTS.return),
      ),
    );

    // pump & vessel zone
    {
      const w = 84;
      under.push(this._drawStraight(x, w, pS, pR, lv.primaryFlow, lv.primaryFlow, lv.primarySpeed));
      if (lv.lowReturn) {
        // cold return into a solid-fuel boiler: condensation and tar
        parts.push(svg`<path d=${`M${x + w} ${YR} L${bx + 140} ${YR}`} class="alarm-line cold" stroke-width="16"></path>
          <text x=${x + w / 2} y=${s.boiler_pump === "return" ? YR - 26 : YR - 14} text-anchor="middle" class="lbl strong cold-txt halo-text">${this._t("zimny powrót!", "cold return!")}</text>
          ${[0, 1, 2].map((i) => svg`<circle class="drop cond" style=${`animation-delay:${i * 0.4}s`} cx=${bx + 40 + i * 30} cy="522" r="3"></circle>`)}`);
      }
      if (s.boiler_pump !== "none") {
        const onSup = s.boiler_pump === "supply";
        parts.push(
          this._el(
            "boiler_pump",
            [x + 16, (onSup ? YS : YR) - 18, 40, 36],
            this._pump(
              x + 34,
              onSup ? YS : YR,
              onSup ? "right" : "left",
              lv.boilerPumpOn || lv.overheat,
              lv.overheat ? 0.4 : lv.primarySpeed,
            ),
            this._lbl(ELEMENTS.boiler_pump),
          ),
        );
        parts.push(
          this._label(
            x + 34,
            onSup ? YS + 32 : YR - 24,
            this.live?.ch_pump_blocked_cold
              ? this._t(
                  `pompa CO · czeka do ${fmt(this._p.ch_pump_min_supply_temp)}°`,
                  `CH pump · waits for ${fmt(this._p.ch_pump_min_supply_temp)}°`,
                )
              : this._t("pompa CO", "CH pump"),
            "middle",
            "dim",
          ),
        );
      } else {
        if (s.circuits.length || s.dhw !== "none" || s.separation !== "none")
          parts.push(
            this._label(x + 34, YS + 28, this._t("grawitacja", "gravity"), "middle", "dim"),
          );
      }
      parts.push(this._drawExpansion(bx, x, s));
      x += w;
    }

    const dhwDrawn = s.dhw !== "none" && s.dhw !== "buffer_coil" && s.dhw !== "electric_only";
    if (dhwDrawn && s.dhw_connection === "boiler") {
      const d = this._drawDhw(x, lv, s, true);
      under.push(
        this._drawStraight(
          x,
          d.w,
          pS,
          pR,
          lv.primaryFlow || lv.dhwFlow,
          lv.primaryFlow || lv.dhwFlow,
          lv.primarySpeed,
        ),
      );
      parts.push(d.svg);
      x += d.w;
    }

    if (s.return_protection !== "none") {
      const r = this._drawReturnProtection(x, lv, s);
      parts.push(r.svg);
      x += r.w;
    }

    if (s.separation !== "none") {
      const r = this._drawSeparation(x, lv, s);
      parts.push(r.svg);
      x += r.w;
      if (s.secondary_pump && s.separation !== "buffer") {
        const w = 64;
        under.push(
          this._drawStraight(
            x,
            w,
            tempColor(lv.secSupply, "#e53935"),
            tempColor(lv.secReturn, "#1e88e5"),
            lv.secondaryFlow,
            lv.secondaryFlow,
            lv.systemSpeed,
          ),
        );
        parts.push(
          this._el(
            "sep_pump",
            [x + 12, YS - 18, 40, 36],
            this._pump(x + 32, YS, "right", lv.sepPumpOn, lv.systemSpeed),
            this._lbl(ELEMENTS.sep_pump),
          ),
        );
        x += w;
      }
    }

    if (
      s.second_source !== "none" &&
      (s.second_target === "header" ||
        (s.second_target === "separator" && s.separation !== "hydraulic_separator") ||
        (s.second_target === "buffer" && s.separation !== "buffer"))
    ) {
      const w = 110;
      under.push(
        this._drawStraight(
          x,
          w,
          tempColor(lv.secSupply, "#e53935"),
          tempColor(lv.secReturn, "#1e88e5"),
          lv.systemFlow,
          lv.systemFlow,
          lv.systemSpeed,
        ),
      );
      parts.push(this._drawSecondSource(x + 10, s, lv, x + 70, YS, x + 40, YR));
      x += w;
    }

    if (s.dhw === "electric_only") {
      const ex = x + 14;
      under.push(
        this._drawStraight(
          x,
          90,
          tempColor(lv.secSupply, "#e53935"),
          tempColor(lv.secReturn, "#1e88e5"),
          lv.systemFlow,
          lv.systemFlow,
          lv.systemSpeed,
        ),
      );
      parts.push(
        this._el(
          "dhw_tank",
          [ex, 230, 70, 200],
          svg`
        <rect x=${ex} y="236" width="60" height="180" rx="22" class="tank"></rect>
        <rect x=${ex + 4} y="240" width="52" height="172" rx="18" class="tank-water" fill=${tempColor(lv.dhw, "#ff7043")}></rect>
        <text x=${ex + 30} y="300" text-anchor="middle" class="lbl strong halo-text">${this._t("bojler el.", "el. DHW")}</text>
        ${this._tempPill(ex + 30, 330, lv.dhw)}
        ${this._elecLabel(ex + 30, 440)}
      `,
          this._lbl(ELEMENTS.dhw_tank),
        ),
      );
      const heaterOn =
        !!this._on(this._entity("dhw_heater")) || (this.live?.dhw_electric_power_kw ?? 0) > 0;
      parts.push(
        this._el(
          "dhw_heater",
          [ex + 6, 368, 48, 24],
          svg`<path d=${`M${ex + 12} 380 L${ex + 48} 380`} class="heater ${heaterOn ? "on" : ""}"></path>`,
          this._lbl(ELEMENTS.dhw_heater),
        ),
      );
      x += 90;
    }

    if (dhwDrawn && s.dhw_connection === "header") {
      const d = this._drawDhw(x, lv, s, false);
      under.push(
        this._drawStraight(
          x,
          d.w,
          tempColor(lv.secSupply, "#e53935"),
          tempColor(lv.secReturn, "#1e88e5"),
          lv.systemFlow || lv.dhwFlow,
          lv.systemFlow || lv.dhwFlow,
          lv.systemSpeed,
        ),
      );
      parts.push(d.svg);
      x += d.w;
    }

    const sS = tempColor(lv.secSupply, "#e53935");
    const sR = tempColor(lv.secReturn, "#1e88e5");
    for (const c of s.circuits) {
      under.push(this._drawStraight(x, 150, sS, sR, lv.systemFlow, lv.systemFlow, lv.systemSpeed));
      parts.push(this._drawCircuit(x, c, lv));
      x += 150;
    }
    // header end caps
    const endX = x + 4;
    under.push(this._drawStraight(x, 4, sS, sR, false, false));
    parts.push(
      svg`<circle cx=${endX} cy=${YS} r="5" class="cap"></circle><circle cx=${endX} cy=${YR} r="5" class="cap"></circle>`,
    );
    if (s.circuits.length === 0 && !this._editing) {
      parts.push(
        this._label(
          endX + 14,
          (YS + YR) / 2,
          this._t(
            "brak obiegów – dodaj je w „Edytuj schemat”",
            "no circuits – add them in “Edit schematic”",
          ),
          "start",
          "dim",
        ),
      );
    }
    const width = endX + (s.circuits.length === 0 && !this._editing ? 300 : 40);

    const bg = svg`
      <line x1="0" y1=${YS} x2=${width} y2=${YS} class="guide"></line>
      <line x1="0" y1=${YR} x2=${width} y2=${YR} class="guide"></line>
    `;
    const boilerRoomT = this._num(this._entity("boiler_room"));
    return html`<svg
      class="diagram"
      viewBox="0 0 ${width} ${H}"
      style="min-width:${Math.min(width, 900)}px"
      role="img"
      aria-label=${this._t("Schemat kotłowni", "Boiler room schematic")}
      @click=${() => this._editing && (this._selected = null)}
    >
      ${bg} ${under} ${parts}
      ${
        boilerRoomT != null
          ? this._el(
              "boiler_room",
              [width - 120, 4, 116, 26],
              svg`${this._pill(width - 62, 16, `${this._t("kotłownia", "room")} ${fmt(boilerRoomT, 1)}°`)}`,
              this._lbl(ELEMENTS.boiler_room),
            )
          : nothing
      }
    </svg>`;
  }

  // ───────────────────────────── editor UI ─────────────────────────────

  private _select<T extends string>(
    label: string,
    value: T,
    options: Array<[T, string]>,
    onChange: (v: T) => void,
  ): TemplateResult {
    return html`<label class="fld">
      <span>${label}</span>
      <select
        .value=${value}
        @change=${(e: Event) => onChange((e.target as HTMLSelectElement).value as T)}
      >
        ${options.map(([v, l]) => html`<option value=${v} ?selected=${v === value}>${l}</option>`)}
      </select>
    </label>`;
  }

  private _check(label: string, value: boolean, onChange: (v: boolean) => void): TemplateResult {
    return html`<label class="chk">
      <input
        type="checkbox"
        .checked=${value}
        @change=${(e: Event) => onChange((e.target as HTMLInputElement).checked)}
      />
      <span>${label}</span>
    </label>`;
  }

  private _picker(
    label: string,
    value: string,
    domains: string[],
    onChange: (v: string) => void,
    fallback = "",
    kind: EntityKind = "any",
  ): TemplateResult {
    return html`<div class="picker">
      <ha-entity-picker
        .hass=${this.hass}
        .includeDomains=${domains}
        .entityFilter=${entityFilter(kind)}
        .label=${label}
        .value=${value}
        allow-custom-entity
        @value-changed=${(e: CustomEvent) => onChange((e.detail?.value as string) ?? "")}
      ></ha-entity-picker>
      ${!value && fallback ? html`<div class="hint">${this._t("domyślnie z konfiguracji źródła", "default from source config")}: <code>${fallback}</code></div>` : nothing}
    </div>`;
  }

  private _numField(n: ExtraNumber): TemplateResult {
    const v = this._p[n.field];
    return html`<label class="fld"
      ><span>${this._t(n.pl, n.en)} [${n.unit}]</span>
      <input
        type="number"
        min=${n.min}
        max=${n.max}
        step=${n.step}
        .value=${v == null ? "" : String(v)}
        @change=${(e: Event) => {
          const raw = (e.target as HTMLInputElement).value;
          if (raw === "") return;
          const num = Math.min(n.max, Math.max(n.min, Number(raw)));
          if (Number.isFinite(num)) this._setPlant({ [n.field]: num } as Partial<HeatPlantConfig>);
        }}
    /></label>`;
  }

  private _renderExtras(key: string): TemplateResult | typeof nothing {
    const ex = ELEMENT_EXTRAS[key as ElementKey];
    if (!ex) return nothing;
    return html`
      ${(ex.pickers ?? []).map((pk) =>
        this._picker(
          this._t(pk.pl, pk.en),
          (this._p[pk.field] as string | undefined) ?? "",
          pk.domains,
          (v) => this._setPlant({ [pk.field]: v } as Partial<HeatPlantConfig>),
          "",
          kindOf(pk.field, pk.domains),
        ),
      )}
      ${ex.numbers?.length ? html`<div class="row2">${ex.numbers.map((n) => this._numField(n))}</div>` : nothing}
    `;
  }

  /**
   * Parts of a circuit, added one at a time: a new circuit has none, the user adds a pump, a
   * mixing valve or a sensor only where there really is one (most radiator circuits have no own
   * pump – the boiler pump drives them).
   */
  private _renderCircuitParts(c: SchematicCircuit): TemplateResult {
    const rk = (k: string) => `${c.id}:${k}`;
    const shown = (k: CircKey) => !!this._circEntity(c, k) || this._reveal.has(rk(k));
    const reveal = (k: string) => (this._reveal = new Set([...this._reveal, rk(k)]));
    const hide = (k: string) => {
      const next = new Set(this._reveal);
      next.delete(rk(k));
      this._reveal = next;
    };
    const T = (pl: string, en: string) => this._t(pl, en);
    const addChips: TemplateResult[] = [];
    if (c.pump === "none")
      addChips.push(
        html`<button class="mini add" @click=${() => this._updCircuit(c.id, { pump: "supply" })}>
          + ${T("pompa obiegu", "circuit pump")}
        </button>`,
      );
    if (c.mixing === "none")
      addChips.push(
        html`<button
          class="mini add"
          @click=${() => this._updCircuit(c.id, { mixing: "valve3_motor" })}
        >
          + ${T("zawór mieszający", "mixing valve")}
        </button>`,
      );
    if (!shown("supply"))
      addChips.push(
        html`<button class="mini add" @click=${() => reveal("supply")}>
          + ${T("czujnik zasilania", "supply sensor")}
        </button>`,
      );
    if (!shown("return"))
      addChips.push(
        html`<button class="mini add" @click=${() => reveal("return")}>
          + ${T("czujnik powrotu", "return sensor")}
        </button>`,
      );
    const removeBtn = (onClick: () => void) =>
      html`<button
        class="mini danger"
        title=${T("Usuń z obiegu", "Remove from circuit")}
        @click=${onClick}
      >
        ✕
      </button>`;
    return html`
      ${
        c.pump !== "none"
          ? html`<div class="part">
              <div class="part-head">
                <ha-icon icon="mdi:pump"></ha-icon>${T("Pompa obiegu", "Circuit pump")}
                <span class="spacer"></span>${removeBtn(() => {
                  this._setCircEntity(c, "pump", "");
                  this._updCircuit(c.id, { pump: "none" });
                })}
              </div>
              ${this._select(
                T("Położenie", "Position"),
                c.pump,
                this._pumpOptions().filter(([v]) => v !== "none"),
                (v) => this._updCircuit(c.id, { pump: v }),
              )}
              ${this._picker(this._lbl(CIRC_ELEMENTS.pump), this._circEntity(c, "pump"), CIRC_ELEMENTS.pump.domains, (v) => this._setCircEntity(c, "pump", v), "", "onoff")}
            </div>`
          : nothing
      }
      ${
        c.mixing !== "none"
          ? html`<div class="part">
              <div class="part-head">
                <ha-icon icon="mdi:valve"></ha-icon>${T("Zawór mieszający", "Mixing valve")}
                <span class="spacer"></span>${removeBtn(() => {
                  this._setCircEntity(c, "valve", "");
                  this._updCircuit(c.id, { mixing: "none" });
                })}
              </div>
              ${this._select(
                T("Rodzaj", "Type"),
                c.mixing,
                this._mixingOptions().filter(([v]) => v !== "none"),
                (v) => this._updCircuit(c.id, { mixing: v }),
              )}
              ${
                c.mixing !== "valve3_thermo" && c.mixing !== "manual"
                  ? this._picker(
                      this._lbl(CIRC_ELEMENTS.valve),
                      this._circEntity(c, "valve"),
                      CIRC_ELEMENTS.valve.domains,
                      (v) => this._setCircEntity(c, "valve", v),
                      "",
                      "percent",
                    )
                  : nothing
              }
            </div>`
          : nothing
      }
      ${(["supply", "return"] as CircKey[]).filter(shown).map(
        (k) =>
          html`<div class="part slim">
            ${this._picker(this._lbl(CIRC_ELEMENTS[k]), this._circEntity(c, k), CIRC_ELEMENTS[k].domains, (v) => this._setCircEntity(c, k, v), "", "temperature")}
            ${removeBtn(() => {
              this._setCircEntity(c, k, "");
              hide(k);
            })}
          </div>`,
      )}
      ${addChips.length ? html`<div class="add-row">${addChips}</div>` : nothing}
    `;
  }

  /** Rooms fed by a circuit and the receivers (TRVs / UFH thermostats) on it. */
  private _renderCircuitRooms(c: SchematicCircuit): TemplateResult {
    const rooms = c.rooms ?? [];
    const devices = c.devices ?? [];
    const all = this._roomIds();
    const elsewhere = (id: string) =>
      this._s.circuits
        .filter((x) => x.id !== c.id && (x.rooms ?? []).includes(id))
        .map((x) => x.name);
    const toggleRoom = (id: string, on: boolean) => {
      const nextRooms = on ? [...new Set([...rooms, id])] : rooms.filter((r) => r !== id);
      // a room brings its own receivers along (and takes them away)
      const roomDevs = this._roomDevices(id);
      const nextDevs = on
        ? [...new Set([...devices, ...roomDevs.filter((d) => this._fitsCircuit(d, c))])]
        : devices.filter((d) => !roomDevs.includes(d));
      this._updCircuit(c.id, { rooms: nextRooms, devices: nextDevs });
    };
    const toggleDev = (id: string, on: boolean) =>
      this._updCircuit(c.id, {
        devices: on ? [...new Set([...devices, id])] : devices.filter((d) => d !== id),
      });
    const candidateDevs = [...new Set([...rooms.flatMap((r) => this._roomDevices(r)), ...devices])];
    return html`<div class="rooms-box">
      <div class="sub-title">
        <ha-icon icon="mdi:home-thermometer-outline"></ha-icon>
        ${this._t("Pomieszczenia zasilane z tego obiegu", "Rooms fed by this circuit")}
      </div>
      ${
        all.length === 0
          ? html`<div class="hint">
              ${this._t("Brak pomieszczeń w RoomMind – dodaj je w zakładce Pokoje.", "No RoomMind rooms yet – add them on the Rooms tab.")}
            </div>`
          : html`<div class="room-chips">
              ${all.map((id) => {
                const on = rooms.includes(id);
                const other = elsewhere(id);
                return html`<label
                  class="room-chip ${on ? "on" : ""}"
                  title=${other.length ? `${this._t("także", "also")}: ${other.join(", ")}` : ""}
                >
                  <input
                    type="checkbox"
                    .checked=${on}
                    @change=${(e: Event) => toggleRoom(id, (e.target as HTMLInputElement).checked)}
                  />
                  ${this._roomName(id)}${other.length ? html`<small> · ${other.join(", ")}</small>` : nothing}
                </label>`;
              })}
            </div>`
      }
      ${
        candidateDevs.length
          ? html`<div class="sub-title">
                <ha-icon icon="mdi:radiator"></ha-icon>
                ${this._t("Odbiorniki na tym obiegu (głowice, termostaty)", "Receivers on this circuit (TRVs, thermostats)")}
              </div>
              <div class="room-chips">
                ${candidateDevs.map((d) => {
                  const room = this._roomOfDevice(d);
                  return html`<label class="room-chip dev ${devices.includes(d) ? "on" : ""}">
                    <input
                      type="checkbox"
                      .checked=${devices.includes(d)}
                      @change=${(e: Event) => toggleDev(d, (e.target as HTMLInputElement).checked)}
                    />
                    ${this._friendly(d)}${room ? html`<small> · ${this._roomName(room)}</small>` : nothing}
                  </label>`;
                })}
              </div>`
          : nothing
      }
      ${this._picker(
        this._t("Dodaj inny odbiornik (climate.*)", "Add another receiver (climate.*)"),
        "",
        ["climate"],
        (v) => {
          if (v) toggleDev(v, true);
        },
      )}
    </div>`;
  }

  /** Underfloor thermostats belong to underfloor/wall circuits, TRVs to the others. */
  private _fitsCircuit(entityId: string, c: SchematicCircuit): boolean {
    const lowTemp = c.emitter === "ufh" || c.emitter === "wall";
    const ufhDev = this._isUnderfloorDevice(entityId);
    const anyOtherKind = !(
      this.rooms &&
      Object.values(this.rooms).some((r) => (r.devices ?? []).some((d) => d.entity_id === entityId))
    );
    return anyOtherKind || ufhDev === lowTemp;
  }

  private _renderSelected(s: Schematic): TemplateResult | typeof nothing {
    const sel = this._selected;
    if (!sel) {
      return html`<div class="sel-box empty">
        <ha-icon icon="mdi:gesture-tap"></ha-icon>
        ${this._t("Kliknij element na rysunku (pompę, zawór, zasobnik, obieg…), aby przypisać mu encję lub zmienić jego ustawienia.", "Click an element in the drawing (pump, valve, hopper, circuit…) to bind an entity or change its settings.")}
      </div>`;
    }
    if (sel.startsWith("circ:")) {
      const cid = sel.split(":")[1];
      const idx = s.circuits.findIndex((c) => c.id === cid);
      const c = s.circuits[idx];
      if (!c) return nothing;
      return html`<div class="sel-box">
        <div class="sel-head">
          <ha-icon icon="mdi:pipe"></ha-icon>
          <strong>${c.name || this._emitterName(c.emitter)}</strong>
          <span class="spacer"></span>
          <button
            class="mini"
            ?disabled=${idx === 0}
            @click=${() => this._moveCircuit(c.id, -1)}
            title=${this._t("W lewo", "Left")}
          >
            ◀
          </button>
          <button
            class="mini"
            ?disabled=${idx === s.circuits.length - 1}
            @click=${() => this._moveCircuit(c.id, 1)}
            title=${this._t("W prawo", "Right")}
          >
            ▶
          </button>
          <button
            class="mini danger"
            @click=${() => this._removeCircuit(c.id)}
            title=${this._t("Usuń obieg", "Remove circuit")}
          >
            ✕
          </button>
        </div>
        <label class="fld"
          ><span>${this._t("Nazwa", "Name")}</span>
          <input
            type="text"
            .value=${c.name}
            @input=${(e: Event) => this._updCircuit(c.id, { name: (e.target as HTMLInputElement).value })}
          />
        </label>
        ${this._select(this._t("Odbiornik", "Emitter"), c.emitter, this._emitterOptions(), (v) => this._updCircuit(c.id, { emitter: v }))}
        ${this._renderCircuitParts(c)}
        ${
          this._isMainUfh(c, s)
            ? html`<div class="row2">
                ${this._numField({ field: "ufh_min_supply_temp", pl: "Min. zasilanie podłogówki", en: "UFH min supply", unit: "°C", min: 15, max: 45, step: 1 })}
                ${this._numField({ field: "ufh_max_supply_temp", pl: "Maks. (wyłączenie pompy)", en: "Max (pump cut-off)", unit: "°C", min: 25, max: 60, step: 1 })}
              </div>`
            : nothing
        }
        ${this._renderCircuitRooms(c)}
      </div>`;
    }
    const key = sel as ElementKey;
    const meta = ELEMENTS[key];
    if (!meta) return nothing;
    // related element pairs so one click covers both ends
    const extra: ElementKey[] =
      key === "sep_top"
        ? ["sep_bottom"]
        : key === "rp_valve"
          ? ["sys_supply", "sys_return"]
          : key === "solar_temp"
            ? ["solar_pump"]
            : key === "second_temp"
              ? ["second_pump"]
              : [];
    const removal = this._removalFor(key);
    return html`<div class="sel-box">
      <div class="sel-head">
        <ha-icon icon="mdi:link-variant"></ha-icon><strong>${this._lbl(meta)}</strong>
        <span class="spacer"></span>
        ${
          removal
            ? html`<button
                class="mini danger"
                title=${this._t("Usuń element ze schematu", "Remove from the schematic")}
                @click=${() => {
                  this._upd(removal);
                  this._selected = null;
                }}
              >
                ✕
              </button>`
            : nothing
        }
      </div>
      ${[key, ...extra].map((k) =>
        this._picker(
          this._lbl(ELEMENTS[k]),
          this._entity(k),
          ELEMENTS[k].domains,
          (v) => this._bind(k, v),
          "",
          kindOf(k, ELEMENTS[k].domains),
        ),
      )}
      ${this._renderExtras(key === "dhw_pump" || key === "dhw_diverter" ? "dhw_tank" : key)}
      ${this._elementOptions(key, s)}
    </div>`;
  }

  /** Quick options shown next to a selected element. */
  /** What to change to take an element off the drawing (undefined: it cannot be removed). */
  private _removalFor(key: ElementKey): Partial<Schematic> | undefined {
    const m: Partial<Record<ElementKey, Partial<Schematic>>> = {
      hopper: { feeder_side: "none" },
      feeder: { feeder_side: "none" },
      flue: { show_chimney: false },
      blower: { show_blower: false },
      expansion: { expansion: "none" },
      boiler_pump: { boiler_pump: "none" },
      rp_valve: { return_protection: "none" },
      rp_pump: { return_protection: "none" },
      sep_top: { separation: "none" },
      sep_bottom: { separation: "none" },
      sep_pump: { secondary_pump: false },
      dhw_tank: { dhw: "none" },
      dhw_pump: { dhw_priority: "none" },
      dhw_diverter: { dhw_priority: "none" },
      dhw_circ: { dhw_circulation: false },
      dhw_heater: { dhw_heater: false },
      buffer_heater: { buffer_heater: false },
      solar_temp: { solar: "none" },
      solar_pump: { solar: "none" },
      second_temp: { second_source: "none" },
      second_pump: { second_source: "none" },
    };
    return m[key];
  }

  /** Parts that can still be added to the drawing, one click each. */
  private _paletteItems(
    s: Schematic,
  ): Array<{ label: string; icon: string; add: Partial<Schematic>; focus: string }> {
    const t = (pl: string, en: string) => this._t(pl, en);
    const tank =
      s.dhw === "coil_tank" ||
      s.dhw === "dual_coil_tank" ||
      s.dhw === "tank_in_tank" ||
      s.dhw === "electric_only";
    const items: Array<{
      label: string;
      icon: string;
      add: Partial<Schematic>;
      focus: string;
      show: boolean;
    }> = [
      {
        show: isAutoFeed(s) && s.feeder_side === "none",
        label: t("podajnik z zasobnikiem", "feeder with hopper"),
        icon: "mdi:silo",
        add: { feeder_side: "left" },
        focus: "hopper",
      },
      {
        show: hasFlame(s) && !s.show_chimney,
        label: t("komin / spaliny", "chimney / flue"),
        icon: "mdi:factory",
        add: { show_chimney: true },
        focus: "flue",
      },
      {
        show: hasFlame(s) && s.body !== "fireplace" && !s.show_blower,
        label: t("wentylator nadmuchu", "blower"),
        icon: "mdi:fan",
        add: { show_blower: true },
        focus: "blower",
      },
      {
        show: isSolid(s) && !s.safety_cooling,
        label: t("wężownica schładzająca (STS)", "cooling coil (STS)"),
        icon: "mdi:snowflake-thermometer",
        add: { safety_cooling: true },
        focus: "boiler",
      },
      {
        show: s.expansion === "none",
        label: t("naczynie wzbiorcze", "expansion vessel"),
        icon: "mdi:gauge",
        add: { expansion: "closed" },
        focus: "expansion",
      },
      {
        show: s.boiler_pump === "none",
        label: t("pompa CO (kotłowa)", "boiler pump"),
        icon: "mdi:pump",
        add: { boiler_pump: "supply" },
        focus: "boiler_pump",
      },
      {
        show: s.return_protection === "none",
        label: t("ochrona powrotu / zawór przy kotle", "return protection / boiler valve"),
        icon: "mdi:valve",
        add: { return_protection: isSolid(s) ? "valve4" : "valve3_motor" },
        focus: "rp_valve",
      },
      {
        show: s.separation === "none",
        label: t("bufor", "buffer tank"),
        icon: "mdi:storage-tank-outline",
        add: { separation: "buffer" },
        focus: "sep_top",
      },
      {
        show: s.separation === "none",
        label: t("sprzęgło hydrauliczne", "hydraulic separator"),
        icon: "mdi:pipe",
        add: { separation: "hydraulic_separator" },
        focus: "sep_top",
      },
      {
        show: s.separation === "none",
        label: t("wymiennik płytowy", "plate heat exchanger"),
        icon: "mdi:view-parallel",
        add: { separation: "plate_hx" },
        focus: "sep_top",
      },
      {
        show: s.dhw === "none",
        label: t("bojler CWU (wężownica)", "DHW tank (coil)"),
        icon: "mdi:water-boiler",
        add: { dhw: "coil_tank", dhw_priority: "pump" },
        focus: "dhw_tank",
      },
      {
        show: s.dhw === "none",
        label: t("bojler elektryczny", "electric water heater"),
        icon: "mdi:water-boiler-alert",
        add: { dhw: "electric_only" },
        focus: "dhw_tank",
      },
      {
        show:
          s.dhw !== "none" &&
          s.dhw !== "buffer_coil" &&
          s.dhw !== "electric_only" &&
          !s.dhw_circulation,
        label: t("cyrkulacja CWU", "DHW circulation"),
        icon: "mdi:sync",
        add: { dhw_circulation: true },
        focus: "dhw_circ",
      },
      {
        show: tank && s.dhw !== "electric_only" && !s.dhw_heater,
        label: t("grzałka w bojlerze", "heater in the tank"),
        icon: "mdi:flash",
        add: { dhw_heater: true },
        focus: "dhw_heater",
      },
      {
        show: s.separation === "buffer" && !s.buffer_heater,
        label: t("grzałka w buforze", "heater in the buffer"),
        icon: "mdi:flash",
        add: { buffer_heater: true },
        focus: "buffer_heater",
      },
      {
        show: s.solar === "none",
        label: t("kolektory słoneczne", "solar collectors"),
        icon: "mdi:solar-panel",
        add: { solar: s.separation === "buffer" ? "buffer" : "dhw" },
        focus: "solar_temp",
      },
      {
        show: s.second_source === "none",
        label: t("drugie źródło ciepła", "second heat source"),
        icon: "mdi:fireplace",
        add: {
          second_source: "fireplace",
          second_target: s.separation === "buffer" ? "buffer" : "header",
        },
        focus: "second_temp",
      },
    ];
    return items.filter((i) => i.show);
  }

  private _renderPalette(s: Schematic): TemplateResult {
    const items = this._paletteItems(s);
    return html`<div class="palette">
      <div class="sub-title">
        <ha-icon icon="mdi:plus-box-multiple-outline"></ha-icon
        >${this._t("Dodaj do schematu", "Add to the schematic")}
      </div>
      <div class="add-row">
        ${items.map(
          (i) =>
            html`<button class="mini add" @click=${() => this._updFocus(i.add, i.focus, true)}>
              <ha-icon .icon=${i.icon}></ha-icon>${i.label}
            </button>`,
        )}
      </div>
      <div class="sub-title">
        <ha-icon icon="mdi:radiator"></ha-icon
        >${this._t("Dodaj obieg grzewczy", "Add a heating circuit")}
      </div>
      <div class="add-row">
        ${(
          [
            "radiators",
            "ufh",
            "wall",
            "fancoil",
            "air_heater",
            "pool",
            "garage",
            "other",
          ] as Emitter[]
        ).map(
          (e) =>
            html`<button class="mini add" @click=${() => this._addCircuit(e)}>
              + ${this._emitterName(e)}
            </button>`,
        )}
      </div>
    </div>`;
  }

  private _elementOptions(key: ElementKey, s: Schematic): TemplateResult | typeof nothing {
    switch (key) {
      case "boiler":
        return this._renderTypeSettings(s);
      case "expansion":
        return this._select(
          this._t("Rodzaj", "Type"),
          s.expansion,
          [
            ["closed", this._t("zamknięte (przeponowe)", "closed (membrane)")],
            ["open", this._t("otwarte", "open")],
          ],
          (v) => this._upd({ expansion: v }),
        );
      case "solar_temp":
      case "solar_pump":
        return this._select(
          this._t("Kolektory grzeją", "Collectors heat"),
          s.solar,
          [
            ["dhw", this._t("bojler CWU", "DHW tank")],
            ["buffer", this._t("bufor", "buffer")],
          ],
          (v) => this._upd({ solar: v }),
        );
      case "second_temp":
      case "second_pump":
        return html`<div class="row2">
          ${this._select(
            this._t("Drugie źródło", "Second source"),
            s.second_source,
            [
              ["fireplace", this._t("kominek z płaszczem", "water-jacket fireplace")],
              ["heat_pump", this._t("pompa ciepła", "heat pump")],
              ["electric", this._t("kocioł elektryczny", "electric boiler")],
              ["gas", this._t("kocioł gazowy", "gas boiler")],
            ],
            (v) => this._upd({ second_source: v }),
          )}
          ${this._select(
            this._t("Podłączone do", "Connected to"),
            s.second_target,
            [
              ["buffer", this._t("bufora", "buffer")],
              ["separator", this._t("sprzęgła", "separator")],
              ["header", this._t("rozdzielacza", "header")],
            ],
            (v) => this._upd({ second_target: v }),
          )}
        </div>`;
      case "hopper":
      case "feeder":
        return html`<div class="row2">
          ${this._select(this._t("Strona podajnika", "Feeder side"), s.feeder_side, this._feederSideOptions(), (v) => this._upd({ feeder_side: v }))}
          ${this._select(this._t("Typ podawania", "Feed type"), s.feeder_kind, this._feederKindOptions(), (v) => this._upd({ feeder_kind: v }))}
        </div>`;
      case "boiler_pump":
        return this._select(
          this._t("Położenie pompy", "Pump position"),
          s.boiler_pump,
          this._pumpOptions(),
          (v) => this._upd({ boiler_pump: v }),
        );
      case "rp_valve":
      case "rp_pump":
        return this._select(
          this._t("Ochrona powrotu", "Return protection"),
          s.return_protection,
          this._rpOptions(),
          (v) => this._upd({ return_protection: v }),
        );
      case "dhw_tank":
      case "dhw_pump":
      case "dhw_diverter":
        return html`<div class="row2">
          ${this._select(this._t("Typ CWU", "DHW type"), s.dhw, this._dhwOptions(), (v) => this._upd({ dhw: v }))}
          ${this._select(this._t("Priorytet", "Priority"), s.dhw_priority, this._dhwPrioOptions(), (v) => this._upd({ dhw_priority: v }))}
        </div>`;
      case "sep_top":
      case "sep_bottom":
      case "sep_pump":
        return this._select(
          this._t("Rozdzielenie", "Separation"),
          s.separation,
          this._sepOptions(),
          (v) => this._upd({ separation: v }),
        );
      default:
        return nothing;
    }
  }

  private _emitterOptions(): Array<[Emitter, string]> {
    return (
      ["radiators", "ufh", "wall", "fancoil", "air_heater", "pool", "garage", "other"] as Emitter[]
    ).map((e) => [e, this._emitterName(e)]);
  }
  private _mixingOptions(): Array<[Mixing, string]> {
    return [
      ["none", this._t("bez mieszania (bezpośrednio)", "none (direct)")],
      ["valve3_motor", this._t("zawór 3D z siłownikiem", "3-way + actuator")],
      ["valve4_motor", this._t("zawór 4D z siłownikiem", "4-way + actuator")],
      ["valve3_thermo", this._t("zawór termostatyczny (stała temp.)", "thermostatic (fixed temp)")],
      ["manual", this._t("zawór mieszający ręczny", "manual mixing valve")],
    ];
  }
  private _pumpOptions(): Array<[PumpPos, string]> {
    return [
      ["supply", this._t("na zasilaniu", "on supply")],
      ["return", this._t("na powrocie", "on return")],
      ["none", this._t("brak pompy", "no pump")],
    ];
  }
  private _feederSideOptions(): Array<[Schematic["feeder_side"], string]> {
    return [
      ["left", this._t("z lewej", "left")],
      ["right", this._t("z prawej", "right")],
      ["none", this._t("brak podajnika", "no feeder")],
    ];
  }
  private _feederKindOptions(): Array<[Schematic["feeder_kind"], string]> {
    return [
      ["screw", this._t("zasobnik + ślimak", "hopper + screw")],
      ["external_tank", this._t("duży zasobnik zewnętrzny", "large external hopper")],
      ["vacuum", this._t("podawanie pneumatyczne (ssawa)", "vacuum feed")],
    ];
  }
  private _rpOptions(): Array<[Schematic["return_protection"], string]> {
    return [
      ["none", this._t("brak", "none")],
      ["valve4", this._t("zawór czterodrogowy (4D)", "4-way valve")],
      [
        "valve3_thermo",
        this._t(
          "zawór termostatyczny 3D (ochrona powrotu)",
          "thermostatic 3-way (return protection)",
        ),
      ],
      ["valve3_motor", this._t("zawór 3D z siłownikiem", "3-way + actuator")],
      ["bypass_pump", this._t("pompa przewałowa (bypass)", "bypass pump")],
    ];
  }
  private _sepOptions(): Array<[Schematic["separation"], string]> {
    return [
      ["none", this._t("brak (układ bezpośredni)", "none (direct)")],
      ["hydraulic_separator", this._t("sprzęgło hydrauliczne", "hydraulic separator")],
      ["plate_hx", this._t("wymiennik płytowy (otwarty/zamknięty)", "plate heat exchanger")],
      ["buffer", this._t("bufor ciepła", "buffer tank")],
    ];
  }
  private _dhwOptions(): Array<[Schematic["dhw"], string]> {
    return [
      ["none", this._t("brak CWU", "no DHW")],
      ["coil_tank", this._t("bojler z wężownicą", "coil tank")],
      ["dual_coil_tank", this._t("bojler z dwiema wężownicami", "dual-coil tank")],
      ["tank_in_tank", this._t("zbiornik w zbiorniku", "tank-in-tank")],
      ["plate_instant", this._t("przepływowo (wymiennik płytowy)", "instant (plate HX)")],
      ["buffer_coil", this._t("wężownica w buforze", "coil in buffer")],
      ["electric_only", this._t("osobny bojler elektryczny", "separate electric tank")],
    ];
  }
  private _dhwPrioOptions(): Array<[Schematic["dhw_priority"], string]> {
    return [
      ["pump", this._t("pompa ładująca", "charging pump")],
      ["diverter", this._t("zawór przełączający 3D", "3-way diverter")],
      ["none", this._t("brak (grawitacja)", "none (gravity)")],
    ];
  }

  private _setType(key: string, v: number | boolean) {
    if (!this._draft) return;
    const ts = { ...this._draft.type_settings, [key]: v };
    this._upd({ type_settings: ts });
    // electric boiler: its power is the sum of its heater stages
    if (this._draft.body === "electric" && (key === "stages" || key === "stage_kw")) {
      const next = { ...this._draft, type_settings: ts };
      const kw =
        Number(typeSetting(next, "stages") ?? 3) * Number(typeSetting(next, "stage_kw") ?? 2);
      if (kw > 0) this._setPlant({ nominal_power_kw: +kw.toFixed(1) });
    }
  }

  /** Meters that measure what the source uses (energy, gas, oil) and the boiler room's own power. */
  private _renderMeters(s: Schematic): TemplateResult {
    const P = (field: PlantKey, pl: string, en: string, kind: EntityKind) =>
      this._picker(
        this._t(pl, en),
        (this._p[field] as string | undefined) ?? "",
        ["sensor", "input_number"],
        (v) => this._setPlant({ [field]: v } as Partial<HeatPlantConfig>),
        "",
        kind,
      );
    return html`
      ${
        s.body === "electric" || s.body === "heat_pump"
          ? P(
              "energy_sensor",
              "Licznik energii (kWh) lub moc (W) źródła",
              "Energy meter (kWh) or power (W) of the source",
              "energy",
            )
          : nothing
      }
      ${s.body === "gas" ? P("fuel_consumption_sensor", "Licznik gazu (m³, l lub kWh)", "Gas meter (m³, l or kWh)", "gas") : nothing}
      ${s.body === "oil" ? P("fuel_consumption_sensor", "Licznik oleju (l lub m³)", "Oil meter (l or m³)", "oil") : nothing}
      ${P("aux_energy_sensor", "Prąd kotłowni: pompy, sterownik (kWh lub W)", "Boiler room electricity (kWh or W)", "energy")}
    `;
  }

  private _boolPlant(field: PlantKey, pl: string, en: string): TemplateResult {
    return this._check(this._t(pl, en), !!this._p[field], (v) =>
      this._setPlant({ [field]: v } as Partial<HeatPlantConfig>),
    );
  }

  /** Settings that depend on the kind of heat source (synced with the settings dialog). */
  private _renderTypeSettings(s: Schematic): TemplateResult {
    const num = (
      field: PlantKey,
      pl: string,
      en: string,
      unit: string,
      min: number,
      max: number,
      step: number,
    ) => this._numField({ field, pl, en, unit, min, max, step });
    const plantNums: TemplateResult[] = [
      num("nominal_power_kw", "Moc nominalna", "Nominal power", "kW", 1, 500, 0.5),
    ];
    if (s.body !== "heat_pump" && s.body !== "electric")
      plantNums.push(
        num(
          "boiler_water_volume_l",
          "Pojemność wodna kotła",
          "Boiler water volume",
          "l",
          5,
          2000,
          1,
        ),
      );
    if (s.body === "pellet" || s.body === "retort" || s.body === "gas" || s.body === "oil")
      plantNums.push(
        num(
          "min_power_pct",
          s.body === "gas" ? "Modulacja – moc minimalna" : "Moc minimalna / podtrzymanie",
          s.body === "gas" ? "Modulation – minimum" : "Minimum / hold power",
          "%",
          0,
          50,
          1,
        ),
      );
    if (s.body === "pellet" || s.body === "retort") {
      plantNums.push(
        num("hopper_capacity_kg", "Pojemność zasobnika", "Hopper capacity", "kg", 5, 5000, 5),
      );
      plantNums.push(
        num("feeder_kg_per_hour", "Wydajność podajnika", "Feeder output", "kg/h", 0.5, 100, 0.5),
      );
    }
    if (s.body === "heat_pump")
      plantNums.push(num("cop", "COP (średni)", "COP (average)", "", 1, 10, 0.1));
    const typed = (TYPE_SETTINGS[s.body] ?? []) as TypeSetting[];
    const solidHold =
      s.body === "manual" || s.body === "retort" || s.body === "fireplace" || s.body === "pellet";
    return html`<div class="type-box">
      <div class="sub-title">
        <ha-icon icon="mdi:tune-variant"></ha-icon
        >${this._t("Parametry źródła", "Source parameters")}
      </div>
      <div class="row2">${plantNums}</div>
      ${
        typed.length
          ? html`<div class="row2">
                ${typed
                  .filter((t) => t.kind === "number")
                  .map(
                    (t) =>
                      html`<label class="fld"
                        ><span>${this._t(t.pl, t.en)}${t.unit ? ` [${t.unit}]` : ""}</span>
                        <input
                          type="number"
                          min=${t.min ?? 0}
                          max=${t.max ?? 999}
                          step=${t.step ?? 1}
                          .value=${String(typeSetting(s, t.key) ?? "")}
                          @change=${(e: Event) => {
                            const v = Number((e.target as HTMLInputElement).value);
                            if (Number.isFinite(v))
                              this._setType(t.key, Math.min(t.max ?? v, Math.max(t.min ?? v, v)));
                          }}
                      /></label>`,
                  )}
              </div>
              <div class="checks">
                ${typed
                  .filter((t) => t.kind === "bool")
                  .map((t) =>
                    this._check(this._t(t.pl, t.en), !!typeSetting(s, t.key), (v) =>
                      this._setType(t.key, v),
                    ),
                  )}
              </div>`
          : nothing
      }
      ${solidHold ? html`<div class="checks">${this._boolPlant("cannot_extinguish", "Nie wygaszać – podtrzymanie żaru", "Never extinguish – keep the fire")}</div>` : nothing}
      <div class="sub-title">
        <ha-icon icon="mdi:meter-electric-outline"></ha-icon
        >${this._t("Liczniki i koszty", "Meters and costs")}
      </div>
      ${this._renderMeters(s)}
      ${
        s.body === "heat_pump"
          ? html`${this._picker(this._lbl(ELEMENTS.hp_compressor), this._entity("hp_compressor"), ELEMENTS.hp_compressor.domains, (v) => this._bind("hp_compressor", v), "", "percent")}
            ${this._picker(this._lbl(ELEMENTS.hp_defrost), this._entity("hp_defrost"), ELEMENTS.hp_defrost.domains, (v) => this._bind("hp_defrost", v))}`
          : nothing
      }
    </div>`;
  }

  private _renderEditor(s: Schematic): TemplateResult {
    const autoFeed = isAutoFeed(s);
    return html`<aside class="editor">
      ${this._renderSelected(s)} ${this._renderPalette(s)}

      <details
        ?open=${this._sec("presets", false)}
        @toggle=${(e: Event) => this._onToggle("presets", e)}
      >
        <summary>${this._t("Gotowe układy", "Presets")}</summary>
        <div class="presets">
          ${SCHEMATIC_PRESETS.map(
            (p) =>
              html`<button
                class="preset ${s.preset === p.id ? "active" : ""}"
                title=${this._t(p.descPl, p.descEn)}
                @click=${() => {
                  if (!this._draft) return;
                  this._draft = applyPreset(this._draft, p);
                  void this._focus("boiler");
                }}
              >
                ${this._t(p.labelPl, p.labelEn)}
              </button>`,
          )}
        </div>
      </details>

      <details
        ?open=${this._sec("boiler", false)}
        @toggle=${(e: Event) => this._onToggle("boiler", e)}
      >
        <summary>${this._t("Kocioł", "Boiler")}</summary>
        ${this._select(
          this._t("Typ źródła", "Source type"),
          s.body,
          [
            ["pellet", this._t("kocioł na pellet", "pellet boiler")],
            ["retort", this._t("retortowy / ekogroszek", "retort / pea coal")],
            ["manual", this._t("zasypowy (drewno/węgiel)", "manual-fed (wood/coal)")],
            ["gas", this._t("gazowy", "gas")],
            ["electric", this._t("elektryczny", "electric")],
            ["heat_pump", this._t("pompa ciepła", "heat pump")],
            ["fireplace", this._t("kominek z płaszczem", "water-jacket fireplace")],
          ],
          (v) =>
            this._updFocus(
              {
                body: v,
                feeder_side:
                  v === "pellet" || v === "retort"
                    ? s.feeder_side === "none"
                      ? "left"
                      : s.feeder_side
                    : "none",
              },
              "boiler",
              v !== s.body,
            ),
        )}
        ${this._renderTypeSettings(s)}
        ${
          autoFeed
            ? html`<div class="row2">
                ${this._select(this._t("Podajnik", "Feeder"), s.feeder_side, this._feederSideOptions(), (v) => this._updFocus({ feeder_side: v }, "hopper", v !== "none" && s.feeder_side === "none"))}
                ${this._select(this._t("Typ podawania", "Feed type"), s.feeder_kind, this._feederKindOptions(), (v) => this._upd({ feeder_kind: v }))}
              </div>`
            : nothing
        }
        <div class="row2">
          ${this._select(
            this._t("Naczynie wzbiorcze", "Expansion vessel"),
            s.expansion,
            [
              ["closed", this._t("zamknięte (przeponowe)", "closed (membrane)")],
              ["open", this._t("otwarte", "open")],
            ],
            (v) => this._upd({ expansion: v }),
          )}
          ${this._select(this._t("Pompa kotłowa", "Boiler pump"), s.boiler_pump, this._pumpOptions(), (v) => this._updFocus({ boiler_pump: v }, "boiler_pump", v !== "none" && s.boiler_pump === "none"))}
        </div>
        <div class="checks">
          ${this._check(this._t("wentylator nadmuchu", "blower"), s.show_blower, (v) => this._upd({ show_blower: v }))}
          ${this._check(this._t("komin / spaliny", "chimney / flue"), s.show_chimney, (v) => this._upd({ show_chimney: v }))}
          ${this._check(this._t("wężownica schładzająca (STS)", "safety cooling coil (STS)"), s.safety_cooling, (v) => this._upd({ safety_cooling: v }))}
        </div>
      </details>

      <details
        ?open=${this._sec("hydraulics", false)}
        @toggle=${(e: Event) => this._onToggle("hydraulics", e)}
      >
        <summary>${this._t("Hydraulika", "Hydraulics")}</summary>
        ${this._select(this._t("Ochrona powrotu / mieszanie przy kotle", "Return protection / boiler mixing"), s.return_protection, this._rpOptions(), (v) => this._updFocus({ return_protection: v }, v === "bypass_pump" ? "rp_pump" : "rp_valve", v !== "none" && v !== s.return_protection))}
        ${this._select(this._t("Rozdzielenie obiegów", "Circuit separation"), s.separation, this._sepOptions(), (v) => this._updFocus({ separation: v, dhw: v !== "buffer" && s.dhw === "buffer_coil" ? "coil_tank" : s.dhw }, "sep_top", v !== "none" && v !== s.separation))}
        ${
          s.separation === "buffer"
            ? html`<div class="row2">
                <label class="fld"
                  ><span>${this._t("Pojemność bufora [l]", "Buffer volume [l]")}</span>
                  <input
                    type="number"
                    min="50"
                    max="5000"
                    step="50"
                    .value=${String(s.buffer_volume_l)}
                    @change=${(e: Event) => this._upd({ buffer_volume_l: Number((e.target as HTMLInputElement).value) || 500 })}
                  />
                </label>
                ${this._check(this._t("grzałka w buforze", "buffer heater"), s.buffer_heater, (v) => this._updFocus({ buffer_heater: v }, "buffer_heater", v))}
              </div>`
            : s.separation !== "none"
              ? this._check(
                  this._t("pompa po stronie wtórnej", "secondary-side pump"),
                  s.secondary_pump,
                  (v) => this._upd({ secondary_pump: v }),
                )
              : nothing
        }
      </details>

      <details ?open=${this._sec("dhw", false)} @toggle=${(e: Event) => this._onToggle("dhw", e)}>
        <summary>${this._t("Ciepła woda (CWU)", "Hot water (DHW)")}</summary>
        ${this._select(
          this._t("Rodzaj", "Type"),
          s.dhw,
          this._dhwOptions().filter(([v]) => v !== "buffer_coil" || s.separation === "buffer"),
          (v) => this._updFocus({ dhw: v }, "dhw_tank", v !== "none" && s.dhw === "none"),
        )}
        ${
          s.dhw !== "none" && s.dhw !== "buffer_coil" && s.dhw !== "electric_only"
            ? html`<div class="row2">
                ${this._select(
                  this._t("Podłączenie", "Connection"),
                  s.dhw_connection,
                  [
                    ["boiler", this._t("przy kotle (przed zaworem)", "at boiler (before valve)")],
                    ["header", this._t("na rozdzielaczu", "on the header")],
                  ],
                  (v) => this._upd({ dhw_connection: v }),
                )}
                ${this._select(this._t("Priorytet CWU", "DHW priority"), s.dhw_priority, this._dhwPrioOptions(), (v) => this._upd({ dhw_priority: v }))}
              </div>`
            : nothing
        }
        <div class="checks">
          ${s.dhw !== "none" && s.dhw !== "buffer_coil" && s.dhw !== "electric_only" ? this._check(this._t("cyrkulacja CWU", "DHW circulation"), s.dhw_circulation, (v) => this._updFocus({ dhw_circulation: v }, "dhw_circ", v)) : nothing}
          ${s.dhw !== "none" && s.dhw !== "plate_instant" && s.dhw !== "buffer_coil" && s.dhw !== "electric_only" ? this._check(this._t("grzałka elektryczna w bojlerze", "electric heater in tank"), s.dhw_heater, (v) => this._updFocus({ dhw_heater: v }, "dhw_heater", v)) : nothing}
        </div>
      </details>

      <details
        ?open=${this._sec("extra", false)}
        @toggle=${(e: Event) => this._onToggle("extra", e)}
      >
        <summary>${this._t("Dodatkowe źródła", "Extra sources")}</summary>
        ${this._select(
          this._t("Kolektory słoneczne", "Solar collectors"),
          s.solar,
          [
            ["none", this._t("brak", "none")],
            ["dhw", this._t("na bojler CWU", "to DHW tank")],
            ["buffer", this._t("na bufor", "to buffer")],
          ],
          (v) =>
            this._updFocus(
              { solar: v, dhw: v === "dhw" && s.dhw === "coil_tank" ? "dual_coil_tank" : s.dhw },
              "solar_temp",
              v !== "none" && s.solar === "none",
            ),
        )}
        <div class="row2">
          ${this._select(
            this._t("Drugie źródło", "Second source"),
            s.second_source,
            [
              ["none", this._t("brak", "none")],
              ["fireplace", this._t("kominek z płaszczem", "water-jacket fireplace")],
              ["heat_pump", this._t("pompa ciepła", "heat pump")],
              ["electric", this._t("kocioł elektryczny", "electric boiler")],
              ["gas", this._t("kocioł gazowy", "gas boiler")],
            ],
            (v) =>
              this._updFocus(
                { second_source: v },
                "second_temp",
                v !== "none" && s.second_source === "none",
              ),
          )}
          ${
            s.second_source !== "none"
              ? this._select(
                  this._t("Podłączone do", "Connected to"),
                  s.second_target,
                  [
                    ["buffer", this._t("bufora", "buffer")],
                    ["separator", this._t("sprzęgła", "separator")],
                    ["header", this._t("rozdzielacza", "header")],
                  ],
                  (v) => this._upd({ second_target: v }),
                )
              : nothing
          }
        </div>
      </details>

      <details
        ?open=${this._sec("circuits", false)}
        @toggle=${(e: Event) => this._onToggle("circuits", e)}
      >
        <summary>${this._t("Obiegi grzewcze", "Heating circuits")} (${s.circuits.length})</summary>
        <div class="circ-list">
          ${s.circuits.map(
            (c) =>
              html`<button
                class="circ-item ${this._selected === `circ:${c.id}` ? "active" : ""}"
                @click=${() => void this._focus(`circ:${c.id}`)}
              >
                <strong>${c.name || this._emitterName(c.emitter)}</strong>
                <span
                  >${this._emitterName(c.emitter)} ·
                  ${this._mixingOptions().find(([m]) => m === c.mixing)?.[1]}</span
                >
                <span class="circ-rooms"
                  >${
                    (c.rooms ?? []).length
                      ? (c.rooms ?? []).map((r) => this._roomName(r)).join(", ")
                      : this._t("brak przypisanych pokoi", "no rooms assigned")
                  }</span
                >
              </button>`,
          )}
        </div>
        <div class="add-row">
          ${(
            [
              "radiators",
              "ufh",
              "wall",
              "fancoil",
              "air_heater",
              "pool",
              "garage",
              "other",
            ] as Emitter[]
          ).map(
            (e) =>
              html`<button class="mini add" @click=${() => this._addCircuit(e)}>
                + ${this._emitterName(e)}
              </button>`,
          )}
        </div>
      </details>

      ${(() => {
        const w = this._configWarnings(s);
        return w.length
          ? html`<details
              ?open=${this._sec("warnings", true)}
              @toggle=${(e: Event) => this._onToggle("warnings", e)}
            >
              <summary>${this._t("Sprawdzenie układu", "System check")} (${w.length})</summary>
              ${this._renderWarnList(w)}
            </details>`
          : nothing;
      })()}
    </aside>`;
  }

  // ───────────────────────────── render ─────────────────────────────

  render() {
    if (!this.plant || !this.hass) return nothing;
    const s = this._s;
    const lv = this._computeLive(s);
    if (this.preview)
      return html`<div class="wrap">
        <div class="body">
          <div class="canvas" style="pointer-events:none">${this._drawDiagram(s, lv)}</div>
        </div>
      </div>`;
    const stateTxt = lv.hold
      ? this._t("podtrzymanie", "hold")
      : lv.burning
        ? this._t("praca", "running")
        : this._t("postój", "idle");
    const alarms = this._alarms(lv);
    const warns = [
      ...this._liveWarnings(),
      ...this._configWarnings(s).filter((w) => w.sev !== "info"),
    ];
    const crit = warns.filter((w) => w.sev === "critical").length;
    const collapsed = this._collapsed && !this._editing;
    return html`
      <div
        class="wrap ${this._editing ? "editing" : ""} ${this._big ? "big" : ""} ${collapsed ? "collapsed" : ""} ${alarms.some((a) => a.cls === "hot") ? "alarm" : ""}"
      >
        <div class="bar">
          <button
            class="icon-btn fold"
            title=${collapsed ? this._t("Rozwiń schemat", "Expand schematic") : this._t("Zwiń schemat", "Collapse schematic")}
            aria-expanded=${collapsed ? "false" : "true"}
            @click=${this._toggleCollapsed}
            ?disabled=${this._editing}
          >
            <ha-icon icon=${collapsed ? "mdi:chevron-right" : "mdi:chevron-down"}></ha-icon>
          </button>
          ${alarms.map((a) => html`<span class="chip alarm ${a.cls}" @click=${() => this._onWarn(a.key)}>⚠ ${a.text}</span>`)}
          ${
            warns.length
              ? html`<button
                  class="chip warnchip ${crit ? "critical" : ""}"
                  @click=${() => {
                    this._warnOpen = !this._warnOpen;
                    if (this._collapsed) this._toggleCollapsed();
                  }}
                >
                  <ha-icon icon="mdi:alert-outline"></ha-icon>${this._t("Ostrzeżenia", "Warnings")}:
                  ${warns.length}
                </button>`
              : nothing
          }
          <span class="chip ${lv.burning ? "on" : lv.hold ? "hold" : ""}"
            ><span class="dot"></span>${stateTxt}</span
          >
          ${lv.power > 0 && lv.burning ? html`<span class="chip">${this._t("moc", "power")} ${fmt(lv.power)}%</span>` : nothing}
          ${this.live?.current_thermal_kw ? html`<span class="chip">${fmt(this.live.current_thermal_kw, 1)} kW</span>` : nothing}
          ${lv.supply != null ? html`<span class="chip">▲ ${fmt(lv.supply, 1)}° / ▼ ${fmt(lv.ret, 1)}°</span>` : nothing}
          ${this.live?.delta_t != null ? html`<span class="chip ${this.live.low_return_warning ? "warn" : ""}">ΔT ${fmt(this.live.delta_t, 1)} K</span>` : nothing}
          ${this.live?.flow_rate_l_min ? html`<span class="chip">${fmt(this.live.flow_rate_l_min, 1)} l/min</span>` : nothing}
          ${this.live?.feeder_duty_pct != null ? html`<span class="chip">${this._t("podajnik", "feeder")} ${fmt(this.live.feeder_duty_pct)}%</span>` : nothing}
          ${(this.live?.demanding_rooms?.length ?? 0) > 0 ? html`<span class="chip on"><span class="dot"></span>${this._t("grzeje pokoi", "rooms heating")}: ${this.live!.demanding_rooms.length}</span>` : nothing}
          ${lv.dhw != null && s.dhw !== "none" ? html`<span class="chip">${this._t("CWU", "DHW")} ${fmt(lv.dhw, 1)}°</span>` : nothing}
          <span class="spacer"></span>
          ${
            this._editing
              ? html`<button class="btn" @click=${this._cancelEdit}>
                    ${this._t("Anuluj", "Cancel")}
                  </button>
                  <button class="btn primary" @click=${this._save}>
                    ${this._t("Zapisz schemat", "Save schematic")}
                  </button>`
              : html`<button
                    class="icon-btn"
                    title=${this._t("Powiększ", "Enlarge")}
                    @click=${() => (this._big = !this._big)}
                  >
                    <ha-icon
                      icon=${this._big ? "mdi:arrow-collapse" : "mdi:arrow-expand"}
                    ></ha-icon>
                  </button>
                  <button class="btn" @click=${this._startEdit}>
                    <ha-icon icon="mdi:pencil-ruler"></ha-icon
                    >${this._t("Edytuj schemat", "Edit schematic")}
                  </button>`
          }
        </div>
        ${
          !collapsed && !this._editing && this._demo
            ? html`<div class="demo-note">
                <ha-icon icon="mdi:information-outline"></ha-icon>
                <span>
                  <strong>${this._t("Podgląd działania.", "Preview mode.")}</strong>
                  ${this._t(
                    "Schemat pokazuje, jak będzie pracować kotłownia, zanim przypiszesz encje. Kliknij „Edytuj schemat”, potem kliknij każdy element (czujnik, pompę, zawór, kocioł) i wybierz jego encję z Home Assistanta. Po przypisaniu pierwszej encji schemat pokazuje prawdziwe dane.",
                    "The drawing shows how the boiler room will work before you assign entities. Click “Edit schematic”, then click each part (sensor, pump, valve, boiler) and pick its Home Assistant entity. Once the first entity is assigned, the drawing shows real data.",
                  )}
                </span>
                <button class="btn primary" @click=${this._startEdit}>
                  <ha-icon icon="mdi:pencil-ruler"></ha-icon
                  >${this._t("Edytuj schemat", "Edit schematic")}
                </button>
              </div>`
            : nothing
        }
        ${
          !collapsed && this._warnOpen && warns.length && !this._editing
            ? html`<div class="warn-panel">${this._renderWarnList(warns)}</div>`
            : nothing
        }
        ${
          collapsed
            ? nothing
            : html`<div class="body">
                <div class="canvas">${this._drawDiagram(s, lv)}</div>
                ${this._editing ? this._renderEditor(s) : nothing}
              </div>`
        }
        ${
          !this._editing && !collapsed
            ? html`<div class="legend">
                <span><i class="lg hot"></i>${this._t("zasilanie", "supply")}</span>
                <span><i class="lg cold"></i>${this._t("powrót", "return")}</span>
                <span><i class="lg dhw"></i>${this._t("woda użytkowa", "domestic water")}</span>
                <span
                  ><i class="lg flow"></i
                  >${this._t("przepływ (pompa pracuje)", "flow (pump running)")}</span
                >
                <span class="dim"
                  >${this._t("Kliknij element, aby otworzyć jego encję.", "Click an element to open its entity.")}</span
                >
              </div>`
            : nothing
        }
      </div>
    `;
  }

  static styles = [
    tokens,
    css`
      :host {
        display: block;
        --sch-bg: var(--card-background-color, #fff);
        --sch-line: var(--divider-color, #ddd);
        --sch-metal: var(--secondary-background-color, #eceff1);
        --sch-ink: var(--primary-text-color, #222);
        --sch-dim: var(--secondary-text-color, #666);
      }
      .wrap {
        border: 1px solid var(--divider-color);
        border-radius: 14px;
        overflow: hidden;
        background: var(--sch-bg);
      }
      .bar {
        display: flex;
        align-items: center;
        gap: 6px;
        flex-wrap: wrap;
        padding: 8px 10px;
        border-bottom: 1px solid var(--divider-color);
      }
      .chip {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        padding: 3px 10px;
        border-radius: 999px;
        font-size: 12px;
        background: var(--secondary-background-color);
        color: var(--primary-text-color);
        white-space: nowrap;
      }
      .chip .dot {
        width: 8px;
        height: 8px;
        border-radius: 50%;
        background: var(--disabled-text-color, #999);
      }
      .chip.on .dot {
        background: #ff7043;
        box-shadow: 0 0 6px #ff7043;
      }
      .chip.hold .dot {
        background: #ffb300;
      }
      .spacer {
        flex: 1;
      }
      .btn,
      .icon-btn,
      .mini {
        font: inherit;
        font-size: 13px;
        border: 1px solid var(--divider-color);
        background: var(--card-background-color);
        color: var(--primary-text-color);
        border-radius: 8px;
        padding: 6px 12px;
        cursor: pointer;
        display: inline-flex;
        align-items: center;
        gap: 6px;
      }
      .btn ha-icon,
      .icon-btn ha-icon {
        --mdc-icon-size: 18px;
      }
      .icon-btn {
        padding: 5px 7px;
      }
      .btn.primary {
        background: var(--primary-color);
        border-color: var(--primary-color);
        color: var(--text-primary-color, #fff);
      }
      .btn:hover,
      .icon-btn:hover,
      .mini:hover {
        border-color: var(--primary-color);
      }
      .body {
        display: flex;
        align-items: stretch;
      }
      :host([preview]) .canvas svg {
        width: 100%;
        height: auto;
        max-height: 330px;
      }
      .canvas {
        flex: 1;
        min-width: 0;
        overflow-x: auto;
        padding: 6px 4px 0;
      }
      .wrap:not(.big) .diagram {
        max-height: 520px;
      }
      .diagram {
        display: block;
        width: 100%;
        height: auto;
        font-family: var(--primary-font-family, Roboto, sans-serif);
        user-select: none;
      }
      .editor {
        width: 340px;
        flex-shrink: 0;
        border-left: 1px solid var(--divider-color);
        padding: 10px 12px;
        max-height: 720px;
        overflow-y: auto;
        box-sizing: border-box;
        display: flex;
        flex-direction: column;
        gap: 8px;
        font-size: 13px;
      }
      @media (max-width: 900px) {
        .body {
          flex-direction: column;
        }
        .editor {
          width: auto;
          border-left: none;
          border-top: 1px solid var(--divider-color);
          max-height: none;
        }
      }
      details {
        border: 1px solid var(--divider-color);
        border-radius: 10px;
        padding: 6px 10px 10px;
      }
      summary {
        cursor: pointer;
        font-weight: 500;
        padding: 4px 0;
      }
      details[open] > summary {
        margin-bottom: 6px;
      }
      .fld {
        display: flex;
        flex-direction: column;
        gap: 3px;
        margin-bottom: 6px;
        min-width: 0;
      }
      .fld span {
        font-size: 11px;
        color: var(--secondary-text-color);
      }
      select,
      input[type="text"],
      input[type="number"] {
        font: inherit;
        font-size: 13px;
        padding: 6px 8px;
        border-radius: 8px;
        border: 1px solid var(--divider-color);
        background: var(--card-background-color);
        color: var(--primary-text-color);
        min-width: 0;
        width: 100%;
        box-sizing: border-box;
      }
      .row2 {
        display: grid;
        grid-template-columns: 1fr 1fr;
        gap: 8px;
        align-items: end;
      }
      .checks {
        display: flex;
        flex-direction: column;
        gap: 4px;
      }
      .chk {
        display: flex;
        align-items: center;
        gap: 6px;
        cursor: pointer;
        margin-bottom: 4px;
      }
      .presets {
        display: flex;
        flex-direction: column;
        gap: 4px;
      }
      .preset {
        font: inherit;
        font-size: 12px;
        text-align: left;
        padding: 7px 10px;
        border-radius: 8px;
        border: 1px solid var(--divider-color);
        background: var(--card-background-color);
        color: var(--primary-text-color);
        cursor: pointer;
      }
      .preset.active,
      .circ-item.active {
        border-color: var(--primary-color);
        background: rgba(var(--rgb-primary-color, 3, 169, 244), 0.08);
      }
      .sel-box {
        border: 1px solid var(--primary-color);
        border-radius: 10px;
        padding: 8px 10px;
        display: flex;
        flex-direction: column;
        gap: 6px;
      }
      .sel-box.empty {
        border-style: dashed;
        border-color: var(--divider-color);
        color: var(--secondary-text-color);
        flex-direction: row;
        align-items: flex-start;
        gap: 8px;
        font-size: 12px;
      }
      .sel-head {
        display: flex;
        align-items: center;
        gap: 6px;
      }
      .mini {
        padding: 3px 8px;
        font-size: 12px;
      }
      .mini:disabled {
        opacity: 0.4;
        cursor: default;
      }
      .mini.danger:hover {
        border-color: var(--error-color, #db4437);
        color: var(--error-color, #db4437);
      }
      .picker .hint {
        font-size: 11px;
        color: var(--secondary-text-color);
        margin: 2px 2px 4px;
      }
      .circ-list {
        display: flex;
        flex-direction: column;
        gap: 4px;
        margin-bottom: 8px;
      }
      .circ-item {
        font: inherit;
        text-align: left;
        border: 1px solid var(--divider-color);
        border-radius: 8px;
        padding: 6px 10px;
        background: var(--card-background-color);
        color: var(--primary-text-color);
        cursor: pointer;
        display: flex;
        flex-direction: column;
      }
      .circ-item span {
        font-size: 11px;
        color: var(--secondary-text-color);
      }
      .add-row {
        display: flex;
        flex-wrap: wrap;
        gap: 4px;
      }
      .legend {
        display: flex;
        flex-wrap: wrap;
        gap: 14px;
        padding: 6px 12px 10px;
        font-size: 11px;
        color: var(--secondary-text-color);
        align-items: center;
      }
      .lg {
        display: inline-block;
        width: 18px;
        height: 5px;
        border-radius: 3px;
        margin-right: 5px;
        vertical-align: middle;
      }
      .lg.hot {
        background: #e53935;
      }
      .lg.cold {
        background: #1e88e5;
      }
      .lg.dhw {
        background: linear-gradient(90deg, #4dd0e1, #ff7043);
      }
      .lg.flow {
        background: repeating-linear-gradient(90deg, #888 0 5px, transparent 5px 10px);
      }

      /* ── SVG ── */
      .guide {
        stroke: var(--sch-line);
        stroke-width: 1;
        stroke-dasharray: 2 6;
        opacity: 0.5;
      }
      .pipe {
        fill: none;
        stroke-linecap: round;
        stroke-linejoin: round;
      }
      .pipe.thin {
        stroke: var(--sch-dim);
        stroke-width: 3;
      }
      .pipe.dashed {
        stroke-dasharray: 10 6;
      }
      .halo {
        fill: none;
        stroke: var(--sch-bg);
        stroke-linecap: butt;
      }
      .flow {
        fill: none;
        stroke: rgba(255, 255, 255, 0.85);
        stroke-dasharray: 4 14;
        stroke-linecap: round;
        animation: flow 0.9s linear infinite;
      }
      @keyframes flow {
        to {
          stroke-dashoffset: -18;
        }
      }
      .el.click {
        cursor: pointer;
      }
      .hit {
        fill: transparent;
        stroke: transparent;
        stroke-width: 2;
      }
      .el.click:hover .hit {
        stroke: var(--primary-color);
        stroke-dasharray: 4 4;
      }
      .el.sel .hit {
        stroke: var(--primary-color);
        stroke-width: 3;
        fill: rgba(var(--rgb-primary-color, 3, 169, 244), 0.06);
      }
      .lbl {
        font-size: 12px;
        fill: var(--sch-ink);
      }
      .lbl.dim {
        font-size: 11px;
        fill: var(--sch-dim);
      }
      .lbl.strong {
        font-weight: 600;
      }
      .halo-text {
        paint-order: stroke;
        stroke: var(--sch-bg);
        stroke-width: 4px;
        stroke-linejoin: round;
      }
      .tiny {
        font-size: 10px;
        fill: var(--sch-dim);
      }
      .pill rect {
        fill: var(--sch-bg);
        stroke: var(--sch-line);
        stroke-width: 1;
      }
      .pill text {
        font-size: 11.5px;
        font-weight: 600;
        fill: var(--sch-ink);
      }
      .pill.err rect {
        stroke: var(--error-color, #db4437);
        fill: rgba(219, 68, 55, 0.12);
      }
      .pill.sup-pill rect {
        stroke: #e53935;
      }
      .pill.ret-pill rect {
        stroke: #1e88e5;
      }
      .pill.dhw-pill rect {
        stroke: #ff7043;
      }
      .pill.fuel-pill rect {
        stroke: #8d6e63;
      }
      .boiler-shell {
        fill: var(--sch-metal);
        stroke: var(--sch-dim);
        stroke-width: 2;
      }
      .jacket {
        opacity: 0.35;
      }
      .chamber {
        fill: #263238;
        stroke: #111;
        stroke-width: 1.5;
      }
      .glass {
        fill: rgba(144, 202, 249, 0.12);
        stroke: #90a4ae;
        stroke-width: 3;
      }
      .hx-tube {
        stroke: rgba(0, 0, 0, 0.25);
        stroke-width: 6;
        stroke-linecap: round;
      }
      .burner {
        fill: #607d8b;
        stroke: #37474f;
      }
      .grate {
        stroke: #90a4ae;
        stroke-width: 4;
        stroke-dasharray: 6 4;
      }
      .logs rect {
        fill: #6d4c41;
      }
      .ashpan {
        fill: #9e9e9e;
        stroke: #616161;
      }
      .lcd {
        fill: #1b5e20;
        stroke: #0d3311;
      }
      .lcd-txt {
        fill: #b9f6ca;
        font-size: 14px;
        font-family: monospace;
        font-weight: 700;
      }
      .led {
        fill: #9e9e9e;
      }
      .led.on {
        fill: #ff7043;
        filter: drop-shadow(0 0 4px #ff7043);
      }
      .led.hold {
        fill: #ffb300;
      }
      .sts {
        fill: none;
        stroke: #29b6f6;
        stroke-width: 2.5;
      }
      .flame {
        fill: #ff7043;
        transform-box: fill-box;
        transform-origin: 50% 100%;
        animation: flicker 0.35s ease-in-out infinite alternate;
      }
      .flame.inner {
        fill: #ffd54f;
        animation-duration: 0.25s;
      }
      .flame.ember {
        fill: #bf360c;
        animation-duration: 1.4s;
      }
      @keyframes flicker {
        from {
          transform: scale(1, 1) skewX(0deg);
        }
        to {
          transform: scale(0.92, 1.08) skewX(3deg);
        }
      }
      .flue-pipe {
        fill: #78909c;
        stroke: #455a64;
      }
      .flue-cap {
        fill: #546e7a;
      }
      .smoke {
        fill: rgba(158, 158, 158, 0.45);
        animation: smoke 3s ease-out infinite;
        transform-box: fill-box;
        transform-origin: center;
      }
      @keyframes smoke {
        from {
          opacity: 0.7;
          transform: translate(0, 0) scale(0.6);
        }
        to {
          opacity: 0;
          transform: translate(14px, -10px) scale(1.6);
        }
      }
      .hopper {
        fill: var(--sch-metal);
        stroke: var(--sch-dim);
        stroke-width: 2;
      }
      .lid {
        fill: var(--sch-dim);
      }
      .fuel {
        fill: #c8a165;
      }
      .fuel.unknown {
        fill: #c8a165;
        opacity: 0.25;
      }
      .fuel-dots {
        fill: url(#none);
        fill: transparent;
        stroke: rgba(110, 76, 40, 0.35);
        stroke-width: 1;
        stroke-dasharray: 2 5;
      }
      .tube {
        fill: #b0bec5;
        stroke: #607d8b;
      }
      .screw {
        fill: none;
        stroke: #455a64;
        stroke-width: 2;
      }
      .screw.turn {
        stroke-dasharray: 6 4;
        animation: flow 0.5s linear infinite;
      }
      .motor {
        fill: #90a4ae;
        stroke: #455a64;
      }
      .motor.on {
        fill: #66bb6a;
      }
      .hose {
        fill: none;
        stroke: #90a4ae;
        stroke-width: 6;
        stroke-dasharray: 8 4;
      }
      .blower,
      .hp-fan {
        fill: var(--sch-metal);
        stroke: var(--sch-dim);
        stroke-width: 2;
      }
      .blade {
        fill: none;
        stroke: var(--sch-dim);
        stroke-width: 2.5;
        stroke-linecap: round;
      }
      .spin {
        animation: spin 1.2s linear infinite;
      }
      .spin.fast {
        animation-duration: 0.5s;
      }
      .spin.slow {
        animation-duration: 3s;
      }
      .pump .spin {
        transform-box: fill-box;
        transform-origin: center;
      }
      @keyframes spin {
        to {
          transform: rotate(360deg);
        }
      }
      .pump-body {
        fill: var(--sch-bg);
        stroke: var(--sch-dim);
        stroke-width: 2.5;
      }
      .pump.on .pump-body {
        stroke: #43a047;
        fill: #e8f5e9;
      }
      .impeller {
        stroke: var(--sch-dim);
        stroke-width: 1.5;
        opacity: 0.5;
      }
      .pump-tri {
        fill: none;
        stroke: var(--sch-ink);
        stroke-width: 2;
        stroke-linejoin: round;
      }
      .pump.on .pump-tri {
        stroke: #2e7d32;
      }
      .valve {
        fill: var(--sch-bg);
        stroke: var(--sch-ink);
        stroke-width: 1.8;
        stroke-linejoin: round;
      }
      .stem {
        stroke: var(--sch-ink);
        stroke-width: 1.8;
      }
      .actuator {
        fill: #ffe082;
        stroke: #8d6e00;
      }
      .act-txt {
        font-size: 10px;
        font-weight: 700;
        fill: #333;
      }
      .bulb {
        fill: #ef5350;
        stroke: #b71c1c;
      }
      .pos-txt {
        font-size: 10.5px;
        font-weight: 600;
        fill: var(--sch-ink);
      }
      .valve4 {
        fill: var(--sch-metal);
        stroke: var(--sch-ink);
        stroke-width: 2;
      }
      .rotor {
        fill: var(--sch-bg);
        stroke: var(--sch-ink);
        stroke-width: 2;
      }
      .rotor-line {
        stroke: var(--sch-ink);
        stroke-width: 3;
        stroke-linecap: round;
      }
      .check {
        fill: var(--sch-ink);
      }
      .vessel {
        fill: #ef5350;
        stroke: #b71c1c;
      }
      .membrane {
        stroke: #fff;
        stroke-width: 2;
      }
      .vessel-open {
        fill: var(--sch-metal);
        stroke: var(--sch-dim);
        stroke-width: 2;
      }
      .vessel-water {
        fill: #64b5f6;
        opacity: 0.6;
      }
      .tank {
        fill: var(--sch-metal);
        stroke: var(--sch-dim);
        stroke-width: 2;
      }
      .tank-water {
        opacity: 0.28;
      }
      .inner-tank {
        fill: rgba(255, 112, 67, 0.25);
        stroke: #ff7043;
        stroke-width: 2;
      }
      .coil {
        fill: none;
        stroke-width: 3.5;
        stroke-linejoin: round;
      }
      .phx {
        fill: var(--sch-metal);
        stroke: var(--sch-ink);
        stroke-width: 2;
      }
      .fin {
        stroke: var(--sch-dim);
        stroke-width: 1.5;
      }
      .emitter {
        fill: var(--sch-metal);
        stroke: var(--sch-dim);
        stroke-width: 2;
      }
      .emitter.floor {
        fill: rgba(141, 110, 99, 0.12);
      }
      .emitter.pool {
        fill: rgba(79, 195, 247, 0.25);
      }
      .wave,
      .air {
        fill: none;
        stroke: #4fc3f7;
        stroke-width: 2;
      }
      .air {
        stroke: #ff8a65;
      }
      .roof {
        fill: none;
        stroke: var(--sch-dim);
        stroke-width: 3;
        stroke-linejoin: round;
      }
      .heater {
        fill: none;
        stroke: #9e9e9e;
        stroke-width: 3.5;
        stroke-linecap: round;
        stroke-linejoin: round;
      }
      .heater.on {
        stroke: #ff7043;
        filter: drop-shadow(0 0 3px #ff7043);
      }
      .tap rect,
      .tap path {
        fill: #90a4ae;
        stroke: #546e7a;
        stroke-width: 1.5;
      }
      .tap path {
        fill: none;
      }
      .drop {
        fill: #4fc3f7;
        animation: drip 1s ease-in infinite;
      }
      @keyframes drip {
        from {
          transform: translateY(0);
          opacity: 1;
        }
        to {
          transform: translateY(10px);
          opacity: 0;
        }
      }
      .solar {
        fill: #1a237e;
        stroke: #0d1442;
      }
      .solar-line {
        stroke: #5c6bc0;
      }
      .second {
        fill: var(--sch-metal);
        stroke: var(--sch-dim);
        stroke-width: 2;
      }
      .cap {
        fill: var(--sch-dim);
      }
      .wrap.collapsed .bar {
        border-bottom: none;
      }
      .wrap.alarm {
        border-color: var(--error-color, #db4437);
        box-shadow: 0 0 0 1px var(--error-color, #db4437);
      }
      .icon-btn.fold {
        border: none;
        padding: 3px;
      }
      .chip.alarm {
        cursor: pointer;
        font-weight: 600;
        animation: pulse-bg 1.2s ease-in-out infinite;
      }
      .chip.alarm.hot {
        background: rgba(229, 57, 53, 0.18);
        color: var(--error-color, #db4437);
      }
      .chip.alarm.cold {
        background: rgba(30, 136, 229, 0.18);
        color: #1e88e5;
        animation-duration: 2s;
      }
      .chip.alarm.info {
        background: rgba(3, 169, 244, 0.12);
        animation: none;
      }
      @keyframes pulse-bg {
        50% {
          opacity: 0.55;
        }
      }
      .warnchip {
        border: none;
        cursor: pointer;
        font: inherit;
        font-size: 12px;
        background: rgba(255, 152, 0, 0.18);
      }
      .warnchip ha-icon {
        --mdc-icon-size: 14px;
      }
      .warnchip.critical {
        background: rgba(229, 57, 53, 0.18);
        color: var(--error-color, #db4437);
      }
      .demo-note {
        display: flex;
        align-items: center;
        gap: 10px;
        margin: 8px 12px 0;
        padding: 10px 12px;
        border-radius: 10px;
        font-size: 13px;
        line-height: 1.4;
        border: 1px solid color-mix(in srgb, var(--primary-color) 50%, transparent);
        background: color-mix(in srgb, var(--primary-color) 10%, transparent);
      }
      .demo-note ha-icon {
        color: var(--primary-color);
        flex: none;
      }
      .demo-note span {
        flex: 1;
      }
      .demo-note .btn {
        flex: none;
      }
      .warn-panel {
        padding: 6px 12px;
        border-bottom: 1px solid var(--divider-color);
      }
      .warn-list {
        list-style: none;
        margin: 0;
        padding: 0;
        display: flex;
        flex-direction: column;
        gap: 4px;
      }
      .warn {
        display: flex;
        gap: 8px;
        align-items: flex-start;
        font-size: 12px;
        padding: 5px 8px;
        border-radius: 8px;
        background: var(--secondary-background-color);
      }
      .warn ha-icon {
        --mdc-icon-size: 16px;
        flex-shrink: 0;
      }
      .warn.critical {
        background: rgba(229, 57, 53, 0.14);
        color: var(--error-color, #db4437);
      }
      .warn.warning {
        background: rgba(255, 152, 0, 0.14);
      }
      .warn.link {
        cursor: pointer;
      }
      .warn.link:hover {
        outline: 1px solid var(--primary-color);
      }
      .part {
        border: 1px solid var(--divider-color);
        border-radius: 10px;
        padding: 6px 8px;
        display: flex;
        flex-direction: column;
        gap: 4px;
      }
      .part.slim {
        flex-direction: row;
        align-items: flex-start;
        gap: 6px;
        padding: 4px 6px;
      }
      .part.slim .picker {
        flex: 1;
      }
      .part-head {
        display: flex;
        align-items: center;
        gap: 6px;
        font-weight: 500;
        font-size: 12px;
      }
      .part-head ha-icon {
        --mdc-icon-size: 16px;
        color: var(--secondary-text-color);
      }
      .palette {
        border: 1px dashed var(--primary-color);
        border-radius: 10px;
        padding: 8px 10px;
        display: flex;
        flex-direction: column;
        gap: 6px;
      }
      .mini.add ha-icon {
        --mdc-icon-size: 14px;
      }
      .type-box {
        border-top: 1px dashed var(--divider-color);
        margin-top: 6px;
        padding-top: 6px;
        display: flex;
        flex-direction: column;
        gap: 4px;
      }
      .el.flash .hit {
        stroke: var(--primary-color);
        stroke-width: 3;
        fill: rgba(var(--rgb-primary-color, 3, 169, 244), 0.12);
        animation: flash 0.6s ease-in-out 4;
      }
      @keyframes flash {
        50% {
          fill: rgba(var(--rgb-primary-color, 3, 169, 244), 0.32);
        }
      }
      .alarm-glow {
        fill: none;
        stroke-width: 6;
        animation: pulse 1s ease-in-out infinite;
      }
      .alarm-glow.hot {
        stroke: #e53935;
        filter: drop-shadow(0 0 8px #e53935);
      }
      .alarm-glow.cold {
        stroke: #42a5f5;
        filter: drop-shadow(0 0 8px #42a5f5);
        animation-duration: 1.8s;
      }
      .alarm-line {
        fill: none;
        stroke-linecap: round;
        animation: pulse 1s ease-in-out infinite;
      }
      .alarm-line.hot {
        stroke: rgba(229, 57, 53, 0.45);
      }
      .alarm-line.cold {
        stroke: rgba(66, 165, 245, 0.5);
        animation-duration: 1.8s;
      }
      @keyframes pulse {
        50% {
          opacity: 0.2;
        }
      }
      .alarm-txt {
        fill: #e53935 !important;
      }
      .cold-txt {
        fill: #1e88e5 !important;
      }
      .ok-txt {
        fill: #43a047 !important;
        font-weight: 600;
      }
      .warn-txt {
        fill: #ef6c00 !important;
      }
      .sts.open {
        stroke: #29b6f6;
        stroke-width: 4;
        animation: pulse 0.8s ease-in-out infinite;
      }
      .sts-water {
        fill: none;
        stroke: #29b6f6;
        stroke-width: 3;
        stroke-dasharray: 4 6;
        animation: flow 0.5s linear infinite;
      }
      .sts-water.out {
        stroke: #4fc3f7;
      }
      .drop.cond {
        fill: #90a4ae;
      }
      .burnback {
        animation: burnback 1.4s ease-in infinite;
      }
      .burnback.to-left {
        --dir: -1;
      }
      .burnback.to-right {
        --dir: 1;
      }
      @keyframes burnback {
        from {
          transform: translateX(0);
          opacity: 1;
        }
        to {
          transform: translateX(calc(var(--dir) * var(--dist)));
          opacity: 0.2;
        }
      }
      .pump.blocked .pump-body {
        stroke: #e53935;
        fill: rgba(229, 57, 53, 0.12);
      }
      .pump-x {
        stroke: #e53935;
        stroke-width: 2.5;
        stroke-linecap: round;
      }
      .hp-fan.frosty {
        fill: #e3f2fd;
        stroke: #64b5f6;
      }
      .spin.reverse {
        animation-direction: reverse;
      }
      .emit-hot {
        fill: rgba(255, 112, 67, 0.12);
        stroke: #ff7043;
        stroke-width: 2;
        stroke-dasharray: 5 4;
      }
      .lbl.rooms {
        font-size: 11px;
        fill: var(--sch-ink);
      }
      .lbl.rooms.hot {
        fill: #e64a19;
        font-weight: 600;
      }
      .lbl.rooms.empty {
        fill: var(--primary-color);
        font-style: italic;
      }
      .chip.warn {
        background: rgba(255, 152, 0, 0.18);
      }
      .rooms-box {
        border-top: 1px solid var(--divider-color);
        padding-top: 8px;
        display: flex;
        flex-direction: column;
        gap: 6px;
      }
      .sub-title {
        display: flex;
        align-items: center;
        gap: 6px;
        font-weight: 500;
        font-size: 12px;
      }
      .sub-title ha-icon {
        --mdc-icon-size: 16px;
        color: var(--secondary-text-color);
      }
      .room-chips {
        display: flex;
        flex-wrap: wrap;
        gap: 4px;
      }
      .room-chip {
        display: inline-flex;
        align-items: center;
        gap: 4px;
        padding: 3px 8px 3px 4px;
        border: 1px solid var(--divider-color);
        border-radius: 999px;
        font-size: 12px;
        cursor: pointer;
      }
      .room-chip.on {
        border-color: var(--primary-color);
        background: rgba(var(--rgb-primary-color, 3, 169, 244), 0.1);
      }
      .room-chip input {
        margin: 0;
      }
      .room-chip small {
        color: var(--secondary-text-color);
      }
      .tee {
        stroke: var(--sch-bg);
        stroke-width: 1.5;
      }
      @media (prefers-reduced-motion: reduce) {
        .flow,
        .spin,
        .flame,
        .smoke,
        .screw.turn,
        .drop,
        .alarm-glow,
        .alarm-line,
        .burnback,
        .sts-water,
        .chip.alarm,
        .el.flash .hit {
          animation: none !important;
        }
      }
    `,
  ];
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-boiler-schematic": RsBoilerSchematic;
  }
}
