"""Tests for runtime memory trimming, poll backoff, and bounded poll concurrency."""
from __future__ import annotations

import asyncio
import time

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

    assert calls == ["trim_caches"]
    assert miio2miot._data.cache_info().currsize == 1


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


class _RuntimeClock:
    """Stand-in for ``runtime.time`` with a fake ``monotonic`` for the runtime only.

    Patching ``time.monotonic`` itself also moves the event loop clock, so loop timers set
    during setup fire or freeze depending on the machine's uptime."""

    def __init__(self, now: list[float]) -> None:
        self._now = now

    def monotonic(self) -> float:
        return self._now[0]

    def __getattr__(self, name: str):
        return getattr(time, name)


async def _quiet_runtime(rt) -> None:
    """Leave only the test's own polls: stop the poll loop, let setup's reads finish and
    mark every device as read, so no initial-read retry calls the fake refresh."""
    task, rt._poll_task = rt._poll_task, None
    if task is not None:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    while rt._tasks:
        await asyncio.gather(*list(rt._tasks), return_exceptions=True)
    rt._refreshed.update(rt.hub.devices)


async def test_poll_once_backs_off_failing_device_and_resets_on_recovery(hass, harness, monkeypatch):
    harness.add(TransportKind.XIAOMIHUB, [light_info(), plug_info()], push=False)
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup(options={"poll_interval": 20})
    rt = entry.runtime_data
    assert rt._poll_interval == 20
    await _quiet_runtime(rt)

    now = [100.0]
    monkeypatch.setattr(rt_mod, "time", _RuntimeClock(now))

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

    # _on_prop also clears backoff and updates last_seen; age last_seen so recovery poll runs.
    rt._on_prop(PropValue(PropKey("1001", 2, 1), True, source=TransportKind.CLOUD_HTTP))
    assert "1001" not in rt._poll_backoff
    rt.last_seen["1001"] -= 60.0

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


async def test_shipped_customizes_reload_uses_executor_after_trim(hass, harness, monkeypatch):
    harness.add(TransportKind.XIAOMIHUB, [light_info()])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data
    rt.hub.overrides = None

    rt._trim_memory()
    await hass.async_block_till_done()
    assert customizes_store._shipped.cache_info().currsize == 1
    customizes_store.clear_shipped_cache()
    assert customizes_store._shipped.cache_info().currsize == 0

    exec_targets: list[str] = []

    async def spy_exec(target, *args):
        exec_targets.append(getattr(target, "__name__", repr(target)))
        return await asyncio.to_thread(target, *args)

    monkeypatch.setattr(hass, "async_add_executor_job", spy_exec, raising=False)
    await rt.manager._raw_descriptions("1001")
    assert "_shipped" in exec_targets
    assert customizes_store._shipped.cache_info().currsize == 1


async def test_async_drop_device_prunes_all_per_did_state(hass, harness):
    harness.add(TransportKind.XIAOMIHUB, [light_info(), plug_info()])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data

    rt._poll_backoff["1001"] = (2, 999.0)
    rt._refresh_failed_at["1001"] = 123.0
    rt._refreshed.add("1001")
    rt._refreshing.add("1001")
    rt._dirty.add("1001")
    rt.last_seen["1001"] = 456.0
    rt.pending_pins["1001"] = "xiaomihub"
    rt.supervisor.reads.note_push("1001")
    rt.supervisor.reads.mark_read("1001")

    dropped = await rt.async_drop_device("1001")
    assert dropped >= 1
    assert "1001" not in rt._poll_backoff
    assert "1001" not in rt._refresh_failed_at
    assert "1001" not in rt._refreshed
    assert "1001" not in rt._refreshing
    assert "1001" not in rt._dirty
    assert "1001" not in rt.last_seen
    assert "1001" not in rt.pending_pins
    assert "1001" not in rt._listeners
    assert "1001" not in rt.supervisor.reads.boot_read
    assert "1001" not in rt.supervisor.reads._last_push


async def test_poll_once_falls_back_to_polling_when_push_transport_disconnected(hass, harness, monkeypatch):
    harness.add(TransportKind.XIAOMIHUB, [plug_info()], push=True)
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data
    t = harness.transports[TransportKind.XIAOMIHUB]

    refreshed: list[str] = []

    async def fake_refresh(did: str) -> None:
        refreshed.append(did)

    monkeypatch.setattr(rt.hub, "refresh", fake_refresh)

    # Push transport connected -> not polled
    assert await rt.async_poll_once() == 0
    assert refreshed == []

    # Push transport disconnected -> falls back to polling
    t.health.connected = False
    assert await rt.async_poll_once() == 1
    assert refreshed == ["1002"]

    # Push transport recovers -> polling suppressed again
    refreshed.clear()
    t.health.connected = True
    assert await rt.async_poll_once() == 0
    assert refreshed == []


async def test_unsubscribe_prunes_empty_listeners_and_panel_timers(hass, harness):
    harness.add(TransportKind.XIAOMIHUB, [light_info()])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data

    unsub_dev = rt.subscribe("9999", lambda *_a: None)
    assert "9999" in rt._listeners
    unsub_dev()
    assert "9999" not in rt._listeners

    unsub_panel = rt.panel_subscribe(lambda _msg: None)
    assert rt._sample_handle is not None
    unsub_panel()
    assert rt._sample_handle is None
    assert rt._flush_handle is None


def test_option_avoids_full_dict_eq_when_unchanged_and_returns_copies():
    class _CountingEq:
        def __init__(self, val):
            self.val = val
            self.eq_calls = 0

        def __eq__(self, other):
            self.eq_calls += 1
            return isinstance(other, _CountingEq) and self.val == other.val

    heavy = _CountingEq("untouched")
    opts = {"link_stats": True, "heavy": heavy, "pins": {"1001": "xiaomihub"}}
    rt = rt_mod.UniHomeRuntime.__new__(rt_mod.UniHomeRuntime)
    rt.entry = type("_E", (), {"options": opts})()

    assert rt.option("link_stats") is True
    baseline_eq = heavy.eq_calls
    for _ in range(25):
        assert rt.option("link_stats") is True
    # Reading unrelated key 'link_stats' must not compare 'heavy' when options dict is same object.
    assert heavy.eq_calls == baseline_eq

    got_pins = rt.option("pins")
    got_pins["1002"] = "cloud_http"
    assert rt.option("pins") == {"1001": "xiaomihub"}
