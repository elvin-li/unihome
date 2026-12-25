"""End-to-end tests for Wave-5 Rust sinking & cross-module structural consolidation:

* Wave A: Tokio-native ``LINK-01`` stream (TCP & Unix, HMAC-SHA256 frame auth, auto PING/PONG RTT,
  and in-Rust ``FT_PROPS`` unchanged-state suppression with ``siid == 0`` pass-through & write invalidation).
* Wave B: Rust-compiled ``miio2miot`` engine + ``unihome_miio2miot.json`` & UI ``customizes`` ``miio_specs``
  hot-overrides + Issue #133 ``xjx.toilet.relax`` built-in ``flush-on`` (``action.2.101``).
* Wave C: ``NativeMqttSessionState`` packet-id/QoS2 state machine + single-pass Rust ``zigbee_lumi``
  report/heartbeat parser & ``NativeZigbeeTelemetryGate`` diagnostic deadband gating.
* Wave D: Single-pass zero-alloc Rust ``classify_and_tally_device_py`` panel device classifier & group tally.
* Wave E: Pure-Rust zero-transcode MPEG-TS (H.264/AAC) -> ``+faststart`` ISO-BMFF ``.mp4`` remuxer in
  ``VideoClipArchive`` without spawning ``ffmpeg``.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from custom_components.unihome import runtime as rt_mod
from custom_components.unihome.core import display as disp_mod, stack_adapter as sa
from custom_components.unihome.video import archive as arc_mod
from unihome.core.bus import EVENT, PROP, EventBus
from unihome.core.customizes import miio2miot as m2m, spec_patch, store as cust_store
from unihome.core.native import get_native_core
from unihome.core.types import DeviceInfo, PropValue
from unihome.net.io_hub import async_close_io_hub, get_io_hub
from unihome.net.mqtt import MqttSession
from unihome.transports.gateway_root.converters import catalog as xg3_cat
from unihome.transports.gateway_root.mqtt_bridge import GatewayRootConfig, MqttBridge
from unihome.transports.xiaomihub.link import codec as C
from unihome.transports.xiaomihub.link.client import (
    FEATURE_FRAME_AUTH,
    MAC_DIR_C2S,
    MAC_DIR_S2C,
    Endpoint,
    LinkClient,
    client_proof,
    derive_session_mac_keys,
    server_proof,
    unwrap_auth_frame,
    wrap_auth_frame,
)


def _build_synthetic_ts_segment(*, keyframe: bool = True, pts_90k: int = 90_000) -> bytes:
    """Construct a valid 188-byte MPEG-TS segment with PAT, PMT (H.264 + AAC), and PES packets."""
    packets: list[bytes] = []

    def _crc32_mpeg2(data: bytes) -> int:
        crc = 0xFFFFFFFF
        for b in data:
            crc ^= b << 24
            for _ in range(8):
                crc = ((crc << 1) ^ 0x04C11DB7) & 0xFFFFFFFF if (crc & 0x80000000) else ((crc << 1) & 0xFFFFFFFF)
        return crc

    def _ts_pkt(pid: int, payload: bytes, *, pusi: bool = True, cc: int = 0) -> bytes:
        b1 = (0x40 if pusi else 0x00) | ((pid >> 8) & 0x1F)
        b2 = pid & 0xFF
        if len(payload) <= 184:
            stuff_len = 184 - len(payload)
            if stuff_len == 0:
                return bytes([0x47, b1, b2, 0x10 | (cc & 0x0F)]) + payload
            if stuff_len == 1:
                return bytes([0x47, b1, b2, 0x30 | (cc & 0x0F), 0x00]) + payload
            af = bytes([stuff_len - 1, 0x00]) + (b"\xFF" * (stuff_len - 2))
            return bytes([0x47, b1, b2, 0x30 | (cc & 0x0F)]) + af + payload
        raise AssertionError("payload > 184")

    # PAT: program 1 -> PMT PID 0x0100
    pat_sec = bytes([0x00, 0xB0, 0x0D, 0x00, 0x01, 0xC1, 0x00, 0x00, 0x00, 0x01, 0xE1, 0x00])
    pat_crc = _crc32_mpeg2(pat_sec).to_bytes(4, "big")
    packets.append(_ts_pkt(0x0000, b"\x00" + pat_sec + pat_crc))

    # PMT: PCR PID 0x0101, H.264 (0x1B) on 0x0101, ADTS AAC (0x0F) on 0x0102
    pmt_body = bytes([
        0x02, 0xB0, 0x17, 0x00, 0x01, 0xC1, 0x00, 0x00, 0xE1, 0x01, 0xF0, 0x00,
        0x1B, 0xE1, 0x01, 0xF0, 0x00,
        0x0F, 0xE1, 0x02, 0xF0, 0x00,
    ])
    pmt_crc = _crc32_mpeg2(pmt_body).to_bytes(4, "big")
    packets.append(_ts_pkt(0x0100, b"\x00" + pmt_body + pmt_crc))

    def _enc_pts(v: int) -> bytes:
        return bytes([
            0x21 | (((v >> 30) & 0x07) << 1),
            (v >> 22) & 0xFF,
            0x01 | (((v >> 15) & 0x7F) << 1),
            (v >> 7) & 0xFF,
            0x01 | ((v & 0x7F) << 1),
        ])

    # H.264 Annex-B access unit: SPS + PPS + IDR (or non-IDR)
    sps = bytes([0x67, 0x42, 0xC0, 0x1E, 0xD9, 0x00, 0xA0, 0x47, 0xFE, 0x88])
    pps = bytes([0x68, 0xCE, 0x38, 0x80])
    slc = bytes([0x65 if keyframe else 0x41, 0x88, 0x84, 0x21, 0xA0])
    annexb = (
        (b"\x00\x00\x00\x01" + sps + b"\x00\x00\x00\x01" + pps if keyframe else b"")
        + b"\x00\x00\x00\x01"
        + slc
    )
    pes_v = b"\x00\x00\x01\xE0\x00\x00\x80\x80\x05" + _enc_pts(pts_90k) + annexb
    packets.append(_ts_pkt(0x0101, pes_v, pusi=True, cc=0))

    # ADTS AAC-LC 16kHz mono 1-frame packet (7-byte header + 4-byte raw frame = 11 bytes)
    frame_len = 11
    adts = bytes([
        0xFF,
        0xF1,
        (1 << 6) | (8 << 2) | 0,  # profile=AAC-LC(1), freq_idx=8 (16000Hz), chan=1
        (1 << 6) | ((frame_len >> 11) & 0x03),
        (frame_len >> 3) & 0xFF,
        ((frame_len & 0x07) << 5) | 0x1F,
        0xFC,
        0x21,
        0x10,
        0x04,
        0x60,
    ])
    pes_a = b"\x00\x00\x01\xC0\x00\x00\x80\x80\x05" + _enc_pts(pts_90k) + adts
    packets.append(_ts_pkt(0x0102, pes_a, pusi=True, cc=0))
    return b"".join(packets)


@pytest.mark.asyncio
async def test_wave_a_native_tokio_link01_auth_and_prop_diff_dedup() -> None:
    """Verify LinkClient runs over Tokio SmartCoreIoHub with HMAC-SHA256 & in-Rust FT_PROPS dedup."""
    key = b"0123456789abcdef0123456789abcdef"
    pushes: list[tuple[int, Any]] = []
    rtts: list[float] = []
    server_pushes_done = asyncio.Event()

    async def _server(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            ft, _, hello = await C.read_frame(reader)
            assert ft == C.HELLO
            cnonce = hello[2]
            snonce = b"fedcba9876543210"
            sproof = server_proof(key, cnonce, snonce, features=FEATURE_FRAME_AUTH)
            writer.write(
                C.encode_frame(C.WELCOME, 0, [C.VERSION, "xhub-rust-test", snonce, True, sproof, FEATURE_FRAME_AUTH])
            )
            await writer.drain()
            ft2, _, auth = await C.read_frame(reader)
            assert ft2 == C.AUTH
            assert auth[0] == client_proof(key, cnonce, snonce, features=FEATURE_FRAME_AUTH)
            writer.write(C.encode_frame(C.READY, 0, [FEATURE_FRAME_AUTH]))
            await writer.drain()

            c2s_key, s2c_key = derive_session_mac_keys(key, cnonce, snonce)
            rx_seq = 0
            tx_seq = 0

            async def _send_auth(ftype: int, seq: int, body: Any) -> None:
                nonlocal tx_seq
                tx_seq += 1
                raw = C.encode_frame(ftype, seq, body)
                _, pos = C.dec_uvarint(raw, 0)
                writer.write(wrap_auth_frame(s2c_key, MAC_DIR_S2C, tx_seq, raw[pos:]))
                await writer.drain()

            # Read FT_SUB request
            raw_len_buf = await reader.read(4096)
            plen, pos = C.dec_uvarint(raw_len_buf, 0)
            payload = raw_len_buf[pos : pos + plen]
            rx_seq, inner = unwrap_auth_frame(c2s_key, MAC_DIR_C2S, rx_seq, payload)
            r_ft, r_seq, _ = C.decode_frame_inner(inner)
            assert r_ft == C.SUB
            await _send_auth(C.RESULT, r_seq, {"bridge_online": True, "devices": [], "props": []})

            # Wait briefly so client enables link_set_prop_diff(True)
            await asyncio.sleep(0.03)
            # Push duplicate FT_PROPS (siid=2, piid=1 == True twice) + siid=0 BLE event twice
            await _send_auth(C.PROPS, 0, [[1, 2, 1, True], [1, 0, 0x1001, b"\x01"]])
            await _send_auth(C.PROPS, 0, [[1, 2, 1, True], [1, 0, 0x1001, b"\x01"]])
            # After invalidation test, wait for second request
            raw2 = await reader.read(4096)
            if raw2:
                plen2, pos2 = C.dec_uvarint(raw2, 0)
                rx_seq, inner2 = unwrap_auth_frame(c2s_key, MAC_DIR_C2S, rx_seq, raw2[pos2 : pos2 + plen2])
                r_ft2, r_seq2, _ = C.decode_frame_inner(inner2)
                if r_ft2 == C.PING:
                    await _send_auth(C.PONG, r_seq2, None)
            await _send_auth(C.PROPS, 0, [[1, 2, 1, True]])
            server_pushes_done.set()
            await asyncio.sleep(0.1)
        finally:
            writer.close()

    srv = await asyncio.start_server(_server, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    try:
        client = LinkClient(
            Endpoint("tcp", "127.0.0.1", port),
            key=key,
            connect_timeout=2.0,
            keepalive=10.0,
            on_push=lambda ft, body: pushes.append((ft, body)),
            on_ping=lambda ms: rtts.append(ms),
        )
        await client.connect()
        try:
            assert client._native_cid is not None, "LinkClient must use native Tokio io_hub"
            assert client.authenticated is True and client.frame_auth is True
            assert client.server_name == "xhub-rust-test"
            snap = await client.request(C.SUB, None, 2.0)
            assert snap["bridge_online"] is True
            client.set_prop_diff(True)
            await asyncio.sleep(0.08)

            # First FT_PROPS had [1,2,1,True] + [1,0,0x1001,...]; second had unchanged [1,2,1,True]
            # (suppressed in Rust!) while [1,0,0x1001,...] (siid==0) passed through!
            flat_props = [rec for ft, body in pushes if ft == C.PROPS for rec in body]
            assert sum(1 for r in flat_props if r[1] == 2 and r[2] == 1) == 1
            assert sum(1 for r in flat_props if r[1] == 0) == 2

            # Invalidate (dev_ref=1, siid=2, piid=1) and verify readback passes through again
            client.invalidate_prop(2, 1, dev_ref=1)
            rtt_ms = await client.ping(2.0)
            assert rtt_ms >= 0.0
            await asyncio.wait_for(server_pushes_done.wait(), timeout=2.0)
            await asyncio.sleep(0.05)
            flat_after = [rec for ft, body in pushes if ft == C.PROPS for rec in body]
            assert sum(1 for r in flat_after if r[1] == 2 and r[2] == 1) == 2
            hub = get_io_hub()
            assert hub is not None and hub.metrics()["state_dropped_dedup"] >= 1
        finally:
            await client.close()
    finally:
        srv.close()
        await srv.wait_closed()
        await async_close_io_hub()


def test_wave_b_miio2miot_rust_engine_and_issue_133_hot_overrides(tmp_path: Path) -> None:
    """Verify compiled Rust miio2miot, Issue #133 xjx.toilet.relax, and file/UI hot-overrides."""
    m2m.clear_overlays()
    try:
        # 1. Built-in Issue #133 spec patch for xjx.toilet.relax (action 2.101 flush-on)
        patches = spec_patch.load_patches(lazy_shipped=True)
        patched_spec = patches.apply({
            "type": "urn:miot-spec-v2:device:toilet:0000A02E:xjx-relax:1",
            "services": [{"iid": 2, "type": "urn:miot-spec-v2:service:toilet:00007877:xjx-relax:1", "properties": []}],
        })
        actions_s2 = patched_spec["services"][0].get("actions") or []
        assert any(a.get("iid") == 101 and "flush-on" in a.get("type", "") for a in actions_s2)

        # 2. Shipped Rust miio2miot rules & actions for xjx.toilet.relax
        relax = m2m.for_model("xjx.toilet.relax")
        assert relax is not None
        assert relax.actions[(2, 101)].encode([]) == ("flush_on", [])
        assert relax.rules[(3, 1)].encode(True) == ("work_seatheat", [1])

        # 3. Local file hot-override (<HA config>/unihome_miio2miot.json) with MulRound template
        ov_path = tmp_path / "unihome_miio2miot.json"
        ov_path.write_text(
            json.dumps({
                "models": {
                    "xjx.toilet.relax": {
                        "miio_specs": {
                            "prop.2.99": {
                                "prop": "custom_level",
                                "setter": "set_custom_level",
                                "set_template": "{{ [round(value * 2.5)] }}",
                            },
                            "action.2.102": {"setter": "custom_clean", "set_template": "{{ [1] }}"},
                        }
                    }
                }
            }),
            encoding="utf-8",
        )
        loader = SimpleNamespace(patch_paths=(), miio2miot_paths=(str(ov_path),), set_patches=lambda _p: None)
        sa.reload_spec_patches(loader)

        relax_ov = m2m.for_model("xjx.toilet.relax")
        assert relax_ov is not None
        assert (2, 101) in relax_ov.actions  # inherited from shipped .rodata!
        assert relax_ov.rules[(2, 99)].encode(4) == ("set_custom_level", [10])
        assert relax_ov.actions[(2, 102)].encode([]) == ("custom_clean", [1])

        # 4. UI customizes miio_specs override wins on top of file & .rodata
        cust_store.set_user_customizes({
            "xjx.toilet.relax": {
                "miio_specs": {
                    "action.2.102": {"setter": "ui_override_clean", "set_template": "{{ [2] }}"}
                }
            }
        })
        relax_ui = m2m.for_model("xjx.toilet.relax")
        assert relax_ui is not None
        assert relax_ui.actions[(2, 102)].encode([]) == ("ui_override_clean", [2])
    finally:
        cust_store.set_user_customizes({})
        m2m.clear_overlays()


def test_wave_c_mqtt_state_and_zigbee_lumi_rust_pipeline() -> None:
    """Verify NativeMqttSessionState, zero-regex Lumi key codec, single-pass Zigbee parser & deadband gate."""
    # 1. NativeMqttSessionState in MqttSession
    sess = MqttSession("cid-wave5")
    assert sess._native_state is not None
    p1 = sess.next_pid()
    p2 = sess.next_pid()
    assert p1 == 1 and p2 == 2

    # 2. Lumi resource addressing round-trip
    lk = xg3_cat.lumi_key("4.1.85")
    assert lk == (0x10000 + 4 * 256 + 1, 85)
    assert xg3_cat.lumi_res_name(*lk) == "4.1.85"
    assert xg3_cat.lumi_key("9.999.1") is None

    # 3. Single-pass Rust Zigbee heartbeat & report handling + diagnostic numeric deadband gate
    bus = EventBus()
    emitted_props: list[PropValue] = []
    emitted_events: list[Any] = []
    bus.subscribe(PROP, emitted_props.append)
    bus.subscribe(EVENT, emitted_events.append)

    fake_client = SimpleNamespace(
        on_message=lambda _cb: None,
        on_close=lambda _cb: None,
        connect=AsyncMock(),
        disconnect=AsyncMock(),
        subscribe=AsyncMock(),
        publish=AsyncMock(),
    )
    dev = DeviceInfo(
        did="lumi.158d0001234567",
        model="lumi.sensor_motion.aq2",
        urn="urn:miot-spec-v2:device:motion-sensor:0000A014:lumi-aq2:1",
    )
    plug_dev = DeviceInfo(
        did="lumi.158d0009999999",
        model="lumi.plug",
        urn="urn:miot-spec-v2:device:outlet:0000A002:lumi-v1:1",
    )
    bridge = MqttBridge(bus, fake_client, GatewayRootConfig(devices=[dev, plug_dev]))
    now_s = [100.0]
    bridge.clock = lambda: now_s[0]

    hb1 = json.dumps({
        "cmd": "heartbeat",
        "params": [{
            "did": "lumi.158d0009999999",
            "res_list": [
                {"res_name": "8.0.2006", "value": 28.0},
            ],
        }],
    }).encode("utf-8")
    hb2_minor = json.dumps({
        "cmd": "heartbeat",
        "params": [{
            "did": "lumi.158d0009999999",
            "res_list": [
                {"res_name": "8.0.2006", "value": 28.5},  # |28.5-28.0| <= 1.0 deadband -> suppressed on bus
            ],
        }],
    }).encode("utf-8")

    bridge._handle_zigbee(hb1)
    cnt_after_first = len(emitted_props)
    assert cnt_after_first >= 1

    now_s[0] = 105.0
    bridge._handle_zigbee(hb2_minor)
    # Cache updated to 28.5, but bus was NOT spammed with minor chip_temperature jitter!
    temp_key = xg3_cat.lumi_key("8.0.2006")
    assert temp_key is not None
    assert bridge.cache[(plug_dev.did, temp_key[0], temp_key[1])].value == 28.5
    assert len(emitted_props) == cnt_after_first

    # Real motion report passes immediately and triggers MIoT motion prop + event
    rep = json.dumps({
        "cmd": "report",
        "did": "lumi.158d0001234567",
        "params": [{"res_name": "3.1.85", "value": 1}],
    }).encode("utf-8")
    bridge._handle_zigbee(rep)
    assert any(p.key.siid == 2 and p.key.piid == 1 and p.value is True for p in emitted_props)
    assert any(e.siid == 2 and e.eiid == 1 for e in emitted_events)


def test_wave_d_rust_panel_classifier_and_tally_parity() -> None:
    """Verify classify_and_tally_device_py matches Python category & group tally 100%."""
    samples = [
        ("xiaomi.router.rd08", "", [{"platform": "sensor", "entity_category": "diagnostic"}]),
        ("chuangmi.camera.051a01", "", [{"platform": "switch", "entity_category": "config"}, {"platform": "camera", "primary": True}]),
        ("yeelink.bhf_light.v5", "", [{"platform": "light", "primary": True}, {"platform": "fan"}]),
        ("lumi.plug.mmeu01", "", [{"platform": "switch", "device_class": "outlet", "primary": True}, {"platform": "sensor"}]),
        ("linp.sensor_occupy.hb01", "", [{"platform": "binary_sensor", "primary": True}, {"platform": "number", "entity_category": "config"}]),
        ("viomi.dishwasher.v01", "", [{"platform": "switch", "primary": True}, {"platform": "sensor"}]),
    ]
    for model, urn, rows in samples:
        cat_rust, grp_rust = rt_mod.classify_and_tally_device(model, urn, rows)
        cat_py = rt_mod._infer_device_category_py(model, urn, rows)
        grp_py = disp_mod.tally_entity_groups(rows)
        assert cat_rust == cat_py, f"mismatch for {model}: {cat_rust} != {cat_py}"
        assert grp_rust == grp_py, f"group tally mismatch for {model}: {grp_rust} != {grp_py}"


@pytest.mark.asyncio
async def test_wave_e_pure_rust_ts_to_mp4_remux_without_ffmpeg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify VideoClipArchive remuxes multi-segment MPEG-TS into +faststart MP4 with ffmpeg_bin=None."""
    seg0 = _build_synthetic_ts_segment(keyframe=True, pts_90k=90_000)
    seg1 = _build_synthetic_ts_segment(keyframe=False, pts_90k=180_000)

    # Direct native verification
    nc = get_native_core()
    mp4_raw = nc.remux_ts_segments_to_mp4_py([seg0, seg1])
    assert mp4_raw[4:8] == b"ftyp"
    moov_idx = mp4_raw.find(b"moov")
    mdat_idx = mp4_raw.find(b"mdat")
    assert 0 < moov_idx < mdat_idx, "+faststart requires moov before mdat"
    assert b"avcC" in mp4_raw and b"mp4a" in mp4_raw

    # End-to-end VideoClipArchive._download_and_save_clip with ffmpeg_bin=None
    hass = SimpleNamespace(
        async_add_executor_job=lambda fn, *a, **kw: asyncio.sleep(0, result=fn(*a, **kw)),
        config=SimpleNamespace(path=lambda *p: str(tmp_path.joinpath(*p))),
        data={},
    )
    ep = SimpleNamespace(smartcamera_api_base="https://api.io.mi.com", allowed_hosts=("api.io.mi.com",))
    m3u8 = "#EXTM3U\n#EXTINF:1.0,\nhttps://api.io.mi.com/s0.ts\n#EXTINF:1.0,\nhttps://api.io.mi.com/s1.ts\n"
    arc = arc_mod.VideoClipArchive(
        hass,
        SimpleNamespace(
            config=lambda: {"archive": {"storage_dir": str(tmp_path / "clips")}},
            xiaomi=SimpleNamespace(
                _endpoints=lambda: ep,
                async_fetch_cloud_event_m3u8=AsyncMock(return_value=m3u8),
                async_download_cloud_still_by_id=AsyncMock(return_value=None),
            ),
        ),
        SimpleNamespace(),
    )
    monkeypatch.setattr(arc_mod, "_is_allowed_xiaomi_url", lambda *_a, **_kw: True)

    payloads = {"https://api.io.mi.com/s0.ts": seg0, "https://api.io.mi.com/s1.ts": seg1}

    class _Resp:
        def __init__(self, body: bytes) -> None:
            self.status = 200
            self._body = body
            self.content = SimpleNamespace(iter_chunked=self._iter)

        async def _iter(self, _n: int):
            yield self._body

        async def read(self) -> bytes:
            return self._body

        async def __aenter__(self) -> _Resp:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

    res = await arc._download_and_save_clip(
        root=tmp_path / "clips",
        ev={
            "did": "123456789",
            "model": "chuangmi.camera.051a01",
            "file_id": "evt_rust_mp4",
            "create_time_ms": 1_700_000_000_000,
            "duration_s": 2.0,
            "event_type": "Motion",
            "is_over": True,
        },
        name="Porch Cam",
        endpoints=ep,
        ffmpeg_bin=None,
        max_clip_bytes=16 * 1024 * 1024,
        save_thumb=False,
        sess=SimpleNamespace(get=lambda url, **_kw: _Resp(payloads[url])),
    )
    saved_mp4 = Path(res["path"])
    assert saved_mp4.is_file()
    saved_bytes = saved_mp4.read_bytes()
    assert saved_bytes == mp4_raw


def test_zero_hard_split_modules_remain() -> None:
    """Verify legacy _split_loader and _part_ fragments have been consolidated into cohesive modules."""
    repo_root = Path(__file__).resolve().parents[1]
    assert not (repo_root / "unihome" / "_split_loader.py").exists()
    assert not (repo_root / "custom_components" / "unihome" / "_split_loader.py").exists()
    leftovers = [
        p for p in (repo_root / "unihome").rglob("_*_part_*.py")
    ] + [
        p for p in (repo_root / "custom_components" / "unihome").rglob("_*_part_*.py")
        if "_lib" not in p.parts
    ]
    assert leftovers == []


def test_esphome_ble_proxies_payload_includes_3_esp32_and_skips_wifi_strips() -> None:
    from types import SimpleNamespace
    from custom_components.unihome.runtime_domains.panel_status import PanelStatusMixin

    def _mk_node(nid: str, fname: str, host: str, flags: int, rtt: float, mesh_svc: bool = False):
        return SimpleNamespace(
            spec=SimpleNamespace(node_id=nid, name=nid, friendly_name=fname, host=host),
            device_info={"bluetooth_proxy_feature_flags": flags},
            supports_mesh_service=mesh_svc,
            connected=True,
            client=SimpleNamespace(rtt_ms=rtt),
        )

    nodes = {
        "strip_1": _mk_node("strip_1", "3D打印机插线板", "192.168.1.48", 0, 4.2, False),
        "strip_2": _mk_node("strip_2", "客厅插线板", "192.168.1.125", 0, 5.1, False),
        "daikin_1": _mk_node("daikin_1", "大金空气检测仪", "192.168.1.187", 7, 8.3, True),
        "daikin_2": _mk_node("daikin_2", "大金空气检测仪 2", "192.168.1.196", 7, 8.0, True),
        "daikin_3": _mk_node("daikin_3", "大金空气检测仪 3", "192.168.1.40", 7, 7.7, True),
    }

    class _DummyRt(PanelStatusMixin):
        def __init__(self) -> None:
            self._esphome = SimpleNamespace(_nodes=nodes, _client_is_alive=lambda n: bool(n.connected))
            self.mesh_pool = SimpleNamespace(
                proxies={
                    "daikin_3": {
                        "proxy_id": "daikin_3",
                        "node_id": "daikin_3",
                        "name": "daikin_3",
                        "host": "192.168.1.40",
                        "connected": True,
                        "rtt_ms": 7.7,
                        "role": "primary",
                        "assigned_devices": 15,
                        "supports_adv_tx": True,
                    },
                    "daikin_2": {
                        "proxy_id": "daikin_2",
                        "node_id": "daikin_2",
                        "name": "daikin_2",
                        "host": "192.168.1.196",
                        "connected": True,
                        "rtt_ms": 8.0,
                        "role": "secondary",
                        "assigned_devices": 10,
                        "supports_adv_tx": True,
                    },
                    "daikin_1": {
                        "proxy_id": "daikin_1",
                        "node_id": "daikin_1",
                        "name": "daikin_1",
                        "host": "192.168.1.187",
                        "connected": True,
                        "rtt_ms": 8.3,
                        "role": "follower",
                        "assigned_devices": 8,
                        "supports_adv_tx": True,
                    },
                }
            )
            self.stack = SimpleNamespace(transports=[])

        def is_esphome_enabled(self) -> bool:
            return True

    rows = _DummyRt().esphome_ble_proxies_payload()
    assert [r["name"] for r in rows] == ["大金空气检测仪 3", "大金空气检测仪 2", "大金空气检测仪"]
    assert [r["role"] for r in rows] == ["primary", "secondary", "follower"]
    assert [r["host"] for r in rows] == ["192.168.1.40", "192.168.1.196", "192.168.1.187"]
    assert rows[0]["rtt_ms"] == 7.7
