# RoomMind simulation environment (`dev/sim`)

A real Home Assistant instance with a simulated house and a controllable clock, for
reproducing issues and verifying fixes by behaviour instead of mocks alone. Not part of
the integration: the Marketplace (formerly HACS) ships only `custom_components/roommind`.

- **One engine.** Every simulation is a real HA process (default 2026.10) with the
  RoomMind code of the checkout you call `sim` from. A virtual clock is installed before
  HA is imported, so the same instance can run in **turbo** (jump to the next timer
  whenever the event loop is idle), **scaled** (time-lapse, 1 = real time) or **paused**.
  14 simulated days of a 4-room flat with MPC take about 3 minutes.
- **A house, not mocks.** `simhome` (a custom integration) exposes climate devices,
  sensors, windows, covers, weather with forecasts and people's phones. Behind it runs a
  two-node thermal model per room (air + building mass, radiator water / screed slab as
  emitter nodes), sun position and cloud cover, humidity, people with weekly plans.
- **Device quirks from the issue tracker**: return-air sensor offsets and internal
  hysteresis (#436), rejected values (#396, #162), duty cycle (#317), IR units without
  feedback (#416), state lag, side effects of command sequences (#337), unavailable
  after restart (#437, #183), °F and whole-degree rounding (#22, #277).
- **Oracles.** Metrics (comfort, energy, starts, commands/h, EKF vs ground truth),
  invariants (physical compressor min run, no target, outdoor gate, window pause, ...)
  and per-scenario expectations give a pass/fail exit code plus an HTML report.

## Quick start

```bash
dev/sim/bin/sim run smoke-ac-compressor        # batch run in turbo, prints PASS/FAIL + report path
dev/sim/bin/sim suite -j 4                     # whole library
dev/sim/bin/sim up main --scenario baseline-radiator-house --set start=now-3d --catch-up
dev/sim/bin/sim shot main --path /roommind/room/wohnzimmer --viewport mobile
dev/sim/bin/sim down main
```

The first call creates a Home Assistant venv with `uv`. Runtime data (venvs, instances,
runs, imports, browsers) lives in `$ROOMMIND_SIM_HOME` (default `~/.roommind-sim`),
never in the repository.

## Commands

| Command | Purpose |
|---|---|
| `sim run <scenario> [--set k=v] [--until 3d] [--roommind-src v1.7.7] [--fresh] [--profile]` | Fresh instance, turbo to the end, evaluate; takes the result of an earlier run if nothing the scenario runs has changed ([Reused runs](#reused-runs)). Exit 0 pass / 1 fail / 2 invalid scenario / 3 HA crashed. `--profile` samples the HA process and writes `profile.txt` (CPU time per function) |
| `sim suite [-j N] [--tag t] [--roommind-src ref] [--ha version] [--fresh]` | All scenarios in `scenarios/`, reusing runs the same way |
| `sim compare <run-a> <run-b> [--timeline]` | Metric diff, e.g. a git ref against your working tree; `--timeline` also checks record by record (determinism) |
| `sim report [run]` | Re-evaluate a run (`last` by default) |
| `sim up [name] --scenario X [--catch-up] [--speed 60] [--paused] [--from-run R] [--ttl 2h]` | Live instance with UI, reachable on the LAN without password (trusted networks) |
| `sim clock <name> ff 6h \| speed 60 \| pause \| realtime \| until <ISO>` | Control the clock of a live instance |
| `sim do <name> <action> k=v ...` | Run a timeline action now (open a window, person leaves, ...) |
| `sim ws <name> <type> [json]` | Any WebSocket command, e.g. `roommind/rooms/list` |
| `sim status`, `sim world`, `sim logs [-f]`, `sim ps`, `sim down [--rm]` | Inspect and manage |
| `sim shot <name> [--path] [--viewport desktop\|mobile\|tablet] [--dark] [--lang de] [--do click:Text]` | Screenshot with Playwright; prints browser console and HA errors. `--do` (repeatable): `click:`, `css:`, `hover:`, `type:` (into the focused field), `wait:`, `scroll:` |
| `sim import <diagnostics.json> [--history roommind_room_*.csv] [--mode closed\|replay]` | Turn a reporter's export into a scenario (see below) |
| `sim venv add\|list\|prune <ha-version>` | Additional HA versions, e.g. betas: `sim up --ha 2026.11.0b0`. HA before 2026.10 reads the port only from YAML, so the sim writes `http:` into `configuration.yaml` for those (from 2026.10 the port lives in `.storage/http`, YAML `http:` would trigger HA's migration restart); such releases also build their event loop through the asyncio policy, so the virtual clock hooks the policy's loop factory there (`clock.install(policy_loops=True)`) |
| `sim prune [--keep 20]` | Delete old runs and screenshots (never running or < 6 h old ones) |

`run --until` shorter than the scenario drops the timeline actions after the new end and the
expectations that need the whole run (metrics, checks without `at` or after the end); invariants
and earlier checks stay. The run says what it skipped, carries `partial` in its `meta.json` and
`summary.json` and reports no XPASS, so it is a quick look, not the scenario's verdict.

`--roommind-src` takes a path to another checkout or any git ref; refs are exported
once into `$ROOMMIND_SIM_HOME/src/`. Called through a symlink from inside a git
worktree, `bin/sim` switches to that worktree's own copy, so parallel worktrees always
test their own code.

## Reused runs

Runs are deterministic, so simulating the same thing twice only heats the room. Every run notes
which RoomMind functions it entered and what the code looked like (`reuse.json.gz` in the run
directory). `sim run` and `sim suite` look for an earlier run with the same resolved scenario,
simulator, HA version and packages, and take its timeline when the RoomMind code differs only in
functions that run never entered: up to the first call of a changed function both runs are the
same, and that call never comes. A fix in the cover code therefore simulates the scenarios with
covers and reuses the rest; a change in the optimizer simulates nearly all of them.

- Comments, docstrings and moved lines are no change. What runs at import (constants, schemas,
  class bodies, decorators), non-Python files, removed functions and anything HA finds by name
  (`async_*` functions, methods added to entity classes or their mixins, new platform files)
  counts for every run that imported the file.
- A reused run gets its own run directory (timeline as hard links) and is evaluated again, so
  changed expectations, invariants and metrics apply at once. It says `reused from <run>`, the
  suite prints `reused` instead of a time, `meta.json` has `reused_from`.
- `--fresh` simulates anyway, for example to check determinism. `--profile`, `--keep` and `--ui`
  imply it. Without `--fresh` a `sim compare` of two code states can show two identical timelines
  because the scenario never reaches the change: choose one that does.
- Never reused: a run during which a file of RoomMind or the simulator was written (prints a
  warning), one that was stopped before its end, one with a restart that took too long to be
  reproducible.

## Scenarios

YAML in `scenarios/`, profiles in `profiles/{devices,appliances,buildings,sensors,covers,people,weather}`.
A scenario describes location, start/duration, weather, rooms with devices and sensors,
helpers (schedules, input_boolean/number), RoomMind settings and room configs (sent
through RoomMind's real WebSocket handlers, so validation is identical to the panel),
a timeline of events and expectations:

```yaml
name: my-check
extends: smoke-ac-compressor        # optional base scenario
start: 2026-01-12T00:00             # or now-3d (ends at real time, good for the UI)
duration: 3d
timeline:
  - {at: "+1d07h", do: window.open, entity_id: binary_sensor.wohnzimmer_fenster, for: 15m}
  - {at: "+2d", do: roommind.ws, type: roommind/override/set, area_id: wohnzimmer, override_type: boost, duration: 2}
  - {at: "+2d12h", do: ha.restart}
expect:
  - {invariant: min_run_respected}
  - {metric: device.commands_per_hour, entity_id: climate.wohnzimmer_ac, max: 4}
  - {check: "room.wohnzimmer.override_active == true", at: "+2d00h10m"}
known_failure: "candidate: ..."    # failing expectations count as XFAIL
```

`extends:` merges mappings recursively and replaces lists; `key+: [...]` appends to the
inherited list, `key-: ~` removes an inherited key.

Actions: `window.open/close`, `person.leave/arrive`, `occupancy.set`, `cover.manual`,
`device.manual`, `device.hang` (a climate device takes calls but answers none until `for:`
ends, then fails them), `entity.unavailable/available/remove`, `weather.set`,
`weather.forecast_unavailable`, `humidity.event`, `roommind.ws`, `ha.service`,
`ha.restart`, `roommind.reload`, `sim.param`, `clock.speed/pause`, `mark`.

Invariants: `min_run_respected` (physical compressor), `min_run_commanded`,
`min_run_hold_keeps_setpoint` (#436: no setpoint cut while the min run holds a unit),
`min_off_respected`, `target_never_empty`, `no_cooling_below_outdoor_min`,
`setpoints_within_device_range`, `no_full_cooling_at_target` (#450: no lowest AC
setpoint once the room is at its cool target), `no_full_ac_heating_at_target` (#601: no
highest AC heating setpoint within 0.3 K of the heat target), `no_rejected_commands`, `window_open_pauses`,
`no_heat_and_cool_same_group`, `uniform_group_one_mode` (#533: no unit or master in heat while
another is in cool, dry or fan in a group with "All in the same mode"), `no_commands_when_climate_off`, `max_commands_per_hour`.
Check expressions see `room.<area>.<live field>`, `at('<offset>').<area>.<live field>` (the same
at another time, e.g. to show a counter did not move), `dev('<entity_id>')`,
`cover('<entity_id>')`, `appliance('<entity_id>')` (ground truth: `on`, `running`, `pct`,
`target_rh`, `electric_w`, `heat_w`, `moisture_g_h`), `sensor('<entity_id>')` (reported value
of a solar sensor), `state('<entity_id>')` (HA state of helpers, fans and the sim appliances),
`true_temp('<area>')`, `rh('<area>')` (true RH) and `outdoor`.

Ducted units (`heat_pump` model, profiles `ecobee`, `ecobee_homekit`) can heat and cool more
rooms than their own: `serves_rooms: [living, bedroom]` splits the output equally, `serves_rooms:
{living: 0.4, bedroom: 0.3}` gives each listed room its share and the home room the rest. The
thermostat reads its home room. The model truth (`model.*`, `beta_h`/`beta_c`) of every served
room counts its share. Underfloor heating takes `serves_rooms` too (one manifold, one thermostat);
every served room then has its own screed. For a device in several rooms' configs
`device.worst_room_p95_k` is the 95th percentile of the furthest room's distance from its target
and `device.rooms_off_target_kh` the kelvin hours outside +-0.5 K, summed over the rooms.
`dampers: {kitchen: cover.kitchen_vent}` puts a damper (a cover of the room, `windows: []`, profile
`duct_damper` or `flair_vent`, or a switch) into a served room's duct: the output goes to the open
rooms, a closed damper still leaks `damper_leak` (0.05). `device.duct_open_min` is the smallest open
share of the ducts while the unit ran. `mix_w_per_k` (default 0, ~400 for a furnace)
lets the blower mix the air of the served rooms, while the unit runs and with the fan alone (`fan_only` or
fan mode `on`); `fan_w` is what the blower draws. `sim.param` with `path: cover.kitchen_vent.stuck_at`
jams a damper at that opening (0-100) whatever it is told, `value: null` frees it.

Metric groups for `metric:` expectations: `room.*` / `comfort.*` (with `room:`), `device.*`,
`cover.*`, `appliance.*`, `sensor.*` (with `entity_id:`) and `model.*`. Rooms also carry
`rh_max`, `rh_mean` and `rh_over_60_h` / `_70_h` / `_80_h` (hours at or above).

### Appliances and solar sensors

Fans, dehumidifiers and humidifiers are `appliances:` of a room, not climate devices. The
HA domain comes from the entity id, the behaviour from the profile in `profiles/appliances/`;
keys besides `entity_id`, `profile` and `name` override profile params.

```yaml
house:
  rooms:
    bad:
      appliances:
        # exhaust fan as fan.* or switch.*; make-up air from outdoors unless makeup_room is set
        - {entity_id: fan.bad_luefter, profile: exhaust_fan, airflow_m3_h: 80, makeup_room: flur}
        # dehumidifier as humidifier.* (device class dehumidifier) or switch.* (smart plug)
        - {entity_id: humidifier.bad_entfeuchter, profile: dehumidifier, target_humidity: 55}
        # humidifier as humidifier.* (device class humidifier)
        - {entity_id: humidifier.bad_befeuchter, profile: humidifier, target_humidity: 45}
        # ceiling/standing fan as fan.* (speed_count speeds) or switch.*
        - {entity_id: fan.bad_decke, profile: ceiling_fan, radiator_boost: 1.3, initial_on: true}
      sensors:
        solar: {entity_id: sensor.bad_sonne}                       # W/m², behind glass and cover
        solar_lux: {entity_id: sensor.bad_lux, unit: lx, windows: [0], max_value: 2000}
        solar_aussen: {entity_id: sensor.bad_sonne_pct, unit: "%", position: outside}
timeline:
  - {at: "+1d07h20m", do: device.manual, entity_id: fan.bad_luefter, state: "off"}  # a hand at the device
```

| Profile (model) | Entities | Physics | Main params |
|---|---|---|---|
| `exhaust_fan` | `fan.*`, `switch.*` | Air exchange `airflow_m3_h` x share: by default outdoor air through the zone's ventilation term (heat loss and moisture exchange with the outdoor humidity ratio); with `makeup_room` the air comes from that room at its temperature and humidity, and that room draws the same flow of outdoor air. Motor heat leaves with the exhaust. | `airflow_m3_h` 80, `power_w` 15, `speed_count` 0, `makeup_room` |
| `dehumidifier` | `humidifier.*` (dehumidifier), `switch.*` | Removes `rated_kg_h` at `rated_temp_c`/`rated_rh` (20 °C / 60 %), proportional to the humidity ratio above saturation at `coil_temp_c` (5 °C), capped at `max_factor`. Electric power and the condensation heat (~270 W at 0.4 kg/h) go into the room. Restart delay `min_off_s`. | `rated_kg_h` 0.4, `power_w` 300, `target_humidity`, `hysteresis_pct` 2, `min_off_s` 180 |
| `humidifier` | `humidifier.*` (humidifier), `switch.*` | Adds `rated_kg_h`, tapering to 0 between 90 and 100 % RH; the water evaporates in the room air and takes its latent heat (heat = `power_w` - rate x latent heat). | `rated_kg_h` 0.3, `power_w` 30, `target_humidity`, `hysteresis_pct` 2 |
| `room_fan` (`ceiling_fan`) | `fan.*` (percentage), `switch.*` | Motor heat `power_w` x share. While it runs the room's radiators deliver `radiator_boost` x their output (the extra all convective, so the radiator also cools down faster after a run) and the air-to-mass coupling grows by `mixing_boost`. No cooling of the air: the zone has no stratification or perceived temperature. | `speed_count` 3, `power_w` 40, `radiator_boost` 1.3, `mixing_boost` 0.1 |

Share = percentage / 100 on `fan.*` entities with speeds, else 1. `target_humidity` is the
device's own hygrostat (null = runs whenever it is on); it reads the true room RH plus
`rh_offset`. `humidifier.*` entities accept `humidifier.turn_on/off` and `set_humidity`
(`min_humidity`..`max_humidity`, 30-80), report `action` (drying/humidifying/idle/off) and
`current_humidity`; `fan.*` accept `fan.turn_on` (with `percentage`), `turn_off`,
`set_percentage` (0 = off); `switch.*` accept `turn_on/off` and show `current_power_w`.
Unsupported services are rejected and logged like climate commands. `device.manual` with
`state: "on"|"off"`, `percentage` or `target_humidity` changes an appliance without a command
(quote `"on"`/`"off"` or use true/false; both work), `entity.unavailable` and
`sim.param` (`device.<entity_id>.<param>`) work as for climate devices. Ground truth goes to
the samples under `appliances` only if the scenario has any; the observer adds their HA state.

Solar sensors are room sensors with the key `solar` or `solar_<suffix>` (several per room).
`windows:` picks window indices (default all, area-weighted). `position: inside` (default)
measures behind the glass (`transmittance` 0.75) and the room's covers, `outside` the
irradiance on the window plane in front of the cover. `unit`: `W/m²` (default, device class
irradiance), `lx` (illuminance, `lux_per_w_m2` 120, saturates at `max_value`, default 65535)
or `%` (no device class, `full_scale_w_m2` 1000 = 100 %). Noise is relative (`noise_rel`
0.02), reporting as for the other sensors (`report`, `resolution`). Reported values go to the
samples under `solar_sensors`.

Appliance metrics (`appliance.*`): `commands`, `commands_per_hour`, `redundant_commands`,
`rejected_commands`, `manual_switches` (`device.manual` actions), `power_ons`, `on_h`, `starts`,
`run_h`, `shortest_run_min`, `longest_run_min` (running = actually working), `electric_kwh`,
`heat_kwh`, `moisture_removed_kg`, `moisture_added_kg`. Solar sensor metrics (`sensor.*`):
`max`, `mean` and `sun_h` (while above 0), `saturated_h` (at `max_value`).

Not modelled: water tank full, defrost of dehumidifiers in cold rooms, condensation on cold
surfaces (RH can pass 100 % in the zone when moisture keeps coming), backdraft through a
stopped exhaust fan, perceived temperature under a fan, indoor light for lux sensors.

## Realism defaults

Defaults follow typical installations; scenarios switch them off where a test needs a
clean signal (with a comment why).

| Default | Where | Switch |
|---|---|---|
| Weather-compensated supply: straight heating curve from `supply_foot_c` (25 °C, underfloor 24) at +20 °C to `supply_temp_c` at `design_outdoor_c` | `generic_trv`, `generic_boiler`, `ufh_zone` params | `heating_curve: false` = fixed `supply_temp_c` |
| Boiler behind a room thermostat (`supply_control: thermostat`): reads the air of its room, calls below its setpoint (`hysteresis_k`), supply from `supply_min_c` to `supply_temp_c` by the gap to its setpoint (`modulation_band_k`, 0 = on/off); condensing gain `efficiency_per_k` | profile `boiler_thermostat` | |
| Radiator output ∝ excess temperature^1.3 (EN 442), rated output unchanged at the design point | `generic_trv` | `radiator_exponent` |
| Forecasts drift from the weather with lead time (temperature ~1.4 K RMS on day 1, ~1.8 K on day 2; cloud cover ±15-20 %), the next hour is almost exact | `weather:` spec | `forecast_error: false` (perfect), or a dict with `temp_c`, `temp_c_per_day`, `cloud_pct`, `cloud_pct_per_day`, `ramp_h` |
| Air-source units frost up while heating in humid air between -20 and +6 °C and defrost for `defrost_s` (300 s, no heat) after at least `defrost_interval_s` (2700 s); `hvac_action` meanwhile is `defrost_action` (`heating`) | `generic_split_ac`, `ecobee` | `defrost_interval_s: 0` |
| ECO/quiet modes cap a split AC's output | `generic_split_ac` | `max_output` (1.0 = off) |
| Zigbee sensor reporting in 0.2 K steps | profile `sonoff_snzb02d` (opt-in) | |
| TRV valve flow linear in the valve position | `generic_trv` | `valve_flow_exponent` (< 1 = concave, low valve authority), `valve_dead_zone` (no flow below it) |
| Direct valve control: `number.<trv object_id>_valve_opening_degree` / `_valve_closing_degree` (0-100 %, default 100 = the TRV's own control; open position = opening, closed position = 100 - closing, also in `off`) | capability `valve_numbers` (`sonoff_trvzb`) | metrics `device.valve_travel_per_day` (full strokes), `device.valve_commands_per_hour` |
| Battery: `battery_pct` on a climate device adds `sensor.<object_id>_battery` (device class battery, %, on the device like Zigbee2MQTT, unavailable with the device); lower it with `sim.param` (`device.<entity_id>.battery_pct`), a dead device with `entity.unavailable` (#229) | any climate device | default none |
| Thermostat that falls back to its previous setpoint `delay_s` after being switched on from off (tado X over Matter) | quirk `mode_switch_restores_setpoint`, profile `tado_x_matter` | metric `device.setpoint_lost_h` (heating, RoomMind's setpoint above the room, the device's not) |
| Netatmo valve through HA's `netatmo` integration: `heat` = boost preset (setpoint at max_temp, applied `delay_s` after the call, so after the setpoint sent behind it), a setpoint = manual mode shown as `auto`; the entity is registered under platform `netatmo` (capability `integration`) | quirk `heat_mode_boost`, profile `netatmo_valve` (#562) | metric `device.at_max_h` |
| Eurotronic Spirit Zigbee through deCONZ: `heat` = boost (setpoint 30, back in `auto` after `for_s` or with the next setpoint), `auto` = plain heating, setpoints above 30 dropped while `max_temp` says 35; the model is in the device registry (capability `device_model`) | quirks `heat_flag_boost`, `reject_values` (`max`), profile `eurotronic_spzb0001` (#687, #688) | metrics `device.commands_per_hour`, `device.redundant_commands` |
| Integration that shows a written setpoint as sent while the TRV keeps it on its own grid and reports that `report_after_s` later; no `target_temp_step` (`target_temp_step: null`) | quirk `write_cache`, profile `sonoff_trvzb_zha` | |
| Push integration that writes the HA state only when state or attributes change, so a refused call leaves `last_reported` where it was (with `no_state_feedback` `current_temperature: false` the entity stays silent while nothing changes); `reject_values` `validation: true` raises `ServiceValidationError` instead of `HomeAssistantError` | quirk `report_on_change` (#628) | |
| Thermostat that takes only a target range; HA rejects a single `temperature` for it in every mode | capability `range_only` (#714) | |
| Entity after a restart of HA: `unavailable_s` unavailable, then up to `unknown_s` unknown without values (MQTT until the first message; a very large `unknown_s` = never reports a state) | quirk `late_first_state` (#715) | |
| Valve degree writes that never reach the TRV between `after_s` and `after_s + for_s` after HA start, while the call succeeds and the number entities keep the old degrees (Zigbee2MQTT behind a dead router, #640) | quirk `lost_valve_writes` | |

The heating curve was checked against a real radiator room in October (rate 20-30 min into a
run 0.75-0.8 K/h, real 0.78-0.92; before: 1.8-2.0). Forecast error sizes, defrost timing and
`defrost_action` are assumptions, not fitted. Runs before these defaults (2f43c4c heating,
829f34e forecasts, ea185c0 AC heating) are no valid "before" for runs after them; re-run with
`--roommind-src`.

## Extending

- **New device**: a YAML file in `profiles/devices/` (`extends:` an existing one,
  override `capabilities`, `params`, `quirks`).
- **New quirk**: a class in `roommind_sim/devices/quirks.py` with `@register("name")`
  and the hooks `before_command`, `after_command`, `on_step`, `transform_attributes`,
  `state_override`.
- **New action**: `World.apply_action` (house) or `ha_component/simhome/actions.py` (HA).
- **New invariant**: a function in `roommind_sim/analysis/invariants.py`, added to `INVARIANTS`.

## Importing a reporter's setup

`sim import` reads a RoomMind diagnostics export (schema v2 adds device
capabilities, referenced entity states, schedule blocks, the full EKF state and 48 h of
history; older exports work with more assumptions) and writes a scenario to
`$ROOMMIND_SIM_HOME/imports/<name>/`, never into the repository.

- `--mode closed` starts at the export time with the reporter's temperatures, EKF state
  and history, then simulates on. Use it to check a fix against the reporter's setup.
- `--mode replay` replays the recorded room and outdoor temperatures exactly over the
  history period; devices are simulated but cannot change the room. Use it to reproduce
  a decision bug with identical inputs.

Everything the export does not contain (window orientation, device behaviour, presence
plans) is guessed and listed under `assumptions:` in the generated scenario.

## Reproducibility

A batch run is deterministic: the same scenario, `seed` and code give identical
timelines (commands, samples, observer) and therefore identical metrics, so a
before/after comparison shows only the effect of the change. `sim compare A B --timeline`
checks this and prints the first differing record (exit 1); `tests/test_determinism.py`
runs one simulated day twice.

- HA staggers its update coordinators and time trackers by a random 0.05–0.5 s
  (`random.randint`). `boot.seed_randint` derives these draws from the scenario `seed`,
  one generator per calling module. `--set seed=N` changes them together with weather
  and sensor noise, which is the way to look at the spread on purpose.
- Samples and timeline actions first step the physics to the current instant. asyncio
  orders timers due at the same instant by heap shape, so otherwise a sample saw the
  previous physics step on some runs and the current one on others.
- An in-run `ha.restart` in turbo resumes after a fixed 5 s of virtual downtime
  (`boot.RESTART_DOWNTIME_S`); the shutdown runs in real time and used to shift
  everything after the restart by a few milliseconds. A shutdown that takes longer
  prints a warning and stays unreproducible.
- Not reproducible: live instances in scaled or real time, the shutdown after the end of
  a batch run (real time, ignored by the check) and runs with `--recorder` (not checked).
  Changed RoomMind code may reorder other timers due at the same instant; that is part of
  its effect, not noise.

## Limits

- The simulation reproduces what is known about devices; it cannot discover unknown
  firmware behaviour.
- Physics parameters of imported setups are fitted to the learned EKF loss rate, not
  measured.
- In scaled mode the browser's own clock differs from the simulated one; `sim shot`
  aligns it, a phone looking at a live instance does not.
- Live instances accept anyone on the local /24 network without a password. They contain
  only simulated devices; stop them with `sim down`.

## Housekeeping

- Live instances stop by themselves after `--ttl` (default 2 h): via systemd
  `RuntimeMaxSec` and, independently, a real-time alarm inside the process.
- Batch runs abort after `--max-real` (default 2 h) or when the simulated clock stops
  moving for 5 minutes.
- After every batch run, finished runs older than 3 days are deleted, then the oldest
  finished runs while all runs exceed 2 GB; screenshots older than 3 days go too. The newest
  run of each setup stays for 30 days, for reuse.
  Running runs and runs younger than 6 hours are never touched.

## CPU cap

Every batch run keeps one core busy, so several agents running suites at once can
saturate the machine. If a systemd slice `roommind-heavy.slice` exists (name via
`ROOMMIND_CPU_SLICE`), `bin/sim` and `dev/check` re-run themselves in it as root, and
live instances are started in it; all of them then share the slice's `CPUQuota`.
Runs only get slower, batch results stay the same (see Reproducibility). Without the
slice nothing changes.

```ini
# /etc/systemd/system/roommind-heavy.slice, then systemctl daemon-reload
[Slice]
CPUQuota=400%
```

## Tests

```bash
$ROOMMIND_SIM_HOME/venvs/ha-2026.10.0/bin/python -m pytest dev/sim/tests -q
```
