"""Platform plugin API.

A *platform* is one device ecosystem (Aqara, a future Tuya or Matter bridge, ...).
It plugs into UniHome without touching core by declaring four things:

* **transports** - :class:`TransportSpec` entries: how to build each
  :class:`~unihome.transports.base.Transport` the ecosystem offers, from
  JSON-like options and injected providers.
* **discovery** - :class:`Discovery` objects that find hubs. Discovery is passive
  by default (zeroconf *browse*, configured hosts). Anything that sends a packet
  must set ``active = True`` and only runs when the caller opts in.
* **catalog** - a :class:`DeviceCatalog` of :class:`DeviceModel` entries (hubs and
  sub-devices) with the transports each supports.
* **converters** - named :class:`Converter` objects that turn ecosystem payloads
  into :class:`~unihome.core.types.PropValue` / :class:`~unihome.core.types.Event`
  and encode writes back.

Platforms are registered in :class:`unihome.platforms.registry.PlatformRegistry`,
either explicitly, from the built-in list, or from the ``unihome.platforms``
entry-point group.
"""
from __future__ import annotations

import abc
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from unihome.core.bus import EventBus
from unihome.core.types import ActionCall, DeviceInfo, Event, PropKey, PropValue, TransportKind
from unihome.transports.base import Transport

# --------------------------------------------------------------------------- transports

#: ``factory(bus, options, providers) -> Transport``. ``options`` is the per-transport
#: dict from the user's config; ``providers`` is whatever the host injects (the stack's
#: ``Providers`` object, or a plain mapping in tests). Factories never do I/O.
TransportFactory = Callable[[EventBus, Mapping[str, Any], Any], Transport]


@dataclass(frozen=True, slots=True)
class TransportSpec:
    """One way a platform reaches its devices."""

    name: str                       # unique within the platform, e.g. "rooted"
    kind: TransportKind             # router kind; decides default priority
    factory: TransportFactory
    local: bool = True              # False for cloud paths
    push: bool = False
    priority: int | None = None     # overrides DEFAULT_PRIORITY[kind] when set
    requires: tuple[str, ...] = ()  # option keys that must be present, e.g. ("host",)
    description: str = ""

    def missing(self, options: Mapping[str, Any]) -> list[str]:
        return [k for k in self.requires if options.get(k) in (None, "")]


# --------------------------------------------------------------------------- discovery

@dataclass(frozen=True, slots=True)
class ServiceInfo:
    """A zeroconf record as the host's browser reports it (browse only)."""

    type: str
    name: str
    host: str
    port: int
    properties: Mapping[str, str] = field(default_factory=dict)


#: ``browse(service_type, timeout) -> list[ServiceInfo]``; injected by the host.
Browser = Callable[[str, float], Awaitable[list[ServiceInfo]]]


@dataclass(slots=True)
class DiscoveryContext:
    """What a :class:`Discovery` may use. Everything is injected; nothing global."""

    browse: Browser | None = None
    timeout: float = 3.0
    allow_active: bool = False      # discovery that sends packets runs only when True
    hosts: Sequence[Mapping[str, Any]] = ()   # hubs the user configured by hand
    extra: dict[str, Any] = field(default_factory=dict)  # platform-specific injectables


@dataclass(slots=True)
class DiscoveredHub:
    platform: str
    host: str
    model: str = ""
    port: int | None = None
    did: str | None = None
    name: str = ""
    transports: tuple[str, ...] = ()        # TransportSpec names this hub can use
    source: str = ""                        # which Discovery found it
    properties: dict[str, Any] = field(default_factory=dict)

    @property
    def key(self) -> str:
        return self.did or f"{self.host}:{self.port or ''}"


@runtime_checkable
class Discovery(Protocol):
    name: str
    active: bool

    async def discover(self, ctx: DiscoveryContext) -> list[DiscoveredHub]: ...


# --------------------------------------------------------------------------- catalog

@dataclass(frozen=True, slots=True)
class DeviceModel:
    """One catalog entry. ``model`` is the vendor model id (e.g. ``lumi.gateway.aqcn02``)."""

    model: str
    name: str
    vendor: str = ""
    role: str = "device"                    # hub | device
    family: str = ""                        # short marketing name, e.g. "E1"
    protocol: str = ""                      # zigbee | wifi | ble | thread | ...
    transports: tuple[str, ...] = ()        # TransportSpec names that can reach it
    converter: str | None = None            # Converter name in Platform.converters()
    aliases: tuple[str, ...] = ()           # other ids seen for the same hardware
    verified: bool = False                  # model id / mapping checked against a fixture
    notes: str = ""
    extra: Mapping[str, Any] = field(default_factory=dict)

    @property
    def ids(self) -> tuple[str, ...]:
        return (self.model, *self.aliases)


class DeviceCatalog:
    """Case-insensitive lookup by model id, alias or family name."""

    def __init__(self, models: Iterable[DeviceModel] = ()) -> None:
        self._models: list[DeviceModel] = []
        self._by_id: dict[str, DeviceModel] = {}
        for m in models:
            self.add(m)

    def add(self, model: DeviceModel) -> None:
        for mid in model.ids:
            low = mid.lower()
            if low in self._by_id:
                raise ValueError(f"duplicate model id {mid!r}")
        self._models.append(model)
        for mid in model.ids:
            self._by_id[mid.lower()] = model

    def get(self, model: str) -> DeviceModel | None:
        return self._by_id.get(model.lower()) if model else None

    def by_family(self, family: str) -> list[DeviceModel]:
        f = family.lower()
        return [m for m in self._models if m.family.lower() == f]

    def hubs(self) -> list[DeviceModel]:
        return [m for m in self._models if m.role == "hub"]

    def __contains__(self, model: object) -> bool:
        return isinstance(model, str) and self.get(model) is not None

    def __iter__(self) -> Iterator[DeviceModel]:
        return iter(self._models)

    def __len__(self) -> int:
        return len(self._models)


# --------------------------------------------------------------------------- converters

@runtime_checkable
class Converter(Protocol):
    """Translate ecosystem payloads to/from UniHome types. Pure; no I/O."""

    name: str

    def decode(self, payload: Any, *, device: DeviceInfo | None = None
               ) -> tuple[list[PropValue], list[Event]]: ...

    def encode_set(self, did: str, values: Iterable[PropValue],
                   *, device: DeviceInfo | None = None) -> Any: ...

    def encode_action(self, call: ActionCall, *, device: DeviceInfo | None = None) -> Any: ...

    def encode_get(self, did: str, keys: Iterable[PropKey],
                   *, device: DeviceInfo | None = None) -> Any: ...


# --------------------------------------------------------------------------- platform

class Platform(abc.ABC):
    """Base class for a device ecosystem. Subclasses are cheap to construct (no I/O)."""

    #: registry key, lower-case, ``[a-z0-9_]+``
    name: str = ""
    title: str = ""
    version: str = "0"

    @abc.abstractmethod
    def transports(self) -> Sequence[TransportSpec]: ...

    def discovery(self) -> Sequence[Discovery]:
        return ()

    @abc.abstractmethod
    def catalog(self) -> DeviceCatalog: ...

    def converters(self) -> Mapping[str, Converter]:
        return {}

    # -- conveniences ------------------------------------------------------
    def transport_spec(self, name: str) -> TransportSpec:
        for spec in self.transports():
            if spec.name == name:
                return spec
        raise KeyError(f"{self.name}: no transport {name!r}")

    def handles(self, model: str) -> bool:
        return model in self.catalog()

    def converter_for(self, model: str) -> Converter | None:
        entry = self.catalog().get(model)
        if entry is None or entry.converter is None:
            return None
        return self.converters().get(entry.converter)

    async def discover(self, ctx: DiscoveryContext) -> list[DiscoveredHub]:
        """Run every discovery the context allows; merge results by hub key."""
        found: dict[str, DiscoveredHub] = {}
        for d in self.discovery():
            if d.active and not ctx.allow_active:
                continue
            for hub in await d.discover(ctx):
                prev = found.get(hub.key)
                if prev is None:
                    found[hub.key] = hub
                else:
                    prev.transports = tuple(dict.fromkeys((*prev.transports, *hub.transports)))
                    prev.model = prev.model or hub.model
                    prev.name = prev.name or hub.name
                    prev.port = prev.port or hub.port
                    for k, v in hub.properties.items():
                        prev.properties.setdefault(k, v)
        return list(found.values())

    def describe(self) -> dict[str, Any]:
        """JSON-safe summary for the daemon API / UI."""
        return {
            "name": self.name,
            "title": self.title,
            "version": self.version,
            "transports": [
                {"name": s.name, "kind": s.kind.value, "local": s.local, "push": s.push,
                 "priority": s.priority, "requires": list(s.requires),
                 "description": s.description}
                for s in self.transports()
            ],
            "discovery": [{"name": d.name, "active": d.active} for d in self.discovery()],
            "models": [
                {"model": m.model, "name": m.name, "role": m.role, "family": m.family,
                 "transports": list(m.transports), "verified": m.verified}
                for m in self.catalog()
            ],
        }
