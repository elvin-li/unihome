"""Root pytest bootstrap ensuring offline HA/voluptuous stubs are discoverable when absent."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys

_STUBS = str(Path(__file__).resolve().parent / "ha" / "stubs")
if (
    importlib.util.find_spec("homeassistant") is None
    or importlib.util.find_spec("voluptuous") is None
) and _STUBS not in sys.path:
    sys.path.insert(0, _STUBS)
