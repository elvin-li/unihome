"""Aqara hub discovery.

* :class:`ZeroconfDiscovery` (passive) - browses service types through the host's
  injected browser; never advertises.
* :class:`ConfiguredDiscovery` (passive) - hubs the user entered by hand.
* :class:`LanWhoisDiscovery` (**active**) - multicasts the lumi ``whois`` and collects
  ``iam`` replies. It sends a packet, so it only runs when the caller sets
  ``DiscoveryContext.allow_active`` and injects a socket factory.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from unihome.platforms.base import DeviceCatalog, DiscoveredHub, DiscoveryContext

if TYPE_CHECKING:
    from .lan import LanSocket

PLATFORM = "aqara"

DEFAULT_SERVICE_TYPES: tuple[str, ...] = (
    "_aqara._tcp.local.",
    "_aqara-setup._tcp.local.",
    "_hap._tcp.local.",
)
_HINTS = ("aqara", "lumi")


def _looks_aqara(name: str, props: Mapping[str, str]) -> bool:
    blob = " ".join([name, *(str(v) for v in props.values())]).lower()
    return any(h in blob for h in _HINTS)


def _hub_sort_key(hub: DiscoveredHub) -> tuple[str, int, str, str]:
    return (hub.host, hub.port or 0, hub.did or "", hub.source)


class ZeroconfDiscovery:
    __slots__ = ("catalog", "service_types")

    name = "zeroconf"
    active = False

    def __init__(self, catalog: DeviceCatalog,
                 service_types: Sequence[str] = DEFAULT_SERVICE_TYPES) -> None:
        self.catalog = catalog
        self.service_types = tuple(service_types)

    async def discover(self, ctx: DiscoveryContext) -> list[DiscoveredHub]:
        if ctx.browse is None:
            return []
        out: list[DiscoveredHub] = []
        for st in self.service_types:
            try:
                records = await ctx.browse(st, ctx.timeout)
            except Exception:
                continue
            for r in records:
                props = dict(r.properties)
                if st.startswith("_hap.") and not _looks_aqara(r.name, props):
                    continue
                model = props.get("model") or props.get("md") or ""
                entry = self.catalog.get(model) if model else None
                out.append(DiscoveredHub(
                    platform=PLATFORM, host=r.host, port=r.port,
                    model=entry.model if entry else model, name=r.name,
                    did=props.get("did") or None,
                    transports=entry.transports if entry else ("cloud",),
                    source=f"{self.name}:{st}",
                    properties={"service": st},
                ))
        return sorted(out, key=_hub_sort_key)


class ConfiguredDiscovery:
    __slots__ = ("catalog",)

    name = "configured"
    active = False

    def __init__(self, catalog: DeviceCatalog) -> None:
        self.catalog = catalog

    async def discover(self, ctx: DiscoveryContext) -> list[DiscoveredHub]:
        out = []
        for h in ctx.hosts:
            if h.get("platform") not in (None, PLATFORM):
                continue
            host = h.get("host")
            if not host:
                continue
            model = str(h.get("model") or "")
            entry = self.catalog.get(model)
            if h.get("platform") is None and entry is None:
                continue
            transports = tuple(h.get("transports") or (entry.transports if entry else ()))
            out.append(DiscoveredHub(platform=PLATFORM, host=str(host), port=h.get("port"),
                                     model=entry.model if entry else model,
                                     did=h.get("did"), name=str(h.get("name") or ""),
                                     transports=transports, source=self.name))
        return sorted(out, key=_hub_sort_key)


SocketFactory = Callable[[], "LanSocket"]


class LanWhoisDiscovery:
    __slots__ = ("catalog",)

    name = "lan_whois"
    active = True

    def __init__(self, catalog: DeviceCatalog) -> None:
        self.catalog = catalog

    async def discover(self, ctx: DiscoveryContext) -> list[DiscoveredHub]:
        from .lan import MULTICAST_GROUP, WHOIS_PORT

        factory: SocketFactory | None = ctx.extra.get("aqara_lan_socket")
        if not ctx.allow_active or factory is None:
            return []
        sock = factory()
        found: dict[str, DiscoveredHub] = {}

        def _h(msg: dict[str, Any], addr: tuple[str, int]) -> None:
            if msg.get("cmd") != "iam":
                return
            ip = str(msg.get("ip") or addr[0])
            short = str(msg.get("model") or "")
            full = short if short.startswith("lumi.") else f"lumi.{short}" if short else ""
            entry = self.catalog.get(full) or self.catalog.get(short)
            raw_port = msg.get("port")
            if isinstance(raw_port, bool):
                port = 9898
            else:
                try:
                    port = int(raw_port or 9898)
                except (TypeError, ValueError, OverflowError):
                    port = 9898
                if not 1 <= port <= 65535:
                    port = 9898
            found[ip] = DiscoveredHub(
                platform=PLATFORM, host=ip, port=port,
                model=entry.model if entry else full,
                did=f"lumi.{msg['sid']}" if isinstance(msg.get("sid"), str) else None,
                transports=("lan",), source=self.name,
                properties={"proto_version": msg.get("proto_version")},
            )

        sock.on_message(_h)
        await sock.open()
        try:
            await sock.send({"cmd": "whois"}, (MULTICAST_GROUP, WHOIS_PORT))
            await asyncio.sleep(ctx.timeout)
        finally:
            await sock.close()
        return sorted(found.values(), key=_hub_sort_key)
