# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get("__load_split_active__"):
    from . import go2rtc as _pm
    globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith("__")})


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
    for probe_dst in ("192.168.1.1", "192.168.0.1", "10.0.0.1", "172.16.0.1"):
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
    fd = os.open(cfg_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, body)
    finally:
        os.close(fd)
    with contextlib.suppress(OSError):
        os.chmod(cfg_path, 0o600)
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
        [f"127.0.0.1:{webrtc_port}", *[f"{ip}:{webrtc_port}" for ip in lan_ips]]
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

    def subscribe(self, cb: Callable[[Any], None]) -> None:
        self._cb = cb

    async def _ensure_connected(self) -> aiohttp.ClientWebSocketResponse:
        if self._ws is not None and not self._ws.closed:
            return self._ws
        async with self._connect_lock:
            if self._ws is None or self._ws.closed:
                self._ws = await self._session.ws_connect(self._ws_url, params={"src": self._source})
                if self._rx_task is None or self._rx_task.done():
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
        rx_task, self._rx_task = self._rx_task, None
        if rx_task is not None:
            if not rx_task.done():
                rx_task.cancel()
            with contextlib.suppress(BaseException):
                await rx_task
        if self._ws is not None and not self._ws.closed:
            with contextlib.suppress(Exception):
                await self._ws.close()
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
