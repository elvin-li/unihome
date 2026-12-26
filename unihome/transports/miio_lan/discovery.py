"""On-demand miio hello discovery. Never runs on its own: the caller names the target."""
from __future__ import annotations

import asyncio
import ipaddress
import math
import socket
from dataclasses import dataclass

from .protocol import HEADER_LEN, HELLO, PORT, parse_hello_reply


@dataclass(frozen=True, slots=True)
class Found:
    ip: str
    port: int
    did: int
    stamp: int
    token_present: bool


class _Collect(asyncio.DatagramProtocol):
    __slots__ = ("found",)

    def __init__(self) -> None:
        self.found: dict[tuple[str, int], Found] = {}

    def datagram_received(self, data: bytes, addr) -> None:
        if len(data) != HEADER_LEN or data == HELLO:
            return
        r = parse_hello_reply(data)
        if r is None:
            return
        self.found[(addr[0], addr[1])] = Found(addr[0], addr[1], r.did, r.stamp, r.token_present)


async def discover(
    target: str,
    *,
    port: int = PORT,
    timeout: float = 2.0,
    bind_host: str = "0.0.0.0",
    repeats: int = 2,
) -> list[Found]:
    """Send hello to ``target`` (a broadcast or unicast IPv4 literal) and collect replies.

    ``target`` has no default on purpose: discovery only probes what the caller names.
    """
    try:
        ip = str(ipaddress.IPv4Address(target.strip()))
    except (ValueError, AttributeError):
        raise ValueError("discover target must be an IPv4 literal") from None
    if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
        raise ValueError(f"invalid discover port: {port!r}")
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout < 0:
        raise ValueError(f"invalid discover timeout: {timeout!r}")
    if isinstance(repeats, bool):
        raise ValueError(f"invalid discover repeats: {repeats!r}")
    loop = asyncio.get_running_loop()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.setblocking(False)
        sock.bind((bind_host, 0))
        udp, proto = await loop.create_datagram_endpoint(_Collect, sock=sock)
    except BaseException:
        sock.close()
        raise
    try:
        for _ in range(max(1, repeats)):
            udp.sendto(HELLO, (ip, port))
            await asyncio.sleep(timeout / max(1, repeats))
    finally:
        udp.close()
    return sorted(proto.found.values(), key=lambda f: (ipaddress.IPv4Address(f.ip), f.port))
