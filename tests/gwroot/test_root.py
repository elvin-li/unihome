"""RootManager: classification, plans, and the dry-run / confirm gate."""
from __future__ import annotations

import pytest

from unihome.core.types import DeviceInfo
from unihome.transports.gateway_root.root import CONFIRM_TOKEN, RootManager
from unihome.transports.gateway_root.shell import ShellResult

from .conftest import FakeRunner


@pytest.fixture
def mgr() -> RootManager:
    return RootManager()


@pytest.mark.parametrize(
    "model,expected",
    [
        ("lumi.gateway.mgl03", "multimode_gw1"),
        ("lumi.gateway.mcn001", "multimode_gw2"),
        ("lumi.gateway.aqcn02", "aqara_hub"),
        ("xiaomi.router.rd08", "router_rd08"),
        ("lumi.sensor_ht.v1", "unknown"),
    ],
)
def test_classify(mgr, model, expected):
    assert mgr.classify(DeviceInfo(did="d", model=model)) == expected


def test_plan_shapes_and_methods(mgr):
    gw1 = mgr.plan(DeviceInfo(did="d", model="lumi.gateway.mgl03", ip="10.0.0.5", token="ab"))
    assert gw1.method == "telnet" and gw1.auto_runnable
    assert "10.0.0.5" in gw1.steps[0].command and "<token>" in gw1.steps[0].command

    rd08 = mgr.plan(DeviceInfo(did="d", model="xiaomi.router.rd08"))
    assert rd08.method == "ssh" and rd08.reaches_hub
    assert rd08.steps[0].manual  # user enables SSH in the admin UI

    unknown = mgr.plan(DeviceInfo(did="d", model="whatever"))
    assert unknown.method == "manual" and not unknown.auto_runnable


def test_plan_warns_when_token_missing(mgr):
    plan = mgr.plan(DeviceInfo(did="d", model="lumi.gateway.mgl03"))
    assert any("token" in w for w in plan.warnings)


async def test_enable_dry_run_is_noop(mgr):
    dev = DeviceInfo(did="d", model="lumi.gateway.mgl03", ip="10.0.0.5", token="ab")
    runner = FakeRunner()
    res = await mgr.enable(dev, dry_run=True, confirm=CONFIRM_TOKEN, runner=runner)
    assert res.executed is False
    assert runner.ran == []
    assert res.plan.model_class == "multimode_gw1"


async def test_enable_requires_confirm_token(mgr):
    dev = DeviceInfo(did="d", model="lumi.gateway.mgl03", ip="10.0.0.5", token="ab")
    runner = FakeRunner()
    res = await mgr.enable(dev, dry_run=False, confirm="yes", runner=runner)
    assert res.executed is False and runner.ran == []
    assert "confirm" in res.message


async def test_enable_runs_with_confirm(mgr):
    dev = DeviceInfo(did="d", model="lumi.gateway.mgl03", ip="10.0.0.5", token="ab")
    runner = FakeRunner(default=ShellResult(stdout="tcp 0.0.0.0:1883", exit_code=0))
    res = await mgr.enable(dev, dry_run=False, confirm=CONFIRM_TOKEN, runner=runner)
    assert res.executed is True and res.message == "ok"
    assert runner.connected and runner.closed
    assert len(runner.ran) == 3  # all three non-manual steps


async def test_enable_stops_on_failed_step(mgr):
    dev = DeviceInfo(did="d", model="lumi.gateway.mgl03", ip="10.0.0.5", token="ab")
    first = ("miiocli miotdevice -i 10.0.0.5 -t ab raw_command "
             "set_ip_info '[\"PUT=/data/bin/busybox telnetd -l /bin/sh\"]'")
    runner = FakeRunner(results={first: ShellResult(stdout="", exit_code=1)})
    res = await mgr.enable(dev, dry_run=False, confirm=CONFIRM_TOKEN, runner=runner)
    assert res.executed is True
    assert "step failed" in res.message
    assert len(runner.ran) == 1  # stopped after the first failure


async def test_enable_manual_plan_not_runnable(mgr):
    dev = DeviceInfo(did="d", model="whatever")
    res = await mgr.enable(dev, dry_run=False, confirm=CONFIRM_TOKEN, runner=FakeRunner())
    assert res.executed is False
    assert "manual" in res.message


def test_plan_never_shows_real_token(mgr):
    dev = DeviceInfo(did="d", model="lumi.gateway.mgl03", ip="10.0.0.5", token="feedfacefeedface")
    plan = mgr.plan(dev)
    assert all("feedfacefeedface" not in st.command for st in plan.steps)
    assert any("<token>" in st.command for st in plan.steps)


async def test_enable_runs_with_real_token_but_returns_redacted_plan(mgr):
    from unihome.transports.gateway_root.shell import ShellResult
    seen = []

    class R:
        async def connect(self): pass
        async def close(self): pass
        async def run(self, cmd):
            seen.append(cmd)
            return ShellResult(stdout="", exit_code=0)

    dev = DeviceInfo(did="d", model="lumi.gateway.mgl03", ip="10.0.0.5", token="feedfacefeedface")
    res = await mgr.enable(dev, dry_run=False, confirm="I-UNDERSTAND", runner=R())
    assert any("feedfacefeedface" in c for c in seen)
    assert all("feedfacefeedface" not in st.command for st in res.plan.steps)
