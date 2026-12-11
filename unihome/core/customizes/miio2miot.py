"""Legacy miio devices behind a MIoT spec (data from hass-xiaomi-miot, Apache-2.0).

Older Wi-Fi devices answer ``get_prop`` with named properties instead of MIoT
``get_properties``. The shipped data (``data/miio2miot.json``, see third_party/miot/NOTICE.md)
says, per model, which miio name and setter stand behind each spec property. This module
reads it and turns values both ways. Only simple, fully understood shapes are used:

* read: raw value, ``dict`` (miio -> spec value), ``format`` onoff / bool, ``value_ratio`` and the
  ``value/<n>`` templates; any other read template leaves the raw value.
* write: setter method (``true`` means ``set_<prop>``) with ``[value]``, a reversed ``dict``,
  on/off for onoff, or one of the simple ``set_template`` shapes listed in :data:`_SET_SHAPES`.
  Anything else is not writable here (the router then tries another path).

Models that need custom read commands (``without_props``) are skipped.
"""
from __future__ import annotations

import gzip
import json
import math
import re
import threading
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from unihome.core.customizes.spec_patch import is_finite_number as _finite_num

DATA = Path(__file__).parent / "data" / "miio2miot.json"
_DATA_LOCK = threading.RLock()
_PROP_KEY = re.compile(r"^prop\.(\d+)\.(\d+)$")
_ACTION_KEY = re.compile(r"^action\.(\d+)\.(\d+)$")
_DIV_TEMPLATE = re.compile(r"^\{\{\s*value(?:\|default\(0(?:,\s*true)?\))?\s*/\s*([0-9.]+)\s*\}\}$")
_BOOL_STRS = frozenset({"0", "1", "true", "false"})
_TRUE_STRS = frozenset({"1", "true"})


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
                self._set_shape_fn = _SET_SHAPES.get(norm)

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
                if v == value:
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
                    self._set_shape_fn = _SET_SHAPES.get(norm)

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


def _raw_key(k: str) -> Any:
    try:
        return int(k)
    except ValueError:
        return k


def _int(v: Any, default: int) -> int:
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
                arr = json.loads(s)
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


def _set_shape(tpl: str, value: Any) -> list[Any] | None:
    fn = _SET_SHAPES.get(_norm_tpl(tpl))
    return fn(value) if fn else None


@dataclass(slots=True)
class MiioModelMap:
    model: str
    rules: dict[tuple[int, int], MiioRule] = field(default_factory=dict)
    actions: dict[tuple[int, int], MiioActionRule] = field(default_factory=dict)

    def legacy_map(self) -> dict[str, str]:
        """``{"siid.piid": miio name}``: the shape ``miio_lan`` reads from ``extra``."""
        return {f"{s}.{p}": r.prop for (s, p), r in self.rules.items()}


@lru_cache(maxsize=1)
def _data_cached() -> dict[str, Any]:
    try:
        try:
            with open(DATA, "rb") as fh:
                raw = json.load(fh)
        except FileNotFoundError:
            gz_path = DATA.with_suffix(".json.gz")
            try:
                with gzip.open(gz_path, "rb") as fh:
                    raw = json.load(fh)
            except FileNotFoundError:
                return {}
        models_obj = raw.get("models") if isinstance(raw, dict) else None
        return dict(models_obj) if isinstance(models_obj, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def _data() -> dict[str, Any]:
    with _DATA_LOCK:
        return _data_cached()


_data.cache_info = _data_cached.cache_info  # type: ignore[attr-defined]
_data.cache_clear = _data_cached.cache_clear  # type: ignore[attr-defined]


_LOWER_CACHE: tuple[dict[str, Any], int, dict[str, str]] | None = None
_ACTIVE_DATA_REF: tuple[dict[str, Any], int] | None = None


def _sync_data_cache() -> dict[str, Any]:
    global _ACTIVE_DATA_REF
    data = _data()
    with _DATA_LOCK:
        ref = _ACTIVE_DATA_REF
        if ref is None or ref[0] is not data or ref[1] != len(data):
            _ACTIVE_DATA_REF = (data, len(data))
            _compiled_model.cache_clear()
            _is_unsupported_legacy_cached.cache_clear()
    return data


def clear_cache() -> None:
    """Release the cached miio2miot mapping table."""
    global _LOWER_CACHE, _ACTIVE_DATA_REF
    with _DATA_LOCK:
        _LOWER_CACHE = None
        _ACTIVE_DATA_REF = None
        _data_cached.cache_clear()
        _compiled_model.cache_clear()
        _is_unsupported_legacy_cached.cache_clear()


def _lookup_raw(model: str) -> Any:
    """Look up ``model`` in the mapping table, prioritizing exact match then case-insensitive."""
    global _LOWER_CACHE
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


def _entry(model: str, depth: int = 0) -> dict[str, Any] | None:
    if depth > 6:
        return None
    raw = _lookup_raw(model)
    if isinstance(raw, str):
        return _entry(raw, depth + 1)
    if not isinstance(raw, dict):
        return None
    base = raw.get("extend_model")
    merged: dict[str, Any] = {}
    if isinstance(base, str):
        parent = _entry(base, depth + 1) or {}
        pspecs = parent.get("miio_specs")
        merged = {**parent, "miio_specs": dict(pspecs) if isinstance(pspecs, dict) else {}}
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


def models() -> list[str]:
    return sorted(k for k in _data() if isinstance(k, str))


@lru_cache(maxsize=256)
def _is_unsupported_legacy_cached(model: str) -> bool:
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
            prop=spec["prop"], setter=setter,
            set_template=spec.get("set_template") if isinstance(spec.get("set_template"), str) else None,
            template=spec.get("template") if isinstance(spec.get("template"), str) else None,
            mapping={str(k): v for k, v in mapping.items()} if isinstance(mapping, dict) else None,
            fmt=spec.get("format") if isinstance(spec.get("format"), str) else None,
            ratio=ratio)
    return out if (out.rules or out.actions) else None


def for_model(model: str | None) -> MiioModelMap | None:
    """The map for ``model``, or None (unknown, or needs custom read commands)."""
    if not isinstance(model, str) or not model:
        return None
    _sync_data_cache()
    return _compiled_model(model)
