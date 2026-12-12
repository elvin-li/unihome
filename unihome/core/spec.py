"""MIoT spec engine: parse miot-spec-v2 instance JSON and load it with a disk cache.

The instance document layout is the public miot-spec format:
``{"type": urn, "description": str, "services": [{"iid", "type", "description",
"properties": [...], "actions": [...], "events": [...]}]}``.

Network access is injected (``SpecFetcher``), so the engine itself never does I/O
other than reading and writing its cache directory (off the event loop).
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import os
import re
import sys
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import quote as _url_quote

from unihome.core._io import atomic_write_json

if TYPE_CHECKING:
    from pathlib import Path

_LOG = logging.getLogger(__name__)

INT_FORMATS = frozenset(
    {"uint8", "uint16", "uint32", "uint64", "int8", "int16", "int32", "int64"}
)
NUMERIC_FORMATS = INT_FORMATS | {"float"}
_SCALAR = (bool, int, float, str)      # what a value-list ``value`` may be


class SpecError(Exception):
    """Spec document is malformed or could not be loaded."""


# --------------------------------------------------------------------- urn


@dataclass(frozen=True, slots=True)
class Urn:
    """``urn:<namespace>:<kind>:<name>:<value>[:<vendor>[:<version>]]``."""

    raw: str
    namespace: str = ""
    kind: str = ""
    name: str = ""
    value: str = ""
    vendor: str = ""
    version: int | None = None

    @classmethod
    def _from_str(cls, raw: str, *, intern_raw: bool = False) -> Urn:
        parts = raw.split(":")
        if len(parts) < 4 or parts[0] != "urn":
            return cls(raw=raw, name=raw)
        ver: int | None = None
        if len(parts) > 6 and parts[6].isdigit():
            ver = int(parts[6])
        return cls(
            raw=sys.intern(raw) if intern_raw else raw,
            namespace=sys.intern(parts[1]),
            kind=sys.intern(parts[2]),
            name=sys.intern(parts[3]),
            value=sys.intern(parts[4]) if len(parts) > 4 and parts[4] else "",
            vendor=sys.intern(parts[5]) if len(parts) > 5 and parts[5] else "",
            version=ver,
        )

    @classmethod
    def parse(cls, raw: str) -> Urn:
        if not raw:
            return _EMPTY_URN if cls is Urn else cls(raw="", name="")
        if cls is Urn and type(raw) is str:
            return _parse_urn_cached(raw)
        return cls._from_str(str(raw) if type(raw) is not str else raw)

    @property
    def model_hint(self) -> str:
        """For a device urn the vendor slot holds the model with '.' -> '-'.

        Only a hint: model names may contain '-' themselves.
        """
        return self.vendor


_EMPTY_URN = Urn(raw="", name="")


@lru_cache(maxsize=4096)
def _parse_urn_cached(raw: str) -> Urn:
    return Urn._from_str(raw, intern_raw=True)


# --------------------------------------------------------------- elements


@dataclass(frozen=True, slots=True)
class ValueRange:
    min: float
    max: float
    step: float | None = None


@dataclass(frozen=True, slots=True)
class ValueListItem:
    value: Any
    description: str = ""


class _PropListCache:
    """Lazy value-list lookup indices stored outside dataclass fields."""

    __slots__ = ("_list_cache",)


@dataclass(slots=True)
class SpecProperty(_PropListCache):
    siid: int
    piid: int
    urn: Urn
    description: str = ""
    format: str = "string"
    access: tuple[str, ...] = ()
    unit: str | None = None
    value_range: ValueRange | None = None
    value_list: tuple[ValueListItem, ...] = ()
    service_name: str = ""
    transform: dict[str, Any] | None = None     # read-side value fix from a spec patch
    icon: str | None = None

    @property
    def name(self) -> str:
        return self.urn.name

    @property
    def readable(self) -> bool:
        return "read" in self.access

    @property
    def writable(self) -> bool:
        return "write" in self.access

    @property
    def notifiable(self) -> bool:
        return "notify" in self.access

    @property
    def is_bool(self) -> bool:
        return self.format == "bool"

    @property
    def is_numeric(self) -> bool:
        return self.format in NUMERIC_FORMATS

    def _get_list_cache(
        self,
    ) -> tuple[tuple[ValueListItem, ...], frozenset[Any], dict[str, Any], dict[Any, str]]:
        vl = self.value_list
        try:
            cached = self._list_cache
        except AttributeError:
            cached = None
        if cached is None or cached[0] is not vl:
            vals: list[Any] = []
            by_desc: dict[str, Any] = {}
            by_val: dict[Any, str] = {}
            for item in vl:
                vals.append(item.value)
                by_desc.setdefault(_norm(item.description), item.value)
                by_val.setdefault(item.value, item.description)
            cached = (vl, frozenset(vals), by_desc, by_val)
            self._list_cache = cached
        return cached

    def list_value(self, description: str) -> Any:
        """Map a value-list description (case/space-insensitive) to its value."""
        if not self.value_list:
            raise KeyError(description)
        _, _, by_desc, _ = self._get_list_cache()
        want = _norm(description)
        if want in by_desc:
            return by_desc[want]
        raise KeyError(description)

    def list_description(self, value: Any) -> str | None:
        if not self.value_list:
            return None
        _, _, _, by_val = self._get_list_cache()
        try:
            return by_val.get(value)
        except TypeError:
            for item in self.value_list:
                if item.value == value:
                    return item.description
            return None


@dataclass(slots=True)
class SpecAction:
    siid: int
    aiid: int
    urn: Urn
    description: str = ""
    in_: tuple[int, ...] = ()   # piids within the same service
    out: tuple[int, ...] = ()
    service_name: str = ""

    @property
    def name(self) -> str:
        return self.urn.name


@dataclass(slots=True)
class SpecEvent:
    siid: int
    eiid: int
    urn: Urn
    description: str = ""
    arguments: tuple[int, ...] = ()  # piids
    service_name: str = ""

    @property
    def name(self) -> str:
        return self.urn.name


class _ServiceNameCache:
    """Lazy name-lookup indices stored outside dataclass fields."""

    __slots__ = ("_action_by_name", "_event_by_name", "_prop_by_name")


@dataclass(slots=True)
class SpecService(_ServiceNameCache):
    siid: int
    urn: Urn
    description: str = ""
    properties: dict[int, SpecProperty] = field(default_factory=dict)
    actions: dict[int, SpecAction] = field(default_factory=dict)
    events: dict[int, SpecEvent] = field(default_factory=dict)

    @property
    def name(self) -> str:
        return self.urn.name

    def prop(self, name: str) -> SpecProperty | None:
        props = self.properties
        if not props:
            return None
        try:
            cached = self._prop_by_name
        except AttributeError:
            cached = None
        if cached is None or cached[0] != len(props):
            by_name: dict[str, SpecProperty] = {}
            for p in props.values():
                by_name.setdefault(p.name, p)
            cached = (len(props), by_name)
            self._prop_by_name = cached
        return cached[1].get(name)

    def action(self, name: str) -> SpecAction | None:
        actions = self.actions
        if not actions:
            return None
        try:
            cached = self._action_by_name
        except AttributeError:
            cached = None
        if cached is None or cached[0] != len(actions):
            by_name: dict[str, SpecAction] = {}
            for a in actions.values():
                by_name.setdefault(a.name, a)
            cached = (len(actions), by_name)
            self._action_by_name = cached
        return cached[1].get(name)

    def event(self, name: str) -> SpecEvent | None:
        events = self.events
        if not events:
            return None
        try:
            cached = self._event_by_name
        except AttributeError:
            cached = None
        if cached is None or cached[0] != len(events):
            by_name: dict[str, SpecEvent] = {}
            for e in events.values():
                by_name.setdefault(e.name, e)
            cached = (len(events), by_name)
            self._event_by_name = cached
        return cached[1].get(name)


class _DeviceSpecCache:
    """Lazy service-name index stored outside dataclass fields."""

    __slots__ = ("_services_by_name",)


@dataclass(slots=True)
class DeviceSpec(_DeviceSpecCache):
    urn: Urn
    description: str = ""
    services: dict[int, SpecService] = field(default_factory=dict)

    @property
    def type(self) -> str:
        return self.urn.raw

    def _svc_map(self) -> dict[str, list[SpecService]]:
        svcs = self.services
        try:
            cached = self._services_by_name
        except AttributeError:
            cached = None
        if cached is None or cached[0] != len(svcs):
            by_name: dict[str, list[SpecService]] = {}
            for s in svcs.values():
                by_name.setdefault(s.name, []).append(s)
            cached = (len(svcs), by_name)
            self._services_by_name = cached
        return cached[1]

    def service(self, key: int | str) -> SpecService | None:
        if isinstance(key, int):
            return self.services.get(key)
        if not self.services:
            return None
        hit = self._svc_map().get(key)
        return hit[0] if hit else None

    def services_named(self, name: str) -> list[SpecService]:
        if not self.services:
            return []
        hit = self._svc_map().get(name)
        return list(hit) if hit else []

    def prop(self, siid: int, piid: int) -> SpecProperty | None:
        s = self.services.get(siid)
        return s.properties.get(piid) if s else None

    def action(self, siid: int, aiid: int) -> SpecAction | None:
        s = self.services.get(siid)
        return s.actions.get(aiid) if s else None

    def event(self, siid: int, eiid: int) -> SpecEvent | None:
        s = self.services.get(siid)
        return s.events.get(eiid) if s else None

    def find_prop(self, service: str, prop: str) -> SpecProperty | None:
        if not self.services:
            return None
        for s in self._svc_map().get(service, ()):
            p = s.prop(prop)
            if p:
                return p
        return None

    def iter_props(self) -> Iterable[SpecProperty]:
        for s in self.services.values():
            yield from s.properties.values()


# ----------------------------------------------------------------- parsing


_NORM_RE = re.compile(r"[\s_\-]+")
_ASCII_NORM_TRANS = str.maketrans("", "", " \t\r\n\v\f\x1c\x1d\x1e\x1f_-")


@lru_cache(maxsize=2048)
def _norm_str(text: str) -> str:
    if text.isascii():
        return text.translate(_ASCII_NORM_TRANS).lower()
    return _NORM_RE.sub("", text).lower()


def _norm(text: str) -> str:
    return _norm_str(text) if type(text) is str else _norm_str(str(text))


def _int(v: Any, what: str) -> int:
    try:
        return int(v)
    except (TypeError, ValueError, OverflowError):      # OverflowError: int(float("inf"))
        raise SpecError(f"bad {what}: {str(v)[:40]!r}") from None


def _obj(v: Any, what: str) -> dict[str, Any]:
    """``v`` as a JSON object; anything else is a malformed spec."""
    if not isinstance(v, dict):
        raise SpecError(f"bad {what}: not an object")
    return v


def _seq(v: Any, what: str) -> Sequence[Any]:
    """``v`` as a JSON array (``null`` or missing is empty); anything else is a malformed spec."""
    if v is None:
        return ()
    if not isinstance(v, (list, tuple)):
        raise SpecError(f"bad {what}: not an array")
    return v


_EMPTY_DESCRIPTIONS = frozenset({"", "na", "n/a"})
_MAX_ACCESS_POOL = 32
_ACCESS_POOL: dict[tuple[str, ...], tuple[str, ...]] = {}
_MAX_VALUE_RANGE_POOL = 256
_VALUE_RANGE_POOL: dict[tuple[float, float, float | None], ValueRange] = {}


def _norm_desc(raw: Any, fallback: str = "") -> str:
    """Return ``raw`` text unless empty or an ``NA``/``N/A`` placeholder, else ``fallback``."""
    if type(raw) is str:
        text = raw
    elif not raw:
        return fallback
    else:
        text = str(raw)
    if not text:
        return fallback
    stripped = text.strip()
    if not stripped or (len(stripped) <= 3 and stripped.lower() in _EMPTY_DESCRIPTIONS):
        return fallback
    if len(text) <= 32 and text.isascii():
        return sys.intern(text)
    return text


def _extract_model(doc: dict[str, Any], model: str | None = None) -> str:
    raw_model = doc.get("model")
    m = raw_model.strip() if isinstance(raw_model, str) else ""
    if not m and isinstance(model, str):
        m = model.strip()
    return m


def _resolve_doc_urn(doc: dict[str, Any], *, urn: str | None = None, model: str | None = None) -> str:
    """Resolve a device URN from ``type``, ``spec_type``, an explicit ``urn``, or ``model``."""
    for key in ("type", "spec_type"):
        raw = doc.get(key)
        s = raw.strip() if isinstance(raw, str) else str(raw or "").strip()
        if s:
            return s
    if isinstance(urn, str) and urn.strip():
        return urn.strip()
    m = _extract_model(doc, model)
    if m:
        try:
            from unihome.core.customizes.catalog import bundled_model_urn
        except ImportError:
            return ""
        hit = bundled_model_urn(m) or bundled_model_urn(m.lower())
        if hit:
            return hit
    return ""


def normalize_spec_descriptions(spec: DeviceSpec) -> DeviceSpec:
    """Normalize empty and ``NA``/``N/A`` descriptions across a parsed or restored ``DeviceSpec``."""
    spec.description = _norm_desc(spec.description, spec.urn.name)
    for svc in spec.services.values():
        svc.description = _norm_desc(svc.description, svc.urn.name)
        for p in svc.properties.values():
            p.description = _norm_desc(p.description, p.urn.name)
            if p.value_list:
                vl = p.value_list
                new_items: list[ValueListItem] | None = None
                for idx, item in enumerate(vl):
                    fb = "" if item.value is None else str(item.value)
                    nd = _norm_desc(item.description, fb)
                    if nd != item.description:
                        if new_items is None:
                            new_items = list(vl[:idx])
                        new_items.append(ValueListItem(item.value, nd))
                    elif new_items is not None:
                        new_items.append(item)
                if new_items is not None:
                    p.value_list = tuple(new_items)
        for a in svc.actions.values():
            a.description = _norm_desc(a.description, a.urn.name)
        for e in svc.events.values():
            e.description = _norm_desc(e.description, e.urn.name)
    return spec


_MAX_CENTIWATT_HINTS = 2048
_CENTIWATT_COMMENT_TOKENS = ("0.01w", "0.01 w", "100倍", "0.01倍", "centiwatt")
_PROP_CENTIWATT_HINTS: dict[tuple[str, int, int], bool] = {}


def is_centiwatt_comment_prop(dev_urn: str, siid: int, piid: int) -> bool:
    """Return True if ``(dev_urn, siid, piid)`` had a centiwatt ``comment`` hint when parsed."""
    if not _PROP_CENTIWATT_HINTS:
        return False
    return bool(_PROP_CENTIWATT_HINTS.get((dev_urn, siid, piid), False))


def _record_centiwatt_hint(dev_urn_raw: str, siid: int, piid: int, comment: Any) -> None:
    if not comment or not isinstance(comment, str):
        if _PROP_CENTIWATT_HINTS:
            _PROP_CENTIWATT_HINTS.pop((dev_urn_raw, siid, piid), None)
        return
    low = comment.lower()
    if any(tok in low for tok in _CENTIWATT_COMMENT_TOKENS):
        key = (dev_urn_raw, siid, piid)
        if key not in _PROP_CENTIWATT_HINTS and len(_PROP_CENTIWATT_HINTS) >= _MAX_CENTIWATT_HINTS:
            _PROP_CENTIWATT_HINTS.pop(next(iter(_PROP_CENTIWATT_HINTS)), None)
        _PROP_CENTIWATT_HINTS[key] = True
    elif _PROP_CENTIWATT_HINTS:
        _PROP_CENTIWATT_HINTS.pop((dev_urn_raw, siid, piid), None)


def _parse_property(siid: int, sname: str, d: dict[str, Any], *, dev_urn_raw: str = "") -> SpecProperty:
    d = _obj(d, "property")
    piid = _int(d.get("iid"), "piid")
    fmt = sys.intern(str(d.get("format") or "string"))
    vr = d.get("value-range")
    rng: ValueRange | None = None
    if isinstance(vr, (list, tuple)) and len(vr) >= 2:
        try:
            lo, hi = float(vr[0]), float(vr[1])
            step = float(vr[2]) if len(vr) > 2 and vr[2] not in (None, 0) else None
        except (TypeError, ValueError, OverflowError):
            raise SpecError(f"bad value-range for {siid}.{piid}") from None
        if not (math.isfinite(lo) and math.isfinite(hi) and (step is None or math.isfinite(step))):
            raise SpecError(f"bad value-range for {siid}.{piid}: not finite")
        if lo > hi:
            lo, hi = hi, lo
        vr_key = (lo, hi, step)
        rng = _VALUE_RANGE_POOL.get(vr_key)
        if rng is None:
            rng = ValueRange(lo, hi, step)
            if len(_VALUE_RANGE_POOL) >= _MAX_VALUE_RANGE_POOL:
                _VALUE_RANGE_POOL.pop(next(iter(_VALUE_RANGE_POOL)), None)
            _VALUE_RANGE_POOL[vr_key] = rng
    raw_vl = _seq(d.get("value-list"), "value-list")
    vl = (
        tuple(
            ValueListItem(
                item.get("value"),
                _norm_desc(
                    item.get("description"),
                    "" if item.get("value") is None else str(item.get("value")),
                ),
            )
            for item in raw_vl
            if isinstance(item, dict) and (item.get("value") is None or isinstance(item.get("value"), _SCALAR))
        )
        if raw_vl
        else ()
    )
    unit = d.get("unit")
    unit = None if unit in ("none", "") or not isinstance(unit, str) else sys.intern(unit)
    raw_icon = d.get("x-unihome-icon")
    icon = sys.intern(raw_icon.strip()) if isinstance(raw_icon, str) and raw_icon.strip() else None
    raw_access = _seq(d.get("access"), "access")
    if raw_access:
        access_tup = tuple(sys.intern(a) if type(a) is str else str(a) for a in raw_access)
        access = _ACCESS_POOL.get(access_tup)
        if access is None:
            if len(_ACCESS_POOL) >= _MAX_ACCESS_POOL:
                _ACCESS_POOL.pop(next(iter(_ACCESS_POOL)), None)
            _ACCESS_POOL[access_tup] = access_tup
            access = access_tup
    else:
        access = ()
    raw_transform = d.get("x-unihome-transform")
    urn = Urn.parse(str(d.get("type") or ""))
    _record_centiwatt_hint(dev_urn_raw, siid, piid, d.get("comment"))
    return SpecProperty(
        siid=siid,
        piid=piid,
        urn=urn,
        description=_norm_desc(d.get("description"), urn.name),
        format=fmt,
        access=access,
        unit=unit,
        value_range=rng,
        value_list=vl,
        service_name=sname,
        transform=dict(raw_transform) if isinstance(raw_transform, dict) else None,
        icon=icon,
    )


def parse_spec(doc: dict[str, Any]) -> DeviceSpec:
    """Parse one miot-spec instance document."""
    if not isinstance(doc, dict) or not isinstance(doc.get("services"), list):
        raise SpecError("spec document has no services list")
    dev_urn = Urn.parse(_resolve_doc_urn(doc))
    spec = DeviceSpec(
        urn=dev_urn,
        description=_norm_desc(doc.get("description"), dev_urn.name),
    )
    for sd in doc["services"]:
        sd = _obj(sd, "service")
        siid = _int(sd.get("iid"), "siid")
        svc_urn = Urn.parse(str(sd.get("type") or ""))
        svc = SpecService(
            siid=siid,
            urn=svc_urn,
            description=_norm_desc(sd.get("description"), svc_urn.name),
        )
        sname = svc.name
        for pd in _seq(sd.get("properties"), "properties"):
            p = _parse_property(siid, sname, pd, dev_urn_raw=dev_urn.raw)
            svc.properties[p.piid] = p
        for ad in _seq(sd.get("actions"), "actions"):
            ad = _obj(ad, "action")
            aiid = _int(ad.get("iid"), "aiid")
            raw_in = _seq(ad.get("in"), "action in")
            raw_out = _seq(ad.get("out"), "action out")
            act_urn = Urn.parse(str(ad.get("type") or ""))
            svc.actions[aiid] = SpecAction(
                siid=siid,
                aiid=aiid,
                urn=act_urn,
                description=_norm_desc(ad.get("description"), act_urn.name),
                in_=tuple(_int(x, "action in") for x in raw_in) if raw_in else (),
                out=tuple(_int(x, "action out") for x in raw_out) if raw_out else (),
                service_name=sname,
            )
        for ed in _seq(sd.get("events"), "events"):
            ed = _obj(ed, "event")
            eiid = _int(ed.get("iid"), "eiid")
            raw_args = _seq(ed.get("arguments"), "event arguments")
            evt_urn = Urn.parse(str(ed.get("type") or ""))
            svc.events[eiid] = SpecEvent(
                siid=siid,
                eiid=eiid,
                urn=evt_urn,
                description=_norm_desc(ed.get("description"), evt_urn.name),
                arguments=tuple(
                    _int(x["piid"], "event argument") if isinstance(x, dict) and "piid" in x else _int(x, "event argument")
                    for x in raw_args
                ) if raw_args else (),
                service_name=sname,
            )
        spec.services[siid] = svc
    return spec


# ------------------------------------------------------------------ loader


class SpecFetcher(Protocol):
    """Injected network side. Implementations live in transports / daemon."""

    async def fetch_instance(self, urn: str) -> dict[str, Any]:
        """Return the instance JSON document for ``urn``."""

    async def fetch_index(self) -> list[dict[str, Any]]:
        """Return released instances: ``[{"model", "version", "type", "status"?}]``."""

    # Optional hook: fetch_translations(urn) -> {lang: {"service:002:property:001": text, ...}}.


TRANSLATION_RETRY_S = 3600.0     # a failed translation fetch is retried after this long


_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


@lru_cache(maxsize=2048)
def _safe_name(urn: str) -> str:
    return _SAFE_NAME_RE.sub("_", urn).strip("_") or "_"


class SpecLoader:
    """Async spec loader with an in-memory and on-disk cache.

    * ``get(urn)`` / ``get_by_model(model)`` share in-flight loads.
    * Cache files: ``<cache_dir>/instances/<urn>.json`` and ``<cache_dir>/index.json``.
      Instances are immutable per urn version so they never expire; the index
      expires after ``index_ttl`` seconds (a stale index is still used when the
      fetcher fails).
    """

    __slots__ = (
        "__dict__",
        "_dir",
        "_fetcher",
        "_generation",
        "_has_disk_index",
        "_index_disk_checked",
        "_index_loaded_at",
        "_index_lock",
        "_index_ttl",
        "_inflight",
        "_loop",
        "_model_urn",
        "_specs",
        "_stale_index_doc",
        "_trans",
        "_trans_failed",
        "_trans_inflight",
        "_trans_picked",
        "patches",
    )

    def __init__(
        self,
        fetcher: SpecFetcher | None,
        cache_dir: str | os.PathLike[str] | None = None,
        *,
        index_ttl: float = 7 * 86400,
        patches: Any = None,
    ) -> None:
        #: :class:`unihome.core.customizes.spec_patch.SpecPatches` applied to every instance
        #: document before it is parsed (cached documents stay unpatched on disk)
        self.patches = patches
        self._fetcher = fetcher
        if cache_dir:
            from pathlib import Path

            self._dir: Path | None = Path(cache_dir)
        else:
            self._dir = None
        self._index_ttl = index_ttl
        self._specs: dict[str, DeviceSpec] = {}
        self._inflight: dict[str, asyncio.Future[DeviceSpec]] = {}
        self._model_urn: dict[str, str] = {}
        self._index_loaded_at: float | None = None
        self._index_disk_checked: bool = False
        self._has_disk_index: bool = False
        self._stale_index_doc: dict[str, Any] | None = None
        self._index_lock = asyncio.Lock()
        self._trans: dict[str, dict[str, dict[str, str]]] = {}     # urn -> raw {lang: {tag: text}}
        self._trans_picked: dict[tuple[str, tuple[str, ...]], tuple[int, dict[str, str]]] = {}
        self._trans_failed: dict[str, float] = {}
        self._trans_inflight: dict[str, asyncio.Future[dict[str, dict[str, str]]]] = {}
        self._generation = 0
        self._loop: asyncio.AbstractEventLoop | None = None

    # -- public

    def add(self, doc_or_spec: dict[str, Any] | DeviceSpec, model: str | None = None) -> DeviceSpec:
        """Register a spec directly (tests, bundled specs)."""
        spec = (
            normalize_spec_descriptions(doc_or_spec)
            if isinstance(doc_or_spec, DeviceSpec)
            else self._parse(doc_or_spec, model=model)
        )
        self._specs[spec.type] = spec
        if model:
            self._model_urn[model] = spec.type
        return spec

    def prime(self, urn: str, doc: dict[str, Any], model: str | None = None) -> DeviceSpec:
        """Register a synthesized spec document for ``urn`` (idempotent if already cached)."""
        spec = self._specs.get(urn)
        if spec is None:
            if not doc.get("type"):
                doc = {**doc, "type": urn}
            spec = self._parse(doc, urn=urn, model=model)
            self._specs[urn] = spec
        if model:
            self._model_urn.setdefault(model, urn)
        return spec

    def _parse(
        self,
        doc: dict[str, Any],
        *,
        urn: str | None = None,
        model: str | None = None,
    ) -> DeviceSpec:
        if isinstance(doc, dict) and not str(doc.get("type") or "").strip():
            m = _extract_model(doc, model)
            known_urn = self._model_urn.get(m) if m else None
            resolved = _resolve_doc_urn(doc, urn=urn or known_urn, model=m or None)
            if resolved:
                doc = {**doc, "type": resolved}
        if self.patches is not None:
            try:
                doc = self.patches.apply(doc)
            except Exception as e:      # a bad patch never costs the device its spec
                _LOG.warning("spec patch for %s failed: %s", doc.get("type"), type(e).__name__)
        return parse_spec(doc)

    def set_patches(self, patches: Any) -> None:
        """New patch data (start, "refresh spec"); parsed instances are dropped so the next
        ``get`` re-parses them from the disk cache with the new patches."""
        self.patches = patches
        self._generation += 1
        self._specs.clear()
        self._inflight.clear()

    def cached(self, urn: str) -> DeviceSpec | None:
        return self._specs.get(urn)

    async def get(self, urn: str) -> DeviceSpec:
        spec = self._specs.get(urn)
        if spec is not None:
            if self._loop is None:
                self._loop = asyncio.get_running_loop()
            return spec
        if self._loop is None:
            self._loop = asyncio.get_running_loop()
        task = self._inflight.get(urn)
        if task is None:
            gen = self._generation

            async def _fetch_and_cache() -> DeviceSpec:
                loaded = await self._load(urn)
                if self._generation == gen:
                    self._specs[urn] = loaded
                return loaded

            task = asyncio.ensure_future(_fetch_and_cache())
            self._inflight[urn] = task

            def _cleanup(t: asyncio.Future[DeviceSpec], u: str = urn) -> None:
                if self._inflight.get(u) is t:
                    del self._inflight[u]
                if not t.cancelled():
                    t.exception()

            task.add_done_callback(_cleanup)
        return await asyncio.shield(task)

    async def urn_for_model(self, model: str) -> str:
        if self._loop is None:
            self._loop = asyncio.get_running_loop()
        urn = self._model_urn.get(model)
        if urn:
            return urn

        from unihome.core.customizes.catalog import bundled_model_urn, load_market_index

        if self._index_loaded_at is None and not self._index_disk_checked and self._dir is not None:
            async with self._index_lock:
                if self._index_loaded_at is None and not self._index_disk_checked:
                    self._index_disk_checked = True
                    cached = _index_doc(await asyncio.to_thread(_read_json, self._dir / "index.json"))
                    if cached is not None:
                        self._has_disk_index = True
                        if time.time() - cached["fetched_at"] < self._index_ttl:
                            self._stale_index_doc = None
                            self._apply_index(cached["models"] if "models" in cached else cached["instances"])
                            self._index_loaded_at = cached["fetched_at"]
                        else:
                            # Hold the parsed stale doc once so _ensure_index reuses it instead of re-reading index.json.
                            self._stale_index_doc = cached
            urn = self._model_urn.get(model)
            if urn:
                return urn
        urn = (
            bundled_model_urn(model)
            if load_market_index.cache_info().currsize
            else await asyncio.to_thread(bundled_model_urn, model)
        )
        if urn:
            self._model_urn[model] = urn
            return urn
        await self._ensure_index()
        urn = self._model_urn.get(model)
        if not urn:
            raise SpecError(f"no spec instance for model {model!r}")
        return urn

    async def get_by_model(self, model: str) -> DeviceSpec:
        urn = self._model_urn.get(model)
        if urn is not None:
            spec = self._specs.get(urn)
            if spec is not None:
                return spec
        return await self.get(await self.urn_for_model(model))

    async def resolve(self, urn: str | None, model: str | None) -> DeviceSpec:
        if urn:
            spec = self._specs.get(urn)
            if spec is not None:
                return spec
            return await self.get(urn)
        if model:
            return await self.get_by_model(model)
        raise SpecError("need urn or model")

    # -- translations
    # Per-instance translations from miot-spec multiLanguage, cached on disk next to the instance.

    def _drop_trans_picked(self, urn: str) -> None:
        if not self._trans_picked:
            return
        for k in [k for k in self._trans_picked if k[0] == urn]:
            del self._trans_picked[k]

    async def translations(self, urn: str, lang: str | None) -> dict[str, str]:
        """Translated names for one instance in ``lang``, keyed ``s:<siid>``, ``p:<siid>:<piid>``,
        ``a:<siid>:<aiid>``, ``e:<siid>:<eiid>``, ``v:<siid>:<piid>:<index>``. Empty for English,
        an unknown language, or when nothing could be fetched (callers keep the spec text)."""
        if not urn or not lang or lang.lower().startswith("en"):
            return {}
        from unihome.core.spec_i18n import pick_language, site_keys

        raw = await self.raw_translations(urn)
        if not raw:
            return {}
        ckey = (urn, site_keys(str(lang)))
        raw_id = id(raw)
        hit = self._trans_picked.get(ckey)
        if hit is not None and hit[0] == raw_id:
            self._trans_picked[ckey] = self._trans_picked.pop(ckey)
            return dict(hit[1])
        picked = pick_language(raw, lang)
        if ckey in self._trans_picked:
            self._trans_picked.pop(ckey)
        elif len(self._trans_picked) >= 128:
            self._trans_picked.pop(next(iter(self._trans_picked)), None)
        self._trans_picked[ckey] = (raw_id, picked)
        return dict(picked)

    async def raw_translations(self, urn: str) -> dict[str, dict[str, str]]:
        if self._loop is None:
            self._loop = asyncio.get_running_loop()
        if urn in self._trans:
            doc = self._trans.pop(urn)
            self._trans[urn] = doc
            return doc
        task = self._trans_inflight.get(urn)
        if task is None:          # one load per urn even when many devices ask at once
            task = asyncio.ensure_future(self._load_translations(urn))
            self._trans_inflight[urn] = task

            def _cleanup(t: asyncio.Future[dict[str, dict[str, str]]], u: str = urn) -> None:
                if self._trans_inflight.get(u) is t:
                    del self._trans_inflight[u]
                if not t.cancelled():
                    t.exception()

            task.add_done_callback(_cleanup)
        return await asyncio.shield(task)

    def _prune_trans_failed(self, now: float) -> None:
        if not self._trans_failed:
            return
        cutoff = now - TRANSLATION_RETRY_S
        for u_old in [u for u, ts in self._trans_failed.items() if ts <= cutoff]:
            del self._trans_failed[u_old]

    async def _load_translations(self, urn: str) -> dict[str, dict[str, str]]:
        path = self._lang_path(urn)
        if path is not None:
            doc = await asyncio.to_thread(_read_json, path)
            if isinstance(doc, dict):
                doc = _clean_translations(doc)
                self._trans[urn] = doc
                if len(self._trans) > 4 and self._dir is not None:
                    self._trans.pop(next(iter(self._trans)), None)
                return doc
        fetch = getattr(self._fetcher, "fetch_translations", None)
        now = time.time()
        if not callable(fetch) or now - self._trans_failed.get(urn, -1e9) < TRANSLATION_RETRY_S:
            return {}
        try:
            data = await fetch(urn)
        except Exception as e:
            now = time.time()
            self._trans_failed[urn] = now
            if len(self._trans_failed) > 1024:
                self._prune_trans_failed(now)
                if len(self._trans_failed) > 1024:
                    drop_n = len(self._trans_failed) // 2
                    for u_old, _ in sorted(self._trans_failed.items(), key=lambda kv: kv[1])[:drop_n]:
                        del self._trans_failed[u_old]
            _LOG.info("spec translations for %s not fetched: %s", urn, type(e).__name__)
            return {}
        data = _clean_translations(data)
        self._trans[urn] = data
        if len(self._trans) > 4 and self._dir is not None:
            # Keep RAM footprint tiny: disk cache already stores every fetched lang file.
            self._trans.pop(next(iter(self._trans)), None)
        if path is not None:
            await asyncio.to_thread(_write_json, path, data)
        return data

    def _reset_transient_caches(self, has_index: bool) -> int:
        self._prune_trans_failed(time.time())
        self._trans_picked.clear()
        if self._dir is None:
            return 0
        if has_index:
            self._has_disk_index = True
        dropped = len(self._trans)
        self._trans.clear()
        self._index_disk_checked = not has_index
        self._stale_index_doc = None
        if self._model_urn and has_index:
            dropped += len(self._model_urn)
            self._model_urn.clear()
            self._index_loaded_at = None
        return dropped

    def trim_caches(self) -> int:
        """Release transient disk-backed caches (translations & full model index) to reduce RAM."""
        from unihome.core.customizes.catalog import clear_market_index_cache

        clear_market_index_cache()
        _parse_urn_cached.cache_clear()
        _norm_str.cache_clear()
        _safe_name.cache_clear()
        on_loop = False
        try:
            asyncio.get_running_loop()
            on_loop = True
        except RuntimeError:
            on_loop = False
        if on_loop:
            has_index = self._dir is not None and self._has_disk_index
        else:
            has_index = bool(
                self._dir is not None and (self._has_disk_index or (self._dir / "index.json").is_file())
            )
        if not on_loop and self._loop is not None and self._loop.is_running():
            # Never mutate event-loop dicts from a worker thread; schedule reset on the loop.
            self._loop.call_soon_threadsafe(self._reset_transient_caches, has_index)
            return 0
        return self._reset_transient_caches(has_index)

    async def forget(self, urn: str) -> None:
        """Drop the cached instance and translations of ``urn`` (memory and disk) so the next
        ``get`` / ``translations`` fetches them again."""
        self._generation += 1
        self._specs.pop(urn, None)
        self._inflight.pop(urn, None)
        self._trans.pop(urn, None)
        self._drop_trans_picked(urn)
        self._trans_failed.pop(urn, None)
        self._trans_inflight.pop(urn, None)
        for path in (self._instance_path(urn), self._lang_path(urn)):
            if path is not None:
                await asyncio.to_thread(_unlink, path)

    async def refresh(self, urn: str) -> DeviceSpec:
        """Re-fetch one instance. The old copy stays when the fetch fails."""
        if self._fetcher is None:
            raise SpecError("no spec fetcher")
        try:
            doc = await self._fetcher.fetch_instance(urn)
        except SpecError:
            raise
        except Exception as e:
            raise SpecError(f"fetch {urn!r} failed: {e}") from e
        spec = self._parse(doc, urn=urn)
        path = self._instance_path(urn)
        if path is not None:
            await asyncio.to_thread(_write_json, path, doc)
        self._specs[urn] = spec
        self._trans.pop(urn, None)
        self._drop_trans_picked(urn)
        self._trans_failed.pop(urn, None)
        lp = self._lang_path(urn)
        if lp is not None:
            await asyncio.to_thread(_unlink, lp)
        return spec

    def _lang_path(self, urn: str) -> Path | None:
        return self._dir / "lang" / f"{_safe_name(urn)}.json" if self._dir else None

    # -- internals

    async def _load(self, urn: str) -> DeviceSpec:
        path = self._instance_path(urn)
        if path is not None:
            doc = await asyncio.to_thread(_read_json, path)
            if doc is not None:
                try:
                    return self._parse(doc, urn=urn)
                except SpecError:
                    _LOG.warning("ignoring corrupt spec cache for %s", urn)
        if self._fetcher is None:
            raise SpecError(f"spec {urn!r} not cached and no fetcher")
        try:
            doc = await self._fetcher.fetch_instance(urn)
        except SpecError:
            raise
        except Exception as e:
            raise SpecError(f"fetch {urn!r} failed: {e}") from e
        spec = self._parse(doc, urn=urn)
        if path is not None:
            await asyncio.to_thread(_write_json, path, doc)
        return spec

    def _instance_path(self, urn: str) -> Path | None:
        return self._dir / "instances" / f"{_safe_name(urn)}.json" if self._dir else None

    async def _ensure_index(self) -> None:
        async with self._index_lock:
            now = time.time()
            if self._index_loaded_at is not None and now - self._index_loaded_at < self._index_ttl:
                return
            index_path = self._dir / "index.json" if self._dir else None
            cached: dict[str, Any] | None = self._stale_index_doc
            self._stale_index_doc = None
            if cached is None and index_path is not None and not self._index_disk_checked:
                self._index_disk_checked = True
                cached = _index_doc(await asyncio.to_thread(_read_json, index_path))
                if cached is not None:
                    self._has_disk_index = True
            elif index_path is not None:
                self._index_disk_checked = True
            if cached and now - cached["fetched_at"] < self._index_ttl:
                self._apply_index(cached["models"] if "models" in cached else cached["instances"])
                self._index_loaded_at = cached["fetched_at"]
                return
            if self._fetcher is not None:
                try:
                    items = await self._fetcher.fetch_index()
                    if not isinstance(items, list):
                        raise SpecError("spec index is not a list")
                except Exception as e:  # fall back to stale cache
                    _LOG.warning("spec index fetch failed: %s", type(e).__name__)
                else:
                    best_models = self._apply_index(items)
                    self._index_loaded_at = now
                    if index_path is not None:
                        await asyncio.to_thread(
                            _write_json, index_path, {"fetched_at": now, "models": best_models}
                        )
                        self._has_disk_index = True
                    return
            if cached:
                self._apply_index(cached["models"] if "models" in cached else cached["instances"])
                self._index_loaded_at = now  # stale; retry after ttl
            elif self._fetcher is not None:
                self._index_loaded_at = now - self._index_ttl + 300.0  # negative cache failed index fetch 5m

    def _apply_index(self, items: list[dict[str, Any]] | dict[str, str]) -> dict[str, str]:
        if isinstance(items, dict):
            models: dict[str, str] = {}
            for model, urn in items.items():
                if model and urn and isinstance(model, str) and isinstance(urn, str):
                    models[model] = urn
                    self._model_urn.setdefault(model, urn)
            return models
        best: dict[str, tuple[int, str]] = {}
        for it in items:
            if not isinstance(it, dict):
                continue
            model, urn = it.get("model"), it.get("type")
            if not model or not urn or not isinstance(model, str) or not isinstance(urn, str):
                continue
            status = it.get("status", "released")
            if status not in ("released", None):
                continue
            raw_ver = it.get("version")
            if not raw_ver:
                parts = urn.split(":")
                raw_ver = parts[6] if len(parts) > 6 and parts[0] == "urn" and parts[6].isdigit() else 0
            try:
                ver = int(raw_ver)
            except (TypeError, ValueError, OverflowError):
                ver = 0
            if model not in best or ver > best[model][0]:
                best[model] = (ver, urn)
        best_models: dict[str, str] = {}
        for model, (_, urn) in best.items():
            best_models[model] = urn
            self._model_urn.setdefault(model, urn)
        return best_models


def _clean_translations(data: Any) -> dict[str, dict[str, str]]:
    """``{lang: {tag: text}}`` with every other shape dropped."""
    if not isinstance(data, dict):
        return {}
    return {str(k): {str(t): v for t, v in body.items() if isinstance(v, str)}
            for k, body in data.items() if isinstance(body, dict)}


def _index_doc(doc: Any) -> dict[str, Any] | None:
    """A cached ``index.json`` as ``{"fetched_at": float, "models"|"instances": ...}``, or None when it
    does not have that shape."""
    if not isinstance(doc, dict):
        return None
    at = doc.get("fetched_at", 0)
    if isinstance(at, bool) or not isinstance(at, (int, float)) or not math.isfinite(at):
        return None
    if "models" in doc:
        models = doc.get("models")
        if models is None:
            return {"fetched_at": float(at), "models": {}}
        if isinstance(models, dict):
            return {"fetched_at": float(at), "models": models}
        return None
    instances = doc.get("instances")
    if instances is None:
        return {"fetched_at": float(at), "instances": []}
    if isinstance(instances, list):
        return {"fetched_at": float(at), "instances": instances}
    return None


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_bytes())
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        _LOG.warning("unreadable cache file %s", path.name)
        return None


def _unlink(path: Path) -> None:
    with contextlib.suppress(FileNotFoundError):
        path.unlink()


def _write_json(path: Path, doc: Any) -> None:
    atomic_write_json(
        path,
        doc,
        mode=0o644,
        indent=None,
        ensure_ascii=False,
        trailing_newline=False,
        fsync=False,
        separators=(",", ":"),
    )


class HttpSpecFetcher:
    """aiohttp fetcher for the public miot-spec site. Not used by tests."""

    __slots__ = ("_base", "_session", "_timeout")
    BASE = "https://miot-spec.org/miot-spec-v2"

    def __init__(self, session: Any, base: str | None = None, timeout: float = 15.0) -> None:
        self._session = session  # aiohttp.ClientSession, owned by the caller
        self._base = (base or self.BASE).rstrip("/")
        self._timeout = timeout

    async def _get(self, path: str, params: dict[str, str]) -> Any:
        import aiohttp

        async with self._session.get(
            f"{self._base}/{path}",
            params=params,
            timeout=aiohttp.ClientTimeout(total=self._timeout),
        ) as resp:
            resp.raise_for_status()
            return await resp.json(content_type=None)

    async def fetch_instance(self, urn: str) -> dict[str, Any]:
        doc = await self._get("instance", {"type": urn})
        if not isinstance(doc, dict):
            raise SpecError("spec instance reply is not an object")
        return doc

    async def fetch_index(self) -> list[dict[str, Any]]:
        doc = await self._get("instances", {"status": "released"})
        items = doc.get("instances") if isinstance(doc, dict) else None
        if items is not None and not isinstance(items, list):
            raise SpecError("spec index reply has no instance list")
        return items or []

    TRANSLATIONS_URL = "https://miot-spec.org/instance/v2/multiLanguage"

    async def fetch_translations(self, urn: str) -> dict[str, dict[str, str]]:
        import aiohttp

        async with self._session.get(
            self.TRANSLATIONS_URL, params={"urn": urn},
            timeout=aiohttp.ClientTimeout(total=self._timeout),
        ) as resp:
            resp.raise_for_status()
            doc = await resp.json(content_type=None)
        data = doc.get("data") if isinstance(doc, dict) else None
        if not isinstance(data, dict):
            raise SpecError("translation reply has no data")
        return data


SPEC_SITE_BASE = "https://home.miot-spec.com"
_PLACEHOLDER_SPEC_PREFIXES = ("miot.ble", "miot.mesh", "xiaomi.pdid.", "xiaomi.ble.", "xiaomi.mesh.")


def spec_page_url(model: str | None = None, urn: str | None = None) -> str | None:
    """Public https://home.miot-spec.com/ reference URL for a MIoT model or URN."""
    m = (model or "").strip()
    low = m.lower()
    if m and "." in m and low != "xiaomi.unknown" and not low.startswith(_PLACEHOLDER_SPEC_PREFIXES):
        return f"{SPEC_SITE_BASE}/spec/{_url_quote(m, safe='._-')}"
    u = (urn or "").strip()
    if u.startswith("urn:"):
        return f"{SPEC_SITE_BASE}/spec?type={_url_quote(u, safe=':._-')}"
    return None
