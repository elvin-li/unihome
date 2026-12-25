"""Comprehensive v1.1.1 tests: Spatial Radar Engine, Unified Floorplan, RMM Bridge, and Upstream Absorptions."""
from __future__ import annotations

import asyncio
import base64
import time
from pathlib import Path
import struct
import sys
import zlib

ROOT = Path(__file__).resolve().parents[2]
for _p in (str(ROOT / "tests" / "ha" / "stubs"), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from custom_components.unihome.ws import async_register_commands  # noqa: E402
from custom_components.unihome.ws.spatial import (  # noqa: E402
    ws_spatial_calibrate,
    ws_spatial_floorplan_upload,
    ws_spatial_history,
    ws_spatial_hw_sync,
    ws_spatial_import_rmm,
    ws_spatial_import_vacuum,
    ws_spatial_map_save,
    ws_spatial_radar_save,
    ws_spatial_status,
    ws_spatial_zone_save,
)
from homeassistant.helpers import area_registry as ar, entity_registry as er  # noqa: E402
from tests.ha.conftest import FakeConnection, harness, hass, light_info, spec_loader  # noqa: E402,F401
from unihome.ble.bthome import BTHOME_V2_UUID16, parse_bthome  # noqa: E402
from unihome.core.native import get_native_core  # noqa: E402
from unihome.core.types import TransportKind  # noqa: E402
from unihome.transports.gateway_root.converters import catalog as xg3_cat  # noqa: E402



async def _call_ws(fn, hass, conn, msg):
    res = fn(hass, conn, msg)
    if asyncio.iscoroutine(res):
        await res
    while conn.tasks:
        tasks = list(conn.tasks)
        conn.tasks.clear()
        await asyncio.gather(*tasks)

def _tiny_png_b64() -> str:
    def _chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = _chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 3, 8, 2, 0, 0, 0))
    raw_rows = b"".join(b"\x00" + (b"\x0f\x17\x2a" * 4) for _ in range(3))
    idat = _chunk(b"IDAT", zlib.compress(raw_rows))
    iend = _chunk(b"IEND", b"")
    png = b"\x89PNG\r\n\x1a\n" + ihdr + idat + iend
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")


def test_native_spatial_core_calibration_23gon_and_line_limits() -> None:
    nc = get_native_core()
    assert nc.CORE_BUILD_INFO["spatial_core"] is True
    assert set(nc.CORE_BUILD_INFO["smartcore_modules"]) == {"omni", "hap", "matter", "gemini"}

    eng = nc.SpatialEngine()
    eng.upsert_map("home_1f", {"floor_name": "1F", "width_m": 10.0, "height_m": 8.0}, {"ppm": 100.0})
    scale = eng.solve_ruler_scale(10.0, 20.0, 60.0, 20.0, 5.0)
    assert scale is not None and abs(scale - 10.0) < 1e-6

    # Anisotropic 5-spot calibration (scale_x=10, scale_y=12.5, rotation=180 deg, origin=(50, 10))
    eng.upsert_radar(
        "LivingLD2450",
        {
            "map_group": "home_1f",
            "layout": {"origin_x": 45.0, "origin_y": 15.0, "rotation": 170.0, "scale_x": 8.0, "scale_y": 8.0},
        },
    )
    spots_radar = [(0.0, 2.0), (1.5, 2.0), (-1.5, 2.5), (1.0, 3.6), (-1.2, 4.0)]
    pairs = []
    for rx, ry in spots_radar:
        # rot=180 => (-rx, -ry) ->wait: at rot=180, cos=-1, sin=0 => map_x = 50 + (-rx)*10, map_y = 10 + (-ry)*12.5
        # Use rot=0 forward facing down (+Y): map_x = 50 + rx*10, map_y = 10 + ry*12.5
        pairs.append([rx * 1000.0, ry * 1000.0, 50.0 + rx * 10.0, 10.0 + ry * 12.5])

    cal = eng.solve_radar_calibration(pairs, "LivingLD2450", False)
    assert cal is not None
    assert cal["rmse_m"] < 0.05
    assert cal["high_residual_warning"] is False
    assert abs(cal["origin_x"] - 50.0) < 0.2
    assert abs(cal["origin_y"] - 10.0) < 0.2
    assert abs(cal["scale_x"] - 10.0) < 0.2
    assert abs(cal["scale_y"] - 12.5) < 0.2

    # Apply calibrated pose and compile a 10-vertex polygon -> ESPHome 23-gon + 0x00C2 BLE frame
    eng.upsert_radar("LivingLD2450", {"layout": cal})
    eng.update_zones(
        "home_1f",
        "hw_detect_zones",
        [
            {
                "id": "hw_sofa",
                "name": "Sofa HW",
                "points": [[38.0, 22.0], [62.0, 22.0], [65.0, 48.0], [50.0, 55.0], [35.0, 48.0]],
            }
        ],
        "LivingLD2450",
    )
    hw = eng.compile_hardware_zones("LivingLD2450")
    assert hw is not None
    assert len(hw["esphome_polygons"]) == 1
    verts = hw["esphome_polygons"][0].split(";")
    assert 3 <= len(verts) <= 23
    assert hw["ble_00c2_hex"].startswith("fdfcfbfa1c00c200")
    assert hw["ble_00c2_hex"].endswith("04030201")
    assert len(bytes.fromhex(hw["ble_00c2_hex"])) == 38


    # Verify spatial is tucked under Advanced ($V), NOT in top-level primary nav ($O)
    panel_js = (ROOT / "custom_components" / "unihome" / "frontend" / "unihome-panel.js").read_text(encoding="utf-8")
    assert 'const $O=[["devices","devices"],["ecosystems","hub"]' in panel_js
    assert '["customizes","tune"],["spatial","radar"]' in panel_js

    # Verify cohesive spatial modules exist and contain zero CSS :has()
    for rel in (
        "rust/unihome_core/src/spatial.rs",
        "unihome/spatial/engine.py",
        "custom_components/unihome/spatial/discovery.py",
        "custom_components/unihome/spatial/entities.py",
        "custom_components/unihome/spatial/manager.py",
        "custom_components/unihome/spatial/vacuum_map.py",
        "custom_components/unihome/ws/spatial.py",
        "custom_components/unihome/frontend/spatial-view.js",
        "custom_components/unihome/frontend/spatial-view-canvas.js",
        "custom_components/unihome/frontend/unihome-spatial-card.js",
    ):
        p = ROOT / rel
        lines = p.read_text(encoding="utf-8").splitlines()
        assert len(lines) > 0, f"{rel} is unexpectedly empty"
        if rel.endswith(".js"):
            assert ":has(" not in p.read_text(encoding="utf-8"), f"{rel} uses forbidden CSS :has()"


def test_door_coupled_stationary_hold_and_3d_fall_offline_guard() -> None:
    nc = get_native_core()
    eng = nc.SpatialEngine()
    eng.upsert_map("study", {"floor_name": "Study"}, {"ppm": 100.0, "fall_detect_enabled": True})
    eng.upsert_radar(
        "Study3D",
        {
            "map_group": "study",
            "layout": {
                "origin_x": 50.0,
                "origin_y": 0.0,
                "rotation": 180.0,
                "scale_x": 10.0,
                "scale_y": 10.0,
                "mount_height_m": 2.4,
                "pitch_deg": 0.0,
            },
        },
    )
    eng.update_zones(
        "study",
        "include_zones",
        [{"id": "desk_room", "name": "Desk Room", "area_id": "study_area", "points": [[20.0, 10.0], [80.0, 10.0], [80.0, 80.0], [20.0, 80.0]]}],
        None,
    )
    eng.update_zones(
        "study",
        "stationary_zones",
        [{"id": "chair", "name": "Chair", "area_id": "study_area", "delay": 600.0, "points": [[40.0, 20.0], [60.0, 20.0], [60.0, 40.0], [40.0, 40.0]]}],
        None,
    )

    # Person sits on chair (0, 3000mm -> map (50, 30)) across several ticks to confirm track
    occ_seen = False
    for step in range(8):
        ts_now = 1000.0 + step * 0.5
        eng.ingest_points("Study3D", [(1, 0.0, 3000.0, 1100.0, 0.0, False)], ts_now)
        r_step = eng.tick(ts_now)
        if any(z["occupied"] for z in r_step["zone_deltas"]):
            occ_seen = True
    assert occ_seen is True

    # Radar loses stationary micro-motion while door stays closed -> Stationary Hold latches zone occupancy!
    eng.ingest_points("Study3D", [], 1004.0)
    rep_hold = eng.tick(1010.0)
    assert not any(not z["occupied"] for z in rep_hold["zone_deltas"])

    # Door opens then closes -> Stationary Hold fast-releases after grace window (~5s) instead of waiting 600s!
    eng.notify_door_event("binary_sensor.study_door", "study_area", True, 1011.0)
    eng.notify_door_event("binary_sensor.study_door", "study_area", False, 1012.0)
    released = False
    for dt in (1013.0, 1015.0, 1018.0, 1020.0):
        r_rel = eng.tick(dt)
        if any(z["zone_name"] == "Desk Room" and not z["occupied"] for z in r_rel["zone_deltas"]):
            released = True
    assert released is True

    # esphome#21734 "unknown" UART link loss marks radar offline & fall alert unavailable (no false alarm!)
    assert eng.ingest_xy_frame("Study3D", ["unknown", "unknown", "unknown"], 1025.0) == "link_lost"
    rep_off = eng.tick(1025.1)
    study_fall = next(f for f in rep_off["fall_deltas"] if f["map_group"] == "study")
    assert study_fall["available"] is False
    assert study_fall["is_fallen"] is False


def test_upstream_bthome_v2_0x62_0x67_and_xg3_catalog_additions() -> None:
    # BTHome v2 unencrypted (dev_info=0x40): 0xF0 metadata (2B) + 0x62 speed (i32 1_500_000 -> 1.5 m/s) + 0x67 progress (88%)
    payload = bytes([0x40, 0xF0, 0x01, 0x02]) + bytes([0x62]) + struct.pack("<i", 1_500_000) + bytes([0x67, 88])
    frame = parse_bthome(BTHOME_V2_UUID16, payload, mac="AA:BB:CC:DD:EE:FF")
    by_oid = {m.obj_id: m for m in frame.measurements}
    assert abs(by_oid[0x62].value - 1.5) < 1e-6 and by_oid[0x62].unit == "m/s"
    assert by_oid[0x67].value == 88 and by_oid[0x67].unit == "%"

    # XiaomiGateway3 PRs #1809 (dooya.motor.1545mc / 30198), #1784 (28245), #1803 (21608)
    assert xg3_cat.lookup("dooya.motor.1545mc") is not None
    assert xg3_cat.lookup(30198) is not None
    assert xg3_cat.lookup("28245") is not None
    assert xg3_cat.lookup("21608") is not None


async def test_spatial_manager_ws_floorplan_rmm_bridge_and_issue_fixes(hass, harness) -> None:
    from homeassistant.core import State

    class _FakeStates:
        def __init__(self) -> None:
            self._states: dict[str, State] = {}

        def async_set(self, eid: str, val: str, attrs: dict | None = None) -> None:
            self._states[eid] = State(eid, val, attrs)

        def get(self, eid: str) -> State | None:
            return self._states.get(eid)

        def async_entity_ids(self) -> list[str]:
            return list(self._states.keys())

    class _FakeBus:
        def __init__(self) -> None:
            self._listeners: dict[str, list] = {}

        def async_listen(self, ev_type: str, cb):
            lst = self._listeners.setdefault(ev_type, [])
            lst.append(cb)
            return lambda: lst.remove(cb) if cb in lst else None

        def async_listen_once(self, ev_type: str, cb):
            return self.async_listen(ev_type, cb)

        def async_fire(self, ev_type: str, data: dict) -> None:
            ev = type("Ev", (), {"data": data})()
            for cb in list(self._listeners.get(ev_type, ())):
                cb(ev)

    hass.states = _FakeStates()
    hass.bus = _FakeBus()
    text_calls: list[dict] = []

    async def _fake_set_text(call) -> None:
        text_calls.append(dict(call.data))

    hass.services.async_register("text", "set_value", _fake_set_text)

    area_reg = ar.async_get(hass)
    living = area_reg.async_create("客厅")
    ent_reg = er.async_get(hass)
    # Seed ESPHome LD2450 atomic xy + unfiltered button + 23-gon text + LD2410 moving_distance (RMM #12)
    for dom, obj_id in (
        ("sensor", "living_ld2450_target_1_xy"),
        ("sensor", "living_ld2450_target_2_xy"),
        ("button", "living_ld2450_xy_unfiltered"),
        ("text", "living_ld2450_zone_1"),
        ("sensor", "corridor_ld2410_moving_distance"),
    ):
        e = ent_reg.async_get_or_create(dom, "esphome", obj_id, suggested_object_id=obj_id)
        e.area_id = living.id
        hass.states.async_set(f"{dom}.{obj_id}", "NA" if dom == "sensor" else "")

    harness.add(TransportKind.XIAOMIHUB, [light_info()])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    async_register_commands(hass)
    rt = entry.runtime_data
    assert rt.spatial is not None

    conn = FakeConnection()
    ws_spatial_status(hass, conn, {"id": 1, "type": "unihome/spatial_status"})
    st = conn.results[1]
    assert st["native_rust"] is True
    cands = {c["prefix"]: c for c in st["discovery"]["radar_candidates"]}
    assert "living_ld2450" in cands and cands["living_ld2450"]["kind"] == "2d_xy"
    # Verify RMM Issue #12 fix: LD2410 with only _moving_distance is auto-discovered!
    assert "corridor_ld2410" in cands and cands["corridor_ld2410"]["kind"] == "1d_distance"

    # Upload PNG floorplan + adopt LD2450 + create detect zone (spawns dynamic binary_sensor & count sensor)
    await _call_ws(
        ws_spatial_floorplan_upload,
        hass,
        conn,
        {"id": 2, "type": "unihome/spatial_floorplan_upload", "map_id": "default", "filename": "1f.png", "data_b64": _tiny_png_b64()},
    )
    assert conn.results[2]["upload"]["image_url"].startswith("/unihome_static/floorplans/default_")

    await _call_ws(
        ws_spatial_map_save,
        hass,
        conn,
        {"id": 3, "type": "unihome/spatial_map_save", "map_id": "default", "meta": {"floor_name": "1F", "width_m": 10.0, "height_m": 8.0}},
    )
    await _call_ws(
        ws_spatial_radar_save,
        hass,
        conn,
        {
            "id": 4,
            "type": "unihome/spatial_radar_save",
            "radar_name": "客厅雷达",
            "node": {"map_group": "default", "layout": {"origin_x": 50.0, "origin_y": 10.0, "rotation": 180.0, "scale_x": 10.0, "scale_y": 10.0}},
            "binding": cands["living_ld2450"],
        },
    )
    await _call_ws(
        ws_spatial_zone_save,
        hass,
        conn,
        {
            "id": 5,
            "type": "unihome/spatial_zone_save",
            "map_id": "default",
            "zone_type": "include_zones",
            "zones": [{"id": "sofa_zone", "name": "Sofa", "area_id": living.id, "points": [[30.0, 15.0], [70.0, 15.0], [70.0, 60.0], [30.0, 60.0]]}],
        },
    )
    await _call_ws(
        ws_spatial_zone_save,
        hass,
        conn,
        {
            "id": 6,
            "type": "unihome/spatial_zone_save",
            "map_id": "default",
            "zone_type": "hw_detect_zones",
            "radar_name": "客厅雷达",
            "zones": [{"id": "hw1", "name": "HW1", "points": [[35.0, 20.0], [65.0, 20.0], [65.0, 50.0], [35.0, 50.0]]}],
        },
    )

    # Hardware 23-gon sync writes back to text.living_ld2450_zone_1
    await _call_ws(ws_spatial_hw_sync, hass, conn, {"id": 7, "type": "unihome/spatial_hw_sync", "radar_name": "客厅雷达"})
    assert "text.living_ld2450_zone_1" in conn.results[7]["pushed_targets"] and len(text_calls) == 1

    # Subscribe to RMM drop-in stream `rmm/stream` & feed live ESPHome atomic xy update
    rmm_handler = hass.data["_ws"]["rmm/stream"]
    rmm_handler(hass, conn, {"id": 8, "type": "rmm/stream"})
    assert 8 in conn.subscriptions

    hass.states.async_set("sensor.living_ld2450_target_1_xy", "0,2500")
    hass.bus.async_fire("state_changed", {"entity_id": "sensor.living_ld2450_target_1_xy"})
    t_base = time.time()
    for step in range(8):
        rt.spatial.facade.engine.ingest_xy_frame("客厅雷达", ["0,2500", "NA"], t_base + step * 0.5)
        rt.spatial._run_single_tick(t_base + step * 0.5)

    occ_ent = rt.spatial._occ_entities[("default", "Sofa")]
    cnt_ent = rt.spatial._cnt_entities[("default", "Sofa")]
    assert occ_ent.is_on is True
    assert cnt_ent.native_value == 1

    # Query 48h deadband trajectory history via both UniHome WS and RMM `rmm/history`
    ws_spatial_history(hass, conn, {"id": 9, "type": "unihome/spatial_history", "map_id": "default"})
    assert conn.results[9]["total_frames"] >= 1
    hass.data["_ws"]["rmm/history"](hass, conn, {"id": 10, "type": "rmm/history", "map_group": "default"})
    assert conn.results[10]["total_frames"] >= 1

    # Ruler calibration & RMM JSON import roundtrip
    await _call_ws(
        ws_spatial_calibrate,
        hass,
        conn,
        {"id": 11, "type": "unihome/spatial_calibrate", "mode": "ruler", "map_id": "default", "x1": 0, "y1": 0, "x2": 50, "y2": 0, "real_meters": 5.0},
    )
    assert abs(conn.results[11]["width_m"] - 10.0) < 0.05

    await _call_ws(
        ws_spatial_import_rmm,
        hass,
        conn,
        {
            "id": 12,
            "type": "unihome/spatial_import_rmm",
            "target_map": "default",
            "config_json": {"map_config": {"ppm": 120}, "radars": {"RMM_Bed": {"layout": {"origin_x": 25.0, "origin_y": 25.0, "rotation": 90.0, "scale": 12.0}}}},
        },
    )
    assert "RMM_Bed" in conn.results[12]["stream"]["radars"]


    # Verify single-layer blueprint SVG (zero double-rendered <polygon) & "*的家" filtering
    from unihome.spatial import auto_layout_rooms, generate_auto_floorplan_svg

    laid = auto_layout_rooms([{"area_id": "home_root", "name": "佳佳的家"}, {"area_id": "living", "name": "客厅"}])
    assert [r["name"] for r in laid] == ["客厅"]
    raw_svg = generate_auto_floorplan_svg(laid, floor_name="1F", as_data_uri=False)
    assert "<polygon" not in raw_svg

    # Verify Robot Vacuum SLAM floorplan builder (calibration_points + rooms + charger dock pin)
    vac_dev = ent_reg.async_get_or_create("vacuum", "dreame_vacuum", "dreame_x40", suggested_object_id="dreame_x40")
    cam_dev = ent_reg.async_get_or_create("camera", "dreame_vacuum", "dreame_x40_map", suggested_object_id="dreame_x40_map")
    vac_dev.device_id = "dev_dreame_1"
    cam_dev.device_id = "dev_dreame_1"
    hass.states.async_set("vacuum.dreame_x40", "docked", {"friendly_name": "追觅 X40"})
    hass.states.async_set(
        "camera.dreame_x40_map",
        "idle",
        {
            "friendly_name": "追觅 X40 地图",
            "calibration_points": [
                {"vacuum": {"x": 0, "y": 0}, "map": {"x": 0, "y": 0}},
                {"vacuum": {"x": 8000, "y": 0}, "map": {"x": 4, "y": 0}},
                {"vacuum": {"x": 0, "y": 6000}, "map": {"x": 0, "y": 3}},
            ],
            "rooms": {
                "1": {"name": "客厅", "x0": 500, "y0": 500, "x1": 4500, "y1": 3500},
                "2": {"name": "书房", "x0": 4600, "y0": 500, "x1": 7500, "y1": 3500},
            },
            "charger_position": {"x": 1000, "y": 1000},
        },
    )
    png_raw = base64.b64decode(_tiny_png_b64().split(",", 1)[1])
    hass.data["_mock_vacuum_images"] = {"camera.dreame_x40_map": png_raw}

    ws_spatial_status(hass, conn, {"id": 20, "type": "unihome/spatial_status"})
    vcands = conn.results[20]["discovery"]["vacuum_candidates"]
    assert len(vcands) >= 1 and vcands[0]["has_calibration"] is True and vcands[0]["room_count"] == 2

    await _call_ws(
        ws_spatial_import_vacuum,
        hass,
        conn,
        {"id": 21, "type": "unihome/spatial_import_vacuum", "map_id": "default", "source_id": vcands[0]["id"]},
    )
    vres = conn.results[21]["vacuum_import"]
    assert vres["imported_image"] is True
    assert vres["imported_rooms"] == 2
    assert abs(vres["width_m"] - 8.0) < 0.2 and abs(vres["height_m"] - 6.0) < 0.2
    def_zones = conn.results[21]["stream"]["maps"]["default"]["zones"]
    living_poly = next(r for r in def_zones["room_zones"] if r["name"] == "客厅")
    assert living_poly["area_id"] == living.id
    assert any(p["kind"] == "vacuum" for p in def_zones["device_pins"])

    conn.subscriptions.pop(8)()
    from custom_components.unihome import async_unload_entry
    assert await async_unload_entry(hass, entry) is True
