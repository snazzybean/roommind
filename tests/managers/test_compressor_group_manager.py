"""Tests for CompressorGroupManager."""

import time

from custom_components.roommind.managers.compressor_group_manager import (
    CompressorGroupManager,
    resolve_master_action,
)


def _make_group(gid="g1", members=None, min_run=15, min_off=5, enforce_uniform_mode=False):
    g = {
        "id": gid,
        "name": f"Group {gid}",
        "members": members or ["climate.ac1"],
        "min_run_minutes": min_run,
        "min_off_minutes": min_off,
    }
    if enforce_uniform_mode:
        g["enforce_uniform_mode"] = True
    return g


class TestCompressorGroupManager:
    def test_no_groups_no_constraints(self):
        mgr = CompressorGroupManager()
        mgr.load_groups([])
        assert mgr.check_can_activate("climate.ac1") is True
        assert mgr.check_must_stay_active("climate.ac1") is False

    def test_entity_not_in_group(self):
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group(members=["climate.ac1"])])
        assert mgr.check_can_activate("climate.other") is True
        assert mgr.check_must_stay_active("climate.other") is False

    def test_get_group_for_entity(self):
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group(gid="g1", members=["climate.ac1"])])
        assert mgr.get_group_for_entity("climate.ac1") == "g1"
        assert mgr.get_group_for_entity("climate.other") is None

    def test_min_off_blocks_activation(self):
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group(min_off=5)])
        # Simulate: compressor was running, just turned off
        mgr.update_member("climate.ac1", True)
        mgr.update_member("climate.ac1", False)
        # Now compressor_off_since is set to now
        assert mgr.check_can_activate("climate.ac1") is False

    def test_min_off_expired_allows_activation(self):
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group(min_off=5)])
        mgr.update_member("climate.ac1", True)
        mgr.update_member("climate.ac1", False)
        # Fake time: 6 minutes ago
        mgr._states["g1"].compressor_off_since = time.monotonic() - 360
        assert mgr.check_can_activate("climate.ac1") is True

    def test_min_off_ignored_if_compressor_running(self):
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group(members=["climate.ac1", "climate.ac2"])])
        mgr.update_member("climate.ac1", True)
        # ac2 wants to activate while ac1 is running
        assert mgr.check_can_activate("climate.ac2") is True

    def test_min_run_blocks_last_member_off(self):
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group(min_run=15)])
        mgr.update_member("climate.ac1", True)
        # compressor_on_since is now, min_run is 15 min
        assert mgr.check_must_stay_active("climate.ac1") is True

    def test_min_run_allows_off_if_others_active(self):
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group(members=["climate.ac1", "climate.ac2"], min_run=15)])
        mgr.update_member("climate.ac1", True)
        mgr.update_member("climate.ac2", True)
        # ac1 is not the last member
        assert mgr.check_must_stay_active("climate.ac1") is False

    def test_min_run_expired_allows_off(self):
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group(min_run=15)])
        mgr.update_member("climate.ac1", True)
        # Fake: been running for 20 minutes
        mgr._states["g1"].compressor_on_since = time.monotonic() - 1200
        assert mgr.check_must_stay_active("climate.ac1") is False

    def test_not_active_member_does_not_need_to_stay(self):
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group(members=["climate.ac1", "climate.ac2"], min_run=15)])
        mgr.update_member("climate.ac1", True)
        # ac2 is not active
        assert mgr.check_must_stay_active("climate.ac2") is False

    def test_state_transition_off_to_on(self):
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group()])
        mgr.update_member("climate.ac1", True)
        state = mgr._states["g1"]
        assert state.compressor_on_since is not None
        assert state.compressor_off_since is None
        assert "climate.ac1" in state.active_members

    def test_state_transition_on_to_off(self):
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group()])
        mgr.update_member("climate.ac1", True)
        mgr.update_member("climate.ac1", False)
        state = mgr._states["g1"]
        assert state.compressor_off_since is not None
        assert state.compressor_on_since is None
        assert "climate.ac1" not in state.active_members

    def test_partial_off_does_not_trigger_compressor_off(self):
        """If one member turns off but another stays on, compressor stays on."""
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group(members=["climate.ac1", "climate.ac2"])])
        mgr.update_member("climate.ac1", True)
        mgr.update_member("climate.ac2", True)
        mgr.update_member("climate.ac1", False)
        state = mgr._states["g1"]
        assert state.compressor_on_since is not None  # Still running
        assert state.compressor_off_since is None
        assert mgr.is_compressor_running("g1") is True

    def test_multiple_groups_independent(self):
        mgr = CompressorGroupManager()
        mgr.load_groups(
            [
                _make_group(gid="g1", members=["climate.ac1"], min_off=5),
                _make_group(gid="g2", members=["climate.ac2"], min_off=5),
            ]
        )
        # g1 compressor just turned off
        mgr.update_member("climate.ac1", True)
        mgr.update_member("climate.ac1", False)
        # g2 is unaffected
        assert mgr.check_can_activate("climate.ac2") is True
        assert mgr.check_can_activate("climate.ac1") is False

    def test_load_groups_preserves_state(self):
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group(gid="g1")])
        mgr.update_member("climate.ac1", True)
        on_since = mgr._states["g1"].compressor_on_since
        # Reload same group
        mgr.load_groups([_make_group(gid="g1")])
        assert mgr._states["g1"].compressor_on_since == on_since

    def test_load_groups_removes_deleted(self):
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group(gid="g1")])
        mgr.update_member("climate.ac1", True)
        assert "g1" in mgr._states
        # Remove g1
        mgr.load_groups([])
        assert "g1" not in mgr._states

    def test_after_restart_no_constraints(self):
        """Fresh state (no timestamps) means no constraints."""
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group()])
        # No update_member calls -> fresh state
        assert mgr.check_can_activate("climate.ac1") is True
        assert mgr.check_must_stay_active("climate.ac1") is False

    def test_is_compressor_running(self):
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group(gid="g1")])
        assert mgr.is_compressor_running("g1") is False
        mgr.update_member("climate.ac1", True)
        assert mgr.is_compressor_running("g1") is True
        mgr.update_member("climate.ac1", False)
        assert mgr.is_compressor_running("g1") is False

    def test_update_member_unknown_entity_is_noop(self):
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group()])
        mgr.update_member("climate.unknown", True)  # Should not crash

    def test_settings_change_updates_min_run(self):
        """Changed min_run takes effect immediately."""
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group(min_run=15)])
        mgr.update_member("climate.ac1", True)
        # Running for 10 min (< 15 min original)
        mgr._states["g1"].compressor_on_since = time.monotonic() - 600
        assert mgr.check_must_stay_active("climate.ac1") is True
        # Change min_run to 5 min
        mgr.load_groups([_make_group(min_run=5)])
        # Now 10 min > 5 min -> can turn off
        assert mgr.check_must_stay_active("climate.ac1") is False


class TestRecentlyStarted:
    def test_true_right_after_start_false_later(self):
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group(members=["climate.ac1"])])
        mgr.update_member("climate.ac1", True)
        assert mgr.recently_started("climate.ac1", 120) is True
        assert mgr.recently_started("climate.ac1", 0) is False

    def test_repeated_update_does_not_restart_the_window(self):
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group(members=["climate.ac1"])])
        mgr.update_member("climate.ac1", True)
        started = mgr.get_state("g1").member_started_at["climate.ac1"]
        mgr.update_member("climate.ac1", True)
        assert mgr.get_state("g1").member_started_at["climate.ac1"] == started

    def test_cleared_on_stop_and_for_unknown_entities(self):
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group(members=["climate.ac1"])])
        mgr.update_member("climate.ac1", True)
        mgr.update_member("climate.ac1", False)
        assert mgr.recently_started("climate.ac1", 120) is False
        assert mgr.recently_started("climate.other", 120) is False

    def test_reload_drops_start_time_of_removed_member(self):
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group(members=["climate.ac1", "climate.ac2"])])
        mgr.update_member("climate.ac2", True)
        mgr.load_groups([_make_group(members=["climate.ac1"])])
        assert "climate.ac2" not in mgr.get_state("g1").member_started_at


class TestTimeLeft:
    def test_min_run_left_counts_down_while_running(self):
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group(min_run=15)])
        mgr.update_member("climate.ac1", True)
        mgr._states["g1"].compressor_on_since = time.monotonic() - 600
        assert 299 < mgr.min_run_left("climate.ac1") <= 300
        assert mgr.min_off_left("climate.ac1") == 0.0

    def test_min_off_left_counts_down_after_stop(self):
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group(min_off=5)])
        mgr.update_member("climate.ac1", True)
        mgr.update_member("climate.ac1", False)
        mgr._states["g1"].compressor_off_since = time.monotonic() - 120
        assert 179 < mgr.min_off_left("climate.ac1") <= 180
        assert mgr.min_run_left("climate.ac1") == 0.0

    def test_nothing_left_when_expired_unknown_or_ungrouped(self):
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group(min_run=15)])
        assert mgr.min_run_left("climate.ac1") == 0.0  # no known start (restart)
        assert mgr.min_off_left("climate.ac1") == 0.0
        mgr.update_member("climate.ac1", True)
        mgr._states["g1"].compressor_on_since = time.monotonic() - 1200
        assert mgr.min_run_left("climate.ac1") == 0.0
        assert mgr.min_run_left("climate.other") == 0.0
        assert mgr.min_off_left("climate.other") == 0.0


class TestResolveMasterAction:
    def test_all_idle(self):
        assert resolve_master_action(["idle", "idle"], "heating_priority", None, 22) == "idle"

    def test_empty_modes(self):
        assert resolve_master_action([], "heating_priority", None, 22) == "idle"

    def test_only_heating(self):
        assert resolve_master_action(["heating", "heating"], "heating_priority", None, 22) == "heat"

    def test_only_cooling(self):
        assert resolve_master_action(["cooling", "idle"], "heating_priority", None, 22) == "cool"

    def test_mixed_idle_heating(self):
        assert resolve_master_action(["idle", "heating", "idle"], "heating_priority", None, 22) == "heat"

    def test_conflict_heating_priority(self):
        assert resolve_master_action(["heating", "cooling"], "heating_priority", None, 22) == "heat"

    def test_conflict_cooling_priority(self):
        assert resolve_master_action(["heating", "cooling"], "cooling_priority", None, 22) == "cool"

    def test_conflict_majority_heating_wins(self):
        assert resolve_master_action(["heating", "heating", "cooling"], "majority", None, 22) == "heat"

    def test_conflict_majority_cooling_wins(self):
        assert resolve_master_action(["heating", "cooling", "cooling"], "majority", None, 22) == "cool"

    def test_conflict_majority_tie(self):
        assert resolve_master_action(["heating", "cooling"], "majority", None, 22) == "heat"

    def test_conflict_outdoor_cold(self):
        assert resolve_master_action(["heating", "cooling"], "outdoor_temp", 10.0, 22) == "heat"

    def test_conflict_outdoor_warm(self):
        assert resolve_master_action(["heating", "cooling"], "outdoor_temp", 25.0, 22) == "cool"

    def test_conflict_outdoor_at_threshold(self):
        assert resolve_master_action(["heating", "cooling"], "outdoor_temp", 22.0, 22) == "heat"

    def test_conflict_outdoor_none(self):
        assert resolve_master_action(["heating", "cooling"], "outdoor_temp", None, 22) == "heat"


class TestMasterDeviceState:
    def test_load_groups_without_master_fields(self):
        mgr = CompressorGroupManager()
        mgr.load_groups([{"id": "g1", "name": "G1", "members": ["climate.a"]}])
        cfg = mgr.get_groups()["g1"]
        assert cfg.master_entity == ""
        assert cfg.conflict_resolution == "heating_priority"
        assert cfg.action_script == ""

    def test_load_groups_with_master_fields(self):
        mgr = CompressorGroupManager()
        mgr.load_groups(
            [
                {
                    "id": "g1",
                    "name": "G1",
                    "members": ["climate.a"],
                    "master_entity": "climate.boiler",
                    "conflict_resolution": "majority",
                    "action_script": "script.boiler_control",
                }
            ]
        )
        cfg = mgr.get_groups()["g1"]
        assert cfg.master_entity == "climate.boiler"
        assert cfg.conflict_resolution == "majority"
        assert cfg.action_script == "script.boiler_control"

    def test_state_preserves_master_action_on_reload(self):
        mgr = CompressorGroupManager()
        mgr.load_groups([{"id": "g1", "name": "G1", "members": ["climate.a"]}])
        mgr.set_master_action("g1", "heat")
        assert mgr.get_state("g1").master_action == "heat"
        # Reload same group
        mgr.load_groups([{"id": "g1", "name": "G1", "members": ["climate.a"]}])
        assert mgr.get_state("g1").master_action == "heat"

    def test_set_master_action_idle_to_heat(self):
        mgr = CompressorGroupManager()
        mgr.load_groups([{"id": "g1", "name": "G1", "members": ["climate.a"]}])
        mgr.set_master_action("g1", "idle")
        assert mgr.get_state("g1").master_on_since is None
        mgr.set_master_action("g1", "heat")
        assert mgr.get_state("g1").master_on_since is not None

    def test_set_master_action_heat_to_idle(self):
        mgr = CompressorGroupManager()
        mgr.load_groups([{"id": "g1", "name": "G1", "members": ["climate.a"]}])
        mgr.set_master_action("g1", "heat")
        assert mgr.get_state("g1").master_on_since is not None
        mgr.set_master_action("g1", "idle")
        assert mgr.get_state("g1").master_on_since is None

    def test_set_master_action_unknown_group(self):
        mgr = CompressorGroupManager()
        mgr.set_master_action("nonexistent", "heat")  # Should not raise

    def test_get_groups_returns_all(self):
        mgr = CompressorGroupManager()
        mgr.load_groups(
            [
                {"id": "g1", "name": "G1", "members": ["climate.a"]},
                {"id": "g2", "name": "G2", "members": ["climate.b"]},
            ]
        )
        groups = mgr.get_groups()
        assert "g1" in groups
        assert "g2" in groups

    def test_get_state_returns_none_for_unknown(self):
        mgr = CompressorGroupManager()
        assert mgr.get_state("nonexistent") is None

    def test_check_master_can_switch_min_run_blocks_idle(self):
        """Master cannot switch to idle during min-run period."""
        mgr = CompressorGroupManager()
        mgr.load_groups([{"id": "g1", "name": "G1", "members": ["climate.a"], "min_run_minutes": 15}])
        mgr.set_master_action("g1", "heat")
        # Just started → cannot switch to idle
        assert mgr.check_master_can_switch("g1", "idle") is False
        # Same action is always allowed
        assert mgr.check_master_can_switch("g1", "heat") is True

    def test_check_master_can_switch_min_off_blocks_restart(self):
        """Master cannot restart during min-off period."""
        mgr = CompressorGroupManager()
        mgr.load_groups([{"id": "g1", "name": "G1", "members": ["climate.a"], "min_off_minutes": 5}])
        mgr.set_master_action("g1", "heat")
        mgr.set_master_action("g1", "idle")
        # Just turned off → cannot restart
        assert mgr.check_master_can_switch("g1", "heat") is False
        # Staying idle is allowed
        assert mgr.check_master_can_switch("g1", "idle") is True

    def test_check_master_can_switch_unknown_group(self):
        """Unknown group always returns True."""
        mgr = CompressorGroupManager()
        assert mgr.check_master_can_switch("nonexistent", "heat") is True

    def test_set_master_action_tracks_off_since(self):
        """Switching to idle should set master_off_since."""
        mgr = CompressorGroupManager()
        mgr.load_groups([{"id": "g1", "name": "G1", "members": ["climate.a"]}])
        mgr.set_master_action("g1", "heat")
        assert mgr.get_state("g1").master_off_since is None
        mgr.set_master_action("g1", "idle")
        assert mgr.get_state("g1").master_off_since is not None
        assert mgr.get_state("g1").master_on_since is None


class TestEnforceUniformMode:
    def test_load_groups_reads_enforce_uniform_mode(self):
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group(enforce_uniform_mode=True)])
        cfg = mgr.get_groups()["g1"]
        assert cfg.enforce_uniform_mode is True

    def test_load_groups_default_enforce_false(self):
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group()])
        cfg = mgr.get_groups()["g1"]
        assert cfg.enforce_uniform_mode is False

    def test_get_enforced_action_disabled(self):
        """enforce_uniform_mode=False → returns None."""
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group()])
        mgr.set_master_action("g1", "heat")
        assert mgr.get_enforced_action("climate.ac1") is None

    def test_get_enforced_action_enabled(self):
        """enforce_uniform_mode=True → returns stored action."""
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group(enforce_uniform_mode=True)])
        mgr.set_master_action("g1", "heat")
        assert mgr.get_enforced_action("climate.ac1") == "heat"

    def test_get_enforced_action_first_cycle(self):
        """enforce_uniform_mode=True, no action set yet → returns None."""
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group(enforce_uniform_mode=True)])
        assert mgr.get_enforced_action("climate.ac1") is None

    def test_get_enforced_action_entity_not_in_group(self):
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group(enforce_uniform_mode=True)])
        assert mgr.get_enforced_action("climate.unknown") is None

    def test_get_enforced_action_updates_with_master_action(self):
        """Action follows set_master_action transitions."""
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group(enforce_uniform_mode=True)])
        mgr.set_master_action("g1", "heat")
        assert mgr.get_enforced_action("climate.ac1") == "heat"
        mgr.set_master_action("g1", "cool")
        assert mgr.get_enforced_action("climate.ac1") == "cool"
        mgr.set_master_action("g1", "idle")
        assert mgr.get_enforced_action("climate.ac1") == "idle"

    def test_conflicting_modes_follow_the_group(self):
        """A member must not hold the mode opposite to the group's (#533)."""
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group(enforce_uniform_mode=True)])
        assert mgr.conflicting_modes("climate.ac1") == frozenset()
        mgr.set_master_action("g1", "cool")
        assert mgr.conflicting_modes("climate.ac1") == frozenset({"heat"})
        mgr.set_master_action("g1", "heat")
        assert mgr.conflicting_modes("climate.ac1") == frozenset({"cool", "dry", "fan_only"})
        mgr.set_master_action("g1", "idle")
        # Units resting in heat may start again: the idle group keeps the way it last ran
        assert mgr.conflicting_modes("climate.ac1") == frozenset({"cool", "dry", "fan_only"})
        mgr.set_desired_action("g1", "cool")
        mgr.set_desired_action("g1", "idle")
        assert mgr.conflicting_modes("climate.ac1") == frozenset({"heat"})

    def test_conflicting_modes_only_with_uniform_mode(self):
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group()])
        mgr.set_master_action("g1", "cool")
        assert mgr.conflicting_modes("climate.ac1") == frozenset()
        assert mgr.conflicting_modes("climate.unknown") == frozenset()

    def test_conflicting_modes_follow_the_wanted_action_before_the_master_does(self):
        """A master refusing or delaying the switch must not keep units in the old mode (#533)."""
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group(enforce_uniform_mode=True)])
        mgr.set_master_action("g1", "idle")
        mgr.set_desired_action("g1", "cool")
        assert mgr.conflicting_modes("climate.ac1") == frozenset({"heat"})
        mgr.set_master_action("g1", "heat")
        assert mgr.conflicting_modes("climate.ac1") == frozenset({"heat"})
        mgr.set_desired_action("g1", "idle")
        assert mgr.conflicting_modes("climate.ac1") == frozenset({"cool", "dry", "fan_only"})
        mgr.set_desired_action("unknown", "cool")
        assert mgr.get_state("unknown") is None

    def test_switch_wait_lasts_five_minutes(self, monkeypatch):
        import custom_components.roommind.managers.compressor_group_manager as mod

        now = [1000.0]
        monkeypatch.setattr(mod, "monotonic", lambda: now[0])
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group(enforce_uniform_mode=True)])
        assert mgr.switch_wait_over("g1", "cool") is False
        now[0] += 299
        assert mgr.switch_wait_over("g1", "cool") is False
        assert mgr.switch_wait_over("g1", "heat") is False  # another switch waits afresh
        now[0] += 300
        assert mgr.switch_wait_over("g1", "heat") is True
        mgr.clear_switch_wait("g1")
        assert mgr.switch_wait_over("g1", "heat") is False
        assert mgr.switch_wait_over("unknown", "heat") is True
        mgr.clear_switch_wait("unknown")

    def test_a_done_switch_clears_the_wait(self):
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group(enforce_uniform_mode=True)])
        mgr.switch_wait_over("g1", "cool")
        mgr.set_master_action("g1", "cool")
        assert mgr.get_state("g1").switch_wait_since is None

    def test_a_room_that_wants_to_run_is_judged_without_the_last_mode(self):
        mgr = CompressorGroupManager()
        mgr.load_groups([_make_group(enforce_uniform_mode=True)])
        mgr.set_master_action("g1", "heat")
        mgr.set_master_action("g1", "idle")
        assert mgr.conflicting_modes("climate.ac1") == frozenset({"cool", "dry", "fan_only"})
        assert mgr.conflicting_modes("climate.ac1", resting=False) == frozenset()


class TestMasterRoomsNeeded:
    def test_heat_needs_the_set_number_of_rooms(self):
        modes = ["heating", "heating", "idle"]
        assert resolve_master_action(modes, "heating_priority", None, 22, min_rooms=2) == "heat"
        assert resolve_master_action(modes, "heating_priority", None, 22, min_rooms=3) == "idle"

    def test_a_side_below_the_threshold_does_not_count_in_a_conflict(self):
        modes = ["heating", "cooling", "cooling"]
        assert resolve_master_action(modes, "heating_priority", None, 22, min_rooms=2) == "cool"


def _delay_group(start=0, run_on=0):
    return {**_make_group(), "start_delay_seconds": start, "run_on_seconds": run_on}


class TestMasterStartDelayAndRunOn:
    def _mgr(self, start=60, run_on=300, applied="idle"):
        mgr = CompressorGroupManager()
        mgr.load_groups([_delay_group(start, run_on)])
        mgr._states["g1"].master_action = applied
        return mgr

    def test_start_waits_the_delay(self):
        mgr = self._mgr()
        action, wait = mgr.delayed_action("g1", "heat")
        assert action == "idle"
        assert 59 < wait <= 60
        assert mgr.delay_pending("g1")[0] == "heat"
        mgr._states["g1"].delay_wanted_since = time.monotonic() - 61
        assert mgr.delayed_action("g1", "heat") == ("heat", 0.0)

    def test_demand_that_drops_within_the_delay_switches_nothing(self):
        mgr = self._mgr()
        mgr.delayed_action("g1", "heat")
        assert mgr.delayed_action("g1", "idle") == ("idle", 0.0)
        assert mgr.delay_pending("g1") is None
        # A new wish starts the delay over
        mgr._states["g1"].delay_wanted_since = time.monotonic() - 1000
        action, wait = mgr.delayed_action("g1", "heat")
        assert action == "idle" and wait > 59

    def test_run_on_keeps_it_running(self):
        mgr = self._mgr(applied="heat")
        action, wait = mgr.delayed_action("g1", "idle")
        assert action == "heat"
        assert 299 < wait <= 300
        # Demand returns within the run-on: keeps running, no new start delay
        assert mgr.delayed_action("g1", "heat") == ("heat", 0.0)
        mgr.delayed_action("g1", "idle")
        mgr._states["g1"].delay_wanted_since = time.monotonic() - 301
        assert mgr.delayed_action("g1", "idle") == ("idle", 0.0)

    def test_no_delay_and_startup_switch_at_once(self):
        assert self._mgr(start=0, run_on=0).delayed_action("g1", "heat") == ("heat", 0.0)
        assert self._mgr(applied=None).delayed_action("g1", "heat") == ("heat", 0.0)

    def test_unknown_group(self):
        mgr = CompressorGroupManager()
        assert mgr.delayed_action("nope", "heat") == ("heat", 0.0)
        assert mgr.delay_pending("nope") is None

    def test_config_reads_the_new_options(self):
        mgr = CompressorGroupManager()
        mgr.load_groups(
            [
                {
                    **_make_group(),
                    "master_entity": "climate.boiler",
                    "min_rooms": 2,
                    "on_temperature": 60,
                    "off_temperature": 10,
                    "off_mode": "temperature",
                }
            ]
        )
        cfg = mgr.get_groups()["g1"]
        assert (cfg.min_rooms, cfg.on_temperature, cfg.off_temperature, cfg.off_mode) == (2, 60, 10, "temperature")
        assert cfg.master_domain == "climate"


class TestMasterSupplyWithheld:
    def _mgr(self, **options):
        mgr = CompressorGroupManager()
        mgr.load_groups([{**_make_group(), "master_entity": "switch.boiler", **options}])
        return mgr

    def test_only_groups_with_rooms_needed_or_a_start_delay_withhold(self):
        member = _make_group()["members"][0]
        assert self._mgr().supply_withheld([member], "heat") is False
        mgr = self._mgr(min_rooms=2)
        mgr.set_master_action("g1", "idle")
        # Not judged this cycle yet (startup, climate control off, master unreadable)
        assert mgr.supply_withheld([member], "heat") is False
        mgr.set_desired_action("g1", "idle")
        assert mgr.supply_withheld([member], "heat") is True
        assert mgr.supply_withheld(["climate.other"], "heat") is False
        mgr.set_master_action("g1", "heat")
        assert mgr.supply_withheld([member], "heat") is False

    def test_a_group_without_master_or_script_withholds_nothing(self):
        mgr = CompressorGroupManager()
        mgr.load_groups([{**_make_group(), "start_delay_seconds": 60}])
        assert mgr.supply_withheld(_make_group()["members"], "heat") is False

    def test_an_unreadable_master_starts_its_delay_over(self):
        mgr = self._mgr(start_delay_seconds=60)
        mgr.set_master_action("g1", "idle")
        mgr.delayed_action("g1", "heat")
        mgr._states["g1"].delay_wanted_since = time.monotonic() - 1000
        mgr.note_master_readable("g1", False)
        action, wait = mgr.delayed_action("g1", "heat")
        assert action == "idle" and wait > 59

    def test_a_unit_outside_the_waiting_group_still_delivers(self):
        mgr = self._mgr(min_rooms=2)
        mgr.set_master_action("g1", "idle")
        mgr.set_desired_action("g1", "idle")
        member = _make_group()["members"][0]
        assert mgr.supply_withheld([member, "climate.not_in_a_group"], "heat") is False
        assert mgr.supply_withheld([], "heat") is False


def _overheat_group(hold=300, run_on=600, enabled=True):
    return {
        **_make_group(members=["climate.trv_a", "climate.trv_b"]),
        "master_entity": "climate.boiler",
        "run_on_seconds": run_on,
        "overheat_protection": enabled,
        "overheat_hold_seconds": hold,
    }


class TestOverheatProtection:
    def _mgr(self, monkeypatch, **kw):
        import custom_components.roommind.managers.compressor_group_manager as mod

        now = [1000.0]
        monkeypatch.setattr(mod, "monotonic", lambda: now[0])
        monkeypatch.setattr(mod, "time", lambda: 50_000.0 + now[0])
        mgr = CompressorGroupManager()
        mgr.load_groups([_overheat_group(**kw)])
        mgr.set_master_action("g1", "heat")
        return mgr, now

    def test_group_lookup(self, monkeypatch):
        mgr, _ = self._mgr(monkeypatch)
        assert mgr.overheat_group(["climate.other", "climate.trv_a"]) == "g1"
        assert mgr.overheat_group(["climate.other"]) is None
        mgr.load_groups([_overheat_group(enabled=False)])
        assert mgr.overheat_group(["climate.trv_a"]) is None

    def test_last_room_is_held_after_the_master_stops(self, monkeypatch):
        mgr, now = self._mgr(monkeypatch, hold=300)
        # The room stops while the boiler heats: left as it is until the master decides
        assert mgr.room_overheat_hold("g1", "wz", was_heating=True, heating=False) == ("wait", None)
        # Nobody else wants heat: one of the last rooms, open until the master stops
        mgr.note_overheat_wish("g1", "idle")
        assert mgr.end_overheat_cycle("g1") is True
        assert mgr.room_overheat_hold("g1", "wz", was_heating=False, heating=False) == ("open", None)
        mgr.set_master_action("g1", "idle")
        assert mgr.end_overheat_cycle("g1") is True
        until = 50_000.0 + 1000.0 + 300
        assert mgr.room_overheat_hold("g1", "wz", was_heating=False, heating=False) == ("open", until)
        assert mgr.overheat_hold_left("g1") == 300
        assert mgr.end_overheat_cycle("g1") is False
        now[0] += 299
        assert mgr.room_overheat_hold("g1", "wz", was_heating=False, heating=False) == ("open", until)
        now[0] += 2
        assert mgr.room_overheat_hold("g1", "wz", was_heating=False, heating=False) is None
        assert mgr.overheat_hold_left("g1") == 0.0

    def test_all_at_once_are_held_when_the_master_stops_the_same_cycle(self, monkeypatch):
        mgr, _ = self._mgr(monkeypatch, hold=300)
        mgr.get_state("g1").master_on_since = 0.0  # past the min run
        assert mgr.room_overheat_hold("g1", "wz", was_heating=True, heating=False) == ("wait", None)
        assert mgr.room_overheat_hold("g1", "bad", was_heating=True, heating=False) == ("wait", None)
        mgr.note_overheat_wish("g1", "idle")
        mgr.set_master_action("g1", "idle")
        assert set(mgr.get_state("g1").overheat_hold) == {"wz", "bad"}
        assert mgr.end_overheat_cycle("g1") is True

    def test_room_that_is_not_last_is_left_alone_and_closes(self, monkeypatch):
        mgr, _ = self._mgr(monkeypatch)
        assert mgr.room_overheat_hold("g1", "wz", was_heating=True, heating=False) == ("wait", None)
        mgr.note_overheat_wish("g1", "heat")  # others keep the boiler heating
        assert mgr.end_overheat_cycle("g1") is True
        assert mgr.room_overheat_hold("g1", "wz", was_heating=False, heating=False) is None
        mgr.set_master_action("g1", "idle")
        assert mgr.room_overheat_hold("g1", "wz", was_heating=False, heating=False) is None

    def test_undecided_rooms_close_when_the_master_had_no_turn(self, monkeypatch):
        mgr, _ = self._mgr(monkeypatch)
        mgr.room_overheat_hold("g1", "wz", was_heating=True, heating=False)
        assert mgr.end_overheat_cycle("g1") is True
        assert mgr.room_overheat_hold("g1", "wz", was_heating=False, heating=False) is None

    def test_waiting_is_capped_at_the_min_run_left_plus_the_hold(self, monkeypatch):
        mgr, now = self._mgr(monkeypatch, hold=300)  # min run 15 min, the boiler started at 1000
        now[0] += 60
        mgr.room_overheat_hold("g1", "wz", was_heating=True, heating=False)
        mgr.note_overheat_wish("g1", "idle")
        assert mgr.overheat_hold_left("g1") == 14 * 60 + 300
        now[0] += 14 * 60 + 299
        assert mgr.room_overheat_hold("g1", "wz", was_heating=False, heating=False) == ("open", None)
        # The boiler never stopped (no off mode, a failed call): the valves close
        now[0] += 2
        assert mgr.room_overheat_hold("g1", "wz", was_heating=False, heating=False) is None
        assert mgr.get_state("g1").overheat_pending == {}

    def test_heating_again_ends_the_hold(self, monkeypatch):
        mgr, _ = self._mgr(monkeypatch)
        mgr.room_overheat_hold("g1", "wz", was_heating=True, heating=False)
        mgr.note_overheat_wish("g1", "idle")
        mgr.set_master_action("g1", "idle")
        assert mgr.room_overheat_hold("g1", "wz", was_heating=True, heating=True) is None
        assert mgr.room_overheat_hold("g1", "wz", was_heating=True, heating=False) is None

    def test_master_heating_again_ends_the_hold(self, monkeypatch):
        mgr, _ = self._mgr(monkeypatch)
        mgr.room_overheat_hold("g1", "wz", was_heating=True, heating=False)
        mgr.note_overheat_wish("g1", "idle")
        mgr.set_master_action("g1", "idle")
        mgr.end_overheat_cycle("g1")
        mgr.set_master_action("g1", "heat")  # for another room
        assert mgr.get_state("g1").overheat_hold == {}
        assert mgr.end_overheat_cycle("g1") is True
        assert mgr.room_overheat_hold("g1", "wz", was_heating=False, heating=False) is None

    def test_nothing_without_a_heating_master(self, monkeypatch):
        mgr, _ = self._mgr(monkeypatch)
        mgr.set_master_action("g1", "idle")
        assert mgr.room_overheat_hold("g1", "wz", was_heating=True, heating=False) is None
        assert mgr.room_overheat_hold("nope", "wz", was_heating=True, heating=False) is None

    def test_unreadable_master_and_climate_off_drop_it(self, monkeypatch):
        mgr, _ = self._mgr(monkeypatch)
        mgr.room_overheat_hold("g1", "wz", was_heating=True, heating=False)
        mgr.note_overheat_wish("g1", "idle")
        mgr.note_master_readable("g1", False)
        assert mgr.get_state("g1").overheat_pending == {}
        mgr.room_overheat_hold("g1", "wz", was_heating=True, heating=False)
        mgr.set_master_action("g1", "idle")
        mgr.clear_overheat("g1")
        assert mgr.overheat_hold_left("g1") == 0.0
        assert mgr.end_overheat_cycle("g1") is False
        mgr.clear_overheat("nope")
        mgr.note_overheat_wish("nope", "idle")
        assert mgr.end_overheat_cycle("nope") is False
        assert mgr.overheat_hold_left("nope") == 0.0

    def test_switching_the_option_off_forgets_holds(self, monkeypatch):
        mgr, _ = self._mgr(monkeypatch)
        mgr.room_overheat_hold("g1", "wz", was_heating=True, heating=False)
        mgr.note_overheat_wish("g1", "idle")
        mgr.load_groups([_overheat_group(enabled=False)])
        assert mgr.get_state("g1").overheat_pending == {}
        assert mgr.room_overheat_hold("g1", "wz", was_heating=True, heating=False) is None

    def test_protection_replaces_the_run_on(self, monkeypatch):
        mgr, _ = self._mgr(monkeypatch, run_on=600)
        assert mgr.delayed_action("g1", "idle") == ("idle", 0.0)
        assert mgr.delay_pending("g1") is None
        mgr.load_groups([_overheat_group(run_on=600, enabled=False)])
        action, wait = mgr.delayed_action("g1", "idle")
        assert action == "heat" and wait > 0
