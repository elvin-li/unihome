"""P0-10: entity names in the user's language from miot-spec translations, cached with the spec."""
from __future__ import annotations

import pytest

from unihome.core.entities import build_entities
from unihome.core.spec import SpecLoader, parse_spec
from unihome.core.spec_i18n import localize, pick_language, site_keys
from unihome.core.types import TransportKind

from .conftest import Harness, light_info, load_doc, plug_info

LIGHT = "urn:miot-spec-v2:device:light:0000A001:fake-light1:1"
PLUG = "urn:miot-spec-v2:device:outlet:0000A002:fake-plug1:2"

TRANS = {
    LIGHT: {
        "zh_cn": {
            "service:002": "灯",
            "service:003": "灯扩展",
            "service:003:property:001": "默认上电状态",
            "service:003:property:001:valuelist:000": "关闭",
            "service:003:property:001:valuelist:001": "打开",
            "service:003:action:001": "切换",
            # 003:002 (Flex Switch) missing on purpose -> English fallback for that part
        },
        "zh_tw": {"service:002": "燈"},
        "de": {"service:002": "Licht"},
    },
    PLUG: {
        "zh_cn": {
            "service:002": "开关",
            "service:002:property:002": "温度",
            "service:003": "电量",
            "service:003:property:001": "耗电量",
            "service:003:property:002": "电功率",
        },
    },
}


class FakeFetcher:
    def __init__(self, fail: bool = False) -> None:
        self.calls: list[str] = []
        self.fail = fail
        self.docs = {LIGHT: load_doc("light"), PLUG: load_doc("plug")}

    async def fetch_instance(self, urn):
        return self.docs[urn]

    async def fetch_index(self):
        return [{"model": "fake.light.v1", "type": LIGHT, "version": 1},
                {"model": "fake.plug.v1", "type": PLUG, "version": 2}]

    async def fetch_translations(self, urn):
        self.calls.append(urn)
        if self.fail:
            raise OSError("offline")
        return TRANS.get(urn, {})


def test_site_keys():
    assert site_keys("zh-Hans") == ("zh_cn",)
    assert site_keys("zh-Hant") == ("zh_hk", "zh_tw")
    assert site_keys("pt-BR")[0] == "pt_br"
    assert site_keys("de") == ("de",)


def test_pick_language_maps_tags_and_falls_back():
    tr = pick_language(TRANS[LIGHT], "zh-Hans")
    assert tr["s:2"] == "灯" and tr["p:3:1"] == "默认上电状态" and tr["a:3:1"] == "切换"
    assert tr["v:3:1:0"] == "关闭"
    assert pick_language(TRANS[LIGHT], "zh-Hant") == {"s:2": "燈"}     # zh_hk missing -> zh_tw
    assert pick_language(TRANS[LIGHT], "ja") == {}


def test_localize_names_keeps_keys():
    spec = parse_spec(load_doc("light"))
    descs = build_entities(spec, "fake.light.v1")
    out = localize(spec, descs, pick_language(TRANS[LIGHT], "zh-Hans"))
    by = {d.key: d for d in out}
    assert [d.key for d in out] == [d.key for d in descs]
    assert by["light_2"].name == "灯"
    assert by["select_3_1"].name == "灯扩展默认上电状态"
    assert by["select_3_1"].options["value_labels"] == {0: "关闭", 1: "打开"}
    assert by["switch_3_2"].name == "灯扩展 Flex Switch"          # untranslated part stays English
    assert by["button_3_1"].name == "灯扩展切换"
    assert descs[0].name == "Light"                                # originals untouched


def test_localize_leaves_hand_written_names():
    spec = parse_spec(load_doc("plug"))
    descs = build_entities(spec, "fake.plug.v1")
    descs[0].name = "Kettle"
    out = localize(spec, descs, pick_language(TRANS[PLUG], "zh-Hans"))
    by = {d.key: d for d in out}
    assert by["switch_2"].name == "Kettle"
    assert by["sensor_2_2"].name == "开关温度"
    assert by["sensor_3_1"].name == "耗电量"
    assert by["sensor_3_2"].name == "电量电功率"


async def test_loader_caches_translations_on_disk(tmp_path):
    f = FakeFetcher()
    loader = SpecLoader(f, tmp_path)
    assert (await loader.translations(LIGHT, "zh-Hans"))["s:2"] == "灯"
    assert await loader.translations(LIGHT, "en") == {}
    assert (tmp_path / "lang").is_dir()
    again = SpecLoader(FakeFetcher(fail=True), tmp_path)        # next start, offline
    assert (await again.translations(LIGHT, "zh-Hans"))["s:2"] == "灯"
    assert f.calls == [LIGHT]


async def test_loader_failed_fetch_is_not_retried_at_once(tmp_path):
    f = FakeFetcher(fail=True)
    loader = SpecLoader(f, tmp_path)
    assert await loader.translations(LIGHT, "zh-Hans") == {}
    assert await loader.translations(LIGHT, "zh-Hans") == {}
    assert f.calls == [LIGHT]
    assert not (tmp_path / "lang").exists()


# ------------------------------------------------------------------ HA

@pytest.fixture
def zh_harness(hass, tmp_path):
    loader = SpecLoader(FakeFetcher(), tmp_path / "spec")
    loader.add(load_doc("light"), model="fake.light.v1")
    loader.add(load_doc("plug"), model="fake.plug.v1")
    return Harness(hass, loader)


@pytest.mark.parametrize("lang", ["zh-Hans", "en"])
async def test_ha_entity_names_follow_ha_language(hass, zh_harness, lang):
    hass.config.language = lang
    zh_harness.add(TransportKind.XIAOMIHUB, [light_info(), plug_info()],
                   state={("1001", 3, 1): 1})
    zh_harness.probe_open.add(("127.0.0.1", 1883))
    entry = await zh_harness.setup()
    ents = zh_harness.entities(entry)
    if lang == "zh-Hans":
        assert ents["1001_select_3_1"].name == "灯扩展默认上电状态"
        assert ents["1001_select_3_1"].options == ["关闭", "打开", "Previous"]
        assert ents["1002_sensor_2_2"].name == "开关温度"
        assert ents["1001_switch_3_2"].name == "灯扩展 Flex Switch"
        await hass.async_block_till_done()
        assert ents["1001_select_3_1"].current_option == "打开"
        await ents["1001_select_3_1"].async_select_option("关闭")
        assert zh_harness.transports[TransportKind.XIAOMIHUB].state[("1001", 3, 1)] == 0
    else:
        assert ents["1001_select_3_1"].name == "Light Extension Default Power On State"
        assert ents["1001_select_3_1"].options == ["Off", "On", "Previous"]
    # unique ids are language independent
    assert {"1001_light_2", "1001_select_3_1", "1002_sensor_2_2"} <= set(ents)


async def test_ha_user_rename_is_not_overwritten(hass, zh_harness):
    """HA keeps a user's name in the entity registry and shows it over ``_attr_name``; we only
    set ``_attr_name`` and ``has_entity_name``, never write the registry name."""
    hass.config.language = "zh-Hans"
    zh_harness.add(TransportKind.XIAOMIHUB, [light_info()])
    zh_harness.probe_open.add(("127.0.0.1", 1883))
    entry = await zh_harness.setup()
    ent = zh_harness.entities(entry)["1001_select_3_1"]
    assert ent.has_entity_name is True and ent._attr_name == "灯扩展默认上电状态"
    assert not hasattr(ent, "_attr_registry_name")


def test_placeholder_name_and_model_guards():
    from unihome.core.hub import Hub, is_placeholder_model, is_placeholder_name
    from unihome.core.bus import EventBus
    from unihome.core.types import DeviceInfo

    for m in ("", "xiaomi.unknown", "miot.ble", "miot.ble.2038", "miot.mesh.3169", "xiaomi.pdid.2038", "xiaomi.ble.1"):
        assert is_placeholder_model(m), m
    assert not is_placeholder_model("yeelink.light.nl1")

    for n in ("", "BLE 2038", "ble2038", "BLE2038", "BLE_2038", "Mesh 3169", "mesh3169",
              "BLE Device", "Xiaomi 2038 (abcd)", "MIoT BLE/Mesh (PDID 2038)", "xh_deadbeef01"):
        assert is_placeholder_name(n), n
    assert is_placeholder_name("blt.3.abc", did="blt.3.abc")
    assert is_placeholder_name("miot.ble.2038", model="miot.ble.2038")
    assert not is_placeholder_name("走廊夜灯")

    hub = Hub(EventBus(), object())  # type: ignore[arg-type]
    hub.merge_devices(TransportKind.CLOUD_HTTP, [DeviceInfo(
        did="blt.3.nl1", model="yeelink.light.nl1", name="走廊夜灯",
        extra={"room": "走廊"},
    )])
    # Placeholder update from a local transport must not clobber real name, model, or room
    hub.merge_devices(TransportKind.XIAOMIHUB, [DeviceInfo(
        did="blt.3.nl1", model="xiaomi.pdid.2038", name="ble2038",
        extra={"room": "", "urn": "urn:miot-spec-v2:device:night-light:0000A0AB:yeelink-nl1:1"},
    )])
    info = hub.device("blt.3.nl1")
    assert info is not None
    assert info.name == "走廊夜灯"
    assert info.model == "yeelink.light.nl1"
    assert info.extra["room"] == "走廊"
    assert info.urn == "urn:miot-spec-v2:device:night-light:0000A0AB:yeelink-nl1:1"


def test_localize_no_substring_collision_zh_fallback_and_clean_notes():
    # Temperature Humidity Sensor + Illumination Sensor + missing zh_cn standard MIoT elements
    ht_doc = {
        "type": "urn:miot-spec-v2:device:temperature-humidity-sensor:0000A00A:test-ht:1",
        "description": "Temperature Humidity Sensor",
        "services": [
            {"iid": 1, "type": "urn:miot-spec-v2:service:device-information:00007801:test-ht:1", "properties": []},
            {
                "iid": 2,
                "type": "urn:miot-spec-v2:service:temperature-humidity-sensor:0000780A:test-ht:1",
                "description": "Temperature Humidity Sensor",
                "properties": [
                    {"iid": 1, "type": "urn:miot-spec-v2:property:temperature:00000020:test-ht:1",
                     "description": "Temperature", "format": "float", "access": ["read", "notify"], "unit": "celsius"},
                    {"iid": 2, "type": "urn:miot-spec-v2:property:relative-humidity:0000000C:test-ht:1",
                     "description": "Relative Humidity", "format": "uint8", "access": ["read", "notify"], "unit": "percentage"},
                ],
            },
            {
                "iid": 3,
                "type": "urn:miot-spec-v2:service:illumination-sensor:0000783D:test-ht:1",
                "description": "Illumination Sensor",
                "properties": [
                    {"iid": 1, "type": "urn:miot-spec-v2:property:illumination:0000004E:test-ht:1",
                     "description": "Illumination", "format": "uint16", "access": ["read", "notify"], "unit": "lux"},
                ],
            },
            {
                "iid": 4,
                "type": "urn:miot-spec-v2:service:battery:00007805:test-ht:1",
                "description": "Battery",
                "properties": [
                    {"iid": 1, "type": "urn:miot-spec-v2:property:ble-battery-level:00000014:test-ht:1",
                     "description": "BLE Battery Level", "format": "uint8", "access": ["read", "notify"], "unit": "percentage"},
                ],
            },
            {
                "iid": 5,
                "type": "urn:miot-spec-v2:service:switch-sensor:00007828:test-ht:1",
                "description": "Switch Sensor",
                "events": [
                    {"iid": 1, "type": "urn:miot-spec-v2:event:click:00005007:test-ht:1", "description": "Click"},
                    {"iid": 2, "type": "urn:miot-spec-v2:event:double-click:00005008:test-ht:1", "description": "Double Click"},
                ],
            },
        ],
    }
    spec = parse_spec(ht_doc)
    descs = build_entities(spec, "test.ht.v1")
    tr = {
        "s:2": "温湿度传感器",
        "p:2:1": "温度",
        "p:2:2": "相对湿度",
        # noisy vendor protocol note on illumination + missing s:3, s:4, s:5 in /i18n
        "p:3:1": "光照度（1-暗；100-亮；不支持其他数值）",
    }
    out = localize(spec, descs, tr, lang="zh-Hans")
    by = {d.key: d.name for d in out}
    assert by["sensor_2_1"] == "温湿度传感器温度"
    assert by["sensor_2_2"] == "温湿度传感器相对湿度"
    assert by["sensor_3_1"] == "光照度"
    assert by["sensor_4_1"] == "电量"
    assert by["event_5_1"] == "开关传感器单击"
    assert by["event_5_2"] == "开关传感器双击"

    # Even with empty tr={} (e.g. yeelink.remote.remote), Chinese fallback applies
    out_empty = localize(spec, descs, {}, lang="zh-Hans")
    by_empty = {d.key: d.name for d in out_empty}
    assert by_empty["event_5_1"] == "开关传感器单击"
    assert by_empty["sensor_4_1"] == "电量"


def test_inaccessible_indicator_light_skipped_and_spec_url_and_trim(tmp_path):
    from unihome.core.spec import spec_page_url

    doc = {
        "type": "urn:miot-spec-v2:device:occupancy-sensor:0000A0BF:linp-es2:1",
        "description": "Occupancy Sensor",
        "services": [
            {"iid": 1, "type": "urn:miot-spec-v2:service:device-information:00007801:linp-es2:1", "properties": []},
            {
                "iid": 3,
                "type": "urn:miot-spec-v2:service:indicator-light:00007803:linp-es2:1",
                "description": "Indicator Light",
                "properties": [
                    {"iid": 1, "type": "urn:miot-spec-v2:property:on:00000006:linp-es2:1",
                     "description": "Switch Status", "format": "bool", "access": []},
                ],
            },
        ],
    }
    spec = parse_spec(doc)
    from unihome.core.customizes.apply import build_entities_for_model

    ents = build_entities_for_model(spec, "linp.sensor_occupy.es2")
    assert not any(e.key == "light_3" for e in ents)

    assert spec_page_url("yeelink.light.nl1") == "https://home.miot-spec.com/spec/yeelink.light.nl1"
    assert spec_page_url("miot.ble.2038", "urn:miot-spec-v2:device:night-light:0000A0AB:yeelink-nl1:1") == (
        "https://home.miot-spec.com/spec?type=urn:miot-spec-v2:device:night-light:0000A0AB:yeelink-nl1:1"
    )
    assert spec_page_url("miot.ble.2038", None) is None

    # SpecLoader.trim_caches releases transient translations when disk-backed
    loader = SpecLoader(FakeFetcher(), tmp_path)
    loader._trans[LIGHT] = {"zh_cn": {"s:2": "灯"}}
    assert loader.trim_caches() >= 1
    assert loader._trans == {}


def test_panel_version_includes_asset_fingerprint():
    from custom_components.unihome import panel

    panel._VERSION = None
    ver = panel._version()
    assert "-" in ver and len(ver.rsplit("-", 1)[1]) == 8


def test_readonly_sensor_config_category_normalized_to_diagnostic():
    from types import SimpleNamespace
    from unihome.core.entities import EntityDesc, Platform
    from custom_components.unihome.entity import UniHomeEntity

    rt = SimpleNamespace(device_info=lambda info: {"identifiers": {("unihome", info.did)}})
    info = SimpleNamespace(did="d1", model="hfjh.fishbowl.m100", name="鱼缸")
    s_desc = EntityDesc(platform=Platform.SENSOR, key="sensor_3_1", name="提示音", siid=3,
                        options={"entity_category": "config"})
    sw_desc = EntityDesc(platform=Platform.SWITCH, key="switch_3_1", name="提示音", siid=3,
                         options={"entity_category": "config"})
    s_ent = UniHomeEntity(rt, info, s_desc)
    sw_ent = UniHomeEntity(rt, info, sw_desc)
    assert str(getattr(s_ent, "_attr_entity_category", "")) in ("diagnostic", "EntityCategory.DIAGNOSTIC")
    assert str(getattr(sw_ent, "_attr_entity_category", "")) in ("config", "EntityCategory.CONFIG")


def test_dishwasher_fallback_service_and_element_i18n():
    from unihome.platforms.homeconnect.converter import SPEC_DOC

    spec = parse_spec(SPEC_DOC)
    descs = build_entities(spec, "bosch.dishwasher.hc")
    out = localize(spec, descs, {}, lang="zh-Hans")
    by = {d.key: d for d in out}
    assert by["select_2_3"].name == "洗碗机模式"
    assert by["switch_2_7"].name == "洗碗机童锁"
