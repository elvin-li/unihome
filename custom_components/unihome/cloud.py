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

import asyncio
import base64
import inspect
import logging
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import Any
from urllib.parse import parse_qs, urlsplit

from .redact import MASK, mask_middle

_LOG = logging.getLogger(__name__)


def _active_xiaomi_home_entries(hass: Any) -> list[Any]:
    """Return enabled ``xiaomi_home`` config entries (empty when disabled/absent)."""
    mgr = getattr(hass, "config_entries", None)
    fn = getattr(mgr, "async_entries", None) if mgr is not None else None
    if not callable(fn):
        return []
    try:
        return [e for e in fn("xiaomi_home") if getattr(e, "disabled_by", None) is None]
    except Exception:
        return []


def _active_xiaomi_home_client_ids(hass: Any) -> set[str]:
    """Return virtual_did values used by active ``xiaomi_home`` entries."""
    ids: set[str] = set()
    for entry in _active_xiaomi_home_entries(hass):
        data = getattr(entry, "data", None)
        if isinstance(data, Mapping):
            vid = str(data.get("virtual_did") or "").strip()
            if vid:
                ids.add(vid)
    return ids

SNAPSHOT_KEY = "unihome.cloud_account"
TOKEN_KEY = "unihome.cloud_token"
STORE_VERSION = 1
QR_MAX_BYTES = 256 * 1024
QR_TIMEOUT_S = 10.0
MAX_ACTIVE_LOGINS = 16
MAX_DONE_LOGINS = 32


async def _close_obj(obj: Any) -> None:
    close = getattr(obj, "close", None)
    if callable(close):
        try:
            res = close()
            if inspect.isawaitable(res):
                await res
        except Exception:
            pass

_DEVICE_FIELDS = ("did", "model", "name", "ip", "token", "mac", "parent_did", "protocol", "urn")


class LoginError(Exception):
    """Readable, secret-free login failure for the panel."""


def is_auth_error(exc: BaseException | None) -> bool:
    """True when ``exc`` (or anything in its cause chain) says the cloud session is dead.

    The router wraps transport errors, so the chain is walked. Matching is by class name as
    well, so a stack built without the cloud package still classifies correctly."""
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        for cls in type(exc).__mro__:
            if cls.__name__ in ("AuthError", "TwoFactorRequired"):
                return True
        exc = exc.__cause__ or exc.__context__
    return False


class LiveCloudApi:
    """The API object handed to cloud transports: always the account's *current* session.

    After a reauth (backlog P0-1) the account holds a new session and every transport sees
    it through this object, so cloud paths resume without rebuilding the stack.

    Coroutine methods report an auth failure to the account before re-raising it."""

    def __init__(self, account: CloudAccountManager) -> None:
        object.__setattr__(self, "_account", account)

    def __getattr__(self, name: str) -> Any:
        api = self._account.api
        if api is None:
            raise AttributeError(name)
        attr = getattr(api, name)
        if not inspect.iscoroutinefunction(attr):
            return attr
        account = self._account

        async def call(*args: Any, **kwargs: Any) -> Any:
            try:
                return await attr(*args, **kwargs)
            except Exception as exc:
                if is_auth_error(exc):
                    account.report_auth_error(exc)
                raise

        return call

    def __repr__(self) -> str:
        return "LiveCloudApi(<session>)"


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
        fw = cloud_fw_version(getattr(d, "extra", None))
        if fw:
            row["fw_version"] = fw
        devices.append(row)
    cert = getattr(snap, "central_cert", None)
    central = None
    if cert is not None:
        key = cert.key_pem.decode() if isinstance(cert.key_pem, bytes) else str(cert.key_pem)
        central = {"cn": cert.cn, "cert_pem": str(cert.cert_pem), "key_pem": key,
                   "ca_pem": str(getattr(cert, "ca_pem", "") or ""),
                   "client_id": str(getattr(cert, "client_id", "") or "")}
    scenes = []
    for s in getattr(snap, "scenes", None) or ():
        sid = str(getattr(s, "id", "") or "").strip()
        sname = str(getattr(s, "name", "") or "").strip()
        if sid and sname:
            scenes.append({
                "id": sid,
                "name": sname[:120],
                "home_id": str(getattr(s, "home_id", "") or "").strip(),
                "icon": str(getattr(s, "icon", "") or "").strip(),
            })
    return {
        "region": getattr(snap, "region", "cn"),
        "auth_style": getattr(snap, "auth_style", ""),
        "user_id": str(getattr(snap, "user_id", "") or ""),
        "devices": devices,
        "scenes": scenes,
        "bindkeys": dict(getattr(snap, "ble_bindkeys", None) or {}),
        "central": central,
        "warnings": [str(w)[:200] for w in getattr(snap, "warnings", None) or ()][:50],
        "fetched_at": float(getattr(snap, "fetched_at", 0) or time.time()),
    }


def cloud_fw_version(extra: Any) -> str:
    """Firmware version from a cloud device-list row (``extra.fw_version``)."""
    # Backlog P0-7: the account device list carries it as extra.fw_version
    if not isinstance(extra, Mapping):
        return ""
    inner = extra.get("extra")
    for src in (inner if isinstance(inner, Mapping) else {}, extra):
        v = src.get("fw_version")
        if v:
            return str(v)[:64]
    return ""


def _default_login_manager(region: str, token_store: Any) -> Any:
    from .import_xh import DEFAULT_HA_OAUTH_CLIENT_ID, DEFAULT_HA_OAUTH_REDIRECT
    from unihome.transports.cloud import CloudEndpoints, LegacyAuth, LoginManager, OAuthClient

    endpoints = CloudEndpoints.for_region(region)
    return LoginManager(
        make_legacy=lambda: LegacyAuth(endpoints, token_store),
        make_oauth=lambda: OAuthClient(
            endpoints,
            token_store,
            client_id=DEFAULT_HA_OAUTH_CLIENT_ID,
            redirect_uri=DEFAULT_HA_OAUTH_REDIRECT,
        ),
    )


async def _default_sync(api: Any, region: str, client_id: str = "", want_central_cert: bool = True) -> Any:
    from unihome.transports.cloud import sync_account

    kw: dict[str, Any] = {"want_central_cert": want_central_cert}
    if client_id:
        kw["device_id"] = client_id
    return await sync_account(api, region=region, **kw)


def _accepts_kw(fn: Any, name: str) -> bool:
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return name in params or any(p.kind is p.VAR_KEYWORD for p in params.values())


def _accepts_client_id(fn: Any) -> bool:
    return _accepts_kw(fn, "client_id")


def _default_restore(region: str, token_store: Any, token_data: Mapping[str, Any] | None = None) -> Any:
    """API object from a saved session token (OAuth2 or legacy). No network until the first request."""
    from unihome.transports.cloud import CloudEndpoints, LegacyApi, LegacyAuth, OAuthApi, OAuthClient

    ep = CloudEndpoints.for_region(region)
    if isinstance(token_data, Mapping) and token_data.get("kind") == "oauth":
        from .import_xh import DEFAULT_HA_OAUTH_CLIENT_ID, DEFAULT_HA_OAUTH_REDIRECT

        client = OAuthClient(
            ep,
            token_store,
            client_id=str(token_data.get("client_id") or DEFAULT_HA_OAUTH_CLIENT_ID),
            redirect_uri=str(token_data.get("redirect_uri") or DEFAULT_HA_OAUTH_REDIRECT),
            device_id=str(token_data.get("device_id") or "") or None,
        )
        return OAuthApi(client)
    return LegacyApi(LegacyAuth(ep, token_store))


def _call_restore(fn: Any, region: str, token_store: Any, token_data: Mapping[str, Any] | None) -> Any:
    try:
        params = list(inspect.signature(fn).parameters.values())
    except (TypeError, ValueError):
        return fn(region, token_store)
    has_var = any(p.kind is p.VAR_POSITIONAL for p in params)
    pos = [p for p in params if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
    if has_var or len(pos) >= 3:
        return fn(region, token_store, token_data)
    return fn(region, token_store)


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
        client_id: str = "",
    ) -> None:
        self.hass = hass
        #: persistent install id (entry options ``central_client_id``): the hub MQTT client
        #: id and the input of the central cert CN. Never regenerated per run.
        self.client_id = str(client_id or "")
        self._renewer: Any = None
        self.cert_listeners: list[Callable[[], Any]] = []
        if store_factory is None:
            from homeassistant.helpers.storage import Store

            def store_factory(key: str) -> Any:
                try:
                    return Store(hass, STORE_VERSION, key, private=True)
                except TypeError:
                    return Store(hass, STORE_VERSION, key)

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
        # set by the runtime: called once per failure streak when the session is rejected
        self.on_auth_error: Callable[[BaseException], None] | None = None
        self.on_auth_ok: Callable[[], None] | None = None
        self.auth_failed = False
        self._live = LiveCloudApi(self)

    # ---------------------------------------------------------------- persistence

    async def async_load(self, *, auto_import: bool = True) -> None:
        self.data = dict(await self._snap_store.async_load() or {})
        tok = await self.token_store.load()
        if self.data and self.api is None and self._restore is not None and tok:
            try:
                self.api = _call_restore(self._restore, self.data.get("region", "cn"), self.token_store, tok)
            except Exception as exc:
                _LOG.warning("cloud session could not be restored: %s", type(exc).__name__)
        if auto_import and not self.data and self.api is None and self.hass is not None:
            await self.async_import_xiaomi_home()
        if self.data and self.hass is not None:
            await self._dedupe_active_xiaomi_home_identity()

    async def _dedupe_active_xiaomi_home_identity(self) -> None:
        """Rotate client_id & cert if they collide with an active ``xiaomi_home`` integration."""
        active_ids = _active_xiaomi_home_client_ids(self.hass)
        if not active_ids:
            return
        cur_central = self.data.get("central") if isinstance(self.data.get("central"), dict) else None
        cur_central_cid = str((cur_central or {}).get("client_id") or "")
        if self.client_id not in active_ids and cur_central_cid not in active_ids:
            return
        from unihome.transports.cloud.account import new_client_id

        _LOG.warning(
            "Rotating UniHome central client_id to avoid MQTT kick-off conflict with active xiaomi_home"
        )
        new_cid = new_client_id()
        while new_cid in active_ids:
            new_cid = new_client_id()
        self.client_id = new_cid
        old_ca = str((cur_central or {}).get("ca_pem") or "")
        self.data["central"] = None
        if self.api is not None:
            try:
                if await self._issue_central("xiaomi_home_coexist_dedupe"):
                    c = self.data.get("central")
                    if isinstance(c, dict) and not c.get("ca_pem") and old_ca:
                        c["ca_pem"] = old_ca
                        await self._snap_store.async_save(self.data)
                    return
            except Exception as exc:
                _LOG.warning("central cert rotation after xiaomi_home dedupe failed: %s", type(exc).__name__)
        await self._snap_store.async_save(self.data)

    async def async_import_xiaomi_home(self, *, sync: bool = True) -> bool:
        """Import OAuth credentials & central cert from an existing HA ``xiaomi_home`` install."""
        if self._restore is None:
            return False
        from .import_xh import async_import_from_ha

        try:
            imported = await async_import_from_ha(self.hass)
        except Exception as exc:
            _LOG.warning("xiaomi_home credential detection failed: %s", type(exc).__name__)
            return False
        if imported is None:
            return False
        tok = imported.token_record()
        await self.token_store.save(tok)
        try:
            api = _call_restore(self._restore, imported.region, self.token_store, tok)
        except Exception as exc:
            _LOG.warning("imported xiaomi_home session could not be restored: %s", type(exc).__name__)
            return False

        xh_active = bool(_active_xiaomi_home_entries(self.hass))
        imported_ca = str(imported.central_ca_pem or "")
        if xh_active:
            # Active xiaomi_home keeps its own MQTT virtual_did; mint a separate client_id for UniHome.
            if not self.client_id or self.client_id == imported.central_client_id:
                from unihome.transports.cloud.account import new_client_id

                self.client_id = new_client_id()
            central_rec = None
        else:
            if imported.central_client_id:
                self.client_id = imported.central_client_id
            central_rec = imported.central_record()

        self.api = api
        self.data = {
            "region": imported.region,
            "auth_style": "oauth",
            "user_id": imported.user_id,
            "devices": [],
            "scenes": [],
            "bindkeys": {},
            "central": central_rec,
            "warnings": [],
            "fetched_at": time.time(),
        }
        if sync:
            from unihome.transports.cloud.account import cert_needs_renewal

            keep_existing = bool(central_rec and not cert_needs_renewal(central_rec.get("cert_pem")))
            try:
                snap = await self._run_sync(api, imported.region, want_central_cert=not keep_existing)
            except Exception as exc:
                _LOG.warning("initial cloud sync after xiaomi_home import failed: %s", type(exc).__name__)
            else:
                merged = snapshot_to_dict(snap)
                if not merged.get("user_id"):
                    merged["user_id"] = imported.user_id
                cur_c = merged.get("central")
                if central_rec is not None:
                    if not cur_c or keep_existing:
                        merged["central"] = central_rec
                    elif not cur_c.get("ca_pem") and central_rec.get("ca_pem"):
                        cur_c["ca_pem"] = central_rec["ca_pem"]
                elif isinstance(cur_c, dict) and not cur_c.get("ca_pem") and imported_ca:
                    cur_c["ca_pem"] = imported_ca
                self.data = merged
        await self._snap_store.async_save(self.data)
        self._auth_restored()
        _LOG.info("imported Xiaomi cloud credentials from existing HA xiaomi_home (%d device(s))",
                  len(self.data.get("devices") or ()))
        return True

    def report_auth_error(self, exc: BaseException) -> None:
        """A cloud call was rejected for the session (not for the request)."""
        if self.auth_failed:
            return
        self.auth_failed = True
        _LOG.warning("cloud session rejected (%s); a new QR login is needed", type(exc).__name__)
        cb = self.on_auth_error
        if cb is not None:
            try:
                cb(exc)
            except Exception:
                _LOG.exception("auth error listener failed")

    def _auth_restored(self) -> None:
        was = self.auth_failed
        self.auth_failed = False
        cb = self.on_auth_ok
        if was and cb is not None:
            try:
                cb()
            except Exception:
                _LOG.exception("auth ok listener failed")

    async def async_logout(self) -> None:
        old = self.api
        self.data, self.api = {}, None
        await _close_obj(old)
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
            "scenes": len(d.get("scenes") or ()),
            "with_token": sum(1 for x in d.get("devices") or () if x.get("token")),
            "bindkeys": len(d.get("bindkeys") or ()),
            "central_cert": bool(d.get("central")),
            "central_cert_expires": self.central_cert_expires(),
            "rooms": sorted({x["room"] for x in d.get("devices") or () if x.get("room")}),
            "warnings": list(d.get("warnings") or ()),
            "fetched_at": d.get("fetched_at"),
            "user": mask_user(d.get("user_id")),
            "needs_reauth": self.auth_failed,
        }

    # ------------------------------------------------------------------ providers

    def devices(self) -> Iterable[Any]:
        from unihome.core.types import DeviceInfo

        out = []
        for row in self.data.get("devices") or ():
            if not row.get("did"):
                continue
            extra = {k: row[k] for k in ("room", "home") if row.get(k)}
            if row.get("fw_version"):
                extra["cloud_fw_version"] = str(row["fw_version"])
            out.append(DeviceInfo(
                did=str(row["did"]), model=str(row.get("model") or ""), name=str(row.get("name") or ""),
                urn=str(row.get("urn") or ""), token=row.get("token") or None, ip=row.get("ip") or None,
                mac=row.get("mac") or None, parent_did=row.get("parent_did") or None,
                protocol=str(row.get("protocol") or ""), extra=extra))
        return out

    def cloud(self) -> Mapping[str, Any] | None:
        if self.api is None:
            return None
        oauth = getattr(self.api, "auth", None) if getattr(self.api, "style", "") == "oauth" else None
        return {"api": self._live, "oauth": oauth, "region": self.data.get("region", "cn")}

    def central_cert(self) -> Any | None:
        c = self.data.get("central") or {}
        if not c.get("cert_pem") or not c.get("key_pem"):
            return None      # CA can come from options, local file, or TOFU pin via PinningCertProvider
        from unihome.transports.central_mips import CertBundle

        # the MQTT client id is the install id the CN was built from (never the CN)
        return CertBundle(ca_pem=str(c.get("ca_pem") or "").encode(), cert_pem=c["cert_pem"].encode(),
                          key_pem=c["key_pem"].encode(),
                          client_id=str(c.get("client_id") or self.client_id or ""))

    # -------------------------------------------------------- central cert renewal (P0-9)

    def central_cert_expires(self) -> float | None:
        from unihome.transports.central_mips.renew import cert_not_after

        return cert_not_after((self.data.get("central") or {}).get("cert_pem"))

    def _central_pem(self) -> str | None:
        c = self.data.get("central") or {}
        if not c.get("cert_pem"):
            return None
        if self.client_id and c.get("client_id") and c["client_id"] != self.client_id:
            return "-"   # issued for another install id: unreadable on purpose -> renew now
        return c["cert_pem"]

    async def _issue_central(self, reason: str) -> bool:
        from unihome.transports.cloud.account import issue_central_cert

        if self.api is None or not self.client_id:
            return False
        if getattr(self.api, "style", "oauth") != "oauth":
            return False
        uid = str(self.data.get("user_id") or "")
        if not uid:
            fn = getattr(self.api, "account_uid", None)
            uid = str(fn() if callable(fn) else "")
        if not uid:
            return False
        cert = await issue_central_cert(self.api, uid, self.client_id)
        if cert is None:
            return False
        old = self.data.get("central") or {}
        key = cert.key_pem.decode() if isinstance(cert.key_pem, bytes) else str(cert.key_pem)
        self.data["central"] = {"cn": cert.cn, "cert_pem": str(cert.cert_pem), "key_pem": key,
                                "ca_pem": str(old.get("ca_pem") or ""), "client_id": self.client_id}
        await self._snap_store.async_save(self.data)
        return True

    def _cert_renewed(self) -> None:
        for cb in list(self.cert_listeners):
            try:
                cb()
            except Exception:
                _LOG.exception("central cert listener failed")

    def start_cert_renewal(self) -> None:
        """Renew the central cert < 3 days before expiry, or when the hub refuses it."""
        from unihome.transports.central_mips.renew import CertRenewer

        if self._renewer is None:
            self._renewer = CertRenewer(current=self._central_pem, issue=self._issue_central,
                                        on_renewed=self._cert_renewed)
        self._renewer.start()

    def report_auth_failure(self) -> bool:
        if self._renewer is None:
            return False
        return self._renewer.report_auth_failure()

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

    def methods(self, region: str = "cn") -> list[str]:
        """Login methods the configured login manager offers (``qr`` always). Cached per region."""
        cache = self.__dict__.setdefault("_methods", {})
        key = (region, self._login_factory)
        if key in cache:
            return list(cache[key])
        try:
            mgr = self._login_factory(region, self.token_store)
            got = getattr(mgr, "methods", None)
            got = got() if callable(got) else got
        except Exception:
            got = None
        out = ["qr"]
        for m in got or ():
            if m in ("qr", "oauth") and m not in out:
                out.append(m)
        cache[key] = tuple(out)
        return out

    def bindkey_source(self, did: str) -> str | None:
        """``"cloud"`` when the account sync brought a BLE key for ``did``. Never the key."""
        return "cloud" if (self.data.get("bindkeys") or {}).get(did) else None

    def tokens(self) -> dict[str, str]:
        """did -> miio token from the account sync (for the masked get_token service)."""
        return {str(r["did"]): r["token"] for r in self.data.get("devices") or () if r.get("did") and r.get("token")}

    def bindkeys(self) -> dict[str, str]:
        """did -> BLE bindkey from the account sync (for the masked get_bindkey service)."""
        return {str(k): v for k, v in (self.data.get("bindkeys") or {}).items() if v}

    def scenes(self) -> list[dict[str, str]]:
        """Manual Mi Home scenes stored from the last account sync."""
        out: list[dict[str, str]] = []
        for row in self.data.get("scenes") or ():
            if not isinstance(row, Mapping):
                continue
            sid = str(row.get("id") or "").strip()
            name = str(row.get("name") or "").strip()
            if sid and name:
                out.append({
                    "id": sid,
                    "name": name,
                    "home_id": str(row.get("home_id") or "").strip(),
                    "icon": str(row.get("icon") or "").strip(),
                })
        return out

    async def async_run_scene(self, scene_id: str, *, home_id: str = "") -> dict[str, Any]:
        """Trigger a manual Mi Home scene through the logged-in cloud API."""
        if self.api is None:
            raise LoginError("not logged in to the Xiaomi cloud")
        fn = getattr(self.api, "run_scene", None)
        if not callable(fn):
            raise LoginError("this cloud login does not support Mi Home scenes")
        try:
            res = await fn(scene_id, home_id=home_id)
        except Exception as exc:
            if is_auth_error(exc):
                self.report_auth_error(exc)
            raise LoginError(f"scene run failed: {type(exc).__name__}") from exc
        return res if isinstance(res, dict) else {"result": res}

    async def async_login_start(self, region: str, method: str = "qr") -> dict[str, Any]:
        if method not in self.methods(region):
            raise LoginError(f"{method} login is not available")
        mgr = self._login_factory(region, self.token_store)
        try:
            start = await mgr.start(method)
        except Exception as exc:
            await _close_obj(mgr)
            raise LoginError(f"{method} login could not start: {type(exc).__name__}") from exc
        while len(self._logins) >= MAX_ACTIVE_LOGINS:
            oldest = next(iter(self._logins))
            old_mgr, _ = self._logins.pop(oldest)
            await _close_obj(old_mgr)
        self._logins[start.flow_id] = (mgr, region)
        qr_url = getattr(start, "qr_image_url", "") or ""
        qr = qr_url
        if qr_url and self._fetch_qr is not None:
            try:
                qr = await self._fetch_qr(qr_url) or qr_url
            except Exception:
                qr = qr_url
        return {"flow_id": start.flow_id, "method": method, "url": start.url,
                "qr_image_url": qr if method == "qr" else "",
                "expires_in": getattr(start, "expires_in", 0)}

    async def async_login_poll(self, flow_id: str) -> dict[str, Any]:
        """``{flow_id, method, state, error}`` with state ``pending|done|error|expired``."""
        if flow_id in self._done:
            return self._done[flow_id]
        entry = self._logins.get(flow_id)
        if entry is None:
            return {"flow_id": flow_id, "method": "", "state": "expired", "error": "unknown or expired login"}
        mgr, region = entry
        st = await mgr.poll(flow_id)
        method = str(getattr(st, "method", "") or "qr")
        if st.state == "pending":
            return {"flow_id": flow_id, "method": method, "state": "pending", "error": ""}
        if st.state != "done":
            self._logins.pop(flow_id, None)
            await _close_obj(mgr)
            state = st.state if st.state in ("expired", "error") else "error"
            return {"flow_id": flow_id, "method": method, "state": state, "error": str(st.error or st.state)[:200]}
        api = mgr.take_api(flow_id)
        self._logins.pop(flow_id, None)
        await _close_obj(mgr)
        try:
            snap = await self._run_sync(api, region)
        except Exception as exc:
            await _close_obj(api)
            _LOG.warning("cloud account sync failed: %s", type(exc).__name__)
            return {"flow_id": flow_id, "method": method, "state": "error",
                    "error": f"account sync failed: {type(exc).__name__}"}
        self.data = snapshot_to_dict(snap)
        old, self.api = self.api, api
        await self._snap_store.async_save(self.data)
        if old is not None and old is not api:
            await _close_obj(old)
        self._auth_restored()
        res = {"flow_id": flow_id, "method": method, "state": "done", "error": ""}
        while len(self._done) >= MAX_DONE_LOGINS:
            self._done.pop(next(iter(self._done)))
        self._done[flow_id] = res
        _LOG.info("cloud login done: %d device(s)", len(self.data["devices"]))
        return res

    @staticmethod
    def _parse_oauth_input(code_or_url: str, state: str = "") -> tuple[str, str]:
        raw = str(code_or_url or "").strip()
        parsed_state = str(state or "").strip()
        if "code=" in raw:
            q_str = urlsplit(raw).query or raw.lstrip("?")
            qs = parse_qs(q_str)
            code = str((qs.get("code") or [""])[0]).strip()
            if not parsed_state:
                parsed_state = str((qs.get("state") or [""])[0]).strip()
            return code, parsed_state
        return raw, parsed_state

    async def async_oauth_submit(self, flow_id: str, code_or_url: str, *, state: str = "") -> dict[str, Any]:
        """Complete an OAuth2 login flow from a pasted callback URL or raw ``code``."""
        if flow_id in self._done:
            return self._done[flow_id]
        entry = self._logins.get(flow_id)
        if entry is None:
            return {"flow_id": flow_id, "method": "oauth", "state": "expired", "error": "unknown or expired login"}
        mgr, region = entry
        code, st_val = self._parse_oauth_input(code_or_url, state)
        if not code:
            return {"flow_id": flow_id, "method": "oauth", "state": "error", "error": "authorization code missing"}
        if not st_val:
            flow_obj = getattr(mgr, "_flows", {}).get(flow_id)
            st_val = str(getattr(flow_obj, "oauth_state", "") or "")
        try:
            st = await mgr.submit_oauth_code(flow_id, code, st_val)
        except Exception as exc:
            _LOG.warning("OAuth code submit failed: %s", type(exc).__name__)
            return {"flow_id": flow_id, "method": "oauth", "state": "error", "error": str(exc)[:200]}
        if st.state != "done":
            return {"flow_id": flow_id, "method": "oauth", "state": st.state, "error": str(st.error or st.state)[:200]}
        api = mgr.take_api(flow_id)
        self._logins.pop(flow_id, None)
        await _close_obj(mgr)
        if not self.client_id:
            from unihome.transports.cloud.account import new_client_id

            self.client_id = new_client_id()
        old_central = dict(self.data.get("central") or {})
        try:
            snap = await self._run_sync(api, region)
        except Exception as exc:
            await _close_obj(api)
            _LOG.warning("OAuth account sync failed: %s", type(exc).__name__)
            return {"flow_id": flow_id, "method": "oauth", "state": "error",
                    "error": f"account sync failed: {type(exc).__name__}"}
        merged = snapshot_to_dict(snap)
        if isinstance(merged.get("central"), dict) and not merged["central"].get("ca_pem") and old_central.get("ca_pem"):
            merged["central"]["ca_pem"] = old_central["ca_pem"]
        self.data = merged
        old, self.api = self.api, api
        await self._snap_store.async_save(self.data)
        if old is not None and old is not api:
            await _close_obj(old)
        self._auth_restored()
        res = {"flow_id": flow_id, "method": "oauth", "state": "done", "error": ""}
        while len(self._done) >= MAX_DONE_LOGINS:
            self._done.pop(next(iter(self._done)))
        self._done[flow_id] = res
        _LOG.info("OAuth login done: %d device(s), central_cert=%s",
                  len(self.data["devices"]), bool(self.data.get("central")))
        return res

    async def async_renew(self) -> dict[str, Any]:
        """Fetch devices, rooms, tokens and keys again with the saved session."""
        if self.api is None:
            raise LoginError("not logged in to the Xiaomi cloud")
        region = self.data.get("region", "cn")
        old_central = dict(self.data.get("central") or {})
        try:
            snap = await self._run_sync(self.api, region)
        except Exception as exc:
            if is_auth_error(exc):
                self.report_auth_error(exc)
            raise LoginError(f"account sync failed: {type(exc).__name__}") from exc
        merged = snapshot_to_dict(snap)
        if old_central:
            if not merged.get("central"):
                merged["central"] = old_central
            elif not merged["central"].get("ca_pem") and old_central.get("ca_pem"):
                merged["central"]["ca_pem"] = old_central["ca_pem"]
        self.data = merged
        await self._snap_store.async_save(self.data)
        self._auth_restored()
        return self.summary()

    async def _run_sync(self, api: Any, region: str, *, want_central_cert: bool = True) -> Any:
        kw: dict[str, Any] = {}
        if self.client_id and _accepts_client_id(self._sync):
            kw["client_id"] = self.client_id
        if not want_central_cert and _accepts_kw(self._sync, "want_central_cert"):
            kw["want_central_cert"] = False
        return await self._sync(api, region, **kw)

    async def async_close(self) -> None:
        if self._renewer is not None:
            await self._renewer.stop()
        for mgr, _ in list(self._logins.values()):
            await _close_obj(mgr)
        self._logins.clear()
        await _close_obj(self.api)


def mask_user(user_id: Any) -> str:
    """Account id for display: first and last two characters only."""
    u = str(user_id or "")
    if not u:
        return ""
    return mask_middle(u, 2, 2) if len(u) > 4 else u[0] + MASK


def make_qr_fetcher(session: Any, *, timeout: float = QR_TIMEOUT_S) -> Callable[[str], Awaitable[str | None]]:
    """Fetch the account server's QR PNG and inline it as a data URL for the panel."""

    async def fetch(url: str) -> str | None:
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.netloc:
            return None
        async with asyncio.timeout(timeout):
            async with session.get(url, allow_redirects=False) as r:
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
