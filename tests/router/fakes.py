"""Fake transports with controlled delays and failures. No I/O."""
from __future__ import annotations

import asyncio
from collections.abc import Iterable

from unihome.core.bus import EventBus
from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue, TransportKind
from unihome.transports.base import NotSupported, Transport, TransportError


class FakeTransport(Transport):
    def __init__(self, kind: TransportKind, bus: EventBus, *, reach: Iterable[str] = ("d1",),
                 delay: float = 0.0) -> None:
        self.kind = kind
        super().__init__(bus)
        self.reach = set(reach)
        self.delay = delay
        self.fail: BaseException | type[BaseException] | None = None
        self.fail_times: int | None = None   # None = always while fail is set
        self.calls: list[tuple[str, object]] = []
        self.store: dict[PropKey, object] = {}
        self.started = self.stopped = False

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True

    async def list_devices(self) -> list[DeviceInfo]:
        return [DeviceInfo(did=d, model="fake.model") for d in sorted(self.reach)]

    def can_reach(self, did: str) -> bool:
        return did in self.reach

    async def _maybe(self, op: str, arg: object) -> None:
        self.calls.append((op, arg))
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail is not None:
            if self.fail_times is not None:
                if self.fail_times <= 0:
                    return
                self.fail_times -= 1
            raise self.fail if isinstance(self.fail, BaseException) else self.fail("fake")

    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        keys = list(keys)
        await self._maybe("get", keys)
        return [PropValue(key=k, value=self.store.get(k, f"{self.kind.value}:{k.piid}"))
                for k in keys]

    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]:
        values = list(values)
        await self._maybe("set", values)
        for v in values:
            self.store[v.key] = v.value
        return [PropValue(key=v.key, value=v.value, code=0) for v in values]

    async def call_action(self, call: ActionCall) -> dict:
        await self._maybe("action", call)
        return {"code": 0, "via": self.kind.value}


__all__ = ["FakeTransport", "NotSupported", "TransportError"]
