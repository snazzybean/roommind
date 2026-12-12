"""outdoor_pause: the side an outdoor limit holds back while the room needs it (#269)."""

from __future__ import annotations

import time

import pytest

from custom_components.roommind.const import MODE_COOLING, MODE_HEATING, MODE_IDLE, TargetTemps
from custom_components.roommind.control.mpc_controller import outdoor_pause

TRV = {"entity_id": "climate.trv", "type": "trv", "role": "auto", "heating_system_type": ""}
AC = {"entity_id": "climate.ac", "type": "ac", "role": "auto", "heating_system_type": ""}


BAND = TargetTemps(heat=21.0, cool=24.0)


def _room(mode="auto", devices=(TRV, AC), **extra):
    return {"climate_mode": mode, "devices": list(devices), **extra}


def _pause(room, temp, *, outdoor, targets=BAND, mode=MODE_IDLE, acs_heat=False, shown=None):
    return outdoor_pause(room, temp, targets, mode, outdoor, 16.0, 22.0, acs_heat, shown)


def test_heating_held_back_by_a_warm_day():
    assert _pause(_room(), 20.0, outdoor=23.04) == {"mode": MODE_HEATING, "outdoor": 23.0, "limit": 22.0}


def test_cooling_held_back_by_a_cold_day():
    assert _pause(_room(), 25.0, outdoor=12.0) == {"mode": MODE_COOLING, "outdoor": 12.0, "limit": 16.0}


@pytest.mark.parametrize(
    ("temp", "outdoor"),
    [
        (20.0, 22.0),  # at the limit heating is still allowed
        (20.95, 23.0),  # inside the start hysteresis: nothing would start anyway
        (20.8, 23.0),  # not far enough off yet for the hint to appear
        (24.2, 15.0),
        (21.5, 23.0),  # warm enough
        (24.05, 15.0),  # inside the cooling start hysteresis
    ],
)
def test_nothing_when_the_room_would_not_run(temp, outdoor):
    assert _pause(_room(), temp, outdoor=outdoor) is None


def test_nothing_without_readings_or_while_running():
    assert _pause(_room(), None, outdoor=23.0) is None
    assert _pause(_room(), 20.0, outdoor=None) is None
    assert _pause(_room(), 20.0, outdoor=23.0, mode=MODE_HEATING) is None


def test_nothing_under_override_which_lifts_the_limits():
    room = _room(override_heat=23.0, override_cool=25.0, override_until=time.time() + 3600, override_type="boost")
    assert _pause(room, 20.0, outdoor=23.0) is None


def test_one_sided_rooms_only_report_their_own_side():
    # A cool only room below its target is what the user wants, not a pause
    assert _pause(_room("cool_only"), 18.0, outdoor=23.0) is None
    assert _pause(_room("cool_only"), 26.0, outdoor=12.0)["mode"] == MODE_COOLING
    assert _pause(_room("heat_only"), 26.0, outdoor=12.0) is None
    assert _pause(_room("heat_only"), 20.0, outdoor=23.0)["mode"] == MODE_HEATING


def test_a_side_without_devices_is_no_pause():
    assert _pause(_room(devices=(AC,)), 20.0, outdoor=23.0) is None
    assert _pause(_room(devices=(AC,)), 20.0, outdoor=23.0, acs_heat=True)["mode"] == MODE_HEATING
    assert _pause(_room(devices=(TRV,)), 25.0, outdoor=12.0) is None


def test_a_missing_target_side_is_no_pause():
    assert _pause(_room(), 18.0, outdoor=23.0, targets=TargetTemps(heat=None, cool=24.0)) is None
    assert _pause(_room(), 26.0, outdoor=12.0, targets=TargetTemps(heat=21.0, cool=None)) is None


def test_the_hint_appears_at_a_larger_gap_than_it_goes_at():
    """No flicker at the edge: more than 0.3 K off shows it, it stays until the room is within 0.1 K."""
    assert _pause(_room(), 20.6, outdoor=23.0) is not None
    assert _pause(_room(), 20.8, outdoor=23.0) is None
    assert _pause(_room(), 20.8, outdoor=23.0, shown=MODE_HEATING) is not None
    assert _pause(_room(), 20.95, outdoor=23.0, shown=MODE_HEATING) is None
    assert _pause(_room(), 24.4, outdoor=12.0) is not None
    assert _pause(_room(), 24.2, outdoor=12.0) is None
    assert _pause(_room(), 24.2, outdoor=12.0, shown=MODE_COOLING) is not None
    assert _pause(_room(), 24.05, outdoor=12.0, shown=MODE_COOLING) is None
    # the other side's earlier hint does not widen this one
    assert _pause(_room(), 20.8, outdoor=23.0, shown=MODE_COOLING) is None
