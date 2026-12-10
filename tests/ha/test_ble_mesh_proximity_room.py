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
