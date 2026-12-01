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
