"""Bundled full-market MIoT model index (``model -> urn``) and search helpers."""
from __future__ import annotations

import gzip
import heapq
import itertools
import json
import logging
import sys
import threading
from collections.abc import Iterable, Mapping
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType
from typing import Any

_LOG = logging.getLogger(__name__)

MARKET_INDEX_FILE = Path(__file__).with_name("data") / "miot_models.json.gz"
_DEFAULT_MARKET_INDEX_FILE = MARKET_INDEX_FILE
_INDEX_LOCK = threading.RLock()
_EMPTY_MAP: Mapping[str, Any] = MappingProxyType({})


@lru_cache(maxsize=1)
def _load_market_index_cached() -> tuple[Mapping[str, str], Mapping[str, Any]]:
    """Load the compressed released MIoT model index from disk (empty on missing/corrupt)."""
    try:
        with gzip.open(MARKET_INDEX_FILE, "rb") as f:
            doc = json.load(f)
    except FileNotFoundError:
        return _EMPTY_MAP, _EMPTY_MAP
    except (OSError, ValueError) as exc:
        _LOG.warning("unreadable bundled market index %s: %s", MARKET_INDEX_FILE.name, type(exc).__name__)
        return _EMPTY_MAP, _EMPTY_MAP
    if not isinstance(doc, dict):
        return _EMPTY_MAP, _EMPTY_MAP
    raw_models = doc.get("models")
    models: dict[str, str] = (
        {k: v for k, v in raw_models.items() if isinstance(k, str) and isinstance(v, str)}
        if isinstance(raw_models, dict)
        else {}
    )
    raw_grouped = doc.get("t")
    if isinstance(raw_grouped, dict):
        pfx = str(doc.get("p") or "urn:miot-spec-v2:device:")
        for dt, bucket in raw_grouped.items():
            if not isinstance(dt, str) or not isinstance(bucket, dict):
                continue
            for model, val in bucket.items():
                if not isinstance(model, str) or not isinstance(val, str):
                    continue
                if val.startswith("@"):
                    models[model] = f"{pfx}{dt}:{val[1:]}"
                else:
                    mp = model.split(".")
                    stem = f"{mp[0]}-{mp[-1]}" if len(mp) >= 2 else model
                    models[model] = f"{pfx}{dt}:{stem}:{val}"
    raw_other = doc.get("o")
    if isinstance(raw_other, dict):
        models.update(
            {k: v for k, v in raw_other.items() if isinstance(k, str) and isinstance(v, str)}
        )
    raw_meta = doc.get("meta")
    meta = dict(raw_meta) if isinstance(raw_meta, dict) else {}
    return MappingProxyType(models), MappingProxyType(meta)


def load_market_index() -> tuple[Mapping[str, str], dict[str, Any]]:
    """Thread-safe cached loader for the compressed released MIoT model index."""
    with _INDEX_LOCK:
        models, meta = _load_market_index_cached()
        return models, dict(meta)


load_market_index.cache_info = _load_market_index_cached.cache_info  # type: ignore[attr-defined]
load_market_index.cache_clear = _load_market_index_cached.cache_clear  # type: ignore[attr-defined]


@lru_cache(maxsize=4)
def _load_market_summary_cached(path: str, mtime_ns: int) -> tuple[int, dict[str, Any]]:
    """Read summary metadata and model count from the market index without hydrating URNs."""
    del mtime_ns
    try:
        with gzip.open(path, "rb") as f:
            doc = json.load(f)
    except FileNotFoundError:
        return 0, {}
    except (OSError, ValueError) as exc:
        _LOG.warning("unreadable bundled market index %s: %s", Path(path).name, type(exc).__name__)
        return 0, {}
    if not isinstance(doc, dict):
        return 0, {}
    raw_meta = doc.get("meta")
    meta = dict(raw_meta) if isinstance(raw_meta, dict) else {}
    mc = meta.get("model_count")
    if isinstance(mc, int) and not isinstance(mc, bool) and mc >= 0:
        return mc, meta
    keys: set[str] = set()
    raw_models = doc.get("models")
    if isinstance(raw_models, dict):
        keys.update(k for k, v in raw_models.items() if isinstance(k, str) and isinstance(v, str))
    raw_grouped = doc.get("t")
    if isinstance(raw_grouped, dict):
        for dt, bucket in raw_grouped.items():
            if isinstance(dt, str) and isinstance(bucket, dict):
                keys.update(m for m, v in bucket.items() if isinstance(m, str) and isinstance(v, str))
    raw_other = doc.get("o")
    if isinstance(raw_other, dict):
        keys.update(k for k, v in raw_other.items() if isinstance(k, str) and isinstance(v, str))
    return len(keys), meta


def clear_market_index_cache() -> None:
    """Release the cached bundled market index to reclaim memory when idle."""
    with _INDEX_LOCK:
        _load_market_index_cached.cache_clear()
        _load_market_summary_cached.cache_clear()
        _market_search_rows.cache_clear()


clear_market_cache = clear_market_index_cache


def _pn_lower(zh_name: str, en_name: str) -> str:
    if not zh_name and not en_name:
        return ""
    zh_low = zh_name if not zh_name or zh_name.islower() else zh_name.lower()
    en_low = en_name if not en_name or en_name.islower() else en_name.lower()
    if zh_low and en_low and en_low != zh_low:
        return f"{zh_low} {en_low}"
    return zh_low or en_low


@lru_cache(maxsize=1)
def _market_search_rows() -> tuple[tuple[str, str, str, str, str, str], ...]:
    """Precompute lowercase search fields ``(model, m_low, urn, cat, pn_low, pname)``."""
    from .product_names import load_product_names

    market_models, _ = load_market_index()
    zh_map, en_map = load_product_names()
    rows: list[tuple[str, str, str, str, str, str]] = []
    for model, urn in market_models.items():
        m_low = model if model.islower() else model.lower()
        cat = _category_from_urn(urn)
        pn_zh = zh_map.get(model) or ""
        pn_en = en_map.get(model) or ""
        pname = pn_zh or pn_en
        pn_low = _pn_lower(pn_zh, pn_en)
        rows.append((model, m_low, urn, cat, pn_low, pname))
    return tuple(rows)


_NARWA_VACUUM_SLUGS: frozenset[str] = frozenset({
    "001", "ax6", "ax7mi", "ax8", "ax11", "ax12", "ax17", "ax17p", "ax18", "ax19",
    "ax24", "ax25", "bx4", "cx1", "cx2", "cx3", "cx3mi", "cx3p", "cx4", "cx7",
    "j3", "j4", "j4lite", "j4lmi", "j4mi", "j4new", "j4pmi", "j5", "j5c", "j5x",
    "j64", "j64p", "j65", "j72", "j78", "r37", "x30", "x31", "x38",
})


def _fallback_c2c_model_urn(model: str) -> str | None:
    low = model.strip().lower()
    if low.startswith("narwa.vacuum."):
        slug = low.removeprefix("narwa.vacuum.").strip()
        if slug in _NARWA_VACUUM_SLUGS:
            return f"urn:miot-spec-v2:device:vacuum:0000A006:narwa-{slug}:1"
    return None


def bundled_model_urn(model: str) -> str | None:
    """Return the bundled MIoT spec URN for *model*, or ``None`` if absent."""
    if not model:
        return None
    if MARKET_INDEX_FILE == _DEFAULT_MARKET_INDEX_FILE and _load_market_index_cached.cache_info().currsize == 0:
        from unihome.core.spec_store import get_spec_store

        hit = get_spec_store().model_urn(model)
        return hit if hit is not None else _fallback_c2c_model_urn(model)
    models, _ = load_market_index()
    hit = models.get(model)
    if hit is None and MARKET_INDEX_FILE == _DEFAULT_MARKET_INDEX_FILE:
        return _fallback_c2c_model_urn(model)
    return hit


def market_catalog_summary() -> dict[str, Any]:
    """Return compact metadata for the bundled market catalog."""
    with _INDEX_LOCK:
        if _load_market_index_cached.cache_info().currsize > 0:
            models, meta = _load_market_index_cached()
            return {
                "model_count": len(models),
                "meta": dict(meta),
            }
        if MARKET_INDEX_FILE == _DEFAULT_MARKET_INDEX_FILE:
            from unihome.core.spec_store import get_spec_store

            return get_spec_store().miot_models_summary()
        try:
            st = MARKET_INDEX_FILE.stat()
        except FileNotFoundError:
            return {"model_count": 0, "meta": {}}
        except OSError as exc:
            _LOG.warning("unreadable bundled market index %s: %s", MARKET_INDEX_FILE.name, type(exc).__name__)
            return {"model_count": 0, "meta": {}}
        model_count, meta = _load_market_summary_cached(str(MARKET_INDEX_FILE), st.st_mtime_ns)
        return {
            "model_count": model_count,
            "meta": dict(meta),
        }


def _category_from_urn(urn: str) -> str:
    """Extract the device category slot from ``urn:miot-spec-v2:device:<category>:...``."""
    i1 = urn.find(":")
    if i1 < 0:
        return ""
    i2 = urn.find(":", i1 + 1)
    if i2 < 0:
        return ""
    i3 = urn.find(":", i2 + 1)
    if i3 < 0 or urn[i2 + 1 : i3] != "device":
        return ""
    i4 = urn.find(":", i3 + 1)
    cat = urn[i3 + 1 :] if i4 < 0 else urn[i3 + 1 : i4]
    return sys.intern(cat) if cat else ""


def search_market_models(
    query: str,
    *,
    limit: int = 50,
    shipped_models: Iterable[str] = (),
    user_models: Iterable[str] = (),
    loaded: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Search across the bundled market catalog unioned with shipped, user, and loaded models."""
    from unihome.core.spec import spec_page_url

    market_models, _ = load_market_index()
    shipped_set = {str(m) for m in shipped_models if m}
    user_set = {str(m) for m in user_models if m}
    loaded_map = loaded or {}
    loaded_keys = {str(m) for m in loaded_map if m}

    from .product_names import load_product_names

    extras = (shipped_set | user_set | loaded_keys) - market_models.keys()
    q = (query or "").strip()
    q_low = q.lower()
    tokens = q_low.split()
    capped = max(1, min(int(limit), 200))
    single_tok = tokens[0] if len(tokens) == 1 else None
    has_q = bool(q_low)
    get_loaded = loaded_map.get if loaded_map else None

    if extras:
        zh_map, en_map = load_product_names()
        extra_rows_list: list[tuple[str, str, str, str, str, str]] = []
        for m in extras:
            pn_zh = zh_map.get(m) or ""
            pn_en = en_map.get(m) or ""
            extra_rows_list.append(
                (
                    m,
                    m if m.islower() else m.lower(),
                    "",
                    "",
                    _pn_lower(pn_zh, pn_en),
                    pn_zh or pn_en,
                )
            )
        extra_rows: tuple[tuple[str, str, str, str, str, str], ...] = tuple(extra_rows_list)
    else:
        extra_rows = ()
    candidates: list[
        tuple[int, str, str, str, str, bool, bool, int, str]
    ] = []
    for model, m_low, urn, cat, pn_low, pname in itertools.chain(_market_search_rows(), extra_rows):
        loc = get_loaded(model) if get_loaded is not None else None
        if loc:
            loaded_count = int(loc.get("count") or 0)
            loaded_name = str(loc.get("name") or "") or pname
        else:
            loaded_count = 0
            loaded_name = pname

        if tokens:
            cat_low = cat if (not cat or cat.islower()) else cat.lower()
            extra_low = loaded_name.lower() if loaded_name and loaded_name != pname else ""
            if single_tok is not None:
                if (
                    single_tok not in m_low
                    and (not cat_low or single_tok not in cat_low)
                    and (not pn_low or single_tok not in pn_low)
                    and (not extra_low or single_tok not in extra_low)
                ):
                    continue
            else:
                matched = True
                for tok in tokens:
                    if (
                        tok not in m_low
                        and (not cat_low or tok not in cat_low)
                        and (not pn_low or tok not in pn_low)
                        and (not extra_low or tok not in extra_low)
                    ):
                        matched = False
                        break
                if not matched:
                    continue

        has_user = model in user_set
        has_shipped = model in shipped_set
        priority = (
            (0 if has_q and m_low == q_low else 16)
            | (0 if has_q and m_low.startswith(q_low) else 8)
            | (0 if loaded_count > 0 else 4)
            | (0 if has_user else 2)
            | (0 if has_shipped else 1)
        )
        candidates.append((priority, m_low, model, urn, cat, has_shipped, has_user, loaded_count, loaded_name))

    total = len(candidates)
    top = heapq.nsmallest(capped, candidates)
    return {
        "query": q,
        "total": total,
        "limit": capped,
        "market_count": len(market_models),
        "items": [
            {
                "model": model,
                "urn": urn,
                "category": cat,
                "spec_url": spec_page_url(model, urn) or f"https://home.miot-spec.com/spec/{model}",
                "has_shipped": has_shipped,
                "has_user": has_user,
                "count": loaded_count,
                "name": loaded_name,
            }
            for _, _, model, urn, cat, has_shipped, has_user, loaded_count, loaded_name in top
        ],
    }
