"""On-demand Unix-socket go2rtc supervisor and HA CameraWebRTCProvider."""
from __future__ import annotations



import asyncio
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
import contextlib
from dataclasses import dataclass
import inspect
import ipaddress
import json
import logging
import math
import os
from pathlib import Path
import re
import shutil
import socket
import sys
import tempfile
import time
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlencode

from homeassistant.components.camera import (
    CameraWebRTCProvider,
    WebRTCAnswer as HAWebRTCAnswer,
    WebRTCCandidate as HAWebRTCCandidate,
    WebRTCError,
    WebRTCSendMessage,
)
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from webrtc_models import RTCIceCandidateInit

from .._util import cancel_and_await, format_url_host, run_blocking
from ..native import try_native_core as _native_core
from unihome.net.engine import finish_cleanup, kill_process, read_bounded_response

if TYPE_CHECKING:
    import aiohttp
    from homeassistant.components.camera import Camera
def __getattr__(name: str) -> Any:
    if name == "aiohttp":
        import aiohttp

        globals()["aiohttp"] = aiohttp
        return aiohttp
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
def _aiohttp() -> Any:
    return sys.modules[__name__].aiohttp
_LOG = logging.getLogger(__name__)
_STANDARD_SCHEMES = frozenset({"rtsp", "rtsps", "rtspx", "onvif", "tapo", "http", "https", "xiaomi"})
_VIRTUAL_SCHEMES = frozenset({"unihome-xiaomi", "unihome-g2h", "unihome-aqara-rtsp"})
_CRED_RE = re.compile(r"://[^/\s@]+@")
_QUERY_SECRET_RE = re.compile(
    r"([?&](?:private_key|client_private|password|passwd|pass|pwd|sign|signature|token|access_token|secret|key|auth|sid)=)[^&#\s]+",
    re.IGNORECASE,
)
_STREAM_ID_RE = re.compile(r"[^A-Za-z0-9_.-]+")
_SNAPSHOT_MAX_BYTES = 4 * 1024 * 1024
# Delay forwarding go2rtc host ICE candidates slightly after HAWebRTCAnswer because
# HA Core's built-in <ha-web-rtc-player> does not await pc.setRemoteDescription(answer).
_CANDIDATE_DELAY_S = 0.05
_TURN_SCHEME_PREFIXES = ("turn:", "turns:")


def _filter_go2rtc_ice_servers(ice_servers: Any) -> list[Any]:
    """Keep only TURN/TURNS relay servers for go2rtc so blocked public STUN never stalls SDP answers."""
    if not ice_servers:
        return []
    relays: list[Any] = []
    for srv in ice_servers:
        raw_urls = srv.get("urls") if isinstance(srv, Mapping) else getattr(srv, "urls", None)
        if isinstance(raw_urls, str):
            url_iter = (raw_urls,)
        elif isinstance(raw_urls, Sequence):
            url_iter = tuple(str(u or "") for u in raw_urls)
        else:
            url_iter = ()
        if any(u.strip().lower().startswith(_TURN_SCHEME_PREFIXES) for u in url_iter):
            relays.append(srv)
    return relays


_FAKE_IPV4_NET = ipaddress.ip_network("198.18.0.0/15")
_CLASH_IPV6_NET = ipaddress.ip_network("fdfe:dcba:9876::/48")
_TUN_IFACE_PREFIXES = ("utun", "tun", "tap", "ppp", "gif", "stf", "awdl", "llw", "anpi", "wg", "tailscale", "zt")
_SKIP_BRIDGE_IFACE_PREFIXES = ("bridge", "docker", "veth", "br-")
def _normalize_ip_token(addr_str: str) -> str:
    return str(addr_str or "").strip().strip("[]").split("%", 1)[0]
def _extract_candidate_ip(cand_str: str) -> str:
    parts = str(cand_str or "").strip().split()
    if len(parts) < 6:
        return ""
    head = parts[0].lower()
    if head.startswith("a="):
        head = head[2:]
    return parts[4] if head.startswith("candidate:") else ""
def _is_blocked_webrtc_ip(addr_str: str, extra_blocked: frozenset[str] = frozenset()) -> bool:
    core = _native_core()
    if core is not None:
        return bool(core.webrtc_is_blocked_ip(str(addr_str or ""), list(extra_blocked)))
    clean = _normalize_ip_token(addr_str)
    if not clean:
        return False
    if clean in extra_blocked:
        return True
    if clean.lower().endswith(".local"):
        return False
    try:
        ip = ipaddress.ip_address(clean)
    except ValueError:
        return False
    if ip.is_unspecified or ip.is_multicast or ip.is_link_local:
        return True
    if isinstance(ip, ipaddress.IPv4Address) and ip in _FAKE_IPV4_NET:
        return True
    if isinstance(ip, ipaddress.IPv6Address) and ip in _CLASH_IPV6_NET:
        return True
    return False
def _candidate_sort_key(cand_str: str, preferred_ips: tuple[str, ...]) -> tuple[int, str]:
    cip = _normalize_ip_token(_extract_candidate_ip(cand_str))
    if cip == "127.0.0.1":
        return (0, cip)
    if cip in preferred_ips:
        return (1, cip)
    return (2, cip)
def _discover_webrtc_network_profile() -> tuple[list[str], frozenset[str]]:
    """Identify physical LAN IPv4s (preferred first) and blackholed TUN/VPN interface IPs."""
    blocked: set[str] = set()
    primary_ips: list[str] = []
    for probe_dst in ("192.168.31.1", "192.168.1.1", "192.168.0.1", "10.0.0.1", "172.16.0.1"):
        with contextlib.suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((probe_dst, 80))
            local_ip = str(s.getsockname()[0] or "").strip()
            if local_ip and not local_ip.startswith("127.") and not _is_blocked_webrtc_ip(local_ip):
                if local_ip not in primary_ips:
                    primary_ips.append(local_ip)

    iface_ips: list[str] = []
    with contextlib.suppress(Exception):
        import psutil  # optional; HA macOS/Linux envs provide psutil

        addrs = psutil.net_if_addrs() or {}
        stats = psutil.net_if_stats() or {}
        for ifname, addr_list in addrs.items():
            if_low = str(ifname or "").strip().lower()
            st = stats.get(ifname)
            is_up = True if st is None else bool(getattr(st, "isup", True))
            is_tun = if_low.startswith(_TUN_IFACE_PREFIXES)
            is_skip_bridge = if_low == "lo" or if_low.startswith(("lo", *_SKIP_BRIDGE_IFACE_PREFIXES))
            for item in addr_list:
                fam = getattr(item, "family", None)
                clean_ip = _normalize_ip_token(str(getattr(item, "address", "") or ""))
                if not clean_ip or clean_ip in ("127.0.0.1", "::1") or clean_ip.startswith("127."):
                    continue
                if is_tun:
                    blocked.add(clean_ip)
                    continue
                if not is_up or is_skip_bridge or fam != socket.AF_INET:
                    continue
                if _is_blocked_webrtc_ip(clean_ip):
                    continue
                try:
                    ip_obj = ipaddress.ip_address(clean_ip)
                except ValueError:
                    continue
                if ip_obj.is_private and clean_ip not in iface_ips:
                    iface_ips.append(clean_ip)

    preferred: list[str] = []
    for ip_s in (*primary_ips, *iface_ips):
        if ip_s not in blocked and ip_s not in preferred:
            preferred.append(ip_s)
    return preferred, frozenset(blocked)
def _pick_webrtc_port() -> int:
    for _ in range(5):
        with contextlib.suppress(OSError):
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as tsock:
                tsock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                tsock.bind(("0.0.0.0", 0))
                port = int(tsock.getsockname()[1])
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as usock:
                usock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                usock.bind(("0.0.0.0", port))
            return port
    return 0
_ORIG_PICK_WEBRTC_PORT = _pick_webrtc_port
def _try_bind_loopback_port(port: int) -> int:
    if port <= 0:
        return 0
    with contextlib.suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", port))
        return port
    return 0
def _try_bind_webrtc_port(port: int) -> int:
    if port <= 0:
        return 0
    with contextlib.suppress(OSError):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as tsock:
            tsock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            tsock.bind(("0.0.0.0", port))
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as usock:
            usock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            usock.bind(("0.0.0.0", port))
        return port
    return 0
def scrub_media_url(text: str) -> str:
    """Redact userinfo and query-string secrets inside media URLs before logging or UI display."""
    core = _native_core()
    if core is not None:
        return str(core.scrub_media_url(str(text or "")))
    cleaned = _CRED_RE.sub("://***@", str(text or ""))
    return _QUERY_SECRET_RE.sub(r"\1***", cleaned)
def _pick_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])
_ORIG_PICK_LOOPBACK_PORT = _pick_loopback_port
def _find_binary(name: str, extra_paths: tuple[str, ...]) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    for cand in extra_paths:
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None
def _unlink_quiet(*paths: str | None) -> None:
    for path in paths:
        if path:
            with contextlib.suppress(OSError):
                os.unlink(path)
def _prepare_sock_dir(existing: str | None) -> str:
    if existing and os.path.isdir(existing):
        with contextlib.suppress(OSError):
            os.chmod(existing, 0o700)
        _unlink_quiet(str(Path(existing) / "go2rtc.sock"))
        return existing
    base_dir = (
        "/dev/shm"
        if sys.platform.startswith("linux")
        and os.path.isdir("/dev/shm")
        and os.access("/dev/shm", os.W_OK | os.X_OK)
        else tempfile.gettempdir()
    )
    sock_dir = tempfile.mkdtemp(prefix="unihome-go2rtc-", dir=base_dir)
    with contextlib.suppress(OSError):
        os.chmod(sock_dir, 0o700)
    return sock_dir
def _write_go2rtc_config(
    cfg_path: str,
    sock_path: str,
    rtsp_port: int,
    ffmpeg: str | None,
    *,
    webrtc_port: int = 0,
    candidates: Sequence[str] = (),
) -> None:
    listen_port = int(webrtc_port) if int(webrtc_port or 0) > 0 else 0
    lines = [
        "api:",
        '  listen: ""',
        f"  unix_listen: {json.dumps(sock_path)}",
        "rtsp:",
        f'  listen: "127.0.0.1:{rtsp_port}"',
        "webrtc:",
        f'  listen: ":{listen_port}"',
        "  ice_servers: []",
    ]
    if listen_port > 0 and candidates:
        lines.append("  candidates:")
        for cand in candidates:
            lines.append(f"    - {json.dumps(str(cand))}")
    lines.extend([
        "  filters:",
        "    networks:",
        '      - "udp4"',
        '      - "tcp4"',
        "hass:",
        '  config: ""',
        "log:",
        '  level: "warn"',
    ])
    if ffmpeg:
        lines.extend(["ffmpeg:", f"  bin: {json.dumps(ffmpeg)}"])
    body = ("\n".join(lines) + "\n").encode("utf-8")
    try:
        from unihome.core.native import get_native_core as _g2r_nc
        _aw = getattr(_g2r_nc(), "atomic_write_if_changed", None)
    except Exception:
        _aw = None
    if _aw is not None:
        _aw(os.fspath(cfg_path), body, 0o600, False)
        return
    existing: bytes | None = None
    with contextlib.suppress(OSError):
        if os.path.isfile(cfg_path):
            existing = Path(cfg_path).read_bytes()
    if existing == body:
        with contextlib.suppress(OSError):
            os.chmod(cfg_path, 0o600)
        return
    parent_dir = os.path.dirname(os.path.abspath(cfg_path)) or None
    fd, tmp_path = tempfile.mkstemp(prefix=".go2rtc_", suffix=".tmp", dir=parent_dir)
    try:
        with contextlib.suppress(OSError):
            os.fchmod(fd, 0o600)
        view = memoryview(body)
        written = 0
        while written < len(view):
            n = os.write(fd, view[written:])
            if n <= 0:
                raise OSError("short write on go2rtc config")
            written += n
        os.fsync(fd)
        os.close(fd)
        fd = -1
        with contextlib.suppress(OSError):
            os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, cfg_path)
    except BaseException:
        if fd >= 0:
            with contextlib.suppress(OSError):
                os.close(fd)
        with contextlib.suppress(OSError):
            os.unlink(tmp_path)
        raise
def _prepare_go2rtc_spawn(
    existing_dir: str | None,
    ffmpeg: str | None,
    cached_profile: tuple[list[str], frozenset[str]] | None,
    last_rtsp_port: int,
    last_webrtc_port: int,
) -> tuple[str, str, str, int, int, list[str], frozenset[str]]:
    temp_dir = _prepare_sock_dir(existing_dir)
    sock_path = str(Path(temp_dir) / "go2rtc.sock")
    cfg_path = str(Path(temp_dir) / "go2rtc.yaml")
    rtsp_port = (
        (_try_bind_loopback_port(last_rtsp_port) or _pick_loopback_port())
        if _pick_loopback_port is _ORIG_PICK_LOOPBACK_PORT
        else _pick_loopback_port()
    )
    if cached_profile is not None:
        lan_ips, blocked_ips = cached_profile
    else:
        lan_ips, blocked_ips = _discover_webrtc_network_profile()
    webrtc_port = (
        (_try_bind_webrtc_port(last_webrtc_port) or _pick_webrtc_port())
        if _pick_webrtc_port is _ORIG_PICK_WEBRTC_PORT
        else _pick_webrtc_port()
    )
    cands = (
        [f"127.0.0.1:{webrtc_port}", *[f"{format_url_host(ip)}:{webrtc_port}" for ip in lan_ips]]
        if webrtc_port > 0
        else []
    )
    _write_go2rtc_config(
        cfg_path,
        sock_path,
        rtsp_port,
        ffmpeg,
        webrtc_port=webrtc_port,
        candidates=cands,
    )
    return temp_dir, sock_path, cfg_path, rtsp_port, webrtc_port, list(lan_ips), blocked_ips
@dataclass(slots=True)
class _ActiveSession:
    session_id: str
    stream_id: str
    camera: Any
    ws_client: Any
    answer_sent_at: float = 0.0
    pending_candidates: list[Any] | None = None
    flush_task: asyncio.Task[None] | None = None
    ws_unsub: Callable[[], None] | None = None
@dataclass(frozen=True, slots=True)
class _FallbackWebRTCAnswer:
    sdp: str
@dataclass(frozen=True, slots=True)
class _FallbackWebRTCCandidate:
    candidate: str
@dataclass(frozen=True, slots=True)
class _FallbackWebRTCOffer:
    sdp: str
    ice_servers: Any = ()
@dataclass(frozen=True, slots=True)
class _FallbackWsError:
    error: str
class _FallbackGo2RtcWsClient:
    """Built-in aiohttp WebSocket client when external ``go2rtc_client`` is absent."""

    def __init__(self, session: aiohttp.ClientSession, base_url: str, *, source: str) -> None:
        self._session = session
        self._ws_url = f"{base_url.rstrip('/')}/api/ws"
        self._source = source
        self._cb: Callable[[Any], None] | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._rx_task: asyncio.Task[None] | None = None
        self._connect_lock = asyncio.Lock()
        self._closed = False

    def subscribe(self, cb: Callable[[Any], None]) -> Callable[[], None]:
        self._cb = cb

        def _unsub() -> None:
            if self._cb is cb:
                self._cb = None

        return _unsub

    async def _ensure_connected(self) -> aiohttp.ClientWebSocketResponse:
        if self._closed:
            raise ConnectionError("WebSocket client closed")
        if self._ws is not None and not self._ws.closed:
            return self._ws
        async with self._connect_lock:
            if self._closed:
                raise ConnectionError("WebSocket client closed")
            if self._ws is None or self._ws.closed:
                ws = await asyncio.wait_for(
                    self._session.ws_connect(self._ws_url, params={"src": self._source}),
                    timeout=15.0,
                )
                if self._closed:
                    with contextlib.suppress(Exception):
                        await ws.close()
                    raise ConnectionError("WebSocket client closed")
                self._ws = ws
                prev_rx = self._rx_task
                if prev_rx is None or prev_rx.done():
                    if prev_rx is not None and not prev_rx.cancelled():
                        prev_rx.exception()
                    self._rx_task = asyncio.create_task(self._recv_loop())
            return self._ws

    async def _recv_loop(self) -> None:
        aiohttp_mod = _aiohttp()

        ws = self._ws
        if ws is None:
            return
        try:
            async for msg in ws:
                if self._closed or self._cb is None:
                    break
                if msg.type != aiohttp_mod.WSMsgType.TEXT:
                    continue
                try:
                    data = msg.json()
                except Exception:
                    continue
                if not isinstance(data, dict):
                    continue
                mtype = data.get("type")
                val = data.get("value")
                if mtype == "webrtc" and isinstance(val, dict) and val.get("type") == "answer":
                    self._cb(_FallbackWebRTCAnswer(str(val.get("sdp") or "")))
                elif mtype == "webrtc/candidate" and isinstance(val, str):
                    self._cb(_FallbackWebRTCCandidate(val))
                elif mtype == "error":
                    self._cb(_FallbackWsError(str(val or "")))
        except asyncio.CancelledError:
            return
        except Exception as err:
            if not self._closed and self._cb is not None:
                self._cb(_FallbackWsError(str(err) or type(err).__name__))

    async def send(self, message: Any) -> None:
        ws = await self._ensure_connected()
        if isinstance(message, _FallbackWebRTCOffer):
            ice = [
                {"urls": s.urls, **({"username": s.username} if getattr(s, "username", None) else {}), **({"credential": s.credential} if getattr(s, "credential", None) else {})}
                if not isinstance(s, dict) else s
                for s in (message.ice_servers or ())
            ]
            await ws.send_json({"type": "webrtc", "value": {"type": "offer", "sdp": message.sdp, "ice_servers": ice}})
        elif isinstance(message, _FallbackWebRTCCandidate):
            await ws.send_json({"type": "webrtc/candidate", "value": message.candidate})

    async def close(self) -> None:
        self._closed = True
        self._cb = None
        rx_task, self._rx_task = self._rx_task, None
        if rx_task is not None:
            if not rx_task.done():
                rx_task.cancel()
            with contextlib.suppress(BaseException):
                await rx_task
        ws, self._ws = self._ws, None
        if ws is not None and not ws.closed:
            with contextlib.suppress(Exception):
                await ws.close()
def _get_ws_primitives() -> tuple[Any, ...]:
    try:
        from go2rtc_client.ws import (
            Go2RtcWsClient,
            WebRTCAnswer as Go2RtcAnswer,
            WebRTCCandidate as Go2RtcCandidate,
            WebRTCOffer,
            WsError,
        )

        return Go2RtcWsClient, Go2RtcAnswer, Go2RtcCandidate, WebRTCOffer, WsError
    except ImportError:
        return (
            _FallbackGo2RtcWsClient,
            _FallbackWebRTCAnswer,
            _FallbackWebRTCCandidate,
            _FallbackWebRTCOffer,
            _FallbackWsError,
        )
class Go2RtcSupervisor:
    """Lazy, zero-idle-overhead supervisor running ``go2rtc`` on a private Unix socket."""

    def __init__(
        self,
        hass: Any,
        *,
        idle_ttl_s: float = 45.0,
        binary_path: str | None = None,
        ffmpeg_path: str | None = None,
    ) -> None:
        self.hass = hass
        raw_ttl = 45.0 if isinstance(idle_ttl_s, bool) else float(idle_ttl_s)
        self.idle_ttl_s = 45.0 if not math.isfinite(raw_ttl) else max(15.0, min(86400.0, raw_ttl))
        self._binary_override = binary_path
        self._ffmpeg_override = ffmpeg_path
        self._binary: str | None = None
        self._ffmpeg: str | None = None
        self._ffmpeg_checked = False
        self._proc: asyncio.subprocess.Process | None = None
        self._stderr_tail: deque[str] = deque(maxlen=16)
        self._stderr_task: asyncio.Task[None] | None = None
        self._temp_dir: str | None = None
        self._cfg_path: str | None = None
        self._sock_path: str | None = None
        self._session: aiohttp.ClientSession | None = None
        self._start_lock = asyncio.Lock()
        self._idle_handle: asyncio.TimerHandle | None = None
        self._idle_task: asyncio.Task[None] | None = None
        self._active_streams: int = 0
        self._started_at: float | None = None
        self._stop_unsub: Callable[[], None] | None = None
        self._registered_streams: dict[str, tuple[str, ...]] = {}
        self._inflight_snaps: dict[tuple[str, tuple[str, ...]], list[Any]] = {}
        self._snapshot_seq: int = 0
        self._blocked_webrtc_ips: frozenset[str] = frozenset()
        self._preferred_webrtc_ips: tuple[str, ...] = ()
        self._net_profile_cache: tuple[float, list[str], frozenset[str]] | None = None
        self._last_rtsp_port: int = 0
        self._last_webrtc_port: int = 0

    def attach_stop_listener(self) -> None:
        if self._stop_unsub is not None or self.hass is None:
            return
        bus = getattr(self.hass, "bus", None)
        listen = getattr(bus, "async_listen", None)
        if callable(listen):
            async def _on_stop(_ev: Any) -> None:
                unsub, self._stop_unsub = self._stop_unsub, None
                if callable(unsub):
                    with contextlib.suppress(Exception):
                        unsub()
                await self.async_stop()

            self._stop_unsub = listen(EVENT_HOMEASSISTANT_STOP, _on_stop)
            return
        listen_once = getattr(bus, "async_listen_once", None)
        if callable(listen_once):
            async def _on_stop_once(_ev: Any) -> None:
                self._stop_unsub = None
                await self.async_stop()

            self._stop_unsub = listen_once(EVENT_HOMEASSISTANT_STOP, _on_stop_once)

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    @property
    def active_count(self) -> int:
        return self._active_streams

    @property
    def socket_path(self) -> str | None:
        return self._sock_path if self.running else None

    async def _resolve_binaries(self) -> tuple[str | None, str | None]:
        need_bin = self._binary is None and self._binary_override is None
        need_ff = self._ffmpeg is None and not self._ffmpeg_checked and self._ffmpeg_override is None
        if not need_bin and self._binary is None:
            self._binary = self._binary_override
        if not need_ff and self._ffmpeg is None and not self._ffmpeg_checked:
            self._ffmpeg = self._ffmpeg_override
            self._ffmpeg_checked = True
        if need_bin or need_ff:
            def _locate_both() -> tuple[str | None, str | None]:
                b = (
                    _find_binary("go2rtc", ("/opt/homebrew/bin/go2rtc", "/usr/local/bin/go2rtc", "/usr/bin/go2rtc"))
                    if need_bin
                    else None
                )
                f = (
                    _find_binary("ffmpeg", ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg", "/usr/bin/ffmpeg"))
                    if need_ff
                    else None
                )
                return b, f

            found_bin, found_ff = await run_blocking(self.hass, _locate_both)
            if need_bin:
                self._binary = found_bin
            if need_ff:
                self._ffmpeg = found_ff
                self._ffmpeg_checked = True
        return self._binary, self._ffmpeg

    async def async_warmup_binaries(self) -> None:
        """Pre-resolve ``go2rtc`` and ``ffmpeg`` paths in the background without spawning processes."""
        if self._binary_override is None or (not self._ffmpeg_checked and self._ffmpeg_override is None):
            with contextlib.suppress(Exception):
                await self._resolve_binaries()

    async def async_has_ffmpeg(self) -> bool:
        """Return whether ``ffmpeg`` is available without blocking the event loop."""
        if not self._ffmpeg_checked:
            self._ffmpeg = (
                self._ffmpeg_override
                if self._ffmpeg_override is not None
                else await run_blocking(
                    self.hass,
                    _find_binary,
                    "ffmpeg",
                    ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg", "/usr/bin/ffmpeg"),
                )
            )
            self._ffmpeg_checked = True
        return bool(self._ffmpeg)

    @property
    def ffmpeg_path(self) -> str | None:
        """Return the resolved ``ffmpeg`` binary path (call ``async_has_ffmpeg()`` first)."""
        return self._ffmpeg

    def _cancel_idle_timer(self) -> None:
        if self._idle_handle is not None:
            self._idle_handle.cancel()
            self._idle_handle = None

    def _schedule_idle_timer(self) -> None:
        self._cancel_idle_timer()
        if self._active_streams > 0 or not self.running:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        def _fire() -> None:
            self._idle_handle = None
            if self._active_streams <= 0 and self.running:
                if self._idle_task is not None and not self._idle_task.done():
                    return
                spawn = getattr(self.hass, "async_create_task", None) if self.hass is not None else None
                task = (spawn or asyncio.create_task)(self._idle_cleanup())
                if isinstance(task, asyncio.Task):
                    self._idle_task = task

                    def _on_idle_done(t: asyncio.Task[None]) -> None:
                        if self._idle_task is t:
                            self._idle_task = None
                        if not t.cancelled():
                            with contextlib.suppress(BaseException):
                                exc = t.exception()
                                if exc is not None:
                                    _LOG.debug("go2rtc idle cleanup failed: %s", exc)

                    task.add_done_callback(_on_idle_done)

        self._idle_handle = loop.call_later(self.idle_ttl_s, _fire)

    async def _idle_cleanup(self) -> None:
        async with self._start_lock:
            if self._active_streams > 0 or not self.running:
                return
            await self._cleanup_process(remove_dir=False, unlink_cfg=False)

    def acquire_stream_ref(self) -> None:
        self._active_streams += 1
        self._cancel_idle_timer()

    def release_stream_ref(self) -> None:
        self._active_streams = max(0, self._active_streams - 1)
        if self._active_streams == 0:
            self._schedule_idle_timer()

    async def _drain_stderr(self, proc: asyncio.subprocess.Process) -> None:
        stream = proc.stderr
        if stream is None:
            return
        try:
            while True:
                line = await stream.readline()
                if not line:
                    break
                text = scrub_media_url(line.decode("utf-8", errors="ignore").rstrip())
                if text:
                    self._stderr_tail.append(text)
        except asyncio.CancelledError:
            return
        except Exception:
            return

    async def ensure_started(self) -> tuple[aiohttp.ClientSession, str]:
        """Boot go2rtc on a private Unix socket on demand (<100 ms) and return HTTP client session."""
        async with self._start_lock:
            self._cancel_idle_timer()
            if self.running and self._session is not None and not self._session.closed:
                if self._active_streams == 0:
                    self._schedule_idle_timer()
                return self._session, "http://localhost"

            binary, ffmpeg = await self._resolve_binaries()
            if not binary:
                raise HomeAssistantError("未检测到 go2rtc 可执行文件，请先安装 go2rtc（例如 brew install go2rtc）")

            await self._cleanup_process(remove_dir=False, unlink_cfg=False)
            self._registered_streams.clear()
            self._stderr_tail.clear()

            try:
                aiohttp_mod = _aiohttp()

                now_mono = time.monotonic()
                cached_profile: tuple[list[str], frozenset[str]] | None = None
                if self._net_profile_cache is not None and (now_mono - self._net_profile_cache[0]) < 600.0:
                    cached_profile = (list(self._net_profile_cache[1]), self._net_profile_cache[2])
                (
                    self._temp_dir,
                    self._sock_path,
                    self._cfg_path,
                    rtsp_port,
                    webrtc_port,
                    lan_ips,
                    blocked_ips,
                ) = await run_blocking(
                    self.hass,
                    _prepare_go2rtc_spawn,
                    self._temp_dir,
                    ffmpeg,
                    cached_profile,
                    self._last_rtsp_port,
                    self._last_webrtc_port,
                )
                self._last_rtsp_port = rtsp_port
                self._last_webrtc_port = webrtc_port
                if cached_profile is None:
                    self._net_profile_cache = (time.monotonic(), list(lan_ips), blocked_ips)
                self._preferred_webrtc_ips = tuple(lan_ips)
                self._blocked_webrtc_ips = blocked_ips

                clean_env = {
                    k: v
                    for k, v in os.environ.items()
                    if k.lower() not in {"http_proxy", "https_proxy", "all_proxy"}
                }
                clean_env.update({
                    "GOMEMLIMIT": "48MiB",
                    "GOGC": "50",
                    "NO_PROXY": "*",
                    "no_proxy": "*",
                })
                self._proc = await asyncio.create_subprocess_exec(
                    binary,
                    "-c",
                    self._cfg_path,
                    cwd=self._temp_dir,
                    env=clean_env,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.PIPE,
                )
                self._stderr_task = asyncio.create_task(self._drain_stderr(self._proc))
                self._session = aiohttp_mod.ClientSession(connector=aiohttp_mod.UnixConnector(path=self._sock_path))

                # Wait briefly for the Unix socket API to respond.
                deadline = time.monotonic() + 3.5
                last_err = ""
                while time.monotonic() < deadline:
                    if self._proc.returncode is not None:
                        if self._stderr_task is not None:
                            with contextlib.suppress(Exception):
                                await asyncio.wait_for(self._stderr_task, timeout=0.2)
                        last_err = "\n".join(self._stderr_tail).strip()
                        break
                    try:
                        async with self._session.get("http://localhost/api", timeout=aiohttp_mod.ClientTimeout(total=0.4)) as r:
                            if r.status == 200:
                                self._started_at = time.time()
                                self._schedule_idle_timer()
                                return self._session, "http://localhost"
                    except Exception as exc:
                        last_err = scrub_media_url(str(exc))
                    await asyncio.sleep(0.005)

                if not last_err and self._stderr_tail:
                    last_err = "\n".join(self._stderr_tail).strip()
                raise HomeAssistantError(f"go2rtc 按需启动失败: {scrub_media_url(last_err) or 'Unix socket timeout'}")
            except BaseException:
                await self._cleanup_process(remove_dir=False)
                raise

    async def async_set_stream(self, stream_id: str, sources: list[str]) -> None:
        aiohttp_mod = _aiohttp()

        src_tuple = tuple(sources)
        session, base_url = await self.ensure_started()
        if self._registered_streams.get(stream_id) == src_tuple:
            return
        q = urlencode([("name", stream_id), *[("src", src) for src in src_tuple]])
        async with session.put(f"{base_url}/api/streams?{q}", timeout=aiohttp_mod.ClientTimeout(total=4.0)) as r:
            if r.status >= 400:
                body = await r.text()
                raise HomeAssistantError(f"go2rtc 注册视频流失败 (HTTP {r.status}): {scrub_media_url(body)}")
        self._registered_streams[stream_id] = src_tuple

    async def async_delete_stream(self, stream_id: str) -> None:
        aiohttp_mod = _aiohttp()

        self._registered_streams.pop(stream_id, None)
        if not self.running or self._session is None or self._session.closed:
            return
        with contextlib.suppress(Exception):
            async with self._session.delete(
                f"http://localhost/api/streams?{urlencode({'src': stream_id})}",
                timeout=aiohttp_mod.ClientTimeout(total=2.0),
            ):
                pass

    async def _read_frame_jpeg(self, session: aiohttp.ClientSession, base_url: str, stream_id: str) -> bytes | None:
        aiohttp_mod = _aiohttp()

        async with session.get(
            f"{base_url}/api/frame.jpeg?{urlencode({'src': stream_id})}",
            timeout=aiohttp_mod.ClientTimeout(total=8.0),
        ) as r:
            if r.status != 200:
                return None
            raw = await read_bounded_response(r, _SNAPSHOT_MAX_BYTES)
            if not raw or len(raw) > _SNAPSHOT_MAX_BYTES:
                return None
            return raw if (raw.startswith(b"\xff\xd8") and b"\xff\xd9" in raw[-32:]) else None

    async def async_get_live_snapshot(self, stream_id: str) -> bytes | None:
        """Fetch a JPEG frame from an already-running registered stream without booting a second stream."""
        if not self.running or self._session is None or self._session.closed:
            return None
        if stream_id not in self._registered_streams:
            return None
        with contextlib.suppress(Exception):
            return await self._read_frame_jpeg(self._session, "http://localhost", stream_id)
        return None

    async def _capture_snapshot_once(self, stream_id: str, src_tuple: tuple[str, ...]) -> bytes | None:
        if self._registered_streams.get(stream_id) == src_tuple:
            live = await self.async_get_live_snapshot(stream_id)
            if live is not None:
                return live
        self.acquire_stream_ref()
        snap_stream_id: str | None = None
        try:
            session, base_url = await self.ensure_started()
            if self._registered_streams.get(stream_id) == src_tuple:
                live = await self.async_get_live_snapshot(stream_id)
                if live is not None:
                    return live
            self._snapshot_seq += 1
            snap_stream_id = f"{stream_id}__snap_{self._snapshot_seq}"
            await self.async_set_stream(snap_stream_id, list(src_tuple))
            return await self._read_frame_jpeg(session, base_url, snap_stream_id)
        finally:
            try:
                if snap_stream_id is not None:
                    delete_task = asyncio.create_task(self.async_delete_stream(snap_stream_id))
                    try:
                        await asyncio.shield(delete_task)
                    except asyncio.CancelledError:
                        delete_task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
                        raise
            finally:
                self.release_stream_ref()

    async def async_get_snapshot(self, stream_id: str, sources: list[str]) -> bytes | None:
        src_tuple = tuple(sources)
        key = (stream_id, src_tuple)
        entry = self._inflight_snaps.get(key)
        if entry is None or entry[0].done():
            task = asyncio.create_task(self._capture_snapshot_once(stream_id, src_tuple))
            entry = [task, 0]
            self._inflight_snaps[key] = entry
            task.add_done_callback(
                lambda t, k=key, e=entry: (
                    self._inflight_snaps.pop(k, None) if self._inflight_snaps.get(k) is e else None,
                    None if t.cancelled() else t.exception(),
                )
            )
        task = entry[0]
        entry[1] += 1
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            if entry[1] <= 1 and not task.done():
                if self._inflight_snaps.get(key) is entry:
                    self._inflight_snaps.pop(key, None)
                task.cancel()
                with contextlib.suppress(BaseException):
                    await asyncio.shield(task)
            raise
        finally:
            entry[1] = max(0, entry[1] - 1)

    async def _cleanup_process(
        self,
        *,
        remove_dir: bool = False,
        reset_refs: bool = False,
        unlink_cfg: bool = True,
    ) -> None:
        self._cancel_idle_timer()
        idle_task, self._idle_task = self._idle_task, None
        if idle_task is not None and idle_task is not asyncio.current_task():
            if not idle_task.done():
                idle_task.cancel()
            elif not idle_task.cancelled():
                idle_task.exception()
        for entry in list(self._inflight_snaps.values()):
            snap_task = entry[0]
            if not snap_task.done():
                snap_task.cancel()
            elif not snap_task.cancelled():
                snap_task.exception()
        self._inflight_snaps.clear()
        sess, self._session = self._session, None
        if sess is not None and not sess.closed:
            with contextlib.suppress(Exception):
                await sess.close()
        proc, self._proc = self._proc, None
        await finish_cleanup(kill_process(proc, terminate_timeout=3.0), grace=4.0)
        stderr_task, self._stderr_task = self._stderr_task, None
        await cancel_and_await(stderr_task)
        sock, self._sock_path = self._sock_path, None
        cfg, self._cfg_path = self._cfg_path, None
        self._started_at = None
        if reset_refs:
            self._active_streams = 0
        self._registered_streams.clear()
        if remove_dir:
            tmp, self._temp_dir = self._temp_dir, None
            if tmp:
                await run_blocking(self.hass, shutil.rmtree, tmp, True)
            elif sock or cfg:
                await run_blocking(self.hass, _unlink_quiet, sock, cfg)
        elif sock or (unlink_cfg and cfg):
            to_unlink = (sock, cfg) if unlink_cfg else (sock,)
            await run_blocking(self.hass, _unlink_quiet, *to_unlink)

    async def async_stop(self) -> None:
        """Stop the supervised go2rtc process cleanly and reclaim all memory/temp files."""
        unsub, self._stop_unsub = self._stop_unsub, None
        if callable(unsub):
            with contextlib.suppress(Exception):
                unsub()
        async with self._start_lock:
            await self._cleanup_process(remove_dir=True, reset_refs=True)

    def status_dict(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "idle_hibernated": not self.running,
            "active_sessions": self._active_streams,
            "idle_ttl_s": int(self.idle_ttl_s),
            "unix_socket": bool(self._sock_path and self.running),
            "started_at": self._started_at,
        }


class UniHomeWebRTCProvider(CameraWebRTCProvider):
    """Home Assistant CameraWebRTCProvider delegating only live sessions to on-demand go2rtc."""
    def __init__(
        self,
        hass: HomeAssistant,
        supervisor: Go2RtcSupervisor,
        *,
        resolve_stream: Callable[..., Awaitable[list[str]]],
        on_close: Callable[[Camera], Awaitable[None]],
        get_image: Callable[[Camera, int | None, int | None], Awaitable[bytes | None]] | None = None,
        get_stream_codecs: Callable[[Camera], tuple[str, ...]] | None = None,
    ) -> None:
        self._hass = hass
        self._supervisor = supervisor
        self._resolve_stream = resolve_stream
        try:
            self._resolve_accepts_offer = len(inspect.signature(resolve_stream).parameters) >= 2
        except (TypeError, ValueError):
            self._resolve_accepts_offer = False
        self._on_close = on_close
        self._get_image = get_image
        self._get_stream_codecs = get_stream_codecs
        self._sessions: dict[str, _ActiveSession] = {}
        self._inflight_sessions: set[str] = set()
        self._inflight_candidates: dict[str, list[Any]] = {}
        self._inflight_streams: dict[str, str] = {}
        self._aborted_sessions: set[str] = set()
        self._opened_streams: set[str] = set()
        self._stream_gen: dict[str, int] = {}
        self._stream_cleaned_gen: dict[str, int] = {}
        self._pending_teardowns: dict[str, int] = {}
        self._teardown_tasks: set[asyncio.Task[None]] = set()

    @property
    def domain(self) -> str:
        return "unihome"
    @callback
    def async_is_supported(self, stream_source: str) -> bool:
        """Accept UniHome virtual URIs always, and standard URIs unless external go2rtc owns them."""
        scheme = str(stream_source or "").partition(":")[0].lower()
        if scheme in _VIRTUAL_SCHEMES:
            return True
        if scheme not in _STANDARD_SCHEMES:
            return False
        try:
            from homeassistant.components.camera.webrtc import DATA_WEBRTC_PROVIDERS

            providers = self._hass.data.get(DATA_WEBRTC_PROVIDERS) or ()
            for p in providers:
                if p is not self and getattr(p, "domain", "") == "go2rtc":
                    return False
        except Exception:
            pass
        return True
    async def async_register_camera(self, camera: Camera) -> None:
        """Handle HA CameraWebRTCProvider camera registration."""
    async def async_unregister_camera(self, camera: Camera) -> None:
        """Handle HA CameraWebRTCProvider camera unregistration."""
    async def async_on_camera_prefs_update(self, camera: Camera) -> None:
        """Handle HA CameraWebRTCProvider camera preference updates."""
    def _stream_in_use(self, stream_id: str, *, exclude_session_id: str | None = None) -> bool:
        """Return True while any other active or non-aborted inflight session targets *stream_id*."""
        if any(
            sid != exclude_session_id and s.stream_id == stream_id
            for sid, s in self._sessions.items()
        ):
            return True
        return any(
            sid != exclude_session_id
            and st_id == stream_id
            and sid not in self._aborted_sessions
            for sid, st_id in self._inflight_streams.items()
        )
    def _begin_stream_teardown(self, stream_id: str) -> int:
        gen = self._stream_gen.get(stream_id, 0)
        self._pending_teardowns[stream_id] = self._pending_teardowns.get(stream_id, 0) + 1
        return gen
    def _finish_stream_teardown(self, stream_id: str) -> None:
        rem = self._pending_teardowns.get(stream_id, 0) - 1
        if rem > 0:
            self._pending_teardowns[stream_id] = rem
            return
        self._pending_teardowns.pop(stream_id, None)
        if not self._stream_in_use(stream_id) and not any(
            st_id == stream_id for st_id in self._inflight_streams.values()
        ):
            if stream_id in self._stream_cleaned_gen:
                self._stream_gen[stream_id] = self._stream_cleaned_gen.pop(stream_id) + 1
            if len(self._stream_gen) > 512:
                for cand_id in list(self._stream_gen):
                    if len(self._stream_gen) <= 512:
                        break
                    if (
                        cand_id != stream_id
                        and cand_id not in self._pending_teardowns
                        and not self._stream_in_use(cand_id)
                    ):
                        self._stream_gen.pop(cand_id, None)
                        self._stream_cleaned_gen.pop(cand_id, None)
    async def handle_async_webrtc_cleanup(
        self,
        stream_id: str,
        camera: Camera,
        ws_client: Any = None,
        *,
        session_id: str | None = None,
        stream_gen: int | None = None,
        ws_unsub: Callable[[], None] | None = None,
    ) -> None:
        if callable(ws_unsub):
            with contextlib.suppress(Exception):
                ws_unsub()
        if ws_client is not None:
            with contextlib.suppress(Exception):
                await ws_client.close()
        still_used = self._stream_in_use(stream_id, exclude_session_id=session_id)
        if still_used:
            return
        cur_gen = self._stream_gen.get(stream_id, 0) if stream_gen is None else stream_gen
        if cur_gen != self._stream_gen.get(stream_id, 0):
            return
        if self._stream_cleaned_gen.get(stream_id) == cur_gen:
            return
        self._stream_cleaned_gen[stream_id] = cur_gen
        self._opened_streams.discard(stream_id)
        try:
            await self._supervisor.async_delete_stream(stream_id)
        finally:
            await self._on_close(camera)

    async def _abort_offer_session(
        self,
        *,
        session_id: str,
        stream_id: str,
        camera: Camera,
        ws_client: Any,
        session_registered: bool,
        cleanup_unregistered: Any,
    ) -> tuple[bool, bool]:
        popped = self._sessions.pop(session_id, None)
        if popped is not None:
            await cancel_and_await(popped.flush_task)
            await self.handle_async_webrtc_cleanup(
                stream_id,
                camera,
                popped.ws_client,
                session_id=session_id,
                ws_unsub=popped.ws_unsub,
            )
            popped.ws_unsub = None
            return True, True
        if not session_registered:
            await cleanup_unregistered(ws_client)
            return False, True
        return False, False

    async def async_handle_async_webrtc_offer(
        self,
        camera: Camera,
        offer_sdp: str,
        session_id: str,
        send_message: WebRTCSendMessage,
    ) -> None:
        """Resolve live stream URL on demand, start go2rtc if hibernated, and negotiate WebRTC."""
        IceInitCls, AnsCls, CandCls, ErrCls = (
            RTCIceCandidateInit,
            HAWebRTCAnswer,
            HAWebRTCCandidate,
            WebRTCError,
        )
        Go2RtcWsClient, Go2RtcAnswer, Go2RtcCandidate, WebRTCOffer, WsError = _get_ws_primitives()
        raw_stream_id = getattr(camera, "unique_id", None) or getattr(camera, "entity_id", None) or f"cam_{id(camera)}"
        stream_id = _STREAM_ID_RE.sub("_", str(raw_stream_id))

        cur_gen = self._stream_gen.get(stream_id, 0)
        if self._stream_cleaned_gen.get(stream_id) == cur_gen:
            cur_gen += 1
            self._stream_gen[stream_id] = cur_gen
            self._stream_cleaned_gen.pop(stream_id, None)
        offer_stream_gen = cur_gen

        self._supervisor.acquire_stream_ref()
        self._inflight_sessions.add(session_id)
        self._inflight_streams[session_id] = stream_id
        self._aborted_sessions.discard(session_id)
        acquired_cleanup = True
        resolved_opened = False
        registered_stream = False
        session_registered = False
        ws_client: Any = None
        prewarm_task: asyncio.Task[tuple[aiohttp.ClientSession, str]] | None = None
        if not getattr(self._supervisor, "running", False) and getattr(self._supervisor, "_binary_override", None) != "":
            prewarm_task = asyncio.create_task(self._supervisor.ensure_started())

        async def _cleanup_if_needed(client: Any = None) -> None:
            if registered_stream or resolved_opened or stream_id in self._opened_streams:
                await self.handle_async_webrtc_cleanup(
                    stream_id,
                    camera,
                    client,
                    session_id=session_id,
                    stream_gen=offer_stream_gen,
                )
            elif client is not None:
                with contextlib.suppress(Exception):
                    await client.close()

        try:
            sources = await (
                self._resolve_stream(camera, offer_sdp)
                if self._resolve_accepts_offer
                else self._resolve_stream(camera)
            )
            resolved_opened = bool(sources)
            if resolved_opened:
                self._opened_streams.add(stream_id)
            if session_id in self._aborted_sessions:
                if prewarm_task is not None:
                    await cancel_and_await(prewarm_task)
                    prewarm_task = None
                await _cleanup_if_needed()
                return
            if not sources:
                if prewarm_task is not None:
                    await cancel_and_await(prewarm_task)
                    prewarm_task = None
                raise HomeAssistantError("摄像头未提供可用视频流地址")

            pt = prewarm_task
            prewarm_task = None
            session, base_url = await (pt if pt is not None else self._supervisor.ensure_started())
            if session_id in self._aborted_sessions:
                await _cleanup_if_needed()
                return

            # Omit ffmpeg fallback producers whenever the camera stream codecs already match client capabilities.
            reg_sources = list(sources)
            codecs = tuple(
                str(c).upper()
                for c in (self._get_stream_codecs(camera) if callable(self._get_stream_codecs) else ())
            )
            core = _native_core()
            if core is not None:
                sdp_info = core.webrtc_analyze_sdp(str(offer_sdp or ""), list(codecs), len(sources))
                need_h264_fallback = bool(sdp_info["need_h264_fallback"])
                need_opus_fallback = bool(sdp_info["need_opus_fallback"])
            else:
                offer_low = str(offer_sdp or "").lower()
                wants_video = (
                    "\nm=video " in offer_low
                    or "\r\nm=video " in offer_low
                    or offer_low.startswith("m=video ")
                )
                wants_audio = (
                    "\nm=audio " in offer_low
                    or "\r\nm=audio " in offer_low
                    or offer_low.startswith("m=audio ")
                )
                need_h264_fallback = (
                    wants_video
                    and "h265/90000" not in offer_low
                    and len(sources) == 1
                    and "H264" not in codecs
                )
                native_audio_ok = (
                    ("PCMA" in codecs and "pcma/8000" in offer_low)
                    or ("PCMU" in codecs and "pcmu/8000" in offer_low)
                    or ("OPUS" in codecs and "opus/48000" in offer_low)
                )
                need_opus_fallback = wants_audio and not native_audio_ok
            if session_id in self._aborted_sessions:
                await _cleanup_if_needed()
                return
            if need_opus_fallback or need_h264_fallback:
                has_ff_fn = getattr(self._supervisor, "async_has_ffmpeg", None)
                has_ff = await has_ff_fn() if callable(has_ff_fn) else bool(getattr(self._supervisor, "_ffmpeg", None))
                if session_id in self._aborted_sessions:
                    await _cleanup_if_needed()
                    return
                if has_ff:
                    q_id = quote(stream_id, safe="")
                    if need_h264_fallback:
                        reg_sources.append(f"ffmpeg:{q_id}#video=h264#query=log_level=error")
                    if need_opus_fallback:
                        reg_sources.append(f"ffmpeg:{q_id}#audio=opus#query=log_level=error")

            reg_map = getattr(self._supervisor, "_registered_streams", None)
            cur_reg = reg_map.get(stream_id) if isinstance(reg_map, dict) else None
            if not (
                cur_reg
                and any(s.stream_id == stream_id for s in self._sessions.values())
                and set(cur_reg).issuperset(reg_sources)
            ):
                await self._supervisor.async_set_stream(stream_id, reg_sources)
                registered_stream = True
                self._opened_streams.add(stream_id)
            if session_id in self._aborted_sessions:
                await _cleanup_if_needed()
                return

            ws_client = Go2RtcWsClient(session, base_url, source=stream_id)
            active_sess = _ActiveSession(
                session_id=session_id,
                stream_id=stream_id,
                camera=camera,
                ws_client=ws_client,
                pending_candidates=[],
            )
            self._sessions[session_id] = active_sess
            session_registered = True
            acquired_cleanup = False

            blocked_ips = getattr(self._supervisor, "_blocked_webrtc_ips", frozenset())
            preferred_ips = getattr(self._supervisor, "_preferred_webrtc_ips", ())

            async def _flush_candidates() -> None:
                try:
                    await asyncio.sleep(_CANDIDATE_DELAY_S)
                    if self._sessions.get(session_id) is not active_sess:
                        return
                    queued = list(active_sess.pending_candidates or ())
                    active_sess.pending_candidates = None
                    core = _native_core()
                    if core is not None and len(preferred_ips) <= 1:
                        raw_cands = [
                            str(getattr(getattr(m, "candidate", None), "candidate", "") or "")
                            for m in queued
                        ]
                        filtered = core.webrtc_filter_sort_candidates(
                            raw_cands,
                            preferred_ips[0] if preferred_ips else None,
                            list(blocked_ips),
                        )
                        for cand_str in filtered:
                            send_message(CandCls(IceInitCls(cand_str)))
                        return
                    queued.sort(
                        key=lambda m: _candidate_sort_key(
                            str(getattr(getattr(m, "candidate", None), "candidate", "") or ""),
                            preferred_ips,
                        )
                    )
                    for cand_msg in queued:
                        send_message(cand_msg)
                except asyncio.CancelledError:
                    return
                except Exception as err:
                    _LOG.debug("UniHome WebRTC candidate flush failed for %s: %s", session_id, err)

            def _spawn_flush_task() -> None:
                task = asyncio.create_task(_flush_candidates())
                task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
                active_sess.flush_task = task

            @callback
            def on_messages(message: Any) -> None:
                if session_id not in self._sessions:
                    return
                if isinstance(message, Go2RtcCandidate):
                    cip = _extract_candidate_ip(message.candidate)
                    if cip and _is_blocked_webrtc_ip(cip, blocked_ips):
                        return
                    cand_msg = CandCls(IceInitCls(message.candidate))
                    if active_sess.pending_candidates is not None:
                        active_sess.pending_candidates.append(cand_msg)
                        if active_sess.answer_sent_at > 0.0 and active_sess.flush_task is None:
                            _spawn_flush_task()
                        return
                    send_message(cand_msg)
                elif isinstance(message, Go2RtcAnswer):
                    active_sess.answer_sent_at = time.monotonic()
                    send_message(AnsCls(message.sdp))
                    if active_sess.pending_candidates is not None and active_sess.flush_task is None:
                        _spawn_flush_task()
                elif isinstance(message, WsError):
                    send_message(ErrCls("unihome_webrtc_offer_failed", scrub_media_url(message.error)))

            unsub_cb = ws_client.subscribe(on_messages)
            if callable(unsub_cb):
                active_sess.ws_unsub = unsub_cb
            config = camera.async_get_webrtc_client_configuration()
            relay_ice = _filter_go2rtc_ice_servers(config.configuration.ice_servers)
            await ws_client.send(WebRTCOffer(offer_sdp, relay_ice))
            while True:
                if session_id in self._aborted_sessions or self._sessions.get(session_id) is not active_sess:
                    break
                early = self._inflight_candidates.pop(session_id, None)
                if not early:
                    break
                for cand in early:
                    if session_id in self._aborted_sessions or self._sessions.get(session_id) is not active_sess:
                        break
                    await ws_client.send(Go2RtcCandidate(getattr(cand, "candidate", cand)))
            self._inflight_sessions.discard(session_id)
            self._inflight_candidates.pop(session_id, None)
        except asyncio.CancelledError:
            did_pop, _ = await self._abort_offer_session(
                session_id=session_id,
                stream_id=stream_id,
                camera=camera,
                ws_client=ws_client,
                session_registered=session_registered,
                cleanup_unregistered=_cleanup_if_needed,
            )
            if did_pop:
                acquired_cleanup = True
            raise
        except HomeAssistantError as err:
            if session_id in self._aborted_sessions:
                if not session_registered:
                    await _cleanup_if_needed(ws_client)
                return
            did_pop, did_clean = await self._abort_offer_session(
                session_id=session_id,
                stream_id=stream_id,
                camera=camera,
                ws_client=ws_client,
                session_registered=session_registered,
                cleanup_unregistered=_cleanup_if_needed,
            )
            if did_pop:
                acquired_cleanup = True
            elif not did_clean:
                return
            send_message(ErrCls("unihome_webrtc_offer_failed", scrub_media_url(str(err))))
        except Exception as err:
            if session_id in self._aborted_sessions:
                if not session_registered:
                    await _cleanup_if_needed(ws_client)
                return
            did_pop, did_clean = await self._abort_offer_session(
                session_id=session_id,
                stream_id=stream_id,
                camera=camera,
                ws_client=ws_client,
                session_registered=session_registered,
                cleanup_unregistered=_cleanup_if_needed,
            )
            if did_pop:
                acquired_cleanup = True
            elif not did_clean:
                return
            _LOG.warning("UniHome WebRTC offer failed for %s: %s", getattr(camera, "entity_id", "?"), scrub_media_url(str(err)))
            send_message(ErrCls("unihome_webrtc_offer_failed", scrub_media_url(str(err)) or type(err).__name__))
        finally:
            await cancel_and_await(prewarm_task)
            self._inflight_sessions.discard(session_id)
            self._inflight_candidates.pop(session_id, None)
            self._inflight_streams.pop(session_id, None)
            self._aborted_sessions.discard(session_id)
            if (
                self._pending_teardowns.get(stream_id, 0) == 0
                and not self._stream_in_use(stream_id)
                and not any(st_id == stream_id for st_id in self._inflight_streams.values())
                and stream_id in self._stream_cleaned_gen
            ):
                self._stream_gen[stream_id] = self._stream_cleaned_gen.pop(stream_id) + 1
            if acquired_cleanup:
                self._supervisor.release_stream_ref()
    async def async_on_webrtc_candidate(
        self, session_id: str, candidate: RTCIceCandidateInit
    ) -> None:
        _, _, Go2RtcCandidate, _, _ = _get_ws_primitives()

        cand_str = str(getattr(candidate, "candidate", "") or "")
        cip = _extract_candidate_ip(cand_str)
        if cip and _is_blocked_webrtc_ip(cip, getattr(self._supervisor, "_blocked_webrtc_ips", frozenset())):
            return
        if session_id in self._inflight_sessions:
            if session_id not in self._aborted_sessions:
                buf = self._inflight_candidates.setdefault(session_id, [])
                if len(buf) < 32:
                    buf.append(candidate)
            return
        sess = self._sessions.get(session_id)
        if sess is not None:
            await sess.ws_client.send(Go2RtcCandidate(candidate.candidate))
    @callback
    def async_close_session(self, session_id: str) -> None:
        sess = self._sessions.pop(session_id, None)
        if sess is not None:
            gen = self._begin_stream_teardown(sess.stream_id)
            spawn = getattr(self._hass, "async_create_task", None) or asyncio.create_task
            task = spawn(self._async_teardown_session(sess, stream_gen=gen))
            if task is not None and hasattr(task, "add_done_callback"):
                self._teardown_tasks.add(task)

                def _on_teardown_done(t: asyncio.Task[None]) -> None:
                    self._teardown_tasks.discard(t)
                    if not t.cancelled():
                        with contextlib.suppress(BaseException):
                            exc = t.exception()
                            if exc is not None:
                                _LOG.debug("UniHome WebRTC teardown failed for %s: %s", session_id, exc)

                task.add_done_callback(_on_teardown_done)
            return
        if session_id in self._inflight_sessions:
            self._aborted_sessions.add(session_id)
    async def _async_teardown_session(
        self,
        sess: _ActiveSession,
        *,
        stream_gen: int | None = None,
    ) -> None:
        owns_pending = stream_gen is not None
        eff_gen = stream_gen if stream_gen is not None else self._begin_stream_teardown(sess.stream_id)
        try:
            await cancel_and_await(sess.flush_task)
            unsub_cb, sess.ws_unsub = sess.ws_unsub, None
            await self.handle_async_webrtc_cleanup(
                sess.stream_id,
                sess.camera,
                sess.ws_client,
                session_id=getattr(sess, "session_id", None),
                stream_gen=eff_gen,
                ws_unsub=unsub_cb,
            )
        finally:
            if owns_pending or stream_gen is None:
                self._finish_stream_teardown(sess.stream_id)
            self._supervisor.release_stream_ref()
    async def async_close_all_sessions(self) -> None:
        """Abort inflight offers and tear down all active WebRTC sessions cleanly."""
        for sid in self._inflight_sessions:
            if sid not in self._sessions:
                self._aborted_sessions.add(sid)
        self._inflight_candidates.clear()
        sessions = list(self._sessions.values())
        self._sessions.clear()
        self._opened_streams.clear()
        pending_td = [t for t in self._teardown_tasks if not t.done()]
        self._teardown_tasks.clear()
        coros = [
            *(
                self._async_teardown_session(sess, stream_gen=self._begin_stream_teardown(sess.stream_id))
                for sess in sessions
            ),
            *pending_td,
        ]
        if coros:
            await asyncio.gather(*coros, return_exceptions=True)
    async def async_get_image(
        self,
        camera: Camera,
        width: int | None = None,
        height: int | None = None,
    ) -> bytes | None:
        if self._get_image is not None:
            return await self._get_image(camera, width, height)
        return None
