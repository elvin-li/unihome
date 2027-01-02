from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from unihome.transports.esphome_mesh.api import EspHomeProxyClient
from unihome.transports.esphome_mesh.health import (
    HealthMonitorConfig,
    HealthState,
    MeshHealthTracker,
    MeshProbeScheduler,
    PowerSource,
    PowerSupplyBinding,
    SupplyBindingMode,
    TrafficSource,
)


@pytest.mark.asyncio
async def test_esphome_rx_loop_eof_clears_ble_connected_addrs_before_callback() -> None:
    seen_addrs_at_disconnect: list[frozenset[int]] = []

    client = EspHomeProxyClient(
        "127.0.0.1",
        on_disconnect=lambda _name, _reason: seen_addrs_at_disconnect.append(client.ble_connected_addrs),
    )

    class _EofReader:
        async def read(self, _n: int) -> bytes:
            return b""

        async def readexactly(self, _n: int) -> bytes:
            raise asyncio.IncompleteReadError(b"", 3)

    client._session_gen = 1
    client._connected = True
    client._reader = _EofReader()  # type: ignore[assignment]
    client._ble_connected_addrs.add(0x112233445566)

    await client._rx_loop(gen=1)

    assert client.connected is False
    assert client.ble_connected_addrs == frozenset()
    assert seen_addrs_at_disconnect == [frozenset()]


@pytest.mark.asyncio
async def test_esphome_close_impl_cancels_tasks_when_hub_close_raises() -> None:
    client = EspHomeProxyClient("127.0.0.1")
    bg_cancelled = asyncio.Event()

    async def _bg() -> None:
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            bg_cancelled.set()
            raise

    bg_task = asyncio.create_task(_bg())
    await asyncio.sleep(0)

    class _FailingHub:
        def close_esphome(self, _cid: int) -> None:
            raise RuntimeError("hub already shut down")

    client._io_hub = _FailingHub()
    client._native_conn_id = 42
    client._bg_tasks.add(bg_task)
    client._rx_queue.append((1, b"abc"))
    client._reader = object()  # type: ignore[assignment]

    await client._close_impl()

    assert bg_cancelled.is_set()
    assert bg_task.cancelled()
    assert client._reader is None
    assert not client._rx_queue
    assert client._native_conn_id == 0
    assert client._io_hub is None


def test_health_tracker_unregister_and_clear_drop_supply_bindings() -> None:
    tracker = MeshHealthTracker(clock=lambda: 100.0, rng=lambda: 0.0)
    tracker.register("sw1", PowerSource.MAINS, now=100.0)
    tracker.register("sw2", PowerSource.MAINS, now=100.0)
    tracker.register("light1", PowerSource.MAINS, now=100.0)
    tracker.register_supply_binding(
        PowerSupplyBinding("sw1", 2, ("light1",), SupplyBindingMode.EXPLICIT_HARDWIRED)
    )
    tracker.register_supply_binding(
        PowerSupplyBinding("sw2", 2, ("light1",), SupplyBindingMode.EXPLICIT_HARDWIRED)
    )

    tracker.unregister("sw1")
    assert ("sw1", 2) not in tracker._supply_bindings
    assert ("sw2", 2) in tracker._supply_bindings

    tracker.clear()
    assert not tracker._supply_bindings
    assert not tracker._records


def test_health_tracker_passive_only_beacon_recovery_restores_dimensions() -> None:
    now = 100.0
    tracker = MeshHealthTracker(
        HealthMonitorConfig(battery_timeout_s=60.0),
        clock=lambda: now,
        rng=lambda: 0.0,
    )
    tracker.register("sensor1", PowerSource.BATTERY, now=100.0, initial_online=True)

    now = 200.0
    due, newly_offline = tracker.evaluate_due(now=now)
    assert due == []
    assert newly_offline == ["sensor1"]
    rec = tracker.get("sensor1")
    assert rec is not None
    assert rec.state is HealthState.OFFLINE
    assert rec.dimensions.reachable is False
    assert rec.dimensions.controllable is False

    now = 210.0
    woke = tracker.record_seen("sensor1", source=TrafficSource.PASSIVE_BEACON, now=now)
    assert woke is True
    assert rec.state is HealthState.ONLINE
    assert rec.dimensions.alive is True
    assert rec.dimensions.fresh is True
    assert rec.dimensions.reachable is True
    assert rec.dimensions.controllable is True
    assert rec.next_probe_at == 0.0


@pytest.mark.asyncio
async def test_health_scheduler_isolates_on_offline_callback_errors() -> None:
    now = 100.0
    tracker = MeshHealthTracker(
        HealthMonitorConfig(battery_timeout_s=10.0),
        clock=lambda: now,
        rng=lambda: 0.0,
    )
    tracker.register("bat1", PowerSource.BATTERY, now=100.0)
    tracker.register("bat2", PowerSource.BATTERY, now=100.0)

    notified: list[str] = []

    def _on_offline(did: str) -> None:
        notified.append(did)
        if did == "bat1":
            raise RuntimeError("listener failure")

    async def _probe(_did: str, _timeout: float) -> Any:
        return SimpleNamespace()

    sched = MeshProbeScheduler(tracker, _probe, on_offline=_on_offline, clock=lambda: now)
    now = 150.0
    dispatched = await sched.run_once()

    assert dispatched is False
    assert notified == ["bat1", "bat2"]
