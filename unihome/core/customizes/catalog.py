"""Bundled full-market MIoT model index (``model -> urn``) and search helpers."""
from __future__ import annotations

import gzip
import heapq
import itertools
import json
import logging
from collections.abc import Iterable, Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any

_LOG = logging.getLogger(__name__)

MARKET_INDEX_FILE = Path(__file__).with_name("data") / "miot_models.json.gz"


@lru_cache(maxsize=1)
def load_market_index() -> tuple[dict[str, str], dict[str, Any]]:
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
    models = (
        {str(k): str(v) for k, v in raw_models.items() if isinstance(k, str) and isinstance(v, str)}
        if isinstance(raw_models, dict)
        else {}
    )
    raw_meta = doc.get("meta")
    meta = dict(raw_meta) if isinstance(raw_meta, dict) else {}
    return models, meta


def clear_market_index_cache() -> None:
    """Release the cached bundled market index to reclaim memory when idle."""
    load_market_index.cache_clear()
    _market_search_rows.cache_clear()


@lru_cache(maxsize=1)
def _market_search_rows() -> tuple[tuple[str, str, str, str, str], ...]:
    """Precompute lowercase search fields ``(model, m_low, urn, cat, hay_base)``."""
    market_models, _ = load_market_index()
    rows: list[tuple[str, str, str, str, str]] = []
    for model, urn in market_models.items():
        m_low = model.lower()
        cat = _category_from_urn(urn)
        rows.append((model, m_low, urn, cat, f"{m_low} {cat.lower()}"))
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

    extras = (shipped_set | user_set | loaded_keys) - market_models.keys()
    q = (query or "").strip()
    q_low = q.lower()
    tokens = q_low.split()
    capped = max(1, min(int(limit), 200))

    extra_rows = ((m, m.lower(), "", "", m.lower()) for m in extras)
    candidates: list[
        tuple[tuple[int, int, int, int, int, str], str, str, str, bool, bool, int, str]
    ] = []
    for model, m_low, urn, cat, hay_base in itertools.chain(_market_search_rows(), extra_rows):
        loc = loaded_map.get(model) if loaded_map else None
        if loc:
            loaded_count = int(loc.get("count") or 0)
            loaded_name = str(loc.get("name") or "")
        else:
            loaded_count = 0
            loaded_name = ""

        if tokens:
            hay = f"{hay_base} {loaded_name.lower()}" if loaded_name else hay_base
            if not all(tok in hay for tok in tokens):
                continue

        has_user = model in user_set
        has_shipped = model in shipped_set
        rank = (
            0 if q_low and m_low == q_low else 1,
            0 if q_low and m_low.startswith(q_low) else 1,
            0 if loaded_count > 0 else 1,
            0 if has_user else 1,
            0 if has_shipped else 1,
            m_low,
        )
        candidates.append((rank, model, urn, cat, has_shipped, has_user, loaded_count, loaded_name))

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
            for _, model, urn, cat, has_shipped, has_user, loaded_count, loaded_name in top
        ],
    }
