"""ZhongHong wiring: registry, platforms option, panel settings, stack -> hub -> climate."""
from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path

import pytest

from unihome.core.bus import EventBus
from unihome.core.entities import Platform as EP
from unihome.core.spec import SpecLoader
from unihome.core.types import PropKey
from unihome.platforms import build_platform_transports, default_registry
from unihome.platforms.zhonghong import (
    ZhongHongTransport,
    entry_platform_options,
    platform,
)
from unihome.platforms.zhonghong import converter as C
from unihome.stack import Providers, StackParts, build_stack

from .fake_gateway import FakeGateway, FakeUdpGateway, FakeUnit

PKG = Path(__file__).resolve().parents[2] / "unihome" / "platforms" / "zhonghong"


async def until(cond, timeout: float = 3.0) -> None:
    end = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > end:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.01)


def test_builtin_registry_has_zhonghong_without_discovery() -> None:
    reg = default_registry(entry_points=lambda group: [])
    assert "zhonghong" in reg.names()
    p = reg.get("zhonghong")
    assert p.discovery() == ()                      # never scans the LAN
    d = p.describe()
    assert [t["name"] for t in d["transports"]] == ["udp", "tcp"]
    assert all(t["push"] is True for t in d["transports"])
    assert reg.converter_for(C.MODEL) is not None


def test_builder_needs_a_host_and_validates() -> None:
    reg = default_registry(entry_points=lambda group: [])
    rep = build_platform_transports(reg, {"zhonghong": {"transports": {"udp": [{}]}}}, EventBus())
    assert rep.transports == [] and "missing host" in rep.skipped[0]
    rep = build_platform_transports(
        reg, {"zhonghong": {"transports": {"tcp": [{"host": "192.0.2.9", "port": 70000}]}}},
        EventBus())
    assert rep.transports == [] and "out of range" in rep.errors[0]
    loader = SpecLoader(None)
    rep = build_platform_transports(
        reg, {"zhonghong": {"transports": {"tcp": [{"host": " 192.0.2.9 ", "gateway_addr": 2,
                                                   "units": ["1-1", {"outdoor": 1, "indoor": 2,
                                                                     "name": "卧室空调"},
                                                             {"outdoor": 1, "indoor": 3,
                                                              "name": "Unit 3", "room": "书房"},
                                                             "x", {"outdoor": "a"}],
                                                   "probe_interval": 90}]}}},
        EventBus(), {"spec_loader": loader})
    (bt,) = rep.transports
    t = bt.transport
    assert isinstance(t, ZhongHongTransport)
    assert (t.cfg.host, t.cfg.port, t.cfg.gateway_addr, t.cfg.transport, t.cfg.probe_interval) == (
        "192.0.2.9", 9999, 2, "tcp", 90.0)
    assert sorted(t._units) == [(1, 1), (1, 2), (1, 3)]
    assert t._units[(1, 1)].info.extra == {"zhonghong_addr": "1-1", "manufacturer": "ZhongHong"}
    assert t._units[(1, 2)].info.name == "卧室空调" and t._units[(1, 2)].info.extra.get("room") == "卧室"
    assert t._units[(1, 3)].info.extra.get("room") == "书房"
    assert t._spec_loader is loader

    rep_udp = build_platform_transports(
        reg,
        {"zhonghong": {"transports": {"udp": [{"host": "192.0.2.9", "poll_interval": 1.5}]}}},
        EventBus(),
    )
    (bt_udp,) = rep_udp.transports
    tu = bt_udp.transport
    assert (tu.cfg.host, tu.cfg.port, tu.cfg.gateway_addr, tu.cfg.transport,
            tu.cfg.poll_interval) == ("192.0.2.9", 43708, 0, "udp", 1.5)


def test_entry_options_off_unless_host() -> None:
    assert entry_platform_options({}) is None
    assert entry_platform_options({"zhonghong": {"host": ""}}) is None
    assert entry_platform_options({"zhonghong": {"host": "192.0.2.9", "enabled": False}}) is None
    assert entry_platform_options({"zhonghong": {"host": "192.0.2.9"}}) == {
        "enabled": True,
        "transports": {"udp": [{"host": "192.0.2.9", "port": 43708, "gateway_addr": 0}]}}
    assert entry_platform_options({"zhonghong": {"host": "192.0.2.9", "transport": "tcp"}}) == {
        "enabled": True,
        "transports": {"tcp": [{"host": "192.0.2.9", "port": 9999, "gateway_addr": 1}]}}


def test_ha_platform_options_add_zhonghong_only_with_a_host() -> None:
    from custom_components.unihome.ecosystems.aqara import platform_options

    assert "zhonghong" not in platform_options({})
    assert "zhonghong" not in platform_options({"zhonghong": {"enabled": True, "host": ""}})
    out = platform_options({"zhonghong": {"host": "192.0.2.9"}})
    assert out["zhonghong"]["transports"]["udp"] == [
        {"host": "192.0.2.9", "port": 43708, "gateway_addr": 0}]
    out_tcp = platform_options(
        {"zhonghong": {"host": "192.0.2.9", "transport": "tcp", "port": 9998, "gateway_addr": 3}}
    )
    assert out_tcp["zhonghong"]["transports"]["tcp"] == [
        {"host": "192.0.2.9", "port": 9998, "gateway_addr": 3}]
    raw = {"zhonghong": {"enabled": True, "transports": {}}}
    assert platform_options(
        {"platforms": raw, "zhonghong": {"host": "192.0.2.9"}}
    )["zhonghong"] == raw["zhonghong"]             # hand-written raw options win


def test_panel_settings_section_round_trip_and_validation() -> None:
    from custom_components.unihome.core import settings as S

    fields = [f for f in S.schema() if f["section"] == "zhonghong"]
    assert [f["key"] for f in fields] == [
        "zhonghong_enabled",
        "zhonghong_host",
        "zhonghong_transport",
        "zhonghong_port",
        "zhonghong_gateway_addr",
    ]
    assert fields[0]["section_label"]["zh"] == "中弘/中宏中央空调网关"
    assert fields[0]["label"]["zh"] == "启用中弘/中宏中央空调网关"
    assert {f["key"]: f["default"] for f in fields} == {
        "zhonghong_enabled": True,
        "zhonghong_host": "",
        "zhonghong_transport": "udp",
        "zhonghong_port": 0,
        "zhonghong_gateway_addr": 0,
    }
    flat = S.flat_options({})
    assert (flat["zhonghong_host"], flat["zhonghong_transport"], flat["zhonghong_port"],
            flat["zhonghong_gateway_addr"]) == ("", "udp", 0, 0)
    stored = S.apply_flat({"zhonghong_host": " 192.0.2.9 ", "zhonghong_transport": "tcp",
                           "zhonghong_port": 9998, "zhonghong_gateway_addr": 2}, {})
    assert stored["zhonghong"] == {
        "host": "192.0.2.9", "transport": "tcp", "port": 9998, "gateway_addr": 2}
    stored = S.apply_flat({"zhonghong_enabled": False}, stored)
    flat = S.flat_options(stored)
    assert (flat["zhonghong_enabled"], flat["zhonghong_host"], flat["zhonghong_transport"],
            flat["zhonghong_port"], flat["zhonghong_gateway_addr"]) == (
        False, "192.0.2.9", "tcp", 9998, 2)
    bad_stored = {"zhonghong": {"transport": "weird", "port": "bad", "gateway_addr": 999}}
    assert S.flat_options(bad_stored)["zhonghong_port"] == 0
    assert S.flat_options(bad_stored)["zhonghong_transport"] == "udp"
    for bad in ({"zhonghong_host": "bad host!"}, {"zhonghong_host": 5}, {"zhonghong_port": -1},
                {"zhonghong_port": True}, {"zhonghong_gateway_addr": 256},
                {"zhonghong_transport": "serial"}, {"zhonghong_enabled": "yes"}):
        with pytest.raises(S.SettingsError):
            S.apply_flat(bad, {})


def test_zhonghong_hub_row_merges_options_and_live_transport() -> None:
    from types import SimpleNamespace

    from custom_components.unihome.ecosystems.aqara import zhonghong_hub_row
    from unihome.platforms.zhonghong import ZhongHongConfig

    assert zhonghong_hub_row({}, []) == {
        "enabled": True,
        "host": "",
        "transport": "udp",
        "port": 0,
        "eff_port": 43708,
        "gateway_addr": 0,
        "state": "idle",
        "connected": False,
        "rtt_ms": None,
        "units": 0,
    }
    assert zhonghong_hub_row(
        {"zhonghong": {"enabled": False, "host": "192.0.2.9", "transport": "tcp"}}, []
    ) == {
        "enabled": False,
        "host": "192.0.2.9",
        "transport": "tcp",
        "port": 0,
        "eff_port": 9999,
        "gateway_addr": 0,
        "state": "disabled",
        "connected": False,
        "rtt_ms": None,
        "units": 0,
    }

    bus = EventBus()
    tr = ZhongHongTransport(
        bus,
        ZhongHongConfig(host="192.0.2.9", port=43708, gateway_addr=0, transport="udp"),
        units=[(1, 1, "客厅空调"), (1, 2, "主卧空调", "主卧")],
    )
    tr.health.state = "connected"
    tr.health.connected = True
    tr.health.rtt_ms_ewma = 0.84
    row = zhonghong_hub_row(
        {"zhonghong": {"host": "192.0.2.9", "transport": "udp"}},
        [{"platform": "zhonghong", "transport": "udp", "host": "192.0.2.9"}],
        [tr],
    )
    assert row == {
        "enabled": True,
        "host": "192.0.2.9",
        "transport": "udp",
        "port": 0,
        "eff_port": 43708,
        "gateway_addr": 0,
        "state": "connected",
        "connected": True,
        "rtt_ms": 0.84,
        "units": 2,
    }

    stub = SimpleNamespace(
        snapshot=lambda: {
            "host": "192.0.2.10",
            "port": 9998,
            "transport": "tcp",
            "connected": True,
            "rtt_ms": 1.25,
            "units": 5,
        }
    )
    assert zhonghong_hub_row({}, [], [("zhonghong:192.0.2.10:9998", stub)])["units"] == 5


def test_package_has_no_lan_address_or_scanner() -> None:
    src = "\n".join(p.read_text(encoding="utf-8") for p in PKG.glob("*.py"))
    assert not re.search(r"\b192\.168\.", src)
    for word in ("broadcast", "SO_BROADCAST", "ip_network", "hosts()"):
        assert word not in src
    assert platform.discovery() == ()


async def test_stack_hub_builds_climate_entities_over_udp_and_tcp() -> None:
    fake_udp = await FakeUdpGateway(
        [FakeUnit(1, 1, on=1, target=25, mode=0x00, fan=0x00, room=26)], gw=0
    ).start()

    async def closed(host, port, timeout):
        return False

    loader = SpecLoader(None)
    opts = {"platforms": {"zhonghong": {"transports": {"udp": [
        {"host": "127.0.0.1", "port": fake_udp.port, "poll_interval": 0.1}]}}}}
    st = await build_stack(opts, EventBus(),
                           Providers(probe=closed, socket_present=lambda p: False,
                                     spec_loader=loader),
                           parts=StackParts(ble_factory=lambda *a: None))
    try:
        assert [(r["platform"], r["transport"]) for r in st.platforms] == [("zhonghong", "udp")]
        await st.start()
        did = C.make_did("127.0.0.1_0", 1, 1)
        await until(lambda: st.hub.device(did) is not None and st.hub.cached(
            PropKey(did, *C.TARGET)) is not None)
        ents = await st.hub.entities(did)
        assert [e.platform for e in ents if e.platform == EP.CLIMATE] == [EP.CLIMATE]
        assert await st.hub.get(did, *C.FAN, max_age=60) == 0x00
        await st.hub.set(did, *C.FAN, 0x06)
        await until(lambda: fake_udp.units[(1, 1)].fan == 0x06)
        assert st.hub.cached(PropKey(did, *C.FAN)).value == 0x06
    finally:
        await st.stop()
        await fake_udp.stop()

    fake_tcp = await FakeGateway(
        [FakeUnit(1, 1, on=1, target=21, mode=0x08, fan=0x01, room=18)]
    ).start()
    opts_tcp = {"platforms": {"zhonghong": {"transports": {"tcp": [
        {"host": "127.0.0.1", "port": fake_tcp.port}]}}}}
    st_tcp = await build_stack(opts_tcp, EventBus(),
                               Providers(probe=closed, socket_present=lambda p: False,
                                         spec_loader=loader),
                               parts=StackParts(ble_factory=lambda *a: None))
    try:
        assert [(r["platform"], r["transport"]) for r in st_tcp.platforms] == [("zhonghong", "tcp")]
        await st_tcp.start()
        did_tcp = C.make_did("127.0.0.1_1", 1, 1)
        await until(lambda: st_tcp.hub.device(did_tcp) is not None and st_tcp.hub.cached(
            PropKey(did_tcp, *C.TARGET)) is not None)
        await st_tcp.hub.set(did_tcp, *C.MODE, 0x01)
        await until(lambda: fake_tcp.units[(1, 1)].mode == 0x01)
        assert fake_tcp.max_live == 1
    finally:
        await st_tcp.stop()
        await fake_tcp.stop()
