"""R44 tests: spec description/URN normalization, entity rules, and case-insensitive model lookups."""
from __future__ import annotations

import json

import pytest

from unihome.core.customizes import miio2miot as mm
from unihome.core.customizes.store import Customizes
from unihome.core.entities import ActionRef, Platform, PropRef, build_entities
from unihome.core.spec import (
    DeviceSpec,
    SpecAction,
    SpecEvent,
    SpecLoader,
    SpecProperty,
    SpecService,
    Urn,
    ValueListItem,
    parse_spec,
)

NS = "miot-spec-v2"


def _prop(
    iid: int,
    name: str,
    fmt: str = "uint8",
    access: tuple[str, ...] = ("read", "write", "notify"),
    *,
    desc: str | None = None,
    unit: str | None = None,
    rng: list[float] | None = None,
    vlist: list[tuple[int | str, str]] | None = None,
    ns: str = NS,
) -> dict:
    d: dict = {
        "iid": iid,
        "type": f"urn:{ns}:property:{name}:0000{iid:04X}:fake:1",
        "format": fmt,
        "access": list(access),
    }
    if desc is not None:
        d["description"] = desc
    if unit is not None:
        d["unit"] = unit
    if rng is not None:
        d["value-range"] = rng
    if vlist is not None:
        d["value-list"] = [{"value": v, "description": t} for v, t in vlist]
    return d


def _action(iid: int, name: str, *, ins: tuple[int, ...] = (), desc: str | None = None, ns: str = NS) -> dict:
    d: dict = {
        "iid": iid,
        "type": f"urn:{ns}:action:{name}:0000{iid:04X}:fake:1",
        "in": list(ins),
        "out": [],
    }
    if desc is not None:
        d["description"] = desc
    return d


def _svc(
    iid: int,
    name: str,
    props: list[dict] = (),
    actions: list[dict] = (),
    events: list[dict] = (),
    *,
    desc: str | None = None,
    ns: str = NS,
) -> dict:
    d: dict = {
        "iid": iid,
        "type": f"urn:{ns}:service:{name}:0000{iid:04X}:fake:1",
        "properties": list(props),
        "actions": list(actions),
        "events": list(events),
    }
    if desc is not None:
        d["description"] = desc
    return d


def _by_key(ents):
    return {e.key: e for e in ents}


# ---------------------------------------------------------------------------
# 1. Spec description normalization & missing type URN resolution
# ---------------------------------------------------------------------------


def test_parse_spec_normalizes_empty_and_na_descriptions() -> None:
    doc = {
        "type": f"urn:{NS}:device:pet-feeder:0000A06C:fake:1",
        "description": "N/A",
        "services": [
            {
                "iid": 2,
                "type": f"urn:{NS}:service:pet-feeder:000078A0:fake:1",
                "description": "NA",
                "properties": [
                    _prop(
                        1,
                        "feeding-measure",
                        desc="",
                        vlist=[(0, ""), (1, "NA"), (2, "N/A"), (3, "Three")],
                    ),
                    _prop(2, "pet-food-left", access=("read",), desc="  na "),
                ],
                "actions": [
                    _action(1, "pet-food-out", desc="N/A"),
                    _action(2, "reset-desiccant", desc="Reset Desiccant"),
                ],
                "events": [
                    {
                        "iid": 1,
                        "type": f"urn:{NS}:event:food-low:00005001:fake:1",
                        "description": "n/a",
                        "arguments": [],
                    }
                ],
            }
        ],
    }
    spec = parse_spec(doc)
    assert spec.description == "pet-feeder"
    svc = spec.service(2)
    assert svc is not None and svc.description == "pet-feeder"
    p1 = spec.prop(2, 1)
    assert p1 is not None and p1.description == "feeding-measure"
    assert [(i.value, i.description) for i in p1.value_list] == [
        (0, "0"),
        (1, "1"),
        (2, "2"),
        (3, "Three"),
    ]
    assert p1.list_description(1) == "1"
    assert p1.list_value("2") == 2
    assert spec.prop(2, 2).description == "pet-food-left"
    assert spec.action(2, 1).description == "pet-food-out"
    assert spec.action(2, 2).description == "Reset Desiccant"
    assert spec.event(2, 1).description == "food-low"


async def test_cached_spec_restore_normalizes_descriptions_and_value_list(tmp_path) -> None:
    urn = f"urn:{NS}:device:pet-feeder:0000A06C:cache-test:1"
    raw_doc = {
        "type": urn,
        "description": "NA",
        "services": [
            _svc(
                2,
                "pet-feeder",
                desc="N/A",
                props=[_prop(1, "mode", desc="", vlist=[(0, "NA"), (1, "n/a"), (2, "Auto")])],
                actions=[_action(1, "pet-food-out", desc=" ")],
                events=[{"iid": 1, "type": f"urn:{NS}:event:empty:00005001:fake:1", "description": "NA", "arguments": []}],
            )
        ],
    }
    inst_dir = tmp_path / "instances"
    inst_dir.mkdir(parents=True)
    from unihome.core.spec import _safe_name

    (inst_dir / f"{_safe_name(urn)}.json").write_text(json.dumps(raw_doc), encoding="utf-8")
    loader = SpecLoader(None, tmp_path)
    restored = await loader.get(urn)
    assert restored.description == "pet-feeder"
    assert restored.service(2).description == "pet-feeder"
    assert restored.prop(2, 1).description == "mode"
    assert [(i.value, i.description) for i in restored.prop(2, 1).value_list] == [
        (0, "0"),
        (1, "1"),
        (2, "Auto"),
    ]
    assert restored.action(2, 1).description == "pet-food-out"
    assert restored.event(2, 1).description == "empty"

    # Direct DeviceSpec registration via SpecLoader.add also normalizes cached objects.
    direct = DeviceSpec(
        urn=Urn.parse(urn),
        description="N/A",
        services={
            2: SpecService(
                siid=2,
                urn=Urn.parse(f"urn:{NS}:service:pet-feeder:000078A0:fake:1"),
                description="",
                properties={
                    1: SpecProperty(
                        siid=2,
                        piid=1,
                        urn=Urn.parse(f"urn:{NS}:property:mode:00000001:fake:1"),
                        description="NA",
                        value_list=(ValueListItem(0, "N/A"), ValueListItem(1, "")),
                    )
                },
                actions={
                    1: SpecAction(
                        siid=2,
                        aiid=1,
                        urn=Urn.parse(f"urn:{NS}:action:pet-food-out:00002801:fake:1"),
                        description="N/A",
                    )
                },
                events={
                    1: SpecEvent(
                        siid=2,
                        eiid=1,
                        urn=Urn.parse(f"urn:{NS}:event:food-low:00005001:fake:1"),
                        description="NA",
                    )
                },
            )
        },
    )
    reg = SpecLoader(None).add(direct)
    assert reg.description == "pet-feeder"
    assert reg.service(2).description == "pet-feeder"
    assert reg.prop(2, 1).description == "mode"
    assert [(i.value, i.description) for i in reg.prop(2, 1).value_list] == [(0, "0"), (1, "1")]
    assert reg.action(2, 1).description == "pet-food-out"
    assert reg.event(2, 1).description == "food-low"


def test_missing_spec_type_resolves_from_spec_type_or_model_and_preserves_urn_parse() -> None:
    # Existing Urn.parse behavior stays unchanged.
    assert Urn.parse("").raw == ""
    assert Urn.parse("plain-name").name == "plain-name"

    from_spec_type = parse_spec({
        "type": "",
        "spec_type": f"urn:{NS}:device:light:0000A001:fake:1",
        "services": [],
    })
    assert from_spec_type.urn.name == "light"
    assert from_spec_type.type == f"urn:{NS}:device:light:0000A001:fake:1"

    from_model = parse_spec({"model": "yeelink.light.ceiling1", "services": []})
    assert from_model.urn.name == "light"
    assert from_model.type.startswith(f"urn:{NS}:device:light:")

    loader = SpecLoader(None)
    added = loader.add({"services": []}, model="yeelink.light.ceiling1")
    assert added.urn.name == "light"
    assert loader.cached(added.type) is added


# ---------------------------------------------------------------------------
# 2. Entity builder rules
# ---------------------------------------------------------------------------


def test_pet_feeder_manual_feed_actions_auto_exposed_without_conflicts() -> None:
    doc = {
        "type": f"urn:{NS}:device:pet-feeder:0000A06C:mmgg-fi1:1",
        "services": [
            _svc(
                2,
                "pet-feeder",
                props=[_prop(1, "feeding-measure", "uint8", ("read", "write"), rng=[1, 10, 1])],
                actions=[
                    _action(1, "pet-food-out", ins=(1,), ns="mmgg-spec"),
                    _action(2, "pet-food-out-left", ins=(1,)),
                    _action(3, "pet-food-out-right", ins=()),
                ],
                ns="mmgg-spec",
            )
        ],
    }
    spec = parse_spec(doc)
    ents = _by_key(build_entities(spec))
    for aiid in (1, 2, 3):
        b = ents[f"button_2_{aiid}"]
        assert b.platform is Platform.BUTTON
        assert b.actions == {"press": ActionRef(2, aiid)}
        assert b.disabled is False
    assert ents["button_2_1"].options["params"] == [1]
    assert ents["button_2_2"].options["params"] == [1]
    assert "params" not in ents["button_2_3"].options

    # With shipped customizes for a feeder model, no duplicate button_2_1 is created.
    custom_ents = build_entities(spec, "mmgg.feeder.fi1")
    btn_keys = [e.key for e in custom_ents if e.platform is Platform.BUTTON and e.key == "button_2_1"]
    assert btn_keys == ["button_2_1"]


@pytest.mark.parametrize("svc_name", ["airer", "clothes-dryer"])
def test_clothes_airer_and_dryer_motor_controls_map_to_cover(svc_name: str) -> None:
    spec = parse_spec({
        "type": f"urn:{NS}:device:{svc_name}:0000A00D:fake:1",
        "services": [
            _svc(
                2,
                svc_name,
                props=[
                    _prop(
                        1,
                        "motor-control",
                        "uint8",
                        ("write",),
                        vlist=[(0, "Pause"), (1, "Up"), (2, "Down"), (3, "Stop")],
                    ),
                    _prop(2, "current-position", "uint8", ("read", "notify"), rng=[0, 100, 1]),
                ],
            )
        ],
    })
    ents = _by_key(build_entities(spec, overrides={}))
    cov = ents["cover_2"]
    assert cov.platform is Platform.COVER and cov.primary is True
    assert cov.device_class == "shade"
    assert cov.options["motor_values"] == {"stop": 0, "open": 1, "close": 2}


def test_fan_direction_role_attached_only_when_writable() -> None:
    spec_rw = parse_spec({
        "type": f"urn:{NS}:device:fan:0000A005:fake:1",
        "services": [
            _svc(
                2,
                "fan",
                props=[
                    _prop(1, "on", "bool"),
                    _prop(2, "fan-direction", "uint8", ("read", "write"), vlist=[(0, "Forward"), (1, "Reverse")]),
                ],
            )
        ],
    })
    ents_rw = _by_key(build_entities(spec_rw, overrides={}))
    assert ents_rw["fan_2"].props["direction"] == PropRef(2, 2)
    assert "select_2_2" not in ents_rw

    spec_ro = parse_spec({
        "type": f"urn:{NS}:device:fan:0000A005:fake:1",
        "services": [
            _svc(
                2,
                "fan",
                props=[
                    _prop(1, "on", "bool"),
                    _prop(2, "direction", "uint8", ("read",), vlist=[(0, "Forward"), (1, "Reverse")]),
                ],
            )
        ],
    })
    ents_ro = _by_key(build_entities(spec_ro, overrides={}))
    assert "direction" not in ents_ro["fan_2"].props
    assert ents_ro["sensor_2_2"].platform is Platform.SENSOR


def test_climate_fan_range_attached_without_breaking_vlist_fan_modes() -> None:
    spec_rng = parse_spec({
        "type": f"urn:{NS}:device:air-conditioner:0000A004:fake:1",
        "services": [
            _svc(
                2,
                "air-conditioner",
                props=[
                    _prop(1, "on", "bool"),
                    _prop(2, "mode", "uint8", vlist=[(0, "Cool"), (1, "Heat")]),
                    _prop(3, "target-temperature", "float", unit="celsius", rng=[16, 30, 0.5]),
                    _prop(4, "fan-level", "uint8", rng=[1, 7, 1]),
                ],
            )
        ],
    })
    ents_rng = _by_key(build_entities(spec_rng, overrides={}))
    clim = ents_rng["climate_2"]
    assert clim.options["fan_range"] == (1.0, 7.0, 1.0)
    assert "fan_modes" not in clim.options
    assert "number_2_4" in ents_rng

    spec_vlist = parse_spec({
        "type": f"urn:{NS}:device:air-conditioner:0000A004:fake:1",
        "services": [
            _svc(
                2,
                "air-conditioner",
                props=[
                    _prop(1, "on", "bool"),
                    _prop(2, "mode", "uint8", vlist=[(0, "Cool")]),
                    _prop(3, "target-temperature", "float", unit="celsius", rng=[16, 30, 0.5]),
                    _prop(4, "fan-level", "uint8", vlist=[(0, "Auto"), (1, "High")]),
                ],
            )
        ],
    })
    ents_vlist = _by_key(build_entities(spec_vlist, overrides={}))
    assert ents_vlist["climate_2"].options["fan_modes"] == ["Auto", "High"]
    assert "fan_range" not in ents_vlist["climate_2"].options
    assert ents_vlist["climate_2"].props["fan_level"] == PropRef(2, 4)


def test_co2_sensors_keep_raw_precision_and_measurement_state_class() -> None:
    spec = parse_spec({
        "type": f"urn:{NS}:device:air-monitor:0000A008:fake:1",
        "services": [
            _svc(
                2,
                "environment",
                props=[
                    _prop(1, "co2-density", "float", ("read", "notify"), unit="ppm", rng=[0, 10000, 100]),
                    _prop(2, "co2", "uint16", ("read", "notify"), unit="ppm", rng=[400, 5000, 100]),
                    _prop(3, "co2-density", "float", ("read", "notify"), unit="ppm", rng=[0, 5000, 0.1]),
                ],
            )
        ],
    })
    ents = _by_key(build_entities(spec, overrides={}))
    for key in ("sensor_2_1", "sensor_2_2"):
        s = ents[key]
        assert s.device_class == "carbon_dioxide"
        assert s.options["state_class"] == "measurement"
        assert "precision" not in s.options
    fine = ents["sensor_2_3"]
    assert fine.options["state_class"] == "measurement"
    assert fine.options["precision"] == 1


# ---------------------------------------------------------------------------
# 3. Case-insensitive model/customize lookups
# ---------------------------------------------------------------------------


def test_customizes_store_case_insensitive_with_exact_priority() -> None:
    cz = Customizes(
        models={
            "Lumi.*": {"interval_seconds": 30, "sensor_properties": ["a"]},
            "lumi.plug.v1": {"interval_seconds": 20, "sensor_properties": ["b"]},
            "Lumi.Plug.V1": {"interval_seconds": 10},
        },
        entities={
            "lumi.plug.v1": {"temperature": {"unit_of_measurement": "C"}},
        },
    )
    # Exact match beats case-insensitive match and glob.
    exact = cz.model_options("Lumi.Plug.V1")
    assert exact["interval_seconds"] == 10
    assert exact["sensor_properties"] == ["a", "b"]

    # Case-insensitive query resolves mixed-case globs and keys.
    other = cz.model_options("LUMI.SENSOR.X1")
    assert other["interval_seconds"] == 30
    assert cz.has_model("LUMI.PLUG.V1") is True
    assert cz.entity_options("LUMI.PLUG.V1") == {"temperature": {"unit_of_measurement": "C"}}

    # User layer overrides shipped key regardless of casing.
    layered = cz.with_user({"lumi.plug.v1": {"interval_seconds": 5}})
    assert layered.model_options("Lumi.Plug.V1")["interval_seconds"] == 5


def test_miio2miot_case_insensitive_with_exact_priority(monkeypatch: pytest.MonkeyPatch) -> None:
    mm.clear_cache()
    sample = {
        "zhimi.fan.v1": {"miio_specs": {"prop.2.1": {"prop": "power", "setter": True, "format": "onoff"}}},
        "Zhimi.Fan.V1": {"miio_specs": {"prop.2.1": {"prop": "exact_power", "setter": True, "format": "onoff"}}},
        "lumi.plug.v1": {"without_props": True},
        "lumi.plug.v2": "LUMI.PLUG.V1",
        "base.model": {"miio_specs": {"prop.2.2": {"prop": "mode"}}},
        "child.model": {"extend_model": "BASE.MODEL", "miio_specs": {"prop.2.3": {"prop": "temp"}}},
    }
    monkeypatch.setattr(mm, "_data", lambda: sample)

    # Exact case takes priority when both casings exist.
    assert mm.for_model("Zhimi.Fan.V1").rules[(2, 1)].prop == "exact_power"
    assert mm.for_model("zhimi.fan.v1").rules[(2, 1)].prop == "power"
    # Mixed-case query falls back case-insensitively.
    assert mm.for_model("ZHIMI.FAN.V1").rules[(2, 1)].prop == "power"

    assert mm.is_unsupported_legacy("LUMI.PLUG.V1") is True
    assert mm.is_unsupported_legacy("Lumi.Plug.V2") is True

    child = mm.for_model("CHILD.MODEL")
    assert child is not None and child.legacy_map() == {"2.2": "mode", "2.3": "temp"}
