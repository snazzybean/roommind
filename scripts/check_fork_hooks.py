#!/usr/bin/env python3
"""Check that every RoomMind Hybrid fork hook in upstream files is still in place.

Run after merging upstream (snazzybean/roommind) and in CI:

    python scripts/check_fork_hooks.py

The fork keeps its own code in separate files (hybrid_master/, rs-settings-hybrid.ts, ...)
and touches upstream files only at the hooks listed in HOOKS. An upstream merge can silently
drop one of them; this script fails loudly when that happens. Keep HOOKS in sync with the
"Touch points" table in docs/fork.md. Standard library only.
"""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COMPONENT = ROOT / "custom_components" / "roommind"
# The domain is not fixed: manifest.json decides (roommind_hybrid now, possibly roommind later).
# Everything else must follow DOMAIN from const.py instead of repeating the name.
DOMAIN_FILES = ("custom_components/roommind/const.py", "custom_components/roommind/manifest.json")


@dataclass(frozen=True)
class Hook:
    """One required piece of text in one upstream file."""

    path: str
    needle: str
    why: str


HOOKS: tuple[Hook, ...] = (
    # --- domain: URLs follow DOMAIN / the current path instead of a fixed name -------------
    Hook("custom_components/roommind/__init__.py", 'CARD_URL = f"/{DOMAIN}/roommind-card.js"', "card URL"),
    Hook("custom_components/roommind/__init__.py", 'f"/{DOMAIN}/roommind-panel.js', "panel URL"),
    Hook("custom_components/roommind/__init__.py", "frontend_url_path=DOMAIN,", "panel path"),
    Hook("custom_components/roommind/__init__.py", "async_remove_panel(hass, DOMAIN)", "removes its own panel"),
    Hook(
        "custom_components/roommind/coordinator.py",
        'f".storage/{DOMAIN}_history"',
        "own history folder",
    ),
    Hook("frontend/src/roommind-panel.ts", "const url = panelUrl(path);", "panel navigation"),
    Hook("frontend/src/card/roommind-room-card.ts", "panelBaseFromHass(this.hass)", "card link"),
    Hook("tests/conftest.py", "from . import _fork_domain", "upstream tests run as roommind"),
    # --- backend hooks ----------------------------------------------------------------------
    Hook(
        "custom_components/roommind/coordinator.py",
        "from .hybrid_master import HybridMasterManager",
        "coordinator import",
    ),
    Hook(
        "custom_components/roommind/coordinator.py",
        "self._hybrid_master = HybridMasterManager(hass)",
        "manager created",
    ),
    Hook(
        "custom_components/roommind/coordinator.py",
        "self._hybrid_master.async_run_cycle(",
        "evaluated every cycle",
    ),
    Hook(
        "custom_components/roommind/coordinator.py",
        "ensure_hybrid_master_sensors(self)",
        "status sensors added",
    ),
    Hook(
        "custom_components/roommind/coordinator.py",
        'await self._hybrid_master.async_prepare(settings.get("hybrid_master"))',
        "Hybrid Master state loaded before the rooms run (held valves after a restart)",
    ),
    Hook(
        "custom_components/roommind/__init__.py",
        "await coordinator._hybrid_master.async_shutdown()",
        "unload hands circulation TRVs back and puts the master on its basis",
    ),
    Hook(
        "custom_components/roommind/coordinator.py",
        "rooms=rooms,  # fork extension: demand from RoomMind rooms",
        "room config and states passed to Hybrid Master",
    ),
    Hook(
        "custom_components/roommind/coordinator.py",
        "cycling_eids |= self._hybrid_master.held_valves()",
        "held circulation TRVs left out of room control",
    ),
    Hook(
        "custom_components/roommind/websocket_api.py",
        'vol.Optional("hybrid_master"): dict',
        "settings/save accepts hybrid_master",
    ),
    Hook(
        "custom_components/roommind/websocket_api.py",
        'changes["hybrid_master"] = normalize_hybrid_master_settings(',
        "hybrid_master validated before save",
    ),
    Hook(
        "custom_components/roommind/websocket_api.py",
        "async_register_hybrid_master_commands(hass)",
        "status command registered",
    ),
    Hook(
        "custom_components/roommind/websocket_api.py",
        'room_conflict_message(config, store.get_settings().get("hybrid_master"))',
        "room save refuses Hybrid Master devices",
    ),
    Hook(
        "custom_components/roommind/websocket_api.py",
        "rooms=store.get_rooms()",
        "Hybrid Master save refuses room devices",
    ),
    # --- frontend hooks ---------------------------------------------------------------------
    Hook("frontend/src/components/settings/settings-categories.ts", 'id: "hybrid"', "settings category"),
    Hook("frontend/src/components/rs-settings.ts", 'import "./settings/rs-settings-hybrid";', "component import"),
    Hook("frontend/src/components/rs-settings.ts", '"hybrid_master",', "setting load/save entry"),
    Hook("frontend/src/components/rs-settings.ts", "<rs-settings-hybrid", "category rendered"),
    Hook("frontend/src/components/rs-settings.ts", 'case "hybrid": {', "category summary"),
    Hook(
        "frontend/src/components/rs-settings.ts", "setHybridSettings(settings.hybrid_master)", "room pages see changes"
    ),
    Hook("frontend/src/components/rs-device-section.ts", "loadHybridWritten(this.hass)", "room devices: load"),
    Hook(
        "frontend/src/components/rs-device-section.ts",
        "if (hybridWrittenEntities().has(id)) return false;",
        "room devices: not offered",
    ),
    Hook("frontend/src/components/rs-device-section.ts", '"hybrid.room_devices_note"', "room devices: note"),
    Hook("frontend/src/components/rs-analytics.ts", "<rs-analytics-hybrid", "Analytics card"),
    Hook("frontend/src/types/index.ts", "hybrid_master?: Partial<HybridMasterSettings>;", "settings type"),
    Hook("frontend/src/utils/localize.ts", 'import nl from "../locales/nl.json";', "Dutch texts"),
    Hook("frontend/src/locales/en.json", '"settings.hybrid_title"', "English texts"),
    # --- security fixes in upstream files (reported upstream as well) -----------------------
    Hook(
        "custom_components/roommind/websocket_api.py",
        "is_own=lambda eid: _is_roommind_entity(hass, eid),",
        "RoomMind's own entities refused by registry, also when renamed",
    ),
    Hook("frontend/src/utils/chart-builder.ts", "export const escapeHtml", "tooltip escapes entity text"),
    Hook("frontend/src/utils/chart-builder.ts", "escapeHtml(ctx.priceUnit)", "price unit escaped in the tooltip"),
    Hook("frontend/src/utils/chart-builder.ts", "escapeHtml(p.seriesName)", "series name escaped in the tooltip"),
)

# Fork-owned files: must exist, upstream never touches them.
FORK_FILES: tuple[str, ...] = (
    "custom_components/roommind/hybrid_master/__init__.py",
    "custom_components/roommind/hybrid_master/schema.py",
    "custom_components/roommind/hybrid_master/websocket.py",
    "custom_components/roommind/hybrid_master/conflicts.py",
    "custom_components/roommind/hybrid_master/persistence.py",
    "custom_components/roommind/hybrid_master/circulation.py",
    "custom_components/roommind/hybrid_master/heat_source.py",
    "custom_components/roommind/hybrid_master/room_demand.py",
    "custom_components/roommind/hybrid_master/write_guard.py",
    "custom_components/roommind/hybrid_master/radiators.py",
    "custom_components/roommind/hybrid_master/insights.py",
    "frontend/src/utils/hybrid-insights.ts",
    "frontend/src/utils/hybrid-insights.test.ts",
    "custom_components/roommind/hybrid_master/sensor.py",
    "frontend/src/components/analytics/rs-analytics-hybrid.ts",
    "frontend/src/utils/hybrid-analytics.ts",
    "frontend/src/components/settings/rs-settings-hybrid.ts",
    "frontend/src/utils/hybrid-master.ts",
    "frontend/src/locales/nl.json",
    "frontend/src/utils/panel-path.ts",
    "frontend/src/utils/chart-tooltip-escape.test.ts",
    "tests/_fork_domain.py",
    "docs/fork.md",
)


def _check_domain_and_version(problems: list[str]) -> str:
    """manifest.json and const.py agree on domain and version (VERSION busts the JS cache)."""
    manifest = json.loads((COMPONENT / "manifest.json").read_text(encoding="utf-8"))
    const = (COMPONENT / "const.py").read_text(encoding="utf-8")
    domain = str(manifest.get("domain", ""))
    const_domain = re.search(r'^DOMAIN = "([^"]+)"', const, re.MULTILINE)
    const_version = re.search(r'^VERSION = "([^"]+)"', const, re.MULTILINE)
    if not const_domain or const_domain.group(1) != domain:
        found = const_domain.group(1) if const_domain else None
        problems.append(f"domain mismatch: const.py DOMAIN {found!r} != manifest.json {domain!r}")
    if not const_version or const_version.group(1) != manifest.get("version"):
        found = const_version.group(1) if const_version else None
        problems.append(f"version mismatch: const.py VERSION {found!r} != manifest.json {manifest.get('version')!r}")
    return domain


# A literal panel path in frontend code (e.g. "/roommind/settings"); use utils/panel-path.ts.
_PANEL_LITERAL = re.compile(r"[\"'`]/roommind(?:_hybrid)?(?=[/\"'`$])")


def _check_hardcoded_names(domain: str, problems: list[str]) -> None:
    """No fixed panel paths in the frontend, no fork domain repeated outside its two files."""
    for path in sorted((ROOT / "frontend" / "src").rglob("*.ts")):
        rel = path.relative_to(ROOT).as_posix()
        if rel.endswith((".test.ts", "utils/panel-path.ts")):
            continue
        for no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if _PANEL_LITERAL.search(line):
                problems.append(f"{rel}:{no}: fixed panel path, use panelUrl()/panelBaseFromHass()")
    if domain == "roommind":
        return
    for base in ("custom_components", "frontend/src"):
        for path in sorted((ROOT / base).rglob("*")):
            if path.suffix not in {".py", ".ts", ".json"} or "node_modules" in path.parts:
                continue
            rel = path.relative_to(ROOT).as_posix()
            if rel in DOMAIN_FILES or rel.endswith(".test.ts"):
                continue
            if domain in path.read_text(encoding="utf-8"):
                problems.append(f"{rel}: repeats the domain {domain!r}, derive it from DOMAIN instead")


def _check_conflict_markers(problems: list[str]) -> None:
    """Leftover merge markers in any file this script knows about."""
    paths = {h.path for h in HOOKS} | set(FORK_FILES)
    for rel in sorted(paths):
        path = ROOT / rel
        if path.is_file() and re.search(r"^(<<<<<<<|>>>>>>>) ", path.read_text(encoding="utf-8"), re.MULTILINE):
            problems.append(f"{rel}: unresolved merge conflict markers")


def main() -> int:
    problems: list[str] = []
    for rel in FORK_FILES:
        if not (ROOT / rel).is_file():
            problems.append(f"{rel}: fork file missing")
    for hook in HOOKS:
        path = ROOT / hook.path
        if not path.is_file():
            problems.append(f"{hook.path}: file missing ({hook.why})")
        elif hook.needle not in path.read_text(encoding="utf-8"):
            problems.append(f"{hook.path}: hook missing ({hook.why}): {hook.needle}")
    domain = _check_domain_and_version(problems)
    _check_hardcoded_names(domain, problems)
    _check_conflict_markers(problems)

    if problems:
        print(f"Fork hook check FAILED ({len(problems)} problem(s)):")
        for p in problems:
            print(f"  - {p}")
        print("See docs/fork.md, section 'Touch points'.")
        return 1
    print(
        f"Fork hook check OK: domain {domain!r}, {len(HOOKS)} hooks, {len(FORK_FILES)} fork files, "
        "versions aligned, no fixed names."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
