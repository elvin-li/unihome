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


def test_appliances_priority_hero_bridging_and_zero_scan_fastpath():
    from custom_components.unihome.ecosystems.appliances import (
        build_appliance_hero,
        collect_bridged_ha_devices,
        sort_ecosystem_entities,
    )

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

    hass = SimpleNamespace(
        config_entries=SimpleNamespace(
            async_entries=lambda dom: [SimpleNamespace(entry_id="hc_e1", disabled_by=None, source="user")] if dom == "home_connect" else []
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
