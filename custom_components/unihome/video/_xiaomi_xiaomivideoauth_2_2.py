# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get("__load_split_active__"):
    from . import xiaomi as _pm
    globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith("__")})


class _XiaomiVideoAuthSplitMixin2:
    __slots__ = ()

    async def async_build_live_p2p_url(
        self,
        *,
        did: str,
        model: str,
        host: str = "",
        p2p_start_action: tuple[int, int] | None = None,
        is_battery: bool | None = None,
    ) -> str:
        """Wake battery cateye/lock on demand and mint an ephemeral X25519 ``xiaomi://`` URL."""
        battery_model = is_battery_p2p_model(model) or bool(is_battery)
        if battery_model:
            await self._async_wake_p2p_device(did, p2p_start_action)

        pub_hex, priv_hex = generate_x25519_keypair_hex()
        max_attempts = 18
        miss: dict[str, Any] | None = None
        woke_attempts = 0
        legacy_fallback = False

        for attempt in range(max_attempts):
            try:
                async with asyncio.timeout(5.0):
                    miss = await self._post_plain(
                        "/v2/device/miss_get_vendor",
                        {"app_pubkey": pub_hex, "did": did, "support_vendors": "TUTK_CS2_MTP"},
                    )
                woke_attempts = attempt
                break
            except TimeoutError:
                if attempt + 1 < max_attempts:
                    if (attempt == 0 and not battery_model) or attempt in (6, 12):
                        await self._async_wake_p2p_device(did, p2p_start_action)
                    await asyncio.sleep(self._wake_retry_interval_s)
                    continue
                raise
            except CloudError as err:
                if "no available vendor support" in str(err).lower() or err.code == -8 or "-8" in str(err):
                    legacy_fallback = True
                    break
                if _is_transient_p2p_wake_error(err) and attempt + 1 < max_attempts:
                    if (attempt == 0 and not battery_model) or attempt in (6, 12):
                        await self._async_wake_p2p_device(did, p2p_start_action)
                    await asyncio.sleep(self._wake_retry_interval_s)
                    continue
                raise

        if not legacy_fallback and miss is not None:
            if woke_attempts > 0 and self._post_wake_settle_s > 0:
                await asyncio.sleep(self._post_wake_settle_s)
            vendor = miss.get("vendor") if isinstance(miss.get("vendor"), Mapping) else {}
            v_params = vendor.get("vendor_params") if isinstance(vendor.get("vendor_params"), Mapping) else {}
            return build_xiaomi_p2p_url(
                host=host,
                did=did,
                model=model,
                vendor_id=vendor.get("vendor", 0),
                uid=str(v_params.get("p2p_id") or ""),
                client_public=pub_hex,
                client_private=priv_hex,
                device_public=str(miss.get("public_key") or ""),
                sign=str(miss.get("sign") or ""),
            )

        async with asyncio.timeout(5.0):
            leg = await self._post_plain(
                "/device/devicepass",
                {"did": did, "toSignAppData": pub_hex},
            )
        return build_xiaomi_p2p_url(
            host=host,
            did=did,
            model=model,
            uid=str(leg.get("p2p_id") or ""),
            client_public=pub_hex,
            client_private=priv_hex,
            device_public=str(leg.get("p2p_dev_public_key") or ""),
            sign=str(leg.get("signForAppData") or ""),
            password=str(leg.get("password") or ""),
        )
    async def async_stop_p2p_stream(
        self,
        *,
        did: str,
        stop_action: tuple[int, int] | None = None,
    ) -> None:
        """Ask battery cateye/lock to stop P2P streaming so it returns to deep sleep."""
        if stop_action is None:
            return
        siid, aiid = stop_action
        api = await self.async_get_api()
        if api is not None:
            with contextlib.suppress(Exception):
                async with asyncio.timeout(3.0):
                    await self._post_plain(
                        "/miotspec/action",
                        {"params": {"did": did, "siid": int(siid), "aiid": int(aiid), "in": []}},
                    )
            return
        if self.runtime is None:
            return
        with contextlib.suppress(Exception):
            async with asyncio.timeout(3.0):
                await self.runtime.async_action(did, siid, aiid, ())
    async def async_get_cloud_event_still(self, did: str, model: str, *, force: bool = False) -> bytes | None:
        """Fetch latest motion/doorbell thumbnail from smartcamera cloud without waking device."""
        did_s = str(did or "").strip()
        if not did_s:
            return None
        if not self.is_ready() and self._no_dedicated_token:
            return None
        if force:
            self.invalidate_still(did_s)
        else:
            hit, cached_val = self._still.get(did_s, time.monotonic())
            if hit:
                return cached_val
        inflight = self._still_inflight.get(did_s)
        if inflight is not None and not inflight.done():
            return await asyncio.shield(inflight)
        gen = self._still.current_gen(did_s)
        task = asyncio.create_task(self._async_fetch_cloud_event_still(did_s, model, gen=gen))
        self._still.track_task(did_s, task)
        return await asyncio.shield(task)
    async def _async_fetch_cloud_event_still(
        self,
        did: str,
        model: str,
        *,
        gen: int | None = None,
    ) -> bytes | None:
        now = time.monotonic()
        if gen is None:
            gen = self._still_gen.get(did, 0)
        api = await self.async_get_api()
        if api is None:
            return None
        ep = self._endpoints()
        base = ep.smartcamera_api_base
        end_ms = int(time.time() * 1000) + 60_000
        begin_ms = max(0, end_ms - 30 * 86_400_000)
        try:
            async with asyncio.timeout(5.0):
                res = await self._post_plain(
                    "/common/app/get/eventlist",
                    {
                        "did": did,
                        "model": model,
                        "doorBell": is_battery_p2p_model(model),
                        "eventType": "Default",
                        "needMerge": True,
                        "sortType": "DESC",
                        "region": ep.region.upper(),
                        "language": "zh_CN",
                        "beginTime": begin_ms,
                        "endTime": end_ms,
                        "limit": 2,
                    },
                    base_url=base,
                    method="GET",
                )
        except Exception as err:
            _LOG.debug("smartcamera eventlist unavailable for %s (%s)", did, type(err).__name__)
            self._cache_still_if_current(did, None, now, gen)
            return None

        events = res.get("thirdPartPlayUnits") or res.get("eventList") or res.get("list") or []
        if not isinstance(events, list) or not events or not isinstance(events[0], Mapping):
            self._cache_still_if_current(did, None, now, gen)
            return None
        ev = events[0]
        file_id = str(ev.get("fileId") or "").strip()
        sto_id = str(ev.get("imgStoreId") or "").strip()
        if file_id and sto_id:
            plain = await self._download_encrypted_still(api, ep, did, file_id, sto_id)
            if plain is not None:
                self._cache_still_if_current(did, plain, now, gen)
                return plain

        img_url = str(ev.get("imgStoreUrl") or ev.get("picUrl") or "").strip()
        if not img_url or not img_url.startswith("https://") or not _is_allowed_xiaomi_url(img_url, ep):
            self._cache_still_if_current(did, None, now, gen)
            return None
        from homeassistant.helpers.aiohttp_client import async_get_clientsession

        try:
            sess = async_get_clientsession(self.hass)
            cur_url = img_url
            async with asyncio.timeout(5.0):
                for _ in range(4):
                    if not cur_url.startswith("https://") or not _is_allowed_xiaomi_url(cur_url, ep):
                        self._cache_still_if_current(did, None, now, gen)
                        return None
                    async with sess.get(cur_url, allow_redirects=False) as resp:
                        if 300 <= resp.status < 400:
                            loc = resp.headers.get("Location")
                            if not loc:
                                self._cache_still_if_current(did, None, now, gen)
                                return None
                            cur_url = urljoin(cur_url, loc)
                            continue
                        if resp.status != 200:
                            self._cache_still_if_current(did, None, now, gen)
                            return None
                        ctype = str(resp.headers.get("Content-Type") or "").lower()
                        if ctype and not ctype.startswith("image/"):
                            self._cache_still_if_current(did, None, now, gen)
                            return None
                        data = await read_bounded_response(resp, _EVENT_STILL_MAX_BYTES)
                        if (
                            isinstance(data, (bytes, bytearray))
                            and len(data) <= _EVENT_STILL_MAX_BYTES
                            and data.startswith((b"\xff\xd8", b"\x89PNG"))
                        ):
                            raw = bytes(data)
                            self._cache_still_if_current(did, raw, now, gen)
                            return raw
                        break
        except Exception as err:
            _LOG.debug("smartcamera event thumbnail download failed (%s)", type(err).__name__)
        self._cache_still_if_current(did, None, now, gen)
        return None
    async def async_list_cloud_events(
        self,
        did: str,
        model: str,
        *,
        begin_ms: int | None = None,
        end_ms: int | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """List recent SmartCamera cloud events without waking battery devices."""
        did_s = str(did or "").strip()
        model_s = str(model or "").strip()
        if not did_s:
            return []
        api = await self.async_get_api()
        if api is None:
            return []
        ep = self._endpoints()
        eff_end = int(end_ms) if end_ms is not None else int(time.time() * 1000) + 60_000
        eff_begin = max(0, int(begin_ms)) if begin_ms is not None else max(0, eff_end - 86_400_000)
        eff_limit = max(1, min(int(limit), 50))
        async with asyncio.timeout(8.0):
            res = await self._post_plain(
                "/common/app/get/eventlist",
                {
                    "did": did_s,
                    "model": model_s,
                    "doorBell": is_battery_p2p_model(model_s),
                    "eventType": "Default",
                    "needMerge": True,
                    "sortType": "DESC",
                    "region": ep.region.upper(),
                    "language": "zh_CN",
                    "beginTime": eff_begin,
                    "endTime": eff_end,
                    "limit": eff_limit,
                },
                base_url=ep.smartcamera_api_base,
                method="GET",
            )
        raw_events = res.get("thirdPartPlayUnits") or res.get("eventList") or res.get("list") or []
        if not isinstance(raw_events, list):
            return []
        out: list[dict[str, Any]] = []
        for ev in raw_events:
            if not isinstance(ev, Mapping):
                continue
            file_id = str(ev.get("fileId") or "").strip()
            if not file_id:
                continue
            is_over = True
            raw_extra = ev.get("extraInfo")
            if isinstance(raw_extra, str) and raw_extra.strip():
                with contextlib.suppress(ValueError, TypeError):
                    extra_obj = json.loads(raw_extra)
                    if isinstance(extra_obj, Mapping) and "is_over" in extra_obj:
                        is_over = bool(int(extra_obj["is_over"]))
            elif isinstance(raw_extra, Mapping) and "is_over" in raw_extra:
                with contextlib.suppress(ValueError, TypeError):
                    is_over = bool(int(raw_extra["is_over"]))
            try:
                create_ms = int(ev.get("createTime") or 0)
            except (TypeError, ValueError):
                create_ms = 0
            try:
                dur_s = max(0.0, float(ev.get("duration") or 0.0))
            except (TypeError, ValueError):
                dur_s = 0.0
            try:
                exp_ms = int(ev.get("expireTime") or 0)
            except (TypeError, ValueError):
                exp_ms = 0
            out.append({
                "did": did_s,
                "model": model_s,
                "file_id": file_id,
                "img_store_id": str(ev.get("imgStoreId") or "").strip(),
                "event_type": str(ev.get("eventType") or "").strip() or "Event",
                "create_time_ms": create_ms,
                "duration_s": dur_s,
                "is_alarm": bool(ev.get("isAlarm", True)),
                "is_over": is_over,
                "expire_time_ms": exp_ms,
            })
        return out
    async def async_fetch_cloud_event_m3u8(
        self,
        did: str,
        model: str,
        file_id: str,
        *,
        is_alarm: bool = True,
        video_codec: str = "H264",
    ) -> str | None:
        """Fetch the SmartCamera HLS ``.m3u8`` playlist text for *file_id*."""
        did_s = str(did or "").strip()
        fid_s = str(file_id or "").strip()
        if not did_s or not fid_s:
            return None
        api = await self.async_get_api()
        if api is None:
            return None
        ep = self._endpoints()
        tok_fn = getattr(getattr(api, "auth", None), "session_token", None)
        tok = await tok_fn() if callable(tok_fn) else {}
        svc_tok = str((tok or {}).get("service_token") or "")
        async with asyncio.timeout(10.0):
            raw = await self._post_plain(
                "/common/app/m3u8",
                {
                    "did": did_s,
                    "model": str(model or "").strip(),
                    "fileId": fid_s,
                    "isAlarm": bool(is_alarm),
                    "videoCodec": str(video_codec or "H264"),
                },
                base_url=ep.smartcamera_api_base,
                method="GET",
                raw_bytes=True,
                extra_params={"yetAnotherServiceToken": svc_tok} if svc_tok else None,
            )
        txt = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else ""
        return txt if txt.lstrip().startswith("#EXTM3U") else None
    async def _download_encrypted_still(
        self,
        api: LegacyApi,
        ep: CloudEndpoints,
        did: str,
        file_id: str,
        img_store_id: str,
    ) -> bytes | None:
        try:
            tok_fn = getattr(getattr(api, "auth", None), "session_token", None)
            tok = await tok_fn() if callable(tok_fn) else {}
            ssecurity = str((tok or {}).get("ssecurity") or "")
            svc_tok = str((tok or {}).get("service_token") or "")
            iv = os.urandom(16)
            async with asyncio.timeout(5.0):
                enc_raw = await self._post_plain(
                    "/miot/camera/app/v1/img",
                    {
                        "did": str(did),
                        "fileId": str(file_id),
                        "stoId": str(img_store_id),
                        "segmentIv": base64.b64encode(iv).decode("ascii"),
                    },
                    base_url=ep.smartcamera_processor_base,
                    method="GET",
                    raw_bytes=True,
                    extra_params={"yetAnotherServiceToken": svc_tok} if svc_tok else None,
                )
            return decrypt_smartcamera_image(enc_raw, ssecurity, iv)
        except Exception as err:
            _LOG.debug("smartcamera encrypted image fetch failed (%s)", type(err).__name__)
            return None
    async def async_download_cloud_still_by_id(
        self,
        did: str,
        file_id: str,
        img_store_id: str,
    ) -> bytes | None:
        """Download and decrypt a SmartCamera event thumbnail by explicit ``file_id`` / ``img_store_id``."""
        did_s = str(did or "").strip()
        fid_s = str(file_id or "").strip()
        sto_s = str(img_store_id or "").strip()
        if not (did_s and fid_s and sto_s):
            return None
        api = await self.async_get_api()
        if api is None:
            return None
        return await self._download_encrypted_still(api, self._endpoints(), did_s, fid_s, sto_s)
