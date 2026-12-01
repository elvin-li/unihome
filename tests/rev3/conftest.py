"""Ensure tests/rev3 can run standalone with the Home Assistant test stubs."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for p in (str(ROOT / "tests" / "ha" / "stubs"), str(ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)
