"""Property: candidates() returns every reachable path exactly once, whatever the state.

Hypothesis builds a router with up to 8 paths (repeated kinds included), random reach sets,
priorities, pins, latency samples per op, failure outcomes, open / half-open circuits and
push freshness, then checks the ordering invariants for every op.
"""
from hypothesis import HealthCheck, given, settings, strategies as st

from unihome.core.bus import PROP, EventBus
from unihome.core.types import PropKey, PropValue, TransportKind as K
from unihome.router import BreakerState, RouterConfig, TransportRouter

from .fakes import FakeTransport

KINDS = [k for k in K if k is not K.CLOUD_MQTT]
DIDS = ["d1", "d2"]
OPS = ("read", "write", "action")


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class PushFake(FakeTransport):
    @property
    def supports_push(self) -> bool:
        return True


path_st = st.fixed_dictionaries({
    "kind": st.sampled_from(KINDS),
    "push": st.booleans(),
    "reach": st.sets(st.sampled_from(DIDS + ["x"])),
    "prio": st.one_of(st.none(), st.integers(0, 100)),
    "rtt": st.one_of(st.none(), st.floats(0.1, 500)),
    "lat": st.dictionaries(st.sampled_from(OPS), st.lists(st.floats(0.0, 2000), max_size=8)),
    "outcomes": st.dictionaries(st.sampled_from(OPS), st.lists(st.booleans(), max_size=8)),
    "breaker": st.sampled_from(["closed", "open", "failing"]),
    "pushed": st.booleans(),
})


@settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(paths=st.lists(path_st, min_size=1, max_size=8), pin=st.integers(-1, 7),
       did=st.sampled_from(DIDS), age=st.floats(0, 900), ratio=st.floats(1.0, 4.0))
def test_candidates_is_a_permutation_of_reachable_paths(paths, pin, did, age, ratio):
    bus = EventBus()
    clock = Clock()
    cfg = RouterConfig(faster_ratio=ratio, min_samples=1, demote_min_attempts=1)
    r = TransportRouter([], bus, config=cfg, clock=clock)
    ts = []
    for p in paths:
        cls = PushFake if p["push"] else FakeTransport
        t = cls(p["kind"], bus, reach=p["reach"])
        t.health.rtt_ms_ewma = p["rtt"]
        r.add_transport(t, priority=p["prio"])
        ts.append(t)
    for t, p in zip(ts, paths):
        n = r.name_of(t)
        for op, xs in p["lat"].items():
            for x in xs:
                r._ostats(n, did, op).add_latency(x)
        for op, oks in p["outcomes"].items():
            for ok in oks:
                r._ostats(n, did, op).add_outcome(ok, clock())
        br = r._breaker(t, did)
        if p["breaker"] == "open":
            br.force_open()            # ``age`` below may move it to half-open
        elif p["breaker"] == "failing":
            br.record_failure()
        if p["pushed"]:
            bus.publish(PROP, PropValue(PropKey(did, 2, 1), 1, source=t.kind))
    reach = [t for t in ts if did in t.reach]
    if 0 <= pin < len(ts) and did in ts[pin].reach:
        r.pin(did, r.name_of(ts[pin]))
    clock.t += age                     # ages pushes, failures and circuits together

    for op in OPS:
        got = r.candidates(did, op)
        assert sorted(map(id, got)) == sorted(map(id, reach))       # each exactly once
        assert len(got) == len({id(t) for t in got})
        states = [r._breaker(t, did).state for t in got]
        seen_open = False
        for s in states:                                           # open circuits last
            if s is BreakerState.OPEN:
                seen_open = True
            else:
                assert not seen_open
        pinned = r.pinned(did)
        if pinned is not None and got:
            first_ok = [t for t in got if r._breaker(t, did).state is not BreakerState.OPEN]
            if any(r.name_of(t) == pinned for t in first_ok):
                assert r.name_of(got[0]) == pinned
        assert [t for t, _ in r._order(did, op, None)] == got
        ex = r.explain(did)["ops"][op]["order"]
        assert ex == [r.name_of(t) for t in got]


@settings(max_examples=100, deadline=None)
@given(kinds=st.lists(st.sampled_from(KINDS), min_size=1, max_size=6))
def test_unreachable_device_has_no_candidates(kinds):
    bus = EventBus()
    r = TransportRouter([FakeTransport(k, bus, reach=["d1"]) for k in kinds], bus)
    for op in OPS:
        assert r.candidates("zz", op) == []
        assert len(r.candidates("d1", op)) == len(kinds)
