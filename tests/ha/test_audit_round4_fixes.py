"""Offline non-socket regression tests for Round 4 audit fixes."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest


def _install_loop_exc_recorder(loop: asyncio.AbstractEventLoop) -> tuple[list[dict[str, Any]], Any]:
    recorded: list[dict[str, Any]] = []
    prev = loop.get_exception_handler()

    def _handler(_loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
        recorded.append(context)

    loop.set_exception_handler(_handler)
    return recorded, prev


@pytest.mark.asyncio
async def test_go2rtc_idle_task_tracked_and_cancelled_on_stop() -> None:
    from custom_components.unihome.video.go2rtc import Go2RtcSupervisor

    loop = asyncio.get_running_loop()
    recorded, prev_handler = _install_loop_exc_recorder(loop)
    try:
        sup = Go2RtcSupervisor(hass=None, idle_ttl_s=15.0)
        sup._proc = SimpleNamespace(returncode=None, terminate=lambda: None, kill=lambda: None)

        started = asyncio.Event()
        gate = asyncio.Event()

        async def _slow_idle_cleanup() -> None:
            started.set()
            await gate.wait()

        sup._idle_cleanup = _slow_idle_cleanup  # type: ignore[method-assign]
        sup.idle_ttl_s = 0.01
        sup._schedule_idle_timer()
        await asyncio.wait_for(started.wait(), timeout=1.0)

        idle_task = sup._idle_task
        assert idle_task is not None
        assert not idle_task.done()

        # Re-firing while idle task is still running must not spawn a duplicate task.
        sup._schedule_idle_timer()
        await asyncio.sleep(0.03)
        assert sup._idle_task is idle_task

        await sup._cleanup_process(remove_dir=False, reset_refs=True, unlink_cfg=False)
        await asyncio.sleep(0)
        assert idle_task.cancelled()
        assert sup._idle_task is None

        # Failing idle task exception must be retrieved by done callback (no loop error).
        sup._proc = SimpleNamespace(returncode=None)

        async def _failing_idle_cleanup() -> None:
            raise RuntimeError("boom idle")

        sup._idle_cleanup = _failing_idle_cleanup  # type: ignore[method-assign]
        sup._schedule_idle_timer()
        await asyncio.sleep(0.04)
        assert sup._idle_task is None
        assert recorded == []
    finally:
        loop.set_exception_handler(prev_handler)


@pytest.mark.asyncio
async def test_go2rtc_webrtc_teardown_task_retrieves_exception() -> None:
    from custom_components.unihome.video.go2rtc import (
        Go2RtcSupervisor,
        UniHomeWebRTCProvider,
        _ActiveSession,
    )

    loop = asyncio.get_running_loop()
    recorded, prev_handler = _install_loop_exc_recorder(loop)
    try:
        sup = Go2RtcSupervisor(hass=None)
        sup.acquire_stream_ref()

        async def _resolve(_cam: Any) -> list[str]:
            return []

        async def _failing_on_close(_cam: Any) -> None:
            raise RuntimeError("teardown boom")

        hass = SimpleNamespace(async_create_task=asyncio.create_task)
        provider = UniHomeWebRTCProvider(
            hass,  # type: ignore[arg-type]
            sup,
            resolve_stream=_resolve,
            on_close=_failing_on_close,
        )

        class _FakeWs:
            async def close(self) -> None:
                return None

        sess = _ActiveSession(
            session_id="s1",
            stream_id="cam_1",
            camera=SimpleNamespace(entity_id="camera.test"),
            ws_client=_FakeWs(),
        )
        provider._sessions["s1"] = sess
        provider.async_close_session("s1")
        assert len(provider._teardown_tasks) == 1
        task = next(iter(provider._teardown_tasks))
        await asyncio.sleep(0.05)
        assert task.done()
        assert not provider._teardown_tasks
        assert sup.active_count == 0
        # Force GC to ensure any unretrieved exception would be reported.
        del task
        import gc

        gc.collect()
        await asyncio.sleep(0)
        assert recorded == []
    finally:
        loop.set_exception_handler(prev_handler)


@pytest.mark.asyncio
async def test_vacuum_map_source_retrieves_task_exception_and_clamps_retry_after() -> None:
    from custom_components.unihome.core.vacuum_map import (
        _MAX_RETRY_AFTER_S,
        VacuumMapError,
        VacuumMapSource,
    )

    loop = asyncio.get_running_loop()
    recorded, prev_handler = _install_loop_exc_recorder(loop)
    try:
        now = 1000.0
        src = VacuumMapSource(hass=None, clock=lambda: now)

        # 1. Huge Retry-After must be clamped to _MAX_RETRY_AFTER_S.
        async def _fail_huge(_api: Any, _obj: str) -> dict[str, Any]:
            raise VacuumMapError("rate limited", retry_after=999_999.0)

        src.client.async_fetch = _fail_huge  # type: ignore[method-assign]
        res = await src.fetch(object(), "obj1", retry_interval=5.0)
        assert res is None
        assert src.rate_limit_until == pytest.approx(now + _MAX_RETRY_AFTER_S)

        # 2. Negative Retry-After clamped to 0.0, NaN/Inf ignored.
        src.rate_limit_until = 0.0

        async def _fail_nan(_api: Any, _obj: str) -> dict[str, Any]:
            raise VacuumMapError("rate limited", retry_after=float("nan"))

        src.client.async_fetch = _fail_nan  # type: ignore[method-assign]
        await src.fetch(object(), "obj1", retry_interval=5.0)
        assert src.rate_limit_until == 0.0

        async def _fail_neg(_api: Any, _obj: str) -> dict[str, Any]:
            raise VacuumMapError("rate limited", retry_after=-10.0)

        src.client.async_fetch = _fail_neg  # type: ignore[method-assign]
        await src.fetch(object(), "obj1", retry_interval=5.0)
        assert src.rate_limit_until == pytest.approx(now)

        # 3. release() retrieves unexpected task exception without loop error.
        async def _boom() -> None:
            raise RuntimeError("unexpected fetch crash")

        task = asyncio.create_task(_boom())
        src.task = task
        task.add_done_callback(src.release)
        await asyncio.sleep(0.02)
        assert src.task is None
        del task
        import gc

        gc.collect()
        await asyncio.sleep(0)
        assert recorded == []
    finally:
        loop.set_exception_handler(prev_handler)


def test_device_notices_survives_broken_ecosystem_can_reach() -> None:
    from custom_components.unihome.core.device_notices import DeviceNotices

    class _BrokenEcoTransport:
        kind = "miio_lan"
        health = SimpleNamespace(instance_id="haier:lan")

        def can_reach(self, _did: str) -> bool:
            raise RuntimeError("transport state corrupt")

    class _HealthyEcoTransport:
        kind = "miio_lan"
        health = SimpleNamespace(instance_id="gree:lan")

        def can_reach(self, did: str) -> bool:
            return did == "gree_kept"

    class _MainMiioTransport:
        kind = "miio_lan"
        health = SimpleNamespace(instance_id="miio:main")

    fake_loop = SimpleNamespace(call_later=lambda _d, _cb: SimpleNamespace(cancel=lambda: None))
    rt = SimpleNamespace(
        hass=SimpleNamespace(loop=fake_loop, bus=None),
        entry=SimpleNamespace(entry_id="e1"),
        hub=None,
        excluded=set(),
        language="zh",
        _judge=lambda _did: False,
        _router_transports=lambda: [
            ("miio_lan", _MainMiioTransport()),
            ("miio_lan", _BrokenEcoTransport()),
            ("miio_lan", _HealthyEcoTransport()),
        ],
    )
    notices = DeviceNotices(rt, clock=lambda: 1000.0)
    notices.loaded = True
    notices._seed_until = None
    notices.known = {
        "miio_kept": {"name": "Kept", "model": "m1", "sources": ["miio_lan"]},
        "gree_kept": {"name": "Gree", "model": "m2", "sources": ["miio_lan"]},
        "miio_gone": {"name": "Gone", "model": "m3", "sources": ["miio_lan"]},
    }

    notices.on_devices(("miio_lan", [SimpleNamespace(did="miio_kept", name="Kept", model="m1")]))
    assert "miio_kept" in notices.known
    assert "gree_kept" in notices.known
    assert "miio_gone" not in notices.known
    assert "miio_gone" in notices.removed


@pytest.mark.asyncio
async def test_xiaomi_video_qr_tasks_retrieve_unhandled_exceptions() -> None:
    from custom_components.unihome.video.xiaomi import XiaomiVideoAuth

    loop = asyncio.get_running_loop()
    recorded, prev_handler = _install_loop_exc_recorder(loop)
    try:
        auth_holder = XiaomiVideoAuth(hass=None, runtime=None, token_store=SimpleNamespace())

        async def _boom_qr_flow(_flow: Any) -> None:
            raise RuntimeError("qr flow crash")

        auth_holder._run_qr_flow = _boom_qr_flow  # type: ignore[method-assign]

        # Test legacy tuple path in async_qr_poll
        fake_auth = SimpleNamespace(close=lambda: asyncio.sleep(0))
        auth_holder._qr_sessions["legacy_1"] = (fake_auth, "lp_tok", loop.time() + 120.0)
        res = await auth_holder.async_qr_poll("legacy_1")
        assert res["ok"] is True
        flow = auth_holder._qr_sessions["legacy_1"]
        assert flow.task is not None
        await asyncio.sleep(0.02)
        assert flow.task.done()

        # Clear reference & GC to verify exception was retrieved.
        auth_holder._qr_sessions.clear()
        del flow
        import gc

        gc.collect()
        await asyncio.sleep(0)
        assert recorded == []
    finally:
        loop.set_exception_handler(prev_handler)


@pytest.mark.asyncio
async def test_light_group_manager_tasks_retrieve_exceptions() -> None:
    from custom_components.unihome.core.light_groups import LightGroupManager

    loop = asyncio.get_running_loop()
    recorded, prev_handler = _install_loop_exc_recorder(loop)
    try:
        hass = SimpleNamespace(
            async_create_task=asyncio.create_task,
            loop=loop,
            data={},
            states=None,
        )
        entry = SimpleNamespace(entry_id="e_lg")
        opts: dict[str, Any] = {"light_groups": {}}
        rt = SimpleNamespace(option=lambda k: opts.get(k), _stopped=False)
        mgr = LightGroupManager(hass, entry, rt)
        mgr._light_adder = lambda _ents: None
        mgr._sync_registries = lambda: None  # type: ignore[method-assign]

        # 1. Entity removal task failing must not leak unretrieved exception.
        class _FakeEnt:
            def __init__(self, hass_obj: Any) -> None:
                self.hass = hass_obj

            def mark_disabled(self) -> None:
                return None

            async def async_remove(self, *, force_remove: bool = False) -> None:
                raise RuntimeError("remove failed")

        mgr._entities["g_old"] = _FakeEnt(hass)  # type: ignore[assignment]
        mgr.sync_entities()
        await asyncio.sleep(0.02)

        # 2. Hidden store sync task failing must not leak unretrieved exception.
        def _broken_get_store(_entry_id: str) -> Any:
            raise RuntimeError("store boom")

        mgr._get_hidden_store = _broken_get_store  # type: ignore[method-assign]
        mgr._schedule_hidden_store_sync(entry_id="e_lg", wanted_hidden={"light.a"}, changed=True)
        await asyncio.sleep(0.02)

        import gc

        gc.collect()
        await asyncio.sleep(0)
        assert recorded == []
    finally:
        loop.set_exception_handler(prev_handler)


def test_esphome_mesh_parse_meta_fields_filters_non_finite_proxy_seeds() -> None:
    from unihome.transports.esphome_mesh.state import _parse_meta_fields

    seeds, _stats, _devs = _parse_meta_fields(
        {
            "proxy_health_seeds": {
                "proxy_a": {
                    "rtt_ms": 42.5,
                    "ema_rssi": float("nan"),
                    "success_rate": float("inf"),
                },
                "proxy_b": {
                    "rtt_ms": float("-inf"),
                    "ema_rssi": -65.0,
                    "success_rate": 0.95,
                },
            }
        }
    )
    assert seeds == {
        "proxy_a": {"rtt_ms": 42.5},
        "proxy_b": {"ema_rssi": -65.0, "success_rate": 0.95},
    }
