import aiohttp
import pytest

from unihome.daemon.app import Daemon
from unihome.daemon.config import parse_config
from unihome.daemon.demo import demo_stack_factory
from unihome.daemon.integration import StackUnavailable, default_stack_factory

from .conftest import make_config, until


async def test_daemon_http_only_without_mqtt():
    cfg = parse_config({"mqtt": {"enabled": False}, "http": {"port": 0}}, env={})
    d = Daemon(cfg, stack_factory=demo_stack_factory)
    await d.start()
    try:
        assert d.mqtt is None and d.bridge is None and d.hub.started
        async with aiohttp.ClientSession() as s:
            async with s.get(f"http://127.0.0.1:{d.http.port}/healthz") as r:
                assert await r.json() == {"ok": True, "mqtt": None}
    finally:
        await d.stop()
    assert d.hub is None


async def test_metrics_include_transport_and_mqtt_gauges(broker):
    cfg = make_config(broker)
    cfg.http.enabled = True
    cfg.http.port = 0
    d = Daemon(cfg, stack_factory=demo_stack_factory)
    await d.start()
    try:
        await until(lambda: d.bridge._devices)
        text = d.metrics.render()
        assert "unihome_mqtt_connected 1" in text
        assert 'unihome_transport_connected{transport="xiaomihub"} 1' in text
        assert 'unihome_transport_rtt_ms{transport="xiaomihub"} 1' in text
        assert "unihome_devices 2" in text
        async with aiohttp.ClientSession() as s:
            async with s.get(f"http://127.0.0.1:{d.http.port}/healthz") as r:
                assert (await r.json())["mqtt"] is True
    finally:
        await d.stop()


async def test_mqtt_unreachable_does_not_block_startup():
    cfg = parse_config({"mqtt": {"host": "127.0.0.1", "port": 9}, "http": {"enabled": False}}, env={})
    d = Daemon(cfg, stack_factory=demo_stack_factory)
    d.mqtt_start_timeout = 0.2
    await d.start()      # returns once the first connect attempt window passes
    await d.stop()


async def test_failed_start_cleans_up():
    cfg = parse_config({"mqtt": {"enabled": False}, "http": {"host": "999.1.1.1", "port": 0}}, env={})
    d = Daemon(cfg, stack_factory=demo_stack_factory)
    hubs = []
    orig = d._stack_factory

    async def spy(c):
        bus, hub = await orig(c)
        hubs.append(hub)
        return bus, hub
    d._stack_factory = spy
    with pytest.raises(Exception):  # noqa: B017
        await d.start()
    assert hubs and hubs[0].started is False


async def test_default_stack_needs_a_transport_and_reports_missing_modules(monkeypatch):
    from unihome.core.types import TransportKind
    from unihome.daemon import integration
    with pytest.raises(StackUnavailable, match="no transport"):
        await default_stack_factory(parse_config({}, env={}))
    monkeypatch.setitem(integration.TRANSPORT_MODULES, TransportKind.MIIO_LAN, "unihome.no_such_module")
    cfg = parse_config({"transports": {"miio_lan": {}}}, env={})
    with pytest.raises(StackUnavailable, match="no_such_module"):
        await default_stack_factory(cfg)


async def test_default_stack_wires_transports_router_hub(monkeypatch):
    import sys
    import types

    from unihome.core.types import TransportKind
    from unihome.daemon import integration
    made = {}
    tmod = types.ModuleType("fake_transport_mod")
    tmod.create_transport = lambda kind, bus, options: made.setdefault("t", (kind, options)) and ("T", kind)
    rmod = types.ModuleType("unihome.router")
    rmod.TransportRouter = lambda bus, transports, priorities: ("R", transports, priorities)
    hmod = types.ModuleType("unihome.core.hub")
    hmod.Hub = lambda bus, router: ("H", router)
    monkeypatch.setitem(sys.modules, "fake_transport_mod", tmod)
    monkeypatch.setitem(sys.modules, "unihome.router", rmod)
    monkeypatch.setitem(sys.modules, "unihome.core.hub", hmod)
    monkeypatch.setitem(integration.TRANSPORT_MODULES, TransportKind.MIIO_LAN, "fake_transport_mod")
    cfg = parse_config({"transports": {"miio_lan": {"priority": 41, "options": {"x": 1}},
                                       "cloud_http": {"enabled": False}}}, env={})
    _bus, hub = await default_stack_factory(cfg)
    assert made["t"] == (TransportKind.MIIO_LAN, {"x": 1})
    assert hub == ("H", ("R", [("T", TransportKind.MIIO_LAN)], {TransportKind.MIIO_LAN: 41}))
