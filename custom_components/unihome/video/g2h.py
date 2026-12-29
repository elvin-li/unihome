"""Aqara G2H in-RAM RTSP activator, G2H Pro :8554, and local ONVIF/RTSP discovery."""
from __future__ import annotations



import asyncio
import base64
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor, wait as wait_futures
import contextlib
import gzip
import hashlib
import io
import json
import logging
import math
import re
import socket
import time
from typing import Any
from urllib.parse import quote, unquote, urlsplit

from .._util import (
    format_url_host as _format_url_host,
    iter_device_entries,
    iter_pairs,
    norm_host as _norm_host,
    norm_mac_colon as _norm_mac_colon,
    run_blocking,
)
from ..native import try_native_core as _native_core
from .xiaomi import is_battery_p2p_model
from unihome.core.device_classify import (
    G2H_DEFAULT_MODEL,
    G2H_MODELS,
    G2H_PRO_DEFAULT_MODEL,
    G2H_PRO_MODELS,
)
from unihome.net.engine import safe_close_writer, tcp_probe
_LOG = logging.getLogger(__name__)
_G2H_MODELS = G2H_MODELS
_G2H_PRO_MODELS = G2H_PRO_MODELS
_STRIP_MAC_SUFFIX_RE = re.compile(
    r"\s*[-–—(（]\s*(?:[0-9A-Fa-f]{2}[:\-]){5}[0-9A-Fa-f]{2}\s*[)）]?\s*$"
)
_RAW_G2H_NAME_RE = re.compile(
    r"^(?:camera-hub-g2h(?:pro)?(?:-[0-9a-f]{1,6})?|aqara\s+camera\s+hub\s+g2h(?:\s+pro)?(?:\s+pair)?|aqara\s+g2h(?:\s+pro)?(?:\s*\([0-9a-f]{4}\))?)$",
    re.IGNORECASE,
)
_HEX4_SUFFIX_RE = re.compile(r"g2h(?:\s*pro)?[-_\s(]+([0-9a-f]{4})\b", re.IGNORECASE)
_SLUG_MAC12_RE = re.compile(r"(?:^|_)((?:[0-9a-f]{2}_){5}[0-9a-f]{2}|[0-9a-f]{12})$", re.IGNORECASE)
_LUMI_ID_MAC_RE = re.compile(r"^lumi\d*\.([0-9a-f]{12})$", re.IGNORECASE)
_DIGEST_KV_RE = re.compile(r'(\w+)\s*=\s*(?:"([^"]*)"|([^\s,]+))')
_MD5_HEX_RE = re.compile(r"[0-9a-fA-F]{32}")
def _safe_port(value: Any, default: int = 554) -> int:
    if isinstance(value, bool):
        return default
    with contextlib.suppress(TypeError, ValueError, OverflowError):
        port = int(value or 0)
        if 1 <= port <= 65535:
            return port
    return default
# Verified firmware offsets keyed by /tmp/out/camera.orig MD5.
_G2H_KNOWN_OFFSETS: dict[str, tuple[int, int, str]] = {
    "69a734d79cfc3b10c822878981fba18a": (0x32B7B0, 0x1754E4, "600d0725697d9f89e718e0f14b9405ce"),  # G2H fw 2.2.8
}
_G2H_TASK_BEFORE = b"gpio_task\x00"
_G2H_TASK_MIIO = b"miio_task\x00"
_G2H_TASK_RTSP = b"rtsp_task\x00"
_G2H_TASK_AFTER = b"aiot_task\x00"
_IRLED_ORIG_BODY = b"\x48\x38\xb5\x78\x44"
_IRLED_PATCH_PREFIX = b"\x00\x20\x70\x47\x78\x44"
_IRLED_TAIL_MARKER = b"\x20\x46\x01\x21\xbd\xe8\x38\x40"
_IRLED_TAIL_DELTA = 0x34
_IP_HOST_RE = re.compile(r"(?:\d{1,3}\.){3}\d{1,3}|[A-Za-z0-9.-]+\.local")
_EZVIZ_CH_RE = re.compile(r"^(/Streaming/Channels/\d+)01(\?.*)?$", re.I)
_EZVIZ_LEGACY_RE = re.compile(r"^(/h264/ch\d+/)main(/av_stream.*)$", re.I)
_DAHUA_CH_RE = re.compile(r"^(/cam/realmonitor\?.*?\bsubtype=)0(\b.*)$", re.I)
_ISAPI_CH_NUM_RE = re.compile(r"^/Streaming/Channels/(\d+)01(?:\?.*)?$", re.I)
def infer_rtsp_sub_path(path: str, brand: str = "") -> str:
    """Return paired H.264/lower-bitrate sub-stream RTSP path when known, else empty string."""
    p = str(path or "").strip()
    if not p:
        return ""
    core = _native_core()
    if core is not None:
        return str(core.infer_rtsp_sub_path(p) or "")
    if m := _EZVIZ_CH_RE.match(p):
        return f"{m.group(1)}02{m.group(2) or ''}"
    if m := _EZVIZ_LEGACY_RE.match(p):
        return f"{m.group(1)}sub{m.group(2)}"
    if m := _DAHUA_CH_RE.match(p):
        return f"{m.group(1)}1{m.group(2)}"
    low = p.lower()
    if low == "/stream1":
        return "/stream2"
    if low == "/live/ch0":
        return "/live/ch1"
    return ""
def ezviz_fallback_path(path: str) -> str:
    """Return legacy EZVIZ ``/h264/ch{N}/main/av_stream`` path for ISAPI ``/Streaming/Channels/{N}01``."""
    p = str(path or "").strip()
    if not p:
        return ""
    core = _native_core()
    if core is not None:
        return str(core.ezviz_fallback_path(p) or "")
    m = _ISAPI_CH_NUM_RE.match(p)
    return f"/h264/ch{m.group(1)}/main/av_stream" if m else ""
def slug_source_id(raw: str) -> str:
    """Return a stable lowercase identifier fragment for a video source."""
    return re.sub(r"[^a-z0-9_]+", "_", raw.lower()).strip("_") or "cam"
def find_g2h_patch_offsets(data: bytes) -> dict[str, Any]:
    """Locate and verify task-table and ``irled_proc`` patch offsets inside a G2H ``camera`` ELF."""
    core = _native_core()
    if core is not None:
        return dict(core.g2h_find_patch_offsets(bytes(data)))
    if len(data) < 4096 or data[:4] != b"\x7fELF" or data[4] != 1:
        raise ValueError("not a valid 32-bit ARM ELF G2H camera binary")

    task_off: int | None = None
    task_already_patched = False
    pos = 0
    while True:
        idx = data.find(_G2H_TASK_BEFORE, pos)
        if idx < 0:
            break
        win_start = idx + len(_G2H_TASK_BEFORE)
        win = data[win_start : win_start + 64]
        rel_miio = win.find(_G2H_TASK_MIIO)
        rel_rtsp = win.find(_G2H_TASK_RTSP)
        rel_slot = rel_miio if rel_miio >= 0 else rel_rtsp
        if rel_slot >= 0 and _G2H_TASK_AFTER in win[rel_slot + len(_G2H_TASK_MIIO) :]:
            if task_off is not None:
                raise ValueError("multiple G2H task-table candidates matched")
            task_off = win_start + rel_slot
            task_already_patched = rel_miio < 0
        pos = idx + 1

    if task_off is None:
        raise ValueError("G2H task-table signature (gpio_task -> miio_task -> aiot_task) not found")

    irled_off: int | None = None
    irled_already_patched = False
    pos = 0
    while True:
        idx = data.find(_IRLED_ORIG_BODY, pos)
        if idx < 0:
            break
        if idx >= 1:
            cand = idx - 1
            tail_idx = cand + _IRLED_TAIL_DELTA
            if data[tail_idx : tail_idx + len(_IRLED_TAIL_MARKER)] == _IRLED_TAIL_MARKER:
                if irled_off is not None:
                    raise ValueError("multiple irled_proc candidates matched")
                irled_off = cand
                irled_already_patched = False
        pos = idx + 1

    if irled_off is None:
        pos = 0
        while True:
            idx = data.find(_IRLED_PATCH_PREFIX, pos)
            if idx < 0:
                break
            tail_idx = idx + _IRLED_TAIL_DELTA
            if data[tail_idx : tail_idx + len(_IRLED_TAIL_MARKER)] == _IRLED_TAIL_MARKER:
                if irled_off is not None:
                    raise ValueError("multiple irled_proc candidates matched")
                irled_off = idx
                irled_already_patched = True
            pos = idx + 1

    if irled_off is None:
        raise ValueError("G2H irled_proc signature not found")

    return {
        "md5": hashlib.md5(data).hexdigest(),
        "task_offset": task_off,
        "irled_offset": irled_off,
        "task_patched": task_already_patched,
        "irled_patched": irled_already_patched,
    }
def patch_g2h_camera_binary(data: bytes) -> tuple[bytes, dict[str, Any]]:
    """Patch G2H ``camera`` ELF in memory to enable ``rtsp_task`` alongside HomeKit with no IR blink."""
    core = _native_core()
    if core is not None:
        res = core.g2h_patch_camera_binary(bytes(data))
        meta = {
            "md5": res["original_md5"],
            "patched_md5": res["patched_md5"],
            "task_offset": int(res["task_offset"]),
            "irled_offset": int(res["irled_offset"]),
            "task_patched": bool(res["task_already_patched"]),
            "irled_patched": bool(res["irled_already_patched"]),
        }
        return bytes(res["patched_binary"]), meta
    meta = find_g2h_patch_offsets(data)
    buf = bytearray(data)
    task_off = int(meta["task_offset"])
    irled_off = int(meta["irled_offset"])
    buf[task_off : task_off + 9] = b"rtsp_task"
    buf[irled_off : irled_off + 4] = b"\x00\x20\x70\x47"
    out = bytes(buf)
    meta["patched_md5"] = hashlib.md5(out).hexdigest()
    return out, meta
class _G2HTelnetClient:
    """Minimal asyncio Telnet shell client for rooted Aqara G2H BusyBox."""

    def __init__(self, host: str, port: int = 23, timeout: float = 8.0) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None

    async def __aenter__(self) -> _G2HTelnetClient:
        self._reader, self._writer = await asyncio.wait_for(
            asyncio.open_connection(self.host, self.port),
            timeout=self.timeout,
        )
        return self

    async def __aexit__(self, *_: Any) -> None:
        await safe_close_writer(self._writer)
        self._reader = None
        self._writer = None

    async def _read_until(self, markers: tuple[bytes, ...], *, timeout: float | None = None) -> bytes:
        assert self._reader is not None and self._writer is not None
        buf = bytearray()
        max_mlen = max(len(m) for m in markers)
        deadline = asyncio.get_running_loop().time() + (timeout or self.timeout)
        while True:
            left = deadline - asyncio.get_running_loop().time()
            if left <= 0:
                raise TimeoutError(f"telnet timeout waiting for {markers!r}")
            chunk = await asyncio.wait_for(self._reader.read(4096), timeout=left)
            if not chunk:
                raise ConnectionError("telnet connection closed")
            # Reply WONT/DONT to IAC negotiations inline so BusyBox login proceeds cleanly.
            if b"\xff" in chunk:
                cleaned = bytearray()
                i = 0
                n = len(chunk)
                while i < n:
                    b = chunk[i]
                    if b == 0xFF and i + 2 < n:
                        cmd, opt = chunk[i + 1], chunk[i + 2]
                        if cmd in (251, 252):
                            self._writer.write(bytes((255, 254, opt)))
                        elif cmd in (253, 254):
                            self._writer.write(bytes((255, 252, opt)))
                        i += 3
                        continue
                    cleaned.append(b)
                    i += 1
            else:
                cleaned = chunk
            if cleaned:
                prev_len = len(buf)
                buf.extend(cleaned)
                tail_start = max(0, prev_len - max_mlen + 1)
                for m in markers:
                    if buf.find(m, tail_start) >= 0:
                        return bytes(buf)

    async def login(self, user: str = "root", password: str = "") -> None:
        assert self._writer is not None
        banner = await self._read_until((b"login:", b"# ", b"$ "))
        if b"login:" in banner:
            self._writer.write((user or "root").encode() + b"\n")
            await self._writer.drain()
            nxt = await self._read_until((b"Password:", b"# ", b"$ ", b"Login incorrect"))
            if b"Login incorrect" in nxt:
                raise PermissionError("G2H telnet login rejected")
            if b"Password:" in nxt:
                self._writer.write(password.encode() + b"\n")
                await self._writer.drain()
                res = await self._read_until((b"# ", b"$ ", b"Login incorrect"))
                if b"Login incorrect" in res:
                    raise PermissionError("G2H telnet password rejected")
        self._writer.write(b"stty -echo\nprintf '\\n__UH_RDY__\\n'\n")
        await self._writer.drain()
        await self._read_until((b"\n__UH_RDY__\n", b"\n__UH_RDY__\r\n"), timeout=3.0)

    async def run(self, command: str, *, timeout: float = 12.0) -> str:
        assert self._writer is not None
        marker = f"__UH_EOF_{id(self)}_{int(asyncio.get_running_loop().time() * 1000)}__"
        self._writer.write(f"{command}\nprintf '\\n{marker}\\n'\n".encode())
        await self._writer.drain()
        raw = await self._read_until((marker.encode(),), timeout=timeout)
        text = raw.decode("utf-8", errors="ignore")
        idx = text.find(marker)
        if idx >= 0:
            text = text[:idx]
        return text.replace("\r\n", "\n").strip()
async def _read_rtsp_reply(reader: asyncio.StreamReader) -> str:
    buf = bytearray()
    content_len: int | None = None
    header_end = -1
    while len(buf) < 16384:
        chunk = await reader.read(4096)
        if not chunk:
            break
        buf.extend(chunk)
        if header_end < 0:
            header_end = buf.find(b"\r\n\r\n")
            if header_end >= 0:
                hdr_text = bytes(buf[:header_end]).decode("utf-8", errors="ignore")
                for ln in hdr_text.splitlines()[1:]:
                    if ln.lower().startswith("content-length:"):
                        with contextlib.suppress(ValueError):
                            content_len = max(0, int(ln.split(":", 1)[1].strip()))
                        break
                if content_len is None:
                    break
        if header_end >= 0 and content_len is not None and len(buf) >= header_end + 4 + content_len:
            break
    return bytes(buf).decode("utf-8", errors="ignore")
async def _send_rtsp_once(host: str, port: int, raw_req: bytes, timeout: float) -> str:
    writer: asyncio.StreamWriter | None = None
    try:
        async with asyncio.timeout(timeout):
            reader, writer = await asyncio.open_connection(host, port)
            writer.write(raw_req)
            await writer.drain()
            return await _read_rtsp_reply(reader)
    finally:
        await safe_close_writer(writer)
_ORIG_SEND_RTSP_ONCE = _send_rtsp_once
def _build_digest_auth_header(
    *,
    challenge: str,
    method: str,
    uri: str,
    username: str,
    password: str,
) -> str:
    core = _native_core()
    if core is not None:
        hdr = core.rtsp_build_auth_header(
            method,
            uri,
            username,
            password,
            challenge,
            "00000001",
            "unihome01",
        )
        if hdr:
            return str(hdr)
    params = {
        k.lower(): (v1 if v1 is not None and v1 != "" else (v2 or ""))
        for k, v1, v2 in _DIGEST_KV_RE.findall(challenge)
    }
    realm = params.get("realm", "")
    nonce = params.get("nonce", "")
    algo = params.get("algorithm", "MD5").upper()
    qop_opts = [q.strip().lower() for q in params.get("qop", "").split(",") if q.strip()]
    cnonce = "unihome01"
    nc = "00000001"
    ha1 = hashlib.md5(f"{username}:{realm}:{password}".encode()).hexdigest()
    if algo == "MD5-SESS":
        ha1 = hashlib.md5(f"{ha1}:{nonce}:{cnonce}".encode()).hexdigest()
    ha2 = hashlib.md5(f"{method}:{uri}".encode()).hexdigest()
    if "auth" in qop_opts:
        resp_hash = hashlib.md5(f"{ha1}:{nonce}:{nc}:{cnonce}:auth:{ha2}".encode()).hexdigest()
        parts = [
            f'username="{username}"',
            f'realm="{realm}"',
            f'nonce="{nonce}"',
            f'uri="{uri}"',
            f'response="{resp_hash}"',
            "qop=auth",
            f"nc={nc}",
            f'cnonce="{cnonce}"',
        ]
    else:
        resp_hash = hashlib.md5(f"{ha1}:{nonce}:{ha2}".encode()).hexdigest()
        parts = [
            f'username="{username}"',
            f'realm="{realm}"',
            f'nonce="{nonce}"',
            f'uri="{uri}"',
            f'response="{resp_hash}"',
        ]
    if params.get("opaque"):
        parts.append(f'opaque="{params["opaque"]}"')
    return "Digest " + ", ".join(parts)
async def async_probe_rtsp(
    url: str,
    *,
    timeout: float = 2.5,
    method: str = "DESCRIBE",
) -> dict[str, Any]:
    """Send one lightweight async RTSP OPTIONS/DESCRIBE check with RFC 2617 Digest & Basic auth support."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if not host:
        return {"ok": False, "reachable": False, "status": 0, "error": "invalid_url"}
    try:
        port = int(parts.port or 554)
    except ValueError:
        return {"ok": False, "reachable": False, "status": 0, "error": "invalid_url"}
    if not (1 <= port <= 65535):
        return {"ok": False, "reachable": False, "status": 0, "error": "invalid_url"}
    clean_path = parts.path or "/"
    if parts.query:
        clean_path = f"{clean_path}?{parts.query}"
    req_url = f"rtsp://{_format_url_host(host)}:{port}{clean_path}"
    has_creds = parts.username is not None or parts.password is not None
    user = unquote(parts.username) if parts.username is not None else ""
    pw = unquote(parts.password) if parts.password is not None else ""

    def _fmt_req(cseq: int, auth_header: str = "") -> bytes:
        core = _native_core()
        if core is not None:
            extra: list[tuple[str, str]] = []
            if method == "DESCRIBE":
                extra.append(("Accept", "application/sdp"))
            if auth_header:
                extra.append(("Authorization", auth_header))
            return str(core.rtsp_build_request(method, req_url, cseq, extra)).encode()
        hdrs = [f"{method} {req_url} RTSP/1.0", f"CSeq: {cseq}", "User-Agent: UniHome/1.0"]
        if method == "DESCRIBE":
            hdrs.append("Accept: application/sdp")
        if auth_header:
            hdrs.append(f"Authorization: {auth_header}")
        return ("\r\n".join(hdrs) + "\r\n\r\n").encode()

    def _parse_rtsp_reply(raw_text: str) -> tuple[int, str, list[tuple[str, str]], str]:
        lines = raw_text.splitlines()
        first_line = lines[0] if lines else ""
        m = re.match(r"RTSP/\d\.\d\s+(\d{3})\s*(.*)", first_line)
        reason = m.group(2).strip() if m else ""
        core = _native_core()
        if core is not None:
            parsed = core.rtsp_parse_response(raw_text.encode("utf-8", errors="ignore"))
            status_code = int(parsed.get("status_code") or 0)
            headers = [(str(k), str(v)) for k, v in (parsed.get("headers") or ())]
            body = str(parsed.get("body") or "")
            return status_code, reason, headers, body
        if not m:
            return 0, "", [], ""
        head_body = re.split(r"\r?\n\r?\n", raw_text, maxsplit=1)
        head_text = head_body[0]
        body = head_body[1] if len(head_body) == 2 else ""
        headers = []
        for ln in head_text.splitlines()[1:]:
            if not ln.strip():
                break
            if ":" in ln:
                k, v = ln.split(":", 1)
                headers.append((k.strip(), v.strip()))
        return int(m.group(1)), reason, headers, body

    t_start = asyncio.get_running_loop().time()
    use_single_socket = _send_rtsp_once is _ORIG_SEND_RTSP_ONCE
    reader: asyncio.StreamReader | None = None
    writer: asyncio.StreamWriter | None = None
    tcp_connected = False
    host_alive = False
    try:
        try:
            if use_single_socket:
                async with asyncio.timeout(timeout):
                    reader, writer = await asyncio.open_connection(host, port)
                    tcp_connected = True
                    host_alive = True
                    writer.write(_fmt_req(1))
                    await writer.drain()
                    text = await _read_rtsp_reply(reader)
            else:
                text = await _send_rtsp_once(host, port, _fmt_req(1), timeout)
                if text:
                    tcp_connected = True
                    host_alive = True
        except ConnectionRefusedError as err:
            return {
                "ok": False,
                "reachable": False,
                "host_alive": True,
                "status": 0,
                "error": str(err) or type(err).__name__,
            }
        except (OSError, TimeoutError) as err:
            return {
                "ok": False,
                "reachable": tcp_connected,
                "host_alive": host_alive,
                "status": 0,
                "error": str(err) or type(err).__name__,
            }

        status, reason, headers, body = _parse_rtsp_reply(text)
        if status <= 0:
            first_line = text.splitlines()[0] if text else ""
            return {
                "ok": False,
                "reachable": bool(text or tcp_connected),
                "host_alive": bool(text or host_alive),
                "status": 0,
                "error": first_line or "invalid_rtsp_reply",
            }

        if status == 401 and has_creds and (user or pw):
            www_headers = [v for k, v in headers if k.lower() == "www-authenticate"]
            digest_ch = next((h for h in www_headers if h.lower().startswith("digest ")), "")
            basic_ch = next((h for h in www_headers if h.lower().startswith("basic")), "")
            auth_hdr = ""
            if digest_ch:
                auth_hdr = _build_digest_auth_header(
                    challenge=digest_ch,
                    method=method,
                    uri=req_url,
                    username=user,
                    password=pw,
                )
            elif basic_ch or not www_headers:
                tok = base64.b64encode(f"{user}:{pw}".encode()).decode()
                auth_hdr = f"Basic {tok}"
            if auth_hdr:
                rem_timeout = max(0.8, timeout - (asyncio.get_running_loop().time() - t_start))
                req2 = _fmt_req(2, auth_hdr)
                text2 = ""
                if use_single_socket and writer is not None and reader is not None:
                    with contextlib.suppress(OSError, TimeoutError, ConnectionError, EOFError):
                        async with asyncio.timeout(rem_timeout):
                            writer.write(req2)
                            await writer.drain()
                            text2 = await _read_rtsp_reply(reader)
                if not text2:
                    rem_timeout = max(0.8, timeout - (asyncio.get_running_loop().time() - t_start))
                    with contextlib.suppress(OSError, TimeoutError):
                        text2 = await _send_rtsp_once(host, port, req2, rem_timeout)
                if text2:
                    st2, rsn2, hdrs2, body2 = _parse_rtsp_reply(text2)
                    if st2 > 0:
                        text = text2
                        status = st2
                        reason = rsn2
                        headers = hdrs2
                        body = body2

        server_hdr = next((v for k, v in headers if k.lower() == "server"), "")
        core = _native_core()
        if core is not None:
            codecs = list(core.rtsp_extract_sdp_codecs(body or text))
        else:
            codecs = sorted(set(re.findall(r"a=rtpmap:\d+\s+([A-Za-z0-9_-]+)/", body or text)))
        return {
            "ok": status == 200,
            "reachable": True,
            "status": status,
            "reason": reason,
            "codecs": codecs,
            "auth_required": status == 401,
            "server": server_hdr,
        }
    finally:
        if writer is not None:
            await safe_close_writer(writer)
def _octal_printf_payload(raw: bytes) -> str:
    return "".join(f"\\{b:03o}" for b in raw)
def _read_busybox_slice_cmd(path: str, offset: int, count: int, tmp: str) -> str:
    """Return a BusyBox command that base64-encodes ``path[offset : offset + count]`` without ``dd``."""
    return (
        f"tail -c +{int(offset) + 1} {path} > {tmp} && "
        f"truncate -s {int(count)} {tmp} && "
        f"busybox base64 {tmp}; rm -f {tmp}"
    )
def build_g2h_busybox_patch_cmd(
    task_off: int,
    irled_off: int,
    *,
    expected_md5: str = "",
) -> str:
    """Build a ``dd``-free BusyBox RAM patch command for ``/tmp/out/camera`` verified by size/MD5."""
    if int(task_off) < 0 or int(irled_off) < 0:
        raise ValueError("invalid or overlapping G2H binary patch offsets")
    core = _native_core()
    if core is not None:
        return str(core.g2h_build_busybox_patch_cmd(int(task_off), int(irled_off), expected_md5 or None))
    patches = sorted(((int(irled_off), b"\x00\x20\x70\x47"), (int(task_off), b"rtsp_task")), key=lambda x: x[0])
    (o1, b1), (o2, b2) = patches
    if o1 < 0 or o1 + len(b1) > o2:
        raise ValueError("invalid or overlapping G2H binary patch offsets")
    p1 = _octal_printf_payload(b1)
    p2 = _octal_printf_payload(b2)
    if expected_md5 and not _MD5_HEX_RE.fullmatch(expected_md5):
        raise ValueError("expected_md5 must be strictly 32 ASCII hex characters")
    md5_chk = f"[ \"$(md5sum /tmp/out/camera.uh | awk '{{print $1}}')\" = \"{expected_md5}\" ] && " if expected_md5 else ""
    return (
        "rm -f /tmp/out/camera.uh && "
        "cp -p /tmp/out/camera.orig /tmp/out/camera.uh && "
        f"truncate -s {o1} /tmp/out/camera.uh && "
        f"printf '{p1}' >> /tmp/out/camera.uh && "
        f"tail -c +{o1 + len(b1) + 1} /tmp/out/camera.orig >> /tmp/out/camera.uh && "
        f"truncate -s {o2} /tmp/out/camera.uh && "
        f"printf '{p2}' >> /tmp/out/camera.uh && "
        f"tail -c +{o2 + len(b2) + 1} /tmp/out/camera.orig >> /tmp/out/camera.uh && "
        f"{md5_chk}"
        "chmod +x /tmp/out/camera.uh && "
        "mv /tmp/out/camera.uh /tmp/out/camera && "
        "killall -9 camera"
    )
def _analyze_g2h_gz_b64(b64_gz: str) -> tuple[int, int, str]:
    gz_raw = base64.b64decode(b64_gz)
    core = _native_core()
    if core is not None:
        res = core.g2h_patch_camera_gz(gz_raw)
        return int(res["task_offset"]), int(res["irled_offset"]), str(res["patched_md5"])
    max_bin = 8 * 1024 * 1024
    with gzip.GzipFile(fileobj=io.BytesIO(gz_raw)) as gzf:
        raw_bin = gzf.read(max_bin + 1)
    if len(raw_bin) > max_bin:
        raise ValueError("G2H camera binary exceeds 8MB safety limit")
    meta = find_g2h_patch_offsets(raw_bin)
    task_off = int(meta["task_offset"])
    irled_off = int(meta["irled_offset"])
    patches = sorted(
        ((irled_off, b"\x00\x20\x70\x47"), (task_off, b"rtsp_task")),
        key=lambda x: x[0],
    )
    (o1, b1), (o2, b2) = patches
    if o1 < 0 or o1 + len(b1) > o2 or o2 + len(b2) > len(raw_bin):
        raise ValueError("invalid or overlapping G2H binary patch offsets")
    mv = memoryview(raw_bin)
    h = hashlib.md5()
    h.update(mv[:o1])
    h.update(b1)
    h.update(mv[o1 + len(b1) : o2])
    h.update(b2)
    h.update(mv[o2 + len(b2) :])
    return task_off, irled_off, h.hexdigest()
async def async_enable_g2h_ram_rtsp(
    host: str,
    *,
    user: str = "root",
    password: str = "",
    channel: str = "14",
    timeout: float = 25.0,
) -> dict[str, Any]:
    """Activate RTSP (:554) in G2H tmpfs RAM while keeping HomeKit & Aqara Cloud intact and flash untouched."""
    clean_host = _norm_host(host)
    if not clean_host:
        raise ValueError("G2H host is required")
    chan = str(channel or "14").lstrip("/") or "14"
    probe_url = f"rtsp://{_format_url_host(clean_host)}:554/{chan}"

    pre = await async_probe_rtsp(probe_url, timeout=1.0, method="OPTIONS")
    if pre.get("ok"):
        desc = await async_probe_rtsp(probe_url, timeout=1.5, method="DESCRIBE")
        return {
            "ok": True,
            "already_active": True,
            "host": clean_host,
            "rtsp_port": 554,
            "channel": chan,
            "codecs": desc.get("codecs") or [],
            "homekit_intact": True,
            "flash_written": False,
        }

    async with _G2HTelnetClient(clean_host, timeout=min(timeout, 8.0)) as cli:
        await cli.login(user=user, password=password)
        fs_chk = await cli.run("df /tmp/out | tail -n 1; [ -x /tmp/out/camera ] && echo BIN_OK")
        if "tmpfs" not in fs_chk or "BIN_OK" not in fs_chk:
            raise RuntimeError("G2H /tmp/out tmpfs layout check failed; aborting safely")

        await cli.run("[ -f /tmp/out/camera.orig ] || cp -p /tmp/out/camera /tmp/out/camera.orig")
        md5_out = await cli.run("md5sum /tmp/out/camera.orig | awk '{print $1}'")
        orig_md5 = md5_out.splitlines()[-1].strip() if md5_out else ""
        known = _G2H_KNOWN_OFFSETS.get(orig_md5)
        expected_md5 = ""

        verified_known = False
        if known is not None:
            task_off, irled_off, expected_md5 = known
            verify_cmd = (
                f"{_read_busybox_slice_cmd('/tmp/out/camera.orig', task_off - 16, 48, '/tmp/.uh_s1')}; "
                "echo __SEP__; "
                f"{_read_busybox_slice_cmd('/tmp/out/camera.orig', irled_off, 64, '/tmp/.uh_s2')}"
            )
            chunks = (await cli.run(verify_cmd, timeout=8.0)).split("__SEP__")
            if len(chunks) == 2:
                try:
                    w_task = base64.b64decode(re.sub(r"[^A-Za-z0-9+/=]", "", chunks[0]))
                    w_ir = base64.b64decode(re.sub(r"[^A-Za-z0-9+/=]", "", chunks[1]))
                    if (
                        len(w_task) == 48
                        and w_task[16 : 16 + len(_G2H_TASK_MIIO)] == _G2H_TASK_MIIO
                        and _G2H_TASK_BEFORE in w_task[:16]
                        and _G2H_TASK_AFTER in w_task[16 + len(_G2H_TASK_MIIO) :]
                        and len(w_ir) == 64
                        and w_ir[1 : 1 + len(_IRLED_ORIG_BODY)] == _IRLED_ORIG_BODY
                        and w_ir[_IRLED_TAIL_DELTA : _IRLED_TAIL_DELTA + len(_IRLED_TAIL_MARKER)] == _IRLED_TAIL_MARKER
                    ):
                        verified_known = True
                except Exception:
                    verified_known = False

        if not verified_known:
            b64_gz = await cli.run("busybox gzip -c /tmp/out/camera.orig | busybox base64", timeout=40.0)
            task_off, irled_off, expected_md5 = await run_blocking(None, _analyze_g2h_gz_b64, b64_gz)
            if orig_md5:
                _G2H_KNOWN_OFFSETS[orig_md5] = (task_off, irled_off, expected_md5)

        pre_ir = (await cli.run("cat /sys/class/gpio/gpio62/value 2>/dev/null")).strip()
        patch_cmd = build_g2h_busybox_patch_cmd(task_off, irled_off, expected_md5=expected_md5)
        await cli.run(patch_cmd, timeout=15.0)

        # G2H camera -M initializes DSP/HomeKit/sensors over ~5-10s before binding :554.
        rtsp_res: dict[str, Any] = {"ok": False}
        for _ in range(64):
            await asyncio.sleep(0.25)
            rtsp_res = await async_probe_rtsp(probe_url, timeout=1.0, method="OPTIONS")
            if rtsp_res.get("ok"):
                break

        if rtsp_res.get("ok") and pre_ir.endswith("1"):
            await cli.run(
                "echo out > /sys/class/gpio/gpio62/direction 2>/dev/null; "
                "echo 1 > /sys/class/gpio/gpio62/value 2>/dev/null"
            )

        ps_out = await cli.run("ps w | grep -E 'camera -M|ha_master|proxy_server|zigbee_agent' | grep -v grep")

    desc = await async_probe_rtsp(probe_url, timeout=2.0, method="DESCRIBE") if rtsp_res.get("ok") else rtsp_res
    return {
        "ok": bool(rtsp_res.get("ok")),
        "already_active": False,
        "host": clean_host,
        "rtsp_port": 554,
        "channel": chan,
        "orig_md5": orig_md5,
        "codecs": desc.get("codecs") or [],
        "homekit_intact": ("ha_master" in ps_out or "proxy_server" in ps_out) and "camera" in ps_out,
        "flash_written": False,
        "error": "" if rtsp_res.get("ok") else str(rtsp_res.get("error") or "RTSP port 554 did not open"),
    }
async def async_get_g2h_ir_led(
    host: str,
    *,
    user: str = "root",
    password: str = "",
    timeout: float = 4.0,
) -> dict[str, Any]:
    """Read G2H 940nm IR night-vision illuminator GPIO (``gpio62``) & IR-cut (``gpio78``)."""
    clean_host = _norm_host(host)
    if not clean_host:
        raise ValueError("G2H host is required")
    async with _G2HTelnetClient(clean_host, timeout=timeout) as cli:
        await cli.login(user=user, password=password)
        out = await cli.run(
            "echo ir=$(cat /sys/class/gpio/gpio62/value 2>/dev/null) "
            "cut=$(cat /sys/class/gpio/gpio78/value 2>/dev/null)",
            timeout=timeout,
        )
    return {
        "ok": True,
        "host": clean_host,
        "ir_on": "ir=1" in out,
        "night_mode": "cut=1" in out,
    }
async def async_set_g2h_ir_led(
    host: str,
    enabled: bool,
    *,
    user: str = "root",
    password: str = "",
    timeout: float = 4.0,
) -> dict[str, Any]:
    """Toggle G2H 940nm IR night-vision illuminator LEDs (``gpio62``) over Telnet."""
    clean_host = _norm_host(host)
    if not clean_host:
        raise ValueError("G2H host is required")
    val = "1" if enabled else "0"
    async with _G2HTelnetClient(clean_host, timeout=timeout) as cli:
        await cli.login(user=user, password=password)
        out = await cli.run(
            f"[ -d /sys/class/gpio/gpio62 ] || echo 62 > /sys/class/gpio/export 2>/dev/null; "
            f"echo out > /sys/class/gpio/gpio62/direction 2>/dev/null; "
            f"echo {val} > /sys/class/gpio/gpio62/value && "
            f"echo ir=$(cat /sys/class/gpio/gpio62/value 2>/dev/null) "
            f"cut=$(cat /sys/class/gpio/gpio78/value 2>/dev/null)",
            timeout=timeout,
        )
    return {
        "ok": True,
        "host": clean_host,
        "ir_on": "ir=1" in out,
        "night_mode": "cut=1" in out,
    }
async def async_restore_g2h_ram_binary(
    host: str,
    *,
    user: str = "root",
    password: str = "",
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Restore stock /tmp/out/camera.orig in G2H tmpfs RAM without touching flash."""
    clean_host = _norm_host(host)
    if not clean_host:
        raise ValueError("G2H host is required")
    async with _G2HTelnetClient(clean_host, timeout=min(timeout, 8.0)) as cli:
        await cli.login(user=user, password=password)
        out = await cli.run(
            "if [ -f /tmp/out/camera.orig ]; then "
            "cp -p /tmp/out/camera.orig /tmp/out/camera.restore && "
            "chmod +x /tmp/out/camera.restore && "
            "mv /tmp/out/camera.restore /tmp/out/camera && "
            "killall -9 camera && echo RESTORED; "
            "else echo NO_BACKUP; fi",
            timeout=8.0,
        )
        await asyncio.sleep(1.0)
        ps_out = await cli.run("ps w | grep -E 'camera -M|ha_master' | grep -v grep")
    restored = "RESTORED" in out or "NO_BACKUP" in out
    return {
        "ok": restored and "camera" in ps_out,
        "restored": "RESTORED" in out,
        "homekit_intact": "ha_master" in ps_out or "camera" in ps_out,
    }
def build_rtsp_url(
    *,
    host: str,
    port: int,
    path: str,
    username: str = "",
    password: str = "",
    scheme: str = "rtsp",
) -> str:
    """Build an RTSP/ONVIF URL with URL-escaped optional credentials."""
    clean_host = _norm_host(host)
    clean_path = "/" + str(path or "").lstrip("/") if path else ""
    auth = ""
    if username or password:
        auth = f"{quote(str(username), safe='')}:{quote(str(password), safe='')}@"
    return f"{scheme}://{auth}{_format_url_host(clean_host)}:{int(port)}{clean_path}"
async def async_fetch_aqara_pro_rtsp_urls(
    host: str,
    *,
    user: str = "root",
    password: str = "",
    channel: str = "1080p",
    timeout: float = 4.5,
) -> list[str]:
    """Read live per-boot RTSP Digest URLs from a Telnet-enabled G2H Pro / G3 without writing anything."""
    clean_host = _norm_host(host)
    if not clean_host:
        return []
    async with _G2HTelnetClient(clean_host, timeout=min(timeout, 4.5)) as cli:
        await cli.login(user=user, password=password)
        raw = await cli.run(
            "agetprop sys.camera_rtsp_url 2>/dev/null || getprop sys.camera_rtsp_url 2>/dev/null",
            timeout=4.0,
        )
    if not raw:
        return []

    urls: list[str] = []
    parsed: Any = None
    m_json = re.search(r"\{.*\}", raw, re.S)
    if m_json:
        with contextlib.suppress(Exception):
            parsed = json.loads(m_json.group(0))
    cand_map: dict[str, str] = {}
    if isinstance(parsed, Mapping):
        for k, v in parsed.items():
            if isinstance(v, str) and v.startswith("rtsp://"):
                cand_map[str(k).lower()] = v
    else:
        for u in re.findall(r"rtsp://[^\s\"']+", raw):
            seg = urlsplit(u).path.lstrip("/").lower() or "1080p"
            cand_map.setdefault(seg, u)

    def _rewrite(u: str) -> str:
        parts = urlsplit(u)
        path = parts.path or "/1080p"
        if parts.query:
            path = f"{path}?{parts.query}"
        return build_rtsp_url(
            host=clean_host,
            port=int(parts.port or 8554),
            path=path,
            username=parts.username or "",
            password=parts.password or "",
        )

    want_key = str(channel or "1080p").lstrip("/").lower()
    ordered_keys = [want_key, "1080p", "720p", "360p"]
    seen: set[str] = set()
    for k in ordered_keys + list(cand_map):
        if k in cand_map and k not in seen:
            seen.add(k)
            urls.append(_rewrite(cand_map[k]))
    return urls
def _extract_host(val: Any) -> str:
    if not isinstance(val, str):
        return ""
    text = val.strip()
    if "://" in text:
        parsed = urlsplit(text)
        if parsed.hostname:
            return parsed.hostname
    m = _IP_HOST_RE.search(text)
    return m.group(0) if m else ""
def _mac_from_dev(dev: Any) -> str:
    for c_kind, c_val in iter_pairs(getattr(dev, "connections", ())):
        if c_kind == "mac" and c_val:
            return _norm_mac_colon(c_val)
    return ""
def _mac_from_aqara_id(raw_id: str) -> str:
    m = _LUMI_ID_MAC_RE.match(str(raw_id or "").strip())
    if not m:
        return ""
    hex12 = m.group(1).upper()
    return ":".join(hex12[i : i + 2] for i in range(0, 12, 2))
def extract_g2h_hex4(
    row: Mapping[str, Any] | None = None,
    *,
    mac: str = "",
    name: str = "",
    sid: str = "",
) -> str:
    """Return lowercase 4-hex MAC tail from MAC, Aqara G2H name suffix, or source ID."""
    norm_mac = _norm_mac_colon(mac or str((row or {}).get("mac") or ""))
    if norm_mac:
        hex12 = norm_mac.replace(":", "")
        if len(hex12) == 12:
            return hex12[-4:].lower()
    raw_name = name or str((row or {}).get("name") or "")
    if raw_name and (hm := _HEX4_SUFFIX_RE.search(raw_name)):
        return hm.group(1).lower()
    raw_sid = sid or str((row or {}).get("id") or "")
    if raw_sid and (sm := _SLUG_MAC12_RE.search(raw_sid)):
        return sm.group(1).replace("_", "")[-4:].lower()
    return ""
def clean_camera_name(raw: str, *, kind: str = "", mac: str = "", model: str = "") -> str:
    """Return a clean user-facing camera name free of trailing MAC or raw mDNS suffixes."""
    cleaned = _STRIP_MAC_SUFFIX_RE.sub("", str(raw or "").strip()).strip()
    suffix = ""
    norm_mac = _norm_mac_colon(mac)
    if norm_mac:
        suffix = norm_mac.replace(":", "")[-4:].upper()
    if not suffix:
        hm = _HEX4_SUFFIX_RE.search(cleaned)
        if hm:
            suffix = hm.group(1).upper()
    model_low = str(model or "").lower()
    is_pro = kind == "aqara_rtsp" or model_low in _G2H_PRO_MODELS or "g2hpro" in cleaned.lower().replace("-", "").replace(" ", "")
    is_g2h = kind == "g2h_ram" or model_low in _G2H_MODELS or ("g2h" in cleaned.lower() and not is_pro)
    if not cleaned or _RAW_G2H_NAME_RE.match(cleaned):
        if is_pro:
            return f"Aqara G2H Pro ({suffix})" if suffix else "Aqara G2H Pro"
        if is_g2h:
            return f"Aqara G2H ({suffix})" if suffix else "Aqara G2H"
    return cleaned or "Camera"
async def async_probe_host_ports_with_liveness(
    host: str,
    ports: tuple[int, ...] = (23, 554, 8554),
    *,
    timeout: float = 0.45,
) -> tuple[set[int], bool]:
    """Return ``(open_ports, host_alive)`` on *host* (TCP RST proves Wi-Fi IP stack is online)."""
    clean = _norm_host(host)
    if not clean:
        return set(), False
    alive = False
    open_ports: set[int] = set()

    async def _chk(port: int) -> None:
        nonlocal alive
        p = int(port)
        try:
            async with asyncio.timeout(timeout):
                _reader, writer = await asyncio.open_connection(clean, p)
        except ConnectionRefusedError:
            alive = True
            return
        except (OSError, TimeoutError, RuntimeError):
            return
        alive = True
        open_ports.add(p)
        await safe_close_writer(writer)

    await asyncio.gather(*(_chk(p) for p in ports), return_exceptions=True)
    return open_ports, alive
async def async_probe_host_ports(
    host: str,
    ports: tuple[int, ...] = (23, 554, 8554),
    *,
    timeout: float = 0.45,
) -> set[int]:
    """Return subset of *ports* accepting TCP connections on *host*."""
    clean = _norm_host(host)
    if not clean:
        return set()

    async def _chk(port: int) -> int | None:
        p = int(port)
        return p if (await tcp_probe(clean, p, timeout=timeout)) is not None else None

    res = await asyncio.gather(*(_chk(p) for p in ports), return_exceptions=True)
    return {p for p in res if isinstance(p, int) and not isinstance(p, bool)}
_CAMERA_MDNS_TOKENS = (
    "g2h",
    "g3",
    "g5",
    "camera",
    "cam",
    "aqara",
    "ezviz",
    "hikvision",
    "rtsp",
    "cs-c",
    "ds-2cd",
    "znsxj",
    "gwagl",
    "gwag",
    "agl001",
    "gwpagl",
    "ch-h",
    "lumi.camera",
    "chuangmi.camera",
    "isa.camera",
    "mxiang.camera",
)
def _is_likely_camera_mdns(stype: str, name: str, md_raw: str = "", ci_raw: str = "") -> bool:
    if stype in ("_rtsp._tcp.local.", "_ezviz._tcp.local."):
        return True
    if stype == "_hap._tcp.local." and str(ci_raw or "").strip() == "17":
        return True
    md_low = str(md_raw or "").strip().lower()
    if md_low and (md_low in _G2H_MODELS or md_low in _G2H_PRO_MODELS):
        return True
    hay = f"{name} {md_raw}".lower()
    compact = hay.replace("-", "").replace(" ", "")
    return any(tok in hay or tok in compact for tok in _CAMERA_MDNS_TOKENS)
def _decode_mdns_props(info: Any) -> dict[str, str]:
    raw_props = getattr(info, "properties", None) or {}
    return {
        (k.decode("utf-8", "ignore") if isinstance(k, (bytes, bytearray)) else str(k)): (
            v.decode("utf-8", "ignore") if isinstance(v, (bytes, bytearray)) else str(v)
        )
        for k, v in raw_props.items()
        if v is not None
    }
def _mdns_v6_addrs(info: Any) -> list[str]:
    """Return IPv6 addresses of a zeroconf ServiceInfo, global/ULA before link-local."""
    out: list[str] = []
    with contextlib.suppress(Exception):
        from zeroconf import IPVersion

        out = [str(a) for a in info.parsed_scoped_addresses(IPVersion.V6Only) if a]
    if not out:
        out = [
            socket.inet_ntop(socket.AF_INET6, a)
            for a in (getattr(info, "addresses", ()) or ())
            if isinstance(a, (bytes, bytearray)) and len(a) == 16
        ]
    return sorted(out, key=lambda a: a.lower().startswith("fe80"))
def _info_to_mdns_row(stype: str, name: str, info: Any) -> dict[str, Any] | None:
    if info is None:
        return None
    addrs = [socket.inet_ntoa(a) for a in (getattr(info, "addresses", ()) or ()) if len(a) == 4]
    # IPv6-only adverts still prove the device is alive; keep them flagged so callers
    # use them for online evidence only and never write the IPv6 address into saved config.
    v6_addrs = _mdns_v6_addrs(info) if not addrs else []
    if not addrs and not v6_addrs:
        return None
    props = _decode_mdns_props(info)
    row: dict[str, Any] = {
        "service_type": stype,
        "name": name.removesuffix(f".{stype}").rstrip("."),
        "server": str(getattr(info, "server", "") or "").rstrip("."),
        "port": int(getattr(info, "port", 0) or 0),
        "host": addrs[0] if addrs else v6_addrs[0],
        "props": props,
    }
    if not addrs:
        row["ipv6_only"] = True
    return row
def _collect_mdns_sync(zc: Any, service_types: tuple[str, ...], wait_s: float) -> list[dict[str, Any]]:
    import zeroconf as _zc_mod

    ServiceBrowser = _zc_mod.ServiceBrowser
    ServiceInfoCls = getattr(_zc_mod, "ServiceInfo", None)

    found: list[tuple[str, str]] = []

    class _Listener:
        def add_service(self, _zc: Any, stype: str, name: str) -> None:
            found.append((stype, name))

        def update_service(self, _zc: Any, stype: str, name: str) -> None:
            pass

        def remove_service(self, _zc: Any, stype: str, name: str) -> None:
            pass

    listener = _Listener()
    browsers = [ServiceBrowser(zc, st, listener) for st in service_types]
    try:
        time.sleep(wait_s)
    finally:
        for br in browsers:
            with contextlib.suppress(Exception):
                br.cancel()

    unique_found: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for stype, name in found:
        if (stype, name) not in seen:
            seen.add((stype, name))
            unique_found.append((stype, name))

    rows: list[dict[str, Any]] = []
    uncached: list[tuple[str, str]] = []
    has_cache = ServiceInfoCls is not None and getattr(zc, "cache", None) is not None
    for stype, name in unique_found:
        if has_cache:
            cached_info = None
            with contextlib.suppress(Exception):
                cand_info = ServiceInfoCls(stype, name)
                if cand_info.load_from_cache(zc):
                    cached_info = cand_info
            if cached_info is not None:
                props = _decode_mdns_props(cached_info)
                md_raw = str(props.get("md") or props.get("model") or "").strip()
                ci_raw = str(props.get("ci") or "").strip()
                if stype in ("_hap._tcp.local.", "_aqara-setup._tcp.local.") and (md_raw or ci_raw) and not _is_likely_camera_mdns(stype, name, md_raw, ci_raw):
                    continue
                row = _info_to_mdns_row(stype, name, cached_info)
                if row is not None:
                    rows.append(row)
                    continue
        uncached.append((stype, name))

    if uncached:
        uncached.sort(key=lambda item: 0 if _is_likely_camera_mdns(item[0], item[1]) else 1)
        uncached = uncached[:24]
        _ws = float(wait_s)
        deadline = time.monotonic() + (min(2.0, max(0.8, _ws)) if math.isfinite(_ws) else 0.8)
        executor = ThreadPoolExecutor(max_workers=min(6, len(uncached)))
        try:
            futs = {
                executor.submit(zc.get_service_info, stype, name, timeout=250): (stype, name)
                for stype, name in uncached
            }
            rem = max(0.05, deadline - time.monotonic())
            done, _ = wait_futures(futs.keys(), timeout=rem)
            for fut in done:
                stype, name = futs[fut]
                with contextlib.suppress(Exception):
                    row = _info_to_mdns_row(stype, name, fut.result())
                    if row is not None:
                        rows.append(row)
        finally:
            executor.shutdown(wait=False, cancel_futures=True)
    return rows
async def async_scan_lan_video_candidates(
    hass: Any = None,
    *,
    timeout: float = 1.6,
) -> list[dict[str, Any]]:
    """Browse mDNS (Aqara / HomeKit / RTSP) and probe TCP :23/:554/:8554 across discovered hosts."""
    zc = None
    own_zc = False
    if hass is not None:
        with contextlib.suppress(Exception):
            from homeassistant.components import zeroconf as ha_zc

            zc = await ha_zc.async_get_instance(hass)
    if zc is None:
        try:
            from zeroconf import Zeroconf

            zc = await asyncio.to_thread(Zeroconf)
            own_zc = True
        except Exception:
            return []

    try:
        records = await asyncio.to_thread(
            _collect_mdns_sync,
            zc,
            ("_aqara-setup._tcp.local.", "_hap._tcp.local.", "_rtsp._tcp.local.", "_ezviz._tcp.local."),
            max(0.4, min(float(timeout), 4.0)) if math.isfinite(float(timeout)) else 1.6,
        )
    except Exception:
        records = []
    finally:
        if own_zc and zc is not None:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(zc.close)

    by_host: dict[str, dict[str, Any]] = {}
    for rec in records:
        host = _norm_host(rec["host"])
        if not host:
            continue
        stype = rec["service_type"]
        inst = rec["name"]
        props = rec["props"]
        inst_low = inst.lower()
        md_raw = str(props.get("md") or props.get("model") or "").strip()
        md_low = md_raw.lower()
        ci_raw = str(props.get("ci") or "").strip()
        is_hap_cam = stype == "_hap._tcp.local." and ci_raw == "17"
        is_pro = (
            md_low in _G2H_PRO_MODELS
            or "g2hpro" in inst_low.replace("-", "").replace(" ", "")
            or "g2h pro" in inst_low
            or "g3" in md_low
            or "g5" in md_low
            or "ch-h03" in md_low
        )
        is_g2h = not is_pro and (
            md_low in _G2H_MODELS
            or "g2h" in inst_low
            or "ch-h01" in md_low
            or (is_hap_cam and (not md_low or any(t in md_low or t in inst_low for t in ("aqara", "lumi", "znsxj", "ch-h", "camera"))))
        )
        is_ezviz = (
            stype == "_ezviz._tcp.local."
            or any(t in inst_low or t in md_low for t in ("ezviz", "hikvision", "cs-c", "ds-2cd"))
        )
        is_rtsp = stype == "_rtsp._tcp.local." or is_ezviz or (is_hap_cam and not (is_pro or is_g2h))
        if not (is_pro or is_g2h or is_rtsp):
            continue

        cur = by_host.setdefault(host, {"host": host, "homekit_paired": False})
        if rec.get("ipv6_only"):
            cur["ipv6_only"] = True
        mac = _mac_from_aqara_id(props.get("id", "")) or _norm_mac_colon(str(props.get("mac") or ""))
        if mac and not cur.get("mac"):
            cur["mac"] = mac
        if stype == "_hap._tcp.local.":
            hap_p = int(rec.get("port") or 0)
            if hap_p > 0:
                cur["hap_port"] = hap_p
            if props.get("sf") == "0":
                cur["homekit_paired"] = True
        if is_pro:
            cur["kind"] = "aqara_rtsp"
            cur["port"] = 8554
            cur["path"] = "/1080p"
            cur["sub_path"] = "/720p"
            cur["brand"] = "Aqara"
            cur["model"] = (
                G2H_PRO_DEFAULT_MODEL
                if md_low in ("", "znsxj15lm")
                else md_raw
            )
            cur["raw_name"] = inst
        elif is_g2h:
            if cur.get("kind") != "aqara_rtsp":
                cur["kind"] = "g2h_ram"
                cur["port"] = 554
                cur["path"] = "/14"
                cur["sub_path"] = "/15"
                cur["brand"] = "Aqara"
                cur["model"] = G2H_DEFAULT_MODEL if md_low in ("", "znsxj12lm") else md_raw
                cur["raw_name"] = inst
                cur["telnet_user"] = "root"
                cur["auto_ram_rtsp"] = False
        elif is_rtsp and not cur.get("kind"):
            cur["kind"] = "rtsp"
            cur["port"] = 554 if stype == "_hap._tcp.local." else int(rec["port"] or 554)
            is_hik = "hikvision" in inst_low or "ds-2cd" in md_low
            r_brand = "Hikvision" if is_hik else ("EZVIZ" if is_ezviz else "RTSP")
            default_p = "/Streaming/Channels/101" if is_ezviz else "/stream1"
            cur["path"] = str(props.get("path") or default_p)
            cur["sub_path"] = infer_rtsp_sub_path(cur["path"], r_brand)
            cur["brand"] = r_brand
            if is_ezviz and not cur.get("username"):
                cur["username"] = "admin"
            cur["model"] = md_raw or inst
            cur["raw_name"] = inst

    if not by_host:
        return []

    probe_sem = asyncio.Semaphore(16)

    async def _probe_host(h: str, row: Mapping[str, Any]) -> set[int]:
        kind = str(row.get("kind") or "rtsp")
        r_port = int(row.get("port") or (8554 if kind == "aqara_rtsp" else 554))
        hap_p = int(row.get("hap_port") or 0)
        base_ports: list[int] = [23, r_port] if kind in ("g2h_ram", "aqara_rtsp") else [r_port]
        if hap_p > 0 and hap_p not in base_ports:
            base_ports.append(hap_p)
        async with probe_sem:
            return await async_probe_host_ports(h, tuple(base_ports), timeout=0.8)

    port_tasks = {
        h: asyncio.create_task(_probe_host(h, row))
        for h, row in by_host.items()
        if not (
            is_battery_p2p_model(str(row.get("model") or ""))
            or is_battery_p2p_model(str(row.get("raw_name") or ""))
        )
    }
    port_results = await asyncio.gather(*port_tasks.values(), return_exceptions=True) if port_tasks else []
    ports_by_host: dict[str, set[int]] = {}
    for host, open_ports in zip(port_tasks.keys(), port_results, strict=True):
        ports_by_host[host] = open_ports if isinstance(open_ports, set) else set()
    for host, row in by_host.items():
        ports_set = ports_by_host.get(host, set())
        kind = row["kind"]
        r_port = int(row.get("port") or (8554 if kind == "aqara_rtsp" else 554))
        hap_p = int(row.get("hap_port") or 0)
        row["telnet_open"] = 23 in ports_set
        row["rtsp_open"] = r_port in ports_set
        row["hap_open"] = bool(hap_p > 0 and hap_p in ports_set)

    v4_macs = {
        _norm_mac_colon(str(r.get("mac") or ""))
        for r in by_host.values()
        if r.get("mac") and not r.get("ipv6_only")
    }
    out: list[dict[str, Any]] = []
    for host, row in by_host.items():
        kind = row["kind"]
        mac = str(row.get("mac") or "")
        if row.get("ipv6_only") and mac and _norm_mac_colon(mac) in v4_macs:
            continue
        model = str(row.get("model") or "")
        raw_name = str(row.get("raw_name") or "")
        prefix = "g2h" if kind == "g2h_ram" else ("aqara_rtsp" if kind == "aqara_rtsp" else ("ezviz" if row.get("brand") == "EZVIZ" else "rtsp"))
        sid = f"{prefix}_{slug_source_id(mac or host)}"
        item: dict[str, Any] = {
            "id": sid,
            "kind": kind,
            "name": clean_camera_name(raw_name, kind=kind, mac=mac, model=model),
            "brand": row.get("brand") or "Aqara",
            "model": model,
            "host": host,
            "port": int(row.get("port") or 554),
            "path": str(row.get("path") or "/14"),
            "sub_path": str(row.get("sub_path") or ""),
            "username": str(row.get("username") or ""),
            "mac": mac,
            "telnet_user": str(row.get("telnet_user") or "root"),
            "auto_ram_rtsp": bool(row.get("auto_ram_rtsp", False)),
            "telnet_open": bool(row.get("telnet_open")),
            "rtsp_open": bool(row.get("rtsp_open")),
            "homekit_paired": bool(row.get("homekit_paired")),
            "discovery": "mdns",
        }
        if row.get("ipv6_only"):
            item["ipv6_only"] = True
        if int(row.get("hap_port") or 0) > 0:
            item["hap_port"] = int(row["hap_port"])
            item["hap_open"] = bool(row.get("hap_open"))
        out.append(item)
    return out


def discover_local_video_candidates(
    hass: Any,
    options: Mapping[str, Any] | None = None,
    runtime: Any = None,
    extra_candidates: tuple[Mapping[str, Any], ...] | list[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    """Discover G2H, G2H Pro, and HA ONVIF/RTSP/Tapo cameras from HA state and optional mDNS results."""
    opts = options or {}
    out: dict[str, dict[str, Any]] = {}
    sid_by_host: dict[tuple[str, str], str] = {}
    sid_by_mac: dict[tuple[str, str], str] = {}

    def _upsert(sid: str, row: Mapping[str, Any]) -> str:
        clean_row = dict(row)
        kind = str(clean_row.get("kind") or "")
        host = _norm_host(str(clean_row.get("host") or ""))
        mac = _norm_mac_colon(str(clean_row.get("mac") or ""))

        # Deduplicate across MAC-keyed, host-keyed, and unambiguous G2H 4-hex suffix sources.
        existing_sid = ""
        if mac:
            existing_sid = sid_by_mac.get((kind, mac), "")
        if not existing_sid and host:
            existing_sid = sid_by_host.get((kind, host), "")
        if not existing_sid and kind in ("g2h_ram", "aqara_rtsp"):
            cand_hex4 = extract_g2h_hex4(clean_row, mac=mac, name=str(clean_row.get("name") or ""), sid=sid)
            if cand_hex4:
                hex4_matches = [
                    k
                    for k, v in out.items()
                    if v.get("kind") == kind
                    and extract_g2h_hex4(v, sid=k) == cand_hex4
                    and (not mac or not _norm_mac_colon(str(v.get("mac") or "")))
                    and not (host and _norm_host(str(v.get("host") or "")) and host != _norm_host(str(v.get("host") or "")))
                ]
                if len(hex4_matches) == 1:
                    existing_sid = hex4_matches[0]

        target_sid = existing_sid or sid
        # Upgrade IP-keyed ID to stable MAC-keyed ID when MAC arrives later.
        if existing_sid and mac and sid.endswith(slug_source_id(mac)) and existing_sid != sid:
            old_row = out.pop(existing_sid)
            old_host = _norm_host(str(old_row.get("host") or ""))
            for val_key in ((kind, mac), (kind, host), (kind, old_host)):
                if not val_key[1]:
                    continue
                if val_key == (kind, mac):
                    if sid_by_mac.get(val_key) == existing_sid:
                        sid_by_mac[val_key] = sid
                elif sid_by_host.get(val_key) == existing_sid:
                    sid_by_host[val_key] = sid
            old_row["id"] = sid
            out[sid] = old_row
            target_sid = sid

        cur = out.get(target_sid)
        if cur is None:
            clean_row["id"] = target_sid
            out[target_sid] = clean_row
        else:
            for k, v in clean_row.items():
                if k == "id":
                    continue
                if k == "name" and v not in (None, "", False):
                    cur_name = str(cur.get("name") or "")
                    val_name = str(v)
                    if not cur_name or (
                        _RAW_G2H_NAME_RE.match(cur_name) and not _RAW_G2H_NAME_RE.match(val_name)
                    ):
                        cur[k] = v
                elif v not in (None, "", False) and not cur.get(k):
                    cur[k] = v
        if mac:
            sid_by_mac[(kind, mac)] = target_sid
        if host:
            sid_by_host[(kind, host)] = target_sid
        return target_sid

    # Seed from fresh mDNS scan results first so MAC + live host win over stale gateway caches.
    for cand in extra_candidates or ():
        if isinstance(cand, Mapping) and cand.get("id"):
            _upsert(str(cand["id"]), cand)

    dev_by_entry: dict[str, list[Any]] = {}
    area_names: dict[str, str] = {}
    gw_room_hints: dict[str, tuple[str, str]] = {}
    if hass is not None:
        with contextlib.suppress(Exception):
            from homeassistant.helpers import area_registry as ar

            areg = ar.async_get(hass)
            for aid, aobj in (getattr(areg, "areas", None) or {}).items():
                aname = str(getattr(aobj, "name", "") or "").strip()
                if aname:
                    area_names[str(aid)] = aname
        with contextlib.suppress(Exception):
            from homeassistant.helpers import device_registry as dr

            dreg = dr.async_get(hass)
            for dev in iter_device_entries(dreg):
                eids = getattr(dev, "config_entries", ()) or ()
                for eid in eids:
                    dev_by_entry.setdefault(str(eid), []).append(dev)
                dev_area = area_names.get(str(getattr(dev, "area_id", "") or ""), "")
                dev_custom = str(getattr(dev, "name_by_user", None) or "").strip()
                if (dev_area or dev_custom) and "g2h" in str(getattr(dev, "model", "") or getattr(dev, "name", "") or "").lower():
                    for eid in eids:
                        gw_room_hints.setdefault(str(eid), (dev_custom, dev_area))

    if hass is not None and getattr(hass, "config_entries", None) is not None:
        entries: list[Any] = []
        with contextlib.suppress(Exception):
            entries = list(hass.config_entries.async_entries())
        ez_creds: dict[str, tuple[str, str, str]] = {}
        for entry in entries:
            with contextlib.suppress(Exception):
                if (
                    str(getattr(entry, "domain", "") or "").lower() == "ezviz"
                    and str((getattr(entry, "data", None) or {}).get("type") or "") == "CAMERA_ACCOUNT"
                ):
                    edata = getattr(entry, "data", None) or {}
                    eopts = getattr(entry, "options", None) or {}
                    serial = str(getattr(entry, "unique_id", "") or getattr(entry, "title", "") or "").strip()
                    ff_arg = str(eopts.get("ffmpeg_arguments") or "").strip()
                    cpath = ff_arg.split()[0] if ff_arg.startswith("/") else ""
                    if serial:
                        ez_creds[serial] = (
                            str(edata.get("username") or "admin").strip() or "admin",
                            str(edata.get("password") or ""),
                            cpath,
                        )

        dev_by_ident: dict[tuple[str, str], Any] = {}
        for d_list in dev_by_entry.values():
            for dev in d_list:
                for i_dom, i_val in iter_pairs(getattr(dev, "identifiers", ())):
                    if i_dom and i_val:
                        dev_by_ident[(i_dom.lower(), i_val)] = dev

        for entry in entries:
            with contextlib.suppress(Exception):
                if getattr(entry, "source", None) == "ignore":
                    continue
                dom = str(getattr(entry, "domain", "") or "").lower()
                if dom not in (
                    "aqara_gateway", "homekit_controller", "onvif", "generic", "tapo_control",
                    "ezviz", "hikvision", "hikvisioncam", "dahua", "reolink", "amcrest",
                ):
                    continue
                is_disabled = getattr(entry, "disabled_by", None) is not None
                eid = str(getattr(entry, "entry_id", "") or "")
                edata = getattr(entry, "data", None) or {}
                eopts = getattr(entry, "options", None) or {}
                if dom == "ezviz":
                    if str(edata.get("type") or "") == "CAMERA_ACCOUNT":
                        continue
                    coord_data = getattr(getattr(entry, "runtime_data", None), "data", None)
                    if isinstance(coord_data, Mapping):
                        for serial, cam in coord_data.items():
                            with contextlib.suppress(Exception):
                                if not isinstance(cam, Mapping):
                                    continue
                                local_ip = _norm_host(str(cam.get("local_ip") or ""))
                                if not local_ip:
                                    continue
                                s_key = str(serial).strip()
                                u, pw, cpath = ez_creds.get(s_key, ("admin", "", ""))
                                dev = dev_by_ident.get(("ezviz", s_key))
                                d_mac = _norm_mac_colon(str(cam.get("mac_address") or "")) or (_mac_from_dev(dev) if dev else "")
                                d_room = area_names.get(str(getattr(dev, "area_id", "") or ""), "") if dev else ""
                                d_name = str((getattr(dev, "name_by_user", None) if dev else None) or cam.get("name") or s_key).strip()
                                d_model = str((getattr(dev, "model", None) if dev else None) or cam.get("device_sub_category") or "")
                                r_port = _safe_port(cam.get("local_rtsp_port"), 554)
                                r_path = cpath or "/Streaming/Channels/101"
                                sid = f"ezviz_{slug_source_id(d_mac or s_key or local_ip)}"
                                _upsert(sid, {
                                    "id": sid,
                                    "kind": "rtsp",
                                    "name": d_name or local_ip,
                                    "brand": "EZVIZ",
                                    "model": d_model,
                                    "host": local_ip,
                                    "port": r_port,
                                    "path": r_path,
                                    "sub_path": infer_rtsp_sub_path(r_path, "EZVIZ"),
                                    "username": u,
                                    "password": pw,
                                    "mac": d_mac,
                                    "room": d_room,
                                    "ha_entry_id": eid,
                                    "ha_disabled": is_disabled,
                                })
                        continue
                    if not (edata.get("ip_address") or edata.get("host")):
                        continue

                title = str(getattr(entry, "title", "") or dom)
                host = _norm_host(
                    str(eopts.get("host") or edata.get("host") or edata.get("ip_address") or _extract_host(edata.get("stream_source") or ""))
                )
                room = ""
                user_name = ""
                mac = _norm_mac_colon(str(edata.get("mac") or eopts.get("mac") or ""))
                model = str(eopts.get("model") or edata.get("model") or "")
                for dev in dev_by_entry.get(eid, ()):
                    if not host:
                        host = _norm_host(_extract_host(getattr(dev, "configuration_url", "") or ""))
                    if not mac:
                        mac = _mac_from_dev(dev)
                    if not model:
                        model = str(getattr(dev, "model", "") or "")
                    if not room:
                        room = area_names.get(str(getattr(dev, "area_id", "") or ""), "")
                    if not user_name and getattr(dev, "name_by_user", None):
                        user_name = str(dev.name_by_user).strip()
                    if title in ("ONVIF", "Generic", dom) and getattr(dev, "name", None):
                        title = str(dev.name_by_user or dev.name)

                if dom in ("aqara_gateway", "homekit_controller"):
                    hint_name, hint_room = gw_room_hints.get(eid, ("", ""))
                    if not room and hint_room:
                        room = hint_room
                    if not user_name and hint_name:
                        user_name = hint_name
                    gw_kind = (
                        "aqara_rtsp"
                        if (
                            model.lower() in _G2H_PRO_MODELS
                            or "g2hpro" in title.lower().replace("-", "").replace(" ", "")
                            or "g2h pro" in title.lower()
                        )
                        else "g2h_ram"
                    )
                    # Match aqara_gateway hints by MAC, unambiguous 4-hex suffix, or host against mDNS G2Hs.
                    matched_sid = sid_by_mac.get((gw_kind, mac), "") if mac else ""
                    sfx_m = _HEX4_SUFFIX_RE.search(title)
                    if not matched_sid and sfx_m:
                        sfx_low = sfx_m.group(1).lower()
                        sfx_matches = [
                            k
                            for k, v in out.items()
                            if v.get("kind") == gw_kind
                            and extract_g2h_hex4(v, sid=k) == sfx_low
                            and not (host and _norm_host(str(v.get("host") or "")) and host != _norm_host(str(v.get("host") or "")))
                        ]
                        if len(sfx_matches) == 1:
                            matched_sid = sfx_matches[0]
                    if not matched_sid and host:
                        matched_sid = sid_by_host.get((gw_kind, host), "")
                    if matched_sid:
                        if room and not out[matched_sid].get("room"):
                            out[matched_sid]["room"] = room
                        if user_name and _RAW_G2H_NAME_RE.match(str(out[matched_sid].get("name") or "")):
                            out[matched_sid]["name"] = user_name
                        if mac and not out[matched_sid].get("mac"):
                            prefix = "aqara_rtsp" if gw_kind == "aqara_rtsp" else "g2h"
                            _upsert(f"{prefix}_{slug_source_id(mac)}", {**out[matched_sid], "mac": mac})
                        continue
                    if is_disabled or not host:
                        continue
                    model_low = model.lower()
                    title_low = title.lower()
                    if model_low in _G2H_MODELS or ("g2h" in title_low and "pro" not in title_low):
                        sid = f"g2h_{slug_source_id(mac or host)}"
                        _upsert(sid, {
                            "id": sid,
                            "kind": "g2h_ram",
                            "name": user_name or clean_camera_name(title, kind="g2h_ram", mac=mac, model=model),
                            "brand": "Aqara",
                            "model": model or G2H_DEFAULT_MODEL,
                            "host": host,
                            "port": 554,
                            "path": "/14",
                            "sub_path": "/15",
                            "mac": mac,
                            "room": room,
                            "ha_entry_id": eid,
                            "ha_disabled": is_disabled,
                        })
                    elif model_low in _G2H_PRO_MODELS or "g2hpro" in title_low or "g2h pro" in title_low:
                        sid = f"aqara_rtsp_{slug_source_id(mac or host)}"
                        _upsert(sid, {
                            "id": sid,
                            "kind": "aqara_rtsp",
                            "name": user_name or clean_camera_name(title, kind="aqara_rtsp", mac=mac, model=model),
                            "brand": "Aqara",
                            "model": model or G2H_PRO_DEFAULT_MODEL,
                            "host": host,
                            "port": 8554,
                            "path": "/1080p",
                            "sub_path": "/720p",
                            "mac": mac,
                            "room": room,
                            "ha_entry_id": eid,
                        })
                    continue

                if not host:
                    continue
                raw_src = str(edata.get("stream_source") or "")
                parsed = None
                parsed_port: int | None = None
                if "://" in raw_src:
                    with contextlib.suppress(ValueError):
                        parsed = urlsplit(raw_src)
                        parsed_port = parsed.port
                port = _safe_port(parsed_port if parsed_port is not None else edata.get("port"), 554)
                default_p = (
                    "/Streaming/Channels/101"
                    if dom in ("ezviz", "hikvision", "hikvisioncam")
                    else ("/cam/realmonitor?channel=1&subtype=0" if dom in ("dahua", "amcrest") else "/stream1")
                )
                raw_path = getattr(parsed, "path", "") or ""
                raw_query = getattr(parsed, "query", "") or ""
                if raw_path:
                    path = raw_path if raw_path.startswith("/") else f"/{raw_path}"
                    if raw_query:
                        path = f"{path}?{raw_query}"
                elif raw_query:
                    path = f"/?{raw_query}"
                else:
                    path = default_p
                sid = f"{dom}_{slug_source_id(mac or host or eid)}"
                model_low = model.lower()
                if "tplink" in model_low or "tl-" in model_low or dom == "tapo_control":
                    brand = "TP-Link"
                elif dom == "ezviz" or "ezviz" in model_low:
                    brand = "EZVIZ"
                elif dom in ("hikvision", "hikvisioncam") or "hikvision" in model_low:
                    brand = "Hikvision"
                elif dom == "dahua":
                    brand = "Dahua"
                else:
                    brand = dom.upper()
                friendly = user_name or str(edata.get("name") or "").strip() or clean_camera_name(title, mac=mac, model=model)
                url_user = unquote(parsed.username) if (parsed is not None and parsed.username is not None) else ""
                url_pw = unquote(parsed.password) if (parsed is not None and parsed.password is not None) else ""
                _upsert(sid, {
                    "id": sid,
                    "kind": "rtsp",
                    "name": friendly or host,
                    "brand": brand,
                    "model": model or friendly,
                    "host": host,
                    "port": port,
                    "path": path,
                    "sub_path": infer_rtsp_sub_path(path, brand),
                    "username": str(edata.get("username") or url_user or ("admin" if brand in ("EZVIZ", "Hikvision", "Dahua") else "")),
                    "password": str(edata.get("password") or url_pw or ""),
                    "mac": mac,
                    "room": room,
                    "ha_entry_id": eid,
                    "ha_disabled": is_disabled,
                })

    # 2. Inspect UniHome gateways & aqara_hubs discovery options.
    for row in opts.get("gateways") or ():
        if not isinstance(row, Mapping):
            continue
        model = str(row.get("model") or "").lower()
        host = _norm_host(str(row.get("host") or ""))
        if not host or (model not in _G2H_MODELS and "g2h" not in model):
            continue
        mac = _norm_mac_colon(str(row.get("mac") or ""))
        sid = f"g2h_{slug_source_id(mac or host)}"
        _upsert(sid, {
            "id": sid,
            "kind": "g2h_ram",
            "name": clean_camera_name(str(row.get("name") or ""), kind="g2h_ram", mac=mac, model=model),
            "brand": "Aqara",
            "model": model or G2H_DEFAULT_MODEL,
            "host": host,
            "port": 554,
            "path": "/14",
            "sub_path": "/15",
            "mac": mac,
            "did": str(row.get("did") or ""),
            "telnet_user": "root",
        })

    for row in opts.get("aqara_hubs") or ():
        if not isinstance(row, Mapping):
            continue
        model = str(row.get("model") or "").lower()
        name = str(row.get("name") or "")
        host = _norm_host(str(row.get("host") or ""))
        if not host:
            continue
        mac = _norm_mac_colon(str(row.get("mac") or ""))
        is_pro = model in _G2H_PRO_MODELS or "g2hpro" in name.lower().replace("-", "").replace(" ", "") or "g3" in model
        is_g2h = not is_pro and (model in _G2H_MODELS or "g2h" in name.lower())
        if is_g2h:
            sid = f"g2h_{slug_source_id(mac or host)}"
            _upsert(sid, {
                "id": sid,
                "kind": "g2h_ram",
                "name": clean_camera_name(name, kind="g2h_ram", mac=mac, model=model),
                "brand": "Aqara",
                "model": model or G2H_DEFAULT_MODEL,
                "host": host,
                "port": 554,
                "path": "/14",
                "sub_path": "/15",
                "mac": mac,
            })
        elif is_pro:
            sid = f"aqara_rtsp_{slug_source_id(mac or host)}"
            _upsert(sid, {
                "id": sid,
                "kind": "aqara_rtsp",
                "name": clean_camera_name(name, kind="aqara_rtsp", mac=mac, model=model),
                "brand": "Aqara",
                "model": model or G2H_PRO_DEFAULT_MODEL,
                "host": host,
                "port": 8554,
                "path": "/1080p",
                "sub_path": "/720p",
                "mac": mac,
            })

    # 3. Inspect UniHome runtime hub devices for G2H / G2H Pro models if missing.
    hub = getattr(runtime, "hub", None)
    for info in (getattr(hub, "devices", None) or {}).values():
        model = str(getattr(info, "model", "") or "").lower()
        host = _norm_host(str(getattr(info, "ip", "") or ""))
        if not host:
            continue
        mac = _norm_mac_colon(str(getattr(info, "mac", "") or ""))
        did = str(getattr(info, "did", "") or "")
        if model in _G2H_MODELS:
            sid = f"g2h_{slug_source_id(mac or host)}"
            _upsert(sid, {
                "id": sid,
                "kind": "g2h_ram",
                "name": clean_camera_name(str(getattr(info, "name", "") or ""), kind="g2h_ram", mac=mac, model=model),
                "brand": "Aqara",
                "model": model,
                "host": host,
                "port": 554,
                "path": "/14",
                "sub_path": "/15",
                "mac": mac,
                "did": did,
            })
        elif model in _G2H_PRO_MODELS:
            sid = f"aqara_rtsp_{slug_source_id(mac or host)}"
            _upsert(sid, {
                "id": sid,
                "kind": "aqara_rtsp",
                "name": clean_camera_name(str(getattr(info, "name", "") or ""), kind="aqara_rtsp", mac=mac, model=model),
                "brand": "Aqara",
                "model": model,
                "host": host,
                "port": 8554,
                "path": "/1080p",
                "sub_path": "/720p",
                "mac": mac,
                "did": did,
            })

    return sorted(out.values(), key=lambda r: (str(r.get("kind") or ""), str(r.get("name") or "").lower()))
