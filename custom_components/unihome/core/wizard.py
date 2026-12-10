"""Rooted-gateway wizard behind the panel: detect (read-only), plan (dry run), execute (gated).

* ``detect`` and ``plan`` return the gwroot lane's panel dicts
  (:mod:`unihome.transports.gateway_root.panel`). They send nothing to the network: the model
  comes from UniHome's own device registry or from the user's hint.
* ``execute`` re-checks the confirm word and rebuilds the plan **server side** from the host and
  model through :meth:`RootManager.enable`, which injects the real token only at run time. The
  ``plan`` dict the client sends back is only read for ``host``/``model``/``did``/``model_class``;
  its commands are never used. On success the gateway is added to the ``gateways`` setting so the
  gateway_root transport turns on after the reload.
"""
from __future__ import annotations

import ipaddress
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from ..const import ROOT_CONFIRM_WORD
from .redact import scrub

_LOG = logging.getLogger(__name__)

RunnerFactory = Callable[[str, str], Any]   # (method, host) -> ShellRunner
MAX_OUTPUT = 2000

# one representative model per gwroot class, for hosts UniHome does not know yet
CLASS_MODEL = {
    "multimode_gw1": "lumi.gateway.mgl03",
    "multimode_gw2": "lumi.gateway.mcn001",
    "aqara_hub": "lumi.gateway.aqcn02",
    "router_rd08": "xiaomi.router.rd08",
}


class WizardError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _root_manager() -> Any:
    from unihome.transports.gateway_root import RootManager

    return RootManager()


def _panel() -> Any:
    from unihome.transports.gateway_root import panel

    return panel


def default_runner(method: str, host: str) -> Any:
    from unihome.transports.gateway_root import SshShell, TelnetShell

    if method == "telnet":
        return TelnetShell(host)
    if method == "ssh":
        return SshShell(host)
    return None


def _str(v: Any, limit: int = 64) -> str:
    return v.strip()[:limit] if isinstance(v, str) else ""


def _default_host_runner():
    from unihome.transports.gateway_root.root import LocalExecRunner

    return LocalExecRunner()


_MISSING = object()


def _cap_scrub(val: Any) -> str:
    raw = str(val or "")
    if not raw:
        return ""
    if len(raw) > MAX_OUTPUT * 2:
        raw = raw[:MAX_OUTPUT * 2]
    return scrub(raw)[:MAX_OUTPUT]


async def _probe_tcp(host: str, port: int, timeout: float = 1.0) -> bool:
    from unihome.net.engine import tcp_probe

    return (await tcp_probe(host, port, timeout=timeout)) is not None


class RootWizard:
    def __init__(self, devices: Callable[[], list[Any]], *,
                 manager_factory: Callable[[], Any] = _root_manager,
                 runner_factory: RunnerFactory = default_runner,
                 panel_module: Callable[[], Any] = _panel,
                 tcp_probe: Callable[[str, int, float], Awaitable[bool]] | None = None) -> None:
        self._devices = devices
        self._manager_factory = manager_factory
        self._runner_factory = runner_factory
        self._panel = panel_module
        self._host_runner_factory: Callable[[], Any] = _default_host_runner
        self._tcp_probe = tcp_probe or _probe_tcp

    def _known(self, host: str) -> Any:
        return next((d for d in self._devices() if d.ip == host), None)

    def _device(self, host: str, model: str, did: str, *, known: Any = _MISSING) -> Any:
        """Registry device for the host (with its token) or a bare one for an unknown host."""
        from unihome.core.types import DeviceInfo

        if known is _MISSING:
            known = self._known(host)
        if known is not None and (not model or known.model == model):
            return known
        return DeviceInfo(did=did or f"gwroot:{host}", model=model, ip=host)

    async def detect(self, host: Any, model: Any = None, *, probe_mqtt: bool = False) -> dict[str, Any]:
        host = _check_host(host)
        known = self._known(host)
        hint = _str(model) or getattr(known, "model", "") or None
        did = getattr(known, "did", None)
        res = await self._panel().detect(host, model=hint, did=did)
        if probe_mqtt:
            res["mqtt_open"] = await self._tcp_probe(host, 1883, 1.0)
        return res

    async def attach_existing(self, host: Any, model: Any = None) -> dict[str, Any]:
        """Attach a gateway whose internal MQTT port 1883 is already open (e.g. via XiaomiGateway3)."""
        host = _check_host(host)
        if not await self._tcp_probe(host, 1883, 2.0):
            raise WizardError(
                "mqtt_unreachable",
                "Port 1883 is not reachable on this gateway; ensure telnet/MQTT is enabled first",
            )
        known = self._known(host)
        model_hint = _str(model) or getattr(known, "model", "")
        klass = self._manager_factory().classify(self._device(host, model_hint, "", known=known))
        if klass == "unknown":
            klass = "multimode_gw1"
        row = gateway_entry(host, {"model_class": klass})
        if model_hint:
            row["model"] = model_hint
        return row

    async def plan(self, host: Any, profile: Any = None) -> dict[str, Any]:
        host = _check_host(host)
        if profile is not None and not isinstance(profile, (str, dict)):
            raise WizardError("invalid_profile", "profile must be the detect result")
        if isinstance(profile, dict):
            profile = {k: _str(profile.get(k)) for k in ("model", "did", "profile")}
        known = self._known(host)
        res = await self._panel().plan(host, profile, model=getattr(known, "model", None) or None,
                                       did=getattr(known, "did", None))
        # what execute needs to rebuild the same plan server side
        model = (profile or {}).get("model") if isinstance(profile, dict) else None
        res["model"] = model or getattr(known, "model", "") or ""
        res["did"] = ((profile or {}).get("did") if isinstance(profile, dict) else None) or getattr(known, "did", "")
        res["confirm_token"] = ROOT_CONFIRM_WORD
        res["dry_run"] = True
        return res

    async def execute(self, host: Any, plan: dict[str, Any], confirm: str) -> dict[str, Any]:
        host = _check_host(host)
        if confirm != ROOT_CONFIRM_WORD:
            raise WizardError("confirm_required", f"type {ROOT_CONFIRM_WORD} to run the plan")
        model = _str(plan.get("model")) or CLASS_MODEL.get(_str(plan.get("model_class")), "")
        device = self._device(host, model, _str(plan.get("did")))
        mgr = self._manager_factory()
        built = mgr.plan(device)
        if not built.auto_runnable:
            raise WizardError("manual_only", "this plan has no automatic steps; follow it by hand")
        runner = self._runner_factory(built.method, host)
        if runner is None:
            raise WizardError("manual_only", "this plan has no automatic steps; follow it by hand")
        _LOG.warning("root plan execution confirmed by the user (%s)", built.model_class)
        res = await mgr.enable(device, dry_run=False, confirm=confirm, runner=runner,
                               host_runner=self._host_runner_factory())
        steps = [s for s in res.plan.steps if s.command and not s.manual]
        results = []
        for i, r in enumerate(res.results):
            results.append({
                "description": steps[i].description if i < len(steps) else "",
                "ok": bool(r.ok), "exit_code": r.exit_code,
                "stdout": _cap_scrub(getattr(r, "stdout", "")),
                "stderr": _cap_scrub(getattr(r, "stderr", "")),
            })
        return {
            "executed": bool(res.executed),
            "ok": bool(res.executed and res.message == "ok"),
            "host": host,
            "message": res.message,
            "plan": {"model_class": res.plan.model_class, "method": res.plan.method, "dry_run": False},
            "results": results,
        }


def _check_host(host: Any) -> str:
    if not isinstance(host, str):
        raise WizardError("invalid_host", "give the gateway's IP address")
    try:
        ip = ipaddress.ip_address(host.strip())
    except ValueError:
        raise WizardError("invalid_host", "give the gateway's IP address") from None
    if ip.is_loopback or ip.is_multicast or ip.is_unspecified or ip.is_link_local:
        raise WizardError("invalid_host", "not a gateway address")
    return str(ip)


def gateway_entry(host: str, plan: dict[str, Any]) -> dict[str, Any]:
    """Row added to the ``gateways`` setting after a successful run."""
    row: dict[str, Any] = {"host": host, "port": 1883, "model_class": plan.get("model_class", "")}
    if plan.get("did"):
        row["did"] = str(plan["did"])
    if plan.get("mac"):
        row["mac"] = str(plan["mac"])
    return row


__all__ = ["CLASS_MODEL", "RootWizard", "WizardError", "default_runner", "gateway_entry"]
