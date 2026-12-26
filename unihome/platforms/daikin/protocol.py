"""Daikin BRP069 / BRP072 / BRP072C / Airbase LAN wire protocol and HTTP/1.1 framing."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote, urlencode

UDP_DISCOVERY_PORT = 30050
UDP_DISCOVERY_PAYLOAD = b"DAIKIN_UDP/common/basic_info"

DEFAULT_HTTP_PORT = 80
DEFAULT_HTTPS_PORT = 443

VARIANT_BRP069 = "brp069"
VARIANT_AIRBASE = "airbase"
VARIANT_BRP072C = "brp072c"

PATH_REGISTER_TERMINAL = "/common/register_terminal"

# Daikin firmware rejects partial /aircon/set_control_info queries; every write must carry all six keys.
CONTROL_FIELDS: tuple[str, ...] = ("pow", "mode", "stemp", "shum", "f_rate", "f_dir")
_CONTROL_FIELD_SET = frozenset(CONTROL_FIELDS)

MIN_ONECTA_LOCAL_API_VERSION = (2, 8)

_NUMERIC_SENTINELS = frozenset({"", "-", "--", "M", "AUTO"})
_DEFAULT_AIRBASE_STATE: dict[str, str] = {
    "pow": "0",
    "mode": "3",
    "stemp": "24",
    "shum": "0",
    "f_rate": "0",
    "f_dir": "0",
}
_DEFAULT_BRP069_STATE: dict[str, str] = {
    "pow": "0",
    "mode": "0",
    "stemp": "24.0",
    "shum": "0",
    "f_rate": "A",
    "f_dir": "0",
}


class DaikinProtocolError(ValueError):
    """Malformed, rejected, or unexpected Daikin LAN response."""


@dataclass(frozen=True, slots=True)
class DaikinEndpoints:
    """Endpoint path set for one Daikin adapter family."""

    basic_info: str
    control_info: str
    sensor_info: str
    set_control_info: str


BRP069_ENDPOINTS = DaikinEndpoints(
    basic_info="/common/basic_info",
    control_info="/aircon/get_control_info",
    sensor_info="/aircon/get_sensor_info",
    set_control_info="/aircon/set_control_info",
)

AIRBASE_ENDPOINTS = DaikinEndpoints(
    basic_info="/skyfi/common/basic_info",
    control_info="/skyfi/aircon/get_control_info",
    sensor_info="/skyfi/aircon/get_sensor_info",
    set_control_info="/skyfi/aircon/set_control_info",
)


def endpoint_paths(variant: str = VARIANT_BRP069) -> DaikinEndpoints:
    """Return HTTP paths for *variant* (Airbase uses ``/skyfi/...``)."""
    if variant == VARIANT_AIRBASE:
        return AIRBASE_ENDPOINTS
    return BRP069_ENDPOINTS


_NATIVE_DAIKIN_PARSE = getattr(
    __import__("unihome.core.native", fromlist=["get_native_core"]).get_native_core(),
    "daikin_parse_response",
    None,
)


def parse_daikin_response(body: str | bytes, *, strict: bool = True) -> dict[str, str]:
    """Parse a Daikin ``key=value,key2=val2`` response payload.

    ``name`` and ``grp_name`` are percent-decoded as UTF-8.
    """
    if _NATIVE_DAIKIN_PARSE is not None:
        raw_bytes = (
            body
            if isinstance(body, (bytes, bytearray, memoryview))
            else str(body).encode("utf-8")
        )
        try:
            return _NATIVE_DAIKIN_PARSE(raw_bytes, bool(strict))
        except ValueError as exc:
            raise DaikinProtocolError(str(exc)) from exc
    text = (
        body.decode("utf-8", errors="replace")
        if isinstance(body, (bytes, bytearray, memoryview))
        else str(body)
    ).strip()
    if not text:
        if strict:
            raise DaikinProtocolError("empty Daikin response")
        return {}

    parsed: dict[str, str] = {}
    for item in text.split(","):
        if not item:
            continue
        key, sep, val = item.partition("=")
        if not sep:
            if strict:
                raise DaikinProtocolError(f"malformed Daikin field: {item!r}")
            continue
        k = key.strip()
        v = val.strip()
        if k in ("name", "grp_name"):
            v = unquote(v, encoding="utf-8", errors="replace")
        parsed[k] = v

    if strict:
        ret = parsed.get("ret")
        if ret is None:
            raise DaikinProtocolError("missing ret status in Daikin response")
        if ret != "OK":
            raise DaikinProtocolError(f"Daikin adapter returned ret={ret!r}")
    return parsed


def parse_firmware_version(ver: str | None) -> tuple[int, int] | None:
    """Parse an adapter version string such as ``2_8_0`` into ``(2, 8)``."""
    if not ver:
        return None
    parts = str(ver).strip().split("_")
    if len(parts) < 2:
        return None
    try:
        return int(parts[0]), int(parts[1])
    except ValueError:
        return None


def is_onecta_unsupported(basic_info: Mapping[str, str]) -> bool:
    """Return True for Onecta (``protocol=DGC``) adapters below firmware 2.8 without local API."""
    if basic_info.get("protocol") != "DGC":
        return False
    ver = parse_firmware_version(basic_info.get("ver"))
    return ver is not None and ver < MIN_ONECTA_LOCAL_API_VERSION


def _needs_numeric_stemp(mode_wire: str, variant: str) -> bool:
    if variant == VARIANT_AIRBASE:
        return mode_wire in ("1", "2", "3")
    return mode_wire in ("0", "1", "3", "4", "7")


def build_set_control_params(
    last_state: Mapping[str, str] | None,
    updates: Mapping[str, Any],
    *,
    variant: str = VARIANT_BRP069,
) -> dict[str, str]:
    """Merge *updates* over *last_state* preserving all six required sibling fields."""
    defaults = _DEFAULT_AIRBASE_STATE if variant == VARIANT_AIRBASE else _DEFAULT_BRP069_STATE
    merged: dict[str, str] = {}
    state = last_state or {}
    for field in CONTROL_FIELDS:
        upd = updates.get(field)
        if upd is not None:
            merged[field] = str(upd)
            continue
        raw = state.get(field)
        if raw is not None and str(raw) != "":
            merged[field] = str(raw)
        else:
            merged[field] = defaults[field]

    if (
        "stemp" not in updates
        and merged["stemp"] in _NUMERIC_SENTINELS
        and _needs_numeric_stemp(merged["mode"], variant)
    ):
        fallback = state.get("b_stemp") or state.get("dt1") or defaults["stemp"]
        merged["stemp"] = defaults["stemp"] if fallback in _NUMERIC_SENTINELS else str(fallback)
    return merged


def encode_set_control_path(params: Mapping[str, str], *, variant: str = VARIANT_BRP069) -> str:
    """Build the full ``set_control_info`` request path and query string."""
    ordered = [(field, str(params[field])) for field in CONTROL_FIELDS if field in params]
    for k, v in params.items():
        if k not in _CONTROL_FIELD_SET:
            ordered.append((k, str(v)))
    return f"{endpoint_paths(variant).set_control_info}?{urlencode(ordered)}"


def build_http_get_request(
    host: str,
    path: str,
    *,
    port: int = DEFAULT_HTTP_PORT,
    headers: Mapping[str, str] | None = None,
) -> bytes:
    clean_host = host.strip().strip("[]")
    if ":" in clean_host:
        clean_host = f"[{clean_host}]"
    host_hdr = clean_host if port in (DEFAULT_HTTP_PORT, DEFAULT_HTTPS_PORT) else f"{clean_host}:{port}"
    lines = [
        f"GET {path} HTTP/1.1",
        f"Host: {host_hdr}",
        "Connection: close",
        "Accept: */*",
        "User-Agent: unihome-daikin/1",
    ]
    if headers:
        for k, v in headers.items():
            if k and v is not None:
                lines.append(f"{k}: {v}")
    lines.append("")
    lines.append("")
    return "\r\n".join(lines).encode("ascii")


_MAX_HTTP_BODY_BYTES = 16 * 1024 * 1024


def _decode_chunked(raw: bytes, *, max_body_bytes: int = _MAX_HTTP_BODY_BYTES) -> bytes:
    out = bytearray()
    pos = 0
    total = len(raw)
    while pos < total:
        line_end = raw.find(b"\r\n", pos)
        if line_end < 0:
            raise DaikinProtocolError("incomplete chunked HTTP body")
        size_token = raw[pos:line_end].split(b";", 1)[0].strip()
        if not size_token or size_token.startswith((b"+", b"-")):
            raise DaikinProtocolError(f"invalid HTTP chunk size {size_token!r}")
        try:
            size = int(size_token, 16)
        except ValueError as exc:
            raise DaikinProtocolError(f"invalid HTTP chunk size {size_token!r}") from exc
        if size < 0:
            raise DaikinProtocolError(f"invalid negative HTTP chunk size {size_token!r}")
        if len(out) + size > max_body_bytes:
            raise DaikinProtocolError("chunked HTTP body exceeds maximum size")
        pos = line_end + 2
        if size == 0:
            break
        if pos + size > total:
            raise DaikinProtocolError("truncated HTTP chunk")
        out.extend(raw[pos : pos + size])
        pos += size + 2
    return bytes(out)


async def _read_bounded_body(
    reader: asyncio.StreamReader,
    rest: bytes,
    *,
    max_body_bytes: int = _MAX_HTTP_BODY_BYTES,
) -> bytes:
    if len(rest) > max_body_bytes:
        raise DaikinProtocolError("HTTP response body exceeds maximum size")
    buf = bytearray(rest)
    while True:
        remaining = max_body_bytes + 1 - len(buf)
        chunk = await reader.read(min(65536, remaining))
        if not chunk:
            break
        buf.extend(chunk)
        if len(buf) > max_body_bytes:
            raise DaikinProtocolError("HTTP response body exceeds maximum size")
    return bytes(buf)


async def read_http_response(
    reader: asyncio.StreamReader,
    *,
    max_header_bytes: int = 65536,
) -> tuple[int, dict[str, str], bytes]:
    """Read one HTTP/1.x response from *reader*, returning ``(status, headers, body)``."""
    buf = bytearray()
    sep_idx = -1
    sep_len = 4
    while len(buf) < max_header_bytes:
        chunk = await reader.read(min(4096, max_header_bytes - len(buf)))
        if not chunk:
            break
        buf.extend(chunk)
        sep_idx = buf.find(b"\r\n\r\n")
        if sep_idx >= 0:
            sep_len = 4
            break
        alt_idx = buf.find(b"\n\n")
        if alt_idx >= 0:
            sep_idx = alt_idx
            sep_len = 2
            break
    if sep_idx < 0:
        raise DaikinProtocolError("incomplete HTTP response headers")

    header_bytes = bytes(buf[:sep_idx])
    rest = bytes(buf[sep_idx + sep_len :])
    lines = header_bytes.decode("iso-8859-1", errors="replace").splitlines()
    if not lines:
        raise DaikinProtocolError("missing HTTP status line")

    parts = lines[0].split(" ", 2)
    if len(parts) < 2 or not parts[0].upper().startswith("HTTP/"):
        raise DaikinProtocolError(f"invalid HTTP status line: {lines[0]!r}")
    try:
        status = int(parts[1])
    except ValueError as exc:
        raise DaikinProtocolError(f"invalid HTTP status code: {parts[1]!r}") from exc

    headers: dict[str, str] = {}
    for line in lines[1:]:
        k, sep, v = line.partition(":")
        if sep:
            headers[k.strip().lower()] = v.strip()

    te = headers.get("transfer-encoding", "").lower()
    if "chunked" in te:
        raw_body = await _read_bounded_body(reader, rest, max_body_bytes=_MAX_HTTP_BODY_BYTES)
        body = _decode_chunked(raw_body, max_body_bytes=_MAX_HTTP_BODY_BYTES)
    elif "content-length" in headers:
        try:
            length = int(headers["content-length"])
        except ValueError as exc:
            raise DaikinProtocolError(
                f"invalid Content-Length: {headers['content-length']!r}"
            ) from exc
        if length < 0:
            raise DaikinProtocolError("negative Content-Length")
        if length > _MAX_HTTP_BODY_BYTES:
            raise DaikinProtocolError("HTTP response body exceeds maximum size")
        if len(rest) >= length:
            body = rest[:length]
        else:
            needed = length - len(rest)
            try:
                more = await reader.readexactly(needed)
            except asyncio.IncompleteReadError as exc:
                raise DaikinProtocolError(
                    f"incomplete HTTP response body (expected {length} bytes, got {len(rest) + len(exc.partial)})"
                ) from exc
            body = rest + more
    else:
        body = await _read_bounded_body(reader, rest, max_body_bytes=_MAX_HTTP_BODY_BYTES)
    return status, headers, body
