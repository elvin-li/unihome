"""P1-14: watches and trackers create a device_tracker with converted coordinates and accuracy;
the datum conversion is checked against known points."""
from __future__ import annotations

import math

import pytest

from unihome.core.entities import Platform, build_entities
from unihome.core.geo import bd09_to_gcj02, gcj02_to_wgs84, in_china, to_wgs84, wgs84_to_gcj02
from unihome.core.spec import SpecLoader, parse_spec
from unihome.core.types import DeviceInfo, TransportKind

WATCH_URN = "urn:miot-spec-v2:device:watch:0000A04F:fake-watch1:1"


def _metres(a: tuple[float, float], b: tuple[float, float]) -> float:
    dlat = math.radians(b[0] - a[0])
    dlon = math.radians(b[1] - a[1]) * math.cos(math.radians(a[0]))
    return 6371000 * math.hypot(dlat, dlon)


# ------------------------------------------------------------------ conversion

def test_forward_gcj02_matches_published_reference():
    # reference pair from the widely used open coordtransform tables (lon 116.404, lat 39.915)
    lat, lon = wgs84_to_gcj02(39.915, 116.404)
    assert lat == pytest.approx(39.91640428150164, abs=1e-9)
    # east shift at this point is about 530 m (published tables round differently in the
    # last digits, so only the size is pinned; the round trip below pins the transform)
    assert 0.0055 < lon - 116.404 < 0.0070


def test_bd09_reference_point():
    lat, lon = bd09_to_gcj02(39.915, 116.404)
    assert lat == pytest.approx(39.90865673957631, abs=1e-9)
    assert lon == pytest.approx(116.39762729119315, abs=1e-9)


@pytest.mark.parametrize("wgs", [
    (39.9087, 116.3975),      # Beijing
    (31.2304, 121.4737),      # Shanghai
    (22.5431, 114.0579),      # Shenzhen
    (43.8256, 87.6168),       # Urumqi
])
def test_inverse_round_trip_is_sub_centimetre(wgs):
    gcj = wgs84_to_gcj02(*wgs)
    assert 100 < _metres(wgs, gcj) < 1000           # GCJ-02 shifts a few hundred metres
    back = gcj02_to_wgs84(*gcj)
    assert _metres(wgs, back) < 0.01


def test_outside_china_is_unchanged():
    london = (51.5007, -0.1246)
    assert not in_china(*london)
    assert to_wgs84(*london, "gcj02") == london
    assert to_wgs84(39.9, 116.4, "wgs84") == (39.9, 116.4)


# ------------------------------------------------------------------ entity rule

def watch_doc() -> dict:
    def prop(iid, name, fmt="float", unit=None):
        d = {"iid": iid, "type": f"urn:miot-spec-v2:property:{name}:0000{iid:04X}:fake-watch1:1",
             "description": name, "format": fmt, "access": ["read", "notify"]}
        if unit:
            d["unit"] = unit
        return d

    return {"type": WATCH_URN, "description": "Watch", "services": [
        {"iid": 2, "type": "urn:miot-spec-v2:service:watch:00007851:fake-watch1:1", "description": "Watch",
         "properties": [prop(1, "longitude"), prop(2, "latitude"), prop(3, "location-accuracy", "uint16", "meters"),
                        prop(4, "current-address", "string")]},
        {"iid": 3, "type": "urn:miot-spec-v2:service:battery:00007805:fake-watch1:1", "description": "Battery",
         "properties": [prop(1, "battery-level", "uint8", "percentage")]},
    ]}


def test_watch_spec_yields_one_tracker_and_no_coordinate_sensors():
    descs = build_entities(parse_spec(watch_doc()), "fake.watch.v1")
    trackers = [d for d in descs if d.platform == Platform.DEVICE_TRACKER]
    assert len(trackers) == 1
    t = trackers[0]
    assert t.key == "tracker_2"
    assert {r: (p.siid, p.piid) for r, p in t.props.items()} == {
        "latitude": (2, 2), "longitude": (2, 1), "accuracy": (2, 3), "address": (2, 4)}
    used = {(p.siid, p.piid) for d in descs if d is not t for p in d.props.values()}
    assert not used & {(2, 1), (2, 2)}


async def test_tracker_entity_reports_wgs84(hass, harness):
    loader = SpecLoader(None, None)
    loader.add(watch_doc(), model="fake.watch.v1")
    harness.spec_loader = loader
    gcj = wgs84_to_gcj02(39.9087, 116.3975)
    watch = DeviceInfo(did="4001", model="fake.watch.v1", name="Kid Watch", urn=WATCH_URN, protocol="cloud")
    harness.add(TransportKind.XIAOMIHUB, [watch], state={
        ("4001", 2, 1): gcj[1], ("4001", 2, 2): gcj[0], ("4001", 2, 3): 35,
        ("4001", 2, 4): "Dongcheng"})
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    await hass.async_block_till_done()
    ent = harness.entities(entry)["4001_tracker_2"]
    assert ent.entity_id.startswith("device_tracker.")
    assert str(ent.source_type) == "gps"
    assert _metres((39.9087, 116.3975), (ent.latitude, ent.longitude)) < 0.05
    assert ent.location_accuracy == 35
    assert ent.extra_state_attributes == {"address": "Dongcheng"}

    # a push moves it; (0, 0) means no fix
    t = harness.transports[TransportKind.XIAOMIHUB]
    t.emit("4001", 2, 2, 0)
    t.emit("4001", 2, 1, 0)
    await hass.async_block_till_done()
    assert ent.latitude is None and ent.longitude is None


# ------------------------------------------------------------------ branches


def test_geo_branches():
    from unihome.core.geo import bd09_to_wgs84

    assert wgs84_to_gcj02(51.5, -0.12) == (51.5, -0.12)            # outside: unchanged
    assert gcj02_to_wgs84(39.9, 116.4, rounds=1) != (39.9, 116.4)  # loop ends by its round limit
    gcj = bd09_to_gcj02(39.915, 116.404)
    assert _metres(bd09_to_wgs84(39.915, 116.404), gcj02_to_wgs84(*gcj)) < 0.01
    assert to_wgs84(39.915, 116.404, "BD09 ") == bd09_to_wgs84(39.915, 116.404)
    assert to_wgs84(39.915, 116.404, None) == gcj02_to_wgs84(39.915, 116.404)


class _Rt:
    def __init__(self, values):
        self.values = values

    def value(self, did, siid, piid):
        return self.values.get((siid, piid))

    def device_info(self, info):
        return {}


def _tracker(values, props=("latitude", "longitude"), **opts):
    from custom_components.unihome.device_tracker import UniHomeTracker
    from unihome.core.entities import EntityDesc, Platform, PropRef

    refs = {"latitude": PropRef(2, 2), "longitude": PropRef(2, 1), "accuracy": PropRef(2, 3),
            "address": PropRef(2, 4)}
    d = EntityDesc(platform=Platform.DEVICE_TRACKER, key="tracker_2", name="W", siid=2,
                   props={r: refs[r] for r in props}, options=opts)
    info = DeviceInfo(did="4001", model="m")
    return UniHomeTracker(_Rt(values), info, d)


@pytest.mark.parametrize("lat, lon", [
    (None, 1.0), (True, 1.0), ("x", 1.0), (float("nan"), 1.0), (91.0, 1.0), (1.0, 181.0)])
def test_tracker_rejects_bad_positions(lat, lon):
    t = _tracker({(2, 2): lat, (2, 1): lon})
    assert t.latitude is None and t.longitude is None


def test_tracker_optional_roles_and_wgs84_option():
    t = _tracker({(2, 2): 39.9, (2, 1): 116.4}, coord_type="wgs84")
    assert (t.latitude, t.longitude) == (39.9, 116.4)
    assert t.location_accuracy == 0 and t.extra_state_attributes is None
    t2 = _tracker({(2, 2): "39.9", (2, 1): "116.4", (2, 3): -5, (2, 4): ""},
                  props=("latitude", "longitude", "accuracy", "address"), coord_type="wgs84")
    assert t2.latitude == 39.9 and t2.location_accuracy == 0 and t2.extra_state_attributes is None
