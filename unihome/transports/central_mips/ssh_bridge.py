"""SSH-assisted direct fast-link to a Xiaomi hardware central hub (e.g. RD08 / OpenWrt).

When the user has SSH access to a hardware central hub router, UniHome can connect
directly to the hub's internal loopback MIPS broker (typically plaintext ``127.0.0.1:1883``
or ``127.0.0.1:18883``) without flash writes on the router:

* ``ssh_tunnel`` (default, zero router binaries/files): persistent ``ssh -N -L`` local
  loopback forward with ``TCP_NODELAY``, bypassing external mTLS handshake and cert expiry.
* ``lan_direct`` (opt-in plaintext LAN stream, lowest CPU/latency on ARM routers): launches
  an ephemeral RAM-only ``socat`` relay over SSH (no files written to router flash, stops
  automatically when SSH closes or the router reboots).

Security invariants:
* Host, user, port, and key path are strictly validated (no option injection).
* Passwords never appear in argv, logs, or repr (read by an ephemeral 0700 ``SSH_ASKPASS`` script from a 0600 file that is deleted after auth).
* Never auto-probes without explicit user-configured host.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import os
import re
import shlex
import socket
import stat
import sys
import tempfile
import threading
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, fields
from typing import Any

from unihome.net.engine import (
    finish_cleanup,
    format_host_port,
    kill_process,
    tcp_probe,
    validate_host,
)
from unihome.transports._common import is_strict_int, is_valid_port

_LOG = logging.getLogger(__name__)

_USER_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}$")
_VALID_MODES = ("ssh_tunnel", "lan_direct")
_MIPS_LOOPBACK_CANDIDATES = (1883, 8884, 18883, 8883)
_PLAINTEXT_PORTS = frozenset({1883, 8884})

_PROBE_CMD = (
    "echo MODEL=$(uci -q get misc.hardware.model 2>/dev/null || "
    "tr -d '\\0' </proc/device-tree/model 2>/dev/null || uname -m); "
    "echo PORTS=$("
    "{ ss -lnt 2>/dev/null || netstat -lnt 2>/dev/null; } | "
    "awk '/127\\.0\\.0\\.1:|0\\.0\\.0\\.0:|:::/ {print $4}' | tr '\\n' ','); "
    "echo SOCAT=$(command -v socat >/dev/null 2>&1 && echo 1 || echo 0); "
    "echo PYTHON3=$(command -v python3 >/dev/null 2>&1 && echo 1 || echo 0); "
    "echo CENTRAL=$(pgrep -f '[c]entral_service|[m]iot_central|[m]osquitto' >/dev/null 2>&1 && echo 1 || echo 0)"
)


class CentralSshError(Exception):
    """SSH fast-link configuration, probe, or tunnel failure."""


def validate_user(user: str) -> str:
    u = str(user or "root").strip() or "root"
    if u.startswith("-") or not _USER_RE.fullmatch(u):
        raise ValueError("invalid ssh user")
    return u


def validate_port(port: int, *, allow_zero: bool = False) -> int:
    lo = 0 if allow_zero else 1
    if not is_valid_port(port, min_port=lo):
        if is_strict_int(port):
            raise ValueError("port out of range")
        raise ValueError("invalid port")
    return port


@dataclass(slots=True)
class CentralSshConfig:
    enabled: bool = False
    host: str = ""
    port: int = 22
    user: str = "root"
    key_path: str = ""
    password: str = field(default="", repr=False)
    mode: str = "ssh_tunnel"         # "ssh_tunnel" | "lan_direct"
    remote_port: int = 0             # 0 = auto-detect (prefers plaintext 1883/8884, else 18883/8883)
    lan_port: int = 18889            # used only when mode == "lan_direct"
    plaintext: bool = True
    connect_timeout: float = 8.0
    # Host-key store owned by UniHome (HA: <config>/.storage/...). Empty = ssh's default
    # ~/.ssh/known_hosts, which is often missing or not writable inside the HA container; then
    # ``accept-new`` cannot record the key and every connection trusts whatever key it is shown.
    known_hosts: str = ""

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any] | None) -> CentralSshConfig:
        if not isinstance(raw, Mapping):
            return cls()
        names = {f.name for f in fields(cls)}
        kw: dict[str, Any] = {}
        for k, v in raw.items():
            if k not in names or v is None:
                continue
            kw[k] = v
        cfg = cls(**kw)
        cfg.mode = cfg.mode if cfg.mode in _VALID_MODES else "ssh_tunnel"
        return cfg

    def validated(self) -> CentralSshConfig:
        host = validate_host(self.host)
        user = validate_user(self.user)
        port = validate_port(self.port)
        rport = validate_port(self.remote_port, allow_zero=True)
        lport = validate_port(self.lan_port)
        mode = self.mode if self.mode in _VALID_MODES else "ssh_tunnel"
        kp = str(self.key_path or "").strip()
        if kp.startswith("-"):
            raise ValueError("invalid key_path")
        kh = str(self.known_hosts or "").strip()
        if kh and (not os.path.isabs(kh) or any(c in kh for c in '\r\n"')):
            raise ValueError("invalid known_hosts path")
        raw_to = self.connect_timeout
        if isinstance(raw_to, bool):
            eff_to = 8.0
        else:
            try:
                f_to = float(raw_to)
            except (TypeError, ValueError):
                eff_to = 8.0
            else:
                eff_to = max(2.0, min(f_to, 30.0)) if math.isfinite(f_to) else 8.0
        return CentralSshConfig(
            enabled=bool(self.enabled),
            host=host,
            port=port,
            user=user,
            key_path=kp,
            password=str(self.password or ""),
            mode=mode,
            remote_port=rport,
            lan_port=lport,
            plaintext=bool(self.plaintext),
            connect_timeout=eff_to,
            known_hosts=kh,
        )


@dataclass(slots=True)
class CentralSshProbe:
    reachable: bool
    host: str
    model: str = ""
    ports: list[int] = field(default_factory=list)
    local_mips_port: int = 0
    plaintext_available: bool = False
    has_socat: bool = False
    has_python3: bool = False
    central_running: bool = False
    lan_direct_open: bool = False
    recommended_mode: str = "ssh_tunnel"
    error: str = ""
    legacy_rsa: bool = False  # hub requires legacy ssh-rsa fallback (old dropbear)

    def to_dict(self) -> dict[str, Any]:
        return {
            "reachable": self.reachable,
            "host": self.host,
            "model": self.model,
            "ports": list(self.ports),
            "local_mips_port": self.local_mips_port,
            "plaintext_available": self.plaintext_available,
            "has_socat": self.has_socat,
            "has_python3": self.has_python3,
            "central_running": self.central_running,
            "lan_direct_open": self.lan_direct_open,
            "recommended_mode": self.recommended_mode,
            "error": self.error,
        }


def parse_probe_output(
    host: str,
    stdout: str,
    *,
    lan_port: int = 0,
    lan_direct_open: bool = False,
) -> CentralSshProbe:
    """Parse output of ``_PROBE_CMD`` into a structured probe result."""
    kv: dict[str, str] = {}
    for line in (stdout or "").splitlines():
        k, sep, v = line.partition("=")
        if sep:
            kv[k.strip()] = v.strip()
    found_ports: set[int] = set()
    for token in kv.get("PORTS", "").split(","):
        token = token.strip()
        if not token:
            continue
        _, _, tail = token.rpartition(":")
        if tail.isascii() and tail.isdigit():
            p = int(tail)
            if is_valid_port(p):
                found_ports.add(p)
    best_port = 0
    for cand in _MIPS_LOOPBACK_CANDIDATES:
        if cand in found_ports:
            best_port = cand
            break
    plaintext = best_port in _PLAINTEXT_PORTS
    has_socat = kv.get("SOCAT") == "1"
    has_python3 = kv.get("PYTHON3") == "1"
    central_running = kv.get("CENTRAL") == "1"
    direct_ok = bool(lan_direct_open or (lan_port > 0 and lan_port in found_ports))
    rec_mode = "lan_direct" if (direct_ok or (has_socat and plaintext)) else "ssh_tunnel"
    return CentralSshProbe(
        reachable=True,
        host=host,
        model=kv.get("MODEL", "")[:80],
        ports=sorted(p for p in found_ports if p in _MIPS_LOOPBACK_CANDIDATES or p in (54322, 1883, 8883, 18883)),
        local_mips_port=best_port,
        plaintext_available=plaintext,
        has_socat=has_socat,
        has_python3=has_python3,
        central_running=central_running,
        lan_direct_open=direct_ok,
        recommended_mode=rec_mode,
    )


def lan_direct_command(lan_port: int, remote_port: int) -> str:
    """Remote shell command for the ``lan_direct`` socat relay.

    The relay forwards the hub's unauthenticated plaintext MIPS broker, so it only accepts the
    address this SSH session comes from (``$SSH_CLIENT``, set by OpenSSH and dropbear). Without
    ``range=`` every LAN, guest-Wi-Fi or WAN client that reaches the router could control every
    device. No client address means no relay (exit 97)."""
    if isinstance(lan_port, bool) or isinstance(remote_port, bool):
        raise ValueError("port cannot be bool")
    lp = validate_port(int(lan_port))
    rp = validate_port(int(remote_port))
    return (
        'c="${SSH_CLIENT%% *}"; c="${c#::ffff:}"; '
        '[ -n "$c" ] || exit 97; '
        'case "$c" in '
        '*:*) c="${c%%%*}"; r="[$c]/128"; '
        f"exec socat TCP6-LISTEN:{lp},reuseaddr,fork,nodelay,range=$r "
        f"TCP:127.0.0.1:{rp},nodelay;; "
        '*) r="$c/32";; '
        "esac; "
        f"exec socat TCP-LISTEN:{lp},reuseaddr,fork,nodelay,range=$r "
        f"TCP:127.0.0.1:{rp},nodelay"
    )


def _pick_free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _askpass_dir() -> str | None:
    """Return '/dev/shm' on Linux when writable and executable (not mounted noexec), else None."""
    if not sys.platform.startswith("linux"):
        return None
    if not (os.path.isdir("/dev/shm") and os.access("/dev/shm", os.W_OK | os.X_OK)):
        return None
    st_vfs = getattr(os, "statvfs", None)
    if callable(st_vfs):
        try:
            if st_vfs("/dev/shm").f_flag & getattr(os, "ST_NOEXEC", 8):
                return None
        except OSError:
            return None
    return "/dev/shm"


def _make_askpass(
    password: str,
    holder: list[str] | None = None,
    *,
    cancel_event: threading.Event | None = None,
) -> tuple[str, dict[str, str]]:
    """Create an ephemeral SSH_ASKPASS script that reads the password from a 0600 file.

    The password is never in ``ssh``'s environment (readable through ``/proc/<pid>/environ``
    by the same uid for the whole tunnel lifetime). It sits in ``<script>.pw`` (mode 0600), which
    ``_remove_askpass`` deletes as soon as authentication is over."""
    if cancel_event is not None and cancel_event.is_set():
        raise RuntimeError("ssh askpass cancelled")
    shm = _askpass_dir()
    try:
        fd, path = tempfile.mkstemp(prefix="uh-askpass-", dir=shm)
    except OSError:
        if shm is None:
            raise
        fd, path = tempfile.mkstemp(prefix="uh-askpass-")
    if holder is not None:
        holder.append(path)
    pw_path = path + ".pw"
    try:
        if cancel_event is not None and cancel_event.is_set():
            os.close(fd)
            raise RuntimeError("ssh askpass cancelled")
        try:
            pw_fd = os.open(pw_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                os.write(pw_fd, password.encode("utf-8") + b"\n")
            finally:
                os.close(pw_fd)
            os.fchmod(fd, stat.S_IRWXU)
            os.write(fd, f"#!/bin/sh\nexec cat -- {shlex.quote(pw_path)}\n".encode())
        finally:
            os.close(fd)
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("ssh askpass cancelled")
    except BaseException:
        _remove_askpass(path)
        raise
    env = dict(os.environ)
    env.pop("UNIHOME_SSH_PASS", None)
    env["SSH_ASKPASS"] = path
    env["SSH_ASKPASS_REQUIRE"] = "force"
    env["DISPLAY"] = env.get("DISPLAY") or "none"
    return path, env


def _ensure_known_hosts_dir(known_hosts: str) -> None:
    """Create parent directory for ``known_hosts`` (mode 0700) if configured."""
    if known_hosts:
        parent = os.path.dirname(known_hosts)
        if parent:
            with contextlib.suppress(OSError):
                os.makedirs(parent, mode=0o700, exist_ok=True)


def _prepare_ssh_env(
    password: str,
    known_hosts: str,
    holder: list[str] | None = None,
    *,
    cancel_event: threading.Event | None = None,
) -> dict[str, str] | None:
    """Prepare ``known_hosts`` parent dir and optional ``SSH_ASKPASS`` in a single worker thread hop."""
    _ensure_known_hosts_dir(known_hosts)
    if password:
        if cancel_event is None:
            return _make_askpass(password, holder)[1]
        if cancel_event.is_set():
            return None
        try:
            path, env = _make_askpass(password, holder, cancel_event=cancel_event)
        except TypeError as exc:
            if "cancel_event" not in str(exc):
                raise
            path, env = _make_askpass(password, holder)
        if cancel_event.is_set():
            _remove_askpass(path)
            return None
        return env
    return None


def _remove_askpass(path: str) -> None:
    """Delete the askpass script and its password file (both best effort)."""
    for p in (path + ".pw", path):
        with contextlib.suppress(OSError):
            os.unlink(p)


# ssh's own wording when it cannot agree on a host key or signature algorithm with an old
# dropbear hub that only offers ssh-rsa.
_LEGACY_RSA_MARKERS = ("no matching host key type", "no mutual signature", "no hostkey alg")


def needs_legacy_rsa(stderr: str) -> bool:
    low = (stderr or "").lower()
    return any(m in low for m in _LEGACY_RSA_MARKERS)


def _base_ssh_argv(cfg: CentralSshConfig, *, legacy_rsa: bool = False) -> list[str]:
    """ssh argv prefix. ``legacy_rsa`` re-enables ``ssh-rsa`` (SHA-1) for old dropbear hubs;
    used only to retry when a modern handshake fails, never as the default."""
    argv = [
        "ssh",
        "-T",
        "-p", str(cfg.port),
        "-o", f"ConnectTimeout={max(1, int(cfg.connect_timeout)) if (not isinstance(cfg.connect_timeout, bool) and isinstance(cfg.connect_timeout, (int, float)) and math.isfinite(cfg.connect_timeout) and cfg.connect_timeout >= 1) else 8}",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "IPQoS=lowdelay",
    ]
    if cfg.known_hosts:
        # quoted for paths with spaces; "%" would otherwise be read as an ssh token
        argv += ["-o", 'UserKnownHostsFile="{}"'.format(cfg.known_hosts.replace("%", "%%"))]
    if legacy_rsa:
        argv += [
            "-o", "HostKeyAlgorithms=+ssh-rsa",
            "-o", "PubkeyAcceptedAlgorithms=+ssh-rsa",
        ]
    argv += [
        "-o", "ServerAliveInterval=15",
        "-o", "ServerAliveCountMax=3",
    ]
    if cfg.key_path:
        argv += ["-i", cfg.key_path, "-o", "IdentitiesOnly=yes"]
    if not cfg.password:
        argv += ["-o", "BatchMode=yes"]
    elif not cfg.key_path:
        argv += [
            "-o", "PubkeyAuthentication=no",
            "-o", "PreferredAuthentications=password,keyboard-interactive",
        ]
    return argv


CmdRunner = Callable[[list[str], dict[str, str] | None, float], Awaitable[tuple[int, str, str]]]


async def _default_runner(argv: list[str], env: dict[str, str] | None, timeout: float) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except BaseException:
        await finish_cleanup(kill_process(proc))
        raise
    return proc.returncode or 0, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


def _lan_direct_probe(host: str, lan_port: int) -> CentralSshProbe:
    return CentralSshProbe(
        reachable=True,
        host=host,
        local_mips_port=lan_port,
        plaintext_available=True,
        central_running=True,
        lan_direct_open=True,
        recommended_mode="lan_direct",
    )


async def probe_central_ssh(
    config: CentralSshConfig | Mapping[str, Any],
    *,
    runner: CmdRunner = _default_runner,
    direct_probe_fn: Callable[[str, int, float], Awaitable[bool]] | None = None,
) -> CentralSshProbe:
    """Read-only SSH inspection of a hardware central hub router."""
    cfg = (config if isinstance(config, CentralSshConfig) else CentralSshConfig.from_dict(config)).validated()
    probe_fn = direct_probe_fn if direct_probe_fn is not None else (_probe_tcp_open if runner is _default_runner else None)
    lan_open = (
        await probe_fn(cfg.host, cfg.lan_port, min(0.6, cfg.connect_timeout))
        if (probe_fn is not None and cfg.lan_port > 0)
        else False
    )
    argv = _base_ssh_argv(cfg) + [f"{cfg.user}@{cfg.host}", _PROBE_CMD]
    askpass_holder: list[str] = []
    askpass_cancel = threading.Event()
    env: dict[str, str] | None = None
    legacy = False
    try:
        if cfg.password or cfg.known_hosts:
            env = await asyncio.to_thread(
                _prepare_ssh_env,
                cfg.password,
                cfg.known_hosts,
                askpass_holder,
                cancel_event=askpass_cancel,
            )
        rc, out, err = await runner(argv, env, cfg.connect_timeout + 4.0)
        if rc != 0 and needs_legacy_rsa(err):
            # Old dropbear hub: retry once with ssh-rsa re-enabled.
            legacy = True
            argv = _base_ssh_argv(cfg, legacy_rsa=True) + [f"{cfg.user}@{cfg.host}", _PROBE_CMD]
            rc, out, err = await runner(argv, env, cfg.connect_timeout + 4.0)
    except TimeoutError:
        return _lan_direct_probe(cfg.host, cfg.lan_port) if lan_open else CentralSshProbe(
            reachable=False, host=cfg.host, error="SSH timeout",
        )
    except OSError as exc:
        return _lan_direct_probe(cfg.host, cfg.lan_port) if lan_open else CentralSshProbe(
            reachable=False, host=cfg.host, error=f"SSH error: {type(exc).__name__}",
        )
    finally:
        askpass_cancel.set()
        if askpass_holder:
            await asyncio.to_thread(_remove_askpass, askpass_holder[0])
    if rc != 0:
        if lan_open:
            return _lan_direct_probe(cfg.host, cfg.lan_port)
        msg = (err or out).strip().splitlines()[:1]
        return CentralSshProbe(reachable=False, host=cfg.host, error=(msg[0][:160] if msg else f"SSH exit {rc}"))
    result = parse_probe_output(cfg.host, out, lan_port=cfg.lan_port, lan_direct_open=lan_open)
    result.legacy_rsa = legacy
    return result


async def _wait_tcp_open(host: str, port: int, timeout: float, proc: Any = None) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    delay = 0.03
    while loop.time() < deadline:
        if proc is not None and proc.returncode is not None:
            raise CentralSshError(f"ssh bridge exited early (rc={proc.returncode})")
        if await tcp_probe(host, port, timeout=0.5) is not None:
            return
        await asyncio.sleep(delay)
        delay = min(0.12, delay * 2.0)
    raise CentralSshError(
        f"fast-link endpoint {format_host_port(host, port)} did not open within {timeout:.1f}s"
    )


async def _probe_tcp_open(host: str, port: int, timeout: float = 0.4) -> bool:
    """Fast single-attempt TCP connect probe (returns True if endpoint accepts TCP)."""
    return await tcp_probe(host, port, timeout=timeout) is not None


class CentralSshBridge:
    """Manages one persistent SSH tunnel or RAM-only LAN fast-link to a hardware central hub."""

    def __init__(
        self,
        config: CentralSshConfig | Mapping[str, Any],
        *,
        probe_fn: Callable[[CentralSshConfig], Awaitable[CentralSshProbe]] | None = None,
        spawn_fn: Callable[..., Awaitable[Any]] | None = None,
        wait_fn: Callable[[str, int, float, Any], Awaitable[None]] | None = None,
        direct_probe_fn: Callable[[str, int, float], Awaitable[bool]] | None = None,
    ) -> None:
        raw = config if isinstance(config, CentralSshConfig) else CentralSshConfig.from_dict(config)
        self.config = raw
        self._probe_fn = probe_fn or probe_central_ssh
        self._spawn_fn = spawn_fn
        self._wait_fn = wait_fn or _wait_tcp_open
        if direct_probe_fn is not None:
            self._direct_probe_fn = direct_probe_fn
        elif probe_fn is None and spawn_fn is None:
            self._direct_probe_fn = _probe_tcp_open
        else:
            self._direct_probe_fn = None
        self._proc: Any = None
        self._askpass: str | None = None
        self._legacy_rsa = False
        self._cached_probe: tuple[tuple[str, int, str], int, bool, bool] | None = None
        self.last_probe: CentralSshProbe | None = None
        self._err_tail = ""
        self._err_task: asyncio.Task[None] | None = None
        self.endpoint: tuple[str, int] | None = None
        self.remote_port: int = 0
        self.use_tls: bool = False
        self.active_mode: str = ""

    @property
    def running(self) -> bool:
        return self.endpoint is not None and (self._proc is None or self._proc.returncode is None)

    async def start(self) -> tuple[str, int]:
        """Bring up the fast-link and return ``(host, port)`` for ``MqttClient``."""
        if self.running and self.endpoint is not None:
            return self.endpoint
        await self.stop()
        cfg = self.config.validated()
        remote_port = cfg.remote_port
        plaintext = cfg.plaintext
        mode = cfg.mode
        if remote_port != 0 and remote_port not in _PLAINTEXT_PORTS:
            plaintext = False
        if not plaintext and mode == "lan_direct":
            mode = "ssh_tunnel"
        if (
            mode == "lan_direct"
            and plaintext
            and cfg.lan_port > 0
            and self._direct_probe_fn is not None
            and await self._direct_probe_fn(cfg.host, cfg.lan_port, min(1.5, cfg.connect_timeout))
        ):
            # Router-side iptables/listener direct bridge is already open: zero SSH process needed.
            self.remote_port = remote_port or 8884
            self.use_tls = False
            self.active_mode = "lan_direct"
            self.endpoint = (cfg.host, cfg.lan_port)
            _LOG.info("central_ssh fast-link ready (lan_direct -> %s:%d, tls=False, direct)", cfg.host, cfg.lan_port)
            return self.endpoint
        used_cached_probe = False
        probe_key = (cfg.host, cfg.port, cfg.user)
        if remote_port == 0:
            cached = self._cached_probe
            if cached is not None and cached[0] == probe_key:
                _, remote_port, cached_plain, cached_socat = cached
                plaintext = cached_plain if cfg.plaintext else False
                if mode == "lan_direct" and not cached_socat:
                    mode = "ssh_tunnel"
                used_cached_probe = True
            else:
                probe = await self._probe_fn(cfg)
                if not probe.reachable:
                    raise CentralSshError(probe.error or "router SSH unreachable")
                self.last_probe = probe
                if mode == "lan_direct" and plaintext and probe.lan_direct_open and cfg.lan_port > 0:
                    self.remote_port = 8884
                    self.use_tls = False
                    self.active_mode = "lan_direct"
                    self.endpoint = (cfg.host, cfg.lan_port)
                    _LOG.info("central_ssh fast-link ready (lan_direct -> %s:%d, tls=False, direct)", cfg.host, cfg.lan_port)
                    return self.endpoint
                remote_port = probe.local_mips_port or 18883
                self._legacy_rsa = self._legacy_rsa or bool(getattr(probe, "legacy_rsa", False))
                self._cached_probe = (probe_key, remote_port, bool(probe.plaintext_available), bool(probe.has_socat))
                plaintext = probe.plaintext_available if cfg.plaintext else False
                if mode == "lan_direct" and not probe.has_socat:
                    mode = "ssh_tunnel"
        self.remote_port = remote_port
        self.use_tls = not plaintext
        self.active_mode = mode

        def build_argv(legacy: bool) -> tuple[list[str], str, int]:
            if mode == "lan_direct":
                # RAM-only socat forwarder on router: dies immediately when SSH closes, zero flash writes.
                remote_cmd = lan_direct_command(cfg.lan_port, remote_port)
                return (
                    _base_ssh_argv(cfg, legacy_rsa=legacy) + [f"{cfg.user}@{cfg.host}", remote_cmd],
                    cfg.host,
                    cfg.lan_port,
                )
            return (
                _base_ssh_argv(cfg, legacy_rsa=legacy) + [
                    "-N",
                    "-o", "ExitOnForwardFailure=yes",
                    "-L", f"127.0.0.1:{local_port}:127.0.0.1:{remote_port}",
                    f"{cfg.user}@{cfg.host}",
                ],
                "127.0.0.1",
                local_port,
            )

        local_port = _pick_free_loopback_port() if mode != "lan_direct" else 0
        askpass_holder: list[str] = []
        askpass_cancel = threading.Event()
        env: dict[str, str] | None = None
        try:
            if cfg.password or cfg.known_hosts:
                env = await asyncio.to_thread(
                    _prepare_ssh_env,
                    cfg.password,
                    cfg.known_hosts,
                    askpass_holder,
                    cancel_event=askpass_cancel,
                )
                if askpass_holder:
                    self._askpass = askpass_holder[0]
            legacy = self._legacy_rsa
            while True:
                argv, target_host, target_port = build_argv(legacy)
                try:
                    await self._launch(argv, env, target_host, target_port, cfg.connect_timeout)
                    break
                except CentralSshError:
                    # A modern handshake that an old dropbear hub rejects: retry once with ssh-rsa.
                    if legacy or not needs_legacy_rsa(await self._stderr_text()):
                        if used_cached_probe:
                            self._cached_probe = None
                            self.last_probe = None
                        raise
                    legacy = True
                    self._legacy_rsa = True
                    await self._kill_proc()
        except BaseException:
            if used_cached_probe:
                self._cached_probe = None
                self.last_probe = None
            if askpass_holder and not self._askpass:
                self._askpass = askpass_holder[0]
            await self.stop()
            raise
        finally:
            askpass_cancel.set()
            ap = self._askpass or (askpass_holder[0] if askpass_holder else None)
            self._askpass = None
            if ap:
                await asyncio.to_thread(_remove_askpass, ap)
        self.endpoint = (target_host, target_port)
        _LOG.info(
            "central_ssh fast-link ready (%s -> %s:%d, tls=%s)",
            mode, target_host, target_port, self.use_tls,
        )
        return self.endpoint

    async def _launch(self, argv: list[str], env: dict[str, str] | None, host: str, port: int, timeout: float) -> None:
        self._err_tail = ""
        if self._spawn_fn is not None:
            self._proc = await self._spawn_fn(argv, env)
        else:
            self._proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
        stream = getattr(self._proc, "stderr", None)
        if stream is not None and callable(getattr(stream, "read", None)):
            self._err_task = asyncio.create_task(self._drain_stderr(stream))
        await self._wait_fn(host, port, timeout, self._proc)

    async def _drain_stderr(self, stream: Any) -> None:
        """Keep the last 2 KB of ssh's stderr and discard the rest, so the pipe never fills."""
        with contextlib.suppress(Exception):
            while chunk := await stream.read(1024):
                self._err_tail = (self._err_tail + chunk.decode("utf-8", "replace"))[-2048:]

    async def _stderr_text(self) -> str:
        task = self._err_task
        if task is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(asyncio.shield(task), 1.0)
        return self._err_tail

    async def _kill_proc(self) -> None:
        proc, self._proc = self._proc, None
        task, self._err_task = self._err_task, None
        # once detached from self, a cancelled wait would leave the process running
        await finish_cleanup(self._reap(proc, task))

    @staticmethod
    async def _reap(proc: Any, task: asyncio.Task[None] | None) -> None:
        await kill_process(proc)
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    async def stop(self) -> None:
        self.endpoint = None
        ap, self._askpass = self._askpass, None
        try:
            if ap:
                await asyncio.to_thread(_remove_askpass, ap)
        finally:
            await self._kill_proc()
