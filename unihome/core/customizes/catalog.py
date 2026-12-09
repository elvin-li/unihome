"""Bundled full-market MIoT model index (``model -> urn``) and search helpers."""
from __future__ import annotations

import gzip
import heapq
import itertools
import json
import logging
import threading
from collections.abc import Iterable, Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any

_LOG = logging.getLogger(__name__)

MARKET_INDEX_FILE = Path(__file__).with_name("data") / "miot_models.json.gz"
_INDEX_LOCK = threading.RLock()


@lru_cache(maxsize=1)
def _load_market_index_cached() -> tuple[dict[str, str], dict[str, Any]]:
    """Load the compressed released MIoT model index from disk (empty on missing/corrupt)."""
    try:
        with gzip.open(MARKET_INDEX_FILE, "rt", encoding="utf-8") as f:
            doc = json.load(f)
    except FileNotFoundError:
        return {}, {}
    except (OSError, ValueError) as exc:
        _LOG.warning("unreadable bundled market index %s: %s", MARKET_INDEX_FILE.name, type(exc).__name__)
        return {}, {}
    if not isinstance(doc, dict):
        return {}, {}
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
    return models, meta


def load_market_index() -> tuple[dict[str, str], dict[str, Any]]:
    """Thread-safe cached loader for the compressed released MIoT model index."""
    with _INDEX_LOCK:
        return _load_market_index_cached()


load_market_index.cache_info = _load_market_index_cached.cache_info  # type: ignore[attr-defined]
load_market_index.cache_clear = _load_market_index_cached.cache_clear  # type: ignore[attr-defined]


def clear_market_index_cache() -> None:
    """Release the cached bundled market index to reclaim memory when idle."""
    with _INDEX_LOCK:
        _load_market_index_cached.cache_clear()
        _market_search_rows.cache_clear()


clear_market_cache = clear_market_index_cache


@lru_cache(maxsize=1)
def _market_search_rows() -> tuple[tuple[str, str, str, str, str, str], ...]:
    """Precompute lowercase search fields ``(model, m_low, urn, cat, hay_base, pname)``."""
    from .product_names import load_product_names

    market_models, _ = load_market_index()
    zh_map, en_map = load_product_names()
    rows: list[tuple[str, str, str, str, str, str]] = []
    for model, urn in market_models.items():
        m_low = model.lower()
        cat = _category_from_urn(urn)
        pn_zh = zh_map.get(model) or ""
        pn_en = en_map.get(model) or ""
        pname = pn_zh or pn_en
        parts = [m_low, cat.lower()]
        if pn_zh:
            parts.append(pn_zh.lower())
        if pn_en and pn_en.lower() != pn_zh.lower():
            parts.append(pn_en.lower())
        rows.append((model, m_low, urn, cat, " ".join(parts), pname))
    return tuple(rows)


def bundled_model_urn(model: str) -> str | None:
    """Return the bundled MIoT spec URN for *model*, or ``None`` if absent."""
    if not model:
        return None
    models, _ = load_market_index()
    return models.get(model)


def market_catalog_summary() -> dict[str, Any]:
    """Return compact metadata for the bundled market catalog."""
    models, meta = load_market_index()
    return {
        "model_count": len(models),
        "meta": dict(meta),
    }


def _category_from_urn(urn: str) -> str:
    """Extract the device category slot from ``urn:miot-spec-v2:device:<category>:...``."""
    parts = urn.split(":")
    if len(parts) >= 4 and parts[2] == "device":
        return parts[3]
    return ""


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
        extra_rows = tuple(
            (
                m,
                m.lower(),
                "",
                "",
                " ".join(
                    p for p in (m.lower(), (zh_map.get(m) or "").lower(), (en_map.get(m) or "").lower()) if p
                ),
                zh_map.get(m) or en_map.get(m) or "",
            )
            for m in extras
        )
    else:
        extra_rows = ()
    candidates: list[
        tuple[int, str, str, str, str, bool, bool, int, str]
    ] = []
    for model, m_low, urn, cat, hay_base, pname in itertools.chain(_market_search_rows(), extra_rows):
        loc = get_loaded(model) if get_loaded is not None else None
        if loc:
            loaded_count = int(loc.get("count") or 0)
            loaded_name = str(loc.get("name") or "") or pname
        else:
            loaded_count = 0
            loaded_name = pname

        if tokens:
            hay = f"{hay_base} {loaded_name.lower()}" if loaded_name and loaded_name != pname else hay_base
            if single_tok is not None:
                if single_tok not in hay:
                    continue
            else:
                matched = True
                for tok in tokens:
                    if tok not in hay:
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
