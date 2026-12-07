"""R11 events1: the supervisor and Path Health follow health-change callbacks, not a timer.

Fake loop and fake clock: every timer the supervisor arms is counted, so the idle wake-ups per
simulated hour are exact. Paths that cannot notify (SimpleNamespace stand-ins) keep the old
polling rhythm; that is the "before" number.
"""
from __future__ import annotations

import heapq
import itertools
from types import SimpleNamespace

from custom_components.unihome.core import supervisor as S
from unihome.core.bus import EventBus
from unihome.core.types import TransportKind
from unihome.transports.base import Transport


class Dummy(Transport):
    def __init__(self, kind=TransportKind.XIAOMIHUB, up=True):
        self.kind = kind
        super().__init__(EventBus())
        self.health.connected = up
        self.health.state = "connected" if up else "idle"
        self.idle_hub = False

    @property
    def supports_push(self):
        return True

    async def start(self): ...
    async def stop(self): ...
    async def list_devices(self): return []
    def can_reach(self, did): return True
    async def get_props(self, keys): return []
    async def set_props(self, values): return []
    async def call_action(self, call): return {}


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


class Handle:
    def __init__(self, when, cb, args):
        self.when, self.cb, self.args, self.cancelled = when, cb, args, False

    def cancel(self):
        self.cancelled = True


class FakeLoop:
    """call_later / call_soon on a fake clock; ``fired`` counts every callback that ran."""

    def __init__(self, clock):
        self.clock = clock
        self._q: list = []
        self._seq = itertools.count()
        self.fired = 0

    def call_later(self, delay, cb, *args):
        h = Handle(self.clock.now + max(0.0, delay), cb, args)
        heapq.heappush(self._q, (h.when, next(self._seq), h))
        return h

    def call_soon(self, cb, *args):
        return self.call_later(0.0, cb, *args)

    call_soon_threadsafe = call_soon

    def run_until(self, t):
        while self._q and self._q[0][0] <= t:
            when, _, h = heapq.heappop(self._q)
            if h.cancelled:
                continue
            self.clock.now = max(self.clock.now, when)
            self.fired += 1
            h.cb(*h.args)
        self.clock.now = max(self.clock.now, t)

    def pending(self):
        return sorted(h.when for _, _, h in self._q if not h.cancelled)


class Issues:
    def __init__(self):
        self.active = {}
        self.log = []

    def raise_issue(self, issue_id, ph=None, severity="error"):
        if issue_id not in self.active:
            self.log.append(("create", issue_id, self_clock[0]()))
        self.active[issue_id] = ph

    def clear(self, issue_id):
        if self.active.pop(issue_id, None) is not None:
            self.log.append(("delete", issue_id, self_clock[0]()))

    def clear_all(self):
        for k in list(self.active):
            self.clear(k)


self_clock = [None]


def _sup(paths, *, devices=()):
    clock = Clock()
    self_clock[0] = clock
    loop = FakeLoop(clock)
    pushes = []
    rt = SimpleNamespace(
        hass=SimpleNamespace(loop=loop), excluded=set(),
        _router_transports=lambda: [(S.kind_str(t.kind), t) for t in paths],
        hub=SimpleNamespace(devices={d: None for d in devices}, sources=lambda d: (TransportKind.XIAOMIHUB,),
                            device=lambda d: SimpleNamespace(online=True), spec_for=lambda d: object()),
        _spawn=lambda c: c.close(), _notify=lambda *a: None,
        _on_path_health=lambda t: pushes.append(t))
    sup = S.Supervisor(rt, "unihome", clock)
    sup.issues = Issues()
    return sup, loop, clock, pushes


def _polled(up=True):
    return SimpleNamespace(kind=TransportKind.XIAOMIHUB, supports_push=True, can_reach=lambda d: True,
                           health=SimpleNamespace(connected=up, state="connected" if up else "idle"))


HOUR = 3600.0


def _idle_wakeups(paths):
    sup, loop, clock, _ = _sup(paths, devices=["1001"])
    sup.start()
    loop.run_until(clock.now + 60.0)       # settle (boot reads, calm-down)
    before = loop.fired
    loop.run_until(clock.now + HOUR)
    sup.stop()
    return loop.fired - before


def test_idle_home_needs_no_periodic_health_timer():
    polled = _idle_wakeups([_polled(), _polled()])
    notify = _idle_wakeups([Dummy(), Dummy(TransportKind.MIIO_LAN)])
    # before (polling): one look every CALM_TICK_S = 720 per hour; after: only the silence check
    assert polled == HOUR / S.CALM_TICK_S
    assert notify == HOUR / S.SILENCE_CHECK_S
    print(f"idle wake-ups per hour: polled {polled}, notifying {notify}")


def test_a_drop_shorter_than_the_old_window_is_seen():
    t = Dummy()
    sup, loop, clock, pushes = _sup([t], devices=["1001", "1002"])
    back = []
    real = sup.on_path_back
    sup.on_path_back = lambda tr, boot=False: (back.append((tr, boot)), real(tr, boot=boot))
    sup.start()
    loop.run_until(clock.now + 30.0)
    assert back == []                           # up before start: no boot read
    # a 0.3 s outage, written by the transport itself; no timer look in between
    clock.now += 0.1
    t._record_error(ConnectionResetError("reset"), disconnect=True)
    assert sup.watch.replay_bound("xiaomihub") == clock.now
    clock.now += 0.3
    t._record_rtt(4.0, update_state=True)
    assert sup.watch.replay_bound("xiaomihub") == clock.now   # bound moves to the reconnect
    loop.run_until(clock.now + 0.01)
    assert back[-1] == (t, False) and sup.watch.reconnects["xiaomihub"] == 1
    assert sup.reads._pending == {"1001", "1002"}               # re-read of what may have been missed
    assert pushes and all(p is t for p in pushes)


def test_the_same_short_drop_is_missed_by_polling():
    """What the callback fixes: a polled path that drops and comes back between looks."""
    t = _polled()
    sup, loop, clock, _ = _sup([t])
    sup.start()
    loop.run_until(clock.now + 30.0)
    t.health.connected = False
    clock.now += 0.3
    t.health.connected = True
    loop.run_until(clock.now + 10.0)
    assert sup.watch.reconnects["xiaomihub"] == 0


def test_one_look_for_a_burst_of_changes():
    t = Dummy()
    sup, loop, clock, _ = _sup([t])
    sup.start()
    loop.run_until(clock.now + 30.0)
    looks = sup.looks
    t._record_error("x", disconnect=True)       # last_error, connected, state: three calls
    loop.run_until(clock.now)
    assert sup.looks == looks + 1


def test_central_grace_deadline_without_polling():
    c = Dummy(TransportKind.CENTRAL_MIPS)
    sup, loop, clock, _ = _sup([c])
    sup.start()
    loop.run_until(clock.now + 30.0)
    t0 = clock.now
    c._record_error("gone", disconnect=True)
    loop.run_until(t0 + S.CENTRAL_DOWN_GRACE_S - 0.5)
    assert "central_unreachable" not in sup.issues.active
    assert loop.pending()[0] == t0 + S.CENTRAL_DOWN_GRACE_S      # one timer, at the deadline
    fired = loop.fired
    loop.run_until(t0 + S.CENTRAL_DOWN_GRACE_S + 0.5)
    assert sup.issues.active["central_unreachable"] == {"count": "1"}
    assert loop.fired - fired == 1
    clock.now += 5
    c._record_rtt(3.0, update_state=True)
    loop.run_until(clock.now)
    assert "central_unreachable" not in sup.issues.active


def test_central_flap_under_grace_raises_nothing():
    c = Dummy(TransportKind.CENTRAL_MIPS)
    sup, loop, clock, _ = _sup([c])
    sup.start()
    for _ in range(3):
        loop.run_until(clock.now + 10.0)
        c._record_error("gone", disconnect=True)
        loop.run_until(clock.now + S.CENTRAL_DOWN_GRACE_S - 1)
        c._record_rtt(3.0, update_state=True)
    loop.run_until(clock.now + 200)
    assert sup.issues.log == []


def test_cert_error_state_raises_and_clears_on_the_change():
    c = Dummy(TransportKind.CENTRAL_MIPS)
    sup, loop, clock, _ = _sup([c])
    sup.start()
    loop.run_until(clock.now + 30.0)
    c.health.last_error = "cert expired"
    c.health.state = "cert_error"
    loop.run_until(clock.now)
    assert sup.issues.active["cert_renewal_failed"] == {"error": "cert expired"}
    c.health.state = "connected"
    loop.run_until(clock.now)
    assert "cert_renewal_failed" not in sup.issues.active


def test_mixed_paths_keep_polling_and_new_paths_get_subscribed():
    t = Dummy()
    paths = [t, _polled()]
    sup, loop, clock, _ = _sup(paths)
    sup.start()
    assert sup._polled is True
    paths.pop()
    loop.run_until(clock.now + 2.0)
    assert sup._polled is False
    late = Dummy(TransportKind.MIIO_LAN, up=False)
    paths.append(late)
    sup.wake()                                  # a device-list event: look within TICK_S
    loop.run_until(clock.now + S.TICK_S)
    back = []
    sup.on_path_back = lambda tr, boot=False: back.append((tr, boot))
    late._record_rtt(2.0, update_state=True)
    loop.run_until(clock.now)
    assert back == [(late, True)]


def test_a_removed_path_is_unsubscribed_and_forgotten():
    t, u = Dummy(), Dummy(TransportKind.MIIO_LAN)
    paths = [t, u]
    sup, loop, clock, _ = _sup(paths)
    sup.start()
    paths.remove(u)
    sup.look_soon()
    loop.run_until(clock.now)
    assert id(u) not in sup._subs and id(u) not in sup.watch._up
    looks = sup.looks
    u._record_error("x", disconnect=True)
    loop.run_until(clock.now)
    assert sup.looks == looks


def test_stop_unsubscribes_everything():
    t = Dummy()
    sup, loop, clock, pushes = _sup([t])
    sup.start()
    sup.stop()
    t._record_error("x", disconnect=True)
    loop.run_until(clock.now + HOUR)
    assert pushes == [] and loop.fired == 0
    assert t.__dict__.get("_health_cbs") == []


def test_a_change_from_another_thread_hops_onto_the_loop():
    t = Dummy()
    sup, loop, clock, _ = _sup([t])
    sup.start()
    hopped = []
    loop.call_soon_threadsafe = lambda cb, *a: hopped.append((cb, a))
    import threading

    th = threading.Thread(target=lambda: setattr(t.health, "connected", False))
    th.start()
    th.join()
    assert hopped and hopped[0][1] == (t, "connected")
    assert sup.watch._up.get(id(t)) is True     # nothing touched off the loop


def test_supervisor_esphome_ble_conflict_issue():
    fake_pool = SimpleNamespace(subscription_conflicts=["proxy_b", "proxy_a"])
    fake_tr = SimpleNamespace(
        kind=TransportKind.ESPHOME_MESH,
        pool=fake_pool,
        supports_push=True,
        can_reach=lambda _d: True,
        health=SimpleNamespace(connected=True, state="connected"),
    )
    sup, loop, clock, _ = _sup([fake_tr])
    sup.start()
    loop.run_until(clock.now + 1.0)
    assert sup.issues.active[S.ISSUE_ESPHOME_CONFLICT] == {"proxies": "proxy_a, proxy_b"}
    fake_pool.subscription_conflicts = []
    sup._tick()
    assert S.ISSUE_ESPHOME_CONFLICT not in sup.issues.active
    sup.stop()
