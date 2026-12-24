# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get("__load_split_active__"):
    from . import go2rtc as _pm
    globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith("__")})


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
                spawn = getattr(self.hass, "async_create_task", None) if self.hass is not None else None
                (spawn or asyncio.create_task)(self._idle_cleanup())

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
        for entry in list(self._inflight_snaps.values()):
            snap_task = entry[0]
            if not snap_task.done():
                snap_task.cancel()
        self._inflight_snaps.clear()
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
