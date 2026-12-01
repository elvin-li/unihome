"""Daemon configuration: YAML (subset) or JSON file, environment overrides, validation."""
from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from unihome.core.types import DEFAULT_PRIORITY, TransportKind

from . import yamlmini


class ConfigError(ValueError):
    """Raised for any invalid configuration; message never contains secrets."""


_NODE_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_PREFIX_RE = re.compile(r"^[A-Za-z0-9_/-]{1,64}$")
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


@dataclass(slots=True)
class MqttConfig:
    enabled: bool = True
    host: str = "127.0.0.1"
    port: int = 1883
    username: str | None = None
    password: str | None = None
    tls: bool = False
    tls_insecure: bool = False
    ca_file: str | None = None
    client_id: str = ""
    keepalive: int = 30
    discovery_prefix: str = "homeassistant"
    base_topic: str = "unihome"

    def __repr__(self) -> str:  # password never printed
        return (f"MqttConfig(enabled={self.enabled}, host={self.host!r}, port={self.port}, "
                f"username={self.username!r}, password={'***' if self.password else None})")


@dataclass(slots=True)
class HttpConfig:
    enabled: bool = True
    host: str = "127.0.0.1"
    port: int = 8099
    token: str | None = None

    def __repr__(self) -> str:
        return (f"HttpConfig(enabled={self.enabled}, host={self.host!r}, port={self.port}, "
                f"token={'***' if self.token else None})")


@dataclass(slots=True)
class TransportConfig:
    kind: TransportKind
    enabled: bool = True
    priority: int = 0
    options: dict[str, Any] = field(default_factory=dict)

    def __repr__(self) -> str:  # options may hold tokens
        return f"TransportConfig(kind={self.kind.value!r}, enabled={self.enabled}, priority={self.priority})"


@dataclass(slots=True)
class DeviceOverride:
    did: str
    name: str | None = None
    room: str | None = None
    ignore: bool = False
    entities: list[dict[str, Any]] = field(default_factory=list)


@dataclass(slots=True)
class Config:
    node_id: str = "unihome"
    log_level: str = "INFO"
    mqtt: MqttConfig = field(default_factory=MqttConfig)
    http: HttpConfig = field(default_factory=HttpConfig)
    transports: dict[TransportKind, TransportConfig] = field(default_factory=dict)
    devices: dict[str, DeviceOverride] = field(default_factory=dict)
    initial_refresh: bool = True


def _as_map(value: Any, where: str) -> Mapping[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise ConfigError(f"{where} must be a mapping")
    return value


def _unknown(m: Mapping[str, Any], allowed: set[str], where: str) -> None:
    extra = sorted(set(m) - allowed)
    if extra:
        raise ConfigError(f"unknown key(s) in {where}: {', '.join(map(str, extra))}")


def _bool(v: Any, where: str) -> bool:
    if not isinstance(v, bool):
        raise ConfigError(f"{where} must be true or false")
    return v


def _int(v: Any, where: str, lo: int, hi: int) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise ConfigError(f"{where} must be an integer in {lo}..{hi}")
    return v


def _str(v: Any, where: str) -> str:
    if not isinstance(v, str):
        raise ConfigError(f"{where} must be a string")
    return v


def _opt_str(v: Any, where: str) -> str | None:
    return None if v is None or v == "" else _str(v, where)


def _parse_mqtt(m: Mapping[str, Any]) -> MqttConfig:
    _unknown(m, {"enabled", "host", "port", "username", "password", "tls", "tls_insecure",
                 "ca_file", "client_id", "keepalive", "discovery_prefix", "base_topic"}, "mqtt")
    c = MqttConfig()
    if "enabled" in m:
        c.enabled = _bool(m["enabled"], "mqtt.enabled")
    if "host" in m:
        c.host = _str(m["host"], "mqtt.host")
    if "port" in m:
        c.port = _int(m["port"], "mqtt.port", 1, 65535)
    c.username = _opt_str(m.get("username"), "mqtt.username")
    c.password = _opt_str(m.get("password"), "mqtt.password")
    if "tls" in m:
        c.tls = _bool(m["tls"], "mqtt.tls")
    if "tls_insecure" in m:
        c.tls_insecure = _bool(m["tls_insecure"], "mqtt.tls_insecure")
    c.ca_file = _opt_str(m.get("ca_file"), "mqtt.ca_file")
    if "client_id" in m:
        c.client_id = _str(m["client_id"], "mqtt.client_id")
    if "keepalive" in m:
        c.keepalive = _int(m["keepalive"], "mqtt.keepalive", 5, 3600)
    if "discovery_prefix" in m:
        c.discovery_prefix = _str(m["discovery_prefix"], "mqtt.discovery_prefix").strip("/")
    if "base_topic" in m:
        c.base_topic = _str(m["base_topic"], "mqtt.base_topic").strip("/")
    for name in ("discovery_prefix", "base_topic"):
        if not _PREFIX_RE.match(getattr(c, name)):
            raise ConfigError(f"mqtt.{name} has invalid characters")
    return c


def _parse_http(m: Mapping[str, Any]) -> HttpConfig:
    _unknown(m, {"enabled", "host", "port", "token"}, "http")
    c = HttpConfig()
    if "enabled" in m:
        c.enabled = _bool(m["enabled"], "http.enabled")
    if "host" in m:
        c.host = _str(m["host"], "http.host")
    if "port" in m:
        c.port = _int(m["port"], "http.port", 0, 65535)
    c.token = _opt_str(m.get("token"), "http.token")
    return c


def _parse_transports(m: Mapping[str, Any]) -> dict[TransportKind, TransportConfig]:
    out: dict[TransportKind, TransportConfig] = {}
    for name, raw in m.items():
        try:
            kind = TransportKind(str(name))
        except ValueError:
            known = ", ".join(k.value for k in TransportKind)
            raise ConfigError(f"unknown transport {name!r} (known: {known})") from None
        body = _as_map(raw, f"transports.{name}")
        tc = TransportConfig(kind=kind, priority=DEFAULT_PRIORITY[kind])
        for key, val in body.items():
            if key == "enabled":
                tc.enabled = _bool(val, f"transports.{name}.enabled")
            elif key == "priority":
                tc.priority = _int(val, f"transports.{name}.priority", 0, 1000)
            elif key == "options":
                tc.options = dict(_as_map(val, f"transports.{name}.options"))
            else:  # flat style: any other key is a transport option
                tc.options[str(key)] = val
        out[kind] = tc
    return out


def _parse_devices(raw: Any) -> dict[str, DeviceOverride]:
    if raw is None:
        return {}
    if isinstance(raw, Mapping):  # {did: {...}}
        items = [{"did": k, **dict(_as_map(v, f"devices.{k}"))} for k, v in raw.items()]
    elif isinstance(raw, list):
        items = raw
    else:
        raise ConfigError("devices must be a list or a mapping")
    out: dict[str, DeviceOverride] = {}
    for i, item in enumerate(items):
        m = _as_map(item, f"devices[{i}]")
        _unknown(m, {"did", "name", "room", "ignore", "entities"}, f"devices[{i}]")
        if "did" not in m:
            raise ConfigError(f"devices[{i}].did is required")
        did = str(m["did"])
        ents = m.get("entities") or []
        if not isinstance(ents, list) or not all(isinstance(e, Mapping) for e in ents):
            raise ConfigError(f"devices[{i}].entities must be a list of mappings")
        out[did] = DeviceOverride(
            did=did,
            name=_opt_str(m.get("name"), f"devices[{i}].name"),
            room=_opt_str(m.get("room"), f"devices[{i}].room"),
            ignore=_bool(m.get("ignore", False), f"devices[{i}].ignore"),
            entities=[dict(e) for e in ents],
        )
    return out


def parse_config(data: Mapping[str, Any] | None, env: Mapping[str, str] | None = None) -> Config:
    """Build a :class:`Config` from a decoded mapping and optional env overrides."""
    m = _as_map(data, "config")
    _unknown(m, {"node_id", "log_level", "mqtt", "http", "transports", "devices",
                 "initial_refresh"}, "config")
    cfg = Config(
        mqtt=_parse_mqtt(_as_map(m.get("mqtt"), "mqtt")),
        http=_parse_http(_as_map(m.get("http"), "http")),
        transports=_parse_transports(_as_map(m.get("transports"), "transports")),
        devices=_parse_devices(m.get("devices")),
    )
    if "node_id" in m:
        cfg.node_id = _str(m["node_id"], "node_id")
    if "log_level" in m:
        cfg.log_level = _str(m["log_level"], "log_level").upper()
    if "initial_refresh" in m:
        cfg.initial_refresh = _bool(m["initial_refresh"], "initial_refresh")
    _apply_env(cfg, os.environ if env is None else env)
    if not _NODE_RE.match(cfg.node_id):
        raise ConfigError("node_id must match [A-Za-z0-9_-]{1,64}")
    if cfg.log_level not in LOG_LEVELS:
        raise ConfigError(f"log_level must be one of {', '.join(LOG_LEVELS)}")
    return cfg


def _apply_env(cfg: Config, env: Mapping[str, str]) -> None:
    """Environment wins over the file so secrets can stay out of it."""
    def get(name: str) -> str | None:
        v = env.get(name)
        return v if v not in (None, "") else None

    if (v := get("UNIHOME_MQTT_HOST")):
        cfg.mqtt.host = v
    if (v := get("UNIHOME_MQTT_PORT")):
        if not v.isdigit() or not 1 <= int(v) <= 65535:
            raise ConfigError("UNIHOME_MQTT_PORT must be a port number")
        cfg.mqtt.port = int(v)
    if (v := get("UNIHOME_MQTT_USERNAME")):
        cfg.mqtt.username = v
    if (v := get("UNIHOME_MQTT_PASSWORD")):
        cfg.mqtt.password = v
    if (v := get("UNIHOME_HTTP_TOKEN")):
        cfg.http.token = v
    if (v := get("UNIHOME_HTTP_HOST")):
        cfg.http.host = v
    if (v := get("UNIHOME_HTTP_PORT")):
        if not v.isdigit() or not 0 <= int(v) <= 65535:
            raise ConfigError("UNIHOME_HTTP_PORT must be a port number")
        cfg.http.port = int(v)
    if (v := get("UNIHOME_LOG_LEVEL")):
        cfg.log_level = v.upper()


def load_config(path: str | os.PathLike[str] | None, env: Mapping[str, str] | None = None) -> Config:
    """Load ``path`` (``.json`` or YAML subset). ``None`` means defaults plus env."""
    if path is None:
        return parse_config({}, env)
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"cannot read config {p}: {exc.strerror}") from None
    try:
        data = json.loads(text) if p.suffix.lower() == ".json" else yamlmini.loads(text)
    except (ValueError, yamlmini.YamlError) as exc:
        raise ConfigError(f"cannot parse {p.name}: {exc}") from None
    return parse_config(data, env)
