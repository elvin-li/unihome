"""R5 carry-over: xiaomihub link and MQTT are one router path, but the router learns latency
and failures per channel (``TransportRouter.stats_name``), so a slow or failing MQTT fallback
does not poison the link's numbers and the other way round."""
from __future__ import annotations

import asyncio
import os

from unihome.core.bus import EventBus
from unihome.core.types import PropKey, PropValue, TransportKind
from unihome.router import RouterConfig, TransportRouter
from unihome.transports.base import TransportError
from unihome.transports.xiaomihub import XhubConfig
from unihome.transports.xiaomihub.link import LinkConfig, LinkedXiaomiHubTransport

from ..link.refserver import RefLinkServer
from ..router.fakes import FakeTransport
from ..xhub.fakes import FakeBroker, FakeHub
from .helpers import until

K = TransportKind
KEY = PropKey("d1", 2, 1)


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class ChannelFake(FakeTransport):
    """A fake path with a switchable ``channel`` and a per-channel latency (fake clock)."""

    def __init__(self, bus, clock, **kw) -> None:
        super().__init__(K.XIAOMIHUB, bus, **kw)
        self.clock = clock
        self.channel: str | None = "link-unix"
        self.cost = {"link-unix": 0.001, "mqtt": 0.050}
        self.switch_to: str | None = None       # channel to switch to inside the next call
        self.fail_on: set[str] = set()

    async def _maybe(self, op, arg):
        self.calls.append((op, arg))
        if self.switch_to is not None:
            self.channel, self.switch_to = self.switch_to, None
        self.clock.t += self.cost.get(self.channel or "", 0.0)
        if self.channel in self.fail_on:
            raise TransportError(f"{self.channel} down")


def mk(clock, **cfg):
    bus = EventBus()
    hub = ChannelFake(bus, clock)
    miio = FakeTransport(K.MIIO_LAN, bus)
    r = TransportRouter([hub, miio], bus, config=RouterConfig(hedge_reads=False, explore_every=0, **cfg),
                        clock=clock)
    return r, hub, miio


def test_channel_of_and_stats_name():
    clock = Clock()
    r, hub, miio = mk(clock)
    assert r.channel_of(hub) == "link-unix" and r.stats_name(hub) == "xiaomihub@link-unix"
    assert r.channel_of(miio) is None and r.stats_name(miio) == "miio_lan"
    hub.channel = ""
    assert r.stats_name(hub) == "xiaomihub"

    class Broken(FakeTransport):
        @property
        def channel(self):
            raise RuntimeError("boom")

    b = Broken(K.GATEWAY_ROOT, EventBus())
    assert TransportRouter.channel_of(b) is None


async def test_latency_is_learned_per_channel():
    clock = Clock()
    r, hub, miio = mk(clock)
    for _ in range(5):
        await r.get_props([KEY])
    hub.channel = "mqtt"
    for _ in range(5):
        await r.get_props([KEY])
    m = r.metrics()["xiaomihub"]
    assert m["channel"] == "mqtt"
    assert set(m["channels"]) == {"link-unix", "mqtt"}
    assert m["channels"]["link-unix"]["p50_ms"] < 2 and m["channels"]["mqtt"]["p50_ms"] > 40
    assert m["p50_ms"] == m["channels"]["mqtt"]["p50_ms"]       # current channel's numbers
    dev = r.metrics("d1")["xiaomihub"]
    assert dev["channel"] == "mqtt" and set(dev["channels"]) == {"link-unix", "mqtt"}
    assert dev["channels"]["link-unix"]["ops"]["read"]["ok"] == 5
    assert "channels" not in r.metrics()["miio_lan"]


async def test_order_uses_the_active_channel_latency():
    """miio (5 ms measured) loses to the fast link but wins against a 50 ms MQTT fallback."""
    clock = Clock()
    r, hub, miio = mk(clock)
    ps = r._stats("miio_lan", "d1")
    for _ in range(5):
        ps.add_latency(5.0)
    for _ in range(3):
        await r.get_props([KEY])
    assert [r.name_of(t) for t in r.candidates("d1")] == ["xiaomihub", "miio_lan"]
    hub.channel = "mqtt"
    hub.cost["mqtt"] = 0.050
    # MQTT is unmeasured (link samples do not count for it): priority order holds
    assert r.candidates("d1")[0] is hub
    for _ in range(3):
        await r._attempt(hub, "d1", lambda t: t.get_props([KEY]))
    assert r.candidates("d1")[0] is miio
    ex = r.explain("d1")["ops"]["read"]["paths"]
    assert ex[1]["name"] == "xiaomihub" and ex[1]["channel"] == "mqtt" and ex[1]["p50_ms"] > 40
    hub.channel = "link-unix"
    assert r.candidates("d1")[0] is hub                         # link numbers were kept apart


async def test_failures_on_one_channel_do_not_demote_the_other():
    clock = Clock()
    r, hub, miio = mk(clock, demote_min_attempts=3, breaker_failures=100)
    hub.channel = "mqtt"
    hub.fail_on = {"mqtt"}
    for _ in range(4):
        (pv,) = await r.get_props([KEY])
        assert pv.source is K.MIIO_LAN
    assert r._demoted(hub, "d1", "read")
    assert r.candidates("d1")[0] is miio
    hub.channel = "link-unix"
    assert not r._demoted(hub, "d1", "read")
    assert r.candidates("d1")[0] is hub
    (pv,) = await r.get_props([KEY])
    assert pv.source is K.XIAOMIHUB


async def test_attempt_is_recorded_on_the_channel_that_answered():
    clock = Clock()
    r, hub, miio = mk(clock)
    hub.switch_to = "mqtt"                       # link died inside the call, MQTT answered
    await r.get_props([KEY])
    assert ("xiaomihub@mqtt", "d1") in r._path_stats
    assert ("xiaomihub@link-unix", "d1") not in r._path_stats
    # failed and disconnected by the end of the call: counted on the channel it started on
    async def fail_then_drop(t):
        t.channel = None
        raise TransportError("gone")

    try:
        await r._attempt(hub, "d1", fail_then_drop)
    except TransportError:
        pass
    assert r._op_stats[("xiaomihub@mqtt", "d1", "read")].error == 1


def test_snapshot_reports_the_channel():
    clock = Clock()
    r, hub, miio = mk(clock)
    r.pin("d1", "xiaomihub")
    snap = r.snapshot()["d1"]
    assert snap["path"] == "xiaomihub" and snap["channel"] == "link-unix"


# ---------------------------------------------------------------- real link + MQTT

XFAST = dict(probe_window_s=0.3, rediscover_min_s=0.05, rediscover_max_s=0.2, discovery_settle_s=0.05,
             probe_connect_timeout_s=0.5, http_timeout_s=0.5, http_refresh_s=3600.0, confirm_timeout_s=1.0)
LFAST = dict(connect_timeout_s=0.5, request_timeout_s=1.0, keepalive_s=5.0, first_wait_s=0.5,
             failover_grace_s=0.5, reconnect_min_s=0.05, reconnect_max_s=0.2)


async def test_real_link_and_mqtt_keep_separate_router_stats(sockdir):
    """LinkedXiaomiHubTransport over a loopback link server and a fake MQTT broker: the link
    drops, MQTT takes over, the link returns; the router keeps one window per channel."""
    broker = await FakeBroker().start()
    hub = FakeHub(broker)
    hub.availability(True)
    hub.add_mesh_switch("5001")
    path = os.path.join(sockdir, "link.sock")
    srv = RefLinkServer()
    srv.add("5001", "xiaomi.switch.t1", name="lamp")
    await srv.start_unix(path)
    bus = EventBus()
    t = LinkedXiaomiHubTransport(bus, XhubConfig(mqtt_ports=(broker.port,), http_ports=(1,), **XFAST),
                                 LinkConfig(socket_paths=(path,), tcp_port=0, **LFAST))
    r = TransportRouter([t], bus, config=RouterConfig(hedge_reads=False))
    srv2 = None
    try:
        await r.start()
        assert t.channel == "link-unix"
        key = PropKey("5001", 2, 1)
        for v in (True, False, True):
            (res,) = await r.set_props([PropValue(key, v)])
            assert res.code == 0
        await srv.stop()
        assert await until(lambda: t.channel == "mqtt" and t.can_reach("5001"))
        (res,) = await r.set_props([PropValue(key, False)])
        assert res.code == 0 and hub.commands[-1]["did"] == "5001"
        chans = r.metrics("5001")["xiaomihub"]["channels"]
        assert chans["link-unix"]["ops"]["write"]["ok"] == 3
        assert chans["mqtt"]["ops"]["write"]["ok"] == 1
        assert r.explain("5001")["ops"]["write"]["paths"][0]["channel"] == "mqtt"
        srv2 = RefLinkServer()
        srv2.add("5001", "xiaomi.switch.t1", name="lamp")
        await srv2.start_unix(path)
        assert await until(lambda: t.channel == "link-unix")
        (res,) = await r.set_props([PropValue(key, True)])
        assert res.code == 0
        chans = r.metrics("5001")["xiaomihub"]["channels"]
        assert chans["link-unix"]["ops"]["write"]["ok"] == 4 and chans["mqtt"]["ops"]["write"]["ok"] == 1
    finally:
        await r.stop()
        for s in (srv, srv2):
            if s is not None:
                await s.stop()
        await broker.stop()
        await asyncio.sleep(0)


def test_plain_mqtt_transport_reports_its_channel():
    from unihome.transports.xiaomihub import XiaomiHubTransport

    t = XiaomiHubTransport(EventBus(), XhubConfig())
    assert t.channel is None                       # not connected
