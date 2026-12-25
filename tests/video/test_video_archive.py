"""Unit tests for Xiaomi SmartCamera event clip local archiving, pruning, and media source."""
from __future__ import annotations



import asyncio
import base64
import importlib
import json
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from custom_components.unihome.video import (
    DEFAULT_ARCHIVE_OPTIONS,
    VideoManager,
    normalize_archive_options,
    parse_hls_playlist,
    resolve_archive_dir,
)
from custom_components.unihome.video.archive import (
    EVENT_CLIP_SAVED,
    build_clip_stem,
    decrypt_aes_cbc_pkcs7,
    delete_clip_sync,
    is_xiaomi_archive_candidate,
    prune_archive_sync,
)
from unihome.core.spec import DeviceSpec, SpecService, Urn
from unihome.core.types import DeviceInfo, TransportKind
from unihome.transports.cloud import MemoryTokenStore
def _encrypt_aes_cbc_pkcs7(plain: bytes, key: bytes, iv: bytes) -> bytes:
    pad_len = 16 - (len(plain) % 16)
    padded = plain + bytes([pad_len]) * pad_len
    enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    return enc.update(padded) + enc.finalize()
def _make_fake_hass(config_dir: Path) -> Any:
    fired_events: list[tuple[str, dict[str, Any]]] = []
    entries: list[Any] = []

    async def _async_add_executor_job(fn: Any, *args: Any, **kwargs: Any) -> Any:
        return fn(*args, **kwargs)

    return SimpleNamespace(
        config=SimpleNamespace(
            config_dir=str(config_dir),
            path=lambda *parts: str(config_dir.joinpath(*parts)),
            media_dirs={"local": str(config_dir / "media")},
        ),
        data={},
        bus=SimpleNamespace(async_fire=lambda name, data: fired_events.append((name, dict(data)))),
        fired_events=fired_events,
        config_entries=SimpleNamespace(
            async_loaded_entries=lambda _domain: list(entries),
            _entries=entries,
            async_update_entry=lambda entry, options=None: setattr(entry, "options", dict(options or {})),
        ),
        async_add_executor_job=_async_add_executor_job,
    )
def test_normalize_archive_options_bounds_and_dedup() -> None:
    norm0 = normalize_archive_options(None)
    assert norm0 == DEFAULT_ARCHIVE_OPTIONS
    assert norm0["enabled"] is False

    norm = normalize_archive_options({
        "enabled": True,
        "storage_dir": "  /Volumes/Cache/clips\x00  ",
        "max_mb": 10,
        "max_days": 99999,
        "max_files": -5,
        "poll_interval_s": 12,
        "devices": ["397000173", "", "397000173", "1002"],
        "save_thumbnail": False,
    })
    assert norm["enabled"] is True
    assert norm["storage_dir"] == "/Volumes/Cache/clips"
    assert norm["max_mb"] == 50
    assert norm["max_days"] == 3650
    assert norm["max_files"] == 0
    assert norm["poll_interval_s"] == 60
    assert norm["devices"] == ["397000173", "1002"]
    assert norm["save_thumbnail"] is False
def test_resolve_archive_dir_rejects_unsafe_paths(tmp_path: Path) -> None:
    cfg_dir = tmp_path / "ha_cfg"
    cfg_dir.mkdir()
    (cfg_dir / ".storage").mkdir()
    hass = _make_fake_hass(cfg_dir)

    assert resolve_archive_dir(hass, "") == (cfg_dir / "media" / "unihome_clips").resolve()

    custom = tmp_path / "sd_clips"
    resolved = resolve_archive_dir(hass, str(custom), validate_writable=True)
    assert resolved == custom.resolve()
    assert resolved.is_dir()

    for bad in ("/", "/etc", str(cfg_dir), str(cfg_dir / ".storage"), str(cfg_dir / ".storage" / "clips")):
        with pytest.raises(ValueError):
            resolve_archive_dir(hass, bad)
def test_parse_hls_playlist_and_aes_cbc_roundtrip() -> None:
    key1 = b"0123456789abcdef"
    key1_b64 = base64.b64encode(key1).decode("ascii")
    iv_hex = "00112233445566778899aabbccddeeff"
    m3u8 = (
        "#EXTM3U\n"
        "#EXT-X-VERSION:7\n"
        "#EXT-X-MEDIA-SEQUENCE:5\n"
        f'#EXT-X-KEY:METHOD=AES-128,URI="https://app.processor.smartcamera.api.io.mi.com/common/app/play/v1/key?did=1",IV=0x{iv_hex}\n'
        "#EXTINF:1.4,\n"
        "https://app.processor.smartcamera.api.io.mi.com/common/app/play/v1/file.mp4?s=1\n"
        "#EXT-X-DISCONTINUITY\n"
        f'#EXT-X-KEY:METHOD=AES-128,URI="data:text/plain;base64,{key1_b64}"\n'
        "#EXTINF:4.2,\n"
        "/common/app/play/v1/file.mp4?s=2\n"
        "#EXT-X-ENDLIST\n"
    )
    segs = parse_hls_playlist(m3u8, base_url="https://app.processor.smartcamera.api.io.mi.com")
    assert len(segs) == 2
    assert segs[0].key_method == "AES-128"
    assert segs[0].iv == bytes.fromhex(iv_hex)
    assert segs[1].sequence == 6
    assert segs[1].iv == (6).to_bytes(16, "big")
    assert segs[1].url == "https://app.processor.smartcamera.api.io.mi.com/common/app/play/v1/file.mp4?s=2"

    payload = b"\x00\x00\x00\x20ftypisom\x00\x00\x02\x00" + b"abcd" * 5
    enc = _encrypt_aes_cbc_pkcs7(payload, key1, bytes.fromhex(iv_hex))
    assert decrypt_aes_cbc_pkcs7(enc, key1, bytes.fromhex(iv_hex)) == payload

    with pytest.raises(ValueError):
        decrypt_aes_cbc_pkcs7(enc, b"short", bytes.fromhex(iv_hex))
    with pytest.raises(ValueError):
        decrypt_aes_cbc_pkcs7(enc[:-1], key1, bytes.fromhex(iv_hex))
def test_is_xiaomi_archive_candidate_filters_plain_locks() -> None:
    cateye = DeviceInfo(did="397000173", model="loock.cateye.v02", name="智能猫眼", online=True)
    lock_only = DeviceInfo(did="1084760744", model="lumi.lock.bmcn04", name="入户门锁", online=True)
    lock_v5 = DeviceInfo(did="blt.3.fcl201abc", model="loock.lock.fcl201", name="鹿客智能锁V5 Max", online=True)
    fcl201_spec = DeviceSpec(
        urn=Urn.parse("urn:miot-spec-v2:device:lock:0000A038:loock-fcl201:1"),
        services={
            2: SpecService(siid=2, urn=Urn.parse("urn:miot-spec-v2:service:lock:00007855:loock-fcl201:1")),
            7: SpecService(siid=7, urn=Urn.parse("urn:miot-spec-v2:service:video-doorbell:00007863:loock-fcl201:1")),
            9: SpecService(siid=9, urn=Urn.parse("urn:miot-spec-v2:service:p2p-stream:00007881:loock-fcl201:1")),
        },
    )
    assert not hasattr(fcl201_spec.services[7], "type")

    assert is_xiaomi_archive_candidate("397000173", cateye, [TransportKind.CLOUD_HTTP], None) is True
    assert is_xiaomi_archive_candidate("1084760744", lock_only, [TransportKind.CLOUD_HTTP], None) is False
    assert is_xiaomi_archive_candidate("blt.3.plainlock", lock_only, [TransportKind.CLOUD_HTTP], None) is False
    # BLE+Wi-Fi video smart lock with real DeviceSpec (SpecService has .name/.urn, no .type)
    assert is_xiaomi_archive_candidate("1099001122", lock_v5, [TransportKind.CLOUD_HTTP], fcl201_spec) is True
    assert is_xiaomi_archive_candidate("blt.3.fcl201abc", lock_v5, [TransportKind.CLOUD_HTTP], fcl201_spec) is True
    # Pure BLE-only device (no cloud transport) must remain excluded
    assert is_xiaomi_archive_candidate("blt.3.fcl201abc", lock_v5, [TransportKind.BLE], fcl201_spec) is False
    assert is_xiaomi_archive_candidate("blt.3.abc", cateye, [TransportKind.BLE], None) is False
    # Non-Xiaomi ecosystem prefixes must remain excluded
    assert is_xiaomi_archive_candidate("esphome:cam1", cateye, [TransportKind.CLOUD_HTTP], fcl201_spec) is False
    assert is_xiaomi_archive_candidate("haier:cam1", cateye, [TransportKind.CLOUD_HTTP], fcl201_spec) is False
def test_prune_and_delete_archive_preserve_user_files(tmp_path: Path) -> None:
    root = tmp_path / "clips"
    d_dir = root / "397000173"
    d_dir.mkdir(parents=True)

    # Unrelated user file & symlink must never be deleted by prune_archive_sync
    user_note = d_dir / "notes.txt"
    user_note.write_text("keep me", encoding="utf-8")
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"X" * 1024)
    sym = d_dir / "20261218_120000_sym1.mp4"
    os.symlink(outside, sym)

    now_ms = int(time.time() * 1000)
    stems = [
        (now_ms - 40 * 86_400_000, build_clip_stem(now_ms - 40 * 86_400_000, "old1")),
        (now_ms - 3 * 3600_000, build_clip_stem(now_ms - 3 * 3600_000, "mid1")),
        (now_ms - 2 * 3600_000, build_clip_stem(now_ms - 2 * 3600_000, "mid2")),
        (now_ms - 1 * 3600_000, build_clip_stem(now_ms - 1 * 3600_000, "new1")),
    ]
    for c_ms, stem in stems:
        (d_dir / f"{stem}.mp4").write_bytes(b"M" * (600 * 1024))
        (d_dir / f"{stem}.jpg").write_bytes(b"\xff\xd8JPG")
        (d_dir / f"{stem}.json").write_text(json.dumps({"create_time_ms": c_ms, "file_id": stem}), encoding="utf-8")

    # Enforce max_days=30 and max_mb=1 (~1024 KB cap -> drops old1 by age, then mid1/mid2 by size, keeping new1)
    res = prune_archive_sync(root, max_mb=1, max_days=30, max_files=0)
    assert res["deleted"] == 3
    assert res["clip_count"] == 1
    assert (d_dir / f"{stems[-1][1]}.mp4").is_file()
    assert user_note.is_file()
    assert sym.is_symlink()
    assert outside.is_file()

    # Traversal / invalid filename rejected; valid clip deleted
    with pytest.raises(ValueError):
        delete_clip_sync(root, "../etc", f"{stems[-1][1]}.mp4")
    with pytest.raises(ValueError):
        delete_clip_sync(root, "397000173", "notes.txt")
    assert delete_clip_sync(root, "397000173", f"{stems[-1][1]}.mp4") is True
    assert not (d_dir / f"{stems[-1][1]}.mp4").exists()
    assert not (d_dir / f"{stems[-1][1]}.jpg").exists()
@pytest.mark.asyncio
async def test_video_archive_sync_downloads_decrypts_dedups_and_fires_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    clip_dir = tmp_path / "sd_clips"
    hass = _make_fake_hass(cfg_dir)

    opts = {
        "video": {
            "enabled": True,
            "idle_ttl_s": 45,
            "sources": {},
            "lock_cameras": {},
            "archive": {
                "enabled": True,
                "storage_dir": str(clip_dir),
                "max_mb": 512,
                "max_days": 30,
                "max_files": 0,
                "devices": [],
                "poll_interval_s": 300,
                "save_thumbnail": True,
            },
        }
    }
    entry = SimpleNamespace(entry_id="e1", options=opts)
    cateye = DeviceInfo(did="397000173", model="loock.cateye.v02", name="智能猫眼", online=True)
    hub = SimpleNamespace(
        devices={"397000173": cateye},
        sources=lambda _d: [TransportKind.CLOUD_HTTP],
        spec_for=lambda _d: None,
    )
    rt = SimpleNamespace(
        options=opts,
        option=lambda k, d=None: opts.get(k, d),
        hub=hub,
        excluded=set(),
        manager=SimpleNamespace(
            known={"397000173_camera"},
            _known_by_did={"397000173": {"397000173_camera"}},
            objects={"397000173_camera": SimpleNamespace(did="397000173", entity_id="camera.cat")},
        ),
    )
    mgr = VideoManager(hass, entry, rt, token_store=MemoryTokenStore())
    rt.attached_video = mgr
    hass.config_entries._entries.append(SimpleNamespace(entry_id="e1", runtime_data=rt))

    key = b"1234567890abcdef"
    iv = bytes.fromhex("11112222333344445555666677778888")
    seg0_plain = b"\x00\x00\x00\x20ftypisomseg0data"
    seg1_plain = b"\x00\x00\x00\x20ftypisomseg1data"
    seg0_enc = _encrypt_aes_cbc_pkcs7(seg0_plain, key, iv)
    seg1_enc = _encrypt_aes_cbc_pkcs7(seg1_plain, key, iv)

    key_url = "https://app.processor.smartcamera.api.io.mi.com/common/app/play/v1/key?did=397000173"
    seg0_url = "https://app.processor.smartcamera.api.io.mi.com/common/app/play/v1/file.mp4?s=0"
    seg1_url = "https://app.processor.smartcamera.api.io.mi.com/common/app/play/v1/file.mp4?s=1"
    m3u8_text = (
        "#EXTM3U\n"
        f'#EXT-X-KEY:METHOD=AES-128,URI="{key_url}",IV=0x{iv.hex()}\n'
        "#EXTINF:2.0,\n"
        f"{seg0_url}\n"
        "#EXT-X-DISCONTINUITY\n"
        "#EXTINF:3.0,\n"
        f"{seg1_url}\n"
        "#EXT-X-ENDLIST\n"
    )

    now_ms = int(time.time() * 1000)
    mgr.xiaomi.is_ready = lambda: True  # type: ignore[method-assign]
    mgr.xiaomi.async_list_cloud_events = AsyncMock(  # type: ignore[method-assign]
        return_value=[
            {
                "did": "397000173",
                "model": "loock.cateye.v02",
                "file_id": "fid_incomplete",
                "img_store_id": "img0",
                "event_type": "Pass",
                "create_time_ms": now_ms - 5_000,
                "duration_s": 1.0,
                "is_alarm": True,
                "is_over": False,
                "expire_time_ms": now_ms + 86_400_000,
            },
            {
                "did": "397000173",
                "model": "loock.cateye.v02",
                "file_id": "fid_done_1",
                "img_store_id": "img1",
                "event_type": "Pass:Stay",
                "create_time_ms": now_ms - 60_000,
                "duration_s": 5.0,
                "is_alarm": True,
                "is_over": True,
                "expire_time_ms": now_ms + 86_400_000,
            },
        ]
    )
    mgr.xiaomi.async_fetch_cloud_event_m3u8 = AsyncMock(return_value=m3u8_text)  # type: ignore[method-assign]
    mgr.xiaomi.async_download_cloud_still_by_id = AsyncMock(return_value=b"\xff\xd8JPEG\xff\xd9")  # type: ignore[method-assign]

    # Mock ffmpeg availability + subprocess_exec so test works even without ffmpeg on PATH
    mgr.supervisor._ffmpeg_checked = True
    mgr.supervisor._ffmpeg = "/usr/bin/ffmpeg"

    async def _fake_exec(*cmd: str, **_kw: Any) -> Any:
        out_path = Path(cmd[-1])
        list_idx = cmd.index("-i") + 1
        list_path = Path(cmd[list_idx])
        combined = bytearray()
        for line in list_path.read_text(encoding="utf-8").splitlines():
            if line.startswith("file '") and line.endswith("'"):
                combined.extend((list_path.parent / line[6:-1]).read_bytes())
        out_path.write_bytes(bytes(combined))

        class _Proc:
            returncode = 0

            async def communicate(self) -> tuple[bytes, bytes]:
                return b"", b""

            def kill(self) -> None:
                pass

            async def wait(self) -> int:
                return 0

        return _Proc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)

    class _Resp:
        def __init__(self, body: bytes) -> None:
            self.status = 200
            self.headers: dict[str, str] = {}
            self.content = SimpleNamespace(read=AsyncMock(side_effect=[body, b""]))

        async def __aenter__(self) -> _Resp:
            return self

        async def __aexit__(self, *_a: Any) -> bool:
            return False

    blobs = {key_url: key, seg0_url: seg0_enc, seg1_url: seg1_enc}
    fake_session = SimpleNamespace(get=lambda url, **_kw: _Resp(blobs[url]))

    res1 = await mgr.archive.async_sync(session=fake_session)
    assert res1["ok"] is True
    assert res1["saved"] == 1
    assert res1["skipped"] == 1  # recent is_over=False event deferred
    assert res1["errors"] == 0

    clips = await mgr.archive.async_list_clips(signed=False)
    assert len(clips) == 1
    assert clips[0]["did"] == "397000173"
    assert clips[0]["event_type"] == "Pass:Stay"
    assert clips[0]["has_thumb"] is True
    assert Path(clip_dir / "397000173" / clips[0]["filename"]).read_bytes() == seg0_plain + seg1_plain

    assert len(hass.fired_events) == 1
    ev_name, ev_data = hass.fired_events[0]
    assert ev_name == EVENT_CLIP_SAVED
    assert ev_data["entity_id"] == "camera.cat"
    assert ev_data["media_content_id"].startswith("media-source://unihome/clips/397000173/")
    assert "ssecurity" not in json.dumps(ev_data)

    lc = mgr.archive.last_clip("397000173")
    assert lc is not None and lc["media_content_id"] == ev_data["media_content_id"]

    # Second run deduplicates fid_done_1 without re-downloading
    res2 = await mgr.archive.async_sync(session=fake_session)
    assert res2["saved"] == 0
    assert res2["skipped"] == 2

    await mgr.archive.async_stop()
    await mgr.xiaomi.async_close()
@pytest.mark.asyncio
async def test_unihome_media_source_browse_and_resolve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    clip_dir = tmp_path / "sd_clips"
    hass = _make_fake_hass(cfg_dir)

    opts = {
        "video": {
            "enabled": True,
            "idle_ttl_s": 45,
            "sources": {},
            "lock_cameras": {},
            "archive": {
                "enabled": True,
                "storage_dir": str(clip_dir),
                "max_mb": 512,
                "max_days": 30,
                "max_files": 0,
                "devices": [],
                "poll_interval_s": 300,
                "save_thumbnail": True,
            },
        }
    }
    entry = SimpleNamespace(entry_id="e1", options=opts)
    rt = SimpleNamespace(
        options=opts,
        option=lambda k, d=None: opts.get(k, d),
        hub=SimpleNamespace(devices={}, sources=lambda _d: (), spec_for=lambda _d: None),
        excluded=set(),
    )
    mgr = VideoManager(hass, entry, rt, token_store=MemoryTokenStore())
    rt.attached_video = mgr
    hass.config_entries._entries.append(SimpleNamespace(entry_id="e1", runtime_data=rt))

    c_ms = 1797554419000
    stem = build_clip_stem(c_ms, "clip42")
    d_dir = clip_dir / "397000173"
    d_dir.mkdir(parents=True)
    (d_dir / f"{stem}.mp4").write_bytes(b"MP4DATA")
    (d_dir / f"{stem}.jpg").write_bytes(b"\xff\xd8JPG\xff\xd9")
    (d_dir / f"{stem}.json").write_text(
        json.dumps({"name": "智能猫眼", "event_type": "Pass", "create_time_ms": c_ms, "duration_s": 6.5}),
        encoding="utf-8",
    )

    # Stub HA media_source + media_player classes cleanly for offline unit test
    import homeassistant.components.media_player as mp_mod
    monkeypatch.setattr(mp_mod, "BrowseError", RuntimeError, raising=False)
    monkeypatch.setattr(mp_mod, "MediaClass", SimpleNamespace(DIRECTORY="directory", VIDEO="video"), raising=False)
    monkeypatch.setattr(mp_mod, "MediaType", SimpleNamespace(VIDEO="video"), raising=False)

    ms_mod = ModuleType("homeassistant.components.media_source")

    class _Unresolvable(Exception):
        pass

    class _BrowseMediaSource:
        def __init__(self, **kw: Any) -> None:
            for k, v in kw.items():
                setattr(self, k, v)

    class _MediaSource:
        def __init__(self, domain: str) -> None:
            self.domain = domain

    @dataclass
    class _PlayMedia:
        url: str
        mime_type: str
        path: Path | None = field(kw_only=True, default=None)

    class _MediaSourceItem:
        def __init__(self, identifier: str) -> None:
            self.identifier = identifier

    ms_mod.BrowseMediaSource = _BrowseMediaSource  # type: ignore[attr-defined]
    ms_mod.MediaSource = _MediaSource  # type: ignore[attr-defined]
    ms_mod.MediaSourceItem = _MediaSourceItem  # type: ignore[attr-defined]
    ms_mod.PlayMedia = _PlayMedia  # type: ignore[attr-defined]
    ms_mod.Unresolvable = _Unresolvable  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "homeassistant.components.media_source", ms_mod)

    sys.modules.pop("custom_components.unihome.media_source", None)
    uh_ms = importlib.import_module("custom_components.unihome.media_source")
    source = await uh_ms.async_get_media_source(hass)

    root_browse = await source.async_browse_media(_MediaSourceItem(""))
    assert len(root_browse.children) == 1
    assert root_browse.children[0].identifier == "clips/397000173"
    assert root_browse.children[0].title == "智能猫眼"

    dev_browse = await source.async_browse_media(_MediaSourceItem("clips/397000173"))
    assert len(dev_browse.children) == 1
    assert dev_browse.children[0].can_play is True
    assert dev_browse.children[0].identifier == f"clips/397000173/{stem}.mp4"

    play = await source.async_resolve_media(_MediaSourceItem(f"clips/397000173/{stem}.mp4"))
    assert play.url == f"/api/unihome/video/clip/397000173/{stem}.mp4"
    assert play.mime_type == "video/mp4"
    assert play.path == (d_dir / f"{stem}.mp4").resolve()

    with pytest.raises(_Unresolvable):
        await source.async_resolve_media(_MediaSourceItem("clips/397000173/../../etc/passwd"))
    with pytest.raises(_Unresolvable):
        await source.async_resolve_media(_MediaSourceItem("clips/397000173/20261218_000000_missing.mp4"))

    await mgr.xiaomi.async_close()
def test_normalize_archive_selection_mode_and_overrides() -> None:
    d_all = normalize_archive_options({"enabled": True, "devices": []})
    assert d_all["selection_mode"] == "all"
    assert d_all["device_overrides"] == {}

    d_sel = normalize_archive_options({"enabled": True, "devices": ["cam1"]})
    assert d_sel["selection_mode"] == "selected"
    assert d_sel["devices"] == ["cam1"]

    d_empty_sel = normalize_archive_options({"enabled": True, "selection_mode": "selected", "devices": []})
    assert d_empty_sel["selection_mode"] == "selected"
    assert d_empty_sel["devices"] == []

    d_ov = normalize_archive_options({
        "device_overrides": {
            "cam1": {"max_mb": 10, "max_days": 5, "max_files": 20},
            "cam_blank": {"max_mb": "", "max_days": "", "max_files": ""},
            "": {"max_mb": 500},
        }
    })
    assert d_ov["device_overrides"] == {"cam1": {"max_mb": 50, "max_days": 5, "max_files": 20}}
def test_prune_archive_sync_per_device_overrides_and_global_cap(tmp_path: Path) -> None:
    root = tmp_path / "clips"
    now_ms = int(time.time() * 1000)

    def _mk(did: str, age_days: int, size_bytes: int, fid: str) -> Path:
        d = root / did
        d.mkdir(parents=True, exist_ok=True)
        ts = now_ms - age_days * 86_400_000
        stem = build_clip_stem(ts, fid)
        p = d / f"{stem}.mp4"
        p.write_bytes(b"x" * size_bytes)
        (d / f"{stem}.json").write_text(json.dumps({"create_time_ms": ts, "file_id": fid}), encoding="utf-8")
        return p

    old_a = _mk("cam_a", 10, 100, "a1")  # dropped by cam_a max_days=3
    mid_a = _mk("cam_a", 1, 100, "a2")   # dropped by cam_a max_files=1
    new_a = _mk("cam_a", 0, 100, "a3")   # kept
    old_b = _mk("cam_b", 10, 100, "b1")  # global max_days=30 allows, kept after pass 1
    new_b = _mk("cam_b", 0, 100, "b2")   # kept

    res = prune_archive_sync(
        root,
        max_mb=2048,
        max_days=30,
        max_files=2,
        device_overrides={"cam_a": {"max_days": 3, "max_files": 1}},
    )
    assert res["deleted"] == 3
    assert not old_a.exists() and not mid_a.exists() and new_a.exists()
    assert not old_b.exists() and new_b.exists()

    # Per-device max_mb cap
    root2 = tmp_path / "clips_mb"
    (root2 / "cam_c").mkdir(parents=True)
    for i, age in enumerate((3, 2, 1)):
        ts = now_ms - age * 1000
        stem = build_clip_stem(ts, f"c{i}")
        (root2 / "cam_c" / f"{stem}.mp4").write_bytes(b"y" * (700 * 1024))
        (root2 / "cam_c" / f"{stem}.json").write_text(json.dumps({"create_time_ms": ts, "file_id": f"c{i}"}))
    # max_mb=50 global, no override drops; with 1 MB override on cam_c, keep newest 1 clip (<1 MB vs 2*700 KB)
    # Since minimum clamped MB is 50 MB in normalize, direct prune_archive_sync accepts arbitrary MB=1
    res_mb = prune_archive_sync(root2, max_mb=2048, max_days=30, max_files=0, device_overrides={"cam_c": {"max_mb": 1}})
    assert res_mb["deleted"] == 2
    assert res_mb["clip_count"] == 1
@pytest.mark.asyncio
async def test_per_device_target_ws_actions_hydration_delete_and_entity_lookup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    clip_dir = tmp_path / "sd_clips"
    hass = _make_fake_hass(cfg_dir)

    opts = {
        "video": {
            "enabled": True,
            "idle_ttl_s": 45,
            "sources": {},
            "lock_cameras": {},
            "archive": {
                "enabled": False,
                "storage_dir": str(clip_dir),
                "max_mb": 512,
                "max_days": 30,
                "max_files": 0,
                "selection_mode": "selected",
                "devices": [],
                "poll_interval_s": 300,
                "save_thumbnail": True,
            },
        }
    }
    entry = SimpleNamespace(entry_id="e1", options=opts)
    cam1 = DeviceInfo(did="397000173", model="loock.cateye.v02", name="猫眼", online=True)
    cam2 = DeviceInfo(did="1002", model="isa.camera.hlc7", name="客厅", online=True)
    non_xm = DeviceInfo(did="esphome:abc", model="g2h", name="ESP", online=True)

    writes: list[str] = []
    ent_cat = SimpleNamespace(did="397000173", entity_id="camera.cat", async_write_ha_state=lambda: writes.append("cat"))
    hub = SimpleNamespace(
        devices={"397000173": cam1, "1002": cam2, "esphome:abc": non_xm},
        sources=lambda _d: [TransportKind.CLOUD_HTTP],
        spec_for=lambda _d: None,
    )
    rt = SimpleNamespace(
        options=opts,
        option=lambda k, d=None: entry.options.get(k, d),
        hub=hub,
        excluded=set(),
        manager=SimpleNamespace(
            known={"397000173_camera"},
            _known_by_did={"397000173": {"397000173_camera"}},
            objects={"397000173_camera": ent_cat},
        ),
    )
    mgr = VideoManager(hass, entry, rt, token_store=MemoryTokenStore())
    rt.attached_video = mgr
    hass.config_entries._entries.append(SimpleNamespace(entry_id="e1", runtime_data=rt))

    # _target_entries: selected + [] => empty; only_did rejects non-Xiaomi
    assert mgr.archive._target_entries() == []
    assert mgr.archive._target_entries(only_did="esphome:abc") == []
    assert mgr.archive._find_camera_entity_id("397000173") == "camera.cat"

    # Seed clips for cam1 + removed cam99 to test startup hydration & archived_only_devices
    now_ms = int(time.time() * 1000)
    for idx, (did, name, fid, ts) in enumerate([
        ("397000173", "猫眼", "f_old", now_ms - 10_000),
        ("397000173", "猫眼", "f_new", now_ms - 5_000),
        ("99999", "旧门铃", "f_gone", now_ms - 8_000),
    ]):
        dd = clip_dir / did
        dd.mkdir(parents=True, exist_ok=True)
        stem = build_clip_stem(ts, fid)
        (dd / f"{stem}.mp4").write_bytes(b"MP4" * (idx + 1))
        (dd / f"{stem}.json").write_text(
            json.dumps({"did": did, "name": name, "file_id": fid, "event_type": "Pass", "create_time_ms": ts, "duration_s": 4.0}),
            encoding="utf-8",
        )

    await mgr.archive._ensure_seen_loaded(clip_dir)
    lc0 = mgr.archive.last_clip("397000173")
    assert lc0 is not None
    assert "f_new" in str(lc0["media_content_id"])

    # Delete newest clip promotes f_old and remembers ("397000173", "f_new") in _deleted_fids
    new_fn = f"{build_clip_stem(now_ms - 5_000, 'f_new')}.mp4"
    deleted = await mgr.archive.async_delete_clip("397000173", new_fn)
    assert deleted is True
    assert ("397000173", "f_new") in mgr.archive._deleted_fids
    assert ("397000173", "f_new") not in mgr.archive._seen
    assert "f_old" in str(mgr.archive.last_clip("397000173")["media_content_id"])
    assert writes  # _notify_camera_state invoked

    # WS archive_device_save: turn on cam1 from off + selected=[] -> enables & selects cam1
    # First switch to all+off to verify the "turn on 1 cam from off selects just that cam" UX
    await mgr.async_handle_ws_action("archive_save", {
        "config": {"enabled": False, "storage_dir": str(clip_dir), "selection_mode": "all", "devices": []}
    })
    res_on = await mgr.async_handle_ws_action("archive_device_save", {
        "config": {"did": "397000173", "selected": True, "max_days": 7}
    })
    assert res_on["ok"] is True
    assert res_on["device"]["selected"] is True
    assert res_on["device"]["override"] == {"max_days": 7}
    assert mgr.archive.config()["selection_mode"] == "selected"
    assert mgr.archive.config()["devices"] == ["397000173"]

    # Reject enabling ineligible device
    with pytest.raises(ValueError, match="not eligible"):
        await mgr.async_handle_ws_action("archive_device_save", {"config": {"did": "esphome:abc", "selected": True}})

    # Turning off 1 camera while in "all" mode materializes remaining eligible devices
    await mgr.async_handle_ws_action("archive_save", {
        "config": {"enabled": True, "storage_dir": str(clip_dir), "selection_mode": "all", "devices": []}
    })
    res_off = await mgr.async_handle_ws_action("archive_device_save", {
        "config": {"did": "397000173", "selected": False}
    })
    assert res_off["device"]["selected"] is False
    assert mgr.archive.config()["selection_mode"] == "selected"
    assert mgr.archive.config()["devices"] == ["1002"]

    # archive_list filter_did + archived_only_devices in status
    res_list = await mgr.async_handle_ws_action("archive_list", {"config": {"filter_did": "397000173", "limit": 10}})
    assert len(res_list["clips"]) == 1
    assert res_list["clips"][0]["did"] == "397000173"
    assert res_list["device"]["did"] == "397000173"

    st = await mgr.archive.async_status()
    assert [d["did"] for d in st["archived_only_devices"]] == ["99999"]

    # Fallback lookup via HA registries (dr/er) when manager has no entry
    rt.manager = SimpleNamespace(known=set(), _known_by_did={}, objects={})
    fake_dr = ModuleType("homeassistant.helpers.device_registry")
    fake_er = ModuleType("homeassistant.helpers.entity_registry")
    fake_dr.async_get = lambda _h: SimpleNamespace(  # type: ignore[attr-defined]
        async_get_devices=lambda identifiers=None: [SimpleNamespace(id="dev1", config_entries={"e1"})]
        if identifiers == {("unihome", "1002")}
        else []
    )
    fake_er.async_get = lambda _h: SimpleNamespace(  # type: ignore[attr-defined]
        entities={"camera.ke_ting": SimpleNamespace(entity_id="camera.ke_ting", device_id="dev1")}
    )
    monkeypatch.setitem(sys.modules, "homeassistant.helpers.device_registry", fake_dr)
    monkeypatch.setitem(sys.modules, "homeassistant.helpers.entity_registry", fake_er)
    import custom_components.unihome.video.archive as arc_mod
    monkeypatch.setattr(arc_mod, "dr", fake_dr)
    monkeypatch.setattr(arc_mod, "er", fake_er)
    assert mgr.archive._find_camera_entity_id("1002") == "camera.ke_ting"

    await mgr.archive.async_stop()
    await mgr.xiaomi.async_close()


def test_mp4_unlink_failure_preserves_sidecars_and_stops_eviction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MP4 unlink failure must preserve .jpg/.json, report failed=1, and not evict newer clips."""
    from custom_components.unihome.video.archive import _delete_clip_with_meta_sync

    root = tmp_path / "clips"
    d_dir = root / "cam1"
    d_dir.mkdir(parents=True)
    stems = [
        build_clip_stem(1800000000000, "old1"),
        build_clip_stem(1800000005000, "new1"),
    ]
    for idx, stem in enumerate(stems):
        (d_dir / f"{stem}.mp4").write_bytes(b"M" * 1024)
        (d_dir / f"{stem}.jpg").write_bytes(b"\xff\xd8JPG\xff\xd9")
        (d_dir / f"{stem}.json").write_text(
            json.dumps({"create_time_ms": 1800000000000 + idx * 5000, "file_id": f"fid{idx}"}),
            encoding="utf-8",
        )

    orig_unlink = Path.unlink

    def _fail_mp4_unlink(self: Path, *args: Any, **kwargs: Any) -> None:
        if self.suffix == ".mp4":
            raise OSError("simulated mp4 unlink failure")
        orig_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", _fail_mp4_unlink)

    res = prune_archive_sync(root, max_mb=0, max_days=0, max_files=1)
    assert res["deleted"] == 0
    assert res["freed_bytes"] == 0
    assert res["failed"] == 1
    assert res["clip_count"] == 2
    assert len(list(d_dir.glob("*.mp4"))) == 2
    assert len(list(d_dir.glob("*.jpg"))) == 2
    assert len(list(d_dir.glob("*.json"))) == 2

    # Pass 1 per-device cap also stops evicting newer clips for cam1 after failure
    res_ov = prune_archive_sync(
        root, max_mb=0, max_days=0, max_files=0, device_overrides={"cam1": {"max_files": 1}}
    )
    assert res_ov["deleted"] == 0
    assert res_ov["failed"] == 1
    assert res_ov["clip_count"] == 2

    assert delete_clip_sync(root, "cam1", f"{stems[0]}.mp4") is False
    assert _delete_clip_with_meta_sync(root, "cam1", f"{stems[0]}.mp4") == (False, "", None)
    assert len(list(d_dir.glob("*.jpg"))) == 2
    assert len(list(d_dir.glob("*.json"))) == 2


def test_scan_clips_sync_limit_reads_minimal_sidecars_and_did_filter_skips_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """_scan_clips_sync(limit=1) reads <= 1 sidecar among 102 clips, and did_filter skips other cameras."""
    from custom_components.unihome.video.archive import _scan_clips_sync

    root = tmp_path / "clips"
    cam_a = root / "cam_a"
    cam_b = root / "cam_b"
    cam_a.mkdir(parents=True)
    cam_b.mkdir(parents=True)

    for i in range(102):
        stem = build_clip_stem(1800000000000 + i * 1000, f"item{i:03d}")
        (cam_a / f"{stem}.mp4").write_bytes(b"V" * 16)
        (cam_a / f"{stem}.json").write_text(json.dumps({"file_id": f"item{i:03d}"}), encoding="utf-8")

    b_stem = build_clip_stem(1800000999000, "other_cam")
    (cam_b / f"{b_stem}.mp4").write_bytes(b"B" * 16)
    (cam_b / f"{b_stem}.json").write_text(json.dumps({"file_id": "other_cam"}), encoding="utf-8")

    reads: list[Path] = []
    orig_read_text = Path.read_text

    def _tracked_read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        reads.append(self)
        return orig_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _tracked_read_text)

    got_a = _scan_clips_sync(root, limit=1, did_filter="cam_a")
    assert len(got_a) == 1
    assert got_a[0]["did"] == "cam_a"
    assert got_a[0]["file_id"] == "item101"
    assert len(reads) <= 1

    # Verify did_filter skips unrelated camera directories completely
    reads.clear()
    scandir_targets: list[Path] = []
    orig_scandir = os.scandir

    def _tracked_scandir(path: Any = ".") -> Any:
        scandir_targets.append(Path(path))
        return orig_scandir(path)

    monkeypatch.setattr(os, "scandir", _tracked_scandir)
    filtered = _scan_clips_sync(root, did_filter="cam_b")
    assert len(filtered) == 1
    assert filtered[0]["did"] == "cam_b"
    assert cam_a not in scandir_targets
    assert root not in scandir_targets


def test_replace_clip_outputs_sync_commits_sidecars_before_mp4(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """_replace_clip_outputs_sync writes .jpg and .json before os.replace commits .mp4, cleaning up on failure."""
    from custom_components.unihome.video.archive import _replace_clip_outputs_sync

    dst_dir = tmp_path / "cam1"
    work_dir = tmp_path / "work"
    work_dir.mkdir(parents=True)
    out_mp4 = work_dir / "out.mp4"
    out_mp4.write_bytes(b"MP4DATA")
    dst_mp4 = dst_dir / "20261218_120000_c1.mp4"
    dst_thumb = dst_dir / "20261218_120000_c1.jpg"
    dst_json = dst_dir / "20261218_120000_c1.json"

    events: list[str] = []
    orig_replace = os.replace

    def _spy_replace(src: Any, dst: Any) -> None:
        dst_p = Path(dst)
        if dst_p == dst_mp4:
            # Sidecars must already exist on disk before dst_mp4 is committed
            assert dst_thumb.is_file()
            assert dst_json.is_file()
            events.append("mp4")
        elif dst_p == dst_thumb:
            events.append("jpg")
        elif dst_p == dst_json:
            events.append("json")
        orig_replace(src, dst)

    monkeypatch.setattr(os, "replace", _spy_replace)
    total = _replace_clip_outputs_sync(
        out_mp4,
        dst_mp4,
        b"\xff\xd8THUMB\xff\xd9",
        dst_thumb,
        {"file_id": "c1"},
        dst_json,
    )
    assert events == ["jpg", "json", "mp4"]
    assert total == dst_mp4.stat().st_size + dst_thumb.stat().st_size + dst_json.stat().st_size

    # When os.replace fails on dst_mp4, staged .jpg and .json are cleaned up
    out_mp4_2 = work_dir / "out2.mp4"
    out_mp4_2.write_bytes(b"MP4DATA2")
    dst_mp4_2 = dst_dir / "20261218_120001_c2.mp4"
    dst_thumb_2 = dst_dir / "20261218_120001_c2.jpg"
    dst_json_2 = dst_dir / "20261218_120001_c2.json"

    def _fail_mp4_replace(src: Any, dst: Any) -> None:
        if Path(dst) == dst_mp4_2:
            raise OSError("disk full")
        orig_replace(src, dst)

    monkeypatch.setattr(os, "replace", _fail_mp4_replace)
    with pytest.raises(OSError, match="disk full"):
        _replace_clip_outputs_sync(
            out_mp4_2,
            dst_mp4_2,
            b"\xff\xd8THUMB2\xff\xd9",
            dst_thumb_2,
            {"file_id": "c2"},
            dst_json_2,
        )
    assert not dst_mp4_2.exists()
    assert not dst_thumb_2.exists()
    assert not dst_json_2.exists()


def test_storage_probe_sync_did_filter_skips_other_camera_dirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """_storage_probe_sync(did_filter=...) only reads that camera's directory and stays fresh after unlink."""
    from types import SimpleNamespace

    from custom_components.unihome.video.archive import _storage_probe_sync

    root = tmp_path / "clips"
    fake_hass = SimpleNamespace(config=SimpleNamespace(media_dirs={"local": str(tmp_path)}))
    for cam in ("cam0", "cam1", "cam2", "cam3"):
        cam_dir = root / cam
        cam_dir.mkdir(parents=True)
        for i in range(4):
            ts = 1780000000000 + i * 1000
            stem = build_clip_stem(ts, f"{cam}_{i}")
            (cam_dir / f"{stem}.mp4").write_bytes(b"X" * 16)
            (cam_dir / f"{stem}.json").write_text(
                json.dumps({"create_time_ms": ts, "name": cam, "file_id": stem, "event_type": "motion"}),
                encoding="utf-8",
            )

    scandir_targets: list[Path] = []
    orig_scandir = os.scandir

    def _tracked_scandir(path: Any = ".") -> Any:
        scandir_targets.append(Path(path))
        return orig_scandir(path)

    monkeypatch.setattr(os, "scandir", _tracked_scandir)
    for target_cam in ("cam0", "cam3", "unknown"):
        scandir_targets.clear()
        snap = _storage_probe_sync(fake_hass, str(root), did_filter=target_cam, limit=1)
        if target_cam == "unknown":
            assert snap["by_did"] == {}
            assert snap["clips"] == []
            assert all(p.name not in ("cam0", "cam1", "cam2", "cam3") for p in scandir_targets)
        else:
            assert set(snap["by_did"]) == {target_cam}
            assert snap["by_did"][target_cam]["clip_count"] == 4
            assert len(snap["clips"]) == 1 and snap["clips"][0]["did"] == target_cam
            assert all(p.name == target_cam for p in scandir_targets)

    # Deleting the latest clip immediately changes the next query result (no stale cache).
    latest_path = Path(_storage_probe_sync(fake_hass, str(root), did_filter="cam0", limit=1)["clips"][0]["path"])
    latest_path.unlink()
    after = _storage_probe_sync(fake_hass, str(root), did_filter="cam0", limit=1)
    assert after["by_did"]["cam0"]["clip_count"] == 3
    assert Path(after["clips"][0]["path"]) != latest_path
