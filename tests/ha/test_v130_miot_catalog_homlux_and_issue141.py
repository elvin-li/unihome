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
