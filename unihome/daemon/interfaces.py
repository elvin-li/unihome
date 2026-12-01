"""What the daemon needs from the rest of UniHome, as structural interfaces.

``unihome.core.Hub`` (core lane) and ``TransportRouter`` (router lane) are not
imported here. The integrator wires them through a :data:`StackFactory`; tests and
``--demo`` use in-memory fakes.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from typing import Any, Protocol, runtime_checkable

from unihome.core.bus import EventBus
from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue, TransportHealth

from .config import Config


@runtime_checkable
class HubLike(Protocol):
    """Required surface. All coroutines must be cancel-safe."""

    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    async def list_devices(self) -> list[DeviceInfo]: ...
    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]: ...
    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]: ...
    async def call_action(self, call: ActionCall) -> dict: ...


# Optional extras, looked up with getattr so a minimal hub still works:
#   entities_for(device: DeviceInfo) -> list[EntitySpec | dict]   (spec -> entity map)
#   health() -> list[TransportHealth]                             (per transport state)
#   latency() -> dict[str, dict]                                  (per transport rtt stats)
#   root_plan(host, model) -> list[str]                           (dry-run plan lines)

HubExtras = {"entities_for", "health", "latency"}

#: Builds (bus, hub) from a Config. Called once by the daemon.
StackFactory = Callable[[Config], Awaitable[tuple[EventBus, HubLike]]]


def optional(hub: Any, name: str) -> Callable[..., Any] | None:
    fn = getattr(hub, name, None)
    return fn if callable(fn) else None


def health_rows(hub: Any) -> list[TransportHealth]:
    fn = optional(hub, "health")
    if fn is None:
        return []
    try:
        res = fn()
    except Exception:
        return []
    return list(res) if res else []
