"""Auto-discovery of ESPHome/BLE/MIoT radars, HA areas, doors, and floorplan static HTTP views."""
from __future__ import annotations

import base64
import hashlib
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er

from .. import _util
from ..const import DOMAIN, PANEL_STATIC_URL

_MAX_FLOORPLAN_BYTES = 12 * 1024 * 1024
_SAFE_SLUG_RE = re.compile(r"[^a-zA-Z0-9._-]+")
_TARGET_XY_RE = re.compile(r"^sensor\.([a-z0-9_]+)_target_([1-5])_xy$")
_TARGET_AXIS_RE = re.compile(r"^sensor\.([a-z0-9_]+)_target_([1-5])_(x|y|z|speed|direction)$")
_DIST_1D_RE = re.compile(r"^sensor\.([a-z0-9_]+?)_(moving_distance|detection_distance|still_distance|distance)$")
_UNFILTERED_BTN_RE = re.compile(r"^button\.([a-z0-9_]+)_xy_unfiltered$")
_HW_POLY_TEXT_RE = re.compile(r"^text\.([a-z0-9_]+)_zone_([1-3])$")
_HW_RECT_NUM_RE = re.compile(r"^number\.([a-z0-9_]+)_(?:zone_?|z)([1-3])_(x1|y1|x2|y2)$")

_MIME_BY_EXT = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
}


def floorplan_storage_dir(hass: HomeAssistant) -> Path:
    cfg_dir = getattr(getattr(hass, "config", None), "config_dir", None)
    base = Path(cfg_dir) if cfg_dir else Path("/tmp/unihome_ha_cfg")
    return base / ".storage" / "unihome_floorplans"


_FORBIDDEN_SVG_TAGS = frozenset({
    "script",
    "foreignobject",
    "iframe",
    "frame",
    "frameset",
    "object",
    "embed",
    "applet",
    "audio",
    "video",
    "meta",
    "link",
    "base",
})


def _validate_safe_svg(raw: bytes) -> bool:
    """Reject XXE/DOCTYPE declarations, active scripting elements, event handlers, and unsafe URIs."""
    import xml.etree.ElementTree as ET

    low_head = raw[:4096].lower()
    if b"<!doctype" in low_head or b"<!entity" in low_head or b"<?xml-stylesheet" in low_head:
        return False
    try:
        text = raw.decode("utf-8")
        root = ET.fromstring(text)
    except (UnicodeDecodeError, ET.ParseError, RecursionError):
        return False
    root_local = root.tag.rsplit("}", 1)[-1].lower()
    if root_local != "svg":
        return False
    for elem in root.iter():
        local_tag = elem.tag.rsplit("}", 1)[-1].lower() if isinstance(elem.tag, str) else ""
        if local_tag in _FORBIDDEN_SVG_TAGS:
            return False
        for attr_k, attr_v in elem.attrib.items():
            local_attr = attr_k.rsplit("}", 1)[-1].lower()
            val_norm = "".join(str(attr_v).split()).lower()
            if local_attr.startswith("on"):
                return False
            if local_attr in ("href", "src", "action", "formaction") and (
                val_norm.startswith(("javascript:", "vbscript:", "data:text/html", "data:application/"))
            ):
                return False
            if "javascript:" in val_norm or "vbscript:" in val_norm or "expression(" in val_norm:
                return False
    return True


def _detect_image_ext_and_bytes(filename: str, data_b64: str) -> tuple[str, bytes]:
    raw_str = data_b64.strip()
    mime_hint = ""
    if raw_str.startswith("data:"):
        head, _, payload = raw_str.partition(",")
        mime_hint = head[5:].split(";")[0].strip().lower()
        if ";base64" in head.lower():
            raw = base64.b64decode(payload, validate=False)
        else:
            from urllib.parse import unquote

            raw = unquote(payload).encode("utf-8")
    else:
        raw = base64.b64decode(raw_str, validate=False)

    if not raw or len(raw) > _MAX_FLOORPLAN_BYTES:
        raise ValueError(f"Floorplan file size must be between 1B and {_MAX_FLOORPLAN_BYTES // (1024 * 1024)}MB")

    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png", raw
    if raw[:3] == b"\xff\xd8\xff":
        return ".jpg", raw
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return ".webp", raw
    head_txt = raw[:512].lstrip().lower()
    if b"<svg" in head_txt and _validate_safe_svg(raw):
        return ".svg", raw
    ext = Path(filename or "").suffix.lower()
    if mime_hint == "image/png" or ext == ".png":
        raise ValueError("Invalid PNG header")
    raise ValueError("Unsupported or unsafe floorplan image format (supported: PNG, JPG, WebP, safe SVG)")


def write_floorplan_atomic(storage_dir: Path, stored_name: str, raw: bytes) -> Path:
    """Atomically persist *raw* under *storage_dir*/*stored_name* after verifying directory containment."""
    if "/" in stored_name or "\\" in stored_name or ".." in stored_name:
        raise ValueError("Invalid floorplan storage destination")
    storage_dir.mkdir(parents=True, exist_ok=True)
    base_resolved = storage_dir.resolve()
    target = (base_resolved / stored_name).resolve()
    if target.parent != base_resolved:
        raise ValueError("Invalid floorplan storage destination")
    fd, tmp_name = tempfile.mkstemp(prefix=".fp_", dir=str(base_resolved))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
            fh.flush()
        os.replace(tmp_path, target)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return target


def save_floorplan_upload_sync(storage_dir: Path, map_id: str, filename: str, data_b64: str) -> dict[str, Any]:
    """Validate and persist an uploaded floorplan asset under ``.storage/unihome_floorplans``."""
    ext, raw = _detect_image_ext_and_bytes(filename, data_b64)
    safe_map = _SAFE_SLUG_RE.sub("_", (map_id or "default").strip()).strip("._") or "default"
    digest = hashlib.sha256(raw).hexdigest()[:10]
    stored_name = f"{safe_map}_{digest}{ext}"
    write_floorplan_atomic(storage_dir, stored_name, raw)
    return {
        "filename": stored_name,
        "size_bytes": len(raw),
        "mime_type": _MIME_BY_EXT[ext],
        "image_url": f"{PANEL_STATIC_URL}/floorplans/{stored_name}",
    }


def _is_regular_non_symlink(path: Path) -> bool:
    return path.is_file() and not path.is_symlink()


def ensure_spatial_http_views(hass: HomeAssistant, frontend_dir: Path) -> None:
    """Register `/unihome_static/floorplans/{filename}` and RMM Lovelace card fallback HTTP views."""
    http_obj = getattr(hass, "http", None)
    reg_fn = getattr(http_obj, "register_view", None)
    if not callable(reg_fn):
        return
    bucket = hass.data.setdefault(DOMAIN, {})
    if bucket.get("spatial_views_registered"):
        return
    from aiohttp import web
    from homeassistant.components.http import HomeAssistantView

    class UniHomeFloorplanView(HomeAssistantView):
        url = f"{PANEL_STATIC_URL}/floorplans/{{filename}}"
        name = "api:unihome:floorplan_asset"
        requires_auth = False

        async def get(self, request: Any, filename: str) -> web.StreamResponse:
            clean = Path(filename or "").name
            ext = Path(clean).suffix.lower()
            if not clean or clean != filename or ".." in clean or ext not in _MIME_BY_EXT:
                raise web.HTTPNotFound
            app = getattr(request, "app", None)
            hass_inst = (app.get("hass") if isinstance(app, dict) else None) or hass
            fpath = floorplan_storage_dir(hass_inst) / clean
            exists = await _util.run_blocking(hass_inst, _is_regular_non_symlink, fpath)
            if not exists:
                raise web.HTTPNotFound
            resp = web.FileResponse(fpath)
            resp.content_type = _MIME_BY_EXT[ext]
            resp.headers["Cache-Control"] = "public, max-age=86400"
            resp.headers["X-Content-Type-Options"] = "nosniff"
            if ext == ".svg":
                resp.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; img-src data:"
            return resp

    reg_fn(UniHomeFloorplanView())

    # Serve /radar_map_manager/radar-map-card.js fallback ONLY when radar_map_manager integration isn't loaded
    loaded_Set = getattr(getattr(hass, "config", None), "components", set()) or set()
    if "radar_map_manager" not in loaded_Set and "radar_map_manager" not in getattr(hass, "data", {}):
        class UniHomeRmmCardCompatView(HomeAssistantView):
            url = "/radar_map_manager/radar-map-card.js"
            name = "api:unihome:rmm_card_compat"
            requires_auth = False

            async def get(self, _request: Any) -> web.StreamResponse:
                card_path = frontend_dir / "unihome-spatial-card.js"
                if not await _util.run_blocking(hass, _is_regular_non_symlink, card_path):
                    raise web.HTTPNotFound
                resp = web.FileResponse(card_path)
                resp.content_type = "text/javascript"
                resp.charset = "utf-8"
                resp.headers["Cache-Control"] = "no-cache"
                return resp

        reg_fn(UniHomeRmmCardCompatView())

    bucket["spatial_views_registered"] = True


def discover_spatial_context(hass: HomeAssistant, rt: Any | None = None) -> dict[str, Any]:
    """Discover HA Areas, door sensors, 2D/3D/1D ESPHome radars, and UniHome BLE/MIoT sensors."""
    area_reg = ar.async_get(hass)
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)

    raw_areas = list(getattr(area_reg, "areas", {}).values()) if hasattr(area_reg, "areas") else []
    areas_by_id: dict[str, dict[str, Any]] = {}
    for a in raw_areas:
        aid = str(getattr(a, "id", "") or "")
        if not aid:
            continue
        areas_by_id[aid] = {
            "area_id": aid,
            "name": str(getattr(a, "name", "") or aid),
            "floor_id": str(getattr(a, "floor_id", "") or ""),
            "door_entities": [],
            "occupy_dids": [],
        }

    dev_area: dict[str, str] = {}
    dev_model: dict[str, str] = {}
    dev_name: dict[str, str] = {}
    raw_devs = getattr(dev_reg, "devices", {})
    for did, d in (raw_devs.items() if isinstance(raw_devs, dict) else []):
        dev_area[str(did)] = str(getattr(d, "area_id", "") or "")
        dev_model[str(did)] = str(getattr(d, "model", "") or "")
        dev_name[str(did)] = str(getattr(d, "name_by_user", None) or getattr(d, "name", "") or "")

    ent_area: dict[str, str] = {}
    ent_dev: dict[str, str] = {}
    raw_ents = getattr(ent_reg, "entities", {})
    for eid, e in (raw_ents.items() if isinstance(raw_ents, dict) else []):
        did = str(getattr(e, "device_id", "") or "")
        aid = str(getattr(e, "area_id", "") or "") or dev_area.get(did, "")
        ent_area[str(eid)] = aid
        ent_dev[str(eid)] = did

    states_obj = getattr(hass, "states", None)
    all_eids: list[str] = []
    if states_obj is not None:
        if hasattr(states_obj, "async_entity_ids"):
            all_eids = list(states_obj.async_entity_ids())
        elif hasattr(states_obj, "_states") and isinstance(states_obj._states, dict):
            all_eids = list(states_obj._states.keys())
    for eid in ent_area:
        if eid not in all_eids:
            all_eids.append(eid)

    prefixes: dict[str, dict[str, Any]] = {}

    def _bucket(pfx: str, eid: str) -> dict[str, Any]:
        b = prefixes.get(pfx)
        if b is None:
            did = ent_dev.get(eid, "")
            b = {
                "prefix": pfx,
                "radar_name": dev_name.get(did) or pfx.replace("_", " ").title(),
                "device_id": did,
                "area_id": ent_area.get(eid, ""),
                "model": dev_model.get(did, ""),
                "xy": {},
                "slots": {},
                "distances": {},
                "target_count_entity": "",
                "unfiltered_button": "",
                "hw_poly": {},
                "hw_rects": {},
            }
            prefixes[pfx] = b
        elif not b["area_id"] and ent_area.get(eid):
            b["area_id"] = ent_area[eid]
        return b

    doors: list[dict[str, str]] = []
    pending_target_counts: dict[str, str] = {}
    for eid in sorted(set(all_eids)):
        if eid.startswith("binary_sensor."):
            st = states_obj.get(eid) if states_obj is not None and hasattr(states_obj, "get") else None
            dc = str((getattr(st, "attributes", {}) or {}).get("device_class") or "")
            if dc in ("door", "opening") or eid.endswith(("_door", "_contact")):
                aid = ent_area.get(eid, "")
                doors.append({"entity_id": eid, "area_id": aid})
                if aid in areas_by_id and eid not in areas_by_id[aid]["door_entities"]:
                    areas_by_id[aid]["door_entities"].append(eid)
            continue

        if m := _TARGET_XY_RE.match(eid):
            _bucket(m.group(1), eid)["xy"][int(m.group(2))] = eid
        elif m := _TARGET_AXIS_RE.match(eid):
            slot = int(m.group(2))
            _bucket(m.group(1), eid)["slots"].setdefault(slot, {})[m.group(3)] = eid
        elif m := _DIST_1D_RE.match(eid):
            _bucket(m.group(1), eid)["distances"][m.group(2)] = eid
        elif m := _UNFILTERED_BTN_RE.match(eid):
            _bucket(m.group(1), eid)["unfiltered_button"] = eid
        elif m := _HW_POLY_TEXT_RE.match(eid):
            _bucket(m.group(1), eid)["hw_poly"][int(m.group(2))] = eid
        elif m := _HW_RECT_NUM_RE.match(eid):
            _bucket(m.group(1), eid)["hw_rects"].setdefault(int(m.group(2)), {})[m.group(3)] = eid
        elif eid.startswith("sensor.") and eid.endswith(("_presence_target_count", "_target_count")):
            stem = eid[len("sensor."):]
            is_pres = stem.endswith("_presence_target_count")
            pfx = stem[:-len("_presence_target_count")] if is_pres else stem[:-len("_target_count")]
            if pfx and (pfx not in pending_target_counts or is_pres):
                pending_target_counts[pfx] = eid

    for pfx, tce in pending_target_counts.items():
        if pfx in prefixes:
            prefixes[pfx]["target_count_entity"] = tce

    candidates: list[dict[str, Any]] = []
    for pfx, b in sorted(prefixes.items()):
        has_xy = bool(b["xy"])
        valid_slots = {s: d for s, d in b["slots"].items() if "x" in d and "y" in d}
        has_3d = any("z" in d for d in valid_slots.values())
        has_1d = bool(b["distances"]) and not has_xy and not valid_slots
        if not (has_xy or valid_slots or has_1d):
            continue
        kind = "3d_split" if has_3d else "2d_xy" if has_xy else "2d_split" if valid_slots else "1d_distance"
        # Prefer moving_distance / detection_distance / distance (fixes RMM Issue #12)
        dist_eid = (
            b["distances"].get("detection_distance")
            or b["distances"].get("moving_distance")
            or b["distances"].get("distance")
            or ""
        )
        candidates.append(
            {
                "id": pfx,
                "radar_name": b["radar_name"],
                "prefix": pfx,
                "kind": kind,
                "area_id": b["area_id"],
                "device_id": b["device_id"],
                "model": b["model"] or ("HLK-LD6004" if has_3d else "HLK-LD2450" if (has_xy or valid_slots) else "HLK-LD2410"),
                "xy_entities": [b["xy"][k] for k in sorted(b["xy"])],
                "split_slots": [
                    {"slot": k, **valid_slots[k]}
                    for k in sorted(valid_slots)
                ],
                "distance_entity": dist_eid,
                "distance_entities": list(b["distances"].values()),
                "target_count_entity": b["target_count_entity"],
                "unfiltered_button": b["unfiltered_button"],
                "hw_poly_entities": [b["hw_poly"][k] for k in sorted(b["hw_poly"])],
                "hw_rect_entities": [b["hw_rects"][k] for k in sorted(b["hw_rects"]) if len(b["hw_rects"][k]) == 4],
            }
        )

    unihome_devices: list[dict[str, Any]] = []
    if rt is not None:
        stack_devs = getattr(getattr(rt, "stack", None), "devices", {}) or {}
        for did, info in (stack_devs.items() if isinstance(stack_devs, dict) else []):
            model = str(getattr(info, "model", "") or "")
            name = str(getattr(info, "name", "") or did)
            room = str(getattr(info, "room", "") or "")
            mlow = model.lower()
            unihome_devices.append({"did": str(did), "name": name, "model": model, "room": room})
            if "occupy" in mlow or "radar" in mlow or "presence" in mlow:
                candidates.append(
                    {
                        "id": f"uh_{did}",
                        "radar_name": name,
                        "prefix": f"uh_{did}",
                        "kind": "1d_miot",
                        "did": str(did),
                        "area_id": room,
                        "model": model,
                        "xy_entities": [],
                        "split_slots": [],
                        "distance_entity": "",
                        "distance_entities": [],
                        "target_count_entity": "",
                        "unfiltered_button": "",
                        "hw_poly_entities": [],
                        "hw_rect_entities": [],
                    }
                )

    return {
        "areas": list(areas_by_id.values()),
        "doors": doors,
        "radar_candidates": candidates,
        "unihome_devices": unihome_devices[:300],
    }
