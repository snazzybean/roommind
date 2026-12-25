"""Coil dry integration tests through the coordinator."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from .conftest import _create_coordinator, _make_store_mock, make_mock_states_get

AC_EID = "climate.living_ac"

AC_ROOM = {
    "area_id": "living_room",
    "thermostats": [],
    "acs": [AC_EID],
    "devices": [
        {
            "entity_id": AC_EID,
            "type": "ac",
            "role": "auto",
            "heating_system_type": "",
            "idle_action": "off",
            "idle_fan_mode": "low",
            "setpoint_mode": "proportional",
            "coil_dry": "inherit",
            "coil_dry_minutes": 0,
            "coil_dry_mode": "",
            "coil_dry_fan_mode": "",
        }
    ],
    "temperature_sensor": "sensor.living_room_temp",
    "climate_mode": "auto",
    "schedules": [],
    "comfort_heat": 21.0,
    "comfort_cool": 24.0,
    "eco_heat": 17.0,
    "eco_cool": 27.0,
    "climate_control_enabled": True,
}

COIL_DRY_SETTINGS = {
    "coil_dry_enabled": True,
    "coil_dry_min_cooling_minutes": 1,
    "coil_dry_minutes": 20,
    "outdoor_temp_sensor": "sensor.outdoor_temp",
    "outdoor_cooling_min": 10,
}

# With no schedule entity the resolver falls back to the comfort targets
# (heat=21.0, cool=24.0), so this temperature forces cooling.
COOLING_TEMP = 30.0
# Long enough to clear both the MPC min-run block (2 x 5 min) and
# coil_dry_min_cooling_minutes=1, so cycle 2 really lands in idle.
COOLING_RUN_SECONDS = 900.0
IDLE_TEMP = 22.5  # dead band between comfort_heat=21.0 and comfort_cool=24.0


def _ac_entity_state(state="cool", current_temperature=26.0, extra_attrs=None):
    """Build the ``extra=`` payload for the AC entity.

    ``make_mock_states_get`` expects ``(state_str, attrs_dict)`` tuples.
    """
    attrs = {
        "hvac_modes": ["off", "cool", "heat", "fan_only", "dry"],
        "fan_modes": ["auto", "low", "high"],
        "fan_mode": "auto",
        "min_temp": 16.0,
        "max_temp": 30.0,
        "temperature": 22.0,
        "current_temperature": current_temperature,
    }
    if extra_attrs:
        attrs.update(extra_attrs)
    return (state, attrs)


def _setup(hass, rooms, settings):
    store = _make_store_mock(rooms=rooms, settings=settings)
    hass.data = {"roommind": {"store": store}}
    hass.services.async_call = AsyncMock()
    return store


async def _run_cycle(coordinator, temp, schedule_state="on", window_sensors=None, **kwargs):
    """One coordinator cycle at the given room temperature."""
    coordinator.hass.states.get = make_mock_states_get(
        temp=None if temp is None else str(temp),
        outdoor_temp="28.0",
        schedule_state=schedule_state,
        window_sensors=window_sensors,
        extra={AC_EID: _ac_entity_state(**kwargs)},
    )
    data = await coordinator._async_update_data()
    return data["rooms"]["living_room"]


def _coil_dry_writes(store, since=0):
    """Return the coil_dry_state payloads written after call index *since*."""
    return [
        call.args[0]["coil_dry_state"]
        for call in store.async_save_settings.call_args_list[since:]
        if call.args and "coil_dry_state" in call.args[0]
    ]


def _age_compressor_min_run(coordinator, group_id):
    """Let the group's min-run timer expire.

    CompressorGroupManager reads ``time.monotonic()``, which the frozen wall
    clock does not move, so the run time has to be aged explicitly.
    """
    state = coordinator._compressor_manager.get_state(group_id)
    state.compressor_on_since -= COOLING_RUN_SECONDS


@pytest.fixture
def frozen_time(monkeypatch):
    """Freeze the wall clock and hand back a mutable cursor.

    ``mod.time`` is the stdlib module, so this replaces ``time.time`` process
    wide for the duration of the test — which is what these tests want: the
    manager and the coordinator's min-run tracking must see the same clock.
    ``time.monotonic`` is untouched, see :func:`_age_compressor_min_run`.
    """
    import custom_components.roommind.managers.ac_coil_dry_manager as mod

    now = [1000.0]
    monkeypatch.setattr(mod.time, "time", lambda: now[0])
    return now


@pytest.mark.asyncio
async def test_coil_dry_starts_when_cooling_ends(hass, mock_config_entry, frozen_time):
    """Cooling long enough, then target reached -> coil dry active."""
    _setup(hass, {"living_room": dict(AC_ROOM)}, dict(COIL_DRY_SETTINGS))
    coordinator = _create_coordinator(hass, mock_config_entry)

    await _run_cycle(coordinator, COOLING_TEMP)  # cooling
    frozen_time[0] += COOLING_RUN_SECONDS
    rs = await _run_cycle(coordinator, IDLE_TEMP)  # target reached -> idle

    assert rs["coil_dry_active"] is True
    assert rs["coil_dry_phase"] == "blow"
    assert rs["coil_dry_entities"] == [AC_EID]
    assert rs["coil_dry_until"] == frozen_time[0] + 20 * 60
    assert rs["mode"] == "idle"  # mode stays idle, no fourth mode


@pytest.mark.asyncio
async def test_coil_dry_runs_during_window_pause(hass, mock_config_entry, frozen_time):
    """Window open pauses cooling — exactly when drying matters most."""
    room = {**AC_ROOM, "window_sensors": ["binary_sensor.living_window"]}
    _setup(hass, {"living_room": room}, dict(COIL_DRY_SETTINGS))
    coordinator = _create_coordinator(hass, mock_config_entry)

    await _run_cycle(coordinator, COOLING_TEMP, window_sensors={"binary_sensor.living_window": "off"})

    frozen_time[0] += COOLING_RUN_SECONDS
    coordinator.hass.states.get = make_mock_states_get(
        temp=str(COOLING_TEMP),
        outdoor_temp="28.0",
        window_sensors={"binary_sensor.living_window": "on"},
        extra={AC_EID: _ac_entity_state()},
    )
    data = await coordinator._async_update_data()

    rs = data["rooms"]["living_room"]
    assert rs["window_open"] is True
    assert rs["coil_dry_active"] is True


@pytest.mark.asyncio
async def test_no_coil_dry_after_the_unit_was_switched_off_by_hand(hass, mock_config_entry, frozen_time):
    """A room held off since its AC was switched off on the device does not blow the unit dry (#637)."""
    store = _setup(hass, {"living_room": dict(AC_ROOM)}, dict(COIL_DRY_SETTINGS))
    coordinator = _create_coordinator(hass, mock_config_entry)

    await _run_cycle(coordinator, COOLING_TEMP)
    frozen_time[0] += COOLING_RUN_SECONDS
    held_off = {**AC_ROOM, "override_type": "off", "override_heat": None, "override_cool": None}
    store.get_rooms.return_value = {"living_room": held_off}
    rs = await _run_cycle(coordinator, COOLING_TEMP, state="off")

    assert rs["override_type"] == "off"
    assert rs["coil_dry_active"] is False


@pytest.mark.asyncio
async def test_no_coil_dry_when_climate_control_disabled(hass, mock_config_entry, frozen_time):
    """Contract from #36: no commands at all."""
    settings = {**COIL_DRY_SETTINGS, "climate_control_active": False}
    _setup(hass, {"living_room": dict(AC_ROOM)}, settings)
    coordinator = _create_coordinator(hass, mock_config_entry)

    await _run_cycle(coordinator, COOLING_TEMP)
    frozen_time[0] += COOLING_RUN_SECONDS
    rs = await _run_cycle(coordinator, IDLE_TEMP)

    assert rs["coil_dry_active"] is False


@pytest.mark.asyncio
async def test_compressor_off_since_still_tracked_during_coil_dry(hass, mock_config_entry, frozen_time):
    """REGRESSION GUARD: coil dry must not bypass compressor min-off.

    If the coil dry entity were merged into cycling_eids, the tracking loop
    would skip update_member() and compressor_off_since would stay None.
    """
    settings = {
        **COIL_DRY_SETTINGS,
        "compressor_groups": [
            {
                "id": "g1",
                "name": "Outdoor",
                "members": [AC_EID],
                "min_run_minutes": 1,
                "min_off_minutes": 5,
            },
        ],
    }
    _setup(hass, {"living_room": dict(AC_ROOM)}, settings)
    coordinator = _create_coordinator(hass, mock_config_entry)

    await _run_cycle(coordinator, COOLING_TEMP)
    frozen_time[0] += COOLING_RUN_SECONDS
    _age_compressor_min_run(coordinator, "g1")
    rs = await _run_cycle(coordinator, IDLE_TEMP)

    assert rs["coil_dry_active"] is True
    group_state = coordinator._compressor_manager.get_state("g1")
    assert group_state is not None
    assert group_state.active_members == set()
    assert group_state.compressor_off_since is not None


@pytest.mark.asyncio
async def test_coil_dry_state_is_persisted(hass, mock_config_entry, frozen_time):
    """State must reach the store so a restart can resume."""
    store = _setup(hass, {"living_room": dict(AC_ROOM)}, dict(COIL_DRY_SETTINGS))
    coordinator = _create_coordinator(hass, mock_config_entry)

    await _run_cycle(coordinator, COOLING_TEMP)
    frozen_time[0] += COOLING_RUN_SECONDS
    await _run_cycle(coordinator, IDLE_TEMP)

    saved = [call.args[0] for call in store.async_save_settings.call_args_list if call.args]
    coil_payloads = [p["coil_dry_state"] for p in saved if "coil_dry_state" in p]
    assert coil_payloads, f"coil_dry_state never persisted, got {saved}"
    assert AC_EID in coil_payloads[-1]
    assert coil_payloads[-1][AC_EID]["phase"] == "blow"


@pytest.mark.asyncio
async def test_coil_dry_state_persisted_on_change_not_every_cycle(hass, mock_config_entry, frozen_time):
    """The write is driven by the dirty flag, and the flag is cleared again.

    Two failure modes this pins down: gating the write on the 15 min thermal
    save cycle would swallow the start of a 20 min run, and forgetting to reset
    ``state_dirty`` would write the settings store on every 30 s tick forever.
    """
    store = _setup(hass, {"living_room": dict(AC_ROOM)}, dict(COIL_DRY_SETTINGS))
    coordinator = _create_coordinator(hass, mock_config_entry)

    await _run_cycle(coordinator, COOLING_TEMP)
    frozen_time[0] += COOLING_RUN_SECONDS

    before_start = len(store.async_save_settings.call_args_list)
    rs = await _run_cycle(coordinator, IDLE_TEMP)
    assert rs["coil_dry_phase"] == "blow"
    start_writes = _coil_dry_writes(store, since=before_start)
    assert len(start_writes) == 1, "the cycle that starts the run must persist it"
    assert start_writes[0][AC_EID]["phase"] == "blow"

    # Third cycle: still blowing, nothing changed -> nothing to write.
    before_idle = len(store.async_save_settings.call_args_list)
    frozen_time[0] += 30.0
    rs = await _run_cycle(coordinator, IDLE_TEMP)
    assert rs["coil_dry_phase"] == "blow"
    assert _coil_dry_writes(store, since=before_idle) == []


@pytest.mark.asyncio
async def test_coil_dry_state_is_loaded_on_first_cycle(hass, mock_config_entry, frozen_time):
    """A run in flight before a restart continues instead of restarting."""
    settings = {
        **COIL_DRY_SETTINGS,
        "coil_dry_state": {
            AC_EID: {
                "wet_seconds": 600.0,
                "expires_at": None,
                "phase": "blow",
                "phase_until": frozen_time[0] + 600.0,
                "mode": "fan_only",
                "fan_mode": "low",
                "prev_fan_mode": "auto",
            }
        },
    }
    _setup(hass, {"living_room": dict(AC_ROOM)}, settings)
    coordinator = _create_coordinator(hass, mock_config_entry)

    rs = await _run_cycle(coordinator, IDLE_TEMP)

    assert rs["coil_dry_active"] is True
    assert rs["coil_dry_until"] == frozen_time[0] + 600.0


@pytest.mark.asyncio
async def test_coil_dry_state_pruned_for_unconfigured_device(hass, mock_config_entry, frozen_time):
    """State for a device no longer in any room must not survive a cycle."""
    settings = {
        **COIL_DRY_SETTINGS,
        "coil_dry_state": {
            "climate.ghost_ac": {
                "wet_seconds": 600.0,
                "expires_at": None,
                "phase": None,
                "phase_until": None,
                "mode": "",
                "fan_mode": "",
                "prev_fan_mode": None,
            }
        },
    }
    _setup(hass, {"living_room": dict(AC_ROOM)}, settings)
    coordinator = _create_coordinator(hass, mock_config_entry)

    await _run_cycle(coordinator, IDLE_TEMP)

    assert coordinator._coil_dry_manager.state_for("climate.ghost_ac") is None


@pytest.mark.asyncio
async def test_dry_mode_skips_ekf_training(hass, mock_config_entry, frozen_time):
    """dry runs the compressor: training as idle would corrupt alpha."""
    settings = {**COIL_DRY_SETTINGS, "coil_dry_mode": "dry"}
    _setup(hass, {"living_room": dict(AC_ROOM)}, settings)
    coordinator = _create_coordinator(hass, mock_config_entry)
    coordinator._ekf_training.process = MagicMock()
    coordinator._ekf_training.clear = MagicMock()

    await _run_cycle(coordinator, COOLING_TEMP)
    frozen_time[0] += COOLING_RUN_SECONDS
    coordinator._ekf_training.process.reset_mock()
    coordinator._ekf_training.clear.reset_mock()
    rs = await _run_cycle(coordinator, IDLE_TEMP)

    assert rs["coil_dry_active"] is True
    assert coordinator._ekf_training.process.called is False
    assert coordinator._ekf_training.clear.called is True
    assert coordinator._ekf_training.clear.call_args.kwargs["resync"] is False


@pytest.mark.asyncio
async def test_fan_only_mode_still_trains_ekf(hass, mock_config_entry, frozen_time):
    """Counterpart: the fan_only default is thermally idle, so training runs."""
    _setup(hass, {"living_room": dict(AC_ROOM)}, dict(COIL_DRY_SETTINGS))
    coordinator = _create_coordinator(hass, mock_config_entry)
    coordinator._ekf_training.process = MagicMock()

    await _run_cycle(coordinator, COOLING_TEMP)
    frozen_time[0] += COOLING_RUN_SECONDS
    coordinator._ekf_training.process.reset_mock()
    rs = await _run_cycle(coordinator, IDLE_TEMP)

    assert rs["coil_dry_active"] is True
    assert coordinator._ekf_training.process.called is True


@pytest.mark.asyncio
async def test_dry_mode_tracked_as_compressor_active(hass, mock_config_entry, frozen_time):
    """coil_dry_mode="dry" really runs the compressor -> stays an active member."""
    settings = {
        **COIL_DRY_SETTINGS,
        "coil_dry_mode": "dry",
        "compressor_groups": [
            {
                "id": "g1",
                "name": "Outdoor",
                "members": [AC_EID],
                "min_run_minutes": 1,
                "min_off_minutes": 5,
            },
        ],
    }
    _setup(hass, {"living_room": dict(AC_ROOM)}, settings)
    coordinator = _create_coordinator(hass, mock_config_entry)

    await _run_cycle(coordinator, COOLING_TEMP)
    frozen_time[0] += COOLING_RUN_SECONDS
    _age_compressor_min_run(coordinator, "g1")
    rs = await _run_cycle(coordinator, IDLE_TEMP)

    assert rs["coil_dry_active"] is True
    group_state = coordinator._compressor_manager.get_state("g1")
    assert group_state.active_members == {AC_EID}


@pytest.mark.asyncio
async def test_coil_dry_device_excluded_from_async_apply(hass, mock_config_entry, frozen_time):
    """The manager owns the device: async_apply must not command it."""
    _setup(hass, {"living_room": dict(AC_ROOM)}, dict(COIL_DRY_SETTINGS))
    coordinator = _create_coordinator(hass, mock_config_entry)

    await _run_cycle(coordinator, COOLING_TEMP)
    frozen_time[0] += COOLING_RUN_SECONDS

    captured: list[set[str]] = []
    from custom_components.roommind.control.mpc_controller import MPCController

    original = MPCController.async_apply

    async def _spy(self, *args, exclude_eids=None, **kwargs):
        captured.append(set(exclude_eids or set()))
        return await original(self, *args, exclude_eids=exclude_eids, **kwargs)

    MPCController.async_apply = _spy
    try:
        rs = await _run_cycle(coordinator, IDLE_TEMP)
    finally:
        MPCController.async_apply = original

    assert rs["coil_dry_active"] is True
    assert captured and AC_EID in captured[-1]


@pytest.mark.asyncio
async def test_setback_device_is_back_in_cool_after_the_run(hass, mock_config_entry, frozen_time):
    """A setback unit is not switched off because the run left it in fan_only (#685)."""
    device = {**AC_ROOM["devices"][0], "idle_action": "setback", "setback_offset": 0, "setpoint_mode": "direct"}
    _setup(hass, {"living_room": {**AC_ROOM, "devices": [device]}}, dict(COIL_DRY_SETTINGS))
    coordinator = _create_coordinator(hass, mock_config_entry)

    def sent() -> list[tuple]:
        return [(c.args[1], c.args[2]) for c in hass.services.async_call.call_args_list if c.args[0] == "climate"]

    await _run_cycle(coordinator, COOLING_TEMP)
    frozen_time[0] += COOLING_RUN_SECONDS
    rs = await _run_cycle(coordinator, IDLE_TEMP)
    assert rs["coil_dry_phase"] == "blow"

    frozen_time[0] += 20 * 60 + 1
    hass.services.async_call.reset_mock()
    rs = await _run_cycle(coordinator, IDLE_TEMP, state="fan_only")
    assert rs["coil_dry_active"] is False
    # The setback goes out with the mode, or the unit would start on the setpoint of the last run
    assert sent() == [
        ("set_hvac_mode", {"entity_id": AC_EID, "hvac_mode": "cool"}),
        ("set_temperature", {"entity_id": AC_EID, "temperature": 24.0}),
    ]

    # Cloud units still report fan_only a cycle later: that must not end in off
    frozen_time[0] += 30
    hass.services.async_call.reset_mock()
    await _run_cycle(coordinator, IDLE_TEMP, state="fan_only")
    assert not [c for c in sent() if c[0] in ("set_hvac_mode", "turn_off")]


@pytest.mark.asyncio
async def test_a_unit_that_takes_no_setback_does_not_start_after_the_run(hass, mock_config_entry, frozen_time):
    """It ends in off anyway (#619): cool on the way there would start the compressor for a moment (#685)."""
    from custom_components.roommind.control.mpc_controller import setback_limits

    device = {**AC_ROOM["devices"][0], "idle_action": "setback", "setback_offset": 2, "setpoint_mode": "direct"}
    _setup(hass, {"living_room": {**AC_ROOM, "devices": [device]}}, dict(COIL_DRY_SETTINGS))
    coordinator = _create_coordinator(hass, mock_config_entry)
    await _run_cycle(coordinator, COOLING_TEMP)
    frozen_time[0] += COOLING_RUN_SECONDS
    await _run_cycle(coordinator, IDLE_TEMP)
    setback_limits._limits[AC_EID] = {"cool": 24.0}

    frozen_time[0] += 20 * 60 + 1
    hass.services.async_call.reset_mock()
    await _run_cycle(coordinator, IDLE_TEMP, state="fan_only")
    modes = [
        c.args[2].get("hvac_mode") for c in hass.services.async_call.call_args_list if c.args[1] == "set_hvac_mode"
    ]
    assert modes == ["off"]


@pytest.mark.asyncio
async def test_force_off_lets_a_fan_only_device_run_the_ritual(hass, mock_config_entry, frozen_time):
    """The hook must forward force_off, not a hardcoded False.

    An ``idle_action="fan_only"`` device is normally skipped — async_idle_device
    parks it in fan_only indefinitely anyway, so there is nothing to add.  Under
    an explicit shutdown (schedule_off_action="off") the device really goes off,
    so the bounded run is the only thing that dries the coil.  That distinction
    exists only if the coordinator passes the room's actual force_off through.
    """
    room = {
        **AC_ROOM,
        "schedules": [{"entity_id": "schedule.living_room_heating"}],
        "devices": [{**AC_ROOM["devices"][0], "idle_action": "fan_only"}],
    }
    settings = {**COIL_DRY_SETTINGS, "schedule_off_action": "off"}
    _setup(hass, {"living_room": room}, settings)
    coordinator = _create_coordinator(hass, mock_config_entry)

    await _run_cycle(coordinator, COOLING_TEMP, schedule_state="on")
    frozen_time[0] += COOLING_RUN_SECONDS
    rs = await _run_cycle(coordinator, IDLE_TEMP, schedule_state="off")

    assert rs["force_off"] is True
    assert rs["coil_dry_active"] is True
    assert rs["coil_dry_phase"] == "blow"


@pytest.mark.asyncio
async def test_dry_run_blocked_by_compressor_min_off(hass, mock_config_entry, frozen_time):
    """The hook must forward the real can_activate, not an always-True stub.

    A "dry" run starts the compressor, so it has to respect the group's min-off
    window exactly like a normal cooling start would.
    """
    settings = {
        **COIL_DRY_SETTINGS,
        "coil_dry_mode": "dry",
        "compressor_groups": [
            {
                "id": "g1",
                "name": "Outdoor",
                "members": [AC_EID],
                "min_run_minutes": 1,
                "min_off_minutes": 30,
            },
        ],
    }
    _setup(hass, {"living_room": dict(AC_ROOM)}, settings)
    coordinator = _create_coordinator(hass, mock_config_entry)

    await _run_cycle(coordinator, COOLING_TEMP)
    frozen_time[0] += COOLING_RUN_SECONDS
    # Compressor just stopped: min-off is running, so nothing may start it again.
    coordinator._compressor_manager.update_member(AC_EID, False)
    rs = await _run_cycle(coordinator, IDLE_TEMP)

    assert coordinator._compressor_manager.check_can_activate(AC_EID) is False
    assert rs["coil_dry_active"] is False
    # Blocked, not "nothing to dry" — the wetness is still on the books.
    assert coordinator._coil_dry_manager.state_for(AC_EID).wet_seconds >= 60


@pytest.mark.asyncio
async def test_cycling_valve_entities_are_forwarded_to_the_manager(hass, mock_config_entry, frozen_time):
    """The hook must forward cycling_eids, not an empty set.

    Valve protection only ever cycles TRVs while the manager only iterates ACs,
    so the two sets are disjoint today and no room state can tell the difference.
    The argument is still part of the contract (the manager checks it in both
    _update_wetness and _should_start), so pin the wiring at the call itself.
    """
    trv_eid = "climate.living_trv"
    room = {
        **AC_ROOM,
        "thermostats": [trv_eid],
        "devices": [
            AC_ROOM["devices"][0],
            {"entity_id": trv_eid, "type": "trv", "role": "auto", "heating_system_type": ""},
        ],
    }
    _setup(hass, {"living_room": room}, dict(COIL_DRY_SETTINGS))
    coordinator = _create_coordinator(hass, mock_config_entry)
    coordinator._valve_manager.is_entity_cycling = lambda eid: eid == trv_eid

    captured: list[dict] = []
    original = coordinator._coil_dry_manager.async_process_room

    async def _spy(**kwargs):
        captured.append(kwargs)
        return await original(**kwargs)

    coordinator._coil_dry_manager.async_process_room = _spy
    await _run_cycle(coordinator, COOLING_TEMP)

    assert captured, "the manager was never called"
    assert captured[-1]["exclude_eids"] == {trv_eid}
    assert captured[-1]["can_activate"] == coordinator._compressor_manager.check_can_activate


@pytest.mark.asyncio
async def test_running_phase_ends_when_control_is_disabled_mid_run(hass, mock_config_entry, frozen_time):
    """The hook sits before the climate_active chain, not inside its else.

    Spec 4.2/9.5: when control is switched off mid-run the manager must still
    run, so the phase ends and the device is released — and the remembered fan
    speed stays queued as a pending restore, because RoomMind may not command
    anything in this cycle.  Hooking into the else branch (with a default
    CoilDryRoomResult before the chain) leaves the phase running forever.
    """
    store = _setup(hass, {"living_room": dict(AC_ROOM)}, dict(COIL_DRY_SETTINGS))
    coordinator = _create_coordinator(hass, mock_config_entry)

    await _run_cycle(coordinator, COOLING_TEMP)
    frozen_time[0] += COOLING_RUN_SECONDS
    rs = await _run_cycle(coordinator, IDLE_TEMP)
    assert rs["coil_dry_phase"] == "blow"
    assert coordinator._coil_dry_manager.state_for(AC_EID).prev_fan_mode == "auto"

    # Control switched off while the fan is still running.
    store.get_settings.return_value["climate_control_active"] = False
    frozen_time[0] += 30.0
    rs = await _run_cycle(coordinator, IDLE_TEMP)

    assert rs["coil_dry_active"] is False
    st = coordinator._coil_dry_manager.state_for(AC_EID)
    assert st.phase is None, "the run must be ended, not left hanging"
    assert st.prev_fan_mode == "auto", "the fan restore must stay pending"


@pytest.mark.asyncio
async def test_managed_mode_display_stays_idle_during_coil_dry(hass, mock_config_entry, frozen_time):
    """Spec 9.2 claims no code change is needed here - lock that in.

    During the blow phase the device sits in fan_only.  _observe_device_action
    falls into its else branch and returns (None, 0.0), then _infer_device_mode
    finds no branch for fan_only and yields idle.

    Managed mode derives the commanded mode from device capability, not from a
    room temperature, so the window pause is what ends the cooling run here.
    """
    room = {
        **AC_ROOM,
        "temperature_sensor": "",  # managed mode
        "window_sensors": ["binary_sensor.living_window"],
    }
    _setup(hass, {"living_room": room}, dict(COIL_DRY_SETTINGS))
    coordinator = _create_coordinator(hass, mock_config_entry)

    await _run_cycle(
        coordinator,
        None,
        window_sensors={"binary_sensor.living_window": "off"},
        current_temperature=COOLING_TEMP,
    )
    frozen_time[0] += COOLING_RUN_SECONDS

    coordinator.hass.states.get = make_mock_states_get(
        temp=None,
        outdoor_temp="28.0",
        window_sensors={"binary_sensor.living_window": "on"},
        extra={
            AC_EID: _ac_entity_state(
                state="fan_only",
                current_temperature=IDLE_TEMP,
                extra_attrs={"hvac_action": "fan"},
            )
        },
    )
    data = await coordinator._async_update_data()

    rs = data["rooms"]["living_room"]
    assert rs["coil_dry_active"] is True
    assert rs["coil_dry_phase"] == "blow"
    assert rs["mode"] == "idle"


@pytest.mark.asyncio
async def test_room_removal_clears_coil_dry_state(hass, mock_config_entry, frozen_time):
    """Deleting a room must not leave orphaned coil dry state behind."""
    _setup(hass, {"living_room": dict(AC_ROOM)}, dict(COIL_DRY_SETTINGS))
    coordinator = _create_coordinator(hass, mock_config_entry)

    await _run_cycle(coordinator, COOLING_TEMP)
    assert coordinator._coil_dry_manager.state_for(AC_EID) is not None

    coordinator.async_request_refresh = AsyncMock()
    coordinator._history_store = None
    mock_registry = MagicMock()
    mock_registry.entities.values.return_value = []
    with patch("homeassistant.helpers.entity_registry.async_get", return_value=mock_registry):
        await coordinator.async_room_removed("living_room")

    assert coordinator._coil_dry_manager.state_for(AC_EID) is None


@pytest.mark.asyncio
async def test_outdoor_room_reports_coil_dry_fields(hass, mock_config_entry, frozen_time):
    """The outdoor early-return dict lists every field explicitly."""
    room = {**AC_ROOM, "is_outdoor": True}
    _setup(hass, {"living_room": room}, dict(COIL_DRY_SETTINGS))
    coordinator = _create_coordinator(hass, mock_config_entry)

    rs = await _run_cycle(coordinator, COOLING_TEMP)

    assert rs["coil_dry_active"] is False
    assert rs["coil_dry_phase"] is None
    assert rs["coil_dry_until"] is None
    assert rs["coil_dry_entities"] == []
