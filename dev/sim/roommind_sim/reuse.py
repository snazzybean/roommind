"""Reuse a finished run instead of simulating the same thing again.

Runs are deterministic: the same scenario, simulator and HA version with the same RoomMind code
give the same timeline. Code that a run never called cannot have changed it either, so a run also
stands for later code as long as only functions it never called differ. Every run records which
RoomMind functions it entered (``boot``) and what the code looked like (``fingerprint``).

Comments, docstrings and line numbers do not count as a change. Everything that is executed at
import (constants, schemas, class bodies, decorators) counts for every run that imported the file.
"""

from __future__ import annotations

import ast
import gzip
import hashlib
import json
import os
import shutil
from collections.abc import Set
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .paths import SIM_ROOT, sim_home

# Entry of the list of entered code that keeps a run from being reused
NOT_REPRODUCIBLE = "!not reproducible"
RECORD_FILE = "reuse.json.gz"
CALLED_FILE = "called.txt"
PACKAGE = "custom_components/roommind/"
# Parts of a scenario that only matter for the evaluation, which is done again for a reused run
_EVALUATION_ONLY = ("expect", "known_failure", "description", "refs", "tags", "title", "abstract")
# Simulator code that only reads finished runs or drives live instances
_NOT_IN_A_RUN = ("analysis", "importer", "cli.py", "ui.py", "wsclient.py", "reuse.py")
_PLAIN_DECORATORS = frozenset(("property", "staticmethod", "classmethod", "callback", "lru_cache", "cached_property"))
_PLAIN_BASES = frozenset(("object", "ABC", "Protocol", "NamedTuple", "TypedDict", "Enum", "StrEnum", "IntEnum"))


def _digest(*parts: str | bytes) -> str:
    h = hashlib.sha256()
    for part in parts:
        data = part.encode() if isinstance(part, str) else part
        h.update(len(data).to_bytes(8, "big") + data)
    return h.hexdigest()[:16]


# --- what a run depends on besides RoomMind ------------------------------------------------


def run_key(scenario: dict[str, Any], ha_version: str, venv: Path, recorder: bool) -> str:
    """Everything but the RoomMind code: resolved scenario with its data files, simulator, HA and its packages."""
    data = {k: v for k, v in scenario.items() if k not in _EVALUATION_ONLY}
    # Resolved: a uv update swaps the interpreter behind an unchanged link
    packages = [str((venv / "bin" / "python").resolve())]
    packages += sorted(p.name for p in venv.glob("lib/python*/site-packages/*.dist-info"))
    return _digest(
        json.dumps(data, sort_keys=True, default=str),
        *(_file_digest(path) for path in _data_files(scenario)),
        _simulator_digest(),
        ha_version,
        *packages,
        str(recorder),
    )


def _data_files(scenario: dict[str, Any]) -> list[Path]:
    seed = scenario.get("seed_data") or {}
    files = [Path(p) for p in ((scenario.get("weather") or {}).get("csv"), seed.get("thermal_data")) if p]
    if seed.get("history_dir"):
        files += sorted(Path(seed["history_dir"]).glob("*.csv"))
    return files


def _file_digest(path: Path) -> str:
    return _digest(path.name, path.read_bytes())


def _simulator_files() -> list[Path]:
    files = [p for folder in ("roommind_sim", "ha_component", "profiles") for p in (SIM_ROOT / folder).rglob("*")]
    skipped = {"__pycache__", *_NOT_IN_A_RUN}
    return sorted(p for p in files if p.is_file() and not skipped & set(p.relative_to(SIM_ROOT).parts))


def _simulator_digest() -> str:
    parts = []
    for path in _simulator_files():
        content = _module(path)["import"] if path.suffix == ".py" else _file_digest(path)
        parts += [str(path.relative_to(SIM_ROOT)), content]
    return _digest(*parts)


def _source_files(src: Path) -> list[Path]:
    # The panel bundle never runs in the HA process
    skipped = {"__pycache__", "frontend"}
    return sorted(p for p in src.rglob("*") if p.is_file() and not skipped & set(p.relative_to(src).parts))


def stamp(src: Path, scenario: dict[str, Any]) -> str:
    """Changes with every write to a file a run reads, even one that is taken back before the run ends."""
    parts = []
    for path in (*_source_files(src), *_simulator_files(), *_data_files(scenario)):
        try:
            stat = path.stat()
        except FileNotFoundError:
            continue
        parts.append(f"{path} {stat.st_mtime_ns} {stat.st_size}")
    return _digest(*parts)


# --- RoomMind code -------------------------------------------------------------------------


@dataclass
class _Splitter(ast.NodeTransformer):
    """Takes the functions out of a module: what is left runs at import."""

    scope: list[str] = field(default_factory=list)
    open_classes: Set[str] = frozenset()
    functions: dict[str, dict[str, Any]] = field(default_factory=dict)

    def visit_ClassDef(self, node: ast.ClassDef) -> ast.AST:
        self.scope.append(node.name)
        self.generic_visit(node)
        self.scope.pop()
        return node

    def _function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        name = ".".join([*self.scope, node.name])
        # Decorators and computed defaults run at import
        defaults = [d for d in (*node.args.defaults, *node.args.kw_defaults) if d and not isinstance(d, ast.Constant)]
        kind = _digest(type(node).__name__, *(ast.dump(d) for d in (*node.decorator_list, *defaults)))
        body = _digest(ast.dump(node.args), *(ast.dump(stmt) for stmt in node.body))
        # Added, these take effect without a call from RoomMind's code: HA finds them by name, or they register
        hook = (
            bool(set(self.scope) & self.open_classes)
            or node.name.startswith(("async_", "setup", "__"))
            or any(_base_name(d) not in _PLAIN_DECORATORS for d in node.decorator_list)
        )
        earlier = self.functions.get(name)
        if earlier:  # property getter and setter, overloads
            kind, body, hook = _digest(earlier["kind"], kind), _digest(earlier["body"], body), hook or earlier["hook"]
        self.functions[name] = {"kind": kind, "body": body, "hook": hook}

    visit_FunctionDef = _function
    visit_AsyncFunctionDef = _function


def _base_name(node: ast.expr) -> str:
    while isinstance(node, ast.Subscript | ast.Call):
        node = node.value if isinstance(node, ast.Subscript) else node.func
    return node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", "?")


def _strip_docstrings(tree: ast.AST) -> None:
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            first = node.body[0] if node.body else None
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                node.body = node.body[1:]


def _open_classes(files: list[Path]) -> set[str]:
    """Classes whose methods somebody outside RoomMind may call by name: derived from others, or mixed into such a class."""
    bases: dict[str, set[str]] = {}
    for path in files:
        for node in ast.walk(ast.parse(path.read_bytes())):
            if isinstance(node, ast.ClassDef):
                bases.setdefault(node.name, set()).update({_base_name(b) for b in node.bases} - _PLAIN_BASES)
    found = {name for name, own in bases.items() if own}
    while mixed_in := {b for name in found for b in bases.get(name, ()) if b in bases} - found:
        found |= mixed_in
    return found


def _module(path: Path, split: bool = False, open_classes: Set[str] = frozenset()) -> dict[str, Any]:
    tree = ast.parse(path.read_bytes())
    _strip_docstrings(tree)
    splitter = _Splitter(open_classes=open_classes)
    if split:
        tree = splitter.visit(tree)
    return {"import": _digest(ast.dump(tree)), "functions": splitter.functions}


def fingerprint(src: Path) -> dict[str, Any]:
    """RoomMind's code in *src* by file: digest of what runs at import, and of every function."""
    files = _source_files(src)
    open_classes = _open_classes([p for p in files if p.suffix == ".py"])
    out: dict[str, Any] = {}
    for path in files:
        code = path.suffix == ".py"
        out[str(path.relative_to(src))] = (
            _module(path, split=True, open_classes=open_classes) if code else {"data": _file_digest(path)}
        )
    return out


def first_effect(old: dict[str, Any], new: dict[str, Any], called: set[str]) -> str | None:
    """The first difference between two fingerprints that a run entering *called* could notice, None if there is none.

    A changed function that was never entered stays unentered: up to its first call both runs are the same.
    """
    for rel in sorted(old.keys() | new.keys()):
        a, b = old.get(rel), new.get(rel)
        if a == b:
            continue
        if a is None or b is None:
            # HA looks for platforms and diagnostics by file name; a module in a subpackage needs an import
            if a is None and rel.endswith(".py") and "/" in rel:
                continue
            if a is not None and rel.endswith(".py") and f"{rel}::<module>" not in called:
                continue
            return rel
        if "data" in a or "data" in b:
            return rel
        if f"{rel}::<module>" not in called:
            continue
        if a["import"] != b["import"]:
            return f"{rel} (module level)"
        for name in sorted(a["functions"].keys() | b["functions"].keys()):
            f, g = a["functions"].get(name), b["functions"].get(name)
            if f == g:
                continue
            if f"{rel}::{name}" in called:
                return f"{rel} {name}"
            # A removed function may still be handed on by code that ran
            if g is None or (g["hook"] if f is None else f["kind"] != g["kind"]):
                return f"{rel} {name}"
    return None


# --- records in the run directories ---------------------------------------------------------


def read_called(run_dir: Path) -> set[str]:
    path = run_dir / "state" / CALLED_FILE
    return set(path.read_text().split("\n")) - {""} if path.is_file() else set()


def write_record(run_dir: Path, key: str, code: dict[str, Any]) -> None:
    """Make a finished run available for reuse."""
    called = read_called(run_dir)
    if not called or NOT_REPRODUCIBLE in called:
        return
    record = {"key": key, "code": code, "called": sorted(called)}
    (run_dir / RECORD_FILE).write_bytes(gzip.compress(json.dumps(record).encode(), compresslevel=6))


def _record(run_dir: Path) -> dict[str, Any] | None:
    try:
        return json.loads(gzip.decompress((run_dir / RECORD_FILE).read_bytes()))
    except (OSError, EOFError, ValueError):
        return None  # none, or housekeeping of a parallel run just removed it


def find(scenario: str, key: str, code: dict[str, Any]) -> tuple[Path | None, str]:
    """(run to reuse, why not). The reason names what the newest run of the same setup would notice."""
    reason = "no earlier run of this setup"
    for run_dir in sorted((sim_home() / "runs").glob(f"*-{scenario}*"), reverse=True):
        record = _record(run_dir)
        if record is None or record["key"] != key:
            continue
        effect = first_effect(record["code"], code, set(record["called"]))
        if effect is None:
            return run_dir, ""
        if reason.startswith("no earlier"):
            reason = f"changed since {run_dir.name}: {effect}"
    return None, reason


def adopt(old: Path, new: Path, key: str, code: dict[str, Any]) -> None:
    """Give the run directory *new* the result of *old*. Timelines are shared by hard link, they are never rewritten."""
    for part in ("timeline", "state", "config", "logs"):
        copy = os.link if part == "timeline" else shutil.copy2
        if (old / part).is_dir():
            shutil.copytree(old / part, new / part, symlinks=True, dirs_exist_ok=True, copy_function=copy)
    if (old / "token").is_file():
        shutil.copy2(old / "token", new / "token")
    write_record(new, key, code)


def called_names(entered: Set[tuple[str, str]]) -> set[str]:
    """``file::function`` of the RoomMind code in *entered*; nested code counts for its outermost function."""
    names = set()
    for filename, qualname in entered:
        _, found, rel = filename.partition(PACKAGE)
        if found:
            names.add(f"{rel}::{qualname.split('.<locals>')[0]}")
    return names
