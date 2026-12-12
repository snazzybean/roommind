"""Evaluate a finished run: metrics, default invariants, scenario expectations, report."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from ..scenario.timespec import format_offset, parse_at
from .invariants import DEFAULT_INVARIANTS, INVARIANTS
from .load import RunData, load_run
from .metrics import compute_metrics


def unexpected_passes(results: list[dict[str, Any]], partial: bool = False) -> list[str]:
    """Labels of expectations marked as known failure that passed.

    Not for a run cut short by ``run --until``: it cannot show that a known failure is gone.
    """
    if partial:
        return []
    return [r["label"] for r in results if r["passed"] and r.get("known")]


def evaluate_run(run_dir: Path, write_report: bool = True) -> dict[str, Any]:
    run = load_run(run_dir)
    metrics = compute_metrics(run)
    results = []
    for exp in run.scenario.expect:
        result = _evaluate(run, metrics, exp)
        # Scoped per expectation: a new regression elsewhere in the scenario still fails.
        if exp.get("known_failure"):
            result["known"] = exp["known_failure"]
        results.append(result)
    explicit = {e.get("invariant") for e in run.scenario.expect}
    warnings = []
    for name in DEFAULT_INVARIANTS:
        if name in explicit:
            continue
        found = INVARIANTS[name](run)
        if found:
            warnings.append({"invariant": name, "violations": [v.as_dict() for v in found[:10]], "count": len(found)})
    broken = _broken(run)
    if broken:
        results.insert(0, {"label": "run sanity", "passed": False, "detail": broken})
    for r in results:
        if not r["passed"] and r.get("known"):
            r["known_failure"] = r["known"]
    failed = [r for r in results if not r["passed"] and not r.get("known_failure")]
    xfailed = [r for r in results if not r["passed"] and r.get("known_failure")]
    xpassed = unexpected_passes(results, partial=bool(run.meta.get("partial")))
    summary = {
        "scenario": run.scenario.name,
        "refs": run.scenario.refs,
        "simulated_s": run.end - run.start,
        "metrics": metrics,
        "expectations": results,
        "warnings": warnings,
        "passed": not failed,
        "xfailed": len(xfailed),
        "unexpected_pass": xpassed,
        "partial": run.meta.get("partial"),
        "lines": _lines(metrics, warnings),
        "real_seconds": run.meta.get("real_seconds"),
        "source": run.meta.get("source"),
    }
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=2, default=str))
    if write_report:
        from .report import write_report as _write

        _write(run, summary)
    return summary


def _broken(run: RunData) -> str | None:
    """A run that never controlled anything must not pass silently."""
    code = run.meta.get("exit_code")
    if code not in (None, 0):
        return f"HA exited with code {code}"
    failed = next((e for e in run.events if e.get("type") == "ha" and e.get("what") == "provision_failed"), None)
    if failed:
        return f"RoomMind rejected the scenario config: {failed.get('error')}"
    if not any(e.get("type") == "ha" and e.get("what") == "provisioned" for e in run.events):
        return "RoomMind was never provisioned (see logs/home-assistant.log)"
    if not run.observer:
        return "no RoomMind state observed"
    expected = (run.end - run.start) / max(run.scenario.sample_interval, 1)
    if len(run.samples) < 0.9 * expected:
        return f"only {len(run.samples)} of ~{expected:.0f} samples"
    return None


def _evaluate(run: RunData, metrics: dict[str, Any], exp: dict[str, Any]) -> dict[str, Any]:
    if "invariant" in exp:
        name = exp["invariant"]
        if name not in INVARIANTS:
            return {
                "label": f"invariant {name}",
                "passed": False,
                "detail": f"unknown invariant (known: {', '.join(INVARIANTS)})",
            }
        args = {k: v for k, v in exp.items() if k not in ("invariant", "label", "known_failure")}
        found = INVARIANTS[name](run, **args)
        detail = (
            "ok" if not found else f"{len(found)} violation(s), first at {_rel(run, found[0].t)}: {found[0].detail}"
        )
        return {
            "label": exp.get("label", f"invariant {name}"),
            "passed": not found,
            "detail": detail,
            "violations": [v.as_dict() for v in found[:50]],
        }
    if "metric" in exp:
        return _metric(run, metrics, exp)
    return _check(run, exp)


def _metric_scope(metrics: dict[str, Any], group: str, exp: dict[str, Any], room: str) -> tuple[dict, str] | None:
    """The metrics a group/room or group/entity expectation reads, and its label suffix."""
    if group in ("comfort", "room"):
        return metrics["rooms"].get(room, {}), f"[{room}]"
    if group == "model":
        return metrics["model"].get(room, {}), f"[{room}]"
    if group == "device":
        return metrics["devices"].get(exp.get("entity_id", ""), {}), f"[{exp.get('entity_id')}]"
    if group == "cover":
        return metrics.get("covers", {}).get(exp.get("entity_id", ""), {}), f"[{exp.get('entity_id')}]"
    if group in ("appliance", "sensor", "notification"):
        return metrics.get(f"{group}s", {}).get(exp.get("entity_id", ""), {}), f"[{exp.get('entity_id')}]"
    return None


def _metric(run: RunData, metrics: dict[str, Any], exp: dict[str, Any]) -> dict[str, Any]:
    """A metric against min/max; with ``vs_room`` the ratio of the room's value to that room's."""
    group, _, key = exp["metric"].partition(".")
    label = exp.get("label", exp["metric"])
    found = _metric_scope(metrics, group, exp, exp.get("room", ""))
    if found is None:
        return {"label": label, "passed": False, "detail": f"unknown metric group {group!r}"}
    scope, suffix = found
    label += suffix
    value = scope.get(key)
    if value is None:
        return {
            "label": label,
            "passed": False,
            "detail": f"no value for {key!r} (available: {', '.join(sorted(scope))})",
        }
    if "vs_room" in exp:
        other_scope, _ = _metric_scope(metrics, group, exp, exp["vs_room"]) or ({}, "")
        other = other_scope.get(key)
        label += f" vs {exp['vs_room']}"
        if not other:
            return {"label": label, "passed": False, "detail": f"no value for {key!r} in {exp['vs_room']}"}
        value = round(value / other, 3)
    ok = True
    bounds = []
    if "max" in exp:
        ok &= value <= exp["max"]
        bounds.append(f"<= {exp['max']}")
    if "min" in exp:
        ok &= value >= exp["min"]
        bounds.append(f">= {exp['min']}")
    return {
        "label": label,
        "passed": bool(ok),
        "detail": f"{value} (expected {' and '.join(bounds) or 'a value'})",
        "value": value,
    }


class _Obj(SimpleNamespace):
    def __getattr__(self, name: str) -> Any:  # missing fields read as None instead of raising
        return None


def _ns(data: Any) -> Any:
    if isinstance(data, dict):
        return _Obj(**{k: _ns(v) for k, v in data.items()})
    return data


def _check(run: RunData, exp: dict[str, Any]) -> dict[str, Any]:
    expr = exp["check"]
    label = exp.get("label", f"check {expr}")
    at = parse_at(exp.get("at", run.end - run.start), run.start, run.scenario.location.time_zone)
    t = run.start + at
    obs = run.observer_at(t) or {"rooms": {}}
    sample = run.sample_at(t) or {"rooms": {}, "devices": {}, "outdoor": {}}
    env = {
        "room": _ns(obs["rooms"]),
        # the rooms' live state at another time, e.g. at('+1d06h').bad.n_observations
        "at": lambda when: _ns(
            (run.observer_at(run.start + parse_at(when, run.start, run.scenario.location.time_zone)) or {}).get(
                "rooms", {}
            )
        ),
        "world": _ns(sample),
        "dev": lambda eid: _ns(sample["devices"].get(eid) or {}),
        "cover": lambda eid: _ns(sample.get("covers", {}).get(eid) or {}),
        # ground truth of a fan/dehumidifier/humidifier and the reported value of a solar sensor
        "appliance": lambda eid: _ns(sample.get("appliances", {}).get(eid) or {}),
        "sensor": lambda eid: sample.get("solar_sensors", {}).get(eid),
        "rh": lambda area: sample["rooms"][area]["rh"],
        # HA state of a helper or fan (observer ``states``), None if not recorded
        "state": (obs.get("states") or {}).get,
        "true_temp": lambda area: sample["rooms"][area]["t_air"],
        "outdoor": _ns(sample.get("outdoor") or {}),
        "true": True,
        "false": False,
        "null": None,
        "abs": abs,
        "min": min,
        "max": max,
        "round": round,
    }
    try:
        ok = bool(eval(expr, {"__builtins__": {}}, env))  # noqa: S307 - expressions come from our own scenario files
        detail = "ok" if ok else f"false at {_rel(run, t)}"
    except Exception as err:  # noqa: BLE001
        ok, detail = False, f"error: {err}"
    return {"label": f"{label} @ {_rel(run, t)}", "passed": ok, "detail": detail}


def _rel(run: RunData, t: float) -> str:
    return format_offset(t - run.start)


def _lines(metrics: dict[str, Any], warnings: list[dict[str, Any]]) -> list[str]:
    lines = []
    for area, m in metrics["rooms"].items():
        lines.append(
            f"room {area}: {m['temp_min']}..{m['temp_max']} °C, under {m['undershoot_kh']} Kh, over heat+0.5 {m['heat_overshoot_kh']} Kh (+{m['heat_coast_kh']} Kh coasting after setback), over cool {m['overshoot_kh']} Kh, in band {m['in_band_pct']}%"
            + (f", pred MAE {m['prediction_mae_30m']} K" if m.get("prediction_mae_30m") is not None else "")
        )
    for eid, m in metrics["devices"].items():
        lines.append(
            f"device {eid}: {m['commands']} cmds ({m['commands_per_hour']}/h, {m['redundant_commands']} no-op, {m['rejected_commands']} rejected), "
            f"{m['device_starts']} starts, active {m['active_h']} h, {m['electric_kwh']} kWh el"
            + (f", valve {m['valve_travel_per_day']} strokes/day" if m.get("valve_travel_per_day") is not None else "")
            + (f", {m['valve_commands_per_hour']} valve cmds/h" if m.get("valve_commands_per_hour") is not None else "")
        )
    for eid, m in metrics.get("covers", {}).items():
        lines.append(
            f"cover {eid}: {m['commands']} cmds (max {m['max_commands_per_day']}/day, first move from "
            f"{m['earliest_first_move_h']} h), shaded {m['shaded_h']} h at {m['mean_shaded_position']} % "
            f"({m['shaded_while_heating_h']} h while heating), "
            f"{m['sunny_days_unshaded']} of {m['sunny_days']} sunny days unshaded"
        )
    for eid, m in metrics.get("appliances", {}).items():
        lines.append(
            f"appliance {eid}: {m['commands']} cmds, {m['manual_switches']} by hand, on {m['on_h']} h, "
            f"{m['starts']} starts, running {m['run_h']} h, {m['electric_kwh']} kWh el, "
            f"moisture -{m['moisture_removed_kg']} / +{m['moisture_added_kg']} kg"
        )
    for eid, m in metrics.get("sensors", {}).items():
        lines.append(
            f"solar sensor {eid}: max {m['max']}, mean {m['mean']} over {m['sun_h']} h, saturated {m['saturated_h']} h"
        )
    for area, m in metrics["model"].items():
        if m["learned_alpha_per_h"] is not None:
            lines.append(
                f"model {area}: alpha learned {m['learned_alpha_per_h']} vs lumped truth {m['truth_alpha_per_h']} 1/h, "
                f"beta_s learned {m['learned_beta_s']} vs truth {m['truth_beta_s']} K/h per kW/m² ({m['n_updates']} updates)"
            )
            for key in sorted(k for k in m if k.startswith("power_") and k.endswith("_gain")):
                name = key.removesuffix("_gain")
                state = "used" if m.get(f"{name}_active") else "no effect" if m.get(f"{name}_no_effect") else "learning"
                lines.append(
                    f"model {area}: {name.removeprefix('power_')} gain {m[key]} vs truth {m.get(f'{name}_truth')} "
                    f"K/h per kW, {state}"
                )
            for side in ("h", "c"):
                if m.get(f"truth_beta_{side}") is not None:
                    lines.append(
                        f"model {area}: beta_{side} learned {m[f'learned_beta_{side}']} vs truth "
                        f"{m[f'truth_beta_{side}']} K/h while running (ratio {m[f'beta_{side}_ratio']})"
                    )
    for w in warnings:
        lines.append(f"WARNING {w['invariant']}: {w['count']}x, e.g. {w['violations'][0]['detail']}")
    return lines
