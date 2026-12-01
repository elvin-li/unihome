"""MIPS frame and payload shapes as the real central hub uses them (fixture values only)."""
import json
import struct

import pytest

from unihome.core import bus as B
from unihome.core.types import PropKey, TransportKind
from unihome.transports.central_mips import protocol as P

from .test_transport import FAST, browser_for, hub, pki, tr, until  # noqa: F401  (fixtures)


def test_frame_bytes_exact():
    raw = P.pack_frame(7, '{"a":1}', ret_topic="123/reply")
    want = (struct.pack("<IBI", 4, 0, 7)
            + struct.pack("<IB", 6, 3) + b"local\x00"
            + struct.pack("<IB", 10, 1) + b"123/reply\x00"
            + struct.pack("<IB", 8, 2) + b'{"a":1}\x00')
    assert raw == want
    fr = P.unpack_frame(raw)
    assert (fr.mid, fr.sender, fr.ret_topic, fr.payload) == (7, "local", "123/reply", '{"a":1}')


def test_frame_rejects_garbage():
    assert P.unpack_frame(b"") is None
    assert P.unpack_frame(b"\x01\x02") is None
    assert P.unpack_frame(struct.pack("<IB", 99, 2) + b"short") is None
    assert P.decode_reply(b'{"id":1}') is None  # plain JSON is not a frame
    # unknown record types are skipped
    raw = struct.pack("<IB", 1, 9) + b"x" + P.pack_frame(3, "{}", sender=None)
    assert P.unpack_frame(raw).mid == 3


def test_topics_and_payloads():
    assert P.base_filters("42") == ["42/#", "master/appMsg/devListChange"]
    assert P.prop_filter("9") == "master/appMsg/notify/iot/9/property/#"
    assert P.event_filter("9") == "master/appMsg/notify/iot/9/event/#"
    assert P.request_topic(P.M_SET) == "master/proxy/rpcReq"
    assert P.set_payload("9", 2, 1, True, 5) == {
        "did": "9", "rpc": {"id": 5, "method": "set_properties",
                            "params": [{"did": "9", "siid": 2, "piid": 1, "value": True}]}}
    assert P.action_payload("9", 3, 1, [1], 6)["rpc"]["params"] == {"did": "9", "siid": 3, "aiid": 1, "in": [1]}
    assert P.devlist_payload(["1"])["filter"] == {"did": ["1"]}
    assert "filter" not in P.devlist_payload()


def test_parse_notify_shapes():
    f = lambda o: P.pack_frame(0, json.dumps(o), sender=None)  # noqa: E731
    n = P.parse_notify("c", "c/appMsg/notify/iot/9/property/2.1", f({"did": "9", "siid": 2, "piid": 1, "value": 3}))
    assert (n.kind, n.did, n.siid, n.iid, n.body["value"]) == ("property", "9", 2, 1, 3)
    assert P.parse_notify("c", "c/appMsg/notify/iot/9/property/2.1", f({"did": "9"})) is None
    e = P.parse_notify("c", "c/appMsg/notify/iot/9/event/4.1", f({"did": "9", "siid": 4, "eiid": 1}))
    assert e.body["arguments"] == []
    assert P.parse_notify("x", "c/appMsg/notify/iot/9/event/4.1", f({})) is None
    assert P.parse_devlist_change(f({"devList": ["1", 2]})) == ["1", "2"]
    assert P.parse_devlist_change(f({"devList": []})) is None


async def test_spec_v2_and_push_flags(tr, hub):
    hub.devices["1004"] = {"name": "Old", "model": "m", "urn": "u", "online": True,
                           "specV2Access": False, "pushAvailable": False}
    hub.devices["1005"] = {"name": "NoUrn", "model": "m", "online": True}
    await tr.list_devices()
    assert not tr.can_reach("1004") and "1005" not in tr._devices
    subs = next(iter(hub.subs.values()))
    assert not any("/1004/" in f for f in subs)


async def test_scenes(tr, hub):
    assert await tr.list_scenes() == [{"id": "s1", "name": "Movie"}]
    assert (await tr.run_scene("s1"))["code"] == 0
    assert (await tr.run_scene("nope"))["code"] == -1
    assert hub.requests[-1] == ("proxy/execMijiaActionGroup", {"id": "nope"})


async def test_requests_are_frames_with_reply_topic(tr, hub):
    await tr.get_props([PropKey("1001", 2, 1)])
    fr = hub.frames[-1]
    assert fr.sender == "local" and fr.ret_topic == f"{tr.client_id}/reply"
    ids = [f.mid for f in hub.frames]
    assert len(set(ids)) == len(ids)


async def test_qos2_push_delivered_once(tr, hub):
    from unihome.transports.central_mips import mqtt as M
    props = []
    tr.bus.subscribe(B.PROP, props.append)
    w = hub.clients[0]
    data = hub.frame({"did": "1001", "siid": 2, "piid": 1, "value": 7})
    topic = f"{tr.client_id}/appMsg/notify/iot/1001/property/2.1"
    pkt = M.build_publish(topic, data, qos=2, packet_id=500, version=5)
    w.write(pkt + bytes((pkt[0] | 0x08,)) + pkt[1:])  # same id again with DUP set
    await w.drain()
    await until(lambda: props)
    await __import__("asyncio").sleep(0.05)
    assert len(props) == 1 and props[0].source is TransportKind.CENTRAL_MIPS
