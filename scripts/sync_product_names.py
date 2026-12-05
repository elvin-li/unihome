#!/usr/bin/env python3
"""Sync bundled Xiaomi/MIoT product names (``model -> {zh, en}``) into ``product_names.json.gz``.

Usage:
    python scripts/sync_product_names.py
    python scripts/sync_product_names.py --models-from-known /path/to/.storage/unihome.*.known_devices

Stdlib only. Output is deterministic gzipped JSON (sorted keys, mtime=0).
"""
from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import gzip
import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CUSTOMIZES_DATA = ROOT / "unihome/core/customizes/data"
XG3_DATA = ROOT / "unihome/transports/gateway_root/converters/data/xg3_devices.json.gz"
DEFAULT_OUT = CUSTOMIZES_DATA / "product_names.json.gz"
BAIKE_URL = "https://home.mi.com/cgi-op/api/v1/baike/v2/product?model={model}"

BUILTIN_NAMES: dict[str, tuple[str, str]] = {
    "zhonghong.vrf.indoor": ("中弘中央空调内机", "Zhonghong VRF Indoor Unit"),
    "zhonghong.vrf.gateway": ("中弘中央空调网关", "Zhonghong VRF Gateway"),
    "sgcc.electricity.account": ("国家电网户号", "SGCC Electricity Account"),
    "csg.electricity.account": ("南方电网户号", "CSG Electricity Account"),
}

_SKIP_PREFIXES = (
    "zhonghong.",
    "sgcc.",
    "csg.",
    "haier.",
    "esphome.",
    "fake.",
    "test.",
    "toy.",
    "miot.ble.",
    "xiaomi.pdid.",
)


def _is_queryable(model: str) -> bool:
    if not model or "." not in model:
        return False
    if any(ch in model for ch in "*?[] "):
        return False
    return not model.lower().startswith(_SKIP_PREFIXES)


def _collect_models(known_paths: list[Path]) -> tuple[set[str], dict[str, str]]:
    models: set[str] = set(BUILTIN_NAMES)
    en_fallback: dict[str, str] = {m: pair[1] for m, pair in BUILTIN_NAMES.items() if pair[1]}

    mc_path = CUSTOMIZES_DATA / "miot_customizes.json"
    if mc_path.is_file():
        mc = json.loads(mc_path.read_text(encoding="utf-8"))
        for k in (mc.get("models") or {}):
            if isinstance(k, str) and "." in k and not any(c in k for c in "*?[]"):
                models.add(k.strip())

    m2m_path = CUSTOMIZES_DATA / "miio2miot.json"
    if m2m_path.is_file():
        m2m = json.loads(m2m_path.read_text(encoding="utf-8"))
        for k in (m2m.get("models") or {}):
            if isinstance(k, str) and "." in k:
                models.add(k.strip())

    sp_path = CUSTOMIZES_DATA / "spec_patches.json"
    mm_path = CUSTOMIZES_DATA / "miot_models.json.gz"
    if sp_path.is_file() and mm_path.is_file():
        patches = json.loads(sp_path.read_text(encoding="utf-8")).get("patches") or {}
        patch_urns = set(patches)
        patch_no_ver = {":".join(u.split(":")[:6]) for u in patch_urns if u.count(":") >= 5}
        mm = json.loads(gzip.decompress(mm_path.read_bytes()).decode("utf-8"))
        for m, u in (mm.get("models") or {}).items():
            if u in patch_urns or ":".join(str(u).split(":")[:6]) in patch_no_ver:
                models.add(m)

    if XG3_DATA.is_file():
        with gzip.open(XG3_DATA, "rt", encoding="utf-8") as f:
            xg3 = json.load(f)
        for grp in xg3.get("devices") or ():
            for item in grp.get("models") or ():
                if not isinstance(item, dict):
                    continue
                brand = str(item.get("brand") or "").strip()
                nm = str(item.get("name") or "").strip()
                if brand and nm and not nm.lower().startswith(brand.lower()):
                    en_name = f"{brand} {nm}"
                else:
                    en_name = nm
                cands = [item.get("model"), item.get("market"), *(item.get("alias") or ())]
                for c in cands:
                    if isinstance(c, str) and "." in c:
                        c_str = c.strip()
                        models.add(c_str)
                        if en_name:
                            en_fallback.setdefault(c_str, en_name)

    for kp in known_paths:
        if not kp.is_file():
            continue
        raw = json.loads(kp.read_text(encoding="utf-8"))
        devs = (raw.get("data") or {}).get("devices")
        items = devs.values() if isinstance(devs, dict) else (devs or ())
        for it in items:
            if isinstance(it, dict):
                m = it.get("model")
                if isinstance(m, str) and m.strip():
                    models.add(m.strip())

    return models, en_fallback


def _fetch_one(model: str, timeout: float = 8.0) -> tuple[str, str]:
    url = BAIKE_URL.format(model=urllib.parse.quote(model, safe="._-"))
    req = urllib.request.Request(url, headers={"User-Agent": "unihome-product-sync"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        name = ((body.get("data") or {}).get("name") or "").strip()
        return model, name
    except Exception:
        return model, ""


def write_gzip_json(out: Path, doc: dict) -> bytes:
    raw = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    compressed = gzip.compress(raw, compresslevel=9, mtime=0)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(compressed)
    return compressed


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--models-from-known", type=Path, action="append", default=[])
    ap.add_argument("--workers", type=int, default=16)
    args = ap.parse_args(argv)

    models, en_fallback = _collect_models(args.models_from_known)
    existing_zh: dict[str, str] = {}
    existing_en: dict[str, str] = {}
    if args.out.is_file():
        try:
            prev = json.loads(gzip.decompress(args.out.read_bytes()).decode("utf-8"))
            existing_zh = dict(prev.get("zh") or {})
            existing_en = dict(prev.get("en") or {})
        except Exception:
            pass

    zh_map: dict[str, str] = {m: pair[0] for m, pair in BUILTIN_NAMES.items() if pair[0]}
    en_map: dict[str, str] = {**existing_en, **en_fallback}
    for m, nm in existing_zh.items():
        if nm:
            zh_map.setdefault(m, nm)

    to_query = sorted(m for m in models if _is_queryable(m) and m not in zh_map)
    if to_query:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
            for model, name in ex.map(_fetch_one, to_query):
                if name:
                    zh_map[model] = name

    zh_sorted = dict(sorted(zh_map.items()))
    en_sorted = dict(sorted((k, v) for k, v in en_map.items() if v))
    doc = {
        "meta": {
            "source": "xiaomi-baike+xg3+builtin",
            "synced_at": dt.date.today().isoformat(),
            "zh_count": len(zh_sorted),
            "en_count": len(en_sorted),
        },
        "zh": zh_sorted,
        "en": en_sorted,
    }
    gz = write_gzip_json(args.out, doc)
    print(
        f"wrote {args.out} ({len(gz)} bytes gz, zh={len(zh_sorted)}, en={len(en_sorted)}, "
        f"queried={len(to_query)})"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
