# ruff: noqa: E402, F401, F811, F821, F822
"""Haier uSS v2 (TCP 56800) & UDISCOVERY_UWT (UDP 7083) local LAN protocol and China localKey client."""

from __future__ import annotations

from unihome._split_loader import load_split_part as _load_split_part


import asyncio
import base64
from collections.abc import Callable
import contextlib
from dataclasses import dataclass
import functools
import hashlib
import json
import logging
import random
import re
import secrets
import ssl
import struct
import time
from typing import Any
import weakref
import zlib

from unihome.core.native import get_native_core
from unihome.net.engine import configure_tcp_socket
from unihome.platforms._lan_common import norm_mac_compact, opt_int
from unihome.transports.base import NotSupported

from .protocol import HaierProtocolError
_load_split_part('_uss_part_2', globals())
_load_split_part('_uss_part_3', globals())


_load_split_part('_uss_haierusssession_1_1', globals())
class HaierUssSession(_HaierUssSessionSplitMixin1):
    """Persistent Haier uSS v2 TCP 56800 session with passive push, 4D01 keepalive, and 0xEA64 RTT probe."""
    __slots__ = (
        "_attrs",
        "_biz_sn",
        "_biz_waiters",
        "_clock",
        "_cmd_fut",
        "_cmd_lock",
        "_connected",
        "_hb_fut",
        "_hb_lock",
        "_hb_sn",
        "_ka_task",
        "_last_biz_at",
        "_last_error",
        "_last_key_refresh_at",
        "_last_rtt_ms",
        "_last_rx_at",
        "_localkey_version",
        "_on_key_refresh",
        "_on_rtt",
        "_on_state",
        "_on_status",
        "_op_counter",
        "_reader",
        "_ready_ev",
        "_resolved_did",
        "_send_lock",
        "_session_id",
        "_speak",
        "_stopped",
        "_task",
        "_writer",
        "category",
        "expected_version",
        "host",
        "keepalive_s",
        "local_key",
        "model",
        "port",
        "timeout",
    )
    def __init__(
        self,
        host: str,
        device_id: str,
        local_key: str,
        *,
        port: int = USS_PORT,
        timeout: float = 4.0,
        keepalive_s: float = 9.0,
        expected_version: int | None = None,
        model: str = "",
        category: str = "",
        on_status: Callable[[dict[str, Any], int], None] | None = None,
        on_state: Callable[[bool, Exception | None], None] | None = None,
        on_rtt: Callable[[float], None] | None = None,
        on_key_refresh: Callable[[str], Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.host = host.strip()
        self.port = int(port)
        self.local_key = local_key
        self.timeout = max(0.3, float(timeout))
        self.keepalive_s = max(0.2, float(keepalive_s))
        self.expected_version = expected_version
        self.model = model
        self.category = category
        self._on_status = on_status
        self._on_state = on_state
        self._on_rtt = on_rtt
        self._on_key_refresh = on_key_refresh
        self._last_key_refresh_at = -1e9
        self._clock = clock

        self._resolved_did = norm_mac_compact(device_id)
        self._stopped = False
        self._connected = False
        self._attrs: dict[str, Any] = {}
        self._localkey_version = 0
        self._last_rtt_ms: float | None = None
        self._last_error: Exception | None = None

        self._writer: asyncio.StreamWriter | None = None
        self._reader: asyncio.StreamReader | None = None
        self._task: asyncio.Task[None] | None = None
        self._ka_task: asyncio.Task[None] | None = None
        self._ready_ev = asyncio.Event()
        self._send_lock = asyncio.Lock()
        self._cmd_lock = asyncio.Lock()
        self._hb_lock = asyncio.Lock()
        self._cmd_fut: asyncio.Future[dict[str, Any]] | None = None
        self._hb_fut: asyncio.Future[float] | None = None
        self._biz_waiters: list[asyncio.Future[None]] = []

        self._session_id = 0
        self._speak = TYPE_BYTE_V2
        self._biz_sn = 0
        self._op_counter = 1
        self._hb_sn = 3
        self._last_rx_at = 0.0
        self._last_biz_at = 0.0


def _mqtt_field(text: str) -> bytes:
    raw = text.encode("utf-8")
    return _U16_BE.pack(len(raw)) + raw


_MQTT_LEN_FAST = tuple(bytes((i,)) for i in range(128))


def _mqtt_encode_len(n: int) -> bytes:
    if 0 <= n < 128:
        return _MQTT_LEN_FAST[n]
    out = bytearray()
    while True:
        digit = n % 128
        n //= 128
        if n > 0:
            digit |= 0x80
        out.append(digit)
        if n == 0:
            return bytes(out)


def derive_gateway_auth(username_body: str | None = None) -> tuple[str, str]:
    """Derive ``(username, password)`` for Haier's uSDK MQTT gateway CONNECT packet."""
    body = username_body if username_body is not None else f"{secrets.randbelow(100_000_000):08d}"
    key = hashlib.md5(body.encode("ascii")).digest()
    return "01" + body, get_native_core().aes_ecb(key, _GATEWAY_AUTH_BLOCK).hex()


def localkey_request_payload(device_id: str, access_token: str, *, sn: str | int) -> str:
    """Build the ``devLocalkey`` JSON publish payload for the uSDK MQTT gateway."""
    clean_did = norm_mac_compact(device_id)
    inner = json.dumps({"sn": str(sn), "dev": clean_did, "flag": 0}, separators=(",", ":"))
    data = base64.b64encode(inner.encode("utf-8")).decode("ascii")
    return json.dumps({"type": "devLocalkey", "data": data, "tokens": [access_token]}, separators=(",", ":"))


def parse_localkey_response(payload: bytes | str) -> tuple[str | None, int | None, int | None]:
    """Parse a ``devLocalkey`` reply into ``(local_key, version, err_no)``."""
    try:
        outer = json.loads(payload)
        if not isinstance(outer, dict) or outer.get("type") != "devLocalkey" or "data" not in outer:
            return None, None, None
        raw_data = base64.b64decode(outer["data"])
        try:
            inner = json.loads(raw_data)
        except (ValueError, UnicodeDecodeError):
            inner = json.loads(zlib.decompress(raw_data, 16 + zlib.MAX_WBITS))
        if not isinstance(inner, dict):
            return None, None, None
    except Exception:
        return None, None, None

    key = inner.get("key") or inner.get("localkey")
    vers_raw = inner.get("vers")
    if vers_raw is None:
        vers_raw = inner.get("localkey_vers")
    return (str(key) if key else None), _opt_int(vers_raw), _opt_int(inner.get("errNo"))


def _china_gateway_ssl_context() -> ssl.SSLContext:
    global _CHINA_GW_SSL_CTX
    if _CHINA_GW_SSL_CTX is not None:
        return _CHINA_GW_SSL_CTX
    ctx = ssl.create_default_context(cadata=_CHINA_GW_CA_PEM)
    # Keep pinned CA verification while handling CN-only legacy certs via _verify_gateway_peer_hostname.
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.verify_flags &= ~getattr(ssl, "VERIFY_X509_STRICT", 0)
    with contextlib.suppress(ssl.SSLError):
        ctx.set_ciphers("DEFAULT@SECLEVEL=0")
    _CHINA_GW_SSL_CTX = ctx
    return ctx


def _verify_gateway_peer_hostname(writer: asyncio.StreamWriter, expected_host: str) -> None:
    """Verify gateway peer certificate SAN DNS or subject CN matches *expected_host*."""
    ssl_obj = writer.get_extra_info("ssl_object")
    if ssl_obj is None:
        return
    cert = ssl_obj.getpeercert()
    if not isinstance(cert, dict):
        raise HaierProtocolError("gateway certificate details unavailable")
    want = str(expected_host or "").strip().lower()
    if not want:
        return
    sans = cert.get("subjectAltName") or ()
    if sans:
        for kind, val in sans:
            if kind in ("DNS", "IP Address") and str(val).strip().lower() == want:
                return
        raise HaierProtocolError("gateway certificate hostname mismatch")
    for rdn in cert.get("subject") or ():
        for k, v in rdn:
            if k == "commonName" and str(v).strip().lower() == want:
                return
    raise HaierProtocolError("gateway certificate hostname mismatch")


async def fetch_china_local_key(
    access_token: str,
    device_id: str,
    *,
    host: str = CHINA_GW_HOST,
    port: int = CHINA_GW_PORT,
    sni: str = CHINA_GW_SNI,
    package: str = CHINA_PACKAGE,
    timeout: float = 8.0,
) -> tuple[str, int | None]:
    """Fetch a Mainland China device's ``(local_key, version)`` via Haier's uSDK MQTT gateway."""
    if not access_token:
        raise HaierProtocolError("access_token is required to fetch localKey")
    cid = hashlib.md5(f"{secrets.token_hex(16)}_{package}".encode("ascii")).hexdigest()
    username, password = derive_gateway_auth()
    ssl_ctx = (
        _CHINA_GW_SSL_CTX
        if _CHINA_GW_SSL_CTX is not None
        else await asyncio.to_thread(_china_gateway_ssl_context)
    )

    reader, writer = await asyncio.wait_for(
        asyncio.open_connection(host, port, ssl=ssl_ctx, server_hostname=sni),
        timeout=timeout,
    )
    configure_tcp_socket(writer)
    try:
        _verify_gateway_peer_hostname(writer, sni)
    except Exception:
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()
        raise
    buf = bytearray()
    try:
        vh = b"\x00\x04MQTT\x04\xc2\x00\x3c"
        conn_body = vh + _mqtt_field(cid) + _mqtt_field(username) + _mqtt_field(password)
        writer.write(b"\x10" + _mqtt_encode_len(len(conn_body)) + conn_body)
        await asyncio.wait_for(writer.drain(), timeout=timeout)

        ack = await asyncio.wait_for(reader.readexactly(4), timeout=timeout)
        if ack[0] != 0x20 or ack[3] != 0:
            raise HaierProtocolError(f"gateway CONNACK rejected (rc={ack[3]})")

        sub_topic = f"Client/{cid}/Business/Down"
        pub_topic = f"Client/{cid}/Business/Up"
        sub_body = _U16_BE.pack(1) + _mqtt_field(sub_topic) + b"\x00"
        writer.write(b"\x82" + _mqtt_encode_len(len(sub_body)) + sub_body)
        await asyncio.wait_for(writer.drain(), timeout=timeout)

        sn = str(int(time.time() * 1000) % 1_000_000_000)
        req = localkey_request_payload(device_id, access_token, sn=sn).encode("utf-8")
        pub_body = _mqtt_field(pub_topic) + req
        writer.write(b"\x30" + _mqtt_encode_len(len(pub_body)) + pub_body)
        await asyncio.wait_for(writer.drain(), timeout=timeout)

        deadline = time.monotonic() + max(0.5, float(timeout))
        while True:
            if len(buf) >= 2:
                pos = 0
                try:
                    while len(buf) - pos >= 2:
                        hdr_byte = buf[pos]
                        pkt_type = hdr_byte >> 4
                        mult, rem_len, idx = 1, 0, pos + 1
                        complete = False
                        while idx < len(buf):
                            b = buf[idx]
                            rem_len += (b & 0x7F) * mult
                            idx += 1
                            if rem_len > _MAX_USS_BUF:
                                raise HaierProtocolError("gateway MQTT packet remaining length exceeded limit")
                            if not (b & 0x80):
                                complete = True
                                break
                            mult *= 128
                            if mult > 128**3:
                                raise HaierProtocolError("malformed gateway MQTT remaining length")
                        if not complete or idx + rem_len > len(buf):
                            break
                        pkt = bytes(buf[idx : idx + rem_len])
                        pos = idx + rem_len
                        if pkt_type == 3 and len(pkt) >= 2:
                            tlen = _U16_BE.unpack_from(pkt, 0)[0]
                            qos = (hdr_byte >> 1) & 3
                            payload = pkt[2 + tlen + (2 if qos > 0 else 0) :]
                            key, vers, err_no = parse_localkey_response(payload)
                            if key:
                                return key, vers
                            if err_no not in (None, 0):
                                raise HaierProtocolError(f"gateway devLocalkey refused (errNo={err_no})")
                finally:
                    if pos:
                        del buf[:pos]

            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError("timed out waiting for gateway devLocalkey reply")
            chunk = await asyncio.wait_for(reader.read(4096), timeout=rem)
            if not chunk:
                raise HaierProtocolError("gateway closed connection before devLocalkey reply")
            buf.extend(chunk)
            if len(buf) > _MAX_USS_BUF:
                raise HaierProtocolError("gateway MQTT receive buffer exceeded limit")
    finally:
        writer.close()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(writer.wait_closed(), timeout=0.5)


__all__ = [
    "AC_SWING_MODES",
    "CAE_OP_REQUEST",
    "CHINA_GW_HOST",
    "CHINA_GW_PORT",
    "CHINA_GW_SNI",
    "EPP_CMD_GET_ALL",
    "EPP_FRAME_TYPE_CTRL",
    "EPP_FRAME_TYPE_REFUSED",
    "EPP_HEAD",
    "EPP_RPT_ALARM",
    "EPP_RPT_STATUS",
    "FLAG_BIZ_ENCRYPTED",
    "INFO_BIZ",
    "INFO_HEARTBEAT",
    "INFO_HEARTBEAT_RESP",
    "INFO_HELLO",
    "INFO_HELLO_DONE",
    "INFO_HELLO_DONE_RESP",
    "INFO_HELLO_RESP",
    "TYPE_BYTE_V2",
    "UDISCOVERY_PORT",
    "USS_CODE_BASE",
    "USS_PORT",
    "HaierUssSession",
    "LocalKeyRotatedError",
    "UDiscoveryInfo",
    "UssMessage",
    "async_udiscovery_query",
    "async_udiscovery_sweep",
    "biz_decrypt",
    "biz_encrypt",
    "build_cae_op_request",
    "build_epp_frame",
    "build_udiscovery_query",
    "decode_ac_status",
    "decode_lhpa200_status",
    "decode_uss",
    "derive_gateway_auth",
    "destuff_epp",
    "encode_ac_command",
    "encode_lhpa200_command",
    "encode_uss",
    "fetch_china_local_key",
    "hello_frame",
    "localkey_request_payload",
    "parse_hello_resp",
    "parse_localkey_response",
    "parse_udiscovery_reply",
    "read_epp_field",
    "split_ac_swing",
    "stuff_epp",
    "unify_ac_swing",
    "uss_aes_key",
    "uss_read_status",
    "uss_set_property",
]
