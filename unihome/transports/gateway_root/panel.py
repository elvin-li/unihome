"""Panel-facing async API for the rooted-gateway wizard.

UI_CONFIG.md (user decision 2026-12-01): there is ONE interface, the daemon web
panel, and no CLI-only feature. The rooted-gateway wizard in the panel drives
the whole root flow, so the flow is exposed here as three plain async functions
that return JSON-serialisable dicts and have a default for every option:

* ``await detect(host)``                     -> model / profile for a host.
* ``await plan(host, profile)``              -> the dry-run step plan.
* ``await execute(host, profile, confirm="...", token=...)`` -> runs it, gated
  by the confirm word.

``execute`` never takes commands from the caller: it rebuilds the plan here
from ``(host, profile)`` and injects the real token only at run time. A plan
dict from :func:`plan` may be passed as ``host``; only its ``host`` /
``model`` / ``did`` / ``model_class`` fields are read, its steps are ignored.

The panel shows ``plan(...)`` first; a real run happens only when the user types
the confirm word, which the panel passes to ``execute``. Nothing here reaches
the network unless a caller injects a real fetcher/runner, so tests stay offline.
"""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from unihome.core.types import DeviceInfo

from .root import CONFIRM_TOKEN, HostRunner, LocalExecRunner, RootManager, RootPlan
from .shell import ShellRunner, SshShell, TelnetShell

_LOG = logging.getLogger(__name__)

# async callable the daemon injects to read a device's miIO info / model.
# Default is offline-safe: it returns nothing, so detection falls back to hints.
InfoFetcher = Callable[[str], Awaitable[dict[str, Any]]]
RunnerFactory = Callable[[str, str], ShellRunner]  # (method, host) -> runner

_manager = RootManager()


async def _no_fetch(host: str) -> dict[str, Any]:
    return {}


def _default_runner_factory(method: str, host: str) -> ShellRunner:
    if method == "ssh":
        return SshShell(host)
    return TelnetShell(host)


def _plan_to_dict(plan: RootPlan, *, host: str) -> dict[str, Any]:
    return {
        "host": host,
        "model_class": plan.model_class,
        "method": plan.method,
        "reaches_hub": plan.reaches_hub,
        "auto_runnable": plan.auto_runnable,
        "requires_confirm": True,
        "confirm_token": CONFIRM_TOKEN,
        "warnings": list(plan.warnings),
        "steps": [
            {"description": s.description, "command": s.command, "manual": s.manual,
             "where": s.where}
            for s in plan.steps
        ],
    }


async def detect(
    host: str,
    *,
    info_fetcher: InfoFetcher | None = None,
    model: str | None = None,
    did: str | None = None,
) -> dict[str, Any]:
    """Identify the gateway/router class for ``host``.

    ``model`` (and ``did``) are optional hints; when absent an injected
    ``info_fetcher`` is asked for ``{"model": ..., "did": ...}``. With neither,
    the profile is ``unknown`` and the panel asks the user to pick a model.
    """
    info: dict[str, Any] = {}
    if model is None:
        fetcher = info_fetcher or _no_fetch
        try:
            info = await fetcher(host) or {}
        except Exception as exc:  # detection must never raise into the panel
            _LOG.debug("detect: info_fetcher failed for %s: %s", host, exc)
            info = {}
    resolved_model = model or info.get("model") or ""
    resolved_did = did or info.get("did") or f"gwroot:{host}"
    device = DeviceInfo(did=resolved_did, model=resolved_model, ip=host)
    profile = _manager.classify(device)
    try:
        plan = _manager.plan(device)
    except ValueError as exc:
        return {"host": host, "did": resolved_did, "model": resolved_model,
                "profile": "unknown", "method": "manual", "reaches_hub": False,
                "recognised": False, "error": str(exc)}
    return {
        "host": host,
        "did": resolved_did,
        "model": resolved_model,
        "profile": profile,
        "method": plan.method,
        "reaches_hub": plan.reaches_hub,
        "recognised": profile != "unknown",
    }


def _resolve(
    host: str | dict[str, Any],
    profile: str | dict[str, Any] | None,
    model: str | None,
    did: str | None,
) -> tuple[str, str | None, str | None, str | None]:
    """Normalise (host, profile) into (host, model, did, model_class)."""
    if isinstance(host, dict):
        d = host
        host = str(d.get("host") or "")
        model = model or d.get("model")
        did = did or d.get("did")
        if profile is None:
            profile = d.get("profile") or d.get("model_class")
    if isinstance(profile, dict):
        model = model or profile.get("model")
        did = did or profile.get("did")
        klass = profile.get("profile") or profile.get("model_class")
    else:
        klass = profile
        if klass and not RootManager.known_class(klass) and not model:
            model = klass  # a model string passed as profile
    return host, model, did, klass


async def plan(
    host: str,
    profile: str | dict[str, Any] | None = None,
    *,
    model: str | None = None,
    did: str | None = None,
    token: str | None = None,
    pubkey: str | None = None,
) -> dict[str, Any]:
    """Return the dry-run plan for a host.

    ``profile`` accepts a model string, a model-class string, or the dict returned by
    :func:`detect` (its ``model``/``did`` are reused). The result is a
    JSON-serialisable plan the panel renders; nothing runs. The token is never
    in the result. Raises ``ValueError`` for a malformed host, token or key.
    """
    host, model, did, klass = _resolve(host, profile, model, did)
    device = DeviceInfo(did=did or f"gwroot:{host}", model=model or "", ip=host, token=token)
    built = _manager.plan(device, model_class=klass, pubkey=pubkey)
    return _plan_to_dict(built, host=host)


async def execute(
    host: str | dict[str, Any],
    profile: str | dict[str, Any] | None = None,
    confirm: str = "",
    *,
    model: str | None = None,
    did: str | None = None,
    token: str | None = None,
    pubkey: str | None = None,
    runner: ShellRunner | None = None,
    runner_factory: RunnerFactory | None = None,
    host_runner: HostRunner | None = None,
    username: str | None = None,
    password: str | None = None,
) -> dict[str, Any]:
    """Rebuild the plan for ``(host, profile)`` server-side and run it.

    A real run needs ``confirm == "I-UNDERSTAND"`` and an auto-runnable plan. Any
    other case is a no-op that reports why. A ``runner`` may be injected (tests);
    otherwise one is built from the plan's ``method`` and ``host``.
    """
    host, model, did, klass = _resolve(host, profile, model, did)

    def _noop(message: str) -> dict[str, Any]:
        return {"executed": False, "host": host, "message": message, "results": []}

    if confirm != CONFIRM_TOKEN:
        return _noop(f'not executed: type the confirm word "{CONFIRM_TOKEN}" to run')
    device = DeviceInfo(did=did or f"gwroot:{host}", model=model or "", ip=host, token=token)
    try:
        shown = _manager.plan(device, model_class=klass, pubkey=pubkey)
    except ValueError as exc:
        return _noop(f"not executed: {exc}")
    if not shown.auto_runnable:
        return _noop("not executed: plan has no auto-runnable steps; follow it manually")

    if runner is None:
        factory = runner_factory or _default_runner_factory
        runner = factory(shown.method, host)
        if username is not None and hasattr(runner, "username"):
            runner.username = username  # type: ignore[attr-defined]
        if password is not None and hasattr(runner, "_password"):
            runner._password = password  # type: ignore[attr-defined]

    res = await _manager.enable(
        device, dry_run=False, confirm=confirm, runner=runner,
        host_runner=host_runner or LocalExecRunner(), model_class=klass, pubkey=pubkey,
    )
    runnable = [s for s in shown.steps if not s.manual and (s.command or s.argv)]
    ordered = [s for s in runnable if s.where == "host"] + [
        s for s in runnable if s.where == "device"]
    results = [
        {
            "description": step.description,
            "where": step.where,
            "stdout": r.stdout,
            "stderr": r.stderr,
            "exit_code": r.exit_code,
            "ok": r.ok,
        }
        for step, r in zip(ordered, res.results, strict=False)
    ]
    return {"executed": res.executed, "host": host, "message": res.message, "results": results}
