"""Legacy miio devices behind a MIoT spec (PARITY P1-8, data from hass-xiaomi-miot, Apache-2.0).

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

import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

DATA = Path(__file__).parent / "data" / "miio2miot.json"
_PROP_KEY = re.compile(r"^prop\.(\d+)\.(\d+)$")
_DIV_TEMPLATE = re.compile(r"^\{\{\s*value(?:\|default\(0(?:,\s*true)?\))?\s*/\s*([0-9.]+)\s*\}\}$")


@dataclass(slots=True)
class MiioRule:
    prop: str
    setter: str | None = None
    set_template: str | None = None
    template: str | None = None
    mapping: dict[str, Any] | None = None       # miio value (as text) -> spec value
    fmt: str | None = None
    ratio: float | None = None

    def decode(self, raw: Any) -> Any:
        v = raw
        if self.mapping is not None:
            key = str(v).lower() if isinstance(v, bool) else str(v)
            if key in self.mapping:
                return self.mapping[key]
        if self.fmt == "onoff":
            if isinstance(v, str) and v.lower() in ("on", "off"):
                return v.lower() == "on"
        elif self.fmt == "bool":
            if isinstance(v, (int, str)) and str(v).lower() in ("0", "1", "true", "false"):
                return str(v).lower() in ("1", "true")
        if self.ratio and isinstance(v, (int, float)) and not isinstance(v, bool):
            return round(v * self.ratio, 6)
        if self.template:
            m = _DIV_TEMPLATE.match(self.template.strip())
            if m:
                try:
                    return float(v or 0) / float(m.group(1))
                except (TypeError, ValueError):
                    return v
        return v

    def encode(self, value: Any) -> tuple[str, list[Any]] | None:
        """``(method, params)`` for a write, or None when this shape is not supported."""
        if not self.setter:
            return None
        if self.set_template:
            params = _set_shape(self.set_template, value)
            return (self.setter, params) if params is not None else None
        if self.mapping is not None:
            for k, v in self.mapping.items():
                if v == value:
                    return self.setter, [_raw_key(k)]
            return None
        if self.fmt == "onoff":
            return self.setter, ["on" if value else "off"]
        if self.ratio:
            return self.setter, [round(value / self.ratio)]
        if self.template:
            return None                      # read side is transformed; the inverse is unknown
        return self.setter, [value]


def _raw_key(k: str) -> Any:
    try:
        return int(k)
    except ValueError:
        return k


def _int(v: Any, default: int) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


_SET_SHAPES: dict[str, Any] = {
    "{{ [value] }}": lambda v: [v],
    "{{ [value|int] }}": lambda v: [_int(v, 0)],
    "{{ [value|int(0)] }}": lambda v: [_int(v, 0)],
    "{{ [value|int(1)] }}": lambda v: [_int(v, 1)],
    "{{ [value|int - 1] }}": lambda v: [_int(v, 0) - 1],
    "{{ [value,\"smooth\",500] }}": lambda v: [v, "smooth", 500],
    "{{ [100 if value else 0] }}": lambda v: [100 if v else 0],
    "{{ [value|int(0) * 25] }}": lambda v: [_int(v, 0) * 25],
    "{{ [\"on\" if value else \"off\"] }}": lambda v: ["on" if v else "off"],
}


def _set_shape(tpl: str, value: Any) -> list[Any] | None:
    fn = _SET_SHAPES.get(re.sub(r"\s+", " ", tpl.strip()))
    return fn(value) if fn else None


@dataclass(slots=True)
class MiioModelMap:
    model: str
    rules: dict[tuple[int, int], MiioRule] = field(default_factory=dict)

    def legacy_map(self) -> dict[str, str]:
        """``{"siid.piid": miio name}``: the shape ``miio_lan`` reads from ``extra``."""
        return {f"{s}.{p}": r.prop for (s, p), r in self.rules.items()}


@lru_cache(maxsize=1)
def _data() -> dict[str, Any]:
    try:
        return dict(json.loads(DATA.read_text(encoding="utf-8")).get("models") or {})
    except (OSError, ValueError):
        return {}


def _entry(model: str, depth: int = 0) -> dict[str, Any] | None:
    if depth > 6:
        return None
    raw = _data().get(model)
    if isinstance(raw, str):
        return _entry(raw, depth + 1)
    if not isinstance(raw, dict):
        return None
    base = raw.get("extend_model")
    merged: dict[str, Any] = {}
    if isinstance(base, str):
        parent = _entry(base, depth + 1) or {}
        merged = {**parent, "miio_specs": dict(parent.get("miio_specs") or {})}
    for k, v in raw.items():
        if k == "miio_specs" and isinstance(v, dict):
            merged.setdefault("miio_specs", {}).update(v)
        elif k != "extend_model":
            merged[k] = v
    return merged


def models() -> list[str]:
    return sorted(_data())


def for_model(model: str | None) -> MiioModelMap | None:
    """The map for ``model``, or None (unknown, or needs custom read commands)."""
    if not model:
        return None
    e = _entry(model)
    if not e or e.get("without_props"):
        return None
    out = MiioModelMap(model=model)
    for key, spec in (e.get("miio_specs") or {}).items():
        m = _PROP_KEY.match(str(key))
        if not m or not isinstance(spec, dict) or not isinstance(spec.get("prop"), str):
            continue
        setter = spec.get("setter")
        if setter is True:
            setter = f"set_{spec['prop']}"
        elif not isinstance(setter, str):
            setter = None
        mapping = spec.get("dict")
        ratio = spec.get("value_ratio")
        out.rules[(int(m.group(1)), int(m.group(2)))] = MiioRule(
            prop=spec["prop"], setter=setter,
            set_template=spec.get("set_template") if isinstance(spec.get("set_template"), str) else None,
            template=spec.get("template") if isinstance(spec.get("template"), str) else None,
            mapping={str(k): v for k, v in mapping.items()} if isinstance(mapping, dict) else None,
            fmt=spec.get("format") if isinstance(spec.get("format"), str) else None,
            ratio=float(ratio) if isinstance(ratio, (int, float)) and not isinstance(ratio, bool) else None)
    return out if out.rules else None
