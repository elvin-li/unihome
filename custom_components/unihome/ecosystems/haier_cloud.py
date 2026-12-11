"""Home Assistant manager for Haier cloud auth, LAN discovery, and automatic localKey refresh.

Zero startup overhead when unconfigured: nothing loads or runs until an account signs in
or a Haier uSS v2 session requests key rotation recovery.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Mapping, Sequence
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from unihome.platforms.haier.cloud import HaierCloudClient, HaierCloudError, HaierCredentials, _mask_account
from unihome.platforms.haier.profiles import HAIER_PROFILES, profile_from_digital_model, register_profile
from unihome.platforms.haier.uss import USS_PORT, async_udiscovery_sweep

from .._util import update_entry_options
from ..const import DOMAIN
from .payload import redact_haier_devices

_LOG = logging.getLogger(__name__)
STORE_VERSION = 1
STORE_KEY = f"{DOMAIN}.haier_account"
INJECT_HAIER_CLOUD = "haier_cloud_client"


def _norm_did(raw: Any) -> str:
    return str(raw or "").replace(":", "").replace("-", "").strip().upper()


def _extract_external_haier_creds(hass: HomeAssistant) -> HaierCredentials | None:
    """Read tokens/account hint from an installed or disabled ``haier`` config entry."""
    ce = getattr(hass, "config_entries", None)
    entries_fn = getattr(ce, "async_entries", None)
    if not callable(entries_fn):
        return None
    try:
        entries = entries_fn("haier") or ()
    except Exception:
        return None
    for entry in entries:
        data = getattr(entry, "data", None)
        if not isinstance(data, Mapping):
            continue
        acct = data.get("account")
        if not isinstance(acct, Mapping):
            continue
        tok = str(acct.get("token") or acct.get("access_token") or "").strip()
        rtok = str(acct.get("refresh_token") or "").strip()
        user = str(acct.get("username") or "").strip()
        pw = str(acct.get("password") or "")
        if not (tok or rtok or (user and pw)):
            continue
        title = str(getattr(entry, "title", "") or "").strip()
        raw_hint = title.split(":", 1)[1].strip() if title.lower().startswith("haier:") else title
        return HaierCredentials(
            access_token=tok,
            refresh_token=rtok,
            client_id=str(acct.get("client_id") or "").strip(),
            app_source=str(acct.get("app_source") or "wxapp").strip() or "wxapp",
            expires_at=float(acct.get("expires_at") or 0.0),
            account_hint=_mask_account(user or raw_hint),
            username=user,
            password=pw,
            detached_external=False,
        )
    return None


async def async_apply_live_haier_profile(
    rt: Any,
    model: str,
    *,
    did: str = "",
    raw_did: str = "",
    fallback_loader: Any = None,
) -> None:
    """Prime *rt*'s SpecLoader with the registered profile for *model* and rebuild live HA entities."""
    with contextlib.suppress(Exception):
        from unihome.platforms.haier.profiles import profile_for
        from unihome.platforms.haier.transport import _prime_spec

        hub = getattr(rt, "hub", None)
        if hub is None:
            return
        prof = profile_for(model)
        loader = getattr(hub, "specs", None) or fallback_loader
        new_spec = _prime_spec(loader, prof, overwrite=True)
        if new_spec is None and callable(getattr(loader, "cached", None)):
            new_spec = loader.cached(prof.urn)
        cands: list[str] = []
        for cand in (
            did.strip(),
            f"haier:{raw_did}" if raw_did else "",
            f"haier:{raw_did.upper()}" if raw_did else "",
            f"haier:{raw_did.lower()}" if raw_did else "",
        ):
            if cand and cand not in cands and hub.device(cand) is not None:
                cands.append(cand)
        if not cands:
            cands.extend(
                d
                for d in list(hub.devices)
                if getattr(hub.device(d), "model", "") == model
            )
        rebuilt_any = False
        excluded = getattr(rt, "excluded", ())
        mgr = getattr(rt, "manager", None)
        descs = getattr(mgr, "descs", {}) if mgr is not None else {}
        for tdid in cands:
            if tdid in excluded:
                continue
            if new_spec is not None:
                hub.set_spec(tdid, new_spec)
            if tdid in descs:
                await rt._rebuild_entities(tdid)
            else:
                await rt.async_add_device(tdid)
            rebuilt_any = True
        if rebuilt_any:
            rt.panel_push("devices", rt.devices_payload())


class HaierAccountManager:
    """Private Store-backed Haier SmartHome account and localKey refresh coordinator."""

    def __init__(self, hass: HomeAssistant, entry: Any) -> None:
        self.hass = hass
        self.entry = entry
        self._store: Store[dict[str, Any]] = Store(hass, STORE_VERSION, STORE_KEY)
        self._loaded = False
        self._creds: HaierCredentials | None = None
        self._locks: dict[str, asyncio.Lock] = {}

    def _cache_bucket(self) -> dict[str, Any]:
        return self.hass.data.setdefault(DOMAIN, {}).setdefault("_haier_account", {})

    def _client(self, session: Any = None) -> HaierCloudClient:
        injected = (self.hass.data.get(DOMAIN) or {}).get(INJECT_HAIER_CLOUD)
        if injected is not None:
            return injected
        if session is None:
            from homeassistant.helpers.aiohttp_client import async_get_clientsession

            session = async_get_clientsession(self.hass)
        return HaierCloudClient(session)

    async def async_load(self) -> HaierCredentials:
        eid = str(getattr(self.entry, "entry_id", DOMAIN))
        bucket = self._cache_bucket()
        if eid in bucket:
            self._creds = bucket[eid]
            self._loaded = True
            return self._creds
        raw = await self._store.async_load()
        entry_raw = raw.get(eid) if isinstance(raw, Mapping) else raw
        creds = HaierCredentials.from_store(entry_raw)
        if not creds.detached_external:
            ext = _extract_external_haier_creds(self.hass)
            if ext is not None:
                if not creds.has_auth:
                    creds = ext
                    await self._save_creds(creds)
                    return creds
                if (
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
                    await self._save_creds(creds)
                    return creds
        bucket[eid] = creds
        self._creds = creds
        self._loaded = True
        return creds

    async def _save_creds(self, creds: HaierCredentials) -> None:
        eid = str(getattr(self.entry, "entry_id", DOMAIN))
        self._cache_bucket()[eid] = creds
        self._creds = creds
        self._loaded = True
        new_store = creds.to_store()
        raw = await self._store.async_load()
        data = dict(raw) if isinstance(raw, Mapping) and "access_token" not in raw else {}
        if data.get(eid) == new_store:
            return
        data[eid] = new_store
        await self._store.async_save(data)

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
        lock = self._locks.setdefault("_store_dm", asyncio.Lock())
        async with lock:
            raw = await self._store.async_load()
            data = dict(raw) if isinstance(raw, Mapping) and "access_token" not in raw else {}
            dms = dict(data.get("_digital_models") or {}) if isinstance(data.get("_digital_models"), Mapping) else {}
            if dms.get(m) == new_rec:
                return
            dms[m] = new_rec
            data["_digital_models"] = dms
            await self._store.async_save(data)

    async def async_preload_profiles(self) -> int:
        """Load persisted Haier ``digitalModel`` schemas (and optional standalone caches) into :data:`HAIER_PROFILES`."""
        raw = await self._store.async_load()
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
        src = str(app_source or ("app" if (u and pw) else "wxapp")).strip() or "wxapp"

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
            creds = seed if atok else await client.refresh_tokens(seed)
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

    def _persist_device_key(self, did: str, new_key: str, new_vers: int | None) -> None:
        want = _norm_did(did)
        cur = dict((self.entry.options or {}).get("haier") or {})
        devs = [dict(d) for d in (cur.get("devices") or ()) if isinstance(d, Mapping)]
        matched = False
        key_changed = False
        for d in devs:
            if want in (_norm_did(d.get("mac")), _norm_did(d.get("host"))):
                matched = True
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
                # Sync applied_options so key rotation does not force a full integration reload.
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
            _tok, upd, changed = await client.ensure_access_token(creds)
            if changed:
                await self._save_creds(upd)
                creds = upd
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
                _tok, upd, changed = await client.ensure_access_token(creds)
                if changed:
                    await self._save_creds(upd)
                    creds = upd
                key, vers = await client.fetch_local_key(creds, clean_did)
            except Exception as err:
                _LOG.debug("Haier localKey refresh skipped/failed: %s", type(err).__name__)
                return None
            self._persist_device_key(clean_did, key, vers)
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
        lan_found = await async_udiscovery_sweep(timeout=timeout)
        cloud_devs = []
        if creds.has_auth:
            _tok, upd, changed = await client.ensure_access_token(creds)
            if changed:
                await self._save_creds(upd)
                creds = upd
            cloud_devs = await client.list_devices(creds)

        cur = dict((self.entry.options or {}).get("haier") or {})
        devs = [dict(d) for d in (cur.get("devices") or ()) if isinstance(d, Mapping)]
        prev_keys: dict[str, tuple[str, Any]] = {}
        by_mac: dict[str, dict[str, Any]] = {}
        by_host: dict[str, dict[str, Any]] = {}
        for d in devs:
            m = _norm_did(d.get("mac"))
            if m:
                by_mac[m] = d
                prev_keys[m] = (str(d.get("key") or ""), d.get("localkey_version"))
            h = str(d.get("host") or "").strip()
            if h:
                by_host[h] = d
                prev_keys.setdefault(_norm_did(h), (str(d.get("key") or ""), d.get("localkey_version")))

        cloud_by_id = {_norm_did(c.device_id): c for c in cloud_devs}
        lan_by_id = {_norm_did(i.device_id): i for i in lan_found if i.device_id}

        rt_obj = rt or getattr(self.entry, "runtime_data", None)
        all_ids: list[str] = list(dict.fromkeys([*lan_by_id.keys(), *cloud_by_id.keys()]))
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
                            if rt_obj is not None and hasattr(self.hass, "async_create_task"):
                                self.hass.async_create_task(
                                    async_apply_live_haier_profile(
                                        rt_obj, eff_model, raw_did=did
                                    )
                                )

        saved = {"enabled": bool(cur.get("enabled", False) or devs), "devices": devs}
        if rt_obj is not None:
            transports = getattr(getattr(rt_obj, "stack", None), "transports", None) or ()
            for d in devs:
                key_val = str(d.get("key") or "")
                if not key_val:
                    continue
                ident = str(d.get("mac") or d.get("host") or "")
                vers_val = d.get("localkey_version")
                if prev_keys.get(_norm_did(ident)) == (key_val, vers_val):
                    continue
                for tr in transports:
                    upd = getattr(tr, "hot_update_key", None)
                    if callable(upd):
                        upd(ident, key_val, vers_val)
        if saved != cur and (cur or devs):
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


def haier_manager(hass: HomeAssistant, entry: Any) -> HaierAccountManager:
    """Return per-entry :class:`HaierAccountManager` stored under ``hass.data[DOMAIN]``."""
    managers = hass.data.setdefault(DOMAIN, {}).setdefault("_haier_managers", {})
    eid = str(getattr(entry, "entry_id", DOMAIN))
    mgr = managers.get(eid)
    if mgr is None or mgr.entry is not entry:
        mgr = HaierAccountManager(hass, entry)
        managers[eid] = mgr
    return mgr


__all__ = ["INJECT_HAIER_CLOUD", "STORE_KEY", "HaierAccountManager", "haier_manager"]
