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
    *(_field(k, "select", "auto", sec, lab, options=_TRI_OPTS)
      for k, (lab, sec) in _TRANSPORT_LABELS.items() if sec != "hubs"),
    _field("poll_interval", "int", 60, "paths", _l("轮询间隔(秒)", "Poll interval (s)"),
           _l("只轮询没有推送的设备;0 = 关闭", "Only devices without push; 0 = off"), min=0, max=3600),
    _field("cloud_region", "select", "cn", "cloud", _l("云端区域", "Cloud region"),
           options=list(CLOUD_REGIONS)),
    _field("ble_local_radio", "bool", False, "ble", _l("使用本机蓝牙", "Use this host's Bluetooth"),
           _l("用 Home Assistant 主机的蓝牙适配器扫描", "Scan with the Home Assistant host's adapter")),
    _field("hide_non_standard", "bool", True, "entities", _l("隐藏非标准实体", "Hide non-standard entities"),
           _l("厂商私有属性默认禁用,可在 HA 中手动启用",
              "Vendor-specific properties start disabled; enable them in HA if needed")),
    _field("log_level", "select", "info", "general", _l("日志级别", "Log level"), options=list(LOG_LEVELS)),
]
SCHEMA_KEYS = frozenset(f["key"] for f in SCHEMA)
SECRET_KEYS = ("ble_bindkeys",)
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
        elif k == "ble_bindkeys":
            out[k] = _bindkeys(v, merged_options(stored).get("ble_bindkeys") or {})
    # keep only known transport kinds
    out["transports"] = {kind: {"enabled": (out["transports"].get(kind) or {}).get("enabled")}
                         for kind in TRANSPORT_KINDS}
    return out
