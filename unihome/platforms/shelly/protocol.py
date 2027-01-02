"""Shelly local LAN protocol: mDNS discovery, Gen1/Gen2/Gen3 info parsing, and Digest auth."""

from __future__ import annotations

from collections.abc import Callable, Mapping
import contextlib
from dataclasses import dataclass
import hashlib
import re
import secrets
from typing import Any

from unihome.platforms._lan_common import (
    MDNS_ADDR as MDNS_ADDR,
    MDNS_PORT as MDNS_PORT,
    mdns_browse_ptr,
    norm_mac_colon,
    norm_mac_compact,
    opt_int,
    parse_mdns_response_service,
)

DEFAULT_PORT = 80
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
        parsed_gen = opt_int(raw_gen, allow_bool=False)
        if parsed_gen is None:
            raise ShellyProtocolError(f"invalid Shelly gen field: {raw_gen!r}")
        gen = parsed_gen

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

    raw_outputs = doc.get("num_outputs")
    if raw_outputs is None or raw_outputs == "":
        num_outputs = 1
    else:
        parsed_outputs = opt_int(raw_outputs, allow_bool=False)
        if parsed_outputs is None:
            raise ShellyProtocolError(f"invalid Shelly num_outputs field: {raw_outputs!r}")
        num_outputs = parsed_outputs or 1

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
        "num_outputs": num_outputs,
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
    ha1: str | None = None,
) -> str:
    """Build an RFC 7616 ``Authorization: Digest ...`` header (defaulting to SHA-256)."""
    realm = str(challenge.get("realm") or "")
    nonce = str(challenge.get("nonce") or "")
    if not realm or not nonce:
        raise ShellyAuthError("Digest challenge missing realm or nonce")

    alg_raw = str(challenge.get("algorithm") or "SHA-256").strip()
    alg_upper = alg_raw.upper()
    hash_fn = hashlib.md5 if alg_upper == "MD5" else hashlib.sha256

    ha1_val = ha1 or hash_fn(f"{username}:{realm}:{password}".encode()).hexdigest()
    ha2 = hash_fn(f"{method.upper()}:{uri}".encode()).hexdigest()

    qop_tokens = [tok.strip().lower() for tok in str(challenge.get("qop") or "").split(",") if tok.strip()]
    qop = "auth" if "auth" in qop_tokens else (qop_tokens[0] if qop_tokens else "")
    nc_str = f"{nc:08x}"
    client_nonce = cnonce or secrets.token_hex(8)

    if qop:
        digest = hash_fn(f"{ha1_val}:{nonce}:{nc_str}:{client_nonce}:{qop}:{ha2}".encode()).hexdigest()
    else:
        digest = hash_fn(f"{ha1_val}:{nonce}:{ha2}".encode()).hexdigest()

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


def parse_mdns_shelly_packet(
    data: bytes,
    sender_ip: str = "",
) -> list[ShellyDiscoveryInfo]:
    """Parse one mDNS response packet and return any ``_shelly._tcp`` discovery records."""
    parsed = parse_mdns_response_service(
        data, SERVICE_TYPE, sender_ip=sender_ip, default_port=DEFAULT_PORT
    )
    if parsed is None:
        return []
    instance, port, txt, host_ip = parsed
    raw_inst_name = instance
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
    name = txt.get("name") or device_id or f"Shelly ({host_ip})"
    kind = infer_shelly_kind(model=model, app=app, profile=txt.get("profile", ""))

    return [
        ShellyDiscoveryInfo(
            host=host_ip,
            port=port or DEFAULT_PORT,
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
    ]


async def async_discover_shelly(
    timeout: float = 1.5,
    *,
    create_datagram_endpoint: Callable[..., Any] | None = None,
) -> list[ShellyDiscoveryInfo]:
    """Browse-only UDP mDNS query for ``_shelly._tcp.local.``."""
    return await mdns_browse_ptr(
        SERVICE_TYPE,
        timeout,
        parse_packet=lambda data, sender: parse_mdns_shelly_packet(data, sender_ip=sender),
        key_fn=lambda rec: rec.device_id or rec.mac or rec.host,
        sort_key=lambda x: (x.host, x.device_id),
        create_datagram_endpoint=create_datagram_endpoint,
    )
