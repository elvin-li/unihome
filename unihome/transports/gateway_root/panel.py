"""Panel-facing async API for the rooted-gateway wizard.

UI_CONFIG.md (user decision 2026-12-01): there is ONE interface, the daemon web
panel, and no CLI-only feature. The rooted-gateway wizard in the panel drives
the whole root flow, so the flow is exposed here as three plain async functions
that return JSON-serialisable dicts and have a default for every option:

* ``await detect(host)``                     -> model / profile for a host.
* ``await plan(host, profile)``              -> the dry-run step plan.
* ``await execute(plan, confirm="...")``     -> runs it, gated by the confirm word.

The panel shows ``plan(...)`` first; a real run happens only when the user types
the confirm word, which the panel passes to ``execute``. Nothing here reaches
the network unless a caller injects a real fetcher/runner, so tests stay offline.
"""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from unihome.core.types import DeviceInfo

from .root import CONFIRM_TOKEN, RootManager, RootPlan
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
            {"description": s.description, "command": s.command, "manual": s.manual}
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
            _LOG.info("detect: info_fetcher failed for %s: %s", host, exc)
            info = {}
    resolved_model = model or info.get("model") or ""
    resolved_did = did or info.get("did") or f"gwroot:{host}"
    device = DeviceInfo(did=resolved_did, model=resolved_model, ip=host)
    profile = _manager.classify(device)
    plan = _manager.plan(device)
    return {
        "host": host,
        "did": resolved_did,
        "model": resolved_model,
        "profile": profile,
        "method": plan.method,
        "reaches_hub": plan.reaches_hub,
        "recognised": profile != "unknown",
    }


async def plan(
    host: str,
    profile: str | dict[str, Any] | None = None,
    *,
    model: str | None = None,
    did: str | None = None,
    token: str | None = None,
) -> dict[str, Any]:
    """Return the dry-run plan for a host.

    ``profile`` accepts a model string, a model-class string, or the dict that
    :func:`detect` returned (its ``model``/``did`` are reused). The result is a
    JSON-serialisable plan the panel renders; nothing runs.
    """
    if isinstance(profile, dict):
        model = model or profile.get("model")
        did = did or profile.get("did")
        profile_str = profile.get("profile")
    else:
        profile_str = profile

    device = DeviceInfo(
        did=did or f"gwroot:{host}",
        model=model or "",
        ip=host,
        token=token,
    )
    built = _manager.plan(device)
    # If only a model-class name was supplied (no model string matched), honour it.
    if built.model_class == "unknown" and profile_str and profile_str != "unknown":
        forced = DeviceInfo(did=device.did, model="", ip=host, token=token)
        builder = getattr(_manager, f"_plan_{profile_str}", None)
        if builder is not None:
            built = builder(host, "<token>" if token else "<token-required>")
    return _plan_to_dict(built, host=host)


async def execute(
    plan: dict[str, Any],
    confirm: str = "",
    *,
    runner: ShellRunner | None = None,
    runner_factory: RunnerFactory | None = None,
    username: str | None = None,
    password: str | None = None,
) -> dict[str, Any]:
    """Execute a plan returned by :func:`plan`, gated by the confirm word.

    A real run needs ``confirm == "I-UNDERSTAND"`` and an auto-runnable plan. Any
    other case is a no-op that reports why. A ``runner`` may be injected (tests);
    otherwise one is built from the plan's ``method`` and ``host``.
    """
    host = plan.get("host", "")
    method = plan.get("method", "manual")
    steps = plan.get("steps", [])

    if confirm != CONFIRM_TOKEN:
        return {
            "executed": False,
            "host": host,
            "message": f'not executed: type the confirm word "{CONFIRM_TOKEN}" to run',
            "results": [],
        }
    if not plan.get("auto_runnable"):
        return {
            "executed": False,
            "host": host,
            "message": "not executed: plan has no auto-runnable steps; follow it manually",
            "results": [],
        }

    if runner is None:
        factory = runner_factory or _default_runner_factory
        runner = factory(method, host)
        if username is not None and hasattr(runner, "username"):
            runner.username = username  # type: ignore[attr-defined]
        if password is not None and hasattr(runner, "_password"):
            runner._password = password  # type: ignore[attr-defined]

    results: list[dict[str, Any]] = []
    message = "ok"
    executed = True
    await runner.connect()
    try:
        for step in steps:
            if step.get("manual") or not step.get("command"):
                continue
            res = await runner.run(step["command"])
            results.append(
                {
                    "description": step["description"],
                    "stdout": res.stdout,
                    "stderr": res.stderr,
                    "exit_code": res.exit_code,
                    "ok": res.ok,
                }
            )
            if not res.ok:
                message = f"step failed: {step['description']} (exit {res.exit_code})"
                break
    finally:
        await runner.close()
    return {"executed": executed, "host": host, "message": message, "results": results}
