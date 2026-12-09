"""Yeelight Wi-Fi local LAN SSDP discovery and TCP JSON-RPC wire protocol."""
from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from unihome.platforms._lan_common import build_discovery_targets, norm_mac_compact

DEFAULT_PORT = 55443
SSDP_ADDR = "239.255.255.250"
SSDP_PORT = 1982

SSDP_MSEARCH_PAYLOAD = (
    "M-SEARCH * HTTP/1.1\r\n"
    f"HOST: {SSDP_ADDR}:{SSDP_PORT}\r\n"
    'MAN: "ssdp:discover"\r\n'
    "ST: wifi_bulb\r\n"
    "\r\n"
).encode("ascii")

DEFAULT_PROPS: tuple[str, ...] = (
    "power",
    "bright",
    "ct",
    "rgb",
    "hue",
    "sat",
    "color_mode",
    "name",
)


class YeelightProtocolError(ValueError):
    """Malformed, rejected, or unexpected Yeelight LAN payload."""


@dataclass(frozen=True, slots=True)
class YeelightDiscoveryInfo:
    """One Yeelight Wi-Fi bulb discovered via SSDP ``wifi_bulb``."""

    host: str
    port: int = DEFAULT_PORT
    device_id: str = ""
    model: str = ""
    fw_ver: str = ""
    name: str = ""
    mac: str = ""
    support: tuple[str, ...] = ()
    power: str = ""
    bright: int | None = None
    color_mode: int | None = None
    ct: int | None = None
    rgb: int | None = None
    location: str = ""
    raw: dict[str, str] = field(default_factory=dict)


def _opt_int(raw: str | None) -> int | None:
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _parse_location(location: str) -> tuple[str, int | None]:
    loc = location.strip()
    if not loc:
        return "", None
    parsed = urlsplit(loc)
    if parsed.scheme.lower() != "yeelight":
        return "", None
    host = parsed.hostname or ""
    try:
        port = parsed.port
    except ValueError:
        port = None
    return host, port


def parse_ssdp_response(raw: bytes | str, sender_ip: str = "") -> YeelightDiscoveryInfo | None:
    """Parse an SSDP ``M-SEARCH`` reply or ``NOTIFY`` datagram into :class:`YeelightDiscoveryInfo`."""
    text = (
        raw.decode("utf-8", errors="replace")
        if isinstance(raw, (bytes, bytearray, memoryview))
        else str(raw)
    )
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return None

    first_upper = lines[0].upper()
    if first_upper.startswith("M-SEARCH "):
        return None

    headers: dict[str, str] = {}
    for line in lines[1:]:
        key, sep, val = line.partition(":")
        if sep:
            headers[key.strip().lower()] = val.strip()

    location = headers.get("location", "")
    loc_host, loc_port = _parse_location(location)
    st_or_nt = (headers.get("st") or headers.get("nt") or "").strip().lower()
    if not loc_host and st_or_nt != "wifi_bulb" and not location.lower().startswith("yeelight://"):
        return None

    host = loc_host or sender_ip.strip()
    if not host:
        return None
    port = loc_port or DEFAULT_PORT

    raw_support = headers.get("support", "")
    support = tuple(tok for tok in raw_support.split() if tok)
    mac = norm_mac_compact(headers["mac"]) if headers.get("mac") else ""

    return YeelightDiscoveryInfo(
        host=host,
        port=port,
        device_id=headers.get("id", "").strip(),
        model=headers.get("model", "").strip(),
        fw_ver=headers.get("fw_ver", "").strip(),
        name=headers.get("name", "").strip(),
        mac=mac,
        support=support,
        power=headers.get("power", "").strip().lower(),
        bright=_opt_int(headers.get("bright")),
        color_mode=_opt_int(headers.get("color_mode")),
        ct=_opt_int(headers.get("ct")),
        rgb=_opt_int(headers.get("rgb")),
        location=location,
        raw=headers,
    )


class _SsdpDiscoveryProtocol(asyncio.DatagramProtocol):
    """Collect incoming SSDP UDP responses."""

    def __init__(self) -> None:
        self.transport: asyncio.DatagramTransport | None = None
        self.replies: list[tuple[bytes, tuple[str, int]]] = []

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self.replies.append((data, addr))


async def async_discover_yeelight(
    hosts: Iterable[str] = (),
    timeout: float = 1.5,
    *,
    create_datagram_endpoint: Callable[..., Any] | None = None,
) -> list[YeelightDiscoveryInfo]:
    """Discover Yeelight bulbs via SSDP ``ST: wifi_bulb`` multicast and target addresses."""
    targets = build_discovery_targets(hosts)
    if SSDP_ADDR not in targets:
        targets.insert(0, SSDP_ADDR)

    endpoint_fn = create_datagram_endpoint or asyncio.get_running_loop().create_datagram_endpoint
    transport, proto = await endpoint_fn(
        _SsdpDiscoveryProtocol,
        local_addr=("0.0.0.0", 0),
        allow_broadcast=True,
    )
    try:
        for target in targets:
            with contextlib.suppress(OSError):
                transport.sendto(SSDP_MSEARCH_PAYLOAD, (target, SSDP_PORT))
        await asyncio.sleep(max(0.05, float(timeout)))
    finally:
        transport.close()

    found: dict[str, YeelightDiscoveryInfo] = {}
    for data, addr in proto.replies:
        sender = addr[0] if addr else ""
        info = parse_ssdp_response(data, sender_ip=sender)
        if info is None:
            continue
        key = info.device_id or f"{info.host}:{info.port}"
        found[key] = info
    return sorted(
        found.values(),
        key=lambda info: (info.host, info.port, info.device_id, info.mac),
    )


def encode_command(cmd_id: int, method: str, params: Sequence[Any] = ()) -> bytes:
    """Serialize one Yeelight TCP JSON-RPC request terminated by CRLF."""
    payload = {"id": int(cmd_id), "method": method, "params": list(params)}
    return json.dumps(payload, separators=(",", ":")).encode("utf-8") + b"\r\n"


def parse_json_line(line: bytes | str) -> dict[str, Any]:
    """Decode one CRLF-delimited JSON-RPC frame into a dict."""
    text = (
        line.decode("utf-8", errors="replace")
        if isinstance(line, (bytes, bytearray, memoryview))
        else str(line)
    ).strip()
    if not text:
        raise YeelightProtocolError("empty Yeelight JSON line")
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as exc:
        raise YeelightProtocolError(f"invalid Yeelight JSON frame: {exc}") from exc
    if not isinstance(obj, dict):
        raise YeelightProtocolError("Yeelight JSON frame must be an object")
    return obj
