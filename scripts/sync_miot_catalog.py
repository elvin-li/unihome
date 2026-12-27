#!/usr/bin/env python3
"""Synchronize bundled MIoT device catalog assets with ``elvin-li/miot-catalog``.

Performs a strict lossless superset merge of ``models_index.json`` into
``unihome/core/customizes/data/miot_models.json.gz``, refreshes the 4-ecosystem
``miot_profiles.json.gz``, and updates ``miot_ble_templates.json.gz``.
"""
from __future__ import annotations

import argparse
import gzip
import json
import urllib.request
from collections.abc import Mapping
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = REPO_ROOT / "unihome" / "core" / "customizes" / "data"
CATALOG_RAW_BASE = "https://raw.githubusercontent.com/elvin-li/miot-catalog/main"
DEVICE_URN_PREFIX = "urn:miot-spec-v2:device:"


def _read_bytes(local_dir: Path | None, rel_path: str) -> bytes:
    if local_dir is not None:
        return (local_dir / rel_path).read_bytes()
    req = urllib.request.Request(
        f"{CATALOG_RAW_BASE}/{rel_path}",
        headers={"User-Agent": "UniHome-Catalog-Sync/1.3"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read()


def _urn_version(urn: str) -> int:
    parts = urn.split(":")
    for seg in reversed(parts[5:]):
        if seg.isascii() and seg.isdigit():
            return int(seg)
    return 1


def _expand_compact_models(doc: Mapping[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for m, u in (doc.get("models") or {}).items():
        if isinstance(u, str) and u.startswith("urn:"):
            out[str(m)] = u
    pfx = str(doc.get("p") or DEVICE_URN_PREFIX)
    for dt, bucket in (doc.get("t") or {}).items():
        if not isinstance(bucket, dict):
            continue
        for model, vstr in bucket.items():
            if not isinstance(vstr, str):
                continue
            if vstr.startswith("@"):
                out[model] = f"{pfx}{dt}:{vstr[1:]}"
            else:
                mp = model.split(".")
                stem = f"{mp[0]}-{mp[-1]}" if len(mp) >= 2 else model
                out[model] = f"{pfx}{dt}:{stem}:{vstr}"
    for model, urn in (doc.get("o") or {}).items():
        if isinstance(urn, str):
            out[model] = urn
    return out


def _encode_compact_models(models: dict[str, str], synced_at: str) -> dict[str, Any]:
    buckets: dict[str, dict[str, str]] = {}
    other: dict[str, str] = {}
    for model in sorted(models):
        urn = models[model]
        if not urn.startswith(DEVICE_URN_PREFIX):
            other[model] = urn
            continue
        rest = urn[len(DEVICE_URN_PREFIX) :]
        segs = rest.split(":")
        if len(segs) < 4:
            other[model] = urn
            continue
        dt_key = f"{segs[0]}:{segs[1]}"
        slug = segs[2]
        tail = ":".join(segs[3:])
        mp = model.split(".")
        expected_stem = f"{mp[0]}-{mp[-1]}" if len(mp) >= 2 else model
        val = tail if slug == expected_stem else f"@{slug}:{tail}"
        buckets.setdefault(dt_key, {})[model] = val
    doc: dict[str, Any] = {
        "meta": {
            "instance_count": len(models),
            "model_count": len(models),
            "source": "miot-spec-v2+elvin-li/miot-catalog",
            "status": "released",
            "synced_at": synced_at,
        },
        "p": DEVICE_URN_PREFIX,
        "t": {dt: buckets[dt] for dt in sorted(buckets)},
    }
    if other:
        doc["o"] = other
    assert _expand_compact_models(doc) == models, "compact MIoT models round-trip mismatch"
    return doc


def _write_deterministic_gz(target: Path, payload: bytes) -> None:
    with target.open("wb") as raw_f:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw_f, mtime=0, compresslevel=9) as gf:
            gf.write(payload)


def sync_catalog(local_dir: Path | None) -> dict[str, int]:
    cur_models_doc = json.loads(gzip.decompress((DATA_DIR / "miot_models.json.gz").read_bytes()))
    merged = _expand_compact_models(cur_models_doc)
    before_count = len(merged)

    upstream_idx = json.loads(_read_bytes(local_dir, "catalog/models_index.json"))
    added = 0
    upgraded = 0
    for model, meta in upstream_idx.items():
        urn = meta.get("urn") if isinstance(meta, dict) else meta
        if not isinstance(urn, str) or not urn.startswith("urn:"):
            continue
        old = merged.get(model)
        if old is None:
            merged[model] = urn
            added += 1
        elif old != urn and _urn_version(urn) >= _urn_version(old):
            merged[model] = urn
            upgraded += 1

    manifest = json.loads(_read_bytes(local_dir, "dist/v1/manifest.json"))
    synced_at = str(manifest.get("generated_at") or "2026-12-27")[:10]
    compact_doc = _encode_compact_models(merged, synced_at)
    _write_deterministic_gz(
        DATA_DIR / "miot_models.json.gz",
        json.dumps(compact_doc, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8"),
    )

    profiles_gz = _read_bytes(local_dir, "dist/v1/profiles.json.gz")
    profiles_doc = json.loads(gzip.decompress(profiles_gz))
    (DATA_DIR / "miot_profiles.json.gz").write_bytes(profiles_gz)

    cur_ble: dict[str, Any] = {}
    ble_path = DATA_DIR / "miot_ble_templates.json.gz"
    if ble_path.is_file():
        cur_ble = json.loads(gzip.decompress(ble_path.read_bytes()))
    upstream_ble = json.loads(_read_bytes(local_dir, "catalog/ble_mesh_templates.json"))
    if isinstance(upstream_ble, dict):
        cur_ble.update(upstream_ble)
    _write_deterministic_gz(
        ble_path,
        json.dumps(cur_ble, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8"),
    )

    return {
        "before_models": before_count,
        "after_models": len(merged),
        "added_models": added,
        "upgraded_models": upgraded,
        "profiles": len(profiles_doc.get("profiles") or {}),
        "ble_templates": len(cur_ble),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--catalog-dir", type=Path, default=None, help="Local checkout of elvin-li/miot-catalog")
    args = ap.parse_args()
    stats = sync_catalog(args.catalog_dir)
    print(json.dumps(stats, indent=2))


if __name__ == "__main__":
    main()
