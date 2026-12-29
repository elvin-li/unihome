"""Write-timeout offline must be recoverable by a later real uplink (U15 P1)."""
from __future__ import annotations

import time
from typing import Any

import pytest

from unihome.core import bus as topics
from unihome.core.bus import EventBus
from unihome.core.hub import Hub
from unihome.core.types import DeviceInfo, Event, PropKey, PropValue, TransportKind
from unihome.transports.base import TransportError

DID = "u15-p1-dev"


class _Origin:
    """Stand-in transport instance used as an availability origin."""


class _Router:
    def __init__(self) -> None:
        self.exc: Exception | None = None
        self.res: list[PropValue] = []

    async def get_props(self, keys: Any) -> list[PropValue]:
        return []

    async def set_props(self, values: Any) -> list[PropValue]:
        if self.exc is not None:
            raise self.exc
        return list(self.res)

    async def call_action(self, call: Any) -> dict[str, Any]:
        return {}


def _setup(*kinds: TransportKind) -> tuple[EventBus, _Router, Hub, dict[TransportKind, _Origin]]:
    bus = EventBus()
    router = _Router()
    hub = Hub(bus, router, validate=False)
    hub.start()
    origins = {k: _Origin() for k in kinds}
    for k, o in origins.items():
        bus.publish(
            topics.DEVICES,
            topics.DevicesEvent(k, [DeviceInfo(did=DID, model="x.light.y", name="L", online=True)], origin=o),
        )
        bus.publish(topics.AVAILABILITY, topics.AvailEvent(DID, True, k, origin=o))
    assert hub.device(DID).online is True
    return bus, router, hub, origins


async def _two_timeouts(hub: Hub, router: _Router) -> None:
    router.exc = TransportError("timeout")
    for _ in range(2):
        with pytest.raises(TransportError):
            await hub.set_props(DID, {(2, 1): True})
    router.exc = None
    assert hub.device(DID).online is False


def _push(source: TransportKind | None, *, ts: float | None = None) -> PropValue:
    return PropValue(
        PropKey(DID, 2, 1), True, code=0, ts=time.monotonic() if ts is None else ts, source=source
    )


@pytest.mark.asyncio
async def test_prop_push_from_same_source_recovers_after_write_offline() -> None:
    bus, router, hub, _ = _setup(TransportKind.CLOUD_MQTT)
    seen: list[bool] = []
    hub.on_device(lambda info, _new: seen.append(bool(info.online)))
    try:
        await _two_timeouts(hub, router)
        bus.publish(topics.PROP, _push(TransportKind.CLOUD_MQTT))
        assert hub.device(DID).online is True
        assert seen and seen[-1] is True
    finally:
        hub.stop()


@pytest.mark.asyncio
async def test_prop_push_from_other_source_recovers_after_write_offline() -> None:
    bus, router, hub, _ = _setup(TransportKind.CLOUD_MQTT, TransportKind.CENTRAL_MIPS)
    try:
        await _two_timeouts(hub, router)
        bus.publish(topics.PROP, _push(TransportKind.MIIO_LAN))
        assert hub.device(DID).online is True
    finally:
        hub.stop()


@pytest.mark.asyncio
async def test_event_recovers_after_write_offline() -> None:
    bus, router, hub, _ = _setup(TransportKind.CLOUD_MQTT)
    try:
        await _two_timeouts(hub, router)
        bus.publish(topics.EVENT, Event(did=DID, siid=3, eiid=1, source=TransportKind.CLOUD_MQTT))
        assert hub.device(DID).online is True
    finally:
        hub.stop()


@pytest.mark.asyncio
async def test_successful_write_receipt_recovers_after_write_offline() -> None:
    _bus, router, hub, _ = _setup(TransportKind.CLOUD_MQTT)
    try:
        await _two_timeouts(hub, router)
        router.res = [PropValue(PropKey(DID, 2, 1), True, code=0, source=TransportKind.CLOUD_MQTT)]
        await hub.set_props(DID, {(2, 1): True})
        assert hub.device(DID).online is True
    finally:
        hub.stop()


@pytest.mark.asyncio
async def test_no_uplink_stays_offline_and_stale_replay_does_not_recover() -> None:
    bus, router, hub, _ = _setup(TransportKind.CLOUD_MQTT)
    try:
        t_before = time.monotonic() - 5.0
        await _two_timeouts(hub, router)
        assert hub.device(DID).online is False
        # A replayed value stamped before the offline decision is not proof of life.
        bus.publish(topics.PROP, _push(TransportKind.CLOUD_MQTT, ts=t_before))
        assert hub.device(DID).online is False
        # A failed read/push result is not an uplink either.
        bus.publish(topics.PROP, PropValue(PropKey(DID, 2, 1), None, code=-704042011))
        assert hub.device(DID).online is False
    finally:
        hub.stop()


@pytest.mark.asyncio
async def test_transport_offline_vote_after_write_offline_is_not_overridden() -> None:
    bus, router, hub, origins = _setup(TransportKind.CLOUD_MQTT)
    try:
        await _two_timeouts(hub, router)
        o = origins[TransportKind.CLOUD_MQTT]
        bus.publish(topics.AVAILABILITY, topics.AvailEvent(DID, False, TransportKind.CLOUD_MQTT, origin=o))
        bus.publish(topics.PROP, _push(TransportKind.CLOUD_MQTT))
        assert hub.device(DID).online is False
    finally:
        hub.stop()
