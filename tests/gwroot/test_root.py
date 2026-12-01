"""RootManager: classification, plans, and the dry-run / confirm gate."""
from __future__ import annotations

import pytest

from unihome.core.types import DeviceInfo
from unihome.transports.gateway_root.root import CONFIRM_TOKEN, RootManager
from unihome.transports.gateway_root.shell import ShellResult

from .conftest import FAKE_PUBKEY, FAKE_TOKEN, FakeHostRunner, FakeRunner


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
    gw1 = mgr.plan(DeviceInfo(did="d", model="lumi.gateway.mgl03", ip="10.0.0.5", token=FAKE_TOKEN))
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
    dev = DeviceInfo(did="d", model="lumi.gateway.mgl03", ip="10.0.0.5", token=FAKE_TOKEN)
    runner = FakeRunner()
    res = await mgr.enable(dev, dry_run=True, confirm=CONFIRM_TOKEN, runner=runner)
    assert res.executed is False
    assert runner.ran == []
    assert res.plan.model_class == "multimode_gw1"


async def test_enable_requires_confirm_token(mgr):
    dev = DeviceInfo(did="d", model="lumi.gateway.mgl03", ip="10.0.0.5", token=FAKE_TOKEN)
    runner = FakeRunner()
    res = await mgr.enable(dev, dry_run=False, confirm="yes", runner=runner)
    assert res.executed is False and runner.ran == []
    assert "confirm" in res.message


async def test_enable_runs_with_confirm(mgr):
    dev = DeviceInfo(did="d", model="lumi.gateway.mgl03", ip="10.0.0.5", token=FAKE_TOKEN)
    runner = FakeRunner(default=ShellResult(stdout="tcp 0.0.0.0:1883", exit_code=0))
    host = FakeHostRunner()
    res = await mgr.enable(dev, dry_run=False, confirm=CONFIRM_TOKEN, runner=runner,
                           host_runner=host, pubkey=FAKE_PUBKEY)
    assert res.executed is True and res.message == "ok"
    assert runner.connected and runner.closed
    assert len(host.ran) == 1 and host.ran[0][0] == "miiocli"
    assert len(runner.ran) == 2  # key upload + verify, on the device


async def test_enable_stops_on_failed_step(mgr):
    dev = DeviceInfo(did="d", model="lumi.gateway.mgl03", ip="10.0.0.5", token=FAKE_TOKEN)
    runner = FakeRunner()
    host = FakeHostRunner(ShellResult(stdout="", exit_code=1))
    res = await mgr.enable(dev, dry_run=False, confirm=CONFIRM_TOKEN, runner=runner,
                           host_runner=host)
    assert res.executed is True
    assert "step failed" in res.message
    assert len(host.ran) == 1
    assert runner.ran == [] and not runner.connected  # S5: device shell never opened


async def test_enable_manual_plan_not_runnable(mgr):
    dev = DeviceInfo(did="d", model="whatever")
    res = await mgr.enable(dev, dry_run=False, confirm=CONFIRM_TOKEN, runner=FakeRunner())
    assert res.executed is False
    assert "manual" in res.message


def test_plan_never_shows_real_token(mgr):
    dev = DeviceInfo(did="d", model="lumi.gateway.mgl03", ip="10.0.0.5", token=FAKE_TOKEN)
    plan = mgr.plan(dev)
    assert all(FAKE_TOKEN not in st.command for st in plan.steps)
    assert any("<token>" in st.command for st in plan.steps)


async def test_enable_runs_with_real_token_but_returns_redacted_plan(mgr):
    dev = DeviceInfo(did="d", model="lumi.gateway.mgl03", ip="10.0.0.5", token=FAKE_TOKEN)
    host = FakeHostRunner()
    res = await mgr.enable(dev, dry_run=False, confirm="I-UNDERSTAND", runner=FakeRunner(),
                           host_runner=host)
    assert any(FAKE_TOKEN in a for argv in host.ran for a in argv)
    assert all(FAKE_TOKEN not in st.command for st in res.plan.steps)
    assert all(FAKE_TOKEN not in " ".join(st.argv) for st in res.plan.steps)


# -- R2 sec regressions (S3, S5) -------------------------------------------

@pytest.mark.parametrize("ip", ["10.0.0.5; reboot", "$(id)", "10.0.0.5 -oX", "gw.local", ""])
def test_s3_plan_rejects_non_ip_literal(mgr, ip):
    dev = DeviceInfo(did="d", model="lumi.gateway.mgl03", ip=ip or "x y", token=FAKE_TOKEN)
    with pytest.raises(ValueError):
        mgr.plan(dev)


@pytest.mark.parametrize("token", ["ab", "x" * 32, FAKE_TOKEN + "; reboot", "`id`" + "0" * 28])
def test_s3_plan_rejects_non_hex_token(mgr, token):
    dev = DeviceInfo(did="d", model="lumi.gateway.mgl03", ip="10.0.0.5", token=token)
    with pytest.raises(ValueError):
        mgr.plan(dev)


def test_s3_pubkey_validated_and_quoted(mgr):
    dev = DeviceInfo(did="d", model="lumi.gateway.mgl03", ip="10.0.0.5", token=FAKE_TOKEN)
    with pytest.raises(ValueError):
        mgr.plan(dev, pubkey="ssh-ed25519 AAAA'; reboot; '")
    plan = mgr.plan(dev, pubkey=FAKE_PUBKEY)
    key = next(s for s in plan.steps if "authorized_keys" in s.command)
    assert f"'{FAKE_PUBKEY}'" in key.command  # shlex-quoted
    assert "/tmp/uh.pub" not in key.command


def test_s5_key_step_is_manual_without_pubkey(mgr):
    dev = DeviceInfo(did="d", model="lumi.gateway.mgl03", ip="10.0.0.5", token=FAKE_TOKEN)
    plan = mgr.plan(dev)
    assert all("/tmp/uh.pub" not in s.command for s in plan.steps)
    assert any(s.manual and "authorized_keys" in s.description for s in plan.steps)


def test_s5_host_step_is_argv_not_shell(mgr):
    dev = DeviceInfo(did="d", model="lumi.gateway.mgl03", ip="10.0.0.5", token=FAKE_TOKEN)
    plan = mgr.plan(dev, reveal_token=True)
    first = plan.steps[0]
    assert first.where == "host" and first.argv[:3] == ("miiocli", "miotdevice", "-i")
    assert first.argv[3] == "10.0.0.5" and first.argv[5] == FAKE_TOKEN
    assert all(s.where == "device" for s in plan.steps[1:])


async def test_s5_host_steps_run_before_device_connect(mgr):
    order: list[str] = []

    class Host:
        async def run_argv(self, argv, *, timeout=30.0):
            order.append("host")
            return ShellResult(stdout="", exit_code=0)

    class Dev(FakeRunner):
        async def connect(self):
            order.append("connect")
            await super().connect()

        async def run(self, command, *, timeout=15.0):
            order.append("device")
            return await super().run(command)

    dev = DeviceInfo(did="d", model="lumi.gateway.aqcn02", ip="10.0.0.5", token=FAKE_TOKEN)
    res = await mgr.enable(dev, dry_run=False, confirm=CONFIRM_TOKEN, runner=Dev(),
                           host_runner=Host())
    assert res.message == "ok"
    assert order == ["host", "connect", "device"]


async def test_s2_enable_refuses_without_token(mgr):
    dev = DeviceInfo(did="d", model="lumi.gateway.mgl03", ip="10.0.0.5")
    host, runner = FakeHostRunner(), FakeRunner()
    res = await mgr.enable(dev, dry_run=False, confirm=CONFIRM_TOKEN, runner=runner,
                           host_runner=host)
    assert res.executed is False and "token" in res.message
    assert host.ran == [] and runner.ran == []


async def test_local_exec_runner_missing_binary_is_failure():
    from unihome.transports.gateway_root.root import LocalExecRunner
    res = await LocalExecRunner().run_argv(["/nonexistent/uh-no-such-binary", "x"])
    assert res.exit_code == 127 and not res.ok


def test_forced_model_class_still_validates(mgr):
    dev = DeviceInfo(did="d", model="", ip="1.2.3.4;id", token=FAKE_TOKEN)
    with pytest.raises(ValueError):
        mgr.plan(dev, model_class="multimode_gw1")
    ok = mgr.plan(DeviceInfo(did="d", model="", ip="1.2.3.4"), model_class="router_rd08")
    assert ok.model_class == "router_rd08"


async def test_s5_enable_never_execs_host_steps_implicitly(mgr):
    dev = DeviceInfo(did="d", model="lumi.gateway.mgl03", ip="10.0.0.5", token=FAKE_TOKEN)
    runner = FakeRunner()
    res = await mgr.enable(dev, dry_run=False, confirm=CONFIRM_TOKEN, runner=runner)
    assert res.executed is False and "host_runner" in res.message
    assert runner.ran == [] and not runner.connected


async def test_rd08_has_no_host_steps_and_runs_on_device_only(mgr):
    dev = DeviceInfo(did="d", model="xiaomi.router.rd08", ip="10.0.0.1")
    runner = FakeRunner()
    res = await mgr.enable(dev, dry_run=False, confirm=CONFIRM_TOKEN, runner=runner)
    assert res.message == "ok" and len(runner.ran) == 3
