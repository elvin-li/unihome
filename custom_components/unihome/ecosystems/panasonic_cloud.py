"""Home Assistant Store-backed account manager for Panasonic Smart China (``app.psmartcloud.com``).

Zero startup overhead when unconfigured: nothing is read from ``Store`` or network
until the user signs in or has configured Panasonic China cloud appliances.
All sensitive credentials (``password``, ``ss_id``, and per-device cloud ``token``s) live
exclusively in HA ``Store`` and are never written to ``entry.options`` or WS responses.
"""
from __future__ import annotations

import asyncio
import inspect
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .._util import update_entry_options
from ..const import DOMAIN
from .base import EcosystemAdapter, make_private_store

if TYPE_CHECKING:
    from unihome.platforms.panasonic.china_cloud import PanasonicChinaCredentials, PanasonicChinaSession

STORE_VERSION = 1
STORE_KEY = f"{DOMAIN}.panasonic_account"
INJECT_PANASONIC_SESSION = "panasonic_cloud_session"


def _is_legacy_flat_panasonic(raw: Mapping[str, Any]) -> bool:
    return any(k in raw for k in ("ss_id", "username", "password", "device_tokens"))


class PanasonicAccountManager(EcosystemAdapter):
    """Single-session HA Store manager for Panasonic Smart China cloud."""

    @property
    def ecosystem_id(self) -> str:
        return "panasonic_cloud"

    @property
    def is_ecosystem_active(self) -> bool:
        return bool(self._creds is not None)

    def __init__(self, hass: HomeAssistant, entry: Any) -> None:
        self.hass = hass
        self.entry = entry
        self._store: Any = make_private_store(hass, STORE_VERSION, STORE_KEY, store_cls=Store)
        self._loaded = False
        self._creds: PanasonicChinaCredentials | None = None
        self._session_obj: PanasonicChinaSession | None = None
        self._http_session: Any = None
        self._lock = asyncio.Lock()
        self._store_lock = asyncio.Lock()

    def _get_store_lock(self) -> asyncio.Lock:
        lock = getattr(self, "_store_lock", None)
        if lock is None:
            lock = self._store_lock = asyncio.Lock()
        return lock

    def _cache_bucket(self) -> dict[str, Any]:
        return self.hass.data.setdefault(DOMAIN, {}).setdefault("_panasonic_account", {})

    def _entry_id(self) -> str:
        return str(getattr(self.entry, "entry_id", DOMAIN) or DOMAIN)

    async def async_load(self) -> PanasonicChinaCredentials:
        from unihome.platforms.panasonic.china_cloud import PanasonicChinaCredentials

        eid = self._entry_id()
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
            is_legacy = isinstance(raw, Mapping) and _is_legacy_flat_panasonic(raw)
            entry_raw = raw if is_legacy else (raw.get(eid) if isinstance(raw, Mapping) else raw)
            creds = PanasonicChinaCredentials.from_store(entry_raw)
            if is_legacy and (
                creds.has_session or creds.has_login_creds or bool(creds.ss_id) or bool(creds.device_tokens)
            ):
                await self._save_creds_locked(creds, eid=eid)
                return creds
            bucket[eid] = creds
            self._creds = creds
            self._loaded = True
            return creds

    async def _save_creds_locked(
        self,
        creds: PanasonicChinaCredentials,
        *,
        eid: str | None = None,
    ) -> None:
        eff_eid = eid or self._entry_id()
        self._cache_bucket()[eff_eid] = creds
        self._creds = creds
        self._loaded = True
        raw = await self._store.async_load()
        is_legacy = isinstance(raw, Mapping) and _is_legacy_flat_panasonic(raw)
        data = dict(raw) if isinstance(raw, Mapping) and not is_legacy else {}
        new_store = creds.to_store()
        if is_legacy or data.get(eff_eid) != new_store:
            data[eff_eid] = new_store
            await self._store.async_save(data)

    async def _save_creds(self, creds: PanasonicChinaCredentials) -> None:
        async with self._get_store_lock():
            await self._save_creds_locked(creds)

    def _build_session(self, creds: PanasonicChinaCredentials) -> PanasonicChinaSession:
        from unihome.platforms.panasonic.china_cloud import PanasonicChinaSession

        injected = (self.hass.data.get(DOMAIN) or {}).get(INJECT_PANASONIC_SESSION)
        if injected is not None:
            return injected
        http_sess = self._http_session
        if http_sess is None:
            try:
                from homeassistant.helpers.aiohttp_client import async_get_clientsession

                http_sess = async_get_clientsession(self.hass)
            except Exception:
                http_sess = None
        self._http_session = http_sess
        if self._session_obj is None:
            self._session_obj = PanasonicChinaSession(
                http_sess,
                creds,
                on_update=self._save_creds,
            )
        else:
            self._session_obj.creds = creds
        return self._session_obj

    async def async_cloud_session(self) -> tuple[PanasonicChinaSession, dict[str, str]] | None:
        creds = await self.async_load()
        if not creds.has_session and not creds.has_login_creds:
            return None
        sess = self._build_session(creds)
        return sess, dict(creds.device_tokens)

    @staticmethod
    def _build_cloud_device_records(raw_devices: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
        from unihome.platforms.panasonic.china_protocols import (
            DEVICE_SUBTYPE_UNSUPPORTED,
            detect_device_subtype,
            extract_device_category,
            model_for_china_subtype,
        )

        rows: list[dict[str, Any]] = []
        for dev_id, params in sorted(raw_devices.items()):
            cat = extract_device_category(dev_id) or ""
            sub_id = str(params.get("devSubTypeId") or "").strip()
            subtype = detect_device_subtype(dev_id, params)
            if subtype == DEVICE_SUBTYPE_UNSUPPORTED:
                continue
            rows.append(
                {
                    "device_id": dev_id,
                    "name": str(params.get("deviceName") or params.get("nickName") or dev_id).strip(),
                    "category": cat,
                    "subtype": subtype,
                    "dev_sub_type_id": sub_id,
                    "model": model_for_china_subtype(subtype, cat),
                    "enabled": True,
                }
            )
        return rows

    def _update_entry_cloud_devices(self, cloud_devices: list[dict[str, Any]]) -> None:
        if self.entry is None:
            return
        cur = dict((getattr(self.entry, "options", None) or {}).get("panasonic") or {})
        lan_devs = list(cur.get("devices") or ())
        new_pana = {
            **cur,
            "enabled": bool(cloud_devices or lan_devs or cur.get("enabled")),
            "devices": lan_devs,
            "cloud_devices": cloud_devices,
        }
        update_entry_options(self.hass, self.entry, panasonic=new_pana)

    async def async_status(self) -> dict[str, Any]:
        creds = await self.async_load()
        opts = getattr(self.entry, "options", None) or {}
        pana = opts.get("panasonic") if isinstance(opts.get("panasonic"), Mapping) else {}
        cloud_devs = list(pana.get("cloud_devices") or ())
        return {
            "logged_in": bool(creds.has_session or creds.has_login_creds),
            "account_hint": creds.account_hint,
            "has_session": creds.has_session,
            "device_count": len(cloud_devs),
            "cloud_devices": [
                {
                    "device_id": str(d.get("device_id") or ""),
                    "name": str(d.get("name") or ""),
                    "category": str(d.get("category") or ""),
                    "subtype": str(d.get("subtype") or ""),
                    "model": str(d.get("model") or ""),
                }
                for d in cloud_devs
                if isinstance(d, Mapping)
            ],
        }

    async def async_login(self, username: str, password: str) -> dict[str, Any]:
        async with self._lock:
            creds = await self.async_load()
            sess = self._build_session(creds)
            new_creds, raw_devices = await sess.async_login(username, password)
            await self._save_creds(new_creds)
            cloud_devs = self._build_cloud_device_records(raw_devices)
            self._update_entry_cloud_devices(cloud_devs)
            return {
                "ok": True,
                "synced": len(cloud_devs),
                "panasonic_account": await self.async_status(),
            }

    async def async_sync(self) -> dict[str, Any]:
        async with self._lock:
            creds = await self.async_load()
            if not creds.has_session and not creds.has_login_creds:
                raise ValueError("Please sign in to Panasonic Smart China first")
            sess = self._build_session(creds)
            raw_devices = await sess.async_list_bound_devices()
            if raw_devices is None:
                refreshed = await sess.async_refresh_session(sess.generation)
                if not refreshed:
                    raise RuntimeError("Panasonic Smart China session expired (wait for cooldown or re-login)")
                raw_devices = await sess.async_list_bound_devices()
                if raw_devices is None:
                    raise RuntimeError("Failed to query Panasonic Smart China bound devices after session refresh")
            updated_tokens = dict(sess.creds.device_tokens)
            for dev_id, params in raw_devices.items():
                tok = str(params.get("token") or "").strip()
                if tok:
                    updated_tokens[dev_id] = tok
            sess.creds.device_tokens = updated_tokens
            await self._save_creds(sess.creds)
            cloud_devs = self._build_cloud_device_records(raw_devices)
            self._update_entry_cloud_devices(cloud_devs)
            return {
                "ok": True,
                "synced": len(cloud_devs),
                "panasonic_account": await self.async_status(),
            }

    async def async_logout(self) -> dict[str, Any]:
        from unihome.platforms.panasonic.china_cloud import PanasonicChinaCredentials

        async with self._lock:
            eid = self._entry_id()
            old_sess, self._session_obj = self._session_obj, None
            if old_sess is not None:
                close_fn = getattr(old_sess, "close", None)
                if callable(close_fn):
                    res = close_fn()
                    if inspect.isawaitable(res):
                        await res
            async with self._get_store_lock():
                self._cache_bucket().pop(eid, None)
                self._creds = PanasonicChinaCredentials()
                raw = await self._store.async_load()
                if isinstance(raw, Mapping):
                    if _is_legacy_flat_panasonic(raw):
                        await self._store.async_save({})
                    elif eid in raw:
                        data = dict(raw)
                        data.pop(eid, None)
                        await self._store.async_save(data)
            if self.entry is not None:
                cur = dict((getattr(self.entry, "options", None) or {}).get("panasonic") or {})
                lan_devs = list(cur.get("devices") or ())
                new_pana = {
                    **cur,
                    "enabled": bool(lan_devs),
                    "devices": lan_devs,
                    "cloud_devices": [],
                }
                update_entry_options(self.hass, self.entry, panasonic=new_pana)
            return {
                "ok": True,
                "panasonic_account": await self.async_status(),
            }


def panasonic_manager(hass: HomeAssistant, entry: Any) -> PanasonicAccountManager:
    """Return per-config-entry singleton :class:`PanasonicAccountManager`."""
    managers = hass.data.setdefault(DOMAIN, {}).setdefault("_panasonic_managers", {})
    eid = str(getattr(entry, "entry_id", DOMAIN) or DOMAIN)
    mgr = managers.get(eid)
    if mgr is None or mgr.entry is not entry:
        mgr = PanasonicAccountManager(hass, entry)
        managers[eid] = mgr
    return mgr
