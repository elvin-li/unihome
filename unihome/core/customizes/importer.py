"""Convert hass-xiaomi-miot ``device_customizes.py`` into UniHome's data file.

Usage::

    python -m unihome.core.customizes.importer <path/to/device_customizes.py> \
        [--out unihome/core/customizes/data/miot_customizes.json] [--sha <upstream sha>]

The upstream file is Apache-2.0 (see ``third_party/miot/NOTICE.md``). It is
*parsed* with :mod:`ast`, never imported or executed, so a hostile or changed
upstream file cannot run code here. Only literal data is read: dicts, lists,
strings, numbers, booleans, and module level constants that are themselves
literal (``CHUNK_1``, ``ENERGY_KWH``...). Converter classes are kept by name.

Output layout (JSON)::

    {
      "meta":   {"source", "license", "sha", "models", "entities", ...},
      "models": {"<model or glob>": {<model wide options>}},
      "entities": {"<model or glob>": {"<prop name or glob>": {<entity options>}}},
      "global_converters": [...]
    }

Upstream key ``model:prop`` becomes ``entities[model][prop]``. A model that is
listed twice upstream is merged here (later keys win) instead of replaced.
"""
from __future__ import annotations

import contextlib
import json
import os
import stat
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from unihome.core.customizes.store import _clone

if TYPE_CHECKING:
    import ast

SOURCE = "al-one/hass-xiaomi-miot"
SOURCE_PATH = "custom_components/xiaomi_miot/core/device_customizes.py"
LICENSE = "Apache-2.0"

# upstream keys that hold a comma separated list of names
LIST_KEYS = frozenset({
    "sensor_properties", "switch_properties", "select_properties", "number_properties",
    "binary_sensor_properties", "button_properties", "text_properties", "time_properties",
    "scanner_properties", "number_select_properties",
    "button_actions", "select_actions", "text_actions",
    "sensor_attributes", "binary_sensor_attributes", "select_attributes",
    "exclude_miot_services", "exclude_miot_properties",
    "with_properties", "configuration_entities", "diagnostic_entities",
    "open_texts", "close_texts",
    "target_position_props", "miio_properties",
})

# upstream typos / alternate spellings -> canonical key
KEY_ALIASES = {
    "slectt_properties": "select_properties",
    "select_action": "select_actions",
    "target_position_properties": "target_position_props",
}


class _Unsupported(Exception):
    pass


class _Eval:
    """Tiny literal evaluator with named constants."""

    def __init__(self, consts: dict[str, Any]) -> None:
        self.consts = consts

    def ev(self, node: ast.AST) -> Any:
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Dict):
            out: dict[Any, Any] = {}
            for k, v in zip(node.keys, node.values):
                if k is None:  # {**other}
                    spread = self.ev(v)
                    if not isinstance(spread, dict):
                        raise _Unsupported("spread of non-dict")
                    out.update(spread)
                else:
                    out[self.ev(k)] = self.ev(v)
            return out
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            return [self.ev(e) for e in node.elts]
        if isinstance(node, ast.Name):
            if node.id in self.consts:
                return _clone(self.consts[node.id])
            if node.id[:1].isupper():
                return node.id  # converter class kept by name
            raise _Unsupported(f"name {node.id}")
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            return -self.ev(node.operand)
        if isinstance(node, ast.BinOp):
            a, b = self.ev(node.left), self.ev(node.right)
            if isinstance(node.op, ast.Add) and isinstance(a, (str, list)) and type(a) is type(b):
                return a + b
            nums = (int, float)
            if isinstance(a, nums) and isinstance(b, nums) and not isinstance(a, bool) and not isinstance(b, bool):
                if isinstance(node.op, ast.Mult):
                    return a * b
                if isinstance(node.op, ast.Div) and b:
                    return a / b
                if isinstance(node.op, ast.Add):
                    return a + b
                if isinstance(node.op, ast.Sub):
                    return a - b
            raise _Unsupported("BinOp")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            return node.func.id  # converter class instance by name
        raise _Unsupported(type(node).__name__)


def _split(value: Any) -> list[str]:
    if isinstance(value, str):
        return [p.strip() for p in value.split(",") if p.strip()]
    if isinstance(value, (list, tuple)):
        return [str(p).strip() for p in value if str(p).strip()]
    return []


def _norm_opts(opts: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in opts.items():
        k = KEY_ALIASES.get(k, k)
        if k in LIST_KEYS:
            names = _split(v)
            if k in out:
                names = list(dict.fromkeys([*out[k], *names]))
            out[k] = names
        elif k == "chunk_coordinators" and isinstance(v, list):
            out[k] = [
                {"interval": c.get("interval"), "props": _split(c.get("props"))}
                for c in v if isinstance(c, dict)
            ]
        else:
            out[k] = v
    return out


def _jsonable(v: Any) -> Any:
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [_jsonable(x) for x in v]
    return v


def _convert_global(items: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not isinstance(items, list):
        return out
    for it in items:
        if not isinstance(it, dict):
            continue
        entry: dict[str, Any] = {"services": _split(it.get("services"))}
        if isinstance(it.get("class"), str):
            entry["class"] = it["class"]
        if isinstance(it.get("kwargs"), dict):
            kw = dict(it["kwargs"])
            if "main_props" in kw:
                kw["main_props"] = _split(kw["main_props"])
            entry["kwargs"] = kw
        convs = []
        for c in it.get("converters") or []:
            if not isinstance(c, dict):
                continue
            cc = dict(c)
            cc["props"] = _split(cc.get("props"))
            convs.append(cc)
        if convs:
            entry["converters"] = convs
        out.append(_jsonable(entry))
    return out


def convert_source(source: str, sha: str = "") -> dict[str, Any]:
    """Parse the text of ``device_customizes.py`` and return the data document."""
    import ast as _ast

    globals()["ast"] = _ast
    tree = _ast.parse(source)
    consts: dict[str, Any] = {}
    table: ast.Dict | None = None
    global_node: ast.AST | None = None
    skipped: list[str] = []
    ev = _Eval(consts)
    for node in tree.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        tgt = node.targets[0]
        if not isinstance(tgt, ast.Name):
            continue
        if tgt.id == "DEVICE_CUSTOMIZES" and isinstance(node.value, ast.Dict):
            table = node.value
        elif tgt.id == "GLOBAL_CONVERTERS":
            global_node = node.value
        elif tgt.id.isupper():
            with contextlib.suppress(_Unsupported):
                consts[tgt.id] = ev.ev(node.value)
    if table is None:
        raise ValueError("DEVICE_CUSTOMIZES not found")

    models: dict[str, dict[str, Any]] = {}
    entities: dict[str, dict[str, dict[str, Any]]] = {}
    duplicates = 0
    for k, v in zip(table.keys, table.values):
        if k is None or not isinstance(k, ast.Constant) or not isinstance(k.value, str):
            skipped.append("non-literal key")
            continue
        key = k.value
        try:
            opts = ev.ev(v)
        except _Unsupported as exc:
            skipped.append(f"{key}: {exc}")
            continue
        if not isinstance(opts, dict):
            skipped.append(f"{key}: not a dict")
            continue
        opts = _norm_opts(opts)
        model, sep, ent = key.partition(":")
        if sep:
            slot = entities.setdefault(model, {})
            if ent in slot:
                duplicates += 1
            slot.setdefault(ent, {}).update(opts)
        else:
            if model in models:
                duplicates += 1
            models.setdefault(model, {}).update(opts)

    glob: list[dict[str, Any]] = []
    if global_node is not None:
        try:
            glob = _convert_global(ev.ev(global_node))
        except _Unsupported as exc:
            skipped.append(f"GLOBAL_CONVERTERS: {exc}")

    all_models = set(models) | set(entities)
    return {
        "meta": {
            "source": SOURCE,
            "source_path": SOURCE_PATH,
            "license": LICENSE,
            "sha": sha,
            "models": len(all_models),
            "model_options": len(models),
            "entity_options": sum(len(v) for v in entities.values()),
            "global_converters": len(glob),
            "merged_duplicates": duplicates,
            "skipped": skipped,
        },
        "models": dict(sorted(models.items())),
        "entities": {m: dict(sorted(e.items())) for m, e in sorted(entities.items())},
        "global_converters": glob,
    }


def dump(doc: dict[str, Any]) -> str:
    """Compact, deterministic JSON with sorted keys."""
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("source", type=Path, help="upstream device_customizes.py")
    ap.add_argument("--out", type=Path, default=Path(__file__).with_name("data") / "miot_customizes.json")
    ap.add_argument("--sha", default="", help="upstream commit the file was taken from")
    args = ap.parse_args(argv)
    doc = convert_source(args.source.read_text(encoding="utf-8"), args.sha)
    payload = dump(doc).encode("utf-8")
    out_path = args.out
    try:
        st = out_path.lstat()
    except FileNotFoundError:
        st = None
    if not (
        st is not None
        and stat.S_ISREG(st.st_mode)
        and st.st_size == len(payload)
        and out_path.read_bytes() == payload
    ):
        out_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=f".{out_path.name}-", suffix=".tmp", dir=str(out_path.parent))
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(payload)
            with contextlib.suppress(OSError):
                os.chmod(tmp_name, 0o644)
            os.replace(tmp_name, out_path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
            raise
    m = doc["meta"]
    print(f"{m['models']} models, {m['entity_options']} entity options, "
          f"{m['global_converters']} global converters, {len(m['skipped'])} skipped -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
