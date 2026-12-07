"""Gree Wi-Fi LAN JSON/UDP protocol framing, discovery, sub-units, and column helpers."""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from unihome.platforms._lan_common import norm_mac_compact

from .cipher import GreeCipher, create_cipher

DEFAULT_PORT = 7000

CORE_COLS: tuple[str, ...] = (
    "Pow",
    "Mod",
    "SetTem",
    "WdSpd",
    "TemSen",
    "TemUn",
    "TemRec",
)

EXT_COLS: tuple[str, ...] = (
    "StTem",
    "SetDeciTem",
    "InTem",
    "SwUpDn",
    "SwingLfRig",
    "Quiet",
    "Tur",
    "SvSt",
    "Lig",
    "Blo",
    "Health",
)

ALL_PROBE_COLS: tuple[str, ...] = (*CORE_COLS, *EXT_COLS)

PROBE_MINI_BATCHES: tuple[tuple[str, ...], ...] = (
    ("Pow", "Mod", "SetTem", "WdSpd", "TemSen"),
    ("TemUn", "TemRec", "StTem", "SetDeciTem", "InTem"),
    ("SwUpDn", "SwingLfRig", "Quiet", "Tur"),
    ("SvSt", "Lig", "Blo", "Health"),
)

SUB_GATEWAY_MIDS: frozenset[str] = frozenset({"6000", "6400", "80300", "80901"})


def _safe_int(value: Any, default: int = 0) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _norm_wire_mac(raw: Any) -> str:
    comp = norm_mac_compact(raw).lower()
    return comp


@dataclass(slots=True)
class GreeDeviceDiscovery:
    """Parsed device announcement from a Gree ``scan`` reply."""

    host: str
    port: int
    mac: str
    cid: str = ""
    name: str = ""
    brand: str = ""
    model: str = ""
    mid: str = ""
    ver: str = ""
    sub_cnt: int = 0
    cipher_ver: int = 1

    @property
    def is_sub_gateway(self) -> bool:
        return self.sub_cnt > 0 or self.mid in SUB_GATEWAY_MIDS


@dataclass(slots=True)
class GreeSubDevice:
    """Child indoor unit reported by a multi-split / VRF Gree gateway."""

    mac: str
    parent_mac: str
    name: str = ""
    model: str = ""
    mid: str = ""
    ver: str = ""


def build_scan_packet() -> bytes:
    """Return plaintext ``{"t":"scan"}`` discovery datagram."""
    return b'{"t":"scan"}'


def wrap_pack(
    inner: Mapping[str, Any],
    cipher: GreeCipher,
    *,
    tcid: str,
    i: int = 0,
    cid: str = "app",
) -> bytes:
    """Encrypt *inner* and wrap it in a Gree outer ``t="pack"`` JSON datagram."""
    pack_b64, tag_b64 = cipher.encrypt(inner)
    outer: dict[str, Any] = {
        "cid": cid,
        "i": i,
        "t": "pack",
        "uid": 0,
        "tcid": tcid,
        "pack": pack_b64,
    }
    if tag_b64 is not None:
        outer["tag"] = tag_b64
    return json.dumps(outer, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def build_bind_packet(mac: str, cipher: GreeCipher) -> bytes:
    """Build encrypted ``bind`` request datagram."""
    norm = _norm_wire_mac(mac)
    return wrap_pack({"mac": norm, "t": "bind", "uid": 0}, cipher, tcid=norm, i=1)


def build_status_packet(
    target_mac: str,
    cols: Sequence[str],
    cipher: GreeCipher,
    *,
    parent_mac: str | None = None,
) -> bytes:
    """Build encrypted ``status`` poll datagram for a standalone unit or sub-unit."""
    target = _norm_wire_mac(target_mac)
    tcid = _norm_wire_mac(parent_mac) if parent_mac else target
    return wrap_pack({"cols": list(cols), "mac": target, "t": "status"}, cipher, tcid=tcid, i=0)


def build_cmd_packet(
    opts: Sequence[str],
    vals: Sequence[int],
    cipher: GreeCipher,
    *,
    target_mac: str,
    sub_mac: str | None = None,
) -> bytes:
    """Build encrypted ``cmd`` write datagram (including ``sub`` for sub-units)."""
    tcid = _norm_wire_mac(target_mac)
    inner: dict[str, Any] = {
        "opt": list(opts),
        "p": [int(v) for v in vals],
        "t": "cmd",
    }
    if sub_mac:
        inner["sub"] = _norm_wire_mac(sub_mac)
    return wrap_pack(inner, cipher, tcid=tcid, i=0)


def build_subdev_packet(parent_mac: str, offset: int, cipher: GreeCipher) -> bytes:
    """Build encrypted ``subDev`` query datagram for paginated child discovery."""
    parent = _norm_wire_mac(parent_mac)
    return wrap_pack({"t": "subDev", "mac": parent, "i": int(offset)}, cipher, tcid=parent, i=0)


def unpack_packet(
    raw: bytes | str,
    cipher: GreeCipher | None = None,
) -> tuple[dict[str, Any], dict[str, Any], int]:
    """Decode an outer Gree UDP packet and decrypt its inner ``pack`` JSON.

    Replies where inner ``pack["mac"]`` differs from outer ``cid`` are kept intact so
    gateways and sub-units never lose responses.
    """
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
    outer = json.loads(text)
    if not isinstance(outer, dict):
        raise ValueError(f"Gree outer packet must be a JSON object, got {type(outer).__name__}")
    pack_b64 = outer.get("pack")
    if not isinstance(pack_b64, str) or not pack_b64:
        raise ValueError("Gree outer packet missing 'pack' field")
    tag = outer.get("tag")
    cipher_ver = 2 if isinstance(tag, str) and tag else 1
    active_cipher = cipher if cipher is not None else create_cipher(cipher_ver)
    inner = active_cipher.decrypt(pack_b64, tag=tag if isinstance(tag, str) else None)
    return outer, inner, cipher_ver


def parse_scan_response(
    raw: bytes | str,
    *,
    host: str = "",
    port: int = DEFAULT_PORT,
) -> GreeDeviceDiscovery:
    """Parse a decrypted ``t="dev"`` discovery reply."""
    outer, inner, cipher_ver = unpack_packet(raw, cipher=None)
    if inner.get("t") != "dev":
        raise ValueError(f"expected 'dev' scan reply, got {inner.get('t')!r}")
    mac = _norm_wire_mac(inner.get("mac") or inner.get("cid") or outer.get("cid") or "")
    if not mac:
        raise ValueError("Gree 'dev' reply missing mac/cid")
    cid = str(inner.get("cid") or outer.get("cid") or mac)
    return GreeDeviceDiscovery(
        host=host,
        port=int(port),
        mac=mac,
        cid=cid,
        name=str(inner.get("name") or ""),
        brand=str(inner.get("brand") or ""),
        model=str(inner.get("model") or ""),
        mid=str(inner.get("mid") or ""),
        ver=str(inner.get("ver") or ""),
        sub_cnt=max(0, _safe_int(inner.get("subCnt"), 0)),
        cipher_ver=cipher_ver,
    )


def parse_bind_response(inner: Mapping[str, Any]) -> tuple[str, str]:
    """Parse ``{"t": "bindok", "mac": ..., "key": ..., "r": 200}``."""
    if inner.get("t") != "bindok":
        raise ValueError(f"expected 'bindok' reply, got {inner.get('t')!r}")
    if "r" in inner and _safe_int(inner.get("r"), 200) != 200:
        raise ValueError(f"Gree bind rejected with r={inner.get('r')!r}")
    key = str(inner.get("key") or "")
    if not key:
        raise ValueError("Gree 'bindok' reply missing session key")
    mac = _norm_wire_mac(inner.get("mac") or "")
    return mac, key


def parse_status_response(inner: Mapping[str, Any]) -> dict[str, Any]:
    """Extract column -> value mapping from ``dat`` or ``res`` replies."""
    msg_type = inner.get("t")
    if msg_type == "dat":
        cols = inner.get("cols")
        vals = inner.get("dat")
    elif msg_type == "res":
        if "r" in inner and _safe_int(inner.get("r"), 200) != 200:
            raise ValueError(f"Gree command rejected with r={inner.get('r')!r}")
        cols = inner.get("opt") or inner.get("cols")
        vals = inner.get("val") if "val" in inner else (inner.get("p") or inner.get("dat"))
    else:
        raise ValueError(f"unexpected Gree status/cmd reply type {msg_type!r}")
    if not isinstance(cols, Sequence) or isinstance(cols, (str, bytes)):
        return {}
    if not isinstance(vals, Sequence) or isinstance(vals, (str, bytes)):
        return {}
    return {str(col): val for col, val in zip(cols, vals)}


def valid_status_columns(raw_status: Mapping[str, Any]) -> dict[str, Any]:
    """Return columns that yielded a non-empty, non-None answer."""
    return {
        str(col): val
        for col, val in raw_status.items()
        if val is not None and val != ""
    }


def parse_subdev_response(
    inner: Mapping[str, Any],
    *,
    parent_mac: str,
) -> tuple[int, list[GreeSubDevice]]:
    """Parse ``subDev`` / ``subList`` response into child devices."""
    parent = _norm_wire_mac(parent_mac)
    total = max(0, _safe_int(inner.get("c"), 0))
    raw_list = inner.get("list")
    if not isinstance(raw_list, Sequence) or isinstance(raw_list, (str, bytes)):
        return total, []
    devices: list[GreeSubDevice] = []
    for item in raw_list:
        if not isinstance(item, Mapping):
            continue
        sub_mac = _norm_wire_mac(item.get("mac") or item.get("cid") or item.get("sub") or "")
        if not sub_mac:
            continue
        devices.append(
            GreeSubDevice(
                mac=sub_mac,
                parent_mac=parent,
                name=str(item.get("name") or ""),
                model=str(item.get("model") or ""),
                mid=str(item.get("mid") or ""),
                ver=str(item.get("ver") or ""),
            )
        )
    return total, devices


def decode_temsen(
    raw: Any,
    learned_offset: int | None = None,
) -> tuple[float | None, int | None]:
    """Decode ``TemSen`` with automatic ``+40`` vs ``0`` offset detection.

    Returns ``(decoded_celsius_or_none, updated_learned_offset)``.
    """
    if raw is None or isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None, learned_offset
    val = float(raw)
    if val > 45.0:
        return round(val - 40.0, 1), 40
    if learned_offset == 40:
        if val == 0.0:
            return None, 40
        if -20.0 <= val <= 45.0:
            return round(val - 40.0, 1), 40
        return None, 40
    if -20.0 <= val <= 45.0 and val != 0.0:
        return round(val, 1), 0
    return None, learned_offset
