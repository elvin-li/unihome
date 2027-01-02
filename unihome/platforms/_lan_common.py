"""Shared clean-room helpers for UniHome local LAN platform plugins."""
from __future__ import annotations



import asyncio
import contextlib
import functools
import hmac
import ipaddress
import math
import random
import socket
import ssl
import struct
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, TypeVar

from unihome.core._lazy import (
    expand_exports as expand_exports,
    resolve_lazy_export as resolve_lazy_export,
)
from unihome.core.bus import AVAILABILITY, DEVICES, PROP, AvailEvent, DevicesEvent, EventBus
from unihome.core.types import ActionCall, DeviceInfo, Event, PropKey, PropValue, TransportKind
from unihome.core.values import safe_bool
from unihome.net.engine import cancel_task, cancel_tasks, finish_cleanup, record_connected, spawn_bg_task
from unihome.transports.base import NotSupported, Transport, TransportError
RW: list[str] = ["read", "write", "notify"]
RO: list[str] = ["read", "notify"]
CODE_TIMEOUT = -2
CODE_NO_DATA = -4001
MDNS_ADDR = "224.0.0.251"
MDNS_PORT = 5353
HVAC_MODES: tuple[tuple[int, str], ...] = (
    (0, "Auto"),
    (1, "Cool"),
    (2, "Dry"),
    (3, "Fan"),
    (4, "Heat"),
)
_INSECURE_SSL_CTX: ssl.SSLContext | None = None
_T = TypeVar("_T")


def is_ascii_digits(text: str) -> bool:
    """Return True when *text* is non-empty ASCII decimal digits (rejecting non-ASCII Unicode digits)."""
    return text.isascii() and text.isdigit()


def cached_insecure_ssl_context() -> ssl.SSLContext:
    """Return a module-cached client SSLContext with cert and hostname checks disabled."""
    global _INSECURE_SSL_CTX
    if _INSECURE_SSL_CTX is None:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        _INSECURE_SSL_CTX = ctx
    return _INSECURE_SSL_CTX
def register_platform_spec(
    loader: Any,
    urn: str,
    spec_doc: Mapping[str, Any] | Callable[[], Mapping[str, Any]],
    model: str,
) -> None:
    """Register *spec_doc* with *loader* once (no I/O) and prime empty translations."""
    if loader is None:
        return
    trans = getattr(loader, "_trans", None)
    if isinstance(trans, dict):
        trans.setdefault(urn, {})
    cached = getattr(loader, "cached", None)
    if callable(cached) and cached(urn) is not None:
        return
    doc = spec_doc() if callable(spec_doc) else spec_doc
    add = getattr(loader, "add", None)
    if callable(add):
        add(dict(doc), model=model)
def make_lan_http_session(*, timeout: float = 5.0) -> Any:
    """Create an ``aiohttp.ClientSession`` with ``ThreadedResolver`` so ``.local`` mDNS works under ``aiodns``."""
    import aiohttp

    return aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(
            resolver=aiohttp.ThreadedResolver(),
            limit=16,
            keepalive_timeout=75.0,
        ),
        connector_owner=True,
        timeout=aiohttp.ClientTimeout(total=max(0.5, float(timeout))),
    )
class LanHttpSessionMixin:
    """Shared lazy ``aiohttp.ClientSession`` lifecycle for single-host LAN HTTP clients."""

    __slots__ = ()
    _session: Any
    _owns_session: bool
    cfg: Any

    def _get_session(self) -> Any:
        if self._session is None or self._session.closed:
            self._session = make_lan_http_session(timeout=self.cfg.timeout)
            self._owns_session = True
        return self._session

    async def close(self) -> None:
        if not self._owns_session:
            return
        sess, self._session = self._session, None
        if sess is not None and not sess.closed:
            await sess.close()
def coerce_bool(value: Any, *, strict: bool = False) -> bool:
    """Coerce wire/UI value to ``bool`` (optionally raising ``ValueError``)."""
    if isinstance(value, bool):
        return value
    parsed = safe_bool(value)
    if parsed is not None:
        return parsed
    if strict:
        raise ValueError(f"invalid boolean value: {value!r}")
    return False if isinstance(value, str) else bool(value)
def opt_int(
    raw: Any,
    default: int | None = None,
    *,
    allow_bool: bool = True,
    round_float: bool = True,
) -> int | None:
    """Parse optional int from JSON wire value."""
    if isinstance(raw, bool):
        return int(raw) if allow_bool else default
    if raw is None or raw == "":
        return default
    try:
        if round_float:
            fval = float(raw)
            if not math.isfinite(fval):
                return default
            return round(fval)
        return int(raw)
    except (TypeError, ValueError, OverflowError):
        return default
def cached_spec_doc(
    ns: dict[str, Any], key: str, builder: Callable[[], dict[str, Any]], *, alias: str = ""
) -> dict[str, Any]:
    """Lazily build and cache a spec dict in module globals *ns*."""
    doc = ns.get(key)
    if doc is None:
        doc = builder()
        ns[key] = doc
        if alias:
            ns[alias] = doc
    return doc
def cached_light_spec_doc(
    ns: dict[str, Any],
    key: str,
    *,
    urn: str,
    vendor_tag: str,
    description: str,
    ct_range: tuple[int, int, int] | None,
    has_brightness: bool = True,
    has_rgb: bool = True,
    alias: str = "",
) -> dict[str, Any]:
    """Lazily build and cache a ``light_spec_doc`` in module globals *ns*."""
    return cached_spec_doc(
        ns,
        key,
        lambda: light_spec_doc(
            urn=urn,
            vendor_tag=vendor_tag,
            description=description,
            has_brightness=has_brightness,
            ct_range=ct_range,
            has_rgb=has_rgb,
        ),
        alias=alias,
    )


PASSTHROUGH_DEVICE_KEYS = (
    "mac",
    "device_id",
    "model",
    "name",
    "timeout",
    "poll_interval",
    "confirm_window",
)


def make_cached_light_spec_doc_getter(
    ns: dict[str, Any],
    key: str,
    *,
    urn: str,
    vendor_tag: str,
    description: str,
    ct_range: tuple[int, int, int] | None,
    has_brightness: bool = True,
    has_rgb: bool = True,
    alias: str = "",
) -> Callable[[], dict[str, Any]]:
    """Return a zero-arg getter that lazily builds and caches a ``light_spec_doc``."""

    def _getter() -> dict[str, Any]:
        return cached_light_spec_doc(
            ns,
            key,
            urn=urn,
            vendor_tag=vendor_tag,
            description=description,
            ct_range=ct_range,
            has_brightness=has_brightness,
            has_rgb=has_rgb,
            alias=alias,
        )

    return _getter


def make_lazy_spec_getattr(
    mod_name: str, ns: dict[str, Any], builders: Mapping[str, Callable[[], dict[str, Any]]]
) -> Callable[[str], Any]:
    """Build module ``__getattr__`` for lazily-generated ``SPEC_DOC*`` dicts."""
    def _getattr(name: str) -> Any:
        fn = builders.get(name)
        if fn is not None:
            return cached_spec_doc(ns, name, fn)
        raise AttributeError(f"module {mod_name!r} has no attribute {name!r}")

    return _getattr
def format_http_base_url(host: str, port: int, *, tls: bool = False) -> str:
    """Format an IPv4/IPv6/hostname HTTP(S) base URL."""
    clean = host.strip().strip("[]")
    if ":" in clean:
        clean = f"[{clean}]"
    scheme = "https" if tls else "http"
    return f"{scheme}://{clean}:{int(port)}"
def props_map_to_values(
    did: str,
    mapping: Mapping[tuple[int, int], Any],
    *,
    source: TransportKind | None = None,
) -> list[PropValue]:
    """Convert a ``{(siid, piid): value}`` mapping to a ``list[PropValue]``."""
    return [
        PropValue(PropKey(did, siid, piid), val, source=source)
        for (siid, piid), val in mapping.items()
    ]
def coerce_port(val: Any, default: int) -> int:
    """Coerce *val* into ``1..65535`` (ignoring booleans), else return *default*."""
    if isinstance(val, bool) or val in (None, ""):
        return default
    try:
        p = int(val)
    except (TypeError, ValueError, OverflowError):
        return default
    return p if 1 <= p <= 65535 else default
def coerce_strict_port(raw_port: Any, default_port: int, name: str) -> int:
    """Validate optional explicit port in ``1..65535`` (raising ``ValueError``), else ``default_port``."""
    if raw_port in (None, ""):
        return default_port
    if isinstance(raw_port, bool):
        raise ValueError(f"{name} port cannot be bool: {raw_port!r}")
    if isinstance(raw_port, float):
        if not math.isfinite(raw_port) or not raw_port.is_integer():
            raise ValueError(f"{name} port must be an integer: {raw_port!r}")
        p_check = int(raw_port)
    else:
        p_check = int(raw_port)
    if not 1 <= p_check <= 65535:
        raise ValueError(f"{name} port out of range: {p_check}")
    return p_check


def clamp_finite_int(raw: Any, lo: int, hi: int, name: str = "value") -> int:
    """Round finite numeric *raw* to ``int`` clamped to ``[lo, hi]`` (rejecting ``bool``/NaN/Inf)."""
    if isinstance(raw, bool):
        raise ValueError(f"{name} cannot be bool: {raw!r}")
    try:
        fv = float(raw)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"invalid {name}: {raw!r}") from exc
    if not math.isfinite(fv):
        raise ValueError(f"non-finite {name}: {raw!r}")
    return max(lo, min(hi, round(fv)))


def coerce_finite_float(
    raw: Any,
    default: float,
    *,
    min_value: float | None = None,
    max_value: float | None = None,
    name: str = "option",
) -> float:
    """Validate optional finite float (rejecting ``bool``, ``NaN``, ``Inf``), clamping to ``[min_value, max_value]``."""
    if raw in (None, ""):
        val = default
    elif isinstance(raw, bool):
        raise ValueError(f"{name} cannot be bool: {raw!r}")
    else:
        val = float(raw)
        if not math.isfinite(val):
            raise ValueError(f"{name} must be finite: {raw!r}")
    if min_value is not None and val < min_value:
        val = min_value
    if max_value is not None and val > max_value:
        val = max_value
    return val


def extract_lan_timing_opts(
    opts: Mapping[str, Any],
    name: str,
    *,
    timeout: float = 4.0,
    poll_interval: float = 4.0,
    confirm_window: float = 6.0,
) -> dict[str, float]:
    """Validate and extract ``timeout``, ``poll_interval``, and ``confirm_window`` kwargs for LAN configs."""
    return {
        "timeout": coerce_finite_float(opts.get("timeout"), timeout, min_value=0.1, name=f"{name} timeout"),
        "poll_interval": coerce_finite_float(
            opts.get("poll_interval"), poll_interval, min_value=0.5, name=f"{name} poll_interval"
        ),
        "confirm_window": coerce_finite_float(
            opts.get("confirm_window"), confirm_window, min_value=0.0, name=f"{name} confirm_window"
        ),
    }


def extract_lan_device_opts(
    opts: Mapping[str, Any],
    name: str,
    *,
    default_port: int,
    timeout: float = 4.0,
    poll_interval: float = 4.0,
    confirm_window: float = 6.0,
) -> dict[str, Any]:
    """Extract standard LAN device config kwargs (host, port, identity, and timing)."""
    return {
        "host": str(opts["host"]).strip(),
        "port": coerce_strict_port(opts.get("port"), default_port, name),
        "mac": str(opts.get("mac") or "").strip(),
        "device_id": str(opts.get("device_id") or "").strip(),
        "model": str(opts.get("model") or "").strip(),
        "name": str(opts.get("name") or "").strip(),
        **extract_lan_timing_opts(
            opts,
            name,
            timeout=timeout,
            poll_interval=poll_interval,
            confirm_window=confirm_window,
        ),
    }


def extract_discovery_hosts(ctx: Any) -> list[str]:
    """Extract stripped non-empty host strings from ``DiscoveryContext.hosts``."""
    return [hs for h in getattr(ctx, "hosts", ()) if (hs := str(h.get("host") or "").strip())]
class SimpleLanPlatformMixin:
    """Shared static accessors for LAN Platform subclasses."""

    version = "1"
    _specs: tuple[Any, ...] = ()
    _discovery: tuple[Any, ...] = ()
    _catalog: Any = None
    _converters: Mapping[str, Any] = {}
    _single_lan_spec: Mapping[str, Any] | None = None

    def __init__(self) -> None:
        spec = self._single_lan_spec
        if spec is None:
            return
        import sys

        mod_name = f"{type(self).__module__}.converter"
        conv_mod = sys.modules.get(mod_name) or __import__(mod_name, fromlist=("CONVERTER", "MODEL"))
        disc_cls = spec["discovery_cls"]
        self._setup_single_lan(
            conv_mod.CONVERTER,
            transport_desc=spec["transport_desc"],
            discovery=(disc_cls(),),
            model=conv_mod.MODEL,
            model_name=spec["model_name"],
            vendor=spec["vendor"],
            family=spec["family"],
            protocol=spec["protocol"],
        )

    def _make_lan(self, bus: EventBus, opts: Mapping[str, Any], providers: Any) -> Transport:
        raise NotImplementedError

    def _setup_lan(
        self,
        converters: Mapping[str, Any],
        *,
        transport_desc: str,
        discovery: tuple[Any, ...],
        models: Iterable[Any],
        requires: tuple[str, ...] = ("host",),
        push: bool = True,
    ) -> None:
        from unihome.platforms.base import DeviceCatalog, TransportSpec

        self._converters = dict(converters)
        self._specs = (
            TransportSpec(
                "lan",
                TransportKind.MIIO_LAN,
                self._make_lan,
                local=True,
                push=push,
                requires=requires,
                description=transport_desc,
            ),
        )
        self._discovery = discovery
        self._catalog = DeviceCatalog(tuple(models))

    def _setup_single_lan(
        self,
        converter: Any,
        *,
        transport_desc: str,
        discovery: tuple[Any, ...],
        model: str,
        model_name: str,
        vendor: str,
        family: str,
        protocol: str,
        requires: tuple[str, ...] = ("host",),
        push: bool = True,
        verified: bool = True,
    ) -> None:
        from unihome.platforms.base import DeviceModel

        self._setup_lan(
            {converter.name: converter},
            transport_desc=transport_desc,
            discovery=discovery,
            requires=requires,
            push=push,
            models=(
                DeviceModel(
                    model=model,
                    name=model_name,
                    vendor=vendor,
                    role="device",
                    family=family,
                    protocol=protocol,
                    transports=("lan",),
                    converter=converter.name,
                    verified=verified,
                ),
            ),
        )

    def transports(self) -> tuple[Any, ...]:
        return self._specs

    def discovery(self) -> tuple[Any, ...]:
        return self._discovery

    def catalog(self) -> Any:
        return self._catalog

    def converters(self) -> dict[str, Any]:
        return dict(self._converters)
def make_prefixed_did(prefix: str, ident: str) -> str:
    """Return ``<prefix><id>`` without duplicating *prefix*."""
    pfx = prefix if prefix.endswith(":") else f"{prefix}:"
    clean = str(ident or "").strip()
    return clean if clean.startswith(pfx) else f"{pfx}{clean}"
def make_mac_or_raw_did(
    prefix: str,
    identifier: str | bytes | bytearray,
    *,
    lower_mac: bool = False,
) -> str:
    """Build canonical ``<prefix><MAC>`` (if 12 hex chars) or ``<prefix><raw>`` identifier."""
    pfx = prefix if prefix.endswith(":") else f"{prefix}:"
    if isinstance(identifier, (bytes, bytearray)):
        compact = norm_mac_compact(identifier)
        return f"{pfx}{compact.lower() if lower_mac else compact}"
    raw = str(identifier or "").strip()
    if raw.startswith(pfx):
        raw = raw[len(pfx) :].strip()
    if "." in raw or (":" in raw and len(norm_mac_compact(raw)) != 12):
        return f"{pfx}{raw}"
    compact = norm_mac_compact(raw)
    if len(compact) == 12 and all(ch in "0123456789ABCDEF" for ch in compact):
        return f"{pfx}{compact.lower() if lower_mac else compact}"
    return f"{pfx}{raw}"
class BaseLanConverter:
    """Shared ``decode`` helper for converters implementing ``decode_map``."""

    __slots__ = ()

    name = ""
    _did_prefix = ""
    _fallback_did_keys: tuple[str, ...] = ("mac",)
    _decode_payload: Callable[[Mapping[str, Any]], dict[tuple[int, int], Any]] | None = None

    def decode_map(
        self,
        payload: Any,
        *,
        device: DeviceInfo | None = None,
    ) -> dict[tuple[int, int], Any]:
        del device
        if self._decode_payload is None or not isinstance(payload, Mapping):
            return {}
        return self._decode_payload(payload)

    def _fallback_did(self, payload: Any) -> str:
        raw = (
            next((payload.get(k) for k in self._fallback_did_keys if payload.get(k)), "unknown")
            if isinstance(payload, Mapping)
            else "unknown"
        )
        return make_prefixed_did(self._did_prefix, str(raw or "unknown"))

    def decode(
        self,
        payload: Any,
        *,
        device: DeviceInfo | None = None,
    ) -> tuple[list[PropValue], list[Event]]:
        props = self.decode_map(payload, device=device)
        if not props:
            return [], []
        did = device.did if device is not None else self._fallback_did(payload)
        return props_map_to_values(did, props, source=TransportKind.MIIO_LAN), []
def normalize_lan_device_entry(
    raw: Mapping[str, Any],
    *,
    default_port: int,
    passthrough_keys: Iterable[str] = (),
    strip_str_keys: Iterable[str] = (),
    host_keys: Iterable[str] = ("host", "ip"),
    require_key: str | None = None,
) -> dict[str, Any] | None:
    """Shared config-entry device normalizer for ``entry_platform_options``."""
    if raw.get("enabled") is False:
        return None
    host = ""
    for hk in host_keys:
        v = str(raw.get(hk) or "").strip()
        if v:
            host = v
            break
    if not host:
        return None
    if require_key is not None and not str(raw.get(require_key) or "").strip():
        return None
    entry: dict[str, Any] = {
        "host": host,
        "port": coerce_port(raw.get("port"), default_port),
    }
    for k in passthrough_keys:
        if k in raw and raw[k] not in (None, ""):
            entry[k] = raw[k]
    for k in strip_str_keys:
        if k in raw and raw[k] not in (None, ""):
            sv = str(raw[k]).strip()
            if sv:
                entry[k] = sv
    return entry
_PKCS7_PADS = tuple(bytes([i]) * i for i in range(17))
def pkcs7_pad(data: bytes, block_size: int = 16) -> bytes:
    pad = block_size - (len(data) % block_size)
    if block_size == 16:
        return data + _PKCS7_PADS[pad]
    return data + bytes([pad]) * pad
def pkcs7_unpad(data: bytes, block_size: int = 16) -> bytes:
    if not data or len(data) % block_size != 0:
        raise ValueError("invalid padded block length")
    pad = data[-1]
    if pad < 1 or pad > block_size:
        raise ValueError("invalid PKCS#7 padding")
    expected = _PKCS7_PADS[pad] if block_size == 16 else bytes([pad]) * pad
    if not hmac.compare_digest(data[-pad:], expected):
        raise ValueError("invalid PKCS#7 padding bytes")
    return data[:-pad]
def spec_prop(
    iid: int,
    name: str,
    code: str,
    fmt: str,
    access: list[str],
    vendor_tag: str,
    **extra: Any,
) -> dict[str, Any]:
    """Build one MIoT-shaped property descriptor dict."""
    doc: dict[str, Any] = {
        "iid": iid,
        "type": f"urn:miot-spec-v2:property:{name}:{code}:{vendor_tag}:1",
        "description": extra.pop("description", name),
        "format": fmt,
        "access": access,
    }
    doc.update(extra)
    return doc
def extract_spec_loader(providers: Any) -> Any:
    """Return ``spec_loader`` from a provider object or mapping, or ``None``."""
    if providers is None:
        return None
    loader = getattr(providers, "spec_loader", None)
    if loader is None and isinstance(providers, Mapping):
        loader = providers.get("spec_loader")
    return loader
def normalize_lan_platform_options(
    options: Mapping[str, Any],
    key: str,
    normalize_entry: Callable[[Mapping[str, Any]], dict[str, Any] | None],
) -> dict[str, Any] | None:
    """Convert ``options[key]`` into ``platforms[key]`` options or ``None`` if disabled/empty."""
    raw = options.get(key)
    if not isinstance(raw, Mapping) or raw.get("enabled") is False:
        return None
    devices = raw.get("devices")
    if isinstance(devices, list):
        entries = [
            norm
            for item in devices
            if isinstance(item, Mapping) and (norm := normalize_entry(item)) is not None
        ]
    else:
        norm = normalize_entry(raw)
        entries = [norm] if norm is not None else []
    return {"enabled": True, "transports": {"lan": entries}} if entries else None
def parse_prefixed_did(prefix: str, did: str) -> str | None:
    """Return stripped identifier when *did* starts with *prefix* (e.g. ``'tplink:'``)."""
    pfx = prefix if prefix.endswith(":") else f"{prefix}:"
    if not did or not did.startswith(pfx):
        return None
    ident = did[len(pfx) :].strip()
    return ident or None
def light_spec_doc(
    *,
    urn: str,
    vendor_tag: str,
    description: str,
    has_brightness: bool = True,
    ct_range: tuple[int, int, int] | None = (2700, 6500, 1),
    has_rgb: bool = False,
    extra_light_props: Sequence[dict[str, Any]] = (),
    extra_services: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    """Build a standard MIoT-shaped ``light`` SPEC_DOC for local LAN lamps and bulbs."""
    light_props: list[dict[str, Any]] = [
        spec_prop(1, "on", "00000006", "bool", RW, vendor_tag, description="Switch Status"),
    ]
    if has_brightness:
        light_props.append(
            spec_prop(
                2,
                "brightness",
                "0000000D",
                "uint8",
                RW,
                vendor_tag,
                description="Brightness",
                unit="percentage",
                **{"value-range": [1, 100, 1]},
            )
        )
    if ct_range is not None:
        ct_min, ct_max, ct_step = ct_range
        light_props.append(
            spec_prop(
                3,
                "color-temperature",
                "0000000F",
                "uint32",
                RW,
                vendor_tag,
                description="Color Temperature",
                unit="kelvin",
                **{"value-range": [ct_min, ct_max, ct_step]},
            )
        )
    if has_rgb:
        light_props.append(
            spec_prop(
                4,
                "color",
                "0000000E",
                "uint32",
                RW,
                vendor_tag,
                description="Color",
                unit="rgb",
                **{"value-range": [0, 0xFFFFFF, 1]},
            )
        )
    light_props.extend(extra_light_props)
    return {
        "type": urn,
        "description": description,
        "services": [
            {
                "iid": 1,
                "type": f"urn:miot-spec-v2:service:device-information:00007801:{vendor_tag}:1",
                "description": "Device Information",
                "properties": [],
            },
            {
                "iid": 2,
                "type": f"urn:miot-spec-v2:service:light:00007802:{vendor_tag}:1",
                "description": "Light",
                "properties": light_props,
            },
            *extra_services,
        ],
    }
def plug_spec_doc(
    *,
    urn: str,
    vendor_tag: str,
    description: str,
    has_power_meter: bool = True,
    extra_switch_props: Sequence[dict[str, Any]] = (),
    extra_services: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    """Build a standard MIoT-shaped ``outlet``/``switch`` SPEC_DOC with optional power meter."""
    switch_props: list[dict[str, Any]] = [
        spec_prop(1, "on", "00000006", "bool", RW, vendor_tag, description="Switch Status"),
        *extra_switch_props,
    ]
    services: list[dict[str, Any]] = [
        {
            "iid": 1,
            "type": f"urn:miot-spec-v2:service:device-information:00007801:{vendor_tag}:1",
            "description": "Device Information",
            "properties": [],
        },
        {
            "iid": 2,
            "type": f"urn:miot-spec-v2:service:switch:0000780C:{vendor_tag}:1",
            "description": "Switch",
            "properties": switch_props,
        },
    ]
    if has_power_meter:
        services.append(
            {
                "iid": 3,
                "type": f"urn:miot-spec-v2:service:power-consumption:0000780E:{vendor_tag}:1",
                "description": "Power Consumption",
                "properties": [
                    spec_prop(
                        1,
                        "power-consumption",
                        "0000000A",
                        "float",
                        RO,
                        vendor_tag,
                        description="Power Consumption",
                        unit="kWh",
                        **{"value-range": [0.0, 100000.0, 0.001]},
                    ),
                    spec_prop(
                        2,
                        "electric-power",
                        "00000066",
                        "float",
                        RO,
                        vendor_tag,
                        description="Electric Power",
                        unit="watt",
                        **{"value-range": [0.0, 10000.0, 0.1]},
                    ),
                    spec_prop(
                        3,
                        "voltage",
                        "00000064",
                        "float",
                        RO,
                        vendor_tag,
                        description="Voltage",
                        unit="volt",
                        **{"value-range": [0.0, 500.0, 0.1]},
                    ),
                    spec_prop(
                        4,
                        "electric-current",
                        "00000065",
                        "float",
                        RO,
                        vendor_tag,
                        description="Electric Current",
                        unit="ampere",
                        **{"value-range": [0.0, 100.0, 0.001]},
                    ),
                ],
            }
        )
    services.extend(extra_services)
    return {
        "type": urn,
        "description": description,
        "services": services,
    }
def climate_spec_doc(
    *,
    urn: str,
    vendor_tag: str,
    description: str,
    modes: Sequence[tuple[int, str]],
    fans: Sequence[tuple[int, str]],
    temp_min: float = 16.0,
    temp_max: float = 31.0,
    temp_step: float = 0.5,
    extra_ac_props: Sequence[dict[str, Any]] = (),
    extra_fan_props: Sequence[dict[str, Any]] = (),
    extra_env_props: Sequence[dict[str, Any]] = (),
    extra_services: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    """Build a standard MIoT-shaped ``air-conditioner`` SPEC_DOC."""
    ac_props: list[dict[str, Any]] = [
        spec_prop(1, "on", "00000006", "bool", RW, vendor_tag, description="Switch Status"),
        spec_prop(
            2,
            "mode",
            "00000008",
            "uint8",
            RW,
            vendor_tag,
            description="Mode",
            **{"value-list": [{"value": v, "description": t} for v, t in modes]},
        ),
        spec_prop(
            3,
            "target-temperature",
            "00000021",
            "float",
            RW,
            vendor_tag,
            description="Target Temperature",
            unit="celsius",
            **{"value-range": [temp_min, temp_max, temp_step]},
        ),
        *extra_ac_props,
    ]
    fan_props: list[dict[str, Any]] = [
        spec_prop(
            1,
            "fan-level",
            "00000016",
            "uint8",
            RW,
            vendor_tag,
            description="Fan Level",
            **{"value-list": [{"value": v, "description": t} for v, t in fans]},
        ),
        *extra_fan_props,
    ]
    env_props: list[dict[str, Any]] = [
        spec_prop(
            1,
            "temperature",
            "00000020",
            "float",
            RO,
            vendor_tag,
            description="Indoor Temperature",
            unit="celsius",
            **{"value-range": [-40, 100, 0.5]},
        ),
        *extra_env_props,
    ]
    return {
        "type": urn,
        "description": description,
        "services": [
            {
                "iid": 1,
                "type": f"urn:miot-spec-v2:service:device-information:00007801:{vendor_tag}:1",
                "description": "Device Information",
                "properties": [],
            },
            {
                "iid": 2,
                "type": f"urn:miot-spec-v2:service:air-conditioner:0000780F:{vendor_tag}:1",
                "description": "Air Conditioner",
                "properties": ac_props,
            },
            {
                "iid": 3,
                "type": f"urn:miot-spec-v2:service:fan-control:00007808:{vendor_tag}:1",
                "description": "Fan Control",
                "properties": fan_props,
            },
            {
                "iid": 4,
                "type": f"urn:miot-spec-v2:service:environment:0000780A:{vendor_tag}:1",
                "description": "Environment",
                "properties": env_props,
            },
            *extra_services,
        ],
    }
_MAC_STRIP_TABLE = str.maketrans("", "", ":-.")
def norm_mac_compact(raw: str | bytes | bytearray | None) -> str:
    """Return uppercase 12-hex ID without separators when hex, else cleaned uppercase."""
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw).hex().upper()
    s = str(raw or "").strip()
    return s.translate(_MAC_STRIP_TABLE).upper()
def norm_mac_colon(raw: str | bytes | bytearray | None) -> str:
    """Return lowercase ``aa:bb:cc:dd:ee:ff`` when 12 hex digits, else stripped lower."""
    comp = norm_mac_compact(raw).lower()
    if len(comp) == 12 and all(c in "0123456789abcdef" for c in comp):
        return ":".join(comp[i : i + 2] for i in range(0, 12, 2))
    return comp
_BCAST_CACHE_TTL_S = 30.0
_BCAST_CACHE: tuple[float, list[str]] | None = None
def ipv4_broadcast_addrs() -> list[str]:
    """Return local IPv4 broadcast targets plus ``255.255.255.255`` without blocking DNS."""
    global _BCAST_CACHE
    now = time.monotonic()
    cached = _BCAST_CACHE
    if cached is not None and (now - cached[0]) < _BCAST_CACHE_TTL_S:
        return list(cached[1])
    found: list[str] = ["255.255.255.255"]
    seen: set[str] = {"255.255.255.255"}
    for probe in ("10.255.255.255", "172.16.255.255", "192.168.255.255", "1.1.1.1"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.connect((probe, 1))
                local_ip = sock.getsockname()[0]
            addr = ipaddress.IPv4Address(local_ip)
            if not addr.is_loopback and not addr.is_link_local:
                bcast = str(ipaddress.IPv4Network(f"{addr}/24", strict=False).broadcast_address)
                if bcast not in seen:
                    seen.add(bcast)
                    found.append(bcast)
        except OSError:
            continue
    _BCAST_CACHE = (now, found)
    return list(found)
def build_discovery_targets(hosts: Iterable[str] = ()) -> list[str]:
    """Return explicit hosts first (unicast) followed by deduplicated IPv4 broadcasts."""
    targets: list[str] = []
    seen: set[str] = set()
    for h in hosts:
        hs = str(h or "").strip()
        if hs and hs not in seen:
            seen.add(hs)
            targets.append(hs)
    for bcast in ipv4_broadcast_addrs():
        if bcast not in seen:
            seen.add(bcast)
            targets.append(bcast)
    return targets
class SimpleDatagramProtocol(asyncio.DatagramProtocol):
    """Slotted DatagramProtocol forwarding packets to a callback or collecting replies."""

    __slots__ = ("_on_datagram", "replies", "transport")

    def __init__(
        self,
        on_datagram: Callable[[bytes, tuple[Any, ...]], None] | None = None,
    ) -> None:
        self._on_datagram = on_datagram
        self.transport: asyncio.DatagramTransport | None = None
        self.replies: list[tuple[bytes, tuple[Any, ...]]] = []

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[Any, ...]) -> None:
        if self._on_datagram is not None:
            self._on_datagram(data, addr)
        else:
            self.replies.append((data, addr))
def encode_dns_name(name: str) -> bytes:
    """Encode a dotted DNS name into length-prefixed wire labels."""
    parts = [p.encode("utf-8") for p in name.strip(".").split(".") if p]
    return b"".join(bytes([len(p)]) + p for p in parts) + b"\x00"
_DNS_HDR = struct.Struct("!HHHHHH")
_DNS_Q_TAIL = struct.Struct("!HH")
_DNS_RR = struct.Struct("!HHIH")
_DNS_SRV = struct.Struct("!HHH")
class SingleWaiterDatagramProtocol(asyncio.DatagramProtocol):
    """Slotted DatagramProtocol supporting single request/response waiter and push callback."""

    __slots__ = ("_on_push", "_waiter", "transport")

    def __init__(self, on_push: Callable[[bytes, tuple[Any, ...]], None] | None = None) -> None:
        self._on_push = on_push
        self._waiter: asyncio.Future[bytes] | None = None
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def set_waiter(self, fut: asyncio.Future[bytes] | None) -> None:
        self._waiter = fut

    def datagram_received(self, data: bytes, addr: tuple[Any, ...]) -> None:
        w = self._waiter
        if w is not None and not w.done():
            w.set_result(data)
            self._waiter = None
            return
        if self._on_push is not None:
            self._on_push(data, addr)

    def error_received(self, exc: Exception) -> None:
        w = self._waiter
        if w is not None and not w.done():
            w.set_exception(exc)
            self._waiter = None

    def connection_lost(self, exc: Exception | None) -> None:
        w = self._waiter
        if w is not None and not w.done():
            w.set_exception(exc or ConnectionError("UDP socket closed"))
            self._waiter = None
async def udp_broadcast_collect(
    packets: Iterable[bytes],
    *,
    port: int,
    hosts: Iterable[str] = (),
    timeout: float = 1.5,
    bind_port: int = 0,
    create_datagram_endpoint: Callable[..., Any] | None = None,
) -> list[tuple[bytes, tuple[Any, ...]]]:
    """Broadcast/unicast UDP *packets* to targets on *port* and collect ``(data, addr)`` replies."""
    loop = asyncio.get_running_loop()
    endpoint_factory = create_datagram_endpoint or loop.create_datagram_endpoint
    proto = SimpleDatagramProtocol()
    transport = None
    try:
        transport, _ = await endpoint_factory(
            lambda: proto,
            local_addr=("0.0.0.0", bind_port),
            allow_broadcast=True,
        )
        targets = build_discovery_targets(hosts)
        pkt_list = tuple(packets)
        for tgt in targets:
            for pkt in pkt_list:
                with contextlib.suppress(OSError):
                    transport.sendto(pkt, (tgt, port))
        await asyncio.sleep(max(0.05, float(timeout)))
    except OSError:
        return []
    finally:
        if transport is not None:
            transport.close()
    return proto.replies
def parse_mdns_service_packet(
    pkt: bytes,
    service_type: str,
    *,
    sender_ip: str = "",
    default_port: int = 80,
) -> tuple[str, int, dict[str, str], str]:
    """Parse raw mDNS DNS-SD packet, returning ``(instance, port, txt_dict, host_ip)``."""
    if len(pkt) < 12:
        return ("", default_port, {}, sender_ip)
    _tid, _flags, qdcount, ancount, nscount, arcount = _DNS_HDR.unpack_from(pkt, 0)
    pos = 12
    for _ in range(qdcount):
        _, pos = decode_dns_name(pkt, pos)
        if pos + 4 > len(pkt):
            return ("", default_port, {}, sender_ip)
        pos += 4

    svc_low = service_type.strip().lower().rstrip(".") + "."
    instance = ""
    srv_target = ""
    port = default_port
    host_ip = sender_ip
    txt: dict[str, str] = {}

    for _ in range(ancount + nscount + arcount):
        if pos >= len(pkt):
            break
        rr_name, pos = decode_dns_name(pkt, pos)
        if pos + 10 > len(pkt):
            break
        rtype, _rclass, _ttl, rdlen = _DNS_RR.unpack_from(pkt, pos)
        pos += 10
        end = pos + rdlen
        if end > len(pkt):
            break
        rr_low = rr_name.lower()
        if rtype == 12 and rr_low == svc_low:
            ptr_name, _ = decode_dns_name(pkt, pos)
            if ptr_name:
                instance = ptr_name
        elif rtype == 33:
            if rdlen >= 6 and (not instance or rr_low == instance.lower()):
                _prio, _weight, p = _DNS_SRV.unpack_from(pkt, pos)
                tgt, _ = decode_dns_name(pkt, pos + 6)
                port = p or default_port
                if tgt:
                    srv_target = tgt
                if not instance and rr_low.endswith(svc_low):
                    instance = rr_name
        elif rtype == 16 and (not instance or rr_low == instance.lower() or rr_low.endswith(svc_low)):
            cur = pos
            while cur < end:
                sln = pkt[cur]
                cur += 1
                if cur + sln > end:
                    break
                entry = pkt[cur : cur + sln].decode("utf-8", errors="replace")
                cur += sln
                if "=" in entry:
                    k, v = entry.split("=", 1)
                    txt[k.strip()] = v.strip()
        elif rtype == 1 and rdlen == 4:
            if not srv_target or rr_low == srv_target.lower() or not host_ip:
                host_ip = socket.inet_ntoa(pkt[pos:end])
        pos = end
    return (instance, port, txt, host_ip)


def parse_mdns_response_service(
    pkt: bytes,
    service_type: str,
    *,
    sender_ip: str = "",
    default_port: int = 80,
) -> tuple[str, int, dict[str, str], str] | None:
    """Validate an mDNS response packet and return ``(instance, port, lower_txt, host_ip)`` or ``None``."""
    if len(pkt) < 12 or (_DNS_HDR.unpack_from(pkt, 0)[1] & 0x8000) == 0:
        return None
    try:
        instance, port, raw_txt, host_ip = parse_mdns_service_packet(
            pkt, service_type, sender_ip=sender_ip, default_port=default_port
        )
    except Exception:
        return None
    if (not instance and not raw_txt) or not host_ip:
        return None
    txt = {k.lower(): v for k, v in raw_txt.items()} if raw_txt else {}
    return (instance, port or default_port, txt, host_ip)


def build_mdns_ptr_query(service_type: str) -> bytes:
    """Build a standard mDNS PTR query packet for *service_type*."""
    return (
        _DNS_HDR.pack(0, 0, 1, 0, 0, 0)
        + encode_dns_name(service_type)
        + _DNS_Q_TAIL.pack(12, 1)
    )
def decode_dns_name(pkt: bytes, offset: int) -> tuple[str, int]:
    """Decode a DNS name (with compression pointer support) starting at *offset*."""
    labels: list[str] = []
    orig_next = -1
    cur = offset
    seen_jumps = 0
    pkt_len = len(pkt)
    while cur < pkt_len:
        ln = pkt[cur]
        if ln == 0:
            cur += 1
            break
        if (ln & 0xC0) == 0xC0:
            if cur + 1 >= pkt_len:
                raise ValueError("truncated DNS pointer")
            ptr = ((ln & 0x3F) << 8) | pkt[cur + 1]
            if orig_next < 0:
                orig_next = cur + 2
            seen_jumps += 1
            if seen_jumps > 20 or ptr >= pkt_len:
                raise ValueError("DNS pointer loop")
            cur = ptr
            continue
        cur += 1
        if cur + ln > pkt_len:
            raise ValueError("truncated DNS label")
        labels.append(pkt[cur : cur + ln].decode("utf-8", errors="replace"))
        cur += ln
    return (f"{'.'.join(labels)}." if labels else ""), (orig_next if orig_next >= 0 else cur)
async def mdns_browse_ptr(
    service_type: str,
    timeout: float = 1.5,
    *,
    parse_packet: Callable[[bytes, str], Iterable[_T]] | None = None,
    key_fn: Callable[[_T], str] | None = None,
    sort_key: Callable[[_T], Any] | None = None,
    create_datagram_endpoint: Callable[..., Any] | None = None,
) -> list[Any]:
    """Send a browse-only UDP mDNS PTR query and collect replies for *timeout* seconds."""
    loop = asyncio.get_running_loop()
    endpoint_factory = create_datagram_endpoint or loop.create_datagram_endpoint
    found: dict[str, _T] = {}
    raw_replies: list[tuple[bytes, str]] = []

    def _on_datagram(data: bytes, addr: tuple[Any, ...]) -> None:
        sender = str(addr[0]) if addr else ""
        if parse_packet is None:
            raw_replies.append((data, sender))
            return
        for rec in parse_packet(data, sender):
            key = key_fn(rec) if key_fn is not None else str(len(found))
            found[key] = rec

    transport = None
    try:
        transport, _ = await endpoint_factory(
            lambda: SimpleDatagramProtocol(_on_datagram),
            local_addr=("0.0.0.0", 0),
            allow_broadcast=True,
        )
        pkt = build_mdns_ptr_query(service_type)
        for tgt in (MDNS_ADDR, *ipv4_broadcast_addrs()):
            with contextlib.suppress(OSError):
                transport.sendto(pkt, (tgt, MDNS_PORT))
        await asyncio.sleep(max(0.05, float(timeout)))
    except OSError:
        return []
    finally:
        if transport is not None:
            transport.close()
    if parse_packet is None:
        return raw_replies
    vals = list(found.values())
    return sorted(vals, key=sort_key) if sort_key is not None else vals
@dataclass(slots=True)
class ManagedLanDevice:
    """Runtime state envelope for one polled/pushed LAN device."""

    info: DeviceInfo
    values: dict[tuple[int, int], Any] = field(default_factory=dict)
    pending: dict[tuple[int, int], tuple[Any, float]] = field(default_factory=dict)
    online: bool | None = None
    timer: asyncio.TimerHandle | None = None
    readback_timer: asyncio.TimerHandle | None = None
    fail_streak: int = 0
    next_poll_at: float = 0.0
    idle_polls: int = 0
    last_activity_at: float = 0.0
    meta: dict[str, Any] = field(default_factory=dict)
    poll_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False, compare=False)

    def shown(self, prop: tuple[int, int]) -> Any:
        pend = self.pending.get(prop)
        return pend[0] if pend is not None else self.values.get(prop)


class BaseLanPlatformTransport(Transport):
    """Shared EventBus + optimistic-pending base for local LAN platform transports."""
    kind = TransportKind.MIIO_LAN
    platform_name = ""
    _clear_external_on_stop = False
    _close_on_offline = False
    def __init__(
        self,
        bus: EventBus,
        *,
        instance_id: str,
        spec_loader: Any = None,
        confirm_window: float = 6.0,
        poll_interval: float = 4.0,
        max_idle_poll_interval: float | None = None,
        poll_concurrency: int = 4,
        post_write_readback_delay: float = 0.8,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(bus)
        self.health.instance_id = instance_id
        self._spec_loader = spec_loader
        self._confirm_window = float(confirm_window)
        self._poll_interval = float(poll_interval)
        if max_idle_poll_interval is not None:
            self._max_idle_poll = max(self._poll_interval, float(max_idle_poll_interval))
            self._max_off_idle_poll = self._max_idle_poll
        elif self._poll_interval >= 2.0:
            self._max_idle_poll = max(self._poll_interval, min(60.0, self._poll_interval * 15.0))
            self._max_off_idle_poll = max(self._max_idle_poll, min(240.0, self._poll_interval * 60.0))
        else:
            self._max_idle_poll = self._poll_interval
            self._max_off_idle_poll = self._poll_interval
        self._poll_concurrency = max(1, int(poll_concurrency))
        self._readback_delay = max(0.05, float(post_write_readback_delay))
        self._clock = clock
        self._poll_jitter_rng: Callable[[], float] = random.random
        self._devices: dict[str, ManagedLanDevice] = {}
        self._started = False
        self._poll_task: asyncio.Task[Any] | None = None
        self._wake_poll: asyncio.Event | None = None
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._last_op_rtt_ms: dict[str, float] = {}
        self._external_session: Any = None
        self._owned_session: Any = None

    def _init_configs(
        self,
        bus: EventBus,
        configs: Any,
        cfg_cls: type[Any],
        *,
        spec_loader: Any = None,
        default_confirm: float = 6.0,
        default_poll: float = 4.0,
        confirm_window: float | None = None,
        poll_interval: float | None = None,
        readback_delay: float = 0.8,
        clock: Callable[[], float] = time.monotonic,
        multi_suffix: str = ":lan",
    ) -> list[Any]:
        cfg_list = [configs] if isinstance(configs, cfg_cls) else list(configs)
        first = cfg_list[0] if cfg_list else None
        instance_id = (
            f"{self.platform_name}:{first.host}:{first.port}"
            if (len(cfg_list) == 1 or multi_suffix == "") and first is not None
            else f"{self.platform_name}{multi_suffix}"
        )
        BaseLanPlatformTransport.__init__(
            self,
            bus,
            instance_id=instance_id,
            spec_loader=spec_loader,
            confirm_window=(
                confirm_window
                if confirm_window is not None
                else (getattr(first, "confirm_window", default_confirm) if first is not None else default_confirm)
            ),
            poll_interval=(
                poll_interval
                if poll_interval is not None
                else (getattr(first, "poll_interval", default_poll) if first is not None else default_poll)
            ),
            post_write_readback_delay=readback_delay,
            clock=clock,
        )
        return cfg_list
    def _record_rtt_since(self, t0: float) -> float:
        rtt_ms = max(0.0, (self._clock() - t0) * 1000.0)
        self._record_rtt(rtt_ms, alpha=0.3, clock=self._clock)
        return rtt_ms
    @staticmethod
    def _update_dev_mac(dev: ManagedLanDevice, raw_mac: str, *, lower_compact: bool = False) -> None:
        if raw_mac:
            compact = norm_mac_compact(raw_mac)
            dev.info.mac = norm_mac_colon(raw_mac)
            dev.info.extra["mac"] = compact.lower() if lower_compact else compact
    async def _attach_owned_http_session(
        self,
        clients_and_timeouts: Sequence[tuple[Any, float]],
        *,
        external_attr: bool = False,
    ) -> None:
        if self._external_session is not None or self._owned_session is not None or not clients_and_timeouts:
            return
        max_timeout = max(max(0.5, float(t)) for _, t in clients_and_timeouts)
        owned = make_lan_http_session(timeout=max_timeout)
        self._owned_session = owned
        attached: list[Any] = []
        try:
            for client, _ in clients_and_timeouts:
                sess = getattr(client, "_session", None)
                if external_attr:
                    if sess is not None and sess is not getattr(client, "_external_session", None) and not sess.closed:
                        with contextlib.suppress(Exception):
                            await sess.close()
                    client._external_session = owned
                    client._session = owned
                    attached.append(client)
                else:
                    owns = bool(getattr(client, "_owns_session", False))
                    if owns and sess is not None and not sess.closed:
                        with contextlib.suppress(Exception):
                            await sess.close()
                    if sess is None or sess.closed or owns:
                        client._session = owned
                        client._owns_session = False
                        attached.append(client)
        except BaseException:
            for client in attached:
                if getattr(client, "_session", None) is owned:
                    client._session = None
                if external_attr and getattr(client, "_external_session", None) is owned:
                    client._external_session = None
            if self._owned_session is owned:
                self._owned_session = None
            with contextlib.suppress(Exception):
                await owned.close()
            raise
    async def _close_clients(
        self,
        clients: Iterable[Any] | None = None,
        *,
        clear_external: bool = False,
    ) -> None:
        target_clients = (
            [dev.meta.get("client") for dev in self._devices.values()]
            if clients is None
            else list(clients)
        )
        for client in target_clients:
            if client is None:
                continue
            with contextlib.suppress(Exception):
                await client.close()
            if self._owned_session is not None and getattr(client, "_session", None) is self._owned_session:
                client._session = None
                if clear_external:
                    client._external_session = None
        if self._owned_session is not None:
            sess = self._owned_session
            self._owned_session = None
            with contextlib.suppress(Exception):
                await sess.close()
    def pop_op_rtt_ms(self, did: str) -> float | None:
        """Return and clear the latest wire RTT (ms) measured for *did*."""
        return self._last_op_rtt_ms.pop(did, None)
    @property
    def supports_push(self) -> bool:
        return True
    def has_push(self, did: str) -> bool:
        dev = self._devices.get(did)
        return bool(self._started and dev is not None and dev.online)
    def can_reach(self, did: str) -> bool:
        return self._started and did in self._devices
    async def list_devices(self) -> list[DeviceInfo]:
        return [d.info for d in self._devices.values()]
    def _register_spec(
        self,
        urn: str,
        doc: Mapping[str, Any] | Callable[[], Mapping[str, Any]],
        model: str,
    ) -> None:
        register_platform_spec(self._spec_loader, urn, doc, model)
    async def _on_device_offline(self, dev: ManagedLanDevice) -> None:
        if self._close_on_offline:
            client = dev.meta.get("client")
            if client is not None:
                await client.close()
    def _wake_poller(self) -> None:
        if self._wake_poll is not None:
            self._wake_poll.set()
    def _register_device(self, info: DeviceInfo, *, meta: Mapping[str, Any] | None = None) -> ManagedLanDevice:
        dev = self._devices.get(info.did)
        if dev is None:
            dev = ManagedLanDevice(info=info, meta=dict(meta or {}))
            self._devices[info.did] = dev
            if self._started:
                self.bus.publish(DEVICES, DevicesEvent(self.kind, [info], origin=self))
                self._wake_poller()
        else:
            dev.info = info
            if meta:
                dev.meta.update(meta)
        return dev
    def _set_online(self, dev: ManagedLanDevice, online: bool) -> None:
        if dev.online is not online:
            dev.online = online
            self.bus.publish(AVAILABILITY, AvailEvent(dev.info.did, online, self.kind, origin=self))
    def _publish_prop(self, did: str, prop: tuple[int, int], value: Any) -> None:
        self.bus.publish(
            PROP,
            PropValue(PropKey(did, prop[0], prop[1]), value, source=self.kind),
        )
    def _expire_pending(self, dev: ManagedLanDevice) -> None:
        dev.timer = None
        now = self._clock()
        expired = [p for p, (_, until) in dev.pending.items() if now >= until]
        for p in expired:
            pend_val, _ = dev.pending.pop(p)
            if p in dev.values and dev.values[p] != pend_val:
                self._publish_prop(dev.info.did, p, dev.values[p])
        self._arm_pending(dev)
    def _arm_pending(self, dev: ManagedLanDevice) -> None:
        if dev.timer is not None or not dev.pending:
            return
        with contextlib.suppress(RuntimeError):
            loop = asyncio.get_running_loop()
            # A write still waiting for poll_lock holds an open-ended (inf) deadline.
            deadlines = [until for _, until in dev.pending.values() if until != math.inf]
            if not deadlines:
                return
            delay = max(0.0, min(deadlines) - self._clock())
            dev.timer = loop.call_at(loop.time() + delay, self._expire_pending, dev)
    def _apply_reported(self, dev: ManagedLanDevice, props: Mapping[tuple[int, int], Any]) -> None:
        now = self._clock()
        dev.fail_streak = 0
        self._set_online(dev, True)
        record_connected(self.health, clock=self._clock)
        changed = False
        for prop, val in props.items():
            pend = dev.pending.get(prop)
            old_shown = pend[0] if pend is not None else dev.values.get(prop)
            was_known = prop in dev.values
            dev.values[prop] = val
            if pend is not None:
                if pend[0] == val or now >= pend[1]:
                    del dev.pending[prop]
                else:
                    continue
            if not was_known or val != old_shown:
                changed = True
                self._publish_prop(dev.info.did, prop, val)
        if changed:
            dev.idle_polls = 0
            dev.last_activity_at = now
            dev.next_poll_at = 0.0
        if not dev.pending and dev.timer is not None:
            dev.timer.cancel()
            dev.timer = None
    def _schedule_bg(self, coro: Any) -> None:
        spawn_bg_task(self._bg_tasks, coro)
    async def _poll_device(self, dev: ManagedLanDevice) -> None: ...
    async def _write_props(self, dev: ManagedLanDevice, items: list[PropValue]) -> dict[tuple[int, int], int | None]: ...
    def _should_schedule_readback(self, dev: ManagedLanDevice) -> bool:
        """Return True when a post-write confirmation readback poll is needed."""
        return bool(dev.pending)
    def _schedule_readback(self, dev: ManagedLanDevice) -> None:
        if not self._started or not self._should_schedule_readback(dev):
            return
        if dev.readback_timer is not None:
            dev.readback_timer.cancel()
            dev.readback_timer = None
        with contextlib.suppress(RuntimeError):
            loop = asyncio.get_running_loop()
            dev.readback_timer = loop.call_at(
                loop.time() + self._readback_delay, self._trigger_readback, dev
            )
    def _trigger_readback(self, dev: ManagedLanDevice) -> None:
        dev.readback_timer = None
        if not self._started or dev.info.did not in self._devices:
            return
        self._schedule_bg(self._poll_one(dev, force=True))
    async def _poll_one(
        self, dev: ManagedLanDevice, sem: asyncio.Semaphore | None = None, *, force: bool = False
    ) -> None:
        if not self._started:
            return
        now = self._clock()
        if not force and (dev.next_poll_at > now or dev.readback_timer is not None):
            return
        # Take the platform poll slot BEFORE the device lock: a device queued on the
        # semaphore must not hold poll_lock, or a write to it (which waits on poll_lock,
        # F04) stalls behind other devices' polls. The slot is still released right after
        # the wire exchange; nothing that holds poll_lock waits on sem, so no lock cycle.
        if sem is not None:
            await sem.acquire()
        sem_held = sem is not None
        try:
            async with dev.poll_lock:
                if not self._started:
                    return
                now = self._clock()
                if not force and (dev.next_poll_at > now or dev.readback_timer is not None):
                    return
                prev_activity = dev.last_activity_at
                was_online = dev.online
                try:
                    try:
                        await self._poll_device(dev)
                    finally:
                        if sem_held:
                            sem_held = False
                            sem.release()  # type: ignore[union-attr]
                    dev.fail_streak = 0
                    if dev.last_activity_at > prev_activity or was_online is not True or dev.pending:
                        dev.idle_polls = 0
                        dev.next_poll_at = 0.0
                    else:
                        dev.idle_polls += 1
                        is_off = dev.values.get((2, 1)) is False
                        cap = self._max_off_idle_poll if is_off else self._max_idle_poll
                        if cap > self._poll_interval and dev.idle_polls >= 3:
                            step = min(dev.idle_polls - 2, 6 if is_off else 4)
                            delay = min(cap, self._poll_interval * (2 ** step))
                            dev.next_poll_at = self._clock() + delay
                        else:
                            dev.next_poll_at = 0.0
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    dev.fail_streak += 1
                    base = max(0.5, self._poll_interval)
                    cap = max(base * 6.0, self._max_idle_poll, min(120.0, base * 30.0))
                    # +/-20 % jitter so devices that failed together do not retry in
                    # lockstep; the cap still bounds the result.
                    jitter = 0.8 + 0.4 * self._poll_jitter_rng()
                    backoff = min(base * (2 ** min(dev.fail_streak - 1, 5)) * jitter, cap)
                    dev.next_poll_at = self._clock() + backoff
                    self._set_online(dev, False)
                    self._record_error(exc, disconnect=False)
                    if dev.fail_streak == 3:
                        with contextlib.suppress(Exception):
                            await self._on_device_offline(dev)
        finally:
            if sem_held:
                sem.release()  # type: ignore[union-attr]
    async def _run_poll_cycle(self) -> None:
        devs = list(self._devices.values())
        if len(devs) <= 1 or self._poll_concurrency <= 1:
            for dev in devs:
                if not self._started:
                    break
                await self._poll_one(dev)
            return
        sem = asyncio.Semaphore(self._poll_concurrency)
        await asyncio.gather(*(self._poll_one(dev, sem) for dev in devs))
    async def _poll_loop(self) -> None:
        while self._started:
            if self._wake_poll is not None:
                self._wake_poll.clear()
            await self._run_poll_cycle()
            if not self._started:
                break
            now = self._clock()
            due = [d.next_poll_at for d in self._devices.values() if d.next_poll_at > now]
            sleep_s = (
                (min(due) - now)
                if (self._devices and len(due) == len(self._devices))
                else self._poll_interval
            )
            wait_s = max(0.2, sleep_s)
            ev = self._wake_poll
            if ev is not None:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(ev.wait(), timeout=wait_s)
            else:
                await asyncio.sleep(wait_s)
    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        self.health.state = "connecting"
        self.health.connected = False
        if self._devices:
            self.bus.publish(
                DEVICES,
                DevicesEvent(self.kind, [d.info for d in self._devices.values()], origin=self),
            )
        self._wake_poll = asyncio.Event()
        self._poll_task = asyncio.get_running_loop().create_task(self._poll_loop())
    async def stop(self) -> None:
        await finish_cleanup(self._stop_impl())

    async def _stop_impl(self) -> None:
        self._started = False
        self._wake_poller()
        poll_task, self._poll_task = self._poll_task, None
        self._wake_poll = None
        tasks = list(self._bg_tasks)
        self._bg_tasks.clear()
        try:
            await cancel_task(poll_task)
            await cancel_tasks(tasks, exclude_current=False)
        finally:
            for dev in self._devices.values():
                if dev.timer is not None:
                    dev.timer.cancel()
                    dev.timer = None
                if dev.readback_timer is not None:
                    dev.readback_timer.cancel()
                    dev.readback_timer = None
                dev.pending.clear()
                dev.fail_streak = 0
                dev.next_poll_at = 0.0
                dev.idle_polls = 0
                dev.last_activity_at = 0.0
                dev.online = None
            self._last_op_rtt_ms.clear()
            self.health.state = "disabled"
            self.health.connected = False
            await self._close_clients(clear_external=self._clear_external_on_stop)
    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        key_list = list(keys)
        for k in key_list:
            if k.did not in self._devices:
                raise NotSupported(f"{self.platform_name}: unknown device {k.did}")
        polled: set[str] = set()
        out: list[PropValue] = []
        for k in key_list:
            dev = self._devices[k.did]
            prop = (k.siid, k.piid)
            if (
                not dev.values
                and not dev.pending
                and k.did not in polled
                and (dev.online is not False or self._clock() >= dev.next_poll_at)
            ):
                polled.add(k.did)
                async with dev.poll_lock:
                    if not dev.values and not dev.pending:
                        with contextlib.suppress(Exception):
                            await self._poll_device(dev)
                            if self.health.rtt_ms_ewma is not None:
                                self._last_op_rtt_ms[k.did] = float(self.health.rtt_ms_ewma)
            val = dev.shown(prop)
            if val is None and prop not in dev.values:
                out.append(PropValue(k, None, code=CODE_NO_DATA, source=self.kind))
            else:
                out.append(PropValue(k, val, source=self.kind))
        return out
    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]:
        items = list(values)
        by_did: dict[str, list[PropValue]] = {}
        for pv in items:
            if pv.key.did not in self._devices:
                raise NotSupported(f"{self.platform_name}: unknown device {pv.key.did}")
            by_did.setdefault(pv.key.did, []).append(pv)
        codes: dict[tuple[str, int, int], int] = {}
        tokens: dict[tuple[str, int, int], tuple[Any, float]] = {}
        def _rollback_prop(dev: ManagedLanDevice, did: str, p: tuple[int, int], attempted: Any) -> None:
            tok = tokens.get((did, p[0], p[1]))
            if tok is None or dev.pending.get(p) is not tok:
                return
            dev.pending.pop(p, None)
            if not dev.pending and dev.timer is not None:
                dev.timer.cancel()
                dev.timer = None
            if p in dev.values and dev.shown(p) != attempted:
                self._publish_prop(did, p, dev.shown(p))

        async def _write_did(did: str, group: list[PropValue]) -> None:
            dev = self._devices[did]
            before: dict[tuple[int, int], Any] = {}
            was_known: dict[tuple[int, int], bool] = {}
            for pv in group:
                p = (pv.key.siid, pv.key.piid)
                known = p in dev.values or p in dev.pending
                was_known[p] = known
                before[p] = dev.shown(p)
                # The confirm window starts once the write holds poll_lock (below);
                # until then the optimistic value must not expire.
                tok = (pv.value, math.inf)
                tokens[(did, p[0], p[1])] = tok
                dev.pending[p] = tok
                if known and before[p] != pv.value:
                    self._publish_prop(did, p, pv.value)
            try:
                # Same per-device lock as _poll_one/get_props/ping: a poll reply must
                # not refresh the full-state snapshot while a write is encoding from it.
                async with dev.poll_lock:
                    t_wire = self._clock()
                    for pv in group:
                        key = (did, pv.key.siid, pv.key.piid)
                        p = (pv.key.siid, pv.key.piid)
                        if dev.pending.get(p) is tokens[key]:
                            tok = (pv.value, t_wire + self._confirm_window)
                            tokens[key] = tok
                            dev.pending[p] = tok
                    per_prop = await self._write_props(dev, group)
            except asyncio.CancelledError:
                for pv in group:
                    _rollback_prop(dev, did, (pv.key.siid, pv.key.piid), pv.value)
                raise
            except Exception as exc:
                self._record_error(exc)
                for pv in group:
                    p = (pv.key.siid, pv.key.piid)
                    _rollback_prop(dev, did, p, pv.value)
                    codes[(did, p[0], p[1])] = CODE_TIMEOUT
                return
            self._last_op_rtt_ms[did] = max(0.0, (self._clock() - t_wire) * 1000.0)
            accepted = False
            for pv in group:
                p = (pv.key.siid, pv.key.piid)
                code = per_prop.get(p) if isinstance(per_prop, Mapping) else 0
                if code:
                    _rollback_prop(dev, did, p, pv.value)
                    codes[(did, p[0], p[1])] = int(code)
                else:
                    if not was_known[p]:
                        self._publish_prop(did, p, pv.value)
                    codes[(did, p[0], p[1])] = 0
                    accepted = True
            self._arm_pending(dev)
            if accepted:
                dev.idle_polls = 0
                dev.last_activity_at = self._clock()
                if self._should_schedule_readback(dev):
                    if self._poll_task is None:
                        dev.next_poll_at = 0.0
                    self._schedule_readback(dev)
                elif self._poll_task is None:
                    dev.next_poll_at = 0.0

        if len(by_did) == 1:
            did, group = next(iter(by_did.items()))
            await _write_did(did, group)
        elif by_did:
            did_items = list(by_did.items())
            results = await asyncio.gather(
                *(_write_did(did, group) for did, group in did_items),
                return_exceptions=True,
            )
            for res in results:
                if isinstance(res, asyncio.CancelledError):
                    raise res
            for (did, group), res in zip(did_items, results, strict=True):
                if isinstance(res, BaseException):
                    self._record_error(res)
                    dev = self._devices[did]
                    for pv in group:
                        p = (pv.key.siid, pv.key.piid)
                        _rollback_prop(dev, did, p, pv.value)
                        codes[(did, p[0], p[1])] = CODE_TIMEOUT
        return [
            PropValue(
                pv.key,
                pv.value,
                code=codes.get((pv.key.did, pv.key.siid, pv.key.piid), CODE_TIMEOUT),
                source=self.kind,
            )
            for pv in items
        ]
    async def call_action(self, call: ActionCall) -> dict[str, Any]:
        raise NotSupported(f"{self.platform_name}: no action {call.siid}.{call.aiid}")
    async def ping(self, did: str | None = None) -> float:
        if did is not None and did not in self._devices:
            raise NotSupported(f"{self.platform_name}: unknown device {did}")
        if did is not None:
            dev = self._devices[did]
            async with dev.poll_lock:
                await self._poll_device(dev)
        elif not self.health.connected:
            raise TransportError(f"{self.platform_name} not connected")
        return float(self.health.rtt_ms_ewma or 0.0)

    def _snapshot_devices(
        self,
        extra_fn: Callable[[ManagedLanDevice, Any, Any], Mapping[str, Any]],
    ) -> dict[str, Any]:
        """Build diagnostics ``{"devices": [...]}`` snapshot across all registered LAN devices."""
        devices: list[dict[str, Any]] = []
        for dev in self._devices.values():
            cfg = dev.meta["config"]
            client = dev.meta["client"]
            devices.append(
                {
                    "did": dev.info.did,
                    "host": cfg.host,
                    "port": cfg.port,
                    **extra_fn(dev, cfg, client),
                    "online": dev.online,
                }
            )
        return {"devices": devices}


@functools.lru_cache(maxsize=4)
def _crc16_table(polynomial: int) -> tuple[int, ...]:
    tbl: list[int] = []
    for byte in range(256):
        c = byte
        for _ in range(8):
            c = ((c >> 1) ^ polynomial) if (c & 1) else (c >> 1)
        tbl.append(c & 0xFFFF)
    return tuple(tbl)


_NATIVE_CRC16_FN: Any = False


def crc16_ansi(data: bytes | Sequence[int], polynomial: int = 0xA001, init_val: int = 0xFFFF) -> int:
    """Standard reflected CRC-16 used by Modbus/Broadlink/AUX frames (Rust-accelerated)."""
    global _NATIVE_CRC16_FN
    if _NATIVE_CRC16_FN is False:
        try:
            from unihome.core.native import get_native_core

            _NATIVE_CRC16_FN = getattr(get_native_core(), "crc16_ansi_py", None)
        except Exception:
            _NATIVE_CRC16_FN = None
    if _NATIVE_CRC16_FN is not None and isinstance(data, (bytes, bytearray, memoryview)):
        return int(_NATIVE_CRC16_FN(data, polynomial & 0xFFFF, init_val & 0xFFFF))
    tbl = _crc16_table(polynomial)
    crc = init_val & 0xFFFF
    for b in data:
        crc = (crc >> 8) ^ tbl[(crc ^ b) & 0xFF]
    return crc & 0xFFFF
