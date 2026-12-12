"""Daikin native LAN-direct platform plugin (BRP069 / BRP072 / BRP072C / SkyFi Airbase)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from unihome.core.bus import EventBus
from unihome.platforms._lan_common import (
    SimpleLanPlatformMixin,
    expand_exports,
    extract_spec_loader,
    make_platform_getattr,
    normalize_lan_device_entry,
    normalize_lan_platform_options,
)
from unihome.platforms.base import (
    DiscoveredHub,
    DiscoveryContext,
    Platform,
)
from unihome.transports.base import Transport

_EXPORTS = expand_exports({
    ".client": ("DaikinConfig", "DaikinDiscoveryInfo", "DaikinLanClient", "async_discover_daikin", "probe_daikin_lan"),
    ".converter": ("DID_PREFIX", "MODEL", "SPEC_DOC", "URN", "DaikinConverter"),
    ".protocol": ("DaikinProtocolError", "UDP_DISCOVERY_PAYLOAD", "UDP_DISCOVERY_PORT", "build_set_control_params", "parse_daikin_response"),
    ".transport": ("DaikinTransport",),
})

__all__ = sorted({*_EXPORTS, "DaikinPlatform", "DaikinUdpDiscovery", "entry_platform_options", "platform"})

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


class DaikinPlatform(SimpleLanPlatformMixin, Platform):
    """UniHome platform plugin for Daikin LAN air conditioners."""

    __slots__ = ("_catalog", "_converters", "_discovery", "_specs")

    name = "daikin"
    title = "Daikin"

    def __init__(self) -> None:
        from .converter import CONVERTER, MODEL

        self._setup_single_lan(
            CONVERTER,
            transport_desc="Daikin local LAN HTTP/HTTPS API (BRP069 / BRP072 / BRP072C / Airbase)",
            discovery=(DaikinUdpDiscovery(),),
            model=MODEL,
            model_name="Daikin LAN Air Conditioner",
            vendor="Daikin",
            family="AC",
            protocol="http",
        )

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
