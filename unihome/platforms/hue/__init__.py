"""Philips Hue native local LAN platform plugin (CLIP v2/v1 + EventStream SSE)."""
from __future__ import annotations

from collections.abc import Mapping
import contextlib
from typing import Any

from unihome.core.bus import EventBus
from unihome.platforms._lan_common import (
    SimpleLanPlatformMixin,
    coerce_port,
    coerce_strict_port,
    expand_exports,
    extract_spec_loader,
    norm_mac_colon,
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
    ".client": ("HueBridgeClient", "HueConfig", "async_pair_hue_bridge", "probe_hue_lan"),
    ".converter": ("BRIDGE_MODEL", "DID_PREFIX", "HueConverter", "MODEL", "SPEC_DOC", "URN"),
    ".protocol": ("DEFAULT_HTTP_PORT", "DEFAULT_PORT", "HueAuthError", "HueDiscoveryInfo", "HueProtocolError", "SERVICE_TYPE", "async_discover_hue", "kelvin_to_mirek", "mirek_to_kelvin", "parse_mdns_hue_packet", "rgb_to_xy", "xy_to_rgb"),
    ".transport": ("HueTransport",),
})

__all__ = sorted({*_EXPORTS, "HueMdnsDiscovery", "HuePlatform", "entry_platform_options", "platform"})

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

    __slots__ = ()

    name = "mdns"
    active = True

    async def discover(self, ctx: DiscoveryContext) -> list[DiscoveredHub]:
        from .protocol import DEFAULT_HTTP_PORT, DEFAULT_PORT, SERVICE_TYPE, _mac_from_bridge_id, async_discover_hue

        ep_factory = ctx.extra.get("create_datagram_endpoint")
        if ctx.browse is not None and ep_factory is None:
            hubs: list[DiscoveredHub] = []
            with contextlib.suppress(Exception):
                for svc in await ctx.browse(SERVICE_TYPE, min(ctx.timeout, 2.0)):
                    props = {str(k).lower(): str(v) for k, v in svc.properties.items()}
                    bridge_id = props.get("bridgeid") or props.get("id") or ""
                    model_id = props.get("modelid") or ""
                    mac = norm_mac_colon(props.get("mac", "")) or _mac_from_bridge_id(bridge_id)
                    port = coerce_port(svc.port, DEFAULT_PORT)
                    hubs.append(
                        DiscoveredHub(
                            platform="hue",
                            host=svc.host,
                            model=model_id or "BSB002",
                            port=port,
                            did=f"hue:bridge:{bridge_id or mac or svc.host}",
                            name=svc.name or props.get("name") or f"Philips Hue ({svc.host})",
                            transports=("lan",),
                            source=self.name,
                            properties={
                                "bridge_id": bridge_id,
                                "model_id": model_id,
                                "mac": mac,
                                "use_ssl": port != DEFAULT_HTTP_PORT,
                            },
                        )
                    )
            if hubs or not ctx.allow_active:
                return hubs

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


class HuePlatform(SimpleLanPlatformMixin, Platform):
    """UniHome platform plugin for Philips Hue Bridges over local LAN."""

    name = "hue"
    title = "Philips Hue"

    def __init__(self) -> None:
        from .converter import BRIDGE_MODEL, CONVERTER, MODEL

        self._setup_lan(
            {CONVERTER.name: CONVERTER},
            transport_desc="Philips Hue Bridge local CLIP v2/v1 + EventStream SSE",
            discovery=(HueMdnsDiscovery(),),
            requires=("host", "key"),
            models=(
                DeviceModel(
                    model=MODEL,
                    name="Philips Hue Light",
                    vendor="Philips Hue",
                    role="device",
                    family="Hue",
                    protocol="hue",
                    transports=("lan",),
                    converter=CONVERTER.name,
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
            ),
        )

    def _make_lan(self, bus: EventBus, opts: Mapping[str, Any], providers: Any) -> Transport:
        from .client import HueConfig
        from .protocol import DEFAULT_HTTP_PORT, DEFAULT_PORT
        from .transport import HueTransport

        raw_port = opts.get("port")
        use_ssl = bool(
            opts.get(
                "use_ssl",
                coerce_port(raw_port, DEFAULT_PORT) != DEFAULT_HTTP_PORT
                if raw_port is not None
                else True,
            )
        )
        default_port = DEFAULT_PORT if use_ssl else DEFAULT_HTTP_PORT
        port = coerce_strict_port(raw_port, default_port, "hue")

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

    key = str(raw.get("key") or raw.get("api_key") or raw.get("username") or "").strip()
    if not key:
        return None
    raw_port = raw.get("port")
    use_ssl = bool(
        raw.get(
            "use_ssl",
            coerce_port(raw_port, DEFAULT_PORT) != DEFAULT_HTTP_PORT
            if raw_port is not None
            else True,
        )
    )
    entry = normalize_lan_device_entry(
        raw,
        default_port=DEFAULT_PORT if use_ssl else DEFAULT_HTTP_PORT,
        passthrough_keys=_PASSTHROUGH_KEYS,
    )
    if entry is not None:
        entry["key"] = key
        entry["use_ssl"] = use_ssl
    return entry


def entry_platform_options(options: Mapping[str, Any]) -> dict[str, Any] | None:
    """Convert ``options["hue"]`` into ``platforms["hue"]`` or ``None`` if disabled/incomplete."""
    raw = options.get("hue")
    if isinstance(raw, Mapping) and "bridges" in raw and "devices" not in raw:
        options = {**options, "hue": {**raw, "devices": raw["bridges"]}}
    return normalize_lan_platform_options(options, "hue", _normalize_bridge_entry)


def __getattr__(name: str) -> Any:
    return resolve_lazy_export(__name__, globals(), name, _EXPORTS, lambda: HuePlatform)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
