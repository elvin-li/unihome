"""Tests for runtime memory trimming, poll backoff, and bounded poll concurrency."""
from __future__ import annotations

import asyncio

from custom_components.unihome import runtime as rt_mod
from unihome.core.customizes import miio2miot, store as customizes_store
from unihome.core.types import PropKey, PropValue, TransportKind

from .conftest import DeviceInfo, LIGHT_URN, light_info, plug_info


def _dev(did: str) -> DeviceInfo:
    return DeviceInfo(did=did, model="fake.light.v1", name=f"Dev {did}", urn=LIGHT_URN)


async def test_trim_memory_clears_spec_shipped_and_miio2miot_caches(hass, harness, monkeypatch):
    harness.add(TransportKind.XIAOMIHUB, [light_info()])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data

    # Warm miio2miot's lru_cache so currsize > 0 before trimming.
    miio2miot._data()
    assert miio2miot._data.cache_info().currsize == 1

    calls: list[str] = []
    orig_trim = rt.hub.specs.trim_caches
    orig_clear_shipped = customizes_store.clear_shipped_cache

    def spy_trim() -> None:
        calls.append("trim_caches")
        orig_trim()

    def spy_clear_shipped() -> None:
        calls.append("clear_shipped")
        orig_clear_shipped()

    monkeypatch.setattr(rt.hub.specs, "trim_caches", spy_trim)
    monkeypatch.setattr(customizes_store, "clear_shipped_cache", spy_clear_shipped)

    rt._trim_memory()
    await hass.async_block_till_done()

    assert calls == ["trim_caches", "clear_shipped"]
    assert miio2miot._data.cache_info().currsize == 0


def test_trim_all_caches_handles_missing_or_failing_loader():
    miio2miot._data()
    assert miio2miot._data.cache_info().currsize == 1

    class BrokenLoader:
        def trim_caches(self) -> None:
            raise RuntimeError("boom")

    rt_mod._trim_all_caches(BrokenLoader())
    assert miio2miot._data.cache_info().currsize == 0

    miio2miot._data()
    rt_mod._trim_all_caches(None)
    assert miio2miot._data.cache_info().currsize == 0


async def test_poll_once_backs_off_failing_device_and_resets_on_recovery(hass, harness, monkeypatch):
    harness.add(TransportKind.XIAOMIHUB, [light_info(), plug_info()], push=False)
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup(options={"poll_interval": 20})
    rt = entry.runtime_data
    assert rt._poll_interval == 20

    now = [100.0]
    monkeypatch.setattr(rt_mod.time, "monotonic", lambda: now[0])

    refreshed: list[str] = []
    fail_1001 = [True]

    async def fake_refresh(did: str) -> None:
        refreshed.append(did)
        if did == "1001" and fail_1001[0]:
            raise TimeoutError("offline")

    monkeypatch.setattr(rt.hub, "refresh", fake_refresh)

    # 1st poll: 1001 fails (fails=1, delay=20s -> next 120.0), 1002 succeeds.
    assert await rt.async_poll_once() == 1
    assert set(refreshed) == {"1001", "1002"}
    assert rt._poll_backoff["1001"] == (1, 120.0)
    assert "1002" not in rt._poll_backoff

    # 2nd poll before backoff expires: 1001 is skipped, 1002 is polled.
    refreshed.clear()
    now[0] = 110.0
    assert await rt.async_poll_once() == 1
    assert refreshed == ["1002"]

    # 3rd poll after backoff expires: 1001 fails again (fails=2, delay=40s -> next 165.0).
    refreshed.clear()
    now[0] = 125.0
    assert await rt.async_poll_once() == 1
    assert set(refreshed) == {"1001", "1002"}
    assert rt._poll_backoff["1001"] == (2, 165.0)

    # _on_avail(..., False) keeps backoff intact.
    rt._on_avail(("1001", False))
    assert "1001" in rt._poll_backoff

    # _on_avail(..., True) clears backoff so 1001 polls immediately.
    rt._on_avail(("1001", True))
    assert "1001" not in rt._poll_backoff

    refreshed.clear()
    now[0] = 130.0
    assert await rt.async_poll_once() == 1
    assert set(refreshed) == {"1001", "1002"}
    assert rt._poll_backoff["1001"] == (1, 150.0)

    # _on_prop also clears backoff.
    rt._on_prop(PropValue(PropKey("1001", 2, 1), True, source=TransportKind.CLOUD_HTTP))
    assert "1001" not in rt._poll_backoff

    # Once 1001 recovers on poll, both succeed and backoff stays clear.
    fail_1001[0] = False
    refreshed.clear()
    assert await rt.async_poll_once() == 2
    assert set(refreshed) == {"1001", "1002"}
    assert rt._poll_backoff == {}

    # async_stop clears any remaining backoff state.
    rt._poll_backoff["1001"] = (3, 999.0)
    await hass.config_entries.async_unload(entry.entry_id)
    assert rt._poll_backoff == {}


async def test_poll_once_bounded_concurrency(hass, harness, monkeypatch):
    devices = [_dev(f"20{i:02d}") for i in range(10)]
    harness.add(TransportKind.XIAOMIHUB, devices, push=False)
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data

    in_flight = 0
    max_in_flight = 0

    async def slow_refresh(did: str) -> None:
        nonlocal in_flight, max_in_flight
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        try:
            await asyncio.sleep(0.01)
        finally:
            in_flight -= 1

    monkeypatch.setattr(rt.hub, "refresh", slow_refresh)

    n = await rt.async_poll_once()
    assert n == 10
    assert 1 < max_in_flight <= 4
