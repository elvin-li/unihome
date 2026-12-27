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
    ".homlux_ble": (
        "CODE_TO_SCENE",
        "MODEL_HOMLUX_FAN_LIGHT",
        "SCENE_TO_CODE",
        "SPEC_DOC_HOMLUX_FAN_LIGHT",
        "URN_HOMLUX_FAN_LIGHT",
        "DecodedHomluxTxFrame",
        "HomluxBleFanLightController",
        "HomluxState",
        "decode_homlux_adv_frame",
        "decode_homlux_state_adv",
        "encode_homlux_adv_frame",
        "esphome_service_payload_for_command",
        "homlux_state_to_props",
        "midea_build_cmd",
        "midea_encode_table",
        "midea_end_packet",
        "midea_fan_delay",
        "midea_fan_nature",
        "midea_fan_off",
        "midea_fan_on",
        "midea_fan_reverse",
        "midea_kelvin_to_val",
        "midea_light_brightness",
        "midea_light_brightness_only",
        "midea_light_color_temp",
        "midea_light_off",
        "midea_light_on",
        "midea_light_scene",
        "midea_make_packet",
        "midea_pct_to_val",
        "normalize_mac",
        "raw_to_kelvin",
        "raw_to_percent",
    ),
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
    "mac",
    "ble_gateway",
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
        if text in ("homlux_ble", "homlux", "fan_ble", "0xfb"):
            return 0xFB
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
                DeviceModel(
                    model="midea.fan.homlux_ble",
                    name="Midea HomLux BLE Fan Light",
                    vendor="Midea",
                    role="device",
                    family="FanLight",
                    protocol="ble",
                    transports=("lan",),
                    converter=CONVERTER_AC.name,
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

        dtype = _parse_device_type(opts.get("device_type"))
        host_raw = str(opts.get("host") or ("ble" if dtype == 0xFB else "")).strip()
        if not host_raw:
            raise KeyError("host")
        cfg = MideaConfig(
            host=host_raw,
            port=port,
            device_id=device_id,
            device_type=dtype,
            version=version,
            token=str(opts.get("token") or "").strip(),
            key=str(opts.get("key") or "").strip(),
            name=str(opts.get("name") or "").strip(),
            sn=str(opts.get("sn") or "").strip(),
            ssid=str(opts.get("ssid") or "").strip(),
            is_fe=is_fe,
            timeout=coerce_finite_float(opts.get("timeout"), 2.5, min_value=0.1, name="midea timeout"),
            mac=str(opts.get("mac") or "").strip(),
            ble_gateway=str(opts.get("ble_gateway") or "").strip(),
        )
        p_map = providers if isinstance(providers, Mapping) else {}
        return MideaTransport(
            bus,
            [cfg],
            spec_loader=extract_spec_loader(providers),
            esphome_manager=p_map.get("esphome_manager") or getattr(providers, "esphome", None),
            ble_adapter=p_map.get("ble_adapter") or getattr(providers, "ble_adapter", None),
            poll_interval=coerce_finite_float(opts.get("poll_interval"), 4.0, min_value=0.5, name="midea poll_interval"),
            readback_delay=coerce_finite_float(opts.get("readback_delay"), 0.4, min_value=0.0, name="midea readback_delay"),
            confirm_window=coerce_finite_float(opts.get("confirm_window"), 6.0, min_value=0.0, name="midea confirm_window"),
        )


def _normalize_device_entry(raw: Mapping[str, Any]) -> dict[str, Any] | None:
    raw_in = raw
    try:
        is_homlux = _parse_device_type(raw.get("device_type")) == 0xFB
    except (TypeError, ValueError):
        is_homlux = False
    if is_homlux and not str(raw.get("host") or raw.get("ip") or "").strip() and str(raw.get("mac") or "").strip():
        raw_in = {**raw, "host": str(raw.get("ble_gateway") or "ble").strip() or "ble"}
    return normalize_lan_device_entry(
        raw_in,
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
