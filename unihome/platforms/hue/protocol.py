"""Philips Hue local LAN protocol: mDNS discovery and CIE XY / mirek color math."""
from __future__ import annotations

import math
import struct
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from unihome.platforms._lan_common import (
    MDNS_ADDR as MDNS_ADDR,
    MDNS_PORT as MDNS_PORT,
    mdns_browse_ptr,
    norm_mac_colon,
    parse_mdns_service_packet,
)

DEFAULT_PORT = 443
DEFAULT_HTTP_PORT = 80
SERVICE_TYPE = "_hue._tcp.local."

MIN_MIREK = 153
MAX_MIREK = 500
_D65_WHITE_XY = (0.3127, 0.3290)
_SRGB_TO_LINEAR: tuple[float, ...] = tuple(
    ((i / 255.0 + 0.055) / 1.055) ** 2.4 if (i / 255.0) > 0.04045 else (i / 255.0) / 12.92
    for i in range(256)
)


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
    if isinstance(k, bool):
        raise ValueError(f"invalid Kelvin temperature: {k!r}")
    fk = float(k)
    if not math.isfinite(fk):
        raise ValueError(f"invalid Kelvin temperature: {k!r}")
    val = round(fk)
    if val <= 0:
        return MAX_MIREK
    return max(MIN_MIREK, min(MAX_MIREK, round(1_000_000 / val)))


def mirek_to_kelvin(m: int) -> int:
    """Convert Hue mirek value to color temperature in Kelvin."""
    if isinstance(m, bool):
        raise ValueError(f"invalid mirek value: {m!r}")
    fm = float(m)
    if not math.isfinite(fm):
        raise ValueError(f"invalid mirek value: {m!r}")
    val = max(1, round(fm))
    return round(1_000_000 / val)


def _linear_to_srgb(c: float) -> int:
    clamped = max(0.0, min(1.0, c))
    gamma = 12.92 * clamped if clamped <= 0.0031308 else 1.055 * (clamped ** (1.0 / 2.4)) - 0.055
    return max(0, min(255, round(gamma * 255.0)))


def rgb_to_xy(rgb: int) -> tuple[float, float]:
    """Convert 24-bit sRGB integer ``0xRRGGBB`` to CIE 1931 ``(x, y)`` chromaticity."""
    if isinstance(rgb, bool):
        raise ValueError(f"invalid RGB integer: {rgb!r}")
    val = int(rgb) & 0xFFFFFF
    r_i = (val >> 16) & 0xFF
    g_i = (val >> 8) & 0xFF
    b_i = val & 0xFF
    if r_i == 0 and g_i == 0 and b_i == 0:
        return _D65_WHITE_XY

    r = _SRGB_TO_LINEAR[r_i]
    g = _SRGB_TO_LINEAR[g_i]
    b = _SRGB_TO_LINEAR[b_i]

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
    bf = float(bri_pct)
    xf = float(x)
    yf = float(y)
    if not (math.isfinite(bf) and math.isfinite(xf) and math.isfinite(yf)):
        return 0
    bri = max(0.0, min(100.0, bf)) / 100.0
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


def _mac_from_bridge_id(bridge_id: str) -> str:
    clean = bridge_id.strip().lower()
    if len(clean) == 16 and clean[6:10] == "fffe":
        return norm_mac_colon(clean[:6] + clean[10:])
    if len(clean) == 12:
        return norm_mac_colon(clean)
    return ""


def parse_mdns_hue_packet(pkt: bytes, sender_ip: str = "") -> list[HueDiscoveryInfo]:
    """Parse one mDNS response packet and return any ``_hue._tcp.local.`` bridge records."""
    if len(pkt) < 12 or (struct.unpack_from("!H", pkt, 2)[0] & 0x8000) == 0:
        return []
    try:
        instance, port, raw_txt, host_ip = parse_mdns_service_packet(
            pkt, SERVICE_TYPE, sender_ip=sender_ip, default_port=DEFAULT_PORT
        )
    except Exception:
        return []
    if (not instance and not raw_txt) or not host_ip:
        return []

    txt = {k.lower(): v for k, v in raw_txt.items()} if raw_txt else {}
    bridge_id = txt.get("bridgeid") or txt.get("id") or ""
    model_id = txt.get("modelid") or ""
    mac = norm_mac_colon(txt.get("mac", "")) or _mac_from_bridge_id(bridge_id)
    inst_label = instance.lower().split("._hue._tcp", 1)[0].strip()
    name = txt.get("name") or (inst_label.title() if inst_label else "") or f"Philips Hue ({host_ip})"
    return [
        HueDiscoveryInfo(
            host=host_ip,
            port=port or DEFAULT_PORT,
            bridge_id=bridge_id,
            model_id=model_id,
            mac=mac,
            name=name,
            use_ssl=(port or DEFAULT_PORT) != DEFAULT_HTTP_PORT,
        )
    ]


async def async_discover_hue(
    timeout: float = 1.5,
    *,
    create_datagram_endpoint: Callable[..., Any] | None = None,
) -> list[HueDiscoveryInfo]:
    """Browse-only UDP mDNS PTR query for ``_hue._tcp.local.`` bridges."""
    return await mdns_browse_ptr(
        SERVICE_TYPE,
        timeout,
        parse_packet=lambda data, sender: parse_mdns_hue_packet(data, sender_ip=sender),
        key_fn=lambda rec: rec.bridge_id or rec.mac or rec.host,
        sort_key=lambda x: (x.host, x.bridge_id),
        create_datagram_endpoint=create_datagram_endpoint,
    )
