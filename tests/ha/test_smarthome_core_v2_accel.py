"""Unit and integration tests for smarthome-core v2 audit hardening and Stage 1-3 accelerators."""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import struct
from pathlib import Path
from typing import Any

import pytest

from unihome.ble import mibeacon
from unihome.ble.adapter import BleAdapter, BleKeyInfo, CachedKeyProvider
from unihome.core import bus as B
from unihome.core.bus import EventBus
from unihome.core.native import get_native_core
from unihome.core.types import DeviceInfo, PropKey, PropValue, TransportKind
from unihome.net.mqtt import (
    MqttSession,
    build_publish,
)
from unihome.router import RouterConfig, TransportRouter
from unihome.transports.base import Transport, TransportHealth
from unihome.transports.central_mips import protocol as mips_proto
from unihome.transports.central_mips.transport import CentralMipsConfig, CentralMipsTransport
from unihome.transports.esphome_mesh.api import NoiseNNpsk0Handshake
from unihome.transports.gateway_root.mqtt_bridge import GatewayRootConfig, GatewayRootTransport

ROOT = Path(__file__).resolve().parents[2]


def test_native_core_v2_rev_exports_and_no_tokio() -> None:
    native = get_native_core()
    cargo_toml = (ROOT / "rust" / "unihome_core" / "Cargo.toml").read_text(encoding="utf-8")
    m = re.search(r'smarthome-core\.git",\s*rev\s*=\s*"([0-9a-f]{12,40})"', cargo_toml)
    assert m is not None, "could not find smarthome-core rev in Cargo.toml"
    assert str(native.SMARTHOME_CORE_REV).startswith(m.group(1)[:12])
    for sym in (
        "EsphomeStreamCodec",
        "TelemetryGate",
        "NativeCompiledFilter",
        "NativeCircuitBreaker",
        "LinkRawFrameDecoder",
        "atomic_write_if_changed",
        "classify_mesh_power_source",
        "should_suppress_jitter",
        "scrub_log_line",
        "mask_ip",
        "mask_middle",
        "parse_version_key",
        "parse_zh_int",
        "replace_zh_numerals",
        "parse_miot_bool_str",
        "coerce_miot_number",
        "decode_mibeacon_eid",
        "backoff_capped_doubling",
        "backoff_extended_delay",
        "backoff_stable_after",
        "echonet_encode_frame",
        "echonet_decode_frame",
        "echonet_parse_instance_list",
        "taiseia_make_pdu",
        "taiseia_parse_pdu_hex",
        "taiseia_parse_all_states",
        "daikin_parse_response",
        "json_dumps_compact_opt",
        "json_dumps_bytes_opt",
        "json_loads_any",
        "json_loads_object_opt",
        "link_encode_auth_frame",
        "MqttStreamDecoder",
        "PropDiffCache",
        "RouteLatencyTable",
        "HciTapDecoder",
        "MeshPduCodec",
        "LinkFrameDecoder",
        "link_encode_frame",
        "parse_ble_ad_ltv",
        "parse_hci_le_adv_reports",
        "mips_pack",
        "mips_unpack",
        "OmniSwitchboard",
        "OmniStateEngine",
        "CompiledEntityFilter",
        "NativePathStats",
        "NativeEventGate",
        "curator_assign_clusters_py",
        "sanitize_ha_attrs_py",
        "parse_miot_urn_py",
        "has_cloud_wifi_evidence",
        "sanitize_cloud_local_ip",
        "midea_crc8",
        "midea_uart_checksum",
        "midea_build_uart_frame",
        "midea_validate_uart_frame",
        "tariff_tier_slice_cost",
        "tariff_day_cost_parts",
        "tariff_solve_peak_valley_lsq",
        "rule_eval_cmp_py",
        "rule_in_window_py",
        "rule_find_cycle_py",
        "fast_clean_fillers_py",
        "fast_parse_intent_py",
        "SmartCoreIoHub",
        "BatchStaggerQueue",
        "LanDiscoveryEngine",
        "MdnsAdvertiser",
        "HapBridgeServer",
        "MatterBridgeServer",
        "GeminiEngine",
    ):
        assert hasattr(native, sym), f"missing native export {sym}"

    assert set(native.CORE_BUILD_INFO["smartcore_modules"]) == {"omni", "hap", "matter", "gemini"}
    sb = native.OmniSwitchboard(1500)
    assert sb.is_runtime_running() is False
    sb.shutdown()
    assert sb.is_runtime_running() is False


def test_esphome_stream_codec_plaintext_and_noise() -> None:
    native = get_native_core()

    # Plaintext partial reads, coalesced frames, and >=4096 GIL-release path
    enc = native.EsphomeStreamCodec(False)
    dec = native.EsphomeStreamCodec(False)
    assert not dec.is_noise()
    assert dec.is_ready()

    big_payload = b"X" * 5000
    wire = enc.encode_frame(1, b"hello") + enc.encode_frame(93, big_payload) + enc.encode_frame(7, b"")
    out: list[tuple[int, bytes]] = []
    for i in range(0, len(wire), 7):
        out.extend(dec.feed_bytes(wire[i : i + 7]))
    assert out == [(1, b"hello"), (93, big_payload), (7, b"")]

    with pytest.raises(ValueError):
        native.EsphomeStreamCodec(False).feed_bytes(b"\x01\x00\x01")

    # Noise NNpsk0 handshake + trailing coalesced frame + tamper rejection
    psk = os.urandom(32)
    psk_b64 = base64.b64encode(psk).decode("ascii")
    client = native.EsphomeStreamCodec(True)
    assert client.is_noise()
    assert not client.is_ready()
    init = client.start_handshake(psk_b64)
    assert init[:3] == b"\x01\x00\x00"
    msg1_len = struct.unpack(">H", init[4:6])[0]
    assert init[6] == 0x00
    hs = NoiseNNpsk0Handshake(psk, initiator=False)
    hs.read_message_1(init[7 : 6 + msg1_len])
    msg2, srv_enc, srv_dec = hs.write_message_2(b"")

    srv_hello = b"\x01srv\x00"
    hs_resp = (
        bytes((0x01, 0, len(srv_hello)))
        + srv_hello
        + bytes((0x01, 0, 1 + len(msg2)))
        + b"\x00"
        + msg2
    )

    def _srv_frame(mtype: int, payload: bytes) -> bytes:
        ct = srv_enc.encrypt_with_ad(b"", struct.pack(">HH", mtype, len(payload)) + payload)
        return bytes((0x01, (len(ct) >> 8) & 0xFF, len(ct) & 0xFF)) + ct

    coalesced = hs_resp + _srv_frame(2, b"ok") + _srv_frame(93, big_payload)
    # Feed byte-by-byte up to last byte of coalesced
    assert client.complete_handshake(coalesced[:4]) is False
    assert client.complete_handshake(coalesced[4:]) is True
    assert client.is_ready()
    assert client.feed_bytes(b"") == [(2, b"ok"), (93, big_payload)]

    tx_wire = client.encode_frame(1, b"ping")
    tlen = struct.unpack(">H", tx_wire[1:3])[0]
    pt = srv_dec.decrypt_with_ad(b"", tx_wire[3 : 3 + tlen])
    mt, ml = struct.unpack_from(">HH", pt, 0)
    assert (mt, pt[4 : 4 + ml]) == (1, b"ping")

    bad = bytearray(_srv_frame(7, b"tamper"))
    bad[-1] ^= 0xFF
    with pytest.raises(ValueError):
        client.feed_bytes(bytes(bad))


def test_mqtt_stream_decoder_v311_and_v5() -> None:
    native = get_native_core()
    dec4 = native.MqttStreamDecoder(1024 * 1024)

    big_payload = b"M" * 5000
    connack = b"\x20\x02\x00\x00"
    pub0 = build_publish("a/b", b"hello", qos=0, version=4)
    pub1 = build_publish("c/d", big_payload, qos=1, packet_id=42, version=4)
    puback = b"\x40\x02\x00\x2a"
    suback = b"\x90\x03\x00\x09\x00"
    pingresp = b"\xd0\x00"
    disconnect = b"\xe0\x00"
    stream4 = connack + pub0 + pub1 + puback + suback + pingresp + disconnect

    got4: list[tuple[Any, ...]] = []
    for i in range(0, len(stream4), 3):
        got4.extend(dec4.feed_bytes(stream4[i : i + 3], 4))
    assert len(got4) == 7
    assert got4[0][0] == 2 and got4[0][5] == b"\x00\x00"
    assert got4[1][:5] == (3, 0, "a/b", None, b"hello")
    assert got4[2][:5] == (3, 2, "c/d", 42, big_payload)
    assert got4[3][:4] == (4, 0, None, 42)
    assert got4[4][:5] == (9, 0, None, 9, b"\x00")
    assert got4[5][0] == 13
    assert got4[6][0] == 14

    # MQTT 5.0 PUBLISH with non-empty properties block (2-byte User Property or 1-byte Payload Format Indicator)
    dec5 = native.MqttStreamDecoder(1024 * 1024)
    topic = b"m5/t"
    props5 = b"\x01\x01"  # Payload Format Indicator = 1
    body5 = struct.pack(">H", len(topic)) + topic + struct.pack(">H", 99) + bytes([len(props5)]) + props5 + b"v5body"
    pkt5 = bytes([0x32, len(body5)]) + body5
    got5 = dec5.feed_bytes(pkt5, 5)
    assert len(got5) == 1
    assert got5[0][:5] == (3, 2, "m5/t", 99, b"v5body")

    # Max packet enforcement
    small_dec = native.MqttStreamDecoder(16)
    with pytest.raises(ValueError):
        small_dec.feed_bytes(build_publish("t", b"0" * 32, qos=0, version=4), 4)


async def test_mqtt_session_loopback_with_stream_decoder() -> None:
    received: list[tuple[str, bytes, int, int | None]] = []

    async def broker(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        # Read CONNECT
        await reader.readexactly(2)
        # Drain remaining CONNECT bytes
        await reader.read(256)
        writer.write(b"\x20\x03\x00\x00\x00")  # MQTT 5 CONNACK with empty props
        await writer.drain()
        # Push coalesced QoS 0 + QoS 1 PUBLISH frames
        p0 = build_publish("local/a", b'{"v":1}', qos=0, version=5)
        p1 = build_publish("local/b", b'{"v":2}', qos=1, packet_id=17, version=5)
        writer.write(p0 + p1)
        await writer.drain()
        # Expect PUBACK for pid=17
        ack = await reader.readexactly(4)
        assert ack[:2] == b"\x40\x02" and struct.unpack(">H", ack[2:4])[0] == 17
        writer.write(b"\xe0\x00")  # DISCONNECT
        await writer.drain()
        writer.close()

    srv = await asyncio.start_server(broker, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    done = asyncio.Event()
    sess = MqttSession(
        "test-cid",
        version=5,
        keepalive=0,
        on_message=lambda msg: received.append((msg.topic, msg.payload, msg.qos, msg.packet_id)),
        on_close=lambda _exc: done.set(),
    )
    try:
        await sess.open("127.0.0.1", port, timeout=3.0)
        await asyncio.wait_for(done.wait(), timeout=3.0)
        assert received == [
            ("local/a", b'{"v":1}', 0, None),
            ("local/b", b'{"v":2}', 1, 17),
        ]
    finally:
        await sess.close()
        srv.close()
        await srv.wait_closed()


def test_mips_pack_unpack_and_central_protocol_roundtrip() -> None:
    native = get_native_core()
    packed = native.mips_pack(42, b'{"apiLevel":1}', "local/central/rpcReply", "local")
    assert packed[:9] == bytes([4, 0, 0, 0, 0, 42, 0, 0, 0])
    mid, ver, rt, payload = native.mips_unpack(packed)
    assert (mid, ver, rt, payload) == (42, "local", "local/central/rpcReply", b'{"apiLevel":1}')
    assert native.mips_unpack(b'{"plain":true}') is None

    # Central protocol pack_frame / unpack_frame / encode_request / decode_reply parity
    large_json = json.dumps({"big": "Z" * 5000})
    wire = mips_proto.pack_frame(123, large_json, ret_topic="cid/reply", sender="local")
    fr = mips_proto.unpack_frame(wire)
    assert fr is not None
    assert (fr.mid, fr.sender, fr.ret_topic, fr.payload) == (123, "local", "cid/reply", large_json)

    req = mips_proto.encode_request(999, "888", {"did": "1001"})
    fr_req = mips_proto.unpack_frame(req)
    assert fr_req is not None
    assert fr_req.mid == 999 and fr_req.ret_topic == "888/reply" and fr_req.sender == "local"
    assert mips_proto.decode_reply(req) == (999, {"did": "1001"})


async def test_prop_diff_cache_and_transport_wiring() -> None:
    native = get_native_core()
    cache = native.PropDiffCache(128)
    p1 = json.dumps(
        {
            "method": "properties_changed",
            "params": [
                {"did": "1001", "siid": 2, "piid": 1, "value": True},
                {"did": "1001", "siid": 2, "piid": 2, "value": 42},
                {"did": "1001", "siid": 4, "piid": 1, "code": -4004},
            ],
        }
    ).encode("utf-8")
    changed1, seen1 = cache.filter_properties_changed_json(p1)
    assert seen1 == 3 and len(changed1) == 3

    p2 = json.dumps(
        {
            "method": "properties_changed",
            "params": [
                {"did": "1001", "siid": 2, "piid": 1, "value": True},
                {"did": "1001", "siid": 2, "piid": 2, "value": 43},
                {"did": "1001", "siid": 4, "piid": 1, "code": -4004},
            ],
        }
    ).encode("utf-8")
    changed2, seen2 = cache.filter_properties_changed_json(p2)
    assert seen2 == 3 and len(changed2) == 2
    assert [(c[1], c[2], c[3], c[4]) for c in changed2] == [
        (2, 2, "43", 0),
        (4, 1, "null", -4004),
    ]
    assert cache.stats() == (6, 1, 2)

    assert cache.check_and_update("d1", 1, 1, "10") is True
    assert cache.check_and_update("d1", 1, 1, "10") is False
    cache.invalidate_key("d1", 1, 1)
    assert cache.check_and_update("d1", 1, 1, "10") is True
    cache.invalidate_device("d1")
    assert cache.check_and_update("d1", 1, 1, "10") is True
    cache.clear()
    assert cache.stats() == (0, 0, 0)

    # CentralMipsTransport _on_message dedup + _drop invalidation
    bus = EventBus()
    published: list[PropValue] = []
    bus.subscribe(B.PROP, published.append)
    tr = CentralMipsTransport(bus, CentralMipsConfig(client_id="cid1"))
    tr._devices["1001"] = DeviceInfo(did="1001", model="yeelink.light.fake", online=True)
    topic = "cid1/appMsg/notify/iot/1001/property/2.1"
    f_true = mips_proto.pack_frame(0, json.dumps({"did": "1001", "siid": 2, "piid": 1, "value": True}), sender=None)
    f_one = mips_proto.pack_frame(0, json.dumps({"did": "1001", "siid": 2, "piid": 1, "value": 1}), sender=None)
    tr._on_message(topic, f_true)
    tr._on_message(topic, f_true)  # duplicate suppressed
    tr._on_message(topic, f_one)   # int 1 != bool True -> published
    assert len(published) == 2
    assert tr._prop_diff.stats() == (3, 1, 1)
    await tr._drop("reconnect", publish=False)
    tr._on_message(topic, f_one)   # post-reconnect published again
    assert len(published) == 3

    # GatewayRootTransport / MqttBridge properties_changed dedup + set_props invalidation
    class _FakeMqtt:
        def __init__(self) -> None:
            self.handler: Any = None
            self.published: list[tuple[str, bytes]] = []

        def on_message(self, h: Any) -> None:
            self.handler = h

        async def connect(self) -> None:
            return None

        async def subscribe(self, _t: list[str]) -> None:
            return None

        async def publish(self, topic: str, payload: bytes, *, qos: int = 0) -> None:
            self.published.append((topic, payload))

        async def disconnect(self) -> None:
            return None

    gw_bus = EventBus()
    gw_props: list[PropValue] = []
    gw_bus.subscribe(B.PROP, gw_props.append)
    gw_tr = GatewayRootTransport(
        gw_bus,
        GatewayRootConfig(devices=[DeviceInfo(did="dev1", model="m1", online=True)]),
        mqtt_client=_FakeMqtt(),
    )
    gw_tr.bridge.connected = True
    hb = json.dumps(
        {
            "method": "properties_changed",
            "params": [{"did": "dev1", "siid": 2, "piid": 1, "value": 55}],
        }
    ).encode("utf-8")
    gw_tr.bridge._handle_miio(hb, topic="miio/report")
    gw_tr.bridge._handle_miio(hb, topic="miio/report")
    assert len(gw_props) == 1
    gw_tr.bridge._prop_diff.invalidate_key("dev1", 2, 1)
    gw_tr.bridge._handle_miio(hb, topic="miio/report")
    assert len(gw_props) == 2


async def test_route_latency_table_and_router_quantiles() -> None:
    native = get_native_core()
    tbl = native.RouteLatencyTable(64)
    assert tbl.quantiles("lan", "d1", 0) is None
    for i in range(1, 101):
        tbl.record("lan", "d1", 0, i * 1000, i % 4 != 0)
    # Last 64 samples are 37_000..100_000 step 1000
    p50, p95, p99, count, fail_rate = tbl.quantiles("lan", "d1", 0)
    assert count == 64
    assert p50 == 68_000 and p95 == 97_000 and p99 == 100_000
    assert abs(fail_rate - 0.25) < 1e-9
    tbl.clear()
    assert tbl.quantiles("lan", "d1", 0) is None

    # TransportRouter integration
    class _StubTransport(Transport):
        kind = TransportKind.CENTRAL_MIPS

        def __init__(self, bus: EventBus) -> None:
            super().__init__(bus)
            self.health = TransportHealth(kind=self.kind, instance_id="stub", connected=True)

        async def start(self) -> None:
            return None

        async def stop(self) -> None:
            return None

        def can_reach(self, did: str) -> bool:
            return did == "d1"

        async def list_devices(self) -> list[DeviceInfo]:
            return []

        async def get_props(self, keys: Any) -> list[PropValue]:
            return [PropValue(key=k, value=1, code=0, source=self.kind) for k in keys]

        async def set_props(self, values: Any) -> list[PropValue]:
            return list(values)

        async def call_action(self, _call: Any) -> dict[str, Any]:
            return {"code": 0}

    bus = EventBus()
    tr = _StubTransport(bus)
    router = TransportRouter([tr], bus, config=RouterConfig(min_samples=1))
    await router.start()
    try:
        res = await router.get_props([PropKey("d1", 2, 1)])
        assert res[0].value == 1
        q = router.route_quantiles("central_mips", "d1", "read")
        assert q is not None
        assert q[3] == 1 and q[4] == 0.0 and q[0] >= 0.0
    finally:
        await router.stop()


def test_ble_mesh_engine_idempotent_key_and_adapter_unregister() -> None:
    native = get_native_core()
    eng = native.BleMeshEngine(128)
    mac = "A4:C1:38:55:66:77"
    mac_u64 = 0xA4C138556677
    key1 = bytes(range(1, 17))
    key2 = bytes(range(17, 33))

    assert eng.register_mibeacon_key(mac_u64, key1, 8) is True
    f1 = mibeacon.build_frame(
        version=5, product_id=0x055B, frame_cnt=1, ext_cnt=0, mac=mac,
        objects=b"\x04\x10\x02\xe8\x00", bindkey=key1,
    )
    r1 = eng.ingest_mibeacon_fast(1, f1, 0, -60, 1000)
    assert r1 is not None and r1[0] == 1

    # Re-registering identical (mac, key1, 8) must NOT reset replay window or call invalidate_device
    assert eng.register_mibeacon_key(mac_u64, key1, 8) is True
    r1_dup = eng.ingest_mibeacon_fast(2, f1, 0, -58, 1100)
    assert r1_dup is not None and r1_dup[0] == 0

    # Rotating key DOES reset state
    assert eng.register_mibeacon_key(mac_u64, key2, 8) is True
    assert eng.ingest_mibeacon_fast(2, f1, 0, -58, 1200) is None

    # BleAdapter skips redundant register_mibeacon_key and unregisters removed keys
    bus = EventBus()
    prov = CachedKeyProvider([BleKeyInfo(mac=mac, bindkey=key1, did="d1", model="lywsd03mmc")])
    adapter = BleAdapter(bus, prov)
    reg_calls: list[tuple[int, bytes, int]] = []
    unreg_calls: list[int] = []
    orig_reg = adapter._reg_key_fn
    orig_unreg = adapter._unreg_key_fn
    adapter._reg_key_fn = lambda m, k, w: (reg_calls.append((m, bytes(k), w)), orig_reg(m, k, w))[-1]
    adapter._unreg_key_fn = lambda m: (unreg_calls.append(m), orig_unreg(m))[-1]

    adapter._add(BleKeyInfo(mac=mac, bindkey=key1, did="d1", model="lywsd03mmc"))
    adapter._add(BleKeyInfo(mac=mac, bindkey=key1, did="d1", model="lywsd03mmc"))
    assert len(reg_calls) == 1

    # Removing key via _refresh_dev_from_keys(force_key=True) calls unregister_mibeacon_key
    prov.replace([BleKeyInfo(mac=mac, bindkey=None, did="d1", model="lywsd03mmc")])
    dev = adapter._devs[mac]
    adapter._refresh_dev_from_keys(dev, force_key=True)
    assert unreg_calls == [mac_u64]


def test_catalog_engine_stats_block_budget_fields() -> None:
    cat = get_native_core().CatalogEngine()
    cat.clear_cache()
    _ = cat.get_manifest_bytes()
    st = cat.stats()
    for key in (
        "rodata_embedded",
        "total_entries",
        "rodata_bytes",
        "cache_hits",
        "cache_misses",
        "cached_entries",
        "cache_maxsize",
        "cached_bytes",
        "entry_cached_bytes",
        "block_cached_entries",
        "block_cached_bytes",
        "block_allocated_bytes",
        "cache_max_bytes",
        "hit_rate_pct",
    ):
        assert key in st, f"missing catalog stats key {key}"
    assert isinstance(st["entry_cached_bytes"], int) and st["entry_cached_bytes"] >= 0
    assert isinstance(st["block_cached_entries"], int) and st["block_cached_entries"] >= 1
    assert isinstance(st["block_cached_bytes"], int) and st["block_cached_bytes"] > 0
    assert isinstance(st["block_allocated_bytes"], int) and st["block_allocated_bytes"] >= st["block_cached_bytes"]


def test_atomic_write_if_changed_accepts_pathlib_and_mains_radar_separation(tmp_path: Path) -> None:
    native = get_native_core()
    p = tmp_path / "go2rtc_pathlike.yaml"
    assert native.atomic_write_if_changed(p, b"streams:\n", 0o600, False) is True
    assert native.atomic_write_if_changed(p, b"streams:\n", 0o600, False) is False
    assert p.read_bytes() == b"streams:\n"
    assert native.is_mains_occupancy_model("linp.sensor_occupy.es4b") is True
    assert native.is_mains_occupancy_model("linp.sensor_occupy.hb01") is True
    assert native.is_mains_occupancy_model("linp.sensor_occupy.es2") is False
    assert native.is_mains_occupancy_model("linp.sensor_occupy.es5b") is False
