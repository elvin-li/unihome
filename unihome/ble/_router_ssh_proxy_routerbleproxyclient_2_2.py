# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'router_ssh_proxy' == '__init__' else _il.import_module('.router_ssh_proxy', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _RouterBleProxyClientSplitMixin2:
    __slots__ = ()

    async def _run_once(self) -> None:
        cfg = self.config
        if cfg.mode == "lan_direct":
            try:
                await self._run_once_lan_direct()
                return
            except _LanDirectFallbackError as exc:
                _LOG.debug(
                    "Router BLE proxy %s lan_direct unavailable (%s); falling back to ssh_tunnel",
                    self.proxy_id,
                    exc,
                )
        ssh_cfg = cfg.to_ssh_config()
        askpass_holder: list[str] = []
        askpass_cancel = threading.Event()
        env: dict[str, str] | None = None
        stream_cmd = _build_stream_sh()
        err_task: asyncio.Task[None] | None = None
        ensured_tap = False
        uploaded_stream = False
        try:
            for _phase in range(4):
                if self._stop_ev.is_set():
                    return
                if (cfg.password or cfg.known_hosts) and not askpass_holder:
                    env = await asyncio.to_thread(
                        _prepare_ssh_env,
                        cfg.password,
                        cfg.known_hosts,
                        askpass_holder,
                        cancel_event=askpass_cancel,
                    )
                    if askpass_holder:
                        self._askpass = askpass_holder[0]
                    if self._stop_ev.is_set():
                        return
                argv = _base_ssh_argv(ssh_cfg, legacy_rsa=self._legacy_rsa) + [
                    f"{cfg.user}@{cfg.host}",
                    stream_cmd,
                ]
                self._err_tail = ""
                if self._spawn_fn is not None:
                    self._proc = await self._spawn_fn(argv, env)
                else:
                    self._proc = await asyncio.create_subprocess_exec(
                        *argv,
                        stdin=asyncio.subprocess.PIPE,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                        env=env,
                    )
                stderr = getattr(self._proc, "stderr", None)
                if stderr is not None and callable(getattr(stderr, "read", None)):
                    err_task = asyncio.create_task(self._drain_stderr(stderr))
                stdout = self._proc.stdout
                assert stdout is not None

                # Wait for the single-line handshake banner ("TAP_READY ..." or "TAP_NOT_READY").
                ready = False
                need_retry_rsa = False
                need_ensure_tap = False
                need_upload_stream = False
                banner_deadline = time.monotonic() + cfg.connect_timeout + 10.0
                while not self._stop_ev.is_set():
                    rem = banner_deadline - time.monotonic()
                    if rem <= 0:
                        raise TimeoutError("router BLE tap startup timeout")
                    raw_line = await asyncio.wait_for(stdout.readline(), timeout=rem)
                    if not raw_line:
                        if err_task is not None:
                            with contextlib.suppress(Exception):
                                await asyncio.wait_for(err_task, timeout=0.5)
                        if not self._legacy_rsa and needs_legacy_rsa(self._err_tail):
                            self._legacy_rsa = True
                            need_retry_rsa = True
                            break
                        raise ConnectionError(self._err_tail.strip() or "ssh stream closed before TAP_READY")
                    text = raw_line.decode("utf-8", "replace").strip()
                    if text == "TAP_NOT_READY":
                        if not ensured_tap:
                            need_ensure_tap = True
                            break
                        raise RuntimeError(text)
                    if text == "STREAM_NOT_READY":
                        if not uploaded_stream:
                            need_upload_stream = True
                            break
                        raise RuntimeError(text)
                    if self._parse_ready_line(text):
                        ready = True
                        break
                    if text in ("NO_TTY", "TAP_START_TIMEOUT") or text.startswith("ERR"):
                        raise RuntimeError(text)
                if need_retry_rsa or need_ensure_tap or need_upload_stream:
                    await self._kill_proc()
                    if err_task is not None:
                        if not err_task.done():
                            err_task.cancel()
                        with contextlib.suppress(asyncio.CancelledError, Exception):
                            await err_task
                        err_task = None
                    if need_ensure_tap:
                        await self._ensure_tap_oneshot()
                        ensured_tap = True
                    if need_upload_stream:
                        await self._upload_stream_oneshot()
                        uploaded_stream = True
                    continue
                if not ready:
                    return
                break
            else:
                raise ConnectionError(self._err_tail.strip() or "router BLE tap handshake retries exhausted")

            # Auth has succeeded once TAP_READY arrived; remove askpass immediately.
            ap, self._askpass = self._askpass, None
            if ap:
                await asyncio.to_thread(_remove_askpass, ap)
            if askpass_holder:
                askpass_holder.clear()

            self.active_mode = "ssh_tunnel"
            self.connected = True
            self._last_pushed_macs = ()
            self.last_error = ""
            self.last_heartbeat_ts = time.monotonic()
            self.push_tracked_macs()

            sub_t = getattr(self._proc, "_transport", None)
            pipe_t = sub_t.get_pipe_transport(1) if sub_t is not None else None
            pipe = pipe_t.get_extra_info("pipe") if pipe_t is not None else None
            fd = -1
            if pipe is not None:
                with contextlib.suppress(Exception):
                    fd = int(pipe.fileno())
            await self._stream_hci(
                stdout,
                pause_transport=pipe_t,
                raw_fd=fd,
                eof_label="ssh stream EOF",
                use_native=self._spawn_fn is None and sys.platform != "win32",
            )
        finally:
            askpass_cancel.set()
            self.connected = False
            self.active_mode = ""
            self._last_pushed_macs = ()
            ap = self._askpass or (askpass_holder[0] if askpass_holder else None)
            self._askpass = None
            if ap:
                await finish_cleanup(asyncio.to_thread(_remove_askpass, ap))
            proc, self._proc = self._proc, None
            await finish_cleanup(self._reap_proc_and_err(proc, err_task), grace=2.5)
    async def _run_loop(self) -> None:
        attempt = 0
        while not self._stop_ev.is_set():
            t0 = time.monotonic()
            try:
                await self._run_once()
                attempt = 0
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                msg = str(exc).strip() or type(exc).__name__
                if not self._legacy_rsa and needs_legacy_rsa(self._err_tail or msg):
                    self._legacy_rsa = True
                    _LOG.debug("Router BLE proxy %s requires legacy ssh-rsa; retrying", self.proxy_id)
                    continue
                self.last_error = msg[:240]
                if (time.monotonic() - t0) > 60.0:
                    attempt = 0
                delay = _BACKOFF_STEPS[min(attempt, len(_BACKOFF_STEPS) - 1)]
                attempt += 1
                _LOG.debug("Router BLE proxy %s disconnected (%s); retry in %.0fs", self.proxy_id, self.last_error, delay)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._stop_ev.wait(), timeout=delay)
    def snapshot(self) -> dict[str, Any]:
        return {
            **self.config.redacted_dict(),
            "connected": self.connected,
            "active_mode": self.active_mode,
            "adv_count": self.adv_count,
            "last_adv_ts": self.last_adv_ts,
            "last_heartbeat_ts": self.last_heartbeat_ts,
            "last_rssi": self.last_rssi,
            "miio_bt_pid": self.miio_bt_pid,
            "reused_tap": self.reused_tap,
            "last_error": self.last_error,
        }
