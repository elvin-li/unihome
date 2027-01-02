"""Load the shipped customization data and look up the entries for a model."""
from __future__ import annotations

import fnmatch
import gzip
import threading
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any

from unihome.core.customizes.names import has_glob, pattern_specificity
from unihome.net.jsonwire import clone_json as _clone, loads as _json_loads


from unihome.core.customizes._normalize import _norm_opts

DATA_FILE = Path(__file__).with_name("data") / "miot_customizes.json"
_DEFAULT_DATA_FILE = DATA_FILE
_SHIPPED_LOCK = threading.RLock()
_PLAN_CACHE_MAX = 256       # distinct (model, spec shape) plans kept per Customizes object

# keys whose list values are replaced, not unioned, when several patterns match
_REPLACE_LISTS = frozenset({"chunk_coordinators", "open_texts", "close_texts"})

_specificity = pattern_specificity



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


class Customizes:
    """Model wide and per entity options, keyed by model name or glob."""

    __slots__ = (
        "_entities_data",
        "_ents",
        "_globs",
        "_hits",
        "_known_models",
        "_lock",
        "_models_data",
        "_plans",
        "global_converters",
        "meta",
    )

    def __init__(
        self,
        models: dict[str, dict[str, Any]] | None = None,
        entities: dict[str, dict[str, dict[str, Any]]] | None = None,
        global_converters: list[dict[str, Any]] | None = None,
        meta: dict[str, Any] | None = None,
    ) -> None:
        self._models_data: dict[str, dict[str, Any]] = models if models is not None else {}
        self._entities_data: dict[str, dict[str, dict[str, Any]]] = entities if entities is not None else {}
        self.global_converters: list[dict[str, Any]] = global_converters if global_converters is not None else []
        self.meta: dict[str, Any] = meta if meta is not None else {}
        self._globs: dict[int, tuple[Mapping[str, Any], int, list[tuple[str, int, int, str, str]], dict[str, list[str]]]] = {}
        self._hits: dict[tuple[int, str], list[str]] = {}
        self._lock: threading.RLock = threading.RLock()
        self._plans: dict[Any, Any] = {}
        self._ents: dict[Any, Any] = {}
        self._known_models: list[str] | None = None

    @property
    def models(self) -> dict[str, dict[str, Any]]:
        return self._models_data

    @models.setter
    def models(self, value: dict[str, dict[str, Any]]) -> None:
        self._models_data = value

    @property
    def entities(self) -> dict[str, dict[str, dict[str, Any]]]:
        return self._entities_data

    @entities.setter
    def entities(self, value: dict[str, dict[str, dict[str, Any]]]) -> None:
        self._entities_data = value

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

    def _ordered_pairs(self, model: str, table: Mapping[str, Any]) -> tuple[list[tuple[str, int, Any]], list[tuple[str, Any]]]:
        """Return ``(glob_hits_with_spec, exact_hits)`` for *model* against *table*."""
        with self._lock:
            idx, lower_map = self._table_index(table)
            model_low = model.lower()
            globs: list[tuple[str, int, Any]] = []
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
                    globs.append((pat, s, table[pat]))
            globs.sort(key=lambda t: t[1])
            exacts: list[tuple[str, Any]] = []
            for pat in lower_map.get(model_low, ()):
                if pat != model:
                    exacts.append((pat, table[pat]))
            if model in table:
                exacts.append((model, table[model]))
            return globs, exacts

    def model_options(self, model: str) -> dict[str, Any]:
        """Merged model wide options; more specific patterns win, lists are unioned."""
        out: dict[str, Any] = {}
        for opts in self._ordered(model, self._models_data):
            _merge_opts(out, opts)
        return out

    def entity_options(self, model: str) -> dict[str, dict[str, Any]]:
        """``{property name pattern: options}`` merged over all matching model patterns."""
        out: dict[str, dict[str, Any]] = {}
        for table in self._ordered(model, self._entities_data):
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
        return bool(self._ordered(model, self._models_data) or self._ordered(model, self._entities_data))

    def known_models(self) -> list[str]:
        """Exact model names (no globs) that have any customization."""
        with self._lock:
            cached = self._known_models
            if cached is None:
                names = {m for m in (*self._models_data, *self._entities_data) if not has_glob(m)}
                cached = self._known_models = sorted(names)
            return list(cached)

    # -- layering

    def with_user(self, user: Mapping[str, Mapping[str, Any]] | None) -> Customizes:
        """Thin zero-clone overlay with user overrides layered on top."""
        if not user:
            return self
        u_models: dict[str, dict[str, Any]] = {}
        u_entities: dict[str, dict[str, dict[str, Any]]] = {}
        for key, opts in user.items():
            if not isinstance(opts, Mapping):
                continue
            model, sep, prop = str(key).partition(":")
            clean = _norm_opts(_clone(opts))
            if sep:
                _merge_opts(u_entities.setdefault(model, {}).setdefault(prop, {}), clean)
            else:
                _merge_opts(u_models.setdefault(model, {}), clean)
        if not u_models and not u_entities:
            return self
        return _LayeredCustomizes(self, u_models, u_entities)


class _RodataCustomizes(Customizes):
    """Zero-heap ``Customizes`` backed by Rust ``SpecStore`` ``.rodata`` + small glob tables."""

    __slots__ = (
        "_ent_exact_cache",
        "_entity_pattern_count",
        "_glob_entities",
        "_glob_models",
        "_hydrated",
        "_model_exact_cache",
        "_model_pattern_count",
        "_store",
    )

    def __init__(self, store: Any) -> None:
        bundle = store.customizes_globs() or {}
        glob_models = bundle.get("models")
        glob_entities = bundle.get("entities")
        gc = bundle.get("global_converters")
        meta = bundle.get("meta")
        super().__init__(
            models={},
            entities={},
            global_converters=gc if isinstance(gc, list) else [],
            meta=meta if isinstance(meta, dict) else {},
        )
        self._store = store
        self._glob_models: dict[str, dict[str, Any]] = glob_models if isinstance(glob_models, dict) else {}
        self._glob_entities: dict[str, dict[str, dict[str, Any]]] = (
            glob_entities if isinstance(glob_entities, dict) else {}
        )
        self._model_pattern_count = int(bundle.get("model_pattern_count", len(self._glob_models)))
        self._entity_pattern_count = int(bundle.get("entity_pattern_count", len(self._glob_entities)))
        self._model_exact_cache: dict[str, list[tuple[str, Any]]] = {}
        self._ent_exact_cache: dict[str, list[tuple[str, Any]]] = {}
        self._hydrated: Customizes | None = None

    def _hydrate(self) -> Customizes:
        with self._lock:
            if self._hydrated is None:
                models = _clone(self._glob_models)
                entities = _clone(self._glob_entities)
                for m in self.known_models():
                    low = m.lower()
                    mb = self._store.customizes_model(low)
                    if isinstance(mb, dict):
                        for pat, opts in mb.items():
                            if isinstance(opts, dict):
                                models[pat] = opts
                    eb = self._store.customizes_entities(low)
                    if isinstance(eb, dict):
                        for pat, tbl in eb.items():
                            if isinstance(tbl, dict):
                                entities[pat] = tbl
                self._hydrated = Customizes(
                    models=models,
                    entities=entities,
                    global_converters=_clone(self.global_converters),
                    meta=_clone(self.meta),
                )
            return self._hydrated

    @property
    def models(self) -> dict[str, dict[str, Any]]:
        return self._hydrate().models

    @property
    def entities(self) -> dict[str, dict[str, dict[str, Any]]]:
        return self._hydrate().entities

    _EXTRA_SHIPPED_MODELS: dict[str, dict[str, Any]] = {
        "xiaomi.wifispeaker.l05c": {
            "exclude_miot_properties": ["play_loop_mode"],
            "exclude_miot_services": ["clock"],
        },
        "xiaomi.wifispeaker.l05b": {
            "exclude_miot_properties": ["play_loop_mode"],
            "exclude_miot_services": ["clock"],
        },
    }

    def _exact_model_hits(self, model: str) -> list[tuple[str, Any]]:
        low = model.lower()
        with self._lock:
            cached = self._model_exact_cache.get(model)
            if cached is not None:
                return cached
        raw_bucket = self._store.customizes_model(low)
        hits: list[tuple[str, Any]] = []
        if isinstance(raw_bucket, dict):
            for pat, opts in raw_bucket.items():
                if pat != model and isinstance(opts, dict):
                    hits.append((pat, opts))
            if model in raw_bucket and isinstance(raw_bucket[model], dict):
                hits.append((model, raw_bucket[model]))
        if low in self._EXTRA_SHIPPED_MODELS and not any(pat.lower() == low for pat, _ in hits):
            hits.append((low, self._EXTRA_SHIPPED_MODELS[low]))
        with self._lock:
            if len(self._model_exact_cache) >= _PLAN_CACHE_MAX:
                self._model_exact_cache.clear()
            self._model_exact_cache[model] = hits
        return hits

    def _exact_entity_hits(self, model: str) -> list[tuple[str, Any]]:
        low = model.lower()
        with self._lock:
            cached = self._ent_exact_cache.get(model)
            if cached is not None:
                return cached
        raw_bucket = self._store.customizes_entities(low)
        hits: list[tuple[str, Any]] = []
        if isinstance(raw_bucket, dict):
            for pat, table in raw_bucket.items():
                if pat != model and isinstance(table, dict):
                    hits.append((pat, table))
            if model in raw_bucket and isinstance(raw_bucket[model], dict):
                hits.append((model, raw_bucket[model]))
        with self._lock:
            if len(self._ent_exact_cache) >= _PLAN_CACHE_MAX:
                self._ent_exact_cache.clear()
            self._ent_exact_cache[model] = hits
        return hits

    def _ordered_pairs(
        self, model: str, table: Mapping[str, Any]
    ) -> tuple[list[tuple[str, int, Any]], list[tuple[str, Any]]]:
        if table is self._glob_models:
            globs, _ = super()._ordered_pairs(model, self._glob_models)
            return globs, self._exact_model_hits(model)
        if table is self._glob_entities:
            globs, _ = super()._ordered_pairs(model, self._glob_entities)
            return globs, self._exact_entity_hits(model)
        return super()._ordered_pairs(model, table)

    def model_options(self, model: str) -> dict[str, Any]:
        globs, exacts = self._ordered_pairs(model, self._glob_models)
        out: dict[str, Any] = {}
        for _, _, opts in globs:
            _merge_opts(out, opts)
        for _, opts in exacts:
            _merge_opts(out, opts)
        return out

    def entity_options(self, model: str) -> dict[str, dict[str, Any]]:
        globs, exacts = self._ordered_pairs(model, self._glob_entities)
        out: dict[str, dict[str, Any]] = {}
        for _, _, table in globs:
            for prop, opts in table.items():
                _merge_opts(out.setdefault(prop, {}), opts)
        for _, table in exacts:
            for prop, opts in table.items():
                _merge_opts(out.setdefault(prop, {}), opts)
        return out

    def has_model(self, model: str) -> bool:
        globs_m, exacts_m = self._ordered_pairs(model, self._glob_models)
        if globs_m or exacts_m:
            return True
        globs_e, exacts_e = self._ordered_pairs(model, self._glob_entities)
        return bool(globs_e or exacts_e)

    def known_models(self) -> list[str]:
        with self._lock:
            cached = self._known_models
            if cached is None:
                cached = self._known_models = self._store.customizes_known_models()
            return list(cached)

    def clear_caches(self) -> None:
        super().clear_caches()
        with self._lock:
            self._model_exact_cache.clear()
            self._ent_exact_cache.clear()
            self._hydrated = None


class _LayeredCustomizes(Customizes):
    """Zero-clone user overlay delegating shipped lookups to *base*."""

    __slots__ = ("_base", "_u_entities", "_u_models")

    def __init__(
        self,
        base: Customizes,
        u_models: dict[str, dict[str, Any]],
        u_entities: dict[str, dict[str, dict[str, Any]]],
    ) -> None:
        super().__init__(
            models={},
            entities={},
            global_converters=base.global_converters,
            meta=base.meta,
        )
        self._base = base
        self._u_models = u_models
        self._u_entities = u_entities

    @property
    def models(self) -> dict[str, dict[str, Any]]:
        return self._materialize_legacy().models

    @property
    def entities(self) -> dict[str, dict[str, dict[str, Any]]]:
        return self._materialize_legacy().entities

    def _materialize_legacy(self) -> Customizes:
        models = {k: dict(v) for k, v in self._base.models.items()}
        entities = {m: {p: dict(o) for p, o in e.items()} for m, e in self._base.entities.items()}
        for m, opts in self._u_models.items():
            models.setdefault(m, {}).update(_clone(opts))
        for m, props in self._u_entities.items():
            for p, opts in props.items():
                _merge_opts(entities.setdefault(m, {}).setdefault(p, {}), opts)
        return Customizes(models, entities, self.global_converters, self.meta)

    def _base_pairs_models(self, model: str) -> tuple[list[tuple[str, int, Any]], list[tuple[str, Any]]]:
        if isinstance(self._base, _RodataCustomizes):
            return self._base._ordered_pairs(model, self._base._glob_models)
        if isinstance(self._base, _LayeredCustomizes):
            # Fallback if chained with_user()
            opts = self._base.model_options(model)
            return ([], [(model, opts)] if opts else [])
        return self._base._ordered_pairs(model, self._base._models_data)

    def _base_pairs_entities(self, model: str) -> tuple[list[tuple[str, int, Any]], list[tuple[str, Any]]]:
        if isinstance(self._base, _RodataCustomizes):
            return self._base._ordered_pairs(model, self._base._glob_entities)
        if isinstance(self._base, _LayeredCustomizes):
            eopts = self._base.entity_options(model)
            return ([], [(model, eopts)] if eopts else [])
        return self._base._ordered_pairs(model, self._base._entities_data)

    def model_options(self, model: str) -> dict[str, Any]:
        b_globs, b_exacts = self._base_pairs_models(model)
        u_globs, u_exacts = self._ordered_pairs(model, self._u_models)
        u_glob_low = {pat.lower(): opts for pat, _, opts in u_globs}
        merged_globs: list[tuple[int, Any]] = []
        seen_globs: set[str] = set()
        for pat, spec_s, opts in b_globs:
            p_low = pat.lower()
            if p_low in u_glob_low:
                merged_opt = _clone(opts)
                merged_opt.update(_clone(u_glob_low[p_low]))
                merged_globs.append((spec_s, merged_opt))
                seen_globs.add(p_low)
            else:
                merged_globs.append((spec_s, opts))
        for pat, spec_s, opts in u_globs:
            if pat.lower() not in seen_globs:
                merged_globs.append((spec_s, _clone(opts)))
        merged_globs.sort(key=lambda t: t[0])

        out: dict[str, Any] = {}
        for _, opts in merged_globs:
            _merge_opts(out, opts)
        if b_exacts or u_exacts:
            exact_acc: dict[str, Any] = {}
            for _, opts in b_exacts:
                _merge_opts(exact_acc, opts)
            for _, opts in u_exacts:
                exact_acc.update(_clone(opts))
            _merge_opts(out, exact_acc)
        return out

    def entity_options(self, model: str) -> dict[str, dict[str, Any]]:
        b_globs, b_exacts = self._base_pairs_entities(model)
        u_globs, u_exacts = self._ordered_pairs(model, self._u_entities)
        u_glob_map = {pat: table for pat, _, table in u_globs}
        merged_globs: list[tuple[int, dict[str, Any]]] = []
        seen_globs: set[str] = set()
        for pat, spec_s, table in b_globs:
            if pat in u_glob_map:
                combined = {p: dict(o) for p, o in table.items()}
                for p, o in u_glob_map[pat].items():
                    _merge_opts(combined.setdefault(p, {}), o)
                merged_globs.append((spec_s, combined))
                seen_globs.add(pat)
            else:
                merged_globs.append((spec_s, table))
        for pat, spec_s, table in u_globs:
            if pat not in seen_globs:
                merged_globs.append((spec_s, table))
        merged_globs.sort(key=lambda t: t[0])

        out: dict[str, dict[str, Any]] = {}
        for _, table in merged_globs:
            for prop, opts in table.items():
                _merge_opts(out.setdefault(prop, {}), opts)
        for _, table in b_exacts:
            for prop, opts in table.items():
                _merge_opts(out.setdefault(prop, {}), opts)
        for _, table in u_exacts:
            for prop, opts in table.items():
                _merge_opts(out.setdefault(prop, {}), opts)
        return out

    def has_model(self, model: str) -> bool:
        if self._base.has_model(model):
            return True
        ug_m, ue_m = self._ordered_pairs(model, self._u_models)
        if ug_m or ue_m:
            return True
        ug_e, ue_e = self._ordered_pairs(model, self._u_entities)
        return bool(ug_e or ue_e)

    def known_models(self) -> list[str]:
        names = set(self._base.known_models())
        names.update(m for m in (*self._u_models, *self._u_entities) if not has_glob(m))
        return sorted(names)

    def with_user(self, user: Mapping[str, Mapping[str, Any]] | None) -> Customizes:
        if not user:
            return self
        merged_user: dict[str, dict[str, Any]] = {k: _clone(v) for k, v in self._u_models.items()}
        for m, props in self._u_entities.items():
            for p, opts in props.items():
                merged_user[f"{m}:{p}"] = _clone(opts)
        for k, v in user.items():
            if isinstance(v, Mapping):
                sk = str(k)
                clean = _norm_opts(_clone(v))
                _merge_opts(merged_user.setdefault(sk, {}), clean)
        return self._base.with_user(merged_user)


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
_RODATA_SHIPPED: _RodataCustomizes | None = None


def _use_rodata() -> bool:
    if DATA_FILE != _DEFAULT_DATA_FILE or _shipped_cached.cache_info().currsize > 0:
        return False
    from unihome.core.spec_store import is_rodata_available

    return is_rodata_available()


def _rodata_shipped() -> _RodataCustomizes:
    global _RODATA_SHIPPED
    with _SHIPPED_LOCK:
        if _RODATA_SHIPPED is None:
            from unihome.core.spec_store import get_spec_store

            _RODATA_SHIPPED = _RodataCustomizes(get_spec_store())
        return _RODATA_SHIPPED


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
                    _USER_OVERRIDES[str(k)] = _clone(v)
        snap = _clone(_USER_OVERRIDES)
    from unihome.core.customizes import miio2miot as _m2m

    _m2m.set_ui_customizes(snap)
    return snap


def get_user_customizes() -> dict[str, dict[str, Any]]:
    """Return a deep copy of current user customization overrides."""
    with _SHIPPED_LOCK:
        return _clone(_USER_OVERRIDES)


def shipped_summary() -> dict[str, Any]:
    """Return metadata & known shipped model list without cloning full tables."""
    base = _shipped()
    known = base.known_models()
    if isinstance(base, _RodataCustomizes):
        return {
            "model_count": len(known),
            "pattern_count": base._model_pattern_count,
            "entity_pattern_count": base._entity_pattern_count,
            "meta": dict(base.meta),
            "models": known,
        }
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
                doc = _json_loads(fh.read())
        except FileNotFoundError:
            gz_file = DATA_FILE.with_suffix(".json.gz")
            try:
                with gzip.open(gz_file, "rb") as fh:
                    doc = _json_loads(fh.read())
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
        if _use_rodata():
            return _rodata_shipped()
        return _shipped_cached()


_shipped.cache_info = _shipped_cached.cache_info  # type: ignore[attr-defined]
_shipped.cache_clear = _shipped_cached.cache_clear  # type: ignore[attr-defined]


def is_shipped_loaded() -> bool:
    """Return True when shipped customizes can be read without blocking file I/O."""
    return _use_rodata() or _shipped_cached.cache_info().currsize > 0


def load_customizes(
    user: Mapping[str, Mapping[str, Any]] | None = None,
    *,
    allow_io: bool = True,
) -> Customizes:
    """The shipped data, optionally with user overrides layered on top."""
    global _LAYERED
    if not allow_io and not is_shipped_loaded():
        empty = Customizes()
        if user is not None:
            return empty.with_user(user) if user else empty
        with _SHIPPED_LOCK:
            return empty.with_user(_USER_OVERRIDES) if _USER_OVERRIDES else empty
    if user is not None:
        base = _shipped()
        return base.with_user(user) if user else base
    with _SHIPPED_LOCK:
        base = _shipped()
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
        if _RODATA_SHIPPED is not None:
            _RODATA_SHIPPED.clear_caches()
        if _shipped_cached.cache_info().currsize > 0:
            _shipped_cached().clear_caches()
        if _LAYERED is not None:
            _LAYERED[2].clear_caches()


def clear_shipped_cache() -> None:
    """Release the cached shipped customization table to reclaim RAM when idle."""
    global _LAYERED, _RODATA_SHIPPED
    with _SHIPPED_LOCK:
        if _RODATA_SHIPPED is not None:
            _RODATA_SHIPPED.clear_caches()
            _RODATA_SHIPPED = None
        if _shipped_cached.cache_info().currsize > 0:
            _shipped_cached().clear_caches()
        if _LAYERED is not None:
            _LAYERED[2].clear_caches()
        _LAYERED = None
        _shipped_cached.cache_clear()
    from unihome.core.customizes.catalog import clear_market_index_cache
    from unihome.core.customizes.miio2miot import clear_cache as clear_miio_cache
    from unihome.core.customizes.names import clear_caches as clear_name_caches

    clear_market_index_cache()
    clear_miio_cache()
    clear_name_caches()
