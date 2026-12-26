"""Admin WebSocket endpoints for the UniHome Spatial Radar & Floorplan Studio."""
from __future__ import annotations

import json
import math
import re
from typing import Any

from homeassistant.core import HomeAssistant
import voluptuous as vol

from unihome.spatial import auto_layout_rooms, generate_auto_floorplan_svg

from .. import _util
from ..core.redact import scrub
from ..spatial.discovery import floorplan_storage_dir
from ..spatial.manager import SpatialRadarManager, get_spatial_manager
from ..spatial.vacuum_map import async_build_floorplan_from_vacuum, sanitize_map_slug
from .common import _runtime, make_ws_cmd

_MAX_B64_CHARS = 18 * 1024 * 1024
_MAX_JSON_CHARS = 2 * 1024 * 1024


def _err_msg(exc: BaseException) -> str:
    return scrub(str(exc))[:200]


def _pos_finite(val: Any, field: str, lo: float = 0.5, hi: float = 500.0) -> float:
    if isinstance(val, bool):
        raise ValueError(f"{field} must be a positive finite number")
    num = float(val)
    if not math.isfinite(num) or not (lo <= num <= hi):
        raise ValueError(f"{field} must be between {lo} and {hi}")
    return num


def _norm_meta(meta: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(meta, dict):
        return None
    out = dict(meta)
    if "floor_name" in out and "title" not in out:
        out["title"] = str(out["floor_name"])[:128]
    if "image_url" in out and "bg_image" not in out:
        out["bg_image"] = str(out["image_url"])
    if "width_m" in out:
        wm = _pos_finite(out["width_m"], "width_m")
        out["width_m"] = wm
        out.setdefault("physical_width_m", wm)
    if "physical_width_m" in out:
        out["physical_width_m"] = _pos_finite(out["physical_width_m"], "physical_width_m")
    if "height_m" in out:
        hm = _pos_finite(out["height_m"], "height_m")
        out["height_m"] = hm
        out.setdefault("physical_height_m", hm)
    if "physical_height_m" in out:
        out["physical_height_m"] = _pos_finite(out["physical_height_m"], "physical_height_m")
    if "aspect_ratio" in out:
        out["aspect_ratio"] = _pos_finite(out["aspect_ratio"], "aspect_ratio", lo=0.1, hi=20.0)
    return out


def _need_mgr(hass: HomeAssistant, connection: Any, msg: dict[str, Any]) -> SpatialRadarManager | None:
    mgr = get_spatial_manager(hass)
    if mgr is not None:
        return mgr
    rt = _runtime(hass)
    if rt is not None and getattr(rt, "spatial", None) is not None:
        return rt.spatial
    connection.send_error(msg["id"], "not_loaded", "UniHome spatial engine is not loaded")
    return None


@make_ws_cmd("unihome/spatial_status")
def ws_spatial_status(hass: HomeAssistant, connection: Any, msg: dict[str, Any]) -> None:
    mgr = _need_mgr(hass, connection, msg)
    if mgr is None:
        return
    connection.send_result(msg["id"], mgr.status_dict())


@make_ws_cmd(
    "unihome/spatial_map_save",
    {
        vol.Required("map_id"): str,
        vol.Optional("meta"): vol.Any(dict, None),
        vol.Optional("config"): vol.Any(dict, None),
        vol.Optional("auto_generate_svg", default=False): bool,
        vol.Optional("auto_seed_rooms", default=False): bool,
    },
    is_async=True,
)
async def ws_spatial_map_save(hass: HomeAssistant, connection: Any, msg: dict[str, Any]) -> None:
    mgr = _need_mgr(hass, connection, msg)
    if mgr is None:
        return
    try:
        mid = sanitize_map_slug(msg["map_id"])
        meta = _norm_meta(msg.get("meta"))
        cfg = dict(msg["config"]) if isinstance(msg.get("config"), dict) else None
        mgr.facade.engine.upsert_map(mid, meta, cfg)
        if msg.get("auto_seed_rooms"):
            ctx = mgr.status_dict()["discovery"]
            rooms = auto_layout_rooms(ctx["areas"])
            if rooms:
                mgr.facade.engine.update_zones(mid, "room_zones", rooms, None)
        if msg.get("auto_generate_svg"):
            cur_map = ((mgr.facade.engine.stream_payload().get("maps") or {}).get(mid) or {})
            cur_meta = cur_map.get("meta") or {}
            cur_rooms = (cur_map.get("zones") or {}).get("room_zones") or []
            svg_uri = generate_auto_floorplan_svg(
                cur_rooms,
                floor_name=str(cur_meta.get("title") or cur_meta.get("floor_name") or mid),
                width_m=float(cur_meta.get("physical_width_m") or cur_meta.get("width_m") or 12.0),
                height_m=float(cur_meta.get("physical_height_m") or cur_meta.get("height_m") or 9.0),
            )
            mgr.facade.engine.upsert_map(mid, {"bg_image": svg_uri, "image_url": svg_uri}, None)
        mgr._sync_ha_entities()
        await mgr.async_save()
        connection.send_result(msg["id"], mgr.status_dict())
    except Exception as exc:
        connection.send_error(msg["id"], "spatial_map_save_failed", _err_msg(exc))


@make_ws_cmd(
    "unihome/spatial_map_delete",
    {vol.Required("map_id"): str},
    is_async=True,
)
async def ws_spatial_map_delete(hass: HomeAssistant, connection: Any, msg: dict[str, Any]) -> None:
    mgr = _need_mgr(hass, connection, msg)
    if mgr is None:
        return
    try:
        mid = sanitize_map_slug(msg["map_id"])
        deleted = mgr.facade.engine.delete_map(mid)
        mgr.facade.history.clear(mid)
        if deleted:
            sdir = floorplan_storage_dir(hass)

            def _cleanup_assets() -> None:
                if sdir.is_dir():
                    pat = re.compile(rf"^{re.escape(mid)}_(?:slam_)?[0-9a-f]+\.[a-z0-9]+$")
                    for f in sdir.glob(f"{mid}_*"):
                        if f.is_file() and not f.is_symlink() and pat.match(f.name):
                            f.unlink(missing_ok=True)

            await _util.run_blocking(hass, _cleanup_assets)
        mgr._sync_ha_entities()
        await mgr.async_save()
        connection.send_result(msg["id"], {"deleted": deleted, **mgr.status_dict()})
    except Exception as exc:
        connection.send_error(msg["id"], "spatial_map_delete_failed", _err_msg(exc))


@make_ws_cmd(
    "unihome/spatial_floorplan_upload",
    {
        vol.Required("map_id"): str,
        vol.Required("filename"): str,
        vol.Required("data_b64"): str,
    },
    is_async=True,
)
async def ws_spatial_floorplan_upload(hass: HomeAssistant, connection: Any, msg: dict[str, Any]) -> None:
    mgr = _need_mgr(hass, connection, msg)
    if mgr is None:
        return
    try:
        b64 = str(msg["data_b64"])
        if len(b64) > _MAX_B64_CHARS:
            raise ValueError("Uploaded floorplan payload exceeds maximum allowed size")
        res = await mgr.async_upload_floorplan(
            sanitize_map_slug(msg["map_id"]),
            str(msg["filename"])[:128],
            b64,
        )
        connection.send_result(msg["id"], {"upload": res, **mgr.status_dict()})
    except Exception as exc:
        connection.send_error(msg["id"], "floorplan_upload_failed", _err_msg(exc))


@make_ws_cmd(
    "unihome/spatial_radar_save",
    {
        vol.Required("radar_name"): str,
        vol.Optional("node", default=dict): dict,
        vol.Optional("binding"): vol.Any(dict, None),
    },
    is_async=True,
)
async def ws_spatial_radar_save(hass: HomeAssistant, connection: Any, msg: dict[str, Any]) -> None:
    mgr = _need_mgr(hass, connection, msg)
    if mgr is None:
        return
    rname = str(msg["radar_name"]).strip()[:128]
    if not rname:
        connection.send_error(msg["id"], "invalid_radar", "radar_name cannot be empty")
        return
    try:
        await mgr.async_upsert_radar_with_binding(
            rname,
            dict(msg.get("node") or {}),
            dict(msg["binding"]) if isinstance(msg.get("binding"), dict) else None,
        )
        connection.send_result(msg["id"], mgr.status_dict())
    except Exception as exc:
        connection.send_error(msg["id"], "spatial_radar_save_failed", _err_msg(exc))


@make_ws_cmd(
    "unihome/spatial_radar_delete",
    {vol.Required("radar_name"): str},
    is_async=True,
)
async def ws_spatial_radar_delete(hass: HomeAssistant, connection: Any, msg: dict[str, Any]) -> None:
    mgr = _need_mgr(hass, connection, msg)
    if mgr is None:
        return
    try:
        rname = str(msg["radar_name"]).strip()
        removed = mgr.facade.engine.remove_radar(rname)
        mgr._bindings.pop(rname, None)
        mgr._rebuild_entity_watch_index()
        mgr._sync_ha_entities()
        await mgr.async_save()
        connection.send_result(msg["id"], {"removed": removed, **mgr.status_dict()})
    except Exception as exc:
        connection.send_error(msg["id"], "spatial_radar_delete_failed", _err_msg(exc))


@make_ws_cmd(
    "unihome/spatial_zone_save",
    {
        vol.Optional("map_id", default="default"): str,
        vol.Required("zone_type"): str,
        vol.Required("zones"): list,
        vol.Optional("radar_name"): vol.Any(str, None),
    },
    is_async=True,
)
async def ws_spatial_zone_save(hass: HomeAssistant, connection: Any, msg: dict[str, Any]) -> None:
    mgr = _need_mgr(hass, connection, msg)
    if mgr is None:
        return
    try:
        mid = sanitize_map_slug(msg.get("map_id") or "default")
        rname = str(msg.get("radar_name") or "").strip() or None
        mgr.facade.engine.update_zones(mid, str(msg["zone_type"]), list(msg["zones"]), rname)
        mgr._rebuild_entity_watch_index()
        mgr._sync_ha_entities()
        await mgr.async_save()
        connection.send_result(msg["id"], mgr.status_dict())
    except Exception as exc:
        connection.send_error(msg["id"], "spatial_zone_save_failed", _err_msg(exc))


@make_ws_cmd(
    "unihome/spatial_calibrate",
    {
        vol.Required("mode"): vol.In(("ruler", "pose")),
        vol.Optional("map_id", default="default"): str,
        vol.Optional("radar_name"): vol.Any(str, None),
        vol.Optional("x1"): vol.Any(int, float),
        vol.Optional("y1"): vol.Any(int, float),
        vol.Optional("x2"): vol.Any(int, float),
        vol.Optional("y2"): vol.Any(int, float),
        vol.Optional("real_meters"): vol.Any(int, float),
        vol.Optional("pairs", default=list): list,
        vol.Optional("lock_origin", default=False): bool,
        vol.Optional("apply", default=True): bool,
    },
    is_async=True,
)
async def ws_spatial_calibrate(hass: HomeAssistant, connection: Any, msg: dict[str, Any]) -> None:
    mgr = _need_mgr(hass, connection, msg)
    if mgr is None:
        return
    try:
        if msg["mode"] == "ruler":
            missing = [k for k in ("x1", "y1", "x2", "y2", "real_meters") if k not in msg or msg[k] is None]
            if missing:
                connection.send_error(msg["id"], "invalid_ruler", f"Missing ruler fields: {', '.join(missing)}")
                return
            raw_ruler = (msg["x1"], msg["y1"], msg["x2"], msg["y2"], msg["real_meters"])
            if any(isinstance(v, bool) for v in raw_ruler):
                connection.send_error(msg["id"], "invalid_ruler", "Ruler coordinates must be finite numbers")
                return
            x1, y1, x2, y2, rm = (float(v) for v in raw_ruler)
            if not all(math.isfinite(v) for v in (x1, y1, x2, y2, rm)) or rm <= 0.01:
                connection.send_error(msg["id"], "invalid_ruler", "Ruler coordinates must be finite and real_meters > 0.01")
                return
            mid = sanitize_map_slug(msg.get("map_id") or "default")
            cur_map = ((mgr.facade.engine.stream_payload().get("maps") or {}).get(mid) or {})
            cmeta = cur_map.get("meta") or {}
            wpx = float(cmeta.get("width_px") or 1200.0)
            hpx = float(cmeta.get("height_px") or 900.0)
            aspect = float(cmeta.get("aspect_ratio") or (wpx / max(hpx, 1.0)))
            if not math.isfinite(aspect) or aspect <= 0.05:
                aspect = 1.3333
            try:
                pct_per_m = mgr.facade.engine.solve_ruler_scale(x1, y1, x2, y2, rm, aspect)
            except TypeError:
                pct_per_m = mgr.facade.engine.solve_ruler_scale(x1, y1, x2, y2, rm)
            if pct_per_m is None or not math.isfinite(float(pct_per_m)) or float(pct_per_m) <= 1e-6:
                connection.send_error(msg["id"], "invalid_ruler", "Ruler points are degenerate or distance <= 0")
                return
            width_m = round(max(1.0, min(200.0, 100.0 / float(pct_per_m))), 3)
            height_m = round(max(1.0, min(200.0, width_m / max(aspect, 0.2))), 3)
            if msg.get("apply", True):
                mgr.facade.engine.upsert_map(
                    mid,
                    {"physical_width_m": width_m, "physical_height_m": height_m, "width_m": width_m, "height_m": height_m},
                    None,
                )
                await mgr.async_save()
            connection.send_result(
                msg["id"],
                {
                    "scale_pct_per_m": round(float(pct_per_m), 4),
                    "width_m": width_m,
                    "height_m": height_m,
                    **mgr.status_dict(),
                },
            )
            return

        rname = str(msg.get("radar_name") or "").strip() or None
        raw_pairs: list[list[float]] = []
        for p in msg.get("pairs") or []:
            if isinstance(p, (list, tuple)) and len(p) >= 4 and not any(isinstance(p[i], bool) for i in range(4)):
                quad = [float(p[0]), float(p[1]), float(p[2]), float(p[3])]
                if all(math.isfinite(v) for v in quad):
                    raw_pairs.append(quad)
        solved = mgr.facade.engine.solve_radar_calibration(raw_pairs, rname, bool(msg.get("lock_origin", False)))
        if not isinstance(solved, dict):
            connection.send_error(msg["id"], "calibration_failed", "Need at least 2 non-collinear calibration spots")
            return
        if msg.get("apply", True) and rname:
            await mgr.async_upsert_radar_with_binding(
                rname,
                {
                    "layout": {
                        "origin_x": solved["origin_x"],
                        "origin_y": solved["origin_y"],
                        "rotation": solved["rotation"],
                        "scale_x": solved["scale_x"],
                        "scale_y": solved["scale_y"],
                        "mirror_x": solved["mirror_x"],
                    }
                },
            )
        connection.send_result(msg["id"], {"calibration": solved, **mgr.status_dict()})
    except Exception as exc:
        connection.send_error(msg["id"], "spatial_calibrate_failed", _err_msg(exc))


@make_ws_cmd(
    "unihome/spatial_hw_sync",
    {vol.Required("radar_name"): str},
    is_async=True,
)
async def ws_spatial_hw_sync(hass: HomeAssistant, connection: Any, msg: dict[str, Any]) -> None:
    mgr = _need_mgr(hass, connection, msg)
    if mgr is None:
        return
    try:
        res = await mgr.async_sync_hardware_zones(str(msg["radar_name"]).strip())
        connection.send_result(msg["id"], res)
    except Exception as exc:
        connection.send_error(msg["id"], "spatial_hw_sync_failed", _err_msg(exc))


@make_ws_cmd(
    "unihome/spatial_import_rmm",
    {
        vol.Required("config_json"): vol.Any(str, dict),
        vol.Optional("target_map"): vol.Any(str, None),
    },
    is_async=True,
)
async def ws_spatial_import_rmm(hass: HomeAssistant, connection: Any, msg: dict[str, Any]) -> None:
    mgr = _need_mgr(hass, connection, msg)
    if mgr is None:
        return
    try:
        raw = msg["config_json"]
        txt = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
        if len(txt) > _MAX_JSON_CHARS:
            raise ValueError("RMM config JSON exceeds 2MB size limit")
        tmap = sanitize_map_slug(msg["target_map"]) if msg.get("target_map") else None
        mgr.facade.engine.import_rmm_json(txt, tmap)
        mgr._sync_ha_entities()
        if mgr.facade.engine.stream_payload().get("radars"):
            mgr._ensure_rmm_services()
            mgr._ensure_tick_task()
        await mgr.async_save()
        connection.send_result(msg["id"], mgr.status_dict())
    except Exception as exc:
        connection.send_error(msg["id"], "spatial_import_rmm_failed", _err_msg(exc))


@make_ws_cmd("unihome/spatial_export_rmm")
def ws_spatial_export_rmm(hass: HomeAssistant, connection: Any, msg: dict[str, Any]) -> None:
    mgr = _need_mgr(hass, connection, msg)
    if mgr is None:
        return
    connection.send_result(msg["id"], {"snapshot_json": mgr.facade.engine.dump_snapshot_json()})


@make_ws_cmd(
    "unihome/spatial_history",
    {
        vol.Optional("map_id", default="default"): str,
        vol.Optional("start_ts"): vol.Any(int, float, None),
        vol.Optional("end_ts"): vol.Any(int, float, None),
        vol.Optional("max_points", default=1200): int,
        vol.Optional("clear", default=False): bool,
    },
    require_admin=False,
)
def ws_spatial_history(hass: HomeAssistant, connection: Any, msg: dict[str, Any]) -> None:
    mgr = _need_mgr(hass, connection, msg)
    if mgr is None:
        return
    try:
        mid = sanitize_map_slug(msg.get("map_id") or "default")
        user = getattr(connection, "user", None)
        is_admin = bool(user is not None and getattr(user, "is_admin", False))
        if msg.get("clear"):
            if not is_admin:
                connection.send_error(msg["id"], "unauthorized", "Admin privileges required to clear history")
                return
            mgr.facade.history.clear(mid)
            mgr.facade.engine.reset_history()
        raw_cap = msg.get("max_points")
        if isinstance(raw_cap, bool):
            connection.send_error(msg["id"], "spatial_history_failed", "max_points must be an integer")
            return
        cap = max(1, min(5000, int(1200 if raw_cap is None else raw_cap)))
        s_ts, e_ts = msg.get("start_ts"), msg.get("end_ts")
        for label, ts in (("start_ts", s_ts), ("end_ts", e_ts)):
            if ts is not None and (isinstance(ts, bool) or not math.isfinite(float(ts))):
                connection.send_error(msg["id"], "spatial_history_failed", f"{label} must be a finite timestamp")
                return
        res = mgr.facade.history.query(mid, s_ts, e_ts, cap)
        if not is_admin:
            res = _scrub_spatial_for_viewer(res)
        connection.send_result(msg["id"], res)
    except Exception as exc:
        connection.send_error(msg["id"], "spatial_history_failed", _err_msg(exc))


@make_ws_cmd(
    "unihome/spatial_import_vacuum",
    {
        vol.Optional("map_id", default="default"): str,
        vol.Optional("source_id", default=""): str,
        vol.Optional("vacuum_entity_id", default=""): str,
        vol.Optional("map_entity_id", default=""): str,
        vol.Optional("replace_rooms", default=True): bool,
    },
    is_async=True,
)
async def ws_spatial_import_vacuum(hass: HomeAssistant, connection: Any, msg: dict[str, Any]) -> None:
    mgr = _need_mgr(hass, connection, msg)
    if mgr is None:
        return
    try:
        res = await async_build_floorplan_from_vacuum(
            hass,
            mgr,
            map_id=sanitize_map_slug(msg.get("map_id") or "default"),
            source_id=str(msg.get("source_id") or "").strip(),
            vacuum_entity_id=str(msg.get("vacuum_entity_id") or "").strip(),
            map_entity_id=str(msg.get("map_entity_id") or "").strip(),
            replace_rooms=bool(msg.get("replace_rooms", True)),
        )
        connection.send_result(msg["id"], {"vacuum_import": res, **mgr.status_dict()})
    except Exception as exc:
        connection.send_error(msg["id"], "spatial_import_vacuum_failed", _err_msg(exc))


_SENSITIVE_SPATIAL_KEYS = frozenset(
    {
        "token",
        "password",
        "passwd",
        "passphrase",
        "secret",
        "client_secret",
        "api_key",
        "apikey",
        "ai_api_key",
        "app_key",
        "appkey",
        "net_key",
        "netkey",
        "bindkey",
        "bind_key",
        "bindkeys",
        "ble_bindkeys",
        "beaconkey",
        "local_key",
        "localkey",
        "link_key",
        "encryption_key",
        "private_key",
        "key_pem",
        "ssh_key",
        "psk",
        "noise_psk",
        "access_token",
        "refresh_token",
        "service_token",
        "servicetoken",
        "ssecurity",
        "passtoken",
        "pass_token",
        "cookie",
        "cookies",
        "authorization",
        "auth",
        "pincode",
        "passcode",
        "setup_payload",
        "rtsp",
        "rtsp_url",
        "stream_url",
    }
)


def _scrub_spatial_for_viewer(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {
            k: ("***" if str(k).lower() in _SENSITIVE_SPATIAL_KEYS else _scrub_spatial_for_viewer(v))
            for k, v in obj.items()
        }
    if isinstance(obj, (list, tuple)):
        return [_scrub_spatial_for_viewer(item) for item in obj]
    if isinstance(obj, str) and not obj.startswith("data:") and ("://" in obj or "bearer " in obj.lower()):
        return scrub(obj)
    return obj


@make_ws_cmd("unihome/spatial_stream", require_admin=False)
def ws_spatial_stream(hass: HomeAssistant, connection: Any, msg: dict[str, Any]) -> None:
    from homeassistant.components import websocket_api

    mgr = _need_mgr(hass, connection, msg)
    if mgr is None:
        return
    mid = msg["id"]
    user = getattr(connection, "user", None)
    is_admin = bool(user is not None and getattr(user, "is_admin", False))
    init_payload = mgr.facade.engine.stream_payload()
    if not is_admin:
        init_payload = _scrub_spatial_for_viewer(init_payload)
    connection.send_result(mid, init_payload)
    connection.subscriptions[mid] = mgr.subscribe_stream(
        lambda payload: connection.send_message(
            websocket_api.event_message(
                mid,
                {"data": payload if is_admin else _scrub_spatial_for_viewer(payload)},
            )
        )
    )


SPATIAL_COMMANDS = (
    ws_spatial_status,
    ws_spatial_map_save,
    ws_spatial_map_delete,
    ws_spatial_floorplan_upload,
    ws_spatial_radar_save,
    ws_spatial_radar_delete,
    ws_spatial_zone_save,
    ws_spatial_calibrate,
    ws_spatial_hw_sync,
    ws_spatial_import_rmm,
    ws_spatial_import_vacuum,
    ws_spatial_export_rmm,
    ws_spatial_history,
    ws_spatial_stream,
)
