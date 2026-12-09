"""R2 platforms: media_player, water_heater, text, time, notify, alarm_control_panel."""
from __future__ import annotations

import datetime as dt

import pytest

from unihome.core.types import DeviceInfo, TransportKind

NS = "miot-spec-v2"


def p(iid, name, fmt="uint8", access=("read", "write", "notify"), unit=None, rng=None, vlist=None):
    d = {"iid": iid, "type": f"urn:{NS}:property:{name}:{iid:08d}:fake:1", "description": name,
         "format": fmt, "access": list(access)}
    if unit:
        d["unit"] = unit
    if rng:
        d["value-range"] = list(rng)
    if vlist:
        d["value-list"] = [{"value": v, "description": t} for v, t in vlist]
    return d


def a(iid, name, ins=()):
    return {"iid": iid, "type": f"urn:{NS}:action:{name}:{iid:08d}:fake:1", "description": name,
            "in": list(ins), "out": []}


def s(iid, name, props=(), actions=()):
    return {"iid": iid, "type": f"urn:{NS}:service:{name}:{iid:08d}:fake:1", "description": name,
            "properties": list(props), "actions": list(actions), "events": []}


SPEAKER_URN = f"urn:{NS}:device:speaker:0000A015:fake-spk:1"
HEATER_URN = f"urn:{NS}:device:water-heater:0000A02A:fake-wh:1"
GW_URN = f"urn:{NS}:device:gateway:0000A019:fake-gw:1"

SPEAKER = {"type": SPEAKER_URN, "description": "Speaker", "services": [
    s(2, "speaker", [p(1, "volume", "uint8", unit="percentage", rng=(0, 100, 1)), p(2, "mute", "bool")]),
    s(3, "play-control", [p(1, "playing-state", vlist=[(0, "Idle"), (1, "Playing"), (2, "Paused")])],
      [a(1, "play"), a(2, "pause"), a(3, "next"), a(4, "previous")]),
    s(5, "intelligent-speaker", [p(1, "text-content", "string", ("write",))],
      [a(1, "play-text", [1])]),
    s(6, "clock", [p(1, "alarm-time", "string"), p(2, "nickname", "string", ("read", "write"))]),
]}
HEATER = {"type": HEATER_URN, "description": "Water Heater", "services": [
    s(2, "water-heater", [p(1, "on", "bool"),
                          p(2, "target-temperature", "uint8", unit="celsius", rng=(30, 75, 1)),
                          p(3, "temperature", "uint8", ("read", "notify"), unit="celsius", rng=(0, 100, 1)),
                          p(4, "mode", vlist=[(0, "Normal"), (1, "Eco")])]),
]}
GATEWAY = {"type": GW_URN, "description": "Gateway", "services": [
    s(3, "arming", [p(1, "arming-mode", vlist=[(0, "basic arming"), (1, "home arming"), (2, "away arming")])]),
]}


@pytest.fixture
async def loaded(hass, harness, spec_loader):
    spec_loader.add(SPEAKER)
    spec_loader.add(HEATER)
    spec_loader.add(GATEWAY)
    devs = [DeviceInfo(did="3001", model="fake.speaker.v1", name="Speaker", urn=SPEAKER_URN),
            DeviceInfo(did="3002", model="fake.heater.v1", name="Heater", urn=HEATER_URN),
            DeviceInfo(did="3003", model="fake.gateway.v1", name="Gateway", urn=GW_URN)]
    harness.add(TransportKind.XIAOMIHUB, devs, state={
        ("3001", 2, 1): 40, ("3001", 2, 2): False, ("3001", 3, 1): 1, ("3001", 6, 1): "07:30",
        ("3001", 6, 2): "Kitchen", ("3002", 2, 1): True, ("3002", 2, 2): 55, ("3002", 2, 3): 41,
        ("3002", 2, 4): 1, ("3003", 3, 1): 2})
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    await hass.async_block_till_done()
    return harness.entities(entry), harness.transports[TransportKind.XIAOMIHUB]


def written(t):
    return {(v.key.did, v.key.siid, v.key.piid): v.value for v in t.writes}


async def test_media_player(hass, loaded):
    ents, t = loaded
    mp = ents["3001_media_player_2"]
    assert mp.state == "playing" and mp.volume_level == 0.4 and mp.is_volume_muted is False
    await mp.async_set_volume_level(0.75)
    await mp.async_mute_volume(True)
    assert written(t)[("3001", 2, 1)] == 75 and written(t)[("3001", 2, 2)] is True
    await mp.async_media_pause()
    await mp.async_media_next_track()
    assert [(c.siid, c.aiid) for c in t.actions] == [(3, 2), (3, 3)]


async def test_water_heater(hass, loaded):
    ents, t = loaded
    wh = ents["3002_water_heater_2"]
    assert "current_temperature" not in type(wh).__dict__
    assert "target_temperature" not in type(wh).__dict__
    assert wh.current_operation == "Eco"
    assert wh.native_target_temperature == 55 and wh.target_temperature == 55
    assert wh.native_current_temperature == 41 and wh.current_temperature == 41
    assert wh.operation_list == ["off", "Normal", "Eco"]
    assert (wh.min_temp, wh.max_temp) == (30.0, 75.0)
    await wh.async_set_temperature(temperature=60)
    await wh.async_set_operation_mode("Normal")
    assert written(t)[("3002", 2, 2)] == 60 and written(t)[("3002", 2, 4)] == 0
    await wh.async_set_operation_mode("off")
    assert written(t)[("3002", 2, 1)] is False


async def test_text_time_notify(hass, loaded):
    ents, t = loaded
    txt, tm, nt = ents["3001_text_6_2"], ents["3001_time_6_1"], ents["3001_notify_5_1"]
    assert txt.native_value == "Kitchen"
    await txt.async_set_value("Study")
    assert tm.native_value == dt.time(7, 30)
    await tm.async_set_value(dt.time(6, 5))
    assert written(t)[("3001", 6, 2)] == "Study" and written(t)[("3001", 6, 1)] == "06:05"
    await nt.async_send_message("hello")
    assert (t.actions[-1].siid, t.actions[-1].aiid, t.actions[-1].params) == (5, 1, ("hello",))


async def test_alarm_panel(hass, loaded):
    ents, t = loaded
    acp = ents["3003_alarm_control_panel_3"]
    assert acp.alarm_state == "armed_away"
    assert int(acp.supported_features) == 3      # home + away, no night
    await acp.async_alarm_disarm()
    assert written(t)[("3003", 3, 1)] == 0
    with pytest.raises(ValueError):
        await acp.async_alarm_arm_night()


def test_time_helpers():
    from custom_components.unihome.time import format_time, parse_time

    assert parse_time(450, "minutes") == dt.time(7, 30)
    assert format_time(dt.time(7, 30), "minutes") == 450
    assert parse_time("bad", "hhmm") is None
    assert format_time(dt.time(7, 30, 5), "hhmm", "06:00:00") == "07:30:05"


VENDOR_URN = f"urn:{NS}:device:outlet:0000A002:fake-vend:1"
VENDOR = {"type": VENDOR_URN, "description": "Plug", "services": [
    s(2, "switch", [p(1, "on", "bool"),
                    {**p(9, "debug-level", "uint8", rng=(0, 9, 1)),
                     "type": "urn:xiaomi-spec:property:debug-level:00000009:fake:1"}]),
]}


@pytest.mark.parametrize("hide", [True, False])
async def test_hide_non_standard_option(hass, harness, spec_loader, hide):
    spec_loader.add(VENDOR)
    harness.add(TransportKind.XIAOMIHUB, [DeviceInfo(did="4001", model="fake.vend.v1", urn=VENDOR_URN)])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup(options={"hide_non_standard": hide})
    ents = harness.entities(entry)
    assert ents["4001_switch_2"].entity_registry_enabled_default is True
    assert ents["4001_number_2_9"].entity_registry_enabled_default is (not hide)


async def test_multiple_gateways_in_one_entry(hass, harness, ws):
    harness.add(TransportKind.XIAOMIHUB, [DeviceInfo(did="g1", model="lumi.gateway.mgl03", ip="192.0.2.60"),
                                          DeviceInfo(did="g2", model="lumi.gateway.mcn001", ip="192.0.2.61")])
    harness.probe_open.add(("127.0.0.1", 1883))
    await harness.setup(options={"gateways": [
        {"host": "192.0.2.60", "port": 1883, "model_class": "multimode_gw1"},
        {"host": "192.0.2.61", "port": 1883, "model_class": "multimode_gw2"}]})
    _, _, st = await ws("unihome/status")
    gws = st["hubs"]["gateways"]
    assert [(g["host"], g["model"]) for g in gws] == [("192.0.2.60", "lumi.gateway.mgl03"),
                                                      ("192.0.2.61", "lumi.gateway.mcn001")]


async def test_useful_vendor_entities_promoted_hidden_and_zh_polished(hass, harness, spec_loader):
    from homeassistant.const import EntityCategory
    from homeassistant.helpers import entity_registry as er

    from custom_components.unihome.const import DOMAIN
    from custom_components.unihome.entity import _polish_zh_entity_name
    from unihome.core.customizes.names import clean_spec_label

    spec_loader.add({
        "type": VENDOR_URN,
        "description": "Plug",
        "services": [
            s(2, "switch", [
                p(1, "on", "bool"),
                {**p(9, "debug-level", "uint8", rng=(0, 9, 1)),
                 "type": "urn:xiaomi-spec:property:debug-level:00000009:fake:1"},
            ]),
            {**s(7, "auto-flush", [
                {**p(1, "auto-flush", "bool"),
                 "type": "urn:xiaomi-spec:property:auto-flush:00000001:fake:1",
                 "description": "自动冲洗"},
                {**p(2, "child-lock", "bool"),
                 "type": "urn:xiaomi-spec:property:child-lock:00000002:fake:1",
                 "description": "Child Lock"},
            ]), "description": "自定义"},
        ],
    })
    ent_reg = er.async_get(hass)
    ent_reg.async_get_or_create(
        "switch", DOMAIN, "4002_switch_7_1",
        suggested_object_id="plug_auto_flush",
        disabled_by=er.RegistryEntryDisabler.INTEGRATION,
    )
    ent_reg.async_get_or_create(
        "switch", DOMAIN, "4002_switch_7_2",
        suggested_object_id="plug_child_lock",
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    hass.config.language = "zh-Hans"
    harness.add(TransportKind.XIAOMIHUB, [DeviceInfo(did="4002", model="fake.vend.v2", urn=VENDOR_URN)])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup(options={"hide_non_standard": True})
    ents = harness.entities(entry)

    # Noise debug-level stays disabled
    assert ents["4002_number_2_9"].entity_registry_enabled_default is False

    # Useful vendor entities are enabled-by-default as hidden with config category
    flush_ent = ents["4002_switch_7_1"]
    assert flush_ent.entity_registry_enabled_default is True
    assert flush_ent.entity_registry_visible_default is False
    assert flush_ent.entity_category == EntityCategory.CONFIG
    assert flush_ent.desc.options["settings_group"] == "feature"
    assert flush_ent.name == "自动冲洗"

    lock_ent = ents["4002_switch_7_2"]
    assert lock_ent.desc.options["settings_group"] == "device"
    assert lock_ent.name == "童锁"

    # Existing integration-disabled entry was enabled & hidden; user-disabled stayed user-disabled
    reg_flush = ent_reg.async_get("switch.plug_auto_flush")
    assert reg_flush is not None
    assert reg_flush.disabled_by is None
    assert reg_flush.hidden_by == er.RegistryEntryHider.INTEGRATION
    reg_lock = ent_reg.async_get("switch.plug_child_lock")
    assert reg_lock is not None
    assert reg_lock.disabled_by == er.RegistryEntryDisabler.USER

    # Spec label & Chinese entity name polish
    assert clean_spec_label("M5.IP地址") == "IP地址"
    assert clean_spec_label("遥控cmd") == "遥控指令"
    assert _polish_zh_entity_name("洗碗机 Pause Program", "button") == "暂停程序"
    assert _polish_zh_entity_name("BLE专用开关传感器单击", "event") == "单击"
    assert _polish_zh_entity_name("yeelight-scene delay-off", "number") == "延时关灯"
    assert _polish_zh_entity_name("Light", "binary_sensor") == "光照状态"


async def test_auto_enable_switch_flex_mode(hass, harness, spec_loader):
    from custom_components.unihome.runtime import find_switch_flex_prop
    from unihome.core.spec import parse_spec

    sw_lemesh = parse_spec({
        "type": f"urn:{NS}:device:switch:0000A003:lemesh-sw0a02:1",
        "description": "Switch",
        "services": [
            s(2, "switch", [p(1, "on", "bool")]),
            {
                "iid": 3,
                "type": "urn:lemesh-spec:service:func:00007801:lemesh-sw0a02:1",
                "description": "Func",
                "properties": [{
                    "iid": 5,
                    "type": "urn:lemesh-spec:property:inteligent-switch:00000005:lemesh-sw0a02:1",
                    "description": "inteligent-switch",
                    "format": "uint8",
                    "access": ["read", "write", "notify"],
                    "value-list": [{"value": 0, "description": "Off"}, {"value": 1, "description": "On"}],
                }],
            },
        ],
    })
    sw_linju = parse_spec({
        "type": f"urn:{NS}:device:switch:0000A003:linju-sw0a01:1",
        "description": "Switch",
        "services": [
            s(2, "switch", [p(1, "on", "bool")]),
            {
                "iid": 3,
                "type": "urn:linju-spec:service:func:00007801:linju-sw0a01:1",
                "description": "Func",
                "properties": [{
                    "iid": 4,
                    "type": "urn:linju-spec:property:flex-switch:00000004:linju-sw0a01:1",
                    "description": "",
                    "format": "uint8",
                    "access": ["read", "write", "notify"],
                    "value-list": [{"value": 0, "description": "OFF"}, {"value": 1, "description": "ON"}],
                }],
            },
        ],
    })
    sw_bool = parse_spec({
        "type": f"urn:{NS}:device:switch:0000A003:fake-sw:1",
        "description": "Switch",
        "services": [
            s(2, "switch", [p(1, "on", "bool"), p(6, "flex-switch", "bool")]),
        ],
    })
    light_spec = parse_spec({
        "type": f"urn:{NS}:device:light:0000A001:lemesh-wy0c15:1",
        "description": "Light",
        "services": [
            s(2, "light", [p(1, "on", "bool"), p(6, "flex-switch", "bool")]),
        ],
    })

    assert find_switch_flex_prop(sw_lemesh, "lemesh.switch.sw0a02") == (3, 5, 1)
    assert find_switch_flex_prop(sw_linju, "linju.switch.sw0a01") == (3, 4, 1)
    assert find_switch_flex_prop(sw_bool, "fake.switch.v1") == (2, 6, True)
    assert find_switch_flex_prop(light_spec, "lemesh.light.wy0c15") is None

    spec_loader.add({
        "type": f"urn:{NS}:device:switch:0000A003:lemesh-sw0a02:1",
        "description": "Switch",
        "services": [
            s(2, "switch", [p(1, "on", "bool")]),
            {
                "iid": 3,
                "type": "urn:lemesh-spec:service:func:00007801:lemesh-sw0a02:1",
                "description": "Func",
                "properties": [{
                    "iid": 5,
                    "type": "urn:lemesh-spec:property:inteligent-switch:00000005:lemesh-sw0a02:1",
                    "description": "inteligent-switch",
                    "format": "uint8",
                    "access": ["read", "write", "notify"],
                    "value-list": [{"value": 0, "description": "Off"}, {"value": 1, "description": "On"}],
                }],
            },
        ],
    })
    harness.add(
        TransportKind.XIAOMIHUB,
        [
            DeviceInfo(did="sw_off", model="lemesh.switch.sw0a02", urn=f"urn:{NS}:device:switch:0000A003:lemesh-sw0a02:1"),
            DeviceInfo(did="sw_on", model="lemesh.switch.sw0a02", urn=f"urn:{NS}:device:switch:0000A003:lemesh-sw0a02:1"),
        ],
        state={("sw_off", 3, 5): 0, ("sw_on", 3, 5): 1},
    )
    harness.probe_open.add(("127.0.0.1", 1883))

    entry = await harness.setup(options={"auto_enable_switch_flex_mode": False})
    rt = entry.runtime_data
    tr = harness.transports[TransportKind.XIAOMIHUB]
    tr.emit("sw_off", 3, 5, 0)
    tr.emit("sw_on", 3, 5, 1)

    res_off = await rt.async_apply_switch_flex_mode()
    assert res_off == {"matched": 0, "updated": 0, "skipped": 0, "failed": 0}
    assert tr.writes == []

    hass.config_entries.async_update_entry(entry, options={**entry.options, "auto_enable_switch_flex_mode": True})
    rt.applied_options = dict(entry.options)
    res_on = await rt.async_apply_switch_flex_mode(force=True)
    assert res_on == {"matched": 2, "updated": 1, "skipped": 1, "failed": 0}
    assert len(tr.writes) == 1
    assert tr.writes[0].key.did == "sw_off"
    assert (tr.writes[0].key.siid, tr.writes[0].key.piid) == (3, 5)
    assert tr.writes[0].value == 1
