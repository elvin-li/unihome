# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get("__load_split_active__"):
    from . import go2rtc as _pm
    globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith("__")})


class _UniHomeWebRTCProviderSplitMixin1:
    __slots__ = ()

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
    async def handle_async_webrtc_cleanup(
        self,
        stream_id: str,
        camera: Camera,
        ws_client: Any = None,
        *,
        session_id: str | None = None,
        stream_gen: int | None = None,
    ) -> None:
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
        stream_id = _STREAM_ID_RE.sub("_", str(getattr(camera, "entity_id", "") or f"cam_{id(camera)}"))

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
                    if not prewarm_task.done():
                        prewarm_task.cancel()
                    with contextlib.suppress(BaseException):
                        await prewarm_task
                    prewarm_task = None
                await _cleanup_if_needed()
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

            ws_client.subscribe(on_messages)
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
            popped = self._sessions.pop(session_id, None)
            if popped is not None:
                if popped.flush_task is not None:
                    if not popped.flush_task.done():
                        popped.flush_task.cancel()
                    with contextlib.suppress(BaseException):
                        await popped.flush_task
                await self.handle_async_webrtc_cleanup(stream_id, camera, popped.ws_client, session_id=session_id)
                acquired_cleanup = True
            elif not session_registered:
                await _cleanup_if_needed(ws_client)
            raise
        except HomeAssistantError as err:
            if session_id in self._aborted_sessions:
                if not session_registered:
                    await _cleanup_if_needed(ws_client)
                return
            popped = self._sessions.pop(session_id, None)
            if popped is not None:
                if popped.flush_task is not None:
                    if not popped.flush_task.done():
                        popped.flush_task.cancel()
                    with contextlib.suppress(BaseException):
                        await popped.flush_task
                await self.handle_async_webrtc_cleanup(stream_id, camera, popped.ws_client, session_id=session_id)
                acquired_cleanup = True
            elif not session_registered:
                await _cleanup_if_needed(ws_client)
            else:
                return
            send_message(ErrCls("unihome_webrtc_offer_failed", scrub_media_url(str(err))))
        except Exception as err:
            if session_id in self._aborted_sessions:
                if not session_registered:
                    await _cleanup_if_needed(ws_client)
                return
            popped = self._sessions.pop(session_id, None)
            if popped is not None:
                if popped.flush_task is not None:
                    if not popped.flush_task.done():
                        popped.flush_task.cancel()
                    with contextlib.suppress(BaseException):
                        await popped.flush_task
                await self.handle_async_webrtc_cleanup(stream_id, camera, popped.ws_client, session_id=session_id)
                acquired_cleanup = True
            elif not session_registered:
                await _cleanup_if_needed(ws_client)
            else:
                return
            _LOG.warning("UniHome WebRTC offer failed for %s: %s", getattr(camera, "entity_id", "?"), scrub_media_url(str(err)))
            send_message(ErrCls("unihome_webrtc_offer_failed", scrub_media_url(str(err)) or type(err).__name__))
        finally:
            if prewarm_task is not None:
                if not prewarm_task.done():
                    prewarm_task.cancel()
                with contextlib.suppress(BaseException):
                    await prewarm_task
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
                task.add_done_callback(self._teardown_tasks.discard)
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
            if sess.flush_task is not None:
                if not sess.flush_task.done():
                    sess.flush_task.cancel()
                with contextlib.suppress(BaseException):
                    await sess.flush_task
            await self.handle_async_webrtc_cleanup(
                sess.stream_id,
                sess.camera,
                sess.ws_client,
                session_id=getattr(sess, "session_id", None),
                stream_gen=eff_gen,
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
