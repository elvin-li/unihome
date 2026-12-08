"""Asyncio client for the xiaomihub link (one persistent stream, push both ways)."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from unihome.net.engine import (
    cancel_tasks,
    configure_tcp_socket,
    finish_cleanup,
    safe_close_writer,
    unix_socket_present,
)
from unihome.transports._common import is_loopback_host, is_strict_int

from . import codec as C

_LOG = logging.getLogger(__name__)

NONCE_LEN = 16
_CTX_SERVER = b"xhl1-server"
_CTX_CLIENT = b"xhl1-client"


def server_proof(key: bytes, cnonce: bytes, snonce: bytes) -> bytes:
    return hmac.new(key, _CTX_SERVER + cnonce + snonce, hashlib.sha256).digest()


def client_proof(key: bytes, cnonce: bytes, snonce: bytes) -> bytes:
    return hmac.new(key, _CTX_CLIENT + snonce + cnonce, hashlib.sha256).digest()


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

    @property
    def is_open(self) -> bool:
        return self._writer is not None and not self._closing and not self.closed.is_set()

    # ---- connect + handshake -------------------------------------------
    async def connect(self) -> None:
        try:
            await asyncio.wait_for(self._open_and_handshake(), self._connect_timeout)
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

    async def _open_and_handshake(self) -> None:
        ep = self.endpoint
        if ep.kind == "unix":
            self._reader, self._writer = await asyncio.open_unix_connection(ep.address)
        else:
            self._reader, self._writer = await asyncio.open_connection(ep.address, ep.port)
            configure_tcp_socket(self._writer)
        cnonce = secrets.token_bytes(NONCE_LEN)
        self._writer.write(C.encode_frame(C.HELLO, 0, [C.VERSION, self._name, cnonce, 0]))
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
        self.server_name = str(sname)[:64]
        proof = None
        if self._key:
            if not isinstance(sproof, bytes) or not hmac.compare_digest(
                    sproof, server_proof(self._key, cnonce, snonce)):
                raise LinkAuthError("server did not prove the shared key")
            proof = client_proof(self._key, cnonce, snonce)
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
        self.authenticated = proof is not None

    # ---- requests -------------------------------------------------------
    def _next_seq(self) -> int:
        self._seq = self._seq % 0x0FFF_FFFF + 1
        return self._seq

    async def _send(self, frame: bytes) -> None:
        timed_out = False
        async with self._write_lock:
            w = self._writer
            if w is None or self._closing or self.closed.is_set():
                raise LinkError("link not open")
            w.write(frame)
            try:
                await asyncio.wait_for(w.drain(), timeout=self._write_timeout)
            except TimeoutError:
                timed_out = True
        if timed_out:
            await self._abort(LinkError("write timeout"))
            raise LinkError("write timeout")

    async def request(self, ftype: int, body: Any, timeout: float) -> Any:
        if not self.is_open:
            raise LinkError("link not open")
        seq = self._next_seq()
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[seq] = fut
        try:
            frame = C.encode_frame(ftype, seq, body)

            async def _send_and_wait() -> Any:
                await self._send(frame)
                return await fut

            return await asyncio.wait_for(_send_and_wait(), timeout)
        except TimeoutError as exc:
            raise LinkError("request timeout") from exc
        except (OSError, RuntimeError) as exc:
            raise LinkError(f"send failed: {type(exc).__name__}") from exc
        finally:
            self._pending.pop(seq, None)

    async def ping(self, timeout: float = 2.0) -> float:
        t0 = time.perf_counter()
        await self.request(C.PING, None, timeout)
        return (time.perf_counter() - t0) * 1000

    async def close(self) -> None:
        if self._writer is not None and not self._closing and not self.closed.is_set() and not self._write_lock.locked():
            with contextlib.suppress(OSError, RuntimeError):
                self._writer.write(C.encode_frame(C.BYE, 0))
        await finish_cleanup(self._abort(None))

    async def _abort(self, reason: BaseException | None) -> None:
        if self._closing or self.closed.is_set():
            return
        self._closing = True
        try:
            self.close_reason = reason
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
        dec = C.FrameDecoder()
        try:
            while True:
                chunk = await self._reader.read(65536)  # type: ignore[union-attr]
                if not chunk:
                    reason = (
                        asyncio.IncompleteReadError(bytes(dec._buf), None)
                        if dec._buf
                        else LinkError("peer closed")
                    )
                    return
                self._last_rx = time.monotonic()
                for ftype, seq, body in dec.feed(chunk):
                    if ftype in (C.RESULT, C.PONG):
                        if ftype == C.PONG:
                            t0 = self._ping_t0.pop(seq, None)
                            if t0 is not None and self._on_ping is not None:
                                self._on_ping((time.perf_counter() - t0) * 1000)
                        fut = self._pending.get(seq)
                        if fut is not None and not fut.done():
                            fut.set_result(body)
                    elif ftype == C.ERROR:
                        fut = self._pending.get(seq) if seq else None
                        err = _remote(body)
                        if fut is not None and not fut.done():
                            fut.set_exception(err)
                        elif not seq:
                            reason = err
                            return
                    elif ftype == C.PING:
                        await self._send(C.encode_frame(C.PONG, seq))
                    elif ftype == C.BYE:
                        graceful_bye = True
                        return
                    elif self._on_push is not None:
                        try:
                            self._on_push(ftype, body)
                        except Exception:  # a bad push must not kill the link
                            _LOG.exception("link push handler failed")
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
                    await asyncio.wait_for(
                        self._send(C.encode_frame(C.PING, seq)),
                        timeout=self._keepalive,
                    )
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
    "Endpoint",
    "LinkAuthError",
    "LinkClient",
    "LinkError",
    "LinkRemoteError",
    "PushHandler",
    "client_proof",
    "server_proof",
    "unix_socket_present",
]
