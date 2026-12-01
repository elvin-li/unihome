#!/usr/bin/env python3
"""Vendor hass-xiaomi-miot's legacy miio -> MIoT maps (Apache-2.0) as JSON data.

Usage::

    python scripts/port_miot_miio2miot.py <hass-xiaomi-miot clone> > third_party/miot/miio2miot.json

The source is a Python dict literal. It is read with ``ast`` (never imported or executed).
Values that are code (callbacks) become ``{"__code__": "<source text>"}`` so the data keeps
its shape; UniHome ignores them. Jinja templates stay as plain strings.
"""
from __future__ import annotations

import ast
import json
import sys
from pathlib import Path
from typing import Any


def _value(node: ast.AST, src: str) -> Any:
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Dict):
        out = {}
        for k, v in zip(node.keys, node.values):
            key = _value(k, src) if k is not None else "**"
            out[str(key) if not isinstance(key, str) else key] = _value(v, src)
        return out
    if isinstance(node, (ast.List, ast.Tuple)):
        return [_value(x, src) for x in node.elts]
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub) and isinstance(node.operand, ast.Constant):
        return -node.operand.value
    return {"__code__": ast.get_source_segment(src, node)}


def main(clone: Path) -> dict[str, Any]:
    path = clone / "custom_components" / "xiaomi_miot" / "core" / "miio2miot_specs.py"
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "MIIO_TO_MIOT_SPECS" for t in node.targets):
            data = _value(node.value, src)
            break
    else:
        raise SystemExit("MIIO_TO_MIOT_SPECS not found")
    return {"source": "al-one/hass-xiaomi-miot core/miio2miot_specs.py (Apache-2.0), see third_party/miot/NOTICE.md",
            "models": data}


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    json.dump(main(Path(sys.argv[1])), sys.stdout, ensure_ascii=False, indent=1)
    sys.stdout.write("\n")
