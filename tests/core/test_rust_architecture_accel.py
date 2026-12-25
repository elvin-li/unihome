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


@pytest.mark.asyncio
async def test_v128_hub_on_prop_native_store_and_virtual_key_invalidation() -> None:
    from unihome.core.spec import parse_spec

    bus = EventBus()
    router = SimpleNamespace(get_props=None, set_props=None, call_action=None)
    hub = Hub(bus, router)  # type: ignore[arg-type]
    hub.start()
    try:
        dev_urn = (
            "urn:miot-spec-v2:device:temperature-humidity-sensor:0000A009:miaomiaoce-t2:1"
        )
        svc_urn = (
            "urn:miot-spec-v2:service:temperature-humidity-sensor:00007814:miaomiaoce-t2:1"
        )
        prop_urn = "urn:miot-spec-v2:property:temperature:00000020:miaomiaoce-t2:1"
        spec = parse_spec(
            {
                "type": dev_urn,
                "description": "TH Sensor",
                "services": [
                    {
                        "iid": 2,
                        "type": svc_urn,
                        "description": "TH",
                        "properties": [
                            {
                                "iid": 7,
                                "type": prop_urn,
                                "description": "Temperature",
                                "format": "float",
                                "access": ["read", "notify"],
                            }
                        ],
                    }
                ],
            }
        )
        bus.publish(
            "prop",
            PropValue(
                PropKey("blt.th01", 2, 1),
                23.6,
                ts=10.0,
                source=TransportKind.BLE,
                origin="ble_virtual",
            ),
        )
        got_pre = hub._native_prop_store.get_scalar("blt.th01", 2, 1)
        assert got_pre is not None and got_pre[0] == pytest.approx(23.6) and got_pre[1] == 10.0
        assert hub._native_prop_store.device_len("blt.th01") == 1

        # Resolving spec bridges (2, 1) -> (2, 7) and invalidates temporary (2, 1) in Rust
        hub.set_spec("blt.th01", spec)
        assert hub._native_prop_store.get_scalar("blt.th01", 2, 1) is None
        got_bridged = hub._native_prop_store.get_scalar("blt.th01", 2, 7)
        assert got_bridged is not None and got_bridged[0] == pytest.approx(23.6)
        assert hub._native_prop_store.device_len("blt.th01") == 1

        # Live push directly through Hub._on_prop updates NativeMiotPropStore scalar state
        bus.publish(
            "prop",
            PropValue(PropKey("blt.th01", 2, 7), 24.25, ts=20.0, source=TransportKind.BLE),
        )
        got_live = hub._native_prop_store.get_scalar("blt.th01", 2, 7)
        assert got_live is not None and got_live[0] == pytest.approx(24.25) and got_live[1] == 20.0
    finally:
        hub.stop()


def test_v128_omni_bridge_skips_duplicate_pre_drain_hash_when_ha_bus_active() -> None:
    from custom_components.unihome.bridges.omni_bridge import SmartCoreOmniManager

    state_gets: list[str] = []

    def _get_state(eid: str) -> Any:
        state_gets.append(eid)
        return SimpleNamespace(state="on", attributes={"friendly_name": "Lamp"}, name="Lamp")

    hass = SimpleNamespace(states=SimpleNamespace(get=_get_state), bus=None, loop=None)
    bo_desc = SimpleNamespace(
        key="switch",
        platform="switch",
        name="Switch",
        primary=True,
        disabled=False,
        options={},
        unit=None,
        device_class=None,
        props={"on": SimpleNamespace(siid=2, piid=1)},
    )
    reg_obj = SimpleNamespace(did="d_reg", entity_id="switch.reg_lamp", desc=bo_desc)
    rt = SimpleNamespace(
        manager=SimpleNamespace(
            objects={"d_reg_sw": reg_obj},
            descs={"d_bo": (bo_desc,)},
        ),
        hub=SimpleNamespace(
            device=lambda d: SimpleNamespace(name=f"Dev {d}", room="Study"),
        ),
        bridge_only={"d_bo"},
        available=lambda _d: True,
        value=lambda _d, _s, _p: True,
    )
    mgr = SmartCoreOmniManager(hass, rt)  # type: ignore[arg-type]
    mgr._ensure_rust_core()
    mgr._bridge_only_desc_map["switch.unihome_bo_d_bo_switch"] = ("d_bo", bo_desc)

    # Active HA bus: regular entity skips redundant hass.states.get; bridge_only updates live
    mgr._ha_unsub = lambda: None
    mgr._on_unihome_prop(SimpleNamespace(key=PropKey("d_reg", 2, 1)))
    assert state_gets == []

    mgr._on_unihome_prop(SimpleNamespace(key=PropKey("d_bo", 2, 1)))
    assert mgr._last_pushed["switch.unihome_bo_d_bo_switch"][0] == "on"

    # Bus-less harness: regular entity falls back to hass.states.get synchronously
    mgr._ha_unsub = None
    mgr._on_unihome_prop(SimpleNamespace(key=PropKey("d_reg", 2, 1)))
    assert state_gets == ["switch.reg_lamp"]
    assert mgr._last_pushed["switch.reg_lamp"][0] == "on"


@pytest.mark.asyncio
async def test_v128_paginated_cloud_byte_stream_oauth_legacy_and_rtt_gate() -> None:
    from unihome.transports.cloud.api import CloudError
    from unihome.transports.cloud.oauth import OAuthApi

    page1 = (
        b'{"code":0,"result":{"has_more":true,"next_start_did":"d200","list":['
        b'{"did":"d100","model":"yeelink.light.group1","name":"Group",'
        b'"localip":"192.168.1.50","isOnline":false,'
        b'"owner":{"userid":42},"member_dids":["m1","m2"],'
        b'"extra":{"fw_version":"1.0.2","group_members":["m1","m2"]}},'
        b'{"did":"d100.s1","model":"yeelink.light.group1","name":"Left"}'
        b']}}'
    )
    page2 = (
        b'{"code":0,"result":{"has_more":false,"list":['
        b'{"did":"d200","model":"lumi.sensor_ht.v1","name":"TH","isOnline":true}'
        b']}}'
    )
    devs_p1, has_more, cursor = CloudApi.parse_device_list_page_bytes(page1, fold=True)
    assert has_more is True and cursor == "d200"
    assert len(devs_p1) == 1
    assert devs_p1[0].online is False
    assert devs_p1[0].extra["owner"] == {"userid": 42}
    assert devs_p1[0].extra["member_dids"] == ["m1", "m2"]
    assert devs_p1[0].extra["extra"]["group_members"] == ["m1", "m2"]
    assert devs_p1[0].extra["split_names"] == {1: "Left"}

    with pytest.raises(CloudError, match="empty result"):
        CloudApi.parse_device_list_page_bytes(b'{"code":0,"result":null}')
    with pytest.raises(CloudError, match="unexpected result type"):
        CloudApi.parse_device_list_page_bytes(b'{"code":0,"result":123}')

    rtt_samples: list[float] = []
    fake_oauth_client = SimpleNamespace(
        device_id="ha.test",
        client_id="2882303761520251711",
        access_token=lambda **_kw: _async_val("tok_ok"),
    )
    oapi = OAuthApi(fake_oauth_client)  # type: ignore[arg-type]
    oapi.on_http_rtt = rtt_samples.append
    oapi.register_device_models(
        [DeviceInfo(did="blt.slp1", model="miaomiaoce.sensor_ht.t2", name="Sleepy")]
    )

    calls: list[tuple[str, dict[str, Any]]] = []

    async def _fake_post_raw(
        path: str, payload: dict[str, Any], token: str
    ) -> tuple[int, bytes]:
        assert token == "tok_ok"
        calls.append((path, dict(payload)))
        if "device_list_page" in path:
            return (200, page2 if payload.get("start_did") == "d200" else page1)
        if payload.get("datasource") == 1:
            return (
                200,
                b'{"code":0,"result":[{"did":"blt.slp1","siid":2,"piid":1,"code":-704042011}]}',
            )
        return (
            200,
            (
                b'{"code":0,"result":[{"did":"blt.slp1","siid":2,"piid":1,'
                b'"code":0,"value":26.4,"updateTime":1700000500}]}'
            ),
        )

    oapi._post_raw_bytes = _fake_post_raw  # type: ignore[method-assign]
    oauth_devs = await oapi.device_list()
    assert [d.did for d in oauth_devs] == ["d100", "d200"]
    assert len(rtt_samples) == 2

    props = await oapi.prop_get(
        [PropKey("blt.slp1", 2, 1)], TransportKind.CLOUD_HTTP, datasource=1
    )
    assert len(props) == 1 and props[0].code == 0 and props[0].value == pytest.approx(26.4)
    assert len(rtt_samples) == 3
    err_raw = b'{"code":-2,"message":"err"}'
    assert oapi._should_record_http_rtt(oapi.path_prop_get, err_raw) is False


def test_v128_single_pass_image_dimensions_and_sha256() -> None:
    import hashlib
    import struct
    from custom_components.unihome.spatial.vacuum_map import (
        _parse_image_dimensions_and_sha256,
        parse_image_dimensions,
    )

    png = (
        b"\x89PNG\r\n\x1a\n"
        + b"\x00\x00\x00\rIHDR"
        + struct.pack(">II", 640, 480)
        + b"\x08\x06\x00\x00\x00"
    )
    assert parse_image_dimensions(png) == (640, 480, ".png")
    assert _parse_image_dimensions_and_sha256(png) == (
        640,
        480,
        ".png",
        hashlib.sha256(png).hexdigest(),
    )

    webp_x = (
        b"RIFF"
        + struct.pack("<I", 22)
        + b"WEBPVP8X"
        + struct.pack("<I", 10)
        + b"\x00\x00\x00\x00"
        + (1023).to_bytes(3, "little")
        + (767).to_bytes(3, "little")
    )
    assert _parse_image_dimensions_and_sha256(webp_x) == (
        1024,
        768,
        ".webp",
        hashlib.sha256(webp_x).hexdigest(),
    )

    bits = 319 | (199 << 14)
    webp_l = (
        b"RIFF"
        + struct.pack("<I", 17)
        + b"WEBPVP8L"
        + struct.pack("<I", 5)
        + b"\x2f"
        + struct.pack("<I", bits)
    )
    assert parse_image_dimensions(webp_l) == (320, 200, ".webp")

    app0 = b"\xff\xe0" + struct.pack(">H", 6) + b"JFIF"
    sof2 = b"\xff\xff\xff\xc2" + struct.pack(">HBHHB", 8, 8, 600, 800, 3)
    jpg = b"\xff\xd8" + b"\xff\x00" + app0 + sof2 + b"\xff\xd9"
    assert _parse_image_dimensions_and_sha256(jpg) == (
        800,
        600,
        ".jpg",
        hashlib.sha256(jpg).hexdigest(),
    )


@pytest.mark.asyncio
async def test_v128_curator_slice_reads_and_tokenized_optimizer_refs(tmp_path: Any) -> None:
    from custom_components.unihome.ecosystems.curator.store import CuratorStore
    from custom_components.unihome.ecosystems.system_optimizer import (
        _collect_disk_and_mem_telemetry,
    )

    fake_hass = SimpleNamespace(
        data={},
        config=SimpleNamespace(
            config_dir=str(tmp_path),
            path=lambda *parts: str(tmp_path.joinpath(*parts)),
        ),
    )
    store = CuratorStore(fake_hass)
    saved_hot: list[Any] = []
    saved_cold: list[Any] = []

    async def _load_empty() -> None:
        return None

    async def _save_hot(d: Any) -> None:
        saved_hot.append(d)

    async def _save_cold(d: Any) -> None:
        saved_cold.append(d)

    store._store.async_load = _load_empty  # type: ignore[method-assign]
    store._snap_store.async_load = _load_empty  # type: ignore[method-assign]
    store._store.async_save = _save_hot  # type: ignore[method-assign]
    store._snap_store.async_save = _save_cold  # type: ignore[method-assign]

    await store.async_set_room_mapping(
        {"living": {"ha_name": "客厅", "homekit_room": "Living Room"}}
    )
    await store.async_set_pref("keep_groups", True)
    snap = await store.async_save_snapshot(
        "homekit",
        entry_id="hk1",
        mode="filter",
        previous_data={"huge": [1, 2, 3]},
        summary={"count": 3},
    )

    class _PoisonDeepcopy:
        def __deepcopy__(self, _memo: Any) -> Any:
            raise AssertionError("cold snapshot previous_data must not be deepcopied")

    assert store._data is not None
    store._data["snapshots"][0]["previous_data"] = _PoisonDeepcopy()

    rm = await store.async_get_room_mapping()
    assert rm["living"]["homekit_room"] == "Living Room"
    prefs = await store.async_get_prefs()
    assert prefs["keep_groups"] is True
    listed = await store.async_list_snapshots("homekit")
    assert len(listed) == 1 and listed[0]["snapshot_id"] == snap["snapshot_id"]
    assert "previous_data" not in listed[0]

    (tmp_path / ".storage").mkdir()
    (tmp_path / "automations.yaml").write_text(
        "- alias: Bedroom\n"
        "  action:\n"
        "    - service: light.turn_on\n"
        "      target:\n"
        "        entity_id: light.bedroom_main\n",
        encoding="utf-8",
    )
    disk = _collect_disk_and_mem_telemetry(
        tmp_path,
        ("light",),
        {
            "entry_exact": ("light.bedroom_main",),
            "entry_prefix": ("light.bed", "light.bedroom"),
        },
    )
    assert disk["entry_entity_refs"]["entry_exact"] == 1
    assert disk["entry_entity_refs"]["entry_prefix"] == 0
