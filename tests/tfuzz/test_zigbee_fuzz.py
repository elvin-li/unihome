"""Fuzz/property tests for the rooted-gateway converters: Zigbee (lumi/MIoT) reports and
events, gateway BLE events, the per-converter decoders and lumi addressing."""
from __future__ import annotations

import json

import pytest
from hypothesis import given
from hypothesis import strategies as st

from unihome.core.types import Event, PropKey, PropValue
from unihome.transports.gateway_root.converters import ble as GB
from unihome.transports.gateway_root.converters import catalog as C
from unihome.transports.gateway_root.converters import semantics as S
from unihome.transports.gateway_root.converters import zigbee as Z

from .strategies import HOSTILE_JSON, json_values

ZB_MODELS = [m.model for m in C.load().models("zigbee")][:40] or ["lumi.sensor_switch.aq2"]
MODELS = [None, "lumi.sensor_switch.aq2", "lumi.sensor_cube", "lumi.unknown.model"] + ZB_MODELS[:10]
RES_NAMES = sorted({S.effective_mi(c) for m in ZB_MODELS if (p := C.profile(m)) is not None
                    for c in p.spec if isinstance(S.effective_mi(c), str)})[:60] or ["4.1.85"]

ids = st.one_of(st.integers(-5, 300), json_values)
mi_items = st.fixed_dictionaries({}, optional={
    "siid": ids, "piid": ids, "eiid": ids, "value": json_values, "code": ids,
    "arguments": st.one_of(json_values, st.lists(st.fixed_dictionaries(
        {}, optional={"piid": ids, "value": json_values}), max_size=3)),
    "args": json_values})
lumi_items = st.fixed_dictionaries({}, optional={
    "res_name": st.one_of(st.sampled_from(RES_NAMES), json_values), "value": json_values,
    "error_code": json_values})
lists_of = lambda item: st.one_of(st.lists(st.one_of(item, json_values), max_size=4), json_values)  # noqa: E731
reports = st.fixed_dictionaries(
    {"cmd": st.sampled_from(["report", "heartbeat", "read_rsp", "write_rsp", "event", "x"]),
     "did": st.one_of(st.just("lumi.158d0001"), json_values)},
    optional={"mi_spec": lists_of(mi_items), "mi_spec_event": lists_of(mi_items),
              "params": lists_of(lumi_items), "results": lists_of(lumi_items)})
payloads = st.one_of(reports, reports.map(json.dumps), reports.map(lambda d: json.dumps(d).encode()),
                     json_values.map(json.dumps), st.binary(max_size=40))


def _ok_props(out):
    for pv in out:
        assert isinstance(pv, PropValue) and isinstance(pv.key.siid, int) and isinstance(pv.key.piid, int)
        assert isinstance(pv.code, int) and pv.key.did


def _ok_events(out):
    for ev in out:
        assert isinstance(ev, Event) and isinstance(ev.siid, int) and isinstance(ev.eiid, int)
        assert isinstance(ev.args, list) and ev.did


@given(payloads, st.sampled_from(MODELS), st.sampled_from([None, {}, {"4.1.85": (1, 1)},
                                                            {r: (9, i) for i, r in enumerate(RES_NAMES)}]))
def test_decode_report_and_event_never_raise(payload, model, res_map):
    _ok_props(Z.decode_report(payload, res_map=res_map, model=model))
    _ok_events(Z.decode_event(payload, res_map=res_map, model=model))


@pytest.mark.parametrize("doc", [
    '{"cmd":"report","did":"lumi.1","mi_spec":5}',
    '{"cmd":"report","did":"lumi.1","mi_spec":{"siid":1}}',
    '{"cmd":"report","did":"lumi.1","mi_spec":[{"siid":Infinity,"piid":1}]}',
    '{"cmd":"report","did":"lumi.1","mi_spec":[{"siid":1,"piid":1,"code":"x"}]}',
    '{"cmd":"report","did":"lumi.1","mi_spec":[{"siid":1,"piid":1,"code":-Infinity}]}',
    '{"cmd":"report","did":"lumi.1","params":[5,"x",null]}',
    '{"cmd":"report","did":"lumi.1","params":7}',
    '{"cmd":"report","did":"lumi.1","results":true}',
    '{"cmd":"report","did":"lumi.1","mi_spec_event":[{"siid":Infinity,"eiid":1}]}',
])
def test_wrong_json_types_are_skipped(doc):
    # regression: each of these raised TypeError/ValueError/OverflowError/AttributeError, so the
    # bridge dropped the whole frame (and logged a traceback)
    for model in (None, "lumi.sensor_switch.aq2"):
        for res_map in (None, {"4.1.85": (1, 1)}):
            assert Z.decode_report(doc, res_map=res_map, model=model) == []
            assert Z.decode_event(doc, res_map=res_map, model=model) == []


def test_bad_item_does_not_drop_good_ones():
    doc = ('{"cmd":"report","did":"lumi.1","mi_spec":[{"siid":Infinity,"piid":1},'
           '{"siid":1,"piid":1,"code":"x"},{"siid":2,"piid":3,"value":true},7]}')
    assert [(p.key.siid, p.key.piid, p.value) for p in Z.decode_report(doc)] == [(2, 3, True)]
    ev = ('{"cmd":"report","did":"lumi.1","mi_spec":[{"siid":4,"eiid":1,"arguments":[{"piid":1,"value":2},5]},'
          '{"siid":NaN,"eiid":1}]}')
    assert [(e.siid, e.eiid, e.args) for e in Z.decode_event(ev)] == [(4, 1, [{"piid": 1, "value": 2}])]
    # a non-list "arguments" is an event without arguments (it raised TypeError)
    ev = '{"cmd":"report","did":"lumi.1","mi_spec":[{"siid":1,"eiid":1,"arguments":3}]}'
    assert [(e.siid, e.eiid, e.args) for e in Z.decode_event(ev)] == [(1, 1, [])]


@pytest.mark.parametrize("doc", HOSTILE_JSON)
def test_hostile_json(doc):
    assert Z.decode_report(doc) == [] and Z.decode_event(doc) == []
    assert GB.decode_ble_event(doc) == ([], []) and GB.decode_ble_event(doc, model=1371) == ([], [])


@given(st.lists(st.tuples(st.integers(0, 0xFFFF), st.integers(0, 0xFFFF)), max_size=5),
       st.sampled_from([None] + ZB_MODELS[:5]))
def test_encode_get_round_trips_as_json(keys, model):
    body = json.loads(Z.encode_get("lumi.1", [PropKey("lumi.1", s, p) for s, p in keys]))
    assert body["cmd"] == "read" and body["did"] == "lumi.1"
    got = [(i["siid"], i["piid"]) for i in body.get("mi_spec", [])]
    got += [C.lumi_key(i["res_name"]) for i in body.get("params", [])]
    assert sorted(got) == sorted((s, p) for s, p in keys)


@given(st.text(max_size=16))
def test_lumi_key_never_raises(name):
    k = C.lumi_key(name)
    if k is not None:
        assert C.lumi_res_name(*k) == ".".join(str(int(x)) for x in name.split("."))


@given(st.integers(0, 999), st.integers(0, 255), st.integers(0, 99999))
def test_lumi_key_round_trip(a, b, c):
    assert C.lumi_key(C.lumi_res_name(*C.lumi_key(f"{a}.{b}.{c}"))) == C.lumi_key(f"{a}.{b}.{c}")


ALL_CONVS = [c for m in C.load().models() for c in (C.profile(m.model).spec if C.profile(m.model) else ())]
CONV_SAMPLE = list({(c.conv, c.attr): c for c in ALL_CONVS}.values())


@given(st.sampled_from(CONV_SAMPLE), st.one_of(json_values, st.binary(max_size=12).map(bytes.hex)))
def test_semantics_decode_never_raises(conv, value):
    out = S.decode(conv, value)
    assert isinstance(out, dict)


# ---- gateway BLE events -------------------------------------------------------

evt_entries = st.fixed_dictionaries({}, optional={
    "eid": st.one_of(st.sampled_from([0x1004, 0x1006, 0x100D, 0x1001, 0x0003, 0x000F, 0x1019]), json_values),
    "edata": st.one_of(st.binary(max_size=10).map(bytes.hex), json_values)})
ble_frames = st.fixed_dictionaries(
    {"method": st.sampled_from(["_async.ble_event", "x"])},
    optional={"params": st.one_of(json_values, st.fixed_dictionaries({}, optional={
        "dev": st.one_of(json_values, st.fixed_dictionaries({"did": st.one_of(st.just("blt.3.1"), json_values)})),
        "evt": lists_of(evt_entries), "gwts": json_values}))})


@given(st.one_of(ble_frames, ble_frames.map(json.dumps), json_values.map(json.dumps), st.binary(max_size=30)),
       st.sampled_from([None, "", 1371, "miaomiaoce.sensor_ht.t2", 999999]))
def test_decode_ble_event_never_raises(payload, model):
    props, events = GB.decode_ble_event(payload, model=model)
    _ok_props(props)
    _ok_events(events)


@pytest.mark.parametrize("doc", [
    '{"method":"_async.ble_event","params":5}',
    '{"method":"_async.ble_event","params":{"dev":5}}',
    '{"method":"_async.ble_event","params":{"dev":{"did":"x"},"evt":[5]}}',
    '{"method":"_async.ble_event","params":{"dev":{"did":"x"},"evt":5}}',
    '{"method":"_async.ble_event","params":{"dev":{"did":"x"},"evt":{"eid":4100}}}',
])
def test_ble_event_wrong_types(doc):
    # regression: AttributeError/TypeError on non-object params/dev/evt entries
    for model in (None, 1371):
        assert GB.decode_ble_event(doc, model=model) == ([], [])


def test_ble_event_bad_entry_does_not_drop_good_ones():
    doc = '{"method":"_async.ble_event","params":{"dev":{"did":"x"},"evt":[5,{"eid":4100,"edata":"e400"}]}}'
    props, _ = GB.decode_ble_event(doc)
    assert [(p.key.siid, p.key.piid, p.value) for p in props] == [(2, 1, 22.8), (90, 1, 22.8)]
