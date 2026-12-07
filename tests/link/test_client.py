import asyncio
import os

import pytest

from unihome.transports.xiaomihub.link import codec as C
from unihome.transports.xiaomihub.link.client import (
    Endpoint, LinkAuthError, LinkClient, LinkError, LinkRemoteError, unix_socket_present,
)

from .refserver import RefLinkServer

KEY = "fake-test-key"


async def _srv(**kw):
    s = RefLinkServer(**kw)
    s.add("1001", "xiaomi.switch.t1", name="lamp")
    return s


async def test_unix_handshake_sub_and_set(sockdir):
    srv = await _srv()
    path = os.path.join(sockdir, "link.sock")
    await srv.start_unix(path)
    assert unix_socket_present(path) and not unix_socket_present(sockdir)
    pushes = []
    c = LinkClient(Endpoint("unix", path), on_push=lambda t, b: pushes.append((t, b)))
    try:
        await c.connect()
        assert c.server_name == "ref-xiaomihub" and not c.authenticated and c.endpoint.local
        snap = await c.request(C.SUB, None, 1.0)
        assert snap["devices"][0][1] == "1001" and snap["bridge_online"] is True
        assert await c.request(C.SET, [[0, 2, 1, True]], 1.0) == [0]
        for _ in range(50):
            if pushes:
                break
            await asyncio.sleep(0.01)
        assert pushes == [(C.PROPS, [[0, 2, 1, True]])]
        assert await c.ping() < 100
    finally:
        await c.close()
        await srv.stop()


async def test_tcp_requires_key_and_mutual_proof():
    srv = await (await _srv(key=KEY)).start_tcp()
    ep = Endpoint("tcp", "127.0.0.1", srv.port)
    try:
        with pytest.raises(LinkAuthError):
            await LinkClient(ep).connect()                       # no key
        with pytest.raises(LinkAuthError):
            await LinkClient(ep, key=b"wrong").connect()         # server proof mismatch
        c = LinkClient(ep, key=KEY.encode())
        await c.connect()
        assert c.authenticated
        await c.close()
    finally:
        await srv.stop()


async def test_client_with_key_rejects_server_without_proof():
    srv = await (await _srv()).start_tcp()                       # keyless (impostor) server
    try:
        with pytest.raises(LinkAuthError):
            await LinkClient(Endpoint("tcp", "127.0.0.1", srv.port), key=KEY.encode()).connect()
    finally:
        await srv.stop()


async def test_remote_error_and_close_fails_pending():
    srv = await (await _srv(set_delay=5)).start_tcp()
    c = LinkClient(Endpoint("tcp", "127.0.0.1", srv.port))
    try:
        await c.connect()
        with pytest.raises(LinkRemoteError) as ei:
            await c.request(0x55, None, 1.0)
        assert ei.value.code == C.E_UNKNOWN_TYPE
        task = asyncio.create_task(c.request(C.SET, [[0, 2, 1, True]], 3.0))
        await asyncio.sleep(0.05)
        await srv.drop_clients()
        with pytest.raises(LinkError):
            await task
        await asyncio.wait_for(c.closed.wait(), 1.0)
        assert not c.is_open
        with pytest.raises(LinkError):
            await c.request(C.PING, None, 1.0)
    finally:
        await c.close()
        await srv.stop()


async def test_connect_refused_and_timeout():
    srv = await (await _srv()).start_tcp()
    port = srv.port
    await srv.stop()
    with pytest.raises(LinkError):
        await LinkClient(Endpoint("tcp", "127.0.0.1", port)).connect()

    async def silent(r, w):           # accepts, never answers HELLO
        await asyncio.sleep(5)
    s = await asyncio.start_server(silent, "127.0.0.1", 0)
    try:
        with pytest.raises(LinkError):
            await LinkClient(Endpoint("tcp", "127.0.0.1", s.sockets[0].getsockname()[1]),
                             connect_timeout=0.2).connect()
    finally:
        s.close()


async def test_keepalive_detects_dead_peer():
    async def mute(r, w):             # completes handshake then goes silent
        await C.read_frame(r)
        w.write(C.encode_frame(C.WELCOME, 0, [1, "mute", b"n" * 16, False, None]))
        await C.read_frame(r)
        w.write(C.encode_frame(C.READY, 0, [0]))
        await asyncio.sleep(5)
    s = await asyncio.start_server(mute, "127.0.0.1", 0)
    c = LinkClient(Endpoint("tcp", "127.0.0.1", s.sockets[0].getsockname()[1]), keepalive=0.1)
    try:
        await c.connect()
        await asyncio.wait_for(c.closed.wait(), 2.0)
        assert "keepalive" in str(c.close_reason)
    finally:
        await c.close()
        s.close()


async def test_clean_eof_vs_truncated_frame():
    async def clean_eof(r, w):
        await C.read_frame(r)
        w.write(C.encode_frame(C.WELCOME, 0, [1, "eof", b"n" * 16, False, None]))
        await C.read_frame(r)
        w.write(C.encode_frame(C.READY, 0, [0]))
        await w.drain()
        w.close()

    async def truncated_frame(r, w):
        await C.read_frame(r)
        w.write(C.encode_frame(C.WELCOME, 0, [1, "trunc", b"n" * 16, False, None]))
        await C.read_frame(r)
        w.write(C.encode_frame(C.READY, 0, [0]))
        w.write(b"\x05\x12")  # declared length 5, closed after 1 byte
        await w.drain()
        w.close()

    s1 = await asyncio.start_server(clean_eof, "127.0.0.1", 0)
    c1 = LinkClient(Endpoint("tcp", "127.0.0.1", s1.sockets[0].getsockname()[1]), keepalive=0.0)
    try:
        await c1.connect()
        await asyncio.wait_for(c1.closed.wait(), 2.0)
        assert isinstance(c1.close_reason, LinkError)
        assert "peer closed" in str(c1.close_reason)
    finally:
        await c1.close()
        s1.close()

    s2 = await asyncio.start_server(truncated_frame, "127.0.0.1", 0)
    c2 = LinkClient(Endpoint("tcp", "127.0.0.1", s2.sockets[0].getsockname()[1]), keepalive=0.0)
    try:
        await c2.connect()
        await asyncio.wait_for(c2.closed.wait(), 2.0)
        assert isinstance(c2.close_reason, asyncio.IncompleteReadError)
    finally:
        await c2.close()
        s2.close()


async def test_coalesced_frames_and_graceful_bye():
    pushes = []

    async def server_cb(r, w):
        await C.read_frame(r)
        w.write(C.encode_frame(C.WELCOME, 0, [1, "batch", b"n" * 16, False, None]))
        await C.read_frame(r)
        w.write(C.encode_frame(C.READY, 0, [0]))
        await w.drain()
        # Coalesce multiple PUSH frames followed by BYE into one write
        batch = (
            C.encode_frame(C.PROPS, 0, [[0, 2, 1, True]])
            + C.encode_frame(C.PROPS, 0, [[0, 2, 2, 75]])
            + C.encode_frame(C.BYE, 0)
        )
        w.write(batch)
        await w.drain()
        w.close()

    srv = await asyncio.start_server(server_cb, "127.0.0.1", 0)
    c = LinkClient(
        Endpoint("tcp", "127.0.0.1", srv.sockets[0].getsockname()[1]),
        keepalive=0.0,
        on_push=lambda t, b: pushes.append((t, b)),
    )
    try:
        await c.connect()
        await asyncio.wait_for(c.closed.wait(), 2.0)
        assert c.close_reason is None
        assert pushes == [(C.PROPS, [[0, 2, 1, True]]), (C.PROPS, [[0, 2, 2, 75]])]
    finally:
        await c.close()
        srv.close()
