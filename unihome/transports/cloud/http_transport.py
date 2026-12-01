"""CLOUD_HTTP transport: request/response fallback through the Xiaomi cloud."""
from __future__ import annotations

import time
from collections.abc import Awaitable, Callable, Iterable
from typing import Any, TypeVar

from unihome.core import bus as topics
from unihome.core.bus import EventBus
from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue, TransportKind
from unihome.transports.base import Transport, TransportError
from unihome.transports.cloud.api import CloudApi

T = TypeVar("T")
_EWMA = 0.2


class CloudHttpTransport(Transport):
    kind = TransportKind.CLOUD_HTTP

    def __init__(self, bus: EventBus, api: CloudApi, *, list_on_start: bool = True,
                 clock: Callable[[], float] = time.monotonic) -> None:
        super().__init__(bus)
        self.api = api
        self._list_on_start = list_on_start
        self._clock = clock
        self._devices: dict[str, DeviceInfo] = {}

    async def start(self) -> None:
        await self.api.open()
        if self._list_on_start:
            try:
                await self.list_devices()
            except TransportError:
                # health already records it; the router will retry later
                pass

    async def stop(self) -> None:
        await self.api.close()
        self.health.connected = False

    async def _timed(self, coro: Awaitable[T]) -> T:
        t0 = self._clock()
        try:
            res = await coro
        except TransportError as e:
            self.health.errors += 1
            self.health.last_error = str(e)[:200]
            self.health.connected = False
            raise
        except Exception as e:  # unexpected: surface as TransportError for failover
            self.health.errors += 1
            self.health.last_error = type(e).__name__
            self.health.connected = False
            raise TransportError(f"cloud request failed: {type(e).__name__}") from e
        now = self._clock()
        ms = (now - t0) * 1000.0
        h = self.health
        h.rtt_ms_ewma = ms if h.rtt_ms_ewma is None else (1 - _EWMA) * h.rtt_ms_ewma + _EWMA * ms
        h.last_ok = now
        h.connected = True
        return res

    async def list_devices(self) -> list[DeviceInfo]:
        devs = await self._timed(self.api.device_list())
        self._devices = {d.did: d for d in devs}
        self.bus.publish(topics.DEVICES, (self.kind, list(devs)))
        for d in devs:
            if d.online is not None:
                self.bus.publish(topics.AVAILABILITY, (d.did, d.online, self.kind))
        return devs

    def can_reach(self, did: str) -> bool:
        return did in self._devices

    @property
    def devices(self) -> dict[str, DeviceInfo]:
        return dict(self._devices)

    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        keys = list(keys)
        if not keys:
            return []
        return await self._timed(self.api.prop_get(keys, self.kind))

    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]:
        values = list(values)
        if not values:
            return []
        return await self._timed(self.api.prop_set(values, self.kind))

    async def call_action(self, call: ActionCall) -> dict[str, Any]:
        return await self._timed(self.api.action(call))
