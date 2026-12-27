"""Persist router per-device p50 latency seeds across Home Assistant restarts."""
from __future__ import annotations

import logging
import math
import time
import weakref
from collections.abc import Mapping
from typing import Any

from ..const import DOMAIN

_LOG = logging.getLogger(__name__)

STORE_VERSION = 1
STORE_KEY = f"{DOMAIN}.latency_seeds"
_CACHE_KEY = f"{DOMAIN}._latency_store_cache"
_LAST_SAVE_KEY = f"{DOMAIN}._latency_last_save"
DEFAULT_SEED_TTL_S = 7 * 86400.0
_LAST_SAVE_FALLBACK: weakref.WeakKeyDictionary[Any, float] = weakref.WeakKeyDictionary()


def _get_last_save_mono(hass: Any) -> float | None:
    if hass is None:
        return None
    data = getattr(hass, "data", None)
    if isinstance(data, dict):
        val = data.get(_LAST_SAVE_KEY)
        return float(val) if isinstance(val, (int, float)) and not isinstance(val, bool) else None
    try:
        return _LAST_SAVE_FALLBACK.get(hass)
    except TypeError:
        return None


def _set_last_save_mono(hass: Any, ts: float) -> None:
    if hass is None:
        return
    data = getattr(hass, "data", None)
    if isinstance(data, dict):
        data[_LAST_SAVE_KEY] = ts
        return
    try:
        _LAST_SAVE_FALLBACK[hass] = ts
    except TypeError:
        pass


def _valid_ms(ms_val: Any) -> float | None:
    if isinstance(ms_val, bool) or not isinstance(ms_val, (int, float)):
        return None
    ms = float(ms_val)
    if not math.isfinite(ms) or ms <= 0.0 or ms > 5000.0:
        return None
    return ms


_STALE_80_PREFIXES = ("gateway_root", "xiaomihub", "miio_lan", "central_mips", "esphome_mesh")


def _reject_stale_path_seed(sname: str, did: str, ms: float) -> bool:
    if (ms >= 80.0 and sname.startswith(_STALE_80_PREFIXES)) or (
        ms >= 80.0 and did.startswith("haier:")
    ):
        return True
    return (
        ms < 0.35
        and sname != "xiaomihub@link-unix"
        and (sname.startswith("miio_lan") or ":" in did)
    )


def _get_cache(hass: Any) -> list[Any] | None:
    data = getattr(hass, "data", None)
    if not isinstance(data, dict):
        return None
    entry = data.get(_CACHE_KEY)
    if not isinstance(entry, list) or len(entry) != 4:
        entry = [None, None, None, None]
        data[_CACHE_KEY] = entry
    return entry


def _make_store(hass: Any) -> Any | None:
    if hass is None:
        return None
    cache = _get_cache(hass)
    if cache is not None and cache[0] is not None:
        return cache[0]
    try:
        from homeassistant.helpers.storage import Store

        store = Store(hass, STORE_VERSION, STORE_KEY)
    except Exception as err:
        _LOG.debug("latency seed store unavailable: %s", type(err).__name__)
        return None
    if cache is not None:
        cache[0] = store
    return store


def _seeds_within_epsilon(
    cur: Mapping[str, Mapping[str, float]],
    prev: Mapping[str, Mapping[str, float]] | None,
    *,
    abs_tol_ms: float = 1.0,
    rel_tol: float = 0.20,
) -> bool:
    if prev is None:
        return False
    if len(cur) != len(prev) or cur.keys() != prev.keys():
        return False
    for did, by_path in cur.items():
        prev_path = prev.get(did)
        if prev_path is None or len(by_path) != len(prev_path) or by_path.keys() != prev_path.keys():
            return False
        for sname, ms in by_path.items():
            prev_ms = prev_path.get(sname)
            if (
                prev_ms is None
                or isinstance(ms, bool)
                or isinstance(prev_ms, bool)
                or not isinstance(ms, (int, float))
                or not isinstance(prev_ms, (int, float))
            ):
                return False
            cur_f = float(ms)
            prev_f = float(prev_ms)
            if not math.isfinite(cur_f) or not math.isfinite(prev_f):
                return False
            if abs(cur_f - prev_f) > max(abs_tol_ms, abs(prev_f) * rel_tol):
                return False
    return True


def _op_seeds_within_epsilon(
    cur: Mapping[str, Mapping[str, Mapping[str, float]]],
    prev: Mapping[str, Mapping[str, Mapping[str, float]]] | None,
    *,
    abs_tol_ms: float = 1.0,
    rel_tol: float = 0.20,
) -> bool:
    if prev is None:
        return not cur
    if len(cur) != len(prev) or cur.keys() != prev.keys():
        return False
    for did, by_path in cur.items():
        prev_path = prev.get(did)
        if prev_path is None or not _seeds_within_epsilon(
            by_path, prev_path, abs_tol_ms=abs_tol_ms, rel_tol=rel_tol
        ):
            return False
    return True


def _apply_op_seeds(router: Any, op_seeds: Mapping[str, Mapping[str, Mapping[str, float]]]) -> int:
    """Apply per-(stats_name, did, op) latency seeds onto *router* without inflating ok counters."""
    custom_fn = getattr(router, "seed_op_latencies", None)
    if callable(custom_fn):
        return int(custom_fn(op_seeds))

    ostats_fn = getattr(router, "_ostats", None)
    stats_fn = getattr(router, "_stats", None)
    if callable(ostats_fn) and callable(stats_fn):
        cfg = getattr(router, "config", None)
        min_samples = int(getattr(cfg, "min_samples", 1) or 1) if cfg is not None else 1
        n_samples = max(1, min(min_samples, 3))
        path_stats_map = getattr(router, "_path_stats", None)
        op_stats_map = getattr(router, "_op_stats", None)
        has_op_map = isinstance(op_stats_map, Mapping)
        has_path_map = isinstance(path_stats_map, Mapping)
        seeded = 0
        for did, by_path in op_seeds.items():
            for sname, by_op in by_path.items():
                for op, ms in by_op.items():
                    if has_op_map:
                        cur_op = op_stats_map.get((sname, did, op))
                        if cur_op is not None and getattr(cur_op, "samples", 0) > 0:
                            continue
                    ops = ostats_fn(sname, did, op)
                    for _ in range(n_samples):
                        ops.add_latency(ms)
                    if op == "read":
                        cur_p = path_stats_map.get((sname, did)) if has_path_map else None
                        if cur_p is None or getattr(cur_p, "samples", 0) == 0:
                            ps = stats_fn(sname, did)
                            for _ in range(n_samples):
                                ps.add_latency(ms)
                    seeded += 1
        return seeded

    seed_fn = getattr(router, "seed_latencies", None)
    if callable(seed_fn):
        flat: dict[str, dict[str, float]] = {}
        for did, by_path in op_seeds.items():
            for sname, by_op in by_path.items():
                val = by_op.get("read")
                if val is None and by_op:
                    val = next(iter(by_op.values()))
                if val is not None:
                    flat.setdefault(did, {})[sname] = val
        return int(seed_fn(flat)) if flat else 0
    return 0


def _ingest_op_map(
    op_filtered: dict[str, dict[str, dict[str, float]]],
    did: str,
    sname: str,
    by_op: Mapping[Any, Any],
) -> None:
    by_did = op_filtered.get(did)
    by_sn = by_did.get(sname) if by_did is not None else None
    for op, op_ms_raw in by_op.items():
        if not isinstance(op, str) or not op:
            continue
        ms = _valid_ms(op_ms_raw)
        if ms is None or _reject_stale_path_seed(sname, did, ms):
            continue
        if by_did is None:
            by_did = op_filtered[did] = {}
        if by_sn is None:
            by_sn = by_did[sname] = {}
        by_sn[op] = ms


async def async_load_seeds(
    hass: Any,
    router: Any,
    *,
    ttl_s: float = DEFAULT_SEED_TTL_S,
    now: float | None = None,
) -> int:
    """Load persisted latency seeds (flat or per-(stats_name, did, op) with TTL) into ``router``."""
    seed_fn = getattr(router, "seed_latencies", None)
    if not callable(seed_fn) and not callable(getattr(router, "seed_op_latencies", None)):
        return 0
    store = _make_store(hass)
    if store is None:
        return 0
    try:
        data = await store.async_load()
    except Exception as err:
        _LOG.debug("latency seed load failed: %s", type(err).__name__)
        return 0
    if not isinstance(data, Mapping):
        return 0

    saved_at = data.get("saved_at")
    if (
        ttl_s > 0
        and not isinstance(saved_at, bool)
        and isinstance(saved_at, (int, float))
        and math.isfinite(float(saved_at))
    ):
        now_ts = time.time() if now is None else float(now)
        if now_ts - float(saved_at) > ttl_s:
            _LOG.debug("ignoring expired router latency seeds (age=%.1fs)", now_ts - float(saved_at))
            return 0

    flat_filtered: dict[str, dict[str, float]] = {}
    op_filtered: dict[str, dict[str, dict[str, float]]] = {}

    seeds = data.get("seeds")
    if isinstance(seeds, Mapping):
        for did, by_path in seeds.items():
            if not isinstance(did, str) or not did or not isinstance(by_path, Mapping):
                continue
            flat_by_did = flat_filtered.get(did)
            for sname, val in by_path.items():
                if not isinstance(sname, str) or not sname:
                    continue
                if isinstance(val, Mapping):
                    _ingest_op_map(op_filtered, did, sname, val)
                else:
                    ms = _valid_ms(val)
                    if ms is None or _reject_stale_path_seed(sname, did, ms):
                        continue
                    if flat_by_did is None:
                        flat_by_did = flat_filtered[did] = {}
                    flat_by_did[sname] = ms

    raw_op_seeds = data.get("op_seeds")
    if isinstance(raw_op_seeds, Mapping):
        for did, by_path in raw_op_seeds.items():
            if not isinstance(did, str) or not did or not isinstance(by_path, Mapping):
                continue
            for sname, by_op in by_path.items():
                if not isinstance(sname, str) or not sname or not isinstance(by_op, Mapping):
                    continue
                _ingest_op_map(op_filtered, did, sname, by_op)

    if not flat_filtered and not op_filtered:
        return 0

    count = 0
    if op_filtered:
        try:
            count += _apply_op_seeds(router, op_filtered)
        except Exception as err:
            _LOG.debug("op latency seed apply failed: %s", type(err).__name__)
    if flat_filtered and callable(seed_fn):
        try:
            count += int(seed_fn(flat_filtered))
        except Exception as err:
            _LOG.debug("latency seed apply failed: %s", type(err).__name__)
    cache = _get_cache(hass)
    if cache is not None:
        cache[1] = {str(d): dict(p) for d, p in flat_filtered.items()}
        cache[2] = (
            {str(d): {str(s): dict(o) for s, o in p.items()} for d, p in op_filtered.items()}
            if op_filtered
            else None
        )
        cache[3] = (
            float(saved_at)
            if not isinstance(saved_at, bool)
            and isinstance(saved_at, (int, float))
            and math.isfinite(float(saved_at))
            else None
        )
    _LOG.debug("loaded %d router latency seed(s)", count)
    return count


def _export_router_op_seeds(router: Any) -> dict[str, dict[str, dict[str, float]]]:
    custom_fn = getattr(router, "export_op_latency_seeds", None)
    if callable(custom_fn):
        res = custom_fn()
        return dict(res) if isinstance(res, Mapping) else {}
    op_stats = getattr(router, "_op_stats", None)
    if not isinstance(op_stats, Mapping):
        return {}
    out: dict[str, dict[str, dict[str, float]]] = {}
    for key, ps in op_stats.items():
        if not isinstance(key, tuple) or len(key) != 3:
            continue
        sname, did, op = key
        if not did or not sname or not op or getattr(ps, "samples", 0) < 1:
            continue
        p50 = ps.p50() if callable(getattr(ps, "p50", None)) else None
        ms = _valid_ms(p50)
        if ms is not None:
            did_s = str(did)
            sname_s = str(sname)
            by_did = out.get(did_s)
            if by_did is None:
                by_did = out[did_s] = {}
            by_sn = by_did.get(sname_s)
            if by_sn is None:
                by_sn = by_did[sname_s] = {}
            by_sn[str(op)] = max(0.01, round(ms, 2))
    return out


async def async_save_seeds(
    hass: Any,
    router: Any,
    *,
    include_op_seeds: bool = False,
    saved_at: float | None = None,
    min_interval_s: float = 0.0,
) -> int:
    """Export measured router p50 latencies and persist non-empty seeds to HA storage."""
    if min_interval_s > 0.0 and hass is not None:
        last_ts = _get_last_save_mono(hass)
        if last_ts is not None and (time.monotonic() - last_ts) < float(min_interval_s):
            return 0
    export_fn = getattr(router, "export_latency_seeds", None)
    if not callable(export_fn):
        return 0
    try:
        seeds = export_fn()
    except Exception as err:
        _LOG.debug("latency seed export failed: %s", type(err).__name__)
        return 0
    op_seeds: dict[str, dict[str, dict[str, float]]] = {}
    if include_op_seeds or callable(getattr(router, "export_op_latency_seeds", None)):
        try:
            op_seeds = _export_router_op_seeds(router)
        except Exception as err:
            _LOG.debug("op latency seed export failed: %s", type(err).__name__)
            op_seeds = {}
    if (not isinstance(seeds, Mapping) or not seeds) and not op_seeds:
        return 0
    seeds_dict = dict(seeds) if isinstance(seeds, Mapping) else {}
    save_ts: float | None = None
    if saved_at is not None or op_seeds or include_op_seeds:
        save_ts = time.time() if saved_at is None else float(saved_at)
    cache = _get_cache(hass)
    if cache is not None and cache[1] is not None:
        same_seeds = _seeds_within_epsilon(seeds_dict, cache[1])
        same_ops = _op_seeds_within_epsilon(op_seeds, cache[2])
        if saved_at is not None:
            ts_ok = cache[3] == save_ts
        else:
            ts_ok = save_ts is None or (
                cache[3] is not None and abs(save_ts - float(cache[3])) < 3 * 86400.0
            )
        if same_seeds and same_ops and ts_ok:
            return 0
    store = _make_store(hass)
    if store is None:
        return 0

    payload: dict[str, Any] = {"seeds": seeds_dict}
    if op_seeds:
        payload["op_seeds"] = op_seeds
    if save_ts is not None:
        payload["saved_at"] = save_ts
    try:
        await store.async_save(payload)
    except Exception as err:
        _LOG.debug("latency seed save failed: %s", type(err).__name__)
        return 0
    if hass is not None:
        _set_last_save_mono(hass, time.monotonic())
    if cache is not None:
        cache[1] = {str(d): dict(p) for d, p in seeds_dict.items() if isinstance(p, Mapping)}
        cache[2] = (
            {str(d): {str(s): dict(o) for s, o in p.items()} for d, p in op_seeds.items()}
            if op_seeds
            else None
        )
        cache[3] = save_ts
    count = sum(len(v) for v in payload["seeds"].values() if isinstance(v, Mapping))
    _LOG.debug("saved %d router latency seed(s) across %d device(s)", count, len(payload["seeds"]))
    return count
