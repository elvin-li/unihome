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

        def stop(self) -> None:
            events.append("stop")

        async def async_stop(self, timeout: float = 2.0) -> None:
            events.append("async_stop_start")
            await asyncio.sleep(0)
            events.append("async_stop_done")

    rt.supervisor = _FakeSupervisor()
    await rt.async_stop()

    assert "stop" in events
    assert "async_stop_start" in events
    assert "async_stop_done" in events
