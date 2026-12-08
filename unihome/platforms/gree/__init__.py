"""Gree Wi-Fi local LAN (UDP 7000) platform plugin."""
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
    "CipherV1": (".cipher", "CipherV1"),
    "CipherV2": (".cipher", "CipherV2"),
    "GENERIC_KEY_V1": (".cipher", "GENERIC_KEY_V1"),
    "GENERIC_KEY_V2": (".cipher", "GENERIC_KEY_V2"),
    "create_cipher": (".cipher", "create_cipher"),
    "GreeConfig": (".client", "GreeConfig"),
    "GreeLanClient": (".client", "GreeLanClient"),
    "async_discover_gree": (".client", "async_discover_gree"),
    "probe_gree_lan": (".client", "probe_gree_lan"),
    "DID_PREFIX": (".converter", "DID_PREFIX"),
    "GreeConverter": (".converter", "GreeConverter"),
    "MODEL": (".converter", "MODEL"),
    "SPEC_DOC": (".converter", "SPEC_DOC"),
    "URN": (".converter", "URN"),
    "decode_status": (".converter", "decode_status"),
    "encode_commands": (".converter", "encode_commands"),
    "ALL_PROBE_COLS": (".protocol", "ALL_PROBE_COLS"),
    "CORE_COLS": (".protocol", "CORE_COLS"),
    "DEFAULT_PORT": (".protocol", "DEFAULT_PORT"),
    "EXT_COLS": (".protocol", "EXT_COLS"),
    "GreeDeviceDiscovery": (".protocol", "GreeDeviceDiscovery"),
    "GreeSubDevice": (".protocol", "GreeSubDevice"),
    "SUB_GATEWAY_MIDS": (".protocol", "SUB_GATEWAY_MIDS"),
    "GreeTransport": (".transport", "GreeTransport"),
}

__all__ = [
    "ALL_PROBE_COLS",
    "CORE_COLS",
    "DEFAULT_PORT",
    "DID_PREFIX",
    "EXT_COLS",
    "GENERIC_KEY_V1",
    "GENERIC_KEY_V2",
    "MODEL",
    "SPEC_DOC",
    "SUB_GATEWAY_MIDS",
    "URN",
    "CipherV1",
    "CipherV2",
    "GreeConfig",
    "GreeConverter",
    "GreeDeviceDiscovery",
    "GreeDiscovery",
    "GreeLanClient",
    "GreePlatform",
    "GreeSubDevice",
    "GreeTransport",
    "async_discover_gree",
    "create_cipher",
    "decode_status",
    "encode_commands",
    "entry_platform_options",
    "platform",
    "probe_gree_lan",
]


class GreeDiscovery:
    """Active UDP 7000 discovery for Gree Wi-Fi devices."""

    name = "gree"
    active = True

    async def discover(self, ctx: DiscoveryContext) -> list[DiscoveredHub]:
        from .client import async_discover_gree
        from .converter import MODEL, make_did
        from .protocol import DEFAULT_PORT

        if not ctx.allow_active:
            return []
        hosts = [str(h.get("host") or "").strip() for h in ctx.hosts if h.get("host")]
        found = await async_discover_gree(hosts=hosts, timeout=min(float(ctx.timeout), 2.5))
        return [
            DiscoveredHub(
                platform="gree",
                host=dev.host,
                model=MODEL,
                port=dev.port or DEFAULT_PORT,
                did=make_did(dev.mac),
                name=dev.name or f"Gree {dev.mac[-4:].upper()}",
                transports=("lan",),
                source="udp_scan",
                properties={
                    "mac": dev.mac,
                    "mid": dev.mid,
                    "ver": dev.ver,
                    "vendor_model": dev.model,
                    "sub_cnt": dev.sub_cnt,
                    "cipher": dev.cipher_ver,
                },
            )
            for dev in found
        ]


class GreePlatform(Platform):
    """UniHome platform plugin for Gree local LAN (UDP 7000) devices."""

    name = "gree"
    title = "Gree"
    version = "1"

    def __init__(self) -> None:
        from .converter import MODEL, GreeConverter

        self._specs = (
            TransportSpec(
                "lan",
                TransportKind.MIIO_LAN,
                self._make_lan,
                local=True,
                push=False,
                requires=("host",),
                description="Gree Wi-Fi local LAN protocol (UDP 7000)",
            ),
        )
        self._discovery = (GreeDiscovery(),)
        self._converter = GreeConverter()
        self._catalog = DeviceCatalog(
            (
                DeviceModel(
                    model=MODEL,
                    name="Gree Wi-Fi Air Conditioner",
                    vendor="Gree",
                    role="device",
                    family="AC",
                    protocol="wifi",
                    transports=("lan",),
                    converter=self._converter.name,
                ),
            )
        )

    def transports(self) -> tuple[TransportSpec, ...]:
        return self._specs

    def discovery(self) -> tuple[GreeDiscovery, ...]:
        return self._discovery

    def catalog(self) -> DeviceCatalog:
        return self._catalog

    def converters(self) -> dict[str, Any]:
        return {self._converter.name: self._converter}

    def _make_lan(self, bus: EventBus, opts: Mapping[str, Any], providers: Any) -> Transport:
        from .client import GreeConfig
        from .protocol import DEFAULT_PORT
        from .transport import GreeTransport

        port = int(opts.get("port") or DEFAULT_PORT)
        if not 1 <= port <= 65535:
            raise ValueError(f"gree port out of range: {port}")
        raw_ver = opts.get("cipher_version", opts.get("cipher"))
        cipher_ver = int(raw_ver) if raw_ver not in (None, "") else None
        cfg = GreeConfig(
            host=str(opts["host"]).strip(),
            port=port,
            mac=str(opts.get("mac") or "").strip(),
            name=str(opts.get("name") or "").strip(),
            model=str(opts.get("model") or "").strip(),
            mid=str(opts.get("mid") or "").strip(),
            ver=str(opts.get("ver") or "").strip(),
            key=str(opts.get("key") or ""),
            cipher_version=cipher_ver,
            timeout=float(opts.get("timeout", 2.0)),
            poll_interval=float(opts.get("poll_interval", 4.0)),
            confirm_delay=float(opts.get("confirm_delay", 0.4)),
        )
        return GreeTransport(
            bus,
            cfg,
            spec_loader=extract_spec_loader(providers),
            poll_interval=cfg.poll_interval,
            confirm_delay=cfg.confirm_delay,
        )


def _normalize_device_entry(raw: Mapping[str, Any], default_port: int) -> dict[str, Any] | None:
    if raw.get("enabled") is False:
        return None
    host = str(raw.get("host") or "").strip()
    if not host:
        return None
    entry: dict[str, Any] = {
        "host": host,
        "port": int(raw.get("port") or default_port),
    }
    for key in ("mac", "name", "model", "mid", "ver", "key"):
        val = str(raw.get(key) or "").strip()
        if val:
            entry[key] = val
    for key in ("cipher_version", "cipher", "timeout", "poll_interval", "confirm_delay", "priority"):
        if raw.get(key) not in (None, ""):
            entry[key] = raw[key]
    return entry


def entry_platform_options(options: Mapping[str, Any]) -> dict[str, Any] | None:
    """Convert ``options["gree"]`` into ``platforms["gree"]`` or ``None`` if disabled/empty."""
    from .protocol import DEFAULT_PORT

    def _norm(item: Mapping[str, Any]) -> dict[str, Any] | None:
        return _normalize_device_entry(item, DEFAULT_PORT)

    raw = options.get("gree")
    if isinstance(raw, Mapping) and raw.get("enabled") is not False and not isinstance(raw.get("devices"), list):
        if isinstance(raw.get("hosts"), list):
            devices = [
                {"host": item.strip()} if isinstance(item, str) and item.strip() else item
                for item in raw["hosts"]
            ]
            return normalize_lan_platform_options({"gree": {"devices": devices}}, "gree", _norm)
        transports = raw.get("transports")
        if isinstance(transports, Mapping) and isinstance(transports.get("lan"), list):
            return normalize_lan_platform_options({"gree": {"devices": transports["lan"]}}, "gree", _norm)
    return normalize_lan_platform_options(options, "gree", _norm)


def __getattr__(name: str) -> Any:
    if name == "platform":
        val = GreePlatform()
        globals()["platform"] = val
        return val
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    sub = target[0]
    if sub == ".cipher":
        from . import cipher as mod
    elif sub == ".client":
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
