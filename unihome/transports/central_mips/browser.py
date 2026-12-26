"""Default mDNS browser: one-shot queries only, never advertises.

RFC 6762 section 5.1 "one-shot" query: we send a PTR question for the service
from an ephemeral UDP port (never 5353), so we are not an mDNS responder and
cannot answer, announce or probe anything. Responders reply by unicast to our
port. The socket lives only for the browse window.
"""
from __future__ import annotations

import asyncio
import contextlib
import math
import socket
import struct
from collections.abc import Callable

MDNS_GROUP = "224.0.0.251"
MDNS_PORT = 5353
_EARLY_WAKE_GRACE_S = 0.15


def build_ptr_query(service: str, qid: int = 0) -> bytes:
    name = b"".join(bytes((len(p),)) + p.encode() for p in service.rstrip(".").split(".")) + b"\x00"
    # QU bit (0x8000) asks for a unicast reply
    return struct.pack(">6H", qid, 0, 1, 0, 0, 0) + name + struct.pack(">HH", 12, 0x8001)


class _Collector(asyncio.DatagramProtocol):
    __slots__ = ("_on_valid", "packets")

    def __init__(self, on_valid: Callable[[], None] | None = None) -> None:
        self.packets: list[bytes] = []
        self._on_valid = on_valid

    def datagram_received(self, data: bytes, addr) -> None:
        if len(self.packets) < 64 and len(data) <= 9000:
            self.packets.append(data)
            if self._on_valid is not None and len(data) >= 12 and (data[2] & 0x80):
                self._on_valid()


class OneShotBrowser:
    """Browse-only. `targets` defaults to the mDNS group; tests override it."""

    __slots__ = ("repeats", "targets")

    def __init__(self, targets: list[tuple[str, int]] | None = None, repeats: int = 2) -> None:
        self.targets = targets or [(MDNS_GROUP, MDNS_PORT)]
        self.repeats = max(1, repeats)

    async def browse(self, service: str, timeout: float) -> list[bytes]:
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout < 0:
            raise ValueError(f"invalid browse timeout: {timeout!r}")
        loop = asyncio.get_running_loop()
        first_reply = asyncio.Event()
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setblocking(False)
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
            sock.bind(("0.0.0.0", 0))  # ephemeral port: query only, never a responder
            transport, proto = await loop.create_datagram_endpoint(
                lambda: _Collector(first_reply.set), sock=sock
            )
        except BaseException:
            sock.close()
            raise
        try:
            query = build_ptr_query(service)
            deadline = loop.time() + max(0.0, timeout)
            gap = timeout / (self.repeats + 1)
            for _ in range(self.repeats):
                for t in self.targets:
                    with contextlib.suppress(OSError):
                        transport.sendto(query, t)
                rem = deadline - loop.time()
                if rem <= 0:
                    break
                wait_s = min(gap, rem)
                if wait_s > 0:
                    with contextlib.suppress(TimeoutError):
                        async with asyncio.timeout(wait_s):
                            await first_reply.wait()
                if first_reply.is_set():
                    grace = min(_EARLY_WAKE_GRACE_S, max(0.0, deadline - loop.time()))
                    if grace > 0:
                        await asyncio.sleep(grace)
                    return list(proto.packets)
            rem = deadline - loop.time()
            if rem > 0:
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(rem):
                        await first_reply.wait()
                if first_reply.is_set():
                    grace = min(_EARLY_WAKE_GRACE_S, max(0.0, deadline - loop.time()))
                    if grace > 0:
                        await asyncio.sleep(grace)
            return list(proto.packets)
        finally:
            transport.close()
