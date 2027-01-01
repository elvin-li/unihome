"""Regression tests for Hub.detach_sources and LAN offline verification cleanup."""
from __future__ import annotations

import asyncio

import pytest

from unihome.core.bus import EventBus
from unihome.core.hub import Hub
from unihome.core.types import DeviceInfo, TransportKind


class _DummyRouter:
    async def get_props(self, keys):
        return []

    async def set_props(self, values):
        return list(values)

    async def call_action(self, call):
        return {}


def test_detach_sources_cleans_control_authority_and_capabilities() -> None:
    bus = EventBus()
    hub = Hub(bus, _DummyRouter(), validate=False)

    hub.merge_devices(
        TransportKind.CLOUD_HTTP,
        [DeviceInfo(did="d1", model="xiaomi.light.test", online=True, protocol="wifi")],
    )
    hub.merge_devices(
        TransportKind.MIIO_LAN,
        [DeviceInfo(did="d1", model="xiaomi.light.test", online=True, protocol="wifi")],
    )
    hub.merge_devices(
        TransportKind.BLE,
        [DeviceInfo(did="d1", model="xiaomi.light.test", online=True, protocol="ble")],
    )

    rec = hub.device_record("d1")
    assert rec is not None
    assert TransportKind.CLOUD_HTTP in rec.control.writable_sources
    assert TransportKind.BLE in rec.control.readonly_sources
    assert TransportKind.CLOUD_HTTP in rec.capabilities.per_source
    assert TransportKind.BLE in rec.capabilities.per_source

    changed = hub.detach_sources("d1", (TransportKind.CLOUD_HTTP, TransportKind.BLE))
    assert changed is True
    assert hub.sources("d1") == {TransportKind.MIIO_LAN}
    assert rec.control.writable_sources == {TransportKind.MIIO_LAN}
    assert rec.control.readonly_sources == set()
    assert rec.control.primary_source is TransportKind.MIIO_LAN
    assert rec.control.backup_sources == ()
    assert rec.control.role_by_source == {TransportKind.MIIO_LAN: "primary"}
    assert TransportKind.CLOUD_HTTP not in rec.capabilities.per_source
    assert TransportKind.BLE not in rec.capabilities.per_source
    assert TransportKind.MIIO_LAN in rec.capabilities.per_source


@pytest.mark.asyncio
async def test_schedule_lan_offline_verify_consumes_task_exception() -> None:
    bus = EventBus()
    hub = Hub(bus, _DummyRouter(), validate=False)

    async def _boom(did: str, *, miio_origin) -> None:
        raise RuntimeError("unexpected verify error")

    hub._verify_lan_offline = _boom  # type: ignore[method-assign]

    loop = asyncio.get_running_loop()
    unhandled: list[dict] = []
    prev_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, ctx: unhandled.append(ctx))
    try:
        scheduled = hub._schedule_lan_offline_verify("d1", object())
        assert scheduled is True
        task = hub._lan_verify_tasks["d1"]
        with pytest.raises(RuntimeError, match="unexpected verify error"):
            await task
        await asyncio.sleep(0)
        assert "d1" not in hub._lan_verify_tasks
        assert unhandled == []
    finally:
        loop.set_exception_handler(prev_handler)
