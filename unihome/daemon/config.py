"""Daemon configuration.

Zero required fields: an empty (or missing) config is valid. Settings are edited in the
web panel and stored by the daemon in ONE JSON file (atomic write, mode 0600). Environment
variables override file values at load time and are never written back.
"""
from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from unihome.core._io import atomic_write_json
from unihome.core.types import DEFAULT_PRIORITY, TransportKind

DEFAULT_PATH = "/config/unihome.json"
SECRET_MASK = "***"


class ConfigError(ValueError):
    """Raised for any invalid configuration; message never contains secrets."""


_NODE_RE: re.Pattern[str] | None = None
_PREFIX_RE: re.Pattern[str] | None = None
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
LANGUAGES = ("zh", "en")


@dataclass(slots=True)
class MqttConfig:
    enabled: bool | None = None      # None = auto: on when a broker host is set or found
    host: str = ""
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
    language: str = "zh"
    mqtt: MqttConfig = field(default_factory=MqttConfig)
    http: HttpConfig = field(default_factory=HttpConfig)
    transports: dict[TransportKind, TransportConfig] = field(default_factory=dict)
    devices: dict[str, DeviceOverride] = field(default_factory=dict)
    initial_refresh: bool = True
    # runtime only (never persisted): how each running transport was enabled, "config" or "auto"
    detected: dict[TransportKind, str] = field(default_factory=dict)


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
    if m.get("enabled") is not None:
        c.enabled = _bool(m["enabled"], "mqtt.enabled")
    if "host" in m and m["host"] is not None:
        c.host = _str(m["host"], "mqtt.host").strip()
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
    global _PREFIX_RE
    if _PREFIX_RE is None:
        _PREFIX_RE = re.compile(r"^[A-Za-z0-9_/-]{1,64}$")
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
        raw_did = m["did"]
        if isinstance(raw_did, bool) or not isinstance(raw_did, (str, int)) or not str(raw_did).strip():
            raise ConfigError(f"devices[{i}].did must be a non-empty string or integer")
        did = str(raw_did)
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
    _unknown(m, {"node_id", "log_level", "language", "mqtt", "http", "transports", "devices",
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
    if "language" in m:
        cfg.language = _str(m["language"], "language").lower()
    if "initial_refresh" in m:
        cfg.initial_refresh = _bool(m["initial_refresh"], "initial_refresh")
    _apply_env(cfg, os.environ if env is None else env)
    global _NODE_RE
    if _NODE_RE is None:
        _NODE_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
    if not _NODE_RE.match(cfg.node_id):
        raise ConfigError("node_id must match [A-Za-z0-9_-]{1,64}")
    if cfg.log_level not in LOG_LEVELS:
        raise ConfigError(f"log_level must be one of {', '.join(LOG_LEVELS)}")
    if cfg.language not in LANGUAGES:
        raise ConfigError(f"language must be one of {', '.join(LANGUAGES)}")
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
    if (v := get("UNIHOME_LANGUAGE")):
        cfg.language = v.lower()


# ---- persistence -------------------------------------------------------------

def default_path(env: Mapping[str, str] | None = None) -> Path:
    """``UNIHOME_CONFIG``, else /config/unihome.json when /config exists, else ./unihome.json."""
    e = os.environ if env is None else env
    if e.get("UNIHOME_CONFIG"):
        return Path(e["UNIHOME_CONFIG"])
    return Path(DEFAULT_PATH) if Path(DEFAULT_PATH).parent.is_dir() else Path("unihome.json")


def _clone_json(value: Any) -> Any:
    """Clone nested JSON containers (dict/Mapping/list) without ``copy.deepcopy`` overhead."""
    if isinstance(value, Mapping):
        return {k: _clone_json(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_clone_json(v) for v in value]
    return value


def _deep_merge(base: dict[str, Any], patch: Mapping[str, Any]) -> dict[str, Any]:
    """Merge ``patch`` into a copy of ``base``. ``None`` deletes a key. Lists replace."""
    out: dict[str, Any] = {}
    for k, v in base.items():
        if k not in patch:
            out[k] = _clone_json(v)
        elif patch[k] is not None:
            pv = patch[k]
            out[k] = _deep_merge(v, pv) if isinstance(pv, Mapping) and isinstance(v, dict) else _clone_json(pv)
    for k, v in patch.items():
        if k not in base and v is not None:
            out[k] = _clone_json(v)
    return out


_SECRET_KEY: re.Pattern[str] | None = None
_ID_KEYS = ("did", "id", "mac", "host", "name")


def _is_secret_key(key: Any) -> bool:
    global _SECRET_KEY
    if _SECRET_KEY is None:
        _SECRET_KEY = re.compile(
            r"token|secret|pass|key|cert|cookie|ssecurity|credential|private|signature", re.I
        )
    return bool(_SECRET_KEY.search(str(key)))


def _mask(obj: Any) -> Any:
    """Mask every secret-like key at any depth (dicts and lists)."""
    if isinstance(obj, Mapping):
        out: dict[Any, Any] = {}
        for k, v in obj.items():
            if _is_secret_key(k) and v not in (None, "", [], {}) and not isinstance(v, bool):
                out[k] = SECRET_MASK
            else:
                out[k] = _mask(v)
        return out
    if isinstance(obj, list):
        return [_mask(v) for v in obj]
    return obj


def _match_item(item: Mapping[str, Any], base: list[Any], index: int) -> Any:
    """Find the base list element a patched list element corresponds to."""
    for key in _ID_KEYS:
        if key in item and item[key] not in (None, "", SECRET_MASK):
            for cand in base:
                if isinstance(cand, Mapping) and cand.get(key) == item[key]:
                    return cand
            return None
    return base[index] if index < len(base) else None


def _strip_masked(patch: Any, base: Any = None) -> Any:
    """Make a round-tripped settings form safe to merge.

    In dicts, keys whose value is the mask are dropped (the merge keeps the
    stored secret). Lists replace wholesale in the merge, so masked values
    inside list elements are restored from the matching stored element
    (matched by did/id/mac/host/name, else by position) or dropped. The mask
    string itself is never persisted.
    """
    if isinstance(patch, Mapping):
        b = base if isinstance(base, Mapping) else {}
        return {k: _strip_masked(v, b.get(k)) for k, v in patch.items() if v != SECRET_MASK}
    if isinstance(patch, list):
        b = base if isinstance(base, list) else []
        out = []
        for i, item in enumerate(patch):
            if item == SECRET_MASK:
                if i < len(b) and b[i] != SECRET_MASK:
                    out.append(_clone_json(b[i]))
                continue
            if isinstance(item, Mapping):
                src = _match_item(item, b, i)
                out.append(_restore(item, src))
            else:
                out.append(_strip_masked(item, b[i] if i < len(b) else None))
        return out
    return patch


def _restore(item: Mapping[str, Any], src: Any) -> dict[str, Any]:
    """Like _strip_masked for a list element, but put back stored secrets."""
    srcm = src if isinstance(src, Mapping) else {}
    out: dict[str, Any] = {}
    for k, v in item.items():
        if v == SECRET_MASK:
            if k in srcm and srcm[k] != SECRET_MASK:
                out[k] = _clone_json(srcm[k])
            continue
        if isinstance(v, Mapping):
            out[k] = _restore(v, srcm.get(k))
        else:
            out[k] = _strip_masked(v, srcm.get(k))
    return out


class ConfigStore:
    """Owns ``raw`` (what is on disk) and the parsed :class:`Config` (raw + env overrides)."""

    __slots__ = ("path", "env", "raw", "cfg")

    def __init__(self, path: str | os.PathLike[str] | None, env: Mapping[str, str] | None = None) -> None:
        self.path = Path(path) if path else None
        self.env = env
        self.raw: dict[str, Any] = {}
        self.cfg = Config()

    @classmethod
    def load(cls, path: str | os.PathLike[str] | None, env: Mapping[str, str] | None = None) -> ConfigStore:
        store = cls(path, env)
        if store.path is not None and store.path.exists():
            try:
                data = json.loads(store.path.read_text(encoding="utf-8"))
            except OSError as exc:
                raise ConfigError(f"cannot read config {store.path}: {exc.strerror}") from None
            except ValueError as exc:
                raise ConfigError(f"cannot parse {store.path.name}: {exc}") from None
            if not isinstance(data, dict):
                raise ConfigError("config file must contain a JSON object")
            store.raw = data
        store.cfg = parse_config(store.raw, env)
        return store

    def update(self, patch: Mapping[str, Any], *, persist: bool = True) -> Config:
        """Validate ``raw + patch`` and write it. Nothing changes when validation fails."""
        merged = _deep_merge(self.raw, _strip_masked(dict(patch), self.raw))
        cfg = parse_config(merged, self.env)      # raises ConfigError before anything is written
        if persist:
            self._write(merged)
        self.raw, self.cfg = merged, cfg
        return cfg

    def _write(self, data: Mapping[str, Any]) -> None:
        if self.path is None:
            return
        try:
            atomic_write_json(
                self.path,
                data if isinstance(data, dict) else dict(data),
                mode=0o600,
                indent=2,
                ensure_ascii=False,
                sort_keys=True,
                trailing_newline=True,
                fsync=True,
            )
        except OSError as exc:
            raise ConfigError(f"cannot write config {self.path}: {exc.strerror}") from None

    def public(self) -> dict[str, Any]:
        """The file contents with secrets masked, for the settings page."""
        return _mask(self.raw)


def load_config(path: str | os.PathLike[str] | None, env: Mapping[str, str] | None = None) -> Config:
    """Convenience: parsed config only. ``None`` or a missing file means defaults plus env."""
    return ConfigStore.load(path, env).cfg
