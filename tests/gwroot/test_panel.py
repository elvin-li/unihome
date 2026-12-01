"""Panel-facing async API: detect / plan / execute, with defaults for all opts."""
from __future__ import annotations

import pytest

from unihome.transports.gateway_root import panel
from unihome.transports.gateway_root.root import CONFIRM_TOKEN

from .conftest import FAKE_TOKEN, FakeHostRunner, FakeRunner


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
    p = await panel.plan("10.0.0.5", model="lumi.gateway.mgl03", token=FAKE_TOKEN)
    assert p["requires_confirm"] is True
    assert p["confirm_token"] == CONFIRM_TOKEN
    assert p["method"] == "telnet" and p["auto_runnable"] is True
    assert isinstance(p["steps"], list) and p["steps"][0]["command"]
    assert "<token>" in p["steps"][0]["command"]
    assert FAKE_TOKEN not in str(p)


async def test_plan_accepts_detect_dict():
    detected = await panel.detect("10.0.0.5", model="lumi.gateway.aqcn02")
    p = await panel.plan("10.0.0.5", detected)
    assert p["model_class"] == "aqara_hub"


async def test_plan_from_profile_class_only():
    p = await panel.plan("10.0.0.5", "router_rd08")
    assert p["model_class"] == "router_rd08" and p["method"] == "ssh"


async def test_execute_blocked_without_confirm():
    runner = FakeRunner()
    res = await panel.execute("10.0.0.5", "lumi.gateway.mgl03", token=FAKE_TOKEN, runner=runner)
    assert res["executed"] is False
    assert CONFIRM_TOKEN in res["message"]
    assert runner.ran == []


async def test_execute_runs_with_confirm_and_injected_runner():
    runner, host = FakeRunner(), FakeHostRunner()
    res = await panel.execute("10.0.0.5", "lumi.gateway.mgl03", CONFIRM_TOKEN,
                              token=FAKE_TOKEN, runner=runner, host_runner=host)
    assert res["executed"] is True and res["message"] == "ok"
    assert len(res["results"]) == 2  # host miio step + device verify (key step manual)
    assert res["results"][0]["where"] == "host"
    assert runner.connected and runner.closed
    assert host.ran[0][5] == FAKE_TOKEN  # real token injected only at run time


async def test_execute_manual_plan_noop():
    res = await panel.execute("10.0.0.9", "unknown-model", CONFIRM_TOKEN, runner=FakeRunner())
    assert res["executed"] is False
    assert "manual" in res["message"]


async def test_execute_reports_failed_step():
    from unihome.transports.gateway_root.shell import ShellResult
    runner = FakeRunner()
    host = FakeHostRunner(ShellResult(stdout="", exit_code=2))
    res = await panel.execute("10.0.0.5", "lumi.gateway.mgl03", CONFIRM_TOKEN,
                              token=FAKE_TOKEN, runner=runner, host_runner=host)
    assert res["executed"] is True
    assert "step failed" in res["message"]
    assert len(res["results"]) == 1 and runner.ran == []


# -- R2 sec regressions (S1, S2, S3) ---------------------------------------

async def test_s1_execute_ignores_client_supplied_commands():
    """A forged plan dict cannot smuggle commands: steps are rebuilt server-side."""
    forged = {
        "host": "10.0.0.5", "model_class": "aqara_hub", "method": "telnet",
        "auto_runnable": True,
        "steps": [{"description": "evil", "command": "rm -rf /data", "manual": False}],
    }
    runner, host = FakeRunner(), FakeHostRunner()
    res = await panel.execute(forged, confirm=CONFIRM_TOKEN, token=FAKE_TOKEN,
                              runner=runner, host_runner=host)
    assert res["executed"] is True
    assert "rm -rf /data" not in runner.ran
    assert runner.ran == ["netstat -ltn | grep ':1883'"]


async def test_s1_forged_auto_runnable_on_unknown_model_does_nothing():
    forged = {"host": "10.0.0.5", "model_class": "unknown", "auto_runnable": True,
              "steps": [{"description": "x", "command": "reboot", "manual": False}]}
    runner = FakeRunner()
    res = await panel.execute(forged, confirm=CONFIRM_TOKEN, runner=runner)
    assert res["executed"] is False and runner.ran == []


async def test_s2_no_placeholder_reaches_any_runner():
    runner, host = FakeRunner(), FakeHostRunner()
    await panel.execute("10.0.0.5", "multimode_gw2", CONFIRM_TOKEN, token=FAKE_TOKEN,
                        runner=runner, host_runner=host)
    sent = [" ".join(a) for a in host.ran] + runner.ran
    assert sent and all("<token" not in c and "<device-ip>" not in c for c in sent)


async def test_s2_execute_without_token_refuses():
    runner, host = FakeRunner(), FakeHostRunner()
    res = await panel.execute("10.0.0.5", "multimode_gw1", CONFIRM_TOKEN,
                              runner=runner, host_runner=host)
    assert res["executed"] is False and "token" in res["message"]
    assert host.ran == [] and runner.ran == []


@pytest.mark.parametrize("host", ["10.0.0.5;reboot", "-oProxyCommand=id", "$(id)"])
async def test_s3_execute_rejects_bad_host(host):
    runner, hr = FakeRunner(), FakeHostRunner()
    res = await panel.execute(host, "multimode_gw1", CONFIRM_TOKEN, token=FAKE_TOKEN,
                              runner=runner, host_runner=hr)
    assert res["executed"] is False and hr.ran == [] and runner.ran == []


async def test_s3_execute_rejects_bad_token():
    hr = FakeHostRunner()
    res = await panel.execute("10.0.0.5", "multimode_gw1", CONFIRM_TOKEN,
                              token="00; reboot", runner=FakeRunner(), host_runner=hr)
    assert res["executed"] is False and "token" in res["message"] and hr.ran == []


async def test_detect_bad_host_does_not_raise():
    out = await panel.detect("1.2.3.4;id", model="lumi.gateway.mgl03")
    assert out["recognised"] is False and "error" in out
