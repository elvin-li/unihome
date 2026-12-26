"""Ecosystem tables plus normalisation and validation of the per-protocol settings."""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable, Mapping
from typing import Any
from urllib.parse import urlsplit

from unihome.platforms.esphome import is_fake_ip

from .._util import device_config_entry_ids, iter_device_entries
from ..core.redact import resolve_masked_secret


ECOSYSTEM_DOMAINS: dict[str, tuple[str, str]] = {
    "esphome": ("esphome", "ESPHome"),
    "bthome": ("ble", "BTHome"),
    "xiaomi_ble": ("ble", "Xiaomi BLE"),
    "switchbot": ("ble", "SwitchBot"),
    "govee_ble": ("ble", "Govee BLE"),
    "inkbird": ("ble", "Inkbird"),
    "ruuvitag_ble": ("ble", "RuuviTag"),
    "haier": ("appliances", "Haier"),
    "homeconnect_ws": ("appliances", "Bosch / Home Connect"),
    "homeconnect_local": ("appliances", "Bosch / Home Connect"),
    "home_connect": ("appliances", "Bosch / Home Connect"),
    "smartthings": ("appliances", "Samsung SmartThings"),
    "smartthinq_sensors": ("appliances", "LG ThinQ"),
    "lg_thinq": ("appliances", "LG ThinQ"),
    "miele": ("appliances", "Miele"),
    "midea_ac_lan": ("appliances", "Midea"),
    "midea_ac": ("appliances", "Midea"),
    "gree": ("appliances", "Gree"),
    "daikin": ("appliances", "Daikin"),
    "panasonic_smart_china": ("appliances", "Panasonic"),
    "panasonic_cc": ("appliances", "Panasonic"),
    "echonetlite": ("appliances", "Panasonic (ECHONET Lite)"),
    "roborock": ("appliances", "Roborock"),
    "dreame_vacuum": ("appliances", "Dreame"),
    "ecovacs": ("appliances", "Ecovacs"),
    "webostv": ("appliances", "LG webOS TV"),
    "samsungtv": ("appliances", "Samsung TV"),
    "braviatv": ("appliances", "Sony Bravia"),
    "apple_tv": ("appliances", "Apple TV"),
    "sonos": ("appliances", "Sonos"),
    "aqara_gateway": ("cameras", "Aqara"),
    "homekit_controller": ("cameras", "HomeKit"),
    "homekit": ("cameras", "HomeKit"),
    "onvif": ("cameras", "ONVIF"),
    "generic": ("cameras", "Generic Camera"),
    "frigate": ("cameras", "Frigate"),
    "reolink": ("cameras", "Reolink"),
    "camera": ("cameras", "Camera"),
}

_CAMERA_BRANDS: dict[str, str] = {
    dom: label for dom, (cat, label) in ECOSYSTEM_DOMAINS.items() if cat == "cameras"
}

PROTOCOL_IDS: tuple[str, ...] = (
    "thread",
    "zigbee",
    "aqara",
    "matter",
    "homekit",
    "ble",
    "lan_iot",
)

PROTOCOL_DEFAULTS: dict[str, dict[str, Any]] = {
    "thread": {"enabled": True, "otbr_url": "", "dataset_name": ""},
    "zigbee": {"enabled": True, "backend": "auto", "z2m_url": "", "mqtt_topic": "zigbee2mqtt"},
    "aqara": {"enabled": "auto", "hosts": [], "has_password": False},
    "matter": {"enabled": True, "server_url": ""},
    "homekit": {"enabled": True, "include_bridges": True},
    "ble": {"enabled": True},
    "lan_iot": {"enabled": True, "mqtt_port": 1883, "mqtt_host": ""},
}

PROTOCOL_ENTRY_DOMAINS: dict[str, str] = {
    "thread": "thread",
    "otbr": "thread",
    "zha": "zigbee",
    "deconz": "zigbee",
    "zigbee2mqtt": "zigbee",
    "aqara_gateway": "aqara",
    "aqara": "aqara",
    "matter": "matter",
    "homekit_controller": "homekit",
    "homekit": "homekit",
    "bthome": "ble",
    "xiaomi_ble": "ble",
    "switchbot": "ble",
    "govee_ble": "ble",
    "inkbird": "ble",
    "ruuvitag_ble": "ble",
    "bluetooth": "ble",
    "mqtt": "lan_iot",
    "hue": "lan_iot",
    "shelly": "lan_iot",
    "wled": "lan_iot",
    "tuya": "lan_iot",
    "localtuya": "lan_iot",
    "tuya_local": "lan_iot",
    "knx": "lan_iot",
    "modbus": "lan_iot",
    "yeelight": "lan_iot",
    "sonos": "lan_iot",
    "dlna_dmr": "lan_iot",
    "apple_tv": "lan_iot",
    "cast": "lan_iot",
    "home_connect": "lan_iot",
    "homeconnect_ws": "lan_iot",
    "homeconnect_local": "lan_iot",
    "smartthings": "lan_iot",
    "smartthinq_sensors": "lan_iot",
    "lg_thinq": "lan_iot",
    "miele": "lan_iot",
    "haier": "lan_iot",
    "midea_ac_lan": "lan_iot",
    "midea_ac": "lan_iot",
    "gree": "lan_iot",
    "daikin": "lan_iot",
    "panasonic_smart_china": "lan_iot",
    "panasonic_cc": "lan_iot",
    "echonetlite": "lan_iot",
    "broadlink": "lan_iot",
    "roborock": "lan_iot",
    "dreame_vacuum": "lan_iot",
    "ecovacs": "lan_iot",
    "webostv": "lan_iot",
    "samsungtv": "lan_iot",
    "braviatv": "lan_iot",
    "tplink": "lan_iot",
    "wiz": "lan_iot",
    "lifx": "lan_iot",
    "nanoleaf": "lan_iot",
    "meross_lan": "lan_iot",
}

_DOMAIN_LABELS: dict[str, str] = {
    "thread": "Thread",
    "otbr": "OpenThread BR",
    "zha": "ZHA",
    "deconz": "deCONZ",
    "zigbee2mqtt": "Zigbee2MQTT",
    "aqara_gateway": "Aqara Gateway",
    "aqara": "Aqara LAN",
    "matter": "Matter",
    "homekit_controller": "HomeKit",
    "homekit": "HomeKit Bridge",
    "bthome": "BTHome",
    "xiaomi_ble": "Xiaomi BLE",
    "switchbot": "SwitchBot",
    "govee_ble": "Govee BLE",
    "inkbird": "Inkbird",
    "ruuvitag_ble": "RuuviTag",
    "bluetooth": "Bluetooth",
    "mqtt": "MQTT",
    "hue": "Philips Hue",
    "shelly": "Shelly",
    "wled": "WLED",
    "tuya": "Tuya",
    "localtuya": "LocalTuya",
    "tuya_local": "Tuya Local",
    "knx": "KNX",
    "modbus": "Modbus",
    "yeelight": "Yeelight",
    "sonos": "Sonos",
    "dlna_dmr": "DLNA",
    "apple_tv": "Apple TV",
    "cast": "Google Cast",
    "home_connect": "Home Connect",
    "homeconnect_ws": "Home Connect WS",
    "homeconnect_local": "Home Connect Local",
    "smartthings": "SmartThings",
    "smartthinq_sensors": "LG ThinQ",
    "lg_thinq": "LG ThinQ",
    "miele": "Miele",
    "haier": "Haier",
    "midea_ac_lan": "Midea LAN",
    "midea_ac": "Midea",
    "gree": "Gree",
    "daikin": "Daikin",
    "broadlink": "Broadlink",
    "roborock": "Roborock",
    "dreame_vacuum": "Dreame",
    "ecovacs": "Ecovacs",
    "webostv": "LG webOS",
    "samsungtv": "Samsung TV",
    "braviatv": "Sony Bravia",
    "tplink": "TP-Link",
    "wiz": "WiZ",
    "lifx": "LIFX",
    "nanoleaf": "Nanoleaf",
    "meross_lan": "Meross LAN",
}

_ZIGBEE_BACKENDS = frozenset({"auto", "zha", "zigbee2mqtt", "deconz"})
HOMEKIT_INBOUND_DOMAINS = frozenset({"homekit_controller"})


def homekit_direction(domain: str) -> str:
    """Return ``'inbound'`` for ``homekit_controller`` and ``'outbound'`` for ``homekit`` bridge."""
    return "inbound" if str(domain or "").strip().lower() in HOMEKIT_INBOUND_DOMAINS else "outbound"
_HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*\.?$"
)
_MAX_PROTO_DEVICES = 24
_PROBE_TIMEOUT_S = 2.5


def devices_for_config_entries(
    dev_reg: Any,
    entry_ids: Iterable[str],
    dr_mod: Any = None,
) -> list[Any]:
    """Return deduplicated DeviceEntry objects belonging to *entry_ids*."""
    eids = list(entry_ids)
    if not eids or dev_reg is None:
        return []
    if dr_mod is None:
        try:
            from homeassistant.helpers import device_registry as dr_mod
        except Exception:
            dr_mod = None
    for_ce = getattr(dr_mod, "async_entries_for_config_entry", None) if dr_mod is not None else None
    if callable(for_ce):
        raw_devs: list[Any] = []
        seen_ids: set[str] = set()
        try:
            for eid in eids:
                for dev in for_ce(dev_reg, eid):
                    did = str(getattr(dev, "id", "") or "")
                    if did:
                        if did in seen_ids:
                            continue
                        seen_ids.add(did)
                    raw_devs.append(dev)
            return raw_devs
        except Exception:
            pass
    eid_set = set(eids)
    return [
        dev
        for dev in iter_device_entries(dev_reg)
        if any(eid in eid_set for eid in device_config_entry_ids(dev))
    ]


def _tri_name(val: Any) -> str:
    if val is True or val == "on":
        return "on"
    if val is False or val == "off":
        return "off"
    return "auto"


def _tri_value(val: Any) -> bool | None:
    if val is True or val == "on":
        return True
    if val is False or val == "off":
        return False
    return None


def is_protocol_enabled(pid: str, proto_cfg: Mapping[str, Any] | None) -> bool:
    """Return whether protocol *pid* is enabled in *proto_cfg* (handles Aqara tri-state)."""
    val = (proto_cfg or {}).get("enabled", True)
    return (_tri_name(val) != "off") if pid == "aqara" else bool(val)


def split_host_list(raw_hosts: Any) -> list[str]:
    """Parse a whitespace/comma/semicolon host string or host sequence into stripped strings."""
    if isinstance(raw_hosts, str):
        parts = re.split(r"[\s,;]+", raw_hosts.strip())
    elif isinstance(raw_hosts, (list, tuple)):
        parts = [str(x).strip() for x in raw_hosts]
    else:
        raise ValueError("invalid aqara hosts")
    return [item for item in parts if item]


def _submap(mapping: Mapping[str, Any] | None, key: str) -> Mapping[str, Any]:
    val = (mapping or {}).get(key)
    return val if isinstance(val, Mapping) else {}


def _clean_host(raw: Any, label: str = "host", *, allow_empty: bool = True) -> str:
    host = str(raw or "").strip()
    if not host:
        if not allow_empty:
            raise ValueError(f"invalid {label}")
        return ""
    if any(ch.isspace() for ch in host) or len(host) > 253:
        raise ValueError(f"invalid {label}")
    if is_fake_ip(host):
        raise ValueError(f"fake IP rejected for {label}")
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        if _HOSTNAME_RE.match(host):
            return host
    raise ValueError(f"invalid {label}")


def _clean_url(raw: Any, schemes: tuple[str, ...], label: str) -> str:
    url = str(raw or "").strip()
    if not url:
        return ""
    if any(ch.isspace() or ord(ch) < 32 or ch == "\x7f" for ch in url):
        raise ValueError(f"invalid {label}")
    parsed = urlsplit(url)
    if parsed.scheme.lower() not in schemes or not parsed.hostname:
        raise ValueError(f"invalid {label}")
    if is_fake_ip(parsed.hostname):
        raise ValueError(f"fake IP rejected for {label}")
    if parsed.port is not None and not (1 <= parsed.port <= 65535):
        raise ValueError(f"invalid {label} port")
    return url.rstrip("/")


def _proto_entry(raw: Mapping[str, Any], **extra: Any) -> dict[str, Any]:
    return {"enabled": bool(raw.get("enabled", True)), **extra}


def _normalize_one_protocol(
    protocol: str,
    eco: Mapping[str, Any],
    aq: Mapping[str, Any],
) -> dict[str, Any]:
    if protocol == "aqara":
        raw_hosts = aq.get("hosts")
        try:
            hosts = split_host_list([] if raw_hosts is None else raw_hosts)
        except ValueError:
            hosts = []
        return {
            "enabled": _tri_name(aq.get("enabled")),
            "hosts": hosts,
            "has_password": bool(aq.get("lan_password")),
        }
    raw = _submap(eco, protocol)
    if protocol == "thread":
        return _proto_entry(
            raw,
            otbr_url=str(raw.get("otbr_url") or ""),
            dataset_name=str(raw.get("dataset_name") or ""),
        )
    if protocol == "zigbee":
        backend = str(raw.get("backend") or "auto").strip().lower()
        if backend not in _ZIGBEE_BACKENDS:
            backend = "auto"
        return _proto_entry(
            raw,
            backend=backend,
            z2m_url=str(raw.get("z2m_url") or ""),
            mqtt_topic=str(raw.get("mqtt_topic") or "zigbee2mqtt"),
        )
    if protocol == "matter":
        return _proto_entry(raw, server_url=str(raw.get("server_url") or ""))
    if protocol == "homekit":
        return _proto_entry(raw, include_bridges=bool(raw.get("include_bridges", True)))
    if protocol == "ble":
        return _proto_entry(raw)
    raw_port = raw.get("mqtt_port")
    if isinstance(raw_port, bool):
        mqtt_port = 1883
    else:
        try:
            mqtt_port = max(1, min(65535, int(raw_port or 1883)))
        except (TypeError, ValueError, OverflowError):
            mqtt_port = 1883
    return _proto_entry(
        raw,
        mqtt_host=str(raw.get("mqtt_host") or ""),
        mqtt_port=mqtt_port,
    )


def normalize_ecosystems_config(options: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Return normalized, redacted configuration for every supported protocol."""
    eco = _submap(options, "ecosystems")
    aq = _submap(options, "aqara")
    return {p: _normalize_one_protocol(p, eco, aq) for p in PROTOCOL_IDS}


def validate_protocol_config(
    protocol: str,
    raw: Mapping[str, Any] | None,
    cur_options: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate and sanitize configuration for non-Aqara ecosystem protocols."""
    if protocol not in PROTOCOL_IDS or protocol == "aqara":
        raise ValueError(f"unsupported protocol {protocol!r}")
    inp = _normalize_one_protocol(protocol, _submap(cur_options, "ecosystems"), {})
    if isinstance(raw, Mapping):
        inp.update(raw)

    enabled = bool(inp.get("enabled", True))
    if protocol == "thread":
        return {
            "enabled": enabled,
            "otbr_url": _clean_url(inp.get("otbr_url"), ("http", "https"), "otbr_url"),
            "dataset_name": str(inp.get("dataset_name") or "").strip()[:64],
        }
    if protocol == "zigbee":
        backend = str(inp.get("backend") or "auto").strip().lower()
        if backend not in _ZIGBEE_BACKENDS:
            raise ValueError("invalid zigbee backend")
        topic = str(inp.get("mqtt_topic") or "zigbee2mqtt").strip()
        if not topic or len(topic) > 64 or any(ch.isspace() for ch in topic):
            raise ValueError("invalid mqtt_topic")
        return {
            "enabled": enabled,
            "backend": backend,
            "z2m_url": _clean_url(inp.get("z2m_url"), ("http", "https"), "z2m_url"),
            "mqtt_topic": topic,
        }
    if protocol == "matter":
        return {
            "enabled": enabled,
            "server_url": _clean_url(inp.get("server_url"), ("ws", "wss", "http", "https"), "server_url"),
        }
    if protocol == "homekit":
        return {"enabled": enabled, "include_bridges": bool(inp.get("include_bridges", True))}
    if protocol == "ble":
        return {"enabled": enabled}
    raw_port = inp.get("mqtt_port")
    if isinstance(raw_port, bool):
        raise ValueError("invalid mqtt_port")
    try:
        port = int(raw_port if raw_port not in (None, "") else 1883)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("invalid mqtt_port") from exc
    if not (1 <= port <= 65535):
        raise ValueError("invalid mqtt_port")
    return {
        "enabled": enabled,
        "mqtt_host": _clean_host(inp.get("mqtt_host"), "mqtt_host"),
        "mqtt_port": port,
    }


def apply_aqara_update(
    cur_aqara: Mapping[str, Any] | None,
    raw: Mapping[str, Any] | None,
    *,
    enabled_override: Any = None,
    has_enabled_override: bool = False,
) -> dict[str, Any]:
    """Validate and merge Aqara options into ``options['aqara']`` without leaking secrets."""
    cur = dict(cur_aqara or {})
    inp = dict(raw or {})
    if has_enabled_override:
        next_enabled = _tri_value(enabled_override)
    elif "enabled" in inp:
        next_enabled = _tri_value(inp["enabled"])
    else:
        next_enabled = cur.get("enabled")

    if "hosts" in inp:
        seen: list[str] = []
        for item in split_host_list(inp["hosts"]):
            host = _clean_host(item, "aqara host")
            if host and host not in seen:
                seen.append(host)
            if len(seen) >= 32:
                break
        next_hosts = seen
    else:
        raw_cur_hosts = cur.get("hosts")
        next_hosts = split_host_list([] if raw_cur_hosts is None else raw_cur_hosts)

    next_pw = (
        resolve_masked_secret(
            inp.get("lan_password"),
            cur.get("lan_password"),
            keep=bool(inp.get("keep_password", True)),
        )
        if "lan_password" in inp
        else str(cur.get("lan_password") or "")
    )

    return {
        "enabled": next_enabled,
        "hosts": next_hosts,
        "lan_password": next_pw,
    }
