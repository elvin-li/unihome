"""Shelly local LAN protocol: mDNS discovery, Gen1/Gen2/Gen3 info parsing, and Digest auth."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
import contextlib
from dataclasses import dataclass
import hashlib
import re
import secrets
import socket
import struct
from typing import Any

from unihome.platforms._lan_common import ipv4_broadcast_addrs, norm_mac_colon, norm_mac_compact

DEFAULT_PORT = 80
MDNS_ADDR = "224.0.0.251"
MDNS_PORT = 5353
SERVICE_TYPE = "_shelly._tcp.local."

_LIGHT_HINTS = ("bulb", "dimmer", "rgbw", "duo", "vintage", "light", "shblb", "shdm", "shcb", "shvin")
_LIGHT_PROFILES = frozenset({"light", "rgb", "rgbw", "cct", "color", "white"})
_DIGEST_PARAM_RE = re.compile(r'([A-Za-z0-9_-]+)\s*=\s*(?:"([^"]*)"|([^,\s]+))')


class ShellyProtocolError(Exception):
    """Protocol, framing, or payload parse error for Shelly LAN devices."""


class ShellyAuthError(ShellyProtocolError):
    """HTTP Basic or SHA-256 Digest authentication failure."""


@dataclass(slots=True)
class ShellyDiscoveryInfo:
    """Shelly device discovered from ``_shelly._tcp.local.`` mDNS."""

    host: str
    port: int = DEFAULT_PORT
    device_id: str = ""
    mac: str = ""
    model: str = ""
    app: str = ""
    name: str = ""
    gen: int = 0
    fw_id: str = ""
    auth_en: bool = False
    kind: str = "plug"


def infer_shelly_kind(
    *,
    model: str = "",
    app: str = "",
    profile: str = "",
    status: Mapping[str, Any] | None = None,
) -> str:
    """Return ``'light'`` for Shelly bulbs/dimmers/RGBW controllers, else ``'plug'``."""
    if isinstance(status, Mapping):
        if any(k in status for k in ("light:0", "rgb:0", "rgbw:0", "cct:0")) or status.get("lights"):
            return "light"
        if any(k in status for k in ("switch:0", "pm1:0")) or status.get("relays"):
            return "plug"
    if profile and profile.strip().lower() in _LIGHT_PROFILES:
        return "light"
    combined = f"{model} {app}".lower()
    if any(tok in combined for tok in _LIGHT_HINTS):
        return "light"
    return "plug"


def parse_shelly_info(doc: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize Gen2/Gen3 ``/rpc/Shelly.GetDeviceInfo`` or Gen1 ``/shelly`` payload."""
    if not isinstance(doc, Mapping):
        raise ShellyProtocolError("Shelly info payload must be a JSON object")

    raw_gen = doc.get("gen")
    gen = 0
    if raw_gen is not None:
        try:
            gen = int(raw_gen)
        except (TypeError, ValueError) as exc:
            raise ShellyProtocolError(f"invalid Shelly gen field: {raw_gen!r}") from exc

    if gen >= 2:
        device_id = str(doc.get("id") or "").strip()
        mac = norm_mac_colon(doc.get("mac"))
        app = str(doc.get("app") or "").strip()
        model = str(doc.get("model") or app).strip()
        name = str(doc.get("name") or device_id or app or model).strip()
        fw_id = str(doc.get("fw_id") or doc.get("ver") or "").strip()
        auth_en = bool(doc.get("auth_en"))
        profile = str(doc.get("profile") or "").strip().lower()
    else:
        if not any(k in doc for k in ("type", "mac", "auth", "id")):
            raise ShellyProtocolError("unrecognized Shelly info payload")
        gen = gen if gen > 0 else 1
        raw_type = str(doc.get("type") or doc.get("model") or "").strip()
        mac = norm_mac_colon(doc.get("mac"))
        compact_mac = norm_mac_compact(doc.get("mac")).lower()
        fallback_id = (
            f"{raw_type.lower()}-{compact_mac}"
            if raw_type and compact_mac
            else (compact_mac or raw_type)
        )
        device_id = str(doc.get("id") or fallback_id).strip()
        model = raw_type
        app = str(doc.get("app") or raw_type).strip()
        name = str(doc.get("name") or device_id or raw_type).strip()
        fw_id = str(doc.get("fw") or doc.get("fw_id") or "").strip()
        auth_en = bool(doc.get("auth"))
        profile = str(doc.get("mode") or "").strip().lower()

    kind = infer_shelly_kind(model=model, app=app, profile=profile)
    return {
        "gen": gen,
        "is_gen2": gen >= 2,
        "device_id": device_id,
        "mac": mac,
        "model": model,
        "app": app,
        "name": name,
        "fw_id": fw_id,
        "auth_en": auth_en,
        "profile": profile,
        "kind": kind,
        "num_outputs": int(doc.get("num_outputs") or 1),
    }


def parse_digest_challenge(header: str) -> dict[str, str]:
    """Parse an HTTP ``WWW-Authenticate: Digest ...`` challenge header."""
    raw = str(header or "").strip()
    if not raw.lower().startswith("digest "):
        return {}
    params: dict[str, str] = {}
    for match in _DIGEST_PARAM_RE.finditer(raw[7:]):
        key = match.group(1).lower()
        val = match.group(2) if match.group(2) is not None else match.group(3)
        params[key] = val
    return params


def build_digest_auth_header(
    *,
    username: str,
    password: str,
    method: str,
    uri: str,
    challenge: Mapping[str, str],
    nc: int = 1,
    cnonce: str | None = None,
) -> str:
    """Build an RFC 7616 ``Authorization: Digest ...`` header (defaulting to SHA-256)."""
    realm = str(challenge.get("realm") or "")
    nonce = str(challenge.get("nonce") or "")
    if not realm or not nonce:
        raise ShellyAuthError("Digest challenge missing realm or nonce")

    alg_raw = str(challenge.get("algorithm") or "SHA-256").strip()
    alg_upper = alg_raw.upper()
    hash_fn = hashlib.md5 if alg_upper == "MD5" else hashlib.sha256

    ha1 = hash_fn(f"{username}:{realm}:{password}".encode()).hexdigest()
    ha2 = hash_fn(f"{method.upper()}:{uri}".encode()).hexdigest()

    qop_tokens = [tok.strip().lower() for tok in str(challenge.get("qop") or "").split(",") if tok.strip()]
    qop = "auth" if "auth" in qop_tokens else (qop_tokens[0] if qop_tokens else "")
    nc_str = f"{nc:08x}"
    client_nonce = cnonce or secrets.token_hex(8)

    if qop:
        digest = hash_fn(f"{ha1}:{nonce}:{nc_str}:{client_nonce}:{qop}:{ha2}".encode()).hexdigest()
    else:
        digest = hash_fn(f"{ha1}:{nonce}:{ha2}".encode()).hexdigest()

    parts = [
        f'username="{username}"',
        f'realm="{realm}"',
        f'nonce="{nonce}"',
        f'uri="{uri}"',
        f"algorithm={alg_raw}",
    ]
    if qop:
        parts.extend((f"qop={qop}", f"nc={nc_str}", f'cnonce="{client_nonce}"'))
    parts.append(f'response="{digest}"')
    if challenge.get("opaque"):
        parts.append(f'opaque="{challenge["opaque"]}"')
    return "Digest " + ", ".join(parts)


# ------------------------------------------------------------------ mDNS DNS-SD discovery


def _encode_dns_name(name: str) -> bytes:
    parts = [p.encode("utf-8") for p in name.strip(".").split(".") if p]
    return b"".join(bytes([len(p)]) + p for p in parts) + b"\x00"


def _build_mdns_ptr_query(service_type: str = SERVICE_TYPE) -> bytes:
    return (
        struct.pack("!HHHHHH", 0, 0, 1, 0, 0, 0)
        + _encode_dns_name(service_type)
        + struct.pack("!HH", 12, 1)
    )


def _decode_dns_name(pkt: bytes, offset: int) -> tuple[str, int]:
    labels: list[str] = []
    orig_next = -1
    cur = offset
    seen_jumps = 0
    while cur < len(pkt):
        ln = pkt[cur]
        if ln == 0:
            cur += 1
            break
        if (ln & 0xC0) == 0xC0:
            if cur + 1 >= len(pkt):
                raise ValueError("truncated DNS pointer")
            ptr = ((ln & 0x3F) << 8) | pkt[cur + 1]
            if orig_next < 0:
                orig_next = cur + 2
            seen_jumps += 1
            if seen_jumps > 20 or ptr >= len(pkt):
                raise ValueError("DNS pointer loop")
            cur = ptr
            continue
        cur += 1
        if cur + ln > len(pkt):
            raise ValueError("truncated DNS label")
        labels.append(pkt[cur : cur + ln].decode("utf-8", errors="replace"))
        cur += ln
    return ".".join(labels) + ("." if labels else ""), (orig_next if orig_next >= 0 else cur)


def parse_mdns_shelly_packet(
    data: bytes,
    sender_ip: str = "",
) -> list[ShellyDiscoveryInfo]:
    """Parse one mDNS response packet and return any ``_shelly._tcp`` discovery records."""
    if len(data) < 12:
        return []
    _, flags, qdcount, ancount, nscount, arcount = struct.unpack("!HHHHHH", data[:12])
    if (flags & 0x8000) == 0:
        return []

    svc_low = SERVICE_TYPE.lower()
    off = 12
    try:
        for _ in range(qdcount):
            _, off = _decode_dns_name(data, off)
            off += 4
            if off > len(data):
                return []

        srv_by_inst: dict[str, tuple[str, int]] = {}
        txt_by_inst: dict[str, dict[str, str]] = {}
        ptr_insts: list[str] = []
        inst_display: dict[str, str] = {}
        a_by_host: dict[str, str] = {}

        for _ in range(ancount + nscount + arcount):
            if off >= len(data):
                break
            rname, off = _decode_dns_name(data, off)
            if off + 10 > len(data):
                break
            rtype, _rclass, _ttl, rdlen = struct.unpack("!HHIH", data[off : off + 10])
            off += 10
            rend = off + rdlen
            if rend > len(data):
                break

            low_name = rname.lower()
            if rtype == 12 and low_name == svc_low:  # PTR
                target, _ = _decode_dns_name(data, off)
                if target not in ptr_insts:
                    ptr_insts.append(target)
                inst_display.setdefault(target.lower(), target)
            elif rtype == 33:  # SRV
                if rdlen >= 6:
                    _prio, _w, port = struct.unpack("!HHH", data[off : off + 6])
                    target_host, _ = _decode_dns_name(data, off + 6)
                    srv_by_inst[low_name] = (target_host, int(port))
                    inst_display.setdefault(low_name, rname)
            elif rtype == 16:  # TXT
                pos = off
                kv: dict[str, str] = {}
                while pos < rend:
                    tlen = data[pos]
                    pos += 1
                    item = data[pos : min(pos + tlen, rend)].decode("utf-8", errors="replace")
                    pos += tlen
                    if "=" in item:
                        k, v = item.split("=", 1)
                        kv[k.strip().lower()] = v.strip()
                txt_by_inst[low_name] = kv
                inst_display.setdefault(low_name, rname)
            elif rtype == 1 and rdlen == 4:  # A
                a_by_host[low_name] = socket.inet_ntoa(data[off:rend])
            off = rend
    except Exception:
        return []

    cand_insts = [i.lower() for i in ptr_insts if svc_low in i.lower()]
    if not cand_insts:
        cand_insts = [k for k in set(srv_by_inst) | set(txt_by_inst) if svc_low in k]

    out: list[ShellyDiscoveryInfo] = []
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

        raw_inst_name = inst_display.get(inst, inst)
        inst_prefix = raw_inst_name.split(f".{SERVICE_TYPE}", 1)[0]
        if inst_prefix.lower() == raw_inst_name.lower():
            inst_prefix = raw_inst_name.split(".", 1)[0]

        gen = 0
        if "gen" in txt:
            with contextlib.suppress(ValueError):
                gen = int(txt["gen"])
        if gen == 0 and ("fw_id" in txt or "type" in txt):
            gen = 1

        device_id = txt.get("id") or inst_prefix
        app = txt.get("app") or txt.get("type") or ""
        model = txt.get("model") or app
        mac = norm_mac_colon(txt.get("mac", ""))
        fw_id = txt.get("ver") or txt.get("fw_id") or ""
        auth_en = txt.get("auth", txt.get("auth_en", "")).lower() in ("1", "true", "yes")
        name = txt.get("name") or device_id or f"Shelly ({ip})"
        kind = infer_shelly_kind(model=model, app=app, profile=txt.get("profile", ""))

        out.append(
            ShellyDiscoveryInfo(
                host=ip,
                port=srv_port or DEFAULT_PORT,
                device_id=device_id,
                mac=mac,
                model=model,
                app=app,
                name=name,
                gen=gen,
                fw_id=fw_id,
                auth_en=auth_en,
                kind=kind,
            )
        )
    return out


async def async_discover_shelly(
    timeout: float = 1.5,
    *,
    create_datagram_endpoint: Callable[..., Any] | None = None,
) -> list[ShellyDiscoveryInfo]:
    """Browse-only UDP mDNS query for ``_shelly._tcp.local.``."""
    found: dict[str, ShellyDiscoveryInfo] = {}
    loop = asyncio.get_running_loop()
    endpoint_factory = create_datagram_endpoint or loop.create_datagram_endpoint

    class _MdnsProto(asyncio.DatagramProtocol):
        def datagram_received(self, data: bytes, addr: tuple[Any, ...]) -> None:
            sender = str(addr[0]) if addr else ""
            for rec in parse_mdns_shelly_packet(data, sender_ip=sender):
                key = rec.device_id or rec.mac or rec.host
                found[key] = rec

    transport = None
    try:
        transport, _ = await endpoint_factory(
            _MdnsProto,
            local_addr=("0.0.0.0", 0),
            allow_broadcast=True,
        )
        pkt = _build_mdns_ptr_query(SERVICE_TYPE)
        for tgt in (MDNS_ADDR, *ipv4_broadcast_addrs()):
            with contextlib.suppress(OSError):
                transport.sendto(pkt, (tgt, MDNS_PORT))
        await asyncio.sleep(max(0.05, float(timeout)))
    except OSError:
        return []
    finally:
        if transport is not None:
            transport.close()
    return sorted(found.values(), key=lambda x: (x.host, x.device_id))
