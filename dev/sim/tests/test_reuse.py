"""A finished run stands for later code that differs only where the run never went."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import run_isolated

from roommind_sim import cli, reuse
from roommind_sim.instance import Instance

ROOM = """
'''Module.'''
LIMIT = 21

def decide(temp):
    '''Heat?'''
    return temp < LIMIT

def never(temp):
    return temp

class Manager:
    def act(self):
        return [self.step(x) for x in (1, 2)]

    def step(self, x):
        def inner():
            return x
        return inner()

class Mixin:
    def extra(self):
        return 1

class Entity(Mixin, ClimateEntity):
    def shown(self):
        return 1
"""
CALLED = {"room.py::<module>", "room.py::decide", "room.py::Manager.act"}


@pytest.fixture
def src(tmp_path: Path) -> Path:
    folder = tmp_path / "custom_components" / "roommind"
    (folder / "managers").mkdir(parents=True)
    (folder / "frontend").mkdir()
    (folder / "room.py").write_text(ROOM)
    (folder / "managers" / "unused.py").write_text("X = 1\n")
    (folder / "manifest.json").write_text("{}")
    return folder


def _effect(src: Path, old: str, new: str, file: str = "room.py") -> str | None:
    before = reuse.fingerprint(src)
    path = src / file
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new, 1))
    return reuse.first_effect(before, reuse.fingerprint(src), CALLED)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("'''Heat?'''", "'''Does the room need heat?'''"),
        ("return temp < LIMIT", "# strictly below\n    return temp < LIMIT"),
        ("    return temp\n", "    return temp + 1\n"),
        ("def never(temp):", "def never(temp, extra=0):"),
        ("return x\n", "return x + 1\n"),
        ("class Manager:\n", "class Manager:\n    def fresh(self):\n        return 0\n\n"),
        ("class Manager:\n", "def _helper():\n    return 0\n\nclass Manager:\n"),
    ],
)
def test_a_change_the_run_never_reaches_keeps_its_result(src: Path, old: str, new: str) -> None:
    assert _effect(src, old, new) is None


@pytest.mark.parametrize(
    ("old", "new", "where"),
    [
        ("LIMIT = 21", "LIMIT = 22", "room.py (module level)"),
        ("temp < LIMIT", "temp <= LIMIT", "room.py decide"),
        ("(1, 2)", "(1, 3)", "room.py Manager.act"),
        # Registered at import, whether the run calls it or not
        ("def never(temp):", "@callback\ndef never(temp):", "room.py never"),
        ("def never(temp):", "async def never(temp):", "room.py never"),
        # Home Assistant looks these up by name
        ("class Manager:\n", "async def async_unload_entry():\n    return 0\n\nclass Manager:\n", "async_unload_entry"),
        ("    def shown", "    def available(self):\n        return False\n\n    def shown", "Entity.available"),
        ("class Manager:\n", "class Manager:\n    size = 3\n", "room.py (module level)"),
        ("class Mixin:\n", "class Mixin:\n    def available(self):\n        return False\n\n", "Mixin.available"),
        ("class Manager:\n", "@register\ndef _fresh():\n    return 0\n\nclass Manager:\n", "room.py _fresh"),
        ("class Manager:\n", "def setup_platform():\n    return 0\n\nclass Manager:\n", "setup_platform"),
        ("def never(temp):", "def never(temp=limit()):", "room.py never"),
        # Code that ran may still hand it on as a callback
        ("def never(temp):\n    return temp\n", "", "room.py never"),
    ],
)
def test_a_change_the_run_could_notice_needs_a_new_one(src: Path, old: str, new: str, where: str) -> None:
    effect = _effect(src, old, new)
    assert effect is not None and where in effect


def test_files_count_when_the_run_or_home_assistant_reads_them(src: Path) -> None:
    before = reuse.fingerprint(src)
    (src / "frontend" / "panel.js").write_text("x")
    (src / "managers" / "unused.py").write_text("X = 2\n")
    (src / "managers" / "added.py").write_text("X = 2\n")
    assert reuse.first_effect(before, reuse.fingerprint(src), CALLED) is None
    (src / "button.py").write_text("")
    assert reuse.first_effect(before, reuse.fingerprint(src), CALLED) == "button.py"
    (src / "button.py").unlink()
    (src / "manifest.json").write_text('{"version": "2"}')
    assert reuse.first_effect(before, reuse.fingerprint(src), CALLED) == "manifest.json"


def test_property_getter_and_setter_both_count(src: Path) -> None:
    pair = "class P:\n    @property\n    def v(self):\n        return 1\n\n    @v.setter\n    def v(self, x):\n        self.x = x\n"
    (src / "room.py").write_text(pair)
    for old, new in (("return 1", "return 2"), ("self.x = x", "self.y = x")):
        (src / "room.py").write_text(pair)
        before = reuse.fingerprint(src)
        (src / "room.py").write_text(pair.replace(old, new))
        called = {"room.py::<module>", "room.py::P.v"}
        assert reuse.first_effect(before, reuse.fingerprint(src), called) == "room.py P.v"


def test_nested_code_counts_for_its_outermost_function() -> None:
    entered = {
        ("/x/config/custom_components/roommind/room.py", "Manager.step.<locals>.inner"),
        ("/x/config/custom_components/roommind/managers/a.py", "<module>"),
        ("/x/homeassistant/core.py", "callback"),
    }
    assert reuse.called_names(entered) == {"room.py::Manager.step", "managers/a.py::<module>"}


def test_key_ignores_what_only_the_evaluation_reads(tmp_path: Path) -> None:
    csv = tmp_path / "weather.csv"
    csv.write_text("1")
    scenario = {"name": "a", "seed": 1, "weather": {"csv": str(csv)}, "expect": []}
    key = reuse.run_key(scenario, "2026.10.0", tmp_path, False)
    assert reuse.run_key(scenario | {"expect": [{"check": "x"}], "refs": [1]}, "2026.10.0", tmp_path, False) == key
    others = [
        reuse.run_key(scenario | {"seed": 2}, "2026.10.0", tmp_path, False),
        reuse.run_key(scenario, "2026.11.0", tmp_path, False),
        reuse.run_key(scenario, "2026.10.0", tmp_path, True),
    ]
    csv.write_text("2")
    others.append(reuse.run_key(scenario, "2026.10.0", tmp_path, False))
    assert key not in others and len(set(others)) == 4


def test_a_change_taken_back_during_the_run_leaves_a_trace(src: Path) -> None:
    before = reuse.stamp(src, {})
    assert reuse.stamp(src, {}) == before
    (src / "frontend" / "panel.js").write_text("x")
    assert reuse.stamp(src, {}) == before
    text = (src / "room.py").read_text()
    (src / "room.py").write_text("half writ(")
    (src / "room.py").write_text(text)
    assert reuse.stamp(src, {}) != before


def test_a_run_with_an_irreproducible_restart_is_never_reused(src: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ROOMMIND_SIM_HOME", str(tmp_path / "home"))
    called = "\n".join([*CALLED, reuse.NOT_REPRODUCIBLE])
    run = _finished_run(tmp_path / "home", "20260101-000000-scn", "k", reuse.fingerprint(src), called)
    assert not (run / reuse.RECORD_FILE).exists()


def test_only_a_run_whose_clock_reached_the_end_counts_as_complete(tmp_path: Path) -> None:
    inst = Instance("run", tmp_path)
    inst.create_dirs()
    for mono, complete in ((90.0, False), (100.0, True)):
        (inst.state_dir / "clock.json").write_text(json.dumps({"mono": mono}))
        assert cli._reached_end(inst, SimpleNamespace(duration=100.0)) is complete


def _finished_run(home: Path, name: str, key: str, code: dict, called: str) -> Path:
    run = home / "runs" / name
    for part in ("timeline", "state", "config"):
        (run / part).mkdir(parents=True)
    (run / "timeline" / "events.jsonl.gz").write_bytes(b"events")
    (run / "state" / reuse.CALLED_FILE).write_text(called)
    (run / "meta.json").write_text(json.dumps({"finished": 1, "reuse_key": key}))
    reuse.write_record(run, key, code)
    return run


def test_find_takes_the_newest_match_and_names_what_changed(src: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ROOMMIND_SIM_HOME", str(tmp_path / "home"))
    home = tmp_path / "home"
    code = reuse.fingerprint(src)
    assert reuse.find("scn", "k", code) == (None, "no earlier run of this setup")
    called = "\n".join(sorted(CALLED))
    _finished_run(home, "20260101-000000-scn", "k", code, called)
    newest = _finished_run(home, "20260102-000000-scn", "k", code, called)
    _finished_run(home, "20260103-000000-scn", "other", code, called)
    assert reuse.find("scn", "k", code) == (newest, "")
    (src / "room.py").write_text(ROOM.replace("temp < LIMIT", "temp <= LIMIT"))
    found, why = reuse.find("scn", "k", reuse.fingerprint(src))
    assert found is None and why == "changed since 20260102-000000-scn: room.py decide"


def test_a_run_without_a_list_of_entered_code_is_never_reused(src: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ROOMMIND_SIM_HOME", str(tmp_path / "home"))
    code = reuse.fingerprint(src)
    run = _finished_run(tmp_path / "home", "20260101-000000-scn", "k", code, "")
    assert not (run / reuse.RECORD_FILE).exists()
    assert reuse.find("scn", "k", code)[0] is None


def test_an_adopted_run_shares_the_timeline_and_can_be_reused_itself(src: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ROOMMIND_SIM_HOME", str(tmp_path / "home"))
    code = reuse.fingerprint(src)
    old = _finished_run(tmp_path / "home", "20260101-000000-scn", "k", code, "\n".join(CALLED))
    new = tmp_path / "home" / "runs" / "20260102-000000-scn"
    new.mkdir()
    reuse.adopt(old, new, "k", code)
    assert (new / "timeline" / "events.jsonl.gz").stat().st_nlink == 2
    assert reuse.find("scn", "k", code)[0] == new
    assert cli._dir_size(old.parent) < cli._dir_size(old) + cli._dir_size(new)


def test_housekeeping_keeps_the_newest_run_of_a_setup_longer(src: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ROOMMIND_SIM_HOME", str(tmp_path / "home"))
    code = reuse.fingerprint(src)
    home = tmp_path / "home"
    runs = [_finished_run(home, f"2026010{i}-000000-scn", "k", code, "room.py::decide") for i in (1, 2)]
    outdated = _finished_run(home, "20260101-000000-other", "k2", code, "room.py::decide")
    day = 86400
    for run, age in ((runs[0], 5), (runs[1], 4), (outdated, 31)):
        os.utime(run, (time.time() - age * day,) * 2)
    cli.housekeeping()
    assert [r.exists() for r in (*runs, outdated)] == [False, True, False]


def test_every_code_object_entered_is_recorded() -> None:
    code = """
        from roommind_sim.boot import _record_entered
        entered = _record_entered()
        def f(): return (lambda: 1)()
        async def g(): return f()
        import asyncio
        for _ in range(3): asyncio.run(g())
        print({"f", "f.<locals>.<lambda>", "g"} <= {q for file, q in frozenset(entered) if file == "<string>"})
    """
    res = run_isolated(code)
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "True"


def test_profile_writes_where_the_time_goes(tmp_path: Path) -> None:
    out = tmp_path / "profile.txt"
    code = (
        "from roommind_sim.boot import _profiled\n"
        "def busy():\n    return sum(i * i for i in range(6_000_000)) and 7\n"
        "raise SystemExit(_profiled(busy))"
    )
    env = dict(os.environ, ROOMMIND_SIM_PROFILE=str(out), PYTHONPATH=str(Path(__file__).resolve().parents[1]))
    assert subprocess.run([sys.executable, "-c", code], env=env, check=False).returncode == 7
    text = out.read_text()
    assert "with callees" in text and "busy" in text
