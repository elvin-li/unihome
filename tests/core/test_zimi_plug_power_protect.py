"""Tests for Zimi zimi.plug.zncz01 power-protect power-value scaling to Watts."""

from __future__ import annotations

from unihome.core.entities import Platform, build_entities
from unihome.core.spec import parse_spec
from unihome.core.types import PropKey, PropValue


def test_zncz01_power_protect_number_scales_to_watts() -> None:
    doc = {
        "type": "urn:miot-spec-v2:device:outlet:0000A002:zimi-zncz01:2:0000C816",
        "description": "Single Control Outlet",
        "services": [
            {
                "iid": 2,
                "type": "urn:miot-spec-v2:service:switch:0000780C:zimi-zncz01:1:0000C816",
                "description": "Switch",
                "properties": [
                    {
                        "iid": 1,
                        "type": "urn:miot-spec-v2:property:on:00000006:zimi-zncz01:1:0000C816",
                        "description": "Switch Status",
                        "format": "bool",
                        "access": ["read", "write", "notify"],
                    }
                ],
            },
            {
                "iid": 7,
                "type": "urn:zimi-spec:service:power-protect:00007803:zimi-zncz01:2",
                "description": "power-protect",
                "properties": [
                    {
                        "iid": 2,
                        "type": "urn:zimi-spec:property:power-value:00000002:zimi-zncz01:2",
                        "description": "power-value",
                        "format": "uint32",
                        "access": ["read", "notify", "write"],
                        "unit": "none",
                        "value-range": [0, 163840000, 1],
                    }
                ],
            },
        ],
    }
    spec = parse_spec(doc)
    ents = {e.key: e for e in build_entities(spec, "zimi.plug.zncz01", hide_non_standard=False)}
    num_desc = ents["number_7_2"]
    assert num_desc.platform is Platform.NUMBER
    assert num_desc.unit == "W"
    assert num_desc.device_class == "power"
    assert num_desc.options["max"] == 163840000
    assert num_desc.options["precision"] == 0
    assert num_desc.options["value_ratio"] == 1.0 / 65536.0

    from custom_components.unihome.number import UniHomeNumber

    calls: list[dict[str, object]] = []

    class _FakeRt:
        @staticmethod
        def device_info(_info):
            return {"identifiers": {("unihome", "1045951109")}}

        @staticmethod
        def value(did: str, siid: int, piid: int):
            pv = state_holder.get(PropKey(did, siid, piid))
            return pv.value if pv is not None else None

        async def async_set(self, _did: str, pairs: dict[object, object]) -> None:
            calls.append({f"{p[0]}.{p[1]}": v for p, v in pairs.items()})

    k = PropKey("1045951109", 7, 2)
    state_holder: dict[PropKey, PropValue] = {
        k: PropValue(key=k, value=141200017, ts=1.0),
    }

    class _FakeHub:
        @staticmethod
        def device(_did: str):
            return None

        @staticmethod
        def get_prop(_did: str, key: PropKey):
            return state_holder.get(key)

    rt = _FakeRt()
    rt.hub = _FakeHub()
    info = type("Info", (), {"did": "1045951109", "name": "厨房插座", "model": "zimi.plug.zncz01", "room": ""})()
    ent = UniHomeNumber(rt, info, num_desc)
    assert ent.native_min_value == 0.0
    assert ent.native_max_value == 2500.0
    assert ent.native_step == 1.0
    assert ent.native_unit_of_measurement == "W"
    assert ent.native_value == 2155.0

    state_holder[k] = PropValue(key=k, value=163840000, ts=2.0)
    assert ent.native_value == 2500.0

    import asyncio

    asyncio.run(ent.async_set_native_value(2000.0))
    assert calls == [{"7.2": 131072000}]
