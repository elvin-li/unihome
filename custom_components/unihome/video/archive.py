# ruff: noqa: E402, F401, F811, F821, F822
"""Optional Xiaomi SmartCamera cloud event clip local archiving, pruning, and HTTP playback."""
from __future__ import annotations

from .._split_loader import load_split_part as _load_split_part


import asyncio
import base64
import contextlib
import json
import logging
import os
import re
import shutil
import stat
import tempfile
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

from aiohttp import ClientTimeout, hdrs, web
from homeassistant.helpers import device_registry as dr, entity_registry as er

from unihome.core.device_classify import CAMERA_MODEL_TOKENS, NON_MIOT_DID_PREFIXES
from unihome.core.native import NativeKernelUnavailableError, get_native_core
from unihome.net.engine import read_bounded_response
from unihome.transports.cloud.legacy import _is_allowed_xiaomi_url
from unihome.transports.cloud.regions import CloudEndpoints

from .._util import get_device_by_did, iter_entity_entries, run_blocking
from ..const import DOMAIN
from .go2rtc import scrub_media_url

try:
    _nc_arc = get_native_core()
    _NATIVE_AES_CBC_LENIENT = getattr(_nc_arc, "decrypt_aes128_cbc_lenient_py", None)
    _NATIVE_AES_CBC_DECRYPT = getattr(_nc_arc, "aes_cbc_decrypt", None)
    _NATIVE_REMUX_TS_TO_MP4 = getattr(_nc_arc, "remux_ts_segments_to_mp4_py", None)
    _NATIVE_HLS_REMUXER_CLS = getattr(_nc_arc, "HlsArchiveRemuxer", None)
except NativeKernelUnavailableError:
    _NATIVE_AES_CBC_LENIENT = None
    _NATIVE_AES_CBC_DECRYPT = None
    _NATIVE_REMUX_TS_TO_MP4 = None
    _NATIVE_HLS_REMUXER_CLS = None
_load_split_part('_archive_part_3', globals())
_load_split_part('_archive_part_4', globals())


def _read_disk_clip_state_sync(
    root: Path, sdid: str, create_ms: int, fid: str
) -> tuple[float, bool] | None:
    """Read ``(duration_s, is_over)`` for an on-disk clip pair if present and valid."""
    if create_ms <= 0 or not fid or not SAFE_DID_RE.match(sdid):
        return None
    stem = build_clip_stem(create_ms, fid)
    dev_dir = root / sdid
    mp4_path = dev_dir / f"{stem}.mp4"
    json_path = dev_dir / f"{stem}.json"
    tmp_path = dev_dir / f"{stem}.mp4.tmp"
    if not (
        mp4_path.is_file()
        and not mp4_path.is_symlink()
        and json_path.is_file()
        and not json_path.is_symlink()
        and not tmp_path.exists()
    ):
        return None
    try:
        meta = json.loads(json_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(meta, dict) or str(meta.get("file_id") or "") != fid:
        return None
    return (float(meta.get("duration_s") or 0.0), bool(meta.get("is_over", True)))


def _clip_present_on_disk_sync(
    root: Path, sdid: str, create_ms: int, fid: str
) -> bool:
    """Return True if a completed ``.mp4`` and ``.json`` pair already exists on disk."""
    st = _read_disk_clip_state_sync(root, sdid, create_ms, fid)
    return bool(st is not None and st[1])


def prune_archive_sync(
    root: Path,
    *,
    max_mb: int,
    max_days: int,
    max_files: int,
    device_overrides: Mapping[str, Mapping[str, Any]] | None = None,
    affected_out: dict[str, dict[str, Any] | None] | None = None,
) -> dict[str, int]:
    """Enforce per-device overrides and global retention caps oldest-first."""
    clips = _scan_clips_sync(root)
    if not clips:
        return {"deleted": 0, "freed_bytes": 0, "clip_count": 0, "total_bytes": 0, "failed": 0}

    ov_by_sdid: dict[str, dict[str, int]] = {}
    if isinstance(device_overrides, Mapping):
        for raw_did, raw_ov in device_overrides.items():
            if not isinstance(raw_ov, Mapping):
                continue
            sdid = sanitize_did(str(raw_did or ""))
            parsed_ov: dict[str, int] = {}
            for k in ("max_mb", "max_days", "max_files"):
                if k in raw_ov and raw_ov[k] is not None:
                    with contextlib.suppress(TypeError, ValueError):
                        parsed_ov[k] = int(raw_ov[k])
            if parsed_ov:
                ov_by_sdid[sdid] = parsed_ov

    active: list[dict[str, Any] | None] = [dict(c) for c in reversed(clips)]
    total_bytes = sum(int(c["size_bytes"]) for c in active if c is not None)
    remaining = len(active)
    dev_counts: dict[str, int] = {}
    dev_bytes: dict[str, int] = {}
    for c in active:
        if c is None:
            continue
        sd = str(c["did"])
        dev_counts[sd] = dev_counts.get(sd, 0) + 1
        dev_bytes[sd] = dev_bytes.get(sd, 0) + int(c["size_bytes"])

    deleted = 0
    freed = 0
    failed = 0
    failed_dev_cap: set[str] = set()
    dropped_sdids: set[str] = set()
    now_ms = int(time.time() * 1000)
    max_bytes = int(max_mb) * 1024 * 1024 if max_mb > 0 else 0

    def _drop_idx(idx: int) -> bool:
        nonlocal total_bytes, remaining, deleted, freed, failed
        clip = active[idx]
        if clip is None:
            return False
        sd = str(clip["did"])
        res = _unlink_clip_group_sync(root, sd, str(clip["stem"]))
        if not res["mp4_deleted"]:
            failed += 1
            return False
        freed_actual = int(res["freed_bytes"])
        total_bytes = max(0, total_bytes - freed_actual)
        dev_bytes[sd] = max(0, dev_bytes.get(sd, 0) - freed_actual)
        dev_counts[sd] = max(0, dev_counts.get(sd, 0) - 1)
        dropped_sdids.add(sd)
        remaining -= 1
        deleted += 1
        freed += freed_actual
        active[idx] = None
        return True

    # Pass 1: age check (per-device max_days override if present, else global max_days)
    # and per-device count/size caps.
    for idx, clip in enumerate(active):
        if clip is None:
            continue
        sd = str(clip["did"])
        ov = ov_by_sdid.get(sd, {})
        eff_days = ov["max_days"] if "max_days" in ov else int(max_days)
        cutoff_ms = now_ms - eff_days * 86_400_000 if eff_days > 0 else 0
        ov_files = ov.get("max_files", 0)
        ov_bytes = ov["max_mb"] * 1024 * 1024 if ov.get("max_mb", 0) > 0 else 0
        drop = False
        if cutoff_ms > 0 and int(clip["create_time_ms"]) < cutoff_ms:
            drop = True
        elif sd not in failed_dev_cap:
            if ov_files > 0 and dev_counts.get(sd, 0) > ov_files:
                drop = True
            elif ov_bytes > 0 and dev_bytes.get(sd, 0) > ov_bytes and dev_counts.get(sd, 0) > 1:
                drop = True
        if drop:
            if not _drop_idx(idx):
                failed_dev_cap.add(sd)

    # Pass 2: global file count & total capacity caps oldest-first.
    for idx, clip in enumerate(active):
        if clip is None:
            continue
        drop = False
        if max_files > 0 and remaining > max_files:
            drop = True
        elif max_bytes > 0 and total_bytes > max_bytes and remaining > 1:
            drop = True
        if drop:
            if not _drop_idx(idx):
                break

    if affected_out is not None and dropped_sdids:
        for sd in dropped_sdids:
            affected_out[sd] = None
        for c in reversed(active):
            if c is None:
                continue
            sd = str(c["did"])
            if sd in dropped_sdids and affected_out[sd] is None:
                affected_out[sd] = {
                    "create_time_ms": c.get("create_time_ms") or 0,
                    "event_type": c.get("event_type") or "Event",
                    "media_content_id": c.get("media_content_id") or "",
                    "duration_s": c.get("duration_s") or 0.0,
                }

    return {
        "deleted": deleted,
        "freed_bytes": freed,
        "clip_count": remaining,
        "total_bytes": total_bytes,
        "failed": failed,
    }


def delete_clip_sync(root: Path, did: str, filename: str) -> bool:
    """Safely delete one archived ``.mp4`` clip and its paired thumbnail/sidecar."""
    if not SAFE_DID_RE.match(did) or not CLIP_FILE_RE.match(filename) or not filename.endswith(".mp4"):
        raise ValueError("invalid clip identifier")
    root_res = root.resolve(strict=False)
    mp4_path = (root_res / did / filename).resolve(strict=False)
    if not mp4_path.is_relative_to(root_res) or mp4_path.is_symlink():
        raise ValueError("invalid clip path")
    if not mp4_path.is_file():
        return False
    res = _unlink_clip_group_sync(root_res, did, mp4_path.stem)
    return bool(res["mp4_deleted"])


def _delete_clip_with_meta_sync(
    root: Path, did: str, filename: str
) -> tuple[bool, str, dict[str, Any] | None]:
    """Delete one clip and return ``(deleted, file_id, newest_remaining_for_did)``."""
    if not SAFE_DID_RE.match(did) or not CLIP_FILE_RE.match(filename) or not filename.endswith(".mp4"):
        raise ValueError("invalid clip identifier")
    root_res = root.resolve(strict=False)
    mp4_path = (root_res / did / filename).resolve(strict=False)
    if not mp4_path.is_relative_to(root_res) or mp4_path.is_symlink():
        raise ValueError("invalid clip path")
    if not mp4_path.is_file():
        return False, "", None

    stem = mp4_path.stem
    fid = stem.split("_", 2)[-1]
    json_path = mp4_path.with_suffix(".json")
    if json_path.is_file() and not json_path.is_symlink():
        with contextlib.suppress(OSError, ValueError):
            if json_path.stat().st_size <= _MAX_SIDECAR_BYTES:
                meta = json.loads(json_path.read_text(encoding="utf-8"))
                if isinstance(meta, dict) and meta.get("file_id"):
                    fid = str(meta["file_id"])

    res = _unlink_clip_group_sync(root_res, did, stem)
    if not res["mp4_deleted"]:
        return False, "", None

    remaining = _scan_clips_sync(root_res, limit=1, did_filter=did)
    newest: dict[str, Any] | None = None
    if remaining:
        c = remaining[0]
        newest = {
            "create_time_ms": c["create_time_ms"],
            "event_type": c["event_type"],
            "media_content_id": c["media_content_id"],
            "duration_s": c["duration_s"],
        }
    return True, fid, newest


def resolve_clip_file_sync(root: Path, did: str, filename: str) -> tuple[Path, str] | None:
    """Validate and resolve a single ``.mp4`` or ``.jpg`` clip file for serving."""
    if not SAFE_DID_RE.match(did) or not CLIP_FILE_RE.match(filename):
        raise ValueError("invalid clip path")
    root_res = root.resolve(strict=False)
    cand = root_res / did / filename
    if cand.is_symlink():
        return None
    resolved = cand.resolve(strict=False)
    if not resolved.is_relative_to(root_res) or not resolved.is_file():
        return None
    mime = "video/mp4" if filename.endswith(".mp4") else "image/jpeg"
    return resolved, mime


def _cleanup_stale_tmp_sync(root: Path, *, max_age_s: float = 3600.0) -> None:
    tmp_root = root / ".tmp"
    if not tmp_root.is_dir() or tmp_root.is_symlink():
        return
    cutoff = time.time() - max_age_s
    with contextlib.suppress(OSError):
        for entry in tmp_root.iterdir():
            if not entry.name.startswith("uh_clip_"):
                continue
            with contextlib.suppress(OSError):
                if entry.stat().st_mtime < cutoff:
                    shutil.rmtree(entry, ignore_errors=True)


def _write_segment_file_sync(seg_path: Path, data: bytes) -> None:
    seg_path.write_bytes(data)


def _replace_clip_outputs_sync(
    out_mp4: Path,
    dst_mp4: Path,
    thumb_bytes: bytes | None,
    dst_thumb: Path,
    sidecar: Mapping[str, Any],
    dst_json: Path,
) -> int:
    dst_mp4.parent.mkdir(parents=True, exist_ok=True)
    wrote_thumb = False
    wrote_json = False
    total = 0
    try:
        if thumb_bytes:
            _write_bytes_atomic(dst_thumb, thumb_bytes)
            wrote_thumb = True
            total += len(thumb_bytes)
        side_bytes = json.dumps(sidecar, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        _write_bytes_atomic(dst_json, side_bytes)
        wrote_json = True
        total += len(side_bytes)
        os.replace(out_mp4, dst_mp4)
    except BaseException:
        if wrote_json:
            with contextlib.suppress(OSError):
                dst_json.unlink()
        if wrote_thumb:
            with contextlib.suppress(OSError):
                dst_thumb.unlink()
        raise
    total += int(dst_mp4.stat().st_size)
    return total


def _active_archive_from_hass(hass: Any) -> VideoClipArchive | None:
    cfg_entries = getattr(hass, "config_entries", None)
    loaded_fn = getattr(cfg_entries, "async_loaded_entries", None)
    if not callable(loaded_fn):
        return None
    loaded_entries = loaded_fn(DOMAIN)
    if not isinstance(loaded_entries, Iterable):
        return None
    for entry in loaded_entries:
        rt = getattr(entry, "runtime_data", None)
        vid = getattr(rt, "attached_video", None) if rt is not None else None
        arc = getattr(vid, "archive", None) if vid is not None else None
        if arc is not None:
            return arc
    return None


def ensure_clip_view_registered(hass: Any) -> None:
    """Register :class:`UniHomeVideoClipView` on ``hass.http`` once."""
    http_obj = getattr(hass, "http", None)
    reg_fn = getattr(http_obj, "register_view", None)
    if hass is None or not callable(reg_fn):
        return
    data_map = getattr(hass, "data", None)
    if isinstance(data_map, dict):
        bucket = data_map.setdefault(DOMAIN, {})
        if isinstance(bucket, dict) and bucket.get("clip_view_registered"):
            return
    try:
        from homeassistant.components.http import HomeAssistantView
    except ImportError:
        return
    try:
        from homeassistant.helpers.http import KEY_AUTHENTICATED
    except ImportError:
        KEY_AUTHENTICATED = "ha_authenticated"

    class UniHomeVideoClipView(HomeAssistantView):
        """Serve locally archived clip ``.mp4`` and ``.jpg`` files with HA auth."""

        url = f"{CLIP_VIEW_URL_PREFIX}/{{did}}/{{filename}}"
        name = "api:unihome:video:clip"
        requires_auth = False

        def _check_auth(self, request: web.Request) -> None:
            if request.get(KEY_AUTHENTICATED, False):
                return
            if hdrs.AUTHORIZATION in request.headers:
                # Real Bearer auth attempt: return 401 so ban middleware counts it.
                raise web.HTTPUnauthorized
            # No Authorization header: likely an expired ?authSig= from an open browser tab.
            # Return 403 so access is still denied without triggering HA IP bans.
            raise web.HTTPForbidden

        async def _resolve(
            self, request: web.Request, did: str, filename: str
        ) -> tuple[Path, str]:
            self._check_auth(request)
            hass_inst = getattr(request, "app", {}).get("hass") or hass
            arc = _active_archive_from_hass(hass_inst)
            if arc is None:
                raise web.HTTPNotFound
            try:
                hit = await arc.async_resolve_clip_file(did, filename)
            except ValueError as err:
                raise web.HTTPBadRequest from err
            if hit is None:
                raise web.HTTPNotFound
            return hit

        async def head(self, request: web.Request, did: str, filename: str) -> web.Response:
            _path, mime = await self._resolve(request, did, filename)
            return web.Response(
                content_type=mime,
                headers={"Cache-Control": "private, max-age=3600"},
            )

        async def get(self, request: web.Request, did: str, filename: str) -> web.FileResponse:
            path, mime = await self._resolve(request, did, filename)
            return web.FileResponse(
                path,
                headers={
                    "Content-Type": mime,
                    "Cache-Control": "private, max-age=3600",
                },
            )

    reg_fn(UniHomeVideoClipView())
    if isinstance(data_map, dict) and isinstance(data_map.get(DOMAIN), dict):
        data_map[DOMAIN]["clip_view_registered"] = True


def _sign_clip_url(hass: Any, raw_path: str) -> str:
    if hass is not None and getattr(hass, "http", None) is not None:
        with contextlib.suppress(Exception):
            from homeassistant.components.http.auth import async_sign_path

            return str(async_sign_path(hass, raw_path, timedelta(hours=1)))
    return raw_path


class _ClipDeletedError(Exception):
    """Sentinel raised when a clip is deleted while being downloaded or saved."""


_load_split_part('_archive_videocliparchive_1_1', globals())
_load_split_part('_archive_videocliparchive_2_2', globals())
class VideoClipArchive(_VideoClipArchiveSplitMixin1, _VideoClipArchiveSplitMixin2):
    """Manages Xiaomi cloud event clip downloading, AES decryption, concat, and retention."""
    def __init__(self, hass: Any, manager: Any, runtime: Any) -> None:
        self.hass = hass
        self.manager = manager
        self.runtime = runtime
        self._lock = asyncio.Lock()
        self._io_lock = asyncio.Lock()
        self._poll_handle: asyncio.TimerHandle | None = None
        self._init_handle: asyncio.TimerHandle | None = None
        self._event_handles: dict[str, asyncio.TimerHandle] = {}
        self._tasks: set[asyncio.Task[Any]] = set()
        self._active_procs: set[asyncio.subprocess.Process] = set()
        self._seen: dict[tuple[str, str], tuple[float, bool]] = {}
        self._deleted_fids: dict[tuple[str, str], None] = {}
        self._pending_sync_dids: set[str] = set()
        self._pending_sync_all: bool = False
        self._seen_loaded = False
        self._last_dir_key: str | None = None
        self._dir_gen: int = 0
        self._last_clip_by_did: dict[str, dict[str, Any]] = {}
        self._last_sync_at: float | None = None
        self._last_error: str = ""
        self._stopped = False
