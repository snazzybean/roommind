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
FORK_DOMAIN = "roommind_hybrid"


@dataclass(frozen=True)
class Hook:
    """One required piece of text in one upstream file."""

    path: str
    needle: str
    why: str


HOOKS: tuple[Hook, ...] = (
    # --- identity: lets the fork run beside upstream RoomMind -------------------------------
    Hook("custom_components/roommind/const.py", f'DOMAIN = "{FORK_DOMAIN}"', "fork domain"),
    Hook("custom_components/roommind/__init__.py", f"/{FORK_DOMAIN}/roommind-panel.js", "panel URL"),
    Hook("custom_components/roommind/__init__.py", f"/{FORK_DOMAIN}/roommind-card.js", "card URL"),
    Hook("custom_components/roommind/__init__.py", f'frontend_url_path="{FORK_DOMAIN}"', "panel path"),
    Hook("frontend/src/roommind-panel.ts", f'"/{FORK_DOMAIN}"', "panel base path"),
    # --- backend hooks ----------------------------------------------------------------------
    Hook(
        "custom_components/roommind/coordinator.py",
        "from .hybrid_master import HybridMasterConfig, HybridMasterManager",
        "coordinator import",
    ),
    Hook(
        "custom_components/roommind/coordinator.py",
        "self._hybrid_master = HybridMasterManager(hass)",
        "manager created",
    ),
    Hook(
        "custom_components/roommind/coordinator.py",
        "self._hybrid_master.async_evaluate_and_apply(",
        "evaluated every cycle",
    ),
    Hook(
        "custom_components/roommind/websocket_api.py",
        'vol.Optional("hybrid_master"): dict',
        "settings/save accepts hybrid_master",
    ),
    Hook(
        "custom_components/roommind/websocket_api.py",
        'normalize_hybrid_master_settings(changes["hybrid_master"])',
        "hybrid_master validated before save",
    ),
    Hook(
        "custom_components/roommind/websocket_api.py",
        "async_register_hybrid_master_commands(hass)",
        "status command registered",
    ),
    # --- frontend hooks ---------------------------------------------------------------------
    Hook("frontend/src/components/settings/settings-categories.ts", 'id: "hybrid"', "settings category"),
    Hook("frontend/src/components/rs-settings.ts", 'import "./settings/rs-settings-hybrid";', "component import"),
    Hook("frontend/src/components/rs-settings.ts", '"hybrid_master",', "setting load/save entry"),
    Hook("frontend/src/components/rs-settings.ts", "<rs-settings-hybrid", "category rendered"),
    Hook("frontend/src/components/rs-settings.ts", 'case "hybrid": {', "category summary"),
    Hook("frontend/src/types/index.ts", "hybrid_master?: Partial<HybridMasterSettings>;", "settings type"),
    Hook("frontend/src/utils/localize.ts", 'import nl from "../locales/nl.json";', "Dutch texts"),
    Hook("frontend/src/locales/en.json", '"settings.hybrid_title"', "English texts"),
)

# Fork-owned files: must exist, upstream never touches them.
FORK_FILES: tuple[str, ...] = (
    "custom_components/roommind/hybrid_master/__init__.py",
    "custom_components/roommind/hybrid_master/schema.py",
    "custom_components/roommind/hybrid_master/websocket.py",
    "frontend/src/components/settings/rs-settings-hybrid.ts",
    "frontend/src/utils/hybrid-master.ts",
    "frontend/src/locales/nl.json",
    "docs/fork.md",
)


def _check_versions(problems: list[str]) -> None:
    """manifest.json and const.py must agree on domain and version (VERSION busts the JS cache)."""
    manifest = json.loads((COMPONENT / "manifest.json").read_text(encoding="utf-8"))
    const = (COMPONENT / "const.py").read_text(encoding="utf-8")
    match = re.search(r'^VERSION = "([^"]+)"', const, re.MULTILINE)
    if manifest.get("domain") != FORK_DOMAIN:
        problems.append(f"manifest.json: domain is {manifest.get('domain')!r}, expected {FORK_DOMAIN!r}")
    if not match:
        problems.append("const.py: VERSION not found")
    elif match.group(1) != manifest.get("version"):
        problems.append(
            f"version mismatch: const.py VERSION {match.group(1)!r} != manifest.json {manifest.get('version')!r}"
        )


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
    _check_versions(problems)
    _check_conflict_markers(problems)

    if problems:
        print(f"Fork hook check FAILED ({len(problems)} problem(s)):")
        for p in problems:
            print(f"  - {p}")
        print("See docs/fork.md, section 'Touch points'.")
        return 1
    print(f"Fork hook check OK: {len(HOOKS)} hooks, {len(FORK_FILES)} fork files, versions aligned.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
