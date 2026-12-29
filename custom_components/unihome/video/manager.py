"""VideoManager: unifies G2H/G2H Pro/ONVIF/RTSP/Xiaomi P2P cameras and lock pairing."""
from __future__ import annotations



import asyncio
from collections import OrderedDict
from collections.abc import Callable, Mapping
import contextlib
import logging
import math
import random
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
_MDNS_RESCAN_COOLDOWN_S = 300.0
_EFFECTIVE_DEFAULT_IDLE_TTL_S = 300.0


def _effective_supervisor_idle_ttl(raw_ttl: Any) -> float:
    if isinstance(raw_ttl, bool):
        return _EFFECTIVE_DEFAULT_IDLE_TTL_S
    try:
        ttl = float(raw_ttl)
    except (TypeError, ValueError, OverflowError):
        return _EFFECTIVE_DEFAULT_IDLE_TTL_S
    if not math.isfinite(ttl):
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
    raw_ttl = src_map.get("idle_ttl_s", 45)
    if isinstance(raw_ttl, bool):
        ttl = 45
    else:
        try:
            ttl = int(raw_ttl)
        except (TypeError, ValueError, OverflowError):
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
            raw_port = row.get("port")
            if isinstance(raw_port, bool):
                port = _default_port(kind)
            else:
                try:
                    port = int(raw_port or _default_port(kind))
                except (TypeError, ValueError, OverflowError):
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


def _merge_source_row(base: Mapping[str, Any], incoming: Mapping[str, Any], sid: str) -> dict[str, Any]:
    merged = dict(base)
    for mk, mv in incoming.items():
        if mk == "name":
            mv_str = str(mv or "")
            pv_str = str(merged.get("name") or "")
            if mv_str and (
                not pv_str
                or not _RAW_G2H_NAME_RE.match(mv_str)
                or _RAW_G2H_NAME_RE.match(pv_str)
            ):
                merged["name"] = mv_str
        elif mv not in (None, "") or not merged.get(mk):
            merged[mk] = mv
    merged["id"] = sid
    return merged


def redact_video_options(raw: Any) -> dict[str, Any]:
    """Return a copy of video options safe for UI / diagnostics (secrets replaced with has_password)."""
    norm = normalize_video_options(raw)
    norm["sources"] = {sid: _strip_source_password(row) for sid, row in norm["sources"].items()}
    return norm


class VideoManager:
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
        self._mdns_rescan_next_ts: dict[str, float] = {}
        self._mdns_rescan_task: asyncio.Task[Any] | None = None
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

    @property
    def _direct_still_cache_bytes(self) -> int:
        return self._direct_still.total_bytes

    @_direct_still_cache_bytes.setter
    def _direct_still_cache_bytes(self, value: int) -> None:
        self._direct_still.total_bytes = max(0, int(value))
    @staticmethod
    def _direct_source_still_sig(row: Mapping[str, Any]) -> tuple[Any, ...]:
        return (
            bool(row.get("enabled", True)),
            str(row.get("kind") or "rtsp"),
            _norm_host(str(row.get("host") or "")),
            int(row.get("port") or 0),
            str(row.get("path") or ""),
            str(row.get("sub_path") or ""),
            str(row.get("username") or ""),
            str(row.get("password") or ""),
            str(row.get("telnet_user") or "root"),
        )
    def _is_stopped(self, stop_epoch: int | None = None) -> bool:
        return (
            self._stopped
            or bool(getattr(self.runtime, "_stopped", False))
            or (stop_epoch is not None and self._stop_epoch != stop_epoch)
        )
    def config(self) -> dict[str, Any]:
        return normalize_video_options(self.runtime.option("video"))
    def start(self) -> None:
        if self._started:
            return
        self._stopped = False
        self._started = True
        self.supervisor.attach_stop_listener()
        self._try_register_provider()
        if self.hass is not None:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None
            if loop is not None:
                if self._preload_task is None or self._preload_task.done():
                    self._preload_task = asyncio.create_task(self.xiaomi.async_preload())
                if self.config().get("sources"):
                    def _kick() -> None:
                        self._initial_scan_handle = None
                        if self._started and not self._is_stopped():
                            self._initial_scan_task = asyncio.create_task(self._async_initial_scan())

                    self._initial_scan_handle = loop.call_later(0.05, _kick)
        self.archive.start()
    async def _async_initial_scan(self) -> None:
        stop_epoch = self._stop_epoch
        with contextlib.suppress(Exception):
            warmup_fn = getattr(self.supervisor, "async_warmup_binaries", None)
            if callable(warmup_fn):
                await warmup_fn()
        if self._is_stopped(stop_epoch):
            return
        with contextlib.suppress(Exception):
            await self.async_scan(timeout=1.6)
        if self._is_stopped(stop_epoch):
            return
        with contextlib.suppress(Exception):
            await self._async_prewarm_source_caches(stop_epoch)
    async def _async_prewarm_source_caches(self, stop_epoch: int) -> None:
        """Warm RTSP SDP codec cache and G2H Pro dynamic URLs off the Play click path."""
        if self._is_stopped(stop_epoch):
            return
        coros: list[Any] = []
        for row in self.enabled_direct_sources().values():
            if is_battery_p2p_model(str(row.get("model") or "")):
                continue
            kind = str(row.get("kind") or "rtsp")
            host = _norm_host(str(row.get("host") or ""))
            if not host:
                continue
            if kind == "rtsp":
                for url in self.build_source_stream_urls(row):
                    coros.append(self._async_get_rtsp_codecs(url))
            elif kind == "aqara_rtsp":
                if row.get("username") or row.get("password"):
                    urls = self.build_source_stream_urls(row)
                    if urls:
                        coros.append(self._async_get_rtsp_codecs(urls[0]))
                elif 23 in (self._host_open_ports.get(host) or ()):
                    chan = str(row.get("path") or "/1080p").lstrip("/") or "1080p"
                    coros.append(self._async_refresh_aqara_pro_urls(host, chan, str(row.get("telnet_user") or "root")))
        if coros:
            await asyncio.gather(*coros, return_exceptions=True)
    async def _async_refresh_aqara_pro_urls(self, host: str, chan: str, telnet_user: str) -> list[str]:
        stop_epoch = self._stop_epoch
        if self._is_stopped(stop_epoch) or not host:
            return []
        with contextlib.suppress(Exception):
            urls = await async_fetch_aqara_pro_rtsp_urls(host, user=telnet_user, channel=chan)
            if urls and not self._is_stopped(stop_epoch):
                self._cache_aqara_pro_urls((host, chan), urls, time.monotonic())
                return urls
        return []
    def ensure_provider(self) -> UniHomeWebRTCProvider:
        if self.provider is None:
            self.provider = UniHomeWebRTCProvider(
                self.hass,
                self.supervisor,
                resolve_stream=self.async_resolve_live_stream,
                on_close=self.async_on_stream_closed,
                get_image=self.async_get_provider_still,
                get_stream_codecs=self.get_last_stream_codecs,
            )
        return self.provider
    def _try_register_provider(self) -> None:
        if self._provider_unsub is not None or self.hass is None:
            return
        if "camera" not in getattr(self.hass, "data", {}):
            return
        try:
            from homeassistant.components.camera import async_register_webrtc_provider

            provider = self.ensure_provider()
            self._provider_unsub = async_register_webrtc_provider(self.hass, provider)
        except Exception as err:
            _LOG.debug("deferred WebRTC provider registration (%s)", type(err).__name__)
    async def async_stop(self) -> None:
        self._stopped = True
        self._started = False
        self._stop_epoch += 1
        self._config_epoch += 1
        if self._initial_scan_handle is not None:
            self._initial_scan_handle.cancel()
            self._initial_scan_handle = None
        tasks_to_await: list[asyncio.Task[Any]] = []
        for task_attr in ("_initial_scan_task", "_preload_task", "_mdns_rescan_task"):
            task = getattr(self, task_attr)
            setattr(self, task_attr, None)
            if task is not None:
                if not task.done():
                    task.cancel()
                tasks_to_await.append(task)
        tasks_to_await.extend(self._direct_still.drain_tasks())
        for task in (
            *self._port_recheck_tasks.values(),
            *self._host_probe_inflight.values(),
            *self._g2h_auto_heal_tasks.values(),
            *self._bg_refresh_tasks.values(),
        ):
            if not task.done():
                task.cancel()
            tasks_to_await.append(task)
        self._port_recheck_tasks.clear()
        self._port_recheck_inflight.clear()
        self._host_probe_inflight.clear()
        self._g2h_auto_heal_tasks.clear()
        self._bg_refresh_tasks.clear()
        if tasks_to_await:
            await asyncio.gather(*tasks_to_await, return_exceptions=True)
        unsub, self._provider_unsub = self._provider_unsub, None
        if callable(unsub):
            with contextlib.suppress(Exception):
                unsub()
        if self.provider is not None:
            await self.provider.async_close_all_sessions()
        await self.supervisor.async_stop()
        await self.archive.async_stop()
        await self.xiaomi.async_close()
        self._direct_entities.clear()
        self._camera_adder = None
        self._ir_switches.clear()
        self._switch_adder = None
        self._ir_state_by_sid.clear()
        self._mdns_cache.clear()
        self._g2h_rtsp_ready_until.clear()
        self._g2h_activate_locks.clear()
        self._aqara_pro_urls_cache.clear()
        self._clear_direct_still_cache()
        self._direct_still_gen.clear()
        self._direct_still_source_sigs.clear()
        self._rtsp_codecs_cache.clear()
        self._stream_codecs_by_cam.clear()
        self._host_open_ports.clear()
        self._host_alive.clear()
        self._port_recheck_ts.clear()
        self._port_recheck_next_ts.clear()
        self._port_recheck_failures.clear()
        self._mdns_rescan_next_ts.clear()
        self._host_probe_ts.clear()
        self._host_probe_sem = None
        self._g2h_auto_heal_cooldown.clear()
        self._g2h_auto_heal_failures.clear()
        self._last_reg_sync_sig = None
        self._last_applied_cfg = None
        self._scan_done = False
    def _has_panel_subscribers(self) -> bool:
        has_subs_fn = getattr(self.runtime, "_has_panel_subs", None)
        if callable(has_subs_fn):
            return bool(has_subs_fn())
        if hasattr(self.runtime, "_panel_subs"):
            return bool(getattr(self.runtime, "_panel_subs", None))
        return callable(getattr(self.runtime, "panel_push", None))
    def _push_panel_rows_for_hosts(self, norm_hosts: set[str] | frozenset[str]) -> None:
        if self._is_stopped() or not norm_hosts:
            return
        want_hosts = {h for h in norm_hosts if h}
        if not want_hosts:
            return
        bridged_cache = getattr(self.runtime, "_bridged_ha_cache", None)
        has_cache_dict = isinstance(bridged_cache, dict)
        has_subs = self._has_panel_subscribers()
        if not has_subs:
            if has_cache_dict and bridged_cache:
                for sid, cfg_row in self.enabled_direct_sources().items():
                    if _norm_host(str(cfg_row.get("host") or "")) in want_hosts:
                        bridged_cache.pop(f"video_{sid}", None)
            return
        rows = self.collect_panel_device_rows(allow_recheck=False, hosts=want_hosts)
        if not rows:
            return
        push_fn = getattr(self.runtime, "panel_push", None)
        for row in rows:
            did = str(row.get("did") or "")
            if not did:
                continue
            if has_cache_dict:
                bridged_cache[did] = row
            if callable(push_fn):
                with contextlib.suppress(Exception):
                    push_fn("device", row)
    def _push_panel_rows_for_host(self, norm_h: str) -> None:
        if norm_h:
            self._push_panel_rows_for_hosts({norm_h})
    def _record_host_ports(
        self,
        host: str,
        open_ports: set[int],
        *,
        replace_ports: tuple[int, ...] = (),
        push: bool = True,
        invalidate_still: bool = True,
        host_alive: bool | None = None,
    ) -> bool:
        if self._is_stopped():
            return False
        norm_h = _norm_host(host)
        if not norm_h:
            return False
        prev = self._host_open_ports.get(norm_h)
        prev_alive = self._host_alive.get(norm_h)
        cur = ((set(prev) - set(replace_ports)) if prev is not None else set()) | set(open_ports)
        eff_alive = True if cur else (bool(host_alive) if host_alive is not None else bool(prev_alive))
        self._host_open_ports[norm_h] = cur
        self._host_alive[norm_h] = eff_alive
        for cand in self._mdns_cache:
            if _norm_host(str(cand.get("host") or "")) == norm_h:
                cand["telnet_open"] = 23 in cur
                cport = int(cand.get("port") or _default_port(str(cand.get("kind") or "rtsp")))
                cand["rtsp_open"] = cport in cur
                hap_p = int(cand.get("hap_port") or 0)
                if hap_p > 0:
                    cand["hap_open"] = hap_p in cur
        changed = (prev != cur) or (prev_alive != eff_alive)
        if 554 in cur:
            if any(
                str(r.get("kind") or "") == "g2h_ram" and _norm_host(str(r.get("host") or "")) == norm_h
                for r in self.enabled_direct_sources().values()
            ):
                ready_exp = time.monotonic() + _G2H_RTSP_READY_TTL_S
                if ready_exp > self._g2h_rtsp_ready_until.get(norm_h, 0.0):
                    self._g2h_rtsp_ready_until[norm_h] = ready_exp
        elif 554 in replace_ports:
            self._g2h_rtsp_ready_until.pop(norm_h, None)
        if cur:
            self._port_recheck_failures.pop(norm_h, None)
            self._port_recheck_next_ts.pop(norm_h, None)
        if changed:
            if invalidate_still:
                for sid, cfg_row in self.config()["sources"].items():
                    if _norm_host(str(cfg_row.get("host") or "")) == norm_h and (
                        sid in self._direct_still_cache or sid in self._direct_still_inflight
                    ):
                        self._invalidate_direct_still(sid, cancel_inflight=False)
            if push:
                self._push_panel_rows_for_host(norm_h)
        self._maybe_schedule_g2h_auto_heal(norm_h, cur)
        return changed
    async def _async_probe_host_ports_shared(
        self,
        host: str,
        ports: tuple[int, ...],
        *,
        timeout: float = 0.65,
        push: bool = True,
    ) -> set[int]:
        if self._is_stopped():
            return set()
        norm_h = _norm_host(host)
        ptuple = tuple(sorted(set(ports)))
        if not norm_h or not ptuple:
            return set()
        key = (norm_h, ptuple)
        inflight = self._host_probe_inflight.get(key)
        if inflight is not None and not inflight.done():
            return set(await asyncio.shield(inflight))
        epoch = self._config_epoch
        stop_epoch = self._stop_epoch

        async def _run_probe() -> set[int]:
            if self._host_probe_sem is None:
                self._host_probe_sem = asyncio.Semaphore(_HOST_PROBE_CONCURRENCY)
            async with self._host_probe_sem:
                if self._is_stopped(stop_epoch):
                    return set()
                if async_probe_host_ports is _ORIG_ASYNC_PROBE_HOST_PORTS:
                    found, alive = await async_probe_host_ports_with_liveness(host, ptuple, timeout=timeout)
                else:
                    found = await async_probe_host_ports(host, ptuple, timeout=timeout)
                    alive = bool(found)
            open_set = set(found) if isinstance(found, set) else set()
            if epoch == self._config_epoch and not self._is_stopped(stop_epoch):
                self._host_probe_ts[key] = time.monotonic()
                self._record_host_ports(
                    norm_h, open_set, replace_ports=ptuple, push=push, host_alive=bool(alive or open_set)
                )
            return open_set

        task = asyncio.create_task(_run_probe())
        self._host_probe_inflight[key] = task

        def _done(done_task: asyncio.Task[set[int]]) -> None:
            if self._host_probe_inflight.get(key) is done_task:
                self._host_probe_inflight.pop(key, None)
            if not done_task.cancelled():
                done_task.exception()

        task.add_done_callback(_done)
        return set(await asyncio.shield(task))
    def _maybe_schedule_g2h_auto_heal(self, norm_h: str, open_ports: set[int]) -> None:
        if (
            not self._started
            or self.hass is None
            or self._is_stopped()
            or not norm_h
            or 23 not in open_ports
            or 554 in open_ports
            or norm_h in self._g2h_auto_heal_tasks
            or time.monotonic() < self._g2h_auto_heal_cooldown.get(norm_h, 0.0)
        ):
            return
        target_row: dict[str, Any] | None = None
        for cfg_row in self.enabled_direct_sources().values():
            if (
                str(cfg_row.get("kind") or "") == "g2h_ram"
                and bool(cfg_row.get("auto_ram_rtsp", False))
                and _norm_host(str(cfg_row.get("host") or "")) == norm_h
            ):
                target_row = dict(cfg_row)
                break
        if target_row is None:
            return
        spawn = getattr(self.hass, "async_create_task", None)
        if not callable(spawn):
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                return
            spawn = asyncio.create_task
        task = spawn(self._async_auto_heal_g2h_ram(norm_h, target_row))
        self._g2h_auto_heal_tasks[norm_h] = task

        def _done(done_task: asyncio.Task[None]) -> None:
            if self._g2h_auto_heal_tasks.get(norm_h) is done_task:
                self._g2h_auto_heal_tasks.pop(norm_h, None)
            if not done_task.cancelled():
                done_task.exception()

        task.add_done_callback(_done)
    async def _async_auto_heal_g2h_ram(self, norm_h: str, row: Mapping[str, Any]) -> None:
        stop_epoch = self._stop_epoch
        if self._is_stopped(stop_epoch):
            return
        self._g2h_auto_heal_cooldown[norm_h] = time.monotonic() + _G2H_BACKOFF_STEPS[0]
        lock = self._g2h_activate_locks.setdefault(norm_h, asyncio.Lock())
        async with lock:
            if self._is_stopped(stop_epoch):
                return
            if time.monotonic() < self._g2h_rtsp_ready_until.get(norm_h, 0.0):
                return
            chan = str(row.get("path") or "/14").lstrip("/") or "14"
            err_detail = ""
            res: dict[str, Any] = {}
            try:
                res = await async_enable_g2h_ram_rtsp(
                    norm_h,
                    user=str(row.get("telnet_user") or "root"),
                    channel=chan,
                )
            except Exception as err:
                err_detail = str(err) or type(err).__name__
            if res.get("ok") and not self._is_stopped(stop_epoch):
                now = time.monotonic()
                self._g2h_auto_heal_failures.pop(norm_h, None)
                self._g2h_auto_heal_cooldown[norm_h] = now + 60.0
                self._g2h_rtsp_ready_until[norm_h] = now + _G2H_RTSP_READY_TTL_S
                self._host_probe_ts[(norm_h, (23, 554))] = now
                self._record_host_ports(norm_h, {23, 554})
            elif not self._is_stopped(stop_epoch):
                fails = self._g2h_auto_heal_failures.get(norm_h, 0) + 1
                self._g2h_auto_heal_failures[norm_h] = fails
                backoff = _G2H_BACKOFF_STEPS[min(fails - 1, len(_G2H_BACKOFF_STEPS) - 1)]
                self._g2h_auto_heal_cooldown[norm_h] = time.monotonic() + backoff
                detail = err_detail or str(res.get("error") or "unknown error")
                _LOG.warning(
                    "G2H RAM RTSP auto-heal failed for %s (%s); next retry in %.0fs",
                    norm_h,
                    detail,
                    backoff,
                )
    async def _async_recheck_host_ports(self, norm_h: str, port: int) -> None:
        stop_epoch = self._stop_epoch
        try:
            if self._is_stopped(stop_epoch):
                return
            hap_ports = {
                int(c.get("hap_port") or 0)
                for c in self._mdns_cache
                if _norm_host(str(c.get("host") or "")) == norm_h and int(c.get("hap_port") or 0) > 0
            }
            ports = tuple(sorted({23, 554, 8554, port, *hap_ports}))
            open_p = await self._async_probe_host_ports_shared(norm_h, ports, timeout=0.9)
            if not open_p and not self._host_alive.get(norm_h, False) and not self._is_stopped(stop_epoch):
                open_p = await self._async_probe_host_ports_shared(norm_h, ports, timeout=1.4)
            if not self._is_stopped(stop_epoch):
                if 23 in open_p or port in open_p or bool(open_p & hap_ports) or self._host_alive.get(norm_h, False):
                    self._port_recheck_failures.pop(norm_h, None)
                    self._port_recheck_next_ts.pop(norm_h, None)
                else:
                    fails = self._port_recheck_failures.get(norm_h, 0) + 1
                    self._port_recheck_failures[norm_h] = fails
                    backoff = _G2H_BACKOFF_STEPS[min(fails - 1, len(_G2H_BACKOFF_STEPS) - 1)]
                    self._port_recheck_next_ts[norm_h] = time.monotonic() + backoff
                    self._maybe_schedule_mdns_rescan(norm_h)
        finally:
            self._port_recheck_inflight.discard(norm_h)
    def _maybe_schedule_mdns_rescan(self, norm_h: str) -> None:
        """After a failed port recheck, re-run mDNS once per host per cooldown so DHCP IP changes self-heal."""
        if self.hass is None or self._is_stopped() or not norm_h:
            return
        if not any(
            _norm_host(str(r.get("host") or "")) == norm_h
            and (str(r.get("kind") or "") == "g2h_ram" or _norm_mac_colon(str(r.get("mac") or "")))
            for r in self.enabled_direct_sources().values()
        ):
            return
        now = time.monotonic()
        if now < self._mdns_rescan_next_ts.get(norm_h, 0.0):
            return
        self._mdns_rescan_next_ts[norm_h] = now + _MDNS_RESCAN_COOLDOWN_S * random.uniform(1.0, 1.2)
        if self._mdns_rescan_task is not None and not self._mdns_rescan_task.done():
            return
        spawn = getattr(self.hass, "async_create_task", None)
        if not callable(spawn):
            spawn = asyncio.create_task
        try:
            task = spawn(self.async_scan(timeout=1.6))
        except Exception:
            return
        if isinstance(task, asyncio.Task):
            self._mdns_rescan_task = task

            def _done(done_task: asyncio.Task[Any]) -> None:
                if self._mdns_rescan_task is done_task:
                    self._mdns_rescan_task = None
                if not done_task.cancelled():
                    done_task.exception()

            task.add_done_callback(_done)

    def is_camera_lan_online(self, *, did: str = "", mac: str = "", host: str = "") -> bool:
        """Return True when LAN mDNS, TCP liveness, or HomeKit/RTSP port proves a camera is online locally."""
        if self._is_stopped():
            return False
        norm_mac = _norm_mac_colon(mac)
        norm_h = _norm_host(host)
        if not norm_h and norm_mac:
            for cand in self._mdns_cache:
                if _norm_mac_colon(str(cand.get("mac") or "")) == norm_mac:
                    norm_h = _norm_host(str(cand.get("host") or ""))
                    if norm_h:
                        break
            if not norm_h:
                for src in self.enabled_direct_sources().values():
                    if _norm_mac_colon(str(src.get("mac") or "")) == norm_mac:
                        norm_h = _norm_host(str(src.get("host") or ""))
                        if norm_h:
                            break
        now = time.monotonic()
        if norm_h:
            if self._host_open_ports.get(norm_h):
                return True
            if now < self._g2h_rtsp_ready_until.get(norm_h, 0.0):
                return True
            if self._host_alive.get(norm_h, False):
                return True
        if norm_h and not norm_mac and any(c.get("ipv6_only") for c in self._mdns_cache):
            # An IPv6-only advert of the same camera carries a different host; match it by saved MAC.
            for src in self.enabled_direct_sources().values():
                if _norm_host(str(src.get("host") or "")) == norm_h:
                    norm_mac = _norm_mac_colon(str(src.get("mac") or ""))
                    if norm_mac:
                        break
        for cand in self._mdns_cache:
            ch = _norm_host(str(cand.get("host") or ""))
            cm = _norm_mac_colon(str(cand.get("mac") or ""))
            if (norm_h and ch == norm_h) or (norm_mac and cm == norm_mac):
                return True
        return False
    def _area_name_map(self, areg: Any) -> dict[str, str]:
        return {
            str(aid): str(getattr(aobj, "name", "") or "").strip()
            for aid, aobj in (getattr(areg, "areas", None) or {}).items()
            if str(getattr(aobj, "name", "") or "").strip()
        }
    def _discovered_candidates(self) -> list[dict[str, Any]]:
        return discover_local_video_candidates(
            self.hass,
            self.runtime.options,
            self.runtime,
            extra_candidates=[c for c in self._mdns_cache if not c.get("ipv6_only")],
        )
    async def async_scan(self, *, timeout: float = 1.6) -> list[dict[str, Any]]:
        """Run active mDNS + TCP :23/:554/:8554 scan and reconcile saved camera metadata."""
        stop_epoch = self._stop_epoch
        if self._is_stopped(stop_epoch):
            return []
        if self._scan_lock is None:
            self._scan_lock = asyncio.Lock()
        async with self._scan_lock:
            if self._is_stopped(stop_epoch):
                return []
            scanned = await async_scan_lan_video_candidates(self.hass, timeout=timeout)
            if self._is_stopped(stop_epoch):
                return []
            self._mdns_cache = scanned
            self._scan_done = True
            self._reconcile_saved_sources()
            self._sync_direct_registries()
            now_scan = time.monotonic()
            changed_hosts: set[str] = set()
            for cand in self._mdns_cache:
                ch = str(cand.get("host") or "")
                if not ch:
                    continue
                open_p: set[int] = set()
                if cand.get("telnet_open"):
                    open_p.add(23)
                ckind = str(cand.get("kind") or "rtsp")
                cport = int(cand.get("port") or _default_port(ckind))
                if cand.get("rtsp_open"):
                    open_p.add(cport)
                hap_p = int(cand.get("hap_port") or 0)
                if hap_p > 0 and cand.get("hap_open"):
                    open_p.add(hap_p)
                norm_h = _norm_host(ch)
                if norm_h and not is_battery_p2p_model(str(cand.get("model") or "")):
                    base_set = {23, cport} if ckind in ("g2h_ram", "aqara_rtsp") else {cport}
                    if hap_p > 0:
                        base_set.add(hap_p)
                    ptuple = tuple(sorted(base_set))
                    self._host_probe_ts[(norm_h, ptuple)] = now_scan
                rep_set = {23, 554, 8554, cport}
                if hap_p > 0:
                    rep_set.add(hap_p)
                if self._record_host_ports(
                    ch,
                    open_p,
                    replace_ports=tuple(sorted(rep_set)),
                    push=False,
                    host_alive=True,
                ):
                    if norm_h:
                        changed_hosts.add(norm_h)
            if changed_hosts and not self._is_stopped(stop_epoch):
                self._push_panel_rows_for_hosts(changed_hosts)
            return list(self._mdns_cache)
    def _reconcile_saved_sources(self) -> None:
        """Migrate legacy IP-keyed G2H sources and align saved camera metadata."""
        if self._is_stopped():
            return
        orig_cfg = self.config()
        cfg = {**orig_cfg, "sources": dict(orig_cfg["sources"])}
        sources = cfg["sources"]
        discovered = self._discovered_candidates()
        by_id = {c["id"]: c for c in discovered}
        by_kind_mac = {
            (c.get("kind"), _norm_mac_colon(str(c.get("mac") or ""))): c
            for c in discovered
            if c.get("mac")
        }
        by_kind_host = {(c.get("kind"), _norm_host(str(c.get("host") or ""))): c for c in discovered if c.get("host")}
        hex4_buckets: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for c in discovered:
            ck = str(c.get("kind") or "")
            if ck in ("g2h_ram", "aqara_rtsp"):
                ch4 = extract_g2h_hex4(c, sid=str(c.get("id") or ""))
                if ch4:
                    hex4_buckets.setdefault((ck, ch4), []).append(c)
        by_kind_hex4 = {k: rows[0] for k, rows in hex4_buckets.items() if len(rows) == 1}
        changed = False
        new_sources: dict[str, dict[str, Any]] = {}
        for sid, row in sources.items():
            cur = dict(row)
            cur_kind = str(cur.get("kind") or "")
            cur_mac = _norm_mac_colon(str(cur.get("mac") or ""))
            cur_host = _norm_host(str(cur.get("host") or ""))
            cand = (
                by_id.get(sid)
                or (by_kind_mac.get((cur_kind, cur_mac)) if cur_mac else None)
                or (by_kind_host.get((cur_kind, cur_host)) if cur_host else None)
            )
            if cand is None and cur_kind in ("g2h_ram", "aqara_rtsp"):
                cur_hex4 = extract_g2h_hex4(cur, sid=sid)
                if cur_hex4:
                    h_cand = by_kind_hex4.get((cur_kind, cur_hex4))
                    if h_cand is not None:
                        hc_host = _norm_host(str(h_cand.get("host") or ""))
                        hc_mac = _norm_mac_colon(str(h_cand.get("mac") or ""))
                        if not (cur_host and hc_host and cur_host != hc_host) and not (
                            cur_mac and hc_mac and cur_mac != hc_mac
                        ):
                            cand = h_cand
            target_sid = sid
            if cand is not None:
                cand_id = str(cand.get("id") or "")
                cand_mac = _norm_mac_colon(str(cand.get("mac") or ""))
                # Upgrade legacy host-keyed g2h_* entries once mDNS provides stable MAC.
                if cand_id and cand_id != sid and cand_mac and cur.get("kind") == "g2h_ram":
                    target_sid = cand_id
                    cur["id"] = cand_id
                    cur["mac"] = cand_mac
                    changed = True
                elif cand_mac and not cur.get("mac"):
                    cur["mac"] = cand_mac
                    changed = True
                cand_room = str(cand.get("room") or "").strip()
                if cand_room and not cur.get("room"):
                    cur["room"] = cand_room
                    changed = True
                cand_host = _norm_host(str(cand.get("host") or ""))
                mac_verified = bool(cand_mac and cur_mac and cand_mac == cur_mac)
                if cand_host and cand_host != cur.get("host") and (cur.get("kind") == "g2h_ram" or mac_verified):
                    cur["host"] = cand_host
                    changed = True
                cand_name = str(cand.get("name") or "").strip()
                cur_name = str(cur.get("name") or "")
                cleaned_cur = clean_camera_name(
                    cur_name,
                    kind=cur_kind,
                    mac=str(cur.get("mac") or ""),
                    model=str(cur.get("model") or ""),
                )
                cand_is_raw = bool(cand_name and _RAW_G2H_NAME_RE.match(cand_name))
                cur_is_raw = bool(not cur_name or _RAW_G2H_NAME_RE.match(cur_name))
                next_name = ""
                if cand_name and not cand_is_raw and cur_is_raw:
                    next_name = cand_name
                elif cur_is_raw and cleaned_cur != cur_name:
                    next_name = cleaned_cur
                if next_name and next_name != cur_name:
                    cur["name"] = next_name
                    changed = True
            else:
                cleaned_cur = clean_camera_name(
                    str(cur.get("name") or ""),
                    kind=cur_kind,
                    mac=str(cur.get("mac") or ""),
                    model=str(cur.get("model") or ""),
                )
                if cleaned_cur and cleaned_cur != cur.get("name"):
                    cur["name"] = cleaned_cur
                    changed = True
            prev_saved = new_sources.get(target_sid)
            if prev_saved is not None:
                new_sources[target_sid] = _merge_source_row(prev_saved, cur, target_sid)
                changed = True
            else:
                new_sources[target_sid] = cur

        if changed and self.hass is not None and self.entry is not None:
            norm_next = normalize_video_options({**cfg, "sources": new_sources})
            if norm_next != orig_cfg:
                self._save_config(norm_next)

    def _sync_direct_registries(self) -> None:
        """Align HA device names/areas and prune deleted ``video_*`` registry leftovers."""
        if self.hass is None or self._is_stopped():
            return
        cfg = self.config()
        want = self.enabled_direct_sources()
        kept = set(cfg["sources"]) | set(want)
        entry_id = getattr(self.entry, "entry_id", None)
        sig = (
            entry_id,
            tuple(
                (
                    sid,
                    str((cfg["sources"].get(sid) or want.get(sid) or {}).get("kind") or ""),
                    str((want.get(sid) or {}).get("name") or ""),
                    str((want.get(sid) or {}).get("room") or ""),
                    sid in want,
                )
                for sid in sorted(kept)
            ),
            tuple(sorted((sid, getattr(ent, "entity_id", None)) for sid, ent in self._direct_entities.items())),
        )
        if sig == self._last_reg_sync_sig:
            return
        try:
            from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er

            dreg = dr.async_get(self.hass)
            ereg = er.async_get(self.hass)
            areg = ar.async_get(self.hass)

            # 1. Prune only deleted/migrated unihome_video_* entities and video_* devices; keep disabled ones.
            valid_uids = {f"unihome_video_{sid}" for sid in kept}
            for sid in kept:
                src_cfg = cfg["sources"].get(sid) or want.get(sid) or {}
                if src_cfg.get("kind") == "g2h_ram":
                    valid_uids.add(f"unihome_video_ir_{sid}")
            valid_dev_idents = {f"video_{sid}" for sid in kept}

            ent_for_entry = getattr(er, "async_entries_for_config_entry", None)
            ent_entries = (
                list(ent_for_entry(ereg, entry_id))
                if callable(ent_for_entry) and entry_id
                else list(iter_entity_entries(ereg))
            )
            for reg_e in ent_entries:
                if getattr(reg_e, "platform", "") != DOMAIN:
                    continue
                if entry_id and getattr(reg_e, "config_entry_id", None) != entry_id:
                    continue
                uid = str(getattr(reg_e, "unique_id", "") or "")
                if uid.startswith("unihome_video_") and uid not in valid_uids:
                    ereg.async_remove(reg_e.entity_id)

            dev_for_entry = getattr(dr, "async_entries_for_config_entry", None)
            dev_entries = (
                list(dev_for_entry(dreg, entry_id))
                if callable(dev_for_entry) and entry_id
                else list(iter_device_entries(dreg))
            )
            rm_dev = getattr(dreg, "async_remove_device", None)
            for dev in dev_entries:
                for item in getattr(dev, "identifiers", ()) or ():
                    if not isinstance(item, (tuple, list)) or len(item) < 2:
                        continue
                    ns, ident = item[0], item[1]
                    if ns == DOMAIN and isinstance(ident, str) and ident.startswith("video_"):
                        if ident not in valid_dev_idents and callable(rm_dev):
                            rm_dev(dev.id)
                        break

            # 2. Update active video_* device names, areas, and clean entity_id slugs.
            upd_dev = getattr(dreg, "async_update_device", None)
            upd_ent = getattr(ereg, "async_update_entity", None)
            room_to_area = {name: aid for aid, name in self._area_name_map(areg).items()}
            for sid, row in want.items():
                dev = get_device_by_did(dreg, f"video_{sid}", entry_id)
                if dev is not None and callable(upd_dev):
                    kwargs: dict[str, Any] = {}
                    want_name = str(row.get("name") or sid)
                    if getattr(dev, "name", None) != want_name:
                        kwargs["name"] = want_name
                    want_area = room_to_area.get(str(row.get("room") or "").strip())
                    if want_area and not getattr(dev, "area_id", None):
                        kwargs["area_id"] = want_area
                    if kwargs:
                        upd_dev(dev.id, **kwargs)
                uid = f"unihome_video_{sid}"
                cur_eid = ereg.async_get_entity_id("camera", DOMAIN, uid)
                if cur_eid and callable(upd_ent):
                    reg_e = ereg.async_get(cur_eid)
                    if reg_e is not None and not getattr(reg_e, "name", None):
                        want_eid = re.sub(r"_(?:[0-9a-f]{2}_){5}[0-9a-f]{2}$", "", cur_eid)
                        if want_eid != cur_eid and ereg.async_get(want_eid) is None:
                            with contextlib.suppress(Exception):
                                upd_ent(cur_eid, new_entity_id=want_eid)
                                ent = self._direct_entities.get(sid)
                                if ent is not None:
                                    ent.entity_id = want_eid
            self._last_reg_sync_sig = sig
        except Exception:
            self._last_reg_sync_sig = None
            _LOG.warning("direct camera registry sync failed", exc_info=True)
    def collect_panel_device_rows(
        self,
        *,
        allow_recheck: bool = True,
        hosts: set[str] | frozenset[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Return managed direct cameras formatted as UniHome main ``设备`` rows."""
        want = self.enabled_direct_sources()
        if hosts is not None:
            want_hosts = {h for h in hosts if h}
            if not want_hosts:
                return []
            want = {
                sid: row
                for sid, row in want.items()
                if _norm_host(str(row.get("host") or "")) in want_hosts
            }
        if not want:
            return []
        dreg = ereg = areg = None
        area_map: dict[str, str] = {}
        states = getattr(self.hass, "states", None)
        if self.hass is not None:
            with contextlib.suppress(Exception):
                from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er

                dreg = dr.async_get(self.hass)
                ereg = er.async_get(self.hass)
                areg = ar.async_get(self.hass)
                area_map = self._area_name_map(areg)

        mdns_by_host = {_norm_host(str(c.get("host") or "")): c for c in self._mdns_cache if c.get("host")}
        mdns_v6_macs = {
            _norm_mac_colon(str(c.get("mac") or ""))
            for c in self._mdns_cache
            if c.get("ipv6_only") and c.get("mac")
        }
        spawn = getattr(self.hass, "async_create_task", None) if self.hass is not None else None
        now = time.monotonic()
        rows: list[dict[str, Any]] = []
        excluded = getattr(self.runtime, "excluded", set())
        entry_id = getattr(self.entry, "entry_id", None)
        for sid, row in want.items():
            ha_dev = get_device_by_did(dreg, f"video_{sid}", entry_id) if dreg is not None else None
            custom_name = str(getattr(ha_dev, "name_by_user", None) or "").strip() if ha_dev is not None else ""
            room = (
                area_map.get(str(getattr(ha_dev, "area_id", "") or ""))
                if ha_dev is not None
                else ""
            ) or str(row.get("room") or "").strip()
            disp_name = custom_name or str(row.get("name") or sid)
            ent = self._direct_entities.get(sid)
            eid = str(getattr(ent, "entity_id", "") or "")
            if not eid and ereg is not None:
                with contextlib.suppress(Exception):
                    eid = ereg.async_get_entity_id("camera", DOMAIN, f"unihome_video_{sid}") or ""
            st_obj = states.get(eid) if (states is not None and eid) else None
            state_val = str(getattr(st_obj, "state", None) or ("idle" if eid else "unavailable"))
            kind = str(row.get("kind") or "rtsp")
            host = str(row.get("host") or "")
            norm_h = _norm_host(host)
            cfg_port = int(row.get("port") or _default_port(kind))
            mdns_hit = mdns_by_host.get(norm_h, {})
            live_ports = self._host_open_ports.get(norm_h)
            g2h_ready = bool(norm_h and now < self._g2h_rtsp_ready_until.get(norm_h, 0.0))
            hap_port = int(mdns_hit.get("hap_port") or row.get("hap_port") or 0)
            if live_ports is not None:
                telnet_open: Any = 23 in live_ports
                rtsp_open: Any = (cfg_port in live_ports) or g2h_ready
                hap_open = bool(hap_port > 0 and hap_port in live_ports)
            else:
                telnet_open = mdns_hit.get("telnet_open")
                rtsp_open = True if g2h_ready else mdns_hit.get("rtsp_open")
                hap_open = bool(mdns_hit.get("hap_open"))
            peer_ha_online = False
            row_mac = _norm_mac_colon(str(row.get("mac") or ""))
            row_entry_id = str(row.get("ha_entry_id") or "")
            mdns_v6_hit = bool(row_mac and row_mac in mdns_v6_macs)
            if (row_mac or row_entry_id) and dreg is not None and ereg is not None and states is not None:
                with contextlib.suppress(Exception):
                    for d_entry in iter_device_entries(dreg):
                        if getattr(d_entry, "id", None) == getattr(ha_dev, "id", None):
                            continue
                        conns = getattr(d_entry, "connections", None) or ()
                        c_entries = getattr(d_entry, "config_entries", None) or ()
                        mac_hit = bool(row_mac and any(_norm_mac_colon(str(cv or "")) == row_mac for _ck, cv in conns))
                        entry_hit = bool(row_entry_id and row_entry_id in c_entries)
                        if mac_hit or entry_hit:
                            peer_ents = [
                                e
                                for e in iter_entity_entries(ereg)
                                if getattr(e, "device_id", None) == d_entry.id
                            ]
                            if any(
                                str(getattr(states.get(pe.entity_id), "state", "") or "").lower()
                                not in ("", "unavailable", "unknown")
                                for pe in peer_ents
                                if getattr(pe, "disabled_by", None) is None and getattr(pe, "entity_id", None)
                            ):
                                peer_ha_online = True
                                break
            if not peer_ha_online and (row_mac or norm_h):
                hub_devs = getattr(getattr(self.runtime, "hub", None), "devices", None) or {}
                for h_info in hub_devs.values():
                    if getattr(h_info, "online", None) is not True:
                        continue
                    if (row_mac and _norm_mac_colon(str(getattr(h_info, "mac", "") or "")) == row_mac) or (
                        norm_h and _norm_host(str(getattr(h_info, "ip", "") or "")) == norm_h
                    ):
                        peer_ha_online = True
                        break
            if live_ports is None:
                is_online = True
            elif kind == "rtsp":
                is_online = bool(
                    rtsp_open
                    or self._host_alive.get(norm_h, False)
                    or bool(mdns_hit)
                    or mdns_v6_hit
                    or peer_ha_online
                )
            else:
                is_online = bool(
                    rtsp_open
                    or telnet_open
                    or hap_open
                    or self._host_alive.get(norm_h, False)
                    or bool(mdns_hit)
                    or mdns_v6_hit
                    or peer_ha_online
                )
            if kind == "g2h_ram":
                is_ready = bool(rtsp_open or telnet_open or (rtsp_open is None and telnet_open is None))
                path_lbl = "G2H 内存直通" if is_ready else "G2H (待开启 Telnet)"
            elif kind == "aqara_rtsp":
                is_ready = bool(row.get("password") or telnet_open)
                path_lbl = "G2H Pro 直通" if is_ready else "G2H Pro (待开启 Telnet)"
            else:
                path_lbl = "RTSP 直通"
            if (
                allow_recheck
                and not self._is_stopped()
                and norm_h
                and (
                    (kind in ("g2h_ram", "aqara_rtsp") and (live_ports is None or not (rtsp_open or telnet_open)))
                    or (kind == "rtsp" and live_ports is not None and not rtsp_open)
                )
                and callable(spawn)
                and now >= self._port_recheck_next_ts.get(norm_h, 0.0)
                and (norm_h not in self._port_recheck_ts or now - self._port_recheck_ts[norm_h] >= 15.0)
                and norm_h not in self._port_recheck_inflight
            ):
                self._port_recheck_ts[norm_h] = now
                self._port_recheck_inflight.add(norm_h)
                try:
                    task = spawn(self._async_recheck_host_ports(norm_h, cfg_port))
                except Exception:
                    self._port_recheck_inflight.discard(norm_h)
                else:
                    if isinstance(task, asyncio.Task):
                        self._port_recheck_tasks[norm_h] = task

                        def _recheck_done(done_task: asyncio.Task[None], _nh: str = norm_h) -> None:
                            if self._port_recheck_tasks.get(_nh) is done_task:
                                self._port_recheck_tasks.pop(_nh, None)
                            if not done_task.cancelled():
                                done_task.exception()

                        task.add_done_callback(_recheck_done)
            ir_eid = ""
            if kind == "g2h_ram":
                ir_sw = self._ir_switches.get(sid)
                ir_eid = str(getattr(ir_sw, "entity_id", "") or "")
                if not ir_eid and ereg is not None:
                    with contextlib.suppress(Exception):
                        ir_eid = ereg.async_get_entity_id("switch", DOMAIN, f"unihome_video_ir_{sid}") or ""
            def _is_reg_disabled(entity_id: str) -> bool:
                if not entity_id or ereg is None:
                    return False
                with contextlib.suppress(Exception):
                    entry_obj = ereg.async_get(entity_id)
                    return entry_obj is not None and getattr(entry_obj, "disabled_by", None) is not None
                return False

            ent_list = [{
                "key": "camera",
                "entity_id": eid,
                "name": disp_name,
                "platform": "camera",
                "domain": "camera",
                "primary": True,
                "disabled": _is_reg_disabled(eid),
                "cur_val": state_val,
                "state": state_val,
            }] if eid else []
            if ir_eid:
                ir_st_obj = states.get(ir_eid) if states is not None else None
                ir_val = getattr(ir_st_obj, "state", None)
                if ir_val is None and sid in self._ir_state_by_sid:
                    ir_val = "on" if self._ir_state_by_sid[sid] else "off"
                ir_val = str(ir_val or "unknown")
                ir_row: dict[str, Any] = {
                    "key": "ir_led",
                    "entity_id": ir_eid,
                    "name": "红外夜视补光",
                    "platform": "switch",
                    "domain": "switch",
                    "primary": False,
                    "disabled": _is_reg_disabled(ir_eid),
                    "cur_val": ir_val,
                    "state": ir_val,
                }
                if kind == "g2h_ram":
                    ir_row["video_sid"] = sid
                ent_list.append(ir_row)
            did = f"video_{sid}"
            rows.append({
                "did": did,
                "ha_device_id": str(getattr(ha_dev, "id", "") or ""),
                "name": disp_name,
                "model": str(row.get("model") or row.get("brand") or "RTSP"),
                "model_name": str(row.get("brand") or "UniHome Video"),
                "room": room or None,
                "protocol": "webrtc_direct",
                "parent_did": "",
                "category": "camera",
                "online": is_online,
                "local": True,
                "path": path_lbl,
                "paths": [{"name": path_lbl, "kind": "webrtc_direct", "available": is_online, "p50_ms": None, "history": []}],
                "p50_ms": None,
                "p95_ms": None,
                "badge": {
                    "locality": "local",
                    "code": "only_path",
                    "why": None,
                    "order": [path_lbl],
                    "p50_ms": None,
                },
                "fallbacks": [],
                "entity_groups": {"control": len(ent_list), "sensor": 0, "config": 0, "diagnostic": 0},
                "entities": ent_list,
                "entity_count": len(ent_list),
                "excluded": did in excluded,
                "bridged_ha": True,
            })
        return rows
    def _prune_source_tracking(self, cfg: Mapping[str, Any]) -> None:
        sources = cfg.get("sources") or {}
        active_sids = set(sources)
        for sid in list(self._ir_state_by_sid):
            if sid not in active_sids:
                self._ir_state_by_sid.pop(sid, None)
        for sid in list(self._direct_still_gen):
            if sid not in active_sids and sid not in self._direct_still_inflight:
                self._direct_still_gen.pop(sid, None)
        for sid in list(self._stream_codecs_by_cam):
            if sid in self._direct_still_source_sigs and sid not in active_sids:
                self._stream_codecs_by_cam.pop(sid, None)
        known_hosts = {
            _norm_host(str(r.get("host") or ""))
            for r in sources.values()
            if isinstance(r, Mapping) and r.get("host")
        } | {
            _norm_host(str(c.get("host") or ""))
            for c in self._mdns_cache
            if c.get("host")
        }
        known_hosts.discard("")
        for host_map in (
            self._g2h_rtsp_ready_until,
            self._host_open_ports,
            self._host_alive,
            self._port_recheck_ts,
            self._port_recheck_next_ts,
            self._port_recheck_failures,
            self._mdns_rescan_next_ts,
            self._g2h_auto_heal_cooldown,
            self._g2h_auto_heal_failures,
        ):
            for nh in list(host_map):
                if nh not in known_hosts:
                    host_map.pop(nh, None)
        for nh, lock in list(self._g2h_activate_locks.items()):
            if nh not in known_hosts and not lock.locked():
                self._g2h_activate_locks.pop(nh, None)
        for key in list(self._host_probe_ts):
            if key[0] not in known_hosts:
                self._host_probe_ts.pop(key, None)
        for key in list(self._aqara_pro_urls_cache):
            if key[0] not in known_hosts:
                self._aqara_pro_urls_cache.pop(key, None)
    def _invalidate_source_stream_caches(self, row: Mapping[str, Any] | None) -> None:
        if not isinstance(row, Mapping):
            return
        host = _norm_host(str(row.get("host") or ""))
        if host:
            self._g2h_rtsp_ready_until.pop(host, None)
            for key in list(self._aqara_pro_urls_cache):
                if key[0] == host:
                    self._aqara_pro_urls_cache.pop(key, None)
        for url in self.build_source_stream_urls(row):
            self._rtsp_codecs_cache.pop(scrub_media_url(url), None)
    def apply_options(self) -> None:
        """Apply live changes under ``options['video']`` without rebuilding MIoT stack."""
        self._config_epoch += 1
        self._host_probe_ts.clear()
        cfg = self.config()
        new_sigs = {
            sid: self._direct_source_still_sig(row) for sid, row in cfg["sources"].items()
        }
        prev_sigs = self._direct_still_source_sigs
        prev_sources = (self._last_applied_cfg or {}).get("sources") or {}
        if not cfg["enabled"]:
            for sid in set(self._direct_still_cache) | set(self._direct_still_inflight) | set(prev_sigs):
                self._invalidate_direct_still(sid)
            self._rtsp_codecs_cache.clear()
            self._aqara_pro_urls_cache.clear()
            self._g2h_rtsp_ready_until.clear()
        else:
            for sid in set(prev_sigs) | set(new_sigs) | set(self._direct_still_cache) | set(self._direct_still_inflight):
                if prev_sigs.get(sid) != new_sigs.get(sid):
                    self._invalidate_direct_still(sid)
                    self._invalidate_source_stream_caches(prev_sources.get(sid))
                    self._invalidate_source_stream_caches(cfg["sources"].get(sid))
        self._prune_source_tracking(cfg)
        self._direct_still_source_sigs = new_sigs
        self.supervisor.idle_ttl_s = _effective_supervisor_idle_ttl(cfg["idle_ttl_s"])
        self.sync_direct_cameras()
        self.archive.apply_options()
        self._last_applied_cfg = cfg
    def note_device_event(self, did: str) -> None:
        """Notify the event clip archive when a camera/doorbell event arrives."""
        self.archive.note_device_event(did)
    def apply_options_if_needed(self) -> None:
        """Apply live video options only when normalized config has changed since last application."""
        if self.config() == self._last_applied_cfg:
            return
        self.apply_options()
    def attach_camera_platform(self, async_add_entities: Callable[[list[Any]], None]) -> None:
        """Called once by ``camera.async_setup_entry`` to register managed local RTSP entities."""
        self._camera_adder = async_add_entities
        self._try_register_provider()
        self.sync_direct_cameras()
    def enabled_direct_sources(self) -> dict[str, dict[str, Any]]:
        cfg = self.config()
        if not cfg["enabled"]:
            return {}
        return {
            sid: row
            for sid, row in cfg["sources"].items()
            if row.get("enabled") and row.get("host")
        }
    def _sync_direct_pool(
        self,
        adder: Callable[[list[Any]], None] | None,
        pool: dict[str, Any],
        want: Mapping[str, dict[str, Any]],
        factory: Callable[[str, dict[str, Any]], Any],
    ) -> bool:
        if adder is None:
            return False
        to_add: list[Any] = []
        for sid, row in want.items():
            ent = pool.get(sid)
            if ent is None:
                ent = factory(sid, row)
                pool[sid] = ent
                to_add.append(ent)
            else:
                ent.update_source_config(row)
        for sid, ent in list(pool.items()):
            if sid not in want:
                pool.pop(sid, None)
                ent.mark_disabled()
                rem = getattr(ent, "async_remove", None)
                if callable(rem) and getattr(ent, "hass", None) is not None and self.hass is not None:
                    spawn = getattr(self.hass, "async_create_task", None)
                    if callable(spawn):
                        with contextlib.suppress(Exception):
                            spawn(rem(force_remove=True))
        if to_add:
            adder(to_add)
        return True
    def sync_direct_cameras(self) -> None:
        """Add or update ``UniHomeDirectCamera`` entities cleanly via HA entity adder."""
        if self._camera_adder is None:
            return
        from ..camera import UniHomeDirectCamera

        if self._sync_direct_pool(
            self._camera_adder,
            self._direct_entities,
            self.enabled_direct_sources(),
            lambda sid, row: UniHomeDirectCamera(self.runtime, sid, row),
        ):
            self.sync_direct_switches()
            self._sync_direct_registries()
    def attach_switch_platform(self, async_add_entities: Callable[[list[Any]], None]) -> None:
        """Called once by ``switch.async_setup_entry`` to register G2H IR LED switches."""
        self._switch_adder = async_add_entities
        self.sync_direct_switches()
    def sync_direct_switches(self) -> None:
        """Add or update ``UniHomeG2hIrSwitch`` entities for enabled ``g2h_ram`` cameras."""
        if self._switch_adder is None:
            return
        from ..switch import UniHomeG2hIrSwitch

        want = {sid: row for sid, row in self.enabled_direct_sources().items() if row.get("kind") == "g2h_ram"}
        self._sync_direct_pool(
            self._switch_adder,
            self._ir_switches,
            want,
            lambda sid, row: UniHomeG2hIrSwitch(self.runtime, sid, row),
        )
    async def _async_probe_ports_resilient(
        self,
        host: str,
        ports: tuple[int, ...],
        *,
        first_timeout: float = 0.9,
        retry_timeout: float = 1.5,
    ) -> set[int]:
        """Probe TCP ports twice to absorb Wi-Fi DTIM wakeup jitter on G2H/G2H Pro."""
        open_p = set(await async_probe_host_ports(host, ports, timeout=first_timeout))
        if not open_p:
            open_p = set(await async_probe_host_ports(host, ports, timeout=retry_timeout))
        return open_p
    async def async_get_source_ir_led(self, sid: str, *, quiet: bool = False) -> dict[str, Any]:
        """Read G2H 940nm IR LED state over Telnet on demand."""
        row = self.enabled_direct_sources().get(sid) or self.config()["sources"].get(sid) or {}
        host = _norm_host(str(row.get("host") or ""))
        if not host or row.get("kind") != "g2h_ram":
            return {"ok": False, "error": "not_g2h"}
        open_p = await self._async_probe_ports_resilient(host, (23,))
        if 23 not in open_p:
            if quiet:
                return {"ok": False, "error": "telnet_closed"}
            raise HomeAssistantError(f"G2H ({host}) 尚未开启 Telnet (:23)")
        res = await async_get_g2h_ir_led(host, user=str(row.get("telnet_user") or "root"))
        if res.get("ok"):
            self._ir_state_by_sid[sid] = bool(res.get("ir_on"))
            self._record_host_ports(host, {23})
        return res
    async def async_set_source_ir_led(self, sid: str, enabled: bool) -> dict[str, Any]:
        """Turn G2H 940nm IR night-vision LEDs on or off over Telnet."""
        row = self.enabled_direct_sources().get(sid) or self.config()["sources"].get(sid) or {}
        host = _norm_host(str(row.get("host") or ""))
        if not host or row.get("kind") != "g2h_ram":
            raise HomeAssistantError("仅 G2H 摄像头支持通过 Telnet 控制红外夜视补光灯")
        open_p = await self._async_probe_ports_resilient(host, (23,))
        if 23 not in open_p:
            raise HomeAssistantError(f"G2H ({host}) 尚未开启 Telnet (:23)")
        res = await async_set_g2h_ir_led(host, enabled, user=str(row.get("telnet_user") or "root"))
        if res.get("ok") and not self._is_stopped():
            ir_on = bool(res.get("ir_on"))
            self._ir_state_by_sid[sid] = ir_on
            sw = self._ir_switches.get(sid)
            if sw is not None and callable(getattr(sw, "set_cached_state", None)):
                sw.set_cached_state(ir_on)
            self._record_host_ports(host, {23}, push=False)
            self._push_panel_rows_for_host(host)
        return res
    def build_source_stream_urls(self, row: Mapping[str, Any]) -> list[str]:
        """Return prioritized native producer URLs for a managed local video source."""
        kind = str(row.get("kind") or "rtsp")
        host = str(row.get("host") or "").strip()
        if not host:
            return []
        port = int(row.get("port") or _default_port(kind))
        path = str(row.get("path") or _default_path(kind))
        user = str(row.get("username") or "")
        pw = str(row.get("password") or "")
        urls = [build_rtsp_url(host=host, port=port, path=path, username=user, password=pw)]
        sub = str(row.get("sub_path") or "").strip()
        if sub and sub != path:
            urls.append(build_rtsp_url(host=host, port=port, path=sub, username=user, password=pw))
        return urls
    @staticmethod
    def _cam_cache_key(camera: Any) -> str:
        return str(
            getattr(camera, "entity_id", "")
            or getattr(camera, "source_id", "")
            or getattr(camera, "did", "")
            or id(camera)
        )
    def get_last_stream_codecs(self, camera: Any) -> tuple[str, ...]:
        return self._stream_codecs_by_cam.get(self._cam_cache_key(camera), ())
    def _prune_rtsp_codecs_cache(self, now: float) -> None:
        for key, (exp, _codecs, _status) in list(self._rtsp_codecs_cache.items()):
            if now >= exp:
                self._rtsp_codecs_cache.pop(key, None)
    def _cache_rtsp_codecs(
        self,
        cache_key: str,
        exp: float,
        codecs: tuple[str, ...],
        status: int,
        now: float,
    ) -> None:
        self._prune_rtsp_codecs_cache(now)
        self._rtsp_codecs_cache.pop(cache_key, None)
        while len(self._rtsp_codecs_cache) >= _RTSP_CODECS_CACHE_MAX_ENTRIES:
            self._rtsp_codecs_cache.popitem(last=False)
        self._rtsp_codecs_cache[cache_key] = (exp, codecs, status)
    def _prune_aqara_pro_urls_cache(self, now: float) -> None:
        for key, (exp, _urls) in list(self._aqara_pro_urls_cache.items()):
            if now >= exp:
                self._aqara_pro_urls_cache.pop(key, None)
    def _cache_aqara_pro_urls(self, key: tuple[str, str], urls: list[str], now: float) -> None:
        self._prune_aqara_pro_urls_cache(now)
        self._aqara_pro_urls_cache.pop(key, None)
        while len(self._aqara_pro_urls_cache) >= _AQARA_PRO_URL_MAX_ENTRIES:
            self._aqara_pro_urls_cache.popitem(last=False)
        self._aqara_pro_urls_cache[key] = (now + _AQARA_PRO_URL_TTL_S, list(urls))
    async def _async_refresh_rtsp_codecs(self, url: str) -> tuple[tuple[str, ...], int]:
        stop_epoch = self._stop_epoch
        cache_key = scrub_media_url(url)
        with contextlib.suppress(Exception):
            res = await async_probe_rtsp(url, timeout=2.5, method="DESCRIBE")
            status = int(
                res.get("status")
                or (200 if res.get("ok") else (100 if res.get("reachable") else 0))
            )
            if res.get("ok"):
                codecs = tuple(str(c).upper() for c in (res.get("codecs") or ()))
                ttl = _RTSP_CODECS_TTL_S if codecs else 60.0
                if not self._is_stopped(stop_epoch):
                    done_now = time.monotonic()
                    self._cache_rtsp_codecs(cache_key, done_now + ttl, codecs, status, done_now)
                return codecs, status
            return (), status
        return (), 0
    def _schedule_bg_refresh(self, key: Any, factory: Callable[[], Any]) -> None:
        if not self._started or self._is_stopped() or self.hass is None:
            return
        cur = self._bg_refresh_tasks.get(key)
        if cur is not None and not cur.done():
            return
        spawn = getattr(self.hass, "async_create_task", None)
        if not callable(spawn):
            return
        coro = factory()
        try:
            task = spawn(coro)
        except Exception:
            with contextlib.suppress(Exception):
                coro.close()
            return
        if isinstance(task, asyncio.Task):
            self._bg_refresh_tasks[key] = task

            def _done(done_task: asyncio.Task[Any], _k: Any = key) -> None:
                if self._bg_refresh_tasks.get(_k) is done_task:
                    self._bg_refresh_tasks.pop(_k, None)
                if not done_task.cancelled():
                    done_task.exception()

            task.add_done_callback(_done)
        elif hasattr(task, "add_done_callback"):
            task.add_done_callback(lambda d: None if d.cancelled() else d.exception())
    async def _async_get_rtsp_codecs(self, url: str) -> tuple[tuple[str, ...], int]:
        now = time.monotonic()
        self._prune_rtsp_codecs_cache(now)
        cache_key = scrub_media_url(url)
        cached = self._rtsp_codecs_cache.get(cache_key)
        if cached is not None and now < cached[0]:
            self._rtsp_codecs_cache.move_to_end(cache_key)
            if cached[1] and (cached[0] - now) < (_RTSP_CODECS_TTL_S - _RTSP_CODECS_REFRESH_S):
                self._schedule_bg_refresh(
                    ("rtsp", cache_key),
                    lambda: self._async_refresh_rtsp_codecs(url),
                )
            return cached[1], cached[2]
        return await self._async_refresh_rtsp_codecs(url)

    async def async_resolve_live_stream(self, camera: Any, offer_sdp: str = "") -> list[str]:
        """Resolve an active producer URL list when the user clicks Play on a WebRTC player."""
        cam_key = self._cam_cache_key(camera)
        self._stream_codecs_by_cam.pop(cam_key, None)
        sid_pre = getattr(camera, "source_id", "")
        if sid_pre:
            # Yield camera RTSP/ffmpeg capacity immediately to live WebRTC if a cold snapshot is inflight.
            self._direct_still.cancel_inflight_only(sid_pre)
        raw_uri = await camera.stream_source()
        if not raw_uri:
            return []
        if raw_uri.startswith("unihome-g2h://"):
            sid = getattr(camera, "source_id", "")
            row = self.enabled_direct_sources().get(sid) or {}
            host = _norm_host(str(row.get("host") or ""))
            if not host:
                host = _norm_host(urlsplit(raw_uri).hostname or "")
            chan = str(row.get("path") or "/14").lstrip("/") or "14"
            if time.monotonic() >= self._g2h_rtsp_ready_until.get(host, 0.0):
                lock = self._g2h_activate_locks.setdefault(host, asyncio.Lock())
                async with lock:
                    now = time.monotonic()
                    if now >= self._g2h_rtsp_ready_until.get(host, 0.0):
                        open_p = await self._async_probe_ports_resilient(host, (23, 554))
                        self._record_host_ports(host, open_p, replace_ports=(23, 554))
                        if 554 in open_p:
                            self._g2h_rtsp_ready_until[host] = now + _G2H_RTSP_READY_TTL_S
                        else:
                            if 23 not in open_p:
                                raise HomeAssistantError(
                                    f"G2H ({host}) 尚未开启 Telnet (:23)；开启 Telnet 后点击播放即可自动激活纯内存无损 RTSP（不影响 HomeKit）"
                                )
                            if not row.get("auto_ram_rtsp", False):
                                raise HomeAssistantError(
                                    f"G2H ({host}) 尚未激活内存 RTSP；请在视频面板显式点击「启用」后再播放"
                                )
                            res = await async_enable_g2h_ram_rtsp(
                                host,
                                user=str(row.get("telnet_user") or "root"),
                                channel=chan,
                            )
                            if not res.get("ok"):
                                raise HomeAssistantError(f"G2H 内存 RTSP 激活失败: {res.get('error') or '未知错误'}")
                            self._g2h_rtsp_ready_until[host] = time.monotonic() + _G2H_RTSP_READY_TTL_S
                            self._record_host_ports(host, {23, 554})
            self._stream_codecs_by_cam[cam_key] = ("H264", "AAC")
            urls = self.build_source_stream_urls({**row, "host": host, "port": 554, "path": f"/{chan}"})
            return [urls[0]] if urls else []

        if raw_uri.startswith("unihome-aqara-rtsp://"):
            sid = getattr(camera, "source_id", "")
            row = self.enabled_direct_sources().get(sid) or {}
            host = _norm_host(str(row.get("host") or ""))
            if not host:
                host = _norm_host(urlsplit(raw_uri).hostname or "")
            port = int(row.get("port") or 8554)
            chan = str(row.get("path") or "/1080p").lstrip("/") or "1080p"
            if row.get("username") or row.get("password"):
                urls = self.build_source_stream_urls({**row, "host": host, "port": port, "path": f"/{chan}"})
                codecs, status = await self._async_get_rtsp_codecs(urls[0])
                if status == 200:
                    self._record_host_ports(host, {port})
                    self._stream_codecs_by_cam[cam_key] = codecs
                    return urls
            cache_key = (host, chan)
            now_pro = time.monotonic()
            self._prune_aqara_pro_urls_cache(now_pro)
            cached_pro = self._aqara_pro_urls_cache.get(cache_key)
            if cached_pro is not None and now_pro < cached_pro[0]:
                self._aqara_pro_urls_cache.move_to_end(cache_key)
                if (cached_pro[0] - now_pro) < (_AQARA_PRO_URL_TTL_S - _AQARA_PRO_URL_REFRESH_S):
                    t_user = str(row.get("telnet_user") or "root")
                    self._schedule_bg_refresh(
                        ("aqara_pro", host, chan),
                        lambda: self._async_refresh_aqara_pro_urls(host, chan, t_user),
                    )
                self._stream_codecs_by_cam[cam_key] = ("H264", "PCMA")
                return list(cached_pro[1])
            open_p = await self._async_probe_ports_resilient(host, (23,))
            if 23 in open_p:
                urls = await async_fetch_aqara_pro_rtsp_urls(
                    host,
                    user=str(row.get("telnet_user") or "root"),
                    channel=chan,
                )
                if urls:
                    if not self._is_stopped():
                        self._cache_aqara_pro_urls(cache_key, urls, time.monotonic())
                        self._record_host_ports(host, {23, port})
                        self._stream_codecs_by_cam[cam_key] = ("H264", "PCMA")
                    return urls
            raise HomeAssistantError(
                f"G2H Pro ({host}) 机身 8554 端口使用系统动态密钥（Aqara App 不显示该密码）；为 G2H Pro 开启 Telnet (:23) 后无需填密码即可自动读取密钥无损直通，HomeKit 不受影响"
            )

        if raw_uri.startswith("unihome-xiaomi://"):
            did = str(getattr(camera, "did", "") or "")
            info = getattr(camera, "info", None)
            model = str(getattr(info, "model", "") or "")
            ip = str(getattr(info, "ip", "") or "")
            act_fn = getattr(camera, "action", None)
            p2p_action = (act_fn("start_p2p_stream") or act_fn("start_p2p")) if callable(act_fn) else None
            p2p_tuple = (p2p_action.siid, p2p_action.aiid) if p2p_action is not None else None
            has_fn = getattr(camera, "has", None)
            is_battery = is_battery_p2p_model(model) or bool(callable(has_fn) and has_fn("battery_level"))
            p2p_kwargs: dict[str, Any] = {
                "did": did,
                "model": model,
                "host": ip,
                "p2p_start_action": p2p_tuple,
            }
            if accepts_kw(self.xiaomi.async_build_live_p2p_url, "is_battery"):
                p2p_kwargs["is_battery"] = is_battery
            p2p_url = await self.xiaomi.async_build_live_p2p_url(**p2p_kwargs)
            return [p2p_url]

        sid = getattr(camera, "source_id", "")
        row = self.enabled_direct_sources().get(sid) if sid else None
        if row is not None and raw_uri.startswith(("rtsp://", "rtsps://")):
            urls = self.build_source_stream_urls(row)
            if urls:
                offer_low = str(offer_sdp or "").lower()

                async def _probe_pair(cand_urls: list[str]) -> tuple[tuple[str, ...], int, tuple[str, ...]]:
                    p0, s0 = await self._async_get_rtsp_codecs(cand_urls[0])
                    if (
                        len(cand_urls) >= 2
                        and offer_low
                        and "h265/90000" not in offer_low
                        and "H265" in p0
                        and "H264" not in p0
                    ):
                        p1, _s1 = await self._async_get_rtsp_codecs(cand_urls[1])
                        return p0, s0, p1
                    return p0, s0, ()

                c0, st0, c1 = await _probe_pair(urls)
                if not c0 and st0 == 404 and (fb_path := ezviz_fallback_path(str(row.get("path") or ""))):
                    fb_urls = self.build_source_stream_urls({**row, "path": fb_path, "sub_path": infer_rtsp_sub_path(fb_path)})
                    if fb_urls:
                        urls = fb_urls
                        c0, st0, c1 = await _probe_pair(urls)
                host_s = str(row.get("host") or "")
                cfg_port = int(row.get("port") or _default_port(str(row.get("kind") or "rtsp")))
                if host_s:
                    if c0 or st0 > 0:
                        self._record_host_ports(host_s, {cfg_port})
                    else:
                        self._record_host_ports(host_s, set(), replace_ports=(cfg_port,), host_alive=False)
                if (
                    len(urls) >= 2
                    and offer_low
                    and "h265/90000" not in offer_low
                    and "H265" in c0
                    and "H264" not in c0
                    and "H264" in c1
                ):
                    self._stream_codecs_by_cam[cam_key] = c1
                    return [urls[1]]
                if c0:
                    self._stream_codecs_by_cam[cam_key] = c0
                return urls

        return [raw_uri]
    async def async_on_stream_closed(self, camera: Any) -> None:
        """Send stop-stream to sleeping Xiaomi devices when WebRTC viewers disconnect."""
        did = str(getattr(camera, "did", "") or "")
        info = getattr(camera, "info", None)
        model = str(getattr(info, "model", "") or "")
        act_fn = getattr(camera, "action", None)
        if not did or not callable(act_fn):
            return
        has_fn = getattr(camera, "has", None)
        if is_battery_p2p_model(model) or bool(callable(has_fn) and has_fn("battery_level")):
            stop_act = act_fn("stop_stream") or act_fn("stop_p2p_stream") or act_fn("stop_p2p")
            if stop_act is not None:
                await self.xiaomi.async_stop_p2p_stream(did=did, stop_action=(stop_act.siid, stop_act.aiid))
    async def async_get_provider_still(
        self,
        camera: Any,
        width: int | None = None,
        height: int | None = None,
    ) -> bytes | None:
        if hasattr(camera, "did") and hasattr(camera, "info"):
            return await self.async_get_xiaomi_still(str(camera.did), str(getattr(camera.info, "model", "") or ""))
        sid = getattr(camera, "source_id", "")
        if sid:
            return await self.async_get_direct_still(sid)
        return None
    async def async_get_xiaomi_still(self, did: str, model: str) -> bytes | None:
        return await self.xiaomi.async_get_cloud_event_still(did, model)
    def _clear_direct_still_cache(self) -> None:
        self._direct_still.clear_entries()
    def _invalidate_direct_still(self, source_id: str, *, cancel_inflight: bool = True) -> None:
        if not source_id:
            return
        self._direct_still.invalidate(source_id, cancel_inflight=cancel_inflight)
    def _prune_direct_still_cache(self, now: float) -> None:
        self._direct_still.prune(now)
    def _cache_direct_still(self, source_id: str, data: bytes | None, now: float) -> None:
        self._direct_still.put(source_id, data, now, reject_empty=True)
    def _direct_still_result_valid(
        self,
        source_id: str,
        *,
        stop_epoch: int | None,
        gen: int | None,
    ) -> bool:
        if self._is_stopped(stop_epoch):
            return False
        if not self._direct_still.is_gen_current(source_id, gen):
            return False
        return source_id in self.enabled_direct_sources()
    async def _async_fetch_direct_still(
        self,
        source_id: str,
        row: Mapping[str, Any],
        *,
        stop_epoch: int | None = None,
        gen: int | None = None,
    ) -> bytes | None:
        if stop_epoch is None:
            stop_epoch = self._stop_epoch
        if gen is None:
            gen = self._direct_still_gen.get(source_id, 0)
        ent = self._direct_entities.get(source_id)
        eid = str(getattr(ent, "entity_id", "") or "")
        if eid:
            live_stream_id = _STREAM_ID_RE.sub("_", eid)
            live_fn = getattr(self.supervisor, "async_get_live_snapshot", None)
            if callable(live_fn):
                live_data = await live_fn(live_stream_id)
                if live_data:
                    if self._direct_still_result_valid(source_id, stop_epoch=stop_epoch, gen=gen):
                        self._cache_direct_still(source_id, live_data, time.monotonic())
                    return live_data
        if is_battery_p2p_model(str(row.get("model") or "")):
            if self._direct_still_result_valid(source_id, stop_epoch=stop_epoch, gen=gen):
                self._cache_direct_still(source_id, None, time.monotonic())
            return None
        kind = str(row.get("kind") or "rtsp")
        host = str(row.get("host") or "")
        chan = str(row.get("path") or _default_path(kind))
        urls: list[str] = []
        if kind == "aqara_rtsp" and not (row.get("username") or row.get("password")):
            norm_h = _norm_host(host)
            pro_chan = chan.lstrip("/") or "1080p"
            now_pro = time.monotonic()
            self._prune_aqara_pro_urls_cache(now_pro)
            cached_pro = self._aqara_pro_urls_cache.get((norm_h, pro_chan))
            if cached_pro is not None and now_pro < cached_pro[0]:
                self._aqara_pro_urls_cache.move_to_end((norm_h, pro_chan))
                urls = list(cached_pro[1])
            else:
                open_p = await self._async_probe_ports_resilient(
                    norm_h, (23,), first_timeout=0.5, retry_timeout=0.9
                )
                if 23 in open_p and not self._is_stopped(stop_epoch):
                    with contextlib.suppress(Exception):
                        urls = await async_fetch_aqara_pro_rtsp_urls(
                            norm_h,
                            user=str(row.get("telnet_user") or "root"),
                            channel=pro_chan,
                        )
                        if urls and not self._is_stopped(stop_epoch):
                            self._cache_aqara_pro_urls((norm_h, pro_chan), urls, time.monotonic())
        if not urls:
            norm_h = _norm_host(host)
            cfg_port = int(row.get("port") or _default_port(kind))
            if kind == "g2h_ram" and norm_h:
                known_p = self._host_open_ports.get(norm_h)
                g2h_ready = time.monotonic() < self._g2h_rtsp_ready_until.get(norm_h, 0.0)
                if not g2h_ready and (known_p is None or cfg_port not in known_p):
                    if self._direct_still_result_valid(source_id, stop_epoch=stop_epoch, gen=gen):
                        self._cache_direct_still(source_id, None, time.monotonic())
                    return None
            # Quick preflight check avoids blocking if a camera is unreachable or lacks credentials.
            probe = await async_probe_rtsp(
                build_rtsp_url(
                    host=host,
                    port=cfg_port,
                    path=chan,
                    username=str(row.get("username") or ""),
                    password=str(row.get("password") or ""),
                ),
                timeout=2.5,
                method="DESCRIBE",
            )
            eff_row: Mapping[str, Any] = row
            if not probe.get("ok") and probe.get("status") == 404 and (fb_path := ezviz_fallback_path(chan)):
                fb_probe = await async_probe_rtsp(
                    build_rtsp_url(
                        host=host,
                        port=cfg_port,
                        path=fb_path,
                        username=str(row.get("username") or ""),
                        password=str(row.get("password") or ""),
                    ),
                    timeout=2.5,
                    method="DESCRIBE",
                )
                if fb_probe.get("ok"):
                    probe = fb_probe
                    eff_row = {**row, "path": fb_path, "sub_path": infer_rtsp_sub_path(fb_path)}
            if host and not self._is_stopped(stop_epoch):
                if probe.get("ok") or probe.get("status") or probe.get("reachable"):
                    self._record_host_ports(host, {cfg_port}, invalidate_still=False)
                elif probe.get("host_alive"):
                    self._record_host_ports(host, set(), invalidate_still=False, host_alive=True)
                elif norm_h:
                    recheck_p = await self._async_probe_ports_resilient(
                        norm_h, (cfg_port,), first_timeout=0.8, retry_timeout=1.2
                    )
                    if cfg_port in recheck_p:
                        self._record_host_ports(host, set(), invalidate_still=False, host_alive=True)
                    elif not self._host_alive.get(norm_h, False):
                        self._record_host_ports(
                            host, set(), replace_ports=(cfg_port,), invalidate_still=False, host_alive=False
                        )
            if not probe.get("ok"):
                if self._direct_still_result_valid(source_id, stop_epoch=stop_epoch, gen=gen):
                    self._cache_direct_still(source_id, None, time.monotonic())
                return None
            urls = self.build_source_stream_urls(eff_row)
        if not urls or self._is_stopped(stop_epoch):
            if self._direct_still_result_valid(source_id, stop_epoch=stop_epoch, gen=gen):
                self._cache_direct_still(source_id, None, time.monotonic())
            return None
        data = await self.supervisor.async_get_snapshot(f"still_{source_id}", urls)
        if self._direct_still_result_valid(source_id, stop_epoch=stop_epoch, gen=gen):
            self._cache_direct_still(source_id, data or None, time.monotonic())
        return data
    async def async_get_direct_still(self, source_id: str) -> bytes | None:
        if self._is_stopped():
            return None
        row = self.enabled_direct_sources().get(source_id)
        if not row:
            return None
        hit, cached_val = self._direct_still.get(source_id, time.monotonic())
        if hit:
            return cached_val
        inflight = self._direct_still_inflight.get(source_id)
        if inflight is not None and not inflight.done():
            return await asyncio.shield(inflight)
        stop_epoch = self._stop_epoch
        gen = self._direct_still.current_gen(source_id)
        task = asyncio.create_task(
            self._async_fetch_direct_still(source_id, row, stop_epoch=stop_epoch, gen=gen)
        )
        self._direct_still.track_task(source_id, task)
        return await asyncio.shield(task)
    def _iter_camera_states(self) -> list[Any]:
        states = getattr(self.hass, "states", None)
        all_fn = getattr(states, "async_all", None) if states is not None else None
        if not callable(all_fn):
            return []
        try:
            return list(all_fn("camera"))
        except TypeError:
            return [
                st for st in all_fn()
                if str(getattr(st, "entity_id", "") or "").startswith("camera.")
            ]
    def resolve_lock_camera_entity(self, lock_did: str, lock_room: str | None = None) -> str:
        """Return configured or same-room camera entity_id paired with a door lock."""
        cfg = self.config()
        explicit = cfg["lock_cameras"].get(lock_did)
        if explicit:
            return explicit
        if not lock_room or self.hass is None:
            return ""
        # Auto-match same-room Xiaomi cateye / video doorbell / doorway camera.
        room_norm = str(lock_room or "").strip()
        if not room_norm:
            return ""
        with contextlib.suppress(Exception):
            from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er

            dreg = dr.async_get(self.hass)
            ereg = er.async_get(self.hass)
            areg = ar.async_get(self.hass)
            candidates: list[tuple[int, str]] = []
            for state in self._iter_camera_states():
                eid = str(getattr(state, "entity_id", "") or "")
                if not eid.startswith("camera."):
                    continue
                ent = ereg.async_get(eid)
                dev = dreg.async_get(ent.device_id) if ent and ent.device_id else None
                area_id = (ent.area_id if ent else None) or (dev.area_id if dev else None)
                area = areg.async_get_area(area_id) if area_id else None
                if not area or str(area.name or "").strip() != room_norm:
                    continue
                model = str(getattr(dev, "model", "") or "").lower()
                score = 0 if ("cateye" in model or "doorbell" in model or "猫眼" in eid or "mao_yan" in eid) else 1
                candidates.append((score, eid))
            if candidates:
                candidates.sort()
                return candidates[0][1]
        return ""
    def list_camera_choices(self) -> list[dict[str, str]]:
        """Return all available ``camera.*`` entity choices in HA for lock pairing UI."""
        if self.hass is None:
            return []
        out: list[dict[str, str]] = []
        with contextlib.suppress(Exception):
            for state in self._iter_camera_states():
                eid = str(getattr(state, "entity_id", "") or "")
                if not eid.startswith("camera."):
                    continue
                attrs = getattr(state, "attributes", None) or {}
                out.append({
                    "entity_id": eid,
                    "name": str(attrs.get("friendly_name") or eid),
                    "state": str(getattr(state, "state", "") or "unknown"),
                })
        out.sort(key=lambda r: (r["name"].lower(), r["entity_id"]))
        return out
    async def async_build_panel_summary(self, *, force_probe: bool = False) -> dict[str, Any]:
        """Assemble redacted ``video`` block for ``unihome/ecosystems`` with live port reachability."""
        if not self._scan_done and self.hass is not None:
            with contextlib.suppress(Exception):
                await self.async_scan(timeout=1.4)
        cfg = self.config()
        discovered = self._discovered_candidates()
        merged: dict[str, dict[str, Any]] = {}
        for row in discovered:
            sid = row["id"]
            merged[sid] = {**_strip_source_password(row), "configured": False, "enabled": False}

        for sid, row in cfg["sources"].items():
            clean = _strip_source_password(row)
            disc_sid = _match_unconfigured_sid(merged, sid, clean)
            prev = merged.pop(disc_sid, {}) if disc_sid else merged.get(sid, {})
            merged_row = _merge_source_row(prev, clean, sid)
            merged_row["configured"] = True
            merged[sid] = merged_row

        # Singleflight + short-TTL TCP checks so UI renders fast without N-request probe amplification.
        ports_needed: dict[str, set[int]] = {}
        raw_host_by_norm: dict[str, str] = {}
        for item in merged.values():
            host_str = str(item.get("host") or "")
            if not host_str:
                continue
            if item.get("ha_disabled") or (item.get("configured") and not item.get("enabled", True)):
                continue
            if is_battery_p2p_model(str(item.get("model") or "")):
                continue
            kind = str(item.get("kind") or "rtsp")
            cfg_port = 0
            raw_p = item.get("port")
            if not isinstance(raw_p, bool):
                with contextlib.suppress(TypeError, ValueError, OverflowError):
                    p_val = int(raw_p or 0)
                    if 1 <= p_val <= 65535:
                        cfg_port = p_val
            eff_port = cfg_port or _default_port(kind)
            norm_h = _norm_host(host_str)
            raw_host_by_norm.setdefault(norm_h, host_str)
            pset = ports_needed.setdefault(norm_h, set())
            if kind in ("g2h_ram", "aqara_rtsp"):
                pset.update((23, eff_port))
            else:
                pset.add(eff_port)

        ports_by_host: dict[str, set[int]] = {}
        to_probe: list[tuple[str, tuple[int, ...]]] = []
        now = time.monotonic()
        spawn = getattr(self.hass, "async_create_task", None) if self.hass is not None else None
        for norm_h in sorted(ports_needed):
            ptuple = tuple(sorted(ports_needed[norm_h]))
            key = (norm_h, ptuple)
            ts = self._host_probe_ts.get(key)
            if not force_probe and ts is not None and norm_h in self._host_open_ports:
                cached_ports = set(self._host_open_ports[norm_h]) & set(ptuple)
                ports_by_host[norm_h] = cached_ports
                if (now - ts) >= _PANEL_PORT_CACHE_TTL_S and self._started and callable(spawn):
                    with contextlib.suppress(Exception):
                        spawn(self._async_probe_host_ports_shared(raw_host_by_norm[norm_h], ptuple, timeout=0.65))
                elif (now - ts) >= _PANEL_PORT_CACHE_TTL_S and not self._started:
                    to_probe.append((norm_h, ptuple))
            else:
                to_probe.append((norm_h, ptuple))

        if to_probe:
            prev_ports = {
                nh: (set(self._host_open_ports[nh]) if nh in self._host_open_ports else None)
                for nh, _pt in to_probe
            }
            checks = await asyncio.gather(
                *(
                    self._async_probe_host_ports_shared(
                        raw_host_by_norm[nh],
                        pt,
                        timeout=0.65,
                        push=False,
                    )
                    for nh, pt in to_probe
                ),
                return_exceptions=True,
            )
            changed_hosts: set[str] = set()
            for (nh, _pt), chk in zip(to_probe, checks, strict=True):
                ports_by_host[nh] = set(chk) if isinstance(chk, set) else set()
                if nh in self._host_open_ports and prev_ports.get(nh) != self._host_open_ports.get(nh):
                    changed_hosts.add(nh)
            if changed_hosts:
                self._push_panel_rows_for_hosts(changed_hosts)

        for item in merged.values():
            open_p = ports_by_host.get(_norm_host(str(item.get("host") or "")), set())
            kind = str(item.get("kind") or "rtsp")
            eff_port = int(item.get("port") or _default_port(kind))
            if kind in ("g2h_ram", "aqara_rtsp"):
                item["telnet_open"] = 23 in open_p
            item["rtsp_open"] = eff_port in open_p

        # Attach bound HA camera entity_id if present.
        if self.hass is not None:
            for sid, item in merged.items():
                ent = self._direct_entities.get(sid)
                if ent is not None and getattr(ent, "entity_id", None):
                    item["entity_id"] = ent.entity_id

        xm_status = await self.xiaomi.async_status()
        arc_status = await self.archive.async_status()
        return {
            "enabled": cfg["enabled"],
            "engine": self.supervisor.status_dict(),
            "xiaomi_auth": xm_status,
            "sources": sorted(merged.values(), key=lambda r: (str(r.get("kind") or ""), str(r.get("name") or "").lower())),
            "lock_cameras": dict(cfg["lock_cameras"]),
            "camera_choices": self.list_camera_choices(),
            "archive": arc_status,
        }
    def _save_config(self, cfg: dict[str, Any]) -> None:
        norm_cfg = normalize_video_options(cfg)
        if norm_cfg == self.config():
            return
        update_entry_options(self.hass, self.entry, video=norm_cfg)
        self.apply_options_if_needed()

    async def async_handle_ws_action(self, action: str, msg: Mapping[str, Any]) -> dict[str, Any]:
        """Execute a panel ``protocol='video'`` action and return safe JSON payload."""
        raw_cfg = dict(msg.get("config") or {})
        cfg = self.config()
        sources = dict(cfg["sources"])

        if action == "hibernate":
            if self.provider is not None:
                await self.provider.async_close_all_sessions()
            await self.supervisor.async_stop()
            return {"ok": True, "video": await self.async_build_panel_summary()}

        if action == "refresh_still":
            cam_eid = str(raw_cfg.get("entity_id") or "").strip()
            if not cam_eid:
                raise ValueError("entity_id is required")
            inval_direct = False
            for dsid, ent in self._direct_entities.items():
                if getattr(ent, "entity_id", "") == cam_eid:
                    self._invalidate_direct_still(dsid)
                    inval_direct = True
            inval_did = False
            is_third_party = False
            if self.hass is not None:
                with contextlib.suppress(Exception):
                    from homeassistant.helpers import device_registry as dr, entity_registry as er

                    ereg = er.async_get(self.hass)
                    reg_e = ereg.async_get(cam_eid)
                    uid = str(getattr(reg_e, "unique_id", "") or "")
                    if uid.startswith("unihome_video_"):
                        self._invalidate_direct_still(uid.removeprefix("unihome_video_"))
                        inval_direct = True
                    if reg_e is not None:
                        plat = str(getattr(reg_e, "platform", "") or "")
                        if plat and plat != DOMAIN:
                            is_third_party = True
                    dev_id = getattr(reg_e, "device_id", None) if reg_e is not None else None
                    if dev_id:
                        dev = dr.async_get(self.hass).async_get(dev_id)
                        for ns, ident in iter_pairs(getattr(dev, "identifiers", ())):
                            if ns == DOMAIN and ident and not ident.startswith("video_"):
                                self.xiaomi.invalidate_still(ident)
                                inval_did = True
            if not inval_did and not inval_direct and not is_third_party:
                self.xiaomi.clear_still_cache()
            if self.hass is None:
                return {"ok": True, "entity_id": cam_eid, "has_image": False}
            try:
                from homeassistant.components.camera import async_get_image

                img = await async_get_image(self.hass, cam_eid, timeout=8)
                has_img = bool(getattr(img, "content", None))
                return {"ok": has_img, "entity_id": cam_eid, "has_image": has_img}
            except Exception as err:
                return {"ok": False, "entity_id": cam_eid, "has_image": False, "error": scrub_media_url(str(err))}

        if action == "scan":
            await self.async_scan(timeout=1.8)
            return {"ok": True, "video": await self.async_build_panel_summary(force_probe=False)}

        if action == "xm_qr_start":
            reg = str(raw_cfg.get("region") or self.runtime.option("cloud_region") or "cn")
            res = await self.xiaomi.async_qr_start(reg)
            return {**res, "video": await self.async_build_panel_summary()}

        if action == "xm_qr_poll":
            lid = str(raw_cfg.get("login_id") or "")
            res = await self.xiaomi.async_qr_poll(lid)
            if res.get("status") == "pending":
                return res
            return {**res, "video": await self.async_build_panel_summary()}

        if action == "xm_pwd_login":
            reg = str(raw_cfg.get("region") or self.runtime.option("cloud_region") or "cn")
            res = await self.xiaomi.async_password_login(
                str(raw_cfg.get("username") or ""),
                str(raw_cfg.get("password") or ""),
                reg,
            )
            return {**res, "video": await self.async_build_panel_summary()}

        if action == "xm_verify_2fa":
            res = await self.xiaomi.async_verify_2fa(
                str(raw_cfg.get("verify_id") or ""),
                str(raw_cfg.get("code") or ""),
            )
            return {**res, "video": await self.async_build_panel_summary()}

        if action == "xm_logout":
            res = await self.xiaomi.async_logout()
            return {**res, "video": await self.async_build_panel_summary()}

        if action == "pair_lock":
            lock_did = str(raw_cfg.get("lock_did") or "").strip()
            cam_eid = str(raw_cfg.get("camera_entity_id") or "").strip()
            if not lock_did:
                raise ValueError("lock_did is required")
            lc = dict(cfg["lock_cameras"])
            if cam_eid and cam_eid.startswith("camera."):
                if lc.get(lock_did) != cam_eid:
                    lc[lock_did] = cam_eid
                    cfg["lock_cameras"] = lc
                    self._save_config(cfg)
            elif lock_did in lc:
                lc.pop(lock_did, None)
                cfg["lock_cameras"] = lc
                self._save_config(cfg)
            return {"ok": True, "lock_cameras": lc, "video": await self.async_build_panel_summary()}

        if action == "delete_source":
            sid = str(raw_cfg.get("id") or "").strip()
            if not sid:
                raise ValueError("source id is required")
            self._invalidate_direct_still(sid)
            if sid in sources:
                sources.pop(sid, None)
                cfg["sources"] = sources
                self._save_config(cfg)
            self._ir_state_by_sid.pop(sid, None)
            self._stream_codecs_by_cam.pop(sid, None)
            return {"ok": True, "video": await self.async_build_panel_summary(force_probe=True)}

        if action == "save_source":
            sid = str(raw_cfg.get("id") or "").strip()
            existing = sources.get(sid) or {}
            cand = next((c for c in self._discovered_candidates() if c["id"] == sid), {}) if sid else {}
            merged_in = {**cand, **existing, **raw_cfg}
            kind = str(merged_in.get("kind") or "rtsp").strip().lower()
            host = _norm_host(str(merged_in.get("host") or ""))
            if not host:
                raise ValueError("摄像头 IP/主机地址不能为空")
            if sid not in sources and kind in ("g2h_ram", "aqara_rtsp"):
                matched_saved = _find_matching_saved_g2h_sid(
                    sources,
                    kind=kind,
                    host=host,
                    mac=str(merged_in.get("mac") or ""),
                )
                if matched_saved:
                    sid = matched_saved
                    existing = sources.get(sid) or {}
                    merged_in = {**cand, **existing, **raw_cfg}
            if not sid:
                port_val = int(merged_in.get("port") or _default_port(kind))
                path_val = str(merged_in.get("path") or _default_path(kind)).strip()
                base_id = f"{kind}_{slug_source_id(str(merged_in.get('mac') or host))}"
                if base_id in sources or port_val not in (554, 8554) or path_val not in ("", "/14", "/1080p", "/stream1"):
                    cand_sid = f"{base_id}_{port_val}_{slug_source_id(path_val)}"
                    if cand_sid in sources:
                        idx = 2
                        while f"{cand_sid}_{idx}" in sources:
                            idx += 1
                        cand_sid = f"{cand_sid}_{idx}"
                    sid = cand_sid
                else:
                    sid = base_id
            raw_pw = str(raw_cfg.get("password") or "")
            if raw_pw == MASK or (not raw_pw and bool(raw_cfg.get("keep_password", True))):
                final_pw = str(existing.get("password") or cand.get("password") or "")
            else:
                final_pw = raw_pw
            self._invalidate_direct_still(sid)
            merged = normalize_video_options({
                **cfg,
                "sources": {
                    **sources,
                    sid: {
                        **merged_in,
                        "id": sid,
                        "kind": kind if kind in _ALLOWED_KINDS else existing.get("kind", "rtsp"),
                        "host": host,
                        "password": final_pw,
                        "enabled": bool(raw_cfg.get("enabled", True)),
                    },
                },
            })
            self._save_config(merged)
            return {"ok": True, "source_id": sid, "video": await self.async_build_panel_summary(force_probe=True)}

        if action == "probe_source":
            sid = str(raw_cfg.get("id") or "").strip()
            existing = sources.get(sid) or {}
            cand = next((c for c in self._discovered_candidates() if c["id"] == sid), {}) if sid else {}
            base_src = {**cand, **existing}
            host = _norm_host(str(raw_cfg.get("host") or base_src.get("host") or ""))
            if not host:
                raise ValueError("host is required")
            kind = str(raw_cfg.get("kind") or base_src.get("kind") or "rtsp")
            port = int(raw_cfg.get("port") or base_src.get("port") or _default_port(kind))
            path = str(raw_cfg.get("path") or base_src.get("path") or _default_path(kind))
            user = str(raw_cfg.get("username") if "username" in raw_cfg else base_src.get("username") or "")
            raw_pw = str(raw_cfg.get("password") or "")
            saved_host = _norm_host(str(base_src.get("host") or ""))
            same_host = not saved_host or host == saved_host
            if same_host and (raw_pw == MASK or (not raw_pw and bool(raw_cfg.get("keep_password", True)))):
                pw = str(existing.get("password") or base_src.get("password") or "")
            else:
                pw = "" if raw_pw == MASK else raw_pw
            url = build_rtsp_url(host=host, port=port, path=path, username=user, password=pw)
            res = await async_probe_rtsp(url, timeout=3.0, method="DESCRIBE")
            if res.get("status") == 404 and (fb_path := ezviz_fallback_path(path)):
                fb_url = build_rtsp_url(host=host, port=port, path=fb_path, username=user, password=pw)
                fb_res = await async_probe_rtsp(fb_url, timeout=2.5, method="DESCRIBE")
                if fb_res.get("ok") or fb_res.get("auth_required"):
                    return {**fb_res, "url": scrub_media_url(fb_url), "resolved_path": fb_path}
            return {**res, "url": scrub_media_url(url)}

        if action in ("g2h_enable", "g2h_restore"):
            sid = str(raw_cfg.get("id") or "").strip()
            existing = sources.get(sid) or {}
            cand = next((c for c in self._discovered_candidates() if c["id"] == sid), {})
            host = _norm_host(str(raw_cfg.get("host") or existing.get("host") or cand.get("host") or ""))
            if sid not in sources:
                matched_saved = _find_matching_saved_g2h_sid(
                    sources,
                    kind="g2h_ram",
                    host=host,
                    mac=str(raw_cfg.get("mac") or cand.get("mac") or ""),
                )
                if matched_saved:
                    sid = matched_saved
                    existing = sources.get(sid) or {}
                    if not host:
                        host = _norm_host(str(existing.get("host") or ""))
            if not host:
                raise ValueError("未找到 G2H 局域网地址")
            if sid:
                self._invalidate_direct_still(sid)
            if action == "g2h_enable":
                chan = str(raw_cfg.get("path") or existing.get("path") or "/14").lstrip("/") or "14"
                res = await async_enable_g2h_ram_rtsp(
                    host,
                    user=str(raw_cfg.get("telnet_user") or existing.get("telnet_user") or "root"),
                    channel=chan,
                )
                if res.get("ok") and sid:
                    self._g2h_rtsp_ready_until[host] = time.monotonic() + _G2H_RTSP_READY_TTL_S
                    self._record_host_ports(host, {23, 554})
                    saved_row = {
                        **cand,
                        **existing,
                        "id": sid,
                        "kind": "g2h_ram",
                        "host": host,
                        "port": 554,
                        "path": f"/{chan}",
                        "sub_path": "/15",
                        "enabled": True,
                        "auto_ram_rtsp": bool(raw_cfg.get("auto_ram_rtsp", True)),
                    }
                    if raw_cfg.get("name"):
                        saved_row["name"] = str(raw_cfg["name"])
                    if "room" in raw_cfg:
                        saved_row["room"] = str(raw_cfg["room"])
                    cfg["sources"] = {**sources, sid: saved_row}
                    self._save_config(normalize_video_options(cfg))
                return {**res, "video": await self.async_build_panel_summary(force_probe=True)}

            self._g2h_rtsp_ready_until.pop(host, None)
            res = await async_restore_g2h_ram_binary(
                host,
                user=str(raw_cfg.get("telnet_user") or existing.get("telnet_user") or "root"),
            )
            if res.get("ok"):
                self._record_host_ports(host, {23}, replace_ports=(554,))
            if sid in sources and sources[sid].get("enabled", True):
                sources[sid] = {**sources[sid], "enabled": False}
                cfg["sources"] = sources
                self._save_config(normalize_video_options(cfg))
            return {**res, "video": await self.async_build_panel_summary(force_probe=True)}

        if action == "g2h_ir_led":
            sid = str(raw_cfg.get("id") or "").strip()
            if not sid:
                raise ValueError("source id is required")
            res = await self.async_set_source_ir_led(sid, bool(raw_cfg.get("enabled", True)))
            return {**res, "video": await self.async_build_panel_summary()}

        if action == "archive_save":
            next_arc = normalize_archive_options(raw_cfg)
            await run_blocking(
                self.hass,
                resolve_archive_dir,
                self.hass,
                next_arc["storage_dir"],
                validate_writable=bool(next_arc["enabled"]),
            )
            self._save_config({**cfg, "archive": next_arc})
            if next_arc["enabled"]:
                await self.archive.async_prune()
            return {"ok": True, "video": await self.async_build_panel_summary()}

        if action == "archive_device_save":
            did_s = str(raw_cfg.get("did") or "").strip()[:64]
            if not did_s:
                raise ValueError("did is required")
            cur_arc = normalize_archive_options(cfg.get("archive"))
            eligible_dids = [e["did"] for e in self.archive.eligible_devices()]
            mode = str(cur_arc.get("selection_mode") or "all")
            devs = list(cur_arc.get("devices") or [])
            ov_map = {k: dict(v) for k, v in (cur_arc.get("device_overrides") or {}).items()}
            next_enabled = bool(cur_arc.get("enabled", False))

            has_toggle = "selected" in raw_cfg or "enabled" in raw_cfg
            if has_toggle:
                want = bool(raw_cfg.get("selected") if "selected" in raw_cfg else raw_cfg.get("enabled"))
                if want:
                    if did_s not in eligible_dids:
                        raise ValueError("device is not eligible for Xiaomi event clip archiving")
                    if not next_enabled and not devs and mode == "all":
                        # Turning on a specific camera when global archive was off selects just this camera.
                        next_enabled = True
                        mode = "selected"
                        devs = [did_s]
                    else:
                        next_enabled = True
                        if mode == "selected" and did_s not in devs:
                            devs.append(did_s)
                else:
                    if mode == "all":
                        mode = "selected"
                        devs = [d for d in eligible_dids if d != did_s]
                    else:
                        devs = [d for d in devs if d != did_s]

            if "override" in raw_cfg:
                raw_ov = raw_cfg.get("override")
                if isinstance(raw_ov, Mapping):
                    ov_map[did_s] = dict(raw_ov)
                else:
                    ov_map.pop(did_s, None)
            elif any(k in raw_cfg for k in ("max_mb", "max_days", "max_files")):
                dev_ov = dict(ov_map.get(did_s) or {})
                for k in ("max_mb", "max_days", "max_files"):
                    if k in raw_cfg:
                        val = raw_cfg.get(k)
                        if val in (None, "") or (k == "max_mb" and val in (0, "0")):
                            dev_ov.pop(k, None)
                        else:
                            dev_ov[k] = val
                if dev_ov:
                    ov_map[did_s] = dev_ov
                else:
                    ov_map.pop(did_s, None)

            next_arc = normalize_archive_options({
                **cur_arc,
                "enabled": next_enabled,
                "selection_mode": mode,
                "devices": devs,
                "device_overrides": ov_map,
            })
            await run_blocking(
                self.hass,
                resolve_archive_dir,
                self.hass,
                next_arc["storage_dir"],
                validate_writable=bool(next_arc["enabled"]),
            )
            self._save_config({**cfg, "archive": next_arc})
            if next_arc["enabled"]:
                await self.archive.async_prune()
            return {
                "ok": True,
                "video": await self.async_build_panel_summary(),
                "device": await self.archive.async_device_summary(did_s),
            }

        if action == "archive_sync":
            did_s = str(raw_cfg.get("did") or "").strip() or None
            filter_did = str(raw_cfg.get("filter_did") or "").strip() or None
            try:
                lim = min(200, max(1, int(raw_cfg.get("limit") or 60)))
            except (TypeError, ValueError, OverflowError):
                lim = 60
            res = await self.archive.async_sync(did=did_s)
            out: dict[str, Any] = {
                **res,
                "video": await self.async_build_panel_summary(),
                "clips": await self.archive.async_list_clips(did=filter_did, limit=lim),
            }
            if did_s:
                out["device"] = await self.archive.async_device_summary(did_s)
            elif filter_did:
                out["device"] = await self.archive.async_device_summary(filter_did)
            return out

        if action == "archive_list":
            did_s = str(raw_cfg.get("filter_did") or raw_cfg.get("did") or "").strip() or None
            try:
                lim = min(200, max(1, int(raw_cfg.get("limit") or 60)))
            except (TypeError, ValueError, OverflowError):
                lim = 60
            out_list: dict[str, Any] = {
                "ok": True,
                "clips": await self.archive.async_list_clips(did=did_s, limit=lim),
            }
            if did_s:
                out_list["device"] = await self.archive.async_device_summary(did_s)
            return out_list

        if action == "archive_delete":
            did_s = str(raw_cfg.get("did") or "").strip()
            fn_s = str(raw_cfg.get("filename") or "").strip()
            filter_did = str(raw_cfg.get("filter_did") or "").strip() or None
            if not did_s or not fn_s:
                raise ValueError("did and filename are required")
            try:
                lim = min(200, max(1, int(raw_cfg.get("limit") or 60)))
            except (TypeError, ValueError, OverflowError):
                lim = 60
            deleted = await self.archive.async_delete_clip(did_s, fn_s)
            return {
                "ok": deleted,
                "video": await self.async_build_panel_summary(),
                "clips": await self.archive.async_list_clips(did=filter_did, limit=lim),
                "device": await self.archive.async_device_summary(filter_did or did_s),
            }

        raise ValueError(f"unsupported video action: {action}")
