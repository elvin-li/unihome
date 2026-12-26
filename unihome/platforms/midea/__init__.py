"""Midea native LAN-direct platform plugin (V2 0x5A5A & V3 0x8370)."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from unihome.core.bus import EventBus
from unihome.platforms._lan_common import (
    SimpleLanPlatformMixin,
    coerce_finite_float,
    coerce_strict_port,
    expand_exports,
    extract_spec_loader,
    normalize_lan_device_entry,
    normalize_lan_platform_options,
    resolve_lazy_export,
)
from unihome.platforms.base import (
    DeviceModel,
    DiscoveredHub,
    DiscoveryContext,
    Platform,
)
from unihome.transports.base import Transport

_EXPORTS = expand_exports({
    ".client": ("MideaConfig", "MideaLanClient", "async_discover_midea", "probe_midea_lan"),
    ".converter": ("DID_PREFIX", "MODEL_AC", "MODEL_CC", "SPEC_DOC_AC", "SPEC_DOC_CC", "URN_AC", "URN_CC", "MideaAcConverter", "MideaCcConverter"),
    ".protocol": ("DeviceType", "CCControlId"),
    ".security": ("MideaProtocolError", "MideaAuthError"),
    ".transport": ("MideaTransport",),
})

__all__ = sorted({*_EXPORTS, "MideaPlatform", "MideaUdpDiscovery", "entry_platform_options", "platform"})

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


class MideaPlatform(SimpleLanPlatformMixin, Platform):
    """UniHome platform plugin for Midea LAN-direct appliances."""

    __slots__ = ("_catalog", "_converters", "_discovery", "_specs")

    name = "midea"
    title = "Midea"

    def __init__(self) -> None:
        from .converter import CONVERTER_AC, CONVERTER_CC, MODEL_AC, MODEL_CC

        self._setup_lan(
            {CONVERTER_AC.name: CONVERTER_AC, CONVERTER_CC.name: CONVERTER_CC},
            transport_desc="Midea local LAN protocol (V2 0x5A5A / V3 0x8370)",
            discovery=(MideaUdpDiscovery(),),
            models=(
                DeviceModel(
                    model=MODEL_AC,
                    name="Midea Residential Air Conditioner",
                    vendor="Midea",
                    role="device",
                    family="AC",
                    protocol="wifi",
                    transports=("lan",),
                    converter=CONVERTER_AC.name,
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
                    converter=CONVERTER_CC.name,
                    verified=True,
                ),
            ),
        )

    def _make_lan(self, bus: EventBus, opts: Mapping[str, Any], providers: Any) -> Transport:
        from . import security as S
        from .client import MideaConfig
        from .transport import MideaTransport

        port = coerce_strict_port(opts.get("port"), S.DEFAULT_PORT, "midea")

        raw_ver = opts.get("version")
        if isinstance(raw_ver, bool):
            raise ValueError("midea version cannot be bool")
        version = int(raw_ver) if raw_ver not in (None, "") else None
        raw_is_fe = opts.get("is_fe")
        is_fe = None if raw_is_fe is None else bool(raw_is_fe)

        raw_did = opts.get("device_id")
        if isinstance(raw_did, bool):
            raise ValueError("midea device_id cannot be bool")
        device_id = (
            int(raw_did.strip(), 0)
            if isinstance(raw_did, str) and raw_did.strip()
            else int(raw_did or 0)
        )

        cfg = MideaConfig(
            host=str(opts["host"]).strip(),
            port=port,
            device_id=device_id,
            device_type=_parse_device_type(opts.get("device_type")),
            version=version,
            token=str(opts.get("token") or "").strip(),
            key=str(opts.get("key") or "").strip(),
            name=str(opts.get("name") or "").strip(),
            sn=str(opts.get("sn") or "").strip(),
            ssid=str(opts.get("ssid") or "").strip(),
            is_fe=is_fe,
            timeout=coerce_finite_float(opts.get("timeout"), 2.5, min_value=0.1, name="midea timeout"),
        )
        return MideaTransport(
            bus,
            [cfg],
            spec_loader=extract_spec_loader(providers),
            poll_interval=coerce_finite_float(opts.get("poll_interval"), 4.0, min_value=0.5, name="midea poll_interval"),
            readback_delay=coerce_finite_float(opts.get("readback_delay"), 0.4, min_value=0.0, name="midea readback_delay"),
            confirm_window=coerce_finite_float(opts.get("confirm_window"), 6.0, min_value=0.0, name="midea confirm_window"),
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


def __getattr__(name: str) -> Any:
    return resolve_lazy_export(__name__, globals(), name, _EXPORTS, lambda: MideaPlatform)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
