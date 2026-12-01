"""Default wiring of the real stack (bus + transports + router + hub).

The other lanes are developed in parallel, so the exact constructors are an
assumption documented in ``docs/contract-requests/daemon.md``. Everything is
imported lazily and any mismatch is reported as :class:`StackUnavailable` with a
readable message. The daemon itself is tested through injected fakes.
"""
from __future__ import annotations

import importlib
import logging
from typing import Any

from unihome.core.bus import EventBus
from unihome.core.types import TransportKind

from .config import Config
from .interfaces import HubLike

_LOG = logging.getLogger(__name__)

#: kind -> module that exposes ``create_transport(kind, bus, options) -> Transport``
TRANSPORT_MODULES: dict[TransportKind, str] = {
    TransportKind.XIAOMIHUB: "unihome.transports.xiaomihub",
    TransportKind.GATEWAY_ROOT: "unihome.transports.gateway_root",
    TransportKind.CENTRAL_MIPS: "unihome.transports.central_mips",
    TransportKind.MIIO_LAN: "unihome.transports.miio_lan",
    TransportKind.CLOUD_MQTT: "unihome.transports.cloud",
    TransportKind.CLOUD_HTTP: "unihome.transports.cloud",
}


class StackUnavailable(RuntimeError):
    """The real core/router/transport modules are missing or do not match the contract."""


def _load(module: str, attr: str) -> Any:
    try:
        return getattr(importlib.import_module(module), attr)
    except (ImportError, AttributeError) as exc:
        raise StackUnavailable(f"{module}.{attr} is not available ({exc})") from None


async def default_stack_factory(cfg: Config) -> tuple[EventBus, HubLike]:
    bus = EventBus()
    transports = []
    priorities: dict[TransportKind, int] = {}
    for kind, tc in cfg.transports.items():
        if not tc.enabled:
            continue
        create = _load(TRANSPORT_MODULES[kind], "create_transport")
        transports.append(create(kind, bus, dict(tc.options)))
        priorities[kind] = tc.priority
        _LOG.info("transport %s enabled (priority %d)", kind.value, tc.priority)
    if not transports:
        raise StackUnavailable("no transport is enabled; add one under 'transports:' in the config")
    router_cls = _load("unihome.router", "TransportRouter")
    hub_cls = _load("unihome.core.hub", "Hub")
    router = router_cls(bus, transports, priorities=priorities)
    return bus, hub_cls(bus, router)
