"""Tests for expanded customizes schema fields: swing_property, without_mode_off, vacuum_map_*, action_params."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from unihome.core.customizes.apply import build_entities_for_model
from unihome.core.customizes.store import Customizes
from unihome.core.entities import Platform
from unihome.core.spec import DeviceSpec, SpecAction, SpecProperty, SpecService, Urn, ValueListItem as ValueItem


def _heater_spec() -> DeviceSpec:
    return DeviceSpec(
        urn=Urn.parse("urn:miot-spec-v2:device:heater:0000A01A:zhimi-nb1:1"),
        services={
            2: SpecService(
                siid=2,
                urn=Urn.parse("urn:miot-spec-v2:service:heater:0000782E:zhimi-nb1:1"),
                properties={
                    1: SpecProperty(
                        siid=2, piid=1,
                        urn=Urn.parse("urn:miot-spec-v2:property:on:00000006:zhimi-nb1:1"),
                        format="bool", access=("read", "write", "notify"),
                    ),
                    2: SpecProperty(
                        siid=2, piid=2,
                        urn=Urn.parse("urn:miot-spec-v2:property:target-temperature:00000021:zhimi-nb1:1"),
                        format="float", access=("read", "write", "notify"),
                    ),
                    3: SpecProperty(
                        siid=2, piid=3,
                        urn=Urn.parse("urn:miot-spec-v2:property:mode:00000008:zhimi-nb1:1"),
                        format="uint8", access=("read", "write", "notify"),
                        value_list=(ValueItem(0, "Fan not swing"), ValueItem(1, "Fan swing")),
                    ),
                },
            ),
        },
    )


def _humidifier_spec() -> DeviceSpec:
    return DeviceSpec(
        urn=Urn.parse("urn:miot-spec-v2:device:humidifier:0000A00E:zhimi-ca6:1"),
        services={
            2: SpecService(
                siid=2,
                urn=Urn.parse("urn:miot-spec-v2:service:humidifier:00007818:zhimi-ca6:1"),
                properties={
                    1: SpecProperty(
                        siid=2, piid=1,
                        urn=Urn.parse("urn:miot-spec-v2:property:on:00000006:zhimi-ca6:1"),
                        format="bool", access=("read", "write", "notify"),
                    ),
                    2: SpecProperty(
                        siid=2, piid=2,
                        urn=Urn.parse("urn:miot-spec-v2:property:mode:00000008:zhimi-ca6:1"),
                        format="uint8", access=("read", "write", "notify"),
                        value_list=(ValueItem(0, "Off"), ValueItem(1, "Auto"), ValueItem(2, "Strong")),
                    ),
                },
            ),
        },
    )


def _vacuum_spec() -> DeviceSpec:
    return DeviceSpec(
        urn=Urn.parse("urn:miot-spec-v2:device:vacuum:0000A006:xiaomi-ov42gl:1"),
        services={
            2: SpecService(
                siid=2,
                urn=Urn.parse("urn:miot-spec-v2:service:vacuum:00007810:xiaomi-ov42gl:1"),
                properties={
                    1: SpecProperty(
                        siid=2, piid=1,
                        urn=Urn.parse("urn:miot-spec-v2:property:status:00000007:xiaomi-ov42gl:1"),
                        format="uint8", access=("read", "notify"),
                        value_list=(ValueItem(1, "Idle"), ValueItem(2, "Cleaning")),
                    ),
                },
                actions={
                    1: SpecAction(
                        siid=2, aiid=1,
                        urn=Urn.parse("urn:miot-spec-v2:action:start-sweep:00002801:xiaomi-ov42gl:1"),
                    ),
                },
            ),
        },
    )


def _feeder_spec() -> DeviceSpec:
    return DeviceSpec(
        urn=Urn.parse("urn:miot-spec-v2:device:pet-feeder:0000A06C:mmgg-fi1:1"),
        services={
            2: SpecService(
                siid=2,
                urn=Urn.parse("urn:miot-spec-v2:service:pet-feeder:0000787D:mmgg-fi1:1"),
                actions={
                    1: SpecAction(
                        siid=2, aiid=1,
                        urn=Urn.parse("urn:miot-spec-v2:action:pet-food-out:00002801:mmgg-fi1:1"),
                        description="Pet Food Out",
                    ),
                },
            ),
        },
    )


def test_swing_property_repoints_climate_swing() -> None:
    spec = _heater_spec()
    cz = Customizes(models={"zhimi.heater.nb1": {"swing_property": "heater.mode"}})
    ents = build_entities_for_model(spec, "zhimi.heater.nb1", customizes=cz)
    clim = next(e for e in ents if e.primary and e.platform is Platform.CLIMATE)
    assert "swing" in clim.props
    assert (clim.props["swing"].siid, clim.props["swing"].piid) == (2, 3)


def test_without_mode_off_passthrough_and_humidifier_filter() -> None:
    spec = _humidifier_spec()
    cz = Customizes(models={"zhimi.humidifier.ca6": {"without_mode_off": True}})
    ents = build_entities_for_model(spec, "zhimi.humidifier.ca6", customizes=cz)
    hum = next(e for e in ents if e.primary and e.platform is Platform.HUMIDIFIER)
    assert hum.options["without_mode_off"] is True

    stubs = str(Path(__file__).resolve().parents[1] / "ha" / "stubs")
    added = stubs not in sys.path
    if added:
        sys.path.insert(0, stubs)
    try:
        from custom_components.unihome.humidifier import UniHomeHumidifier

        info = SimpleNamespace(did="1", model="zhimi.humidifier.ca6", name="Hum", urn="")
        rt = SimpleNamespace(
            hub=SimpleNamespace(spec_for=lambda _d: spec, device=lambda _d: info),
            device_info=lambda _i: {},
            value=lambda _d, _s, _p: None,
            value_list=lambda _d, s, p: [(i.value, i.description) for i in spec.prop(s, p).value_list],
        )
        ent = UniHomeHumidifier(rt, info, hum)
        assert ent._attr_available_modes == ["Auto", "Strong"]
    finally:
        if added and stubs in sys.path:
            sys.path.remove(stubs)


def test_vacuum_map_options_passthrough() -> None:
    spec = _vacuum_spec()
    cz = Customizes(models={
        "xiaomi.vacuum.ov42gl": {
            "vacuum_map_type": "interim_file",
            "vacuum_map_name": "{{ uid }}/{{ did }}/map",
            "vacuum_map_template": "{{ {'w': map_obj.width} }}",
            "vacuum_map_interval": 15,
            "vacuum_map_image": True,
            "vacuum_room_property": "room_information",
            "vacuum_room_clean_action": "start_vacuum_room_sweep",
        }
    })
    ents = build_entities_for_model(spec, "xiaomi.vacuum.ov42gl", customizes=cz)
    vac = next(e for e in ents if e.primary and e.platform is Platform.VACUUM)
    assert vac.options["vacuum_map_type"] == "interim_file"
    assert vac.options["vacuum_map_name"] == "{{ uid }}/{{ did }}/map"
    assert vac.options["vacuum_map_template"] == "{{ {'w': map_obj.width} }}"
    assert vac.options["vacuum_map_interval"] == 15
    assert vac.options["vacuum_room_property"] == "room_information"
    assert vac.options["vacuum_room_clean_action"] == "start_vacuum_room_sweep"
    image = next(e for e in ents if e.platform is Platform.IMAGE)
    assert image.key == f"{vac.key}_map"
    assert image.options["vacuum_map_image"] is True


async def test_action_params_attached_and_passed_by_button() -> None:
    spec = _feeder_spec()
    cz = Customizes(
        models={"mmgg.feeder.fi1": {"button_actions": ["pet_food_out"]}},
        entities={"mmgg.feeder.fi1": {"pet_food_out": {"action_params": 1}}},
    )
    ents = build_entities_for_model(spec, "mmgg.feeder.fi1", customizes=cz)
    btn_desc = next(e for e in ents if e.platform is Platform.BUTTON)
    assert btn_desc.options["action_params"] == 1
    assert btn_desc.options["params"] == 1

    # Verify wake_up empty string stays ("",) rather than ()
    stubs = str(Path(__file__).resolve().parents[1] / "ha" / "stubs")
    added = stubs not in sys.path
    if added:
        sys.path.insert(0, stubs)
    try:
        from custom_components.unihome.button import UniHomeButton

        for desc_opts, expected in (
            ({"action_params": 1}, (1,)),
            ({"action_params": ""}, ("",)),
            ({"action_params": [1, 2]}, (1, 2)),
            ({"params": [3]}, (3,)),
        ):
            btn = UniHomeButton.__new__(UniHomeButton)
            btn.did = "f1"
            btn.desc = SimpleNamespace(options=desc_opts)
            btn.async_run_action = AsyncMock()
            await btn.async_press()
            btn.async_run_action.assert_awaited_once_with("press", expected)
    finally:
        if added and stubs in sys.path:
            sys.path.remove(stubs)
