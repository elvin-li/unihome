"""Fuzz/property tests for the shared MQTT client codec and receive loop (unihome/net/mqtt.py)."""
from __future__ import annotations

import asyncio
import struct

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from unihome.net import mqtt as M

from .strategies import mutate

topics = st.text(st.characters(blacklist_characters="+#\x00", blacklist_categories=("Cs",)),
                 min_size=1, max_size=40)
versions = st.sampled_from([4, 5])


@given(st.integers(0, M.MAX_REMAINING))
def test_remaining_length_round_trip(n):
    enc = M.encode_remaining_length(n)
    assert 1 <= len(enc) <= 4
    assert M.decode_varint(enc, 0) == (n, len(enc))


@given(st.one_of(st.integers(max_value=-1), st.integers(min_value=M.MAX_REMAINING + 1)))
def test_remaining_length_out_of_range(n):
    with pytest.raises(M.MqttEncodeError):
        M.encode_remaining_length(n)


@given(st.binary(max_size=8), st.integers(0, 8))
def test_decode_varint_only_mqtt_error(buf, off):
    try:
        val, end = M.decode_varint(buf, off)
    except M.MqttError:
        return
    assert 0 <= val <= M.MAX_REMAINING and off < end <= off + 4


@given(topics, st.binary(max_size=300), st.sampled_from([0, 1, 2]), st.integers(1, 0xFFFF),
       st.booleans(), st.booleans(), versions)
def test_publish_round_trip(topic, payload, qos, pid, retain, dup, version):
    pkt = M.build_publish(topic, payload, qos, pid, retain, dup=dup, version=version, check_topic=True)
    hdr = pkt[0]
    n, off = M.decode_varint(pkt, 1)
    body = pkt[off:]
    assert n == len(body)
    msg = M.parse_publish(hdr, body, version)
    assert msg == M.Publish(topic, payload, qos, retain, dup, pid if qos else None)


@given(st.integers(0, 255), st.binary(max_size=60), versions)
def test_parse_publish_only_mqtt_error(hdr, body, version):
    try:
        msg = M.parse_publish(hdr, body, version)
    except M.MqttError:
        return
    assert isinstance(msg.topic, str) and isinstance(msg.payload, bytes)
    assert len(msg.payload) <= len(body)
    assert msg.qos in (0, 1, 2)          # QoS 3 is a malformed packet
    assert (msg.packet_id is None) == (msg.qos == 0)


def test_parse_publish_rejects_qos3():
    # regression: QoS 3 was accepted and answered like QoS 2 (PUBREC)
    with pytest.raises(M.MqttError, match="QoS"):
        M.parse_publish(M.PUBLISH | 0x06, b"\x00\x01t\x00\x01x")


@given(st.binary(max_size=30), versions)
def test_ack_parsers_only_mqtt_error(body, version):
    try:
        codes = M.ack_codes(body, version)
    except M.MqttError:
        codes = []
    assert all(0 <= c <= 255 for c in codes)
    assert 0 <= M.ack_reason(body) <= 255


@given(st.integers(1, 0xFFFF), st.lists(st.tuples(topics, st.sampled_from([0, 1, 2])), min_size=1, max_size=5),
       versions)
def test_subscribe_layout(pid, filters, version):
    pkt = M.build_subscribe(pid, filters, version)
    n, off = M.decode_varint(pkt, 1)
    assert pkt[0] == M.SUBSCRIBE | 0x02 and n == len(pkt) - off
    assert struct.unpack_from(">H", pkt, off)[0] == pid


@given(st.lists(st.sampled_from(["a", "b", "+", "#", ""]), min_size=1, max_size=5),
       st.lists(st.sampled_from(["a", "b", "c", ""]), min_size=1, max_size=5))
def test_topic_matches_properties(fparts, tparts):
    flt, topic = "/".join(fparts), "/".join(tparts)
    assert M.topic_matches(topic, topic)
    assert M.topic_matches("#", topic)
    if "#" not in fparts and "+" not in fparts:
        assert M.topic_matches(flt, topic) == (flt == topic)


def _reader(data: bytes, eof: bool = True) -> asyncio.StreamReader:
    r = asyncio.StreamReader()
    r.feed_data(data)
    if eof:
        r.feed_eof()
    return r


@given(st.binary(max_size=40), st.integers(0, 64))
def test_read_packet_only_mqtt_or_eof(data, cap):
    async def go():
        try:
            hdr, body = await M.read_packet(_reader(data), cap)
        except (M.MqttError, asyncio.IncompleteReadError):
            return
        assert len(body) <= cap and 0 <= hdr <= 255
    asyncio.run(go())


def test_read_packet_cap_checked_before_body():
    # a 200 MB claim must be refused from the length bytes alone
    async def go():
        r = _reader(bytes([M.PUBLISH]) + M.encode_remaining_length(200_000_000), eof=False)
        with pytest.raises(M.MqttError, match="too large"):
            await asyncio.wait_for(M.read_packet(r, 1024), 1)
    asyncio.run(go())


def test_build_connect_never_puts_password_in_repr():
    pkt = M.build_connect("cid", 30, "user", "FAKE-PASSWORD")
    assert b"FAKE-PASSWORD" in pkt   # on the wire, of course
    s = M.MqttSession("cid")
    assert "FAKE-PASSWORD" not in repr(s)


# ---- the receive loop against a hostile broker --------------------------------
def _frames():
    pub = st.builds(lambda t, p, q, pid, v: M.build_publish(t, p, q, pid, version=4),
                    topics, st.binary(max_size=20), st.sampled_from([0, 1, 2]), st.integers(1, 0xFFFF),
                    st.just(4))
    raw = st.builds(lambda h, b: bytes([h]) + M.encode_remaining_length(len(b)) + b,
                    st.integers(0, 255), st.binary(max_size=20))
    return st.lists(st.one_of(pub, raw, pub.flatmap(mutate)), max_size=8)


async def _hostile_broker_run(frames: list[bytes], version: int) -> tuple[list, list, list]:
    got, closed, loop_errors = [], [], []
    loop = asyncio.get_running_loop()
    loop.set_exception_handler(lambda _l, ctx: loop_errors.append(ctx))
    done = asyncio.Event()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await M.read_packet(reader)                   # CONNECT
            writer.write(M.packet(M.CONNACK, b"\x00\x00"))
            for f in frames:
                writer.write(f)
            await writer.drain()
            await asyncio.sleep(0.01)
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    def on_close(exc):
        closed.append(exc)
        done.set()

    s = M.MqttSession("fuzz", keepalive=0, version=version, max_packet=64,
                      on_message=got.append, on_close=on_close)
    try:
        await s.open("127.0.0.1", port, timeout=2)
        try:
            await asyncio.wait_for(done.wait(), 2)
        except TimeoutError:
            pass
    finally:
        await s.close(send_disconnect=False)
        server.close()
        await server.wait_closed()
    return got, closed, loop_errors


@settings(max_examples=60)
@given(_frames(), versions)
def test_rx_loop_survives_hostile_broker(frames, version):
    got, closed, loop_errors = asyncio.run(_hostile_broker_run(frames, version))
    assert not loop_errors, loop_errors
    assert len(closed) <= 1
    for exc in closed:
        assert exc is None or isinstance(exc, (M.MqttError, *M.LINK_ERRORS))
    for msg in got:
        assert isinstance(msg, M.Publish) and len(msg.payload) <= 64


def test_rx_loop_delivers_valid_and_skips_malformed():
    frames = [M.build_publish("a/b", b"1"), bytes([M.PUBLISH, 1, 0]), M.packet(M.PUBLISH | 0x06, b"\x00\x01t\x00\x01x"),
              M.build_publish("a/c", b"2", 1, 9)]
    got, closed, errs = asyncio.run(_hostile_broker_run(frames, 4))
    assert [(m.topic, m.payload) for m in got] == [("a/b", b"1"), ("a/c", b"2")]
    assert not errs and len(closed) == 1
