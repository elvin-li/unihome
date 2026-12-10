"""VideoManager: unifies G2H/G2H Pro/ONVIF/RTSP/Xiaomi P2P cameras and lock pairing."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Callable, Mapping
import contextlib
import logging
import re
import time
from typing import Any

from homeassistant.exceptions import HomeAssistantError

from .._util import (
    iter_device_entries,
    iter_entity_entries,
    norm_host as _norm_host,
    norm_mac_colon as _norm_mac_colon,
    update_entry_options,
)
from ..const import DOMAIN
from ..core.redact import MASK
from .g2h import (
    async_enable_g2h_ram_rtsp,
    async_fetch_aqara_pro_rtsp_urls,
    async_get_g2h_ir_led,
    async_probe_host_ports,
    async_probe_rtsp,
    async_restore_g2h_ram_binary,
    async_scan_lan_video_candidates,
    async_set_g2h_ir_led,
    build_rtsp_url,
    clean_camera_name,
    discover_local_video_candidates,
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
}

_ALLOWED_KINDS = ("g2h_ram", "aqara_rtsp", "rtsp")
_DIRECT_STILL_TTL_S = 15.0
_DIRECT_STILL_MAX_ENTRIES = 12
_AQARA_PRO_URL_TTL_S = 600.0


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
    }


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
        self.supervisor = Go2RtcSupervisor(hass, idle_ttl_s=float(cfg["idle_ttl_s"]))
        self.xiaomi = XiaomiVideoAuth(hass, runtime, token_store=token_store)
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
        self._g2h_rtsp_ready_until: dict[str, float] = {}
        self._g2h_activate_locks: dict[str, asyncio.Lock] = {}
        self._aqara_pro_urls_cache: dict[tuple[str, str], tuple[float, list[str]]] = {}
        self._direct_still_cache: OrderedDict[str, tuple[bytes, float]] = OrderedDict()
        self._direct_still_inflight: dict[str, asyncio.Task[bytes | None]] = {}
        self._rtsp_codecs_cache: dict[str, tuple[float, tuple[str, ...], int]] = {}
        self._stream_codecs_by_cam: dict[str, tuple[str, ...]] = {}
        self._host_open_ports: dict[str, set[int]] = {}
        self._port_recheck_ts: dict[str, float] = {}
        self._port_recheck_inflight: set[str] = set()
        self._last_reg_sync_sig: tuple[Any, ...] | None = None

    def config(self) -> dict[str, Any]:
        return normalize_video_options(self.runtime.option("video"))

    def start(self) -> None:
        if self._started:
            return
        self._started = True
        self.supervisor.attach_stop_listener()
        self._try_register_provider()
        if self.hass is not None:
            spawn = getattr(self.hass, "async_create_task", None)
            if callable(spawn):
                with contextlib.suppress(Exception):
                    spawn(self._async_initial_scan())

    async def _async_initial_scan(self) -> None:
        with contextlib.suppress(Exception):
            await self.async_scan(timeout=1.6)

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
        unsub, self._provider_unsub = self._provider_unsub, None
        if callable(unsub):
            with contextlib.suppress(Exception):
                unsub()
        await self.supervisor.async_stop()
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
        self._direct_still_cache.clear()
        for task in self._direct_still_inflight.values():
            if not task.done():
                task.cancel()
        self._direct_still_inflight.clear()
        self._rtsp_codecs_cache.clear()
        self._stream_codecs_by_cam.clear()
        self._host_open_ports.clear()
        self._port_recheck_ts.clear()
        self._port_recheck_inflight.clear()
        self._last_reg_sync_sig = None
        self._scan_done = False
        self._started = False

    def _push_panel_rows_for_host(self, norm_h: str) -> None:
        rows = self.collect_panel_device_rows(allow_recheck=False)
        want_dids = {
            f"video_{sid}"
            for sid, cfg_row in self.enabled_direct_sources().items()
            if _norm_host(str(cfg_row.get("host") or "")) == norm_h
        }
        if not want_dids:
            return
        bridged_cache = getattr(self.runtime, "_bridged_ha_cache", None)
        push_fn = getattr(self.runtime, "panel_push", None)
        for row in rows:
            did = str(row.get("did") or "")
            if did not in want_dids:
                continue
            if isinstance(bridged_cache, dict):
                bridged_cache[did] = row
            if callable(push_fn):
                with contextlib.suppress(Exception):
                    push_fn("device", row)

    def _record_host_ports(
        self,
        host: str,
        open_ports: set[int],
        *,
        replace_ports: tuple[int, ...] = (),
    ) -> None:
        norm_h = _norm_host(host)
        if not norm_h:
            return
        prev = self._host_open_ports.get(norm_h)
        cur = ((set(prev) - set(replace_ports)) if prev is not None else set()) | set(open_ports)
        self._host_open_ports[norm_h] = cur
        for cand in self._mdns_cache:
            if _norm_host(str(cand.get("host") or "")) == norm_h:
                cand["telnet_open"] = 23 in cur
                cport = int(cand.get("port") or _default_port(str(cand.get("kind") or "rtsp")))
                cand["rtsp_open"] = cport in cur
        if prev != cur:
            self._push_panel_rows_for_host(norm_h)

    async def _async_recheck_host_ports(self, norm_h: str, port: int) -> None:
        try:
            ports = tuple(sorted({23, 554, 8554, port}))
            open_p = await async_probe_host_ports(norm_h, ports, timeout=0.35)
            self._record_host_ports(norm_h, open_p, replace_ports=ports)
        finally:
            self._port_recheck_inflight.discard(norm_h)

    def _area_name_map(self, areg: Any) -> dict[str, str]:
        return {
            str(aid): str(getattr(aobj, "name", "") or "").strip()
            for aid, aobj in (getattr(areg, "areas", None) or {}).items()
            if str(getattr(aobj, "name", "") or "").strip()
        }

    def _area_id_for_room(self, areg: Any, room: str) -> str | None:
        target = str(room or "").strip()
        if not target or areg is None:
            return None
        for aid, aobj in (getattr(areg, "areas", None) or {}).items():
            if str(getattr(aobj, "name", "") or "").strip() == target:
                return str(aid)
        return None

    def _discovered_candidates(self) -> list[dict[str, Any]]:
        return discover_local_video_candidates(
            self.hass,
            self.runtime.options,
            self.runtime,
            extra_candidates=self._mdns_cache,
        )

    async def async_scan(self, *, timeout: float = 1.6) -> list[dict[str, Any]]:
        """Run active mDNS + TCP :23/:554/:8554 scan and reconcile saved camera metadata."""
        if self._scan_lock is None:
            self._scan_lock = asyncio.Lock()
        async with self._scan_lock:
            self._mdns_cache = await async_scan_lan_video_candidates(self.hass, timeout=timeout)
            self._scan_done = True
            self._reconcile_saved_sources()
            self._sync_direct_registries()
            for cand in self._mdns_cache:
                ch = str(cand.get("host") or "")
                if not ch:
                    continue
                open_p: set[int] = set()
                if cand.get("telnet_open"):
                    open_p.add(23)
                if cand.get("rtsp_open"):
                    open_p.add(int(cand.get("port") or _default_port(str(cand.get("kind") or "rtsp"))))
                self._record_host_ports(ch, open_p, replace_ports=(23, 554, 8554))
            return list(self._mdns_cache)

    def _reconcile_saved_sources(self) -> None:
        """Migrate legacy IP-keyed G2H sources and align saved camera metadata."""
        orig_cfg = self.config()
        cfg = {**orig_cfg, "sources": dict(orig_cfg["sources"])}
        sources = cfg["sources"]
        discovered = self._discovered_candidates()
        by_id = {c["id"]: c for c in discovered}
        by_kind_host = {(c.get("kind"), c.get("host")): c for c in discovered if c.get("host")}
        changed = False
        if cfg.get("idle_ttl_s") == 180:
            cfg["idle_ttl_s"] = 45
            changed = True
        new_sources: dict[str, dict[str, Any]] = {}
        for sid, row in sources.items():
            cur = dict(row)
            cand = by_id.get(sid) or by_kind_host.get((cur.get("kind"), cur.get("host")))
            target_sid = sid
            if cand is not None:
                cand_id = str(cand.get("id") or "")
                cand_mac = _norm_mac_colon(str(cand.get("mac") or ""))
                # Upgrade legacy host-keyed g2h_* entries once mDNS provides stable MAC.
                if (
                    cand_id
                    and cand_id != sid
                    and cand_mac
                    and cur.get("kind") == "g2h_ram"
                    and cand_id not in sources
                ):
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
                if cand_host and cur.get("kind") == "g2h_ram" and cand_host != cur.get("host"):
                    cur["host"] = cand_host
                    changed = True
                cand_name = str(cand.get("name") or "").strip()
                cleaned_cur = clean_camera_name(
                    str(cur.get("name") or ""),
                    kind=str(cur.get("kind") or ""),
                    mac=str(cur.get("mac") or ""),
                    model=str(cur.get("model") or ""),
                )
                if cand_name and (
                    cleaned_cur != cur.get("name")
                    or str(cur.get("name") or "").lower().startswith("camera-hub-g2h")
                ):
                    next_name = cand_name if not cand_name.lower().startswith("camera-hub-g2h") else cleaned_cur
                    if next_name and next_name != cur.get("name"):
                        cur["name"] = next_name
                        changed = True
            else:
                cleaned_cur = clean_camera_name(
                    str(cur.get("name") or ""),
                    kind=str(cur.get("kind") or ""),
                    mac=str(cur.get("mac") or ""),
                    model=str(cur.get("model") or ""),
                )
                if cleaned_cur and cleaned_cur != cur.get("name"):
                    cur["name"] = cleaned_cur
                    changed = True
            new_sources[target_sid] = cur

        if changed and self.hass is not None and self.entry is not None:
            norm_next = normalize_video_options({**cfg, "sources": new_sources})
            if norm_next != orig_cfg:
                self._save_config(norm_next)

    def _sync_direct_registries(self) -> None:
        """Align HA device names/areas and prune deleted ``video_*`` registry leftovers."""
        if self.hass is None or getattr(self.runtime, "_stopped", False):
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
                dev = dreg.async_get_device(identifiers={(DOMAIN, f"video_{sid}")})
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

    def collect_panel_device_rows(self, *, allow_recheck: bool = True) -> list[dict[str, Any]]:
        """Return managed direct cameras formatted as UniHome main ``设备`` rows."""
        want = self.enabled_direct_sources()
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
        spawn = getattr(self.hass, "async_create_task", None) if self.hass is not None else None
        now = time.monotonic()
        rows: list[dict[str, Any]] = []
        excluded = getattr(self.runtime, "excluded", set())
        for sid, row in want.items():
            ha_dev = dreg.async_get_device(identifiers={(DOMAIN, f"video_{sid}")}) if dreg is not None else None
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
            if live_ports is not None:
                telnet_open: Any = 23 in live_ports
                rtsp_open: Any = (cfg_port in live_ports) or g2h_ready
            else:
                telnet_open = mdns_hit.get("telnet_open")
                rtsp_open = True if g2h_ready else mdns_hit.get("rtsp_open")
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
                and kind in ("g2h_ram", "aqara_rtsp")
                and norm_h
                and (live_ports is None or not (rtsp_open or telnet_open))
                and callable(spawn)
                and now - self._port_recheck_ts.get(norm_h, 0.0) >= 15.0
                and norm_h not in self._port_recheck_inflight
            ):
                self._port_recheck_ts[norm_h] = now
                self._port_recheck_inflight.add(norm_h)
                with contextlib.suppress(Exception):
                    spawn(self._async_recheck_host_ports(norm_h, cfg_port))
            ir_eid = ""
            if kind == "g2h_ram":
                ir_sw = self._ir_switches.get(sid)
                ir_eid = str(getattr(ir_sw, "entity_id", "") or "")
                if not ir_eid and ereg is not None:
                    with contextlib.suppress(Exception):
                        ir_eid = ereg.async_get_entity_id("switch", DOMAIN, f"unihome_video_ir_{sid}") or ""
            ent_list = [{
                "key": "camera",
                "entity_id": eid,
                "name": disp_name,
                "platform": "camera",
                "domain": "camera",
                "primary": True,
                "disabled": False,
                "cur_val": state_val,
                "state": state_val,
            }] if eid else []
            if ir_eid:
                ir_st_obj = states.get(ir_eid) if states is not None else None
                ir_val = getattr(ir_st_obj, "state", None)
                if ir_val is None and sid in self._ir_state_by_sid:
                    ir_val = "on" if self._ir_state_by_sid[sid] else "off"
                ir_val = str(ir_val or "unknown")
                ent_list.append({
                    "key": "ir_led",
                    "entity_id": ir_eid,
                    "name": "红外夜视补光",
                    "platform": "switch",
                    "domain": "switch",
                    "primary": False,
                    "disabled": False,
                    "cur_val": ir_val,
                    "state": ir_val,
                })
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
                "online": True,
                "local": True,
                "path": path_lbl,
                "paths": [{"name": path_lbl, "kind": "webrtc_direct", "available": True, "p50_ms": None, "history": []}],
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

    def apply_options(self) -> None:
        """Apply live changes under ``options['video']`` without rebuilding MIoT stack."""
        cfg = self.config()
        self.supervisor.idle_ttl_s = float(cfg["idle_ttl_s"])
        self.sync_direct_cameras()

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

    def sync_direct_cameras(self) -> None:
        """Add or update ``UniHomeDirectCamera`` entities cleanly via HA entity adder."""
        adder = self._camera_adder
        if adder is None:
            return
        from ..camera import UniHomeDirectCamera

        want = self.enabled_direct_sources()
        to_add: list[Any] = []
        for sid, row in want.items():
            ent = self._direct_entities.get(sid)
            if ent is None:
                ent = UniHomeDirectCamera(self.runtime, sid, row)
                self._direct_entities[sid] = ent
                to_add.append(ent)
            else:
                ent.update_source_config(row)
        for sid, ent in list(self._direct_entities.items()):
            if sid not in want:
                self._direct_entities.pop(sid, None)
                ent.mark_disabled()
                rem = getattr(ent, "async_remove", None)
                if callable(rem) and getattr(ent, "hass", None) is not None and self.hass is not None:
                    spawn = getattr(self.hass, "async_create_task", None)
                    if callable(spawn):
                        with contextlib.suppress(Exception):
                            spawn(rem(force_remove=True))
        if to_add:
            adder(to_add)
        self.sync_direct_switches()
        self._sync_direct_registries()

    def attach_switch_platform(self, async_add_entities: Callable[[list[Any]], None]) -> None:
        """Called once by ``switch.async_setup_entry`` to register G2H IR LED switches."""
        self._switch_adder = async_add_entities
        self.sync_direct_switches()

    def sync_direct_switches(self) -> None:
        """Add or update ``UniHomeG2hIrSwitch`` entities for enabled ``g2h_ram`` cameras."""
        adder = self._switch_adder
        if adder is None:
            return
        from ..switch import UniHomeG2hIrSwitch

        want = {sid: row for sid, row in self.enabled_direct_sources().items() if row.get("kind") == "g2h_ram"}
        to_add: list[Any] = []
        for sid, row in want.items():
            ent = self._ir_switches.get(sid)
            if ent is None:
                ent = UniHomeG2hIrSwitch(self.runtime, sid, row)
                self._ir_switches[sid] = ent
                to_add.append(ent)
            else:
                ent.update_source_config(row)
        for sid, ent in list(self._ir_switches.items()):
            if sid not in want:
                self._ir_switches.pop(sid, None)
                ent.mark_disabled()
                rem = getattr(ent, "async_remove", None)
                if callable(rem) and getattr(ent, "hass", None) is not None and self.hass is not None:
                    spawn = getattr(self.hass, "async_create_task", None)
                    if callable(spawn):
                        with contextlib.suppress(Exception):
                            spawn(rem(force_remove=True))
        if to_add:
            adder(to_add)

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
        if res.get("ok"):
            ir_on = bool(res.get("ir_on"))
            self._ir_state_by_sid[sid] = ir_on
            sw = self._ir_switches.get(sid)
            if sw is not None and callable(getattr(sw, "set_cached_state", None)):
                sw.set_cached_state(ir_on)
            self._record_host_ports(host, {23})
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

    async def _async_get_rtsp_codecs(self, url: str) -> tuple[tuple[str, ...], int]:
        now = time.monotonic()
        cached = self._rtsp_codecs_cache.get(url)
        if cached is not None and now < cached[0]:
            return cached[1], cached[2]
        with contextlib.suppress(Exception):
            res = await async_probe_rtsp(url, timeout=1.0, method="DESCRIBE")
            status = int(res.get("status") or 0)
            if res.get("ok"):
                codecs = tuple(str(c).upper() for c in (res.get("codecs") or ()))
                ttl = 600.0 if codecs else 60.0
                self._rtsp_codecs_cache[url] = (now + ttl, codecs, status)
                return codecs, status
            return (), status
        return (), 0

    async def async_resolve_live_stream(self, camera: Any, offer_sdp: str = "") -> list[str]:
        """Resolve an active producer URL list when the user clicks Play on a WebRTC player."""
        cam_key = self._cam_cache_key(camera)
        self._stream_codecs_by_cam.pop(cam_key, None)
        raw_uri = await camera.stream_source()
        if not raw_uri:
            return []
        if raw_uri.startswith("unihome-g2h://"):
            sid = getattr(camera, "source_id", "")
            row = self.enabled_direct_sources().get(sid) or {}
            host = _norm_host(str(row.get("host") or ""))
            if not host:
                from urllib.parse import urlsplit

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
                            self._g2h_rtsp_ready_until[host] = now + 120.0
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
                            self._g2h_rtsp_ready_until[host] = time.monotonic() + 120.0
                            self._record_host_ports(host, {23, 554})
            self._stream_codecs_by_cam[cam_key] = ("H264", "AAC")
            urls = self.build_source_stream_urls({**row, "host": host, "port": 554, "path": f"/{chan}"})
            return [urls[0]] if urls else []

        if raw_uri.startswith("unihome-aqara-rtsp://"):
            sid = getattr(camera, "source_id", "")
            row = self.enabled_direct_sources().get(sid) or {}
            host = _norm_host(str(row.get("host") or ""))
            if not host:
                from urllib.parse import urlsplit

                host = _norm_host(urlsplit(raw_uri).hostname or "")
            port = int(row.get("port") or 8554)
            chan = str(row.get("path") or "/1080p").lstrip("/") or "1080p"
            if row.get("username") or row.get("password"):
                urls = self.build_source_stream_urls({**row, "host": host, "port": port, "path": f"/{chan}"})
                probe = await async_probe_rtsp(urls[0], timeout=1.5, method="DESCRIBE")
                if probe.get("ok"):
                    self._record_host_ports(host, {port})
                    self._stream_codecs_by_cam[cam_key] = tuple(str(c).upper() for c in (probe.get("codecs") or ()))
                    return urls
            cache_key = (host, chan)
            cached_pro = self._aqara_pro_urls_cache.get(cache_key)
            if cached_pro is not None and time.monotonic() < cached_pro[0]:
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
                    self._aqara_pro_urls_cache[cache_key] = (time.monotonic() + _AQARA_PRO_URL_TTL_S, list(urls))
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
            p2p_url = await self.xiaomi.async_build_live_p2p_url(
                did=did,
                model=model,
                host=ip,
                p2p_start_action=p2p_tuple,
            )
            return [p2p_url]

        sid = getattr(camera, "source_id", "")
        row = self.enabled_direct_sources().get(sid) if sid else None
        if row is not None and raw_uri.startswith(("rtsp://", "rtsps://")):
            urls = self.build_source_stream_urls(row)
            if urls:
                c0, st0 = await self._async_get_rtsp_codecs(urls[0])
                if not c0 and st0 == 404 and (fb_path := ezviz_fallback_path(str(row.get("path") or ""))):
                    fb_urls = self.build_source_stream_urls({**row, "path": fb_path, "sub_path": infer_rtsp_sub_path(fb_path)})
                    if fb_urls:
                        urls = fb_urls
                        c0, _st0 = await self._async_get_rtsp_codecs(urls[0])
                offer_low = str(offer_sdp or "").lower()
                if (
                    len(urls) >= 2
                    and offer_low
                    and "h265/90000" not in offer_low
                    and "H265" in c0
                    and "H264" not in c0
                ):
                    c1, _ = await self._async_get_rtsp_codecs(urls[1])
                    if "H264" in c1:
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
        if is_battery_p2p_model(model):
            stop_act = act_fn("stop_stream")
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

    def _prune_direct_still_cache(self, now: float) -> None:
        for k, (_data, ts) in list(self._direct_still_cache.items()):
            if (now - ts) >= _DIRECT_STILL_TTL_S:
                self._direct_still_cache.pop(k, None)

    def _cache_direct_still(self, source_id: str, data: bytes, now: float) -> None:
        self._prune_direct_still_cache(now)
        self._direct_still_cache.pop(source_id, None)
        while len(self._direct_still_cache) >= _DIRECT_STILL_MAX_ENTRIES:
            self._direct_still_cache.popitem(last=False)
        self._direct_still_cache[source_id] = (data, now)

    async def _async_fetch_direct_still(self, source_id: str, row: Mapping[str, Any]) -> bytes | None:
        ent = self._direct_entities.get(source_id)
        eid = str(getattr(ent, "entity_id", "") or "")
        if eid:
            live_stream_id = _STREAM_ID_RE.sub("_", eid)
            live_fn = getattr(self.supervisor, "async_get_live_snapshot", None)
            if callable(live_fn):
                live_data = await live_fn(live_stream_id)
                if live_data:
                    self._cache_direct_still(source_id, live_data, time.monotonic())
                    return live_data
        kind = str(row.get("kind") or "rtsp")
        host = str(row.get("host") or "")
        chan = str(row.get("path") or _default_path(kind))
        # Quick preflight check avoids blocking if a camera is unreachable or lacks credentials.
        probe = await async_probe_rtsp(
            build_rtsp_url(
                host=host,
                port=int(row.get("port") or _default_port(kind)),
                path=chan,
                username=str(row.get("username") or ""),
                password=str(row.get("password") or ""),
            ),
            timeout=1.2,
            method="DESCRIBE",
        )
        if not probe.get("ok"):
            return None
        urls = self.build_source_stream_urls(row)
        if not urls:
            return None
        data = await self.supervisor.async_get_snapshot(f"still_{source_id}", urls)
        if data:
            self._cache_direct_still(source_id, data, time.monotonic())
        return data

    async def async_get_direct_still(self, source_id: str) -> bytes | None:
        row = self.enabled_direct_sources().get(source_id)
        if not row:
            return None
        now = time.monotonic()
        self._prune_direct_still_cache(now)
        cached = self._direct_still_cache.get(source_id)
        if cached is not None:
            self._direct_still_cache.move_to_end(source_id)
            return cached[0]
        inflight = self._direct_still_inflight.get(source_id)
        if inflight is not None:
            return await asyncio.shield(inflight)
        task = asyncio.create_task(self._async_fetch_direct_still(source_id, row))
        self._direct_still_inflight[source_id] = task

        def _cleanup_inflight(done_task: asyncio.Task[bytes | None]) -> None:
            if self._direct_still_inflight.get(source_id) is done_task:
                self._direct_still_inflight.pop(source_id, None)
            if not done_task.cancelled():
                done_task.exception()

        task.add_done_callback(_cleanup_inflight)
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

    async def async_build_panel_summary(self) -> dict[str, Any]:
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
            prev = merged.get(sid, {})
            merged[sid] = {**prev, **clean, "configured": True}

        # Concurrent lightweight TCP check so UI shows exact Telnet/RTSP port readiness per camera.
        ports_needed: dict[str, set[int]] = {}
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
            with contextlib.suppress(TypeError, ValueError):
                p_val = int(item.get("port") or 0)
                if 1 <= p_val <= 65535:
                    cfg_port = p_val
            eff_port = cfg_port or _default_port(kind)
            pset = ports_needed.setdefault(host_str, set())
            if kind == "g2h_ram":
                pset.update((23, eff_port))
            elif kind == "aqara_rtsp":
                pset.update((23, eff_port))
            else:
                pset.add(eff_port)
        hosts = sorted(ports_needed)
        if hosts:
            checks = await asyncio.gather(
                *(async_probe_host_ports(h, tuple(sorted(ports_needed[h])), timeout=0.35) for h in hosts),
                return_exceptions=True,
            )
            ports_by_host = {
                h: (c if isinstance(c, set) else set())
                for h, c in zip(hosts, checks, strict=True)
            }
            for h, open_p in ports_by_host.items():
                self._record_host_ports(h, open_p, replace_ports=tuple(sorted(ports_needed[h])))
            for item in merged.values():
                open_p = ports_by_host.get(str(item.get("host") or ""), set())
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
        return {
            "enabled": cfg["enabled"],
            "engine": self.supervisor.status_dict(),
            "xiaomi_auth": xm_status,
            "sources": sorted(merged.values(), key=lambda r: (str(r.get("kind") or ""), str(r.get("name") or "").lower())),
            "lock_cameras": dict(cfg["lock_cameras"]),
            "camera_choices": self.list_camera_choices(),
        }

    def _save_config(self, cfg: dict[str, Any]) -> None:
        norm_cfg = normalize_video_options(cfg)
        if norm_cfg == self.config():
            return
        update_entry_options(self.hass, self.entry, video=norm_cfg)
        self.apply_options()

    async def async_handle_ws_action(self, action: str, msg: Mapping[str, Any]) -> dict[str, Any]:
        """Execute a panel ``protocol='video'`` action and return safe JSON payload."""
        raw_cfg = dict(msg.get("config") or {})
        cfg = self.config()
        sources = dict(cfg["sources"])

        if action == "hibernate":
            await self.supervisor.async_stop()
            return {"ok": True, "video": await self.async_build_panel_summary()}

        if action == "scan":
            await self.async_scan(timeout=1.8)
            return {"ok": True, "video": await self.async_build_panel_summary()}

        if action == "xm_qr_start":
            reg = str(raw_cfg.get("region") or self.runtime.option("cloud_region") or "cn")
            res = await self.xiaomi.async_qr_start(reg)
            return {**res, "video": await self.async_build_panel_summary()}

        if action == "xm_qr_poll":
            lid = str(raw_cfg.get("login_id") or "")
            res = await self.xiaomi.async_qr_poll(lid)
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
            self._direct_still_cache.pop(sid, None)
            if sid in sources:
                sources.pop(sid, None)
                cfg["sources"] = sources
                self._save_config(cfg)
            return {"ok": True, "video": await self.async_build_panel_summary()}

        if action == "save_source":
            sid = str(raw_cfg.get("id") or "").strip()
            existing = sources.get(sid) or {}
            cand = next((c for c in self._discovered_candidates() if c["id"] == sid), {}) if sid else {}
            merged_in = {**cand, **existing, **raw_cfg}
            kind = str(merged_in.get("kind") or "rtsp").strip().lower()
            host = _norm_host(str(merged_in.get("host") or ""))
            if not host:
                raise ValueError("摄像头 IP/主机地址不能为空")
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
            self._direct_still_cache.pop(sid, None)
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
            return {"ok": True, "source_id": sid, "video": await self.async_build_panel_summary()}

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
            pw = str(existing.get("password") or base_src.get("password") or "") if (not raw_pw or raw_pw == MASK) else raw_pw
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
            if not host:
                raise ValueError("未找到 G2H 局域网地址")
            if sid:
                self._direct_still_cache.pop(sid, None)
            if action == "g2h_enable":
                chan = str(raw_cfg.get("path") or existing.get("path") or "/14").lstrip("/") or "14"
                res = await async_enable_g2h_ram_rtsp(
                    host,
                    user=str(raw_cfg.get("telnet_user") or existing.get("telnet_user") or "root"),
                    channel=chan,
                )
                if res.get("ok") and sid:
                    self._g2h_rtsp_ready_until[host] = time.monotonic() + 120.0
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
                return {**res, "video": await self.async_build_panel_summary()}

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
            return {**res, "video": await self.async_build_panel_summary()}

        if action == "g2h_ir_led":
            sid = str(raw_cfg.get("id") or "").strip()
            if not sid:
                raise ValueError("source id is required")
            res = await self.async_set_source_ir_led(sid, bool(raw_cfg.get("enabled", True)))
            return {**res, "video": await self.async_build_panel_summary()}

        raise ValueError(f"unsupported video action: {action}")
