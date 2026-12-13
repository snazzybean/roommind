"""Tests for battery_manager.py: battery state of the room devices (#229)."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from custom_components.roommind.managers import battery_manager as bm
from custom_components.roommind.managers.battery_manager import BatteryManager

NOW = 1_700_000_000.0
TRV = "climate.bad_trv"
ROOMS = {"bad": {"devices": [{"entity_id": TRV, "type": "trv"}]}}
NAMES = {"bad": "Bad"}
NOTIFY = {"battery_notify_enabled": True, "mold_notification_targets": []}


def _state(state, attrs=None, changed=NOW):
    return SimpleNamespace(state=state, attributes=attrs or {}, last_changed=datetime.fromtimestamp(changed, tz=UTC))


def _entry(entity_id, device_class="battery", disabled=None, original=None):
    return SimpleNamespace(
        entity_id=entity_id,
        domain=entity_id.partition(".")[0],
        device_class=device_class,
        original_device_class=original,
        disabled_by=disabled,
        device_id="dev1",
    )


class _Env:
    """hass with states and a registry: the TRV and the battery entities on device dev1."""

    def __init__(self, states: dict, entries: list | None = None, device_name: str | None = "TRV Bad"):
        self.hass = MagicMock()
        self.hass.states.get = states.get
        self.states = states
        registry = MagicMock()
        registry.async_get = lambda eid: SimpleNamespace(device_id="dev1", disabled_by=None) if eid == TRV else None
        self.patches = [
            patch.object(bm.er, "async_get", return_value=registry),
            patch.object(bm.er, "async_entries_for_device", return_value=entries or []),
            patch.object(
                bm.dr,
                "async_get",
                return_value=SimpleNamespace(
                    async_get=lambda _id: SimpleNamespace(name_by_user=None, name=device_name)
                ),
            ),
            patch.object(bm, "async_send_mold_notification", new=MagicMock(side_effect=self._sent)),
            patch.object(bm, "dismiss_mold_notification"),
        ]
        self.sent: list[dict] = []

    async def _sent_coro(self):
        return None

    def _sent(self, *args, **kwargs):
        self.sent.append({"args": args, **kwargs})
        return self._sent_coro()

    def __enter__(self):
        mocks = [p.start() for p in self.patches]
        self.dismiss = mocks[-1]
        return self

    def __exit__(self, *exc):
        for p in self.patches:
            p.stop()


def _pct_env(pct, climate=None, **kw):
    states = {TRV: climate or _state("heat", {"friendly_name": "Thermostat Bad"})}
    if pct is not None:
        states["sensor.bad_trv_battery"] = _state(str(pct), {"unit_of_measurement": "%"})
    return _Env(states, [_entry("sensor.bad_trv_battery"), _entry(TRV, device_class=None)], **kw)


@pytest.mark.asyncio
async def test_a_device_without_battery_has_no_problem():
    with _Env({TRV: _state("heat")}):
        mgr = BatteryManager(MagicMock())
        mgr.hass.states.get = lambda eid: _state("heat")
        assert (await mgr.async_update(ROOMS, NAMES, {}, NOW)) == {"bad": []}


def test_describe_lists_only_devices_with_a_battery_and_what_the_judgement_rests_on():
    with _pct_env(20) as env:
        mgr = BatteryManager(env.hass)
        mgr._low.add(TRV)
        assert mgr.describe([TRV, "climate.none"]) == [
            {
                "entity_id": TRV,
                "level": 20.0,
                "low_flag": None,
                "judged_low": True,
                "last_problem": None,
                "episode_open": False,
            }
        ]
    with _Env({TRV: _state("heat")}) as env:
        assert BatteryManager(env.hass).describe([TRV]) == []


@pytest.mark.asyncio
async def test_low_percent_sensor_gives_a_low_issue_with_name_and_level():
    with _pct_env(12) as env:
        mgr = BatteryManager(env.hass)
        result = await mgr.async_update(ROOMS, NAMES, {}, NOW)
    assert result == {"bad": [{"entity_id": TRV, "name": "Thermostat Bad", "state": "low", "level": 12}]}


@pytest.mark.asyncio
async def test_fine_battery_and_unit_other_than_percent_are_ignored():
    with _pct_env(80) as env:
        assert (await BatteryManager(env.hass).async_update(ROOMS, NAMES, {}, NOW)) == {"bad": []}
    env = _pct_env(None)
    env.states["sensor.bad_trv_battery"] = _state("3.0", {"unit_of_measurement": "V"})
    with env:
        assert (await BatteryManager(env.hass).async_update(ROOMS, NAMES, {}, NOW)) == {"bad": []}


@pytest.mark.asyncio
async def test_disabled_or_other_class_entities_are_not_batteries():
    states = {TRV: _state("heat"), "sensor.x": _state("3", {"unit_of_measurement": "%"})}
    entries = [_entry("sensor.x", disabled="user"), _entry("sensor.y", device_class="temperature")]
    with _Env(states, entries) as env:
        mgr = BatteryManager(env.hass)
        assert mgr.judge(TRV, NOW) == (None, None, True)


@pytest.mark.asyncio
async def test_original_device_class_counts():
    states = {TRV: _state("heat"), "sensor.x": _state("10", {"unit_of_measurement": "%"})}
    with _Env(states, [_entry("sensor.x", device_class=None, original="battery")]) as env:
        assert BatteryManager(env.hass).judge(TRV, NOW) == ("low", 10.0, True)


@pytest.mark.asyncio
async def test_empty_at_five_percent():
    with _pct_env(5) as env:
        assert BatteryManager(env.hass).judge(TRV, NOW) == ("empty", 5.0, True)


@pytest.mark.asyncio
async def test_low_holds_until_recovered_threshold():
    with _pct_env(15) as env:
        mgr = BatteryManager(env.hass)
        assert mgr.judge(TRV, NOW)[0] == "low"
        env.states["sensor.bad_trv_battery"] = _state("20", {"unit_of_measurement": "%"})
        assert mgr.judge(TRV, NOW)[0] == "low"
        env.states["sensor.bad_trv_battery"] = _state("25", {"unit_of_measurement": "%"})
        assert mgr.judge(TRV, NOW) == (None, 25.0, True)
        env.states["sensor.bad_trv_battery"] = _state("20", {"unit_of_measurement": "%"})
        assert mgr.judge(TRV, NOW)[0] is None


@pytest.mark.asyncio
async def test_binary_sensor_on_is_low_off_is_fine():
    states = {TRV: _state("heat"), "binary_sensor.bat": _state("on")}
    with _Env(states, [_entry("binary_sensor.bat")]) as env:
        mgr = BatteryManager(env.hass)
        assert mgr.judge(TRV, NOW) == ("low", None, True)
        env.states["binary_sensor.bat"] = _state("off")
        assert mgr.judge(TRV, NOW) == (None, None, True)


@pytest.mark.asyncio
async def test_climate_attributes_count():
    with _Env({TRV: _state("heat", {"battery": 9})}) as env:
        assert BatteryManager(env.hass).judge(TRV, NOW) == ("low", 9.0, True)
    with _Env({TRV: _state("heat", {"battery_level": "50"})}) as env:
        assert BatteryManager(env.hass).judge(TRV, NOW) == (None, 50.0, True)
    with _Env({TRV: _state("heat", {"battery_low": True, "battery": True})}) as env:
        assert BatteryManager(env.hass).judge(TRV, NOW) == ("low", None, True)


@pytest.mark.asyncio
async def test_homematic_voltage_and_low_text_in_the_battery_attribute():
    # Legacy Homematic writes the voltage (BATTERY_STATE) or "Low"/"High" (LOWBAT) into ``battery``
    with _Env({TRV: _state("heat", {"battery": 2.7})}) as env:
        assert BatteryManager(env.hass).judge(TRV, NOW) == (None, None, True)
    with _Env({TRV: _state("heat", {"battery": "Low"})}) as env:
        assert BatteryManager(env.hass).judge(TRV, NOW) == ("low", None, True)
    with _Env({TRV: _state("heat", {"battery": "High"})}) as env:
        assert BatteryManager(env.hass).judge(TRV, NOW) == (None, None, True)


@pytest.mark.asyncio
async def test_attributes_are_ignored_when_the_device_has_battery_entities():
    climate = _state("heat", {"battery": 3, "battery_low": True})
    with _pct_env(80, climate=climate) as env:
        assert BatteryManager(env.hass).judge(TRV, NOW) == (None, 80.0, True)


@pytest.mark.asyncio
async def test_unreadable_battery_keeps_the_last_judgement():
    with _pct_env(10) as env:
        mgr = BatteryManager(env.hass)
        assert mgr.judge(TRV, NOW)[0] == "low"
        env.states["sensor.bad_trv_battery"] = _state("unavailable")
        assert mgr.judge(TRV, NOW) == ("low", None, False)
        # Empty stays empty while the device is briefly unavailable (sim battery-low-trv)
        env.states["sensor.bad_trv_battery"] = _state("4", {"unit_of_measurement": "%"})
        assert mgr.judge(TRV, NOW)[0] == "empty"
        env.states["sensor.bad_trv_battery"] = _state("unavailable")
        assert mgr.judge(TRV, NOW) == ("empty", None, False)


@pytest.mark.asyncio
async def test_nothing_readable_and_nothing_judged_is_no_problem():
    with _pct_env(None) as env:
        assert BatteryManager(env.hass).judge(TRV, NOW) == (None, None, False)


@pytest.mark.asyncio
async def test_battery_device_unavailable_for_an_hour_is_unreachable():
    climate = _state("unavailable", changed=NOW - 3500)
    with _pct_env(None, climate=climate) as env:
        mgr = BatteryManager(env.hass)
        assert mgr.judge(TRV, NOW)[0] is None
        assert mgr.judge(TRV, NOW + 200) == ("unreachable", None, True)


@pytest.mark.asyncio
async def test_unavailable_device_without_battery_is_never_reported():
    with _Env({TRV: _state("unavailable", changed=NOW - 86400)}) as env:
        assert BatteryManager(env.hass).judge(TRV, NOW) == (None, None, True)


@pytest.mark.asyncio
async def test_attribute_battery_device_unavailable_is_unreachable():
    with _Env({TRV: _state("heat", {"battery": 60})}) as env:
        mgr = BatteryManager(env.hass)
        assert mgr.judge(TRV, NOW)[0] is None
        env.states[TRV] = _state("unavailable", changed=NOW - 7200)
        assert mgr.judge(TRV, NOW)[0] == "unreachable"


@pytest.mark.asyncio
async def test_name_falls_back_to_device_then_entity_id():
    with _Env({}, device_name="TRV Bad") as env:
        assert BatteryManager(env.hass)._name(TRV) == "TRV Bad"
    with _Env({}, device_name=None) as env:
        assert BatteryManager(env.hass)._name(TRV) == TRV


@pytest.mark.asyncio
async def test_no_registry_means_no_battery_entities():
    mgr = BatteryManager(MagicMock())
    with patch.object(bm.er, "async_get", side_effect=KeyError):
        assert mgr._battery_entries(TRV) == []
        assert not mgr._registered(TRV)
        mgr.hass.states.get = lambda eid: None
        assert mgr._name(TRV) == TRV


@pytest.mark.asyncio
async def test_issues_are_sorted_worst_first():
    rooms = {"bad": {"devices": [{"entity_id": TRV, "type": "trv"}, {"entity_id": "climate.two", "type": "trv"}]}}
    with _pct_env(12) as env:
        env.states["climate.two"] = _state("heat", {"battery_level": 3})
        result = await BatteryManager(env.hass).async_update(rooms, NAMES, {}, NOW)
    assert [i["state"] for i in result["bad"]] == ["empty", "low"]


# --- notifications -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_no_message_unless_switched_on():
    with _pct_env(10) as env:
        mgr = BatteryManager(env.hass)
        await mgr.async_update(ROOMS, NAMES, {}, NOW)
        await mgr.async_update(ROOMS, NAMES, {**NOTIFY, "mold_notifications_enabled": False}, NOW)
    assert env.sent == []


@pytest.mark.asyncio
async def test_one_message_per_episode_then_on_empty_then_end_and_new_episode():
    with _pct_env(12) as env:
        mgr = BatteryManager(env.hass)
        await mgr.async_update(ROOMS, NAMES, NOTIFY, NOW)
        assert len(env.sent) == 1
        assert env.sent[0]["prefix"] == "roommind_battery_"
        assert env.sent[0]["tag_suffix"] == "bad_trv"
        assert "Battery low: Thermostat Bad in Bad (12%)" in env.sent[0]["args"][4]
        assert mgr.dirty
        # Same episode: nothing for a day
        await mgr.async_update(ROOMS, NAMES, NOTIFY, NOW + 86400)
        assert len(env.sent) == 1
        # Worse: empty, but not within the cooldown
        env.states["sensor.bad_trv_battery"] = _state("4", {"unit_of_measurement": "%"})
        await mgr.async_update(ROOMS, NAMES, NOTIFY, NOW + 86400)
        assert len(env.sent) == 2
        assert env.sent[1]["args"][5] == "RoomMind: battery empty"
        # New batteries end the episode and dismiss the sidebar message
        env.states["sensor.bad_trv_battery"] = _state("100", {"unit_of_measurement": "%"})
        await mgr.async_update(ROOMS, NAMES, NOTIFY, NOW + 90000)
        env.dismiss.assert_called_once()
        await mgr.async_update(ROOMS, NAMES, NOTIFY, NOW + 90030)
        env.dismiss.assert_called_once()
        env.states["sensor.bad_trv_battery"] = _state("10", {"unit_of_measurement": "%"})
        await mgr.async_update(ROOMS, NAMES, NOTIFY, NOW + 99000)
        assert len(env.sent) == 3


@pytest.mark.asyncio
async def test_low_reminder_after_a_week():
    with _pct_env(12) as env:
        mgr = BatteryManager(env.hass)
        await mgr.async_update(ROOMS, NAMES, NOTIFY, NOW)
        await mgr.async_update(ROOMS, NAMES, NOTIFY, NOW + 6 * 86400)
        assert len(env.sent) == 1
        await mgr.async_update(ROOMS, NAMES, NOTIFY, NOW + 7 * 86400)
        assert len(env.sent) == 2


@pytest.mark.asyncio
async def test_unreachable_message_and_restart_keeps_the_episode():
    climate = _state("unavailable", {"friendly_name": "Thermostat Bad"}, changed=NOW - 7200)
    with _pct_env(None, climate=climate) as env:
        mgr = BatteryManager(env.hass)
        await mgr.async_update(ROOMS, NAMES, NOTIFY, NOW)
        assert env.sent[0]["args"][5] == "RoomMind: battery empty?"
        restarted = BatteryManager(env.hass)
        restarted.load_state(mgr.get_state())
        await restarted.async_update(ROOMS, NAMES, NOTIFY, NOW + 3600)
        assert len(env.sent) == 1
        mgr.dirty = False
        assert not mgr.dirty


@pytest.mark.asyncio
async def test_restart_inside_the_hysteresis_band_keeps_the_episode():
    with _pct_env(15) as env:
        mgr = BatteryManager(env.hass)
        await mgr.async_update(ROOMS, NAMES, NOTIFY, NOW)
        restarted = BatteryManager(env.hass)
        restarted.load_state(mgr.get_state())
        env.states["sensor.bad_trv_battery"] = _state("18", {"unit_of_measurement": "%"})
        result = await restarted.async_update(ROOMS, NAMES, NOTIFY, NOW + 3600)
        assert result["bad"][0]["state"] == "low"
        env.states["sensor.bad_trv_battery"] = _state("15", {"unit_of_measurement": "%"})
        await restarted.async_update(ROOMS, NAMES, NOTIFY, NOW + 7200)
    assert len(env.sent) == 1
    env.dismiss.assert_not_called()


@pytest.mark.asyncio
async def test_restart_of_an_attribute_device_still_unavailable_keeps_the_episode():
    with _Env({TRV: _state("heat", {"battery_level": 12})}) as env:
        mgr = BatteryManager(env.hass)
        await mgr.async_update(ROOMS, NAMES, NOTIFY, NOW)
        restarted = BatteryManager(env.hass)
        restarted.load_state(mgr.get_state())
        env.states[TRV] = _state("unavailable", changed=NOW + 600)
        result = await restarted.async_update(ROOMS, NAMES, NOTIFY, NOW + 900)
        assert result["bad"][0]["state"] == "low"
        result = await restarted.async_update(ROOMS, NAMES, NOTIFY, NOW + 600 + 3600)
        assert result["bad"][0]["state"] == "unreachable"
    assert len(env.sent) == 2  # low, then the unreachable step up
    env.dismiss.assert_not_called()


@pytest.mark.asyncio
async def test_restart_with_an_empty_episode_shows_empty_until_the_sensor_reads():
    with _pct_env(4) as env:
        mgr = BatteryManager(env.hass)
        await mgr.async_update(ROOMS, NAMES, NOTIFY, NOW)
        restarted = BatteryManager(env.hass)
        restarted.load_state(mgr.get_state())
        env.states["sensor.bad_trv_battery"] = _state("unknown")
        assert restarted.judge(TRV, NOW + 60) == ("empty", None, False)
        del env.states[TRV]  # climate entity not loaded yet, still in the registry
        assert restarted.judge(TRV, NOW + 60) == ("empty", None, False)


@pytest.mark.asyncio
async def test_a_device_removed_from_ha_ends_the_episode():
    with _Env({TRV: _state("heat", {"battery_level": 4})}) as env:
        mgr = BatteryManager(env.hass)
        await mgr.async_update(ROOMS, NAMES, NOTIFY, NOW)
        restarted = BatteryManager(env.hass)
        restarted.load_state(mgr.get_state())
        del env.states[TRV]
        with patch.object(bm.er, "async_get", return_value=MagicMock(async_get=lambda _eid: None)):
            assert (await restarted.async_update(ROOMS, NAMES, NOTIFY, NOW + 86400)) == {"bad": []}
    assert len(env.sent) == 1
    env.dismiss.assert_called_once()


@pytest.mark.asyncio
async def test_a_disabled_device_ends_the_episode():
    with _pct_env(4) as env:
        mgr = BatteryManager(env.hass)
        await mgr.async_update(ROOMS, NAMES, NOTIFY, NOW)
        del env.states[TRV]
        disabled = SimpleNamespace(device_id="dev1", disabled_by="integration")
        battery = [_entry("sensor.bad_trv_battery", disabled="integration")]
        with (
            patch.object(bm.er, "async_get", return_value=MagicMock(async_get=lambda _eid: disabled)),
            patch.object(bm.er, "async_entries_for_device", return_value=battery),
        ):
            assert (await mgr.async_update(ROOMS, NAMES, NOTIFY, NOW + 86400)) == {"bad": []}
    assert len(env.sent) == 1


@pytest.mark.asyncio
async def test_battery_entity_gone_while_the_device_answers_ends_the_episode():
    with _pct_env(12) as env:
        mgr = BatteryManager(env.hass)
        await mgr.async_update(ROOMS, NAMES, NOTIFY, NOW)
        with patch.object(bm.er, "async_entries_for_device", return_value=[]):
            assert (await mgr.async_update(ROOMS, NAMES, NOTIFY, NOW + 7 * 86400)) == {"bad": []}
    assert len(env.sent) == 1
    env.dismiss.assert_called_once()


@pytest.mark.asyncio
async def test_many_devices_unreachable_at_once_send_no_message():
    eids = [f"climate.trv{i}" for i in range(3)]
    rooms = {"bad": {"devices": [{"entity_id": eid, "type": "trv"} for eid in eids]}}
    states = {eid: _state("heat", {"battery_level": 60}) for eid in eids}
    with _Env(states) as env:
        mgr = BatteryManager(env.hass)
        await mgr.async_update(rooms, NAMES, NOTIFY, NOW)
        for eid in eids:
            env.states[eid] = _state("unavailable", changed=NOW)
        result = await mgr.async_update(rooms, NAMES, NOTIFY, NOW + 3600)
        assert [i["state"] for i in result["bad"]] == ["unreachable"] * 3
        assert env.sent == []
        env.states[eids[0]] = _state("heat", {"battery_level": 60})
        env.states[eids[1]] = _state("heat", {"battery_level": 60})
        await mgr.async_update(rooms, NAMES, NOTIFY, NOW + 3700)
    assert len(env.sent) == 1


@pytest.mark.asyncio
async def test_prune_drops_devices_no_room_has():
    with _pct_env(12) as env:
        mgr = BatteryManager(env.hass)
        await mgr.async_update(ROOMS, NAMES, NOTIFY, NOW)
        mgr.prune({TRV})
        assert mgr.get_state()
        mgr.prune(set())
        assert mgr.get_state() == {}
        assert mgr._low == set()


@pytest.mark.asyncio
async def test_low_survives_a_restart_without_messages_and_stays_in_the_band():
    with _pct_env(15) as env:
        mgr = BatteryManager(env.hass)
        await mgr.async_update(ROOMS, NAMES, {}, NOW)
        assert mgr.dirty
        saved = mgr.get_low_state()
        assert saved == [TRV]
        restarted = BatteryManager(env.hass)
        restarted.load_low_state(saved)
        env.states["sensor.bad_trv_battery"] = _state("20", {"unit_of_measurement": "%"})
        assert (await restarted.async_update(ROOMS, NAMES, {}, NOW + 60))["bad"][0]["state"] == "low"
        env.states["sensor.bad_trv_battery"] = _state("26", {"unit_of_measurement": "%"})
        assert (await restarted.async_update(ROOMS, NAMES, {}, NOW + 120)) == {"bad": []}
        assert restarted.get_low_state() == []
        assert restarted.dirty


@pytest.mark.asyncio
async def test_a_device_never_low_shows_nothing_in_the_band_after_a_restart():
    with _pct_env(20) as env:
        mgr = BatteryManager(env.hass)
        mgr.load_low_state([])
        assert (await mgr.async_update(ROOMS, NAMES, {}, NOW)) == {"bad": []}
        assert not mgr.dirty


@pytest.mark.asyncio
async def test_persisted_low_stays_while_the_device_cannot_answer_after_a_restart():
    with _pct_env(None, climate=_state("unavailable")) as env:
        mgr = BatteryManager(env.hass)
        mgr.load_low_state([TRV, 5])
        result = await mgr.async_update(ROOMS, NAMES, {}, NOW)
        assert result["bad"][0]["state"] == "low"


@pytest.mark.asyncio
async def test_no_second_message_after_a_restart_when_notifications_are_on():
    with _pct_env(15) as env:
        mgr = BatteryManager(env.hass)
        await mgr.async_update(ROOMS, NAMES, NOTIFY, NOW)
        restarted = BatteryManager(env.hass)
        restarted.load_state(mgr.get_state())
        restarted.load_low_state(mgr.get_low_state())
        await restarted.async_update(ROOMS, NAMES, NOTIFY, NOW + 3600)
    assert len(env.sent) == 1


def test_load_low_state_ignores_garbage_and_prune_marks_dirty():
    mgr = BatteryManager(MagicMock())
    mgr.load_low_state(None)
    mgr.load_low_state("x")
    assert mgr.get_low_state() == []
    mgr.load_low_state([TRV])
    mgr.dirty = False
    mgr.prune({TRV})
    assert not mgr.dirty
    mgr.prune(set())
    assert mgr.dirty and mgr.get_low_state() == []
