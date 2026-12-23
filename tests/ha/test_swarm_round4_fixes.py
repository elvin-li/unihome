"""Regression tests for Round-4 Swarm Audit & CI/xdist concurrency fixes."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest

from unihome.ai.client import AiReplyError, ChatClient
from unihome.ai.executor import Executor
from unihome.ai.plan import Step
from unihome.ai.service import AiService, _Pending
from unihome.core import bus as topics
from unihome.core.bus import EventBus
from unihome.core.hub import Hub
from unihome.core.native import get_native_core
from unihome.core.spec import SpecLoader
from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue, TransportKind
from unihome.net.engine import spawn_bg_task
from unihome.net.mqtt import MqttSession
from unihome.router import RouterConfig, TransportRouter
from unihome.spatial.engine import SpatialHistoryRecorder
from unihome.transports.base import DeviceOffline, Transport, TransportError, TransportHealth
from unihome.transports.esphome_mesh.api import NoiseCipherState


def _url(scheme: str, host_and_path: str) -> str:
    return f"{scheme}://{host_and_path}"


class _StubTransport(Transport):
    kind = TransportKind.MIIO_LAN

    def __init__(self) -> None:
        self.health = TransportHealth(self.kind, connected=True)

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def can_reach(self, did: str) -> bool:
        return True

    async def list_devices(self) -> list[DeviceInfo]:
        return []

    async def get_props(self, keys: list[PropKey]) -> list[PropValue]:
        return [PropValue(key=k, value=True, code=0, source=self.kind) for k in keys]

    async def set_props(self, values: list[PropValue]) -> list[PropValue]:
        return [PropValue(key=v.key, value=v.value, code=0, source=self.kind) for v in values]

    async def call_action(self, call: ActionCall) -> Any:
        raise NotImplementedError


def test_r4_ci_spawn_bg_task_closes_duck_typed_coro_outside_loop() -> None:
    closed = False

    class _DuckCoro:
        def close(self) -> None:
            nonlocal closed
            closed = True

    tasks: set[asyncio.Task[Any]] = set()
    assert spawn_bg_task(tasks, _DuckCoro()) is None
    assert closed is True
    assert not tasks


@pytest.mark.asyncio
async def test_r4_ci_router_stall_downgrades_without_stall_healthy_index() -> None:
    tr = _StubTransport()
    router = TransportRouter([tr], EventBus(), config=RouterConfig())
    inflight_key = router.stats_name(tr)
    router._stall[inflight_key] = {"d1": (999999.0, True), "d2": (999999.0, True)}

    res = await router.get_props([PropKey("d1", 2, 1)])
    assert res[0].code == 0
    rem = router._stall.get(inflight_key)
    assert rem is not None
    assert "d1" not in rem
    assert rem["d2"][1] is False


@pytest.mark.asyncio
async def test_r4_ci_mqtt_ack_loop_dequeues_under_wlock() -> None:
    sess = MqttSession("t-ack")
    written: list[bytes] = []

    class _FakeTransport:
        def is_closing(self) -> bool:
            return False

        def get_write_buffer_size(self) -> int:
            return 0

        def get_write_buffer_limits(self) -> tuple[int, int]:
            return (16384, 65536)

    class _FakeWriter:
        transport = _FakeTransport()

        def is_closing(self) -> bool:
            return False

        def write(self, data: bytes) -> None:
            written.append(bytes(data))

        async def drain(self) -> None:
            return None

    sess.writer = _FakeWriter()  # type: ignore[assignment]
    sess._closed = False

    await sess._wlock.acquire()
    try:
        await sess._send_ack(b"\x40\x02\x00\x01")
        await asyncio.sleep(0)
        assert len(sess._ack_queue) == 1
        await sess._send_ack(b"\x40\x02\x00\x02")
        assert len(sess._ack_queue) == 2
    finally:
        sess._wlock.release()

    if sess._ack_task is not None:
        await asyncio.wait_for(sess._ack_task, timeout=2.0)
    assert len(sess._ack_queue) == 0
    assert b"".join(written) == b"\x40\x02\x00\x01\x40\x02\x00\x02"


def test_r4_ci_noise_decrypt_accepts_memoryview() -> None:
    key = b"\x11" * 32
    enc = NoiseCipherState(key)
    dec = NoiseCipherState(key)
    ct = enc.encrypt_with_ad(b"hdr", b"payload-ok")
    padded = bytearray(b"XXXX" + ct + b"YYYY")
    mv = memoryview(padded)[4 : 4 + len(ct)]
    assert dec.decrypt_with_ad(b"hdr", mv) == b"payload-ok"


@pytest.mark.asyncio
async def test_r4_uh01_router_releases_half_open_probe_if_pre_attempt_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _FlakyTransport(_StubTransport):
        def __init__(self) -> None:
            super().__init__()
            self.fail = True

        async def get_props(self, keys: list[PropKey]) -> list[PropValue]:
            if self.fail:
                raise TimeoutError("boom")
            return await super().get_props(keys)

    now = 100.0
    cfg = RouterConfig(breaker_failures=1, breaker_cooldown=5.0, breaker_jitter=0.0)
    tr = _FlakyTransport()
    router = TransportRouter([tr], EventBus(), config=cfg, clock=lambda: now)

    with pytest.raises((TimeoutError, TransportError)):
        await router.get_props([PropKey("d1", 2, 1)])

    br = router._breakers[(router.stats_name(tr), "d1")]
    now = 106.0  # move to HALF_OPEN

    def _boom_adaptive(*_a: Any, **_kw: Any) -> float:
        raise RuntimeError("adaptive boom")

    monkeypatch.setattr(router, "_adaptive", _boom_adaptive)
    with pytest.raises(TransportError, match="RuntimeError"):
        await router.get_props([PropKey("d1", 2, 1)])

    ok_slot, probe_slot = br.acquire_slot()
    assert ok_slot is True and probe_slot is True
    br.release(probe_slot)


@pytest.mark.asyncio
async def test_r4_uh02_ai_generate_image_blocks_dns_rebinding_to_loopback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = ChatClient(
        session=SimpleNamespace(),
        base_url=_url("https", "api.openai.example/v1"),
        api_key="sk-test",
        model="gpt-image-1",
    )
    img_target = _url("https", "cdn.rebind.example/img.png")
    calls: list[str] = []

    async def _fake_once_bytes(
        _self: ChatClient,
        method: str,
        url: str,
        body: bytes | None,
        timeout: float,
        cap: int,
        *,
        headers: Any = None,
    ) -> tuple[bytes, str]:
        calls.append(f"{method} {url}")
        if method == "POST":
            payload = json.dumps({"data": [{"url": img_target, "revised_prompt": "cat"}]}).encode()
            return payload, "application/json"
        return b"\x89PNG\r\n\x1a\n", "image/png"

    monkeypatch.setattr(ChatClient, "_once_bytes", _fake_once_bytes)
    loop = asyncio.get_running_loop()

    async def _fake_getaddrinfo(host: str, port: Any, **_kw: Any) -> list[Any]:
        assert host == "cdn.rebind.example"
        return [(2, 1, 6, "", ("127.0.0.1", port or 443))]

    monkeypatch.setattr(loop, "getaddrinfo", _fake_getaddrinfo)

    with pytest.raises(AiReplyError, match="non-public host"):
        await client.generate_image("draw a cat")
    assert len(calls) == 1 and calls[0].startswith("POST ")


def test_r4_uh05_clear_demotion_preserves_monotonic_pathstats_gen() -> None:
    tr = _StubTransport()
    router = TransportRouter([tr], EventBus(), config=RouterConfig())
    _, _, s_op, _ = router._all_stats(tr, "d1", "read", router.stats_name(tr))
    s_op.add_outcome(False, 10.0)
    g1 = s_op.gen
    router._clear_demotion(tr, "d1")
    g2 = s_op.gen
    assert g2 > g1
    s_op.add_outcome(True, 11.0)
    assert s_op.gen >= g2


@pytest.mark.asyncio
async def test_r4_uh08_executor_allows_distinct_props_same_batch_blocks_duplicate_and_cross_batch() -> None:
    written: list[tuple[str, dict[tuple[int, int], Any]]] = []

    class _Ctrl:
        def cached(self, key: PropKey) -> None:
            return None

        async def set_props(self, did: str, mapping: dict[tuple[int, int], Any]) -> list[Any]:
            written.append((did, dict(mapping)))
            return [SimpleNamespace(code=0)]

    now = 50.0
    ex = Executor(_Ctrl(), clock=lambda: now, cooldown_s=5.0)
    s1 = Step(did="light.1", alias="d1", name="Lamp", kind="set", target="2.1", siid=2, iid=1, value=True)
    s2 = Step(did="light.1", alias="d1", name="Lamp", kind="set", target="2.2", siid=2, iid=2, value=80)
    s_dup = Step(did="light.1", alias="d1", name="Lamp", kind="set", target="2.1", siid=2, iid=1, value=False)

    res1 = await ex.run([s1, s2, s_dup], source="rule:1", cooldown=True)
    assert len(res1.done) == 2
    assert len(res1.skipped) == 1 and res1.skipped[0]["why"] == "device cooldown"

    now = 51.0
    s3 = Step(did="light.1", alias="d1", name="Lamp", kind="set", target="2.3", siid=2, iid=3, value=4000)
    res2 = await ex.run([s3], source="rule:2", cooldown=True)
    assert len(res2.done) == 0
    assert res2.skipped[0]["why"] == "device cooldown"


@pytest.mark.asyncio
async def test_r4_uh09_ai_confirm_preserves_pending_plan_on_invalid_indices_type() -> None:
    class _Ctrl:
        def cached(self, key: PropKey) -> None:
            return None

        async def set_props(self, did: str, mapping: dict[tuple[int, int], Any]) -> list[Any]:
            return [SimpleNamespace(code=0)]

    now = 100.0
    ex = Executor(_Ctrl(), clock=lambda: now)
    svc = AiService(client=lambda: None, catalog=lambda: None, executor=ex, clock=lambda: now)  # type: ignore[arg-type]
    step = Step(
        did="lock.1",
        alias="d1",
        name="Lock",
        kind="set",
        target="2.1",
        siid=2,
        iid=1,
        value=True,
        risk="confirm",
        needs_confirm=True,
    )
    svc._pending["p1"] = _Pending(steps=(step,), reason="unlock", expires=200.0)

    with pytest.raises(TypeError, match="indices"):
        await svc.confirm("p1", indices="0")  # type: ignore[arg-type]
    assert "p1" in svc._pending

    out = await svc.confirm("p1", indices=[0])
    assert len(out["done"]) == 1
    assert "p1" not in svc._pending


@pytest.mark.asyncio
async def test_r4_uh11_specloader_forget_scopes_invalidation_to_single_urn() -> None:
    urn_a = "urn:miot-spec-v2:device:light:0000A001:test-a:1"
    urn_b = "urn:miot-spec-v2:device:light:0000A001:test-b:1"
    gate_b = asyncio.Event()
    started_b = asyncio.Event()

    class _Fetcher:
        async def fetch_instance(self, urn: str) -> dict[str, Any]:
            if urn == urn_b:
                started_b.set()
                await gate_b.wait()
            return {
                "type": urn,
                "description": "Light",
                "services": [
                    {
                        "iid": 2,
                        "type": "urn:miot-spec-v2:service:light:00007802:test:1",
                        "description": "Light",
                        "properties": [
                            {
                                "iid": 1,
                                "type": "urn:miot-spec-v2:property:on:00000006:test:1",
                                "description": "Switch Status",
                                "format": "bool",
                                "access": ["read", "write", "notify"],
                            }
                        ],
                    }
                ],
            }

        async def fetch_index(self) -> list[dict[str, Any]]:
            return []

    loader = SpecLoader(_Fetcher())
    await loader.get(urn_a)
    assert loader.cached(urn_a) is not None

    task_b = asyncio.create_task(loader.get(urn_b))
    await started_b.wait()
    await loader.forget(urn_a)
    assert loader.cached(urn_a) is None

    gate_b.set()
    spec_b = await task_b
    assert spec_b.type == urn_b
    assert loader.cached(urn_b) is not None


def test_r4_uh14_spatial_history_clamps_backward_clock_jump() -> None:
    rec = SpatialHistoryRecorder(min_interval_s=0.1)
    p1 = {"maps": {"default": {"tracks": [{"id": "1", "x": 10.0, "y": 20.0}]}}}
    p2 = {"maps": {"default": {"tracks": [{"id": "1", "x": 30.0, "y": 40.0}, {"id": "2", "x": 5.0, "y": 5.0}]}}}
    rec.record_stream_payload(p1, now_ts=1000.0)
    rec.record_stream_payload(p2, now_ts=995.0)
    q = rec.query("default")
    assert q["total_frames"] == 2
    assert q["frames"][0]["ts"] <= q["frames"][1]["ts"]
    assert q["frames"][1]["ts"] == 1000.0


def test_r4_rs_io_hub_rejects_bool_mac_and_spatial_validates_finite_ts() -> None:
    nc = get_native_core()
    hub = nc.SmartCoreIoHub()
    try:
        with pytest.raises(TypeError):
            hub.set_tracked_macs([True])
    finally:
        hub.shutdown()

    eng = nc.SpatialEngine()
    with pytest.raises(ValueError, match="finite"):
        eng.tick(float("nan"))
    assert eng.ingest_xy_frame("r0", [None] * 260, 100.0) == "ok"

    tbl = nc.RouteLatencyTable(64)
    tbl.record("lan0", "d1", 1, 1200, True)
    q = tbl.quantiles("lan0", "d1", 1)
    assert q is not None and q[3] == 1


@pytest.mark.asyncio
async def test_r4_uh03_hub_set_props_keeps_online_when_local_path_live_on_cloud_offline() -> None:
    class _CloudOfflineTransport(_StubTransport):
        kind = TransportKind.CLOUD_HTTP

        async def set_props(self, values: list[PropValue]) -> list[PropValue]:
            raise DeviceOffline("cloud offline (-704042011)", code=-704042011)

    class _LiveLocalOrigin:
        health = SimpleNamespace(connected=True)

        def is_device_confirmed_online(self, did: str) -> bool:
            return True

    bus = EventBus()
    tr = _CloudOfflineTransport()
    router = TransportRouter([tr], bus)
    hub = Hub(bus, router, validate=False)
    hub.start()
    try:
        did = "1029384756"
        local_origin = _LiveLocalOrigin()
        bus.publish(
            topics.DEVICES,
            topics.DevicesEvent(
                TransportKind.XIAOMIHUB,
                [DeviceInfo(did=did, model="yeelink.light.color1", protocol="wifi", online=True)],
                origin=local_origin,
            ),
        )
        async def _raise_offline(_vals: list[PropValue]) -> list[PropValue]:
            raise DeviceOffline("cloud offline (-704042011)", code=-704042011)

        router.set_props = _raise_offline  # type: ignore[method-assign]
        assert hub.device(did).online is True
        with pytest.raises(DeviceOffline):
            await hub.set_props(did, {(2, 1): True})
        assert hub.device(did).online is True
    finally:
        hub.stop()
