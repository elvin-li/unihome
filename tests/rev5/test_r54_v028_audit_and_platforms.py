"""Regression tests for UniHome v0.2.8 audit performance fixes and cross-platform sync."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.ha.conftest import hass  # noqa: E402,F401
from unihome.ble import mesh
from unihome.ble.ad import Advertisement
from unihome.ble.adapter import BleAdapter
from unihome.core.bus import EventBus
from unihome.core.entities import build_entities
from unihome.core.spec import SpecLoader, _read_json, parse_spec
from unihome.core.types import DeviceInfo, PropKey, PropValue, TransportKind
from unihome.daemon.bridge import MqttBridge
from unihome.daemon.config import Config
from unihome.daemon.demo import DemoHub
from unihome.platforms._lan_common import BaseLanPlatformTransport, ManagedLanDevice
from unihome.platforms.esphome.manager import EspHomeManager, EspHomeNodeSpec
from unihome.platforms.haier.uss import (
    HaierProtocolError,
    _mqtt_encode_len,
    _verify_gateway_peer_hostname,
    biz_decrypt,
    biz_encrypt,
)
from unihome.platforms.zhonghong import ZhongHongConfig, ZhongHongTransport
from unihome.platforms.zhonghong import protocol as zhp
from unihome.router.router import TransportRouter
from unihome.stack import Providers, Stack, StackParts
from unihome.transports.base import Transport
from unihome.transports.esphome_mesh.pool import EspHomeProxyPool

NET = bytes.fromhex("0123456789abcdef0123456789abcdef")
APP = bytes.fromhex("fedcba9876543210fedcba9876543210")


# ---- 1. Router read-coalescing task cancellation isolation ------------------

async def test_router_read_waiters_isolated_across_waves() -> None:
    bus = EventBus()
    enter_first = asyncio.Event()
    release_first = asyncio.Event()
    enter_second = asyncio.Event()
    release_second = asyncio.Event()
    calls = 0

    class _WaveTransport(Transport):
        kind = TransportKind.MIIO_LAN

        def can_reach(self, did: str) -> bool:
            return did == "d1"

        async def start(self) -> None:
            pass

        async def stop(self) -> None:
            pass

        async def list_devices(self):
            return []

        async def set_props(self, values):
            return []

        async def call_action(self, call):
            return {}

        async def get_props(self, keys):
            nonlocal calls
            calls += 1
            if calls == 1:
                enter_first.set()
                await release_first.wait()
                return [PropValue(k, 1, source=self.kind) for k in keys]
            enter_second.set()
            await release_second.wait()
            return [PropValue(k, 2, source=self.kind) for k in keys]

    tr = _WaveTransport(bus)
    router = TransportRouter([tr], bus)
    await router.start()
    try:
        key = PropKey("d1", 2, 1)
        t1 = asyncio.create_task(router.get_props([key]))
        await enter_first.wait()

        # Simulate push finishing wave 1 early by invalidating in-flight cache slot while t1 is suspended.
        router._reads.pop(("d1", (key,)), None)
        t2 = asyncio.create_task(router.get_props([key]))
        await enter_second.wait()

        # Cancelling t1 must NOT decrement t2's waiter count or fail t2.
        t1.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t1

        assert len(router._read_waiters) == 1
        release_second.set()
        res2 = await t2
        assert res2[0].value == 2
        assert len(router._read_waiters) == 0

        release_first.set()
        await asyncio.sleep(0)
    finally:
        release_first.set()
        release_second.set()
        await router.stop()


# ---- 2. Supervisor has_only_cloud_state O(k) _did_values fast path ----------

def test_supervisor_has_only_cloud_state_uses_did_values_index() -> None:
    from custom_components.unihome.core.supervisor import ReadScheduler

    class _NoItemsDict(dict):
        def items(self):  # pragma: no cover - regression guard
            raise AssertionError("O(N*M) full state.items() scan should not be called")

    state = _NoItemsDict(
        {
            PropKey("d1", 2, 1): PropValue(PropKey("d1", 2, 1), True, source=TransportKind.CLOUD_HTTP),
            PropKey("d2", 2, 1): PropValue(PropKey("d2", 2, 1), False, source=TransportKind.MIIO_LAN),
        }
    )
    rt = SimpleNamespace(
        hub=SimpleNamespace(
            _state=state,
            _did_values={"d1": {(2, 1)}, "d2": {(2, 1)}},
        )
    )
    sched = ReadScheduler(rt)
    assert sched.has_only_cloud_state("d1") is True
    assert sched.has_only_cloud_state("d2") is False
    assert sched.has_only_cloud_state("missing") is False


# ---- 3. SpecLoader expired index.json single-parse per sweep ----------------

async def test_spec_loader_expired_index_parsed_once_per_sweep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    index_file = tmp_path / "index.json"
    entries = [
        {"model": f"acme.plug.m{i}", "type": f"urn:miot-spec-v2:device:outlet:0000A002:acme-m{i}:1"}
        for i in range(20)
    ]
    index_file.write_text(json.dumps({"fetched_at": 1, "instances": entries}), encoding="utf-8")

    class _FailingFetcher:
        async def fetch_index(self) -> list[dict[str, Any]]:
            raise RuntimeError("offline")

        async def fetch_instance(self, _urn: str) -> dict[str, Any]:
            raise RuntimeError("offline")

    loader = SpecLoader(_FailingFetcher(), cache_dir=tmp_path, index_ttl=10.0)  # type: ignore[arg-type]
    monkeypatch.setattr("time.time", lambda: 1000.0)  # force index expired vs fetched_at=1

    read_calls = 0

    def _counting_read(path: Path) -> Any:
        nonlocal read_calls
        if path.name == "index.json":
            read_calls += 1
        return _read_json(path)

    monkeypatch.setattr("unihome.core.spec._read_json", _counting_read)
    for i in range(20):
        urn = await loader.urn_for_model(f"acme.plug.m{i}")
        assert urn == entries[i]["type"]
    assert read_calls == 1


# ---- 4. Runtime slim device_state_payload delta push ------------------------

def test_runtime_device_state_payload_returns_slim_delta() -> None:
    from custom_components.unihome.runtime import UniHomeRuntime
    from unihome.core.bus import PROP
    from unihome.core.hub import Hub

    bus = EventBus()
    router = TransportRouter([], bus)
    hub = Hub(bus, router, validate=False)
    hub.start()
    hub.merge_devices(
        TransportKind.MIIO_LAN,
        [DeviceInfo(did="d1", model="acme.plug.v1", name="Plug", online=True)],
    )
    bus.publish(PROP, PropValue(PropKey("d1", 2, 1), True, source=TransportKind.MIIO_LAN))

    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt._device_overrides = SimpleNamespace(for_device=lambda *_a, **_kw: SimpleNamespace(
        mode="", hidden=False, display=None, rename={}, split=None, split_names=None,
        primary=None, extra={}, exclude=frozenset(), room="", area="", entities=[], entity_order=[],
    ))
    rt.hub = hub
    rt.manager = SimpleNamespace(
        entity_cur_vals=lambda _did, **_kw: {"switch.d1_on": True},
        descs={},
    )
    rt.entities = rt.manager
    rt.pins = {}
    rt.pending_pins = {}
    rt.last_seen = {}
    rt._refreshed = set()
    rt._refreshing = set()
    rt.excluded = set()
    rt.stack = SimpleNamespace(router=router, transports=[])
    rt.hass = SimpleNamespace(states=SimpleNamespace(get=lambda _eid: SimpleNamespace(state="on")))

    try:
        delta = rt.device_state_payload("d1")
        assert delta is not None
        assert delta["did"] == "d1"
        assert delta["online"] is True
        assert delta["entity_vals"] == {"switch.d1_on": True}
        assert "entities" not in delta
        assert "name" not in delta
        assert "model" not in delta
    finally:
        hub.stop()


# ---- 5. MqttBridge O(k) clear & unchanged-device sync skip ------------------

async def test_mqtt_bridge_skips_unchanged_devices_on_sync() -> None:
    bus = EventBus()
    published: list[str] = []

    class _FakeMqtt:
        is_connected = True

        async def publish(self, topic: str, _payload: Any = b"", **_kw: Any) -> bool:
            published.append(topic)
            return True

        def subscribe_handler(self, *_a: Any, **_kw: Any) -> None:
            pass

    hub = DemoHub(bus)
    bridge = MqttBridge(Config(), bus, hub, mqtt=_FakeMqtt())  # type: ignore[arg-type]
    bridge.attach()

    await bridge.sync()
    assert len(published) >= 2
    published.clear()

    # Second sync with zero changes must skip unchanged devices.
    await bridge.sync()
    assert published == []

    # HA online birth invalidates synced signatures -> republishes cleanly.
    from unihome.daemon.mqtt import Message

    bridge._on_ha_status(Message("homeassistant/status", b"online"))
    await asyncio.sleep(0.05)
    assert len(published) >= 2
    await bridge.stop()


# ---- 6. _lan_common bounded concurrent polling ------------------------------

async def test_lan_common_bounded_concurrent_polling() -> None:
    class _ConcurrentLan(BaseLanPlatformTransport):
        def __init__(self, bus: EventBus) -> None:
            super().__init__(bus, instance_id="test:lan", poll_concurrency=4)
            self.active = 0
            self.max_active = 0
            for i in range(4):
                info = DeviceInfo(did=f"d{i}", model="acme.ac.v1", name=f"AC{i}")
                self._devices[info.did] = ManagedLanDevice(info=info)

        async def _poll_device(self, dev: ManagedLanDevice) -> None:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            try:
                await asyncio.sleep(0.03)
            finally:
                self.active -= 1

        async def _write_props(self, dev, items):
            return {}

    tr = _ConcurrentLan(EventBus())
    tr._started = True
    await tr._run_poll_cycle()
    assert tr.max_active == 4


# ---- 7. StackBuilder concurrent startup preserves TransportKind order -------

async def test_stack_build_all_concurrent_preserves_order(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[TransportKind] = []

    class _MiniStack(Stack):
        async def _build_transport(self, kind: TransportKind, *, only_new: bool = False):
            calls.append(kind)
            await asyncio.sleep(0.01)
            return [SimpleNamespace(kind=kind)]

    stack = _MiniStack(options={}, bus=EventBus(), providers=Providers(), parts=StackParts())
    built = await stack._build_all(only_new=False)
    expected_kinds = [k for k in TransportKind if k is not TransportKind.BLE]
    assert [b.kind for b in built] == expected_kinds
    assert len(calls) == len(expected_kinds)


# ---- 8. SgccHub delta statistics publishing ---------------------------------

def test_sgcc_hub_publish_statistics_skips_unchanged_points(tmp_path: Path) -> None:
    from custom_components.unihome.ecosystems.sgcc_hub import SgccHub

    imported: list[list[dict[str, Any]]] = []
    hub = SgccHub(
        hass=SimpleNamespace(),
        runtime=SimpleNamespace(),
        data_dir=tmp_path,
        stats_importer=lambda _hass, _meta, rows: imported.append(rows),
    )
    series = [
        {
            "statistic_id": "unihome:sgcc_123_kwh",
            "name": "SGCC",
            "source": "unihome",
            "mean_type": 0,
            "unit_class": "energy",
            "unit_of_measurement": "kWh",
            "stats": [
                {"start": "2026-12-01T00:00:00+08:00", "state": 1.2, "sum": 1.2},
                {"start": "2026-12-02T00:00:00+08:00", "state": 2.3, "sum": 3.5},
            ],
        }
    ]
    assert hub._publish_statistics(series) == 1
    assert len(imported[0]) == 2
    assert hub._publish_statistics(series) == 0
    assert len(imported) == 1

    series[0]["stats"].append({"start": "2026-12-03T00:00:00+08:00", "state": 1.0, "sum": 4.5})
    assert hub._publish_statistics(series) == 1
    assert len(imported[1]) == 1 and imported[1][0]["sum"] == 4.5


# ---- 9. ESPHome official_active proxy isolation & HaBluetoothSource forward -

async def test_esphome_official_active_isolation_and_proxy_adv_forward() -> None:
    connected_nodes: list[str] = []

    class _FakeCli:
        def __init__(self, spec: EspHomeNodeSpec) -> None:
            connected_nodes.append(spec.node_id)
            self.connected = False

        async def connect(self, *_a: Any, **_kw: Any) -> None:
            self.connected = True

        async def disconnect(self) -> None:
            self.connected = False

    mgr = EspHomeManager(client_factory=_FakeCli, persistent=True)
    mgr.set_specs(
        [
            EspHomeNodeSpec(
                node_id="official_proxy",
                name="official_proxy",
                friendly_name="Official",
                host="10.0.0.10",
                ha_entry_id="e1",
                official_active=True,
            ),
            EspHomeNodeSpec(
                node_id="unihome_proxy",
                name="unihome_proxy",
                friendly_name="UniHome",
                host="10.0.0.11",
                official_active=False,
            ),
        ]
    )
    started = await mgr.start_persistent()
    assert started == ["unihome_proxy"]
    assert "official_proxy" not in connected_nodes
    await mgr.async_close()

    # Verify BleAdapter -> EspHomeProxyPool forwards 0x1828 ads without recursion
    bus = EventBus()
    adapter = BleAdapter(bus)
    state_mod = pytest.importorskip("unihome.transports.esphome_mesh.state")
    store = state_mod.MeshStateStore(None, net_key=NET, app_key=APP)
    dec = mesh.MeshDecoder(NET, APP, own_address=0x0001)
    pool = EspHomeProxyPool(adapter, store, decoder=dec)
    await pool.start()
    try:
        proxy_svc = b"\x00" + dec.network_id
        adv = Advertisement(
            mac="AA:BB:CC:11:22:33",
            rssi=-52,
            service_data={0x1828: proxy_svc},
            source_node="official_proxy",
        )
        adapter.ingest_advertisement(adv)
        assert ("official_proxy", "AA:BB:CC:11:22:33") in pool._candidates
        assert pool.adv_total == 1
    finally:
        await pool.stop()


# ---- 10. ZhongHong v0.1.9 config & protocol checks -------------------------

def test_zhonghong_v019_defaults_and_online_status() -> None:
    cfg = ZhongHongConfig(host="127.0.0.1")
    assert cfg.probe_interval == 3.0
    t = ZhongHongTransport(EventBus(), cfg)
    assert t._readback_delays == (0.7, 2.2)

    # ONLINE_OFF (0x02) and >0x03 decode as False even when bit 0 is set (e.g., 0x05)
    payload = bytes((1, 2, 0x02, 24, 1, 4, 26, 0, 0, 0)) + bytes((1, 3, 0x05, 24, 1, 4, 26, 0, 0, 0))
    frame = zhp.Frame(1, zhp.FN_STATUS, zhp.ST_ALL, 2, payload)
    statuses = frame.statuses()
    assert len(statuses) == 2
    assert statuses[0].on is False
    assert statuses[1].on is False


# ---- 11. Haier uSS v1.4.1 crypto, varint & SAN IP verification --------------

def test_haier_uss_v141_crypto_and_san_ip() -> None:
    pt = b"\x21\x01hello"
    ct = biz_encrypt(7, pt, "0123456789abcdef")
    sn, out = biz_decrypt(ct, "0123456789abcdef")
    assert sn == 7 and out == pt

    bad = bytearray(ct)
    bad[6] ^= 0xFF
    with pytest.raises(HaierProtocolError):
        biz_decrypt(bytes(bad), "0123456789abcdef")

    assert _mqtt_encode_len(0) == b"\x00"
    assert _mqtt_encode_len(127) == b"\x7f"
    assert _mqtt_encode_len(128) == b"\x80\x01"

    class _FakeSsl:
        def getpeercert(self):
            return {"subjectAltName": (("IP Address", "192.168.1.50"),)}

    class _FakeWriter:
        def get_extra_info(self, name: str):
            return _FakeSsl() if name == "ssl_object" else None

    _verify_gateway_peer_hostname(_FakeWriter(), "192.168.1.50")


# ---- 12. Xiaomi Mesh 11B miot_payload_t, 0xCE/0xCF, raw dedup & 0.01W -------

def test_xiaomi_mesh_typed_set_indication_raw_dedup_and_centiwatt_power() -> None:
    val_b, t_b = mesh.encode_miot_typed_value("bool", True)
    assert t_b == mesh.MIOT_TYPE_BOOL and val_b == b"\x01\x00\x00\x00"
    pdu11 = mesh.encode_miot_set(2, 1, val_b, ack=True, tid=5, miot_type=t_b)
    assert len(pdu11) == 11 and pdu11[-2:] == bytes((5, mesh.MIOT_TYPE_BOOL))

    val_f, t_f = mesh.encode_miot_typed_value("float", 23.5)
    assert t_f == mesh.MIOT_TYPE_FLOAT and len(val_f) == 4

    # 0xCE indication decode & automatic 0xCF ACK generation
    seqs = iter(range(100, 120))
    rx = mesh.MeshDecoder(NET, APP, own_address=0x0001, controller_addr=0x0001, next_seq=lambda: next(seqs))
    ind_params = bytes((2, 1)) + b"\x01\x00\x00\x00" + bytes((9, mesh.MIOT_TYPE_BOOL))
    ind_access = mesh.OP_MIOT_INDICATION + ind_params
    tx_pdus, _ = mesh.build_access_pdus(
        net_key=NET, app_key=APP, iv_index=0, seq=10, src=0x0022, dst=0x0001, access=ind_access
    )
    assert len(tx_pdus) == 1

    msgs = rx.ingest_network_pdu(tx_pdus[0])
    assert len(msgs) == 1
    assert msgs[0].kind == "miot_status"
    assert msgs[0].data["indication"] is True
    assert msgs[0].data["miot_type"] == mesh.MIOT_TYPE_BOOL
    acks = rx.pop_pending_segment_acks()
    assert len(acks) == 1

    # Duplicate raw 0x2A PDU hit in _raw_pdu_dedup before AES
    assert rx.ingest_network_pdu(tx_pdus[0]) == []
    assert rx.stats["replayed"] >= 1

    # Automatic 0.01W scaling on centiwatt integer electric-power plug vs 1W switch
    plug_spec = parse_spec(
        {
            "type": "urn:miot-spec-v2:device:outlet:0000A002:zimi-zncz01:1",
            "services": [
                {
                    "iid": 2,
                    "type": "urn:miot-spec-v2:service:switch:0000780C:zimi-zncz01:1",
                    "properties": [
                        {
                            "iid": 1,
                            "type": "urn:miot-spec-v2:property:on:00000006:zimi-zncz01:1",
                            "format": "bool",
                            "access": ["read", "write", "notify"],
                        }
                    ],
                },
                {
                    "iid": 3,
                    "type": "urn:miot-spec-v2:service:power-consumption:0000780E:zimi-zncz01:1",
                    "properties": [
                        {
                            "iid": 6,
                            "type": "urn:miot-spec-v2:property:electric-power:00000066:zimi-zncz01:1",
                            "format": "uint32",
                            "access": ["read", "notify"],
                            "unit": "watt",
                            "value-range": [0, 350000, 1],
                        }
                    ],
                },
            ],
        }
    )
    plug_ents = build_entities(plug_spec, "zimi.plug.zncz01")
    pwr_plug = next(e for e in plug_ents if e.key == "sensor_3_6")
    assert pwr_plug.options.get("value_ratio") == 0.01
    assert pwr_plug.options.get("precision") == 2

    sw_spec = parse_spec(
        {
            "type": "urn:miot-spec-v2:device:switch:0000A003:demo-1:1",
            "services": [
                {
                    "iid": 3,
                    "type": "urn:miot-spec-v2:service:power-consumption:0000780E:demo-1:1",
                    "properties": [
                        {
                            "iid": 6,
                            "type": "urn:miot-spec-v2:property:electric-power:00000066:demo-1:1",
                            "format": "uint32",
                            "access": ["read", "notify"],
                            "unit": "watt",
                            "value-range": [0, 10000, 1],
                        }
                    ],
                }
            ],
        }
    )
    sw_ents = build_entities(sw_spec, "demo.switch.1")
    pwr_sw = next(e for e in sw_ents if e.key == "sensor_3_6")
    assert "value_ratio" not in pwr_sw.options


# ---- 13. Haier digitalModel preload & live schema upgrade (tid=33590 209#) --

async def test_haier_digital_model_preload_and_live_schema_upgrade(tmp_path: Path) -> None:
    from custom_components.unihome.ecosystems.haier_cloud import HaierAccountManager
    from unihome.platforms.haier.profiles import HAIER_PROFILES
    from unihome.platforms.haier.transport import HaierLanConfig, HaierLanTransport

    model = "C1 HD10LZ6CLU1"
    mac = "AA11BB22CC33"
    did = f"haier:{mac}"
    try:
        persisted: list[tuple[str, Any]] = []
        loader = SpecLoader(None)
        cfg = HaierLanConfig(
            host="127.0.0.1",
            mac=mac,
            model=model,
            name="洗衣机",
            protocol="uhome_json",
        )
        tr = HaierLanTransport(
            EventBus(),
            [cfg],
            spec_loader=loader,
            persist=lambda k, v: persisted.append((k, v)),
        )
        # Before start/schema, _prime_spec has not upgraded past the 4-attribute fallback profile
        await tr.start()
        urn = "urn:miot-spec-v2:device:washer:0000A01F:haier-c1-hd10lz6clu1:1"
        initial_spec = loader.cached(urn)
        assert initial_spec is not None
        assert len(initial_spec.services[2].properties) == 4

        raw_washer_attrs = [
            {"name": "onOffStatus", "desc": "电源开关", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "true", "desc": "开"}, {"data": "false", "desc": "关"}]}},
            {"name": "lockStatus", "desc": "童锁", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "true", "desc": "开"}, {"data": "false", "desc": "关"}]}},
            {"name": "remainTimeMM", "desc": "剩余时间", "readable": True, "writable": False, "valueRange": {"type": "STEP", "dataStep": {"minValue": 0, "maxValue": 300, "step": 1, "unit": "min"}}},
            {"name": "laundryCycleStage", "desc": "洗涤阶段", "readable": True, "writable": False, "valueRange": {"type": "LIST", "dataList": [{"data": "0", "desc": "待机"}, {"data": "1", "desc": "洗涤"}]}},
            {"name": "temp", "desc": "洗涤温度", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "20", "desc": "20°C"}, {"data": "40", "desc": "40°C"}]}},
            {"name": "speed", "desc": "脱水转速", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "800", "desc": "800"}, {"data": "1200", "desc": "1200"}]}},
            {"name": "rinseTimes", "desc": "漂洗次数", "readable": True, "writable": True, "valueRange": {"type": "STEP", "dataStep": {"minValue": 1, "maxValue": 5, "step": 1}}},
            {"name": "autoDisinfectant", "desc": "自动消毒液", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "true", "desc": "开"}, {"data": "false", "desc": "关"}]}},
        ]
        tr._on_cloud_schema(mac, raw_washer_attrs)
        tr._on_cloud_attrs(mac, {"onOffStatus": "true", "remainTimeMM": "42", "laundryCycleStage": "1"})

        upgraded_spec = loader.cached(urn)
        assert upgraded_spec is not None
        assert len(upgraded_spec.services[2].properties) >= 8
        dm_events = [v for k, v in persisted if k == "haier_digital_model"]
        assert dm_events and dm_events[-1]["schema_changed"] is True
        assert dm_events[-1]["did"] == did
        await tr.stop()

        # Verify HaierAccountManager.async_preload_profiles() exists and loads persisted _digital_models
        HAIER_PROFILES.pop(model, None)
        storage_file = tmp_path / "unihome_haier.json"
        store_data: dict[str, Any] = {
            "_digital_models": {model: {"title": "洗衣机", "attrs": raw_washer_attrs}}
        }
        storage_file.write_text(json.dumps(store_data), encoding="utf-8")

        class _FakeStore:
            def __init__(self, *_a: Any, **_kw: Any) -> None:
                pass

            async def async_load(self) -> Any:
                return json.loads(storage_file.read_text(encoding="utf-8"))

            async def async_save(self, payload: Any) -> None:
                storage_file.write_text(json.dumps(payload), encoding="utf-8")

        fake_hass = SimpleNamespace(data={}, config=SimpleNamespace(config_dir=str(tmp_path)))
        fake_entry = SimpleNamespace(entry_id="e1", options={"haier": {"devices": []}})
        mgr = HaierAccountManager.__new__(HaierAccountManager)
        mgr.hass = fake_hass
        mgr.entry = fake_entry
        mgr._store = _FakeStore()
        mgr._loaded = False
        mgr._creds = None
        mgr._locks = {}

        count = await mgr.async_preload_profiles()
        assert count == 1
        assert model in HAIER_PROFILES
        assert len(HAIER_PROFILES[model].attrs) >= 8
    finally:
        HAIER_PROFILES.pop(model, None)
