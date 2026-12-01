"""`_miot-central._tcp` discovery: a pure DNS-message parser plus an injected browser.

This module never opens a socket. The caller injects a `Browser` that returns
raw mDNS response packets (from zeroconf, a daemon-owned socket, or a test
fixture); we parse PTR/SRV/TXT/A/AAAA and pick the hub to connect to.

TXT carries one `profile=<base64>` string, 23 bytes when decoded:
  [0] role flags (0x14 = primary 中枢, 0x04 = backup), [1:5] reserved,
  [5:9] hub DID u32 big-endian, [9:17] home mid, [17:20] priority, [20:23] tail.
"""
from __future__ import annotations

import base64
import ipaddress
import struct
from dataclasses import dataclass, field
from typing import Protocol

SERVICE = "_miot-central._tcp.local"
DEFAULT_PORT = 8883

T_A, T_PTR, T_TXT, T_AAAA, T_SRV = 1, 12, 16, 28, 33

ROLE_PRIMARY = 0x14
ROLE_BACKUP = 0x04


class Browser(Protocol):
    async def browse(self, service: str, timeout: float) -> list[bytes]:
        """Raw DNS response packets seen for `service` within `timeout`."""


class DnsError(ValueError):
    pass


@dataclass
class Record:
    name: str
    rtype: int
    ttl: int
    data: object


@dataclass
class HubProfile:
    role: int
    did: str
    mid: bytes
    priority: int

    @property
    def is_primary(self) -> bool:
        return bool(self.role & 0x10)


@dataclass
class CentralService:
    instance: str
    host: str = ""
    port: int = DEFAULT_PORT
    addresses: list[str] = field(default_factory=list)
    txt: dict[str, str] = field(default_factory=dict)
    profile: HubProfile | None = None
    ttl: int = 120

    @property
    def address(self) -> str:
        v4 = [a for a in self.addresses if ":" not in a]
        return (v4 or self.addresses or [""])[0]


def _read_name(buf: bytes, off: int, depth: int = 0) -> tuple[str, int]:
    labels: list[str] = []
    end: int | None = None
    hops = 0
    while True:
        if off >= len(buf):
            raise DnsError("name past end")
        ln = buf[off]
        if ln == 0:
            off += 1
            break
        if ln & 0xC0 == 0xC0:
            if off + 1 >= len(buf):
                raise DnsError("bad pointer")
            ptr = ((ln & 0x3F) << 8) | buf[off + 1]
            if end is None:
                end = off + 2
            hops += 1
            if hops > 32 or ptr >= len(buf):
                raise DnsError("pointer loop")
            off = ptr
            continue
        if ln & 0xC0:
            raise DnsError("bad label type")
        off += 1
        if off + ln > len(buf):
            raise DnsError("label past end")
        labels.append(buf[off:off + ln].decode("utf-8", "replace"))
        off += ln
    return ".".join(labels), (end if end is not None else off)


def parse_txt(rdata: bytes) -> dict[str, str]:
    out: dict[str, str] = {}
    i = 0
    while i < len(rdata):
        ln = rdata[i]
        piece = rdata[i + 1:i + 1 + ln]
        i += 1 + ln
        if not piece:
            continue
        k, _, v = piece.decode("utf-8", "replace").partition("=")
        out.setdefault(k.lower(), v)
    return out


def parse_message(buf: bytes) -> list[Record]:
    """All answer/authority/additional records of a DNS message."""
    if len(buf) < 12:
        raise DnsError("short header")
    _id, _flags, qd, an, ns, ar = struct.unpack(">6H", buf[:12])
    off = 12
    for _ in range(qd):
        _, off = _read_name(buf, off)
        off += 4
    recs: list[Record] = []
    for _ in range(an + ns + ar):
        name, off = _read_name(buf, off)
        if off + 10 > len(buf):
            raise DnsError("short rr")
        rtype, _cls, ttl, rdlen = struct.unpack(">HHIH", buf[off:off + 10])
        off += 10
        rd_off, off = off, off + rdlen
        if off > len(buf):
            raise DnsError("rdata past end")
        rdata = buf[rd_off:off]
        data: object = rdata
        if rtype == T_PTR:
            data = _read_name(buf, rd_off)[0]
        elif rtype == T_SRV and rdlen >= 7:
            prio, weight, port = struct.unpack(">HHH", rdata[:6])
            data = (prio, weight, port, _read_name(buf, rd_off + 6)[0])
        elif rtype == T_A and rdlen == 4:
            data = str(ipaddress.IPv4Address(rdata))
        elif rtype == T_AAAA and rdlen == 16:
            data = str(ipaddress.IPv6Address(rdata))
        elif rtype == T_TXT:
            data = parse_txt(rdata)
        recs.append(Record(name.lower(), rtype, ttl, data))
    return recs


def decode_profile(value: str) -> HubProfile | None:
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, TypeError):
        return None
    if len(raw) < 20:
        return None
    did = struct.unpack(">I", raw[5:9])[0]
    prio = int.from_bytes(raw[17:20], "big")
    return HubProfile(role=raw[0], did=str(did), mid=raw[9:17], priority=prio)


def services_from_records(recs: list[Record], service: str = SERVICE) -> list[CentralService]:
    svc = service.lower().rstrip(".")
    instances = [r.data for r in recs if r.rtype == T_PTR and r.name == svc]
    # SRV/TXT without PTR (unicast answers) still name an instance
    for r in recs:
        if r.rtype in (T_SRV, T_TXT) and r.name.endswith("." + svc) and r.name not in instances:
            instances.append(r.name)
    out: list[CentralService] = []
    for inst in dict.fromkeys(str(i).lower() for i in instances):
        cs = CentralService(instance=inst)
        for r in recs:
            if r.name != inst:
                continue
            if r.rtype == T_SRV:
                _p, _w, cs.port, cs.host = r.data  # type: ignore[misc]
                cs.host = cs.host.lower()
                cs.ttl = r.ttl
            elif r.rtype == T_TXT:
                cs.txt.update(r.data)  # type: ignore[arg-type]
        if cs.host:
            cs.addresses = [str(r.data) for r in recs
                            if r.rtype in (T_A, T_AAAA) and r.name == cs.host]
        if "profile" in cs.txt:
            cs.profile = decode_profile(cs.txt["profile"])
        out.append(cs)
    return out


def merge_packets(packets: list[bytes], service: str = SERVICE) -> list[CentralService]:
    recs: list[Record] = []
    for p in packets:
        try:
            recs.extend(parse_message(p))
        except DnsError:
            continue
    return services_from_records(recs, service)


def pick_hub(services: list[CentralService], *, uid_mid: bytes | None = None) -> CentralService | None:
    """Primary first, then highest priority; only services with an address."""
    usable = [s for s in services if s.address and s.port]
    if uid_mid is not None:
        usable = [s for s in usable if s.profile is None or s.profile.mid == uid_mid]
    if not usable:
        return None

    def rank(s: CentralService) -> tuple[int, int]:
        p = s.profile
        return (1 if p and p.is_primary else 0, p.priority if p else -1)

    return max(usable, key=rank)


async def discover(browser: Browser, timeout: float = 2.0) -> list[CentralService]:
    return merge_packets(await browser.browse(SERVICE, timeout))
