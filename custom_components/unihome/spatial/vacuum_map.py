"""Build floorplan images, physical LiDAR scale, and HA-bound room polygons from Robot Vacuums."""
from __future__ import annotations

import contextlib
import hashlib
import logging
import math
import re
import struct
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er

from .. import _util
from ..const import PANEL_STATIC_URL
from .discovery import floorplan_storage_dir, write_floorplan_atomic

_LOG = logging.getLogger(__name__)
_PALETTE = ("#0ea5e9", "#10b981", "#8b5cf6", "#f59e0b", "#ec4899", "#14b8a6", "#6366f1", "#f97316")
_SAFE_MAP_ID_RE = re.compile(r"[^a-zA-Z0-9_-]+")


def sanitize_map_slug(map_id: str) -> str:
    return _SAFE_MAP_ID_RE.sub("_", str(map_id or "default").strip()).strip("_")[:64] or "default"


def _parse_image_dimensions_py_fallback(raw: bytes) -> tuple[int, int, str] | None:
    if len(raw) >= 24 and raw[:8] == b"\x89PNG\r\n\x1a\n":
        w, h = struct.unpack(">II", raw[16:24])
        if w > 0 and h > 0:
            return int(w), int(h), ".png"
    if len(raw) >= 25 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        chunk = raw[12:16]
        if chunk == b"VP8X" and len(raw) >= 30:
            w = 1 + int.from_bytes(raw[24:27], "little")
            h = 1 + int.from_bytes(raw[27:30], "little")
            return w, h, ".webp"
        if chunk == b"VP8 " and len(raw) >= 30 and raw[23:26] == b"\x9d\x01\x2a":
            w, h = struct.unpack("<HH", raw[26:30])
            w, h = w & 0x3FFF, h & 0x3FFF
            if w > 0 and h > 0:
                return w, h, ".webp"
        if chunk == b"VP8L" and len(raw) >= 25 and raw[20] == 0x2F:
            b0, b1, b2, b3 = raw[21], raw[22], raw[23], raw[24]
            w = 1 + (((b1 & 0x3F) << 8) | b0)
            h = 1 + (((b3 & 0x0F) << 10) | (b2 << 2) | ((b1 & 0xC0) >> 6))
            return w, h, ".webp"
    if len(raw) >= 4 and raw[:2] == b"\xff\xd8":
        idx = 2
        n = len(raw)
        while idx + 9 < n:
            if raw[idx] != 0xFF:
                idx += 1
                continue
            while idx < n and raw[idx] == 0xFF:
                idx += 1
            if idx >= n:
                break
            marker = raw[idx]
            idx += 1
            if marker == 0x00 or 0xD0 <= marker <= 0xD9:
                continue
            if idx + 2 > n:
                break
            seg_len = struct.unpack(">H", raw[idx:idx + 2])[0]
            if seg_len < 2 or idx + seg_len > n:
                break
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF) and seg_len >= 7:
                h, w = struct.unpack(">HH", raw[idx + 3:idx + 7])
                if w > 0 and h > 0:
                    return int(w), int(h), ".jpg"
            idx += seg_len
    return None


def parse_image_dimensions(raw: bytes) -> tuple[int, int, str] | None:
    """Return ``(width_px, height_px, ext)`` for PNG, JPEG, or WebP bytes."""
    try:
        from ..native import get_native_core

        fn = getattr(get_native_core(), "parse_image_dimensions_py", None)
        if callable(fn):
            got = fn(raw)
            return (int(got[0]), int(got[1]), str(got[2])) if got is not None else None
    except Exception:
        pass
    return _parse_image_dimensions_py_fallback(raw)


def _parse_image_dimensions_and_sha256(raw: bytes) -> tuple[int, int, str, str] | None:
    try:
        from ..native import get_native_core

        fn = getattr(get_native_core(), "parse_image_dimensions_and_sha256_py", None)
        if callable(fn):
            got = fn(raw)
            return (int(got[0]), int(got[1]), str(got[2]), str(got[3])) if got is not None else None
    except Exception:
        pass
    parsed = _parse_image_dimensions_py_fallback(raw)
    if parsed is None:
        return None
    return parsed[0], parsed[1], parsed[2], hashlib.sha256(raw).hexdigest()


def _extract_rooms_attr(attrs: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize room definitions across Xiaomi Map Extractor, Dreame, Roborock, and Valetudo."""
    raw_rooms = attrs.get("rooms")
    if raw_rooms is None:
        raw_rooms = attrs.get("segments")
    if raw_rooms is None:
        raw_rooms = attrs.get("room_list")
    if raw_rooms is None:
        raw_rooms = attrs.get("room_mapping")
    out: list[dict[str, Any]] = []
    if isinstance(raw_rooms, dict):
        for k, v in raw_rooms.items():
            if isinstance(v, dict):
                nm = str(v.get("name") or v.get("custom_name") or f"房间 {k}")
                out.append({**v, "seg_id": str(k), "name": nm})
            elif isinstance(v, str):
                out.append({"seg_id": str(k), "name": v})
    elif isinstance(raw_rooms, list):
        for idx, item in enumerate(raw_rooms):
            if isinstance(item, dict):
                raw_sid = item.get("id")
                if raw_sid is None:
                    raw_sid = item.get("number")
                if raw_sid is None:
                    raw_sid = item.get("segment_id")
                sid = str(idx + 1 if raw_sid is None else raw_sid)
                nm = str(item.get("name") or item.get("custom_name") or f"房间 {sid}")
                out.append({**item, "seg_id": sid, "name": nm})
            elif isinstance(item, (list, tuple)) and len(item) >= 2:
                out.append({"seg_id": str(item[0]), "name": str(item[1])})
    return out


def discover_vacuum_sources(hass: HomeAssistant, rt: Any | None = None) -> list[dict[str, Any]]:
    """Discover Robot Vacuum entities and paired SLAM map camera/image entities in HA & UniHome."""
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    states_obj = getattr(hass, "states", None)

    raw_devs = getattr(dev_reg, "devices", {})
    dev_model = {str(k): str(getattr(v, "model", "") or "") for k, v in (raw_devs.items() if isinstance(raw_devs, dict) else [])}
    dev_name = {
        str(k): str(getattr(v, "name_by_user", None) or getattr(v, "name", "") or "")
        for k, v in (raw_devs.items() if isinstance(raw_devs, dict) else [])
    }

    ent_dev: dict[str, str] = {}
    raw_ents = getattr(ent_reg, "entities", {})
    for eid, e in (raw_ents.items() if isinstance(raw_ents, dict) else []):
        ent_dev[str(eid)] = str(getattr(e, "device_id", "") or "")

    all_eids: list[str] = []
    if states_obj is not None:
        if hasattr(states_obj, "async_entity_ids"):
            all_eids = list(states_obj.async_entity_ids())
        elif hasattr(states_obj, "_states") and isinstance(states_obj._states, dict):
            all_eids = list(states_obj._states.keys())
    for eid in ent_dev:
        if eid not in all_eids:
            all_eids.append(eid)

    def _attrs(eid: str) -> dict[str, Any]:
        st = states_obj.get(eid) if states_obj is not None and hasattr(states_obj, "get") else None
        return dict(getattr(st, "attributes", {}) or {}) if st is not None else {}

    vacuums_by_dev: dict[str, str] = {}
    standalone_vacs: list[str] = []
    map_cams_by_dev: dict[str, list[str]] = {}
    standalone_map_cams: list[str] = []

    for eid in sorted(set(all_eids)):
        did = ent_dev.get(eid, "")
        if eid.startswith("vacuum."):
            if did:
                vacuums_by_dev[did] = eid
            else:
                standalone_vacs.append(eid)
        elif eid.startswith(("camera.", "image.")):
            at = _attrs(eid)
            low = eid.lower()
            is_vac_map = (
                "calibration_points" in at
                or "vacuum_position" in at
                or "charger_position" in at
                or ("rooms" in at and ("map" in low or "vacuum" in low or "dreame" in low or "roborock" in low))
                or any(tok in low for tok in ("_map", "floor_map", "cleaning_map", "map_data", "cloud_map"))
            )
            if is_vac_map or (did and did in vacuums_by_dev):
                if did:
                    map_cams_by_dev.setdefault(did, []).append(eid)
                else:
                    standalone_map_cams.append(eid)

    for eid in sorted(set(all_eids)):
        if eid.startswith(("camera.", "image.")):
            did = ent_dev.get(eid, "")
            if did and did in vacuums_by_dev and eid not in map_cams_by_dev.get(did, ()):
                map_cams_by_dev.setdefault(did, []).append(eid)

    sources: list[dict[str, Any]] = []
    seen_cams: set[str] = set()

    def _add_source(sid: str, vac_eid: str, cam_eid: str, did: str = "", fallback_name: str = "", fallback_model: str = "") -> None:
        cat = _attrs(cam_eid) if cam_eid else {}
        vat = _attrs(vac_eid) if vac_eid else {}
        rooms = _extract_rooms_attr(cat) or _extract_rooms_attr(vat)
        friendly = (
            str(vat.get("friendly_name") or cat.get("friendly_name") or "")
            or dev_name.get(did, "")
            or fallback_name
            or (vac_eid or cam_eid).split(".", 1)[-1].replace("_", " ").title()
        )
        sources.append(
            {
                "id": sid,
                "name": friendly,
                "vacuum_entity_id": vac_eid,
                "map_entity_id": cam_eid,
                "device_id": did,
                "model": dev_model.get(did, "") or fallback_model or "SLAM Robot Vacuum",
                "has_live_image": bool(cam_eid),
                "has_calibration": bool(cat.get("calibration_points")),
                "room_count": len(rooms),
                "rooms_preview": [r["name"] for r in rooms[:8]],
            }
        )

    for did, vac_eid in vacuums_by_dev.items():
        cams = map_cams_by_dev.get(did) or [""]
        cams_sorted = sorted(cams, key=lambda c: (0 if "calibration_points" in _attrs(c) else 1, c))
        best_cam = cams_sorted[0]
        if best_cam:
            seen_cams.add(best_cam)
        _add_source(f"dev:{did}", vac_eid, best_cam, did=did)

    for vac_eid in standalone_vacs:
        stem = vac_eid.split(".", 1)[-1].replace("_vacuum", "")
        matched_cam = next((c for c in standalone_map_cams if stem in c and c not in seen_cams), "")
        if matched_cam:
            seen_cams.add(matched_cam)
        _add_source(vac_eid, vac_eid, matched_cam)

    for cam_eid in standalone_map_cams:
        if cam_eid not in seen_cams:
            seen_cams.add(cam_eid)
            _add_source(cam_eid, "", cam_eid)

    for did, cams in map_cams_by_dev.items():
        if did in vacuums_by_dev:
            continue
        for cam_eid in cams:
            if cam_eid not in seen_cams:
                seen_cams.add(cam_eid)
                _add_source(cam_eid, "", cam_eid, did=did)

    if rt is not None and not sources:
        stack_devs = getattr(getattr(rt, "stack", None), "devices", {}) or {}
        for did, info in (stack_devs.items() if isinstance(stack_devs, dict) else []):
            model = str(getattr(info, "model", "") or "")
            if "vacuum" in model.lower():
                _add_source(f"uh:{did}", "", "", fallback_name=str(getattr(info, "name", "") or did), fallback_model=model)

    return sources


def _solve_3x3(mat: list[list[float]], rhs: list[float]) -> tuple[float, float, float] | None:
    """Solve 3x3 linear system via Gaussian elimination with partial pivoting."""
    a = [row[:] + [rhs[i]] for i, row in enumerate(mat)]
    for col in range(3):
        piv = max(range(col, 3), key=lambda r: abs(a[r][col]))
        if abs(a[piv][col]) < 1e-9:
            return None
        a[col], a[piv] = a[piv], a[col]
        div = a[col][col]
        for j in range(col, 4):
            a[col][j] /= div
        for r in range(3):
            if r != col and abs(a[r][col]) > 0.0:
                fac = a[r][col]
                for j in range(col, 4):
                    a[r][j] -= fac * a[col][j]
    return a[0][3], a[1][3], a[2][3]


def _solve_slam_affine(calib_pts: Any, w_px: int, h_px: int) -> tuple[float, float, Any, bool]:
    """Solve full 2D affine/similarity SLAM -> pixel mapping (supports 90°/180°/270° rotated maps)."""
    pts: list[tuple[float, float, float, float]] = []
    if isinstance(calib_pts, list):
        for item in calib_pts:
            if not isinstance(item, dict):
                continue
            v, m = item.get("vacuum"), item.get("map")
            if isinstance(v, dict) and isinstance(m, dict):
                with contextlib.suppress(KeyError, TypeError, ValueError, OverflowError):
                    if any(isinstance(c, bool) for c in (v["x"], v["y"], m["x"], m["y"])):
                        continue
                    vx, vy, mx, my = float(v["x"]), float(v["y"]), float(m["x"]), float(m["y"])
                    if all(math.isfinite(c) for c in (vx, vy, mx, my)):
                        pts.append((vx, vy, mx, my))

    if len(pts) >= 2:
        max_span = max(
            max(abs(p[0] - pts[0][0]) for p in pts),
            max(abs(p[1] - pts[0][1]) for p in pts),
        )
        unit_per_m = 1000.0 if max_span > 80.0 else 1.0
        ratios: list[float] = []
        for i in range(len(pts)):
            for j in range(i + 1, len(pts)):
                dv = math.hypot(pts[j][0] - pts[i][0], pts[j][1] - pts[i][1]) / unit_per_m
                dm = math.hypot(pts[j][2] - pts[i][2], pts[j][3] - pts[i][3])
                if dv > 0.25 and dm >= 1.0:
                    ratios.append(dm / dv)
        px_per_m = (sum(ratios) / len(ratios)) if ratios else 0.0
        if px_per_m > 1e-6:
            width_m = round(max(3.0, min(40.0, w_px / px_per_m)), 2)
            height_m = round(max(3.0, min(40.0, h_px / px_per_m)), 2)

            # Try full 2D affine least-squares (mx = a*vx + b*vy + tx, my = c*vx + d*vy + ty) for >= 3 non-collinear points
            affine: tuple[float, float, float, float, float, float] | None = None
            if len(pts) >= 3:
                s_xx = sum(p[0] * p[0] for p in pts)
                s_xy = sum(p[0] * p[1] for p in pts)
                s_yy = sum(p[1] * p[1] for p in pts)
                s_x = sum(p[0] for p in pts)
                s_y = sum(p[1] for p in pts)
                n_f = float(len(pts))
                gram = [[s_xx, s_xy, s_x], [s_xy, s_yy, s_y], [s_x, s_y, n_f]]
                rx = _solve_3x3(gram, [sum(p[0] * p[2] for p in pts), sum(p[1] * p[2] for p in pts), sum(p[2] for p in pts)])
                ry = _solve_3x3(gram, [sum(p[0] * p[3] for p in pts), sum(p[1] * p[3] for p in pts), sum(p[3] for p in pts)])
                if rx is not None and ry is not None and abs(rx[0] * ry[1] - rx[1] * ry[0]) > 1e-12:
                    affine = (rx[0], rx[1], rx[2], ry[0], ry[1], ry[2])

            # Fallback to exact 2D similarity (with Y-flip auto-selection) for 2 points or collinear 3+ points
            if affine is None:
                vx0, vy0, mx0, my0 = pts[0]
                best_k = max(range(1, len(pts)), key=lambda k: math.hypot(pts[k][0] - vx0, pts[k][1] - vy0))
                dvx, dvy = pts[best_k][0] - vx0, pts[best_k][1] - vy0
                dmx, dmy = pts[best_k][2] - mx0, pts[best_k][3] - my0
                # Standard SLAM frame has +Y up while image pixel frame has +Y down -> flip vy before similarity fit
                denom = dvx * dvx + dvy * dvy
                if denom > 1e-9:
                    fdvy = -dvy
                    a_s = (dmx * dvx + dmy * fdvy) / denom
                    b_s = (dmy * dvx - dmx * fdvy) / denom
                    # mx = a_s*vx - b_s*(-vy) + tx = a_s*vx + b_s*vy + tx
                    # my = b_s*vx + a_s*(-vy) + ty = b_s*vx - a_s*vy + ty
                    tx = mx0 - (a_s * vx0 + b_s * vy0)
                    ty = my0 - (b_s * vx0 - a_s * vy0)
                    affine = (a_s, b_s, tx, b_s, -a_s, ty)

            if affine is not None:
                a0, b0, tx0, c0, d0, ty0 = affine

                def _to_pct(vx: float, vy: float) -> tuple[float, float]:
                    if not (math.isfinite(vx) and math.isfinite(vy)):
                        return 50.0, 50.0
                    px = a0 * vx + b0 * vy + tx0
                    py = c0 * vx + d0 * vy + ty0
                    return (
                        round(max(1.0, min(99.0, (px / max(1, w_px)) * 100.0)), 2),
                        round(max(1.0, min(99.0, (py / max(1, h_px)) * 100.0)), 2),
                    )

                return width_m, height_m, _to_pct, True

    width_m = round(max(6.0, min(22.0, w_px * 0.02 if w_px > 400 else w_px * 0.05)), 2)
    height_m = round(max(4.5, min(40.0, width_m * (h_px / max(1, w_px)))), 2)

    def _px_to_pct(px: float, py: float) -> tuple[float, float]:
        if not (math.isfinite(px) and math.isfinite(py)):
            return 50.0, 50.0
        return (
            round(max(1.0, min(99.0, (px / max(1, w_px)) * 100.0)), 2),
            round(max(1.0, min(99.0, (py / max(1, h_px)) * 100.0)), 2),
        )

    return width_m, height_m, _px_to_pct, False


async def _async_fetch_map_bytes(hass: HomeAssistant, map_entity_id: str) -> bytes | None:
    if not map_entity_id:
        return None
    if map_entity_id.startswith("camera."):
        try:
            from homeassistant.components import camera as ha_camera

            get_img = getattr(ha_camera, "async_get_image", None)
            if callable(get_img):
                img = await get_img(hass, map_entity_id)
                content = getattr(img, "content", None)
                if isinstance(content, (bytes, bytearray)) and content:
                    return bytes(content)
        except Exception as exc:
            _LOG.debug("SLAM camera fetch skipped for %s: %s", map_entity_id, exc)
    if map_entity_id.startswith("image."):
        try:
            from homeassistant.components import image as ha_image

            get_img = getattr(ha_image, "async_get_image", None)
            if callable(get_img):
                img = await get_img(hass, map_entity_id)
                content = getattr(img, "content", None)
                if isinstance(content, (bytes, bytearray)) and content:
                    return bytes(content)
        except Exception as exc:
            _LOG.debug("SLAM image fetch skipped for %s: %s", map_entity_id, exc)
    dom = map_entity_id.split(".", 1)[0]
    comp = getattr(hass, "data", {}).get(dom)
    if comp is not None and callable(getattr(comp, "get_entity", None)):
        ent = comp.get_entity(map_entity_id)
        if ent is not None:
            for mname in ("async_camera_image", "async_image"):
                fn = getattr(ent, mname, None)
                if callable(fn):
                    try:
                        raw = await fn()
                        if isinstance(raw, (bytes, bytearray)) and raw:
                            return bytes(raw)
                    except Exception as exc:
                        _LOG.debug("SLAM entity %s.%s failed: %s", map_entity_id, mname, exc)
    mock_map = getattr(hass, "data", {}).get("_mock_vacuum_images", {})
    if isinstance(mock_map, dict) and map_entity_id in mock_map:
        return bytes(mock_map[map_entity_id])
    return None


def _match_area_id(room_name: str, ha_areas: list[dict[str, Any]]) -> dict[str, Any] | None:
    clean = room_name.strip().lower()
    if not clean:
        return None
    for a in ha_areas:
        if str(a.get("name") or "").strip().lower() == clean:
            return a
    for a in ha_areas:
        an = str(a.get("name") or "").strip().lower()
        if an and (an in clean or clean in an) and not an.endswith("的家"):
            return a
    return None


async def async_build_floorplan_from_vacuum(
    hass: HomeAssistant,
    mgr: Any,
    *,
    map_id: str,
    source_id: str = "",
    vacuum_entity_id: str = "",
    map_entity_id: str = "",
    replace_rooms: bool = True,
) -> dict[str, Any]:
    """Import SLAM floorplan image, physical scale, room contours, and dock pin from a Robot Vacuum."""
    safe_map = sanitize_map_slug(map_id)
    sources = discover_vacuum_sources(hass, mgr.rt)
    chosen = next((s for s in sources if s["id"] == source_id), None) if source_id else (sources[0] if sources else None)
    vac_eid = vacuum_entity_id or (chosen["vacuum_entity_id"] if chosen else "")
    cam_eid = map_entity_id or (chosen["map_entity_id"] if chosen else "")
    if not vac_eid and not cam_eid and not chosen:
        raise ValueError("未发现可用的扫地机器人或 SLAM 地图相机实体")

    states_obj = getattr(hass, "states", None)
    cat = dict(getattr(states_obj.get(cam_eid), "attributes", {}) or {}) if (cam_eid and states_obj and hasattr(states_obj, "get") and states_obj.get(cam_eid)) else {}
    vat = dict(getattr(states_obj.get(vac_eid), "attributes", {}) or {}) if (vac_eid and states_obj and hasattr(states_obj, "get") and states_obj.get(vac_eid)) else {}

    img_bytes = await _async_fetch_map_bytes(hass, cam_eid)
    w_px, h_px = 1200, 900
    image_url = ""
    if img_bytes:
        parsed = _parse_image_dimensions_and_sha256(img_bytes)
        if parsed is None:
            raise ValueError("扫地机地图图像格式不受支持或数据损坏 (仅支持 PNG / JPG / WebP)")
        w_px, h_px, ext, full_sha = parsed
        digest = full_sha[:10]
        fname = f"{safe_map}_slam_{digest}{ext}"
        sdir = floorplan_storage_dir(hass)

        await _util.run_blocking(hass, write_floorplan_atomic, sdir, fname, img_bytes)
        image_url = f"{PANEL_STATIC_URL}/floorplans/{fname}"

    width_m, height_m, to_pct, is_calibrated = _solve_slam_affine(cat.get("calibration_points"), w_px, h_px)

    ctx_areas = mgr.status_dict()["discovery"]["areas"]
    raw_rooms = _extract_rooms_attr(cat) or _extract_rooms_attr(vat)
    room_zones: list[dict[str, Any]] = []
    unpositioned: list[dict[str, Any]] = []

    # Detect uncalibrated LiDAR world-mm room coordinates (> 1.5x image pixel dimensions)
    raw_bboxes: list[tuple[int, float, float, float, float]] = []
    for idx, rm in enumerate(raw_rooms):
        if all(k in rm for k in ("x0", "y0", "x1", "y1")):
            if any(isinstance(rm[k], bool) for k in ("x0", "y0", "x1", "y1")):
                continue
            with contextlib.suppress(TypeError, ValueError, OverflowError):
                vals = (float(rm["x0"]), float(rm["y0"]), float(rm["x1"]), float(rm["y1"]))
                if all(math.isfinite(v) for v in vals):
                    raw_bboxes.append((idx, *vals))
    needs_bbox_norm = (not is_calibrated) and any(
        max(abs(b[1]), abs(b[2]), abs(b[3]), abs(b[4])) > max(w_px, h_px) * 1.5 for b in raw_bboxes
    )
    if needs_bbox_norm and raw_bboxes:
        min_x = min(min(b[1], b[3]) for b in raw_bboxes)
        max_x = max(max(b[1], b[3]) for b in raw_bboxes)
        min_y = min(min(b[2], b[4]) for b in raw_bboxes)
        max_y = max(max(b[2], b[4]) for b in raw_bboxes)
        span_x, span_y = max(1.0, max_x - min_x), max(1.0, max_y - min_y)

        def _room_to_pct(rx: float, ry: float) -> tuple[float, float]:
            return (
                round(8.0 + ((rx - min_x) / span_x) * 84.0, 2),
                round(8.0 + ((max_y - ry) / span_y) * 84.0, 2),
            )
    else:
        _room_to_pct = to_pct

    bbox_by_idx = {b[0]: b[1:] for b in raw_bboxes}
    for idx, rm in enumerate(raw_rooms):
        rname = str(rm.get("name") or f"房间 {idx + 1}")
        matched_area = _match_area_id(rname, ctx_areas)
        aid = str(matched_area["area_id"]) if matched_area else ""
        color = _PALETTE[idx % len(_PALETTE)]
        if idx in bbox_by_idx:
            rx0, ry0, rx1, ry1 = bbox_by_idx[idx]
            x0p, y0p = _room_to_pct(rx0, ry0)
            x1p, y1p = _room_to_pct(rx1, ry1)
            lx, rx = min(x0p, x1p), max(x0p, x1p)
            ty, by = min(y0p, y1p), max(y0p, y1p)
            if rx - lx >= 2.0 and by - ty >= 2.0:
                room_zones.append(
                    {
                        "id": f"slam_room_{rm.get('seg_id', idx + 1)}",
                        "name": rname,
                        "area_id": aid,
                        "color": color,
                        "door_ids": list(matched_area.get("door_entities") or []) if matched_area else [],
                        "occupy_sensors": list(matched_area.get("occupy_dids") or []) if matched_area else [],
                        "points": [[lx, ty], [rx, ty], [rx, by], [lx, by]],
                    }
                )
                continue
        unpositioned.append({"name": rname, "area_id": aid, "seg_id": rm.get("seg_id", idx + 1), "matched": matched_area, "color": color})

    if unpositioned:
        n = len(unpositioned)
        if not room_zones:
            cols = max(1, math.ceil(math.sqrt(n * 1.35)))
            rows = max(1, math.ceil(n / cols))
            pad, gap, y_start, y_span = 6.0, 2.5, 6.0, 88.0
        else:
            cols, rows = max(1, n), 1
            pad, gap, y_start, y_span = 6.0, 2.0, 82.0, 13.0
        cw = (100.0 - 2 * pad - (cols - 1) * gap) / cols
        ch = (y_span - (rows - 1) * gap) / rows
        for idx, u in enumerate(unpositioned):
            r_i, c_i = divmod(idx, cols)
            x0 = round(pad + c_i * (cw + gap), 2)
            y0 = round(y_start + r_i * (ch + gap), 2)
            ma = u["matched"]
            room_zones.append(
                {
                    "id": f"slam_room_{u['seg_id']}",
                    "name": u["name"],
                    "area_id": u["area_id"],
                    "color": u["color"],
                    "door_ids": list(ma.get("door_entities") or []) if ma else [],
                    "occupy_sensors": list(ma.get("occupy_dids") or []) if ma else [],
                    "points": [[x0, y0], [round(x0 + cw, 2), y0], [round(x0 + cw, 2), round(y0 + ch, 2)], [x0, round(y0 + ch, 2)]],
                }
            )

    meta_patch: dict[str, Any] = {
        "title": (chosen["name"] if chosen else "扫地机平面图"),
        "floor_name": (chosen["name"] if chosen else "扫地机平面图"),
        "width_px": w_px,
        "height_px": h_px,
        "physical_width_m": width_m,
        "physical_height_m": height_m,
        "width_m": width_m,
        "height_m": height_m,
        "aspect_ratio": round(w_px / max(1, h_px), 4),
    }
    if image_url:
        meta_patch["bg_image"] = image_url
        meta_patch["image_url"] = image_url

    mgr.facade.engine.upsert_map(safe_map, meta_patch, None)
    if replace_rooms and room_zones:
        mgr.facade.engine.update_zones(safe_map, "room_zones", room_zones, None)

    pos = cat.get("charger_position") or cat.get("vacuum_position")
    px_pct, py_pct = 50.0, 50.0
    if isinstance(pos, dict) and "x" in pos and "y" in pos and not isinstance(pos["x"], bool) and not isinstance(pos["y"], bool):
        with contextlib.suppress(TypeError, ValueError, OverflowError):
            px_pct, py_pct = to_pct(float(pos["x"]), float(pos["y"]))
    cur_map = (mgr.facade.engine.stream_payload().get("maps") or {}).get(safe_map) or {}
    pin_id = f"pin_vac_{safe_map}"
    vac_target = (vac_eid or cam_eid) or None
    pins = [
        p
        for p in ((cur_map.get("zones") or {}).get("device_pins") or [])
        if isinstance(p, dict) and p.get("id") != pin_id and (vac_target is None or p.get("entity_id") != vac_target)
    ]
    pins.append(
        {
            "id": pin_id,
            "name": f"🤖 {(chosen['name'] if chosen else '扫地机')}",
            "kind": "vacuum",
            "entity_id": vac_target,
            "x": px_pct,
            "y": py_pct,
        }
    )
    mgr.facade.engine.update_zones(safe_map, "device_pins", pins, None)
    mgr._rebuild_entity_watch_index()
    mgr._sync_ha_entities()
    await mgr.async_save()

    _ = ar.async_get(hass)
    return {
        "map_id": safe_map,
        "imported_image": bool(image_url),
        "image_url": image_url,
        "width_m": width_m,
        "height_m": height_m,
        "imported_rooms": len(room_zones),
    }
