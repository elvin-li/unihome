"""Router & transport tests for mid-flight disconnect ambiguity on non-idempotent actions."""
from __future__ import annotations

import asyncio
from typing import Any

import pytest

from unihome.core.bus import EventBus
from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue, TransportKind as K
from unihome.router import RouterConfig, TransportRouter
from unihome.router.router import _is_ambiguous
from unihome.transports.base import AmbiguousTransportError, TransportError
from unihome.transports.central_mips import CentralMipsTransport
from unihome.transports.xiaomihub import XhubConfig
from unihome.transports.xiaomihub.link import LinkConfig, LinkedXiaomiHubTransport, codec as C
from unihome.transports.xiaomihub.link.client import Endpoint, LinkError

from ..link.refserver import RefLinkServer, _Sess
from .fakes import FakeTransport


class _FakeCentralMqtt:
    def __init__(self) -> None:
        self.connected = True
        self.published = asyncio.Event()
        self.publishes: list[tuple[str, bytes, int]] = []

    async def publish(self, topic: str, payload: bytes, qos: int = 0) -> None:
        self.publishes.append((topic, payload, qos))
        self.published.set()

    async def disconnect(self) -> None:
        self.connected = False


def _armed_central(bus: EventBus, did: str = "d1") -> tuple[CentralMipsTransport, _FakeCentralMqtt]:
    tr = CentralMipsTransport(bus, {"enabled": False, "request_timeout": 5.0})
    mqtt = _FakeCentralMqtt()
    tr._mqtt = mqtt  # type: ignore[assignment]
    tr.state = "connected"
    tr.health.connected = True
    tr._devlist_known = True
    tr._devices = {
        did: DeviceInfo(
            did=did,
            model="lumi.lock.fake",
            name="Door Lock",
            urn="urn:fake:lock:1",
            online=True,
            extra={"specV2Access": True},
        )
    }
    return tr, mqtt


class _DropOnActionServer(RefLinkServer):
    """Reference link server that drops the TCP stream immediately after receiving ACTION."""

    def __init__(self) -> None:
        super().__init__()
        self.action_frames = 0

    async def _handle(self, sess: _Sess, ftype: int, seq: int, body: Any) -> None:
        if ftype == C.ACTION:
            self.action_frames += 1
            sess.w.close()
            return
        await super()._handle(sess, ftype, seq, body)


def test_is_ambiguous_walks_cause_and_context_chain() -> None:
    assert _is_ambiguous(AmbiguousTransportError("dropped after publish"))
    assert not _is_ambiguous(TransportError("central_mips not connected"))

    # Cause chain up to depth 8 (root at depth 7 from outer wrapper)
    cur: BaseException = AmbiguousTransportError("mid-flight")
    for i in range(7):
        nxt = TransportError(f"wrap-{i}")
        nxt.__cause__ = cur
        cur = nxt
    assert _is_ambiguous(cur)

    too_deep = TransportError("wrap-8")
    too_deep.__cause__ = cur
    assert not _is_ambiguous(too_deep)

    # Implicit __context__ chain also detected
    try:
        try:
            raise AmbiguousTransportError("socket closed after write")
        except AmbiguousTransportError:
            raise TransportError("outer wrapper")  # noqa: B904
    except TransportError as ctx_exc:
        assert _is_ambiguous(ctx_exc)


async def test_central_mips_midflight_drop_raises_ambiguous_and_stops_failover(
    bus: EventBus,
) -> None:
    # 1. Direct CentralMipsTransport._drop() rejects in-flight futures with AmbiguousTransportError
    central, mqtt = _armed_central(bus, "d1")
    direct_task = asyncio.create_task(central.call_action(ActionCall("d1", 2, 1)))
    await asyncio.wait_for(mqtt.published.wait(), 1.0)
    assert len(mqtt.publishes) == 1
    await central._drop("link lost", publish=False)
    with pytest.raises(AmbiguousTransportError, match="central_mips: link lost"):
        await direct_task

    # 2. TransportRouter.call_action() does NOT fail over to backup on mid-flight _drop()
    central2, mqtt2 = _armed_central(bus, "d1")
    backup = FakeTransport(K.MIIO_LAN, bus, reach=("d1",))
    router = TransportRouter([central2, backup], bus)
    router.set_priority(central2, 1)
    router.set_priority(backup, 2)

    routed_task = asyncio.create_task(router.call_action(ActionCall("d1", 2, 1)))
    await asyncio.wait_for(mqtt2.published.wait(), 1.0)
    await central2._drop("link lost", publish=False)

    with pytest.raises(TransportError) as exc_info:
        await routed_task
    assert isinstance(exc_info.value.__cause__, AmbiguousTransportError)
    assert _is_ambiguous(exc_info.value)

    backup_calls = sum(1 for op, _ in backup.calls if op == "action")
    assert backup_calls == 0


async def test_presend_central_mips_not_connected_fails_over_action(bus: EventBus) -> None:
    # Pre-send disconnect on CentralMipsTransport stays plain TransportError (not ambiguous)
    central, mqtt = _armed_central(bus, "d1")
    mqtt.connected = False
    with pytest.raises(TransportError, match="central_mips not connected") as raw_exc:
        await central.call_action(ActionCall("d1", 2, 1))
    assert not isinstance(raw_exc.value, AmbiguousTransportError)

    # Router fails over pre-send TransportError("central_mips not connected") to backup
    primary = FakeTransport(K.CENTRAL_MIPS, bus, reach=("d1",))
    primary.fail = TransportError("central_mips not connected")
    backup = FakeTransport(K.MIIO_LAN, bus, reach=("d1",))
    router = TransportRouter([primary, backup], bus)
    router.set_priority(primary, 1)
    router.set_priority(backup, 2)

    res = await router.call_action(ActionCall("d1", 2, 1))
    backup_calls = sum(1 for op, _ in backup.calls if op == "action")
    assert backup_calls == 1
    assert res == {"code": 0, "via": "miio_lan"}


async def test_set_props_idempotent_still_fails_over_on_ambiguous_error(bus: EventBus) -> None:
    # 1. Direct AmbiguousTransportError from primary set_props fails over to backup
    primary = FakeTransport(K.CENTRAL_MIPS, bus, reach=("d1",))
    primary.fail = AmbiguousTransportError("central_mips: link lost")
    backup = FakeTransport(K.MIIO_LAN, bus, reach=("d1",))
    router = TransportRouter([primary, backup], bus)
    router.set_priority(primary, 1)
    router.set_priority(backup, 2)

    key = PropKey("d1", 2, 1)
    (pv,) = await router.set_props([PropValue(key, True)])
    backup_calls = sum(1 for op, _ in backup.calls if op == "set")
    assert backup_calls == 1
    assert pv.code == 0 and pv.source is K.MIIO_LAN

    # 2. Real CentralMipsTransport mid-flight _drop() during set_props also fails over
    bus2 = EventBus()
    central, mqtt = _armed_central(bus2, "d1")
    backup2 = FakeTransport(K.MIIO_LAN, bus2, reach=("d1",))
    router2 = TransportRouter([central, backup2], bus2)
    router2.set_priority(central, 1)
    router2.set_priority(backup2, 2)

    set_task = asyncio.create_task(router2.set_props([PropValue(key, False)]))
    await asyncio.wait_for(mqtt.published.wait(), 1.0)
    await central._drop("link lost", publish=False)

    (pv2,) = await set_task
    backup2_calls = sum(1 for op, _ in backup2.calls if op == "set")
    assert backup2_calls == 1
    assert pv2.code == 0 and pv2.source is K.MIIO_LAN


async def test_xiaomihub_link_midflight_disconnect_stops_action_failover() -> None:
    srv = _DropOnActionServer()
    srv.add("5001", "xiaomi.lock.t1", name="lock")
    await srv.start_tcp()
    bus = EventBus()
    xhub: LinkedXiaomiHubTransport | None = None
    try:
        xcfg = XhubConfig(
            mqtt_ports=(1,),
            http_ports=(1,),
            probe_window_s=0.1,
            rediscover_min_s=0.5,
            rediscover_max_s=1.0,
        )
        lcfg = LinkConfig(
            socket_paths=(),
            tcp_port=srv.port,
            connect_timeout_s=1.0,
            request_timeout_s=1.0,
            first_wait_s=1.0,
            reconnect_min_s=0.05,
            reconnect_max_s=0.2,
        )
        xhub = LinkedXiaomiHubTransport(bus, xcfg, lcfg)
        await xhub.start()
        assert xhub.channel == "link-tcp"

        # Attach a spy fallback to ensure mid-flight link disconnect never retries on MQTT fallback
        fallback_calls = 0

        class _SpyFallback:
            class _Health:
                connected = True

            health = _Health()

            async def call_action(self, call: ActionCall) -> dict:
                nonlocal fallback_calls
                fallback_calls += 1
                return {"code": 0}

            async def stop(self) -> None:
                return None

        xhub._fallback = _SpyFallback()  # type: ignore[assignment]

        backup = FakeTransport(K.MIIO_LAN, bus, reach=("5001",))
        router = TransportRouter([xhub, backup], bus)
        router.set_priority(xhub, 1)
        router.set_priority(backup, 2)

        with pytest.raises(TransportError) as exc_info:
            await router.call_action(ActionCall("5001", 2, 1))

        assert isinstance(exc_info.value.__cause__, AmbiguousTransportError)
        assert "link closed" in str(exc_info.value.__cause__).lower()
        assert srv.action_frames == 1
        assert fallback_calls == 0
        backup_calls = sum(1 for op, _ in backup.calls if op == "action")
        assert backup_calls == 0
    finally:
        if xhub is not None:
            await xhub.stop()
        await srv.stop()


async def test_xiaomihub_link_timeout_vs_presend_not_open(bus: EventBus) -> None:
    xhub = LinkedXiaomiHubTransport(bus, XhubConfig(enabled=False), LinkConfig(enabled=False))
    xhub._active = "link"
    xhub._bridge_online = True
    xhub._set_devices([[0, "5001", "xiaomi.lock.t1", "lock", "mesh", True, {"writable": True}]])

    class _StubClient:
        endpoint = Endpoint("unix", "/tmp/fake.sock")
        is_open = True

        def __init__(self, err: Exception) -> None:
            self._err = err

        async def request(self, ftype: int, body: Any, timeout: float) -> Any:
            raise self._err

    # 1. Mid-flight timeout raises AmbiguousTransportError and stops router failover
    xhub._client = _StubClient(LinkError("request timeout"))  # type: ignore[assignment]
    backup = FakeTransport(K.MIIO_LAN, bus, reach=("5001",))
    router = TransportRouter([xhub, backup], bus)
    router.set_priority(xhub, 1)
    router.set_priority(backup, 2)

    with pytest.raises(TransportError) as timeout_exc:
        await router.call_action(ActionCall("5001", 2, 1))
    assert isinstance(timeout_exc.value.__cause__, AmbiguousTransportError)
    assert sum(1 for op, _ in backup.calls if op == "action") == 0

    # 2. Pre-send "link not open" raises plain TransportError and DOES fail over to backup
    router._breaker(xhub, "5001").record_success()
    xhub._client = _StubClient(LinkError("link not open"))  # type: ignore[assignment]
    res = await router.call_action(ActionCall("5001", 2, 1))
    assert res == {"code": 0, "via": "miio_lan"}
    assert sum(1 for op, _ in backup.calls if op == "action") == 1


async def test_hedge_branch_respects_ambiguous_no_failover(bus: EventBus) -> None:
    primary = FakeTransport(K.XIAOMIHUB, bus, reach=("d1",))
    primary.fail = AmbiguousTransportError("mid-flight disconnect")
    backup = FakeTransport(K.MIIO_LAN, bus, reach=("d1",))
    router = TransportRouter(
        [primary, backup],
        bus,
        config=RouterConfig(hedge_default_delay=0.5, explore_every=0),
    )

    with pytest.raises(TransportError) as exc_info:
        await router._route(
            "d1",
            "call_action",
            lambda tr: tr.call_action(ActionCall("d1", 2, 1)),
            hedge=True,
            timeout_failover=False,
        )
    assert isinstance(exc_info.value.__cause__, AmbiguousTransportError)
    assert sum(1 for op, _ in backup.calls if op == "action") == 0
