"""Fill an instance directory: resolved scenario, HA config, learned data of imported setups."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import instance as inst_mod
from .haconfig import write_ha_config
from .instance import Instance
from .paths import DEFAULT_HA_VERSION, roommind_src, simhome_src
from .scenario import Scenario


def scenario_json(scn: Scenario) -> dict[str, Any]:
    data = dict(scn.raw)
    data["name"] = scn.name
    data["start"] = scn.start
    data["duration"] = scn.duration
    weather = dict(data.get("weather") or {})
    if weather.get("csv") and scn.source_path:
        weather["csv"] = str((scn.source_path.parent / weather["csv"]).resolve())
        data["weather"] = weather
    return data


def prepare(
    inst: Instance,
    scn: Scenario,
    port: int,
    recorder: bool,
    rm_src: Path | None = None,
    ha_version: str = DEFAULT_HA_VERSION,
) -> None:
    inst.create_dirs()
    inst.scenario_path.write_text(json.dumps(scenario_json(scn), indent=2, default=str))
    cidrs = ["127.0.0.1/32", "::1/128"]
    if cidr := inst_mod.lan_cidr():
        cidrs.append(cidr)
    write_ha_config(
        inst.config_dir,
        scn,
        instance=inst.name,
        port=port,
        roommind_src=rm_src or roommind_src(),
        simhome_src=simhome_src(),
        trusted_cidrs=cidrs,
        recorder=recorder,
        ha_version=ha_version,
    )
    _apply_seed(inst, scn)


def _apply_seed(inst: Instance, scn: Scenario) -> None:
    """Imported setups: pre-load RoomMind's EKF state and history before the first start."""
    seed = scn.raw.get("seed_data") or {}
    storage = inst.config_dir / ".storage"
    target = storage / "roommind"
    if seed.get("thermal_data") and not target.exists():
        thermal = json.loads(Path(seed["thermal_data"]).read_text())
        payload = {
            "version": 1,
            "minor_version": 1,
            "key": "roommind",
            "data": {"rooms": {}, "settings": {}, "thermal_data": thermal},
        }
        target.write_text(json.dumps(payload))
    if seed.get("history_dir"):
        dest = storage / "roommind_history"
        dest.mkdir(parents=True, exist_ok=True)
        for csv_file in Path(seed["history_dir"]).glob("*.csv"):
            if not (dest / csv_file.name).exists():
                (dest / csv_file.name).write_bytes(csv_file.read_bytes())
