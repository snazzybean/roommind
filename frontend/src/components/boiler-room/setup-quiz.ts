/**
 * Quick setup quiz shown when a heat source is added.
 *
 * Order matters: the heat source decides which questions make sense (feeder only for auto-fed
 * boilers, return protection only for solid fuel, a buffer coil only with a buffer…), so every
 * question after the first is shown only when it can change the result. Every answer has a sensible
 * default for the chosen source, so "Dalej" alone already gives a working boiler room.
 *
 * The answers are kept in the schematic (`schematic.quiz`) so the quiz can be run again later with
 * the user's own answers filled in.
 */
import type { FuelType, HeatPlantConfig, HeatPlantType } from "../../types";
import {
  type BoilerBody,
  type DhwKind,
  type DhwPriority,
  type Emitter,
  type ReturnProtection,
  type Schematic,
  type SchematicCircuit,
  type SecondSource,
  type Separation,
  type SolarTarget,
  emptySchematic,
  ensureDeps,
  newCircuitId,
} from "./schematic-model";

export interface QuizAnswers {
  body: BoilerBody;
  solid_fuel: "coal" | "wood";
  feeder_side: "left" | "right";
  power_kw: number;
  system: "closed" | "open";
  overheat: "yes" | "no";
  boiler_pump: "pump" | "gravity";
  return_protection: ReturnProtection;
  separation: Separation;
  buffer_l: number;
  dhw: DhwKind;
  dhw_priority: DhwPriority;
  dhw_extras: string[];
  solar: SolarTarget;
  second_source: SecondSource;
  circuits: Emitter[];
  mixed: Emitter[];
  fuel_price: number;
}

export type QuizKey = keyof QuizAnswers;

export interface Txt {
  pl: string;
  en: string;
}

export interface QuizOption {
  value: string;
  label: Txt;
  hint?: Txt;
  icon?: string;
}

export interface QuizStep {
  key: QuizKey;
  kind: "single" | "multi" | "number";
  title: Txt;
  hint?: Txt;
  /** Shown only when it can change the result. */
  when?: (a: QuizAnswers) => boolean;
  options?: (a: QuizAnswers) => QuizOption[];
  /** number steps */
  unit?: (a: QuizAnswers) => string;
  min?: number;
  max?: number;
  step?: number;
}

const SOLID: BoilerBody[] = ["pellet", "retort", "manual", "fireplace"];
const isSolidBody = (b: BoilerBody) => SOLID.includes(b);
const isAutoFeedBody = (b: BoilerBody) => b === "pellet" || b === "retort";
const hasTank = (d: DhwKind) => d === "coil_tank" || d === "dual_coil_tank" || d === "tank_in_tank";

const EMITTER_LABEL: Record<Emitter, Txt> = {
  radiators: { pl: "grzejniki", en: "radiators" },
  ufh: { pl: "ogrzewanie podłogowe", en: "underfloor heating" },
  wall: { pl: "ogrzewanie ścienne", en: "wall heating" },
  fancoil: { pl: "klimakonwektory", en: "fan coils" },
  air_heater: { pl: "nagrzewnica", en: "air heater" },
  pool: { pl: "basen (wymiennik)", en: "pool (heat exchanger)" },
  garage: { pl: "garaż / warsztat", en: "garage / workshop" },
  other: { pl: "inny odbiornik", en: "other receiver" },
};

/** Defaults that fit the chosen heat source; later answers keep what the user already picked. */
export function quizDefaults(body: BoilerBody = "pellet"): QuizAnswers {
  const solid = isSolidBody(body);
  const power: Record<BoilerBody, number> = {
    pellet: 15,
    retort: 17,
    manual: 20,
    fireplace: 12,
    gas: 20,
    oil: 20,
    electric: 12,
    heat_pump: 8,
  };
  return {
    body,
    solid_fuel: body === "fireplace" ? "wood" : "coal",
    feeder_side: "left",
    power_kw: power[body],
    system: body === "manual" || body === "fireplace" ? "open" : "closed",
    overheat: solid ? "yes" : "no",
    boiler_pump: "pump",
    return_protection: solid && body !== "fireplace" ? "valve4" : "none",
    separation:
      body === "heat_pump" || body === "manual" || body === "fireplace"
        ? "buffer"
        : body === "gas"
          ? "hydraulic_separator"
          : "none",
    buffer_l: body === "heat_pump" ? 100 : body === "manual" ? 1000 : 500,
    dhw: "coil_tank",
    dhw_priority: body === "gas" ? "diverter" : "pump",
    dhw_extras: [],
    solar: "none",
    second_source: "none",
    circuits: ["radiators"],
    mixed: [],
    fuel_price: defaultPrice(body, "coal"),
  };
}

function plantTypeFor(a: QuizAnswers): HeatPlantType {
  switch (a.body) {
    case "pellet":
      return "pellet_boiler";
    case "retort":
      return "coal_boiler";
    case "manual":
      return a.solid_fuel === "wood" ? "wood_boiler" : "coal_boiler";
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

function fuelFor(a: QuizAnswers): FuelType {
  switch (a.body) {
    case "pellet":
      return "pellet";
    case "retort":
      return "coal";
    case "manual":
      return a.solid_fuel;
    case "fireplace":
      return "wood";
    case "gas":
      return "gas";
    case "oil":
      return "oil";
    default:
      return "electricity";
  }
}

function defaultPrice(body: BoilerBody, solidFuel: "coal" | "wood"): number {
  switch (body) {
    case "pellet":
      return 1400;
    case "retort":
      return 1500;
    case "manual":
      return solidFuel === "wood" ? 600 : 1500;
    case "fireplace":
      return 600;
    case "gas":
      return 3.5;
    case "oil":
      return 6;
    default:
      return 1.1;
  }
}

/** Price unit for the chosen fuel (the currency is added by the caller). */
export function priceUnit(a: QuizAnswers): string {
  const fuel = fuelFor(a);
  if (fuel === "gas") return "/m³";
  if (fuel === "oil") return "/l";
  if (fuel === "electricity") return "/kWh";
  return "/t";
}

export const QUIZ_STEPS: QuizStep[] = [
  {
    key: "body",
    kind: "single",
    title: { pl: "Czym grzejesz?", en: "What heats your house?" },
    hint: {
      pl: "Główne źródło ciepła. Drugie (np. kominek) dodasz za chwilę.",
      en: "The main heat source. A second one (e.g. a fireplace) comes later.",
    },
    options: () => [
      {
        value: "pellet",
        label: { pl: "Kocioł na pellet", en: "Pellet boiler" },
        icon: "mdi:grain",
      },
      {
        value: "retort",
        label: { pl: "Ekogroszek (retortowy)", en: "Pea coal (retort)" },
        icon: "mdi:fire",
      },
      {
        value: "manual",
        label: { pl: "Zasypowy (drewno / węgiel)", en: "Manual-fed (wood / coal)" },
        icon: "mdi:campfire",
      },
      { value: "gas", label: { pl: "Gaz", en: "Gas" }, icon: "mdi:fire-circle" },
      { value: "oil", label: { pl: "Olej opałowy", en: "Heating oil" }, icon: "mdi:oil" },
      {
        value: "electric",
        label: { pl: "Kocioł elektryczny", en: "Electric boiler" },
        icon: "mdi:flash",
      },
      { value: "heat_pump", label: { pl: "Pompa ciepła", en: "Heat pump" }, icon: "mdi:heat-pump" },
      {
        value: "fireplace",
        label: { pl: "Kominek z płaszczem wodnym", en: "Water-jacket fireplace" },
        icon: "mdi:fireplace",
      },
    ],
  },
  {
    key: "solid_fuel",
    kind: "single",
    title: { pl: "Czym palisz?", en: "What do you burn?" },
    when: (a) => a.body === "manual",
    options: () => [
      {
        value: "coal",
        label: { pl: "Węgiel / ekogroszek", en: "Coal / pea coal" },
        icon: "mdi:fire",
      },
      { value: "wood", label: { pl: "Drewno", en: "Wood" }, icon: "mdi:pine-tree" },
    ],
  },
  {
    key: "feeder_side",
    kind: "single",
    title: {
      pl: "Po której stronie kotła jest podajnik?",
      en: "Which side of the boiler is the feeder on?",
    },
    hint: { pl: "Patrząc na kocioł od przodu.", en: "Looking at the boiler from the front." },
    when: (a) => isAutoFeedBody(a.body),
    options: () => [
      { value: "left", label: { pl: "Z lewej", en: "Left" }, icon: "mdi:arrow-left-bold" },
      { value: "right", label: { pl: "Z prawej", en: "Right" }, icon: "mdi:arrow-right-bold" },
    ],
  },
  {
    key: "power_kw",
    kind: "number",
    title: { pl: "Jaka jest moc kotła?", en: "What is the boiler's power?" },
    hint: {
      pl: "Z tabliczki znamionowej. Służy do liczenia zużycia, gdy nie masz licznika.",
      en: "From the rating plate. Used to estimate use when there is no meter.",
    },
    unit: () => "kW",
    min: 1,
    max: 200,
    step: 0.5,
  },
  {
    key: "system",
    kind: "single",
    title: { pl: "Instalacja otwarta czy zamknięta?", en: "Open or sealed system?" },
    hint: {
      pl: "Otwarta: naczynie wzbiorcze na strychu, rura bezpieczeństwa. Zamknięta: czerwone naczynie przeponowe i manometr przy kotle.",
      en: "Open: expansion tank in the attic, safety pipe. Sealed: red membrane vessel and a pressure gauge by the boiler.",
    },
    options: () => [
      {
        value: "closed",
        label: { pl: "Zamknięta (ciśnieniowa)", en: "Sealed (pressurised)" },
        icon: "mdi:gauge",
      },
      {
        value: "open",
        label: { pl: "Otwarta (naczynie u góry)", en: "Open (tank at the top)" },
        icon: "mdi:cup-water",
      },
    ],
  },
  {
    key: "overheat",
    kind: "single",
    title: {
      pl: "Czy kocioł ma zabezpieczenie przed przegrzaniem?",
      en: "Does the boiler have overheat protection?",
    },
    hint: {
      pl: "W instalacji zamkniętej kocioł na paliwo stałe potrzebuje wężownicy schładzającej z zaworem (np. STS).",
      en: "A solid-fuel boiler in a sealed system needs a cooling coil with a valve (e.g. a thermal discharge valve).",
    },
    when: (a) => a.system === "closed" && isSolidBody(a.body),
    options: () => [
      {
        value: "yes",
        label: { pl: "Tak (wężownica / STS)", en: "Yes (cooling coil / valve)" },
        icon: "mdi:shield-check",
      },
      {
        value: "no",
        label: { pl: "Nie / nie wiem", en: "No / not sure" },
        icon: "mdi:shield-off-outline",
      },
    ],
  },
  {
    key: "boiler_pump",
    kind: "single",
    title: { pl: "Czy przy kotle jest pompa CO?", en: "Is there a heating pump by the boiler?" },
    hint: {
      pl: "Bez pompy woda krąży grawitacyjnie (stare instalacje otwarte).",
      en: "Without a pump the water circulates by gravity (older open systems).",
    },
    when: (a) => a.system === "open" || isSolidBody(a.body),
    options: () => [
      {
        value: "pump",
        label: { pl: "Tak, jest pompa", en: "Yes, there is a pump" },
        icon: "mdi:pump",
      },
      {
        value: "gravity",
        label: { pl: "Nie, grawitacja", en: "No, gravity" },
        icon: "mdi:arrow-down-bold",
      },
    ],
  },
  {
    key: "return_protection",
    kind: "single",
    title: { pl: "Czym jest chroniony powrót kotła?", en: "How is the boiler return protected?" },
    hint: {
      pl: "Zawór lub pompa, która podgrzewa wodę wracającą do kotła, żeby się nie kondensowała.",
      en: "The valve or pump that warms the water coming back to the boiler so it does not condense.",
    },
    when: (a) => isSolidBody(a.body) && a.body !== "fireplace",
    options: () => [
      {
        value: "valve4",
        label: { pl: "Zawór czterodrogowy", en: "Four-way valve" },
        icon: "mdi:valve",
      },
      {
        value: "valve3_thermo",
        label: { pl: "Zawór termostatyczny 3D", en: "Thermostatic 3-way valve" },
        icon: "mdi:thermometer",
      },
      {
        value: "valve3_motor",
        label: { pl: "Zawór 3D z siłownikiem", en: "Motorised 3-way valve" },
        icon: "mdi:valve",
      },
      {
        value: "bypass_pump",
        label: { pl: "Pompa przewałowa", en: "Bypass pump" },
        icon: "mdi:pump",
      },
      {
        value: "none",
        label: { pl: "Nic / nie wiem", en: "Nothing / not sure" },
        icon: "mdi:help-circle-outline",
      },
    ],
  },
  {
    key: "separation",
    kind: "single",
    title: {
      pl: "Co jest między kotłem a instalacją?",
      en: "What sits between the boiler and the house?",
    },
    options: () => [
      {
        value: "buffer",
        label: { pl: "Bufor (zbiornik akumulacyjny)", en: "Buffer tank" },
        icon: "mdi:storage-tank",
      },
      {
        value: "hydraulic_separator",
        label: { pl: "Sprzęgło hydrauliczne", en: "Hydraulic separator" },
        icon: "mdi:pipe",
      },
      {
        value: "plate_hx",
        label: { pl: "Wymiennik płytowy", en: "Plate heat exchanger" },
        icon: "mdi:view-parallel",
      },
      {
        value: "none",
        label: { pl: "Nic – prosto do grzejników", en: "Nothing – straight to the heating" },
        icon: "mdi:arrow-right",
      },
    ],
  },
  {
    key: "buffer_l",
    kind: "number",
    title: { pl: "Jaka jest pojemność bufora?", en: "How big is the buffer?" },
    when: (a) => a.separation === "buffer",
    unit: () => "l",
    min: 30,
    max: 5000,
    step: 10,
  },
  {
    key: "dhw",
    kind: "single",
    title: { pl: "Jak grzejesz ciepłą wodę?", en: "How do you heat hot water?" },
    options: (a) => [
      {
        value: "coil_tank",
        label: { pl: "Bojler z wężownicą od kotła", en: "Cylinder with a coil from the boiler" },
        icon: "mdi:water-boiler",
      },
      {
        value: "electric_only",
        label: { pl: "Osobny bojler elektryczny", en: "Separate electric water heater" },
        icon: "mdi:flash",
      },
      ...(a.separation === "buffer"
        ? [
            {
              value: "buffer_coil",
              label: { pl: "Wężownica w buforze", en: "Coil inside the buffer" },
              icon: "mdi:storage-tank",
            },
          ]
        : []),
      {
        value: "plate_instant",
        label: {
          pl: "Przepływowo (kocioł 2-funkcyjny / moduł)",
          en: "Instantaneous (combi / module)",
        },
        icon: "mdi:water-sync",
      },
      {
        value: "none",
        label: { pl: "Nie grzeję wody kotłem", en: "Not with this boiler" },
        icon: "mdi:close",
      },
    ],
  },
  {
    key: "dhw_priority",
    kind: "single",
    title: { pl: "Jak kocioł ładuje bojler?", en: "How does the boiler charge the cylinder?" },
    when: (a) => hasTank(a.dhw),
    options: () => [
      {
        value: "pump",
        label: { pl: "Osobną pompą CWU", en: "Own hot-water pump" },
        icon: "mdi:pump",
      },
      {
        value: "diverter",
        label: { pl: "Zaworem przełączającym", en: "Diverter valve" },
        icon: "mdi:valve",
      },
      {
        value: "none",
        label: { pl: "Grawitacyjnie / bez sterowania", en: "By gravity / uncontrolled" },
        icon: "mdi:arrow-down-bold",
      },
    ],
  },
  {
    key: "dhw_extras",
    kind: "multi",
    title: { pl: "Co jeszcze ma bojler?", en: "What else does the cylinder have?" },
    hint: {
      pl: "Zaznacz, co masz, albo przejdź dalej.",
      en: "Tick what you have or just continue.",
    },
    when: (a) => hasTank(a.dhw),
    options: () => [
      {
        value: "circulation",
        label: { pl: "Cyrkulację CWU", en: "Hot-water circulation" },
        icon: "mdi:sync",
      },
      {
        value: "heater",
        label: { pl: "Grzałkę elektryczną", en: "Electric immersion heater" },
        icon: "mdi:flash",
      },
    ],
  },
  {
    key: "solar",
    kind: "single",
    title: { pl: "Masz kolektory słoneczne?", en: "Do you have solar collectors?" },
    options: (a) => [
      { value: "none", label: { pl: "Nie", en: "No" }, icon: "mdi:close" },
      ...(a.dhw !== "none" && a.dhw !== "buffer_coil"
        ? [
            {
              value: "dhw",
              label: { pl: "Tak, grzeją ciepłą wodę", en: "Yes, they heat hot water" },
              icon: "mdi:solar-panel",
            },
          ]
        : []),
      ...(a.separation === "buffer"
        ? [
            {
              value: "buffer",
              label: { pl: "Tak, grzeją bufor", en: "Yes, they heat the buffer" },
              icon: "mdi:solar-panel-large",
            },
          ]
        : []),
    ],
  },
  {
    key: "second_source",
    kind: "single",
    title: { pl: "Masz drugie źródło ciepła?", en: "Is there a second heat source?" },
    options: (a) =>
      (
        [
          { value: "none", label: { pl: "Nie", en: "No" }, icon: "mdi:close" },
          {
            value: "fireplace",
            label: { pl: "Kominek z płaszczem", en: "Water-jacket fireplace" },
            icon: "mdi:fireplace",
          },
          {
            value: "heat_pump",
            label: { pl: "Pompa ciepła", en: "Heat pump" },
            icon: "mdi:heat-pump",
          },
          {
            value: "electric",
            label: { pl: "Kocioł / grzałka elektryczna", en: "Electric boiler / heater" },
            icon: "mdi:flash",
          },
          {
            value: "gas",
            label: { pl: "Kocioł gazowy", en: "Gas boiler" },
            icon: "mdi:fire-circle",
          },
        ] as QuizOption[]
      ).filter((o) => o.value !== a.body && !(o.value === "electric" && a.body === "electric")),
  },
  {
    key: "circuits",
    kind: "multi",
    title: { pl: "Co grzeje w domu?", en: "What heats the rooms?" },
    hint: {
      pl: "Każdy zaznaczony obieg pojawi się na schemacie; pokoje przypiszesz potem.",
      en: "Each ticked circuit shows up on the drawing; you assign rooms later.",
    },
    options: () =>
      (Object.keys(EMITTER_LABEL) as Emitter[]).map((e) => ({ value: e, label: EMITTER_LABEL[e] })),
  },
  {
    key: "mixed",
    kind: "multi",
    title: { pl: "Które obiegi mają zawór mieszający?", en: "Which circuits have a mixing valve?" },
    hint: {
      pl: "Obieg z zaworem dostaje też własną pompę. Podłogówka prawie zawsze ma zawór.",
      en: "A mixed circuit also gets its own pump. Underfloor heating nearly always has one.",
    },
    when: (a) => a.circuits.length > 0,
    options: (a) => a.circuits.map((e) => ({ value: e, label: EMITTER_LABEL[e] })),
  },
  {
    key: "fuel_price",
    kind: "number",
    title: { pl: "Ile płacisz za paliwo?", en: "What do you pay for fuel?" },
    hint: {
      pl: "Do liczenia kosztów. Zmienisz to potem w Ustawienia › Kotłownia.",
      en: "Used for the costs. You can change it later in Settings › Boiler room.",
    },
    unit: (a) => priceUnit(a),
    min: 0,
    max: 100000,
    step: 0.01,
  },
];

/** Steps that apply to these answers, in order. */
export function visibleSteps(a: QuizAnswers): QuizStep[] {
  return QUIZ_STEPS.filter((s) => !s.when || s.when(a));
}

/**
 * Apply one answer. Changing the heat source resets the answers that depend on it to the new
 * source's defaults; answers that are no longer possible fall back to a valid one.
 */
export function setAnswer(a: QuizAnswers, key: QuizKey, value: unknown): QuizAnswers {
  let n: QuizAnswers;
  if (key === "body") {
    const body = value as BoilerBody;
    const d = quizDefaults(body);
    n = { ...d, circuits: a.circuits, mixed: a.mixed, dhw: a.dhw, dhw_extras: a.dhw_extras };
  } else {
    n = { ...a, [key]: value } as QuizAnswers;
  }
  if (key === "body" || key === "solid_fuel") n.fuel_price = defaultPrice(n.body, n.solid_fuel);
  if (key === "circuits") {
    const prev = new Set(a.circuits);
    // new low-temperature circuits are mixed by default
    const added = n.circuits.filter((c) => !prev.has(c) && (c === "ufh" || c === "wall"));
    n.mixed = [...n.mixed.filter((m) => n.circuits.includes(m)), ...added];
  }
  if (n.separation !== "buffer") {
    if (n.dhw === "buffer_coil") n.dhw = "coil_tank";
    if (n.solar === "buffer") n.solar = "none";
  }
  if (n.solar === "dhw" && (n.dhw === "none" || n.dhw === "buffer_coil")) n.solar = "none";
  if (!hasTank(n.dhw)) n.dhw_extras = [];
  return n;
}

/** Read stored answers, filling anything missing with defaults. */
export function loadAnswers(raw: unknown, fallbackBody?: BoilerBody): QuizAnswers {
  const r = (raw && typeof raw === "object" ? raw : {}) as Partial<QuizAnswers>;
  const d = quizDefaults(r.body ?? fallbackBody ?? "pellet");
  const out = { ...d } as unknown as Record<string, unknown>;
  for (const k of Object.keys(d) as QuizKey[]) {
    const v = (r as Record<string, unknown>)[k];
    if (v === undefined || v === null) continue;
    if (Array.isArray(d[k]) !== Array.isArray(v)) continue;
    if (typeof v !== typeof d[k]) continue;
    out[k] = v;
  }
  return out as unknown as QuizAnswers;
}

/**
 * Build the drawing. With `previous`, entity bindings, circuit names, entities and rooms are kept
 * for every circuit whose receiver type is still there, so re-running the quiz loses nothing.
 */
export function quizToSchematic(a: QuizAnswers, previous?: Schematic): Schematic {
  const solid = isSolidBody(a.body);
  const autoFeed = isAutoFeedBody(a.body);
  let s: Schematic = {
    ...emptySchematic(a.body),
    feeder_side: autoFeed ? a.feeder_side : "none",
    show_blower: solid || a.body === "oil",
    show_chimney: a.body !== "heat_pump" && a.body !== "electric",
    expansion: a.system,
    safety_cooling: a.system === "closed" && solid && a.overheat === "yes",
    boiler_pump: a.boiler_pump === "gravity" && (a.system === "open" || solid) ? "none" : "supply",
    return_protection: solid && a.body !== "fireplace" ? a.return_protection : "none",
    separation: a.separation,
    buffer_volume_l: a.buffer_l,
    secondary_pump: a.separation === "hydraulic_separator" || a.separation === "plate_hx",
    dhw: a.dhw,
    dhw_priority: hasTank(a.dhw) ? a.dhw_priority : "none",
    dhw_circulation: a.dhw_extras.includes("circulation"),
    dhw_heater: a.dhw_extras.includes("heater"),
    solar: a.solar,
    second_source: a.second_source,
    second_target:
      a.separation === "buffer"
        ? "buffer"
        : a.separation === "hydraulic_separator"
          ? "separator"
          : "header",
  };
  const pool = [...(previous?.circuits ?? [])];
  s.circuits = a.circuits.map((emitter): SchematicCircuit => {
    const mixed = a.mixed.includes(emitter);
    const i = pool.findIndex((c) => c.emitter === emitter);
    const old = i >= 0 ? pool.splice(i, 1)[0] : undefined;
    return {
      id: old?.id ?? newCircuitId(),
      name: old?.name ?? "",
      emitter,
      mixing: mixed ? (old && old.mixing !== "none" ? old.mixing : "valve3_motor") : "none",
      // one pump at the boiler is enough; a mixed circuit needs its own
      pump: mixed ? "supply" : "none",
      entities: { ...(old?.entities ?? {}) },
      rooms: [...(old?.rooms ?? [])],
      devices: [...(old?.devices ?? [])],
    };
  });
  if (previous) {
    s.bindings = { ...previous.bindings };
    s.type_settings = { ...previous.type_settings };
  }
  s = ensureDeps(s, {});
  s.quiz = { ...a } as unknown as Record<string, unknown>;
  return s;
}

/** Settings of the heat source that follow from the answers. */
export function quizToPlant(a: QuizAnswers): Partial<HeatPlantConfig> {
  const patch: Partial<HeatPlantConfig> = {
    plant_type: plantTypeFor(a),
    fuel_type: fuelFor(a),
    nominal_power_kw: a.power_kw,
    fuel_price: a.fuel_price,
  };
  if (a.body === "electric") patch.efficiency_pct = 99;
  return patch;
}

/** Short summary lines for the last screen. */
export function quizSummary(a: QuizAnswers): Txt[] {
  const out: Txt[] = [];
  for (const step of visibleSteps(a)) {
    if (step.key === "fuel_price" || step.key === "power_kw" || step.key === "buffer_l") continue;
    const v = a[step.key];
    const opts = step.options?.(a) ?? [];
    const labels = (Array.isArray(v) ? v : [v])
      .map((x) => opts.find((o) => o.value === x)?.label)
      .filter((x): x is Txt => !!x);
    if (!labels.length) continue;
    out.push({
      pl: `${step.title.pl.replace(/\?$/, "")}: ${labels.map((l) => l.pl).join(", ")}`,
      en: `${step.title.en.replace(/\?$/, "")}: ${labels.map((l) => l.en).join(", ")}`,
    });
  }
  return out;
}
