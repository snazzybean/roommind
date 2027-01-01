"""Czech and Slovak catalogs cover the current English keys and placeholders."""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "frontend" / "src" / "locales"
BACKEND = ROOT / "custom_components" / "roommind"
PLACEHOLDER = re.compile(r"\{[^{}]+\}")
COMMON_KEYS = {
    "notification_not_configured",
    "notification_outdoor_unavailable_title",
    "notification_outdoor_unavailable_message",
    "notification_mold_risk_title",
    "notification_mold_risk_critical_title",
    "notification_mold_risk_message",
    "notification_mold_prevention_title",
    "notification_mold_prevention_message",
}


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _leaves(data: dict, prefix: str = "") -> dict[str, str]:
    out: dict[str, str] = {}
    for key, value in data.items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            out.update(_leaves(value, path))
        else:
            out[path] = value
    return out


def test_frontend_catalogs_match_english_keys_and_placeholders():
    english = _load(FRONTEND / "en.json")
    for language in ("cs", "sk"):
        catalog = _load(FRONTEND / f"{language}.json")
        assert set(catalog) == set(english)
        for key, text in english.items():
            assert set(PLACEHOLDER.findall(catalog[key])) == set(PLACEHOLDER.findall(text)), key


def test_backend_catalogs_match_english_and_keep_common_flat():
    english = _leaves(_load(BACKEND / "translations" / "en.json"))
    strings = _load(BACKEND / "strings.json")
    assert set(strings["common"]) == COMMON_KEYS
    assert all(isinstance(value, str) for value in strings["common"].values())
    for language in ("cs", "sk"):
        catalog = _load(BACKEND / "translations" / f"{language}.json")
        assert set(catalog["common"]) == COMMON_KEYS
        assert all(isinstance(value, str) for value in catalog["common"].values())
        leaves = _leaves(catalog)
        assert set(leaves) == set(english)
        for key, text in english.items():
            assert set(PLACEHOLDER.findall(leaves[key])) == set(PLACEHOLDER.findall(text)), key
