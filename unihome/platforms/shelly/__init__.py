"""Shelly Gen1/Gen2/Gen3 native LAN-direct platform plugin."""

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
    extract_lan_timing_opts,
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
    ".client": ("ShellyConfig", "ShellyLanClient", "probe_shelly_lan"),
    ".converter": ("DID_PREFIX", "LIGHT_SPEC_DOC", "MODEL", "MODEL_LIGHT", "MODEL_PLUG", "PLUG_SPEC_DOC", "SPEC_DOC", "ShellyConverter", "URN", "URN_LIGHT", "URN_PLUG"),
    ".protocol": ("DEFAULT_PORT", "SERVICE_TYPE", "ShellyAuthError", "ShellyDiscoveryInfo", "ShellyProtocolError", "async_discover_shelly", "parse_mdns_shelly_packet", "parse_shelly_info"),
    ".transport": ("ShellyTransport",),
})

__all__ = sorted({*_EXPORTS, "ShellyMdnsDiscovery", "ShellyPlatform", "entry_platform_options", "platform"})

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

    __slots__ = ()

    name = "mdns"
    active = True

    async def discover(self, ctx: DiscoveryContext) -> list[DiscoveredHub]:
        from .converter import make_did, model_for_kind
        from .protocol import DEFAULT_PORT, SERVICE_TYPE, async_discover_shelly, infer_shelly_kind

        ep_factory = ctx.extra.get("create_datagram_endpoint")
        if ctx.browse is not None and ep_factory is None:
            hubs: list[DiscoveredHub] = []
            with contextlib.suppress(Exception):
                for svc in await ctx.browse(SERVICE_TYPE, min(ctx.timeout, 2.0)):
                    props = {str(k).lower(): str(v) for k, v in svc.properties.items()}
                    gen = 0
                    if "gen" in props:
                        with contextlib.suppress(ValueError):
                            gen = int(props["gen"])
                    if gen == 0 and ("fw_id" in props or "type" in props):
                        gen = 1
                    device_id = props.get("id") or svc.name or svc.host
                    app = props.get("app") or props.get("type") or ""
                    model = props.get("model") or app
                    mac = norm_mac_colon(props.get("mac", ""))
                    fw_id = props.get("ver") or props.get("fw_id") or ""
                    auth_en = props.get("auth", props.get("auth_en", "")).lower() in (
                        "1",
                        "true",
                        "yes",
                    )
                    kind = infer_shelly_kind(
                        model=model,
                        app=app,
                        profile=props.get("profile", ""),
                    )
                    hubs.append(
                        DiscoveredHub(
                            platform="shelly",
                            host=svc.host,
                            model=model_for_kind(kind)[0],
                            port=coerce_port(svc.port, DEFAULT_PORT),
                            did=make_did(device_id or mac or svc.host),
                            name=svc.name or props.get("name") or device_id or f"Shelly ({svc.host})",
                            transports=("lan",),
                            source=self.name,
                            properties={
                                "device_id": device_id,
                                "mac": mac,
                                "model": model,
                                "app": app,
                                "gen": gen,
                                "fw_id": fw_id,
                                "auth_en": auth_en,
                                "kind": kind,
                            },
                        )
                    )
            if hubs or not ctx.allow_active:
                return hubs

        found = await async_discover_shelly(
            timeout=min(ctx.timeout, 2.0),
            create_datagram_endpoint=ep_factory,
        )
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


class ShellyPlatform(SimpleLanPlatformMixin, Platform):
    """UniHome platform plugin for Shelly Gen1/Gen2/Gen3 local LAN devices."""

    name = "shelly"
    title = "Shelly"

    def __init__(self) -> None:
        from .converter import CONVERTER, MODEL_LIGHT, MODEL_PLUG

        self._setup_lan(
            {CONVERTER.name: CONVERTER},
            transport_desc="Shelly Gen1/Gen2/Gen3 local LAN HTTP/RPC API",
            discovery=(ShellyMdnsDiscovery(),),
            models=(
                DeviceModel(
                    model=MODEL_PLUG,
                    name="Shelly LAN Smart Plug / Switch",
                    vendor="Shelly",
                    role="device",
                    family="Switch",
                    protocol="http",
                    transports=("lan",),
                    converter=CONVERTER.name,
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
                    converter=CONVERTER.name,
                    verified=True,
                ),
            ),
        )

    def _make_lan(self, bus: EventBus, opts: Mapping[str, Any], providers: Any) -> Transport:
        from .client import ShellyConfig
        from .protocol import DEFAULT_PORT
        from .transport import ShellyTransport

        raw_gen = opts.get("gen")
        if isinstance(raw_gen, bool):
            raise ValueError("shelly gen cannot be bool")
        cfg = ShellyConfig(
            host=str(opts["host"]).strip(),
            port=coerce_strict_port(opts.get("port"), DEFAULT_PORT, "shelly"),
            password=str(opts.get("password") or "").strip(),
            username=str(opts.get("username") or "admin").strip() or "admin",
            gen=int(raw_gen) if raw_gen not in (None, "") else 0,
            mac=str(opts.get("mac") or "").strip(),
            device_id=str(opts.get("device_id") or "").strip(),
            model=str(opts.get("model") or "").strip(),
            name=str(opts.get("name") or "").strip(),
            **extract_lan_timing_opts(opts, "shelly", timeout=4.0, poll_interval=4.0, confirm_window=6.0),
        )
        return ShellyTransport(bus, [cfg], spec_loader=extract_spec_loader(providers))


def _normalize_device_entry(raw: Mapping[str, Any]) -> dict[str, Any] | None:
    from .protocol import DEFAULT_PORT

    return normalize_lan_device_entry(raw, default_port=DEFAULT_PORT, passthrough_keys=_PASSTHROUGH_KEYS)


def entry_platform_options(options: Mapping[str, Any]) -> dict[str, Any] | None:
    """Convert ``options['shelly']`` into ``platforms['shelly']`` or ``None`` if disabled."""
    return normalize_lan_platform_options(options, "shelly", _normalize_device_entry)


def __getattr__(name: str) -> Any:
    return resolve_lazy_export(__name__, globals(), name, _EXPORTS, lambda: ShellyPlatform)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
