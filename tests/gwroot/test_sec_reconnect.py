"""R2 sec regression (G1): a lost broker connection is noticed and recovered."""
from __future__ import annotations

import asyncio

from unihome.core.bus import AVAILABILITY
from unihome.core.types import DeviceInfo, TransportKind
from unihome.transports.gateway_root.mqtt import AsyncMqttClient
from unihome.transports.gateway_root.mqtt_bridge import GatewayRootConfig, GatewayRootTransport

from .conftest import FakeMqttClient

GR = TransportKind.GATEWAY_ROOT


class ClosingFake(FakeMqttClient):
    def __init__(self, fail_connects: int = 0) -> None:
        super().__init__()
        self.close_cb = None
        self.connects = 0
        self.fail_connects = fail_connects

    def on_close(self, cb) -> None:
        self.close_cb = cb

    async def connect(self) -> None:
        self.connects += 1
        if self.connects > 1 and self.fail_connects > 0:
            self.fail_connects -= 1
            raise ConnectionRefusedError("down")
        await super().connect()

    def drop(self) -> None:
        self.connected = False
        self.close_cb()


def _t(bus, client, **kw):
    cfg = GatewayRootConfig(devices=[DeviceInfo(did="lumi.a", model="m", online=True)],
                            reconnect_min=0.01, reconnect_max=0.02, **kw)
    return GatewayRootTransport(bus, cfg, mqtt_client=client)


async def _until(pred, timeout=2.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while not pred():
        assert asyncio.get_running_loop().time() < deadline, "timed out"
        await asyncio.sleep(0.005)


async def test_g1_lost_connection_marks_offline_then_recovers(bus):
    client = ClosingFake(fail_connects=2)
    t = _t(bus, client)
    avail = []
    bus.subscribe(AVAILABILITY, avail.append)
    await t.start()
    assert t.health.connected and t.can_reach("lumi.a")

    client.drop()
    assert t.bridge.connected is False and t.health.connected is False
    assert not t.can_reach("lumi.a")  # router stops choosing the dead path
    assert ("lumi.a", False, GR) in avail

    await _until(lambda: t.bridge.connected)
    assert client.connects == 4  # initial + 2 failures + success
    assert t.health.connected and t.can_reach("lumi.a")
    assert avail[-1] == ("lumi.a", True, GR)
    assert client.subscribed.count("zigbee/recv") == 2  # resubscribed
    await t.stop()


async def test_g1_stop_cancels_reconnect_and_no_close_event(bus):
    client = ClosingFake(fail_connects=10**6)
    t = _t(bus, client)
    await t.start()
    client.drop()
    await asyncio.sleep(0.03)
    await t.stop()
    task = t.bridge._reconnect_task
    assert task is None
    n = client.connects
    await asyncio.sleep(0.05)
    assert client.connects == n


async def test_g1_real_client_reports_close_from_loopback_broker():
    conns = []

    async def broker(reader, writer):
        conns.append(writer)
        await reader.readexactly(1)
        n = (await reader.readexactly(1))[0]
        await reader.readexactly(n)
        writer.write(b"\x20\x02\x00\x00")  # CONNACK ok
        await writer.drain()
        await asyncio.sleep(0.05)
        writer.close()  # broker goes away

    server = await asyncio.start_server(broker, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        c = AsyncMqttClient("127.0.0.1", port, keepalive=0)
        closed = asyncio.Event()
        c.on_close(closed.set)
        await c.connect()
        await asyncio.wait_for(closed.wait(), 2)
        await c.disconnect()


async def test_g1_deliberate_disconnect_does_not_fire_on_close():
    async def broker(reader, writer):
        await reader.readexactly(1)
        n = (await reader.readexactly(1))[0]
        await reader.readexactly(n)
        writer.write(b"\x20\x02\x00\x00")
        await writer.drain()
        try:
            await reader.read()
        finally:
            writer.close()

    server = await asyncio.start_server(broker, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        c = AsyncMqttClient("127.0.0.1", port, keepalive=0)
        fired = []
        c.on_close(lambda: fired.append(1))
        await c.connect()
        await c.disconnect()
        await asyncio.sleep(0.05)
        assert fired == []
