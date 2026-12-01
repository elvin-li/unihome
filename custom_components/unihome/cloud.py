"""One cloud login (QR) -> device list, rooms, miio tokens, BLE bindkeys, central cert.

:class:`CloudAccountManager` is the HA side of the cloud lane. It drives the panel's QR login
(``unihome/cloud_login_start`` / ``unihome/cloud_login_poll``), runs the account sync once the
user confirms in the Mi Home app, and keeps the result in a private HA ``Store``. It then acts
as the stack's providers:

* ``devices()`` / ``cloud()``  -> :class:`unihome.stack.TokenProvider`
* ``central_cert()``           -> :class:`unihome.stack.CertProvider`
* ``key_provider()``           -> :class:`unihome.ble.KeyProvider`

Nothing here logs a token, a key or a certificate. The user never types a secret.
"""
from __future__ import annotations

import base64
import logging
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import Any

_LOG = logging.getLogger(__name__)

SNAPSHOT_KEY = "unihome.cloud_account"
TOKEN_KEY = "unihome.cloud_token"
STORE_VERSION = 1
QR_MAX_BYTES = 256 * 1024

_DEVICE_FIELDS = ("did", "model", "name", "ip", "token", "mac", "parent_did", "protocol", "urn")


class LoginError(Exception):
    """Readable, secret-free login failure for the panel."""


class StoreTokenStore:
    """:class:`unihome.transports.cloud.TokenStore` on top of an HA ``Store``."""

    def __init__(self, store: Any) -> None:
        self._store = store

    async def load(self) -> dict[str, Any] | None:
        data = await self._store.async_load()
        return dict(data) if data else None

    async def save(self, data: dict[str, Any]) -> None:
        await self._store.async_save(dict(data))

    async def clear(self) -> None:
        remove = getattr(self._store, "async_remove", None)
        if callable(remove):
            await remove()
        else:
            await self._store.async_save({})

    def __repr__(self) -> str:
        return "StoreTokenStore(<private>)"


def snapshot_to_dict(snap: Any) -> dict[str, Any]:
    """AccountSnapshot -> JSON-able dict for the private store."""
    rooms: dict[str, tuple[str, str]] = {}
    for home in getattr(snap, "homes", None) or ():
        for room in getattr(home, "rooms", None) or ():
            for did in room.dids:
                rooms[did] = (room.name, home.name)
    tokens = dict(getattr(snap, "miio_tokens", None) or {})
    devices = []
    for d in getattr(snap, "devices", None) or ():
        row = {f: getattr(d, f, None) for f in _DEVICE_FIELDS}
        row["token"] = row["token"] or tokens.get(d.did)
        room = rooms.get(d.did)
        if room:
            row["room"], row["home"] = room
        devices.append(row)
    cert = getattr(snap, "central_cert", None)
    central = None
    if cert is not None:
        key = cert.key_pem.decode() if isinstance(cert.key_pem, bytes) else str(cert.key_pem)
        central = {"cn": cert.cn, "cert_pem": str(cert.cert_pem), "key_pem": key,
                   "ca_pem": str(getattr(cert, "ca_pem", "") or "")}
    return {
        "region": getattr(snap, "region", "cn"),
        "auth_style": getattr(snap, "auth_style", ""),
        "user_id": str(getattr(snap, "user_id", "") or ""),
        "devices": devices,
        "bindkeys": dict(getattr(snap, "ble_bindkeys", None) or {}),
        "central": central,
        "warnings": [str(w)[:200] for w in getattr(snap, "warnings", None) or ()][:50],
        "fetched_at": float(getattr(snap, "fetched_at", 0) or time.time()),
    }


def _default_login_manager(region: str, token_store: Any) -> Any:
    from unihome.transports.cloud import CloudEndpoints, LegacyAuth, LoginManager

    endpoints = CloudEndpoints.for_region(region)
    return LoginManager(make_legacy=lambda: LegacyAuth(endpoints, token_store))


async def _default_sync(api: Any, region: str) -> Any:
    from unihome.transports.cloud import sync_account

    return await sync_account(api, region=region)


def _default_restore(region: str, token_store: Any) -> Any:
    """API object from a saved session token. No network until the first request."""
    from unihome.transports.cloud import CloudEndpoints, LegacyApi, LegacyAuth

    return LegacyApi(LegacyAuth(CloudEndpoints.for_region(region), token_store))


class CloudAccountManager:
    def __init__(
        self,
        hass: Any,
        *,
        store_factory: Callable[[str], Any] | None = None,
        login_factory: Callable[[str, Any], Any] = _default_login_manager,
        sync: Callable[[Any, str], Awaitable[Any]] = _default_sync,
        restore: Callable[[str, Any], Any] | None = _default_restore,
        fetch_qr: Callable[[str], Awaitable[str | None]] | None = None,
        manual_bindkeys: Callable[[], Mapping[str, str]] | None = None,
    ) -> None:
        self.hass = hass
        if store_factory is None:
            from homeassistant.helpers.storage import Store

            def store_factory(key: str) -> Any:
                return Store(hass, STORE_VERSION, key, private=True)

        self._snap_store = store_factory(SNAPSHOT_KEY)
        self.token_store = StoreTokenStore(store_factory(TOKEN_KEY))
        self._login_factory = login_factory
        self._sync = sync
        self._restore = restore
        self._fetch_qr = fetch_qr
        self._manual_bindkeys = manual_bindkeys or (lambda: {})
        self.data: dict[str, Any] = {}
        self.api: Any = None
        self._logins: dict[str, tuple[Any, str]] = {}    # flow id -> (manager, region)
        self._done: dict[str, dict[str, Any]] = {}

    # ---------------------------------------------------------------- persistence

    async def async_load(self) -> None:
        self.data = dict(await self._snap_store.async_load() or {})
        if self.data and self.api is None and self._restore is not None:
            if await self.token_store.load():
                try:
                    self.api = self._restore(self.data.get("region", "cn"), self.token_store)
                except Exception as exc:
                    _LOG.warning("cloud session could not be restored: %s", type(exc).__name__)

    async def async_logout(self) -> None:
        self.data, self.api = {}, None
        await self._snap_store.async_save({})
        await self.token_store.clear()

    @property
    def logged_in(self) -> bool:
        return bool(self.data)

    def summary(self) -> dict[str, Any]:
        """Secret-free account summary for the panel / diagnostics."""
        d = self.data
        return {
            "logged_in": self.logged_in,
            "region": d.get("region"),
            "auth_style": d.get("auth_style"),
            "devices": len(d.get("devices") or ()),
            "with_token": sum(1 for x in d.get("devices") or () if x.get("token")),
            "bindkeys": len(d.get("bindkeys") or ()),
            "central_cert": bool(d.get("central")),
            "rooms": sorted({x["room"] for x in d.get("devices") or () if x.get("room")}),
            "warnings": list(d.get("warnings") or ()),
            "fetched_at": d.get("fetched_at"),
        }

    # ------------------------------------------------------------------ providers

    def devices(self) -> Iterable[Any]:
        from unihome.core.types import DeviceInfo

        out = []
        for row in self.data.get("devices") or ():
            if not row.get("did"):
                continue
            extra = {k: row[k] for k in ("room", "home") if row.get(k)}
            out.append(DeviceInfo(
                did=str(row["did"]), model=str(row.get("model") or ""), name=str(row.get("name") or ""),
                urn=str(row.get("urn") or ""), token=row.get("token") or None, ip=row.get("ip") or None,
                mac=row.get("mac") or None, parent_did=row.get("parent_did") or None,
                protocol=str(row.get("protocol") or ""), extra=extra))
        return out

    def cloud(self) -> Mapping[str, Any] | None:
        if self.api is None:
            return None
        return {"api": self.api, "oauth": None, "region": self.data.get("region", "cn")}

    def central_cert(self) -> Any | None:
        c = self.data.get("central") or {}
        if not c.get("cert_pem") or not c.get("key_pem") or not c.get("ca_pem"):
            return None      # the hub's CA is needed for mutual TLS; see contract request
        from unihome.transports.central_mips import CertBundle

        return CertBundle(ca_pem=c["ca_pem"].encode(), cert_pem=c["cert_pem"].encode(),
                          key_pem=c["key_pem"].encode(), client_id=c.get("cn", ""))

    def key_entries(self) -> list[Any]:
        from unihome.ble import BleKeyInfo

        entries: dict[str, Any] = {}
        keys = self.data.get("bindkeys") or {}
        for row in self.data.get("devices") or ():
            mac, key = row.get("mac"), keys.get(row.get("did"))
            if not mac:
                continue
            try:
                entries[mac.upper()] = BleKeyInfo.from_hex(mac, key or "", did=row["did"],
                                                           model=row.get("model") or "",
                                                           name=row.get("name") or "")
            except ValueError:
                _LOG.debug("skipping malformed bindkey for one device")
        for mac, key in (self._manual_bindkeys() or {}).items():
            try:
                prev = entries.get(mac.upper())
                kw = {"did": prev.did, "model": prev.model, "name": prev.name} if prev else {}
                entries[mac.upper()] = BleKeyInfo.from_hex(mac, key, **kw)
            except ValueError:
                _LOG.debug("skipping malformed manual bindkey")
        return list(entries.values())

    def key_provider(self) -> Any:
        from unihome.ble import CachedKeyProvider

        return CachedKeyProvider(self.key_entries())

    # ---------------------------------------------------------------------- login

    async def async_login_start(self, region: str) -> dict[str, Any]:
        mgr = self._login_factory(region, self.token_store)
        try:
            start = await mgr.start("qr")
        except Exception as exc:
            raise LoginError(f"QR login could not start: {type(exc).__name__}") from exc
        self._logins[start.flow_id] = (mgr, region)
        qr_url = getattr(start, "qr_image_url", "") or ""
        qr = qr_url
        if qr_url and self._fetch_qr is not None:
            try:
                qr = await self._fetch_qr(qr_url) or qr_url
            except Exception:
                qr = qr_url
        return {"session": start.flow_id, "url": start.url, "qr": qr, "qr_url": qr_url,
                "expires_in": getattr(start, "expires_in", 0), "done": False, "error": None}

    async def async_login_poll(self, flow_id: str) -> dict[str, Any]:
        if flow_id in self._done:
            return self._done[flow_id]
        entry = self._logins.get(flow_id)
        if entry is None:
            return {"done": False, "error": "unknown or expired login", "state": "expired"}
        mgr, region = entry
        st = await mgr.poll(flow_id)
        if st.state == "pending":
            return {"done": False, "error": None, "state": "pending"}
        if st.state != "done":
            self._logins.pop(flow_id, None)
            return {"done": False, "error": st.error or st.state, "state": st.state}
        api = mgr.take_api(flow_id)
        self._logins.pop(flow_id, None)
        try:
            snap = await self._sync(api, region)
        except Exception as exc:
            _LOG.warning("cloud account sync failed: %s", type(exc).__name__)
            return {"done": False, "error": f"account sync failed: {type(exc).__name__}", "state": "error"}
        self.data = snapshot_to_dict(snap)
        self.api = api
        await self._snap_store.async_save(self.data)
        res = {"done": True, "error": None, "state": "done", "account": self.summary()}
        self._done[flow_id] = res
        _LOG.info("cloud login done: %d device(s)", len(self.data["devices"]))
        return res

    async def async_close(self) -> None:
        for mgr, _ in self._logins.values():
            close = getattr(mgr, "close", None)
            if callable(close):
                try:
                    await close()
                except Exception:
                    pass
        self._logins.clear()


def make_qr_fetcher(session: Any) -> Callable[[str], Awaitable[str | None]]:
    """Fetch the account server's QR PNG and inline it as a data URL for the panel."""

    async def fetch(url: str) -> str | None:
        if not url.startswith("https://"):
            return None
        async with session.get(url) as r:
            if r.status != 200:
                return None
            body = await r.content.read(QR_MAX_BYTES + 1)
            if len(body) > QR_MAX_BYTES:
                return None
            ctype = (r.headers.get("Content-Type") or "image/png").split(";")[0].strip()
            if not ctype.startswith("image/"):
                return None
            return f"data:{ctype};base64,{base64.b64encode(body).decode()}"

    return fetch
