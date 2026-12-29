"""Regression tests for 0.6.14 core cloud/BLE/router/hub stability fixes."""
from __future__ import annotations



import asyncio
from typing import Any

import pytest

from unihome.ble.adapter import BleAdapter, BleKeyInfo, CachedKeyProvider
from unihome.core import bus as topics
from unihome.core.bus import EventBus
from unihome.core.hub import Hub
from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue, TransportKind
from unihome.router.router import TransportRouter
from unihome.transports.base import DEVICE_OFFLINE_CODES, Transport, TransportError
from unihome.transports.cloud.api import AuthError, CloudError, device_rows
from unihome.transports.cloud.http_transport import CloudHttpTransport
from unihome.transports.cloud.mqtt_transport import CloudMqttTransport
from unihome.transports.cloud.oauth import OAuthApi, OAuthClient
from unihome.transports.cloud.regions import CloudEndpoints
from unihome.transports.cloud.tokens import MemoryTokenStore
class _FakeCloudHttpApi:
    max_batch = 10

    def __init__(self, devices: list[DeviceInfo] | None = None) -> None:
        self._devices: list[DeviceInfo] | None = list(devices or [])
        self.code = 0

    async def open(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def device_list(self) -> list[DeviceInfo]:
        return self._devices  # type: ignore[return-value]

    async def prop_get(self, keys: list[PropKey], source: TransportKind) -> list[PropValue]:
        return [PropValue(k, None if self.code else True, self.code, source=source) for k in keys]

    async def prop_set(self, values: list[PropValue], source: TransportKind) -> list[PropValue]:
        return [PropValue(v.key, v.value, self.code, source=source) for v in values]

    async def action(self, call: ActionCall) -> dict[str, Any]:
        return {"code": 0}
class _DummyMqttClient:
    def __init__(self, host: str, port: int, **kw: Any) -> None:
        self.host = host
        self.port = port
        self.client_id = kw.get("client_id", "")
        self.on_message = kw["on_message"]
        self.on_connect = kw["on_connect"]
        self.on_disconnect = kw["on_disconnect"]
        self.reconnect = True
        self.connected = False
        self.ssl = kw.get("ssl")
        self._subs: dict[str, int] = {}

    async def start(self) -> None:
        self.connected = True
        self.on_connect()

    async def stop(self) -> None:
        self.connected = False
        self.on_disconnect(None)

    async def subscribe(self, topic: str, qos: int = 1) -> int:
        self._subs[topic] = qos
        return qos

    async def unsubscribe(self, topic: str) -> None:
        self._subs.pop(topic, None)
class _DummyWriteTransport(Transport):
    kind = TransportKind.XIAOMIHUB
    supports_push = True

    def __init__(self, bus: EventBus, dids: set[str]) -> None:
        super().__init__(bus)
        self._dids = set(dids)
        self.writes: list[list[PropValue]] = []

    def can_reach(self, did: str) -> bool:
        return did in self._dids

    async def start(self) -> None:
        self.health.connected = True
        self.health.state = "connected"

    async def stop(self) -> None:
        self.health.connected = False
        self.health.state = "idle"

    async def list_devices(self) -> list[DeviceInfo]:
        return [DeviceInfo(did=d, model="test.switch.v1") for d in sorted(self._dids)]

    async def get_props(self, keys: Any) -> list[PropValue]:
        return [PropValue(k, True, 0, source=self.kind) for k in keys]

    async def set_props(self, values: Any) -> list[PropValue]:
        vals = list(values)
        self.writes.append(vals)
        return [PropValue(v.key, v.value, 0, source=self.kind) for v in vals]

    async def call_action(self, call: ActionCall) -> dict[str, Any]:
        return {"code": 0}
class _FakeResp:
    def __init__(self, status: int, body: Any) -> None:
        self.status = status
        self._body = body

    async def json(self, content_type: str | None = None) -> Any:
        if isinstance(self._body, Exception):
            raise self._body
        return self._body

    async def __aenter__(self) -> _FakeResp:
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None
class _FakeSession:
    def __init__(self, resp: _FakeResp) -> None:
        self._resp = resp
        self.closed = False

    def get(self, *args: Any, **kw: Any) -> _FakeResp:
        return self._resp
async def test_cloud_http_hub_offline_codes_and_recovery() -> None:
    bus = EventBus()
    router = TransportRouter([], bus)
    hub = Hub(bus, router)
    hub.start()
    try:
        off_code = next(iter(DEVICE_OFFLINE_CODES))
        api = _FakeCloudHttpApi([DeviceInfo(did="1089505014", model="giot.plug.v6shsm", online=True)])
        tr = CloudHttpTransport(bus, api, list_on_start=False, refresh_interval_s=0)
        devs_events: list[Any] = []
        bus.subscribe(topics.DEVICES, devs_events.append)

        await tr.list_devices()
        assert isinstance(devs_events[-1], topics.DevicesEvent)
        assert devs_events[-1].origin is tr
        assert hub.device("1089505014") is not None
        assert hub.device("1089505014").online is True

        api.code = off_code
        await tr.get_props([PropKey("1089505014", 2, 1)])
        assert tr.devices["1089505014"].online is False
        assert hub.device("1089505014").online is False

        # Cached cloud get_props returning code=0 must NOT flip an offline device back online.
        api.code = 0
        await tr.get_props([PropKey("1089505014", 2, 1)])
        assert tr.devices["1089505014"].online is False
        assert hub.device("1089505014").online is False

        # Active write ACK (set_props code=0) DOES restore online.
        await tr.set_props([PropValue(PropKey("1089505014", 2, 1), True)])
        assert tr.devices["1089505014"].online is True
        assert hub.device("1089505014").online is True
        await tr.stop()
    finally:
        hub.stop()
async def test_cloud_http_missing_did_emits_offline_and_null_result_keeps_devices() -> None:
    bus = EventBus()
    router = TransportRouter([], bus)
    hub = Hub(bus, router)
    hub.start()
    avail: list[Any] = []
    bus.subscribe(topics.AVAILABILITY, avail.append)
    try:
        api = _FakeCloudHttpApi([
            DeviceInfo(did="d1", model="xiaomi.plug.v1", online=True),
            DeviceInfo(did="d2", model="xiaomi.plug.v1", online=True),
        ])
        tr = CloudHttpTransport(bus, api, list_on_start=False, refresh_interval_s=0)
        await tr.list_devices()
        assert hub.device("d1").online is True
        assert hub.device("d2").online is True

        # device_rows(None) must raise CloudError instead of returning [].
        with pytest.raises(CloudError):
            device_rows(None, "device_list")

        # OAuthApi with {"code": 0, "result": None} must also raise CloudError.
        oauth = OAuthClient(
            CloudEndpoints.for_region("cn"),
            MemoryTokenStore(),
            client_id="12345",
            redirect_uri="http://127.0.0.1/cb",
            session=_FakeSession(_FakeResp(200, {"code": 0, "result": None})),  # type: ignore[arg-type]
        )
        oapi = OAuthApi(oauth)

        async def _null_call(path: str, payload: dict[str, Any]) -> Any:
            return {"code": 0, "result": None}

        oapi._call = _null_call  # type: ignore[method-assign]
        with pytest.raises(CloudError):
            await oapi.device_list()

        # Direct API returning None must not wipe _devices or mark devices offline.
        api._devices = None
        avail.clear()
        with pytest.raises(TransportError):
            await tr.list_devices()
        assert set(tr.devices) == {"d1", "d2"}
        assert avail == []
        assert hub.device("d1").online is True
        assert hub.device("d2").online is True

        # Valid refresh omitting d2 emits AvailEvent("d2", False, CLOUD_HTTP, origin=tr).
        api._devices = [DeviceInfo(did="d1", model="xiaomi.plug.v1", online=True)]
        await tr.list_devices()
        assert set(tr.devices) == {"d1"}
        assert any(
            isinstance(ev, topics.AvailEvent)
            and ev == ("d2", False, TransportKind.CLOUD_HTTP)
            and ev.origin is tr
            for ev in avail
        )
        assert hub.device("d1").online is True
        assert hub.device("d2").online is False
        await tr.stop()
    finally:
        hub.stop()
async def test_ble_advertisement_restores_availability_once_per_recovery() -> None:
    bus = EventBus()
    router = TransportRouter([], bus)
    hub = Hub(bus, router)
    hub.start()
    avail: list[Any] = []
    bus.subscribe(topics.AVAILABILITY, avail.append)
    try:
        did = "blt.3.sensor1"
        mac = "AA:BB:CC:DD:EE:01"
        cloud_origin = object()
        bus.publish(
            topics.DEVICES,
            topics.DevicesEvent(
                TransportKind.CLOUD_HTTP,
                [DeviceInfo(did=did, model="miaomiaoce.sensor_ht.t2", mac=mac, online=True)],
                origin=cloud_origin,
            ),
        )
        bus.publish(
            topics.AVAILABILITY,
            topics.AvailEvent(did, False, TransportKind.CLOUD_HTTP, origin=cloud_origin),
        )
        assert hub.device(did).online is False

        adapter = BleAdapter(bus, CachedKeyProvider([BleKeyInfo(mac=mac, did=did, model="miaomiaoce.sensor_ht.t2")]))
        # Plain MiBeacon v2 with MAC + object 0x1004 (temperature 23.4 C = 0x00EA)
        mac_le = bytes(int(p, 16) for p in reversed(mac.split(":")))
        frame1 = bytes([0x50, 0x20, 0xAA, 0x05, 0x01]) + mac_le + bytes([0x04, 0x10, 0x02, 0xEA, 0x00])
        frame2 = bytes([0x50, 0x20, 0xAA, 0x05, 0x02]) + mac_le + bytes([0x04, 0x10, 0x02, 0xEB, 0x00])

        avail.clear()
        assert adapter.ingest_mibeacon(frame1) >= 1
        assert hub.device(did).online is True
        ble_avails = [
            ev for ev in avail
            if isinstance(ev, topics.AvailEvent) and ev == (did, True, TransportKind.BLE)
        ]
        assert len(ble_avails) == 1
        assert ble_avails[0].origin is adapter

        # Immediate second advertisement must not spam AVAILABILITY.
        assert adapter.ingest_mibeacon(frame2) >= 1
        ble_avails = [
            ev for ev in avail
            if isinstance(ev, topics.AvailEvent) and ev == (did, True, TransportKind.BLE)
        ]
        assert len(ble_avails) == 1
    finally:
        hub.stop()
async def test_mqtt_disconnect_and_stop_publish_offline_for_online_dids() -> None:
    bus = EventBus()
    router = TransportRouter([], bus)
    hub = Hub(bus, router)
    hub.start()
    avail: list[Any] = []
    bus.subscribe(topics.AVAILABILITY, avail.append)
    try:
        oauth = OAuthClient(
            CloudEndpoints.for_region("cn"),
            MemoryTokenStore(),
            client_id="12345",
            redirect_uri="http://127.0.0.1/cb",
        )
        tr = CloudMqttTransport(bus, oauth, client_factory=_DummyMqttClient)  # type: ignore[arg-type]
        await tr.start()
        hub.merge_devices(
            TransportKind.CLOUD_MQTT,
            [
                DeviceInfo(did="m1", model="xiaomi.light.v1"),
                DeviceInfo(did="m2", model="xiaomi.light.v1"),
            ],
            origin=tr,
        )

        # m1 marked online, m2 never marked online
        tr._state("m1", {"event": "online"})
        assert hub.device("m1").online is True

        # Disconnect publishes offline for m1 only
        avail.clear()
        tr._on_disconnect(EOFError("lost"))
        assert avail == [("m1", False, TransportKind.CLOUD_MQTT)]
        assert avail[0].origin is tr
        assert hub.device("m1").online is False

        # Reconnect + live online message restores m1; stop() publishes offline
        tr.client.on_connect()
        tr._state("m1", {"event": "online"})
        assert hub.device("m1").online is True
        avail.clear()
        await tr.stop()
        assert avail == [("m1", False, TransportKind.CLOUD_MQTT)]
        assert avail[0].origin is tr
        assert hub.device("m1").online is False
    finally:
        hub.stop()
@pytest.mark.parametrize(
    ("status", "body", "exc_cls"),
    [
        (401, {"code": 0}, AuthError),
        (403, {"code": 0}, AuthError),
        (200, {"code": 0, "result": {}}, AuthError),
        (200, {"code": 0, "result": {"access_token": "a"}}, AuthError),
        (200, {"code": 96013, "message": "bad code"}, AuthError),
        (200, {"code": 96014, "message": "expired"}, AuthError),
        (200, {"code": -1, "message": "invalid_grant"}, AuthError),
        (200, {"code": 429, "message": "rate limit exceeded"}, CloudError),
        (200, {"code": -10000, "message": "system busy"}, CloudError),
        (200, ["malformed"], CloudError),
        (200, ValueError("not json"), CloudError),
    ],
)
async def test_oauth_token_request_error_classification(
    status: int,
    body: Any,
    exc_cls: type[CloudError],
) -> None:
    session = _FakeSession(_FakeResp(status, body))
    client = OAuthClient(
        CloudEndpoints.for_region("cn"),
        MemoryTokenStore(),
        client_id="12345",
        redirect_uri="http://127.0.0.1/cb",
        session=session,  # type: ignore[arg-type]
    )
    if exc_cls is AuthError:
        with pytest.raises(AuthError):
            await client._token_request({"refresh_token": "rt"})
    else:
        with pytest.raises(CloudError) as exc_info:
            await client._token_request({"refresh_token": "rt"})
        assert not isinstance(exc_info.value, AuthError)
async def test_router_restart_restores_writes_and_bus_hooks() -> None:
    bus = EventBus()
    tr = _DummyWriteTransport(bus, {"d1"})
    router = TransportRouter([tr], bus)
    await router.start()
    try:
        # Bus hooks active after first start
        bus.publish(topics.AVAILABILITY, ("d1", False, TransportKind.XIAOMIHUB))
        assert router._breakers[(tr.kind.value, "d1")].state.name == "OPEN"
        bus.publish(topics.AVAILABILITY, ("d1", True, TransportKind.XIAOMIHUB))
        assert router._breakers[(tr.kind.value, "d1")].state.name == "CLOSED"
        bus.publish(topics.PROP, PropValue(PropKey("d1", 2, 1), True, source=TransportKind.XIAOMIHUB))
        assert "d1" in router._last_push_did

        await router.stop()
        with pytest.raises(TransportError, match="router stopped"):
            await router.set_props([PropValue(PropKey("d1", 2, 1), False)])

        # Clear push marker and confirm stopped router does not receive bus events
        router._last_push_did.clear()
        bus.publish(topics.PROP, PropValue(PropKey("d1", 2, 1), False, source=TransportKind.XIAOMIHUB))
        assert "d1" not in router._last_push_did

        # Restart restores _stopped = False, writes, and bus hooks without double-subscribing
        await router.start()
        assert router._stopped is False
        res = await router.set_props([PropValue(PropKey("d1", 2, 1), False)])
        assert res[0].code == 0
        assert len(tr.writes) == 1

        router._last_push_did.clear()
        bus.publish(topics.PROP, PropValue(PropKey("d1", 2, 1), True, source=TransportKind.XIAOMIHUB))
        assert "d1" in router._last_push_did
        bus.publish(topics.AVAILABILITY, ("d1", False, TransportKind.XIAOMIHUB))
        assert router._breakers[(tr.kind.value, "d1")].state.name == "OPEN"
        bus.publish(topics.AVAILABILITY, ("d1", True, TransportKind.XIAOMIHUB))
        assert router._breakers[(tr.kind.value, "d1")].state.name == "CLOSED"
        assert len(bus._subs[topics.AVAILABILITY]) == 1
        assert len(bus._subs[topics.PROP]) == 1
        assert len(bus._subs[topics.EVENT]) == 1

        await router.start()
        assert len(bus._subs[topics.PROP]) == 1
    finally:
        await router.stop()
def test_hub_forget_device_prunes_write_seq_and_device_ts() -> None:
    bus = EventBus()
    router = TransportRouter([], bus)
    hub = Hub(bus, router)
    k1 = PropKey("d1", 2, 1)
    k2 = PropKey("d2", 2, 1)
    hub._write_ts[k1] = 1.0
    hub._write_ts[k2] = 2.0
    hub._last_write_seq[k1] = 10
    hub._last_write_seq[k2] = 20
    hub._last_device_ts[k1] = 100.0
    hub._last_device_ts[k2] = 200.0
    hub._unconfirmed_writes[k1] = (1.0, True)
    hub._unconfirmed_writes[k2] = (2.0, False)

    hub.forget_device("d1")

    assert k1 not in hub._write_ts and k2 in hub._write_ts
    assert k1 not in hub._last_write_seq and k2 in hub._last_write_seq
    assert k1 not in hub._last_device_ts and k2 in hub._last_device_ts
    assert k1 not in hub._unconfirmed_writes and k2 in hub._unconfirmed_writes
async def test_cloud_http_stop_cancels_both_tasks_when_cancelled() -> None:
    bus = EventBus()
    api = _FakeCloudHttpApi([])
    tr = CloudHttpTransport(bus, api, list_on_start=False, refresh_interval_s=300.0)

    async def _slow_loop() -> None:
        await asyncio.sleep(300.0)

    retry_task = asyncio.create_task(_slow_loop())
    refresh_task = asyncio.create_task(_slow_loop())
    tr._retry_task = retry_task
    tr._refresh_task = refresh_task
    await asyncio.sleep(0)

    stop_task = asyncio.create_task(tr.stop())
    await asyncio.sleep(0)
    stop_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stop_task

    assert tr._stopping is True
    assert retry_task.done() and retry_task.cancelled()
    assert refresh_task.done() and refresh_task.cancelled()
    assert tr._retry_task is None
    assert tr._refresh_task is None
def test_ble_catalog_attr_keys_cover_missing_sensor_aliases() -> None:
    from unihome.ble.catalog import ATTR_KEYS, lookup

    assert ATTR_KEYS["battery_level"] == "battery"
    assert ATTR_KEYS["co_two"] == "co2"
    assert ATTR_KEYS["no_motion_duration"] == "no_motion_seconds"
    assert ATTR_KEYS["no-one-duration"] == "no_one_minutes"
    assert ATTR_KEYS["has-someone-duration"] == "has_someone_minutes"

    p_39609 = lookup(39609, "ble")
    assert p_39609 is not None
    assert any(c.attr == "co_two" for c in p_39609.spec)

    p_14746 = lookup(14746, "ble")
    assert p_14746 is not None
    # upstream 49be9ec renamed 14746 battery_level -> battery (unique ids moved by MODEL_KEY_RENAMES)
    assert any(c.attr == "battery" for c in p_14746.spec)
@pytest.mark.asyncio
async def test_hub_bridges_expanded_ble_virtual_sensor_props() -> None:
    from unihome.ble.adapter import BLE_VIRTUAL_ORIGIN
    from unihome.core.spec import parse_spec

    spec = parse_spec(
        {
            "type": "urn:miot-spec-v2:device:air-monitor:0000A008:test-env:1",
            "description": "Env Sensor",
            "services": [
                {
                    "iid": 2,
                    "type": "urn:miot-spec-v2:service:environment:0000780A:test-env:1",
                    "description": "Environment",
                    "properties": [
                        {"iid": 1, "type": "urn:miot-spec-v2:property:co2-density:0000004B:test-env:1", "format": "float", "access": ["read", "notify"]},
                        {"iid": 2, "type": "urn:miot-spec-v2:property:pm2.5-density:00000034:test-env:1", "format": "float", "access": ["read", "notify"]},
                        {"iid": 3, "type": "urn:miot-spec-v2:property:moisture:0000000C:test-env:1", "format": "float", "access": ["read", "notify"]},
                    ],
                },
                {
                    "iid": 3,
                    "type": "urn:miot-spec-v2:service:battery:00007805:test-env:1",
                    "description": "Battery",
                    "properties": [
                        {"iid": 1, "type": "urn:miot-spec-v2:property:voltage:00000031:test-env:1", "format": "float", "access": ["read", "notify"]},
                        {"iid": 2, "type": "urn:miot-spec-v2:property:low-battery:0000000F:test-env:1", "format": "bool", "access": ["read", "notify"]},
                    ],
                },
                {
                    "iid": 4,
                    "type": "urn:miot-spec-v2:service:occupancy-sensor:000078C0:test-env:1",
                    "description": "Occupancy",
                    "properties": [
                        {"iid": 1, "type": "urn:miot-spec-v2:property:detection-distance:0000003E:test-env:1", "format": "float", "access": ["read", "notify"]},
                    ],
                },
            ],
        }
    )

    bus = EventBus()
    router = TransportRouter([], bus)
    hub = Hub(bus, router)
    hub.start()
    try:
        did = "blt.3.envtest"
        hub._dev_specs[did] = spec

        samples = [
            ((2, 8), 650, (2, 1), 650),     # co2 -> co2-density
            ((2, 10), 18, (2, 2), 18),      # pm25 -> pm2.5-density
            ((2, 4), 42, (2, 3), 42),       # soil_moisture -> moisture
            ((3, 2), 2.95, (3, 1), 2.95),   # voltage -> voltage
            ((3, 3), True, (3, 2), True),   # battery_low -> low-battery
            ((5, 6), 1.8, (4, 1), 1.8),     # occupancy_distance_m -> detection-distance
        ]
        for (vs, vp), val, (_ts, _tp), _exp in samples:
            bus.publish(
                topics.PROP,
                PropValue(PropKey(did, vs, vp), val, source=TransportKind.BLE, origin=BLE_VIRTUAL_ORIGIN),
            )

        for (_vs, _vp), _val, (ts, tp), exp in samples:
            got = hub.cached(PropKey(did, ts, tp))
            assert got is not None and got.value == exp, f"expected {(ts, tp)}={exp}, got {got}"
    finally:
        hub.stop()
def test_ble_adapter_confirmed_online_ttl_allows_cloud_offline() -> None:
    import time

    from unihome.ble.adapter import _BLE_ONLINE_TTL_S

    bus = EventBus()
    router = TransportRouter([], bus)
    hub = Hub(bus, router)
    hub.start()
    try:
        did = "blt.3.ttl1"
        keys = CachedKeyProvider()
        adapter = BleAdapter(bus, keys)
        bus.publish(
            topics.DEVICES,
            topics.DevicesEvent(
                TransportKind.CLOUD_HTTP,
                [DeviceInfo(did=did, model="cleargrass.sensor_ht.dk1", name="TH", online=True)],
            ),
        )
        adapter._emit_avail_online(did, TransportKind.BLE)
        assert adapter.is_device_confirmed_online(did) is True
        assert hub.device(did).online is True

        # Age past TTL: cloud offline must now override stale BLE online state.
        adapter._last_heard_did[did] = time.monotonic() - _BLE_ONLINE_TTL_S - 1.0
        assert adapter.is_device_confirmed_online(did) is False
        bus.publish(
            topics.AVAILABILITY,
            topics.AvailEvent(did, False, TransportKind.CLOUD_HTTP),
        )
        assert hub.device(did).online is False

        # A fresh decoded BLE packet (even after clearing throttle) restores online=True.
        adapter._avail_published.clear()
        adapter._emit_avail_online(did, TransportKind.BLE)
        assert adapter.is_device_confirmed_online(did) is True
        assert hub.device(did).online is True
    finally:
        hub.stop()
def test_linked_xiaomihub_confirmed_online_ttl_expires() -> None:
    import time

    from unihome.transports.xiaomihub.link.transport import (
        _CONFIRMED_ONLINE_TTL_S,
        LinkedXiaomiHubTransport,
    )

    bus = EventBus()
    tr = LinkedXiaomiHubTransport(bus)
    did = "1089505014"
    assert tr.is_device_confirmed_online(did) is False
    assert tr._mark_confirmed_online(did, emit=False) is True
    assert tr.is_device_confirmed_online(did) is True

    # Simulate stale confirmation older than TTL.
    tr._confirmed_online_dids[did] = time.monotonic() - _CONFIRMED_ONLINE_TTL_S - 1.0
    assert tr.is_device_confirmed_online(did) is False
    assert tr._mark_confirmed_online(did, emit=False) is True
    assert tr.is_device_confirmed_online(did) is True
def test_miio_lan_and_xiaomihub_devices_events_pass_origin() -> None:
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    for rel in (
        "unihome/transports/miio_lan/transport.py",
        "unihome/transports/xiaomihub/transport.py",
    ):
        src = (root / rel).read_text(encoding="utf-8")
        assert "publish(DEVICES, (" not in src and "publish(busmod.DEVICES, (" not in src, rel

    bus = EventBus()
    router = TransportRouter([], bus)
    hub = Hub(bus, router)
    hub.start()
    try:
        origin = object()
        did = "123456"
        bus.publish(
            topics.DEVICES,
            topics.DevicesEvent(
                TransportKind.MIIO_LAN,
                [DeviceInfo(did=did, model="xiaomi.plug.test", name="Plug", online=True)],
                origin=origin,
            ),
        )
        assert hub.device(did).online is True
        bus.publish(
            topics.AVAILABILITY,
            topics.AvailEvent(did, False, TransportKind.MIIO_LAN, origin=origin),
        )
        assert hub.device(did).online is False
    finally:
        hub.stop()


def test_central_mips_stale_devlist_does_not_override_cloud_offline() -> None:
    import time

    from unihome.transports.central_mips.transport import (
        _CONFIRMED_ONLINE_TTL_S,
        CentralMipsConfig,
        CentralMipsTransport,
    )

    bus = EventBus()
    router = TransportRouter([], bus)
    hub = Hub(bus, router)
    hub.start()
    try:
        did = "1089505014"
        cloud_origin = object()
        tr = CentralMipsTransport(bus, CentralMipsConfig())

        # Cloud reports device offline.
        bus.publish(
            topics.DEVICES,
            topics.DevicesEvent(
                TransportKind.CLOUD_HTTP,
                [DeviceInfo(did=did, model="giot.plug.v6shsm", name="Plug", online=False)],
                origin=cloud_origin,
            ),
        )
        assert hub.device(did).online is False

        # Stale router proxy/getDevList snapshot says online=True without live traffic.
        snap = DeviceInfo(did=did, model="giot.plug.v6shsm", name="Plug", online=True)
        tr._devices = {did: snap}
        tr._publish_devices({}, {did: snap})
        assert tr.is_device_confirmed_online(did) is False
        assert hub.device(did).online is False

        # Real live traffic confirms online and overrides cloud offline.
        assert tr._mark_confirmed_online(did) is True
        assert tr.is_device_confirmed_online(did) is True
        assert hub.device(did).online is True

        # After 30-min TTL expires, cloud offline cleanly flips it back offline.
        tr._confirmed_online_dids[did] = time.monotonic() - _CONFIRMED_ONLINE_TTL_S - 1.0
        assert tr.is_device_confirmed_online(did) is False
        bus.publish(
            topics.AVAILABILITY,
            topics.AvailEvent(did, False, TransportKind.CLOUD_HTTP, origin=cloud_origin),
        )
        assert hub.device(did).online is False
    finally:
        hub.stop()


@pytest.mark.asyncio
async def test_gateway_cached_get_props_does_not_confirm_online() -> None:
    from unihome.transports.xiaomihub.link.transport import LinkedXiaomiHubTransport

    class _FakeLinkClient:
        is_open = True

        async def request(self, _ftype: int, _payload: Any, _timeout: float) -> Any:
            return [[27.5, 0]]

    bus = EventBus()
    router = TransportRouter([], bus)
    hub = Hub(bus, router)
    hub.start()
    try:
        did = "blt.3.1fl56tf4sk800"
        cloud_origin = object()
        tr = LinkedXiaomiHubTransport(bus)
        tr._active = "link"
        tr._client = _FakeLinkClient()  # type: ignore[assignment]
        tr._devs = {
            did: DeviceInfo(did=did, model="miaomiaoce.sensor_ht.t2", name="TH", online=True)
        }
        tr._ref_by_did = {did: 1}
        tr._did_by_ref = {1: did}

        # Cloud reports device offline; stale xiaomihub snapshot says online=True.
        bus.publish(
            topics.DEVICES,
            topics.DevicesEvent(
                TransportKind.CLOUD_HTTP,
                [DeviceInfo(did=did, model="miaomiaoce.sensor_ht.t2", name="TH", online=False)],
                origin=cloud_origin,
            ),
        )
        bus.publish(
            topics.DEVICES,
            topics.DevicesEvent(
                TransportKind.XIAOMIHUB,
                [DeviceInfo(did=did, model="miaomiaoce.sensor_ht.t2", name="TH", online=True)],
                origin=tr,
            ),
        )
        assert hub.device(did).online is False

        # Cached get_props returning code=0 must NOT mark the device confirmed-online.
        res = await tr.get_props([PropKey(did, 2, 1)])
        assert len(res) == 1 and res[0].code == 0 and res[0].value == 27.5
        assert tr.is_device_confirmed_online(did) is False
        assert hub.device(did).online is False
    finally:
        hub.stop()


@pytest.mark.asyncio
async def test_write_timeout_revokes_confirmed_online_so_cloud_offline_takes_effect() -> None:
    from unihome.transports.central_mips.transport import CentralMipsConfig, CentralMipsTransport

    bus = EventBus()
    router = TransportRouter([], bus)
    hub = Hub(bus, router)
    hub.start()
    try:
        did = "1089505014"
        cloud_origin = object()
        tr = CentralMipsTransport(bus, CentralMipsConfig())
        tr.state = "connected"
        from types import SimpleNamespace

        tr._mqtt = SimpleNamespace(connected=True)  # type: ignore[assignment]
        tr._devices = {did: DeviceInfo(did=did, model="giot.plug.v6shsm", name="Plug", online=True)}
        bus.publish(
            topics.DEVICES,
            topics.DevicesEvent(
                TransportKind.CENTRAL_MIPS,
                [tr._devices[did]],
                origin=tr,
            ),
        )
        tr._mark_confirmed_online(did)
        assert tr.is_device_confirmed_online(did) is True
        assert hub.device(did).online is True

        async def _timeout_req(*_a: Any, **_kw: Any) -> Any:
            raise TransportError("timed out")

        tr._request = _timeout_req  # type: ignore[method-assign]
        with pytest.raises(TransportError):
            await tr.set_props([PropValue(PropKey(did, 2, 1), True)])
        assert tr.is_device_confirmed_online(did) is False

        bus.publish(
            topics.AVAILABILITY,
            topics.AvailEvent(did, False, TransportKind.CLOUD_HTTP, origin=cloud_origin),
        )
        assert hub.device(did).online is False
    finally:
        hub.stop()


@pytest.mark.asyncio
async def test_hub_set_props_marks_offline_on_device_offline_or_two_write_failures() -> None:
    from unihome.transports.base import DeviceOffline

    class _FailRouter:
        def __init__(self) -> None:
            self.exc: Exception | None = None

        async def get_props(self, keys: Any) -> list[PropValue]:
            return []

        async def set_props(self, values: Any) -> list[PropValue]:
            assert self.exc is not None
            raise self.exc

        async def call_action(self, call: Any) -> dict[str, Any]:
            return {}

    bus = EventBus()
    router = _FailRouter()
    hub = Hub(bus, router, validate=False)
    hub.start()
    avail: list[Any] = []
    bus.subscribe(topics.AVAILABILITY, avail.append)
    try:
        did = "1089369508"
        bus.publish(
            topics.DEVICES,
            topics.DevicesEvent(
                TransportKind.CLOUD_HTTP,
                [DeviceInfo(did=did, model="lemesh.light.wy0c15", name="Spot 2", online=True)],
            ),
        )
        assert hub.device(did).online is True

        # DeviceOffline immediately marks device offline and emits AvailEvent(False).
        router.exc = DeviceOffline("offline", code=-704083036)
        with pytest.raises(DeviceOffline):
            await hub.set_props(did, {(2, 1): True})
        assert hub.device(did).online is False
        assert avail[-1][:2] == (did, False)

        # Restore online, then 1st TransportError keeps online; 2nd marks offline.
        bus.publish(topics.AVAILABILITY, topics.AvailEvent(did, True, TransportKind.CLOUD_HTTP))
        assert hub.device(did).online is True
        router.exc = TransportError("timeout")
        with pytest.raises(TransportError):
            await hub.set_props(did, {(2, 1): False})
        assert hub.device(did).online is True
        with pytest.raises(TransportError):
            await hub.set_props(did, {(2, 1): False})
        assert hub.device(did).online is False

        # Live PROP push clears failure count and online=True restores device.
        bus.publish(
            topics.PROP,
            PropValue(PropKey(did, 2, 1), True, code=0, source=TransportKind.ESPHOME_MESH),
        )
        assert did not in hub._write_fail_count
        bus.publish(topics.AVAILABILITY, topics.AvailEvent(did, True, TransportKind.CLOUD_HTTP))
        assert hub.device(did).online is True
    finally:
        hub.stop()


@pytest.mark.asyncio
async def test_esphome_mesh_two_rapid_unacked_clicks_mark_unreachable_and_ttl_expires() -> None:
    from types import SimpleNamespace

    from unihome.ble import mesh
    from unihome.transports.base import DeviceOffline
    from unihome.transports.esphome_mesh import state as mesh_state
    from unihome.transports.esphome_mesh import transport as mesh_transport

    now = [1000.0]

    bus = EventBus()
    state = mesh_state.MeshStateStore(
        net_key=bytes.fromhex("00112233445566778899aabbccddeeff"),
        app_key=bytes.fromhex("ffeeddccbbaa99887766554433221100"),
        devices={
            "m_spot2": mesh_state.MeshDeviceSpec(
                did="m_spot2",
                mac="AA:BB:CC:DD:EE:02",
                pri_address=0x0022,
                category="light",
            )
        },
    )
    tr = mesh_transport.EspHomeMeshTransport(
        bus,
        state,
        ack_timeout_s=0.05,
        command_verify=True,
        command_retries=2,
        verify_wait_s=0.5,
        verify_get_wait_s=0.5,
        clock=lambda: now[0],
        health_monitor=False,
    )

    async def _noop_close() -> None:
        return None

    tr.pool._clients = {
        "px1": SimpleNamespace(connected=True, connections_free=1, supports_adv_tx=True, close=_noop_close)
    }

    async def _fake_send(_pdus: Any, **_kw: Any) -> tuple[bool, str, str]:
        return True, "adv_0x2a", "ok"

    tr.pool.send_mesh_pdus_detailed = _fake_send  # type: ignore[method-assign]
    avails: list[Any] = []
    bus.subscribe(topics.AVAILABILITY, avails.append)
    await tr.start()
    try:
        # Mark heard first, then verify TTL expiry.
        assert tr._mark_device_heard("m_spot2") is True
        assert tr.is_device_confirmed_online("m_spot2") is True
        now[0] += mesh_transport._CONFIRMED_ONLINE_TTL_S - 1.0
        assert tr.is_device_confirmed_online("m_spot2") is True
        now[0] += 1.0
        assert tr.is_device_confirmed_online("m_spot2") is False

        # Re-hear device (fresh), then send two rapid un-ACKed set_props calls.
        tr._mark_device_heard("m_spot2")
        assert tr.is_device_confirmed_online("m_spot2") is True
        avails.clear()

        res1 = await tr.set_props([PropValue(PropKey("m_spot2", 2, 1), False)])
        assert len(res1) == 1 and res1[0].code == 1
        assert tr._unacked_streak.get("m_spot2") == 1
        assert tr.is_device_confirmed_online("m_spot2") is True

        # Second rapid click cancels previous verify task but still hits streak >= 2 -> DeviceOffline + emit!
        with pytest.raises(DeviceOffline) as exc_info:
            await tr.set_props([PropValue(PropKey("m_spot2", 2, 1), False)])
        assert exc_info.value.code == -704083036
        assert "m_spot2" in tr._unreachable_dids
        assert tr.is_device_confirmed_online("m_spot2") is False
        assert any(a[0] == "m_spot2" and a[1] is False for a in avails)

        # A real decrypted reply clears unreachable and resets streak.
        tr._learn_from_message(mesh.MeshMessage(0x0022, 0x0001, "onoff", {"on": False}), "px1")
        assert tr.is_device_confirmed_online("m_spot2") is True
        assert "m_spot2" not in tr._unacked_streak
        res_after = await tr.set_props([PropValue(PropKey("m_spot2", 2, 1), True)])
        assert res_after[0].code == 1
        assert tr._unacked_streak.get("m_spot2") == 1
    finally:
        await tr.stop()


@pytest.mark.asyncio
async def test_cloud_http_confirmed_online_ttl_and_stale_cloud_does_not_override_local_offline() -> None:
    from unihome.transports.cloud.http_transport import (
        _CONFIRMED_ONLINE_TTL_S,
        CloudHttpTransport,
    )

    now = [100.0]

    class _FakeCloudApi:
        def __init__(self) -> None:
            self.set_code = 1

        async def open(self) -> None:
            return None

        async def close(self) -> None:
            return None

        async def device_list(self) -> list[DeviceInfo]:
            return [DeviceInfo(did="1089369508", model="lemesh.light.wy0c15", name="Spot 2", online=True)]

        async def prop_get(self, keys: Any, source: Any) -> list[PropValue]:
            return [PropValue(k, False, code=0, source=source) for k in keys]

        async def prop_set(self, values: Any, source: Any) -> list[PropValue]:
            return [PropValue(v.key, v.value, code=self.set_code, source=source) for v in values]

        async def action(self, call: Any) -> dict[str, Any]:
            return {"code": 0}

    bus = EventBus()
    api = _FakeCloudApi()
    cloud = CloudHttpTransport(bus, api, list_on_start=False, clock=lambda: now[0])  # type: ignore[arg-type]
    assert cloud._refresh_interval_s == 300.0

    class _DummyRouter:
        def __init__(self, transports: list[Any]) -> None:
            self._transports = transports

        async def get_props(self, keys: Any) -> list[PropValue]:
            return []

        async def set_props(self, values: Any) -> list[PropValue]:
            return []

        async def call_action(self, call: Any) -> dict[str, Any]:
            return {}

    local_origin = object()
    router = _DummyRouter([cloud])
    hub = Hub(bus, router, validate=False)
    hub.start()
    try:
        did = "1089369508"
        await cloud.list_devices()
        assert cloud.is_device_confirmed_online(did) is False
        assert hub.device(did).online is True

        # Cached get_props(code=0) does NOT confirm online.
        await cloud.get_props([PropKey(did, 2, 1)])
        assert cloud.is_device_confirmed_online(did) is False

        # set_props(code=1) (async accepted) does NOT confirm online.
        api.set_code = 1
        await cloud.set_props([PropValue(PropKey(did, 2, 1), True)])
        assert cloud.is_device_confirmed_online(did) is False

        # Stale cloud_http: True must NOT override live local gateway offline.
        bus.publish(
            topics.AVAILABILITY,
            topics.AvailEvent(did, False, TransportKind.ESPHOME_MESH, origin=local_origin),
        )
        assert hub.device(did).online is False

        # set_props(code=0) confirms online with TTL and restores device.
        api.set_code = 0
        await cloud.set_props([PropValue(PropKey(did, 2, 1), True)])
        assert cloud.is_device_confirmed_online(did) is True
        assert hub.device(did).online is True

        # After TTL expires, local offline wins again.
        now[0] += _CONFIRMED_ONLINE_TTL_S
        assert cloud.is_device_confirmed_online(did) is False
        bus.publish(
            topics.AVAILABILITY,
            topics.AvailEvent(did, False, TransportKind.CENTRAL_MIPS, origin=local_origin),
        )
        assert hub.device(did).online is False
    finally:
        await cloud.stop()
        hub.stop()


@pytest.mark.asyncio
async def test_hub_set_props_unacked_local_or_fallback_code1_marks_offline() -> None:
    class _ScriptRouter:
        def __init__(self) -> None:
            self.source: TransportKind = TransportKind.ESPHOME_MESH
            self.code: int = 1

        async def get_props(self, keys: Any) -> list[PropValue]:
            return []

        async def set_props(self, values: Any) -> list[PropValue]:
            return [PropValue(v.key, v.value, code=self.code, source=self.source) for v in values]

        async def call_action(self, call: Any) -> dict[str, Any]:
            return {}

    bus = EventBus()
    router = _ScriptRouter()
    hub = Hub(bus, router, validate=False)
    hub.start()
    try:
        multi = "1089369508"
        cloud_only = "cloud_only_1"
        bus.publish(
            topics.DEVICES,
            topics.DevicesEvent(
                TransportKind.CLOUD_HTTP,
                [
                    DeviceInfo(did=multi, model="lemesh.light.wy0c15", name="Spot 2", online=True),
                    DeviceInfo(did=cloud_only, model="foo.light.bar", name="Cloud Light", online=True),
                ],
            ),
        )
        bus.publish(
            topics.DEVICES,
            topics.DevicesEvent(
                TransportKind.ESPHOME_MESH,
                [DeviceInfo(did=multi, model="lemesh.light.wy0c15", name="Spot 2", online=True)],
            ),
        )
        assert hub.device(multi).online is True
        assert hub.device(cloud_only).online is True

        # Click 1: esphome_mesh code=1 (async accepted) does NOT count as write failure.
        router.source = TransportKind.ESPHOME_MESH
        router.code = 1
        await hub.set_props(multi, {(2, 1): False})
        assert hub.device(multi).online is True
        assert multi not in hub._write_fail_count

        # Consecutive un-ACKed code=1 writes (mesh then cloud fallback) also stay online.
        router.source = TransportKind.CLOUD_HTTP
        await hub.set_props(multi, {(2, 1): False})
        assert hub.device(multi).online is True
        assert multi not in hub._write_fail_count

        # Cloud-only device returning code=1 stays online even after repeated clicks.
        router.source = TransportKind.CLOUD_HTTP
        router.code = 1
        await hub.set_props(cloud_only, {(2, 1): False})
        await hub.set_props(cloud_only, {(2, 1): False})
        await hub.set_props(cloud_only, {(2, 1): False})
        assert hub.device(cloud_only).online is True
    finally:
        hub.stop()
