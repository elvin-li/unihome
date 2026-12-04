"""The tiny MQTT client, exercised against a loopback fake broker."""
from __future__ import annotations

import asyncio

from unihome.transports.gateway_root.mqtt import (
    AsyncMqttClient,
    _encode_remaining_length,
    _encode_string,
)


def test_encode_remaining_length():
    assert _encode_remaining_length(0) == b"\x00"
    assert _encode_remaining_length(127) == b"\x7f"
    assert _encode_remaining_length(128) == b"\x80\x01"
    assert _encode_remaining_length(16383) == b"\xff\x7f"


def test_encode_string():
    assert _encode_string("AB") == b"\x00\x02AB"


async def _read_remaining_length(reader: asyncio.StreamReader) -> int:
    mult, value = 1, 0
    while True:
        b = (await reader.readexactly(1))[0]
        value += (b & 0x7F) * mult
        if not (b & 0x80):
            return value
        mult *= 128


async def test_client_connect_subscribe_receive_publish():
    received_by_broker: list[tuple[str, bytes]] = []
    push_topic, push_payload = "zigbee/send", b'{"cmd":"report"}'

    async def broker(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        # CONNECT
        await reader.readexactly(1)
        rl = await _read_remaining_length(reader)
        await reader.readexactly(rl)
        writer.write(bytes((0x20, 0x02, 0x00, 0x00)))  # CONNACK accepted
        await writer.drain()
        while True:
            try:
                head = (await reader.readexactly(1))[0]
            except asyncio.IncompleteReadError:
                return
            rl = await _read_remaining_length(reader)
            body = await reader.readexactly(rl) if rl else b""
            ptype = head & 0xF0
            if ptype == 0x80:  # SUBSCRIBE -> SUBACK, then push a PUBLISH
                pid = body[:2]
                writer.write(bytes((0x90, 0x03)) + pid + bytes((0x00,)))
                payload = (len(push_topic).to_bytes(2, "big")
                           + push_topic.encode() + push_payload)
                writer.write(bytes((0x30,)) + _rl(len(payload)) + payload)
                await writer.drain()
            elif ptype == 0x30:  # PUBLISH from client
                tlen = int.from_bytes(body[:2], "big")
                topic = body[2:2 + tlen].decode()
                received_by_broker.append((topic, body[2 + tlen:]))
            elif ptype == 0xC0:  # PINGREQ
                writer.write(bytes((0xD0, 0x00)))
                await writer.drain()
            elif ptype == 0xE0:  # DISCONNECT
                writer.close()
                return

    def _rl(n: int) -> bytes:
        return _encode_remaining_length(n)

    server = await asyncio.start_server(broker, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    got: list[tuple[str, bytes]] = []

    async def on_msg(topic: str, payload: bytes) -> None:
        got.append((topic, payload))

    async with server:
        client = AsyncMqttClient("127.0.0.1", port, keepalive=0)
        client.on_message(on_msg)
        await client.connect()
        await client.subscribe([push_topic])
        await asyncio.sleep(0.05)  # let the pushed PUBLISH arrive
        await client.publish("zigbee/recv", b'{"cmd":"read"}')
        await asyncio.sleep(0.05)
        await client.disconnect()

    assert got == [(push_topic, push_payload)]
    assert received_by_broker == [("zigbee/recv", b'{"cmd":"read"}')]
