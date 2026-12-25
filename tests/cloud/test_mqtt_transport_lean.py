"""Tests for TCP keepalive in unihome.net.mqtt and lean DID filtering/dedup in CloudMqttTransport."""
from __future__ import annotations

import asyncio
import socket
from typing import Any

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
        assert len(all_subscribed) == len(expected_topics) == 8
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


async def test_mqtt_session_open_enables_so_keepalive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UNIHOME_DISABLE_IO_HUB", "1")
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


def test_device_topics_skips_state_for_proxy_and_blt_only() -> None:
    assert device_topics("proxy.900000000.00005") == [
        "device/proxy.900000000.00005/up/properties_changed/#",
        "device/proxy.900000000.00005/up/event_occured/#",
    ]
    assert device_topics("blt.3.abc") == [
        "device/blt.3.abc/up/properties_changed/#",
        "device/blt.3.abc/up/event_occured/#",
    ]
    assert device_topics("1001") == [
        "device/1001/up/properties_changed/#",
        "device/1001/up/event_occured/#",
        "device/1001/state/#",
    ]


async def test_proxy_watch_reconnect_unwatch_and_core_topic_refusal_diagnostics() -> None:
    bus = EventBus()
    proxy_did = "proxy.900000000.00005"
    bad_did = "1001"
    single_did = "1002"

    class _RefusingBatchClient(_FakeBatchClient):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self._subs: dict[str, int] = {}
            self.unsub_calls: list[str] = []

        def add_subscription(self, topic: str, qos: int = 0) -> None:
            super().add_subscription(topic, qos=qos)
            self._subs[topic] = qos

        async def subscribe_many(self, topics_map: dict[str, int]) -> list[int]:
            await super().subscribe_many(topics_map)
            out: list[int] = []
            for topic in topics_map:
                if topic.endswith("/state/#"):
                    out.append(0x80)
                elif topic.startswith(f"device/{bad_did}/up/properties_changed"):
                    out.append(0x87)
                else:
                    out.append(1)
            return out

        async def unsubscribe(self, topic: str) -> None:
            self.unsub_calls.append(topic)
            self._subs.pop(topic, None)

    t = CloudMqttTransport(bus, _DummyOAuth(), client_factory=_RefusingBatchClient)
    await t.start()
    try:
        # 1. Proxy device skips state/# so watch() twice only subscribes once and marks watched.
        await t.watch([proxy_did, bad_did])
        await t.watch([proxy_did])
        assert len(t.client.subscribe_many_calls) == 1
        assert proxy_did in t.watched
        assert bad_did not in t.watched

        stats = t.diagnostic_stats()
        assert bad_did in stats["refused_core_dids"]
        assert stats["refused_by_topic"].get("properties_changed", 0) >= 1
        assert stats["refused_dids"] >= 1

        # 2. Reconnect restores proxy_did with 2-topic device_topics and clears session refusals.
        t._watched.clear()
        t._on_connect()
        assert proxy_did in t.watched
        assert t.diagnostic_stats()["refused_dids"] == 0

        # 3. Unwatch removes proxy_did and clears state cleanly.
        await t.unwatch(proxy_did)
        assert proxy_did not in t.watched
        assert t.client.unsub_calls == device_topics(proxy_did)
    finally:
        await t.stop()

    # 4. Non-batch subscribe() fallback returning >= 0x80 keeps device out of watched & records refusal.
    class _RefusingSingleClient(_FakeSimpleClient):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self._subs: dict[str, int] = {}

        async def subscribe(self, topic: str, qos: int = 0) -> int:
            await asyncio.sleep(0)
            self.subscribe_calls.append((topic, qos))
            self._subs[topic] = qos
            return 0x80 if topic.endswith("/up/properties_changed/#") else 1

    t2 = CloudMqttTransport(bus, _DummyOAuth(), client_factory=_RefusingSingleClient)
    await t2.start()
    try:
        await t2.watch([single_did])
        assert single_did not in t2.watched
        stats2 = t2.diagnostic_stats()
        assert single_did in stats2["refused_core_dids"]
        assert stats2["refused_by_topic"].get("properties_changed", 0) == 1
    finally:
        await t2.stop()


async def test_short_suback_and_unwatch_message_filtering() -> None:
    """Short SUBACK lists mark omitted topics refused; unwatch blocks late DID messages without breaking parent->child."""
    import json

    class _ShortSubackBatchClient(_FakeBatchClient):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self._subs: dict[str, int] = {}

        def add_subscription(self, topic: str, qos: int = 0) -> None:
            super().add_subscription(topic, qos=qos)
            self._subs[topic] = qos

        async def subscribe_many(self, subs: dict[str, int]) -> list[int]:
            self.subscribe_many_calls.append(dict(subs))
            # Return fewer codes than requested topics so trailing topic is treated as refused.
            return [1]

        async def unsubscribe_many(self, topics: list[str]) -> None:
            self.unsubscribed.extend(topics)
            for topic in topics:
                self._subs.pop(topic, None)

    bus = EventBus()
    props: list[Any] = []
    bus.subscribe(topics.PROP, props.append)
    t = CloudMqttTransport(bus, _DummyOAuth(), client_factory=_ShortSubackBatchClient)
    await t.start()
    try:
        did = "1012345"
        await t.watch([did])
        assert did not in t.watched
        assert t.diagnostic_stats()["refused_dids"] == 1

        # Unwatched device ignores late in-flight properties_changed frames,
        # while a child DID carried via a parent topic still forwards.
        parent = "900001"
        child = "proxy.900001.00002"
        await t.unwatch(did)
        t._on_message(
            f"device/{did}/up/properties_changed/2/1",
            json.dumps({"params": {"did": did, "siid": 2, "piid": 1, "value": True}}).encode(),
            1,
            False,
        )
        assert props == []
        t._on_message(
            f"device/{parent}/up/properties_changed/2/1",
            json.dumps({"params": {"did": child, "siid": 2, "piid": 1, "value": True}}).encode(),
            1,
            False,
        )
        assert len(props) == 1 and props[0].key.did == child
    finally:
        await t.stop()


def test_issue139_on_bus_devices_ignores_local_only_central_mips_dids() -> None:
    """Issue #139: central_mips-only DIDs must not enter _known_dids or schedule cloud MQTT watches."""
    from types import SimpleNamespace

    bus = EventBus()
    t = CloudMqttTransport(bus, _DummyOAuth(), initial_dids=["1234"], client_factory=_FakeBatchClient)
    t._stopped = False
    scheduled: list[list[str]] = []
    t._schedule_watch = lambda dids, **kw: scheduled.append(list(dids))  # type: ignore[method-assign]

    # 1) central_mips-only DID '7777' is ignored completely.
    t._on_bus_devices(topics.DevicesEvent(TransportKind.CENTRAL_MIPS, [SimpleNamespace(did="7777", model="test.unit")]))
    assert "7777" not in t._known_dids
    assert scheduled == []

    # Even when _known_dids starts empty, local hub discovery never seeds cloud MQTT subscriptions.
    t_empty = CloudMqttTransport(bus, _DummyOAuth(), client_factory=_FakeBatchClient)
    t_empty._stopped = False
    empty_sched: list[list[str]] = []
    t_empty._schedule_watch = lambda dids, **kw: empty_sched.append(list(dids))  # type: ignore[method-assign]
    t_empty._on_bus_devices(
        topics.DevicesEvent(TransportKind.CENTRAL_MIPS, [SimpleNamespace(did="7777", model="test.unit")])
    )
    assert t_empty._known_dids == set()
    assert empty_sched == []

    # 2) Local hub discovers '8888' first, then CLOUD_HTTP confirms '8888': watch schedules once.
    t._on_bus_devices(topics.DevicesEvent(TransportKind.CENTRAL_MIPS, [SimpleNamespace(did="8888", model="test.unit")]))
    assert "8888" not in t._known_dids
    assert scheduled == []
    t._on_bus_devices(topics.DevicesEvent(TransportKind.CLOUD_HTTP, [SimpleNamespace(did="8888", model="test.unit")]))
    assert "8888" in t._known_dids
    assert scheduled == [["8888"]]

    # 3) Known cloud DID '1234' reported by CENTRAL_MIPS still schedules watch once, honoring _excluded & dedup.
    t._excluded = {"9999"}
    t._known_dids.add("9999")
    t._on_bus_devices(
        topics.DevicesEvent(
            TransportKind.CENTRAL_MIPS,
            [
                SimpleNamespace(did="1234", model="shared.unit"),
                SimpleNamespace(did="1234", model="shared.unit"),
                SimpleNamespace(did="9999", model="excl.unit"),
                SimpleNamespace(did="7777", model="local.only"),
            ],
        )
    )
    assert scheduled == [["8888"], ["1234"]]
    assert t._device_models.get("1234") == "shared.unit"
    assert "7777" not in t._device_models


async def test_issue139_sync_cloud_devices_and_stack_apply_account_lifecycle() -> None:
    """Issue #139: sync_cloud_devices & Stack.apply_account add newly bound cloud DIDs and unwatch unbound ones."""
    from types import SimpleNamespace

    from unihome.core.types import DeviceInfo
    from unihome.stack import Providers, Stack, StackParts, normalize_options
    from unihome.transports.cloud.http_transport import CloudHttpTransport

    class _FakeApi:
        max_batch = 50

        def __init__(self) -> None:
            self.models: list[str] = []

        async def open(self) -> None:
            return None

        async def close(self) -> None:
            return None

        def register_device_models(self, devs: Any) -> None:
            self.models = [d.model for d in devs]

    class _FakeTokens:
        def __init__(self, devs: list[DeviceInfo], oauth: Any) -> None:
            self._devs = list(devs)
            self._oauth = oauth

        def update(self, snapshot: Any, session: Any = None) -> None:
            if isinstance(snapshot, list):
                self._devs = list(snapshot)

        def cloud(self) -> dict[str, Any]:
            return {"oauth": self._oauth}

        def devices(self) -> list[DeviceInfo]:
            return list(self._devs)

    bus = EventBus()
    oauth = _DummyOAuth()
    d_shared = DeviceInfo(did="1234", model="lumi.light.shared", name="Shared")
    d_unbound = DeviceInfo(did="5555", model="lumi.plug.old", name="OldCloud")
    d_new = DeviceInfo(did="8888", model="lumi.switch.new", name="LaterBound")

    tokens = _FakeTokens([d_shared, d_unbound], oauth)
    opts, _ = normalize_options({})
    stack = Stack(options=opts, bus=bus, providers=Providers(tokens=tokens), parts=StackParts())
    http_t = CloudHttpTransport(bus, _FakeApi(), list_on_start=False, initial_devices=[d_shared, d_unbound])  # type: ignore[arg-type]
    mqtt_t = CloudMqttTransport(bus, oauth, initial_dids=["1234", "5555"], client_factory=_FakeBatchClient)
    stack.transports = [http_t, mqtt_t]
    stack.started = True
    await mqtt_t.start()
    try:
        assert mqtt_t.watched == frozenset({"1234", "5555"})
        assert http_t.can_reach("5555")

        # Cloud account refreshes: '5555' was unbound from cloud (though still on central_mips),
        # while '8888' (previously local-only) was newly bound to Xiaomi Cloud.
        await stack.apply_account([d_shared, d_new], {"oauth": oauth})

        assert mqtt_t.watched == frozenset({"1234", "8888"})
        assert "5555" not in mqtt_t._known_dids
        assert "5555" in mqtt_t._unwatched_dids
        assert not http_t.can_reach("5555")
        assert http_t.can_reach("8888")

        # Subsequent CENTRAL_MIPS advertisements for unbound '5555' must not re-subscribe it on cloud_mqtt.
        mqtt_t._on_bus_devices(
            topics.DevicesEvent(TransportKind.CENTRAL_MIPS, [SimpleNamespace(did="5555", model="lumi.plug.old")])
        )
        assert "5555" not in mqtt_t._known_dids
        assert "5555" not in mqtt_t.watched
    finally:
        await mqtt_t.stop()

