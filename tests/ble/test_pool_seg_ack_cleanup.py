"""Regression tests for EspHomeProxyPool._inflight_seg_acks cleanup on failed spawn or early cancel."""
from __future__ import annotations

import asyncio
from collections import deque
from typing import Any

import pytest

from unihome.transports.esphome_mesh.pool import EspHomeProxyPool


class _StubAdapter:
    def add_mesh_listener(self, cb: Any) -> Any:
        return lambda: None

    def add_adv_listener(self, cb: Any, **kwargs: Any) -> Any:
        return lambda: None


class _StubDecoder:
    def __init__(self, pdus: list[bytes]) -> None:
        self._pending_seg_acks: deque[bytes] = deque(pdus)

    def has_pending_segment_acks(self) -> bool:
        return bool(self._pending_seg_acks)

    def pop_pending_segment_acks(self) -> list[bytes]:
        out = list(self._pending_seg_acks)
        self._pending_seg_acks.clear()
        return out

    def requeue_pending_segment_acks(self, ack_pdus: list[bytes]) -> None:
        for pdu in reversed(ack_pdus):
            self._pending_seg_acks.appendleft(pdu)


def test_seg_ack_requeued_and_unmarked_when_spawn_has_no_loop() -> None:
    pool = EspHomeProxyPool(_StubAdapter(), None, decoder=_StubDecoder([b"\xaa\xbb\xcc"]))  # type: ignore[arg-type]
    pool._clients["p1"] = type("C", (), {"connected": True, "supports_adv_tx": True})()

    pool._schedule_pending_segment_acks()

    assert pool._inflight_seg_acks == set()
    assert list(pool.decoder._pending_seg_acks) == [b"\xaa\xbb\xcc"]


@pytest.mark.asyncio
async def test_seg_ack_unmarked_when_task_cancelled_before_start() -> None:
    pool = EspHomeProxyPool(_StubAdapter(), None, decoder=_StubDecoder([b"\x11\x22\x33"]))  # type: ignore[arg-type]
    pool._clients["p1"] = type("C", (), {"connected": True, "supports_adv_tx": True})()

    pool._schedule_pending_segment_acks()
    assert b"\x11\x22\x33" in pool._inflight_seg_acks
    assert len(pool._bg_tasks) == 1
    task = next(iter(pool._bg_tasks))
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert pool._inflight_seg_acks == set()


@pytest.mark.asyncio
async def test_pool_stop_clears_inflight_seg_acks() -> None:
    pool = EspHomeProxyPool(_StubAdapter(), None, decoder=_StubDecoder([b"\x44\x55\x66"]))  # type: ignore[arg-type]
    pool._inflight_seg_acks.add(b"\x44\x55\x66")

    await pool.stop()

    assert pool._inflight_seg_acks == set()
