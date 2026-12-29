"""Extract a JSON device catalog from the vendored XG3 ``devices.py`` (UniHome original code).

The vendored upstream file (``upstream/core/devices.py``, MIT, see ``NOTICE.md``) is never
imported: it needs zigpy and XG3's runtime. This module reads it with :mod:`ast`, resolves the
constant names from the vendored ``converters/const.py`` and writes a plain-data catalog::

    .venv/bin/python third_party/xg3/catalog.py            # rewrite the shipped JSON
    .venv/bin/python third_party/xg3/catalog.py --check    # exit 1 if the JSON is stale

The JSON lands in ``unihome/transports/gateway_root/converters/data/xg3_devices.json.gz`` so it
ships inside the ``unihome`` package. UniHome's own interpreters
(:mod:`unihome.transports.gateway_root.converters.catalog`, :mod:`unihome.ble.catalog`) read it.

Value encoding in the JSON:

* a dict literal with non-string keys (``MapConv(map={0: "off"})``) -> ``{"$map": [[k, v], ...]}``
* a name that is not a known constant -> ``{"$name": "NAME"}``
"""
from __future__ import annotations

import argparse
import ast
import gzip
import json
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
UPSTREAM = HERE / "upstream" / "core"
DEVICES_PY = UPSTREAM / "devices.py"
CONST_PY = UPSTREAM / "converters" / "const.py"
OUT = ROOT / "unihome" / "transports" / "gateway_root" / "converters" / "data" / "xg3_devices.json.gz"

UPSTREAM_REPO = "AlexxIT/XiaomiGateway3"
UPSTREAM_PATH = "custom_components/xiaomi_gateway3/core/devices.py"
UPSTREAM_COMMIT = "9d98b3a4058fcc7fd6f8c53a0ff6be185361e035"

# section label <- first words of the comment that precedes each ``DEVICES (+)= [...]``
SECTIONS: tuple[tuple[str, str], ...] = (
    ("Gateways", "gateway"),
    ("Zigbee (lumi spec)", "zigbee_lumi"),
    ("Zigbee (miot)", "zigbee_miot"),
    ("relays and switches", "zigbee_relay"),
    ("3rd party zigbee", "zigbee_3rd"),
    ("Xiaomi BLE MiBeacon only", "ble"),
    ("Xiaomi BLE MiBeacon2", "ble_miot"),
    ("Mesh groups", "mesh_group"),
    ("Mesh", "mesh"),
    ("Matter", "matter"),
)
META_KEYS = {"spec", "ttl", "support", "default"}


class _Unresolved(Exception):
    pass


def _consts(path: Path) -> dict[str, Any]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out: dict[str, Any] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            try:
                out[node.targets[0].id] = _value(node.value, out)
            except _Unresolved:
                continue
    return out


def _value(node: ast.AST, names: dict[str, Any]) -> Any:
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        if node.id in names:
            return names[node.id]
        if node.id in ("True", "False", "None"):
            return {"True": True, "False": False, "None": None}[node.id]
        return {"$name": node.id}
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return [_value(e, names) for e in node.elts]
    if isinstance(node, ast.Dict):
        keys = [_value(k, names) if k is not None else None for k in node.keys]
        vals = [_value(v, names) for v in node.values]
        if all(isinstance(k, str) for k in keys):
            return dict(zip(keys, vals))
        return {"$map": [[k, v] for k, v in zip(keys, vals)]}
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        v = _value(node.operand, names)
        if isinstance(v, (int, float)):
            return -v if isinstance(node.op, ast.USub) else v
    if isinstance(node, ast.BinOp):
        a, b = _value(node.left, names), _value(node.right, names)
        if isinstance(a, (int, float)) and isinstance(b, (int, float)):
            ops = {ast.Add: lambda: a + b, ast.Sub: lambda: a - b, ast.Mult: lambda: a * b,
                   ast.LShift: lambda: a << b, ast.BitOr: lambda: a | b, ast.Div: lambda: a / b}
            fn = ops.get(type(node.op))
            if fn is not None:
                return fn()
    raise _Unresolved(ast.dump(node)[:80])


def _conv(node: ast.AST, names: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
        return None
    pos = [_value(a, names) for a in node.args]
    out: dict[str, Any] = {"conv": node.func.id, "attr": pos[0] if pos else None}
    if len(pos) > 1:
        out["domain"] = pos[1]
    params: dict[str, Any] = {}
    for kw in node.keywords:
        if kw.arg is None:
            continue
        v = _value(kw.value, names)
        if kw.arg == "mi":
            out["mi"] = v
        elif kw.arg == "domain":
            out["domain"] = v
        elif kw.arg == "entity":
            out["entity"] = v
        else:
            params[kw.arg] = v
    if params:
        out["params"] = params
    return out


def _spec_elts(node: ast.AST, specs: dict[str, list[ast.AST]]) -> list[ast.AST]:
    """Converter nodes of a ``spec`` value: a list, ``(name := [...])`` or ``name + [...]``."""
    if isinstance(node, ast.NamedExpr) and isinstance(node.target, ast.Name):
        elts = _spec_elts(node.value, specs)
        specs[node.target.id] = elts
        return elts
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _spec_elts(node.left, specs) + _spec_elts(node.right, specs)
    if isinstance(node, ast.Name):
        if node.id not in specs:
            raise _Unresolved(f"spec name {node.id}")
        return list(specs[node.id])
    return list(getattr(node, "elts", []))


def _section(comments: list[tuple[int, str]], lineno: int) -> str:
    text = ""
    for ln, c in comments:
        if ln >= lineno:
            break
        for prefix, _ in SECTIONS:
            if c.startswith(prefix):
                text = c
    for prefix, label in SECTIONS:
        if text.startswith(prefix):
            return label
    return "other"


def _kind(section: str, model: Any) -> str:
    if isinstance(model, int):
        return {"ble": "ble", "ble_miot": "ble", "mesh": "mesh", "mesh_group": "mesh_group"}.get(section, "ble")
    if section == "gateway":
        return "gateway"
    if section == "matter":
        return "matter"
    return "zigbee"


def extract(devices_py: Path = DEVICES_PY, const_py: Path = CONST_PY) -> dict[str, Any]:
    src = devices_py.read_text(encoding="utf-8")
    names = _consts(const_py)
    comments = [(i + 1, line[2:].strip()) for i, line in enumerate(src.splitlines()) if line.startswith("# ")]
    tree = ast.parse(src)
    devices: list[dict[str, Any]] = []
    specs: dict[str, list[ast.AST]] = {}
    for stmt in tree.body:
        target = None
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
            target, value = stmt.targets[0], stmt.value
        elif isinstance(stmt, ast.AugAssign):
            target, value = stmt.target, stmt.value
        if not (isinstance(target, ast.Name) and target.id == "DEVICES" and isinstance(value, ast.List)):
            continue
        section = _section(comments, stmt.lineno)
        for item in value.elts:
            if not isinstance(item, ast.Dict):
                continue
            entry: dict[str, Any] = {"section": section, "models": [], "spec": []}
            for k, v in zip(item.keys, item.values):
                key = _value(k, names) if k is not None else None
                if key == "spec":
                    for c in _spec_elts(v, specs):
                        conv = _conv(c, names)
                        if conv is not None:
                            entry["spec"].append(conv)
                elif isinstance(key, str) and key in META_KEYS:
                    entry[key] = _value(v, names)
                elif isinstance(key, (str, int)):
                    info = _value(v, names)
                    info = info if isinstance(info, list) else []
                    info = (info + [None, None, None])
                    entry["models"].append({
                        "model": key, "kind": _kind(section, key),
                        "brand": info[0], "name": info[1], "market": info[2],
                        "alias": [a for a in info[3:] if isinstance(a, str)],
                    })
            devices.append(entry)
    return {
        "meta": {
            "source": UPSTREAM_REPO, "path": UPSTREAM_PATH, "commit": UPSTREAM_COMMIT,
            "license": "MIT, Copyright (c) 2020 AlexxIT; see third_party/xg3/LICENSE.md",
            "generator": "third_party/xg3/catalog.py",
        },
        "devices": devices,
    }


def _trim_tail(arr: list[Any], empties: tuple[Any, ...] = (None, [], {})) -> list[Any]:
    out = list(arr)
    while out and out[-1] in empties:
        out.pop()
    return out


def render(doc: dict[str, Any]) -> str:
    convs: list[list[Any]] = []
    conv_idx: dict[str, int] = {}
    devices: list[list[Any]] = []
    for entry in doc.get("devices") or []:
        ms = [
            _trim_tail([
                m["model"], m.get("kind") or "", m.get("brand"),
                m.get("name"), m.get("market"), m.get("alias") or [],
            ])
            for m in entry.get("models") or []
        ]
        cids: list[int] = []
        for c in entry.get("spec") or []:
            row = _trim_tail([
                c["conv"], c.get("attr") or "", c.get("domain"),
                c.get("mi"), c.get("params") or {}, c.get("entity") or {},
            ])
            key = json.dumps(row, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
            idx = conv_idx.get(key)
            if idx is None:
                idx = len(convs)
                conv_idx[key] = idx
                convs.append(row)
            cids.append(idx)
        ext = {k: entry[k] for k in ("ttl", "support", "default") if k in entry}
        devices.append(_trim_tail([entry.get("section") or "", ms, cids, ext]))
    compact = {"meta": doc.get("meta") or {}, "v": 2, "convs": convs, "devices": devices}
    return json.dumps(compact, ensure_ascii=False, separators=(",", ":"))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="exit 1 when the shipped JSON is stale")
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args(argv)
    text = render(extract())
    if args.check:
        if args.out.suffix == ".gz":
            same = args.out.exists() and gzip.decompress(args.out.read_bytes()).decode("utf-8") == text
        else:
            same = args.out.exists() and args.out.read_text(encoding="utf-8") == text
        print("up to date" if same else f"stale: {args.out}")
        return 0 if same else 1
    args.out.parent.mkdir(parents=True, exist_ok=True)
    if args.out.suffix == ".gz":
        args.out.write_bytes(gzip.compress(text.encode("utf-8"), compresslevel=9, mtime=0))
    else:
        args.out.write_text(text, encoding="utf-8")
    doc = json.loads(text)
    devs = doc["devices"]
    n = sum(len(d[1] if isinstance(d, list) else d["models"]) for d in devs)
    print(f"{len(devs)} entries, {n} models -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
