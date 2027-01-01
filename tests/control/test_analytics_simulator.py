"""Tests for analytics_simulator.py."""

from __future__ import annotations

import time

import pytest

from custom_components.roommind.control.analytics_simulator import (
    _relabel_heating_contrib,
    _simulate_bangbang,
    _simulate_mpc,
    _simulate_window_open,
    build_forecast_outdoor_series,
    build_forecast_solar_series,
    compute_observed_idle_rate,
    compute_step_contributions,
    simulate_prediction,
)
from custom_components.roommind.control.thermal_model import RCModel, ThermalEKF

# ---------------------------------------------------------------------------
# compute_observed_idle_rate
# ---------------------------------------------------------------------------


class TestComputeObservedIdleRate:
    """Tests for compute_observed_idle_rate."""

    def test_empty_points_returns_none(self):
        """Empty list → None."""
        assert compute_observed_idle_rate([]) is None

    def test_insufficient_idle_points_returns_none(self):
        """Fewer than 2 idle points in last hour → None."""
        now = time.time()
        points = [
            {"ts": now - 100, "room_temp": 20.0, "mode": "idle"},
        ]
        assert compute_observed_idle_rate(points) is None

    def test_no_idle_points_returns_none(self):
        """Only heating points → None."""
        now = time.time()
        points = [
            {"ts": now - 600, "room_temp": 20.0, "mode": "heating"},
            {"ts": now - 300, "room_temp": 21.0, "mode": "heating"},
        ]
        assert compute_observed_idle_rate(points) is None

    def test_normal_idle_rate_computation(self):
        """Known idle rate: 1°C drop over 600s → rate_per_5min = -0.5."""
        now = time.time()
        points = [
            {"ts": now - 600, "room_temp": 21.0, "mode": "idle"},
            {"ts": now - 300, "room_temp": 20.5, "mode": "idle"},
            {"ts": now - 0, "room_temp": 20.0, "mode": "idle"},
        ]
        rate = compute_observed_idle_rate(points)
        assert rate is not None
        # -1.0°C over 600s = -1/600 per sec → ×300 = -0.5 per 5 min
        assert abs(rate - (-0.5)) < 0.01

    def test_rising_idle_rate(self):
        """Idle rate can be positive (warm room cooling down → room warming up in sun)."""
        now = time.time()
        points = [
            {"ts": now - 600, "room_temp": 20.0, "mode": "idle"},
            {"ts": now - 0, "room_temp": 21.0, "mode": "idle"},
        ]
        rate = compute_observed_idle_rate(points)
        assert rate is not None
        assert rate > 0

    def test_points_older_than_1h_ignored(self):
        """Points older than 1 hour are excluded."""
        now = time.time()
        points = [
            {"ts": now - 7200, "room_temp": 25.0, "mode": "idle"},  # 2h ago
            {"ts": now - 300, "room_temp": 20.0, "mode": "idle"},
        ]
        # Only 1 idle point within the hour → None
        assert compute_observed_idle_rate(points) is None

    def test_empty_mode_treated_as_idle(self):
        """Empty string mode is treated as idle."""
        now = time.time()
        points = [
            {"ts": now - 600, "room_temp": 21.0, "mode": ""},
            {"ts": now - 0, "room_temp": 20.0, "mode": ""},
        ]
        rate = compute_observed_idle_rate(points)
        assert rate is not None

    def test_very_close_timestamps_returns_none(self):
        """Points within 60s of each other → None (dt_sec <= 60)."""
        now = time.time()
        points = [
            {"ts": now - 30, "room_temp": 20.0, "mode": "idle"},
            {"ts": now - 0, "room_temp": 19.9, "mode": "idle"},
        ]
        assert compute_observed_idle_rate(points) is None


# ---------------------------------------------------------------------------
# build_forecast_outdoor_series
# ---------------------------------------------------------------------------


class TestBuildForecastOutdoorSeries:
    """Tests for build_forecast_outdoor_series."""

    def test_with_forecast_data(self):
        """Block 0 = current_outdoor, remaining blocks within forecast[0]'s hour."""
        forecast = [
            {"temperature": 5.0},
            {"temperature": 6.0},
            {"temperature": 7.0},
        ]
        result = build_forecast_outdoor_series(forecast, 10.0, 3)
        assert result == [10.0, 5.0, 5.0]

    def test_without_forecast_fallback(self):
        """No forecast → constant current outdoor."""
        result = build_forecast_outdoor_series([], 10.0, 5)
        assert result == [10.0] * 5

    def test_forecast_shorter_than_n_blocks_padded(self):
        """Short forecast: last forecast value pads the tail past expansion."""
        forecast = [
            {"temperature": 5.0},
            {"temperature": 6.0},
        ]
        result = build_forecast_outdoor_series(forecast, 10.0, 5)
        # n_blocks=5 stays within forecast[0]'s hour after block 0 (sensor)
        assert result == [10.0, 5.0, 5.0, 5.0, 5.0]

    def test_forecast_longer_than_n_blocks_truncated(self):
        """n_blocks smaller than one hourly slot stays within forecast[0]."""
        forecast = [{"temperature": float(i)} for i in range(10)]
        result = build_forecast_outdoor_series(forecast, 10.0, 3)
        # Block 0 = sensor; blocks 1-2 still within forecast[0]'s hour
        assert result == [10.0, 0.0, 0.0]

    def test_missing_temperature_key_uses_current(self):
        """Forecast entry without 'temperature' falls back to current_outdoor."""
        forecast = [
            {"temperature": 5.0},
            {"condition": "cloudy"},
            {"temperature": 7.0},
        ]
        result = build_forecast_outdoor_series(forecast, 10.0, 3)
        # n_blocks=3 stays within forecast[0]'s hour; block 0 = current_outdoor
        assert result == [10.0, 5.0, 5.0]

    def test_none_forecast_same_as_empty(self):
        """None forecast treated like empty list."""
        result = build_forecast_outdoor_series(None, 8.0, 4)
        assert result == [8.0] * 4

    def test_empty_forecast_single_block(self):
        """With single forecast entry and n_blocks=1, block 0 = current_outdoor."""
        forecast = [{"temperature": 3.0}]
        result = build_forecast_outdoor_series(forecast, 10.0, 1)
        assert result == [10.0]

    def test_block_zero_is_current_outdoor(self):
        """Block 0 always uses current_outdoor (sensor), not forecast[0]."""
        forecast = [{"temperature": 15.6}, {"temperature": 14.0}]
        result = build_forecast_outdoor_series(forecast, 20.67, 6)
        assert result == [20.67, 15.6, 15.6, 15.6, 15.6, 15.6]

    def test_without_reading_block_zero_keeps_the_forecast(self):
        """No outdoor reading: the forecast is better than the placeholder, as in the controller (#464)."""
        forecast = [{"temperature": 25.0}, {}]
        result = build_forecast_outdoor_series(forecast, None, 24)
        assert result == [25.0] * 12 + [10.0] * 12

    def test_without_reading_or_forecast_uses_the_placeholder(self):
        assert build_forecast_outdoor_series(None, None, 3) == [10.0] * 3

    def test_hourly_expansion_to_blocks(self):
        """Each hourly forecast entry covers 60 // PLAN_DT_MINUTES blocks."""
        forecast = [{"temperature": 5.0}, {"temperature": 6.0}]
        result = build_forecast_outdoor_series(forecast, 10.0, 24)
        # First hour: sensor + 11 of forecast[0]; second hour: 12 of forecast[1]
        assert result == [10.0] + [5.0] * 11 + [6.0] * 12


# ---------------------------------------------------------------------------
# build_forecast_solar_series
# ---------------------------------------------------------------------------


class TestBuildForecastSolarSeries:
    """Tests for build_forecast_solar_series."""

    def test_zero_lat_lon_returns_none(self):
        """Lat=0, lon=0 → None (no location)."""
        result = build_forecast_solar_series(0.0, 0.0, [], 12)
        assert result is None

    def test_with_valid_location_returns_list(self):
        """Valid lat/lon → returns a list of floats."""
        result = build_forecast_solar_series(48.0, 11.0, [], 12)
        assert result is not None
        assert isinstance(result, list)
        assert len(result) == 12

    def test_with_forecast_cloud_coverage(self):
        """Forecast with cloud_coverage is used for attenuation."""
        forecast = [{"cloud_coverage": 50}] * 5
        result = build_forecast_solar_series(48.0, 11.0, forecast, 12)
        assert result is not None
        assert len(result) == 12

    def test_solar_values_non_negative(self):
        """Solar values should all be >= 0."""
        result = build_forecast_solar_series(48.0, 11.0, [], 24)
        assert result is not None
        assert all(v >= 0.0 for v in result)

    @pytest.mark.freeze_time("2026-06-21 12:00:00", tz_offset=0)
    def test_hourly_clouds_expanded_per_block(self):
        """Hourly cloud_coverage is expanded to one value per 5-min block.

        Without expansion, only one block per forecast entry would carry the
        cloud value (the rest defaulting to clear-sky). With expansion, the
        first hour stays clear and the second hour stays fully cloudy.

        Time is frozen to solar noon so both hours have the sun well above the
        horizon; otherwise the series starts from wall-clock time and near
        sunrise hour 2's higher sun can exceed hour 1's, flaking the assertion.
        """
        forecast = [{"cloud_coverage": 0}, {"cloud_coverage": 100}]
        result = build_forecast_solar_series(48.0, 11.0, forecast, 24)
        assert result is not None
        assert len(result) == 24
        hour1_mean = sum(result[:12]) / 12
        hour2_mean = sum(result[12:]) / 12
        assert hour1_mean > hour2_mean


# ---------------------------------------------------------------------------
# _simulate_mpc
# ---------------------------------------------------------------------------


class TestSimulateMPC:
    """Tests for _simulate_mpc."""

    def test_runs_without_error(self):
        """Basic MPC simulation produces correct length output."""
        model = RCModel(C=1.0, U=0.5, Q_heat=50.0, Q_cool=50.0, Q_solar=0.0)
        target_forecast = [{"target_temp": 21.0}] * 10
        outdoor_series = [5.0] * 10
        room_config = {
            "thermostats": ["climate.trv"],
            "acs": [],
            "devices": [{"entity_id": "climate.trv", "type": "trv", "role": "auto", "heating_system_type": ""}],
            "climate_mode": "auto",
        }
        settings = {"comfort_weight": 70}
        result = _simulate_mpc(
            model,
            target_forecast,
            outdoor_series,
            current_temp=18.0,
            room_config=room_config,
            settings=settings,
        )
        assert len(result) == 10
        assert all(isinstance(t, float) for t in result)

    def test_heating_increases_temperature(self):
        """Cold room with heating available should show temperature increase."""
        model = RCModel(C=1.0, U=0.5, Q_heat=100.0, Q_cool=50.0, Q_solar=0.0)
        target_forecast = [{"target_temp": 21.0}] * 20
        outdoor_series = [5.0] * 20
        room_config = {
            "thermostats": ["climate.trv"],
            "acs": [],
            "devices": [{"entity_id": "climate.trv", "type": "trv", "role": "auto", "heating_system_type": ""}],
            "climate_mode": "auto",
        }
        settings = {"comfort_weight": 70}
        result = _simulate_mpc(
            model,
            target_forecast,
            outdoor_series,
            current_temp=15.0,
            room_config=room_config,
            settings=settings,
        )
        # Temperature should increase when starting cold
        assert result[-1] > 15.0

    def test_with_solar_series(self):
        """Solar series is accepted without error."""
        model = RCModel(C=1.0, U=0.5, Q_heat=5.0, Q_cool=5.0, Q_solar=10.0)
        target_forecast = [{"target_temp": 21.0}] * 5
        outdoor_series = [10.0] * 5
        solar_series = [0.3, 0.4, 0.5, 0.4, 0.3]
        room_config = {
            "thermostats": ["climate.trv"],
            "acs": [],
            "devices": [{"entity_id": "climate.trv", "type": "trv", "role": "auto", "heating_system_type": ""}],
            "climate_mode": "auto",
        }
        settings = {"comfort_weight": 70}
        result_with_solar = _simulate_mpc(
            model,
            target_forecast,
            outdoor_series,
            current_temp=20.0,
            room_config=room_config,
            settings=settings,
            solar_series=solar_series,
        )
        result_no_solar = _simulate_mpc(
            model,
            target_forecast,
            outdoor_series,
            current_temp=20.0,
            room_config=room_config,
            settings=settings,
        )
        assert len(result_with_solar) == 5
        # Solar gain should produce higher temperatures
        assert result_with_solar[-1] > result_no_solar[-1]

    def test_temperatures_clamped(self):
        """Output temps are clamped between 5 and 40."""
        model = RCModel(C=1.0, U=0.5, Q_heat=50.0, Q_cool=50.0, Q_solar=0.0)
        target_forecast = [{"target_temp": 21.0}] * 5
        outdoor_series = [5.0] * 5
        room_config = {
            "thermostats": ["climate.trv"],
            "acs": [],
            "devices": [{"entity_id": "climate.trv", "type": "trv", "role": "auto", "heating_system_type": ""}],
            "climate_mode": "auto",
        }
        settings = {}
        result = _simulate_mpc(
            model,
            target_forecast,
            outdoor_series,
            current_temp=20.0,
            room_config=room_config,
            settings=settings,
        )
        assert all(5.0 <= t <= 40.0 for t in result)

    def test_no_devices_stays_near_idle(self):
        """No thermostats or ACs → all idle, temperature drifts toward outdoor."""
        model = RCModel(C=1.0, U=0.5, Q_heat=50.0, Q_cool=50.0, Q_solar=0.0)
        target_forecast = [{"target_temp": 21.0}] * 10
        outdoor_series = [5.0] * 10
        room_config = {
            "thermostats": [],
            "acs": [],
            "devices": [],
            "climate_mode": "auto",
        }
        settings = {}
        result = _simulate_mpc(
            model,
            target_forecast,
            outdoor_series,
            current_temp=20.0,
            room_config=room_config,
            settings=settings,
        )
        # Without devices, temp should drift downward toward outdoor
        assert result[-1] < 20.0


# ---------------------------------------------------------------------------
# _simulate_bangbang
# ---------------------------------------------------------------------------


class TestSimulateBangbang:
    """Tests for _simulate_bangbang."""

    def test_basic_heating_scenario(self):
        """Cold room with thermostats → temperature should increase."""
        model = RCModel(C=1.0, U=0.5, Q_heat=100.0, Q_cool=50.0, Q_solar=0.0)
        target_forecast = [{"target_temp": 21.0}] * 20
        outdoor_series = [5.0] * 20
        room_config = {
            "thermostats": ["climate.trv"],
            "acs": [],
            "devices": [{"entity_id": "climate.trv", "type": "trv", "role": "auto", "heating_system_type": ""}],
            "climate_mode": "auto",
        }
        all_points: list[dict] = []
        result = _simulate_bangbang(
            model,
            target_forecast,
            outdoor_series,
            current_temp=15.0,
            room_config=room_config,
            all_points=all_points,
        )
        assert len(result) == 20
        # Should warm up from 15°C
        assert result[-1] > 15.0

    def test_mode_stickiness_minimum_run(self):
        """Once heating starts, minimum run time enforced (2 blocks)."""
        model = RCModel(C=1.0, U=5.0, Q_heat=120.0, Q_cool=50.0, Q_solar=0.0)
        target_forecast = [{"target_temp": 21.0}] * 5
        outdoor_series = [5.0] * 5
        room_config = {
            "thermostats": ["climate.trv"],
            "acs": [],
            "devices": [{"entity_id": "climate.trv", "type": "trv", "role": "auto", "heating_system_type": ""}],
            "climate_mode": "auto",
        }
        all_points: list[dict] = []
        # Start below target - hysteresis (20.8 - 0.2 = below triggers heating)
        result = _simulate_bangbang(
            model,
            target_forecast,
            outdoor_series,
            current_temp=18.0,
            room_config=room_config,
            all_points=all_points,
        )
        assert len(result) == 5
        # With strong heating (Q_heat=120, U=5.0), temp exceeds target after 1 block,
        # min_run=2 keeps the second block heating while below target + hard ceiling.
        assert result[0] > 18.0, "Block 1 should heat"
        assert result[0] < 21.0 + 1.0
        assert result[1] > result[0], "Block 2 should still heat (min_run stickiness)"

    def test_cooling_scenario(self):
        """Hot room with ACs → temperature should decrease."""
        model = RCModel(C=1.0, U=0.5, Q_heat=50.0, Q_cool=100.0, Q_solar=0.0)
        target_forecast = [{"target_temp": 22.0}] * 20
        outdoor_series = [30.0] * 20
        room_config = {
            "thermostats": [],
            "acs": ["climate.ac"],
            "devices": [{"entity_id": "climate.ac", "type": "ac", "role": "auto", "heating_system_type": ""}],
            "climate_mode": "auto",
        }
        all_points: list[dict] = []
        result = _simulate_bangbang(
            model,
            target_forecast,
            outdoor_series,
            current_temp=28.0,
            room_config=room_config,
            all_points=all_points,
        )
        # Should cool down from 28°C
        assert result[-1] < 28.0

    def test_idle_rate_cap_applied(self):
        """Observed idle rate caps how fast temperature can drift in idle mode."""
        model = RCModel(C=1.0, U=5.0, Q_heat=50.0, Q_cool=50.0, Q_solar=0.0)
        target_forecast = [{"target_temp": 21.0}] * 5
        outdoor_series = [5.0] * 5
        room_config = {
            "thermostats": [],
            "acs": [],
            "devices": [],
            "climate_mode": "auto",
        }
        # Create idle rate observations (slow drift)
        now = time.time()
        all_points = [
            {"ts": now - 600, "room_temp": 20.0, "mode": "idle"},
            {"ts": now - 0, "room_temp": 19.9, "mode": "idle"},
        ]
        # The model has high U → would predict fast drift, but idle rate caps it
        result_capped = _simulate_bangbang(
            model,
            target_forecast,
            outdoor_series,
            current_temp=20.0,
            room_config=room_config,
            all_points=all_points,
        )
        # Without cap (empty points → no cap)
        result_uncapped = _simulate_bangbang(
            model,
            target_forecast,
            outdoor_series,
            current_temp=20.0,
            room_config=room_config,
            all_points=[],
        )
        # Capped should drift less aggressively than uncapped
        assert result_capped[-1] >= result_uncapped[-1]

    def test_temperatures_clamped(self):
        """Output temps are clamped between 5 and 40."""
        model = RCModel(C=1.0, U=0.5, Q_heat=50.0, Q_cool=50.0, Q_solar=0.0)
        target_forecast = [{"target_temp": 21.0}] * 5
        outdoor_series = [5.0] * 5
        room_config = {
            "thermostats": ["climate.trv"],
            "acs": [],
            "devices": [{"entity_id": "climate.trv", "type": "trv", "role": "auto", "heating_system_type": ""}],
            "climate_mode": "auto",
        }
        result = _simulate_bangbang(
            model,
            target_forecast,
            outdoor_series,
            current_temp=20.0,
            room_config=room_config,
            all_points=[],
        )
        assert all(5.0 <= t <= 40.0 for t in result)

    def test_with_solar_series(self):
        """Solar series is accepted and affects prediction."""
        model = RCModel(C=1.0, U=0.5, Q_heat=50.0, Q_cool=50.0, Q_solar=50.0)
        target_forecast = [{"target_temp": 21.0}] * 5
        outdoor_series = [5.0] * 5
        solar_series = [0.5, 0.5, 0.5, 0.5, 0.5]
        room_config = {
            "thermostats": [],
            "acs": [],
            "devices": [],
            "climate_mode": "auto",
        }
        result_with_solar = _simulate_bangbang(
            model,
            target_forecast,
            outdoor_series,
            current_temp=20.0,
            room_config=room_config,
            all_points=[],
            solar_series=solar_series,
        )
        result_no_solar = _simulate_bangbang(
            model,
            target_forecast,
            outdoor_series,
            current_temp=20.0,
            room_config=room_config,
            all_points=[],
        )
        # Solar gain should raise temperatures compared to no solar
        assert result_with_solar[-1] > result_no_solar[-1]

    def test_hysteresis_prevents_short_cycling(self):
        """At target temp (within hysteresis), stays idle — no heating triggered."""
        model = RCModel(C=1.0, U=0.01, Q_heat=50.0, Q_cool=50.0, Q_solar=0.0)
        # Current temp is 20.9, target 21.0 → within 0.2°C hysteresis
        target_forecast = [{"target_temp": 21.0}] * 5
        outdoor_series = [20.0] * 5  # mild outdoor, minimal drift
        room_config = {
            "thermostats": ["climate.trv"],
            "acs": [],
            "devices": [{"entity_id": "climate.trv", "type": "trv", "role": "auto", "heating_system_type": ""}],
            "climate_mode": "auto",
        }
        result = _simulate_bangbang(
            model,
            target_forecast,
            outdoor_series,
            current_temp=20.9,
            room_config=room_config,
            all_points=[],
        )
        # Within hysteresis, should stay approximately the same (idle)
        # Not heating aggressively
        assert all(t < 22.0 for t in result)

    def test_both_targets_none_forces_idle(self):
        """Both heat_target and cool_target None → force idle (lines 327-328)."""
        model = RCModel(C=1.0, U=0.5, Q_heat=100.0, Q_cool=100.0, Q_solar=0.0)
        target_forecast = [
            {"target_temp": None, "heat_target": None, "cool_target": None},
        ] * 5
        outdoor_series = [10.0] * 5
        room_config = {
            "thermostats": ["climate.trv"],
            "acs": ["climate.ac"],
            "devices": [
                {"entity_id": "climate.trv", "type": "trv", "role": "auto", "heating_system_type": ""},
                {"entity_id": "climate.ac", "type": "ac", "role": "auto", "heating_system_type": ""},
            ],
            "climate_mode": "auto",
        }
        result = _simulate_bangbang(
            model,
            target_forecast,
            outdoor_series,
            current_temp=15.0,
            room_config=room_config,
            all_points=[],
        )
        assert len(result) == 5
        # Should drift toward outdoor (idle), not heat
        assert result[-1] < 15.0

    def test_idle_rate_cap_positive_direction(self):
        """Observed positive idle rate caps upward drift (lines 364-365)."""
        model = RCModel(C=1.0, U=5.0, Q_heat=50.0, Q_cool=50.0, Q_solar=0.0)
        target_forecast = [{"target_temp": 21.0}] * 5
        outdoor_series = [30.0] * 5  # hot outdoor → model wants to push temp up fast
        room_config = {
            "thermostats": [],
            "acs": [],
            "devices": [],
            "climate_mode": "auto",
        }
        now = time.time()
        # Slow upward drift observed: +0.1°C over 600s
        all_points = [
            {"ts": now - 600, "room_temp": 20.0, "mode": "idle"},
            {"ts": now - 0, "room_temp": 20.1, "mode": "idle"},
        ]
        result_capped = _simulate_bangbang(
            model,
            target_forecast,
            outdoor_series,
            current_temp=20.0,
            room_config=room_config,
            all_points=all_points,
        )
        result_uncapped = _simulate_bangbang(
            model,
            target_forecast,
            outdoor_series,
            current_temp=20.0,
            room_config=room_config,
            all_points=[],
        )
        # Capped should rise less aggressively than uncapped
        assert result_capped[-1] <= result_uncapped[-1]

    def test_residual_heat_in_bangbang(self):
        """Residual heat decays through simulated mode transitions (lines 379-380)."""
        model = RCModel(C=1.0, U=0.5, Q_heat=100.0, Q_cool=50.0, Q_solar=0.0)
        target_forecast = [{"target_temp": 25.0}] * 10
        outdoor_series = [10.0] * 10
        room_config = {
            "thermostats": ["climate.trv"],
            "acs": [],
            "devices": [{"entity_id": "climate.trv", "type": "trv", "role": "auto", "heating_system_type": ""}],
            "climate_mode": "auto",
        }
        # With residual heat from underfloor heating
        result_with_residual = _simulate_bangbang(
            model,
            target_forecast,
            outdoor_series,
            current_temp=20.0,
            room_config=room_config,
            all_points=[],
            q_residual=0.5,
            heating_system_type="underfloor",
            heating_duration_minutes=60.0,
            last_power_fraction=1.0,
        )
        result_no_residual = _simulate_bangbang(
            model,
            target_forecast,
            outdoor_series,
            current_temp=20.0,
            room_config=room_config,
            all_points=[],
        )
        assert len(result_with_residual) == 10
        assert len(result_no_residual) == 10
        # Residual heat should produce higher temperatures at some point
        assert any(r > n for r, n in zip(result_with_residual, result_no_residual, strict=True)), (
            "Residual heat should raise temperatures compared to no residual"
        )


# ---------------------------------------------------------------------------
# simulate_prediction — dispatch
# ---------------------------------------------------------------------------


class TestSimulatePrediction:
    """Tests for simulate_prediction dispatch (lines 111-123)."""

    def test_window_open_dispatches_to_window_sim(self):
        """window_open=True → _simulate_window_open path."""
        model = RCModel(C=1.0, U=0.5, Q_heat=50.0, Q_cool=50.0, Q_solar=0.0)
        est = ThermalEKF()
        target_forecast = [{"target_temp": 21.0}] * 5
        outdoor_series = [5.0] * 5
        result = simulate_prediction(
            model=model,
            estimator=est,
            target_forecast=target_forecast,
            outdoor_series=outdoor_series,
            current_temp=20.0,
            window_open=True,
            mpc_active=False,
            room_config={},
            settings={},
            all_points=[],
        )
        assert len(result) == 5
        assert all(-10 < t < 60 for t in result)
        # Window open with cold outdoor: temps should drift toward outdoor_temp (5.0)
        assert result[-1] < 20.0

    def test_mpc_active_dispatches_to_mpc_sim(self):
        """mpc_active=True, window_open=False → _simulate_mpc path."""
        model = RCModel(C=1.0, U=0.5, Q_heat=50.0, Q_cool=50.0, Q_solar=0.0)
        est = ThermalEKF()
        target_forecast = [{"target_temp": 21.0}] * 5
        outdoor_series = [5.0] * 5
        room_config = {
            "thermostats": ["climate.trv"],
            "acs": [],
            "devices": [{"entity_id": "climate.trv", "type": "trv", "role": "auto", "heating_system_type": ""}],
            "climate_mode": "auto",
        }
        result = simulate_prediction(
            model=model,
            estimator=est,
            target_forecast=target_forecast,
            outdoor_series=outdoor_series,
            current_temp=18.0,
            window_open=False,
            mpc_active=True,
            room_config=room_config,
            settings={},
            all_points=[],
        )
        assert len(result) == 5
        assert all(-10 < t < 60 for t in result)
        # Heating scenario: temps should be >= initial temp
        assert result[-1] >= 18.0

    def test_fallback_dispatches_to_bangbang(self):
        """Neither window_open nor mpc_active → bangbang path."""
        model = RCModel(C=1.0, U=0.5, Q_heat=50.0, Q_cool=50.0, Q_solar=0.0)
        est = ThermalEKF()
        target_forecast = [{"target_temp": 21.0}] * 5
        outdoor_series = [5.0] * 5
        room_config = {
            "thermostats": ["climate.trv"],
            "acs": [],
            "devices": [{"entity_id": "climate.trv", "type": "trv", "role": "auto", "heating_system_type": ""}],
            "climate_mode": "auto",
        }
        result = simulate_prediction(
            model=model,
            estimator=est,
            target_forecast=target_forecast,
            outdoor_series=outdoor_series,
            current_temp=18.0,
            window_open=False,
            mpc_active=False,
            room_config=room_config,
            settings={},
            all_points=[],
        )
        assert len(result) == 5
        assert all(-10 < t < 60 for t in result)
        # Heating scenario (bangbang): temps should be >= initial temp
        assert result[-1] >= 18.0


# ---------------------------------------------------------------------------
# _simulate_window_open
# ---------------------------------------------------------------------------


class TestSimulateWindowOpen:
    """Tests for _simulate_window_open (lines 140-147)."""

    def test_basic_window_open_simulation(self):
        """Window open → temperature drifts toward outdoor."""
        model = RCModel(C=1.0, U=0.5, Q_heat=50.0, Q_cool=50.0, Q_solar=0.0)
        est = ThermalEKF()
        target_forecast = [{"target_temp": 21.0}] * 10
        outdoor_series = [5.0] * 10
        result = _simulate_window_open(model, est, target_forecast, outdoor_series, 20.0)
        assert len(result) == 10
        # Temp should drift toward outdoor (5°C)
        assert result[-1] < 20.0
        # Clamped between 5 and 40
        assert all(5.0 <= t <= 40.0 for t in result)

    def test_window_open_warm_outdoor(self):
        """Window open with warm outdoor → temperature rises."""
        model = RCModel(C=1.0, U=0.5, Q_heat=50.0, Q_cool=50.0, Q_solar=0.0)
        est = ThermalEKF()
        target_forecast = [{"target_temp": 21.0}] * 10
        outdoor_series = [30.0] * 10
        result = _simulate_window_open(model, est, target_forecast, outdoor_series, 20.0)
        assert result[-1] > 20.0


# ---------------------------------------------------------------------------
# _simulate_mpc — additional edge cases
# ---------------------------------------------------------------------------


class TestSimulateMPCEdgeCases:
    """Additional MPC simulation tests for uncovered lines."""

    def test_both_targets_none_forces_idle(self):
        """Both targets None → force idle (lines 202-203)."""
        model = RCModel(C=1.0, U=0.5, Q_heat=100.0, Q_cool=100.0, Q_solar=0.0)
        target_forecast = [
            {"target_temp": None, "heat_target": None, "cool_target": None},
        ] * 5
        outdoor_series = [10.0] * 5
        room_config = {
            "thermostats": ["climate.trv"],
            "acs": ["climate.ac"],
            "devices": [
                {"entity_id": "climate.trv", "type": "trv", "role": "auto", "heating_system_type": ""},
                {"entity_id": "climate.ac", "type": "ac", "role": "auto", "heating_system_type": ""},
            ],
            "climate_mode": "auto",
        }
        result = _simulate_mpc(
            model,
            target_forecast,
            outdoor_series,
            current_temp=15.0,
            room_config=room_config,
            settings={},
        )
        assert len(result) == 5
        # Should drift toward outdoor (all idle)
        assert result[-1] < 15.0

    def test_ufh_run_follows_the_controller_not_a_full_power_min_run(self):
        """The controller keeps UFH heating at the optimizer's proportional power; the
        prediction used to force full power for the whole min run and overshot by ~3 K."""
        model = RCModel(C=1.0, U=5.0, Q_heat=120.0, Q_cool=50.0, Q_solar=0.0)
        target_forecast = [{"target_temp": 21.0, "heat_target": 21.0, "cool_target": 24.0}] * 10
        room_config = {
            "thermostats": ["climate.trv"],
            "acs": [],
            "devices": [{"entity_id": "climate.trv", "type": "trv", "role": "auto", "heating_system_type": ""}],
            "climate_mode": "auto",
        }
        result = _simulate_mpc(
            model,
            target_forecast,
            [5.0] * 10,
            current_temp=15.0,
            room_config=room_config,
            settings={},
            heating_system_type="underfloor",
        )
        assert len(result) == 10
        assert result[0] > 15.0
        assert max(result) < 21.5
        assert result[-1] == pytest.approx(21.0, abs=0.2)

    def test_cooling_action_applies_negative_q(self):
        """Cooling action → Q = -(pf * Q_cool) (line 249)."""
        model = RCModel(C=1.0, U=0.5, Q_heat=50.0, Q_cool=100.0, Q_solar=0.0)
        target_forecast = [{"target_temp": 22.0, "heat_target": 20.0, "cool_target": 22.0}] * 20
        outdoor_series = [30.0] * 20
        room_config = {
            "thermostats": [],
            "acs": ["climate.ac"],
            "devices": [{"entity_id": "climate.ac", "type": "ac", "role": "auto", "heating_system_type": ""}],
            "climate_mode": "auto",
        }
        result = _simulate_mpc(
            model,
            target_forecast,
            outdoor_series,
            current_temp=28.0,
            room_config=room_config,
            settings={},
        )
        assert len(result) == 20
        # Should cool down from 28
        assert result[-1] < 28.0

    def test_residual_heat_in_mpc(self):
        """Residual heat tracking through MPC simulation (lines 271-272)."""
        model = RCModel(C=1.0, U=0.5, Q_heat=100.0, Q_cool=50.0, Q_solar=0.0)
        target_forecast = [{"target_temp": 25.0, "heat_target": 25.0, "cool_target": 28.0}] * 10
        outdoor_series = [10.0] * 10
        room_config = {
            "thermostats": ["climate.trv"],
            "acs": [],
            "devices": [{"entity_id": "climate.trv", "type": "trv", "role": "auto", "heating_system_type": ""}],
            "climate_mode": "auto",
        }
        result_with_residual = _simulate_mpc(
            model,
            target_forecast,
            outdoor_series,
            current_temp=20.0,
            room_config=room_config,
            settings={},
            q_residual=0.5,
            heating_system_type="underfloor",
            heating_duration_minutes=60.0,
            last_power_fraction=1.0,
        )
        result_no_residual = _simulate_mpc(
            model,
            target_forecast,
            outdoor_series,
            current_temp=20.0,
            room_config=room_config,
            settings={},
        )
        assert len(result_with_residual) == 10
        assert len(result_no_residual) == 10
        # Residual heat should produce higher temperatures at some point
        assert any(r > n for r, n in zip(result_with_residual, result_no_residual, strict=True)), (
            "Residual heat should raise temperatures compared to no residual"
        )

    def test_residual_series_built_when_active(self):
        """Residual series is built for optimizer when q_residual > 0 (line 229)."""
        model = RCModel(C=1.0, U=0.5, Q_heat=100.0, Q_cool=50.0, Q_solar=0.0)
        target_forecast = [{"target_temp": 21.0, "heat_target": 21.0, "cool_target": 24.0}] * 5
        outdoor_series = [10.0] * 5
        room_config = {
            "thermostats": ["climate.trv"],
            "acs": [],
            "devices": [{"entity_id": "climate.trv", "type": "trv", "role": "auto", "heating_system_type": ""}],
            "climate_mode": "auto",
        }
        # Start at target to force optimizer path (not stickiness)
        result_with_residual = _simulate_mpc(
            model,
            target_forecast,
            outdoor_series,
            current_temp=21.0,
            room_config=room_config,
            settings={},
            q_residual=0.3,
            heating_system_type="radiator",
            heating_duration_minutes=30.0,
            last_power_fraction=0.8,
        )
        result_no_residual = _simulate_mpc(
            model,
            target_forecast,
            outdoor_series,
            current_temp=21.0,
            room_config=room_config,
            settings={},
        )
        assert len(result_with_residual) == 5
        assert len(result_no_residual) == 5
        # Residual heat should affect output (higher temps at some point)
        assert any(r > n for r, n in zip(result_with_residual, result_no_residual, strict=True)), (
            "Residual series should raise temperatures compared to no residual"
        )


# ---------------------------------------------------------------------------
# Issue #131: analytics simulation reflects UFH pre-heating
# ---------------------------------------------------------------------------


def test_analytics_simulator_ufh_shows_preheat():
    """UFH simulation reaches/holds target earlier than empty-type baseline.

    Proves the UFH pre-heat fix propagates through the analytics simulator via
    the shared MPCOptimizer: the empty-type baseline stays at target longer
    before finally reacting, while UFH pre-heats and lifts T above target
    earlier.
    """
    # Mild conditions so the decision window (not the drift magnitude) is the
    # dominant signal in the comparison.
    model = RCModel(C=1.0, U=0.1, Q_heat=1.0, Q_cool=1.0, Q_solar=0.0)
    n_blocks = 24  # 2 hours
    target_forecast = [{"target_temp": 20.0, "heat_target": 20.0, "cool_target": 20.0}] * n_blocks
    outdoor_series = [12.0] * n_blocks

    def _config(hst):
        return {
            "thermostats": ["climate.trv"],
            "acs": [],
            "devices": [{"entity_id": "climate.trv", "type": "trv", "role": "auto", "heating_system_type": hst}],
            "climate_mode": "auto",
            "heating_system_type": hst,
        }

    settings = {"comfort_weight": 70}

    temps_ufh = _simulate_mpc(
        model,
        target_forecast,
        outdoor_series,
        current_temp=20.0,
        room_config=_config("underfloor"),
        settings=settings,
        heating_system_type="underfloor",
    )
    temps_empty = _simulate_mpc(
        model,
        target_forecast,
        outdoor_series,
        current_temp=20.0,
        room_config=_config(""),
        settings=settings,
        heating_system_type="",
    )

    assert len(temps_ufh) == n_blocks
    assert len(temps_empty) == n_blocks
    # UFH should hold the average temperature higher over the window (pre-heat
    # keeps it nearer target instead of letting drift accumulate first).
    avg_ufh = sum(temps_ufh) / len(temps_ufh)
    avg_empty = sum(temps_empty) / len(temps_empty)
    assert avg_ufh > avg_empty, (
        f"UFH avg temp {avg_ufh:.3f} should exceed empty-type avg {avg_empty:.3f} — UFH pre-heats, empty type waits"
    )


def _ac_room_config() -> dict:
    return {
        "thermostats": [],
        "acs": ["climate.ac"],
        "devices": [{"entity_id": "climate.ac", "type": "ac", "role": "auto", "heating_system_type": ""}],
        "climate_mode": "cool_only",
    }


@pytest.mark.parametrize("mpc_active", [True, False])
def test_rebound_charge_warms_the_idle_prediction(mpc_active):
    """A charged AC room rebounds in the analytics prediction too (both strategies)."""
    model = RCModel(C=1.0, U=0.02, Q_heat=3.0, Q_cool=2.0, Q_fast=20.0)
    # cool target far away: both strategies idle, only the rebound moves the room
    forecast = [{"target_temp": 30.0, "heat_target": None, "cool_target": 30.0}] * 6
    kwargs = dict(
        model=model,
        estimator=ThermalEKF(),
        target_forecast=forecast,
        outdoor_series=[24.0] * 6,
        current_temp=24.0,
        window_open=False,
        mpc_active=mpc_active,
        room_config=_ac_room_config(),
        settings={},
        all_points=[],
    )
    charged = simulate_prediction(**kwargs, q_rebound=0.8)
    plain = simulate_prediction(**kwargs)
    assert charged[0] > plain[0]


@pytest.mark.parametrize(
    ("run_system", "expected_type", "expected_min_run"),
    [(None, "underfloor", 6), ("", "", 2)],
)
def test_prediction_uses_the_run_system_of_the_heating_source(monkeypatch, run_system, expected_type, expected_min_run):
    """AC heating alone in an orchestrated UFH room: the prediction plans with AC run rules, like the controller."""
    import custom_components.roommind.control.analytics_simulator as sim_mod

    seen: dict = {}
    real_init = sim_mod.MPCOptimizer.__init__

    def spy_init(self, *args, **kwargs):
        seen.setdefault("type", kwargs.get("heating_system_type"))
        seen.setdefault("min_run", kwargs.get("min_run_blocks"))
        real_init(self, *args, **kwargs)

    monkeypatch.setattr(sim_mod.MPCOptimizer, "__init__", spy_init)
    room_config = {
        "devices": [{"entity_id": "climate.ufh", "type": "trv", "role": "auto", "heating_system_type": "underfloor"}],
        "climate_mode": "heat_only",
    }
    simulate_prediction(
        model=RCModel(C=1.0, U=0.05, Q_heat=3.0, Q_cool=0.0, Q_solar=0.0),
        estimator=ThermalEKF(),
        target_forecast=[{"target_temp": 21.0}] * 5,
        outdoor_series=[5.0] * 5,
        current_temp=20.0,
        window_open=False,
        mpc_active=True,
        room_config=room_config,
        settings={},
        all_points=[],
        heating_system_type="underfloor",
        run_system=run_system,
    )
    assert seen["type"] == expected_type
    assert seen["min_run"] == expected_min_run


@pytest.mark.parametrize(("devices", "expected"), [([], True), ([{"entity_id": "climate.trv", "type": "trv"}], False)])
def test_prediction_knows_when_acs_heat_alone(monkeypatch, devices, expected):
    """Like the controller: only a room heated by ACs alone gets the gentle heating fallback (#601)."""
    import custom_components.roommind.control.analytics_simulator as sim_mod

    seen: dict = {}
    real_init = sim_mod.MPCOptimizer.__init__

    def spy_init(self, *args, **kwargs):
        seen.setdefault("ac_heats_alone", kwargs.get("ac_heats_alone"))
        real_init(self, *args, **kwargs)

    monkeypatch.setattr(sim_mod.MPCOptimizer, "__init__", spy_init)
    room_config = {"devices": [{"entity_id": "climate.ac", "type": "ac"}, *devices], "climate_mode": "heat_only"}
    simulate_prediction(
        model=RCModel(C=1.0, U=0.05, Q_heat=3.0, Q_cool=0.0, Q_solar=0.0),
        estimator=ThermalEKF(),
        target_forecast=[{"target_temp": 21.0}] * 5,
        outdoor_series=[5.0] * 5,
        current_temp=20.0,
        window_open=False,
        mpc_active=True,
        room_config=room_config,
        settings={},
        all_points=[],
        acs_can_heat=True,
    )
    assert seen["ac_heats_alone"] is expected


def test_step_contributions_name_the_heating_and_the_window():
    """A heating step reports HVAC heat; an open window reports only the outdoor exchange."""
    model = RCModel(C=1.0, U=0.5, Q_heat=50.0, Q_cool=50.0, Q_solar=0.0)
    heating = compute_step_contributions(model, t_room=18.0, t_outdoor=5.0, q_active=50.0, dt_minutes=5.0)
    assert heating["hvac_heat"] > 0
    assert heating["envelope"] < 0
    window = compute_step_contributions(model, t_room=20.0, t_outdoor=5.0, q_active=0.0, dt_minutes=5.0, window_k=2.0)
    assert set(window) == {"envelope"}
    assert window["envelope"] < 0


@pytest.mark.parametrize(
    ("sources", "expected"),
    [
        (None, {"hvac_heat": 1.2}),
        ("primary", {"hvac_heat": 1.2}),
        ("secondary", {"hvac_heat_ac": 1.2}),
        ("both", {"hvac_heat": 0.6, "hvac_heat_ac": 0.6}),
    ],
)
def test_heating_contribution_follows_the_orchestrated_source(sources, expected):
    relabeled = _relabel_heating_contrib({"envelope": -0.2, "hvac_heat": 1.2}, sources)
    assert {k: relabeled[k] for k in expected} == expected
    assert "hvac_heat" not in relabeled or "hvac_heat" in expected
    assert "hvac_heat_ac" not in relabeled or "hvac_heat_ac" in expected


def test_prediction_steps_record_mode_and_the_rate_breakdown():
    """The chart reads mode and pred_contrib from the same steps as the predicted temperature."""
    model = RCModel(C=1.0, U=0.5, Q_heat=50.0, Q_cool=50.0, Q_solar=0.0)
    room_config = {
        "thermostats": ["climate.trv"],
        "acs": [],
        "devices": [{"entity_id": "climate.trv", "type": "trv", "role": "auto", "heating_system_type": ""}],
        "climate_mode": "auto",
    }
    meta: list[dict] = []
    temps = simulate_prediction(
        model=model,
        estimator=ThermalEKF(),
        target_forecast=[{"target_temp": 21.0}] * 5,
        outdoor_series=[5.0] * 5,
        current_temp=18.0,
        window_open=False,
        mpc_active=False,
        room_config=room_config,
        settings={},
        all_points=[],
        step_meta=meta,
    )
    assert len(meta) == len(temps) == 5
    assert meta[0]["mode"] == "heating"
    assert meta[0]["heating_power"] == 100
    assert meta[0]["pred_contrib"]["hvac_heat"] > 0
    assert meta[0]["active_heat_sources"] is None
