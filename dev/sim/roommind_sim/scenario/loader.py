"""Load a scenario YAML, merge profiles and validate references before HA starts."""

from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any

import yaml

from .errors import ScenarioError
from .model import (
    ApplianceSpec,
    CoverSpec,
    DeviceSpec,
    Location,
    PersonSpec,
    RoomSpec,
    Scenario,
    SensorSpec,
    TimelineItem,
    WindowSpec,
)
from .timespec import parse_at, parse_duration, parse_start

SIM_ROOT = Path(__file__).resolve().parents[2]
PROFILE_DIR = SIM_ROOT / "profiles"
SCENARIO_DIR = SIM_ROOT / "scenarios"

_ENTITY_RE = re.compile(r"^[a-z_]+\.[a-z0-9_]+$")
_DEVICE_KEYS = {"entity_id", "profile", "name"}
_HELPER_DOMAINS = {"schedule", "input_boolean", "input_number", "input_select", "template"}
DEVICE_MODELS = {"trv", "ac", "heat_pump", "heater", "boiler", "ufh"}
SENSOR_KINDS = {"temperature", "humidity", "occupancy", "power", "solar", "supply"}
# Solar sensor units: scenario spelling -> profile suffix
SOLAR_UNITS = {"w_m2": "w_m2", "W/m²": "w_m2", "W/m2": "w_m2", "lx": "lx", "pct": "pct", "%": "pct"}

# Timeline actions and their required arguments; implementations live in simhome.actions.
ACTIONS: dict[str, set[str]] = {
    "window.open": {"entity_id"},
    "window.close": {"entity_id"},
    "person.leave": {"person"},
    "person.arrive": {"person"},
    "occupancy.set": {"room", "count"},
    "power.set": {"room", "watts"},
    "cover.manual": {"entity_id", "position"},
    "device.manual": {"entity_id"},
    "device.hang": {"entity_id", "for"},
    "entity.unavailable": {"entity_id"},
    "entity.available": {"entity_id"},
    "entity.remove": {"entity_id"},
    "weather.set": set(),
    "weather.forecast_unavailable": set(),
    "humidity.event": {"room"},
    "ha.service": {"service"},
    "ha.restart": set(),
    "roommind.reload": set(),
    "roommind.ws": {"type"},
    "sim.param": {"path", "value"},
    "clock.speed": {"factor"},
    "clock.pause": set(),
    "mark": {"label"},
}


def deep_merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    """Merge ``over`` into a copy of ``base``; ``key+`` appends to a list, ``key-`` removes the key."""
    out = copy.deepcopy(base)
    for key, value in over.items():
        if key.endswith("-"):
            out.pop(key[:-1], None)
        elif key.endswith("+"):
            real = key[:-1]
            out[real] = list(out.get(real, [])) + list(value)
        elif isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def load_profile(kind: str, name: str, where: str, _seen: tuple[str, ...] = ()) -> dict[str, Any]:
    path = PROFILE_DIR / kind / f"{name}.yaml"
    if not path.is_file():
        available = sorted(p.stem for p in (PROFILE_DIR / kind).glob("*.yaml"))
        raise ScenarioError(f"unknown {kind} profile {name!r} (available: {', '.join(available)})", where)
    if name in _seen:
        raise ScenarioError(f"profile cycle {' -> '.join((*_seen, name))}", where)
    data = yaml.safe_load(path.read_text()) or {}
    parent = data.pop("extends", None)
    data.pop("description", None)
    if parent:
        return deep_merge(load_profile(kind, parent, where, (*_seen, name)), data)
    return data


def _set_path(data: dict[str, Any], dotted: str, value: Any) -> None:
    node = data
    parts = dotted.split(".")
    for part in parts[:-1]:
        node = node.setdefault(part, {})
        if not isinstance(node, dict):
            raise ScenarioError(f"cannot set {dotted!r}: {part!r} is not a mapping", "--set")
    node[parts[-1]] = value


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        candidate = SCENARIO_DIR / f"{path}.yaml" if path.suffix == "" else SCENARIO_DIR / path.name
        if candidate.is_file():
            path = candidate
        else:
            raise ScenarioError(f"scenario file not found: {path}")
    try:
        data = yaml.safe_load(path.read_text()) or {}
    except yaml.YAMLError as err:
        raise ScenarioError(f"YAML error: {err}", str(path)) from err
    parent = data.pop("extends", None)
    if parent:
        parent_path = (
            (path.parent / parent).with_suffix(".yaml") if not str(parent).endswith(".yaml") else path.parent / parent
        )
        data = deep_merge(_read_yaml(parent_path), data)
    data["__path__"] = str(path)
    return data


def load_scenario(path: str | Path, overrides: dict[str, Any] | None = None) -> Scenario:
    """Load ``path`` (file or name in ``dev/sim/scenarios``) with ``--set`` overrides."""
    data = _read_yaml(Path(path))
    for dotted, value in (overrides or {}).items():
        _set_path(data, dotted, value)
    return load_scenario_dict(data)


def load_scenario_dict(data: dict[str, Any]) -> Scenario:
    data = copy.deepcopy(data)
    source = data.pop("__path__", None)
    name = data.get("name") or (Path(source).stem if source else "")
    if not name:
        raise ScenarioError("scenario needs a name")

    loc = Location(**(data.get("location") or {}))
    start = parse_start(data.get("start"), loc.time_zone)
    duration = parse_duration(data.get("duration", "1d"), "duration")
    house = data.get("house") or {}
    building = house.get("building", "bestand_teilsaniert")

    floors = {str(k): str(v) for k, v in (house.get("floors") or {}).items()}
    rooms: dict[str, RoomSpec] = {}
    for area_id, rdata in (house.get("rooms") or {}).items():
        rooms[area_id] = _room(area_id, rdata or {}, building, floors)

    _check_served_rooms(rooms)
    _check_dampers(rooms)

    outdoor = []
    for kind, sdata in ((house.get("outdoor") or {}).get("sensors") or {}).items():
        outdoor.append(_sensor(f"outdoor_{kind}", sdata, None, f"house.outdoor.sensors.{kind}"))

    people = [_person(i, p) for i, p in enumerate(data.get("people") or [])]
    helpers = data.get("helpers") or {}
    for domain in helpers:
        if domain not in _HELPER_DOMAINS:
            raise ScenarioError(f"unknown helper domain {domain!r} (allowed: {sorted(_HELPER_DOMAINS)})", "helpers")
    if "template" in helpers and not isinstance(helpers["template"], list):
        raise ScenarioError("helpers.template must be a list (HA's template YAML)", "helpers")

    notify = [str(e) for e in house.get("notify") or []]
    for eid in notify:
        if not re.fullmatch(r"notify\.[a-z0-9_]+", eid):
            raise ScenarioError(f"{eid!r} is no notify entity id", "house.notify")

    weather = {"entity_id": "weather.simhome", "profile": "temperate"} | (data.get("weather") or {})

    timeline = []
    for i, item in enumerate(data.get("timeline") or []):
        timeline.append(_timeline_item(i, item, start, loc.time_zone))
    timeline.sort(key=lambda t: (t.at, t.index))

    if data.get("known_failure"):
        raise ScenarioError(
            "known_failure belongs on the expectation it covers (expect[i].known_failure)", "known_failure"
        )
    expect = list(data.get("expect") or [])
    for i, exp in enumerate(expect):
        if not isinstance(exp, dict) or not ({"metric", "invariant", "check"} & exp.keys()):
            raise ScenarioError("expectation needs metric, invariant or check", f"expect[{i}]")

    scn = Scenario(
        name=name,
        description=str(data.get("description", "")).strip(),
        refs=[int(r) for r in data.get("refs") or []],
        tags=list(data.get("tags") or []),
        location=loc,
        start=start,
        duration=duration,
        seed=int(data.get("seed", 1)),
        physics_step=parse_duration(data.get("physics_step", "10s"), "physics_step"),
        sample_interval=parse_duration(data.get("sample_interval", "1m"), "sample_interval"),
        weather=weather,
        rooms=rooms,
        floors=floors,
        outdoor_sensors=outdoor,
        people=people,
        helpers=helpers,
        roommind=data.get("roommind") or {},
        timeline=timeline,
        expect=expect,
        known_failure=data.get("known_failure"),
        external_entities=list(data.get("external_entities") or []),
        notify=notify,
        assumptions=list(data.get("assumptions") or []),
        replay=data.get("replay") or {},
        source_path=Path(source) if source else None,
        raw=data,
    )
    _validate(scn)
    return scn


def _room(area_id: str, rdata: dict[str, Any], building: str, floors: dict[str, str]) -> RoomSpec:
    where = f"house.rooms.{area_id}"
    if not re.fullmatch(r"[a-z0-9_]+", area_id):
        raise ScenarioError("area id must be lowercase snake_case", where)
    preset = rdata.get("building", building)
    thermal = load_profile("buildings", preset, f"{where}.building")
    for key in ("floor_area_m2", "height_m", "exterior_wall_m2"):
        if key in rdata:
            thermal[key] = rdata[key]
    thermal = deep_merge(thermal, rdata.get("thermal") or {})
    floor = rdata.get("floor")
    if floor is not None and floor not in floors:
        raise ScenarioError(f"unknown floor {floor!r} (define it in house.floors)", where)

    devices = []
    for i, ddata in enumerate(rdata.get("devices") or []):
        devices.append(_device(area_id, ddata, f"{where}.devices[{i}]"))
    n_windows = len(rdata.get("windows") or [])
    sensors = [
        _sensor(kind, sdata, area_id, f"{where}.sensors.{kind}", n_windows)
        for kind, sdata in (rdata.get("sensors") or {}).items()
    ]
    appliances = [
        _appliance(area_id, adata, f"{where}.appliances[{i}]") for i, adata in enumerate(rdata.get("appliances") or [])
    ]
    windows = []
    for i, wraw in enumerate(rdata.get("windows") or []):
        wdata = dict(wraw or {})
        sensor = wdata.pop("sensor", None)
        if sensor is not None:
            _check_entity_id(sensor, "binary_sensor", f"{where}.windows[{i}].sensor")
        windows.append(WindowSpec(room=area_id, index=i, sensor=sensor, **wdata))
    covers = []
    for i, craw in enumerate(rdata.get("covers") or []):
        cdata = dict(craw)
        eid = cdata.pop("entity_id", None)
        _check_entity_id(eid, "cover", f"{where}.covers[{i}]")
        profile = load_profile("covers", cdata.pop("profile", "roller_shutter"), f"{where}.covers[{i}]")
        name = cdata.pop("name", _name_from(eid))
        win = cdata.pop("windows", list(range(len(windows))))
        covers.append(CoverSpec(entity_id=eid, room=area_id, name=name, windows=win, params=deep_merge(profile, cdata)))
    return RoomSpec(
        area_id=area_id,
        name=rdata.get("name", area_id.replace("_", " ").title()),
        floor=floor,
        thermal=thermal,
        devices=devices,
        sensors=sensors,
        windows=windows,
        covers=covers,
        neighbors=dict(rdata.get("neighbors") or {}),
        initial=dict(rdata.get("initial") or {}),
        appliances=appliances,
    )


def _appliance(room: str, adata: dict[str, Any], where: str) -> ApplianceSpec:
    from ..appliances import APPLIANCE_MODELS

    if not isinstance(adata, dict):
        raise ScenarioError("appliance must be a mapping", where)
    eid = adata.get("entity_id")
    if "profile" not in adata:
        raise ScenarioError("appliance needs a profile", where)
    profile = load_profile("appliances", adata["profile"], where)
    model = profile.get("model")
    if model not in APPLIANCE_MODELS:
        raise ScenarioError(f"profile model {model!r} unknown (allowed: {sorted(APPLIANCE_MODELS)})", where)
    domains = APPLIANCE_MODELS[model]
    domain = str(eid).split(".", 1)[0]
    if domain not in domains:
        raise ScenarioError(f"a {model} must be a {' or '.join(domains)} entity, not {eid!r}", where)
    _check_entity_id(eid, domain, where)
    params = deep_merge(profile.get("params") or {}, adata.get("params") or {})
    params = deep_merge(params, {k: v for k, v in adata.items() if k not in (*_DEVICE_KEYS, "params")})
    return ApplianceSpec(
        entity_id=eid,
        room=room,
        model=model,
        name=adata.get("name", _name_from(eid)),
        profile=adata["profile"],
        params=params,
    )


def _check_served_rooms(rooms: dict[str, RoomSpec]) -> None:
    """``serves_rooms`` names other rooms of the house; shares lie in (0, 1] and add up to at most 1."""
    for area_id, room in rooms.items():
        for i, dev in enumerate(room.devices):
            served = dev.params.get("serves_rooms") or []
            where = f"house.rooms.{area_id}.devices[{i}].serves_rooms"
            if not isinstance(served, (list, dict)):
                raise ScenarioError("must be a list of rooms or a mapping room: share", where)
            for other in served:
                if other not in rooms or other == area_id:
                    raise ScenarioError(f"{other!r} is no other room of the house", where)
            if isinstance(served, dict):
                shares = list(served.values())
                if any(not isinstance(v, (int, float)) or not 0 < v <= 1 for v in shares) or sum(shares) > 1 + 1e-9:
                    raise ScenarioError("shares must lie in (0, 1] and add up to at most 1", where)


def _check_dampers(scn_rooms: dict[str, RoomSpec]) -> None:
    """``dampers`` maps rooms the unit serves to covers or switches of the house."""
    known = {c.entity_id for r in scn_rooms.values() for c in r.covers}
    known |= {a.entity_id for r in scn_rooms.values() for a in r.appliances}
    for area_id, room in scn_rooms.items():
        for i, dev in enumerate(room.devices):
            where = f"house.rooms.{area_id}.devices[{i}].dampers"
            for served, entities in dev.dampers().items():
                if served not in dev.room_shares():
                    raise ScenarioError(f"{served!r} is not served by this device", where)
                if missing := [e for e in entities if e not in known]:
                    raise ScenarioError(f"{missing[0]!r} is no cover or appliance of the house", where)


def _device(room: str, ddata: dict[str, Any], where: str) -> DeviceSpec:
    if not isinstance(ddata, dict):
        raise ScenarioError("device must be a mapping", where)
    eid = ddata.get("entity_id")
    _check_entity_id(eid, "climate", where)
    if "profile" not in ddata:
        raise ScenarioError("device needs a profile", where)
    profile = load_profile("devices", ddata["profile"], where)
    extra = {k: v for k, v in ddata.items() if k not in _DEVICE_KEYS}
    known = {"model", "capabilities", "params", "quirks", "quirks+"}
    shortcut = {k: v for k, v in extra.items() if k not in known}
    merged = deep_merge(profile, {k: v for k, v in extra.items() if k in known})
    merged["params"] = deep_merge(merged.get("params") or {}, shortcut)
    model = merged.get("model")
    if model not in DEVICE_MODELS:
        raise ScenarioError(f"profile model {model!r} unknown (allowed: {sorted(DEVICE_MODELS)})", where)
    return DeviceSpec(
        entity_id=eid,
        room=room,
        model=model,
        name=ddata.get("name", _name_from(eid)),
        profile=ddata["profile"],
        capabilities=merged.get("capabilities") or {},
        params=merged["params"],
        quirks=list(merged.get("quirks") or []),
    )


def _sensor(kind: str, sdata: dict[str, Any] | str, room: str | None, where: str, n_windows: int = 0) -> SensorSpec:
    """``kind`` is the key in ``sensors:``; ``solar_<suffix>`` / ``power_<load>`` allow several per room."""
    if isinstance(sdata, str):
        sdata = {"entity_id": sdata}
    sdata = dict(sdata or {})
    eid = sdata.pop("entity_id", None)
    base_kind = kind.removeprefix("outdoor_")
    if base_kind.startswith("solar_") and room is not None:
        base_kind = kind = "solar"
    # power_<load>: several power sensors per room, each measuring its own power.set load
    if base_kind.startswith("power_") and room is not None:
        sdata.setdefault("load", base_kind.removeprefix("power_"))
        base_kind = kind = "power"
    if base_kind not in SENSOR_KINDS or (base_kind == "solar" and room is None):
        raise ScenarioError(f"unknown sensor kind {kind!r} (allowed: {sorted(SENSOR_KINDS)})", where)
    _check_entity_id(eid, "binary_sensor" if base_kind == "occupancy" else "sensor", where)
    default_profile = f"default_{base_kind}"
    if base_kind == "solar":
        unit = SOLAR_UNITS.get(str(sdata.get("unit", "w_m2")))
        if unit is None:
            raise ScenarioError(f"solar sensor unit {sdata.get('unit')!r} unknown (allowed: W/m², lx, %)", where)
        sdata["unit"] = unit
        if sdata.get("position", "inside") not in ("inside", "outside"):
            raise ScenarioError(f"solar sensor position {sdata['position']!r} unknown (inside, outside)", where)
        default_profile = f"solar_{unit}"
        for idx in sdata.get("windows") or []:
            if not isinstance(idx, int) or not 0 <= idx < n_windows:
                raise ScenarioError(f"window index {idx!r} not in this room's windows (0..{n_windows - 1})", where)
    profile_name = sdata.pop("profile", default_profile)
    params = deep_merge(load_profile("sensors", profile_name, where), sdata)
    name = params.pop("name", _name_from(eid))
    return SensorSpec(entity_id=eid, kind=kind, room=room, name=name, params=params)


def _person(i: int, pdata: dict[str, Any]) -> PersonSpec:
    where = f"people[{i}]"
    pid = pdata.get("id")
    if not pid or not re.fullmatch(r"[a-z0-9_]+", str(pid)):
        raise ScenarioError("person needs a snake_case id", where)
    plan = load_profile("people", pdata.get("profile", "commuter"), where)
    plan = deep_merge(plan, pdata.get("plan") or {})
    tracker = pdata.get("tracker", f"device_tracker.{pid}_phone")
    _check_entity_id(tracker, "device_tracker", where)
    rooms = {str(k): str(v) for k, v in (pdata.get("rooms") or {}).items()}
    return PersonSpec(id=pid, name=pdata.get("name", pid.title()), tracker=tracker, plan=plan, rooms=rooms)


def _timeline_item(i: int, item: dict[str, Any], start: float, tz: str) -> TimelineItem:
    where = f"timeline[{i}]"
    if not isinstance(item, dict) or "at" not in item or "do" not in item:
        raise ScenarioError("timeline item needs 'at' and 'do'", where)
    args = {k: v for k, v in item.items() if k not in ("at", "do")}
    action = str(item["do"])
    if action not in ACTIONS:
        raise ScenarioError(f"unknown action {action!r} (known: {', '.join(sorted(ACTIONS))})", where)
    missing = ACTIONS[action] - args.keys()
    if missing:
        raise ScenarioError(f"action {action} needs {sorted(missing)}", where)
    if "for" in args:
        args["for"] = parse_duration(args["for"], f"{where}.for")
    return TimelineItem(index=i, at=parse_at(item["at"], start, tz, where), action=action, args=args)


def _check_entity_id(eid: Any, domain: str, where: str) -> None:
    if not isinstance(eid, str) or not _ENTITY_RE.match(eid):
        raise ScenarioError(f"invalid entity_id {eid!r}", where)
    if not eid.startswith(f"{domain}."):
        raise ScenarioError(f"entity_id {eid!r} must be in domain {domain}", where)
    if eid.split(".", 1)[1].startswith("roommind_"):
        raise ScenarioError("entity ids starting with roommind_ are reserved by RoomMind", where)


def _name_from(eid: str) -> str:
    return eid.split(".", 1)[1].replace("_", " ").title()


_ROOM_ENTITY_FIELDS = (
    "temperature_sensor",
    "humidity_sensor",
    "schedule_selector_entity",
    "cover_schedule_selector_entity",
)
_ROOM_LIST_FIELDS = (
    "window_sensors",
    "occupancy_sensors",
    "power_sensors",
    "covers",
    "presence_persons",
    "valve_protection_exclude",
)


def _validate(scn: Scenario) -> None:
    known = scn.entity_ids() | set(scn.external_entities)
    duplicates = _duplicates(
        [d.entity_id for d in scn.all_devices()]
        + [s.entity_id for s in scn.all_sensors()]
        + [a.entity_id for a in scn.all_appliances()]
        + [w.sensor for r in scn.rooms.values() for w in r.windows if w.sensor]
    )
    if duplicates:
        raise ScenarioError(f"entity ids defined twice: {sorted(duplicates)}", "house")

    def check(eid: Any, where: str) -> None:
        if eid in ("", None):
            return
        if eid not in known:
            raise ScenarioError(f"references {eid!r}, which the scenario does not define", where)

    rm = scn.roommind
    for area_id, room in (rm.get("rooms") or {}).items():
        where = f"roommind.rooms.{area_id}"
        if area_id not in scn.rooms:
            raise ScenarioError("room is not defined in house.rooms", where)
        for i, dev in enumerate(room.get("devices") or []):
            check(dev.get("entity_id"), f"{where}.devices[{i}]")
            for key in ("valve_opening_entity", "valve_closing_entity"):
                check(dev.get(key), f"{where}.devices[{i}].{key}")
        for key in _ROOM_ENTITY_FIELDS:
            check(room.get(key), f"{where}.{key}")
        for key in _ROOM_LIST_FIELDS:
            for i, eid in enumerate(room.get(key) or []):
                check(eid, f"{where}.{key}[{i}]")
        for key in ("schedules", "cover_schedules"):
            for i, sched in enumerate(room.get(key) or []):
                check(sched.get("entity_id"), f"{where}.{key}[{i}]")
    settings = rm.get("settings") or {}
    for key in ("outdoor_temp_sensor", "outdoor_humidity_sensor", "weather_entity"):
        check(settings.get(key), f"roommind.settings.{key}")
    for i, eid in enumerate(settings.get("presence_persons") or []):
        check(eid, f"roommind.settings.presence_persons[{i}]")
    for i, group in enumerate(settings.get("compressor_groups") or []):
        for eid in group.get("members") or []:
            check(eid, f"roommind.settings.compressor_groups[{i}].members")
        check(group.get("master_entity"), f"roommind.settings.compressor_groups[{i}].master_entity")
    for item in scn.timeline:
        for key in ("entity_id",):
            if key in item.args and item.action not in ("entity.remove",):
                check(item.args[key], f"timeline[{item.index}].{key}")
        if item.at < 0 or item.at > scn.duration:
            raise ScenarioError(
                f"time {item.at:.0f}s lies outside the scenario (0..{scn.duration:.0f}s)", f"timeline[{item.index}]"
            )
    for person in scn.people:
        for role, area in person.rooms.items():
            if area not in scn.rooms:
                raise ScenarioError(f"role {role!r} maps to unknown room {area!r}", f"people.{person.id}.rooms")
    for room in scn.rooms.values():
        for a in room.appliances:
            source = a.params.get("makeup_room")
            if source is not None and (source not in scn.rooms or source == room.area_id):
                raise ScenarioError(
                    f"makeup_room {source!r} is not another room", f"house.rooms.{room.area_id}.appliances"
                )
        for other in room.neighbors:
            if other not in scn.rooms:
                raise ScenarioError(f"unknown neighbor room {other!r}", f"house.rooms.{room.area_id}.neighbors")


def _duplicates(items: list[str]) -> set[str]:
    seen: set[str] = set()
    dup: set[str] = set()
    for item in items:
        if item in seen:
            dup.add(item)
        seen.add(item)
    return dup
