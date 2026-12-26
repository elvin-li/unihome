"""Gree Wi-Fi local LAN (UDP 7000) platform plugin."""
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
    DiscoveredHub,
    DiscoveryContext,
    Platform,
)
from unihome.transports.base import Transport

_EXPORTS = expand_exports({
    ".cipher": ("CipherV1", "CipherV2", "GENERIC_KEY_V1", "GENERIC_KEY_V2", "create_cipher"),
    ".client": ("GreeConfig", "GreeLanClient", "async_discover_gree", "probe_gree_lan"),
    ".converter": ("DID_PREFIX", "GreeConverter", "MODEL", "SPEC_DOC", "URN", "decode_status", "encode_commands"),
    ".protocol": ("ALL_PROBE_COLS", "CORE_COLS", "DEFAULT_PORT", "EXT_COLS", "GreeDeviceDiscovery", "GreeSubDevice", "SUB_GATEWAY_MIDS"),
    ".transport": ("GreeTransport",),
})

__all__ = sorted({*_EXPORTS, "GreeDiscovery", "GreePlatform", "entry_platform_options", "platform"})


_DEFAULT_PORT = 7000

_PASSTHROUGH_KEYS = ("cipher_version", "cipher", "timeout", "poll_interval", "confirm_delay", "priority")
_STRIP_STR_KEYS = ("mac", "name", "model", "mid", "ver", "key")


class GreeDiscovery:
    """Active UDP 7000 discovery for Gree Wi-Fi devices."""

    __slots__ = ()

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


class GreePlatform(SimpleLanPlatformMixin, Platform):
    """UniHome platform plugin for Gree local LAN (UDP 7000) devices."""

    __slots__ = ("_catalog", "_converters", "_discovery", "_specs")

    name = "gree"
    title = "Gree"

    def __init__(self) -> None:
        from .converter import CONVERTER, MODEL

        self._setup_single_lan(
            CONVERTER,
            transport_desc="Gree Wi-Fi local LAN protocol (UDP 7000)",
            discovery=(GreeDiscovery(),),
            push=False,
            model=MODEL,
            model_name="Gree Wi-Fi Air Conditioner",
            vendor="Gree",
            family="AC",
            protocol="wifi",
            verified=False,
        )

    def _make_lan(self, bus: EventBus, opts: Mapping[str, Any], providers: Any) -> Transport:
        from .client import GreeConfig
        from .protocol import DEFAULT_PORT
        from .transport import GreeTransport

        port = coerce_strict_port(opts.get("port"), DEFAULT_PORT, "gree")
        raw_ver = opts.get("cipher_version", opts.get("cipher"))
        if isinstance(raw_ver, bool):
            raise ValueError("gree cipher_version cannot be bool")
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
            timeout=coerce_finite_float(opts.get("timeout"), 2.0, min_value=0.1, name="gree timeout"),
            poll_interval=coerce_finite_float(opts.get("poll_interval"), 4.0, min_value=0.5, name="gree poll_interval"),
            confirm_delay=coerce_finite_float(opts.get("confirm_delay"), 0.4, min_value=0.0, name="gree confirm_delay"),
        )
        return GreeTransport(
            bus,
            cfg,
            spec_loader=extract_spec_loader(providers),
            poll_interval=cfg.poll_interval,
            confirm_delay=cfg.confirm_delay,
        )


def _normalize_device_entry(raw: Mapping[str, Any]) -> dict[str, Any] | None:
    return normalize_lan_device_entry(
        raw,
        default_port=_DEFAULT_PORT,
        passthrough_keys=_PASSTHROUGH_KEYS,
        strip_str_keys=_STRIP_STR_KEYS,
    )


def entry_platform_options(options: Mapping[str, Any]) -> dict[str, Any] | None:
    """Convert ``options["gree"]`` into ``platforms["gree"]`` or ``None`` if disabled/empty."""
    raw = options.get("gree")
    if isinstance(raw, Mapping) and raw.get("enabled") is not False and not isinstance(raw.get("devices"), list):
        if isinstance(raw.get("hosts"), list):
            devices = [
                {"host": item.strip()} if isinstance(item, str) and item.strip() else item
                for item in raw["hosts"]
            ]
            return normalize_lan_platform_options({"gree": {"devices": devices}}, "gree", _normalize_device_entry)
        transports = raw.get("transports")
        if isinstance(transports, Mapping) and isinstance(transports.get("lan"), list):
            return normalize_lan_platform_options(
                {"gree": {"devices": transports["lan"]}}, "gree", _normalize_device_entry
            )
    return normalize_lan_platform_options(options, "gree", _normalize_device_entry)


def __getattr__(name: str) -> Any:
    return resolve_lazy_export(__name__, globals(), name, _EXPORTS, lambda: GreePlatform)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
