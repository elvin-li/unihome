"""Regression tests for sleepy Wi-Fi devices and multi-source availability authority."""
from __future__ import annotations



import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from unihome.core import bus as topics
from unihome.core.bus import EventBus
from unihome.core.device_classify import is_sleepy_device_info, is_sleepy_wifi_device_info
from unihome.core.hub import Hub
from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue, TransportKind
from unihome.router.router import TransportRouter
from unihome.stack import _miio_lan_candidates
from unihome.transports.base import DEVICE_OFFLINE_CODES, DeviceOffline
from unihome.transports.central_mips.transport import CentralMipsConfig, CentralMipsTransport
from unihome.transports.cloud.api import CloudApi
from unihome.transports.cloud.http_transport import CloudHttpTransport
from unihome.transports.cloud.mqtt_transport import CloudMqttTransport
from unihome.transports.cloud.oauth import OAuthClient
from unihome.transports.cloud.regions import CloudEndpoints
from unihome.transports.cloud.tokens import MemoryTokenStore
from unihome.transports.miio_lan.transport import MiioLanTransport
FAKE_TOKEN = "a" * 32
class _FakeOrigin:
    def __init__(self, *, connected: bool = True, confirmed: bool = False) -> None:
        self.health = SimpleNamespace(connected=connected)
        self._confirmed = confirmed

    def is_device_confirmed_online(self, _did: str) -> bool:
        return self._confirmed
class _FakeCloudApi(CloudApi):
    path_prop_get = "/miotspec/prop/get"
    path_prop_set = "/miotspec/prop/set"
    path_action = "/miotspec/action"

    def __init__(self, devices: list[DeviceInfo] | None = None) -> None:
        self._devices: list[DeviceInfo] = list(devices or [])
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.handler: Any = None

    async def device_list(self) -> list[DeviceInfo]:
        return list(self._devices)

    async def _call(self, path: str, payload: dict[str, Any]) -> Any:
        self.calls.append((path, payload))
        if self.handler is not None:
            return self.handler(path, payload)
        return {"code": 0, "result": []}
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
class _DummyHttpApiForTransport:
    max_batch = 10

    def __init__(self, devices: list[DeviceInfo]) -> None:
        self._devices = list(devices)
        self.code = 0

    async def open(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def device_list(self) -> list[DeviceInfo]:
        return list(self._devices)

    async def prop_get(self, keys: list[PropKey], source: TransportKind) -> list[PropValue]:
        return [PropValue(k, None if self.code else 88, self.code, source=source) for k in keys]

    async def prop_set(self, values: list[PropValue], source: TransportKind) -> list[PropValue]:
        return [PropValue(v.key, v.value, self.code, source=source) for v in values]

    async def action(self, call: ActionCall) -> dict[str, Any]:
        return {"code": 0}
def test_sleepy_device_info_classification() -> None:
    cateye_v2 = DeviceInfo(
        did="397000173",
        model="loock.cateye.v02",
        protocol="wifi",
        urn="urn:miot-spec-v2:device:video-doorbell:0000A03A:loock-v02:1",
    )
    cateye_v1 = DeviceInfo(
        did="152479468",
        model="loock.cateye.v01",
        protocol="wifi",
        urn="urn:miot-spec-v2:device:video-doorbell:0000A03A:loock-v01:1",
    )
    bw300 = DeviceInfo(did="1001", model="madv.camera.bw300", protocol="wifi")
    wifi_lock = DeviceInfo(did="1002", model="xiaomi.lock.pro1", protocol="wifi")
    ble_lock = DeviceInfo(
        did="1026100026",
        model="lumi.lock.bmcn04",
        protocol="ble",
        urn="urn:miot-spec-v2:device:lock:0000A038:lumi-bmcn04:1",
    )
    blt_sensor = DeviceInfo(did="blt.3.abc", model="miaomiaoce.sensor_ht.t2", protocol="ble")
    zigbee_mag = DeviceInfo(did="lumi.123", model="lumi.sensor_magnet.v2", protocol="zigbee")
    zigbee_lock = DeviceInfo(did="lumi.456", model="lumi.lock.aq1", protocol="zigbee")
    mains_occ = DeviceInfo(did="2001", model="lumi.motion.ac01", protocol="zigbee")
    mains_plug = DeviceInfo(did="2002", model="giot.plug.v6shsm", protocol="mesh")
    mains_light = DeviceInfo(did="2003", model="lemesh.light.wy0c15", protocol="mesh")

    assert is_sleepy_device_info(None) is False
    assert is_sleepy_wifi_device_info(None) is False

    for dev in (cateye_v2, cateye_v1, bw300, wifi_lock):
        assert is_sleepy_device_info(dev) is True
        assert is_sleepy_wifi_device_info(dev) is True

    for dev in (ble_lock, blt_sensor, zigbee_lock):
        assert is_sleepy_device_info(dev) is True
        assert is_sleepy_wifi_device_info(dev) is False

    # Gateway-cached Zigbee sensors are NOT wake-guarded (matches supervisor.py).
    for dev in (zigbee_mag, mains_occ, mains_plug, mains_light):
        assert is_sleepy_device_info(dev) is False
        assert is_sleepy_wifi_device_info(dev) is False
def test_miio_lan_candidates_exclude_sleepy_wifi_devices() -> None:
    devs = [
        DeviceInfo(did="397000173", model="loock.cateye.v02", ip="10.0.0.87", token=FAKE_TOKEN, protocol="wifi"),
        DeviceInfo(did="1001", model="madv.camera.bw300", ip="10.0.0.88", token=FAKE_TOKEN, protocol="wifi"),
        DeviceInfo(did="1002", model="xiaomi.lock.pro1", ip="10.0.0.89", token=FAKE_TOKEN, protocol="wifi"),
        DeviceInfo(did="698502632", model="hfjh.fishbowl.m100", ip="10.0.0.57", token=FAKE_TOKEN, protocol="wifi"),
        DeviceInfo(did="101", model="xiaomi.light.lamp34", ip="10.0.0.34", token=FAKE_TOKEN, protocol="wifi"),
    ]
    cand_dids = {d.did for d in _miio_lan_candidates(devs)}
    assert cand_dids == {"698502632", "101"}
@pytest.mark.asyncio
async def test_miio_lan_never_seen_does_not_publish_offline_or_veto_cloud(monkeypatch: pytest.MonkeyPatch) -> None:
    import unihome.transports.miio_lan.transport as miio_mod

    bus = EventBus()
    router = TransportRouter([], bus)
    hub = Hub(bus, router)
    hub.start()
    avails: list[Any] = []
    bus.subscribe(topics.AVAILABILITY, avails.append)
    cloud_origin = SimpleNamespace(health=SimpleNamespace(connected=True))
    fishbowl = DeviceInfo(
        did="698502632",
        model="hfjh.fishbowl.m100",
        ip="10.0.0.57",
        token=FAKE_TOKEN,
        protocol="wifi",
        online=True,
    )
    tr = MiioLanTransport(bus, [fishbowl], subscribe=False, offline_after=2, timeout=0.05, retries=0)
    await tr.start()
    try:
        bus.publish(
            topics.DEVICES,
            topics.DevicesEvent(TransportKind.CLOUD_HTTP, [fishbowl], origin=cloud_origin),
        )
        assert hub.device("698502632").online is True
        avails.clear()

        dev = tr._devs["698502632"]
        assert dev.last_seen == 0.0

        # _mark failures on a never-seen device must mark miio_lan unreachable without emitting global offline.
        tr._mark(dev, False, "timeout")
        tr._mark(dev, False, "timeout")
        assert dev.online is False
        assert tr.can_reach("698502632") is False
        assert avails == []
        assert hub.device("698502632").online is True

        # _keepalive miss on a never-seen device must also NOT publish global offline.
        dev.online = None

        async def _fake_probe(_d: Any, _limit: float) -> float | None:
            return None

        async def _stop_sleep(_delay: float) -> None:
            raise asyncio.CancelledError

        monkeypatch.setattr(tr, "_wait_probe_wake", _fake_probe)
        monkeypatch.setattr(miio_mod.asyncio, "sleep", _stop_sleep)
        with pytest.raises(asyncio.CancelledError):
            await tr._keepalive(dev)
        assert dev.online is False
        assert avails == []
        assert hub.device("698502632").online is True

        # Once a device HAS been seen on LAN, subsequent offline failures DO emit AVAILABILITY(False).
        dev.last_seen = 100.0
        dev.online = True
        dev.fails = 0
        tr._mark(dev, False, "lost")
        tr._mark(dev, False, "lost")
        assert dev.online is False
        assert any(ev[0] == "698502632" and ev[1] is False and ev[2] is TransportKind.MIIO_LAN for ev in avails)
    finally:
        await tr.stop()
        hub.stop()
@pytest.mark.asyncio
async def test_cloud_api_sleepy_datasource2_fallback_and_mains_strictness() -> None:
    off_code = next(iter(DEVICE_OFFLINE_CODES))
    cateye = DeviceInfo(
        did="397000173",
        model="loock.cateye.v02",
        protocol="wifi",
        urn="urn:miot-spec-v2:device:video-doorbell:0000A03A:loock-v02:1",
    )
    blt = DeviceInfo(did="blt.3.sensor", model="miaomiaoce.sensor_ht.t2", protocol="ble")
    plug = DeviceInfo(did="1089505014", model="giot.plug.v6shsm", protocol="mesh")
    api = _FakeCloudApi([cateye, blt, plug])
    api.register_device_models([cateye, blt, plug])

    # 1. Per-row offline codes: sleepy devices fall back to datasource=2; mains plug does NOT.
    def _per_row_handler(_path: str, payload: dict[str, Any]) -> Any:
        ds = payload["datasource"]
        rows = []
        for p in payload["params"]:
            if ds == 1:
                rows.append({"did": p["did"], "siid": p["siid"], "piid": p["piid"], "code": off_code})
            else:
                rows.append({"did": p["did"], "siid": p["siid"], "piid": p["piid"], "code": 0, "value": 77})
        return {"code": 0, "result": rows}

    api.handler = _per_row_handler
    res = await api.prop_get(
        [
            PropKey("397000173", 3, 1),
            PropKey("blt.3.sensor", 2, 1),
            PropKey("1089505014", 2, 1),
        ],
        TransportKind.CLOUD_HTTP,
    )
    by_did = {pv.key.did: pv for pv in res}
    assert by_did["397000173"].code == 0 and by_did["397000173"].value == 77
    assert by_did["blt.3.sensor"].code == 0 and by_did["blt.3.sensor"].value == 77
    assert by_did["1089505014"].code == off_code
    ds2_calls = [p for _, p in api.calls if p["datasource"] == 2]
    assert len(ds2_calls) == 1
    assert {r["did"] for r in ds2_calls[0]["params"]} == {"397000173", "blt.3.sensor"}

    # 2. Batch DeviceOffline exception: sleepy subset still tries datasource=2; mains plug stays offline.
    api.calls.clear()

    def _batch_offline_handler(_path: str, payload: dict[str, Any]) -> Any:
        if payload["datasource"] == 1:
            raise DeviceOffline("offline", code=off_code)
        return {
            "code": 0,
            "result": [
                {"did": p["did"], "siid": p["siid"], "piid": p["piid"], "code": 0, "value": 66}
                for p in payload["params"]
            ],
        }

    api.handler = _batch_offline_handler
    res2 = await api.prop_get(
        [PropKey("397000173", 3, 1), PropKey("1089505014", 2, 1)],
        TransportKind.CLOUD_HTTP,
    )
    by_did2 = {pv.key.did: pv for pv in res2}
    assert by_did2["397000173"].code == 0 and by_did2["397000173"].value == 66
    assert by_did2["1089505014"].code == off_code
@pytest.mark.asyncio
async def test_cloud_http_get_props_does_not_mark_sleepy_cateye_offline() -> None:
    off_code = next(iter(DEVICE_OFFLINE_CODES))
    cateye = DeviceInfo(
        did="397000173",
        model="loock.cateye.v02",
        protocol="wifi",
        urn="urn:miot-spec-v2:device:video-doorbell:0000A03A:loock-v02:1",
        online=True,
    )
    bus = EventBus()
    router = TransportRouter([], bus)
    hub = Hub(bus, router)
    hub.start()
    try:
        api = _DummyHttpApiForTransport([cateye])
        tr = CloudHttpTransport(bus, api, list_on_start=False, refresh_interval_s=0)  # type: ignore[arg-type]
        await tr.list_devices()
        assert hub.device("397000173").online is True

        # get_props returning offline/sleep code on sleepy cateye must keep it online.
        api.code = off_code
        await tr.get_props([PropKey("397000173", 3, 1)])
        assert tr.devices["397000173"].online is True
        assert hub.device("397000173").online is True

        # list_devices explicitly reporting online=False DOES mark it offline.
        api._devices = [
            DeviceInfo(
                did="397000173",
                model="loock.cateye.v02",
                protocol="wifi",
                urn="urn:miot-spec-v2:device:video-doorbell:0000A03A:loock-v02:1",
                online=False,
            )
        ]
        await tr.list_devices()
        assert tr.devices["397000173"].online is False
        assert hub.device("397000173").online is False
        await tr.stop()
    finally:
        hub.stop()
@pytest.mark.asyncio
async def test_central_mips_offline_authority_rules() -> None:
    bus = EventBus()
    router = TransportRouter([], bus)
    hub = Hub(bus, router)
    hub.start()
    try:
        cloud_origin = SimpleNamespace(health=SimpleNamespace(connected=True))
        tr = CentralMipsTransport(bus, CentralMipsConfig())
        async def _noop_disconnect() -> None:
            return None

        tr.state = "connected"
        tr._mqtt = SimpleNamespace(connected=True, disconnect=_noop_disconnect)  # type: ignore[assignment]

        cateye = DeviceInfo(
            did="397000173",
            model="loock.cateye.v02",
            protocol="wifi",
            urn="urn:miot-spec-v2:device:video-doorbell:0000A03A:loock-v02:1",
            online=False,
            extra={"specV2Access": True, "pushAvailable": True},
        )
        unmanaged = DeviceInfo(
            did="555",
            model="xiaomi.plug.v1",
            protocol="wifi",
            online=False,
            extra={"specV2Access": False, "pushAvailable": False},
        )
        normal = DeviceInfo(
            did="666",
            model="xiaomi.plug.v1",
            protocol="wifi",
            online=True,
            extra={"specV2Access": True, "pushAvailable": True},
        )
        tr._devices = {d.did: d for d in (cateye, unmanaged, normal)}

        assert tr.is_device_offline_authoritative("397000173") is False
        assert tr.is_device_offline_authoritative("555") is False
        assert tr.is_device_offline_authoritative("666") is True

        # Seed all online via cloud_http.
        bus.publish(
            topics.DEVICES,
            topics.DevicesEvent(
                TransportKind.CLOUD_HTTP,
                [
                    DeviceInfo(did="397000173", model="loock.cateye.v02", protocol="wifi", online=True),
                    DeviceInfo(did="555", model="xiaomi.plug.v1", protocol="wifi", online=True),
                    DeviceInfo(did="666", model="xiaomi.plug.v1", protocol="wifi", online=True),
                ],
                origin=cloud_origin,
            ),
        )
        # central_mips non-authoritative offline votes must NOT veto cloud_http: True.
        bus.publish(topics.AVAILABILITY, topics.AvailEvent("397000173", False, TransportKind.CENTRAL_MIPS, origin=tr))
        bus.publish(topics.AVAILABILITY, topics.AvailEvent("555", False, TransportKind.CENTRAL_MIPS, origin=tr))
        assert hub.device("397000173").online is True
        assert hub.device("555").online is True

        # When cloud_http also reports offline, device goes offline.
        bus.publish(topics.AVAILABILITY, topics.AvailEvent("397000173", False, TransportKind.CLOUD_HTTP, origin=cloud_origin))
        assert hub.device("397000173").online is False

        # Disconnecting central_mips (_drop) must NOT veto cloud_http: True for normal Wi-Fi device.
        await tr._drop("link lost", publish=True)
        assert tr.connected is False
        assert tr.is_device_offline_authoritative("666") is False
        assert hub.device("666").online is True
    finally:
        hub.stop()
@pytest.mark.asyncio
async def test_cloud_mqtt_disconnect_non_authoritative_and_live_traffic_recovers() -> None:
    bus = EventBus()
    router = TransportRouter([], bus)
    hub = Hub(bus, router)
    hub.start()
    try:
        cloud_origin = _FakeOrigin(connected=True, confirmed=False)
        oauth = OAuthClient(
            CloudEndpoints.for_region("cn"),
            MemoryTokenStore(),
            client_id="12345",
            redirect_uri="http://127.0.0.1/cb",
        )
        tr = CloudMqttTransport(bus, oauth, client_factory=_DummyMqttClient)  # type: ignore[arg-type]
        await tr.start()

        bus.publish(
            topics.DEVICES,
            topics.DevicesEvent(
                TransportKind.CLOUD_HTTP,
                [DeviceInfo(did="m1", model="xiaomi.light.v1", online=True)],
                origin=cloud_origin,
            ),
        )
        tr._state("m1", {"event": "online"})
        assert tr.is_device_confirmed_online("m1") is True
        assert hub.device("m1").online is True

        # Disconnect offline vote is NOT authoritative -> cloud_http: True keeps device online.
        tr._on_disconnect(EOFError("lost"))
        assert tr.is_device_offline_authoritative("m1") is False
        assert hub.device("m1").online is True

        # Reconnect + explicit broker offline IS authoritative.
        tr.client.on_connect()
        tr.health.connected = True
        tr._state("m1", {"event": "offline"})
        assert tr.is_device_offline_authoritative("m1") is True
        assert hub.device("m1").online is False

        # Live property push (even if deduped scalar later) clears offline and restores online.
        tr._prop("m1", 2, 1, True)
        assert tr.is_device_offline_authoritative("m1") is False
        assert tr.is_device_confirmed_online("m1") is True
        assert hub.device("m1").online is True

        # Repeat explicit offline then recover via live event push.
        tr._state("m1", {"event": "offline"})
        assert hub.device("m1").online is False
        tr._event("m1", 4, 1, [{}])
        assert hub.device("m1").online is True
        await tr.stop()
    finally:
        hub.stop()
def test_hub_ignores_disconnected_origin_offline_vote_and_recovers() -> None:
    bus = EventBus()
    router = TransportRouter([], bus)
    hub = Hub(bus, router)
    hub.start()
    try:
        cloud_origin = _FakeOrigin(connected=True, confirmed=False)
        gw_origin = _FakeOrigin(connected=False, confirmed=False)
        did = "777"
        bus.publish(
            topics.DEVICES,
            topics.DevicesEvent(
                TransportKind.CLOUD_HTTP,
                [DeviceInfo(did=did, model="xiaomi.plug.v1", online=True)],
                origin=cloud_origin,
            ),
        )
        assert hub.device(did).online is True

        # Disconnected gateway offline vote must not veto connected cloud_http.
        bus.publish(topics.AVAILABILITY, topics.AvailEvent(did, False, TransportKind.GATEWAY_ROOT, origin=gw_origin))
        assert hub.device(did).online is True

        # Connected gateway offline vote DOES take effect; recovery restores online.
        gw_origin.health.connected = True
        bus.publish(topics.AVAILABILITY, topics.AvailEvent(did, False, TransportKind.GATEWAY_ROOT, origin=gw_origin))
        assert hub.device(did).online is False

        bus.publish(topics.AVAILABILITY, topics.AvailEvent(did, True, TransportKind.GATEWAY_ROOT, origin=gw_origin))
        assert hub.device(did).online is True
    finally:
        hub.stop()
@pytest.mark.asyncio
async def test_esphome_mesh_skips_pri_zero_and_requires_active_tx_for_offline_authority() -> None:
    from unihome.transports.esphome_mesh import state as mesh_state
    from unihome.transports.esphome_mesh import transport as mesh_transport

    bus = EventBus()
    router = TransportRouter([], bus)
    hub = Hub(bus, router)
    hub.start()
    net_hex = "11" * 16
    app_hex = "22" * 16
    state = mesh_state.MeshStateStore(
        net_key=bytes.fromhex(net_hex),
        app_key=bytes.fromhex(app_hex),
        devices={
            # Simulate legacy persisted pri_address == 0 entry for dual-mode Wi-Fi lamp.
            "845917354": mesh_state.MeshDeviceSpec(
                did="845917354",
                mac="E8:4A:54:A7:9F:AF",
                pri_address=0,
                model="jdjz.light.grf2",
                category="light",
            )
        },
    )

    class _KeyProv:
        def ble_mesh_keys(self) -> dict[str, Any]:
            return {
                "830287674": {
                    "net_key": net_hex,
                    "app_key": app_hex,
                    "iv_index": 0,
                    "mac": "C4:93:BB:E2:45:FF",
                    "model": "xiaomi.light.lamp34",
                },
                "1089505014": {
                    "net_key": net_hex,
                    "app_key": app_hex,
                    "iv_index": 0,
                    "pri_address": 84,
                    "mac": "B8:50:D8:16:E8:25",
                    "model": "giot.plug.v6shsm",
                },
            }

    tr = mesh_transport.EspHomeMeshTransport(
        bus,
        state,
        key_provider=_KeyProv(),
        health_monitor=False,
    )
    avails: list[Any] = []
    devs_events: list[Any] = []
    bus.subscribe(topics.AVAILABILITY, avails.append)
    bus.subscribe(topics.DEVICES, devs_events.append)

    try:
        # Unconfirmed online votes from central_mips + cloud_http at boot.
        cm_origin = _FakeOrigin(connected=True, confirmed=False)
        ch_origin = _FakeOrigin(connected=True, confirmed=False)
        bus.publish(
            topics.DEVICES,
            topics.DevicesEvent(
                TransportKind.CLOUD_HTTP,
                [
                    DeviceInfo(did="845917354", model="jdjz.light.grf2", protocol="wifi", online=True),
                    DeviceInfo(did="830287674", model="xiaomi.light.lamp34", protocol="wifi", online=True),
                ],
                origin=ch_origin,
            ),
        )
        bus.publish(
            topics.DEVICES,
            topics.DevicesEvent(
                TransportKind.CENTRAL_MIPS,
                [
                    DeviceInfo(did="845917354", model="jdjz.light.grf2", protocol="wifi", online=True),
                    DeviceInfo(did="830287674", model="xiaomi.light.lamp34", protocol="wifi", online=True),
                ],
                origin=cm_origin,
            ),
        )
        avails.clear()
        devs_events.clear()

        await tr.start()
        # _ingest_key_provider must NOT register pri_address==0 & no dev_key lamp34.
        assert "830287674" not in tr.state.devices
        assert "1089505014" in tr.state.devices

        # _device_infos() / start() must NOT emit persisted pri_address==0 entry 845917354.
        emitted_dids = {d.did for ev in devs_events for d in ev[1]}
        assert "845917354" not in emitted_dids
        assert "830287674" not in emitted_dids
        assert "1089505014" in emitted_dids
        assert all(ev[0] != "845917354" for ev in avails)

        # Without connected proxy/TX, offline authority is False even for real mesh device.
        assert tr.is_device_offline_authoritative("845917354") is False
        assert tr.is_device_offline_authoritative("1089505014") is False

        # Both lamps stay online in Hub despite esphome_mesh passive/no-proxy state.
        assert hub.device("845917354").online is True
        assert hub.device("830287674").online is True

        # Even if a legacy offline event arrives for 845917354, Hub rejects it.
        bus.publish(
            topics.AVAILABILITY,
            topics.AvailEvent("845917354", False, TransportKind.ESPHOME_MESH, origin=tr),
        )
        assert hub.device("845917354").online is True

        # With an active TX proxy, unreachable/reset real mesh device IS offline-authoritative.
        async def _noop_close() -> None:
            return None

        tr.pool._clients = {
            "px1": SimpleNamespace(connected=True, connections_free=1, supports_adv_tx=True, close=_noop_close)
        }
        assert tr.is_device_offline_authoritative("1089505014") is False
        tr.mark_device_unreachable("1089505014", emit=False)
        assert tr.is_device_offline_authoritative("1089505014") is True
        assert tr.is_device_offline_authoritative("845917354") is False

        # Disconnect/stop must NOT emit offline for pri_address==0 entry.
        avails.clear()
        tr.pool._clients = {}
        tr._on_gatt_disconnected()
        assert all(ev[0] != "845917354" for ev in avails)
        assert any(ev[0] == "1089505014" and ev[1] is False for ev in avails)

        avails.clear()
        await tr.stop()
        assert all(ev[0] != "845917354" for ev in avails)
        assert tr.is_device_offline_authoritative("1089505014") is False
    finally:
        hub.stop()
def test_infer_device_protocol_dual_mode_wifi_vs_mesh() -> None:
    from unihome.transports.cloud.api import infer_device_protocol, parse_device

    # Unknown future model with pid=8 or pid=0 + localip + :0000C801 URN -> wifi.
    for pid in (0, 8, "0", "8"):
        dev = parse_device({
            "did": "900001",
            "model": "vendor.light.future1",
            "spec_type": "urn:miot-spec-v2:device:light:0000A001:vendor-future1:1:0000C801",
            "localip": "192.0.2.40",
            "pid": pid,
            "token": FAKE_TOKEN,
        })
        assert dev is not None and dev.protocol == "wifi"

    # Cached jdjz.light.grf2 and xiaomi.light.lamp34 (explicit="mesh", no pid) heal to wifi.
    assert infer_device_protocol(
        "845917354",
        urn="urn:miot-spec-v2:device:light:0000A001:jdjz-grf2:1:0000C801",
        model="jdjz.light.grf2",
        explicit="mesh",
        ip="192.0.2.41",
    ) == "wifi"
    assert infer_device_protocol(
        "830287674",
        urn="urn:miot-spec-v2:device:light:0000A001:xiaomi-lamp34:1:0000C801",
        model="xiaomi.light.lamp34",
        explicit="mesh",
        ip="192.0.2.42",
    ) == "wifi"

    # Pure BLE Mesh bulb without pid still resolves to mesh.
    assert infer_device_protocol(
        "1003233046",
        urn="urn:miot-spec-v2:device:light:0000A001:yeelink-mbulb3:1:0000C802",
        model="yeelink.light.mbulb3",
        ip="192.0.2.43",
    ) == "mesh"
@pytest.mark.asyncio
async def test_xiaomihub_and_miio_lan_offline_authority() -> None:
    from unihome.transports.xiaomihub.link.transport import LinkedXiaomiHubTransport
    from unihome.transports.xiaomihub.transport import XiaomiHubTransport

    bus = EventBus()

    xh = XiaomiHubTransport(bus)
    xh._client = SimpleNamespace(is_connected=lambda: True)  # type: ignore[assignment]
    xh._state = "connected"
    xh.health.connected = True
    xh._bridge_online = False
    assert xh.is_device_offline_authoritative("845917354") is False
    xh._bridge_online = True
    assert xh.is_device_offline_authoritative("845917354") is True
    xh.health.connected = False
    assert xh.is_device_offline_authoritative("845917354") is False

    xhl = LinkedXiaomiHubTransport(bus)
    xhl.health.connected = True
    xhl._active = "link"
    xhl._bridge_online = False
    assert xhl.is_device_offline_authoritative("845917354") is False
    xhl._bridge_online = True
    assert xhl.is_device_offline_authoritative("845917354") is True
    xhl._active = "mqtt"
    xhl._fallback = xh
    xh.health.connected = True
    xh._bridge_online = False
    assert xhl.is_device_offline_authoritative("845917354") is False
    xh._bridge_online = True
    assert xhl.is_device_offline_authoritative("845917354") is True

    cateye = DeviceInfo(
        did="397000173",
        model="loock.cateye.v02",
        protocol="wifi",
        ip="192.0.2.50",
        token=FAKE_TOKEN,
    )
    lamp = DeviceInfo(
        did="845917354",
        model="jdjz.light.grf2",
        protocol="wifi",
        ip="192.0.2.51",
        token=FAKE_TOKEN,
    )
    miio_tr = MiioLanTransport(
        bus, [cateye, lamp], subscribe=False, offline_after=2, timeout=0.05, retries=0
    )
    await miio_tr.start()
    try:
        miio_tr.health.connected = True
        assert miio_tr.is_device_offline_authoritative("unknown") is False
        assert miio_tr.is_device_offline_authoritative("845917354") is False  # never seen on LAN
        miio_tr._devs["845917354"].last_seen = 123.0
        assert miio_tr.is_device_offline_authoritative("845917354") is True
        miio_tr._devs["397000173"].last_seen = 123.0
        assert miio_tr.is_device_offline_authoritative("397000173") is False  # sleepy device
        miio_tr.health.connected = False
        assert miio_tr.is_device_offline_authoritative("845917354") is False
    finally:
        await miio_tr.stop()
@pytest.mark.asyncio
async def test_cloud_api_prop_get_strict_no_cache_fallback() -> None:
    off_code = next(iter(DEVICE_OFFLINE_CODES))
    cateye = DeviceInfo(
        did="397000173",
        model="loock.cateye.v02",
        protocol="wifi",
        urn="urn:miot-spec-v2:device:video-doorbell:0000A03A:loock-v02:1",
    )
    lamp = DeviceInfo(did="830287674", model="xiaomi.light.lamp34", protocol="wifi")
    api = _FakeCloudApi([cateye, lamp])
    api.register_device_models([cateye, lamp])

    # 1. Per-row offline/error codes with allow_cache_fallback=False must never hit datasource=2.
    def _per_row_err(_path: str, payload: dict[str, Any]) -> Any:
        return {
            "code": 0,
            "result": [
                {"did": p["did"], "siid": p["siid"], "piid": p["piid"], "code": off_code}
                for p in payload["params"]
            ],
        }

    api.handler = _per_row_err
    res = await api.prop_get(
        [PropKey("397000173", 3, 1), PropKey("830287674", 2, 1)],
        TransportKind.CLOUD_HTTP,
        datasource=1,
        allow_cache_fallback=False,
    )
    assert all(pv.code == off_code for pv in res)
    assert [p["datasource"] for _, p in api.calls] == [1]

    # 2. Batch DeviceOffline with allow_cache_fallback=False must never hit datasource=2.
    api.calls.clear()

    def _batch_offline(_path: str, payload: dict[str, Any]) -> Any:
        raise DeviceOffline("offline", code=off_code)

    api.handler = _batch_offline
    res2 = await api.prop_get(
        [PropKey("397000173", 3, 1), PropKey("830287674", 2, 1)],
        TransportKind.CLOUD_HTTP,
        datasource=1,
        allow_cache_fallback=False,
    )
    assert all(pv.code == off_code for pv in res2)
    assert [p["datasource"] for _, p in api.calls] == [1]
@pytest.mark.asyncio
async def test_cloud_http_probe_device_live_verdicts() -> None:
    off_code = next(iter(DEVICE_OFFLINE_CODES))
    lamp = DeviceInfo(
        did="830287674",
        model="xiaomi.light.lamp34",
        protocol="wifi",
        online=True,
    )

    class _ProbeApi(_DummyHttpApiForTransport):
        def __init__(self, devices: list[DeviceInfo]) -> None:
            super().__init__(devices)
            self.calls: list[dict[str, Any]] = []
            self.exc: Exception | None = None

        async def prop_get(
            self,
            keys: list[PropKey],
            source: TransportKind,
            datasource: int = 1,
            *,
            allow_cache_fallback: bool = True,
        ) -> list[PropValue]:
            self.calls.append({"datasource": datasource, "allow_cache_fallback": allow_cache_fallback})
            if self.exc is not None:
                raise self.exc
            return [PropValue(k, False if self.code == 0 else None, self.code, source=source) for k in keys]

    bus = EventBus()
    avails: list[Any] = []
    bus.subscribe(topics.AVAILABILITY, avails.append)
    api = _ProbeApi([lamp])
    tr = CloudHttpTransport(bus, api, list_on_start=False, refresh_interval_s=0)  # type: ignore[arg-type]
    await tr.list_devices()
    tr.health.connected = True
    try:
        key = PropKey("830287674", 2, 1)
        # code=0 -> True and confirms online
        assert await tr.probe_device_live("830287674", key) is True
        assert tr.is_device_confirmed_online("830287674") is True
        assert api.calls[-1] == {"datasource": 1, "allow_cache_fallback": False}

        # DEVICE_OFFLINE_CODES -> False and publishes offline
        api.code = off_code
        avails.clear()
        assert await tr.probe_device_live("830287674", key) is False
        assert tr.devices["830287674"].online is False
        assert tr.is_device_confirmed_online("830287674") is False
        assert any(ev[0] == "830287674" and ev[1] is False for ev in avails)

        # DeviceOffline exception -> False
        api.exc = DeviceOffline("offline", code=off_code)
        assert await tr.probe_device_live("830287674", key) is False

        # Unsupported prop (-4004) -> None (inconclusive)
        api.exc = None
        api.code = -4004
        assert await tr.probe_device_live("830287674", key) is None

        # Transport/network error -> None (inconclusive)
        api.exc = OSError("net down")
        assert await tr.probe_device_live("830287674", key) is None
    finally:
        await tr.stop()
@pytest.mark.asyncio
async def test_miio_lan_probe_device_now_recovers_without_penalizing_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = EventBus()
    lamp = DeviceInfo(
        did="830287674",
        model="xiaomi.light.lamp34",
        protocol="wifi",
        ip="192.0.2.34",
        token=FAKE_TOKEN,
    )
    tr = MiioLanTransport(bus, [lamp], bind_host="127.0.0.1", subscribe=False)
    await tr.start()
    try:
        dev = tr._devs["830287674"]
        dev.online = False
        dev.fails = 1

        async def _silent(_dev: Any, _limit: float) -> float | None:
            return None

        monkeypatch.setattr(tr, "_wait_probe_wake", _silent)
        assert await tr.probe_device_now("830287674", timeout=0.4, attempts=2) is False
        assert dev.fails == 1  # must not penalize failure counters
        assert dev.online is False

        async def _reply(_dev: Any, _limit: float) -> float | None:
            return 0.012

        monkeypatch.setattr(tr, "_wait_probe_wake", _reply)
        assert await tr.probe_device_now("830287674", timeout=0.4, attempts=1) is True
        assert dev.fails == 0
        assert dev.online is True
    finally:
        await tr.stop()
@pytest.mark.asyncio
async def test_hub_miio_lan_offline_defers_to_realtime_path_without_probing() -> None:
    bus = EventBus()
    now_box = [1000.0]

    class _MockCloud:
        kind = TransportKind.CLOUD_HTTP

        def __init__(self) -> None:
            self.health = SimpleNamespace(connected=True)
            self.probes: list[PropKey] = []

        def can_reach(self, did: str) -> bool:
            return did == "830287674"

        def is_device_confirmed_online(self, _did: str) -> bool:
            return False

        async def probe_device_live(self, did: str, key: PropKey) -> bool | None:
            self.probes.append(key)
            return True

    class _MockRealtime:
        def __init__(self, kind: TransportKind) -> None:
            self.kind = kind
            self.connected = True
            self.health = SimpleNamespace(connected=True)
            self.gets: list[list[PropKey]] = []

        def can_reach(self, did: str) -> bool:
            return did == "830287674"

        def is_device_confirmed_online(self, _did: str) -> bool:
            return False

        def is_device_offline_authoritative(self, _did: str) -> bool:
            return self.connected

        async def get_props(self, keys: list[PropKey]) -> list[PropValue]:
            self.gets.append(keys)
            return [PropValue(k, False, 0, source=self.kind) for k in keys]

    class _MockMiio:
        kind = TransportKind.MIIO_LAN

        def __init__(self) -> None:
            self.health = SimpleNamespace(connected=True)
            self.reprobes: list[str] = []

        def is_device_offline_authoritative(self, _did: str) -> bool:
            return True

        async def probe_device_now(self, did: str, *, timeout: float = 1.5, attempts: int = 2) -> bool:
            self.reprobes.append(did)
            return True

    for rt_kind in (TransportKind.CENTRAL_MIPS, TransportKind.CLOUD_MQTT):
        cloud = _MockCloud()
        realtime = _MockRealtime(rt_kind)
        miio = _MockMiio()
        hub = Hub(bus, SimpleNamespace(transports=[cloud, realtime, miio]))  # type: ignore[arg-type]
        hub.start()
        seen_merged: list[bool | None] = []
        hub.on_device(lambda info, _is_new, _seen=seen_merged: _seen.append(info.online))
        try:
            did = "830287674"
            bus.publish(
                topics.DEVICES,
                topics.DevicesEvent(
                    TransportKind.CLOUD_HTTP,
                    [DeviceInfo(did=did, model="xiaomi.light.lamp34", protocol="wifi", online=True)],
                    origin=cloud,
                ),
            )
            bus.publish(
                topics.DEVICES,
                topics.DevicesEvent(
                    rt_kind,
                    [DeviceInfo(did=did, model="xiaomi.light.lamp34", protocol="wifi", online=True)],
                    origin=realtime,
                ),
            )
            bus.publish(
                topics.DEVICES,
                topics.DevicesEvent(
                    TransportKind.MIIO_LAN,
                    [DeviceInfo(did=did, model="xiaomi.light.lamp34", protocol="wifi", online=True)],
                    origin=miio,
                ),
            )
            assert hub.device(did).online is True
            seen_merged.clear()

            # Plan A: even with 30m TTL expired, connected CENTRAL_MIPS/CLOUD_MQTT online
            # suppresses unilateral miio_lan offline with ZERO probes/wakes.
            bus.publish(topics.AVAILABILITY, topics.AvailEvent(did, False, TransportKind.MIIO_LAN, origin=miio))
            assert did not in hub._lan_verify_tasks
            assert cloud.probes == []
            assert realtime.gets == []
            assert miio.reprobes == []
            assert hub.device(did).online is True
            assert False not in seen_merged

            # Once the realtime path reports offline, device goes offline immediately.
            now_box[0] += 10.0
            bus.publish(topics.AVAILABILITY, topics.AvailEvent(did, False, rt_kind, origin=realtime))
            assert hub.device(did).online is False
        finally:
            hub.stop()
@pytest.mark.asyncio
async def test_hub_miio_lan_offline_commits_when_cloud_confirms_offline() -> None:
    bus = EventBus()
    avails: list[Any] = []
    bus.subscribe(topics.AVAILABILITY, avails.append)

    class _MockCloudOffline:
        kind = TransportKind.CLOUD_HTTP

        def __init__(self) -> None:
            self.health = SimpleNamespace(connected=True)
            self.probes = 0

        def can_reach(self, did: str) -> bool:
            return did == "845917354"

        def is_device_confirmed_online(self, _did: str) -> bool:
            return False

        async def probe_device_live(self, _did: str, _key: PropKey) -> bool | None:
            self.probes += 1
            return False

    class _MockMiio:
        kind = TransportKind.MIIO_LAN

        def __init__(self) -> None:
            self.health = SimpleNamespace(connected=True)

        def is_device_offline_authoritative(self, _did: str) -> bool:
            return True

    cloud = _MockCloudOffline()
    miio = _MockMiio()
    hub = Hub(bus, SimpleNamespace(transports=[cloud, miio]))  # type: ignore[arg-type]
    hub.start()
    try:
        did = "845917354"
        bus.publish(
            topics.DEVICES,
            topics.DevicesEvent(
                TransportKind.CLOUD_HTTP,
                [DeviceInfo(did=did, model="jdjz.light.grf2", protocol="wifi", online=True)],
                origin=cloud,
            ),
        )
        bus.publish(
            topics.DEVICES,
            topics.DevicesEvent(
                TransportKind.MIIO_LAN,
                [DeviceInfo(did=did, model="jdjz.light.grf2", protocol="wifi", online=True)],
                origin=miio,
            ),
        )
        avails.clear()
        bus.publish(topics.AVAILABILITY, topics.AvailEvent(did, False, TransportKind.MIIO_LAN, origin=miio))
        task = hub._lan_verify_tasks.get(did)
        assert task is not None
        await task
        assert cloud.probes == 1
        assert hub.device(did).online is False
        assert any(ev[0] == did and ev[1] is False and ev[2] is TransportKind.MIIO_LAN for ev in avails)
    finally:
        hub.stop()
@pytest.mark.asyncio
async def test_hub_miio_lan_offline_cloud_http_only_skips_battery_spec_and_probes_mains() -> None:
    from unihome.core import hub as hub_mod

    orig_delay = hub_mod._LAN_VERIFY_REPROBE_DELAY_S
    hub_mod._LAN_VERIFY_REPROBE_DELAY_S = 0.0
    try:
        # Case A: device with battery-only spec + cloud_http-only -> NEVER probes cloud_http.
        bus_a = EventBus()

        class _MockCloudSpy:
            kind = TransportKind.CLOUD_HTTP

            def __init__(self, did: str) -> None:
                self.did = did
                self.health = SimpleNamespace(connected=True)
                self.probes = 0

            def can_reach(self, did: str) -> bool:
                return did == self.did

            def is_device_confirmed_online(self, _did: str) -> bool:
                return False

            async def probe_device_live(self, _did: str, _key: PropKey) -> bool | None:
                self.probes += 1
                return True

        class _MockMiioSpy:
            kind = TransportKind.MIIO_LAN

            def __init__(self) -> None:
                self.health = SimpleNamespace(connected=True)
                self.reprobes = 0

            def is_device_offline_authoritative(self, _did: str) -> bool:
                return True

            async def probe_device_now(self, did: str, *, timeout: float = 1.5, attempts: int = 2) -> bool:
                self.reprobes += 1
                bus_b.publish(topics.AVAILABILITY, topics.AvailEvent(did, True, self.kind, origin=self))
                return True

        bat_did = "990001"
        cloud_a = _MockCloudSpy(bat_did)
        miio_a = _MockMiioSpy()
        hub_a = Hub(bus_a, SimpleNamespace(transports=[cloud_a, miio_a]))  # type: ignore[arg-type]
        hub_a.start()
        try:
            hub_a._dev_specs[bat_did] = SimpleNamespace(
                services={2: SimpleNamespace(name="battery", properties={})},
                iter_props=lambda: (),
            )  # type: ignore[assignment]
            bus_a.publish(
                topics.DEVICES,
                topics.DevicesEvent(
                    TransportKind.CLOUD_HTTP,
                    [DeviceInfo(did=bat_did, model="vendor.feeder.bat1", protocol="wifi", online=True)],
                    origin=cloud_a,
                ),
            )
            bus_a.publish(
                topics.DEVICES,
                topics.DevicesEvent(
                    TransportKind.MIIO_LAN,
                    [DeviceInfo(did=bat_did, model="vendor.feeder.bat1", protocol="wifi", online=True)],
                    origin=miio_a,
                ),
            )
            bus_a.publish(topics.AVAILABILITY, topics.AvailEvent(bat_did, False, TransportKind.MIIO_LAN, origin=miio_a))
            assert bat_did not in hub_a._lan_verify_tasks
            assert cloud_a.probes == 0
            assert miio_a.reprobes == 0
            assert hub_a.device(bat_did).online is True
        finally:
            hub_a.stop()

        # Case B: non-battery mains device with cloud_http-only -> strict cloud probe runs & heals LAN.
        bus_b = EventBus()
        mains_did = "830287674"
        cloud_b = _MockCloudSpy(mains_did)
        miio_b = _MockMiioSpy()
        hub_b = Hub(bus_b, SimpleNamespace(transports=[cloud_b, miio_b]))  # type: ignore[arg-type]
        hub_b.start()
        try:
            bus_b.publish(
                topics.DEVICES,
                topics.DevicesEvent(
                    TransportKind.CLOUD_HTTP,
                    [DeviceInfo(did=mains_did, model="xiaomi.light.lamp34", protocol="wifi", online=True)],
                    origin=cloud_b,
                ),
            )
            bus_b.publish(
                topics.DEVICES,
                topics.DevicesEvent(
                    TransportKind.MIIO_LAN,
                    [DeviceInfo(did=mains_did, model="xiaomi.light.lamp34", protocol="wifi", online=True)],
                    origin=miio_b,
                ),
            )
            bus_b.publish(topics.AVAILABILITY, topics.AvailEvent(mains_did, False, TransportKind.MIIO_LAN, origin=miio_b))
            await hub_b._lan_verify_tasks[mains_did]
            assert cloud_b.probes == 1
            assert miio_b.reprobes == 1
            assert hub_b.device(mains_did).online is True
        finally:
            hub_b.stop()
    finally:
        hub_mod._LAN_VERIFY_REPROBE_DELAY_S = orig_delay


@pytest.mark.asyncio
async def test_passive_ble_blt_not_offline_authoritative_on_local_hubs() -> None:
    from unihome.transports.xiaomihub.link.transport import LinkedXiaomiHubTransport
    from unihome.transports.xiaomihub.transport import XiaomiHubTransport

    bus = EventBus()
    router = TransportRouter([], bus)
    hub = Hub(bus, router)
    hub.start()
    try:
        async def _noop_disconnect() -> None:
            return None

        cm = CentralMipsTransport(bus, CentralMipsConfig())
        cm.state = "connected"
        cm._mqtt = SimpleNamespace(connected=True, disconnect=_noop_disconnect)  # type: ignore[assignment]

        xh = XiaomiHubTransport(bus)
        xh._client = SimpleNamespace(is_connected=lambda: True)  # type: ignore[assignment]
        xh._state = "connected"
        xh.health.connected = True
        xh._bridge_online = True

        xhl = LinkedXiaomiHubTransport(bus)
        xhl.health.connected = True
        xhl._active = "link"
        xhl._bridge_online = True

        blt_devs = [
            DeviceInfo(
                did="blt.3.rtcgq02lm",
                model="lumi.motion.bmgl01",
                protocol="ble",
                online=False,
                extra={"specV2Access": True, "pushAvailable": True},
            ),
            DeviceInfo(
                did="blt.3.mccgq02hl",
                model="isa.magnet.dw2hl",
                protocol="ble",
                online=False,
                extra={"specV2Access": True, "pushAvailable": True},
            ),
            DeviceInfo(
                did="blt.3.rhjl730a",
                model="rhj.sensor_occupy.l730a",
                protocol="ble",
                online=False,
                extra={"specV2Access": True, "pushAvailable": True},
            ),
        ]
        # Present in central_mips._devices
        cm._devices = {d.did: d for d in blt_devs}
        for d in blt_devs:
            assert cm.is_device_offline_authoritative(d.did) is False
            assert xh.is_device_offline_authoritative(d.did) is False
            assert xhl.is_device_offline_authoritative(d.did) is False
        assert cm.is_device_offline_authoritative("proxy.gw1.ac1") is False
        assert xh.is_device_offline_authoritative("proxy.gw1.ac1") is False
        assert xhl.is_device_offline_authoritative("proxy.gw1.ac1") is False

        # Absent from central_mips._devices (relayed via another BLE gateway or removed)
        cm._devices = {}
        assert cm.is_device_offline_authoritative("blt.3.rtcgq02lm") is False
        assert cm.is_device_offline_authoritative("99999999") is False

        # central_mips reporting blt.* offline must NOT veto cloud_http: True
        cloud_origin = _FakeOrigin(connected=True, confirmed=False)
        bus.publish(
            topics.DEVICES,
            topics.DevicesEvent(
                TransportKind.CLOUD_HTTP,
                [DeviceInfo(did="blt.3.rtcgq02lm", model="lumi.motion.bmgl01", protocol="ble", online=True)],
                origin=cloud_origin,
            ),
        )
        bus.publish(
            topics.AVAILABILITY,
            topics.AvailEvent("blt.3.rtcgq02lm", False, TransportKind.CENTRAL_MIPS, origin=cm),
        )
        assert hub.device("blt.3.rtcgq02lm").online is True

        # cloud_http reporting offline DOES mark it offline
        bus.publish(
            topics.AVAILABILITY,
            topics.AvailEvent("blt.3.rtcgq02lm", False, TransportKind.CLOUD_HTTP, origin=cloud_origin),
        )
        assert hub.device("blt.3.rtcgq02lm").online is False
    finally:
        hub.stop()


@pytest.mark.asyncio
async def test_blt_live_traffic_recovers_from_offline_across_mqtt_central_and_link() -> None:
    import time

    from unihome.transports.xiaomihub.link import codec as C
    from unihome.transports.xiaomihub.link.transport import LinkedXiaomiHubTransport

    # 1. CloudMqttTransport: blt.* seeded offline via cloud_http recovers on live _prop/_event push.
    bus = EventBus()
    hub = Hub(bus, TransportRouter([], bus))
    hub.start()
    try:
        cloud_origin = _FakeOrigin(connected=True, confirmed=False)
        oauth = OAuthClient(
            CloudEndpoints.for_region("cn"),
            MemoryTokenStore(),
            client_id="12345",
            redirect_uri="http://127.0.0.1/cb",
        )
        mqtt = CloudMqttTransport(bus, oauth, client_factory=_DummyMqttClient)  # type: ignore[arg-type]
        await mqtt.start()
        try:
            did_prop = "blt.3.ks1bp"
            did_ev = "blt.3.ks1bp_ev"
            bus.publish(
                topics.DEVICES,
                topics.DevicesEvent(
                    TransportKind.CLOUD_HTTP,
                    [
                        DeviceInfo(did=did_prop, model="linp.sensor_ht.ks1bp", protocol="ble", online=False),
                        DeviceInfo(did=did_ev, model="linp.sensor_ht.ks1bp", protocol="ble", online=False),
                    ],
                    origin=cloud_origin,
                ),
            )
            assert hub.device(did_prop).online is False
            assert hub.device(did_ev).online is False

            mqtt._prop(did_prop, 2, 1001, 22.5)
            assert mqtt.is_device_confirmed_online(did_prop) is True
            assert hub.device(did_prop).online is True

            mqtt._event(did_ev, 5, 1012, [{}])
            assert mqtt.is_device_confirmed_online(did_ev) is True
            assert hub.device(did_ev).online is True
        finally:
            await mqtt.stop()
    finally:
        hub.stop()

    # 2. CentralMipsTransport: blt.* initially online=False recovers on live _mark_confirmed_online().
    bus = EventBus()
    hub = Hub(bus, TransportRouter([], bus))
    hub.start()
    try:
        cloud_origin = _FakeOrigin(connected=True, confirmed=False)
        cm = CentralMipsTransport(bus, CentralMipsConfig())
        cm.state = "connected"
        cm._mqtt = SimpleNamespace(connected=True)  # type: ignore[assignment]
        did = "blt.3.rhjl730a"
        dev = DeviceInfo(
            did=did,
            model="rhj.sensor_occupy.l730a",
            protocol="ble",
            online=False,
            extra={"specV2Access": True, "pushAvailable": True},
        )
        cm._devices = {did: dev}
        bus.publish(
            topics.DEVICES,
            topics.DevicesEvent(
                TransportKind.CLOUD_HTTP,
                [DeviceInfo(did=did, model="rhj.sensor_occupy.l730a", protocol="ble", online=False)],
                origin=cloud_origin,
            ),
        )
        assert hub.device(did).online is False
        avails: list[Any] = []
        bus.subscribe(topics.AVAILABILITY, avails.append)

        assert cm._mark_confirmed_online(did) is True
        assert dev.online is True
        assert cm.is_device_confirmed_online(did) is True
        assert any(ev[0] == did and ev[1] is True and ev[2] is TransportKind.CENTRAL_MIPS for ev in avails)
        assert hub.device(did).online is True
    finally:
        hub.stop()

    # 3. LinkedXiaomiHubTransport: blt.* snapshot online=False recovers on live C.PROPS push.
    bus = EventBus()
    hub = Hub(bus, TransportRouter([], bus))
    hub.start()
    try:
        cloud_origin = _FakeOrigin(connected=True, confirmed=False)
        link = LinkedXiaomiHubTransport(bus)
        link._active = "link"
        did = "blt.3.1pqtbufk44800"
        link._apply_snapshot({
            "bridge_online": True,
            "devices": [
                [1, did, "linp.sensor_ht.ks1bp", "床头开关", "ble", False],
            ],
            "props": [],
        })
        link._emit_devices()
        bus.publish(
            topics.DEVICES,
            topics.DevicesEvent(
                TransportKind.CLOUD_HTTP,
                [DeviceInfo(did=did, model="linp.sensor_ht.ks1bp", protocol="ble", online=False)],
                origin=cloud_origin,
            ),
        )
        assert link._devs[did].online is False
        assert hub.device(did).online is False

        link._dispatch_push(C.PROPS, [[1, 2, 1001, 23.0]], time.monotonic())
        assert link._devs[did].online is True
        assert link.is_device_confirmed_online(did) is True
        assert hub.device(did).online is True
    finally:
        hub.stop()


@pytest.mark.asyncio
async def test_cloud_http_list_devices_normalizes_stateless_event_presence_blt() -> None:
    raw_devs = [
        DeviceInfo(did="blt.3.ks1bp", model="linp.sensor_ht.ks1bp", protocol="ble", online=False),
        DeviceInfo(did="blt.3.es2", model="linp.sensor_occupy.es2", protocol="ble", online=False),
        DeviceInfo(did="blt.3.rhj", model="rhj.sensor_occupy.l730a", protocol="ble", online=False),
        DeviceInfo(did="blt.3.pir", model="lumi.motion.bmgl01", protocol="ble", online=False),
        DeviceInfo(did="blt.3.th", model="miaomiaoce.sensor_ht.t2", protocol="ble", online=False),
        DeviceInfo(did="blt.3.dk1", model="cleargrass.sensor_ht.dk1", protocol="ble", online=False),
        DeviceInfo(did="blt.3.flood", model="lumi.flood.bmcn01", protocol="ble", online=False),
        DeviceInfo(did="blt.3.mag", model="isa.magnet.dw2hl", protocol="ble", online=False),
    ]

    class _ListApi:
        max_batch = 50

        async def open(self) -> None:
            pass

        async def close(self) -> None:
            pass

        async def device_list(self) -> list[DeviceInfo]:
            return list(raw_devs)

    bus = EventBus()
    tr = CloudHttpTransport(bus, _ListApi(), list_on_start=False)  # type: ignore[arg-type]
    devs = await tr.list_devices()
    by_did = {d.did: d.online for d in devs}
    assert by_did["blt.3.ks1bp"] is True
    assert by_did["blt.3.es2"] is True
    assert by_did["blt.3.rhj"] is True
    assert by_did["blt.3.pir"] is True
    assert by_did["blt.3.th"] is False
    assert by_did["blt.3.dk1"] is False
    assert by_did["blt.3.flood"] is False
    assert by_did["blt.3.mag"] is False


def test_hub_ble_button_event_and_es4b_customized_prop2_bridging() -> None:
    from unihome.ble.adapter import BLE_VIRTUAL_ORIGIN
    from unihome.core.spec import parse_spec
    from unihome.core.types import Event

    bus = EventBus()
    hub = Hub(bus, TransportRouter([], bus), validate=False)
    hub.start()
    try:
        # 1. Linptech KS1Pro button virtual event (6, 1) -> spec events (5, 1012/1013/1014)
        ks_did = "blt.3.ks1bp"
        ks_spec = parse_spec(
            {
                "type": "urn:miot-spec-v2:device:temperature-humidity-sensor:0000A00A:linp-ks1bp:1",
                "services": [
                    {
                        "iid": 5,
                        "type": "urn:miot-spec-v2:service:switch-sensor-for-ble:000078B0:linp-ks1bp:1",
                        "properties": [
                            {
                                "iid": 1,
                                "type": "urn:miot-spec-v2:property:button-type:00000126:linp-ks1bp:1",
                                "format": "uint8",
                                "access": [],
                            }
                        ],
                        "events": [
                            {
                                "iid": 1012,
                                "type": "urn:miot-spec-v2:event:click:00005007:linp-ks1bp:1",
                                "arguments": [1],
                            },
                            {
                                "iid": 1013,
                                "type": "urn:miot-spec-v2:event:double-click:00005008:linp-ks1bp:1",
                                "arguments": [1],
                            },
                            {
                                "iid": 1014,
                                "type": "urn:miot-spec-v2:event:long-press:00005009:linp-ks1bp:1",
                                "arguments": [1],
                            },
                        ],
                    }
                ],
            }
        )
        hub._dev_specs[ks_did] = ks_spec
        seen_events: list[Event] = []
        bus.subscribe(topics.EVENT, seen_events.append)

        for press, want_eiid in (("single", 1012), ("double", 1013), ("long", 1014)):
            seen_events.clear()
            bus.publish(
                topics.EVENT,
                Event(
                    did=ks_did,
                    siid=6,
                    eiid=1,
                    args=[{"button": 0}, {"press": press}],
                    source=TransportKind.BLE,
                ),
            )
            bridged = [e for e in seen_events if e.siid == 5]
            assert len(bridged) == 1
            assert bridged[0].eiid == want_eiid
            assert bridged[0].args == [{"piid": 1, "value": 0}]

        # 2. Linptech ES4B/ES5B 0x5413 (4, 12) BLE_VIRTUAL_ORIGIN -> (5, 1019) customized-property-2
        es_did = "blt.3.es4b"
        es_spec = parse_spec(
            {
                "type": "urn:miot-spec-v2:device:occupancy-sensor:0000A0BF:linp-es4b:1",
                "services": [
                    {
                        "iid": 2,
                        "type": "urn:miot-spec-v2:service:occupancy-sensor:000078C0:linp-es4b:1",
                        "properties": [
                            {
                                "iid": 1078,
                                "type": "urn:miot-spec-v2:property:occupancy-status:00000166:linp-es4b:1",
                                "format": "uint8",
                                "access": ["read", "notify"],
                            }
                        ],
                    },
                    {
                        "iid": 5,
                        "type": "urn:miot-spec-v2:service:customized-service-for-ble:000078B4:linp-es4b:1",
                        "properties": [
                            {
                                "iid": 1019,
                                "type": "urn:miot-spec-v2:property:customized-property-2:0000012C:linp-es4b:1",
                                "format": "uint8",
                                "access": ["read", "notify"],
                            }
                        ],
                    },
                ],
            }
        )
        hub._dev_specs[es_did] = es_spec
        bus.publish(
            topics.PROP,
            PropValue(
                PropKey(es_did, 4, 12),
                True,
                code=0,
                source=TransportKind.BLE,
                origin=BLE_VIRTUAL_ORIGIN,
            ),
        )
        got = hub.cached(PropKey(es_did, 5, 1019))
        assert got is not None and got.value == 1
    finally:
        hub.stop()


def test_mibeacon_ks2bb_es5b_decoders() -> None:
    import struct

    from unihome.ble.objects import decode_object

    r_temp = decode_object(0x5C01, struct.pack("<f", 24.5))
    assert len(r_temp) == 1 and r_temp[0].key == "temperature" and r_temp[0].value == 24.5

    r_humi = decode_object(0x5C02, bytes([58]))
    assert len(r_humi) == 1 and r_humi[0].key == "humidity" and r_humi[0].value == 58.0

    r_reset = decode_object(0x561C, b"")
    assert len(r_reset) == 1 and r_reset[0].kind == "event" and r_reset[0].value == {"action": "device_reset"}


def test_runtime_recognizes_central_mips_push_only_local_link() -> None:
    import sys
    from pathlib import Path

    stubs = str(Path(__file__).resolve().parents[1] / "ha" / "stubs")
    if stubs not in sys.path:
        sys.path.insert(0, stubs)
    from custom_components.unihome.runtime import UniHomeRuntime

    did = "blt.3.1lg4jov9gkc00"

    class _PushOnlyCentral:
        kind = TransportKind.CENTRAL_MIPS
        health = SimpleNamespace(connected=True, rtt_ms_ewma=5.2)

        def can_reach(self, _did: str) -> bool:
            return False  # specV2Access=False

        def has_push(self, target: str) -> bool:
            return target == did  # pushAvailable=True

        def has_verified_push(self, target: str) -> bool:
            return target == did

        def is_push_only_read(self, _did: str) -> bool:
            return True

        def is_standby_for(self, _did: str) -> bool:
            return False

    class _Cloud:
        kind = TransportKind.CLOUD_HTTP
        health = SimpleNamespace(connected=True, rtt_ms_ewma=120.0)

        def can_reach(self, target: str) -> bool:
            return target == did

    cm = _PushOnlyCentral()
    cloud = _Cloud()
    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt.stack = SimpleNamespace(transports=[cm, cloud], router=SimpleNamespace(push_sources=lambda _d: []), ble=None)
    rt.hub = SimpleNamespace(
        sources=lambda _d: {TransportKind.CENTRAL_MIPS, TransportKind.CLOUD_HTTP},
        device=lambda _d: DeviceInfo(did=did, model="linp.sensor_occupy.es2", protocol="ble", online=True),
    )
    rt.pins = {}
    rt.hass = SimpleNamespace(config=SimpleNamespace(language="zh-Hans"))
    rt.route = lambda _d: {"path": "cloud_http", "kind": "cloud_http", "p50_ms": 120.0, "fallbacks": []}
    rt.path_metrics = lambda _d: {}
    rt.available = lambda _d: True
    rt._router_transports = lambda: [("central_mips", cm), ("cloud_http", cloud)]
    rt._badge_explain = lambda _d, _r: None

    assert rt._has_local_reach([cm, cloud], did) is True
    assert "central_mips" in rt._sleepy_blt_effective_srcs(did, ("central_mips", "cloud_http"))
    row, _ = rt._device_route_state(did, rt.hub.device(did), _skip_ha_merge=True)
    assert row["path"] == "central_mips"
    assert row["kind"] == "central_mips"
    assert row["badge"]["locality"] == "local"


def test_clean_label_drops_paren_note_before_trailing_comma() -> None:
    from unihome.core.spec_i18n import _clean_label

    assert _clean_label("有人无人(极客版用无人状态取反判断有人，不用勾选全部有人)") == "有人无人"
    assert _clean_label("有人无人(单位:秒，例如10)") == "有人无人"
    assert _clean_label("温度(室内)，单位摄氏度") == "温度(室内)"


def test_linp_hb01_body_distance_defaults_to_meter_distance_sensor() -> None:
    from unihome.core.entities import Platform, build_entities
    from unihome.core.spec import DeviceSpec, SpecProperty, SpecService, Urn, ValueRange

    spec = DeviceSpec(
        urn=Urn.parse("urn:miot-spec-v2:device:occupancy-sensor:0000A0BF:linp-hb01:1"),
        description="Human Presence Sensor",
        services={
            3: SpecService(
                siid=3,
                urn=Urn.parse("urn:miot-spec-v2:service:occupancy-sensor:000078C0:linp-hb01:1"),
                description="Occupancy Sensor",
                properties={
                    3: SpecProperty(
                        siid=3,
                        piid=3,
                        urn=Urn.parse("urn:miot-spec-v2:property:body-distance:00000003:linp-hb01:1"),
                        description="Body Distance",
                        format="float",
                        access=("read", "notify"),
                        unit=None,
                        value_range=ValueRange(0.0, 6.0, 0.01),
                        service_name="occupancy-sensor",
                    ),
                },
            )
        },
    )
    ents = build_entities(spec, model="linp.sensor_occupy.hb01", customizes=False)
    dist_ents = [e for e in ents if e.platform is Platform.SENSOR and e.siid == 3 and e.prop() and e.prop().piid == 3]
    assert len(dist_ents) == 1
    assert dist_ents[0].unit == "m"
    assert dist_ents[0].device_class == "distance"
