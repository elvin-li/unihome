"""Daikin native LAN-direct platform plugin (BRP069 / BRP072 / BRP072C / SkyFi Airbase)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from unihome.core.bus import EventBus
from unihome.core.types import TransportKind
from unihome.platforms.base import (
    DeviceCatalog,
    DeviceModel,
    DiscoveredHub,
    DiscoveryContext,
    Platform,
    TransportSpec,
)
from unihome.transports.base import Transport

_EXPORTS: dict[str, tuple[str, str]] = {
    "DaikinConfig": (".client", "DaikinConfig"),
    "DaikinDiscoveryInfo": (".client", "DaikinDiscoveryInfo"),
    "DaikinLanClient": (".client", "DaikinLanClient"),
    "async_discover_daikin": (".client", "async_discover_daikin"),
    "probe_daikin_lan": (".client", "probe_daikin_lan"),
    "DID_PREFIX": (".converter", "DID_PREFIX"),
    "MODEL": (".converter", "MODEL"),
    "SPEC_DOC": (".converter", "SPEC_DOC"),
    "URN": (".converter", "URN"),
    "DaikinConverter": (".converter", "DaikinConverter"),
    "DaikinProtocolError": (".protocol", "DaikinProtocolError"),
    "UDP_DISCOVERY_PAYLOAD": (".protocol", "UDP_DISCOVERY_PAYLOAD"),
    "UDP_DISCOVERY_PORT": (".protocol", "UDP_DISCOVERY_PORT"),
    "build_set_control_params": (".protocol", "build_set_control_params"),
    "parse_daikin_response": (".protocol", "parse_daikin_response"),
    "DaikinTransport": (".transport", "DaikinTransport"),
}

__all__ = [
    "DID_PREFIX",
    "DaikinConfig",
    "DaikinConverter",
    "DaikinDiscoveryInfo",
    "DaikinLanClient",
    "DaikinPlatform",
    "DaikinProtocolError",
    "DaikinTransport",
    "DaikinUdpDiscovery",
    "MODEL",
    "SPEC_DOC",
    "UDP_DISCOVERY_PAYLOAD",
    "UDP_DISCOVERY_PORT",
    "URN",
    "async_discover_daikin",
    "build_set_control_params",
    "entry_platform_options",
    "parse_daikin_response",
    "platform",
    "probe_daikin_lan",
]

_PASSTHROUGH_KEYS = (
    "mac",
    "name",
    "variant",
    "uuid",
    "key",
    "use_ssl",
    "timeout",
    "poll_interval",
    "confirm_window",
)


class DaikinUdpDiscovery:
    """Active UDP port 30050 discovery for Daikin LAN adapters."""

    name = "udp"
    active = True

    async def discover(self, ctx: DiscoveryContext) -> list[DiscoveredHub]:
        from .client import async_discover_daikin
        from .converter import MODEL, make_did

        hosts = [str(h.get("host") or "").strip() for h in ctx.hosts if h.get("host")]
        found = await async_discover_daikin(hosts=hosts, timeout=ctx.timeout)
        return [
            DiscoveredHub(
                platform="daikin",
                host=item.host,
                model=MODEL,
                port=80,
                did=make_did(item.mac or item.host),
                name=item.name,
                transports=("lan",),
                source=self.name,
                properties={
                    "mac": item.mac,
                    "ver": item.ver,
                    "protocol": item.protocol,
                    "variant": item.variant,
                    "unsupported": item.unsupported,
                },
            )
            for item in found
        ]


class DaikinPlatform(Platform):
    """UniHome platform plugin for Daikin LAN air conditioners."""

    name = "daikin"
    title = "Daikin"
    version = "1"

    def __init__(self) -> None:
        from .converter import MODEL, DaikinConverter

        self._converter = DaikinConverter()
        self._specs = (
            TransportSpec(
                "lan",
                TransportKind.MIIO_LAN,
                self._make_lan,
                local=True,
                push=True,
                requires=("host",),
                description="Daikin local LAN HTTP/HTTPS API (BRP069 / BRP072 / BRP072C / Airbase)",
            ),
        )
        self._discovery = (DaikinUdpDiscovery(),)
        self._catalog = DeviceCatalog(
            (
                DeviceModel(
                    model=MODEL,
                    name="Daikin LAN Air Conditioner",
                    vendor="Daikin",
                    role="device",
                    family="AC",
                    protocol="http",
                    transports=("lan",),
                    converter=self._converter.name,
                    verified=True,
                ),
            )
        )

    def transports(self) -> tuple[TransportSpec, ...]:
        return self._specs

    def discovery(self) -> tuple[DaikinUdpDiscovery, ...]:
        return self._discovery

    def catalog(self) -> DeviceCatalog:
        return self._catalog

    def converters(self) -> dict[str, Any]:
        return {self._converter.name: self._converter}

    def _make_lan(self, bus: EventBus, opts: Mapping[str, Any], providers: Any) -> Transport:
        from . import protocol as P
        from .client import DaikinConfig
        from .transport import DaikinTransport

        use_ssl_raw = opts.get("use_ssl")
        use_ssl = None if use_ssl_raw is None else bool(use_ssl_raw)
        default_port = P.DEFAULT_HTTPS_PORT if use_ssl else P.DEFAULT_HTTP_PORT
        port = int(opts.get("port") or default_port)
        if not 1 <= port <= 65535:
            raise ValueError(f"daikin port out of range: {port}")

        cfg = DaikinConfig(
            host=str(opts["host"]).strip(),
            port=port,
            mac=str(opts.get("mac") or "").strip(),
            name=str(opts.get("name") or "").strip(),
            variant=str(opts["variant"]).strip() if opts.get("variant") else None,
            uuid=str(opts.get("uuid") or "").strip(),
            key=str(opts.get("key") or "").strip(),
            use_ssl=use_ssl,
            timeout=float(opts.get("timeout", 5.0)),
            poll_interval=float(opts.get("poll_interval", 4.0)),
            confirm_window=float(opts.get("confirm_window", 6.0)),
        )
        loader = getattr(providers, "spec_loader", None) if providers is not None else None
        if loader is None and isinstance(providers, Mapping):
            loader = providers.get("spec_loader")
        return DaikinTransport(bus, [cfg], spec_loader=loader)


def _normalize_device_entry(raw: Mapping[str, Any]) -> dict[str, Any] | None:
    from . import protocol as P

    if raw.get("enabled") is False:
        return None
    host = str(raw.get("host") or "").strip()
    if not host:
        return None
    use_ssl = raw.get("use_ssl")
    default_port = P.DEFAULT_HTTPS_PORT if use_ssl else P.DEFAULT_HTTP_PORT
    entry: dict[str, Any] = {
        "host": host,
        "port": int(raw.get("port") or default_port),
    }
    for k in _PASSTHROUGH_KEYS:
        if k in raw and raw[k] not in (None, ""):
            entry[k] = raw[k]
    return entry


def entry_platform_options(options: Mapping[str, Any]) -> dict[str, Any] | None:
    """Convert ``options["daikin"]`` into ``platforms["daikin"]`` or ``None`` if disabled."""
    raw = options.get("daikin")
    if not isinstance(raw, Mapping) or raw.get("enabled") is False:
        return None

    entries: list[dict[str, Any]] = []
    if isinstance(raw.get("devices"), list):
        for item in raw["devices"]:
            if isinstance(item, Mapping):
                norm = _normalize_device_entry(item)
                if norm is not None:
                    entries.append(norm)
    else:
        norm = _normalize_device_entry(raw)
        if norm is not None:
            entries.append(norm)

    if not entries:
        return None
    return {"enabled": True, "transports": {"lan": entries}}


def __getattr__(name: str) -> Any:
    if name == "platform":
        val = DaikinPlatform()
        globals()["platform"] = val
        return val
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    sub = target[0]
    if sub == ".client":
        from . import client as mod
    elif sub == ".converter":
        from . import converter as mod
    elif sub == ".protocol":
        from . import protocol as mod
    elif sub == ".transport":
        from . import transport as mod
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    val = getattr(mod, target[1])
    globals()[name] = val
    return val


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
