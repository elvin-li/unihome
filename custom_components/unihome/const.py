"""Constants for the UniHome Home Assistant integration."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ._bootstrap import ensure_core_importable

ensure_core_importable()

# one region list for the login form, the settings check and the cloud client (data only)
try:
    from unihome.core.codes import CLOUD_REGIONS
except ImportError:
    CLOUD_REGIONS = ("cn", "de", "sg", "us", "ru", "i2")

DOMAIN = "unihome"
DATA_YAML_OPTIONS = "yaml_options"
AI_DIRECT_LABEL = "ai_direct"

DEFAULT_AI_CATALOG_BUDGETS: dict[str, Any] = {
    "catalog_max_devices": 60,
    "catalog_max_chars": 24000,
    "catalog_max_chars_per_device": 0,
    "catalog_max_props_per_device": 16,
    "catalog_sensors_first": False,
    "plan_max_actions": 64,
}

DEFAULT_FEATURES: dict[str, bool] = {
    "primary_labels": False,
    "fridge_card": False,
    "ai_direct_label": False,
    "feature_settings_as_config": False,
}

YAML_AI_INT_BOUNDS: dict[str, tuple[int, int]] = {
    "catalog_max_devices": (1, 500),
    "catalog_max_chars": (256, 1_000_000),
    "catalog_max_chars_per_device": (0, 64_000),
    "catalog_max_props_per_device": (1, 128),
    "plan_max_actions": (1, 500),
}

CONF_MODE = "mode"
MODE_CLOUD = "cloud"
MODE_LOCAL = "local"

PANEL_URL_PATH = "unihome"
PANEL_ELEMENT = "unihome-panel"
PANEL_STATIC_URL = "/unihome_static"
PANEL_ICON = "mdi:home-automation"   # docs/ui.md
PANEL_TITLE = "UniHome"
PANEL_HIDEABLE_TABS: tuple[str, ...] = ("energy", "ecosystems", "migrate", "ai")
MESH_GATEWAY_MODEL_TOKENS: tuple[str, ...] = (
    ".router.",
    "router.rd08",
    "router.be",
    ".gateway.",
    ".wifispeaker.",
    ".soundbox.",
    "xiaomi.hub.",
)

SERVICE_SEND_COMMAND = "send_command"
SERVICE_CALL_ACTION = "call_action"
SERVICE_SET_PROPERTY = "set_property"
SERVICE_GET_PROPERTY = "get_property"
SERVICE_REQUEST_API = "request_api"
SERVICE_GET_TOKEN = "get_token"
SERVICE_GET_BINDKEY = "get_bindkey"
SERVICE_RENEW_DEVICES = "renew_devices"
SERVICE_REFRESH_SPEC = "refresh_spec"
SERVICE_INTELLIGENT_SPEAKER = "intelligent_speaker"
SERVICE_XIAOAI_SPEAK = "xiaoai_speak"
SERVICE_GATEWAY_CONTROL = "gateway_control"
SERVICE_MIGRATE_TAKEOVER = "migrate_takeover"
SERVICE_MIGRATE_RESTORE = "migrate_restore"
SERVICE_AI_COMMAND = "ai_command"
SERVICE_OPTIMIZE_MEMORY = "optimize_memory"
SERVICES = (SERVICE_SEND_COMMAND, SERVICE_CALL_ACTION, SERVICE_SET_PROPERTY,
            SERVICE_GET_PROPERTY, SERVICE_REQUEST_API, SERVICE_GET_TOKEN, SERVICE_GET_BINDKEY,
            SERVICE_RENEW_DEVICES, SERVICE_REFRESH_SPEC, SERVICE_INTELLIGENT_SPEAKER,
            SERVICE_XIAOAI_SPEAK, SERVICE_GATEWAY_CONTROL, SERVICE_MIGRATE_TAKEOVER,
            SERVICE_MIGRATE_RESTORE, SERVICE_AI_COMMAND, SERVICE_OPTIMIZE_MEMORY)

# request_api: only these Xiaomi cloud API paths (exact) or prefixes (ending in "/")
CLOUD_API_ALLOW: tuple[str, ...] = (
    "/home/device_list",
    "/home/device_list_page",
    "/v2/home/device_list_page",
    "/homeroom/gethome",
    "/v2/homeroom/gethome",
    "/v2/homeroom/gethome_merged",
    "/home/profile",
    "/miotspec/prop/get",
    "/miotspec/prop/set",
    "/miotspec/action",
    "/user/get_user_device_data",
    "/v2/user/get_user_device_data",
    "/scene/list",
    "/appgateway/miot/appsceneservice/AppSceneService/GetSceneList",
    "/appgateway/miot/appsceneservice/AppSceneService/RunScene",
    "/home/rpc/",
)

# gwroot lane: real root runs need this exact word typed by the user
ROOT_CONFIRM_WORD = "I-UNDERSTAND"

PLATFORMS: tuple[str, ...] = (
    "switch",
    "light",
    "sensor",
    "binary_sensor",
    "climate",
    "fan",
    "cover",
    "number",
    "select",
    "button",
    "lock",
    "vacuum",
    "humidifier",
    "event",
    "media_player",
    "water_heater",
    "text",
    "time",
    "notify",
    "alarm_control_panel",
    "device_tracker",
    "scene",
    "remote",
    "update",
    "camera",
    "image",
    "siren",
    "valve",
)
# Forwarded only while AI features are turned on (zero extra entities otherwise).
AI_PLATFORM = "conversation"
AI_STT_PLATFORM = "stt"
AI_TTS_PLATFORM = "tts"
AI_TASK_PLATFORM = "ai_task"

TRANSPORT_KINDS: tuple[str, ...] = (
    "xiaomihub",
    "gateway_root",
    "central_mips",
    "miio_lan",
    "cloud_mqtt",
    "cloud_http",
)

LOG_LEVELS: tuple[str, ...] = ("debug", "info", "warning", "error")

# Every setting has a default. Stored in ConfigEntry.options, edited only in the panel.
DEFAULT_OPTIONS: dict[str, Any] = {
    # enabled: None = auto (turns on when its source is found), True/False = forced
    "transports": {k: {"enabled": None} for k in TRANSPORT_KINDS},
    "cloud_region": "cn",
    "poll_interval": 60,
    "poll_only_if_no_local": False,
    "xiaomihub": {"host": "", "mqtt_port": 0},   # empty host / 0 port = auto
    "central_hosts": [],                        # filled by HA zeroconf discovery (browse only)
    "central_pins": {},                         # TOFU leaf-cert pins {hub_key: {ca_pem, sha256, ...}}
    "central_ssh": {                            # optional SSH fast-link to hardware central hub
        "enabled": False,
        "host": "",
        "port": 22,
        "user": "root",
        "key_path": "",
        "password": "",
        "mode": "ssh_tunnel",
        "remote_port": 0,
        "lan_port": 18889,
        "plaintext": True,
    },
    "gateways": [],                             # rooted gateways, filled by the root wizard
    "ble_ssh_proxies": [],                      # SSH coexisting BLE proxy routers (zero-flash PTY tap)
    "ble_local_radio": False,                   # scan with this host's own BLE adapter (bleak)
    "ble_auto_discover_join": True,             # auto-discover new BLE/Mesh broadcasts & join to Xiaomi/HA
    "ble_mesh_reset_self_heal": True,           # auto re-provision accidentally reset BLE Mesh switches & restore state
    "ble_bindkeys": {},                         # MAC -> hex key (secret, never echoed)
    "hide_non_standard": True,                  # vendor-namespace entities start disabled
    "auto_enable_switch_flex_mode": False,      # auto-apply flex switch mode to relay/wall switches
    "auto_assign_ble_mesh_room": True,          # auto-assign room to new roomless BLE/Mesh devices
    "log_level": "warning",
    "pins": {},                                 # did -> router path name (panel "Switch path")
    "device_homes": {},                         # did -> home name override for non-Xiaomi / multi-home devices
    "light_groups": {},                         # gid -> local multi-light/switch group definition
    "ha_entity_cards": {},                      # entity_id -> user-pinned external HA entity card
    # Import filters + home picker, see core/filters.py (edited in the panel only)
    "filters": {},
    # Per-entity display options {unique_id: {...}}, see core/display.py
    "display": {},
    # Link statistics: per-device diagnostic sensors (last seen, path, latency,
    # failed requests, RSSI where known). Off by default: 4-5 extra entities per device.
    "link_stats": False,
    # router tuning, RouterConfig field overrides (panel "Routing"; only non-default values)
    "router": {},
    # Aqara hubs (panel "Local hubs"); detected ones land in aqara_hubs, see ecosystems/aqara.py
    "aqara": {"enabled": None, "hosts": [], "lan_password": ""},
    "aqara_hubs": [],                           # filled by HA zeroconf discovery (browse only)
    "esphome": {"enabled": True, "yaml_dir": "", "idle_ttl_s": 120, "persistent": True, "proxies": []},
    "sgcc": {
        "enabled": False,
        "account": "",
        "password": "",
        "tariff_override": "",
        "daily_budget": 2,
        "fresh_hours": 8,
    },
    "haier": {"enabled": False, "devices": []},
    "gree": {"enabled": False, "devices": []},
    "midea": {"enabled": False, "devices": []},
    "daikin": {"enabled": False, "devices": []},
    "broadlink": {"enabled": False, "devices": []},
    "tuya": {"enabled": False, "devices": []},
    "homeconnect": {"enabled": False, "devices": []},
    "tplink": {"enabled": False, "devices": []},
    "shelly": {"enabled": False, "devices": []},
    "yeelight": {"enabled": False, "devices": []},
    "wiz": {"enabled": False, "devices": []},
    "hue": {"enabled": False, "devices": []},
    "customizes": {},                           # per-model user customizes rules (device_customizes)
    "ecosystems": {},                           # zero-overhead protocol hub config (Thread/Zigbee/Matter/etc.)
    "video": {                                  # on-demand lossless WebRTC camera & lock-video subsystem
        "enabled": True,
        "idle_ttl_s": 45,
        "sources": {},
        "lock_cameras": {},
        "archive": {
            "enabled": False,
            "storage_dir": "",
            "max_mb": 2048,
            "max_days": 30,
            "max_files": 0,
            "devices": [],
            "poll_interval_s": 300,
            "save_thumbnail": True,
        },
    },
    "platforms": {},                            # raw build_stack platform options (plugins)
    "smartcore": {},                            # SmartCore HAP / Matter / Gemini options
    "router_wan": {"enabled": False, "host": "", "scan_interval_s": 60},
    # AI control (unihome/ai): off by default; endpoint empty = browse loopback only for one;
    # "allowed" = device ids the user allowed for AI (default none); api_key is a secret.
    "ai": {
        "enabled": False,
        "base_url": "",
        "api_key": "",
        "protocol": "auto",
        "model": "",
        "temperature": 0.0,
        "max_tokens": 0,
        "history_turns": 6,
        "strip_emoji": False,
        "allowed": [],
        "actions_enabled": True,                # the one switch that stops every AI action
        "steward": False,                       # "AI 管家" mode
        "steward_interval_s": 900,
        **DEFAULT_AI_CATALOG_BUDGETS,
    },
    "features": dict(DEFAULT_FEATURES),         # opt-in feature flags (YAML or stored)
    "ai_rules": [],                             # approved/pending local rules, see ai/rules.py
    "ai_memory": [],                            # persistent HomeMemoryStore entries
    "ai_tasks": [],                             # persistent HouseholdTaskEngine tasks
    "panel": {"hidden_tabs": []},               # optional top nav tabs hidden in UI
    "system_optimizer": {
        "auto_trim_enabled": True,
        "trim_interval_hours": 6,
    },
}

# changing only these keys does not rebuild the stack (applied live)
CONF_CENTRAL_CLIENT_ID = "central_client_id"   # persistent hub client id
LIVE_KEYS = frozenset({
    "pins", "device_homes", "light_groups", "ha_entity_cards", "central_pins", "filters", "display", "esphome", "sgcc", "customizes", "ecosystems", CONF_CENTRAL_CLIENT_ID,
    "ai", "ai_rules", "ai_memory", "ai_tasks", "features", "panel", "log_level", "ble_ssh_proxies", "ble_auto_discover_join", "ble_mesh_reset_self_heal",
    "auto_enable_switch_flex_mode", "auto_assign_ble_mesh_room", "video", "smartcore",
    "router_wan", "auto_import_xh", "system_optimizer",
})
SECRET_SETTING_KEYS = ("ble_bindkeys", "aqara_lan_password", "central_ssh_password", "sgcc_password", "haier_key",
                       "ai_api_key")

LOG_BUFFER = 500
PUSH_COALESCE_S = 0.25


_SCALAR_TYPES = frozenset({str, int, bool, float, type(None)})


def fast_copy(v: Any) -> Any:
    """Copy nested JSON-like containers (dict/list/set) without copy.deepcopy overhead."""
    if type(v) in _SCALAR_TYPES:
        return v
    if isinstance(v, dict):
        return {k: fast_copy(val) for k, val in v.items()}
    if isinstance(v, list):
        return [fast_copy(x) for x in v]
    if isinstance(v, set):
        return set(v)
    return v


def _coerce_yaml_bool(val: Any) -> bool | None:
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        low = val.strip().lower()
        if low in ("true", "1", "yes", "on"):
            return True
        if low in ("false", "0", "no", "off"):
            return False
    return None


def _coerce_yaml_int(val: Any, lo: int, hi: int) -> int | None:
    if isinstance(val, bool):
        return None
    if isinstance(val, int):
        n = val
    elif isinstance(val, float):
        if val != val or val in (float("inf"), float("-inf")) or not val.is_integer():
            return None
        n = int(val)
    elif isinstance(val, str):
        s = val.strip()
        if not s:
            return None
        try:
            n = int(s, 10)
        except ValueError:
            return None
    else:
        return None
    if n < lo:
        return lo
    if n > hi:
        return hi
    return n


def normalize_yaml_options(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return allowlisted YAML overrides for ``ai`` catalog budgets and ``features``."""
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, Any] = {}
    raw_ai = raw.get("ai")
    if isinstance(raw_ai, Mapping):
        ai_out: dict[str, Any] = {}
        for key in DEFAULT_AI_CATALOG_BUDGETS:
            if key not in raw_ai:
                continue
            val = raw_ai[key]
            if key in YAML_AI_INT_BOUNDS:
                lo, hi = YAML_AI_INT_BOUNDS[key]
                coerced_int = _coerce_yaml_int(val, lo, hi)
                if coerced_int is not None:
                    ai_out[key] = coerced_int
            else:
                coerced_bool = _coerce_yaml_bool(val)
                if coerced_bool is not None:
                    ai_out[key] = coerced_bool
        if ai_out:
            out["ai"] = ai_out
    raw_features = raw.get("features")
    if isinstance(raw_features, Mapping):
        feat_out: dict[str, bool] = {}
        for key in DEFAULT_FEATURES:
            if key not in raw_features:
                continue
            coerced_bool = _coerce_yaml_bool(raw_features[key])
            if coerced_bool is not None:
                feat_out[key] = coerced_bool
        if feat_out:
            out["features"] = feat_out
    return out


def merge_yaml_options(
    stored: Mapping[str, Any] | None,
    yaml_opts: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Overlay allowlisted YAML ``ai`` and ``features`` keys onto ``stored`` without mutation."""
    out = fast_copy(dict(stored)) if isinstance(stored, Mapping) else {}
    norm = normalize_yaml_options(yaml_opts)
    for section in ("ai", "features"):
        override = norm.get(section)
        if not isinstance(override, Mapping) or not override:
            continue
        base = out.get(section)
        merged_sec = fast_copy(dict(base)) if isinstance(base, Mapping) else {}
        merged_sec.update(override)
        out[section] = merged_sec
    return out


def merged_options(options: dict[str, Any] | None) -> dict[str, Any]:
    """Defaults deep-merged with stored options (one level for dict settings)."""
    out = fast_copy(DEFAULT_OPTIONS)
    options = dict(options or {})
    legacy = options.pop("bindkeys", None)       # alias of ble_bindkeys
    if isinstance(legacy, dict) and not options.get("ble_bindkeys"):
        options["ble_bindkeys"] = legacy
    for k, v in options.items():
        if isinstance(out.get(k), dict) and isinstance(v, dict):
            if k == "transports":
                for kind, tv in v.items():
                    if isinstance(tv, dict):
                        out[k].setdefault(kind, {}).update(fast_copy(tv))
            else:
                out[k].update(fast_copy(v))
        else:
            out[k] = fast_copy(v)
    return out


def hidden_tabs_from_options(stored: dict[str, Any] | None) -> list[str]:
    """Return ordered hideable top-nav tabs stored under ``options['panel']['hidden_tabs']``."""
    raw = (stored or {}).get("panel")
    tabs = raw.get("hidden_tabs") if isinstance(raw, dict) else ()
    if not isinstance(tabs, (list, tuple, set)):
        return []
    wanted = {str(t) for t in tabs}
    return [t for t in PANEL_HIDEABLE_TABS if t in wanted]
