"""Configuration for the xiaomihub transport.

Everything has a default. ``XhubConfig()`` is a complete, working config: the
transport finds the local hub by itself (see :mod:`.discovery`). The only
optional inputs are a ``host`` hint, MQTT credentials when the broker needs
them, and a few tuning knobs. Unknown keys in :meth:`XhubConfig.from_dict` are
ignored so a config-entry ``options`` dict can be passed through as is.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

DEFAULT_TOPIC_PREFIX = "xiaomihub"
DEFAULT_DISCOVERY_PREFIX = "homeassistant"

_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_HOST_RE = re.compile(r"^(?:\[[0-9A-Fa-f:]+\]|[A-Za-z0-9._-]{1,253})$")
_STOK_RE = re.compile(r"^[A-Za-z0-9]{1,128}$")


def _port_ok(p: Any) -> bool:
    return isinstance(p, int) and not isinstance(p, bool) and 1 <= p <= 65535


@dataclass(slots=True)
class XhubConfig:
    # --- discovery (all optional) -------------------------------------
    enabled: bool = True
    host: str = ""                          # optional hint, tried after loopback
    mqtt_ports: tuple[int, ...] = (1883, 18883)   # probed on loopback, then on host
    http_ports: tuple[int, ...] = (18088,)        # hub LuCI shim / identity panel
    # --- broker session -----------------------------------------------
    username: str = ""
    password: str = field(default="", repr=False)
    tls: bool = False
    tls_verify: bool = True
    ca_file: str = ""
    topic_prefix: str = DEFAULT_TOPIC_PREFIX
    discovery_prefix: str = DEFAULT_DISCOVERY_PREFIX
    # --- optional read-only HTTP extras --------------------------------
    stok: str = field(default="", repr=False)     # enables misystem/devicelist
    http_timeout_s: float = 2.0
    http_refresh_s: float = 300.0
    # --- timings -------------------------------------------------------
    probe_connect_timeout_s: float = 1.0    # loopback probes
    connect_timeout_s: float = 4.0          # non-loopback
    probe_window_s: float = 1.0             # wait for hub evidence on a candidate
    rediscover_min_s: float = 5.0
    rediscover_max_s: float = 120.0
    keepalive_s: int = 30
    confirm_timeout_s: float = 0.0          # >0: set_props waits for the state push
    discovery_settle_s: float = 0.3         # list_devices waits for retained burst
    client_id: str = ""                     # auto: unihome_xhub_<random>

    def __post_init__(self) -> None:
        self.mqtt_ports = tuple(self.mqtt_ports)
        self.http_ports = tuple(self.http_ports)
        self.validate()

    def validate(self) -> None:
        if self.host and (self.host.startswith("-") or not _HOST_RE.fullmatch(self.host)):
            raise ValueError("invalid host: expected bare hostname or IP literal")
        if not all(_port_ok(p) for p in self.mqtt_ports + self.http_ports):
            raise ValueError("invalid port list")
        for name in ("topic_prefix", "discovery_prefix"):
            if not _TOKEN_RE.fullmatch(getattr(self, name)):
                raise ValueError(f"invalid {name}: use 1..64 of A-Z a-z 0-9 _ -")
        if self.stok and not _STOK_RE.fullmatch(self.stok):
            raise ValueError("invalid stok")
        if len(self.username) > 128 or len(self.password) > 256:
            raise ValueError("username/password too long")
        for name in ("http_timeout_s", "probe_connect_timeout_s", "connect_timeout_s",
                     "probe_window_s", "rediscover_min_s", "rediscover_max_s"):
            if not getattr(self, name) > 0:
                raise ValueError(f"{name} must be > 0")
        if not 5 <= self.keepalive_s <= 600:
            raise ValueError("keepalive_s out of range")

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "XhubConfig":
        """Build from a (possibly empty) options dict; unknown keys are ignored."""
        data = data or {}
        names = {f for f in cls.__dataclass_fields__}
        kw = {k: v for k, v in data.items() if k in names}
        for k in ("mqtt_ports", "http_ports"):
            if k in kw and isinstance(kw[k], (list, tuple)):
                kw[k] = tuple(kw[k])
        return cls(**kw)
