"""R2 sec regression (S9): MQTT parsers bound the length field and packet size."""
from __future__ import annotations

import asyncio

import pytest

from unihome.transports.cloud import mqtt_client as cloud_mqtt
from unihome.transports.gateway_root import mqtt as gw_mqtt


def _reader(data: bytes, eof: bool = True) -> asyncio.StreamReader:
    r = asyncio.StreamReader()
    r.feed_data(data)
    if eof:
        r.feed_eof()
    return r


async def _serve_once(data: bytes):
    """Loopback broker: CONNACK, then ``data``, then keep the socket open."""
    async def handle(r, w):
        await r.readexactly(1)
        n = (await r.readexactly(1))[0]
        await r.readexactly(n)
        w.write(b"\x20\x02\x00\x00" + data)
        await w.drain()
        try:
            await r.read()
        finally:
            w.close()
    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


async def test_gw_rejects_five_byte_length():
    with pytest.raises(gw_mqtt.MqttProtocolError):
        await asyncio.wait_for(gw_mqtt.read_packet(_reader(b"\x30" + b"\xff\xff\xff\xff\x01", eof=False)), 1)


async def test_gw_rejects_oversized_packet_before_reading_body():
    big = gw_mqtt.MAX_PACKET + 1
    r = _reader(b"\x30" + gw_mqtt._encode_remaining_length(big), eof=False)
    with pytest.raises(gw_mqtt.MqttProtocolError):
        await asyncio.wait_for(gw_mqtt.read_packet(r), 1)  # would hang if it waited for the body


async def test_gw_accepts_packet_at_limit_shape():
    body = gw_mqtt._encode_string("t") + b"x"
    head, got = await gw_mqtt.read_packet(_reader(b"\x30" + gw_mqtt._encode_remaining_length(len(body)) + body))
    assert head == 0x30 and got == body


async def test_gw_truncated_topic_is_dropped():
    seen = []
    ok = gw_mqtt._encode_string("ok") + b"1"
    server, port = await _serve_once(b"\x30\x04\x00\x10ab" + b"\x30\x01\x00"
                                     + b"\x30" + bytes((len(ok),)) + ok)
    async with server:
        c = gw_mqtt.AsyncMqttClient("127.0.0.1", port, keepalive=0)
        c.on_message(lambda t, p: seen.append((t, p)))
        await c.connect()
        for _ in range(100):
            if seen:
                break
            await asyncio.sleep(0.01)
        assert seen == [("ok", b"1")] and c.connected   # bad ones dropped, link kept
        await c.disconnect()


async def test_gw_reader_loop_ends_on_oversize():
    server, port = await _serve_once(b"\x30" + gw_mqtt._encode_remaining_length(gw_mqtt.MAX_PACKET + 5))
    async with server:
        c = gw_mqtt.AsyncMqttClient("127.0.0.1", port, keepalive=0)
        closed = asyncio.Event()
        c.on_close(closed.set)
        await c.connect()
        await asyncio.wait_for(closed.wait(), 1)  # link dropped instead of buffering
        assert not c.connected
        await c.disconnect()


async def test_cloud_rejects_oversized_packet():
    big = cloud_mqtt.MAX_PACKET + 1
    r = _reader(b"\x30" + cloud_mqtt._varint(big), eof=False)
    with pytest.raises(cloud_mqtt.MqttError):
        await asyncio.wait_for(cloud_mqtt.read_packet(r), 1)


async def test_cloud_rejects_five_byte_length():
    r = _reader(b"\x30\xff\xff\xff\xff\x01", eof=False)
    with pytest.raises(cloud_mqtt.MqttError):
        await asyncio.wait_for(cloud_mqtt.read_packet(r), 1)
