"""Regression tests for keeping _confirmed_by_did in sync with _confirmed."""
from __future__ import annotations

import pytest

from tests.router.fakes import FakeTransport, TransportError
from unihome.core.bus import EventBus
from unihome.core.types import PropKey, PropValue, TransportKind
from unihome.router.config import RouterConfig
from unihome.router.router import TransportRouter


async def test_force_write_clears_confirmed_by_did_when_write_fails() -> None:
    bus = EventBus()
    tr = FakeTransport(TransportKind.MIIO_LAN, bus, reach=("d1",))
    router = TransportRouter(
        [tr],
        bus,
        config=RouterConfig(write_noop_window=60.0, coalesce_window=0.0),
    )
    k = PropKey("d1", 2, 1)
    await router.set_props([PropValue(k, True)])
    assert k in router._confirmed
    assert router._confirmed_by_did == {"d1": {k}}

    tr.fail = TransportError("write failed")
    with pytest.raises(TransportError):
        await router.set_props([PropValue(k, True)], force=True)

    assert k not in router._confirmed
    assert "d1" not in router._confirmed_by_did
    await router.stop()


async def test_failed_and_rejected_writes_clean_confirmed_by_did() -> None:
    bus = EventBus()
    tr = FakeTransport(TransportKind.MIIO_LAN, bus, reach=("d1",))
    router = TransportRouter(
        [tr],
        bus,
        config=RouterConfig(write_noop_window=60.0, coalesce_window=0.0),
    )
    k1 = PropKey("d1", 2, 1)
    k2 = PropKey("d1", 2, 2)
    await router.set_props([PropValue(k1, 1), PropValue(k2, 2)])
    assert router._confirmed_by_did == {"d1": {k1, k2}}

    # Transport error on k1 drops only k1 from _confirmed_by_did.
    tr.fail = TransportError("boom")
    with pytest.raises(TransportError):
        await router.set_props([PropValue(k1, 10)])
    assert k1 not in router._confirmed
    assert router._confirmed_by_did == {"d1": {k2}}

    # Explicit per-prop rejection on k2 drops k2 and deletes empty device bucket.
    tr.fail = None

    async def _reject_props(values):
        return [PropValue(key=v.key, value=v.value, code=-4003) for v in values]

    tr.set_props = _reject_props  # type: ignore[method-assign]
    res = await router.set_props([PropValue(k2, 20)])
    assert res[0].code == -4003
    assert k2 not in router._confirmed
    assert "d1" not in router._confirmed_by_did
    await router.stop()


async def test_cut_write_cleans_confirmed_by_did() -> None:
    bus = EventBus()
    t1 = FakeTransport(TransportKind.MIIO_LAN, bus, reach=("d1",))
    t2 = FakeTransport(TransportKind.CLOUD_HTTP, bus, reach=("d1",))
    router = TransportRouter(
        [t1, t2],
        bus,
        config=RouterConfig(write_noop_window=60.0, coalesce_window=0.0),
    )
    k = PropKey("d1", 2, 1)
    await router.set_props([PropValue(k, 1)])
    assert router._confirmed_by_did == {"d1": {k}}

    # Timeout on primary path triggers a cut write and fails over to t2.
    t1.fail = TimeoutError("timed out")
    res = await router.set_props([PropValue(k, 2)])
    assert res[0].code == 0
    assert k not in router._confirmed
    assert "d1" not in router._confirmed_by_did
    await router.stop()
