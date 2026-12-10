"""TP-Link Kasa & Tapo native local LAN platform plugin."""
from __future__ import annotations

from collections.abc import Mapping
import contextlib
from typing import Any

from unihome.core.bus import EventBus
from unihome.core.types import TransportKind
from unihome.platforms._lan_common import (
    coerce_port,
    extract_spec_loader,
    make_platform_getattr,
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
    "TpLinkConfig": (".client", "TpLinkConfig"),
    "TpLinkLanClient": (".client", "TpLinkLanClient"),
    "probe_tplink_lan": (".client", "probe_tplink_lan"),
    "DID_PREFIX": (".converter", "DID_PREFIX"),
    "MODEL_BULB": (".converter", "MODEL_BULB"),
    "MODEL_PLUG": (".converter", "MODEL_PLUG"),
    "SPEC_DOC_BULB": (".converter", "SPEC_DOC_BULB"),
    "SPEC_DOC_PLUG": (".converter", "SPEC_DOC_PLUG"),
    "URN_BULB": (".converter", "URN_BULB"),
    "URN_PLUG": (".converter", "URN_PLUG"),
    "TpLinkConverter": (".converter", "TpLinkConverter"),
    "DEFAULT_PORT": (".protocol", "DEFAULT_PORT"),
    "KLAP_PORT": (".protocol", "KLAP_PORT"),
    "KlapSession": (".protocol", "KlapSession"),
    "TpLinkAuthError": (".protocol", "TpLinkAuthError"),
    "TpLinkDiscoveryInfo": (".protocol", "TpLinkDiscoveryInfo"),
    "TpLinkProtocolError": (".protocol", "TpLinkProtocolError"),
    "async_discover_tplink": (".protocol", "async_discover_tplink"),
    "klap_auth_hash": (".protocol", "klap_auth_hash"),
    "xor_decrypt": (".protocol", "xor_decrypt"),
    "xor_encrypt": (".protocol", "xor_encrypt"),
    "TpLinkTransport": (".transport", "TpLinkTransport"),
}

__all__ = [
    "DEFAULT_PORT",
    "DID_PREFIX",
    "KLAP_PORT",
    "MODEL_BULB",
    "MODEL_PLUG",
    "SPEC_DOC_BULB",
    "SPEC_DOC_PLUG",
    "URN_BULB",
    "URN_PLUG",
    "KlapSession",
    "TpLinkAuthError",
    "TpLinkConfig",
    "TpLinkConverter",
    "TpLinkDiscoveryInfo",
    "TpLinkLanClient",
    "TpLinkMdnsDiscovery",
    "TpLinkPlatform",
    "TpLinkProtocolError",
    "TpLinkTransport",
    "async_discover_tplink",
    "entry_platform_options",
    "klap_auth_hash",
    "platform",
    "probe_tplink_lan",
    "xor_decrypt",
    "xor_encrypt",
]

_PASSTHROUGH_KEYS = (
    "username",
    "password",
    "mac",
    "device_id",
    "model",
    "name",
    "protocol",
    "timeout",
    "poll_interval",
    "confirm_window",
)


class TpLinkMdnsDiscovery:
    """Active UDP 9999 + mDNS discovery for TP-Link Kasa and Tapo LAN devices."""

    __slots__ = ()

    name = "mdns"
    active = True

    async def discover(self, ctx: DiscoveryContext) -> list[DiscoveredHub]:
        from .converter import MODEL_BULB, MODEL_PLUG, make_did, normalize_model
        from .protocol import async_discover_tplink

        hubs: dict[str, DiscoveredHub] = {}
        if ctx.browse is not None:
            for svc_type in ("_tplink._tcp.local.", "_tapo._tcp.local."):
                with contextlib.suppress(Exception):
                    for svc in await ctx.browse(svc_type, min(ctx.timeout, 2.0)):
                        props = dict(svc.properties)
                        mac = str(props.get("mac") or "").strip()
                        dev_id = str(props.get("deviceId") or props.get("id") or "").strip()
                        hw_model = str(props.get("model") or "").strip()
                        did = make_did(mac or dev_id or svc.host)
                        hub = DiscoveredHub(
                            platform="tplink",
                            host=svc.host,
                            model=normalize_model(hw_model),
                            port=svc.port,
                            did=did,
                            name=svc.name,
                            transports=("lan",),
                            source=self.name,
                            properties=props,
                        )
                        hubs[hub.key] = hub

        hosts = [str(h.get("host") or "").strip() for h in ctx.hosts if h.get("host")]
        found = await async_discover_tplink(
            hosts=hosts,
            timeout=ctx.timeout,
            create_datagram_endpoint=ctx.extra.get("create_datagram_endpoint"),
        )
        for item in found:
            did = make_did(item.mac or item.device_id or item.host)
            hub = DiscoveredHub(
                platform="tplink",
                host=item.host,
                model=MODEL_BULB if item.device_type == "bulb" else MODEL_PLUG,
                port=item.port,
                did=did,
                name=item.name,
                transports=("lan",),
                source=self.name,
                properties={
                    "mac": item.mac,
                    "device_id": item.device_id,
                    "model": item.model,
                    "device_type": item.device_type,
                    "protocol": item.protocol,
                    "has_emeter": item.has_emeter,
                },
            )
            hubs[hub.key] = hub
        return list(hubs.values())


class TpLinkPlatform(Platform):
    """UniHome platform plugin for TP-Link Kasa and Tapo LAN devices."""

    name = "tplink"
    title = "TP-Link"
    version = "1"

    def __init__(self) -> None:
        from .converter import CONVERTER, MODEL_BULB, MODEL_PLUG

        self._converter = CONVERTER
        self._specs = (
            TransportSpec(
                "lan",
                TransportKind.MIIO_LAN,
                self._make_lan,
                local=True,
                push=True,
                requires=("host",),
                description="TP-Link Kasa (TCP 9999 XOR) and Tapo (KLAP v2 HTTP) local LAN",
            ),
        )
        self._discovery = (TpLinkMdnsDiscovery(),)
        self._catalog = DeviceCatalog(
            (
                DeviceModel(
                    model=MODEL_PLUG,
                    name="TP-Link Smart Plug / Outlet",
                    vendor="TP-Link",
                    role="device",
                    family="Plug",
                    protocol="wifi",
                    transports=("lan",),
                    converter=self._converter.name,
                    verified=True,
                ),
                DeviceModel(
                    model=MODEL_BULB,
                    name="TP-Link Smart Bulb",
                    vendor="TP-Link",
                    role="device",
                    family="Light",
                    protocol="wifi",
                    transports=("lan",),
                    converter=self._converter.name,
                    verified=True,
                ),
            )
        )

    def transports(self) -> tuple[TransportSpec, ...]:
        return self._specs

    def discovery(self) -> tuple[TpLinkMdnsDiscovery, ...]:
        return self._discovery

    def catalog(self) -> DeviceCatalog:
        return self._catalog

    def converters(self) -> dict[str, Any]:
        return {self._converter.name: self._converter}

    def _make_lan(self, bus: EventBus, opts: Mapping[str, Any], providers: Any) -> Transport:
        from . import protocol as P
        from .client import TpLinkConfig
        from .transport import TpLinkTransport

        protocol = str(opts.get("protocol") or "").strip().lower()
        default_port = P.KLAP_PORT if protocol in ("klap", "tapo") else P.DEFAULT_PORT
        raw_port = opts.get("port")
        if raw_port not in (None, "") and not isinstance(raw_port, bool):
            p_check = int(raw_port)
            if not 1 <= p_check <= 65535:
                raise ValueError(f"tplink port out of range: {p_check}")
        port = coerce_port(raw_port, default_port)

        cfg = TpLinkConfig(
            host=str(opts["host"]).strip(),
            port=port,
            username=str(opts.get("username") or "").strip(),
            password=str(opts.get("password") or ""),
            mac=str(opts.get("mac") or "").strip(),
            device_id=str(opts.get("device_id") or "").strip(),
            model=str(opts.get("model") or "").strip(),
            name=str(opts.get("name") or "").strip(),
            protocol=protocol,
            timeout=float(opts.get("timeout", 4.0)),
            poll_interval=float(opts.get("poll_interval", 4.0)),
            confirm_window=float(opts.get("confirm_window", 6.0)),
        )
        loader = extract_spec_loader(providers)
        return TpLinkTransport(bus, [cfg], spec_loader=loader)


def _normalize_device_entry(raw: Mapping[str, Any]) -> dict[str, Any] | None:
    from . import protocol as P

    if raw.get("enabled") is False:
        return None
    host = str(raw.get("host") or "").strip()
    if not host:
        return None
    protocol = str(raw.get("protocol") or "").strip().lower()
    default_port = P.KLAP_PORT if protocol in ("klap", "tapo") else P.DEFAULT_PORT
    entry: dict[str, Any] = {
        "host": host,
        "port": coerce_port(raw.get("port"), default_port),
    }
    for key in _PASSTHROUGH_KEYS:
        if key in raw and raw[key] not in (None, ""):
            entry[key] = raw[key]
    return entry


def entry_platform_options(options: Mapping[str, Any]) -> dict[str, Any] | None:
    """Convert ``options["tplink"]`` into ``platforms["tplink"]`` or ``None`` if disabled."""
    return normalize_lan_platform_options(options, "tplink", _normalize_device_entry)


__getattr__ = make_platform_getattr(__name__, globals(), _EXPORTS, lambda: TpLinkPlatform)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
