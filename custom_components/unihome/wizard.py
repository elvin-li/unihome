"""Rooted-gateway wizard behind the panel: detect (read-only), plan (dry run), execute (gated).

* ``detect`` lists gateways UniHome already knows (hub registry / cloud account) whose model
  has a rooting plan. It sends nothing to the network.
* ``plan`` returns the gwroot lane's :class:`RootPlan` with the token masked. Pure, no I/O.
* ``execute`` runs only when the user typed the confirm word; on success the gateway is added
  to the ``gateways`` setting so the gateway_root transport turns on after the reload.
"""
from __future__ import annotations

import ipaddress
import logging
from collections.abc import Callable
from typing import Any

from .const import ROOT_CONFIRM_WORD

_LOG = logging.getLogger(__name__)

RunnerFactory = Callable[[str, str], Any]   # (method, host) -> ShellRunner


class WizardError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _root_manager() -> Any:
    from unihome.transports.gateway_root import RootManager

    return RootManager()


def default_runner(method: str, host: str) -> Any:
    from unihome.transports.gateway_root import SshShell, TelnetShell

    if method == "telnet":
        return TelnetShell(host)
    if method == "ssh":
        return SshShell(host)
    return None


def _plan_dict(plan: Any) -> dict[str, Any]:
    return {
        "model_class": plan.model_class,
        "method": plan.method,
        "auto_runnable": bool(plan.auto_runnable),
        "reaches_hub": bool(getattr(plan, "reaches_hub", False)),
        "steps": [{"description": s.description, "command": s.command, "manual": s.manual}
                  for s in plan.steps],
        "warnings": list(plan.warnings),
        "dry_run": True,
    }


def _default_host_runner():
    from unihome.transports.gateway_root.root import LocalExecRunner

    return LocalExecRunner()


class RootWizard:
    def __init__(self, devices: Callable[[], list[Any]], *,
                 manager_factory: Callable[[], Any] = _root_manager,
                 runner_factory: RunnerFactory = default_runner) -> None:
        self._devices = devices
        self._manager_factory = manager_factory
        self._runner_factory = runner_factory
        self._host_runner_factory: Callable[[], Any] = _default_host_runner

    def _find(self, host: str, model: str | None) -> Any:
        from unihome.core.types import DeviceInfo

        for d in self._devices():
            if d.ip == host and (not model or d.model == model):
                return d
        return DeviceInfo(did=f"gw_{host}", model=model or "", ip=host)

    def detect(self) -> dict[str, Any]:
        mgr = self._manager_factory()
        out = []
        for d in self._devices():
            klass = mgr.classify(d)
            if klass == "unknown":
                continue
            out.append({"did": d.did, "host": d.ip or "", "model": d.model, "name": d.name,
                        "model_class": klass, "has_token": bool(d.token)})
        out.sort(key=lambda r: (r["host"] == "", r["name"] or r["did"]))
        return {"gateways": out}

    def plan(self, host: str, model: str | None) -> dict[str, Any]:
        _check_host(host)
        plan = self._manager_factory().plan(self._find(host, model))
        return _plan_dict(plan)

    async def execute(self, host: str, model: str | None, confirm: str) -> dict[str, Any]:
        _check_host(host)
        if confirm != ROOT_CONFIRM_WORD:
            raise WizardError("confirm_required", f"type {ROOT_CONFIRM_WORD} to run the plan")
        mgr = self._manager_factory()
        device = self._find(host, model)
        plan = mgr.plan(device)
        runner = self._runner_factory(plan.method, host)
        if runner is None:
            raise WizardError("manual_only", "this plan has no automatic steps; follow it by hand")
        _LOG.warning("root plan execution confirmed by the user (%s)", plan.model_class)
        res = await mgr.enable(device, dry_run=False, confirm=confirm, runner=runner,
                               host_runner=self._host_runner_factory())
        return {
            "executed": bool(res.executed),
            "ok": bool(res.executed and res.message == "ok"),
            "message": res.message,
            "plan": _plan_dict(res.plan) | {"dry_run": False},
            "results": [{"ok": bool(r.ok), "exit_code": r.exit_code} for r in res.results],
        }


def _check_host(host: str) -> None:
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        raise WizardError("invalid_host", "give the gateway's IP address") from None
    if ip.is_loopback or ip.is_multicast or ip.is_unspecified:
        raise WizardError("invalid_host", "not a gateway address")


def gateway_entry(host: str, plan: dict[str, Any]) -> dict[str, Any]:
    """Row added to the ``gateways`` setting after a successful run."""
    return {"host": host, "port": 1883, "model_class": plan.get("model_class", "")}


__all__ = ["RootWizard", "WizardError", "gateway_entry", "default_runner"]
