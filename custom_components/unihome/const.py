"""Constants for the UniHome Home Assistant integration."""
from __future__ import annotations

import copy
from typing import Any

DOMAIN = "unihome"

CONF_MODE = "mode"
MODE_CLOUD = "cloud"
MODE_LOCAL = "local"

PANEL_URL_PATH = "unihome"
PANEL_ELEMENT = "unihome-panel"
PANEL_STATIC_URL = "/unihome_static"
PANEL_ICON = "mdi:home-automation"   # docs/ui.md
PANEL_TITLE = "UniHome"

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
SERVICE_GATEWAY_CONTROL = "gateway_control"
SERVICES = (SERVICE_SEND_COMMAND, SERVICE_CALL_ACTION, SERVICE_SET_PROPERTY,
            SERVICE_GET_PROPERTY, SERVICE_REQUEST_API, SERVICE_GET_TOKEN, SERVICE_GET_BINDKEY,
            SERVICE_RENEW_DEVICES, SERVICE_REFRESH_SPEC, SERVICE_INTELLIGENT_SPEAKER,
            SERVICE_GATEWAY_CONTROL)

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
)

TRANSPORT_KINDS: tuple[str, ...] = (
    "xiaomihub",
    "gateway_root",
    "central_mips",
    "miio_lan",
    "cloud_mqtt",
    "cloud_http",
)

CLOUD_REGIONS: tuple[str, ...] = ("cn", "de", "sg", "us", "ru", "i2")
LOG_LEVELS: tuple[str, ...] = ("debug", "info", "warning", "error")

# Every setting has a default. Stored in ConfigEntry.options, edited only in the panel.
DEFAULT_OPTIONS: dict[str, Any] = {
    # enabled: None = auto (turns on when its source is found), True/False = forced
    "transports": {k: {"enabled": None} for k in TRANSPORT_KINDS},
    "cloud_region": "cn",
    "poll_interval": 60,
    "xiaomihub": {"host": "", "mqtt_port": 0},   # empty host / 0 port = auto
    "central_hosts": [],                        # filled by HA zeroconf discovery (browse only)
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
    "ble_local_radio": False,                   # scan with this host's own BLE adapter (bleak)
    "ble_bindkeys": {},                         # MAC -> hex key (secret, never echoed)
    "hide_non_standard": True,                  # vendor-namespace entities start disabled
    "log_level": "info",
    "pins": {},                                 # did -> router path name (panel "Switch path")
    # Backlog P0-5: import filters + home picker, see filters.py (edited in the panel only)
    "filters": {},
    # Backlog P1-11: per-entity display options {unique_id: {...}}, see display.py
    "display": {},
    # PARITY P1-7 link statistics: per-device diagnostic sensors (last seen, path, latency,
    # failed requests, RSSI where known). Off by default: 4-5 extra entities per device.
    "link_stats": False,
    # router tuning, RouterConfig field overrides (panel "Routing"; only non-default values)
    "router": {},
    # Aqara hubs (panel "Local hubs"); detected ones land in aqara_hubs, see aqara.py
    "aqara": {"enabled": None, "hosts": [], "lan_password": ""},
    "aqara_hubs": [],                           # filled by HA zeroconf discovery (browse only)
    "esphome": {"enabled": True, "yaml_dir": "", "idle_ttl_s": 120, "persistent": True},
    "sgcc": {
        "enabled": False,
        "account": "",
        "password": "",
        "tariff_override": "",
        "daily_budget": 2,
        "fresh_hours": 8,
    },
    "haier": {"enabled": False, "devices": []},
    "customizes": {},                           # per-model user customizes rules (device_customizes)
    "platforms": {},                            # raw build_stack platform options (plugins)
}

# changing only these keys does not rebuild the stack (applied live)
CONF_CENTRAL_CLIENT_ID = "central_client_id"   # persistent hub client id (P0-9)
LIVE_KEYS = frozenset({"pins", "filters", "display", "esphome", "sgcc", "customizes", CONF_CENTRAL_CLIENT_ID})
SECRET_SETTING_KEYS = ("ble_bindkeys", "aqara_lan_password", "central_ssh_password", "sgcc_password", "haier_key")

LOG_BUFFER = 500
PUSH_COALESCE_S = 0.25


def merged_options(options: dict[str, Any] | None) -> dict[str, Any]:
    """Defaults deep-merged with stored options (one level for dict settings)."""
    out = copy.deepcopy(DEFAULT_OPTIONS)
    options = dict(options or {})
    legacy = options.pop("bindkeys", None)       # R1 name of ble_bindkeys
    if isinstance(legacy, dict) and not options.get("ble_bindkeys"):
        options["ble_bindkeys"] = legacy
    for k, v in options.items():
        if isinstance(out.get(k), dict) and isinstance(v, dict):
            if k == "transports":
                for kind, tv in v.items():
                    if isinstance(tv, dict):
                        out[k].setdefault(kind, {}).update(tv)
            else:
                out[k].update(v)
        else:
            out[k] = copy.deepcopy(v)
    return out
