"""Tuya Local LAN-direct platform plugin (UDP 6666/6667 discovery + TCP 6668 v3.1..v3.5)."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from unihome.core.bus import EventBus
from unihome.core.types import TransportKind
from unihome.net.engine import make_lazy_getattr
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
    "TuyaDeviceConfig": (".client", "TuyaDeviceConfig"),
    "TuyaDiscoveredDevice": (".client", "TuyaDiscoveredDevice"),
    "TuyaLanClient": (".client", "TuyaLanClient"),
    "async_discover_tuya": (".client", "async_discover_tuya"),
    "probe_tuya_lan": (".client", "probe_tuya_lan"),
    "CLIMATE_SPEC_DOC": (".converter", "CLIMATE_SPEC_DOC"),
    "COVER_SPEC_DOC": (".converter", "COVER_SPEC_DOC"),
    "MODEL_CLIMATE": (".converter", "MODEL_CLIMATE"),
    "MODEL_COVER": (".converter", "MODEL_COVER"),
    "MODEL_SWITCH": (".converter", "MODEL_SWITCH"),
    "SWITCH_SPEC_DOC": (".converter", "SWITCH_SPEC_DOC"),
    "TuyaClimateConverter": (".converter", "TuyaClimateConverter"),
    "TuyaCoverConverter": (".converter", "TuyaCoverConverter"),
    "TuyaSwitchConverter": (".converter", "TuyaSwitchConverter"),
    "TuyaTransport": (".transport", "TuyaTransport"),
}

__all__ = [
    "CLIMATE_SPEC_DOC",
    "COVER_SPEC_DOC",
    "MODEL_CLIMATE",
    "MODEL_COVER",
    "MODEL_SWITCH",
    "SWITCH_SPEC_DOC",
    "TuyaClimateConverter",
    "TuyaCoverConverter",
    "TuyaDeviceConfig",
    "TuyaDiscoveredDevice",
    "TuyaLanClient",
    "TuyaPlatform",
    "TuyaSwitchConverter",
    "TuyaTransport",
    "TuyaUdpDiscovery",
    "async_discover_tuya",
    "entry_platform_options",
    "platform",
    "probe_tuya_lan",
]


class TuyaUdpDiscovery:
    """Discover Tuya devices broadcasting on UDP 6666/6667."""

    name = "tuya_udp"
    active = False

    async def discover(self, ctx: DiscoveryContext) -> list[DiscoveredHub]:
        from .client import async_discover_tuya
        from .converter import make_did
        from .protocol import TUYA_TCP_PORT

        ep_factory = ctx.extra.get("create_datagram_endpoint")
        if ep_factory is None and not ctx.allow_active and not ctx.extra.get("tuya_udp"):
            return []
        devices = await async_discover_tuya(
            timeout=ctx.timeout,
            create_datagram_endpoint=ep_factory,
        )
        return [
            DiscoveredHub(
                platform="tuya",
                host=d.ip,
                port=TUYA_TCP_PORT,
                did=make_did(d.gw_id),
                transports=("lan",),
                source=self.name,
                properties={
                    "gw_id": d.gw_id,
                    "product_key": d.product_key,
                    "version": d.version,
                    "active": d.active,
                },
            )
            for d in devices
        ]


class TuyaPlatform(Platform):
    """UniHome platform plugin for Tuya Local LAN appliances."""

    name = "tuya"
    title = "Tuya Local"
    version = "1"

    def __init__(self) -> None:
        from .converter import (
            MODEL_CLIMATE,
            MODEL_COVER,
            MODEL_SWITCH,
            TuyaClimateConverter,
            TuyaCoverConverter,
            TuyaSwitchConverter,
        )

        self._converters = {
            "tuya_switch": TuyaSwitchConverter(),
            "tuya_climate": TuyaClimateConverter(),
            "tuya_cover": TuyaCoverConverter(),
        }
        self._specs = (
            TransportSpec(
                "lan",
                TransportKind.MIIO_LAN,
                self._make_lan,
                local=True,
                push=True,
                requires=("host", "device_id", "local_key"),
                description="Tuya Local LAN protocol (TCP 6668, v3.1/v3.3/v3.4/v3.5)",
            ),
        )
        self._discovery = (TuyaUdpDiscovery(),)
        self._catalog = DeviceCatalog((
            DeviceModel(
                model=MODEL_SWITCH,
                name="Tuya LAN Switch / Smart Plug",
                vendor="Tuya",
                role="device",
                protocol="wifi",
                transports=("lan",),
                converter="tuya_switch",
                verified=True,
            ),
            DeviceModel(
                model=MODEL_CLIMATE,
                name="Tuya LAN Thermostat / Air Conditioner",
                vendor="Tuya",
                role="device",
                protocol="wifi",
                transports=("lan",),
                converter="tuya_climate",
                verified=True,
            ),
            DeviceModel(
                model=MODEL_COVER,
                name="Tuya LAN Curtain / Cover",
                vendor="Tuya",
                role="device",
                protocol="wifi",
                transports=("lan",),
                converter="tuya_cover",
                verified=True,
            ),
        ))

    def transports(self) -> tuple[TransportSpec, ...]:
        return self._specs

    def discovery(self) -> tuple[TuyaUdpDiscovery, ...]:
        return self._discovery

    def catalog(self) -> DeviceCatalog:
        return self._catalog

    def converters(self) -> dict[str, Any]:
        return dict(self._converters)

    def _make_lan(self, bus: EventBus, opts: Mapping[str, Any], providers: Any) -> Transport:
        from .client import TuyaDeviceConfig
        from .converter import MODEL_SWITCH
        from .protocol import TUYA_TCP_PORT
        from .transport import TuyaTransport

        loader = getattr(providers, "spec_loader", None) if providers is not None else None
        if loader is None and isinstance(providers, Mapping):
            loader = providers.get("spec_loader")

        cfg = TuyaDeviceConfig(
            host=str(opts["host"]).strip(),
            device_id=str(opts["device_id"]).strip(),
            local_key=str(opts["local_key"]),
            port=int(opts.get("port") or TUYA_TCP_PORT),
            version=str(opts.get("version") or "3.3"),
            model=str(opts.get("model") or MODEL_SWITCH),
            name=str(opts.get("name") or ""),
            product_key=str(opts.get("product_key") or ""),
            connect_timeout=float(opts.get("connect_timeout", 3.0)),
            read_timeout=float(opts.get("read_timeout", 3.0)),
            heartbeat_interval=float(opts.get("heartbeat_interval", 15.0)),
            dp_map={str(k): str(v) for k, v in (opts.get("dp_map") or {}).items()},
            temp_scale=float(opts.get("temp_scale", 1.0)),
        )
        return TuyaTransport(bus, [cfg], spec_loader=loader)


def _normalize_device_entry(raw: Mapping[str, Any]) -> dict[str, Any] | None:
    if raw.get("enabled") is False:
        return None
    host = str(raw.get("host") or "").strip()
    device_id = str(raw.get("device_id") or raw.get("id") or raw.get("gwId") or "").strip()
    local_key = str(raw.get("local_key") or raw.get("key") or "")
    if not host or not device_id or not local_key:
        return None
    out: dict[str, Any] = {
        "host": host,
        "device_id": device_id,
        "local_key": local_key,
        "port": int(raw.get("port") or 6668),
        "version": str(raw.get("version") or "3.3"),
        "model": str(raw.get("model") or "tuya.switch.lan"),
    }
    if raw.get("name"):
        out["name"] = str(raw["name"])
    if raw.get("product_key") or raw.get("productKey"):
        out["product_key"] = str(raw.get("product_key") or raw.get("productKey"))
    if isinstance(raw.get("dp_map"), Mapping):
        out["dp_map"] = {str(k): str(v) for k, v in raw["dp_map"].items()}
    if raw.get("temp_scale") not in (None, ""):
        out["temp_scale"] = float(raw["temp_scale"])
    return out


def entry_platform_options(options: Mapping[str, Any]) -> dict[str, Any] | None:
    """Convert ``options["tuya"]`` into a ``platforms["tuya"]`` entry or ``None``."""
    ty = options.get("tuya") if isinstance(options.get("tuya"), Mapping) else {}
    if not ty or ty.get("enabled") is False:
        return None

    devs: list[dict[str, Any]] = []
    raw_devs = ty.get("devices")
    if isinstance(raw_devs, list):
        for item in raw_devs:
            if isinstance(item, Mapping):
                norm = _normalize_device_entry(item)
                if norm is not None:
                    devs.append(norm)
    elif ty.get("host"):
        norm = _normalize_device_entry(ty)
        if norm is not None:
            devs.append(norm)

    if not devs:
        return None
    return {"enabled": True, "transports": {"lan": devs}}


_lazy_getattr = make_lazy_getattr(__name__, globals(), _EXPORTS)


def __getattr__(name: str) -> Any:
    if name == "platform":
        val = TuyaPlatform()
        globals()["platform"] = val
        return val
    return _lazy_getattr(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
