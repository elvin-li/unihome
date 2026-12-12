"""Tests for automatic nearest-room assignment on newly added BLE and BLE Mesh devices."""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any

from homeassistant.helpers import area_registry as ar, device_registry as dr

from custom_components.unihome.const import DEFAULT_OPTIONS, LIVE_KEYS
from custom_components.unihome.core.cloud import CloudAccountManager, snapshot_to_dict
from custom_components.unihome.core.proximity_room import (
    canonicalize_xiaomi_room,
    resolve_nearest_ble_mesh_room,
)
from unihome.ble.adapter import Advertisement, BleAdapter, BleKeyInfo, KeyProvider, ProxyObs
from unihome.core.bus import EventBus
from unihome.core.types import DeviceInfo
from unihome.transports.cloud.account import AccountSnapshot, Home, Room


class _MapKeyProvider(KeyProvider):
    def __init__(self, entries: dict[str, Any]) -> None:
        self._entries = entries

    def lookup(self, mac: str):
        return self._entries.get(mac.upper())


class _MemStore:
    def __init__(self, data=None) -> None:
        self.data = data

    async def async_load(self):
        return self.data

    async def async_save(self, data) -> None:
        self.data = dict(data)


def test_ble_adapter_best_proxy_and_obs_by_did_or_mac():
    mac = "AA:BB:CC:DD:EE:01"
    did = "blt.3.new01"
    adp = BleAdapter(EventBus(), _MapKeyProvider({mac: BleKeyInfo(mac=mac, did=did, model="miaomiaoce.sensor_ht.t2")}))
    now = time.monotonic()
    adp.ingest_advertisement(
        Advertisement(mac=mac, rssi=-81, service_data={0xFE95: bytes.fromhex("50205b050101eeddccbbaa041002d700")}, source_node="proxy_hall", rx_mono=now)
    )
    adp.ingest_advertisement(
        Advertisement(mac=mac, rssi=-52, service_data={0xFE95: bytes.fromhex("50205b050101eeddccbbaa041002d700")}, source_node="proxy_bed", rx_mono=now)
    )
    assert adp.best_proxy(mac)[0] == "proxy_bed"  # type: ignore[index]
    assert adp.best_proxy(did)[0] == "proxy_bed"  # type: ignore[index]
    assert set(adp.proxy_observations(did)) == {"proxy_hall", "proxy_bed"}


def test_cloud_account_room_overrides_and_known_rooms():
    snap = AccountSnapshot(
        region="cn",
        auth_style="oauth",
        user_id="u1",
        devices=[DeviceInfo(did="blt.3.a", model="m1", name="Sensor")],
        homes=[Home(id="h1", name="我的家", rooms=[Room(id="r1", name="主卧室", home_id="h1", dids=[])])],
    )
    d = snapshot_to_dict(snap)
    assert d["homes"] == [{"id": "h1", "name": "我的家", "rooms": [{"id": "r1", "name": "主卧室"}]}]

    store = _MemStore()
    mgr = CloudAccountManager(None, store_factory=lambda _k: store)
    mgr.data = dict(d)
    assert mgr.known_rooms() == [("主卧室", "我的家")]
    assert canonicalize_xiaomi_room("主卧", mgr) == ("主卧室", "我的家")

    asyncio.run(mgr.async_record_device_room("blt.3.a", "主卧室", "我的家"))
    assert mgr.data["room_overrides"]["blt.3.a"] == {"room": "主卧室", "home": "我的家"}
    assert mgr.data["devices"][0]["room"] == "主卧室"

    # Explicit non-empty cloud room wins and clears local override; empty cloud keeps local override.
    merged_empty = {"user_id": "u1", "devices": [{"did": "blt.3.a", "room": ""}]}
    mgr._merge_same_user(merged_empty, mgr.data)
    assert merged_empty["devices"][0]["room"] == "主卧室"

    merged_explicit = {"user_id": "u1", "devices": [{"did": "blt.3.a", "room": "书房"}]}
    mgr._merge_same_user(merged_explicit, mgr.data)
    assert merged_explicit["devices"][0]["room"] == "书房"
    assert "blt.3.a" not in merged_explicit.get("room_overrides", {})


def test_resolve_nearest_ble_mesh_room_across_proxy_nearby_and_gateway():
    assert DEFAULT_OPTIONS["auto_assign_ble_mesh_room"] is True
    assert "auto_assign_ble_mesh_room" in LIVE_KEYS

    hass = SimpleNamespace(data={})
    areg = ar.async_get(hass)
    dreg = dr.async_get(hass)
    area_bed = areg.async_get_or_create("主卧室")
    area_liv = areg.async_get_or_create("客厅")
    area_study = areg.async_get_or_create("书房")

    # 1. Proxy has its own HA area ("主卧" -> canonicalized to Xiaomi "主卧室").
    area_short = areg.async_get_or_create("主卧")
    dreg.async_get_or_create(
        config_entry_id="e1",
        identifiers={("unihome", "esphome_aabbcc001122")},
        connections={("mac", "aa:bb:cc:00:11:22")},
        name="proxy_master",
        area_id=area_short.id,
    )
    # Give proxy a device area directly (stubs copy kw directly; use async_update_device to ensure area_id set).
    proxy_ha = dreg.async_get_device(identifiers={("unihome", "esphome_aabbcc001122")})
    dreg.async_update_device(proxy_ha.id, area_id=area_short.id)

    now = time.monotonic()
    adp = BleAdapter(EventBus(), _MapKeyProvider({}))
    adp._proxy_obs["AA:BB:CC:00:99:01"] = {
        "proxy_master": ProxyObs(rssi_ewma=-48.0, last_rssi=-48, last_seen=now),
        "proxy_empty": ProxyObs(rssi_ewma=-82.0, last_rssi=-82, last_seen=now),
    }
    # 2. Nearby device sharing "proxy_empty" which has no HA area itself.
    peer_info = DeviceInfo(did="blt.3.peer", model="miaomiaoce.t2", mac="AA:BB:CC:00:88:02", protocol="ble", extra={"room": "客厅"})
    adp._proxy_obs["AA:BB:CC:00:88:02"] = {
        "proxy_empty": ProxyObs(rssi_ewma=-55.0, last_rssi=-55, last_seen=now),
    }
    adp._proxy_obs["AA:BB:CC:00:99:02"] = {
        "proxy_empty": ProxyObs(rssi_ewma=-57.0, last_rssi=-57, last_seen=now),
    }

    acct = CloudAccountManager(None, store_factory=lambda _k: _MemStore())
    acct.data = {
        "homes": [{
            "id": "h1",
            "name": "我的家",
            "rooms": [
                {"id": "r1", "name": "主卧室"},
                {"id": "r2", "name": "客厅"},
                {"id": "r3", "name": "书房"},
            ],
        }],
        "devices": [],
    }
    esphome = SimpleNamespace(
        _nodes={
            "proxy_master": SimpleNamespace(device_info={"mac_address": "AA:BB:CC:00:11:22"}, spec=None),
            "proxy_empty": SimpleNamespace(device_info={"mac_address": "AA:BB:CC:00:33:44"}, spec=None),
        }
    )
    gw_study = DeviceInfo(did="gw_study", model="lumi.gateway.mgl03", protocol="lan", extra={"room": "书房"})
    hub_devs = {peer_info.did: peer_info, gw_study.did: gw_study}
    rt = SimpleNamespace(
        hass=hass,
        account=acct,
        esphome=esphome,
        mesh_pool=SimpleNamespace(adapter=adp, _candidates={}),
        stack=SimpleNamespace(ble=adp, router=SimpleNamespace(transports={})),
        hub=SimpleNamespace(devices=hub_devs, device=lambda d: hub_devs.get(d)),
        _lookup_ha_device=lambda _dr, _did: None,
    )

    new_proxy_dev = DeviceInfo(did="1001", model="lemesh.light.wy0c", mac="AA:BB:CC:00:99:01", protocol="mesh")
    hit1 = resolve_nearest_ble_mesh_room(rt, new_proxy_dev)
    assert hit1 is not None and hit1[:2] == ("主卧室", "我的家")

    new_nearby_dev = DeviceInfo(did="blt.3.new2", model="qingping.cgdk2", mac="AA:BB:CC:00:99:02", protocol="ble")
    hit2 = resolve_nearest_ble_mesh_room(rt, new_nearby_dev)
    assert hit2 is not None and hit2[:2] == ("客厅", "我的家")
    assert "nearby@proxy_empty" in hit2[2]

    # 3. Rooted dual-gateway RSSI wins over stale/weaker gateway.
    gw_tr1 = SimpleNamespace(
        _gateway_did=lambda: "gw_study",
        devices={"1002": SimpleNamespace(extra={"rssi": -46})},
    )
    gw_tr2 = SimpleNamespace(
        _gateway_did=lambda: "gw_other",
        devices={"1002": SimpleNamespace(extra={"rssi": -88})},
    )
    rt.stack.router.transports = {"gateway_root:1": gw_tr1, "gateway_root:2": gw_tr2}
    new_mesh_dev = DeviceInfo(did="1002", model="lemesh.switch.sw1", mac="AA:BB:CC:00:99:03", protocol="mesh")
    hit3 = resolve_nearest_ble_mesh_room(rt, new_mesh_dev)
    assert hit3 is not None and hit3[:2] == ("书房", "我的家")
    assert area_bed and area_liv and area_study


def test_runtime_respects_existing_area_and_disable_toggle():
    from custom_components.unihome.runtime import UniHomeRuntime

    hass = SimpleNamespace(data={})
    areg = ar.async_get(hass)
    dreg = dr.async_get(hass)
    area_keep = areg.async_get_or_create("阳台")
    area_prox = areg.async_get_or_create("书房")
    dreg.async_get_or_create(
        config_entry_id="e1",
        identifiers={("unihome", "esphome_aabbcc005566")},
        connections={("mac", "aa:bb:cc:00:55:66")},
        name="proxy_study",
    )
    p_ent = dreg.async_get_device(identifiers={("unihome", "esphome_aabbcc005566")})
    dreg.async_update_device(p_ent.id, area_id=area_prox.id)

    now = time.monotonic()
    adp = BleAdapter(EventBus(), _MapKeyProvider({}))
    adp._proxy_obs["AA:BB:CC:00:99:10"] = {"proxy_study": ProxyObs(rssi_ewma=-45.0, last_rssi=-45, last_seen=now)}
    adp._proxy_obs["AA:BB:CC:00:99:11"] = {"proxy_study": ProxyObs(rssi_ewma=-45.0, last_rssi=-45, last_seen=now)}

    dev_keep = DeviceInfo(did="blt.3.keep", model="m1", mac="AA:BB:CC:00:99:10", protocol="ble")
    dev_off = DeviceInfo(did="blt.3.off", model="m1", mac="AA:BB:CC:00:99:11", protocol="ble")
    dreg.async_get_or_create(config_entry_id="e1", identifiers={("unihome", "blt.3.keep")}, name="Keep")
    k_ent = dreg.async_get_device(identifiers={("unihome", "blt.3.keep")})
    dreg.async_update_device(k_ent.id, area_id=area_keep.id)
    dreg.async_get_or_create(config_entry_id="e1", identifiers={("unihome", "blt.3.off")}, name="Off")

    opts: dict[str, Any] = {"auto_assign_ble_mesh_room": True}
    rt = SimpleNamespace(
        _stopped=False,
        entry=SimpleNamespace(entry_id="e1", options=opts),
        hass=hass,
        excluded=set(),
        option=lambda k, d=None: opts.get(k, d),
        account=None,
        esphome=SimpleNamespace(_nodes={"proxy_study": SimpleNamespace(device_info={"mac_address": "AA:BB:CC:00:55:66"}, spec=None)}),
        mesh_pool=SimpleNamespace(adapter=adp, _candidates={}),
        stack=SimpleNamespace(ble=adp, router=SimpleNamespace(transports={})),
        hub=SimpleNamespace(devices={dev_keep.did: dev_keep, dev_off.did: dev_off}, device=lambda d: dev_keep if d == dev_keep.did else (dev_off if d == dev_off.did else None)),
        _lookup_ha_device=lambda dr_arg, d: dr_arg.async_get_device(identifiers={("unihome", d)}),
        devices_payload=lambda: {},
        panel_push=lambda *_a: None,
    )
    assert asyncio.run(UniHomeRuntime.async_assign_ble_mesh_room(rt, [dev_keep.did])) == 0
    assert dreg.async_get_device(identifiers={("unihome", "blt.3.keep")}).area_id == area_keep.id

    opts["auto_assign_ble_mesh_room"] = False
    assert asyncio.run(UniHomeRuntime.async_assign_ble_mesh_room(rt, [dev_off.did])) == 0
    assert dreg.async_get_device(identifiers={("unihome", "blt.3.off")}).area_id is None

    opts["auto_assign_ble_mesh_room"] = True
    assert asyncio.run(UniHomeRuntime.async_assign_ble_mesh_room(rt, [dev_off.did])) == 1
    assert dreg.async_get_device(identifiers={("unihome", "blt.3.off")}).area_id == area_prox.id


def test_ble_auto_discover_join_setting_and_end_to_end_hot_join():
    import struct
    from custom_components.unihome.core.settings import SCHEMA, apply_flat, flat_options
    from custom_components.unihome.runtime import UniHomeRuntime
    from unihome.ble.adapter import CachedKeyProvider
    from unihome.ble.mibeacon import build_frame

    assert DEFAULT_OPTIONS["ble_auto_discover_join"] is True
    assert "ble_auto_discover_join" in LIVE_KEYS

    ble_keys = {f["key"]: f["section"] for f in SCHEMA}
    assert ble_keys["ble_auto_discover_join"] == "ble"
    assert ble_keys["auto_assign_ble_mesh_room"] == "ble"

    flat = flat_options({})
    assert flat["ble_auto_discover_join"] is True
    updated = apply_flat({"ble_auto_discover_join": False}, {})
    assert updated["ble_auto_discover_join"] is False

    hass = SimpleNamespace(data={})
    areg = ar.async_get(hass)
    dreg = dr.async_get(hass)
    area_liv = areg.async_get_or_create("客厅")
    dreg.async_get_or_create(
        config_entry_id="e1",
        identifiers={("unihome", "esphome_aabbcc007788")},
        connections={("mac", "aa:bb:cc:00:77:88")},
        name="proxy_living",
    )
    p_ent = dreg.async_get_device(identifiers={("unihome", "esphome_aabbcc007788")})
    dreg.async_update_device(p_ent.id, area_id=area_liv.id)

    prov = CachedKeyProvider()
    adp = BleAdapter(EventBus(), prov)
    new_mac = "AA:BB:CC:00:99:55"
    # Unknown encrypted MiBeacon frame arrives at living-room proxy.
    enc_frame = build_frame(
        version=5,
        product_id=1371,
        frame_cnt=1,
        mac=new_mac,
        bindkey=bytes.fromhex("00112233445566778899aabbccddeeff"),
        ext_cnt=1,
        objects=struct.pack("<HBhH", 0x100D, 4, 254, 482),
    )
    assert adp.ingest_advertisement(Advertisement(mac=new_mac, rssi=-49, service_data={0xFE95: enc_frame}, source_node="proxy_living")) == 0
    cands_before = adp.unknown_candidates()
    assert len(cands_before) == 1
    assert cands_before[0]["mac"] == new_mac
    assert cands_before[0]["best_proxy"] == "proxy_living"

    # Also test unprovisioned mesh beacon tracking (v5 | is_mesh | has_mac -> 0x5090, mesh_info=0x0000).
    unprov = bytes.fromhex("90505b0502669900ccbbaa0000")
    assert adp.ingest_advertisement(Advertisement(mac="AA:BB:CC:00:99:66", rssi=-61, service_data={0xFE95: unprov}, source_node="proxy_living")) == 0
    assert any(c["unprovisioned"] for c in adp.unknown_candidates())

    # Simulate Xiaomi account incremental sync bringing the newly paired sensor & bindkey.
    hub_devs: dict[str, DeviceInfo] = {}
    new_dev = DeviceInfo(did="blt.3.hot1", model="miaomiaoce.sensor_ht.t2", name="客厅温湿度", mac=new_mac, protocol="ble")

    class _FakeAcct:
        api = object()

        @staticmethod
        def devices():
            return [new_dev]

        @staticmethod
        def known_rooms():
            return [("客厅", "我的家")]

        @staticmethod
        def cloud():
            return {}

        @staticmethod
        async def async_refresh_devices_incremental():
            prov.replace([BleKeyInfo(mac=new_mac, bindkey=bytes.fromhex("00112233445566778899aabbccddeeff"), did="blt.3.hot1", model=new_dev.model, name=new_dev.name)])
            return {"ok": True, "added_dids": ["blt.3.hot1"], "updated_keys": 1, "total_devices": 1}

        @staticmethod
        async def async_record_device_room(_did: str, _room: str, _home: str = "") -> None:
            return None

    added_ha: list[str] = []

    def _merge(_src, items):
        for d in items:
            hub_devs[d.did] = d

    async def _fake_add_device(did: str, **_kw) -> int:
        added_ha.append(did)
        dreg.async_get_or_create(config_entry_id="e1", identifiers={("unihome", did)}, name="客厅温湿度")
        return 1

    opts: dict[str, Any] = {"ble_auto_discover_join": True, "auto_assign_ble_mesh_room": True}
    rt = SimpleNamespace(
        _stopped=False,
        entry=SimpleNamespace(entry_id="e1", options=opts),
        hass=hass,
        excluded=set(),
        option=lambda k, d=None: opts.get(k, d),
        account=_FakeAcct(),
        esphome=SimpleNamespace(_nodes={"proxy_living": SimpleNamespace(device_info={"mac_address": "AA:BB:CC:00:77:88"}, spec=None)}),
        mesh_pool=SimpleNamespace(adapter=adp, _candidates={}),
        stack=SimpleNamespace(ble=adp, router=SimpleNamespace(transports={})),
        hub=SimpleNamespace(devices=hub_devs, device=lambda d: hub_devs.get(d), merge_devices=_merge),
        _lookup_ha_device=lambda dr_arg, d: dr_arg.async_get_device(identifiers={("unihome", d)}),
        devices_payload=lambda: {},
        panel_push=lambda *_a: None,
        product_name=lambda m: m,
    )
    rt.apply_ble_discovery_options = lambda: UniHomeRuntime.apply_ble_discovery_options(rt)
    rt.invalidate_ble_cache = lambda: UniHomeRuntime.invalidate_ble_cache(rt)
    rt.ble_discovered_candidates = lambda: UniHomeRuntime.ble_discovered_candidates(rt)
    rt.async_add_device = _fake_add_device
    rt.async_assign_ble_mesh_room = lambda dids=None: UniHomeRuntime.async_assign_ble_mesh_room(rt, dids)
    rt._on_unknown_ble_device = lambda _rec: None

    res = asyncio.run(UniHomeRuntime.async_discover_and_join_ble_mesh(rt, force=True))
    assert res["ok"] is True
    assert res["cloud_synced"] is True
    assert res["joined_dids"] == ["blt.3.hot1"]
    assert res["assigned_rooms"] == 1
    assert added_ha == ["blt.3.hot1"]
    assert dreg.async_get_device(identifiers={("unihome", "blt.3.hot1")}).area_id == area_liv.id
    # Proxy RSSI observation survived forget_cache() and seeds the new device entry once resolved.
    assert adp.best_proxy(new_mac)[0] == "proxy_living"  # type: ignore[index]
    next_frame = build_frame(
        version=5,
        product_id=1371,
        frame_cnt=2,
        mac=new_mac,
        bindkey=bytes.fromhex("00112233445566778899aabbccddeeff"),
        ext_cnt=2,
        objects=struct.pack("<HBhH", 0x100D, 4, 255, 483),
    )
    assert adp.ingest_advertisement(Advertisement(mac=new_mac, rssi=-48, service_data={0xFE95: next_frame}, source_node="proxy_living")) == 2
    assert adp.best_proxy("blt.3.hot1")[0] == "proxy_living"  # type: ignore[index]
    assert all(c["mac"] != new_mac for c in adp.unknown_candidates())


def test_esphome_proxy_reverse_rssi_room_adoption_and_router_isolation() -> None:
    import asyncio
    import time

    from homeassistant.helpers import area_registry as ar, device_registry as dr

    from custom_components.unihome.bridges.esphome import EspHomeHaBridge
    from custom_components.unihome.core.proximity_room import _esphome_proxy_room, resolve_esphome_proxy_room
    from custom_components.unihome.runtime import UniHomeRuntime
    from unihome.ble.adapter import BleAdapter, BleKeyInfo, CachedKeyProvider, ProxyObs
    from unihome.core.bus import EventBus
    from unihome.core.types import DeviceInfo
    from unihome.transports.esphome_mesh.pool import EspHomeProxyPool

    hass = SimpleNamespace(data={})
    areg = ar.async_get(hass)
    dreg = dr.async_get(hass)
    area_liv = areg.async_get_or_create("客厅")
    area_bed = areg.async_get_or_create("次卧")

    # Known roomed BLE/Mesh peers observed by roomless Daikin ESPHome node
    d_liv1 = dreg.async_get_or_create(config_entry_id="e1", identifiers={("unihome", "did_liv1")}, name="客厅灯")
    dreg.async_update_device(d_liv1.id, area_id=area_liv.id)
    d_liv2 = dreg.async_get_or_create(config_entry_id="e1", identifiers={("unihome", "did_liv2")}, name="客厅温湿度")
    dreg.async_update_device(d_liv2.id, area_id=area_liv.id)
    d_bed1 = dreg.async_get_or_create(config_entry_id="e1", identifiers={("unihome", "did_bed1")}, name="次卧开关")
    dreg.async_update_device(d_bed1.id, area_id=area_bed.id)

    # Roomless Daikin node (only MAC connection on UniHome entry; official ESPHome holds bluetooth connection)
    dreg.async_get_or_create(
        config_entry_id="e1",
        identifiers={("unihome", "esphome:A4:C1:38:11:22:33")},
        connections={("mac", "a4:c1:38:11:22:33")},
        name="daikin-bry88ab151k",
    )

    prov = CachedKeyProvider([
        BleKeyInfo(mac="AA:BB:CC:00:00:01", bindkey=b"\x11" * 16, did="did_liv1", model="yeelink.light.a", name="客厅灯"),
        BleKeyInfo(mac="AA:BB:CC:00:00:02", bindkey=b"\x22" * 16, did="did_liv2", model="miaomiaoce.sensor_ht.t2", name="客厅温湿度"),
        BleKeyInfo(mac="AA:BB:CC:00:00:03", bindkey=b"\x33" * 16, did="did_bed1", model="lemesh.switch.sw0a02", name="次卧开关"),
    ])
    adp = BleAdapter(EventBus(), prov)
    now = time.monotonic()
    adp._proxy_obs["AA:BB:CC:00:00:01"] = {"daikin-bry88ab151k": ProxyObs(rssi_ewma=-46.0, last_rssi=-46, last_seen=now)}
    adp._proxy_obs["AA:BB:CC:00:00:02"] = {"daikin-bry88ab151k": ProxyObs(rssi_ewma=-50.0, last_rssi=-50, last_seen=now)}
    adp._proxy_obs["AA:BB:CC:00:00:03"] = {"daikin-bry88ab151k": ProxyObs(rssi_ewma=-79.0, last_rssi=-79, last_seen=now)}

    node_spec = SimpleNamespace(node_id="daikin-bry88ab151k", name="daikin-bry88ab151k", mac="A4:C1:38:11:22:33")
    node_dinfo = {"mac_address": "a4:c1:38:11:22:33", "bluetooth_mac_address": "A4:C1:38:11:22:35"}
    node_obj = SimpleNamespace(spec=node_spec, device_info=node_dinfo)

    peer_devs = {
        "did_liv1": DeviceInfo(did="did_liv1", model="yeelink.light.a", name="客厅灯", mac="AA:BB:CC:00:00:01", protocol="mesh"),
        "did_liv2": DeviceInfo(did="did_liv2", model="miaomiaoce.sensor_ht.t2", name="客厅温湿度", mac="AA:BB:CC:00:00:02", protocol="ble"),
        "did_bed1": DeviceInfo(did="did_bed1", model="lemesh.switch.sw0a02", name="次卧开关", mac="AA:BB:CC:00:00:03", protocol="mesh"),
    }
    rt = SimpleNamespace(
        _stopped=False,
        entry=SimpleNamespace(entry_id="e1", options={"auto_assign_ble_mesh_room": True}),
        hass=hass,
        excluded=set(),
        option=lambda k, d=None: {"auto_assign_ble_mesh_room": True}.get(k, d),
        account=SimpleNamespace(
            devices=lambda: [],
            known_rooms=lambda: [("客厅", "我的家"), ("次卧", "我的家")],
            cloud=lambda: {},
        ),
        esphome=SimpleNamespace(
            _nodes={"daikin-bry88ab151k": node_obj},
            node_ids=lambda: ["daikin-bry88ab151k"],
            get_spec=lambda n: node_spec if n == "daikin-bry88ab151k" else None,
            device_info=lambda n: node_dinfo if n == "daikin-bry88ab151k" else {},
        ),
        mesh_pool=SimpleNamespace(adapter=adp, _candidates={}, _device_proxy_rssi={}),
        stack=SimpleNamespace(ble=adp),
        hub=SimpleNamespace(devices=peer_devs, device=lambda d: peer_devs.get(d)),
        _lookup_ha_device=lambda dr_arg, d: dr_arg.async_get_device(identifiers={("unihome", d)}),
        router_ble=SimpleNamespace(room_for=lambda pid: "走廊" if pid == "rn01" else ""),
        panel_push=lambda *_a: None,
    )

    assert _esphome_proxy_room(rt, "router_ble:rn01", dreg, areg) == "走廊"
    res = resolve_esphome_proxy_room(rt, "daikin-bry88ab151k", dev_reg=dreg, area_reg=areg)
    assert res is not None and res[0] == "客厅"
    assert "ble_peers:2" in res[2]

    assigned = asyncio.run(UniHomeRuntime.async_assign_esphome_rooms(rt, ["daikin-bry88ab151k"]))
    assert assigned == 1
    assert dreg.async_get_device(identifiers={("unihome", "esphome:A4:C1:38:11:22:33")}).area_id == area_liv.id

    # Matter-style 3-tuple identifier in DeviceRegistry must never raise ValueError during lookup
    matter_dev = dreg.async_get_or_create(
        config_entry_id="matter",
        identifiers={("matter", "node", "abc123")},
        name="Matter 3-Tuple Device",
    )
    dreg.async_update_device(matter_dev.id, area_id=area_bed.id)

    # Clear area_id and verify adopt_official_esphome_area picks up an official ESPHome device area via bluetooth MAC
    off_dev = dreg.async_get_or_create(
        config_entry_id="off_esp",
        identifiers={("esphome", "official_daikin")},
        connections={("bluetooth", "a4:c1:38:11:22:35")},
        name="Daikin Official",
    )
    dreg.async_update_device(off_dev.id, area_id=area_bed.id)
    unihome_dev = dreg.async_get_device(identifiers={("unihome", "esphome:A4:C1:38:11:22:33")})
    dreg.async_update_device(unihome_dev.id, area_id=None)
    adopted = EspHomeHaBridge.adopt_official_esphome_area(
        hass,
        "A4:C1:38:11:22:33",
        spec=node_spec,
        dinfo=node_dinfo,
        dev_reg=dreg,
    )
    assert adopted == area_bed.id
    assert dreg.async_get_device(identifiers={("unihome", "esphome:A4:C1:38:11:22:33")}).area_id == area_bed.id

    # Pool must ignore router_ble:* advertisements so router proxies never look like ESPHome nodes
    pool = EspHomeProxyPool.__new__(EspHomeProxyPool)
    pool._in_adapter_forward = False
    pool._shared_nodes = set()
    pool._attached_managers = []
    pool._candidates = {}
    pool._device_proxy_rssi = {}
    EspHomeProxyPool._on_adapter_adv(
        pool,
        SimpleNamespace(mesh_proxy=True, source_node="router_ble:rn01", mac="AA:BB:CC:00:00:01", rssi=-40),
    )
    assert pool._device_proxy_rssi == {}


def test_assign_ble_mesh_room_caches_and_coalesces_get_homes_across_homes(hass) -> None:
    from homeassistant.helpers import area_registry as ar, device_registry as dr
    from custom_components.unihome.runtime import UniHomeRuntime
    from unihome.ble.adapter import BleAdapter
    from unihome.core.types import DeviceInfo

    dreg = dr.async_get(hass)
    areg = ar.async_get(hass)
    area_b_bed = areg.async_get_or_create("卧室")
    area_b_hall = areg.async_get_or_create("走廊")

    d1 = DeviceInfo(did="101", model="yeelink.light.b1", name="灯1", mac="AA:BB:CC:10:00:01", protocol="mesh", extra={"room": "", "home": ""})
    d2 = DeviceInfo(did="102", model="yeelink.light.b1", name="灯2", mac="AA:BB:CC:10:00:02", protocol="mesh", extra={"room": "", "home": ""})
    for did in ("101", "102"):
        dreg.async_get_or_create(config_entry_id="e1", identifiers={("unihome", did)}, name=did)

    # Proxy points to "走廊" — only the cloud get_homes() result keeps both in Home B "卧室"
    gw_b = dreg.async_get_or_create(config_entry_id="e1", identifiers={("unihome", "gw_hall_b")}, name="网关")
    dreg.async_update_device(gw_b.id, area_id=area_b_hall.id)
    gw_dev = DeviceInfo(did="gw_hall_b", model="xiaomi.router.r1", name="网关", mac="AA:BB:CC:10:00:FF", protocol="lan", extra={"room": "走廊", "home": "B家"})

    adp = BleAdapter(EventBus())
    now = time.monotonic()
    adp._proxy_obs[d1.mac.upper()] = {"proxy_b": ProxyObs(rssi_ewma=-45.0, last_rssi=-45, last_seen=now)}
    adp._proxy_obs[d2.mac.upper()] = {"proxy_b": ProxyObs(rssi_ewma=-45.0, last_rssi=-45, last_seen=now)}

    get_homes_calls = 0

    async def _get_homes() -> list[dict[str, Any]]:
        nonlocal get_homes_calls
        get_homes_calls += 1
        await asyncio.sleep(0.01)
        return [
            {"id": "hA", "name": "A家", "dids": [], "roomlist": [{"id": "rA1", "name": "走廊", "dids": []}]},
            {"id": "hB", "name": "B家", "dids": ["101", "102"], "roomlist": [{"id": "rB1", "name": "卧室", "dids": ["101", "102"]}, {"id": "rB2", "name": "走廊", "dids": []}]},
        ]

    hub_devs = {"101": d1, "102": d2, "gw_hall_b": gw_dev}
    rt = SimpleNamespace(
        _stopped=False,
        hass=hass,
        entry=SimpleNamespace(entry_id="e1", options={"auto_assign_ble_mesh_room": True}),
        excluded=set(),
        option=lambda k, d=None: {"auto_assign_ble_mesh_room": True}.get(k, d),
        hub=SimpleNamespace(devices=hub_devs, device=lambda d: hub_devs.get(d)),
        account=SimpleNamespace(
            data={"user_id": "u1", "region": "cn"},
            devices=lambda: [],
            api=SimpleNamespace(get_homes=_get_homes),
            async_record_device_room=lambda *_a: asyncio.sleep(0),
            known_rooms=lambda: [("走廊", "A家"), ("卧室", "B家"), ("走廊", "B家")],
        ),
        mesh_pool=SimpleNamespace(adapter=adp, _candidates={}, _device_proxy_rssi={}),
        stack=SimpleNamespace(ble=adp),
        _lookup_ha_device=lambda dr_arg, d: dr_arg.async_get_device(identifiers={("unihome", d)}),
        _panel_subs=set(),
        panel_push=lambda *_a: None,
    )

    async def _run() -> tuple[int, int, int]:
        c1, c2 = await asyncio.gather(
            UniHomeRuntime.async_assign_ble_mesh_room(rt, ["101"]),
            UniHomeRuntime.async_assign_ble_mesh_room(rt, ["102"]),
        )
        c3 = await UniHomeRuntime.async_assign_ble_mesh_room(rt, ["101", "102"])
        return c1, c2, c3

    c1, c2, c3 = asyncio.run(_run())
    assert (c1, c2, c3) == (1, 1, 0)
    assert get_homes_calls == 1
    assert dreg.async_get_device(identifiers={("unihome", "101")}).area_id == area_b_bed.id
    assert dreg.async_get_device(identifiers={("unihome", "102")}).area_id == area_b_bed.id
    assert d1.extra == {"room": "卧室", "home": "B家"}
    assert d2.extra == {"room": "卧室", "home": "B家"}


def test_canonicalize_multi_home_corridor_ambiguity_and_preferred_home(hass) -> None:
    from custom_components.unihome.core.proximity_room import canonicalize_xiaomi_room

    acct = SimpleNamespace(
        known_rooms=lambda: [("走廊", "A家"), ("走廊", "B家"), ("书房", "B家")],
    )
    assert canonicalize_xiaomi_room("走廊", acct, hass) == ("", "")
    assert canonicalize_xiaomi_room("走廊", acct, hass, preferred_home="B家") == ("走廊", "B家")
    assert canonicalize_xiaomi_room("书房", acct, hass) == ("书房", "B家")


def test_adopt_official_esphome_area_ignores_other_domains_and_ambiguous_areas(hass) -> None:
    from homeassistant.helpers import area_registry as ar, device_registry as dr
    from custom_components.unihome.bridges.esphome import EspHomeHaBridge

    dreg = dr.async_get(hass)
    areg = ar.async_get(hass)
    area_study = areg.async_get_or_create("书房")
    area_living = areg.async_get_or_create("客厅")
    mac = "AA:BB:CC:22:33:44"

    uni_dev = dreg.async_get_or_create(config_entry_id="entry_uni", identifiers={("unihome", f"esphome:{mac}")}, name="UniNode")
    other_dom = dreg.async_get_or_create(
        config_entry_id="entry_other",
        identifiers={("other_domain", "aabbcc223344")},
        connections={("mac", mac.lower())},
        name="Other Domain Device",
    )
    dreg.async_update_device(other_dom.id, area_id=area_living.id)

    # Non-esphome domain must NEVER be adopted even if identifier/connection matches
    assert EspHomeHaBridge.adopt_official_esphome_area(hass, mac, dev_reg=dreg, entry_id="entry_uni") == ""
    assert dreg.async_get_device(identifiers={("unihome", f"esphome:{mac}")}).area_id is None

    # Wrong entry_id must be skipped
    off_1 = dreg.async_get_or_create(
        config_entry_id="entry_off1",
        identifiers={("esphome", "aabbcc223344")},
        name="Official ESP 1",
    )
    dreg.async_update_device(off_1.id, area_id=area_study.id)
    assert EspHomeHaBridge.adopt_official_esphome_area(hass, mac, dev_reg=dreg, entry_id="wrong_entry") == ""

    # Ambiguous second official ESPHome match with different area -> skip safely
    off_2 = dreg.async_get_or_create(
        config_entry_id="entry_off2",
        identifiers={("esphome", mac.lower())},
        name="Official ESP 2",
    )
    dreg.async_update_device(off_2.id, area_id=area_living.id)
    assert EspHomeHaBridge.adopt_official_esphome_area(hass, mac, dev_reg=dreg, entry_id="entry_uni") == ""

    # Disambiguate official areas -> adopts unambiguously for matching entry_id
    dreg.async_update_device(off_2.id, area_id=area_study.id)
    assert EspHomeHaBridge.adopt_official_esphome_area(hass, mac, dev_reg=dreg, entry_id="entry_uni") == area_study.id
    assert uni_dev.area_id == area_study.id


