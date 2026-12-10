"""Compact snapshot of the devices the user allowed for AI, and nothing else.

The model sees short aliases (``d1``, ``d2``...) instead of device ids, prop ids such as
``light.brightness`` with their type, range, enum and unit, the safe actions, and the current
values. Names and values are cleaned (no control characters, length capped) and the whole
snapshot has a hard budget in devices and characters.

Every device carries its risk class (:func:`risk_of`), which the validator uses to keep
risky steps behind a confirm in the panel.
"""
from __future__ import annotations

import json
import math
import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from unihome.core.spec import INT_FORMATS, NUMERIC_FORMATS, DeviceSpec, SpecProperty

MAX_DEVICES = 60
MAX_CHARS = 24_000
MAX_PROPS_PER_DEVICE = 16
MAX_ACTIONS_PER_DEVICE = 6
MAX_ENUM = 24
MAX_ARGS = 4
NAME_LEN = 40
VALUE_LEN = 40

# Risk classes: never run by AI on its own (confirm in the panel); locks are never unlocked.
RISK_LOCK = "lock"
RISK_OPENER = "opener"
RISK_VALVE = "valve"
RISK_HEATER = "heater"
RISK_COOKING = "cooking"
RISK_ALARM = "alarm"
RISK_CAMERA = "camera"
RISK_CLASSES = (RISK_LOCK, RISK_OPENER, RISK_VALVE, RISK_HEATER, RISK_COOKING, RISK_ALARM,
                RISK_CAMERA)

# (class, words) checked against the MIoT device type and service names, word by word
_RISK_WORDS: tuple[tuple[str, frozenset[str]], ...] = (
    (RISK_LOCK, frozenset({"lock", "door-lock", "doorlock", "smart-lock", "lock-control"})),
    (RISK_OPENER, frozenset({"door", "window-opener", "window", "garage", "garage-door",
                             "gate", "door-opener", "doorbell-lock"})),
    (RISK_VALVE, frozenset({"valve", "gas-valve", "water-valve", "gas"})),
    (RISK_HEATER, frozenset({"heater", "water-heater", "electric-heater", "bath-heater",
                             "radiator", "electric-blanket", "heating", "fireplace",
                             "oil-heater", "warmer"})),
    (RISK_COOKING, frozenset({"oven", "kettle", "cooker", "rice-cooker", "pressure-cooker",
                              "cooktop", "induction-cooker", "induction-cooktop", "stove",
                              "microwave-oven", "microwave", "air-fryer", "fryer", "steamer",
                              "health-pot", "cooking", "toaster", "grill", "multicooker"})),
    (RISK_ALARM, frozenset({"alarm", "arming", "security-system", "alarm-panel", "guard"})),
    (RISK_CAMERA, frozenset({"camera", "camera-control", "video-doorbell", "cateye",
                             "camera-privacy", "privacy"})),
)
# service names that look risky by word but are harmless settings
_NOT_RISKY_SERVICES = frozenset({"physical-controls-locked", "screen-lock", "child-lock",
                                 "indicator-light", "alarm-clock"})

# actions never offered to the model on any device
_UNSAFE_ACTION_WORDS = ("reset", "reboot", "restart", "restore", "unbind", "delete", "format",
                        "upgrade", "firmware", "factory", "erase", "pair", "unpair", "ota")

# never offered on a lock (the validator also refuses them)
_LOCK_OPEN_WORDS = ("unlock", "open", "unlatch", "release", "disarm")

_CTRL = re.compile(r"[\x00-\x1f\x7f\u2028\u2029\u200b-\u200f\u202a-\u202e\u2066-\u2069]")
_SLUG_RE = re.compile(r"[^a-z0-9-]+")


def is_zh(lang: str | None) -> bool:
    """Return True when *lang* is a Chinese locale tag."""
    return str(lang or "").lower().startswith("zh")


def clean_text(v: Any, limit: int = NAME_LEN) -> str:
    """One line of plain text: no control, bidi or zero-width characters, length capped."""
    raw = str(v if v is not None else "")
    if raw.isascii():
        s = _CTRL.sub(" ", raw) if any(ord(c) < 32 or ord(c) == 127 for c in raw) else raw
    else:
        s = _CTRL.sub(" ", unicodedata.normalize("NFKC", raw))
    return " ".join(s.split())[:limit]


def risk_of(kind: str, services: Iterable[str] = ()) -> str | None:
    """Risk class from the MIoT device type and its service names, or ``None``."""
    k = (kind or "").strip().lower()
    names = [k]
    names.extend(
        sl for s in services if s and (sl := s.strip().lower()) not in _NOT_RISKY_SERVICES
    )
    for cls, words in _RISK_WORDS:
        for n in names:
            if n in words:
                return cls
    return None


@dataclass(slots=True)
class AiProp:
    id: str                          # "service.prop" as the model sees it
    siid: int
    piid: int
    type: str                        # bool | int | float | enum | string
    readable: bool = True
    writable: bool = False
    min: float | None = None
    max: float | None = None
    step: float | None = None
    enum: tuple[tuple[Any, str], ...] = ()     # (value, label)
    unit: str | None = None
    value: Any = None

    def to_prompt(self) -> dict[str, Any]:
        rw = "rw" if self.writable and self.type != "string" else "r"
        d: dict[str, Any] = {"id": self.id, "type": self.type, "rw": rw}
        if self.min is not None:
            d["min"], d["max"] = _num(self.min), _num(self.max)
            if self.step:
                d["step"] = _num(self.step)
        if self.enum:
            d["enum"] = [label for _v, label in self.enum]
        if self.unit and self.unit not in ("none", "None"):
            d["unit"] = clean_text(self.unit, 12)
        if self.value is not None:
            shown = self.shown(self.value)
            if shown is not None:
                d["value"] = shown
        return d

    def shown(self, v: Any) -> Any:
        if self.enum:
            for val, label in self.enum:
                if val == v:
                    return label
        if isinstance(v, (bool, int)):
            return v
        if isinstance(v, float):
            return v if math.isfinite(v) else None
        return clean_text(v, VALUE_LEN)


@dataclass(slots=True)
class AiAction:
    id: str
    siid: int
    aiid: int
    args: tuple[AiProp, ...] = ()

    def to_prompt(self) -> dict[str, Any]:
        d: dict[str, Any] = {"id": self.id}
        if self.args:
            d["args"] = [{k: v for k, v in a.to_prompt().items() if k not in ("rw", "value")}
                         for a in self.args]
        return d


@dataclass(slots=True)
class AiDevice:
    did: str
    name: str
    room: str = ""
    kind: str = ""                   # MIoT device type name, e.g. "light"
    risk: str | None = None
    props: tuple[AiProp, ...] = ()
    actions: tuple[AiAction, ...] = ()

    def prop(self, pid: str) -> AiProp | None:
        return next((p for p in self.props if p.id == pid), None)

    def action(self, aid: str) -> AiAction | None:
        return next((a for a in self.actions if a.id == aid), None)


def _num(v: Any) -> Any:
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


def _prop_type(p: SpecProperty) -> str:
    if p.is_bool:
        return "bool"
    if p.value_list:
        return "enum"
    if p.format in INT_FORMATS:
        return "int"
    if p.format in NUMERIC_FORMATS:
        return "float"
    return "string"


def _ai_prop(pid: str, p: SpecProperty, value: Any) -> AiProp:
    typ = _prop_type(p)
    rng = p.value_range
    enum = tuple((i.value, clean_text(i.description or str(i.value), 24))
                 for i in p.value_list[:MAX_ENUM]) if typ == "enum" else ()
    return AiProp(
        id=pid, siid=p.siid, piid=p.piid, type=typ, readable=p.readable, writable=p.writable,
        min=rng.min if rng is not None and typ in ("int", "float") else None,
        max=rng.max if rng is not None and typ in ("int", "float") else None,
        step=rng.step if rng is not None and typ in ("int", "float") else None,
        enum=enum, unit=p.unit, value=value,
    )


def _slug(s: str) -> str:
    return _SLUG_RE.sub("-", (s or "").lower()).strip("-") or "x"


def device_from_spec(
    did: str,
    name: str,
    spec: DeviceSpec,
    *,
    room: str = "",
    state: Mapping[tuple[int, int], Any] | None = None,
) -> AiDevice:
    """An :class:`AiDevice` from a MIoT spec and the hub's cached values."""
    state = state or {}
    kind = _slug(spec.urn.name)
    services = [svc.name for svc in spec.services.values()]
    used: set[str] = set()

    def ident(service: str, item: str, siid: int) -> str:
        base = f"{_slug(service)}.{_slug(item)}"
        if base in used:
            base = f"{_slug(service)}{siid}.{_slug(item)}"
        used.add(base)
        return base

    writable: list[AiProp] = []
    readonly: list[AiProp] = []
    for svc in spec.services.values():
        if svc.name in ("device-information",):
            continue
        for p in svc.properties.values():
            if not (p.readable or p.writable):
                continue
            ap = _ai_prop(ident(svc.name, p.name, svc.siid), p, state.get((p.siid, p.piid)))
            (writable if p.writable else readonly).append(ap)
    props = tuple((writable + readonly)[:MAX_PROPS_PER_DEVICE])

    risk = risk_of(kind, services)
    actions: list[AiAction] = []
    for svc in spec.services.values():
        for a in svc.actions.values():
            low = a.name.lower()
            if any(w in low for w in _UNSAFE_ACTION_WORDS):
                continue
            if risk == RISK_LOCK and any(w in low for w in _LOCK_OPEN_WORDS):
                continue
            args: list[AiProp] = []
            ok = len(a.in_) <= MAX_ARGS
            for piid in a.in_:
                p = svc.properties.get(piid)
                if p is None:
                    ok = False
                    break
                args.append(_ai_prop(f"{_slug(svc.name)}.{_slug(p.name)}", p, None))
            if not ok or any(x.type == "string" for x in args):
                continue
            aid = ident(svc.name, a.name, svc.siid)
            actions.append(AiAction(id=aid, siid=a.siid, aiid=a.aiid, args=tuple(args)))
            if len(actions) >= MAX_ACTIONS_PER_DEVICE:
                break
        if len(actions) >= MAX_ACTIONS_PER_DEVICE:
            break
    return AiDevice(did=did, name=clean_text(name) or did[-6:], room=clean_text(room, 24),
                    kind=kind, risk=risk, props=props, actions=tuple(actions))


@dataclass(slots=True)
class Catalog:
    """The allowed devices by alias, plus the prompt text the model sees."""

    devices: dict[str, AiDevice] = field(default_factory=dict)     # alias -> device
    omitted: int = 0                                              # left out by the budget
    text: str = "[]"
    _by_did: dict[str, tuple[str, AiDevice]] = field(default_factory=dict, repr=False, compare=False)

    def by_did(self, did: str) -> tuple[str, AiDevice] | None:
        hit = self._by_did.get(did)
        if hit is not None and self.devices.get(hit[0]) is hit[1]:
            return hit
        for alias, d in self.devices.items():
            if d.did == did:
                self._by_did[did] = (alias, d)
                return alias, d
        return None

    def resolve(self, ref: Any) -> tuple[str, AiDevice] | None:
        """Alias (``d3``) or device id of an allowed device; anything else is ``None``."""
        if not isinstance(ref, str) or not 0 < len(ref) <= 64:
            return None
        d = self.devices.get(ref)
        if d is not None:
            return ref, d
        return self.by_did(ref)


def device_prompt(alias: str, d: AiDevice) -> dict[str, Any]:
    row: dict[str, Any] = {"device": alias, "name": d.name}
    if d.room:
        row["room"] = d.room
    if d.kind:
        row["type"] = d.kind
    if d.risk:
        row["risk"] = d.risk
    row["props"] = [p.to_prompt() for p in d.props]
    if d.actions:
        row["actions"] = [a.to_prompt() for a in d.actions]
    return row


def build_catalog(
    devices: Iterable[AiDevice],
    *,
    max_devices: int = MAX_DEVICES,
    max_chars: int = MAX_CHARS,
) -> Catalog:
    """Number the devices ``d1..dN`` and render them within the budget."""
    cat = Catalog()
    rows: list[str] = []
    size = 2
    for d in devices:
        if len(cat.devices) >= max_devices:
            cat.omitted += 1
            continue
        alias = f"d{len(cat.devices) + 1}"
        text = json.dumps(device_prompt(alias, d), ensure_ascii=False, separators=(",", ":"))
        if size + len(text) + 1 > max_chars:
            cat.omitted += 1
            continue
        rows.append(text)
        size += len(text) + 1
        cat.devices[alias] = d
        cat._by_did[d.did] = (alias, d)
    cat.text = "[" + ",".join(rows) + "]"
    return cat


__all__ = [
    "RISK_CLASSES",
    "RISK_LOCK",
    "AiAction",
    "AiDevice",
    "AiProp",
    "Catalog",
    "build_catalog",
    "clean_text",
    "device_from_spec",
    "device_prompt",
    "is_zh",
    "risk_of",
]
