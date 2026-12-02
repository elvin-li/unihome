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

    from unihome.core.spec import SpecLoader
    from unihome.core.types import TransportKind
    from unihome.daemon import integration
    from unihome.router.config import RouterConfig

    made = {}
    tmod = types.ModuleType("fake_transport_mod")
    tmod.create_transport = (
        lambda kind, bus, options, providers=None: made.update(
            t=(kind, options), providers=providers
        )
        or ("T", kind)
    )
    rmod = types.ModuleType("unihome.router")
    rmod.RouterConfig = RouterConfig
    rmod.TransportRouter = lambda transports, bus, *, config=None: (
        "R",
        transports,
        config.priority[TransportKind.MIIO_LAN],
    )
    hmod = types.ModuleType("unihome.core.hub")
    hmod.Hub = lambda bus, router, *, spec_loader=None: (
        made.update(spec_loader=spec_loader) or ("H", router)
    )
    monkeypatch.setitem(sys.modules, "fake_transport_mod", tmod)
    monkeypatch.setitem(sys.modules, "unihome.router", rmod)
    monkeypatch.setitem(sys.modules, "unihome.core.hub", hmod)
    monkeypatch.setitem(integration.TRANSPORT_MODULES, TransportKind.MIIO_LAN, "fake_transport_mod")
    cfg = parse_config({"transports": {"miio_lan": {"priority": 41, "options": {"x": 1}},
                                       "cloud_http": {"enabled": False}}}, env={})
    _bus, hub = await default_stack_factory(cfg)
    assert made["t"] == (TransportKind.MIIO_LAN, {"x": 1})
    assert made["providers"] is not None
    assert isinstance(made["spec_loader"], SpecLoader)
    assert hub == ("H", ("R", [("T", TransportKind.MIIO_LAN)], 41))

    # Backward compatibility with 3-arg create_transport and 2-arg Hub stubs in tests
    tmod.create_transport = lambda kind, bus, options: ("T3", kind, options)
    hmod.Hub = lambda bus, router: ("H2", router)
    _bus2, hub2 = await default_stack_factory(cfg)
    assert hub2 == ("H2", ("R", [("T3", TransportKind.MIIO_LAN, {"x": 1})], 41))


async def test_default_stack_reports_construction_errors_without_secrets(monkeypatch):
    import sys
    import types

    from unihome.core.types import TransportKind
    from unihome.daemon import integration

    secret = "deadbeef0123456789abcdef01234567"
    cfg_cloud = parse_config({"transports": {"cloud_http": {"options": {"token": secret}}}}, env={})
    with pytest.raises(StackUnavailable, match="cloud_http") as exc_info:
        await default_stack_factory(cfg_cloud)
    assert secret not in str(exc_info.value)

    bad_mod = types.ModuleType("bad_transport_mod")

    def bad_create(kind, bus, options, providers=None):
        raise ValueError(f"rejected secret {options['password']}")

    bad_mod.create_transport = bad_create
    monkeypatch.setitem(sys.modules, "bad_transport_mod", bad_mod)
    monkeypatch.setitem(integration.TRANSPORT_MODULES, TransportKind.MIIO_LAN, "bad_transport_mod")
    cfg_bad = parse_config(
        {"transports": {"miio_lan": {"options": {"password": "my-top-secret-password"}}}},
        env={},
    )
    with pytest.raises(StackUnavailable, match="cannot build transport miio_lan") as bad_exc:
        await default_stack_factory(cfg_bad)
    assert "my-top-secret-password" not in str(bad_exc.value)
    assert "***" in str(bad_exc.value)


async def test_default_stack_factory_real_wiring():
    from unihome.core.hub import Hub
    from unihome.core.spec import SpecLoader
    from unihome.core.types import TransportKind
    from unihome.daemon.interfaces import HubLike
    from unihome.router import TransportRouter
    from unihome.transports.miio_lan import MiioLanTransport

    cfg = parse_config(
        {
            "mqtt": {"enabled": False},
            "http": {"port": 0},
            "transports": {
                "miio_lan": {
                    "priority": 37,
                    "options": {
                        "bind_host": "127.0.0.1",
                        "devices": [
                            {
                                "did": "1001",
                                "ip": "127.0.0.1",
                                "token": "00" * 16,
                                "model": "yeelink.light.lamp4",
                                "name": "Desk Lamp",
                            }
                        ],
                    },
                }
            },
        },
        env={},
    )
    _bus, hub = await default_stack_factory(cfg)
    assert isinstance(hub, HubLike)
    assert isinstance(hub.hub, Hub)
    assert isinstance(hub.hub.specs, SpecLoader)
    assert isinstance(hub.router, TransportRouter)
    assert hub.router.config.priority[TransportKind.MIIO_LAN] == 37
    assert len(hub.router.transports) == 1
    transport = hub.router.transports[0]
    assert isinstance(transport, MiioLanTransport)

    await hub.start()
    try:
        assert hub.started is True
        assert transport.health.connected is True
        devs = await hub.list_devices()
        assert [d.did for d in devs] == ["1001"]
    finally:
        await hub.stop()
    assert hub.started is False
    assert transport.health.connected is False

    # Full Daemon lifecycle using default_stack_factory (non-demo mode)
    d = Daemon(cfg)
    await d.start()
    try:
        assert d.hub is not None and d.hub.started is True
        async with aiohttp.ClientSession() as session:
            async with session.get(f"http://127.0.0.1:{d.http.port}/healthz") as resp:
                assert await resp.json() == {"ok": True, "mqtt": None}
            async with session.get(f"http://127.0.0.1:{d.http.port}/api/devices") as resp:
                body = await resp.json()
                assert [dev["did"] for dev in body["devices"]] == ["1001"]
    finally:
        await d.stop()
    assert d.hub is None
