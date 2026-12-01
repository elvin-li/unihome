"""Ensure tests/xh_import can run standalone with Home Assistant test stubs."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for p in (str(ROOT / "tests" / "ha" / "stubs"), str(ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from tests.ha.conftest import harness, hass, spec_loader  # noqa: E402,F401
