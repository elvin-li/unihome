"""Panasonic platform plugin (Mainland China Smart Cloud + Overseas Local ECHONET Lite & TaiSEIA 101)."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from unihome.core.bus import EventBus
from unihome.core.types import TransportKind
from unihome.platforms._lan_common import (
    coerce_finite_float,
    coerce_strict_port,
    expand_exports,
    extract_lan_timing_opts,
    extract_spec_loader,
    normalize_lan_device_entry,
    resolve_lazy_export,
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

_EXPORTS = expand_exports({
    ".echonet": (
        "ECHONET_MULTICAST",
        "ECHONET_PORT",
        "PANASONIC_MANUFACTURER_CODE",
        "EchonetClient",
        "EchonetDiscoveryInfo",
        "EchonetFrame",
        "async_discover_echonet",
        "decode_eoj_state",
        "decode_frame",
        "encode_eoj_command",
        "encode_frame",
        "parse_instance_list",
    ),
    ".taiseia": (
        "SSDP_MARKERS",
        "SSDP_SEARCH_TARGETS",
        "TAISEIA_PORT",
        "TaiseiaClient",
        "TaiseiaDiscoveryInfo",
        "async_discover_taiseia",
        "decode_taiseia_state",
        "encode_taiseia_commands",
        "make_pdu",
        "parse_all_states",
        "parse_pdu_hex",
    ),
    ".china_protocols": (
        "CATEGORY_LABELS",
        "CHINA_PROTOCOLS",
        "DEVICE_SUBTYPE_AUTO",
        "DEVICE_SUBTYPE_UNSUPPORTED",
        "SUPPORTED_DEVICE_CATEGORIES",
        "ChinaProtocol",
        "build_control_request",
        "build_status_request",
        "detect_device_subtype",
        "extract_device_category",
        "filter_invalid_sentinels",
        "model_for_china_subtype",
        "resolve_protocol",
    ),
    ".china_cloud": (
        "AUTH_ERROR_CODES",
        "PSMARTCLOUD_CERT_SHA256",
        "RELOGIN_COOLDOWN_SECONDS",
        "PanasonicChinaCredentials",
        "PanasonicChinaSession",
        "psmartcloud_ssl",
        "triple_md5_password",
    ),
    ".converter": (
        "ALL_PANASONIC_MODELS",
        "CONVERTERS",
        "DID_PREFIX",
        "URN_BY_MODEL",
        "PanasonicConverter",
        "make_did",
        "spec_doc_for",
    ),
    ".transport": (
        "PanasonicChinaCloudTransport",
        "PanasonicCloudDeviceConfig",
        "PanasonicDiscoveryInfo",
        "PanasonicLanConfig",
        "PanasonicLanTransport",
        "async_discover_panasonic",
        "probe_panasonic_lan",
    ),
})

__all__ = sorted({*_EXPORTS, "PanasonicDiscovery", "PanasonicPlatform", "entry_platform_options", "platform"})

_PASSTHROUGH_KEYS = (
    "protocol",
    "mac",
    "device_id",
    "model",
    "name",
    "eoj",
    "type_id",
    "timeout",
    "poll_interval",
    "confirm_window",
)


class PanasonicDiscovery:
    """Active LAN discovery for overseas Panasonic ECHONET Lite and TaiSEIA 101 units."""

    __slots__ = ()

    name = "lan"
    active = True

    async def discover(self, ctx: DiscoveryContext) -> list[DiscoveredHub]:
        from .converter import make_did
        from .transport import async_discover_panasonic

        if not ctx.allow_active:
            return []
        hosts = [str(h.get("host") or "").strip() for h in ctx.hosts if h.get("host")]
        found = await async_discover_panasonic(timeout=ctx.timeout, hosts=hosts)
        return [
            DiscoveredHub(
                platform="panasonic",
                host=item.host,
                model=item.model,
                port=item.port,
                did=make_did(item.device_id or item.mac or item.host),
                name=item.name,
                transports=("lan",),
                source=item.protocol,
                properties={
                    "protocol": item.protocol,
                    "mac": item.mac,
                    "device_id": item.device_id,
                    "eoj": list(item.eoj) if item.eoj else None,
                    "type_id": item.type_id,
                },
            )
            for item in found
        ]


class PanasonicPlatform(Platform):
    """UniHome platform plugin for Panasonic (Mainland China cloud + Overseas local LAN)."""

    __slots__ = ("_catalog", "_converters", "_discovery", "_specs")

    name = "panasonic"
    title = "Panasonic"
    version = "1"

    def __init__(self) -> None:
        from .converter import ALL_PANASONIC_MODELS, CONVERTERS

        self._converters = dict(CONVERTERS)
        self._discovery = (PanasonicDiscovery(),)
        self._specs = (
            TransportSpec(
                "lan",
                TransportKind.MIIO_LAN,
                self._make_lan,
                local=True,
                push=False,
                requires=("host",),
                description="Panasonic overseas local LAN (ECHONET Lite UDP 3610 / TaiSEIA 101 TCP 57223)",
            ),
            TransportSpec(
                "cloud",
                TransportKind.CLOUD_HTTP,
                self._make_cloud,
                local=False,
                push=False,
                requires=("devices",),
                description="Panasonic Smart China cloud (app.psmartcloud.com, single-session)",
            ),
        )
        self._catalog = DeviceCatalog(
            DeviceModel(
                model=model,
                name=title,
                vendor="Panasonic",
                role="device",
                family=family,
                protocol=proto,
                transports=("cloud",) if model.endswith(".cloud") else ("lan",),
                converter=model,
                verified=True,
            )
            for model, title, family, proto in ALL_PANASONIC_MODELS
        )

    def transports(self) -> tuple[TransportSpec, ...]:
        return self._specs

    def discovery(self) -> tuple[PanasonicDiscovery, ...]:
        return self._discovery

    def catalog(self) -> DeviceCatalog:
        return self._catalog

    def converters(self) -> dict[str, Any]:
        return dict(self._converters)

    def _make_lan(self, bus: EventBus, opts: Mapping[str, Any], providers: Any) -> Transport:
        from .transport import PanasonicLanConfig, PanasonicLanTransport

        proto = str(opts.get("protocol") or "auto").strip().lower()
        default_port = 57223 if proto == "taiseia" else 3610
        port = coerce_strict_port(opts.get("port"), default_port, "panasonic") if opts.get("port") not in (None, "") else None
        raw_tid = opts.get("type_id")
        if isinstance(raw_tid, bool):
            raise ValueError("panasonic type_id cannot be bool")
        cfg = PanasonicLanConfig(
            host=str(opts["host"]).strip(),
            port=port,
            protocol=proto,
            mac=str(opts.get("mac") or "").strip(),
            device_id=str(opts.get("device_id") or "").strip(),
            model=str(opts.get("model") or "").strip(),
            name=str(opts.get("name") or "").strip(),
            eoj=opts.get("eoj"),
            type_id=int(raw_tid) if raw_tid not in (None, "") else None,
            **extract_lan_timing_opts(opts, "panasonic", timeout=3.0, poll_interval=5.0, confirm_window=6.0),
        )
        return PanasonicLanTransport(bus, [cfg], spec_loader=extract_spec_loader(providers))

    def _make_cloud(self, bus: EventBus, opts: Mapping[str, Any], providers: Any) -> Transport:
        from .china_protocols import DEVICE_SUBTYPE_AUTO
        from .transport import PanasonicChinaCloudTransport, PanasonicCloudDeviceConfig

        raw_devs = opts.get("devices") or ()
        cfgs: list[PanasonicCloudDeviceConfig] = []
        for item in raw_devs:
            if not isinstance(item, Mapping) or item.get("enabled") is False:
                continue
            did = str(item.get("device_id") or item.get("deviceId") or "").strip()
            if not did:
                continue
            cfgs.append(
                PanasonicCloudDeviceConfig(
                    device_id=did,
                    name=str(item.get("name") or item.get("device_name") or "").strip(),
                    subtype=str(item.get("subtype") or DEVICE_SUBTYPE_AUTO).strip(),
                    dev_sub_type_id=str(item.get("dev_sub_type_id") or item.get("devSubTypeId") or "").strip(),
                    model=str(item.get("model") or "").strip(),
                    token=str(item.get("token") or "").strip(),
                )
            )
        provider_fn = getattr(providers, "panasonic_cloud", None) if providers is not None else None
        return PanasonicChinaCloudTransport(
            bus,
            cfgs,
            session_provider=provider_fn,
            spec_loader=extract_spec_loader(providers),
            poll_interval=coerce_finite_float(
                opts.get("poll_interval"), 30.0, min_value=1.0, name="panasonic cloud poll_interval"
            ),
        )


def _normalize_lan_entry(raw: Mapping[str, Any]) -> dict[str, Any] | None:
    proto = str(raw.get("protocol") or "auto").strip().lower()
    default_port = 57223 if proto == "taiseia" else 3610
    return normalize_lan_device_entry(
        raw,
        default_port=default_port,
        passthrough_keys=_PASSTHROUGH_KEYS,
    )


def entry_platform_options(options: Mapping[str, Any]) -> dict[str, Any] | None:
    """Convert ``options['panasonic']`` into ``platforms['panasonic']`` (LAN + single-session Cloud)."""
    raw = options.get("panasonic")
    if not isinstance(raw, Mapping) or raw.get("enabled") is False:
        return None
    transports: dict[str, Any] = {}

    lan_devs: list[dict[str, Any]] = []
    for item in raw.get("devices") or ():
        if isinstance(item, Mapping):
            norm = _normalize_lan_entry(item)
            if norm is not None:
                lan_devs.append(norm)
    if lan_devs:
        transports["lan"] = lan_devs

    cloud_devs: list[dict[str, Any]] = []
    for item in raw.get("cloud_devices") or ():
        if not isinstance(item, Mapping) or item.get("enabled") is False:
            continue
        did = str(item.get("device_id") or item.get("deviceId") or "").strip()
        if not did:
            continue
        cloud_devs.append(dict(item))
    if cloud_devs:
        raw_cpi = raw.get("poll_interval")
        try:
            cpi = coerce_finite_float(raw_cpi, 30.0, min_value=1.0, name="panasonic cloud poll_interval")
        except (TypeError, ValueError):
            cpi = 30.0
        transports["cloud"] = {
            "devices": cloud_devs,
            "poll_interval": cpi,
        }

    if not transports:
        return None
    return {"enabled": True, "transports": transports}


def __getattr__(name: str) -> Any:
    return resolve_lazy_export(__name__, globals(), name, _EXPORTS, lambda: PanasonicPlatform)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
