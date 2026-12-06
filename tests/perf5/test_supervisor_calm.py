"""perf5: the supervisor's path-health timer slows to CALM_TICK_S when the home is quiet.

Pinned: the fast interval while anything is down or queued, the slow one only after CALM_AFTER quiet
looks, the silence check still at its deadline, and an event bringing the fast interval back.
"""
from __future__ import annotations

from types import SimpleNamespace

from custom_components.unihome.core import supervisor as S


class FakeHandle:
    def __init__(self, loop, when, cb):
        self.loop, self.when, self.cb, self.cancelled = loop, when, cb, False

    def cancel(self):
        self.cancelled = True


class FakeLoop:
    def __init__(self, clock):
        self.clock = clock
        self.handles: list[FakeHandle] = []

    def call_later(self, delay, cb, *a):
        h = FakeHandle(self, self.clock.now + delay, cb)
        h.delay = delay
        self.handles.append(h)
        return h

    def live(self):
        return [h for h in self.handles if not h.cancelled]


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


def _sup(paths):
    clock = Clock()
    loop = FakeLoop(clock)
    rt = SimpleNamespace(hass=SimpleNamespace(loop=loop), _router_transports=lambda: paths, excluded=set(),
                         hub=SimpleNamespace(devices={}, sources=lambda d: (), device=lambda d: None),
                         _spawn=lambda c: c.close())
    sup = S.Supervisor(rt, "unihome", clock)
    sup.issues = SimpleNamespace(raise_issue=lambda *a, **k: None, clear=lambda *a, **k: None,
                                 clear_all=lambda: None, active=set())
    return sup, loop, clock


def _path(up=True, kind="xiaomihub"):
    return SimpleNamespace(kind=kind, health=SimpleNamespace(connected=up, state="connected"),
                           supports_push=True, can_reach=lambda d: False)


def _step(sup, loop, clock):
    """Run the pending timer at its due time; returns the delay of the timer it armed."""
    h = loop.live()[-1]
    clock.now = h.when
    h.cancelled = True
    h.cb()
    return loop.live()[-1].delay


def test_fast_until_quiet_then_slow_and_back_on_an_event():
    t = _path()
    sup, loop, clock = _sup([("xiaomihub", t)])
    sup.start()
    delays = [loop.live()[-1].delay]
    for _ in range(8):
        delays.append(_step(sup, loop, clock))
    # the timer armed after each of the first CALM_AFTER - 1 looks is fast; once CALM_AFTER quiet
    # looks have passed it is slow
    assert delays[:S.CALM_AFTER - 1] == [S.TICK_S] * (S.CALM_AFTER - 1)
    assert delays[S.CALM_AFTER - 1:] == [S.CALM_TICK_S] * (len(delays) - S.CALM_AFTER + 1)
    # an availability / device event: the next look is at most TICK_S away
    clock.now += 1.0
    sup.wake()
    live = loop.live()[-1]
    assert live.delay == S.TICK_S and sum(not h.cancelled for h in loop.handles) == 1
    sup.wake()                                   # already fast: nothing is rescheduled
    assert loop.live()[-1] is live
    # and the interval stays fast for another CALM_AFTER looks
    assert [_step(sup, loop, clock) for _ in range(S.CALM_AFTER - 1)] == [S.TICK_S] * (S.CALM_AFTER - 1)
    assert _step(sup, loop, clock) == S.CALM_TICK_S


def test_a_down_path_keeps_the_fast_interval_and_recovery_is_seen_at_once():
    t = _path(up=False)
    sup, loop, clock = _sup([("xiaomihub", t)])
    sup.start()
    assert [_step(sup, loop, clock) for _ in range(20)] == [S.TICK_S] * 20
    seen = []
    sup.on_path_back = lambda tr, boot=False: seen.append((tr, boot))
    t.health.connected = True
    assert _step(sup, loop, clock) == S.TICK_S                    # the reconnect is looked at on a 1 s tick
    assert seen == [(t, True)]


def test_a_path_dropping_while_calm_is_seen_within_the_slow_interval():
    t = _path()
    sup, loop, clock = _sup([("xiaomihub", t)])
    sup.start()
    for _ in range(10):
        _step(sup, loop, clock)
    assert loop.live()[-1].delay == S.CALM_TICK_S
    t.health.connected = False
    assert _step(sup, loop, clock) == S.TICK_S                    # seen, and fast again
    assert sup.watch.down_for(t) == 0.0 and not sup.watch.all_up()


def test_queued_reads_keep_the_fast_interval():
    sup, loop, clock = _sup([("xiaomihub", _path())])
    sup.start()
    sup.reads._pending.add("1001")
    assert [_step(sup, loop, clock) for _ in range(12)] == [S.TICK_S] * 12


def test_slow_interval_never_passes_the_silence_deadline():
    sup, loop, clock = _sup([("xiaomihub", _path())])
    sup.start()
    sup.reads._next_silence = clock.now + 12.0
    for _ in range(S.CALM_AFTER + 2):
        _step(sup, loop, clock)
    clock.now = sup.reads._next_silence - 2.0
    assert sup._next_delay() == 2.0                              # wake at the deadline, not 5 s later
    clock.now = sup.reads._next_silence - 0.2
    assert sup._next_delay() == S.TICK_S                         # never faster than the fast interval


def test_silence_check_runs_when_due_even_in_calm_mode():
    sup, loop, clock = _sup([("xiaomihub", _path())])
    calls = []

    def check(dids):
        calls.append(clock.now)
        sup.reads._next_silence = clock.now + S.SILENCE_CHECK_S

    sup.reads.check_silence = check
    sup.start()
    for _ in range(80):
        _step(sup, loop, clock)
    assert len(calls) >= 2, "the silence check must still run"
    gaps = [b - a for a, b in zip(calls, calls[1:], strict=False)]
    assert all(g == S.SILENCE_CHECK_S for g in gaps), gaps       # on its deadline, not up to 5 s late


def test_stop_cancels_and_wake_after_stop_is_harmless():
    sup, loop, clock = _sup([("xiaomihub", _path())])
    sup.start()
    sup.stop()
    assert not loop.live()
    sup.wake()
    assert not loop.live()
    sup.wake()                                                    # never started either
    s2, l2, _ = _sup([])
    s2.wake()
    assert not l2.live()


async def test_runtime_events_wake_the_supervisor(tmp_path, harness):
    from tests.ha.conftest import light_info
    from unihome.core.types import TransportKind

    harness.add(TransportKind.XIAOMIHUB, [light_info()], state={("1001", 2, 1): True, ("1001", 2, 2): 50})
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data
    woke = []
    rt.supervisor.wake = lambda: woke.append(1)
    rt._on_avail(("1001", True, TransportKind.XIAOMIHUB))
    rt._on_devices_refresh((TransportKind.XIAOMIHUB, []))
    rt._on_device(rt.hub.device("1001"), False)
    assert len(woke) == 3
    await harness.hass.config_entries.async_unload(entry.entry_id)
