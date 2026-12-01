"""Configuration for the xiaomihub link channel. Every field has a default."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

DEFAULT_SOCKET_PATHS = ("/var/run/xiaomihub/link.sock", "/tmp/xiaomihub/link.sock")
DEFAULT_TCP_PORT = 18089
_HOST_RE = re.compile(r"^(?:\[[0-9A-Fa-f:]+\]|[A-Za-z0-9._-]{1,253})$")


@dataclass(slots=True)
class LinkConfig:
    enabled: bool = True
    socket_paths: tuple[str, ...] = DEFAULT_SOCKET_PATHS   # same-host Unix sockets, tried first
    tcp_port: int = DEFAULT_TCP_PORT
    tcp_loopback: bool = True                # also try 127.0.0.1:tcp_port
    host: str = ""                           # LAN host hint (defaults to XhubConfig.host)
    follow_mqtt_host: bool = True            # try the host the MQTT fallback found the hub on
    key: str = field(default="", repr=False) # shared secret; required by servers on TCP
    connect_timeout_s: float = 1.0
    request_timeout_s: float = 3.0
    keepalive_s: float = 15.0
    first_wait_s: float = 0.5                # start(): how long the link may take before MQTT starts
    failover_grace_s: float = 3.0            # keep devices "online" this long while switching channel
    reconnect_min_s: float = 0.2
    reconnect_max_s: float = 30.0

    def __post_init__(self) -> None:
        self.socket_paths = tuple(self.socket_paths)
        self.validate()

    def validate(self) -> None:
        if not (isinstance(self.tcp_port, int) and not isinstance(self.tcp_port, bool)
                and 0 <= self.tcp_port <= 65535):
            raise ValueError("invalid tcp_port")
        if self.host and (self.host.startswith("-") or not _HOST_RE.fullmatch(self.host)):
            raise ValueError("invalid link host")
        for p in self.socket_paths:
            if not isinstance(p, str) or not p.startswith("/") or "\x00" in p or len(p) > 104:
                raise ValueError("socket paths must be absolute and < 104 chars")
        if len(self.key) > 256:
            raise ValueError("key too long")
        for name in ("connect_timeout_s", "request_timeout_s", "reconnect_min_s", "reconnect_max_s"):
            if not getattr(self, name) > 0:
                raise ValueError(f"{name} must be > 0")
        if self.keepalive_s < 0 or self.first_wait_s < 0 or self.failover_grace_s < 0:
            raise ValueError("negative timing")

    @property
    def key_bytes(self) -> bytes:
        return self.key.encode("utf-8")

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "LinkConfig":
        """Build from ``link_<field>`` keys of a shared options dict; others are ignored."""
        data = data or {}
        names = set(cls.__dataclass_fields__)
        kw: dict[str, Any] = {}
        for k, v in data.items():
            name = k[5:] if isinstance(k, str) and k.startswith("link_") else ""
            if name in names:
                kw[name] = tuple(v) if name == "socket_paths" and isinstance(v, (list, tuple)) else v
        return cls(**kw)
