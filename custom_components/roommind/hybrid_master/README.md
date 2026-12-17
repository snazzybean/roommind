# Hybrid Master (`hybrid_master`)

Modular extension layer for RoomMind that coordinates secondary TRV demand, step-wise or economic-boost master thermostat escalation (e.g., Tado), and master-zone TRV synchronization (e.g., living-room TRVs held at baseline during remote escalation and following when idle) for `hybrid_heat_pump`, `heat_pump_only`, and `boiler_only` setups.

## Module Layout

- `__init__.py` — Config dataclasses (`HybridMasterConfig`, `DemandGroupConfig`, `EscalationConfig`, `EconomicBoostConfig`), `HybridMasterDecision`, and `HybridMasterManager`.
- `demand.py` — Evaluates tiered TRV demand groups (`temperature` with fallback to `target_temp_low`, safe missing/unavailable handling, and `highest_secondary_target`).
- `escalation.py` — Handles debounce/presence timers, `tado_basis` reconciliation, `0.5 °C` -> `1.0 °C` step escalation (frost `< threshold` after delay or `winter` after delay), and optional `hybrid_heat_pump` economic gas boost (`COP < min_cop_threshold` and gas cheaper per kWh_th).
- `master_sync.py` — Applies setpoint updates to `master_thermostat` and synchronizes `master_zone_trvs`.
- `storage.py` — Serializes and loads `hybrid_master` settings in RoomMind's store.
- `circulation.py` — Circulation TRVs (may be RoomMind room devices; the coordinator leaves held ones out of room control via `held_valves()`): with a heat pump at least `min_open` radiators (default 2) stay open; when fewer are, configured TRVs are opened fully in list order (not counted as demand) and handed back, newest first, once enough other radiators are open. Without circulation TRVs a heat-pump setup does not steer live (reason `circulation_required`).
- `heat_source.py` — Quatt adapter (integration `quatt`, marcoboers/home-assistant-quatt): finds its entities in the entity registry by unique_id key, reads mode/supply/return/flow/heat power/COP/outdoor/prices, and tracks the house's daily heat loss in W/K. Used as fallback for the outdoor sensor, COP and energy prices when those fields are empty. Also the flow check for circulation, and daily figures kept 90 days (energy split, COP, boiler share, starts, run time, average supply/outdoor temperature) with heuristic health notes.
- `room_demand.py` — Heat demand from the rooms RoomMind controls: a room RoomMind heats through its TRVs (power ≥ `min_power`) counts as demand; its TRVs skip the demand groups' threshold rule. Only while RoomMind's climate control is on.
- `write_guard.py` — Paced writes to the master and master-zone TRVs: no resend while the device does not show a value yet (3 min, doubling up to 30 min), given up for 6 hours after 5 tries (`not_accepting`), master writes counted per day with an optional daily limit.
- `persistence.py` — Keeps the escalation state (basis, written setpoints, timers) across restarts in `.storage/<domain>_hybrid_master_state`.
- `sensor.py` — Status sensors (target, basis, status, demand, circulation, heat_loss), added once via the coordinator's dynamic entity callback.
- `conflicts.py` — One controller per device: an enabled Hybrid Master's master thermostat, master-zone TRVs and circulation TRVs may not be RoomMind room devices (checked on room save and on settings save).
- `schema.py` — Validates and normalizes `hybrid_master` settings sent by the frontend (types, ranges, entity domains, one role per entity, no RoomMind-owned entities). No Home Assistant imports, so it is unit-testable on its own.
- `websocket.py` — Read-only commands: `roommind/hybrid_master/status` (last decision, escalation timers, found Quatt entities and their values) for the settings page, and `roommind/hybrid_master/insights` (energy-saving tips) for Analytics.
- `radiators.py` — Optional radiator per TRV (type, size or datasheet output) and the EN 442 radiator physics. No Home Assistant imports.
- `insights.py` — "Where to save energy": at most six tips from the last 14 days of daily figures and room history (ids and numbers only; texts in the frontend). No Home Assistant imports.

The manager's hooks (`async_prepare`, `async_run_cycle`, `async_shutdown`) never raise: an error is logged and the cycle's decision says `error`, RoomMind's room control carries on.

## Settings page

Settings → **Hybrid Master** (`frontend/src/components/settings/rs-settings-hybrid.ts`). The page edits one `hybrid_master` object and saves it through the existing `roommind/settings/save` command; `websocket_api.py` passes it to `schema.normalize_hybrid_master_settings` and stores the normalized result, or answers with an error code (`invalid_hybrid_master`, `invalid_entity`, `own_entity`, `duplicate_entity`, `duplicate_group_name`).

**Dry-run** (`dry_run`): every decision is computed and logged (`[dry-run] set_temperature <entity> -> <value>`), nothing is written to the master thermostat or TRVs. A first switch-on from the page starts in dry-run.

Frontend pieces: `utils/hybrid-master.ts` (defaults mirroring `models.py`), types in `types/index.ts`, texts under `hybrid.*` in `locales/en.json` and `locales/nl.json`.

## Upstream sync

How the fork hooks into upstream files, how to merge upstream, build and release: see
[`docs/fork.md`](../../../docs/fork.md). After every upstream merge run
`python scripts/check_fork_hooks.py`.

Before live heating tests: disable or pause any other RoomMind instance that controls the same
`climate.*` entities, and start with `dry_run` on.
