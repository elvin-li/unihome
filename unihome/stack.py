"""One builder for the whole UniHome stack, shared by the HA integration and the daemon.

``build_stack(options, bus, providers)`` creates the transports whose source is available,
a :class:`~unihome.router.TransportRouter`, the core :class:`~unihome.core.hub.Hub` and the
BLE adapter, and returns a :class:`Stack` with ``start()`` / ``stop()``. It runs inside the
caller's event loop and starts no thread.

* ``options`` is a plain dict (HA config-entry options or the daemon's JSON). Every key is
  optional; see :data:`DEFAULT_OPTIONS` and docs/api.md.
* ``providers`` are injected objects (tokens, central-hub certificate, BLE bindkeys, a
  zeroconf browser, a TCP probe). The stack never fetches credentials itself.
* Transports turn on by themselves when their source is found; ``transports.<kind>.enabled``
  set to ``true`` / ``false`` overrides detection.
* Detection is read-only: loopback or configured TCP connect, zeroconf *browse* (never
  advertise), data held by providers. Nothing is sent to a device by the builder.
* Transport modules and collaborators are imported lazily; a missing or failing transport is reported in
  ``Stack.status`` and never prevents the others from starting.
"""
from __future__ import annotations



import asyncio
import contextlib
import dataclasses
import importlib
import ipaddress
import logging
import sys
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, TypeVar, runtime_checkable

from unihome.core.bus import EventBus
from unihome.core.types import DEFAULT_PRIORITY, DeviceInfo, TransportKind
from unihome.net.engine import (
    maybe_await as _maybe_await,
    tcp_probe as _engine_tcp_probe,
    unix_socket_present as _unix_socket_present,
)

def _preload_modules_sync(names: Iterable[str]) -> None:
    """Import modules off the event loop so HA never warns on loop-thread imports."""
    for name in names:
        with contextlib.suppress(ImportError):
            importlib.import_module(name)


_T = TypeVar("_T")
_LOG = logging.getLogger(__name__)
_NON_LAN_PROTOS = frozenset({"ble", "bt", "mesh", "zigbee", "subdevice"})
def _is_valid_miio_token(token: str | None) -> bool:
    if not token:
        return False
    tok = str(token).strip().lower()
    if len(tok) != 32 or tok in ("0" * 32, "f" * 32):
        return False
    try:
        bytes.fromhex(tok)
    except ValueError:
        return False
    return True
def _is_token_only_miio_candidate(d: DeviceInfo) -> bool:
    if not str(d.did).isdigit() or d.parent_did:
        return False
    if (d.protocol or "").strip().lower() in _NON_LAN_PROTOS:
        return False
    if not _is_valid_miio_token(d.token):
        return False
    pid = d.extra.get("pid") if isinstance(d.extra, Mapping) else None
    if pid is not None and not isinstance(pid, bool):
        pid_s = str(pid).strip()
        if pid_s:
            try:
                if int(pid_s) not in (0, 8, 12, 23):
                    return False
            except ValueError:
                pass
    return True
def _is_miio_lan_candidate(d: DeviceInfo) -> bool:
    if not d.token:
        return False
    if d.did.startswith("blt.") or d.parent_did:
        return False
    if (d.protocol or "").strip().lower() in _NON_LAN_PROTOS:
        return False
    if d.ip is None:
        return _is_token_only_miio_candidate(d)
    try:
        addr = ipaddress.ip_address(str(d.ip).strip())
    except ValueError:
        return False
    return addr.is_private and not addr.is_loopback and not addr.is_link_local and not addr.is_unspecified
def _miio_lan_candidates(raw_devs: Iterable[DeviceInfo], *, already_filtered: bool = False) -> list[DeviceInfo]:
    from unihome.core.customizes.miio2miot import is_unsupported_legacy
    from unihome.core.device_classify import is_sleepy_device_info
    from unihome.transports.miio_lan.roborock import is_roborock_miio

    cands = list(raw_devs) if already_filtered else [d for d in raw_devs if _is_miio_lan_candidate(d)]
    ip_counts = Counter(d.ip for d in cands if d.ip is not None)
    gw_ips = {
        d.ip for d in cands
        if d.ip is not None and (".router." in (d.model or "").lower() or ".gateway." in (d.model or "").lower())
    }
    out: list[DeviceInfo] = []
    for d in cands:
        model = (d.model or "").lower()
        if ".router." in model or (is_unsupported_legacy(d.model) and not is_roborock_miio(d.model)):
            continue
        if is_sleepy_device_info(d):
            continue
        if d.ip is not None and (ip_counts[d.ip] > 2 or d.ip in gw_ips) and ".gateway." not in model:
            continue
        out.append(d)
    return out
_CHILD_UNSUPPORTED_GW_PREFIXES = ("lumi.gateway.", "xiaomi.gateway.", "xiaomi.router.", "aqara.gateway.")
def _miio_lan_subdevices(raw_devs: Iterable[DeviceInfo], parent_devs: Iterable[DeviceInfo]) -> list[DeviceInfo]:
    """Sub-devices behind non-gateway/router Wi-Fi MIoT parents (e.g. VRF AC controllers)."""
    parent_dids = {
        d.did for d in parent_devs
        if not (d.model or "").strip().lower().startswith(_CHILD_UNSUPPORTED_GW_PREFIXES)
    }
    if not parent_dids:
        return []
    return [
        d for d in raw_devs
        if d.parent_did in parent_dids
        and d.did not in parent_dids
        and not d.did.startswith("blt.")
        and (d.protocol or "").strip().lower() not in ("ble", "bt", "mesh")
    ]
async def _collect_miio_lan_devices(raw_devs: Iterable[DeviceInfo]) -> tuple[list[DeviceInfo], list[DeviceInfo]]:
    raw_all = list(raw_devs)
    cands = [d for d in raw_all if _is_miio_lan_candidate(d)]
    if not cands:
        return [], []
    if any(d.model and ".router." not in d.model.lower() for d in cands):
        from unihome.core.customizes import miio2miot

        if not miio2miot._use_rodata() and miio2miot._data.cache_info().currsize == 0:
            await asyncio.to_thread(miio2miot._data)
    fresh = _miio_lan_candidates(cands, already_filtered=True)
    subs = _miio_lan_subdevices(raw_all, fresh) if fresh else []
    return fresh, subs
CENTRAL_SERVICE = "_miot-central._tcp.local."
DEFAULT_XIAOMIHUB_HOST = "127.0.0.1"
DEFAULT_XIAOMIHUB_PORT = 1883
DEFAULT_LINK_SOCKETS = ("/var/run/xiaomihub/link.sock", "/tmp/xiaomihub/link.sock")
DEFAULT_LINK_TCP_PORT = 18089
#: Documented defaults. A missing key means exactly this value.
DEFAULT_OPTIONS: dict[str, Any] = {
    "transports": {},        # {kind: {"enabled": bool|None, "priority": int, "options": {...}}}
    "miio_devices": [],      # [{"did","ip","token","model","name"}] added to what the token provider knows
    "xiaomihub": {"host": DEFAULT_XIAOMIHUB_HOST, "port": DEFAULT_XIAOMIHUB_PORT},
    "gateways": [],          # rooted gateways, [{"host": ...}], filled by the root wizard
    "platforms": {},         # {name: {"enabled", "transports": {...}}}, see unihome.platforms.builder
    "ble": {"enabled": True, "local_radio": False},   # plus BleSettings fields
    "central": {"ca_pem": "", "pins": {}},   # hub CA; else TOFU pins {host: {ca_pem, sha256}}
    "router": {},            # RouterConfig field overrides, e.g. {"attempt_timeout": 5}
    "hub": {"validate": True},
    "probe_timeout": 0.5,
    "browse_timeout": 3.0,
}
# ---- providers ---------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class ServiceRecord:
    name: str
    host: str
    port: int
    properties: Mapping[str, str] = field(default_factory=dict)
@runtime_checkable
class TokenProvider(Protocol):
    """Cached, non-blocking view of what a cloud login knows. Values are never logged."""

    def devices(self) -> Iterable[DeviceInfo]:
        """Devices with ``ip`` and ``token`` where known (miio LAN) and their rooms in ``extra``."""

    def cloud(self) -> Mapping[str, Any] | None:
        """Opaque cloud session for the cloud transports, or None when not logged in."""
@runtime_checkable
class CertProvider(Protocol):
    def central_cert(self) -> Any | None:
        """Client certificate material for the central hub, or None."""
@runtime_checkable
class ZeroconfBrowser(Protocol):
    async def browse(self, service_type: str, timeout: float = 3.0) -> list[ServiceRecord]:
        """Browse only. Implementations must never register or advertise a service."""
ProbeFn = Callable[[str, int, float], Awaitable[bool]]
async def tcp_probe(host: str, port: int, timeout: float) -> bool:
    """Plain TCP connect, no payload. Used only for loopback or an explicitly configured host."""
    return (await _engine_tcp_probe(host, port, timeout=timeout)) is not None
@dataclass(slots=True)
class Providers:
    tokens: TokenProvider | None = None
    cert: CertProvider | None = None
    bindkeys: Any | None = None          # unihome.ble.KeyProvider
    zeroconf: ZeroconfBrowser | None = None
    probe: ProbeFn | None = None         # defaults to tcp_probe
    spec_loader: Any | None = None       # unihome.core.spec.SpecLoader
    overrides: Any | None = None         # unihome.core.entities.Overrides
    socket_present: Callable[[str], bool] | None = None   # xiaomihub link socket check (tests)
    #: Aqara LAN passwords: ``{host: password}`` or ``host -> password | None`` (secret store)
    aqara_lan_passwords: Mapping[str, str] | Callable[[str], str | None] | None = None
    #: Aqara cloud API client, or a zero-argument callable returning one
    aqara_cloud_api: Any | None = None
    #: ``(key, value)`` -> None/awaitable: store a learned option (e.g. ``central_pins``)
    persist: Callable[[str, Any], Any] | None = None
    tls_fetch: Any | None = None         # central TOFU certificate fetch (tests)
    root_ca_paths: tuple[str, ...] = ()  # local files that may hold the Mijia Root CA
    haier_key: Any | None = None         # (device_id) -> (key, version) | None | key str
    haier_cloud: Any | None = None       # async () -> (HaierCloudClient, HaierCredentials) | None
    panasonic_cloud: Any | None = None   # async () -> (PanasonicChinaSession, device_tokens) | None

    @classmethod
    def from_account(cls, account: Any, **kw: Any) -> Providers:
        """Providers fed by one cloud account (:class:`unihome.account_providers.AccountProviders`
        or anything with ``devices/cloud/central_cert/key_provider``)."""
        keys = kw.pop("bindkeys", None)
        if keys is None and callable(getattr(account, "key_provider", None)):
            try:
                keys = account.key_provider()
            except ImportError:
                keys = None
        return cls(tokens=account, cert=account, bindkeys=keys, **kw)

    def aqara_lan_password(self, host: str) -> str | None:
        """Hook used by the Aqara platform's ``lan`` transport. Never logged."""
        src = self.aqara_lan_passwords
        if src is None:
            return None
        if callable(src):
            return src(host)
        return src.get(host)

    def aqara_cloud(self) -> Any | None:
        """Hook used by the Aqara platform's ``cloud`` transport."""
        api = self.aqara_cloud_api
        return api() if callable(api) else api
# ---- status ------------------------------------------------------------------

@dataclass(slots=True)
class TransportStatus:
    kind: TransportKind
    enabled: bool = False
    source: str = "none"      # "config" (explicit), "auto" (source found) or "none"
    reason: str = ""          # why it is off / what was found; never contains secrets
    error: str = ""           # construction failure, if any
    priority: int = 0
    extra_hubs: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        row: dict[str, Any] = {
            "kind": self.kind.value, "enabled": self.enabled, "source": self.source,
            "reason": self.reason, "error": self.error, "priority": self.priority,
        }
        if self.extra_hubs:
            row["extra_hubs"] = [dict(h) for h in self.extra_hubs]
        return row
@dataclass(slots=True)
class BuildContext:
    """What a transport factory gets. ``options`` is JSON-like and already holds what was detected."""
    kind: TransportKind
    bus: EventBus
    options: dict[str, Any]
    providers: Providers
    devices: list[DeviceInfo] = field(default_factory=list)
TransportFactory = Callable[[BuildContext], Any]
#: kind -> module exposing ``create_transport(kind, bus, options, providers)``
TRANSPORT_MODULES: dict[TransportKind, str] = {
    TransportKind.XIAOMIHUB: "unihome.transports.xiaomihub",
    TransportKind.GATEWAY_ROOT: "unihome.transports.gateway_root",
    TransportKind.CENTRAL_MIPS: "unihome.transports.central_mips",
    TransportKind.CLOUD_MQTT: "unihome.transports.cloud",
    TransportKind.CLOUD_HTTP: "unihome.transports.cloud",
    TransportKind.MIIO_LAN: "unihome.transports.miio_lan",
    TransportKind.ESPHOME_MESH: "unihome.transports.esphome_mesh",
}
class FactoryUnavailable(RuntimeError):
    """The transport module is not installed."""
class SourceUnavailable(FactoryUnavailable):
    """The factory found its source gone (e.g. a cloud session without the OAuth part)."""
def _instance_key(kind: TransportKind, topts: Mapping[str, Any]) -> str:
    if kind is TransportKind.GATEWAY_ROOT:
        return str(topts.get("gateway_did") or topts.get("host") or "")
    if kind is TransportKind.CENTRAL_MIPS:
        host = str(topts.get("host") or "").strip()
        port = topts.get("port")
        if host:
            return f"{host}:{port or ''}"
        hubs = topts.get("hubs")
        if isinstance(hubs, list) and hubs and isinstance(hubs[0], Mapping):
            return f"{hubs[0].get('host') or ''}:{hubs[0].get('port') or ''}"
        ssh = topts.get("ssh")
        if isinstance(ssh, Mapping):
            return f"ssh:{ssh.get('host') or ''}:{ssh.get('port') or ''}"
    return kind.value
def _import(modname: str) -> Any:
    try:
        return importlib.import_module(modname)
    except ImportError as exc:
        raise FactoryUnavailable(f"{modname} not available ({exc})") from None
def default_factory(ctx: BuildContext) -> Any:
    """Build one transport through its package's ``create_transport(kind, bus, options, providers)``.

    A package that cannot be imported, or lacks ``create_transport``, raises
    :class:`FactoryUnavailable`. ``LookupError`` from a factory (its source vanished, e.g. the
    cloud session has no OAuth part) is reported the same way."""
    modname = TRANSPORT_MODULES.get(ctx.kind)
    if modname is None:
        raise FactoryUnavailable(f"no transport module for {ctx.kind.value}")
    create = getattr(_import(modname), "create_transport", None)
    if not callable(create):
        raise FactoryUnavailable(f"{modname}.create_transport not available")
    options = dict(ctx.options)
    if ctx.kind is TransportKind.MIIO_LAN:
        options["devices"] = list(ctx.devices)
    try:
        return create(ctx.kind, ctx.bus, options, ctx.providers)
    except LookupError as exc:
        raise SourceUnavailable(str(exc)) from None
@dataclass(slots=True)
class StackParts:
    """Replaceable collaborators, so tests and other hosts can inject fakes."""
    factories: dict[TransportKind, TransportFactory] = field(default_factory=dict)
    router_factory: Callable[..., Any] | None = None     # (transports, bus, router_options, priorities) -> router
    hub_factory: Callable[..., Any] | None = None        # (bus, router, providers, hub_options) -> hub
    ble_factory: Callable[..., Any] | None = None        # (bus, providers, ble_options) -> adapter
    ble_source_factory: Callable[..., Any] | None = None  # (adapter) -> source with async start/stop
    platform_registry: Any | None = None                   # unihome.platforms.PlatformRegistry
# ---- options -----------------------------------------------------------------

class StackOptionsError(ValueError):
    pass
def normalize_options(options: Mapping[str, Any] | None) -> tuple[dict[str, Any], list[str]]:
    """Fill defaults, validate types. Returns (options, warnings). Unknown keys only warn."""
    src = dict(options or {})
    warnings: list[str] = []
    out: dict[str, Any] = {k: (dict(v) if isinstance(v, dict) else list(v) if isinstance(v, list) else v)
                           for k, v in DEFAULT_OPTIONS.items()}
    for key, val in src.items():
        if key not in DEFAULT_OPTIONS:
            warnings.append(f"unknown option {key!r} ignored")
            continue
        default = DEFAULT_OPTIONS[key]
        if isinstance(default, dict):
            if not isinstance(val, Mapping):
                raise StackOptionsError(f"{key} must be a mapping")
            out[key] = {**default, **val}
        elif isinstance(default, list):
            if not isinstance(val, list):
                raise StackOptionsError(f"{key} must be a list")
            out[key] = list(val)
        else:
            if isinstance(val, bool) or not isinstance(val, (int, float)) or val <= 0:
                raise StackOptionsError(f"{key} must be a positive number")
            out[key] = float(val)
    tr: dict[TransportKind, dict[str, Any]] = {}
    for name, body in out["transports"].items():
        try:
            kind = TransportKind(str(name))
        except ValueError:
            raise StackOptionsError(f"unknown transport {name!r}") from None
        if not isinstance(body, Mapping):
            raise StackOptionsError(f"transports.{name} must be a mapping")
        enabled = body.get("enabled")
        if enabled is not None and not isinstance(enabled, bool):
            raise StackOptionsError(f"transports.{name}.enabled must be true, false or null")
        prio = body.get("priority", DEFAULT_PRIORITY[kind])
        if isinstance(prio, bool) or not isinstance(prio, int):
            raise StackOptionsError(f"transports.{name}.priority must be an integer")
        topts = body.get("options") or {}
        if not isinstance(topts, Mapping):
            raise StackOptionsError(f"transports.{name}.options must be a mapping")
        tr[kind] = {"enabled": enabled, "priority": prio, "options": dict(topts)}
    out["transports"] = tr
    return out, warnings
def _device_from_dict(d: Mapping[str, Any]) -> DeviceInfo:
    if not d.get("did") or not d.get("ip") or not d.get("token"):
        raise StackOptionsError("each miio_devices entry needs did, ip and token")
    return DeviceInfo(did=str(d["did"]), model=str(d.get("model", "")), name=str(d.get("name", "")),
                      ip=str(d["ip"]), token=str(d["token"]), protocol="wifi",
                      extra={k: v for k, v in d.items() if k not in ("did", "ip", "token", "model", "name")})
# ---- stack -------------------------------------------------------------------

def _is_loopback_host(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False
def _should_drop_18883(host: str, h18883_name: str, other_ports: set[int]) -> bool:
    """Drop a 18883 hub entry when another port on the same host is preferred."""
    if 8883 in other_ports:
        return True
    non_18883 = [p for p in other_ports if p != 18883]
    if not non_18883:
        return False
    if not _is_loopback_host(host):
        return True
    return h18883_name in (host, f"{host}:18883", "")
def _dedup_endpoints(entries: Iterable[tuple[_T, str, int | None, str]]) -> list[_T]:
    """Deduplicate ``(item, host, port, name)`` endpoints, preferring non-18883 ports per host."""
    items: list[tuple[_T, str, int | None, str]] = []
    seen_hp: set[tuple[str, int | None]] = set()
    ports_by_host: dict[str, set[int]] = {}
    for item, host, port, name in entries:
        if not host:
            continue
        key = (host, port)
        if key in seen_hp:
            continue
        seen_hp.add(key)
        items.append((item, host, port, name))
        if port is not None:
            ports_by_host.setdefault(host, set()).add(port)
    return [
        item
        for item, host, port, name in items
        if not (
            port == 18883
            and _should_drop_18883(host, name, ports_by_host.get(host, set()))
        )
    ]
def _dedup_central_hubs(hubs: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Deduplicate central hubs, preferring mDNS ports (e.g. 8883) over manual 18883 per host."""
    entries: list[tuple[dict[str, Any], str, int | None, str]] = []
    for raw in hubs:
        if not isinstance(raw, Mapping):
            continue
        host = str(raw.get("host") or "").strip()
        if not host:
            continue
        h = dict(raw)
        h["host"] = host
        raw_port = h.get("port")
        port = int(raw_port) if raw_port is not None else None
        entries.append((h, host, port, str(h.get("name") or "")))
    return _dedup_endpoints(entries)
def _dedup_service_records(records: Iterable[ServiceRecord]) -> list[ServiceRecord]:
    return _dedup_endpoints(
        (r, str(r.host or "").strip(), int(r.port), str(r.name or ""))
        for r in records
    )
def _iter_spec_props_with_siid(spec: Any):
    """Yield `(siid, prop)` pairs from any supported Spec shape."""
    iter_props = getattr(spec, "iter_props", None)
    if callable(iter_props):
        for prop in iter_props():
            siid = getattr(prop, "siid", None)
            if siid is not None:
                yield int(siid), prop
        return
    iter_properties = getattr(spec, "iter_properties", None)
    if callable(iter_properties):
        for siid, prop in iter_properties():
            yield int(siid), prop
        return
    raw_svcs = getattr(spec, "services", None)
    svcs = raw_svcs.values() if isinstance(raw_svcs, Mapping) else (raw_svcs or ())
    for svc in svcs:
        siid = getattr(svc, "siid", None)
        if siid is None:
            siid = getattr(svc, "iid", None)
        if siid is None:
            continue
        raw_props = getattr(svc, "properties", None)
        props = raw_props.values() if isinstance(raw_props, Mapping) else (raw_props or ())
        for prop in props:
            yield int(siid), prop
def _format_map_from_spec(spec: Any) -> dict[tuple[int, int], str]:
    formats: dict[tuple[int, int], str] = {}
    for siid, prop in _iter_spec_props_with_siid(spec):
        piid = getattr(prop, "piid", None)
        if piid is None:
            piid = getattr(prop, "iid", None)
        fmt = getattr(prop, "format", None)
        if piid is not None and fmt:
            formats[(siid, int(piid))] = str(fmt)
    return formats
def _range_map_from_spec(spec: Any) -> dict[tuple[int, int], tuple[float, float]]:
    ranges: dict[tuple[int, int], tuple[float, float]] = {}
    for siid, prop in _iter_spec_props_with_siid(spec):
        piid = getattr(prop, "piid", None)
        if piid is None:
            piid = getattr(prop, "iid", None)
        vr = getattr(prop, "value_range", None)
        if piid is None or vr is None:
            continue
        if isinstance(vr, (tuple, list)) and len(vr) >= 2:
            lo, hi = float(vr[0]), float(vr[1])
        else:
            lo_raw = getattr(vr, "min", None)
            hi_raw = getattr(vr, "max", None)
            if lo_raw is None or hi_raw is None:
                continue
            lo, hi = float(lo_raw), float(hi_raw)
        if hi > lo:
            ranges[(siid, int(piid))] = (lo, hi)
    return ranges
def _apply_spec_to_mesh_device(
    state: Any,
    mdev: Any,
    mnode_map: Any,
    formats: dict[tuple[int, int], str],
    ranges: dict[tuple[int, int], tuple[float, float]],
) -> None:
    """Propagate spec formats and ranges onto Mesh state and heal stale `uint8` 824E rules."""
    if formats:
        mdev.formats.update(formats)
    mdev_ranges = getattr(mdev, "prop_ranges", None)
    if ranges and isinstance(mdev_ranges, dict):
        mdev_ranges.update(ranges)
    if isinstance(mnode_map, dict) and mdev.pri_address in mnode_map:
        mnode = mnode_map[mdev.pri_address]
        if formats:
            mnode.formats.update(formats)
        mnode_ranges = getattr(mnode, "prop_ranges", None)
        if ranges and isinstance(mnode_ranges, dict):
            mnode_ranges.update(ranges)
    r_bri = mdev.learned_rules.get((2, 2))
    if r_bri is not None and r_bri.notify.upper() == "824E" and r_bri.fmt == "uint8":
        from unihome.ble.mesh import sig_lightness_uses_raw_u16

        if sig_lightness_uses_raw_u16(mdev.formats, mdev_ranges, (2, 2)):
            from unihome.transports.esphome_mesh.state import MeshRule

            state.record_learned_rule(
                mdev.did,
                MeshRule(siid=2, piid=2, fmt="uint16", index=r_bri.index, notify=r_bri.notify),
            )


class Stack:
    """Running (or startable) UniHome stack. Create with :func:`build_stack`."""
    def __init__(self, *, options: dict[str, Any], bus: EventBus, providers: Providers, parts: StackParts) -> None:
        self.options = options
        self.bus = bus
        self.providers = providers
        self.parts = parts
        self.transports: list[Any] = []
        self.status: dict[TransportKind, TransportStatus] = {}
        self.warnings: list[str] = []
        self.router: Any = None
        self.hub: Any = None
        self.ble: Any = None
        self.ble_source: Any = None
        self.mesh_pool: Any = None
        self.started = False
        self.instance_priority: dict[int, int] = {}   # id(transport) -> priority, per instance
        self.platforms: list[dict[str, Any]] = []      # transports built from options["platforms"]
        self._lock = asyncio.Lock()
        self._spec_unsub: Callable[[], None] | None = None
        self._built_keys: dict[TransportKind, set[str]] = {}
    async def _preload_modules(self, kinds: Iterable[TransportKind] = (), *, extra: Iterable[str] = ()) -> None:
        needed: list[str] = []
        seen: set[str] = set()
        for kind in kinds:
            if kind in self.parts.factories:
                continue
            if (self.options.get("transports") or {}).get(kind, {}).get("enabled") is False:
                continue
            mod = TRANSPORT_MODULES.get(kind)
            if mod and mod not in sys.modules and mod not in seen:
                seen.add(mod)
                needed.append(mod)
        for mod in extra:
            if mod and mod not in sys.modules and mod not in seen:
                seen.add(mod)
                needed.append(mod)
        if needed:
            await asyncio.to_thread(_preload_modules_sync, needed)
    async def _build_all(self, *, only_new: bool) -> list[Any]:
        kinds = [kind for kind in TransportKind if kind is not TransportKind.BLE]
        await self._preload_modules(kinds)
        batches = await asyncio.gather(*(self._build_transport(kind, only_new=only_new) for kind in kinds))
        return [tr for batch in batches for tr in batch]

    def _on_hub_spec(self, did: str, spec: Any) -> None:
        """Backfill resolved MIoT URNs onto seeded ``gateway_root`` devices and populate Mesh formats."""
        urn = getattr(spec, "type", "")
        formats = _format_map_from_spec(spec)
        ranges = _range_map_from_spec(spec)
        if not urn and not formats and not ranges and spec is None:
            return
        from unihome.core.device_classify import is_mains_mesh_spec, spec_has_battery

        has_bat = spec_has_battery(spec)
        for t in self.transports:
            if t.kind is TransportKind.GATEWAY_ROOT and urn:
                bridge = getattr(t, "bridge", None)
                dev = bridge.devices.get(did) if bridge is not None else None
                if dev is not None and not dev.urn:
                    dev.urn = urn
            elif t.kind is TransportKind.ESPHOME_MESH:
                state = getattr(t, "state", None)
                mdev = state.devices.get(did) if state is not None else None
                if mdev is not None:
                    if formats or ranges:
                        _apply_spec_to_mesh_device(
                            state,
                            mdev,
                            getattr(self.ble, "_mesh_nodes", None),
                            formats,
                            ranges,
                        )
                    topo_fn = getattr(t, "set_device_power_topology", None)
                    if callable(topo_fn):
                        if is_mains_mesh_spec(spec, getattr(mdev, "model", "")):
                            topo_fn(did, mains_powered=True)
                        elif has_bat:
                            topo_fn(did, mains_powered=False)
    def _is_device_fresh_online_elsewhere(self, did: str, *, max_age_s: float = 45.0) -> bool:
        """Return True when another connected local transport confirmed *did* within *max_age_s*."""
        if not did:
            return False
        now = time.monotonic()
        for t in self.transports:
            if t.kind not in (
                TransportKind.CENTRAL_MIPS,
                TransportKind.XIAOMIHUB,
                TransportKind.GATEWAY_ROOT,
                TransportKind.MIIO_LAN,
            ):
                continue
            if not getattr(t, "connected", False):
                continue
            confirmed = getattr(t, "_confirmed_online_dids", None)
            if isinstance(confirmed, Mapping):
                ts = confirmed.get(did)
                if ts is not None and (now - float(ts)) < max_age_s:
                    return True
            if t.kind in (
                TransportKind.CENTRAL_MIPS,
                TransportKind.XIAOMIHUB,
                TransportKind.GATEWAY_ROOT,
            ):
                has_push = getattr(t, "has_push", None)
                if callable(has_push) and has_push(did):
                    info = self.hub.device(did)
                    if info is not None and info.online is True:
                        return True
        return False
    def _wire_esphome_mesh_fresh_checker(self, t: Any) -> None:
        if getattr(t, "_fresh_online_checker", None) is not None:
            return
        setter = getattr(t, "set_fresh_online_checker", None)
        if callable(setter):
            setter(self._is_device_fresh_online_elsewhere)
    def _backfill_esphome_mesh_formats(self, t: Any) -> None:
        """Populate ``formats`` and ranges on ``ESPHOME_MESH`` state and BLE nodes from resolved hub specs."""
        spec_for = getattr(self.hub, "spec_for", None)
        if not callable(spec_for):
            return
        state = getattr(t, "state", None)
        devices = getattr(state, "devices", None)
        if not isinstance(devices, dict):
            return
        from unihome.core.device_classify import is_mains_mesh_spec, spec_has_battery

        mnode = getattr(self.ble, "_mesh_nodes", None)
        topo_fn = getattr(t, "set_device_power_topology", None)
        for did, mdev in devices.items():
            spec = spec_for(did)
            if spec is None:
                continue
            formats = _format_map_from_spec(spec)
            ranges = _range_map_from_spec(spec)
            if formats or ranges:
                _apply_spec_to_mesh_device(state, mdev, mnode, formats, ranges)
            if callable(topo_fn):
                if is_mains_mesh_spec(spec, getattr(mdev, "model", "")):
                    topo_fn(did, mains_powered=True)
                elif spec_has_battery(spec):
                    topo_fn(did, mains_powered=False)
    # -- detection --------------------------------------------------------
    async def _probe(self, host: str, port: int) -> bool:
        fn = self.providers.probe or tcp_probe
        return bool(await fn(host, port, float(self.options["probe_timeout"])))
    async def _probe_cloud_central_hubs(self, raw_devs: Iterable[Any]) -> list[ServiceRecord]:
        """Fallback when mDNS multicast is unavailable (e.g. Docker bridge / cross-VLAN):
        probe candidate Xiaomi Central Hub / Router LAN IPs from the cloud device list."""
        cands: list[tuple[str, str]] = []
        seen_ips: set[str] = set()
        for raw in raw_devs:
            d = raw if isinstance(raw, DeviceInfo) else _device_from_dict(raw) if isinstance(raw, Mapping) else None
            if d is None or not d.ip or d.ip in seen_ips:
                continue
            m = (d.model or "").lower()
            if m.startswith(("xiaomi.gateway.", "xiaomi.router.")) or m in ("lumi.gateway.mgl001", "lumi.gateway.mcn001"):
                seen_ips.add(d.ip)
                cands.append((d.ip, d.name or d.did or d.ip))
        if not cands:
            return []

        async def _check(ip: str, label: str) -> ServiceRecord | None:
            for port in (8883, 18883):
                try:
                    if await self._probe(ip, port):
                        return ServiceRecord(name=label, host=ip, port=port)
                except Exception:
                    continue
            return None

        res = await asyncio.gather(*(_check(ip, label) for ip, label in cands))
        return [r for r in res if r is not None]
    async def _detect(self, kind: TransportKind) -> tuple[bool, str, dict[str, Any], list[DeviceInfo]]:
        """Return (source_found, reason, extra transport options, devices). Read-only."""
        p, o = self.providers, self.options
        if kind is TransportKind.MIIO_LAN:
            devs: dict[str, DeviceInfo] = {}
            subs: list[DeviceInfo] = []
            if p.tokens is not None:
                fresh, subs = await _collect_miio_lan_devices(p.tokens.devices() or ())
                for d in fresh:
                    devs[d.did] = d
            for raw in o["miio_devices"]:
                d = _device_from_dict(raw)
                devs[d.did] = d
            if devs:
                extra = {"subdevices": subs} if subs else {}
                return True, f"{len(devs)} device(s) with ip and token", extra, list(devs.values())
            return False, "no device with ip and token known", {}, []
        if kind in (TransportKind.CLOUD_HTTP, TransportKind.CLOUD_MQTT):
            session = p.tokens.cloud() if p.tokens is not None else None
            if session:
                return True, "cloud login present", {"session": session}, []
            return False, "not logged in to the cloud", {}, []
        if kind is TransportKind.XIAOMIHUB:
            # Prefer UniHome Link (UDS socket, then link TCP); only probe legacy MQTT when opted in.
            host = str(o["xiaomihub"].get("host") or DEFAULT_XIAOMIHUB_HOST)
            port = int(o["xiaomihub"].get("port") or DEFAULT_XIAOMIHUB_PORT)
            found_on = {"host": host, "port": port}
            topts = o["transports"].get(kind, {}).get("options", {})
            link_on = topts.get("link", True) is not False and topts.get("link_enabled", True) is not False
            if link_on:
                present = p.socket_present
                for path in topts.get("link_socket_paths") or DEFAULT_LINK_SOCKETS:
                    ok = present(str(path)) if present is not None else await asyncio.to_thread(_unix_socket_present, str(path))
                    if ok:
                        return True, f"link socket {path}", found_on, []
                lport = int(topts.get("link_tcp_port") or DEFAULT_LINK_TCP_PORT)
                if await self._probe(host, lport):
                    return True, f"link port open on {host}:{lport}", found_on, []
            if (not link_on or bool(topts.get("link_mqtt_fallback"))) and await self._probe(host, port):
                return True, f"MQTT port open on {host}:{port}", found_on, []
            return False, f"no xiaomihub link listening on {host}", {}, []
        if kind is TransportKind.CENTRAL_MIPS:
            st = self.status.get(kind)
            if st is not None:
                st.extra_hubs = []
            topts = o["transports"].get(kind, {}).get("options", {})
            ssh = topts.get("ssh")
            if isinstance(ssh, Mapping) and ssh.get("enabled") and ssh.get("host"):
                found_hubs: list[dict[str, Any]] = []
                if p.zeroconf is not None:
                    try:
                        found = await p.zeroconf.browse(CENTRAL_SERVICE, float(o["browse_timeout"]))
                        found_hubs = _dedup_central_hubs(
                            {"name": r.name, "host": r.host, "port": r.port} for r in found
                        )
                    except Exception:
                        found_hubs = []
                if not found_hubs:
                    found_hubs = [{"name": str(ssh["host"]), "host": str(ssh["host"]), "port": 18883}]
                return True, f"SSH fast-link configured ({ssh['host']})", {"hubs": found_hubs}, []
            found: list[Any] = []
            zc_err: Exception | None = None
            if p.zeroconf is not None:
                try:
                    found = list(await p.zeroconf.browse(CENTRAL_SERVICE, float(o["browse_timeout"])))
                except Exception as exc:
                    zc_err = exc
            if not found and p.tokens is not None:
                found = await self._probe_cloud_central_hubs(p.tokens.devices() or ())
            found = _dedup_service_records(found)
            if not found:
                if p.zeroconf is None and p.tokens is None:
                    return False, "no zeroconf browser provided", {}, []
                if zc_err is not None:
                    return False, f"zeroconf browse failed: {type(zc_err).__name__}", {}, []
                return False, "no central hub announced on the network", {}, []
            hubs = [{"name": r.name, "host": r.host, "port": r.port} for r in found]
            if p.cert is None or p.cert.central_cert() is None:
                if st is None:
                    st = self.status.setdefault(kind, TransportStatus(kind))
                st.extra_hubs = hubs
                return False, "central hub found, client certificate missing (cloud login needed)", {}, []
            return True, f"{len(hubs)} central hub(s) found", {"hubs": hubs}, []
        if kind is TransportKind.GATEWAY_ROOT:
            gws = [g for g in o["gateways"] if isinstance(g, Mapping) and g.get("host")]
            if gws:
                return True, f"{len(gws)} rooted gateway(s) configured", {"gateways": gws}, []
            return False, "no rooted gateway configured (use the root wizard)", {}, []
        if kind is TransportKind.ESPHOME_MESH:
            topts = o["transports"].get(kind, {}).get("options", {})
            proxies = [p for p in (topts.get("proxies") or ()) if isinstance(p, Mapping) and p.get("host")]
            has_cloud_keys = False
            if p.tokens is not None:
                mesh_fn = getattr(p.tokens, "ble_mesh_keys", None)
                if callable(mesh_fn):
                    with contextlib.suppress(Exception):
                        has_cloud_keys = bool(mesh_fn())
            allow_mgr = bool(topts.get("allow_shared_manager"))
            if ((proxies or allow_mgr) and has_cloud_keys) or (topts.get("net_key") and topts.get("app_key")):
                extra_mesh: dict[str, Any] = {"proxies": proxies}
                if self.ble is not None:
                    extra_mesh["adapter"] = self.ble
                msg = (
                    f"{len(proxies)} ESPHome Mesh proxy/proxies configured"
                    if proxies
                    else "ESPHome shared BLE Mesh manager enabled"
                )
                return True, msg, extra_mesh, []
            return False, "no ESPHome Mesh proxies or keys configured", {}, []
        return False, "unsupported kind", {}, []
    async def _build_transport(self, kind: TransportKind, *, only_new: bool) -> list[Any]:
        """Build every instance of ``kind`` whose source was found (one per rooted gateway)."""
        cfg = self.options["transports"].get(kind, {})
        st = self.status.get(kind) or TransportStatus(kind)
        self.status[kind] = st
        st.priority = cfg.get("priority", DEFAULT_PRIORITY[kind])
        explicit = cfg.get("enabled")
        if explicit is False:
            st.enabled, st.source, st.reason, st.error = False, "config", "switched off", ""
            return []
        if only_new and st.enabled and not st.error and kind not in (
            TransportKind.GATEWAY_ROOT,
            TransportKind.CENTRAL_MIPS,
        ):
            return []
        found, reason, extra, devices = await self._detect(kind)
        if explicit is None and not found:
            st.enabled, st.source, st.reason, st.error = False, "none", reason, ""
            return []
        base = {**cfg.get("options", {}), **extra}
        if kind is TransportKind.GATEWAY_ROOT and base.get("gateways"):
            shared = {k: v for k, v in base.items() if k != "gateways"}
            # Expose each gateway both as flat keys and under ``gateways: [gw]`` for factory compatibility.
            instances = [{**shared, **dict(gw), "gateways": [dict(gw)]} for gw in base["gateways"]]
        elif kind is TransportKind.CENTRAL_MIPS and base.get("hubs") and not base.get("host") and not base.get("ssh"):
            deduped = _dedup_central_hubs(base["hubs"])
            if len(deduped) > 1:
                # Build one central-hub transport per hub so multi-hub devices fail over per request.
                shared = {k: v for k, v in base.items() if k != "hubs"}
                instances = [{**shared, "hubs": [dict(h)], "host": h.get("host"), "port": h.get("port")}
                             for h in deduped]
            else:
                instances = [{**base, "hubs": deduped}] if deduped else [base]
        else:
            instances = [base]
        factory = self.parts.factories.get(kind, default_factory)
        seen = self._built_keys.setdefault(kind, set())
        if only_new and seen:
            instances = [t for t in instances if _instance_key(kind, t) not in seen]
            if not instances:
                return []
        built: list[Any] = []
        errors: list[str] = []
        unavailable: FactoryUnavailable | None = None
        for topts in instances:
            key = _instance_key(kind, topts)
            if kind is TransportKind.ESPHOME_MESH and self.ble is not None:
                topts = {**topts, "adapter": self.ble}
            providers = self._central_providers(topts) if kind is TransportKind.CENTRAL_MIPS else self.providers
            prio = topts.pop("priority", None) if kind is TransportKind.GATEWAY_ROOT else None
            ctx = BuildContext(kind, self.bus, topts, providers, devices)
            try:
                transport = await _maybe_await(factory(ctx))
            except FactoryUnavailable as exc:
                unavailable = exc
                continue
            except Exception as exc:   # one broken transport must not stop the others
                _LOG.warning("transport %s could not be built: %s", kind.value, type(exc).__name__)
                errors.append(f"{type(exc).__name__}: {exc}")
                continue
            seen.add(key)
            if isinstance(prio, int) and not isinstance(prio, bool):
                self.instance_priority[id(transport)] = prio
            built.append(transport)
        if only_new and not built and seen:
            if errors:
                st.error = "; ".join(errors)
            return []
        if built:
            st.enabled, st.source, st.reason = True, ("config" if explicit else "auto"), reason
            st.error = "; ".join(errors)
        elif errors:
            st.enabled, st.source, st.reason, st.error = False, "none", reason, "; ".join(errors)
        elif isinstance(unavailable, SourceUnavailable):
            st.enabled, st.source, st.reason, st.error = False, "none", str(unavailable), ""
        else:
            st.enabled, st.source, st.reason = False, "none", "transport module not installed"
            st.error = str(unavailable or "")
        return built
    def _central_providers(self, topts: Mapping[str, Any]) -> Providers:
        """Providers whose ``cert`` adds the hub CA: options, stored pin, or TOFU pin."""
        try:
            from unihome.account_providers import PinningCertProvider
        except ImportError:
            return self.providers
        central = self.options["central"]
        pins = central.setdefault("pins", {})
        ca = topts.get("ca_pem") or central.get("ca_pem") or None
        user_persist = self.providers.persist

        def persist(key: str, value: Any) -> Any:
            if isinstance(value, Mapping):
                if central.get("pins") is not value:
                    pins.clear()
                    pins.update(value)
                central["pins"] = pins
            return user_persist(key, dict(pins)) if user_persist is not None else None

        hubs = topts.get("hubs") or (
            [{"name": topts.get("name"), "host": topts["host"], "port": topts.get("port")}]
            if topts.get("host")
            else []
        )
        cert = PinningCertProvider(self.providers.cert, hubs=hubs,
            ca_pem=ca, pins=pins, persist=persist, fetch=self.providers.tls_fetch,
            root_paths=central.get("root_ca_paths") or getattr(self.providers, "root_ca_paths", ()) or ())
        return dataclasses.replace(self.providers, cert=cert)
    async def apply_account(self, snapshot: Any, session: Mapping[str, Any] | None = None) -> list[TransportKind]:
        """A cloud account sync finished: refresh tokens / cert / BLE keys and add new transports."""
        async with self._lock:
            upd = getattr(self.providers.tokens, "update", None)
            if callable(upd):
                upd(snapshot, session)
            eff_session = (
                session
                if isinstance(session, Mapping)
                else (
                    self.providers.tokens.cloud()
                    if self.providers.tokens is not None and callable(getattr(self.providers.tokens, "cloud", None))
                    else None
                )
            )
            new_oauth = eff_session.get("oauth") if isinstance(eff_session, Mapping) else None
            tokens = self.providers.tokens
            cloud_devs = list(tokens.devices() or ()) if tokens is not None else []
            for t in self.transports:
                if t.kind is TransportKind.CLOUD_HTTP and cloud_devs and callable(getattr(t, "sync_account_devices", None)):
                    t.sync_account_devices(cloud_devs)
                if t.kind is TransportKind.CLOUD_MQTT and callable(getattr(t, "update_oauth", None)):
                    await t.update_oauth(new_oauth)
                    if new_oauth is not None and self.started and getattr(t, "_stopped", False):
                        await t.start()
                    if new_oauth is not None and cloud_devs and callable(getattr(t, "sync_cloud_devices", None)):
                        await t.sync_cloud_devices(cloud_devs)
            if self.started:
                self._seed_devices()
            # running miio LAN transports learn new tokens / ips in place
            if tokens is not None:
                miio_transports = [
                    t for t in self.transports
                    if t.kind is TransportKind.MIIO_LAN and callable(getattr(t, "add_device", None))
                ]
                if miio_transports and cloud_devs:
                    fresh, subs = await _collect_miio_lan_devices(cloud_devs)
                    for t in miio_transports:
                        add = t.add_device
                        for d in fresh:
                            add(d)
                        add_sub = getattr(t, "add_subdevice", None)
                        if callable(add_sub):
                            for s in subs:
                                add_sub(s)
                for t in self.transports:
                    if t.kind is TransportKind.GATEWAY_ROOT:
                        add_many = getattr(t, "add_devices", None)
                        cfg = getattr(t, "config", None)
                        if callable(add_many) and cfg is not None:
                            from unihome.transports.gateway_root import _resolve_gateway_seed

                            gw_did, seeded = _resolve_gateway_seed(
                                {"host": getattr(cfg, "host", ""), "gateway_did": getattr(cfg, "gateway_did", "")},
                                self.providers,
                            )
                            if seeded or gw_did:
                                add_many(seeded, gateway_did=gw_did)
            if self.ble is not None and hasattr(self.ble, "forget_cache"):
                self.ble.forget_cache()
            for t in self.transports:
                if t.kind is TransportKind.ESPHOME_MESH:
                    sync_fn = getattr(t, "sync_keys", None)
                    if callable(sync_fn):
                        with contextlib.suppress(Exception):
                            sync_fn()
                    self._backfill_esphome_mesh_formats(t)
            return await self._rescan_locked()
    # -- lifecycle --------------------------------------------------------
    def _needs_ble_templates_preload(self) -> bool:
        if self.ble_source is not None or any(t.kind is TransportKind.ESPHOME_MESH for t in self.transports):
            return True
        if self.providers.tokens is not None:
            with contextlib.suppress(Exception):
                for d in self.providers.tokens.devices() or ():
                    did = str(getattr(d, "did", "") or "")
                    proto = str(getattr(d, "protocol", "") or "").strip().lower()
                    if did.startswith("blt.") or proto in ("ble", "bt", "mesh", "ble_mesh"):
                        return True
        return False
    async def start(self) -> None:
        async with self._lock:
            if self.started:
                return
            self.started = True
            try:
                if self._needs_ble_templates_preload():
                    from unihome.core.customizes.remote_catalog import (
                        _load_bundled_ble_templates_cached,
                        load_bundled_ble_templates,
                    )

                    if _load_bundled_ble_templates_cached.cache_info().currsize == 0:
                        await asyncio.to_thread(load_bundled_ble_templates)
                if self.hub is not None:
                    await _maybe_await(self.hub.start())     # subscribe before transports publish devices
                    on_spec = getattr(self.hub, "on_spec", None)
                    if callable(on_spec) and self._spec_unsub is None:
                        self._spec_unsub = on_spec(self._on_hub_spec)
                    self._seed_devices()
                if self.router is not None:
                    await _maybe_await(self.router.start())
                for t in self.transports:
                    if t.kind is TransportKind.ESPHOME_MESH:
                        self._wire_esphome_mesh_fresh_checker(t)
                        self._backfill_esphome_mesh_formats(t)
                if self.ble_source is not None:
                    try:
                        await _maybe_await(self.ble_source.start())
                    except Exception as exc:
                        self.warnings.append(f"local BLE radio not started: {type(exc).__name__}")
                        _LOG.info("local BLE radio not started: %s", type(exc).__name__)
                        self.ble_source = None
                if self.mesh_pool is not None:
                    recheck = getattr(self.mesh_pool, "recheck_nearby_network_matches", None)
                    if callable(recheck):
                        recheck()
                    if getattr(self.mesh_pool, "_candidates", None) and not getattr(
                        self.mesh_pool, "has_active_gatt", False
                    ):
                        wake = getattr(self.mesh_pool, "_gatt_wake", None)
                        if wake is not None:
                            wake.set()
            except BaseException:
                await self._stop_locked()
                raise
    def _seed_devices(self) -> None:
        """Known devices (name, room, parent) from the token provider, before any transport speaks.

        Merged with no source, so every transport report outranks it. Tokens stay in DeviceInfo
        only (never logged)."""
        merge = getattr(self.hub, "merge_devices", None)
        if self.providers.tokens is None or not callable(merge):
            return
        try:
            devices = list(self.providers.tokens.devices() or ())
        except Exception as exc:
            self.warnings.append(f"token provider failed: {type(exc).__name__}")
            return
        if devices:
            merge(None, devices)
    async def _stop_locked(self) -> None:
        if not self.started:
            return
        self.started = False
        if self._spec_unsub is not None:
            with contextlib.suppress(Exception):
                self._spec_unsub()
            self._spec_unsub = None
        for name, obj in (("ble_source", self.ble_source), ("router", self.router), ("hub", self.hub)):
            if obj is None:
                continue
            try:
                await _maybe_await(obj.stop())
            except Exception:
                _LOG.exception("stopping %s failed", name)
    async def stop(self) -> None:
        async with self._lock:
            await self._stop_locked()
    async def rescan(self) -> list[TransportKind]:
        """Re-run detection (e.g. after a cloud login) and add newly available transports.

        Already running transports are left alone; switching one off needs a rebuild of the stack.
        """
        async with self._lock:
            return await self._rescan_locked()
    async def _rescan_locked(self) -> list[TransportKind]:
        added: list[TransportKind] = []
        new = await self._build_all(only_new=True)
        for t in new:
            self.transports.append(t)
            if t.kind is TransportKind.ESPHOME_MESH:
                self._wire_esphome_mesh_fresh_checker(t)
                if self.mesh_pool is None:
                    self.mesh_pool = getattr(t, "pool", None)
                if self.ble is None:
                    self.ble = getattr(t, "adapter", None)
                elif getattr(t, "adapter", None) is not self.ble:
                    if callable(getattr(t, "set_adapter", None)):
                        t.set_adapter(self.ble)
                    elif hasattr(t, "pool"):
                        t.adapter = self.ble
                        t.pool.adapter = self.ble
            if self.router is not None:
                prio = self.instance_priority.get(id(t))
                if prio is None:
                    self.router.add_transport(t)
                else:
                    self.router.add_transport(t, priority=prio)
                if self.started:
                    try:
                        await t.start()
                    except Exception as exc:   # keep it, like router.start does
                        _LOG.warning("transport %s failed to start: %s", t.kind.value,
                                     type(exc).__name__)
                        self.warnings.append(f"{t.kind.value} failed to start: {type(exc).__name__}")
            if t.kind is TransportKind.ESPHOME_MESH and self.started:
                sync_adapter_fn = getattr(t, "_sync_mesh_to_adapter", None)
                if callable(sync_adapter_fn):
                    sync_adapter_fn()
                self._backfill_esphome_mesh_formats(t)
            added.append(t.kind)
        if self.ble is not None and hasattr(self.ble, "forget_cache"):
            self.ble.forget_cache()
        if TransportKind.ESPHOME_MESH in added:
            from unihome.core.customizes.remote_catalog import (
                _load_bundled_ble_templates_cached,
                load_bundled_ble_templates,
            )

            if _load_bundled_ble_templates_cached.cache_info().currsize == 0:
                await asyncio.to_thread(load_bundled_ble_templates)
            replay_fn = getattr(self.ble_source, "replay_mesh_proxies", None) if self.ble_source is not None else None
            if callable(replay_fn):
                replay_fn()
            if self.mesh_pool is not None:
                recheck = getattr(self.mesh_pool, "recheck_nearby_network_matches", None)
                if callable(recheck):
                    recheck()
                if getattr(self.mesh_pool, "_candidates", None) and not getattr(
                    self.mesh_pool, "has_active_gatt", False
                ):
                    wake = getattr(self.mesh_pool, "_gatt_wake", None)
                    if wake is not None:
                        wake.set()
        _link_gateway_peers(self.transports)
        return added
    # -- introspection ----------------------------------------------------
    def status_rows(self) -> list[dict[str, Any]]:
        return [self.status[k].as_dict() for k in TransportKind if k in self.status]
    def snapshot(self) -> dict[str, Any]:
        """JSON-able state for status panels: per-transport decision, health, router latency."""
        health: dict[str, dict[str, Any]] = {}
        instances: dict[str, list[dict[str, Any]]] = {}
        for t in self.transports:
            h = getattr(t, "health", None)
            if h is not None:
                item = {
                    "connected": h.connected,
                    "rtt_ms_ewma": h.rtt_ms_ewma,
                    "errors": h.errors,
                    "last_error": h.last_error,
                    "last_error_type": getattr(h, "last_error_type", ""),
                }
                kv = t.kind.value
                instances.setdefault(kv, []).append(item)
                prev = health.get(kv)
                if prev is None:
                    health[kv] = dict(item)
                else:
                    prev["connected"] = prev["connected"] or item["connected"]
                    rtts = [r for r in (prev["rtt_ms_ewma"], item["rtt_ms_ewma"]) if r is not None]
                    prev["rtt_ms_ewma"] = min(rtts) if rtts else None
                    prev["errors"] += item["errors"]
                    if not prev["last_error"] and item["last_error"]:
                        prev["last_error"] = item["last_error"]
                        prev["last_error_type"] = item["last_error_type"]
        rows = []
        for row in self.status_rows():
            k = row["kind"]
            merged_row = {**row, **health.get(k, {})}
            if len(instances.get(k, ())) > 1:
                merged_row["instances"] = instances[k]
            rows.append(merged_row)
        snap: dict[str, Any] = {"transports": rows, "warnings": list(self.warnings), "started": self.started,
                                "platforms": [dict(p) for p in self.platforms]}
        fn = getattr(self.router, "snapshot", None)
        if callable(fn):
            with contextlib.suppress(Exception):
                snap["router"] = fn()
        if self.ble is not None and hasattr(self.ble, "stats"):
            snap["ble"] = dict(self.ble.stats)
        return snap


# ---- default collaborators (lazy imports) -----------------------------------

def _router_default(transports: list[Any], bus: EventBus, router_options: dict[str, Any],
                    priorities: dict[TransportKind, int],
                    instance_priority: Mapping[int, int] | None = None) -> Any:
    mod = importlib.import_module("unihome.router")
    names = {f.name for f in dataclasses.fields(mod.RouterConfig)}
    kw = {k: v for k, v in router_options.items() if k in names and k != "priority"}
    cfg = mod.RouterConfig(**kw)
    cfg.priority = {**cfg.priority, **priorities}
    router = mod.TransportRouter([], bus, config=cfg)
    inst = instance_priority or {}
    for t in transports:
        router.add_transport(t, priority=inst.get(id(t)))
    return router


def _hub_default(bus: EventBus, router: Any, providers: Providers, hub_options: dict[str, Any]) -> Any:
    mod = importlib.import_module("unihome.core.hub")
    return mod.Hub(bus, router, spec_loader=providers.spec_loader, overrides=providers.overrides,
                   validate=bool(hub_options.get("validate", True)))


def _ble_default(bus: EventBus, providers: Providers, ble_options: dict[str, Any]) -> Any:
    mod = importlib.import_module("unihome.ble")
    return mod.BleAdapter(bus, providers.bindkeys, mod.BleSettings.from_dict(ble_options))


def _ble_source_default(adapter: Any) -> Any:
    src_mod = importlib.import_module("unihome.ble.sources")
    if sys.platform == "darwin" and src_mod.has_native_macos_ble():
        return src_mod.NativeMacosBleSource(adapter)
    return src_mod.BleakSource(adapter) if src_mod.has_bleak() else None


def _link_gateway_peers(transports: Iterable[Any]) -> None:
    """Wire sibling ``gateway_root`` transports so dual gateways share BLE Mesh standby state."""
    gws = [t for t in transports if getattr(t, "kind", None) is TransportKind.GATEWAY_ROOT]
    for gw in gws:
        fn = getattr(gw, "set_peers", None)
        if callable(fn):
            fn(gws)


async def _build_platforms_async(stack: Stack) -> list[Any]:
    popts = stack.options.get("platforms") or {}
    if not popts:
        return []
    try:
        mod = sys.modules.get("unihome.platforms") or await asyncio.to_thread(
            importlib.import_module, "unihome.platforms"
        )
        registry = stack.parts.platform_registry or await asyncio.to_thread(mod.default_registry)
        want_names = [
            pname
            for pname, pcfg in popts.items()
            if isinstance(pcfg, Mapping) and pcfg.get("enabled") is not False and pname in registry
        ]
        if want_names:
            def _materialize_platforms() -> None:
                for pname in want_names:
                    with contextlib.suppress(Exception):
                        registry.get(pname)

            await asyncio.to_thread(_materialize_platforms)
        rep = mod.build_platform_transports(registry, popts, stack.bus, stack.providers)
    except ImportError as exc:
        stack.warnings.append(f"platforms not installed: {exc}")
        return []
    out = []
    for bt in rep.transports:
        stack.instance_priority[id(bt.transport)] = bt.priority
        stack.platforms.append({"platform": bt.platform, "transport": bt.spec.name,
                                "kind": bt.spec.kind.value, "priority": bt.priority,
                                "host": str(bt.options.get("host", ""))})
        out.append(bt.transport)
    stack.warnings.extend(f"platform {m}" for m in rep.errors)
    stack.warnings.extend(f"platform {m}" for m in rep.skipped if "disabled" not in m)
    return out


async def build_stack(options: Mapping[str, Any] | None, bus: EventBus,
                      providers: Providers | None = None, *,
                      parts: StackParts | None = None) -> Stack:
    """Build (but do not start) the stack. Safe to call with ``options=None``.

    Raises :class:`StackOptionsError` for malformed options. Missing transports, a missing BLE
    adapter or a failing detection never raise; they show up in ``Stack.status`` / ``Stack.warnings``.
    """
    opts, warnings = normalize_options(options)
    parts = parts or StackParts()
    providers = providers or Providers()
    stack = Stack(options=opts, bus=bus, providers=providers, parts=parts)
    stack.warnings.extend(warnings)
    preload_extra: list[str] = ["unihome.router", "unihome.core.hub", "unihome.account_providers"]
    if opts.get("ble", {}).get("enabled", True):
        preload_extra.append("unihome.ble")
    if opts.get("platforms"):
        preload_extra.append("unihome.platforms")
    await stack._preload_modules(extra=preload_extra)

    ble_opts = dict(opts["ble"])
    if ble_opts.get("enabled", True):
        try:
            stack.ble = (parts.ble_factory or _ble_default)(bus, providers, ble_opts)
            if ble_opts.get("local_radio"):
                stack.ble_source = (parts.ble_source_factory or _ble_source_default)(stack.ble)
                if stack.ble_source is None:
                    stack.warnings.append("local_radio requested but no BLE scanner backend is available")
        except ImportError as exc:
            stack.warnings.append(f"BLE module not installed: {exc}")

    stack.transports = await stack._build_all(only_new=False)
    stack.transports.extend(await _build_platforms_async(stack))
    _link_gateway_peers(stack.transports)
    priorities = {k: s.priority for k, s in stack.status.items()}

    try:
        if parts.router_factory is None:
            stack.router = _router_default(stack.transports, bus, opts["router"], priorities,
                                           stack.instance_priority)
        else:
            stack.router = parts.router_factory(stack.transports, bus, opts["router"], priorities)
        stack.hub = (parts.hub_factory or _hub_default)(bus, stack.router, providers, opts["hub"])
    except ImportError as exc:
        raise RuntimeError(f"core/router modules are not installed: {exc}") from None

    for t in stack.transports:
        if t.kind is TransportKind.ESPHOME_MESH and hasattr(t, "pool"):
            stack.mesh_pool = t.pool
            if stack.ble is not None and getattr(t, "adapter", None) is not stack.ble:
                if callable(getattr(t, "set_adapter", None)):
                    t.set_adapter(stack.ble)
                else:
                    t.adapter = stack.ble
                    t.pool.adapter = stack.ble
                    if hasattr(t, "_sync_mesh_to_adapter"):
                        t._sync_mesh_to_adapter()
    return stack
