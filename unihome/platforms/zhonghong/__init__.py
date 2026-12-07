"""ZhongHong (中宏/中弘) VRF air-conditioning gateway platform.

One gateway, typed in by the user (host, UDP port 43708 or TCP port 9999), reaches every
indoor unit on its VRF bus; each unit becomes an HA ``climate`` entity. There is no
discovery: the platform never scans the LAN. Options (``options["platforms"]``)::

    {"zhonghong": {"enabled": true,
                   "transports": {"udp": [{"host": "10.0.0.9", "port": 43708,
                                           "gateway_addr": 0}]}}}

Implements the public V2.37 wire protocol and clean-room frame codec inspired by the
Apache-2.0 driver ``zhong-hong-hvac`` and Home Assistant's ``zhong_hong`` platform;
nothing is vendored.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from unihome.core.bus import EventBus
from unihome.core.types import TransportKind
from unihome.platforms.base import DeviceCatalog, DeviceModel, Platform, TransportSpec
from unihome.transports.base import Transport

_EXPORTS: dict[str, tuple[str, str]] = {
    "ZhongHongClient": (".client", "ZhongHongClient"),
    "ZhongHongConfig": (".client", "ZhongHongConfig"),
    "ZhongHongUdpClient": (".client", "ZhongHongUdpClient"),
    "MODEL": (".converter", "MODEL"),
    "SPEC_DOC": (".converter", "SPEC_DOC"),
    "URN": (".converter", "URN"),
    "ZhongHongConverter": (".converter", "ZhongHongConverter"),
    "UnitFault": (".protocol", "UnitFault"),
    "query_faults": (".protocol", "query_faults"),
    "ZhongHongTransport": (".transport", "ZhongHongTransport"),
    "register_spec": (".transport", "register_spec"),
}

__all__ = [
    "MODEL",
    "SPEC_DOC",
    "URN",
    "UnitFault",
    "ZhongHongClient",
    "ZhongHongConfig",
    "ZhongHongConverter",
    "ZhongHongPlatform",
    "ZhongHongTransport",
    "ZhongHongUdpClient",
    "entry_platform_options",
    "platform",
    "protocol",
    "query_faults",
    "register_spec",
]

#: keys of the per-gateway transport options
_TIMING_KEYS = (
    "connect_timeout",
    "probe_interval",
    "poll_interval",
    "probe_timeout",
    "ack_timeout",
    "min_command_gap",
)


def _units(raw: Any) -> list[tuple[int, int, str, str]]:
    """Optional pre-declared units ``[{"outdoor": 1, "indoor": 2, "name": "..", "room": ".."}, "1-3"]``."""
    out: list[tuple[int, int, str, str]] = []
    for item in raw or ():
        if isinstance(item, str):
            a, _, b = item.partition("-")
            if a.isdigit() and b.isdigit():
                out.append((int(a), int(b), "", ""))
        elif isinstance(item, Mapping):
            try:
                o, i = int(item["outdoor"]), int(item["indoor"])
            except (KeyError, TypeError, ValueError):
                continue
            out.append((
                o,
                i,
                str(item.get("name") or ""),
                str(item.get("room") or ""),
            ))
        elif isinstance(item, (tuple, list)) and len(item) >= 2:
            try:
                o, i = int(item[0]), int(item[1])
            except (TypeError, ValueError):
                continue
            out.append((
                o,
                i,
                str(item[2] or "") if len(item) > 2 else "",
                str(item[3] or "") if len(item) > 3 else "",
            ))
    return [u for u in out if 0 <= u[0] <= 255 and 0 <= u[1] <= 255]


class ZhongHongPlatform(Platform):
    name = "zhonghong"
    title = "ZhongHong VRF"
    version = "1"

    def __init__(self) -> None:
        from .converter import MODEL, ZhongHongConverter

        self._specs = (
            TransportSpec(
                "udp",
                TransportKind.MIIO_LAN,
                self._make_udp,
                local=True,
                push=True,
                requires=("host",),
                description="ZhongHong VRF gateway over local UDP (43708)",
            ),
            TransportSpec(
                "tcp",
                TransportKind.MIIO_LAN,
                self._make_tcp,
                local=True,
                push=True,
                requires=("host",),
                description="ZhongHong VRF gateway, one persistent TCP socket (9999)",
            ),
        )
        self._converter = ZhongHongConverter()
        self._catalog = DeviceCatalog((
            DeviceModel(
                model=MODEL,
                name="ZhongHong VRF indoor unit",
                vendor="ZhongHong",
                role="device",
                family="VRF",
                protocol="rs485",
                transports=("udp", "tcp"),
                converter=self._converter.name,
            ),
        ))

    def transports(self) -> tuple[TransportSpec, ...]:
        return self._specs

    def catalog(self) -> DeviceCatalog:
        return self._catalog

    def converters(self) -> dict[str, Any]:
        return {self._converter.name: self._converter}

    def _build(
        self,
        mode: str,
        default_port: int,
        default_gw: int,
        bus: EventBus,
        opts: Mapping[str, Any],
        providers: Any,
    ) -> Transport:
        from .client import ZhongHongConfig
        from .transport import ZhongHongTransport

        port = int(opts.get("port") or default_port)
        gw = int(opts.get("gateway_addr", default_gw))
        if not 1 <= port <= 65535 or not 0 <= gw <= 255:
            raise ValueError("zhonghong port or gateway address out of range")
        cfg = ZhongHongConfig(
            host=str(opts["host"]).strip(),
            port=port,
            gateway_addr=gw,
            transport=mode,
            name=str(opts.get("name") or ""),
            key=str(opts.get("id") or ""),
        )
        if mode == "udp" and "probe_timeout" not in opts:
            cfg.probe_timeout = 2.0
        for k in _TIMING_KEYS:
            if k in opts:
                setattr(cfg, k, float(opts[k]))
        loader = getattr(providers, "spec_loader", None) if providers is not None else None
        if loader is None and isinstance(providers, Mapping):
            loader = providers.get("spec_loader")
        return ZhongHongTransport(bus, cfg, units=_units(opts.get("units")), spec_loader=loader)

    def _make_udp(self, bus: EventBus, opts: Mapping[str, Any], providers: Any) -> Transport:
        from . import protocol

        return self._build(
            "udp", protocol.DEFAULT_UDP_PORT, protocol.DEFAULT_UDP_GATEWAY_ADDR, bus, opts, providers
        )

    def _make_tcp(self, bus: EventBus, opts: Mapping[str, Any], providers: Any) -> Transport:
        from . import protocol

        return self._build(
            "tcp", protocol.DEFAULT_PORT, protocol.DEFAULT_GATEWAY_ADDR, bus, opts, providers
        )


def entry_platform_options(options: Mapping[str, Any]) -> dict[str, Any] | None:
    """``options["zhonghong"]`` (the panel section) -> the ``platforms["zhonghong"]`` entry.

    Off unless a host is set; ``enabled: false`` turns it off with the host kept.
    Defaults to UDP port 43708 (active on all Keil-EWEB firmwares, including local-only B17).
    """
    from . import protocol

    zh = options.get("zhonghong") if isinstance(options.get("zhonghong"), Mapping) else {}
    host = str(zh.get("host") or "").strip()
    if not host or zh.get("enabled") is False:
        return None
    mode = str(zh.get("transport") or "udp").strip().lower()
    if mode not in ("udp", "tcp"):
        mode = "udp"
    default_port = protocol.DEFAULT_UDP_PORT if mode == "udp" else protocol.DEFAULT_PORT
    default_gw = (
        protocol.DEFAULT_UDP_GATEWAY_ADDR if mode == "udp" else protocol.DEFAULT_GATEWAY_ADDR
    )
    gw_raw = zh.get("gateway_addr")
    t: dict[str, Any] = {
        "host": host,
        "port": int(zh.get("port") or default_port),
        "gateway_addr": default_gw if gw_raw is None else int(gw_raw),
    }
    if zh.get("units"):
        t["units"] = list(zh["units"])
    return {"enabled": True, "transports": {mode: [t]}}


def __getattr__(name: str) -> Any:
    if name == "platform":
        val = ZhongHongPlatform()
        globals()["platform"] = val
        return val
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    sub = target[0]
    if sub == ".client":
        from . import client as mod
    elif sub == ".converter":
        from . import converter as mod
    elif sub == ".protocol":
        from . import protocol as mod
    elif sub == ".transport":
        from . import transport as mod
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    val = getattr(mod, target[1])
    globals()[name] = val
    return val


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
