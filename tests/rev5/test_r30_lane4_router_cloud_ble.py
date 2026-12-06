"""Regression tests for Lane 4 audit: TransportRouter, Cloud, BLE, ESPHome, and XiaomiHub."""
from __future__ import annotations

import json
import struct
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT / "tests" / "ha" / "stubs"), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from custom_components.unihome.bridges.esphome import EspHomeHaBridge  # noqa: E402
from unihome.ble import adapter as adapter_mod  # noqa: E402
from unihome.ble.adapter import BleAdapter, BleKeyInfo, CachedKeyProvider  # noqa: E402
from unihome.ble.bthome import BTHOME_V2_UUID16, parse_bthome  # noqa: E402
from unihome.ble.catalog import decode_for_model  # noqa: E402
from unihome.ble.mibeacon import build_frame  # noqa: E402
from unihome.ble.objects import decode_object  # noqa: E402
from unihome.core import bus as busmod  # noqa: E402
from unihome.core.bus import EventBus  # noqa: E402
from unihome.core.types import ActionCall, DeviceInfo, Event, PropKey, PropValue, TransportKind as K  # noqa: E402
from unihome.platforms.esphome.manager import EspHomeManager, EspHomeNodeSpec  # noqa: E402
from unihome.router import BreakerState, RouterConfig, TransportRouter  # noqa: E402
from unihome.transports.base import AmbiguousTransportError, Transport  # noqa: E402
from unihome.transports.cloud.api import CloudApi, fold_split_devices  # noqa: E402
from unihome.transports.cloud.http_transport import CloudHttpTransport  # noqa: E402
from unihome.transports.cloud.legacy import LegacyApi, LegacyAuth  # noqa: E402
from unihome.transports.cloud.mqtt_transport import CloudMqttTransport  # noqa: E402
from unihome.transports.cloud.oauth import OAuthApi, OAuthClient  # noqa: E402
from unihome.transports.cloud.regions import CloudEndpoints  # noqa: E402
from unihome.transports.cloud.tokens import MemoryTokenStore  # noqa: E402
from unihome.transports.xiaomihub.link.transport import LinkedXiaomiHubTransport  # noqa: E402


# ---------------------------------------------------------------------------
# 1. TransportRouter partial-batch, failover, AmbiguousTransportError, breaker
# ---------------------------------------------------------------------------


class _PartialTransport(Transport):
    def __init__(
        self,
        bus: EventBus,
        kind: K,
        *,
        reads: dict[tuple[int, int], tuple[Any, int]] | None = None,
        writes: dict[tuple[int, int], int] | None = None,
        action_reply: dict[str, Any] | Exception | None = None,
    ) -> None:
        self.kind = kind
        super().__init__(bus)
        self.reads = dict(reads or {})
        self.writes = dict(writes or {})
        self.action_reply = action_reply
        self.health.connected = True
        self.read_calls: list[list[tuple[int, int]]] = []
        self.write_calls: list[list[tuple[int, int]]] = []
        self.action_calls: list[ActionCall] = []

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    async def list_devices(self) -> list[DeviceInfo]:
        return []

    def can_reach(self, did: str) -> bool:
        return True

    async def get_props(self, keys):
        ks = list(keys)
        self.read_calls.append([(k.siid, k.piid) for k in ks])
        return [
            PropValue(k, *self.reads.get((k.siid, k.piid), (None, -4001)), source=self.kind)
            for k in ks
        ]

    async def set_props(self, values):
        vs = list(values)
        self.write_calls.append([(v.key.siid, v.key.piid) for v in vs])
        return [
            PropValue(v.key, v.value, code=self.writes.get((v.key.siid, v.key.piid), 0), source=self.kind)
            for v in vs
        ]

    async def call_action(self, call: ActionCall) -> dict:
        self.action_calls.append(call)
        if isinstance(self.action_reply, Exception):
            raise self.action_reply
        return dict(self.action_reply or {"code": 0})


@pytest.mark.asyncio
async def test_router_partial_get_and_set_failover_and_action_ambiguity() -> None:
    bus = EventBus()
    did = "d1"
    k1, k2, k3 = PropKey(did, 2, 1), PropKey(did, 2, 2), PropKey(did, 2, 3)

    # Partial get_props: k1=0, k2=0, k3=-4001 -> keeps k1, k2; fails over ONLY k3; breaker stays CLOSED
    local = _PartialTransport(
        bus, K.XIAOMIHUB,
        reads={(2, 1): (True, 0), (2, 2): (50, 0), (2, 3): (None, -4001)},
        writes={(2, 1): 0, (2, 2): 0, (2, 3): -4004},
    )
    backup = _PartialTransport(
        bus, K.CLOUD_HTTP,
        reads={(2, 1): (False, 0), (2, 2): (99, 0), (2, 3): ("warm", 0)},
        writes={(2, 1): 0, (2, 2): 0, (2, 3): 0},
    )
    router = TransportRouter([local, backup], bus, config=RouterConfig(hedge_reads=False, breaker_failures=1))

    res = await router.get_props([k1, k2, k3])
    assert [(pv.value, pv.code, pv.source) for pv in res] == [
        (True, 0, K.XIAOMIHUB),
        (50, 0, K.XIAOMIHUB),
        ("warm", 0, K.CLOUD_HTTP),
    ]
    assert local.read_calls == [[(2, 1), (2, 2), (2, 3)]]
    assert backup.read_calls == [[(2, 3)]]
    assert router._breaker(local, did).state is BreakerState.CLOSED

    # Partial set_props: k1=0, k2=0, k3=-4004 -> keeps k1, k2; retries ONLY k3 on backup
    wres = await router.set_props([PropValue(k1, False), PropValue(k2, 80), PropValue(k3, "cool")])
    assert [(pv.code, pv.source) for pv in wres] == [
        (0, K.XIAOMIHUB),
        (0, K.XIAOMIHUB),
        (0, K.CLOUD_HTTP),
    ]
    assert backup.write_calls == [[(2, 3)]]
    assert router._breaker(local, did).state is BreakerState.CLOSED

    # Action with inner ambiguous code inside {"code": 0, "result": [{"code": -10006}]} must NOT double-fire
    act_prim = _PartialTransport(
        bus, K.XIAOMIHUB,
        action_reply={"code": 0, "result": [{"did": did, "siid": 3, "aiid": 1, "code": -10006}]},
    )
    act_bak = _PartialTransport(bus, K.CLOUD_HTTP, action_reply={"code": 0})
    r_act = TransportRouter([act_prim, act_bak], bus, config=RouterConfig(breaker_failures=1))
    with pytest.raises(AmbiguousTransportError):
        await r_act.call_action(ActionCall(did, 3, 1))
    assert len(act_prim.action_calls) == 1
    assert len(act_bak.action_calls) == 0

    # Action with inner unsupported code {"code": 0, "result": [{"code": -4004}]} fails over cleanly
    act_unsup = _PartialTransport(
        bus, K.MIIO_LAN,
        action_reply={"code": 0, "result": [{"code": -4004}]},
    )
    act_ok = _PartialTransport(bus, K.CLOUD_HTTP, action_reply={"code": 0, "out": ["ok"]})
    r_unsup = TransportRouter([act_unsup, act_ok], bus, config=RouterConfig(breaker_failures=1))
    out = await r_unsup.call_action(ActionCall(did, 3, 1))
    assert out["out"] == ["ok"]
    assert r_unsup._breaker(act_unsup, did).state is BreakerState.CLOSED


# ---------------------------------------------------------------------------
# 2. Cloud API, HTTP, MQTT push decoding
# ---------------------------------------------------------------------------


class _FakeCloudApi(CloudApi):
    style = "oauth"
    path_prop_get = "/v2/miotspec/prop/get"
    path_prop_set = "/v2/miotspec/prop/set"
    path_action = "/v2/miotspec/action"

    def __init__(self, reply: Any) -> None:
        self.reply = reply

    async def _call(self, path: str, payload: dict[str, Any]) -> Any:
        return self.reply

    async def device_list(self) -> list[DeviceInfo]:
        return []


@pytest.mark.asyncio
async def test_cloud_api_stringified_numbers_action_list_and_fold_split() -> None:
    now_ms = int(time.time() * 1000) - 200_000
    api = _FakeCloudApi({
        "code": 0,
        "result": [
            {"did": 1001, "siid": "2", "piid": "1", "value": True, "code": "0", "updateTime": str(now_ms)},
            {"did": "1001", "siid": True, "piid": 2, "value": 99, "code": 0},   # bool siid rejected
            {"did": "1001", "siid": 2, "piid": 3, "value": None, "code": "-4004"},
            {"did": "lumi.pir1", "siid": 2, "piid": 1, "value": True, "code": 0, "updateTime": str(now_ms)},
        ],
    })
    api.register_device_models([DeviceInfo(did="lumi.pir1", model="lumi.sensor_motion.aq2")])
    got = await api.prop_get(
        [PropKey("1001", 2, 1), PropKey("1001", 1, 2), PropKey("1001", 2, 3), PropKey("lumi.pir1", 2, 1)],
        K.CLOUD_HTTP,
    )
    assert [(pv.value, pv.code) for pv in got] == [
        (True, 0),
        (None, -1),       # bool siid=True did not match siid=1
        (None, -4004),
        (False, 0),       # stringified ms updateTime decoded and cleared stale PIR True
    ]

    # prop_set rejects bool code / parses stringified numbers
    api.reply = {
        "code": 0,
        "result": [
            {"did": 1001, "siid": "2", "piid": "1", "code": "1"},
            {"did": "1001", "siid": 2, "piid": 2, "code": True},
        ],
    }
    put = await api.prop_set([PropValue(PropKey("1001", 2, 1), True), PropValue(PropKey("1001", 2, 2), 5)], K.CLOUD_HTTP)
    assert [pv.code for pv in put] == [0, -1]

    # action unwraps list result matching call
    api.reply = {"code": 0, "result": [{"did": 1001, "siid": "3", "aiid": "1", "code": 0, "out": [7]}]}
    act = await api.action(ActionCall("1001", 3, 1))
    assert act["code"] == 0 and act["out"] == [7]

    # fold_split_devices handles stringified split_names keys & avoids clobbering with empty name
    parent = DeviceInfo(did="sw1", model="lumi.switch", name="Wall", extra={"split_names": {"2": "Left"}})
    s2 = DeviceInfo(did="sw1.s2", model="lumi.switch", name="")
    s3 = DeviceInfo(did="sw1.s3", model="lumi.switch", name="Right")
    ghost = DeviceInfo(did="miwifi.r3", model="xiaomi.router", name="Router")
    folded = fold_split_devices([s2, parent, s3, ghost])
    assert len(folded) == 1
    assert folded[0].extra["split_names"] == {2: "Left", 3: "Right"}


@pytest.mark.asyncio
async def test_oauth_and_legacy_direct_prop_get_without_device_list() -> None:
    stale_ut = int(time.time()) - 300
    ep = CloudEndpoints.for_region("cn")
    oauth = OAuthClient(ep, MemoryTokenStore(), client_id="123", redirect_uri="http://localhost")
    o_api = OAuthApi(oauth)

    async def _fake_call(_path, _payload):
        return {
            "code": 0,
            "result": [{"did": "lumi.158d0001", "siid": 2, "piid": 1, "code": 0, "value": True, "updateTime": stale_ut}],
        }

    o_api._call = _fake_call  # type: ignore[method-assign]
    # Direct prop_get without device_list() leaves _did_models empty -> never flips unknown lumi.* True
    res_direct = await o_api.prop_get([PropKey("lumi.158d0001", 2, 1)], K.CLOUD_HTTP)
    assert res_direct[0].value is True

    # LegacyApi via CloudHttpTransport with initial_devices registers models cleanly
    leg = LegacyAuth(ep, MemoryTokenStore())
    l_api = LegacyApi(leg)
    l_api._call = _fake_call  # type: ignore[method-assign]
    http = CloudHttpTransport(
        EventBus(),
        l_api,
        list_on_start=False,
        initial_devices=[DeviceInfo(did="lumi.158d0001", model="lumi.sensor_motion.aq2")],
    )
    res_reg = await http.get_props([PropKey("lumi.158d0001", 2, 1)])
    assert res_reg[0].value is False
    await oauth.close()
    await leg.close()


def test_cloud_mqtt_push_decoding_edge_cases() -> None:
    class _NullClient:
        def __init__(self, *a, **kw) -> None:
            self.connected = False

    bus = EventBus()
    props: list[PropValue] = []
    events: list[Event] = []
    bus.subscribe(busmod.PROP, props.append)
    bus.subscribe(busmod.EVENT, events.append)
    ep = CloudEndpoints.for_region("cn")
    oauth = OAuthClient(ep, MemoryTokenStore(), client_id="123", redirect_uri="http://localhost")
    tr = CloudMqttTransport(bus, oauth, client_factory=_NullClient)
    tr._excluded = {"excluded_did"}

    # Short topic without /{siid}/{piid} suffix, mixed bad + good items in list
    tr._on_message(
        "device/1001/up/properties_changed",
        json.dumps({
            "params": [
                {"did": "1001", "siid": None, "piid": 1, "value": 1},
                {"did": "1001", "siid": True, "piid": 1, "value": 2},
                {"did": "excluded_did", "siid": 2, "piid": 1, "value": 3},
                {"did": 1001, "siid": "2", "piid": "4", "value": 42},
            ]
        }).encode(),
        0,
        False,
    )
    assert len(props) == 1
    assert props[0].key == PropKey("1001", 2, 4) and props[0].value == 42

    # Short event topic without /{siid}/{eiid}
    tr._on_message(
        "device/1001/up/event_occured",
        json.dumps({"params": {"siid": "4", "eiid": "1", "arguments": [{"piid": 1, "value": 9}]}}).encode(),
        0,
        False,
    )
    assert len(events) == 1
    assert (events[0].did, events[0].siid, events[0].eiid) == ("1001", 4, 1)


# ---------------------------------------------------------------------------
# 3. BLE decoders & frmCnt replay protection
# ---------------------------------------------------------------------------


def test_ble_objects_and_catalog_decoders() -> None:
    # Negative signed temperatures (MiBeacon + catalog + BTHome v2)
    assert {r.key: r.value for r in decode_object(0x1004, struct.pack("<h", -125))} == {"temperature": -12.5}
    assert {r.key: r.value for r in decode_object(0x100D, struct.pack("<hH", -84, 512))} == {
        "temperature": -8.4,
        "humidity": 51.2,
    }
    assert {r.key: r.value for r in decode_for_model("hhcc.plantmonitor.v1", 0x1004, struct.pack("<h", -32))} == {
        "temperature": -3.2
    }
    bth = parse_bthome(BTHOME_V2_UUID16, bytes([0x40, 0x02]) + struct.pack("<h", -1234))
    assert bth.measurements[0].name == "temperature" and bth.measurements[0].value == -12.34

    # hhcc.plantmonitor.v1 conductivity, moisture, illuminance
    assert decode_for_model("hhcc.plantmonitor.v1", 0x1007, (2500).to_bytes(3, "little"))[0].value == 2500
    assert decode_for_model("hhcc.plantmonitor.v1", 0x1008, b"\x2d")[0].value == 45
    assert decode_for_model("hhcc.plantmonitor.v1", 0x1009, struct.pack("<H", 420))[0].value == 420

    # Formaldehyde (generic 0.01 vs 1809 0.001 precision), consumable, kettle, toothbrush
    assert decode_object(0x1010, struct.pack("<H", 29))[0].value == 0.29
    assert decode_for_model("fbs.airmonitor.pth02", 0x1010, struct.pack("<H", 29))[0].value == 0.029
    assert decode_object(0x1013, b"\x55")[0].value == 85
    assert {r.key: r.value for r in decode_object(0x1005, bytes([1, 88]))} == {"switch": True, "temperature": 88.0}
    assert decode_object(0x0010, bytes([0, 3]))[0].value == {"action": "start"}
    assert decode_object(0x3003, bytes([1, 95]))[0].value == {"action": "finish"}
    assert decode_for_model("soocare.toothbrush.m1s", 0x0010, bytes([0, 2]))[0].value == {"action": "start"}

    # Combined motion/illuminance & BLEBattery2691 integer decoding
    assert {r.key: r.value for r in decode_for_model(2038, 0x000F, b"\x64\x00\x00")} == {"motion": True, "bright": True}
    assert {r.key: r.value for r in decode_for_model(2691, 0x000F, (300).to_bytes(3, "little"))} == {
        "motion": True,
        "illuminance": 300,
    }
    bat_2691 = decode_for_model("cgllc.motion.cgpr1", 0x100A, b"\x5a")
    assert len(bat_2691) == 1 and bat_2691[0].value == 90 and isinstance(bat_2691[0].value, int)
    assert decode_for_model("cgllc.motion.cgpr1", 0x100A, b"\xc8") == []  # >100 counter glitch filtered


def test_mibeacon_replay_wrap_and_battery_swap_recovery(monkeypatch) -> None:
    mac = "A4:C1:38:AA:BB:CC"
    key = bytes(range(16))
    th = struct.pack("<HBhH", 0x100D, 4, 215, 500)
    t_now = [1000.0]
    monkeypatch.setattr(adapter_mod.time, "monotonic", lambda: t_now[0])

    prov = CachedKeyProvider([BleKeyInfo(mac=mac, bindkey=key, did="blt.3.test", model="miaomiaoce.sensor_ht.t2")])
    adapter = BleAdapter(EventBus(), prov)

    # 1. Encrypted v5 starting at cnt=1, then battery swap resets to 0 -> 1 (< 600s)
    f1 = build_frame(version=5, product_id=0x055B, frame_cnt=1, ext_cnt=0, mac=mac, objects=th, bindkey=key)
    assert adapter.ingest_mibeacon(f1) == 2
    t_now[0] += 10.0
    f_boot0 = build_frame(version=5, product_id=0x055B, frame_cnt=0, ext_cnt=0, mac=mac, objects=th, bindkey=key)
    f_boot1 = build_frame(version=5, product_id=0x055B, frame_cnt=1, ext_cnt=0, mac=mac, objects=th, bindkey=key)
    assert adapter.ingest_mibeacon(f_boot0) == 0  # first reboot hit
    assert adapter.ingest_mibeacon(f_boot1) == 2  # cnt==max_cnt==1 > reboot_cnt==0 recovers cleanly

    # 2. Wrap 255 -> 256 (frame_cnt 255 -> 0 with ext_cnt 0 -> 1)
    f255 = build_frame(version=5, product_id=0x055B, frame_cnt=255, ext_cnt=0, mac=mac, objects=th, bindkey=key)
    f256 = build_frame(version=5, product_id=0x055B, frame_cnt=0, ext_cnt=1, mac=mac, objects=th, bindkey=key)
    assert adapter.ingest_mibeacon(f255) == 2
    assert adapter.ingest_mibeacon(f256) == 2

    # 3. Battery swap after >= 600s silence resets immediately even on single frame cnt=0
    t_now[0] += 650.0
    assert adapter.ingest_mibeacon(f_boot0) == 2

    # 4. Unencrypted MiBeacon 255 -> 0 wraparound accepted immediately
    mac2 = "A4:C1:38:DD:EE:FF"
    prov2 = CachedKeyProvider([BleKeyInfo(mac=mac2, did="blt.3.plain", model="hhcc.plantmonitor.v1")])
    adp2 = BleAdapter(EventBus(), prov2)
    p255 = build_frame(version=3, product_id=0x0098, frame_cnt=255, mac=mac2, objects=th)
    p0 = build_frame(version=3, product_id=0x0098, frame_cnt=0, mac=mac2, objects=th)
    assert adp2.ingest_mibeacon(p255) == 2
    assert adp2.ingest_mibeacon(p0) == 2


# ---------------------------------------------------------------------------
# 4. ESPHome proxy/reconnect/duplicate-entity & XiaomiHub safety
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_esphome_late_ble_callback_null_fields_and_unsub_cleanup() -> None:
    class _ProxyClient:
        def __init__(self) -> None:
            self.ble_cb = None
            self.unsub_calls = 0
            self.ble_unsub_calls = 0
            self.connected = True

        async def connect(self, login: bool = True) -> None:
            self.connected = True

        async def disconnect(self) -> None:
            self.connected = False

        async def device_info(self) -> Any:
            return SimpleNamespace(
                name="proxy1",
                friendly_name="Proxy 1",
                mac_address="AA:BB:CC:DD:EE:01",
                esphome_version="2026.10.0",
                bluetooth_proxy_feature_flags=1,
            )

        async def list_entities_services(self) -> tuple[list[Any], list[Any]]:
            return [], []

        def subscribe_states(self, cb):
            return lambda: setattr(self, "unsub_calls", self.unsub_calls + 1)

        def subscribe_bluetooth_le_raw_advertisements(self, cb):
            self.ble_cb = cb
            return lambda: setattr(self, "ble_unsub_calls", self.ble_unsub_calls + 1)

    cli = _ProxyClient()
    mgr = EspHomeManager(persistent=False, client_factory=lambda _s: cli)
    mgr.set_specs([EspHomeNodeSpec(node_id="proxy1", name="proxy1", friendly_name="Proxy 1", host="10.0.0.50")])
    await mgr.connect("proxy1")
    assert cli.ble_cb is None

    # Register BLE callback AFTER node already connected -> subscribes retroactively
    seen: list[Any] = []
    mgr.set_ble_adv_callback(seen.append)
    assert cli.ble_cb is not None

    # Empty advertisements list + rssi=None + address_type=None must not raise or drop valid frame
    cli.ble_cb(SimpleNamespace(advertisements=[]))
    cli.ble_cb(SimpleNamespace(
        advertisements=[SimpleNamespace(address=0xA4C138112233, rssi=None, address_type=None, data=b"\x02\x01\x06")]
    ))
    assert len(seen) == 1 and seen[0].mac == "A4:C1:38:11:22:33" and seen[0].rssi == -75

    await mgr.async_close()
    assert cli.unsub_calls == 1 and cli.ble_unsub_calls == 1


def test_esphome_bridge_avoids_duplicate_entity_when_mac_resolves_late() -> None:
    mgr = EspHomeManager(persistent=False)
    mgr.set_specs([EspHomeNodeSpec(node_id="node1", name="node1", friendly_name="Node 1", host="10.0.0.51")])
    SensorInfo = type("SensorInfo", (), {})
    s_info = SensorInfo()
    s_info.key = 1
    s_info.name = "Temp"
    s_info.object_id = "temp"
    s_info.device_id = 0
    s_info.unit_of_measurement = "°C"
    mgr._nodes["node1"].raw_infos = {1: s_info}

    bridge = EspHomeHaBridge(SimpleNamespace(esphome=mgr))
    added: list[Any] = []
    bridge.register_platform("sensor", added.extend)
    assert len(added) == 1

    # Later device_info populates MAC; re-syncing must NOT create a duplicate entity for (node1, 1)
    mgr._nodes["node1"].spec.mac = "AA:BB:CC:DD:EE:99"
    bridge.sync_node_entities("node1")
    assert len(added) == 1
    bridge.close()


def test_linked_xiaomihub_fb_avail_ignores_malformed_payload() -> None:
    bus = EventBus()
    tr = LinkedXiaomiHubTransport(bus)
    tr._active = "mqtt"
    tr._fb_avail(("only_two", True))
    tr._fb_avail(None)
    assert tr._online == {}
