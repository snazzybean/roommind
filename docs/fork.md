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
   frontend in new files (`rs-settings-hybrid.ts`, `utils/hybrid-master.ts`, `locales/nl.json`),
   tests under `tests/hybrid_master/` and `frontend/src/**/hybrid-*.test.ts`.
2. **Upstream files get hooks, not logic.** A hook is an import, a registration or a one-line
   call into fork code. Mark it with a `Fork extension` comment where the language allows it.
3. **Every hook is listed** in the [touch points](#2-touch-points) table below **and** in
   `HOOKS` in `scripts/check_fork_hooks.py`. A hook that is in neither will get lost in a merge.
4. **Reuse upstream mechanisms** instead of adding parallel ones: settings go through
   `roommind/settings/save` (validated by `hybrid_master/schema.py`), the settings page uses
   upstream's category list, `numberRow`, `rs-list-row` and `rs-segmented`.
5. **Texts:** new keys are only *added* to `locales/en.json` (all under `hybrid.*` or
   `settings.*hybrid*`); other upstream locales are left alone and fall back to English. Dutch
   texts live in the fork-owned `locales/nl.json`.
6. **Built frontend bundles are never committed.** `custom_components/roommind/frontend/*.js`
   is in upstream's `.gitignore`; bundles come from `npm run build` locally or from the release
   workflow (section 3).
7. **Safety:** every action that writes to a device supports dry-run (`hybrid_master.dry_run`)
   and logs target, value and previous value.

## 2. Touch points

Upstream files the fork changes. `scripts/check_fork_hooks.py` checks each of them.

| Upstream file | What the fork changes | Why |
|---|---|---|
| `custom_components/roommind/const.py` | `DOMAIN = "roommind_hybrid"` | Run beside upstream RoomMind without collisions |
| `custom_components/roommind/manifest.json` | `domain`, `name` | Same |
| `custom_components/roommind/__init__.py` | Panel/card URLs `/roommind_hybrid/…`, sidebar title | Same |
| `frontend/src/roommind-panel.ts` | Base path `/roommind_hybrid` | Same |
| `custom_components/roommind/coordinator.py` | Import, `self._hybrid_master = HybridMasterManager(hass)`, `async_evaluate_and_apply(...)` each cycle | Runs the layer |
| `custom_components/roommind/websocket_api.py` | Imports; `"hybrid_master"` in `_SETTINGS_SAVE_FIELDS` and the save schema; `normalize_hybrid_master_settings` call in `websocket_save_settings`; `async_register_hybrid_master_commands(hass)` | Saves the settings page, status command |
| `frontend/src/components/settings/settings-categories.ts` | `"hybrid"` category id and entry | Settings page entry |
| `frontend/src/components/rs-settings.ts` | Import, `hybrid_master` entry in `SETTINGS`, `_hybridMaster` state, render case, summary case | Settings page wiring |
| `frontend/src/types/index.ts` | `HybridMaster*` types, `GlobalSettings.hybrid_master` | Types |
| `frontend/src/utils/localize.ts` | `nl` import and registration | Dutch texts |
| `frontend/src/locales/en.json` | Added `hybrid.*` keys | English texts |
| `tests/test_websocket_api.py` | Registered command count 13 → 14; two `hybrid_master` save tests | Tests |

## 3. Build and deploy

### Local test on Home Assistant

```bash
cd frontend
npm ci            # once
npm run build     # writes custom_components/roommind/frontend/roommind-{panel,card}.js
```

Copy the *whole* `custom_components/roommind/` folder (with the two built `.js` files) to
`<config>/custom_components/roommind_hybrid/` on Home Assistant, so the folder name matches the
domain. Then:

- Python or WebSocket schema changes: restart Home Assistant.
- Frontend only: hard-refresh the browser (the panel URL carries `?v=<VERSION>`, so a cached
  bundle stays until the version changes or you hard-refresh).

Upstream's `deploy.sh` does build + copy over SSH, but deploys to `custom_components/roommind`
and turns off SSH host key checking (`StrictHostKeyChecking=no`); it is not used for the fork.

### Release (recommended way to get the frontend bundles onto Home Assistant)

Upstream's `.github/workflows/release.yml` works unchanged on the fork: publishing a GitHub
Release builds the frontend and attaches `roommind.zip`, the complete integration **including
the built bundles**.

1. Make sure `VERSION` in `const.py` equals `version` in `manifest.json` (the hook check
   enforces this).
2. On GitHub: *Releases → Draft a new release*, tag e.g. `v2.1.0-hybrid.1` (upstream version +
   fork counter), publish.
3. Download `roommind.zip` from the release and unpack it into
   `<config>/custom_components/roommind_hybrid/`. Restart Home Assistant.

## 4. Merging upstream

```bash
git remote add upstream https://github.com/snazzybean/roommind.git   # once
git fetch upstream
git checkout -b sync/upstream-<version>
git merge upstream/main
```

Expected conflicts and how to resolve them:

| File | Resolution |
|---|---|
| `const.py` (`DOMAIN`, `VERSION`) | Keep `DOMAIN = "roommind_hybrid"`, take upstream's `VERSION` |
| `manifest.json` | Keep fork `domain`/`name`, take upstream's `version` |
| Any file in the touch points table | Keep upstream's change **and** the fork hook |

Then, before merging the branch into `main`:

```bash
python scripts/check_fork_hooks.py                      # all hooks present, versions aligned, no markers
pytest tests/hybrid_master tests/test_websocket_api.py -k "hybrid or register_websocket"
cd frontend && npm ci && npm run lint && npm test && npm run build
```

If upstream changed something the layer depends on (coordinator cycle, settings save, the
settings page structure), fix the hook, update the touch points table and `HOOKS`, and note it
in the changelog below.

Last trial merge: upstream **2.1.0** onto the fork (2026-12-02). One conflict (`const.py`
`DOMAIN`/`VERSION`); after resolving it the hook check, fork tests, 119 frontend tests and the
build pass.

## 5. CI on the fork

- **Fork checks** (`fork-checks.yml`): hook check, ruff + tests for the fork code, frontend
  lint/test/build. Runs on push and pull requests to `main`.
- **Release** (`release.yml`, upstream): keep enabled, it produces `roommind.zip`.
- Upstream's other workflows (`ci.yml`, `mutation.yml`, `release-feedback.yml`, `stale-issues.yml`,
  issue/discussion bots, dependabot auto-merge) serve the upstream project. Disable them on the
  fork under *Actions → <workflow> → ⋯ → Disable workflow* rather than editing them, so they do
  not become touch points. `ci.yml` in particular fails on the fork, see below.

## 6. Known issues

- **Upstream tests and the renamed domain.** With `DOMAIN = "roommind_hybrid"`, 614 upstream
  tests fail (e.g. the "rejects RoomMind's own entities" tests still expect the `roommind_`
  prefix). They failed before the Hybrid Master settings work as well; the fork's own tests pass.
  To be solved separately, preferably by deriving the prefix from `DOMAIN` in one place.
- **Ruff on upstream files** reports an import-order issue in `coordinator.py` caused by the
  fork import; harmless, left as is to keep the hook a single line.

## 7. Changelog (fork)

### 2026-12-02 – Hybrid Master settings page
- Settings → Control → **Hybrid Master**: enable, dry-run, live status, installation, master
  thermostat and master-zone TRVs, demand groups, sensors, escalation, economic gas boost.
- Backend: `hybrid_master/schema.py` validates and normalizes the settings on save;
  `hybrid_master/websocket.py` adds the read-only `roommind/hybrid_master/status` command.
- `dry_run` option wired through to `master_sync.py`; every setpoint change is logged with
  target, value and previous value. A first switch-on from the page starts in dry-run.
- Dutch texts (`locales/nl.json`, Hybrid Master only).
- Fork tooling: this document, `scripts/check_fork_hooks.py`, `fork-checks.yml`.
