import json

import pytest

from unihome.transports.xiaomihub import XhubConfig
from unihome.transports.xiaomihub import protocol as P
from unihome.transports.xiaomihub.discovery import Candidate, build_candidates, http_bases, reported_candidate
from unihome.transports.xiaomihub.mqtt import build_connect, build_publish, build_subscribe, enc_varlen, topic_matches

from .fakes import FakeBroker, FakeHub, nid_of


def test_node_id_matches_hub_scheme():
    # sha1("200000101")[:10] — same derivation as xiaomihub node_id_for_did
    import hashlib
    assert P.node_id_for_did(" 200000101 ") == "xh_" + hashlib.sha1(b"200000101").hexdigest()[:10]
    assert P.NODE_ID_RE.fullmatch(P.node_id_for_did("1"))


def test_topics():
    t = P.Topics()
    nid = nid_of("42")
    assert t.availability == "xiaomihub/bridge/availability"
    assert t.set_topic(nid) == f"xiaomihub/mesh/{nid}/set"
    assert t.parse_state_topic(f"xiaomihub/{nid}/state") == nid
    assert t.parse_state_topic("xiaomihub/bridge/state") is None
    assert t.parse_state_topic(f"other/{nid}/state") is None
    assert t.parse_discovery_topic(f"homeassistant/sensor/{nid}/temperature/config") == ("sensor", nid, "temperature")
    assert t.parse_discovery_topic(f"homeassistant/light/{nid}/x/config") is None
    assert t.discovery_filters == tuple(f"homeassistant/{c}/+/+/config" for c in ("sensor", "binary_sensor", "switch"))


def test_parse_state_mibeacon_doc():
    doc = {"rssi": -61, "eid_1004": "f600", "temperature": 24.6, "battery": 88,
           "opening": "ON", "action": "button_1_double"}
    u = P.parse_state(json.dumps(doc).encode())
    props = {(s, p): v for s, p, v in u.props}
    S = P.SENSOR_SIID
    assert props[(S, P.SENSOR_PIIDS["temperature"])] == 24.6
    assert props[(S, P.SENSOR_PIIDS["opening"])] is True
    assert props[(S, P.SENSOR_PIIDS["action"])] == "button_1_double"
    assert props[(S, P.SENSOR_PIIDS["rssi"])] == -61
    assert not any("eid" in str(k) for k in props) and not u.mesh


def test_parse_state_mesh_doc_dedupes_switch():
    u = P.parse_state(b'{"rssi":-50,"s2_p1":true,"switch":"ON","s3_p2":12,"event":"s4_e1"}')
    assert u.mesh and u.events == [(4, 1)]
    assert [(s, p) for s, p, _ in u.props if (s, p) == (2, 1)] == [(2, 1)]
    assert (3, 2, 12) in u.props


def test_parse_state_switch_only_and_garbage():
    u = P.parse_state(b'{"switch":"OFF"}')
    assert u.props == [(2, 1, False)]
    assert P.parse_state(b"not json") is None
    assert P.parse_state(b"[1]") is None


def test_commands_are_json_objects():
    nid = nid_of("7")
    c = json.loads(P.build_set_command(nid=nid, did="7", siid=2, piid=1, value=True))
    assert c == {"method": "set_properties", "node_id": nid, "siid": 2, "piid": 1, "value": True, "did": "7"}
    c = json.loads(P.build_set_command(nid=nid, did=None, siid=2, piid=1, value=0))
    assert "did" not in c and c["value"] == 0
    a = json.loads(P.build_action_command(nid=nid, did="7", siid=5, aiid=1, params=tuple(range(40))))
    assert a["method"] == "action" and len(a["in"]) == 16
    with pytest.raises(ValueError):
        P.build_set_command(nid=nid, did=None, siid=True, piid=1, value=1)
    with pytest.raises(ValueError):
        P.build_set_command(nid=nid, did=None, siid=2, piid=1, value=float("nan"))


def test_parse_discovery_accepts_hub_rejects_foreign():
    b = FakeBroker()
    FakeHub(b).add_mesh_switch("9001", pdid=4101)
    t = P.Topics()
    nid = nid_of("9001")
    topic = f"homeassistant/switch/{nid}/switch/config"
    e = P.parse_discovery(t, topic, b.retained[topic])
    assert e.pdid == 4101 and e.writable and e.nid == nid
    foreign = json.loads(b.retained[topic])
    foreign["device"]["via_device"] = "someone_else"
    assert P.parse_discovery(t, topic, json.dumps(foreign).encode()) is None
    foreign = json.loads(b.retained[topic])
    foreign["unique_id"] = "x"
    assert P.parse_discovery(t, topic, json.dumps(foreign).encode()) is None


def test_mqtt_wire_golden_bytes():
    assert build_connect("abc", keepalive=30) == bytes.fromhex("100f00044d5154540402001e0003616263")
    assert build_publish("a/b", b"x") == b"\x30\x06\x00\x03a/bx"
    assert build_subscribe(1, ["t/+"]) == b"\x82\x08\x00\x01\x00\x03t/+\x00"
    assert enc_varlen(321) == b"\xc1\x02"
    assert topic_matches("a/+/c", "a/b/c") and not topic_matches("a/+/c", "a/b/d")
    assert topic_matches("a/#", "a/b/c") and not topic_matches("a/+", "a/b/c")


# --- zero config ---------------------------------------------------------
def test_zero_config_is_complete():
    c = XhubConfig()
    assert c.enabled and c.host == "" and c.username == "" and c.password == ""
    assert c.mqtt_ports == (1883, 18883) and c.http_ports == (18088,)
    assert (c.topic_prefix, c.discovery_prefix) == ("xiaomihub", "homeassistant")
    assert "password" not in repr(XhubConfig(password="s3cret")) or "s3cret" not in repr(XhubConfig(password="s3cret"))
    assert XhubConfig.from_dict(None) == XhubConfig()
    assert XhubConfig.from_dict({"unknown": 1, "host": "hub.lan"}).host == "hub.lan"


@pytest.mark.parametrize("bad", [{"host": "-x"}, {"host": "a b"}, {"mqtt_ports": (0,)},
                                 {"topic_prefix": "a/b"}, {"stok": "../x"}, {"keepalive_s": 1}])
def test_invalid_config(bad):
    with pytest.raises(ValueError):
        XhubConfig(**bad)


def test_candidate_order_loopback_before_host():
    c = XhubConfig(host="hub.lan")
    cands = build_candidates(c, None, None)
    assert [(x.host, x.port) for x in cands] == [
        ("127.0.0.1", 1883), ("127.0.0.1", 18883), ("hub.lan", 1883), ("hub.lan", 18883)]
    assert http_bases(c) == ["http://127.0.0.1:18088", "http://hub.lan:18088"]


def test_candidate_order_reported_and_last_good_first():
    c = XhubConfig()
    bridge = {"enabled": True, "host": "core-mosquitto", "port": 1883, "tls": False,
              "topic_prefix": "xh2", "discovery_prefix": "homeassistant"}
    cands = build_candidates(c, bridge, None)
    assert cands[0] == Candidate("core-mosquitto", 1883, False, "xh2", "homeassistant", trusted=True)
    last = Candidate("127.0.0.1", 18883)
    assert build_candidates(c, bridge, last)[0] == last
    assert reported_candidate(c, {**bridge, "enabled": False}) is None
    assert reported_candidate(c, {**bridge, "port": True}) is None


def test_parse_discovery_hw_version_pdid_suggested_area_and_event_args():
    t = P.Topics()
    nid = nid_of("9002")
    topic = f"homeassistant/sensor/{nid}/event/config"
    payload = json.dumps({
        "unique_id": f"{nid}_event",
        "device": {
            "identifiers": [nid],
            "via_device": P.BRIDGE_DEVICE_ID,
            "model": "lumi.switch.b1lacn02",
            "hw_version": "PDID 4101",
            "suggested_area": "Living Room",
            "name": "Wall Switch",
        },
    }).encode()
    e = P.parse_discovery(t, topic, payload)
    assert e is not None
    assert e.pdid == 4101
    assert e.model == "lumi.switch.b1lacn02"
    assert e.suggested_area == "Living Room"

    st = P.parse_state(json.dumps({
        "rssi": -52,
        "events": [{"siid": 4, "eiid": 1, "arguments": [{"piid": 1, "value": 2}]}],
    }).encode())
    assert st is not None and st.mesh
    assert st.events == [(4, 1)]
    assert st.event_args[(4, 1)] == [{"piid": 1, "value": 2}]
