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


def _gw_client(data: bytes, eof: bool = True) -> gw_mqtt.AsyncMqttClient:
    c = gw_mqtt.AsyncMqttClient()
    c._reader = _reader(data, eof)
    return c


async def test_gw_rejects_five_byte_length():
    c = _gw_client(b"\x30" + b"\xff\xff\xff\xff\x01", eof=False)
    with pytest.raises(gw_mqtt.MqttProtocolError):
        await asyncio.wait_for(c._read_packet(), 1)


async def test_gw_rejects_oversized_packet_before_reading_body():
    big = gw_mqtt.MAX_PACKET + 1
    c = _gw_client(b"\x30" + gw_mqtt._encode_remaining_length(big), eof=False)
    with pytest.raises(gw_mqtt.MqttProtocolError):
        await asyncio.wait_for(c._read_packet(), 1)  # would hang if it waited for the body


async def test_gw_accepts_packet_at_limit_shape():
    body = gw_mqtt._encode_string("t") + b"x"
    c = _gw_client(b"\x30" + gw_mqtt._encode_remaining_length(len(body)) + body)
    head, got = await c._read_packet()
    assert head == 0x30 and got == body


async def test_gw_truncated_topic_is_dropped():
    seen = []
    c = gw_mqtt.AsyncMqttClient()
    c.on_message(lambda t, p: seen.append((t, p)))
    await c._dispatch_publish(0x30, b"\x00\x10ab")
    await c._dispatch_publish(0x30, b"\x00")
    assert seen == []


async def test_gw_reader_loop_ends_on_oversize():
    c = _gw_client(b"\x30" + gw_mqtt._encode_remaining_length(gw_mqtt.MAX_PACKET + 5), eof=False)
    await asyncio.wait_for(c._reader_loop(), 1)  # returns instead of buffering


async def test_cloud_rejects_oversized_packet():
    big = cloud_mqtt.MAX_PACKET + 1
    r = _reader(b"\x30" + cloud_mqtt._varint(big), eof=False)
    with pytest.raises(cloud_mqtt.MqttError):
        await asyncio.wait_for(cloud_mqtt.read_packet(r), 1)


async def test_cloud_rejects_five_byte_length():
    r = _reader(b"\x30\xff\xff\xff\xff\x01", eof=False)
    with pytest.raises(cloud_mqtt.MqttError):
        await asyncio.wait_for(cloud_mqtt.read_packet(r), 1)
