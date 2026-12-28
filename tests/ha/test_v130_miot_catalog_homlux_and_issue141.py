"""Comprehensive v1.3.0 regression tests: MIoT Catalog, Issue #141 BLE remote, Midea HomLux BLE, and bug sweeps."""
from __future__ import annotations

import math
from types import SimpleNamespace
from typing import Any

from custom_components.unihome.bridges.esphome import (
    UniHomeEspLight,
    _kelvin_to_mireds,
    _mireds_to_kelvin,
)
from custom_components.unihome.core.latency_store import _LAST_SAVE_KEY, _get_last_save_mono
from custom_components.unihome.event import event_types, resolve_event_type, resolve_prop_event_type
from unihome.ble.ad import MFR_MIDEA_HOMLUX, Advertisement, has_relevant_ble_ad, parse_ad_structures
from unihome.ble.adapter import BleAdapter
from unihome.ble.objects import decode_object, event_args
from unihome.core import bus as topics
from unihome.core.bus import EventBus
from unihome.core.customizes.catalog import bundled_model_urn, load_market_index
from unihome.core.customizes.remote_catalog import (
    load_bundled_ble_templates,
    load_bundled_profiles,
    lookup_bundled_ble_spec_doc,
    lookup_device_profile,
)
from unihome.core.entities import Platform, build_entities
from unihome.core.hub import Hub
from unihome.core.spec import SpecLoader, parse_spec
from unihome.core.types import ActionCall, DeviceInfo, Event, PropKey, PropValue
from unihome.platforms.midea import (
    DeviceType,
    HomluxBleFanLightController,
    MideaConfig,
    MideaTransport,
    decode_homlux_adv_frame,
    decode_homlux_state_adv,
    encode_homlux_adv_frame,
    entry_platform_options,
    esphome_service_payload_for_command,
    midea_fan_delay,
    midea_fan_nature,
    midea_fan_off,
    midea_fan_on,
    midea_fan_reverse,
    midea_kelvin_to_val,
    midea_light_brightness,
    midea_light_color_temp,
    midea_light_off,
    midea_light_on,
    midea_light_scene,
    probe_midea_lan,
)
from unihome.transports.gateway_root.converters.semantics import _cube


class _DummyRouter:
    async def get_props(self, keys: Any) -> list[PropValue]:
        return []

    async def set_props(self, values: Any) -> list[PropValue]:
        return list(values)

    async def call_action(self, call: ActionCall) -> dict[str, Any]:
        return {"code": 0}


def test_miot_catalog_superset_profiles_and_offline_ble_templates() -> None:
    models_a, meta_a = load_market_index()
    models_b, _ = load_market_index()
    assert models_a is models_b
    assert len(models_a) >= 15383
    assert meta_a["model_count"] == len(models_a)
    lywx8_urn = bundled_model_urn("zerone.remote.lywx8")
    assert lywx8_urn == "urn:miot-spec-v2:device:remote-control:0000A021:zerone-lywx8:1:0000D057"

    profiles = load_bundled_profiles()
    assert len(profiles) >= 178
    light_prof = lookup_device_profile("light")
    assert light_prof is not None
    assert light_prof["homekit"]["primary_service"] == "Lightbulb"
    assert "gemini_home" in light_prof and "ha_matter" in light_prof and "xiaoai_voice" in light_prof
    remote_prof = lookup_device_profile("zerone.remote.lywx8")
    assert remote_prof is not None
    assert lookup_device_profile("nonexistent.vendor.xyz999") is None

    ble_tpls = load_bundled_ble_templates()
    assert len(ble_tpls) >= 338
    doc = lookup_bundled_ble_spec_doc(lywx8_urn)
    assert doc is not None and doc["type"] == lywx8_urn


async def test_spec_loader_o1_shard_lookup_and_offline_ble_fallback(tmp_path: Any) -> None:
    calls: list[str] = []

    class _ShardFetcher:
        async def fetch_catalog_entry(self, model: str, *, cache_dir: Any = None) -> dict[str, Any] | None:
            del cache_dir
            calls.append(f"shard:{model}")
            return {"urn": "urn:miot-spec-v2:device:curtain:0000A00C:linp-c2:1:0000C817"}

        async def fetch_index(self) -> list[dict[str, Any]]:
            calls.append("full_index")
            return []

        async def fetch_instance(self, urn: str) -> dict[str, Any]:
            calls.append(f"instance:{urn}")
            raise OSError("miot-spec offline")

    loader = SpecLoader(_ShardFetcher(), tmp_path)
    urn = await loader.urn_for_model("brandnew.curtain.2027")
    assert urn == "urn:miot-spec-v2:device:curtain:0000A00C:linp-c2:1:0000C817"
    assert calls == ["shard:brandnew.curtain.2027"]

    # Offline fallback resolves bundled BLE/Mesh template even when fetch_instance fails
    spec = await loader.get(urn)
    assert spec.service("curtain") is not None

    # Offline SpecLoader(fetcher=None) resolves zerone.remote.lywx8 end-to-end
    offline_loader = SpecLoader(None)
    lywx8_spec = await offline_loader.get_by_model("zerone.remote.lywx8")
    assert lywx8_spec.urn.name == "remote-control"


def test_178_category_primary_service_fixes() -> None:
    cases = [
        (
            "electric-blanket",
            {
                "type": "urn:miot-spec-v2:device:electric-blanket:0000A069:test-eb:1",
                "services": [
                    {
                        "iid": 2,
                        "type": "urn:miot-spec-v2:service:electric-blanket:00007844:test-eb:1",
                        "properties": [
                            {"iid": 1, "type": "urn:miot-spec-v2:property:on:00000006:test-eb:1", "format": "bool", "access": ["read", "write", "notify"]},
                            {"iid": 2, "type": "urn:miot-spec-v2:property:target-temperature:00000021:test-eb:1", "format": "uint8", "access": ["read", "write", "notify"], "unit": "celsius", "value-range": [20, 55, 1]},
                        ],
                    }
                ],
            },
            Platform.CLIMATE,
        ),
        (
            "towel-rack",
            {
                "type": "urn:miot-spec-v2:device:towel-rack:0000A09A:test-tr:1",
                "services": [
                    {
                        "iid": 2,
                        "type": "urn:miot-spec-v2:service:towel-rack:0000785D:test-tr:1",
                        "properties": [
                            {"iid": 1, "type": "urn:miot-spec-v2:property:on:00000006:test-tr:1", "format": "bool", "access": ["read", "write", "notify"]},
                            {"iid": 2, "type": "urn:miot-spec-v2:property:target-temperature:00000021:test-tr:1", "format": "uint8", "access": ["read", "write", "notify"], "unit": "celsius", "value-range": [45, 70, 1]},
                        ],
                    }
                ],
            },
            Platform.CLIMATE,
        ),
        (
            "mopping-machine",
            {
                "type": "urn:miot-spec-v2:device:mopping-machine:0000A041:test-mm:1",
                "services": [
                    {
                        "iid": 2,
                        "type": "urn:miot-spec-v2:service:mopping-machine:0000787E:test-mm:1",
                        "properties": [
                            {"iid": 1, "type": "urn:miot-spec-v2:property:status:00000007:test-mm:1", "format": "uint8", "access": ["read", "notify"], "value-list": [{"value": 1, "description": "Idle"}, {"value": 2, "description": "Sweeping"}]},
                        ],
                        "actions": [
                            {"iid": 1, "type": "urn:miot-spec-v2:action:start-sweep:00002804:test-mm:1", "in": [], "out": []},
                            {"iid": 2, "type": "urn:miot-spec-v2:action:stop-sweeping:00002805:test-mm:1", "in": [], "out": []},
                        ],
                    }
                ],
            },
            Platform.VACUUM,
        ),
        (
            "water-faucet",
            {
                "type": "urn:miot-spec-v2:device:water-faucet:0000A0B9:test-wf:1",
                "services": [
                    {
                        "iid": 2,
                        "type": "urn:miot-spec-v2:service:water-faucet:000078AD:test-wf:1",
                        "properties": [
                            {"iid": 1, "type": "urn:miot-spec-v2:property:on:00000006:test-wf:1", "format": "bool", "access": ["read", "write", "notify"]},
                        ],
                    }
                ],
            },
            Platform.VALVE,
        ),
        (
            "hood",
            {
                "type": "urn:miot-spec-v2:device:hood:0000A01B:test-hd:1",
                "services": [
                    {
                        "iid": 2,
                        "type": "urn:miot-spec-v2:service:hood:0000782B:test-hd:1",
                        "properties": [
                            {"iid": 1, "type": "urn:miot-spec-v2:property:on:00000006:test-hd:1", "format": "bool", "access": ["read", "write", "notify"]},
                        ],
                    },
                    {
                        "iid": 3,
                        "type": "urn:miot-spec-v2:service:fan-control:00007809:test-hd:1",
                        "properties": [
                            {"iid": 1, "type": "urn:miot-spec-v2:property:fan-level:00000016:test-hd:1", "format": "uint8", "access": ["read", "write", "notify"], "value-list": [{"value": 1, "description": "Low"}, {"value": 2, "description": "High"}]},
                        ],
                    },
                ],
            },
            Platform.FAN,
        ),
    ]
    for label, raw_doc, expected_platform in cases:
        ents = build_entities(parse_spec(raw_doc))
        plats = {e.platform for e in ents}
        assert expected_platform in plats, f"{label} missing {expected_platform}: got {plats}"


async def test_issue141_zerone_lywx8_8_button_planning_and_ble_dispatch() -> None:
    loader = SpecLoader(None)
    spec = await loader.get_by_model("zerone.remote.lywx8")
    ents = build_entities(spec)

    btn_ents = [e for e in ents if e.platform == Platform.EVENT and e.key.startswith("button_")]
    assert [e.key for e in btn_ents] == [f"button_{i}" for i in range(1, 9)]
    assert btn_ents[0].primary is True
    for idx, ent in enumerate(btn_ents, 1):
        assert ent.device_class == "button"
        assert event_types(ent) == ["click", "double_click", "long_press", "long_press_release"]
        assert ent.options["button_index"] == idx
        assert ent.options["source_props"] == [[2, 1094]]

    # Raw uint32 customized-property-5 sensor (2.1094) must be suppressed, battery (4.1003) kept
    sensor_keys = {(p.siid, p.piid) for e in ents if e.platform == Platform.SENSOR for p in e.props.values()}
    assert (2, 1094) not in sensor_keys
    assert (4, 1003) in sensor_keys

    # Verify all 32 button*action codes across direct MIoT EVENT, mirrored PROP, and MiBeacon v5
    action_codes = [
        (0x03, "click"),
        (0x04, "double_click"),
        (0x05, "long_press"),
        (0x0B, "long_press_release"),
    ]
    for btn_idx in range(1, 9):
        for act_hex, expected_etype in action_codes:
            raw_u32 = 0x11000000 | (act_hex << 16) | (btn_idx << 8)
            ev = Event(did="ble_lywx8", siid=2, eiid=1097, args=[{"piid": 1, "value": raw_u32}])
            pv = SimpleNamespace(siid=2, piid=1094, value=raw_u32)
            matched_ev = [e.key for e in btn_ents if resolve_event_type(e, ev) == expected_etype]
            matched_pv = [e.key for e in btn_ents if resolve_prop_event_type(e, pv) == expected_etype]
            assert matched_ev == [f"button_{btn_idx}"]
            assert matched_pv == [f"button_{btn_idx}"]

    # Parameter entries 0x14010000..0x14060000 must never fire any button
    param_ev = Event(did="ble_lywx8", siid=2, eiid=1097, args=[{"piid": 1, "value": 0x14010000}])
    assert all(resolve_event_type(e, param_ev) is None for e in btn_ents)

    # Passive MiBeacon v5 shifted EID 0x4A61 -> BleAdapter -> Hub._bridge_ble_button_event -> button_6 double_click
    le_payload = (0x11040600).to_bytes(4, "little")
    readings = decode_object(0x4A61, le_payload, model="zerone.remote.lywx8")
    assert len(readings) == 1 and readings[0].key == "button"
    assert readings[0].value == {"button": 5, "value": 0x11040600, "press": "double_click"}

    bus = EventBus()
    hub = Hub(bus, _DummyRouter(), spec_loader=loader)
    hub.start()
    try:
        hub.merge_devices(None, [DeviceInfo(did="ble_lywx8", model="zerone.remote.lywx8", urn=spec.type)])
        await hub.ensure_spec("ble_lywx8")
        seen_events: list[Event] = []
        bus.subscribe(topics.EVENT, seen_events.append)

        bus.publish(
            topics.EVENT,
            Event(did="ble_lywx8", siid=6, eiid=1, args=event_args(readings[0].value, "button")),
        )
        bridged = [e for e in seen_events if (e.siid, e.eiid) == (2, 1097)]
        assert len(bridged) == 1
        assert [e.key for e in btn_ents if resolve_event_type(e, bridged[0]) == "double_click"] == ["button_6"]
    finally:
        hub.stop()


def test_chinese_multi_button_remote_synthesis() -> None:
    zh_doc = {
        "type": "urn:miot-spec-v2:device:remote-control:0000A021:test-zh4:1",
        "services": [
            {
                "iid": 2,
                "type": "urn:miot-spec-v2:service:customized-service-for-ble:000078B4:test-zh4:1",
                "properties": [
                    {
                        "iid": 1,
                        "type": "urn:miot-spec-v2:property:customized-argument-1:0000012D:test-zh4:1",
                        "format": "uint8",
                        "access": [],
                        "value-list": [
                            {"value": 1, "description": "按键1单击"},
                            {"value": 2, "description": "按键1双击"},
                            {"value": 3, "description": "按键2单击"},
                            {"value": 4, "description": "按键2长按松开"},
                        ],
                    }
                ],
                "events": [
                    {"iid": 1093, "type": "urn:miot-spec-v2:event:customized-event-1:00005035:test-zh4:1", "arguments": [1]}
                ],
            }
        ],
    }
    ents = build_entities(parse_spec(zh_doc))
    btns = [e for e in ents if e.platform == Platform.EVENT]
    assert [b.key for b in btns] == ["button_1", "button_2"]
    ev = Event(did="d1", siid=2, eiid=1093, args=[{"piid": 1, "value": 4}])
    assert resolve_event_type(btns[0], ev) is None
    assert resolve_event_type(btns[1], ev) == "long_press_release"


async def test_midea_homlux_ble_codec_controller_and_transport() -> None:
    mac = "488027700000"
    # Verify TX packet roundtrip & 0xFE CCT cap on 6500K
    assert midea_kelvin_to_val(2700) == 0
    assert midea_kelvin_to_val(6500) == 254

    for cmd_pair in (
        midea_light_on(mac),
        midea_light_off(mac),
        midea_light_brightness(mac, 75, 4600),
        midea_light_color_temp(mac, 6500),
        midea_light_scene(mac, "明亮", 4600),
        midea_light_scene(mac, "柔和", 4600),
        *(midea_fan_on(mac, spd) for spd in range(1, 7)),
        midea_fan_off(mac),
        midea_fan_nature(mac),
        midea_fan_reverse(mac),
        *(midea_fan_delay(mac, h) for h in range(0, 7)),
    ):
        ctrl_hex, end_hex = cmd_pair.split("|")
        assert len(ctrl_hex) == 62 and len(end_hex) == 62
        d_ctrl = decode_homlux_adv_frame(ctrl_hex)
        d_end = decode_homlux_adv_frame(end_hex)
        assert d_ctrl is not None and d_ctrl.checksum_valid and d_ctrl.mac == mac
        assert d_end is not None and d_end.checksum_valid and d_end.payload[0] == 0x00

    assert len(encode_homlux_adv_frame(mac, (0x06,), 2)) == 31
    assert esphome_service_payload_for_command("fan", "客厅", 3) == {
        "service": "midea_fan",
        "data": {"name": "客厅", "value": 3},
    }

    # Passive RX 20-byte 0x81 0x53 0x01 payload + Rust ble_filter 0x06A8 acceptance
    mfr_body = bytearray(20)
    mfr_body[0:3] = b"\x81\x53\x01"
    mfr_body[3:9] = bytes.fromhex(mac)
    mfr_body[11] = 0x21  # light_on=True, fan_on=True, fan_reverse=True
    mfr_body[12] = 0x02  # fan_nature=True
    mfr_body[14] = 0xFF  # brightness=100%, scene="明亮"
    mfr_body[15] = 0xFF  # invalid CCT placeholder -> None
    mfr_body[16:18] = (120).to_bytes(2, "big")  # 120 minutes (2h)
    mfr_body[18] = 4  # zero-based -> speed 5

    raw_ad = bytes([23, 0xFF, 0xA8, 0x06, *mfr_body])
    assert has_relevant_ble_ad(raw_ad) is True
    assert has_relevant_ble_ad(raw_ad[:22]) is False
    parsed_ad = parse_ad_structures("48:80:27:70:00:00", -55, raw_ad)
    assert MFR_MIDEA_HOMLUX in parsed_ad.manufacturer_data

    st = decode_homlux_state_adv(bytes(mfr_body))
    assert st is not None
    assert st.mac == mac
    assert st.light_on is True and st.fan_on is True and st.fan_reverse is True and st.fan_nature is True
    assert st.brightness == 100 and st.scene == "明亮"
    assert st.color_temp is None
    assert st.timer_minutes == 120 and st.fan_speed == 5

    # Smart-toggle & pending_kelvin guard in HomluxBleFanLightController
    tx_log: list[str] = []

    async def _rec_tx(pkt: str) -> None:
        tx_log.append(pkt)

    now = [100.0]
    ctrl = HomluxBleFanLightController(mac=mac, tx_callback=_rec_tx, clock=lambda: now[0])
    ctrl.apply_state_adv(bytes(mfr_body))
    assert ctrl.ever_seen is True and ctrl.light_on is True
    # Duplicate set_light_on(True) when already confirmed on must NOT send toggle 0x06!
    assert await ctrl.set_light_on(True) == ""
    assert tx_log == []
    # Pending CCT is carried into subsequent 0x5B brightness within 15s even before BLE broadcast confirms
    await ctrl.set_color_temp(3200)
    await ctrl.set_brightness(60)
    assert len(tx_log) == 2
    brt_dec = decode_homlux_adv_frame(tx_log[-1].split("|")[0])
    assert brt_dec is not None and brt_dec.payload[0] == 0x5B and brt_dec.payload[2] == midea_kelvin_to_val(3200)

    # Full MideaTransport + BleAdapter + EspHomeManager execute_service integration
    sent_esphome: list[tuple[str, str, dict[str, Any]]] = []

    class _FakeEspHomeMgr:
        def __init__(self) -> None:
            self._nodes = {"ble-4": object()}

        async def execute_service(self, nid: str, svc: str, data: dict[str, Any]) -> bool:
            sent_esphome.append((nid, svc, dict(data)))
            return True

    bus = EventBus()
    ble_adapter = BleAdapter(bus)
    specs = SpecLoader(None)
    cfg = MideaConfig(host="ble", device_type=DeviceType.HOMLUX_BLE, mac="48:80:27:70:00:00", name="餐厅风扇灯")
    tr = MideaTransport(bus, [cfg], spec_loader=specs, esphome_manager=_FakeEspHomeMgr(), ble_adapter=ble_adapter)
    await tr.start()
    try:
        did = "midea:488027700000"
        spec = await specs.get_by_model("midea.fan.homlux_ble")
        ents = build_entities(spec)
        plats = {e.platform for e in ents}
        assert {Platform.FAN, Platform.LIGHT, Platform.BUTTON}.issubset(plats)

        # Ingest passive broadcast through BleAdapter
        ble_adapter.ingest_advertisement(
            Advertisement(mac="48:80:27:70:00:00", rssi=-50, manufacturer_data={MFR_MIDEA_HOMLUX: bytes(mfr_body)})
        )
        got = await tr.get_props([PropKey(did, 2, 1), PropKey(did, 2, 2), PropKey(did, 3, 1)])
        assert [pv.value for pv in got] == [True, 5, True]

        # Write fan speed 3 + light off via MideaTransport -> dispatches through ESPHome send_raw_hex
        res = await tr.set_props([PropValue(PropKey(did, 2, 2), 3), PropValue(PropKey(did, 3, 1), False)])
        assert all(r.code == 0 for r in res)
        assert len(sent_esphome) == 2
        assert sent_esphome[0][0] == "ble-4" and sent_esphome[0][1] == "send_raw_hex"

        # Pair button action (4, 1)
        act_res = await tr.call_action(ActionCall(did=did, siid=4, aiid=1))
        assert act_res["code"] == 0 and len(sent_esphome) == 3
    finally:
        await tr.stop()

    # entry_platform_options & probe_midea_lan support host-less homlux_ble config
    norm_opts = entry_platform_options({"midea": {"devices": [{"device_type": "homlux_ble", "mac": "48:80:27:70:00:00"}]}})
    assert norm_opts is not None and norm_opts["transports"]["lan"][0]["host"] == "ble"
    probe = await probe_midea_lan("", device_type=DeviceType.HOMLUX_BLE, mac="48:80:27:70:00:00")
    assert probe["reachable"] is True and probe["mac"] == "488027700000"


def test_pre130_bug_sweep_guards() -> None:
    assert _cube(True) == {}
    assert _cube(False) == {}
    assert _cube(0) == {"action": "shake"}

    for bad in (None, True, False, 0, -50, math.nan, math.inf, -math.inf):
        assert _mireds_to_kelvin(bad) is None
        assert _kelvin_to_mireds(bad) is None
    assert _mireds_to_kelvin(250) == 4000
    assert _kelvin_to_mireds(4000) == 250.0
    assert UniHomeEspLight._map_color_mode_single(True) is None

    fake_hass = SimpleNamespace(data={_LAST_SAVE_KEY: True})
    assert _get_last_save_mono(fake_hass) is None
    fake_hass.data[_LAST_SAVE_KEY] = 42.5
    assert _get_last_save_mono(fake_hass) == 42.5


def test_all_338_ble_templates_vendor_namespace_and_zero_entity_explosion() -> None:
    """Pillar I-A: All 338 bundled BLE templates expand with segs[5] vendor tag & zero fake-switch explosion."""
    from unihome.core.customizes.remote_catalog import expand_compact_ble_template

    templates = load_bundled_ble_templates()
    assert len(templates) >= 338

    zero_active: list[str] = []
    active_counts: dict[str, list[str]] = {}
    for key, tpl in templates.items():
        urn = key if key.startswith("urn:") else str(tpl.get("u") or f"urn:miot-spec-v2:device:generic:0000A000:{key}:1")
        doc = expand_compact_ble_template(urn, tpl)
        ents = build_entities(parse_spec(doc))
        act = [e.key for e in ents if not e.disabled]
        active_counts[key] = act
        if not act:
            zero_active.append(key)

    assert zero_active == [], f"Templates with zero active entities: {zero_active}"
    # 灵动通断器 lemesh.switch.sw0a02: only primary switch_2 active, internal remote/iv registers disabled
    sw0a02_urn = bundled_model_urn("lemesh.switch.sw0a02")
    assert sw0a02_urn is not None
    sw0a02_doc = lookup_bundled_ble_spec_doc(sw0a02_urn)
    assert sw0a02_doc is not None
    vendor_svcs = [s["type"] for s in sw0a02_doc["services"] if s["iid"] >= 5]
    assert vendor_svcs and all(t.startswith("urn:lemesh-spec:service:") for t in vendor_svcs)
    sw0a02_ents = build_entities(parse_spec(sw0a02_doc))
    assert [e.key for e in sw0a02_ents if not e.disabled] == ["switch_2"]
    assert sum(1 for e in sw0a02_ents if e.disabled) >= 18
    # ainice.sensor_occupy.rd: 1 active occupancy binary_sensor, 0 fake zone-register switches active
    ainice_urn = bundled_model_urn("ainice.sensor_occupy.rd")
    assert ainice_urn is not None and active_counts.get(ainice_urn) == ["binary_sensor_2_1"]


async def test_spec_driven_power_topology_sensor_local_read_and_mesh_antiflood() -> None:
    """Pillar I-B: Mains BLE Mesh sensors unlock local reads while coin-cell BLE stays sleepy & breakers stay calm."""
    from custom_components.unihome.bridges.omni_bridge import SmartCoreOmniManager
    from custom_components.unihome.core.supervisor import ReadScheduler
    from unihome.core.device_classify import (
        extract_telemetry_sensor_keys,
        is_mains_mesh_device,
        spec_has_battery,
    )
    from unihome.transports.esphome_mesh.pool import EspHomeProxyPool, ProxyCandidate
    from unihome.transports.esphome_mesh.state import MeshStateStore

    # 1) Generic mains-powered BLE Mesh radar + illuminance sensor (not in any hardcoded model list)
    mains_sensor_spec = parse_spec({
        "type": "urn:miot-spec-v2:device:occupancy-sensor:0000A0BF:future-mmw27:1",
        "services": [
            {
                "iid": 2,
                "type": "urn:miot-spec-v2:service:occupancy-sensor:000078C0:future-mmw27:1",
                "properties": [
                    {"iid": 1, "type": "urn:miot-spec-v2:property:occupancy-status:00000166:future-mmw27:1", "format": "uint8", "access": ["read", "notify"]},
                    {"iid": 2, "type": "urn:miot-spec-v2:property:illumination:0000004E:future-mmw27:1", "format": "float", "access": ["read", "notify"]},
                ],
            }
        ],
    })
    mains_info = DeviceInfo(did="blt.3.futuremmw", model="future.sensor_occupy.mmw27", protocol="mesh", online=True)
    assert spec_has_battery(mains_sensor_spec) is False
    assert is_mains_mesh_device(mains_info, mains_sensor_spec) is True
    tkeys = extract_telemetry_sensor_keys("blt.3.futuremmw", mains_sensor_spec)
    assert {(k.siid, k.piid) for k in tkeys} == {(2, 1), (2, 2)}

    # 2) Coin-cell BLE temperature/humidity sensor with battery service -> remains wake-protected
    batt_sensor_spec = parse_spec({
        "type": "urn:miot-spec-v2:device:temperature-humidity-sensor:0000A014:miaomiaoce-t2:1",
        "services": [
            {
                "iid": 2,
                "type": "urn:miot-spec-v2:service:temperature-humidity-sensor:00007814:miaomiaoce-t2:1",
                "properties": [
                    {"iid": 1, "type": "urn:miot-spec-v2:property:temperature:00000020:miaomiaoce-t2:1", "format": "float", "access": ["read", "notify"]},
                ],
            },
            {
                "iid": 3,
                "type": "urn:miot-spec-v2:service:battery:00007805:miaomiaoce-t2:1",
                "properties": [
                    {"iid": 1, "type": "urn:miot-spec-v2:property:battery-level:00000014:miaomiaoce-t2:1", "format": "uint8", "access": ["read", "notify"]},
                ],
            },
        ],
    })
    batt_info = DeviceInfo(did="blt.4.thcoin", model="miaomiaoce.sensor_ht.t2", protocol="mesh", online=True)
    assert spec_has_battery(batt_sensor_spec) is True
    assert is_mains_mesh_device(batt_info, batt_sensor_spec) is False

    # 3) Pure Mesh actuator (灵动通断器 lemesh.switch.sw0a02): 0 telemetry keys & silence_limit >= 1800s after toggles
    loader = SpecLoader(None)
    sw_spec = await loader.get_by_model("lemesh.switch.sw0a02")
    sw_info = DeviceInfo(did="1142009999", model="lemesh.switch.sw0a02", protocol="mesh", online=True)
    assert is_mains_mesh_device(sw_info, sw_spec) is True
    assert extract_telemetry_sensor_keys("1142009999", sw_spec) == []
    fake_sched_rt = SimpleNamespace(
        hub=SimpleNamespace(
            device=lambda d: sw_info if d == "1142009999" else mains_info,
            spec_for=lambda d: sw_spec if d == "1142009999" else mains_sensor_spec,
        )
    )
    clk = [0.0]
    sched = ReadScheduler(fake_sched_rt, clock=lambda: clk[0])
    for ts in (10.0, 20.0, 30.0, 40.0, 50.0):
        clk[0] = ts
        sched.note_push("1142009999")
        sched.note_push("blt.3.futuremmw")
    assert sched.silence_limit("1142009999") >= 1800.0
    assert sched.silence_limit("blt.3.futuremmw") < 600.0

    # 4) Hub memoizes -4004 unsupported read keys & excludes them from select_catchup_keys
    class _Neg4004Router:
        async def get_props(self, keys: Any) -> list[PropValue]:
            return [PropValue(k, None, code=-4004 if (k.siid, k.piid) == (2, 2) else 0) for k in keys]

        async def set_props(self, values: Any) -> list[PropValue]:
            return list(values)

        async def call_action(self, call: ActionCall) -> dict[str, Any]:
            del call
            return {"code": 0}

    bus = EventBus()
    hub = Hub(bus, _Neg4004Router(), spec_loader=loader)
    hub.merge_devices(None, [sw_info])
    k_ok = PropKey("1142009999", 2, 1)
    k_bad = PropKey("1142009999", 2, 2)
    await hub.get_props([k_ok, k_bad])
    assert k_bad in hub._unsupported_read_keys
    import time as _t
    chosen_keys, _reason = hub.select_catchup_keys("1142009999", [k_ok, k_bad], stale_after_s=60.0, now=_t.monotonic() + 120.0)
    assert chosen_keys == [k_ok]

    # 5) EspHomeProxyPool skips fragile inline breakers (lemesh.switch.*) as GATT proxy when healthy nodes exist
    pool = EspHomeProxyPool(
        BleAdapter(bus),
        MeshStateStore(),
        model_for_address=lambda mac: "lemesh.switch.sw0a02" if mac.endswith("AA:01") else "yeelink.light.lamp27",
    )
    pool._clients = {
        "ble-1": SimpleNamespace(connected=True, connections_free=2, supports_adv_tx=True),
        "ble-2": SimpleNamespace(connected=True, connections_free=2, supports_adv_tx=True),
    }
    now_mono = 1000.0
    pool._candidates = {
        ("ble-1", "11:22:33:44:AA:01"): ProxyCandidate("ble-1", "11:22:33:44:AA:01", 0, -45, now_mono, ema_rssi=-45.0),
        ("ble-2", "11:22:33:44:BB:02"): ProxyCandidate("ble-2", "11:22:33:44:BB:02", 0, -62, now_mono, ema_rssi=-62.0),
    }
    best_cand = pool.select_best_candidate(now=now_mono)
    assert best_cand is not None and best_cand.ble_mac == "11:22:33:44:BB:02"

    # 6) Bridge-only permille CCT lamp (0..1000) maps 4600K linearly to 500 instead of mireds
    recorded_sets: list[tuple[str, dict[tuple[int, int], Any]]] = []

    async def _fake_async_set(did: str, mapping: dict[tuple[int, int], Any]) -> None:
        recorded_sets.append((did, dict(mapping)))

    fake_rt = SimpleNamespace(
        available=lambda _did: True,
        value=lambda _did, s, p: True if (s, p) == (2, 1) else (500 if (s, p) == (2, 3) else 80),
        async_set=_fake_async_set,
        hub=None,
        manager=None,
        bridge_only=("lamp_r",),
    )
    omni = SmartCoreOmniManager(SimpleNamespace(states=None, bus=None, loop=None), fake_rt)
    lamp_desc = SimpleNamespace(
        key="light",
        platform=Platform.LIGHT,
        primary=True,
        name="右台灯",
        unit=None,
        device_class=None,
        props={
            "on": SimpleNamespace(siid=2, piid=1),
            "brightness": SimpleNamespace(siid=2, piid=2),
            "color_temp": SimpleNamespace(siid=2, piid=3),
        },
        options={"brightness_range": (1, 100), "color_temp_kelvin": (0, 1000)},
    )
    st_str, lamp_attrs = omni._bridge_only_state_attrs("lamp_r", SimpleNamespace(name="右台灯"), lamp_desc)
    assert st_str == "on"
    assert lamp_attrs["color_temp_kelvin"] == 4600
    omni._bridge_only_desc_map["light.unihome_bo_lamp_r_light"] = ("lamp_r", lamp_desc)
    await omni._execute_bridge_only_fallback(
        "light.unihome_bo_lamp_r_light",
        "lamp_r",
        "light",
        "turn_on",
        {"brightness_pct": 80, "color_temp_kelvin": 4600},
        None,
        0,
    )
    assert recorded_sets[-1] == ("lamp_r", {(2, 1): True, (2, 2): 80, (2, 3): 500})


def test_camera_multi_evidence_liveness_homekit_g2h_and_direct_rtsp() -> None:
    """Pillar II: Chinese-renamed HomeKit G2H (主卧摄像头) & 2-session RTSP (厨房摄像头) stay online accurately."""
    from custom_components.unihome.ecosystems.appliances import _merge_ha_into_native
    from custom_components.unihome.video.g2h import _is_likely_camera_mdns
    from custom_components.unihome.video.manager import VideoManager

    # 1) Chinese-renamed HomeKit camera mDNS ("主卧摄像头._hap._tcp.local.") recognized via HAP ci=17 & CH-H01
    assert _is_likely_camera_mdns("_hap._tcp.local.", "主卧摄像头._hap._tcp.local.", md_raw="", ci_raw="17") is True
    assert _is_likely_camera_mdns("_hap._tcp.local.", "主卧摄像头._hap._tcp.local.", md_raw="CH-H01", ci_raw="") is True
    assert _is_likely_camera_mdns("_hap._tcp.local.", "客厅智能插座._hap._tcp.local.", md_raw="SP-EUC01", ci_raw="7") is False

    # 2) appliances._merge_ha_into_native promotes cloud-offline G2H to online via live homekit_controller entities
    native_row: dict[str, Any] = {
        "did": "lumi.54ef44123456",
        "name": "主卧摄像头",
        "model": "lumi.camera.gwagl02",
        "online": False,
        "path": None,
        "paths": [],
        "fallbacks": [],
        "entities": [],
    }
    fake_ent = SimpleNamespace(
        entity_id="camera.zhu_wo_she_xiang_tou",
        disabled_by=None,
        hidden_by=None,
        entity_category=None,
        name="主卧摄像头",
        original_name="Camera",
        device_class=None,
        original_device_class=None,
    )
    fake_states = {
        "camera.zhu_wo_she_xiang_tou": SimpleNamespace(state="idle", attributes={"friendly_name": "主卧摄像头"}),
    }
    _merge_ha_into_native(
        native_row,
        SimpleNamespace(id="dev_g2h"),
        "homekit_controller",
        "主卧",
        [fake_ent],
        fake_states,
    )
    assert native_row["online"] is True
    assert native_row["path"] == "homekit_controller"

    # 3) VideoManager.is_camera_lan_online fuses HAP port / host_alive / direct RTSP port liveness
    vm = VideoManager.__new__(VideoManager)
    vm.hass = None
    vm.runtime = None
    vm._configs = {
        "cam_g2h": {
            "mode": "g2h_ram",
            "host": "192.168.1.66",
            "mac": "54:EF:44:12:34:56",
            "did": "lumi.54ef44123456",
            "hap_port": 51827,
        },
        "cam_kitchen": {
            "mode": "direct_rtsp",
            "host": "192.168.1.88",
            "rtsp_url": "rtsp://admin:pwd@192.168.1.88:554/stream1",
        },
    }
    vm._stopped = False
    vm._stop_epoch = 0
    vm._mdns_cache = [
        {"host": "192.168.1.66", "mac": "54:EF:44:12:34:56", "hap_port": 51827},
    ]
    vm._host_open_ports = {
        "192.168.1.66": {51827},
        "192.168.1.88": {554},
    }
    vm._g2h_rtsp_ready_until = {}
    vm._host_alive = {"192.168.1.66": True}
    assert vm.is_camera_lan_online(did="lumi.54ef44123456", mac="54:EF:44:12:34:56") is True
    assert vm.is_camera_lan_online(host="192.168.1.88") is True
    assert vm.is_camera_lan_online(host="192.168.1.199") is False


def test_homekit_all_domains_validate_against_real_ha2026_voluptuous_schemas() -> None:
    """Pillar III: Sanitized HomeKit commands pass HA 2026 service schema contracts across all domains."""
    import os
    from pathlib import Path
    import subprocess
    import sys
    import textwrap

    from custom_components.unihome.bridges.omni_bridge import SmartCoreOmniManager

    # 1) Pure-Python strict HA 2026 schema contract check (always runs, including stub-only CI)
    l_on = SmartCoreOmniManager._sanitize_ha_service_calls(
        "light",
        "turn_on",
        {"brightness": 180, "brightness_pct": 75, "color_temp": 250, "hs_color": [20.0, 30.0]},
    )
    assert l_on == [("turn_on", {"brightness_pct": 75, "color_temp_kelvin": 4000})]
    assert SmartCoreOmniManager._sanitize_ha_service_calls("light", "turn_off", {"brightness": 50}) == [
        ("turn_off", {})
    ]

    c_calls = SmartCoreOmniManager._sanitize_ha_service_calls(
        "climate",
        "set_temperature",
        {
            "hvac_mode": "cool",
            "temperature": 24.5,
            "fan_mode": "high",
            "swing_mode": "vertical",
            "rotation_speed": 80,
        },
    )
    assert c_calls == [
        ("set_temperature", {"hvac_mode": "cool", "temperature": 24.5}),
        ("set_fan_mode", {"fan_mode": "high"}),
        ("set_swing_mode", {"swing_mode": "vertical"}),
    ]

    f_calls = SmartCoreOmniManager._sanitize_ha_service_calls(
        "fan", "turn_on", {"percentage": 66, "oscillating": True, "direction": "reverse"}
    )
    assert f_calls == [
        ("turn_on", {"percentage": 66}),
        ("oscillate", {"oscillating": True}),
        ("set_direction", {"direction": "reverse"}),
    ]

    cv_calls = SmartCoreOmniManager._sanitize_ha_service_calls(
        "cover", "set_cover_position", {"position": 40, "tilt_position": 75}
    )
    assert cv_calls == [
        ("set_cover_position", {"position": 40}),
        ("set_cover_tilt_position", {"tilt_position": 75}),
    ]

    h_calls = SmartCoreOmniManager._sanitize_ha_service_calls(
        "humidifier", "turn_on", {"humidity": 55, "mode": "normal"}
    )
    assert h_calls == [
        ("turn_on", {}),
        ("set_humidity", {"humidity": 55}),
        ("set_mode", {"mode": "normal"}),
    ]

    assert SmartCoreOmniManager._sanitize_ha_service_calls("valve", "open_valve", {"extra": 1}) == [
        ("open_valve", {})
    ]

    wh_calls = SmartCoreOmniManager._sanitize_ha_service_calls(
        "water_heater", "set_temperature", {"temperature": 55.0, "_turn_on_first": True}
    )
    assert wh_calls == [
        ("turn_on", {}),
        ("set_temperature", {"temperature": 55.0}),
    ]

    # 2) When full Home Assistant + Voluptuous are installed in site-packages, also run real Voluptuous schemas
    repo_root = str(Path(__file__).resolve().parents[2])
    clean_env = {**os.environ, "PYTHONPATH": repo_root}
    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            "import homeassistant.components.climate.const, homeassistant.helpers.config_validation, voluptuous",
        ],
        cwd=repo_root,
        env=clean_env,
        capture_output=True,
        check=False,
    )
    if probe.returncode != 0:
        return

    script = textwrap.dedent(
        """
        from homeassistant.components.climate.const import (
            SERVICE_SET_FAN_MODE,
            SERVICE_SET_HVAC_MODE,
            SERVICE_SET_SWING_MODE,
            SERVICE_SET_TEMPERATURE as CLIMATE_SET_TEMP,
        )
        from homeassistant.components.light import LIGHT_TURN_ON_SCHEMA
        from homeassistant.helpers import config_validation as cv
        import voluptuous as vol
        from custom_components.unihome.bridges.omni_bridge import SmartCoreOmniManager

        light_on_schema = vol.Schema(LIGHT_TURN_ON_SCHEMA)
        light_off_schema = cv.make_entity_service_schema({vol.Optional("transition"): cv.positive_float, vol.Optional("flash"): cv.string})
        climate_schemas = {
            "turn_on": cv.make_entity_service_schema({}),
            "turn_off": cv.make_entity_service_schema({}),
            CLIMATE_SET_TEMP: cv.make_entity_service_schema({
                vol.Optional("temperature"): vol.Coerce(float),
                vol.Optional("target_temp_high"): vol.Coerce(float),
                vol.Optional("target_temp_low"): vol.Coerce(float),
                vol.Optional("hvac_mode"): cv.string,
            }),
            SERVICE_SET_HVAC_MODE: cv.make_entity_service_schema({vol.Required("hvac_mode"): cv.string}),
            SERVICE_SET_FAN_MODE: cv.make_entity_service_schema({vol.Required("fan_mode"): cv.string}),
            SERVICE_SET_SWING_MODE: cv.make_entity_service_schema({vol.Required("swing_mode"): cv.string}),
        }
        fan_schemas = {
            "turn_on": cv.make_entity_service_schema({vol.Optional("percentage"): vol.All(vol.Coerce(int), vol.Range(min=0, max=100)), vol.Optional("preset_mode"): cv.string}),
            "turn_off": cv.make_entity_service_schema({}),
            "set_percentage": cv.make_entity_service_schema({vol.Required("percentage"): vol.All(vol.Coerce(int), vol.Range(min=0, max=100))}),
            "oscillate": cv.make_entity_service_schema({vol.Required("oscillating"): cv.boolean}),
            "set_direction": cv.make_entity_service_schema({vol.Required("direction"): cv.string}),
        }
        cover_schemas = {
            "open_cover": cv.make_entity_service_schema({}),
            "close_cover": cv.make_entity_service_schema({}),
            "stop_cover": cv.make_entity_service_schema({}),
            "set_cover_position": cv.make_entity_service_schema({vol.Required("position"): vol.All(vol.Coerce(int), vol.Range(min=0, max=100))}),
            "set_cover_tilt_position": cv.make_entity_service_schema({vol.Required("tilt_position"): vol.All(vol.Coerce(int), vol.Range(min=0, max=100))}),
        }
        humidifier_schemas = {
            "turn_on": cv.make_entity_service_schema({}),
            "turn_off": cv.make_entity_service_schema({}),
            "set_humidity": cv.make_entity_service_schema({vol.Required("humidity"): vol.All(vol.Coerce(int), vol.Range(min=0, max=100))}),
            "set_mode": cv.make_entity_service_schema({vol.Required("mode"): cv.string}),
        }
        valve_schemas = {
            "open_valve": cv.make_entity_service_schema({}),
            "close_valve": cv.make_entity_service_schema({}),
            "stop_valve": cv.make_entity_service_schema({}),
            "set_valve_position": cv.make_entity_service_schema({vol.Required("position"): vol.All(vol.Coerce(int), vol.Range(min=0, max=100))}),
        }
        wh_schemas = {
            "turn_on": cv.make_entity_service_schema({}),
            "turn_off": cv.make_entity_service_schema({}),
            "set_temperature": cv.make_entity_service_schema({vol.Required("temperature"): vol.Coerce(float), vol.Optional("operation_mode"): cv.string}),
        }
        for svc, params in SmartCoreOmniManager._sanitize_ha_service_calls(
            "light", "turn_on", {"brightness": 180, "brightness_pct": 75, "color_temp": 250, "hs_color": [20.0, 30.0]}
        ):
            assert svc == "turn_on"
            light_on_schema(params)
        for _svc, params in SmartCoreOmniManager._sanitize_ha_service_calls("light", "turn_off", {}):
            light_off_schema({"entity_id": "light.desk", **params})
        for svc, params in SmartCoreOmniManager._sanitize_ha_service_calls(
            "climate",
            "set_temperature",
            {"hvac_mode": "cool", "temperature": 24.5, "fan_mode": "high", "swing_mode": "vertical", "rotation_speed": 80},
        ):
            climate_schemas[svc]({"entity_id": "climate.ac", **params})
        for svc, params in SmartCoreOmniManager._sanitize_ha_service_calls(
            "fan", "turn_on", {"percentage": 66, "oscillating": True, "direction": "reverse"}
        ):
            fan_schemas[svc]({"entity_id": "fan.ceiling", **params})
        for svc, params in SmartCoreOmniManager._sanitize_ha_service_calls(
            "cover", "set_cover_position", {"position": 40, "tilt_position": 75}
        ):
            cover_schemas[svc]({"entity_id": "cover.blinds", **params})
        for svc, params in SmartCoreOmniManager._sanitize_ha_service_calls(
            "humidifier", "turn_on", {"humidity": 55, "mode": "normal"}
        ):
            humidifier_schemas[svc]({"entity_id": "humidifier.room", **params})
        for svc, params in SmartCoreOmniManager._sanitize_ha_service_calls("valve", "open_valve", {"extra": 1}):
            valve_schemas[svc]({"entity_id": "valve.main", **params})
        for svc, params in SmartCoreOmniManager._sanitize_ha_service_calls(
            "water_heater", "set_temperature", {"temperature": 55.0, "_turn_on_first": True}
        ):
            wh_schemas[svc]({"entity_id": "water_heater.boiler", **params})
        """
    )
    subprocess.run(
        [sys.executable, "-c", script],
        cwd=repo_root,
        env=clean_env,
        check=True,
    )


async def test_multi_protocol_anti_storm_ttl0_direct_mains_sensor_lit_wake_and_quieter_rssi() -> None:
    """Pillar IV: Multi-proxy Segment-ACK anti-storm, TTL=0->TTL=4 zero-relay TX, runtime Spec mains sensor unlock, LIT wake-window, and Matter 1.4.2 Quieter Reporting."""
    import asyncio
    import struct
    import time

    from unihome.ble import mesh as meshmod
    from unihome.ble.adapter import BleKeyInfo, BleSettings, CachedKeyProvider
    from unihome.ble.mibeacon import build_frame
    from unihome.transports.base import NotSupported
    from unihome.transports.esphome_mesh.state import MeshDeviceSpec, MeshStateStore
    from unihome.transports.esphome_mesh.transport import EspHomeMeshTransport, _is_sleepy_mesh_device

    net_key = bytes.fromhex("0102030405060708090a0b0c0d0e0f10")
    app_key = bytes.fromhex("100f0e0d0c0b0a090807060504030201")

    # 1) GATT Proxy fixed control-group blacklist chunks encode 0xFFFC, 0xFFFD, 0xFFFE
    add_chunks = meshmod.build_proxy_config_add_addresses(
        net_key=net_key, iv_index=0, seq=7, src=0x7E88, mtu=64
    )
    assert len(add_chunks) == 1
    dec_cfg = meshmod.decrypt_network_pdu(add_chunks[0][1:], net_key, 0, is_proxy_config=True)
    assert dec_cfg is not None and dec_cfg.ctl is True and dec_cfg.ttl == 0
    assert dec_cfg.transport_pdu == bytes([meshmod.PROXY_CFG_ADD_ADDRESSES, 0xFF, 0xFC, 0xFF, 0xFD, 0xFF, 0xFE])

    # 2) 5-proxy concurrent segmented RX emits exactly 1 hop-capped Segment ACK onto the single closest proxy
    bus = EventBus()
    state = MeshStateStore(
        net_key=net_key,
        app_key=app_key,
        seq=500,
        devices={
            "sw_seg": MeshDeviceSpec(did="sw_seg", mac="AA:BB:CC:11:22:10", pri_address=0x0010, model="lemesh.switch.sw0a02", category="switch"),
            "sens_mains": MeshDeviceSpec(did="sens_mains", mac="AA:BB:CC:11:22:20", pri_address=0x0020, model="future.sensor_occupy.mmw27", category="sensor"),
            "sens_es2": MeshDeviceSpec(did="sens_es2", mac="AA:BB:CC:11:22:21", pri_address=0x0021, model="linp.sensor_occupy.es2", category="sensor"),
        },
    )
    adp = BleAdapter(bus)
    tr = EspHomeMeshTransport(bus, state, adapter=adp, ack_timeout_s=1.2)
    assert tr.decoder is not None

    proxy_tx_log: dict[str, list[bytes]] = {f"px{i}": [] for i in range(1, 6)}

    class _AdvProxyClient:
        def __init__(self, pid: str) -> None:
            self.name = pid
            self.connected = True
            self.supports_adv_tx = True
            self.connections_free = 0

        async def send_adv_mesh_pdu(self, pdu: Any) -> bool:
            if isinstance(pdu, (list, tuple)):
                proxy_tx_log[self.name].extend(bytes(x) for x in pdu)
            else:
                proxy_tx_log[self.name].append(bytes(pdu))
            return True

        async def close(self) -> None:
            self.connected = False

    for i in range(1, 6):
        pid = f"px{i}"
        tr.pool._clients[pid] = _AdvProxyClient(pid)
        tr.pool.observe_device_rssi("sw_seg", pid, -52 if i == 3 else (-75 - i * 2))
        tr.pool.observe_device_rssi("sens_mains", pid, -58 if i == 2 else -82)

    node_tx = meshmod.MeshDecoder(net_key, app_key, iv_index=0, own_address=0x0010)
    long_status = meshmod.OP_MIOT_STATUS + bytes([2, 1]) + b"segmented-miot-payload-data"
    seg_pdus, _ = node_tx.build_access_pdus(state.unicast_address, long_status, seq=40, ttl=7)
    assert len(seg_pdus) >= 2
    relayed_seg_pdus, _ = node_tx.build_access_pdus(state.unicast_address, long_status, seq=40, ttl=6)

    # All 5 proxies + relayed copy deliver the segmented status burst concurrently
    for i in range(1, 6):
        pid = f"px{i}"
        for sp in seg_pdus:
            adp.ingest_mesh_pdu(sp, source_node=pid, rssi=-52 if i == 3 else -78, adv_mac="AA:BB:CC:11:22:10")
            tr.pool._schedule_pending_segment_acks()
    for rp in relayed_seg_pdus:
        adp.ingest_mesh_pdu(rp, source_node="px1", rssi=-80)
        tr.pool._schedule_pending_segment_acks()
    await asyncio.sleep(0.06)

    total_acks = sum(len(v) for v in proxy_tx_log.values())
    assert total_acks == 1, f"Expected 1 anti-storm Segment ACK across 5 proxies, got {proxy_tx_log}"
    assert len(proxy_tx_log["px3"]) == 1  # Routed strictly to strongest-RSSI proxy px3 (-52 dBm)
    dec_ack = meshmod.decrypt_network_pdu(proxy_tx_log["px3"][0], net_key, 0)
    assert dec_ack is not None and dec_ack.ctl is True and dec_ack.ttl == 2  # Hop-capped TTL=2 (not 7)

    # 3) Runtime Spec power topology unlocks mains BLE Mesh sensor while linp.sensor_occupy.es2 stays sleepy
    assert _is_sleepy_mesh_device(state.devices["sens_es2"]) is True
    assert _is_sleepy_mesh_device(state.devices["sens_mains"]) is True  # Before spec topology arrives
    with __import__("pytest").raises(NotSupported):
        await tr.get_props([PropKey("sens_es2", 2, 1)])
    tr.set_device_power_topology("sens_mains", mains_powered=True)
    assert _is_sleepy_mesh_device(state.devices["sens_mains"]) is False
    state.devices["sens_mains"].formats[(2, 1)] = "uint8"

    # 4) Near-field (-58 dBm on px2) get_props starts with TTL=0 (zero relays!) and seamlessly escalates to TTL=4 after 0.45s if needed
    sent_ttls: list[int] = []

    async def _intercept_send(pdus: list[bytes], **kw: Any) -> tuple[bool, str, str]:
        dec_tx = meshmod.decrypt_network_pdu(pdus[0], net_key, state.tx_iv_index)
        assert dec_tx is not None
        sent_ttls.append(dec_tx.ttl)
        if len(sent_ttls) == 2:
            # Simulate node replying once TTL=4 fallback fires
            reply_pdu = meshmod.build_unsegmented_access_pdu(
                net_key=net_key,
                app_key=app_key,
                iv_index=state.iv_index,
                seq=900,
                src=0x0020,
                dst=state.unicast_address,
                access=meshmod.OP_MIOT_STATUS + bytes([2, 1, 1, 0, 0, 0, 1, 0]),
            )
            adp.ingest_mesh_pdu(reply_pdu, source_node="px2", rssi=-58)
        return True, "adv_0x2a", "adv_0x2a(px2)"

    orig_send = tr.pool.send_mesh_pdus_detailed
    tr.pool.send_mesh_pdus_detailed = _intercept_send  # type: ignore[method-assign]
    try:
        got_vals = await tr.get_props([PropKey("sens_mains", 2, 1)])
        assert len(got_vals) == 1 and got_vals[0].code == 0 and got_vals[0].value == 1
        assert sent_ttls == [0, 4]  # Attempt 1: TTL=0 zero-relay direct TX; Attempt 2: 0.45s TTL=4 fallback!
    finally:
        tr.pool.send_mesh_pdus_detailed = orig_send  # type: ignore[method-assign]

    # 5) Matter 1.4 ICD LIT wake-window callback fires immediately on passive BLE RX & passive PROP warms sleepy cache
    woke_hits: list[float] = []
    assert tr.in_wake_window("sens_es2") is False
    assert tr.enqueue_wake_window_callback("sens_es2", lambda: woke_hits.append(time.monotonic())) is False
    assert woke_hits == []
    from unihome.core.types import TransportKind
    bus.publish(topics.PROP, PropValue(PropKey("sens_es2", 2, 1), True, code=0, source=TransportKind.BLE))
    assert len(woke_hits) == 1 and tr.in_wake_window("sens_es2") is True
    cached_es2 = await tr.get_props([PropKey("sens_es2", 2, 1)])
    assert cached_es2[0].value is True
    await tr.stop()

    # 6) Matter 1.4.2 Quieter Reporting suppresses sub-3dBm RSSI micro-jitter while passing sensor edges in 0ms
    q_bus = EventBus()
    q_props: list[PropValue] = []
    q_bus.subscribe(topics.PROP, q_props.append)
    mac_q = "A4:C1:38:99:88:77"
    key_q = bytes(range(16))
    q_adp = BleAdapter(
        q_bus,
        CachedKeyProvider([BleKeyInfo(mac=mac_q, bindkey=key_q, did="ble_quiet_1", model="lywsd03mmc")]),
        BleSettings(publish_rssi=True, rssi_min_delta_db=3, rssi_heartbeat_s=15.0),
    )
    f1 = build_frame(version=5, product_id=0x055B, frame_cnt=1, mac=mac_q, objects=struct.pack("<HBhH", 0x100D, 4, 250, 500), bindkey=key_q, ext_cnt=1)
    f2 = build_frame(version=5, product_id=0x055B, frame_cnt=2, mac=mac_q, objects=struct.pack("<HBhH", 0x100D, 4, 255, 505), bindkey=key_q, ext_cnt=2)
    f3 = build_frame(version=5, product_id=0x055B, frame_cnt=3, mac=mac_q, objects=struct.pack("<HBhH", 0x100D, 4, 260, 510), bindkey=key_q, ext_cnt=3)
    assert q_adp.ingest_mibeacon(f1, -60) == 3  # temp + humi + initial rssi
    assert q_adp.ingest_mibeacon(f2, -61) == 2  # temp + humi in 0ms, 1 dBm RSSI jitter quieted!
    assert q_adp.stats["rssi_quieted"] == 1
    assert q_adp.ingest_mibeacon(f3, -65) == 3  # 5 dBm step >= 3 dBm deadband -> rssi emitted!
