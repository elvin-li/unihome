"""Tests for HA latency seed Store persistence and heavy router/diagnostic refresh throttling."""
from __future__ import annotations

import logging
import time
from types import SimpleNamespace

from custom_components.unihome.core import latency_store
from custom_components.unihome import runtime as rt_mod
from custom_components.unihome.const import DOMAIN
from custom_components.unihome.runtime import HEAVY_PROP_TTL_S, UniHomeRuntime
from unihome.core.entities import EntityDesc, Platform, PropRef
from unihome.core.types import DeviceInfo, PropKey, PropValue, TransportKind

from .conftest import Harness, light_info, plug_info


class _RuntimeClock:
    def __init__(self, now: list[float]) -> None:
        self._now = now

    def monotonic(self) -> float:
        return self._now[0]

    def __getattr__(self, name: str):
        return getattr(time, name)


async def test_latency_store_round_trip_across_runtime_restart_and_trim(hass, spec_loader, caplog):
    dev = light_info()
    opts = {"transports": {"xiaomihub": {"enabled": True}, "miio_lan": {"enabled": True}}}
    h1 = Harness(hass, spec_loader)
    h1.add(TransportKind.XIAOMIHUB, [dev], state={("1001", 2, 1): True})
    h1.add(TransportKind.MIIO_LAN, [dev], state={("1001", 2, 1): True})

    caplog.set_level(logging.INFO, logger="custom_components.unihome.core.latency_store")
    entry1 = await h1.setup(options=opts)
    rt1: UniHomeRuntime = entry1.runtime_data
    router1 = rt1.stack.router

    # Record measured latencies on router1: miio_lan (3.2ms) >2x faster than xiaomihub (24.0ms).
    router1._stats("xiaomihub", "1001").clear()
    router1._stats("xiaomihub", "1001").add_latency(24.0)
    router1._stats("miio_lan", "1001").clear()
    router1._stats("miio_lan", "1001").add_latency(3.2)

    # Periodic _trim_memory saves seeds via Store without emitting INFO/WARNING logs.
    rt1._trim_memory()
    await hass.async_block_till_done()
    stored = hass.data["_stores"].get(f"{DOMAIN}.latency_seeds")
    assert stored == {"seeds": {"1001": {"xiaomihub": 24.0, "miio_lan": 3.2}}}

    # Update latency and verify clean shutdown (unload) also persists latest p50s.
    router1._stats("miio_lan", "1001").clear()
    router1._stats("miio_lan", "1001").add_latency(4.5)
    assert await hass.config_entries.async_unload(entry1.entry_id)
    stored_after_stop = hass.data["_stores"].get(f"{DOMAIN}.latency_seeds")
    assert stored_after_stop == {"seeds": {"1001": {"xiaomihub": 24.0, "miio_lan": 4.5}}}
    assert [r for r in caplog.records if r.levelno >= logging.INFO] == []

    # Restart with a fresh Harness/Stack sharing the same hass.data["_stores"]:
    # Make device list empty initially so no initial refresh runs before we inspect cold-boot seeds.
    h2 = Harness(hass, spec_loader)
    h2.add(TransportKind.XIAOMIHUB, [])
    h2.add(TransportKind.MIIO_LAN, [])
    entry2 = await h2.setup(options=opts)
    rt2: UniHomeRuntime = entry2.runtime_data
    router2 = rt2.stack.router

    # Make both transports reach 1001 and verify warm-start routing knows p50s immediately with ok == 0.
    for t in h2.transports.values():
        t.devices["1001"] = dev
    cands = router2.candidates("1001", "read")
    assert [t.kind for t in cands] == [TransportKind.MIIO_LAN, TransportKind.XIAOMIHUB]
    m2 = router2.metrics("1001")
    assert m2["miio_lan"]["p50_ms"] == 4.5
    assert m2["miio_lan"]["ok"] == 0
    assert m2["xiaomihub"]["p50_ms"] == 24.0
    assert m2["xiaomihub"]["ok"] == 0


async def test_latency_store_empty_and_missing_store_fallbacks(hass, monkeypatch):
    empty_router = SimpleNamespace(
        export_latency_seeds=lambda: {},
        seed_latencies=lambda seeds: len(seeds),
    )
    assert await latency_store.async_save_seeds(hass, empty_router) == 0
    assert f"{DOMAIN}.latency_seeds" not in hass.data.get("_stores", {})
    assert await latency_store.async_load_seeds(hass, empty_router) == 0

    # Graceful fallback when Store raises or hass has no .data attribute.
    broken_hass = SimpleNamespace()
    seeded_router = SimpleNamespace(
        export_latency_seeds=lambda: {"d1": {"xiaomihub": 1.5}},
        seed_latencies=lambda seeds: 99,
    )
    assert await latency_store.async_save_seeds(broken_hass, seeded_router) == 0
    assert await latency_store.async_load_seeds(broken_hass, seeded_router) == 0


def test_active_refresh_keys_throttles_heavy_router_and_diag_text_props(hass, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(rt_mod, "time", _RuntimeClock(now))

    cache: dict[PropKey, PropValue] = {}
    devices = {
        "rd08": DeviceInfo(did="rd08", model="xiaomi.router.rd08", name="Router RD08"),
        "dev2": DeviceInfo(did="dev2", model="fake.sensor.v1", name="Sensor Dev"),
    }

    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt.hass = hass
    rt._heavy_read_at = {}
    rt.hub = SimpleNamespace(
        device=lambda did: devices.get(did),
        cached=lambda k: cache.get(k),
    )
    rt.manager = SimpleNamespace(
        descs={
            "rd08": [
                EntityDesc(Platform.SENSOR, "sensor_2_1", "Download", 2, props={"value": PropRef(2, 1)}),
                EntityDesc(Platform.SENSOR, "sensor_2_2", "Upload", 2, props={"value": PropRef(2, 2)}),
                EntityDesc(Platform.SENSOR, "sensor_2_3", "CPU", 2, props={"value": PropRef(2, 3)}),
                EntityDesc(Platform.SENSOR, "sensor_2_20", "Connected MACs", 2, props={"value": PropRef(2, 20)}),
                EntityDesc(Platform.TEXT, "text_2_24", "Router Config", 2, props={"value": PropRef(2, 24)}),
                EntityDesc(Platform.SWITCH, "switch_5_1", "LED", 5, props={"on": PropRef(5, 1)}),
            ],
            "dev2": [
                EntityDesc(Platform.SENSOR, "sensor_2_1", "Temp", 2, props={"value": PropRef(2, 1)}),
                EntityDesc(Platform.TEXT, "text_2_2", "Label", 2, props={"value": PropRef(2, 2)}),
                EntityDesc(
                    Platform.TEXT,
                    "text_9_1",
                    "Raw Debug Blob",
                    9,
                    props={"value": PropRef(9, 1)},
                    options={"entity_category": "diagnostic"},
                ),
            ],
        }
    )

    rd08_keys = [
        PropKey("rd08", 2, 1),
        PropKey("rd08", 2, 2),
        PropKey("rd08", 2, 3),
        PropKey("rd08", 2, 20),
        PropKey("rd08", 2, 24),
        PropKey("rd08", 5, 1),
    ]
    fast_rd08_keys = [
        PropKey("rd08", 2, 1),
        PropKey("rd08", 2, 2),
        PropKey("rd08", 2, 3),
        PropKey("rd08", 5, 1),
    ]

    # 1st refresh: cache empty -> all keys allowed through and stamped.
    assert rt._active_refresh_keys("rd08", rd08_keys) == rd08_keys
    assert rt._heavy_read_at[("rd08", 2, 20)] == 1000.0
    assert rt._heavy_read_at[("rd08", 2, 24)] == 1000.0

    # Populate cache: 2.20 succeeds (code=0), 2.24 failed (code=-4004).
    cache[PropKey("rd08", 2, 20)] = PropValue(PropKey("rd08", 2, 20), "[{}]", code=0)
    cache[PropKey("rd08", 2, 24)] = PropValue(PropKey("rd08", 2, 24), None, code=-4004)

    # 2nd refresh at +60s (< 300s): 2.20 is throttled, 2.24 retries since code != 0, fast keys stay!
    now[0] = 1060.0
    got_2 = rt._active_refresh_keys("rd08", rd08_keys)
    assert got_2 == [*fast_rd08_keys[:3], PropKey("rd08", 2, 24), PropKey("rd08", 5, 1)]

    # Once 2.24 also caches code=0, both 2.20 and 2.24 are throttled inside HEAVY_PROP_TTL_S.
    cache[PropKey("rd08", 2, 24)] = PropValue(PropKey("rd08", 2, 24), "cfg", code=0)
    now[0] = 1200.0
    assert rt._active_refresh_keys("rd08", rd08_keys) == fast_rd08_keys

    # At 1000 + HEAVY_PROP_TTL_S (1300.0), 2.20 expires TTL and refreshes again while 2.24 (stamped at 1060) waits.
    now[0] = 1000.0 + HEAVY_PROP_TTL_S
    got_3 = rt._active_refresh_keys("rd08", rd08_keys)
    assert got_3 == [*fast_rd08_keys[:3], PropKey("rd08", 2, 20), PropKey("rd08", 5, 1)]
    assert rt._heavy_read_at[("rd08", 2, 20)] == 1000.0 + HEAVY_PROP_TTL_S

    # Non-router device: diagnostic text (9, 1) throttles once cached, normal text (2, 2) & sensor (2, 1) do not.
    dev2_keys = [PropKey("dev2", 2, 1), PropKey("dev2", 2, 2), PropKey("dev2", 9, 1)]
    assert rt._active_refresh_keys("dev2", dev2_keys) == dev2_keys
    cache[PropKey("dev2", 2, 1)] = PropValue(PropKey("dev2", 2, 1), 25, code=0)
    cache[PropKey("dev2", 2, 2)] = PropValue(PropKey("dev2", 2, 2), "hi", code=0)
    cache[PropKey("dev2", 9, 1)] = PropValue(PropKey("dev2", 9, 1), "diag-blob", code=0)
    now[0] += 30.0
    assert rt._active_refresh_keys("dev2", dev2_keys) == [PropKey("dev2", 2, 1), PropKey("dev2", 2, 2)]


async def test_async_drop_device_cleans_heavy_read_at_for_dropped_did(hass, harness):
    harness.add(TransportKind.XIAOMIHUB, [light_info(), plug_info()])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt: UniHomeRuntime = entry.runtime_data

    rt._heavy_read_at[("1001", 2, 20)] = 100.0
    rt._heavy_read_at[("1001", 2, 24)] = 100.0
    rt._heavy_read_at[("1002", 2, 20)] = 100.0

    await rt.async_drop_device("1001")
    assert ("1001", 2, 20) not in rt._heavy_read_at
    assert ("1001", 2, 24) not in rt._heavy_read_at
    assert rt._heavy_read_at.get(("1002", 2, 20)) == 100.0
