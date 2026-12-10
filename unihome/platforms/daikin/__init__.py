"""Daikin native LAN-direct platform plugin (BRP069 / BRP072 / BRP072C / SkyFi Airbase)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from unihome.core.bus import EventBus
from unihome.core.types import TransportKind
from unihome.platforms._lan_common import (
    extract_spec_loader,
    make_platform_getattr,
    normalize_lan_device_entry,
    normalize_lan_platform_options,
)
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
    "MODEL",
    "SPEC_DOC",
    "UDP_DISCOVERY_PAYLOAD",
    "UDP_DISCOVERY_PORT",
    "URN",
    "DaikinConfig",
    "DaikinConverter",
    "DaikinDiscoveryInfo",
    "DaikinLanClient",
    "DaikinPlatform",
    "DaikinProtocolError",
    "DaikinTransport",
    "DaikinUdpDiscovery",
    "async_discover_daikin",
    "build_set_control_params",
    "entry_platform_options",
    "parse_daikin_response",
    "platform",
    "probe_daikin_lan",
]

_DEFAULT_HTTP_PORT = 80
_DEFAULT_HTTPS_PORT = 443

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

    __slots__ = ()

    name = "udp"
    active = True

    async def discover(self, ctx: DiscoveryContext) -> list[DiscoveredHub]:
        from .client import async_discover_daikin
        from .converter import MODEL, make_did

        if not ctx.allow_active:
            return []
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

    __slots__ = ("_catalog", "_converter", "_discovery", "_specs")

    name = "daikin"
    title = "Daikin"
    version = "1"

    def __init__(self) -> None:
        from .converter import CONVERTER, MODEL

        self._converter = CONVERTER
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
        return DaikinTransport(bus, [cfg], spec_loader=extract_spec_loader(providers))


def _normalize_device_entry(raw: Mapping[str, Any]) -> dict[str, Any] | None:
    default_port = _DEFAULT_HTTPS_PORT if raw.get("use_ssl") else _DEFAULT_HTTP_PORT
    return normalize_lan_device_entry(
        raw,
        default_port=default_port,
        passthrough_keys=_PASSTHROUGH_KEYS,
    )


def entry_platform_options(options: Mapping[str, Any]) -> dict[str, Any] | None:
    """Convert ``options["daikin"]`` into ``platforms["daikin"]`` or ``None`` if disabled."""
    return normalize_lan_platform_options(options, "daikin", _normalize_device_entry)


def _platform_cls() -> type[Platform]:
    return DaikinPlatform


__getattr__ = make_platform_getattr(__name__, globals(), _EXPORTS, _platform_cls)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
