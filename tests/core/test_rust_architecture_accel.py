"""End-to-end regression tests for Wave 20 Rust architecture down-sinking & hot-path acceleration."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from unihome.core.bus import EventBus
from unihome.core.hub import Hub
from unihome.core.native import get_native_core
from unihome.core.types import DeviceInfo, PropKey, PropValue, TransportKind
from unihome.platforms._lan_common import crc16_ansi
from unihome.platforms.esphome.native_client import (
    MSG_BINARY_SENSOR_STATE_RESP,
    MSG_SENSOR_STATE_RESP,
    EspHomeNativeClient,
)
from unihome.transports.cloud.api import CloudApi
from unihome.transports.esphome_mesh.pool import EspHomeProxyPool
from unihome.transports.gateway_root.mqtt_bridge import GatewayRootConfig, MqttBridge


def test_p0_1_native_miot_prop_store_and_dirty_coalescer() -> None:
    core = get_native_core()
    store = core.NativeMiotPropStore(4096)
    assert store.ingest("1001", 2, 1, 24.5, 100.0, 1, 0.01) == core.PROP_INGEST_CHANGED
    # Stale timestamp rejected
    assert store.ingest("1001", 2, 1, 99.0, 95.0, 1, 0.01) == core.PROP_INGEST_STALE
    # Within float deadband -> unchanged
    assert store.ingest("1001", 2, 1, 24.504, 102.0, 1, 0.01) == core.PROP_INGEST_UNCHANGED
    # Exceeds deadband -> changed
    assert store.ingest("1001", 2, 1, 24.8, 103.0, 1, 0.01) == core.PROP_INGEST_CHANGED
    stats = store.stats()
    assert stats["changed"] == 2 and stats["unchanged"] == 1 and stats["stale"] == 1
    assert store.forget_device("1001") == 1
    assert len(store) == 0

    coal = core.NativePropDirtyCoalescer()
    assert coal.mark_dirty("d1", 2, 1) == (True, 1)
    assert coal.mark_dirty("d1", 2, 1) == (False, 1)
    assert coal.mark_dirty("d2", 3, 5) == (False, 2)
    assert coal.mark_dirty("d1", 2, 2) == (False, 2)
    assert coal.drain() == [("d1", [(2, 1), (2, 2)]), ("d2", [(3, 5)])]
    assert coal.pending_devices() == 0

    # Verify Hub integration keeps _native_prop_store synchronized with _store & forget_device
    bus = EventBus()
    router = SimpleNamespace(get_props=None, set_props=None, call_action=None)
    hub = Hub(bus, router)  # type: ignore[arg-type]
    hub._store(PropValue(PropKey("dev_x", 2, 1), True, ts=10.0, source=TransportKind.CENTRAL_MIPS))
    assert len(hub._native_prop_store) == 1
    hub.forget_device("dev_x")
    assert len(hub._native_prop_store) == 0


def test_p0_2_gateway_root_mqtt_prop_diff_wiring() -> None:
    bus = EventBus()
    calls: list[tuple[str, list[str], list[str]]] = []
    invalidated: list[tuple[str, int, int]] = []

    class _FakeSess:
        def set_prop_diff(self, mode: str, *, eligible_dids: Any = (), excluded_dids: Any = ()) -> None:
            calls.append((mode, list(eligible_dids), list(excluded_dids)))

        def invalidate_prop(self, did: str, siid: int, piid: int) -> None:
            invalidated.append((did, siid, piid))

        def clear_prop_diff(self) -> None:
            calls.append(("cleared", [], []))

    fake_client = SimpleNamespace(
        session=_FakeSess(),
        on_message=lambda _cb: None,
        on_close=lambda _cb: None,
    )
    bridge = MqttBridge(bus, fake_client, GatewayRootConfig(host="127.0.0.1"))  # type: ignore[arg-type]
    bridge.connected = True
    bridge.add_devices([
        DeviceInfo(did="lumi.158d0001aa", model="lumi.sensor_ht.v1", name="温湿度"),
        DeviceInfo(did="lumi.excl01", model="lumi.plug.v1", name="插座"),
    ])
    bridge.set_excluded(["lumi.excl01"])
    assert calls[-1] == ("gateway_root", ["lumi.158d0001aa"], ["lumi.excl01"])

    # Force-pair temporarily switches native prop_diff off so discovery frames never filter
    bridge.arm_force_pair(30)
    assert calls[-1][0] == "off"
    bridge.disarm_force_pair()
    assert calls[-1][0] == "gateway_root"

    # Cross-transport property event invalidates native prop_diff slot
    bridge._on_bus_prop(PropValue(PropKey("lumi.158d0001aa", -1, -101), 25, source=TransportKind.MIIO_LAN))
    assert invalidated == [("lumi.158d0001aa", -1, -101)]


def test_p0_3_zero_json_stagger_batch_and_shared_proxy_pool() -> None:
    pool = EspHomeProxyPool.__new__(EspHomeProxyPool)
    out = pool.coalesce_stagger_batch(
        [
            ("did_1", "power", True, "ble_mesh", "gw_a"),
            ("did_1", "power", False, "ble_mesh", "gw_a"),  # coalesces onto same (target_id, attr)
            ("did_2", "bright", 80, "lan", "gw_b"),
        ],
        now_ms=50_000,
    )
    by_tid = {r["target_id"]: r for r in out}
    assert by_tid["did_1"]["value"] is False
    assert by_tid["did_2"]["value"] == 80

    # Shared NativeEspHomeProxyPool multi-proxy GATT & ADV-TX ranking
    core = get_native_core()
    npool = core.NativeEspHomeProxyPool()
    npool.upsert_proxy("px_far", True, True, 3, 3, 0.99, 0.0)
    npool.upsert_proxy("px_near", True, True, 3, 3, 0.99, 0.0)
    npool.observe_rssi("A4:C1:38:AA:BB:CC", "px_far", -82, 10.0)
    npool.observe_rssi("A4:C1:38:AA:BB:CC", "px_near", -49, 10.0)
    assert npool.rank_adv_tx_proxies("A4:C1:38:AA:BB:CC", 0, 11.0) == ["px_near", "px_far"]

    # Verify EspHomeProxyPool._select_ordered_gatt_sessions uses NativeEspHomeProxyPool accurately
    s_far = SimpleNamespace(proxy_key="px_far", ble_mac="11:22:33:44:55:66", rssi=-80, ema_rssi=-80.0)
    s_direct = SimpleNamespace(proxy_key="px_near", ble_mac="A4:C1:38:AA:BB:CC", rssi=-60, ema_rssi=-60.0)
    cl_far = SimpleNamespace(connected=True, supports_adv_tx=True)
    cl_near = SimpleNamespace(connected=True, supports_adv_tx=True)
    pool2 = SimpleNamespace(
        active_sessions=[s_far, s_direct],
        state=SimpleNamespace(devices={}),
        _clients={"px_far": cl_far, "px_near": cl_near},
        resolve_device_proxy_assignment=lambda **kw: ("px_near", "px_far"),
        _resolve_device_rssi_map=lambda **kw: None,
        _proxy_link_penalty=lambda pk, cl: (1.0, 0.0),
        _get_native_proxy_pool=lambda: core.NativeEspHomeProxyPool(),
    )
    ranked = EspHomeProxyPool._select_ordered_gatt_sessions(
        pool2,  # type: ignore[arg-type]
        target_mac="A4:C1:38:AA:BB:CC",
    )
    assert [s.proxy_key for s, _ in ranked] == ["px_near", "px_far"]

    # Verify EspHomeProxyPool._select_adv_tx_clients routes targeted ADV-TX through NativeEspHomeProxyPool
    import time as _time

    now_t = _time.monotonic()
    rssi_sample_far = SimpleNamespace(ema_rssi=-84.0, last_seen=now_t)
    rssi_sample_near = SimpleNamespace(ema_rssi=-48.0, last_seen=now_t)
    pool_adv = SimpleNamespace(
        _clients={"px_far": cl_far, "px_near": cl_near},
        _breakers={},
        _device_proxy_rssi={"did_lamp": {"px_far": rssi_sample_far, "px_near": rssi_sample_near}},
        state=SimpleNamespace(devices={}),
        resolve_device_proxy_assignment=lambda **kw: ("px_near", "px_far"),
        _resolve_device_rssi_key_and_map=lambda **kw: (
            "did_lamp",
            {"px_far": rssi_sample_far, "px_near": rssi_sample_near},
        ),
        _resolve_device_rssi_map=lambda **kw: {"px_far": rssi_sample_far, "px_near": rssi_sample_near},
        _proxy_link_penalty=lambda pk, cl: (1.0, 0.0),
        _get_native_proxy_pool=lambda: npool,
        elect_cluster_roles=lambda **kw: ("px_far", "px_near"),
    )
    adv_ranked = EspHomeProxyPool._select_adv_tx_clients(
        pool_adv,  # type: ignore[arg-type]
        target_did="did_lamp",
        retry_attempt=0,
    )
    assert [k for k, _ in adv_ranked] == ["px_near", "px_far"]


def test_p1_2_esphome_entity_state_gate_and_cloud_gil_free_parsers() -> None:
    cl = EspHomeNativeClient("127.0.0.1", 6053, name="test_node")
    cl._send_packet = lambda *_a, **_kw: None  # type: ignore[method-assign]
    received: list[Any] = []
    cl.subscribe_states(received.append)

    # Protobuf SensorStateResponse (msg_type=25): field 1 (fixed32/varint key=10), field 2 (float 25.0 = 0x41c80000)
    # key=10 (tag 0x0d fixed32 LE 10,0,0,0), state=25.0f (tag 0x15 LE 0x00,0x00,0xc8,0x41)
    frame_25_0 = b"\x0d\x0a\x00\x00\x00\x15\x00\x00\xc8\x41"
    cl._dispatch_packet(MSG_SENSOR_STATE_RESP, frame_25_0)
    cl._dispatch_packet(MSG_SENSOR_STATE_RESP, frame_25_0)  # duplicate suppressed in Rust!
    assert len(received) == 1 and abs(received[0].state - 25.0) < 1e-4

    # Outbound command invalidates key=10 so echoed confirmation passes through immediately
    cl.number_command(10, 25.0)
    cl._dispatch_packet(MSG_SENSOR_STATE_RESP, frame_25_0)
    assert len(received) == 2

    # BinarySensorStateResponse (msg_type=21): key=11 (tag 0x0d), state=True (tag 0x10, 0x01)
    bframe = b"\x0d\x0b\x00\x00\x00\x10\x01"
    cl._dispatch_packet(MSG_BINARY_SENSOR_STATE_RESP, bframe)
    cl._dispatch_packet(MSG_BINARY_SENSOR_STATE_RESP, bframe)
    assert len(received) == 3 and received[2].state is True

    # GIL-free cloud device list & prop/get JSON byte parsers
    raw_dev_json = (
        b'{"result":{"list":['
        b'{"did":"901","model":"yeelink.light.color4","name":"Lamp","localip":"192.168.31.88","isOnline":true},'
        b'{"did":"901.s2","model":"yeelink.light.color4","name":"Right Key"}'
        b']}}'
    )
    parsed_infos = CloudApi.parse_device_list_bytes(raw_dev_json)
    assert len(parsed_infos) == 1 and parsed_infos[0].did == "901"
    assert parsed_infos[0].ip == "192.168.31.88"
    assert parsed_infos[0].extra["split_names"] == {2: "Right Key"}

    prop_map = CloudApi._parse_prop_rows(
        b'[{"did":"901","siid":2,"piid":1,"code":0,"value":false,"updateTime":1700000123}]'
    )
    assert prop_map[("901", 2, 1)] == (False, 0, 1700000123.0)


def test_p2_poll_scheduler_light_group_bucketing_and_crc16() -> None:
    core = get_native_core()
    sched = core.NativePollScheduler(512)
    assert sched.schedule_staggered(["d1", "d2", "d3"], 10_000, 50, 1) == 3
    sched.schedule("d3", 10_010, 0)  # urgent promotion
    sched.forget("d2")
    assert sched.pop_due(10_060, 10) == [("d3", 0), ("d1", 1)]

    buckets = core.bucket_light_group_turn_on_py(
        [
            ("light.l1", True, True, True, False, 2700, 4800, False),
            ("light.l2", True, True, True, False, 2700, 4800, False),
            ("light.l3", False, False, False, False, 2000, 6500, False),
        ],
        True,
        200,
        5500,
        None,
        False,
    )
    assert len(buckets) == 2
    assert buckets[0][0] == ["light.l1", "light.l2"]
    assert buckets[0][3] == 4800  # clamped to max_kelvin
    assert buckets[1][0] == ["light.l3"] and buckets[1][2] is None

    assert crc16_ansi(b"123456789") == 0x4B37
