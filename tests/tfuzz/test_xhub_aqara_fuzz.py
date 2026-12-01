"""Fuzz tests for xiaomihub MQTT payloads and Aqara LAN JSON converter (R8 fuzz3)."""
from __future__ import annotations

import json

from hypothesis import given
from hypothesis import strategies as st

from unihome.platforms.aqara import converters as AQ
from unihome.transports.xiaomihub import protocol as XP

from .strategies import HOSTILE_JSON, json_values

TOPICS = XP.Topics()
VALID_NID = "xh_0123456789"
VALID_DISC_TOPIC = f"homeassistant/switch/{VALID_NID}/s2_p1/config"


@given(st.text(max_size=80), st.binary(max_size=256))
def test_xhub_parse_discovery_and_state_bytes_never_raise(topic, payload):
    assert XP.parse_discovery(TOPICS, topic, payload) is None or True
    assert XP.parse_state(payload) is None or True


@given(json_values)
def test_xhub_parse_discovery_and_state_json_never_raise(doc):
    raw = json.dumps(doc).encode("utf-8")
    XP.parse_discovery(TOPICS, VALID_DISC_TOPIC, raw)
    XP.parse_state(raw)


def test_xhub_discovery_non_iterable_identifiers_rejected():
    raw = json.dumps({
        "device": {"via_device": XP.BRIDGE_DEVICE_ID, "identifiers": 123},
        "unique_id": f"{VALID_NID}_s2_p1",
    }).encode("utf-8")
    assert XP.parse_discovery(TOPICS, VALID_DISC_TOPIC, raw) is None


_LAN_CMDS = st.one_of(
    st.sampled_from(["report", "read_ack", "read_rsp", "heartbeat", "write_ack", "write_rsp"]),
    st.text(max_size=12),
)
_LAN_MODELS = st.one_of(st.sampled_from(sorted(AQ.LAN_MAPS)), st.text(max_size=20))
_LAN_MSGS = st.one_of(
    json_values,
    st.fixed_dictionaries({}, optional={
        "cmd": _LAN_CMDS,
        "sid": st.one_of(st.text(max_size=20), json_values),
        "model": _LAN_MODELS,
        "data": st.one_of(st.text(max_size=80), json_values),
        "params": json_values,
    }),
)


@given(_LAN_MSGS)
def test_aqara_lan_decode_json_never_raises(msg):
    conv = AQ.LumiLanConverter()
    props, events = conv.decode(msg)
    assert isinstance(props, list) and isinstance(events, list)
    props2, events2 = conv.decode(json.dumps(msg).encode("utf-8"))
    assert isinstance(props2, list) and isinstance(events2, list)


@given(st.binary(max_size=256))
def test_aqara_lan_decode_raw_bytes_never_raises(raw):
    conv = AQ.LumiLanConverter()
    props, events = conv.decode(raw)
    assert isinstance(props, list) and isinstance(events, list)


def test_aqara_lan_hostile_inputs():
    conv = AQ.LumiLanConverter()
    for raw in HOSTILE_JSON:
        assert conv.decode(raw) == ([], [])
    # Deeply nested JSON inside string data and non-finite numeric values
    deep = {"cmd": "report", "sid": "158d0001", "model": "lumi.sensor_ht",
            "data": "[" * 3000 + "]" * 3000}
    assert conv.decode(deep) == ([], [])
    inf_msg = {"cmd": "report", "sid": "158d0001", "model": "lumi.sensor_ht",
               "data": {"temperature": "inf", "humidity": "nan", "voltage": float("inf")}}
    assert conv.decode(inf_msg) == ([], [])
