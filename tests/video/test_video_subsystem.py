"""Unit tests for the zero-idle-overhead WebRTC video subsystem."""
from __future__ import annotations



import asyncio
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import hashlib

from custom_components.unihome.camera import UniHomeCamera
from custom_components.unihome.const import DEFAULT_OPTIONS, LIVE_KEYS
from custom_components.unihome.diagnostics import redact
from custom_components.unihome.video import (
    Go2RtcSupervisor,
    UniHomeWebRTCProvider,
    VideoManager,
    async_probe_rtsp,
    build_g2h_busybox_patch_cmd,
    build_xiaomi_p2p_url,
    discover_local_video_candidates,
    generate_x25519_keypair_hex,
    normalize_video_options,
    patch_g2h_camera_binary,
    redact_video_options,
)
from custom_components.unihome.video.g2h import async_fetch_aqara_pro_rtsp_urls, clean_camera_name
from unihome.core.entities import Platform, build_entities
from unihome.core.spec import parse_spec
from unihome.core.types import DeviceInfo
from unihome.transports.cloud import LegacyApi, LegacyAuth, MemoryTokenStore
from unihome.transports.cloud.regions import CloudEndpoints
def _make_synthetic_g2h_elf() -> bytes:
    """Build a minimal 32-bit ARM ELF carrying the G2H task-table & irled_proc signatures."""
    buf = bytearray(b"\x7fELF\x01\x01\x01" + b"\x00" * 8192)
    task_blob = b"gpio_task\x00\x00\x00miio_task\x00\x00\x00aiot_task\x00"
    buf[0x1200 : 0x1200 + len(task_blob)] = task_blob
    # irled_proc prologue + +0x34 tail marker
    ir_off = 0x1800
    buf[ir_off : ir_off + 6] = b"\x13\x48\x38\xb5\x78\x44"
    buf[ir_off + 0x34 : ir_off + 0x34 + 8] = b"\x20\x46\x01\x21\xbd\xe8\x38\x40"
    return bytes(buf)
def test_patch_g2h_camera_binary_idempotent_and_safe():
    raw = _make_synthetic_g2h_elf()
    patched, meta = patch_g2h_camera_binary(raw)
    assert meta["task_offset"] == 0x1200 + len(b"gpio_task\x00\x00\x00")
    assert meta["irled_offset"] == 0x1800
    assert patched[meta["task_offset"] : meta["task_offset"] + 9] == b"rtsp_task"
    assert patched[meta["irled_offset"] : meta["irled_offset"] + 4] == b"\x00\x20\x70\x47"
    assert patched[:4] == b"\x7fELF"

    # Re-patching an already patched RAM image remains valid & idempotent.
    patched2, meta2 = patch_g2h_camera_binary(patched)
    assert patched2 == patched
    assert meta2["task_patched"] is True
    assert meta2["irled_patched"] is True

    # Invalid / non-G2H ELF binaries must be rejected cleanly.
    with pytest.raises(ValueError):
        patch_g2h_camera_binary(b"NOT_AN_ELF" * 600)
def test_build_g2h_busybox_patch_cmd_dd_free():
    cmd = build_g2h_busybox_patch_cmd(0x32B7B0, 0x1754E4, expected_md5="600d0725697d9f89e718e0f14b9405ce")
    assert "dd " not in cmd
    assert "truncate -s 1529060" in cmd
    assert "truncate -s 3323824" in cmd
    assert "600d0725697d9f89e718e0f14b9405ce" in cmd
    with pytest.raises(ValueError):
        build_g2h_busybox_patch_cmd(100, 98)
def test_real_g2h_binary_if_present_matches_228_offsets():
    env_path = os.environ.get("UNIHOME_G2H_TEST_ELF", "").strip()
    scratch_bin = Path(env_path) if env_path else None
    if scratch_bin is None or not scratch_bin.is_file():
        pytest.skip("G2H scratch dump not present")
    patched, meta = patch_g2h_camera_binary(scratch_bin.read_bytes())
    assert meta["task_offset"] == 0x32B7B0
    assert meta["irled_offset"] == 0x1754E4
    assert len(patched) == scratch_bin.stat().st_size
def test_video_options_normalization_and_redaction():
    assert "video" in DEFAULT_OPTIONS
    assert "video" in LIVE_KEYS
    norm = normalize_video_options({
        "enabled": True,
        "idle_ttl_s": 9999,
        "sources": {
            "cam1": {
                "kind": "rtsp",
                "host": "10.0.0.10",
                "port": 554,
                "path": "stream1",
                "username": "admin",
                "password": "super-secret-password",
            }
        },
        "lock_cameras": {"lock_1": "camera.doorbell"},
    })
    assert norm["idle_ttl_s"] == 3600
    assert norm["sources"]["cam1"]["path"] == "/stream1"

    safe = redact_video_options(norm)
    assert "password" not in safe["sources"]["cam1"]
    assert safe["sources"]["cam1"]["has_password"] is True

    diag = redact({"video": norm})
    assert diag["video"]["sources"]["cam1"]["password"] == "**REDACTED**"
def test_cateye_miot_spec_builds_p2p_camera_and_zero_wake_stream():
    spec = parse_spec({
        "type": "urn:miot-spec-v2:device:video-doorbell:0000A03A:loock-v02:1",
        "services": [
            {
                "iid": 2,
                "type": "urn:miot-spec-v2:service:p2p-stream:00007881:loock-v02:1",
                "properties": [
                    {"iid": 1, "type": "urn:miot-spec-v2:property:video-attribute:00000001:loock-v02:1", "format": "string", "access": []},
                    {"iid": 2, "type": "urn:miot-spec-v2:property:audio-attribute:00000002:loock-v02:1", "format": "string", "access": []},
                ],
                "actions": [
                    {"iid": 1, "type": "urn:miot-spec-v2:action:start-p2p-stream:00002839:loock-v02:1", "in": [1]},
                    {"iid": 2, "type": "urn:miot-spec-v2:action:stop-stream:00002822:loock-v02:1", "in": [2]},
                ],
            },
            {
                "iid": 4,
                "type": "urn:miot-spec-v2:service:video-doorbell:0000786B:loock-v02:1",
                "properties": [
                    {"iid": 4, "type": "urn:miot-spec-v2:property:cloud-video-id:00000004:loock-v02:1", "format": "string", "access": ["read", "notify"]},
                ],
            },
        ],
    })
    descs = build_entities(spec)
    cam_descs = [d for d in descs if d.platform == Platform.CAMERA]
    assert len(cam_descs) == 1
    cd = cam_descs[0]
    assert "start_p2p_stream" in cd.actions
    assert "stop_stream" in cd.actions

    # Zero-wake check: stream_source() returns static unihome-xiaomi:// URI with zero RPCs.
    called: list[str] = []
    rt = SimpleNamespace(
        hass=None,
        hub=SimpleNamespace(spec_for=lambda _did: spec),
        video=SimpleNamespace(xiaomi=SimpleNamespace(is_ready=lambda: False)),
        device_info=lambda _info: {"identifiers": {("unihome", _info.did)}},
        async_action=lambda *a, **kw: called.append("action"),
    )
    info = DeviceInfo(did="397000173", model="loock.cateye.v02", name="智能猫眼", urn=str(spec.urn))
    cam = UniHomeCamera(rt, info, cd, False)
    assert cam.use_stream_for_stills is False
    assert cam.is_on is True
    assert cam._supports_native_async_webrtc is True
    uri = asyncio.run(cam.stream_source())
    assert uri == "unihome-xiaomi://397000173"
    assert called == []
def test_x25519_keypair_and_p2p_url_builder():
    pub, priv = generate_x25519_keypair_hex()
    assert len(bytes.fromhex(pub)) == 32
    assert len(bytes.fromhex(priv)) == 32
    url = build_xiaomi_p2p_url(
        host="10.0.0.87",
        did="397000173",
        model="loock.cateye.v02",
        vendor_id=4,
        client_public=pub,
        client_private=priv,
        device_public="abcd",
        sign="ef01",
    )
    assert url.startswith("xiaomi://10.0.0.87?")
    assert "vendor=cs2" in url
    assert "did=397000173" in url
def test_go2rtc_supervisor_zero_idle_and_webrtc_provider():
    hass = SimpleNamespace(data={}, async_create_task=lambda c: asyncio.create_task(c), bus=None)
    sup = Go2RtcSupervisor(hass, idle_ttl_s=60.0, binary_path="")
    assert sup.running is False
    assert sup.status_dict()["idle_hibernated"] is True

    async def _noop(*_a):
        return []

    prov = UniHomeWebRTCProvider(hass, sup, resolve_stream=_noop, on_close=_noop)
    assert prov.domain == "unihome"
    assert prov.async_is_supported("unihome-xiaomi://397000173") is True
    assert prov.async_is_supported("unihome-g2h://10.0.0.76:554/14") is True
    assert prov.async_is_supported("ftp://example.com") is False
def test_legacy_auth_pass_token_refresh():
    async def _run():
        store = MemoryTokenStore({
            "kind": "legacy",
            "user_id": "424242",
            "pass_token": "valid-pass-token",
            "ssecurity": "ZmFrZS1zc2VjdXJpdHktMTY=",
            "service_token": "expired-token",
        })
        auth = LegacyAuth(CloudEndpoints.for_region("cn"), store)
        called_pt: list[tuple[str, str]] = []

        async def fake_pt(uid: str, pt: str) -> bool:
            called_pt.append((uid, pt))
            tok = {
                "kind": "legacy",
                "user_id": uid,
                "c_user_id": "fake-c",
                "ssecurity": "ZmFrZS1zc2VjdXJpdHktMTY=",
                "service_token": "fresh-svc-token",
                "pass_token": pt,
            }
            auth._token = tok
            await store.save(tok)
            return True

        auth._login_with_pass_token = fake_pt  # type: ignore[method-assign]
        api = LegacyApi(auth)

        async def ok_post_to(path, payload, tok, **_kw):
            if tok["service_token"] == "expired-token":
                return 426, None
            return 200, {"code": 0, "result": {"ok": True}}

        api._post_to = ok_post_to  # type: ignore[method-assign]
        res = await api.request_base("/v2/device/miss_get_vendor", {"did": "123"}, plain_headers=True)
        assert res["result"]["ok"] is True
        assert called_pt == [("424242", "valid-pass-token")]
        await auth.close()

    asyncio.run(_run())
def test_discover_local_video_candidates_from_disabled_onvif_and_gateways():
    entries = [
        SimpleNamespace(
            domain="onvif",
            entry_id="onv_1",
            source="user",
            disabled_by="user",
            title="厨房摄像头",
            data={"host": "10.0.0.143"},
        ),
        SimpleNamespace(
            domain="aqara_gateway",
            entry_id="aq_1",
            source="user",
            disabled_by=None,
            title="Camera-Hub-G2HPro-7045",
            data={"host": "10.0.0.33", "model": "lumi.camera.agl001"},
        ),
    ]
    hass = SimpleNamespace(config_entries=SimpleNamespace(async_entries=lambda: entries))
    opts = {
        "gateways": [{"host": "10.0.0.76", "model": "lumi.camera.gwagl02", "name": "主卧G2H", "mac": "54:ef:44:c8:f3:0a"}],
    }
    rows = discover_local_video_candidates(hass, opts, None)
    kinds = {r["kind"]: r for r in rows}
    assert "g2h_ram" in kinds and kinds["g2h_ram"]["host"] == "10.0.0.76"
    assert "aqara_rtsp" in kinds and kinds["aqara_rtsp"]["port"] == 8554
    assert "rtsp" in kinds and kinds["rtsp"]["ha_disabled"] is True
def test_cateye_suppresses_p2p_buttons_and_deduplicates_entity_labels():
    spec = parse_spec({
        "type": "urn:miot-spec-v2:device:video-doorbell:0000A03A:loock-v02:1",
        "services": [
            {
                "iid": 2,
                "type": "urn:miot-spec-v2:service:p2p-stream:00007881:loock-v02:1",
                "description": "P2P视频流",
                "actions": [
                    {"iid": 1, "type": "urn:miot-spec-v2:action:start-p2p-stream:00002839:loock-v02:1", "description": "开始实时视频流", "in": []},
                    {"iid": 2, "type": "urn:miot-spec-v2:action:stop-stream:00002822:loock-v02:1", "description": "停止流", "in": []},
                ],
            },
            {
                "iid": 4,
                "type": "urn:miot-spec-v2:service:video-doorbell:0000786B:loock-v02:1",
                "description": "可视门铃",
                "properties": [
                    {"iid": 1, "type": "urn:miot-spec-v2:property:night-shot:00000057:loock-v02:1", "description": "夜视功能", "format": "uint8", "access": ["read"]},
                    {"iid": 4, "type": "urn:miot-spec-v2:property:cloud-video-id:00000004:loock-v02:1", "format": "string", "access": ["read", "notify"]},
                ],
                "events": [
                    {"iid": 1, "type": "urn:miot-spec-v2:event:doorbell-ring:00005013:loock-v02:1", "description": "门铃响了", "arguments": []},
                ],
            },
            {
                "iid": 5,
                "type": "urn:miot-spec-v2:service:motion-detection:0000784F:loock-v02:1",
                "description": "移动侦测",
                "properties": [
                    {"iid": 2, "type": "urn:miot-spec-v2:property:detection-sensitivity:00000090:loock-v02:1", "description": "侦测灵敏度", "format": "uint8", "access": ["read"]},
                ],
            },
        ],
    })
    descs = build_entities(spec)
    assert not any(d.platform == Platform.BUTTON and d.siid == 2 for d in descs)
    names = {d.key: d.name for d in descs}
    assert names["sensor_4_1"] == "夜视功能"
    assert names["event_4_1"] == "门铃响了"
    assert names["sensor_5_2"] == "移动侦测灵敏度"
def test_rtsp_probe_handles_rfc2617_digest_auth(monkeypatch):
    reqs: list[str] = []
    realm = "LIVE555 Streaming Media"
    nonce = "abcdef123456"

    async def fake_send(host: str, port: int, raw_req: bytes, timeout: float) -> str:
        txt = raw_req.decode()
        reqs.append(txt)
        if "Authorization:" not in txt:
            return (
                "RTSP/1.0 401 Unauthorized\r\n"
                "CSeq: 1\r\n"
                f'WWW-Authenticate: Digest realm="{realm}", nonce="{nonce}"\r\n\r\n'
            )
        ha1 = hashlib.md5(f"admin:{realm}:secret_pw".encode()).hexdigest()
        ha2 = hashlib.md5(f"DESCRIBE:rtsp://{host}:{port}/1080p".encode()).hexdigest()
        expected = hashlib.md5(f"{ha1}:{nonce}:{ha2}".encode()).hexdigest()
        assert f'response="{expected}"' in txt
        return (
            "RTSP/1.0 200 OK\r\nCSeq: 2\r\n\r\n"
            "m=video 0 RTP/AVP 96\r\na=rtpmap:96 H264/90000\r\na=rtpmap:97 PCMA/8000\r\n"
        )

    monkeypatch.setattr("custom_components.unihome.video.g2h._send_rtsp_once", fake_send)
    res = asyncio.run(async_probe_rtsp("rtsp://admin:secret_pw@10.0.0.33:8554/1080p"))
    assert res["ok"] is True
    assert res["codecs"] == ["H264", "PCMA"]
    assert len(reqs) == 2
def test_clean_camera_name_and_mac_dedup():
    assert clean_camera_name("厨房摄像头 - 68-77-24-83-2F-D9") == "厨房摄像头"
    assert clean_camera_name("Camera-Hub-G2H-2", kind="g2h_ram", mac="54:ef:44:c8:f3:0a") == "Aqara G2H (F30A)"
    assert clean_camera_name("Camera-Hub-G2HPro-7045", kind="aqara_rtsp", mac="54:ef:44:56:70:45") == "Aqara G2H Pro (7045)"

    extra = [
        {"id": "g2h_54_ef_44_c8_f3_0a", "kind": "g2h_ram", "name": "Aqara G2H (F30A)", "host": "10.0.0.76", "port": 554, "path": "/14", "mac": "54:EF:44:C8:F3:0A"},
        {"id": "g2h_54_ef_44_c8_ef_c0", "kind": "g2h_ram", "name": "Aqara G2H (EFC0)", "host": "10.0.0.47", "port": 554, "path": "/14", "mac": "54:EF:44:C8:EF:C0"},
        {"id": "g2h_54_ef_44_20_51_f7", "kind": "g2h_ram", "name": "Aqara G2H (51F7)", "host": "10.0.0.120", "port": 554, "path": "/14", "mac": "54:EF:44:20:51:F7"},
    ]
    rows = discover_local_video_candidates(
        None,
        {"gateways": [{"host": "10.0.0.76", "model": "lumi.camera.gwagl02", "name": "Camera-Hub-G2H-2"}]},
        None,
        extra_candidates=extra,
    )
    g2hs = [r for r in rows if r["kind"] == "g2h_ram"]
    assert len(g2hs) == 3
    assert {r["mac"] for r in g2hs} == {"54:EF:44:C8:F3:0A", "54:EF:44:C8:EF:C0", "54:EF:44:20:51:F7"}
def test_video_manager_collect_panel_device_rows():
    opts = {
        "video": {
            "enabled": True,
            "sources": {
                "g2h_54_ef_44_c8_f3_0a": {
                    "kind": "g2h_ram",
                    "name": "主卧G2H",
                    "room": "主卧",
                    "brand": "Aqara",
                    "model": "lumi.camera.gwagl02",
                    "host": "10.0.0.76",
                    "port": 554,
                    "path": "/14",
                    "mac": "54:EF:44:C8:F3:0A",
                    "enabled": True,
                },
            },
        },
    }
    rt = SimpleNamespace(
        options=opts,
        option=lambda k, default=None: opts.get(k, default),
        excluded=set(),
        hub=SimpleNamespace(devices={}),
    )
    mgr = VideoManager(None, SimpleNamespace(options=opts, entry_id="e1"), rt)
    mgr._direct_entities["g2h_54_ef_44_c8_f3_0a"] = SimpleNamespace(entity_id="camera.zhu_wo_g2h")
    panel_rows = mgr.collect_panel_device_rows()
    assert len(panel_rows) == 1
    row = panel_rows[0]
    assert row["did"] == "video_g2h_54_ef_44_c8_f3_0a"
    assert row["name"] == "主卧G2H"
    assert row["room"] == "主卧"
    assert row["category"] == "camera"
    assert row["entities"][0]["entity_id"] == "camera.zhu_wo_g2h"
def test_aqara_pro_rtsp_url_reader_and_auto_onboard(monkeypatch):
    class FakeTelnet:
        def __init__(self, host, **_kw):
            self.host = host

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return None

        async def login(self, **_kw):
            return None

        async def run(self, cmd, **_kw):
            assert "sys.camera_rtsp_url" in cmd
            return (
                '{"1080p":"rtsp://u1:p1@127.0.0.1:8554/1080p",'
                '"720p":"rtsp://u1:p1@127.0.0.1:8554/720p"}'
            )

    monkeypatch.setattr("custom_components.unihome.video.g2h._G2HTelnetClient", FakeTelnet)
    urls = asyncio.run(async_fetch_aqara_pro_rtsp_urls("10.0.0.33", channel="1080p"))
    assert urls[0] == "rtsp://u1:p1@10.0.0.33:8554/1080p"
    assert urls[1] == "rtsp://u1:p1@10.0.0.33:8554/720p"
def test_webrtc_provider_adds_h264_fallback_only_without_h265_offer(monkeypatch):
    import sys
    import types

    registered: list[tuple[str, list[str]]] = []

    class FakeWsClient:
        def __init__(self, *_a, **_kw):
            pass

        def subscribe(self, _cb):
            pass

        async def send(self, _msg):
            pass

    fake_ws_mod = types.ModuleType("go2rtc_client.ws")
    fake_ws_mod.Go2RtcWsClient = FakeWsClient
    fake_ws_mod.ReceiveMessages = object
    fake_ws_mod.WebRTCAnswer = object
    fake_ws_mod.WebRTCCandidate = object
    fake_ws_mod.WebRTCOffer = lambda sdp, ice: (sdp, ice)
    fake_ws_mod.WsError = object
    monkeypatch.setitem(sys.modules, "go2rtc_client", types.ModuleType("go2rtc_client"))
    monkeypatch.setitem(sys.modules, "go2rtc_client.ws", fake_ws_mod)

    class FakeSup:
        _ffmpeg = "/opt/homebrew/bin/ffmpeg"

        def acquire_stream_ref(self):
            pass

        def release_stream_ref(self):
            pass

        async def ensure_started(self):
            return object(), "http://localhost"

        async def async_set_stream(self, stream_id: str, sources: list[str]):
            registered.append((stream_id, sources))

    async def _resolve(_cam):
        return ["rtsp://10.0.0.143:554/stream1"]

    async def _noop(*_a):
        pass

    cam = SimpleNamespace(
        entity_id="camera.chu_fang_she_xiang_tou",
        async_get_webrtc_client_configuration=lambda: SimpleNamespace(configuration=SimpleNamespace(ice_servers=[])),
    )
    prov = UniHomeWebRTCProvider(None, FakeSup(), resolve_stream=_resolve, on_close=_noop)  # type: ignore[arg-type]

    async def _run():
        # 1. Video-only H264 offer omits #audio=opus
        await prov.async_handle_async_webrtc_offer(cam, "v=0\r\nm=video 9\r\na=rtpmap:96 H264/90000\r\n", "s1", lambda _m: None)
        # 2. Video-only H265 offer registers 0 ffmpeg fallbacks (100% passthrough)
        await prov.async_handle_async_webrtc_offer(cam, "v=0\r\nm=video 9\r\na=rtpmap:98 H265/90000\r\n", "s2", lambda _m: None)
        # 3. Video + Audio H265 offer adds #audio=opus only
        await prov.async_handle_async_webrtc_offer(cam, "v=0\r\nm=video 9\r\na=rtpmap:98 H265/90000\r\nm=audio 9\r\n", "s3", lambda _m: None)

    asyncio.run(_run())
    assert registered[0][1] == [
        "rtsp://10.0.0.143:554/stream1",
        "ffmpeg:camera.chu_fang_she_xiang_tou#video=h264#query=log_level=error",
    ]
    assert registered[1][1] == ["rtsp://10.0.0.143:554/stream1"]
    assert registered[2][1] == [
        "rtsp://10.0.0.143:554/stream1",
        "ffmpeg:camera.chu_fang_she_xiang_tou#audio=opus#query=log_level=error",
    ]
def test_video_manager_caches_g2h_rtsp_readiness(monkeypatch):
    probe_calls: list[tuple[str, tuple[int, ...]]] = []

    async def fake_probe(host: str, ports: tuple[int, ...] = (23, 554, 8554), **_kw):
        probe_calls.append((host, ports))
        return {23, 554}

    monkeypatch.setattr("custom_components.unihome.video.manager.async_probe_host_ports", fake_probe)

    opts = {
        "video": {
            "enabled": True,
            "idle_ttl_s": 45,
            "sources": {
                "g2h_1": {
                    "kind": "g2h_ram",
                    "name": "主卧G2H",
                    "host": "10.0.0.76",
                    "port": 554,
                    "path": "/14",
                    "enabled": True,
                }
            },
        }
    }
    rt = SimpleNamespace(options=opts, option=lambda k, d=None: opts.get(k, d), excluded=set())
    mgr = VideoManager(None, SimpleNamespace(options=opts, entry_id="e1"), rt)
    cam = SimpleNamespace(source_id="g2h_1", stream_source=lambda: asyncio.sleep(0, result="unihome-g2h://10.0.0.76:554/14"))

    async def _run():
        u1 = await mgr.async_resolve_live_stream(cam)
        u2 = await mgr.async_resolve_live_stream(cam)
        return u1, u2

    u1, u2 = asyncio.run(_run())
    assert u1 == ["rtsp://10.0.0.76:554/14"]
    assert u2 == ["rtsp://10.0.0.76:554/14"]
    assert len(probe_calls) == 1
def test_webrtc_provider_paces_early_candidates_after_answer(monkeypatch):
    import sys
    import time
    import types

    class _FakeAns:
        def __init__(self, sdp: str) -> None:
            self.sdp = sdp

    class _FakeCand:
        def __init__(self, candidate: str) -> None:
            self.candidate = candidate

    class _FakeWsClient:
        def __init__(self, *_a, **_kw) -> None:
            self._cb = None
            self.closed = False

        def subscribe(self, cb) -> None:
            self._cb = cb

        async def send(self, _msg) -> None:
            assert self._cb is not None
            self._cb(_FakeAns("v=0\r\nm=video 9\r\n"))
            self._cb(_FakeCand("candidate:1 1 udp 2130706431 10.0.0.10 50000 typ host"))
            self._cb(_FakeCand("candidate:2 1 udp 2130706431 10.0.0.10 50001 typ host"))

        async def close(self) -> None:
            self.closed = True

    fake_ws_mod = types.ModuleType("go2rtc_client.ws")
    fake_ws_mod.Go2RtcWsClient = _FakeWsClient
    fake_ws_mod.ReceiveMessages = object
    fake_ws_mod.WebRTCAnswer = _FakeAns
    fake_ws_mod.WebRTCCandidate = _FakeCand
    fake_ws_mod.WebRTCOffer = lambda sdp, ice: (sdp, ice)
    fake_ws_mod.WsError = object
    monkeypatch.setitem(sys.modules, "go2rtc_client", types.ModuleType("go2rtc_client"))
    monkeypatch.setitem(sys.modules, "go2rtc_client.ws", fake_ws_mod)

    class _FakeSup:
        _ffmpeg = None
        _registered_streams: dict[str, tuple[str, ...]] = {}

        def acquire_stream_ref(self):
            pass

        def release_stream_ref(self):
            pass

        async def ensure_started(self):
            return object(), "http://localhost"

        async def async_set_stream(self, stream_id: str, sources: list[str]):
            self._registered_streams[stream_id] = tuple(sources)

        async def async_delete_stream(self, stream_id: str):
            self._registered_streams.pop(stream_id, None)

    async def _resolve(_cam):
        return ["rtsp://10.0.0.143:554/stream2"]

    async def _noop(*_a):
        pass

    cam = SimpleNamespace(
        entity_id="camera.chu_fang_she_xiang_tou",
        async_get_webrtc_client_configuration=lambda: SimpleNamespace(configuration=SimpleNamespace(ice_servers=[])),
    )
    hass = SimpleNamespace(data={}, async_create_task=lambda c: asyncio.create_task(c), bus=None)
    prov = UniHomeWebRTCProvider(hass, _FakeSup(), resolve_stream=_resolve, on_close=_noop)  # type: ignore[arg-type]

    sent: list[tuple[float, Any]] = []

    async def _run():
        await prov.async_handle_async_webrtc_offer(cam, "v=0\r\nm=video 9\r\n", "sess_pace", lambda m: sent.append((time.monotonic(), m)))
        assert len(sent) == 1
        assert type(sent[0][1]).__name__ in ("WebRTCAnswer", "HAWebRTCAnswer")
        await asyncio.sleep(0.08)
        assert len(sent) == 3
        assert (sent[1][0] - sent[0][0]) >= 0.04
        assert sent[1][1].candidate.candidate.startswith("candidate:1 ")
        assert sent[2][1].candidate.candidate.startswith("candidate:2 ")

        # Session close before flush cancels pending candidate timer cleanly.
        sent.clear()
        await prov.async_handle_async_webrtc_offer(cam, "v=0\r\nm=video 9\r\n", "sess_cancel", lambda m: sent.append((time.monotonic(), m)))
        assert len(sent) == 1
        prov.async_close_session("sess_cancel")
        await asyncio.sleep(0.08)
        assert len(sent) == 1

    asyncio.run(_run())
def test_video_manager_selects_h264_pcma_substream_with_zero_ffmpeg(monkeypatch):
    import sys
    import types

    registered: list[tuple[str, list[str]]] = []

    class _FakeWsClient:
        def __init__(self, *_a, **_kw) -> None:
            pass

        def subscribe(self, _cb) -> None:
            pass

        async def send(self, _msg) -> None:
            pass

    fake_ws_mod = types.ModuleType("go2rtc_client.ws")
    fake_ws_mod.Go2RtcWsClient = _FakeWsClient
    fake_ws_mod.ReceiveMessages = object
    fake_ws_mod.WebRTCAnswer = object
    fake_ws_mod.WebRTCCandidate = object
    fake_ws_mod.WebRTCOffer = lambda sdp, ice: (sdp, ice)
    fake_ws_mod.WsError = object
    monkeypatch.setitem(sys.modules, "go2rtc_client", types.ModuleType("go2rtc_client"))
    monkeypatch.setitem(sys.modules, "go2rtc_client.ws", fake_ws_mod)

    async def fake_probe(url: str, **_kw):
        if url.endswith("/stream1"):
            return {"ok": True, "codecs": ["H265", "PCMA"]}
        return {"ok": True, "codecs": ["H264", "PCMA"]}

    monkeypatch.setattr("custom_components.unihome.video.manager.async_probe_rtsp", fake_probe)

    opts = {
        "video": {
            "enabled": True,
            "idle_ttl_s": 45,
            "sources": {
                "rtsp_kitchen": {
                    "kind": "rtsp",
                    "name": "厨房摄像头",
                    "host": "10.0.0.143",
                    "port": 554,
                    "path": "/stream1",
                    "sub_path": "/stream2",
                    "enabled": True,
                }
            },
        }
    }
    rt = SimpleNamespace(options=opts, option=lambda k, d=None: opts.get(k, d), excluded=set())
    hass = SimpleNamespace(data={}, async_create_task=lambda c: asyncio.create_task(c), bus=None)
    mgr = VideoManager(hass, SimpleNamespace(options=opts, entry_id="e1"), rt)

    async def _fake_start():
        return object(), "http://localhost"

    async def _fake_set(stream_id: str, sources: list[str]):
        registered.append((stream_id, list(sources)))
        mgr.supervisor._registered_streams[stream_id] = tuple(sources)

    mgr.supervisor._ffmpeg = "/opt/homebrew/bin/ffmpeg"
    mgr.supervisor.ensure_started = _fake_start  # type: ignore[method-assign]
    mgr.supervisor.async_set_stream = _fake_set  # type: ignore[method-assign]

    prov = mgr.ensure_provider()
    cam = SimpleNamespace(
        entity_id="camera.chu_fang_she_xiang_tou",
        source_id="rtsp_kitchen",
        stream_source=lambda: asyncio.sleep(0, result="rtsp://10.0.0.143:554/stream1"),
        async_get_webrtc_client_configuration=lambda: SimpleNamespace(configuration=SimpleNamespace(ice_servers=[])),
    )

    chrome_offer = (
        "v=0\r\nm=video 9\r\na=rtpmap:96 H264/90000\r\n"
        "m=audio 9\r\na=rtpmap:111 opus/48000/2\r\na=rtpmap:8 PCMA/8000\r\n"
    )
    safari_offer = (
        "v=0\r\nm=video 9\r\na=rtpmap:98 H265/90000\r\na=rtpmap:96 H264/90000\r\n"
        "m=audio 9\r\na=rtpmap:8 PCMA/8000\r\n"
    )

    async def _run():
        await prov.async_handle_async_webrtc_offer(cam, chrome_offer, "s_chrome", lambda _m: None)
        await prov.async_handle_async_webrtc_offer(cam, safari_offer, "s_safari", lambda _m: None)

    asyncio.run(_run())
    assert registered[0][1] == ["rtsp://10.0.0.143:554/stream2"]
    assert registered[1][1] == ["rtsp://10.0.0.143:554/stream1", "rtsp://10.0.0.143:554/stream2"]
def test_scrub_media_url_redacts_query_secrets():
    from custom_components.unihome.video.go2rtc import scrub_media_url

    raw = "xiaomi://user1:pw123@10.0.0.5:8080/live?did=d1&private_key=SEC_PRIV&sign=SIG_ABC&token=TOK_1&sid=S99"
    cleaned = scrub_media_url(raw)
    assert "pw123" not in cleaned
    assert "SEC_PRIV" not in cleaned
    assert "SIG_ABC" not in cleaned
    assert "TOK_1" not in cleaned
    assert "S99" not in cleaned
    assert "://***@" in cleaned
    assert "private_key=***" in cleaned
    assert "sign=***" in cleaned
def test_webrtc_early_close_during_resolve_leaves_zero_refs():
    sup = Go2RtcSupervisor(SimpleNamespace(async_create_task=asyncio.create_task))
    closed_cams: list[Any] = []
    started_evt = asyncio.Event()
    allow_finish = asyncio.Event()

    async def _slow_resolve(_cam: Any) -> list[str]:
        started_evt.set()
        await allow_finish.wait()
        return ["rtsp://10.0.0.50:554/stream1"]

    async def _on_close(cam: Any) -> None:
        closed_cams.append(cam)

    prov = UniHomeWebRTCProvider(
        SimpleNamespace(async_create_task=asyncio.create_task, data={}),
        sup,
        resolve_stream=_slow_resolve,
        on_close=_on_close,
    )
    cam = SimpleNamespace(
        entity_id="camera.early_close",
        async_get_webrtc_client_configuration=lambda: SimpleNamespace(configuration=SimpleNamespace(ice_servers=[])),
    )

    async def _run() -> None:
        task = asyncio.create_task(prov.async_handle_async_webrtc_offer(cam, "v=0\r\nm=video 9\r\n", "sess_early", lambda _m: None))
        await started_evt.wait()
        assert sup.active_count == 1
        prov.async_close_session("sess_early")
        allow_finish.set()
        await task

    asyncio.run(_run())
    assert len(prov._sessions) == 0
    assert sup.active_count == 0
    assert closed_cams == [cam]
def test_go2rtc_client_missing_uses_builtin_ws_fallback(monkeypatch):
    import aiohttp
    from custom_components.unihome.video.go2rtc import _FallbackGo2RtcWsClient, _get_ws_primitives

    monkeypatch.setitem(sys.modules, "go2rtc_client", None)
    monkeypatch.setitem(sys.modules, "go2rtc_client.ws", None)
    WsCls, AnsCls, CandCls, OfferCls, ErrCls = _get_ws_primitives()
    assert WsCls is _FallbackGo2RtcWsClient

    sent_payloads: list[dict[str, Any]] = []
    received: list[Any] = []

    class _FakeWs:
        closed = False

        async def send_json(self, payload: dict[str, Any]) -> None:
            sent_payloads.append(payload)

        async def close(self) -> None:
            self.closed = True

        def __aiter__(self):
            async def _gen():
                yield SimpleNamespace(
                    type=aiohttp.WSMsgType.TEXT,
                    json=lambda: {"type": "webrtc", "value": {"type": "answer", "sdp": "v=0\r\nanswer"}},
                )
                yield SimpleNamespace(
                    type=aiohttp.WSMsgType.TEXT,
                    json=lambda: {"type": "webrtc/candidate", "value": "candidate:1 1 udp 1 10.0.0.1 9 typ host"},
                )
                yield SimpleNamespace(
                    type=aiohttp.WSMsgType.TEXT,
                    json=lambda: {"type": "error", "value": "boom"},
                )
            return _gen()

    fake_ws = _FakeWs()

    class _FakeSession:
        async def ws_connect(self, _url: str, **_kw: Any) -> _FakeWs:
            return fake_ws

    async def _run() -> None:
        client = WsCls(_FakeSession(), "http://localhost", source="cam1")
        client.subscribe(received.append)
        await client.send(OfferCls("v=0\r\noffer", []))
        await client.send(CandCls("candidate:local"))
        await asyncio.sleep(0.02)
        await client.close()

    asyncio.run(_run())
    assert sent_payloads[0]["type"] == "webrtc"
    assert sent_payloads[1] == {"type": "webrtc/candidate", "value": "candidate:local"}
    assert any(isinstance(m, AnsCls) and "answer" in m.sdp for m in received)
    assert any(isinstance(m, CandCls) and "candidate:1" in m.candidate for m in received)
    assert any(isinstance(m, ErrCls) and m.error == "boom" for m in received)
def test_scan_does_not_auto_enable_or_patch_g2h(monkeypatch):
    norm = normalize_video_options({"sources": {"g2h_a": {"kind": "g2h_ram", "host": "10.0.0.76"}}})
    assert norm["sources"]["g2h_a"]["auto_ram_rtsp"] is False

    monkeypatch.setattr(
        "custom_components.unihome.video.manager.async_scan_lan_video_candidates",
        lambda _hass, timeout=1.6: asyncio.sleep(
            0,
            result=[{
                "id": "g2h_aabbccddeeff",
                "kind": "g2h_ram",
                "name": "主卧G2H",
                "host": "10.0.0.76",
                "port": 554,
                "path": "/14",
                "mac": "AA:BB:CC:DD:EE:FF",
                "telnet_open": True,
                "rtsp_open": False,
                "auto_ram_rtsp": False,
            }],
        ),
    )
    called_ram: list[str] = []

    async def _fail_ram(host: str, **_kw: Any):
        called_ram.append(host)
        return {"ok": True}

    monkeypatch.setattr("custom_components.unihome.video.manager.async_enable_g2h_ram_rtsp", _fail_ram)
    monkeypatch.setattr(
        "custom_components.unihome.video.manager.async_probe_host_ports",
        lambda _h, ports, timeout=0.35: asyncio.sleep(0, result={23}),
    )

    opts: dict[str, Any] = {"video": {"enabled": True, "sources": {}, "lock_cameras": {}}}
    rt = SimpleNamespace(options=opts, option=lambda k, d=None: opts.get(k, d), excluded=set())
    entry = SimpleNamespace(options=opts, entry_id="e1")
    hass = SimpleNamespace(
        data={},
        async_create_task=lambda c: asyncio.create_task(c),
        config_entries=SimpleNamespace(async_update_entry=lambda e, options=None, **_kw: e.options.update(options or {})),
    )
    mgr = VideoManager(hass, entry, rt, token_store=MemoryTokenStore())

    async def _run() -> dict[str, Any]:
        await mgr.async_scan(timeout=0.5)
        await asyncio.sleep(0.02)
        return await mgr.async_build_panel_summary()

    summary = asyncio.run(_run())
    assert called_ram == []
    assert opts["video"]["sources"] == {}
    g2h_row = next(r for r in summary["sources"] if r["id"] == "g2h_aabbccddeeff")
    assert g2h_row["configured"] is False
    assert g2h_row["enabled"] is False
    assert g2h_row["auto_ram_rtsp"] is False
def test_save_source_multiple_streams_same_host(monkeypatch):
    opts: dict[str, Any] = {"video": {"enabled": True, "sources": {}, "lock_cameras": {}}}
    rt = SimpleNamespace(options=opts, option=lambda k, d=None: opts.get(k, d), excluded=set())
    entry = SimpleNamespace(options=opts, entry_id="e1")

    def _upd(e, options=None, **_kw):
        if options:
            e.options.update(options)
            opts.update(options)

    hass = SimpleNamespace(
        data={},
        async_create_task=lambda c: asyncio.create_task(c),
        config_entries=SimpleNamespace(async_update_entry=_upd),
    )
    monkeypatch.setattr(
        "custom_components.unihome.video.manager.async_scan_lan_video_candidates",
        lambda _h, timeout=1.6: asyncio.sleep(0, result=[]),
    )
    monkeypatch.setattr(
        "custom_components.unihome.video.manager.async_probe_host_ports",
        lambda _h, ports, timeout=0.35: asyncio.sleep(0, result=set()),
    )
    mgr = VideoManager(hass, entry, rt, token_store=MemoryTokenStore())
    monkeypatch.setattr(mgr.xiaomi, "async_status", lambda: asyncio.sleep(0, result={"ready": False, "source": None}))
    mgr._scan_done = True

    async def _run():
        r1 = await mgr.async_handle_ws_action(
            "save_source",
            {"config": {"kind": "rtsp", "host": "10.0.0.50", "port": 554, "path": "/ch1", "name": "NVR Ch1"}},
        )
        r2 = await mgr.async_handle_ws_action(
            "save_source",
            {"config": {"kind": "rtsp", "host": "10.0.0.50", "port": 8554, "path": "/ch2", "name": "NVR Ch2"}},
        )
        return r1, r2

    r1, r2 = asyncio.run(_run())
    assert r1["source_id"] != r2["source_id"]
    assert len(opts["video"]["sources"]) == 2
def test_disable_source_preserves_ha_registries(monkeypatch):
    import homeassistant.helpers.area_registry as ha_ar
    import homeassistant.helpers.device_registry as ha_dr
    import homeassistant.helpers.entity_registry as ha_er

    removed_entities: list[str] = []
    removed_devices: list[str] = []
    ent_entry = SimpleNamespace(
        entity_id="camera.my_custom_name",
        platform="unihome",
        config_entry_id="e1",
        unique_id="unihome_video_rtsp_cam1",
        name="Custom Name",
    )
    dev_entry = SimpleNamespace(
        id="dev_1",
        config_entries={"e1"},
        identifiers={("unihome", "video_rtsp_cam1")},
        name="Cam 1",
        area_id="living",
    )
    fake_ereg = SimpleNamespace(
        entities={"camera.my_custom_name": ent_entry},
        async_remove=lambda eid: removed_entities.append(eid),
        async_get_entity_id=lambda _d, _p, uid: "camera.my_custom_name" if uid == "unihome_video_rtsp_cam1" else None,
        async_get=lambda eid: ent_entry if eid == "camera.my_custom_name" else None,
        async_update_entity=lambda *_a, **_kw: None,
    )
    fake_dreg = SimpleNamespace(
        devices={"dev_1": dev_entry},
        async_remove_device=lambda did: removed_devices.append(did),
        async_get_device=lambda identifiers=None: dev_entry if identifiers == {("unihome", "video_rtsp_cam1")} else None,
        async_update_device=lambda *_a, **_kw: None,
    )
    fake_areg = SimpleNamespace(areas={})
    monkeypatch.setattr(ha_er, "async_get", lambda _h: fake_ereg)
    monkeypatch.setattr(ha_dr, "async_get", lambda _h: fake_dreg)
    monkeypatch.setattr(ha_ar, "async_get", lambda _h: fake_areg)
    monkeypatch.setattr(
        ha_er,
        "async_entries_for_config_entry",
        lambda reg, eid: [e for e in reg.entities.values() if getattr(e, "config_entry_id", None) == eid],
        raising=False,
    )
    monkeypatch.setattr(
        ha_dr,
        "async_entries_for_config_entry",
        lambda reg, eid: [d for d in reg.devices.values() if eid in (getattr(d, "config_entries", ()) or ())],
        raising=False,
    )

    opts: dict[str, Any] = {
        "video": {
            "enabled": True,
            "sources": {
                "rtsp_cam1": {"id": "rtsp_cam1", "kind": "rtsp", "host": "10.0.0.51", "port": 554, "path": "/s1", "enabled": True}
            },
            "lock_cameras": {},
        }
    }
    rt = SimpleNamespace(options=opts, option=lambda k, d=None: opts.get(k, d), excluded=set())
    entry = SimpleNamespace(options=opts, entry_id="e1")
    hass = SimpleNamespace(
        data={},
        async_create_task=lambda c: asyncio.create_task(c),
        config_entries=SimpleNamespace(async_update_entry=lambda e, options=None, **_kw: (opts.update(options or {}), e.options.update(options or {}))),
    )
    monkeypatch.setattr("custom_components.unihome.video.manager.async_probe_host_ports", lambda _h, _p, timeout=0.35: asyncio.sleep(0, result=set()))
    mgr = VideoManager(hass, entry, rt, token_store=MemoryTokenStore())
    monkeypatch.setattr(mgr.xiaomi, "async_status", lambda: asyncio.sleep(0, result={"ready": False, "source": None}))
    mgr._scan_done = True
    mgr._camera_adder = lambda _ents: None

    async def _run():
        await mgr.async_handle_ws_action("save_source", {"config": {"id": "rtsp_cam1", "host": "10.0.0.51", "enabled": False}})
        assert removed_entities == []
        assert removed_devices == []
        await mgr.async_handle_ws_action("delete_source", {"config": {"id": "rtsp_cam1"}})

    asyncio.run(_run())
    assert removed_entities == ["camera.my_custom_name"]
    assert removed_devices == ["dev_1"]
def test_xiaomi_qr_poll_preserves_240s_session():
    from custom_components.unihome.video.xiaomi import XiaomiVideoAuth
    from unihome.transports.cloud import AuthError

    xv = XiaomiVideoAuth(SimpleNamespace(async_create_task=asyncio.create_task), MemoryTokenStore())

    class _FakeAuth:
        async def qr_wait(self, _lp: Any, *, deadline: float, poll_timeout: float = 1.5):
            assert deadline - time.monotonic() > 100.0
            await asyncio.sleep(3.0)
            if time.monotonic() >= deadline:
                raise AuthError("QR login expired")

    xv._qr_sessions["lid_1"] = (_FakeAuth(), SimpleNamespace(qr_id="q1"), time.monotonic() + 240.0)
    res = asyncio.run(xv.async_qr_poll("lid_1"))
    assert res == {"ok": True, "status": "pending"}
    assert "lid_1" in xv._qr_sessions
def test_panel_summary_probes_custom_rtsp_port(monkeypatch):
    probed_ports: list[tuple[int, ...]] = []

    async def _fake_probe(_h: str, ports: tuple[int, ...], timeout: float = 0.35) -> set[int]:
        probed_ports.append(tuple(ports))
        return {9554} if 9554 in ports else set()

    monkeypatch.setattr("custom_components.unihome.video.manager.async_probe_host_ports", _fake_probe)
    opts: dict[str, Any] = {
        "video": {
            "enabled": True,
            "sources": {
                "rtsp_custom": {"id": "rtsp_custom", "kind": "rtsp", "host": "10.0.0.88", "port": 9554, "path": "/s1", "enabled": True}
            },
            "lock_cameras": {},
        }
    }
    rt = SimpleNamespace(options=opts, option=lambda k, d=None: opts.get(k, d), excluded=set())
    mgr = VideoManager(None, SimpleNamespace(options=opts, entry_id="e1"), rt)
    mgr._scan_done = True
    summary = asyncio.run(mgr.async_build_panel_summary())
    assert 9554 in probed_ports[0]
    row = next(r for r in summary["sources"] if r["id"] == "rtsp_custom")
    assert row["rtsp_open"] is True
def test_xg3_catalog_is_loaded_lifecycle(monkeypatch):
    from unihome.transports.gateway_root.converters import catalog as xg3_catalog

    xg3_catalog.clear_cache()
    assert xg3_catalog.is_loaded() is True
    monkeypatch.setattr(xg3_catalog, "_use_rodata", lambda: False)
    assert xg3_catalog.is_loaded() is False
    cat = xg3_catalog.load()
    assert xg3_catalog.is_loaded() is True
    assert cat is xg3_catalog.load()
    assert xg3_catalog.model_kind("lumi.sensor_ht.v1") != ""
    xg3_catalog.clear_cache()
    assert xg3_catalog.is_loaded() is False
def test_g2h_stale_telnet_badge_refreshes_on_live_ports():
    pushed: list[tuple[str, Any]] = []
    opts: dict[str, Any] = {
        "video": {
            "enabled": True,
            "sources": {
                "g2h_47": {
                    "id": "g2h_47",
                    "kind": "g2h_ram",
                    "name": "走廊摄像头",
                    "host": "10.0.0.47",
                    "port": 554,
                    "path": "/14",
                    "mac": "54:ef:44:c8:ef:c0",
                    "enabled": True,
                }
            },
            "lock_cameras": {},
        }
    }
    rt = SimpleNamespace(
        options=opts,
        option=lambda k, d=None: opts.get(k, d),
        excluded=set(),
        _bridged_ha_cache={},
        panel_push=lambda ev, data: pushed.append((ev, data)),
    )
    mgr = VideoManager(SimpleNamespace(data={}), SimpleNamespace(options=opts, entry_id="e1"), rt, token_store=MemoryTokenStore())
    # Simulate an earlier boot-time mDNS scan when Telnet (:23) and RTSP (:554) were closed.
    mgr._mdns_cache = [{"id": "g2h_47", "kind": "g2h_ram", "host": "10.0.0.47", "port": 554, "telnet_open": False, "rtsp_open": False}]
    assert mgr.collect_panel_device_rows(allow_recheck=False)[0]["path"] == "G2H (待开启 Telnet)"

    # Once Telnet/RTSP ports become open on a subsequent probe, the device card badge flips and pushes live.
    mgr._record_host_ports("10.0.0.47", {23, 554}, replace_ports=(23, 554, 8554))
    rows = mgr.collect_panel_device_rows(allow_recheck=False)
    assert rows[0]["path"] == "G2H 内存直通"
    assert rt._bridged_ha_cache["video_g2h_47"]["path"] == "G2H 内存直通"
    assert pushed[-1][0] == "device"
    assert pushed[-1][1]["path"] == "G2H 内存直通"
def test_g2h_ir_led_switch_and_ws_action(monkeypatch):
    from custom_components.unihome.switch import UniHomeG2hIrSwitch

    opts: dict[str, Any] = {
        "video": {
            "enabled": True,
            "sources": {
                "g2h_120": {
                    "id": "g2h_120",
                    "kind": "g2h_ram",
                    "name": "儿童房摄像头",
                    "host": "10.0.0.120",
                    "port": 554,
                    "path": "/14",
                    "mac": "54:ef:44:20:51:f7",
                    "enabled": True,
                }
            },
            "lock_cameras": {},
        }
    }
    pushed: list[tuple[str, Any]] = []
    rt = SimpleNamespace(
        options=opts,
        language="zh-Hans",
        option=lambda k, d=None: opts.get(k, d),
        excluded=set(),
        _bridged_ha_cache={},
        panel_push=lambda ev, data: pushed.append((ev, data)),
    )
    hass = SimpleNamespace(data={}, async_create_task=lambda c: asyncio.create_task(c))
    mgr = VideoManager(hass, SimpleNamespace(options=opts, entry_id="e1"), rt, token_store=MemoryTokenStore())
    rt.video = mgr

    added_switches: list[Any] = []
    mgr.attach_switch_platform(added_switches.extend)
    assert len(added_switches) == 1
    sw = added_switches[0]
    assert isinstance(sw, UniHomeG2hIrSwitch)
    assert sw.name == "红外夜视补光"
    sw.entity_id = "switch.er_tong_fang_ir"

    calls: list[tuple[str, bool]] = []
    monkeypatch.setattr("custom_components.unihome.video.manager.async_probe_host_ports", lambda _h, _p, timeout=0.35: asyncio.sleep(0, result={23}))
    monkeypatch.setattr("custom_components.unihome.video.manager.async_get_g2h_ir_led", lambda h, **_kw: asyncio.sleep(0, result={"ok": True, "host": h, "ir_on": False, "night_mode": True}))

    async def _fake_set(h: str, enabled: bool, **_kw: Any):
        calls.append((h, enabled))
        return {"ok": True, "host": h, "ir_on": enabled, "night_mode": True}

    monkeypatch.setattr("custom_components.unihome.video.manager.async_set_g2h_ir_led", _fake_set)
    monkeypatch.setattr(mgr.xiaomi, "async_status", lambda: asyncio.sleep(0, result={"ready": False, "source": None}))
    mgr._scan_done = True

    async def _run() -> dict[str, Any]:
        await sw.async_sync_state()
        assert sw.is_on is False
        await sw.async_turn_on()
        assert sw.is_on is True
        return await mgr.async_handle_ws_action("g2h_ir_led", {"config": {"id": "g2h_120", "enabled": True}})

    res = asyncio.run(_run())
    assert calls == [("10.0.0.120", True), ("10.0.0.120", True)]
    assert res["ir_on"] is True
    rows = mgr.collect_panel_device_rows(allow_recheck=False)
    assert any(e["key"] == "ir_led" and e["entity_id"] == "switch.er_tong_fang_ir" for e in rows[0]["entities"])
def test_g2h_panel_row_reports_disabled_ir_switch_and_video_sid(monkeypatch):
    import sys
    import types
    from custom_components.unihome.core.ha_entity_cards import build_ha_entity_card_row
    from custom_components.unihome.ecosystems.appliances import _extract_ha_device_entities

    reg_entries = {
        "camera.ke_ting_she_xiang_tou": SimpleNamespace(entity_id="camera.ke_ting_she_xiang_tou", disabled_by=None),
        "switch.ke_ting_ir": SimpleNamespace(entity_id="switch.ke_ting_ir", disabled_by="user"),
        "switch.ha_card_disabled": SimpleNamespace(entity_id="switch.ha_card_disabled", disabled_by="user", domain="switch", name="Disabled Switch"),
    }

    class _FakeEntityReg:
        def async_get(self, entity_id: str):
            return reg_entries.get(entity_id)

        def async_get_entity_id(self, domain: str, platform: str, unique_id: str):
            if domain == "camera" and unique_id.endswith("g2h_120"):
                return "camera.ke_ting_she_xiang_tou"
            if domain == "switch" and unique_id == "unihome_video_ir_g2h_120":
                return "switch.ke_ting_ir"
            return None

    fake_er = types.ModuleType("homeassistant.helpers.entity_registry")
    fake_er.async_get = lambda _hass: _FakeEntityReg()
    fake_dr = types.ModuleType("homeassistant.helpers.device_registry")
    fake_dr.async_get = lambda _hass: SimpleNamespace(async_get_device=lambda **_kw: None, async_get=lambda _id: None)
    fake_ar = types.ModuleType("homeassistant.helpers.area_registry")
    fake_ar.async_get = lambda _hass: SimpleNamespace(async_list_areas=lambda: [], async_get_area=lambda _id: None)
    fake_helpers = types.ModuleType("homeassistant.helpers")
    fake_helpers.entity_registry = fake_er
    fake_helpers.device_registry = fake_dr
    fake_helpers.area_registry = fake_ar
    monkeypatch.setitem(sys.modules, "homeassistant.helpers", fake_helpers)
    monkeypatch.setitem(sys.modules, "homeassistant.helpers.entity_registry", fake_er)
    monkeypatch.setitem(sys.modules, "homeassistant.helpers.device_registry", fake_dr)
    monkeypatch.setitem(sys.modules, "homeassistant.helpers.area_registry", fake_ar)

    opts: dict[str, Any] = {
        "video": {
            "enabled": True,
            "sources": {
                "g2h_120": {
                    "id": "g2h_120",
                    "kind": "g2h_ram",
                    "name": "客厅摄像头",
                    "host": "10.0.0.120",
                    "port": 554,
                    "path": "/14",
                    "mac": "54:ef:44:20:51:f7",
                    "enabled": True,
                }
            },
            "lock_cameras": {},
        }
    }
    rt = SimpleNamespace(
        options=opts,
        language="zh-Hans",
        option=lambda k, d=None: opts.get(k, d),
        excluded=set(),
        _bridged_ha_cache={},
        panel_push=lambda _ev, _data: None,
    )
    hass = SimpleNamespace(data={}, states={})
    mgr = VideoManager(hass, SimpleNamespace(options=opts, entry_id="e1"), rt, token_store=MemoryTokenStore())
    mgr._direct_entities["g2h_120"] = SimpleNamespace(entity_id="camera.ke_ting_she_xiang_tou")
    mgr._ir_switches["g2h_120"] = SimpleNamespace(entity_id="switch.ke_ting_ir")
    mgr._ir_state_by_sid["g2h_120"] = False

    rows = mgr.collect_panel_device_rows(allow_recheck=False)
    assert len(rows) == 1
    by_key = {e["key"]: e for e in rows[0]["entities"]}
    assert by_key["camera"]["disabled"] is False
    assert by_key["ir_led"]["disabled"] is True
    assert by_key["ir_led"]["video_sid"] == "g2h_120"

    card = build_ha_entity_card_row(hass, "switch.ha_card_disabled")
    assert card["entities"][0]["disabled"] is True

    extracted, _avail = _extract_ha_device_entities([reg_entries["switch.ha_card_disabled"]], hass.states)
    assert extracted[0]["disabled"] is True
def test_camera_action_method_resolves_p2p_stream_safely():
    spec = parse_spec({
        "type": "urn:miot-spec-v2:device:video-doorbell:0000A03A:loock-v02:1",
        "services": [{
            "iid": 2,
            "type": "urn:miot-spec-v2:service:p2p-stream:00007881:loock-v02:1",
            "actions": [
                {"iid": 1, "type": "urn:miot-spec-v2:action:start-p2p-stream:00002839:loock-v02:1", "in": []},
                {"iid": 2, "type": "urn:miot-spec-v2:action:stop-stream:00002822:loock-v02:1", "in": []},
            ],
        }],
    })
    cam_desc = next(d for d in build_entities(spec) if d.platform == Platform.CAMERA)
    info = DeviceInfo(did="9001", model="loock.cateye.v02", name="客厅猫眼", ip="10.0.0.91")
    rt = SimpleNamespace(
        value=lambda *_a: None,
        has_state=lambda *_a: False,
        last_seen={},
        device_info=lambda _info: {},
        option=lambda _k, d=None: d,
        hub=SimpleNamespace(spec_for=lambda _did: spec, device=lambda _did: info),
        video=None,
    )
    cam = UniHomeCamera(rt, info, cam_desc)
    act = cam.action("start_p2p_stream")
    assert act is not None and (act.siid, act.aiid) == (2, 1)

    mgr = VideoManager(SimpleNamespace(data={}), SimpleNamespace(options={}, entry_id="e1"), rt, token_store=MemoryTokenStore())
    captured: list[Any] = []

    async def _fake_p2p(*, did: str, model: str, host: str, p2p_start_action=None):
        captured.append((did, model, host, p2p_start_action))
        return "xiaomi://9001"

    mgr.xiaomi.async_build_live_p2p_url = _fake_p2p  # type: ignore[method-assign]
    urls = asyncio.run(mgr.async_resolve_live_stream(cam))
    assert urls == ["xiaomi://9001"]
    assert captured == [("9001", "loock.cateye.v02", "10.0.0.91", (2, 1))]
def test_ezviz_subpath_fallback_and_ha_autodiscovery(monkeypatch):
    from custom_components.unihome.video.g2h import ezviz_fallback_path, infer_rtsp_sub_path

    assert infer_rtsp_sub_path("/Streaming/Channels/101", "EZVIZ") == "/Streaming/Channels/102"
    assert infer_rtsp_sub_path("/Streaming/Channels/201?transportmode=unicast") == "/Streaming/Channels/202?transportmode=unicast"
    assert infer_rtsp_sub_path("/h264/ch1/main/av_stream") == "/h264/ch1/sub/av_stream"
    assert ezviz_fallback_path("/Streaming/Channels/101") == "/h264/ch1/main/av_stream"

    entries = [
        SimpleNamespace(
            domain="ezviz",
            entry_id="ez_cloud",
            source="user",
            disabled_by=None,
            title="EZVIZ Cloud",
            data={"type": "EZVIZ_CLOUD_ACCOUNT"},
            options={},
            runtime_data=SimpleNamespace(
                data={
                    "C12345678": {
                        "name": "阳台萤石",
                        "local_ip": "10.0.0.55",
                        "local_rtsp_port": 554,
                        "device_sub_category": "CS-C6C",
                    }
                }
            ),
        ),
        SimpleNamespace(
            domain="ezviz",
            entry_id="ez_cam",
            source="user",
            disabled_by=None,
            unique_id="C12345678",
            title="C12345678",
            data={"type": "CAMERA_ACCOUNT", "username": "admin", "password": "ABCDEF"},
            options={"ffmpeg_arguments": ""},
        ),
    ]
    hass = SimpleNamespace(data={}, config_entries=SimpleNamespace(async_entries=lambda: entries))
    rows = discover_local_video_candidates(hass, {}, None)
    assert len(rows) == 1
    ez = rows[0]
    assert ez["brand"] == "EZVIZ"
    assert ez["host"] == "10.0.0.55"
    assert ez["path"] == "/Streaming/Channels/101"
    assert ez["sub_path"] == "/Streaming/Channels/102"
    assert ez["username"] == "admin"
    assert ez["password"] == "ABCDEF"

    opts: dict[str, Any] = {"video": {"enabled": True, "sources": {}, "lock_cameras": {}}}
    rt = SimpleNamespace(options=opts, option=lambda k, d=None: opts.get(k, d), excluded=set())
    mgr = VideoManager(hass, SimpleNamespace(options=opts, entry_id="e1"), rt, token_store=MemoryTokenStore())
    mgr._scan_done = True
    monkeypatch.setattr(mgr.xiaomi, "async_status", lambda: asyncio.sleep(0, result={"ready": False, "source": None}))
    monkeypatch.setattr("custom_components.unihome.video.manager.async_probe_host_ports", lambda *_a, **_kw: asyncio.sleep(0, result={554}))

    summary = asyncio.run(mgr.async_build_panel_summary())
    s_row = summary["sources"][0]
    assert "password" not in s_row
    assert s_row["has_password"] is True

    async def _fake_probe(url: str, timeout: float = 2.5, method: str = "DESCRIBE"):
        if "/Streaming/Channels/101" in url:
            return {"ok": False, "reachable": True, "status": 404, "reason": "Not Found", "codecs": [], "auth_required": False}
        assert "admin:ABCDEF@10.0.0.55:554/h264/ch1/main/av_stream" in url
        return {"ok": True, "reachable": True, "status": 200, "reason": "OK", "codecs": ["H264", "PCMA"], "auth_required": False}

    monkeypatch.setattr("custom_components.unihome.video.manager.async_probe_rtsp", _fake_probe)
    probe_res = asyncio.run(mgr.async_handle_ws_action("probe_source", {"config": {"id": ez["id"]}}))
    assert probe_res["ok"] is True
    assert probe_res["resolved_path"] == "/h264/ch1/main/av_stream"
    assert "ABCDEF" not in probe_res["url"]

    cam_stub = SimpleNamespace(
        entity_id="camera.ezviz",
        source_id=ez["id"],
        stream_source=lambda: asyncio.sleep(0, result="rtsp://admin:ABCDEF@10.0.0.55:554/Streaming/Channels/101"),
    )
    opts["video"]["sources"][ez["id"]] = {
        "kind": "rtsp",
        "brand": "EZVIZ",
        "host": "10.0.0.55",
        "port": 554,
        "path": "/Streaming/Channels/101",
        "username": "admin",
        "password": "ABCDEF",
        "enabled": True,
    }
    norm_urls = mgr.build_source_stream_urls(normalize_video_options(opts["video"])["sources"][ez["id"]])
    assert norm_urls == [
        "rtsp://admin:ABCDEF@10.0.0.55:554/Streaming/Channels/101",
        "rtsp://admin:ABCDEF@10.0.0.55:554/Streaming/Channels/102",
    ]

    async def _fake_probe_codecs(url: str, timeout: float = 2.5, method: str = "DESCRIBE"):
        if "/Streaming/Channels/101" in url:
            return {"ok": True, "status": 200, "codecs": ["H265", "PCMA"]}
        return {"ok": True, "status": 200, "codecs": ["H264", "PCMA"]}

    monkeypatch.setattr("custom_components.unihome.video.manager.async_probe_rtsp", _fake_probe_codecs)
    picked = asyncio.run(mgr.async_resolve_live_stream(cam_stub, offer_sdp="m=video 9 RTP/AVP 96\r\na=rtpmap:96 H264/90000\r\n"))
    assert picked == ["rtsp://admin:ABCDEF@10.0.0.55:554/Streaming/Channels/102"]
def test_xiaomi_qr_background_longpoll_and_2fa_login(monkeypatch):
    from custom_components.unihome.video.xiaomi import XiaomiVideoAuth
    from unihome.transports.cloud import LegacyAuth, TwoFactorRequired

    async def _run():
        store = MemoryTokenStore()
        xv = XiaomiVideoAuth(None, None, token_store=store, fetch_qr=lambda _u: asyncio.sleep(0, result="data:image/png;base64,QQ=="))

        poll_timeouts: list[float] = []
        gate = asyncio.Event()

        async def _fake_qr_start(self):
            return {
                "qr": "https://account.xiaomi.com/pass/qr/login?ticket=t1",
                "login_url": "https://c3.account.xiaomi.com/longPolling/login?ticket=t1",
                "lp": "https://c3.lp.account.xiaomi.com/lp/s?k=t1",
            }

        async def _fake_qr_wait(self, _lp: str, *, deadline: float, poll_timeout: float = 30.0):
            poll_timeouts.append(poll_timeout)
            assert deadline - time.monotonic() > 100.0
            await gate.wait()
            self._token = {"kind": "legacy", "user_id": "12345", "ssecurity": "c2Vj", "service_token": "c3Q="}
            await self.store.save(self._token)

        monkeypatch.setattr(LegacyAuth, "qr_start", _fake_qr_start)
        monkeypatch.setattr(LegacyAuth, "qr_wait", _fake_qr_wait)

        started = await xv.async_qr_start("cn")
        assert started["ok"] is True
        assert started["expires_in"] == 240
        res1 = await xv.async_qr_poll(started["login_id"])
        assert res1["status"] == "pending"
        assert res1["expires_in"] > 100
        assert poll_timeouts == [30.0]

        gate.set()
        res2 = await xv.async_qr_poll(started["login_id"])
        assert res2["ok"] is True
        assert res2["status"] == "confirmed"
        assert res2["ready"] is True
        assert res2["source"] == "video_qr"

        # Password login hitting TwoFactorRequired keeps password out of memory and resolves via async_verify_2fa.
        async def _fake_pwd_login(self):
            raise TwoFactorRequired("https://account.xiaomi.com/fe/service/identity/authStart?x=1")

        class _FakeResp:
            def __init__(self, body: str, *, cookies=None, headers=None, status: int = 200):
                self._body = body
                self.cookies = cookies or {}
                self.headers = headers or {}
                self.status = status
                self.url = "https://account.xiaomi.com/"

            async def text(self):
                return self._body

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_a):
                return False

        class _FakeCookie:
            def __init__(self, value: str):
                self.value = value

        class _FakeJar:
            @staticmethod
            def filter_cookies(_url):
                return {}

        class _FakeSess:
            closed = False
            cookie_jar = _FakeJar()

            def get(self, url: str, **_kw):
                if "/identity/list" in url:
                    return _FakeResp('&&&START&&&{"code":0,"flag":4}', cookies={"identity_session": _FakeCookie("id_1")})
                if "/identity/auth/verifyPhone" in url:
                    return _FakeResp('&&&START&&&{"code":0,"maskedPhone":"+86 138****0000"}')
                if "sts.api.io.mi.com" in url:
                    return _FakeResp(
                        "ok",
                        cookies={
                            "userId": _FakeCookie("9988"),
                            "cUserId": _FakeCookie("c9988"),
                            "passToken": _FakeCookie("pt_ok"),
                            "serviceToken": _FakeCookie("st_ok"),
                        },
                        headers={"Extension-Pragma": '{"ssecurity":"ssec_ok"}'},
                    )
                raise AssertionError(f"unexpected GET {url}")

            def post(self, url: str, **_kw):
                if "sendPhoneTicket" in url:
                    return _FakeResp('&&&START&&&{"code":0}')
                if "/identity/auth/verifyPhone" in url:
                    assert "ticket=123456" in url
                    return _FakeResp('&&&START&&&{"code":0,"location":"https://sts.api.io.mi.com/sts?d=1"}')
                raise AssertionError(f"unexpected POST {url}")

            async def close(self):
                self.closed = True

        monkeypatch.setattr(LegacyAuth, "login", _fake_pwd_login)
        monkeypatch.setattr(LegacyAuth, "session", lambda self: _FakeSess())

        p_res = await xv.async_password_login("13800000000", "secret-pass", "cn")
        assert p_res["ok"] is True
        assert p_res["status"] == "2fa_required"
        assert p_res["channel"] == "sms"
        assert p_res["target"] == "+86 138****0000"
        flow_obj = xv._2fa_sessions[p_res["verify_id"]]
        assert flow_obj.auth._password is None

        v_res = await xv.async_verify_2fa(p_res["verify_id"], "123456")
        assert v_res["ok"] is True
        assert v_res["status"] == "confirmed"
        assert (await store.load())["service_token"] == "st_ok"
        await xv.async_close()

    asyncio.run(_run())
def test_xiaomi_video_sleeping_cateye_wakes_and_retries_miss_get_vendor():
    from unihome.transports.cloud.api import CloudError
    from custom_components.unihome.video.xiaomi import XiaomiVideoAuth

    calls: list[tuple[str, dict[str, Any]]] = []
    miss_attempts = 0

    class _FakeApi:
        async def request_base(self, path: str, payload: dict[str, Any], **_kw) -> dict[str, Any]:
            nonlocal miss_attempts
            calls.append((path, dict(payload)))
            if path == "/home/rpc/397000173" or path == "/miotspec/action":
                return {"code": 0, "result": {}}
            if path == "/v2/device/miss_get_vendor":
                miss_attempts += 1
                if miss_attempts <= 2:
                    raise CloudError("xiaomi p2p error: rpc response code error", code=-3)
                return {
                    "code": 0,
                    "result": {
                        "public_key": "devpubhex",
                        "sign": "signhex",
                        "vendor": {"vendor": 1, "vendor_params": {"p2p_id": "TUTK_CATEYE_1"}},
                    },
                }
            raise AssertionError(f"unexpected path {path}")

    async def _run() -> None:
        xv = XiaomiVideoAuth(None, None)
        xv._api = _FakeApi()
        xv._loaded = True
        xv._wake_retry_interval_s = 0.01
        xv._post_wake_settle_s = 0.01
        url = await xv.async_build_live_p2p_url(
            did="397000173",
            model="loock.cateye.v02",
            p2p_start_action=(2, 1),
        )
        assert url.startswith("xiaomi://397000173?")
        assert "vendor=tutk" in url
        assert "uid=TUTK_CATEYE_1" in url
        assert "sign=signhex" in url
        assert miss_attempts == 3
        paths = [p for p, _ in calls]
        assert "/home/rpc/397000173" in paths
        assert "/miotspec/action" in paths

    asyncio.run(_run())
def test_g2h_dtim_sleep_probe_retries_before_raising_telnet_error(monkeypatch):
    from custom_components.unihome.video import manager as mgr_mod

    probe_calls: list[tuple[str, tuple[int, ...], float]] = []

    async def _fake_probe(host: str, ports: tuple[int, ...], timeout: float = 0.8) -> set[int]:
        probe_calls.append((host, tuple(ports), timeout))
        if len(probe_calls) == 1:
            return set()
        return {23, 554}

    monkeypatch.setattr(mgr_mod, "async_probe_host_ports", _fake_probe)

    opts = {
        "video": {
            "enabled": True,
            "sources": {
                "g2h_54_ef_44_c8_f3_0a": {
                    "kind": "g2h_ram",
                    "name": "儿童房摄像头",
                    "host": "192.0.2.76",
                    "port": 554,
                    "path": "/14",
                    "enabled": True,
                }
            },
        }
    }
    rt = SimpleNamespace(options=opts, option=lambda k, d=None: opts.get(k, d), excluded=set(), hub=SimpleNamespace(devices={}))
    mgr = VideoManager(None, SimpleNamespace(options=opts, entry_id="e1"), rt)

    class _FakeCam:
        entity_id = "camera.er_tong_fang_she_xiang_tou"
        source_id = "g2h_54_ef_44_c8_f3_0a"

        async def stream_source(self) -> str:
            return "unihome-g2h://192.0.2.76/14"

    urls = asyncio.run(mgr.async_resolve_live_stream(_FakeCam()))
    assert urls == ["rtsp://192.0.2.76:554/14"]
    assert len(probe_calls) == 2
def test_go2rtc_supervisor_uses_yaml_config_file_and_cleans_up_on_hibernate(monkeypatch):
    import aiohttp
    import stat

    launched: list[tuple[Any, ...]] = []

    class _FakeProc:
        returncode = None
        stderr = None

        def terminate(self) -> None:
            self.returncode = 0

        async def wait(self) -> int:
            return 0

    async def _fake_exec(*args: Any, **_kw: Any) -> _FakeProc:
        launched.append(args)
        return _FakeProc()

    class _FakeResp:
        status = 200

        async def __aenter__(self) -> _FakeResp:
            return self

        async def __aexit__(self, *_a: Any) -> None:
            return None

    class _FakeSession:
        closed = False

        def get(self, *_a: Any, **_kw: Any) -> _FakeResp:
            return _FakeResp()

        async def close(self) -> None:
            self.closed = True

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)
    monkeypatch.setattr(aiohttp, "UnixConnector", lambda **_kw: object())
    monkeypatch.setattr(aiohttp, "ClientSession", lambda **_kw: _FakeSession())

    sup = Go2RtcSupervisor(
        SimpleNamespace(async_create_task=asyncio.create_task, bus=None),
        binary_path="/usr/bin/go2rtc",
        ffmpeg_path="",
    )

    async def _run() -> None:
        await sup.ensure_started()
        assert len(launched) == 1
        cmd = launched[0]
        assert cmd[1] == "-c"
        cfg_arg = str(cmd[2])
        assert not cfg_arg.startswith("{")
        assert cfg_arg.endswith("go2rtc.yaml")
        cfg_path = Path(cfg_arg)
        assert cfg_path.is_file()
        assert stat.S_IMODE(cfg_path.stat().st_mode) == 0o600
        assert "unix_listen:" in cfg_path.read_text(encoding="utf-8")

        temp_dir = Path(sup._temp_dir or "")
        await sup._cleanup_process(remove_dir=False)
        assert not cfg_path.exists()
        assert temp_dir.is_dir()

        await sup.async_stop()
        assert not temp_dir.exists()

    asyncio.run(_run())
def test_go2rtc_real_binary_put_multi_source_and_delete():
    from custom_components.unihome.video.go2rtc import _find_binary

    binary = _find_binary("go2rtc", ("/opt/homebrew/bin/go2rtc", "/usr/local/bin/go2rtc", "/usr/bin/go2rtc"))
    if not binary:
        pytest.skip("go2rtc binary not installed locally")

    sup = Go2RtcSupervisor(
        SimpleNamespace(async_create_task=asyncio.create_task, bus=None),
        binary_path=binary,
        ffmpeg_path="",
    )

    async def _run() -> None:
        try:
            sources = ["rtsp://127.0.0.1:554/main", "rtsp://127.0.0.1:554/sub"]
            await sup.async_set_stream("cam_regression", sources)
            session, base_url = await sup.ensure_started()
            async with session.get(f"{base_url}/api/streams") as resp:
                assert resp.status == 200
                streams = await resp.json()
            assert "cam_regression" in streams
            producers = [p.get("url") for p in streams["cam_regression"].get("producers") or []]
            assert producers == sources

            await sup.async_delete_stream("cam_regression")
            async with session.get(f"{base_url}/api/streams") as resp:
                assert resp.status == 200
                streams_after = await resp.json()
            assert "cam_regression" not in streams_after
        finally:
            await sup.async_stop()

    asyncio.run(_run())


def test_panel_summary_deduplicates_mac_less_hap_mdns_g2h_against_saved_mac_sources(monkeypatch):
    entries = [
        SimpleNamespace(
            domain="aqara_gateway",
            entry_id="aq_corridor",
            source="user",
            disabled_by="user",
            title="Camera-Hub-G2H",
            data={"host": "10.0.0.47"},
            options={},
        ),
        SimpleNamespace(
            domain="aqara_gateway",
            entry_id="aq_living",
            source="user",
            disabled_by="user",
            title="Camera-Hub-G2H-F30A",
            data={},
            options={},
        ),
    ]
    opts: dict[str, Any] = {
        "video": {
            "enabled": True,
            "sources": {
                "g2h_aa_bb_cc_c8_ef_c0": {
                    "id": "g2h_aa_bb_cc_c8_ef_c0",
                    "kind": "g2h_ram",
                    "name": "走廊摄像头",
                    "room": "走廊",
                    "brand": "Aqara",
                    "model": "lumi.camera.gwagl02",
                    "host": "10.0.0.47",
                    "port": 554,
                    "path": "/14",
                    "mac": "AA:BB:CC:C8:EF:C0",
                    "enabled": True,
                },
                "g2h_aa_bb_cc_c8_f3_0a": {
                    "id": "g2h_aa_bb_cc_c8_f3_0a",
                    "kind": "g2h_ram",
                    "name": "客厅摄像头",
                    "room": "客厅",
                    "brand": "Aqara",
                    "model": "lumi.camera.gwagl02",
                    "host": "10.0.0.76",
                    "port": 554,
                    "path": "/14",
                    "mac": "AA:BB:CC:C8:F3:0A",
                    "enabled": True,
                },
            },
            "lock_cameras": {},
        }
    }
    rt = SimpleNamespace(options=opts, option=lambda k, d=None: opts.get(k, d), excluded=set(), hub=SimpleNamespace(devices={}))
    hass = SimpleNamespace(
        data={},
        async_create_task=lambda c: asyncio.create_task(c),
        config_entries=SimpleNamespace(async_entries=lambda: entries),
    )
    mgr = VideoManager(hass, SimpleNamespace(options=opts, entry_id="e1"), rt, token_store=MemoryTokenStore())
    mgr._scan_done = True
    mgr._direct_entities["g2h_aa_bb_cc_c8_ef_c0"] = SimpleNamespace(entity_id="camera.corridor_cam")
    mgr._direct_entities["g2h_aa_bb_cc_c8_f3_0a"] = SimpleNamespace(entity_id="camera.living_cam")
    mgr._mdns_cache = [
        {
            "id": "g2h_10_0_0_47",
            "kind": "g2h_ram",
            "name": "Aqara G2H (EFC0)",
            "brand": "Aqara",
            "model": "lumi.camera.gwagl02",
            "host": "10.0.0.47",
            "port": 554,
            "path": "/14",
            "mac": "",
            "telnet_open": True,
            "rtsp_open": False,
        },
        {
            "id": "g2h_10_0_0_76",
            "kind": "g2h_ram",
            "name": "Aqara G2H (F30A)",
            "brand": "Aqara",
            "model": "lumi.camera.gwagl02",
            "host": "10.0.0.76",
            "port": 554,
            "path": "/14",
            "mac": "",
            "telnet_open": False,
            "rtsp_open": False,
        },
    ]

    monkeypatch.setattr(mgr.xiaomi, "async_status", lambda: asyncio.sleep(0, result={"ready": False, "source": None}))
    monkeypatch.setattr(
        "custom_components.unihome.video.manager.async_probe_host_ports",
        lambda host, _ports, timeout=0.65: asyncio.sleep(0, result={23, 554} if host == "10.0.0.47" else set()),
    )

    summary = asyncio.run(mgr.async_build_panel_summary())
    sources = summary["sources"]
    assert len(sources) == 2
    by_id = {r["id"]: r for r in sources}
    assert set(by_id) == {"g2h_aa_bb_cc_c8_ef_c0", "g2h_aa_bb_cc_c8_f3_0a"}
    assert by_id["g2h_aa_bb_cc_c8_ef_c0"]["entity_id"] == "camera.corridor_cam"
    assert by_id["g2h_aa_bb_cc_c8_ef_c0"]["telnet_open"] is True
    assert by_id["g2h_aa_bb_cc_c8_ef_c0"]["rtsp_open"] is True
    assert by_id["g2h_aa_bb_cc_c8_f3_0a"]["name"] == "客厅摄像头"
    assert by_id["g2h_aa_bb_cc_c8_f3_0a"]["room"] == "客厅"
    assert by_id["g2h_aa_bb_cc_c8_f3_0a"]["entity_id"] == "camera.living_cam"
    assert all(r["configured"] is True and r["enabled"] is True for r in sources)


def test_xiaomi_smartcamera_aes_encrypted_event_still_and_refresh_action(monkeypatch):
    import base64
    from cryptography.hazmat.primitives import padding as sym_padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from custom_components.unihome.video.xiaomi import XiaomiVideoAuth

    ssecurity_raw = b"0123456789abcdef"
    ssecurity_b64 = base64.b64encode(ssecurity_raw).decode("ascii")
    jpeg_plain = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01FAKE_CAT_EYE_JPEG\xff\xd9"
    req_log: list[tuple[str, str, str | None, dict[str, Any]]] = []

    class _FakeAuth:
        async def session_token(self):
            return {"user_id": "1001", "ssecurity": ssecurity_b64, "service_token": "svc_tok"}

    class _FakeApi:
        auth = _FakeAuth()

        async def request_base(
            self,
            path: str,
            payload: dict[str, Any],
            *,
            base_url: str | None = None,
            plain_headers: bool = False,
            method: str = "POST",
            raw_bytes: bool = False,
            extra_params=None,
        ):
            req_log.append((method, path, base_url, dict(payload)))
            if path == "/common/app/get/eventlist":
                assert method == "GET"
                assert base_url == "https://business.smartcamera.api.io.mi.com"
                return {
                    "code": 0,
                    "data": {
                        "thirdPartPlayUnits": [
                            {
                                "createTime": 1760000000000,
                                "fileId": "file_abc",
                                "imgStoreId": "sto_xyz",
                            }
                        ]
                    },
                }
            if path == "/miot/camera/app/v1/img":
                assert method == "GET"
                assert raw_bytes is True
                assert base_url == "https://processor.smartcamera.api.io.mi.com"
                assert extra_params == {"yetAnotherServiceToken": "svc_tok"}
                iv = base64.b64decode(payload["segmentIv"])
                padder = sym_padding.PKCS7(128).padder()
                padded = padder.update(jpeg_plain) + padder.finalize()
                enc = Cipher(algorithms.AES(ssecurity_raw), modes.CBC(iv)).encryptor()
                return enc.update(padded) + enc.finalize()
            raise AssertionError(f"unexpected path {path}")

    async def _run():
        xv = XiaomiVideoAuth(None, None)
        xv._api = _FakeApi()
        xv._loaded = True
        img = await xv.async_get_cloud_event_still("397000173", "loock.cateye.v02")
        assert img == jpeg_plain
        assert len(req_log) == 2

        # Second cached call skips network.
        img2 = await xv.async_get_cloud_event_still("397000173", "loock.cateye.v02")
        assert img2 == jpeg_plain
        assert len(req_log) == 2

        # VideoManager refresh_still clears cache and fetches image via HA camera component.
        opts = {"video": {"enabled": True, "sources": {}, "lock_cameras": {}}}
        rt = SimpleNamespace(options=opts, option=lambda k, d=None: opts.get(k, d), excluded=set())
        hass = SimpleNamespace(data={}, async_create_task=lambda c: asyncio.create_task(c))
        mgr = VideoManager(hass, SimpleNamespace(options=opts, entry_id="e1"), rt, token_store=MemoryTokenStore())
        mgr.xiaomi = xv

        async def _fake_get_img(_h, eid, timeout=8):
            assert eid == "camera.ke_ting_zhi_neng_mao_yan"
            return SimpleNamespace(content=await xv.async_get_cloud_event_still("397000173", "loock.cateye.v02"))

        import homeassistant.components.camera as ha_cam
        monkeypatch.setattr(ha_cam, "async_get_image", _fake_get_img, raising=False)
        res = await mgr.async_handle_ws_action("refresh_still", {"config": {"entity_id": "camera.ke_ting_zhi_neng_mao_yan"}})
        assert res["ok"] is True
        assert res["has_image"] is True
        assert len(req_log) == 4

        import voluptuous as vol
        from custom_components.unihome.ws.ecosystems import ws_ecosystem_action

        raw_schema = getattr(ws_ecosystem_action, "_ws_schema", None)
        if isinstance(raw_schema, dict):
            validated = vol.Schema(raw_schema)({
                "type": "unihome/ecosystem_action",
                "protocol": "video",
                "action": "refresh_still",
                "config": {"entity_id": "camera.ke_ting_zhi_neng_mao_yan"},
            })
            assert validated["action"] == "refresh_still"

    asyncio.run(_run())


def test_go2rtc_read_frame_jpeg_reassembles_multichunk_stream_and_rejects_truncated_jpeg(monkeypatch):
    import os
    import tempfile
    import aiohttp
    from aiohttp import web
    import custom_components.unihome.video.go2rtc as go2rtc_mod
    from custom_components.unihome.video.go2rtc import Go2RtcSupervisor

    full_jpeg = b"\xff\xd8" + (b"\x44" * 96000) + b"\xff\xd9"
    trunc_jpeg = b"\xff\xd8" + (b"\x44" * 96000)
    oversize_jpeg = b"\xff\xd8" + (b"\x44" * 40000) + b"\xff\xd9"
    modes = {"full": full_jpeg, "trunc": trunc_jpeg, "oversize": oversize_jpeg}

    async def _run():
        async def _handler(request):
            src = request.query.get("src", "full")
            payload = modes[src]
            resp = web.StreamResponse(status=200, headers={"Content-Type": "image/jpeg"})
            await resp.prepare(request)
            for idx in range(0, len(payload), 8192):
                await resp.write(payload[idx : idx + 8192])
                await asyncio.sleep(0.001)
            await resp.write_eof()
            return resp

        app = web.Application()
        app.router.add_get("/api/frame.jpeg", _handler)
        runner = web.AppRunner(app)
        await runner.setup()
        with tempfile.TemporaryDirectory(prefix="g2r_", dir="/tmp") as tmpdir:
            sock_path = os.path.join(tmpdir, "g.sock")
            site = web.UnixSite(runner, sock_path)
            await site.start()
            sup = Go2RtcSupervisor(None)
            try:
                async with aiohttp.ClientSession(connector=aiohttp.UnixConnector(path=sock_path)) as sess:
                    got_full = await sup._read_frame_jpeg(sess, "http://localhost", "full")
                    assert got_full == full_jpeg
                    assert got_full.startswith(b"\xff\xd8") and got_full.endswith(b"\xff\xd9")

                    got_trunc = await sup._read_frame_jpeg(sess, "http://localhost", "trunc")
                    assert got_trunc is None

                    monkeypatch.setattr(go2rtc_mod, "_SNAPSHOT_MAX_BYTES", 32768)
                    got_over = await sup._read_frame_jpeg(sess, "http://localhost", "oversize")
                    assert got_over is None
            finally:
                await runner.cleanup()

    asyncio.run(_run())


def test_direct_rtsp_camera_flips_offline_on_dial_fail_and_recovers(monkeypatch):
    from custom_components.unihome.video import manager as vm_mod

    opts: dict[str, Any] = {
        "video": {
            "enabled": True,
            "sources": {
                "onvif_cam": {
                    "id": "onvif_cam",
                    "kind": "rtsp",
                    "name": "厨房摄像头",
                    "room": "厨房",
                    "brand": "TP-Link",
                    "model": "TL-IPC55AE",
                    "host": "192.168.1.143",
                    "port": 554,
                    "path": "/stream1",
                    "sub_path": "/stream2",
                    "mac": "68:77:24:83:2f:d9",
                    "enabled": True,
                }
            },
            "lock_cameras": {},
        }
    }
    pushed: list[tuple[str, Any]] = []
    rt = SimpleNamespace(
        options=opts,
        option=lambda k, d=None: opts.get(k, d),
        excluded=set(),
        _bridged_ha_cache={},
        _panel_subs=[object()],
        _has_panel_subs=lambda: True,
        panel_push=lambda ev, data: pushed.append((ev, data)),
    )
    mgr = VideoManager(SimpleNamespace(data={}), SimpleNamespace(options=opts, entry_id="e1"), rt, token_store=MemoryTokenStore())
    cam = SimpleNamespace(
        source_id="onvif_cam",
        entity_id="camera.chu_fang_she_xiang_tou",
        stream_source=lambda: asyncio.sleep(0, result="rtsp://192.168.1.143:554/stream1"),
    )

    # Initial unprobed RTSP state reports optimistic online=True.
    rows0 = mgr.collect_panel_device_rows(allow_recheck=False)
    assert rows0[0]["online"] is True
    assert rows0[0]["paths"][0]["available"] is True

    # Dial failure during stream resolve marks the camera offline and pushes live delta.
    monkeypatch.setattr(vm_mod, "async_probe_rtsp", lambda *_a, **_kw: asyncio.sleep(0, result={"ok": False, "status": 0}))

    async def _run() -> None:
        urls = await mgr.async_resolve_live_stream(cam, "")
        assert urls == [
            "rtsp://192.168.1.143:554/stream1",
            "rtsp://192.168.1.143:554/stream2",
        ]

    asyncio.run(_run())
    rows1 = mgr.collect_panel_device_rows(allow_recheck=False)
    assert rows1[0]["online"] is False
    assert rows1[0]["paths"][0]["available"] is False
    assert pushed[-1][0] == "device" and pushed[-1][1]["online"] is False

    # Recovering port :554 flips the camera back to online=True and pushes again.
    mgr._record_host_ports("192.168.1.143", {554}, replace_ports=(554,))
    rows2 = mgr.collect_panel_device_rows(allow_recheck=False)
    assert rows2[0]["online"] is True
    assert rows2[0]["paths"][0]["available"] is True
    assert pushed[-1][0] == "device" and pushed[-1][1]["online"] is True


def test_reconcile_saved_sources_updates_mac_matched_rtsp_dhcp_ip():
    opts: dict[str, Any] = {
        "video": {
            "enabled": True,
            "sources": {
                "onvif_68_77_24_83_2f_d9": {
                    "id": "onvif_68_77_24_83_2f_d9",
                    "kind": "rtsp",
                    "name": "厨房摄像头",
                    "brand": "TP-Link",
                    "model": "TL-IPC55AE",
                    "host": "192.168.1.143",
                    "port": 554,
                    "path": "/stream1",
                    "mac": "68:77:24:83:2f:d9",
                    "enabled": True,
                }
            },
            "lock_cameras": {},
        }
    }
    saved: list[dict[str, Any]] = []
    rt = SimpleNamespace(
        options=opts,
        option=lambda k, d=None: opts.get(k, d),
        excluded=set(),
        _bridged_ha_cache={},
    )
    mgr = VideoManager(SimpleNamespace(data={}), SimpleNamespace(options=opts, entry_id="e1"), rt, token_store=MemoryTokenStore())
    mgr._save_config = lambda cfg: saved.append(cfg)  # type: ignore[method-assign]
    mgr._mdns_cache = [
        {
            "id": "onvif_68_77_24_83_2f_d9",
            "kind": "rtsp",
            "host": "192.168.1.166",
            "port": 554,
            "path": "/stream1",
            "mac": "68:77:24:83:2f:d9",
            "rtsp_open": True,
        }
    ]
    mgr._reconcile_saved_sources()
    assert saved
    assert saved[-1]["sources"]["onvif_68_77_24_83_2f_d9"]["host"] == "192.168.1.166"
