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
import json
import logging
import re
import shlex
import socket
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol

from unihome.core.types import DeviceInfo
from unihome.net.engine import kill_process
from unihome.net.jsonwire import loads
from unihome.transports._common import normalize_ip

from .shell import ShellResult, ShellRunner

_LOG = logging.getLogger(__name__)

CONFIRM_TOKEN = "I-UNDERSTAND"

TOKEN_PLACEHOLDER = "<token>"
_TOKEN_RE = re.compile(r"[0-9a-fA-F]{32}")
_PROC_NAME_RE = re.compile(r"[A-Za-z0-9_.-]{1,64}")
MOSQUITTO_LAUNCH_CMD = "mosquitto -d"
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
        return ShellResult(stdout=json.dumps(reply, ensure_ascii=False), stderr="", exit_code=0)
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
    "lumi.camera.gwag03": "aqara_hub",
    "lumi.camera.agl001": "aqara_hub",
    "lumi.camera.gwagl02": "aqara_hub",
    "lumi.camera.gwpagl01": "aqara_hub",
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
    def daemon_startup_steps(model_class: str) -> list[RootStep]:
        """Guarded startup steps for mosquitto and Z3GatewayHost (prevents duplicate EZSP reset loops)."""
        steps = [
            RootStep(
                "Ensure internal mosquitto broker is running without duplicating it",
                command=guard_daemon_launch("mosquitto", MOSQUITTO_LAUNCH_CMD),
            ),
        ]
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
