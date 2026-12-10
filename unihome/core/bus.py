"""Tiny in-process pub/sub. Owned by the integrator."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

_LOG = logging.getLogger(__name__)

# topics
PROP = "prop"              # payload: PropValue
EVENT = "event"            # payload: Event
AVAILABILITY = "avail"     # payload: AvailEvent | (did: str, online: bool, source: TransportKind)
DEVICES = "devices"        # payload: DevicesEvent | (source: TransportKind, list[DeviceInfo])

Handler = Callable[[Any], None]


class AvailEvent(tuple):
    """3-tuple ``(did, online, source)`` carrying an optional ``origin`` instance."""

    origin: Any

    def __new__(
        cls, did: str, online: bool, source: Any, *, origin: Any = None
    ) -> AvailEvent:
        inst = super().__new__(cls, (did, online, source))
        inst.origin = origin
        return inst


class DevicesEvent(tuple):
    """2-tuple ``(source, infos)`` carrying an optional ``origin`` instance."""

    origin: Any

    def __new__(
        cls, source: Any, infos: Any, *, origin: Any = None
    ) -> DevicesEvent:
        inst = super().__new__(cls, (source, infos))
        inst.origin = origin
        return inst


class EventBus:
    """Sync fan-out; handlers must be fast and non-blocking.

    Handlers that need I/O should schedule a task themselves.
    """

    __slots__ = ("_subs",)

    def __init__(self) -> None:
        self._subs: dict[str, tuple[Handler, ...]] = {}

    def subscribe(self, topic: str, handler: Handler) -> Callable[[], None]:
        cur = self._subs.get(topic)
        self._subs[topic] = (*cur, handler) if cur else (handler,)
        active = True

        def _unsub() -> None:
            nonlocal active
            if not active:
                return
            active = False
            cur = self._subs.get(topic)
            if not cur:
                return
            if len(cur) == 1:
                if cur[0] == handler:
                    self._subs.pop(topic, None)
                return
            try:
                idx = cur.index(handler)
            except ValueError:
                return
            nxt = cur[:idx] + cur[idx + 1:]
            if nxt:
                self._subs[topic] = nxt
            else:
                self._subs.pop(topic, None)

        return _unsub

    def publish(self, topic: str, payload: Any) -> None:
        subs = self._subs.get(topic)
        if not subs:
            return
        # Iterate the immutable tuple directly; subscribe/unsubscribe rebind self._subs.
        for h in subs:
            try:
                h(payload)
            except Exception:  # one bad handler must not break others
                _LOG.exception("bus handler failed on %s", topic)

    async def wait_for(self, topic: str, pred: Callable[[Any], bool], timeout: float) -> Any:
        fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()

        def _h(p: Any) -> None:
            if not fut.done() and pred(p):
                fut.set_result(p)
                unsub()

        unsub = self.subscribe(topic, _h)
        try:
            return await asyncio.wait_for(fut, timeout)
        finally:
            unsub()
