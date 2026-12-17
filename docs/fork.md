# RoomMind Hybrid – fork documentation

RoomMind Hybrid is a fork of [snazzybean/roommind](https://github.com/snazzybean/roommind)
that adds a **Hybrid Master** layer: it raises a master thermostat (e.g. a Tado that a Quatt
CiC listens to) step by step when TRVs in other rooms ask for heat, keeps the TRVs in the
master's own room in line, and can let the gas boiler help when that is cheaper than the heat
pump. The fork is built so that it **stays mergeable with upstream** and so that others can
build on it.

This file is the single place for how the fork is put together. Update it in the same commit
as the code it describes.

- Module map of the Python layer: [`custom_components/roommind/hybrid_master/README.md`](../custom_components/roommind/hybrid_master/README.md)
- Hook check: [`scripts/check_fork_hooks.py`](../scripts/check_fork_hooks.py)
- Fork CI: [`.github/workflows/fork-checks.yml`](../.github/workflows/fork-checks.yml)

## 1. Integration rules

Everything added to the fork follows these rules, so that an upstream merge stays a small,
predictable job.

1. **Fork code lives in fork-owned files.** Python under `custom_components/roommind/hybrid_master/`,
   frontend in new files (`rs-settings-hybrid.ts`, `utils/hybrid-master.ts`, `utils/panel-path.ts`,
   `locales/nl.json`), tests under `tests/hybrid_master/`, `tests/_fork_domain.py` and
   `frontend/src/utils/*.test.ts` next to the fork utils.
2. **Upstream files get hooks, not logic.** A hook is an import, a registration or a one-line
   call into fork code. Mark it with a `Fork extension` comment where the language allows it.
3. **Every hook is listed** in the [touch points](#2-touch-points) table below **and** in
   `HOOKS` in `scripts/check_fork_hooks.py`. A hook that is in neither will get lost in a merge.
4. **The domain is written in two places only:** `DOMAIN` in `const.py` and `domain` in
   `manifest.json`. Everything else derives it (section 3). The hook check fails on a repeated
   domain or a fixed `/roommind…` panel path in the frontend.
5. **Reuse upstream mechanisms** instead of adding parallel ones: settings go through
   `roommind/settings/save` (validated by `hybrid_master/schema.py`), the settings page uses
   upstream's category list, `numberRow`, `rs-list-row` and `rs-segmented`.
6. **Texts:** new keys are only *added* to `locales/en.json` (all under `hybrid.*` or
   `settings.*hybrid*`); other upstream locales are left alone and fall back to English. Dutch
   texts live in the fork-owned `locales/nl.json`.
7. **Built frontend bundles are never committed.** `custom_components/roommind/frontend/*.js`
   is in upstream's `.gitignore`; bundles come from `npm run build` locally or from a release
   (section 4).
8. **Safety:** every action that writes to a device supports dry-run (`hybrid_master.dry_run`)
   and logs target, value and previous value.
9. **One controller per device:** Hybrid Master *writes* the master thermostat and the
   master-zone TRVs; a RoomMind room may not drive them as well. The backend refuses both
   directions (`hybrid_master/conflicts.py`), the room's device list does not offer them.
   Demand-group TRVs are only *read* and stay normal room devices. Circulation TRVs may be room
   devices as well: while Hybrid Master holds one open, the coordinator leaves it out of the
   room's control (like a valve-protection cycle), afterwards RoomMind takes it back.

## 2. Touch points

Upstream files the fork changes. `scripts/check_fork_hooks.py` checks each of them.

| Upstream file | What the fork changes | Why |
|---|---|---|
| `custom_components/roommind/const.py` | `DOMAIN = "roommind_hybrid"` | Own domain (section 3) |
| `custom_components/roommind/manifest.json` | `domain`, `name` | Same |
| `custom_components/roommind/__init__.py` | Card/panel URLs `f"/{DOMAIN}/…"`, `frontend_url_path=DOMAIN`, sidebar title by domain, `async_remove_panel(hass, DOMAIN)`; `await coordinator._hybrid_master.async_shutdown()` on unload | Works under any domain; upstream had `"roommind"` fixed. Unload hands circulation TRVs back and puts a raised master on its basis |
| `custom_components/roommind/coordinator.py` | Hybrid Master imports, `self._hybrid_master = HybridMasterManager(hass)`, `async_run_cycle(settings.get("hybrid_master"), now=dt_util.now(), rooms=rooms, room_states=room_states, outdoor_heating_max=_heating_max(settings))` and `ensure_hybrid_master_sensors(self)` each cycle; `await self._hybrid_master.async_prepare(settings.get("hybrid_master"))` before the room loop (both never raise: an error skips the Hybrid Master part of the cycle, the rooms carry on); `cycling_eids \|= self._hybrid_master.held_valves() & …` in the room processing; history in `f".storage/{DOMAIN}_history"` | Runs the layer with the rooms' demand, keeps RoomMind off held circulation TRVs (state loaded before the rooms run, also right after a restart), adds its sensors once; own history folder |
| `custom_components/roommind/websocket_api.py` | Imports; `"hybrid_master"` in `_SETTINGS_SAVE_FIELDS` and the save schema; `normalize_hybrid_master_settings(..., rooms=..., is_own=lambda eid: _is_roommind_entity(hass, eid))` in `websocket_save_settings`; `room_conflict_message(...)` in `websocket_save_room`; `async_register_hybrid_master_commands(hass)` | Saves the settings page, status and insights commands, one controller per device; RoomMind's own entities recognised by the entity registry, not by name |
| `frontend/src/roommind-panel.ts` | Tab links, `_navigate`, `_navigateBack` use `panelUrl()` | Works under any domain |
| `frontend/src/components/rs-settings.ts` | Category links via `panelUrl()`; import, `hybrid_master` entry in `SETTINGS`, `_hybridMaster` state, render case (with `.rooms`), summary case, `setHybridSettings(...)` in `_adopt` | Same; settings page wiring; room pages see changes |
| `frontend/src/components/rs-device-section.ts` | `loadHybridWritten()` in `connectedCallback`; Hybrid Master devices left out of suggestions and picker; note `hybrid.room_devices_note` | One controller per device |
| `frontend/src/components/dashboard/rs-room-card.ts`, `rs-presence-section.ts`, `settings/rs-settings-learning.ts`, `settings/rs-settings-notifications.ts` | Links via `panelUrl()` | Works under any domain |
| `frontend/src/card/roommind-room-card.ts` | Room link via `panelBaseFromHass(this.hass)` | The dashboard card finds the panel's path in `hass.panels` |
| `frontend/src/components/rs-analytics.ts` | Import and `<rs-analytics-hybrid>` below the room charts | Hybrid Master card in Analytics |
| `frontend/src/utils/chart-builder.ts` | `export const escapeHtml`; unit, price unit and series name escaped in the tooltip markup | Security: an entity name with HTML ran as markup in the chart tooltip (also an upstream issue, worth a pull request) |
| `frontend/src/components/settings/settings-categories.ts` | `"hybrid"` category id and entry | Settings page entry |
| `frontend/src/types/index.ts` | `HybridMaster*` types, `GlobalSettings.hybrid_master` | Types |
| `frontend/src/utils/localize.ts` | `nl` import and registration | Dutch texts |
| `frontend/src/locales/en.json` | Added `hybrid.*` keys | English texts |
| `tests/conftest.py` | `from . import _fork_domain` as first import | Upstream tests run as `roommind` (section 3) |
| `tests/test_websocket_api.py` | Registered command count 13 → 15 (Hybrid Master status and insights); two `hybrid_master` save tests | Tests |

Several of these (the fixed `"roommind"` in `__init__.py`, the history path, the frontend
links) are generic improvements. Offering them upstream as a pull request would remove them
from this table.

## 3. The domain

The fork uses `roommind_hybrid` so it does not get in the way of upstream RoomMind and you can
switch back. Possible later: back to `roommind`.

**Switching the domain** takes two lines: `DOMAIN` in `const.py` and `domain` in
`manifest.json` (plus the folder name on Home Assistant, below). Panel URL, card URL, panel
path, settings store (`.storage/<domain>`) and history folder (`.storage/<domain>_history`)
follow automatically. A new domain starts with empty settings and history: copy
`.storage/<old>` to `.storage/<new>` and change its `"key"` field if you want to keep them.

**Folder on Home Assistant:** `<config>/custom_components/<domain>/`. Home Assistant expects
the folder name to match the domain.

**Beside upstream RoomMind:** both can be *installed* at the same time, but only one may be
*active*. They register the same WebSocket commands (`roommind/…`) and the same panel element
(`roommind-panel`), so with both loaded one panel talks to the other's backend. To switch:
disable the other integration (Settings → Devices & services → ⋮ → Disable) and restart Home
Assistant. Mold notifications also share their IDs.

**Tests:** upstream's tests write `"roommind"` literally in about 45 files.
`tests/_fork_domain.py` loads `const.py` with `DOMAIN = "roommind"` before anything imports the
integration, so the whole upstream suite runs unchanged. The fork's own domain setup is checked
by `scripts/check_fork_hooks.py` instead.

**Upstream CI check that needs domain = folder name:** `hassfest` in `ci.yml` fails while the
domain is `roommind_hybrid` and the folder in the repository is `custom_components/roommind`.
Renaming the folder would move every file and make each upstream merge much harder, so the fork
accepts this red check. With domain `roommind` it passes.

**HACS validation** checks the GitHub repository itself: Issues must be enabled
(*Settings → General → Features → Issues*) and the repository needs topics (*About* ⚙ on the
repository page, e.g. `home-assistant`, `hacs`, `homeassistant-integration`). A fork starts
with Issues off and no topics.

## 4. Build and deploy

### Release (recommended)

Upstream's `.github/workflows/release.yml` works unchanged on the fork: publishing a GitHub
Release builds the frontend and attaches `roommind.zip`, the complete integration **including
the built bundles**.

1. `VERSION` in `const.py` must equal `version` in `manifest.json` (the hook check enforces
   this).
2. On GitHub: *Releases → Draft a new release → Choose a tag*, type a new tag such as
   `v2.1.0-hybrid.1` (upstream version + fork counter), target `main`, *Generate release notes*,
   *Publish release*. Mark it *pre-release* while testing.
3. The *Release* workflow runs (Actions tab, ~1 minute) and adds `roommind.zip` to the release.
4. On Home Assistant: empty `<config>/custom_components/roommind_hybrid/`, unpack `roommind.zip`
   into it, restart Home Assistant, hard-refresh the browser.

Requires GitHub Actions to be enabled on the fork (*Actions* tab; forks start with workflows
disabled).

### Local test build

```bash
cd frontend
npm ci            # once, or after package-lock.json changed
npm run build     # writes custom_components/roommind/frontend/roommind-{panel,card}.js
```

Copy the whole `custom_components/roommind/` folder to `<config>/custom_components/roommind_hybrid/`.
Python or WebSocket schema changes need a restart; frontend-only changes a hard refresh.

Upstream's `deploy.sh` (build + copy over SSH) deploys to `custom_components/roommind` and turns
off SSH host key checking; it is not used for the fork.

## 5. Merging upstream

```bash
git remote add upstream https://github.com/snazzybean/roommind.git   # once
git fetch upstream
git checkout -b sync/upstream-<version> main
git merge upstream/main
```

Expected conflicts and how to resolve them:

| File | Resolution |
|---|---|
| `const.py` (`DOMAIN`, `VERSION`) | Keep the fork's `DOMAIN`, take upstream's `VERSION` |
| `manifest.json` | Keep fork `domain`/`name`, take upstream's `version` |
| Any file in the touch points table | Keep upstream's change **and** the fork hook |

Before merging the branch into `main`:

```bash
python scripts/check_fork_hooks.py     # hooks, domain/version aligned, no fixed names, no markers
pytest tests/ --cov=custom_components/roommind --cov-fail-under=95
ruff check custom_components tests scripts && mypy custom_components/roommind/
cd frontend && npm ci && npx tsc --noEmit && npm run lint && npm test && npm run build
```

Merge the sync branch with a **merge commit**, never squash: the merge commit records which
upstream commits are already in the fork, so the next sync only brings the new ones.

If upstream changed something the layer depends on (coordinator cycle, settings save, the
settings page structure), fix the hook, update the touch points table and `HOOKS`, and note it
in the changelog below.

## 6. Working on the fork (git workflow)

- `main` is what runs at home and what releases are made from.
- Changes go on a branch (`hybrid/<topic>`, `sync/upstream-<version>`), as a pull request into
  `main`, so CI runs before anything lands on `main`.
- One topic per commit, message says what and why.
- Releases are tagged from `main` (section 4).

## 6a. Hybrid Master behaviour

- **Demand from RoomMind rooms** (`room_demand.py`, on by default): a room that RoomMind heats
  through its TRVs this cycle (commanded mode heating, TRVs among the active heat sources,
  heating power ≥ *Minimum heating power*, default 10 %) asks for heat, also when RoomMind's MPC
  heats ahead of time. The highest heating target of those rooms counts as the highest room
  target. The TRVs of every room evaluated this way skip the threshold rule below: RoomMind writes
  them a proportional setpoint up to their maximum, which the threshold rule would read wrongly
  (ignored above *Maximum room target*, missed at low power). Only while RoomMind's climate
  control is on (in evaluation mode every room is idle, so the threshold rule applies) and for
  rooms not switched off on the settings page. A room heated by its AC alone does not count.
- **Demand (threshold rule):** a TRV in a demand group that no RoomMind room covers asks for heat
  when `current <= setpoint - threshold`. TRVs that are unavailable, report no temperature, or
  have a setpoint above *Maximum room target* (boost / fully open, e.g. 35 °C) are ignored.
- **Basis:** the master's own setpoint (schedule or manual). Setpoints Hybrid Master wrote are
  remembered, so a slow cloud thermostat reporting them late is never taken for a new basis.
- **Target mode**
  - *Basis + step*: basis + step (0.5, or the boost step after the frost/winter delay).
  - *Measured + step*: temperature measured by the master + step, rounded to 0.5 °C, capped by
    *Maximum master setpoint* and basis + *Maximum raise above basis*, never below basis.
    Ratchet: it rises freely and only drops once it is more than step + 0.5 °C above the
    measurement. Equivalent to the template
    `min(measured + step, cap)` rounded to 0.5 with that hysteresis.
- **Stop:** when demand stops the raised target is held for the stop delay, then (with *Back to
  basis when demand stops*) the master returns to its basis and the master-zone TRVs follow.
- **Away** (presence off for the away delay): back to basis.
- **Dry-run** evaluates and logs even while RoomMind's climate control is off.
- **Minimum time between changes** (default 5 min): a raised target changes at most that often;
  the first raise and going back to basis are immediate. Applies in dry-run too.
- **Paced writes** (`write_guard.py`): a setpoint sent to the master or a master-zone TRV is
  not sent again while the device does not show it yet, for 3 min, then after a doubling wait
  (up to 30 min); a different value goes out at once. Writes carry RoomMind's context. Master
  writes are counted per day (status: *Master writes today*); *Maximum master writes per day*
  (default 0 = no limit) holds raises back once reached, a return to basis always goes out.
  The count starts again after a restart.
- **Back to basis while not steering:** when Hybrid Master is switched off, RoomMind's climate
  control goes off, `circulation_required` applies or the integration is unloaded, a master
  this layer raised is put back on its basis (once it shows it, the escalation is cleared).
  Never in dry-run.
- **Another controller:** a master-zone TRV that changes away from what Hybrid Master set,
  not by a person (`context.user_id`) and not by RoomMind, counts as a write by another
  controller (an old automation): logged as a warning, shown on the settings page
  (`foreign_writes`, `other_controller`), forgotten after 24 h without one.
  Since hybrid.3 this is read from the service calls themselves (`call_service` events for
  `climate` without RoomMind's context and without a person), so a TRV that rounds or limits a
  value is no longer mistaken for another controller. A person changing the master stops the
  return to basis for that escalation.
- **Write guard gives up:** a value a device never shows is sent at most 5 times, then left
  alone for 6 hours (`not_accepting` on the settings page); the wait between resends no longer
  grows without bound (it overflowed after about 40 tries and stopped the whole integration).
- **Room quorum:** *Minimum rooms* (default 1) and *Minimum total heating power* (sum of % of
  the asking rooms, default 0 = off): rooms only raise the master together. Below it the status
  says so (`rooms_below_quorum`).
- **Restarts:** basis, written setpoints and timers are kept in
  `.storage/<domain>_hybrid_master_state` (`persistence.py`), so a restart while raised does not
  turn the raised setpoint into the basis.
- **Sensors:** `sensor.<domain>_hybrid_master_target`, `_basis`, `_status` (reason; details as
  attributes) and `_demand`, added once from the coordinator via RoomMind's dynamic entity
  callback (no change to `sensor.py`), unavailable while Hybrid Master is off. Recorded by Home
  Assistant like any sensor.
- **Circulation (heat pump modes):** at least *Minimum open radiators* (default 2) stay open
  for flow. A TRV counts as open with `hvac_action: heating` (without `hvac_action`: setpoint
  above room temperature). When fewer of the demand-group, master-zone and circulation TRVs are
  open for the open delay, circulation TRVs are set to their `max_temp` (30 °C if unknown), in
  list order, until the minimum is reached; they are left out of the demand evaluation, so they
  do not start the heat source. When enough other radiators have been open for the close delay
  they get their own setpoint (and mode) back, the last one opened first. A held TRV that goes
  unavailable or is changed by someone else is replaced at once; a setpoint changed by someone
  else is not restored. Switching Hybrid Master off, boiler-only mode or RoomMind's climate
  control off (live) hands them back at once. Kept across restarts; open time per day in
  `sensor.<domain>_hybrid_master_circulation`. Circulation TRVs may also be in a demand group
  or be a RoomMind room device, not the master or a master-zone TRV.
  **Only while heating** (default on): held only while the heat source heats or is about to
  (master `hvac_action: heating`, Hybrid Master raising, Quatt mode 1-4; pump modes 95-98 only
  while the flow sensor is missing or below *Minimum flow*);
  otherwise handed back after the close delay, and opened at once (no open delay) when heating
  starts. Without any of these signals the old behaviour applies. **Coldest rooms first**
  (default on): circulation TRVs of RoomMind rooms are ordered by target minus room
  temperature; a held one whose room is 1 K above target is swapped for one at least 0.5 K
  colder, at most every 30 min. **Open to** (default: the TRV's maximum) sets the open setpoint.
  **Required** with a heat pump: without circulation TRVs Hybrid Master does not steer live
  (reason `circulation_required`; dry-run still evaluates).
- **Circulation TRV in a RoomMind room:** while held open the coordinator adds it to the room's
  excluded devices (as for a valve-protection cycle), so RoomMind does not write it; Hybrid
  Master's writes carry RoomMind's context, so the device setpoint tracker never takes them for
  a manual override. When released nothing is restored: RoomMind writes the room's own setpoint
  (schedule) the next cycle. A circulation TRV outside RoomMind keeps its own schedule (TRV,
  HA schedule or automation) and gets back the setpoint it had.
- **Flow check** (Quatt with a flow sensor, *Minimum flow*, default 0 = off): while the heat pump
  runs (Quatt mode 2/3) and the measured flow is below the minimum, one more radiator than
  *Minimum open radiators* is kept open. Compared in the unit of the Quatt flow sensor.
- **Quatt (`heat_source.py`):** with driver *Quatt CiC* and the Quatt integration
  (marcoboers/home-assistant-quatt, domain `quatt`) installed, its entities are found
  automatically in the entity registry (by the key at the end of the unique_id, checked every
  10 min). Used for:
  - status info on the settings page (mode, supply/return, flow, heat pump and boiler power,
    COP) and lines in the Analytics chart (supply/return in °C, power in W on a second axis);
  - fallback when these fields are empty: outdoor temperature, COP, electricity and gas price;
  - *Boiler only* is disabled on the settings page while a Quatt is linked;
  - **heat loss of the house** in W/K: heat delivered (heat pump + boiler) ÷ kelvin-hours
    (average temperature of the RoomMind rooms with radiator valves − outdoor; the master's
    measured temperature when there are none) per day; today's running value and yesterday's
    value in `sensor.<domain>_hybrid_master_heat_loss` and on the settings page. Needs at least
    24 K·h per day; gaps over 15 min are not counted.
  - **daily figures**, kept 90 days in `.storage/<domain>_hybrid_master_state`: heat pump,
    boiler and electric energy (kWh), daily COP, boiler share, heat pump starts and average run
    time, average outdoor, indoor and supply temperature (supply only while the heat pump runs
    alone, mode 2), degree hours, run hours and boiler kWh per hour of the day. A Quatt outage
    is not counted as a heat pump start. Yesterday's figures are on the settings page
    and in the attribute `heat_day_yesterday`; Analytics shows the last 30 days (heat pump and
    boiler kWh stacked, heat loss W/K as a line).
  - **health notes** (heuristics, per day): `short_cycling` (≥ 6 starts with an average run
    under 15 min), `supply_high` (average supply temperature while the heat pump runs more than
    5 K above a low-temperature heating curve: 30 °C at 15 °C outdoor, +0.8 K per K colder), `low_carnot`
    (the day's COP below 35 % of the Carnot COP between outdoor − 6 K and supply + 2 K;
    typical 45–55 %, HeatpumpMonitor's convention). The live value is `carnot_pct` in the
    Quatt reading while the heat pump runs.
  Still set by hand: master thermostat, TRVs, heat pump capacity, system mode.
- **Analytics:** while Hybrid Master is on, the Analytics tab shows a card with the master's real
  setpoint and measured temperature, Hybrid Master's target and basis, and an optional
  *Compare with* entity, from Home Assistant's history. Below: the per-day chart for the
  selected period (heat from heat pump and boiler, electricity, heat loss W/K, water on its own
  axis) and **Where to save energy** (`insights.py`, command `roommind/hybrid_master/insights`,
  read-only): at most six tips from the last 14 days — the room that decides the water
  temperature (valve fully open, still below target) and what a larger radiator would gain,
  a heating curve that can go lower, when and why the boiler helps and what it cost (night
  setback), short cycling, heating with a window open, overshoot, what one degree cooler saves
  per week with the weather-corrected trend, and a hint for RoomMind's flow sensor. The backend
  sends ids and numbers only; texts are in the locales.
- **Radiators (optional):** per TRV of a RoomMind room the radiator type (11/21/22/33,
  convector, floor heating) and size, or the datasheet output at 75/65/20 °C
  (`radiators.py`, EN 442 with exponent 1.3/1.4/1.1). Used only by the insights.

## 7. CI on the fork

- **CI** (`ci.yml`, upstream): full test suite with 95 % coverage, ruff, mypy, frontend type
  check/lint/tests. Passes on the fork, except `hassfest` (domain ≠ folder) and, until Issues
  and topics are set, `HACS validation` (section 3).
- **Fork checks** (`fork-checks.yml`): hook check and a full frontend build.
- **Release** (`release.yml`, upstream): produces `roommind.zip`.
- Upstream's project-maintenance workflows (`mutation.yml`, `release-feedback.yml`,
  `stale-issues.yml`, issue/discussion bots, dependabot auto-merge) are not needed on the fork:
  disable them under *Actions → <workflow> → ⋯ → Disable workflow* rather than editing them, so
  they do not become touch points.

## 8. Known issues

- **Coverage of the Hybrid Master core:** `escalation.py` 80 %, `demand.py` 88 %,
  `master_sync.py` 72 %, `schema.py`/`conflicts.py` 100 %.
- **hassfest** fails while the domain differs from the folder name (section 3).
- **Side by side with upstream** only one may be active (section 3).
- **Upstream, not changed in the fork** (low risk, worth an upstream issue): the compressor
  master's domain is checked only when saving; a manual override duration has no upper bound.
- **CI hardening (upstream workflows):** the PR workflow runs with write rights on the token,
  actions are pinned by tag rather than commit SHA, and `release.yml` puts the tag name into a
  shell line. Not exploitable on this fork (only the owner pushes), but worth a pull request.

## 9. Backlog and roadmap

Agreed next steps, in this order.

1. **Woonkamer as RoomMind room.** The master-zone TRVs become devices of the living-room room
   (proportional valve control on the room target); Hybrid Master only drives the master
   thermostat. *Master-zone TRVs* stays for setups without a RoomMind room there.
2. **Economic gas boost stays** for setups without a Quatt CiC (OpenQuatt, generic). With a CiC
   leave it off: the CiC already chooses heat pump or boiler on price.
3. **Offer generic fixes upstream** (fixed `/roommind` links, `async_remove_panel`, history path)
   as a pull request to snazzybean/roommind; each one taken over removes a touch point.
4. **Simpler release flow:** git on the own computer (or GitHub Desktop) instead of
   bundle → Codespace; direct pushes once a GitHub account can be linked.
5. **Heat source data, remaining:** mappings for `openquatt` and `generic` (the Quatt CiC
   part, flow check, daily figures and health notes are done, section 6a); gas use in m³ once
   a gas meter entity can be linked.
6. **AC as auxiliary heat source** (from the current "airco automatisch verwarmen/koelen"
   automation, see below). The "central heat is on gas now" signal can use Quatt mode 3/4 from
   `heat_source.py`.

### AC: current automation versus RoomMind

The upstairs AC heats or cools automatically: start below/above a threshold, only between
06:00 and 00:00 and while someone is home, heating only outside summer and only while the Quatt
is in supervisory mode 3/4 (gas would be used), cooling only outside winter; stop 2 °C above
(heating) or 1 °C below (cooling) the threshold after 20 minutes; window/door open 5 min → ask
on the phone, 15 min → off with a cool-down timer; hard stop at midnight and when everybody
leaves; heating target = the highest upstairs TRV setpoint (min. 20 °C).

| Part of the automation | RoomMind today | Gap |
|---|---|---|
| Heat/cool on temperature, separate thresholds | Room with the AC as device, separate heat/cool targets in auto mode, MPC with pre-heat/pre-cool | – |
| 06:00–00:00 only, hard stop at midnight | Schedule with an off/eco block at night | – |
| Only while someone is home | Presence per room | – |
| Window/door 15 min → off, timer before restart | Window/door pause with open/close delays | Cool-down after a stop: covered by the close delay |
| Ask on the phone after 5 min | – | Actionable notification: better kept as a small HA automation on RoomMind's window/room sensors |
| Not in summer (heat) / winter (cool) | Separate targets; season handled by targets | Optional season gate per room |
| Electricity price below €0.40 | Price shift of the target; heat source by price for rooms with radiators on gas and an AC | – |
| **Heat with the AC only while the central system would burn gas** (Quatt mode 3/4) | Heat source selection per room uses temperature gap and outdoor temperature | **Hybrid Master signal "central heat is on gas now"** that the heat source selection uses: AC first while gas would be burnt, radiators via the heat pump otherwise |
| **One AC heats several TRV rooms** (target = highest upstairs TRV setpoint) | An AC belongs to one room | **AC zone:** an AC that serves several rooms, its target from the rooms it serves; those rooms' TRVs stay closed while the AC carries them |
| Stop notification with duration | – | HA automation on RoomMind's room sensors, or a RoomMind notification option |

Proposed order: first move the AC into a RoomMind room (schedule, presence, windows,
separate targets) and keep the phone question as a small automation; then the two fork
features in bold.

## 10. Changelog (fork)

### 2026-12-17 – Security review, fixes, energy-saving insights, radiators (hybrid.3)
- Upstream efbc3838 merged (Netatmo heat mode; no effect on this setup).
- Fixed, from a full review: the write guard overflowed after about 40 resends and stopped the
  integration; errors in Hybrid Master could stop RoomMind (now caught per cycle); an
  unavailable master made the raised setpoint the new basis; TRVs that round a value caused
  endless resends and false "another controller" reports; `async_prepare` ran before the
  settings were loaded; a dry-run hold was never released after going live, nor live holds when
  switching to dry-run; the return to basis could loop for ever; UTC and local time were mixed;
  a nan/inf from the Quatt crashed a cycle; pump modes 95-98 held the circulation TRVs open
  while there was flow.
- Security: chart tooltip escapes HTML (upstream file); settings lists bounded and entity ids
  length-limited; RoomMind's own entities recognised by the registry; live readings kept out of
  the recorder (smaller database).
- Analytics: W/K on the house average, supply and Carnot only while the heat pump runs alone,
  no false starts after an outage, per-day chart follows the period, clearer labels; status
  shows a device that does not take a value and a skipped cycle.
- New: radiator type and size per TRV (optional) and "Where to save energy" (section 6a).

### 2026-12-14 – Robustness, circulation v2, room quorum, Carnot
- Fixed: after a restart RoomMind ran the rooms before Hybrid Master had loaded its state, so
  it wrote its own setpoint to held circulation TRVs; they were released and opened again a few
  minutes later. `async_prepare()` now loads the state before the room loop (new hook).
- Fixed: switching Hybrid Master or RoomMind's climate control off, a missing circulation
  setup or unloading the integration left a raised master raised (was a known issue). It goes
  back to its basis (new unload hook).
- Paced writes to the master and master-zone TRVs (`write_guard.py`): no resend every cycle
  while a cloud thermostat reports late, growing wait on resends, master writes counted per
  day and an optional daily limit (Tado API quota).
- Writes by another controller to master-zone TRVs are detected and shown (found: an old
  automation and Hybrid Master overriding each other on the living-room TRVs).
- Circulation v2: only while the heat source heats or pumps, open at once when heating starts,
  coldest rooms first with a swap away from rooms that got too warm, configurable open
  setpoint (found: bathroom TRVs held at 35 °C for ~15 h a day, bathroom 6 K above target).
- Room quorum: minimum rooms / minimum total heating power before rooms raise the master
  (from Versatile Thermostat's central boiler threshold).
- % of Carnot per day and live, with a `low_carnot` health note (HeatpumpMonitor).

### 2026-12-13 – Upstream 2.2.0+
- Merged upstream up to `1cc1c41f` (version 2.2.0 and 87 commits: retry backoff for failed
  commands, battery judgement, AC kept off when switched off on the device, setback and boost
  limit trackers, Polish translation, many TRV/valve fixes). Conflicts only in `const.py`
  (`DOMAIN`/`VERSION`) and `tests/test_websocket_api.py` (both sides kept).
- Fixed: upstream's `ac_heating_excluded()` now needs `outdoor_heating_max` (#476). Hybrid
  Master's room demand passes RoomMind's outdoor heating limit through from the coordinator
  hook, so a room whose AC may only cool counts its TRVs the same way the coordinator does.
  Without this fix every cycle with RoomMind's climate control on raised a `TypeError`.

### 2026-12-04 – Demand from RoomMind rooms, circulation TRVs in rooms, Quatt daily figures
- Merged upstream (device setpoint changes no longer become an override, HA 2026.12).
- Rooms RoomMind heats through their TRVs ask Hybrid Master for heat (`room_demand.py`); their
  TRVs no longer go through the threshold rule, which misread RoomMind's proportional setpoints.
- Circulation TRVs may be RoomMind room devices: held open via the room's excluded devices,
  handed back to RoomMind with the room's own setpoint and schedule.
- Flow check: one more radiator open while the heat pump runs with too little flow.
- Daily figures for 90 days (energy split, COP, boiler share, starts, run time, supply and
  outdoor temperature), health notes, per-day chart in Analytics.

### 2026-12-04 – At least two radiators open, Quatt data, heat loss
- Circulation keeps a minimum number of radiators open (*Minimum open radiators*, default 2)
  and can hold several circulation TRVs; released newest first. Required in heat pump modes
  (reason `circulation_required`), with warnings on the settings page.
- Quatt adapter (`heat_source.py`): automatic discovery of the Quatt integration's entities,
  status block on the settings page, supply/return and power lines in Analytics, fallback for
  outdoor temperature, COP and prices; *Boiler only* disabled while a Quatt is linked.
- Heat loss of the house in W/K per day (`sensor.<domain>_hybrid_master_heat_loss`).

### 2026-12-04 – Circulation TRV, steady Analytics chart
- Circulation for heat pump modes: a configured TRV is opened fully when no radiator is open,
  not counted as demand, handed back when another radiator is open; status, open time per day,
  sensor `…_hybrid_master_circulation`, kept across restarts.
- Analytics card no longer redraws on every Home Assistant update (chart input is built only
  when data or period change, animation off); refreshes every 5 min while showing "now".
- Roadmap: heat source data (Quatt adapter, heat loss), AC analysis.

### 2026-12-02 – Status sensors, Analytics card, restarts, minimum interval
- Sensors for target, basis, status and demand; a Hybrid Master card in Analytics with the
  master's setpoint and measurement and an optional comparison entity.
- Escalation state kept across restarts (`persistence.py`).
- Minimum time between target changes (default 5 min).

### 2026-12-02 – Measured + step, return to basis, one controller per device
- Fixed: the escalation took its own raised setpoint for a new basis once it was read back
  more than 30 s later, so every cycle added another step up to the maximum. Written setpoints
  are now remembered.
- New target mode *Measured + step* (master's measured temperature + step, 0.5 rounding,
  ratchet), next to *Basis + step*.
- *Back to basis when demand stops* (default on), after the stop delay; the stop delay now
  holds the raised target instead of dropping it at once.
- *Maximum room target* (default 25 °C): boost / fully-open TRVs no longer ask for heat forever.
- Dry-run evaluates while RoomMind's climate control is off; status shows readable reasons,
  the measured temperature and ignored TRVs.
- One controller per device: rooms cannot use the master thermostat or master-zone TRVs, and
  the reverse; the Hybrid Master page suggests TRVs in the master's area.
- Tests for escalation, demand and conflicts (`tests/hybrid_master/`).

### 2026-12-02 – Docs: HACS validation
- HACS validation fails on repository settings (Issues off, no topics), not on the domain.

### 2026-12-02 – Domain-independent, upstream 2.1.0
- Merged upstream **2.1.0** (one conflict: `const.py` `DOMAIN`/`VERSION`).
- Domain written only in `const.py` and `manifest.json`; panel/card URLs, panel path, panel
  removal, history folder and all frontend links derive it (`utils/panel-path.ts`).
- Fixed: unloading the fork removed upstream's `roommind` panel; history was shared with
  upstream in `.storage/roommind_history`, now `.storage/<domain>_history` (fork history
  starts fresh).
- Upstream test suite runs on the fork (`tests/_fork_domain.py`): 4444 passed, coverage 96 %
  (was: 614 failures).
- `check_fork_hooks.py` reads the domain from `manifest.json` and flags fixed panel paths and
  repeated domain names.

### 2026-12-02 – Hybrid Master settings page
- Settings → Control → **Hybrid Master**: enable, dry-run, live status, installation, master
  thermostat and master-zone TRVs, demand groups, sensors, escalation, economic gas boost.
- Backend: `hybrid_master/schema.py` validates and normalizes the settings on save;
  `hybrid_master/websocket.py` adds the read-only `roommind/hybrid_master/status` command.
- `dry_run` option wired through to `master_sync.py`; every setpoint change is logged with
  target, value and previous value. A first switch-on from the page starts in dry-run.
- Dutch texts (`locales/nl.json`, Hybrid Master only).
- Fork tooling: this document, `scripts/check_fork_hooks.py`, `fork-checks.yml`.
