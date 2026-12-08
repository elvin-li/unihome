"""Default mDNS browser: one-shot queries only, never advertises.

RFC 6762 section 5.1 "one-shot" query: we send a PTR question for the service
from an ephemeral UDP port (never 5353), so we are not an mDNS responder and
cannot answer, announce or probe anything. Responders reply by unicast to our
port. The socket lives only for the browse window.
"""
from __future__ import annotations

import asyncio
import contextlib
import socket
import struct

MDNS_GROUP = "224.0.0.251"
MDNS_PORT = 5353


def build_ptr_query(service: str, qid: int = 0) -> bytes:
    name = b"".join(bytes((len(p),)) + p.encode() for p in service.rstrip(".").split(".")) + b"\x00"
    # QU bit (0x8000) asks for a unicast reply
    return struct.pack(">6H", qid, 0, 1, 0, 0, 0) + name + struct.pack(">HH", 12, 0x8001)


class _Collector(asyncio.DatagramProtocol):
    __slots__ = ("packets",)

    def __init__(self) -> None:
        self.packets: list[bytes] = []

    def datagram_received(self, data: bytes, addr) -> None:
        if len(self.packets) < 64 and len(data) <= 9000:
            self.packets.append(data)


class OneShotBrowser:
    """Browse-only. `targets` defaults to the mDNS group; tests override it."""

    __slots__ = ("repeats", "targets")

    def __init__(self, targets: list[tuple[str, int]] | None = None, repeats: int = 2) -> None:
        self.targets = targets or [(MDNS_GROUP, MDNS_PORT)]
        self.repeats = max(1, repeats)

    async def browse(self, service: str, timeout: float) -> list[bytes]:
        loop = asyncio.get_running_loop()
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setblocking(False)
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
            sock.bind(("0.0.0.0", 0))  # ephemeral port: query only, never a responder
            transport, proto = await loop.create_datagram_endpoint(_Collector, sock=sock)
        except BaseException:
            sock.close()
            raise
        try:
            query = build_ptr_query(service)
            gap = timeout / (self.repeats + 1)
            for _ in range(self.repeats):
                for t in self.targets:
                    with contextlib.suppress(OSError):
                        transport.sendto(query, t)
                await asyncio.sleep(gap)
            await asyncio.sleep(max(0.0, timeout - gap * self.repeats))
            return list(proto.packets)
        finally:
            transport.close()
