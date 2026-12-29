"""Regression: unsolicited 0xA0/0xA1 notify frames must not be taken as query responses."""
from __future__ import annotations

import asyncio

import pytest

from unihome.platforms.midea import DeviceType, MideaLanClient
from unihome.platforms.midea.protocol import ACMode, build_uart_frame
from unihome.platforms.midea.security import encode_v2_packet

DEVICE_ID = 445566


def _c0_frame(target: int = 25) -> bytes:
    body = bytearray(22)
    body[0] = 0xC0
    body[1] = 0x01
    body[2] = ((ACMode.COOL & 0x07) << 5) | ((target - 16) & 0x0F)
    body[3] = 60
    body[11] = 26 * 2 + 50
    body[12] = 30 * 2 + 50
    body[19] = 50
    return build_uart_frame(DeviceType.AIR_CONDITIONER, 0x03, body)


def _notify_frame(kind: int) -> bytes:
    body = bytearray(22)
    body[0] = kind
    body[1] = 0x01
    return build_uart_frame(DeviceType.AIR_CONDITIONER, 0x05, body)


def _wire(frame: bytes) -> bytes:
    return encode_v2_packet(DEVICE_ID, frame)


async def _serve(handler):
    writers: list[asyncio.StreamWriter] = []

    async def _cb(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writers.append(writer)
        await handler(reader, writer)

    server = await asyncio.start_server(_cb, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return server, port, writers


async def _close(server, writers, client) -> None:
    await client.close()
    for w in writers:
        w.close()
    server.close()
    await server.wait_closed()


@pytest.mark.asyncio
async def test_query_state_skips_notify_frame_sent_before_response() -> None:
    async def handler(reader, writer):
        while await reader.read(4096):
            writer.write(_wire(_notify_frame(0xA0)) + _wire(_c0_frame(25)))
            await writer.drain()

    server, port, writers = await _serve(handler)
    client = MideaLanClient("127.0.0.1", port, device_id=DEVICE_ID, version=2, timeout=1.0)
    try:
        st = await client.query_state()
        assert st.target_temperature == 25
        assert st.power_on is True
    finally:
        await _close(server, writers, client)


@pytest.mark.asyncio
async def test_query_state_skips_notify_frame_arriving_after_response() -> None:
    async def handler(reader, writer):
        while await reader.read(4096):
            writer.write(_wire(_c0_frame(23)) + _wire(_notify_frame(0xA1)))
            await writer.drain()

    server, port, writers = await _serve(handler)
    client = MideaLanClient("127.0.0.1", port, device_id=DEVICE_ID, version=2, timeout=1.0)
    try:
        st = await client.query_state()
        assert st.target_temperature == 23
    finally:
        await _close(server, writers, client)


@pytest.mark.asyncio
async def test_stale_notify_between_polls_does_not_shift_responses() -> None:
    temps = iter([21, 22, 23])
    pushed = asyncio.Event()

    async def handler(reader, writer):
        while await reader.read(4096):
            writer.write(_wire(_c0_frame(next(temps))))
            await writer.drain()
            if not pushed.is_set():
                # Unsolicited push between two polls on the kept-alive socket.
                writer.write(_wire(_notify_frame(0xA0)) + _wire(_notify_frame(0xA1)))
                await writer.drain()
                pushed.set()

    server, port, writers = await _serve(handler)
    client = MideaLanClient("127.0.0.1", port, device_id=DEVICE_ID, version=2, timeout=1.0)
    try:
        assert (await client.query_state()).target_temperature == 21
        await pushed.wait()
        await asyncio.sleep(0.05)
        assert (await client.query_state()).target_temperature == 22
        assert (await client.query_state()).target_temperature == 23
    finally:
        await _close(server, writers, client)


@pytest.mark.asyncio
async def test_send_frame_without_expect_drops_stale_pushes_before_write() -> None:
    pushed = asyncio.Event()

    async def handler(reader, writer):
        writer.write(_wire(_notify_frame(0xA0)))
        await writer.drain()
        pushed.set()
        while await reader.read(4096):
            writer.write(_wire(_c0_frame(24)))
            await writer.drain()

    server, port, writers = await _serve(handler)
    client = MideaLanClient("127.0.0.1", port, device_id=DEVICE_ID, version=2, timeout=1.0)
    try:
        await client.connect()
        await pushed.wait()
        await asyncio.sleep(0.05)
        frames = await client.send_frame(b"\xaa" + bytes(11))
        assert frames == [_c0_frame(24)]
    finally:
        await _close(server, writers, client)


@pytest.mark.asyncio
async def test_write_path_skips_push_and_updates_last_state_from_response() -> None:
    from unihome.core.bus import EventBus
    from unihome.core.types import PropKey, PropValue
    from unihome.platforms.midea import MideaConfig, MideaTransport
    from unihome.platforms.midea.converter import TARGET_TEMP
    from unihome.platforms.midea.protocol import decode_ac_state

    response_sent = asyncio.Event()

    async def handler(reader, writer):
        # 1st request is the baseline query; the 2nd (the write) gets a push
        # first and, once the client has read it, the real 0xC0 response.
        requests = 0
        while await reader.read(4096):
            requests += 1
            if requests == 1:
                writer.write(_wire(_c0_frame(25)))
                await writer.drain()
                continue
            writer.write(_wire(_notify_frame(0xA0)))
            await writer.drain()
            await asyncio.sleep(0.05)
            writer.write(_wire(_c0_frame(19)))
            await writer.drain()
            response_sent.set()

    server, port, writers = await _serve(handler)
    cfg = MideaConfig(host="127.0.0.1", port=port, device_id=DEVICE_ID, device_type=0xAC, version=2, timeout=1.0)
    tr = MideaTransport(EventBus(), cfg, poll_interval=60.0, readback_delay=60.0)
    dev = next(iter(tr._devices.values()))
    client = dev.meta["client"]
    try:
        res = await tr._write_props(dev, [PropValue(PropKey(dev.info.did, *TARGET_TEMP), 19.0)])
        assert set(res.values()) == {0}
        assert response_sent.is_set()
        assert dev.meta["last_state"] == decode_ac_state(_c0_frame(19))
        assert dev.meta["last_state"].target_temperature == 19
    finally:
        await tr.stop()
        await _close(server, writers, client)
