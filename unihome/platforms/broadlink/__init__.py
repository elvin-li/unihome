"""Native Broadlink / AUX local LAN-direct platform plugin (UDP port 80)."""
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
    ".client": ("BroadlinkConfig", "BroadlinkDiscoveryInfo", "BroadlinkLanClient", "async_discover_broadlink", "probe_broadlink_lan"),
    ".converter": ("BroadlinkAcConverter", "BroadlinkPlugConverter", "DID_PREFIX", "MODEL_AC", "MODEL_PLUG", "SPEC_DOC_AC", "SPEC_DOC_PLUG", "URN_AC", "URN_PLUG"),
    ".protocol": ("BROADLINK_PORT", "BroadlinkProtocolError"),
    ".transport": ("BroadlinkTransport",),
})

__all__ = sorted({*_EXPORTS, "BroadlinkPlatform", "BroadlinkUdpDiscovery", "entry_platform_options", "platform"})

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


class BroadlinkPlatform(SimpleLanPlatformMixin, Platform):
    """UniHome platform plugin for AUX / Broadlink LAN devices."""

    __slots__ = ("_catalog", "_converters", "_discovery", "_specs")

    name = "broadlink"
    title = "AUX / Broadlink"

    def __init__(self) -> None:
        from .converter import CONVERTER_AC, CONVERTER_PLUG, MODEL_AC, MODEL_PLUG

        self._setup_lan(
            {CONVERTER_AC.name: CONVERTER_AC, CONVERTER_PLUG.name: CONVERTER_PLUG},
            transport_desc="Broadlink / AUX local LAN UDP protocol (port 80)",
            discovery=(BroadlinkUdpDiscovery(),),
            models=(
                DeviceModel(
                    model=MODEL_AC,
                    name="AUX / Broadlink LAN Air Conditioner",
                    vendor="AUX / Broadlink",
                    role="device",
                    family="AC",
                    protocol="udp",
                    transports=("lan",),
                    converter=CONVERTER_AC.name,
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
                    converter=CONVERTER_PLUG.name,
                    verified=True,
                ),
            ),
        )

    def _make_lan(self, bus: EventBus, opts: Mapping[str, Any], providers: Any) -> Transport:
        from . import protocol as P
        from .client import BroadlinkConfig
        from .transport import BroadlinkTransport

        port = coerce_strict_port(opts.get("port"), P.BROADLINK_PORT, "broadlink")
        devtype = _parse_devtype(opts.get("devtype"), default=0x4E2A)
        cfg = BroadlinkConfig(
            host=str(opts["host"]).strip(),
            port=port,
            mac=str(opts.get("mac") or "").strip(),
            devtype=devtype,
            name=str(opts.get("name") or "").strip(),
            model=str(opts.get("model") or "").strip(),
            timeout=coerce_finite_float(opts.get("timeout"), 2.2, min_value=0.1, name="broadlink timeout"),
            poll_interval=coerce_finite_float(opts.get("poll_interval"), 4.0, min_value=0.5, name="broadlink poll_interval"),
            confirm_window=coerce_finite_float(opts.get("confirm_window"), 6.0, min_value=0.0, name="broadlink confirm_window"),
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


def __getattr__(name: str) -> Any:
    return resolve_lazy_export(__name__, globals(), name, _EXPORTS, lambda: BroadlinkPlatform)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
