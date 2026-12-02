"""Ensure the bundled pure-Python ``unihome`` package is importable when installed via zip."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path


def ensure_core_importable() -> bool:
    """Add ``custom_components/unihome/_lib`` to ``sys.path`` if ``unihome`` is not installed."""
    if importlib.util.find_spec("unihome") is not None:
        return True
    vendor = Path(__file__).resolve().parent / "_lib"
    if (vendor / "unihome" / "__init__.py").is_file():
        s = str(vendor)
        if s not in sys.path:
            sys.path.insert(0, s)
        return True
    return False
