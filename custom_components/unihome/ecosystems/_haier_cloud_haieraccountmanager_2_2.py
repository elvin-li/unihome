# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get("__load_split_active__"):
    from . import haier_cloud as _pm
    globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith("__")})


class _HaierAccountManagerSplitMixin2:
    __slots__ = ()

    async def async_sync_devices(
        self,
        rt: Any = None,
        *,
        timeout: float = 2.5,
        refresh_keys: bool = True,
    ) -> dict[str, Any]:
        """Discover Haier LAN appliances, fetch cloud inventory + localKeys, and update config."""
        creds = await self.async_load()
        client = self._client()

        async def _fetch_cloud() -> list[Any]:
            nonlocal creds
            if not creds.has_auth:
                return []
            creds = await self._ensure_valid_creds()
            return await client.list_devices(creds)

        lan_found, cloud_devs = await asyncio.gather(
            async_udiscovery_sweep(timeout=timeout),
            _fetch_cloud(),
        )

        cur = dict((self.entry.options or {}).get("haier") or {})
        devs = [dict(d) for d in (cur.get("devices") or ()) if isinstance(d, Mapping)]
        prev_keys: dict[str, tuple[str, Any]] = {}
        by_mac: dict[str, dict[str, Any]] = {}
        by_host: dict[str, dict[str, Any]] = {}
        for d in devs:
            m = _norm_did(d.get("mac"))
            eff_k = resolve_haier_local_key(self.hass, mac=d.get("mac"), host=d.get("host"), fallback=d.get("key"))
            if m:
                by_mac[m] = d
                prev_keys[m] = (eff_k, d.get("localkey_version"))
            h = str(d.get("host") or "").strip()
            if h:
                by_host[h] = d
                prev_keys.setdefault(_norm_did(h), (eff_k, d.get("localkey_version")))

        cloud_by_id = {_norm_did(c.device_id): c for c in cloud_devs}
        lan_by_id = {_norm_did(i.device_id): i for i in lan_found if i.device_id}

        rt_obj = rt or getattr(self.entry, "runtime_data", None)
        will_reload = bool(
            (devs or cur)
            and getattr(self.entry, "options", None) is not None
        )
        all_ids: list[str] = list(dict.fromkeys([*lan_by_id.keys(), *cloud_by_id.keys()]))
        pending_enrich: list[tuple[str, dict[str, Any], Any]] = []
        for did in all_ids:
            lan = lan_by_id.get(did)
            cld = cloud_by_id.get(did)
            rec = by_mac.get(did) or (by_host.get(lan.host) if lan and lan.host else None)
            if rec is None:
                if lan is None or not lan.host:
                    continue
                rec = {
                    "host": lan.host,
                    "port": int(lan.port or USS_PORT),
                    "mac": did,
                    "key": "",
                    "model": (cld.model if cld else "LHPA200-1.0HU1"),
                    "name": (cld.name if cld else ""),
                    "enabled": True,
                }
                devs.append(rec)
                by_mac[did] = rec
                by_host[lan.host] = rec
            else:
                if lan and lan.host:
                    rec["host"] = lan.host
                    rec["port"] = int(lan.port or rec.get("port") or USS_PORT)
                if did:
                    rec["mac"] = did
                if cld is not None:
                    if cld.name and not rec.get("name"):
                        rec["name"] = cld.name
                    if cld.model:
                        rec["model"] = cld.model
            pending_enrich.append((did, rec, cld))

        sem = asyncio.Semaphore(4)
        pending_dm_profiles: list[tuple[str, str]] = []

        async def _enrich_one(did: str, rec: dict[str, Any], cld: Any) -> None:
            async with sem:
                if refresh_keys and creds.has_auth and did:
                    try:
                        new_key, new_vers = await client.fetch_local_key(creds, did)
                        rec["key"] = new_key
                        if new_vers is not None:
                            rec["localkey_version"] = int(new_vers)
                    except Exception as err:
                        _LOG.debug("Haier localKey fetch failed: %s", type(err).__name__)
                eff_model = (cld.model if (cld is not None and cld.model) else str(rec.get("model") or "")).strip()
                eff_title = (cld.name if (cld is not None and cld.name) else str(rec.get("name") or eff_model)).strip()
                if eff_model and eff_model != "LHPA200-1.0HU1" and creds.has_auth and did and (eff_model not in HAIER_PROFILES or refresh_keys):
                    fetch_dm = getattr(client, "fetch_digital_model", None)
                    if callable(fetch_dm):
                        with contextlib.suppress(Exception):
                            raw_dm = await fetch_dm(creds, did)
                            if raw_dm:
                                register_profile(
                                    profile_from_digital_model(eff_model, eff_title or eff_model, raw_dm)
                                )
                                await self.async_save_digital_model(eff_model, eff_title or eff_model, raw_dm)
                                pending_dm_profiles.append((eff_model, did))

        if pending_enrich:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(
                    asyncio.gather(*(_enrich_one(d_id, rec, cld) for d_id, rec, cld in pending_enrich)),
                    timeout=15.0,
                )

        vault_updates: dict[str, tuple[str, int | None]] = {}
        live_keys_by_ident: dict[str, str] = {}
        for d in devs:
            raw_k = resolve_haier_local_key(
                self.hass, mac=d.get("mac"), host=d.get("host"), fallback=d.get("key")
            )
            raw_v = d.get("localkey_version")
            vers_int = int(raw_v) if isinstance(raw_v, int) and not isinstance(raw_v, bool) else None
            if raw_k:
                d["key"] = raw_k
                ident_k = _norm_did(d.get("mac")) or _norm_did(d.get("host"))
                if ident_k:
                    vault_updates[ident_k] = (raw_k, vers_int)
                    live_keys_by_ident[ident_k] = raw_k
                cache_haier_local_key(
                    self.hass, mac=d.get("mac"), host=d.get("host"), key=raw_k, vers=vers_int
                )
        if vault_updates:
            await self.async_save_local_keys(vault_updates)

        saved = {"enabled": bool(cur.get("enabled", False) or devs), "devices": devs}
        will_reload = saved != cur and bool(cur or devs)
        if pending_dm_profiles and not will_reload and rt_obj is not None and hasattr(self.hass, "async_create_task"):
            for eff_model, dm_did in pending_dm_profiles:
                self.hass.async_create_task(
                    async_apply_live_haier_profile(rt_obj, eff_model, raw_did=dm_did)
                )
        if rt_obj is not None:
            transports = getattr(getattr(rt_obj, "stack", None), "transports", None) or ()
            for d in devs:
                ident = str(d.get("mac") or d.get("host") or "")
                key_val = live_keys_by_ident.get(_norm_did(ident), "")
                if not key_val:
                    continue
                vers_val = d.get("localkey_version")
                if prev_keys.get(_norm_did(ident)) == (key_val, vers_val):
                    continue
                for tr in transports:
                    upd = getattr(tr, "hot_update_key", None)
                    if callable(upd):
                        upd(ident, key_val, vers_val)
        if will_reload:
            update_entry_options(self.hass, self.entry, haier=saved)
        return {
            "ok": True,
            "haier_account": creds.to_public_dict(),
            "haier_lan": redact_haier_devices(devs),
            "discovered": [
                {"device_id": i.device_id, "host": i.host, "port": i.port or USS_PORT}
                for i in lan_found
            ],
            "cloud_devices": [c.to_dict() for c in cloud_devs],
        }
