"""Aqara platform: M1S / M2 / M3 / E1 / G2H / G3 hubs and lumi Zigbee devices.

Transports (fastest first):

* ``rooted`` - a rooted hub's internal mosquitto, through
  :class:`~unihome.transports.gateway_root.GatewayRootTransport` (kind ``gateway_root``).
  Options: ``host`` (required), ``port``, ``model``, ``username``, ``password``,
  ``subscribe_topics``, ``zigbee_send_topic``, ``devices`` (``[{did, model, name}]``).
  Rooting itself stays the user's action via ``gateway_root.RootManager``.
* ``lan``    - lumi LAN protocol (UDP 9898) on hubs that offer it (kind ``miio_lan``
  for now). Options: ``host`` (required), ``port``, ``proto``, ``timeout``; the LAN
  password comes from ``providers`` (``aqara_lan_password(host)``) or the
  ``password`` option. Without it the transport is read-only.
* ``cloud``  - Aqara cloud fallback (kind ``cloud_http``); a stub until a real API
  client is injected as ``providers.aqara_cloud()``.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from unihome.core.bus import EventBus
from unihome.core.types import DeviceInfo, TransportKind
from unihome.platforms.base import DeviceCatalog, Platform, TransportSpec
from unihome.transports.base import Transport

_EXPORTS: dict[str, tuple[str, str]] = {
    "AqaraCloudApi": (".cloud", "AqaraCloudApi"),
    "AqaraCloudTransport": (".cloud", "AqaraCloudTransport"),
    "UnconfiguredAqaraCloud": (".cloud", "UnconfiguredAqaraCloud"),
    "LumiLanConverter": (".converters", "LumiLanConverter"),
    "LumiZigbeeConverter": (".converters", "LumiZigbeeConverter"),
    "AqaraLanConfig": (".lan", "AqaraLanConfig"),
    "AqaraLanTransport": (".lan", "AqaraLanTransport"),
    "UdpLanSocket": (".lan", "UdpLanSocket"),
    "lan_key": (".lan", "lan_key"),
}

__all__ = [
    "AqaraCloudApi",
    "AqaraCloudTransport",
    "AqaraLanConfig",
    "AqaraLanTransport",
    "AqaraPlatform",
    "LumiLanConverter",
    "LumiZigbeeConverter",
    "UdpLanSocket",
    "UnconfiguredAqaraCloud",
    "lan_key",
    "platform",
]


def _provider(providers: Any, name: str) -> Any:
    if providers is None:
        return None
    if isinstance(providers, Mapping):
        return providers.get(name)
    return getattr(providers, name, None)


def _devices(raw: Any, parent: str | None) -> list[DeviceInfo]:
    out = []
    for d in raw or []:
        if isinstance(d, DeviceInfo):
            out.append(d)
        elif isinstance(d, Mapping) and d.get("did"):
            out.append(DeviceInfo(did=str(d["did"]), model=str(d.get("model") or ""),
                                  name=str(d.get("name") or ""), parent_did=d.get("parent_did") or parent,
                                  protocol=str(d.get("protocol") or "zigbee")))
    return out


class AqaraPlatform(Platform):
    name = "aqara"
    title = "Aqara"
    version = "1"

    def __init__(self) -> None:
        from .catalog import build_catalog, lan_model_index
        from .converters import LumiLanConverter, LumiZigbeeConverter
        from .discovery import ConfiguredDiscovery, LanWhoisDiscovery, ZeroconfDiscovery

        self._catalog = build_catalog()
        self._lan_models = lan_model_index(self._catalog)
        self._converters = {
            "lumi_zigbee": LumiZigbeeConverter(),
            "lumi_lan": LumiLanConverter(self._lan_models),
        }
        self._specs = (
            TransportSpec("rooted", TransportKind.GATEWAY_ROOT, self._make_rooted, local=True,
                          push=True, requires=("host",),
                          description="Rooted hub, internal mosquitto (XG3 style)"),
            TransportSpec("lan", TransportKind.MIIO_LAN, self._make_lan, local=True, push=True,
                          requires=("host",), description="lumi LAN protocol, UDP 9898"),
            TransportSpec("cloud", TransportKind.CLOUD_HTTP, self._make_cloud, local=False,
                          description="Aqara cloud fallback (stub until a client is configured)"),
        )
        self._discovery = (ConfiguredDiscovery(self._catalog), ZeroconfDiscovery(self._catalog),
                           LanWhoisDiscovery(self._catalog))

    def transports(self) -> tuple[TransportSpec, ...]:
        return self._specs

    def discovery(self) -> tuple[Any, ...]:
        return self._discovery

    def catalog(self) -> DeviceCatalog:
        return self._catalog

    def converters(self) -> Mapping[str, Any]:
        return self._converters

    # -- factories (no I/O) ------------------------------------------------
    def _make_rooted(self, bus: EventBus, opts: Mapping[str, Any], providers: Any) -> Transport:
        from unihome.transports.gateway_root import GatewayRootConfig, GatewayRootTransport

        host = str(opts["host"])
        cfg = GatewayRootConfig(host=host, port=int(opts.get("port", 1883)),
                                client_id=str(opts.get("client_id", "unihome-aqara")))
        if opts.get("username") is not None:
            cfg.username = str(opts["username"])
        if opts.get("password") is not None:
            cfg.password = str(opts["password"])
        if opts.get("subscribe_topics"):
            cfg.subscribe_topics = tuple(opts["subscribe_topics"])
        if opts.get("zigbee_send_topic"):
            cfg.zigbee_send_topic = str(opts["zigbee_send_topic"])
        hub_did = opts.get("did")
        devices = _devices(opts.get("devices"), hub_did)
        model = str(opts.get("model") or "")
        if hub_did:
            entry = self._catalog.get(model)
            devices.insert(0, DeviceInfo(did=str(hub_did), model=entry.model if entry else model,
                                         name=entry.name if entry else "Aqara hub", ip=host,
                                         protocol="wifi", extra={"platform": self.name}))
        cfg.devices = devices
        return GatewayRootTransport(bus, cfg, mqtt_client=opts.get("mqtt_client"))

    def _make_lan(self, bus: EventBus, opts: Mapping[str, Any], providers: Any) -> Transport:
        from .lan import AqaraLanConfig, AqaraLanTransport

        host = str(opts["host"])
        password = opts.get("password")
        getter = _provider(providers, "aqara_lan_password")
        if password is None and callable(getter):
            password = getter(host)
        cfg = AqaraLanConfig(host=host, port=int(opts.get("port", 9898)),
                             password=password, proto=str(opts.get("proto", "1")),
                             hub_model=str(opts.get("model") or ""),
                             timeout=float(opts.get("timeout", 2.0)))
        return AqaraLanTransport(bus, cfg, converter=self._converters["lumi_lan"],
                                 sock=opts.get("socket"))

    def _make_cloud(self, bus: EventBus, opts: Mapping[str, Any], providers: Any) -> Transport:
        from .cloud import AqaraCloudTransport

        api = opts.get("api")
        if api is None:
            getter = _provider(providers, "aqara_cloud")
            api = getter() if callable(getter) else None
        return AqaraCloudTransport(bus, api, res_maps=opts.get("res_maps"))


def __getattr__(name: str) -> Any:
    if name == "platform":
        val = AqaraPlatform()
        globals()["platform"] = val
        return val
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    sub = target[0]
    if sub == ".cloud":
        from . import cloud as mod
    elif sub == ".converters":
        from . import converters as mod
    elif sub == ".lan":
        from . import lan as mod
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    val = getattr(mod, target[1])
    globals()[name] = val
    return val


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
