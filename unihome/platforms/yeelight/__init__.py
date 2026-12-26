"""Yeelight Wi-Fi local LAN (SSDP 1982 + TCP JSON-RPC 55443) platform plugin."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from unihome.core.bus import EventBus
from unihome.platforms._lan_common import (
    SimpleLanPlatformMixin,
    coerce_strict_port,
    expand_exports,
    extract_spec_loader,
    normalize_lan_device_entry,
    normalize_lan_platform_options,
    resolve_lazy_export,
)
from unihome.platforms.base import (
    DiscoveredHub,
    DiscoveryContext,
    Platform,
)
from unihome.transports.base import Transport

_EXPORTS = expand_exports({
    ".client": ("YeelightConfig", "YeelightLanClient", "probe_yeelight_lan"),
    ".converter": ("BRIGHTNESS", "COLOR", "COLOR_TEMP", "DID_PREFIX", "MODEL", "ON", "SPEC_DOC", "URN", "YeelightConverter"),
    ".protocol": ("DEFAULT_PORT", "SSDP_ADDR", "SSDP_PORT", "YeelightDiscoveryInfo", "YeelightProtocolError", "async_discover_yeelight", "parse_ssdp_response"),
    ".transport": ("YeelightTransport",),
})

__all__ = sorted({*_EXPORTS, "YeelightPlatform", "YeelightSsdpDiscovery", "entry_platform_options", "platform"})

_PASSTHROUGH_KEYS = (
    "mac",
    "device_id",
    "model",
    "name",
    "timeout",
    "poll_interval",
    "confirm_window",
)


class YeelightSsdpDiscovery:
    """Active SSDP UDP multicast discovery for Yeelight Wi-Fi bulbs."""

    __slots__ = ()

    name = "ssdp"
    active = True

    async def discover(self, ctx: DiscoveryContext) -> list[DiscoveredHub]:
        from .converter import MODEL, make_did
        from .protocol import async_discover_yeelight

        hosts = [str(h.get("host") or "").strip() for h in ctx.hosts if h.get("host")]
        create_ep = ctx.extra.get("create_datagram_endpoint")
        found = await async_discover_yeelight(
            hosts=hosts,
            timeout=ctx.timeout,
            create_datagram_endpoint=create_ep,
        )
        return [
            DiscoveredHub(
                platform="yeelight",
                host=item.host,
                model=MODEL,
                port=item.port,
                did=make_did(item.mac or item.device_id or item.host),
                name=item.name or f"Yeelight ({item.host})",
                transports=("lan",),
                source=self.name,
                properties={
                    "device_id": item.device_id,
                    "mac": item.mac,
                    "vendor_model": item.model,
                    "fw_ver": item.fw_ver,
                    "support": list(item.support),
                },
            )
            for item in found
        ]


class YeelightPlatform(SimpleLanPlatformMixin, Platform):
    """UniHome platform plugin for Yeelight Wi-Fi lights."""

    name = "yeelight"
    title = "Yeelight"

    def __init__(self) -> None:
        from .converter import CONVERTER, MODEL

        self._setup_single_lan(
            CONVERTER,
            transport_desc="Yeelight Wi-Fi local LAN TCP JSON-RPC (port 55443)",
            discovery=(YeelightSsdpDiscovery(),),
            model=MODEL,
            model_name="Yeelight Wi-Fi Light",
            vendor="Yeelight",
            family="Light",
            protocol="wifi",
        )

    def _make_lan(self, bus: EventBus, opts: Mapping[str, Any], providers: Any) -> Transport:
        from .client import YeelightConfig
        from .protocol import DEFAULT_PORT
        from .transport import YeelightTransport

        cfg = YeelightConfig(
            host=str(opts["host"]).strip(),
            port=coerce_strict_port(opts.get("port"), DEFAULT_PORT, "yeelight"),
            mac=str(opts.get("mac") or "").strip(),
            device_id=str(opts.get("device_id") or "").strip(),
            model=str(opts.get("model") or "").strip(),
            name=str(opts.get("name") or "").strip(),
            timeout=float(opts.get("timeout", 4.0)),
            poll_interval=float(opts.get("poll_interval", 6.0)),
            confirm_window=float(opts.get("confirm_window", 6.0)),
        )
        return YeelightTransport(
            bus,
            [cfg],
            spec_loader=extract_spec_loader(providers),
        )


def _normalize_device_entry(raw: Mapping[str, Any]) -> dict[str, Any] | None:
    from .protocol import DEFAULT_PORT

    return normalize_lan_device_entry(raw, default_port=DEFAULT_PORT, strip_str_keys=_PASSTHROUGH_KEYS)


def entry_platform_options(options: Mapping[str, Any]) -> dict[str, Any] | None:
    """Convert ``options["yeelight"]`` into ``platforms["yeelight"]`` or ``None``."""
    return normalize_lan_platform_options(options, "yeelight", _normalize_device_entry)


def __getattr__(name: str) -> Any:
    return resolve_lazy_export(__name__, globals(), name, _EXPORTS, lambda: YeelightPlatform)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
