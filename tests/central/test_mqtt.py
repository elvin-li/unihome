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
        M.build_publish("a", b"", qos=2)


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
