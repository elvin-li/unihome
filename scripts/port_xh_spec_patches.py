#!/usr/bin/env python3
"""Turn the facts in ha_xiaomi_home's spec fix files into UniHome's spec patch format.

Usage (needs PyYAML for the two YAML inputs; it is not a runtime dependency)::

    PYTHONPATH=<dir with yaml> python scripts/port_xh_spec_patches.py <xh clone> \
        > unihome/core/customizes/data/spec_patches.json

Only facts are carried over: urns, iids, formats, units, access lists, value lists and ranges,
and value fixes. xh's Python ``expr`` strings are never evaluated at run time; the handful of
shapes it uses are turned into our structured ``transform`` here, and any other shape stops the
port so a person looks at it.
"""
from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path
from typing import Any

def transform_of(expr: str) -> dict[str, Any]:
    e = expr.strip()
    m = re.fullmatch(r"(\{.*\})\.get\(\s*src_value\s*,\s*src_value\s*\)", e)
    if m:
        return {"map": ast.literal_eval(m.group(1))}
    m = re.fullmatch(r"\(\s*src_value\s*!=\s*(-?\d+)\s*\)", e)
    if m:
        return {"not_equal": int(m.group(1))}
    m = re.fullmatch(r"\(\s*(-?\d+)\s*-\s*src_value\s*\)", e)
    if m:
        return {"mul": -1, "add": int(m.group(1))}
    m = re.fullmatch(r"(round\()?\(?src_value((?:\s*[*/]\s*[0-9.]+)*)\)?(?:\s*,\s*(\d+))?\)?", e.replace(" ", ""))
    if m:
        mul, div = 1.0, 1.0
        for op, num in re.findall(r"([*/])([0-9.]+)", m.group(2) or ""):
            if op == "*":
                mul *= float(num)
            else:
                div *= float(num)
        t: dict[str, Any] = {}
        if mul != 1:
            t["mul"] = int(mul) if mul.is_integer() else mul
        if div != 1:
            t["div"] = int(div) if div.is_integer() else div
        if m.group(1):
            t["round"] = int(m.group(3) or 0)
        if t:
            return t
    raise SystemExit(f"unknown expr shape, port it by hand: {expr!r}")


def modify_fields(raw: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in raw.items():
        if k == "unit":
            out["unit"] = None if v in ("none", "", None) else str(v)
        elif k == "value-range":
            out["value_range"] = list(v)
        elif k == "value-list":
            out["value_list"] = [{"value": x["value"], "description": str(x.get("description", ""))} for x in v]
        elif k == "expr":
            out["transform"] = transform_of(str(v))
        elif k in ("name", "format", "access", "icon"):
            out[k] = v
        else:
            raise SystemExit(f"unknown modify field {k!r}")
    return out


def main(xh: Path) -> dict[str, Any]:
    import yaml

    specs = xh / "custom_components" / "xiaomi_home" / "miot" / "specs"
    filt = yaml.safe_load((specs / "spec_filter.yaml").read_text(encoding="utf-8")) or {}
    mod = yaml.safe_load((specs / "spec_modify.yaml").read_text(encoding="utf-8")) or {}
    add = json.loads((specs / "spec_add.json").read_text(encoding="utf-8"))

    patches: dict[str, Any] = {}

    def entry(urn: str) -> dict[str, Any]:
        e = patches.setdefault(urn, {})
        if isinstance(e, str):
            raise SystemExit(f"{urn} is both an alias and a patch")
        return e

    for urn, rules in filt.items():
        drop: list[str] = []
        for kind, tag in (("services", "s"), ("properties", "p"), ("events", "e"), ("actions", "a")):
            for sel in (rules or {}).get(kind) or ():
                drop.append(f"{tag}:{sel}")
        if drop:
            entry(urn)["drop"] = drop
    for urn, rules in mod.items():
        if isinstance(rules, str):
            patches[urn] = rules
            continue
        m = {}
        for key, fields in rules.items():
            if not key.startswith("prop."):
                raise SystemExit(f"unknown modify key {key!r}")
            m["p:" + key[5:]] = modify_fields(fields)
        entry(urn)["modify"] = m
    for urn, services in add.items():
        if isinstance(services, str):
            if urn in patches:
                raise SystemExit(f"{urn}: alias clashes with another patch")
            patches[urn] = services
            continue
        entry(urn)["add"] = services
    return {
        "format": "unihome-spec-patch",
        "version": 1,
        "source": "facts from XiaoMi/ha_xiaomi_home v0.5.0 specs/ (spec_filter, spec_modify, spec_add)",
        "patches": dict(sorted(patches.items())),
    }


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    json.dump(main(Path(sys.argv[1])), sys.stdout, ensure_ascii=False, indent=1, sort_keys=False)
    sys.stdout.write("\n")
