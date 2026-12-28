import asyncio
import hashlib
import hmac
import os
import struct

import pytest

from unihome.transports.xiaomihub.link import codec as C
from unihome.transports.xiaomihub.link.client import (
    FEATURE_FRAME_AUTH,
    MAC_DIR_C2S,
    MAC_DIR_S2C,
    Endpoint,
    LinkAuthError,
    LinkClient,
    LinkError,
    LinkRemoteError,
    _RawFrameDecoder,
    _strip_frame_length,
    client_proof,
    derive_session_mac_keys,
    server_proof,
    unix_socket_present,
    unwrap_auth_frame,
    wrap_auth_frame,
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


# ---- LINK-01: frame-auth negotiation & proof binding ---------------------


def test_proofs_and_auth_frame_wire_format():
    key = b"shared-secret"
    cnonce = b"c" * 16
    snonce = b"s" * 16

    # features=0 matches exact legacy HMAC vectors
    assert server_proof(key, cnonce, snonce) == hmac.new(
        key, b"xhl1-server" + cnonce + snonce, hashlib.sha256
    ).digest()
    assert client_proof(key, cnonce, snonce) == hmac.new(
        key, b"xhl1-client" + snonce + cnonce, hashlib.sha256
    ).digest()
    assert server_proof(key, cnonce, snonce, features=0) == server_proof(key, cnonce, snonce)

    # features!=0 appends big-endian uint32 feature mask
    s_feat = server_proof(key, cnonce, snonce, features=FEATURE_FRAME_AUTH)
    c_feat = client_proof(key, cnonce, snonce, features=FEATURE_FRAME_AUTH)
    assert s_feat == hmac.new(
        key, b"xhl1-server" + cnonce + snonce + struct.pack(">I", FEATURE_FRAME_AUTH), hashlib.sha256
    ).digest()
    assert c_feat == hmac.new(
        key, b"xhl1-client" + snonce + cnonce + struct.pack(">I", FEATURE_FRAME_AUTH), hashlib.sha256
    ).digest()
    assert s_feat != server_proof(key, cnonce, snonce)

    c2s_key, s2c_key = derive_session_mac_keys(key, cnonce, snonce)
    assert c2s_key != s2c_key
    inner = _strip_frame_length(C.encode_frame(C.PING, 7, None))
    wrapped = wrap_auth_frame(c2s_key, MAC_DIR_C2S, 1, inner)
    raw_payloads = _RawFrameDecoder().feed(wrapped)
    assert len(raw_payloads) == 1
    payload = raw_payloads[0]
    assert payload[0] == MAC_DIR_C2S
    assert struct.unpack_from(">Q", payload, 1)[0] == 1
    assert len(payload) == 9 + len(inner) + 32

    seq, got_inner = unwrap_auth_frame(c2s_key, MAC_DIR_C2S, 0, payload)
    assert seq == 1 and got_inner == inner

    # Replay / out-of-order, wrong direction, tampered tag, and wrong key rejected
    with pytest.raises(C.CodecError, match="replay"):
        unwrap_auth_frame(c2s_key, MAC_DIR_C2S, 1, payload)
    with pytest.raises(C.CodecError, match="direction"):
        unwrap_auth_frame(c2s_key, MAC_DIR_S2C, 0, payload)
    tampered = payload[:-1] + bytes([payload[-1] ^ 0xFF])
    with pytest.raises(C.CodecError, match="tag"):
        unwrap_auth_frame(c2s_key, MAC_DIR_C2S, 0, tampered)
    with pytest.raises(C.CodecError, match="tag"):
        unwrap_auth_frame(s2c_key, MAC_DIR_C2S, 0, payload)


@pytest.mark.parametrize("include_zero_features", [False, True])
async def test_legacy_5_elem_and_zero_feature_handshake_with_key(include_zero_features: bool):
    hello_features_seen = []

    async def legacy_srv(r, w):
        ft, _, body = await C.read_frame(r)
        assert ft == C.HELLO
        hello_features_seen.append(body[3])
        cnonce = body[2]
        snonce = b"L" * 16
        welcome = [C.VERSION, "legacy", snonce, True, server_proof(KEY.encode(), cnonce, snonce)]
        if include_zero_features:
            welcome.append(0)
        w.write(C.encode_frame(C.WELCOME, 0, welcome))
        await w.drain()
        ft, _, abody = await C.read_frame(r)
        assert ft == C.AUTH and abody == [client_proof(KEY.encode(), cnonce, snonce)]
        w.write(C.encode_frame(C.READY, 0, [0]))
        await w.drain()
        ft, seq, _ = await C.read_frame(r)
        assert ft == C.PING
        w.write(C.encode_frame(C.PONG, seq))
        await w.drain()
        w.close()

    srv = await asyncio.start_server(legacy_srv, "127.0.0.1", 0)
    c = LinkClient(Endpoint("tcp", "127.0.0.1", srv.sockets[0].getsockname()[1]), key=KEY.encode(), keepalive=0.0)
    try:
        await c.connect()
        assert hello_features_seen == [FEATURE_FRAME_AUTH]
        assert c.authenticated is True
        assert c.frame_auth is False
        assert await c.ping(1.0) >= 0
    finally:
        await c.close()
        srv.close()


async def test_frame_auth_6_elem_handshake_and_seq_framing():
    pushes = []
    rx_seqs = []
    bye_seen = asyncio.Event()

    async def auth_srv(r, w):
        ft, _, body = await C.read_frame(r)
        assert ft == C.HELLO and body[3] & FEATURE_FRAME_AUTH
        cnonce = body[2]
        snonce = b"F" * 16
        k = KEY.encode()
        sproof = server_proof(k, cnonce, snonce, features=FEATURE_FRAME_AUTH)
        w.write(C.encode_frame(C.WELCOME, 0, [C.VERSION, "auth-hub", snonce, True, sproof, FEATURE_FRAME_AUTH]))
        await w.drain()
        ft, _, abody = await C.read_frame(r)
        assert ft == C.AUTH and abody == [client_proof(k, cnonce, snonce, features=FEATURE_FRAME_AUTH)]
        c2s_key, s2c_key = derive_session_mac_keys(k, cnonce, snonce)
        w.write(C.encode_frame(C.READY, 0, [FEATURE_FRAME_AUTH]))
        await w.drain()

        raw_dec = _RawFrameDecoder()
        last_rx = 0
        tx_seq = 0
        while True:
            chunk = await r.read(4096)
            if not chunk:
                break
            for payload in raw_dec.feed(chunk):
                last_rx, inner = unwrap_auth_frame(c2s_key, MAC_DIR_C2S, last_rx, payload)
                rx_seqs.append(last_rx)
                mft, mseq, mbody = C.decode_frame_inner(inner)
                if mft == C.SUB:
                    tx_seq += 1
                    w.write(wrap_auth_frame(s2c_key, MAC_DIR_S2C, tx_seq, _strip_frame_length(C.encode_frame(C.RESULT, mseq, {"ok": True}))))
                    tx_seq += 1
                    w.write(wrap_auth_frame(s2c_key, MAC_DIR_S2C, tx_seq, _strip_frame_length(C.encode_frame(C.PROPS, 0, [[0, 2, 1, True]]))))
                    await w.drain()
                elif mft == C.PING:
                    tx_seq += 1
                    w.write(wrap_auth_frame(s2c_key, MAC_DIR_S2C, tx_seq, _strip_frame_length(C.encode_frame(C.PONG, mseq))))
                    await w.drain()
                elif mft == C.BYE:
                    bye_seen.set()
                    w.close()
                    return

    srv = await asyncio.start_server(auth_srv, "127.0.0.1", 0)
    c = LinkClient(
        Endpoint("tcp", "127.0.0.1", srv.sockets[0].getsockname()[1]),
        key=KEY.encode(),
        keepalive=0.0,
        on_push=lambda t, b: pushes.append((t, b)),
    )
    try:
        await c.connect()
        assert c.authenticated is True
        assert c.frame_auth is True
        assert await c.request(C.SUB, None, 1.0) == {"ok": True}
        assert await c.ping(1.0) >= 0
        for _ in range(50):
            if pushes:
                break
            await asyncio.sleep(0.01)
        assert pushes == [(C.PROPS, [[0, 2, 1, True]])]
        await c.close()
        await asyncio.wait_for(bye_seen.wait(), 1.0)
    finally:
        await c.close()
        srv.close()
    assert rx_seqs == [1, 2, 3]  # SUB, PING, BYE


async def test_frame_auth_tampered_mac_aborts_link():
    async def tamper_srv(r, w):
        ft, _, body = await C.read_frame(r)
        cnonce = body[2]
        snonce = b"T" * 16
        k = KEY.encode()
        sproof = server_proof(k, cnonce, snonce, features=FEATURE_FRAME_AUTH)
        w.write(C.encode_frame(C.WELCOME, 0, [C.VERSION, "tamper", snonce, True, sproof, FEATURE_FRAME_AUTH]))
        await w.drain()
        await C.read_frame(r)
        _, s2c_key = derive_session_mac_keys(k, cnonce, snonce)
        w.write(C.encode_frame(C.READY, 0, [FEATURE_FRAME_AUTH]))
        bad = bytearray(wrap_auth_frame(s2c_key, MAC_DIR_S2C, 1, _strip_frame_length(C.encode_frame(C.PROPS, 0, [[0, 2, 1, True]]))))
        bad[-1] ^= 0x01
        w.write(bytes(bad))
        await w.drain()
        await asyncio.sleep(1.0)
        w.close()

    srv = await asyncio.start_server(tamper_srv, "127.0.0.1", 0)
    c = LinkClient(Endpoint("tcp", "127.0.0.1", srv.sockets[0].getsockname()[1]), key=KEY.encode(), keepalive=0.0)
    try:
        await c.connect()
        await asyncio.wait_for(c.closed.wait(), 2.0)
        assert isinstance(c.close_reason, C.CodecError)
        assert "tag" in str(c.close_reason)
    finally:
        await c.close()
        srv.close()


async def test_frame_auth_proof_mismatch_and_downgrade_detection():
    # 1. Server claims FEATURE_FRAME_AUTH in WELCOME but sends mismatched/forged proof (features=0x02)
    async def bad_proof_srv(r, w):
        _, _, body = await C.read_frame(r)
        cnonce = body[2]
        snonce = b"P" * 16
        forged_sproof = server_proof(KEY.encode(), cnonce, snonce, features=0x02)
        w.write(C.encode_frame(C.WELCOME, 0, [C.VERSION, "badproof", snonce, True, forged_sproof, FEATURE_FRAME_AUTH]))
        await w.drain()
        await asyncio.sleep(0.1)
        w.close()

    s1 = await asyncio.start_server(bad_proof_srv, "127.0.0.1", 0)
    try:
        with pytest.raises(LinkAuthError, match="prove"):
            await LinkClient(
                Endpoint("tcp", "127.0.0.1", s1.sockets[0].getsockname()[1]),
                key=KEY.encode(),
                keepalive=0.0,
            ).connect()
    finally:
        s1.close()

    # 1b. XiaomiHub v0.6.7 canonical LINK-03 server (features=0 proof + WELCOME/READY[FEATURE_FRAME_AUTH])
    async def v067_srv(r, w):
        _, _, body = await C.read_frame(r)
        cnonce = body[2]
        snonce = b"V" * 16
        v067_sproof = server_proof(KEY.encode(), cnonce, snonce, features=0)
        w.write(C.encode_frame(C.WELCOME, 0, [C.VERSION, "xh-v067", snonce, True, v067_sproof, FEATURE_FRAME_AUTH]))
        await w.drain()
        ft_a, _, abody = await C.read_frame(r)
        assert ft_a == C.AUTH and abody == [client_proof(KEY.encode(), cnonce, snonce, features=0)]
        w.write(C.encode_frame(C.READY, 0, [FEATURE_FRAME_AUTH]))
        await w.drain()
        await asyncio.sleep(0.05)
        w.close()

    s1b = await asyncio.start_server(v067_srv, "127.0.0.1", 0)
    c1b = LinkClient(
        Endpoint("tcp", "127.0.0.1", s1b.sockets[0].getsockname()[1]),
        key=KEY.encode(),
        keepalive=0.0,
    )
    try:
        await c1b.connect()
        assert c1b.authenticated is True
        assert c1b.frame_auth is True
        assert c1b.server_name == "xh-v067"
    finally:
        await c1b.close()
        s1b.close()

    # 2. Server negotiates FEATURE_FRAME_AUTH in WELCOME then strips it in READY
    async def downgrade_ready_srv(r, w):
        _, _, body = await C.read_frame(r)
        cnonce = body[2]
        snonce = b"D" * 16
        sproof = server_proof(KEY.encode(), cnonce, snonce, features=FEATURE_FRAME_AUTH)
        w.write(C.encode_frame(C.WELCOME, 0, [C.VERSION, "downgrade", snonce, True, sproof, FEATURE_FRAME_AUTH]))
        await w.drain()
        await C.read_frame(r)
        w.write(C.encode_frame(C.READY, 0, [0]))
        await w.drain()
        await asyncio.sleep(0.1)
        w.close()

    s2 = await asyncio.start_server(downgrade_ready_srv, "127.0.0.1", 0)
    try:
        with pytest.raises(LinkAuthError, match="downgraded"):
            await LinkClient(
                Endpoint("tcp", "127.0.0.1", s2.sockets[0].getsockname()[1]),
                key=KEY.encode(),
                keepalive=0.0,
            ).connect()
    finally:
        s2.close()

    # 3. Server omits FEATURE_FRAME_AUTH in WELCOME then unexpectedly sets it in READY
    async def unexpected_ready_srv(r, w):
        _, _, body = await C.read_frame(r)
        cnonce = body[2]
        snonce = b"U" * 16
        sproof = server_proof(KEY.encode(), cnonce, snonce, features=0)
        w.write(C.encode_frame(C.WELCOME, 0, [C.VERSION, "unexpected", snonce, True, sproof]))
        await w.drain()
        await C.read_frame(r)
        w.write(C.encode_frame(C.READY, 0, [FEATURE_FRAME_AUTH]))
        await w.drain()
        await asyncio.sleep(0.1)
        w.close()

    s3 = await asyncio.start_server(unexpected_ready_srv, "127.0.0.1", 0)
    try:
        with pytest.raises(LinkAuthError, match="unexpected frame auth"):
            await LinkClient(
                Endpoint("tcp", "127.0.0.1", s3.sockets[0].getsockname()[1]),
                key=KEY.encode(),
                keepalive=0.0,
            ).connect()
    finally:
        s3.close()
