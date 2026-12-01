"""Router path pins (R3 fix2 item 1)."""
import pytest

from unihome.core.types import PropValue, TransportKind as K
from unihome.router import BreakerState

from .test_router import KEY, mk


def test_pin_by_kind_and_by_name_goes_first(bus):
    r, (hub, miio, cloud) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}), (K.CLOUD_HTTP, {}))
    r.pin("d1", K.CLOUD_HTTP)
    assert r.candidates("d1") == [cloud, hub, miio]
    assert r.pinned("d1") == "cloud_http"
    r.pin("d1", "miio_lan")
    assert r.candidates("d1") == [miio, hub, cloud]
    r.pin("d1", None)
    assert r.candidates("d1") == [hub, miio, cloud]
    assert r.pinned("d1") is None
    r.pin("d1", None)                       # unpin twice is fine


def test_pin_beats_latency_reordering(bus):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}))
    hub.health.rtt_ms_ewma = 100.0
    miio.health.rtt_ms_ewma = 1.0
    assert r.candidates("d1")[0] is miio
    r.pin("d1", K.XIAOMIHUB)
    assert r.candidates("d1") == [hub, miio]


def test_pin_second_transport_of_same_kind_by_name(bus):
    r, (h1, h2) = mk(bus, (K.XIAOMIHUB, {}), (K.XIAOMIHUB, {}))
    assert r.name_of(h2) == "xiaomihub#2"
    r.pin("d1", "xiaomihub#2")
    assert r.candidates("d1") == [h2, h1]
    r.pin("d1", K.XIAOMIHUB)                # a kind means the first of that kind
    assert r.candidates("d1") == [h1, h2]


def test_unknown_path_raises(bus):
    r, _ = mk(bus, (K.XIAOMIHUB, {}))
    with pytest.raises(ValueError):
        r.pin("d1", "nope")
    with pytest.raises(ValueError):
        r.pin("d1", K.CLOUD_HTTP)
    assert r.pinned("d1") is None


def test_pin_unreachable_is_refused(bus):
    # a path that cannot reach the device is refused (the panel shows the error)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {"reach": ["other"]}))
    with pytest.raises(ValueError):
        r.pin("d1", K.MIIO_LAN)
    assert r.candidates("d1") == [hub] and r.pinned("d1") is None


async def test_pinned_path_used_and_fails_over(bus):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}))
    r.pin("d1", K.MIIO_LAN)
    [pv] = await r.get_props([KEY])
    assert pv.source == K.MIIO_LAN and miio.calls and not hub.calls
    miio.fail = TimeoutError
    [pv] = await r.get_props([KEY])
    assert pv.source == K.XIAOMIHUB
    await r.set_props([PropValue(key=KEY, value=1)])
    assert hub.calls[-1][0] == "set"


async def test_pinned_open_circuit_is_skipped(bus):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}))
    r.pin("d1", K.MIIO_LAN)
    r._breaker(miio, "d1").force_open()
    assert r._breaker(miio, "d1").state is BreakerState.OPEN
    assert r.candidates("d1") == [hub, miio]
    [pv] = await r.get_props([KEY])
    assert pv.source == K.XIAOMIHUB


def test_snapshot_reports_pin(bus):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}))
    assert r.snapshot(["d1"])["d1"]["pinned"] is None
    r.pin("d1", K.MIIO_LAN)
    snap = r.snapshot()                     # pinned devices are listed by default
    assert snap["d1"]["pinned"] == "miio_lan" and snap["d1"]["path"] == "miio_lan"
    assert snap["d1"]["fallbacks"] == ["xiaomihub"]
