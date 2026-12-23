"""Regression tests for S7_cc_video Round 1 fixes and R2[60] part 3."""
from __future__ import annotations

import asyncio
import base64
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

from urllib.parse import urlparse

import pytest

import custom_components.unihome.video.g2h as g2h_mod
import custom_components.unihome.video.go2rtc as go2rtc_mod
import custom_components.unihome.video.manager as vm_mod
from custom_components.unihome.video._still_cache import StillImageCache
from custom_components.unihome.video.g2h import (
    async_probe_rtsp,
    build_g2h_busybox_patch_cmd,
    build_rtsp_url,
    discover_local_video_candidates,
)
from custom_components.unihome.video.go2rtc import Go2RtcSupervisor, UniHomeWebRTCProvider
from custom_components.unihome.video.manager import VideoManager
from custom_components.unihome.video.stream_framing import packetize_h264_rtp_with_seq
from custom_components.unihome.video.xiaomi import XiaomiVideoAuth
from unihome.transports.cloud import LegacyAuth, MemoryTokenStore, TwoFactorRequired
from unihome.transports.cloud.api import CloudError


# ---------------------------------------------------------------------------
# R1[19] & R1[109] & R1[191]: RTSP percent-decoded creds & fallback body split
# ---------------------------------------------------------------------------


async def test_rtsp_probe_unquotes_special_char_creds_and_fallback_body_split(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """URL-encoded @/:/#/% credentials are decoded before Digest/Basic auth, and Python fallback strips headers."""
    monkeypatch.setattr(g2h_mod, "_native_core", lambda: None)
    seen_auth: list[str] = []

    async def _fake_send(_host: str, _port: int, raw_req: bytes, _timeout: float) -> str:
        req = raw_req.decode("utf-8", errors="ignore")
        if "Authorization:" not in req:
            return (
                "RTSP/1.0 401 Unauthorized\r\n"
                "CSeq: 1\r\n"
                'WWW-Authenticate: Basic realm="cam"\r\n'
                "\r\n"
            )
        for line in req.splitlines():
            if line.lower().startswith("authorization:"):
                seen_auth.append(line.split(":", 1)[1].strip())
        return (
            "RTSP/1.0 200 OK\r\n"
            "CSeq: 2\r\n"
            "Server: TestCam\r\n"
            "\r\n"
            "v=0\r\na=rtpmap:96 H264/90000\r\n"
        )

    monkeypatch.setattr(g2h_mod, "_send_rtsp_once", _fake_send)
    url = build_rtsp_url(
        host="192.0.2.10",
        port=554,
        path="/stream1",
        username="u@home",
        password="p@ss:123#% ",
    )
    res = await async_probe_rtsp(url, method="DESCRIBE")
    assert res["ok"] is True
    assert res["codecs"] == ["H264"]
    expected_b64 = base64.b64encode(b"u@home:p@ss:123#% ").decode()
    assert seen_auth == [f"Basic {expected_b64}"]

    # Verify LF-only separator with header text containing a=rtpmap does NOT leak into body codecs.
    async def _fake_send_lf(_host: str, _port: int, _raw_req: bytes, _timeout: float) -> str:
        return (
            "RTSP/1.0 200 OK\n"
            "CSeq: 1\n"
            "X-Noise: a=rtpmap:99 FAKEHEADER/90000\n"
            "\n"
            "v=0\na=rtpmap:96 H264/90000\n"
        )

    monkeypatch.setattr(g2h_mod, "_send_rtsp_once", _fake_send_lf)
    res_lf = await async_probe_rtsp("rtsp://192.0.2.11:554/stream1", method="DESCRIBE")
    assert res_lf["ok"] is True
    assert res_lf["codecs"] == ["H264"]


# ---------------------------------------------------------------------------
# R1[54] & R1[191]: UniHomeWebRTCProvider lifecycle hooks & standard scheme support
# ---------------------------------------------------------------------------


async def test_webrtc_provider_supports_standard_rtsp_and_lifecycle_hooks() -> None:
    """UniHomeWebRTCProvider implements HA CameraWebRTCProvider lifecycle hooks and standard RTSP check."""
    hass = SimpleNamespace(data={}, async_create_task=lambda c: asyncio.create_task(c), bus=None)
    sup = Go2RtcSupervisor(hass, binary_path="")
    prov = UniHomeWebRTCProvider(
        hass,  # type: ignore[arg-type]
        sup,
        resolve_stream=AsyncMock(return_value=["rtsp://192.0.2.20:554/stream1"]),
        on_close=AsyncMock(),
    )
    assert prov.async_is_supported("rtsp://192.0.2.20:554/stream1") is True
    assert prov.async_is_supported("onvif://192.0.2.20:80") is True

    cam = SimpleNamespace(entity_id="camera.front_door")
    await prov.async_register_camera(cam)  # type: ignore[arg-type]
    await prov.async_on_camera_prefs_update(cam)  # type: ignore[arg-type]
    await prov.async_unregister_camera(cam)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# R1[58] & R1[191]: Go2RtcSupervisor.async_get_snapshot cancellation & concurrency
# ---------------------------------------------------------------------------


async def test_go2rtc_snapshot_cancel_releases_ref_and_isolates_concurrent_streams() -> None:
    """Cancelling async_get_snapshot during cleanup never leaks _active_streams and isolates stream IDs."""
    hass = SimpleNamespace(data={}, async_create_task=lambda c: asyncio.create_task(c), bus=None)
    sup = Go2RtcSupervisor(hass, binary_path="")
    fake_session = SimpleNamespace(closed=False)
    sup.ensure_started = AsyncMock(return_value=(fake_session, "http://localhost"))  # type: ignore[method-assign]

    deleted_ids: list[str] = []
    set_ids: list[str] = []
    read_started = asyncio.Event()
    release_read = asyncio.Event()

    async def _fake_set(stream_id: str, _sources: list[str]) -> None:
        set_ids.append(stream_id)
        sup._registered_streams[stream_id] = ("rtsp://192.0.2.30/1",)

    async def _slow_read(_session: Any, _base: str, stream_id: str) -> bytes | None:
        if len(set_ids) == 1:
            read_started.set()
            await release_read.wait()
        return b"\xff\xd8" + stream_id.encode() + b"\xff\xd9"

    async def _fake_delete(stream_id: str) -> None:
        sup._registered_streams.pop(stream_id, None)
        deleted_ids.append(stream_id)

    sup.async_set_stream = _fake_set  # type: ignore[method-assign]
    sup._read_frame_jpeg = _slow_read  # type: ignore[method-assign]
    sup.async_delete_stream = _fake_delete  # type: ignore[method-assign]

    t1 = asyncio.create_task(sup.async_get_snapshot("still_cam1", ["rtsp://192.0.2.30/1"]))
    await read_started.wait()
    assert sup.active_count == 1

    # Concurrent second snapshot for the same logical stream_id gets its own isolated ID
    t2 = asyncio.create_task(sup.async_get_snapshot("still_cam1", ["rtsp://192.0.2.30/2"]))
    res2 = await t2
    assert res2 is not None
    assert len(set_ids) == 2
    assert set_ids[0] != set_ids[1]

    # Cancel first task while suspended inside _read_frame_jpeg
    t1.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t1
    await asyncio.sleep(0)
    assert sup.active_count == 0
    assert set(deleted_ids) == set(set_ids)


# ---------------------------------------------------------------------------
# R1[67] & R1[111] & R1[191]: Xiaomi 2FA SSRF guard, session close, QR grace & cache clear
# ---------------------------------------------------------------------------


async def test_xiaomi_verify_2fa_blocks_untrusted_skipurl_and_closes_session_on_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Disallowed skipUrl / Location is blocked and ClientSession is closed on error or untrusted redirect."""

    class _FakeCookie:
        def __init__(self, value: str):
            self.value = value

    class _FakeResp:
        def __init__(self, body: str, *, cookies=None, headers=None, status: int = 200):
            self._body = body
            self.cookies = cookies or {}
            self.headers = headers or {}
            self.status = status
            self.url = "https://account.xiaomi.com/"

        async def text(self) -> str:
            return self._body

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

    class _FakeJar:
        @staticmethod
        def filter_cookies(_url: Any) -> dict[str, Any]:
            return {}

    sessions: list[Any] = []
    mode = {"case": "evil_skip"}

    class _FakeSess:
        def __init__(self) -> None:
            self.closed = False
            self.cookie_jar = _FakeJar()
            self.visited: list[str] = []
            sessions.append(self)

        def get(self, url: str, **_kw: Any):
            self.visited.append(url)
            if "/identity/list" in url:
                return _FakeResp('&&&START&&&{"code":0,"flag":4}', cookies={"identity_session": _FakeCookie("id1")})
            if "/identity/auth/verifyPhone" in url:
                return _FakeResp('&&&START&&&{"code":0,"maskedPhone":"+86 138****0000"}')
            if "sts.api.io.mi.com" in url:
                if mode["case"] == "net_err":
                    raise CloudError("sts broken")
                return _FakeResp("ok", status=200)
            raise AssertionError(f"must not visit untrusted URL: {url}")

        def post(self, url: str, **_kw: Any):
            if "sendPhoneTicket" in url:
                return _FakeResp('&&&START&&&{"code":0}')
            if "/identity/auth/verifyPhone" in url:
                if mode["case"] == "evil_skip":
                    return _FakeResp(
                        '&&&START&&&{"code":0,"location":"https://sts.api.io.mi.com/sts?skipUrl=https%3A%2F%2Fevil.example%2Fsteal"}'
                    )
                return _FakeResp('&&&START&&&{"code":0,"location":"https://sts.api.io.mi.com/sts?d=1"}')
            raise AssertionError(f"unexpected POST {url}")

        async def close(self) -> None:
            self.closed = True

    async def _fake_pwd_login(self: Any) -> None:
        raise TwoFactorRequired("https://account.xiaomi.com/fe/service/identity/authStart?x=1")

    def _fake_session(self: Any) -> _FakeSess:
        if getattr(self, "_session", None) is None:
            self._session = _FakeSess()
        return self._session

    monkeypatch.setattr(LegacyAuth, "login", _fake_pwd_login)
    monkeypatch.setattr(LegacyAuth, "session", _fake_session)

    xv = XiaomiVideoAuth(None, None, token_store=MemoryTokenStore())
    p1 = await xv.async_password_login("13800000000", "pw", "cn")
    assert p1["status"] == "2fa_required"
    v1 = await xv.async_verify_2fa(p1["verify_id"], "123456")
    assert v1["ok"] is False
    assert p1["verify_id"] not in xv._2fa_sessions
    assert sessions[-1].closed is True
    assert not any((urlparse(u).hostname or "").endswith("evil.example") for u in sessions[-1].visited)

    mode["case"] = "net_err"
    p2 = await xv.async_password_login("13800000000", "pw", "cn")
    with pytest.raises(CloudError, match="sts broken"):
        await xv.async_verify_2fa(p2["verify_id"], "123456")
    assert p2["verify_id"] not in xv._2fa_sessions
    assert sessions[-1].closed is True


async def test_xiaomi_qr_confirmed_grace_period_and_clears_still_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Confirmed QR sessions survive past deadline for claim grace and login clears negative still cache."""
    now = {"t": 1000.0}
    monkeypatch.setattr("custom_components.unihome.video.xiaomi.time.monotonic", lambda: now["t"])

    async def _fake_qr_start(self: Any) -> dict[str, str]:
        return {"qr": "https://account.xiaomi.com/qr", "login_url": "", "lp": "lp1"}

    async def _fake_qr_wait(self: Any, _lp: str, *, deadline: float, poll_timeout: float = 30.0) -> None:
        self._token = {"kind": "legacy", "user_id": "123", "ssecurity": "ssec", "service_token": "st"}
        await self.store.save(self._token)

    monkeypatch.setattr(LegacyAuth, "qr_start", _fake_qr_start)
    monkeypatch.setattr(LegacyAuth, "qr_wait", _fake_qr_wait)

    xv = XiaomiVideoAuth(None, None, token_store=MemoryTokenStore(), fetch_qr=lambda _u: asyncio.sleep(0, result="qr"))
    # Seed negative still cache entry
    xv._still.put("did_neg", None, now["t"])
    assert xv._still.get("did_neg", now["t"]) == (True, None)

    started = await xv.async_qr_start("cn")
    await asyncio.sleep(0)
    flow = xv._qr_sessions[started["login_id"]]
    assert flow.state == "confirmed"

    # Advance clock past QR deadline (within 60s grace) -> async_qr_poll must still claim it!
    now["t"] = flow.deadline + 5.0
    polled = await xv.async_qr_poll(started["login_id"])
    assert polled["ok"] is True
    assert polled["status"] == "confirmed"
    assert xv._still.get("did_neg", now["t"]) == (False, None)
    await xv.async_close()


# ---------------------------------------------------------------------------
# R1[108]: discover_local_video_candidates entry isolation, query & creds
# ---------------------------------------------------------------------------


def test_discover_local_video_candidates_isolated_and_preserves_query_and_creds() -> None:
    """One malformed entry must not break discovery; URL query params and percent-encoded creds are preserved."""
    bad_entry = SimpleNamespace(
        domain="generic",
        entry_id="bad_1",
        source="user",
        disabled_by=None,
        title="Broken Cam",
        data={"host": "192.0.2.50", "stream_source": "rtsp://192.0.2.50:notaport/live"},
        options={},
    )
    good_entry = SimpleNamespace(
        domain="generic",
        entry_id="good_1",
        source="user",
        disabled_by=None,
        title="Doorway Cam",
        data={
            "stream_source": "rtsp://u%40cam:p%40ss%3A1@192.0.2.51:8554/cam/realmonitor?channel=1&subtype=0",
        },
        options={},
    )
    hass = SimpleNamespace(config_entries=SimpleNamespace(async_entries=lambda: [bad_entry, good_entry]))
    rows = discover_local_video_candidates(hass, {}, None)
    by_host = {r["host"]: r for r in rows}
    assert "192.0.2.50" in by_host
    assert by_host["192.0.2.50"]["port"] == 554
    assert "192.0.2.51" in by_host
    g = by_host["192.0.2.51"]
    assert g["port"] == 8554
    assert g["path"] == "/cam/realmonitor?channel=1&subtype=0"
    assert g["username"] == "u@cam"
    assert g["password"] == "p@ss:1"


# ---------------------------------------------------------------------------
# R1[110]: EZVIZ still fallback, refresh_still scrub, probe_source host/keep_password
# ---------------------------------------------------------------------------


async def test_manager_ezviz_still_fallback_refresh_scrub_and_probe_password_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opts: dict[str, Any] = {
        "video": {
            "enabled": True,
            "sources": {
                "ez1": {
                    "id": "ez1",
                    "kind": "rtsp",
                    "name": "EZVIZ Cam",
                    "host": "192.0.2.60",
                    "port": 554,
                    "path": "/Streaming/Channels/101",
                    "username": "admin",
                    "password": "secret_saved_pw",
                    "enabled": True,
                }
            },
            "lock_cameras": {},
        }
    }
    rt = SimpleNamespace(options=opts, option=lambda k, d=None: opts.get(k, d), excluded=set())
    hass = SimpleNamespace(data={}, async_create_task=lambda c: asyncio.create_task(c))
    mgr = VideoManager(hass, SimpleNamespace(options=opts, entry_id="e1"), rt, token_store=MemoryTokenStore())

    probed_urls: list[str] = []

    async def _fake_probe(url: str, **_kw: Any) -> dict[str, Any]:
        probed_urls.append(url)
        if "/Streaming/Channels/101" in url:
            return {"ok": False, "reachable": True, "status": 404}
        return {"ok": True, "reachable": True, "status": 200, "codecs": ["H264"]}

    snap_urls: list[list[str]] = []

    async def _fake_snap(_sid: str, urls: list[str]) -> bytes:
        snap_urls.append(list(urls))
        return b"\xff\xd8EZVIZ\xff\xd9"

    monkeypatch.setattr(vm_mod, "async_probe_rtsp", _fake_probe)
    mgr.supervisor.async_get_snapshot = _fake_snap  # type: ignore[method-assign]

    still = await mgr.async_get_direct_still("ez1")
    assert still == b"\xff\xd8EZVIZ\xff\xd9"
    assert any("/h264/ch1/main/av_stream" in u for u in snap_urls[0])

    # refresh_still scrubs credentials from exception message
    import homeassistant.components.camera as ha_cam

    async def _boom_img(_hass: Any, _eid: str, timeout: int = 8) -> Any:
        raise RuntimeError("failed rtsp://admin:secret_saved_pw@192.0.2.60:554/stream1")

    monkeypatch.setattr(ha_cam, "async_get_image", _boom_img, raising=False)
    ref_res = await mgr.async_handle_ws_action("refresh_still", {"config": {"entity_id": "camera.ez1"}})
    assert ref_res["ok"] is False
    assert "secret_saved_pw" not in ref_res["error"]

    # probe_source must NOT reuse saved password if keep_password=False or host changed
    probed_urls.clear()
    await mgr.async_handle_ws_action(
        "probe_source",
        {"config": {"id": "ez1", "host": "192.0.2.60", "password": "", "keep_password": False}},
    )
    assert "secret_saved_pw" not in probed_urls[-1]

    probed_urls.clear()
    await mgr.async_handle_ws_action(
        "probe_source",
        {"config": {"id": "ez1", "host": "192.0.2.61", "keep_password": True}},
    )
    assert "secret_saved_pw" not in probed_urls[-1]


# ---------------------------------------------------------------------------
# R1[156]: WebRTC close-all race & _flush_candidates exception safety
# ---------------------------------------------------------------------------


async def test_webrtc_close_all_during_ws_send_does_not_double_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hass = SimpleNamespace(data={}, async_create_task=lambda c: asyncio.create_task(c), bus=None)
    sup = Go2RtcSupervisor(hass, binary_path="")
    sup.ensure_started = AsyncMock(return_value=(SimpleNamespace(closed=False), "http://localhost"))  # type: ignore[method-assign]
    sup.async_set_stream = AsyncMock()  # type: ignore[method-assign]
    sup.async_delete_stream = AsyncMock()  # type: ignore[method-assign]

    send_entered = asyncio.Event()
    send_unblock = asyncio.Event()
    cleanup_calls: list[str] = []

    class _FakeWsClient:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            self._cb = None

        def subscribe(self, cb: Any) -> None:
            self._cb = cb

        async def send(self, _msg: Any) -> None:
            send_entered.set()
            await send_unblock.wait()
            raise RuntimeError("ws closed during teardown")

        async def close(self) -> None:
            send_unblock.set()

    fake_ws_mod = SimpleNamespace(
        Go2RtcWsClient=_FakeWsClient,
        WebRTCAnswer=lambda sdp: SimpleNamespace(sdp=sdp),
        WebRTCCandidate=lambda cand: SimpleNamespace(candidate=cand),
        WebRTCOffer=lambda sdp, ice=None: SimpleNamespace(sdp=sdp),
        WsError=lambda err: SimpleNamespace(error=err),
    )
    monkeypatch.setattr(go2rtc_mod, "_get_ws_primitives", lambda: (
        fake_ws_mod.Go2RtcWsClient,
        fake_ws_mod.WebRTCAnswer,
        fake_ws_mod.WebRTCCandidate,
        fake_ws_mod.WebRTCOffer,
        fake_ws_mod.WsError,
    ))

    prov = UniHomeWebRTCProvider(
        hass,  # type: ignore[arg-type]
        sup,
        resolve_stream=AsyncMock(return_value=["rtsp://192.0.2.70/1"]),
        on_close=AsyncMock(),
    )
    orig_cleanup = prov.handle_async_webrtc_cleanup

    async def _tracked_cleanup(*args: Any, **kwargs: Any) -> None:
        cleanup_calls.append(str(kwargs.get("session_id") or ""))
        await orig_cleanup(*args, **kwargs)

    prov.handle_async_webrtc_cleanup = _tracked_cleanup  # type: ignore[method-assign]
    cam = SimpleNamespace(
        entity_id="camera.race",
        async_get_webrtc_client_configuration=lambda: SimpleNamespace(
            configuration=SimpleNamespace(ice_servers=[])
        ),
    )

    offer_task = asyncio.create_task(
        prov.async_handle_async_webrtc_offer(cam, "v=0\r\nm=video 9\r\n", "sess_race", lambda _m: None)  # type: ignore[arg-type]
    )
    await send_entered.wait()
    await prov.async_close_all_sessions()
    await offer_task
    assert cleanup_calls == ["sess_race"]
    assert sup.active_count == 0


async def test_webrtc_flush_candidates_exception_does_not_leak_unretrieved_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hass = SimpleNamespace(data={}, async_create_task=lambda c: asyncio.create_task(c), bus=None)
    sup = Go2RtcSupervisor(hass, binary_path="")
    sup.ensure_started = AsyncMock(return_value=(SimpleNamespace(closed=False), "http://localhost"))  # type: ignore[method-assign]
    sup.async_set_stream = AsyncMock()  # type: ignore[method-assign]
    sup.async_delete_stream = AsyncMock()  # type: ignore[method-assign]

    monkeypatch.setattr(go2rtc_mod, "_CANDIDATE_DELAY_S", 0.0)
    callbacks: list[Any] = []

    class _FakeWsClient:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            pass

        def subscribe(self, cb: Any) -> None:
            callbacks.append(cb)

        async def send(self, _msg: Any) -> None:
            return None

        async def close(self) -> None:
            return None

    Ans = lambda sdp: SimpleNamespace(sdp=sdp)  # noqa: E731
    Cand = lambda cand: SimpleNamespace(candidate=cand)  # noqa: E731
    Offer = lambda sdp, ice=None: SimpleNamespace(sdp=sdp)  # noqa: E731
    Err = lambda err: SimpleNamespace(error=err)  # noqa: E731

    class _Go2RtcCand:
        def __init__(self, cand: str) -> None:
            self.candidate = cand

    class _Go2RtcAns:
        def __init__(self, sdp: str) -> None:
            self.sdp = sdp

    class _Go2RtcErr:
        def __init__(self, error: str) -> None:
            self.error = error

    monkeypatch.setattr(
        go2rtc_mod,
        "_get_ws_primitives",
        lambda: (_FakeWsClient, _Go2RtcAns, _Go2RtcCand, Offer, _Go2RtcErr),
    )
    _unused = (Ans, Cand, Err)
    del _unused

    prov = UniHomeWebRTCProvider(
        hass,  # type: ignore[arg-type]
        sup,
        resolve_stream=AsyncMock(return_value=["rtsp://192.0.2.71/1"]),
        on_close=AsyncMock(),
    )
    cam = SimpleNamespace(
        entity_id="camera.flush_err",
        async_get_webrtc_client_configuration=lambda: SimpleNamespace(
            configuration=SimpleNamespace(ice_servers=[])
        ),
    )

    def _send_msg(msg: Any) -> None:
        if hasattr(msg, "candidate"):
            raise RuntimeError("ws send_message failed")

    await prov.async_handle_async_webrtc_offer(cam, "v=0\r\nm=video 9\r\n", "sess_flush", _send_msg)  # type: ignore[arg-type]
    cb = callbacks[0]
    cb(_Go2RtcCand("candidate:1 1 UDP 2130706431 192.0.2.71 50000 typ host"))
    cb(_Go2RtcAns("v=0\r\n"))
    flush_task = prov._sessions["sess_flush"].flush_task
    assert flush_task is not None
    await flush_task
    assert flush_task.exception() is None
    await prov.async_close_all_sessions()


# ---------------------------------------------------------------------------
# R1[213]: _still_cache max_entries<=0, build_g2h_busybox_patch_cmd MD5 check, stream_framing
# ---------------------------------------------------------------------------


def test_still_cache_zero_max_entries_and_g2h_md5_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    cache = StillImageCache(ttl_s=60.0, neg_ttl_s=60.0, max_entries=0, max_bytes=1024)
    cache.put("k1", b"\xff\xd8\xff\xd9", 100.0)
    cache.put("k2", None, 100.0)
    assert cache.cache == {}
    assert cache.total_bytes == 0

    monkeypatch.setattr(g2h_mod, "_native_core", lambda: None)
    with pytest.raises(ValueError, match="32 ASCII hex"):
        build_g2h_busybox_patch_cmd(100, 10, expected_md5="not-a-valid-md5")
    valid_cmd = build_g2h_busybox_patch_cmd(100, 10, expected_md5="0123456789abcdef0123456789abcdef")
    assert "0123456789abcdef0123456789abcdef" in valid_cmd

    pkts, next_seq = packetize_h264_rtp_with_seq(b"\x65" + b"\x11" * 2000, mtu=100, seq_start=10)
    assert len(pkts) >= 2
    assert next_seq == (10 + len(pkts)) & 0xFFFF


# ---------------------------------------------------------------------------
# R2[60] part 3: VideoManager.resolve_lock_camera_entity area matching priority
# ---------------------------------------------------------------------------


def test_resolve_lock_camera_entity_explicit_and_same_room_priority(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """resolve_lock_camera_entity honors explicit mapping, matches area via entity/device, and prefers cateye/doorbell."""
    import homeassistant.helpers.area_registry as ar
    import homeassistant.helpers.device_registry as dr
    import homeassistant.helpers.entity_registry as er

    areas = {
        "area_entry": SimpleNamespace(id="area_entry", name="玄关"),
        "area_living": SimpleNamespace(id="area_living", name="客厅"),
    }
    devices = {
        "dev_generic": SimpleNamespace(id="dev_generic", area_id="area_entry", model="generic.cam"),
        "dev_doorbell": SimpleNamespace(id="dev_doorbell", area_id="area_entry", model="loock.doorbell.v1"),
        "dev_living": SimpleNamespace(id="dev_living", area_id="area_living", model="loock.cateye.v2"),
    }
    class _FakeEntityMap(dict):
        def get_entries_for_config_entry_id(self, _cid: str) -> list[Any]:
            return []

    entities = _FakeEntityMap({
        "camera.entry_generic": SimpleNamespace(entity_id="camera.entry_generic", device_id="dev_generic", area_id=None),
        "camera.entry_doorbell": SimpleNamespace(entity_id="camera.entry_doorbell", device_id="dev_doorbell", area_id=None),
        "camera.entry_maoyan": SimpleNamespace(entity_id="camera.entry_maoyan", device_id=None, area_id="area_entry"),
        "camera.living_cateye": SimpleNamespace(entity_id="camera.living_cateye", device_id="dev_living", area_id=None),
    })
    states = [
        SimpleNamespace(entity_id="light.entry_bulb"),
        SimpleNamespace(entity_id="camera.living_cateye"),
        SimpleNamespace(entity_id="camera.entry_generic"),
        SimpleNamespace(entity_id="camera.entry_doorbell"),
    ]

    monkeypatch.setattr(ar, "async_get", lambda _h: SimpleNamespace(async_get_area=areas.get), raising=False)
    monkeypatch.setattr(dr, "async_get", lambda _h: SimpleNamespace(async_get=devices.get), raising=False)
    monkeypatch.setattr(
        er,
        "async_get",
        lambda _h: SimpleNamespace(
            async_get=entities.get,
            entities=entities,
            get_entries_for_config_entry_id=lambda _cid: [],
        ),
        raising=False,
    )

    hass = SimpleNamespace(
        data={},
        states=SimpleNamespace(async_all=lambda domain=None: [s for s in states if domain is None or s.entity_id.startswith(f"{domain}.")]),
        async_create_task=lambda c: asyncio.create_task(c),
    )
    opts: dict[str, Any] = {
        "video": {
            "enabled": True,
            "sources": {},
            "lock_cameras": {"lock.explicit": "camera.explicit_override"},
        }
    }
    rt = SimpleNamespace(options=opts, option=lambda k, d=None: opts.get(k, d), excluded=set())
    mgr = VideoManager(hass, SimpleNamespace(options=opts, entry_id="e1"), rt, token_store=MemoryTokenStore())

    # 1. Explicit pairing wins
    assert mgr.resolve_lock_camera_entity("lock.explicit", "玄关") == "camera.explicit_override"
    # 2. Empty room returns ""
    assert mgr.resolve_lock_camera_entity("lock.other", "") == ""
    # 3. Same-room doorbell/cateye model beats generic camera in same area
    assert mgr.resolve_lock_camera_entity("lock.other", "玄关") == "camera.entry_doorbell"

    # 4. When only entity-level area_id matches and entity_id contains "mao_yan", score=0 beats generic
    states[:] = [
        SimpleNamespace(entity_id="camera.entry_generic"),
        SimpleNamespace(entity_id="camera.entry_maoyan"),
    ]
    # Note: entity_id has "maoyan" not "mao_yan" -> test "mao_yan" explicitly
    entities["camera.entry_mao_yan"] = SimpleNamespace(entity_id="camera.entry_mao_yan", device_id=None, area_id="area_entry")
    states[:] = [
        SimpleNamespace(entity_id="camera.entry_generic"),
        SimpleNamespace(entity_id="camera.entry_mao_yan"),
    ]
    assert mgr.resolve_lock_camera_entity("lock.other", "玄关") == "camera.entry_mao_yan"
    # 5. Unmatched room returns ""
    assert mgr.resolve_lock_camera_entity("lock.other", "卧室") == ""


def test_discover_local_video_candidates_handles_three_tuple_identifiers_and_connections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """3-tuple HomeKit bridge identifiers and connections must not raise ValueError."""
    from homeassistant.helpers import device_registry as dr

    from custom_components.unihome.video.g2h import discover_local_video_candidates

    devices = [
        SimpleNamespace(
            id="hk_bridge_1",
            config_entries={"entry_hk"},
            identifiers={("homekit", "entry_hk", "homekit.bridge")},
            connections={("mac", "aa:bb:cc:dd:ee:ff", "extra_field")},
            name="HASS Bridge:21064",
            name_by_user=None,
            model=None,
            area_id=None,
            configuration_url=None,
        ),
        SimpleNamespace(
            id="onvif_cam_1",
            config_entries={"entry_onvif"},
            identifiers={("onvif", "00:11:22:33:44:55")},
            connections={("mac", "00:11:22:33:44:55")},
            name="Porch ONVIF",
            name_by_user=None,
            model="IPC",
            area_id=None,
            configuration_url=None,
        ),
    ]
    entries = [
        SimpleNamespace(
            entry_id="entry_onvif",
            domain="onvif",
            source="user",
            disabled_by=None,
            title="Porch ONVIF",
            data={"host": "192.168.1.77", "port": 80},
            options={},
        ),
    ]
    monkeypatch.setattr(dr, "async_get", lambda _hass: SimpleNamespace(devices={"hk_bridge_1": devices[0], "onvif_cam_1": devices[1]}))
    from homeassistant.helpers import area_registry as ar

    def _boom_ar(_hass: Any) -> Any:
        raise TypeError("area_registry unavailable")

    monkeypatch.setattr(ar, "async_get", _boom_ar)
    hass = SimpleNamespace(
        data={},
        config_entries=SimpleNamespace(async_entries=lambda: entries),
    )

    cands = discover_local_video_candidates(hass, {}, None)
    assert any(c.get("host") == "192.168.1.77" and c.get("mac") == "00:11:22:33:44:55" for c in cands)


async def test_xm_qr_start_handles_three_tuple_identifiers_and_connections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Clicking Xiaomi QR login (`xm_qr_start`) must not fail on 3-tuple device_registry entries."""
    from homeassistant.helpers import device_registry as dr

    hk_dev = SimpleNamespace(
        id="hk_bridge_1",
        config_entries={"entry_hk"},
        identifiers={("homekit", "entry_hk", "homekit.bridge")},
        connections={("mac", "aa:bb:cc:dd:ee:ff", "extra_field")},
        name="HASS Bridge:21064",
        name_by_user=None,
        model=None,
        area_id=None,
        configuration_url=None,
    )
    monkeypatch.setattr(dr, "async_get", lambda _hass: SimpleNamespace(devices={"hk_bridge_1": hk_dev}))
    opts: dict[str, Any] = {
        "cloud_region": "cn",
        "video": {"enabled": True, "sources": {}, "lock_cameras": {}},
    }
    rt = SimpleNamespace(options=opts, option=lambda k, d=None: opts.get(k, d), excluded=set())
    hass = SimpleNamespace(
        data={},
        states=SimpleNamespace(async_all=lambda domain=None: []),
        config_entries=SimpleNamespace(async_entries=lambda: []),
        async_create_task=lambda c: asyncio.create_task(c),
        async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
    )
    mgr = VideoManager(hass, SimpleNamespace(options=opts, entry_id="e1"), rt, token_store=MemoryTokenStore())
    monkeypatch.setattr(
        mgr.xiaomi,
        "async_qr_start",
        AsyncMock(return_value={"status": "qr", "login_id": "lid-1", "qr_url": "https://account.xiaomi.com/qr"}),
    )
    monkeypatch.setattr(mgr.xiaomi, "async_status", AsyncMock(return_value={"logged_in": False}))
    monkeypatch.setattr(mgr.archive, "async_status", AsyncMock(return_value={"enabled": False}))

    res = await mgr.async_handle_ws_action("xm_qr_start", {})
    assert res["status"] == "qr"
    assert res["login_id"] == "lid-1"
    assert "video" in res and isinstance(res["video"]["sources"], list)
