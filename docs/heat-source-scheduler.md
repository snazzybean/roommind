# Heat source schedules and overrides

RoomMind supports an independent weekly heat-source schedule per room. Each block selects
`auto`, `ac` or `radiators`; the temperature schedule and its override are unchanged.

## Selection priority

1. A valid manual heat-source override.
2. The active block of the room's heat-source schedule.
3. Automatic heat-source orchestration (the default when no source schedule is configured).

The source override control mirrors the temperature override: its first choice is **Schedule**
(no override, follow the active source block). The other choices are:

- `auto`: temporarily run the normal automatic orchestration, ignoring a forced source block, until
  the override ends;
- `ac`: AC only;
- `radiators`: radiators only.

Selecting **Schedule** clears any active source override without touching the temperature override.

## Schedule storage

Source schedules reuse native Home Assistant `schedule` helpers. Rooms reference them through:

```yaml
heat_source_schedules:
  - entity_id: schedule.living_room_sources
heat_source_schedule_selector_entity: ""
```

Each block carries its choice in `data.source`:

```yaml
monday:
  - from: "06:00:00"
    to: "09:00:00"
    data:
      source: ac
  - from: "09:00:00"
    to: "22:00:00"
    data:
      source: radiators
```

`auto`, `ac` and `radiators` are the only accepted values. A block without `source`, an uncovered
interval or no configured source schedule means `auto`.

## Forced sources and availability

Automatic mode retains the normal orchestration rules and their existing fallback behaviour.
`ac` and `radiators` are exclusive choices, whether selected by a schedule or by a manual override:

- `ac`: only AC units may heat; radiators stay parked.
- `radiators`: only radiators may heat; AC units stay parked.
- If the selected source is unavailable or cannot be used safely, the plan is `none` and the room
  waits. **The other source is never used as fallback.**
- Hardware protections, including `heat_source_ac_min_outdoor`, remain in force.
- Missing temperature readings fail closed: no heat-source commands are issued.
- If a schedule selects a source that is not configured in the room, live data and the room panel
  expose a configuration warning; the room still fails closed rather than silently using the other
  source.
- `ac` remains selectable in `heat_only`: a forced AC override takes the AC back over even though
  automatic `heat_only` would heat with the radiators alone.
- Source overrides are rejected only in `cool_only`, where heating sources do not apply.

## Override duration

The source override has its own lifecycle and supports:

- 1, 2 or 4 hours from the panel;
- a custom duration or absolute end through the service;
- permanent, until explicitly cleared;
- **until the next source schedule change**, based on the source helper's `next_event`, never the
  temperature schedule.

The end is persisted as a wall-clock timestamp. An override therefore survives Home Assistant
restarts and expires correctly even if Home Assistant was stopped. Expiry returns to the source
schedule in force at that time, not necessarily to `auto`.

When no end is supplied, the room's existing temperature-override duration settings are reused,
matching the requested common override schema. In `schedule` mode the deadline is calculated from
the **heat-source** helper; in `minutes` mode the same minute count is used; in `permanent` mode the
source override remains until cleared.

## Services

```yaml
action: roommind.set_heat_source_override
target:
  entity_id: climate.roommind_living_room
data:
  source: ac
  duration: "01:30:00"
```

```yaml
action: roommind.set_heat_source_override
target:
  entity_id: climate.roommind_living_room
data:
  source: auto
  until_next_change: true
```

Restore the source schedule without touching the temperature override:

```yaml
action: roommind.clear_heat_source_override
target:
  entity_id: climate.roommind_living_room
```

The equivalent WebSocket commands are `roommind/heat_source_override/set` and
`roommind/heat_source_override/clear`.

## Upgrade and rollback

All stored fields are additive. RoomMind 2.2.1 ignores them on rollback; source schedule helpers
remain harmless native Home Assistant entities. No direct migration of the temperature schedule or
of temperature overrides is performed.
