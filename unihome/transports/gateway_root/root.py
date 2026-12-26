"""Plan and (explicitly gated) enable shell access on a gateway or router.

Rooting a device is a user action with real risk, so this module is built
around a hard safety gate:

* :meth:`RootManager.plan` is pure and does no I/O - it returns the exact
  command plan for a device so a human can read it first.
* :meth:`RootManager.enable` defaults to ``dry_run=True`` and returns the plan
  without running anything. A real run requires BOTH ``dry_run=False`` and
  ``confirm == "I-UNDERSTAND"``; otherwise it is a no-op that echoes the plan.
* Nothing here is called on startup. The transport never roots a device by
  itself; a caller must drive this deliberately.

The command plans encode the *shape* of each vendor's rooting flow (protocol
facts derived clean-room from AlexxIT/XiaomiGateway3). They are
intentionally declarative data, not an exploit kit.
"""
from __future__ import annotations



import asyncio
import base64
import hashlib
import hmac
import logging
import re
import shlex
import socket
import threading
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol

from unihome.core.device_classify import AQARA_CAMERA_HUB_MODELS
from unihome.core.types import DeviceInfo
from unihome.net.engine import kill_process
from unihome.net.jsonwire import dumps_compact, loads
from unihome.transports._common import normalize_ip

from .shell import ShellResult, ShellRunner

_LOG = logging.getLogger(__name__)

CONFIRM_TOKEN = "I-UNDERSTAND"

TOKEN_PLACEHOLDER = "<token>"
_TOKEN_RE = re.compile(r"[0-9a-fA-F]{32}")
_PROC_NAME_RE = re.compile(r"[A-Za-z0-9_.-]{1,64}")
MOSQUITTO_LAUNCH_CMD = "mosquitto -d"
MGL03_TELNET_CMD = (
    "passwd -d $USER; riu_w 101e 53 3012 || echo enable > /sys/class/tty/tty/enable; telnetd"
)


def miio_system_command_password(did: str, mac: str, key: str) -> str:
    """Compute Xiaomi Gateway 3 `system_command` HMAC-SHA256 password from (did, mac, 16-char key)."""
    secret = hashlib.sha256(f"{did}{mac}{key}".encode()).hexdigest()
    dig = hmac.new(secret.encode(), msg=key.encode(), digestmod=hashlib.sha256).digest()
    return base64.b64encode(dig)[-16:].decode()
OPENMIIO_LAUNCH_CMD = (
    "/data/openmiio_agent miio mqtt cache central z3 --zigbee.tcp=8888 >/var/log/openmiio.log 2>&1 &"
)
OPENMIIO_NO_Z3_LAUNCH_CMD = (
    "/data/openmiio_agent miio mqtt cache central >/var/log/openmiio.log 2>&1 &"
)
Z3GATEWAY_LAUNCH_CMD = "/data/bin/Z3GatewayHost_MQTT -p /dev/ttyS2 -n 1 -b 115200 -d"
_MIIO_UDP_LOCK = threading.Lock()
_MIIO_UDP_ID = (int(time.time()) % 100_000_000) + 100


def _next_miio_udp_id() -> int:
    global _MIIO_UDP_ID
    with _MIIO_UDP_LOCK:
        _MIIO_UDP_ID = (_MIIO_UDP_ID % 2_000_000_000) + 1
        return _MIIO_UDP_ID
_PUBKEY_RE = re.compile(
    r"(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(256|384|521)|sk-ssh-ed25519@openssh\.com)"
    r" [A-Za-z0-9+/]+={0,3}( [A-Za-z0-9._@+-]{1,64})?"
)


def validate_ip(ip: str) -> str:
    """Return ``ip`` normalised if it is an IPv4/IPv6 literal, else raise ValueError."""
    if not isinstance(ip, str):
        raise ValueError("ip must be a string")
    norm = normalize_ip(ip)
    if norm is None:
        raise ValueError(f"invalid ip: {ip!r}")
    return norm


def validate_token(token: str) -> str:
    """A miIO token is exactly 32 hex characters; anything else is refused."""
    if not isinstance(token, str) or not _TOKEN_RE.fullmatch(token):
        raise ValueError("bad token: expected 32 hex characters")
    return token


def validate_pubkey(pubkey: str) -> str:
    """Accept a single-line OpenSSH public key; refuse anything else."""
    key = (pubkey or "").strip()
    if not _PUBKEY_RE.fullmatch(key):
        raise ValueError("bad public key: expected one OpenSSH public key line")
    return key


def guard_daemon_launch(
    process_name: str,
    launch_cmd: str,
    *,
    extra_names: Sequence[str] = (),
) -> str:
    """Guard *launch_cmd* with pidof/pgrep checks to avoid duplicate daemons."""
    names = [process_name, *extra_names]
    for name in names:
        if not isinstance(name, str) or not _PROC_NAME_RE.fullmatch(name):
            raise ValueError(f"bad process name: {name!r}")
    if not isinstance(launch_cmd, str) or not launch_cmd.strip():
        raise ValueError("launch_cmd must be non-empty")
    checks = [f"pidof {shlex.quote(n)} >/dev/null 2>&1" for n in names]
    checks.extend(f"pgrep -x {shlex.quote(n)} >/dev/null 2>&1" for n in names)
    bracket = f"[{process_name[0]}]{process_name[1:]}" if len(process_name) > 1 else process_name
    checks.append(f"pgrep -f {shlex.quote(bracket)} >/dev/null 2>&1")
    return f"({' || '.join(checks)}) || ({launch_cmd.strip()})"


class HostRunner(Protocol):
    """Runs one argv list on THIS host (never through a shell)."""

    async def run_argv(self, argv: Sequence[str], *, timeout: float = 30.0) -> ShellResult: ...


def _send_miio_udp_sync(ip: str, token: str, method: str, params_raw: str, timeout: float) -> ShellResult:
    from unihome.transports.miio_lan.protocol import (
        HELLO,
        PORT,
        Codec,
        decode_json,
        encode_request,
        parse_hello_reply,
    )

    try:
        params = loads(params_raw) if params_raw.strip() else []
    except ValueError:
        params = [params_raw]
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(max(1.0, min(float(timeout), 10.0)))
    try:
        sock.connect((ip, PORT))
        sock.send(HELLO)
        hello_data = sock.recv(4096)
        hello = parse_hello_reply(hello_data)
        if hello is None:
            return ShellResult(stdout="", stderr="miio UDP 54321: invalid hello reply", exit_code=1)
        codec = Codec(token)
        req = codec.pack(hello.did, hello.stamp, encode_request(_next_miio_udp_id(), method, params))
        sock.send(req)
        resp_data = sock.recv(65535)
        _did, _stamp, plain = codec.unpack(resp_data)
        reply = decode_json(plain)
        if isinstance(reply, dict) and "error" in reply:
            return ShellResult(stdout="", stderr=str(reply["error"]), exit_code=1)
        return ShellResult(stdout=dumps_compact(reply, ensure_ascii=False), stderr="", exit_code=0)
    except (TimeoutError, OSError, ValueError) as exc:
        return ShellResult(stdout="", stderr=f"miio UDP 54321 failed: {exc}", exit_code=1)
    finally:
        sock.close()


class LocalExecRunner:
    """Default :class:`HostRunner`: runs miIO commands natively via UDP 54321, else subprocess."""

    __slots__ = ()

    async def run_argv(self, argv: Sequence[str], *, timeout: float = 30.0) -> ShellResult:
        if (
            len(argv) == 9
            and argv[0] == "miiocli"
            and argv[1] == "miotdevice"
            and argv[2] == "--ip"
            and argv[4] == "--token"
            and argv[6] == "raw_command"
        ):
            return await asyncio.to_thread(
                _send_miio_udp_sync, argv[3], argv[5], argv[7], argv[8], timeout
            )
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError:
            return ShellResult(stdout="", stderr=f"{argv[0]}: not found", exit_code=127)
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except TimeoutError:
            await kill_process(proc, terminate_timeout=0.0)
            return ShellResult(stdout="", stderr="timed out", exit_code=124)
        except BaseException:
            await kill_process(proc, terminate_timeout=0.0)
            raise
        return ShellResult(
            stdout=out.decode("utf-8", "replace").strip(),
            stderr=err.decode("utf-8", "replace").strip(),
            exit_code=proc.returncode,
        )


@dataclass(frozen=True, slots=True)
class RootStep:
    """One step of a rooting plan.

    ``where == "device"``: ``command`` is a shell string run on the device shell.
    ``where == "host"``: ``argv`` runs on this host via exec (no shell);
    ``command`` is only its human-readable (redacted) form.
    """

    description: str
    command: str = ""          # empty = a manual/user step, not auto-runnable
    manual: bool = False       # user must do this physically / in the app
    where: Literal["host", "device"] = "device"
    argv: tuple[str, ...] = ()


@dataclass(slots=True)
class RootPlan:
    model_class: str
    method: str                # "telnet" | "ssh" | "manual"
    steps: list[RootStep] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    reaches_hub: bool = False  # router acting as central hub after root
    blockers: list[str] = field(default_factory=list)  # why a real run is refused

    @property
    def auto_runnable(self) -> bool:
        return self.method in ("telnet", "ssh") and any(
            (s.command or s.argv) and not s.manual for s in self.steps
        )


@dataclass(slots=True)
class RootResult:
    plan: RootPlan
    executed: bool
    results: list[ShellResult] = field(default_factory=list)
    message: str = ""


@dataclass(slots=True)
class MqttRecoveryResult:
    """Outcome of checking/restoring a rooted gateway's local MQTT broker."""

    status: Literal[
        "recovered",
        "already_listening",
        "service_running_port_unreachable",
        "permission_denied",
        "shell_unreachable",
        "unsupported_model",
        "start_failed",
    ]
    ok: bool
    reason: str = ""
    hint: str = ""
    method: str = ""
    reopened_shell: bool = False
    started_daemon: bool = False
    listeners: tuple[str, ...] = ()


def _is_loopback_listener_addr(addr: str) -> bool:
    host = addr.rsplit(":", 1)[0].strip().strip("[]").lower()
    if host.startswith("::ffff:"):
        host = host[7:]
    if host in ("localhost", "::1"):
        return True
    if host.startswith("127."):
        return True
    return False


_PROBE_SECTIONS = ("__LISTEN__", "__PROC__", "__OPENMIIO__", "__Z3__")


def _parse_openmiio_probe(stdout: str) -> tuple[bool, bool]:
    """Parse optional ``__OPENMIIO__`` probe section into ``(has_binary, is_running)``."""
    section = ""
    has_bin = False
    running = False
    for raw_line in (stdout or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line in _PROBE_SECTIONS:
            section = line
            continue
        if section == "__OPENMIIO__":
            for tok in line.split():
                if tok == "bin":
                    has_bin = True
                elif tok.isascii() and tok.isdigit():
                    running = True
    return has_bin, running


def _parse_z3_running(stdout: str) -> bool:
    """Return True when the ``__Z3__`` probe section reports a live Z3GatewayHost PID."""
    section = ""
    for raw_line in (stdout or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line in _PROBE_SECTIONS:
            section = line
            continue
        if section == "__Z3__" and any(tok.isascii() and tok.isdigit() for tok in line.split()):
            return True
    return False


def _classify_mqtt_probe(stdout: str, port: int = 1883) -> tuple[bool, bool, bool, tuple[str, ...]]:
    """Parse ``__LISTEN__`` / ``__PROC__`` probe output.

    Returns ``(has_public_listener, has_loopback_only_listener, mosquitto_running, listeners)``.
    """
    section = ""
    listeners: list[str] = []
    public = False
    loopback = False
    mosquitto_running = False
    suffix = f":{int(port)}"
    for raw_line in (stdout or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line in _PROBE_SECTIONS:
            section = line
            continue
        if section == "__LISTEN__":
            parts = line.split()
            addr = next((p for p in parts if p.endswith(suffix)), "")
            if not addr:
                continue
            if addr not in listeners:
                listeners.append(addr)
            if _is_loopback_listener_addr(addr):
                loopback = True
            else:
                public = True
        elif section == "__PROC__":
            if any(tok.isascii() and tok.isdigit() for tok in line.split()):
                mosquitto_running = True
    has_loopback_only = (not public) and loopback
    return public, has_loopback_only, mosquitto_running, tuple(listeners)


def _mqtt_probe_command(port: int) -> str:
    p = int(port)
    return (
        "echo __LISTEN__; "
        f"(netstat -ltn 2>/dev/null || ss -ltn 2>/dev/null) | grep ':{p}' || true; "
        "echo __PROC__; "
        "(pidof mosquitto || pgrep -x mosquitto || pgrep -f '[m]osquitto' || true); "
        "echo __OPENMIIO__; "
        "([ -x /data/openmiio_agent ] && echo bin || true); "
        "(pidof openmiio_agent || pgrep -x openmiio_agent || pgrep -f '[o]penmiio_agent' || true); "
        "echo __Z3__; "
        "(pidof Z3GatewayHost Z3GatewayHost_MQTT || pgrep -x Z3GatewayHost "
        "|| pgrep -x Z3GatewayHost_MQTT || pgrep -f '[Z]3GatewayHost' || true)"
    )


def _redact_secret_text(text: str, secret: str | None = None, *, limit: int = 200) -> str:
    out = (text or "").strip()
    if secret and secret in out:
        out = out.replace(secret, TOKEN_PLACEHOLDER)
    return _TOKEN_RE.sub(TOKEN_PLACEHOLDER, out)[:limit]


def _miio_raw(ip: str, token: str, method: str, params: str) -> tuple[tuple[str, ...], str]:
    argv = ("miiocli", "miotdevice", "--ip", ip, "--token", token, "raw_command", method, params)
    shown = ("miiocli", "miotdevice", "--ip", ip, "--token",
             token if token.startswith("<") else TOKEN_PLACEHOLDER, "raw_command", method, params)
    return argv, shlex.join(shown)


def _key_step(dest_dir: str, pubkey: str | None) -> RootStep:
    path = f"{dest_dir}/authorized_keys"
    if pubkey is None:
        return RootStep(
            f"Add your OpenSSH public key to {path} (no key supplied, manual)", manual=True,
        )
    q = shlex.quote(pubkey)
    return RootStep(
        "Upload our public key to authorized_keys",
        command=(
            f"mkdir -p {shlex.quote(dest_dir)} && "
            f"(grep -qxF {q} {shlex.quote(path)} 2>/dev/null || echo {q} >> {shlex.quote(path)})"
        ),
    )


# model token -> device class. Matched as a case-insensitive substring of
# DeviceInfo.model so firmware suffixes do not matter.
_MODEL_CLASSES: dict[str, str] = {
    "gateway.mgl03": "multimode_gw1",     # Multimode Gateway (CN/EU) v1
    "gateway.mcn001": "multimode_gw2",    # Multimode Gateway 2 CN
    "gateway.mgl001": "multimode_gw2",    # Multimode Gateway 2 EU
    "gateway.aqcn02": "aqara_hub",        # Aqara Hub E1 etc.
    "gateway.aqcn03": "aqara_hub",
    "gateway.sacn01": "aqara_hub",
    "gateway.acn004": "aqara_hub",
    "gateway.agl002": "aqara_hub",
    "gateway.acn011": "aqara_hub",
    "gateway.agl010": "aqara_hub",
    "gateway.acn008": "aqara_hub",
    "gateway.agl011": "aqara_hub",
    "sacn01": "aqara_hub",
    "acn004": "aqara_hub",
    "agl002": "aqara_hub",
    "acn011": "aqara_hub",
    "agl010": "aqara_hub",
    "acn008": "aqara_hub",
    "agl011": "aqara_hub",
    "aqara.hub": "aqara_hub",
    "lumi.gateway": "aqara_hub",          # generic lumi gateway fallback
    **{m: "aqara_hub" for m in sorted(AQARA_CAMERA_HUB_MODELS)},
    "lumi.camera.": "aqara_hub",
    "lumi.aircondition.acn05": "aqara_hub",
    "rd08": "router_rd08",                # Xiaomi router (central hub role)
    "xiaomi.router": "router_rd08",
}


# Multimode gateway plans: method, shell started over miIO, step text, key dir, check text, warning.
_MULTIMODE_PLANS: dict[str, tuple[str, str, str, str, str, str]] = {
    "multimode_gw1": (
        "telnet", "/data/bin/busybox telnetd -l /bin/sh",
        "Open the local miIO developer channel and enable telnetd (runs on this host)",
        "/data/.ssh", "Verify the internal mosquitto is listening on 1883",
        "telnet is unauthenticated once enabled; keep it on the LAN only",
    ),
    "multimode_gw2": (
        "ssh", "/etc/init.d/dropbear start",
        "Enable dropbear ssh via the local miIO developer channel (runs on this host)",
        "/mnt/config/ssh", "Confirm internal mosquitto on 1883",
        "gateway 2 reverts dropbear on OTA; re-run after firmware updates",
    ),
}


class RootManager:
    """Produces a :class:`RootPlan` per device class and gates execution.

    Plans are always built here, server-side, from the device record; a caller
    can never hand in command strings. ``ip`` must be an IP literal and the
    token 32 hex characters; both are shell-quoted wherever they appear.
    """
    __slots__ = ()

    def classify(self, device: DeviceInfo) -> str:
        model = (device.model or "").lower()
        for token, klass in _MODEL_CLASSES.items():
            if token in model:
                return klass
        return "unknown"
    @staticmethod
    def known_class(klass: str | None) -> bool:
        return bool(klass) and klass in set(_MODEL_CLASSES.values())
    def plan(
        self,
        device: DeviceInfo,
        *,
        reveal_token: bool = False,
        model_class: str | None = None,
        pubkey: str | None = None,
        ensure_daemons: bool = False,
    ) -> RootPlan:
        """Build the plan. The token is shown as ``<token>`` unless
        ``reveal_token`` is set; only :meth:`enable` uses the real token,
        so plans shown in the panel or logs never carry it.

        ``model_class`` forces a known class when the model string is not
        recognised. Raises ``ValueError`` for a malformed ip, token or key.
        """
        klass = self.classify(device)
        if klass == "unknown" and self.known_class(model_class):
            klass = model_class  # type: ignore[assignment]
        blockers: list[str] = []
        if device.ip:
            ip = validate_ip(device.ip)
        else:
            ip = "<device-ip>"
            blockers.append("device ip unknown")
        if device.token is None:
            token = "<token-required>"
            blockers.append("device token required for the miio step; none set")
        else:
            validate_token(device.token)
            token = device.token if reveal_token else TOKEN_PLACEHOLDER
        if pubkey is not None:
            pubkey = validate_pubkey(pubkey)
        if klass in _MULTIMODE_PLANS:
            plan = self._plan_multimode(klass, ip, token, pubkey)
        else:
            builder = getattr(self, f"_plan_{klass}", self._plan_unknown)
            plan = builder(ip, token, pubkey)
        if ensure_daemons and klass in ("multimode_gw1", "multimode_gw2", "aqara_hub"):
            dsteps = self.daemon_startup_steps(klass)
            if plan.steps:
                plan.steps = [*plan.steps[:-1], *dsteps, plan.steps[-1]]
            else:
                plan.steps = dsteps
        if plan.method != "manual":
            needs_host = any(s.where == "host" and not s.manual for s in plan.steps)
            if not needs_host:
                blockers = [b for b in blockers if "token" not in b]
            plan.blockers = blockers
            plan.warnings.extend(b for b in blockers if b not in plan.warnings)
        return plan
    @staticmethod
    def mqtt_startup_step() -> RootStep:
        """Guarded startup step for the gateway's internal mosquitto broker."""
        return RootStep(
            "Ensure internal mosquitto broker is running without duplicating it",
            command=guard_daemon_launch("mosquitto", MOSQUITTO_LAUNCH_CMD),
        )
    @staticmethod
    def openmiio_startup_step(*, with_z3: bool = True) -> RootStep:
        """Guarded startup step for ``/data/openmiio_agent`` (omits ``z3`` when stock Z3GatewayHost is active)."""
        cmd = OPENMIIO_LAUNCH_CMD if with_z3 else OPENMIIO_NO_Z3_LAUNCH_CMD
        return RootStep(
            "Ensure openmiio_agent bridge is running without duplicating it",
            command=guard_daemon_launch("openmiio_agent", cmd),
        )
    @classmethod
    def daemon_startup_steps(cls, model_class: str) -> list[RootStep]:
        """Guarded startup steps for mosquitto and Z3GatewayHost (prevents duplicate EZSP reset loops)."""
        steps = [cls.mqtt_startup_step()]
        if model_class in ("multimode_gw1", "multimode_gw2", "aqara_hub"):
            steps.append(
                RootStep(
                    "Ensure Z3GatewayHost is running without duplicate EZSP serial contention",
                    command=guard_daemon_launch(
                        "Z3GatewayHost",
                        Z3GATEWAY_LAUNCH_CMD,
                        extra_names=("Z3GatewayHost_MQTT",),
                    ),
                )
            )
        return steps
    async def recover_mqtt_service(
        self,
        device: DeviceInfo,
        *,
        port: int = 1883,
        model_class: str | None = None,
        runner: ShellRunner | None = None,
        runner_factory: Callable[[str, str], ShellRunner] | None = None,
        host_runner: HostRunner | None = None,
        tcp_probe: Callable[[str, int, float], Awaitable[bool]] | None = None,
        settle_s: float = 1.0,
    ) -> MqttRecoveryResult:
        """Safely check a rooted gateway's MQTT broker and start ``mosquitto`` only if stopped."""
        from unihome.net.engine import tcp_probe as _engine_tcp_probe
        from unihome.transports._common import is_valid_port

        from .shell import SshShell, TelnetShell

        ip = validate_ip(device.ip or "")
        if not is_valid_port(port):
            raise ValueError(f"bad port: {port!r}")
        klass = self.classify(device)
        if klass == "unknown" and self.known_class(model_class):
            klass = model_class  # type: ignore[assignment]
        if klass == "unknown":
            return MqttRecoveryResult(
                status="unsupported_model",
                ok=False,
                reason=f"unsupported gateway model: {device.model or 'unknown'}",
                hint="请确认网关型号或先通过 Root 网关向导完成识别。",
            )
        method = "ssh" if klass in ("multimode_gw2", "router_rd08") else "telnet"
        if runner is not None:
            sh = runner
        elif runner_factory is not None:
            sh = runner_factory(method, ip)
        elif method == "ssh":
            sh = SshShell(ip)
        else:
            sh = TelnetShell(ip)

        async def _probe_tcp(host: str, p: int, timeout: float = 1.5) -> bool:
            if tcp_probe is not None:
                return bool(await tcp_probe(host, p, timeout))
            return (await _engine_tcp_probe(host, p, timeout=timeout)) is not None

        has_valid_token = isinstance(device.token, str) and bool(_TOKEN_RE.fullmatch(device.token))
        reopened_shell = False
        connected = False
        try:
            try:
                await sh.connect()
                connected = True
            except PermissionError as exc:
                return MqttRecoveryResult(
                    status="permission_denied",
                    ok=False,
                    method=method,
                    reason=_redact_secret_text(str(exc) or f"{method} authentication failed", device.token),
                    hint=(
                        f"网关 {ip} 的 {method.upper()} 认证失败，请检查管理权限/凭据，"
                        "或重新通过 Root 网关向导配置后再试。"
                    ),
                )
            except (OSError, TimeoutError, ConnectionError) as exc:
                if klass == "multimode_gw2" and runner is None and runner_factory is None:
                    # Multimode Gateway 2 (mcn001/mgl001) rooted via XiaomiGateway3 uses Telnet :23.
                    alt_sh = TelnetShell(ip)
                    try:
                        await alt_sh.connect()
                        sh = alt_sh
                        method = "telnet"
                        connected = True
                    except PermissionError as alt_perm:
                        return MqttRecoveryResult(
                            status="permission_denied",
                            ok=False,
                            method="telnet",
                            reason=_redact_secret_text(str(alt_perm) or "telnet authentication failed", device.token),
                            hint=(
                                f"网关 {ip} 的 TELNET 认证失败，请检查管理权限/凭据，"
                                "或重新通过 Root 网关向导配置后再试。"
                            ),
                        )
                    except (OSError, TimeoutError, ConnectionError):
                        pass
                if not connected and klass == "router_rd08":
                    return MqttRecoveryResult(
                        status="shell_unreachable",
                        ok=False,
                        method=method,
                        reason=f"{method} connect failed: {type(exc).__name__}",
                        hint=f"无法通过 SSH 连接 {ip}，请确认路由器 SSH 已开启且网络可达。",
                    )
                if not connected:
                    if not has_valid_token:
                        return MqttRecoveryResult(
                            status="permission_denied",
                            ok=False,
                            method=method,
                            reason=f"{method} closed and gateway token unavailable",
                            hint=(
                                f"网关 {ip} 的 {method.upper()} 端口未开启且缺少 32 位 token。"
                                "请先登录米家账号同步 token，或手动开启网关管理端口后重试。"
                            ),
                        )
                    hr = host_runner or LocalExecRunner()
                    tok = str(device.token)
                    extra = device.extra if isinstance(device.extra, dict) else {}
                    miot_key = str(
                        extra.get("miot_key") or extra.get("key") or extra.get("bindkey") or ""
                    ).strip()
                    dev_did = str(device.did or extra.get("did") or "").strip()
                    dev_mac = str(device.mac or extra.get("mac") or "").strip()
                    ip_info_params = dumps_compact({"ssid": '""', "pswd": f"1; {MGL03_TELNET_CMD}"})
                    # Probe list of (argv, force_telnet_probe_even_on_miio_err)
                    reopen_steps: list[tuple[tuple[str, ...], bool]] = []
                    if klass == "multimode_gw1":
                        argv_en, _ = _miio_raw(ip, tok, "enable_telnet_service", "")
                        argv_ip, _ = _miio_raw(ip, tok, "set_ip_info", ip_info_params)
                        reopen_steps.extend(((argv_en, False), (argv_ip, True)))
                        if len(miot_key) == 16 and dev_did.isdigit() and dev_mac:
                            for mac_cand in dict.fromkeys((dev_mac.upper(), dev_mac.lower())):
                                pw = miio_system_command_password(dev_did, mac_cand, miot_key)
                                sys_p = dumps_compact({"password": pw, "command": MGL03_TELNET_CMD})
                                argv_sc, _ = _miio_raw(ip, tok, "system_command", sys_p)
                                reopen_steps.append((argv_sc, True))
                    elif klass == "multimode_gw2":
                        argv_ip, _ = _miio_raw(ip, tok, "set_ip_info", ip_info_params)
                        argv_put, _ = _miio_raw(ip, tok, "set_ip_info", f'["PUT={_MULTIMODE_PLANS[klass][1]}"]')
                        reopen_steps.extend(((argv_ip, True), (argv_put, False)))
                        if len(miot_key) == 16 and dev_did.isdigit() and dev_mac:
                            for mac_cand in dict.fromkeys((dev_mac.upper(), dev_mac.lower())):
                                pw = miio_system_command_password(dev_did, mac_cand, miot_key)
                                sys_p = dumps_compact({"password": pw, "command": MGL03_TELNET_CMD})
                                argv_sc, _ = _miio_raw(ip, tok, "system_command", sys_p)
                                reopen_steps.append((argv_sc, True))
                    else:
                        argv_en, _ = _miio_raw(ip, tok, "enable_telnet_service", "")
                        argv_ip, _ = _miio_raw(ip, tok, "set_ip_info", ip_info_params)
                        reopen_steps.extend(((argv_en, False), (argv_ip, True)))
                    last_err = type(exc).__name__
                    for argv, probe_on_err in reopen_steps:
                        unlock_res = await hr.run_argv(argv, timeout=6.0)
                        if not unlock_res.ok:
                            last_err = _redact_secret_text(unlock_res.stderr or last_err, tok)
                            if not probe_on_err:
                                continue
                        if settle_s > 0:
                            await asyncio.sleep(settle_s)
                        cand_shells: list[tuple[str, ShellRunner]] = [(method, sh)]
                        if (
                            klass == "multimode_gw2"
                            and method == "ssh"
                            and runner is None
                            and runner_factory is None
                        ):
                            cand_shells.insert(0, ("telnet", TelnetShell(ip)))
                        for cand_m, cand_sh in cand_shells:
                            try:
                                await cand_sh.connect()
                                sh = cand_sh
                                method = cand_m
                                connected = True
                                reopened_shell = True
                                break
                            except PermissionError as auth_exc:
                                return MqttRecoveryResult(
                                    status="permission_denied",
                                    ok=False,
                                    method=cand_m,
                                    reason=_redact_secret_text(
                                        str(auth_exc) or f"{cand_m} authentication failed", tok
                                    ),
                                    hint=(
                                        f"已尝试重新开启 {ip} 的 {cand_m.upper()} 但认证被拒绝，"
                                        "请检查凭据或重新运行 Root 向导。"
                                    ),
                                )
                            except (OSError, TimeoutError, ConnectionError) as retry_exc:
                                retry_err_name = type(retry_exc).__name__
                                if probe_on_err and settle_s > 0:
                                    await asyncio.sleep(settle_s)
                                    try:
                                        await cand_sh.connect()
                                        sh = cand_sh
                                        method = cand_m
                                        connected = True
                                        reopened_shell = True
                                        break
                                    except PermissionError as auth_exc2:
                                        return MqttRecoveryResult(
                                            status="permission_denied",
                                            ok=False,
                                            method=cand_m,
                                            reason=_redact_secret_text(
                                                str(auth_exc2) or f"{cand_m} authentication failed", tok
                                            ),
                                            hint=(
                                                f"已尝试重新开启 {ip} 的 {cand_m.upper()} 但认证被拒绝，"
                                                "请检查凭据或重新运行 Root 向导。"
                                            ),
                                        )
                                    except (OSError, TimeoutError, ConnectionError) as retry_exc2:
                                        retry_err_name = type(retry_exc2).__name__
                                if unlock_res.ok:
                                    last_err = retry_err_name
                        if connected:
                            break
                    if not connected:
                        hint = (
                            f"无法开启或连接 {ip} 的 {method.upper()} 管理通道。"
                            "较新固件（如 mgl03 >= 1.5.4）可能拦截了本地 miIO 解锁，请手动开启管理通道或检查网关状态。"
                        )
                        return MqttRecoveryResult(
                            status="shell_unreachable",
                            ok=False,
                            method=method,
                            reason=f"{method} unreachable after unlock attempt: {last_err}",
                            hint=hint,
                        )

            probe_cmd = _mqtt_probe_command(port)
            probe_res = await sh.run(probe_cmd)
            pub, lo_only, running, listeners = _classify_mqtt_probe(probe_res.stdout, port=port)
            has_openmiio_bin, openmiio_running = _parse_openmiio_probe(probe_res.stdout)
            z3_running = _parse_z3_running(probe_res.stdout)
            need_openmiio = has_openmiio_bin and not openmiio_running
            if pub and not need_openmiio:
                if await _probe_tcp(ip, port, 1.5):
                    return MqttRecoveryResult(
                        status="already_listening",
                        ok=True,
                        method=method,
                        reopened_shell=reopened_shell,
                        started_daemon=False,
                        listeners=listeners,
                        reason=f"mosquitto already listening on :{port}",
                    )
                return MqttRecoveryResult(
                    status="service_running_port_unreachable",
                    ok=False,
                    method=method,
                    reopened_shell=reopened_shell,
                    started_daemon=False,
                    listeners=listeners,
                    reason=f"mosquitto is listening on {','.join(listeners)} but {ip}:{port} is unreachable",
                    hint="网关端 MQTT 服务已在监听，但本机无法访问该端口；请检查防火墙、VLAN 或网关 IP。",
                )
            if running and not need_openmiio:
                if not lo_only and not listeners and await _probe_tcp(ip, port, 1.5):
                    return MqttRecoveryResult(
                        status="already_listening",
                        ok=True,
                        method=method,
                        reopened_shell=reopened_shell,
                        started_daemon=False,
                        listeners=listeners,
                        reason=f"mosquitto already reachable on :{port}",
                    )
                detail = (
                    f"mosquitto is running on loopback only ({','.join(listeners)})"
                    if lo_only
                    else f"mosquitto process is running without listening on :{port}"
                )
                return MqttRecoveryResult(
                    status="service_running_port_unreachable",
                    ok=False,
                    method=method,
                    reopened_shell=reopened_shell,
                    started_daemon=False,
                    listeners=listeners,
                    reason=detail,
                    hint=(
                        "网关 mosquitto 进程已在运行但未对局域网开放 1883（为避免重复启动未强杀）。"
                        "请在网关上检查 mosquitto 配置或手动恢复公开监听。"
                    ),
                )

            daemon_label = "openmiio_agent" if need_openmiio else "mosquitto"
            start_cmd = (
                self.openmiio_startup_step(with_z3=not z3_running).command
                if need_openmiio
                else self.mqtt_startup_step().command
            )
            start_res = await sh.run(start_cmd)
            if not start_res.ok:
                err_txt = _redact_secret_text(start_res.stderr or start_res.stdout, device.token)
                return MqttRecoveryResult(
                    status="start_failed",
                    ok=False,
                    method=method,
                    reopened_shell=reopened_shell,
                    started_daemon=False,
                    listeners=listeners,
                    reason=f"{daemon_label} start failed (exit {start_res.exit_code}): {err_txt}",
                    hint=(
                        f"请登录网关确认 {daemon_label} 可执行文件正常，"
                        "或手动恢复 MQTT 服务后检查端口 1883。"
                    ),
                )
            if settle_s > 0:
                await asyncio.sleep(max(settle_s, 1.5) if need_openmiio else settle_s)
            after_res = await sh.run(probe_cmd)
            pub2, lo_only2, running2, listeners2 = _classify_mqtt_probe(after_res.stdout, port=port)
            if pub2 or await _probe_tcp(ip, port, 1.5):
                return MqttRecoveryResult(
                    status="recovered",
                    ok=True,
                    method=method,
                    reopened_shell=reopened_shell,
                    started_daemon=True,
                    listeners=listeners2,
                    reason=f"started {daemon_label} and verified :{port} reachable",
                )
            if lo_only2:
                return MqttRecoveryResult(
                    status="service_running_port_unreachable",
                    ok=False,
                    method=method,
                    reopened_shell=reopened_shell,
                    started_daemon=True,
                    listeners=listeners2,
                    reason=f"mosquitto started on loopback only ({','.join(listeners2)})",
                    hint="mosquitto 已启动但仅监听回环地址，请检查网关 mosquitto 配置或手动开启局域网监听。",
                )
            return MqttRecoveryResult(
                status="start_failed",
                ok=False,
                method=method,
                reopened_shell=reopened_shell,
                started_daemon=True,
                listeners=listeners2,
                reason=(
                    f"mosquitto started (running={running2}) but port :{port} is still unreachable"
                ),
                hint="已尝试启动 mosquitto，但端口 1883 仍不可达；请登录网关查看 mosquitto 日志与监听配置。",
            )
        finally:
            if connected:
                await sh.close()
    def attach_plan(self, device: DeviceInfo, *, model_class: str | None = None) -> RootPlan:
        """Build a guarded startup/attach plan for an already-rooted gateway."""
        klass = self.classify(device)
        if klass == "unknown" and self.known_class(model_class):
            klass = model_class  # type: ignore[assignment]
        method = "ssh" if klass in ("multimode_gw2", "router_rd08") else "telnet"
        steps = [
            *self.daemon_startup_steps(klass),
            RootStep("Verify the internal mosquitto is listening on 1883", command="netstat -ltn | grep ':1883'"),
        ]
        return RootPlan(model_class=klass, method=method, steps=steps)
    async def enable(
        self,
        device: DeviceInfo,
        *,
        dry_run: bool = True,
        confirm: str | None = None,
        runner: ShellRunner | None = None,
        host_runner: HostRunner | None = None,
        model_class: str | None = None,
        pubkey: str | None = None,
    ) -> RootResult:
        """Return the plan (dry run) or execute it (real run).

        A real run needs ``dry_run=False`` AND ``confirm == "I-UNDERSTAND"`` AND a
        ``runner``. Any missing condition yields a dry-run result; nothing runs.
        Host steps (the miIO call that opens telnet/ssh) run first with
        ``host_runner`` (exec, no shell; pass :class:`LocalExecRunner` for the
        real one). A plan with host steps and no ``host_runner`` is refused, so
        nothing on this host is executed implicitly. The device ``runner`` is
        connected only after the host steps.
        """
        plan = self.plan(device, model_class=model_class, pubkey=pubkey)  # redacted copy
        if dry_run or confirm != CONFIRM_TOKEN or runner is None:
            reason = "dry_run" if dry_run else (
                "missing confirm token" if confirm != CONFIRM_TOKEN else "no runner"
            )
            return RootResult(plan=plan, executed=False, message=f"not executed: {reason}")
        if not plan.auto_runnable:
            return RootResult(
                plan=plan, executed=False,
                message="plan has no auto-runnable steps; follow it manually",
            )
        if plan.blockers:
            return RootResult(
                plan=plan, executed=False,
                message="not executed: " + "; ".join(plan.blockers),
            )

        results: list[ShellResult] = []
        real = self.plan(device, reveal_token=True, model_class=model_class, pubkey=pubkey)
        hosts = [s for s in real.steps if s.where == "host" and not s.manual and s.argv]
        devs = [s for s in real.steps if s.where == "device" and not s.manual and s.command]
        if hosts and host_runner is None:
            return RootResult(
                plan=plan, executed=False,
                message="not executed: plan has host steps and no host_runner",
            )
        _LOG.warning("executing root plan for %s (%s)", device.did, plan.model_class)
        for step in hosts:
            res = await host_runner.run_argv(step.argv)  # type: ignore[union-attr]
            results.append(res)
            if not res.ok:
                return RootResult(
                    plan=plan, executed=True, results=results,
                    message=f"step failed: {step.description} (exit {res.exit_code})",
                )
        if not devs:
            return RootResult(plan=plan, executed=True, results=results, message="ok")
        await runner.connect()
        try:
            for step in devs:
                res = await runner.run(step.command)
                results.append(res)
                if not res.ok:
                    return RootResult(
                        plan=plan, executed=True, results=results,
                        message=f"step failed: {step.description} (exit {res.exit_code})",
                    )
        finally:
            await runner.close()
        return RootResult(plan=plan, executed=True, results=results, message="ok")
    # -- per-class plans ---------------------------------------------------
    @staticmethod
    def _plan_multimode(model_class: str, ip: str, token: str, pubkey: str | None) -> RootPlan:
        """Both Multimode gateways: open a shell over miIO, add our key, check mosquitto."""
        method, shell_cmd, open_desc, key_dir, verify_desc, warning = _MULTIMODE_PLANS[model_class]
        argv, shown = _miio_raw(ip, token, "set_ip_info", f'["PUT={shell_cmd}"]')
        return RootPlan(
            model_class=model_class,
            method=method,
            steps=[
                RootStep(open_desc, command=shown, where="host", argv=argv),
                _key_step(key_dir, pubkey),
                RootStep(verify_desc, command="netstat -ltn | grep ':1883'"),
            ],
            warnings=[warning],
        )
    def _plan_aqara_hub(self, ip: str, token: str, pubkey: str | None) -> RootPlan:
        argv, shown = _miio_raw(ip, token, "enable_telnet_service", "")
        return RootPlan(
            model_class="aqara_hub",
            method="telnet",
            steps=[
                RootStep(
                    "Enable telnet via the local developer command (runs on this host)",
                    command=shown, where="host", argv=argv,
                ),
                RootStep(
                    "Confirm the zigbee daemon's MQTT is reachable on 1883",
                    command="netstat -ltn | grep ':1883'",
                ),
            ],
            warnings=["some Aqara hubs disable telnet after a cloud firmware push"],
        )
    def _plan_router_rd08(self, ip: str, token: str, pubkey: str | None) -> RootPlan:
        return RootPlan(
            model_class="router_rd08",
            method="ssh",
            reaches_hub=True,
            steps=[
                RootStep(
                    "Enable SSH in the router admin UI (one-time, user action)",
                    manual=True,
                ),
                RootStep(
                    "Confirm the embedded hub process is running (homed/miio_client)",
                    command="ps | grep -E 'homed|miio_client' | grep -v grep",
                ),
                RootStep(
                    "Confirm the hub's local MQTT broker on 1883",
                    command="netstat -ltn | grep ':1883'",
                ),
                RootStep(
                    "Locate the hub's device database for discovery",
                    command="ls -1 /data/homed/*.db 2>/dev/null || ls -1 /tmp/miio/*.json",
                ),
            ],
            warnings=[
                "a router central hub also serves the production mesh; do not "
                "restart its hub process while devices are live",
            ],
        )
    def _plan_unknown(self, ip: str, token: str, pubkey: str | None) -> RootPlan:
        return RootPlan(
            model_class="unknown",
            method="manual",
            steps=[
                RootStep("Model not recognised; identify the gateway class first", manual=True),
            ],
            warnings=["no rooting plan for this model; add it to _MODEL_CLASSES"],
        )
