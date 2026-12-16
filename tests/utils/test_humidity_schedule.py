"""Humidity targets from room settings, schedule blocks, presence and overrides; heat-source history."""

from __future__ import annotations

import time
from unittest.mock import MagicMock

import pytest

from custom_components.roommind.const import OVERRIDE_BOOST, OVERRIDE_ECO, TargetHumidities
from custom_components.roommind.utils.history_store import HistoryStore
from custom_components.roommind.utils.schedule_utils import (
    cap_humidity_to_eco,
    get_active_schedule_entity_for,
    humidity_band_in_force,
    humidity_override_preset_band,
    mask_humidity_override_band,
    resolve_humidity_targets_at_time,
    room_configured_humidity_targets,
    sanitize_block_humidity,
    set_humidity_band_sides,
)

ALL_DAY = {"from": "00:00:00", "to": "23:59:59"}


def _week(data: dict) -> dict:
    return {
        d: [{**ALL_DAY, "data": data}]
        for d in ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
    }


def test_sanitize():
    assert sanitize_block_humidity("45") == 45.0
    assert sanitize_block_humidity("x") is None
    assert sanitize_block_humidity(1000) is None


def test_configured_targets():
    assert room_configured_humidity_targets({}) == (None, None, None, None)
    assert room_configured_humidity_targets({"humidity_min": 40, "humidity_max": 60}) == (40.0, 60.0, 40.0, 60.0)
    room = {"comfort_humidify": 45, "comfort_dehumidify": 60, "eco_humidify": None, "eco_dehumidify": 65}
    assert room_configured_humidity_targets(room) == (45.0, 60.0, None, 65.0)
    assert room_configured_humidity_targets({**room, "humidity_mode": "humidify_only"})[1] is None
    assert room_configured_humidity_targets({**room, "humidity_mode": "dehumidify_only"})[0] is None


def test_bands():
    assert humidity_override_preset_band({}, OVERRIDE_ECO)[0] is not None
    assert humidity_override_preset_band({"humidity_min": 42, "humidity_max": 58}, OVERRIDE_BOOST) == (42.0, 58.0)
    assert mask_humidity_override_band(40, 60, "humidify_only") == (40, None)
    assert mask_humidity_override_band(40, 60, "dehumidify_only") == (None, 60)
    assert mask_humidity_override_band(40, 60, "auto") == (40, 60)
    override = {"override_humidify": 50, "override_dehumidify": 65, "override_humidity_until": None}
    assert humidity_band_in_force(override, {}) == (50, 65)
    assert humidity_band_in_force({}, {"humidify_target": 41, "dehumidify_target": None}) == (41, None)
    assert humidity_band_in_force({"humidity_min": 40}, {}) == (40.0, None)
    assert humidity_band_in_force({}, {}) == humidity_override_preset_band({}, OVERRIDE_BOOST)
    assert set_humidity_band_sides((40, 60), None, None, "auto") is None
    hum, dehum = set_humidity_band_sides((40, 60), 58, None, "auto")
    assert hum == 58 and dehum > 58
    hum, dehum = set_humidity_band_sides((40, 60), None, 41, "auto")
    assert dehum == 41 and hum < 41
    assert cap_humidity_to_eco(TargetHumidities(50, 55), 45, 60) == TargetHumidities(45, 60)


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({"humidifier": False}, TargetHumidities(None, 60.0)),
        ({"humidify_humidity": 48, "dehumidify_humidity": 58}, TargetHumidities(48.0, 58.0)),
        ({"humidify_humidity": "bad"}, TargetHumidities(45.0, 60.0)),
        ({"humidity": 50}, TargetHumidities(50.0, 60.0)),
        ({"temperature": 21}, TargetHumidities(45.0, 60.0)),
    ],
)
def test_schedule_blocks(data, expected):
    got = resolve_humidity_targets_at_time(time.time(), _week(data), None, None, None, 45.0, 60.0, 35.0, 70.0)
    assert got == expected


def test_presence_vacancy_overrides_and_gaps():
    now = time.time()
    args = (None, None, None, 45.0, 60.0, 35.0, 70.0)
    assert resolve_humidity_targets_at_time(now, None, *args) == TargetHumidities(45.0, 60.0)
    assert resolve_humidity_targets_at_time(now, {}, *args) == TargetHumidities(35.0, 70.0)
    assert resolve_humidity_targets_at_time(now, {}, *args, schedule_off_action="off") == TargetHumidities(None, None)
    assert resolve_humidity_targets_at_time(now, None, None, None, None, None, None, None, None) == TargetHumidities()
    assert resolve_humidity_targets_at_time(now, None, *args, room_vacant=True) == TargetHumidities(35.0, 70.0)
    assert resolve_humidity_targets_at_time(now, None, *args, presence_away=True) == TargetHumidities(35.0, 70.0)
    away_off = resolve_humidity_targets_at_time(now, None, *args, presence_away=True, presence_away_action="off")
    assert away_off == TargetHumidities(None, 70.0)
    away = resolve_humidity_targets_at_time(
        now, None, *args, presence_away=True, presence_away_action="away", away_humidify=40, away_dehumidify=65
    )
    assert away == TargetHumidities(40.0, 65.0)
    assert resolve_humidity_targets_at_time(
        now, None, *args, presence_away=True, presence_away_action="away"
    ) == TargetHumidities(35.0, 70.0)
    held = resolve_humidity_targets_at_time(now, None, now + 60, 50.0, 62.0, 45.0, 60.0, 35.0, 70.0)
    assert held == TargetHumidities(50.0, 62.0)
    cleared = resolve_humidity_targets_at_time(
        now, None, now + 60, 50.0, 62.0, 45.0, 60.0, 35.0, 70.0, presence_away=True, presence_clears_override=True
    )
    assert cleared == TargetHumidities(35.0, 70.0)


def test_auxiliary_schedule_lists():
    hass = MagicMock()
    hass.states.get.return_value = None
    assert get_active_schedule_entity_for(hass, {}, "humidity_schedules", "humidity_schedule_selector_entity") == (
        -1,
        None,
    )
    room = {"humidity_schedules": [{"entity_id": "schedule.dry"}]}
    assert get_active_schedule_entity_for(hass, room, "humidity_schedules", "humidity_schedule_selector_entity") == (
        0,
        "schedule.dry",
    )


def test_heat_plant_history_rotates_and_downsamples(tmp_path):
    hs = HistoryStore(str(tmp_path))
    now = time.time()
    old = (now - 3 * 86400) // 300 * 300  # one 5-minute bucket
    for i in range(6):
        hs.record_plant(
            "p1",
            {"state": "heating", "supply_temp": 60 + i, "return_temp": 45, "thermal_kw": 10, "ch_pump_active": True},
            timestamp=old + i * 40,
        )
    hs.record_plant("p1", {"state": "idle", "supply_temp": 40}, timestamp=now)
    hs.rotate_plant("p1")
    assert len(hs.read_plant_detail("p1")) == 1
    history = hs.read_plant_history("p1")
    assert history and float(history[0]["supply_temp"]) == pytest.approx(62.5, abs=1)
    # unsafe ids are refused
    assert hs.read_plant_history("../x") == []
    hs.rotate_plant("../x")
