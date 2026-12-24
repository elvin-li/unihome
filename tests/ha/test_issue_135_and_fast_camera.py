"""Regression tests for Issue #135 zero-blocking _split_loader and fast camera WebRTC startup."""
from __future__ import annotations

import asyncio
import builtins
import importlib.util
import io
import os
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace
from typing import Any

if importlib.util.find_spec("homeassistant") is None:
    sys.path.insert(0, str(Path(__file__).resolve().parent / "stubs"))

import custom_components.unihome as ha_pkg
import custom_components.unihome._split_loader as ha_split_loader
from custom_components.unihome.video._still_cache import StillImageCache
import custom_components.unihome.video.go2rtc as go2rtc_mod
from custom_components.unihome.video.go2rtc import (
    Go2RtcSupervisor,
    UniHomeWebRTCProvider,
    _FallbackWebRTCAnswer,
    _FallbackWebRTCCandidate,
    _FallbackWebRTCOffer,
    _FallbackWsError,
    _filter_go2rtc_ice_servers,
)
import custom_components.unihome.video.manager as mgr_mod
from custom_components.unihome.video.manager import (
    VideoManager,
    _AQARA_PRO_URL_TTL_S,
    _G2H_RTSP_READY_TTL_S,
    _RTSP_CODECS_TTL_S,
    _effective_supervisor_idle_ttl,
)
from custom_components.unihome.video.xiaomi import XiaomiVideoAuth
import unihome._split_loader as core_split_loader
from unihome.core import entities as core_entities_mod


def _make_runtime(video_opts: dict[str, Any] | None = None) -> tuple[Any, Any, Any]:
    opts: dict[str, Any] = {"video": video_opts or {"enabled": True, "idle_ttl_s": 45, "sources": {}}}
    hass = SimpleNamespace(
        data={},
        states=SimpleNamespace(get=lambda _eid: None),
        bus=None,
        async_create_task=asyncio.create_task,
    )
    entry = SimpleNamespace(entry_id="entry_fast_cam", options=opts, data={})
    runtime = SimpleNamespace(
        options=opts,
        option=lambda k, d=None: opts.get(k, d),
        excluded=set(),
        _stopped=False,
        _panel_subs=set(),
        _bridged_ha_cache={},
    )
    return hass, entry, runtime


def test_issue_135_prewarm_all_splits_and_zero_event_loop_io(monkeypatch: Any) -> None:
    repo_root = os.path.abspath(str(Path(__file__).resolve().parents[2]))
    ha_go2rtc_file = os.path.abspath(str(Path(repo_root) / "custom_components" / "unihome" / "video" / "go2rtc.py"))
    core_entities_file = os.path.abspath(str(core_entities_mod.__file__))

    ha_pkg._preload_entry_imports(
        need_lan_brands=False,
        need_haier=False,
        need_ai=False,
        need_ha_ble=False,
        need_macos_ble=False,
        need_cid=False,
    )
    warmed = ha_split_loader.prewarm_all_splits(force=True)
    assert warmed >= 220
    assert len(ha_split_loader._CODE_CACHE) >= 115
    assert len(core_split_loader._CODE_CACHE) >= 113

    async def _exercise_inside_event_loop() -> None:
        loop_tid = threading.get_ident()
        real_open = builtins.open
        real_io_open = io.open
        real_stat = os.stat

        def _is_repo_target(file_arg: Any) -> bool:
            if isinstance(file_arg, int):
                return False
            try:
                p = os.path.abspath(os.fspath(file_arg))
            except Exception:
                return False
            return p.startswith(repo_root)

        def _guarded_open(file: Any, *args: Any, **kwargs: Any) -> Any:
            if threading.get_ident() == loop_tid and _is_repo_target(file):
                raise RuntimeError(f"Issue #135 regression: blocking open({file!r}) on event loop")
            return real_open(file, *args, **kwargs)

        def _guarded_io_open(file: Any, *args: Any, **kwargs: Any) -> Any:
            if threading.get_ident() == loop_tid and _is_repo_target(file):
                raise RuntimeError(f"Issue #135 regression: blocking io.open({file!r}) on event loop")
            return real_io_open(file, *args, **kwargs)

        def _guarded_stat(path: Any, *args: Any, **kwargs: Any) -> Any:
            if (
                threading.get_ident() == loop_tid
                and _is_repo_target(path)
                and str(os.fspath(path)).endswith(".py")
            ):
                raise RuntimeError(f"Issue #135 regression: blocking os.stat({path!r}) on event loop")
            return real_stat(path, *args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(builtins, "open", _guarded_open)
            mp.setattr(io, "open", _guarded_io_open)
            mp.setattr(os, "stat", _guarded_stat)

            # 1. Warm cache hits execute with zero open() AND zero os.stat() on event loop
            ha_ns: dict[str, Any] = {
                "__file__": ha_go2rtc_file,
                "__name__": "custom_components.unihome.video._warm_check",
            }
            ha_ns.update(go2rtc_mod.__dict__)
            ha_split_loader.load_split_part("_go2rtc_part_2", ha_ns)
            assert callable(ha_ns.get("_filter_go2rtc_ice_servers"))

            core_ns: dict[str, Any] = {
                "__file__": core_entities_file,
                "__name__": "unihome.core._warm_check",
            }
            core_ns.update(core_entities_mod.__dict__)
            core_split_loader.load_split_part("_entities_part_3", core_ns)
            assert "Platform" in core_ns

            # Preloaded entity/converter imports inside event loop perform zero disk syscalls
            from unihome.ble import catalog as _ble_cat  # noqa: F401
            from unihome.core.entities import build_entities as _be  # noqa: F401
            from unihome.transports.gateway_root.converters import mgl03 as _mgl  # noqa: F401
            from unihome.transports.gateway_root.converters import zigbee as _zg  # noqa: F401

            # 2. Simulated cold cache miss inside event loop offloads I/O to worker thread (0 loop open/stat)
            ha_split_loader._CODE_CACHE.clear()
            core_split_loader._CODE_CACHE.clear()
            ha_split_loader._PREWARMED_ROOTS.clear()
            core_split_loader._PREWARMED_ROOTS.clear()

            cold_ns: dict[str, Any] = dict(ha_ns)
            ha_split_loader.load_split_part("_go2rtc_part_2", cold_ns)
            assert callable(cold_ns.get("_filter_go2rtc_ice_servers"))

            cold_core_ns: dict[str, Any] = dict(core_ns)
            core_split_loader.load_split_part("_entities_part_3", cold_core_ns)
            assert "Platform" in cold_core_ns

            rewarmed = ha_split_loader.prewarm_all_splits(force=True)
            assert rewarmed >= 220

    asyncio.run(_exercise_inside_event_loop())


def test_go2rtc_filter_ice_servers_strips_public_stun_keeps_turn(monkeypatch: Any) -> None:
    stun_dict = {"urls": ["stun:stun.home-assistant.io:3478"]}
    stun_obj = SimpleNamespace(urls="STUN:stun.l.google.com:19302")
    turn_dict = {"urls": ["turn:relay.example.com:3478?transport=udp"], "username": "u", "credential": "p"}
    turns_obj = SimpleNamespace(urls=["stun:stun.home-assistant.io:3478", "turns:relay.example.com:5349"])

    assert _filter_go2rtc_ice_servers(None) == []
    assert _filter_go2rtc_ice_servers([stun_dict, stun_obj]) == []
    assert _filter_go2rtc_ice_servers([stun_dict, turn_dict, turns_obj]) == [turn_dict, turns_obj]

    sent_offers: list[Any] = []

    class _FakeWsClient:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            self._cb: Any = None

        def subscribe(self, cb: Any) -> None:
            self._cb = cb

        async def send(self, msg: Any) -> None:
            sent_offers.append(msg)
            if self._cb is not None and isinstance(msg, _FallbackWebRTCOffer):
                self._cb(_FallbackWebRTCAnswer("v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\n"))

        async def close(self) -> None:
            return None

    monkeypatch.setattr(
        go2rtc_mod,
        "_get_ws_primitives",
        lambda: (
            _FakeWsClient,
            _FallbackWebRTCAnswer,
            _FallbackWebRTCCandidate,
            _FallbackWebRTCOffer,
            _FallbackWsError,
        ),
    )

    async def _run_offer() -> None:
        hass, _entry, _rt = _make_runtime()
        sup = SimpleNamespace(
            running=True,
            _binary_override="",
            async_set_stream=lambda *_a, **_kw: asyncio.sleep(0),
            async_delete_stream=lambda *_a, **_kw: asyncio.sleep(0),
            ensure_started=lambda: asyncio.sleep(0, result=(object(), "unix://go2rtc")),
            acquire_stream_ref=lambda: None,
            release_stream_ref=lambda: None,
            touch=lambda: None,
        )
        provider = UniHomeWebRTCProvider(
            hass,
            sup,  # type: ignore[arg-type]
            resolve_stream=lambda _cam: asyncio.sleep(0, result=["rtsp://10.0.0.20:554/stream1"]),
            on_close=lambda _cam: asyncio.sleep(0),
            get_stream_codecs=lambda _cam: ("H264",),
        )
        cam = SimpleNamespace(
            entity_id="camera.living_room",
            async_get_webrtc_client_configuration=lambda: SimpleNamespace(
                configuration=SimpleNamespace(ice_servers=[stun_dict])
            ),
        )
        msgs: list[Any] = []
        await provider.async_handle_async_webrtc_offer(
            cam,
            "v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\n",
            "sess_stun_strip",
            msgs.append,
        )
        await provider.async_close_all_sessions()

        assert len(sent_offers) == 1
        assert sent_offers[0].ice_servers == []

    asyncio.run(_run_offer())


def test_supervisor_combined_binary_lookup_and_effective_idle_ttl(monkeypatch: Any) -> None:
    assert _effective_supervisor_idle_ttl(45) == 300.0
    assert _effective_supervisor_idle_ttl(45.0) == 300.0
    assert _effective_supervisor_idle_ttl(120) == 120.0
    assert _effective_supervisor_idle_ttl(5) == 15.0

    hass, entry, runtime = _make_runtime({"enabled": True, "idle_ttl_s": 45, "sources": {}})
    vm = VideoManager(hass, entry, runtime)
    assert vm.config()["idle_ttl_s"] == 45
    assert vm.supervisor.idle_ttl_s == 300.0

    blocking_calls: list[str] = []

    async def _fake_run_blocking(_hass: Any, fn: Any, *args: Any) -> Any:
        blocking_calls.append(getattr(fn, "__name__", "fn"))
        return fn(*args)

    monkeypatch.setattr(go2rtc_mod, "run_blocking", _fake_run_blocking)
    monkeypatch.setattr(go2rtc_mod, "_find_binary", lambda name, _cands: f"/usr/bin/{name}")

    async def _run() -> None:
        sup = Go2RtcSupervisor(hass)
        await sup.async_warmup_binaries()
        assert len(blocking_calls) == 1
        b, f = await sup._resolve_binaries()
        assert (b, f) == ("/usr/bin/go2rtc", "/usr/bin/ffmpeg")
        assert len(blocking_calls) == 1

    asyncio.run(_run())


def test_live_stream_cancels_inflight_still_without_evicting_cached_still(monkeypatch: Any) -> None:
    rtsp_main = "rtsp://10.0.0.55:554/stream1"

    async def _run() -> None:
        cache = StillImageCache(ttl_s=300.0, neg_ttl_s=60.0, max_entries=8, max_bytes=1024 * 1024)
        cache.put("cam1", b"\xff\xd8cached\xff\xd9", time.monotonic())
        cancelled = False

        async def _slow_snap() -> bytes | None:
            nonlocal cancelled
            try:
                await asyncio.sleep(10.0)
                return b"late"
            except asyncio.CancelledError:
                cancelled = True
                raise

        t = asyncio.create_task(_slow_snap())
        await asyncio.sleep(0)
        cache.inflight["cam1"] = t
        assert cache.cancel_inflight_only("cam1") is True
        await asyncio.gather(t, return_exceptions=True)
        assert cancelled is True
        hit, payload = cache.get("cam1", time.monotonic())
        assert hit is True and payload == b"\xff\xd8cached\xff\xd9"

        hass, entry, runtime = _make_runtime(
            {
                "enabled": True,
                "idle_ttl_s": 45,
                "sources": {
                    "cam1": {
                        "id": "cam1",
                        "enabled": True,
                        "kind": "rtsp",
                        "host": "10.0.0.55",
                        "port": 554,
                        "path": "/stream1",
                    }
                },
            }
        )
        vm = VideoManager(hass, entry, runtime)
        monkeypatch.setattr(
            mgr_mod,
            "async_probe_rtsp",
            lambda *_a, **_kw: asyncio.sleep(0, result={"ok": True, "status": 200, "codecs": ("H264",)}),
        )
        snap_task = asyncio.create_task(asyncio.sleep(10.0))
        await asyncio.sleep(0)
        vm._direct_still.inflight["cam1"] = snap_task
        cam = SimpleNamespace(
            entity_id="camera.cam1",
            source_id="cam1",
            stream_source=lambda: asyncio.sleep(0, result=rtsp_main),
        )
        urls = await vm.async_resolve_live_stream(cam)
        await asyncio.gather(snap_task, return_exceptions=True)
        assert snap_task.cancelled()
        assert urls[0] == rtsp_main
        await vm.async_stop()

    asyncio.run(_run())


def test_rtsp_codecs_6h_swr_g2h_30m_ready_g2h_pro_1h_swr_and_xiaomi_fast_wake(monkeypatch: Any) -> None:
    assert _RTSP_CODECS_TTL_S == 21600.0
    assert _G2H_RTSP_READY_TTL_S == 1800.0
    assert _AQARA_PRO_URL_TTL_S == 3600.0

    rtsp_url = "rtsp://10.0.0.88:554/ch1"

    async def _run() -> None:
        hass, entry, runtime = _make_runtime(
            {
                "enabled": True,
                "idle_ttl_s": 45,
                "sources": {
                    "g2h_bed": {
                        "id": "g2h_bed",
                        "enabled": True,
                        "kind": "g2h_ram",
                        "host": "10.0.0.76",
                        "port": 554,
                        "path": "/14",
                    },
                    "nvr_1": {
                        "id": "nvr_1",
                        "enabled": True,
                        "kind": "rtsp",
                        "host": "10.0.0.88",
                        "port": 554,
                        "path": "/ch1",
                    },
                },
            }
        )
        vm = VideoManager(hass, entry, runtime)
        vm._started = True

        xauth = XiaomiVideoAuth(hass, runtime)
        assert xauth._wake_retry_interval_s == 0.35
        assert xauth._post_wake_settle_s == 0.12

        vm._record_host_ports("10.0.0.76", {23, 554}, replace_ports=(23, 554), push=False)
        ready_rem = vm._g2h_rtsp_ready_until.get("10.0.0.76", 0.0) - time.monotonic()
        assert 1790.0 < ready_rem <= 1800.5
        vm._record_host_ports("10.0.0.76", {23}, replace_ports=(23, 554), push=False)
        assert "10.0.0.76" not in vm._g2h_rtsp_ready_until

        probe_calls = 0
        release_probe = asyncio.Event()

        async def _fake_probe(_url: str, **_kw: Any) -> dict[str, Any]:
            nonlocal probe_calls
            probe_calls += 1
            await release_probe.wait()
            return {"ok": True, "status": 200, "codecs": ("H264", "AAC")}

        monkeypatch.setattr(mgr_mod, "async_probe_rtsp", _fake_probe)
        now = time.monotonic()
        vm._rtsp_codecs_cache[rtsp_url] = (now + 20000.0, ("H264",), 200)
        c1 = await vm._async_get_rtsp_codecs(rtsp_url)
        c2 = await vm._async_get_rtsp_codecs(rtsp_url)
        assert c1 == (("H264",), 200)
        assert c2 == (("H264",), 200)
        assert len(vm._bg_refresh_tasks) == 1
        await asyncio.sleep(0)
        assert probe_calls == 1

        release_probe.set()
        await asyncio.sleep(0.02)
        assert len(vm._bg_refresh_tasks) == 0
        cached_entry = vm._rtsp_codecs_cache[rtsp_url]
        assert len(cached_entry) == 3
        assert cached_entry[1] == ("H264", "AAC")
        assert cached_entry[2] == 200

        release_probe.clear()
        vm._rtsp_codecs_cache[rtsp_url] = (time.monotonic() + 19000.0, ("H264",), 200)
        await vm._async_get_rtsp_codecs(rtsp_url)
        assert len(vm._bg_refresh_tasks) == 1
        await vm.async_stop()
        assert len(vm._bg_refresh_tasks) == 0

    asyncio.run(_run())
