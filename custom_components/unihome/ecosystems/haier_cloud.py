"""Home Assistant manager for Haier cloud auth, LAN discovery, and automatic localKey refresh.

Zero startup overhead when unconfigured: nothing loads or runs until an account signs in
or a Haier uSS v2 session requests key rotation recovery.
"""
from __future__ import annotations



import asyncio
import contextlib
from dataclasses import replace
import logging
import time
from collections.abc import Mapping, Sequence
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .._util import update_entry_options
from ..const import DOMAIN
from unihome.platforms.haier.cloud import (
    HaierCloudClient,
    HaierCloudError,
    HaierCredentials,
    _mask_account,
    scrub_haier_url as _scrub_url,  # noqa: F401
)
from unihome.platforms.haier.profiles import (
    HAIER_PROFILES,
    profile_for,
    profile_from_digital_model,
    register_profile,
)
from unihome.platforms.haier.transport import _prime_spec
from unihome.platforms.haier.uss import USS_PORT, async_udiscovery_sweep
from .payload import redact_haier_devices
from .base import EcosystemAdapter, make_private_store

_LOG = logging.getLogger(__name__)
STORE_VERSION = 1
STORE_KEY = f"{DOMAIN}.haier_account"
INJECT_HAIER_CLOUD = "haier_cloud_client"


def cache_haier_local_key(
    hass: Any,
    *,
    mac: Any = "",
    host: Any = "",
    key: str = "",
    vers: int | None = None,
) -> None:
    """Mirror a Haier localKey into the per-hass runtime vault."""
    clean_key = str(key or "").strip()
    if not clean_key or hass is None or not isinstance(getattr(hass, "data", None), dict):
        return
    rec: dict[str, Any] = {"key": clean_key}
    if vers is not None:
        rec["localkey_version"] = int(vers)
    bucket = hass.data.setdefault(DOMAIN, {}).setdefault("_haier_local_keys", {})
    for ident in (_norm_did(mac), _norm_did(host)):
        if ident:
            bucket[ident] = dict(rec)


def resolve_haier_local_key(
    hass: Any = None,
    *,
    mac: Any = "",
    host: Any = "",
    fallback: Any = "",
) -> str:
    """Resolve a Haier localKey from *fallback* or per-hass private Store cache."""
    fb = str(fallback or "").strip()
    if fb:
        return fb
    if hass is None or not isinstance(getattr(hass, "data", None), Mapping):
        return ""
    dom = hass.data.get(DOMAIN)
    bucket = dom.get("_haier_local_keys") if isinstance(dom, Mapping) else None
    if not isinstance(bucket, Mapping):
        return ""
    for ident in (_norm_did(mac), _norm_did(host)):
        if not ident:
            continue
        hit = bucket.get(ident)
        if isinstance(hit, Mapping) and hit.get("key"):
            return str(hit["key"])
    return ""


def _norm_did(raw: Any) -> str:
    return str(raw or "").replace(":", "").replace("-", "").strip().upper()


def _is_legacy_flat_haier(raw: Mapping[str, Any]) -> bool:
    return any(k in raw for k in ("access_token", "refresh_token", "username"))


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
        cid = str(acct.get("client_id") or "").strip()
        raw_src = str(acct.get("app_source") or "").strip()
        default_src = "oauth" if (cid and not (user and pw)) else "wxapp"
        return HaierCredentials(
            access_token=tok,
            refresh_token=rtok,
            client_id=cid,
            app_source=raw_src or default_src,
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
    try:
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
    except asyncio.CancelledError:
        raise
    except Exception:
        _LOG.debug("async_apply_live_haier_profile failed for %s", model, exc_info=True)




class HaierAccountManager(EcosystemAdapter):
    """Private Store-backed Haier SmartHome account and localKey refresh coordinator."""
    def __init__(self, hass: HomeAssistant, entry: Any) -> None:
        self.hass = hass
        self.entry = entry
        self._store: Any = make_private_store(hass, STORE_VERSION, STORE_KEY, store_cls=Store)
        self._loaded = False
        self._creds: HaierCredentials | None = None
        self._locks: dict[str, asyncio.Lock] = {}
        self._cloud_client_session: Any = None
        self._cloud_client: HaierCloudClient | None = None

    @property
    def ecosystem_id(self) -> str:
        return "haier_cloud"
    @property
    def is_ecosystem_active(self) -> bool:
        return bool(self._creds is not None)
    def _get_lock(self, key: str) -> asyncio.Lock:
        locks = getattr(self, "_locks", None)
        if locks is None:
            locks = self._locks = {}
        return locks.setdefault(key, asyncio.Lock())

    def _get_store_lock(self) -> asyncio.Lock:
        return self._get_lock("_store")

    def _get_token_lock(self) -> asyncio.Lock:
        return self._get_lock("_token")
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
    async def _ensure_valid_creds(self, *, force_refresh: bool = False) -> HaierCredentials:
        """Singleflight OAuth access_token check/refresh serialized per account."""
        creds = await self.async_load()
        if not creds.has_auth:
            return creds
        now = time.time()
        if not force_refresh and creds.access_token and creds.expires_at > now + 60.0:
            return creds
        async with self._get_token_lock():
            creds = await self.async_load()
            if not creds.has_auth:
                return creds
            if not force_refresh and creds.access_token and creds.expires_at > time.time() + 60.0:
                return creds
            client = self._client()
            req_creds = replace(creds, expires_at=1.0) if force_refresh else creds
            _tok, upd, changed = await client.ensure_access_token(req_creds)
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
            except Exception as first_err:
                can_refresh = bool(creds.refresh_token or (creds.username and creds.password))
                if not can_refresh:
                    _LOG.warning(
                        "Haier localKey refresh failed for *%s (%s); re-login required",
                        clean_did[-4:],
                        getattr(first_err, "code", type(first_err).__name__),
                    )
                    return None
                try:
                    creds = await self._ensure_valid_creds(force_refresh=True)
                    key, vers = await client.fetch_local_key(creds, clean_did)
                except Exception as retry_err:
                    _LOG.warning(
                        "Haier localKey refresh failed after token refresh for *%s: %s",
                        clean_did[-4:],
                        getattr(retry_err, "code", type(retry_err).__name__),
                    )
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
        if pending_dm_profiles and not will_reload and rt_obj is not None:
            spawn_fn = getattr(rt_obj, "_spawn", None)
            for eff_model, dm_did in pending_dm_profiles:
                coro = async_apply_live_haier_profile(rt_obj, eff_model, raw_did=dm_did)
                if callable(spawn_fn):
                    spawn_fn(coro, background=True, name=f"unihome_haier_dm:{dm_did}")
                elif hasattr(self.hass, "async_create_task"):
                    task = self.hass.async_create_task(coro)
                    if hasattr(task, "add_done_callback"):
                        task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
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


def haier_manager(hass: HomeAssistant, entry: Any) -> HaierAccountManager:
    """Return per-entry :class:`HaierAccountManager` stored under ``hass.data[DOMAIN]``."""
    managers = hass.data.setdefault(DOMAIN, {}).setdefault("_haier_managers", {})
    eid = str(getattr(entry, "entry_id", DOMAIN))
    mgr = managers.get(eid)
    if mgr is None or mgr.entry is not entry:
        mgr = HaierAccountManager(hass, entry)
        managers[eid] = mgr
    return mgr


def __getattr__(name: str) -> Any:
    if name in ("HaierCloudClient", "HaierCloudError", "HaierCredentials", "_mask_account"):
        from unihome.platforms.haier import cloud as _mod

        val = getattr(_mod, name)
        globals()[name] = val
        return val
    if name in ("HAIER_PROFILES", "profile_from_digital_model", "register_profile"):
        from unihome.platforms.haier import profiles as _mod

        val = getattr(_mod, name)
        globals()[name] = val
        return val
    if name in ("USS_PORT", "async_udiscovery_sweep"):
        from unihome.platforms.haier import uss as _mod

        val = getattr(_mod, name)
        globals()[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["INJECT_HAIER_CLOUD", "STORE_KEY", "HaierAccountManager", "cache_haier_local_key", "haier_manager", "resolve_haier_local_key"]
