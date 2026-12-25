# Feature proposal: independent heat-source schedules and overrides

*Target repository: snazzybean/roommind · proposed against `main` · MIT licensed.*

## Summary

Add a weekly, per-room heat-source schedule and an independent manual override with four choices:
**Schedule**, **Automatic**, **AC only** and **Radiators only**. The implementation reuses the
existing native Home Assistant `schedule` helpers and the current orchestration/coordinator
patterns; it leaves the temperature schedule and its override completely untouched.

## Motivation

Rooms with both radiators and AC currently route heat only through the automatic orchestration
rules. Users want a simple, predictable way to:

- program *when* each source is preferred over the week;
- temporarily force one source for a fixed duration;
- never silently fall back to the other source when the chosen one is unavailable.

## Behaviour

- Selection priority: valid manual source override → active source schedule block → existing
  automatic orchestration.
- The source override mirrors the temperature override UI: `Schedule` clears it, `Automatic`
  temporarily bypasses a forced source block until the override ends, `AC` and `Radiators` are
  exclusive choices.
- "Until next change" uses the source helper's `next_event`, never the temperature schedule.
- `ac` and `radiators` do not fall back to the other source; if the selected source is unusable the
  plan is `none` and the room waits.
- `ac` remains selectable in `heat_only`: a forced AC override takes the AC back over even though
  automatic `heat_only` would heat with the radiators alone.
- Automatic mode without an override keeps the existing behaviour.

## Data and compatibility

All stored fields are additive and are ignored by older RoomMind releases on rollback. Source
schedules are ordinary Home Assistant helpers and survive independently. Override expiry uses a
persisted wall-clock timestamp and is safe across restarts.

New public interfaces: `roommind.set_heat_source_override`, `roommind.clear_heat_source_override`,
`roommind/heat_source_override/set`, `roommind/heat_source_override/clear`.

## UI

- Source override under the temperature override (hero), only for rooms with both AC and radiators.
- Weekly source schedule managed inside the existing heat-source card, reusing the schedule editor
  with a new `heat_source` kind.

## Tests

- Backend: forced sources with unavailable selected device, AC minimum outdoor, missing readings,
  Auto override above a forced schedule, source `next_event`, expiry/race, WebSocket set/clear,
  full existing pytest suite.
- Frontend: source block serialization, room usage, block-form selection, override schedule option,
  typecheck, ESLint, Prettier, production builds.

## Current verification

- Python: **4985 tests passing** (plus additional source-scheduler tests).
- Frontend: **198 tests passing**, typecheck, lint and build green.
- Static analysis: Ruff and mypy clean.

A complete, reviewable diff is available on request, split into backend, tests, UI and
documentation commits so it can be reviewed incrementally.
