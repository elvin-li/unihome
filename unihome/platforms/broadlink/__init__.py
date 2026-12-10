"""Native Broadlink / AUX local LAN-direct platform plugin (UDP port 80)."""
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
    "BroadlinkConfig": (".client", "BroadlinkConfig"),
    "BroadlinkDiscoveryInfo": (".client", "BroadlinkDiscoveryInfo"),
    "BroadlinkLanClient": (".client", "BroadlinkLanClient"),
    "async_discover_broadlink": (".client", "async_discover_broadlink"),
    "probe_broadlink_lan": (".client", "probe_broadlink_lan"),
    "BroadlinkAcConverter": (".converter", "BroadlinkAcConverter"),
    "BroadlinkPlugConverter": (".converter", "BroadlinkPlugConverter"),
    "DID_PREFIX": (".converter", "DID_PREFIX"),
    "MODEL_AC": (".converter", "MODEL_AC"),
    "MODEL_PLUG": (".converter", "MODEL_PLUG"),
    "SPEC_DOC_AC": (".converter", "SPEC_DOC_AC"),
    "SPEC_DOC_PLUG": (".converter", "SPEC_DOC_PLUG"),
    "URN_AC": (".converter", "URN_AC"),
    "URN_PLUG": (".converter", "URN_PLUG"),
    "BROADLINK_PORT": (".protocol", "BROADLINK_PORT"),
    "BroadlinkProtocolError": (".protocol", "BroadlinkProtocolError"),
    "BroadlinkTransport": (".transport", "BroadlinkTransport"),
}

__all__ = [
    "BROADLINK_PORT",
    "DID_PREFIX",
    "MODEL_AC",
    "MODEL_PLUG",
    "SPEC_DOC_AC",
    "SPEC_DOC_PLUG",
    "URN_AC",
    "URN_PLUG",
    "BroadlinkAcConverter",
    "BroadlinkConfig",
    "BroadlinkDiscoveryInfo",
    "BroadlinkLanClient",
    "BroadlinkPlatform",
    "BroadlinkPlugConverter",
    "BroadlinkProtocolError",
    "BroadlinkTransport",
    "BroadlinkUdpDiscovery",
    "async_discover_broadlink",
    "entry_platform_options",
    "platform",
    "probe_broadlink_lan",
]

_DEFAULT_PORT = 80

_PASSTHROUGH_KEYS = (
    "mac",
    "name",
    "model",
    "timeout",
    "poll_interval",
    "confirm_window",
)


def _parse_devtype(raw: Any, default: int = 0x4E2A) -> int:
    if raw in (None, ""):
        return default
    if isinstance(raw, bool):
        raise ValueError(f"invalid broadlink devtype: {raw!r}")
    if isinstance(raw, int):
        return raw & 0xFFFF
    return int(str(raw).strip(), 0) & 0xFFFF


class BroadlinkUdpDiscovery:
    """Active UDP port 80 discovery for Broadlink / AUX LAN devices."""

    __slots__ = ()

    name = "udp"
    active = True

    async def discover(self, ctx: DiscoveryContext) -> list[DiscoveredHub]:
        from .client import async_discover_broadlink
        from .converter import make_did

        if not ctx.allow_active:
            return []
        hosts = [str(h.get("host") or "").strip() for h in ctx.hosts if h.get("host")]
        found = await async_discover_broadlink(hosts=hosts, timeout=ctx.timeout)
        return [
            DiscoveredHub(
                platform="broadlink",
                host=item.host,
                model=item.model,
                port=item.port,
                did=make_did(item.mac or item.host),
                name=item.name,
                transports=("lan",),
                source=self.name,
                properties={
                    "mac": item.mac,
                    "devtype": item.devtype,
                    "kind": item.kind,
                    "is_locked": item.is_locked,
                },
            )
            for item in found
        ]


class BroadlinkPlatform(Platform):
    """UniHome platform plugin for AUX / Broadlink LAN devices."""

    __slots__ = ("_ac_converter", "_catalog", "_discovery", "_plug_converter", "_specs")

    name = "broadlink"
    title = "AUX / Broadlink"
    version = "1"

    def __init__(self) -> None:
        from .converter import CONVERTER_AC, CONVERTER_PLUG, MODEL_AC, MODEL_PLUG

        self._ac_converter = CONVERTER_AC
        self._plug_converter = CONVERTER_PLUG
        self._specs = (
            TransportSpec(
                "lan",
                TransportKind.MIIO_LAN,
                self._make_lan,
                local=True,
                push=True,
                requires=("host",),
                description="Broadlink / AUX local LAN UDP protocol (port 80)",
            ),
        )
        self._discovery = (BroadlinkUdpDiscovery(),)
        self._catalog = DeviceCatalog(
            (
                DeviceModel(
                    model=MODEL_AC,
                    name="AUX / Broadlink LAN Air Conditioner",
                    vendor="AUX / Broadlink",
                    role="device",
                    family="AC",
                    protocol="udp",
                    transports=("lan",),
                    converter=self._ac_converter.name,
                    verified=True,
                ),
                DeviceModel(
                    model=MODEL_PLUG,
                    name="Broadlink Smart Plug",
                    vendor="Broadlink",
                    role="device",
                    family="Plug",
                    protocol="udp",
                    transports=("lan",),
                    converter=self._plug_converter.name,
                    verified=True,
                ),
            )
        )

    def transports(self) -> tuple[TransportSpec, ...]:
        return self._specs

    def discovery(self) -> tuple[BroadlinkUdpDiscovery, ...]:
        return self._discovery

    def catalog(self) -> DeviceCatalog:
        return self._catalog

    def converters(self) -> dict[str, Any]:
        return {
            self._ac_converter.name: self._ac_converter,
            self._plug_converter.name: self._plug_converter,
        }

    def _make_lan(self, bus: EventBus, opts: Mapping[str, Any], providers: Any) -> Transport:
        from . import protocol as P
        from .client import BroadlinkConfig
        from .transport import BroadlinkTransport

        port = int(opts.get("port") or P.BROADLINK_PORT)
        if not 1 <= port <= 65535:
            raise ValueError(f"broadlink port out of range: {port}")

        devtype = _parse_devtype(opts.get("devtype"), default=0x4E2A)
        cfg = BroadlinkConfig(
            host=str(opts["host"]).strip(),
            port=port,
            mac=str(opts.get("mac") or "").strip(),
            devtype=devtype,
            name=str(opts.get("name") or "").strip(),
            model=str(opts.get("model") or "").strip(),
            timeout=float(opts.get("timeout", 2.2)),
            poll_interval=float(opts.get("poll_interval", 4.0)),
            confirm_window=float(opts.get("confirm_window", 6.0)),
        )
        return BroadlinkTransport(bus, [cfg], spec_loader=extract_spec_loader(providers))


def _normalize_device_entry(raw: Mapping[str, Any]) -> dict[str, Any] | None:
    entry = normalize_lan_device_entry(
        raw,
        default_port=_DEFAULT_PORT,
        passthrough_keys=_PASSTHROUGH_KEYS,
    )
    if entry is not None and raw.get("devtype") not in (None, ""):
        entry["devtype"] = _parse_devtype(raw.get("devtype"))
    return entry


def entry_platform_options(options: Mapping[str, Any]) -> dict[str, Any] | None:
    """Convert ``options["broadlink"]`` into ``platforms["broadlink"]`` or ``None``."""
    return normalize_lan_platform_options(options, "broadlink", _normalize_device_entry)


def _platform_cls() -> type[Platform]:
    return BroadlinkPlatform


__getattr__ = make_platform_getattr(__name__, globals(), _EXPORTS, _platform_cls)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
