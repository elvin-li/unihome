"""End-to-end and unit regression tests for Linptech ES2/ES3 MiBeacon presence sensors."""
from __future__ import annotations

import importlib.util
import json
import struct
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from unihome.ble.ad import Advertisement
from unihome.ble.adapter import (
    BLE_VIRTUAL_ORIGIN,
    BleAdapter,
    BleKeyInfo,
    BleSettings,
    CachedKeyProvider,
)
from unihome.ble.catalog import decode_convs, decode_for_model, resolve_ble_convs
from unihome.ble.mibeacon import build_frame
from unihome.ble.objects import PROPS, decode_object
from unihome.ble.sources import hub_node_id
from unihome.core import bus as topics
from unihome.core.bus import EventBus
from unihome.core.hub import Hub
from unihome.core.spec import DeviceSpec, parse_spec
from unihome.core.types import DeviceInfo, PropKey, PropValue, TransportKind
from unihome.transports.esphome_mesh.pool import EspHomeProxyPool
from unihome.transports.esphome_mesh.state import MeshStateStore
from unihome.transports.xiaomihub import XhubConfig
from unihome.transports.xiaomihub.link import LinkConfig, LinkedXiaomiHubTransport

LINP_ES2_URN = "urn:miot-spec-v2:device:occupancy-sensor:0000A0BF:linp-es2:1"
LINP_DID = "blt.3.1lg4jov9gkc00"
LINP_MAC = "A4:C1:38:A2:94:AB"
LINP_PDID = 0x50FB
LINP_KEY = bytes.fromhex("8a86ce898103d720a9366061274e3e07")


def _linp_es2_spec() -> DeviceSpec:
    return parse_spec(
        {
            "type": LINP_ES2_URN,
            "description": "Occupancy Sensor",
            "services": [
                {
                    "iid": 2,
                    "type": "urn:miot-spec-v2:service:occupancy-sensor:000078C0:linp-es2:1",
                    "description": "Occupancy Sensor",
                    "properties": [
                        {
                            "iid": 1078,
                            "type": "urn:miot-spec-v2:property:occupancy-status:00000166:linp-es2:1",
                            "description": "Occupancy Status",
                            "format": "uint8",
                            "access": ["notify", "read"],
                            "value-list": [
                                {"value": 0, "description": "No One"},
                                *[{"value": i, "description": "Has One"} for i in range(1, 256)],
                            ],
                        },
                        {
                            "iid": 1079,
                            "type": "urn:miot-spec-v2:property:no-one-duration:00000167:linp-es2:1",
                            "description": "No One Duration",
                            "format": "uint8",
                            "access": ["notify", "read"],
                            "unit": "minutes",
                            "value-range": [0, 255, 1],
                        },
                        {
                            "iid": 1080,
                            "type": "urn:miot-spec-v2:property:has-someone-duration:00000168:linp-es2:1",
                            "description": "Has Someone Duration",
                            "format": "uint8",
                            "access": ["notify", "read"],
                            "unit": "minutes",
                            "value-range": [0, 255, 1],
                        },
                        {
                            "iid": 1005,
                            "type": "urn:miot-spec-v2:property:illumination:0000004E:linp-es2:1",
                            "description": "Illumination",
                            "format": "float",
                            "access": ["notify", "read"],
                            "unit": "lux",
                            "value-range": [0, 10000, 1],
                        },
                    ],
                },
                {
                    "iid": 3,
                    "type": "urn:miot-spec-v2:service:indicator-light:00007803:linp-es2:1",
                    "description": "Indicator Light",
                    "properties": [
                        {
                            "iid": 1,
                            "type": "urn:miot-spec-v2:property:on:00000006:linp-es2:1",
                            "description": "Switch Status",
                            "format": "bool",
                            "access": [],
                        }
                    ],
                },
                {
                    "iid": 4,
                    "type": "urn:miot-spec-v2:service:battery:00007805:linp-es2:1",
                    "description": "Battery",
                    "properties": [
                        {
                            "iid": 1003,
                            "type": "urn:miot-spec-v2:property:battery-level:00000014:linp-es2:1",
                            "description": "Battery Level",
                            "format": "uint8",
                            "access": ["notify", "read"],
                            "unit": "percentage",
                            "value-range": [0, 100, 1],
                        }
                    ],
                },
                {
                    "iid": 5,
                    "type": "urn:miot-spec-v2:service:customized-service-for-ble:000078B4:linp-es2:1",
                    "description": "Customized Service For Ble",
                    "properties": [
                        {
                            "iid": 1018,
                            "type": "urn:miot-spec-v2:property:customized-property-1:0000012B:linp-es2:1",
                            "description": "Customized Property-1",
                            "format": "uint8",
                            "access": ["notify", "read"],
                            "value-range": [0, 255, 1],
                        }
                    ],
                },
            ],
        }
    )


class _DummyRouter:
    async def get_props(self, keys):
        return []

    async def set_props(self, values):
        return []

    async def call_action(self, call):
        return {"code": 0, "out": []}


def _enc_linp(cnt: int, eid: int, data: bytes) -> bytes:
    obj = struct.pack("<HB", eid, len(data)) + data
    return build_frame(
        version=5,
        product_id=LINP_PDID,
        frame_cnt=cnt & 0xFF,
        ext_cnt=(cnt >> 8) & 0xFFFFFF,
        mac=LINP_MAC,
        objects=obj,
        bindkey=LINP_KEY,
        registered=True,
    )


def _setup_linp_hub(
    *,
    source: TransportKind = TransportKind.CENTRAL_MIPS,
    pre_resolve_spec: bool = True,
) -> tuple[EventBus, Hub, BleAdapter, CachedKeyProvider]:
    bus = EventBus()
    hub = Hub(bus, _DummyRouter())
    hub.start()
    prov = CachedKeyProvider(
        [
            BleKeyInfo(
                mac=LINP_MAC,
                bindkey=LINP_KEY,
                did=LINP_DID,
                model="linp.sensor_occupy.es2",
                name="主卧人体存在传感器",
            )
        ]
    )
    adp = BleAdapter(bus, prov, BleSettings(catalog=True))
    hub.merge_devices(
        source,
        [
            DeviceInfo(
                did=LINP_DID,
                model="linp.sensor_occupy.es2",
                name="主卧人体存在传感器",
                mac=LINP_MAC,
                urn=LINP_ES2_URN,
                protocol="ble",
            )
        ],
    )
    if pre_resolve_spec:
        hub.set_spec(LINP_DID, _linp_es2_spec())
    return bus, hub, adp, prov


def _ensure_ha_stubs() -> None:
    if importlib.util.find_spec("homeassistant") is None:
        ha_stubs = str(Path(__file__).resolve().parents[1] / "ha" / "stubs")
        if ha_stubs not in sys.path:
            sys.path.insert(0, ha_stubs)


def test_esphome_proxy_pool_linp_e2e_and_binary_sensor():
    _ensure_ha_stubs()
    from custom_components.unihome.binary_sensor import UniHomeBinarySensor
    from unihome.core.entities import build_entities

    bus, hub, adp, _ = _setup_linp_hub()
    pool = EspHomeProxyPool(adp, MeshStateStore())
    spec = hub.spec_for(LINP_DID)
    assert spec is not None

    # Build UniHomeBinarySensor wired to real Hub state
    occ_desc = next(d for d in build_entities(spec, "linp.sensor_occupy.es2") if d.key == "binary_sensor_2_1078")
    rt = SimpleNamespace(
        hub=hub,
        value=lambda did, s, p: hub.cached_value(did, s, p),
        value_list=lambda did, s, p: [],
        available=lambda did: True,
        display=lambda uid, plat: {},
        device_info=lambda info: {"identifiers": {("unihome", info.did)}},
        subscribe=lambda did, cb: lambda: None,
    )
    ent = UniHomeBinarySensor(rt, hub.device(LINP_DID), occ_desc)

    assert ent.is_on is None

    # 1. Occupied zone bitmask 0x08 -> occupancy=True, 2.1078=8
    assert pool.ingest_advertisement(
        Advertisement(mac=LINP_MAC, rssi=-52, service_data={0xFE95: _enc_linp(10, 0x484E, b"\x08")}),
        proxy_key="study-printer",
    ) >= 2
    assert hub.cached_value(LINP_DID, 2, 1078) == 8
    assert ent.is_on is True

    # 2. Close-range occupancy mask 0x03 -> 5.1018=3
    assert pool.ingest_advertisement(
        Advertisement(mac=LINP_MAC, rssi=-51, service_data={0xFE95: _enc_linp(11, 0x5412, b"\x03")}),
        proxy_key="study-printer",
    ) >= 2
    assert hub.cached_value(LINP_DID, 5, 1018) == 3

    # 3. Has someone duration (2 min), lux (12.5 lx), battery (98%)
    pool.ingest_advertisement(
        Advertisement(mac=LINP_MAC, rssi=-50, service_data={0xFE95: _enc_linp(12, 0x4850, b"\x02")}),
        proxy_key="study-printer",
    )
    pool.ingest_advertisement(
        Advertisement(mac=LINP_MAC, rssi=-50, service_data={0xFE95: _enc_linp(13, 0x4805, struct.pack("<f", 12.5))}),
        proxy_key="study-printer",
    )
    pool.ingest_advertisement(
        Advertisement(mac=LINP_MAC, rssi=-50, service_data={0xFE95: _enc_linp(14, 0x5003, b"\x62")}),
        proxy_key="study-printer",
    )
    assert hub.cached_value(LINP_DID, 2, 1080) == 2
    assert hub.cached_value(LINP_DID, 2, 1005) == 12.5
    assert hub.cached_value(LINP_DID, 4, 1003) == 98

    # 4. Vacant: 0x484E=0x00, 0x5412=0x00, 0x484F=5 min -> is_on False
    pool.ingest_advertisement(
        Advertisement(mac=LINP_MAC, rssi=-52, service_data={0xFE95: _enc_linp(15, 0x484E, b"\x00")}),
        proxy_key="study-printer",
    )
    pool.ingest_advertisement(
        Advertisement(mac=LINP_MAC, rssi=-52, service_data={0xFE95: _enc_linp(16, 0x5412, b"\x00")}),
        proxy_key="study-printer",
    )
    pool.ingest_advertisement(
        Advertisement(mac=LINP_MAC, rssi=-52, service_data={0xFE95: _enc_linp(17, 0x484F, b"\x05")}),
        proxy_key="study-printer",
    )
    assert hub.cached_value(LINP_DID, 2, 1078) == 0
    assert hub.cached_value(LINP_DID, 5, 1018) == 0
    assert hub.cached_value(LINP_DID, 2, 1079) == 5
    assert ent.is_on is False
    hub.stop()


def test_multiproxy_race_esphome_first_then_router_ble():
    bus, hub, adp, _ = _setup_linp_hub(pre_resolve_spec=False)
    pool = EspHomeProxyPool(adp, MeshStateStore())
    frame = _enc_linp(100, 0x484E, b"\x04")

    # ESPHome proxy arrives first, before spec resolves
    assert pool.ingest_advertisement(
        Advertisement(mac=LINP_MAC, rssi=-55, service_data={0xFE95: frame}),
        proxy_key="study-printer",
    ) >= 2
    # Same frame arrives shortly after via RouterSshProxy (source=None -> TransportKind.BLE) and is deduped
    assert adp.ingest_advertisement(
        Advertisement(mac=LINP_MAC, rssi=-48, service_data={0xFE95: frame}),
        source_node="rp03",
    ) == 0

    # Spec resolves later -> _replay_virtual_props still restores exact zone mask (4), not collapsed 1
    hub.set_spec(LINP_DID, _linp_es2_spec())
    assert hub.cached_value(LINP_DID, 2, 1078) == 4
    hub.stop()


def test_xiaomihub_state_and_datagram_bridge_to_hub():
    bus, hub, adp, _ = _setup_linp_hub()
    seen: list[PropValue] = []
    bus.subscribe(topics.PROP, seen.append)

    adp.ingest_mibeacon(_enc_linp(1, 0x484E, b"\x00"))
    seen.clear()

    node = hub_node_id(LINP_DID)
    doc = {"eid_484e": "0c"}
    assert adp.ingest_xiaomihub_state(f"xiaomihub/{node}/state", json.dumps(doc)) >= 2
    virt_props = [pv for pv in seen if pv.origin == BLE_VIRTUAL_ORIGIN]
    assert virt_props and all(pv.source is TransportKind.XIAOMIHUB for pv in virt_props)
    assert hub.cached_value(LINP_DID, 2, 1078) == 12

    seen.clear()
    dg = json.dumps({"m": LINP_MAC, "p": LINP_PDID, "r": -58, "d": _enc_linp(2, 0x484E, b"\x00").hex()})
    assert adp.ingest_xiaomihub_datagram(dg) >= 2
    assert hub.cached_value(LINP_DID, 2, 1078) == 0
    hub.stop()


@pytest.mark.asyncio
async def test_linked_xiaomihub_raw_siid0_eids_snapshot_and_push():
    bus = EventBus()
    hub = Hub(bus, _DummyRouter())
    hub.start()
    hub.set_spec(LINP_DID, _linp_es2_spec())

    tr = LinkedXiaomiHubTransport(bus, XhubConfig(), LinkConfig(enabled=True))
    snap = {
        "bridge_online": True,
        "devices": [
            [
                7,
                LINP_DID,
                "linp.sensor_occupy.es2",
                "主卧人体存在传感器",
                "ble",
                True,
                {"pdid": LINP_PDID, "room": "主卧", "writable": False},
            ]
        ],
        "props": [
            [7, 0, 18510, "08"],         # 0x484E mask=8 -> 2.1078=8
            [7, 0, 21522, "02"],         # 0x5412 mask=2 -> 5.1018=2
            [7, 0, 18437, "00000040"],   # 0x4805 f32=2.0 -> 2.1005=2.0
            [7, 0, 20483, "64"],         # 0x5003 bat=100 -> 4.1003=100
        ],
    }
    tr._apply_snapshot(snap)
    hub.merge_devices(TransportKind.XIAOMIHUB, list(tr._devs.values()), origin=tr)
    tr._activate_link()

    assert hub.cached_value(LINP_DID, 2, 1078) == 8
    assert hub.cached_value(LINP_DID, 5, 1018) == 2
    assert hub.cached_value(LINP_DID, 2, 1005) == 2.0
    assert hub.cached_value(LINP_DID, 4, 1003) == 100

    # Live pushes: 0x484E=00 and 0x484F=03 (3 minutes) + 0x5412=00
    tr._dispatch_push(
        18,  # C.PROPS
        [
            [7, 0, 18510, "00"],
            [7, 0, 21522, "00"],
            [7, 0, 18511, "03"],
        ],
        time.monotonic() + 1.0,
    )
    assert hub.cached_value(LINP_DID, 2, 1078) == 0
    assert hub.cached_value(LINP_DID, 5, 1018) == 0
    assert hub.cached_value(LINP_DID, 2, 1079) == 3

    # Self-heal if 0x484E missed while occupied and 0x484F > 0 arrives
    tr._dispatch_push(18, [[7, 0, 18510, "04"]], time.monotonic() + 2.0)
    assert hub.cached_value(LINP_DID, 2, 1078) == 4
    tr._dispatch_push(18, [[7, 0, 18511, "01"]], time.monotonic() + 3.0)
    assert hub.cached_value(LINP_DID, 2, 1078) == 0
    assert hub.cached_value(LINP_DID, 2, 1079) == 1

    await tr.stop()
    hub.stop()


def test_negative_guards_real_mesh_and_non_occupancy_customized_prop():
    bus = EventBus()
    hub = Hub(bus, _DummyRouter())
    hub.start()

    # Non-occupancy device that happens to expose customized-property-1
    other_spec = parse_spec(
        {
            "type": "urn:miot-spec-v2:device:switch:0000A003:fake-sw:1",
            "description": "Switch",
            "services": [
                {
                    "iid": 2,
                    "type": "urn:miot-spec-v2:service:switch:0000780C:fake-sw:1",
                    "properties": [
                        {
                            "iid": 1,
                            "type": "urn:miot-spec-v2:property:on:00000006:fake-sw:1",
                            "format": "bool",
                            "access": ["read", "write", "notify"],
                        }
                    ],
                },
                {
                    "iid": 5,
                    "type": "urn:miot-spec-v2:service:customized-service-for-ble:000078B4:fake-sw:1",
                    "properties": [
                        {
                            "iid": 1018,
                            "type": "urn:miot-spec-v2:property:customized-property-1:0000012B:fake-sw:1",
                            "format": "uint8",
                            "access": ["notify", "read"],
                            "value-range": [0, 255, 1],
                        }
                    ],
                },
            ],
        }
    )
    mesh_did = "mesh_1001"
    hub.merge_devices(
        TransportKind.ESPHOME_MESH,
        [DeviceInfo(did=mesh_did, model="fake.switch.s1", name="SW", mac="AA:BB:CC:DD:EE:01", protocol="mesh")],
    )
    hub.set_spec(mesh_did, other_spec)

    # Real SIG Mesh status on (4, 2) with origin=None must NOT be treated as virtual BLE motion
    bus.publish(topics.PROP, PropValue(PropKey(mesh_did, 4, 2), True, source=TransportKind.ESPHOME_MESH))
    assert hub.cached_value(mesh_did, 4, 2) is True

    # Virtual 0x5412 close-range occupancy must NOT bridge onto non-occupancy device's 5.1018
    assert hub._virtual_target(other_spec, 10) is None
    assert hub._virtual_target(other_spec, 14) is None
    hub.stop()


def test_ble_adapter_stale_key_cache_recovery():
    bus = EventBus()
    hub = Hub(bus, _DummyRouter())
    hub.start()
    hub.merge_devices(
        TransportKind.CENTRAL_MIPS,
        [DeviceInfo(did=LINP_DID, model="linp.sensor_occupy.es2", name="ES3", mac=LINP_MAC, protocol="ble")],
    )
    hub.set_spec(LINP_DID, _linp_es2_spec())

    # 1. Start with NO bindkey -> device cached in _devs with key=None via plain frame or initial lookup
    prov = CachedKeyProvider([BleKeyInfo(mac=LINP_MAC, bindkey=None, did=LINP_DID, model="linp.sensor_occupy.es2")])
    adp = BleAdapter(bus, prov)
    enc1 = _enc_linp(50, 0x484E, b"\x02")
    assert adp.ingest_mibeacon(enc1) == 0
    assert LINP_MAC in adp._devs and adp._devs[LINP_MAC].key is None

    # 2. Key sync fills bindkey later -> next frame recovers WITHOUT calling forget_cache()
    prov.replace([BleKeyInfo(mac=LINP_MAC, bindkey=LINP_KEY, did=LINP_DID, model="linp.sensor_occupy.es2")])
    assert adp.ingest_mibeacon(_enc_linp(51, 0x484E, b"\x04")) >= 2
    assert hub.cached_value(LINP_DID, 2, 1078) == 4

    # 3. Simulate wrong/rotated key cached -> decrypt fails, then key provider updates -> retries and recovers
    old_key = bytes(b ^ 0xFF for b in LINP_KEY)
    prov.replace([BleKeyInfo(mac=LINP_MAC, bindkey=old_key, did=LINP_DID, model="linp.sensor_occupy.es2")])
    adp._devs.clear()
    assert adp.ingest_mibeacon(_enc_linp(52, 0x484E, b"\x01")) == 0
    prov.replace([BleKeyInfo(mac=LINP_MAC, bindkey=LINP_KEY, did=LINP_DID, model="linp.sensor_occupy.es2")])
    assert adp.ingest_mibeacon(_enc_linp(53, 0x484E, b"\x08")) >= 2
    assert hub.cached_value(LINP_DID, 2, 1078) == 8
    hub.stop()


def test_unit_conversion_and_eid_coverage():
    # 0x101B clears occupancy
    assert {r.key: r.value for r in decode_object(0x101B, b"\x00")} == {"motion": False}

    # 0x4851 / 0x4852 (xiaomi.sensor_occupy.03) catalog & generic decode
    cat_18513 = {r.key: r.value for r in decode_convs(resolve_ble_convs("xiaomi.sensor_occupy.03", 18051, 18513), b"\x04")}
    cat_18514 = {r.key: r.value for r in decode_convs(resolve_ble_convs("xiaomi.sensor_occupy.03", 18051, 18514), b"\x06")}
    assert cat_18513 == {"has_someone_minutes": 4, "motion": True}
    assert cat_18514 == {"no_one_minutes": 6, "motion": False}
    assert decode_for_model("linp.sensor_occupy.es2", 0x484E, b"\x04") is None

    # 0x4818 no_motion_seconds (120s) -> minutes (2) when spec prop unit is minutes
    bus, hub, _, _ = _setup_linp_hub()
    bus.publish(
        topics.PROP,
        PropValue(
            PropKey(LINP_DID, *PROPS["no_motion_seconds"]),
            120,
            source=TransportKind.BLE,
            origin=BLE_VIRTUAL_ORIGIN,
        ),
    )
    assert hub.cached_value(LINP_DID, 2, 1079) == 2
    hub.stop()


@pytest.mark.asyncio
async def test_entity_manager_deduplicates_linp_catalog_overlays():
    _ensure_ha_stubs()
    from custom_components.unihome.entity import EntityManager

    bus = EventBus()
    hub = Hub(bus, _DummyRouter())
    hub.start()
    hub.merge_devices(
        TransportKind.CENTRAL_MIPS,
        [DeviceInfo(did=LINP_DID, model="linp.sensor_occupy.es2", name="ES3", mac=LINP_MAC, urn=LINP_ES2_URN, protocol="ble")],
    )
    hub.set_spec(LINP_DID, _linp_es2_spec())

    rt = SimpleNamespace(
        hass=None,
        hub=hub,
        language="zh-Hans",
        option=lambda k, default=None: True if k == "hide_non_standard" else default,
        localize=lambda did, descs: _async_identity(descs),
        apply_display=lambda did, descs: descs,
        has_gateway_root=lambda did: False,
    )
    mgr = EntityManager(rt)
    descs = await mgr._descriptions(LINP_DID)
    keys = {d.key for d in descs}

    assert "binary_sensor_2_1078" in keys
    assert "sensor_5_1018" in keys
    assert "sensor_2_1079" in keys
    assert "sensor_2_1080" in keys
    assert "sensor_2_1005" in keys
    assert "sensor_4_1003" in keys
    # Must NOT add duplicate BLE catalog keys or write/read-disabled GATT-only LED entity
    assert "customized_property" not in keys
    assert "has_someone_duration" not in keys
    assert "no_one_duration" not in keys
    assert "led" not in keys
    hub.stop()


async def _async_identity(val: Any) -> Any:
    return val





def test_linp_ks2bb_zero_len_button_events_issue_140() -> None:
    """Issue #140: linp.sensor_ht.ks2bb zero-length 0x560C/0x560D/0x560E BLE button events bridge to siid=5 & HA event."""
    _ensure_ha_stubs()
    from custom_components.unihome.event import resolve_event_type
    from unihome.core.entities import Platform, build_entities

    mac = "A4:C1:38:AA:BB:14"
    did = "blt.3.1ks2bb140"
    urn = "urn:miot-spec-v2:device:temperature-humidity-sensor:0000A00A:linp-ks2bb:1"
    bindkey = bytes.fromhex("00112233445566778899aabbccddeeff")
    bus = EventBus()
    hub = Hub(bus, _DummyRouter())
    hub.start()
    spec = parse_spec(
        {
            "type": urn,
            "description": "Temperature and Humidity Sensor",
            "services": [
                {
                    "iid": 2,
                    "type": "urn:miot-spec-v2:service:temperature-humidity-sensor:00007814:linp-ks2bb:1",
                    "description": "Temperature Humidity Sensor",
                    "properties": [
                        {
                            "iid": 1,
                            "type": "urn:miot-spec-v2:property:temperature:00000020:linp-ks2bb:1",
                            "description": "Temperature",
                            "format": "float",
                            "access": ["notify", "read"],
                        }
                    ],
                },
                {
                    "iid": 5,
                    "type": "urn:miot-spec-v2:service:switch-sensor-for-ble:000078B0:linp-ks2bb:1",
                    "description": "Switch Sensor For BLE",
                    "events": [
                        {"iid": 1012, "type": "urn:miot-spec-v2:event:click:00005007:linp-ks2bb:1", "description": "Click", "arguments": []},
                        {"iid": 1013, "type": "urn:miot-spec-v2:event:double-click:00005008:linp-ks2bb:1", "description": "Double Click", "arguments": []},
                        {"iid": 1014, "type": "urn:miot-spec-v2:event:long-press:00005009:linp-ks2bb:1", "description": "Long Press", "arguments": []},
                    ],
                },
            ],
        }
    )
    prov = CachedKeyProvider(
        [BleKeyInfo(mac=mac, bindkey=bindkey, did=did, model="linp.sensor_ht.ks2bb", name="领普温湿度计2")]
    )
    hub.merge_devices(
        TransportKind.CENTRAL_MIPS,
        [DeviceInfo(did=did, model="linp.sensor_ht.ks2bb", name="领普温湿度计2", mac=mac, urn=urn, protocol="ble")],
    )
    hub.set_spec(did, spec)
    ev_descs = [d for d in build_entities(spec) if d.platform is Platform.EVENT]
    assert ev_descs

    bridged_events: list[Any] = []
    bus.subscribe(topics.EVENT, lambda ev: bridged_events.append(ev) if ev.siid == 5 else None)

    for use_fast in (True, False):
        adp = BleAdapter(bus, prov, BleSettings(catalog=True, publish_rssi=False))
        if not use_fast:
            adp._fast_ingest_fn = None
        base_cnt = 10 if use_fast else 30
        for offset, (eid_bytes, expected_eiid, expected_type) in enumerate(
            (
                (b"\x0c\x56\x00", 1012, "click"),
                (b"\x0d\x56\x00", 1013, "double-click"),
                (b"\x0e\x56\x00", 1014, "long-press"),
            )
        ):
            raw = build_frame(
                version=5,
                product_id=21003,
                frame_cnt=base_cnt + offset,
                ext_cnt=0,
                mac=mac,
                objects=eid_bytes,
                bindkey=bindkey,
                registered=True,
            )
            bridged_events.clear()
            assert adp.ingest_mibeacon(raw, rssi=-58) >= 1
            assert len(bridged_events) == 1
            bev = bridged_events[0]
            assert (bev.siid, bev.eiid) == (5, expected_eiid)
            matched_types = [resolve_event_type(d, bev) for d in ev_descs]
            assert expected_type in matched_types
    hub.stop()
