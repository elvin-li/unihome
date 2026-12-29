"""Integration tests for Part I.2 SmartCoreIoHub transports (MQTT, ZhongHong UDP/TCP, HomeConnect WS)."""
from __future__ import annotations



import asyncio
import base64
import contextlib
import hashlib
import json
import logging
import os
import socket
import ssl
import struct
import sys
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import aiohttp
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from unihome.core.bus import EventBus
from unihome.core.native import get_native_core
from unihome.core.types import DeviceInfo, PropKey, PropValue
from unihome.net import io_hub as io_hub_mod
from unihome.net import mqtt as mqtt_mod
from unihome.net.mqtt import (
    CONNACK,
    CONNECT,
    DISCONNECT,
    PINGREQ,
    PINGRESP,
    PUBACK,
    PUBCOMP,
    PUBREC,
    PUBREL,
    SUBACK,
    SUBSCRIBE,
    MqttError,
    MqttSession,
    build_ack,
    build_publish,
    packet,
    read_packet,
)
from unihome.platforms.homeconnect import client as hc_client_mod
from unihome.platforms.homeconnect.client import HomeConnectConfig, HomeConnectLanClient
from unihome.platforms.homeconnect.protocol import HomeConnectAuthError
from unihome.platforms.zhonghong import protocol as zh_proto
from unihome.platforms.zhonghong.client import (
    ZhongHongClient,
    ZhongHongConfig,
    ZhongHongUdpClient,
)
from unihome.transports.central_mips import mqtt as mips_mqtt_mod
from unihome.transports.central_mips import protocol as mips_proto
from unihome.transports.central_mips.transport import CentralMipsConfig, CentralMipsTransport
from unihome.transports.cloud.mqtt_transport import CloudMqttTransport
from unihome.transports.cloud.oauth import CloudEndpoints, OAuthClient

from tests.helpers import poll_until
def _reset_caches() -> None:
    mqtt_mod._SYSTEM_TLS_FALLBACK.clear()
    mqtt_mod._PINNED_MTLS_FALLBACK.clear()
    hc_client_mod._NATIVE_WS_FALLBACK.clear()
@pytest.fixture(autouse=True)
async def _cleanup_io_hub():
    _reset_caches()
    await io_hub_mod.async_close_io_hub()
    yield
    await io_hub_mod.async_close_io_hub()
    _reset_caches()
def _make_self_signed_pem(cn: str = "test.local") -> tuple[bytes, bytes, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName(cn), x509.DNSName("localhost")]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    cert_pem = cert.public_bytes(serialization.Encoding.PEM)
    key_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    der = cert.public_bytes(serialization.Encoding.DER)
    return cert_pem, key_pem, hashlib.sha256(der).hexdigest().lower()
def _ctx_from_pem(cert_pem: bytes, key_pem: bytes, *, is_server: bool, verify_client: bool = False) -> ssl.SSLContext:
    import tempfile

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER if is_server else ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    with tempfile.NamedTemporaryFile("wb", suffix=".pem", delete=True) as cf, tempfile.NamedTemporaryFile(
        "wb", suffix=".pem", delete=True
    ) as kf:
        cf.write(cert_pem)
        cf.flush()
        kf.write(key_pem)
        kf.flush()
        ctx.load_cert_chain(cf.name, kf.name)
        if verify_client:
            ctx.verify_mode = ssl.CERT_NONE
    if not is_server:
        ctx.verify_mode = ssl.CERT_NONE
    return ctx
async def _read_mqtt_pkt(reader: asyncio.StreamReader) -> tuple[int, bytes]:
    return await read_packet(reader, 1_048_576)
class _DummyOAuth(OAuthClient):
    def __init__(self, endpoints: CloudEndpoints) -> None:
        self.endpoints = endpoints
        self.device_id = "ha.testdev"
        self.client_id = "123456"

    async def access_token(self, *, force_refresh: bool = False, failed_token: str | None = None) -> str:
        return "tok-test"
# ---------------------------------------------------------------------------
# 1. Lazy runtime & escape hatches
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_lazy_runtime_and_escape_hatches(monkeypatch: pytest.MonkeyPatch) -> None:
    core = get_native_core()
    sb = core.OmniSwitchboard()
    assert sb.is_runtime_running() is False
    io_hub_mod.bind_switchboard(sb)
    try:
        assert io_hub_mod.io_hub_enabled() is True
        assert io_hub_mod.io_hub_enabled("mqtt") is True

        monkeypatch.setenv("UNIHOME_DISABLE_IO_HUB_TRANSPORTS", "mqtt, ws ")
        assert io_hub_mod.io_hub_enabled("mqtt") is False
        assert io_hub_mod.io_hub_enabled("ws") is False
        assert io_hub_mod.io_hub_enabled("udp") is True
        assert io_hub_mod.io_hub_enabled("tcp") is True
        assert mqtt_mod.can_use_native_mqtt() is False

        monkeypatch.delenv("UNIHOME_DISABLE_IO_HUB_TRANSPORTS")
        monkeypatch.setenv("UNIHOME_DISABLE_IO_HUB", "1")
        assert io_hub_mod.io_hub_enabled() is False
        assert io_hub_mod.io_hub_enabled("udp") is False
        assert io_hub_mod.get_io_hub() is None
        assert sb.is_runtime_running() is False

        monkeypatch.delenv("UNIHOME_DISABLE_IO_HUB")
        hub = io_hub_mod.get_io_hub()
        assert hub is not None
        assert sb.is_runtime_running() is False

        # Opening a loopback TCP listener lazily starts Tokio runtime
        accepted = asyncio.Event()
        writers: list[asyncio.StreamWriter] = []

        async def _accept_and_close(_r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
            writers.append(w)
            accepted.set()
            w.close()
            with contextlib.suppress(Exception):
                await w.wait_closed()

        srv = await asyncio.start_server(_accept_and_close, "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        try:
            cid = await hub.open_tcp("127.0.0.1", port, on_data=lambda b: None, on_closed=lambda r: None)
            assert sb.is_runtime_running() is True
            hub.close_tcp(cid)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(accepted.wait(), timeout=1.0)
        finally:
            for w in writers:
                w.close()
            srv.close()
            if hasattr(srv, "close_clients"):
                srv.close_clients()
            await asyncio.wait_for(srv.wait_closed(), timeout=5.0)
    finally:
        await io_hub_mod.async_close_io_hub(switchboard=sb)
        sb.shutdown()
# ---------------------------------------------------------------------------
# 2. MQTT: plain, PinnedMtls, SystemTls, prop-diff QoS1/2, presence, FIFO, PING
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mqtt_plain_roundtrip_fifo_and_keepalive_ping() -> None:
    received: list[tuple[str, bytes, int]] = []
    ack_timestamps: list[float] = []
    end_t1_ts: list[float] = []
    msg1_done = asyncio.Event()
    ack_done = asyncio.Event()
    order_log: list[str] = []
    ping_rtts: list[float] = []
    closed_fut: asyncio.Future[BaseException | None] = asyncio.get_running_loop().create_future()

    async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            hdr, _body = await _read_mqtt_pkt(reader)
            assert hdr & 0xF0 == CONNECT
            writer.write(packet(CONNACK, b"\x00\x00"))
            await writer.drain()

            # Read SUBSCRIBE
            hdr, body = await _read_mqtt_pkt(reader)
            assert hdr & 0xF0 == SUBSCRIBE
            pid = struct.unpack(">H", body[:2])[0]
            writer.write(packet(SUBACK, struct.pack(">HB", pid, 1)))
            await writer.drain()

            # Push QoS 1 msg1 then QoS 0 msg2 back-to-back to verify strict FIFO + delayed PUBACK
            writer.write(build_publish("t/1", b"one", qos=1, packet_id=10))
            writer.write(build_publish("t/2", b"two", qos=0))
            await writer.drain()

            hdr_ack, body_ack = await _read_mqtt_pkt(reader)
            assert hdr_ack & 0xF0 == PUBACK
            assert struct.unpack(">H", body_ack[:2])[0] == 10
            ack_timestamps.append(time.monotonic())
            ack_done.set()

            # Wait for client PINGREQ (either manual ping() or keepalive)
            hdr_p, _ = await _read_mqtt_pkt(reader)
            if hdr_p & 0xF0 == PINGREQ:
                writer.write(packet(PINGRESP, b""))
                await writer.drain()

            # Read client DISCONNECT or wait briefly before timeout test
            with contextlib.suppress(Exception):
                await asyncio.wait_for(_read_mqtt_pkt(reader), timeout=0.4)
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    srv = await asyncio.start_server(handle_client, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]

    async def on_msg(msg: mqtt_mod.Publish) -> None:
        order_log.append(f"start:{msg.topic}")
        if msg.topic == "t/1":
            await asyncio.sleep(0.06)
            msg1_done.set()
        received.append((msg.topic, msg.payload, msg.qos))
        order_log.append(f"end:{msg.topic}")
        if msg.topic == "t/1":
            end_t1_ts.append(time.monotonic())

    sess = MqttSession(
        "c1",
        keepalive=2,
        ping_tick=0.5,
        on_message=on_msg,
        on_ping=lambda rtt: ping_rtts.append(rtt),
        on_close=lambda exc: closed_fut.done() or closed_fut.set_result(exc),
    )
    try:
        await sess.open("127.0.0.1", port, timeout=3.0)
        assert sess._native_cid is not None
        assert sess._ping_task is None  # Keepalive runs in Rust
        codes = await sess.subscribe([("t/#", 1)])
        assert codes == [1]

        await asyncio.wait_for(msg1_done.wait(), timeout=2.0)
        await asyncio.wait_for(ack_done.wait(), timeout=2.0)
        for _ in range(20):
            if len(received) == 2:
                break
            await asyncio.sleep(0.01)
        assert received == [("t/1", b"one", 1), ("t/2", b"two", 0)]
        assert order_log == ["start:t/1", "end:t/1", "start:t/2", "end:t/2"]
        assert ack_timestamps and end_t1_ts and ack_timestamps[0] >= end_t1_ts[0]

        rtt = await sess.ping(timeout=2.0)
        assert rtt >= 0.0
        assert sess.ping_rtt_ms is not None
        assert ping_rtts

        await sess.close(send_disconnect=True)
    finally:
        await sess.close(send_disconnect=False)
        srv.close()
        await srv.wait_closed()
@pytest.mark.asyncio
async def test_mqtt_keepalive_timeout_propagates_close() -> None:
    async def silent_broker(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await _read_mqtt_pkt(reader)
            writer.write(packet(CONNACK, b"\x00\x00"))
            await writer.drain()
            await asyncio.sleep(2.5)
        finally:
            writer.close()

    srv = await asyncio.start_server(silent_broker, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    closed_fut: asyncio.Future[BaseException | None] = asyncio.get_running_loop().create_future()
    sess = MqttSession(
        "c-timeout",
        keepalive=1,
        ping_tick=0.1,
        dead_after=0.3,
        on_close=lambda exc: closed_fut.done() or closed_fut.set_result(exc),
    )
    try:
        await sess.open("127.0.0.1", port, timeout=2.0)
        exc = await asyncio.wait_for(closed_fut, timeout=2.5)
        assert isinstance(exc, MqttError)
        assert "timeout" in str(exc).lower()
    finally:
        await sess.close(send_disconnect=False)
        srv.close()
        await srv.wait_closed()
@pytest.mark.asyncio
async def test_mqtt_pinned_mtls_and_pin_mismatch_and_fallback() -> None:
    srv_cert, srv_key, srv_pin = _make_self_signed_pem("hub.local")
    cli_cert, cli_key, _ = _make_self_signed_pem("client.local")
    other_cert, other_key, wrong_pin = _make_self_signed_pem("other.local")
    assert srv_pin != wrong_pin
    srv_ctx = _ctx_from_pem(srv_cert, srv_key, is_server=True, verify_client=True)
    cli_ctx = _ctx_from_pem(cli_cert, cli_key, is_server=False)

    async def tls_mqtt_server(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            hdr, _ = await _read_mqtt_pkt(reader)
            assert hdr & 0xF0 == CONNECT
            writer.write(packet(CONNACK, b"\x00\x00"))
            await writer.drain()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(_read_mqtt_pkt(reader), timeout=0.5)
        finally:
            writer.close()

    srv = await asyncio.start_server(tls_mqtt_server, "127.0.0.1", 0, ssl=srv_ctx)
    port = srv.sockets[0].getsockname()[1]
    try:
        # 1. Happy path in Rust PinnedMtls
        c_ok = mips_mqtt_mod.MqttClient("cid-ok")
        await c_ok.connect(
            "127.0.0.1",
            port,
            ssl_ctx=cli_ctx,
            expected_peer_sha256={srv_pin},
            native_tls="pinned_mtls",
            native_cert_pem=cli_cert,
            native_key_pem=cli_key,
        )
        assert c_ok._s._native_cid is not None
        assert not mqtt_mod._PINNED_MTLS_FALLBACK
        await c_ok.disconnect()

        # 2. Pin mismatch -> immediate MqttError(auth=False) + SSLCertVerificationError, NO fallback
        c_bad = mips_mqtt_mod.MqttClient("cid-bad")
        with pytest.raises(mips_mqtt_mod.MqttError) as exc_info:
            await c_bad.connect(
                "127.0.0.1",
                port,
                ssl_ctx=cli_ctx,
                expected_peer_sha256={wrong_pin},
                native_tls="pinned_mtls",
                native_cert_pem=cli_cert,
                native_key_pem=cli_key,
            )
        assert exc_info.value.auth is False
        assert isinstance(exc_info.value.__cause__, ssl.SSLCertVerificationError)
        assert not mqtt_mod._PINNED_MTLS_FALLBACK

        # 3. Non-pin TLS error or pre-CONNACK disconnect -> falls back once to OpenSSL (auth=False), caches
        async def eof_before_connack(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(_read_mqtt_pkt(reader), timeout=0.3)
            writer.close()

        eof_srv = await asyncio.start_server(eof_before_connack, "127.0.0.1", 0, ssl=srv_ctx)
        eof_port = eof_srv.sockets[0].getsockname()[1]
        try:
            # Test non-pin error with corrupt key_pem on native but valid ssl_ctx fallback
            c_fb = mips_mqtt_mod.MqttClient("cid-fb")
            await c_fb.connect(
                "127.0.0.1",
                port,
                ssl_ctx=cli_ctx,
                expected_peer_sha256={srv_pin},
                native_tls="pinned_mtls",
                native_cert_pem=cli_cert,
                native_key_pem=b"NOT-A-VALID-KEY",
            )
            assert c_fb._s._native_cid is None
            assert c_fb.connected
            cert_hash = hashlib.sha256(cli_cert).hexdigest()
            assert ("127.0.0.1", port, cert_hash) in mqtt_mod._PINNED_MTLS_FALLBACK
            await c_fb.disconnect()

            # Pre-CONNACK close -> OpenSSL also fails with IncompleteReadError, must NOT trigger auth on first Rust drop alone
            c_drop = mips_mqtt_mod.MqttClient("cid-drop")
            with pytest.raises(mips_mqtt_mod.MqttError):
                await c_drop.connect(
                    "127.0.0.1",
                    eof_port,
                    ssl_ctx=cli_ctx,
                    expected_peer_sha256={srv_pin},
                    native_tls="pinned_mtls",
                    native_cert_pem=other_cert,
                    native_key_pem=other_key,
                )
        finally:
            eof_srv.close()
            await eof_srv.wait_closed()
    finally:
        srv.close()
        await srv.wait_closed()
@pytest.mark.asyncio
async def test_mqtt_system_tls_fallback_and_tcp_no_cache() -> None:
    srv_cert, srv_key, _ = _make_self_signed_pem("localhost")
    srv_ctx = _ctx_from_pem(srv_cert, srv_key, is_server=True)
    cli_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    cli_ctx.check_hostname = False
    cli_ctx.verify_mode = ssl.CERT_NONE

    async def tls_server(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await _read_mqtt_pkt(reader)
            writer.write(packet(CONNACK, b"\x00\x00"))
            await writer.drain()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(_read_mqtt_pkt(reader), timeout=0.5)
        finally:
            writer.close()

    srv = await asyncio.start_server(tls_server, "127.0.0.1", 0, ssl=srv_ctx)
    port = srv.sockets[0].getsockname()[1]
    try:
        # Self-signed server fails Rust SystemTls ("tls: ...") -> falls back using ssl_factory -> succeeds & caches
        sess = MqttSession("sys-fb")
        await sess.open(
            "127.0.0.1",
            port,
            native_tls="system",
            ssl_factory=lambda: asyncio.sleep(0, result=cli_ctx),
        )
        assert sess.connected and sess._native_cid is None
        assert ("127.0.0.1", port) in mqtt_mod._SYSTEM_TLS_FALLBACK
        await sess.close(send_disconnect=False)

        # TCP connection refused must NOT trigger fallback or populate cache
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        closed_port = sock.getsockname()[1]
        sock.close()
        calls = 0

        async def _never_called() -> ssl.SSLContext:
            nonlocal calls
            calls += 1
            return cli_ctx

        sess_refused = MqttSession("sys-refused")
        with pytest.raises(OSError):
            await sess_refused.open(
                "127.0.0.1",
                closed_port,
                native_tls="system",
                ssl_factory=_never_called,
                timeout=1.5,
            )
        assert calls == 0
        assert ("127.0.0.1", closed_port) not in mqtt_mod._SYSTEM_TLS_FALLBACK
    finally:
        srv.close()
        await srv.wait_closed()
@pytest.mark.asyncio
async def test_mqtt_rust_prop_diff_qos1_qos2_presence_debug_and_invalidate(
    caplog: pytest.LogCaptureFixture,
) -> None:
    acks_seen: list[tuple[int, int]] = []
    srv_writer_box: list[asyncio.StreamWriter] = []
    ready_to_push = asyncio.Event()

    async def broker(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        srv_writer_box.append(writer)
        try:
            await _read_mqtt_pkt(reader)
            writer.write(packet(CONNACK, b"\x00\x00\x00"))
            await writer.drain()
            hdr, body = await _read_mqtt_pkt(reader)
            if hdr & 0xF0 == SUBSCRIBE:
                pid = struct.unpack(">H", body[:2])[0]
                writer.write(packet(SUBACK, struct.pack(">HBB", pid, 0, 1)))
                await writer.drain()
            ready_to_push.set()
            while True:
                pkt = await _read_mqtt_pkt(reader)
                h, b = pkt
                kind = h & 0xF0
                if kind == DISCONNECT:
                    break
                if kind in (PUBACK, PUBREC, PUBREL, PUBCOMP) and len(b) >= 2:
                    pid = struct.unpack(">H", b[:2])[0]
                    acks_seen.append((kind, pid))
                    if kind == PUBREC:
                        writer.write(build_ack(PUBREL, pid))
                        await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    srv = await asyncio.start_server(broker, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    bus = EventBus()
    ep = CloudEndpoints(
        region="cn",
        account_base="https://account.xiaomi.com",
        legacy_api_base="https://api.io.mi.com",
        oauth_api_base="https://openapp.io.mi.com",
        mqtt_host="127.0.0.1",
        mqtt_port=port,
        mqtt_tls=False,
    )
    tr = CloudMqttTransport(bus, _DummyOAuth(ep), endpoints=ep, initial_dids=["d.light", "d.pres", "d.unk"])
    received_props: list[tuple[str, int, int, Any]] = []
    unsub = bus.subscribe("prop", lambda pv: received_props.append((pv.key.did, pv.key.siid, pv.key.piid, pv.value)))
    try:
        tr._device_models["d.light"] = "yeelink.light.color1"
        tr._device_models["d.pres"] = "linp.sensor_occupy.hb01"
        await tr.start()
        await asyncio.wait_for(ready_to_push.wait(), timeout=2.0)
        # Wait for _on_connect (which ends with its own _sync_native_prop_diff and then
        # record_connected) so its set_config cannot race the publishes below; a config
        # generation bump mid-frame makes Rust fail open and under-count dedup drops.
        assert await poll_until(lambda: tr.health.connected, 2.0)
        assert tr.client.session is not None and tr.client.session._native_cid is not None
        tr._sync_native_prop_diff()

        w = srv_writer_box[0]
        # 1. d.light: first publish delivered (QoS 1 pid=1), duplicate QoS 1 pid=2 and QoS 2 pid=3 dropped & auto-ACKed in Rust!
        p = json.dumps({"params": [{"did": "d.light", "siid": 2, "piid": 1, "value": True}]}).encode()
        w.write(build_publish("device/d.light/up/properties_changed", p, qos=1, packet_id=1, version=5))
        w.write(build_publish("device/d.light/up/properties_changed", p, qos=1, packet_id=2, version=5))
        w.write(build_publish("device/d.light/up/properties_changed", p, qos=2, packet_id=3, version=5))
        await w.drain()
        for _ in range(40):
            if (PUBCOMP, 3) in acks_seen and len(received_props) >= 1:
                break
            await asyncio.sleep(0.02)
        assert received_props == [("d.light", 2, 1, True)]
        assert (PUBACK, 1) in acks_seen
        assert (PUBACK, 2) in acks_seen
        assert (PUBREC, 3) in acks_seen and (PUBCOMP, 3) in acks_seen
        hub = io_hub_mod.get_io_hub()
        assert hub is not None and hub.metrics()["state_dropped_dedup"] >= 2

        # 2. Presence model + unknown model NEVER deduped in Rust (state_dropped_dedup stays unchanged)
        pp = json.dumps({"params": [{"did": "d.pres", "siid": 2, "piid": 1, "value": 1}]}).encode()
        up = json.dumps({"params": [{"did": "d.unk", "siid": 2, "piid": 1, "value": 5}]}).encode()
        drops_before_pres = hub.metrics()["state_dropped_dedup"]
        w.write(build_publish("device/d.pres/up/properties_changed", pp, qos=0, version=5))
        w.write(build_publish("device/d.pres/up/properties_changed", pp, qos=0, version=5))
        w.write(build_publish("device/d.unk/up/properties_changed", up, qos=0, version=5))
        w.write(build_publish("device/d.unk/up/properties_changed", up, qos=0, version=5))
        await w.drain()
        for _ in range(30):
            if len(received_props) >= 4:
                break
            await asyncio.sleep(0.02)
        assert received_props.count(("d.pres", 2, 1, 1)) == 2
        assert ("d.unk", 2, 1, 5) in received_props
        assert hub.metrics()["state_dropped_dedup"] == drops_before_pres

        # 3. Synchronous invalidate_prop re-admits next identical scalar publish for d.light
        bus.publish("prop", PropValue(PropKey("d.light", 2, 1), True, source=None))
        w.write(build_publish("device/d.light/up/properties_changed", p, qos=1, packet_id=4, version=5))
        await w.drain()
        for _ in range(30):
            if received_props.count(("d.light", 2, 1, True)) >= 2:
                break
            await asyncio.sleep(0.02)
        assert received_props.count(("d.light", 2, 1, True)) == 2

        # 4. DEBUG logging sets mode="off" (no Rust dedup drops when debug is enabled)
        with caplog.at_level(logging.DEBUG, logger="unihome.transports.cloud.mqtt_transport"):
            tr._sync_native_prop_diff()
            drops_before = hub.metrics()["state_dropped_dedup"]
            w.write(build_publish("device/d.light/up/properties_changed", p, qos=0, version=5))
            await w.drain()
            await asyncio.sleep(0.05)
            assert hub.metrics()["state_dropped_dedup"] == drops_before
    finally:
        unsub()
        await tr.stop()
        srv.close()
        await srv.wait_closed()
@pytest.mark.asyncio
async def test_io_hub_priority_queue_ctrl_before_ble_storm() -> None:
    hub = io_hub_mod.get_io_hub()
    assert hub is not None
    # Verify ctrl queue is serviced even while BLE frames arrive concurrently
    async def simple_tcp(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(Exception):
            data = await reader.read(64)
            writer.write(data)
            await writer.drain()
            await asyncio.sleep(0.1)
        writer.close()

    srv = await asyncio.start_server(simple_tcp, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    rx_data: list[bytes] = []
    got = asyncio.Event()
    cid = await hub.open_tcp(
        "127.0.0.1",
        port,
        on_data=lambda b: (rx_data.append(b), got.set()),
        on_closed=lambda r: None,
    )
    try:
        # Inject untracked BLE packets into native ingest while sending TCP control ping
        hub.set_allow_discovery_ads(True)
        for i in range(100):
            hub.ingest_external_ble(999, 0x112233440000 + i, -60, b"\x02\x01\x06\x05\x16\x95\xfe\x00\x00")
        hub.send_tcp(cid, b"CTRL_PING")
        await asyncio.wait_for(got.wait(), timeout=1.5)
        assert rx_data == [b"CTRL_PING"]
    finally:
        hub.close_tcp(cid)
        srv.close()
        await srv.wait_closed()
# ---------------------------------------------------------------------------
# 3. ZhongHong UDP & TCP
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_zhonghong_udp_native_poll_dedup_expect_reply_and_timeout() -> None:
    same_status = zh_proto.build(
        0,
        zh_proto.FN_STATUS,
        zh_proto.ST_ALL,
        1,
        bytes([0, 1, 0, 26, 2, 4, 24, 0, 0, 0]),  # unit (0,1) OFF, 10 bytes
    )
    bus_reply = zh_proto.build(0, zh_proto.FN_STATUS, zh_proto.ST_BUS, 1, bytes([0, 1, 1]))
    uid_frame = b"ZH_TEST_GW_UID01"  # 16 bytes -> gateway_uid
    cmd_echo = zh_proto.command(0, zh_proto.FN_POWER, 1, 0, 1)
    loop = asyncio.get_running_loop()

    class _FakeZhUdpServer(asyncio.DatagramProtocol):
        def __init__(self) -> None:
            self.transport: asyncio.DatagramTransport | None = None
            self.stop_polls = False
            self.rx_count = 0

        def connection_made(self, transport: asyncio.BaseTransport) -> None:
            self.transport = transport  # type: ignore[assignment]

        def datagram_received(self, data: bytes, addr: Any) -> None:
            self.rx_count += 1
            assert self.transport is not None
            if data.startswith(b"\xb0"):
                self.transport.sendto(uid_frame, addr)
            elif len(data) == 7 and data[1] == zh_proto.FN_POWER:
                self.transport.sendto(cmd_echo, addr)
            elif len(data) >= 3 and data[1] == zh_proto.FN_STATUS and data[2] == zh_proto.ST_BUS:
                if not self.stop_polls:
                    self.transport.sendto(bus_reply, addr)
            elif not self.stop_polls:
                self.transport.sendto(same_status, addr)

    srv_tr, proto = await loop.create_datagram_endpoint(_FakeZhUdpServer, local_addr=("127.0.0.1", 0))
    port = srv_tr.get_extra_info("sockname")[1]
    frames: list[zh_proto.Frame] = []
    states: list[tuple[bool, str]] = []
    cfg = ZhongHongConfig(
        host="127.0.0.1",
        port=port,
        gateway_addr=0,
        transport="udp",
        poll_interval=0.01,
        probe_timeout=0.08,
        max_probe_failures=2,
        backoff_min=0.05,
        backoff_max=0.1,
    )
    cli = ZhongHongUdpClient(cfg, on_frame=frames.append, on_state=lambda c, e: states.append((c, e)))
    try:
        await cli.start()
        for _ in range(80):
            if cli.connected and cli._idle_unchanged >= 6:
                break
            await asyncio.sleep(0.025)
        assert cli.connected and cli._native_sock_id is not None
        assert cli._idle_unchanged >= 6
        assert cli._last_native_poll_cfg is not None and cli._last_native_poll_cfg[0] is True

        # Wait until Rust drops at least one duplicate poll (first poll fills cache, second drops)
        hub = io_hub_mod.get_io_hub()
        assert hub is not None
        for _ in range(40):
            if hub.metrics()["state_dropped_dedup"] >= 1:
                break
            await asyncio.sleep(0.025)
        assert hub.metrics()["state_dropped_dedup"] >= 1
        frames_at_dedup = len(frames)
        await asyncio.sleep(0.25)
        assert len(frames) == frames_at_dedup

        # Explicit send_command sets expect_reply=True -> clears cache & receives echo twice even if identical
        await cli.send_command(zh_proto.FN_POWER, 1, 0, 1)
        await cli.send_command(zh_proto.FN_POWER, 1, 0, 1)
        assert sum(1 for f in frames if f.function == zh_proto.FN_POWER) >= 2

        # Stop answering polls -> Rust probe timeout triggers UdpClosed -> client transitions disconnected
        proto.stop_polls = True
        for _ in range(40):
            if not cli.connected:
                break
            await asyncio.sleep(0.025)
        assert any(not c for c, _ in states)
    finally:
        await cli.stop()
        srv_tr.close()
@pytest.mark.asyncio
async def test_zhonghong_tcp_native_reader_writer_roundtrip() -> None:
    status_all = zh_proto.build(
        0,
        zh_proto.FN_STATUS,
        zh_proto.ST_ALL,
        1,
        bytes([0, 1, 1, 26, 2, 4, 24, 0, 0, 0]),
    )
    bus_reply = zh_proto.build(0, zh_proto.FN_STATUS, zh_proto.ST_BUS, 1, bytes([0, 1, 1]))
    cmd_echo = zh_proto.command(0, zh_proto.FN_POWER, 0, 0, 1)

    async def zh_tcp_srv(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                pkt = await reader.read(64)
                if not pkt:
                    break
                if len(pkt) >= 3 and pkt[1] == zh_proto.FN_STATUS and pkt[2] == zh_proto.ST_BUS:
                    writer.write(bus_reply)
                elif len(pkt) >= 3 and pkt[1] == zh_proto.FN_STATUS and pkt[2] == zh_proto.ST_ALL:
                    writer.write(status_all)
                elif len(pkt) >= 3 and pkt[1] == zh_proto.FN_POWER:
                    writer.write(cmd_echo)
                await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    srv = await asyncio.start_server(zh_tcp_srv, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    frames: list[zh_proto.Frame] = []
    cfg = ZhongHongConfig(host="127.0.0.1", port=port, gateway_addr=0, transport="tcp", probe_interval=10.0)
    cli = ZhongHongClient(cfg, on_frame=frames.append)
    try:
        await cli.start()
        for _ in range(40):
            if cli.connected and frames:
                break
            await asyncio.sleep(0.025)
        assert cli.connected
        assert cli._writer is not None and cli._writer._cid is not None
        await cli.send_command(zh_proto.FN_POWER, 0, 0, 1)
        assert any(f.function == zh_proto.FN_POWER for f in frames)
    finally:
        await cli.stop()
        srv.close()
        await srv.wait_closed()
# ---------------------------------------------------------------------------
# 4. Home Connect WebSocket (plain + real OpenSSL TLS-PSK 0xCCAC/0xC037 + fallback)
# ---------------------------------------------------------------------------


def _run_hc_ws_protocol(ws_holder: dict[str, Any], *, wrong_on_check: bool = False):
    from aiohttp import web

    async def handler(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(autoping=True)
        await ws.prepare(request)
        ws_holder["ws"] = ws
        await ws.send_str(json.dumps({"sID": 42, "msgID": 100, "resource": "/ei/initialValues", "version": 2, "action": "NOTIFY", "data": [{"edMsgID": 1}]}))
        async for msg in ws:
            if msg.type == aiohttp.WSMsgType.TEXT:
                obj = json.loads(msg.data)
                res = obj.get("resource")
                act = obj.get("action")
                mid = obj.get("msgID")
                if act == "RESPONSE":
                    continue
                if res == "/ci/services":
                    await ws.send_str(json.dumps({"sID": 42, "msgID": mid, "resource": res, "version": 1, "action": "RESPONSE", "code": 0, "data": [{"service": "ro", "version": 1}, {"service": "ci", "version": 3}]}))
                elif res == "/ro/allMandatoryValues":
                    await ws.send_str(json.dumps({"sID": 42, "msgID": mid, "resource": res, "version": 1, "action": "RESPONSE", "code": 0, "data": [{"uid": 512, "value": 1}]}))
        return ws

    return handler
@pytest.mark.asyncio
async def test_homeconnect_plain_ws_native_and_ping() -> None:
    from aiohttp import web

    holder: dict[str, Any] = {}
    app = web.Application()
    app.router.add_get("/homeconnect", _run_hc_ws_protocol(holder))
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    psk_b64 = base64.b64encode(b"0123456789abcdef0123456789abcdef").decode()
    cfg = HomeConnectConfig(host="127.0.0.1", port=port, psk=psk_b64, tls=False, timeout=3.0)
    cli = HomeConnectLanClient(cfg)
    try:
        vals = await cli.connect()
        assert vals == [{"uid": 512, "value": 1}]
        assert cli._ws._cid is not None
        rtt = await cli.ping(timeout=2.0, warm_probe=False)
        assert rtt >= 0.0
    finally:
        await cli.close()
        await runner.cleanup()
@pytest.mark.asyncio
@pytest.mark.skipif(
    not hasattr(ssl.SSLContext, "set_psk_server_callback"),
    reason="SSLContext.set_psk_server_callback requires Python 3.13+",
)
async def test_homeconnect_tls_psk_loopback_ciphers_fallback_and_wrong_psk() -> None:
    from aiohttp import web

    psk_raw = b"0123456789abcdef0123456789abcdef"
    psk_b64 = base64.b64encode(psk_raw).decode()

    async def run_tls_psk_case(cipher: str, curve: str | None, *, expect_native: bool, server_psk: bytes) -> int:
        srv_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        srv_ctx.maximum_version = ssl.TLSVersion.TLSv1_2
        srv_ctx.set_ciphers(cipher)
        if curve is not None and hasattr(srv_ctx, "set_ecdh_curve"):
            srv_ctx.set_ecdh_curve(curve)
        srv_ctx.set_psk_server_callback(lambda _id: server_psk)

        holder: dict[str, Any] = {}
        app = web.Application()
        app.router.add_get("/homeconnect", _run_hc_ws_protocol(holder))
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=srv_ctx)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
        cfg = HomeConnectConfig(host="127.0.0.1", port=port, psk=psk_b64, tls=True, timeout=3.0)
        cli = HomeConnectLanClient(cfg)
        try:
            vals = await cli.connect()
            assert vals == [{"uid": 512, "value": 1}]
            if expect_native:
                assert cli._ws._cid is not None
                assert ("127.0.0.1", port) not in hc_client_mod._NATIVE_WS_FALLBACK
            else:
                assert not hasattr(cli._ws, "_cid") or cli._ws._cid is None
                assert ("127.0.0.1", port) in hc_client_mod._NATIVE_WS_FALLBACK
            return port
        finally:
            await cli.close()
            await runner.cleanup()

    ran_native = 0
    for cipher, curve in (
        ("ECDHE-PSK-CHACHA20-POLY1305", None),
        ("ECDHE-PSK-CHACHA20-POLY1305", "prime256v1"),
        ("ECDHE-PSK-AES128-CBC-SHA256", None),
    ):
        probe_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        probe_ctx.maximum_version = ssl.TLSVersion.TLSv1_2
        try:
            probe_ctx.set_ciphers(cipher)
        except ssl.SSLError:
            continue
        await run_tls_psk_case(cipher, curve, expect_native=True, server_psk=psk_raw)
        ran_native += 1
    assert ran_native >= 1

    # Unsupported cipher (PSK-AES256-CBC-SHA) -> falls back to aiohttp and caches (host, port)
    await run_tls_psk_case("PSK-AES256-CBC-SHA", None, expect_native=False, server_psk=psk_raw)

    # Wrong PSK -> raises HomeConnectAuthError and does NOT cache (host, port)
    import threading

    wrong_srv_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    wrong_srv_ctx.maximum_version = ssl.TLSVersion.TLSv1_2
    wrong_srv_ctx.set_ciphers("ECDHE-PSK-CHACHA20-POLY1305")
    wrong_srv_ctx.set_psk_server_callback(lambda _id: b"zzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzz")
    ls = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    ls.bind(("127.0.0.1", 0))
    ls.listen(8)
    bad_port = ls.getsockname()[1]

    def _serve_wrong_psk() -> None:
        while True:
            try:
                conn, _ = ls.accept()
            except OSError:
                break
            try:
                with wrong_srv_ctx.wrap_socket(conn, server_side=True):
                    pass
            except Exception:
                pass
            finally:
                with contextlib.suppress(OSError):
                    conn.close()

    t_srv = threading.Thread(target=_serve_wrong_psk, daemon=True)
    t_srv.start()
    bad_cli = HomeConnectLanClient(HomeConnectConfig(host="127.0.0.1", port=bad_port, psk=psk_b64, tls=True, timeout=3.0))
    try:
        with pytest.raises(HomeConnectAuthError):
            await bad_cli.connect()
        assert ("127.0.0.1", bad_port) not in hc_client_mod._NATIVE_WS_FALLBACK
    finally:
        await bad_cli.close()
        with contextlib.suppress(OSError):
            ls.close()
        t_srv.join(timeout=1.0)
@pytest.mark.asyncio
async def test_central_mips_native_prop_diff_and_invalidate() -> None:
    bus = EventBus()
    cid = "mips-test-cid"
    received_props: list[tuple[str, int, int, Any]] = []
    unsub = bus.subscribe("prop", lambda pv: received_props.append((pv.key.did, pv.key.siid, pv.key.piid, pv.value)))
    srv_writer: list[asyncio.StreamWriter] = []
    sub_ready = asyncio.Event()

    dev_light = DeviceInfo(
        did="m.light",
        name="Light",
        model="yeelink.light.color1",
        mac="00:11:22:33:44:55",
        online=True,
        extra={"pushAvailable": True, "specV2Access": True},
    )
    dev_pres = DeviceInfo(
        did="m.pres",
        name="Pres",
        model="linp.sensor_occupy.hb01",
        mac="00:11:22:33:44:56",
        online=True,
        extra={"pushAvailable": True, "specV2Access": True},
    )
    dev_list_resp = {
        "devList": [
            {"did": "m.light", "name": "Light", "model": "yeelink.light.color1", "mac": "00:11:22:33:44:55", "online": True, "pushAvailable": True, "specV2Access": True},
            {"did": "m.pres", "name": "Pres", "model": "linp.sensor_occupy.hb01", "mac": "00:11:22:33:44:56", "online": True, "pushAvailable": True, "specV2Access": True},
        ]
    }

    acks_seen: list[tuple[int, int]] = []

    async def mips_broker(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        srv_writer.append(writer)
        try:
            await _read_mqtt_pkt(reader)
            writer.write(packet(CONNACK, b"\x00\x00\x00"))
            await writer.drain()
            while True:
                hdr, body = await _read_mqtt_pkt(reader)
                kind = hdr & 0xF0
                if kind == DISCONNECT:
                    break
                if kind == SUBSCRIBE:
                    pid = struct.unpack(">H", body[:2])[0]
                    writer.write(packet(SUBACK, struct.pack(">HB", pid, 0) + b"\x02" * 6))
                    await writer.drain()
                    sub_ready.set()
                elif kind == PINGREQ:
                    writer.write(packet(PINGRESP, b""))
                    await writer.drain()
                elif kind == (3 << 4):
                    msg = mqtt_mod.parse_publish(hdr, body, version=5)
                    if msg.qos == 2 and msg.packet_id is not None:
                        writer.write(build_ack(PUBREC, msg.packet_id))
                        await writer.drain()
                    elif msg.qos == 1 and msg.packet_id is not None:
                        writer.write(build_ack(PUBACK, msg.packet_id))
                        await writer.drain()
                    if msg.topic == mips_proto.request_topic(mips_proto.M_DEVLIST):
                        req_obj = json.loads(msg.payload)
                        rep = json.dumps({"id": req_obj["id"], "result": dev_list_resp}).encode()
                        writer.write(build_publish(mips_proto.reply_topic(cid), rep, qos=0, version=5))
                        await writer.drain()
                elif kind in (PUBACK, PUBREC, PUBCOMP):
                    if len(body) >= 2:
                        acks_seen.append((kind, struct.unpack(">H", body[:2])[0]))
                elif kind == PUBREL:
                    pid = struct.unpack(">H", body[:2])[0]
                    acks_seen.append((kind, pid))
                    writer.write(build_ack(PUBCOMP, pid))
                    await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    srv = await asyncio.start_server(mips_broker, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]

    class _NoCert:
        generation = 1

    tr = CentralMipsTransport(
        bus,
        CentralMipsConfig(host="127.0.0.1", port=port, client_id=cid, connect_timeout=3.0, ssh=None),
        cert_provider=_NoCert(),  # type: ignore[arg-type]
    )
    # Connect plaintext on loopback (simulate local_bus/lan_direct without SSH)
    tr._devices = {"m.light": dev_light, "m.pres": dev_pres}
    client = mips_mqtt_mod.MqttClient(cid, keepalive=30, on_message=tr._on_message, version=5)
    try:
        await client.connect("127.0.0.1", port, ssl_ctx=None, timeout=3.0)
        tr._mqtt = client
        tr.state = "connected"
        assert client._s._native_cid is not None
        tr._sync_native_prop_diff()

        w = srv_writer[0]
        hub = io_hub_mod.get_io_hub()
        assert hub is not None
        notify_topic = f"{cid}/appMsg/notify/iot/m.light/property/2.1"
        pres_topic = f"{cid}/appMsg/notify/iot/m.pres/property/2.1"
        pl = mips_proto.pack_frame(
            0, json.dumps({"did": "m.light", "siid": 2, "piid": 1, "value": False, "code": 0}), sender=None
        )
        pp = mips_proto.pack_frame(
            0, json.dumps({"did": "m.pres", "siid": 2, "piid": 1, "value": 1, "code": 0}), sender=None
        )
        w.write(build_publish(notify_topic, pl, qos=2, packet_id=11, version=5))
        w.write(build_publish(notify_topic, pl, qos=2, packet_id=12, version=5))
        w.write(build_publish(pres_topic, pp, qos=0, version=5))
        w.write(build_publish(pres_topic, pp, qos=0, version=5))
        await w.drain()
        for _ in range(40):
            if (
                received_props.count(("m.pres", 2, 1, 1)) >= 2
                and (PUBREC, 12) in acks_seen
                and hub.metrics()["state_dropped_dedup"] >= 1
            ):
                break
            await asyncio.sleep(0.02)
        assert received_props.count(("m.light", 2, 1, False)) == 1
        assert received_props.count(("m.pres", 2, 1, 1)) == 2
        assert (PUBREC, 11) in acks_seen and (PUBREC, 12) in acks_seen
        assert hub.metrics()["state_dropped_dedup"] >= 1

        # Invalidate synchronously via bus PROP -> next identical publish re-emits
        bus.publish("prop", PropValue(PropKey("m.light", 2, 1), False, source=None))
        w.write(build_publish(notify_topic, pl, qos=2, packet_id=13, version=5))
        await w.drain()
        for _ in range(40):
            if received_props.count(("m.light", 2, 1, False)) >= 2:
                break
            await asyncio.sleep(0.02)
        assert received_props.count(("m.light", 2, 1, False)) == 2
    finally:
        unsub()
        await tr.stop()
        srv.close()
        await srv.wait_closed()
def _open_fd_set(limit: int = 4096) -> set[int]:
    fds: set[int] = set()
    for fd in range(limit):
        try:
            os.fstat(fd)
        except OSError:
            continue
        fds.add(fd)
    return fds
@pytest.mark.skipif(sys.platform == "win32", reason="Unix fstat FD sweep")
@pytest.mark.asyncio
async def test_native_mqtt_repeated_open_close_leaks_zero_fds() -> None:
    import unihome.net.io_hub as io_hub_mod
    from unihome.net.mqtt import MqttSession

    await io_hub_mod.async_close_io_hub()
    before_hub = _open_fd_set()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await _read_mqtt_pkt(reader)
            writer.write(packet(CONNACK, b"\x00\x00"))
            await writer.drain()
            while True:
                pkt = await _read_mqtt_pkt(reader)
                if (pkt[0] & 0xF0) == DISCONNECT:
                    break
        except Exception:
            pass
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    srv = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    try:
        # Warm up singleton AsyncIoHub + Tokio reactor once
        warm = MqttSession("warm", version=4, keepalive=0)
        await warm.open("127.0.0.1", port, timeout=2.0)
        assert warm._native_cid is not None
        await warm.close()
        await asyncio.sleep(0.05)
        after_warmup = _open_fd_set()

        for i in range(20):
            s = MqttSession(f"cycle-{i}", version=4, keepalive=0)
            await s.open("127.0.0.1", port, timeout=2.0)
            assert s._native_cid is not None
            await s.close()

        # Poll up to 1.0s for any asynchronous socket close / server detach
        leaked: set[int] = set()
        for _ in range(50):
            cur = _open_fd_set()
            leaked = cur - after_warmup
            if not leaked:
                break
            await asyncio.sleep(0.02)
        assert not leaked, f"FD leak after 20 native MQTT open/close cycles: {sorted(leaked)}"
    finally:
        srv.close()
        await srv.wait_closed()
        await io_hub_mod.async_close_io_hub()

    closed_leak: set[int] = set()
    for _ in range(50):
        cur = _open_fd_set()
        closed_leak = cur - before_hub
        if not closed_leak:
            break
        await asyncio.sleep(0.02)
    assert not closed_leak, f"FD leak after async_close_io_hub(): {sorted(closed_leak)}"
# ---------------------------------------------------------------------------
# Round 5 regression tests: R5-01, R5-02, R5-09, R5-10/11
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_r5_01_release_switchboard_keeps_active_sessions_and_close_notifies_all() -> None:
    sb = get_native_core().OmniSwitchboard(1500)
    io_hub_mod.bind_switchboard(sb)
    closed_events: list[tuple[str, str]] = []

    async def tcp_srv_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while await reader.read(1024):
                pass
        finally:
            writer.close()

    async def mqtt_srv_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            hdr, _ = await _read_mqtt_pkt(reader)
            assert hdr & 0xF0 == CONNECT
            writer.write(packet(CONNACK, b"\x00\x00"))
            await writer.drain()
            while True:
                pkt = await _read_mqtt_pkt(reader)
                if pkt[0] & 0xF0 == DISCONNECT:
                    break
        except Exception:
            pass
        finally:
            writer.close()

    class _UdpEcho(asyncio.DatagramProtocol):
        def connection_made(self, transport: asyncio.BaseTransport) -> None:
            self.tr = transport

        def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
            self.tr.sendto(data, addr)

    loop = asyncio.get_running_loop()
    tcp_srv = await asyncio.start_server(tcp_srv_handler, "127.0.0.1", 0)
    mqtt_srv = await asyncio.start_server(mqtt_srv_handler, "127.0.0.1", 0)
    udp_tr, _ = await loop.create_datagram_endpoint(_UdpEcho, local_addr=("127.0.0.1", 0))
    tcp_port = tcp_srv.sockets[0].getsockname()[1]
    mqtt_port = mqtt_srv.sockets[0].getsockname()[1]
    udp_port = udp_tr.get_extra_info("sockname")[1]

    zh_udp = ZhongHongUdpClient(
        ZhongHongConfig(host="127.0.0.1", port=udp_port, poll_interval=5.0),
        on_frame=lambda _f: None,
    )
    zh_udp._native_done_fut = loop.create_future()
    mqtt_sess = MqttSession("r5-01-mqtt", version=4, keepalive=0)
    try:
        hub = io_hub_mod.get_io_hub()
        assert hub is not None
        assert hub._switchboard is sb

        await hub.open_tcp(
            "127.0.0.1",
            tcp_port,
            on_data=lambda _b: None,
            on_closed=lambda r: closed_events.append(("tcp", r)),
        )
        udp_sid = hub.open_udp(
            "127.0.0.1",
            udp_port,
            on_datagram=lambda _b: None,
            on_closed=zh_udp._on_native_closed,
        )
        zh_udp._native_hub = hub
        zh_udp._native_sock_id = udp_sid
        await mqtt_sess.open("127.0.0.1", mqtt_port, timeout=2.0)
        assert mqtt_sess._native_cid is not None

        # Releasing the switchboard while sessions are active transfers ownership and keeps hub alive.
        should_shutdown = await io_hub_mod.async_release_switchboard(sb)
        assert should_shutdown is False
        assert io_hub_mod._singleton is hub
        assert hub._owned_switchboard is sb
        assert not hub._closed
        assert closed_events == []
        assert not zh_udp._native_done_fut.done()
        assert mqtt_sess.connected

        # Closing the hub explicitly notifies all active sessions and resolves _native_done_fut.
        await io_hub_mod.async_close_io_hub()
        assert ("tcp", "io_hub closed") in closed_events
        assert zh_udp._native_done_fut.done()
        assert isinstance(zh_udp._native_done_fut.exception(), ConnectionResetError)
        assert not mqtt_sess.connected
    finally:
        await mqtt_sess.close(send_disconnect=False)
        await io_hub_mod.async_close_io_hub(switchboard=sb)
        tcp_srv.close()
        mqtt_srv.close()
        udp_tr.close()
        if hasattr(tcp_srv, "close_clients"):
            tcp_srv.close_clients()
        if hasattr(mqtt_srv, "close_clients"):
            mqtt_srv.close_clients()
        await asyncio.wait_for(tcp_srv.wait_closed(), timeout=5.0)
        await asyncio.wait_for(mqtt_srv.wait_closed(), timeout=5.0)


@pytest.mark.asyncio
async def test_r5_02_pinned_mtls_tls13_cert_refusal_reports_auth_true() -> None:
    srv_cert, srv_key, srv_pin = _make_self_signed_pem("hub.local")
    cli_cert, cli_key, _ = _make_self_signed_pem("untrusted-client.local")
    srv_ctx = _ctx_from_pem(srv_cert, srv_key, is_server=True, verify_client=True)
    srv_ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    cli_ctx = _ctx_from_pem(cli_cert, cli_key, is_server=False)

    async def refuse_after_tls(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(reader.read(64), timeout=0.5)
        writer.close()

    srv = await asyncio.start_server(refuse_after_tls, "127.0.0.1", 0, ssl=srv_ctx)
    port = srv.sockets[0].getsockname()[1]
    try:
        client = mips_mqtt_mod.MqttClient("r5-02-refused")
        with pytest.raises(mips_mqtt_mod.MqttError) as exc_info:
            await client.connect(
                "127.0.0.1",
                port,
                ssl_ctx=cli_ctx,
                expected_peer_sha256={srv_pin},
                native_tls="pinned_mtls",
                native_cert_pem=cli_cert,
                native_key_pem=cli_key,
            )
        assert exc_info.value.auth is True
        assert client._s.peer_cert_der is not None

        # Also verify _native_close_exc maps eof/reset consistently with _on_native_closed
        assert isinstance(mqtt_mod._native_close_exc("eof"), asyncio.IncompleteReadError)
        assert isinstance(mqtt_mod._native_close_exc("Connection reset by peer"), ConnectionResetError)
    finally:
        srv.close()
        if hasattr(srv, "close_clients"):
            srv.close_clients()
        await asyncio.wait_for(srv.wait_closed(), timeout=5.0)


@pytest.mark.asyncio
async def test_r5_09_and_r5_10_11_ws_pong_none_and_runtime_error_mapping() -> None:
    from unihome.platforms.homeconnect.client import _NativeWsAdapter
    from unihome.platforms.zhonghong.client import _NativeTcpReader, _NativeTcpWriter

    hub = io_hub_mod.get_io_hub()
    assert hub is not None
    try:
        pongs: list[float] = []
        hub._wss[42] = io_hub_mod._WsEntry(
            conn_fut=None,
            on_msg=lambda _b, _d: None,
            on_pong=pongs.append,
            on_closed=lambda _r: None,
            connected=True,
        )
        hub._dispatch_event(("ws_pong", 42, None))
        assert pongs == [0.0]
        hub._wss.pop(42, None)

        reader = _NativeTcpReader()
        writer = _NativeTcpWriter(reader)
        writer.attach(hub, 999999)
        with pytest.raises(ConnectionResetError):
            writer.write(b"\x01\x02")

        ws = _NativeWsAdapter()
        ws.attach(hub, 999999)
        with pytest.raises(ConnectionResetError):
            await ws.send_str("hi")
        with pytest.raises(ConnectionResetError):
            await ws.send_bytes(b"hi")
        with pytest.raises(ConnectionResetError):
            await ws.ping(b"p")
        with pytest.raises(ConnectionResetError):
            await ws.pong(b"p")
    finally:
        await io_hub_mod.async_close_io_hub()
