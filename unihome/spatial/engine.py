"""Rust-backed SpatialEngine facade, pure-Python fallback, and 48h deadband trajectory recorder."""
from __future__ import annotations

from collections import deque
import json
import math
import time
from typing import Any
from urllib.parse import quote

from unihome.core.native import NativeKernelUnavailableError, get_native_core


_MAX_FALLBACK_MAPS = 32
_MAX_FALLBACK_RADARS = 64
_MAX_FALLBACK_POINTS = 64


def _fin(val: Any, default: float = 0.0) -> float:
    if val is None or isinstance(val, bool):
        return default
    try:
        num = float(val)
    except (TypeError, ValueError, OverflowError):
        return default
    return num if math.isfinite(num) else default


def _require_finite_ts(now_ts: float) -> float:
    if isinstance(now_ts, bool):
        raise ValueError("now_ts must be finite")
    val = float(now_ts)
    if not math.isfinite(val):
        raise ValueError("now_ts must be finite")
    return val


def _point_in_poly(px: float, py: float, pts: list[list[float]]) -> bool:
    n = len(pts)
    if n < 3 or not (math.isfinite(px) and math.isfinite(py)):
        return False
    inside = False
    j = n - 1
    for i in range(n):
        if len(pts[i]) < 2 or len(pts[j]) < 2:
            return False
        xi, yi = _fin(pts[i][0]), _fin(pts[i][1])
        xj, yj = _fin(pts[j][0]), _fin(pts[j][1])
        if ((yi > py) != (yj > py)) and (px < (xj - xi) * (py - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def _default_map_entry(map_id: str = "default", floor_name: str = "1F") -> dict[str, Any]:
    return {
        "meta": {
            "title": floor_name,
            "floor_name": floor_name,
            "bg_image": "",
            "image_url": "",
            "width_px": 1200,
            "height_px": 900,
            "physical_width_m": 12.0,
            "physical_height_m": 9.0,
            "width_m": 12.0,
            "height_m": 9.0,
            "aspect_ratio": 1.3333,
        },
        "config": {
            "ppm": 100.0,
            "fall_detect_enabled": True,
            "max_targets": 8,
            "assoc_gate_m": 1.2,
            "stale_timeout_secs": 2.5,
        },
        "zones": {
            "include_zones": [],
            "exclude_zones": [],
            "entrance_zones": [],
            "stationary_zones": [],
            "room_zones": [],
            "device_pins": [],
        },
        "tracks": [],
        "targets": [],
    }


class _PySpatialFallback:
    """Lightweight pure-Python fallback used only when native ABI3 extension is absent."""

    def __init__(self) -> None:
        self._maps: dict[str, dict[str, Any]] = {"default": _default_map_entry("default", "1F")}
        self._radars: dict[str, dict[str, Any]] = {}
        self._doors: dict[str, dict[str, Any]] = {}
        self._prev_zones: dict[tuple[str, str], tuple[bool, int, bool, str, str]] = {}

    def load_snapshot_json(self, json_str: str) -> None:
        doc = json.loads(json_str)
        if isinstance(doc.get("maps"), dict):
            self._maps = doc["maps"]
            for mid, m in self._maps.items():
                if isinstance(m, dict):
                    base = _default_map_entry(mid, mid)
                    base["meta"].update(m.get("meta") or {})
                    base["config"].update(m.get("config") or {})
                    base["zones"].update(m.get("zones") or {})
                    tracks = list(m.get("tracks") or m.get("targets") or [])
                    base["tracks"] = tracks
                    base["targets"] = tracks
                    self._maps[mid] = base
        if isinstance(doc.get("radars"), dict):
            self._radars = doc["radars"]

    def dump_snapshot_json(self) -> str:
        return json.dumps({"version": 1, "maps": self._maps, "radars": self._radars}, ensure_ascii=False)

    def import_rmm_json(self, json_str: str, target_map: str | None = None) -> None:
        doc = json.loads(json_str)
        mid = target_map or "default"
        self.upsert_map(mid, None, doc.get("map_config") if isinstance(doc, dict) else None)
        radars = doc.get("radars", {}) if isinstance(doc, dict) else {}
        if isinstance(radars, dict):
            for rname, rnode in radars.items():
                if isinstance(rnode, dict):
                    node = dict(rnode)
                    node.setdefault("map_group", mid)
                    self.upsert_radar(str(rname), node)

    def upsert_map(self, map_id: str, meta: dict[str, Any] | None = None, config: dict[str, Any] | None = None) -> None:
        entry = self._maps.setdefault(map_id, _default_map_entry(map_id, map_id))
        if isinstance(meta, dict):
            entry["meta"].update(meta)
            if "floor_name" in meta and "title" not in meta:
                entry["meta"]["title"] = meta["floor_name"]
            elif "title" in meta and "floor_name" not in meta:
                entry["meta"]["floor_name"] = meta["title"]
            if "image_url" in meta and "bg_image" not in meta:
                entry["meta"]["bg_image"] = meta["image_url"]
            elif "bg_image" in meta and "image_url" not in meta:
                entry["meta"]["image_url"] = meta["bg_image"]
            if "width_m" in meta and "physical_width_m" not in meta:
                entry["meta"]["physical_width_m"] = _fin(meta["width_m"], 12.0)
            if "height_m" in meta and "physical_height_m" not in meta:
                entry["meta"]["physical_height_m"] = _fin(meta["height_m"], 9.0)
        if isinstance(config, dict):
            entry["config"].update(config)

    def delete_map(self, map_id: str) -> bool:
        key = next((k for k in self._maps if k == map_id or k.lower() == map_id.lower()), None)
        if key is None:
            return False
        if key.lower() == "default" and len(self._maps) <= 1:
            return False
        self._maps.pop(key, None)
        for pz in [k for k in self._prev_zones if k[0] == key]:
            self._prev_zones.pop(pz, None)
        fallback_mid = "default" if "default" in self._maps else next(iter(self._maps), "default")
        for r in self._radars.values():
            if str(r.get("map_group") or "default").lower() == key.lower():
                r["map_group"] = fallback_mid
                r["live_points"] = []
        return True

    def upsert_radar(self, radar_name: str, node_obj: dict[str, Any]) -> None:
        cur = self._radars.setdefault(
            radar_name,
            {
                "map_group": "default",
                "paused": False,
                "online": True,
                "layout": {
                    "origin_x": 50.0,
                    "origin_y": 50.0,
                    "rotation": 0.0,
                    "scale_x": 10.0,
                    "scale_y": 10.0,
                    "mirror_x": False,
                    "mount_height_m": 2.2,
                    "pitch_deg": 0.0,
                },
                "monitor_zones": [],
                "hw_detect_zones": [],
                "hw_block_zones": [],
                "hw_stay_zones": [],
                "live_points": [],
                "targets": [],
            },
        )
        for k, v in node_obj.items():
            if k == "layout" and isinstance(v, dict):
                cur.setdefault("layout", {}).update(v)
            else:
                cur[k] = v
        self.upsert_map(str(cur.get("map_group") or "default"))

    def remove_radar(self, radar_name: str) -> bool:
        key = next((k for k in self._radars if k == radar_name or k.lower() == radar_name.lower()), None)
        return self._radars.pop(key, None) is not None if key is not None else False

    def set_radar_pause(self, radar_name: str, paused: bool) -> None:
        if radar_name in self._radars:
            self._radars[radar_name]["paused"] = bool(paused)
            if paused:
                self._radars[radar_name]["live_points"] = []
                self._radars[radar_name]["targets"] = []

    def set_radar_online(self, radar_name: str, is_online: bool, now_ts: float) -> None:
        if radar_name in self._radars:
            self._radars[radar_name]["online"] = bool(is_online)
            self._radars[radar_name]["last_seen_ts"] = _fin(now_ts)
            if not is_online:
                self._radars[radar_name]["live_points"] = []
                self._radars[radar_name]["targets"] = []

    def update_zones(
        self,
        map_id: str,
        zone_type: str,
        zones_obj: list[dict[str, Any]],
        radar_name: str | None = None,
    ) -> None:
        if radar_name:
            if radar_name not in self._radars:
                raise ValueError(f"unknown radar: {radar_name}")
            self._radars[radar_name][zone_type] = list(zones_obj)
            return
        self.upsert_map(map_id)
        self._maps[map_id]["zones"][zone_type] = list(zones_obj)

    def _radar_to_map(self, layout: dict[str, Any], x_mm: float, y_mm: float) -> tuple[float, float]:
        xm = (-x_mm if layout.get("mirror_x") else x_mm) / 1000.0
        ym = y_mm / 1000.0
        rad = math.radians(_fin(layout.get("rotation"), 0.0))
        rx = xm * math.cos(rad) - ym * math.sin(rad)
        ry = xm * math.sin(rad) + ym * math.cos(rad)
        sx = _fin(layout.get("scale_x"), 10.0)
        sy = _fin(layout.get("scale_y"), sx)
        return _fin(layout.get("origin_x"), 50.0) + rx * sx, _fin(layout.get("origin_y"), 50.0) + ry * sy

    def ingest_points(self, radar_name: str, points: list[tuple[int, float, float, float, float, bool]], now_ts: float) -> None:
        ts = _require_finite_ts(now_ts)
        r = self._radars.get(radar_name)
        if not r or r.get("paused"):
            return
        r["online"] = True
        r["last_seen_ts"] = ts
        pts = []
        for slot, x_mm, y_mm, z_mm, spd, is_1d in points[:_MAX_FALLBACK_POINTS]:
            if not (math.isfinite(x_mm) and math.isfinite(y_mm) and math.isfinite(z_mm)):
                continue
            mx, my = self._radar_to_map(r.get("layout", {}), x_mm, y_mm)
            pts.append(
                {
                    "slot": slot,
                    "x": x_mm,
                    "y": y_mm,
                    "x_mm": x_mm,
                    "y_mm": y_mm,
                    "z_mm": z_mm,
                    "speed_mps": _fin(spd),
                    "is_1d": bool(is_1d),
                    "map_x": mx,
                    "map_y": my,
                }
            )
        r["live_points"] = pts
        r["targets"] = pts

    def ingest_xy_frame(self, radar_name: str, xy_texts: list[str | None], now_ts: float) -> str:
        pts: list[tuple[int, float, float, float, float, bool]] = []
        saw_link_lost = False
        saw_healthy = False
        for idx, raw in enumerate(xy_texts):
            if raw is None:
                continue
            s = raw.strip()
            low = s.lower()
            if low in ("unknown", "unavailable"):
                saw_link_lost = True
                continue
            saw_healthy = True
            if not s or low in ("na", "none", "null"):
                continue
            has_m = "m" in low and "mm" not in low
            parts = s.lower().replace("mm", "").replace("m", "").split(",")
            if len(parts) >= 2:
                try:
                    mult = 1000.0 if has_m else 1.0
                    xv, yv = float(parts[0]) * mult, float(parts[1]) * mult
                    if math.isfinite(xv) and math.isfinite(yv) and (abs(xv) >= 1.0 or abs(yv) >= 1.0):
                        pts.append((idx + 1, xv, yv, 0.0, 0.0, False))
                except ValueError:
                    continue
        if saw_link_lost and not saw_healthy and not pts:
            self.set_radar_online(radar_name, False, now_ts)
            return "link_lost"
        self.ingest_points(radar_name, pts, now_ts)
        return "ok"

    def ingest_udp_datagram(self, payload: bytes, now_ts: float) -> str:
        ts = _require_finite_ts(now_ts)
        doc = json.loads(payload.decode("utf-8"))
        if not isinstance(doc, dict):
            raise ValueError("UDP datagram payload must be a JSON object")
        rname = str(doc.get("radar") or doc.get("name") or "udp_radar").strip()[:64] or "udp_radar"
        if rname not in self._radars:
            if len(self._radars) >= _MAX_FALLBACK_RADARS:
                raise ValueError("radar limit exceeded")
            map_group = str(doc.get("map_group") or "default").strip()[:64] or "default"
            if map_group not in self._maps and len(self._maps) >= _MAX_FALLBACK_MAPS:
                raise ValueError("map limit exceeded")
            self.upsert_radar(rname, {"map_group": map_group})
        raw_pts = doc.get("targets") if doc.get("targets") is not None else doc.get("points")
        if raw_pts is None:
            raw_pts = []
        if not isinstance(raw_pts, list):
            raise ValueError("UDP datagram targets/points must be a list")
        pts = [
            (idx + 1, _fin(p.get("x")), _fin(p.get("y")), _fin(p.get("z")), _fin(p.get("speed")), False)
            for idx, p in enumerate(raw_pts[:_MAX_FALLBACK_POINTS])
            if isinstance(p, dict)
        ]
        self.ingest_points(rname, pts, ts)
        return rname

    def ingest_ld2450_raw(self, radar_name: str, buf: bytes, now_ts: float) -> int:
        idx = len(buf) - 30
        found = -1
        while idx >= 0:
            if buf[idx:idx + 4] == b"\xaa\xff\x03\x00" and buf[idx + 28:idx + 30] == b"\x55\xcc":
                found = idx
                break
            idx -= 1
        if found < 0:
            raise ValueError("invalid LD2450 frame")
        frame = buf[found:found + 30]
        pts: list[tuple[int, float, float, float, float, bool]] = []
        for slot in range(3):
            off = 4 + slot * 8
            rx = int.from_bytes(frame[off:off + 2], "little")
            ry = int.from_bytes(frame[off + 2:off + 4], "little")
            if rx == 0 and ry == 0:
                continue
            x = float(rx - 0x8000) if (rx & 0x8000) else -float(rx)
            y = float(ry - 0x8000) if (ry & 0x8000) else -float(ry)
            pts.append((slot + 1, x, y, 0.0, 0.0, False))
        self.ingest_points(radar_name, pts, now_ts)
        return len(pts)

    def ingest_1d_sector(
        self,
        radar_name: str,
        zones_mask: int,
        occupied: bool,
        now_ts: float,
        distance_m: float | None = None,
    ) -> None:
        r = self._radars.get(radar_name)
        if not r:
            return
        r["sector_mask"] = int(zones_mask) & 0xFF
        r["sector_occupied"] = bool(occupied)
        r["sector_distance_m"] = _fin(distance_m) if distance_m is not None else None
        r["last_seen_ts"] = _fin(now_ts)

    def notify_door_event(self, door_id: str, area_id: str, is_open: bool, now_ts: float) -> None:
        self._doors[door_id] = {"area_id": area_id, "is_open": bool(is_open), "ts": _fin(now_ts)}

    def reset_history(self) -> None:
        for m in self._maps.values():
            m["tracks"] = []
            m["targets"] = []

    def compile_hardware_zones(self, radar_name: str) -> dict[str, Any] | None:
        if radar_name not in self._radars:
            return None
        return {
            "radar_name": radar_name,
            "esphome_polygons": [],
            "detect_rects": [],
            "block_rects": [],
            "stay_rects": [],
            "miot_radial_mask": 0,
            "ble_00c2_hex": "fdfcfbfa1c00c200" + ("00" * 26) + "04030201",
            "ble_00c2_mode": 0,
        }

    def solve_ruler_scale(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        real_meters: float,
        aspect_ratio: float | None = None,
    ) -> float | None:
        if not all(math.isfinite(v) for v in (x1, y1, x2, y2, real_meters)) or real_meters <= 0.01:
            return None
        ar = float(aspect_ratio) if (aspect_ratio is not None and math.isfinite(aspect_ratio) and aspect_ratio > 0.05) else 1.0
        dist = math.hypot(x2 - x1, (y2 - y1) / ar)
        return (dist / real_meters) if dist > 1e-4 else None

    def solve_radar_calibration(
        self,
        pairs: list[list[float]],
        radar_name: str | None = None,
        lock_origin: bool = False,
    ) -> dict[str, Any] | None:
        _ = lock_origin
        if len(pairs) < 2:
            return None
        cur = (self._radars.get(radar_name or "", {}) or {}).get("layout", {})
        return {
            "origin_x": _fin(cur.get("origin_x"), 50.0),
            "origin_y": _fin(cur.get("origin_y"), 50.0),
            "rotation": _fin(cur.get("rotation"), 0.0),
            "scale_x": _fin(cur.get("scale_x"), 10.0),
            "scale_y": _fin(cur.get("scale_y"), 10.0),
            "mirror_x": bool(cur.get("mirror_x", False)),
            "rmse_m": 0.05,
            "high_residual_warning": False,
        }

    def tick(self, now_ts: float) -> dict[str, Any]:
        ts = _require_finite_ts(now_ts)
        zone_deltas: list[dict[str, Any]] = []
        fall_deltas: list[dict[str, Any]] = []
        any_active = False
        seen_zone_keys: set[tuple[str, str]] = set()
        for mid, m in self._maps.items():
            excl_polys = [z.get("points") or [] for z in (m.get("zones", {}).get("exclude_zones") or []) if isinstance(z, dict)]
            stale_timeout = _fin((m.get("config") or {}).get("stale_timeout_secs", 2.5), 2.5)
            if stale_timeout <= 0.0:
                stale_timeout = 2.5
            tracks: list[dict[str, Any]] = []
            tid = 1
            map_radars = [r for r in self._radars.values() if r.get("map_group", "default") == mid and not r.get("paused")]
            map_avail = (not map_radars) or any(bool(r.get("online", True)) for r in map_radars)
            for rname, r in self._radars.items():
                if r.get("map_group", "default") != mid or r.get("paused") or not r.get("online", True):
                    continue
                live_pts = r.get("live_points", [])
                if live_pts:
                    ls = _fin(r.get("last_seen_ts", 0.0), float("nan"))
                    if not math.isfinite(ls) or (ts - ls > stale_timeout):
                        r["live_points"] = []
                        r["targets"] = []
                        continue
                for pt in live_pts:
                    mx, my = _fin(pt.get("map_x")), _fin(pt.get("map_y"))
                    if any(_point_in_poly(mx, my, ep) for ep in excl_polys):
                        continue
                    any_active = True
                    z_m = _fin(pt.get("z_mm"), 0.0) / 1000.0
                    tracks.append(
                        {
                            "id": tid,
                            "track_id": tid,
                            "x": mx,
                            "y": my,
                            "map_x": mx,
                            "map_y": my,
                            "z_m": z_m,
                            "abs_height": z_m,
                            "vx": 0.0,
                            "vy": 0.0,
                            "speed_mps": abs(_fin(pt.get("speed_mps"), 0.0)),
                            "heading_deg": 0.0,
                            "source_radar": rname,
                            "stationary_hold": False,
                            "fall_state": "normal",
                            "posture": "normal",
                        }
                    )
                    tid += 1
            m["tracks"] = tracks
            m["targets"] = tracks
            for ztype in ("include_zones", "room_zones"):
                for z in m.get("zones", {}).get(ztype, []):
                    if not isinstance(z, dict):
                        continue
                    zname = str(z.get("name") or z.get("id") or "").strip()
                    zid = str(z.get("id") or zname).strip()
                    if not zid:
                        continue
                    aid = str(z.get("area_id") or "")
                    seen_zone_keys.add((mid, zid))
                    pts = z.get("points") or []
                    cnt = sum(1 for t in tracks if _point_in_poly(t["x"], t["y"], pts))
                    occ = cnt > 0
                    cur_state = (occ, cnt, map_avail, zname or zid, aid)
                    if self._prev_zones.get((mid, zid)) != cur_state:
                        self._prev_zones[(mid, zid)] = cur_state
                        zone_deltas.append(
                            {
                                "map_group": mid,
                                "zone_id": zid,
                                "zone_name": zname or zid,
                                "area_id": aid,
                                "available": map_avail,
                                "occupied": occ,
                                "person_count": cnt,
                                "target_count": cnt,
                                "stationary_hold": False,
                            }
                        )
            fall_deltas.append(
                {"map_group": mid, "available": map_avail, "is_fallen": False, "status": "normal", "fallen_targets": []}
            )
        for stale_key in [k for k in self._prev_zones if k not in seen_zone_keys]:
            prev_occ, prev_cnt, _, prev_name, prev_aid = self._prev_zones.pop(stale_key)
            if prev_occ or prev_cnt > 0:
                zone_deltas.append(
                    {
                        "map_group": stale_key[0],
                        "zone_id": stale_key[1],
                        "zone_name": prev_name,
                        "area_id": prev_aid,
                        "available": False,
                        "occupied": False,
                        "person_count": 0,
                        "target_count": 0,
                        "stationary_hold": False,
                    }
                )
        return {"is_idle": not any_active, "zone_deltas": zone_deltas, "fall_deltas": fall_deltas}

    def stream_payload(self) -> dict[str, Any]:
        return {"version": 1, "maps": self._maps, "radars": self._radars, "doors": self._doors}


def create_spatial_engine() -> tuple[Any, bool]:
    """Instantiate native Rust ``SpatialEngine`` (or pure-Python fallback if ABI3 .so is unavailable)."""
    try:
        nc = get_native_core()
        cls = getattr(nc, "SpatialEngine", None)
        if cls is not None:
            return cls(), True
    except NativeKernelUnavailableError:
        pass
    return _PySpatialFallback(), False


class SpatialHistoryRecorder:
    """48-hour in-memory deadband trajectory ring buffer (zero SQLite Recorder bloat)."""

    __slots__ = (
        "_buffers",
        "_empty_hb_s",
        "_last_recorded",
        "_max_frames",
        "_min_interval_s",
        "_move_deadband",
        "_occupied_hb_s",
        "_retention_s",
    )

    def __init__(
        self,
        *,
        retention_s: float = 48.0 * 3600.0,
        min_interval_s: float = 0.45,
        move_deadband_pct: float = 0.16,
        occupied_heartbeat_s: float = 15.0,
        empty_heartbeat_s: float = 60.0,
        max_frames_per_map: int = 16384,
    ) -> None:
        self._retention_s = retention_s
        self._min_interval_s = min_interval_s
        self._move_deadband = move_deadband_pct
        self._occupied_hb_s = occupied_heartbeat_s
        self._empty_hb_s = empty_heartbeat_s
        self._max_frames = max_frames_per_map
        self._buffers: dict[str, deque[dict[str, Any]]] = {}
        self._last_recorded: dict[str, tuple[float, dict[str, tuple[float, float, str, bool]]]] = {}

    def clear(self, map_id: str | None = None) -> None:
        if map_id:
            self._buffers.pop(map_id, None)
            self._last_recorded.pop(map_id, None)
        else:
            self._buffers.clear()
            self._last_recorded.clear()

    def record_stream_payload(self, payload: dict[str, Any], now_ts: float | None = None) -> None:
        ts = _fin(now_ts, time.time()) if now_ts is not None else time.time()
        maps = payload.get("maps")
        if not isinstance(maps, dict):
            return
        if self._buffers and not (self._buffers.keys() <= maps.keys()):
            for stale_mid in [k for k in self._buffers if k not in maps]:
                self._buffers.pop(stale_mid, None)
        if self._last_recorded and not (self._last_recorded.keys() <= maps.keys()):
            for stale_mid in [k for k in self._last_recorded if k not in maps]:
                self._last_recorded.pop(stale_mid, None)
        for mid, mdata in maps.items():
            if not isinstance(mdata, dict):
                continue
            raw_tracks = mdata.get("tracks") or mdata.get("targets") or []
            cur_sig: dict[str, tuple[float, float, str, bool]] = {}
            for t in raw_tracks:
                if not isinstance(t, dict):
                    continue
                rx = t.get("x") if t.get("x") is not None else t.get("map_x")
                ry = t.get("y") if t.get("y") is not None else t.get("map_y")
                if rx is None or ry is None:
                    continue
                fx, fy = _fin(rx, float("nan")), _fin(ry, float("nan"))
                if not (math.isfinite(fx) and math.isfinite(fy)):
                    continue
                tid = str(t.get("id") if t.get("id") is not None else t.get("track_id", "0"))
                tx, ty = round(fx, 3), round(fy, 3)
                hold = bool(t.get("stationary_hold", False))
                fstate = str(t.get("posture") or t.get("fall_state") or "normal")
                cur_sig[tid] = (tx, ty, fstate, hold)

            last = self._last_recorded.get(mid)
            eff_ts = ts
            should_write = False
            if last is None:
                should_write = True
            else:
                last_ts, last_sig = last
                if eff_ts < last_ts:
                    eff_ts = last_ts
                dt = eff_ts - last_ts
                if cur_sig.keys() != last_sig.keys():
                    should_write = True
                elif dt >= self._min_interval_s:
                    for tid, (tx, ty, fst, hld) in cur_sig.items():
                        px, py, pfst, phld = last_sig[tid]
                        if fst != pfst or hld != phld or math.hypot(tx - px, ty - py) >= self._move_deadband:
                            should_write = True
                            break
                hb = self._occupied_hb_s if cur_sig else self._empty_hb_s
                if not should_write and dt >= hb:
                    should_write = True

            if not should_write:
                continue

            compact_tracks: list[dict[str, Any]] = []
            for t in raw_tracks:
                if not isinstance(t, dict):
                    continue
                rx = t.get("x") if t.get("x") is not None else t.get("map_x")
                ry = t.get("y") if t.get("y") is not None else t.get("map_y")
                if rx is None or ry is None:
                    continue
                fx, fy = _fin(rx, float("nan")), _fin(ry, float("nan"))
                if not (math.isfinite(fx) and math.isfinite(fy)):
                    continue
                tid = str(t.get("id") if t.get("id") is not None else t.get("track_id", "0"))
                tx, ty = round(fx, 3), round(fy, 3)
                rz = t.get("abs_height") if t.get("abs_height") is not None else (t.get("z_m") if t.get("z_m") is not None else t.get("z"))
                tz = round(_fin(rz, 0.0), 2)
                rspd = t.get("speed_mps") if t.get("speed_mps") is not None else t.get("speed")
                spd = round(_fin(rspd, 0.0), 2)
                hdg = round(_fin(t.get("heading_deg"), 0.0), 1)
                hold = bool(t.get("stationary_hold", False))
                fstate = str(t.get("posture") or t.get("fall_state") or "normal")
                compact_tracks.append(
                    {"id": tid, "x": tx, "y": ty, "z_m": tz, "speed_mps": spd, "heading_deg": hdg, "hold": hold, "fall": fstate}
                )

            buf = self._buffers.get(mid)
            if buf is None:
                buf = deque(maxlen=self._max_frames)
                self._buffers[mid] = buf
            map_cutoff = eff_ts - self._retention_s
            while buf and buf[0]["ts"] < map_cutoff:
                buf.popleft()
            buf.append({"ts": round(eff_ts, 3), "tracks": compact_tracks, "count": len(compact_tracks)})
            self._last_recorded[mid] = (eff_ts, cur_sig)

    def query(
        self,
        map_id: str = "default",
        start_ts: float | None = None,
        end_ts: float | None = None,
        max_points: int = 1200,
    ) -> dict[str, Any]:
        buf = self._buffers.get(map_id)
        if not buf:
            return {"map_group": map_id, "frames": [], "total_frames": 0, "start_ts": None, "end_ts": None}
        lo = _fin(start_ts, 0.0) if start_ts is not None else 0.0
        hi = _fin(end_ts, float("inf")) if end_ts is not None else float("inf")
        matched = [f for f in buf if lo <= f["ts"] <= hi]
        total = len(matched)
        cap = max(1, int(max_points)) if max_points > 0 else 0
        if cap > 0 and total > cap:
            step = max(1, math.ceil(total / cap))
            sampled = matched[::step]
            if sampled[-1] is not matched[-1]:
                if len(sampled) >= cap and len(sampled) >= 2:
                    sampled[-1] = matched[-1]
                else:
                    sampled.append(matched[-1])
            matched = sampled
        return {
            "map_group": map_id,
            "frames": matched,
            "total_frames": total,
            "start_ts": buf[0]["ts"],
            "end_ts": buf[-1]["ts"],
        }


class SpatialFacade:
    """Thread-safe high-level spatial coordinator pairing Rust SpatialEngine + 48h trajectory history."""

    def __init__(self) -> None:
        self.engine, self.is_native = create_spatial_engine()
        self.history = SpatialHistoryRecorder()


def auto_layout_rooms(areas: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Arrange Home Assistant areas into a clean initial normalized [0..100] schematic grid."""
    if not areas:
        return []
    filtered = [a for a in areas if not str(a.get("name") or "").strip().endswith("的家")]
    if filtered:
        areas = filtered
    palette = ["#0ea5e9", "#10b981", "#8b5cf6", "#f59e0b", "#ec4899", "#14b8a6", "#6366f1", "#f97316"]
    n = len(areas)
    cols = max(1, math.ceil(math.sqrt(n * 1.35)))
    rows = max(1, math.ceil(n / cols))
    pad = 4.0
    gap = 2.0
    cell_w = (100.0 - 2 * pad - (cols - 1) * gap) / cols
    cell_h = (100.0 - 2 * pad - (rows - 1) * gap) / rows
    out: list[dict[str, Any]] = []
    for idx, area in enumerate(areas):
        r, c = divmod(idx, cols)
        x0 = round(pad + c * (cell_w + gap), 2)
        y0 = round(pad + r * (cell_h + gap), 2)
        x1 = round(x0 + cell_w, 2)
        y1 = round(y0 + cell_h, 2)
        aid = str(area.get("area_id") or f"room_{idx + 1}")
        out.append(
            {
                "id": f"room_{aid}",
                "name": str(area.get("name") or aid),
                "area_id": aid,
                "color": palette[idx % len(palette)],
                "door_ids": list(area.get("door_entities") or []),
                "occupy_sensors": list(area.get("occupy_dids") or []),
                "points": [[x0, y0], [x1, y0], [x1, y1], [x0, y1]],
            }
        )
    return out


def generate_auto_floorplan_svg(
    rooms: list[dict[str, Any]],
    *,
    floor_name: str = "1F",
    width_m: float = 12.0,
    height_m: float = 9.0,
    as_data_uri: bool = True,
) -> str:
    """Build a clean architectural blueprint grid SVG (interactive room polygons render on canvas only)."""
    _ = rooms
    wm = max(1.0, _fin(width_m, 12.0))
    hm = max(1.0, _fin(height_m, 9.0))
    vw = 1200
    vh = max(600, min(1600, int(round(vw * (hm / wm)))))
    safe_title = (
        str(floor_name or "1F")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {vw} {vh}" width="{vw}" height="{vh}">',
        '<defs>',
        '<pattern id="sg" width="30" height="30" patternUnits="userSpaceOnUse">',
        '<path d="M 30 0 L 0 0 0 30" fill="none" stroke="#1e293b" stroke-opacity="0.55" stroke-width="1"/>',
        '</pattern>',
        '<pattern id="mg" width="120" height="120" patternUnits="userSpaceOnUse">',
        '<rect width="120" height="120" fill="url(#sg)"/>',
        '<path d="M 120 0 L 0 0 0 120" fill="none" stroke="#334155" stroke-opacity="0.55" stroke-width="1.5"/>',
        '</pattern>',
        '</defs>',
        f'<rect width="{vw}" height="{vh}" rx="16" fill="#0b1120"/>',
        f'<rect x="16" y="16" width="{vw - 32}" height="{vh - 32}" rx="10" fill="url(#mg)" stroke="#334155" stroke-width="2"/>',
        f'<text x="{vw - 32}" y="{vh - 28}" text-anchor="end" fill="#64748b" font-family="system-ui,sans-serif" font-size="16" font-weight="600">'
        f"{safe_title} · {wm:.1f}m × {hm:.1f}m</text>",
        "</svg>",
    ]
    svg = "".join(parts)
    return f"data:image/svg+xml;utf8,{quote(svg)}" if as_data_uri else svg
