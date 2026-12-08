"""Shelly Gen1/Gen2/Gen3 native LAN-direct platform plugin."""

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
    "ShellyConfig": (".client", "ShellyConfig"),
    "ShellyLanClient": (".client", "ShellyLanClient"),
    "probe_shelly_lan": (".client", "probe_shelly_lan"),
    "DID_PREFIX": (".converter", "DID_PREFIX"),
    "LIGHT_SPEC_DOC": (".converter", "LIGHT_SPEC_DOC"),
    "MODEL": (".converter", "MODEL"),
    "MODEL_LIGHT": (".converter", "MODEL_LIGHT"),
    "MODEL_PLUG": (".converter", "MODEL_PLUG"),
    "PLUG_SPEC_DOC": (".converter", "PLUG_SPEC_DOC"),
    "SPEC_DOC": (".converter", "SPEC_DOC"),
    "ShellyConverter": (".converter", "ShellyConverter"),
    "URN": (".converter", "URN"),
    "URN_LIGHT": (".converter", "URN_LIGHT"),
    "URN_PLUG": (".converter", "URN_PLUG"),
    "DEFAULT_PORT": (".protocol", "DEFAULT_PORT"),
    "SERVICE_TYPE": (".protocol", "SERVICE_TYPE"),
    "ShellyAuthError": (".protocol", "ShellyAuthError"),
    "ShellyDiscoveryInfo": (".protocol", "ShellyDiscoveryInfo"),
    "ShellyProtocolError": (".protocol", "ShellyProtocolError"),
    "async_discover_shelly": (".protocol", "async_discover_shelly"),
    "parse_mdns_shelly_packet": (".protocol", "parse_mdns_shelly_packet"),
    "parse_shelly_info": (".protocol", "parse_shelly_info"),
    "ShellyTransport": (".transport", "ShellyTransport"),
}

__all__ = [
    "DEFAULT_PORT",
    "DID_PREFIX",
    "LIGHT_SPEC_DOC",
    "MODEL",
    "MODEL_LIGHT",
    "MODEL_PLUG",
    "PLUG_SPEC_DOC",
    "SERVICE_TYPE",
    "SPEC_DOC",
    "URN",
    "URN_LIGHT",
    "URN_PLUG",
    "ShellyAuthError",
    "ShellyConfig",
    "ShellyConverter",
    "ShellyDiscoveryInfo",
    "ShellyLanClient",
    "ShellyMdnsDiscovery",
    "ShellyPlatform",
    "ShellyProtocolError",
    "ShellyTransport",
    "async_discover_shelly",
    "entry_platform_options",
    "parse_mdns_shelly_packet",
    "parse_shelly_info",
    "platform",
    "probe_shelly_lan",
]

_PASSTHROUGH_KEYS = (
    "password",
    "username",
    "gen",
    "mac",
    "device_id",
    "model",
    "name",
    "timeout",
    "poll_interval",
    "confirm_window",
)


class ShellyMdnsDiscovery:
    """Browse-only mDNS ``_shelly._tcp.local.`` discovery."""

    name = "mdns"
    active = True

    async def discover(self, ctx: DiscoveryContext) -> list[DiscoveredHub]:
        from .converter import make_did, model_for_kind
        from .protocol import async_discover_shelly

        found = await async_discover_shelly(timeout=min(ctx.timeout, 2.0))
        return [
            DiscoveredHub(
                platform="shelly",
                host=item.host,
                model=model_for_kind(item.kind)[0],
                port=item.port,
                did=make_did(item.device_id or item.mac or item.host),
                name=item.name,
                transports=("lan",),
                source=self.name,
                properties={
                    "device_id": item.device_id,
                    "mac": item.mac,
                    "model": item.model,
                    "app": item.app,
                    "gen": item.gen,
                    "fw_id": item.fw_id,
                    "auth_en": item.auth_en,
                    "kind": item.kind,
                },
            )
            for item in found
        ]


class ShellyPlatform(Platform):
    """UniHome platform plugin for Shelly Gen1/Gen2/Gen3 local LAN devices."""

    name = "shelly"
    title = "Shelly"
    version = "1"

    def __init__(self) -> None:
        from .converter import MODEL_LIGHT, MODEL_PLUG, ShellyConverter

        self._converter = ShellyConverter()
        self._specs = (
            TransportSpec(
                "lan",
                TransportKind.MIIO_LAN,
                self._make_lan,
                local=True,
                push=True,
                requires=("host",),
                description="Shelly Gen1/Gen2/Gen3 local LAN HTTP/RPC API",
            ),
        )
        self._discovery = (ShellyMdnsDiscovery(),)
        self._catalog = DeviceCatalog(
            (
                DeviceModel(
                    model=MODEL_PLUG,
                    name="Shelly LAN Smart Plug / Switch",
                    vendor="Shelly",
                    role="device",
                    family="Switch",
                    protocol="http",
                    transports=("lan",),
                    converter=self._converter.name,
                    verified=True,
                ),
                DeviceModel(
                    model=MODEL_LIGHT,
                    name="Shelly LAN Light / Dimmer",
                    vendor="Shelly",
                    role="device",
                    family="Light",
                    protocol="http",
                    transports=("lan",),
                    converter=self._converter.name,
                    verified=True,
                ),
            )
        )

    def transports(self) -> tuple[TransportSpec, ...]:
        return self._specs

    def discovery(self) -> tuple[ShellyMdnsDiscovery, ...]:
        return self._discovery

    def catalog(self) -> DeviceCatalog:
        return self._catalog

    def converters(self) -> dict[str, Any]:
        return {self._converter.name: self._converter}

    def _make_lan(self, bus: EventBus, opts: Mapping[str, Any], providers: Any) -> Transport:
        from .client import ShellyConfig
        from .protocol import DEFAULT_PORT
        from .transport import ShellyTransport

        port = int(opts.get("port") or DEFAULT_PORT)
        if not 1 <= port <= 65535:
            raise ValueError(f"shelly port out of range: {port}")

        cfg = ShellyConfig(
            host=str(opts["host"]).strip(),
            port=port,
            password=str(opts.get("password") or "").strip(),
            username=str(opts.get("username") or "admin").strip() or "admin",
            gen=int(opts.get("gen") or 0),
            mac=str(opts.get("mac") or "").strip(),
            device_id=str(opts.get("device_id") or "").strip(),
            model=str(opts.get("model") or "").strip(),
            name=str(opts.get("name") or "").strip(),
            timeout=float(opts.get("timeout", 4.0)),
            poll_interval=float(opts.get("poll_interval", 4.0)),
            confirm_window=float(opts.get("confirm_window", 6.0)),
        )
        loader = extract_spec_loader(providers)
        return ShellyTransport(bus, [cfg], spec_loader=loader)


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
    """Convert ``options['shelly']`` into ``platforms['shelly']`` or ``None`` if disabled."""
    return normalize_lan_platform_options(options, "shelly", _normalize_device_entry)


def __getattr__(name: str) -> Any:
    if name == "platform":
        val = ShellyPlatform()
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
