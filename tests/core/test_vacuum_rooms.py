"""Native vacuum room-cleaning and map-image tests."""
from __future__ import annotations

import base64
import json
import zlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from custom_components.unihome.core.vacuum_map import _decode_map
from custom_components.unihome.core.vacuum_map_render import (
    VacuumMapRenderError,
    render_map_png,
)
from custom_components.unihome.core.vacuum_rooms import (
    map_identity,
    map_prefix,
    normalize_rooms,
    template_attr_refs,
)
from custom_components.unihome.vacuum import UniHomeVacuum
from unihome.core.customizes.apply import build_entities_for_model
from unihome.core.customizes.store import Customizes
from unihome.core.entities import Platform
from unihome.core.spec import parse_spec
from unihome.core.types import DeviceInfo, PropValue


def _room_spec():
    return parse_spec(
        {
            "type": "urn:miot-spec-v2:device:vacuum:0000A006:fake-room:1",
            "description": "Room vacuum",
            "services": [
                {
                    "iid": 2,
                    "type": "urn:miot-spec-v2:service:vacuum:00000002:fake:1",
                    "description": "Vacuum",
                    "properties": [
                        {
                            "iid": 1,
                            "type": "urn:miot-spec-v2:property:status:00000001:fake:1",
                            "description": "Status",
                            "format": "uint8",
                            "access": ["read", "notify"],
                            "value-list": [
                                {"value": 1, "description": "Sweeping"},
                                {"value": 2, "description": "Idle"},
                            ],
                        },
                        {
                            "iid": 2,
                            "type": "urn:miot-spec-v2:property:room-information:00000002:fake:1",
                            "description": "Rooms",
                            "format": "string",
                            "access": ["read"],
                        },
                        {
                            "iid": 3,
                            "type": "urn:miot-spec-v2:property:room-ids:00000003:fake:1",
                            "description": "Room IDs",
                            "format": "string",
                            "access": [],
                        },
                    ],
                    "actions": [
                        {
                            "iid": 1,
                            "type": "urn:miot-spec-v2:action:start-sweep:00000001:fake:1",
                            "description": "Start",
                            "in": [],
                            "out": [],
                        },
                        {
                            "iid": 2,
                            "type": "urn:miot-spec-v2:action:start-vacuum-room-sweep:00000002:fake:1",
                            "description": "Clean rooms",
                            "in": [3],
                            "out": [],
                        },
                    ],
                    "events": [],
                },
                {
                    "iid": 3,
                    "type": "urn:miot-spec-v2:service:vacuum-map:00000003:fake:1",
                    "description": "Vacuum map",
                    "properties": [
                        {
                            "iid": 1,
                            "type": "urn:miot-spec-v2:property:current-map-id:00000001:fake:1",
                            "description": "Current map",
                            "format": "string",
                            "access": ["read"],
                        }
                    ],
                    "actions": [],
                    "events": [],
                },
            ],
        }
    )


def test_room_payload_normalization_and_map_identity() -> None:
    assert normalize_rooms(
        {"room_attrs": [{"id": 2, "room_name": "Kitchen"}, {"id": "3", "name": "Hall"}]}
    ) == [("2", "Kitchen"), ("3", "Hall")]
    assert normalize_rooms({"fields": [0, 0, 0, '[{"room_id": 7, "name": "Study"}]']}) == [
        ("7", "Study")
    ]
    assert normalize_rooms({"rooms": []}) == []
    assert normalize_rooms({"rooms": "bad"}) is None
    assert map_identity({"mapId": "floor-b"}) == "floor-b"
    assert map_prefix("floor-b") == 'map:"floor-b":'
    assert template_attr_refs('{{ attrs["vacuum_map.current_map_id"] }}') == (
        "vacuum_map.current_map_id",
    )
    assert template_attr_refs("{{ attrs[dynamic_name] }}") is None


def test_plain_json_map_decode_and_bounded_png_render() -> None:
    plain = {"mapId": "1", "fields": [0, 0, 0, "[]"]}
    assert _decode_map(json.dumps(plain).encode()) == plain

    grid = bytes([0, 1, 2, 3])
    map_data = {
        "width": 2,
        "height": 2,
        "map_data": base64.b64encode(zlib.compress(grid)).decode(),
        "map_room_info": [{"grid_id": 2, "color": 1}],
        "origin_x": 0,
        "origin_y": 0,
        "resolution": 1,
        "position": {"x": 1, "y": 1},
        "have_pile": True,
        "pile_x": 0,
        "pile_y": 0,
    }
    png = render_map_png(map_data, scale=1)
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    assert png[12:16] == b"IHDR"
    assert int.from_bytes(png[16:20], "big") == 2
    assert int.from_bytes(png[20:24], "big") == 2
    assert png.endswith(b"\x00\x00\x00\x00IEND\xaeB`\x82")
    png2 = render_map_png(map_data, scale=2)
    assert int.from_bytes(png2[16:20], "big") == 4
    assert int.from_bytes(png2[20:24], "big") == 4
    with pytest.raises(VacuumMapRenderError):
        render_map_png({**map_data, "width": 5000})


async def test_clean_area_rejects_stale_floor_segment_ids() -> None:
    spec = _room_spec()
    customizes = Customizes(
        models={
            "fake.vacuum.rooms": {
                "vacuum_room_property": "room_information",
                "vacuum_room_clean_action": "start_vacuum_room_sweep",
            }
        }
    )
    desc = next(
        entity
        for entity in build_entities_for_model(spec, "fake.vacuum.rooms", customizes=customizes)
        if entity.primary and entity.platform is Platform.VACUUM
    )
    info = DeviceInfo(did="vacuum-1", model="fake.vacuum.rooms", name="Vacuum")
    state = {
        (2, 2): json.dumps({"rooms": [{"id": 1, "name": "Kitchen"}]}),
        (3, 1): "floor-a",
    }

    async def get_props(keys):
        return [PropValue(key, state[(key.siid, key.piid)]) for key in keys]

    actions = AsyncMock(return_value={"code": 0, "out": []})
    hub = SimpleNamespace(
        spec_for=lambda _did: spec,
        device=lambda _did: info,
        get_props=get_props,
    )
    rt = SimpleNamespace(
        hub=hub,
        option=lambda _key, default=None: default,
        value=lambda _did, _siid, _piid: None,
        value_list=lambda _did, siid, piid: [
            (item.value, item.description) for item in spec.prop(siid, piid).value_list
        ],
        available=lambda _did: True,
        device_info=lambda _info: {},
        async_action=actions,
    )
    vacuum = UniHomeVacuum(rt, info, desc)

    segments = await vacuum.async_get_segments()
    assert [(segment.id, segment.name, segment.group) for segment in segments] == [
        ('map:"floor-a":1', "Kitchen", "floor-a")
    ]
    await vacuum.async_clean_segments([segments[0].id])
    assert actions.await_args.args[-1] == ("1",)

    state[(3, 1)] = "floor-b"
    with pytest.raises(Exception, match="Cannot verify rooms"):
        await vacuum.async_clean_segments([segments[0].id])
    assert actions.await_count == 1
