"""XG3 device catalog + Zigbee converters (PARITY P0-5)."""
from __future__ import annotations

import gzip
import importlib.util
import json
from pathlib import Path

import pytest

from unihome.core.entities import Platform
from unihome.core.types import PropKey, PropValue
from unihome.transports.gateway_root.converters import catalog, semantics, zigbee

ROOT = Path(__file__).resolve().parents[2]


def _gen():
    spec = importlib.util.spec_from_file_location("xg3_catalog_gen", ROOT / "third_party/xg3/catalog.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_shipped_json_matches_vendored_source():
    gen = _gen()
    with gzip.open(gen.OUT, "rt", encoding="utf-8") as f:
        assert f.read() == gen.render(gen.extract())


def test_vendored_files_have_license_and_notice():
    xg3 = ROOT / "third_party/xg3"
    assert "MIT License" in (xg3 / "LICENSE.md").read_text()
    notice = (xg3 / "NOTICE.md").read_text()
    for f in (xg3 / "upstream").rglob("*.py"):
        assert f"upstream/{f.relative_to(xg3 / 'upstream').as_posix()}" in notice
    with gzip.open(catalog.DATA, "rt", encoding="utf-8") as f:
        meta = json.load(f)["meta"]
    assert meta["license"].startswith("MIT") and meta["commit"]


def test_catalog_counts():
    c = catalog.load()
    kinds = {}
    for m in c.models():
        kinds[m.kind] = kinds.get(m.kind, 0) + 1
    assert kinds["zigbee"] >= 140
    assert kinds["ble"] >= 120
    assert kinds["mesh"] >= 280
    assert kinds["mesh_group"] >= 1


def test_lookup_by_model_alias_and_pdid():
    c = catalog.load()
    p, info = c.lookup("lumi.plug")
    assert info.brand == "Xiaomi" and info.market == "ZNCZ02LM"
    assert c.profile(1371) is c.profile("1371") is c.profile("miaomiaoce.sensor_ht.t2")
    assert c.profile("nope.nothing") is None and c.profile(None) is None
    assert c.default("mesh") is not None


def test_lumi_key_roundtrip_and_range():
    k = catalog.lumi_key("4.1.85")
    assert k == (catalog.LUMI_SIID_BASE + 4 * 256 + 1, 85)
    assert catalog.lumi_res_name(*k) == "4.1.85"
    assert catalog.lumi_res_name(2, 1) is None
    assert catalog.lumi_key("2.p.1") is None
    assert catalog.parse_mi("2.e.1.p.3") == catalog.MiRef("event_arg", 2, 1, 3)
    assert catalog.parse_mi(4100).kind == "mibeacon"


def _ev(model, res, value):
    return zigbee.decode_event({"cmd": "report", "did": "lumi.1",
                                "params": [{"res_name": res, "value": value}]}, model=model)


@pytest.mark.parametrize("value,action", [(1, "single"), (2, "double"), (16, "hold"), (17, "release")])
def test_button_actions(value, action):
    evs = _ev("lumi.sensor_switch.aq2", "13.1.85", value)
    assert len(evs) == 1 and evs[0].args[0]["action"] == action
    assert (evs[0].siid, evs[0].eiid) == catalog.lumi_key("13.1.85")


def test_multi_button_actions():
    assert _ev("lumi.sensor_86sw2", "13.2.85", 2)[0].args[0]["action"] == "button_2_double"
    assert _ev("lumi.sensor_86sw2", "13.5.85", 4)[0].args[0]["action"] == "button_both_single"


@pytest.mark.parametrize("value,expect", [
    (0, {"action": "shake"}), (2, {"action": "wakeup"}), (3, {"action": "fall"}),
    (0x200 | 3, {"action": "tap", "side": 3}), (0x100 | 1, {"action": "slide", "side": 1}),
    (0x80 | 4, {"action": "flip180", "side": 4}),
    (0x40 | (1 << 3) | 2, {"action": "flip90", "from_side": 1, "to_side": 2}),
])
def test_cube(value, expect):
    arg = _ev("lumi.sensor_cube", "13.1.85", value)[0].args[0]
    assert {k: arg[k] for k in expect} == expect


def test_cube_rotate():
    assert _ev("lumi.sensor_cube", "0.3.85", 42)[0].args[0]["action"] == "rotate"


def test_vibration():
    assert _ev("lumi.vibration.aq1", "13.1.85", 1)[0].args[0]["action"] == "vibration"
    assert _ev("lumi.vibration.aq1", "13.1.85", 3)[0].args[0]["action"] == "drop"
    tilt = _ev("lumi.vibration.aq1", "0.2.85", 12)[0].args[0]
    assert tilt["action"] == "tilt" and tilt["angle"] == 12


def _props(model, *items):
    pvs = zigbee.decode_report({"cmd": "report", "did": "lumi.1",
                                "params": [{"res_name": r, "value": v} for r, v in items]}, model=model)
    return {catalog.lumi_res_name(p.key.siid, p.key.piid): p.value for p in pvs}


def test_plug_switch_power_energy():
    got = _props("lumi.plug", ("4.1.85", 1), ("0.12.85", 12.345), ("0.13.85", 1500), ("8.0.2030", 1))
    assert got == {"4.1.85": True, "0.12.85": 12.35, "0.13.85": 1.5, "8.0.2030": "previous"}


def test_sensors_door_motion_leak_smoke_th():
    assert _props("lumi.sensor_magnet.aq2", ("3.1.85", 1))["3.1.85"] is True
    assert _props("lumi.sensor_motion.aq2", ("3.1.85", 1))["3.1.85"] is True
    assert _props("lumi.sensor_wleak.aq1", ("3.1.85", 0))["3.1.85"] is False
    assert _props("lumi.sensor_smoke", ("13.1.85", 1))["13.1.85"] is True
    th = _props("lumi.weather", ("0.1.85", 2150), ("0.2.85", 4520), ("8.0.2008", 2950))
    assert th["8.0.2008"] == 50
    assert set(th) >= {"0.1.85", "0.2.85"}


def test_unknown_resource_and_error_skipped():
    assert _props("lumi.plug", ("9.9.9", 1)) == {}
    pvs = zigbee.decode_report({"cmd": "report", "did": "lumi.1",
                                "params": [{"res_name": "4.1.85", "value": 1, "error_code": -1}]},
                               model="lumi.plug")
    assert pvs == []
    # without a model the old strict behaviour stays
    assert zigbee.decode_report({"cmd": "report", "did": "lumi.1",
                                 "params": [{"res_name": "4.1.85", "value": 1}]}) == []


def test_explicit_res_map_wins():
    pvs = zigbee.decode_report({"cmd": "report", "did": "lumi.1",
                                "params": [{"res_name": "4.1.85", "value": 1}]},
                               res_map={"4.1.85": (2, 1)}, model="lumi.plug")
    assert [(p.key.siid, p.key.piid, p.value) for p in pvs] == [(2, 1, 1)]


def test_miot_event_inside_mi_spec():
    payload = {"cmd": "report", "did": "lumi.2",
               "mi_spec": [{"siid": 2, "eiid": 1, "arguments": [{"piid": 1, "value": 30}]},
                           {"siid": 3, "piid": 2, "value": 3000}]}
    evs = zigbee.decode_event(payload, model="lumi.motion.acn001")
    assert [(e.siid, e.eiid) for e in evs] == [(2, 1)]
    assert {"piid": 1, "value": 30} in evs[0].args and {"action": "motion"} in evs[0].args
    # the event item is not mistaken for a property
    assert [(p.key.siid, p.key.piid) for p in zigbee.decode_report(payload)] == [(3, 2)]
    # without a model: event still decoded, no action name
    assert zigbee.decode_event(payload)[0].args == [{"piid": 1, "value": 30}]


def test_miot_button_action_names():
    payload = {"cmd": "report", "did": "lumi.3", "mi_spec": [{"siid": 4, "eiid": 2, "arguments": []}]}
    evs = zigbee.decode_event(payload, model="lumi.remote.b28ac1")
    assert evs[0].args == [{"action": "button_2_double"}]


def test_encode_set_and_get_lumi_keys():
    did = "lumi.1"
    k = catalog.lumi_key("4.1.85")
    w = json.loads(zigbee.encode_set(did, [PropValue(PropKey(did, *k), True)], model="lumi.plug"))
    assert w == {"cmd": "write", "did": did, "params": [{"res_name": "4.1.85", "value": 1}]}
    sel = catalog.lumi_key("8.0.2030")
    w = json.loads(zigbee.encode_set(did, [PropValue(PropKey(did, *sel), "previous")], model="lumi.plug"))
    assert w["params"] == [{"res_name": "8.0.2030", "value": 1}]
    mixed = json.loads(zigbee.encode_set(did, [PropValue(PropKey(did, 2, 1), True),
                                               PropValue(PropKey(did, *k), False)]))
    assert mixed["mi_spec"] == [{"siid": 2, "piid": 1, "value": True}]
    assert mixed["params"] == [{"res_name": "4.1.85", "value": 0}]
    r = json.loads(zigbee.encode_get(did, [PropKey(did, *k)]))
    assert r == {"cmd": "read", "did": did, "params": [{"res_name": "4.1.85"}]}
    assert json.loads(zigbee.encode_get(did, [PropKey(did, 2, 1)]))["mi_spec"] == [{"siid": 2, "piid": 1}]


def test_res_map_for():
    rm = zigbee.res_map_for("lumi.plug")
    assert rm["4.1.85"] == catalog.lumi_key("4.1.85")
    assert zigbee.res_map_for("nope") == {}
    assert "13.1.85" in zigbee.res_map_for("lumi.sensor_cube")


def _ents(model):
    return {e.key: e for e in zigbee.entities_for(model)}


def test_entity_sets_plug_switch():
    e = _ents("lumi.plug")
    assert e["plug"].platform is Platform.SWITCH and e["plug"].primary
    assert e["power"].device_class == "power" and e["power"].unit == "W"
    assert e["energy"].options["state_class"] == "total_increasing"
    assert e["power_on_state"].platform is Platform.SELECT
    assert set(e["power_on_state"].options["values"].values()) == {"off", "previous"}
    assert sum(1 for x in e.values() if x.primary) == 1
    sw = _ents("lumi.ctrl_neutral2")
    assert {"channel_1", "channel_2"} <= set(sw) and sw["channel_1"].platform is Platform.SWITCH


def test_entity_sets_sensors():
    assert _ents("lumi.sensor_magnet.aq2")["contact"].device_class == "door"
    assert _ents("lumi.sensor_magnet.aq2")["contact"].options["invert"] is False
    assert _ents("lumi.sensor_motion.aq2")["motion"].device_class == "motion"
    assert _ents("lumi.sensor_wleak.aq1")["moisture"].device_class == "moisture"
    assert _ents("lumi.sensor_smoke")["smoke"].device_class == "smoke"
    th = _ents("lumi.weather")
    assert th["temperature"].unit == "°C" and th["pressure"].device_class == "pressure"


def test_entity_sets_actions():
    a = _ents("lumi.sensor_switch.aq2")["action"]
    assert a.platform is Platform.EVENT
    assert {"single", "double", "hold", "release"} <= set(a.options["event_types"])
    assert a.events["event"] == semantics.EventRef(*catalog.lumi_key("13.1.85"))
    cube = _ents("lumi.sensor_cube")["action"]
    assert set(semantics.CUBE_ACTIONS) <= set(cube.options["event_types"])
    assert len(cube.events) == 2
    vib = _ents("lumi.vibration.aq1")["action"]
    assert {"vibration", "tilt", "drop"} <= set(vib.options["event_types"])


def test_cover_and_light():
    cov = _ents("lumi.curtain")["motor"]
    assert cov.platform is Platform.COVER
    assert cov.options["motor_values"] == {"close": 0, "open": 1, "stop": 2}
    assert "position" in cov.props
    lights = [e for e in zigbee.entities_for("ikea.light.led1623g12") if e.platform is Platform.LIGHT]
    assert lights and "brightness" in lights[0].props


def test_every_profile_builds():
    c = catalog.load()
    built = 0
    for p in c.profiles:
        ents = semantics.build_entities(p)
        keys = [e.key for e in ents]
        assert len(keys) == len(set(keys)), p.models
        built += bool(ents)
    assert built > 350


def test_decode_never_raises_on_garbage():
    c = catalog.load()
    for p in c.profiles:
        for conv in p.spec:
            for v in (None, "zz", -1, 10 ** 12, [], {}):
                assert isinstance(semantics.decode(conv, v), dict)
