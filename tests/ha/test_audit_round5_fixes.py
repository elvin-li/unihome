"""Regression tests for Round 5 deep audit fixes (offline, non-socket)."""

from __future__ import annotations

import asyncio
from collections import deque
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
async def test_omni_bridge_spawn_bg_and_async_stop_retrieve_exceptions() -> None:
    from custom_components.unihome.bridges.omni_bridge import SmartCoreOmniManager

    loop = asyncio.get_running_loop()
    captured = _install_loop_exc_capture(loop)

    bridge = SmartCoreOmniManager.__new__(SmartCoreOmniManager)
    bridge._stopped = False
    bridge._started = True
    bridge._switchboard = None
    bridge._ha_started_unsub = None
    bridge._ha_unsub = None
    bridge._er_unsub = None
    bridge._bus_unsubs = []
    bridge._wakeup_fd = None
    bridge._bg_tasks = set()
    bridge._hap = None
    bridge._matter = None
    bridge._gemini = None
    bridge._mdns = None
    bridge._state_engine = None
    bridge._entity_meta = {}
    bridge._did_to_eids = {}
    bridge._last_pushed = {}
    bridge.hass = SimpleNamespace(loop=loop)

    async def _boom() -> None:
        raise RuntimeError("bg boom")

    assert bridge._spawn_bg(_boom()) is True
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert not bridge._bg_tasks

    async def _drain_boom() -> None:
        raise RuntimeError("drain boom")

    failed_drain = asyncio.create_task(_drain_boom())
    await asyncio.sleep(0)
    assert failed_drain.done() and not failed_drain.cancelled()
    bridge._drain_task = failed_drain

    await bridge.async_stop()
    del failed_drain
    gc.collect()
    await asyncio.sleep(0)
    assert not captured


@pytest.mark.asyncio
async def test_omni_bridge_fallback_guards_non_finite_and_clamps_rgb() -> None:
    from custom_components.unihome.bridges.omni_bridge import SmartCoreOmniManager

    recorded: list[tuple[str, dict[tuple[int, int], Any]]] = []

    async def _fake_set_props(did: str, out: dict[tuple[int, int], Any]) -> None:
        recorded.append((did, dict(out)))

    bridge = SmartCoreOmniManager.__new__(SmartCoreOmniManager)
    bridge.rt = SimpleNamespace(async_set=_fake_set_props)
    bridge.hass = SimpleNamespace()

    prop = lambda s, p: SimpleNamespace(siid=s, piid=p)  # noqa: E731
    light_desc = SimpleNamespace(
        props={
            "on": prop(2, 1),
            "brightness": prop(2, 2),
            "color_temp": prop(2, 3),
            "color": prop(2, 4),
        },
        options={"brightness_range": (1, 100), "color_temp_kelvin": (2700, 6500)},
    )
    fan_desc = SimpleNamespace(
        props={"on": prop(3, 1), "percentage": prop(3, 2)},
        options={},
    )
    bridge._bridge_only_desc_map = {
        "light.test_bo": ("did_light", light_desc),
        "fan.test_bo": ("did_fan", fan_desc),
    }

    sb = SimpleNamespace(complete_command=lambda *a, **k: None)

    # Non-finite / bool inputs must not raise ValueError/OverflowError
    await bridge._execute_bridge_only_fallback(
        "light.test_bo",
        "did_light",
        "light",
        "turn_on",
        {
            "brightness": float("nan"),
            "brightness_pct": float("inf"),
            "color_temp": True,
            "rgb_color": (float("nan"), 10, 20),
        },
        sb,
        1,
    )
    assert recorded[-1][0] == "did_light"
    assert recorded[-1][1] == {(2, 1): True}

    # Out-of-range finite RGB clamps to 0..255 cleanly
    await bridge._execute_bridge_only_fallback(
        "light.test_bo",
        "did_light",
        "light",
        "turn_on",
        {"rgb_color": (300.4, -10.0, 128.2)},
        sb,
        2,
    )
    assert recorded[-1][1][(2, 4)] == (255 << 16) | (0 << 8) | 128

    # Fan set_percentage with NaN / inf must not crash
    await bridge._execute_bridge_only_fallback(
        "fan.test_bo",
        "did_fan",
        "fan",
        "set_percentage",
        {"percentage": float("nan")},
        sb,
        3,
    )
    assert recorded[-1] == ("did_fan", {(3, 1): True})


@pytest.mark.asyncio
async def test_mqtt_native_awaitable_handles_ack_errors_without_unretrieved_exc() -> None:
    from unihome.net.mqtt import MqttError, MqttSession, Publish

    loop = asyncio.get_running_loop()
    captured = _install_loop_exc_capture(loop)

    sess = MqttSession.__new__(MqttSession)
    sess.name = "test"
    sess._closed = False
    sess._native_rx_q = deque()
    sess._native_rx_task = None

    ack_calls = 0

    async def _fail_ack(_msg: Publish) -> None:
        nonlocal ack_calls
        ack_calls += 1
        sess._closed = True
        raise MqttError("connection lost during ack")

    sess._ack_inbound = _fail_ack  # type: ignore[method-assign]
    sess._pump_native_rx_q = lambda: None  # type: ignore[method-assign]

    async def _ok_handler() -> None:
        return None

    msg = Publish(topic="t", payload=b"p", qos=1, retain=False, dup=False, packet_id=1)
    sess._start_native_awaitable(_ok_handler(), ack_msg=msg)
    task = sess._native_rx_task
    assert task is not None
    await task
    del task
    gc.collect()
    await asyncio.sleep(0)
    assert ack_calls == 1
    assert sess._native_rx_task is None
    assert not captured

    # Also test queued frame ack failure path
    sess._closed = False
    sess._native_rx_q = deque([("frame",)])

    async def _fail_second_ack(_msg: Publish) -> None:
        nonlocal ack_calls
        ack_calls += 1
        sess._closed = True
        raise OSError("broken pipe")

    sess._ack_inbound = _fail_second_ack  # type: ignore[method-assign]
    sess._process_native_frame_sync = lambda *_a: (_ok_handler(), msg)  # type: ignore[method-assign]

    sess._start_native_awaitable(_ok_handler(), ack_msg=None)
    task2 = sess._native_rx_task
    assert task2 is not None
    await task2
    del task2
    gc.collect()
    await asyncio.sleep(0)
    assert ack_calls == 2
    assert sess._native_rx_task is None
    assert not captured


@pytest.mark.asyncio
async def test_runtime_spawn_and_gc_trim_retrieve_exceptions() -> None:
    from custom_components.unihome.runtime import UniHomeRuntime

    loop = asyncio.get_running_loop()
    captured = _install_loop_exc_capture(loop)

    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt._stopped = False
    rt._tasks = set()
    rt.entry = None
    rt.hass = SimpleNamespace(
        async_create_task=lambda coro: asyncio.create_task(coro),
        async_add_executor_job=lambda _fn: _make_failed_future(loop, RuntimeError("gc trim fail")),
    )

    async def _boom() -> None:
        raise RuntimeError("spawn fail")

    t = rt._spawn(_boom())
    assert t is not None
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert t not in rt._tasks

    rt._spawn_gc_trim()
    await asyncio.sleep(0)
    assert not rt._tasks

    del t
    gc.collect()
    await asyncio.sleep(0)
    assert not captured


def _make_failed_future(loop: asyncio.AbstractEventLoop, exc: BaseException) -> asyncio.Future[Any]:
    fut: asyncio.Future[Any] = loop.create_future()
    fut.set_exception(exc)
    return fut


@pytest.mark.asyncio
async def test_supervisor_read_scheduler_notify_guard_and_worker_exception_retrieval() -> None:
    from custom_components.unihome.core.supervisor import ReadScheduler

    loop = asyncio.get_running_loop()
    captured = _install_loop_exc_capture(loop)

    refreshed: list[str] = []

    async def _refresh(did: str) -> None:
        refreshed.append(did)

    def _boom_notify(_did: str, _kind: str, _val: Any) -> None:
        raise RuntimeError("notify boom")

    rt = SimpleNamespace(
        hub=SimpleNamespace(refresh=_refresh),
        _notify=_boom_notify,
        excluded=(),
        _spawn=lambda coro: asyncio.create_task(coro),
    )
    sched = ReadScheduler(rt)

    # _read should catch _notify exceptions so _worker_loop continues to next device
    sched._urgent_q.extend(["d1", "d2"])
    await sched._worker_loop()
    assert refreshed == ["d1", "d2"]

    # _on_worker_done / _on_cancelling_worker_done retrieve task exceptions cleanly
    async def _worker_fail() -> None:
        raise RuntimeError("worker fail")

    t1 = asyncio.create_task(_worker_fail())
    sched._workers.add(t1)
    t1.add_done_callback(sched._on_worker_done)

    t2 = asyncio.create_task(_worker_fail())
    sched._cancelling_workers.add(t2)
    t2.add_done_callback(sched._on_cancelling_worker_done)

    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert not sched._workers
    assert not sched._cancelling_workers
    del t1, t2
    gc.collect()
    await asyncio.sleep(0)
    assert not captured


@pytest.mark.asyncio
async def test_video_archive_spawn_retrieves_task_exception() -> None:
    from custom_components.unihome.video.archive import VideoClipArchive

    loop = asyncio.get_running_loop()
    captured = _install_loop_exc_capture(loop)

    arch = VideoClipArchive.__new__(VideoClipArchive)
    arch._tasks = set()

    async def _boom() -> None:
        raise RuntimeError("archive fail")

    t = arch._spawn(_boom(), name="test_archive_boom")
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert t not in arch._tasks
    del t
    gc.collect()
    await asyncio.sleep(0)
    assert not captured


@pytest.mark.asyncio
async def test_esphome_manager_reaper_survives_sweep_error_and_async_close_retrieves_exc() -> None:
    from unihome.platforms.esphome.manager import EspHomeManager

    loop = asyncio.get_running_loop()
    captured = _install_loop_exc_capture(loop)

    mgr = EspHomeManager.__new__(EspHomeManager)
    mgr._persistent = False
    mgr._persistent_started = False
    mgr._idle_ttl_s = 0.01
    mgr._nodes = {"n1": SimpleNamespace(connected=True, reconnect_logic=None, client=None)}
    mgr._bg_tasks = set()
    mgr._reaper_task = None

    sweep_count = 0

    async def _flaky_sweep() -> list[str]:
        nonlocal sweep_count
        sweep_count += 1
        if sweep_count == 1:
            raise RuntimeError("transient sweep error")
        mgr._nodes["n1"].connected = False
        return ["n1"]

    mgr.sweep_idle = _flaky_sweep  # type: ignore[method-assign]

    reaper = asyncio.create_task(mgr._reaper_loop())
    mgr._reaper_task = reaper
    await asyncio.wait_for(reaper, timeout=1.0)
    assert sweep_count == 2
    assert mgr._reaper_task is None

    # async_close retrieves exception from an already-failed _reaper_task
    async def _dead_reaper() -> None:
        raise RuntimeError("dead reaper")

    failed = asyncio.create_task(_dead_reaper())
    await asyncio.sleep(0)
    assert failed.done() and not failed.cancelled()
    mgr._reaper_task = failed

    await mgr.async_close()
    assert mgr._reaper_task is None
    del failed
    gc.collect()
    await asyncio.sleep(0)
    assert not captured
