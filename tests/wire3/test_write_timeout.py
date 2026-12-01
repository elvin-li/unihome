"""R8 wire3: adaptive write timeout, write ordering guard and path stall signal."""
from __future__ import annotations

import asyncio
import time

from unihome.core.bus import PROP
from unihome.core.types import ActionCall, PropKey, PropValue, TransportKind as K
from unihome.router import RouterConfig, TransportRouter

from ..router.fakes import FakeTransport

KEY = PropKey("d1", 2, 1)


def mk(bus, *specs, config=None):
    ts = [FakeTransport(k, bus, **kw) for k, kw in specs]
    return TransportRouter(ts, bus, config=config or RouterConfig()), ts


def feed(r, t, did, op, ms, n=20, per_path=False):
    name = r.stats_name(t)
    s = r._nostats(name, op) if per_path else r._ostats(name, did, op)
    for i in range(n):
        s.add_latency(ms[i % len(ms)] if isinstance(ms, (list, tuple)) else ms)


def fast(**kw) -> RouterConfig:
    """Scaled-down timings so real-time tests stay short: cap 0.3 s, floors 0.05 s."""
    base = dict(attempt_timeout=0.3, write_timeout_floor=0.05, timeout_min_samples=5,
                timeout_floor_by_kind={k: 0.05 for k in K}, hedge_reads=False, explore_every=0,
                breaker_cooldown=0.05, breaker_max_cooldown=0.1)
    base.update(kw)
    return RouterConfig(**base)


async def write(r, value, key=KEY):
    return await r.set_props([PropValue(key=key, value=value)])


def sets(t, did="d1"):
    return [c for c in t.calls if c[0] == "set" and c[1][0].key.did == did]


class LateHub(FakeTransport):
    """A path whose writes hang; with ``land_after`` set, the device applies a hung write
    that much later anyway (the router has already given up on it)."""

    def __init__(self, *a, world: dict, **kw) -> None:
        super().__init__(*a, **kw)
        self.world = world
        self.hang = False
        self.land_after: float | None = None

    async def set_props(self, values):
        values = list(values)
        self.calls.append(("set", values))
        if self.hang:
            if self.land_after is not None:
                async def land(vals=values, d=self.land_after):
                    await asyncio.sleep(d)
                    for v in vals:
                        self.world[v.key] = v.value
                asyncio.get_running_loop().create_task(land())
            await asyncio.sleep(30)
        for v in values:
            self.world[v.key] = v.value
            self.store[v.key] = v.value
        return [PropValue(key=v.key, value=v.value, code=0) for v in values]


class WorldPath(FakeTransport):
    def __init__(self, *a, world: dict, **kw) -> None:
        super().__init__(*a, **kw)
        self.world = world

    async def set_props(self, values):
        values = list(values)
        res = await super().set_props(values)
        for v in values:
            self.world[v.key] = v.value
        return res


def late_home(bus, config):
    world: dict = {}
    hub = LateHub(K.XIAOMIHUB, bus, world=world)
    miio = WorldPath(K.MIIO_LAN, bus, world=world)
    return TransportRouter([hub, miio], bus, config=config), hub, miio, world


# ---------------------------------------------------------------- rule 1: the timeout
def test_write_timeout_cold_start_uses_the_cap(bus):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}))
    assert r.attempt_timeout(hub, "d1", "write", has_next=True) == 10.0
    feed(r, hub, "d1", "write", 50.0, n=19)                   # one short of min samples
    assert r.attempt_timeout(hub, "d1", "write", has_next=True) == 10.0
    feed(r, hub, "d1", "read", 50.0, n=40)                    # reads do not count for writes
    assert r.attempt_timeout(hub, "d1", "write", has_next=True) == 10.0


def test_write_timeout_from_measured_write_p99(bus):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}))
    feed(r, hub, "d1", "write", 50.0)
    assert r.attempt_timeout(hub, "d1", "write", has_next=True) == 1.5     # 1.5 s floor
    feed(r, hub, "d1", "write", 600.0, n=20)
    assert r.attempt_timeout(hub, "d1", "write", has_next=True) == 2.4     # 4 x p99
    assert r.attempt_timeout(hub, "d1", "write", has_next=False) == 10.0   # last path: cap
    ex = r.explain("d1")["ops"]["write"]["paths"][0]
    assert ex["timeout_s"] == 2.4 and ex["timeout_from"] == "measured"
    feed(r, hub, "d1", "write", 9000.0, n=40)
    assert r.attempt_timeout(hub, "d1", "write", has_next=True) == 10.0    # never above cap


def test_write_timeout_kind_floor_wins_over_write_floor(bus):
    r, (cloud, miio) = mk(bus, (K.CLOUD_HTTP, {}), (K.MIIO_LAN, {}))
    r.config.timeout_floor_by_kind[K.CLOUD_HTTP] = 2.5
    feed(r, cloud, "d1", "write", 10.0)
    assert r.attempt_timeout(cloud, "d1", "write", has_next=True) == 2.5


def test_write_timeout_falls_back_to_path_window(bus):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}))
    feed(r, hub, "other", "write", 500.0, per_path=True)
    assert r.attempt_timeout(hub, "d1", "write", has_next=True) == 2.0
    feed(r, hub, "d1", "write", 100.0)                        # the device's own window wins
    assert r.attempt_timeout(hub, "d1", "write", has_next=True) == 1.5


def test_steady_slow_path_keeps_the_cap(bus):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}))
    feed(r, hub, "d1", "write", [2000.0, 3000.0, 4000.0], n=60)
    assert r.attempt_timeout(hub, "d1", "write", has_next=True) == 10.0


def test_actions_keep_the_cap_and_switch_off(bus):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}))
    feed(r, hub, "d1", "action", 10.0)
    feed(r, hub, "d1", "write", 10.0)
    assert r.attempt_timeout(hub, "d1", "action", has_next=True) == 10.0
    r.config.adaptive_write_timeout = False
    assert r.attempt_timeout(hub, "d1", "write", has_next=True) == 10.0


async def test_hung_hub_write_fails_over_at_the_adaptive_timeout(bus):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}), config=fast(attempt_timeout=2.0))
    for v in range(5):
        await write(r, v)
    assert r.attempt_timeout(hub, "d1", "write", True) == 0.05
    hub.delay = 30.0
    t0 = time.monotonic()
    (pv,) = await write(r, 99)
    assert pv.code == 0 and pv.source is K.MIIO_LAN
    assert time.monotonic() - t0 < 0.5                       # not the 2 s cap


async def test_hung_hub_opens_its_circuit_one_short_write_at_a_time(bus):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}), config=fast())
    for v in range(5):
        await write(r, v)
    hub.delay = 30.0
    for v in (10, 11, 12):
        if v != 10:
            await asyncio.sleep(0.32)                          # past the hub's cap window
        t0 = time.monotonic()
        (pv,) = await write(r, v)
        assert pv.source is K.MIIO_LAN and time.monotonic() - t0 < 0.2
    assert r.explain("d1")["ops"]["write"]["paths"][-1]["circuit"] == "open"
    assert len(sets(hub)) == 8


async def test_steady_slow_path_is_not_cut(bus):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}),
                        config=fast(attempt_timeout=1.0))
    for i in range(12):
        hub.delay = (0.04, 0.07, 0.1)[i % 3]                   # steady, a little jittery
        (pv,) = await write(r, i)
        assert pv.source is K.XIAOMIHUB
    assert sets(miio) == []
    assert 0.1 < r.attempt_timeout(hub, "d1", "write", True) < 1.0


async def test_cold_path_slower_than_the_floor_is_not_cut(bus):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {"delay": 0.12}), (K.MIIO_LAN, {}), config=fast())
    (pv,) = await write(r, 1)                                  # floor is 0.05 but no samples
    assert pv.source is K.XIAOMIHUB and sets(miio) == []


async def test_actions_do_not_fail_over_after_a_cut(bus):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}), config=fast())
    feed(r, hub, "d1", "action", 1.0)
    hub.delay = 30.0
    t0 = time.monotonic()
    try:
        await r.call_action(ActionCall(did="d1", siid=2, aiid=1))
    except Exception:
        pass
    assert time.monotonic() - t0 >= 0.29                       # the cap, not a floor
    assert [c for c in miio.calls if c[0] == "action"] == []


# ---------------------------------------------------------------- rule 2: ordering guard
async def _cut_once(r, hub, value=1):
    for v in range(5):
        await write(r, v)
    hub.hang = True
    (pv,) = await write(r, value)
    assert pv.source is K.MIIO_LAN
    return pv


async def test_writes_skip_the_cut_path_inside_its_window(bus):
    r, hub, miio, world = late_home(bus, fast())
    await _cut_once(r, hub)
    n = len(sets(hub))
    hub.hang = False                                           # even if it is fine again
    await write(r, 2)
    assert len(sets(hub)) == n and world[KEY] == 2
    ex = {p["name"]: p for p in r.explain("d1")["ops"]["write"]["paths"]}
    assert "write_guard" in ex["xiaomihub"]["why"] and ex["xiaomihub"]["rank"] == 1
    await asyncio.sleep(0.35)                                  # window ends
    assert r._guards == {}
    await write(r, 3)
    assert len(sets(hub)) > n                                  # back on the hub


async def test_guard_lifts_when_the_cut_path_answers(bus):
    r, hub, miio, world = late_home(bus, fast(attempt_timeout=5.0))
    await _cut_once(r, hub)
    assert "d1" in r._guards
    r._stall.clear()
    (pv,) = await r.get_props([KEY])                           # hub answers a read
    assert pv.source is K.XIAOMIHUB and r._guards == {}


async def test_late_landing_after_newer_write_is_repaired(bus):
    r, hub, miio, world = late_home(bus, fast())
    for v in range(5):
        await write(r, v)
    hub.hang, hub.land_after = True, 0.12
    await write(r, "old")                                      # cut on hub, lands on miio
    await write(r, "new")                                      # newer, via miio
    assert world[KEY] == "new"
    await asyncio.sleep(0.2)
    assert world[KEY] == "old"                                 # the cut write landed late
    hub.hang = False
    await asyncio.sleep(0.25)                                  # window (0.3 s) ends: re-send
    await r._wait_writes("d1")
    assert world[KEY] == "new" and r.resent_writes == 1
    await asyncio.sleep(0.4)
    assert r.resent_writes == 1                                # once


async def test_late_landing_echo_does_not_stop_the_resend(bus):
    r, hub, miio, world = late_home(bus, fast())
    await _cut_once(r, hub, "old")
    await write(r, "new")
    bus.publish(PROP, PropValue(key=KEY, value="old", source=K.XIAOMIHUB))   # late landing
    hub.hang = False
    await asyncio.sleep(0.35)
    await r._wait_writes("d1")
    assert r.resent_writes == 1 and world[KEY] == "new"


async def test_no_resend_when_a_push_already_shows_the_newest(bus):
    r, hub, miio, world = late_home(bus, fast())
    await _cut_once(r, hub, "old")
    await write(r, "new")
    bus.publish(PROP, PropValue(key=KEY, value="new", source=K.XIAOMIHUB))
    await asyncio.sleep(0.35)
    assert r.resent_writes == 0


async def test_no_resend_over_a_physical_change(bus):
    r, hub, miio, world = late_home(bus, fast())
    await _cut_once(r, hub, "old")
    await write(r, "new")
    n = len(sets(miio))
    bus.publish(PROP, PropValue(key=KEY, value="knob", source=K.XIAOMIHUB))  # someone turned it
    await asyncio.sleep(0.35)
    assert r.resent_writes == 0 and len(sets(miio)) == n


async def test_no_resend_when_a_read_shows_the_newest(bus):
    r, hub, miio, world = late_home(bus, fast())
    await _cut_once(r, hub, "old")
    await write(r, "new")
    (pv,) = await r.get_props([KEY])                           # hub stalled: read via miio
    assert pv.source is K.MIIO_LAN and pv.value == "new"
    await asyncio.sleep(0.35)
    assert r.resent_writes == 0


async def test_no_resend_without_a_newer_write_or_for_the_same_value(bus):
    r, hub, miio, world = late_home(bus, fast())
    await _cut_once(r, hub, "same")
    await write(r, "same")                                     # newer write, same value
    await write(r, 5, key=PropKey("d1", 2, 9))                 # newer write, other key
    await asyncio.sleep(0.35)
    assert r.resent_writes == 0


async def test_guard_cleared_on_stop(bus):
    r, hub, miio, world = late_home(bus, fast(attempt_timeout=5.0))
    await _cut_once(r, hub)
    await r.stop()
    assert r._guards == {}


# ---------------------------------------------------------------- rule 3: stall signal
def three(bus, config):
    dids = ("d1", "d2", "d3")
    return mk(bus, (K.XIAOMIHUB, {"reach": dids}), (K.MIIO_LAN, {"reach": dids}), config=config)


K3 = PropKey("d3", 2, 1)


async def _cut_reads(r, hub, *keys):
    for k in keys:
        feed(r, hub, k.did, "read", 1.0, n=5)
    hub.delay = 30.0
    for k in keys:
        (pv,) = await r.get_props([k])
        assert pv.source is K.MIIO_LAN


async def test_hung_hub_costs_two_stalls_not_one_per_device(bus):
    r, (hub, miio) = three(bus, fast(attempt_timeout=2.0))
    for d in ("d1", "d2", "d3"):
        feed(r, hub, d, "write", 1.0, n=5)
    hub.delay = 30.0
    t0 = time.monotonic()
    for d in ("d1", "d2", "d3"):
        (pv,) = await write(r, 1, key=PropKey(d, 2, 1))
        assert pv.source is K.MIIO_LAN
    assert time.monotonic() - t0 < 0.2                         # two 0.05 s stalls in total
    assert len(sets(hub, "d1")) == 1 and len(sets(hub, "d2")) == 1 and sets(hub, "d3") == []
    ex = r.explain("d3")["ops"]["read"]["paths"]
    assert ex[-1]["name"] == "xiaomihub" and "stalled" in ex[-1]["why"]


async def test_one_quiet_device_does_not_push_a_shared_path_back(bus):
    # miio LAN reaches every device directly: d1 going quiet says nothing about d2
    r, (hub, miio) = three(bus, fast(attempt_timeout=2.0))
    await _cut_reads(r, hub, KEY)
    assert r.candidates("d2")[0] is hub                        # others keep the path
    assert r.candidates("d1")[0] is miio                       # the quiet device moves on
    ex = r.explain("d1")["ops"]["read"]["paths"]
    assert ex[-1]["name"] == "xiaomihub" and "stalled" in ex[-1]["why"]


async def test_devices_already_failing_do_not_stall_the_path(bus):
    r, (hub, miio) = three(bus, fast(attempt_timeout=2.0))
    for d in ("d1", "d3"):
        r._breaker(hub, d).record_failure()                    # offline before this attempt
    await _cut_reads(r, hub, KEY, K3)
    assert r.candidates("d2")[0] is hub


async def test_stall_min_devices_one_restores_the_single_device_rule(bus):
    r, (hub, miio) = three(bus, fast(attempt_timeout=2.0, stall_min_devices=1))
    await _cut_reads(r, hub, KEY)
    assert r.candidates("d2")[0] is miio


async def test_pending_attempts_past_threshold_put_path_last(bus):
    # d1 and d3 reach only the hub, so their reads are not cut: they stay pending at the cap
    cfg = fast(attempt_timeout=2.0)
    hub = FakeTransport(K.XIAOMIHUB, bus, reach=("d1", "d2", "d3"))
    miio = FakeTransport(K.MIIO_LAN, bus, reach=("d2",))
    r = TransportRouter([hub, miio], bus, config=cfg)
    feed(r, hub, "x", "read", 1.0, n=5, per_path=True)
    hub.delay = 30.0
    pending = [asyncio.ensure_future(r.get_props([k])) for k in (KEY, K3)]
    await asyncio.sleep(0.01)
    assert r.candidates("d2")[0] is hub                        # not past its threshold yet
    await asyncio.sleep(0.08)
    assert r.candidates("d2")[0] is miio                       # two pending past 0.05 s
    inner = list(r._reads.values())                             # the shared read tasks
    for t in [*pending, *inner]:
        t.cancel()
    await asyncio.gather(*pending, *inner, return_exceptions=True)
    assert r._inflight == {} and r.candidates("d2")[0] is hub


async def test_one_pending_attempt_moves_only_its_own_device(bus):
    cfg = fast(attempt_timeout=2.0)
    hub = FakeTransport(K.XIAOMIHUB, bus, reach=("d1", "d2"))
    miio = FakeTransport(K.MIIO_LAN, bus, reach=("d1", "d2"))
    r = TransportRouter([hub, miio], bus, config=cfg)
    feed(r, hub, "x", "read", 1.0, n=5, per_path=True)
    hub.delay = 30.0
    task = asyncio.ensure_future(r._attempt(hub, "d1", lambda tr: tr.get_props([KEY])))
    await asyncio.sleep(0.08)
    assert r.candidates("d1")[0] is miio and r.candidates("d2")[0] is hub
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def test_stall_clears_when_the_path_completes_one(bus):
    r, (hub, miio) = three(bus, fast(attempt_timeout=5.0))
    await _cut_reads(r, hub, KEY, K3)
    assert r.candidates("d2")[0] is miio
    hub.delay = 0.0
    hub.reach.add("d9")
    (pv,) = await r.get_props([PropKey("d9", 2, 1)])           # only the hub reaches d9
    assert pv.source is K.XIAOMIHUB
    assert r.candidates("d2")[0] is hub


async def test_stall_mark_expires_after_the_cap(bus):
    r, (hub, miio) = three(bus, fast())
    await _cut_reads(r, hub, KEY, K3)
    assert r.candidates("d2")[0] is miio
    await asyncio.sleep(0.32)
    assert r.candidates("d2")[0] is hub and r._stall == {}


async def test_unmeasured_timeout_does_not_mark_a_stall(bus):
    r, (hub, miio) = three(bus, fast(attempt_timeout=0.05))
    hub.delay = 30.0
    await r.get_props([KEY])                                   # cap timeout, no threshold
    assert r._stall == {} and r.candidates("d2")[0] is hub
