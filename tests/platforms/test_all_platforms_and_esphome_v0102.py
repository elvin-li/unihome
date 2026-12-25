"""Tests for ESPHome Mesh v0.9.6-v0.10.2 parity, all-platform LAN readback/backoff, and unified appliance bridging."""
from __future__ import annotations



import asyncio
import struct
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from unihome.ble import mesh as meshmod
from unihome.ble.mibeacon import build_frame, decrypt_payload, is_placeholder_bindkey, parse_frame, parse_objects
from unihome.ble.objects import decode_object
from unihome.core.bus import EventBus, PROP
from unihome.core.types import DeviceInfo, PropKey, PropValue
from unihome.platforms._lan_common import BaseLanPlatformTransport
from unihome.transports.cloud.account import CloudAccount
from unihome.transports.cloud.api import CloudApi
from unihome.transports.esphome_mesh.state import MeshDeviceSpec, MeshStateStore
from unihome.transports.esphome_mesh.transport import EspHomeMeshTransport
ROOT = Path(__file__).resolve().parents[2]
FE = ROOT / "custom_components" / "unihome" / "frontend"
def test_placeholder_bindkey_guard_and_pdid_retry():
    assert is_placeholder_bindkey(bytes(16)) is True
    assert is_placeholder_bindkey(b"\xff" * 16) is True
    assert is_placeholder_bindkey("00" * 12) is True
    assert is_placeholder_bindkey("FF" * 16) is True
    assert is_placeholder_bindkey(bytes(range(16))) is False

    real_key = bytes(range(16))
    raw = build_frame(
        version=5,
        product_id=0x055B,
        frame_cnt=3,
        mac="A4:C1:38:11:22:33",
        objects=struct.pack("<HBh", 0x4801, 4, 0),
        bindkey=real_key,
    )
    frame = parse_frame(raw)
    with pytest.raises(Exception, match="placeholder"):
        decrypt_payload(frame, bytes(16))

    # AccountSync filters placeholder bindkey and retries with pdid > 1
    calls: list[tuple[str, int]] = []

    class FakeApi:
        style = "oauth"

        def account_uid(self):
            return "1001"

        async def device_list(self):
            return [
                DeviceInfo(
                    did="blt.3.abc",
                    model="linp.lock.m1",
                    name="Door Lock",
                    mac="AA:BB:CC:DD:EE:FF",
                    protocol="ble",
                    extra={"pdid": 1572},
                )
            ]

        async def get_homes(self):
            return []

        async def ble_bindkey(self, did: str, *, pdid: int = 1):
            calls.append((did, pdid))
            if pdid == 1:
                return "00" * 16
            if pdid == 1572:
                return real_key.hex()
            return None

    snap = asyncio.run(CloudAccount(FakeApi(), region="cn", user_id="1001", want_central_cert=False).sync_account())
    assert calls == [("blt.3.abc", 1), ("blt.3.abc", 1572)]
    assert snap.ble_bindkeys["blt.3.abc"] == real_key.hex()

    # CloudApi.ble_bindkey itself returns None for placeholders
    class DummyCloudApi(CloudApi):
        def __init__(self) -> None:
            self.path_beaconkey = "/v2/device/blt_get_beaconkey"

        async def _call(self, _path, payload):
            return {"code": 0, "result": {"beaconkey": "ff" * 16 if payload["pdid"] == 1 else real_key.hex()}}

        async def device_list(self):
            return []

    async def _check_cloud_api():
        api = DummyCloudApi()
        assert await api.ble_bindkey("d1") is None
        assert await api.ble_bindkey("d1", pdid=1572) == real_key.hex()

    asyncio.run(_check_cloud_api())
def test_mibeacon_v5_ht_door_motion_button_eids():
    def f32(v: float) -> bytes:
        return struct.pack("<f", v)

    # 0x4801 temp + 0x4802 humidity (1B) + 0x4808 humidity (f32) + 0x4805 lux + 0x5003 battery
    objs = (
        struct.pack("<HB", 0x4801, 4) + f32(23.7)
        + struct.pack("<HBB", 0x4802, 1, 51)
        + struct.pack("<HB", 0x4805, 4) + f32(128.4)
        + struct.pack("<HBB", 0x5003, 1, 88)
        + struct.pack("<HBB", 0x4804, 1, 1)
        + struct.pack("<HBB", 0x483C, 1, 1)
        + struct.pack("<HBB", 0x5412, 1, 1)
        + struct.pack("<HBB", 0x4806, 1, 1)
        + struct.pack("<HBB", 0x560C, 1, 2)
    )
    decoded = [r for obj in parse_objects(objs) for r in decode_object(obj.eid, obj.data)]
    props = {r.key: r.value for r in decoded if r.kind == "prop"}
    events = [r for r in decoded if r.kind == "event"]
    assert props["temperature"] == 23.7
    assert props["humidity"] == 51.0
    assert props["illuminance"] == 128.4
    assert props["battery"] == 88
    assert props["door_open"] is True
    assert props["motion"] is True
    assert props["occupancy_close_range"] is True
    assert props["moisture_leak"] is True
    assert events and events[0].key == "button" and events[0].value["press"] == "single"

    # 0x4C08 float humidity + 0x480C closed + 0x4A0F tamper + 0x4A1A left open
    objs2 = (
        struct.pack("<HB", 0x4C08, 4) + f32(62.3)
        + struct.pack("<HBB", 0x480C, 1, 1)
        + struct.pack("<HBB", 0x4A0F, 1, 1)
    )
    decoded2 = [r for obj in parse_objects(objs2) for r in decode_object(obj.eid, obj.data)]
    props2 = {r.key: r.value for r in decoded2 if r.kind == "prop"}
    assert props2["humidity"] == 62.3
    assert props2["door_open"] is True
    assert props2["tamper"] is True
def test_mesh_onoff_transition_and_values_match():
    # Present=0 (off), Target=1 (on), Remaining=0x05 (>0 fade) -> decoded on=True
    access = meshmod.OP_ONOFF_STATUS + bytes([0, 1, 5])
    msg = meshmod.decode_access(0x0010, 0x0001, access)
    assert msg.kind == "onoff"
    assert msg.data["on"] is True
    assert msg.data["present_on"] is False
    assert msg.data["target_on"] is True
    assert msg.data["remaining_time"] == 5

    # Transition finished (remaining=0) -> uses present_on
    msg_done = meshmod.decode_access(0x0010, 0x0001, meshmod.OP_ONOFF_STATUS + bytes([0, 1, 0]))
    assert msg_done.data["on"] is False

    assert meshmod.mesh_values_match(1, True) is True
    assert meshmod.mesh_values_match(True, False) is False
    assert meshmod.mesh_values_match(49, 50, category="light", piid=2) is True
    assert meshmod.mesh_values_match(4040, 4000, category="cct_light", piid=3) is True
@pytest.mark.asyncio
async def test_esphome_mesh_command_verify_retry_and_fallback_get():
    bus = EventBus()
    state = MeshStateStore(
        net_key=b"\x11" * 16,
        app_key=b"\x22" * 16,
        iv_index=0,
        unicast_address=0x0001,
    )
    state.register_device(
        MeshDeviceSpec(did="mesh_1", mac="AA:BB:CC:DD:EE:01", pri_address=0x0010, ele_num=1, category="switch", proto="sig")
    )
    tr = EspHomeMeshTransport(
        bus,
        state,
        ack_timeout_s=0.05,
        command_verify=True,
        command_retries=2,
        verify_wait_s=0.06,
        verify_get_wait_s=0.06,
    )
    sent_count = 0

    async def fake_send(_pdus):
        nonlocal sent_count
        sent_count += 1
        # Simulate device finally reporting mismatch on fallback GET query (call #4 = initial + 2 retries + GET)
        if sent_count >= 4:
            tr._learn_from_message(meshmod.MeshMessage(0x0010, 0x0001, "onoff", {"on": False}), "proxy1")
        return True, "gatt_proxy", "ok"

    tr.pool.send_mesh_pdus_detailed = fake_send  # type: ignore[method-assign]
    reconciled: list[PropValue] = []
    bus.subscribe(PROP, reconciled.append)

    await tr.set_props([PropValue(PropKey("mesh_1", 2, 1), True)])
    await asyncio.sleep(0.35)
    await tr.stop()

    stats = tr.verify_stats()["command_verify_stats"]
    assert stats["retries"] == 2
    assert stats["queries"] == 1
    assert stats["mismatches"] == 1
    assert any(pv.key.did == "mesh_1" and pv.value is False for pv in reconciled)
@pytest.mark.asyncio
async def test_lan_common_coalesced_readback_and_offline_backoff():
    now = 100.0

    class FakeLan(BaseLanPlatformTransport):
        platform_name = "fakelan"

        def __init__(self, bus: EventBus) -> None:
            super().__init__(
                bus,
                instance_id="fakelan:test",
                poll_interval=2.0,
                post_write_readback_delay=0.06,
                clock=lambda: now,
            )
            self.polls = 0
            self.fail_polls = False
            self.dev = self._register_device(DeviceInfo(did="fl_1", model="fake.m1", name="Fake"))

        async def _poll_device(self, dev):
            self.polls += 1
            if self.fail_polls:
                raise RuntimeError("offline")
            self._apply_reported(dev, {(2, 1): True})

        async def _write_props(self, dev, items):
            return {(pv.key.siid, pv.key.piid): 0 for pv in items}

    bus = EventBus()
    tr = FakeLan(bus)
    tr._started = True
    try:
        # Coalesced rapid writes trigger only 1 background readback poll
        await tr.set_props([PropValue(PropKey("fl_1", 2, 1), True)])
        await tr.set_props([PropValue(PropKey("fl_1", 2, 1), True)])
        assert tr.polls == 0
        await asyncio.sleep(0.12)
        assert tr.polls == 1

        # Adaptive offline backoff skips subsequent poll cycles until next_poll_at
        tr.fail_polls = True
        await tr._run_poll_cycle()
        assert tr.dev.fail_streak == 1
        assert tr.dev.next_poll_at > now
        polls_before = tr.polls
        await tr._run_poll_cycle()
        assert tr.polls == polls_before

        # Advancing clock past backoff retries polling
        now = tr.dev.next_poll_at + 0.1
        tr.fail_polls = False
        await tr._run_poll_cycle()
        assert tr.polls == polls_before + 1
        assert tr.dev.fail_streak == 0
    finally:
        await tr.stop()
@pytest.mark.asyncio
async def test_lan_common_adaptive_idle_poll_backoff_and_wakeup() -> None:
    now = 200.0
    state_val = True

    class IdleLan(BaseLanPlatformTransport):
        platform_name = "idlelan"

        def __init__(self, bus: EventBus) -> None:
            super().__init__(
                bus,
                instance_id="idlelan:test",
                poll_interval=4.0,
                post_write_readback_delay=0.05,
                clock=lambda: now,
            )
            self.dev = self._register_device(DeviceInfo(did="il_1", model="fake.m1", name="Idle"))

        async def _poll_device(self, dev) -> None:
            self._apply_reported(dev, {(2, 1): state_val})

        async def _write_props(self, dev, items):
            return {(pv.key.siid, pv.key.piid): 0 for pv in items}

    tr = IdleLan(EventBus())
    tr._started = True
    try:
        # Cycle 1-2 initialize & settle; cycle 3+ backs off unchanged device: 8s -> 16s -> ... -> 60s
        await tr._run_poll_cycle()
        assert tr.dev.idle_polls == 0 and tr.dev.next_poll_at == 0.0
        for _ in range(2):
            await tr._run_poll_cycle()
        assert tr.dev.idle_polls == 2 and tr.dev.next_poll_at == 0.0

        await tr._run_poll_cycle()
        assert tr.dev.next_poll_at == pytest.approx(now + 8.0)

        now = tr.dev.next_poll_at + 0.1
        await tr._run_poll_cycle()
        assert tr.dev.next_poll_at == pytest.approx(now + 16.0)

        # Write resets backoff immediately to responsive polling
        res = await tr.set_props([PropValue(PropKey("il_1", 2, 1), False)])
        assert res[0].code == 0
        assert tr.dev.idle_polls == 0 and tr.dev.next_poll_at == 0.0
    finally:
        await tr.stop()
def test_appliances_priority_hero_bridging_and_zero_scan_fastpath():
    from custom_components.unihome.ecosystems.appliances import (
        build_appliance_hero,
        collect_bridged_ha_devices,
        localize_appliance_value,
        sort_ecosystem_entities,
    )

    assert localize_appliance_value("dishcare_dishwasher_program_auto_2", is_zh=True) == "智能洗 45-65°"
    assert localize_appliance_value("dishcare_dishwasher_program_eco_50", is_zh=True) == "节能洗 50°"
    assert localize_appliance_value("dishcare_dishwasher_program_machine_care", is_zh=True) == "自清洁 70°"
    assert localize_appliance_value("dishcare_dishwasher_program_steam_fresh", is_zh=True) == "蒸汽除菌洗"
    assert localize_appliance_value("BSH.Common.Program.Favorite.001", is_zh=True) == "收藏程序"
    assert localize_appliance_value("Express 60", is_zh=True) == "超快洗 60°"
    assert localize_appliance_value("dishcare_dishwasher_program_auto_2", is_zh=False) == "Auto 2"
    assert localize_appliance_value("BSH.Common.EnumType.OperationState.Run", is_zh=False) == "Run"

    # Exact Bosch SJS4HMB99C 13-entity chaos order -> priority puts op_state, program, progress, finish first
    raw_ents = [
        {"entity_id": "binary_sensor.sjs4hmb99c_connectivity", "domain": "binary_sensor", "state": "on", "name": "连通性"},
        {"entity_id": "button.sjs4hmb99c_stop", "domain": "button", "state": "unknown", "name": "停止程序"},
        {"entity_id": "sensor.sjs4hmb99c_finish", "domain": "sensor", "device_class": "timestamp", "state": "2026-12-08T14:13:03+00:00", "name": "节目完成时间"},
        {"entity_id": "sensor.sjs4hmb99c_progress", "domain": "sensor", "state": "89", "unit": "%", "name": "节目进度"},
        {"entity_id": "binary_sensor.sjs4hmb99c_remote_control", "domain": "binary_sensor", "state": "on", "name": "遥控"},
        {"entity_id": "binary_sensor.sjs4hmb99c_remote_start", "domain": "binary_sensor", "state": "on", "name": "远程启动"},
        {"entity_id": "select.sjs4hmb99c_selected_program", "domain": "select", "state": "eco50", "options": ["eco50", "intensiv70"], "name": "所选程序"},
        {"entity_id": "sensor.sjs4hmb99c_active_program", "domain": "sensor", "state": "eco50", "name": "正在运行的程序"},
        {"entity_id": "binary_sensor.sjs4hmb99c_door", "domain": "binary_sensor", "state": "off", "name": "门"},
        {"entity_id": "switch.sjs4hmb99c_power", "domain": "switch", "state": "on", "name": "电源"},
        {"entity_id": "button.sjs4hmb99c_start", "domain": "button", "state": "unknown", "name": "启动程序"},
        {"entity_id": "sensor.sjs4hmb99c_operation_state", "domain": "sensor", "state": "run", "name": "运行状态"},
        {"entity_id": "sensor.sjs4hmb99c_error", "domain": "sensor", "state": "unavailable", "name": "故障"},
    ]
    ordered = sort_ecosystem_entities(raw_ents)
    top4 = [e["entity_id"] for e in ordered[:4]]
    assert top4[0] == "sensor.sjs4hmb99c_operation_state"
    assert "sensor.sjs4hmb99c_active_program" in top4
    assert "sensor.sjs4hmb99c_progress" in top4
    # Button with state="unknown" must NOT be demoted to bottom tier
    assert ordered[-1]["entity_id"] == "sensor.sjs4hmb99c_error"
    assert ordered.index(next(e for e in ordered if e["domain"] == "button" and "stop" in e["entity_id"])) < ordered.index(next(e for e in ordered if "remote_control" in e["entity_id"]))

    hero = build_appliance_hero(ordered)
    assert hero is not None
    assert hero["state"] == "运行中"
    assert hero["program"] == "节能洗 50°"
    assert hero["progress"] == 89

    # Zero-entry fast-path touches zero registries
    empty_hass = SimpleNamespace(config_entries=SimpleNamespace(async_entries=lambda _dom: []))
    assert collect_bridged_ha_devices(empty_hass, ()) == []

    # Active home_connect entry bridges Bosch dishwasher + deduplicates when native homeconnect exists
    from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er

    uh_entries: list[object] = []
    hass = SimpleNamespace(
        config_entries=SimpleNamespace(
            async_entries=lambda dom: (
                [SimpleNamespace(entry_id="hc_e1", disabled_by=None, source="user")]
                if dom == "home_connect"
                else (uh_entries if dom == "unihome" else [])
            )
        ),
        states=SimpleNamespace(
            get=lambda eid: SimpleNamespace(
                state={"sensor.op": "run", "sensor.prog": "eco50", "sensor.pct": "89"}.get(eid, "unknown"),
                attributes={"options": ["eco50"]} if eid.startswith("select.") else {},
            )
        ),
        data={},
    )
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    area_reg = ar.async_get(hass)
    area_obj = SimpleNamespace(id="kitchen", name="厨房")
    area_reg.areas["kitchen"] = area_obj
    dev_obj = SimpleNamespace(
        id="hc_dev_1",
        config_entries={"hc_e1"},
        connections=set(),
        identifiers={("home_connect", "294050535841001629")},
        name_by_user=None,
        name="洗碗机",
        model="SJS4HMB99C",
        manufacturer="Bosch",
        sw_version="",
        area_id="kitchen",
        disabled_by=None,
    )
    dev_reg.devices["hc_dev_1"] = dev_obj
    for eid, dom, nm in [("sensor.op", "sensor", "运行状态"), ("sensor.prog", "sensor", "运行程序"), ("sensor.pct", "sensor", "进度")]:
        ent_reg.entities[eid] = SimpleNamespace(
            entity_id=eid, device_id="hc_dev_1", domain=dom, name=nm, original_name=nm,
            translation_key="", device_class="", entity_category=None, disabled_by=None, supported_features=0,
        )

    bridged = collect_bridged_ha_devices(hass, [])
    assert len(bridged) == 1
    bdev = bridged[0]
    assert bdev["bridged_ha"] is True
    assert bdev["room"] == "厨房"
    assert bdev["hero"]["state"] == "运行中"
    assert collect_bridged_ha_devices(hass, [{"did": "homeconnect:294050535841001629"}]) == []
def test_frontend_appliance_card_rendering_via_node():
    shim = ROOT / "tests" / "panel" / "dom_shim.mjs"
    script = f"""
import assert from "node:assert/strict";
const Eco = await import("{FE.as_uri()}/ecosystems-view.js");
const Vu = await import("{FE.as_uri()}/view-utils.js");

assert.equal(Vu.fmtApplianceState("BSH.Common.EnumType.OperationState.Run", true), "运行中");
assert.equal(Vu.fmtApplianceState("Dishcare.Dishwasher.Program.Eco50", true), "节能洗 50°");
assert.ok(!Vu.fmtIsoFinishTime("2099-01-01T12:00:00Z", true).includes("T12:00"));

const html = Eco.renderEcosystems({{
  data: {{
    protocols: {{}},
    esphome: {{ enabled: false, nodes: [] }},
    ble: [],
    cameras: [],
    appliances: [
      {{
        id: "hc1",
        name: "洗碗机",
        brand: "Bosch / Home Connect",
        model: "SJS4HMB99C",
        entity_count: 10,
        hero: {{ state: "运行中", state_raw: "run", program: "节能洗 50°", progress: 89 }},
        entities: [
          {{ entity_id: "sensor.op", domain: "sensor", state: "run", name: "运行状态" }},
          {{ entity_id: "sensor.fin", domain: "sensor", device_class: "timestamp", state: "2026-12-08T14:13:03+00:00", name: "完成时间" }},
          {{ entity_id: "button.stop", domain: "button", state: "unknown", name: "停止程序" }},
          {{ entity_id: "select.prog", domain: "select", state: "eco50", options: ["eco50", "intensiv70"], name: "所选程序" }},
          {{ entity_id: "switch.pwr", domain: "switch", state: "on", name: "电源" }},
          {{ entity_id: "sensor.e6", domain: "sensor", state: "on", name: "遥控" }},
          {{ entity_id: "sensor.e7", domain: "sensor", state: "on", name: "远程启动" }},
          {{ entity_id: "sensor.e8", domain: "sensor", state: "off", name: "门" }},
          {{ entity_id: "sensor.e9", domain: "sensor", state: "ok", name: "软水盐" }},
        ],
      }},
    ],
    lan_brands: {{ brands: {{}}, total_configured: 0 }},
    mesh_pool: {{ connected: true, proxy_count: 1, proxies: [], command_verify_stats: {{ confirmed: 5, retries: 1, recovered: 1, queries: 0, mismatches: 0 }} }},
  }},
  busy: new Set(),
  icon: (n) => `<i data-i="${{n}}"></i>`,
  lang: "zh",
  draft: null,
}});

assert.ok(html.includes("节能洗 50°"));
assert.ok(html.includes("eco-meter"));
assert.ok(html.includes('data-fn="ent_press"'));
assert.ok(!html.includes(">未知<"));
assert.ok(html.includes('data-ch="eco_ctl"'));
assert.ok(html.includes("博西家电 (Home Connect LAN)"));
assert.ok(html.includes("指令回执校验"));
assert.ok(html.includes("展开其余实体 (1)"));

// Verify HA underscored dishcare keys, toggle switch rendering, CSS overflow safety & device-view option localization
assert.equal(Vu.fmtApplianceState("dishcare_dishwasher_program_auto_2", true), "智能洗 45-65°");
assert.equal(Vu.fmtApplianceState("dishcare_dishwasher_program_auto_2", false), "Auto 2");
assert.equal(Vu.fmtOptionLabel("WY", true), "白光");
assert.equal(Vu.fmtOptionLabel("Warmth", true), "温馨");
assert.equal(Vu.fmtOptionLabel("Hospitality", true), "会客");
assert.equal(Vu.fmtOptionLabel("Water Grass", true), "水草");
assert.equal(Vu.fmtOptionLabel("Close", true), "关闭");
assert.equal(Vu.fmtOptionLabel("Half", true), "半亮");
assert.equal(Vu.fmtOptionLabel("fast", true), "快闪");
assert.equal(Vu.fmtOptionLabel("slow", true), "慢闪");
assert.equal(Vu.fmtOptionLabel("Smart", true), "智能");
assert.equal(Vu.fmtOptionLabel("Clothes Drying", true), "干衣");
assert.equal(Vu.fmtOptionLabel("Basic", true), "标准");
assert.equal(Vu.fmtOptionLabel("Full Speed", true), "强力");
assert.equal(Vu.fmtOptionLabel("Abnormal", true), "异常");
assert.equal(Vu.fmtOptionLabel("Plug-in Pending Reset", true), "插件待重置");

const hcHtml = Eco.renderEcosystems({{
  data: {{
    protocols: {{}},
    esphome: {{ enabled: false, nodes: [] }},
    ble: [],
    cameras: [],
    appliances: [
      {{
        id: "hc_bosch",
        name: "洗碗机",
        brand: "Bosch / Home Connect",
        model: "SJS4HMB99C",
        entity_count: 5,
        hero: {{ state: "待机就绪", state_raw: "ready", program: "dishcare_dishwasher_program_auto_2", program_raw: "dishcare_dishwasher_program_auto_2" }},
        entities: [
          {{
            entity_id: "select.chu_fang_xi_wan_ji_selected_program",
            domain: "select",
            state: "dishcare_dishwasher_program_auto_2",
            options: ["dishcare_dishwasher_program_auto_2", "dishcare_dishwasher_program_eco_50", "dishcare_dishwasher_program_custom_extra"],
            option_labels: {{ "dishcare_dishwasher_program_custom_extra": "定制强洗" }},
            name: "选定程序",
          }},
          {{ entity_id: "switch.chu_fang_xi_wan_ji_child_lock", domain: "switch", state: "off", name: "童锁" }},
          {{ entity_id: "switch.chu_fang_xi_wan_ji_extra_dry", domain: "switch", state: "on", name: "超干" }},
          {{ entity_id: "switch.chu_fang_xi_wan_ji_hygiene", domain: "switch", state: "off", name: "卫生 +" }},
        ],
      }},
    ],
  }},
  busy: new Set(),
  icon: (n) => `<i data-i="${{n}}"></i>`,
  lang: "zh",
  draft: null,
}});
assert.ok(hcHtml.includes(">智能洗 45-65°<"));
assert.ok(hcHtml.includes('value="dishcare_dishwasher_program_auto_2" selected>智能洗 45-65°</option>'));
assert.ok(hcHtml.includes('value="dishcare_dishwasher_program_custom_extra">定制强洗</option>'));
assert.ok(!hcHtml.includes(">dishcare_dishwasher_program_auto_2<"));
assert.ok(!hcHtml.includes("打开电源"));
assert.ok(!hcHtml.includes("关闭电源"));
assert.ok(hcHtml.includes('class="tog "'));
assert.ok(hcHtml.includes('class="tog on"'));
assert.ok(hcHtml.includes('data-fn="ent_toggle"'));

const Dev = await import("{FE.as_uri()}/device-view.js");
const mockPanel = {{
  _entState: (e) => ({{ state: e.cur_val ?? "Ready", attributes: {{ options: e.options || undefined }} }}),
  _favs: new Set(),
  _s: {{}},
}};
const dlgHtml = Dev.renderDeviceDialog({{
  dev: {{
    did: "homeconnect:294050535841001629",
    name: "洗碗机",
    model: "bosch.dishwasher.sjs4hmb99c",
    online: true,
    bridged_ha: true,
    entities: [
      {{ entity_id: "select.dw_mode", platform: "select", key: "selected_program", name: "Dishwasher 模式", cur_val: "Eco 50", options: ["Eco 50", "Express 60"], primary: true }},
      {{ entity_id: "select.self_check", platform: "select", key: "self_check", name: "自检", cur_val: "Abnormal", choices: [{{ v: "Normal", l: "Normal" }}, {{ v: "Abnormal", l: "Abnormal" }}] }},
      {{ entity_id: "sensor.dw_st", platform: "sensor", key: "status", name: "Dishwasher 状态", cur_val: "Ready" }},
    ],
  }},
  panel: mockPanel,
  icon: (n) => `<i data-i="${{n}}"></i>`,
  lang: "zh",
  tab: "control",
}});
assert.ok(dlgHtml.includes("洗碗机模式"));
assert.ok(dlgHtml.includes(">异常<") || dlgHtml.includes(">异常</option>"));
assert.ok(dlgHtml.includes(">超快洗 60°</option>"));

// Verify Eco CSS rules avoid clipping .kv controls and constrain select width
const fs = await import("node:fs");
const ecoSrc = fs.readFileSync("{FE}/ecosystems-view.js", "utf8");
assert.ok(ecoSrc.includes(".eco-page .kv-rows .kv select{{flex:0 1 auto;min-inline-size:0;width:auto;max-inline-size:min(100%,196px)"));
assert.ok(!ecoSrc.includes(".eco-page .kv-rows .kv>span:last-child{{flex:0 1 auto;min-inline-size:0;max-inline-size:58%;overflow:hidden"));
console.log("FRONTEND_APPLIANCES_OK");
"""
    proc = subprocess.run(
        ["node", "--import", str(shim), "--input-type=module", "-e", script],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"{proc.stderr}\n{proc.stdout}"
    assert "FRONTEND_APPLIANCES_OK" in proc.stdout
@pytest.mark.asyncio
async def test_bridged_dedup_room_adoption_migration_and_cache_hit_latency_filter() -> None:
    from typing import Any
    from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er
    from custom_components.unihome.core import latency_store
    from custom_components.unihome.ecosystems.appliances import collect_bridged_ha_devices
    from custom_components.unihome.runtime import UniHomeRuntime
    from unihome.core.bus import EventBus
    from unihome.core.types import DeviceInfo, PropKey
    from unihome.platforms.zhonghong import ZhongHongConfig, ZhongHongTransport
    from unihome.router import RouterConfig, TransportRouter

    # 1. Bridged cloud home_connect emits None p50_ms + cloud badge when undeduplicated
    uh_entries: list[object] = []
    hass = SimpleNamespace(
        config_entries=SimpleNamespace(
            async_entries=lambda dom: (
                [SimpleNamespace(entry_id="hc_e1", disabled_by=None, source="user")]
                if dom == "home_connect"
                else (uh_entries if dom == "unihome" else [])
            )
        ),
        states=SimpleNamespace(get=lambda _eid: SimpleNamespace(state="run", attributes={})),
        data={},
    )
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    area_reg = ar.async_get(hass)
    area_reg.areas["kitchen"] = SimpleNamespace(id="kitchen", name="厨房")
    dev_reg.devices["tri_dev"] = SimpleNamespace(
        id="tri_dev",
        config_entries={"other"},
        connections={("mac", "00:11:22:33:44:55", "extra")},
        identifiers={("matter", "node_1", "sub_1")},
        name_by_user=None,
        name="3-tuple Device",
        model="Matter",
        manufacturer="Other",
        area_id=None,
        disabled_by=None,
    )
    dev_reg.devices["hc_dev_1"] = SimpleNamespace(
        id="hc_dev_1",
        config_entries={"hc_e1"},
        connections=set(),
        identifiers={("home_connect", "294050535841001629")},
        name_by_user=None,
        name="洗碗机",
        model="SJS4HMB99C",
        manufacturer="Bosch",
        sw_version="",
        area_id="kitchen",
        disabled_by=None,
    )
    bridged = collect_bridged_ha_devices(hass, [])
    assert len(bridged) == 1
    assert bridged[0]["p50_ms"] is None and bridged[0]["p95_ms"] is None
    assert bridged[0]["local"] is False and bridged[0]["badge"]["locality"] == "cloud"

    # 2. Native MAC-keyed row with VIB/ha_id/name deduplicates HA home_connect and backfills room
    native_row = {
        "did": "homeconnect:c8:d7:78:ec:81:ef",
        "name": "Bosch SJS4HMB99C",
        "model": "bosch.dishwasher.hc",
        "room": "",
    }
    assert collect_bridged_ha_devices(hass, [native_row]) == []
    assert native_row["room"] == "厨房"

    # 3. Runtime in-place migration moves legacy MAC-keyed device + entity UIDs and inherits area_id
    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt.hass = hass
    rt.entry = SimpleNamespace(entry_id="uh_e1")
    rt.hub = SimpleNamespace(devices={"homeconnect:294050535841001629": object()}, device=lambda _d: None)
    rt.excluded = set()
    rt._did_to_dev_id = None
    rt._reg_idx_src = None
    rt._reg_idx_fp = None
    rt.manager = None
    rt.product_name = lambda _m: None

    updated_devs: list[tuple[str, dict[str, Any]]] = []
    updated_ents: list[tuple[str, dict[str, Any]]] = []
    legacy_dev = SimpleNamespace(
        id="uh_legacy_dev",
        identifiers={("unihome", "homeconnect:c8:d7:78:ec:81:ef")},
        config_entries={"uh_e1"},
        name="Bosch SJS4HMB99C",
        name_by_user=None,
        model="bosch.dishwasher.hc",
        area_id=None,
        via_device_id=None,
    )
    dev_reg.devices["triple_dev"] = SimpleNamespace(
        id="triple_dev",
        config_entries=set(),
        connections={("mac", "aa:bb:cc:dd:ee:ff", "extra")},
        identifiers={("other_dom", "x", "3tuple")},
        name_by_user=None,
        name="Other",
        model="Other",
        manufacturer="Other",
        sw_version="",
        area_id=None,
        disabled_by=None,
    )
    dev_reg.devices["uh_legacy_dev"] = legacy_dev
    ent_reg.entities["switch.bosch_kai_guan"] = SimpleNamespace(
        entity_id="switch.bosch_kai_guan",
        device_id="uh_legacy_dev",
        domain="switch",
        platform="unihome",
        unique_id="homeconnect:c8:d7:78:ec:81:ef_switch_2_1",
        disabled_by=None,
    )

    def _upd_dev(dev_id: str, **kw: Any) -> Any:
        d = dev_reg.devices[dev_id]
        updated_devs.append((dev_id, kw))
        if "new_identifiers" in kw:
            d.identifiers = set(kw["new_identifiers"])
        if "area_id" in kw:
            d.area_id = kw["area_id"]
        if "name_by_user" in kw:
            d.name_by_user = kw["name_by_user"]
        return d

    def _get_or_create(**kw: Any) -> Any:
        idents = kw.get("identifiers") or set()
        for d in dev_reg.devices.values():
            if set(getattr(d, "identifiers", ())) & set(idents):
                return d
        return legacy_dev

    dev_reg.async_update_device = _upd_dev
    dev_reg.async_get_or_create = _get_or_create
    ent_reg.async_update_entity = lambda eid, **kw: updated_ents.append((eid, kw))
    orig_entries_for_device = er.async_entries_for_device
    er.async_entries_for_device = lambda reg, did, **_kw: [
        e for e in (getattr(reg, "entities", None) or {}).values() if getattr(e, "device_id", None) == did
    ]

    info = DeviceInfo(
        did="homeconnect:294050535841001629",
        model="bosch.dishwasher.sjs4hmb99c",
        name="Bosch SJS4HMB99C",
        mac="c8:d7:78:ec:81:ef",
        ip="192.0.2.244",
        protocol="homeconnect",
        extra={"manufacturer": "Bosch", "ha_id": "294050535841001629", "vib": "SJS4HMB99C"},
    )
    try:
        res_dev = rt.async_register_device(info)
    finally:
        er.async_entries_for_device = orig_entries_for_device
    assert res_dev.area_id == "kitchen"
    assert ("switch.bosch_kai_guan", {"new_unique_id": "homeconnect:294050535841001629_switch_2_1"}) in updated_ents
    assert any("new_identifiers" in kw for _, kw in updated_devs)

    # 4. In-memory get_props cache hits never overwrite transport RTT with 0.01ms in TransportRouter
    bus = EventBus()
    zh = ZhongHongTransport(bus, ZhongHongConfig(host="192.0.2.251"), units=[(1, 1, "Dining AC")])
    zh._started = True
    zh.client.connected = True
    zh.health.connected = True
    zh.health.rtt_ms_ewma = 0.65
    zh_did = next(iter(zh._by_did))
    zh._units[(1, 1)].values[(2, 1)] = True
    router = TransportRouter([zh], bus, config=RouterConfig(min_samples=1, hedge_reads=False, explore_every=0))
    got = await router.get_props([PropKey(zh_did, 2, 1)])
    assert got[0].value is True
    snap = router.snapshot([zh_did])[zh_did]
    assert snap["p50_ms"] == pytest.approx(0.65)
    assert latency_store._reject_stale_path_seed("miio_lan#2", zh_did, 0.02) is True
    assert latency_store._reject_stale_path_seed("xiaomihub@link-unix", "d1", 0.2) is False


@pytest.mark.asyncio
async def test_ecosystems_ha_translation_enrichment(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys
    import homeassistant.helpers as ha_helpers
    from custom_components.unihome.ecosystems import _async_enrich_ha_translations

    calls: list[tuple[str, str, set[str] | None]] = []

    async def fake_get_tr(_hass, language, category, integrations=None, **_kw):
        calls.append((language, category, set(integrations) if integrations else None))
        return {
            "component.home_connect.entity.select.selected_program.state.dishcare_dishwasher_program_custom": "定制洗",
            "component.home_connect.entity.sensor.operation_state.state.ready": "就绪",
        }

    tr_mod = SimpleNamespace(async_get_translations=fake_get_tr)
    monkeypatch.setitem(sys.modules, "homeassistant.helpers.translation", tr_mod)
    monkeypatch.setattr(ha_helpers, "translation", tr_mod, raising=False)
    payload = {
        "appliances": [
            {
                "id": "d1",
                "domain": "home_connect",
                "hero": {"state": "ready", "state_raw": "ready", "program": "dishcare_dishwasher_program_custom", "program_raw": "dishcare_dishwasher_program_custom"},
                "entities": [
                    {
                        "entity_id": "select.dw_prog",
                        "domain": "select",
                        "platform": "home_connect",
                        "translation_key": "selected_program",
                        "state": "dishcare_dishwasher_program_custom",
                        "options": ["dishcare_dishwasher_program_custom", "dishcare_dishwasher_program_eco_50"],
                    },
                    {
                        "entity_id": "sensor.dw_op",
                        "domain": "sensor",
                        "platform": "home_connect",
                        "translation_key": "operation_state",
                        "state": "ready",
                    },
                ],
            }
        ],
        "ble": [],
        "cameras": [],
        "protocols": {},
    }
    hass_stub = SimpleNamespace(config=SimpleNamespace(language="zh-Hans"))
    await _async_enrich_ha_translations(hass_stub, payload)

    assert calls == [("zh-Hans", "entity", {"home_connect"})]
    sel = payload["appliances"][0]["entities"][0]
    assert sel["option_labels"] == {"dishcare_dishwasher_program_custom": "定制洗"}
    assert payload["appliances"][0]["hero"]["program"] == "定制洗"
    assert payload["appliances"][0]["hero"]["state"] == "就绪"

    # When translation lookup fails on a minimal stub, it degrades safely
    async def boom(*_a, **_kw):
        raise RuntimeError("no translations")

    boom_mod = SimpleNamespace(async_get_translations=boom)
    monkeypatch.setitem(sys.modules, "homeassistant.helpers.translation", boom_mod)
    monkeypatch.setattr(ha_helpers, "translation", boom_mod, raising=False)
    await _async_enrich_ha_translations(SimpleNamespace(), payload)


def test_same_model_bosch_appliances_do_not_merge_or_steal_room_and_name() -> None:
    from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er
    from custom_components.unihome.ecosystems.appliances import collect_bridged_ha_devices
    from custom_components.unihome.runtime import UniHomeRuntime
    from unihome.core.types import DeviceInfo

    uh_entries: list[object] = []
    hass = SimpleNamespace(
        config_entries=SimpleNamespace(
            async_entries=lambda dom: (
                [SimpleNamespace(entry_id="hc_e1", disabled_by=None, source="user")]
                if dom == "home_connect"
                else (uh_entries if dom == "unihome" else [])
            )
        ),
        states=SimpleNamespace(get=lambda _eid: SimpleNamespace(state="ready", attributes={})),
        data={},
    )
    dev_reg = dr.async_get(hass)
    _ = er.async_get(hass)
    area_reg = ar.async_get(hass)
    area_reg.areas["kitchen"] = SimpleNamespace(id="kitchen", name="厨房")
    area_reg.areas["balcony"] = SimpleNamespace(id="balcony", name="阳台")

    # External appliance B is listed BEFORE A to verify exact ID match beats VIB order.
    dev_b = SimpleNamespace(
        id="hc_dev_b",
        config_entries={"hc_e1"},
        connections=set(),
        identifiers={("home_connect", "294050535841002222")},
        name="Dishwasher B",
        name_by_user="阳台洗碗机",
        model="SJS4HMB99C",
        manufacturer="Bosch",
        sw_version="",
        area_id="balcony",
        disabled_by=None,
    )
    dev_a = SimpleNamespace(
        id="hc_dev_a",
        config_entries={"hc_e1"},
        connections=set(),
        identifiers={("home_connect", "294050535841001111")},
        name="Dishwasher A",
        name_by_user="厨房洗碗机",
        model="SJS4HMB99C",
        manufacturer="Bosch",
        sw_version="",
        area_id="kitchen",
        disabled_by=None,
    )
    dev_reg.devices["hc_dev_b"] = dev_b
    dev_reg.devices["hc_dev_a"] = dev_a

    # 1. Native A must NOT merge/hide external B or steal B's room when A isn't registered with A in HA yet.
    native_a_only = {
        "did": "homeconnect:294050535841001111",
        "ha_id": "294050535841001111",
        "mac": "c8:d7:78:ec:81:11",
        "vib": "SJS4HMB99C",
        "name": "Bosch SJS4HMB99C",
        "model": "bosch.dishwasher.sjs4hmb99c",
        "room": "",
    }
    bridged_1 = collect_bridged_ha_devices(hass, [native_a_only])
    assert [r["ha_device_id"] for r in bridged_1] == ["hc_dev_b"]
    assert native_a_only["room"] == "厨房"

    # 2. Only external B exists while native A is present: conflicting ha_id refuses VIB fallback.
    del dev_reg.devices["hc_dev_a"]
    native_a_no_room = dict(native_a_only, room="")
    bridged_2 = collect_bridged_ha_devices(hass, [native_a_no_room])
    assert [r["ha_device_id"] for r in bridged_2] == ["hc_dev_b"]
    assert native_a_no_room["room"] == ""

    # 3. Hyphenated BSH identifiers sharing VIB in parts[1] never merge across different serials.
    dev_reg.devices["hc_dev_b"].identifiers = {("home_connect", "BOSCH-SJS4HMB99C-222222")}
    native_hyphen_a = {
        "did": "homeconnect:BOSCH-SJS4HMB99C-111111",
        "ha_id": "BOSCH-SJS4HMB99C-111111",
        "vib": "SJS4HMB99C",
        "name": "Bosch SJS4HMB99C",
        "model": "bosch.dishwasher.sjs4hmb99c",
        "room": "",
    }
    bridged_3 = collect_bridged_ha_devices(hass, [native_hyphen_a])
    assert [r["ha_device_id"] for r in bridged_3] == ["hc_dev_b"]
    assert native_hyphen_a["room"] == ""

    # 4. Ambiguous 1:N legacy MAC-keyed native row (no ha_id) against two SJS4HMB99C HA devices refuses fallback.
    dev_reg.devices["hc_dev_b"].identifiers = {("home_connect", "294050535841002222")}
    dev_reg.devices["hc_dev_a"] = dev_a
    legacy_mac_row = {
        "did": "homeconnect:c8:d7:78:ec:81:ef",
        "name": "Bosch SJS4HMB99C",
        "model": "bosch.dishwasher.hc",
        "room": "",
    }
    bridged_4 = collect_bridged_ha_devices(hass, [legacy_mac_row])
    assert {r["ha_device_id"] for r in bridged_4} == {"hc_dev_a", "hc_dev_b"}
    assert legacy_mac_row["room"] == ""

    # 5. Runtime _find_matching_external_ha_device prefers exact ID even if another same-VIB device appears first,
    #    and returns None when only a conflicting same-VIB device exists.
    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt.hass = hass
    rt.entry = SimpleNamespace(entry_id="uh_e1")
    info_a = DeviceInfo(
        did="homeconnect:294050535841001111",
        model="bosch.dishwasher.sjs4hmb99c",
        name="Bosch SJS4HMB99C",
        mac="c8:d7:78:ec:81:11",
        protocol="homeconnect",
        extra={"manufacturer": "Bosch", "ha_id": "294050535841001111", "vib": "SJS4HMB99C"},
    )
    info_b = DeviceInfo(
        did="homeconnect:294050535841002222",
        model="bosch.dishwasher.sjs4hmb99c",
        name="Bosch SJS4HMB99C",
        mac="c8:d7:78:ec:81:22",
        protocol="homeconnect",
        extra={"manufacturer": "Bosch", "ha_id": "294050535841002222", "vib": "SJS4HMB99C"},
    )
    rt.hub = SimpleNamespace(devices={info_a.did: info_a, info_b.did: info_b})
    assert rt._find_matching_external_ha_device(dev_reg, info_a) is dev_a
    assert rt._find_matching_external_ha_device(dev_reg, info_b) is dev_b

    del dev_reg.devices["hc_dev_a"]
    assert rt._find_matching_external_ha_device(dev_reg, info_a) is None


def test_entity_settings_group_time_and_diagnostic_classification() -> None:
    from unihome.core.entities import Platform, build_entities
    from unihome.core.spec import parse_spec

    spec = parse_spec({
        "type": "urn:miot-spec-v2:device:cooker:0000A00B:xiaomi-p1:1",
        "description": "Cooker",
        "services": [
            {
                "iid": 2,
                "type": "urn:miot-spec-v2:service:cooker:00007815:xiaomi-p1:1",
                "description": "Cooker",
                "properties": [
                    {"iid": 1, "type": "urn:miot-spec-v2:property:status:00000007:xiaomi-p1:1", "description": "Status", "format": "uint8", "access": ["read", "notify"], "value-list": [{"value": 1, "description": "Idle"}]},
                    {"iid": 2, "type": "urn:miot-spec-v2:property:reservation-left-time:00000048:xiaomi-p1:1", "description": "Reservation", "format": "uint16", "access": ["read", "write"], "unit": "minutes", "value-range": [0, 720, 1]},
                    {"iid": 3, "type": "urn:miot-spec-v2:property:filter-left-time:0000003C:xiaomi-p1:1", "description": "Filter Left Time", "format": "uint16", "access": ["read", "notify"], "unit": "minutes", "value-range": [0, 360, 1]},
                    {"iid": 4, "type": "urn:miot-spec-v2:property:auto-keep-warm:0000002B:xiaomi-p1:1", "description": "Keep Warm", "format": "bool", "access": ["read", "write"]},
                    {"iid": 5, "type": "urn:xiaomi-spec:property:sleep-config:00000090:vendor-p1:1", "description": "字节[0] bitmask", "format": "uint32", "access": ["read", "write"], "value-range": [0, 2147483647, 1]},
                ],
                "actions": [
                    {"iid": 1, "type": "urn:miot-spec-v2:action:reset-filter:00002801:vendor-p1:1", "description": "Reset Filter", "in": [], "out": []},
                ],
            },
            {
                "iid": 3,
                "type": "urn:miot-spec-v2:service:indicator-light:00007803:xiaomi-p1:1",
                "description": "Indicator",
                "properties": [
                    {"iid": 1, "type": "urn:miot-spec-v2:property:on:00000006:xiaomi-p1:1", "description": "On", "format": "bool", "access": ["read", "write"]},
                ],
            },
        ],
    })
    ents = {e.key: e for e in build_entities(spec, "xiaomi.cooker.p1")}

    # Writable *-left-time stays editable NUMBER (not TimeEntity and not diagnostic)
    resn = ents["number_2_2"]
    assert resn.platform is Platform.NUMBER
    assert resn.options.get("entity_category") == "config"
    assert resn.options.get("settings_group") == "feature"

    # Read-only consumable *-left-time remains diagnostic SENSOR
    ro_left = ents["sensor_2_3"]
    assert ro_left.platform is Platform.SENSOR
    assert ro_left.options.get("entity_category") == "diagnostic"

    # Feature boolean auto-keep-warm routes to feature settings
    keep_warm = ents["switch_2_4"]
    assert keep_warm.options.get("entity_category") == "config"
    assert keep_warm.options.get("settings_group") == "feature"

    # Disabled bitmask / full-int32 register routes to noise
    bitmask_num = ents["number_2_5"]
    assert bitmask_num.disabled is True
    assert bitmask_num.options.get("settings_group") == "noise"

    # Reset button routes to device settings with entity_category='config'
    rst_btn = ents["button_2_1"]
    assert rst_btn.options.get("entity_category") == "config"
    assert rst_btn.options.get("settings_group") == "device"

    # Indicator light is classified as config device setting
    ind = ents["light_3"]
    assert ind.options.get("entity_category") == "config"
    assert ind.options.get("settings_group") == "device"


def test_bosch_homeconnect_cloud_fallback_and_extra_entity_merge():
    from types import SimpleNamespace
    from custom_components.unihome.ecosystems.appliances import collect_bridged_ha_devices
    from custom_components.unihome.ws.panel import ws_path_set
    from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er

    uh_entries: list[object] = []
    hass = SimpleNamespace(
        config_entries=SimpleNamespace(
            async_entries=lambda dom: (
                [SimpleNamespace(entry_id="hc_e1", disabled_by=None, source="user")]
                if dom == "home_connect"
                else (uh_entries if dom == "unihome" else [])
            )
        ),
        states=SimpleNamespace(
            get=lambda eid: SimpleNamespace(
                state={"switch.hc_power": "on", "switch.hc_extra_dry": "on", "number.hc_start_in": "30"}.get(eid, "off"),
                attributes={"min": 0, "max": 1440, "step": 1} if eid == "number.hc_start_in" else {},
            )
        ),
        data={},
    )
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    area_reg = ar.async_get(hass)
    area_reg.areas["kitchen"] = SimpleNamespace(id="kitchen", name="厨房")
    dev_reg.devices["hc_dev_1"] = SimpleNamespace(
        id="hc_dev_1",
        config_entries={"hc_e1"},
        connections=set(),
        identifiers={("home_connect", "294050535841001629")},
        name_by_user=None,
        name="洗碗机",
        model="SJS4HMB99C",
        manufacturer="Bosch",
        sw_version="",
        area_id="kitchen",
        disabled_by=None,
    )
    for eid, dom, nm, tk in [
        ("switch.hc_power", "switch", "电源", "power"),
        ("switch.hc_extra_dry", "switch", "超干", "extra_dry"),
        ("switch.hc_hygiene", "switch", "卫生 +", "hygiene_plus"),
        ("switch.hc_zone", "switch", "强化区", "intensiv_zone"),
        ("number.hc_start_in", "number", "相对开始", "start_in_relative"),
        ("binary_sensor.hc_remote", "binary_sensor", "远程启动", "remote_start"),
    ]:
        ent_reg.entities[eid] = SimpleNamespace(
            entity_id=eid, device_id="hc_dev_1", domain=dom, name=nm, original_name=nm,
            translation_key=tk, device_class="", entity_category=None, disabled_by=None, supported_features=0,
        )

    native_row = {
        "did": "homeconnect:294050535841001629",
        "name": "Bosch SJS4HMB99C",
        "model": "bosch.dishwasher.sjs4hmb99c",
        "room": "",
        "path": "homeconnect:192.0.2.244:443",
        "kind": "miio_lan",
        "fallbacks": [],
        "paths": [{"name": "homeconnect:192.0.2.244:443", "kind": "miio_lan", "p50_ms": 8.0, "available": True}],
        "entities": [
            {"key": "switch_2_1", "platform": "switch", "name": "洗碗机开关", "entity_id": "switch.bosch_kai_guan"},
        ],
        "entity_groups": {"control": 1, "sensor": 0, "config": 0, "diagnostic": 0},
    }
    assert collect_bridged_ha_devices(hass, [native_row]) == []
    assert native_row["room"] == "厨房"
    assert "home_connect" in native_row["fallbacks"]
    hc_path = next(p for p in native_row["paths"] if p["name"] == "home_connect")
    assert hc_path["routable"] is False and hc_path["available"] is True
    merged_keys = {e["translation_key"] for e in native_row["entities"] if e.get("bridged_ha")}
    assert {"extra_dry", "hygiene_plus", "intensiv_zone", "start_in_relative", "remote_start"} <= merged_keys
    assert "power" not in merged_keys

    # Pinning non-routable HA fallback path is rejected cleanly by ws_path_set
    errors: list[tuple] = []
    conn = SimpleNamespace(
        user=SimpleNamespace(is_admin=True),
        send_error=lambda *a: errors.append(a),
        send_result=lambda *a: None,
    )
    rt = SimpleNamespace(
        hub=SimpleNamespace(
            devices={"homeconnect:294050535841001629": object()},
            device=lambda d: object() if d == "homeconnect:294050535841001629" else None,
        ),
        excluded=set(),
        device_payload=lambda _did: native_row,
    )
    uh_entries.append(SimpleNamespace(entry_id="uh_e1", runtime_data=rt))
    ws_path_set(hass, conn, {"id": 1, "did": "homeconnect:294050535841001629", "path": "home_connect"})
    assert errors and errors[0][1] == "invalid_path"
