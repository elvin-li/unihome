"""Native Broadlink / AUX local LAN-direct platform plugin (UDP port 80)."""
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
    "BroadlinkAcConverter",
    "BroadlinkConfig",
    "BroadlinkDiscoveryInfo",
    "BroadlinkLanClient",
    "BroadlinkPlatform",
    "BroadlinkPlugConverter",
    "BroadlinkProtocolError",
    "BroadlinkTransport",
    "BroadlinkUdpDiscovery",
    "DID_PREFIX",
    "MODEL_AC",
    "MODEL_PLUG",
    "SPEC_DOC_AC",
    "SPEC_DOC_PLUG",
    "URN_AC",
    "URN_PLUG",
    "async_discover_broadlink",
    "entry_platform_options",
    "platform",
    "probe_broadlink_lan",
]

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

    name = "udp"
    active = True

    async def discover(self, ctx: DiscoveryContext) -> list[DiscoveredHub]:
        from .client import async_discover_broadlink
        from .converter import make_did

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

    name = "broadlink"
    title = "AUX / Broadlink"
    version = "1"

    def __init__(self) -> None:
        from .converter import (
            MODEL_AC,
            MODEL_PLUG,
            BroadlinkAcConverter,
            BroadlinkPlugConverter,
        )

        self._ac_converter = BroadlinkAcConverter()
        self._plug_converter = BroadlinkPlugConverter()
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
        loader = getattr(providers, "spec_loader", None) if providers is not None else None
        if loader is None and isinstance(providers, Mapping):
            loader = providers.get("spec_loader")
        return BroadlinkTransport(bus, [cfg], spec_loader=loader)


def _normalize_device_entry(raw: Mapping[str, Any]) -> dict[str, Any] | None:
    from . import protocol as P

    if raw.get("enabled") is False:
        return None
    host = str(raw.get("host") or "").strip()
    if not host:
        return None
    entry: dict[str, Any] = {
        "host": host,
        "port": int(raw.get("port") or P.BROADLINK_PORT),
    }
    if raw.get("devtype") not in (None, ""):
        entry["devtype"] = _parse_devtype(raw.get("devtype"))
    for key in _PASSTHROUGH_KEYS:
        if key in raw and raw[key] not in (None, ""):
            entry[key] = raw[key]
    return entry


def entry_platform_options(options: Mapping[str, Any]) -> dict[str, Any] | None:
    """Convert ``options["broadlink"]`` into ``platforms["broadlink"]`` or ``None``."""
    raw = options.get("broadlink")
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
        val = BroadlinkPlatform()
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
