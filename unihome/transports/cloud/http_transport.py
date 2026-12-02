"""CLOUD_HTTP transport: request/response fallback through the Xiaomi cloud."""
from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Iterable
from typing import Any, TypeVar

from unihome.core import bus as topics
from unihome.core.bus import EventBus
from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue, TransportKind
from unihome.net.engine import cancel_task
from unihome.transports.base import Transport, TransportError
from unihome.transports.cloud.api import CloudApi

T = TypeVar("T")
_EWMA = 0.2


class CloudHttpTransport(Transport):
    kind = TransportKind.CLOUD_HTTP

    def __init__(self, bus: EventBus, api: CloudApi, *, list_on_start: bool = True,
                 initial_devices: Iterable[DeviceInfo] = (), retry_delay_s: float = 5.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        super().__init__(bus)
        self.api = api
        self._list_on_start = list_on_start
        self._retry_delay_s = float(retry_delay_s)
        self._retry_task: asyncio.Task[None] | None = None
        self._stopping = False
        self._clock = clock
        self._devices: dict[str, DeviceInfo] = {
            d.did: d for d in initial_devices if getattr(d, "did", None)
        }

    async def start(self) -> None:
        self._stopping = False
        await self.api.open()
        if self._list_on_start:
            try:
                await self.list_devices()
            except TransportError:
                # Seeded devices remain reachable while background retry refreshes the live list.
                if self._retry_task is None or self._retry_task.done():
                    self._retry_task = asyncio.create_task(self._retry_list_devices())

    async def _retry_list_devices(self) -> None:
        delay = max(0.05, self._retry_delay_s)
        while not self._stopping:
            await asyncio.sleep(delay)
            if self._stopping:
                return
            try:
                await self.list_devices()
                return
            except TransportError:
                delay = min(delay * 2.0, 60.0)

    async def stop(self) -> None:
        self._stopping = True
        await cancel_task(self._retry_task)
        self._retry_task = None
        await self.api.close()
        self.health.connected = False
        self.health.state = "idle"

    async def _timed(self, coro: Awaitable[T]) -> T:
        t0 = self._clock()
        try:
            res = await coro
        except TransportError as e:
            self._record_error(e, disconnect=True)
            raise
        except Exception as e:  # unexpected: surface as TransportError for failover
            self._record_error(type(e).__name__, disconnect=True)
            raise TransportError(f"cloud request failed: {type(e).__name__}") from e
        now = self._clock()
        self._record_rtt((now - t0) * 1000.0, alpha=_EWMA, clock=lambda: now, update_state=True)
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
