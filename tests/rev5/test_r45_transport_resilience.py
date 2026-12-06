"""Regression tests for transport resilience, cloud fallback, MQTT safety, and LAN/hub recovery."""
from __future__ import annotations

import asyncio
import json
import logging
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT / "tests" / "ha" / "stubs"), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from tests.central.dnsbuild import FakeBrowser, profile, response, rr, name as dns_name  # noqa: E402
from tests.central.fakes import FakeHub, Pki  # noqa: E402
from tests.cloud.fakes import FAKE_CLIENT_ID, FakeBroker, FakeCloud  # noqa: E402
from tests.cloud.test_oauth_http import logged_in  # noqa: E402
from tests.miio.fake_device import FAKE_TOKEN, FakeDevice  # noqa: E402
from unihome.core import bus as topics  # noqa: E402
from unihome.core.bus import EventBus  # noqa: E402
from unihome.core.types import DeviceInfo, PropKey, PropValue, TransportKind as K  # noqa: E402
from unihome.net import mqtt as net_mqtt  # noqa: E402
from unihome.transports.base import TransportError  # noqa: E402
from unihome.transports.central_mips import CentralMipsTransport, StaticCertProvider, mdns  # noqa: E402
from unihome.transports.cloud.api import CODE_NO_RESULT, CloudApi, CloudError  # noqa: E402
from unihome.transports.cloud.http_transport import CloudHttpTransport  # noqa: E402
from unihome.transports.cloud.mqtt_transport import (  # noqa: E402
    CloudMqttTransport,
    _is_cloud_watchable_did,
    device_topics,
)
from unihome.transports.cloud.regions import (  # noqa: E402
    CloudEndpoints,
    UnknownRegion,
    smartcamera_host,
)
from unihome.transports.miio_lan.transport import MiioLanTransport  # noqa: E402


# ---------------------------------------------------------------------------
# 1. Cloud prop_get datasource=2 fallback, falsy values, cancellation, logs, regions
# ---------------------------------------------------------------------------


class _ScriptedCloudApi(CloudApi):
    style = "oauth"
    path_prop_get = "/v2/miotspec/prop/get"
    path_prop_set = "/v2/miotspec/prop/set"
    path_action = "/v2/miotspec/action"

    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def _call(self, path: str, payload: dict[str, Any]) -> Any:
        self.calls.append((path, payload))
        return await self._handler(path, payload)

    async def device_list(self) -> list[DeviceInfo]:
        return []


@pytest.mark.asyncio
async def test_cloud_prop_get_datasource2_retries_only_unresolved_non_offline_and_keeps_falsy() -> None:
    async def handle(_path: str, payload: dict[str, Any]) -> dict[str, Any]:
        ds = payload["datasource"]
        if ds == 1:
            return {
                "code": 0,
                "result": [
                    {"did": "1001", "siid": 2, "piid": 1, "code": 0, "value": 0},
                    {"did": "1001", "siid": 2, "piid": 2, "code": 0, "value": False},
                    {"did": "1001", "siid": 2, "piid": 3, "code": 0, "value": ""},
                    {"did": "1001", "siid": 2, "piid": 4, "code": -704030013},
                    # (1001, 2, 5) omitted (missing)
                    {"did": "1002", "siid": 2, "piid": 1, "code": -704042011},
                ],
            }
        assert ds == 2
        return {
            "code": 0,
            "result": [
                {"did": "1001", "siid": 2, "piid": 4, "code": 0, "value": 0},
                {"did": "1001", "siid": 2, "piid": 5, "code": 0, "value": False},
            ],
        }

    api = _ScriptedCloudApi(handle)
    keys = [
        PropKey("1001", 2, 1),
        PropKey("1001", 2, 2),
        PropKey("1001", 2, 3),
        PropKey("1001", 2, 4),
        PropKey("1001", 2, 5),
        PropKey("1002", 2, 1),
    ]
    res = await api.prop_get(keys, K.CLOUD_HTTP)
    assert [(pv.value, pv.code) for pv in res] == [
        (0, 0),
        (False, 0),
        ("", 0),
        (0, 0),
        (False, 0),
        (None, -704042011),
    ]
    assert len(api.calls) == 2
    assert api.calls[0][1]["datasource"] == 1
    assert api.calls[1][1]["datasource"] == 2
    assert api.calls[1][1]["params"] == [
        {"did": "1001", "siid": 2, "piid": 4},
        {"did": "1001", "siid": 2, "piid": 5},
    ]

    # When all keys resolve on datasource=1, datasource=2 is not invoked.
    api.calls.clear()

    async def all_ok(_path: str, payload: dict[str, Any]) -> dict[str, Any]:
        return {"code": 0, "result": [{"did": p["did"], "siid": p["siid"], "piid": p["piid"], "code": 0, "value": 0}
                                      for p in payload["params"]]}

    api._handler = all_ok
    res2 = await api.prop_get([PropKey("1001", 2, 1)], K.CLOUD_HTTP)
    assert res2[0].value == 0 and res2[0].code == 0
    assert len(api.calls) == 1


@pytest.mark.asyncio
async def test_cloud_prop_get_datasource2_error_fallback_and_cancellation() -> None:
    async def ds2_errors(_path: str, payload: dict[str, Any]) -> dict[str, Any]:
        if payload["datasource"] == 1:
            return {"code": 0, "result": [{"did": "1001", "siid": 2, "piid": 1, "code": 0, "value": ""},
                                          {"did": "1001", "siid": 2, "piid": 2, "code": -4001}]}
        raise CloudError("cache unavailable")

    api = _ScriptedCloudApi(ds2_errors)
    res = await api.prop_get([PropKey("1001", 2, 1), PropKey("1001", 2, 2)], K.CLOUD_HTTP)
    assert [(pv.value, pv.code) for pv in res] == [("", 0), (None, -4001)]

    # CancelledError inside datasource=2 or _timed is never swallowed.
    async def ds2_cancel(_path: str, payload: dict[str, Any]) -> dict[str, Any]:
        if payload["datasource"] == 1:
            return {"code": 0, "result": [{"did": "1001", "siid": 2, "piid": 1, "code": -4001}]}
        raise asyncio.CancelledError

    api_cancel = _ScriptedCloudApi(ds2_cancel)
    with pytest.raises(asyncio.CancelledError):
        await api_cancel.prop_get([PropKey("1001", 2, 1)], K.CLOUD_HTTP)

    http = CloudHttpTransport(EventBus(), api_cancel, list_on_start=False)

    async def cancel_coro() -> None:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await http._timed(cancel_coro(), "cancelled")
    assert http.health.errors == 0


@pytest.mark.asyncio
async def test_cloud_http_throttles_outage_warnings_and_resets_on_recovery(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, logger="unihome.transports.cloud.http_transport")
    mode = {"state": "fail"}

    async def handler(_path: str, _payload: dict[str, Any]) -> dict[str, Any]:
        if mode["state"] == "fail":
            raise CloudError("dns failure")
        if mode["state"] == "offline":
            return {"code": -704042011, "message": "offline"}
        return {"code": 0, "result": [{"did": "1001", "siid": 2, "piid": 1, "code": 0, "value": 0}]}

    t = CloudHttpTransport(EventBus(), _ScriptedCloudApi(handler), list_on_start=False)
    for _ in range(4):
        with pytest.raises(CloudError):
            await t.get_props([PropKey("1001", 2, 1)])

    warns = [r for r in caplog.records if r.name == "unihome.transports.cloud.http_transport" and r.levelno == logging.WARNING]
    debugs = [r for r in caplog.records if r.name == "unihome.transports.cloud.http_transport" and r.levelno == logging.DEBUG]
    assert len(warns) == 1
    assert len(debugs) == 3

    # DeviceOffline still proves cloud reachability and resets outage throttling.
    mode["state"] = "offline"
    res_off = await t.get_props([PropKey("1001", 2, 1)])
    assert res_off[0].code == -704042011
    assert t._outage_reason is None

    # A new outage logs WARNING once again.
    mode["state"] = "fail"
    for _ in range(2):
        with pytest.raises(CloudError):
            await t.get_props([PropKey("1001", 2, 1)])
    warns2 = [r for r in caplog.records if r.name == "unihome.transports.cloud.http_transport" and r.levelno == logging.WARNING]
    assert len(warns2) == 2

    # Normal response also resets outage state.
    mode["state"] = "ok"
    res_ok = await t.get_props([PropKey("1001", 2, 1)])
    assert res_ok[0].value == 0 and t._outage_reason is None


def test_smartcamera_host_regional_mappings() -> None:
    assert smartcamera_host("tw") == "sg.smartcamera.api.io.mi.com"
    assert smartcamera_host("TW") == "sg.smartcamera.api.io.mi.com"
    assert smartcamera_host("in") == "in.smartcamera.api.io.mi.com"
    assert smartcamera_host("i2") == "in.smartcamera.api.io.mi.com"
    assert smartcamera_host("cn") == "smartcamera.api.io.mi.com"
    assert smartcamera_host("sg") == "sg.smartcamera.api.io.mi.com"
    assert smartcamera_host("de") == "de.smartcamera.api.io.mi.com"
    assert smartcamera_host("us") == "us.smartcamera.api.io.mi.com"
    assert smartcamera_host("ru") == "ru.smartcamera.api.io.mi.com"
    assert CloudEndpoints.for_region("i2").smartcamera_api_base == "https://in.smartcamera.api.io.mi.com"
    with pytest.raises(UnknownRegion):
        smartcamera_host("mars")


# ---------------------------------------------------------------------------
# 2. Cloud MQTT non-terminal `#` VRF DIDs, FD cleanup, and coalesced reconnects
# ---------------------------------------------------------------------------


def test_cloud_mqtt_allows_non_terminal_hash_and_keeps_wildcard_safety() -> None:
    assert _is_cloud_watchable_did("12345#1") is True
    assert _is_cloud_watchable_did("98765#12") is True
    assert _is_cloud_watchable_did("#") is False
    assert _is_cloud_watchable_did("#1") is False
    assert _is_cloud_watchable_did("1#") is False
    assert _is_cloud_watchable_did("1##2") is False
    assert _is_cloud_watchable_did("123/4") is False
    assert _is_cloud_watchable_did("123+4") is False
    assert _is_cloud_watchable_did("123\x004") is False
    assert _is_cloud_watchable_did("xh_1") is False

    assert net_mqtt.valid_publish_topic("device/12345/state") is True
    assert net_mqtt.valid_publish_topic("device/#") is False
    assert net_mqtt.valid_publish_topic("device/+") is False
    assert net_mqtt.valid_publish_topic("device/12345#1/state") is False
    with pytest.raises(ValueError):
        net_mqtt.build_publish("a/#", b"", check_topic=True)

    topics_list = device_topics("12345#1")
    assert topics_list[0] == "device/12345#1/up/properties_changed/#"
    assert net_mqtt.topic_matches(topics_list[0], "device/12345#1/up/properties_changed/2/1") is True
    assert net_mqtt.topic_matches(topics_list[0], "device/12345#2/up/properties_changed/2/1") is False


@pytest.mark.asyncio
async def test_cloud_mqtt_receives_vrf_subdevice_hash_did_and_falsy_values() -> None:
    cloud = await FakeCloud().start()
    oauth = await logged_in(cloud)
    broker = await FakeBroker(username=FAKE_CLIENT_ID, password=cloud.access_token).start()
    bus = EventBus()
    props: list[PropValue] = []
    bus.subscribe(topics.PROP, props.append)
    ep = cloud.endpoints().with_overrides(mqtt_port=broker.port)
    tr = CloudMqttTransport(
        bus,
        oauth,
        endpoints=ep,
        initial_dids=["12345#1"],
        client_uuid="vrf_test_uuid",
        backoff_min=0.02,
        backoff_max=0.05,
    )
    try:
        await tr.start()
        await tr.client.wait_connected(2.0)
        for _ in range(50):
            if broker.clients and "device/12345#1/up/properties_changed/#" in broker.clients[0]["subs"]:
                break
            await asyncio.sleep(0.02)
        assert "12345#1" in tr.watched
        assert "device/12345#1/up/properties_changed/#" in broker.clients[0]["subs"]

        await broker.publish(
            "device/12345#1/up/properties_changed/2/1",
            json.dumps({"params": [
                {"did": "12345#1", "siid": 2, "piid": 1, "value": False},
                {"did": "12345#1", "siid": 2, "piid": 2, "value": 0},
                {"did": "12345#1", "siid": 2, "piid": 3, "value": ""},
            ]}).encode(),
        )
        for _ in range(50):
            if len(props) >= 3:
                break
            await asyncio.sleep(0.02)
        assert [(p.key, p.value) for p in props] == [
            (PropKey("12345#1", 2, 1), False),
            (PropKey("12345#1", 2, 2), 0),
            (PropKey("12345#1", 2, 3), ""),
        ]
    finally:
        await tr.stop()
        await oauth.close()
        await broker.close()
        await cloud.close()


@pytest.mark.asyncio
async def test_mqtt_fd_cleanup_guards_and_coalesced_reconnects() -> None:
    # 1. Closed loop and invalid fileno() never crash _teardown or _lost.
    class _SockBadFd:
        def fileno(self) -> int:
            raise ValueError("I/O operation on closed file")

    class _FakeLoop:
        def __init__(self, closed: bool) -> None:
            self._closed = closed
            self.removed_readers: list[int] = []
            self.removed_writers: list[int] = []

        def is_closed(self) -> bool:
            return self._closed

        def remove_reader(self, fd: int) -> None:
            if self._closed:
                raise RuntimeError("Event loop is closed")
            self.removed_readers.append(fd)

        def remove_writer(self, fd: int) -> None:
            if self._closed:
                raise RuntimeError("Event loop is closed")
            self.removed_writers.append(fd)

    class _FakeWriter:
        def __init__(self, sock: Any, loop: Any) -> None:
            self._sock = sock
            self._loop = loop
            self.closed = False

        def get_extra_info(self, name: str, default: Any = None) -> Any:
            return self._sock if name == "socket" else default

        def close(self) -> None:
            self.closed = True

        async def wait_closed(self) -> None:
            return None

    closed_loop = _FakeLoop(closed=True)
    s1 = net_mqtt.MqttSession("s1", keepalive=0)
    s1._closed = False
    w1 = _FakeWriter(_SockBadFd(), closed_loop)
    s1.writer = w1  # type: ignore[assignment]
    await s1._teardown()
    assert w1.closed is True

    open_loop = _FakeLoop(closed=False)
    s2 = net_mqtt.MqttSession("s2", keepalive=0)
    s2._closed = False
    w2 = _FakeWriter(SimpleNamespace(fileno=lambda: 42), open_loop)
    s2.writer = w2  # type: ignore[assignment]
    s2._lost(ConnectionResetError("eof"))
    assert w2.closed is True
    assert open_loop.removed_readers == [42]
    assert open_loop.removed_writers == [42]

    # 2. Concurrent _connect_once calls coalesce into a single session open.
    client = net_mqtt.MqttClient("127.0.0.1", 1883, client_id="coalesce-test")
    opens = 0
    gate = asyncio.Event()

    class _FakeSession:
        def __init__(self) -> None:
            self.connected = False

        async def open(self, *_a: Any, **_kw: Any) -> None:
            nonlocal opens
            opens += 1
            await gate.wait()
            self.connected = True

        async def close(self, **_kw: Any) -> None:
            self.connected = False

    client._new_session = lambda: _FakeSession()  # type: ignore[method-assign]
    t1 = asyncio.create_task(client._connect_once())
    t2 = asyncio.create_task(client._connect_once())
    await asyncio.sleep(0.01)
    gate.set()
    await asyncio.gather(t1, t2)
    assert opens == 1
    await client.stop()


# ---------------------------------------------------------------------------
# 3. MiioLan set_properties omitted code & dynamic IP re-homing
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_miio_set_properties_accepts_omitted_code_unless_error_present() -> None:
    fake = await FakeDevice.create(did=901001)
    mode = {"shape": "item_no_code"}

    def custom_handle(method: str, params: Any) -> dict[str, Any]:
        if method == "set_properties":
            if mode["shape"] == "item_no_code":
                return {"result": [{"did": p["did"], "siid": p["siid"], "piid": p["piid"]} for p in params]}
            if mode["shape"] == "dict_no_code":
                return {"result": {"ok": True}}
            if mode["shape"] == "dict_with_error":
                return {"result": {"error": {"code": -4004, "message": "unsupported"}}}
            if mode["shape"] == "item_with_error":
                return {"result": [{"did": p["did"], "siid": p["siid"], "piid": p["piid"], "error": {"code": -4001}}
                                   for p in params]}
        return FakeDevice.handle(fake, method, params)

    fake.handle = custom_handle  # type: ignore[method-assign]
    bus = EventBus()
    info = DeviceInfo(
        did="901001", model="fake.miot.v1", ip="127.0.0.1", token=FAKE_TOKEN,
        extra={"miio_port": fake.port},
    )
    t = MiioLanTransport(bus, [info], bind_host="127.0.0.1", timeout=0.2, retries=0)
    await t.start()
    try:
        r1 = await t.set_props([PropValue(PropKey("901001", 2, 1), 0)])
        assert r1[0].code == 0 and r1[0].value == 0

        mode["shape"] = "dict_no_code"
        r2 = await t.set_props([PropValue(PropKey("901001", 2, 1), False)])
        assert r2[0].code == 0 and r2[0].value is False

        mode["shape"] = "dict_with_error"
        r3 = await t.set_props([PropValue(PropKey("901001", 2, 1), True)])
        assert r3[0].code == -4004

        mode["shape"] = "item_with_error"
        r4 = await t.set_props([PropValue(PropKey("901001", 2, 1), True)])
        assert r4[0].code == -4001
    finally:
        await t.stop()
        fake.close()


@pytest.mark.asyncio
async def test_miio_ip_change_via_add_device_and_bus_resets_stale_handshake() -> None:
    fake = await FakeDevice.create(did=901002)
    fake.props[(2, 1)] = 0
    fake.props[(2, 2)] = False
    bus = EventBus()
    stale_info = DeviceInfo(
        did="901002", model="fake.miot.v1", ip="192.0.2.250", token=FAKE_TOKEN,
        extra={"miio_port": fake.port},
    )
    t = MiioLanTransport(bus, [stale_info], bind_host="127.0.0.1", timeout=0.2, retries=0, offline_after=1)
    await t.start()
    try:
        dev = t._devs["901002"]
        # Simulate previously seen device that went offline at old IP.
        dev.last_seen = 100.0
        dev.last_hello = 100.0
        dev.dev_stamp = 999999
        dev.subscribed = True
        dev.fails = 1
        dev.online = False

        # Bus DEVICES update with new IP re-homes and resets stale handshake/push state.
        bus.publish(
            topics.DEVICES,
            (K.CLOUD_HTTP, [DeviceInfo(did="901002", model="fake.miot.v1", ip="127.0.0.1", token=FAKE_TOKEN)]),
        )
        assert dev.addr == ("127.0.0.1", fake.port)
        assert dev.last_hello is None
        assert dev.dev_stamp == 0
        assert dev.subscribed is False
        assert dev.fails == 0

        vals = await t.get_props([PropKey("901002", 2, 1), PropKey("901002", 2, 2)])
        assert [(v.value, v.code) for v in vals] == [(0, 0), (False, 0)]

        # Once healthy, stale cloud IP must NOT overwrite live addr.
        t.add_device(DeviceInfo(
            did="901002", model="fake.miot.v1", ip="192.0.2.251", token=FAKE_TOKEN,
            extra={"miio_port": fake.port},
        ))
        assert dev.addr == ("127.0.0.1", fake.port)
    finally:
        await t.stop()
        fake.close()


# ---------------------------------------------------------------------------
# 4. CentralMips batch future drain, getDevList timeouts, mDNS REMOVED bursts
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_central_mips_batch_timeout_drains_pending_futures_and_survives_mdns_removed() -> None:
    pki = Pki()
    hub = FakeHub(pki.server_context())
    await hub.start()
    browser = FakeBrowser([response("hub", "xq.local", "127.0.0.1", hub.port, {"profile": profile(0x14, 777)})])
    t = CentralMipsTransport(
        EventBus(),
        {"request_timeout": 0.12, "connect_timeout": 2.0, "reconnect_min": 0.05,
         "reconnect_max": 0.1, "keepalive": 0, "rediscover_interval": 0.05},
        cert_provider=StaticCertProvider(pki.client_bundle()),
        browser=browser,
    )
    await t.start()
    try:
        assert t.connected
        # 1. Batch read timeout drains all stale pending futures cleanly.
        hub.mute.add("proxy/get")
        with pytest.raises(TransportError):
            await t.get_props([PropKey("1001", 2, 1), PropKey("1001", 2, 2)])
        assert t._pending == {}
        hub.mute.clear()

        # 2. Transient mDNS REMOVED / empty browse does not tear down healthy active connection.
        goodbye_pkt = struct_goodbye_packet("hub", "xq.local", "127.0.0.1", hub.port)
        live_pkt = response("hub", "xq.local", "127.0.0.1", hub.port, {"profile": profile(0x14, 777)})
        svcs = mdns.merge_packets([live_pkt, goodbye_pkt])
        assert len(svcs) == 1 and svcs[0].ttl > 0
        picked = mdns.pick_hub(svcs)
        assert picked is not None and picked.address == "127.0.0.1"

        browser.packets = []
        await asyncio.sleep(0.05)
        assert t.connected is True

        # 3. Even if link drops while mDNS transiently returns empty, reconnect falls back to last_good_endpoint.
        before_connects = hub.connects
        await hub.kick()
        for _ in range(80):
            if t.connected and hub.connects > before_connects:
                break
            await asyncio.sleep(0.03)
        assert t.connected is True and hub.connects > before_connects

        # 4. getDevList timeout during devListChange refresh keeps cached devices without crashing loop.
        cached_before = dict(t._devices)
        hub.mute.add("proxy/getDevList")
        t._schedule_refresh(["1001"])
        await asyncio.sleep(0.35)
        assert t._devices == cached_before
        assert t.connected is True
        hub.mute.clear()

        # 5. Reconnect with getDevList timeout keeps cached devices and connection up.
        before2 = hub.connects
        hub.mute.add("proxy/getDevList")
        await hub.kick()
        for _ in range(80):
            if t.connected and hub.connects > before2:
                break
            await asyncio.sleep(0.03)
        assert t.connected is True and set(t._devices) == set(cached_before)
    finally:
        await t.stop()
        await hub.stop()


def struct_goodbye_packet(instance: str, host: str, ip: str, port: int) -> bytes:
    """Build an mDNS goodbye/REMOVED packet (TTL=0) for testing."""
    import ipaddress
    import struct

    svc = "_miot-central._tcp.local"
    inst = f"{instance}.{svc}"
    recs = [
        rr(dns_name(svc), 12, dns_name(inst), ttl=0),
        rr(dns_name(inst), 33, struct.pack(">HHH", 0, 0, port) + dns_name(host), ttl=0),
        rr(dns_name(host), 1, ipaddress.IPv4Address(ip).packed, ttl=0),
    ]
    return struct.pack(">6H", 0, 0x8400, 0, len(recs), 0, 0) + b"".join(recs)


@pytest.mark.asyncio
async def test_getdevlist_timeout_constant_present() -> None:
    assert CODE_NO_RESULT == -1
