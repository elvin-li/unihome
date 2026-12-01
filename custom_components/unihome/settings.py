"""Panel settings: a flat, typed view (``schema`` + ``options``) over the stored entry options.

The entry keeps the nested layout of :data:`const.DEFAULT_OPTIONS` (what the stack adapter
reads). The panel edits a flat form built from :data:`SCHEMA` (``docs/ui.md``, "Settings and
logs"). :func:`flat_options` and :func:`apply_flat` translate between the two, and every value
is validated here, server side, before it is stored.

Secrets: manual BLE keys live in ``ble_bindkeys = {MAC: hex}``. They are only ever returned
masked (``"***"``); sending the mask back keeps the stored key.
"""
from __future__ import annotations

import copy
import ipaddress
import re
from typing import Any

from .const import CLOUD_REGIONS, LOG_LEVELS, TRANSPORT_KINDS, merged_options
from .redact import MASK
_HOSTNAME = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9]([A-Za-z0-9-]{0,62})(\.[A-Za-z0-9]([A-Za-z0-9-]{0,62}))*\.?$")
_MAC = re.compile(r"^[0-9A-Fa-f]{2}([:-]?[0-9A-Fa-f]{2}){5}$")
_HEX32 = re.compile(r"^[0-9A-Fa-f]{32}$")
MAX_BINDKEYS = 512

TRI = ("auto", "on", "off")
_TRI_VALUE = {"auto": None, "on": True, "off": False}
_TRI_NAME = {None: "auto", True: "on", False: "off"}


class SettingsError(ValueError):
    pass


def _l(zh: str, en: str) -> dict[str, str]:
    return {"zh": zh, "en": en}


_SECTIONS = {
    "hubs": _l("本地中枢", "Local hubs"),
    "paths": _l("连接方式", "Connection paths"),
    "cloud": _l("小米云", "Xiaomi cloud"),
    "ble": _l("蓝牙", "Bluetooth"),
    "routing": _l("路由", "Routing"),
    "entities": _l("实体", "Entities"),
    "general": _l("常规", "General"),
}

_TRI_OPTS = [{"value": "auto", "label": _l("自动", "Auto")},
             {"value": "on", "label": _l("开启", "On")},
             {"value": "off", "label": _l("关闭", "Off")}]

# flat key -> transport kind for the auto/on/off switches
TRANSPORT_FIELDS: dict[str, str] = {
    "xiaomihub_enabled": "xiaomihub",
    "central_enabled": "central_mips",
    "gateway_root_enabled": "gateway_root",
    "miio_lan_enabled": "miio_lan",
    "cloud_mqtt_enabled": "cloud_mqtt",
    "cloud_http_enabled": "cloud_http",
}
_TRANSPORT_LABELS = {
    "xiaomihub_enabled": (_l("xiaomihub 本地中枢", "xiaomihub local hub"), "hubs"),
    "central_enabled": (_l("小米中枢网关", "Xiaomi central hub"), "hubs"),
    "gateway_root_enabled": (_l("已 root 的网关", "Rooted gateways"), "hubs"),
    "miio_lan_enabled": (_l("局域网 miio", "miio over LAN"), "paths"),
    "cloud_mqtt_enabled": (_l("云端推送", "Cloud push"), "cloud"),
    "cloud_http_enabled": (_l("云端请求(兜底)", "Cloud requests (fallback)"), "cloud"),
}


# flat key -> (RouterConfig field, type, default, min, max). Stored under ``options["router"]``
# only when it differs from the default, so a later router default change reaches every user.
ROUTER_FIELDS: dict[str, tuple[str, str, Any, float | None, float | None]] = {
    "router_attempt_timeout": ("attempt_timeout", "float", 10.0, 0.5, 60.0),
    "router_prefer_push_reads": ("prefer_push_reads", "bool", True, None, None),
    "router_hedge_reads": ("hedge_reads", "bool", True, None, None),
    "router_hedge_to_cloud": ("hedge_to_cloud", "bool", False, None, None),
    "router_breaker_failures": ("breaker_failures", "int", 3, 1, 20),
    "router_breaker_cooldown": ("breaker_cooldown", "float", 5.0, 0.5, 600.0),
}
_ROUTER_LABELS: dict[str, tuple[dict[str, str], dict[str, str]]] = {
    "router_attempt_timeout": (_l("单次请求超时(秒)", "Request timeout (s)"),
                               _l("一条路径最长等待多久再换下一条", "Longest wait on one path before the next")),
    "router_prefer_push_reads": (_l("优先读推送过的路径", "Read from paths that push"),
                                 _l("刚推送过状态的路径缓存最新,读取不打扰设备",
                                    "A path that just pushed has current state; reading it costs no device traffic")),
    "router_hedge_reads": (_l("慢读并发备选路径", "Hedge slow reads"),
                           _l("第一条路径慢于平时时同时问下一条,先到先用",
                              "Ask the next path too when the first is slower than usual; first answer wins")),
    "router_hedge_to_cloud": (_l("并发读也可用云端", "Hedge into the cloud"),
                              _l("会消耗云端调用额度", "Spends cloud request quota")),
    "router_breaker_failures": (_l("连续失败几次后暂停路径", "Failures before a path pauses"),
                                _l("暂停期间直接走其他路径", "While paused, other paths are used at once")),
    "router_breaker_cooldown": (_l("路径暂停时长(秒)", "Path pause (s)"),
                                _l("之后先试一次,成功就恢复", "Then one trial request; success resumes it")),
}


def _field(key: str, type_: str, default: Any, section: str, label: dict[str, str],
           help_: dict[str, str] | None = None, **kw: Any) -> dict[str, Any]:
    f = {"key": key, "type": type_, "default": default, "section": section,
         "section_label": _SECTIONS[section], "label": label}
    if help_:
        f["help"] = help_
    f.update(kw)
    return f


SCHEMA: list[dict[str, Any]] = [
    *(_field(k, "select", "auto", sec, lab, _l("自动:找到时开启", "Auto: on when found"), options=_TRI_OPTS)
      for k, (lab, sec) in _TRANSPORT_LABELS.items() if sec == "hubs"),
    _field("xiaomihub_host", "str", "", "hubs", _l("xiaomihub 地址", "xiaomihub host"),
           _l("留空则自动查找", "Empty = find it automatically"), placeholder="10.0.0.5"),
    _field("xiaomihub_port", "int", 0, "hubs", _l("xiaomihub MQTT 端口", "xiaomihub MQTT port"),
           _l("0 = 默认", "0 = default"), min=0, max=65535),
    _field("aqara_enabled", "select", "auto", "hubs", _l("Aqara 网关", "Aqara hubs"),
           _l("自动:发现或填写了网关时开启", "Auto: on when a hub is found or entered"), options=_TRI_OPTS),
    _field("aqara_hosts", "str", "", "hubs", _l("Aqara 网关地址", "Aqara hub addresses"),
           _l("自动发现之外再加的网关,逗号分隔", "Hubs to add besides the ones found, comma separated"),
           placeholder="10.0.0.6, 10.0.0.7"),
    _field("aqara_lan_password", "str", "", "hubs", _l("Aqara 局域网密钥", "Aqara LAN key"),
           _l("米家/Aqara App 里的局域网通信密码;留空则只读",
              "The LAN protocol password from the app; empty = read only"), secret=True),
    *(_field(k, "select", "auto", sec, lab, options=_TRI_OPTS)
      for k, (lab, sec) in _TRANSPORT_LABELS.items() if sec != "hubs"),
    _field("poll_interval", "int", 60, "paths", _l("轮询间隔(秒)", "Poll interval (s)"),
           _l("只轮询没有推送的设备;0 = 关闭", "Only devices without push; 0 = off"), min=0, max=3600),
    _field("cloud_region", "select", "cn", "cloud", _l("云端区域", "Cloud region"),
           options=list(CLOUD_REGIONS)),
    _field("ble_local_radio", "bool", False, "ble", _l("使用本机蓝牙", "Use this host's Bluetooth"),
           _l("用 Home Assistant 主机的蓝牙适配器扫描", "Scan with the Home Assistant host's adapter")),
    *(_field(k, typ, dflt, "routing", _ROUTER_LABELS[k][0], _ROUTER_LABELS[k][1],
             **({} if lo is None else {"min": lo, "max": hi}))
      for k, (_n, typ, dflt, lo, hi) in ROUTER_FIELDS.items()),
    _field("hide_non_standard", "bool", True, "entities", _l("隐藏非标准实体", "Hide non-standard entities"),
           _l("厂商私有属性默认禁用,可在 HA 中手动启用",
              "Vendor-specific properties start disabled; enable them in HA if needed")),
    _field("log_level", "select", "info", "general", _l("日志级别", "Log level"), options=list(LOG_LEVELS)),
]
SCHEMA_KEYS = frozenset(f["key"] for f in SCHEMA)
SECRET_KEYS = ("ble_bindkeys",)
MAX_AQARA_HOSTS = 16
MAX_AQARA_PASSWORD = 64
ACCEPTED_KEYS = SCHEMA_KEYS | set(SECRET_KEYS)


def schema() -> list[dict[str, Any]]:
    return copy.deepcopy(SCHEMA)


def flat_options(stored: dict[str, Any] | None) -> dict[str, Any]:
    """Stored entry options -> the panel's flat form, secrets masked."""
    o = merged_options(stored)
    out: dict[str, Any] = {}
    for key, kind in TRANSPORT_FIELDS.items():
        out[key] = _TRI_NAME.get((o["transports"].get(kind) or {}).get("enabled"), "auto")
    out["xiaomihub_host"] = str(o["xiaomihub"].get("host") or "")
    out["xiaomihub_port"] = int(o["xiaomihub"].get("mqtt_port") or 0)
    for k in ("poll_interval", "cloud_region", "ble_local_radio", "hide_non_standard", "log_level"):
        out[k] = o[k]
    aq = o.get("aqara") if isinstance(o.get("aqara"), dict) else {}
    out["aqara_enabled"] = _TRI_NAME.get(aq.get("enabled"), "auto")
    out["aqara_hosts"] = ", ".join(h for h in aq.get("hosts") or () if isinstance(h, str))
    out["aqara_lan_password"] = MASK if aq.get("lan_password") else ""
    router = o.get("router") if isinstance(o.get("router"), dict) else {}
    for key, (name, typ, dflt, lo, hi) in ROUTER_FIELDS.items():
        v = router.get(name, dflt)
        try:
            out[key] = _typed(v, typ, lo, hi, key)
        except SettingsError:
            out[key] = dflt                 # a bad stored value shows (and runs) as the default
    out["ble_bindkeys"] = {mac: MASK for mac in (o.get("ble_bindkeys") or {})}
    return out


# ------------------------------------------------------------------ validation

def host_ok(h: str) -> bool:
    if not h:
        return True
    try:
        ipaddress.ip_address(h)
        return True
    except ValueError:
        return bool(_HOSTNAME.match(h))


def _int(v: Any, lo: int, hi: int, what: str) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise SettingsError(f"{what} must be a whole number {lo}..{hi}")
    return v


def _float(v: Any, lo: float, hi: float, what: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
        raise SettingsError(f"{what} must be a number {lo:g}..{hi:g}")
    return float(v)


def _typed(v: Any, typ: str, lo: float | None, hi: float | None, what: str) -> Any:
    if typ == "bool":
        return _bool(v, what)
    if typ == "int":
        return _int(v, int(lo or 0), int(hi or 0), what)
    return _float(v, float(lo or 0), float(hi or 0), what)


def router_overrides(stored: dict[str, Any] | None) -> dict[str, Any]:
    """Valid ``RouterConfig`` overrides from the stored options (what the stack gets)."""
    raw = merged_options(stored).get("router")
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {}
    for key, (name, typ, _d, lo, hi) in ROUTER_FIELDS.items():
        if name in raw:
            try:
                out[name] = _typed(raw[name], typ, lo, hi, key)
            except SettingsError:
                continue
    return out


def _bool(v: Any, what: str) -> bool:
    if not isinstance(v, bool):
        raise SettingsError(f"{what} must be true or false")
    return v


def _tri(v: Any, what: str) -> bool | None:
    if v is None or isinstance(v, bool):
        return v
    if isinstance(v, str) and v in _TRI_VALUE:
        return _TRI_VALUE[v]
    raise SettingsError(f"{what} must be auto, on or off")


def _hosts(v: Any, what: str) -> list[str]:
    if isinstance(v, str):
        items = [x.strip() for x in v.replace(" ", ",").split(",")]
    elif isinstance(v, list):
        items = [x.strip() if isinstance(x, str) else None for x in v]
    elif v is None:
        items = []
    else:
        raise SettingsError(f"{what} must be a list of hosts")
    out: list[str] = []
    for h in items:
        if h == "":
            continue
        if h is None or not host_ok(h):
            raise SettingsError(f"invalid host in {what}")
        if h not in out:
            out.append(h)
    if len(out) > MAX_AQARA_HOSTS:
        raise SettingsError(f"at most {MAX_AQARA_HOSTS} hosts")
    return out


def norm_mac(mac: Any) -> str:
    if not isinstance(mac, str) or not _MAC.match(mac):
        raise SettingsError("invalid MAC address")
    m = mac.replace("-", "").replace(":", "").upper()
    return ":".join(m[i:i + 2] for i in range(0, 12, 2))


def _bindkeys(v: Any, old: dict[str, str]) -> dict[str, str]:
    if not isinstance(v, dict) or len(v) > MAX_BINDKEYS:
        raise SettingsError("ble_bindkeys must be an object of MAC -> key")
    old_n = {norm_mac(k): val for k, val in (old or {}).items() if isinstance(k, str) and _MAC.match(k)}
    keys: dict[str, str] = {}
    for mac, key in v.items():
        m = norm_mac(mac)
        if key == MASK:
            if m not in old_n:
                raise SettingsError("unknown BLE key")
            keys[m] = old_n[m]
        elif key in (None, ""):
            continue                      # removes the key
        elif isinstance(key, str) and _HEX32.match(key):
            keys[m] = key.lower()
        else:
            raise SettingsError("a BLE key is 32 hex digits")
    return keys


def apply_flat(new: Any, stored: dict[str, Any] | None) -> dict[str, Any]:
    """Validate a partial flat form and return the full new stored options."""
    if not isinstance(new, dict):
        raise SettingsError("options must be an object")
    out = merged_options(stored)
    for k, v in new.items():
        if k not in ACCEPTED_KEYS:
            raise SettingsError(f"unknown setting {k}")
        if k in TRANSPORT_FIELDS:
            out["transports"].setdefault(TRANSPORT_FIELDS[k], {})["enabled"] = _tri(v, k)
        elif k == "xiaomihub_host":
            host = str(v or "").strip() if isinstance(v, (str, type(None))) else None
            if host is None or not host_ok(host):
                raise SettingsError("invalid xiaomihub host")
            out["xiaomihub"]["host"] = host
        elif k == "xiaomihub_port":
            out["xiaomihub"]["mqtt_port"] = _int(v, 0, 65535, k)
        elif k == "poll_interval":
            out[k] = _int(v, 0, 3600, k)
        elif k == "cloud_region":
            if v not in CLOUD_REGIONS:
                raise SettingsError("invalid region")
            out[k] = v
        elif k in ("ble_local_radio", "hide_non_standard"):
            out[k] = _bool(v, k)
        elif k == "log_level":
            if v not in LOG_LEVELS:
                raise SettingsError("invalid log level")
            out[k] = v
        elif k in ("aqara_enabled", "aqara_hosts", "aqara_lan_password"):
            aq = out["aqara"] = dict(out.get("aqara") if isinstance(out.get("aqara"), dict) else {})
            if k == "aqara_enabled":
                aq["enabled"] = _tri(v, k)
            elif k == "aqara_hosts":
                aq["hosts"] = _hosts(v, k)
            elif v != MASK:                 # the mask keeps the stored key
                if not isinstance(v, (str, type(None))) or len(v or "") > MAX_AQARA_PASSWORD:
                    raise SettingsError("invalid Aqara LAN key")
                aq["lan_password"] = (v or "").strip()
        elif k in ROUTER_FIELDS:
            name, typ, dflt, lo, hi = ROUTER_FIELDS[k]
            router = out["router"] = dict(out.get("router") if isinstance(out.get("router"), dict) else {})
            val = _typed(v, typ, lo, hi, k)
            if val == dflt:
                router.pop(name, None)
            else:
                router[name] = val
        elif k == "ble_bindkeys":
            out[k] = _bindkeys(v, merged_options(stored).get("ble_bindkeys") or {})
    # keep only known transport kinds
    out["transports"] = {kind: {"enabled": (out["transports"].get(kind) or {}).get("enabled")}
                         for kind in TRANSPORT_KINDS}
    return out
