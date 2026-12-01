"""Build mDNS response packets for tests (fixture values only)."""
from __future__ import annotations

import base64
import ipaddress
import struct


def name(n: str) -> bytes:
    return b"".join(bytes((len(p),)) + p.encode() for p in n.rstrip(".").split(".")) + b"\x00"


def rr(owner: bytes, rtype: int, rdata: bytes, ttl: int = 120) -> bytes:
    return owner + struct.pack(">HHIH", rtype, 0x8001, ttl, len(rdata)) + rdata


def profile(role: int, did: int, mid: bytes = b"\x01" * 8, prio: int = 160, *,
            hub_role: int | None = None, mqtt: bool = True) -> str:
    """`role` is the legacy flag byte 0 (0x14 primary / 0x04 backup); byte 20's
    high nibble follows it (1 for primary, 2 for backup) unless `hub_role` is given."""
    r = hub_role if hub_role is not None else (1 if role & 0x10 else 2)
    raw = (bytes((role,)) + struct.pack(">Q", did) + mid + prio.to_bytes(3, "big")
           + bytes((r << 4, 0, 0x02 if mqtt else 0)))
    return base64.b64encode(raw).decode()


def response(instance: str, host: str, ip: str, port: int, txt: dict[str, str] | None = None,
             service: str = "_miot-central._tcp.local") -> bytes:
    inst = f"{instance}.{service}"
    txt_rd = b"".join(bytes((len(s),)) + s for s in
                      (f"{k}={v}".encode() for k, v in (txt or {}).items())) or b"\x00"
    recs = [
        rr(name(service), 12, name(inst)),
        rr(name(inst), 33, struct.pack(">HHH", 0, 0, port) + name(host)),
        rr(name(inst), 16, txt_rd),
        rr(name(host), 1, ipaddress.IPv4Address(ip).packed),
    ]
    return struct.pack(">6H", 0, 0x8400, 0, len(recs), 0, 0) + b"".join(recs)


def compressed_response(ip: str, port: int) -> bytes:
    """PTR + SRV + A using name compression pointers."""
    hdr = struct.pack(">6H", 0, 0x8400, 0, 3, 0, 0)
    svc = name("_miot-central._tcp.local")
    svc_off = 12
    body = svc + struct.pack(">HHIH", 12, 1, 120, 0)
    # PTR rdata: "hub" + pointer to svc
    ptr_rd = b"\x03hub" + struct.pack(">H", 0xC000 | svc_off)
    body = svc + struct.pack(">HHIH", 12, 1, 120, len(ptr_rd)) + ptr_rd
    inst_off = 12 + len(svc) + 10
    host_name = b"\x05xq-hb\x05local\x00"
    srv_rd = struct.pack(">HHH", 0, 0, port) + host_name
    srv = struct.pack(">H", 0xC000 | inst_off) + struct.pack(">HHIH", 33, 1, 120, len(srv_rd)) + srv_rd
    host_off = 12 + len(body) + 2 + 10 + 6
    a = struct.pack(">H", 0xC000 | host_off) + struct.pack(">HHIH", 1, 1, 120, 4) + ipaddress.IPv4Address(ip).packed
    return hdr + body + srv + a


class FakeBrowser:
    def __init__(self, packets: list[bytes] | None = None) -> None:
        self.packets = packets or []
        self.calls = 0

    async def browse(self, service: str, timeout: float) -> list[bytes]:
        self.calls += 1
        return list(self.packets)
