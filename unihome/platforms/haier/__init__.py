"""Haier local LAN (uHome TCP 56800) platform plugin."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from unihome.core.bus import EventBus
from unihome.core.types import TransportKind
from unihome.platforms.base import DeviceCatalog, DeviceModel, Platform, TransportSpec
from unihome.transports.base import Transport

from .profiles import HAIER_PROFILES, profile_descriptors, profile_for, profile_spec_doc
from .protocol import UHOME_PORT
from .transport import HaierLanClient, HaierLanConfig, HaierLanTransport, _prime_spec, probe_haier_lan
from .uss import (
    INFO_HEARTBEAT,
    INFO_HEARTBEAT_RESP,
    HaierUssSession,
    LocalKeyRotatedError,
    UDiscoveryInfo,
    async_udiscovery_query,
    fetch_china_local_key,
)

__all__ = [
    "INFO_HEARTBEAT",
    "INFO_HEARTBEAT_RESP",
    "HaierLanClient",
    "HaierLanConfig",
    "HaierLanTransport",
    "HaierPlatform",
    "HaierUssSession",
    "LocalKeyRotatedError",
    "UDiscoveryInfo",
    "UHOME_PORT",
    "async_udiscovery_query",
    "fetch_china_local_key",
    "platform",
    "probe_haier_lan",
    "profile_descriptors",
    "profile_spec_doc",
]


class HaierPlatform(Platform):
    """UniHome platform plugin for Haier local LAN appliances."""

    name = "haier"
    title = "Haier"
    version = "1"

    def __init__(self) -> None:
        self._specs = (
            TransportSpec(
                "lan",
                TransportKind.MIIO_LAN,
                self._make_lan,
                local=True,
                push=False,
                requires=("host",),
                description="Haier uHome local LAN protocol (TCP 56800)",
            ),
        )
        self._catalog = DeviceCatalog(
            DeviceModel(
                model=p.model,
                name=p.title,
                transports=("lan",),
            )
            for p in HAIER_PROFILES.values()
        )

    def transports(self) -> tuple[TransportSpec, ...]:
        return self._specs

    def catalog(self) -> DeviceCatalog:
        return self._catalog

    def _make_lan(self, bus: EventBus, opts: Mapping[str, Any], providers: Any) -> Transport:
        host = str(opts["host"])
        key = str(opts.get("key") or "")
        if not key and providers is not None:
            getter = getattr(providers, "haier_key", None)
            if callable(getter):
                key = str(getter(host) or "")
        loader = getattr(providers, "spec_loader", None) if providers is not None else None
        if loader is None and isinstance(providers, Mapping):
            loader = providers.get("spec_loader")
        cfg = HaierLanConfig(
            host=host,
            port=int(opts.get("port", UHOME_PORT)),
            mac=str(opts.get("mac") or ""),
            key=key,
            model=str(opts.get("model") or "LHPA200-1.0HU1"),
            name=str(opts.get("name") or ""),
            timeout=float(opts.get("timeout", 3.0)),
            protocol=str(opts.get("protocol") or "auto"),
        )
        _prime_spec(loader, profile_for(cfg.model))
        return HaierLanTransport(bus, [cfg], spec_loader=loader)


platform = HaierPlatform()
