"""Configuration for the xiaomihub link channel. Every field has a default."""
from __future__ import annotations

import asyncio
import json
import os
import stat
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from unihome.transports._common import is_loopback_host, is_strict_int, is_valid_port, validate_host_hint

DEFAULT_SOCKET_PATHS = ("/var/run/xiaomihub/link.sock", "/tmp/xiaomihub/link.sock")
DEFAULT_TCP_PORT = 18089
_MAX_LINK_CONFIG_BYTES = 65_536
LOCAL_LINK_CANDIDATES: tuple[str, ...] = (
    "~/Services/xiaomihub/data/local/unihome-link.json",
    "~/.local/share/xiaomihub/local/unihome-link.json",
    "/data/local/unihome-link.json",
    "/var/lib/xiaomihub/data/local/unihome-link.json",
)


def _valid_socket_path(p: Any) -> bool:
    return (
        isinstance(p, str)
        and p.startswith("/")
        and "\x00" not in p
        and len(p.encode("utf-8")) <= 103
    )


def _read_json_file_bounded(path: Path, max_bytes: int = _MAX_LINK_CONFIG_BYTES) -> Any:
    """Read a regular non-symlink JSON file up to ``max_bytes`` without blocking on FIFOs."""
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    fd = os.open(path, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
            return None
        chunks: list[bytes] = []
        total = 0
        limit = max_bytes + 1
        while total < limit:
            chunk = os.read(fd, min(16_384, limit - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > max_bytes:
                return None
    finally:
        os.close(fd)
    return json.loads(b"".join(chunks).decode("utf-8"))


def discover_local_link_config(config_path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """Auto-discover local xiaomihub ``local/unihome-link.json`` or env shared credentials."""
    out: dict[str, Any] = {}
    env_key = os.environ.get("XIAOMIHUB_LINK_KEY", "").strip()
    if 0 < len(env_key) <= 256:
        out["key"] = env_key

    candidates: list[Path] = []
    if config_path:
        candidates.append(Path(config_path).expanduser())
    env_cfg = os.environ.get("XIAOMIHUB_LINK_CONFIG", "").strip()
    if env_cfg:
        candidates.append(Path(env_cfg).expanduser())
    for raw in LOCAL_LINK_CANDIDATES:
        candidates.append(Path(raw).expanduser())

    seen: set[str] = set()
    for path in candidates:
        key_s = str(path)
        if key_s in seen:
            continue
        seen.add(key_s)
        try:
            doc = _read_json_file_bounded(path, _MAX_LINK_CONFIG_BYTES)
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(doc, dict) or doc.get("enabled", True) is False:
            continue
        raw_key = doc.get("key")
        if "key" not in out and isinstance(raw_key, str):
            k = raw_key.strip()
            if 0 < len(k) <= 256:
                out["key"] = k
        raw_sock = doc.get("socket_path")
        if _valid_socket_path(raw_sock):
            out["socket_path"] = raw_sock
        raw_port = doc.get("tcp_port")
        if is_strict_int(raw_port) and is_valid_port(raw_port, min_port=1):
            out["tcp_port"] = int(raw_port)
        break
    return out


async def async_discover_local_link_config(
    config_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Run :func:`discover_local_link_config` off the event loop."""
    return await asyncio.to_thread(discover_local_link_config, config_path)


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
        if not is_valid_port(self.tcp_port, min_port=0):
            raise ValueError("invalid tcp_port")
        validate_host_hint(self.host, error_msg="invalid link host")
        for p in self.socket_paths:
            if not _valid_socket_path(p):
                raise ValueError("socket paths must be absolute and <= 103 UTF-8 bytes")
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

    def with_local_discovery(
        self, config_path: str | os.PathLike[str] | None = None
    ) -> LinkConfig:
        """Return a copy enriched with local ``unihome-link.json`` handshake settings if unconfigured."""
        if not self.enabled or self.key or (self.host and not is_loopback_host(self.host)):
            return self
        disc = discover_local_link_config(config_path)
        if not disc:
            return self
        new_key = disc.get("key", self.key)
        new_port = disc.get("tcp_port", self.tcp_port) if self.tcp_port == DEFAULT_TCP_PORT else self.tcp_port
        sock = disc.get("socket_path")
        if sock and sock not in self.socket_paths:
            new_socks = (sock, *self.socket_paths)
        else:
            new_socks = self.socket_paths
        return replace(self, key=new_key, tcp_port=new_port, socket_paths=new_socks)

    async def async_with_local_discovery(
        self, config_path: str | os.PathLike[str] | None = None
    ) -> LinkConfig:
        """Async variant of :meth:`with_local_discovery` that performs file I/O off the event loop."""
        if not self.enabled or self.key or (self.host and not is_loopback_host(self.host)):
            return self
        return await asyncio.to_thread(self.with_local_discovery, config_path)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None, *, auto_discover: bool = True) -> LinkConfig:
        """Build from ``link_<field>`` keys of a shared options dict; others are ignored."""
        data = data or {}
        names = set(cls.__dataclass_fields__)
        kw: dict[str, Any] = {}
        for k, v in data.items():
            name = k[5:] if isinstance(k, str) and k.startswith("link_") else ""
            if name in names:
                kw[name] = tuple(v) if name == "socket_paths" and isinstance(v, (list, tuple)) else v
        host_hint = str(kw.get("host") or data.get("host") or "").strip()
        if (
            auto_discover
            and data.get("link_auto_discover", True) is not False
            and kw.get("enabled", True) is not False
            and not kw.get("key")
            and (not host_hint or is_loopback_host(host_hint))
        ):
            disc = discover_local_link_config(data.get("link_config_path"))
            if disc.get("key"):
                kw["key"] = disc["key"]
            if "tcp_port" not in kw and disc.get("tcp_port"):
                kw["tcp_port"] = disc["tcp_port"]
            sock = disc.get("socket_path")
            if "socket_paths" not in kw and sock:
                kw["socket_paths"] = (sock, *(p for p in DEFAULT_SOCKET_PATHS if p != sock))
        return cls(**kw)
