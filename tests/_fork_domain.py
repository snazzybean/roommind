"""Fork extension: run upstream's test suite with ``DOMAIN = "roommind"``.

Upstream's tests write the domain as a literal ``"roommind"`` (``hass.data["roommind"]``,
``frontend_url_path == "roommind"``, ...), while the fork sets ``DOMAIN = "roommind_hybrid"``.
Rather than editing dozens of upstream test files (a merge conflict on every upstream sync),
``const`` is loaded here once with its domain set to the upstream value, before anything else
imports the integration. Production code is unchanged; the fork's own domain configuration is
checked by ``scripts/check_fork_hooks.py``.

Imported first thing by ``tests/conftest.py``.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

TEST_DOMAIN = "roommind"
_CONST = "custom_components.roommind.const"

if _CONST not in sys.modules:
    _path = Path(__file__).resolve().parent.parent / "custom_components" / "roommind" / "const.py"
    _spec = importlib.util.spec_from_file_location(_CONST, _path)
    if _spec is None or _spec.loader is None:
        raise ImportError(f"Cannot load {_path}")
    _module = importlib.util.module_from_spec(_spec)
    sys.modules[_CONST] = _module
    _spec.loader.exec_module(_module)
    _module.DOMAIN = TEST_DOMAIN
elif sys.modules[_CONST].DOMAIN != TEST_DOMAIN:
    raise RuntimeError("custom_components.roommind was imported before tests/_fork_domain.py")
