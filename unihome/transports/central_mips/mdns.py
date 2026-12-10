"""`_miot-central._tcp` discovery: a pure DNS-message parser plus an injected browser.

This module never opens a socket. The caller injects a `Browser` that returns
raw mDNS response packets (from zeroconf, a daemon-owned socket, or a test
fixture); we parse PTR/SRV/TXT/A/AAAA and pick the hub to connect to.

TXT carries one `profile=<base64>` string (23-byte binary payload), decoded as
(protocol facts for the hub path, see docs/central-protocol.md):
  [1:9]   hub DID, u64 big-endian
  [9:17]  home group id, little-endian: hex of the reversed bytes equals the
          cloud home's `group_id`
  [20]    high nibble = role; 1 is the primary hub that accepts app clients
  [22]    bit 1 = the hub runs the MQTT suite
Bytes [0], [17:20] and the rest are not interpreted by the reference client;
we read [17:20] as a tie-break only.
Only services with role 1 and the MQTT bit are usable.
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


class Browser(Protocol):
    async def browse(self, service: str, timeout: float) -> list[bytes]:
        """Raw DNS response packets seen for `service` within `timeout`."""


class DnsError(ValueError):
    pass


@dataclass(slots=True)
class Record:
    name: str
    rtype: int
    ttl: int
    data: object


@dataclass(slots=True)
class HubProfile:
    role: int          # high nibble of byte 20
    did: str
    mid: bytes         # bytes 9..17 as sent
    priority: int      # bytes 17..20, tie-break only (not interpreted upstream)
    suite_mqtt: bool = True
    flags: int = 0     # byte 0, kept for diagnostics

    @property
    def group_id(self) -> str:
        """The cloud home's group_id (hex of the reversed group bytes)."""
        return self.mid[::-1].hex()

    @property
    def is_primary(self) -> bool:
        return self.role == 1

    @property
    def usable(self) -> bool:
        return self.role == 1 and self.suite_mqtt


@dataclass(slots=True)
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
        return next((a for a in self.addresses if ":" not in a), self.addresses[0] if self.addresses else "")


def _read_name(buf: bytes, off: int) -> tuple[str, int]:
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
        if i + 1 + ln > len(rdata):
            break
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
        if off + 4 > len(buf):
            raise DnsError("short question")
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
            if rdlen < 1:
                continue
            target, end_off = _read_name(buf, rd_off)
            if end_off > off:
                raise DnsError("ptr target past rdata")
            data = target
        elif rtype == T_SRV:
            if rdlen < 7:
                continue   # too short to hold port + target; never hand raw bytes on as an SRV
            prio, weight, port = struct.unpack(">HHH", rdata[:6])
            target, end_off = _read_name(buf, rd_off + 6)
            if end_off > off:
                raise DnsError("srv target past rdata")
            data = (prio, weight, port, target)
        elif rtype == T_A:
            if rdlen != 4:
                continue   # a wrong-sized address record would become a bogus "b'..'" address
            data = str(ipaddress.IPv4Address(rdata))
        elif rtype == T_AAAA:
            if rdlen != 16:
                continue
            data = str(ipaddress.IPv6Address(rdata))
        elif rtype == T_TXT:
            data = parse_txt(rdata)
        recs.append(Record(name.lower(), rtype, ttl, data))
    return recs


# Layout of the base64 "profile" TXT value (docs/central-protocol.md, mDNS section):
# [0] flags | [1:9] did, u64 BE | [9:17] home group id, reversed | [17:20] priority, BE |
# [20] role in the high nibble (1 = primary) | [21] unused | [22] suites, bit 1 = MQTT
_FLAGS, _DID, _MID, _PRIO, _ROLE, _SUITES = 0, slice(1, 9), slice(9, 17), slice(17, 20), 20, 22
_SUITE_MQTT = 0x02
_PROFILE_LEN = 23


def decode_profile(value: str) -> HubProfile | None:
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, TypeError):
        return None
    if len(raw) < _PROFILE_LEN:
        return None
    return HubProfile(role=raw[_ROLE] >> 4, did=str(int.from_bytes(raw[_DID], "big")),
                      mid=raw[_MID], priority=int.from_bytes(raw[_PRIO], "big"),
                      suite_mqtt=bool(raw[_SUITES] & _SUITE_MQTT), flags=raw[_FLAGS])


def services_from_records(recs: list[Record], service: str = SERVICE) -> list[CentralService]:
    svc = service.lower().rstrip(".")
    by_name: dict[str, list[Record]] = {}
    for r in recs:
        by_name.setdefault(r.name, []).append(r)
    instances = [r.data for r in by_name.get(svc, ()) if r.rtype == T_PTR]
    # SRV/TXT without PTR (unicast answers) still name an instance
    for r in recs:
        if r.rtype in (T_SRV, T_TXT) and r.name.endswith("." + svc) and r.name not in instances:
            instances.append(r.name)
    out: list[CentralService] = []
    for inst in dict.fromkeys(str(i).lower() for i in instances):
        cs = CentralService(instance=inst, ttl=0)
        saw_live_srv = False
        inst_recs = by_name.get(inst, ())
        for r in inst_recs:
            if r.rtype == T_SRV:
                if saw_live_srv and r.ttl == 0:
                    continue
                _p, _w, cs.port, cs.host = r.data  # type: ignore[misc]
                cs.host = cs.host.lower()
                cs.ttl = r.ttl
                if r.ttl > 0:
                    saw_live_srv = True
            elif r.rtype == T_TXT:
                cs.txt.update(r.data)  # type: ignore[arg-type]
        if cs.host:
            addr_recs = [r for r in by_name.get(cs.host, ()) if r.rtype in (T_A, T_AAAA)]
            live_addrs = [str(r.data) for r in addr_recs if r.ttl > 0]
            cs.addresses = live_addrs or [str(r.data) for r in addr_recs]
        if not saw_live_srv and cs.ttl == 0 and any(r.rtype == T_PTR and r.ttl > 0 for r in inst_recs):
            cs.ttl = 120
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


def rank_hubs(
    services: list[CentralService],
    *,
    uid_mid: bytes | None = None,
    group_id: str | None = None,
    prefer_did: str | None = None,
) -> list[CentralService]:
    """Return usable primary MQTT hubs sorted descending by preference/priority."""
    usable = [
        s for s in services
        if s.address and s.port and (s.profile is None or s.profile.usable)
    ]
    live = [s for s in usable if s.ttl > 0]
    if live:
        usable = live
    if uid_mid is not None:
        usable = [s for s in usable if s.profile is None or s.profile.mid == uid_mid]
    if group_id:
        gid = group_id.lower()
        usable = [s for s in usable if s.profile is None or s.profile.group_id == gid]
    if not usable:
        return []

    def _rank(s: CentralService) -> tuple[int, int, int]:
        p = s.profile
        return (
            1 if (prefer_did and p is not None and p.did == prefer_did) else 0,
            1 if p and p.is_primary else 0,
            p.priority if p else -1,
        )

    return sorted(usable, key=_rank, reverse=True)


def pick_hub(
    services: list[CentralService],
    *,
    uid_mid: bytes | None = None,
    group_id: str | None = None,
    prefer_did: str | None = None,
) -> CentralService | None:
    """Usable primary hubs with an IPv4/IPv6 address; filtered by home when asked.

    A service whose profile says it is not a primary MQTT hub is never picked.
    """
    ranked = rank_hubs(services, uid_mid=uid_mid, group_id=group_id, prefer_did=prefer_did)
    return ranked[0] if ranked else None


async def discover(browser: Browser, timeout: float = 2.0) -> list[CentralService]:
    return merge_packets(await browser.browse(SERVICE, timeout))
