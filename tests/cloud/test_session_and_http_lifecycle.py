"""Pure unit tests for cloud session close and CloudHttpTransport start/stop races."""
from __future__ import annotations

import asyncio
from typing import Any

import pytest

from unihome.core.bus import EventBus
from unihome.transports.base import TransportError
from unihome.transports.cloud.http_transport import CloudHttpTransport
from unihome.transports.cloud.oauth import _SessionOwner


class _FakeSession:
    def __init__(self, release: asyncio.Event, *, fail: BaseException | None = None) -> None:
        self._release = release
        self._fail = fail
        self.closed = False
        self.close_calls = 0

    async def close(self) -> None:
        self.close_calls += 1
        await self._release.wait()
        self.closed = True
        if self._fail is not None:
            raise self._fail


@pytest.mark.asyncio
async def test_session_owner_closes_second_session_while_first_close_pending() -> None:
    owner = _SessionOwner(None)
    rel1 = asyncio.Event()
    rel2 = asyncio.Event()
    sess1 = _FakeSession(rel1)
    sess2 = _FakeSession(rel2)
    owner._session = sess1  # type: ignore[assignment]

    first_close = asyncio.create_task(owner.close_session())
    await asyncio.sleep(0)
    first_close.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first_close

    # New session opened before first close finishes must still be closed.
    owner._session = sess2  # type: ignore[assignment]
    second_close = asyncio.create_task(owner.close_session())
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert sess1.close_calls == 1
    assert sess2.close_calls == 1

    rel2.set()
    await asyncio.sleep(0)
    assert not second_close.done()  # waits for both sessions to finish closing

    rel1.set()
    await second_close
    assert sess1.closed is True
    assert sess2.closed is True
    assert owner._close_task is None


@pytest.mark.asyncio
async def test_session_owner_clears_close_task_and_consumes_error_after_cancel() -> None:
    loop = asyncio.get_running_loop()
    unhandled: list[dict[str, Any]] = []
    prev_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, ctx: unhandled.append(ctx))
    try:
        owner = _SessionOwner(None)
        rel = asyncio.Event()
        sess = _FakeSession(rel, fail=RuntimeError("close boom"))
        owner._session = sess  # type: ignore[assignment]

        caller = asyncio.create_task(owner.close_session())
        await asyncio.sleep(0)
        caller.cancel()
        with pytest.raises(asyncio.CancelledError):
            await caller

        rel.set()
        # Let background close task finish and fire done callback.
        await asyncio.sleep(0)
        await asyncio.sleep(0)

        assert owner._close_task is None
        assert unhandled == []
    finally:
        loop.set_exception_handler(prev_handler)


class _SlowOpenApi:
    def __init__(self, open_release: asyncio.Event) -> None:
        self._open_release = open_release
        self.list_calls = 0
        self.closed = False

    async def open(self) -> None:
        await self._open_release.wait()

    async def close(self) -> None:
        self.closed = True

    async def device_list(self) -> list[Any]:
        self.list_calls += 1
        return []


@pytest.mark.asyncio
async def test_cloud_http_start_aborts_if_stopped_during_open() -> None:
    rel = asyncio.Event()
    api = _SlowOpenApi(rel)
    tr = CloudHttpTransport(EventBus(), api, list_on_start=True, refresh_interval_s=1.0)  # type: ignore[arg-type]

    start_task = asyncio.create_task(tr.start())
    await asyncio.sleep(0)
    await tr.stop()
    rel.set()
    await start_task

    assert api.closed is True
    assert api.list_calls == 0
    assert tr._retry_task is None
    assert tr._refresh_task is None


class _SlowListApi:
    def __init__(self, list_release: asyncio.Event, *, fail: bool = False) -> None:
        self._list_release = list_release
        self._fail = fail
        self.closed = False

    async def open(self) -> None:
        return None

    async def close(self) -> None:
        self.closed = True

    async def device_list(self) -> list[Any]:
        await self._list_release.wait()
        if self._fail:
            raise TransportError("transient")
        return []


@pytest.mark.asyncio
@pytest.mark.parametrize("fail_list", [False, True])
async def test_cloud_http_start_does_not_spawn_tasks_if_stopped_during_list(fail_list: bool) -> None:
    rel = asyncio.Event()
    api = _SlowListApi(rel, fail=fail_list)
    tr = CloudHttpTransport(EventBus(), api, list_on_start=True, retry_delay_s=0.05, refresh_interval_s=1.0)  # type: ignore[arg-type]

    start_task = asyncio.create_task(tr.start())
    await asyncio.sleep(0)
    await tr.stop()
    rel.set()
    await start_task

    assert api.closed is True
    assert tr._retry_task is None
    assert tr._refresh_task is None
