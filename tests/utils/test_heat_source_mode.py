"""Tests for heat-source schedule and override resolution."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

from custom_components.roommind.utils.heat_source_mode import (
    find_rejected_block_sources,
    heat_source_configuration_warning,
    resolve_heat_source_mode,
)
from custom_components.roommind.utils.schedule_utils import (
    heat_source_override_hold_until,
    heat_source_override_until_for_room,
)

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC).timestamp()  # Monday


def _blocks(source: str | None = "ac") -> dict:
    data = {} if source is None else {"source": source}
    return {"monday": [{"from": "00:00:00", "to": "23:59:59", "data": data}]}


def test_default_without_schedule_or_override() -> None:
    resolved = resolve_heat_source_mode({}, None, -1, NOW)
    assert (resolved.mode, resolved.origin, resolved.forced_source) == ("auto", "default", None)


def test_source_comes_from_schedule() -> None:
    resolved = resolve_heat_source_mode({}, _blocks("radiators"), 0, NOW)
    assert (resolved.mode, resolved.origin, resolved.forced_source) == ("radiators", "schedule", "radiators")


def test_auto_override_bypasses_forced_schedule() -> None:
    room = {"heat_source_override": "auto", "heat_source_override_until": NOW + 600}
    resolved = resolve_heat_source_mode(room, _blocks("ac"), 0, NOW)
    assert (resolved.mode, resolved.origin, resolved.forced_source) == ("auto", "override", None)


def test_expired_override_returns_to_schedule() -> None:
    room = {"heat_source_override": "radiators", "heat_source_override_until": NOW - 1}
    resolved = resolve_heat_source_mode(room, _blocks("ac"), 0, NOW)
    assert (resolved.mode, resolved.origin) == ("ac", "schedule")


def test_permanent_source_override() -> None:
    room = {"heat_source_override": "radiators", "heat_source_override_until": None}
    resolved = resolve_heat_source_mode(room, _blocks("ac"), 0, NOW)
    assert (resolved.mode, resolved.origin, resolved.forced_source) == ("radiators", "override", "radiators")


def test_missing_or_invalid_block_source_is_auto() -> None:
    missing = resolve_heat_source_mode({}, _blocks(None), 0, NOW)
    invalid = resolve_heat_source_mode({}, _blocks("heat_pump"), 0, NOW)
    assert missing.mode == "auto"
    assert invalid.mode == "auto"
    assert find_rejected_block_sources(_blocks("heat_pump"))[0]["value"] == "heat_pump"


def test_until_next_change_uses_source_schedule_not_temperature_schedule() -> None:
    source_next = "2026-12-21T18:00:00+00:00"
    states = {
        "schedule.temperature": SimpleNamespace(state="on", attributes={"next_event": "2026-12-21T16:00:00+00:00"}),
        "schedule.sources": SimpleNamespace(state="on", attributes={"next_event": source_next}),
    }
    hass = MagicMock()
    hass.states.get.side_effect = states.get
    room = {
        "schedules": [{"entity_id": "schedule.temperature"}],
        "heat_source_schedules": [{"entity_id": "schedule.sources"}],
    }
    expected = datetime(2026, 12, 21, 18, 0, tzinfo=UTC).timestamp()
    assert heat_source_override_hold_until(hass, room, NOW) == expected


def test_until_next_change_without_source_schedule_is_permanent() -> None:
    hass = MagicMock()
    assert heat_source_override_hold_until(hass, {"heat_source_schedules": []}, NOW) is None


def test_configuration_warning_when_selected_source_is_not_configured() -> None:
    room = {"temperature_sensor": "sensor.room", "devices": [{"type": "trv"}]}
    assert "no AC is configured" in heat_source_configuration_warning(room, "ac")
    assert heat_source_configuration_warning(room, "auto") == ""


def test_configuration_warning_for_radiators_and_missing_sensor() -> None:
    assert "no radiator is configured" in heat_source_configuration_warning(
        {"temperature_sensor": "sensor.room", "devices": [{"type": "ac"}]},
        "radiators",
    )
    assert "no temperature sensor" in heat_source_configuration_warning(
        {"temperature_sensor": "", "devices": [{"type": "ac"}, {"type": "trv"}]},
        "ac",
    )


def test_default_override_duration_reuses_room_minutes() -> None:
    hass = MagicMock()
    room = {"override_duration_mode": "minutes", "override_duration_minutes": 45}
    assert heat_source_override_until_for_room(hass, room, NOW) == NOW + 45 * 60
