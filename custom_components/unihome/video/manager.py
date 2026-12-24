# ruff: noqa: E402, F401, F811, F821, F822
"""VideoManager: unifies G2H/G2H Pro/ONVIF/RTSP/Xiaomi P2P cameras and lock pairing."""
from __future__ import annotations

from .._split_loader import load_split_part as _load_split_part


import asyncio
from collections import OrderedDict
from collections.abc import Callable, Mapping
import contextlib
import logging
import re
import time
from typing import Any
from urllib.parse import urlsplit

from homeassistant.exceptions import HomeAssistantError

from .._util import (
    accepts_kw,
    get_device_by_did,
    iter_device_entries,
    iter_entity_entries,
    iter_pairs,
    norm_host as _norm_host,
    norm_mac_colon as _norm_mac_colon,
    run_blocking,
    update_entry_options,
)
from ..const import DOMAIN
from ..core.redact import MASK
from ._still_cache import StillImageCache
from .archive import (
    DEFAULT_ARCHIVE_OPTIONS,
    VideoClipArchive,
    normalize_archive_options,
    resolve_archive_dir,
)
from .g2h import (
    _RAW_G2H_NAME_RE,
    async_enable_g2h_ram_rtsp,
    async_fetch_aqara_pro_rtsp_urls,
    async_get_g2h_ir_led,
    async_probe_host_ports,
    async_probe_host_ports_with_liveness,
    async_probe_rtsp,
    async_restore_g2h_ram_binary,
    async_scan_lan_video_candidates,
    async_set_g2h_ir_led,
    build_rtsp_url,
    clean_camera_name,
    discover_local_video_candidates,
    extract_g2h_hex4,
    ezviz_fallback_path,
    infer_rtsp_sub_path,
    slug_source_id,
)
from .go2rtc import Go2RtcSupervisor, UniHomeWebRTCProvider, _STREAM_ID_RE, scrub_media_url
from .xiaomi import XiaomiVideoAuth, is_battery_p2p_model

_LOG = logging.getLogger(__name__)

DEFAULT_VIDEO_OPTIONS: dict[str, Any] = {
    "enabled": True,
    "idle_ttl_s": 45,
    "sources": {},
    "lock_cameras": {},
    "archive": dict(DEFAULT_ARCHIVE_OPTIONS),
}

_ALLOWED_KINDS = ("g2h_ram", "aqara_rtsp", "rtsp")
_DIRECT_STILL_TTL_S = 300.0
_DIRECT_STILL_NEG_TTL_S = 60.0
_DIRECT_STILL_MAX_ENTRIES = 12
# 12 MiB total budget caps worst-case memory (down from 48 MiB for 12 x 4 MiB frames)
# while holding 12 cameras at 512 KiB-1 MiB each across TTL rotations without thrashing.
_DIRECT_STILL_MAX_BYTES = 12 * 1024 * 1024
_RTSP_CODECS_CACHE_MAX_ENTRIES = 128
_RTSP_CODECS_TTL_S = 21600.0
_RTSP_CODECS_REFRESH_S = 600.0
_G2H_RTSP_READY_TTL_S = 1800.0
_AQARA_PRO_URL_TTL_S = 3600.0
_AQARA_PRO_URL_REFRESH_S = 600.0
_AQARA_PRO_URL_MAX_ENTRIES = 64
_PANEL_PORT_CACHE_TTL_S = 10.0
_HOST_PROBE_CONCURRENCY = 16
_ORIG_ASYNC_PROBE_HOST_PORTS = async_probe_host_ports
_G2H_BACKOFF_STEPS = (15.0, 60.0, 300.0)
_EFFECTIVE_DEFAULT_IDLE_TTL_S = 300.0


def _effective_supervisor_idle_ttl(raw_ttl: Any) -> float:
    try:
        ttl = float(raw_ttl)
    except (TypeError, ValueError):
        return _EFFECTIVE_DEFAULT_IDLE_TTL_S
    return _EFFECTIVE_DEFAULT_IDLE_TTL_S if ttl == 45.0 else max(15.0, ttl)


def _default_port(kind: str) -> int:
    return 8554 if kind == "aqara_rtsp" else 554


def _default_path(kind: str) -> str:
    if kind == "g2h_ram":
        return "/14"
    if kind == "aqara_rtsp":
        return "/1080p"
    return "/stream1"


def _strip_source_password(row: Mapping[str, Any]) -> dict[str, Any]:
    clean = dict(row)
    pw = clean.pop("password", "")
    clean["has_password"] = bool(pw)
    return clean


def _find_matching_saved_g2h_sid(
    sources: Mapping[str, Mapping[str, Any]],
    *,
    kind: str,
    host: str,
    mac: str,
) -> str:
    """Return existing saved G2H/G2H Pro sid matching non-conflicting MAC or host."""
    if kind not in ("g2h_ram", "aqara_rtsp"):
        return ""
    norm_h = _norm_host(host)
    norm_m = _norm_mac_colon(mac)
    if norm_m:
        for k, row in sources.items():
            if str(row.get("kind") or "") == kind and _norm_mac_colon(str(row.get("mac") or "")) == norm_m:
                return k
    if norm_h:
        for k, row in sources.items():
            if str(row.get("kind") or "") != kind:
                continue
            r_host = _norm_host(str(row.get("host") or ""))
            r_mac = _norm_mac_colon(str(row.get("mac") or ""))
            if r_host == norm_h and not (norm_m and r_mac and norm_m != r_mac):
                return k
    return ""


def _match_unconfigured_sid(
    merged: Mapping[str, dict[str, Any]],
    sid: str,
    saved: Mapping[str, Any],
) -> str:
    """Return unconfigured discovery key matching *saved* without colliding across configured rows."""
    if sid in merged and not merged[sid].get("configured"):
        return sid
    s_kind = str(saved.get("kind") or "")
    s_host = _norm_host(str(saved.get("host") or ""))
    s_mac = _norm_mac_colon(str(saved.get("mac") or ""))
    s_port = int(saved.get("port") or _default_port(s_kind or "rtsp"))
    unconfigured = [(k, v) for k, v in merged.items() if not v.get("configured")]
    if s_mac:
        for k, v in unconfigured:
            v_kind = str(v.get("kind") or "")
            v_port = int(v.get("port") or _default_port(v_kind or "rtsp"))
            if _norm_mac_colon(str(v.get("mac") or "")) == s_mac and (v_kind == s_kind or v_port == s_port):
                return k
    if s_host:
        for k, v in unconfigured:
            v_kind = str(v.get("kind") or "")
            v_host = _norm_host(str(v.get("host") or ""))
            v_mac = _norm_mac_colon(str(v.get("mac") or ""))
            v_port = int(v.get("port") or _default_port(v_kind or "rtsp"))
            if v_host != s_host or (s_mac and v_mac and s_mac != v_mac):
                continue
            if s_kind == "rtsp" and v_kind == "rtsp" and v_port != s_port:
                continue
            if v_kind == s_kind or v_port == s_port:
                return k
    if s_kind in ("g2h_ram", "aqara_rtsp"):
        s_hex4 = extract_g2h_hex4(saved, sid=sid)
        if s_hex4:
            matches = [
                k
                for k, v in unconfigured
                if str(v.get("kind") or "") == s_kind
                and not _norm_mac_colon(str(v.get("mac") or ""))
                and extract_g2h_hex4(v, sid=k) == s_hex4
                and not (s_host and _norm_host(str(v.get("host") or "")) and s_host != _norm_host(str(v.get("host") or "")))
            ]
            if len(matches) == 1:
                return matches[0]
    return ""


def normalize_video_options(raw: Any) -> dict[str, Any]:
    """Return normalized ``options['video']`` mapping with validated types."""
    src_map = raw if isinstance(raw, Mapping) else {}
    try:
        ttl = int(src_map.get("idle_ttl_s", 45))
    except (TypeError, ValueError):
        ttl = 45
    ttl = max(15, min(ttl, 3600))

    sources: dict[str, dict[str, Any]] = {}
    raw_sources = src_map.get("sources")
    if isinstance(raw_sources, Mapping):
        for sid, row in raw_sources.items():
            if not isinstance(sid, str) or not isinstance(row, Mapping):
                continue
            key = sid.strip()[:80]
            if not key:
                continue
            kind = str(row.get("kind") or "rtsp").strip().lower()
            if kind not in _ALLOWED_KINDS:
                kind = "rtsp"
            try:
                port = int(row.get("port") or _default_port(kind))
            except (TypeError, ValueError):
                port = _default_port(kind)
            port = max(1, min(port, 65535))
            path = str(row.get("path") or _default_path(kind)).strip()
            if path and not path.startswith("/"):
                path = f"/{path}"
            sub_path = str(row.get("sub_path") or "").strip()
            brand_val = str(row.get("brand") or ("Aqara" if kind != "rtsp" else "RTSP")).strip()[:64]
            if not sub_path and kind == "rtsp":
                sub_path = infer_rtsp_sub_path(path, brand_val)
            if sub_path and not sub_path.startswith("/"):
                sub_path = f"/{sub_path}"
            sources[key] = {
                "id": key,
                "enabled": bool(row.get("enabled", True)),
                "kind": kind,
                "name": str(row.get("name") or key).strip()[:120],
                "brand": brand_val,
                "model": str(row.get("model") or "").strip()[:120],
                "host": _norm_host(str(row.get("host") or "")),
                "port": port,
                "path": path[:160],
                "sub_path": sub_path[:160],
                "username": str(row.get("username") or "").strip()[:128],
                "password": str(row.get("password") or "")[:256],
                "mac": _norm_mac_colon(str(row.get("mac") or "")),
                "did": str(row.get("did") or "").strip()[:64],
                "room": str(row.get("room") or "").strip()[:64],
                "auto_ram_rtsp": bool(row.get("auto_ram_rtsp", False)),
                "telnet_user": str(row.get("telnet_user") or "root").strip()[:64] or "root",
            }

    lock_cams: dict[str, str] = {}
    raw_lc = src_map.get("lock_cameras")
    if isinstance(raw_lc, Mapping):
        for k, v in raw_lc.items():
            dk = str(k or "").strip()[:64]
            ev = str(v or "").strip()[:128]
            if dk and ev.startswith("camera."):
                lock_cams[dk] = ev

    return {
        "enabled": bool(src_map.get("enabled", True)),
        "idle_ttl_s": ttl,
        "sources": sources,
        "lock_cameras": lock_cams,
        "archive": normalize_archive_options(src_map.get("archive")),
    }


def redact_video_options(raw: Any) -> dict[str, Any]:
    """Return a copy of video options safe for UI / diagnostics (secrets replaced with has_password)."""
    norm = normalize_video_options(raw)
    norm["sources"] = {sid: _strip_source_password(row) for sid, row in norm["sources"].items()}
    return norm


_load_split_part('_manager_videomanager_1_1', globals())
_load_split_part('_manager_videomanager_2_2', globals())
_load_split_part('_manager_videomanager_3_3', globals())
_load_split_part('_manager_videomanager_4_4', globals())
class VideoManager(_VideoManagerSplitMixin1, _VideoManagerSplitMixin2, _VideoManagerSplitMixin3, _VideoManagerSplitMixin4):
    """Entry-scoped video subsystem manager attached to ``UniHomeRuntime.video``."""
    def __init__(self, hass: Any, entry: Any, runtime: Any, *, token_store: Any = None) -> None:
        self.hass = hass
        self.entry = entry
        self.runtime = runtime
        cfg = self.config()
        self.supervisor = Go2RtcSupervisor(hass, idle_ttl_s=_effective_supervisor_idle_ttl(cfg["idle_ttl_s"]))
        self.xiaomi = XiaomiVideoAuth(hass, runtime, token_store=token_store)
        self.archive = VideoClipArchive(hass, self, runtime)
        self.provider: UniHomeWebRTCProvider | None = None
        self._provider_unsub: Callable[[], None] | None = None
        self._camera_adder: Callable[[list[Any]], None] | None = None
        self._direct_entities: dict[str, Any] = {}
        self._switch_adder: Callable[[list[Any]], None] | None = None
        self._ir_switches: dict[str, Any] = {}
        self._ir_state_by_sid: dict[str, bool] = {}
        self._mdns_cache: list[dict[str, Any]] = []
        self._scan_done = False
        self._scan_lock: asyncio.Lock | None = None
        self._started = False
        self._stopped = False
        self._stop_epoch: int = 0
        self._g2h_rtsp_ready_until: dict[str, float] = {}
        self._g2h_activate_locks: dict[str, asyncio.Lock] = {}
        self._aqara_pro_urls_cache: OrderedDict[tuple[str, str], tuple[float, list[str]]] = OrderedDict()
        self._direct_still = StillImageCache(
            ttl_s=_DIRECT_STILL_TTL_S,
            neg_ttl_s=_DIRECT_STILL_NEG_TTL_S,
            max_entries=_DIRECT_STILL_MAX_ENTRIES,
            max_bytes=lambda: _DIRECT_STILL_MAX_BYTES,
        )
        self._direct_still_cache = self._direct_still.cache
        self._direct_still_inflight = self._direct_still.inflight
        self._direct_still_gen = self._direct_still.gen
        self._direct_still_source_sigs: dict[str, tuple[Any, ...]] = {
            sid: self._direct_source_still_sig(row) for sid, row in cfg["sources"].items()
        }
        self._rtsp_codecs_cache: OrderedDict[str, tuple[float, tuple[str, ...], int]] = OrderedDict()
        self._stream_codecs_by_cam: dict[str, tuple[str, ...]] = {}
        self._host_open_ports: dict[str, set[int]] = {}
        self._host_alive: dict[str, bool] = {}
        self._port_recheck_ts: dict[str, float] = {}
        self._port_recheck_next_ts: dict[str, float] = {}
        self._port_recheck_failures: dict[str, int] = {}
        self._port_recheck_inflight: set[str] = set()
        self._port_recheck_tasks: dict[str, asyncio.Task[None]] = {}
        self._host_probe_ts: dict[tuple[str, tuple[int, ...]], float] = {}
        self._host_probe_inflight: dict[tuple[str, tuple[int, ...]], asyncio.Task[set[int]]] = {}
        self._host_probe_sem: asyncio.Semaphore | None = None
        self._config_epoch: int = 0
        self._g2h_auto_heal_tasks: dict[str, asyncio.Task[None]] = {}
        self._g2h_auto_heal_cooldown: dict[str, float] = {}
        self._g2h_auto_heal_failures: dict[str, int] = {}
        self._last_reg_sync_sig: tuple[Any, ...] | None = None
        self._last_applied_cfg: dict[str, Any] | None = dict(cfg)
        self._initial_scan_handle: asyncio.TimerHandle | None = None
        self._initial_scan_task: asyncio.Task[None] | None = None
        self._preload_task: asyncio.Task[None] | None = None
        self._bg_refresh_tasks: dict[Any, asyncio.Task[Any]] = {}
