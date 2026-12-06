"""Tests for TCP keepalive in unihome.net.mqtt and lean DID filtering/dedup in CloudMqttTransport."""
from __future__ import annotations

import asyncio
import socket

import pytest

from unihome.core import bus as topics
from unihome.core.bus import EventBus
from unihome.core.types import DeviceInfo, TransportKind
from unihome.net import mqtt as net_mqtt
from unihome.transports.cloud.mqtt_transport import (
    CloudMqttTransport,
    _is_cloud_watchable_did,
    device_topics,
)
from unihome.transports.cloud.regions import CloudEndpoints


class _DummyOAuth:
    client_id = "cid"
    endpoints = CloudEndpoints.for_region("cn").with_overrides(mqtt_tls=False)

    async def access_token(self, *, force_refresh: bool = False) -> str:
        return "tok"


class _FakeBatchClient:
    def __init__(self, *args, **kwargs) -> None:
        self.connected = True
        self.ssl = kwargs.get("ssl")
        self.added: list[tuple[str, int]] = []
        self.subscribe_many_calls: list[dict[str, int]] = []
        self.unsubscribed: list[str] = []
        self.stopped = False

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        self.stopped = True

    def add_subscription(self, topic: str, qos: int = 0) -> None:
        self.added.append((topic, qos))

    async def subscribe_many(self, subs: dict[str, int]) -> None:
        await asyncio.sleep(0)
        self.subscribe_many_calls.append(dict(subs))

    async def unsubscribe(self, topic: str) -> None:
        self.unsubscribed.append(topic)


class _FakeSimpleClient:
    """Client without add_subscription/subscribe_many, exercising fallback subscribe()."""

    def __init__(self, *args, **kwargs) -> None:
        self.connected = True
        self.ssl = kwargs.get("ssl")
        self.subscribe_calls: list[tuple[str, int]] = []
        self.stopped = False

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        self.stopped = True

    async def subscribe(self, topic: str, qos: int = 0) -> None:
        await asyncio.sleep(0)
        self.subscribe_calls.append((topic, qos))

    async def unsubscribe(self, topic: str) -> None:
        pass


@pytest.mark.parametrize(
    "did",
    [
        "1001",
        "1234567890",
        "blt.3.abc",
        "blt.4.1a2b3c4d",
        "lumi.158d0001234567",
        "ir.987654",
        "group.42",
    ],
)
def test_is_cloud_watchable_did_accepts_real_xiaomi_dids(did: str) -> None:
    assert _is_cloud_watchable_did(did) is True


@pytest.mark.parametrize(
    "did",
    [
        "",
        " ",
        "   ",
        "\t\n",
        " 1001",
        "1001 ",
        "1001 2",
        "xh_12345",
        "XH_12345",
        "gwroot:112233",
        "aqara:lumi.123",
        "esphome:living_room",
        "haier:ac_01",
        "1001/extra",
        "1001+",
        "+",
        "#",
        "#bad",
        "1001#",
        "1001##sub",
    ],
)
def test_is_cloud_watchable_did_rejects_synthetic_and_invalid_dids(did: str) -> None:
    assert _is_cloud_watchable_did(did) is False


async def test_initial_dids_and_watch_skip_synthetic_dids() -> None:
    bus = EventBus()
    t = CloudMqttTransport(
        bus,
        _DummyOAuth(),
        initial_dids=[
            "1001",
            "xh_local1",
            "gwroot:abc",
            "aqara:dev1",
            "esphome:plug1",
            "haier:ac1",
            "1001/bad",
            "1001+bad",
            "1001##bad",
            "   ",
            "blt.3.xyz",
            "1001",
        ],
        client_factory=_FakeBatchClient,
    )
    assert t._initial_dids == ("1001", "blt.3.xyz")

    await t.watch([
        "lumi.158d0001",
        "ir.55",
        "group.9",
        "xh_999",
        "gwroot:999",
        "aqara:999",
        "esphome:999",
        "haier:999",
        "bad/did",
        "bad+did",
        "bad#",
        " bad ",
        "",
    ])
    assert t.watched == frozenset({"lumi.158d0001", "ir.55", "group.9"})
    expected_topics = {
        topic
        for did in ("lumi.158d0001", "ir.55", "group.9")
        for topic in device_topics(did)
    }
    assert {topic for topic, _qos in t.client.added} == expected_topics
    assert len(t.client.subscribe_many_calls) == 1
    assert set(t.client.subscribe_many_calls[0]) == expected_topics
    await t.stop()


async def test_on_bus_devices_deduplicates_overlapping_events_batch_client() -> None:
    bus = EventBus()
    t = CloudMqttTransport(bus, _DummyOAuth(), client_factory=_FakeBatchClient)
    await t.start()
    try:
        # Fire three rapid overlapping DEVICES events before the loop runs watch() tasks.
        bus.publish(
            topics.DEVICES,
            (
                TransportKind.CLOUD_HTTP,
                [
                    DeviceInfo(did="1001", model="m"),
                    DeviceInfo(did="1002", model="m"),
                    DeviceInfo(did="xh_local", model="m"),
                    DeviceInfo(did="gwroot:gw1", model="m"),
                ],
            ),
        )
        bus.publish(
            topics.DEVICES,
            (
                TransportKind.CLOUD_HTTP,
                [
                    DeviceInfo(did="1001", model="m"),
                    DeviceInfo(did="1002", model="m"),
                    DeviceInfo(did="blt.3.abc", model="m"),
                    DeviceInfo(did="esphome:lamp", model="m"),
                ],
            ),
        )
        bus.publish(
            topics.DEVICES,
            (
                TransportKind.CLOUD_HTTP,
                [
                    DeviceInfo(did="1001", model="m"),
                    DeviceInfo(did="1002", model="m"),
                    DeviceInfo(did="blt.3.abc", model="m"),
                    DeviceInfo(did="haier:ac", model="m"),
                ],
            ),
        )

        # Pending set tracks all queued watchable DIDs; 3rd event spawned no extra task.
        assert t._pending_watch == {"1001", "1002", "blt.3.abc"}
        assert len(t._watch_tasks) == 2

        await asyncio.gather(*tuple(t._watch_tasks))

        assert t._pending_watch == set()
        assert t.watched == frozenset({"1001", "1002", "blt.3.abc"})

        all_subscribed = [
            topic for call in t.client.subscribe_many_calls for topic in call
        ]
        expected_topics = [
            topic for did in ("1001", "1002", "blt.3.abc") for topic in device_topics(did)
        ]
        assert len(all_subscribed) == len(expected_topics) == 9
        assert set(all_subscribed) == set(expected_topics)
    finally:
        await t.stop()


async def test_on_bus_devices_deduplicates_overlapping_events_subscribe_fallback() -> None:
    bus = EventBus()
    t = CloudMqttTransport(bus, _DummyOAuth(), client_factory=_FakeSimpleClient)
    await t.start()
    try:
        devs_a = [
            DeviceInfo(did="1001", model="m"),
            DeviceInfo(did="1002", model="m"),
            DeviceInfo(did="aqara:sensor1", model="m"),
        ]
        devs_b = [
            DeviceInfo(did="1001", model="m"),
            DeviceInfo(did="1002", model="m"),
            DeviceInfo(did="haier:washer", model="m"),
        ]
        bus.publish(topics.DEVICES, (TransportKind.CLOUD_HTTP, devs_a))
        bus.publish(topics.DEVICES, (TransportKind.CLOUD_HTTP, devs_b))

        assert t._pending_watch == {"1001", "1002"}
        assert len(t._watch_tasks) == 1

        await asyncio.gather(*tuple(t._watch_tasks))

        assert t._pending_watch == set()
        assert t.watched == frozenset({"1001", "1002"})
        subscribed_topics = [topic for topic, _qos in t.client.subscribe_calls]
        expected = [topic for did in ("1001", "1002") for topic in device_topics(did)]
        assert len(subscribed_topics) == 6
        assert set(subscribed_topics) == set(expected)
    finally:
        await t.stop()


async def test_stop_clears_pending_watch() -> None:
    bus = EventBus()
    t = CloudMqttTransport(bus, _DummyOAuth(), client_factory=_FakeBatchClient)
    await t.start()
    bus.publish(
        topics.DEVICES,
        (TransportKind.CLOUD_HTTP, [DeviceInfo(did="1001", model="m")]),
    )
    assert t._pending_watch == {"1001"}
    await t.stop()
    assert t._pending_watch == set()
    assert t._watch_tasks == set()


async def _connack_then_drain(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
    """Loopback broker: accept the CONNECT, then read and drop packets until the client goes."""
    try:
        await net_mqtt.read_packet(r)
        w.write(net_mqtt.packet(net_mqtt.CONNACK, b"\x00\x00"))
        await w.drain()
        while True:
            await net_mqtt.read_packet(r)
    except (asyncio.IncompleteReadError, ConnectionError):
        pass
    finally:
        w.close()


async def test_mqtt_session_open_enables_so_keepalive() -> None:
    server = await asyncio.start_server(_connack_then_drain, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    session = net_mqtt.MqttSession("ka-test", keepalive=0)
    try:
        await session.open("127.0.0.1", port)
        sock = session.writer.get_extra_info("socket")
        assert sock is not None
        assert sock.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE) != 0
        assert sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY) != 0
    finally:
        await session.close()
        server.close()
        await server.wait_closed()


async def test_cloud_mqtt_set_excluded_resilient_when_unsubscribe_fails() -> None:
    class _FailUnsubClient(_FakeBatchClient):
        async def unsubscribe(self, topic: str) -> None:
            raise ConnectionError("disconnected")

    t = CloudMqttTransport(
        EventBus(),
        _DummyOAuth(),
        initial_dids=["1001", "1002"],
        client_factory=_FailUnsubClient,
    )
    await t.start()
    try:
        assert t.watched == frozenset({"1001", "1002"})
        await t.set_excluded(["1001"])
        assert t.watched == frozenset({"1002"})
        await t.set_excluded([])
        assert t.watched == frozenset({"1001", "1002"})
    finally:
        await t.stop()


async def test_mqtt_session_open_ignores_setsockopt_oserror(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[int, int, int]] = []

    class _FlakySock:
        def setsockopt(self, level: int, optname: int, value: int) -> None:
            calls.append((level, optname, value))
            raise OSError("unsupported")

    server = await asyncio.start_server(_connack_then_drain, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    real_open = asyncio.open_connection

    async def wrapped_open(*args, **kwargs):
        r, w = await real_open(*args, **kwargs)
        orig_get_extra = w.get_extra_info

        def fake_get_extra(name: str, default=None):
            if name == "socket":
                return _FlakySock()
            return orig_get_extra(name, default)

        monkeypatch.setattr(w, "get_extra_info", fake_get_extra)
        return r, w

    monkeypatch.setattr(asyncio, "open_connection", wrapped_open)
    session = net_mqtt.MqttSession("ka-oserr", keepalive=0)
    try:
        await session.open("127.0.0.1", port)
        assert (socket.IPPROTO_TCP, socket.TCP_NODELAY, 1) in calls
        assert (socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1) in calls
    finally:
        await session.close()
        server.close()
        await server.wait_closed()
