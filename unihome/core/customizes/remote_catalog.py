"""Async/sync O(1) lookup fallback against public ``elvin-li/miot-catalog`` shards."""

from __future__ import annotations

import asyncio
import contextlib
import gzip
import hashlib
import os
import re
import threading
import time
import urllib.parse
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType
from typing import Any

from unihome.core._io import atomic_write_bytes
from unihome.net.engine import read_bounded_response
from unihome.net.jsonwire import loads as _json_loads

CATALOG_REPO = "elvin-li/miot-catalog"
URN_DEVICE_PREFIX = "urn:miot-spec-v2:device:"
PROFILES_FILE = Path(__file__).with_name("data") / "miot_profiles.json.gz"
BLE_TEMPLATES_FILE = Path(__file__).with_name("data") / "miot_ble_templates.json.gz"
_BLE_TEMPLATES_LOCK = threading.RLock()
_EMPTY_BLE_TEMPLATES: Mapping[str, Any] = MappingProxyType({})
_ACCESS_CHAR_MAP: dict[str, str] = {"r": "read", "w": "write", "n": "notify"}


@lru_cache(maxsize=1)
def _load_bundled_ble_templates_cached() -> Mapping[str, dict[str, Any]]:
    try:
        with gzip.open(BLE_TEMPLATES_FILE, "rb") as f:
            doc = _json_loads(f.read())
    except (FileNotFoundError, OSError, ValueError):
        return _EMPTY_BLE_TEMPLATES
    if not isinstance(doc, dict):
        return _EMPTY_BLE_TEMPLATES
    return MappingProxyType(doc)


def load_bundled_ble_templates() -> Mapping[str, dict[str, Any]]:
    """Thread-safe cached loader for the bundled compact MIoT BLE/Mesh spec templates."""
    with _BLE_TEMPLATES_LOCK:
        return _load_bundled_ble_templates_cached()


def clear_bundled_ble_templates_cache() -> None:
    """Release the cached bundled MIoT BLE/Mesh templates."""
    with _BLE_TEMPLATES_LOCK:
        _load_bundled_ble_templates_cached.cache_clear()


def expand_compact_ble_template(urn: str, tpl: Mapping[str, Any]) -> dict[str, Any]:
    """Expand a compact ``miot_ble_templates.json.gz`` entry into a MIoT-Spec-v2 document."""
    services: list[dict[str, Any]] = []
    for svc in tpl.get("s") or ():
        if not isinstance(svc, Mapping):
            continue
        st = str(svc.get("t") or "custom")
        svc_type = st if st.startswith("urn:") else f"urn:miot-spec-v2:service:{st}:00007800:miot:1"
        svc_doc: dict[str, Any] = {
            "iid": int(svc["i"]),
            "type": svc_type,
            "description": str(svc.get("d") or st),
        }
        props_out: list[dict[str, Any]] = []
        for p in svc.get("p") or ():
            if not isinstance(p, Mapping):
                continue
            pt = str(p.get("t") or "value")
            prop_type = pt if pt.startswith("urn:") else f"urn:miot-spec-v2:property:{pt}:00000000:miot:1"
            acc_raw = str(p.get("a") or "")
            access = [_ACCESS_CHAR_MAP[ch] for ch in acc_raw if ch in _ACCESS_CHAR_MAP]
            p_doc: dict[str, Any] = {
                "iid": int(p["i"]),
                "type": prop_type,
                "description": str(p.get("d") or pt),
                "format": str(p.get("f") or "uint8"),
                "access": access,
            }
            if p.get("u"):
                p_doc["unit"] = str(p["u"])
            vr = p.get("vr")
            if isinstance(vr, (list, tuple)) and len(vr) >= 2:
                p_doc["value-range"] = [vr[0], vr[1], vr[2] if len(vr) >= 3 else 1]
            vl = p.get("vl")
            if isinstance(vl, (list, tuple)) and vl:
                p_doc["value-list"] = [
                    {"value": item[0], "description": str(item[1])}
                    if isinstance(item, (list, tuple)) and len(item) >= 2
                    else dict(item)
                    for item in vl
                    if isinstance(item, (list, tuple, Mapping))
                ]
            props_out.append(p_doc)
        if props_out:
            svc_doc["properties"] = props_out
        evs_out: list[dict[str, Any]] = []
        for e in svc.get("e") or ():
            if not isinstance(e, Mapping):
                continue
            et = str(e.get("t") or "event")
            ev_type = et if et.startswith("urn:") else f"urn:miot-spec-v2:event:{et}:00005000:miot:1"
            e_doc: dict[str, Any] = {
                "iid": int(e["i"]),
                "type": ev_type,
                "description": str(e.get("d") or et),
                "arguments": [int(x) for x in (e.get("arg") or ())],
            }
            evs_out.append(e_doc)
        if evs_out:
            svc_doc["events"] = evs_out
        services.append(svc_doc)
    return {"type": urn, "description": urn.split(":")[3] if ":" in urn else urn, "services": services}


def lookup_bundled_ble_spec_doc(urn: str) -> dict[str, Any] | None:
    """Return an expanded MIoT-Spec-v2 dict for *urn* from bundled BLE/Mesh templates if present."""
    key = (urn or "").strip()
    if not key:
        return None
    tpls = load_bundled_ble_templates()
    tpl = tpls.get(key)
    if not isinstance(tpl, Mapping):
        return None
    return expand_compact_ble_template(key, tpl)
_PROFILES_LOCK = threading.RLock()
_EMPTY_PROFILES: Mapping[str, Any] = MappingProxyType({})
SHARD_URLS = (
    f"https://raw.githubusercontent.com/{CATALOG_REPO}/main/dist/v1/shards/{{bucket}}.json",
    f"https://cdn.jsdelivr.net/gh/{CATALOG_REPO}@main/dist/v1/shards/{{bucket}}.json",
)
PROFILES_URLS = (
    f"https://raw.githubusercontent.com/{CATALOG_REPO}/main/{{rel_path}}",
    f"https://cdn.jsdelivr.net/gh/{CATALOG_REPO}@main/{{rel_path}}",
)
_MAX_SHARD_BYTES = 512 * 1024
_MAX_PROFILES_BYTES = 2 * 1024 * 1024
_PROFILES_REL_PATH_RE = re.compile(r"^dist/v1/[A-Za-z0-9._/-]+\.json$")
_DEFAULT_TTL_S = 86_400.0
_REQUEST_HEADERS = {
    "User-Agent": "unihome/remote-catalog",
    "Accept-Encoding": "gzip",
}


@lru_cache(maxsize=1)
def _load_bundled_profiles_cached() -> Mapping[str, dict[str, Any]]:
    try:
        with gzip.open(PROFILES_FILE, "rb") as f:
            doc = _json_loads(f.read())
    except (FileNotFoundError, OSError, ValueError):
        return _EMPTY_PROFILES
    profiles = doc.get("profiles") if isinstance(doc, dict) else None
    if not isinstance(profiles, dict):
        return _EMPTY_PROFILES
    return MappingProxyType(profiles)


def load_bundled_profiles() -> Mapping[str, dict[str, Any]]:
    """Thread-safe cached loader for the bundled 4-ecosystem MIoT category profiles."""
    with _PROFILES_LOCK:
        return _load_bundled_profiles_cached()


def clear_bundled_profiles_cache() -> None:
    """Release the cached bundled MIoT profiles."""
    with _PROFILES_LOCK:
        _load_bundled_profiles_cached.cache_clear()


def lookup_device_profile(model_or_urn: str) -> dict[str, Any] | None:
    """Return the audited 4-ecosystem profile for a model, URN, or bare category name."""
    raw = (model_or_urn or "").strip()
    if not raw:
        return None
    profiles = load_bundled_profiles()
    if not profiles:
        return None
    if raw in profiles:
        return profiles[raw]
    low = raw.lower()
    if low in profiles:
        return profiles[low]
    from .catalog import _category_from_urn, bundled_model_urn

    urn = raw if low.startswith("urn:") else (bundled_model_urn(raw) or bundled_model_urn(low) or "")
    if urn:
        cat = _category_from_urn(urn)
        if cat and cat in profiles:
            return profiles[cat]
    return None


def shard_bucket(model: str) -> str:
    """Return the deterministic two-hex-char SHA-256 shard bucket for *model*."""
    return hashlib.sha256(model.strip().lower().encode("utf-8")).hexdigest()[:2]


def community_catalog_pr_url(model: str = "", urn: str = "") -> str:
    """Return the public ``elvin-li/miot-catalog`` issue/PR link for missing or tuned devices."""
    params = {"template": "device_adaptation.yml"}
    if model:
        params["model"] = model
    if urn:
        params["urn"] = urn
    return f"https://github.com/{CATALOG_REPO}/issues/new?{urllib.parse.urlencode(params)}"


def expand_shard_model(
    model: str,
    entry: dict[str, Any],
    *,
    prefix: str = URN_DEVICE_PREFIX,
) -> tuple[str, str]:
    """Expand ``(urn, dt)`` from a v1 or Compact v2 shard model entry."""
    if "u" in entry:
        segs = str(entry["u"]).split(":")
        dt_name = str(entry.get("dt") or (segs[0] if segs else ""))
        if len(segs) >= 4 and segs[2] == "~":
            parts = model.split(".")
            if len(parts) >= 2:
                segs[2] = f"{parts[0]}-{parts[-1]}"
        return prefix + ":".join(segs), dt_name
    return str(entry.get("urn") or ""), str(entry.get("dt") or "")


def _extract_entry(
    shard_doc: Any,
    m_low: str,
    *,
    profiles_override: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    if not isinstance(shard_doc, dict):
        return None
    models = shard_doc.get("models")
    if not isinstance(models, dict):
        return None
    matched_key = m_low
    entry = models.get(m_low)
    if not isinstance(entry, dict):
        for k, v in models.items():
            if isinstance(k, str) and k.lower() == m_low and isinstance(v, dict):
                matched_key = k
                entry = v
                break
    if not isinstance(entry, dict):
        return None
    prefix = str(shard_doc.get("p") or URN_DEVICE_PREFIX)
    urn, dt_name = expand_shard_model(matched_key, entry, prefix=prefix)
    profiles = shard_doc.get("profiles")
    if not isinstance(profiles, dict):
        profiles = profiles_override or {}
    profile = profiles.get(dt_name) if dt_name and isinstance(profiles, dict) else None
    out: dict[str, Any] = {
        "model": m_low,
        **entry,
        "urn": urn,
        "dt": dt_name,
        "profile": profile,
        "pr_url": community_catalog_pr_url(m_low, urn),
    }
    out.pop("u", None)
    return out


def _read_cached_json(cache_file: Path | None, ttl_s: float) -> dict[str, Any] | None:
    if cache_file is None or not cache_file.exists():
        return None
    try:
        if (time.time() - cache_file.stat().st_mtime) >= ttl_s:
            return None
        doc = _json_loads(cache_file.read_bytes())
        return doc if isinstance(doc, dict) else None
    except Exception:
        return None


def _write_cached_bytes(cache_file: Path | None, raw: bytes) -> None:
    if cache_file is None:
        return
    atomic_write_bytes(cache_file, raw, mode=0o644, fsync=False)
    with contextlib.suppress(OSError):
        now = time.time()
        os.utime(cache_file, (now, now))


def _is_safe_profiles_path(rel_path: str) -> bool:
    if not _PROFILES_REL_PATH_RE.match(rel_path):
        return False
    return not any(seg in ("", ".", "..") for seg in rel_path.split("/"))


async def _async_load_profiles(
    shard_doc: dict[str, Any],
    session: Any,
    *,
    cache_dir: Path | None,
    timeout: float,
    ttl_s: float,
) -> dict[str, Any] | None:
    inline = shard_doc.get("profiles")
    if isinstance(inline, dict):
        return inline
    bundled = load_bundled_profiles()
    if bundled:
        return dict(bundled)
    rel_path = str(shard_doc.get("profiles_url") or "").strip().lstrip("/")
    if not rel_path:
        if shard_doc.get("schema_version") == 2:
            rel_path = "dist/v1/profiles.json"
        else:
            return None
    if not _is_safe_profiles_path(rel_path):
        return None
    cache_file = (cache_dir / "miot_catalog_shards" / "profiles.json") if cache_dir else None
    cached = await asyncio.to_thread(_read_cached_json, cache_file, ttl_s)
    if cached is not None and isinstance(cached.get("profiles"), dict):
        return cached["profiles"]

    import aiohttp

    for tpl in PROFILES_URLS:
        url = tpl.format(rel_path=rel_path)
        try:
            async with session.get(
                url,
                timeout=aiohttp.ClientTimeout(total=timeout),
                headers=_REQUEST_HEADERS,
            ) as resp:
                if resp.status != 200:
                    continue
                raw = await read_bounded_response(resp, _MAX_PROFILES_BYTES)
                if raw is None or len(raw) > _MAX_PROFILES_BYTES:
                    continue
            parsed = await asyncio.to_thread(_json_loads, raw)
            if isinstance(parsed, dict) and isinstance(parsed.get("profiles"), dict):
                await asyncio.to_thread(_write_cached_bytes, cache_file, raw)
                return parsed["profiles"]
        except Exception:
            continue
    return None


async def async_fetch_remote_model_entry(
    model: str,
    session: Any,
    *,
    cache_dir: Path | None = None,
    timeout: float = 6.0,
    ttl_s: float = _DEFAULT_TTL_S,
) -> dict[str, Any] | None:
    """Resolve *model* non-blockingly via ``elvin-li/miot-catalog`` 256-way static shards."""
    import aiohttp

    m_low = model.strip().lower()
    if not m_low or "." not in m_low:
        return None
    bucket = shard_bucket(m_low)
    cache_file = (cache_dir / "miot_catalog_shards" / f"{bucket}.json") if cache_dir else None
    cached = await asyncio.to_thread(_read_cached_json, cache_file, ttl_s)
    if cached is not None:
        profiles = (
            await _async_load_profiles(cached, session, cache_dir=cache_dir, timeout=timeout, ttl_s=ttl_s)
            if not isinstance(cached.get("profiles"), dict)
            else None
        )
        return _extract_entry(cached, m_low, profiles_override=profiles)

    for tpl in SHARD_URLS:
        url = tpl.format(bucket=bucket)
        try:
            async with session.get(
                url,
                timeout=aiohttp.ClientTimeout(total=timeout),
                headers=_REQUEST_HEADERS,
            ) as resp:
                if resp.status != 200:
                    continue
                raw = await read_bounded_response(resp, _MAX_SHARD_BYTES)
                if raw is None or len(raw) > _MAX_SHARD_BYTES:
                    continue
            parsed = await asyncio.to_thread(_json_loads, raw)
            if isinstance(parsed, dict) and isinstance(parsed.get("models"), dict):
                await asyncio.to_thread(_write_cached_bytes, cache_file, raw)
                profiles = (
                    await _async_load_profiles(parsed, session, cache_dir=cache_dir, timeout=timeout, ttl_s=ttl_s)
                    if not isinstance(parsed.get("profiles"), dict)
                    else None
                )
                return _extract_entry(parsed, m_low, profiles_override=profiles)
        except Exception:
            continue
    return None
