"""End-to-end regression tests for Wave 20/21 Rust architecture down-sinking & hot-path hardening."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from unihome.core.bus import EventBus
from unihome.core.hub import Hub
from unihome.core.native import NativeKernelUnavailableError, get_native_core
from unihome.core.types import DeviceInfo, PropKey, PropValue, TransportKind
from unihome.platforms._lan_common import crc16_ansi
from unihome.platforms.esphome.native_client import (
    MSG_BINARY_SENSOR_STATE_RESP,
    MSG_SENSOR_STATE_RESP,
    EspHomeNativeClient,
)
from unihome.transports.cloud.api import CloudApi, CloudDeviceOffline
from unihome.transports.cloud.legacy import LegacyApi
from unihome.transports.esphome_mesh.pool import BreakerState, EspHomeProxyPool
from unihome.transports.gateway_root.mqtt_bridge import GatewayRootConfig, MqttBridge

try:
    _CORE = get_native_core()
except NativeKernelUnavailableError:
    pytest.skip("native Rust kernel unavailable in pure-Python test run", allow_module_level=True)


def test_p0_1_native_miot_prop_store_dirty_coalescer_and_hub_sync() -> None:
    core = get_native_core()
    store = core.NativeMiotPropStore(4096)
    assert store.ingest("1001", 2, 1, 24.5, 100.0, 1, 0.01) == core.PROP_INGEST_CHANGED
    assert store.ingest("1001", 2, 1, 99.0, 95.0, 1, 0.01) == core.PROP_INGEST_STALE
    assert store.ingest("1001", 2, 1, 24.504, 102.0, 1, 0.01) == core.PROP_INGEST_UNCHANGED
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

    bus = EventBus()
    router = SimpleNamespace(get_props=None, set_props=None, call_action=None)
    hub = Hub(bus, router)  # type: ignore[arg-type]
    hub._store(PropValue(PropKey("dev_x", 2, 1), True, ts=10.0, source=TransportKind.CENTRAL_MIPS))
    assert len(hub._native_prop_store) == 1
    hub.forget_device("dev_x")
    assert len(hub._native_prop_store) == 0


def test_p0_2_gateway_root_mqtt_prop_diff_and_lumi_device_invalidation() -> None:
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
        DeviceInfo(did="lumi.mag01", model="lumi.magnet.ac01", name="门磁"),
        DeviceInfo(did="lumi.excl01", model="lumi.plug.v1", name="插座"),
    ])
    bridge.set_excluded(["lumi.excl01"])
    # lumi.magnet.ac01 (stateless 4.p.1 action) and excluded DIDs are omitted from eligible_dids
    assert calls[-1] == ("gateway_root", ["lumi.158d0001aa"], ["lumi.excl01"])

    bridge.arm_force_pair(30)
    assert calls[-1][0] == "off"
    bridge.disarm_force_pair()
    assert calls[-1][0] == "gateway_root"

    # Lumi positive-siid cross-transport update sends whole-device (did, 0, 0) invalidation
    bridge._on_bus_prop(PropValue(PropKey("lumi.158d0001aa", 2, 1), 25, source=TransportKind.MIIO_LAN))
    assert invalidated[-1] == ("lumi.158d0001aa", 0, 0)


def test_p0_3_and_p1_1_stagger_batch_and_proxy_pool_breaker_tiering() -> None:
    pool = EspHomeProxyPool.__new__(EspHomeProxyPool)
    out = pool.coalesce_stagger_batch(
        [
            ("did_1", "power", True, "ble_mesh", "gw_a"),
            ("did_1", "power", False, "ble_mesh", "gw_a"),
            ("did_2", "bright", 80, "lan", "gw_b"),
        ],
        now_ms=50_000,
    )
    by_tid = {r["target_id"]: r for r in out}
    assert by_tid["did_1"]["value"] is False
    assert by_tid["did_2"]["value"] == 80

    core = get_native_core()
    npool = core.NativeEspHomeProxyPool()
    npool.upsert_proxy("px_far", True, True, 3, 3, 0.99, 0.0)
    npool.upsert_proxy("px_near", True, True, 3, 3, 0.99, 0.0)
    npool.set_rssi_snapshot("A4:C1:38:AA:BB:CC", "px_far", -82.0, 10.0)
    npool.set_rssi_snapshot("A4:C1:38:AA:BB:CC", "px_near", -49.0, 10.0)
    assert npool.rank_adv_tx_proxies("A4:C1:38:AA:BB:CC", 0, 11.0) == ["px_near", "px_far"]

    # HalfOpen (tier 1) strictly beats Open (tier 0) even when Open has stronger RSSI
    npool.set_breaker_state("px_far", "half_open", 12.0)
    npool.set_breaker_state("px_near", "open", 12.0)
    assert npool.rank_adv_tx_proxies("A4:C1:38:AA:BB:CC", 0, 12.0, None, None, True) == [
        "px_far",
        "px_near",
    ]
    assert npool.rank_adv_tx_proxies("A4:C1:38:AA:BB:CC", 0, 12.0, None, None, False) == ["px_far"]

    import time as _time

    now_t = _time.monotonic()
    cl_far = SimpleNamespace(connected=True, supports_adv_tx=True)
    cl_near = SimpleNamespace(connected=True, supports_adv_tx=True)
    rssi_sample_far = SimpleNamespace(ema_rssi=-84.0, last_seen=now_t)
    rssi_sample_near = SimpleNamespace(ema_rssi=-48.0, last_seen=now_t)
    pool_adv = SimpleNamespace(
        _clients={"px_far": cl_far, "px_near": cl_near},
        _breakers={
            "px_near": SimpleNamespace(state=BreakerState.OPEN, healthy=False),
            "px_far": SimpleNamespace(state=BreakerState.HALF_OPEN, healthy=False),
        },
        _device_proxy_rssi={"did_lamp": {"px_far": rssi_sample_far, "px_near": rssi_sample_near}},
        state=SimpleNamespace(devices={}),
        resolve_device_proxy_assignment=lambda **kw: ("px_near", "px_far"),
        _resolve_device_rssi_key_and_map=lambda **kw: (
            "did_lamp",
            {"px_far": rssi_sample_far, "px_near": rssi_sample_near},
        ),
        _resolve_device_rssi_map=lambda **kw: {"px_far": rssi_sample_far, "px_near": rssi_sample_near},
        _proxy_link_penalty=lambda pk, cl: (1.0, 0.0),
        _get_native_proxy_pool=lambda: core.NativeEspHomeProxyPool(),
        elect_cluster_roles=lambda **kw: ("px_far", "px_near"),
    )
    adv_ranked = EspHomeProxyPool._select_adv_tx_clients(
        pool_adv,  # type: ignore[arg-type]
        target_did="did_lamp",
        retry_attempt=0,
    )
    assert [k for k, _ in adv_ranked] == ["px_far"]


@pytest.mark.asyncio
async def test_p1_2_esphome_subdevice_state_gate_and_live_cloud_raw_bytes() -> None:
    cl = EspHomeNativeClient("127.0.0.1", 6053, name="test_node")
    cl._send_packet = lambda *_a, **_kw: None  # type: ignore[method-assign]
    received: list[Any] = []
    cl.subscribe_states(received.append)

    # SensorStateResponse (msg_type=25): key=10, state=25.0f, device_id=0 vs device_id=2 (field 4 varint tag 0x20)
    frame_dev0 = b"\x0d\x0a\x00\x00\x00\x15\x00\x00\xc8\x41"
    frame_dev2 = b"\x0d\x0a\x00\x00\x00\x15\x00\x00\xc8\x41\x20\x02"
    cl._dispatch_packet(MSG_SENSOR_STATE_RESP, frame_dev0)
    cl._dispatch_packet(MSG_SENSOR_STATE_RESP, frame_dev0)  # duplicate suppressed
    cl._dispatch_packet(MSG_SENSOR_STATE_RESP, frame_dev2)  # distinct sub-device passes!
    assert len(received) == 2

    cl.number_command(10, 25.0)
    cl._dispatch_packet(MSG_SENSOR_STATE_RESP, frame_dev0)
    assert len(received) == 3

    bframe = b"\x0d\x0b\x00\x00\x00\x10\x01"
    cl._dispatch_packet(MSG_BINARY_SENSOR_STATE_RESP, bframe)
    cl._dispatch_packet(MSG_BINARY_SENSOR_STATE_RESP, bframe)
    assert len(received) == 4 and received[3].state is True

    # GIL-free cloud device list preserves spec_type/urn, nested extra, and empty split-device names
    raw_dev_json = (
        b'{"code":0,"result":{"list":['
        b'{"did":"901","model":"yeelink.light.color4","name":"Lamp","spec_type":"urn:miot-spec-v2:device:light:0000A001:yeelink-color4:1","localip":"192.168.31.88","isOnline":true,"extra":{"fw_version":"2.0.9","pdid":991}},'
        b'{"did":"901.s2","model":"yeelink.light.color4","name":"Right Key"}'
        b']}}'
    )
    parsed_infos = CloudApi.parse_device_list_bytes(raw_dev_json)
    assert len(parsed_infos) == 1 and parsed_infos[0].did == "901"
    assert parsed_infos[0].urn == "urn:miot-spec-v2:device:light:0000A001:yeelink-color4:1"
    assert parsed_infos[0].extra["extra"]["pdid"] == 991
    assert parsed_infos[0].extra["split_names"] == {2: "Right Key"}

    # Millisecond updateTime (> 1e12) normalizes to seconds; placeholder <= 1e9 becomes None
    prop_map = CloudApi._parse_prop_rows(
        b'{"code":0,"result":['
        b'{"did":"901","siid":2,"piid":1,"code":0,"value":false,"updateTime":1700000123500},'
        b'{"did":"901","siid":2,"piid":2,"code":0,"value":88,"updateTime":50}'
        b']}'
    )
    assert prop_map[("901", 2, 1)] == (False, 0, 1700000123.5)
    assert prop_map[("901", 2, 2)] == (88, 0, None)

    with pytest.raises(CloudDeviceOffline):
        CloudApi._parse_prop_rows(b'{"code":-704042011,"message":"device offline"}')

    # Verify LegacyApi live raw-bytes fast path executes end-to-end when _post_to returns decrypted bytes
    fake_auth = SimpleNamespace(
        session_token=lambda **_kw: _async_val({"service_token": "st", "user_id": "1"}),
    )
    lapi = LegacyApi(fake_auth)  # type: ignore[arg-type]

    async def _fake_post_to(path: str, payload: Any, tok: Any, **kw: Any) -> tuple[int, Any]:
        assert kw.get("decrypted_bytes") is True
        if "device_list" in path:
            return 200, raw_dev_json
        return 200, b'{"code":0,"result":[{"did":"901","siid":2,"piid":1,"code":0,"value":true,"updateTime":1700000200000}]}'

    lapi._post_to = _fake_post_to  # type: ignore[method-assign]
    live_devs = await lapi.device_list()
    assert len(live_devs) == 1 and live_devs[0].did == "901"
    live_props = await lapi.prop_get([PropKey("901", 2, 1)], TransportKind.CLOUD_HTTP)
    assert len(live_props) == 1 and live_props[0].value is True


async def _async_val(v: Any) -> Any:
    return v


def test_p2_poll_scheduler_light_group_bucketing_and_crc16() -> None:
    core = get_native_core()
    sched = core.NativePollScheduler(512)
    assert sched.schedule_staggered(["d1", "d2", "d3"], 10_000_000, 50_000, 1) == 3
    sched.schedule("d3", 10_010_000, 0)
    sched.forget("d2")
    assert sched.pop_due(10_060_000, 10) == [("d3", 0), ("d1", 1)]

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
    assert buckets[0][3] == 4800
    assert buckets[1][0] == ["light.l3"] and buckets[1][2] is None

    assert crc16_ansi(b"123456789") == 0x4B37
