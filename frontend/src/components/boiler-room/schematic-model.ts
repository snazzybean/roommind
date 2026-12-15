/**
 * Model of a drawn boiler-room schematic (schemat kotłowni).
 *
 * Stored per heat source as `HeatPlantConfig.schematic`. Everything is optional and filled in by
 * `normalizeSchematic`, so older saved configs and partial presets always render.
 */
import type { HeatPlantConfig } from "../../types";

/** What sits in the middle of the drawing. */
export type BoilerBody =
  | "pellet" // kocioł na pellet z palnikiem i podajnikiem
  | "retort" // kocioł retortowy / ekogroszek z podajnikiem
  | "manual" // kocioł zasypowy (drewno/węgiel), bez podajnika
  | "gas" // kocioł gazowy (kondensacyjny / tradycyjny)
  | "oil" // kocioł olejowy
  | "electric" // kocioł elektryczny
  | "heat_pump" // pompa ciepła (jednostka wewnętrzna/monoblok)
  | "fireplace"; // kominek z płaszczem wodnym

export type FeederSide = "left" | "right" | "none";
/** Zasobnik zintegrowany ze ślimakiem / zasobnik zewnętrzny z rurą / podawanie pneumatyczne. */
export type FeederKind = "screw" | "external_tank" | "vacuum";
/** Pompa: na zasilaniu, na powrocie albo brak (np. grawitacja). */
export type PumpPos = "supply" | "return" | "none";
/** Ochrona powrotu / mieszanie przy kotle. */
export type ReturnProtection =
  | "none"
  | "valve4" // zawór czterodrogowy (z siłownikiem lub ręczny)
  | "valve3_thermo" // zawór termostatyczny 3D / zespół ochrony powrotu z pompą
  | "valve3_motor" // zawór 3D z siłownikiem sterowany ze sterownika
  | "bypass_pump"; // pompa przewałowa / mieszająca (bypass kotła)
/** Rozdzielenie obiegu kotłowego od instalacji. */
export type Separation = "none" | "hydraulic_separator" | "plate_hx" | "buffer";
export type DhwKind =
  | "none"
  | "coil_tank" // zasobnik z jedną wężownicą (bojler)
  | "dual_coil_tank" // dwie wężownice (np. solar na dole)
  | "tank_in_tank" // zbiornik w zbiorniku
  | "plate_instant" // przepływowo przez wymiennik płytowy (moduł świeżej wody)
  | "buffer_coil" // wężownica CWU w buforze (combi)
  | "electric_only"; // osobny bojler elektryczny, bez połączenia z kotłem
/** Gdzie podpięty jest obieg CWU. */
export type DhwConnection = "boiler" | "header";
/** Jak realizowany jest priorytet CWU. */
export type DhwPriority = "pump" | "diverter" | "none";
export type Expansion = "open" | "closed" | "none";
export type SolarTarget = "none" | "dhw" | "buffer";
export type SecondSource = "none" | "fireplace" | "heat_pump" | "electric" | "gas";
export type SecondTarget = "buffer" | "separator" | "header";
export type Emitter =
  "radiators" | "ufh" | "wall" | "fancoil" | "air_heater" | "pool" | "garage" | "other";
export type Mixing =
  | "none"
  | "valve3_motor" // zawór 3D z siłownikiem
  | "valve4_motor" // zawór 4D z siłownikiem
  | "valve3_thermo" // zawór termostatyczny (stała temperatura)
  | "manual"; // zawór mieszający ręczny

export interface SchematicCircuit {
  id: string;
  name: string;
  emitter: Emitter;
  mixing: Mixing;
  pump: PumpPos;
  /** Encje elementów obiegu: pump, valve, supply, return. */
  entities?: Partial<Record<"pump" | "valve" | "supply" | "return", string>>;
  /** Pomieszczenia (HA area_id) zasilane z tego obiegu. */
  rooms?: string[];
  /** Odbiorniki w pokojach (climate.*: głowice, termostaty podłogówki) na tym obiegu. */
  devices?: string[];
}

export interface Schematic {
  version: 1;
  preset?: string;
  body: BoilerBody;
  feeder_side: FeederSide;
  feeder_kind: FeederKind;
  show_blower: boolean;
  show_chimney: boolean;
  expansion: Expansion;
  safety_cooling: boolean;
  boiler_pump: PumpPos;
  return_protection: ReturnProtection;
  separation: Separation;
  buffer_volume_l: number;
  buffer_heater: boolean;
  /** Pompa po stronie wtórnej wymiennika płytowego / sprzęgła. */
  secondary_pump: boolean;
  dhw: DhwKind;
  dhw_connection: DhwConnection;
  dhw_priority: DhwPriority;
  dhw_circulation: boolean;
  dhw_heater: boolean;
  solar: SolarTarget;
  second_source: SecondSource;
  second_target: SecondTarget;
  circuits: SchematicCircuit[];
  /** Encje przypisane do elementów rysunku (klucz = ElementKey). */
  bindings: Record<string, string>;
  /** Parametry zależne od typu źródła (tylko rysunek i ostrzeżenia), patrz TYPE_SETTINGS. */
  type_settings: Record<string, number | boolean>;
  /** Answers of the setup quiz, so it can be run again with them filled in. */
  quiz?: Record<string, unknown>;
}

export interface TypeSetting {
  key: string;
  pl: string;
  en: string;
  kind: "number" | "bool";
  unit?: string;
  min?: number;
  max?: number;
  step?: number;
  def: number | boolean;
}

/** Extra settings per boiler type that the heat source config has no field for. */
export const TYPE_SETTINGS: Partial<Record<BoilerBody, TypeSetting[]>> = {
  pellet: [
    {
      key: "auto_ignition",
      pl: "Automatyczne rozpalanie (zapalarka)",
      en: "Automatic ignition",
      kind: "bool",
      def: true,
    },
    {
      key: "max_supply_temp",
      pl: "Maks. temperatura kotła",
      en: "Max boiler temperature",
      kind: "number",
      unit: "°C",
      min: 60,
      max: 95,
      step: 1,
      def: 85,
    },
  ],
  retort: [
    {
      key: "max_supply_temp",
      pl: "Maks. temperatura kotła",
      en: "Max boiler temperature",
      kind: "number",
      unit: "°C",
      min: 60,
      max: 95,
      step: 1,
      def: 85,
    },
  ],
  manual: [
    {
      key: "load_kg",
      pl: "Jednorazowy załadunek",
      en: "Single fuel load",
      kind: "number",
      unit: "kg",
      min: 1,
      max: 200,
      step: 1,
      def: 20,
    },
    {
      key: "burn_time_h",
      pl: "Czas spalania załadunku",
      en: "Burn time per load",
      kind: "number",
      unit: "h",
      min: 1,
      max: 48,
      step: 0.5,
      def: 6,
    },
    {
      key: "max_supply_temp",
      pl: "Maks. temperatura kotła",
      en: "Max boiler temperature",
      kind: "number",
      unit: "°C",
      min: 60,
      max: 95,
      step: 1,
      def: 90,
    },
  ],
  fireplace: [
    {
      key: "water_share_pct",
      pl: "Udział mocy do wody (płaszcz)",
      en: "Share of output to water",
      kind: "number",
      unit: "%",
      min: 10,
      max: 95,
      step: 5,
      def: 70,
    },
    {
      key: "max_supply_temp",
      pl: "Maks. temperatura płaszcza",
      en: "Max jacket temperature",
      kind: "number",
      unit: "°C",
      min: 60,
      max: 95,
      step: 1,
      def: 90,
    },
  ],
  gas: [
    {
      key: "condensing",
      pl: "Kocioł kondensacyjny",
      en: "Condensing boiler",
      kind: "bool",
      def: true,
    },
    {
      key: "condensing_return_max",
      pl: "Kondensacja do temp. powrotu",
      en: "Condenses below return temp",
      kind: "number",
      unit: "°C",
      min: 40,
      max: 60,
      step: 1,
      def: 55,
    },
    {
      key: "max_supply_temp",
      pl: "Maks. temperatura zasilania",
      en: "Max supply temperature",
      kind: "number",
      unit: "°C",
      min: 50,
      max: 90,
      step: 1,
      def: 80,
    },
  ],
  oil: [
    {
      key: "max_supply_temp",
      pl: "Maks. temperatura zasilania",
      en: "Max supply temperature",
      kind: "number",
      unit: "°C",
      min: 50,
      max: 90,
      step: 1,
      def: 80,
    },
  ],
  electric: [
    {
      key: "stages",
      pl: "Liczba stopni grzałek",
      en: "Heater stages",
      kind: "number",
      min: 1,
      max: 6,
      step: 1,
      def: 3,
    },
    {
      key: "stage_kw",
      pl: "Moc jednego stopnia",
      en: "Power per stage",
      kind: "number",
      unit: "kW",
      min: 0.5,
      max: 12,
      step: 0.5,
      def: 2,
    },
    {
      key: "max_supply_temp",
      pl: "Maks. temperatura zasilania",
      en: "Max supply temperature",
      kind: "number",
      unit: "°C",
      min: 40,
      max: 85,
      step: 1,
      def: 75,
    },
  ],
  heat_pump: [
    {
      key: "max_flow_temp",
      pl: "Maks. temperatura zasilania pompy",
      en: "Max flow temperature",
      kind: "number",
      unit: "°C",
      min: 35,
      max: 75,
      step: 1,
      def: 55,
    },
    {
      key: "bivalent_temp",
      pl: "Punkt biwalentny (temp. zewn.)",
      en: "Bivalent point (outdoor)",
      kind: "number",
      unit: "°C",
      min: -25,
      max: 10,
      step: 1,
      def: -7,
    },
    {
      key: "min_flow_l_min",
      pl: "Min. przepływ wymagany przez pompę",
      en: "Min flow required",
      kind: "number",
      unit: "l/min",
      min: 0,
      max: 60,
      step: 1,
      def: 12,
    },
  ],
};

/** Current value of a type setting (stored or default). */
export function typeSetting(s: Schematic, key: string): number | boolean | undefined {
  if (key in s.type_settings) return s.type_settings[key];
  return TYPE_SETTINGS[s.body]?.find((t) => t.key === key)?.def;
}

/** Keys of drawn elements that can be bound to an entity. */
export type ElementKey =
  | "boiler"
  | "supply"
  | "return"
  | "flue"
  | "feeder"
  | "hopper"
  | "blower"
  | "boiler_pump"
  | "rp_valve"
  | "rp_pump"
  | "sep_top"
  | "sep_bottom"
  | "sep_pump"
  | "dhw_tank"
  | "dhw_pump"
  | "dhw_diverter"
  | "dhw_circ"
  | "dhw_heater"
  | "buffer_heater"
  | "solar_temp"
  | "solar_pump"
  | "second_temp"
  | "second_pump"
  | "sys_supply"
  | "sys_return"
  | "hp_compressor"
  | "hp_defrost"
  | "expansion"
  | "boiler_room";

let _idCounter = 0;
export function newCircuitId(): string {
  _idCounter += 1;
  return `c${Date.now().toString(36)}${_idCounter}`;
}

export const DEFAULT_SCHEMATIC: Schematic = {
  version: 1,
  body: "pellet",
  feeder_side: "left",
  feeder_kind: "screw",
  show_blower: true,
  show_chimney: true,
  expansion: "closed",
  safety_cooling: true,
  boiler_pump: "supply",
  return_protection: "valve4",
  separation: "none",
  buffer_volume_l: 500,
  buffer_heater: false,
  secondary_pump: true,
  dhw: "coil_tank",
  dhw_connection: "boiler",
  dhw_priority: "pump",
  dhw_circulation: false,
  dhw_heater: false,
  solar: "none",
  second_source: "none",
  second_target: "buffer",
  circuits: [],
  bindings: {},
  type_settings: {},
};

export interface SchematicPreset {
  id: string;
  labelPl: string;
  labelEn: string;
  descPl: string;
  descEn: string;
  value: Partial<Schematic>;
}

const radiators = (): SchematicCircuit => ({
  id: newCircuitId(),
  name: "Grzejniki",
  emitter: "radiators",
  mixing: "none",
  // fed straight by the boiler pump; a pump of its own is added only when the user wants one
  pump: "none",
});
const ufh = (): SchematicCircuit => ({
  id: newCircuitId(),
  name: "Podłogówka",
  emitter: "ufh",
  mixing: "valve3_motor",
  pump: "supply",
});

export const SCHEMATIC_PRESETS: SchematicPreset[] = [
  {
    id: "pellet_left",
    labelPl: "Kocioł na pellet, podajnik z lewej",
    labelEn: "Pellet boiler, feeder on the left",
    descPl:
      "Kocioł na pellet z zasobnikiem i podajnikiem ślimakowym po lewej, wentylator, zawór 4D, bojler CWU z pompą ładującą, grzejniki + podłogówka na zaworze 3D.",
    descEn:
      "Pellet boiler with hopper and screw feeder on the left, blower, 4-way valve, DHW tank with charging pump, radiators + UFH on a 3-way valve.",
    value: {
      body: "pellet",
      feeder_side: "left",
      feeder_kind: "screw",
      show_blower: true,
      boiler_pump: "supply",
      return_protection: "valve4",
      separation: "none",
      dhw: "coil_tank",
      dhw_connection: "boiler",
      dhw_priority: "pump",
      expansion: "closed",
      safety_cooling: true,
    },
  },
  {
    id: "retort_right",
    labelPl: "Ekogroszek retortowy (podajnik z prawej)",
    labelEn: "Retort pea-coal boiler (feeder on the right)",
    descPl: "Podajnik retortowy z prawej, pompa przewałowa jako ochrona powrotu, układ otwarty.",
    descEn: "Retort feeder on the right, bypass pump as return protection, open vented system.",
    value: {
      body: "retort",
      feeder_side: "right",
      feeder_kind: "screw",
      show_blower: true,
      boiler_pump: "supply",
      return_protection: "bypass_pump",
      separation: "none",
      expansion: "open",
      dhw: "coil_tank",
      dhw_connection: "boiler",
    },
  },
  {
    id: "manual_buffer",
    labelPl: "Zasypowy + bufor (zawór termostatyczny)",
    labelEn: "Manual-fed boiler + buffer (thermostatic valve)",
    descPl:
      "Kocioł zasypowy, zawór termostatyczny na powrocie, bufor z grzałką, CWU z wężownicy w buforze.",
    descEn:
      "Manually fed boiler, thermostatic return valve, buffer tank with heater, DHW from a coil in the buffer.",
    value: {
      body: "manual",
      feeder_side: "none",
      show_blower: true,
      boiler_pump: "return",
      return_protection: "valve3_thermo",
      separation: "buffer",
      buffer_heater: true,
      dhw: "buffer_coil",
      expansion: "closed",
    },
  },
  {
    id: "gas_separator",
    labelPl: "Gaz + sprzęgło hydrauliczne",
    labelEn: "Gas boiler + hydraulic separator",
    descPl: "Kocioł gazowy, sprzęgło, obiegi z własnymi pompami, CWU przez zawór przełączający.",
    descEn: "Gas boiler, hydraulic separator, circuits with own pumps, DHW via diverter valve.",
    value: {
      body: "gas",
      feeder_side: "none",
      show_blower: false,
      boiler_pump: "supply",
      return_protection: "none",
      separation: "hydraulic_separator",
      dhw: "coil_tank",
      dhw_connection: "boiler",
      dhw_priority: "diverter",
      expansion: "closed",
      safety_cooling: false,
    },
  },
  {
    id: "heat_pump_buffer",
    labelPl: "Pompa ciepła + bufor + solar",
    labelEn: "Heat pump + buffer + solar",
    descPl: "Pompa ciepła ładująca bufor, kolektory słoneczne na CWU (dwie wężownice).",
    descEn: "Heat pump charging a buffer, solar collectors on a dual-coil DHW tank.",
    value: {
      body: "heat_pump",
      feeder_side: "none",
      show_blower: false,
      show_chimney: false,
      boiler_pump: "supply",
      return_protection: "none",
      separation: "buffer",
      dhw: "dual_coil_tank",
      dhw_connection: "boiler",
      dhw_priority: "diverter",
      solar: "dhw",
      safety_cooling: false,
    },
  },
  {
    id: "pellet_fireplace",
    labelPl: "Pellet + kominek z płaszczem → bufor",
    labelEn: "Pellet + water-jacket fireplace → buffer",
    descPl: "Kocioł pelletowy z zaworem termostatycznym, kominek z płaszczem dogrzewający bufor.",
    descEn: "Pellet boiler with thermostatic valve, water-jacket fireplace feeding the buffer.",
    value: {
      body: "pellet",
      feeder_side: "left",
      feeder_kind: "screw",
      return_protection: "valve3_thermo",
      separation: "buffer",
      second_source: "fireplace",
      second_target: "buffer",
      dhw: "coil_tank",
      dhw_connection: "header",
      dhw_priority: "pump",
    },
  },
];

/** Preset ids renamed in later versions (stored schematics keep working). */
const LEGACY_PRESET_IDS: Record<string, string> = { galmet_glaxia: "pellet_left" };

function bodyFromPlant(plant?: Partial<HeatPlantConfig>): BoilerBody {
  switch (plant?.plant_type) {
    case "pellet_boiler":
      return "pellet";
    case "coal_boiler":
      return "retort";
    case "wood_boiler":
      return "manual";
    case "fireplace":
      return "fireplace";
    case "gas_boiler":
      return "gas";
    case "oil_boiler":
      return "oil";
    case "electric_heater":
      return "electric";
    case "heat_pump":
    case "air_heater":
      return "heat_pump";
    default:
      return "pellet";
  }
}

/** Default circuits guessed from what the heat source already has configured. */
function defaultCircuits(plant?: Partial<HeatPlantConfig>): SchematicCircuit[] {
  const out: SchematicCircuit[] = [radiators()];
  if (plant?.ufh_pump_entity || plant?.ufh_supply_temp_sensor) out.push(ufh());
  return out;
}

const strList = (v: unknown): string[] =>
  Array.isArray(v) ? [...new Set(v.filter((x): x is string => typeof x === "string" && !!x))] : [];

const pick = <T extends string>(v: unknown, allowed: readonly T[], fallback: T): T =>
  typeof v === "string" && (allowed as readonly string[]).includes(v) ? (v as T) : fallback;

const BODIES = [
  "pellet",
  "retort",
  "manual",
  "gas",
  "oil",
  "electric",
  "heat_pump",
  "fireplace",
] as const;
const FEEDER_SIDES = ["left", "right", "none"] as const;
const FEEDER_KINDS = ["screw", "external_tank", "vacuum"] as const;
const PUMP_POS = ["supply", "return", "none"] as const;
const RP = ["none", "valve4", "valve3_thermo", "valve3_motor", "bypass_pump"] as const;
const SEP = ["none", "hydraulic_separator", "plate_hx", "buffer"] as const;
const DHW = [
  "none",
  "coil_tank",
  "dual_coil_tank",
  "tank_in_tank",
  "plate_instant",
  "buffer_coil",
  "electric_only",
] as const;
const DHW_CONN = ["boiler", "header"] as const;
const DHW_PRIO = ["pump", "diverter", "none"] as const;
const EXP = ["open", "closed", "none"] as const;
const SOLAR = ["none", "dhw", "buffer"] as const;
const SECOND = ["none", "fireplace", "heat_pump", "electric", "gas"] as const;
const SECOND_T = ["buffer", "separator", "header"] as const;
const EMITTERS = [
  "radiators",
  "ufh",
  "wall",
  "fancoil",
  "air_heater",
  "pool",
  "garage",
  "other",
] as const;
const MIXING = ["none", "valve3_motor", "valve4_motor", "valve3_thermo", "manual"] as const;

/** Fill a stored (possibly partial or outdated) schematic with defaults. */
export function normalizeSchematic(raw: unknown, plant?: Partial<HeatPlantConfig>): Schematic {
  const r = (raw && typeof raw === "object" ? raw : {}) as Record<string, unknown>;
  const hasRaw = Object.keys(r).length > 0;
  const body = pick(r.body, BODIES, bodyFromPlant(plant));
  const autoFeed = body === "pellet" || body === "retort";
  const solid = autoFeed || body === "manual" || body === "fireplace";
  const circuitsRaw = Array.isArray(r.circuits) ? (r.circuits as unknown[]) : null;
  const circuits: SchematicCircuit[] = circuitsRaw
    ? circuitsRaw
        .filter((c): c is Record<string, unknown> => !!c && typeof c === "object")
        .map((c) => ({
          id: typeof c.id === "string" && c.id ? c.id : newCircuitId(),
          name: typeof c.name === "string" ? c.name : "",
          emitter: pick(c.emitter, EMITTERS, "radiators"),
          mixing: pick(c.mixing, MIXING, "none"),
          pump: pick(c.pump, PUMP_POS, "supply"),
          entities: Object.fromEntries(
            Object.entries(
              c.entities && typeof c.entities === "object"
                ? (c.entities as Record<string, unknown>)
                : {},
            ).filter((e): e is [string, string] => typeof e[1] === "string" && !!e[1]),
          ),
          rooms: strList(c.rooms),
          devices: strList(c.devices),
        }))
    : defaultCircuits(plant);
  const hasDhw = !!(plant?.dhw_temp_sensor || plant?.dhw_pump_entity);
  const bindings: Record<string, string> = {};
  if (r.bindings && typeof r.bindings === "object") {
    for (const [k, v] of Object.entries(r.bindings as Record<string, unknown>)) {
      if (typeof v === "string" && v) bindings[k] = v;
    }
  }
  return {
    version: 1,
    preset: typeof r.preset === "string" ? (LEGACY_PRESET_IDS[r.preset] ?? r.preset) : undefined,
    body,
    feeder_side: pick(r.feeder_side, FEEDER_SIDES, autoFeed ? "left" : "none"),
    feeder_kind: pick(r.feeder_kind, FEEDER_KINDS, "screw"),
    show_blower: typeof r.show_blower === "boolean" ? r.show_blower : solid || body === "oil",
    show_chimney:
      typeof r.show_chimney === "boolean"
        ? r.show_chimney
        : body !== "heat_pump" && body !== "electric",
    expansion: pick(r.expansion, EXP, "closed"),
    safety_cooling: typeof r.safety_cooling === "boolean" ? r.safety_cooling : solid,
    boiler_pump: pick(r.boiler_pump, PUMP_POS, "supply"),
    return_protection: pick(r.return_protection, RP, solid ? "valve4" : "none"),
    separation: pick(r.separation, SEP, "none"),
    buffer_volume_l:
      typeof r.buffer_volume_l === "number" && r.buffer_volume_l > 0 ? r.buffer_volume_l : 500,
    buffer_heater: !!r.buffer_heater,
    secondary_pump: typeof r.secondary_pump === "boolean" ? r.secondary_pump : true,
    dhw: pick(r.dhw, DHW, hasRaw || hasDhw ? "coil_tank" : "none"),
    dhw_connection: pick(r.dhw_connection, DHW_CONN, "boiler"),
    dhw_priority: pick(r.dhw_priority, DHW_PRIO, "pump"),
    dhw_circulation:
      typeof r.dhw_circulation === "boolean"
        ? r.dhw_circulation
        : !!plant?.dhw_circulation_pump_entity,
    dhw_heater: !!r.dhw_heater,
    solar: pick(r.solar, SOLAR, "none"),
    second_source: pick(r.second_source, SECOND, "none"),
    second_target: pick(r.second_target, SECOND_T, "buffer"),
    circuits,
    bindings,
    type_settings: Object.fromEntries(
      Object.entries(
        r.type_settings && typeof r.type_settings === "object"
          ? (r.type_settings as Record<string, unknown>)
          : {},
      ).filter(
        (e): e is [string, number | boolean] =>
          typeof e[1] === "number" || typeof e[1] === "boolean",
      ),
    ),
    ...(r.quiz && typeof r.quiz === "object" && !Array.isArray(r.quiz)
      ? { quiz: { ...(r.quiz as Record<string, unknown>) } }
      : {}),
  };
}

/** Apply a preset on top of the current schematic (keeps circuits & entity bindings). */
export function applyPreset(current: Schematic, preset: SchematicPreset): Schematic {
  const next: Schematic = { ...current, ...preset.value, preset: preset.id } as Schematic;
  if (preset.id === "pellet_left" && current.circuits.length === 0) {
    next.circuits = [radiators(), ufh()];
  }
  if (next.dhw === "buffer_coil" && next.separation !== "buffer") next.separation = "buffer";
  return next;
}

export const isAutoFeed = (s: Schematic) => s.body === "pellet" || s.body === "retort";
export const isSolid = (s: Schematic) =>
  isAutoFeed(s) || s.body === "manual" || s.body === "fireplace";
export const hasFlame = (s: Schematic) => isSolid(s) || s.body === "gas" || s.body === "oil";

/** Heat source type stored on the plant for a drawn boiler body. */
export function plantTypeForBody(body: BoilerBody): HeatPlantConfig["plant_type"] {
  switch (body) {
    case "pellet":
      return "pellet_boiler";
    case "retort":
      return "coal_boiler";
    case "manual":
      return "wood_boiler";
    case "fireplace":
      return "fireplace";
    case "gas":
      return "gas_boiler";
    case "oil":
      return "oil_boiler";
    case "electric":
      return "electric_heater";
    case "heat_pump":
      return "heat_pump";
  }
}

/**
 * Older configs keep served rooms and receivers on the plant only. Spread them over the drawn
 * circuits once: underfloor receivers to the first underfloor circuit, the rest to the first
 * other circuit, every room to the circuits of its receivers (else the first circuit).
 */
export function migrateRooms(
  s: Schematic,
  plant: Partial<HeatPlantConfig> | undefined,
  isUnderfloor: (entityId: string) => boolean,
  roomOfDevice: (entityId: string) => string,
): Schematic {
  if (!s.circuits.length) return s;
  if (s.circuits.some((c) => (c.rooms?.length ?? 0) > 0 || (c.devices?.length ?? 0) > 0)) return s;
  const rooms = plant?.assigned_rooms ?? [];
  const devices = plant?.assigned_devices ?? [];
  if (!rooms.length && !devices.length) return s;
  const ufhIdx = s.circuits.findIndex((c) => c.emitter === "ufh" || c.emitter === "wall");
  const otherIdx = Math.max(
    0,
    s.circuits.findIndex((c) => c.emitter !== "ufh" && c.emitter !== "wall"),
  );
  const circuits = s.circuits.map((c) => ({
    ...c,
    rooms: [] as string[],
    devices: [] as string[],
  }));
  for (const d of devices) {
    const i = isUnderfloor(d) && ufhIdx >= 0 ? ufhIdx : otherIdx;
    circuits[i].devices.push(d);
    const r = roomOfDevice(d);
    if (r && rooms.includes(r) && !circuits[i].rooms.includes(r)) circuits[i].rooms.push(r);
  }
  for (const r of rooms) {
    if (!circuits.some((c) => c.rooms.includes(r))) circuits[otherIdx].rooms.push(r);
  }
  return { ...s, circuits };
}

/** A drawing with the boiler only: every other part is added one by one. */
export function emptySchematic(body: BoilerBody): Schematic {
  return {
    ...DEFAULT_SCHEMATIC,
    preset: undefined,
    body,
    feeder_side: "none",
    show_blower: false,
    show_chimney: false,
    expansion: "none",
    safety_cooling: false,
    boiler_pump: "none",
    return_protection: "none",
    separation: "none",
    secondary_pump: false,
    dhw: "none",
    dhw_circulation: false,
    dhw_heater: false,
    buffer_heater: false,
    solar: "none",
    second_source: "none",
    circuits: [],
    bindings: {},
    type_settings: {},
  };
}

/**
 * Parts that need another part to be drawn bring it along (solar needs a tank with a coil or a
 * buffer, a buffer coil needs a buffer…); removing a part drops what only it carried.
 * `patch` is the change just made, so adding and removing are told apart.
 */
export function ensureDeps(s: Schematic, patch: Partial<Schematic>): Schematic {
  const n = { ...s };
  const removedBuffer = "separation" in patch && n.separation !== "buffer";
  const removedSep = "separation" in patch && n.separation !== "hydraulic_separator";
  const removedTank =
    "dhw" in patch && (n.dhw === "none" || n.dhw === "electric_only" || n.dhw === "plate_instant");
  if (removedBuffer) {
    n.buffer_heater = false;
    if (n.dhw === "buffer_coil") n.dhw = "none";
    if (n.solar === "buffer") n.solar = "none";
    if (n.second_source !== "none" && n.second_target === "buffer") n.second_target = "header";
  }
  if (removedSep && n.second_source !== "none" && n.second_target === "separator")
    n.second_target = "header";
  if (removedTank) {
    if (n.solar === "dhw") n.solar = "none";
    if (n.dhw === "none") {
      n.dhw_circulation = false;
      n.dhw_heater = false;
    }
  }
  // requirements of what is present
  if (n.solar === "dhw") {
    if (
      n.dhw === "none" ||
      n.dhw === "electric_only" ||
      n.dhw === "plate_instant" ||
      n.dhw === "coil_tank"
    )
      n.dhw = "dual_coil_tank";
    if (n.dhw === "buffer_coil") n.solar = "buffer";
  }
  if (
    n.solar === "buffer" ||
    n.buffer_heater ||
    n.dhw === "buffer_coil" ||
    (n.second_source !== "none" && n.second_target === "buffer")
  )
    n.separation = "buffer";
  if (
    n.second_source !== "none" &&
    n.second_target === "separator" &&
    n.separation !== "hydraulic_separator"
  )
    n.separation = "hydraulic_separator";
  if ((n.dhw_circulation || n.dhw_heater) && n.dhw === "none") n.dhw = "coil_tank";
  if (n.dhw_heater && (n.dhw === "plate_instant" || n.dhw === "buffer_coil")) n.dhw_heater = false;
  if (!isAutoFeed(n)) n.feeder_side = "none";
  return n;
}
