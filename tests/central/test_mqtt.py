import asyncio

import pytest

from unihome.transports.central_mips import mqtt as M


def test_remaining_length():
    for n, enc in ((0, b"\x00"), (127, b"\x7f"), (128, b"\x80\x01"), (16383, b"\xff\x7f"),
                   (2097152, b"\x80\x80\x80\x01")):
        assert M.encode_remaining_length(n) == enc
    with pytest.raises(ValueError):
        M.encode_remaining_length(268_435_456)


def test_publish_roundtrip():
    pkt = M.build_publish("a/b", b"xyz", qos=1, packet_id=7)
    hdr, rest = pkt[0], pkt[2:]
    assert M.parse_publish(hdr, rest) == ("a/b", 1, 7, b"xyz")
    with pytest.raises(ValueError):
        M.build_publish("a/+", b"")
    with pytest.raises(ValueError):
        M.build_publish("a", b"", qos=3)


def test_v5_encoding():
    c = M.build_connect("cid", 60, version=5)
    body = c[2:]
    assert body[:6] == b"\x00\x04MQTT" and body[6] == 5 and body[7] == 0x02
    assert body[8:10] == b"\x00\x3c" and body[10] == 0  # empty property block
    pkt = M.build_publish("t/x", b"p", qos=2, packet_id=9, version=5)
    assert pkt[0] == 0x34
    assert M.parse_publish(pkt[0], pkt[2:], version=5) == ("t/x", 2, 9, b"p")
    sub = M.build_subscribe(3, [("a/#", 2)], version=5)
    assert sub[2:5] == b"\x00\x03\x00" and sub[-1] == 2
    # SUBACK with a property block, then reason codes
    assert M.ack_codes(M.SUBACK, b"\x00\x03\x03\x1f\x00\x00\x02", 5) == [2]
    assert M.build_ack(M.PUBREL, 5) == b"\x62\x02\x00\x05"


def test_topic_match():
    assert M.topic_matches("c/appMsg/notify/iot/1/property/#", "c/appMsg/notify/iot/1/property/2.1")
    assert M.topic_matches("a/+/c", "a/b/c")
    assert not M.topic_matches("a/+/c", "a/b/d")
    assert not M.topic_matches("a/b", "a/b/c")
    assert M.topic_matches("#", "x")


async def test_read_packet_rejects_huge():
    r = asyncio.StreamReader()
    r.feed_data(b"\x30\xff\xff\xff\x7f")
    with pytest.raises(M.MqttError):
        await M.read_packet(r)


async def test_connect_refused_port():
    c = M.MqttClient("x", keepalive=0)
    with pytest.raises(M.MqttError):
        await c.connect("127.0.0.1", 1, ssl_ctx=None, timeout=1)
    assert not c.connected
