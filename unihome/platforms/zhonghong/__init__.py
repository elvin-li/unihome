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

import builtins
from collections.abc import Mapping
import sys
from typing import Any

from unihome.core.bus import EventBus
from unihome.core.types import TransportKind
from unihome.platforms._lan_common import (
    SimpleLanPlatformMixin,
    coerce_port,
    expand_exports,
    extract_spec_loader,
    resolve_lazy_export,
)
from unihome.platforms.base import DeviceCatalog, DeviceModel, Platform, TransportSpec
from unihome.transports.base import Transport

_EXPORTS = expand_exports({
    ".client": ("ZhongHongClient", "ZhongHongConfig", "ZhongHongUdpClient"),
    ".converter": ("MODEL", "SPEC_DOC", "URN", "ZhongHongConverter"),
    ".protocol": ("UnitFault", "query_faults"),
    ".transport": ("ZhongHongTransport", "register_spec"),
})

__all__ = sorted({*_EXPORTS, "ZhongHongPlatform", "entry_platform_options", "platform", "protocol"})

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
            if a.isascii() and a.isdigit() and b.isascii() and b.isdigit():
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


class ZhongHongPlatform(SimpleLanPlatformMixin, Platform):
    name = "zhonghong"
    title = "ZhongHong VRF"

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
        conv = ZhongHongConverter()
        self._converters = {conv.name: conv}
        self._catalog = DeviceCatalog((
            DeviceModel(
                model=MODEL,
                name="ZhongHong VRF indoor unit",
                vendor="ZhongHong",
                role="device",
                family="VRF",
                protocol="rs485",
                transports=("udp", "tcp"),
                converter=conv.name,
            ),
        ))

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

        raw_port = opts.get("port")
        port = default_port if raw_port in (None, "") else int(raw_port)
        raw_gw = opts.get("gateway_addr")
        gw = default_gw if raw_gw in (None, "") else int(raw_gw)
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
        return ZhongHongTransport(
            bus, cfg, units=_units(opts.get("units")), spec_loader=extract_spec_loader(providers)
        )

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
    gw_addr = default_gw
    if not isinstance(gw_raw, bool) and gw_raw not in (None, ""):
        try:
            parsed_gw = int(gw_raw)
        except (TypeError, ValueError):
            parsed_gw = -1
        if 0 <= parsed_gw <= 255:
            gw_addr = parsed_gw
    t: dict[str, Any] = {
        "host": host,
        "port": coerce_port(zh.get("port"), default_port),
        "gateway_addr": gw_addr,
    }
    if zh.get("units"):
        t["units"] = list(zh["units"])
    return {"enabled": True, "transports": {mode: [t]}}


def __getattr__(name: str) -> Any:
    if name == "protocol":
        mod_name = f"{__name__}.protocol"
        _proto = sys.modules.get(mod_name)
        if _proto is None:
            _proto = builtins.__import__(mod_name, globals(), None, ("__name__",), 0)
        globals()["protocol"] = _proto
        return _proto
    return resolve_lazy_export(__name__, globals(), name, _EXPORTS, lambda: ZhongHongPlatform)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
