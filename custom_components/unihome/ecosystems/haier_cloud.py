# ruff: noqa: E402, F401, F811, F821, F822
"""Home Assistant manager for Haier cloud auth, LAN discovery, and automatic localKey refresh.

Zero startup overhead when unconfigured: nothing loads or runs until an account signs in
or a Haier uSS v2 session requests key rotation recovery.
"""
from __future__ import annotations

from .._split_loader import load_split_part as _load_split_part


import asyncio
import contextlib
import logging
import time
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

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


from .base import EcosystemAdapter


_load_split_part('_haier_cloud_haieraccountmanager_1_1', globals())
_load_split_part('_haier_cloud_haieraccountmanager_2_2', globals())
class HaierAccountManager(_HaierAccountManagerSplitMixin1, _HaierAccountManagerSplitMixin2, EcosystemAdapter):
    """Private Store-backed Haier SmartHome account and localKey refresh coordinator."""
    def __init__(self, hass: HomeAssistant, entry: Any) -> None:
        self.hass = hass
        self.entry = entry
        self._store: Store[dict[str, Any]] = Store(hass, STORE_VERSION, STORE_KEY, private=True)
        self._loaded = False
        self._creds: HaierCredentials | None = None
        self._locks: dict[str, asyncio.Lock] = {}
        self._cloud_client_session: Any = None
        self._cloud_client: HaierCloudClient | None = None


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
