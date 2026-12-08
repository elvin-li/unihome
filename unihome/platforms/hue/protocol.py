"""Philips Hue local LAN protocol: mDNS discovery and CIE XY / mirek color math."""
from __future__ import annotations

import asyncio
import contextlib
import socket
import struct
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from unihome.platforms._lan_common import ipv4_broadcast_addrs, norm_mac_colon

DEFAULT_PORT = 443
DEFAULT_HTTP_PORT = 80
MDNS_ADDR = "224.0.0.251"
MDNS_PORT = 5353
SERVICE_TYPE = "_hue._tcp.local."

MIN_MIREK = 153
MAX_MIREK = 500
_D65_WHITE_XY = (0.3127, 0.3290)


class HueProtocolError(Exception):
    """Malformed, rejected, or unexpected Philips Hue LAN response."""


class HueAuthError(HueProtocolError):
    """Missing, rejected, or unauthorized Hue application key."""


@dataclass(frozen=True, slots=True)
class HueDiscoveryInfo:
    """Bridge discovered from ``_hue._tcp.local.`` mDNS."""

    host: str
    port: int = DEFAULT_PORT
    bridge_id: str = ""
    model_id: str = ""
    mac: str = ""
    name: str = ""
    use_ssl: bool = True


def kelvin_to_mirek(k: int) -> int:
    """Convert color temperature in Kelvin to clamped Hue mirek (153..500)."""
    val = int(k)
    if val <= 0:
        return MAX_MIREK
    return max(MIN_MIREK, min(MAX_MIREK, round(1_000_000 / val)))


def mirek_to_kelvin(m: int) -> int:
    """Convert Hue mirek value to color temperature in Kelvin."""
    val = max(1, int(m))
    return round(1_000_000 / val)


def _srgb_to_linear(channel_255: int) -> float:
    c = max(0, min(255, channel_255)) / 255.0
    return ((c + 0.055) / 1.055) ** 2.4 if c > 0.04045 else c / 12.92


def _linear_to_srgb(c: float) -> int:
    clamped = max(0.0, min(1.0, c))
    gamma = 12.92 * clamped if clamped <= 0.0031308 else 1.055 * (clamped ** (1.0 / 2.4)) - 0.055
    return max(0, min(255, round(gamma * 255.0)))


def rgb_to_xy(rgb: int) -> tuple[float, float]:
    """Convert 24-bit sRGB integer ``0xRRGGBB`` to CIE 1931 ``(x, y)`` chromaticity."""
    val = int(rgb) & 0xFFFFFF
    r_i = (val >> 16) & 0xFF
    g_i = (val >> 8) & 0xFF
    b_i = val & 0xFF
    if r_i == 0 and g_i == 0 and b_i == 0:
        return _D65_WHITE_XY

    r = _srgb_to_linear(r_i)
    g = _srgb_to_linear(g_i)
    b = _srgb_to_linear(b_i)

    x_cap = r * 0.4124564 + g * 0.3575761 + b * 0.1804375
    y_cap = r * 0.2126729 + g * 0.7151522 + b * 0.0721750
    z_cap = r * 0.0193339 + g * 0.1191920 + b * 0.9503041

    total = x_cap + y_cap + z_cap
    if total <= 0.0:
        return _D65_WHITE_XY
    x = max(0.0, min(1.0, x_cap / total))
    y = max(0.0, min(1.0, y_cap / total))
    return (round(x, 4), round(y, 4))


def xy_to_rgb(x: float, y: float, bri_pct: float = 100.0) -> int:
    """Convert CIE 1931 ``(x, y)`` and brightness percentage ``0..100`` to ``0xRRGGBB``."""
    bri = max(0.0, min(100.0, float(bri_pct))) / 100.0
    xf = float(x)
    yf = float(y)
    if bri <= 0.0 or yf <= 0.0:
        return 0

    zf = 1.0 - xf - yf
    x_cap = xf / yf
    y_cap = 1.0
    z_cap = zf / yf

    r = max(0.0, x_cap * 3.2404542 - y_cap * 1.5371385 - z_cap * 0.4985314)
    g = max(0.0, -x_cap * 0.9692660 + y_cap * 1.8760108 + z_cap * 0.0415560)
    b = max(0.0, x_cap * 0.0556434 - y_cap * 0.2040259 + z_cap * 1.0572252)

    peak = max(r, g, b)
    if peak > 0.0:
        scale = bri / peak
        r *= scale
        g *= scale
        b *= scale

    return (_linear_to_srgb(r) << 16) | (_linear_to_srgb(g) << 8) | _linear_to_srgb(b)


def _encode_dns_name(name: str) -> bytes:
    parts = [p.encode("utf-8") for p in name.strip(".").split(".") if p]
    return b"".join(bytes([len(p)]) + p for p in parts) + b"\x00"


def _build_mdns_ptr_query(service_type: str = SERVICE_TYPE) -> bytes:
    return struct.pack("!HHHHHH", 0, 0, 1, 0, 0, 0) + _encode_dns_name(service_type) + struct.pack("!HH", 12, 1)


def _decode_dns_name(pkt: bytes, offset: int) -> tuple[str, int]:
    labels: list[str] = []
    orig_next = -1
    cur = offset
    seen_jumps = 0
    pkt_len = len(pkt)
    while cur < pkt_len:
        ln = pkt[cur]
        if ln == 0:
            cur += 1
            break
        if (ln & 0xC0) == 0xC0:
            if cur + 1 >= pkt_len:
                raise ValueError("truncated DNS pointer")
            ptr = ((ln & 0x3F) << 8) | pkt[cur + 1]
            if orig_next < 0:
                orig_next = cur + 2
            seen_jumps += 1
            if seen_jumps > 20 or ptr >= pkt_len:
                raise ValueError("DNS pointer loop")
            cur = ptr
            continue
        cur += 1
        if cur + ln > pkt_len:
            raise ValueError("truncated DNS label")
        labels.append(pkt[cur : cur + ln].decode("utf-8", errors="replace"))
        cur += ln
    return (f"{'.'.join(labels)}." if labels else ""), (orig_next if orig_next >= 0 else cur)


def _mac_from_bridge_id(bridge_id: str) -> str:
    clean = bridge_id.strip().lower()
    if len(clean) == 16 and clean[6:10] == "fffe":
        return norm_mac_colon(clean[:6] + clean[10:])
    if len(clean) == 12:
        return norm_mac_colon(clean)
    return ""


def parse_mdns_hue_packet(pkt: bytes, sender_ip: str = "") -> list[HueDiscoveryInfo]:
    """Parse one mDNS response packet and return any ``_hue._tcp.local.`` bridge records."""
    if len(pkt) < 12:
        return []
    _, flags, qdcount, ancount, nscount, arcount = struct.unpack("!HHHHHH", pkt[:12])
    if (flags & 0x8000) == 0:
        return []

    off = 12
    try:
        for _ in range(qdcount):
            _, off = _decode_dns_name(pkt, off)
            off += 4
            if off > len(pkt):
                return []

        srv_by_inst: dict[str, tuple[str, int]] = {}
        txt_by_inst: dict[str, dict[str, str]] = {}
        ptr_insts: list[str] = []
        a_by_host: dict[str, str] = {}

        for _ in range(ancount + nscount + arcount):
            if off >= len(pkt):
                break
            rname, off = _decode_dns_name(pkt, off)
            if off + 10 > len(pkt):
                break
            rtype, _rclass, _ttl, rdlen = struct.unpack("!HHIH", pkt[off : off + 10])
            off += 10
            rend = off + rdlen
            if rend > len(pkt):
                break

            low_name = rname.lower()
            if rtype == 12 and low_name == SERVICE_TYPE.lower():
                target, _ = _decode_dns_name(pkt, off)
                if target not in ptr_insts:
                    ptr_insts.append(target)
            elif rtype == 33 and rdlen >= 6:
                _prio, _w, port = struct.unpack("!HHH", pkt[off : off + 6])
                target_host, _ = _decode_dns_name(pkt, off + 6)
                srv_by_inst[low_name] = (target_host, int(port))
            elif rtype == 16:
                pos = off
                kv: dict[str, str] = {}
                while pos < rend:
                    tlen = pkt[pos]
                    pos += 1
                    item = pkt[pos : min(pos + tlen, rend)].decode("utf-8", errors="replace")
                    pos += tlen
                    if "=" in item:
                        k, v = item.split("=", 1)
                        kv[k.strip().lower()] = v.strip()
                txt_by_inst[low_name] = kv
            elif rtype == 1 and rdlen == 4:
                a_by_host[low_name] = socket.inet_ntoa(pkt[off:rend])
            off = rend
    except Exception:
        return []

    svc_low = SERVICE_TYPE.lower()
    cand_insts = [i.lower() for i in ptr_insts if svc_low in i.lower()]
    if not cand_insts:
        cand_insts = [k for k in set(srv_by_inst) | set(txt_by_inst) if svc_low in k]

    out: list[HueDiscoveryInfo] = []
    for inst in cand_insts:
        txt = txt_by_inst.get(inst, {})
        srv_host, srv_port = srv_by_inst.get(inst, ("", 0))
        ip = a_by_host.get(srv_host.lower(), "") if srv_host else ""
        if not ip and a_by_host:
            ip = next(iter(a_by_host.values()))
        if not ip:
            ip = sender_ip
        if not ip:
            continue
        port = srv_port or DEFAULT_PORT
        bridge_id = txt.get("bridgeid") or txt.get("id") or ""
        model_id = txt.get("modelid") or ""
        mac = norm_mac_colon(txt.get("mac", "")) or _mac_from_bridge_id(bridge_id)
        inst_label = inst.split("._hue._tcp", 1)[0].strip()
        name = txt.get("name") or (inst_label.title() if inst_label else "") or f"Philips Hue ({ip})"
        out.append(
            HueDiscoveryInfo(
                host=ip,
                port=port,
                bridge_id=bridge_id,
                model_id=model_id,
                mac=mac,
                name=name,
                use_ssl=port != DEFAULT_HTTP_PORT,
            )
        )
    return out


async def async_discover_hue(
    timeout: float = 1.5,
    *,
    create_datagram_endpoint: Callable[..., Any] | None = None,
) -> list[HueDiscoveryInfo]:
    """Browse-only UDP mDNS PTR query for ``_hue._tcp.local.`` bridges."""
    found: dict[str, HueDiscoveryInfo] = {}
    loop = asyncio.get_running_loop()
    endpoint_factory = create_datagram_endpoint or loop.create_datagram_endpoint

    class _MdnsProto(asyncio.DatagramProtocol):
        def datagram_received(self, data: bytes, addr: tuple[Any, ...]) -> None:
            sender = str(addr[0]) if addr else ""
            for rec in parse_mdns_hue_packet(data, sender_ip=sender):
                key = rec.bridge_id or rec.mac or rec.host
                found[key] = rec

    transport = None
    try:
        transport, _ = await endpoint_factory(
            _MdnsProto,
            local_addr=("0.0.0.0", 0),
            allow_broadcast=True,
        )
        pkt = _build_mdns_ptr_query(SERVICE_TYPE)
        for tgt in [MDNS_ADDR, *ipv4_broadcast_addrs()]:
            with contextlib.suppress(OSError):
                transport.sendto(pkt, (tgt, MDNS_PORT))
        await asyncio.sleep(max(0.05, float(timeout)))
    except OSError:
        return []
    finally:
        if transport is not None:
            transport.close()
    return sorted(found.values(), key=lambda x: (x.host, x.bridge_id))
