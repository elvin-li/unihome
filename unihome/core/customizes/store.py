"""Load the shipped customization data and look up the entries for a model."""
from __future__ import annotations

import fnmatch
import gzip
import json
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from unihome.core.customizes.names import has_glob, pattern_specificity


def _norm_opts(opts: dict[str, Any]) -> dict[str, Any]:
    from unihome.core.customizes.importer import _norm_opts as _impl

    return _impl(opts)

DATA_FILE = Path(__file__).with_name("data") / "miot_customizes.json"
_SHIPPED_LOCK = threading.RLock()
_PLAN_CACHE_MAX = 256       # distinct (model, spec shape) plans kept per Customizes object

# keys whose list values are replaced, not unioned, when several patterns match
_REPLACE_LISTS = frozenset({"chunk_coordinators", "open_texts", "close_texts"})

_specificity = pattern_specificity


def _clone(v: Any) -> Any:
    if isinstance(v, Mapping):
        return {k: _clone(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_clone(x) for x in v]
    return v


def _union(a: list[Any], b: list[Any]) -> list[Any]:
    """``a`` then the items of ``b`` not already in it."""
    try:
        return list(dict.fromkeys([*a, *b]))
    except TypeError:          # dict items (append_converters): compare by value, own copies
        out: list[Any] = []
        for x in (*a, *b):
            if x not in out:
                out.append(x)
        return _clone(out)


def _merge_opts(into: dict[str, Any], new: Mapping[str, Any]) -> None:
    for k, v in new.items():
        if isinstance(v, list) and isinstance(into.get(k), list) and k not in _REPLACE_LISTS:
            into[k] = _union(into[k], v)
        else:
            into[k] = _clone(v) if isinstance(v, (list, Mapping)) else v


def _compile_glob(pat: str) -> tuple[str, int, int, str, str]:
    """Classify a glob pattern into ``(pattern, specificity, kind, arg_lower, pattern_lower)``.

    kind: 0=fnmatch, 1=startswith, 2=endswith, 3=substring.
    """
    spec_score = len(pat.replace("*", "").replace("?", ""))
    pat_low = pat.lower()
    if "?" not in pat_low and "[" not in pat_low:
        stars = pat_low.count("*")
        if stars == 1:
            if pat_low.endswith("*"):
                return (pat, spec_score, 1, pat_low[:-1], pat_low)
            if pat_low.startswith("*"):
                return (pat, spec_score, 2, pat_low[1:], pat_low)
        elif stars == 2 and pat_low.startswith("*") and pat_low.endswith("*"):
            return (pat, spec_score, 3, pat_low[1:-1], pat_low)
    return (pat, spec_score, 0, pat_low, pat_low)


@dataclass(slots=True)
class Customizes:
    """Model wide and per entity options, keyed by model name or glob."""

    models: dict[str, dict[str, Any]] = field(default_factory=dict)
    entities: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)
    global_converters: list[dict[str, Any]] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)

    # lookup caches; the tables are read only once built (with_user() makes a new object)
    _globs: dict[int, tuple[Mapping[str, Any], int, list[tuple[str, int, int, str, str]], dict[str, list[str]]]] = field(
        default_factory=dict, init=False, repr=False, compare=False)
    _hits: dict[tuple[int, str], list[str]] = field(default_factory=dict, init=False, repr=False, compare=False)
    _lock: threading.RLock = field(default_factory=threading.RLock, init=False, repr=False, compare=False)
    # per (model, spec shape) plans built by customizes.apply; bounded, dropped with this object
    _plans: dict[Any, Any] = field(default_factory=dict, init=False, repr=False, compare=False)
    # finished entity lists per (spec object, model); same bound, dropped with this object
    _ents: dict[Any, Any] = field(default_factory=dict, init=False, repr=False, compare=False)
    _known_models: list[str] | None = field(default=None, init=False, repr=False, compare=False)

    # -- lookup

    def _table_index(
        self, table: Mapping[str, Any]
    ) -> tuple[list[tuple[str, int, int, str, str]], dict[str, list[str]]]:
        """Build compiled globs and case-folded exact key lists for ``table``."""
        got = self._globs.get(id(table))
        if got is not None and got[0] is table and got[1] == len(table):
            return got[2], got[3]
        idx: list[tuple[str, int, int, str, str]] = []
        lower_map: dict[str, list[str]] = {}
        for pat in table:
            lower_map.setdefault(pat.lower(), []).append(pat)
            if has_glob(pat):
                idx.append(_compile_glob(pat))
        self._globs[id(table)] = (table, len(table), idx, lower_map)
        self._hits = {k: v for k, v in self._hits.items() if k[0] != id(table)}
        return idx, lower_map

    def _ordered(self, model: str, table: Mapping[str, Any]) -> list[Any]:
        """Values of every key matching ``model`` (case-insensitive), exact match last."""
        with self._lock:
            idx, lower_map = self._table_index(table)
            key = (id(table), model)
            pats = self._hits.get(key)
            if pats is None:
                model_low = model.lower()
                hits: list[tuple[int, str]] = []
                for pat, s, kind, arg_low, pat_low in idx:
                    if pat_low == model_low:
                        continue
                    if kind == 1:
                        matched = model_low.startswith(arg_low)
                    elif kind == 2:
                        matched = model_low.endswith(arg_low)
                    elif kind == 3:
                        matched = arg_low in model_low
                    else:
                        matched = fnmatch.fnmatchcase(model_low, pat_low)
                    if matched:
                        hits.append((s, pat))
                hits.sort(key=lambda t: t[0])           # stable: table order among equal scores
                pats = [pat for _, pat in hits]
                for pat in lower_map.get(model_low, ()):
                    if pat != model:
                        pats.append(pat)
                if model in table:
                    pats.append(model)                  # exact match wins
                if len(self._hits) > 4096:
                    self._hits.clear()
                self._hits[key] = pats
            return [table[p] for p in pats]

    def model_options(self, model: str) -> dict[str, Any]:
        """Merged model wide options; more specific patterns win, lists are unioned."""
        out: dict[str, Any] = {}
        for opts in self._ordered(model, self.models):
            _merge_opts(out, opts)
        return out

    def entity_options(self, model: str) -> dict[str, dict[str, Any]]:
        """``{property name pattern: options}`` merged over all matching model patterns."""
        out: dict[str, dict[str, Any]] = {}
        for table in self._ordered(model, self.entities):
            for prop, opts in table.items():
                _merge_opts(out.setdefault(prop, {}), opts)
        return out

    def cached_plan(self, key: Any) -> Any | None:
        with self._lock:
            return self._plans.get(key)

    def store_plan(self, key: Any, value: Any) -> None:
        with self._lock:
            if len(self._plans) >= _PLAN_CACHE_MAX:
                self._plans.clear()
            self._plans[key] = value

    def cached_ents(self, key: Any) -> Any | None:
        with self._lock:
            return self._ents.get(key)

    def store_ents(self, key: Any, value: Any) -> None:
        with self._lock:
            if len(self._ents) >= _PLAN_CACHE_MAX:
                self._ents.clear()
            self._ents[key] = value

    def clear_caches(self) -> None:
        """Release cached glob indices, plan entries, and entity lists."""
        with self._lock:
            self._globs.clear()
            self._hits.clear()
            self._plans.clear()
            self._ents.clear()
            self._known_models = None

    def has_model(self, model: str) -> bool:
        return bool(self._ordered(model, self.models) or self._ordered(model, self.entities))

    def known_models(self) -> list[str]:
        """Exact model names (no globs) that have any customization."""
        with self._lock:
            cached = self._known_models
            if cached is None:
                names = {m for m in (*self.models, *self.entities) if not has_glob(m)}
                cached = self._known_models = sorted(names)
            return list(cached)

    # -- layering

    def with_user(self, user: Mapping[str, Mapping[str, Any]] | None) -> Customizes:
        """Copy with user overrides merged on top (most specific wins last).

        ``user`` has the same shape as upstream ``device_customizes``: ``{model: {key: value}}``,
        where list values may be comma separated strings and a ``model:prop`` key holds
        per-entity options.
        """
        if not user:
            return self
        models = {k: dict(v) for k, v in self.models.items()}
        model_lower: dict[str, list[str]] = {}
        for k in models:
            if not has_glob(k):
                model_lower.setdefault(k.lower(), []).append(k)
        entities = {m: {p: dict(o) for p, o in e.items()} for m, e in self.entities.items()}
        entity_lower: dict[str, list[str]] = {}
        for m in entities:
            if not has_glob(m):
                entity_lower.setdefault(m.lower(), []).append(m)
        for key, opts in user.items():
            if not isinstance(opts, Mapping):
                continue
            model, sep, prop = str(key).partition(":")
            clean = _norm_opts(dict(opts))
            if sep:
                if not has_glob(model):
                    matches = entity_lower.get(model.lower(), [])
                    if matches and (len(matches) > 1 or matches[0] != model):
                        merged_e: dict[str, dict[str, Any]] = {}
                        for old_m in matches:
                            for ep, eo in entities.pop(old_m, {}).items():
                                _merge_opts(merged_e.setdefault(ep, {}), eo)
                        entities[model] = merged_e
                    entity_lower[model.lower()] = [model]
                _merge_opts(entities.setdefault(model, {}).setdefault(prop, {}), clean)
            else:
                if not has_glob(model):
                    matches = model_lower.get(model.lower(), [])
                    if matches and (len(matches) > 1 or matches[0] != model):
                        merged_m: dict[str, Any] = {}
                        for old_k in matches:
                            merged_m.update(models.pop(old_k, {}))
                        models[model] = merged_m
                    model_lower[model.lower()] = [model]
                # user values replace shipped lists of the same key (explicit intent)
                cur = models.setdefault(model, {})
                cur.update(_clone(clean))
        return Customizes(models, entities, self.global_converters, self.meta)


def parse(doc: Mapping[str, Any]) -> Customizes:
    """Build :class:`Customizes` from a data document. Option values are normalised
    (comma separated strings to lists), so hand written documents work like the shipped one."""
    if not isinstance(doc, Mapping):
        return Customizes()
    raw_models = doc.get("models")
    models = ({str(k): _norm_opts(dict(v)) for k, v in raw_models.items() if isinstance(v, Mapping)}
              if isinstance(raw_models, Mapping) else {})
    raw_entities = doc.get("entities")
    entities: dict[str, dict[str, dict[str, Any]]] = {}
    if isinstance(raw_entities, Mapping):
        for m, e in raw_entities.items():
            if isinstance(e, Mapping):
                entities[str(m)] = {str(p): _norm_opts(dict(o)) for p, o in e.items() if isinstance(o, Mapping)}
    raw_gc = doc.get("global_converters")
    gc = [dict(x) for x in raw_gc if isinstance(x, Mapping)] if isinstance(raw_gc, list) else []
    raw_meta = doc.get("meta")
    meta = dict(raw_meta) if isinstance(raw_meta, Mapping) else {}
    return Customizes(models=models, entities=entities, global_converters=gc, meta=meta)


_USER_OVERRIDES: dict[str, dict[str, Any]] = {}
_USER_GEN = 0                       # bumped by set_user_customizes
_LAYERED: tuple[Customizes, int, Customizes] | None = None   # (base, generation, base + user)


def set_user_customizes(user: Mapping[str, Mapping[str, Any]] | None) -> dict[str, dict[str, Any]]:
    """Store user model/entity customization overrides in process memory."""
    global _USER_GEN, _LAYERED
    with _SHIPPED_LOCK:
        _USER_OVERRIDES.clear()
        _USER_GEN += 1
        _LAYERED = None
        if isinstance(user, Mapping):
            for k, v in user.items():
                if isinstance(v, Mapping):
                    _USER_OVERRIDES[str(k)] = dict(v)
        return {k: dict(v) for k, v in _USER_OVERRIDES.items()}


def get_user_customizes() -> dict[str, dict[str, Any]]:
    """Return a shallow copy of current user customization overrides."""
    with _SHIPPED_LOCK:
        return {k: dict(v) for k, v in _USER_OVERRIDES.items()}


def shipped_summary() -> dict[str, Any]:
    """Return metadata & known shipped model list without cloning full tables."""
    base = _shipped()
    known = base.known_models()
    return {
        "model_count": len(known),
        "pattern_count": len(base.models),
        "entity_pattern_count": len(base.entities),
        "meta": dict(base.meta),
        "models": known,
    }


@lru_cache(maxsize=1)
def _shipped_cached() -> Customizes:
    try:
        try:
            with open(DATA_FILE, "rb") as fh:
                doc = json.load(fh)
        except FileNotFoundError:
            gz_file = DATA_FILE.with_suffix(".json.gz")
            try:
                with gzip.open(gz_file, "rb") as fh:
                    doc = json.load(fh)
            except FileNotFoundError:
                doc = {}
    except (OSError, ValueError, RecursionError):
        return Customizes()
    if not isinstance(doc, dict):
        return Customizes()
    models = doc.get("models")
    entities = doc.get("entities")
    global_converters = doc.get("global_converters")
    meta = doc.get("meta")
    return Customizes(
        models=models if isinstance(models, dict) else {},
        entities=entities if isinstance(entities, dict) else {},
        global_converters=global_converters if isinstance(global_converters, list) else [],
        meta=meta if isinstance(meta, dict) else {},
    )


def _shipped() -> Customizes:
    with _SHIPPED_LOCK:
        return _shipped_cached()


_shipped.cache_info = _shipped_cached.cache_info  # type: ignore[attr-defined]
_shipped.cache_clear = _shipped_cached.cache_clear  # type: ignore[attr-defined]


def load_customizes(user: Mapping[str, Mapping[str, Any]] | None = None) -> Customizes:
    """The shipped data, optionally with user overrides layered on top."""
    global _LAYERED
    base = _shipped()
    if user is not None:
        return base.with_user(user) if user else base
    with _SHIPPED_LOCK:
        if not _USER_OVERRIDES:
            return base
        # Shared until set_user_customizes changes the stored user overrides.
        got = _LAYERED
        if got is not None and got[0] is base and got[1] == _USER_GEN:
            return got[2]
        layered = base.with_user(_USER_OVERRIDES)
        _LAYERED = (base, _USER_GEN, layered)
        return layered


def clear_caches() -> None:
    """Release pinned spec/entity/glob caches on cached Customizes without dropping shipped data."""
    with _SHIPPED_LOCK:
        if _shipped_cached.cache_info().currsize > 0:
            _shipped_cached().clear_caches()
        if _LAYERED is not None:
            _LAYERED[2].clear_caches()


def clear_shipped_cache() -> None:
    """Release the cached shipped customization table to reclaim RAM when idle."""
    global _LAYERED
    with _SHIPPED_LOCK:
        if _shipped_cached.cache_info().currsize > 0:
            _shipped_cached().clear_caches()
        if _LAYERED is not None:
            _LAYERED[2].clear_caches()
        _LAYERED = None
        _shipped_cached.cache_clear()
    from unihome.core.customizes.catalog import clear_market_index_cache
    from unihome.core.customizes.names import clear_caches as clear_name_caches

    clear_market_index_cache()
    clear_name_caches()
