"""Regression tests for 10-track swarm bug audit & XiaoAI Speaker Play Enhanced (xiaomi.wifispeaker.l05c)."""
from __future__ import annotations

import asyncio
from pathlib import Path
import struct
import sys
import time
from types import SimpleNamespace
import zlib

import pytest

ROOT = Path(__file__).resolve().parents[2]
for _p in (str(ROOT / "tests" / "ha" / "stubs"), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from custom_components.unihome.notify import UniHomeNotify  # noqa: E402
from custom_components.unihome.select import UniHomeSelect  # noqa: E402
from custom_components.unihome.spatial.discovery import discover_spatial_context  # noqa: E402
from custom_components.unihome.spatial.vacuum_map import (  # noqa: E402
    _extract_rooms_attr,
    _solve_slam_affine,
    async_build_floorplan_from_vacuum,
    parse_image_dimensions,
    sanitize_map_slug,
)
from custom_components.unihome.ws.spatial import ws_spatial_calibrate, ws_spatial_history  # noqa: E402
from homeassistant.core import State  # noqa: E402
from homeassistant.helpers import area_registry as ar, entity_registry as er  # noqa: E402
from tests.ha.conftest import FakeConnection, harness, hass, light_info  # noqa: E402,F401
from unihome.ble.bthome import BTHOME_V2_UUID16, parse_bthome  # noqa: E402
from unihome.core import bus as topics  # noqa: E402
from unihome.core.codes import CLOUD_UNSUPPORTED_CODES  # noqa: E402
from unihome.core.customizes.store import load_customizes  # noqa: E402
from unihome.core.hub import Hub  # noqa: E402
from unihome.core.native import get_native_core  # noqa: E402
from unihome.core.types import DeviceInfo, PropKey, TransportKind  # noqa: E402
from unihome.spatial.engine import SpatialHistoryRecorder, _PySpatialFallback  # noqa: E402
from unihome.transports.base import TransportError  # noqa: E402


async def _call_ws(fn, hass_inst, conn, msg):
    res = fn(hass_inst, conn, msg)
    if asyncio.iscoroutine(res):
        await res
    while conn.tasks:
        tasks = list(conn.tasks)
        conn.tasks.clear()
        await asyncio.gather(*tasks)


def _make_png(w: int = 8, h: int = 6) -> bytes:
    def _chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = _chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
    raw_rows = b"".join(b"\x00" + (b"\x0f\x17\x2a" * w) for _ in range(h))
    return b"\x89PNG\r\n\x1a\n" + ihdr + _chunk(b"IDAT", zlib.compress(raw_rows)) + _chunk(b"IEND", b"")


def test_xiaoai_l05c_customizes_and_cloud_unsupported_codes() -> None:
    assert {-704220008, -704040003, -704220035}.issubset(CLOUD_UNSUPPORTED_CODES)

    cust = load_customizes()
    for model in ("xiaomi.wifispeaker.l05c", "xiaomi.wifispeaker.l05b"):
        rule = cust.model_options(model)
        assert "play_loop_mode" in (rule.get("exclude_miot_properties") or [])
        assert "clock" in (rule.get("exclude_miot_services") or [])


async def test_xiaoai_l05c_notify_play_and_execute_directive_plus_select_mina_fallback(monkeypatch) -> None:
    calls: list[tuple[str, str, bool]] = []

    async def _fake_speaker_text(_hass, _rt, did: str, text: str, *, mode: str = "play", silent: bool = False):
        calls.append((did, f"{mode}:{text}", silent))
        return {"ok": True, "via": "mina"}

    import custom_components.unihome.services as svc_mod

    monkeypatch.setattr(svc_mod, "async_run_speaker_text", _fake_speaker_text)

    class _FakeSpec:
        def service(self, siid: int):
            if siid == 5:
                return SimpleNamespace(
                    name="intelligent-speaker",
                    actions={
                        1: SimpleNamespace(name="play-text"),
                        3: SimpleNamespace(name="execute-text-directive"),
                    },
                )
            return None

    rt = SimpleNamespace(
        hass=SimpleNamespace(),
        hub=SimpleNamespace(spec_for=lambda _did: _FakeSpec()),
        props={},
        entry=SimpleNamespace(entry_id="e1"),
        device_info=lambda _info: {},
        device_state=lambda _did: {},
        is_online=lambda _did: True,
        entity_id_for=lambda _did, _key: None,
        register_entity=lambda *a, **k: (lambda: None),
    )
    info = DeviceInfo(did="931889597", model="xiaomi.wifispeaker.l05c", name="次卧音箱")

    play_desc = SimpleNamespace(
        key="intelligent_speaker_play_text",
        platform="notify",
        name="Play Text",
        props={},
        roles={},
        actions={"notify": SimpleNamespace(siid=5, aiid=1)},
        options={"inputs": ["text"]},
        entity_category=None,
        icon=None,
        device_class=None,
        translation_key=None,
    )
    exec_desc = SimpleNamespace(
        key="intelligent_speaker_execute_text_directive",
        platform="notify",
        name="Execute Text Directive",
        props={},
        roles={},
        actions={"notify": SimpleNamespace(siid=5, aiid=3)},
        options={"inputs": ["text"], "upstream": {"silent_execution": True}},
        entity_category=None,
        icon=None,
        device_class=None,
        translation_key=None,
    )

    n_play = UniHomeNotify(rt, info, play_desc)
    n_exec = UniHomeNotify(rt, info, exec_desc)
    await n_play.async_send_message("晚上好")
    await n_exec.async_send_message("打开次卧灯")
    assert calls == [
        ("931889597", "play:晚上好", False),
        ("931889597", "execute:打开次卧灯", True),
    ]

    mina_loops: list[tuple[str, int]] = []

    async def _fake_mina_loop(_hass, _rt, did: str, code: int):
        mina_loops.append((did, code))
        return SimpleNamespace(device_id="mina-l05c")

    import custom_components.unihome.bridges.xiaoai as xa_mod

    monkeypatch.setattr(xa_mod, "async_try_mina_set_loop", _fake_mina_loop)

    sel_desc = SimpleNamespace(
        key="play_control_play_loop_mode",
        platform="select",
        name="播放循环模式",
        props={"value": SimpleNamespace(siid=3, piid=2)},
        roles={"value": SimpleNamespace(siid=3, piid=2)},
        actions={},
        options={"values": [(0, "单曲循环"), (1, "列表循环")]},
        entity_category=None,
        icon=None,
        device_class=None,
        translation_key=None,
    )
    sel = UniHomeSelect(rt, info, sel_desc)

    async def _fail_miot_set(_roles):
        raise TransportError("all paths failed (cloud_http: TransportError)")

    monkeypatch.setattr(sel, "async_set_roles", _fail_miot_set)
    monkeypatch.setattr(sel, "lookup_label", lambda _role, opt: 0 if opt == "单曲循环" else 1)
    monkeypatch.setattr(sel, "_spec_prop", lambda _role: SimpleNamespace(name="play-loop-mode"))
    await sel.async_select_option("单曲循环")
    assert mina_loops == [("931889597", 0)]
    assert sel._optimistic_code == 0


async def test_hub_local_liveness_blocks_false_offline_on_speaker_cloud_write_fail() -> None:
    did = "931889597"
    bus = topics.EventBus()

    class _FailingRouter:
        async def set_props(self, _items, **_kw):
            raise TransportError("all paths failed (cloud_http: TransportError)")

    class _LiveLanOrigin:
        def __init__(self) -> None:
            self.health = SimpleNamespace(connected=True)
            self._devs = {did: SimpleNamespace(online=True, last_seen=time.monotonic())}

    class _LiveCentralOrigin:
        def __init__(self) -> None:
            self.health = SimpleNamespace(connected=True)
            self._devices = {did: SimpleNamespace(online=True)}

    hub = Hub(bus, _FailingRouter(), validate=False)
    hub.start()
    lan_orig = _LiveLanOrigin()
    central_orig = _LiveCentralOrigin()
    dev_info = DeviceInfo(did=did, model="xiaomi.wifispeaker.l05c", name="次卧音箱", online=True)
    bus.publish(topics.DEVICES, topics.DevicesEvent(TransportKind.MIIO_LAN, [dev_info], origin=lan_orig))
    bus.publish(topics.AVAILABILITY, topics.AvailEvent(did, True, TransportKind.MIIO_LAN, origin=lan_orig))
    bus.publish(topics.AVAILABILITY, topics.AvailEvent(did, True, TransportKind.CENTRAL_MIPS, origin=central_orig))

    assert hub._has_live_local_online(did) is True
    for _ in range(3):
        with pytest.raises(TransportError):
            await hub.set_props(did, {(3, 2): 1})
    assert hub.devices[did].online is True
    hub.stop()


def test_discovery_presence_target_count_and_slam_90deg_rotation_and_security() -> None:
    fake_hass = SimpleNamespace(
        states=SimpleNamespace(
            _states={
                "sensor.bedroom_radar_presence_target_count": State("sensor.bedroom_radar_presence_target_count", "0"),
                "sensor.bedroom_radar_target_1_x": State("sensor.bedroom_radar_target_1_x", "1200"),
                "sensor.bedroom_radar_target_1_y": State("sensor.bedroom_radar_target_1_y", "2400"),
            },
            get=lambda eid: None,
            async_entity_ids=lambda: [
                "sensor.bedroom_radar_presence_target_count",
                "sensor.bedroom_radar_target_1_x",
                "sensor.bedroom_radar_target_1_y",
            ],
        ),
        data={},
    )
    ctx = discover_spatial_context(fake_hass, None)
    cand = next(c for c in ctx["radar_candidates"] if c["prefix"] == "bedroom_radar")
    assert cand["target_count_entity"] == "sensor.bedroom_radar_presence_target_count"

    assert sanitize_map_slug("../../outside_pwn") == "outside_pwn"
    vp8l = b"RIFF" + struct.pack("<I", 17) + b"WEBP" + b"VP8L" + struct.pack("<I", 5) + bytes([0x2F, 0x3F, 0x00, 0x0F, 0x00])
    assert len(vp8l) == 25
    assert parse_image_dimensions(vp8l) == (64, 61, ".webp")

    calib_90 = [
        {"vacuum": {"x": 0, "y": 0}, "map": {"x": 100, "y": 100}},
        {"vacuum": {"x": 4000, "y": 0}, "map": {"x": 100, "y": 300}},
        {"vacuum": {"x": 0, "y": 3000}, "map": {"x": 250, "y": 100}},
    ]
    wm, hm, to_pct, is_cal = _solve_slam_affine(calib_90, 400, 400)
    assert is_cal is True and abs(wm - 8.0) < 0.1 and abs(hm - 8.0) < 0.1
    px_pct, py_pct = to_pct(2000.0, 1500.0)
    assert abs(px_pct - 43.75) < 0.2 and abs(py_pct - 50.0) < 0.2

    rooms = _extract_rooms_attr({"segments": [{"id": 0, "name": "玄关", "seg_id": "bad_override"}]})
    assert rooms[0]["seg_id"] == "0" and rooms[0]["name"] == "玄关"


def test_rust_and_fallback_parity_bthome_and_history_cap() -> None:
    nc = get_native_core()
    # BTHome v2: 0x61 rotational_speed (u16=1500 rpm), 0x3B length-prefixed command (len=2, "on"), 0x81 hold_release (1)
    payload = bytes([0x40, 0x3A, 0x81, 0x3B, 0x01, 0x03, 0x05, 0x61, 0xDC, 0x05, 0x67, 0x41])
    frame = parse_bthome(BTHOME_V2_UUID16, payload, mac="AA:BB:CC:DD:EE:01")
    by_oid = {m.obj_id: m for m in frame.measurements}
    assert by_oid[0x3A].value == "hold_release"
    assert by_oid[0x61].value == 1500 and by_oid[0x61].unit == "rpm"
    assert by_oid[0x67].value == 65

    for eng in (nc.SpatialEngine(), _PySpatialFallback()):
        eng.upsert_radar("R1", {"map_group": "default"})
        assert eng.ingest_xy_frame("R1", [None, "unknown"], 50.0) == "link_lost"
        s = eng.solve_ruler_scale(20.0, 10.0, 20.0, 60.0, 3.75, 4.0 / 3.0)
        assert s is not None and abs(s - 10.0) < 1e-4

    rec = SpatialHistoryRecorder(min_interval_s=0.0, move_deadband_pct=0.0)
    rec.record_stream_payload({"maps": {"default": {"tracks": [{"id": "1", "x": None, "y": float("nan")}]}}}, 1.0)
    for idx in range(1198):
        rec.record_stream_payload({"maps": {"default": {"tracks": [{"id": "1", "x": float(idx % 90), "y": 25.0}]}}}, 10.0 + idx)
    q = rec.query("default", max_points=600)
    assert q["total_frames"] == 1199
    assert len(q["frames"]) <= 600


async def test_slam_rejects_corrupt_bytes_and_anisotropic_ws_ruler(hass, harness) -> None:
    area_reg = ar.async_get(hass)
    area_reg.async_create("主卧")
    ent_reg = er.async_get(hass)
    cam = ent_reg.async_get_or_create("camera", "roborock", "rr_map", suggested_object_id="rr_map")
    cam.device_id = "dev_rr"
    hass.states = SimpleNamespace(
        _states={"camera.rr_map": State("camera.rr_map", "idle", {"calibration_points": []})},
        get=lambda eid: hass.states._states.get(eid),
        async_entity_ids=lambda: ["camera.rr_map"],
    )
    harness.add(TransportKind.XIAOMIHUB, [light_info()])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data

    hass.data["_mock_vacuum_images"] = {"camera.rr_map": b"<html>not an image</html>"}
    with pytest.raises(ValueError):
        await async_build_floorplan_from_vacuum(hass, rt.spatial, map_id="../../escape", map_entity_id="camera.rr_map")

    hass.data["_mock_vacuum_images"] = {"camera.rr_map": _make_png(16, 12)}
    res = await async_build_floorplan_from_vacuum(hass, rt.spatial, map_id="../../escape", map_entity_id="camera.rr_map")
    assert res["map_id"] == "escape" and "/escape_slam_" in res["image_url"]

    conn = FakeConnection()
    await _call_ws(
        ws_spatial_calibrate,
        hass,
        conn,
        {"id": 50, "type": "unihome/spatial_calibrate", "mode": "ruler", "map_id": "escape", "x1": 10, "y1": 10, "x2": 10, "y2": 60, "real_meters": 4.5},
    )
    assert abs(conn.results[50]["width_m"] - 12.0) < 0.05
    assert abs(conn.results[50]["height_m"] - 9.0) < 0.05

    non_admin_conn = FakeConnection()
    non_admin_conn.user = SimpleNamespace(is_admin=False)
    ws_spatial_history(hass, non_admin_conn, {"id": 51, "type": "unihome/spatial_history", "map_id": "escape"})
    assert 51 in non_admin_conn.results
    ws_spatial_history(hass, non_admin_conn, {"id": 52, "type": "unihome/spatial_history", "map_id": "escape", "clear": True})
    assert non_admin_conn.errors[52][0] == "unauthorized"

    from custom_components.unihome import async_unload_entry

    assert await async_unload_entry(hass, entry) is True
