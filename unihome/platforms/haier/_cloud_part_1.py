# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'cloud' == '__init__' else _il.import_module('.cloud', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

HAIER_ZJ_HOST = "https://zj.haier.net"
_LOG = logging.getLogger(__name__)
HAIER_OAUTH_HOST = "https://ha.haier.net"
HAIER_UWS_HOST = "https://uws.haier.net"
APP_SOURCE_WXAPP = "wxapp"
APP_SOURCE_APP = "app"
APP_SOURCE_OAUTH = "oauth"
DEFAULT_APP_SOURCE = APP_SOURCE_WXAPP
APP_SOURCES: dict[str, tuple[str, str]] = {
    APP_SOURCE_WXAPP: ("MB-SHEZJAPPWXXCX-0000", "79ce99cc7f9804663939676031b8a427"),
    APP_SOURCE_APP: ("MB-UZHSH-0001", "5dfca8714eb26e3a776e58a8273c8752"),
    APP_SOURCE_OAUTH: ("MB-SHEZJAPPWXXCX-0000", "79ce99cc7f9804663939676031b8a427"),
}
DEFAULT_APP_ID = APP_SOURCES[DEFAULT_APP_SOURCE][0]
OAUTH_REFRESH_APP_ID = "MB-ISP72111109101-0004"
OAUTH_REFRESH_APP_VERSION = "1.0.0"
TOKEN_REFRESH_MARGIN_S = 120.0
OAUTH_REFRESH_COOLDOWN_S = 300.0
_MAX_BODY_BYTES = 256_000
_HAIER_SENSITIVE_QS_RE = re.compile(
    r"((?:[?&]|\b)(?:access_token|refresh_token|client_secret|code|signature|sign|token|key|password)=)([^&\s\"']+)",
    re.IGNORECASE,
)
def scrub_haier_url(text: str) -> str:
    """Redact sensitive query parameters from Haier cloud URLs or error strings."""
    if not text:
        return ""
    return _HAIER_SENSITIVE_QS_RE.sub(r"\1***", str(text))
class HaierCloudError(Exception):
    """Error raised during Haier cloud authentication or inventory calls."""

    __slots__ = ("code",)

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(scrub_haier_url(message) or code)
        self.code = code
def _mask_account(raw: str) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    if "@" in s:
        user, _, dom = s.partition("@")
        head = user[:2] if len(user) > 2 else user[:1]
        return f"{head}***@{dom}"
    if len(s) >= 7:
        return f"{s[:3]}****{s[-4:]}"
    return s[:1] + "***"
@dataclass(slots=True)
class HaierCredentials:
    """Private Store-backed Haier China SmartHome credentials (OAuth tokens + optional password)."""

    access_token: str = ""
    refresh_token: str = ""
    client_id: str = ""
    app_source: str = DEFAULT_APP_SOURCE
    expires_at: float = 0.0
    account_hint: str = ""
    username: str = ""
    password: str = ""
    detached_external: bool = False

    @property
    def has_auth(self) -> bool:
        return bool(self.refresh_token or self.access_token or (self.username and self.password))

    def to_store(self) -> dict[str, Any]:
        return {
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "client_id": self.client_id,
            "app_source": self.app_source,
            "expires_at": float(self.expires_at),
            "account_hint": self.account_hint,
            "username": self.username,
            "password": self.password,
            "detached_external": bool(self.detached_external),
        }

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "logged_in": self.has_auth,
            "account_hint": self.account_hint,
            "client_id": self.client_id,
            "app_source": self.app_source,
            "has_refresh_token": bool(self.refresh_token),
            "has_password": bool(self.username and self.password),
            "expires_at": float(self.expires_at),
        }

    @classmethod
    def from_store(cls, raw: Any) -> HaierCredentials:
        if not isinstance(raw, Mapping):
            return cls()
        return cls(
            access_token=str(raw.get("access_token") or ""),
            refresh_token=str(raw.get("refresh_token") or ""),
            client_id=str(raw.get("client_id") or ""),
            app_source=str(raw.get("app_source") or DEFAULT_APP_SOURCE),
            expires_at=float(raw.get("expires_at") or 0.0),
            account_hint=str(raw.get("account_hint") or ""),
            username=str(raw.get("username") or ""),
            password=str(raw.get("password") or ""),
            detached_external=bool(raw.get("detached_external", False)),
        )
@dataclass(frozen=True, slots=True)
class HaierCloudDevice:
    """One Haier cloud appliance inventory record."""

    device_id: str
    name: str
    model: str
    product_code: str = ""
    online: bool = False
    wifi_type: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "device_id": self.device_id,
            "name": self.name,
            "model": self.model,
            "product_code": self.product_code,
            "online": self.online,
            "wifi_type": self.wifi_type,
        }
def _app_creds(app_source: str, fallback_id: str = DEFAULT_APP_ID) -> tuple[str, str]:
    src = str(app_source or DEFAULT_APP_SOURCE).strip().lower()
    if src in APP_SOURCES:
        return APP_SOURCES[src]
    for aid, akey in APP_SOURCES.values():
        if aid == fallback_id:
            return aid, akey
    return APP_SOURCES[DEFAULT_APP_SOURCE]
_STRIP_WS_TRANS = str.maketrans("", "", " \t\r\n")
_OK_RET_CODES = frozenset({None, "00000", "0", 0, 200})
_AUTH_RET_CODES = frozenset({"401", "1001", "1002", "20001", "43005"})
def _sign_request(app_id: str, app_key: str, timestamp: str, url: str, body: str = "") -> str:
    return get_native_core().haier_sign_cloud_request(
        str(app_id), str(app_key), str(timestamp), str(url), str(body or "")
    )
def _extract_data(doc: Any) -> dict[str, Any]:
    if not isinstance(doc, Mapping):
        raise HaierCloudError("haier_bad_reply", "unexpected cloud response")
    ret_code = doc.get("retCode")
    if ret_code not in _OK_RET_CODES:
        code = "haier_auth" if str(ret_code) in _AUTH_RET_CODES else "haier_http"
        raise HaierCloudError(code, str(doc.get("retInfo") or f"Haier API error {ret_code}"))
    inner = doc.get("data")
    if isinstance(inner, Mapping):
        return dict(inner)
    return dict(doc)
def _token_bundle(
    data: Mapping[str, Any],
    *,
    fallback_client_id: str = "",
    fallback_refresh: str = "",
    app_source: str = DEFAULT_APP_SOURCE,
    account_hint: str = "",
    username: str = "",
    password: str = "",
    now: float | None = None,
) -> HaierCredentials:
    tok_src: Mapping[str, Any] = data
    if isinstance(data.get("tokenInfo"), Mapping):
        tok_src = data["tokenInfo"]
    access = str(
        tok_src.get("accountToken")
        or tok_src.get("accessToken")
        or tok_src.get("access_token")
        or ""
    ).strip()
    refresh = str(
        tok_src.get("refreshToken")
        or tok_src.get("refresh_token")
        or fallback_refresh
    ).strip()
    cid = str(
        tok_src.get("clientId")
        or tok_src.get("client_id")
        or data.get("clientId")
        or fallback_client_id
    ).strip()
    default_ttl = 86400 if (app_source or DEFAULT_APP_SOURCE).strip().lower() == APP_SOURCE_OAUTH else 7200
    expires_raw = tok_src.get("expiresIn") or tok_src.get("expires_in") or default_ttl
    try:
        ttl = max(60.0, float(expires_raw))
    except (TypeError, ValueError):
        ttl = float(default_ttl)
    if not access and not refresh:
        raise HaierCloudError("haier_auth", "cloud reply did not contain tokens")
    cur = time.time() if now is None else float(now)
    return HaierCredentials(
        access_token=access,
        refresh_token=refresh,
        client_id=cid,
        app_source=app_source or DEFAULT_APP_SOURCE,
        expires_at=cur + ttl,
        account_hint=account_hint or _mask_account(username),
        username=username,
        password=password,
        detached_external=False,
    )
