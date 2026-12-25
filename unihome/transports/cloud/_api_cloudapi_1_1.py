# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'api' == '__init__' else _il.import_module('.api', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _CloudApiSplitMixin1:
    __slots__ = ()

    def _should_record_http_rtt(self, path: str, body: Any) -> bool:
        if path == getattr(self, "path_statistics", ""):
            return False
        if not isinstance(body, dict):
            return True
        if body.get("code", 0) not in (0, None):
            return False
        if path in (getattr(self, "path_prop_get", ""), getattr(self, "path_prop_set", "")):
            res = body.get("result")
            if isinstance(res, list):
                for row in res:
                    if not isinstance(row, dict):
                        continue
                    code = row.get("code")
                    if is_strict_int(code) and code in DEVICE_OFFLINE_CODES:
                        return False
        return True
    def register_device_models(self, devices: Iterable[DeviceInfo]) -> None:
        """Cache ``did -> model`` and sleepy DIDs so ``prop_get`` scopes workarounds cleanly."""
        models: dict[str, str] | None = getattr(self, "_did_models", None)
        if models is None:
            models = {}
            self._did_models = models
        sleepy: set[str] | None = getattr(self, "_sleepy_dids", None)
        if sleepy is None:
            sleepy = set()
            self._sleepy_dids = sleepy
        mains_occ: set[str] | None = getattr(self, "_mains_occ_dids", None)
        if mains_occ is None:
            mains_occ = set()
            self._mains_occ_dids = mains_occ
        for d in devices:
            did = getattr(d, "did", None)
            if not did:
                continue
            did_s = str(did)
            model = getattr(d, "model", None)
            model_s = str(model) if model else ""
            if model_s:
                models[did_s] = model_s
            is_slp = is_sleepy_device_info(d)
            if is_slp:
                sleepy.add(did_s)
            else:
                sleepy.discard(did_s)
            urn_s = str(getattr(d, "urn", None) or "").lower()
            if is_mains_occupancy_model(model_s) or (not is_slp and ":occupancy-sensor:" in urn_s):
                mains_occ.add(did_s)
            else:
                mains_occ.discard(did_s)
    def _is_sleepy_did(self, did: str) -> bool:
        return did.startswith("blt.") or did in (getattr(self, "_sleepy_dids", None) or ())
    def _allows_ds2_cache_fallback(self, did: str) -> bool:
        if self._is_sleepy_did(did):
            return True
        if did in (getattr(self, "_mains_occ_dids", None) or ()):
            return True
        models = getattr(self, "_did_models", None)
        return bool(models and is_mains_occupancy_model(models.get(did, "")))
    @abc.abstractmethod
    async def _call(self, path: str, payload: dict[str, Any]) -> Any: ...
    async def _call_with_refresh(
        self,
        path: str,
        post: Callable[[Any], Awaitable[tuple[int, Any]]],
        get_token: Callable[[], Awaitable[Any]],
        refresh_token: Callable[[Any], Awaitable[Any]],
        *,
        rejected_msg: str,
    ) -> Any:
        """Execute one authenticated HTTP call, refreshing once on auth rejection."""
        import aiohttp

        try:
            tok = await get_token()
            t0 = time.monotonic()
            status, body = await post(tok)
            if status != 200:
                next_tok = await refresh_token(tok)
                t0 = time.monotonic()
                status, body = await post(next_tok)
                if status != 200:
                    raise AuthError(f"{path}: {rejected_msg}", status=status)
            self._http_rtt_observed = int(getattr(self, "_http_rtt_observed", 0)) + 1
            cb = getattr(self, "on_http_rtt", None)
            if callable(cb) and self._should_record_http_rtt(path, body):
                with contextlib.suppress(Exception):
                    cb((time.monotonic() - t0) * 1000.0)
        except asyncio.CancelledError:
            raise
        except aiohttp.ClientError as e:
            raise CloudError(f"{path}: {type(e).__name__}") from e
        except TimeoutError as e:
            raise CloudError(f"{path}: timeout") from e
        return body
    async def open(self) -> None:  # pragma: no cover - default no-op
        return None
    async def close(self) -> None:  # pragma: no cover - default no-op
        return None
    @staticmethod
    async def _gather_cancel_siblings(coros: Iterable[Awaitable[Any]]) -> list[Any]:
        tasks = [asyncio.create_task(c) for c in coros]
        try:
            return list(await asyncio.gather(*tasks))
        except BaseException:
            for t in tasks:
                if not t.done():
                    t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
    @abc.abstractmethod
    async def device_list(self) -> list[DeviceInfo]: ...
    async def get_interim_file_url(self, obj_name: str) -> Any:
        """Sign a temporary Xiaomi FDS download URL for a vacuum map object."""
        return await self._call("/v2/home/get_interim_file_url_pro", {"obj_name": obj_name})
    @staticmethod
    def _row_key_code(r: dict[str, Any]) -> tuple[tuple[str, int, int], int]:
        raw_code = r.get("code", 0)
        code = 0 if raw_code in (None, "") else _int_field(raw_code)
        return (_did_field(r["did"]), _int_field(r["siid"]), _int_field(r["piid"])), code
    @staticmethod
    def _parse_prop_rows(res: Any) -> dict[tuple[str, int, int], tuple[Any, int, float | None]]:
        """Index valid property rows from a ``prop/get`` result while preserving falsy values."""
        by_key: dict[tuple[str, int, int], tuple[Any, int, float | None]] = {}
        for r in _rows(res):
            try:
                ut = _parse_update_time(r.get("updateTime", r.get("update_time")))
                kt, code = CloudApi._row_key_code(r)
                by_key[kt] = (r.get("value"), code, ut)
            except _BAD_ROW:
                continue
        return by_key
    async def prop_get(
        self,
        keys: Iterable[PropKey],
        source: TransportKind,
        datasource: int = 1,
        *,
        allow_cache_fallback: bool = True,
    ) -> list[PropValue]:
        if not isinstance(keys, (list, tuple)):
            keys = list(keys)
        non_readable: dict[tuple[str, int, int], int] | None = getattr(self, "_non_readable_props", None)
        if non_readable is None:
            non_readable = {}
            self._non_readable_props = non_readable
        cached_codes: dict[tuple[str, int, int], int] = {}
        query_keys: list[PropKey] = []
        for k in keys:
            kt = (k.did, k.siid, k.piid)
            c_err = non_readable.get(kt)
            if c_err is not None:
                cached_codes[kt] = c_err
            else:
                query_keys.append(k)
        by_key: dict[tuple[str, int, int], tuple[Any, int, float | None]] = {}
        offline_by_key: dict[tuple[str, int, int], int] = {}

        async def _fetch_chunk(
            chunk: list[PropKey],
        ) -> tuple[dict[tuple[str, int, int], tuple[Any, int, float | None]], dict[tuple[str, int, int], int]]:
            params = [{"did": k.did, "siid": k.siid, "piid": k.piid} for k in chunk]
            local_offline: dict[tuple[str, int, int], int] = {}
            try:
                res = _result(
                    await self._call(self.path_prop_get, {"datasource": datasource, "params": params}),
                    "prop/get",
                )
            except asyncio.CancelledError:
                raise
            except DeviceOffline as e:
                # the cloud reached us and says the device is offline: a per-prop answer
                sleepy_chunk = (
                    [k for k in chunk if self._allows_ds2_cache_fallback(k.did)]
                    if (datasource != 2 and allow_cache_fallback)
                    else []
                )
                offline_code = e.code or CODE_NO_RESULT
                for k in chunk:
                    if not sleepy_chunk or not self._allows_ds2_cache_fallback(k.did):
                        local_offline[(k.did, k.siid, k.piid)] = offline_code
                chunk_by_key_fb: dict[tuple[str, int, int], tuple[Any, int, float | None]] = {}
                if sleepy_chunk:
                    retry_params = [{"did": k.did, "siid": k.siid, "piid": k.piid} for k in sleepy_chunk]
                    try:
                        res2 = _result(
                            await self._call(self.path_prop_get, {"datasource": 2, "params": retry_params}),
                            "prop/get",
                        )
                    except asyncio.CancelledError:
                        raise
                    except (DeviceOffline, CloudError, TransportError) as exc:
                        _LOG.debug("cloud prop/get sleepy datasource=2 fallback failed: %s", type(exc).__name__)
                    else:
                        chunk_by_key_fb = self._parse_prop_rows(res2)
                    for k in sleepy_chunk:
                        kt = (k.did, k.siid, k.piid)
                        got2 = chunk_by_key_fb.get(kt)
                        if got2 is None or got2[1] != 0:
                            local_offline[kt] = got2[1] if got2 is not None else offline_code
                            chunk_by_key_fb.pop(kt, None)
                return chunk_by_key_fb, local_offline
            chunk_by_key = self._parse_prop_rows(res)
            retry_keys = (
                []
                if (datasource == 2 or not allow_cache_fallback)
                else (
                    list(chunk)
                    if not chunk_by_key
                    else [
                        k
                        for k in chunk
                        if (got := chunk_by_key.get((k.did, k.siid, k.piid))) is None
                        or (
                            got[1] != 0
                            and (got[1] not in DEVICE_OFFLINE_CODES or self._allows_ds2_cache_fallback(k.did))
                            and got[1] not in _PERMANENT_PROP_ERRORS
                        )
                    ]
                )
            )
            if retry_keys:
                retry_params = [{"did": k.did, "siid": k.siid, "piid": k.piid} for k in retry_keys]
                try:
                    res2 = _result(
                        await self._call(self.path_prop_get, {"datasource": 2, "params": retry_params}),
                        "prop/get",
                    )
                except asyncio.CancelledError:
                    raise
                except (DeviceOffline, CloudError, TransportError) as exc:
                    _LOG.debug("cloud prop/get datasource=2 fallback failed: %s", type(exc).__name__)
                else:
                    by_key2 = self._parse_prop_rows(res2)
                    for k in retry_keys:
                        key_tuple = (k.did, k.siid, k.piid)
                        got2 = by_key2.get(key_tuple)
                        prev = chunk_by_key.get(key_tuple)
                        if got2 is not None and (prev is None or (prev[1] != 0 and got2[1] == 0)):
                            chunk_by_key[key_tuple] = got2
            return chunk_by_key, local_offline

        chunks = [query_keys[i:i + self.max_batch] for i in range(0, len(query_keys), self.max_batch)]
        if len(chunks) == 1:
            chunk_results = [await _fetch_chunk(chunks[0])]
        elif chunks:
            sem = asyncio.Semaphore(_PROP_GET_CHUNK_CONCURRENCY)

            async def _run_chunk(
                ch: list[PropKey],
            ) -> tuple[dict[tuple[str, int, int], tuple[Any, int, float | None]], dict[tuple[str, int, int], int]]:
                async with sem:
                    return await _fetch_chunk(ch)

            chunk_results = await self._gather_cancel_siblings(_run_chunk(ch) for ch in chunks)
        else:
            chunk_results = []

        for chunk_by_key, local_offline in chunk_results:
            offline_by_key.update(local_offline)
            for kt, got in chunk_by_key.items():
                if got[1] in _PERMANENT_PROP_ERRORS and len(non_readable) < 4096:
                    non_readable[kt] = got[1]
            by_key.update(chunk_by_key)
        now_wall = time.time()
        seen_ut: dict[tuple[str, int, int], float] | None = getattr(self, "_motion_ut", None)
        if seen_ut is None:
            seen_ut = {}
            self._motion_ut = seen_ut
        did_models: dict[str, str] = getattr(self, "_did_models", None) or {}
        out: list[PropValue] = []
        for k in keys:
            kt = (k.did, k.siid, k.piid)
            if kt in cached_codes:
                out.append(PropValue(k, None, code=cached_codes[kt], source=source))
                continue
            if kt in offline_by_key:
                out.append(PropValue(k, None, code=offline_by_key[kt], source=source))
                continue
            got = by_key.get(kt)
            if got is None:
                out.append(PropValue(k, None, code=CODE_NO_RESULT, source=source))
            else:
                val, code, ut = got
                # Upstream MIoT-Spec-V2 bug on lumi.sensor_motion.* (ha_xiaomi_home #1167):
                # siid=2, piid=1 stays stuck at True forever with a stale updateTime.
                # Strictly scope to PIR motion models so door/window sensors (True == closed),
                # leak/smoke/gas sensors, mmWave presence, and switches/plugs are never flipped.
                if (
                    k.did.startswith("lumi.")
                    and k.siid == 2
                    and k.piid == 1
                    and val is True
                    and ut is not None
                    and is_lumi_motion_model(did_models.get(k.did))
                ):
                    prev_ut = seen_ut.get(kt)
                    if kt not in seen_ut and len(seen_ut) >= 4096:
                        seen_ut.pop(next(iter(seen_ut)))
                    seen_ut[kt] = ut
                    if (now_wall - ut) > 90.0 or (prev_ut is not None and ut <= prev_ut and (now_wall - ut) > 5.0):
                        val = False
                out.append(PropValue(k, val, code=code, source=source))
        return out
    async def prop_set(self, values: Iterable[PropValue], source: TransportKind) -> list[PropValue]:
        if not isinstance(values, (list, tuple)):
            values = list(values)
        out: list[PropValue] = []
        for i in range(0, len(values), self.max_batch):
            chunk = values[i:i + self.max_batch]
            params = [{"did": v.key.did, "siid": v.key.siid, "piid": v.key.piid, "value": v.value}
                      for v in chunk]
            try:
                res = _result(await self._call(self.path_prop_set, {"params": params}), "prop/set")
            except DeviceOffline as e:
                out.extend(PropValue(v.key, v.value, code=e.code or CODE_NO_RESULT, source=source)
                           for v in chunk)
                continue
            codes: dict[tuple[str, int, int], int] = {}
            for r in _rows(res):
                try:
                    kt, code = self._row_key_code(r)
                    codes[kt] = code
                except _BAD_ROW:
                    continue
            for v in chunk:
                code = codes.get((v.key.did, v.key.siid, v.key.piid), CODE_NO_RESULT)
                out.append(
                    PropValue(
                        v.key,
                        v.value,
                        code=code,
                        source=source,
                        origin=CLIENT_FILLED_ORIGIN,
                    )
                )
        return out
    def account_uid(self) -> str:
        """Xiaomi user id if the auth style knows it without a request."""
        auth = getattr(self, "auth", None)
        tok = getattr(auth, "_token", None) if auth is not None else None
        return str(tok.get("user_id") or "") if isinstance(tok, Mapping) else ""
    async def get_homes(self) -> list[dict[str, Any]]:
        payload = {"fg": True, "fetch_share": True, "fetch_share_dev": True,
                   "limit": 300, "app_ver": 7}
        res = _result(await self._call(self.path_homes, payload), "gethome") or {}
        if not isinstance(res, dict):
            return []
        homes: list[dict[str, Any]] = []
        for raw_h in _rows(res.get("homelist")) + _rows(res.get("share_home_list")):
            h = dict(raw_h)
            if "dids" in h:
                h["dids"] = _str_list(h["dids"])
            if isinstance(h.get("roomlist"), list):
                rooms: list[dict[str, Any]] = []
                for raw_r in _rows(h["roomlist"]):
                    r = dict(raw_r)
                    if "dids" in r:
                        r["dids"] = _str_list(r["dids"])
                    rooms.append(r)
                h["roomlist"] = rooms
            homes.append(h)
        by_home = {str(h.get("id")): h for h in homes if h.get("id") is not None}
        seen_max: set[str] = set()
        cur_res: dict[str, Any] = res
        for _ in range(50):
            max_id = cur_res.get("max_id")
            if not cur_res.get("has_more") or not isinstance(max_id, str) or not max_id or max_id in seen_max:
                break
            seen_max.add(max_id)
            page = _result(
                await self._call(self.path_dev_room_page, {"start_id": max_id, "limit": 150}),
                "get_dev_room_page",
            )
            if not isinstance(page, dict):
                break
            for p_home in _rows(page.get("info")):
                hid = p_home.get("id")
                if hid is None:
                    continue
                target = by_home.get(str(hid))
                if target is None:
                    continue
                p_dids = _str_list(p_home.get("dids"))
                if p_dids:
                    target.setdefault("dids", []).extend(p_dids)
                room_list = target.get("roomlist")
                if not isinstance(room_list, list):
                    room_list = []
                    target["roomlist"] = room_list
                by_room = {
                    str(r.get("id")): r
                    for r in room_list
                    if isinstance(r, dict) and r.get("id") is not None
                }
                for p_room in _rows(p_home.get("roomlist")):
                    rid = p_room.get("id")
                    if rid is None:
                        continue
                    r_target = by_room.get(str(rid))
                    if r_target is None:
                        r_target = {
                            "id": rid,
                            "name": str(p_room.get("name") or ""),
                            "dids": [],
                        }
                        room_list.append(r_target)
                        by_room[str(rid)] = r_target
                    r_dids = _str_list(p_room.get("dids"))
                    if r_dids:
                        r_target.setdefault("dids", []).extend(r_dids)
            cur_res = page
        return homes
    async def list_scenes(self, home_id: str | None = None) -> list[dict[str, Any]]:
        """Manual Mi Home scenes for one home (or the whole account when ``home_id`` is omitted)."""
        payload: dict[str, Any] = {}
        if home_id:
            payload["home_id"] = str(home_id)
        res = _result(await self._call(self.path_scenes_list, payload), "list_scenes")
        if isinstance(res, list):
            return _rows(res)
        if isinstance(res, dict):
            for key in ("scene_info_list", "list", "scenes"):
                if isinstance(res.get(key), list):
                    return _rows(res[key])
        return []
    async def run_scene(self, scene_id: str, *, home_id: str = "") -> dict[str, Any]:
        """Trigger one manual Mi Home scene in the cloud (Scene 2.0 + Scene 1.0 fallback)."""
        sid = str(scene_id or "").strip()
        if not sid:
            raise CloudError("run_scene: scene_id is required")
        payload: dict[str, Any] = {"scene_id": sid, "trigger_key": "user.click"}
        if home_id:
            payload["home_id"] = str(home_id)
        try:
            res = _result(await self._call(self.path_scene_run, payload), "run_scene")
            return res if isinstance(res, dict) else {"result": res}
        except CloudError as first_err:
            if isinstance(first_err, AuthError) or first_err.status in (401, 403, 404):
                raise
            fallbacks: list[tuple[str, dict[str, Any]]] = []
            if sid.isdigit():
                fallbacks.append((self.path_scene_run, {"scene_id": int(sid), "trigger_key": "user.click"}))
            elif home_id:
                fallbacks.append((self.path_scene_run, {"scene_id": sid, "trigger_key": "user.click"}))
            us_val: int | str = int(sid) if sid.isdigit() else sid
            fallbacks.append((self.path_scene_start_legacy, {"us_id": us_val, "key": "user.click"}))
            for fb_path, fb_body in fallbacks:
                try:
                    res = _result(await self._call(fb_path, fb_body), "run_scene")
                    return res if isinstance(res, dict) else {"result": res}
                except CloudError as fb_err:
                    if isinstance(fb_err, AuthError):
                        raise
            raise first_err
    async def ble_bindkey(self, did: str, *, pdid: int = 1) -> str | None:
        from unihome.ble.mibeacon import is_placeholder_bindkey

        res = _result(
            await self._call(self.path_beaconkey, {"did": did, "pdid": int(pdid)}),
            "beaconkey",
        )
        key = res.get("beaconkey") if isinstance(res, dict) else None
        if not key or is_placeholder_bindkey(str(key)):
            return None
        return str(key)
    async def blemesh_ctl_info(
        self,
        did: str | Iterable[str] | None = None,
        *,
        home_id: str = "",
    ) -> Any:
        """Fetch BLE Mesh controller / group control metadata via ``/v2/blemesh/ctl_info``."""
        payload: dict[str, Any] = {}
        if isinstance(did, str) and did:
            payload["did"] = did
        elif did is not None:
            dids = [str(d) for d in did if d]
            if dids:
                payload["dids"] = dids
        if home_id:
            payload["home_id"] = str(home_id)
        return _result(await self._call(self.path_blemesh_ctl_info, payload), "blemesh_ctl_info")
    async def blemesh_ctl_netkey_get(self, *, offset: int = 0, limit: int = 20) -> Any:
        """Fetch BLE Mesh controller network keys via ``/v2/blemesh/ctl_netkey_get``."""
        payload = {"offset": int(offset), "limit": int(limit)}
        return _result(
            await self._call(self.path_blemesh_ctl_netkey_get, payload),
            "blemesh_ctl_netkey_get",
        )
    async def blemesh_ctl_appkey_get(self, *, offset: int = 0, limit: int = 20) -> Any:
        """Fetch BLE Mesh controller application keys via ``/v2/blemesh/ctl_appkey_get``."""
        payload = {"offset": int(offset), "limit": int(limit)}
        return _result(
            await self._call(self.path_blemesh_ctl_appkey_get, payload),
            "blemesh_ctl_appkey_get",
        )
    async def blemesh_query_dev(self, did_or_dids: str | Iterable[str]) -> Any:
        """Query BLE Mesh device details via ``/v2/blemesh/query_dev``."""
        if isinstance(did_or_dids, str):
            did = did_or_dids.strip()
            if not did:
                return {}
            return _result(
                await self._call(self.path_blemesh_query_dev, {"did": did}),
                "blemesh_query_dev",
            )
        did_list = [str(d).strip() for d in did_or_dids if str(d).strip()]
        if not did_list:
            return []
        sem = asyncio.Semaphore(4)

        async def _query_one(d: str) -> list[dict[str, Any]]:
            async with sem:
                res = _result(
                    await self._call(self.path_blemesh_query_dev, {"did": d}),
                    "blemesh_query_dev",
                )
            if isinstance(res, list):
                return _rows(res)
            if isinstance(res, dict):
                for k in ("list", "devs", "devices"):
                    if isinstance(res.get(k), list):
                        return _rows(res[k])
                return [dict(res)] if res else []
            return []

        parts = await self._gather_cancel_siblings(_query_one(d) for d in did_list)
        return [row for part in parts for row in part]
    async def blemesh_query_model(self, pdid_or_model: int | str) -> Any:
        """Query BLE Mesh model definitions via ``/v2/blemesh/query_model``."""
        if is_strict_int(pdid_or_model):
            payload: dict[str, Any] = {"pdid": pdid_or_model}
        else:
            raw = str(pdid_or_model or "").strip()
            payload = {"pdid": int(raw)} if raw.isdigit() else {"model": raw}
        return _result(await self._call(self.path_blemesh_query_model, payload), "blemesh_query_model")
    async def ble_mesh_keys(self, dids: Iterable[str] = (), *, home_id: str = "") -> Any:
        """Fetch BLE Mesh provisioning/control keys via ``/v2/blemesh/get_dev_mesh_ctl_info``."""
        payload: dict[str, Any] = {}
        did_list = [str(d) for d in dids if d]
        if did_list:
            payload["dids"] = did_list
        if home_id:
            payload["home_id"] = str(home_id)
        return _result(
            await self._call(self.path_blemesh_dev_ctl_info, payload),
            "ble_mesh_keys",
        )
    async def central_cert(self, csr_pem: bytes) -> str | None:
        """Sign a central-hub client CSR. Only the OAuth API supports it."""
        return None
    async def get_statistics(
        self,
        did: str,
        key: str,
        *,
        data_type: str = "stat_day_v3",
        time_start: int,
        time_end: int,
        limit: int = 31,
    ) -> list[dict[str, Any]]:
        """Fetch historical power/metering rows from Xiaomi Cloud ``/v2/user/statistics``."""
        payload = {
            "did": did,
            "key": key,
            "data_type": data_type,
            "limit": int(limit),
            "time_start": int(time_start),
            "time_end": int(time_end),
        }
        res = _result(await self._call(self.path_statistics, payload), "statistics")
        if isinstance(res, list):
            return [dict(r) for r in res if isinstance(r, dict)]
        if isinstance(res, dict):
            for k in ("data", "list", "result"):
                if isinstance(res.get(k), list):
                    return [dict(r) for r in res[k] if isinstance(r, dict)]
        return []
    async def action(self, call: ActionCall) -> dict[str, Any]:
        payload = {"params": {"did": call.did, "siid": call.siid, "aiid": call.aiid,
                              "in": list(call.params)}}
        res = _result(await self._call(self.path_action, payload), "action")
        if isinstance(res, dict):
            return res
        if isinstance(res, list):
            dicts = [item for item in res if isinstance(item, dict)]
            for item in dicts:
                item_did = item.get("did")
                if item_did is not None and str(item_did) != call.did:
                    continue
                try:
                    item_siid = _int_field(item["siid"]) if "siid" in item and item["siid"] is not None else call.siid
                    item_aiid = _int_field(item["aiid"]) if "aiid" in item and item["aiid"] is not None else call.aiid
                except _BAD_ROW:
                    continue
                if item_siid == call.siid and item_aiid == call.aiid:
                    return dict(item)
            if len(dicts) == 1 and len(res) == 1:
                return dict(dicts[0])
        return {"result": res}
