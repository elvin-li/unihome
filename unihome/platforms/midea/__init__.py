"""Midea native LAN-direct platform plugin (V2 0x5A5A & V3 0x8370)."""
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
    "MideaConfig": (".client", "MideaConfig"),
    "MideaLanClient": (".client", "MideaLanClient"),
    "async_discover_midea": (".client", "async_discover_midea"),
    "probe_midea_lan": (".client", "probe_midea_lan"),
    "DID_PREFIX": (".converter", "DID_PREFIX"),
    "MODEL_AC": (".converter", "MODEL_AC"),
    "MODEL_CC": (".converter", "MODEL_CC"),
    "SPEC_DOC_AC": (".converter", "SPEC_DOC_AC"),
    "SPEC_DOC_CC": (".converter", "SPEC_DOC_CC"),
    "URN_AC": (".converter", "URN_AC"),
    "URN_CC": (".converter", "URN_CC"),
    "MideaAcConverter": (".converter", "MideaAcConverter"),
    "MideaCcConverter": (".converter", "MideaCcConverter"),
    "DeviceType": (".protocol", "DeviceType"),
    "CCControlId": (".protocol", "CCControlId"),
    "MideaProtocolError": (".security", "MideaProtocolError"),
    "MideaAuthError": (".security", "MideaAuthError"),
    "MideaTransport": (".transport", "MideaTransport"),
}

__all__ = [
    "DID_PREFIX",
    "MODEL_AC",
    "MODEL_CC",
    "SPEC_DOC_AC",
    "SPEC_DOC_CC",
    "URN_AC",
    "URN_CC",
    "CCControlId",
    "DeviceType",
    "MideaAcConverter",
    "MideaAuthError",
    "MideaCcConverter",
    "MideaConfig",
    "MideaLanClient",
    "MideaPlatform",
    "MideaProtocolError",
    "MideaTransport",
    "MideaUdpDiscovery",
    "async_discover_midea",
    "entry_platform_options",
    "platform",
    "probe_midea_lan",
]

_DEFAULT_PORT = 6444

_PASSTHROUGH_KEYS = (
    "device_id",
    "device_type",
    "version",
    "token",
    "key",
    "name",
    "sn",
    "ssid",
    "is_fe",
    "timeout",
    "poll_interval",
    "readback_delay",
    "confirm_window",
)


def _parse_device_type(raw: Any) -> int:
    if raw is None or raw == "":
        return 0xAC
    if isinstance(raw, str):
        text = raw.strip().lower()
        if text in ("cc", "0xcc", "vrf"):
            return 0xCC
        if text in ("ac", "0xac"):
            return 0xAC
        return int(text, 0)
    return int(raw)


class MideaUdpDiscovery:
    """Active UDP port 6445 / 20086 discovery for Midea appliances."""

    __slots__ = ()

    name = "udp"
    active = True

    async def discover(self, ctx: DiscoveryContext) -> list[DiscoveredHub]:
        from .client import async_discover_midea
        from .converter import make_did, model_for_device_type

        if not ctx.allow_active:
            return []
        hosts = [str(h.get("host") or "").strip() for h in ctx.hosts if h.get("host")]
        found = await async_discover_midea(hosts=hosts, timeout=ctx.timeout)
        return [
            DiscoveredHub(
                platform="midea",
                host=item["ip"],
                model=model_for_device_type(item["device_type"]),
                port=int(item["port"]),
                did=make_did(item["device_id"] or item["sn"] or item["ip"]),
                name=item["ssid"] or f"Midea {item['device_id']}",
                transports=("lan",),
                source=self.name,
                properties=dict(item),
            )
            for item in found
        ]


class MideaPlatform(Platform):
    """UniHome platform plugin for Midea LAN-direct appliances."""

    __slots__ = ("_ac_converter", "_catalog", "_cc_converter", "_discovery", "_specs")

    name = "midea"
    title = "Midea"
    version = "1"

    def __init__(self) -> None:
        from .converter import CONVERTER_AC, CONVERTER_CC, MODEL_AC, MODEL_CC

        self._ac_converter = CONVERTER_AC
        self._cc_converter = CONVERTER_CC
        self._specs = (
            TransportSpec(
                "lan",
                TransportKind.MIIO_LAN,
                self._make_lan,
                local=True,
                push=True,
                requires=("host",),
                description="Midea local LAN protocol (V2 0x5A5A / V3 0x8370)",
            ),
        )
        self._discovery = (MideaUdpDiscovery(),)
        self._catalog = DeviceCatalog(
            (
                DeviceModel(
                    model=MODEL_AC,
                    name="Midea Residential Air Conditioner",
                    vendor="Midea",
                    role="device",
                    family="AC",
                    protocol="wifi",
                    transports=("lan",),
                    converter=self._ac_converter.name,
                    verified=True,
                ),
                DeviceModel(
                    model=MODEL_CC,
                    name="Midea Commercial / VRF Wired Panel",
                    vendor="Midea",
                    role="device",
                    family="CC",
                    protocol="wifi",
                    transports=("lan",),
                    converter=self._cc_converter.name,
                    verified=True,
                ),
            )
        )

    def transports(self) -> tuple[TransportSpec, ...]:
        return self._specs

    def discovery(self) -> tuple[MideaUdpDiscovery, ...]:
        return self._discovery

    def catalog(self) -> DeviceCatalog:
        return self._catalog

    def converters(self) -> dict[str, Any]:
        return {
            self._ac_converter.name: self._ac_converter,
            self._cc_converter.name: self._cc_converter,
        }

    def _make_lan(self, bus: EventBus, opts: Mapping[str, Any], providers: Any) -> Transport:
        from . import security as S
        from .client import MideaConfig
        from .transport import MideaTransport

        port = int(opts.get("port") or S.DEFAULT_PORT)
        if not 1 <= port <= 65535:
            raise ValueError(f"midea port out of range: {port}")

        raw_ver = opts.get("version")
        version = int(raw_ver) if raw_ver not in (None, "") else None
        raw_is_fe = opts.get("is_fe")
        is_fe = None if raw_is_fe is None else bool(raw_is_fe)

        cfg = MideaConfig(
            host=str(opts["host"]).strip(),
            port=port,
            device_id=int(opts.get("device_id") or 0),
            device_type=_parse_device_type(opts.get("device_type")),
            version=version,
            token=str(opts.get("token") or "").strip(),
            key=str(opts.get("key") or "").strip(),
            name=str(opts.get("name") or "").strip(),
            sn=str(opts.get("sn") or "").strip(),
            ssid=str(opts.get("ssid") or "").strip(),
            is_fe=is_fe,
            timeout=float(opts.get("timeout", 2.5)),
        )
        return MideaTransport(
            bus,
            [cfg],
            spec_loader=extract_spec_loader(providers),
            poll_interval=float(opts.get("poll_interval", 4.0)),
            readback_delay=float(opts.get("readback_delay", 0.4)),
            confirm_window=float(opts.get("confirm_window", 6.0)),
        )


def _normalize_device_entry(raw: Mapping[str, Any]) -> dict[str, Any] | None:
    return normalize_lan_device_entry(
        raw,
        default_port=_DEFAULT_PORT,
        passthrough_keys=_PASSTHROUGH_KEYS,
    )


def entry_platform_options(options: Mapping[str, Any]) -> dict[str, Any] | None:
    """Convert ``options["midea"]`` into ``platforms["midea"]`` or ``None`` if disabled."""
    return normalize_lan_platform_options(options, "midea", _normalize_device_entry)


def _platform_cls() -> type[Platform]:
    return MideaPlatform


__getattr__ = make_platform_getattr(__name__, globals(), _EXPORTS, _platform_cls)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
