"""Root pytest bootstrap ensuring offline HA/voluptuous stubs are discoverable when absent."""
from __future__ import annotations

import ast
import importlib.util
from pathlib import Path
import sys

_STUBS = str(Path(__file__).resolve().parent / "ha" / "stubs")
if (
    importlib.util.find_spec("homeassistant") is None
    or importlib.util.find_spec("voluptuous") is None
) and _STUBS not in sys.path:
    sys.path.insert(0, _STUBS)

_HAS_HYPOTHESIS = importlib.util.find_spec("hypothesis") is not None


def pytest_ignore_collect(collection_path: Path, config: object) -> bool | None:
    if (
        _HAS_HYPOTHESIS
        or collection_path.suffix != ".py"
        or not collection_path.name.startswith("test_")
    ):
        return None
    try:
        src = collection_path.read_text(encoding="utf-8")
    except OSError:
        return None
    if "hypothesis" not in src:
        return None
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return None
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("hypothesis"):
            return True
        if isinstance(node, ast.Import) and any(
            alias.name.startswith("hypothesis") for alias in node.names
        ):
            return True
    return None
