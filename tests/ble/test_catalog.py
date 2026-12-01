"""Per-model BLE MiBeacon entity sets and the Mesh device/group catalog (PARITY P1-1)."""
from __future__ import annotations

from unihome.ble import catalog
from unihome.ble.adapter import BleAdapter, BleKeyInfo, BleSettings, CachedKeyProvider
from unihome.ble.mibeacon import build_frame
from unihome.ble.objects import EVENTS, PROPS
from unihome.core import bus as busmod
from unihome.core.bus import EventBus
from unihome.core.entities import Platform
from unihome.transports.gateway_root.converters import ble as gw_ble

MAC = "A4:C1:38:00:00:01"


def _frame(pdid, objs, cnt):
    body = b"".join(eid.to_bytes(2, "little") + bytes([len(d)]) + d for eid, d in objs)
    return build_frame(version=5, product_id=pdid, frame_cnt=cnt, mac=MAC, objects=body)


def _ents(model):
    return {e.key: e for e in catalog.ble_entities(model)}


def test_catalog_sizes():
    assert len(list(catalog.ble_models())) >= 120
    assert len(list(catalog.mesh_models(groups=False))) >= 280
    groups = [m for m in catalog.mesh_models() if m.kind == "mesh_group"]
    assert len(groups) >= 4


def test_lookup_by_pdid_and_model():
    assert catalog.ble_profile(1371) is catalog.ble_profile("miaomiaoce.sensor_ht.t2")
    assert catalog.ble_profile("lumi.plug") is None          # zigbee, not BLE
    assert catalog.mesh_profile(948) is not None
    assert catalog.mesh_profile(123456789, default=False) is None
    assert catalog.mesh_profile(123456789) is not None        # default Mesh entry


def test_th_sensor_entities():
    e = _ents(1371)
    assert e["temperature"].props["value"].siid == PROPS["temperature"][0]
    assert (e["temperature"].device_class, e["temperature"].unit) == ("temperature", "°C")
    assert e["humidity"].unit == "%" and e["battery"].device_class == "battery"


def test_flower_care_entities():
    e = _ents(152)
    assert {"temperature", "illuminance", "moisture", "conductivity", "battery"} <= set(e)
    assert (e["moisture"].props["value"].siid, e["moisture"].props["value"].piid) == PROPS["soil_moisture"]


def test_motion_light_and_lock_binary_sensors():
    e = _ents(2701)
    assert e["motion"].platform is Platform.BINARY_SENSOR and e["motion"].device_class == "motion"
    assert e["light"].device_class == "light"
    lock = _ents(3685)["lock"]
    assert lock.device_class == "lock" and lock.options["invert"] is True


def test_button_actions_entity():
    a = _ents(5480)["action"]
    assert a.platform is Platform.EVENT
    assert a.events["event"].siid == EVENTS["action"][0] and a.events["event"].eiid == EVENTS["action"][1]
    assert {"button_1_single", "button_1_double", "button_1_hold"} == set(a.options["event_types"])
    assert a.options["type_arg"] == 1
    # the MIoT events of the same model are part of the same entity
    assert any((r.siid, r.eiid) == (2, 1) for r in a.events.values())
    cube = _ents(1249)["action"]
    assert set(cube.options["event_types"]) == {"left", "right"}


def test_decode_for_model():
    r = catalog.decode_for_model(5480, 0x1001, bytes.fromhex("000002"))
    assert [(x.key, x.kind, x.value) for x in r] == [("action", "event", {"action": "button_1_double"})]
    th = catalog.decode_for_model(1371, 0x100D, bytes.fromhex("e4001b02"))
    assert {x.key: x.value for x in th} == {"temperature": 22.8, "humidity": 53.9}
    assert {x.key: x.value for x in catalog.decode_for_model(3685, 4110, b"\x01")} == {"locked": True}
    idle = {x.key: x.value for x in catalog.decode_for_model(2701, 4119, (120).to_bytes(4, "little"))}
    assert idle == {"no_motion_seconds": 120, "motion": False}
    assert catalog.decode_for_model(1371, 0x9999, b"\x00") is None   # not in the catalog
    assert catalog.decode_for_model("unknown.model", 0x1004, b"\x00\x00") is None


def test_mesh_entities_and_groups():
    light = {e.key: e for e in catalog.mesh_entities(948)}
    assert light["light"].platform is Platform.LIGHT
    assert {"on", "brightness", "color_temp"} <= set(light["light"].props)
    assert light["light"].options["brightness_range"] == (1, 65535)
    grp = catalog.mesh_entities(1054)
    assert grp and all(e.options.get("group") for e in grp)
    assert catalog.is_mesh_group(1054) and not catalog.is_mesh_group(948)
    assert [e.key for e in catalog.mesh_entities(123456789)] == ["switch"]
    assert catalog.mesh_entities(123456789, default=False) == []


def test_entities_for_dispatch():
    assert catalog.entities_for(1371)
    assert catalog.entities_for(948)
    assert catalog.entities_for("lumi.plug") == []
    assert catalog.entities_for(948, "ble") == []


def test_every_ble_and_mesh_model_builds():
    empty = [m.model for m in catalog.ble_models() if not catalog.ble_entities(m.model)]
    assert len(empty) <= 10, empty
    for m in catalog.mesh_models():
        ents = catalog.mesh_entities(m.model, default=False)
        assert len({e.key for e in ents}) == len(ents)


def test_adapter_uses_catalog():
    bus = EventBus()
    props, events = [], []
    bus.subscribe(busmod.PROP, props.append)
    bus.subscribe(busmod.EVENT, events.append)
    keys = CachedKeyProvider([BleKeyInfo(mac=MAC, did="ble_btn", model="linp.remote.k9b1")])
    ad = BleAdapter(bus, keys, BleSettings(accept_unknown_plain=False))
    raw = _frame(5480, [(0x1001, bytes.fromhex("000002"))], 1)
    assert ad.ingest_mibeacon(raw) == 1
    assert (events[0].siid, events[0].eiid) == EVENTS["action"]
    assert events[0].args == [{"piid": 1, "value": "button_1_double"}]
    # catalog off: the generic decoder (button event 6.1)
    ad2 = BleAdapter(bus, keys, BleSettings(catalog=False))
    ad2.ingest_mibeacon(_frame(5480, [(0x1001, bytes.fromhex("000002"))], 2))
    assert (events[-1].siid, events[-1].eiid) == EVENTS["button"]


def test_adapter_falls_back_to_product_id():
    bus = EventBus()
    props = []
    bus.subscribe(busmod.PROP, props.append)
    keys = CachedKeyProvider([BleKeyInfo(mac=MAC, did="ble_th", model="")])
    ad = BleAdapter(bus, keys)
    ad.ingest_mibeacon(_frame(1371, [(0x100D, bytes.fromhex("e4001b02"))], 3))
    assert {(p.key.siid, p.key.piid): p.value for p in props} == {PROPS["temperature"]: 22.8,
                                                                 PROPS["humidity"]: 53.9}


def test_gateway_ble_event_with_model_uses_virtual_spec():
    frame = {"method": "_async.ble_event",
             "params": {"dev": {"did": "blt.3.x"},
                        "evt": [{"eid": 0x1001, "edata": "000002"}, {"eid": 0x100A, "edata": "5b"},
                                {"eid": "bad", "edata": "00"}]}}
    props, events = gw_ble.decode_ble_event(frame, model=5480)
    assert [(p.key.siid, p.key.piid, p.value) for p in props] == [(*PROPS["battery"], 91)]
    assert [(e.siid, e.eiid, e.args) for e in events] == [(*EVENTS["action"], [{"piid": 1, "value": "button_1_double"}])]
    assert gw_ble.decode_ble_event({"method": "x"}, model=5480) == ([], [])
    # no model: unchanged legacy mapping
    _, legacy = gw_ble.decode_ble_event(frame)
    assert (legacy[0].siid, legacy[0].eiid) == (8, 1)
