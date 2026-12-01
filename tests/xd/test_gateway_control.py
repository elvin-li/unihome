"""PARITY P1-2: gateway control (pair, stop pairing, remove a child, reboot), each a dry-run
preview first; a real run needs dry_run off plus confirm = the action (reboot: root word)."""
from __future__ import annotations

import json

import pytest
from homeassistant.core import ServiceCall

from custom_components.unihome import services as svc
from unihome.core.bus import EventBus
from unihome.core.types import TransportKind
from unihome.transports.gateway_root import GatewayRootConfig, GatewayRootTransport, ShellResult
from unihome.transports.gateway_root.control import ControlError, execute, plan

from tests.xa.conftest import XaHarness

GW = "192.0.2.50"
CHILD = "lumi.158d0001a2b3c4"


class FakeBridge:
    def __init__(self) -> None:
        self.connected = True
        self.sent: list[tuple[str, dict]] = []
        self.devices: dict = {}
        self.on_state = None

    async def publish(self, topic, payload: bytes) -> None:
        self.sent.append((topic, json.loads(payload)))

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass


class FakeShell:
    instances: list[FakeShell] = []

    def __init__(self, host) -> None:
        self.host, self.ran, self.closed = host, [], False
        FakeShell.instances.append(self)

    async def connect(self) -> None:
        pass

    async def run(self, command, *, timeout=15.0):
        self.ran.append(command)
        return ShellResult(stdout="", exit_code=0)

    async def close(self) -> None:
        self.closed = True


def gw() -> tuple[GatewayRootTransport, FakeBridge]:
    b = FakeBridge()
    return GatewayRootTransport(EventBus(), GatewayRootConfig(host=GW), bridge=b), b


# ------------------------------------------------------------------ plans


def test_plans_name_exactly_what_is_sent():
    p = plan("pair", GW)
    assert [s.payload for s in p.steps] == [
        {"cmd": "write", "did": "lumi.0", "params": [{"res_name": "8.0.2109", "value": 60}]}]
    assert p.steps[0].target == "zigbee/send" and not p.needs_root_word
    assert plan("pair_stop", GW).steps[0].payload["params"][0]["value"] == 0
    assert plan("pair", GW, seconds=999).steps[0].payload["params"][0]["value"] == 254
    r = plan("remove", GW, did=CHILD)
    assert r.steps[0].payload["params"] == [{"res_name": "8.0.2082", "value": CHILD}] and r.warning
    rb = plan("reboot", GW)
    assert rb.steps[0].via == "shell" and rb.steps[0].payload == "reboot" and rb.needs_root_word
    with pytest.raises(ControlError):
        plan("remove", GW, did="1234; reboot")
    with pytest.raises(ControlError):
        plan("factory_reset", GW)


async def test_nothing_is_sent_without_dry_run_off_and_confirm():
    t, b = gw()
    res = await t.control("pair")                                   # default: dry run
    assert res["ran"] is False and res["reason"] == "dry_run" and b.sent == []
    res = await t.control("pair", dry_run=False)                    # no confirm
    assert res["ran"] is False and "confirm" in res["reason"] and b.sent == []
    res = await t.control("pair", dry_run=False, confirm="remove")  # wrong confirm
    assert res["ran"] is False and b.sent == []
    res = await t.control("pair", dry_run=False, confirm="pair")
    assert res["ran"] is True and b.sent == [("zigbee/send", res["plan"]["steps"][0]["payload"])]


async def test_reboot_needs_root_word_and_a_shell():
    p = plan("reboot", GW)
    sh = FakeShell(GW)
    res = await execute(p, dry_run=False, confirm="reboot", shell=sh)
    assert res["ran"] is False and sh.ran == []
    res = await execute(p, dry_run=False, confirm="reboot", root_word="I-UNDERSTAND", shell=sh)
    assert res["ran"] is True and sh.ran == ["reboot"] and sh.closed
    with pytest.raises(ControlError):
        await execute(p, dry_run=False, confirm="reboot", root_word="I-UNDERSTAND", shell=None)


async def test_disconnected_gateway_refuses_real_run():
    t, b = gw()
    b.connected = False
    assert (await t.control("pair"))["ran"] is False                 # preview still works
    with pytest.raises(ControlError):
        await t.control("pair", dry_run=False, confirm="pair")


# ------------------------------------------------------------------ HA service


async def test_service_previews_then_runs(hass, spec_loader):
    h = XaHarness(hass, spec_loader)
    h.add(TransportKind.GATEWAY_ROOT, [])
    bridges: list[FakeBridge] = []

    def make(ctx, spec):
        b = FakeBridge()
        bridges.append(b)
        return GatewayRootTransport(ctx.bus, GatewayRootConfig(host=ctx.options["host"]), bridge=b)

    h.custom[TransportKind.GATEWAY_ROOT] = make
    hass.data["unihome"]["gateway_shell"] = FakeShell
    await h.setup(options={"gateways": [{"host": GW}]})
    assert bridges

    res = await svc._gateway_control(hass, ServiceCall("unihome", "gateway_control", {"action": "pair"}))
    assert res["ran"] is False and res["plan"]["gateway"] == GW and bridges[0].sent == []
    res = await svc._gateway_control(hass, ServiceCall("unihome", "gateway_control", {
        "action": "remove", "device": CHILD, "gateway": GW, "dry_run": False, "confirm": "remove"}))
    assert res["ran"] is True and bridges[0].sent[-1][1]["params"][0]["value"] == CHILD
    FakeShell.instances.clear()
    res = await svc._gateway_control(hass, ServiceCall("unihome", "gateway_control", {
        "action": "reboot", "dry_run": False, "confirm": "reboot", "root_word": "I-UNDERSTAND"}))
    assert res["ran"] is True and FakeShell.instances[0].host == GW and FakeShell.instances[0].ran == ["reboot"]


class DyingShell(FakeShell):
    """The link dies with the reboot; closing it fails too."""

    def __init__(self, host, command_error=True) -> None:
        super().__init__(host)
        self.command_error = command_error

    async def run(self, command, *, timeout=15.0):
        self.ran.append(command)
        if self.command_error:
            raise ConnectionResetError("gone")
        return ShellResult(stdout="", exit_code=1)

    async def close(self) -> None:
        raise OSError("already closed")


async def test_reboot_link_drop_counts_as_ok_and_close_errors_are_ignored():
    p = plan("reboot", GW)
    res = await execute(p, dry_run=False, confirm="reboot", root_word="I-UNDERSTAND", shell=DyingShell(GW))
    assert res["ran"] and res["results"][0]["ok"] is True
    res = await execute(p, dry_run=False, confirm="reboot", root_word="I-UNDERSTAND",
                        shell=DyingShell(GW, command_error=False))
    assert res["results"][0]["ok"] is False                # non-zero exit reported


async def test_non_reboot_shell_failure_is_not_ok():
    from unihome.transports.gateway_root.control import ControlPlan, ControlStep

    p = ControlPlan(action="x", gateway=GW, steps=[ControlStep("shell", "shell", "uptime", "u")])
    res = await execute(p, dry_run=False, confirm="x", shell=DyingShell(GW))
    assert res["results"][0]["ok"] is False


async def test_mqtt_step_without_publish_is_refused():
    with pytest.raises(ControlError, match="MQTT"):
        await execute(plan("pair", GW), dry_run=False, confirm="pair", publish=None)
