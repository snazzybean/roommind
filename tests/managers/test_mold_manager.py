"""Tests for mold_manager.py — mold risk detection and prevention manager."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from custom_components.roommind.const import MOLD_NOTIFY_CLEAR_HOURS, MOLD_PREVENTION_RELEASE_MINUTES
from custom_components.roommind.managers import mold_manager
from custom_components.roommind.managers.mold_manager import MoldManager
from custom_components.roommind.utils import notification_utils

RELEASE_S = MOLD_PREVENTION_RELEASE_MINUTES * 60
CLEAR_S = MOLD_NOTIFY_CLEAR_HOURS * 3600


@pytest.fixture
def mm(hass):
    return MoldManager(hass)


@pytest.fixture(autouse=True)
def _no_push_clear():
    """Clearing a push needs the entity registry; the tests that look at it patch it themselves."""
    with patch("custom_components.roommind.managers.mold_manager.async_clear_mold_notification", new=AsyncMock()):
        yield


@pytest.fixture
def clock(monkeypatch):
    """The mold manager's clock, moved by the test."""
    now = {"t": 1_000_000.0}
    monkeypatch.setattr(mold_manager, "time", SimpleNamespace(time=lambda: now["t"]))
    monkeypatch.setattr(notification_utils, "time", SimpleNamespace(time=lambda: now["t"]))
    return now


def _settings_prevention_notify(**overrides):
    """Return settings with mold prevention + notification enabled."""
    s = {
        "mold_detection_enabled": True,
        "mold_prevention_enabled": True,
        "mold_prevention_notify_enabled": True,
        "mold_notifications_enabled": True,
        "mold_prevention_intensity": "medium",
        "mold_prevention_notify_targets": [{"entity_id": "notify.mobile"}],
        "mold_humidity_threshold": 70.0,
        "mold_sustained_minutes": 0,
    }
    s.update(overrides)
    return s


# --- prevention activation notification (lines 143-156) ---


@pytest.mark.asyncio
async def test_prevention_activation_sends_notification(mm):
    """When prevention activates for first time, notification is sent."""
    settings = _settings_prevention_notify()

    with (
        patch(
            "custom_components.roommind.managers.mold_manager.calculate_mold_risk",
            return_value=("warning", 75.0, 14.5),
        ),
        patch(
            "custom_components.roommind.managers.mold_manager.mold_prevention_delta",
            return_value=2.0,
        ),
        patch(
            "custom_components.roommind.managers.mold_manager.async_send_mold_notification",
            new_callable=AsyncMock,
        ) as mock_notify,
    ):
        result = await mm.evaluate(
            area_id="living",
            area_name="Living Room",
            current_temp=18.0,
            current_humidity=75.0,
            outdoor_temp=-5.0,
            settings=settings,
            celsius_delta_to_ha_fn=lambda x: x,
            ha_temp_unit_str_fn=lambda: "°C",
        )

    assert result.prevention_active is True
    assert result.prevention_delta == 2.0
    assert mock_notify.call_count >= 1
    # Check that prevention notification was sent (not just detection)
    prevention_call = [c for c in mock_notify.call_args_list if c.kwargs.get("tag_suffix") == "prevention"]
    assert len(prevention_call) == 1


@pytest.mark.asyncio
async def test_prevention_notification_not_sent_without_helper_fns(mm):
    """Prevention notification skipped if celsius_delta_to_ha_fn is None."""
    settings = _settings_prevention_notify()

    with (
        patch(
            "custom_components.roommind.managers.mold_manager.calculate_mold_risk",
            return_value=("warning", 75.0, 14.5),
        ),
        patch(
            "custom_components.roommind.managers.mold_manager.mold_prevention_delta",
            return_value=2.0,
        ),
        patch(
            "custom_components.roommind.managers.mold_manager.async_send_mold_notification",
            new_callable=AsyncMock,
        ) as mock_notify,
    ):
        result = await mm.evaluate(
            area_id="living",
            area_name="Living Room",
            current_temp=18.0,
            current_humidity=75.0,
            outdoor_temp=-5.0,
            settings=settings,
            celsius_delta_to_ha_fn=None,
            ha_temp_unit_str_fn=None,
        )

    assert result.prevention_active is True
    # Only detection notification, no prevention notification
    prevention_calls = [c for c in mock_notify.call_args_list if c.kwargs.get("tag_suffix") == "prevention"]
    assert len(prevention_calls) == 0


@pytest.mark.asyncio
async def test_prevention_notification_not_sent_on_second_evaluation(mm):
    """Prevention notification only sent on first activation, not repeated."""
    settings = _settings_prevention_notify()

    with (
        patch(
            "custom_components.roommind.managers.mold_manager.calculate_mold_risk",
            return_value=("warning", 75.0, 14.5),
        ),
        patch(
            "custom_components.roommind.managers.mold_manager.mold_prevention_delta",
            return_value=2.0,
        ),
        patch(
            "custom_components.roommind.managers.mold_manager.async_send_mold_notification",
            new_callable=AsyncMock,
        ) as mock_notify,
    ):
        await mm.evaluate(
            area_id="living",
            area_name="Living Room",
            current_temp=18.0,
            current_humidity=75.0,
            outdoor_temp=-5.0,
            settings=settings,
            celsius_delta_to_ha_fn=lambda x: x,
            ha_temp_unit_str_fn=lambda: "°C",
        )
        mock_notify.reset_mock()

        await mm.evaluate(
            area_id="living",
            area_name="Living Room",
            current_temp=18.0,
            current_humidity=75.0,
            outdoor_temp=-5.0,
            settings=settings,
            celsius_delta_to_ha_fn=lambda x: x,
            ha_temp_unit_str_fn=lambda: "°C",
        )

    prevention_calls = [c for c in mock_notify.call_args_list if c.kwargs.get("tag_suffix") == "prevention"]
    assert len(prevention_calls) == 0


# --- remove_room (lines 182-185) ---


@pytest.mark.asyncio
async def test_remove_room_clears_state(mm):
    """remove_room cleans up all internal state for a room."""
    settings = _settings_prevention_notify()

    with (
        patch(
            "custom_components.roommind.managers.mold_manager.calculate_mold_risk",
            return_value=("warning", 75.0, 14.5),
        ),
        patch(
            "custom_components.roommind.managers.mold_manager.mold_prevention_delta",
            return_value=2.0,
        ),
        patch(
            "custom_components.roommind.managers.mold_manager.async_send_mold_notification",
            new_callable=AsyncMock,
        ),
    ):
        await mm.evaluate(
            area_id="living",
            area_name="Living Room",
            current_temp=18.0,
            current_humidity=75.0,
            outdoor_temp=-5.0,
            settings=settings,
            celsius_delta_to_ha_fn=lambda x: x,
            ha_temp_unit_str_fn=lambda: "°C",
        )

    assert "living" in mm._risk_since
    assert mm._prevention_active.get("living") is True

    mm.remove_room("living")

    assert "living" not in mm._risk_since
    assert "living" not in mm._prevention_active


def test_remove_room_no_op_for_unknown(mm):
    """remove_room on unknown area_id does not raise."""
    mm.remove_room("nonexistent")


# --- detection notification (tag_suffix="risk") ---


@pytest.mark.asyncio
async def test_detection_notification_sent_on_risk(mm):
    """When mold risk is detected, a notification with tag_suffix='risk' is sent."""
    settings = {
        "mold_detection_enabled": True,
        "mold_prevention_enabled": False,
        "mold_notifications_enabled": True,
        "mold_humidity_threshold": 70.0,
        "mold_sustained_minutes": 0,
    }

    with (
        patch(
            "custom_components.roommind.managers.mold_manager.calculate_mold_risk",
            return_value=("warning", 75.0, 14.5),
        ),
        patch(
            "custom_components.roommind.managers.mold_manager.async_send_mold_notification",
            new_callable=AsyncMock,
        ) as mock_notify,
    ):
        result = await mm.evaluate(
            area_id="living",
            area_name="Living Room",
            current_temp=18.0,
            current_humidity=75.0,
            outdoor_temp=-5.0,
            settings=settings,
        )

    assert result.risk_level == "warning"
    assert mock_notify.call_count == 1
    assert mock_notify.call_args.kwargs["tag_suffix"] == "risk"


# --- hysteresis deactivation ---


@pytest.mark.asyncio
async def test_hysteresis_deactivation(mm, clock):
    """Prevention deactivates when surface_rh drops below threshold minus hysteresis."""
    settings = _settings_prevention_notify()

    # First call: activate prevention
    with (
        patch(
            "custom_components.roommind.managers.mold_manager.calculate_mold_risk",
            return_value=("warning", 75.0, 14.5),
        ),
        patch(
            "custom_components.roommind.managers.mold_manager.mold_prevention_delta",
            return_value=2.0,
        ),
        patch(
            "custom_components.roommind.managers.mold_manager.async_send_mold_notification",
            new_callable=AsyncMock,
        ),
    ):
        r1 = await mm.evaluate(
            area_id="living",
            area_name="Living Room",
            current_temp=18.0,
            current_humidity=75.0,
            outdoor_temp=-5.0,
            settings=settings,
            celsius_delta_to_ha_fn=lambda x: x,
            ha_temp_unit_str_fn=lambda: "°C",
        )
    assert r1.prevention_active is True
    assert mm._prevention_active["living"] is True

    # Below MOLD_SURFACE_RH_WARNING - MOLD_HYSTERESIS (70 - 5 = 65) the boost still holds for
    # MOLD_PREVENTION_RELEASE_MINUTES, then it ends
    clear = {"current_temp": 21.0, "current_humidity": 50.0, "outdoor_temp": 5.0}
    with patch(
        "custom_components.roommind.managers.mold_manager.calculate_mold_risk",
        return_value=("ok", 60.0, 17.0),
    ):
        held = await mm.evaluate(area_id="living", area_name="Living Room", settings=settings, **clear)
    assert held.prevention_active is True
    clock["t"] += RELEASE_S
    with (
        patch(
            "custom_components.roommind.managers.mold_manager.calculate_mold_risk",
            return_value=("ok", 60.0, 17.0),
        ),
        patch(
            "custom_components.roommind.managers.mold_manager.dismiss_mold_notification",
        ) as mock_dismiss,
    ):
        r2 = await mm.evaluate(
            area_id="living",
            area_name="Living Room",
            current_temp=21.0,
            current_humidity=50.0,
            outdoor_temp=5.0,
            settings=settings,
            celsius_delta_to_ha_fn=lambda x: x,
            ha_temp_unit_str_fn=lambda: "°C",
        )

    assert r2.prevention_active is False
    assert mm._prevention_active["living"] is False
    # The messages stay up until the risk is over, not only the boost (#592)
    mock_dismiss.assert_not_called()


# --- sustained_minutes delays notification ---


@pytest.mark.asyncio
async def test_sustained_minutes_delays_notification(mm):
    """With sustained_minutes > 0, notification is not sent until risk persists long enough."""
    settings = {
        "mold_detection_enabled": True,
        "mold_prevention_enabled": False,
        "mold_notifications_enabled": True,
        "mold_humidity_threshold": 70.0,
        "mold_sustained_minutes": 5,
    }

    with (
        patch(
            "custom_components.roommind.managers.mold_manager.calculate_mold_risk",
            return_value=("warning", 75.0, 14.5),
        ),
        patch(
            "custom_components.roommind.managers.mold_manager.async_send_mold_notification",
            new_callable=AsyncMock,
        ) as mock_notify,
        patch("custom_components.roommind.managers.mold_manager.time") as mock_time,
    ):
        # First call at t=1000: risk just started
        mock_time.time.return_value = 1000.0
        await mm.evaluate(
            area_id="living",
            area_name="Living Room",
            current_temp=18.0,
            current_humidity=75.0,
            outdoor_temp=-5.0,
            settings=settings,
        )
        assert mock_notify.call_count == 0, "Should not notify yet (sustained_minutes not met)"

        # Second call at t=1100 (100s later, still < 5 min = 300s)
        mock_time.time.return_value = 1100.0
        await mm.evaluate(
            area_id="living",
            area_name="Living Room",
            current_temp=18.0,
            current_humidity=75.0,
            outdoor_temp=-5.0,
            settings=settings,
        )
        assert mock_notify.call_count == 0, "Still not sustained long enough"

        # Third call at t=1301 (301s > 300s)
        mock_time.time.return_value = 1301.0
        await mm.evaluate(
            area_id="living",
            area_name="Living Room",
            current_temp=18.0,
            current_humidity=75.0,
            outdoor_temp=-5.0,
            settings=settings,
        )
        assert mock_notify.call_count == 1, "Now notification should be sent"


# --- dismiss notification when the risk is over ---


@pytest.mark.asyncio
async def test_the_messages_stay_until_the_risk_is_over(mm, clock):
    """The end of a boost is not the end of the risk; the messages go after 12 h clear (#592)."""
    settings = _settings_prevention_notify(mold_notification_cooldown=60)
    with patch.object(mm, "_dismiss", wraps=mm._dismiss) as dismiss:
        assert await _sent(mm, "warning", 72.0, settings) == ["risk", "prevention"]
        await _release(mm, clock, settings)  # clear from its first reading on
        await _dry_for(mm, clock, settings, CLEAR_S - RELEASE_S - 600)
        dismiss.assert_not_awaited()
        await _dry_for(mm, clock, settings, 600)
        assert sorted(c.args[1] for c in dismiss.await_args_list) == ["prevention", "risk"]
        await _dry_for(mm, clock, settings, 3600)
    assert dismiss.await_count == 2


@pytest.mark.asyncio
async def test_a_detection_only_risk_message_goes_when_the_risk_is_over(mm, clock):
    settings = _notify_settings()
    with patch.object(mm, "_dismiss", wraps=mm._dismiss) as dismiss:
        assert await _sent(mm, "warning", 72.0, settings) == ["risk"]
        await _dry_for(mm, clock, settings, CLEAR_S)
    assert [c.args[1] for c in dismiss.await_args_list] == ["risk"]


@pytest.mark.asyncio
async def test_switching_prevention_off_takes_its_notice_down_and_keeps_the_risk(mm, clock):
    settings = _settings_prevention_notify(mold_notification_cooldown=60)
    with patch.object(mm, "_dismiss", wraps=mm._dismiss) as dismiss:
        assert await _sent(mm, "warning", 72.0, settings) == ["risk", "prevention"]
        off = {**settings, "mold_prevention_enabled": False}
        assert await _sent(mm, "warning", 72.0, off) == []
    assert [c.args[1] for c in dismiss.await_args_list] == ["prevention"]
    assert not mm._throttler.is_open("prevent_bath")
    assert mm._throttler.is_open("detect_bath")
    clock["t"] += COOLDOWN_S
    assert await _sent(mm, "warning", 72.0, settings) == ["prevention"]


@pytest.mark.asyncio
async def test_a_room_that_cannot_heat_for_a_while_keeps_the_notice_episode(mm, clock):
    """An AC whose state is not there yet after a restart reads as unable to heat."""
    settings = _settings_prevention_notify(mold_notification_cooldown=60)
    assert await _sent(mm, "warning", 72.0, settings) == ["risk", "prevention"]
    with patch.object(mm, "_dismiss", wraps=mm._dismiss) as dismiss:
        await mm.evaluate("bath", "Bathroom", 17.0, 59.0, 2.0, settings, lambda x: x, lambda: "°C", can_heat=False)
    dismiss.assert_not_awaited()
    assert mm._prevention_active["bath"] is False
    clock["t"] += COOLDOWN_S
    assert await _sent(mm, "warning", 72.0, settings) == []


# --- detection disabled skips ---


@pytest.mark.asyncio
async def test_detection_disabled_skips(mm):
    """mold_detection_enabled=False and mold_prevention_enabled=False returns early with no risk."""
    settings = {
        "mold_detection_enabled": False,
        "mold_prevention_enabled": False,
    }

    result = await mm.evaluate(
        area_id="living",
        area_name="Living Room",
        current_temp=18.0,
        current_humidity=90.0,
        outdoor_temp=-5.0,
        settings=settings,
    )

    assert result.risk_level == "ok"
    assert result.surface_rh is None
    assert result.prevention_active is False


# --- no humidity returns early ---


@pytest.mark.asyncio
async def test_no_humidity_returns_early(mm):
    """current_humidity=None returns early with default MoldResult."""
    settings = {
        "mold_detection_enabled": True,
        "mold_prevention_enabled": True,
    }

    result = await mm.evaluate(
        area_id="living",
        area_name="Living Room",
        current_temp=18.0,
        current_humidity=None,
        outdoor_temp=-5.0,
        settings=settings,
    )

    assert result.risk_level == "ok"
    assert result.surface_rh is None
    assert result.prevention_active is False


# --- f_Rsi plumbing ---


@pytest.mark.asyncio
async def test_evaluate_passes_default_f_rsi_when_unset(mm):
    """When mold_f_rsi is missing from settings, the manager uses the default
    (0.80) and forwards it to calculate_mold_risk as f_rsi.
    """
    settings = {"mold_detection_enabled": True}

    with patch(
        "custom_components.roommind.managers.mold_manager.calculate_mold_risk",
        return_value=("ok", 55.0, 18.0),
    ) as mock_calc:
        await mm.evaluate(
            area_id="living",
            area_name="Living Room",
            current_temp=20.0,
            current_humidity=50.0,
            outdoor_temp=10.0,
            settings=settings,
        )

    mock_calc.assert_called_once()
    args, kwargs = mock_calc.call_args
    assert kwargs["f_rsi"] == 0.80


@pytest.mark.asyncio
async def test_evaluate_passes_custom_f_rsi_from_settings(mm):
    """When mold_f_rsi is provided in settings, the manager forwards it."""
    settings = {
        "mold_detection_enabled": True,
        "mold_f_rsi": 0.65,
    }

    with patch(
        "custom_components.roommind.managers.mold_manager.calculate_mold_risk",
        return_value=("warning", 80.0, 14.0),
    ) as mock_calc:
        await mm.evaluate(
            area_id="living",
            area_name="Living Room",
            current_temp=20.0,
            current_humidity=70.0,
            outdoor_temp=-5.0,
            settings=settings,
        )

    mock_calc.assert_called_once()
    args, kwargs = mock_calc.call_args
    assert kwargs["f_rsi"] == 0.65


async def _evaluate(mm, risk, surface_rh, humidity, settings):
    with (
        patch(
            "custom_components.roommind.managers.mold_manager.calculate_mold_risk",
            return_value=(risk, surface_rh, 15.0),
        ),
        patch(
            "custom_components.roommind.managers.mold_manager.mold_prevention_delta",
            return_value=2.0,
        ),
        patch(
            "custom_components.roommind.managers.mold_manager.async_send_mold_notification",
            new_callable=AsyncMock,
        ),
        patch("custom_components.roommind.managers.mold_manager.dismiss_mold_notification"),
    ):
        return await mm.evaluate(
            area_id="living",
            area_name="Living Room",
            current_temp=20.0,
            current_humidity=humidity,
            outdoor_temp=5.0,
            settings=settings,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("humidity", [58.0, 72.0], ids=["room_rh_ok", "room_rh_over_threshold"])
async def test_prevention_holds_inside_the_hysteresis_band(mm, clock, humidity):
    """Raising the target lowers the surface RH: just below the warning the boost must stay,
    else it switches off, the wall cools and it switches on again every few minutes."""
    settings = _settings_prevention_notify(mold_prevention_notify_enabled=False)
    assert (await _evaluate(mm, "warning", 71.0, 60.0, settings)).prevention_delta == 2.0
    held = await _evaluate(mm, "ok", 67.0, humidity, settings)
    assert held.prevention_active is True
    assert held.prevention_delta == 2.0
    assert (await _evaluate(mm, "ok", 64.0, 55.0, settings)).prevention_active is True
    clock["t"] += RELEASE_S
    released = await _evaluate(mm, "ok", 64.0, 55.0, settings)
    assert released.prevention_active is False
    assert released.prevention_delta == 0.0


@pytest.mark.asyncio
async def test_a_short_dip_below_the_band_does_not_end_the_boost(mm, clock):
    """A heater warms the air in minutes and the estimated surface RH drops with it, while the
    wall lags; only a dip that lasts MOLD_PREVENTION_RELEASE_MINUTES ends the boost."""
    settings = _settings_prevention_notify(mold_prevention_notify_enabled=False)
    await _evaluate(mm, "warning", 71.0, 60.0, settings)
    for _ in range(3):
        clock["t"] += RELEASE_S / 2
        assert (await _evaluate(mm, "ok", 63.5, 54.0, settings)).prevention_active is True
        clock["t"] += 180
        assert (await _evaluate(mm, "warning", 70.4, 61.0, settings)).prevention_active is True
    assert not mm._clear_since


@pytest.mark.asyncio
async def test_no_prevention_inside_the_band_when_it_was_not_running(mm):
    settings = _settings_prevention_notify(mold_prevention_notify_enabled=False)
    result = await _evaluate(mm, "ok", 67.0, 60.0, settings)
    assert result.prevention_active is False
    assert result.prevention_delta == 0.0


@pytest.mark.asyncio
async def test_prevention_switched_off_in_settings_releases_at_once(mm):
    settings = _settings_prevention_notify(mold_prevention_notify_enabled=False)
    await _evaluate(mm, "warning", 71.0, 60.0, settings)
    result = await _evaluate(mm, "ok", 67.0, 60.0, {**settings, "mold_prevention_enabled": False})
    assert result.prevention_active is False
    assert result.prevention_delta == 0.0


@pytest.mark.asyncio
async def test_no_prevention_in_a_room_that_cannot_heat(mm):
    """A hallway with sensors only: the risk still counts and warns, the target is never raised."""
    settings = _settings_prevention_notify()
    with (
        patch(
            "custom_components.roommind.managers.mold_manager.calculate_mold_risk",
            return_value=("critical", 85.0, 12.0),
        ),
        patch(
            "custom_components.roommind.managers.mold_manager.async_send_mold_notification",
            new_callable=AsyncMock,
        ) as mock_notify,
    ):
        result = await mm.evaluate(
            area_id="hallway",
            area_name="Hallway",
            current_temp=17.0,
            current_humidity=78.0,
            outdoor_temp=0.0,
            settings=settings,
            celsius_delta_to_ha_fn=lambda x: x,
            ha_temp_unit_str_fn=lambda: "°C",
            can_heat=False,
        )

    assert result.risk_level == "critical"
    assert result.prevention_active is False
    assert result.prevention_delta == 0.0
    suffixes = [c.kwargs["tag_suffix"] for c in mock_notify.call_args_list]
    assert suffixes == ["risk"]


@pytest.mark.asyncio
async def test_running_prevention_ends_at_once_when_the_room_can_no_longer_heat(mm, clock):
    settings = _settings_prevention_notify(mold_prevention_notify_enabled=False)
    assert (await _evaluate(mm, "warning", 71.0, 60.0, settings)).prevention_active is True
    with (
        patch(
            "custom_components.roommind.managers.mold_manager.calculate_mold_risk",
            return_value=("warning", 71.0, 15.0),
        ),
        patch(
            "custom_components.roommind.managers.mold_manager.async_send_mold_notification",
            new_callable=AsyncMock,
        ),
        patch("custom_components.roommind.managers.mold_manager.dismiss_mold_notification") as mock_dismiss,
    ):
        result = await mm.evaluate(
            area_id="living",
            area_name="Living Room",
            current_temp=20.0,
            current_humidity=60.0,
            outdoor_temp=5.0,
            settings=settings,
            can_heat=False,
        )

    assert result.prevention_active is False
    assert result.prevention_delta == 0.0
    mock_dismiss.assert_not_called()  # the risk is still there (#592)
    assert not mm._prevention_active["living"]
    assert not mm._clear_since


# --- one message per risk, the cooldown across risks and restarts (#592) ---

COOLDOWN_S = 60 * 60


def _notify_settings(**overrides):
    s = {
        "mold_detection_enabled": True,
        "mold_prevention_enabled": False,
        "mold_notifications_enabled": True,
        "mold_humidity_threshold": 70.0,
        "mold_sustained_minutes": 0,
        "mold_notification_cooldown": 60,
    }
    s.update(overrides)
    return s


async def _sent(mm, risk, surface_rh, settings, humidity=59.0):
    """Evaluate once and return the tag suffixes of the messages sent."""
    with (
        patch(
            "custom_components.roommind.managers.mold_manager.calculate_mold_risk",
            return_value=(risk, surface_rh, 12.0),
        ),
        patch(
            "custom_components.roommind.managers.mold_manager.async_send_mold_notification",
            new_callable=AsyncMock,
        ) as mock_notify,
        patch("custom_components.roommind.managers.mold_manager.dismiss_mold_notification"),
    ):
        await mm.evaluate(
            area_id="bath",
            area_name="Bathroom",
            current_temp=17.0,
            current_humidity=humidity,
            outdoor_temp=2.0,
            settings=settings,
            celsius_delta_to_ha_fn=lambda x: x,
            ha_temp_unit_str_fn=lambda: "°C",
        )
    return [c.kwargs["tag_suffix"] for c in mock_notify.call_args_list]


@pytest.mark.asyncio
async def test_a_lasting_risk_sends_one_message(mm, clock):
    """A cold bathroom at 72 % on the wall for a day got a message every hour (#592)."""
    settings = _notify_settings()
    sent = []
    for _ in range(24 * 6 - 1):
        sent += await _sent(mm, "warning", 72.0, settings)
        clock["t"] += 600
    assert sent == ["risk"]


@pytest.mark.asyncio
async def test_inside_the_hysteresis_band_the_risk_goes_on(mm, clock):
    """Wall between 65 and 70 %: no risk shown, but the same risk as before, no new message."""
    settings = _notify_settings()
    assert await _sent(mm, "warning", 72.0, settings) == ["risk"]
    clock["t"] += 2 * COOLDOWN_S
    assert await _sent(mm, "ok", 67.0, settings) == []
    clock["t"] += 600
    assert await _sent(mm, "warning", 71.0, settings) == []


@pytest.mark.asyncio
async def test_a_lasting_risk_is_reported_again_when_critical_and_once_a_day(mm, clock):
    settings = _notify_settings()
    assert await _sent(mm, "warning", 72.0, settings) == ["risk"]
    clock["t"] += 600
    assert await _sent(mm, "critical", 85.0, settings) == []  # inside the cooldown
    clock["t"] += COOLDOWN_S
    with (
        patch(
            "custom_components.roommind.managers.mold_manager.calculate_mold_risk",
            return_value=("critical", 85.0, 12.0),
        ),
        patch(
            "custom_components.roommind.managers.mold_manager.async_send_mold_notification",
            new_callable=AsyncMock,
        ) as mock_notify,
    ):
        await mm.evaluate(
            area_id="bath",
            area_name="Bathroom",
            current_temp=17.0,
            current_humidity=59.0,
            outdoor_temp=2.0,
            settings=settings,
        )
    assert mock_notify.call_args.kwargs["title"] == "RoomMind: critical mold risk"
    clock["t"] += COOLDOWN_S
    assert await _sent(mm, "warning", 72.0, settings) == []
    assert await _sent(mm, "critical", 90.0, settings) == []  # already reported as critical
    clock["t"] += 24 * 3600
    assert await _sent(mm, "warning", 72.0, settings) == ["risk"]
    clock["t"] += COOLDOWN_S
    assert await _sent(mm, "critical", 90.0, settings) == []


async def _dry_for(mm, clock, settings, seconds):
    """Keep the room clear for *seconds*, one reading every 10 minutes."""
    end = clock["t"] + seconds
    while clock["t"] < end:
        assert await _sent(mm, "ok", 60.0, settings, humidity=50.0) == []
        clock["t"] = min(clock["t"] + 600, end)
    assert await _sent(mm, "ok", 60.0, settings, humidity=50.0) == []


@pytest.mark.asyncio
async def test_a_new_risk_inside_the_cooldown_sends_nothing(mm, clock):
    settings = _notify_settings(mold_notification_cooldown=24 * 60)
    assert await _sent(mm, "warning", 75.0, settings) == ["risk"]
    await _dry_for(mm, clock, settings, CLEAR_S)
    assert not mm._throttler.is_open("detect_bath")
    assert await _sent(mm, "warning", 75.0, settings) == []
    clock["t"] += 24 * 3600 - CLEAR_S
    assert await _sent(mm, "warning", 75.0, settings) == ["risk"]


@pytest.mark.asyncio
async def test_a_sensor_outage_does_not_restart_the_clear_hold(mm, clock):
    settings = _notify_settings()
    assert await _sent(mm, "warning", 75.0, settings) == ["risk"]
    await _dry_for(mm, clock, settings, 2 * 3600)
    clock["t"] += CLEAR_S - 2 * 3600
    assert await _sent(mm, "ok", 60.0, settings, humidity=None) == []
    assert await _sent(mm, "ok", 60.0, settings, humidity=50.0) == []
    assert await _sent(mm, "warning", 75.0, settings) == ["risk"]


@pytest.mark.asyncio
async def test_airing_the_room_does_not_start_a_new_risk(mm, clock):
    """A 10-min airing drops the surface RH below the band; the wall is as damp as before (#592)."""
    settings = _notify_settings()
    sent = await _sent(mm, "warning", 75.0, settings)
    for _ in range(6):
        clock["t"] += 3 * 3600
        sent += await _sent(mm, "ok", 58.0, settings, humidity=45.0)
        clock["t"] += 600
        sent += await _sent(mm, "warning", 74.0, settings)
    assert sent == ["risk"]


@pytest.mark.asyncio
async def test_a_room_clear_longer_than_the_hold_notifies_anew(mm, clock):
    settings = _notify_settings()
    assert await _sent(mm, "warning", 75.0, settings) == ["risk"]
    await _dry_for(mm, clock, settings, CLEAR_S - 600)
    assert await _sent(mm, "warning", 75.0, settings) == []
    await _dry_for(mm, clock, settings, CLEAR_S)
    assert await _sent(mm, "warning", 75.0, settings) == ["risk"]


@pytest.mark.asyncio
async def test_the_hysteresis_band_restarts_the_clear_hold(mm, clock):
    settings = _notify_settings()
    assert await _sent(mm, "warning", 75.0, settings) == ["risk"]
    await _dry_for(mm, clock, settings, CLEAR_S - 600)
    assert await _sent(mm, "ok", 67.0, settings) == []
    await _dry_for(mm, clock, settings, CLEAR_S - 600)
    assert await _sent(mm, "warning", 75.0, settings) == []


@pytest.mark.asyncio
async def test_a_short_dip_does_not_swallow_the_critical_message(mm, clock):
    settings = _notify_settings()
    assert await _sent(mm, "warning", 72.0, settings) == ["risk"]
    clock["t"] += COOLDOWN_S
    assert await _sent(mm, "ok", 58.0, settings, humidity=45.0) == []
    clock["t"] += 600
    assert await _sent(mm, "critical", 85.0, settings) == ["risk"]
    clock["t"] += COOLDOWN_S
    assert await _sent(mm, "ok", 58.0, settings, humidity=45.0) == []
    clock["t"] += 600
    assert await _sent(mm, "critical", 85.0, settings) == []


@pytest.mark.asyncio
async def test_a_restart_during_a_risk_sends_nothing_new(hass, mm, clock):
    settings = _notify_settings(mold_sustained_minutes=30)
    await _sent(mm, "warning", 72.0, settings)
    clock["t"] += 1800
    assert await _sent(mm, "warning", 72.0, settings) == ["risk"]
    assert mm.dirty is True

    restarted = MoldManager(hass)
    restarted.load_state(mm.get_state())
    assert restarted.dirty is False
    clock["t"] += 2 * COOLDOWN_S
    for _ in range(12):
        assert await _sent(restarted, "warning", 72.0, settings) == []
        clock["t"] += 600


@pytest.mark.asyncio
async def test_after_a_restart_a_cleared_risk_may_notify_again(hass, mm, clock):
    settings = _notify_settings()
    assert await _sent(mm, "warning", 72.0, settings) == ["risk"]
    restarted = MoldManager(hass)
    restarted.load_state(mm.get_state())
    clock["t"] += COOLDOWN_S
    assert await _sent(restarted, "ok", 60.0, settings, humidity=50.0) == []
    assert await _sent(restarted, "warning", 72.0, settings) == []
    await _dry_for(restarted, clock, settings, CLEAR_S)
    assert await _sent(restarted, "warning", 72.0, settings) == ["risk"]


@pytest.mark.asyncio
async def test_a_restart_during_a_boost_sends_no_second_prevention_notice(hass, mm, clock):
    settings = _settings_prevention_notify(mold_detection_enabled=False, mold_notification_cooldown=60)
    assert await _sent(mm, "warning", 72.0, settings) == ["prevention"]
    restarted = MoldManager(hass)
    restarted.load_state(mm.get_state())
    clock["t"] += 2 * COOLDOWN_S
    assert await _sent(restarted, "warning", 72.0, settings) == []
    assert restarted._prevention_active["bath"] is True


async def _release(mm, clock, settings):
    await _sent(mm, "ok", 60.0, settings, humidity=50.0)
    clock["t"] += RELEASE_S
    await _sent(mm, "ok", 60.0, settings, humidity=50.0)
    assert mm._prevention_active["bath"] is False


@pytest.mark.asyncio
async def test_a_boost_again_inside_the_cooldown_sends_no_second_notice(mm, clock):
    settings = _settings_prevention_notify(mold_detection_enabled=False, mold_notification_cooldown=60)
    assert await _sent(mm, "warning", 72.0, settings) == ["prevention"]
    await _release(mm, clock, settings)
    clock["t"] += 600
    assert await _sent(mm, "warning", 72.0, settings) == []
    await _release(mm, clock, settings)
    clock["t"] += COOLDOWN_S
    assert await _sent(mm, "warning", 72.0, settings) == []  # the same risk, boosted again (#592)
    await _release(mm, clock, settings)
    await _dry_for(mm, clock, settings, CLEAR_S)
    assert await _sent(mm, "warning", 72.0, settings) == ["prevention"]


@pytest.mark.asyncio
async def test_boost_cycles_of_one_risk_send_one_risk_and_one_prevention_message(mm, clock):
    """The boost lowers the surface RH below the band, after the release the wall cools back (#592).

    The messages stay up through the cycles; the next boost of the same risk is silent.
    """
    settings = _settings_prevention_notify(mold_notification_cooldown=60)
    sent = await _sent(mm, "warning", 72.0, settings)
    with patch.object(mm, "_dismiss", wraps=mm._dismiss) as dismiss:
        for _ in range(8):
            await _release(mm, clock, settings)
            clock["t"] += 2 * 3600
            sent += await _sent(mm, "warning", 72.0, settings)
    assert sent == ["risk", "prevention"]
    dismiss.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_boost_cycle_after_a_day_sends_a_reminder(mm, clock):
    settings = _settings_prevention_notify(mold_detection_enabled=False, mold_notification_cooldown=60)
    assert await _sent(mm, "warning", 72.0, settings) == ["prevention"]
    for _ in range(2):
        await _release(mm, clock, settings)
        clock["t"] += 8 * 3600
        assert await _sent(mm, "warning", 72.0, settings) == []
    await _release(mm, clock, settings)
    clock["t"] += 8 * 3600
    assert await _sent(mm, "warning", 72.0, settings) == ["prevention"]


@pytest.mark.asyncio
async def test_a_boost_that_ended_while_ha_was_down_keeps_its_notice_episode(hass, mm, clock):
    settings = _settings_prevention_notify(mold_detection_enabled=False, mold_notification_cooldown=60)
    assert await _sent(mm, "warning", 72.0, settings) == ["prevention"]
    restarted = MoldManager(hass)
    restarted.load_state(mm.get_state())
    clock["t"] += COOLDOWN_S
    assert await _sent(restarted, "ok", 60.0, settings, humidity=50.0) == []
    assert await _sent(restarted, "warning", 72.0, settings) == []
    await _release(restarted, clock, settings)
    await _dry_for(restarted, clock, settings, CLEAR_S)
    assert await _sent(restarted, "warning", 72.0, settings) == ["prevention"]


@pytest.mark.asyncio
async def test_switching_mold_off_and_on_keeps_the_cooldown(mm, clock):
    settings = _notify_settings()
    off = {**settings, "mold_detection_enabled": False}
    assert await _sent(mm, "warning", 72.0, settings) == ["risk"]
    await _sent(mm, "warning", 72.0, off)
    assert "bath" not in mm._risk_since
    assert await _sent(mm, "warning", 72.0, settings) == []
    clock["t"] += COOLDOWN_S
    assert await _sent(mm, "warning", 72.0, settings) == ["risk"]


@pytest.mark.asyncio
@pytest.mark.parametrize("prevention", [False, True])
async def test_switching_mold_off_after_a_dip_takes_the_messages_down(mm, clock, prevention):
    """Between a dip or a boost end and the end of the risk the messages are still up (#592)."""
    settings = _settings_prevention_notify(mold_prevention_enabled=prevention, mold_notification_cooldown=60)
    await _sent(mm, "warning", 72.0, settings)
    if prevention:
        await _release(mm, clock, settings)
    else:
        assert await _sent(mm, "ok", 60.0, settings, humidity=50.0) == []
    off = {**settings, "mold_detection_enabled": False, "mold_prevention_enabled": False}
    with patch.object(mm, "_dismiss", wraps=mm._dismiss) as dismiss:
        await _sent(mm, "ok", 60.0, off, humidity=50.0)
        await _sent(mm, "ok", 60.0, off, humidity=50.0)
    assert [c.args[1] for c in dismiss.await_args_list] == ["risk", "prevention"]


@pytest.mark.asyncio
async def test_switching_mold_off_clears_the_push_that_went_out(mm, clock):
    targets = [{"entity_id": "notify.mobile_app_pixel"}]
    settings = _notify_settings(mold_notification_targets=targets)
    off = {**settings, "mold_detection_enabled": False}
    with patch("custom_components.roommind.managers.mold_manager.async_clear_mold_notification") as clear:
        assert await _sent(mm, "warning", 72.0, settings) == ["risk"]
        await _sent(mm, "warning", 72.0, off)
        clear.assert_awaited_once_with(mm.hass, "bath", targets, "risk")
        await _sent(mm, "warning", 72.0, off)
        clear.assert_awaited_once()


@pytest.mark.asyncio
async def test_switching_mold_off_clears_no_push_when_only_the_sidebar_got_the_message(mm, clock):
    settings = _notify_settings()
    with patch("custom_components.roommind.managers.mold_manager.async_clear_mold_notification") as clear:
        await _sent(mm, "warning", 72.0, settings)
        mm._pushed.clear()  # the sender fell back to the sidebar
        await _sent(mm, "warning", 72.0, {**settings, "mold_detection_enabled": False})
    clear.assert_not_called()


@pytest.mark.asyncio
async def test_removing_a_room_forgets_its_push_and_cooldown(mm, clock):
    settings = _notify_settings()
    assert await _sent(mm, "warning", 72.0, settings) == ["risk"]
    mm.remove_room("bath")
    assert mm.get_state() == {} and not mm._pushed
    assert await _sent(mm, "warning", 72.0, settings) == ["risk"]


@pytest.mark.asyncio
async def test_the_end_of_the_risk_clears_the_pushes_that_went_out(mm, clock):
    risk_targets = [{"entity_id": "notify.mobile_app_pixel"}]
    prevention_targets = [{"entity_id": "notify.mobile_app_fold"}]
    settings = _settings_prevention_notify(
        mold_notification_targets=risk_targets,
        mold_prevention_notify_targets=prevention_targets,
        mold_notification_cooldown=60,
    )
    with patch("custom_components.roommind.managers.mold_manager.async_clear_mold_notification") as clear:
        assert await _sent(mm, "warning", 72.0, settings) == ["risk", "prevention"]
        await _release(mm, clock, settings)
        clear.assert_not_awaited()
        await _dry_for(mm, clock, settings, CLEAR_S)
        assert [c.args[2:] for c in clear.await_args_list] == [
            (risk_targets, "risk"),
            (prevention_targets, "prevention"),
        ]
        await _dry_for(mm, clock, settings, 3600)
        assert clear.await_count == 2


@pytest.mark.asyncio
async def test_the_end_of_the_boost_clears_no_push_when_none_went_out(mm, clock):
    settings = _settings_prevention_notify(mold_detection_enabled=False, mold_prevention_notify_enabled=False)
    with patch("custom_components.roommind.managers.mold_manager.async_clear_mold_notification") as clear:
        await _sent(mm, "warning", 72.0, settings)
        await _release(mm, clock, settings)
    clear.assert_not_called()


@pytest.mark.asyncio
async def test_dismissing_a_deleted_room_clears_sidebar_and_pushes(mm, clock):
    targets = [{"entity_id": "notify.mobile_app_pixel"}]
    settings = _notify_settings(mold_notification_targets=targets)
    with patch("custom_components.roommind.managers.mold_manager.async_clear_mold_notification") as clear:
        assert await _sent(mm, "warning", 72.0, settings) == ["risk"]
        with patch("custom_components.roommind.managers.mold_manager.dismiss_mold_notification") as sidebar:
            await mm.async_dismiss_room("bath")
        clear.assert_awaited_once_with(mm.hass, "bath", targets, "risk")
        assert [c.args[1:] for c in sidebar.call_args_list] == [("bath", "risk"), ("bath", "prevention")]
        await mm.async_dismiss_room("bath")
        clear.assert_awaited_once()
