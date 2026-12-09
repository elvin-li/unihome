"""R20 Lane 3: Home Assistant camera platform and core camera entity mapping."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
import sys
from typing import Any

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT / "tests" / "ha" / "stubs"), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from custom_components.unihome import camera as camera_mod  # noqa: E402
from custom_components.unihome.camera import UniHomeCamera  # noqa: E402
from custom_components.unihome.const import PLATFORMS  # noqa: E402
from homeassistant.components.camera import CameraEntityFeature  # noqa: E402
from tests.entities import specs as entity_specs  # noqa: E402
from tests.ha.conftest import (  # noqa: E402
    DOMAIN,
    harness,  # noqa: F401
    hass,  # noqa: F401
    spec_loader,  # noqa: F401
)
from tests.tha2.conftest import FakeRt, make, registered_factory  # noqa: E402
from unihome.core.entities import Platform, PropRef, build_entities  # noqa: E402
from unihome.core.spec import parse_spec  # noqa: E402
from unihome.core.types import DeviceInfo, TransportKind  # noqa: E402

NS = "miot-spec-v2"


def _prop(
    iid: int,
    name: str,
    fmt: str = "bool",
    access: tuple[str, ...] = ("read", "write", "notify"),
    *,
    unit: str | None = None,
    rng: tuple[float, float, float] | None = None,
    vl: list[tuple[Any, str]] | None = None,
) -> dict[str, Any]:
    d: dict[str, Any] = {
        "iid": iid,
        "type": f"urn:{NS}:property:{name}:{iid:08d}:fake:1",
        "description": name.replace("-", " ").title(),
        "format": fmt,
        "access": list(access),
    }
    if unit:
        d["unit"] = unit
    if rng:
        d["value-range"] = list(rng)
    if vl:
        d["value-list"] = [{"value": v, "description": t} for v, t in vl]
    return d


def _svc(iid: int, name: str, props: list[dict[str, Any]], actions: list[dict[str, Any]] = ()) -> dict[str, Any]:
    return {
        "iid": iid,
        "type": f"urn:{NS}:service:{name}:{iid:08d}:fake:1",
        "description": name.replace("-", " ").title(),
        "properties": props,
        "actions": list(actions),
        "events": [],
    }


def _camera_spec_doc(*, svc_name: str = "camera-control") -> dict[str, Any]:
    return {
        "type": f"urn:{NS}:device:camera:0000A01C:fake-cam:1",
        "description": "Smart Camera",
        "services": [
            _svc(
                2,
                svc_name,
                [
                    _prop(1, "on", "bool"),
                    _prop(2, "motion-detection", "bool"),
                    _prop(3, "night-shot", "uint8", vl=[(0, "Auto"), (1, "Off"), (2, "On")]),
                    _prop(4, "recording-mode", "uint8", vl=[(0, "Off"), (1, "Always"), (2, "Motion")]),
                    _prop(5, "stream-url", "string", ("read", "notify")),
                    _prop(6, "image-url", "string", ("read", "notify")),
                ],
                actions=[
                    {
                        "iid": 1,
                        "type": f"urn:{NS}:action:snapshot:00000001:fake:1",
                        "description": "Snapshot",
                        "in": [],
                        "out": [],
                    }
                ],
            ),
            _svc(
                3,
                "battery",
                [_prop(1, "battery-level", "uint8", ("read", "notify"), unit="percentage", rng=(0, 100, 1))],
            ),
        ],
    }


# ---------------------------------------------------------------- core entities


def test_camera_platform_in_const_and_enum() -> None:
    assert Platform.CAMERA == "camera"
    assert Platform.CAMERA.value == "camera"
    assert "camera" in PLATFORMS


def test_core_entities_emits_camera_without_stealing_generic_entities() -> None:
    spec = parse_spec(_camera_spec_doc())
    ents = build_entities(spec)
    by_key = {e.key: e for e in ents}

    cam = by_key["camera_2"]
    assert cam.platform is Platform.CAMERA
    assert cam.primary is True
    assert cam.props == {
        "on": PropRef(2, 1),
        "motion_detection": PropRef(2, 2),
        "night_shot": PropRef(2, 3),
        "recording_mode": PropRef(2, 4),
        "stream_url": PropRef(2, 5),
        "image_url": PropRef(2, 6),
        "battery_level": PropRef(3, 1),
    }

    # Existing generic entities stay intact and are not stolen.
    assert by_key["switch_2_1"].platform is Platform.SWITCH
    assert by_key["switch_2_2"].platform is Platform.SWITCH
    assert by_key["select_2_3"].platform is Platform.SELECT
    assert by_key["select_2_4"].platform is Platform.SELECT
    assert by_key["sensor_2_5"].platform is Platform.SENSOR
    assert by_key["sensor_2_6"].platform is Platform.SENSOR
    assert by_key["sensor_3_1"].platform is Platform.SENSOR
    assert by_key["button_2_1"].platform is Platform.BUTTON


def test_core_entities_video_doorbell_and_converter_fixture_camera() -> None:
    doorbell = parse_spec(_camera_spec_doc(svc_name="video-doorbell"))
    db_ents = {e.key: e for e in build_entities(doorbell)}
    assert db_ents["camera_2"].platform is Platform.CAMERA
    assert db_ents["switch_2_1"].platform is Platform.SWITCH

    # Existing tests/entities/specs.py camera() fixture also keeps switch/select/sensor intact.
    conv_ents = {e.key: e for e in build_entities(entity_specs.camera())}
    assert conv_ents["camera_2"].platform is Platform.CAMERA
    assert conv_ents["switch_2_1"].platform is Platform.SWITCH
    assert conv_ents["select_2_3"].platform is Platform.SELECT
    assert conv_ents["switch_2_4"].platform is Platform.SWITCH
    assert conv_ents["sensor_3_1"].platform is Platform.SENSOR
    assert conv_ents["button_2_1"].platform is Platform.BUTTON


def test_minimal_switch_nightshot_camera_does_not_emit_extra_golden_entity() -> None:
    minimal = parse_spec(
        {
            "type": f"urn:{NS}:device:camera:0000A01C:fake-min:1",
            "services": [
                _svc(
                    2,
                    "camera-control",
                    [
                        _prop(1, "on", "bool"),
                        _prop(2, "night-shot", "uint8", vl=[(0, "Auto"), (1, "Off"), (2, "On")]),
                    ],
                )
            ],
        }
    )
    ents = build_entities(minimal)
    assert [e.key for e in ents] == ["switch_2_1", "select_2_2"]


def test_camera_respects_overrides_and_exclusions() -> None:
    spec = parse_spec(_camera_spec_doc())
    disabled = build_entities(spec, "fake.cam.v1", {"fake.cam.v1": {"service_platform": {"camera-control": None}}})
    assert "camera_2" not in {e.key for e in disabled}

    excluded = build_entities(spec, "fake.cam.v1", {"fake.cam.v1": {"exclude": ["p:2:2", "p:3:1"]}})
    cam = next(e for e in excluded if e.key == "camera_2")
    assert "motion_detection" not in cam.props
    assert "battery_level" not in cam.props


# ---------------------------------------------------------------- UniHomeCamera unit


def _full_camera_entity(rt: FakeRt | None = None, **opts: Any) -> tuple[UniHomeCamera, FakeRt]:
    rt = rt or FakeRt()
    rt.lists[(2, 3)] = [(0, "Auto"), (1, "Off"), (2, "On")]
    rt.lists[(2, 4)] = [(0, "Off"), (1, "Always"), (2, "Motion")]
    roles = {
        "on": (2, 1),
        "motion_detection": (2, 2),
        "night_shot": (2, 3),
        "recording_mode": (2, 4),
        "stream_url": (2, 5),
        "image_url": (2, 6),
        "battery_level": (3, 1),
    }
    return make(UniHomeCamera, roles, rt=rt, platform=Platform.CAMERA, **opts)


async def test_camera_setup_entry_registers_factory() -> None:
    assert await registered_factory(camera_mod) == {"platform": "camera", "factory": UniHomeCamera}


async def test_camera_state_controls_and_safe_attributes() -> None:
    ent, rt = _full_camera_entity()
    assert ent.supported_features == (CameraEntityFeature.ON_OFF | CameraEntityFeature.STREAM)
    assert ent.is_on is True
    assert ent.motion_detection_enabled is None
    assert ent.is_recording is False
    assert ent.is_streaming is False
    assert ent.extra_state_attributes is None

    rt.values.update(
        {
            (2, 1): True,
            (2, 2): True,
            (2, 3): 2,
            (2, 4): 2,
            (2, 5): "rtsp://cam.example.invalid:554/live?token=secret_tok",
            (2, 6): "https://cam.example.invalid/snap.jpg?password=secret_pw",
            (3, 1): 88,
        }
    )

    assert ent.is_on is True
    rt.values[(2, 1)] = False
    assert ent.is_on is False
    assert ent.is_streaming is False
    rt.values[(2, 1)] = True
    assert ent.is_on is True
    assert ent.motion_detection_enabled is True
    assert ent.is_recording is True
    assert ent.is_streaming is True
    assert await ent.stream_source() == "rtsp://cam.example.invalid:554/live?token=secret_tok"

    attrs = ent.extra_state_attributes
    assert attrs == {
        "night_shot": "On",
        "recording_mode": "Motion",
        "motion_detection": True,
        "battery_level": 88,
    }
    serialized = repr(attrs)
    assert "secret_tok" not in serialized
    assert "secret_pw" not in serialized
    assert "stream_url" not in attrs
    assert "image_url" not in attrs

    # Recording mode Off -> is_recording is False
    rt.values[(2, 4)] = 0
    assert ent.is_recording is False

    # Controls write to the expected roles
    await ent.async_turn_off()
    assert rt.last == {(2, 1): False}
    await ent.async_turn_on()
    assert rt.last == {(2, 1): True}
    await ent.async_disable_motion_detection()
    assert rt.last == {(2, 2): False}
    await ent.async_enable_motion_detection()
    assert rt.last == {(2, 2): True}


async def test_camera_missing_roles_are_safe_noops() -> None:
    ent, rt = make(UniHomeCamera, {"battery_level": (3, 1)}, platform=Platform.CAMERA)
    assert ent.supported_features == CameraEntityFeature(0)
    assert ent.is_on is True
    assert ent.motion_detection_enabled is None
    assert ent.is_recording is False
    assert ent.is_streaming is False
    assert await ent.stream_source() is None
    assert await ent.async_camera_image() is None
    await ent.async_turn_on()
    await ent.async_turn_off()
    await ent.async_enable_motion_detection()
    await ent.async_disable_motion_detection()
    assert rt.writes == []


async def test_camera_stream_and_image_url_validation() -> None:
    ent, rt = _full_camera_entity()
    for bad in (
        "",
        "   ",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "ftp://cam.example.invalid/live",
        "rtsp://cam.example.invalid/live\nInjected: 1",
        "not-a-url",
    ):
        rt.values[(2, 5)] = bad
        assert ent.is_streaming is False
        assert await ent.stream_source() is None

    for good in (
        "rtsp://cam.example.invalid/stream1",
        "rtsps://cam.example.invalid:322/stream1",
        "http://192.0.2.15:8080/video",
        "https://cam.example.invalid/hls/index.m3u8",
    ):
        rt.values[(2, 5)] = good
        assert ent.is_streaming is True
        assert await ent.stream_source() == good


class _FakeResponse:
    def __init__(self, status: int, body: bytes, content_type: str = "image/jpeg") -> None:
        self.status = status
        self._body = body
        self.headers = {"Content-Type": content_type} if content_type else {}

    async def read(self) -> bytes:
        return self._body


class _FakeSession:
    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def get(self, url: str, **kwargs: Any):
        self.calls.append((url, kwargs))
        handler = self._handler

        @asynccontextmanager
        async def _cm():
            res = handler(url)
            if asyncio.iscoroutine(res):
                res = await res
            yield res

        return _cm()


async def test_camera_image_fetch_validation_and_failures(hass) -> None:
    ent, rt = _full_camera_entity()
    ent.hass = hass

    # No URL -> None without HTTP call
    assert await ent.async_camera_image() is None

    # Disallowed schemes -> None without HTTP call
    sess = _FakeSession(lambda _u: _FakeResponse(200, b"\xff\xd8\xff"))
    hass.data["_session"] = sess
    for bad in ("rtsp://cam.example.invalid/snap", "file:///tmp/snap.jpg", "javascript:alert(1)"):
        rt.values[(2, 6)] = bad
        assert await ent.async_camera_image(width=640, height=480) is None
    assert sess.calls == []

    # Valid https URL -> returns bytes
    rt.values[(2, 6)] = "https://cam.example.invalid/snap.jpg"
    img = await ent.async_camera_image(width=640, height=480)
    assert img == b"\xff\xd8\xff"
    assert sess.calls[-1][0] == "https://cam.example.invalid/snap.jpg"
    assert sess.calls[-1][1].get("allow_redirects") is False

    # Non-200 status -> None
    hass.data["_session"] = _FakeSession(lambda _u: _FakeResponse(404, b"not found", "image/jpeg"))
    assert await ent.async_camera_image() is None

    # Non-image content-type -> None
    hass.data["_session"] = _FakeSession(lambda _u: _FakeResponse(200, b"<html></html>", "text/html"))
    assert await ent.async_camera_image() is None

    # Network error -> None
    def _boom(_u: str) -> Any:
        raise OSError("connect failed")

    hass.data["_session"] = _FakeSession(_boom)
    assert await ent.async_camera_image() is None

    # Raw snapshot_bytes option fallback -> returns bytes directly
    ent_bytes, _ = make(UniHomeCamera, {"on": (2, 1)}, platform=Platform.CAMERA, snapshot_bytes=b"\x89PNG\r\n")
    assert await ent_bytes.async_camera_image() == b"\x89PNG\r\n"


# ---------------------------------------------------------------- full HA setup integration


async def test_camera_full_ha_integration_roundtrip(hass, harness, spec_loader) -> None:
    doc = _camera_spec_doc()
    spec_loader.add(doc, model="fake.camera.pro")
    dev = DeviceInfo(did="7001", model="fake.camera.pro", name="Porch Camera", urn=doc["type"], protocol="wifi")
    harness.add(
        TransportKind.XIAOMIHUB,
        [dev],
        state={
            ("7001", 2, 1): True,
            ("7001", 2, 2): False,
            ("7001", 2, 3): 0,
            ("7001", 2, 4): 1,
            ("7001", 2, 5): "rtsp://192.0.2.50:554/main",
            ("7001", 2, 6): "http://192.0.2.50/snap.jpg",
            ("7001", 3, 1): 95,
        },
    )
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    await hass.async_block_till_done()

    ents = harness.entities(entry)
    cam = ents["7001_camera_2"]
    assert isinstance(cam, UniHomeCamera)
    assert cam.entity_id == "camera.7001_camera_2"
    assert cam.is_on is True
    assert cam.motion_detection_enabled is False
    assert cam.is_recording is True
    assert cam.is_streaming is True
    assert await cam.stream_source() == "rtsp://192.0.2.50:554/main"

    # Generic entities remain registered alongside the camera entity
    assert f"{DOMAIN}" and "7001_switch_2_1" in ents and "7001_sensor_3_1" in ents

    # Push update updates camera attributes/state
    t = harness.transports[TransportKind.XIAOMIHUB]
    t.emit("7001", 2, 2, True)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert cam.motion_detection_enabled is True

    # Control through router
    await cam.async_turn_off()
    await hass.async_block_till_done()
    assert any((w.key.did, w.key.siid, w.key.piid, w.value) == ("7001", 2, 1, False) for w in t.writes)
    assert cam.is_on is False
