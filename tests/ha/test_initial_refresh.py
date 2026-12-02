"""Tests for UniHomeRuntime initial_refresh retry after startup/race failures."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from custom_components.unihome.runtime import UniHomeRuntime


@pytest.mark.asyncio
async def test_initial_refresh_retries_after_failure_until_code_zero():
    loop = asyncio.get_running_loop()
    tasks: list[asyncio.Task] = []
    calls = 0

    async def _refresh(did: str):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("stack not started yet")
        if calls == 2:
            return [SimpleNamespace(code=-4001)]
        return [SimpleNamespace(code=0)]

    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt.hass = SimpleNamespace(
        loop=loop,
        async_create_task=lambda coro: tasks.append(loop.create_task(coro)) or tasks[-1],
    )
    rt.hub = SimpleNamespace(
        devices={"d1": SimpleNamespace(did="d1")},
        device=lambda did: SimpleNamespace(did=did) if did == "d1" else None,
        spec_for=lambda did: object() if did == "d1" else None,
        refresh=_refresh,
    )
    rt.manager = SimpleNamespace(async_add_device=lambda did: _coro(1), descs={})
    rt.supervisor = SimpleNamespace(reads=SimpleNamespace(mark_read=lambda did: None))
    rt.excluded = set()
    rt.pending_pins = {}
    rt._refreshed = set()
    rt._refreshing = set()
    rt._refresh_failed_at = {}
    rt._init_sem = asyncio.Semaphore(4)
    rt._tasks = set()
    rt._judge = lambda did: False
    rt.async_register_device = lambda info: None
    rt._notify = lambda did, kind, payload: None
    rt._schedule_memory_trim = lambda: None

    # 1st attempt raises before stack starts -> must NOT lock out _refreshed
    await rt.async_add_device("d1")
    await asyncio.gather(*tasks)
    tasks.clear()
    assert calls == 1
    assert "d1" not in rt._refreshed

    # 2nd attempt via async_add_all(force_retry=True) returns only -4001 -> still eligible
    await rt.async_add_all()
    await asyncio.gather(*tasks)
    tasks.clear()
    assert calls == 2
    assert "d1" not in rt._refreshed

    # 3rd attempt when path comes online via _on_avail(("d1", True, ...)) succeeds with code=0
    rt._on_avail(("d1", True, "central_mips"))
    await asyncio.gather(*tasks)
    tasks.clear()
    assert calls == 3
    assert "d1" in rt._refreshed


async def _coro(v):
    return v
