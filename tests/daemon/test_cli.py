import asyncio
import json
import socket

import pytest

from unihome.cli import main as cli
from unihome.core.bus import EventBus
from unihome.core.types import PropKey
from unihome.daemon.config import HttpConfig
from unihome.daemon.demo import LAMP, DemoHub
from unihome.daemon.http_api import HttpApi
from unihome.daemon.metrics import Metrics


@pytest.fixture
async def server(monkeypatch):
    hub = DemoHub(EventBus())
    api = HttpApi(HttpConfig(port=0, token="tok"), hub, Metrics())
    await api.start()
    api.hub = hub
    api.url = f"http://127.0.0.1:{api.port}"
    monkeypatch.setenv("UNIHOME_TOKEN", "tok")
    yield api
    await api.stop()


async def run(server, capsys, *argv):
    """cli.main uses asyncio.run, so call it from a worker thread."""
    code = await asyncio.to_thread(cli.main, [*argv])
    out = capsys.readouterr()
    return code, out.out, out.err


async def test_devices_table_and_json(server, capsys):
    code, out, _ = await run(server, capsys, "devices", "--url", server.url)
    assert code == 0 and "demo.lamp" in out and "Demo sensor" in out and out.splitlines()[0].startswith("DID")
    code, out, _ = await run(server, capsys, "devices", "--url", server.url, "--json")
    assert [d["did"] for d in json.loads(out)["devices"]] == ["demo.lamp", "demo.sensor"]


async def test_get_set_action_latency(server, capsys):
    code, out, _ = await run(server, capsys, "get", LAMP, "2", "2", "--url", server.url)
    assert (code, out.strip()) == (0, "50")
    code, out, _ = await run(server, capsys, "set", LAMP, "2", "1", "true", "--url", server.url)
    assert (code, out.strip()) == (0, "ok") and server.hub.props[PropKey(LAMP, 2, 1)] is True
    code, out, _ = await run(server, capsys, "set", LAMP, "2", "9", "1", "--url", server.url)
    assert code == 1 and "failed" in out
    code, out, _ = await run(server, capsys, "action", LAMP, "4", "1", "7", '"x"', "--url", server.url)
    assert code == 0 and server.hub.action_calls[0].params == (7, "x")
    code, out, _ = await run(server, capsys, "latency", "--url", server.url)
    assert code == 0 and "xiaomihub" in out and "1.0" in out


async def test_wrong_token_and_unreachable(server, capsys, monkeypatch):
    monkeypatch.setenv("UNIHOME_TOKEN", "bad")
    code, _, err = await run(server, capsys, "devices", "--url", server.url)
    assert code == 1 and "401" in err
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    code, _, err = await run(server, capsys, "devices", "--url", f"http://127.0.0.1:{port}", "--timeout", "2")
    assert code == 2 and "cannot reach" in err


def test_parse_value():
    assert cli.parse_value("true") is True and cli.parse_value("42") == 42
    assert cli.parse_value('"a"') == "a" and cli.parse_value("hello") == "hello"
    assert cli.parse_value("[1,2]") == [1, 2]


def test_root_plan_is_offline_and_never_connects(capsys, monkeypatch):
    def no_network(*a, **k):
        raise AssertionError("root-plan must not use the network")
    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr(socket, "create_connection", no_network)
    assert cli.main(["root-plan", "--host", "192.168.1.50", "--model", "lumi.gateway.mgl03"]) == 0
    out = capsys.readouterr().out
    assert "DRY-RUN" in out and "No connection is made" in out and "--i-understand" in out
    assert "1." in out


def test_root_plan_uses_lane_plan_when_present(capsys, monkeypatch):
    import sys
    import types
    mod = types.ModuleType("unihome.transports.gateway_root")
    mod.build_root_plan = lambda host, model: [f"step for {model}"]
    monkeypatch.setitem(sys.modules, "unihome.transports.gateway_root", mod)
    cli.main(["root-plan", "--host", "x", "--model", "m1"])
    assert "1. step for m1" in capsys.readouterr().out


def test_run_reports_config_error(tmp_path, capsys):
    p = tmp_path / "bad.yaml"
    p.write_text("bogus: 1\n")
    assert cli.main(["run", "-c", str(p)]) == 2
    assert "config error" in capsys.readouterr().err


def test_run_reports_missing_stack(tmp_path, capsys, monkeypatch):
    p = tmp_path / "unihome.json"
    p.write_text('{"mqtt": {"enabled": false}, "http": {"enabled": false}}')
    assert cli.main(["run", "-c", str(p)]) == 2          # no transports enabled
    assert "cannot start" in capsys.readouterr().err
