"""Voice & HomeKit / Google Assistant readiness auditor + diagnostics integration tests."""
from __future__ import annotations

import json
from types import SimpleNamespace

from custom_components.unihome import diagnostics as diag_mod
from custom_components.unihome.ai.voice_audit import audit_voice_readiness
from unihome.core.entities import EntityDesc, Platform, PropRef
from unihome.core.types import DeviceInfo, TransportKind

from .conftest import DOMAIN, FAKE_TOKEN, light_info, plug_info

TWO_GANG_URN = "urn:miot-spec-v2:device:switch:0000A003:lumi-b2:1"
TWO_GANG_SPEC = {
    "type": TWO_GANG_URN,
    "description": "Two Gang Wall Switch",
    "services": [
        {
            "iid": 2,
            "type": "urn:miot-spec-v2:service:switch:0000780C:lumi-b2:1",
            "description": "Left",
            "properties": [
                {
                    "iid": 1,
                    "type": "urn:miot-spec-v2:property:on:00000006:lumi-b2:1",
                    "format": "bool",
                    "access": ["read", "write", "notify"],
                }
            ],
        },
        {
            "iid": 3,
            "type": "urn:miot-spec-v2:service:switch:0000780C:lumi-b2:1",
            "description": "Right",
            "properties": [
                {
                    "iid": 1,
                    "type": "urn:miot-spec-v2:property:on:00000006:lumi-b2:1",
                    "format": "bool",
                    "access": ["read", "write", "notify"],
                }
            ],
        },
        {
            "iid": 4,
            "type": "urn:miot-spec-v2:service:physical-controls-locked:00007807:lumi-b2:1",
            "description": "Physical Control Locked",
            "properties": [
                {
                    "iid": 1,
                    "type": "urn:miot-spec-v2:property:physical-controls-locked:0000001D:lumi-b2:1",
                    "format": "bool",
                    "access": ["read", "write", "notify"],
                }
            ],
        },
    ],
}


def test_voice_audit_categories_exclusions_and_homekit_budget():
    devices = {
        "d_dup_1": DeviceInfo(did="d_dup_1", model="yeelink.light.spot1", name="廊灯1", extra={"room": "主卧"}),
        "d_dup_2": DeviceInfo(did="d_dup_2", model="yeelink.light.spot1", name="廊灯1", extra={"room": "主卧"}),
        "d_dup_excl": DeviceInfo(did="d_dup_excl", model="yeelink.light.spot1", name="廊灯1", extra={"room": "主卧"}),
        "d_other_room": DeviceInfo(did="d_other_room", model="yeelink.light.spot1", name="廊灯1", extra={"room": "次卧"}),
        "d_pref_zh": DeviceInfo(did="d_pref_zh", model="yeelink.light.lamp4", name="主卧阅读灯1", extra={"room": "主卧"}),
        "d_pref_short": DeviceInfo(did="d_pref_short", model="yeelink.light.lamp4", name="主卧灯", extra={"room": "主卧"}),
        "d_pref_en": DeviceInfo(did="d_pref_en", model="yeelink.light.lamp4", name="Living Room Floor Lamp", extra={"room": "Living Room"}),
        "d_midword": DeviceInfo(did="d_midword", model="yeelink.light.lamp4", name="Bathroom Mirror", extra={"room": "Bath"}),
        "d_ph_minet": DeviceInfo(did="d_ph_minet", model="xiaomi.plug.v1", name="xiaomi_minet_99", extra={"room": "书房"}),
        "d_ph_hex": DeviceInfo(did="d_ph_hex", model="yeelink.light.ceil1", name="ceiling_1a2b", extra={"room": "客厅"}),
        "d_ph_slug": DeviceInfo(did="d_ph_slug", model="linp.sensor_occupy.es2", name="linp.sensor_occupy.es2", extra={"room": "玄关"}),
        "d_ph_blt": DeviceInfo(did="d_ph_blt", model="miot.ble.5480", name="blt.3.1n2m3k", extra={"room": "阳台"}),
        "d_gang_zh": DeviceInfo(did="d_gang_zh", model="lumi.switch.b2", name="双键开关", extra={"room": "客厅"}),
        "d_gang_en": DeviceInfo(did="d_gang_en", model="lumi.switch.b3", name="Wall Switch", extra={"room": "走廊"}),
        "d_single": DeviceInfo(did="d_single", model="chuangmi.plug.v3", name="电水壶插座", extra={"room": "厨房"}),
    }
    descs = {
        "d_dup_1": [EntityDesc(platform=Platform.LIGHT, key="light_2", name="Light", siid=2, primary=True)],
        "d_dup_2": [EntityDesc(platform=Platform.LIGHT, key="light_2", name="Light", siid=2, primary=True)],
        "d_dup_excl": [EntityDesc(platform=Platform.LIGHT, key="light_2", name="Light", siid=2, primary=True)],
        "d_gang_zh": [
            EntityDesc(platform=Platform.SWITCH, key="switch_2", name="开关 1", siid=2, primary=True, props={"on": PropRef(2, 1)}),
            EntityDesc(platform=Platform.SWITCH, key="switch_3", name="开关1", siid=3, primary=True, props={"on": PropRef(3, 1)}),
            EntityDesc(
                platform=Platform.SWITCH,
                key="lock_4",
                name="开关 9",
                siid=4,
                primary=False,
                options={"entity_category": "config"},
            ),
        ],
        "d_gang_en": [
            EntityDesc(platform=Platform.SWITCH, key="switch_2", name="Switch 1", siid=2, primary=True),
            EntityDesc(platform=Platform.SWITCH, key="switch_3", name="Left", siid=3, primary=True),
            EntityDesc(platform=Platform.SWITCH, key="switch_4", name="Right", siid=4, primary=True),
            EntityDesc(platform=Platform.SWITCH, key="switch_5", name=" Porch Spotlight ", siid=5, primary=True),
        ],
        "d_single": [
            EntityDesc(platform=Platform.SWITCH, key="switch_2", name="Switch", siid=2, primary=True),
        ],
    }

    rt = SimpleNamespace(
        hub=SimpleNamespace(devices=devices),
        excluded={"d_dup_excl"},
        manager=SimpleNamespace(descs=descs, objects={}),
        hass=None,
    )
    report = audit_voice_readiness(rt)

    # 1. Duplicate names in room (d_dup_excl excluded -> count is 2, not 3;次卧 not mixed in)
    assert report["duplicate_names_in_room"] == [{"room": "主卧", "name": "廊灯1", "count": 2}]

    # 2. Placeholder technical names
    ph_names = {row["name"] for row in report["placeholder_names"]}
    assert ph_names == {"xiaomi_minet_99", "ceiling_1a2b", "linp.sensor_occupy.es2", "blt.3.1n2m3k"}

    # 3. Room prefix aliases (len(short) >= 2; mid-word "Bath" in "Bathroom" skipped; "主卧灯" -> "灯" skipped)
    assert report["room_prefix_aliases"] == [
        {"room": "主卧", "name": "主卧阅读灯1", "suggested_alias": "阅读灯1"},
        {"room": "Living Room", "name": "Living Room Floor Lamp", "suggested_alias": "Floor Lamp"},
    ]

    # 4. Generic gang entities (single-gang "Switch" & config switches & named "Porch Spotlight" ignored)
    gangs = report["generic_gang_entities"]
    assert gangs["count"] == 5
    assert [g["label"] for g in gangs["sample"]] == ["开关 1", "开关1", "Switch 1", "Left", "Right"]

    # 5. HomeKit 150-accessory budget (15 total - 1 excluded = 14 included; 9 active primary entities)
    assert report["homekit_budget"] == {
        "included_devices": 14,
        "primary_entities": 9,
        "over_150_bridge_limit": False,
    }

    # Over-150 limit check
    big_devs = {f"dev_{i}": DeviceInfo(did=f"dev_{i}", model="fake.plug.v1", name=f"插座{i}") for i in range(151)}
    big_rt = SimpleNamespace(hub=SimpleNamespace(devices=big_devs), excluded=set(), manager=None, hass=None)
    assert audit_voice_readiness(big_rt)["homekit_budget"] == {
        "included_devices": 151,
        "primary_entities": 0,
        "over_150_bridge_limit": True,
    }


async def test_diagnostics_wires_voice_audit_and_redacts_all_identifiers(hass, harness, spec_loader):
    spec_loader.add(TWO_GANG_SPEC, model="lumi.switch.b2")
    harness.add(
        TransportKind.XIAOMIHUB,
        [
            light_info(did="secret_did_1001", name="主卧吸顶灯", token=FAKE_TOKEN, mac="AA:BB:CC:11:22:33", ip="10.20.30.40", extra={"room": "主卧"}),
            plug_info(did="secret_did_1002", name="blt.3.rawcode", mac="AA:BB:CC:44:55:66", ip="10.20.30.41", extra={"room": "客厅"}),
            DeviceInfo(
                did="secret_did_1003",
                model="lumi.switch.b2",
                name="双键面板",
                urn=TWO_GANG_URN,
                token=FAKE_TOKEN,
                mac="AA:BB:CC:77:88:99",
                ip="10.20.30.42",
                extra={"room": "主卧"},
            ),
        ],
    )
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    await hass.async_block_till_done()

    diag = await diag_mod.async_get_config_entry_diagnostics(hass, entry)
    assert "voice_audit" in diag
    va = diag["voice_audit"]

    assert va["placeholder_names"] == [{"room": "客厅", "name": "blt.3.rawcode", "model": "fake.plug.v1"}]
    assert va["room_prefix_aliases"] == [{"room": "主卧", "name": "主卧吸顶灯", "suggested_alias": "吸顶灯"}]
    assert va["generic_gang_entities"]["count"] == 2
    assert va["homekit_budget"]["included_devices"] == 3
    assert va["homekit_budget"]["over_150_bridge_limit"] is False

    va_json = json.dumps(va, ensure_ascii=False)
    for forbidden in (
        "secret_did_1001",
        "secret_did_1002",
        "secret_did_1003",
        FAKE_TOKEN,
        "AA:BB:CC:11:22:33",
        "AA:BB:CC:44:55:66",
        "AA:BB:CC:77:88:99",
        "10.20.30.40",
        "10.20.30.41",
        "10.20.30.42",
    ):
        assert forbidden not in va_json


async def test_diagnostics_survives_voice_audit_error_on_minimal_mock(hass, monkeypatch):
    import custom_components.unihome.ai.voice_audit as va_mod

    def boom(_rt):
        raise RuntimeError("boom")

    monkeypatch.setattr(va_mod, "audit_voice_readiness", boom)
    fake_rt = SimpleNamespace(
        status=lambda: {"devices": 0},
        transport_rows=lambda: [],
        stack=SimpleNamespace(),
        hub=SimpleNamespace(devices={}),
        logs=SimpleNamespace(records=[]),
    )
    fake_entry = SimpleNamespace(
        entry_id="e1",
        title="UniHome",
        data={"mode": "local"},
        options={},
        runtime_data=fake_rt,
    )
    diag = await diag_mod.async_get_config_entry_diagnostics(hass, fake_entry)
    assert diag["voice_audit"] == {"error": "RuntimeError"}


async def test_voice_audit_respects_ha_registry_custom_names_and_areas(hass, harness, spec_loader):
    from homeassistant.helpers import area_registry as ar
    from homeassistant.helpers import device_registry as dr
    from homeassistant.helpers import entity_registry as er

    spec_loader.add(TWO_GANG_SPEC, model="lumi.switch.b2")
    harness.add(
        TransportKind.XIAOMIHUB,
        [
            DeviceInfo(
                did="reg_sw_1",
                model="lumi.switch.b2",
                name="blt.3.placeholder",
                urn=TWO_GANG_URN,
                extra={"room": "OldRoom"},
            )
        ],
    )
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    await hass.async_block_till_done()

    dev_reg = dr.async_get(hass)
    area_reg = ar.async_get(hass)
    ent_reg = er.async_get(hass)

    ha_dev = dev_reg.async_get_device({(DOMAIN, "reg_sw_1")})
    assert ha_dev is not None
    study_area = area_reg.async_get_or_create("书房")
    ha_dev.name_by_user = "书房双控面板"
    dev_reg.async_update_device(ha_dev.id, area_id=study_area.id)

    # Rename one gang in entity registry so only the remaining generic gang is flagged.
    e1 = ent_reg.async_get_or_create("switch", DOMAIN, "reg_sw_1_switch_2")
    e1.name = "筒灯回路"

    report = audit_voice_readiness(entry.runtime_data)
    assert report["placeholder_names"] == []
    assert report["room_prefix_aliases"] == [
        {"room": "书房", "name": "书房双控面板", "suggested_alias": "双控面板"}
    ]
    assert report["generic_gang_entities"] == {
        "count": 1,
        "sample": [{"room": "书房", "name": "书房双控面板", "label": "Right 3"}],
    }

