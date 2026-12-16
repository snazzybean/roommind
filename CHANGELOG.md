# Changelog of the heat-source and humidity fork

Changes against the original [snazzybean/roommind](https://github.com/snazzybean/roommind). The fork
branched off at 2.0.1 (22 Nov 2026) and is merged with the original up to 13 Dec 2026 (`1cc1c41`, 2.2.0), so
everything below comes on top of the current original. Polish: [docs/pl/ZMIANY.md](docs/pl/ZMIANY.md).

This branch is versioned 3.0.0-beta.1, a preview of a new major version for review. Fork releases were numbered 2.1.0–2.7.0 on their own; they do not match the original's version numbers.

## Heat sources and the boiler room

- **Heat sources tab**: pellet, pea-coal (retort), manual-fed wood/coal, gas, oil and electric boilers, heat
  pumps and water-jacket fireplaces, with priorities and parent/child sources. Solid-fuel boilers and
  fireplaces are never switched off on idle but held in a low fire (minimum power, overheat heat dump).
- **Control of the source and its pumps**: source entity (`climate`, `water_heater`, `switch`, `fan`,
  `input_boolean`), supply and hot-water target entities, boiler modes (auto, heating, summer hot water only,
  hold). Heating pump with minimum supply temperature and forced run on overheating, underfloor pump with its
  own supply sensor and overheat cutoff, hot-water pump with differential and hysteresis.
- **Drawn live boiler-room schematic** (SVG, no images): boiler body by type, feeder left or right (screw,
  external tank, vacuum), blower, chimney, expansion vessel (open, sealed), thermal discharge valve, boiler pump,
  return protection (four-way, thermostatic or motorised three-way valve, bypass pump), buffer, hydraulic
  separator, plate heat exchanger, cylinders (single and twin coil, tank-in-tank, coil in the buffer,
  instantaneous, separate electric water heater), circulation, immersion heaters, solar collectors, a second
  heat source and any number of heating circuits (radiators, underfloor, wall, fan coils, air heater, pool,
  garage) with mixing valves and pumps.
- **Live animation**: pipe colour by temperature, flow speed from pump speed or measured flow, flame, smoke and
  blower from power, flue temperature and fan speed. Safety states pulse (overheat, feeder burn-back, flue too
  hot, cold return, underfloor too hot, frost, fire out, defrost); a warnings list checks the layout.
- **Preview mode**: before any entity is assigned the drawing runs as a working boiler room with typical
  values and a note to assign the entities in *Edit schematic*.
- **Editor**: click a part to bind its entity and settings; *Add to schematic* palette; parts bring what they
  need (solar → twin-coil cylinder or buffer, buffer heater → buffer…) and take dependants away when removed;
  ready layouts; empty schematic; the editor folds and centres a new part.
- **Setup wizard** when a heat source is added: one question per screen, only those that fit the source
  (fuel, feeder side, power, open or sealed system, overheat protection, pump or gravity, return protection,
  buffer/separator/exchanger and its size, hot water, cylinder charging and extras, solar, second source,
  circuits, mixing valves, fuel price). Answers are stored; the wand icon runs it again with them, keeping
  rooms, entities and circuit names.
- **Rooms per heat emitter**: each circuit lists the rooms it feeds; their radiator valves and underfloor
  thermostats are assigned to it. The schematic replaced the separate heat-emitter and underfloor dialogs.
- **Fuel and energy accounting** around the clock: kg from a fuel sensor, feeder run time × throughput, manual
  log, energy sensor or power ÷ calorific value; gas (m³, l, kWh), oil (l, m³, kWh), electricity (Wh–MWh or
  W–MW); electric water heater and boiler-room electricity; cost per source, per day and in total.
- **Maintenance**: hopper level and refill forecast, ash pan, chimney; notifications with a cooldown, services
  `roommind.log_heat_plant_fuel` and `roommind.confirm_heat_plant_maintenance`.
- **Entities per heat source**: state, temperatures, delta T, heat output, burn rate, fuel and cost today and
  total, hopper, ash, chimney; binary sensors for overheat, refill, ash and chimney. Names in Polish or English.
- **Boiler analytics** with a learned boiler model: heat-up and cool-down rates, combustion efficiency
  (Siegert), burn rate and its weather slope, pipe loss from radiator sensors, refill calibration, model
  confidence and a weather-compensated supply temperature recommendation.
- **Settings › Boiler room** for the advanced settings; one heat source is enough, so the add button hides once
  one exists.

## Humidity

- **Humidifiers and dehumidifiers per room** with humidify-only, dehumidify-only or both ways; AC dry mode and
  drying ventilation count as dehumidifying.
- **Humidity MPC**: learned moisture model per room (EKF: air exchange, humidifying and drying rate, occupancy
  gain, open window), finite-horizon optimiser with pre-humidifying ahead of a schedule block, proportional or
  direct device setpoints, hysteresis fallback while learning.
- **Comfort, eco and away humidity bands** and **humidity schedules** (own schedule list and selector; blocks
  can set targets or keep the humidifier off at night).
- **Room humidifier entity** `humidifier.roommind_<area>` with normal, comfort, eco and manual modes.
- Humidity model card in analytics and humidifier statistics.

## Air quality, schedules and prices

- PM2.5, PM10 and PM1 sensors with thresholds, hysteresis and an air purifier/ventilation response.
- AC and ventilation schedules (ventilation as gate or force) next to the humidity schedules.
- Tauron (Poland) electricity tariff sensor with a 48-hour forecast, created only when Home Assistant runs in
  Poland or with PLN.

## Interface and languages

- Complete Polish translation; any `src/locales/<lang>.json` is picked up automatically.
- Inline texts of the new parts as Polish/English pairs with drop-in files for other languages
  (`npm run i18n:template -- <lang>`, see [docs/TRANSLATING.md](docs/TRANSLATING.md)).
- Entity filter (asked on first start): pickers list only entities that fit the field.

## Fixes found while merging with the original

- `LEARNED_VARIANCE_SHARE` was not imported in the analytics service (humidity occupancy learned flag).
- Services described through translations, as in the original.
