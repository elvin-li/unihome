"""Regression tests for R15 Lane 3 (router, core hub/spec/values, platforms, AI, blocking I/O)."""
from __future__ import annotations



import asyncio
from collections.abc import Mapping
import datetime as dt
import ssl
import sys
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT / "tests" / "ha" / "stubs"), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from tests.platforms.conftest import FAKE_PASSWORD, HUB_IP, FakeLanHub  # noqa: E402
from tests.router.fakes import FakeTransport  # noqa: E402
from tests.zhong1.fake_gateway import FakeGateway, FakeUnit  # noqa: E402
from unihome.ai.catalog import Catalog, build_catalog, device_from_spec  # noqa: E402
from unihome.ai.executor import Executor  # noqa: E402
from unihome.ai.rules import RuleBook, RuleEngine  # noqa: E402
from unihome.core.bus import AVAILABILITY, DEVICES, PROP, AvailEvent, DevicesEvent, EventBus  # noqa: E402
from unihome.core.customizes import store as customizes_store  # noqa: E402
from unihome.core.entities import Platform as EntityPlatform, build_entities  # noqa: E402
from unihome.core.hub import Hub  # noqa: E402
from unihome.core.spec import SpecLoader, parse_spec  # noqa: E402
from unihome.core.types import DeviceInfo, PropKey, PropValue, TransportKind as K  # noqa: E402
from unihome.core.values import SpecValueError, coerce_value  # noqa: E402
from unihome.platforms.aqara import AqaraLanConfig, AqaraLanTransport, LumiLanConverter  # noqa: E402
from unihome.platforms.aqara.catalog import build_catalog as build_aqara_catalog, lan_model_index  # noqa: E402
from unihome.platforms.esphome import EspHomeManager, EspHomeNodeSpec  # noqa: E402
from unihome.platforms.haier import (  # noqa: E402
    HaierLanClient,
    HaierLanConfig,
    HaierLanTransport,
    HaierPlatform,
)
from unihome.platforms.haier.profiles import LHPA200_PROFILE, profile_spec_doc  # noqa: E402
from unihome.platforms.haier.protocol import (  # noqa: E402
    MSG_HELLO,
    MSG_HELLO_ACK,
    MSG_SET_REQ,
    MSG_SET_RSP,
    MSG_STATUS_REQ,
    MSG_STATUS_RSP,
    decode_json_payload,
    pack_frame,
    unpack_frame,
)
from unihome.platforms.zhonghong import (  # noqa: E402
    ZhongHongConfig,
    ZhongHongTransport,
)
from unihome.platforms.zhonghong import converter as zh_conv  # noqa: E402
from unihome.platforms.zhonghong import protocol as zh_proto  # noqa: E402
from unihome.platforms.zhonghong.transport import CODE_NO_DATA  # noqa: E402
from unihome.router import RouterConfig, TransportRouter  # noqa: E402
class _Clock:
    def __init__(self, t: float = 1000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, dt_s: float) -> None:
        self.t += dt_s
class _PerDevPushTransport(FakeTransport):
    def __init__(self, kind: K, bus: EventBus, push_dids: set[str], **kw: Any) -> None:
        super().__init__(kind, bus, **kw)
        self._push_dids = push_dids

    @property
    def supports_push(self) -> bool:
        return True

    def has_push(self, did: str) -> bool:
        return did in self._push_dids
class _PushTransport(FakeTransport):
    @property
    def supports_push(self) -> bool:
        return True
# ------------------------------------------------------------------ 1. TransportRouter


async def test_router_per_device_push_prevents_false_promotion_and_polling_freeze() -> None:
    bus = EventBus()
    clk = _Clock()
    miio = _PerDevPushTransport(K.MIIO_LAN, bus, push_dids={"d_push"}, reach=("d_push", "d_poll"))
    central = FakeTransport(K.CENTRAL_MIPS, bus, reach=("d_push", "d_poll"))
    r = TransportRouter([miio, central], bus, config=RouterConfig(push_fresh_s=60.0), clock=clk)

    # Polled device on miio publishes PROP -> must NOT be recorded as push or promoted above central
    bus.publish(PROP, PropValue(PropKey("d_poll", 2, 1), 1, source=K.MIIO_LAN))
    assert r.push_sources("d_poll") == []
    assert r.candidates("d_poll", "read") == [central, miio]

    # Push-capable device on miio publishes PROP -> recorded and promoted for reads
    bus.publish(PROP, PropValue(PropKey("d_push", 2, 1), 2, source=K.MIIO_LAN))
    assert r.push_sources("d_push") == [K.MIIO_LAN]
    assert r.candidates("d_push", "read") == [miio, central]
    ex = r.explain("d_poll")["ops"]["read"]["paths"]
    assert next(p for p in ex if p["name"] == "miio_lan")["push"] is False
async def test_router_explore_does_not_skip_when_higher_priority_local_is_stale() -> None:
    bus = EventBus()
    clk = _Clock()
    higher = FakeTransport(K.CENTRAL_MIPS, bus, reach=("d1",))
    lower_push = _PushTransport(K.MIIO_LAN, bus, reach=("d1",))
    cfg = RouterConfig(
        hedge_reads=False,
        explore_every=2,
        min_samples=2,
        explore_skip_push_p50_ms=15.0,
        explore_stale_s=60.0,
    )
    r = TransportRouter([higher, lower_push], bus, config=cfg, clock=clk)

    # Push makes lower_push primary for reads with fast p50=4ms
    bus.publish(PROP, PropValue(PropKey("d1", 2, 1), True, source=K.MIIO_LAN))
    for _ in range(3):
        r._ostats("miio_lan", "d1", "read").add_latency(4.0)
        r._ostats("miio_lan", "d1", "read").add_outcome(True, clk())
    # Higher-priority local path has stale latency samples (last_ok older than explore_stale_s)
    r._ostats("central_mips", "d1", "read").add_latency(10.0)
    r._ostats("central_mips", "d1", "read").add_outcome(True, clk() - 120.0)
    assert r.candidates("d1", "read") == [lower_push, higher]

    # 1st read uses primary; 2nd read (explore_every=2) MUST probe higher because it is stale
    (pv1,) = await r.get_props([PropKey("d1", 2, 1)])
    r._reads.clear()
    (pv2,) = await r.get_props([PropKey("d1", 2, 1)])
    assert pv1.source is K.MIIO_LAN
    assert pv2.source is K.CENTRAL_MIPS
async def test_router_stall_success_pops_only_did_and_downgrades_others() -> None:
    bus = EventBus()
    clk = _Clock()
    hub = FakeTransport(K.XIAOMIHUB, bus, reach=("d1", "d2", "d3", "d4"))
    miio = FakeTransport(K.MIIO_LAN, bus, reach=("d1", "d2", "d3", "d4"))
    cfg = RouterConfig(
        hedge_reads=False,
        attempt_timeout=2.0,
        timeout_min_samples=2,
        adaptive_read_timeout=True,
        stall_min_devices=2,
    )
    r = TransportRouter([hub, miio], bus, config=cfg, clock=clk)
    for d in ("d1", "d2", "d3"):
        for _ in range(3):
            r._ostats("xiaomihub", d, "read").add_latency(1.0)
            r._nostats("xiaomihub", "read").add_latency(1.0)
    r._stall["xiaomihub"] = {"d1": (clk(), True), "d2": (clk(), True)}
    assert r.candidates("d4", "read") == [miio, hub]

    # d3 succeeds on xiaomihub -> hub-wide stall clears for d4, while d1/d2 stay stalled
    r._reads.clear()
    await r._attempt(hub, "d3", lambda tr: tr.get_props([PropKey("d3", 2, 1)]), "read")
    assert r.candidates("d4", "read") == [hub, miio]
    assert r.candidates("d1", "read") == [miio, hub]
    assert r.candidates("d2", "read") == [miio, hub]
    assert r._stall["xiaomihub"]["d1"][1] is False
    assert r._stall["xiaomihub"]["d2"][1] is False
def test_router_metrics_prebuckets_open_circuits_and_snapshot_memoizes_stall() -> None:
    bus = EventBus()
    clk = _Clock()
    t1 = FakeTransport(K.XIAOMIHUB, bus, reach=("d1", "d2", "d3"))
    t2 = FakeTransport(K.MIIO_LAN, bus, reach=("d1", "d2", "d3"))
    r = TransportRouter([t1, t2], bus, config=RouterConfig(breaker_failures=1), clock=clk)
    r._breaker(t1, "d1").record_failure()
    r._breaker(t1, "d2").record_failure()
    r._breaker(t2, "d3").record_failure()
    m = r.metrics()
    assert m["xiaomihub"]["open_circuits"] == 2
    assert m["miio_lan"]["open_circuits"] == 1

    calls = 0

    class _SpyStallDict(dict):  # type: ignore[type-arg]
        def get(self, key: Any, default: Any = None) -> Any:
            nonlocal calls
            calls += 1
            return super().get(key, default)

    r._stall = _SpyStallDict({"xiaomihub": {"d1": (clk(), True)}})
    snap = r.snapshot(["d1", "d2", "d3"])
    assert set(snap) == {"d1", "d2", "d3"}
    # Computed at most once per transport across all devices & read/write passes
    assert calls <= 2
# ------------------------------------------------------------------ 2. Hub, SpecLoader, values


def _real_sensor_spec() -> Any:
    return parse_spec({
        "type": "urn:miot-spec-v2:device:sensor:0000A001:test-th:1",
        "description": "TH Sensor",
        "services": [
            {
                "iid": 2,
                "type": "urn:miot-spec-v2:service:switch:0000780C:test-th:1",
                "properties": [
                    {"iid": 1, "type": "urn:miot-spec-v2:property:on:00000006:test-th:1",
                     "format": "bool", "access": ["read", "write", "notify"]},
                ],
            },
            {
                "iid": 3,
                "type": "urn:miot-spec-v2:service:environment:0000780A:test-th:1",
                "properties": [
                    {"iid": 1, "type": "urn:miot-spec-v2:property:temperature:00000020:test-th:1",
                     "format": "float", "access": ["read", "notify"]},
                    {"iid": 2, "type": "urn:miot-spec-v2:property:relative-humidity:0000000C:test-th:1",
                     "format": "float", "access": ["read", "notify"]},
                    {"iid": 3, "type": "urn:miot-spec-v2:property:illumination:0000004E:test-th:1",
                     "format": "float", "access": ["read", "notify"]},
                    {"iid": 4, "type": "urn:miot-spec-v2:property:contact-state:0000007C:test-th:1",
                     "format": "bool", "access": ["read", "notify"]},
                    {"iid": 5, "type": "urn:miot-spec-v2:property:motion-state:0000007D:test-th:1",
                     "format": "bool", "access": ["read", "notify"]},
                    {"iid": 6, "type": "urn:miot-spec-v2:property:no-one-duration:00000090:test-th:1",
                     "format": "uint16", "access": ["read", "notify"]},
                ],
            },
            {
                "iid": 4,
                "type": "urn:miot-spec-v2:service:battery:00007805:test-th:1",
                "properties": [
                    {"iid": 1, "type": "urn:miot-spec-v2:property:battery-level:00000014:test-th:1",
                     "format": "uint8", "access": ["read", "notify"]},
                ],
            },
        ],
    })
def test_hub_devices_mapping_proxy_cached_and_ble_direct_props_bridged() -> None:
    bus = EventBus()
    hub = Hub(bus, SimpleNamespace(), validate=False)
    hub.start()
    try:
        hub.merge_devices(K.MIIO_LAN, [DeviceInfo(did="d1", model="m1")])
        v1 = hub.devices
        assert isinstance(v1, MappingProxyType)
        assert isinstance(v1, Mapping)
        assert hub.devices is v1  # cached without copying on repeated reads
        hub.merge_devices(K.MIIO_LAN, [DeviceInfo(did="d2", model="m2")])
        v2 = hub.devices
        assert v2 is not v1 and set(v2) == {"d1", "d2"}

        # Pre-spec: BleAdapter (2, 1) is stored directly on d_nospec
        bus.publish(PROP, PropValue(PropKey("d_nospec", 2, 1), 19.5, source=K.BLE))
        assert hub.cached_value("d_nospec", 2, 1) == 19.5

        # With real MIoT spec where (2,1) is switch.on and temp is at (3,1):
        # BleAdapter (2..5, *) must bridge semantically without clobbering (2,1)!
        hub.merge_devices(K.BLE, [DeviceInfo(did="d1", model="test.th.1")])
        hub.set_spec("d1", _real_sensor_spec())
        bus.publish(PROP, PropValue(PropKey("d1", 2, 1), True, source=K.MIIO_LAN))
        assert hub.cached_value("d1", 2, 1) is True

        for key, val in (
            ((2, 1), 24.5),   # temp -> (3, 1)
            ((2, 2), 52.0),   # humidity -> (3, 2)
            ((2, 3), 310.0),  # illuminance -> (3, 3)
            ((3, 1), 87),     # battery -> (4, 1)
            ((4, 1), False),  # contact -> (3, 4)
            ((4, 2), True),   # motion -> (3, 5)
            ((5, 1), 120),    # no_motion -> (3, 6)
        ):
            bus.publish(PROP, PropValue(PropKey("d1", *key), val, source="ble"))

        assert hub.cached_value("d1", 2, 1) is True  # unrelated switch.on was NOT clobbered!
        assert hub.cached_value("d1", 3, 1) == 24.5
        assert hub.cached_value("d1", 3, 2) == 52.0
        assert hub.cached_value("d1", 3, 3) == 310.0
        assert hub.cached_value("d1", 4, 1) == 87
        assert hub.cached_value("d1", 3, 4) is False
        assert hub.cached_value("d1", 3, 5) is True
        assert hub.cached_value("d1", 3, 6) == 120
    finally:
        hub.stop()
async def test_hub_write_ts_blocks_stale_poll_and_caches_code_1() -> None:
    bus = EventBus()

    class _RaceRouter:
        def __init__(self) -> None:
            self.read_gate = asyncio.Event()
            self.write_gate = asyncio.Event()
            self.write_code = 0

        async def get_props(self, keys: list[PropKey]) -> list[PropValue]:
            await self.read_gate.wait()
            return [PropValue(k, False, code=0, source=K.MIIO_LAN) for k in keys]

        async def set_props(self, values: list[PropValue]) -> list[PropValue]:
            await self.write_gate.wait()
            return [PropValue(v.key, v.value, code=self.write_code, source=K.CLOUD_HTTP) for v in values]

        async def call_action(self, call: Any) -> dict:
            return {"code": 0}

    router = _RaceRouter()
    hub = Hub(bus, router, validate=False)
    hub.start()
    try:
        key = PropKey("d1", 2, 1)
        # 1. Start background read poll while a write finishes first
        read_task = asyncio.create_task(hub.get_props([key]))
        await asyncio.sleep(0)
        router.write_gate.set()
        await hub.set_props("d1", {(2, 1): True})
        assert hub.cached_value("d1", 2, 1) is True

        # Now stale read completes (< 2.5s after write) -> must NOT revert!
        router.read_gate.set()
        res = await read_task
        assert res[0].value is True
        assert hub.cached_value("d1", 2, 1) is True

        # 2. code == 1 async write cached even if an in-flight read returned mid-write
        router.read_gate.clear()
        router.write_gate.clear()
        router.write_code = 1
        write_task = asyncio.create_task(hub.set_props("d1", {(2, 1): False}))
        await asyncio.sleep(0)
        # Simulate stale read stored directly during dispatch
        hub._store(PropValue(key, True, code=0, source=K.MIIO_LAN), kind="read")
        router.write_gate.set()
        await write_task
        assert hub.cached_value("d1", 2, 1) is False

        # 3. Genuine post-dispatch push DOES win over code == 1 async write
        router.write_gate.clear()
        write_task2 = asyncio.create_task(hub.set_props("d1", {(2, 1): False}))
        await asyncio.sleep(0)
        bus.publish(PROP, PropValue(key, True, code=0, source=K.CENTRAL_MIPS))
        router.write_gate.set()
        await write_task2
        assert hub.cached_value("d1", 2, 1) is True
    finally:
        hub.stop()
async def test_spec_loader_trim_thread_safety_and_icon_and_values(tmp_path: Path) -> None:
    doc = {
        "type": "urn:miot-spec-v2:device:fan:0000A005:x-y:1",
        "services": [{
            "iid": 2,
            "type": "urn:miot-spec-v2:service:fan:00007808:x-y:1",
            "properties": [{
                "iid": 1,
                "type": "urn:miot-spec-v2:property:mode:00000008:x-y:1",
                "format": "uint8",
                "access": ["read", "write"],
                "x-unihome-icon": " mdi:fan ",
                "value-list": [
                    {"value": 0, "description": "10"},
                    {"value": 1, "description": "20"},
                ],
            }],
        }],
    }
    spec = parse_spec(doc)
    prop = spec.prop(2, 1)
    assert prop is not None and prop.icon == "mdi:fan"
    assert coerce_value(prop, "10") == 0
    assert coerce_value(prop, "20") == 1
    assert coerce_value(prop, "1") == 1
    with pytest.raises(SpecValueError):
        coerce_value(prop, "99")

    # trim_caches called from worker thread schedules dict reset on event loop
    (tmp_path / "index.json").write_text('{"fetched_at": 1, "instances": []}', encoding="utf-8")
    loader = SpecLoader(None, tmp_path)
    loader.prime(doc["type"], doc)
    await loader.get(doc["type"])
    loader._trans["u"] = {"zh": {"s:2": "风扇"}}
    loader._model_urn["m"] = doc["type"]

    called_on_loop = await asyncio.to_thread(loader.trim_caches)
    assert called_on_loop == 0
    # Yield to event loop so call_soon_threadsafe executes
    await asyncio.sleep(0)
    assert loader._trans == {}
    assert loader._model_urn == {}
# ------------------------------------------------------------------ 3. Haier LAN


async def test_haier_synthesizes_spec_primes_loader_and_transport_fixes() -> None:
    loader = SpecLoader(None)
    bus = EventBus()
    plat = HaierPlatform()
    spec_entry = plat.transports()[0]
    tr = spec_entry.factory(bus, {"host": "127.0.0.1", "mac": "aabbcc", "timeout": 1.0}, {"spec_loader": loader})
    assert isinstance(tr, HaierLanTransport)
    assert tr.read_batch == 64
    assert LHPA200_PROFILE.urn == "urn:miot-spec-v2:device:water-heater:0000A02A:haier-lhpa200-1-0hu1:1"
    assert loader.cached(LHPA200_PROFILE.urn) is not None

    # Verify entities build cleanly without spec_missing
    spec = parse_spec(profile_spec_doc(LHPA200_PROFILE))
    ents = build_entities(spec, LHPA200_PROFILE.model)
    assert any(e.platform is EntityPlatform.WATER_HEATER for e in ents)

    # Check bool-safe clamping and max_value == 0.0 clamping
    assert hasattr(tr._devs["haier:aabbcc"], "lock")
    assert tr._devs["haier:aabbcc"].info.urn == LHPA200_PROFILE.urn
    assert tr._devs["haier:aabbcc"].info.extra.get("manufacturer") == "Haier"

    # Server test for Events origin, no PROP on get_props, and clamping
    state = {"power": True, "target_temp": 45.0, "current_temp": 42.0}

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        buf = bytearray()
        try:
            while True:
                chunk = await reader.read(4096)
                if not chunk:
                    break
                buf.extend(chunk)
                frame, used = unpack_frame(bytes(buf))
                del buf[:used]
                body = decode_json_payload(frame)
                if frame.msg_type == MSG_HELLO:
                    rsp = pack_frame(frame.seq, MSG_HELLO_ACK, {"model": "LHPA200-1.0HU1", "mac": "aabbcc"})
                elif frame.msg_type == MSG_STATUS_REQ:
                    rsp = pack_frame(frame.seq, MSG_STATUS_RSP, {"attrs": state})
                elif frame.msg_type == MSG_SET_REQ:
                    state.update(body.get("attrs") or {})
                    rsp = pack_frame(frame.seq, MSG_SET_RSP, {"ok": True})
                else:
                    continue
                writer.write(rsp)
                await writer.drain()
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        cfg = HaierLanConfig(host="127.0.0.1", port=port, mac="aabbcc", timeout=1.0)
        tr2 = HaierLanTransport(bus, [cfg], spec_loader=loader)
        devs_ev: list[Any] = []
        avail_ev: list[Any] = []
        props_ev: list[Any] = []
        bus.subscribe(DEVICES, devs_ev.append)
        bus.subscribe(AVAILABILITY, avail_ev.append)
        bus.subscribe(PROP, props_ev.append)
        await tr2.start()
        assert isinstance(devs_ev[-1], DevicesEvent) and devs_ev[-1].origin is tr2
        pvs = await tr2.get_props([PropKey("haier:aabbcc", 2, 3), PropKey("haier:aabbcc", 2, 4)])
        assert [p.value for p in pvs] == [45.0, 42.0]
        assert props_ev == []  # get_props does NOT publish redundant PROP
        assert isinstance(avail_ev[-1], AvailEvent) and avail_ev[-1].origin is tr2

        # Bool-safe and max_value==0 clamping test
        with patch("unihome.platforms.haier.transport.profile_for") as mock_pf:
            from unihome.platforms.haier.profiles import HaierAttrSpec, HaierProfile

            zero_max = HaierProfile(
                model="TEST-ZERO",
                title="T",
                category="water_heater",
                attrs=(
                    HaierAttrSpec("offset", "Offset", "number", min_value=-10.0, max_value=0.0, writable=True),
                    HaierAttrSpec("flag", "Flag", "switch", min_value=0.0, max_value=1.0, writable=True),
                ),
            )
            mock_pf.return_value = zero_max
            sent: list[dict[str, Any]] = []
            cli = HaierLanClient(cfg)

            async def fake_ex(_mt: int, payload: dict[str, Any], *, expect: int) -> dict[str, Any]:
                sent.append(payload)
                return {"ok": True}

            cli._exchange = fake_ex  # type: ignore[method-assign]
            await cli.set_property("offset", 5.0)
            await cli.set_property("flag", True)
            assert sent[0]["attrs"]["offset"] == 0.0
            assert sent[1]["attrs"]["flag"] is True
        await tr2.stop()
    finally:
        server.close()
        await server.wait_closed()
# ------------------------------------------------------------------ 4. ZhongHong, Aqara, ESPHome, SGCC, AI, Blocking-I/O


async def test_zhonghong_tcp_gw0_fallback_signed_temp_empty_query_and_row() -> None:
    # Negative signed int8 room temperature & fault sentinels
    assert zh_conv.status_values(zh_proto.UnitStatus(1, 1, True, 22, 0x08, 0x01, 251, 0))[zh_conv.ROOM] == -5.0
    assert zh_conv.status_values(zh_proto.UnitStatus(1, 1, True, 22, 0x08, 0x01, 0x80, 0))[zh_conv.ROOM] is None

    # TCP gateway running on gateway_addr=0 while client configured for gateway_addr=1
    class _StrictTcpGateway(FakeGateway):
        async def _handle(self, req: bytes, writer: asyncio.StreamWriter) -> None:
            if req[0] != self.gw:
                return
            await super()._handle(req, writer)

    gw = _StrictTcpGateway([FakeUnit(1, 1, on=1, target=24, mode=0x08, fan=0x02, room=251)], gw=0)
    await gw.start()
    bus = EventBus()
    try:
        t = ZhongHongTransport(
            bus,
            ZhongHongConfig(host="127.0.0.1", port=gw.port, gateway_addr=1, transport="tcp",
                            connect_timeout=1.0, probe_timeout=0.3, ack_timeout=0.5),
            units=[(1, 2, "Predeclared")],
        )
        await t.start()
        for _ in range(100):
            if t.client.connected and (1, 1) in t._units and t._units[(1, 1)].values:
                break
            await asyncio.sleep(0.02)
        assert t.client.active_gateway == 0
        assert t._units[(1, 1)].values[zh_conv.ROOM] == -5.0

        # Empty cache unit -> query_unit called and -4001 returned
        did12 = zh_conv.make_did("127.0.0.1_1", 1, 2)
        res = await t.get_props([PropKey(did12, *zh_conv.ON)])
        assert res[0].code == CODE_NO_DATA == -4001
        for _ in range(50):
            if any(len(f) == 7 and f[0] == 0 and f[1] == zh_proto.FN_STATUS and f[2] == zh_proto.ST_ONE
                   for f in gw.received):
                break
            await asyncio.sleep(0.01)
        assert any(
            len(f) == 7 and f[0] == 0 and f[1] == zh_proto.FN_STATUS and f[2] == zh_proto.ST_ONE
            for f in gw.received
        )

        # zhonghong_hub_row ignores non-zhonghong transports with .snapshot()
        from custom_components.unihome.ecosystems.aqara import zhonghong_hub_row

        other = SimpleNamespace(
            health=SimpleNamespace(instance_id="xiaomihub:127.0.0.1:1883"),
            snapshot=lambda: {"host": "wrong", "units": 99},
        )
        row = zhonghong_hub_row({}, [], [other, t])
        assert row["host"] == "127.0.0.1"
        assert row["units"] == len(t._units)
        await t.stop()
    finally:
        await gw.stop()
async def test_aqara_republishes_devices_when_sleepy_child_learns_model() -> None:
    bus = EventBus()
    hub = FakeLanHub(proto="1")
    cat = build_aqara_catalog()
    conv = LumiLanConverter(lan_model_index(cat))
    cfg = AqaraLanConfig(host=HUB_IP, password=FAKE_PASSWORD, proto="1", timeout=0.3)
    tr = AqaraLanTransport(bus, cfg, converter=conv, sock=hub)

    devs_events: list[Any] = []
    bus.subscribe(DEVICES, devs_events.append)
    await tr.start()
    initial_count = len(devs_events)
    assert initial_count == 1

    # Register sleepy child with empty model initially after start
    tr._register("sleepy1", None)
    assert len(devs_events) == 2
    assert tr.devices["lumi.sleepy1"].model == ""

    # Sleepy child wakes and sends report with model="magnet" -> "" -> "lumi.sensor_magnet"
    hub.push({"cmd": "report", "model": "magnet", "sid": "sleepy1", "data": '{"status":"open"}'})
    assert tr.devices["lumi.sleepy1"].model == "lumi.sensor_magnet"
    assert len(devs_events) == 3
    assert isinstance(devs_events[-1], DevicesEvent) and devs_events[-1].origin is tr
    assert devs_events[-1][1][0].did == "lumi.sleepy1"
    await tr.stop()
async def test_esphome_bridge_defers_update_until_mac_and_manager_awaits_event() -> None:
    from custom_components.unihome.bridges.esphome import EspHomeHaBridge

    class _Client:
        def __init__(self, spec: EspHomeNodeSpec) -> None:
            self.connected = False

        async def connect(self, login: bool = True) -> None:
            self.connected = True

        async def disconnect(self) -> None:
            self.connected = False

        async def device_info(self) -> Any:
            return SimpleNamespace(
                name="n1", friendly_name="Node 1", mac_address="aa:bb:cc:dd:ee:01",
                esphome_version="2026.1", compilation_time="", model="esp32",
                manufacturer="Espressif", project_name="", project_version="",
                suggested_area="", bluetooth_proxy_feature_flags=0,
            )

        async def list_entities_services(self):
            return [], []

        def subscribe_states(self, cb):
            return lambda: None

    mgr = EspHomeManager(persistent=True, client_factory=_Client, reconnect_retry_s=0.05)
    mgr.set_specs([EspHomeNodeSpec(node_id="n1", name="n1", friendly_name="Node 1", host="192.0.2.50", mac="")])
    bridge = EspHomeHaBridge(SimpleNamespace(esphome=mgr))
    added: list[Any] = []
    bridge.register_platform("update", added.extend)
    # No MAC yet -> UniHomeEspUpdate MUST be deferred (no orphan esphome:n1 device)
    assert added == []

    # Simulate stalled persistent node restart via connect() awaiting connected_event
    await mgr.start_persistent()
    await mgr.connect("n1")
    rt = mgr._nodes["n1"]
    rt.connected = False
    rt.client.connected = False
    rt.connected_event.clear()
    snap = await mgr.connect("n1")
    assert snap["connected"] is True and snap["mac"] == "AA:BB:CC:DD:EE:01"
    assert len(added) == 1
    assert added[0].unique_id == "esphome:AA:BB:CC:DD:EE:01:update:firmware"
    bridge.close()
    await mgr.async_close()
def test_sgcc_hub_uses_statistic_id_helpers_with_value_error_fallback(tmp_path: Path) -> None:
    from custom_components.unihome.ecosystems.sgcc_hub import SgccHub

    hub = SgccHub(SimpleNamespace(config=None), SimpleNamespace(option=lambda k: {"enabled": True, "account": "13800001111"} if k == "sgcc" else {}), data_dir=tmp_path)
    hub._store.upsert_account("u_12345", meta={"org_name": "SGCC"}, balance={}, months=[], daily=[], synced_at=1.0)
    payload = hub.status_payload()
    row = payload["accounts"][0]
    assert row["statistic_usage_id"] == "sgcc:electricity_usage_12345"
    assert row["statistic_cost_id"] == "sgcc:electricity_cost_12345"

    with patch("custom_components.unihome.ecosystems.sgcc_hub.usage_statistic_id", side_effect=ValueError("no digits")), \
         patch("custom_components.unihome.ecosystems.sgcc_hub.cost_statistic_id", side_effect=ValueError("no digits")):
        payload2 = hub.status_payload()
        assert payload2["accounts"][0]["statistic_usage_id"] == "sgcc:electricity_usage_u_12345"
        assert payload2["accounts"][0]["statistic_cost_id"] == "sgcc:electricity_cost_u_12345"
async def test_ai_rules_deferred_at_boot_reindex_on_spec_and_steward_ensure_ready() -> None:
    from custom_components.unihome.ai.control import AiManager

    bus = EventBus()
    spec = parse_spec({
        "type": "urn:miot-spec-v2:device:light:0000A001:x-y:1",
        "services": [{
            "iid": 2,
            "type": "urn:miot-spec-v2:service:light:00007802:x-y:1",
            "properties": [
                {"iid": 1, "type": "urn:miot-spec-v2:property:on:00000006:x-y:1",
                 "format": "bool", "access": ["read", "write", "notify"]},
            ],
        }],
    })
    # Unit test: RuleBook.load() preserves status="enabled" when catalog is empty
    writes: list[Any] = []

    class _FakeHub:
        def __init__(self) -> None:
            self.spec_attached = False
            self.values: dict[PropKey, Any] = {}

        def cached(self, k: PropKey) -> Any:
            return PropValue(k, self.values[k]) if k in self.values else None

        async def set_props(self, did: str, values: dict[tuple[int, int], Any], *, clamp: bool = False) -> list[PropValue]:
            writes.append((did, values))
            return [PropValue(PropKey(did, s, p), v) for (s, p), v in values.items()]

        def catalog(self) -> Catalog:
            if not self.spec_attached:
                return build_catalog([])
            return build_catalog([device_from_spec("1001", "Lamp", spec)])

    fh = _FakeHub()
    ex = Executor(fh, cooldown_s=0, rate_per_min=100)
    engine = RuleEngine(ex, fh.catalog, read=lambda d, s, p: fh.values.get(PropKey(d, s, p)),
                        now_local=lambda: dt.datetime(2026, 12, 3, 12, 0, 0))
    book = RuleBook(engine, fh.catalog)
    stored_rule = [{
        "id": "r1",
        "name": "Auto",
        "text": "auto",
        "status": "enabled",
        "error": "",
        "triggers": [{"type": "state", "device": "1001", "prop": "light.on", "op": "changed"}],
        "conditions": [],
        "actions": [{"device": "1001", "prop": "light.on", "value": False}],
        "cooldown_s": 10,
        "max_per_hour": 10,
    }]
    book.load(stored_rule)
    assert book.get("r1")["status"] == "enabled"

    # Now spec arrives and book.reindex() indexes the rule
    fh.spec_attached = True
    book.reindex()
    fh.values[PropKey("1001", 2, 1)] = False
    engine._last[("1001", 2, 1)] = False
    engine.on_prop("1001", 2, 1, True)
    await engine.drain()
    assert writes == [("1001", {(2, 1): False})]

    # AiManager._steward_run calls ensure_ready() and Hub.on_spec triggers reindex
    hub = Hub(bus, SimpleNamespace(get_props=lambda k: [], set_props=lambda v: [], call_action=lambda c: {}), validate=False)
    hub.start()
    hub.merge_devices(K.XIAOMIHUB, [DeviceInfo(did="1001", model="x.light.1", name="Lamp")])
    entry = SimpleNamespace(
        entry_id="e1",
        options={
            "ai": {"enabled": True, "allowed": ["1001"], "steward": True},
            "ai_rules": stored_rule,
        },
    )
    rt = SimpleNamespace(
        hub=hub, bus=bus, entry=entry, language="en", excluded=set(),
        _reg_lookups=lambda: (None, None),
        _reg_name_and_room=lambda did, info, **_kw: (info.name or did, ""),
        panel_push=lambda *_a: None,
    )
    hass = SimpleNamespace(loop=asyncio.get_running_loop(), data={"unihome": {}})
    mgr = AiManager(hass, rt)
    mgr.start()
    try:
        assert mgr.book.get("r1")["status"] == "enabled"
        hub.set_spec("1001", spec)
        assert ("1001", 2, 1) in mgr.engine._watch

        ensure_called = []

        async def spy_ready() -> None:
            ensure_called.append(1)

        async def fake_run_once() -> dict[str, Any]:
            return {}

        mgr.ensure_ready = spy_ready  # type: ignore[method-assign]
        mgr.steward.run_once = fake_run_once  # type: ignore[method-assign]
        await mgr._steward_run()
        assert ensure_called == [1]
    finally:
        await mgr.async_stop()
        hub.stop()


async def test_blocking_io_offloads_ssl_and_diagnostics_and_mqtt(tmp_path: Path) -> None:
    # 1. ecosystems._http_get_probe uses ssl_util.get_default_context() when present
    from custom_components.unihome import ecosystems as eco

    fake_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ssl_mod = SimpleNamespace(get_default_context=lambda: fake_ctx)
    util_mod = SimpleNamespace(ssl=ssl_mod)
    got_ssl: list[Any] = []

    class _FakeWriter:
        def write(self, data: bytes) -> None:
            pass

        async def drain(self) -> None:
            pass

        def close(self) -> None:
            pass

        async def wait_closed(self) -> None:
            pass

    class _FakeReader:
        async def read(self, n: int) -> bytes:
            return b"HTTP/1.1 200 OK\r\n\r\nok"

    async def fake_open(host: str, port: int, *, ssl: Any = None):
        got_ssl.append(ssl)
        return _FakeReader(), _FakeWriter()

    with patch.dict(sys.modules, {"homeassistant.util": util_mod, "homeassistant.util.ssl": ssl_mod}), \
         patch("asyncio.open_connection", side_effect=fake_open):
        res = await eco._http_get_probe("https://example.local:8443/state")
        assert res["reachable"] is True and got_ssl == [fake_ctx]

    # 2. diagnostics skips executor I/O under .rodata, and offloads _customizes when fallback cache is cold
    from custom_components.unihome.diagnostics import async_get_device_diagnostics

    customizes_store.clear_shipped_cache()
    assert customizes_store._shipped.cache_info().currsize == 0
    exec_calls: list[Any] = []

    async def fake_exec(fn: Any, *args: Any) -> Any:
        exec_calls.append(fn)
        return fn(*args)

    spec = parse_spec({
        "type": "urn:miot-spec-v2:device:light:0000A001:x-y:1",
        "services": [],
    })
    info = DeviceInfo(did="1001", model="fake.light.v1", name="Lamp")
    rt = SimpleNamespace(
        hub=SimpleNamespace(
            device=lambda d: info if d == "1001" else None,
            spec_for=lambda d: spec,
            sources=lambda d: set(),
            spec_errors={},
            state=lambda d: {},
        ),
        manager=SimpleNamespace(by_device={}, entity_rows=lambda d: []),
        route=lambda d: {},
        path_metrics=lambda d: {},
    )
    hass = SimpleNamespace(async_add_executor_job=fake_exec)
    entry = SimpleNamespace(runtime_data=rt)
    dev = SimpleNamespace(identifiers={("unihome", "1001")})
    diag = await async_get_device_diagnostics(hass, entry, dev)
    assert len(exec_calls) == 0 and "customizes" in diag

    with patch.object(customizes_store, "_use_rodata", return_value=False):
        customizes_store.clear_shipped_cache()
        diag = await async_get_device_diagnostics(hass, entry, dev)
        assert len(exec_calls) == 1 and "customizes" in diag

    # 3. daemon/mqtt.py offloads _make_ssl via asyncio.to_thread
    from unihome.daemon.mqtt import MqttClient
    from unihome.net import mqtt as net_mqtt

    client = MqttClient("127.0.0.1", tls=True)
    threads_called: list[str] = []

    async def spy_to_thread(fn: Any, *args: Any, **kwargs: Any) -> Any:
        threads_called.append(fn.__name__)
        return fn(*args, **kwargs)

    async def noop_connect(self: Any) -> None:
        return None

    with patch("unihome.daemon.mqtt.asyncio.to_thread", side_effect=spy_to_thread), \
         patch.object(net_mqtt.MqttClient, "_connect_once", noop_connect):
        await client._connect_once()
    assert threads_called == ["_make_ssl"]
