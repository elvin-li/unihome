"""Pure non-socket unit tests for AsyncIoHub dispatch/close helpers and async_close_io_hub cancellation safety."""
from __future__ import annotations

import asyncio
import threading

import pytest

from unihome.net import io_hub as mod


class _FakeNative:
    def __init__(self, *, entered: threading.Event | None = None, release: threading.Event | None = None) -> None:
        self._entered = entered
        self._release = release
        self.shutdown_calls = 0
        self.closed_udps: list[int] = []
        self.closed_miios: list[int] = []
        self.tracked_macs_calls = 0
        self.allow_untracked_calls: list[bool] = []

    def wakeup_fd(self) -> int:
        return -1

    def shutdown(self) -> None:
        if self._entered is not None:
            self._entered.set()
        if self._release is not None:
            self._release.wait(timeout=5.0)
        self.shutdown_calls += 1

    def close_udp(self, sid: int) -> None:
        self.closed_udps.append(sid)

    def close_miio_bus(self, bid: int) -> None:
        self.closed_miios.append(bid)

    def set_tracked_macs(self, macs: set[int]) -> None:
        self.tracked_macs_calls += 1

    def set_allow_untracked(self, allow: bool) -> None:
        self.allow_untracked_calls.append(allow)


class _FakeSwitchboard:
    def __init__(self) -> None:
        self.shutdown_calls = 0

    def shutdown(self) -> None:
        self.shutdown_calls += 1


def _make_stub_hub(loop: asyncio.AbstractEventLoop, native: _FakeNative) -> mod.AsyncIoHub:
    hub = mod.AsyncIoHub.__new__(mod.AsyncIoHub)
    hub._loop = loop
    hub._switchboard = None
    hub._owned_switchboard = None
    hub._native = native
    hub._wakeup_fd = None
    hub._closed = False
    hub._next_id = 1
    hub._conns = {}
    hub._taps = {}
    hub._mqtts = {}
    hub._tcps = {}
    hub._udps = {}
    hub._wss = {}
    hub._links = {}
    hub._miios = {}
    hub._tracked_providers = {}
    hub._last_tracked_macs = None
    hub._last_allow_untracked = None
    hub._last_allow_discovery_ads = False
    return hub


@pytest.mark.asyncio
async def test_async_close_io_hub_finishes_owned_switchboard_shutdown_when_cancelled() -> None:
    entered = threading.Event()
    release = threading.Event()
    native = _FakeNative(entered=entered, release=release)
    sb = _FakeSwitchboard()
    loop = asyncio.get_running_loop()
    hub = _make_stub_hub(loop, native)
    hub._owned_switchboard = sb

    prev_singleton = mod._singleton
    mod._singleton = hub
    try:
        close_task = asyncio.create_task(mod.async_close_io_hub())
        while not entered.is_set():
            await asyncio.sleep(0.005)
        close_task.cancel()
        await asyncio.sleep(0.005)
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await close_task
    finally:
        mod._singleton = prev_singleton

    assert native.shutdown_calls == 1
    assert sb.shutdown_calls == 1
    assert hub._owned_switchboard is None


@pytest.mark.asyncio
async def test_io_hub_dispatch_connected_closed_and_passive_close() -> None:
    loop = asyncio.get_running_loop()
    native = _FakeNative()
    hub = _make_stub_hub(loop, native)

    # 1. MQTT connected + closed after connected invokes on_closed
    mqtt_closed: list[str] = []
    mqtt_fut: asyncio.Future[bytes] = loop.create_future()
    hub._mqtts[1] = mod._MqttEntry(
        conn_fut=mqtt_fut,
        on_frame=lambda *a: None,
        on_ping_rtt=None,
        on_closed=mqtt_closed.append,
    )
    hub._dispatch_event(("mqtt_connected", 1, b"DER"))
    assert mqtt_fut.result() == b"DER"
    assert hub._mqtts[1].connected is True
    hub._dispatch_event(("mqtt_closed", 1, "eof"))
    assert mqtt_closed == ["eof"]
    assert 1 not in hub._mqtts

    # 2. TCP closed before connected rejects conn_fut with ConnectionRefusedError
    tcp_closed: list[str] = []
    tcp_fut: asyncio.Future[int] = loop.create_future()
    hub._tcps[2] = mod._TcpEntry(conn_fut=tcp_fut, on_data=lambda _b: None, on_closed=tcp_closed.append)
    hub._dispatch_event(("tcp_closed", 2, "Connection refused"))
    with pytest.raises(ConnectionRefusedError):
        tcp_fut.result()
    assert tcp_closed == []

    # 3. ESPHome conn disconnected pops entry before refresh_tracked_macs and invokes on_disconnected
    esp_disc: list[str] = []
    esp_fut: asyncio.Future[int] = loop.create_future()
    hub._conns[3] = mod._ConnEntry(
        conn_fut=esp_fut,
        on_frame=lambda *a: None,
        on_ble_adv=lambda *a: None,
        on_disconnected=esp_disc.append,
    )
    hub._dispatch_event(("connected", 3))
    assert esp_fut.result() == 3
    hub._dispatch_event(("disconnected", 3, "reset"))
    assert esp_disc == ["reset"]
    assert 3 not in hub._conns

    # 4. Link connected tuple result
    link_fut: asyncio.Future[tuple[int, str, bool, bool]] = loop.create_future()
    hub._links[4] = mod._LinkEntry(
        conn_fut=link_fut,
        on_frame=lambda *a: None,
        on_ping_rtt=None,
        on_closed=lambda _r: None,
    )
    hub._dispatch_event(("link_connected", 4, "peer1", True, False))
    assert link_fut.result() == (4, "peer1", True, False)

    # 5. Passive closes for UDP & MiIO bus
    hub._udps[10] = mod._UdpEntry(on_datagram=lambda _b: None, on_closed=lambda _r: None)
    hub._miios[11] = mod._MiioBusEntry(
        on_hello=lambda *a: None,
        on_msg=lambda *a: None,
        on_raw=lambda *a: None,
        on_closed=lambda _r: None,
    )
    hub.close_udp(10)
    hub.close_miio_bus(11)
    assert 10 not in hub._udps and native.closed_udps == [10]
    assert 11 not in hub._miios and native.closed_miios == [11]
