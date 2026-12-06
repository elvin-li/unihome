"""R14 deduplication tests: shared helpers and public re-export compatibility."""
from __future__ import annotations

import importlib
import inspect
import struct
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

HERE = Path(__file__).parent
ROOT = HERE.parent.parent
for _p in (str(HERE.parent / "ha" / "stubs"), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


# ------------------------------------------------------------ _platform_helpers
async def test_platform_helpers_descriptors_and_methods() -> None:
    from custom_components.unihome import _platform_helpers as PH
    from custom_components.unihome.entity import UniHomeEntity
    from tests.tha2.conftest import FakeRt, make

    class CustomPlatformEntity(UniHomeEntity):
        f_val = PH.role_float_prop("num")
        b_val = PH.role_bool_prop("flag")
        i_val = PH.role_int_prop("count")
        s_val = PH.role_str_prop("text")
        d_val = PH.role_describe_prop("mode")
        modes_or_none = PH.role_vlist_prop("empty", empty_none=True)
        modes_list = PH.role_vlist_prop("empty", empty_none=False)
        turn_on = PH.const_role_method("on", True)
        set_hum = PH.set_role_arg_method("hum", "humidity", int)
        set_mode = PH.lookup_role_method("mode", "mode")
        select_opt = PH.lookup_role_method("value", "option", use_labels=True)
        do_play = PH.run_action_method("play")
        lock_act = PH.action_or_role_method("play", "locked", True)
        unlock_prop = PH.action_or_role_method("missing_act", "locked", False)

    roles = {
        "num": (2, 1),
        "flag": (2, 2),
        "count": (2, 3),
        "text": (2, 4),
        "mode": (2, 5),
        "empty": (2, 6),
        "on": (2, 7),
        "hum": (2, 8),
        "value": (2, 9),
        "locked": (2, 10),
    }
    rt = FakeRt()
    rt.lists[(2, 5)] = [(1, "Auto"), (2, "Silent")]
    rt.lists[(2, 9)] = [(1, "Auto"), (2, "Silent")]
    ent, _ = make(
        CustomPlatformEntity,
        roles,
        rt=rt,
        actions={"play": (3, 1)},
        value_labels={2: "Quiet"},
    )
    rt.values.update({(2, 1): "12.5", (2, 2): 1, (2, 3): "42", (2, 4): 99, (2, 5): 2})

    assert (ent.f_val, ent.b_val, ent.i_val, ent.s_val, ent.d_val) == (12.5, True, 42, "99", "Silent")
    assert ent.modes_or_none is None and ent.modes_list == []

    rt.values.clear()
    assert ent.f_val is None and ent.b_val is None and ent.i_val is None and ent.s_val is None

    await ent.turn_on(extra=1)
    await ent.set_hum("55")
    await ent.set_hum(humidity=60.0)
    await ent.set_mode("auto")
    await ent.set_mode(mode="Silent")
    await ent.select_opt(option="Quiet")
    assert rt.writes == [
        {(2, 7): True},
        {(2, 8): 55},
        {(2, 8): 60},
        {(2, 5): 1},
        {(2, 5): 2},
        {(2, 9): 2},
    ]

    await ent.do_play()
    await ent.lock_act()
    await ent.unlock_prop()
    assert rt.actions == [(3, 1, ()), (3, 1, ())]
    assert rt.last == {(2, 10): False}
    assert PH.action_feature_flags(ent, 1, (("play", 2), ("stop", 4))) == 3


def test_platform_helpers_linear_scale_and_legacy_temperature_alias() -> None:
    from custom_components.unihome import _platform_helpers as PH

    assert PH.linear_scale(None, 0, 100, 0, 1) is None
    assert PH.linear_scale(50, 10, 10, 0, 100) is None
    assert PH.linear_scale(50, 10, 10, 1, 255, degenerate=255.0) == 255.0
    assert PH.linear_scale(-10, 0, 100, 0, 1) == 0.0
    assert PH.linear_scale(250, 0, 100, 0, 1) == 1.0
    assert PH.linear_scale(50, 0, 100, 100, 0) == 50.0

    class ModernBase:
        native_current_temperature = None

    class LegacyBase:
        pass

    class ModernSub(ModernBase):
        native_target_temperature = property(lambda self: 22.0)
        native_current_temperature = property(lambda self: 20.0)

    class LegacySub(LegacyBase):
        native_target_temperature = property(lambda self: 22.0)
        native_current_temperature = property(lambda self: 20.0)

    PH.alias_legacy_temperature_props(ModernSub, ModernBase)
    assert "target_temperature" not in ModernSub.__dict__

    PH.alias_legacy_temperature_props(LegacySub, LegacyBase)
    inst = LegacySub()
    assert inst.target_temperature == 22.0 and inst.current_temperature == 20.0


@pytest.mark.parametrize(
    ("mod_name", "cls_name", "extras"),
    [
        ("climate", "UniHomeClimate", ("SWING_ON", "SWING_OFF", "hvac_for")),
        ("fan", "UniHomeFan", ("pct_from_speed", "speed_from_pct")),
        ("humidifier", "UniHomeHumidifier", ()),
        ("water_heater", "UniHomeWaterHeater", ("DEFAULT_MODE", "F")),
        ("cover", "UniHomeCover", ("scale_to_ha", "scale_from_ha")),
        ("light", "UniHomeLight", ("to_ha_brightness", "from_ha_brightness", "int_to_rgb", "rgb_to_int")),
        ("number", "UniHomeNumber", ()),
        ("select", "UniHomeSelect", ()),
        ("text", "UniHomeText", ("MAX_LEN",)),
        ("lock", "UniHomeLock", ()),
        ("vacuum", "UniHomeVacuum", ("VacuumActivity", "activity_word")),
        ("media_player", "UniHomeMediaPlayer", ("F",)),
    ],
)
async def test_refactored_platform_exports_and_setup(
    mod_name: str, cls_name: str, extras: tuple[str, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = importlib.import_module(f"custom_components.unihome.{mod_name}")
    cls = getattr(mod, cls_name)
    assert isinstance(cls, type)
    assert inspect.iscoroutinefunction(mod.async_setup_entry)
    for attr in extras:
        assert hasattr(mod, attr), (mod_name, attr)

    registered: dict[str, Any] = {}
    esphome_calls: list[str] = []

    async def fake_esphome(_hass: Any, _entry: Any, _add: Any, platform: str) -> None:
        esphome_calls.append(platform)

    from custom_components.unihome.bridges import esphome as esphome_bridge

    monkeypatch.setattr(esphome_bridge, "async_setup_esphome_entities", fake_esphome)
    mgr = SimpleNamespace(register=lambda p, _add, f: registered.update(platform=p, factory=f))
    entry = SimpleNamespace(runtime_data=SimpleNamespace(manager=mgr))
    await mod.async_setup_entry(None, entry, lambda _ents: None)
    assert registered == {"platform": mod_name, "factory": cls}
    assert esphome_calls == (
        [mod_name]
        if mod_name in {"climate", "cover", "fan", "light", "lock", "number", "select", "text", "water_heater"}
        else []
    )


async def test_platform_entities_round_trip_via_helpers() -> None:
    from custom_components.unihome.humidifier import UniHomeHumidifier
    from custom_components.unihome.lock import UniHomeLock
    from custom_components.unihome.media_player import UniHomeMediaPlayer
    from custom_components.unihome.select import UniHomeSelect
    from custom_components.unihome.text import UniHomeText
    from custom_components.unihome.vacuum import UniHomeVacuum
    from custom_components.unihome.water_heater import UniHomeWaterHeater
    from tests.tha2.conftest import FakeRt, make

    # Humidifier
    rt = FakeRt()
    rt.lists[(2, 4)] = [(0, "Auto"), (1, "Sleep")]
    hum, _ = make(
        UniHomeHumidifier,
        {"on": (2, 1), "target_humidity": (2, 2), "current_humidity": (2, 3), "mode": (2, 4)},
        rt=rt,
        humidity_range=(30, 80),
    )
    rt.values.update({(2, 1): True, (2, 2): 50, (2, 3): 45, (2, 4): 1})
    assert (hum.is_on, hum.target_humidity, hum.current_humidity, hum.mode) == (True, 50.0, 45.0, "Sleep")
    assert hum.available_modes == ["Auto", "Sleep"]
    await hum.async_set_humidity(humidity=60)
    await hum.async_set_mode(mode="auto")
    await hum.async_turn_off()
    assert rt.writes == [{(2, 2): 60}, {(2, 4): 0}, {(2, 1): False}]

    # WaterHeater
    wh, wh_rt = make(UniHomeWaterHeater, {"on": (2, 1), "target_temperature": (2, 2), "current_temperature": (2, 3)})
    wh_rt.values.update({(2, 1): True, (2, 2): 48, (2, 3): 41})
    assert (wh.native_target_temperature, wh.native_current_temperature) == (48.0, 41.0)
    await wh.async_turn_on()
    assert wh_rt.last == {(2, 1): True}

    # Select & Text
    sel_rt = FakeRt()
    sel_rt.lists[(2, 1)] = [(1, "One"), (2, "Two")]
    sel, _ = make(UniHomeSelect, {"value": (2, 1)}, rt=sel_rt, value_labels={2: "Deux"})
    await sel.async_select_option(option="Deux")
    assert sel_rt.last == {(2, 1): 2}

    txt, txt_rt = make(UniHomeText, {"value": (2, 1)}, max_length=4)
    txt_rt.values[(2, 1)] = 123
    assert txt.native_value == "123"
    await txt.async_set_value("abcdef")
    assert txt_rt.last == {(2, 1): "abcd"}

    # Lock (prop fallback & action path)
    lk, lk_rt = make(UniHomeLock, {"locked": (2, 1)})
    lk_rt.values[(2, 1)] = 1
    assert lk.is_locked is True
    await lk.async_unlock()
    assert lk_rt.last == {(2, 1): False}

    lk_act, lk_act_rt = make(UniHomeLock, {"locked": (2, 1)}, actions={"lock": (2, 1)})
    await lk_act.async_lock()
    assert lk_act_rt.actions == [(2, 1, ())]

    # Vacuum & MediaPlayer
    vac_rt = FakeRt()
    vac_rt.lists[(2, 2)] = [(1, "Quiet"), (2, "Turbo")]
    vac, _ = make(
        UniHomeVacuum,
        {"status": (2, 1), "fan_level": (2, 2)},
        rt=vac_rt,
        actions={"start": (2, 1), "dock": (2, 2)},
    )
    assert vac.fan_speed_list == ["Quiet", "Turbo"]
    await vac.async_start()
    await vac.async_return_to_base()
    await vac.async_set_fan_speed(fan_speed="turbo")
    assert vac_rt.actions == [(2, 1, ()), (2, 2, ())]
    assert vac_rt.last == {(2, 2): 2}

    mp, mp_rt = make(
        UniHomeMediaPlayer,
        {"volume": (2, 1), "mute": (2, 2)},
        actions={"play": (3, 1), "next": (3, 2)},
    )
    mp_rt.values.update({(2, 1): 50, (2, 2): 0})
    assert mp.volume_level == 0.5 and mp.is_volume_muted is False
    await mp.async_set_volume_level(0.25)
    await mp.async_mute_volume(mute=True)
    await mp.async_media_play()
    await mp.async_media_next_track()
    assert mp_rt.writes == [{(2, 1): 25}, {(2, 2): True}]
    assert mp_rt.actions == [(3, 1, ()), (3, 2, ())]


# ------------------------------------------------------------ eco_* & ecosystems
def test_eco_helpers_and_reexports() -> None:
    from custom_components.unihome.ecosystems import config as eco_config, payload as eco_payload
    from custom_components.unihome import ecosystems

    assert eco_config._CAMERA_BRANDS == {
        dom: label for dom, (cat, label) in eco_config.ECOSYSTEM_DOMAINS.items() if cat == "cameras"
    }
    assert eco_config.is_protocol_enabled("ble", {"enabled": False}) is False
    assert eco_config.is_protocol_enabled("ble", {}) is True
    assert eco_config.is_protocol_enabled("aqara", {"enabled": "off"}) is False
    assert eco_config.is_protocol_enabled("aqara", {"enabled": False}) is False
    assert eco_config.is_protocol_enabled("aqara", {"enabled": "auto"}) is True
    assert eco_config.is_protocol_enabled("aqara", None) is True

    assert eco_config.split_host_list("10.0.0.1, 10.0.0.2; 10.0.0.3") == ["10.0.0.1", "10.0.0.2", "10.0.0.3"]
    assert eco_config.split_host_list((" 10.0.0.4 ", "")) == ["10.0.0.4"]
    with pytest.raises(ValueError, match="invalid aqara hosts"):
        eco_config.split_host_list(42)

    redacted = eco_payload.redact_haier_devices([
        {"host": "10.0.0.9", "key": "secret"},
        "not-a-dict",  # type: ignore[list-item]
    ])
    assert redacted == [{
        "host": "10.0.0.9",
        "port": 56800,
        "mac": "",
        "model": "LHPA200-1.0HU1",
        "name": "",
        "enabled": True,
        "has_key": True,
    }]

    for name in ecosystems.__all__:
        assert hasattr(ecosystems, name), name


# ------------------------------------------------------------ cli & migration helpers
def test_cli_common_and_migration_reexports(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    from unihome.cli import _common, migrate_cmd, migrate_model, migrate_refs

    _common.emit_output(False, {"a": 1}, "human text")
    _common.emit_output(True, {"a": 1}, "human text")
    out = capsys.readouterr().out
    assert "human text\n{\n" in out

    assert _common.pick_attrs(SimpleNamespace(x=1, y="two", z=3), ("x", "y")) == {"x": 1, "y": "two"}
    assert _common.dedup_lookup(["b", "", "a", "b", "missing"], {"a": 10, "b": 20}) == [20, 10]
    assert _common.merge_unique_sorted(["b", "a"], ["c", "a"]) == ["a", "b", "c"]
    assert _common.str_pairs([("mqtt", 123, "extra"), ["mac", "aa:bb"], ("short",), None]) == [
        ("mqtt", "123"),
        ("mac", "aa:bb"),
    ]

    dev = migrate_model.DeviceSnapshot.from_storage_row({
        "id": "d1",
        "identifiers": [["unihome", "1001"]],
        "connections": [["mac", "AA:BB:CC:DD:EE:FF"]],
        "config_entries": ["c1"],
        "name": "Lamp",
        "labels": ["l2", "l1", "l1"],
    })
    assert dev.to_dict()["labels"] == ["l1", "l2"]
    assert dev.to_dict()["identifiers"] == [["unihome", "1001"]]

    ent = migrate_model.EntitySnapshot.from_storage_row({
        "entity_id": "light.lamp",
        "unique_id": "1001_light_2",
        "platform": "unihome",
        "id": "abcd" * 8,
        "options": {"conversation": {"should_expose": True}},
        "aliases": ["z", "a"],
    })
    ent_dict = ent.to_dict()
    assert ent_dict["registry_id"] == "abcd" * 8 and ent_dict["aliases"] == ["a", "z"]

    cfg = migrate_model.ConfigEntrySnapshot.from_storage_row({"entry_id": "e1", "domain": "unihome", "title": "UH"})
    assert cfg.to_dict() == {"entry_id": "e1", "domain": "unihome", "title": "UH", "disabled_by": None}

    (tmp_path / "automations.yaml").write_text("entity_id: light.old_lamp\n", encoding="utf-8")
    r_list = migrate_refs.scan_references(
        tmp_path,
        ["light.old_lamp"],
        matches_by_source={"light.old_lamp": {"target_entity_id": "light.uh_lamp"}},
        rename_entity_ids=False,
    )
    r_report, unscanned = migrate_refs.scan_references_report(
        tmp_path,
        ["light.old_lamp"],
        matches_by_source={"light.old_lamp": {"target_entity_id": "light.uh_lamp"}},
        rename_entity_ids=False,
    )
    assert r_list == r_report and unscanned == [] and r_list[0]["category"] == "needs_manual_update"

    for name in migrate_cmd.__all__:
        assert hasattr(migrate_cmd, name), name


# ------------------------------------------------------------ net helpers
async def test_net_mqtt_helpers_and_safe_close() -> None:
    from unihome.net import engine, mqtt, mqtt_nibble

    for name in (
        "CONNECT", "CONNACK", "PUBLISH", "PUBACK", "PUBREC", "PUBREL", "PUBCOMP",
        "SUBSCRIBE", "SUBACK", "UNSUBSCRIBE", "UNSUBACK", "PINGREQ", "PINGRESP", "DISCONNECT",
    ):
        assert getattr(mqtt_nibble, name) == (getattr(mqtt, name) >> 4)
    assert mqtt_nibble.MAX_PACKET == mqtt.MAX_PACKET

    props_raw = (
        bytes([0x24, 1])                                       # u8 retain available
        + bytes([0x21]) + struct.pack(">H", 32)                # u16 receive maximum
        + bytes([0x27]) + struct.pack(">I", 65536)             # u32 max packet size
        + bytes([0x12]) + mqtt.mqtt_string("assigned-id")      # UTF-8 string
        + bytes([0x16]) + struct.pack(">H", 2) + b"\xaa\xbb"   # binary data
        + bytes([0x26]) + mqtt.mqtt_string("k") + mqtt.mqtt_string("v")  # user property
    )
    body = b"\x00\x00" + mqtt.encode_remaining_length(len(props_raw)) + props_raw
    parsed = mqtt.parse_connack_props(body, version=5)
    assert parsed == {0x24: 1, 0x21: 32, 0x27: 65536, 0x12: "assigned-id", 0x16: b"\xaa\xbb"}
    # Truncated trailing property safely stops without discarding earlier properties
    trunc_body = b"\x00\x00" + mqtt.encode_remaining_length(len(props_raw) + 2) + props_raw + b"\x12\x00"
    assert mqtt.parse_connack_props(trunc_body, version=5)[0x21] == 32

    assert mqtt._alloc_free_pid(0, lambda pid: pid == 1) == 2
    assert mqtt._alloc_free_pid(0xFFFF, lambda _pid: False) == 1
    with pytest.raises(mqtt.MqttError, match="no free packet id"):
        mqtt._alloc_free_pid(0, lambda _pid: True)

    seen: list[str] = []
    await mqtt.call_maybe_async(lambda x: seen.append(x), "sync")

    async def _async_hook(x: str) -> None:
        seen.append(x)

    await mqtt.call_maybe_async(_async_hook, "async")
    await mqtt.call_maybe_async(lambda: (_ for _ in ()).throw(ValueError("boom")), debug_only=True)
    assert seen == ["sync", "async"]

    class BrokenWriter:
        def close(self) -> None:
            raise ValueError("custom mock close error")

        async def wait_closed(self) -> None:
            raise ValueError("custom mock wait error")

    await engine.safe_close_writer(BrokenWriter())  # type: ignore[arg-type]
