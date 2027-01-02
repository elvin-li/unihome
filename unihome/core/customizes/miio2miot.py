"""Legacy miio devices behind a MIoT spec (Rust-compiled engine + hot-override overlays).

Older Wi-Fi devices answer ``get_prop`` with named properties instead of MIoT
``get_properties``. Shipped mappings live in the compiled ``.rodata`` catalog and are
evaluated in Rust (``CatalogEngine.miio_*``), with two live hot-override layers that take
effect without rebuilding or restarting Home Assistant:

1. ``<HA config>/unihome_miio2miot.json`` (loaded via :func:`load_overlay_file`);
2. UI ``customizes`` model-level ``miio_specs`` overrides (loaded via :func:`set_ui_customizes`).
"""
from __future__ import annotations

import contextlib
import gzip
import math
import re
import threading
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from unihome.core.customizes.spec_patch import is_finite_number as _finite_num
from unihome.core.spec_store import get_catalog_engine, is_rodata_available
from unihome.net import jsonwire

DATA = Path(__file__).parent / "data" / "miio2miot.json"
_DEFAULT_DATA = DATA
_DATA_LOCK = threading.RLock()
_PROP_KEY = re.compile(r"^prop\.(\d+)\.(\d+)$")
_ACTION_KEY = re.compile(r"^action\.(\d+)\.(\d+)$")
_DIV_TEMPLATE = re.compile(r"^\{\{\s*value(?:\|default\(0(?:,\s*true)?\))?\s*/\s*([0-9.]+)\s*\}\}$")
_MUL_ROUND_TPL = re.compile(
    r"^\{\{\s*\[\s*(?:round\(\s*value\s*\*\s*([+-]?[0-9.]+)\s*\)|\(\s*value\s*\*\s*([+-]?[0-9.]+)\s*\)\s*\|\s*round(?:\(0\))?\s*(?:\|\s*int)?)\s*\]\s*\}\}$"
)
_BOOL_STRS = frozenset({"0", "1", "true", "false"})
_TRUE_STRS = frozenset({"1", "true"})

_FILE_OVERLAY: dict[str, Any] = {}
_UI_OVERLAY: dict[str, dict[str, Any]] = {}


def _compile_mul_round_fn(norm_tpl: str) -> Any:
    m = _MUL_ROUND_TPL.match(norm_tpl)
    if not m:
        return None
    raw = m.group(1) or m.group(2)
    try:
        factor = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(factor) or factor == 0:
        return None

    def _fn(v: Any) -> list[int]:
        try:
            num = 0.0 if isinstance(v, bool) and not v else (1.0 if v is True else float(v))
            scaled = num * factor
            return [round(scaled)] if math.isfinite(scaled) else [0]
        except (TypeError, ValueError, OverflowError):
            return [0]

    return _fn


@dataclass(slots=True)
class MiioRule:
    prop: str
    setter: str | None = None
    set_template: str | None = None
    template: str | None = None
    mapping: dict[str, Any] | None = None       # miio value (as text) -> spec value
    fmt: str | None = None
    ratio: float | None = None
    _div_denom: float | None = field(default=None, init=False, repr=False, compare=False)
    _set_method_fn: Any = field(default=None, init=False, repr=False, compare=False)
    _set_shape_fn: Any = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.template:
            m = _DIV_TEMPLATE.match(self.template.strip())
            if m:
                try:
                    denom = float(m.group(1))
                    if denom != 0 and math.isfinite(denom):
                        self._div_denom = denom
                except ValueError:
                    pass
        if self.set_template:
            norm = _norm_tpl(self.set_template)
            self._set_method_fn = _SET_METHOD_SHAPES.get(norm)
            if self._set_method_fn is None:
                self._set_shape_fn = _SET_SHAPES.get(norm) or _compile_mul_round_fn(norm)

    def decode(self, raw: Any) -> Any:
        v = raw
        if self.mapping is not None:
            key = str(v).lower() if isinstance(v, bool) else str(v)
            if key in self.mapping:
                return self.mapping[key]
        if self.fmt == "onoff":
            if isinstance(v, str):
                low = v.lower()
                if low in ("on", "off"):
                    return low == "on"
        elif self.fmt == "bool" and isinstance(v, (int, str)):
            low = str(v).lower()
            if low in _BOOL_STRS:
                return low in _TRUE_STRS
        if self.ratio and _finite_num(self.ratio) and _finite_num(v):
            try:
                scaled = v * self.ratio
            except OverflowError:
                return v
            if math.isfinite(scaled):
                return round(scaled, 6)
            return v
        if self._div_denom is not None:
            try:
                num = float(v or 0)
                out = num / self._div_denom
                return out if math.isfinite(out) else v
            except (TypeError, ValueError, ZeroDivisionError, OverflowError):
                return v
        return v

    def encode(self, value: Any) -> tuple[str, Any] | None:
        """``(method, params)`` for a write, or None when this shape is not supported."""
        if not self.setter:
            return None
        if self.set_template:
            if self._set_method_fn is not None:
                return self._set_method_fn(value)
            if self._set_shape_fn is not None:
                return self.setter, self._set_shape_fn(value)
            return None
        if self.mapping is not None:
            for k, v in self.mapping.items():
                if (v is value) if (isinstance(v, bool) or isinstance(value, bool)) else (v == value):
                    return self.setter, [_raw_key(k)]
            return None
        if self.fmt == "onoff":
            return self.setter, ["on" if value else "off"]
        if self.ratio:
            if not _finite_num(self.ratio) or self.ratio == 0 or not _finite_num(value):
                return None
            try:
                scaled = value / self.ratio
                if not math.isfinite(scaled):
                    return None
                return self.setter, [round(scaled)]
            except (TypeError, ValueError, ZeroDivisionError, OverflowError):
                return None
        if self.template:
            return None                      # read side is transformed; the inverse is unknown
        return self.setter, [value]


@dataclass(slots=True)
class MiioActionRule:
    setter: str
    set_template: str | None = None
    _set_method_fn: Any = field(default=None, init=False, repr=False, compare=False)
    _set_shape_fn: Any = field(default=None, init=False, repr=False, compare=False)
    _is_segment: bool = field(default=False, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.set_template:
            norm = _norm_tpl(self.set_template)
            self._set_method_fn = _SET_METHOD_SHAPES.get(norm)
            if self._set_method_fn is None:
                self._is_segment = "app_segment_clean" in (self.setter or "") or "params[0]" in norm
                if not self._is_segment:
                    self._set_shape_fn = _SET_SHAPES.get(norm) or _compile_mul_round_fn(norm)

    def encode(self, params: Iterable[Any] = ()) -> tuple[str, Any] | None:
        """``(method, params)`` for an action call, or None when unsupported."""
        if not self.setter:
            return None
        plist = list(params)
        if self.set_template:
            if self._set_method_fn is not None:
                return self._set_method_fn(plist[0] if plist else None)
            if self._is_segment:
                return self.setter, _segment_params(plist)
            if self._set_shape_fn is not None:
                return self.setter, self._set_shape_fn(plist[0] if plist else None)
            return None
        return self.setter, plist


class _RustMiioRule:
    """Thin zero-copy proxy delegating property decode/encode to Rust ``CatalogEngine``."""

    __slots__ = ("_model", "_piid", "_siid", "prop", "setter")

    def __init__(self, model: str, siid: int, piid: int, prop: str, setter: str | None = None) -> None:
        self._model = model
        self._siid = siid
        self._piid = piid
        self.prop = prop
        self.setter = setter

    def decode(self, raw: Any) -> Any:
        out = get_catalog_engine().miio_decode_prop(self._model, self._siid, self._piid, raw)
        return raw if out is None and raw is not None else out

    def encode(self, value: Any) -> tuple[str, Any] | None:
        return get_catalog_engine().miio_encode_prop(self._model, self._siid, self._piid, value)


class _RustMiioActionRule:
    """Thin zero-copy proxy delegating action encode to Rust ``CatalogEngine``."""

    __slots__ = ("_aiid", "_model", "_siid", "setter")

    def __init__(self, model: str, siid: int, aiid: int, setter: str) -> None:
        self._model = model
        self._siid = siid
        self._aiid = aiid
        self.setter = setter

    def encode(self, params: Iterable[Any] = ()) -> tuple[str, Any] | None:
        return get_catalog_engine().miio_encode_action(
            self._model, self._siid, self._aiid, list(params)
        )


def _raw_key(k: str) -> Any:
    try:
        return int(k)
    except ValueError:
        return k


def _int(v: Any, default: int) -> int:
    if isinstance(v, bool):
        return default
    try:
        return int(v)
    except (TypeError, ValueError, OverflowError):
        return default


def _norm_tpl(tpl: str) -> str:
    return " ".join(tpl.split())


def _segment_params(plist: list[Any]) -> list[Any]:
    if not plist:
        return []
    first = plist[0]
    if isinstance(first, list):
        return list(first)
    if isinstance(first, str):
        s = first.strip()
        if s.startswith("["):
            try:
                arr = jsonwire.loads(s)
                if isinstance(arr, list):
                    return arr
            except ValueError:
                pass
        return [p for p in s.split(",") if p] if s else []
    return list(plist)


_SET_SHAPES: dict[str, Any] = {
    "{{ [value] }}": lambda v: [v],
    "{{ [value|int] }}": lambda v: [_int(v, 0)],
    "{{ [value|int(0)] }}": lambda v: [_int(v, 0)],
    "{{ [value|int(1)] }}": lambda v: [_int(v, 1)],
    "{{ [value|int - 1] }}": lambda v: [_int(v, 0) - 1],
    "{{ [value - 1] }}": lambda v: [_int(v, 0) - 1],
    "{{ [value|int + 100] }}": lambda v: [_int(v, 0) + 100],
    "{{ [101 - value|int(0)] }}": lambda v: [101 - _int(v, 0)],
    "{{ [value|int(0) * 25] }}": lambda v: [_int(v, 0) * 25],
    "{{ [value|int(0) * 60] }}": lambda v: [_int(v, 0) * 60],
    "{{ [value,\"smooth\",500] }}": lambda v: [v, "smooth", 500],
    "{{ [100 if value else 0] }}": lambda v: [100 if v else 0],
    "{{ [1 if value else 0] }}": lambda v: [1 if v else 0],
    "{{ [2 if value else 0] }}": lambda v: [2 if v else 0],
    "{{ [5 if value else 0] }}": lambda v: [5 if v else 0],
    "{{ [\"on\" if value else \"off\"] }}": lambda v: ["on" if v else "off"],
    "{{ [\"on\" if value else \"off\",\"smooth\",500] }}": lambda v: ["on" if v else "off", "smooth", 500],
    "{{ [\"nightlight\",\"on\" if value == 2 else \"off\"] }}": lambda v: ["nightlight", "on" if v == 2 else "off"],
    "{{ [\"nightlight\",\"on\" if value == 1 else \"off\"] }}": lambda v: ["nightlight", "on" if v == 1 else "off"],
    "{{ [\"coolwind\" if value else \"bh_off\"] }}": lambda v: ["coolwind" if v else "bh_off"],
    "{{ [\"swing\" if value else \"stop\"] }}": lambda v: ["swing" if v else "stop"],
    "{{ [\"heat_control\",value|int] }}": lambda v: ["heat_control", _int(v, 0)],
    "{{ [\"heat_delayoff\",value] }}": lambda v: ["heat_delayoff", v],
    "{{ [\"bh_off\", 0] }}": lambda _v: ["bh_off", 0],
    "{{ [\"end030307\"] }}": lambda _v: ["end030307"],
    "{{ [\"050201\"] }}": lambda _v: ["050201"],
    "{{ [\"heatwind\"] }}": lambda _v: ["heatwind"],
    "{{ [\"hipclean\"] }}": lambda _v: ["hipclean"],
    "{{ [\"womanclean\"] }}": lambda _v: ["womanclean"],
    "{{ [0] }}": lambda _v: [0],
    "{{ [1] }}": lambda _v: [1],
    "{{ [2] }}": lambda _v: [2],
    "{{ [3] }}": lambda _v: [3],
    "{{ [4] }}": lambda _v: [4],
    "{{ [0,1,0] }}": lambda _v: [0, 1, 0],
    "{{ [1,1,0] }}": lambda _v: [1, 1, 0],
    "{{ [3,1,0] }}": lambda _v: [3, 1, 0],
    "{{ [0,3,0] }}": lambda _v: [0, 3, 0],
}

_SET_METHOD_SHAPES: dict[str, Any] = {
    "{{ {\"method\": \"set_on\" if value else \"set_off\"} }}": lambda v: ("set_on" if v else "set_off", []),
    "{{ {\"method\": \"set_usb_on\" if value else \"set_usb_off\"} }}": lambda v: ("set_usb_on" if v else "set_usb_off", []),
    "{{ {\"method\": \"go_night\"} if value == 1 else {\"method\": \"apply_fixed_scene\",\"params\": [5]} }}": (
        lambda v: ("go_night", []) if v == 1 else ("apply_fixed_scene", [5])
    ),
    "{{ {\"method\":\"set_ps\",\"params\":\"on\" if value == 2 else \"off\",} }}": (
        lambda v: ("set_ps", ["on" if v == 2 else "off"])
    ),
    "{{ {\"method\": \"set_wash_action\",\"params\": 1,} }}": lambda _v: ("set_wash_action", 1),
    "{{ {\"method\": \"set_wash_action\",\"params\": 0,} }}": lambda _v: ("set_wash_action", 0),
}


@dataclass(slots=True)
class MiioModelMap:
    model: str
    rules: dict[tuple[int, int], Any] = field(default_factory=dict)
    actions: dict[tuple[int, int], Any] = field(default_factory=dict)

    def legacy_map(self) -> dict[str, str]:
        """``{"siid.piid": miio name}``: the shape ``miio_lan`` reads from ``extra``."""
        return {f"{s}.{p}": r.prop for (s, p), r in self.rules.items()}


def _load_data_raw() -> dict[str, Any]:
    try:
        try:
            with open(DATA, "rb") as fh:
                raw = jsonwire.loads(fh.read())
        except FileNotFoundError:
            gz_path = DATA.with_suffix(".json.gz")
            try:
                with gzip.open(gz_path, "rb") as fh:
                    raw = jsonwire.loads(fh.read())
            except FileNotFoundError:
                return {}
        models_obj = raw.get("models") if isinstance(raw, dict) else None
        return dict(models_obj) if isinstance(models_obj, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


@lru_cache(maxsize=1)
def _data_cached() -> dict[str, Any]:
    return _load_data_raw()


def _data() -> dict[str, Any]:
    with _DATA_LOCK:
        return _data_cached()


_data.cache_info = _data_cached.cache_info  # type: ignore[attr-defined]
_data.cache_clear = _data_cached.cache_clear  # type: ignore[attr-defined]
_ORIG_DATA_FN = _data
_LOWER_CACHE: tuple[dict[str, Any], int, dict[str, str]] | None = None
_ACTIVE_DATA_REF: tuple[dict[str, Any], int] | None = None


def _use_rodata() -> bool:
    return (
        DATA == _DEFAULT_DATA
        and _data is _ORIG_DATA_FN
        and _data_cached.cache_info().currsize == 0
        and is_rodata_available()
    )


def _sync_data_cache() -> dict[str, Any]:
    global _ACTIVE_DATA_REF
    if _use_rodata():
        return {}
    data = _data()
    with _DATA_LOCK:
        ref = _ACTIVE_DATA_REF
        if ref is None or ref[0] is not data or ref[1] != len(data):
            _ACTIVE_DATA_REF = (data, len(data))
            _compiled_model.cache_clear()
            _is_unsupported_legacy_cached.cache_clear()
    return data


def _push_overlays_to_rust() -> None:
    if not is_rodata_available():
        return
    eng = get_catalog_engine()
    if hasattr(eng, "set_miio_file_overlay"):
        raw_file = jsonwire.dumps_bytes(_FILE_OVERLAY) if _FILE_OVERLAY else b"{}"
        with contextlib.suppress(Exception):
            eng.set_miio_file_overlay(raw_file)
    if hasattr(eng, "set_miio_ui_specs"):
        ui_flat = {
            m: v["miio_specs"]
            for m, v in _UI_OVERLAY.items()
            if isinstance(v, Mapping) and isinstance(v.get("miio_specs"), Mapping) and v["miio_specs"]
        }
        raw_ui = jsonwire.dumps_bytes(ui_flat) if ui_flat else b"{}"
        with contextlib.suppress(Exception):
            eng.set_miio_ui_specs(raw_ui)


def load_overlay_file(*paths: str | Path | None) -> int:
    """Load user ``unihome_miio2miot.json`` overlay file(s) live into Rust & Python caches.

    Accepts either ``{"models": {"vendor.dev.v1": {...}}}`` or direct ``{"vendor.dev.v1": {...}}``.
    Missing or unreadable files are skipped cleanly; passing no existing files clears file overlays.
    """
    merged: dict[str, Any] = {}
    for raw_p in paths:
        if not raw_p:
            continue
        p = Path(raw_p)
        if not p.is_file():
            continue
        try:
            doc = jsonwire.loads(p.read_bytes())
        except (OSError, ValueError):
            continue
        if not isinstance(doc, Mapping):
            continue
        src = doc.get("models") if isinstance(doc.get("models"), Mapping) else doc
        for k, v in src.items():
            if not isinstance(k, str) or k in ("source", "version", "meta") or not k.strip():
                continue
            if isinstance(v, str):
                merged[k.strip()] = v.strip()
            elif isinstance(v, Mapping):
                merged[k.strip()] = dict(v)
    with _DATA_LOCK:
        _FILE_OVERLAY.clear()
        _FILE_OVERLAY.update(merged)
        _push_overlays_to_rust()
        _compiled_model.cache_clear()
        _is_unsupported_legacy_cached.cache_clear()
    return len(merged)


def set_ui_customizes(user_rules: Mapping[str, Any] | None) -> int:
    """Extract model-level ``miio_specs`` from UI ``customizes`` rules and apply live."""
    extracted: dict[str, dict[str, Any]] = {}
    if isinstance(user_rules, Mapping):
        for raw_key, opts in user_rules.items():
            if not isinstance(opts, Mapping):
                continue
            key_s = str(raw_key).strip()
            if not key_s or ":" in key_s or any(ch in key_s for ch in "*?["):
                continue
            ms = opts.get("miio_specs")
            has_ms = isinstance(ms, Mapping) and bool(ms)
            has_ext = isinstance(opts.get("extend_model"), str) and bool(opts["extend_model"].strip())
            has_wp = isinstance(opts.get("without_props"), bool)
            if not (has_ms or has_ext or has_wp):
                continue
            entry: dict[str, Any] = {}
            if has_ms:
                entry["miio_specs"] = {str(sk): dict(sv) for sk, sv in ms.items() if isinstance(sv, Mapping)}
            if has_ext:
                entry["extend_model"] = str(opts["extend_model"]).strip()
            if has_wp:
                entry["without_props"] = bool(opts["without_props"])
            extracted[key_s] = entry
    with _DATA_LOCK:
        _UI_OVERLAY.clear()
        _UI_OVERLAY.update(extracted)
        _push_overlays_to_rust()
        _compiled_model.cache_clear()
        _is_unsupported_legacy_cached.cache_clear()
    return len(extracted)


def clear_overlays() -> None:
    """Clear both ``unihome_miio2miot.json`` and UI ``miio_specs`` hot-overrides."""
    with _DATA_LOCK:
        _FILE_OVERLAY.clear()
        _UI_OVERLAY.clear()
        _push_overlays_to_rust()
        _compiled_model.cache_clear()
        _is_unsupported_legacy_cached.cache_clear()


def clear_derived_caches() -> None:
    """Release derived per-model caches while keeping the shipped miio2miot table warm."""
    with _DATA_LOCK:
        _compiled_model.cache_clear()
        _is_unsupported_legacy_cached.cache_clear()
        if is_rodata_available():
            eng = get_catalog_engine()
            fn = getattr(eng, "clear_miio_overlay_cache", None)
            if callable(fn):
                with contextlib.suppress(Exception):
                    fn()


def clear_cache() -> None:
    """Release the cached miio2miot mapping table (preserving active user overlays)."""
    global _LOWER_CACHE, _ACTIVE_DATA_REF
    with _DATA_LOCK:
        _LOWER_CACHE = None
        _ACTIVE_DATA_REF = None
        _data_cached.cache_clear()
        _compiled_model.cache_clear()
        _is_unsupported_legacy_cached.cache_clear()
        if is_rodata_available():
            eng = get_catalog_engine()
            fn = getattr(eng, "clear_miio_overlay_cache", None)
            if callable(fn):
                with contextlib.suppress(Exception):
                    fn()


def _lookup_overlay_dict(table: Mapping[str, Any], model: str) -> Any:
    if not table:
        return None
    if model in table:
        return table[model]
    low = model.lower()
    if low in table:
        return table[low]
    for k, v in table.items():
        if k.lower() == low:
            return v
    return None


def _lookup_base_raw(model: str) -> Any:
    """Look up ``model`` in the base mapping table, prioritizing exact match then case-insensitive."""
    global _LOWER_CACHE
    if _use_rodata():
        from unihome.core.spec_store import get_spec_store

        return get_spec_store().miio_raw(model)
    data = _data()
    if model in data:
        return data[model]
    low = model.lower()
    if low in data:
        return data[low]
    with _DATA_LOCK:
        got = _LOWER_CACHE
        if got is not None and got[0] is data and got[1] == len(data):
            lower_map = got[2]
        else:
            lower_map = {}
            for k in data:
                if isinstance(k, str):
                    lower_map.setdefault(k.lower(), k)
            _LOWER_CACHE = (data, len(data), lower_map)
    actual = lower_map.get(low)
    return data.get(actual) if actual is not None else None


def _merge_entry_layer(merged: dict[str, Any], layer: Mapping[str, Any], depth: int) -> dict[str, Any]:
    out = dict(merged)
    if "miio_specs" in out and isinstance(out["miio_specs"], Mapping):
        out["miio_specs"] = dict(out["miio_specs"])
    base = layer.get("extend_model")
    if isinstance(base, str) and base:
        parent = _entry(base, depth + 1) or {}
        for pk, pv in parent.items():
            if pk == "miio_specs" and isinstance(pv, Mapping):
                cur_s = dict(pv)
                if isinstance(out.get("miio_specs"), Mapping):
                    cur_s.update(out["miio_specs"])
                out["miio_specs"] = cur_s
            elif pk not in out:
                out[pk] = pv
    for k, v in layer.items():
        if k == "miio_specs" and isinstance(v, Mapping):
            existing = out.get("miio_specs")
            if not isinstance(existing, dict):
                existing = {}
                out["miio_specs"] = existing
            existing.update(v)
        elif k != "extend_model":
            out[k] = v
    return out


def _entry(model: str, depth: int = 0) -> dict[str, Any] | None:
    if depth > 6:
        return None
    ui_hit = _lookup_overlay_dict(_UI_OVERLAY, model)
    file_hit = _lookup_overlay_dict(_FILE_OVERLAY, model)
    if isinstance(file_hit, str):
        return _entry(file_hit, depth + 1)
    raw = _lookup_base_raw(model)
    if isinstance(raw, str):
        merged = _entry(raw, depth + 1) or {}
    elif isinstance(raw, Mapping):
        merged = _merge_entry_layer({}, raw, depth)
    else:
        merged = {}
    if isinstance(file_hit, Mapping):
        merged = _merge_entry_layer(merged, file_hit, depth)
    if isinstance(ui_hit, Mapping):
        merged = _merge_entry_layer(merged, ui_hit, depth)
    return merged or None


def models() -> list[str]:
    extra_keys = set(_FILE_OVERLAY) | set(_UI_OVERLAY)
    if _use_rodata():
        from unihome.core.spec_store import get_spec_store

        fn = getattr(get_spec_store(), "miio_models", None)
        if callable(fn):
            base = {str(k) for k in fn()}
        else:
            base = {k for k in _load_data_raw() if isinstance(k, str)}
        return sorted(base | extra_keys)
    return sorted({k for k in _data() if isinstance(k, str)} | extra_keys)


@lru_cache(maxsize=256)
def _is_unsupported_legacy_cached(model: str) -> bool:
    if _use_rodata():
        eng = get_catalog_engine()
        fn = getattr(eng, "miio_is_unsupported_legacy", None)
        if callable(fn):
            return bool(fn(model))
    e = _entry(model)
    return bool(e and e.get("without_props"))


def is_unsupported_legacy(model: str | None) -> bool:
    """True when ``miio2miot`` marks the model ``without_props`` (custom RPCs instead of MIoT/get_prop)."""
    if not isinstance(model, str) or not model:
        return False
    _sync_data_cache()
    return _is_unsupported_legacy_cached(model)


is_unsupported_legacy.cache_info = _is_unsupported_legacy_cached.cache_info  # type: ignore[attr-defined]
is_unsupported_legacy.cache_clear = _is_unsupported_legacy_cached.cache_clear  # type: ignore[attr-defined]


@lru_cache(maxsize=256)
def _compiled_model(model: str) -> MiioModelMap | None:
    if _use_rodata():
        eng = get_catalog_engine()
        fn = getattr(eng, "miio_model_summary", None)
        if callable(fn):
            summary = fn(model)
            if summary is None:
                return None
            rules_raw, actions_raw = summary
            out = MiioModelMap(model=model)
            for row in rules_raw:
                siid, piid, prop = row[0], row[1], row[2]
                setter = str(row[3]) if len(row) > 3 and row[3] is not None else None
                out.rules[(int(siid), int(piid))] = _RustMiioRule(
                    model, int(siid), int(piid), str(prop), setter
                )
            for siid, aiid, setter in actions_raw:
                out.actions[(int(siid), int(aiid))] = _RustMiioActionRule(
                    model, int(siid), int(aiid), str(setter)
                )
            return out if (out.rules or out.actions) else None
    e = _entry(model)
    if not e or e.get("without_props"):
        return None
    specs = e.get("miio_specs")
    if not isinstance(specs, dict):
        return None
    out = MiioModelMap(model=model)
    for key, spec in specs.items():
        if not isinstance(spec, dict):
            continue
        kstr = str(key)
        am = _ACTION_KEY.match(kstr)
        if am:
            raw_setter = spec.get("setter")
            setter = raw_setter if isinstance(raw_setter, str) else ("set" if raw_setter is True else None)
            if setter:
                out.actions[(int(am.group(1)), int(am.group(2)))] = MiioActionRule(
                    setter=setter,
                    set_template=spec.get("set_template") if isinstance(spec.get("set_template"), str) else None,
                )
            continue
        m = _PROP_KEY.match(kstr)
        if not m or not isinstance(spec.get("prop"), str):
            continue
        setter = spec.get("setter")
        if setter is True:
            setter = f"set_{spec['prop']}"
        elif not isinstance(setter, str):
            setter = None
        mapping = spec.get("dict")
        raw_ratio = spec.get("value_ratio")
        ratio: float | None = None
        if _finite_num(raw_ratio) and raw_ratio != 0:
            try:
                f = float(raw_ratio)
                if math.isfinite(f) and f != 0:
                    ratio = f
            except OverflowError:
                ratio = None
        out.rules[(int(m.group(1)), int(m.group(2)))] = MiioRule(
            prop=spec["prop"],
            setter=setter,
            set_template=spec.get("set_template") if isinstance(spec.get("set_template"), str) else None,
            template=spec.get("template") if isinstance(spec.get("template"), str) else None,
            mapping={str(k): v for k, v in mapping.items()} if isinstance(mapping, dict) else None,
            fmt=spec.get("format") if isinstance(spec.get("format"), str) else None,
            ratio=ratio,
        )
    return out if (out.rules or out.actions) else None


def for_model(model: str | None) -> MiioModelMap | None:
    """The map for ``model``, or None (unknown, or needs custom read commands)."""
    if not isinstance(model, str) or not model:
        return None
    _sync_data_cache()
    return _compiled_model(model)
