"""Asyncio client for the xiaomihub link (Tokio native data-plane with Python fallback)."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import logging
import secrets
import struct
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from unihome.core.native import get_native_core
from unihome.net.engine import (
    cancel_tasks,
    configure_tcp_socket,
    finish_cleanup,
    safe_close_writer,
    unix_socket_present,
    writer_needs_drain,
)
from unihome.net.io_hub import get_io_hub, io_hub_enabled
from unihome.transports._common import is_loopback_host, is_strict_int

from . import codec as C

_NC = get_native_core()
_RUST_SERVER_PROOF = getattr(_NC, "link_server_proof_features", None)
_RUST_CLIENT_PROOF = getattr(_NC, "link_client_proof_features", None)
_RUST_DERIVE_MAC_KEYS = getattr(_NC, "link_derive_session_mac_keys", None)
_RUST_WRAP_AUTH = getattr(_NC, "link_wrap_auth_frame", None)
_RUST_ENCODE_AUTH = getattr(_NC, "link_encode_auth_frame", None)
_RUST_UNWRAP_AUTH = getattr(_NC, "link_unwrap_auth_frame", None)
_RUST_RAW_DECODER = getattr(_NC, "LinkRawFrameDecoder", None)

_ORIG_OPEN_CONNECTION = asyncio.open_connection
_ORIG_OPEN_UNIX_CONNECTION = getattr(asyncio, "open_unix_connection", None)
_ORIG_READ_FRAME = C.read_frame

_LOG = logging.getLogger(__name__)

NONCE_LEN = 16
_CTX_SERVER = b"xhl1-server"
_CTX_CLIENT = b"xhl1-client"
_CTX_MAC_C2S = b"xhl1-mac-c2s"
_CTX_MAC_S2C = b"xhl1-mac-s2c"
FEATURE_FRAME_AUTH = 0x01
MAC_DIR_C2S = 0x01
MAC_DIR_S2C = 0x02
_MAC_TAG_LEN = 32
_MAC_HDR_LEN = 9  # direction byte + uint64 BE sequence number
_MAC_OVERHEAD = _MAC_HDR_LEN + _MAC_TAG_LEN
_U64_BE = struct.Struct(">Q")
_U32_BE = struct.Struct(">I")
_EMPTY = object()


def _can_use_native_link() -> bool:
    return (
        io_hub_enabled("xiaomihub")
        and asyncio.open_connection is _ORIG_OPEN_CONNECTION
        and getattr(asyncio, "open_unix_connection", None) is _ORIG_OPEN_UNIX_CONNECTION
        and C.read_frame is _ORIG_READ_FRAME
    )


def _parse_remote_reason(rest: str) -> LinkRemoteError:
    code_s, _, msg = rest.partition(":")
    try:
        code = int(code_s)
    except ValueError:
        code = C.E_PROTOCOL
    return LinkRemoteError(code, msg[:200])


_CODEC_ERR_PREFIXES = ("auth tag mismatch", "auth direction mismatch", "auth replay", "truncated ", "bad frame", "frame too large", "frame length overflow", "trailing bytes", "bad auth ", "value nested too deep", "list too long", "map too long", "list count too large", "map count too large", "map key not str", "unknown linkval tag", "varint", "utf-8")


def _map_native_link_reason(reason: str) -> BaseException | None:
    if reason == "BYE":
        return None
    if reason.startswith("AUTH:REMOTE:"):
        rem = _parse_remote_reason(reason.removeprefix("AUTH:REMOTE:"))
        return LinkAuthError(str(rem))
    if reason.startswith("AUTH:"):
        return LinkAuthError(reason.removeprefix("AUTH:"))
    if reason.startswith("REMOTE:"):
        return _parse_remote_reason(reason.removeprefix("REMOTE:"))
    if reason.startswith("INCOMPLETE:"):
        try:
            cnt = max(1, int(reason.removeprefix("INCOMPLETE:")))
        except ValueError:
            cnt = 1
        return asyncio.IncompleteReadError(b"\x00" * min(cnt, 64), None)
    low = reason.lower()
    if low.startswith(_CODEC_ERR_PREFIXES):
        return C.CodecError(reason)
    if "connect timeout" in low or "handshake timeout" in low:
        return LinkError("connect timeout")
    if "keepalive timeout" in low:
        return LinkError("keepalive timeout")
    if "write timeout" in low:
        return LinkError("write timeout")
    return LinkError(reason or "closed by peer")


def _proof_feature_suffix(features: int) -> bytes:
    if not is_strict_int(features) or features < 0:
        raise ValueError("features must be a non-negative int")
    return _U32_BE.pack(features & 0xFFFFFFFF) if features else b""


def server_proof(key: bytes, cnonce: bytes, snonce: bytes, features: int = 0) -> bytes:
    if not is_strict_int(features) or features < 0:
        raise ValueError("features must be a non-negative int")
    if _RUST_SERVER_PROOF is not None:
        return _RUST_SERVER_PROOF(key, cnonce, snonce, features & 0xFFFFFFFF)
    msg = _CTX_SERVER + cnonce + snonce + _proof_feature_suffix(features)
    return hmac.new(key, msg, hashlib.sha256).digest()


def client_proof(key: bytes, cnonce: bytes, snonce: bytes, features: int = 0) -> bytes:
    if not is_strict_int(features) or features < 0:
        raise ValueError("features must be a non-negative int")
    if _RUST_CLIENT_PROOF is not None:
        return _RUST_CLIENT_PROOF(key, cnonce, snonce, features & 0xFFFFFFFF)
    msg = _CTX_CLIENT + snonce + cnonce + _proof_feature_suffix(features)
    return hmac.new(key, msg, hashlib.sha256).digest()


def derive_session_mac_keys(key: bytes, cnonce: bytes, snonce: bytes) -> tuple[bytes, bytes]:
    """Derive distinct directional HMAC-SHA256 session keys from the shared key and nonces."""
    if _RUST_DERIVE_MAC_KEYS is not None:
        return _RUST_DERIVE_MAC_KEYS(key, cnonce, snonce)
    c2s_key = hmac.new(key, _CTX_MAC_C2S + cnonce + snonce, hashlib.sha256).digest()
    s2c_key = hmac.new(key, _CTX_MAC_S2C + snonce + cnonce, hashlib.sha256).digest()
    return c2s_key, s2c_key


def wrap_auth_frame(key: bytes, direction: int, seq: int, inner: bytes) -> bytes:
    """Wrap an inner frame (``type|seq|body``) with direction byte, uint64 seq, and HMAC-SHA256."""
    if direction not in (MAC_DIR_C2S, MAC_DIR_S2C):
        raise C.CodecError("bad auth direction")
    if not is_strict_int(seq) or seq <= 0 or seq > 0xFFFFFFFFFFFFFFFF:
        raise C.CodecError("bad auth seq")
    if _RUST_WRAP_AUTH is not None and len(key) == 32:
        try:
            return _RUST_WRAP_AUTH(key, direction, seq, inner)
        except (ValueError, OverflowError) as err:
            raise C.CodecError(str(err)) from err
    hdr = bytes((direction,)) + _U64_BE.pack(seq)
    tag = hmac.new(key, hdr + inner, hashlib.sha256).digest()
    payload = hdr + inner + tag
    if len(payload) > C.MAX_FRAME + _MAC_OVERHEAD:
        raise C.CodecError("frame too large")
    return C.enc_uvarint(len(payload)) + payload


def unwrap_auth_frame(
    key: bytes,
    expected_direction: int,
    last_seq: int,
    payload: bytes,
) -> tuple[int, bytes]:
    """Verify direction, strict monotonic sequence, and HMAC-SHA256 tag of an authenticated envelope."""
    if _RUST_UNWRAP_AUTH is not None and len(key) == 32 and last_seq >= 0:
        try:
            return _RUST_UNWRAP_AUTH(key, expected_direction, last_seq, payload)
        except (ValueError, OverflowError) as err:
            raise C.CodecError(str(err)) from err
    if len(payload) < _MAC_OVERHEAD + 1:
        raise C.CodecError("truncated auth frame")
    direction = payload[0]
    if direction != expected_direction:
        raise C.CodecError("auth direction mismatch")
    seq = _U64_BE.unpack_from(payload, 1)[0]
    if seq <= last_seq:
        raise C.CodecError("auth replay or out-of-order frame")
    body_end = len(payload) - _MAC_TAG_LEN
    inner = payload[_MAC_HDR_LEN:body_end]
    tag = payload[body_end:]
    expected_tag = hmac.new(key, payload[:body_end], hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected_tag):
        raise C.CodecError("auth tag mismatch")
    return seq, inner


def _strip_frame_length(frame: bytes) -> bytes:
    _, pos = C.dec_uvarint(frame, 0)
    return frame[pos:]


class _RawFrameDecoder:
    """Length-prefixed raw frame decoder backed by native ``LinkRawFrameDecoder``."""

    __slots__ = ("_dec", "_max")

    def __init__(self, max_frame: int = C.MAX_FRAME + _MAC_OVERHEAD) -> None:
        self._max = max_frame
        self._dec = _RUST_RAW_DECODER(max_frame)

    @property
    def _buf(self) -> bytes:
        return self._dec.pending_bytes()

    def feed(self, data: bytes) -> list[bytes]:
        if not data:
            return []
        try:
            return self._dec.feed(data if type(data) is bytes else bytes(data))
        except ValueError as err:
            raise C.CodecError(str(err)) from err

    def feed_auth(self, data: bytes, key: bytes, direction: int, last_seq: int) -> tuple[int, list[tuple[int, int, Any]]]:
        if not data:
            return last_seq, []
        try:
            return self._dec.feed_auth(data if type(data) is bytes else bytes(data), key, direction, last_seq)
        except ValueError as err:
            raise C.CodecError(str(err)) from err


class LinkError(Exception):
    """Connection-level failure (closed, timeout, protocol)."""


class LinkAuthError(LinkError):
    """Key missing, wrong, or the server could not prove it knows the key."""


class LinkRemoteError(LinkError):
    """The server answered a request with an ERROR frame."""

    def __init__(self, code: int, msg: str) -> None:
        super().__init__(f"link error {code}: {msg}")
        self.code = code


@dataclass(frozen=True, slots=True)
class Endpoint:
    kind: str            # "unix" | "tcp"
    address: str         # socket path or host
    port: int = 0

    @property
    def label(self) -> str:
        return f"unix:{self.address}" if self.kind == "unix" else f"tcp:{self.address}:{self.port}"

    @property
    def local(self) -> bool:
        return self.kind == "unix" or is_loopback_host(self.address)


PushHandler = Callable[[int, Any], None]


class LinkClient:
    def __init__(self, endpoint: Endpoint, *, key: bytes = b"", client_name: str = "unihome",
                 connect_timeout: float = 1.0, keepalive: float = 15.0,
                 write_timeout: float = 5.0,
                 on_push: PushHandler | None = None,
                 on_ping: Callable[[float], None] | None = None) -> None:
        self.endpoint = endpoint
        self._key = key
        self._name = client_name
        self._connect_timeout = connect_timeout
        self._keepalive = keepalive
        self._write_timeout = write_timeout
        self._on_push = on_push
        self._on_ping = on_ping
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._native_hub: Any = None
        self._native_cid: int | None = None
        self._write_lock = asyncio.Lock()
        self._seq = 0
        self._pending: dict[int, asyncio.Future] = {}
        self._ping_t0: dict[int, float] = {}
        self._tasks: list[asyncio.Task] = []
        self._last_rx = 0.0
        self._closing = False
        self.closed = asyncio.Event()
        self.close_reason: BaseException | None = None
        self.server_name = ""
        self.authenticated = False
        self.frame_auth = False
        self._mac_c2s_key = b""
        self._mac_s2c_key = b""
        self._tx_mac_seq = 0
        self._rx_mac_seq = 0

    @property
    def is_open(self) -> bool:
        has_conn = self._writer is not None or (
            self._native_hub is not None and self._native_cid is not None
        )
        return has_conn and not self._closing and not self.closed.is_set()

    def set_prop_diff(self, enabled: bool = True) -> None:
        """Enable or disable in-Rust ``FT_PROPS`` unchanged-state suppression."""
        if self._native_hub is not None and self._native_cid is not None and not self._closing:
            with contextlib.suppress(Exception):
                self._native_hub.link_set_prop_diff(self._native_cid, bool(enabled))

    def invalidate_prop(
        self,
        siid: int,
        piid: int,
        *,
        dev_ref: int | None = None,
        did: str | None = None,
    ) -> None:
        """Invalidate ``(dev_ref/did, siid, piid)`` in the native ``FT_PROPS`` dedup cache."""
        if self._native_hub is not None and self._native_cid is not None and not self._closing:
            with contextlib.suppress(Exception):
                self._native_hub.link_invalidate_prop(
                    self._native_cid, int(siid), int(piid), dev_ref=dev_ref, did=did
                )

    def clear_prop_diff(self) -> None:
        if self._native_hub is not None and self._native_cid is not None and not self._closing:
            with contextlib.suppress(Exception):
                self._native_hub.link_clear_prop_diff(self._native_cid)

    # ---- connect + handshake -------------------------------------------
    async def connect(self) -> None:
        ep = self.endpoint
        if not ep.local and not self._key:
            await finish_cleanup(self._abort(LinkAuthError("shared key required for non-loopback link")))
            raise LinkAuthError("shared key required for non-loopback link")
        if ep.kind == "unix" and len(ep.address.encode("utf-8")) > 103:
            await finish_cleanup(self._abort(LinkError("unix socket path too long")))
            raise LinkError("unix socket path too long")

        if _can_use_native_link():
            hub = get_io_hub()
            if hub is not None and hasattr(hub, "open_link"):
                try:
                    cid, sname, authed, f_auth = await hub.open_link(
                        is_unix=(ep.kind == "unix"),
                        address=ep.address if ep.kind == "unix" else ep.address.strip("[]"),
                        port=int(ep.port),
                        is_local=ep.local,
                        key=self._key,
                        client_name=self._name,
                        connect_timeout=self._connect_timeout,
                        keepalive=self._keepalive,
                        write_timeout=self._write_timeout,
                        on_frame=self._on_native_frame,
                        on_ping_rtt=self._on_native_ping_rtt,
                        on_closed=self._on_native_closed,
                    )
                    self._native_hub = hub
                    self._native_cid = cid
                    self.server_name = sname
                    self.authenticated = authed
                    self.frame_auth = f_auth
                    self._last_rx = time.monotonic()
                    return
                except NotImplementedError:
                    pass
                except TimeoutError as exc:
                    await finish_cleanup(self._abort(LinkError("connect timeout")))
                    raise LinkError("connect timeout") from exc
                except OSError as exc:
                    mapped = _map_native_link_reason(str(exc))
                    target = mapped if mapped is not None else LinkError("closed by peer")
                    await finish_cleanup(self._abort(target))
                    if isinstance(target, (C.CodecError, asyncio.IncompleteReadError)):
                        raise LinkError(f"connect failed: {type(target).__name__}") from target
                    raise target from exc
                except BaseException as exc:
                    await finish_cleanup(self._abort(exc))
                    raise

        try:
            async with asyncio.timeout(self._connect_timeout):
                await self._open_and_handshake()
        except TimeoutError as exc:
            await finish_cleanup(self._abort(LinkError("connect timeout")))
            raise LinkError("connect timeout") from exc
        except LinkError as exc:
            await finish_cleanup(self._abort(exc))
            raise
        except (OSError, C.CodecError, asyncio.IncompleteReadError) as exc:
            await finish_cleanup(self._abort(exc))
            raise LinkError(f"connect failed: {type(exc).__name__}") from exc
        except BaseException as exc:
            await finish_cleanup(self._abort(exc))
            raise
        self._last_rx = time.monotonic()
        self._tasks = [asyncio.create_task(self._read_loop(), name=f"link-rx {self.endpoint.label}")]
        if self._keepalive > 0:
            self._tasks.append(asyncio.create_task(self._ping_loop(), name="link-ping"))

    def _on_native_ping_rtt(self, rtt_ms: float) -> None:
        if self._closing or self.closed.is_set():
            return
        self._last_rx = time.monotonic()
        if self._on_ping is not None:
            with contextlib.suppress(Exception):
                self._on_ping(rtt_ms)

    def _on_native_frame(self, ftype: int, seq: int, inner: bytes) -> None:
        if self._closing or self.closed.is_set():
            return
        self._last_rx = time.monotonic()
        try:
            _, _, body = C.decode_frame_inner(inner)
        except C.CodecError as exc:
            self._abort_sync(exc)
            return
        self._dispatch_decoded_frame(ftype, seq, body)

    def _on_native_closed(self, reason: str) -> None:
        if self._closing or self.closed.is_set():
            return
        self._abort_sync(_map_native_link_reason(reason))

    def _dispatch_decoded_frame(self, ftype: int, seq: int, body: Any) -> bool:
        """Handle one decoded frame; return False if a session-level ERROR requires abort."""
        if ftype in (C.RESULT, C.PONG):
            if ftype == C.PONG:
                t0 = self._ping_t0.pop(seq, None)
                if t0 is not None and self._on_ping is not None:
                    self._on_ping((time.perf_counter() - t0) * 1000)
            fut = self._pending.get(seq)
            if fut is not None and not fut.done():
                fut.set_result(body)
            return True
        if ftype == C.ERROR:
            fut = self._pending.get(seq) if seq else None
            err = _remote(body)
            if fut is not None and not fut.done():
                fut.set_exception(err)
            elif not seq:
                self._abort_sync(err)
                return False
            return True
        if self._on_push is not None:
            try:
                self._on_push(ftype, body)
            except Exception:
                _LOG.exception("link push handler failed")
        return True

    def _abort_sync(self, reason: BaseException | None) -> None:
        if self._closing or self.closed.is_set():
            return
        self._closing = True
        self.close_reason = reason
        nhub, ncid = self._native_hub, self._native_cid
        self._native_hub = None
        self._native_cid = None
        if nhub is not None and ncid is not None:
            with contextlib.suppress(Exception):
                nhub.close_link(ncid, graceful_bye=False)
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(LinkError("link closed"))
        self._pending.clear()
        self._ping_t0.clear()
        self.closed.set()

    async def _open_and_handshake(self) -> None:
        ep = self.endpoint
        if not ep.local and not self._key:
            raise LinkAuthError("shared key required for non-loopback link")
        if ep.kind == "unix":
            if len(ep.address.encode("utf-8")) > 103:
                raise LinkError("unix socket path too long")
            self._reader, self._writer = await asyncio.open_unix_connection(ep.address)
        else:
            self._reader, self._writer = await asyncio.open_connection(ep.address.strip("[]"), ep.port)
            configure_tcp_socket(self._writer)
        cnonce = secrets.token_bytes(NONCE_LEN)
        client_features = FEATURE_FRAME_AUTH if self._key else 0
        self._writer.write(C.encode_frame(C.HELLO, 0, [C.VERSION, self._name, cnonce, client_features]))
        await self._writer.drain()
        ftype, _, body = await C.read_frame(self._reader)
        if ftype == C.ERROR:
            raise _remote(body)
        if ftype != C.WELCOME or not isinstance(body, list) or len(body) < 5:
            raise LinkError("expected WELCOME")
        version, sname, snonce, auth_required, sproof = body[:5]
        if version != C.VERSION:
            raise LinkError(f"unsupported link version {version!r}")
        if not isinstance(snonce, bytes) or len(snonce) != NONCE_LEN:
            raise LinkError("bad server nonce")
        server_features = 0
        if len(body) >= 6:
            if not is_strict_int(body[5]) or body[5] < 0:
                raise LinkError("bad server features")
            server_features = int(body[5])
        want_frame_auth = bool(server_features & FEATURE_FRAME_AUTH)
        proof_features = server_features if want_frame_auth else 0
        self.server_name = str(sname)[:64]
        proof = None
        if self._key or not ep.local or want_frame_auth:
            if not self._key:
                raise LinkAuthError("shared key required for non-loopback link")
            if not isinstance(sproof, bytes):
                raise LinkAuthError("server did not prove the shared key")
            if hmac.compare_digest(
                sproof, server_proof(self._key, cnonce, snonce, features=proof_features)
            ):
                cproof_features = proof_features
            elif proof_features and hmac.compare_digest(
                sproof, server_proof(self._key, cnonce, snonce, features=0)
            ):
                # XiaomiHub v0.6.7 canonical LINK-03 proof (features=0 HMAC + READY[FEATURE_FRAME_AUTH])
                cproof_features = 0
            else:
                raise LinkAuthError("server did not prove the shared key")
            proof = client_proof(self._key, cnonce, snonce, features=cproof_features)
        elif auth_required:
            raise LinkAuthError("server requires a key")
        self._writer.write(C.encode_frame(C.AUTH, 0, [proof]))
        await self._writer.drain()
        ftype, _, body = await C.read_frame(self._reader)
        if ftype == C.ERROR:
            err = _remote(body)
            raise LinkAuthError(str(err)) if err.code == C.E_AUTH else err
        if ftype != C.READY:
            raise LinkError("expected READY")
        ready_flags = 0
        if isinstance(body, list) and body:
            if not is_strict_int(body[0]) or body[0] < 0:
                raise LinkError("bad READY flags")
            ready_flags = int(body[0])
        if want_frame_auth:
            if not (ready_flags & FEATURE_FRAME_AUTH):
                raise LinkAuthError("server downgraded frame auth")
            self._mac_c2s_key, self._mac_s2c_key = derive_session_mac_keys(
                self._key, cnonce, snonce
            )
            self._tx_mac_seq = 0
            self._rx_mac_seq = 0
            self.frame_auth = True
        elif ready_flags & FEATURE_FRAME_AUTH:
            raise LinkAuthError("unexpected frame auth in READY")
        else:
            self._mac_c2s_key = b""
            self._mac_s2c_key = b""
            self._tx_mac_seq = 0
            self._rx_mac_seq = 0
            self.frame_auth = False
        self.authenticated = proof is not None

    # ---- requests -------------------------------------------------------
    def _next_seq(self) -> int:
        self._seq = self._seq % 0x0FFF_FFE0 + 1
        return self._seq

    def _next_tx_mac_seq(self) -> int:
        self._tx_mac_seq += 1
        return self._tx_mac_seq

    def _pack_wire_frame(self, ftype: int, seq: int, body: Any = _EMPTY) -> bytes:
        if not self.frame_auth:
            return C.encode_frame(ftype, seq) if body is _EMPTY else C.encode_frame(ftype, seq, body)
        if _RUST_ENCODE_AUTH is not None and len(self._mac_c2s_key) == 32 and 0 < ftype < 0x80 and seq >= 0:
            try:
                mac_seq = self._next_tx_mac_seq()
                if body is _EMPTY:
                    return _RUST_ENCODE_AUTH(self._mac_c2s_key, MAC_DIR_C2S, mac_seq, ftype, seq, None, False)
                return _RUST_ENCODE_AUTH(self._mac_c2s_key, MAC_DIR_C2S, mac_seq, ftype, seq, body, True)
            except (ValueError, OverflowError, TypeError) as err:
                raise C.CodecError(str(err)) from err
        raw = C.encode_frame(ftype, seq) if body is _EMPTY else C.encode_frame(ftype, seq, body)
        return wrap_auth_frame(
            self._mac_c2s_key, MAC_DIR_C2S, self._next_tx_mac_seq(), _strip_frame_length(raw)
        )

    async def _send(self, frame: bytes) -> None:
        if self._native_hub is not None and self._native_cid is not None:
            if self._closing or self.closed.is_set():
                raise LinkError("link not open")
            try:
                self._native_hub.send_link(self._native_cid, _strip_frame_length(frame))
            except (BlockingIOError, TimeoutError) as exc:
                raise LinkError(f"send failed: {type(exc).__name__}") from exc
            except (OSError, RuntimeError) as exc:
                self._abort_sync(LinkError(f"send failed: {type(exc).__name__}"))
                raise LinkError(f"send failed: {type(exc).__name__}") from exc
            return
        timed_out = False
        async with self._write_lock:
            w = self._writer
            if w is None or self._closing or self.closed.is_set():
                raise LinkError("link not open")
            wire = (
                wrap_auth_frame(
                    self._mac_c2s_key,
                    MAC_DIR_C2S,
                    self._next_tx_mac_seq(),
                    _strip_frame_length(frame),
                )
                if self.frame_auth
                else frame
            )
            w.write(wire)
            if writer_needs_drain(w):
                try:
                    async with asyncio.timeout(self._write_timeout):
                        await w.drain()
                except TimeoutError:
                    timed_out = True
        if timed_out:
            await self._abort(LinkError("write timeout"))
            raise LinkError("write timeout")

    async def _send_frame(self, ftype: int, seq: int, body: Any = _EMPTY) -> None:
        raw = C.encode_frame(ftype, seq) if body is _EMPTY else C.encode_frame(ftype, seq, body)
        await self._send(raw)

    async def request(self, ftype: int, body: Any, timeout: float) -> Any:
        if not self.is_open:
            raise LinkError("link not open")
        seq = self._next_seq()
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[seq] = fut
        try:
            async with asyncio.timeout(timeout):
                await self._send_frame(ftype, seq, body)
                return await fut
        except TimeoutError as exc:
            raise LinkError("request timeout") from exc
        except (OSError, RuntimeError) as exc:
            self._pending.pop(seq, None)
            err = LinkError(f"send failed: {type(exc).__name__}")
            await self._abort(err)
            raise err from exc
        finally:
            self._pending.pop(seq, None)
            if fut.done() and not fut.cancelled():
                fut.exception()

    async def ping(self, timeout: float = 2.0) -> float:
        t0 = time.perf_counter()
        await self.request(C.PING, None, timeout)
        return (time.perf_counter() - t0) * 1000

    async def close(self) -> None:
        if self._native_hub is not None and self._native_cid is not None and not self._closing and not self.closed.is_set():
            nhub, ncid = self._native_hub, self._native_cid
            self._native_hub = None
            self._native_cid = None
            with contextlib.suppress(Exception):
                nhub.close_link(ncid, graceful_bye=True)
            await finish_cleanup(self._abort(None))
            return
        try:
            if self._writer is not None and not self._closing and not self.closed.is_set():
                with contextlib.suppress(TimeoutError, OSError, RuntimeError, C.CodecError):
                    async with asyncio.timeout(0.2):
                        async with self._write_lock:
                            w = self._writer
                            if w is not None and not self._closing and not self.closed.is_set():
                                w.write(self._pack_wire_frame(C.BYE, 0))
                                await w.drain()
        finally:
            await finish_cleanup(self._abort(None))

    async def _abort(self, reason: BaseException | None) -> None:
        if self._closing or self.closed.is_set():
            return
        self._closing = True
        try:
            self.close_reason = reason
            nhub, ncid = self._native_hub, self._native_cid
            self._native_hub = None
            self._native_cid = None
            if nhub is not None and ncid is not None:
                with contextlib.suppress(Exception):
                    nhub.close_link(ncid, graceful_bye=False)
            me = asyncio.current_task()
            tasks, self._tasks = self._tasks, []
            others = [t for t in tasks if t is not me]
            for t in others:
                t.cancel()
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(LinkError("link closed"))
            self._pending.clear()
            self._ping_t0.clear()
            w, self._writer = self._writer, None
            await safe_close_writer(w, timeout=0.5)
            await cancel_tasks(others, exclude_current=True)
        finally:
            self.closed.set()

    # ---- loops ----------------------------------------------------------
    async def _read_loop(self) -> None:
        reason: BaseException | None = None
        graceful_bye = False
        auth_mode = self.frame_auth
        raw_dec = _RawFrameDecoder(C.MAX_FRAME + _MAC_OVERHEAD) if auth_mode else None
        dec = None if auth_mode else C.FrameDecoder()
        try:
            while True:
                chunk = await self._reader.read(65536)  # type: ignore[union-attr]
                if not chunk:
                    pending = raw_dec._buf if raw_dec is not None else dec._buf  # type: ignore[union-attr]
                    reason = (
                        asyncio.IncompleteReadError(bytes(pending), None)
                        if pending
                        else LinkError("peer closed")
                    )
                    return
                self._last_rx = time.monotonic()
                if raw_dec is not None:
                    if len(self._mac_s2c_key) == 32:
                        self._rx_mac_seq, frames = raw_dec.feed_auth(
                            chunk, self._mac_s2c_key, MAC_DIR_S2C, self._rx_mac_seq
                        )
                    else:
                        frames = []
                        for payload in raw_dec.feed(chunk):
                            new_seq, inner = unwrap_auth_frame(
                                self._mac_s2c_key, MAC_DIR_S2C, self._rx_mac_seq, payload
                            )
                            self._rx_mac_seq = new_seq
                            frames.append(C.decode_frame_inner(inner))
                else:
                    frames = dec.feed(chunk)  # type: ignore[union-attr]
                for ftype, seq, body in frames:
                    if ftype == C.PING:
                        await self._send_frame(C.PONG, seq)
                    elif ftype == C.BYE:
                        graceful_bye = True
                        return
                    elif ftype == C.ERROR and not seq:
                        reason = _remote(body)
                        return
                    else:
                        self._dispatch_decoded_frame(ftype, seq, body)
        except asyncio.CancelledError:
            raise
        except asyncio.IncompleteReadError as exc:
            reason = LinkError("peer closed") if not exc.partial else exc
        except (ConnectionError, OSError, LinkError) as exc:
            reason = exc
        except C.CodecError as exc:
            reason = exc
        finally:
            if not self._closing and not self.closed.is_set():
                abort_reason = (
                    None
                    if graceful_bye
                    else (reason if reason is not None else LinkError("closed by peer"))
                )
                await finish_cleanup(self._abort(abort_reason))

    async def _ping_loop(self) -> None:
        half = self._keepalive / 2
        dead_after = self._keepalive * 1.5
        wait = half
        while True:
            await asyncio.sleep(wait)
            idle = time.monotonic() - self._last_rx
            if idle > dead_after:
                await self._abort(LinkError("keepalive timeout"))
                return
            if idle >= half:
                seq = self._next_seq()
                if len(self._ping_t0) > 64:
                    self._ping_t0.clear()
                self._ping_t0[seq] = time.perf_counter()
                try:
                    async with asyncio.timeout(self._keepalive):
                        await self._send_frame(C.PING, seq)
                except (TimeoutError, LinkError, OSError, RuntimeError):
                    self._ping_t0.pop(seq, None)
                    if not self.is_open:
                        return
                wait = half
            else:
                wait = max(0.5, half - idle)


def _remote(body: Any) -> LinkRemoteError:
    code, msg = C.E_PROTOCOL, "error"
    if isinstance(body, list) and body:
        code = body[0] if is_strict_int(body[0]) else C.E_PROTOCOL
        msg = str(body[1])[:200] if len(body) > 1 else ""
    return LinkRemoteError(code, msg)


__all__ = [
    "FEATURE_FRAME_AUTH",
    "MAC_DIR_C2S",
    "MAC_DIR_S2C",
    "Endpoint",
    "LinkAuthError",
    "LinkClient",
    "LinkError",
    "LinkRemoteError",
    "PushHandler",
    "client_proof",
    "derive_session_mac_keys",
    "server_proof",
    "unix_socket_present",
    "unwrap_auth_frame",
    "wrap_auth_frame",
]
