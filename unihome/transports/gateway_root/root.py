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

The command plans encode the *shape* of each vendor's rooting flow (which were
learned as protocol facts, clean-room, from AlexxIT/XiaomiGateway3). They are
intentionally declarative data, not an exploit kit.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

from unihome.core.types import DeviceInfo

from .shell import ShellResult, ShellRunner

_LOG = logging.getLogger(__name__)

CONFIRM_TOKEN = "I-UNDERSTAND"


@dataclass(frozen=True, slots=True)
class RootStep:
    """One step of a rooting plan. ``command`` runs on the device shell."""

    description: str
    command: str = ""          # empty = a manual/user step, not auto-runnable
    manual: bool = False       # user must do this physically / in the app


@dataclass(slots=True)
class RootPlan:
    model_class: str
    method: str                # "telnet" | "ssh" | "manual"
    steps: list[RootStep] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    reaches_hub: bool = False  # router acting as central hub after root

    @property
    def auto_runnable(self) -> bool:
        return self.method in ("telnet", "ssh") and any(
            s.command and not s.manual for s in self.steps
        )


@dataclass(slots=True)
class RootResult:
    plan: RootPlan
    executed: bool
    results: list[ShellResult] = field(default_factory=list)
    message: str = ""


# model token -> device class. Matched as a case-insensitive substring of
# DeviceInfo.model so firmware suffixes do not matter.
_MODEL_CLASSES: dict[str, str] = {
    "gateway.mgl03": "multimode_gw1",     # Multimode Gateway (CN/EU) v1
    "gateway.mcn001": "multimode_gw2",    # Multimode Gateway 2
    "gateway.aqcn02": "aqara_hub",        # Aqara Hub E1 etc.
    "gateway.aqcn03": "aqara_hub",
    "aqara.hub": "aqara_hub",
    "lumi.gateway": "aqara_hub",          # generic lumi gateway fallback
    "rd08": "router_rd08",                # Xiaomi router (central hub role)
    "xiaomi.router": "router_rd08",
}


class RootManager:
    """Produces a :class:`RootPlan` per device class and gates execution."""

    def classify(self, device: DeviceInfo) -> str:
        model = (device.model or "").lower()
        for token, klass in _MODEL_CLASSES.items():
            if token in model:
                return klass
        return "unknown"

    def plan(self, device: DeviceInfo, *, reveal_token: bool = False) -> RootPlan:
        """Build the plan. The token is shown as ``<token>`` unless
        ``reveal_token`` is set; only :meth:`enable` uses the real token,
        so plans shown in the panel or logs never carry it."""
        klass = self.classify(device)
        ip = device.ip or "<device-ip>"
        if device.token is None:
            token = "<token-required>"
        else:
            token = device.token if reveal_token else "<token>"
        builder = getattr(self, f"_plan_{klass}", self._plan_unknown)
        plan = builder(ip, token)
        if device.token is None and plan.method != "manual":
            plan.warnings.append("device token required for the miio step; none set")
        return plan

    async def enable(
        self,
        device: DeviceInfo,
        *,
        dry_run: bool = True,
        confirm: str | None = None,
        runner: ShellRunner | None = None,
    ) -> RootResult:
        """Return the plan (dry run) or execute it (real run).

        A real run needs ``dry_run=False`` AND ``confirm == "I-UNDERSTAND"`` AND a
        ``runner``. Any missing condition yields a dry-run result; nothing runs.
        """
        plan = self.plan(device)  # redacted copy, safe to return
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

        _LOG.warning("executing root plan for %s (%s)", device.did, plan.model_class)
        results: list[ShellResult] = []
        real = self.plan(device, reveal_token=True)
        await runner.connect()
        try:
            for step in real.steps:
                if step.manual or not step.command:
                    continue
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
    def _plan_multimode_gw1(self, ip: str, token: str) -> RootPlan:
        return RootPlan(
            model_class="multimode_gw1",
            method="telnet",
            steps=[
                RootStep(
                    "Open the local miIO developer channel and enable telnetd",
                    command=(
                        f"miiocli miotdevice -i {ip} -t {token} raw_command "
                        "set_ip_info '[\"PUT=/data/bin/busybox telnetd -l /bin/sh\"]'"
                    ),
                ),
                RootStep(
                    "Persist a public key for the in-gateway MQTT (survives reboot)",
                    command="mkdir -p /data/.ssh && cat /tmp/uh.pub >> /data/.ssh/authorized_keys",
                ),
                RootStep(
                    "Verify the internal mosquitto is listening on 1883",
                    command="netstat -ltn | grep ':1883'",
                ),
            ],
            warnings=[
                "telnet is unauthenticated once enabled; keep it on the LAN only",
            ],
        )

    def _plan_multimode_gw2(self, ip: str, token: str) -> RootPlan:
        return RootPlan(
            model_class="multimode_gw2",
            method="ssh",
            steps=[
                RootStep(
                    "Enable dropbear ssh via the local miIO developer channel",
                    command=(
                        f"miiocli miotdevice -i {ip} -t {token} raw_command "
                        "set_ip_info '[\"PUT=/etc/init.d/dropbear start\"]'"
                    ),
                ),
                RootStep(
                    "Install our public key",
                    command="mkdir -p /mnt/config/ssh && cat /tmp/uh.pub >> /mnt/config/ssh/authorized_keys",
                ),
                RootStep(
                    "Confirm internal mosquitto on 1883",
                    command="netstat -ltn | grep ':1883'",
                ),
            ],
            warnings=["gateway 2 reverts dropbear on OTA; re-run after firmware updates"],
        )

    def _plan_aqara_hub(self, ip: str, token: str) -> RootPlan:
        return RootPlan(
            model_class="aqara_hub",
            method="telnet",
            steps=[
                RootStep(
                    "Enable telnet via the local developer command",
                    command=(
                        f"miiocli miotdevice -i {ip} -t {token} raw_command "
                        "enable_telnet_service ''"
                    ),
                ),
                RootStep(
                    "Confirm the zigbee daemon's MQTT is reachable on 1883",
                    command="netstat -ltn | grep ':1883'",
                ),
            ],
            warnings=["some Aqara hubs disable telnet after a cloud firmware push"],
        )

    def _plan_router_rd08(self, ip: str, token: str) -> RootPlan:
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

    def _plan_unknown(self, ip: str, token: str) -> RootPlan:
        return RootPlan(
            model_class="unknown",
            method="manual",
            steps=[
                RootStep("Model not recognised; identify the gateway class first", manual=True),
            ],
            warnings=["no rooting plan for this model; add it to _MODEL_CLASSES"],
        )
