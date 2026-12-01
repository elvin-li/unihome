"""Routing quality: which path the router picks when paths differ per operation.

The ``router`` group measures the router's own overhead with paths that answer inline.
This group gives each fake path a latency per operation (read / write / action), a failure
rate and a slow tail, then measures what the caller sees through the router with its default
config. All delays are ``asyncio.sleep`` in this process; nothing leaves the process.

Scenarios:

* ``split_ops``: the hub path is slow for reads and fast for writes, miio is the opposite.
  A router that learns per operation uses the hub for writes and miio for reads.
* ``flaky``: the hub path fails 40% of requests at once; miio always answers in 8 ms.
* ``read_tail``: gateway_root answers reads in 2 ms but 5% of reads stall for 500 ms;
  miio answers in 10 ms. A hedge fired at the measured p95 hides the stall.
* ``write_tail``: gateway_root writes take 2 ms but 5% stall for 1.5 s; miio writes take 10 ms.
  A timeout derived from measured latency fails over instead of waiting.
"""
from __future__ import annotations

import asyncio
import logging
import random
import time
from collections.abc import Iterable
from typing import Any

from unihome.core.bus import EventBus
from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue, TransportKind
from unihome.router import RouterConfig, TransportRouter
from unihome.transports.base import Transport, TransportError

from .common import summarize

K = TransportKind


class OpFake(Transport):
    """Fake path with a latency per op, a failure rate and a slow tail."""

    def __init__(self, kind: TransportKind, bus: EventBus, rng: random.Random, *,
                 read: float, write: float, action: float, fail: float = 0.0,
                 tail_p: float = 0.0, tail_s: float = 0.0, tail_ops: tuple[str, ...] = ()) -> None:
        self.kind = kind
        super().__init__(bus)
        self.rng = rng
        self.lat = {"read": read, "write": write, "action": action}
        self.fail = fail
        self.tail_p, self.tail_s, self.tail_ops = tail_p, tail_s, tail_ops
        self.calls = {"read": 0, "write": 0, "action": 0}

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    async def list_devices(self) -> list[DeviceInfo]:
        return [DeviceInfo(did="d1", model="fake.model")]

    def can_reach(self, did: str) -> bool:
        return True

    async def _go(self, op: str) -> None:
        self.calls[op] += 1
        if self.fail and self.rng.random() < self.fail:
            await asyncio.sleep(0.001)
            raise TransportError("fake failure")
        d = self.lat[op]
        if op in self.tail_ops and self.rng.random() < self.tail_p:
            d = self.tail_s
        await asyncio.sleep(d)

    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        keys = list(keys)
        await self._go("read")
        return [PropValue(key=k, value=1) for k in keys]

    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]:
        values = list(values)
        await self._go("write")
        return [PropValue(key=v.key, value=v.value) for v in values]

    async def call_action(self, call: ActionCall) -> dict:
        await self._go("action")
        return {"code": 0}


KEY = PropKey("d1", 2, 1)


async def _run(paths: list[OpFake], bus: EventBus, n: int, ops: tuple[str, ...]) -> dict[str, Any]:
    router = TransportRouter(paths, bus, config=RouterConfig())
    lat: dict[str, list[float]] = {op: [] for op in ops}
    errors = 0
    for i in range(n):
        for op in ops:
            t0 = time.perf_counter()
            try:
                if op == "read":
                    await router.get_props([KEY])
                elif op == "write":
                    await router.set_props([PropValue(KEY, i)])
                else:
                    await router.call_action(ActionCall("d1", 3, 1))
            except TransportError:
                errors += 1
            lat[op].append((time.perf_counter() - t0) * 1000.0)
    out: dict[str, Any] = {op: summarize(v) for op, v in lat.items()}
    out["errors"] = errors
    out["calls"] = {router.name_of(p): dict(p.calls) for p in paths}
    await router.stop()
    return out


async def bench_routing(quick: bool) -> dict[str, Any]:
    logging.getLogger("unihome.router").setLevel(logging.CRITICAL)
    n = 20 if quick else 300
    out: dict[str, Any] = {}

    bus = EventBus()
    rng = random.Random(1)
    out["split_ops"] = await _run([
        OpFake(K.XIAOMIHUB, bus, rng, read=0.030, write=0.002, action=0.002),
        OpFake(K.MIIO_LAN, bus, rng, read=0.003, write=0.025, action=0.025),
    ], bus, n, ("read", "write"))

    bus = EventBus()
    rng = random.Random(2)
    out["flaky"] = await _run([
        OpFake(K.XIAOMIHUB, bus, rng, read=0.002, write=0.002, action=0.002, fail=0.4),
        OpFake(K.MIIO_LAN, bus, rng, read=0.008, write=0.008, action=0.008),
    ], bus, n, ("read",))

    bus = EventBus()
    rng = random.Random(3)
    out["read_tail"] = await _run([
        OpFake(K.GATEWAY_ROOT, bus, rng, read=0.002, write=0.002, action=0.002,
               tail_p=0.05, tail_s=0.5, tail_ops=("read",)),
        OpFake(K.MIIO_LAN, bus, rng, read=0.010, write=0.010, action=0.010),
    ], bus, n, ("read",))

    bus = EventBus()
    rng = random.Random(4)
    out["write_tail"] = await _run([
        OpFake(K.GATEWAY_ROOT, bus, rng, read=0.002, write=0.002, action=0.002,
               tail_p=0.05, tail_s=1.5, tail_ops=("write",)),
        OpFake(K.MIIO_LAN, bus, rng, read=0.010, write=0.010, action=0.010),
    ], bus, n // 2 if not quick else n, ("write",))
    return out
