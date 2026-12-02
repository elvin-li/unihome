"""Load the shipped customization data and look up the entries for a model."""
from __future__ import annotations

import fnmatch
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from unihome.core.customizes.importer import _norm_opts

DATA_FILE = Path(__file__).with_name("data") / "miot_customizes.json"

# keys whose list values are replaced, not unioned, when several patterns match
_REPLACE_LISTS = frozenset({"chunk_coordinators", "open_texts", "close_texts"})


def _specificity(pattern: str, model: str) -> int | None:
    """None = no match. Exact match wins, then longer literal part."""
    if pattern == model:
        return 10**6
    if any(c in pattern for c in "*?[") and fnmatch.fnmatchcase(model, pattern):
        return len(pattern.replace("*", "").replace("?", ""))
    return None


def _clone(v: Any) -> Any:
    if isinstance(v, dict):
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
            into[k] = _clone(v) if isinstance(v, (list, dict)) else v


@dataclass(slots=True)
class Customizes:
    """Model wide and per entity options, keyed by model name or glob."""

    models: dict[str, dict[str, Any]] = field(default_factory=dict)
    entities: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)
    global_converters: list[dict[str, Any]] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)

    # lookup caches; the tables are read only once built (with_user() makes a new object)
    _globs: dict[int, tuple[Mapping[str, Any], int, list[tuple[str, int]]]] = field(
        default_factory=dict, init=False, repr=False, compare=False)
    _hits: dict[tuple[int, str], list[str]] = field(default_factory=dict, init=False, repr=False, compare=False)

    # -- lookup

    def _glob_index(self, table: Mapping[str, Any]) -> list[tuple[str, int]]:
        """``(pattern, specificity)`` of the glob keys, in table order."""
        got = self._globs.get(id(table))
        if got is not None and got[0] is table and got[1] == len(table):
            return got[2]
        idx = [(pat, len(pat.replace("*", "").replace("?", ""))) for pat in table if any(c in pat for c in "*?[")]
        self._globs[id(table)] = (table, len(table), idx)
        self._hits = {k: v for k, v in self._hits.items() if k[0] != id(table)}
        return idx

    def _ordered(self, model: str, table: Mapping[str, Any]) -> list[Any]:
        """Values of every key matching ``model``, least specific first (see _specificity)."""
        idx = self._glob_index(table)
        key = (id(table), model)
        pats = self._hits.get(key)
        if pats is None:
            hits = [(s, pat) for pat, s in idx if pat != model and fnmatch.fnmatchcase(model, pat)]
            hits.sort(key=lambda t: t[0])           # stable: table order among equal scores
            pats = [pat for _, pat in hits]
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

    def has_model(self, model: str) -> bool:
        return bool(self._ordered(model, self.models) or self._ordered(model, self.entities))

    def known_models(self) -> list[str]:
        """Exact model names (no globs) that have any customization."""
        names = {m for m in (*self.models, *self.entities) if not any(c in m for c in "*?[")}
        return sorted(names)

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
        entities = {m: {p: dict(o) for p, o in e.items()} for m, e in self.entities.items()}
        for key, opts in user.items():
            if not isinstance(opts, Mapping):
                continue
            model, sep, prop = str(key).partition(":")
            clean = _norm_opts(dict(opts))
            if sep:
                _merge_opts(entities.setdefault(model, {}).setdefault(prop, {}), clean)
            else:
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


def set_user_customizes(user: Mapping[str, Mapping[str, Any]] | None) -> dict[str, dict[str, Any]]:
    """Store user model/entity customization overrides in process memory."""
    _USER_OVERRIDES.clear()
    if isinstance(user, Mapping):
        for k, v in user.items():
            if isinstance(v, Mapping):
                _USER_OVERRIDES[str(k)] = dict(v)
    return get_user_customizes()


def get_user_customizes() -> dict[str, dict[str, Any]]:
    """Return a shallow copy of current user customization overrides."""
    return {k: dict(v) for k, v in _USER_OVERRIDES.items()}


def shipped_summary() -> dict[str, Any]:
    """Return metadata & known shipped model list without cloning full tables."""
    base = _shipped()
    return {
        "model_count": len(base.known_models()),
        "pattern_count": len(base.models),
        "entity_pattern_count": len(base.entities),
        "meta": dict(base.meta),
        "models": base.known_models(),
    }


@lru_cache(maxsize=1)
def _shipped() -> Customizes:
    return parse(json.loads(DATA_FILE.read_text(encoding="utf-8")))


def load_customizes(user: Mapping[str, Mapping[str, Any]] | None = None) -> Customizes:
    """The shipped data, optionally with user overrides layered on top."""
    base = _shipped()
    effective = user if user is not None else _USER_OVERRIDES
    return base.with_user(effective) if effective else base


def clear_shipped_cache() -> None:
    """Release the cached shipped customization table to reclaim RAM when idle."""
    _shipped.cache_clear()
    from unihome.core.customizes.catalog import clear_market_index_cache

    clear_market_index_cache()
