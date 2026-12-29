"""Zero-heap ``.rodata`` MIoT catalog & slot extraction backed by Rust ``CatalogEngine``."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from unihome.core.native import get_native_core
from unihome.net.jsonwire import dumps_bytes, loads as _fast_loads

_LOG = logging.getLogger(__name__)
_ENGINE: Any | None = None


def get_catalog_engine() -> Any:
    """Return the singleton Rust ``CatalogEngine`` handle (no Python dict hydration)."""
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = get_native_core().CatalogEngine()
    return _ENGINE


class SpecStore:
    """Typed accessor over the compiled ``.rodata`` ``UHCB`` archive in ``unihome_core``."""

    __slots__ = ("_eng",)

    def __init__(self, engine: Any | None = None) -> None:
        self._eng = engine if engine is not None else get_catalog_engine()

    @property
    def available(self) -> bool:
        """Return True when the Rust ``.rodata`` catalog archive is loaded."""
        return bool(self._eng.stats().get("rodata_embedded", True))

    def model_urn(self, model: str) -> str | None:
        if not model:
            return None
        return self._eng.get_model_urn(model)

    def miio_raw(self, model: str) -> Any:
        if not model:
            return None
        low = model.lower()
        raw_bytes = self._eng.get_miio_entry_bytes(low)
        if raw_bytes is None:
            return None
        doc = _fast_loads(raw_bytes)
        if isinstance(doc, dict) and "miio_specs" not in doc and "without_props" not in doc and "extend_model" not in doc:
            if model in doc:
                return doc[model]
            if low in doc:
                return doc[low]
            for k, v in doc.items():
                if isinstance(k, str) and k.lower() == low:
                    return v
            if len(doc) == 1:
                return next(iter(doc.values()))
        return doc

    def miio_entry(self, model: str, depth: int = 0) -> dict[str, Any] | None:
        if depth > 6 or not model:
            return None
        raw = self.miio_raw(model)
        if isinstance(raw, str):
            return self.miio_entry(raw, depth + 1)
        if not isinstance(raw, dict):
            return None
        base = raw.get("extend_model")
        merged: dict[str, Any] = {}
        if isinstance(base, str):
            parent = self.miio_entry(base, depth + 1) or {}
            pspecs = parent.get("miio_specs")
            merged = {
                **parent,
                "miio_specs": dict(pspecs) if isinstance(pspecs, dict) else {},
            }
        for k, v in raw.items():
            if k == "miio_specs" and isinstance(v, dict):
                existing = merged.get("miio_specs")
                if not isinstance(existing, dict):
                    existing = {}
                    merged["miio_specs"] = existing
                existing.update(v)
            elif k != "extend_model":
                merged[k] = v
        return merged

    def product_name_pair(self, model: str) -> tuple[str, str] | None:
        if not model:
            return None
        raw = self._eng.get_product_name_bytes(model)
        if raw is None:
            return None
        doc = _fast_loads(raw)
        if isinstance(doc, dict):
            return str(doc.get("zh") or ""), str(doc.get("en") or "")
        return None

    def spec_patch_entries(self, urn: str) -> list[dict[str, Any]]:
        """Resolve shipped patch chain for ``urn`` (base URN without version then exact URN)."""
        parts = (urn or "").split(":")
        base = ":".join(parts[:6]) if len(parts) > 6 else (urn or "")
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for key in dict.fromkeys((base, urn)):
            k: Any = key
            hops = 0
            while isinstance(k, str) and k and k not in seen and hops < 5:
                seen.add(k)
                raw = self._eng.get_spec_patch_bytes(k)
                if raw is None:
                    break
                val = _fast_loads(raw)
                if isinstance(val, str):
                    k, hops = val, hops + 1
                    continue
                if isinstance(val, dict):
                    out.append(val)
                break
        return out

    def customizes_model(self, model_or_glob: str) -> dict[str, Any] | None:
        if not model_or_glob:
            return None
        raw = self._eng.get_customizes_model_bytes(model_or_glob.lower())
        return _fast_loads(raw) if raw is not None else None

    def customizes_entities(self, model_or_glob: str) -> dict[str, Any] | None:
        if not model_or_glob:
            return None
        raw = self._eng.get_customizes_entities_bytes(model_or_glob.lower())
        return _fast_loads(raw) if raw is not None else None

    def customizes_globs(self) -> dict[str, Any] | None:
        raw = self._eng.get_customizes_globs_bytes()
        return _fast_loads(raw) if raw is not None else None

    def customizes_known_models(self) -> list[str]:
        raw = self._eng.get_customizes_known_models_bytes()
        if raw is None:
            return []
        doc = _fast_loads(raw)
        return [str(x) for x in doc] if isinstance(doc, list) else []

    def xg3_lookup(self, key: str, *, is_int: bool = False) -> tuple[int, int, list[Any]] | None:
        if not key:
            return None
        hit = self._eng.lookup_xg3(key, is_int)
        if hit is None:
            return None
        pidx, midx, raw = hit
        doc = _fast_loads(raw)
        return (int(pidx), int(midx), doc) if isinstance(doc, list) else None

    def xg3_profile(self, prof_idx: int) -> list[Any] | None:
        raw = self._eng.get_xg3_profile_bytes(int(prof_idx))
        if raw is None:
            return None
        doc = _fast_loads(raw)
        return doc if isinstance(doc, list) else None

    def xg3_default(self, kind: str) -> tuple[int, list[Any]] | None:
        if not kind:
            return None
        hit = self._eng.get_xg3_default(kind)
        if hit is None:
            return None
        pidx, raw = hit
        doc = _fast_loads(raw)
        return (int(pidx), doc) if isinstance(doc, list) else None

    def xg3_models(self, kind: str | None = None) -> list[Any]:
        raw = self._eng.get_xg3_models_bytes(kind)
        if raw is None:
            return []
        doc = _fast_loads(raw)
        return doc if isinstance(doc, list) else []

    def manifest(self) -> dict[str, Any]:
        raw = self._eng.get_manifest_bytes()
        return _fast_loads(raw) if raw is not None else {}

    def miot_models_summary(self) -> dict[str, Any]:
        """Return ``{"model_count": int, "meta": dict}`` directly from ``.rodata``."""
        raw_cnt = self._eng.get_json_bytes("__meta__:miot_models_count")
        raw_meta = self._eng.get_json_bytes("__meta__:miot_models_meta")
        count = int(_fast_loads(raw_cnt)) if raw_cnt is not None else 0
        meta = _fast_loads(raw_meta) if raw_meta is not None else {}
        if not isinstance(meta, dict):
            meta = {}
        return {"model_count": count, "meta": meta}

    def extract_entity_slots(
        self,
        spec: Mapping[str, Any] | bytes | bytearray | memoryview,
    ) -> list[tuple[int, int, str, str, int]]:
        raw = bytes(spec) if isinstance(spec, (bytes, bytearray, memoryview)) else dumps_bytes(spec)
        return list(self._eng.extract_entity_slots(raw))

    def clear_cache(self) -> None:
        self._eng.clear_cache()

    def stats(self) -> dict[str, Any]:
        return dict(self._eng.stats())


_DEFAULT_STORE: SpecStore | None = None


def get_spec_store() -> SpecStore:
    """Return the singleton :class:`SpecStore` instance."""
    global _DEFAULT_STORE
    if _DEFAULT_STORE is None:
        _DEFAULT_STORE = SpecStore()
    return _DEFAULT_STORE


def is_rodata_available() -> bool:
    """Return True when the native ``.rodata`` ``UHCB`` catalog archive is loaded."""
    try:
        return bool(get_spec_store().available)
    except Exception:
        return False


def clear_cache() -> None:
    """Clear the Rust-side 32-entry LRU decompressed cache."""
    if _DEFAULT_STORE is not None:
        _DEFAULT_STORE.clear_cache()
    elif _ENGINE is not None:
        _ENGINE.clear_cache()


def trim_caches() -> None:
    """Release transient catalog caches across spec/customize modules."""
    clear_cache()


__all__ = [
    "SpecStore",
    "clear_cache",
    "get_catalog_engine",
    "get_spec_store",
    "is_rodata_available",
    "trim_caches",
]
