# PR: Independent heat-source schedules and overrides

## Summary

Add a weekly heat-source schedule per room and an independent manual override with four choices:
Schedule, Automatic, AC only and Radiators only.

The implementation reuses native Home Assistant `schedule` helpers and the existing RoomMind
schedule/coordinator patterns. It does not change temperature schedules or temperature overrides.

## Behaviour

- Selection priority: valid manual source override → active source schedule block → existing
  automatic orchestration.
- `auto` in a manual override temporarily bypasses a forced source schedule and uses the normal
  automatic rules until the override ends.
- A separate clear operation restores the currently active source schedule.
- “Until next change” uses the source helper's `next_event`, never the temperature schedule.
- `ac` and `radiators` are exclusive, both from schedules and manual overrides.
- If a forced source is unavailable or unsafe, the plan is `none`: the room waits and the other
  source is not used as fallback.
- Automatic mode without an override retains the existing behaviour.

## Data and compatibility

All room-store fields are additive and are ignored by RoomMind 2.2.1 on rollback. Source schedules
are native Home Assistant helpers and survive rollback independently. Override expiry uses a
persisted wall-clock timestamp and is safe across restarts.

New public interfaces:

- `roommind.set_heat_source_override`
- `roommind.clear_heat_source_override`
- `roommind/heat_source_override/set`
- `roommind/heat_source_override/clear`

## UI

- New **Heat source schedule** card in the room detail.
- Existing weekly schedule editor extended with a `heat_source` kind and three block modes.
- Existing global schedule overview extended to recognize source schedules.
- Independent source override below the temperature override, including forced Auto and a separate
  Restore schedule action.

## Test plan

Backend:

- forced AC/radiators with unavailable selected source and no fallback;
- AC minimum outdoor protection and missing temperature readings;
- Auto override above a forced schedule;
- source-schedule `next_event` versus temperature-schedule changes;
- expiry and persistence;
- WebSocket set/clear and room schedule persistence;
- full existing pytest suite.

Frontend:

- source block parsing and serialization;
- source usage by room;
- block-form source selection;
- TypeScript typecheck, ESLint, Prettier and production builds.

Documentation: `docs/heat-source-scheduler.md`.
