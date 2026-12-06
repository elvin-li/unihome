"""Persist router per-device p50 latency seeds across Home Assistant restarts."""
from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from ..const import DOMAIN

_LOG = logging.getLogger(__name__)

STORE_VERSION = 1
STORE_KEY = f"{DOMAIN}.latency_seeds"


def _make_store(hass: Any) -> Any | None:
    if hass is None:
        return None
    try:
        from homeassistant.helpers.storage import Store

        return Store(hass, STORE_VERSION, STORE_KEY)
    except Exception as err:
        _LOG.debug("latency seed store unavailable: %s", type(err).__name__)
        return None


async def async_load_seeds(hass: Any, router: Any) -> int:
    """Load persisted latency seeds from HA storage into ``router``."""
    seed_fn = getattr(router, "seed_latencies", None)
    if not callable(seed_fn):
        return 0
    store = _make_store(hass)
    if store is None:
        return 0
    try:
        data = await store.async_load()
    except Exception as err:
        _LOG.debug("latency seed load failed: %s", type(err).__name__)
        return 0
    seeds = data.get("seeds") if isinstance(data, Mapping) else None
    if not isinstance(seeds, Mapping) or not seeds:
        return 0
    filtered: dict[str, dict[str, Any]] = {}
    for did, by_path in seeds.items():
        if not isinstance(by_path, Mapping):
            continue
        kept: dict[str, Any] = {}
        for sname, ms_val in by_path.items():
            if (
                isinstance(sname, str)
                and sname.startswith("gateway_root")
                and not isinstance(ms_val, bool)
                and isinstance(ms_val, (int, float))
                and float(ms_val) >= 2500.0
            ):
                continue
            if (
                isinstance(did, str)
                and did.startswith("haier:")
                and not isinstance(ms_val, bool)
                and isinstance(ms_val, (int, float))
                and float(ms_val) >= 500.0
            ):
                continue
            kept[sname] = ms_val
        if kept:
            filtered[did] = kept
    if not filtered:
        return 0
    try:
        count = int(seed_fn(filtered))
    except Exception as err:
        _LOG.debug("latency seed apply failed: %s", type(err).__name__)
        return 0
    _LOG.debug("loaded %d router latency seed(s)", count)
    return count


async def async_save_seeds(hass: Any, router: Any) -> int:
    """Export measured router p50 latencies and persist non-empty seeds to HA storage."""
    export_fn = getattr(router, "export_latency_seeds", None)
    if not callable(export_fn):
        return 0
    try:
        seeds = export_fn()
    except Exception as err:
        _LOG.debug("latency seed export failed: %s", type(err).__name__)
        return 0
    if not isinstance(seeds, Mapping) or not seeds:
        return 0
    store = _make_store(hass)
    if store is None:
        return 0
    try:
        await store.async_save({"seeds": dict(seeds)})
    except Exception as err:
        _LOG.debug("latency seed save failed: %s", type(err).__name__)
        return 0
    count = sum(len(v) for v in seeds.values() if isinstance(v, Mapping))
    _LOG.debug("saved %d router latency seed(s) across %d device(s)", count, len(seeds))
    return count
