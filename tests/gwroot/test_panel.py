"""Panel-facing async API: detect / plan / execute, with defaults for all opts."""
from __future__ import annotations

import pytest

from unihome.transports.gateway_root import panel
from unihome.transports.gateway_root.root import CONFIRM_TOKEN

from .conftest import FakeRunner


async def test_detect_with_model_hint():
    out = await panel.detect("10.0.0.5", model="lumi.gateway.mgl03")
    assert out["profile"] == "multimode_gw1"
    assert out["method"] == "telnet"
    assert out["recognised"] is True
    assert out["host"] == "10.0.0.5"


async def test_detect_uses_injected_fetcher():
    async def fetcher(host):
        return {"model": "xiaomi.router.rd08", "did": "router.1"}

    out = await panel.detect("10.0.0.1", info_fetcher=fetcher)
    assert out["profile"] == "router_rd08"
    assert out["reaches_hub"] is True
    assert out["did"] == "router.1"


async def test_detect_unknown_when_no_info():
    out = await panel.detect("10.0.0.9")
    assert out["profile"] == "unknown"
    assert out["recognised"] is False


async def test_detect_survives_fetcher_error():
    async def boom(host):
        raise RuntimeError("no route")

    out = await panel.detect("10.0.0.9", info_fetcher=boom)
    assert out["profile"] == "unknown"


async def test_plan_returns_serialisable_dry_run():
    p = await panel.plan("10.0.0.5", model="lumi.gateway.mgl03", token="tok")
    assert p["requires_confirm"] is True
    assert p["confirm_token"] == CONFIRM_TOKEN
    assert p["method"] == "telnet" and p["auto_runnable"] is True
    assert isinstance(p["steps"], list) and p["steps"][0]["command"]
    assert "tok" in p["steps"][0]["command"]


async def test_plan_accepts_detect_dict():
    detected = await panel.detect("10.0.0.5", model="lumi.gateway.aqcn02")
    p = await panel.plan("10.0.0.5", detected)
    assert p["model_class"] == "aqara_hub"


async def test_plan_from_profile_class_only():
    p = await panel.plan("10.0.0.5", "router_rd08")
    assert p["model_class"] == "router_rd08" and p["method"] == "ssh"


async def test_execute_blocked_without_confirm():
    p = await panel.plan("10.0.0.5", model="lumi.gateway.mgl03", token="tok")
    res = await panel.execute(p, runner=FakeRunner())
    assert res["executed"] is False
    assert CONFIRM_TOKEN in res["message"]


async def test_execute_runs_with_confirm_and_injected_runner():
    p = await panel.plan("10.0.0.5", model="lumi.gateway.mgl03", token="tok")
    runner = FakeRunner()
    res = await panel.execute(p, confirm=CONFIRM_TOKEN, runner=runner)
    assert res["executed"] is True and res["message"] == "ok"
    assert len(res["results"]) == 3
    assert runner.connected and runner.closed


async def test_execute_manual_plan_noop():
    p = await panel.plan("10.0.0.9", model="unknown-model")
    res = await panel.execute(p, confirm=CONFIRM_TOKEN, runner=FakeRunner())
    assert res["executed"] is False
    assert "manual" in res["message"]


async def test_execute_reports_failed_step():
    p = await panel.plan("10.0.0.5", model="lumi.gateway.mgl03", token="tok")
    from unihome.transports.gateway_root.shell import ShellResult
    cmd = p["steps"][0]["command"]
    runner = FakeRunner(results={cmd: ShellResult(stdout="", exit_code=2)})
    res = await panel.execute(p, confirm=CONFIRM_TOKEN, runner=runner)
    assert res["executed"] is True
    assert "step failed" in res["message"]
    assert len(runner.ran) == 1
