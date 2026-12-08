"""Philips Hue native local LAN platform plugin (CLIP v2/v1 + EventStream SSE)."""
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
    "HueBridgeClient": (".client", "HueBridgeClient"),
    "HueConfig": (".client", "HueConfig"),
    "async_pair_hue_bridge": (".client", "async_pair_hue_bridge"),
    "probe_hue_lan": (".client", "probe_hue_lan"),
    "BRIDGE_MODEL": (".converter", "BRIDGE_MODEL"),
    "DID_PREFIX": (".converter", "DID_PREFIX"),
    "HueConverter": (".converter", "HueConverter"),
    "MODEL": (".converter", "MODEL"),
    "SPEC_DOC": (".converter", "SPEC_DOC"),
    "URN": (".converter", "URN"),
    "DEFAULT_HTTP_PORT": (".protocol", "DEFAULT_HTTP_PORT"),
    "DEFAULT_PORT": (".protocol", "DEFAULT_PORT"),
    "HueAuthError": (".protocol", "HueAuthError"),
    "HueDiscoveryInfo": (".protocol", "HueDiscoveryInfo"),
    "HueProtocolError": (".protocol", "HueProtocolError"),
    "SERVICE_TYPE": (".protocol", "SERVICE_TYPE"),
    "async_discover_hue": (".protocol", "async_discover_hue"),
    "kelvin_to_mirek": (".protocol", "kelvin_to_mirek"),
    "mirek_to_kelvin": (".protocol", "mirek_to_kelvin"),
    "parse_mdns_hue_packet": (".protocol", "parse_mdns_hue_packet"),
    "rgb_to_xy": (".protocol", "rgb_to_xy"),
    "xy_to_rgb": (".protocol", "xy_to_rgb"),
    "HueTransport": (".transport", "HueTransport"),
}

__all__ = [
    *list(_EXPORTS),
    "HueMdnsDiscovery",
    "HuePlatform",
    "entry_platform_options",
    "platform",
]

_PASSTHROUGH_KEYS = (
    "bridge_id",
    "mac",
    "model",
    "name",
    "timeout",
    "poll_interval",
    "confirm_window",
)


class HueMdnsDiscovery:
    """Browse-only mDNS ``_hue._tcp.local.`` bridge discovery."""

    name = "mdns"
    active = True

    async def discover(self, ctx: DiscoveryContext) -> list[DiscoveredHub]:
        from .protocol import async_discover_hue

        ep_factory = ctx.extra.get("create_datagram_endpoint")
        found = await async_discover_hue(
            timeout=min(ctx.timeout, 2.0),
            create_datagram_endpoint=ep_factory,
        )
        return [
            DiscoveredHub(
                platform="hue",
                host=item.host,
                model=item.model_id or "BSB002",
                port=item.port,
                did=f"hue:bridge:{item.bridge_id or item.mac or item.host}",
                name=item.name,
                transports=("lan",),
                source=self.name,
                properties={
                    "bridge_id": item.bridge_id,
                    "model_id": item.model_id,
                    "mac": item.mac,
                    "use_ssl": item.use_ssl,
                },
            )
            for item in found
        ]


class HuePlatform(Platform):
    """UniHome platform plugin for Philips Hue Bridges over local LAN."""

    name = "hue"
    title = "Philips Hue"
    version = "1"

    def __init__(self) -> None:
        from .converter import BRIDGE_MODEL, MODEL, HueConverter

        self._converter = HueConverter()
        self._specs = (
            TransportSpec(
                "lan",
                TransportKind.MIIO_LAN,
                self._make_lan,
                local=True,
                push=True,
                requires=("host", "key"),
                description="Philips Hue Bridge local CLIP v2/v1 + EventStream SSE",
            ),
        )
        self._discovery = (HueMdnsDiscovery(),)
        self._catalog = DeviceCatalog(
            (
                DeviceModel(
                    model=MODEL,
                    name="Philips Hue Light",
                    vendor="Philips Hue",
                    role="device",
                    family="Hue",
                    protocol="hue",
                    transports=("lan",),
                    converter=self._converter.name,
                    verified=True,
                ),
                DeviceModel(
                    model=BRIDGE_MODEL,
                    name="Philips Hue Bridge",
                    vendor="Philips Hue",
                    role="hub",
                    family="Hue Bridge",
                    protocol="hue",
                    transports=("lan",),
                    converter=None,
                    aliases=("BSB001", "BSB002", "BSB003"),
                    verified=True,
                ),
            )
        )

    def transports(self) -> tuple[TransportSpec, ...]:
        return self._specs

    def discovery(self) -> tuple[HueMdnsDiscovery, ...]:
        return self._discovery

    def catalog(self) -> DeviceCatalog:
        return self._catalog

    def converters(self) -> dict[str, Any]:
        return {self._converter.name: self._converter}

    def _make_lan(self, bus: EventBus, opts: Mapping[str, Any], providers: Any) -> Transport:
        from .client import HueConfig
        from .protocol import DEFAULT_HTTP_PORT, DEFAULT_PORT
        from .transport import HueTransport

        raw_port = opts.get("port")
        use_ssl = bool(
            opts.get(
                "use_ssl",
                int(raw_port) != DEFAULT_HTTP_PORT if raw_port is not None else True,
            )
        )
        port = int(raw_port or (DEFAULT_PORT if use_ssl else DEFAULT_HTTP_PORT))
        if not 1 <= port <= 65535:
            raise ValueError(f"hue port out of range: {port}")

        key = str(opts.get("key") or opts.get("api_key") or opts.get("username") or "").strip()
        cfg = HueConfig(
            host=str(opts["host"]).strip(),
            port=port,
            key=key,
            bridge_id=str(opts.get("bridge_id") or "").strip(),
            mac=str(opts.get("mac") or "").strip(),
            model=str(opts.get("model") or "").strip(),
            name=str(opts.get("name") or "").strip(),
            use_ssl=use_ssl,
            timeout=float(opts.get("timeout", 5.0)),
            poll_interval=float(opts.get("poll_interval", 15.0)),
            confirm_window=float(opts.get("confirm_window", 6.0)),
        )
        return HueTransport(bus, [cfg], spec_loader=extract_spec_loader(providers))


def _normalize_bridge_entry(raw: Mapping[str, Any]) -> dict[str, Any] | None:
    from .protocol import DEFAULT_HTTP_PORT, DEFAULT_PORT

    if raw.get("enabled") is False:
        return None
    host = str(raw.get("host") or "").strip()
    key = str(raw.get("key") or raw.get("api_key") or raw.get("username") or "").strip()
    if not host or not key:
        return None
    raw_port = raw.get("port")
    use_ssl = bool(
        raw.get(
            "use_ssl",
            int(raw_port) != DEFAULT_HTTP_PORT if raw_port is not None else True,
        )
    )
    port = int(raw_port or (DEFAULT_PORT if use_ssl else DEFAULT_HTTP_PORT))
    entry: dict[str, Any] = {
        "host": host,
        "port": port,
        "key": key,
        "use_ssl": use_ssl,
    }
    for k in _PASSTHROUGH_KEYS:
        if k in raw and raw[k] not in (None, ""):
            entry[k] = raw[k]
    return entry


def entry_platform_options(options: Mapping[str, Any]) -> dict[str, Any] | None:
    """Convert ``options["hue"]`` into ``platforms["hue"]`` or ``None`` if disabled/incomplete."""
    raw = options.get("hue")
    if isinstance(raw, Mapping) and "bridges" in raw and "devices" not in raw:
        options = {**options, "hue": {**raw, "devices": raw["bridges"]}}
    return normalize_lan_platform_options(options, "hue", _normalize_bridge_entry)


def __getattr__(name: str) -> Any:
    if name == "platform":
        val = HuePlatform()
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
