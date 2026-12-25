"""Tests for sensor_utils."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from custom_components.roommind.utils.sensor_utils import read_sensor_value, runs_by_itself


def _make_hass(entity_id: str, state_value: str) -> MagicMock:
    hass = MagicMock()
    mock_state = MagicMock()
    mock_state.state = state_value
    hass.states.get.return_value = mock_state
    return hass


def _make_hass_no_state() -> MagicMock:
    hass = MagicMock()
    hass.states.get.return_value = None
    return hass


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


def test_returns_float_for_valid_state():
    hass = _make_hass("sensor.temp", "21.5")
    assert read_sensor_value(hass, "sensor.temp", "living_room", "temperature") == 21.5


# ---------------------------------------------------------------------------
# None / empty entity_id
# ---------------------------------------------------------------------------


def test_returns_none_for_none_entity():
    hass = MagicMock()
    assert read_sensor_value(hass, None, "living_room", "temperature") is None


def test_returns_none_for_empty_entity():
    hass = MagicMock()
    assert read_sensor_value(hass, "", "living_room", "temperature") is None


# ---------------------------------------------------------------------------
# Unavailable / unknown states
# ---------------------------------------------------------------------------


def test_returns_none_for_unavailable():
    hass = _make_hass("sensor.temp", "unavailable")
    assert read_sensor_value(hass, "sensor.temp", "living_room", "temperature") is None


def test_returns_none_for_unknown():
    hass = _make_hass("sensor.temp", "unknown")
    assert read_sensor_value(hass, "sensor.temp", "living_room", "temperature") is None


# ---------------------------------------------------------------------------
# Missing state object
# ---------------------------------------------------------------------------


def test_returns_none_when_state_is_none():
    hass = _make_hass_no_state()
    assert read_sensor_value(hass, "sensor.temp", "living_room", "temperature") is None


# ---------------------------------------------------------------------------
# ValueError / TypeError (lines 44-51)
# ---------------------------------------------------------------------------


def test_returns_none_for_non_numeric_state():
    hass = _make_hass("sensor.temp", "not_a_number")
    result = read_sensor_value(hass, "sensor.temp", "living_room", "temperature")
    assert result is None


def test_logs_warning_for_non_numeric_state(caplog):
    hass = _make_hass("sensor.temp", "abc")
    with caplog.at_level("WARNING"):
        result = read_sensor_value(hass, "sensor.temp", "living_room", "temperature")
    assert result is None
    assert "living_room" in caplog.text
    assert "temperature" in caplog.text
    assert "abc" in caplog.text


def test_returns_none_for_type_error():
    hass = MagicMock()
    mock_state = MagicMock()
    mock_state.state = None  # float(None) raises TypeError
    hass.states.get.return_value = mock_state
    result = read_sensor_value(hass, "sensor.temp", "living_room", "humidity")
    assert result is None


def _make_hass_climate(entity_id: str, state: str, attrs: dict) -> MagicMock:
    """Create a mock hass with a climate entity."""
    hass = MagicMock()
    mock_state = MagicMock()
    mock_state.state = state
    mock_state.attributes = attrs
    hass.states.get.return_value = mock_state
    return hass


# ---------------------------------------------------------------------------
# Climate entity support
# ---------------------------------------------------------------------------


def test_climate_entity_returns_current_temperature():
    hass = _make_hass_climate("climate.study", "heat", {"current_temperature": 22.5})
    assert read_sensor_value(hass, "climate.study", "study", "temperature") == 22.5


def test_climate_entity_returns_current_humidity():
    hass = _make_hass_climate("climate.study", "cool", {"current_humidity": 55})
    assert read_sensor_value(hass, "climate.study", "study", "humidity") == 55.0


def test_climate_entity_missing_attribute():
    hass = _make_hass_climate("climate.study", "heat", {})
    assert read_sensor_value(hass, "climate.study", "study", "temperature") is None


def test_climate_entity_none_attribute():
    hass = _make_hass_climate("climate.study", "off", {"current_temperature": None})
    assert read_sensor_value(hass, "climate.study", "study", "temperature") is None


def test_climate_entity_unavailable():
    hass = _make_hass("climate.study", "unavailable")
    assert read_sensor_value(hass, "climate.study", "study", "temperature") is None


def test_climate_entity_non_numeric_attribute():
    hass = _make_hass_climate("climate.study", "heat", {"current_temperature": "N/A"})
    assert read_sensor_value(hass, "climate.study", "study", "temperature") is None


def test_climate_entity_does_not_read_state(caplog):
    """Climate entity state ('heat') must not be parsed as float — no warning logged."""
    hass = _make_hass_climate("climate.study", "heat", {"current_temperature": 21.0})
    with caplog.at_level("WARNING"):
        result = read_sensor_value(hass, "climate.study", "study", "temperature")
    assert result == 21.0
    assert "could not parse" not in caplog.text


# ---------------------------------------------------------------------------
# runs_by_itself
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "action", "reading", "expected"),
    [
        ("heat", "heating", 20.0, True),
        ("heat", "preheating", 21.0, True),
        ("heat", "defrosting", 20.0, True),
        ("heat", "heating", 21.5, False),  # reports the mode as action
        ("heat", "idle", 20.0, False),
        ("heat", None, 21.0, True),
        ("heat", None, 21.5, False),
        ("cool", "cooling", 21.0, True),
        ("cool", "cooling", 20.5, False),
        ("cool", None, 21.0, True),
        ("cool", None, 20.5, False),
        ("off", "heating", 20.0, False),
        ("fan_only", "fan", 20.0, False),
        ("heat", "heating", None, False),
        ("heat", "heating", "unknown", False),
    ],
)
def test_runs_by_itself(mode, action, reading, expected):
    hass = _make_hass("climate.ac", mode)
    hass.states.get.return_value.attributes = {
        "hvac_action": action,
        "current_temperature": reading,
        "temperature": 21.0,
    }
    assert runs_by_itself(hass, "climate.ac", set()) is expected


def test_runs_by_itself_without_state():
    assert runs_by_itself(_make_hass_no_state(), "climate.ac", set()) is False


@pytest.mark.parametrize("mode", ["heat", "cool"])
@pytest.mark.parametrize(("unit", "setpoint", "margin"), [("°C", 21.0, 1.0), ("°F", 70.0, 1.8)])
def test_a_device_that_reports_idle_is_believed_a_little_past_its_setpoint(mode, unit, setpoint, margin):
    """A unit that regulates past its setpoint; far past it another room's run is what it reports."""
    hass = _make_hass("climate.ac", mode)
    hass.config.units.temperature_unit = unit
    sign = 1 if mode == "heat" else -1
    attributes = {"hvac_action": f"{mode}ing", "temperature": setpoint}
    hass.states.get.return_value.attributes = attributes
    reports_idle: set[str] = set()

    def runs(past: float) -> bool:
        attributes["current_temperature"] = setpoint + sign * past
        return runs_by_itself(hass, "climate.ac", reports_idle)

    assert runs(margin - 0.2) is False
    attributes["hvac_action"] = "idle"
    assert runs(0) is False
    attributes["hvac_action"] = f"{mode}ing"
    assert runs(margin - 0.2) is True
    assert runs(margin + 0.2) is False
