"""Transport contract. Owned by the integrator; lanes implement, never edit."""
from __future__ import annotations

import abc
import logging
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from unihome.core.bus import EventBus
from unihome.core.types import (
    HEALTH_WATCHED,
    ActionCall,
    DeviceInfo,
    PropKey,
    PropValue,
    TransportHealth as _BaseTransportHealth,
    TransportKind,
)
from unihome.net.engine import record_error, record_rtt

_LOG = logging.getLogger(__name__)


@dataclass(slots=True)
class TransportHealth(_BaseTransportHealth):
    """Transport health snapshot with optional per-instance identifier."""

    instance_id: str = ""


class TransportError(Exception):
    """Transport could not complete; router may fail over."""


class AmbiguousTransportError(TransportError):
    """Request may already have been sent; retrying a non-idempotent action is unsafe."""


class NotSupported(TransportError):
    """This transport cannot reach this device; router skips it silently."""


#: MIoT codes that say the cloud or hub answered, and the device behind it did not:
#: -704042011 device offline, -704083036 device did not answer in time. They describe the
#: device, never the path, so they are not path errors and never open a circuit.
DEVICE_OFFLINE_CODES = frozenset({-704042011, -704083036})


class DeviceOffline(TransportError):
    """The path works but the device behind it is offline (``code`` is the MIoT code).

    The router may still try another path; it counts neither as a path error nor as a
    circuit-breaker failure, and the transport's health does not change."""

    code: int | None = None

    def __init__(self, msg: str = "", *, code: int | None = None) -> None:
        super().__init__(msg)
        self.code = code


class Transport(abc.ABC):
    kind: TransportKind
    #: Keys one full-device read should send in a single ``get_props`` call. ``None`` keeps
    #: the caller's default. A path that pays a whole network round trip per call (cloud)
    #: sets it high so a refresh is one call, not one per few keys.
    read_batch: int | None = None

    def __init__(self, bus: EventBus) -> None:
        self.bus = bus
        self.health = TransportHealth(kind=self.kind)

    # Health-change notification; ``health`` is a property so a subclass that
    # assigns a new health object keeps its subscribers.
    @property
    def health(self) -> TransportHealth:
        try:
            return self.__dict__["_health"]
        except KeyError:
            raise AttributeError("health") from None

    @health.setter
    def health(self, value: TransportHealth) -> None:
        old = self.__dict__.get("_health")
        self.__dict__["_health"] = value
        if old is value or not self.__dict__.get("_health_cbs"):
            return
        if old is not None and hasattr(old, "remove_listener"):
            old.remove_listener(self._health_changed)
        if hasattr(value, "add_listener"):
            value.add_listener(self._health_changed)
        if old is None or any(getattr(old, f, None) != getattr(value, f, None) for f in HEALTH_WATCHED):
            self._health_changed(value, "health")

    def on_health_change(self, cb: Callable[[Transport, str], None]) -> Callable[[], None] | None:
        """Call ``cb(transport, field)`` right after ``health.connected``, ``health.state`` or
        ``health.last_error`` changes value (``field`` is ``"health"`` when the whole health
        object was replaced). Runs synchronously in the writer's context, so keep it short.
        Returns the unsubscribe function, or ``None`` when this health object cannot notify
        (the caller then has to poll)."""
        h = self.__dict__.get("_health")
        if not hasattr(h, "add_listener"):
            return None
        cbs: list = self.__dict__.setdefault("_health_cbs", [])
        if not cbs:
            h.add_listener(self._health_changed)
        cbs.append(cb)

        def unsubscribe() -> None:
            if cb in cbs:
                cbs.remove(cb)
            if not cbs:
                cur = self.__dict__.get("_health")
                if hasattr(cur, "remove_listener"):
                    cur.remove_listener(self._health_changed)

        return unsubscribe

    def _health_changed(self, _health: object, field: str) -> None:
        for cb in tuple(self.__dict__.get("_health_cbs") or ()):
            try:
                cb(self, field)
            except Exception:  # a subscriber must never break the transport
                _LOG.debug("health subscriber failed", exc_info=True)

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
        err_type: str | None = None,
    ) -> None:
        record_error(self.health, err, count=count, disconnect=disconnect, err_type=err_type)
