# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get("__load_split_active__"):
    from . import haier_cloud as _pm
    globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith("__")})


class _HaierAccountManagerSplitMixin1:
    __slots__ = ()

    @property
    def ecosystem_id(self) -> str:
        return "haier_cloud"
    @property
    def is_ecosystem_active(self) -> bool:
        return bool(self._creds is not None)
    def _get_store_lock(self) -> asyncio.Lock:
        locks = getattr(self, "_locks", None)
        if locks is None:
            locks = self._locks = {}
        return locks.setdefault("_store", asyncio.Lock())
    def _get_token_lock(self) -> asyncio.Lock:
        locks = getattr(self, "_locks", None)
        if locks is None:
            locks = self._locks = {}
        return locks.setdefault("_token", asyncio.Lock())
    def _ingest_raw_local_keys(self, raw: Any) -> None:
        if not isinstance(raw, Mapping):
            return
        lks = raw.get("_local_keys")
        if not isinstance(lks, Mapping):
            return
        for ident, rec in lks.items():
            if isinstance(rec, Mapping) and rec.get("key"):
                v = rec.get("localkey_version")
                cache_haier_local_key(
                    self.hass,
                    mac=ident,
                    key=str(rec["key"]),
                    vers=int(v) if isinstance(v, int) and not isinstance(v, bool) else None,
                )
    async def async_save_local_keys(self, items: Mapping[str, tuple[str, int | None]]) -> None:
        """Persist one or more ``did -> (local_key, version)`` entries inside the private Store."""
        clean_items = {
            _norm_did(k): (str(v[0]).strip(), v[1])
            for k, v in items.items()
            if _norm_did(k) and str(v[0] or "").strip()
        }
        if not clean_items:
            return
        for did_k, (kv, vv) in clean_items.items():
            cache_haier_local_key(self.hass, mac=did_k, key=kv, vers=vv)
        eid = str(getattr(self.entry, "entry_id", DOMAIN))
        async with self._get_store_lock():
            raw = await self._store.async_load()
            if isinstance(raw, Mapping) and _is_legacy_flat_haier(raw):
                data: dict[str, Any] = {eid: dict(raw)}
                for meta_k in ("_digital_models", "_local_keys"):
                    if isinstance(raw.get(meta_k), Mapping):
                        data[meta_k] = dict(raw[meta_k])
            elif isinstance(raw, Mapping):
                data = dict(raw)
            else:
                data = {}
            lks = dict(data.get("_local_keys") or {}) if isinstance(data.get("_local_keys"), Mapping) else {}
            changed = False
            for did_k, (kv, vv) in clean_items.items():
                rec: dict[str, Any] = {"key": kv}
                if vv is not None:
                    rec["localkey_version"] = int(vv)
                if lks.get(did_k) != rec:
                    lks[did_k] = rec
                    changed = True
            if not changed:
                return
            data["_local_keys"] = lks
            await self._store.async_save(data)
    async def _ensure_valid_creds(self) -> HaierCredentials:
        """Singleflight OAuth access_token check/refresh serialized per account."""
        creds = await self.async_load()
        if not creds.has_auth:
            return creds
        now = time.time()
        if creds.access_token and creds.expires_at > now + 60.0:
            return creds
        async with self._get_token_lock():
            creds = await self.async_load()
            if not creds.has_auth:
                return creds
            if creds.access_token and creds.expires_at > time.time() + 60.0:
                return creds
            client = self._client()
            _tok, upd, changed = await client.ensure_access_token(creds)
            if changed:
                await self._save_creds(upd)
                return upd
            return creds
    def _cache_bucket(self) -> dict[str, Any]:
        return self.hass.data.setdefault(DOMAIN, {}).setdefault("_haier_account", {})
    def _client(self, session: Any = None) -> HaierCloudClient:
        injected = (self.hass.data.get(DOMAIN) or {}).get(INJECT_HAIER_CLOUD)
        if injected is not None:
            return injected
        if session is None:
            from homeassistant.helpers.aiohttp_client import async_get_clientsession

            session = async_get_clientsession(self.hass)
        if self._cloud_client is None or self._cloud_client_session is not session:
            self._cloud_client_session = session
            self._cloud_client = HaierCloudClient(session)
        return self._cloud_client
    async def async_load(self, *, persist_external: bool = True) -> HaierCredentials:
        eid = str(getattr(self.entry, "entry_id", DOMAIN))
        bucket = self._cache_bucket()
        if eid in bucket:
            self._creds = bucket[eid]
            self._loaded = True
            return self._creds
        async with self._get_store_lock():
            if eid in bucket:
                self._creds = bucket[eid]
                self._loaded = True
                return self._creds
            raw = await self._store.async_load()
            self._ingest_raw_local_keys(raw)
            is_legacy = isinstance(raw, Mapping) and _is_legacy_flat_haier(raw)
            entry_raw = raw if is_legacy else (raw.get(eid) if isinstance(raw, Mapping) else raw)
            creds = HaierCredentials.from_store(entry_raw)
            migrated = False
            if not creds.detached_external:
                ext = _extract_external_haier_creds(self.hass)
                if ext is not None:
                    if not creds.has_auth:
                        creds = ext
                        migrated = persist_external
                    elif (
                        ext.expires_at > creds.expires_at
                        and (ext.access_token != creds.access_token or ext.refresh_token != creds.refresh_token)
                    ):
                        creds = HaierCredentials(
                            access_token=ext.access_token or creds.access_token,
                            refresh_token=ext.refresh_token or creds.refresh_token,
                            client_id=ext.client_id or creds.client_id,
                            app_source=ext.app_source or creds.app_source,
                            expires_at=ext.expires_at,
                            account_hint=creds.account_hint or ext.account_hint,
                            username=creds.username or ext.username,
                            password=creds.password or ext.password,
                            detached_external=False,
                        )
                        migrated = persist_external
            if is_legacy and (creds.has_auth or creds.detached_external):
                migrated = True
            if migrated:
                await self._save_creds_locked(creds, eid=eid)
                return creds
            bucket[eid] = creds
            self._creds = creds
            self._loaded = True
            return creds
    async def _save_creds_locked(
        self,
        creds: HaierCredentials,
        *,
        eid: str | None = None,
    ) -> None:
        eff_eid = eid or str(getattr(self.entry, "entry_id", DOMAIN))
        self._cache_bucket()[eff_eid] = creds
        self._creds = creds
        self._loaded = True
        new_store = creds.to_store()
        raw = await self._store.async_load()
        raw_map = raw if isinstance(raw, Mapping) else None
        is_legacy = raw_map is not None and _is_legacy_flat_haier(raw_map)
        data = dict(raw_map) if raw_map is not None and not is_legacy else {}
        if is_legacy and raw_map is not None:
            for meta_k in ("_digital_models", "_local_keys"):
                mv = raw_map.get(meta_k)
                if isinstance(mv, Mapping):
                    data[meta_k] = dict(mv)
        if not is_legacy and data.get(eff_eid) == new_store:
            return
        data[eff_eid] = new_store
        await self._store.async_save(data)
    async def _save_creds(
        self,
        creds: HaierCredentials,
        *,
        existing_raw: Any = None,
    ) -> None:
        del existing_raw  # Always re-read inside store lock to avoid RMW lost updates.
        async with self._get_store_lock():
            await self._save_creds_locked(creds)
    async def async_save_digital_model(
        self, model: str, title: str, raw_attrs: Sequence[Mapping[str, Any]]
    ) -> None:
        """Persist fetched Haier ``digitalModel`` attributes so restarts preserve non-LHPA200 profiles."""
        m = str(model or "").strip()
        if not m or m == "LHPA200-1.0HU1":
            return
        attrs_list = [dict(a) for a in raw_attrs if isinstance(a, Mapping)]
        if not attrs_list:
            return
        new_rec = {"title": str(title or m), "attrs": attrs_list}
        eid = str(getattr(self.entry, "entry_id", DOMAIN))
        async with self._get_store_lock():
            raw = await self._store.async_load()
            if isinstance(raw, Mapping) and _is_legacy_flat_haier(raw):
                data: dict[str, Any] = {eid: dict(raw)}
                for meta_k in ("_digital_models", "_local_keys"):
                    if isinstance(raw.get(meta_k), Mapping):
                        data[meta_k] = dict(raw[meta_k])
            elif isinstance(raw, Mapping):
                data = dict(raw)
            else:
                data = {}
            dms = dict(data.get("_digital_models") or {}) if isinstance(data.get("_digital_models"), Mapping) else {}
            if dms.get(m) == new_rec:
                return
            dms[m] = new_rec
            data["_digital_models"] = dms
            await self._store.async_save(data)
    async def async_preload_profiles(self) -> int:
        """Load persisted Haier ``digitalModel`` schemas (and optional standalone caches) into :data:`HAIER_PROFILES`."""
        raw = await self._store.async_load()
        self._ingest_raw_local_keys(raw)
        dms = raw.get("_digital_models") if isinstance(raw, Mapping) else None
        loaded = 0
        if isinstance(dms, Mapping):
            for model, rec in dms.items():
                if not isinstance(rec, Mapping):
                    continue
                m = str(model or "").strip()
                attrs = rec.get("attrs")
                if not m or m == "LHPA200-1.0HU1" or not isinstance(attrs, list) or not attrs:
                    continue
                existing = HAIER_PROFILES.get(m)
                if existing is None or (existing.category == "dishwasher" and "洗衣机" in existing.title):
                    register_profile(profile_from_digital_model(m, str(rec.get("title") or m), attrs))
                loaded += 1

        haier_opts = (self.entry.options or {}).get("haier") if hasattr(self.entry, "options") else None
        devs = haier_opts.get("devices") if isinstance(haier_opts, Mapping) else ()
        if isinstance(devs, Sequence):
            for d in devs:
                if not isinstance(d, Mapping):
                    continue
                m = str(d.get("model") or "").strip()
                if m == "LHPA200-1.0HU1" or (m and m in HAIER_PROFILES):
                    continue
                did = _norm_did(d.get("mac"))
                if not did:
                    continue
                for cand in (did, did.lower()):
                    ext_doc: Any = None
                    with contextlib.suppress(Exception):
                        ext_doc = await Store(self.hass, 1, f"haier/device_{cand}.json").async_load()
                    if not isinstance(ext_doc, Mapping):
                        continue
                    attrs = ext_doc.get("attributes")
                    if not isinstance(attrs, list) or not attrs:
                        continue
                    ext_dev = ext_doc.get("device") if isinstance(ext_doc.get("device"), Mapping) else {}
                    eff_m = m or str(ext_dev.get("product_name") or "").strip()
                    eff_title = str(d.get("name") or ext_dev.get("name") or eff_m).strip()
                    if eff_m and eff_m != "LHPA200-1.0HU1":
                        if eff_m not in HAIER_PROFILES:
                            register_profile(profile_from_digital_model(eff_m, eff_title or eff_m, attrs))
                        if not isinstance(dms, Mapping) or eff_m not in dms:
                            await self.async_save_digital_model(eff_m, eff_title or eff_m, attrs)
                        loaded += 1
                    break
            migrated_keys: dict[str, tuple[str, int | None]] = {}
            for d in devs:
                if not isinstance(d, Mapping):
                    continue
                raw_k = str(d.get("key") or "").strip()
                if raw_k:
                    ident = _norm_did(d.get("mac")) or _norm_did(d.get("host"))
                    raw_v = d.get("localkey_version")
                    vers = int(raw_v) if isinstance(raw_v, int) and not isinstance(raw_v, bool) else None
                    if ident:
                        migrated_keys[ident] = (raw_k, vers)
                    cache_haier_local_key(
                        self.hass, mac=d.get("mac"), host=d.get("host"), key=raw_k, vers=vers
                    )
            if migrated_keys:
                await self.async_save_local_keys(migrated_keys)
        return loaded
    async def async_status(self) -> dict[str, Any]:
        creds = await self.async_load()
        out = creds.to_public_dict()
        out["external_haier_detected"] = _extract_external_haier_creds(self.hass) is not None
        return out
    async def async_login(
        self,
        *,
        username: str = "",
        password: str = "",
        refresh_token: str = "",
        access_token: str = "",
        client_id: str = "",
        app_source: str = "",
    ) -> dict[str, Any]:
        """Authenticate via username/password, refresh_token, or access_token and persist tokens."""
        client = self._client()
        u = str(username or "").strip()
        pw = str(password or "")
        rtok = str(refresh_token or "").strip()
        atok = str(access_token or "").strip()
        cid = str(client_id or "").strip()
        raw_src = str(app_source or "").strip().lower()
        explicit_src = raw_src if raw_src in ("app", "wxapp", "oauth") else ""
        src = explicit_src or ("app" if (u and pw) else "wxapp")

        if u and pw:
            creds = await client.login_password(u, pw, client_id=cid, app_source=src)
        elif rtok:
            seed = HaierCredentials(
                access_token=atok,
                refresh_token=rtok,
                client_id=cid or "unihome",
                app_source=src,
                expires_at=0.0,
                account_hint=_mask_account(u or rtok[-6:]),
            )
            if atok:
                creds = seed
            else:
                try_srcs: list[str] = [src]
                for alt in ("wxapp", "app"):
                    if alt not in try_srcs:
                        try_srcs.append(alt)
                if cid and "oauth" not in try_srcs:
                    try_srcs.append("oauth")
                first_err: HaierCloudError | None = None
                creds = None  # type: ignore[assignment]
                for cand_src in try_srcs:
                    cand_seed = HaierCredentials(
                        access_token="",
                        refresh_token=rtok,
                        client_id=cid or "unihome",
                        app_source=cand_src,
                        expires_at=0.0,
                        account_hint=_mask_account(u or rtok[-6:]),
                    )
                    try:
                        creds = await client.refresh_tokens(cand_seed)
                        break
                    except HaierCloudError as err:
                        if first_err is None:
                            first_err = err
                        if err.code != "haier_auth" or explicit_src == "oauth":
                            raise
                if creds is None:
                    assert first_err is not None
                    raise first_err
        elif atok:
            creds = HaierCredentials(
                access_token=atok,
                refresh_token="",
                client_id=cid or "unihome",
                app_source=src,
                expires_at=time.time() + 7200.0,
                account_hint=_mask_account(u or "token"),
            )
        else:
            raise HaierCloudError("haier_config", "Provide account + password, refresh_token, or access_token")

        await self._save_creds(creds)
        return creds.to_public_dict()
    async def async_logout(self) -> dict[str, Any]:
        creds = HaierCredentials(detached_external=True)
        await self._save_creds(creds)
        return creds.to_public_dict()
    async def _async_persist_device_key(self, did: str, new_key: str, new_vers: int | None) -> None:
        want = _norm_did(did)
        prev_key = resolve_haier_local_key(self.hass, mac=want)
        await self.async_save_local_keys({want: (new_key, new_vers)})
        cur = dict((self.entry.options or {}).get("haier") or {})
        devs = [dict(d) for d in (cur.get("devices") or ()) if isinstance(d, Mapping)]
        matched = False
        key_changed = prev_key != new_key
        for d in devs:
            if want in (_norm_did(d.get("mac")), _norm_did(d.get("host"))):
                matched = True
                cache_haier_local_key(
                    self.hass, mac=d.get("mac"), host=d.get("host"), key=new_key, vers=new_vers
                )
                if d.get("key") != new_key:
                    d["key"] = new_key
                    key_changed = True
                if new_vers is not None and d.get("localkey_version") != int(new_vers):
                    d["localkey_version"] = int(new_vers)
                    key_changed = True
        if not matched:
            return
        new_haier = {"enabled": bool(cur.get("enabled", True)), "devices": devs}
        rt = getattr(self.entry, "runtime_data", None)
        applied_synced = False
        if rt is not None and isinstance(getattr(rt, "applied_options", None), dict):
            if rt.applied_options.get("haier") != new_haier:
                rt.applied_options["haier"] = new_haier
                applied_synced = True
        if new_haier != cur:
            update_entry_options(self.hass, self.entry, haier=new_haier)
        if rt is not None and (key_changed or applied_synced):
            for tr in getattr(getattr(rt, "stack", None), "transports", None) or ():
                upd = getattr(tr, "hot_update_key", None)
                if callable(upd):
                    upd(did, new_key, new_vers)
    async def async_cloud_context(self) -> tuple[HaierCloudClient, HaierCredentials] | None:
        """Return ``(client, valid_creds)`` for background Haier cloud WS push, or ``None``."""
        creds = await self.async_load()
        if not creds.has_auth:
            return None
        client = self._client()
        try:
            creds = await self._ensure_valid_creds()
        except Exception:
            if not creds.access_token:
                return None
        return client, creds
    async def async_refresh_local_key(self, device_id: str) -> tuple[str, int | None] | None:
        """Refresh ``(local_key, version)`` for *device_id* on rotation error or manual sync."""
        clean_did = _norm_did(device_id)
        if not clean_did:
            return None
        lock = self._locks.setdefault(clean_did, asyncio.Lock())
        async with lock:
            creds = await self.async_load()
            if not creds.has_auth:
                return None
            client = self._client()
            try:
                creds = await self._ensure_valid_creds()
                key, vers = await client.fetch_local_key(creds, clean_did)
            except Exception as err:
                _LOG.debug("Haier localKey refresh skipped/failed: %s", type(err).__name__)
                return None
            await self._async_persist_device_key(clean_did, key, vers)
            return key, vers
    async def async_discover_lan(self, *, timeout: float = 2.0) -> list[dict[str, Any]]:
        """Run a read-only UDP 7083 LAN broadcast sweep for Haier appliances."""
        found = await async_udiscovery_sweep(timeout=timeout)
        return [
            {
                "device_id": info.device_id,
                "host": info.host,
                "port": info.port or USS_PORT,
                "firmware": list(info.firmware),
                "protocol_tag": info.protocol_tag,
                "sdk_version": info.sdk_version,
            }
            for info in found
        ]
