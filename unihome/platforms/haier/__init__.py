"""Haier local LAN (uHome TCP 56800) platform plugin."""

from __future__ import annotations

from collections.abc import Mapping
import inspect
from typing import Any

from unihome.core.bus import EventBus
from unihome.core.types import TransportKind
from unihome.platforms.base import DeviceCatalog, DeviceModel, Platform, TransportSpec
from unihome.transports.base import Transport

_EXPORTS: dict[str, tuple[str, str]] = {
    "profile_descriptors": (".profiles", "profile_descriptors"),
    "profile_from_digital_model": (".profiles", "profile_from_digital_model"),
    "profile_spec_doc": (".profiles", "profile_spec_doc"),
    "register_profile": (".profiles", "register_profile"),
    "UHOME_PORT": (".protocol", "UHOME_PORT"),
    "HaierLanClient": (".transport", "HaierLanClient"),
    "HaierLanConfig": (".transport", "HaierLanConfig"),
    "HaierLanTransport": (".transport", "HaierLanTransport"),
    "probe_haier_lan": (".transport", "probe_haier_lan"),
    "INFO_HEARTBEAT": (".uss", "INFO_HEARTBEAT"),
    "INFO_HEARTBEAT_RESP": (".uss", "INFO_HEARTBEAT_RESP"),
    "HaierUssSession": (".uss", "HaierUssSession"),
    "LocalKeyRotatedError": (".uss", "LocalKeyRotatedError"),
    "UDiscoveryInfo": (".uss", "UDiscoveryInfo"),
    "async_udiscovery_query": (".uss", "async_udiscovery_query"),
    "async_udiscovery_sweep": (".uss", "async_udiscovery_sweep"),
    "fetch_china_local_key": (".uss", "fetch_china_local_key"),
}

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
    "async_udiscovery_sweep",
    "fetch_china_local_key",
    "platform",
    "probe_haier_lan",
    "profile_descriptors",
    "profile_from_digital_model",
    "profile_spec_doc",
    "register_profile",
]


class HaierPlatform(Platform):
    """UniHome platform plugin for Haier local LAN appliances."""

    name = "haier"
    title = "Haier"
    version = "1"

    def __init__(self) -> None:
        from .profiles import HAIER_PROFILES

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
        from .profiles import profile_for
        from .protocol import UHOME_PORT
        from .transport import HaierLanConfig, HaierLanTransport, _prime_spec

        host = str(opts["host"])
        key = str(opts.get("key") or "")
        getter = getattr(providers, "haier_key", None) if providers is not None else None
        if not key and callable(getter) and not inspect.iscoroutinefunction(getter):
            raw_key = getter(host)
            if isinstance(raw_key, tuple) and raw_key:
                key = str(raw_key[0] or "")
            elif isinstance(raw_key, str):
                key = raw_key
        loader = getattr(providers, "spec_loader", None) if providers is not None else None
        if loader is None and isinstance(providers, Mapping):
            loader = providers.get("spec_loader")
        key_refresher = getter if callable(getter) else None
        cloud_bridge = getattr(providers, "haier_cloud", None) if providers is not None else None
        persist = getattr(providers, "persist", None) if providers is not None else None
        if persist is None and isinstance(providers, Mapping):
            persist = providers.get("persist")
        raw_vers = opts.get("localkey_version")
        cfg = HaierLanConfig(
            host=host,
            port=int(opts.get("port", UHOME_PORT)),
            mac=str(opts.get("mac") or ""),
            key=key,
            model=str(opts.get("model") or "LHPA200-1.0HU1"),
            name=str(opts.get("name") or ""),
            timeout=float(opts.get("timeout", 3.0)),
            protocol=str(opts.get("protocol") or "auto"),
            localkey_version=int(raw_vers) if raw_vers not in (None, "") else None,
            dual_heater_lock=bool(opts.get("dual_heater_lock", False)),
        )
        _prime_spec(loader, profile_for(cfg.model))
        return HaierLanTransport(
            bus,
            [cfg],
            spec_loader=loader,
            key_refresher=key_refresher,
            cloud_bridge=cloud_bridge,
            persist=persist,
        )


def __getattr__(name: str) -> Any:
    if name == "platform":
        val = HaierPlatform()
        globals()["platform"] = val
        return val
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    sub = target[0]
    if sub == ".profiles":
        from . import profiles as mod
    elif sub == ".protocol":
        from . import protocol as mod
    elif sub == ".transport":
        from . import transport as mod
    elif sub == ".uss":
        from . import uss as mod
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    val = getattr(mod, target[1])
    globals()[name] = val
    return val


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
