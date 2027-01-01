"""Tests for the electricity price signal."""

from __future__ import annotations

import math
import random
from datetime import UTC, datetime, timedelta

import pytest

from custom_components.roommind.const import TargetTemps
from custom_components.roommind.utils.price_utils import (
    LEVEL_CHEAP,
    LEVEL_EXPENSIVE,
    LEVEL_NORMAL,
    PRICE_LOOKAHEAD_H,
    PriceSlot,
    _quantile,
    apply_price_shift,
    find_price_forecast,
    hourly,
    hourly_history,
    level_of,
    parse_price_forecast,
    price_thresholds,
    signal_from_state,
)

DAY = datetime(2026, 11, 9, tzinfo=UTC)
T0 = DAY.timestamp()
# Cheap night, expensive morning and evening
PATTERN = [20, 20, 20, 20, 20, 22, 30, 34, 30, 25, 24, 24, 24, 24, 24, 26, 30, 36, 38, 35, 28, 25, 22, 21]


def _nordpool(pattern=PATTERN, minutes=60):
    step = timedelta(minutes=minutes)
    out = []
    for i, price in enumerate(pattern):
        start = DAY + step * i
        out.append({"start": start.isoformat(), "end": (start + step).isoformat(), "value": price})
    return {"raw_today": out}


def test_parses_the_common_shapes():
    start = DAY.isoformat()
    shapes = [
        {"raw_today": [{"start": start, "end": (DAY + timedelta(hours=1)).isoformat(), "value": 10}]},
        {"data": [{"start_time": start, "end_time": (DAY + timedelta(hours=1)).isoformat(), "price_per_kwh": 10}]},
        {"prices": [{"time": start, "price": 10}, {"time": (DAY + timedelta(hours=1)).isoformat(), "price": 12}]},
        {"rates": [{"start": DAY, "end": DAY + timedelta(hours=1), "value_inc_vat": 10}]},
        {"forecast": [{"startsAt": int(T0 * 1000), "total": 10}]},
    ]
    for attrs in shapes:
        slots = parse_price_forecast(attrs)
        assert slots[0] == PriceSlot(T0, T0 + 3600, 10.0), attrs


def test_parse_merges_today_and_tomorrow_and_skips_junk():
    attrs = {
        "raw_today": [{"start": DAY.isoformat(), "value": 10}, {"start": "nonsense", "value": 3}, "x"],
        "raw_tomorrow": [{"start": (DAY + timedelta(hours=1)).isoformat(), "value": None}],
        "unrelated": [{"start": DAY.isoformat(), "value": 99}],
    }
    assert parse_price_forecast(attrs) == [PriceSlot(T0, T0 + 3600, 10.0)]


def _hours(pattern=PATTERN, first=0):
    return [(DAY + timedelta(hours=first + i), DAY + timedelta(hours=first + i + 1), p) for i, p in enumerate(pattern)]


def _iso(rows):
    return [[start.isoformat(), end.isoformat(), price] for start, end, price in rows]


@pytest.mark.parametrize(
    "attributes",
    [
        {"schedule_days": {"today": {"date": "2026-11-09", "status": "complete", "intervals": _iso(_hours())}}},
        {"tariff": _iso(_hours())},
        {"tariff": [[start.isoformat(), price] for start, _, price in _hours()]},
        {"tariff": {start.isoformat(): price for start, _, price in _hours()}},
        {"tariff": [{"from": start, "till": end, "price": price} for start, end, price in _hours()]},
        {"prices": {"today": [{"time": start.timestamp(), "price": price} for start, _, price in _hours()]}},
    ],
)
def test_finds_a_forecast_by_its_shape(attributes):
    signal = signal_from_state("sensor", "20", {"unit_of_measurement": "EUR/kWh", **attributes}, T0 + 3 * 3600)
    assert [s.price for s in signal.slots] == PATTERN
    assert signal.current_level == LEVEL_CHEAP


def test_a_found_forecast_joins_days_and_skips_a_selection():
    attributes = {
        "cheapest": [[DAY.isoformat(), (DAY + timedelta(hours=1)).isoformat(), 1]],
        "vandaag": _iso(_hours()),
        "morgen": _iso(_hours(first=24)),
    }
    assert [s.price for s in find_price_forecast(attributes, T0)] == PATTERN * 2


@pytest.mark.parametrize(
    "attributes",
    [
        {},
        {"tariff": None},
        {"tariff": {"today": {"intervals": "x"}, "tomorrow": [[1], [1, 2], "x"]}},
        # Cut short
        {"tariff": _iso(_hours(PATTERN[:10]))},
        # A gap
        {"tariff": _iso(_hours(PATTERN[:8]) + _hours(PATTERN[:8], first=10))},
        # Yesterday
        {"tariff": _iso(_hours(first=-24))},
        # Prices per day
        {"tariff": {(DAY + timedelta(days=d)).isoformat(): 20 + d for d in range(-6, 1)}},
        # Lists of times and prices side by side
        {"prices_today": {"start": [DAY.isoformat()], "value": [20], "truncated": True}},
    ],
)
def test_what_cannot_be_ranked_is_no_forecast(attributes):
    assert find_price_forecast(attributes, T0) == []
    history = [(T0 - (24 - h) * 3600, float(p)) for h, p in enumerate(PATTERN)]
    signal = signal_from_state("sensor", "38", attributes, T0, history)
    assert not signal.has_forecast
    assert signal.current_level == LEVEL_EXPENSIVE


def test_a_known_attribute_goes_before_a_found_one():
    attributes = {**_nordpool(), "other": _iso(_hours([99] * 24, first=24))}
    assert [s.price for s in signal_from_state("sensor", "20", attributes, T0).slots] == PATTERN


def test_quarter_hours_become_hourly_means():
    slots = parse_price_forecast(_nordpool([10, 20, 30, 40, 50, 50, 50, 50], minutes=15))
    assert hourly(slots) == [PriceSlot(T0, T0 + 3600, 25.0), PriceSlot(T0 + 3600, T0 + 7200, 50.0)]


def test_flat_tariff_has_no_levels():
    assert price_thresholds([25.0] * 24) is None
    assert price_thresholds([25.0, 25.5, 26.0] * 8) is None
    assert price_thresholds([1.0, 2.0]) is None


def test_negative_prices_rank_fine():
    thresholds = price_thresholds([-5.0, -1.0, 0.0, 2.0, 8.0, 12.0])
    assert level_of(-1.0, thresholds) == LEVEL_CHEAP
    assert level_of(12.0, thresholds) == LEVEL_EXPENSIVE


def test_signal_with_forecast_charges_only_before_an_expensive_stretch():
    signal = signal_from_state("sensor", "20", _nordpool(), T0 + 3 * 3600)
    assert signal.current_level == LEVEL_CHEAP
    assert signal.has_forecast
    # 03:00 cheap, expensive at 07:00 within the lookahead -> charge
    assert signal.direction_at(T0 + 3 * 3600) == 1
    # 00:00 cheap, the next expensive hour is 7 h away
    assert PRICE_LOOKAHEAD_H < 7
    assert signal.direction_at(T0) == 0
    # 18:00 expensive -> coast
    assert signal.level_at(T0 + 18 * 3600) == LEVEL_EXPENSIVE
    assert signal.direction_at(T0 + 18 * 3600) == -1
    # 12:00 normal
    assert signal.direction_at(T0 + 12 * 3600) == 0
    # Beyond the forecast nothing is known
    assert signal.level_at(T0 + 30 * 3600) is None


def test_signal_from_a_switch():
    assert signal_from_state("binary_sensor", "on", {}, T0).direction_at(T0) == 1
    assert signal_from_state("input_boolean", "off", {}, T0).direction_at(T0) == 0
    assert signal_from_state("binary_sensor", "unavailable", {}, T0) is None


def test_signal_without_forecast_ranks_against_history():
    history = [(T0 - (24 - h) * 3600, float(p)) for h, p in enumerate(PATTERN)]
    expensive = signal_from_state("sensor", "38", {}, T0, history)
    assert expensive.current_level == LEVEL_EXPENSIVE
    assert expensive.direction_at(T0) == -1
    assert expensive.direction_at(T0 + 7200) == 0
    assert signal_from_state("sensor", "26", {}, T0, history).current_level == LEVEL_NORMAL
    # Too little history: level unknown, nothing shifts
    short = signal_from_state("sensor", "38", {}, T0, history[:5])
    assert short.current_level is None
    assert short.direction_at(T0) == 0
    assert signal_from_state("sensor", "abc", {}, T0) is None


def test_hourly_history_means():
    assert hourly_history([(T0, 10.0), (T0 + 1800, 20.0), (T0 + 3600, 5.0)]) == [(T0, 15.0), (T0 + 3600, 5.0)]


@pytest.mark.parametrize(
    ("targets", "direction", "expected"),
    [
        (TargetTemps(21.0, 24.0), 1, TargetTemps(22.0, 23.0)),
        (TargetTemps(21.0, 24.0), -1, TargetTemps(20.0, 25.0)),
        (TargetTemps(21.0, 24.0), 0, TargetTemps(21.0, 24.0)),
        # Narrow band: charging meets in the middle, never crosses
        (TargetTemps(21.0, 22.0), 1, TargetTemps(21.5, 21.5)),
        (TargetTemps(21.0, None), 1, TargetTemps(22.0, None)),
        (TargetTemps(None, 24.0), -1, TargetTemps(None, 25.0)),
        (TargetTemps(None, None), 1, TargetTemps(None, None)),
        (TargetTemps(5.5, None), -1, TargetTemps(5.0, None)),
    ],
)
def test_apply_price_shift(targets, direction, expected):
    assert apply_price_shift(targets, direction, 1.0) == expected


def test_no_shift_without_amount():
    assert apply_price_shift(TargetTemps(21.0, 24.0), 1, 0.0) == TargetTemps(21.0, 24.0)


def _octopus_rates():
    """Octopus Energy event entity: half-hourly rates in GBP/kWh under ``rates``."""
    return {
        "event_type": "octopus_energy_electricity_current_day_rates",
        "rates": [
            {
                "start": (DAY + timedelta(minutes=30 * i)).isoformat(),
                "end": (DAY + timedelta(minutes=30 * (i + 1))).isoformat(),
                "value_inc_vat": PATTERN[i // 2] / 100,
                "is_capped": False,
            }
            for i in range(48)
        ],
    }


def test_event_entity_reads_its_rates_not_its_state():
    """An event's state is the time it last fired; the prices sit in the attributes."""
    now = T0 + 7.5 * 3600
    signal = signal_from_state("event", "2026-11-09T00:00:12.345+00:00", _octopus_rates(), now)
    assert signal is not None
    assert signal.has_forecast
    assert len(signal.slots) == 24
    assert signal.current_price is None
    assert signal.price_at(now) == pytest.approx(0.34)
    assert signal.current_level == LEVEL_EXPENSIVE


def test_event_entity_before_its_first_event_still_reads_restored_rates():
    signal = signal_from_state("event", "unknown", _octopus_rates(), T0 + 3600)
    assert signal is not None
    assert signal.current_level == LEVEL_CHEAP


def test_event_entity_without_rates_says_nothing():
    assert signal_from_state("event", "2026-11-09T00:00:12+00:00", {"event_type": "x"}, T0) is None
    assert signal_from_state("event", "unknown", {}, T0) is None


# French peak/off-peak contract (HP/HC, PR #553): off-peak 02:15-06:55 and 12:35-15:25
HC, HP = 0.1511, 0.196
HC_WINDOWS = ((2 * 60 + 15, 6 * 60 + 55), (12 * 60 + 35, 15 * 60 + 25))


def _two_rate(days=1, windows=HC_WINDOWS, cheap=HC, peak=HP):
    out = []
    for minute in range(0, days * 1440, 5):
        price = cheap if any(a <= minute % 1440 < b for a, b in windows) else peak
        start = DAY + timedelta(minutes=minute)
        out.append({"start": start.isoformat(), "end": (start + timedelta(minutes=5)).isoformat(), "value": price})
    return {"raw_today": out}


def _thirds_only(prices):
    """price_thresholds up to v2.2.0, the reference for everything that is not a stepped tariff."""
    if len(prices) < 3:
        return None
    low, high = _quantile(prices, 1 / 3), _quantile(prices, 2 / 3)
    typical = abs(_quantile(prices, 0.5))
    spread = high - low
    if spread <= 0 or (typical > 0 and spread < 0.1 * typical):
        return None
    return low, high


def _spot_day(rng, base, amp, noise):
    """Day-ahead shape: night valley, morning peak, midday dip, evening peak."""
    out = []
    for h in range(24):
        shape = (
            -0.6 * math.exp(-((h - 3.5) ** 2) / 6)
            + 0.5 * math.exp(-((h - 8) ** 2) / 3)
            - 0.3 * math.exp(-((h - 13) ** 2) / 5)
            + 0.8 * math.exp(-((h - 18.5) ** 2) / 4)
        )
        out.append(base * (1 + amp * shape + rng.gauss(0, noise)))
    return out


def _spot_curves():
    rng = random.Random(553)
    for _ in range(3000):
        days = rng.choice([1, 2, 7])
        base = rng.choice([0.25, 25.0, 250.0, 0.05, -0.02])
        amp = rng.choice([0.02, 0.05, 0.1, 0.15, 0.2, 0.4, 0.8, 1.5])
        noise = rng.choice([0.0, 0.005, 0.01, 0.03, 0.08])
        prices = [p for _ in range(days) for p in _spot_day(rng, base, amp * rng.uniform(0.7, 1.3), noise)]
        if rng.random() < 0.15:
            prices[rng.randrange(len(prices))] *= rng.choice([0.6, 1.3, 2.0])
        # Precision the price integrations report, down to whole ct/kWh around 25 ct
        digits = rng.choice([None, 4, 3, 2, 0])
        if digits is not None and 10**-digits <= 0.04 * abs(base):
            prices = [round(p, digits) for p in prices]
        yield prices


def test_spot_prices_and_flat_tariffs_keep_their_thresholds():
    """Only a stepped tariff the thirds call flat gets levels; everything else as up to v2.2.0."""
    curves = list(_spot_curves())
    rng = random.Random(1)
    flat = [[25.0 + rng.gauss(0, 0.3) for _ in range(24)] for _ in range(50)]
    flat_with_outlier = [[25.0] * 11 + [32.0] + [25.0] * 12, [0.3] * 47 + [0.2]]
    calm_with_spike = [_spot_day(rng, 25.0, 0.05, 0.005) for _ in range(50)]
    for prices in calm_with_spike:
        prices[18] *= 1.5
    daily_repeat = [_spot_day(random.Random(seed), 25.0, 0.1, 0.01) * 2 for seed in range(50)]
    hourly_15min = [
        [s.price for s in hourly([PriceSlot(T0 + i * 900, T0 + (i + 1) * 900, p) for i, p in enumerate(quarter)])]
        for quarter in ([25.0 + rng.gauss(0, 2) for _ in range(96)] for _ in range(50))
    ]
    cases = curves + flat + flat_with_outlier + calm_with_spike + daily_repeat + hourly_15min
    # The set has to hold curves the thirds call flat although min and max are far apart
    wide_flat = [p for p in cases if _thirds_only(p) is None and max(p) - min(p) >= 0.1 * abs(_quantile(p, 0.5))]
    assert len(wide_flat) > 500
    for prices in cases:
        assert price_thresholds(prices) == _thirds_only(prices)


def test_two_rate_tariff_with_short_off_peak_has_levels():
    for days in (1, 2):
        slots = hourly(parse_price_forecast(_two_rate(days)))
        prices = [s.price for s in slots]
        assert _thirds_only(prices) is None
        thresholds = price_thresholds(prices)
        assert thresholds == pytest.approx(((HC + HP) / 2,) * 2)
        levels = [level_of(s.price, thresholds) for s in slots[:24]]
        # 03-05 and 13-14 off-peak, 02 (45 min) and 06 (55 min) mostly off-peak, 12 and 15 (25 min) mostly peak
        cheap_hours = [h for h, level in enumerate(levels) if level == LEVEL_CHEAP]
        assert cheap_hours == [2, 3, 4, 5, 6, 13, 14]
        assert levels.count(LEVEL_EXPENSIVE) == 17


def test_two_rate_signal_charges_off_peak_and_coasts_in_peak():
    signal = signal_from_state("sensor", str(HC), _two_rate(2), T0 + 3 * 3600)
    assert signal.current_level == LEVEL_CHEAP
    assert signal.direction_at(T0 + 3 * 3600) == 1
    assert signal.direction_at(T0 + 18 * 3600) == -1


def test_two_rate_ranked_against_history():
    history = [(T0 + h * 3600, HC if h % 24 in (3, 4, 5, 13, 14) else HP) for h in range(48)]
    now = T0 + 51 * 3600
    assert signal_from_state("sensor", str(HC), {}, now, history).current_level == LEVEL_CHEAP
    assert signal_from_state("sensor", str(HP), {}, now, history).current_level == LEVEL_EXPENSIVE


def test_short_peak_and_three_rate_tariffs_have_levels():
    short_peak = [20.0] * 20 + [30.0] * 4
    assert _thirds_only(short_peak) is None
    assert price_thresholds(short_peak) == (25.0, 25.0)
    assert level_of(20.0, (25.0, 25.0)) == LEVEL_CHEAP
    assert level_of(30.0, (25.0, 25.0)) == LEVEL_EXPENSIVE
    three_rate = [15.0] * 5 + [20.0] * 15 + [28.0] * 4
    assert _thirds_only(three_rate) is None
    assert price_thresholds(three_rate) == (17.5, 24.0)
    assert level_of(20.0, (17.5, 24.0)) == LEVEL_NORMAL


def test_small_steps_and_mostly_continuous_prices_stay_flat():
    assert price_thresholds([HP * 0.92] * 6 + [HP] * 18) is None
    # A level needs two hours, a single cheaper hour is no off-peak period
    assert price_thresholds([HC] + [HP] * 23) is None
    # Most hours off the levels: no stepped tariff
    mostly_continuous = [HC, HC, 0.16, 0.165, 0.17, 0.175] + [HP] * 10 + [0.197 + 0.001 * i for i in range(8)]
    assert _thirds_only(mostly_continuous) is None
    assert price_thresholds(mostly_continuous) is None
    assert price_thresholds([10.0] * 20 + [8.0] * 4) == (9.0, 9.0)


def test_rounded_spot_prices_and_glitches_are_no_levels():
    calm_rounded = [0.22] * 3 + [0.24] * 4 + [0.25] * 10 + [0.26] * 4 + [0.28] * 3
    assert _thirds_only(calm_rounded) is None
    assert price_thresholds(calm_rounded) is None
    # Two equal outlier hours in two days or a week are a glitch, not a level
    assert price_thresholds([25.0] * 46 + [50.0] * 2) is None
    assert price_thresholds([0.30] * 166 + [0.0] * 2) is None
    # A level needs three hours a day, two equal outlier hours are no short peak
    assert price_thresholds([25.0] * 22 + [50.0] * 2) is None


@pytest.mark.parametrize(
    "prices",
    [
        # Rounded spot prices with plateaus, noise at the edges, a median of 0
        [16.0] * 2 + [18.0] * 8 + [20.0] * 8 + [22.0] * 3 + [24.0] * 3,
        [1.0] + [3.0] * 4 + [5.0] * 12 + [7.0] * 6 + [9.0],
        [30.0] * 20 + [33.0] * 2 + [27.0] * 2,
        [0.0] * 16 + [-0.05] * 4 + [0.05] * 4,
    ],
)
def test_rounded_or_noisy_prices_are_no_stepped_tariff(prices):
    assert price_thresholds(prices) == _thirds_only(prices)


def test_half_hour_edges_rank_the_same_every_day():
    slots = hourly(parse_price_forecast(_two_rate(7, windows=((150, 390), (750, 930)))))
    thresholds = price_thresholds([s.price for s in slots])
    assert thresholds is not None
    days = [[level_of(s.price, thresholds) for s in slots[d * 24 : (d + 1) * 24]] for d in range(7)]
    assert all(day == days[0] for day in days)
    assert days[0][3:6] == [LEVEL_CHEAP] * 3
    assert days[0][18] == LEVEL_EXPENSIVE
