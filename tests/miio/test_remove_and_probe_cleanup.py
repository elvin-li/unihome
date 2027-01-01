"""Regression tests for MiioLanTransport remove_device / probe_device_now and AdaptivePoller.unwatch cleanup."""
from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest

from unihome.core.bus import AVAILABILITY, AvailEvent, EventBus
from unihome.core.types import DeviceInfo, PropKey, TransportKind
from unihome.transports.miio_lan.polling import AdaptivePoller
from unihome.transports.miio_lan.transport import MiioLanTransport


class _DummyUdp:
    def __init__(self) -> None:
        self.sent: list[tuple[bytes, tuple[str, int]]] = []

    def sendto(self, data: bytes, addr: tuple[str, int]) -> None:
        self.sent.append((data, addr))

    def close(self) -> None:
        pass

    def get_extra_info(self, name: str, default: Any = None) -> Any:
        if name == "sockname":
            return ("127.0.0.1", 54321)
        return default


def _make_transport() -> MiioLanTransport:
    bus = EventBus()
    tr = MiioLanTransport(bus, subscribe=False)
    tr._udp = _DummyUdp()  # type: ignore[assignment]
    return tr


def _dev_info(did: str = "1001", ip: str = "192.168.1.50", parent_did: str = "") -> DeviceInfo:
    return DeviceInfo(
        did=did,
        name=f"dev-{did}",
        model="zhimi.airpurifier.mb3",
        ip=ip,
        token="0123456789abcdef0123456789abcdef",
        parent_did=parent_did,
    )


@pytest.mark.asyncio
async def test_remove_device_clears_pushed_keys_rehome_probes_and_cancels_inflight_probe() -> None:
    tr = _make_transport()
    assert tr.add_device(_dev_info("1001", "192.168.1.50"))
    assert tr.add_subdevice(_dev_info("2001", "", parent_did="1001"))

    now = time.monotonic()
    tr._record_pushed_key("1001", 2, 1, now)
    tr._record_pushed_key("2001", 2, 1, now)
    tr._rehome_probes[("192.168.1.99", 54321)] = ("1001", 42, now + 5.0)
    tr._rehome_probes[("192.168.1.88", 54321)] = ("9999", 43, now + 5.0)

    avail_events: list[AvailEvent] = []
    tr.bus.subscribe(AVAILABILITY, avail_events.append)

    gate = asyncio.Event()

    async def _slow_probe(_dev: Any, _limit: float) -> float | None:
        await gate.wait()
        return 0.01

    tr._wait_probe_wake = _slow_probe  # type: ignore[method-assign]

    caller = asyncio.create_task(tr.probe_device_now("1001", timeout=1.0, attempts=1))
    await asyncio.sleep(0)
    assert "1001" in tr._inflight_probes
    probe_task = tr._inflight_probes["1001"]

    tr.remove_device("1001")
    await asyncio.sleep(0)

    assert "1001" not in tr._pushed_key_ts
    assert "2001" not in tr._pushed_key_ts
    assert "1001" not in tr._inflight_probes
    assert probe_task.cancelled()
    assert ("192.168.1.99", 54321) not in tr._rehome_probes
    assert ("192.168.1.88", 54321) in tr._rehome_probes

    with pytest.raises(asyncio.CancelledError):
        await caller
    assert avail_events == []


@pytest.mark.asyncio
async def test_probe_device_now_cleans_up_inflight_when_caller_cancelled() -> None:
    tr = _make_transport()
    assert tr.add_device(_dev_info("1002", "192.168.1.51"))

    gate = asyncio.Event()

    async def _slow_probe(_dev: Any, _limit: float) -> float | None:
        await gate.wait()
        return 0.01

    tr._wait_probe_wake = _slow_probe  # type: ignore[method-assign]

    caller = asyncio.create_task(tr.probe_device_now("1002", timeout=1.0, attempts=1))
    await asyncio.sleep(0)
    assert "1002" in tr._inflight_probes
    bg_task = tr._inflight_probes["1002"]

    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller

    # Background shielded probe is still running, then completes and must clean up _inflight_probes.
    assert not bg_task.done()
    gate.set()
    await bg_task
    await asyncio.sleep(0)

    assert "1002" not in tr._inflight_probes


@pytest.mark.asyncio
async def test_probe_device_now_retrieves_exception_after_caller_cancelled() -> None:
    tr = _make_transport()
    assert tr.add_device(_dev_info("1003", "192.168.1.52"))

    loop = asyncio.get_running_loop()
    unhandled: list[dict[str, Any]] = []
    prev_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, ctx: unhandled.append(ctx))
    try:
        gate = asyncio.Event()

        async def _failing_probe(_dev: Any, _limit: float) -> float | None:
            await gate.wait()
            raise RuntimeError("boom")

        tr._wait_probe_wake = _failing_probe  # type: ignore[method-assign]

        caller = asyncio.create_task(tr.probe_device_now("1003", timeout=1.0, attempts=1))
        await asyncio.sleep(0)
        bg_task = tr._inflight_probes["1003"]

        caller.cancel()
        with pytest.raises(asyncio.CancelledError):
            await caller

        gate.set()
        with pytest.raises(RuntimeError, match="boom"):
            await bg_task
        await asyncio.sleep(0)

        assert "1003" not in tr._inflight_probes
        assert unhandled == []
    finally:
        loop.set_exception_handler(prev_handler)


@pytest.mark.asyncio
async def test_adaptive_poller_unwatch_consumes_concurrent_task_exception() -> None:
    class _DummyTransport:
        kind = TransportKind.MIIO_LAN
        bus = EventBus()

        async def get_props(self, _keys: list[PropKey]) -> list[Any]:
            raise RuntimeError("unexpected poll failure")

    loop = asyncio.get_running_loop()
    unhandled: list[dict[str, Any]] = []
    prev_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, ctx: unhandled.append(ctx))
    try:
        poller = AdaptivePoller(_DummyTransport(), min_interval=0.05, max_interval=0.2)  # type: ignore[arg-type]
        poller.watch("dev-1", [PropKey("dev-1", 2, 1)])
        task = poller._tasks["dev-1"]
        # Let the task fail before unwatch pops it.
        while not task.done():
            await asyncio.sleep(0.01)
        poller.unwatch("dev-1")
        del task
        await asyncio.sleep(0)
        assert unhandled == []
    finally:
        loop.set_exception_handler(prev_handler)
