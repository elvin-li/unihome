"""Regression tests for Round 7 deep audit fixes (offline, non-socket)."""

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


async def _make_failed_task(loop: asyncio.AbstractEventLoop, msg: str) -> asyncio.Task[Any]:
    async def _boom() -> None:
        raise RuntimeError(msg)

    t = loop.create_task(_boom())
    await asyncio.sleep(0)
    assert t.done() and not t.cancelled()
    return t


@pytest.mark.asyncio
async def test_cloud_and_light_groups_teardown_retrieve_failed_tasks() -> None:
    from custom_components.unihome.core.cloud import CloudAccountManager
    from custom_components.unihome.core.light_groups import LightGroupManager, UniHomeLightGroupEntity

    loop = asyncio.get_running_loop()
    captured = _install_loop_exc_capture(loop)

    store = CloudAccountManager.__new__(CloudAccountManager)
    store._delay_save_armed = True
    t_save = await _make_failed_task(loop, "save boom")
    store._coalesced_save_task = t_save
    store._cancel_pending_save()
    assert store._coalesced_save_task is None

    ent = UniHomeLightGroupEntity.__new__(UniHomeLightGroupEntity)
    ent._sync_handle = None
    t_sync = await _make_failed_task(loop, "sync boom")
    ent._sync_task = t_sync
    ent._cancel_sync_work()
    assert ent._sync_task is None

    mgr = LightGroupManager.__new__(LightGroupManager)
    mgr._unsub_reg = None
    mgr._unsub_start = None
    mgr._reg_sync_handle = None
    mgr._hidden_store_retry_handle = None
    mgr._entities = {}
    mgr._last_reg_sync_sig = None
    mgr._last_applied_config = None
    mgr._managed_hidden_eids = set()
    t_hidden = await _make_failed_task(loop, "hidden store boom")
    mgr._hidden_store_task = t_hidden
    await mgr.async_stop()
    assert mgr._hidden_store_task is None

    del t_save, t_sync, t_hidden
    gc.collect()
    await asyncio.sleep(0)
    assert not captured


@pytest.mark.asyncio
async def test_polling_and_go2rtc_teardown_retrieve_failed_tasks() -> None:
    from custom_components.unihome.runtime_domains.polling import PollingVrfMixin
    from custom_components.unihome.video.go2rtc import Go2RtcSupervisor

    loop = asyncio.get_running_loop()
    captured = _install_loop_exc_capture(loop)

    poller = PollingVrfMixin.__new__(PollingVrfMixin)
    poller._stopped = True
    t_poll = await _make_failed_task(loop, "poll boom")
    poller._poll_task = t_poll
    poller._restart_polling()
    assert poller._poll_task is None

    sidecar = Go2RtcSupervisor.__new__(Go2RtcSupervisor)
    sidecar._idle_handle = None
    sidecar._cancel_idle_timer = lambda: None  # type: ignore[method-assign]
    t_idle = await _make_failed_task(loop, "idle boom")
    t_snap = await _make_failed_task(loop, "snap boom")
    sidecar._idle_task = t_idle
    sidecar._inflight_snaps = {"s1": (t_snap, 1)}
    sidecar._session = None
    sidecar._proc = None
    sidecar._stderr_task = None
    sidecar._sock_path = None
    sidecar._cfg_path = None
    sidecar._registered_streams = {}
    sidecar._temp_dir = None
    sidecar.hass = SimpleNamespace()
    await sidecar._cleanup_process(unlink_cfg=False)
    assert sidecar._idle_task is None
    assert not sidecar._inflight_snaps

    del t_poll, t_idle, t_snap
    gc.collect()
    await asyncio.sleep(0)
    assert not captured


@pytest.mark.asyncio
async def test_esphome_mesh_api_and_health_retrieve_failed_tasks() -> None:
    from unihome.transports.esphome_mesh.api import EspHomeProxyClient
    from unihome.transports.esphome_mesh.health import MeshProbeScheduler

    loop = asyncio.get_running_loop()
    captured = _install_loop_exc_capture(loop)

    api = EspHomeProxyClient.__new__(EspHomeProxyClient)
    t_wd = await _make_failed_task(loop, "watchdog boom")
    api._sub_watchdog_task = t_wd
    api._cancel_subscription_watchdog()
    assert api._sub_watchdog_task is None

    sched = MeshProbeScheduler.__new__(MeshProbeScheduler)
    sched._stopped = False
    sched._wake_event = asyncio.Event()
    t_probe = await _make_failed_task(loop, "probe sched boom")
    sched._task = t_probe
    await sched.stop()
    assert sched._task is None

    del t_wd, t_probe
    gc.collect()
    await asyncio.sleep(0)
    assert not captured


@pytest.mark.asyncio
async def test_remaining_components_teardown_retrieve_failed_tasks() -> None:
    from custom_components.unihome.ecosystems.sgcc_sensor import SgccSensorBridge
    from custom_components.unihome.video._still_cache import StillImageCache
    from unihome.transports.esphome_mesh.transport import EspHomeMeshTransport
    from unihome.transports.gateway_root.mqtt_bridge import GatewayRootTransport

    loop = asyncio.get_running_loop()
    captured = _install_loop_exc_capture(loop)

    cache = StillImageCache(ttl_s=10.0, neg_ttl_s=2.0, max_entries=8, max_bytes=1024)
    t_still = await _make_failed_task(loop, "still boom")
    cache.inflight["k1"] = t_still
    assert cache.cancel_inflight_only("k1") is False

    bridge = SgccSensorBridge.__new__(SgccSensorBridge)
    bridge._unsub = None
    t_sgcc = await _make_failed_task(loop, "sgcc boom")
    bridge._refresh_task = t_sgcc
    bridge.close()
    assert bridge._refresh_task is None

    mesh = EspHomeMeshTransport.__new__(EspHomeMeshTransport)
    t_ver = await _make_failed_task(loop, "mesh verify boom")
    mesh._pending_cmd_verify = {("d1", 2, 1): SimpleNamespace(task=t_ver)}
    mesh._cancel_pending_verify(("d1", 2, 1))
    assert not mesh._pending_cmd_verify

    gw = GatewayRootTransport.__new__(GatewayRootTransport)
    t_ping = await _make_failed_task(loop, "gw ping boom")
    gw._ping_probe_task = t_ping
    gw._cancel_ping_probe()
    assert gw._ping_probe_task is None

    del t_still, t_sgcc, t_ver, t_ping
    gc.collect()
    await asyncio.sleep(0)
    assert not captured
