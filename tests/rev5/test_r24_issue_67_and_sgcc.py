"""Regression tests for GitHub Issue #67, Hassbian #110 SGCC tariffs/history, and mobile CSS."""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT / "tests" / "ha" / "stubs"), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from homeassistant.components.alarm_control_panel import AlarmControlPanelEntityFeature  # noqa: E402
from homeassistant.const import EntityCategory  # noqa: E402

from custom_components.unihome.alarm_control_panel import UniHomeAlarm  # noqa: E402
from custom_components.unihome.binary_sensor import UniHomeGatewayConnectivity  # noqa: E402
from custom_components.unihome.entity import EntityManager  # noqa: E402
from custom_components.unihome.event import resolve_event_type  # noqa: E402
from custom_components.unihome.runtime import UniHomeRuntime  # noqa: E402
from custom_components.unihome.sensor import UniHomeCloudStatSensor  # noqa: E402
from custom_components.unihome.ecosystems.sgcc_hub import SgccHub  # noqa: E402
from custom_components.unihome.ecosystems.sgcc_sensor import SgccSensorBridge  # noqa: E402
from unihome.core.bus import EVENT, EventBus  # noqa: E402
from unihome.core.customizes.apply import build_entities_for_model  # noqa: E402
from unihome.core.customizes.spec_patch import load_patches  # noqa: E402
from unihome.core.entities import EntityDesc, Platform, PropRef  # noqa: E402
from unihome.core.hub import Hub  # noqa: E402
from unihome.router.router import TransportRouter  # noqa: E402
from unihome.core.spec import parse_spec  # noqa: E402
from unihome.core.types import DeviceInfo, PropKey, PropValue, TransportKind  # noqa: E402
from unihome.core.values import decode_value  # noqa: E402
from unihome.platforms.sgcc.tariff import (  # noqa: E402
    ZJ_RESIDENT_TOU,
    month_status,
    select_tariff,
)
from unihome.transports.gateway_root.mqtt_bridge import (  # noqa: E402
    GatewayRootConfig,
    GatewayRootTransport,
    MqttBridge,
)


class _FakeMqttClient:
    def __init__(self) -> None:
        self._cb = None
        self.published: list[tuple[str, bytes]] = []

    def on_message(self, cb) -> None:
        self._cb = cb

    def on_close(self, cb) -> None:
        self._close = cb

    async def connect(self) -> None:
        return None

    async def disconnect(self) -> None:
        return None

    async def subscribe(self, topics) -> None:
        return None

    async def publish(self, topic: str, payload: bytes) -> None:
        self.published.append((topic, payload))


@pytest.mark.asyncio
async def test_switch_v2_zigbee_click_reaches_click_entity_with_dedup() -> None:
    bus = EventBus()
    dev = DeviceInfo(
        did="lumi.158d0001234567",
        model="lumi.sensor_switch.v2",
        name="Wireless Switch",
        protocol="zigbee",
    )
    cfg = GatewayRootConfig(devices=[dev], gateway_did="gw1")
    now = [100.0]
    bridge = MqttBridge(bus, _FakeMqttClient(), cfg)
    bridge.clock = lambda: now[0]

    events: list[Any] = []
    bus.subscribe(EVENT, events.append)

    zigbee_click = json.dumps({
        "cmd": "report",
        "did": dev.did,
        "params": [{"res_name": "13.1.85", "value": 1}],
    }).encode()
    miio_click = json.dumps({
        "method": "event.click",
        "did": dev.did,
    }).encode()

    # Both zigbee/send and miio/report fire for one physical press -> (2, 1) fires once
    bridge._on_message("zigbee/send", zigbee_click)
    bridge._on_message("miio/report", miio_click)
    miot_clicks = [e for e in events if (e.siid, e.eiid) == (2, 1)]
    assert len(miot_clicks) == 1

    # Verify UniHomeEvent matches both (2, 1) and single alias on a switch entity
    switch_desc = EntityDesc(
        platform=Platform.EVENT,
        key="event_2_1",
        name="Click",
        siid=2,
        events={"event": PropRef(2, 1)},  # EventRef compatible shape via siid/eiid checked below
        options={"event_type": "click", "event_types": ["click"]},
    )
    from unihome.core.entities import EventRef

    switch_desc.events = {"event": EventRef(2, 1)}
    assert resolve_event_type(switch_desc, miot_clicks[0]) == "click"

    # A second physical click 2s later fires again (even via zigbee/send alone)
    now[0] = 102.0
    bridge._on_message("zigbee/send", zigbee_click)
    assert len([e for e in events if (e.siid, e.eiid) == (2, 1)]) == 2

    # If miio/report arrives first and zigbee/send echoes 100ms later, still deduplicated
    now[0] = 110.0
    bridge._on_message("miio/report", miio_click)
    now[0] = 110.1
    bridge._on_message("zigbee/send", zigbee_click)
    assert len([e for e in events if (e.siid, e.eiid) == (2, 1)]) == 3


@pytest.mark.asyncio
async def test_zigbee_battery_entity_created_with_and_without_urn() -> None:
    models = (
        ("lumi.158d0001000001", "lumi.sensor_motion.v2"),
        ("lumi.158d0001000002", "lumi.sensor_switch.v2"),
        ("lumi.158d0001000003", "lumi.sensor_cube.aqgl01"),
        ("lumi.158d0001000004", "lumi.weather.v1"),
    )
    bus = EventBus()
    hub = Hub(bus, TransportRouter([], bus), validate=False)
    devices = [DeviceInfo(did=d, model=m, name=m, protocol="zigbee") for d, m in models]
    hub.merge_devices(TransportKind.GATEWAY_ROOT, devices)

    class _FakeRt:
        def __init__(self, h: Hub) -> None:
            self.hub = h
            self.hass = None
            self.language = "en"
            self.entry = type("E", (), {"options": {}})()

        def option(self, k: str, default: Any = None) -> Any:
            return default

        def has_gateway_root(self, did: str) -> bool:
            return False

    rt = _FakeRt(hub)
    mgr = EntityManager(rt)  # type: ignore[arg-type]

    # Case 1: Empty URN / no spec -> Zigbee catalog supplies full entities incl. battery %
    for did, _m in models:
        descs = await mgr._raw_descriptions(did)
        bats = [d for d in descs if d.platform == Platform.SENSOR and d.device_class == "battery"]
        assert len(bats) == 1, f"{did} missing battery entity without URN"
        assert bats[0].unit == "%"
        assert bats[0].props["value"] == PropRef(67584, 2008)

    # Case 2: MIoT spec exists without battery service -> Zigbee catalog battery % is still appended
    spec_no_batt = parse_spec({
        "type": "urn:miot-spec-v2:device:weather-sensor:0000A001:lumi-weather:1",
        "description": "Weather",
        "services": [
            {
                "iid": 2,
                "type": "urn:miot-spec-v2:service:temperature-humidity-sensor:00007814:lumi-weather:1",
                "description": "Environment",
                "properties": [
                    {
                        "iid": 1,
                        "type": "urn:miot-spec-v2:property:temperature:00000020:lumi-weather:1",
                        "description": "Temperature",
                        "format": "float",
                        "access": ["read", "notify"],
                    }
                ],
            }
        ],
    })
    hub.set_spec("lumi.158d0001000004", spec_no_batt)
    descs_with_spec = await mgr._raw_descriptions("lumi.158d0001000004")
    bats2 = [d for d in descs_with_spec if d.platform == Platform.SENSOR and d.device_class == "battery"]
    assert len(bats2) == 1
    assert bats2[0].props["value"] == PropRef(67584, 2008)

    # Verify MqttBridge decodes 8.0.2008 voltage -> battery percentage onto hub cache
    bridge = MqttBridge(bus, _FakeMqttClient(), GatewayRootConfig(devices=devices))
    hub.start()
    bridge._on_message(
        "zigbee/send",
        json.dumps({
            "cmd": "report",
            "did": "lumi.158d0001000004",
            "params": [{"res_name": "8.0.2008", "value": 3000}],
        }).encode(),
    )
    assert hub.cached_value("lumi.158d0001000004", 67584, 2008) == 60


@pytest.mark.asyncio
async def test_plug_212a01_scaling_and_cloud_power_cost_sensors() -> None:
    doc = {
        "type": "urn:miot-spec-v2:device:outlet:0000A002:chuangmi-212a01:2",
        "description": "Outlet",
        "services": [
            {
                "iid": 2,
                "type": "urn:miot-spec-v2:service:switch:0000780C:chuangmi-212a01:1",
                "description": "Switch",
                "properties": [{
                    "iid": 1,
                    "type": "urn:miot-spec-v2:property:on:00000006:chuangmi-212a01:1",
                    "description": "Switch Status",
                    "format": "bool",
                    "access": ["read", "write", "notify"],
                }],
            },
            {
                "iid": 5,
                "type": "urn:miot-spec-v2:service:power-consumption:0000780E:chuangmi-212a01:1",
                "description": "Power Consumption",
                "properties": [
                    {
                        "iid": 1,
                        "type": "urn:miot-spec-v2:property:power-consumption:0000002F:chuangmi-212a01:1",
                        "description": "Power Consumption",
                        "format": "uint32",
                        "access": ["read", "notify"],
                    },
                    {
                        "iid": 6,
                        "type": "urn:miot-spec-v2:property:electric-power:00000066:chuangmi-212a01:1",
                        "description": "Electric Power",
                        "format": "uint32",
                        "access": ["read", "notify"],
                        "value-range": [0, 250000, 1],
                    },
                ],
            },
        ],
    }
    spec = parse_spec(load_patches().apply(doc))
    ents = build_entities_for_model(spec, "chuangmi.plug.212a01")
    e51 = next(e for e in ents if e.key == "sensor_5_1")
    e56 = next(e for e in ents if e.key == "sensor_5_6")
    # 5.1 uses spec_patch transform (mul 6 / 1e6), so value_ratio must NOT double-scale
    assert "value_ratio" not in e51.options
    assert decode_value(spec.prop(5, 1), 1_000_000) == 6.0
    # 5.6 retains 0.01 ratio so 4224 raw -> 42.24 W
    assert e56.options.get("value_ratio") == 0.01

    bus = EventBus()
    hub = Hub(bus, TransportRouter([], bus), validate=False)
    plug = DeviceInfo(did="plug1", model="chuangmi.plug.212a01", name="Plug 2")
    ac = DeviceInfo(did="ac1", model="lumi.acpartner.mcn02", name="AC Partner")
    hub.merge_devices(TransportKind.CLOUD_HTTP, [plug, ac])
    hub.set_spec("plug1", spec)
    hub.set_spec("ac1", spec)

    today_dt = dt.datetime.now().astimezone()
    today_ts = int(today_dt.replace(hour=10, minute=0, second=0, microsecond=0).timestamp())
    yest_ts = today_ts - 86400

    class _FakeCloudApi:
        async def get_statistics(self, did: str, key: str, **kw) -> list[dict[str, Any]]:
            if did == "plug1":
                assert key == "prop.5.1"
                return [{"time": yest_ts, "value": "[1500000]"}, {"time": today_ts, "value": "[500000]"}]
            assert key == "powerCost"
            return [{"time": yest_ts, "value": 1200}, {"time": today_ts, "value": 800}]

    class _FakeCloudTr:
        kind = TransportKind.CLOUD_HTTP
        api = _FakeCloudApi()

    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt.hass = None
    rt.entry = type("E", (), {"options": {}})()
    rt.hub = hub
    rt.bus = bus
    rt.stack = type("S", (), {"transports": (_FakeCloudTr(),)})()
    rt.excluded = set()
    rt.logs = type("L", (), {})()
    rt._stopped = False
    rt._listeners = {}
    rt._ent_listeners = {}
    rt._panel_subs = []
    rt._cloud_stats = {}
    rt._cloud_stat_specs = {}
    rt._cloud_stat_handle = None
    rt.manager = EntityManager(rt)

    p_descs = await rt.manager._raw_descriptions("plug1")
    a_descs = await rt.manager._raw_descriptions("ac1")
    assert {d.key for d in p_descs if "power_cost" in d.key} == {"power_cost_today", "power_cost_month"}
    assert {d.key for d in a_descs if "power_cost" in d.key} == {"power_cost_today", "power_cost_month"}

    p_today = UniHomeCloudStatSensor(rt, plug, next(d for d in p_descs if d.key == "power_cost_today"))
    p_month = UniHomeCloudStatSensor(rt, plug, next(d for d in p_descs if d.key == "power_cost_month"))
    a_today = UniHomeCloudStatSensor(rt, ac, next(d for d in a_descs if d.key == "power_cost_today"))
    n = await rt.async_refresh_cloud_stats()
    assert n == 2
    assert p_today.native_value == pytest.approx(0.5)
    assert p_month.native_value == pytest.approx(2.0 if today_dt.day > 1 else 0.5)
    assert a_today.native_value == pytest.approx(0.8)


@pytest.mark.asyncio
async def test_mgl03_gateway_mqtt_connectivity_and_alarm_trigger() -> None:
    bus = EventBus()
    hub = Hub(bus, TransportRouter([], bus), validate=True)
    gw = DeviceInfo(did="gw1", model="lumi.gateway.mgl03", name="Gateway", ip="192.0.2.50")
    hub.merge_devices(TransportKind.GATEWAY_ROOT, [gw])
    gw_spec = parse_spec({
        "type": "urn:miot-spec-v2:device:gateway:0000A019:lumi-mgl03:1",
        "description": "Gateway",
        "services": [{
            "iid": 3,
            "type": "urn:miot-spec-v2:service:arming:00007891:lumi-mgl03:1",
            "description": "Arming",
            "properties": [{
                "iid": 1,
                "type": "urn:miot-spec-v2:property:arming-mode:0000003A:lumi-mgl03:1",
                "description": "Arming Mode",
                "format": "uint8",
                "access": ["read", "write", "notify"],
                "value-list": [
                    {"value": 0, "description": "Basic"},
                    {"value": 1, "description": "Home"},
                    {"value": 2, "description": "Away"},
                    {"value": 3, "description": "Sleep"},
                ],
            }],
        }],
    })
    hub.set_spec("gw1", gw_spec)

    client = _FakeMqttClient()
    cfg = GatewayRootConfig(host="192.0.2.50", port=1883, gateway_did="gw1", devices=[gw])
    tr = GatewayRootTransport(bus, cfg, mqtt_client=client)
    hub.router.add_transport(tr)

    written: list[PropValue] = []
    orig_set = tr.set_props

    async def _cap_set(vals):
        vlist = list(vals)
        written.extend(vlist)
        return [PropValue(key=v.key, value=v.value, code=0, source=TransportKind.GATEWAY_ROOT) for v in vlist]

    tr.set_props = _cap_set  # type: ignore[method-assign]
    assert orig_set is not None

    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt.hass = None
    rt.entry = type("E", (), {"options": {}})()
    rt.hub = hub
    rt.bus = bus
    rt.stack = type("S", (), {"transports": (tr,), "router": hub.router})()
    rt.excluded = set()
    rt._listeners = {}
    rt._ent_listeners = {}
    rt._panel_subs = []
    rt.manager = EntityManager(rt)

    descs = await rt.manager._raw_descriptions("gw1")
    alarm_desc = next(d for d in descs if d.platform == Platform.ALARM_CONTROL_PANEL)
    conn_desc = next(d for d in descs if d.key == "gateway_mqtt")
    assert "trigger" in alarm_desc.props

    alarm = UniHomeAlarm(rt, gw, alarm_desc)
    assert int(alarm.supported_features) == 15
    assert AlarmControlPanelEntityFeature.TRIGGER in alarm.supported_features

    conn = UniHomeGatewayConnectivity(rt, gw, conn_desc)
    assert conn.entity_category == EntityCategory.DIAGNOSTIC
    assert conn.is_on is False
    await tr.start()
    assert conn.is_on is True
    await alarm.async_alarm_trigger()
    assert any(v.key == PropKey("gw1", 3, 22) and v.value is True for v in written)
    tr.bridge._on_lost()
    assert conn.is_on is False
    await tr.stop()


def test_sgcc_provincial_annual_tariff_and_24_month_history(tmp_path: Path) -> None:
    t = select_tariff({"province": "33", "org_name": "国网浙江省电力公司"}, [])
    assert t is ZJ_RESIDENT_TOU
    assert t.annual is True

    # Zhejiang: cumulative Jan-Nov = 2700 kWh, Dec usage = 120 kWh -> crosses Tier 1 (2760) into Tier 2!
    prior_months = [{"month": f"2026-{m:02d}", "total_usage": 250.0, "total_charge": 130.0} for m in range(1, 11)]
    prior_months.append({"month": "2026-11", "total_usage": 200.0, "total_charge": 100.0})
    dec_daily = [
        {"date": f"2026-12-{d:02d}", "total_usage": 10.0, "peak_usage": 6.0, "valley_usage": 4.0, "flat_usage": 0.0, "tip_usage": 0.0}
        for d in range(1, 13)
    ]
    ms = month_status(t, dec_daily, today=dt.date(2026, 12, 12), months=prior_months)
    assert ms["tier_name"] == "第二档"
    assert ms["annual_tier"] is True
    assert ms["year_usage"] == pytest.approx(2820.0)
    assert ms["prices"]["峰"] > ms["prices"]["平"] > ms["prices"]["谷"]

    # SgccHub + SgccSensorBridge retain 2 years (24 months) in monthly_history/monthly_usage/monthly_cost
    fake_months = [
        {"month": f"{y}-{m:02d}", "total_usage": 100.0 + m, "total_charge": 50.0 + m}
        for y in (2024, 2025, 2026)
        for m in range(1, 13)
    ]
    rt_stub = type("RT", (), {"option": lambda self, k, d=None: {"tariff_override": "zj_resident_tou"}})()
    hub = SgccHub(hass=None, runtime=rt_stub, data_dir=tmp_path)
    hub._store.upsert_account(
        "acct_33",
        meta={"user_id": "acct_33", "province": "33", "org_name": "国网浙江省电力公司"},
        balance={"amount_due": 120.5},
        months=fake_months,
        daily=dec_daily,
        synced_at=1000.0,
    )
    records = hub.account_records()
    added: list[Any] = []
    SgccSensorBridge(hub, added.extend, initial_records=records)
    by_metric = {e._metric: e for e in added}

    u_attrs = by_metric["month_usage"].extra_state_attributes
    c_attrs = by_metric["month_cost"].extra_state_attributes
    t_attrs = by_metric["tier"].extra_state_attributes
    assert len(u_attrs["monthly_history"]) == 24
    assert len(u_attrs["monthly_usage"]) == 24
    assert len(c_attrs["monthly_cost"]) == 24
    assert t_attrs["peak_price"] > t_attrs["flat_price"] > t_attrs["valley_price"]

    for metric in ("balance", "last_day_usage", "month_usage", "month_cost", "month_estimate", "tier"):
        ent = by_metric[metric]
        assert ent.translation_key == f"sgcc_{metric}"
        assert ent.has_entity_name is True
        assert getattr(ent, "_attr_name", None) is None

    bal = by_metric["balance"]
    sgcc_tag = records["acct_33"].get("tag") or "acct_33"[-4:]
    assert bal.device_info["name"] == f"State Grid ({sgcc_tag})"
    assert bal.device_info["manufacturer"] == "State Grid (SGCC)"

    bal.hass = type("H", (), {"config": type("C", (), {"language": "zh-Hans"})()})()
    assert bal.device_info["name"] == f"国家电网 ({sgcc_tag})"
    assert bal.device_info["manufacturer"] == "国家电网"

    hub._store.upsert_account(
        "acct_4401",
        meta={"user_id": "acct_4401", "province": "csg_gd", "org_name": "广东电网"},
        balance={"amount_due": 50.0},
        months=fake_months,
        daily=dec_daily,
        synced_at=1001.0,
    )
    csg_records = hub.account_records()
    csg_tag = csg_records["acct_4401"].get("tag") or "acct_4401"[-4:]
    csg_added: list[Any] = []
    SgccSensorBridge(hub, csg_added.extend, initial_records=csg_records)
    csg_bal = next(e for e in csg_added if e._uid == "acct_4401" and e._metric == "balance")
    csg_bal.hass = type("H", (), {"config": type("C", (), {"language": "zh-Hans"})()})()
    assert csg_bal.device_info["name"] == f"南方电网 ({csg_tag})"
    assert csg_bal.device_info["manufacturer"] == "南方电网"
