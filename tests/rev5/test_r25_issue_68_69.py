"""Regression tests for GitHub issues #68 and #69 (v0.1.29)."""
from __future__ import annotations

import dataclasses
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT / "tests" / "ha" / "stubs"), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from custom_components.unihome.runtime import UniHomeRuntime  # noqa: E402
from tests.router.fakes import FakeTransport  # noqa: E402
from unihome.core.bus import EventBus  # noqa: E402
from unihome.core.customizes.spec_patch import load_patches  # noqa: E402
from unihome.core.hub import Hub  # noqa: E402
from unihome.core.spec import parse_spec  # noqa: E402
from unihome.core.types import DeviceInfo, PropKey, TransportKind  # noqa: E402
from unihome.core.values import decode_value  # noqa: E402
from unihome.router import TransportRouter  # noqa: E402


def _plug_212a01_spec():
    doc = {
        "type": "urn:miot-spec-v2:device:outlet:0000A002:chuangmi-212a01:2",
        "description": "Outlet",
        "services": [
            {
                "iid": 2,
                "type": "urn:miot-spec-v2:service:switch:0000780C:chuangmi-212a01:1",
                "description": "Switch",
                "properties": [
                    {
                        "iid": 1,
                        "type": "urn:miot-spec-v2:property:on:00000006:chuangmi-212a01:1",
                        "description": "Switch Status",
                        "format": "bool",
                        "access": ["read", "write", "notify"],
                    }
                ],
            },
            {
                "iid": 5,
                "type": "urn:miot-spec-v2:service:power-consumption:0000780E:chuangmi-212a01:1",
                "description": "Power Consumption",
                "properties": [
                    {
                        "iid": 1,
                        "type": "urn:miot-spec-v2:property:power-consumption:0000002F:chuangmi-212a01:1",
                        "description": "Power Consumption",
                        "format": "uint32",
                        "access": ["read", "notify"],
                    },
                    {
                        "iid": 6,
                        "type": "urn:miot-spec-v2:property:electric-power:00000066:chuangmi-212a01:1",
                        "description": "Electric Power",
                        "format": "uint32",
                        "access": ["read", "notify"],
                        "value-range": [0, 250000, 1],
                    },
                ],
            },
        ],
    }
    return parse_spec(load_patches().apply(doc))


def test_memory_trim_keeps_cloud_stat_timer() -> None:
    """Issue #68: _schedule_memory_trim must not cancel _cloud_stat_handle."""
    class _Handle:
        def __init__(self, delay: float, cb) -> None:
            self.delay = delay
            self.cb = cb
            self.cancelled = False

        def cancel(self) -> None:
            self.cancelled = True

    class _Loop:
        def call_later(self, delay: float, cb):
            return _Handle(delay, cb)

    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt.hass = SimpleNamespace(loop=_Loop())
    rt._stopped = False
    rt._trim_handle = None
    rt._cloud_stat_handle = None
    rt._cloud_stat_specs = {}

    rt.register_cloud_stat("plug1", "prop.5.1", "stat_day_v3", 1.0)
    stat_handle = rt._cloud_stat_handle
    assert stat_handle is not None
    assert not stat_handle.cancelled

    rt._schedule_memory_trim()
    assert rt._cloud_stat_handle is stat_handle
    assert not stat_handle.cancelled
    assert rt._trim_handle is not None


def test_plug_212a01_small_energy_not_rounded_to_zero() -> None:
    """Issue #69a: 212a01 raw=100 decodes to 0.0006 kWh instead of rounding to 0."""
    spec = _plug_212a01_spec()
    prop = spec.prop(5, 1)
    assert prop is not None
    assert prop.value_range is not None
    assert prop.value_range.step == pytest.approx(0.000001)
    assert decode_value(prop, 100) == pytest.approx(0.0006)
    assert decode_value(prop, 1_000_000) == pytest.approx(6.0)


@pytest.mark.asyncio
async def test_poll_rereads_meter_props_for_push_fresh_device_and_notifies() -> None:
    """Issue #69b: push-fresh devices re-read power-consumption on poll interval and notify."""
    bus = EventBus()
    spec = _plug_212a01_spec()
    tr = FakeTransport(TransportKind.MIIO_LAN, bus, reach={"plug1"})
    tr.store[PropKey("plug1", 5, 1)] = 100
    tr.store[PropKey("plug1", 2, 1)] = True
    tr.store[PropKey("plug1", 5, 6)] = 4224
    router = TransportRouter([tr], bus)
    hub = Hub(bus, router, validate=False)
    plug = DeviceInfo(did="plug1", model="chuangmi.plug.212a01", name="Plug 2")
    hub.merge_devices(TransportKind.MIIO_LAN, [plug])
    hub.set_spec("plug1", spec)

    notify_calls: list[tuple[str, str, object]] = []
    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt.hub = hub
    rt.stack = SimpleNamespace(transports=(tr,), router=router)
    rt.excluded = set()
    rt.last_seen = {"plug1": time.time()}
    rt._poll_interval = 60
    rt._poll_backoff = {}
    rt._meter_poll_at = {}
    rt.option = lambda _k, default=False: default
    rt._notify = lambda did, kind, payload: notify_calls.append((did, kind, payload))

    polled = await rt.async_poll_once()
    assert polled == 0
    get_calls = [arg for op, arg in tr.calls if op == "get"]
    assert get_calls == [[PropKey("plug1", 5, 1)]]
    assert hub.cached_value("plug1", 5, 1) == pytest.approx(0.0006)
    assert ("plug1", "prop", (5, 1)) in notify_calls

    # Subsequent immediate poll must respect the per-device metering rate limit.
    polled_again = await rt.async_poll_once()
    assert polled_again == 0
    assert [arg for op, arg in tr.calls if op == "get"] == [[PropKey("plug1", 5, 1)]]

    # Even with rate-limit cleared, a fresh cached value skips re-reading.
    rt._meter_poll_at.clear()
    await rt.async_poll_once()
    assert [arg for op, arg in tr.calls if op == "get"] == [[PropKey("plug1", 5, 1)]]

    # Once the cached value goes stale, clearing the rate-limit allows a fresh read.
    k51 = PropKey("plug1", 5, 1)
    cached = hub.cached(k51)
    assert cached is not None
    hub._state[k51] = dataclasses.replace(cached, ts=time.monotonic() - 3600)
    rt._meter_poll_at.clear()
    await rt.async_poll_once()
    assert [arg for op, arg in tr.calls if op == "get"] == [[k51], [k51]]


@pytest.mark.asyncio
async def test_full_poll_notifies_entities() -> None:
    """Issue #69c: full background poll notifies entities for every read property."""
    bus = EventBus()
    spec = _plug_212a01_spec()
    tr = FakeTransport(TransportKind.MIIO_LAN, bus, reach={"plug1"})
    tr.store[PropKey("plug1", 5, 1)] = 100
    tr.store[PropKey("plug1", 2, 1)] = True
    tr.store[PropKey("plug1", 5, 6)] = 4224
    router = TransportRouter([tr], bus)
    hub = Hub(bus, router, validate=False)
    plug = DeviceInfo(did="plug1", model="chuangmi.plug.212a01", name="Plug 2")
    hub.merge_devices(TransportKind.MIIO_LAN, [plug])
    hub.set_spec("plug1", spec)

    notify_calls: list[tuple[str, str, object]] = []
    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt.hub = hub
    rt.stack = SimpleNamespace(transports=(tr,), router=router)
    rt.excluded = set()
    rt.last_seen = {}
    rt._poll_interval = 60
    rt._poll_backoff = {}
    rt._meter_poll_at = {}
    rt.option = lambda _k, default=False: default
    rt._notify = lambda did, kind, payload: notify_calls.append((did, kind, payload))

    polled = await rt.async_poll_once()
    assert polled == 1
    assert ("plug1", "prop", (5, 1)) in notify_calls
    assert ("plug1", "prop", (2, 1)) in notify_calls
    assert ("plug1", "prop", (5, 6)) in notify_calls
