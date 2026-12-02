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

## 2. Touch points

Upstream files the fork changes. `scripts/check_fork_hooks.py` checks each of them.

| Upstream file | What the fork changes | Why |
|---|---|---|
| `custom_components/roommind/const.py` | `DOMAIN = "roommind_hybrid"` | Own domain (section 3) |
| `custom_components/roommind/manifest.json` | `domain`, `name` | Same |
| `custom_components/roommind/__init__.py` | Card/panel URLs `f"/{DOMAIN}/…"`, `frontend_url_path=DOMAIN`, sidebar title by domain, `async_remove_panel(hass, DOMAIN)` | Works under any domain; upstream had `"roommind"` fixed |
| `custom_components/roommind/coordinator.py` | Hybrid Master import, `self._hybrid_master = HybridMasterManager(hass)`, `async_evaluate_and_apply(...)` each cycle; history in `f".storage/{DOMAIN}_history"` | Runs the layer; own history folder |
| `custom_components/roommind/websocket_api.py` | Imports; `"hybrid_master"` in `_SETTINGS_SAVE_FIELDS` and the save schema; `normalize_hybrid_master_settings` call in `websocket_save_settings`; `async_register_hybrid_master_commands(hass)` | Saves the settings page, status command |
| `frontend/src/roommind-panel.ts` | Tab links, `_navigate`, `_navigateBack` use `panelUrl()` | Works under any domain |
| `frontend/src/components/rs-settings.ts` | Category links via `panelUrl()`; import, `hybrid_master` entry in `SETTINGS`, `_hybridMaster` state, render case, summary case | Same; settings page wiring |
| `frontend/src/components/dashboard/rs-room-card.ts`, `rs-presence-section.ts`, `settings/rs-settings-learning.ts`, `settings/rs-settings-notifications.ts` | Links via `panelUrl()` | Works under any domain |
| `frontend/src/card/roommind-room-card.ts` | Room link via `panelBaseFromHass(this.hass)` | The dashboard card finds the panel's path in `hass.panels` |
| `frontend/src/components/settings/settings-categories.ts` | `"hybrid"` category id and entry | Settings page entry |
| `frontend/src/types/index.ts` | `HybridMaster*` types, `GlobalSettings.hybrid_master` | Types |
| `frontend/src/utils/localize.ts` | `nl` import and registration | Dutch texts |
| `frontend/src/locales/en.json` | Added `hybrid.*` keys | English texts |
| `tests/conftest.py` | `from . import _fork_domain` as first import | Upstream tests run as `roommind` (section 3) |
| `tests/test_websocket_api.py` | Registered command count 13 → 14; two `hybrid_master` save tests | Tests |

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

- **Test coverage of the Hybrid Master core** is low: `escalation.py` ~31 %, `demand.py` ~35 %,
  `master_sync.py` ~20 % (`schema.py` 100 %). The total stays above 95 % thanks to upstream.
- **hassfest** fails while the domain differs from the folder name (section 3).
- **Side by side with upstream** only one may be active (section 3).

## 9. Changelog (fork)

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
