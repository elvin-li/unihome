"""Yeelight Wi-Fi local LAN (SSDP 1982 + TCP JSON-RPC 55443) platform plugin."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from unihome.core.bus import EventBus
from unihome.core.types import TransportKind
from unihome.platforms._lan_common import extract_spec_loader, normalize_lan_platform_options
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
    "YeelightConfig": (".client", "YeelightConfig"),
    "YeelightLanClient": (".client", "YeelightLanClient"),
    "probe_yeelight_lan": (".client", "probe_yeelight_lan"),
    "BRIGHTNESS": (".converter", "BRIGHTNESS"),
    "COLOR": (".converter", "COLOR"),
    "COLOR_TEMP": (".converter", "COLOR_TEMP"),
    "DID_PREFIX": (".converter", "DID_PREFIX"),
    "MODEL": (".converter", "MODEL"),
    "ON": (".converter", "ON"),
    "SPEC_DOC": (".converter", "SPEC_DOC"),
    "URN": (".converter", "URN"),
    "YeelightConverter": (".converter", "YeelightConverter"),
    "DEFAULT_PORT": (".protocol", "DEFAULT_PORT"),
    "SSDP_ADDR": (".protocol", "SSDP_ADDR"),
    "SSDP_PORT": (".protocol", "SSDP_PORT"),
    "YeelightDiscoveryInfo": (".protocol", "YeelightDiscoveryInfo"),
    "YeelightProtocolError": (".protocol", "YeelightProtocolError"),
    "async_discover_yeelight": (".protocol", "async_discover_yeelight"),
    "parse_ssdp_response": (".protocol", "parse_ssdp_response"),
    "YeelightTransport": (".transport", "YeelightTransport"),
}

__all__ = [
    "BRIGHTNESS",
    "COLOR",
    "COLOR_TEMP",
    "DEFAULT_PORT",
    "DID_PREFIX",
    "MODEL",
    "ON",
    "SPEC_DOC",
    "SSDP_ADDR",
    "SSDP_PORT",
    "URN",
    "YeelightConfig",
    "YeelightConverter",
    "YeelightDiscoveryInfo",
    "YeelightLanClient",
    "YeelightPlatform",
    "YeelightProtocolError",
    "YeelightSsdpDiscovery",
    "YeelightTransport",
    "async_discover_yeelight",
    "entry_platform_options",
    "parse_ssdp_response",
    "platform",
    "probe_yeelight_lan",
]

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


class YeelightPlatform(Platform):
    """UniHome platform plugin for Yeelight Wi-Fi lights."""

    name = "yeelight"
    title = "Yeelight"
    version = "1"

    def __init__(self) -> None:
        from .converter import MODEL, YeelightConverter

        self._converter = YeelightConverter()
        self._specs = (
            TransportSpec(
                "lan",
                TransportKind.MIIO_LAN,
                self._make_lan,
                local=True,
                push=True,
                requires=("host",),
                description="Yeelight Wi-Fi local LAN TCP JSON-RPC (port 55443)",
            ),
        )
        self._discovery = (YeelightSsdpDiscovery(),)
        self._catalog = DeviceCatalog(
            (
                DeviceModel(
                    model=MODEL,
                    name="Yeelight Wi-Fi Light",
                    vendor="Yeelight",
                    role="device",
                    family="Light",
                    protocol="wifi",
                    transports=("lan",),
                    converter=self._converter.name,
                    verified=True,
                ),
            )
        )

    def transports(self) -> tuple[TransportSpec, ...]:
        return self._specs

    def discovery(self) -> tuple[YeelightSsdpDiscovery, ...]:
        return self._discovery

    def catalog(self) -> DeviceCatalog:
        return self._catalog

    def converters(self) -> dict[str, Any]:
        return {self._converter.name: self._converter}

    def _make_lan(self, bus: EventBus, opts: Mapping[str, Any], providers: Any) -> Transport:
        from .client import YeelightConfig
        from .protocol import DEFAULT_PORT
        from .transport import YeelightTransport

        port = int(opts.get("port") or DEFAULT_PORT)
        if not 1 <= port <= 65535:
            raise ValueError(f"yeelight port out of range: {port}")

        cfg = YeelightConfig(
            host=str(opts["host"]).strip(),
            port=port,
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

    if raw.get("enabled") is False:
        return None
    host = str(raw.get("host") or "").strip()
    if not host:
        return None
    entry: dict[str, Any] = {
        "host": host,
        "port": int(raw.get("port") or DEFAULT_PORT),
    }
    for key in _PASSTHROUGH_KEYS:
        val = raw.get(key)
        if val not in (None, ""):
            entry[key] = val.strip() if isinstance(val, str) else val
    return entry


def entry_platform_options(options: Mapping[str, Any]) -> dict[str, Any] | None:
    """Convert ``options["yeelight"]`` into ``platforms["yeelight"]`` or ``None``."""
    return normalize_lan_platform_options(options, "yeelight", _normalize_device_entry)


def __getattr__(name: str) -> Any:
    if name == "platform":
        val = YeelightPlatform()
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
