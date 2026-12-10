#!/usr/bin/env python3
"""UniHome unified spec normalization table builder and schema validator.

Validates, audits, and canonically formats ``unihome/core/customizes/data/spec_patches.json``
(or any custom user override file following ``unihome-spec-patch`` v1).

Usage::

    python scripts/port_xh_spec_patches.py --validate
    python scripts/port_xh_spec_patches.py --normalize --write
    python scripts/port_xh_spec_patches.py --summary
"""
from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from unihome.core.customizes.spec_patch import (  # noqa: E402
    SHIPPED,
    SpecPatches,
    normalize_document,
    validate,
)

DEFAULT_SOURCE = "unihome unified spec normalization table"


def validate_document(doc: Mapping[str, Any]) -> list[str]:
    """Validate schema, alias reachability, and canonical ordering for a patch document."""
    errs = validate(doc)
    if errs:
        return errs
    patches = doc.get("patches")
    if isinstance(patches, Mapping):
        sp = SpecPatches(patches)
        for urn, entry in patches.items():
            if isinstance(entry, str) and not sp.entries_for(urn):
                errs.append(f"{urn}: alias target {entry!r} does not resolve to a rule")
    return errs


def build_summary(doc: Mapping[str, Any]) -> dict[str, Any]:
    """Compute structural counts for a validated spec normalization document."""
    patches = doc.get("patches") or {}
    rules = [v for v in patches.values() if isinstance(v, Mapping)]
    aliases = sum(1 for v in patches.values() if isinstance(v, str))
    return {
        "format": doc.get("format"),
        "version": doc.get("version"),
        "source": doc.get("source"),
        "total_urns": len(patches),
        "rule_entries": len(rules),
        "aliases": aliases,
        "drop_entries": sum(1 for r in rules if r.get("drop")),
        "add_entries": sum(1 for r in rules if r.get("add")),
        "modify_entries": sum(1 for r in rules if r.get("modify")),
        "sorted": list(patches.keys()) == sorted(patches.keys()),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "path",
        nargs="?",
        type=Path,
        default=SHIPPED,
        help="Path to spec normalization JSON (defaults to shipped spec_patches.json).",
    )
    parser.add_argument("--validate", action="store_true", help="Validate schema and alias reachability.")
    parser.add_argument("--normalize", action="store_true", help="Emit canonically sorted JSON.")
    parser.add_argument("--write", action="store_true", help="Write normalized JSON back to path.")
    parser.add_argument("--summary", action="store_true", help="Print structural summary as JSON.")
    args = parser.parse_args(argv)

    path: Path = args.path
    if not path.is_file():
        print(f"error: file not found: {path}", file=sys.stderr)
        return 2

    doc = json.loads(path.read_text(encoding="utf-8"))
    errs = validate_document(doc)
    if errs:
        for err in errs:
            print(f"error: {err}", file=sys.stderr)
        return 1

    if args.summary:
        print(json.dumps(build_summary(doc), ensure_ascii=False, indent=2))
        return 0

    if args.normalize or args.write:
        normalized = normalize_document(doc, source=DEFAULT_SOURCE)
        rendered = json.dumps(normalized, ensure_ascii=False, indent=1, sort_keys=False) + "\n"
        if args.write:
            path.write_text(rendered, encoding="utf-8")
        else:
            sys.stdout.write(rendered)
        return 0

    # Default action: validate and print concise ok line.
    summary = build_summary(doc)
    print(f"ok: {summary['total_urns']} URNs ({summary['rule_entries']} rules, {summary['aliases']} aliases)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
