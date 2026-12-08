"""WiZ Smart Lighting native local UDP 38899 LAN platform plugin."""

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
    "WizConfig": (".client", "WizConfig"),
    "WizLanClient": (".client", "WizLanClient"),
    "probe_wiz_lan": (".client", "probe_wiz_lan"),
    "DID_PREFIX": (".converter", "DID_PREFIX"),
    "MODEL": (".converter", "MODEL"),
    "SPEC_DOC": (".converter", "SPEC_DOC"),
    "URN": (".converter", "URN"),
    "WIZ_SCENES": (".converter", "WIZ_SCENES"),
    "WizConverter": (".converter", "WizConverter"),
    "DEFAULT_PORT": (".protocol", "DEFAULT_PORT"),
    "WizDiscoveryInfo": (".protocol", "WizDiscoveryInfo"),
    "WizProtocolError": (".protocol", "WizProtocolError"),
    "async_discover_wiz": (".protocol", "async_discover_wiz"),
    "WizTransport": (".transport", "WizTransport"),
}

__all__ = [
    "DEFAULT_PORT",
    "DID_PREFIX",
    "MODEL",
    "SPEC_DOC",
    "URN",
    "WIZ_SCENES",
    "WizConfig",
    "WizConverter",
    "WizDiscoveryInfo",
    "WizLanClient",
    "WizPlatform",
    "WizProtocolError",
    "WizTransport",
    "WizUdpDiscovery",
    "async_discover_wiz",
    "entry_platform_options",
    "platform",
    "probe_wiz_lan",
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


class WizUdpDiscovery:
    """Active UDP port 38899 discovery for WiZ Smart Lighting."""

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


class WizPlatform(Platform):
    """UniHome platform plugin for WiZ Smart Lighting over local UDP LAN."""

    name = "wiz"
    title = "WiZ"
    version = "1"

    def __init__(self) -> None:
        from .converter import MODEL, WizConverter

        self._converter = WizConverter()
        self._specs = (
            TransportSpec(
                "lan",
                TransportKind.MIIO_LAN,
                self._make_lan,
                local=True,
                push=True,
                requires=("host",),
                description="WiZ Smart Lighting local UDP 38899 JSON LAN protocol",
            ),
        )
        self._discovery = (WizUdpDiscovery(),)
        self._catalog = DeviceCatalog(
            (
                DeviceModel(
                    model=MODEL,
                    name="WiZ Smart Light",
                    vendor="WiZ",
                    role="device",
                    family="Light",
                    protocol="udp",
                    transports=("lan",),
                    converter=self._converter.name,
                    verified=True,
                ),
            )
        )

    def transports(self) -> tuple[TransportSpec, ...]:
        return self._specs

    def discovery(self) -> tuple[WizUdpDiscovery, ...]:
        return self._discovery

    def catalog(self) -> DeviceCatalog:
        return self._catalog

    def converters(self) -> dict[str, Any]:
        return {self._converter.name: self._converter}

    def _make_lan(self, bus: EventBus, opts: Mapping[str, Any], providers: Any) -> Transport:
        from .client import WizConfig
        from .protocol import DEFAULT_PORT
        from .transport import WizTransport

        port = int(opts.get("port") or DEFAULT_PORT)
        if not 1 <= port <= 65535:
            raise ValueError(f"wiz port out of range: {port}")

        cfg = WizConfig(
            host=str(opts["host"]).strip(),
            port=port,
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

    if raw.get("enabled") is False:
        return None
    host = str(raw.get("host") or "").strip()
    if not host:
        return None
    entry: dict[str, Any] = {
        "host": host,
        "port": int(raw.get("port") or DEFAULT_PORT),
    }
    for k in _PASSTHROUGH_KEYS:
        if k in raw and raw[k] not in (None, ""):
            entry[k] = raw[k]
    return entry


def entry_platform_options(options: Mapping[str, Any]) -> dict[str, Any] | None:
    """Convert ``options['wiz']`` into ``platforms['wiz']`` or ``None`` if disabled/empty."""
    return normalize_lan_platform_options(options, "wiz", _normalize_device_entry)


def __getattr__(name: str) -> Any:
    if name == "platform":
        val = WizPlatform()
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
