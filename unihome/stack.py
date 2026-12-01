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
* Other lanes are imported lazily; a missing or failing transport is reported in
  ``Stack.status`` and never prevents the others from starting.
"""
from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import importlib
import inspect
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from unihome.core.bus import EventBus
from unihome.core.types import DEFAULT_PRIORITY, DeviceInfo, TransportKind

_LOG = logging.getLogger(__name__)

CENTRAL_SERVICE = "_miot-central._tcp.local."
DEFAULT_XIAOMIHUB_HOST = "127.0.0.1"
DEFAULT_XIAOMIHUB_PORT = 1883

#: Documented defaults. A missing key means exactly this value.
DEFAULT_OPTIONS: dict[str, Any] = {
    "transports": {},        # {kind: {"enabled": bool|None, "priority": int, "options": {...}}}
    "miio_devices": [],      # [{"did","ip","token","model","name"}] added to what the token provider knows
    "xiaomihub": {"host": DEFAULT_XIAOMIHUB_HOST, "port": DEFAULT_XIAOMIHUB_PORT},
    "gateways": [],          # rooted gateways, [{"host": ...}], filled by the root wizard
    "ble": {"enabled": True, "local_radio": False},   # plus BleSettings fields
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
    try:
        _r, w = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
    except (OSError, asyncio.TimeoutError):
        return False
    w.close()
    with contextlib.suppress(Exception):
        await w.wait_closed()
    return True


@dataclass(slots=True)
class Providers:
    tokens: TokenProvider | None = None
    cert: CertProvider | None = None
    bindkeys: Any | None = None          # unihome.ble.KeyProvider
    zeroconf: ZeroconfBrowser | None = None
    probe: ProbeFn | None = None         # defaults to tcp_probe
    spec_loader: Any | None = None       # unihome.core.spec.SpecLoader
    overrides: Any | None = None         # unihome.core.entities.Overrides


# ---- status ------------------------------------------------------------------

@dataclass(slots=True)
class TransportStatus:
    kind: TransportKind
    enabled: bool = False
    source: str = "none"      # "config" (explicit), "auto" (source found) or "none"
    reason: str = ""          # why it is off / what was found; never contains secrets
    error: str = ""           # construction failure, if any
    priority: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {"kind": self.kind.value, "enabled": self.enabled, "source": self.source,
                "reason": self.reason, "error": self.error, "priority": self.priority}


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
}

_MIIO_KWARGS = {"bind_host", "timeout", "max_timeout", "retries", "retry_delay", "max_inflight", "offline_after"}


class FactoryUnavailable(RuntimeError):
    """The lane that implements this transport is not installed (yet)."""


def _import(modname: str) -> Any:
    try:
        return importlib.import_module(modname)
    except ImportError as exc:
        raise FactoryUnavailable(f"{modname} not available ({exc})") from None


class _CertAdapter:
    """Turns the sync :class:`CertProvider` into the central lane's async ``get_certs()``."""

    def __init__(self, provider: CertProvider | None, unavailable: type[Exception]) -> None:
        self._p = provider
        self._unavailable = unavailable

    async def get_certs(self) -> Any:
        bundle = self._p.central_cert() if self._p is not None else None
        if bundle is None:
            raise self._unavailable("no central-hub client certificate yet")
        return bundle


def _build_xiaomihub(ctx: BuildContext) -> Any:
    mod = _import("unihome.transports.xiaomihub")
    o = dict(ctx.options)
    host, port = o.pop("host", ""), o.pop("port", None)
    if host and host not in ("127.0.0.1", "localhost", "::1"):
        o.setdefault("host", host)
    if isinstance(port, int) and not isinstance(port, bool):
        rest = tuple(p for p in (o.get("mqtt_ports") or (1883, 18883)) if p != port)
        o["mqtt_ports"] = (port, *rest)     # the configured / detected port is tried first
    return mod.XiaomiHubTransport(ctx.bus, mod.XhubConfig.from_dict(o))


def _build_central(ctx: BuildContext) -> Any:
    mod = _import("unihome.transports.central_mips")
    o = dict(ctx.options)
    hubs = o.pop("hubs", None) or []
    if hubs and not o.get("host"):
        o["host"], o["port"] = hubs[0]["host"], hubs[0]["port"]
    cert = ctx.providers.cert
    if cert is not None and hasattr(cert, "get_certs"):
        provider = cert
    else:
        provider = _CertAdapter(cert, mod.CertsUnavailable)
    return mod.CentralMipsTransport(ctx.bus, mod.CentralMipsConfig.from_dict(o), cert_provider=provider)


def _build_cloud_http(ctx: BuildContext) -> Any:
    mod = _import("unihome.transports.cloud")
    session = ctx.options.get("session") or {}
    api = session.get("api") if isinstance(session, Mapping) else None
    if api is None:
        raise FactoryUnavailable("cloud session has no API object")
    return mod.CloudHttpTransport(ctx.bus, api)


def _build_cloud_mqtt(ctx: BuildContext) -> Any:
    mod = _import("unihome.transports.cloud")
    session = ctx.options.get("session") or {}
    oauth = session.get("oauth") if isinstance(session, Mapping) else None
    if oauth is None:
        # cloud push needs the OAuth login; a QR (legacy) login only gives the HTTP API
        raise FactoryUnavailable("cloud push needs an OAuth login")
    return mod.CloudMqttTransport(ctx.bus, oauth)


def _build_gateway_root(ctx: BuildContext) -> Any:
    mod = _import("unihome.transports.gateway_root")
    gws = ctx.options.get("gateways") or []
    gw = gws[0]
    names = {f.name for f in dataclasses.fields(mod.GatewayRootConfig)}
    kw = {k: v for k, v in gw.items() if k in names and k not in ("devices", "res_map", "subscribe_topics")}
    return mod.GatewayRootTransport(ctx.bus, mod.GatewayRootConfig(**kw))


#: Constructors for transport packages that do not (yet) expose ``create_transport``.
BUILTIN_FACTORIES: dict[TransportKind, TransportFactory] = {
    TransportKind.XIAOMIHUB: _build_xiaomihub,
    TransportKind.CENTRAL_MIPS: _build_central,
    TransportKind.CLOUD_HTTP: _build_cloud_http,
    TransportKind.CLOUD_MQTT: _build_cloud_mqtt,
    TransportKind.GATEWAY_ROOT: _build_gateway_root,
}


def default_factory(ctx: BuildContext) -> Any:
    if ctx.kind is TransportKind.MIIO_LAN:
        mod = _import("unihome.transports.miio_lan")
        kw = {k: v for k, v in ctx.options.items() if k in _MIIO_KWARGS}
        return mod.MiioLanTransport(ctx.bus, ctx.devices, **kw)
    modname = TRANSPORT_MODULES.get(ctx.kind)
    if modname is None:
        raise FactoryUnavailable(f"no transport module for {ctx.kind.value}")
    create = getattr(_import(modname), "create_transport", None)
    if callable(create):
        return create(ctx.kind, ctx.bus, ctx.options, ctx.providers)
    builtin = BUILTIN_FACTORIES.get(ctx.kind)
    if builtin is None:
        raise FactoryUnavailable(f"{modname}.create_transport not available")
    return builtin(ctx)


@dataclass(slots=True)
class StackParts:
    """Replaceable collaborators, so tests and other hosts can inject fakes."""
    factories: dict[TransportKind, TransportFactory] = field(default_factory=dict)
    router_factory: Callable[..., Any] | None = None     # (transports, bus, router_options, priorities) -> router
    hub_factory: Callable[..., Any] | None = None        # (bus, router, providers, hub_options) -> hub
    ble_factory: Callable[..., Any] | None = None        # (bus, providers, ble_options) -> adapter
    ble_source_factory: Callable[..., Any] | None = None  # (adapter) -> source with async start/stop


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

async def _maybe_await(x: Any) -> Any:
    return await x if inspect.isawaitable(x) else x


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
        self.started = False
        self._lock = asyncio.Lock()

    # -- detection --------------------------------------------------------
    async def _probe(self, host: str, port: int) -> bool:
        fn = self.providers.probe or tcp_probe
        return bool(await fn(host, port, float(self.options["probe_timeout"])))

    async def _detect(self, kind: TransportKind) -> tuple[bool, str, dict[str, Any], list[DeviceInfo]]:
        """Return (source_found, reason, extra transport options, devices). Read-only."""
        p, o = self.providers, self.options
        if kind is TransportKind.MIIO_LAN:
            devs: dict[str, DeviceInfo] = {}
            if p.tokens is not None:
                for d in p.tokens.devices() or ():
                    if d.ip and d.token:
                        devs[d.did] = d
            for raw in o["miio_devices"]:
                d = _device_from_dict(raw)
                devs[d.did] = d
            if devs:
                return True, f"{len(devs)} device(s) with ip and token", {}, list(devs.values())
            return False, "no device with ip and token known", {}, []
        if kind in (TransportKind.CLOUD_HTTP, TransportKind.CLOUD_MQTT):
            session = p.tokens.cloud() if p.tokens is not None else None
            if session:
                return True, "cloud login present", {"session": session}, []
            return False, "not logged in to the cloud", {}, []
        if kind is TransportKind.XIAOMIHUB:
            host = str(o["xiaomihub"].get("host") or DEFAULT_XIAOMIHUB_HOST)
            port = int(o["xiaomihub"].get("port") or DEFAULT_XIAOMIHUB_PORT)
            if await self._probe(host, port):
                return True, f"MQTT port open on {host}:{port}", {"host": host, "port": port}, []
            return False, f"nothing listening on {host}:{port}", {}, []
        if kind is TransportKind.CENTRAL_MIPS:
            if p.zeroconf is None:
                return False, "no zeroconf browser provided", {}, []
            try:
                found = await p.zeroconf.browse(CENTRAL_SERVICE, float(o["browse_timeout"]))
            except Exception as exc:
                return False, f"zeroconf browse failed: {type(exc).__name__}", {}, []
            if not found:
                return False, "no central hub announced on the network", {}, []
            if p.cert is None or p.cert.central_cert() is None:
                return False, "central hub found, client certificate missing (cloud login needed)", {}, []
            hubs = [{"name": r.name, "host": r.host, "port": r.port} for r in found]
            return True, f"{len(hubs)} central hub(s) found", {"hubs": hubs}, []
        if kind is TransportKind.GATEWAY_ROOT:
            gws = [g for g in o["gateways"] if isinstance(g, Mapping) and g.get("host")]
            if gws:
                return True, f"{len(gws)} rooted gateway(s) configured", {"gateways": gws}, []
            return False, "no rooted gateway configured (use the root wizard)", {}, []
        return False, "unsupported kind", {}, []

    async def _build_transport(self, kind: TransportKind, *, only_new: bool) -> Any | None:
        cfg = self.options["transports"].get(kind, {})
        st = self.status.get(kind) or TransportStatus(kind)
        self.status[kind] = st
        st.priority = cfg.get("priority", DEFAULT_PRIORITY[kind])
        explicit = cfg.get("enabled")
        if explicit is False:
            st.enabled, st.source, st.reason, st.error = False, "config", "switched off", ""
            return None
        if only_new and st.enabled and not st.error:
            return None
        found, reason, extra, devices = await self._detect(kind)
        if explicit is None and not found:
            st.enabled, st.source, st.reason, st.error = False, "none", reason, ""
            return None
        topts = {**cfg.get("options", {}), **extra}
        ctx = BuildContext(kind, self.bus, topts, self.providers, devices)
        factory = self.parts.factories.get(kind, default_factory)
        try:
            transport = await _maybe_await(factory(ctx))
        except FactoryUnavailable as exc:
            st.enabled, st.source, st.reason, st.error = False, "none", "transport module not installed", str(exc)
            return None
        except Exception as exc:   # one broken transport must not stop the others
            _LOG.warning("transport %s could not be built: %s", kind.value, type(exc).__name__)
            st.enabled, st.source, st.reason, st.error = False, "none", reason, f"{type(exc).__name__}: {exc}"
            return None
        st.enabled, st.source, st.reason, st.error = True, ("config" if explicit else "auto"), reason, ""
        return transport

    async def _build_all(self, *, only_new: bool) -> list[Any]:
        built = []
        shared: dict[TransportKind, Any] = {}
        for kind in TransportKind:
            if kind is TransportKind.BLE:   # BLE is the adapter below, not a Transport
                continue
            t = await self._build_transport(kind, only_new=only_new)
            if t is not None:
                built.append(t)
                shared[kind] = t
        return built

    # -- lifecycle --------------------------------------------------------
    async def start(self) -> None:
        async with self._lock:
            if self.started:
                return
            self.started = True
            if self.hub is not None:
                await _maybe_await(self.hub.start())     # subscribe before transports publish devices
                self._seed_devices()
            if self.router is not None:
                await _maybe_await(self.router.start())
            if self.ble_source is not None:
                try:
                    await self.ble_source.start()
                except Exception as exc:
                    self.warnings.append(f"local BLE radio not started: {type(exc).__name__}")
                    _LOG.info("local BLE radio not started: %s", type(exc).__name__)
                    self.ble_source = None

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

    async def stop(self) -> None:
        async with self._lock:
            if not self.started:
                return
            self.started = False
            for name, obj in (("ble_source", self.ble_source), ("router", self.router), ("hub", self.hub)):
                if obj is None:
                    continue
                try:
                    await _maybe_await(obj.stop())
                except Exception:
                    _LOG.exception("stopping %s failed", name)

    async def rescan(self) -> list[TransportKind]:
        """Re-run detection (e.g. after a cloud login) and add transports that became available.

        Already running transports are left alone; switching one off needs a rebuild of the stack.
        """
        added: list[TransportKind] = []
        async with self._lock:
            new = await self._build_all(only_new=True)
            for t in new:
                self.transports.append(t)
                if self.router is not None:
                    self.router.add_transport(t)
                    if self.started:
                        await t.start()
                added.append(t.kind)
            if self.ble is not None and hasattr(self.ble, "forget_cache"):
                self.ble.forget_cache()
        return added

    # -- introspection ----------------------------------------------------
    def status_rows(self) -> list[dict[str, Any]]:
        return [self.status[k].as_dict() for k in TransportKind if k in self.status]

    def snapshot(self) -> dict[str, Any]:
        """JSON-able state for status panels: per-transport decision, health, router latency."""
        health = {}
        for t in self.transports:
            h = getattr(t, "health", None)
            if h is not None:
                health[t.kind.value] = {"connected": h.connected, "rtt_ms_ewma": h.rtt_ms_ewma,
                                        "errors": h.errors, "last_error": h.last_error}
        rows = []
        for row in self.status_rows():
            rows.append({**row, **health.get(row["kind"], {})})
        snap: dict[str, Any] = {"transports": rows, "warnings": list(self.warnings), "started": self.started}
        fn = getattr(self.router, "snapshot", None)
        if callable(fn):
            with contextlib.suppress(Exception):
                snap["router"] = fn()
        if self.ble is not None and hasattr(self.ble, "stats"):
            snap["ble"] = dict(self.ble.stats)
        return snap


# ---- default collaborators (lazy imports of the other lanes) ------------------

def _router_default(transports: list[Any], bus: EventBus, router_options: dict[str, Any],
                    priorities: dict[TransportKind, int]) -> Any:
    mod = importlib.import_module("unihome.router")
    names = {f.name for f in dataclasses.fields(mod.RouterConfig)}
    kw = {k: v for k, v in router_options.items() if k in names and k != "priority"}
    cfg = mod.RouterConfig(**kw)
    cfg.priority = {**cfg.priority, **priorities}
    return mod.TransportRouter(transports, bus, config=cfg)


def _hub_default(bus: EventBus, router: Any, providers: Providers, hub_options: dict[str, Any]) -> Any:
    mod = importlib.import_module("unihome.core.hub")
    return mod.Hub(bus, router, spec_loader=providers.spec_loader, overrides=providers.overrides,
                   validate=bool(hub_options.get("validate", True)))


def _ble_default(bus: EventBus, providers: Providers, ble_options: dict[str, Any]) -> Any:
    mod = importlib.import_module("unihome.ble")
    return mod.BleAdapter(bus, providers.bindkeys, mod.BleSettings.from_dict(ble_options))


def _ble_source_default(adapter: Any) -> Any:
    mod = importlib.import_module("unihome.ble")
    return mod.BleakSource(adapter) if mod.has_bleak() else None


async def build_stack(options: Mapping[str, Any] | None, bus: EventBus,
                      providers: Providers | None = None, *,
                      parts: StackParts | None = None) -> Stack:
    """Build (but do not start) the stack. Safe to call with ``options=None``.

    Raises :class:`StackOptionsError` for malformed options. Missing transports, a missing BLE
    lane or a failing detection never raise; they show up in ``Stack.status`` / ``Stack.warnings``.
    """
    opts, warnings = normalize_options(options)
    parts = parts or StackParts()
    providers = providers or Providers()
    stack = Stack(options=opts, bus=bus, providers=providers, parts=parts)
    stack.warnings.extend(warnings)

    stack.transports = await stack._build_all(only_new=False)
    priorities = {k: s.priority for k, s in stack.status.items()}

    try:
        stack.router = (parts.router_factory or _router_default)(stack.transports, bus, opts["router"], priorities)
        stack.hub = (parts.hub_factory or _hub_default)(bus, stack.router, providers, opts["hub"])
    except ImportError as exc:
        raise RuntimeError(f"core/router modules are not installed: {exc}") from None

    ble_opts = dict(opts["ble"])
    if ble_opts.get("enabled", True):
        try:
            stack.ble = (parts.ble_factory or _ble_default)(bus, providers, ble_opts)
            if ble_opts.get("local_radio"):
                stack.ble_source = (parts.ble_source_factory or _ble_source_default)(stack.ble)
                if stack.ble_source is None:
                    stack.warnings.append("local_radio requested but bleak is not installed")
        except ImportError as exc:
            stack.warnings.append(f"BLE lane not installed: {exc}")
    return stack
