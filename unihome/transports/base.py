"""Transport contract. Owned by the integrator; lanes implement, never edit."""
from __future__ import annotations

import abc
import time
from collections.abc import Callable, Iterable

from unihome.core.bus import EventBus
from unihome.core.types import (
    ActionCall,
    DeviceInfo,
    PropKey,
    PropValue,
    TransportHealth,
    TransportKind,
)
from unihome.net.engine import record_error, record_rtt


class TransportError(Exception):
    """Transport could not complete; router may fail over."""


class AmbiguousTransportError(TransportError):
    """Request may already have been sent; retrying a non-idempotent action is unsafe."""


class NotSupported(TransportError):
    """This transport cannot reach this device; router skips it silently."""


class Transport(abc.ABC):
    kind: TransportKind

    def __init__(self, bus: EventBus) -> None:
        self.bus = bus
        self.health = TransportHealth(kind=self.kind)

    # lifecycle
    @abc.abstractmethod
    async def start(self) -> None: ...

    @abc.abstractmethod
    async def stop(self) -> None: ...

    # discovery
    @abc.abstractmethod
    async def list_devices(self) -> list[DeviceInfo]:
        """Devices this transport can reach right now."""

    @abc.abstractmethod
    def can_reach(self, did: str) -> bool:
        """Cheap, sync check used by the router. No I/O."""

    # control
    @abc.abstractmethod
    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]: ...

    @abc.abstractmethod
    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]:
        """Return one PropValue per input, code != 0 on per-prop failure."""

    @abc.abstractmethod
    async def call_action(self, call: ActionCall) -> dict: ...

    async def ping(self, did: str | None = None) -> float:
        """Cheap liveness probe; returns RTT in ms. Default: unsupported, so
        the router falls back to probing with a real request."""
        raise NotSupported("ping")

    # push: transports publish PropValue / Event / availability on self.bus
    @property
    def supports_push(self) -> bool:
        return False

    # shared health helpers
    def _record_rtt(
        self,
        rtt_ms: float,
        *,
        alpha: float = 0.3,
        preserve_existing: bool = False,
        clock: Callable[[], float] | None = time.monotonic,
        update_state: bool = False,
    ) -> float:
        return record_rtt(
            self.health,
            rtt_ms,
            alpha=alpha,
            preserve_existing=preserve_existing,
            clock=clock,
            update_state=update_state,
        )

    def _record_error(
        self,
        err: BaseException | str,
        *,
        count: bool = True,
        disconnect: bool = False,
    ) -> None:
        record_error(self.health, err, count=count, disconnect=disconnect)
