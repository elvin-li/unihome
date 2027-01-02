"""Regression tests for Round 6 deep audit fixes (offline, non-socket)."""

from __future__ import annotations

import asyncio
import gc
from types import SimpleNamespace
from typing import Any

import pytest


def _install_loop_exc_capture(loop: asyncio.AbstractEventLoop) -> list[dict[str, Any]]:
    captured: list[dict[str, Any]] = []
    prev = loop.get_exception_handler()

    def _handler(_loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
        captured.append(context)
        if prev is not None:
            prev(_loop, context)

    loop.set_exception_handler(_handler)
    return captured


@pytest.mark.asyncio
async def test_ai_manager_and_rules_retrieve_bg_task_exceptions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from custom_components.unihome.ai.control import AiManager
    from unihome.ai.rules import RuleEngine

    loop = asyncio.get_running_loop()
    captured = _install_loop_exc_capture(loop)

    ctrl = AiManager.__new__(AiManager)
    ctrl._stopped = False
    ctrl._tasks = set()
    ctrl.hass = SimpleNamespace(loop=loop, async_create_task=lambda c: loop.create_task(c))

    async def _boom() -> None:
        raise RuntimeError("ai boom")

    ctrl._spawn(_boom())
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert not ctrl._tasks

    eng = RuleEngine.__new__(RuleEngine)
    eng._spawn = None
    eng._tasks = set()

    async def _fire_boom(_self: Any, _rid: str, _why: str) -> None:
        raise RuntimeError("rule boom")

    monkeypatch.setattr(RuleEngine, "fire", _fire_boom)
    eng._start("r1", "test")
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert not eng._tasks

    gc.collect()
    await asyncio.sleep(0)
    assert not captured


@pytest.mark.asyncio
async def test_device_notices_and_config_flow_retrieve_task_exceptions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from custom_components.unihome.config_flow import _CLEANUP_TASKS, _on_cleanup_task_done
    from custom_components.unihome.core.device_notices import DeviceNotices

    loop = asyncio.get_running_loop()
    captured = _install_loop_exc_capture(loop)

    notices = DeviceNotices.__new__(DeviceNotices)
    notices._handle = None
    notices._stopped = False
    notices._flush_task = None
    notices.rt = SimpleNamespace(_tasks=set())
    notices.hass = SimpleNamespace(async_create_task=lambda c: loop.create_task(c))

    async def _flush_boom(_self: Any) -> None:
        raise RuntimeError("flush boom")

    monkeypatch.setattr(DeviceNotices, "_flush", _flush_boom)
    notices._fire_flush()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert notices._flush_task is None
    assert not notices.rt._tasks

    async def _cleanup_boom() -> None:
        raise RuntimeError("cleanup boom")

    t = loop.create_task(_cleanup_boom())
    _CLEANUP_TASKS.add(t)
    t.add_done_callback(_on_cleanup_task_done)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert t not in _CLEANUP_TASKS
    del t
    gc.collect()
    await asyncio.sleep(0)
    assert not captured


@pytest.mark.asyncio
async def test_image_and_vacuum_map_tasks_retrieve_exceptions() -> None:
    from custom_components.unihome.image import UniHomeVacuumMapImage
    from custom_components.unihome.vacuum import UniHomeVacuum

    loop = asyncio.get_running_loop()
    captured = _install_loop_exc_capture(loop)

    img = UniHomeVacuumMapImage.__new__(UniHomeVacuumMapImage)
    img.did = "did_img"
    img._map_source = object()
    img._fetch_task = None
    img.hass = SimpleNamespace(
        async_create_background_task=lambda c, _name=None: loop.create_task(c)
    )

    async def _fetch_boom() -> None:
        raise RuntimeError("map fetch boom")

    img._async_fetch = _fetch_boom  # type: ignore[method-assign]
    img._schedule_fetch()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert img._fetch_task is None

    vac = UniHomeVacuum.__new__(UniHomeVacuum)
    vac.did = "did_vac"
    vac._map_epoch = 1
    vac._map_auto_epoch = 1
    vac._map_auto_waiter = None
    vac._map_tick_task = None
    vac.hass = SimpleNamespace(
        async_create_background_task=lambda c, _name=None: loop.create_task(c)
    )

    async def _tick_boom(_token: tuple[int, int]) -> None:
        raise RuntimeError("map tick boom")

    vac._async_vacuum_map_tick = _tick_boom  # type: ignore[method-assign]
    vac._vacuum_map_tick()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert vac._map_tick_task is None

    gc.collect()
    await asyncio.sleep(0)
    assert not captured


@pytest.mark.asyncio
async def test_hue_and_haier_uss_teardown_retrieve_failed_task_exceptions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unihome.platforms.haier.uss import HaierUssSession
    from unihome.platforms.hue.client import HueBridgeClient

    loop = asyncio.get_running_loop()
    captured = _install_loop_exc_capture(loop)

    async def _fail(msg: str) -> None:
        raise RuntimeError(msg)

    hue = HueBridgeClient.__new__(HueBridgeClient)
    hue._sse_stop = False
    failed_sse = loop.create_task(_fail("sse boom"))
    await asyncio.sleep(0)
    assert failed_sse.done() and not failed_sse.cancelled()
    hue._sse_task = failed_sse
    await hue.stop_eventstream()
    assert hue._sse_task is None

    uss = HaierUssSession.__new__(HaierUssSession)
    uss._stopped = False
    uss._wake_ev = asyncio.Event()
    uss._ready_ev = asyncio.Event()
    uss._connected = False
    uss._last_error = None
    uss._cmd_fut = None
    uss._hb_fut = None

    monkeypatch.setattr(HaierUssSession, "_notify_biz_waiters", lambda _s: None)
    monkeypatch.setattr(HaierUssSession, "_emit_state", lambda _s, *_a, **_k: None)

    async def _noop_close(_self: Any) -> None:
        return None

    monkeypatch.setattr(HaierUssSession, "_close_writer", _noop_close)
    failed_ka = loop.create_task(_fail("ka boom"))
    failed_sup = loop.create_task(_fail("sup boom"))
    await asyncio.sleep(0)
    uss._ka_task = failed_ka
    uss._task = failed_sup
    await uss.stop()
    assert uss._ka_task is None
    assert uss._task is None

    del failed_sse, failed_ka, failed_sup
    gc.collect()
    await asyncio.sleep(0)
    assert not captured
