"""WiZ Smart Lighting native local UDP 38899 LAN platform plugin."""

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
    ".client": ("WizConfig", "WizLanClient", "probe_wiz_lan"),
    ".converter": ("DID_PREFIX", "MODEL", "SPEC_DOC", "URN", "WIZ_SCENES", "WizConverter"),
    ".protocol": ("DEFAULT_PORT", "WizDiscoveryInfo", "WizProtocolError", "async_discover_wiz"),
    ".transport": ("WizTransport",),
})

__all__ = sorted({*_EXPORTS, "WizPlatform", "WizUdpDiscovery", "entry_platform_options", "platform"})

_PASSTHROUGH_KEYS = (
    "mac",
    "device_id",
    "model",
    "name",
    "timeout",
    "poll_interval",
    "confirm_window",
)


class WizUdpDiscovery:
    """Active UDP port 38899 discovery for WiZ Smart Lighting."""

    __slots__ = ()

    name = "udp"
    active = True

    async def discover(self, ctx: DiscoveryContext) -> list[DiscoveredHub]:
        from .converter import MODEL, make_did
        from .protocol import async_discover_wiz

        hosts = [str(h.get("host") or "").strip() for h in ctx.hosts if h.get("host")]
        endpoint_fn = ctx.extra.get("create_datagram_endpoint")
        found = await async_discover_wiz(
            hosts=hosts,
            timeout=ctx.timeout,
            create_datagram_endpoint=endpoint_fn,
        )
        return [
            DiscoveredHub(
                platform="wiz",
                host=item.host,
                model=MODEL,
                port=item.port,
                did=make_did(item.mac or item.host),
                name=item.module_name or f"WiZ Light ({item.host})",
                transports=("lan",),
                source=self.name,
                properties={
                    "mac": item.mac,
                    "module_name": item.module_name,
                    "fw_version": item.fw_version,
                    "home_id": item.home_id,
                    "room_id": item.room_id,
                    "rssi": item.rssi,
                },
            )
            for item in found
        ]


class WizPlatform(SimpleLanPlatformMixin, Platform):
    """UniHome platform plugin for WiZ Smart Lighting over local UDP LAN."""

    name = "wiz"
    title = "WiZ"

    def __init__(self) -> None:
        from .converter import CONVERTER, MODEL

        self._setup_single_lan(
            CONVERTER,
            transport_desc="WiZ Smart Lighting local UDP 38899 JSON LAN protocol",
            discovery=(WizUdpDiscovery(),),
            model=MODEL,
            model_name="WiZ Smart Light",
            vendor="WiZ",
            family="Light",
            protocol="udp",
        )

    def _make_lan(self, bus: EventBus, opts: Mapping[str, Any], providers: Any) -> Transport:
        from .client import WizConfig
        from .protocol import DEFAULT_PORT
        from .transport import WizTransport

        cfg = WizConfig(
            host=str(opts["host"]).strip(),
            port=coerce_strict_port(opts.get("port"), DEFAULT_PORT, "wiz"),
            mac=str(opts.get("mac") or "").strip(),
            device_id=str(opts.get("device_id") or "").strip(),
            model=str(opts.get("model") or "").strip(),
            name=str(opts.get("name") or "").strip(),
            timeout=float(opts.get("timeout", 3.0)),
            poll_interval=float(opts.get("poll_interval", 4.0)),
            confirm_window=float(opts.get("confirm_window", 6.0)),
        )
        return WizTransport(bus, [cfg], spec_loader=extract_spec_loader(providers))


def _normalize_device_entry(raw: Mapping[str, Any]) -> dict[str, Any] | None:
    from .protocol import DEFAULT_PORT

    return normalize_lan_device_entry(raw, default_port=DEFAULT_PORT, passthrough_keys=_PASSTHROUGH_KEYS)


def entry_platform_options(options: Mapping[str, Any]) -> dict[str, Any] | None:
    """Convert ``options['wiz']`` into ``platforms['wiz']`` or ``None`` if disabled/empty."""
    return normalize_lan_platform_options(options, "wiz", _normalize_device_entry)


def __getattr__(name: str) -> Any:
    return resolve_lazy_export(__name__, globals(), name, _EXPORTS, lambda: WizPlatform)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
