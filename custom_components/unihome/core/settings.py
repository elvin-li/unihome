"""Panel settings: a flat, typed view (``schema`` + ``options``) over the stored entry options.

The entry keeps the nested layout of :data:`const.DEFAULT_OPTIONS` (what the stack adapter
reads). The panel edits a flat form built from :data:`SCHEMA` (``docs/ui.md``, "Settings and
logs"). :func:`flat_options` and :func:`apply_flat` translate between the two, and every value
is validated here, server side, before it is stored.

Secrets: manual BLE keys live in ``ble_bindkeys = {MAC: hex}``. They are only ever returned
masked (``"***"``); sending the mask back keeps the stored key.
"""
from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable, Mapping
from typing import Any

from ..const import (
    CLOUD_REGIONS,
    DEFAULT_OPTIONS,
    LOG_LEVELS,
    PANEL_HIDEABLE_TABS,
    TRANSPORT_KINDS,
    fast_copy,
    hidden_tabs_from_options,
    merged_options,
)
from .redact import MASK
_HOSTNAME = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9]([A-Za-z0-9-]{0,62})(\.[A-Za-z0-9]([A-Za-z0-9-]{0,62}))*\.?$")
_MAC = re.compile(r"^[0-9A-Fa-f]{2}([:-]?[0-9A-Fa-f]{2}){5}$")
_HEX32 = re.compile(r"^[0-9A-Fa-f]{32}$")
MAX_BINDKEYS = 512

_TRI_VALUE = {"auto": None, "on": True, "off": False}
_TRI_NAME = {None: "auto", True: "on", False: "off"}


class SettingsError(ValueError):
    pass


def _l(zh: str, en: str) -> dict[str, str]:
    return {"zh": zh, "en": en}


def _all(base: dict[str, str], ident: str, other_langs: dict[str, dict[str, str]]) -> dict[str, str]:
    """Merge zh and en labels from the field with the other eleven languages from ``settings_labels``."""
    out = dict(base)
    for lang, texts in other_langs.items():
        if ident in texts:                 # new sections degrade to zh/en until translated
            out[lang] = texts[ident]
    return out


_SCHEMA_CACHE: list[dict[str, Any]] | None = None

ZH_PORT, ZH_GW = 0, 0             # 0 = protocol default (UDP 43708 / TCP 9999), gw 0 on B17
ZH_TRANSPORTS = ("udp", "tcp")

SECRET_KEYS = ("ble_bindkeys",)
MAX_AI_KEY = 256
# flat key -> options["ai"] field
AI_FIELDS = {"ai_enabled": "enabled", "ai_base_url": "base_url", "ai_api_key": "api_key",
             "ai_model": "model", "ai_actions_enabled": "actions_enabled",
             "ai_steward": "steward", "ai_steward_interval": "steward_interval_s",
             "ai_protocol": "protocol", "ai_temperature": "temperature",
             "ai_max_tokens": "max_tokens", "ai_history_turns": "history_turns",
             "ai_strip_emoji": "strip_emoji"}
MAX_AQARA_HOSTS = 16
# flat key -> options["zhonghong"] field
ZH_FIELDS = {"zhonghong_enabled": "enabled", "zhonghong_host": "host",
             "zhonghong_transport": "transport", "zhonghong_port": "port",
             "zhonghong_gateway_addr": "gateway_addr"}
PANEL_TAB_FIELDS: dict[str, str] = {
    "hide_energy_tab": "energy",
    "hide_ecosystems_tab": "ecosystems",
    "hide_migrate_tab": "migrate",
    "hide_ai_tab": "ai",
}
MAX_AQARA_PASSWORD = 64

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


_SCHEMA_KEYS_CACHE: frozenset[str] = frozenset({
    *TRANSPORT_FIELDS,
    "xiaomihub_host",
    "xiaomihub_port",
    "aqara_enabled",
    "aqara_hosts",
    "aqara_lan_password",
    "poll_interval",
    "poll_only_if_no_local",
    "cloud_region",
    "ble_local_radio",
    "ble_auto_discover_join",
    "auto_assign_ble_mesh_room",
    "ble_mesh_reset_self_heal",
    *ROUTER_FIELDS,
    "hide_non_standard",
    "auto_enable_switch_flex_mode",
    "log_level",
    *PANEL_TAB_FIELDS,
    *AI_FIELDS,
    *ZH_FIELDS,
})
_ACCEPTED_KEYS_CACHE: frozenset[str] = _SCHEMA_KEYS_CACHE | frozenset(SECRET_KEYS)


def _build_schema() -> list[dict[str, Any]]:
    global _SCHEMA_CACHE
    if _SCHEMA_CACHE is not None:
        return _SCHEMA_CACHE
    from unihome.ai.presets import AI_PROTOCOLS

    from .settings_labels import TEXTS as _OTHER_LANGS

    sections = {
        "hubs": _all(_l("本地中枢", "Local hubs"), "section.hubs", _OTHER_LANGS),
        "paths": _all(_l("连接方式", "Connection paths"), "section.paths", _OTHER_LANGS),
        "cloud": _all(_l("小米云", "Xiaomi cloud"), "section.cloud", _OTHER_LANGS),
        "ble": _all(_l("蓝牙", "Bluetooth"), "section.ble", _OTHER_LANGS),
        "routing": _all(_l("路由", "Routing"), "section.routing", _OTHER_LANGS),
        "entities": _all(_l("实体", "Entities"), "section.entities", _OTHER_LANGS),
        "general": _all(_l("常规", "General"), "section.general", _OTHER_LANGS),
        "panel": _all(_l("界面导航", "Panel navigation"), "section.panel", _OTHER_LANGS),
        "ai": _all(_l("AI 控制", "AI control"), "section.ai", _OTHER_LANGS),
        "zhonghong": _all(_l("中弘/中宏中央空调网关", "ZhongHong AC gateway"), "section.zhonghong", _OTHER_LANGS),
    }
    zh_transport_opts = [
        {"value": "udp", "label": _all(_l("UDP 直连 (43708, 推荐)", "UDP direct (43708, recommended)"), "opt.udp", _OTHER_LANGS)},
        {"value": "tcp", "label": _all(_l("TCP 长连接 (9999)", "TCP persistent (9999)"), "opt.tcp", _OTHER_LANGS)},
    ]
    tri_opts = [
        {"value": "auto", "label": _all(_l("自动", "Auto"), "opt.auto", _OTHER_LANGS)},
        {"value": "on", "label": _all(_l("开启", "On"), "opt.on", _OTHER_LANGS)},
        {"value": "off", "label": _all(_l("关闭", "Off"), "opt.off", _OTHER_LANGS)},
    ]

    def _field(key: str, type_: str, default: Any, section: str, label: dict[str, str],
               help_: dict[str, str] | None = None, **kw: Any) -> dict[str, Any]:
        f = {"key": key, "type": type_, "default": default, "section": section,
             "section_label": sections[section], "label": _all(label, key, _OTHER_LANGS)}
        if help_:
            f["help"] = _all(help_, key + ".help", _OTHER_LANGS)
        f.update(kw)
        return f

    built = [
        *(_field(k, "select", "auto", sec, lab, _l("自动:找到时开启", "Auto: on when found"), options=tri_opts)
          for k, (lab, sec) in _TRANSPORT_LABELS.items() if sec == "hubs"),
        _field("xiaomihub_host", "str", "", "hubs", _l("xiaomihub 地址", "xiaomihub host"),
               _l("留空则自动查找", "Empty = find it automatically"), placeholder="10.0.0.5"),
        _field("xiaomihub_port", "int", 0, "hubs", _l("xiaomihub 端口", "xiaomihub port"),
               _l("0 = 默认(优先 UDS/Link)", "0 = default (UDS/Link first)"), min=0, max=65535),
        _field("aqara_enabled", "select", "auto", "hubs", _l("Aqara 网关", "Aqara hubs"),
               _l("自动:发现或填写了网关时开启", "Auto: on when a hub is found or entered"), options=tri_opts),
        _field("aqara_hosts", "str", "", "hubs", _l("Aqara 网关地址", "Aqara hub addresses"),
               _l("自动发现之外再加的网关,逗号分隔", "Hubs to add besides the ones found, comma separated"),
               placeholder="10.0.0.6, 10.0.0.7"),
        _field("aqara_lan_password", "str", "", "hubs", _l("Aqara 局域网密钥", "Aqara LAN key"),
               _l("米家/Aqara App 里的局域网通信密码;留空则只读",
                  "The LAN protocol password from the app; empty = read only"), secret=True),
        *(_field(k, "select", "auto", sec, lab, options=tri_opts)
          for k, (lab, sec) in _TRANSPORT_LABELS.items() if sec != "hubs"),
        _field("poll_interval", "int", 60, "paths", _l("轮询间隔(秒)", "Poll interval (s)"),
               _l("只轮询没有推送的设备;0 = 关闭", "Only devices without push; 0 = off"), min=0, max=3600),
        _field("poll_only_if_no_local", "bool", False, "paths",
               _l("仅在无本地连接时轮询", "Poll only when no local path"),
               _l("有本地通道可达的设备不再定时轮询,仅轮询纯云端无推送设备",
                  "Skip scheduled polling for locally reachable devices; poll cloud-only non-push devices")),
        _field("cloud_region", "select", "cn", "cloud", _l("云端区域", "Cloud region"),
               options=list(CLOUD_REGIONS)),
        _field("ble_local_radio", "bool", False, "ble", _l("使用本机蓝牙", "Use this host's Bluetooth"),
               _l("用 Home Assistant 主机的蓝牙适配器扫描", "Scan with the Home Assistant host's adapter")),
        _field("ble_auto_discover_join", "bool", True, "ble",
               _l("新蓝牙/Mesh 设备自动发现并加入", "Auto-discover and join new BLE/Mesh devices"),
               _l("检测到附近新蓝牙或 Mesh 广播时自动同步米家账户新设备与密钥、接入免密蓝牙传感器并注册到家庭",
                  "Automatically sync newly paired Xiaomi account devices and keys, adopt unencrypted Bluetooth sensors, and register them when new broadcasts appear")),
        _field("auto_assign_ble_mesh_room", "bool", True, "ble",
               _l("新增蓝牙/Mesh 设备自动就近分配房间", "Auto-assign nearest room for new BLE/Mesh devices"),
               _l("根据信号最强的蓝牙代理、网关与附近设备自动匹配米家账户及 Home Assistant 房间（仅对未分配房间的新设备生效）",
                  "Assign unassigned new Bluetooth and Mesh devices to the nearest Xiaomi account and Home Assistant room using proxy, gateway, and nearby-device signal strength")),
        _field("ble_mesh_reset_self_heal", "bool", True, "ble",
               _l("Mesh 通断器重置自动自愈", "Auto-heal reset BLE Mesh switches"),
               _l("检测到已知蓝牙 Mesh 通断器或开关被连续按键误重置后，自动调度就近小米蓝牙 Mesh 网关重新配网加入小米账号，并自动恢复预设名称、所属房间与凌动模式。",
                  "Automatically re-provisions accidentally factory-reset known BLE Mesh switches and relays through the nearest Xiaomi gateway, restoring their name, room, and flex mode.")),
        *(_field(k, typ, dflt, "routing", _ROUTER_LABELS[k][0], _ROUTER_LABELS[k][1],
                 **({} if lo is None else {"min": lo, "max": hi}))
          for k, (_n, typ, dflt, lo, hi) in ROUTER_FIELDS.items()),
        _field("hide_non_standard", "bool", True, "entities", _l("隐藏非标准实体", "Hide non-standard entities"),
               _l("厂商私有属性默认禁用,可在 HA 中手动启用",
                  "Vendor-specific properties start disabled; enable them in HA if needed")),
        _field("auto_enable_switch_flex_mode", "bool", False, "entities",
               _l("通断器开关自动开启灵动模式", "Auto-enable flex mode on switches"),
               _l("开启后自动将所有支持的通断器与墙面开关设为灵动/凌动模式，新接入设备也会自动应用",
                  "Automatically enables flex switch mode on all supported relay and wall switches, including newly added devices")),
        _field("log_level", "select", "warning", "general", _l("日志级别", "Log level"), options=list(LOG_LEVELS)),
        _field("hide_energy_tab", "bool", False, "panel", _l("隐藏「能源」标签页", "Hide Energy tab"),
               _l("不需要国网/南网电费面板时可隐藏;未启用时后台零开销",
                  "Hide the Energy tab when unused (zero background overhead when unconfigured)")),
        _field("hide_ecosystems_tab", "bool", False, "panel", _l("隐藏「生态」标签页", "Hide Ecosystems tab"),
               _l("仅管理米家设备时可隐藏 ESPHome/HomeKit/Matter 等多生态页签",
                  "Hide multi-ecosystem tab for a pure Mi Home view")),
        _field("hide_migrate_tab", "bool", False, "panel", _l("隐藏「迁移」标签页", "Hide Migrate tab"),
               _l("完成切换后可隐藏切换助理页签",
                  "Hide Migration assistant tab once finished")),
        _field("hide_ai_tab", "bool", False, "panel", _l("隐藏「AI」标签页", "Hide AI tab"),
               _l("不使用 AI 控制时可隐藏",
                  "Hide AI control tab when unused")),
        _field("ai_enabled", "bool", False, "ai", _l("开启 AI 控制", "Turn on AI control"),
               _l("AI 请求会把允许 AI 控制的设备名称和状态发送到所配置的 AI 服务。",
                  "AI requests send the names and states of the devices you allowed for AI to the "
                  "configured AI service."), privacy=True),
        _field("ai_base_url", "str", "", "ai", _l("AI 服务地址", "AI service address"),
               _l("OpenAI 兼容接口;留空则只在本机查找(127.0.0.1:8092、:11434、:1234)",
                  "OpenAI-compatible API; empty = look on this computer only (127.0.0.1:8092, "
                  ":11434, :1234)"), placeholder="http://127.0.0.1:8092/v1"),
        _field("ai_api_key", "str", "", "ai", _l("AI 服务密钥", "AI service key"),
               _l("可选;不需要密钥的本机服务留空", "Optional; leave empty for a local service without a key"),
               secret=True),
        _field("ai_model", "str", "", "ai", _l("AI 模型", "AI model"),
               _l("从服务的模型列表中选择;留空 = 列表中的第一个",
                  "Pick from the service's model list; empty = the first one"),
               options_ws="unihome/ai_models"),
        _field("ai_actions_enabled", "bool", True, "ai", _l("允许 AI 执行操作", "Let AI run actions"),
               _l("关闭后 AI、规则和管家都不会再控制任何设备", "Off = AI, rules and the steward control nothing")),
        _field("ai_steward", "bool", False, "ai", _l("AI 管家", "AI steward"),
               _l("定期让 AI 在允许的设备中找出安全的操作并执行,全部记录在审计中",
                  "Now and then AI looks for safe actions on the allowed devices; everything is audited")),
        _field("ai_steward_interval", "int", 900, "ai", _l("AI 管家间隔(秒)", "AI steward interval (s)"),
               _l("至少 300 秒", "At least 300 s"), min=300, max=86400),
        _field("ai_protocol", "select", "auto", "ai", _l("AI 协议", "AI protocol"),
               _l("auto 会根据服务地址自动判断 OpenAI、Anthropic 或 Ollama",
                  "auto chooses OpenAI, Anthropic, or Ollama from the endpoint URL"),
               options=list(AI_PROTOCOLS)),
        _field("ai_temperature", "float", 0.0, "ai", _l("采样温度", "Sampling temperature"),
               _l("控制回复随机性 (0 到 2；0 表示稳定输出)",
                  "Controls reply randomness (0 to 2; 0 gives steady output)"), min=0.0, max=2.0),
        _field("ai_max_tokens", "int", 0, "ai", _l("最大输出 Token 数", "Maximum output tokens"),
               _l("0 表示不限制；最大 32768", "0 = no limit; up to 32768"), min=0, max=32768),
        _field("ai_history_turns", "int", 6, "ai", _l("对话记忆轮数", "Conversation history turns"),
               _l("Assist 保留的最近对话轮数 (0 表示无记忆，最多 20)",
                  "Recent turns kept in memory for Assist (0 = off, max 20)"), min=0, max=20),
        _field("ai_strip_emoji", "bool", False, "ai", _l("移除回复中的 Emoji", "Strip emojis from replies"),
               _l("开启后在回复与语音播报前自动过滤表情符号",
                  "Remove emoji symbols before returning answers or speaking aloud")),
        _field("zhonghong_enabled", "bool", True, "zhonghong",
               _l("启用中弘/中宏中央空调网关", "Use the ZhongHong gateway"),
               _l("填写网关地址后生效;不扫描局域网", "Takes effect once an address is set; the LAN is never scanned")),
        _field("zhonghong_host", "str", "", "zhonghong", _l("网关地址", "Gateway address"),
               _l("手动填写网关 IP;留空 = 关闭", "Type the gateway IP; empty = off"), placeholder="10.0.0.9"),
        _field("zhonghong_transport", "select", "udp", "zhonghong", _l("通信方式", "Transport"),
               _l("B17 等本地固件用 UDP 43708 (<1 ms)", "Use UDP 43708 (<1 ms) on B17 and local firmwares"),
               options=zh_transport_opts),
        _field("zhonghong_port", "int", ZH_PORT, "zhonghong", _l("网关端口", "Gateway port"),
               _l("0 = 协议默认 (UDP 43708 / TCP 9999)", "0 = protocol default (UDP 43708 / TCP 9999)"),
               min=0, max=65535),
        _field("zhonghong_gateway_addr", "int", ZH_GW, "zhonghong", _l("网关编号", "Gateway number"),
               _l("网关地址 (B17 默认 0; UDP 自动识别)", "Gateway address (0 on B17; auto-detected on UDP)"),
               min=0, max=255),
    ]
    _SCHEMA_CACHE = built
    return built


def _accepted_keys() -> frozenset[str]:
    return _ACCEPTED_KEYS_CACHE


def __getattr__(name: str) -> Any:
    if name == "SCHEMA":
        return _build_schema()
    if name == "SCHEMA_KEYS":
        return _SCHEMA_KEYS_CACHE
    if name == "ACCEPTED_KEYS":
        return _ACCEPTED_KEYS_CACHE
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | {"SCHEMA", "SCHEMA_KEYS", "ACCEPTED_KEYS"})


def _ai_protocols() -> tuple[str, ...]:
    from unihome.ai.presets import AI_PROTOCOLS

    return AI_PROTOCOLS


def schema(*, keys: Iterable[str] | None = None, copy: bool = True) -> list[dict[str, Any]]:
    built = _build_schema()
    if keys is None:
        return fast_copy(built) if copy else list(built)
    wanted = keys if isinstance(keys, (set, frozenset)) else frozenset(keys)
    rows = [f for f in built if f["key"] in wanted]
    return fast_copy(rows) if copy else rows


def compact_stored_options(full: Mapping[str, Any], prev: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Drop keys from *full* that were absent from *prev* and match ``DEFAULT_OPTIONS``."""
    prev_map: Mapping[str, Any] = prev if isinstance(prev, Mapping) else {}
    out: dict[str, Any] = {}
    for k, v in full.items():
        if k not in prev_map and k in DEFAULT_OPTIONS and v == DEFAULT_OPTIONS[k]:
            continue
        out[k] = v
    return out


def clear_schema_cache() -> None:
    """Drop cached settings schema and materialized label translations."""
    global _SCHEMA_CACHE
    _SCHEMA_CACHE = None
    from .settings_labels import clear_texts_cache

    clear_texts_cache()


_SCALAR_FLAT_KEYS = (
    "poll_interval",
    "poll_only_if_no_local",
    "cloud_region",
    "ble_local_radio",
    "ble_auto_discover_join",
    "ble_mesh_reset_self_heal",
    "hide_non_standard",
    "auto_enable_switch_flex_mode",
    "auto_assign_ble_mesh_room",
    "log_level",
)
_AQARA_FLAT_KEYS = frozenset({"aqara_enabled", "aqara_hosts", "aqara_lan_password"})
_ZH_FLAT_KEYS = frozenset(ZH_FIELDS)
_AI_FLAT_KEYS = frozenset(AI_FIELDS)


def flat_options(
    stored: dict[str, Any] | None,
    *,
    keys: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Stored entry options -> the panel's flat form, secrets masked."""
    wanted = (keys if isinstance(keys, (set, frozenset)) else frozenset(keys)) if keys is not None else None
    o = merged_options(stored)
    out: dict[str, Any] = {}
    if wanted is None or not wanted.isdisjoint(TRANSPORT_FIELDS):
        for key, kind in TRANSPORT_FIELDS.items():
            if wanted is None or key in wanted:
                out[key] = _TRI_NAME.get((o["transports"].get(kind) or {}).get("enabled"), "auto")
    if wanted is None or "xiaomihub_host" in wanted:
        out["xiaomihub_host"] = str(o["xiaomihub"].get("host") or "")
    if wanted is None or "xiaomihub_port" in wanted:
        out["xiaomihub_port"] = int(o["xiaomihub"].get("mqtt_port") or 0)
    for k in _SCALAR_FLAT_KEYS:
        if wanted is None or k in wanted:
            out[k] = o[k]
    if wanted is None or not wanted.isdisjoint(_AQARA_FLAT_KEYS):
        aq = o.get("aqara") if isinstance(o.get("aqara"), dict) else {}
        if wanted is None or "aqara_enabled" in wanted:
            out["aqara_enabled"] = _TRI_NAME.get(aq.get("enabled"), "auto")
        if wanted is None or "aqara_hosts" in wanted:
            out["aqara_hosts"] = ", ".join(h for h in aq.get("hosts") or () if isinstance(h, str))
        if wanted is None or "aqara_lan_password" in wanted:
            out["aqara_lan_password"] = MASK if aq.get("lan_password") else ""
    if wanted is None or not wanted.isdisjoint(ROUTER_FIELDS):
        router = o.get("router") if isinstance(o.get("router"), dict) else {}
        for key, (name, typ, dflt, lo, hi) in ROUTER_FIELDS.items():
            if wanted is not None and key not in wanted:
                continue
            v = router.get(name, dflt)
            try:
                out[key] = _typed(v, typ, lo, hi, key)
            except SettingsError:
                out[key] = dflt             # a bad stored value shows (and runs) as the default
    if wanted is None or "ble_bindkeys" in wanted:
        out["ble_bindkeys"] = dict.fromkeys(o.get("ble_bindkeys") or {}, MASK)
    if wanted is None or not wanted.isdisjoint(_AI_FLAT_KEYS):
        ai = o.get("ai") if isinstance(o.get("ai"), dict) else {}
        out["ai_enabled"] = bool(ai.get("enabled"))
        out["ai_base_url"] = str(ai.get("base_url") or "")
        out["ai_api_key"] = MASK if ai.get("api_key") else ""
        out["ai_model"] = str(ai.get("model") or "")
        out["ai_actions_enabled"] = bool(ai.get("actions_enabled", True))
        out["ai_steward"] = bool(ai.get("steward"))
        try:
            out["ai_steward_interval"] = _int(ai.get("steward_interval_s", 900), 300, 86400, "")
        except SettingsError:
            out["ai_steward_interval"] = 900
        proto = str(ai.get("protocol") or "auto").strip().lower()
        out["ai_protocol"] = proto if proto in _ai_protocols() else "auto"
        try:
            out["ai_temperature"] = _float(ai.get("temperature", 0.0), 0.0, 2.0, "")
        except SettingsError:
            out["ai_temperature"] = 0.0
        try:
            out["ai_max_tokens"] = _int(ai.get("max_tokens", 0), 0, 32768, "")
        except SettingsError:
            out["ai_max_tokens"] = 0
        try:
            out["ai_history_turns"] = _int(ai.get("history_turns", 6), 0, 20, "")
        except SettingsError:
            out["ai_history_turns"] = 6
        out["ai_strip_emoji"] = bool(ai.get("strip_emoji", False))
        if wanted is not None:
            for k in list(out):
                if k not in wanted:
                    del out[k]
    if wanted is None or not wanted.isdisjoint(_ZH_FLAT_KEYS):
        zh = o.get("zhonghong") if isinstance(o.get("zhonghong"), dict) else {}
        if wanted is None or "zhonghong_enabled" in wanted:
            out["zhonghong_enabled"] = zh.get("enabled") is not False
        if wanted is None or "zhonghong_host" in wanted:
            out["zhonghong_host"] = str(zh.get("host") or "")
        if wanted is None or "zhonghong_transport" in wanted:
            tr = zh.get("transport")
            out["zhonghong_transport"] = tr if tr in ZH_TRANSPORTS else "udp"
        for key, name, dflt, lo, hi in (("zhonghong_port", "port", ZH_PORT, 0, 65535),
                                        ("zhonghong_gateway_addr", "gateway_addr", ZH_GW, 0, 255)):
            if wanted is not None and key not in wanted:
                continue
            try:
                out[key] = _int(zh.get(name, dflt), lo, hi, key)
            except SettingsError:
                out[key] = dflt
    if wanted is None or not wanted.isdisjoint(PANEL_TAB_FIELDS):
        hidden_tabs = set(hidden_tabs_from_options(o))
        for key, tab in PANEL_TAB_FIELDS.items():
            if wanted is None or key in wanted:
                out[key] = tab in hidden_tabs
    return out


def _ai_value(k: str, v: Any) -> Any:
    if k in ("ai_enabled", "ai_actions_enabled", "ai_steward", "ai_strip_emoji"):
        return _bool(v, k)
    if k == "ai_steward_interval":
        return _int(v, 300, 86400, k)
    if k == "ai_protocol":
        protos = _ai_protocols()
        if not isinstance(v, str) or v.strip().lower() not in protos:
            raise SettingsError(f"ai_protocol must be one of {list(protos)}")
        return v.strip().lower()
    if k == "ai_temperature":
        return _float(v, 0.0, 2.0, k)
    if k == "ai_max_tokens":
        return _int(v, 0, 32768, k)
    if k == "ai_history_turns":
        return _int(v, 0, 20, k)
    if k == "ai_base_url":
        if v in (None, ""):
            return ""
        from unihome.ai.client import AiConfigError, normalize_base_url

        try:
            return normalize_base_url(v)
        except AiConfigError as e:
            raise SettingsError(str(e)) from None
    if k == "ai_model":
        if not isinstance(v, (str, type(None))) or len(v or "") > 128 or any(
                c.isspace() or ord(c) < 32 for c in (v or "").strip()):
            raise SettingsError("invalid AI model name")
        return (v or "").strip()
    if k == "ai_api_key":
        if not isinstance(v, (str, type(None))) or len(v or "") > MAX_AI_KEY or any(
                ord(c) < 32 for c in (v or "")):
            raise SettingsError("invalid AI key")
        return (v or "").strip()
    raise SettingsError(f"unknown setting {k}")  # pragma: no cover - AI_FIELDS only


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


def router_overrides(stored: Mapping[str, Any] | None) -> dict[str, Any]:
    """Valid ``RouterConfig`` overrides from the stored options (what the stack gets)."""
    raw = (stored or {}).get("router")
    if not isinstance(raw, Mapping):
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


def _format_mac(mac: str) -> str:
    m = mac.replace("-", "").replace(":", "").upper()
    return ":".join(m[i:i + 2] for i in range(0, 12, 2))


def norm_mac(mac: Any) -> str:
    if not isinstance(mac, str) or not _MAC.match(mac):
        raise SettingsError("invalid MAC address")
    return _format_mac(mac)


def _bindkeys(v: Any, old: dict[str, str]) -> dict[str, str]:
    if not isinstance(v, dict) or len(v) > MAX_BINDKEYS:
        raise SettingsError("ble_bindkeys must be an object of MAC -> key")
    old_n: dict[str, str] | None = None
    keys: dict[str, str] = {}
    for mac, key in v.items():
        m = norm_mac(mac)
        if key == MASK:
            if old_n is None:
                old_n = {
                    _format_mac(k): val
                    for k, val in (old or {}).items()
                    if isinstance(k, str) and _MAC.match(k)
                }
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
    orig_bindkeys = dict(out.get("ble_bindkeys") or {}) if "ble_bindkeys" in new else {}
    accepted = _accepted_keys()
    for k, v in new.items():
        if k not in accepted:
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
        elif k in (
            "poll_only_if_no_local",
            "ble_local_radio",
            "ble_auto_discover_join",
            "ble_mesh_reset_self_heal",
            "hide_non_standard",
            "auto_enable_switch_flex_mode",
            "auto_assign_ble_mesh_room",
        ):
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
            out[k] = _bindkeys(v, orig_bindkeys)
        elif k in ZH_FIELDS:
            zh = out["zhonghong"] = dict(out.get("zhonghong") if isinstance(out.get("zhonghong"), dict) else {})
            if k == "zhonghong_enabled":
                zh["enabled"] = _bool(v, k)
            elif k == "zhonghong_host":
                host = str(v or "").strip() if isinstance(v, (str, type(None))) else None
                if host is None or not host_ok(host):
                    raise SettingsError("invalid ZhongHong gateway address")
                zh["host"] = host
            elif k == "zhonghong_transport":
                if not isinstance(v, str) or v not in ZH_TRANSPORTS:
                    raise SettingsError("zhonghong_transport must be udp or tcp")
                zh["transport"] = v
            elif k == "zhonghong_port":
                zh["port"] = _int(v, 0, 65535, k)
            else:
                zh["gateway_addr"] = _int(v, 0, 255, k)
        elif k in AI_FIELDS:
            ai = out["ai"] = dict(out.get("ai") if isinstance(out.get("ai"), dict) else {})
            if k == "ai_api_key" and v == MASK:
                continue                    # the mask keeps the stored key
            ai[AI_FIELDS[k]] = _ai_value(k, v)
        elif k in PANEL_TAB_FIELDS:
            tab = PANEL_TAB_FIELDS[k]
            hidden = set(hidden_tabs_from_options(out))
            if _bool(v, k):
                hidden.add(tab)
            else:
                hidden.discard(tab)
            out["panel"] = {"hidden_tabs": [t for t in PANEL_HIDEABLE_TABS if t in hidden]}
    # keep only known transport kinds
    out["transports"] = {kind: {"enabled": (out["transports"].get(kind) or {}).get("enabled")}
                         for kind in TRANSPORT_KINDS}
    return out


__all__ = [
    "AI_FIELDS",
    "MAX_AI_KEY",
    "MAX_AQARA_HOSTS",
    "MAX_AQARA_PASSWORD",
    "MAX_BINDKEYS",
    "PANEL_TAB_FIELDS",
    "ROUTER_FIELDS",
    "SECRET_KEYS",
    "SettingsError",
    "TRANSPORT_FIELDS",
    "ZH_FIELDS",
    "ZH_GW",
    "ZH_PORT",
    "ZH_TRANSPORTS",
    "apply_flat",
    "clear_schema_cache",
    "compact_stored_options",
    "flat_options",
    "host_ok",
    "norm_mac",
    "router_overrides",
    "schema",
]
