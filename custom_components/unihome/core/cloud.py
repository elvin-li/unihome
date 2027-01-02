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
import contextlib
import hashlib
import inspect
import logging
import re
import secrets
import sys as _sys
import time
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping
from typing import Any

from unihome.net.engine import read_bounded_response
from unihome.net.jsonwire import dumps_bytes as _json_dumps_bytes, loads as _json_loads  # noqa: F401

from .._util import accepts_kw as _accepts_kw
from .._util import close_obj as _close_obj
from ..const import DOMAIN
from .redact import MASK, mask_middle
_LOG = logging.getLogger(__name__)
class _LazyKeyProvider:
    """Lazy ``KeyProvider`` deferring ``unihome.ble.adapter`` import until keys exist."""

    __slots__ = ("_has_candidates", "_inner", "_load_entries")

    def __init__(
        self,
        load_entries: Callable[[], list[Any]],
        has_candidates: Callable[[], bool],
    ) -> None:
        self._load_entries = load_entries
        self._has_candidates = has_candidates
        self._inner: Any = None

    def _ensure(self) -> Any:
        if self._inner is None and self._has_candidates():
            from unihome.ble.adapter import CachedKeyProvider

            self._inner = CachedKeyProvider(self._load_entries())
        return self._inner

    def replace(self, entries: Iterable[Any]) -> None:
        items = list(entries)
        if not items and self._inner is None:
            return
        if self._inner is None:
            from unihome.ble.adapter import CachedKeyProvider

            self._inner = CachedKeyProvider(items)
        else:
            self._inner.replace(items)

    @property
    def _by_mac(self) -> dict[str, Any]:
        inner = self._ensure()
        return inner._by_mac if inner is not None else {}

    @property
    def _version(self) -> int:
        inner = self._ensure()
        return inner._version if inner is not None else 0

    def tracked_macs(self) -> tuple[str, ...]:
        return tuple(self._by_mac)

    def lookup(self, mac: str) -> Any:
        inner = self._ensure()
        return inner.lookup(mac) if inner is not None else None

    def __len__(self) -> int:
        inner = self._ensure()
        return len(inner) if inner is not None else 0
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
LEGACY_BACKUP_TOKEN_KEY = "unihome.cloud_legacy_token"
STORE_VERSION = 1
QR_MAX_BYTES = 256 * 1024
_STALE_SNAPSHOT = object()
QR_TIMEOUT_S = 10.0
MAX_ACTIVE_LOGINS = 16
MAX_DONE_LOGINS = 32
_MISSING = object()
_DEVICE_FIELDS = ("did", "model", "name", "ip", "token", "mac", "parent_did", "protocol", "urn")
def _row_protocol(row: Mapping[str, Any], infer_fn: Callable[..., str]) -> str:
    raw_extra = row.get("extra")
    pid = raw_extra.get("pid") if isinstance(raw_extra, Mapping) else row.get("pid")
    return infer_fn(
        did=str(row["did"]),
        urn=str(row.get("urn") or ""),
        model=str(row.get("model") or ""),
        explicit=str(row.get("protocol") or ""),
        ip=row.get("ip") or None,
        pid=pid,
    )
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

    After a reauth the account holds a new session and every transport sees it through
    this object, so cloud paths resume without rebuilding the stack.

    Coroutine methods report an auth failure to the account before re-raising it."""

    __slots__ = ("_account", "_on_http_rtt", "_wrap_cache")

    def __init__(self, account: CloudAccountManager) -> None:
        object.__setattr__(self, "_account", account)
        object.__setattr__(self, "_on_http_rtt", None)
        object.__setattr__(self, "_wrap_cache", {})

    def __setattr__(self, name: str, value: Any) -> None:
        if name == "on_http_rtt":
            object.__setattr__(self, "_on_http_rtt", value)
            api = self._account.api
            if api is not None:
                with contextlib.suppress(AttributeError, TypeError):
                    api.on_http_rtt = value
            return
        object.__setattr__(self, name, value)

    def __getattr__(self, name: str) -> Any:
        if name == "on_http_rtt":
            return object.__getattribute__(self, "_on_http_rtt")
        api = self._account.api
        if api is None:
            raise AttributeError(name)
        rtt_cb = object.__getattribute__(self, "_on_http_rtt")
        if rtt_cb is not None and getattr(api, "on_http_rtt", None) is not rtt_cb:
            with contextlib.suppress(AttributeError, TypeError):
                api.on_http_rtt = rtt_cb
        cache = object.__getattribute__(self, "_wrap_cache")
        cached = cache.get(name)
        if cached is not None and cached[0] is api:
            return cached[1]
        attr = getattr(api, name)
        if not inspect.iscoroutinefunction(attr):
            return attr
        account = self._account

        async def call(*args: Any, **kwargs: Any) -> Any:
            try:
                return await attr(*args, **kwargs)
            except Exception as exc:
                if is_auth_error(exc) and account.api is api:
                    account.report_auth_error(exc)
                raise

        cache[name] = (api, call)
        return call

    async def open(self) -> None:
        api = self._account.api
        if api is None:
            return
        rtt_cb = object.__getattribute__(self, "_on_http_rtt")
        if rtt_cb is not None and getattr(api, "on_http_rtt", None) is not rtt_cb:
            with contextlib.suppress(AttributeError, TypeError):
                api.on_http_rtt = rtt_cb
        fn = getattr(api, "open", None)
        if callable(fn):
            await fn()

    async def close(self) -> None:
        api = self._account.api
        if api is None:
            return
        fn = getattr(api, "close", None)
        if callable(fn):
            await fn()

    def __repr__(self) -> str:
        return "LiveCloudApi(<session>)"
class StoreTokenStore:
    """:class:`unihome.transports.cloud.TokenStore` on top of an HA ``Store``."""

    __slots__ = ("_last", "_store")

    def __init__(self, store: Any) -> None:
        self._store = store
        self._last: dict[str, Any] | None = None

    async def load(self) -> dict[str, Any] | None:
        data = await self._store.async_load()
        if data:
            out = dict(data)
            self._last = dict(out)
            return out
        self._last = None
        return None

    async def save(self, data: dict[str, Any]) -> None:
        copy = dict(data)
        if self._last == copy:
            return
        await self._store.async_save(copy)
        self._last = dict(copy)

    async def clear(self) -> None:
        self._last = None
        remove = getattr(self._store, "async_remove", None)
        if callable(remove):
            await remove()
        else:
            await self._store.async_save({})

    def __repr__(self) -> str:
        return "StoreTokenStore(<private>)"
_VOLATILE_SNAPSHOT_KEYS = frozenset({"fetched_at", "warnings"})
def _sorted_rows_by_key(rows: Any, key_field: str) -> Any:
    if not isinstance(rows, list):
        return rows
    return sorted(
        rows,
        key=lambda r: str(r.get(key_field) or "") if isinstance(r, Mapping) else str(r),
    )
def _canon_homes_for_sig(homes: Any) -> Any:
    if not isinstance(homes, list):
        return homes
    out = []
    for h in _sorted_rows_by_key(homes, "id"):
        if isinstance(h, Mapping) and isinstance(h.get("rooms"), list):
            h_copy = dict(h)
            h_copy["rooms"] = _sorted_rows_by_key(h["rooms"], "id")
            out.append(h_copy)
        else:
            out.append(h)
    return out
def _snapshot_sig(data: Mapping[str, Any]) -> str:
    payload: dict[str, Any] = {}
    for k, v in data.items():
        if k in _VOLATILE_SNAPSHOT_KEYS:
            continue
        if k == "devices":
            payload[k] = _sorted_rows_by_key(v, "did")
        elif k == "scenes":
            payload[k] = _sorted_rows_by_key(v, "id")
        elif k == "homes":
            payload[k] = _canon_homes_for_sig(v)
        else:
            payload[k] = v
    raw_bytes = _json_dumps_bytes(payload, sort_keys=True, default=str)
    return hashlib.sha256(raw_bytes).hexdigest()[:32]
def snapshot_to_dict(snap: Any) -> dict[str, Any]:
    """AccountSnapshot -> JSON-able dict for the private store."""
    rooms: dict[str, tuple[str, str, str, str]] = {}
    for home in getattr(snap, "homes", None) or ():
        hname = str(getattr(home, "name", "") or "")
        hid = str(getattr(home, "id", "") or "")
        if hname or hid:
            for did in getattr(home, "dids", None) or ():
                rooms[did] = ("", hname, "", hid)
        for room in getattr(home, "rooms", None) or ():
            rname = str(getattr(room, "name", "") or "")
            rid = str(getattr(room, "id", "") or "")
            for did in getattr(room, "dids", None) or ():
                rooms[did] = (rname, hname, rid, hid)
    tokens = dict(getattr(snap, "miio_tokens", None) or {})
    devices = []
    for d in getattr(snap, "devices", None) or ():
        row: dict[str, Any] = {}
        for f in _DEVICE_FIELDS:
            val = getattr(d, f, None)
            if val not in (None, ""):
                row[f] = val
        if "token" not in row:
            tok = tokens.get(d.did)
            if tok:
                row["token"] = tok
        room = rooms.get(d.did)
        if room:
            if room[0]:
                row["room"] = room[0]
            if room[1]:
                row["home"] = room[1]
            if room[2]:
                row["room_id"] = room[2]
            if room[3]:
                row["home_id"] = room[3]
        fw = cloud_fw_version(extra_map := getattr(d, "extra", None))
        if fw:
            row["fw_version"] = fw
        sub_id = _parse_subclass_id(extra_map.get("subclass_id") if isinstance(extra_map, Mapping) else None)
        if sub_id is not None:
            row["subclass_id"] = sub_id
        clean_splits = _clean_split_names(
            extra_map.get("split_names") if isinstance(extra_map, Mapping) else None,
            str_keys=True,
        )
        if clean_splits:
            row["split_names"] = clean_splits
        devices.append(row)
    cert = getattr(snap, "central_cert", None)
    central = None
    if cert is not None:
        key = cert.key_pem.decode() if isinstance(cert.key_pem, bytes) else str(cert.key_pem)
        central = {"cn": cert.cn, "cert_pem": str(cert.cert_pem), "key_pem": key}
        ca_pem = str(getattr(cert, "ca_pem", "") or "")
        if ca_pem:
            central["ca_pem"] = ca_pem
        cid = str(getattr(cert, "client_id", "") or "")
        if cid:
            central["client_id"] = cid
    scenes = []
    for s in getattr(snap, "scenes", None) or ():
        sid = str(getattr(s, "id", "") or "").strip()
        sname = str(getattr(s, "name", "") or "").strip()
        if sid and sname:
            srow: dict[str, Any] = {"id": sid, "name": sname[:120]}
            home_id = str(getattr(s, "home_id", "") or "").strip()
            if home_id:
                srow["home_id"] = home_id
            icon = str(getattr(s, "icon", "") or "").strip()
            if icon:
                srow["icon"] = icon
            scenes.append(srow)
    from unihome.ble.mibeacon import is_placeholder_bindkey

    homes = [
        {
            "id": str(h.id),
            "name": str(h.name),
            **({"uid": str(h.uid)} if getattr(h, "uid", "") else {}),
            "rooms": [
                {"id": str(r.id), "name": str(r.name)}
                for r in (getattr(h, "rooms", None) or ())
                if getattr(r, "name", "")
            ],
        }
        for h in (getattr(snap, "homes", None) or ())
        if getattr(h, "id", "") or getattr(h, "name", "")
    ]
    return {
        "region": getattr(snap, "region", "cn"),
        "auth_style": getattr(snap, "auth_style", ""),
        "user_id": str(getattr(snap, "user_id", "") or ""),
        "homes": homes,
        "devices": devices,
        "scenes": scenes,
        "bindkeys": {
            str(k): str(v)
            for k, v in (getattr(snap, "ble_bindkeys", None) or {}).items()
            if v and not is_placeholder_bindkey(str(v))
        },
        "central": central,
        "warnings": [str(w)[:200] for w in getattr(snap, "warnings", None) or ()][:50],
        "fetched_at": float(getattr(snap, "fetched_at", 0) or time.time()),
    }
def cloud_fw_version(extra: Any) -> str:
    """Firmware version from a cloud device-list row (``extra.fw_version``)."""
    if not isinstance(extra, Mapping):
        return ""
    inner = extra.get("extra")
    for src in (inner if isinstance(inner, Mapping) else {}, extra):
        v = src.get("fw_version")
        if v:
            return str(v)[:64]
    return ""
_WEBHOOK_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")
def _new_oauth_webhook_id() -> str:
    return str(secrets.randbits(63) | (1 << 62))
def _extract_oauth_webhook_id(auth_url: str) -> str:
    if not auth_url:
        return ""
    from urllib.parse import parse_qs, urlsplit

    qs = parse_qs(urlsplit(auth_url).query)
    redir = str((qs.get("redirect_uri") or [""])[0]).strip()
    if not redir:
        return ""
    path = urlsplit(redir).path
    prefix = "/api/webhook/"
    if not path.startswith(prefix):
        return ""
    wid = path[len(prefix):].strip("/")
    return wid if _WEBHOOK_ID_RE.match(wid) else ""
def _oauth_callback_html(ok: bool, error: str = "") -> str:
    import html

    title = "UniHome 授权成功" if ok else "UniHome 授权未完成"
    color = "#16a34a" if ok else "#dc2626"
    msg = (
        "已完成米家 OAuth 登录并同步设备与中枢证书，请关闭此页面返回 Home Assistant。"
        if ok
        else f"授权校验未通过（{html.escape(error or 'invalid callback')}），请返回 UniHome 重新点击「OAuth 登录」。"
    )
    return (
        "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>{title}</title></head><body style='font-family:system-ui,sans-serif;"
        "display:flex;min-height:100vh;margin:0;align-items:center;justify-content:center;background:#f8fafc'>"
        "<div style='max-width:440px;padding:28px 32px;border-radius:16px;background:#fff;"
        "box-shadow:0 8px 30px rgba(15,23,42,.08);text-align:center'>"
        f"<h2 style='margin:0 0 12px;color:{color}'>{title}</h2>"
        f"<p style='margin:0 0 20px;color:#334155;line-height:1.6'>{msg}</p>"
        "<button onclick='window.close()' style='padding:8px 20px;border-radius:8px;border:1px solid #cbd5e1;"
        "background:#f1f5f9;cursor:pointer;font-size:14px'>关闭页面</button></div></body></html>"
    )
def _default_login_manager(region: str, token_store: Any) -> Any:
    from ..migration.import_xh import DEFAULT_HA_OAUTH_CLIENT_ID, DEFAULT_HA_OAUTH_REDIRECT
    from unihome.transports.cloud import CloudEndpoints, LegacyAuth, LoginManager, OAuthClient

    endpoints = CloudEndpoints.for_region(region)
    base = DEFAULT_HA_OAUTH_REDIRECT.rstrip("/")
    return LoginManager(
        make_legacy=lambda: LegacyAuth(endpoints, token_store),
        make_oauth=lambda: OAuthClient(
            endpoints,
            token_store,
            client_id=DEFAULT_HA_OAUTH_CLIENT_ID,
            redirect_uri=f"{base}/api/webhook/{_new_oauth_webhook_id()}",
        ),
    )
async def _default_sync(
    api: Any,
    region: str,
    client_id: str = "",
    want_central_cert: bool = True,
    known_bindkeys: Mapping[str, str] | None = None,
    known_dids: Collection[str] | None = None,
    bindkey_dids: Iterable[str] | None = None,
) -> Any:
    from unihome.transports.cloud import sync_account

    kw: dict[str, Any] = {"want_central_cert": want_central_cert}
    if client_id:
        kw["device_id"] = client_id
    if known_bindkeys is not None:
        kw["known_bindkeys"] = known_bindkeys
    if known_dids is not None:
        kw["known_dids"] = known_dids
    if bindkey_dids is not None:
        kw["bindkey_dids"] = bindkey_dids
    return await sync_account(api, region=region, **kw)
def _default_restore(region: str, token_store: Any, token_data: Mapping[str, Any] | None = None) -> Any:
    """API object from a saved session token (OAuth2 or legacy). No network until the first request."""
    from unihome.transports.cloud import CloudEndpoints, LegacyApi, LegacyAuth, OAuthApi, OAuthClient

    ep = CloudEndpoints.for_region(region)
    if isinstance(token_data, Mapping) and token_data.get("kind") == "oauth":
        from ..migration.import_xh import DEFAULT_HA_OAUTH_CLIENT_ID, DEFAULT_HA_OAUTH_REDIRECT

        client = OAuthClient(
            ep,
            token_store,
            client_id=str(token_data.get("client_id") or DEFAULT_HA_OAUTH_CLIENT_ID),
            redirect_uri=str(token_data.get("redirect_uri") or DEFAULT_HA_OAUTH_REDIRECT),
            device_id=str(token_data.get("device_id") or "") or None,
        )
        return OAuthApi(client)
    return LegacyApi(LegacyAuth(ep, token_store))
def _restore_accepts_token_data(fn: Any) -> bool:
    try:
        params = list(inspect.signature(fn).parameters.values())
    except (TypeError, ValueError):
        return False
    has_var = any(p.kind is p.VAR_POSITIONAL for p in params)
    pos = [p for p in params if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
    return has_var or len(pos) >= 3
def _call_restore(
    fn: Any,
    region: str,
    token_store: Any,
    token_data: Mapping[str, Any] | None,
    *,
    accepts_3: bool | None = None,
) -> Any:
    wants_3 = _restore_accepts_token_data(fn) if accepts_3 is None else accepts_3
    if wants_3:
        return fn(region, token_store, token_data)
    return fn(region, token_store)
class _CloudSyncCoordinator:
    """Entry-scoped session epoch, snapshot version, and incremental singleflight coordinator."""

    __slots__ = ("commit_lock", "inflight_inc", "session_epoch", "snapshot_version")

    def __init__(self) -> None:
        self.session_epoch: int = 0
        self.snapshot_version: int = 0
        self.commit_lock = asyncio.Lock()
        self.inflight_inc: dict[tuple[Any, ...], asyncio.Task[dict[str, Any]]] = {}
def _resolve_cloud_coordinator(hass: Any, entry_id: str) -> _CloudSyncCoordinator:
    eid = str(entry_id or "").strip()
    if eid and hass is not None and isinstance(getattr(hass, "data", None), dict):
        coords = hass.data.setdefault(DOMAIN, {}).setdefault("_cloud_coords", {})
        if isinstance(coords, dict):
            coord = coords.get(eid)
            if isinstance(coord, _CloudSyncCoordinator):
                return coord
            coord = _CloudSyncCoordinator()
            coords[eid] = coord
            return coord
    return _CloudSyncCoordinator()
_HEX8_RE = re.compile(r"^[0-9a-fA-F]{8}$")
_HEX32_RE = re.compile(r"^[0-9a-fA-F]{32}$")
def _extract_mesh_key_hex(val: Any, _depth: int = 0) -> str | None:
    if isinstance(val, str):
        s = val.strip().lower()
        return s if _HEX32_RE.fullmatch(s) else None
    if isinstance(val, (bytes, bytearray)):
        b = bytes(val)
        return b.hex() if len(b) == 16 else None
    if isinstance(val, Mapping) and _depth < 2:
        for k in ("key", "net_key", "primary_netkey", "netkey", "app_key", "ctl_appkey", "appkey", "dev_key", "device_key", "value"):
            if k in val:
                got = _extract_mesh_key_hex(val.get(k), _depth + 1)
                if got:
                    return got
    return None
def _norm_mesh_key_id(raw: Any) -> str:
    if raw is None or isinstance(raw, bool):
        return ""
    return str(raw).strip().lower()
def _same_mesh_key_id(a: Any, b: Any) -> bool:
    na = _norm_mesh_key_id(a)
    nb = _norm_mesh_key_id(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    try:
        ia = int(na, 16) if na.startswith("0x") else (int(na, 10) if na.isdigit() else int(na, 16))
        ib = int(nb, 16) if nb.startswith("0x") else (int(nb, 10) if nb.isdigit() else int(nb, 16))
        return ia == ib
    except ValueError:
        return False
def _mesh_iv_index(raw: Any) -> int | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return max(0, min(0xFFFFFFFF, raw))
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return None
        try:
            val = int(s, 16) if (s.lower().startswith("0x") or _HEX8_RE.fullmatch(s)) else int(s, 10)
        except ValueError:
            return None
        return max(0, min(0xFFFFFFFF, val))
    return None
def _collect_mesh_key_entries(
    raw: Any,
    list_keys: tuple[str, ...],
    *,
    primary_obj: Any = None,
    id_fields: tuple[str, ...],
    bind_field: str = "",
) -> list[tuple[str, str, str, int | None]]:
    out: list[tuple[str, str, str, int | None]] = []
    seen: set[tuple[str, str]] = set()

    def _add(obj: Any, *, fallback_id: str = "") -> None:
        if not isinstance(obj, Mapping):
            khex = _extract_mesh_key_hex(obj)
            if khex and (fallback_id, khex) not in seen:
                seen.add((fallback_id, khex))
                out.append((fallback_id, khex, "", None))
            return
        khex = _extract_mesh_key_hex(obj)
        if not khex:
            return
        kid = _norm_mesh_key_id(_first_non_empty(obj, *id_fields)) or fallback_id
        bind_val = _norm_mesh_key_id(obj.get(bind_field)) if bind_field else ""
        iv_val = _mesh_iv_index(obj.get("iv_index"))
        sig = (kid, khex)
        if sig not in seen:
            seen.add(sig)
            out.append((kid, khex, bind_val, iv_val))

    if primary_obj is not None:
        _add(primary_obj, fallback_id="0")
    if isinstance(raw, list):
        for idx, item in enumerate(raw):
            _add(item, fallback_id=f"#{idx}")
    elif isinstance(raw, Mapping):
        matched_list = False
        for lk in list_keys:
            cand = raw.get(lk)
            if isinstance(cand, list):
                matched_list = True
                for idx, item in enumerate(cand):
                    _add(item, fallback_id=f"#{idx}")
        if not matched_list and primary_obj is None:
            _add(raw)
    return out


def _pick_mesh_key_entry(
    entries: list[tuple[str, str, str, int | None]],
    wanted_id: str,
    *,
    fallback_bind_id: str = "",
) -> tuple[str, str, str, int | None] | None:
    if not entries:
        return None
    if wanted_id:
        for entry in entries:
            if _same_mesh_key_id(entry[0], wanted_id):
                return entry
    if fallback_bind_id:
        for entry in entries:
            if entry[2] and _same_mesh_key_id(entry[2], fallback_bind_id):
                return entry
    return entries[0]


def _extract_net_app_id_strs(row: Mapping[str, Any]) -> list[tuple[str, str]]:
    net_id = _norm_mesh_key_id(_first_non_empty(row, "netkey_id", "net_id", "net_index"))
    app_id = _norm_mesh_key_id(_first_non_empty(row, "appkey_id", "app_id", "app_index"))
    pairs: list[tuple[str, str]] = []
    app_list = row.get("appkey_id_list")
    if isinstance(app_list, list):
        for item in app_list:
            if isinstance(item, Mapping):
                a = _norm_mesh_key_id(_first_non_empty(item, "appkey_id", "app_id", "id", "index"))
                n = _norm_mesh_key_id(_first_non_empty(item, "netkey_id", "net_id", "net_index"))
                if (n or net_id) or (a or app_id):
                    pairs.append((n or net_id, a or app_id))
            else:
                a = _norm_mesh_key_id(item)
                if a or net_id:
                    pairs.append((net_id, a))
    if not pairs and (net_id or app_id):
        pairs.append((net_id, app_id))
    return pairs


def _first_non_empty(row: Mapping[str, Any], *keys: str) -> Any:
    for k in keys:
        v = row.get(k)
        if v not in (None, ""):
            return v
    return None


def _mesh_int(raw: Any) -> int | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return None
        try:
            return int(s, 16) if s.lower().startswith("0x") else int(s)
        except ValueError:
            return None
    return None


def _mesh_unicast_addr(raw: Any) -> Any:
    if raw in (None, "") or isinstance(raw, bool):
        return None
    from unihome.ble.mesh import parse_mesh_address

    parsed = parse_mesh_address(raw)
    return parsed if parsed > 0 else raw


def _mesh_network_id(net_key: Any) -> str | None:
    if not isinstance(net_key, str):
        return None
    s = net_key.strip()
    if not s:
        return None
    try:
        raw = bytes.fromhex(s)
    except ValueError:
        return None
    if len(raw) != 16:
        return None
    from unihome.ble.mesh import k3

    return k3(raw).hex()


def _unwrap_mesh_mapping(res: Any) -> Mapping[str, Any]:
    if isinstance(res, Mapping):
        inner = res.get("ctl_info")
        if isinstance(inner, Mapping):
            return inner
        if isinstance(inner, list) and inner and isinstance(inner[0], Mapping):
            return inner[0]
        return res
    if isinstance(res, list) and res and isinstance(res[0], Mapping):
        return res[0]
    return {}


def _extract_dev_row(res: Any, did: str) -> Mapping[str, Any] | None:
    if isinstance(res, Mapping):
        for list_key in ("list", "devs", "devices"):
            cand = res.get(list_key)
            if isinstance(cand, list):
                return _extract_dev_row(cand, did)
        dev_info = res.get("dev_info")
        if isinstance(dev_info, Mapping):
            return dev_info
        return res
    if isinstance(res, list):
        rows = [r for r in res if isinstance(r, Mapping)]
        for r in rows:
            if str(r.get("did") or r.get("dev_id") or "") == did:
                return r
        return rows[0] if rows else None
    return None


def _extract_ele_num(res: Any) -> int | None:
    row: Mapping[str, Any] | None = None
    if isinstance(res, Mapping):
        for list_key in ("list", "models", "info"):
            cand = res.get(list_key)
            if isinstance(cand, list) and cand and isinstance(cand[0], Mapping):
                row = cand[0]
                break
            if isinstance(cand, Mapping):
                row = cand
                break
        if row is None:
            row = res
    elif isinstance(res, list) and res and isinstance(res[0], Mapping):
        row = res[0]
    if row is None:
        return None
    n = _mesh_int(_first_non_empty(row, "ele_num", "element_num"))
    if n is not None and n > 0:
        return n
    elems = row.get("elements")
    if isinstance(elems, int) and not isinstance(elems, bool) and elems > 0:
        return elems
    if isinstance(elems, list) and len(elems) > 0:
        return len(elems)
    return None


def _has_mesh_device_binding(rec: Any) -> bool:
    return isinstance(rec, Mapping) and bool(
        rec.get("dev_key") or rec.get("unicast_addr") or rec.get("pri_address")
    )


def _mesh_binding_tuple(rec: Any) -> tuple[Any, ...]:
    if not isinstance(rec, Mapping):
        return ()
    dev_key = _extract_mesh_key_hex(rec.get("dev_key")) or rec.get("dev_key")
    net_key = _extract_mesh_key_hex(rec.get("net_key")) or rec.get("net_key")
    app_key = _extract_mesh_key_hex(rec.get("app_key")) or rec.get("app_key")
    return (dev_key, rec.get("unicast_addr"), rec.get("pri_address"), net_key, app_key)


def _parse_ble_mesh_keys(body: Any) -> dict[str, dict[str, Any]]:
    """Extract secret-free-indexed BLE Mesh key records from a ``/v2/blemesh/*`` payload."""
    res = body.get("result") if isinstance(body, Mapping) and "result" in body else body
    rows: list[Mapping[str, Any]] = []
    top_net_key: Any = None
    top_app_key: Any = None
    top_iv_index: Any = None
    if isinstance(res, list):
        rows = [r for r in res if isinstance(r, Mapping)]
    elif isinstance(res, Mapping):
        top_net_key = _first_non_empty(res, "net_key", "primary_netkey", "netkey")
        top_app_key = _first_non_empty(res, "app_key", "ctl_appkey", "appkey")
        top_iv_index = res.get("iv_index")
        for list_key in ("ctl_info", "list", "devices", "mesh_keys", "keys"):
            cand = res.get(list_key)
            if isinstance(cand, list):
                rows = [r for r in cand if isinstance(r, Mapping)]
                break
        if not rows and all(isinstance(v, Mapping) for v in res.values()):
            for did_k, v in res.items():
                rows.append({"did": did_k, **v})
    from unihome.ble.mibeacon import is_placeholder_bindkey as _is_ph_bk

    parsed: dict[str, dict[str, Any]] = {}
    for row in rows:
        did = str(row.get("did") or row.get("dev_id") or "").strip()
        if not did:
            continue
        rec = _build_mesh_record(
            row,
            default_net_key=top_net_key,
            default_app_key=top_app_key,
            default_iv_index=top_iv_index,
            is_placeholder_bk=_is_ph_bk,
            coerce_ints=False,
        )
        if rec:
            parsed[did] = rec
    return parsed


def _parse_subclass_id(raw: Any) -> int | None:
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, int):
        return raw if raw >= 0 else None
    if isinstance(raw, str):
        s = raw.strip()
        if s.isdigit():
            return int(s)
    return None


def _clean_split_names(raw: Any, *, str_keys: bool) -> dict[Any, str]:
    if not isinstance(raw, Mapping) or not raw:
        return {}
    return {
        (str(int(k)) if str_keys else int(k)): v.strip()
        for k, v in raw.items()
        if isinstance(k, (int, str)) and str(k).isdigit() and isinstance(v, str) and v.strip()
    }


def _build_mesh_record(
    row: Mapping[str, Any] | None,
    *,
    default_net_key: Any,
    default_app_key: Any,
    default_iv_index: Any,
    is_placeholder_bk: Callable[[str], bool],
    ele_by_pdid: Mapping[int, int] | None = None,
    coerce_ints: bool = True,
) -> dict[str, Any]:
    rec: dict[str, Any] = {}
    raw_net = _first_non_empty(row, "net_key", "primary_netkey", "netkey") if row else None
    raw_app = _first_non_empty(row, "app_key", "ctl_appkey", "appkey") if row else None
    net_key = (
        _extract_mesh_key_hex(raw_net)
        or (raw_net if isinstance(raw_net, str) and not isinstance(raw_net, Mapping) else None)
        or _extract_mesh_key_hex(default_net_key)
        or (default_net_key if not isinstance(default_net_key, Mapping) else None)
    )
    app_key = (
        _extract_mesh_key_hex(raw_app)
        or (raw_app if isinstance(raw_app, str) and not isinstance(raw_app, Mapping) else None)
        or _extract_mesh_key_hex(default_app_key)
        or (default_app_key if not isinstance(default_app_key, Mapping) else None)
    )
    if coerce_ints:
        iv_index = _mesh_iv_index(row.get("iv_index")) if row else None
        if iv_index is None:
            iv_index = _mesh_iv_index(default_iv_index)
    else:
        iv_index = row.get("iv_index") if row is not None else None
        if iv_index in (None, ""):
            iv_index = default_iv_index
    if net_key not in (None, ""):
        rec["net_key"] = net_key
        nid = _mesh_network_id(net_key)
        if nid:
            rec["network_id"] = nid
    if app_key not in (None, ""):
        rec["app_key"] = app_key
    if iv_index not in (None, ""):
        rec["iv_index"] = iv_index
    if row is None:
        return rec
    raw_dev = _first_non_empty(row, "dev_key", "device_key")
    dev_key = _extract_mesh_key_hex(raw_dev) or (raw_dev if not isinstance(raw_dev, Mapping) else None)
    if dev_key not in (None, ""):
        rec["dev_key"] = dev_key
    bk = _first_non_empty(row, "beaconkey") if coerce_ints else row.get("beaconkey")
    if bk not in (None, "") and not is_placeholder_bk(str(bk)):
        rec["beaconkey"] = bk
    addr_keys = (
        ("pri_address", "unicast_address", "uni_address", "unicast_addr", "mesh_addr", "address", "addr")
        if coerce_ints
        else ("unicast_addr", "pri_address", "unicast_address", "uni_address", "address", "addr")
    )
    raw_addr = _first_non_empty(row, *addr_keys)
    if raw_addr not in (None, ""):
        addr_val = _mesh_unicast_addr(raw_addr)
        if addr_val is not None or not coerce_ints:
            rec["unicast_addr"] = addr_val
            rec["pri_address"] = addr_val
    if row.get("mesh_addr") not in (None, ""):
        rec["mesh_addr"] = row["mesh_addr"]
    if coerce_ints:
        pdid = _mesh_int(row.get("pdid"))
        raw_ele = _mesh_int(_first_non_empty(row, "ele_num", "element_num"))
        if pdid is not None and pdid > 0:
            rec["pdid"] = pdid
            ele_num = raw_ele or (ele_by_pdid.get(pdid) if ele_by_pdid else None)
        else:
            ele_num = raw_ele
        if ele_num is not None and ele_num > 0:
            rec["ele_num"] = ele_num
        mac = _first_non_empty(row, "mac")
        if mac:
            rec["mac"] = str(mac)
    else:
        for fld in ("pdid", "mac", "ele_num"):
            if row.get(fld) not in (None, ""):
                rec[fld] = row[fld]
    return rec


def mask_user(user_id: Any) -> str:
    """Account id for display: first and last two characters only."""
    u = str(user_id or "")
    if not u:
        return ""
    return mask_middle(u, 2, 2) if len(u) > 4 else u[0] + MASK


_QR_ALLOWED_HOSTS: tuple[str, ...] = (
    "account.xiaomi.com",
    "id.mi.com",
    "api.io.mi.com",
    "fds.api.xiaomi.com",
    "mi-img.com",
    "mifile.cn",
)


def _is_allowed_qr_host(host: str) -> bool:
    h = host.strip().rstrip(".").lower()
    return bool(h) and any(h == suffix or h.endswith(f".{suffix}") for suffix in _QR_ALLOWED_HOSTS)


def make_qr_fetcher(session: Any, *, timeout: float = QR_TIMEOUT_S) -> Callable[[str], Awaitable[str | None]]:
    """Fetch the account server's QR PNG and inline it as a data URL for the panel."""

    async def fetch(url: str) -> str | None:
        import base64
        from urllib.parse import urljoin, urlsplit

        cur_url = str(url or "").strip()
        parts = urlsplit(cur_url)
        if parts.scheme != "https" or not parts.netloc or not _is_allowed_qr_host(parts.hostname or ""):
            return None
        hdrs = {"User-Agent": "Mozilla/5.0 (compatible; UniHome)"}
        async with asyncio.timeout(timeout):
            for _ in range(3):
                async with session.get(cur_url, headers=hdrs, allow_redirects=False) as r:
                    if r.status in (301, 302, 303, 307, 308):
                        r_hdrs = getattr(r, "headers", None) or {}
                        loc = str(r_hdrs.get("Location") or r_hdrs.get("location") or "").strip()
                        if not loc:
                            return None
                        next_url = urljoin(cur_url, loc)
                        next_parts = urlsplit(next_url)
                        if (
                            next_parts.scheme != "https"
                            or not next_parts.netloc
                            or not _is_allowed_qr_host(next_parts.hostname or "")
                        ):
                            return None
                        cur_url = next_url
                        continue
                    if r.status != 200:
                        return None
                    body = await read_bounded_response(r, QR_MAX_BYTES)
                    if not body or len(body) > QR_MAX_BYTES:
                        return None
                    r_hdrs = getattr(r, "headers", None) or {}
                    ctype = (r_hdrs.get("Content-Type") or "image/png").split(";")[0].strip()
                    if not ctype.startswith("image/"):
                        return None
                    return f"data:{ctype};base64,{base64.b64encode(body).decode()}"
            return None

    return fetch


def prune_stale_device_keys(data: dict[str, Any], *, keep_keys: Collection[str] = ()) -> bool:
    """Remove cached ``bindkeys`` and ``ble_mesh_keys`` for DIDs absent from ``data['devices']``."""
    if not isinstance(data, dict):
        return False
    raw_devs = data.get("devices")
    if not isinstance(raw_devs, Iterable) or isinstance(raw_devs, (str, bytes)):
        return False
    present_dids = {
        str(r.get("did") or "").strip()
        for r in raw_devs
        if isinstance(r, Mapping) and str(r.get("did") or "").strip()
    }
    if not present_dids:
        return False
    keep = {str(k).strip() for k in (keep_keys or ()) if str(k).strip()}
    changed = False

    bks = data.get("bindkeys")
    if isinstance(bks, dict) and bks:
        stale_bks = [
            k
            for k in list(bks)
            if not str(k).startswith("__") and str(k) not in present_dids and str(k) not in keep
        ]
        if stale_bks:
            for k in stale_bks:
                bks.pop(k, None)
            changed = True

    mks = data.get("ble_mesh_keys")
    if isinstance(mks, dict) and mks:
        stale_mks = [
            k
            for k in list(mks)
            if not str(k).startswith("__") and str(k) not in present_dids and str(k) not in keep
        ]
        if stale_mks:
            fam_seed: dict[str, Any] | None = None
            if "__family__" not in mks and len(stale_mks) >= len(mks):
                for k in stale_mks:
                    rec = mks.get(k)
                    if isinstance(rec, Mapping):
                        nk = _extract_mesh_key_hex(rec.get("net_key"))
                        ak = _extract_mesh_key_hex(rec.get("app_key"))
                        if nk and ak:
                            fam_seed = {"net_key": nk, "app_key": ak}
                            nid = _mesh_network_id(nk)
                            if nid:
                                fam_seed["network_id"] = nid
                            iv = _mesh_iv_index(rec.get("iv_index"))
                            if iv is not None:
                                fam_seed["iv_index"] = iv
                            break
            for k in stale_mks:
                mks.pop(k, None)
            if fam_seed and not mks:
                mks["__family__"] = fam_seed
            changed = True

    return changed


from .cloud_domains import (  # noqa: E402
    CloudAuthOAuthMixin,
    CloudKeysSyncMixin,
    CloudRoomMetadataMixin,
    bind_cloud_module,
)


class CloudAccountManager(CloudRoomMetadataMixin, CloudKeysSyncMixin, CloudAuthOAuthMixin):
    def __init__(
        self,
        hass: Any,
        *,
        entry_id: str = "",
        store_factory: Callable[[str], Any] | None = None,
        login_factory: Callable[[str, Any], Any] = _default_login_manager,
        sync: Callable[[Any, str], Awaitable[Any]] = _default_sync,
        restore: Callable[[str, Any], Any] | None = _default_restore,
        fetch_qr: Callable[[str], Awaitable[str | None]] | None = None,
        manual_bindkeys: Callable[[], Mapping[str, str]] | None = None,
        client_id: str = "",
    ) -> None:
        self.hass = hass
        self.entry_id = str(entry_id or "")
        self._coord = _resolve_cloud_coordinator(hass, self.entry_id)
        #: persistent install id (entry options ``central_client_id``): the hub MQTT client
        #: id and the input of the central cert CN. Never regenerated per run.
        self.client_id = str(client_id or "")
        self._renewer: Any = None
        self.cert_listeners: list[Callable[[], Any]] = []
        if store_factory is None:
            from homeassistant.helpers.storage import Store

            def store_factory(key: str) -> Any:
                return Store(hass, STORE_VERSION, key, private=True)

        self._snap_store = store_factory(SNAPSHOT_KEY)
        self.token_store = StoreTokenStore(store_factory(TOKEN_KEY))
        self._legacy_token_store = StoreTokenStore(store_factory(LEGACY_BACKUP_TOKEN_KEY))
        self._login_factory = login_factory
        self._sync = sync
        self._init_sync = sync
        self._sync_accepts_client_id = _accepts_kw(sync, "client_id")
        self._sync_accepts_want_cert = _accepts_kw(sync, "want_central_cert")
        self._sync_accepts_known_bks = _accepts_kw(sync, "known_bindkeys")
        self._sync_accepts_known_dids = _accepts_kw(sync, "known_dids")
        self._sync_accepts_bk_dids = _accepts_kw(sync, "bindkey_dids")
        self._restore = restore
        self._init_restore = restore
        self._restore_accepts_3 = _restore_accepts_token_data(restore) if restore is not None else False
        self._fetch_qr = fetch_qr
        self._manual_bindkeys = manual_bindkeys or dict
        self.data: dict[str, Any] = {}
        self._saved_sig: str | None = None
        self._confirmed_sig: str | None = None
        self._dirty_gen: int = 0
        self._devices_cache: tuple[Any, Any, int, tuple[Any, ...]] | None = None
        self._dev_index_cache: tuple[Any, int, dict[str, dict[str, Any]]] | None = None
        self._cert_exp_cache: tuple[Any, float | None] | None = None
        self._delay_save_armed = False
        self._dirty_snapshot = False
        self._coalesced_save_task: asyncio.Task[None] | None = None
        self._logged_out_marker = False
        self._closed = False
        self.api: Any = None
        self._keys: Any = None
        self._allow_session: bool = True
        self._logins: dict[str, tuple[Any, str]] = {}    # flow id -> (manager, region)
        self._oauth_webhooks: dict[str, str] = {}        # flow id -> webhook id
        self._syncing: dict[str, tuple[str, asyncio.Future[dict[str, Any]]]] = {}
        self._done: dict[str, dict[str, Any]] = {}
        self._pending_removed_dids: list[str] = []
        self.on_oauth_webhook_done: Callable[[], Any] | None = None
        # set by the runtime: called once per failure streak when the session is rejected
        self.on_auth_error: Callable[[BaseException], None] | None = None
        self.on_auth_ok: Callable[[], None] | None = None
        self.auth_failed = False
        self._live = LiveCloudApi(self)

    def _invalidate_session(self, *, bump_version: bool = True) -> int:
        self._coord.session_epoch += 1
        if bump_version:
            self._coord.snapshot_version += 1
        self._coord.inflight_inc.clear()
        return self._coord.session_epoch
    def _cancel_pending_save(self) -> None:
        self._delay_save_armed = False
        task, self._coalesced_save_task = self._coalesced_save_task, None
        if task is not None:
            if not task.done():
                task.cancel()
            elif not task.cancelled():
                task.exception()
    def _materialize_delayed_save(self) -> dict[str, Any]:
        self._delay_save_armed = False
        self._dirty_snapshot = False
        if self._logged_out_marker:
            return {"logged_out": True}
        # Do not mark _saved_sig as confirmed persisted here: HA Store calls data_func
        # before disk I/O and swallows WriteError internally.
        return self.data
    async def _run_coalesced_save(self) -> None:
        try:
            await asyncio.sleep(0)
            if self._closed or self._logged_out_marker:
                return
            store = getattr(self, "_snap_store", None)
            if store is None:
                return
            sig = _snapshot_sig(self.data)
            if self._confirmed_sig is not None and sig == self._confirmed_sig:
                self._saved_sig = sig
                self._dirty_snapshot = False
                return
            save_gen = self._dirty_gen
            await store.async_save(self.data)
            if not self._logged_out_marker and self._dirty_gen == save_gen:
                self._saved_sig = sig
                self._confirmed_sig = sig
                self._dirty_snapshot = False
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._dirty_snapshot = True
            _LOG.warning("deferred cloud snapshot save failed: %s", type(exc).__name__)
        finally:
            if self._coalesced_save_task is asyncio.current_task():
                self._coalesced_save_task = None
    async def async_flush_snapshot(self) -> None:
        """Flush any deferred room-override snapshot save immediately."""
        if self._logged_out_marker or self._closed:
            return
        if (
            self._confirmed_sig is not None
            and _snapshot_sig(self.data) == self._confirmed_sig
        ):
            self._cancel_pending_save()
            self._saved_sig = self._confirmed_sig
            self._dirty_snapshot = False
            return
        was_delay_armed = self._delay_save_armed
        was_dirty = self._dirty_snapshot
        if not (
            self._coalesced_save_task is not None
            or was_delay_armed
            or was_dirty
        ):
            return
        await self._async_save_snapshot(force=was_delay_armed and self._confirmed_sig is None)
    async def _async_save_snapshot(self, *, force: bool = False, delay_s: float = 0.0) -> None:
        store = getattr(self, "_snap_store", None)
        if store is None or self._logged_out_marker:
            return
        if delay_s > 0.0:
            if self._delay_save_armed and not force:
                return
            if not force and self._confirmed_sig is not None:
                if _snapshot_sig(self.data) == self._confirmed_sig:
                    self._saved_sig = self._confirmed_sig
                    self._dirty_snapshot = False
                    return
            self._saved_sig = None
            self._dirty_snapshot = True
            self._dirty_gen += 1
            delay_fn = getattr(store, "async_delay_save", None)
            if callable(delay_fn):
                try:
                    self._delay_save_armed = True
                    delay_fn(self._materialize_delayed_save, delay_s)
                    return
                except Exception as exc:
                    self._delay_save_armed = False
                    _LOG.warning("cloud snapshot delay_save arm failed: %s", type(exc).__name__)
            task = self._coalesced_save_task
            if task is None or task.done():
                with contextlib.suppress(RuntimeError):
                    self._coalesced_save_task = asyncio.create_task(self._run_coalesced_save())
                    return
            else:
                return
        self._cancel_pending_save()
        sig = _snapshot_sig(self.data)
        if not force and self._confirmed_sig is not None and sig == self._confirmed_sig:
            self._saved_sig = sig
            self._dirty_snapshot = False
            return
        self._dirty_gen += 1
        save_gen = self._dirty_gen
        try:
            await store.async_save(self.data)
        except Exception:
            self._dirty_snapshot = True
            raise
        if self._dirty_gen == save_gen:
            self._saved_sig = sig
            self._confirmed_sig = sig
            self._dirty_snapshot = False
    async def async_load(self, *, auto_import: bool = True, allow_session: bool = True) -> None:
        self._closed = False
        self._allow_session = bool(allow_session)
        if not allow_session:
            self._invalidate_session()
        raw = dict(await self._snap_store.async_load() or {})
        logged_out = bool(raw.get("logged_out"))
        self._devices_cache = None
        self._dev_index_cache = None
        self._cert_exp_cache = None
        if logged_out and not raw.get("devices") and not raw.get("user_id") and not raw.get("auth_style"):
            self.data = {}
            self._saved_sig = None
            self._confirmed_sig = None
            self._dirty_snapshot = False
            self._logged_out_marker = True
        else:
            self.data = raw
            pruned = prune_stale_device_keys(self.data)
            sig = _snapshot_sig(self.data) if raw else None
            self._saved_sig = None if pruned else sig
            self._confirmed_sig = None if pruned else sig
            self._dirty_snapshot = bool(pruned)
            self._logged_out_marker = False
            if pruned:
                with contextlib.suppress(Exception):
                    await self._async_save_snapshot(force=True)
        if not allow_session:
            old, self.api = self.api, None
            if old is not None:
                await _close_obj(old)
            self._refresh_keys()
            self._cert_renewed()
            return
        tok = await self.token_store.load()
        if self.data and self.api is None and self._restore is not None and tok:
            try:
                acc3 = self._restore_accepts_3 if self._restore is self._init_restore else None
                self.api = _call_restore(
                    self._restore,
                    self.data.get("region", "cn"),
                    self.token_store,
                    tok,
                    accepts_3=acc3,
                )
            except Exception as exc:
                _LOG.warning("cloud session could not be restored: %s", type(exc).__name__)
        if auto_import and not logged_out and not self.data and self.api is None and self.hass is not None:
            await self.async_import_xiaomi_home()
        if self.data and self.hass is not None:
            await self._dedupe_active_xiaomi_home_identity()
        self._refresh_keys()
        self._cert_renewed()
    async def _dedupe_active_xiaomi_home_identity(self) -> None:
        """Rotate client_id & cert if they collide with an active ``xiaomi_home`` integration."""
        if not self._allow_session:
            return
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
        self._cert_exp_cache = None
        if self.api is not None:
            try:
                if await self._issue_central("xiaomi_home_coexist_dedupe", _persist=False):
                    c = self.data.get("central")
                    if isinstance(c, dict) and not c.get("ca_pem") and old_ca:
                        c["ca_pem"] = old_ca
            except Exception as exc:
                _LOG.warning("central cert rotation after xiaomi_home dedupe failed: %s", type(exc).__name__)
        await self._async_save_snapshot()
    async def async_import_xiaomi_home(
        self,
        *,
        sync: bool = True,
        user_id: str = "",
        region: str = "",
    ) -> bool:
        """Import OAuth credentials & central cert from an existing HA ``xiaomi_home`` install."""
        if self._restore is None:
            return False
        from ..migration.import_xh import async_import_from_ha

        try:
            if user_id or region:
                imported = await async_import_from_ha(self.hass, user_id=user_id, region=region)
            else:
                imported = await async_import_from_ha(self.hass)
        except Exception as exc:
            _LOG.warning("xiaomi_home credential detection failed: %s", type(exc).__name__)
            return False
        if imported is None:
            return False
        tok = imported.token_record()
        acc3 = self._restore_accepts_3 if self._restore is self._init_restore else None
        wants_3 = _restore_accepts_token_data(self._restore) if acc3 is None else acc3
        prev_tok = None
        tok_saved = False
        if not wants_3:
            prev_tok = await self.token_store.load()
            await self.token_store.save(tok)
            tok_saved = True
        try:
            api = _call_restore(self._restore, imported.region, self.token_store, tok, accepts_3=acc3)
        except Exception as exc:
            if tok_saved:
                with contextlib.suppress(Exception):
                    if prev_tok is not None:
                        await self.token_store.save(prev_tok)
                    else:
                        await self.token_store.clear()
            with contextlib.suppress(Exception):
                await self._legacy_token_store.clear()
            _LOG.warning("imported xiaomi_home session could not be restored: %s", type(exc).__name__)
            return False
        if wants_3:
            prev_tok = await self.token_store.load()
            await self.token_store.save(tok)
            tok_saved = True

        old_client_id = self.client_id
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
            central_rec = imported.central_record() if imported.central_client_id else None

        target_data: dict[str, Any] = {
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
                target_data = merged
        if self._closed:
            self.client_id = old_client_id
            await _close_obj(api)
            if tok_saved:
                with contextlib.suppress(Exception):
                    if prev_tok is not None:
                        await self.token_store.save(prev_tok)
                    else:
                        await self.token_store.clear()
            return False
        await self._commit_snapshot(target_data, new_api=api, allow_session=True)
        _LOG.info("imported Xiaomi cloud credentials from existing HA xiaomi_home (%d device(s))",
                  len(self.data.get("devices") or ()))
        return True
    async def _commit_snapshot(
        self,
        data: dict[str, Any],
        *,
        new_api: Any = _MISSING,
        allow_session: bool | None = None,
        expected_epoch: int | None = None,
        expected_api: Any = _MISSING,
        expected_version: int | None = None,
    ) -> Any:
        old = None
        async with self._coord.commit_lock:
            if expected_epoch is not None and (
                self._closed
                or self._logged_out_marker
                or self._coord.session_epoch != expected_epoch
                or (expected_api is not _MISSING and self.api is not expected_api)
                or not self._allow_session
            ):
                raise LoginError("cloud session changed during sync")
            if expected_version is not None and self._coord.snapshot_version != expected_version:
                return _STALE_SNAPSHOT
            if self._closed:
                return None
            self._cancel_pending_save()
            self._logged_out_marker = False
            old_uid = str((self.data or {}).get("user_id") or "")
            new_uid = str((data or {}).get("user_id") or "")
            account_switched = bool(old_uid and new_uid and old_uid != new_uid)
            api_replaced = new_api is not _MISSING and new_api is not self.api
            self._coord.snapshot_version += 1
            if api_replaced or account_switched:
                self._coord.session_epoch += 1
            self._coord.inflight_inc.clear()
            if allow_session is not None:
                self._allow_session = allow_session
            self.data = data
            self._devices_cache = None
            self._dev_index_cache = None
            self._cert_exp_cache = None
            if new_api is not _MISSING:
                old, self.api = self.api, new_api
            await self._async_save_snapshot()
            self._refresh_keys()
            self._cert_renewed()
            self._auth_restored()
        if old is not None and old is not new_api:
            await _close_obj(old)
        return old
    def report_auth_error(self, exc: BaseException) -> None:
        """Record a rejected cloud session and notify the auth-error listener."""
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
    async def async_mark_logged_out(self) -> None:
        """Persist explicit opt-out / logout so startup skips xiaomi_home auto-import."""
        self._cancel_pending_save()
        self._dirty_snapshot = False
        self._logged_out_marker = True
        self._saved_sig = None
        self._confirmed_sig = None
        await self._snap_store.async_save({"logged_out": True})
    async def async_logout(self) -> None:
        async with self._coord.commit_lock:
            self._invalidate_session()
            self._cancel_pending_save()
            self._logged_out_marker = True
            old = self.api
            self.data, self.api = {}, None
            self._devices_cache = None
            self._dev_index_cache = None
            self._cert_exp_cache = None
            self.auth_failed = False
            self._done.clear()
            self._syncing.clear()
            renewer, self._renewer = self._renewer, None
            await self.async_mark_logged_out()
            await self.token_store.clear()
            self._refresh_keys()
            self._cert_renewed()
        if renewer is not None:
            await renewer.stop()
        await _close_obj(old)
    @property
    def logged_in(self) -> bool:
        return bool(self.data)
    def summary(self) -> dict[str, Any]:
        """Secret-free account summary for the panel / diagnostics."""
        d = self.data
        devs = d.get("devices") or ()
        with_token = 0
        rooms_set: set[str] = set()
        for x in devs:
            if x.get("token"):
                with_token += 1
            room = x.get("room")
            if room:
                rooms_set.add(room)
        return {
            "logged_in": self.logged_in,
            "region": d.get("region"),
            "auth_style": d.get("auth_style"),
            "devices": len(devs),
            "scenes": len(d.get("scenes") or ()),
            "with_token": with_token,
            "bindkeys": len(d.get("bindkeys") or ()),
            "central_cert": bool(d.get("central")),
            "central_cert_expires": self.central_cert_expires(),
            "rooms": sorted(rooms_set),
            "warnings": list(d.get("warnings") or ()),
            "fetched_at": d.get("fetched_at"),
            "user": mask_user(d.get("user_id")),
            "needs_reauth": self.auth_failed,
        }


bind_cloud_module(
    _sys.modules[__name__],
    CloudRoomMetadataMixin,
    CloudKeysSyncMixin,
    CloudAuthOAuthMixin,
)
