#!/usr/bin/env python3
"""Sync the bundled MIoT model catalog (``model -> urn``) from miot-spec.org.

Usage:
    python scripts/sync_miot_catalog.py
    python scripts/sync_miot_catalog.py --status released --out unihome/core/customizes/data/miot_models.json.gz

Stdlib only. Output is deterministic gzipped JSON (sorted keys, mtime=0).
"""
from __future__ import annotations

import argparse
import datetime as dt
import gzip
import json
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = ROOT / "unihome/core/customizes/data/miot_models.json.gz"
URL_TEMPLATE = "https://miot-spec.org/miot-spec-v2/instances?status={status}"


def _urn_version(urn: str) -> int:
    parts = urn.split(":")
    if len(parts) > 6 and parts[6].isdigit():
        return int(parts[6])
    return 0


def build_catalog_doc(instances: list[dict], *, status: str, synced_at: str | None = None) -> dict:
    """Deduplicate *instances* by model keeping highest version, sorted alphabetically."""
    best: dict[str, tuple[int, str]] = {}
    for it in instances:
        if not isinstance(it, dict):
            continue
        model = it.get("model")
        urn = it.get("type")
        if not model or not urn or not isinstance(model, str) or not isinstance(urn, str):
            continue
        try:
            ver = int(it.get("version") or _urn_version(urn) or 0)
        except (TypeError, ValueError, OverflowError):
            ver = 0
        if model not in best or ver >= best[model][0]:
            best[model] = (ver, urn)

    models = {m: u for m, (_, u) in sorted(best.items())}
    return {
        "meta": {
            "source": "miot-spec-v2",
            "status": status,
            "synced_at": synced_at or dt.date.today().isoformat(),
            "instance_count": len(instances),
            "model_count": len(models),
        },
        "models": models,
    }


def fetch_instances(status: str = "released", timeout: float = 30.0) -> list[dict]:
    url = URL_TEMPLATE.format(status=status)
    req = urllib.request.Request(url, headers={"User-Agent": "unihome-catalog-sync"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        doc = json.load(resp)
    instances = doc.get("instances") if isinstance(doc, dict) else None
    if not isinstance(instances, list):
        raise ValueError(f"unexpected miot-spec response for status={status!r}")
    return instances


def write_gzip_json(out: Path, doc: dict) -> bytes:
    raw = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    compressed = gzip.compress(raw, compresslevel=9, mtime=0)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(compressed)
    return compressed


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--status", default="released", choices=("released", "all"))
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = ap.parse_args(argv)

    instances = fetch_instances(args.status)
    doc = build_catalog_doc(instances, status=args.status)
    gz = write_gzip_json(args.out, doc)
    meta = doc["meta"]
    print(
        f"wrote {args.out} ({len(gz)} bytes gz, {meta['model_count']} models "
        f"from {meta['instance_count']} instances)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
