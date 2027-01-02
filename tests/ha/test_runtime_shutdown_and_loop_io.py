"""Regression tests for runtime supervisor shutdown awaiting and event-loop I/O guards."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from custom_components.unihome.core.supervisor import is_sleepy_or_passive_device
from unihome.core.customizes import store as customizes_store


@pytest.mark.asyncio
async def test_load_customizes_allow_io_false_never_opens_file_when_cold(monkeypatch: pytest.MonkeyPatch) -> None:
    """When shipped customizes are cold, allow_io=False must not perform blocking file I/O."""
    customizes_store.clear_shipped_cache()
    monkeypatch.setattr(customizes_store, "_use_rodata", lambda: False)

    with patch("builtins.open", side_effect=AssertionError("unexpected blocking open")):
        cz = customizes_store.load_customizes(allow_io=False)
        assert cz.model_options("xiaomi.demo.v1") == {}

        # Event-loop call from supervisor silence check must also avoid blocking open.
        info = SimpleNamespace(did="123456", model="xiaomi.demo.v1", protocol="wifi", extra={})
        assert is_sleepy_or_passive_device(info, None) is False

    # User overrides still apply even when shipped I/O is suppressed.
    cz_user = customizes_store.load_customizes({"xiaomi.demo.v1": {"unreadable_properties": True}}, allow_io=False)
    assert cz_user.model_options("xiaomi.demo.v1").get("unreadable_properties") is True


@pytest.mark.asyncio
async def test_runtime_async_stop_awaits_supervisor_async_stop() -> None:
    """UniHomeRuntime.async_stop() must await supervisor.async_stop() to drain ReadScheduler workers."""
    from custom_components.unihome.runtime import UniHomeRuntime

    rt = object.__new__(UniHomeRuntime)
    rt._stopped = False
    rt._stop_done = False
    rt._stop_lock = asyncio.Lock()
    rt._stop_task = None
    rt._STOP_TIMEOUT_S = 1.0
    rt.hass = None
    rt.entry = None
    rt.account = None
    rt.stack = SimpleNamespace(stop=lambda: None, router=None)
    rt.hub = SimpleNamespace(specs=None)
    rt.manager = None
    rt.light_groups = None
    rt.notices = None
    rt._esphome = None
    rt._esphome_bridge = None
    rt._mesh_mgr_detach = None
    rt._router_ble = None
    rt._router_wan = None
    rt._smartcore = None
    rt._video = None
    rt._sgcc = None
    rt.sgcc_bridge = None
    rt._tasks = set()
    rt._unsubs = []
    rt._panel_subs = []
    rt._listeners = {}
    rt._poll_task = None
    rt._poll_backoff = {}
    rt._dirty = set()
    rt._flush_handle = None
    rt._sample_handle = None
    rt._post_trim_handle = None
    rt._auto_trim_handle = None
    rt._cloud_room_sync_handle = None
    rt._deferred_add_task = None
    rt.logs = SimpleNamespace(listeners=[])

    events: list[str] = []

    class _FakeSupervisor:
        def __init__(self) -> None:
            self.issues = SimpleNamespace(clear_all=lambda: events.append("clear_all"))
            self.reads = SimpleNamespace(async_stop=self._reads_async_stop)

        def stop(self) -> None:
            events.append("stop")

        async def _reads_async_stop(self, timeout: float = 2.0) -> None:
            events.append("reads_async_stop_start")
            await asyncio.sleep(0)
            events.append("reads_async_stop_done")

    rt.supervisor = _FakeSupervisor()
    await rt.async_stop()

    assert events.count("stop") == 1
    assert "reads_async_stop_start" in events
    assert "reads_async_stop_done" in events


def test_trim_all_caches_preserves_shipped_miio2miot_data(monkeypatch: pytest.MonkeyPatch) -> None:
    """_trim_all_caches() must keep shipped miio2miot data warm so event-loop lookups never re-open files."""
    from custom_components.unihome.runtime import _trim_all_caches
    from unihome.core.customizes import miio2miot

    monkeypatch.setattr(miio2miot, "_use_rodata", lambda: False)
    miio2miot._data()
    assert miio2miot._data_cached.cache_info().currsize == 1

    _trim_all_caches(None)
    assert miio2miot._data_cached.cache_info().currsize == 1


@pytest.mark.asyncio
async def test_haier_hot_update_key_wakes_disconnected_backoff_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """hot_update_key() must wake a disconnected HaierUssSession sleeping in LocalKeyRotatedError backoff."""
    from unihome.core.bus import EventBus
    from unihome.platforms.haier.transport import HaierLanConfig, HaierLanTransport
    from unihome.platforms.haier.uss import HaierUssSession, LocalKeyRotatedError

    attempts = 0
    first_done = asyncio.Event()
    second_attempt = asyncio.Event()

    async def _fake_open_connection(_host: str, _port: int) -> tuple[object, object]:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            first_done.set()
            raise LocalKeyRotatedError(5211, 5205)
        second_attempt.set()
        await asyncio.sleep(60.0)
        raise AssertionError("unreachable")

    monkeypatch.setattr(asyncio, "open_connection", _fake_open_connection)

    bus = EventBus()
    tr = HaierLanTransport(
        bus,
        [HaierLanConfig(host="192.168.1.50", mac="001122334455", key="00" * 16, localkey_version=5205)],
    )
    did = "haier:001122334455"
    dev = tr._devs[did]
    sess = HaierUssSession("192.168.1.50", "001122334455", "00" * 16, expected_version=5205)
    dev.session = sess
    sess.start()
    try:
        await asyncio.wait_for(first_done.wait(), timeout=1.0)
        await asyncio.sleep(0.02)
        assert attempts == 1
        assert sess.connected is False

        # Pushing the rotated key while disconnected must wake the supervisor immediately.
        assert tr.hot_update_key("001122334455", "11" * 16, 5211) is True
        await asyncio.wait_for(second_attempt.wait(), timeout=1.0)
        assert attempts == 2
        assert sess.local_key == "11" * 16
        assert sess.expected_version == 5211
    finally:
        await sess.stop()

