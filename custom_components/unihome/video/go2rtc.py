"""On-demand Unix-socket go2rtc supervisor and HA CameraWebRTCProvider."""
from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
import contextlib
from dataclasses import dataclass
import inspect
import json
import logging
import os
from pathlib import Path
import re
import shutil
import socket
import sys
import tempfile
import time
from typing import Any
from urllib.parse import quote, urlencode

import aiohttp
from homeassistant import const as _ha_const
from homeassistant.components.camera import Camera
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError

from .._util import run_blocking
from unihome.net.engine import kill_process

EVENT_HOMEASSISTANT_STOP = getattr(_ha_const, "EVENT_HOMEASSISTANT_STOP", "homeassistant_stop")

try:
    from webrtc_models import RTCIceCandidateInit
    from homeassistant.components.camera import (
        CameraWebRTCProvider,
        WebRTCAnswer as HAWebRTCAnswer,
        WebRTCCandidate as HAWebRTCCandidate,
        WebRTCError,
        WebRTCMessage,
        WebRTCSendMessage,
    )
except ImportError:  # offline HA unit-test stubs
    class RTCIceCandidateInit:  # type: ignore[no-redef]
        def __init__(self, candidate: str = "") -> None:
            self.candidate = candidate

    class CameraWebRTCProvider:  # type: ignore[no-redef]
        pass

    @dataclass(frozen=True)
    class HAWebRTCAnswer:  # type: ignore[no-redef]
        answer: str

    @dataclass(frozen=True)
    class HAWebRTCCandidate:  # type: ignore[no-redef]
        candidate: Any

    @dataclass(frozen=True)
    class WebRTCError:  # type: ignore[no-redef]
        code: str
        message: str

    WebRTCMessage = Any  # type: ignore[assignment,misc]
    WebRTCSendMessage = Callable[[Any], None]  # type: ignore[assignment,misc]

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


def scrub_media_url(text: str) -> str:
    """Redact userinfo and query-string secrets inside media URLs before logging or UI display."""
    cleaned = _CRED_RE.sub("://***@", str(text or ""))
    return _QUERY_SECRET_RE.sub(r"\1***", cleaned)


def _pick_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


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
        _unlink_quiet(str(Path(existing) / "go2rtc.sock"), str(Path(existing) / "go2rtc.yaml"))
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


def _write_go2rtc_config(cfg_path: str, sock_path: str, rtsp_port: int, ffmpeg: str | None) -> None:
    lines = [
        "api:",
        '  listen: ""',
        f"  unix_listen: {json.dumps(sock_path)}",
        "rtsp:",
        f'  listen: "127.0.0.1:{rtsp_port}"',
        "webrtc:",
        '  listen: ":0"',
        "  ice_servers: []",
        "hass:",
        '  config: ""',
        "log:",
        '  level: "warn"',
    ]
    if ffmpeg:
        lines.extend(["ffmpeg:", f"  bin: {json.dumps(ffmpeg)}"])
    body = ("\n".join(lines) + "\n").encode("utf-8")
    fd = os.open(cfg_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, body)
    finally:
        os.close(fd)
    with contextlib.suppress(OSError):
        os.chmod(cfg_path, 0o600)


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
        self._closed = False

    def subscribe(self, cb: Callable[[Any], None]) -> None:
        self._cb = cb

    async def _ensure_connected(self) -> aiohttp.ClientWebSocketResponse:
        if self._ws is None or self._ws.closed:
            self._ws = await self._session.ws_connect(self._ws_url, params={"src": self._source})
            if self._rx_task is None or self._rx_task.done():
                self._rx_task = asyncio.create_task(self._recv_loop())
        return self._ws

    async def _recv_loop(self) -> None:
        ws = self._ws
        if ws is None:
            return
        try:
            async for msg in ws:
                if self._closed or self._cb is None:
                    break
                if msg.type != aiohttp.WSMsgType.TEXT:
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
        if self._rx_task is not None and not self._rx_task.done():
            self._rx_task.cancel()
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
        self.idle_ttl_s = max(15.0, float(idle_ttl_s))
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
        self._active_streams: int = 0
        self._started_at: float | None = None
        self._stop_unsub: Callable[[], None] | None = None
        self._registered_streams: dict[str, tuple[str, ...]] = {}

    def attach_stop_listener(self) -> None:
        if self._stop_unsub is not None or self.hass is None:
            return
        bus = getattr(self.hass, "bus", None)
        listen = getattr(bus, "async_listen_once", None)
        if callable(listen):
            async def _on_stop(_ev: Any) -> None:
                self._stop_unsub = None
                await self.async_stop()

            self._stop_unsub = listen(EVENT_HOMEASSISTANT_STOP, _on_stop)

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    @property
    def active_count(self) -> int:
        return self._active_streams

    @property
    def socket_path(self) -> str | None:
        return self._sock_path if self.running else None

    @property
    def client_session(self) -> aiohttp.ClientSession | None:
        return self._session

    async def _resolve_binaries(self) -> tuple[str | None, str | None]:
        def _locate_go2rtc() -> str | None:
            return _find_binary("go2rtc", ("/opt/homebrew/bin/go2rtc", "/usr/local/bin/go2rtc", "/usr/bin/go2rtc"))

        def _locate_ffmpeg() -> str | None:
            return _find_binary("ffmpeg", ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg", "/usr/bin/ffmpeg"))

        if self._binary is None:
            self._binary = self._binary_override if self._binary_override is not None else await run_blocking(self.hass, _locate_go2rtc)
        if self._ffmpeg is None and not self._ffmpeg_checked:
            self._ffmpeg = self._ffmpeg_override if self._ffmpeg_override is not None else await run_blocking(self.hass, _locate_ffmpeg)
            self._ffmpeg_checked = True
        return self._binary, self._ffmpeg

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

    def _cancel_idle_timer(self) -> None:
        if self._idle_handle is not None:
            self._idle_handle.cancel()
            self._idle_handle = None

    def _schedule_idle_timer(self) -> None:
        self._cancel_idle_timer()
        if self._active_streams > 0 or not self.running or self.hass is None:
            return
        loop = asyncio.get_running_loop()

        def _fire() -> None:
            self._idle_handle = None
            if self._active_streams <= 0 and self.running:
                spawn = getattr(self.hass, "async_create_task", None) or asyncio.create_task
                spawn(self._idle_cleanup())

        self._idle_handle = loop.call_later(self.idle_ttl_s, _fire)

    async def _idle_cleanup(self) -> None:
        async with self._start_lock:
            if self._active_streams > 0 or not self.running:
                return
            await self._cleanup_process(remove_dir=False)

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
                text = line.decode("utf-8", errors="ignore").rstrip()
                if text:
                    self._stderr_tail.append(text)
        except asyncio.CancelledError:
            return
        except Exception:
            return

    async def ensure_started(self) -> tuple[aiohttp.ClientSession, str]:
        """Boot go2rtc on a private Unix socket on demand (<100 ms) and return HTTP client session."""
        self._cancel_idle_timer()
        if self.running and self._session is not None and not self._session.closed:
            if self._active_streams == 0:
                self._schedule_idle_timer()
            return self._session, "http://localhost"

        async with self._start_lock:
            if self.running and self._session is not None and not self._session.closed:
                if self._active_streams == 0:
                    self._schedule_idle_timer()
                return self._session, "http://localhost"

            binary, ffmpeg = await self._resolve_binaries()
            if not binary:
                raise HomeAssistantError("未检测到 go2rtc 可执行文件，请先安装 go2rtc（例如 brew install go2rtc）")

            await self._cleanup_process(remove_dir=False)
            self._registered_streams.clear()
            self._stderr_tail.clear()

            try:
                self._temp_dir = await run_blocking(self.hass, _prepare_sock_dir, self._temp_dir)
                self._sock_path = str(Path(self._temp_dir) / "go2rtc.sock")
                self._cfg_path = str(Path(self._temp_dir) / "go2rtc.yaml")
                rtsp_port = await run_blocking(self.hass, _pick_loopback_port)
                await run_blocking(self.hass, _write_go2rtc_config, self._cfg_path, self._sock_path, rtsp_port, ffmpeg)

                self._proc = await asyncio.create_subprocess_exec(
                    binary,
                    "-c",
                    self._cfg_path,
                    cwd=self._temp_dir,
                    env={**os.environ, "GOMEMLIMIT": "48MiB", "GOGC": "50"},
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.PIPE,
                )
                self._stderr_task = asyncio.create_task(self._drain_stderr(self._proc))
                self._session = aiohttp.ClientSession(connector=aiohttp.UnixConnector(path=self._sock_path))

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
                        async with self._session.get("http://localhost/api", timeout=aiohttp.ClientTimeout(total=0.4)) as r:
                            if r.status == 200:
                                self._started_at = time.time()
                                self._schedule_idle_timer()
                                return self._session, "http://localhost"
                    except Exception as exc:
                        last_err = str(exc)
                    await asyncio.sleep(0.005)

                if not last_err and self._stderr_tail:
                    last_err = "\n".join(self._stderr_tail).strip()
                raise HomeAssistantError(f"go2rtc 按需启动失败: {last_err or 'Unix socket timeout'}")
            except BaseException:
                await self._cleanup_process(remove_dir=False)
                raise

    async def async_set_stream(self, stream_id: str, sources: list[str]) -> None:
        src_tuple = tuple(sources)
        session, base_url = await self.ensure_started()
        if self._registered_streams.get(stream_id) == src_tuple:
            return
        q = urlencode([("name", stream_id), *[("src", src) for src in src_tuple]])
        async with session.put(f"{base_url}/api/streams?{q}", timeout=aiohttp.ClientTimeout(total=4.0)) as r:
            if r.status >= 400:
                body = await r.text()
                raise HomeAssistantError(f"go2rtc 注册视频流失败 (HTTP {r.status}): {scrub_media_url(body)}")
        self._registered_streams[stream_id] = src_tuple

    async def async_delete_stream(self, stream_id: str) -> None:
        self._registered_streams.pop(stream_id, None)
        if not self.running or self._session is None or self._session.closed:
            return
        with contextlib.suppress(Exception):
            async with self._session.delete(
                f"http://localhost/api/streams?{urlencode({'src': stream_id})}",
                timeout=aiohttp.ClientTimeout(total=2.0),
            ):
                pass

    async def _read_frame_jpeg(self, session: aiohttp.ClientSession, base_url: str, stream_id: str) -> bytes | None:
        async with session.get(
            f"{base_url}/api/frame.jpeg?{urlencode({'src': stream_id})}",
            timeout=aiohttp.ClientTimeout(total=8.0),
        ) as r:
            if r.status != 200:
                return None
            content = getattr(r, "content", None)
            if content is not None and callable(getattr(content, "read", None)):
                data = await content.read(_SNAPSHOT_MAX_BYTES + 1)
            else:
                data = await r.read()
            if not isinstance(data, (bytes, bytearray)) or len(data) > _SNAPSHOT_MAX_BYTES:
                return None
            raw = bytes(data)
            return raw if raw.startswith(b"\xff\xd8") else None

    async def async_get_live_snapshot(self, stream_id: str) -> bytes | None:
        """Fetch a JPEG frame from an already-running registered stream without booting a second stream."""
        if not self.running or self._session is None or self._session.closed:
            return None
        if stream_id not in self._registered_streams:
            return None
        with contextlib.suppress(Exception):
            return await self._read_frame_jpeg(self._session, "http://localhost", stream_id)
        return None

    async def async_get_snapshot(self, stream_id: str, sources: list[str]) -> bytes | None:
        session, base_url = await self.ensure_started()
        self.acquire_stream_ref()
        try:
            await self.async_set_stream(stream_id, sources)
            return await self._read_frame_jpeg(session, base_url, stream_id)
        finally:
            await self.async_delete_stream(stream_id)
            self.release_stream_ref()

    async def _cleanup_process(self, *, remove_dir: bool = False) -> None:
        self._cancel_idle_timer()
        sess, self._session = self._session, None
        if sess is not None and not sess.closed:
            with contextlib.suppress(Exception):
                await sess.close()
        proc, self._proc = self._proc, None
        await kill_process(proc, terminate_timeout=3.0)
        stderr_task, self._stderr_task = self._stderr_task, None
        if stderr_task is not None:
            if not stderr_task.done():
                stderr_task.cancel()
            with contextlib.suppress(BaseException):
                await stderr_task
        sock, self._sock_path = self._sock_path, None
        cfg, self._cfg_path = self._cfg_path, None
        self._started_at = None
        self._registered_streams.clear()
        if remove_dir:
            tmp, self._temp_dir = self._temp_dir, None
            if tmp:
                await run_blocking(self.hass, shutil.rmtree, tmp, True)
        elif sock or cfg:
            await run_blocking(self.hass, _unlink_quiet, sock, cfg)

    async def async_stop(self) -> None:
        """Stop the supervised go2rtc process cleanly and reclaim all memory/temp files."""
        unsub, self._stop_unsub = self._stop_unsub, None
        if callable(unsub):
            with contextlib.suppress(Exception):
                unsub()
        async with self._start_lock:
            await self._cleanup_process(remove_dir=True)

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
        self._resolve_accepts_offer = len(inspect.signature(resolve_stream).parameters) >= 2
        self._on_close = on_close
        self._get_image = get_image
        self._get_stream_codecs = get_stream_codecs
        self._sessions: dict[str, _ActiveSession] = {}
        self._inflight_sessions: set[str] = set()
        self._aborted_sessions: set[str] = set()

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
            from homeassistant.components.camera import async_register_webrtc_provider as _reg  # noqa: F401
        except ImportError:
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

    async def handle_async_webrtc_cleanup(self, stream_id: str, camera: Camera, ws_client: Any = None) -> None:
        if ws_client is not None:
            with contextlib.suppress(Exception):
                await ws_client.close()
        still_used = any(s.stream_id == stream_id for s in self._sessions.values())
        if not still_used:
            await self._supervisor.async_delete_stream(stream_id)
            await self._on_close(camera)

    async def async_handle_async_webrtc_offer(
        self,
        camera: Camera,
        offer_sdp: str,
        session_id: str,
        send_message: WebRTCSendMessage,
    ) -> None:
        """Resolve live stream URL on demand, start go2rtc if hibernated, and negotiate WebRTC."""
        Go2RtcWsClient, Go2RtcAnswer, Go2RtcCandidate, WebRTCOffer, WsError = _get_ws_primitives()
        stream_id = _STREAM_ID_RE.sub("_", str(getattr(camera, "entity_id", "") or f"cam_{id(camera)}"))

        self._supervisor.acquire_stream_ref()
        self._inflight_sessions.add(session_id)
        self._aborted_sessions.discard(session_id)
        acquired_cleanup = True
        resolved_opened = False
        registered_stream = False
        ws_client: Any = None
        prewarm_task: asyncio.Task[tuple[aiohttp.ClientSession, str]] | None = None
        if not getattr(self._supervisor, "running", False) and getattr(self._supervisor, "_binary_override", None) != "":
            prewarm_task = asyncio.create_task(self._supervisor.ensure_started())
        try:
            sources = await (
                self._resolve_stream(camera, offer_sdp)
                if self._resolve_accepts_offer
                else self._resolve_stream(camera)
            )
            resolved_opened = bool(sources)
            if session_id in self._aborted_sessions:
                if prewarm_task is not None:
                    if not prewarm_task.done():
                        prewarm_task.cancel()
                    with contextlib.suppress(BaseException):
                        await prewarm_task
                    prewarm_task = None
                if resolved_opened:
                    await self._on_close(camera)
                return
            if not sources:
                if prewarm_task is not None:
                    if not prewarm_task.done():
                        prewarm_task.cancel()
                    with contextlib.suppress(BaseException):
                        await prewarm_task
                    prewarm_task = None
                raise HomeAssistantError("摄像头未提供可用视频流地址")

            pt = prewarm_task
            prewarm_task = None
            session, base_url = await (pt if pt is not None else self._supervisor.ensure_started())
            if session_id in self._aborted_sessions:
                await self._on_close(camera)
                return

            # Omit ffmpeg fallback producers whenever the camera stream codecs already match client capabilities.
            reg_sources = list(sources)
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
            codecs = tuple(
                str(c).upper()
                for c in (self._get_stream_codecs(camera) if callable(self._get_stream_codecs) else ())
            )
            need_h264_fallback = (
                wants_video
                and "h265/90000" not in offer_low
                and len(sources) == 1
                and "H264" not in codecs
            )
            native_g711_audio = ("PCMA" in codecs and "pcma/8000" in offer_low) or (
                "PCMU" in codecs and "pcmu/8000" in offer_low
            )
            need_opus_fallback = wants_audio and not native_g711_audio
            has_ff_fn = getattr(self._supervisor, "async_has_ffmpeg", None)
            has_ff = await has_ff_fn() if callable(has_ff_fn) else bool(getattr(self._supervisor, "_ffmpeg", None))
            if (need_opus_fallback or need_h264_fallback) and has_ff:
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
            if session_id in self._aborted_sessions:
                await self.handle_async_webrtc_cleanup(stream_id, camera)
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
            acquired_cleanup = False

            async def _flush_candidates() -> None:
                try:
                    await asyncio.sleep(_CANDIDATE_DELAY_S)
                    if self._sessions.get(session_id) is not active_sess:
                        return
                    queued = list(active_sess.pending_candidates or ())
                    active_sess.pending_candidates = None
                    for cand_msg in queued:
                        send_message(cand_msg)
                except asyncio.CancelledError:
                    return

            @callback
            def on_messages(message: Any) -> None:
                if session_id not in self._sessions:
                    return
                if isinstance(message, Go2RtcCandidate):
                    cand_msg = HAWebRTCCandidate(RTCIceCandidateInit(message.candidate))
                    if active_sess.pending_candidates is not None:
                        active_sess.pending_candidates.append(cand_msg)
                        if active_sess.answer_sent_at > 0.0 and active_sess.flush_task is None:
                            active_sess.flush_task = asyncio.create_task(_flush_candidates())
                        return
                    send_message(cand_msg)
                elif isinstance(message, Go2RtcAnswer):
                    active_sess.answer_sent_at = time.monotonic()
                    send_message(HAWebRTCAnswer(message.sdp))
                    if active_sess.pending_candidates is not None and active_sess.flush_task is None:
                        active_sess.flush_task = asyncio.create_task(_flush_candidates())
                elif isinstance(message, WsError):
                    send_message(WebRTCError("unihome_webrtc_offer_failed", scrub_media_url(message.error)))

            ws_client.subscribe(on_messages)
            config = camera.async_get_webrtc_client_configuration()
            await ws_client.send(WebRTCOffer(offer_sdp, config.configuration.ice_servers))
        except HomeAssistantError as err:
            if session_id in self._aborted_sessions:
                if registered_stream or resolved_opened:
                    await self.handle_async_webrtc_cleanup(stream_id, camera, ws_client)
                return
            popped = self._sessions.pop(session_id, None)
            if popped is not None:
                if popped.flush_task is not None and not popped.flush_task.done():
                    popped.flush_task.cancel()
                await self.handle_async_webrtc_cleanup(stream_id, camera, popped.ws_client)
                acquired_cleanup = True
            send_message(WebRTCError("unihome_webrtc_offer_failed", scrub_media_url(str(err))))
        except Exception as err:
            if session_id in self._aborted_sessions:
                if registered_stream or resolved_opened:
                    await self.handle_async_webrtc_cleanup(stream_id, camera, ws_client)
                return
            popped = self._sessions.pop(session_id, None)
            if popped is not None:
                if popped.flush_task is not None and not popped.flush_task.done():
                    popped.flush_task.cancel()
                await self.handle_async_webrtc_cleanup(stream_id, camera, popped.ws_client)
                acquired_cleanup = True
            _LOG.warning("UniHome WebRTC offer failed for %s: %s", getattr(camera, "entity_id", "?"), scrub_media_url(str(err)))
            send_message(WebRTCError("unihome_webrtc_offer_failed", scrub_media_url(str(err)) or type(err).__name__))
        finally:
            if prewarm_task is not None:
                if not prewarm_task.done():
                    prewarm_task.cancel()
                with contextlib.suppress(BaseException):
                    await prewarm_task
            self._inflight_sessions.discard(session_id)
            self._aborted_sessions.discard(session_id)
            if acquired_cleanup:
                self._supervisor.release_stream_ref()

    async def async_on_webrtc_candidate(
        self, session_id: str, candidate: RTCIceCandidateInit
    ) -> None:
        _, _, Go2RtcCandidate, _, _ = _get_ws_primitives()

        sess = self._sessions.get(session_id)
        if sess is not None:
            await sess.ws_client.send(Go2RtcCandidate(candidate.candidate))

    @callback
    def async_close_session(self, session_id: str) -> None:
        sess = self._sessions.pop(session_id, None)
        if sess is not None:
            spawn = getattr(self._hass, "async_create_task", None) or asyncio.create_task
            spawn(self._async_teardown_session(sess))
            return
        if session_id in self._inflight_sessions:
            self._aborted_sessions.add(session_id)

    async def _async_teardown_session(self, sess: _ActiveSession) -> None:
        try:
            if sess.flush_task is not None and not sess.flush_task.done():
                sess.flush_task.cancel()
            with contextlib.suppress(Exception):
                await sess.ws_client.close()
            # Only drop the producer if no other active WebRTC viewer watches the same camera.
            still_used = any(s.stream_id == sess.stream_id for s in self._sessions.values())
            if not still_used:
                await self._supervisor.async_delete_stream(sess.stream_id)
                await self._on_close(sess.camera)
        finally:
            self._supervisor.release_stream_ref()

    async def async_get_image(
        self,
        camera: Camera,
        width: int | None = None,
        height: int | None = None,
    ) -> bytes | None:
        if self._get_image is not None:
            return await self._get_image(camera, width, height)
        return None
