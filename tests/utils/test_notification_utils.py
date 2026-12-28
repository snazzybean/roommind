"""Tests for notification_utils.py — notification sending and throttling."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import homeassistant.helpers.config_validation as cv
import pytest
import voluptuous as vol
from homeassistant.components.notify.const import NOTIFY_SERVICE_SCHEMA

from custom_components.roommind.utils.notification_utils import (
    NotificationThrottler,
    async_clear_mold_notification,
    async_notification_text,
    async_send_mold_notification,
    dismiss_mold_notification,
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("language", "expected_title", "missing"),
    [
        ("cs", "RoomMind: chybí venkovní teplota", "(nenastaveno)"),
        ("cs-CZ", "RoomMind: chybí venkovní teplota", "(nenastaveno)"),
        ("sk", "RoomMind: chýba vonkajšia teplota", "(nenastavené)"),
        ("sk-SK", "RoomMind: chýba vonkajšia teplota", "(nenastavené)"),
        ("de", "RoomMind: no outdoor temperature", "(not configured)"),
    ],
)
async def test_notification_uses_system_language(hass, language, expected_title, missing):
    """Translate the title and format both configured and missing sources."""
    hass.config.language = language

    title, message = await async_notification_text(hass, "outdoor_unavailable", sensor="sensor.outdoor", weather=None)

    assert title == expected_title
    assert "`sensor.outdoor`" in message
    assert f"`{missing}`" in message


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("language", "expected_title"),
    [
        ("cs", "RoomMind: kritické riziko plísně"),
        ("sk", "RoomMind: kritické riziko plesní"),
        ("en", "RoomMind: critical mold risk"),
    ],
)
async def test_critical_mold_notification_keeps_severity(hass, language, expected_title):
    hass.config.language = language

    title, message = await async_notification_text(
        hass, "mold_risk", critical=True, area="Test", room_humidity=70, surface_humidity=80
    )

    assert title == expected_title
    assert all(value in message for value in ("Test", "70", "80"))


@pytest.mark.asyncio
async def test_notification_falls_back_to_english_when_a_format_is_broken(hass, monkeypatch):
    """A translation with a bad format code must not raise into the update cycle."""
    hass.config.language = "cs"

    async def broken(_hass, language):
        if language == "cs":
            return {
                "notification_not_configured": "(nenastaveno)",
                "notification_outdoor_unavailable_title": "RoomMind: chybí venkovní teplota",
                "notification_outdoor_unavailable_message": "Vadný formát {sensor:.0f}",
            }
        from custom_components.roommind.utils.notification_utils import _common_from_file

        return _common_from_file("en")

    monkeypatch.setattr("custom_components.roommind.utils.notification_utils._common_strings", broken)

    title, message = await async_notification_text(hass, "outdoor_unavailable", sensor="sensor.outdoor", weather=None)

    assert title == "RoomMind: no outdoor temperature"
    assert "`sensor.outdoor`" in message


# --- NotificationThrottler ---


class TestNotificationThrottler:
    def test_allows_first_send(self):
        """First send for a key should always be allowed."""
        throttler = NotificationThrottler()
        assert throttler.should_send("test_key", cooldown_seconds=3600) is True

    def test_blocks_within_cooldown(self):
        """Should block if cooldown has not elapsed."""
        throttler = NotificationThrottler()
        throttler.record_sent("test_key")
        assert throttler.should_send("test_key", cooldown_seconds=3600) is False

    def test_allows_after_cooldown(self):
        """Should allow after cooldown has elapsed."""
        throttler = NotificationThrottler()
        throttler._last_sent["test_key"] = time.time() - 3601
        assert throttler.should_send("test_key", cooldown_seconds=3600) is True

    def test_independent_keys(self):
        """Different keys have independent cooldowns."""
        throttler = NotificationThrottler()
        throttler.record_sent("key_a")
        assert throttler.should_send("key_a", cooldown_seconds=3600) is False
        assert throttler.should_send("key_b", cooldown_seconds=3600) is True

    def test_clear_resets_throttle(self):
        """Clearing a key allows immediate re-send."""
        throttler = NotificationThrottler()
        throttler.record_sent("test_key")
        assert throttler.should_send("test_key", cooldown_seconds=3600) is False
        throttler.clear("test_key")
        assert throttler.should_send("test_key", cooldown_seconds=3600) is True

    def test_clear_nonexistent_key_safe(self):
        """Clearing a key that was never recorded should not error."""
        throttler = NotificationThrottler()
        throttler.clear("nonexistent")  # should not raise

    def test_one_message_per_episode(self):
        """While the episode runs nothing goes out again, however long it lasts (#592)."""
        throttler = NotificationThrottler()
        throttler.record_sent("k", now=1000.0)
        assert throttler.should_send("k", 3600, now=1000.0 + 86400) is False
        throttler.end_episode("k")
        assert throttler.should_send("k", 3600, now=1000.0 + 600) is False
        assert throttler.should_send("k", 3600, now=1000.0 + 3600) is True

    def test_dirty_only_on_a_change(self):
        throttler = NotificationThrottler()
        throttler.end_episode("k")
        throttler.clear("k")
        assert throttler.dirty is False
        throttler.record_sent("k", now=1.0)
        assert throttler.dirty is True
        throttler.dirty = False
        throttler.end_episode("k")
        assert throttler.dirty is True
        throttler.dirty = False
        throttler.end_episode("k")
        assert throttler.dirty is False
        throttler.clear("k")
        assert throttler.dirty is True

    def test_state_survives_a_restart(self):
        throttler = NotificationThrottler()
        throttler.record_sent("a", now=100.0)
        throttler.record_sent("b", now=200.0)
        throttler.end_episode("b")
        restored = NotificationThrottler()
        restored.load_state(throttler.get_state())
        assert restored.get_state() == {
            "a": {"sent": 100.0, "open": True, "severity": 0},
            "b": {"sent": 200.0, "open": False, "severity": 0},
        }
        assert restored.should_send("a", 60, now=10_000.0) is False
        assert restored.should_send("b", 60, now=10_000.0) is True
        assert restored.dirty is False

    def test_a_send_time_in_the_future_counts_as_now(self):
        throttler = NotificationThrottler()
        throttler.load_state({"k": {"sent": time.time() + 30 * 86400, "open": False}})
        assert throttler.should_send("k", 3600, now=time.time() + 3600) is True

    def test_a_worse_risk_or_a_due_reminder_sends_again_inside_the_episode(self):
        throttler = NotificationThrottler()
        throttler.record_sent("k", now=0.0, severity=1)
        assert throttler.should_send("k", 3600, now=600.0, severity=2) is False  # cooldown first
        assert throttler.should_send("k", 3600, now=3600.0, severity=1, remind_after=86400) is False
        assert throttler.should_send("k", 3600, now=3600.0, severity=2) is True
        throttler.record_sent("k", now=3600.0, severity=2)
        # A reminder at a lower level keeps the worst one: the next critical is no news
        throttler.record_sent("k", now=90000.0, severity=1)
        assert throttler.should_send("k", 3600, now=95000.0, severity=2) is False
        assert throttler.should_send("k", 3600, now=90000.0 + 86400, severity=1, remind_after=86400) is True
        throttler.end_episode("k")
        assert throttler.get_state()["k"]["severity"] == 0

    def test_load_state_skips_broken_entries(self):
        throttler = NotificationThrottler()
        throttler.load_state(
            {"a": {"sent": "x"}, "b": 5, "c": {"sent": 7, "open": True}, "d": {"sent": 8, "severity": "high"}}
        )
        assert throttler.get_state() == {"c": {"sent": 7.0, "open": True, "severity": 0}}
        throttler.load_state(None)  # type: ignore[arg-type]
        assert throttler.get_state() == {}


# --- async_send_mold_notification ---

# The schemas Home Assistant registers: the entity action only takes message and title
# (extra keys rejected), a legacy notify service also takes data (#502).
SEND_MESSAGE_SCHEMA = cv.make_entity_service_schema(
    {vol.Required("message"): cv.string, vol.Optional("title"): cv.string}
)


def _notify_hass(entities: frozenset[str] = frozenset(), legacy: frozenset[str] = frozenset()) -> MagicMock:
    """hass whose notify actions validate like Home Assistant's."""
    hass = MagicMock()
    hass.states.get = MagicMock(side_effect=lambda eid: MagicMock(state="unknown") if eid in entities else None)
    hass.services.has_service = MagicMock(side_effect=lambda domain, service: domain == "notify" and service in legacy)

    async def _call(domain, service, data, **kwargs):
        if service == "send_message":
            SEND_MESSAGE_SCHEMA(data)
        else:
            NOTIFY_SERVICE_SCHEMA(data)

    hass.services.async_call = AsyncMock(side_effect=_call)
    return hass


async def _send(hass, *args, **kwargs):
    """Call async_send_mold_notification and wait for its background delivery."""
    hass.async_create_background_task = MagicMock(side_effect=lambda coro, name: asyncio.ensure_future(coro))
    task = await async_send_mold_notification(hass, *args, **kwargs)
    if task is not None:
        await task
    return task


@pytest.mark.asyncio
async def test_notify_entity_gets_message_and_title_only():
    """A notify entity (Mobile App since 2024) must not get data: HA rejects the call (#502)."""
    hass = _notify_hass(entities=frozenset({"notify.pixel_9"}))
    targets = [{"entity_id": "notify.pixel_9", "person_entity": "", "notify_when": "always"}]

    with patch("custom_components.roommind.utils.notification_utils.async_create") as mock_create:
        await _send(hass, "living_room", "Wohnzimmer", targets, "Alert", "RoomMind")

    hass.services.async_call.assert_awaited_once_with(
        "notify",
        "send_message",
        {"entity_id": "notify.pixel_9", "message": "Alert", "title": "RoomMind"},
        blocking=True,
    )
    mock_create.assert_not_called()


@pytest.mark.asyncio
async def test_unavailable_notify_entity_counts_as_failed():
    """HA skips an unavailable entity without an error; the alert must still reach the sidebar."""
    hass = _notify_hass(entities=frozenset({"notify.pixel_9"}))
    hass.states.get = MagicMock(return_value=MagicMock(state="unavailable"))
    targets = [{"entity_id": "notify.pixel_9", "person_entity": "", "notify_when": "always"}]

    with patch("custom_components.roommind.utils.notification_utils.async_create") as mock_create:
        await _send(hass, "living_room", "Wohnzimmer", targets, "Alert", "RoomMind")

    hass.services.async_call.assert_not_awaited()
    mock_create.assert_called_once()


@pytest.mark.asyncio
async def test_other_legacy_services_get_no_data():
    """Only the Companion app knows tag and group; e.g. signal_messenger rejects them."""
    hass = _notify_hass(legacy=frozenset({"signal_home"}))
    targets = [{"entity_id": "notify.signal_home", "person_entity": "", "notify_when": "always"}]

    await _send(hass, "living_room", "Wohnzimmer", targets, "Alert", "RoomMind")

    hass.services.async_call.assert_awaited_once_with(
        "notify", "signal_home", {"message": "Alert", "title": "RoomMind"}, blocking=True
    )


@pytest.mark.asyncio
async def test_delivery_waits_in_the_background_and_a_hanging_push_falls_back(monkeypatch):
    """The cycle gets the task back before the push answers; a push that never answers times out."""
    monkeypatch.setattr("custom_components.roommind.utils.notification_utils.NOTIFY_TIMEOUT_S", 0.05)
    hass = _notify_hass(entities=frozenset({"notify.pixel_9"}))
    hass.async_create_background_task = MagicMock(side_effect=lambda coro, name: asyncio.ensure_future(coro))

    async def _hangs(*args, **kwargs):
        await asyncio.sleep(10)

    hass.services.async_call.side_effect = _hangs
    targets = [{"entity_id": "notify.pixel_9", "person_entity": "", "notify_when": "always"}]

    with patch("custom_components.roommind.utils.notification_utils.async_create") as mock_create:
        task = await async_send_mold_notification(hass, "living_room", "Wohnzimmer", targets, "Alert", "RoomMind")
        assert task is not None and not task.done()
        mock_create.assert_not_called()
        await task

    mock_create.assert_called_once()


@pytest.mark.asyncio
async def test_legacy_notify_service_keeps_tag_and_group():
    """A legacy service typed in by hand is called directly, with the tag that replaces the room's last alert."""
    hass = _notify_hass(legacy=frozenset({"mobile_app_phone_a"}))
    targets = [{"entity_id": "notify.mobile_app_phone_a", "person_entity": "", "notify_when": "always"}]

    with patch("custom_components.roommind.utils.notification_utils.async_create") as mock_create:
        await _send(hass, "bedroom", "Schlafzimmer", targets, "Prevention active", "RoomMind", tag_suffix="prevention")

    hass.services.async_call.assert_awaited_once_with(
        "notify",
        "mobile_app_phone_a",
        {
            "message": "Prevention active",
            "title": "RoomMind",
            "data": {"tag": "roommind_mold_bedroom_prevention", "group": "roommind"},
        },
        blocking=True,
    )
    mock_create.assert_not_called()


def _companion(hass, entity_id="notify.pixel_8", platform="mobile_app", targets=None):
    """Register *entity_id* as the notify entity of the Companion app with webhook "hook_a".

    *targets* are the app's legacy targets as HA registers them (service name -> webhook id).
    """
    entry = SimpleNamespace(platform=platform, config_entry_id="entry1")
    registry = MagicMock()
    registry.async_get = MagicMock(side_effect=lambda eid: entry if eid == entity_id else None)
    hass.config_entries.async_get_entry = MagicMock(
        side_effect=lambda eid: SimpleNamespace(data={"webhook_id": "hook_a"}) if eid == "entry1" else None
    )
    registered = {"mobile_app_pixel_8": "hook_a"} if targets is None else targets
    hass.data = {"mobile_app": {"notify": SimpleNamespace(registered_targets=registered)}}
    return patch("custom_components.roommind.utils.notification_utils.er.async_get", return_value=registry)


@pytest.mark.asyncio
async def test_companion_notify_entity_gets_the_tag_through_its_app_service():
    """notify.send_message has no tag, so every alert stacked on the phone (#592); the app's
    own service takes it and replaces the room's last alert."""
    hass = _notify_hass(entities=frozenset({"notify.pixel_8"}), legacy=frozenset({"mobile_app_pixel_8"}))
    targets = [{"entity_id": "notify.pixel_8", "person_entity": "", "notify_when": "always"}]

    with _companion(hass), patch("custom_components.roommind.utils.notification_utils.async_create") as mock_create:
        await _send(hass, "bathroom", "Bathroom", targets, "Mold risk", "RoomMind")

    hass.services.async_call.assert_awaited_once_with(
        "notify",
        "mobile_app_pixel_8",
        {
            "message": "Mold risk",
            "title": "RoomMind",
            "data": {"tag": "roommind_mold_bathroom_risk", "group": "roommind"},
        },
        blocking=True,
    )
    mock_create.assert_not_called()


@pytest.mark.parametrize(
    ("platform", "legacy"),
    [("mobile_app", frozenset()), ("telegram_bot", frozenset({"mobile_app_pixel_8"}))],
    ids=["no_app_service", "other_integration"],
)
@pytest.mark.asyncio
async def test_notify_entity_without_an_app_service_keeps_send_message(platform, legacy):
    hass = _notify_hass(entities=frozenset({"notify.pixel_8"}), legacy=legacy)
    targets = [{"entity_id": "notify.pixel_8", "person_entity": "", "notify_when": "always"}]

    with _companion(hass, platform=platform), patch("custom_components.roommind.utils.notification_utils.async_create"):
        await _send(hass, "bathroom", "Bathroom", targets, "Mold risk", "RoomMind")

    hass.services.async_call.assert_awaited_once_with(
        "notify",
        "send_message",
        {"entity_id": "notify.pixel_8", "message": "Mold risk", "title": "RoomMind"},
        blocking=True,
    )


@pytest.mark.asyncio
async def test_two_phones_with_the_same_name_keep_send_message():
    """HA gives a shared device name's service to the phone registered last; the other phone
    must not have its alerts sent there."""
    hass = _notify_hass(entities=frozenset({"notify.pixel_8"}), legacy=frozenset({"mobile_app_pixel_8"}))
    targets = [{"entity_id": "notify.pixel_8", "person_entity": "", "notify_when": "always"}]

    with (
        _companion(hass, targets={"mobile_app_pixel_8": "hook_b"}),
        patch("custom_components.roommind.utils.notification_utils.async_create"),
    ):
        await _send(hass, "bathroom", "Bathroom", targets, "Mold risk", "RoomMind")

    assert hass.services.async_call.await_args.args[1] == "send_message"


@pytest.mark.asyncio
async def test_a_phone_without_a_webhook_keeps_send_message():
    hass = _notify_hass(entities=frozenset({"notify.pixel_8"}), legacy=frozenset({"mobile_app_pixel_8"}))
    targets = [{"entity_id": "notify.pixel_8", "person_entity": "", "notify_when": "always"}]

    with _companion(hass), patch("custom_components.roommind.utils.notification_utils.async_create"):
        hass.config_entries.async_get_entry = MagicMock(return_value=None)
        await _send(hass, "bathroom", "Bathroom", targets, "Mold risk", "RoomMind")

    assert hass.services.async_call.await_args.args[1] == "send_message"


@pytest.mark.asyncio
async def test_notify_entity_without_a_registry_entry_keeps_send_message():
    hass = _notify_hass(entities=frozenset({"notify.pixel_8"}), legacy=frozenset({"mobile_app_pixel_8"}))
    targets = [{"entity_id": "notify.pixel_8", "person_entity": "", "notify_when": "always"}]

    with (
        _companion(hass, entity_id="notify.other"),
        patch("custom_components.roommind.utils.notification_utils.async_create"),
    ):
        await _send(hass, "bathroom", "Bathroom", targets, "Mold risk", "RoomMind")

    assert hass.services.async_call.await_args.args[1] == "send_message"


@pytest.mark.asyncio
async def test_unknown_notify_target_falls_back_to_persistent():
    """Neither entity nor service: nothing is called, the warning names the target, the sidebar gets it."""
    hass = _notify_hass()
    targets = [{"entity_id": "notify.gone_phone", "person_entity": "", "notify_when": "always"}]

    with (
        patch("custom_components.roommind.utils.notification_utils.async_create") as mock_create,
        patch("custom_components.roommind.utils.notification_utils._LOGGER") as log,
    ):
        await _send(hass, "living_room", "Wohnzimmer", targets, "Alert", "RoomMind")

    hass.services.async_call.assert_not_awaited()
    mock_create.assert_called_once()
    assert "notify.gone_phone" in str(log.warning.call_args)


@pytest.mark.asyncio
async def test_one_target_failing_does_not_drop_the_others():
    """A failing target is logged with the reason; the others still get the alert, no fallback."""
    hass = _notify_hass(entities=frozenset({"notify.pixel_9", "notify.tablet"}))
    hass.services.async_call.side_effect = [Exception("device not connected"), None]
    targets = [
        {"entity_id": "notify.pixel_9", "person_entity": "", "notify_when": "always"},
        {"entity_id": "notify.tablet", "person_entity": "", "notify_when": "always"},
    ]

    with (
        patch("custom_components.roommind.utils.notification_utils.async_create") as mock_create,
        patch("custom_components.roommind.utils.notification_utils._LOGGER") as log,
    ):
        await _send(hass, "living_room", "Wohnzimmer", targets, "Alert", "RoomMind")

    assert hass.services.async_call.await_count == 2
    mock_create.assert_not_called()
    assert "device not connected" in str(log.warning.call_args)


@pytest.mark.asyncio
async def test_send_notification_with_targets():
    """Should call notify.send_message for each target."""
    hass = _notify_hass(entities=frozenset({"notify.phone_a", "notify.phone_b"}))

    targets = [
        {"entity_id": "notify.phone_a", "person_entity": "", "notify_when": "always"},
        {"entity_id": "notify.phone_b", "person_entity": "", "notify_when": "always"},
    ]

    await _send(
        hass,
        "living_room",
        "Wohnzimmer",
        targets,
        message="Test mold alert",
        title="RoomMind: Test",
    )

    assert hass.services.async_call.call_count == 2
    for call in hass.services.async_call.call_args_list:
        assert call[0][0] == "notify"
        assert call[0][1] == "send_message"
        assert call[0][2]["message"] == "Test mold alert"
        assert "data" not in call[0][2]


@pytest.mark.asyncio
async def test_send_notification_home_only_skips_away():
    """Target with home_only should be skipped when person is away."""
    hass = MagicMock()
    hass.services.async_call = AsyncMock()

    person_state = MagicMock()
    person_state.state = "not_home"
    hass.states.get = MagicMock(return_value=person_state)

    targets = [
        {"entity_id": "notify.mobile_app_kevin", "person_entity": "person.kevin", "notify_when": "home_only"},
    ]

    with patch("custom_components.roommind.utils.notification_utils.async_create") as mock_persistent:
        await _send(
            hass,
            "living_room",
            "Wohnzimmer",
            targets,
            message="Test",
            title="Test",
        )

    # notify service should NOT be called
    hass.services.async_call.assert_not_called()
    # Fallback persistent notification should be created (all targets skipped)
    mock_persistent.assert_called_once()


@pytest.mark.asyncio
async def test_send_notification_home_only_sends_when_home():
    """Target with home_only should be sent when person is home."""
    hass = MagicMock()
    hass.services.async_call = AsyncMock()

    person_state = MagicMock()
    person_state.state = "home"
    hass.states.get = MagicMock(return_value=person_state)

    targets = [
        {"entity_id": "notify.mobile_app_kevin", "person_entity": "person.kevin", "notify_when": "home_only"},
    ]

    await _send(
        hass,
        "living_room",
        "Wohnzimmer",
        targets,
        message="Test",
        title="Test",
    )

    hass.services.async_call.assert_called_once()


@pytest.mark.asyncio
async def test_send_notification_no_targets_persistent():
    """Empty targets list → fallback to persistent notification."""
    hass = MagicMock()

    with patch("custom_components.roommind.utils.notification_utils.async_create") as mock_create:
        await _send(
            hass,
            "living_room",
            "Wohnzimmer",
            [],
            message="Test mold alert",
            title="RoomMind: Test",
        )

    mock_create.assert_called_once_with(
        hass,
        "Test mold alert",
        title="RoomMind: Test",
        notification_id="roommind_mold_living_room_risk",
    )


@pytest.mark.asyncio
async def test_send_notification_person_unavailable_treated_as_home():
    """Person entity unavailable → treated as home (fail-safe)."""
    hass = MagicMock()
    hass.services.async_call = AsyncMock()

    person_state = MagicMock()
    person_state.state = "unavailable"
    hass.states.get = MagicMock(
        side_effect=lambda eid: person_state if eid == "person.resident" else MagicMock(state="unknown")
    )

    targets = [
        {"entity_id": "notify.mobile_app_phone_a", "person_entity": "person.resident", "notify_when": "home_only"},
    ]

    await _send(
        hass,
        "living_room",
        "Wohnzimmer",
        targets,
        message="Test",
        title="Test",
    )

    # Should send because unavailable is treated as home
    hass.services.async_call.assert_called_once()


# --- dismiss_mold_notification ---


def test_dismiss_notification():
    """Should dismiss persistent notification with correct ID."""
    hass = MagicMock()

    with patch("custom_components.roommind.utils.notification_utils.async_dismiss") as mock_dismiss:
        dismiss_mold_notification(hass, "living_room", "risk")

    mock_dismiss.assert_called_once_with(hass, "roommind_mold_living_room_risk")


def test_dismiss_notification_prevention_suffix():
    """Should use correct suffix for prevention notifications."""
    hass = MagicMock()

    with patch("custom_components.roommind.utils.notification_utils.async_dismiss") as mock_dismiss:
        dismiss_mold_notification(hass, "bedroom", "prevention")

    mock_dismiss.assert_called_once_with(hass, "roommind_mold_bedroom_prevention")


def test_dismiss_notification_own_prefix():
    """Battery messages have their own id prefix (#229)."""
    hass = MagicMock()

    with patch("custom_components.roommind.utils.notification_utils.async_dismiss") as mock_dismiss:
        dismiss_mold_notification(hass, "bad", "trv", prefix="roommind_battery_")

    mock_dismiss.assert_called_once_with(hass, "roommind_battery_bad_trv")


@pytest.mark.asyncio
async def test_send_notification_skips_target_with_empty_entity_id():
    """Target with empty entity_id should be skipped (no notify call)."""
    hass = MagicMock()
    hass.services.async_call = AsyncMock()

    targets = [{"entity_id": "", "person_entity": "", "notify_when": "always"}]

    with patch("custom_components.roommind.utils.notification_utils.async_create") as mock_create:
        await _send(
            hass,
            "living_room",
            "Wohnzimmer",
            targets,
            message="Test",
            title="Test",
        )

    hass.services.async_call.assert_not_called()
    mock_create.assert_called_once()


@pytest.mark.asyncio
async def test_send_notification_service_exception_triggers_fallback():
    """If notify service raises, warning is logged and fallback is used."""
    hass = MagicMock()
    hass.services.async_call = AsyncMock(side_effect=Exception("service unavailable"))

    targets = [{"entity_id": "notify.test", "person_entity": "", "notify_when": "always"}]

    with patch("custom_components.roommind.utils.notification_utils.async_create") as mock_create:
        await _send(
            hass,
            "living_room",
            "Wohnzimmer",
            targets,
            message="Test",
            title="Test",
        )

    mock_create.assert_called_once()


@pytest.mark.asyncio
async def test_clear_takes_the_tagged_push_off_the_companion_phone():
    hass = _notify_hass(entities=frozenset({"notify.pixel_8"}), legacy=frozenset({"mobile_app_pixel_8"}))
    targets = [{"entity_id": "notify.pixel_8", "person_entity": "p", "notify_when": "home_only"}]

    with _companion(hass):
        await async_clear_mold_notification(hass, "bathroom", targets, "risk")

    hass.services.async_call.assert_awaited_once_with(
        "notify",
        "mobile_app_pixel_8",
        {"message": "clear_notification", "data": {"tag": "roommind_mold_bathroom_risk"}},
        blocking=True,
    )


@pytest.mark.asyncio
async def test_clear_reaches_a_legacy_app_service_and_skips_other_targets():
    hass = _notify_hass(
        entities=frozenset({"notify.telegram"}), legacy=frozenset({"mobile_app_phone_a", "telegram_bot", "x"})
    )
    targets = [
        {"entity_id": "notify.mobile_app_phone_a"},
        {"entity_id": "notify.telegram"},
        {"entity_id": "notify.x"},
        {"entity_id": "notify.unknown"},
        {"entity_id": ""},
    ]

    await async_clear_mold_notification(hass, "bedroom", targets, "prevention")

    hass.services.async_call.assert_awaited_once_with(
        "notify",
        "mobile_app_phone_a",
        {"message": "clear_notification", "data": {"tag": "roommind_mold_bedroom_prevention"}},
        blocking=True,
    )


@pytest.mark.asyncio
async def test_clear_failing_on_one_phone_does_not_stop_the_next():
    hass = _notify_hass(legacy=frozenset({"mobile_app_a", "mobile_app_b"}))
    hass.services.async_call = AsyncMock(side_effect=[RuntimeError("offline"), None])
    targets = [{"entity_id": "notify.mobile_app_a"}, {"entity_id": "notify.mobile_app_b"}]

    await async_clear_mold_notification(hass, "bath", targets)

    assert hass.services.async_call.await_count == 2
