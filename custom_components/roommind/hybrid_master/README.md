# Hybrid Master (`hybrid_master`)

Modular extension layer for RoomMind that coordinates secondary TRV demand, step-wise or economic-boost master thermostat escalation (e.g., Tado), and master-zone TRV synchronization (e.g., living-room TRVs held at baseline during remote escalation and following when idle) for `hybrid_heat_pump`, `heat_pump_only`, and `boiler_only` setups.

## Module Layout

- `__init__.py` — Config dataclasses (`HybridMasterConfig`, `DemandGroupConfig`, `EscalationConfig`, `EconomicBoostConfig`), `HybridMasterDecision`, and `HybridMasterManager`.
- `demand.py` — Evaluates tiered TRV demand groups (`temperature` with fallback to `target_temp_low`, safe missing/unavailable handling, and `highest_secondary_target`).
- `escalation.py` — Handles debounce/presence timers, `tado_basis` reconciliation, `0.5 °C` -> `1.0 °C` step escalation (frost `< threshold` after delay or `winter` after delay), and optional `hybrid_heat_pump` economic gas boost (`COP < min_cop_threshold` and gas cheaper per kWh_th).
- `master_sync.py` — Applies setpoint updates to `master_thermostat` and synchronizes `master_zone_trvs`.
- `storage.py` — Serializes and loads `hybrid_master` settings in RoomMind's store.

## Upstream Sync & Fork Checklist

Whenever merging upstream `snazzybean/roommind` changes or testing side-by-side in Home Assistant:

1. **Domain & folder alignment:** Ensure the custom component directory name, `manifest.json` (`"domain"` and `"name"`), and `DOMAIN` in `const.py` match (e.g., `roommind_hybrid` while testing alongside HACS, and aligned before publishing).
2. **Storage & history isolation:** Check `const.py`, store usage, and `.storage` paths (such as `roommind_history` in `coordinator.py`) if testing alongside another RoomMind instance so state and history do not collide.
3. **Coordinator hook:** Verify `self._hybrid_master` initialization and `self._hybrid_master.async_evaluate_and_apply(...)` in `coordinator.py` remain intact after upstream merges.
4. **Single active controller:** Disable or pause any other RoomMind instance controlling the same `climate.*` entities before live heating tests.
