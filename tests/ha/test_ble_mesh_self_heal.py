"""Tests for BLE Mesh factory-reset detection and automatic gateway self-healing."""
from __future__ import annotations



import asyncio
import struct
from types import SimpleNamespace
from typing import Any

from custom_components.unihome.const import DEFAULT_OPTIONS, LIVE_KEYS
from custom_components.unihome.core.mesh_self_heal import MeshResetSelfHealer
from unihome.ble.adapter import Advertisement, BleAdapter, BleKeyInfo, KeyProvider, MeshNode
from unihome.ble.mesh import OP_ONOFF_STATUS, MeshDecoder, build_unsegmented_access_pdu
from unihome.core.bus import EventBus
from unihome.core.types import DeviceInfo, PropKey, PropValue
class _MapKeyProvider(KeyProvider):
    def __init__(self, entries: dict[str, Any]) -> None:
        self._entries = entries

    def lookup(self, mac: str):
        return self._entries.get(mac.upper())
def _unprovisioned_fe95(mac: str, pdid: int = 0x0C80) -> bytes:
    fctrl = (5 << 12) | 0x0080 | 0x0010
    mac_le = bytes.fromhex(mac.replace(":", ""))[::-1]
    return struct.pack("<HHB", fctrl, pdid, 1) + mac_le + struct.pack("<H", 0x0000)
def test_ble_adapter_detects_known_unprovisioned_and_clears_on_mesh_pdu():
    mac_fe95 = "A4:C1:38:AA:BB:CC"
    mac_1827 = "A4:C1:38:AA:BB:CD"
    mac_2b = "A4:C1:38:AA:BB:CE"
    net_key = bytes.fromhex("7dd7364cd842ad18c17c2b820c84c3d6")
    app_key = bytes.fromhex("63964771734fbd76e3b40519d1d94a48")
    kp = _MapKeyProvider(
        {
            mac_fe95: BleKeyInfo(mac=mac_fe95, did="1100110011", model="lemesh.switch.sw0a02", bindkey=b"\x22" * 16),
            mac_1827: BleKeyInfo(mac=mac_1827, did="1100110012", model="lemesh.switch.sw0a02", bindkey=b"\x33" * 16),
            mac_2b: BleKeyInfo(mac=mac_2b, did="1100110013", model="linju.switch.sw0a01", bindkey=b"\x44" * 16),
        }
    )
    adp = BleAdapter(EventBus(), kp)
    seen_cb: list[dict[str, Any]] = []
    adp.on_unknown_device = lambda rec: seen_cb.append(dict(rec))

    # 1. Known device broadcasting unprovisioned 0xFE95 Mesh beacon.
    adp.ingest_advertisement(
        Advertisement(mac=mac_fe95, rssi=-52, service_data={0xFE95: _unprovisioned_fe95(mac_fe95)}),
        source_node="proxy_bed",
    )
    # 2. Known device broadcasting GATT Mesh Provisioning service 0x1827.
    adp.ingest_advertisement(
        Advertisement(mac=mac_1827, rssi=-60, service_data={0x1827: b"\x00" * 18}),
        source_node="proxy_hall",
    )
    # 3. Known device broadcasting AD 0x2B SIG Mesh Unprovisioned Device Beacon (0x00 + Xiaomi 0x038f pdid 0x0c80).
    adp.ingest_advertisement(
        Advertisement(mac=mac_2b, rssi=-64, mesh_beacons=(b"\x00\x03\x8f\x0c\x80" + b"\x00" * 12,)),
        source_node="proxy_hall",
    )

    cands = {c["mac"]: c for c in adp.unknown_candidates()}
    assert set(cands) == {mac_fe95, mac_1827, mac_2b}
    for m in (mac_fe95, mac_1827, mac_2b):
        assert cands[m]["unprovisioned"] is True
        assert cands[m]["was_known"] is True
        assert cands[m]["reason"] == "mesh_unprovisioned"
    assert len(seen_cb) == 3

    # Provisioned Mesh Network PDU for mac_fe95 clears its reset marker.
    dec = MeshDecoder(net_key, app_key, iv_index=0, own_address=0x0001)
    adp.set_mesh(dec, [MeshNode(address=0x0123, did="1100110011")])
    pdu = build_unsegmented_access_pdu(
        net_key=net_key,
        app_key=app_key,
        iv_index=0,
        seq=7,
        src=0x0123,
        dst=0x0001,
        access=OP_ONOFF_STATUS + b"\x01",
    )
    adp.ingest_mesh_pdu(pdu, source_node="proxy_bed", rssi=-50, adv_mac=mac_fe95)

    remaining = {c["mac"] for c in adp.unknown_candidates()}
    assert mac_fe95 not in remaining
    assert remaining == {mac_1827, mac_2b}
def test_mesh_reset_self_healer_picks_strongest_gateway_and_restores_all():
    assert DEFAULT_OPTIONS["ble_mesh_reset_self_heal"] is True
    assert "ble_mesh_reset_self_heal" in LIVE_KEYS

    mac = "A4:C1:38:AA:BB:CC"
    old_did = "1100110011"
    new_did = "1100110099"
    scan_did = "blt.4.reset01"
    token_a = "a" * 32
    token_b = "b" * 32

    spec = SimpleNamespace(
        urn=SimpleNamespace(name="switch"),
        services={
            3: SimpleNamespace(
                siid=3,
                properties={
                    5: SimpleNamespace(
                        siid=3,
                        piid=5,
                        name="inteligent-switch",
                        description="灵动开关",
                        writable=True,
                        is_bool=False,
                        format="uint8",
                        value_list=[
                            SimpleNamespace(value=0, description="关闭"),
                            SimpleNamespace(value=1, description="开启"),
                        ],
                    ),
                    8: SimpleNamespace(
                        siid=3,
                        piid=8,
                        name="default-power-on-state",
                        description="默认上电状态",
                        writable=True,
                        is_bool=False,
                        format="uint8",
                        value_list=[],
                    ),
                },
            )
        },
    )

    old_dev = DeviceInfo(
        did=old_did,
        model="lemesh.switch.sw0a02",
        name="儿童房主灯开关",
        mac=mac,
        protocol="mesh",
        extra={"room": "儿童房", "home": "我的家"},
    )
    gw_weak = DeviceInfo(
        did="gw_hall",
        model="xiaomi.router.rd08",
        name="客厅BE6500Pro",
        ip="10.20.30.10",
        token=token_a,
        protocol="lan",
    )
    gw_near = DeviceInfo(
        did="gw_study",
        model="xiaomi.router.rd08",
        name="书房BE6500Pro",
        ip="10.20.30.11",
        token=token_b,
        protocol="lan",
    )
    hub_devs: dict[str, DeviceInfo] = {
        old_did: old_dev,
        gw_weak.did: gw_weak,
        gw_near.did: gw_near,
    }
    acct_devs: list[DeviceInfo] = [old_dev, gw_weak, gw_near]

    nick_calls: list[tuple[str, dict[str, Any]]] = []
    room_calls: list[tuple[str, str, str]] = []
    set_calls: list[tuple[str, dict[tuple[int, int], Any]]] = []
    add_calls: list[str] = []
    apply_calls: list[int] = []
    rpc_calls: list[tuple[str, str, dict[str, Any]]] = []
    panel_events: list[tuple[str, Any]] = []

    class _FakeApi:
        async def _call(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
            nick_calls.append((path, dict(payload)))
            return {"code": 0, "result": True}

    async def _refresh_inc() -> dict[str, Any]:
        # Simulate Xiaomi Cloud assigning new_did while keeping default model name on fresh bind.
        acct_devs[:] = [
            DeviceInfo(
                did=new_did,
                model="lemesh.switch.sw0a02",
                name="单火开关",
                mac=mac,
                protocol="mesh",
                extra={"room": "", "home": "我的家"},
            ),
            gw_weak,
            gw_near,
        ]
        return {"updated_keys": 1, "total_keys": 10}

    acct = SimpleNamespace(
        api=_FakeApi(),
        data={"devices": []},
        devices=lambda: list(acct_devs),
        cloud=lambda: {"user_id": "u1"},
        async_refresh_devices_incremental=_refresh_inc,
        async_record_device_room=lambda did, room, home: _record_room(did, room, home),
    )

    async def _record_room(did: str, room: str, home: str) -> None:
        room_calls.append((did, room, home))

    async def _async_add_device(did: str, force_retry: bool = False) -> None:
        add_calls.append(did)
        assert force_retry is True

    async def _async_set(did: str, mapping: dict[tuple[int, int], Any]) -> None:
        set_calls.append((did, dict(mapping)))

    def _merge(_src: Any, rows: list[DeviceInfo]) -> None:
        for r in rows:
            hub_devs[r.did] = r

    async def _fake_rpc(ip: str, token: str, method: str, params: dict[str, Any], _timeout: float) -> dict[str, Any]:
        rpc_calls.append((ip, method, dict(params)))
        if method == "miIO.miot_scan_device":
            assert params["connect_type"] == 16
            rssi = -72 if ip == "10.20.30.10" else -48
            return {"id": 1, "result": [{"did": scan_did, "pdid": 3200, "mac": mac, "rssi": rssi}]}
        if method == "miIO.miot_bind_device":
            assert ip == "10.20.30.11"
            assert token == token_b
            assert params == {"connect_type": 16, "list": [{"did": scan_did, "mac": mac, "pdid": 3200}]}
            return {"id": 2, "result": {"unknown_dev": []}}
        raise AssertionError(f"unexpected RPC {method}")

    def _value(did: str, siid: int, piid: int) -> Any:
        if did == old_did and (siid, piid) == (3, 5):
            return 1
        if did == old_did and (siid, piid) == (3, 8):
            return 2
        return None

    live_read_calls: list[tuple[list[PropKey], Any]] = []

    async def _get_props(keys: list[PropKey], *, max_age: float | None = 0.0) -> list[PropValue]:
        live_read_calls.append((list(keys), max_age))
        return [PropValue(key=keys[0], value=False, code=0)]

    rt = SimpleNamespace(
        _stopped=False,
        hass=None,
        excluded=set(),
        account=acct,
        option=lambda k, d=None: {"auto_enable_switch_flex_mode": False}.get(k, d),
        value=_value,
        hub=SimpleNamespace(
            devices=hub_devs,
            device=lambda d: hub_devs.get(d),
            spec_for=lambda _d: spec,
            merge_devices=_merge,
            get_props=_get_props,
        ),
        stack=SimpleNamespace(
            ble=SimpleNamespace(_unknown_seen={mac: {"mac": mac}}),
            apply_account=lambda _k, _s: apply_calls.append(1),
        ),
        _lookup_ha_device=lambda _dr, _did: None,
        async_add_device=_async_add_device,
        async_set=_async_set,
        _flex_applied={old_did},
        panel_push=lambda ev, data: panel_events.append((ev, data)),
    )

    healer = MeshResetSelfHealer(
        rt,
        rpc_fn=_fake_rpc,
        poll_delays=(0.0,),
        rescan_delay_s=0.0,
        config_retry_delay_s=0.0,
    )
    res = asyncio.run(healer.async_check_and_heal(target_mac=mac))
    assert res["ok"] is True
    assert res["healed_count"] == 1
    assert len(live_read_calls) == 1
    assert live_read_calls[0][1] is None  # max_age=None bypasses cache without writing/toggling power
    assert all((2, 1) not in m for _d, m in set_calls)
    entry = res["healed"][0]
    assert entry["mac"] == mac.lower()
    assert not rt.stack.ble._unknown_seen
    assert entry["old_did"] == old_did
    assert entry["did"] == new_did
    assert entry["name"] == "儿童房主灯开关"
    assert entry["room"] == "儿童房"
    assert entry["gateway"] == "书房BE6500Pro"
    assert entry["flex_restored"] is True

    assert old_did not in hub_devs
    assert hub_devs[new_did].name == "儿童房主灯开关"
    assert hub_devs[new_did].extra["room"] == "儿童房"
    assert nick_calls == [("/v2/device/rename", {"did": new_did, "newName": "儿童房主灯开关"})]
    assert room_calls == [(new_did, "儿童房", "我的家")]
    assert add_calls == [new_did]
    assert len(apply_calls) == 1
    assert (new_did, {(3, 5): 1}) in set_calls
    assert (new_did, {(3, 8): 2}) in set_calls
    assert len(healer.history_list()) == 1
    assert any(m == "miIO.miot_bind_device" and ip == "10.20.30.11" for ip, m, _ in rpc_calls)
def test_miio_udp_id_monotonically_increments(monkeypatch) -> None:
    import json
    from unihome.transports.gateway_root import root as gw_root

    ids = [gw_root._next_miio_udp_id() for _ in range(5)]
    assert len(set(ids)) == 5
    assert all(ids[i] < ids[i + 1] for i in range(4))
    assert all(x > 1 for x in ids)

    encoded_ids: list[int] = []

    class _FakeHello:
        did = 12345
        stamp = 10

    class _FakeCodec:
        def __init__(self, _tok: str) -> None:
            pass

        def pack(self, _did: int, _stamp: int, body: bytes) -> bytes:
            encoded_ids.append(json.loads(body.decode("utf-8"))["id"])
            return b"pkt"

        def unpack(self, _raw: bytes) -> tuple[int, int, bytes]:
            return 12345, 11, b'{"result":[]}'

    class _FakeSock:
        def settimeout(self, _t: float) -> None:
            pass

        def connect(self, _addr: tuple[str, int]) -> None:
            pass

        def send(self, _data: bytes) -> int:
            return len(_data)

        def recv(self, _n: int) -> bytes:
            return b"hello"

        def close(self) -> None:
            pass

    monkeypatch.setattr(gw_root.socket, "socket", lambda *_a, **_kw: _FakeSock())
    monkeypatch.setattr("unihome.transports.miio_lan.protocol.parse_hello_reply", lambda _d: _FakeHello())
    monkeypatch.setattr("unihome.transports.miio_lan.protocol.Codec", _FakeCodec)

    gw_root._send_miio_udp_sync("10.20.30.2", "a" * 32, "miIO.miot_scan_device", '{"connect_type":16}', 1.0)
    gw_root._send_miio_udp_sync("10.20.30.2", "a" * 32, "miIO.miot_scan_device", '{"connect_type":16}', 1.0)
    assert len(encoded_ids) == 2
    assert encoded_ids[0] != 1 and encoded_ids[1] != 1
    assert encoded_ids[1] > encoded_ids[0]
def test_bleak_source_correlates_macos_uuid_for_0x1827_and_gateway_router_tokens() -> None:
    from custom_components.unihome.core.mesh_self_heal import _looks_like_mesh_gateway
    from unihome.ble.sources import BleakSource

    for mdl in ("xiaomi.router.rd08", "xiaomi.router.rp03", "xiaomi.router.rn01", "xiaomi.router.be6500"):
        assert _looks_like_mesh_gateway(mdl), mdl
    assert not _looks_like_mesh_gateway("lemesh.switch.sw0a02")
    assert not _looks_like_mesh_gateway("linju.switch.sw0a01")

    mac = "B4:60:ED:E8:C6:62"
    kp = _MapKeyProvider({
        mac: BleKeyInfo(mac=mac, did="1091735886", model="lemesh.switch.sw0a02", bindkey=b"\x11" * 16),
    })
    adp = BleAdapter(EventBus(), kp)
    src = BleakSource(adp)

    # First CoreBluetooth callback under random UUID carrying 0xFE95 with embedded LE MAC.
    cb_uuid = "7E564E8F-0000-1111-2222-333344445555"
    fe95_payload = _unprovisioned_fe95(mac, pdid=3169)
    dev_obj = SimpleNamespace(address=cb_uuid, name="MeshStrip")
    src._process_detect(dev_obj, SimpleNamespace(service_data={"0000fe95-0000-1000-8000-00805f9b34fb": fe95_payload}, rssi=-58))

    # Subsequent callback under the SAME CoreBluetooth UUID carries only 0x1827 PB-GATT!
    src._process_detect(dev_obj, SimpleNamespace(service_data={"00001827-0000-1000-8000-00805f9b34fb": b"\xa8\x01" + b"\x00" * 16}, rssi=-57))
    cands = {c["mac"]: c for c in adp.unknown_candidates()}
    assert mac in cands
    assert cands[mac]["unprovisioned"] is True
def test_forget_device_and_mesh_v1_pending_manual_restore() -> None:
    mac = "B4:60:ED:E8:C6:62"
    old_did = "1091735886"
    new_did = "1091799999"
    hub_devs: dict[str, DeviceInfo] = {
        old_did: DeviceInfo(
            did=old_did,
            model="lemesh.switch.sw0a02",
            name="儿童房灯带",
            mac=mac,
            protocol="mesh",
            extra={"room": "儿童房", "home": "我的家"},
        )
    }
    acct_devs: list[DeviceInfo] = [hub_devs[old_did]]
    nick_calls: list[tuple[str, dict[str, Any]]] = []
    room_calls: list[tuple[str, str, str]] = []
    set_calls: list[tuple[str, dict[tuple[int, int], Any]]] = []

    class _FakeApi:
        async def _call(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
            nick_calls.append((path, dict(payload)))
            return {"code": 0}

    async def _rec_room(did: str, room: str, home: str) -> None:
        room_calls.append((did, room, home))

    async def _aset(did: str, mapping: dict[tuple[int, int], Any]) -> None:
        set_calls.append((did, dict(mapping)))

    acct = SimpleNamespace(
        api=_FakeApi(),
        data={"devices": []},
        devices=lambda: list(acct_devs),
        cloud=lambda: {"user_id": "u1"},
        async_record_device_room=_rec_room,
    )
    async def _get_props_ok(keys: list[PropKey], *, max_age: float | None = 0.0) -> list[PropValue]:
        assert max_age is None
        return [PropValue(key=keys[0], value=False, code=0)]

    rt = SimpleNamespace(
        _stopped=False,
        hass=None,
        excluded=set(),
        account=acct,
        option=lambda k, d=None: {"auto_enable_switch_flex_mode": False}.get(k, d),
        value=lambda _d, _s, _p: None,
        hub=SimpleNamespace(
            devices=hub_devs,
            device=lambda d: hub_devs.get(d),
            spec_for=lambda _d: None,
            merge_devices=lambda _s, rows: [hub_devs.__setitem__(r.did, r) for r in rows],
            get_props=_get_props_ok,
        ),
        stack=SimpleNamespace(ble=SimpleNamespace(_unknown_seen={mac: {"mac": mac}}), apply_account=None),
        _lookup_ha_device=lambda _dr, _d: None,
        async_add_device=None,
        async_set=_aset,
        _flex_applied=set(),
        panel_push=lambda *_a: None,
    )
    healer = MeshResetSelfHealer(rt, rpc_fn=lambda *_a: None, poll_delays=(0.0,), rescan_delay_s=0.0, config_retry_delay_s=0.0)

    # 1. Mesh 1.0 reset detected -> snapshot created & pending_manual surfaced when scan finds nothing.
    snap = healer.note_reset_detected(mac)
    assert snap is not None and snap.name == "儿童房灯带"
    pending_res = asyncio.run(healer.async_check_and_heal(target_mac=mac))
    assert pending_res["ok"] is True and pending_res["healed_count"] == 0
    assert len(pending_res["pending_manual"]) == 1
    assert pending_res["pending_manual"][0]["mac"] == mac.lower()
    assert pending_res["pending_manual"][0]["reason"] == "mesh_v1_manual_rebind"

    # 2. User re-adds Mesh 1.0 device in Mi Home App -> async_restore_rebound_devices restores name & room.
    acct_devs[:] = [
        DeviceInfo(did=new_did, model="lemesh.switch.sw0a02", name="Mesh灯带", mac=mac, protocol="mesh", extra={"room": "", "home": "我的家"})
    ]
    restored = asyncio.run(healer.async_restore_rebound_devices(added_dids=[new_did], updated_keys=1))
    assert len(restored) == 1
    assert restored[0]["did"] == new_did
    assert restored[0]["gateway"] == "mi_home_app"
    assert nick_calls == [("/v2/device/rename", {"did": new_did, "newName": "儿童房灯带"})]
    assert room_calls == [(new_did, "儿童房", "我的家")]

    # 3. forget_device clears both normalized MAC and old_did snapshots + pending reset state.
    healer.note_reset_detected(mac)
    healer._snapshots[mac.lower()] = snap
    healer.forget_device(did=old_did, mac=mac.lower())
    assert not healer._snapshots
    assert not healer._pending_reset_macs
def test_stale_cache_timeout_and_failed_live_read_never_false_succeed() -> None:
    mac = "B4:60:ED:E8:C6:62"
    old_did = "1091735886"
    new_did = "1091799888"
    old_dev = DeviceInfo(did=old_did, model="lemesh.switch.sw0a02", name="儿童房灯带", mac=mac, protocol="mesh", extra={"room": "儿童房"})
    hub_devs: dict[str, DeviceInfo] = {old_did: old_dev}
    acct_devs: list[DeviceInfo] = [old_dev]

    async def _inc_other() -> dict[str, Any]:
        # Stale old_did only, unrelated global updated_keys=3.
        return {"ok": True, "added_dids": [], "updated_keys": 3, "updated_key_dids": ["other_did"]}

    async def _get_props_fail(keys: list[PropKey], *, max_age: float | None = 0.0) -> list[PropValue]:
        assert max_age is None
        return [PropValue(key=keys[0], value=None, code=-1)]

    async def _fake_rpc(ip: str, token: str, method: str, params: dict[str, Any], _t: float) -> dict[str, Any]:
        if method == "miIO.miot_scan_device":
            return {"result": [{"did": "blt.x", "pdid": 3200, "mac": mac, "rssi": -45}]}
        return {"result": {"unknown_dev": []}}

    acct = SimpleNamespace(
        api=SimpleNamespace(_call=lambda *_a: None),
        data={"devices": [], "bindkeys": {}, "ble_mesh_keys": {}},
        devices=lambda: list(acct_devs),
        async_refresh_devices_incremental=_inc_other,
    )
    gw = DeviceInfo(did="gw1", model="xiaomi.router.rd08", name="客厅路由", ip="10.20.30.1", token="c" * 32, protocol="lan")
    hub_devs[gw.did] = gw
    acct_devs.append(gw)
    rt = SimpleNamespace(
        _stopped=False,
        hass=None,
        excluded=set(),
        account=acct,
        option=lambda _k, d=None: d,
        value=lambda *_a: None,
        hub=SimpleNamespace(devices=hub_devs, device=lambda d: hub_devs.get(d), spec_for=lambda _d: None, merge_devices=lambda _s, rows: [hub_devs.__setitem__(r.did, r) for r in rows], get_props=_get_props_fail),
        stack=SimpleNamespace(ble=SimpleNamespace(_unknown_seen={}), apply_account=None),
        _lookup_ha_device=lambda *_a: None,
        async_add_device=None,
        async_set=None,
        _flex_applied=set(),
        panel_push=lambda *_a: None,
    )
    healer = MeshResetSelfHealer(rt, rpc_fn=_fake_rpc, poll_delays=(0.0, 0.0), rescan_delay_s=0.0, config_retry_delay_s=0.0)

    # 1. Timeout on stale old_did must NOT report healed even if gateway RPC returned ok.
    r1 = asyncio.run(healer.async_check_and_heal(target_mac=mac, force=True))
    assert r1["healed_count"] == 0
    assert not healer.history_list()
    assert mac.lower() in healer._pending_reset_macs
    assert old_did in hub_devs

    # 2. Even when new_did appears, failed live read (code=-1) keeps old_did & pending intact.
    async def _inc_new() -> dict[str, Any]:
        acct_devs[0] = DeviceInfo(did=new_did, model="lemesh.switch.sw0a02", name="单火开关", mac=mac, protocol="mesh")
        return {"ok": True, "added_dids": [new_did], "updated_keys": 1, "updated_key_dids": [new_did]}

    acct.async_refresh_devices_incremental = _inc_new
    r2 = asyncio.run(healer.async_check_and_heal(target_mac=mac, force=True))
    assert r2["healed_count"] == 0
    assert not healer.history_list()
    assert mac.lower() in healer._pending_reset_macs
    assert old_did in hub_devs
def test_unrelated_device_update_does_not_trigger_restore() -> None:
    mac = "B4:60:ED:E8:C6:62"
    old_did = "1091735886"
    dev = DeviceInfo(
        did=old_did,
        model="lemesh.switch.sw0a02",
        name="儿童房灯带",
        mac=mac,
        token="1" * 32,
        protocol="mesh",
        extra={"room": "儿童房", "home": "佳佳的家"},
    )
    hub_devs = {old_did: dev}
    rt = SimpleNamespace(
        _stopped=False,
        hass=None,
        excluded=set(),
        account=SimpleNamespace(
            api=SimpleNamespace(),
            data={"devices": [], "bindkeys": {old_did: "bk1"}, "ble_mesh_keys": {}},
            devices=lambda: [dev],
        ),
        option=lambda _k, d=None: d,
        value=lambda *_a: None,
        hub=SimpleNamespace(devices=hub_devs, device=lambda d: hub_devs.get(d), spec_for=lambda _d: None, get_props=lambda *_a, **_kw: []),
        stack=SimpleNamespace(ble=SimpleNamespace(_unknown_seen={}), apply_account=None),
    )
    healer = MeshResetSelfHealer(rt, rpc_fn=lambda *_a: None, poll_delays=(0.0,), rescan_delay_s=0.0)
    healer.note_reset_detected(mac)
    res = asyncio.run(
        healer.async_restore_rebound_devices(
            added_dids=["unrelated_999"],
            updated_keys=5,
            updated_key_dids=["unrelated_999"],
        )
    )
    assert res == []
    assert mac.lower() in healer._pending_reset_macs
    assert not healer.history_list()
def test_pending_snapshot_persists_across_ha_restart_and_isolates_entries() -> None:
    from homeassistant.helpers import storage as ha_storage

    shared_hass = SimpleNamespace(data={}, config=SimpleNamespace())
    mac = "B4:60:ED:E8:C6:62"
    old_did = "1091735886"
    new_did = "1091888888"

    def _make_runtime(entry_id: str, dev_list: list[DeviceInfo]):
        spawned: list[Any] = []
        hub_devs = {d.did: d for d in dev_list}
        acct = SimpleNamespace(
            api=SimpleNamespace(_call=lambda *_a: None),
            data={"devices": [], "bindkeys": {}, "ble_mesh_keys": {}},
            devices=lambda: list(dev_list),
            cloud=lambda: {},
            async_record_device_room=lambda *_a: None,
        )

        async def _get_props(keys: list[PropKey], *, max_age: float | None = 0.0) -> list[PropValue]:
            assert max_age is None
            return [PropValue(key=keys[0], value=False, code=0)]

        return SimpleNamespace(
            _stopped=False,
            hass=shared_hass,
            entry=SimpleNamespace(entry_id=entry_id),
            excluded=set(),
            account=acct,
            option=lambda _k, d=None: d,
            value=lambda *_a: None,
            hub=SimpleNamespace(devices=hub_devs, device=lambda d: hub_devs.get(d), spec_for=lambda _d: None, merge_devices=lambda _s, rows: [hub_devs.__setitem__(r.did, r) for r in rows], get_props=_get_props),
            stack=SimpleNamespace(ble=SimpleNamespace(_unknown_seen={}), apply_account=None),
            _lookup_ha_device=lambda *_a: None,
            async_add_device=None,
            async_set=None,
            _flex_applied=set(),
            panel_push=lambda *_a: None,
            _spawn=lambda coro: spawned.append(coro),
        ), spawned

    async def _scenario() -> None:
        orig_dev = DeviceInfo(did=old_did, model="lemesh.switch.sw0a02", name="儿童房灯带", mac=mac, protocol="mesh", extra={"room": "儿童房", "home": "佳佳的家"})
        rt_a1, sp_a1 = _make_runtime("entry_A", [orig_dev])
        healer_a1 = MeshResetSelfHealer(rt_a1, rpc_fn=lambda *_a: None, poll_delays=(0.0,), rescan_delay_s=0.0)
        healer_a1.note_reset_detected(mac)
        for c in sp_a1:
            await c

        # Even if cloud later resets name/room before restart, frozen snapshot must win.
        rebound_dev = DeviceInfo(did=new_did, model="lemesh.switch.sw0a02", name="单火开关", mac=mac, protocol="mesh", extra={"room": ""})
        rt_a2, _ = _make_runtime("entry_A", [rebound_dev])
        healer_a2 = MeshResetSelfHealer(rt_a2, rpc_fn=lambda *_a: None, poll_delays=(0.0,), rescan_delay_s=0.0)
        await healer_a2.async_load()
        assert mac.lower() in healer_a2._pending_reset_macs
        assert healer_a2._snapshots[mac.lower()].name == "儿童房灯带"
        assert healer_a2._snapshots[mac.lower()].room == "儿童房"

        # Entry B has an isolated Store and sees zero pending tasks.
        rt_b, _ = _make_runtime("entry_B", [])
        healer_b = MeshResetSelfHealer(rt_b, rpc_fn=lambda *_a: None, poll_delays=(0.0,), rescan_delay_s=0.0)
        await healer_b.async_load()
        assert not healer_b._pending_reset_macs

        # Restore on restarted Entry A succeeds using persisted frozen name/room.
        restored = await healer_a2.async_restore_rebound_devices(added_dids=[new_did])
        assert len(restored) == 1
        assert restored[0]["name"] == "儿童房灯带"
        assert restored[0]["room"] == "儿童房"
        assert not healer_a2._pending_reset_macs
        store_a = ha_storage.Store(shared_hass, 1, "unihome.entry_A.mesh_self_heal")
        persisted = await store_a.async_load()
        assert persisted["pending"] == {}
        assert len(persisted["history"]) == 1

    asyncio.run(_scenario())
def test_did_change_preserves_automation_entity_id_and_defers_cleanup() -> None:
    from homeassistant.helpers import (
        area_registry as ar,
        device_registry as dr,
        entity_registry as er,
    )

    mac = "B4:60:ED:E8:C6:62"
    old_did = "1091735886"
    new_did = "1091999999"
    auto_eid = "switch.er_tong_fang_er_tong_fang_deng_dai"
    hass = SimpleNamespace(
        data={},
        config=SimpleNamespace(),
        states=SimpleNamespace(get=lambda eid: SimpleNamespace(state="off") if eid == auto_eid else None),
    )
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    ar.async_get(hass)

    old_dev = dev_reg.async_get_or_create(identifiers={("unihome", old_did)}, config_entry_id="e1", name="儿童房灯带")
    ent_reg.async_get_or_create(
        "switch", "unihome", f"{old_did}_switch_2", config_entry=None, device_id=old_dev.id, suggested_object_id="er_tong_fang_er_tong_fang_deng_dai"
    )
    # Force exact pre-existing automation entity_id on old_dev.
    cur_eid = ent_reg.async_get_entity_id("switch", "unihome", f"{old_did}_switch_2")
    if cur_eid != auto_eid:
        ent_reg.async_update_entity(cur_eid, new_entity_id=auto_eid)

    orig_info = DeviceInfo(did=old_did, model="lemesh.switch.sw0a02", name="儿童房灯带", mac=mac, protocol="mesh", extra={"room": "儿童房", "home": "佳佳的家"})
    rebound_info = DeviceInfo(did=new_did, model="lemesh.switch.sw0a02", name="单火开关", mac=mac, protocol="mesh", extra={"room": ""})
    acct_devs = [orig_info]
    hub_devs = {old_did: orig_info}
    set_calls: list[tuple[str, dict[tuple[int, int], Any]]] = []
    create_new_entity = {"ready": False}

    async def _async_add_device(did: str, force_retry: bool = False) -> None:
        if did == new_did and create_new_entity["ready"]:
            nd = dev_reg.async_get_or_create(identifiers={("unihome", new_did)}, config_entry_id="e1", name="单火开关")
            ent_reg.async_get_or_create(
                "switch", "unihome", f"{new_did}_switch_2", config_entry=None, device_id=nd.id, suggested_object_id="dan_huo_kai_guan"
            )

    async def _get_props(keys: list[PropKey], *, max_age: float | None = 0.0) -> list[PropValue]:
        assert max_age is None
        return [PropValue(key=keys[0], value=False, code=0)]

    def _lookup_ha_dev(dreg: Any, did: str) -> Any:
        return dreg.async_get_device({("unihome", did)})

    rt = SimpleNamespace(
        _stopped=False,
        hass=hass,
        entry=SimpleNamespace(entry_id="e1"),
        excluded=set(),
        account=SimpleNamespace(
            api=SimpleNamespace(_call=lambda *_a: None),
            data={"devices": [], "bindkeys": {}, "ble_mesh_keys": {}},
            devices=lambda: list(acct_devs),
            cloud=lambda: {},
            async_record_device_room=lambda *_a: None,
        ),
        option=lambda _k, d=None: d,
        value=lambda *_a: None,
        hub=SimpleNamespace(devices=hub_devs, device=lambda d: hub_devs.get(d), spec_for=lambda _d: None, merge_devices=lambda _s, rows: [hub_devs.__setitem__(r.did, r) for r in rows], get_props=_get_props),
        stack=SimpleNamespace(ble=SimpleNamespace(_unknown_seen={}), apply_account=None),
        _lookup_ha_device=_lookup_ha_dev,
        async_add_device=_async_add_device,
        async_set=lambda d, m: set_calls.append((d, dict(m))),
        _flex_applied=set(),
        panel_push=lambda *_a: None,
        _spawn=lambda c: c.close() if hasattr(c, "close") else None,
    )
    healer = MeshResetSelfHealer(rt, rpc_fn=lambda *_a: None, poll_delays=(0.0,), rescan_delay_s=0.0)
    healer.note_reset_detected(mac)

    # Simulate new_did appearing in cloud, first before HA entities finish registering.
    acct_devs[:] = [rebound_info]
    res1 = asyncio.run(healer.async_restore_rebound_devices(added_dids=[new_did]))
    assert res1 == []
    assert ent_reg.async_get(auto_eid) is not None
    assert dev_reg.async_get(old_dev.id) is not None
    assert mac.lower() in healer._pending_reset_macs

    # Now new_dev registers its switch entity -> auto_eid remaps onto new_dev and old_dev is cleaned up.
    create_new_entity["ready"] = True
    res2 = asyncio.run(healer.async_restore_rebound_devices(added_dids=[new_did]))
    assert len(res2) == 1
    assert dev_reg.async_get(old_dev.id) is None
    assert old_did not in hub_devs
    remapped = ent_reg.async_get(auto_eid)
    new_dev = _lookup_ha_dev(dev_reg, new_did)
    assert remapped is not None and new_dev is not None
    assert remapped.device_id == new_dev.id
    assert getattr(new_dev, "name_by_user", None) == "儿童房灯带"
    assert getattr(new_dev, "area_id", None) is not None
    assert all((2, 1) not in m for _d, m in set_calls)
    assert not healer._pending_reset_macs
def test_reset_detected_marks_mesh_transport_offline_and_blocks_fake_control() -> None:
    import pytest
    from unihome.core.bus import EventBus
    from unihome.core.types import DeviceInfo, PropKey, PropValue
    from unihome.transports.base import DeviceOffline
    from unihome.transports.esphome_mesh import EspHomeMeshTransport, MeshDeviceSpec, MeshStateStore

    did = "1091735886"
    mac = "b4:60:ed:e8:c6:62"
    state = MeshStateStore(
        net_key=b"\x11" * 16,
        app_key=b"\x22" * 16,
        devices={did: MeshDeviceSpec(did=did, mac=mac.upper(), pri_address=0x009F, category="switch")},
    )
    mesh_tr = EspHomeMeshTransport(EventBus(), state, ack_timeout_s=0.05)
    assert mesh_tr.can_reach(did) is True

    notified: list[tuple[str, str]] = []
    info = DeviceInfo(did=did, model="lemesh.switch.sw0a02", name="儿童房灯带", mac=mac.upper(), protocol="mesh", online=True)
    rt = SimpleNamespace(
        _stopped=False,
        hass=None,
        entry=SimpleNamespace(entry_id="e1"),
        excluded=set(),
        account=SimpleNamespace(api=object(), data={"devices": [], "bindkeys": {}, "ble_mesh_keys": {}}, devices=lambda: []),
        option=lambda _k, d=None: d,
        value=lambda *_a: None,
        hub=SimpleNamespace(devices={did: info}, device=lambda d: info if d == did else None, spec_for=lambda _d: None),
        stack=SimpleNamespace(ble=SimpleNamespace(_unknown_seen={}), transports=(mesh_tr,)),
        _notify=lambda d, kind, _p=None: notified.append((d, kind)),
        _spawn=lambda c: c.close() if hasattr(c, "close") else None,
    )
    healer = MeshResetSelfHealer(rt, poll_delays=(0.0,), rescan_delay_s=0.0)
    assert healer.note_reset_detected(mac) is not None
    assert healer.is_pending_reset_did(did) is True
    assert mesh_tr.can_reach(did) is False
    assert (did, "avail") in notified

    async def _attempt_write() -> None:
        try:
            with pytest.raises(DeviceOffline):
                await mesh_tr.set_props([PropValue(PropKey(did, 2, 1), True)])
        finally:
            await mesh_tr.stop()

    asyncio.run(_attempt_write())
    mesh_tr.clear_device_reset(did)
    assert mesh_tr.can_reach(did) is True
def test_same_did_rebind_unblocks_reset_and_restores_entity() -> None:
    from homeassistant.helpers import (
        area_registry as ar,
        device_registry as dr,
        entity_registry as er,
    )
    from unihome.core.bus import EventBus
    from unihome.core.types import DeviceInfo, PropValue
    from unihome.transports.esphome_mesh import EspHomeMeshTransport, MeshDeviceSpec, MeshStateStore

    did = "1091735886"
    mac = "B4:60:ED:E8:C6:62"
    states: dict[str, str] = {}
    hass = SimpleNamespace(
        data={},
        config=SimpleNamespace(),
        states=SimpleNamespace(get=lambda entity_id: SimpleNamespace(state=states.get(entity_id, "unknown"))),
    )
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    ar.async_get(hass)
    old_dev = dev_reg.async_get_or_create(
        identifiers={("unihome", did)}, config_entry_id="e1", name="情景Mesh通断器TM系列"
    )
    dev_reg.async_update_device(old_dev.id, name_by_user="儿童房灯带")
    old_ent = ent_reg.async_get_or_create(
        "switch", "unihome", f"{did}_switch_2", config_entry=None, device_id=old_dev.id,
        suggested_object_id="er_tong_fang_deng_dai",
    )
    eid = old_ent.entity_id
    states[eid] = "unavailable"

    mesh_tr = EspHomeMeshTransport(
        EventBus(),
        MeshStateStore(
            net_key=b"\x11" * 16,
            app_key=b"\x22" * 16,
            devices={did: MeshDeviceSpec(did=did, mac=mac, pri_address=0x009F, category="switch")},
        ),
        ack_timeout_s=0.05,
    )
    info = DeviceInfo(
        did=did, model="lemesh.switch.sw0a02", name="儿童房灯带", mac=mac,
        protocol="mesh", token="1" * 32, online=False,
        extra={"room": "儿童房", "home": "佳佳的家"},
    )
    hub_devs = {did: info}
    acct_devs = [info]

    async def _get_props(keys: list[Any], *, max_age: float | None = 0.0) -> list[PropValue]:
        assert max_age is None
        assert mesh_tr.can_reach(did) is True
        assert healer.is_pending_reset_did(did) is True
        return [PropValue(key=keys[0], value=False, code=0)]

    def _available(d: str) -> bool:
        if healer.is_pending_reset_did(d):
            return False
        cur = hub_devs.get(d)
        return cur is not None and cur.online is not False

    def _notify(d: str, kind: str, _payload: Any = None) -> None:
        if d == did and kind == "avail":
            states[eid] = "off" if _available(d) else "unavailable"

    rt = SimpleNamespace(
        _stopped=False,
        hass=hass,
        entry=SimpleNamespace(entry_id="e1"),
        excluded=set(),
        account=SimpleNamespace(
            api=SimpleNamespace(_call=lambda *_a: None),
            data={"devices": [], "bindkeys": {}, "ble_mesh_keys": {}},
            devices=lambda: list(acct_devs),
            cloud=lambda: {},
            async_record_device_room=lambda *_a: None,
        ),
        option=lambda _k, d=None: d,
        value=lambda *_a: None,
        hub=SimpleNamespace(
            devices=hub_devs,
            device=lambda d: hub_devs.get(d),
            spec_for=lambda _d: None,
            merge_devices=lambda _s, rows: [hub_devs.__setitem__(r.did, r) for r in rows],
            get_props=_get_props,
        ),
        stack=SimpleNamespace(ble=SimpleNamespace(_unknown_seen={}), apply_account=None, transports=(mesh_tr,)),
        _lookup_ha_device=lambda dreg, d: dreg.async_get_device({("unihome", d)}),
        async_add_device=lambda *_a, **_kw: None,
        async_set=lambda *_a: None,
        _notify=_notify,
        _flex_applied=set(),
        panel_push=lambda *_a: None,
        _spawn=lambda c: c.close() if hasattr(c, "close") else None,
    )

    healer = MeshResetSelfHealer(rt, rpc_fn=lambda *_a: None, poll_delays=(0.0,), rescan_delay_s=0.0)
    assert healer.note_reset_detected(mac) is not None
    assert healer.is_pending_reset_did(did) is True
    assert mesh_tr.can_reach(did) is False
    assert states[eid] == "unavailable"

    # Re-paired in Mi Home App under the SAME DID -> name in cloud reverted, user_name cleared in HA simulation.
    dev_reg.async_update_device(old_dev.id, name_by_user=None)
    rebound_info = DeviceInfo(
        did=did, model="lemesh.switch.sw0a02", name="情景Mesh通断器TM系列", mac=mac,
        protocol="mesh", token="2" * 32, online=False, extra={"room": ""},
    )
    acct_devs[:] = [rebound_info]
    hub_devs[did] = rebound_info

    async def _run() -> list[dict[str, Any]]:
        try:
            return await healer.async_restore_rebound_devices(updated_key_dids=[did])
        finally:
            await mesh_tr.stop()

    restored = asyncio.run(_run())
    assert len(restored) == 1
    assert restored[0]["did"] == did and restored[0]["old_did"] == did
    assert states[eid] == "off"
    assert info.online is True or hub_devs[did].online is True
    assert mesh_tr.can_reach(did) is True
    assert healer.is_pending_reset_did(did) is False
    assert not healer._pending_reset_macs
    updated_dev = dev_reg.async_get(old_dev.id)
    assert updated_dev is not None and getattr(updated_dev, "name_by_user", None) == "儿童房灯带"
def test_check_and_heal_syncs_cloud_and_auto_restores_pending_mesh_v1() -> None:
    from unihome.core.types import DeviceInfo, PropValue

    mac = "64:9E:31:73:5F:D8"
    old_did = "1008271334"
    new_did = "1009998888"
    orig_info = DeviceInfo(
        did=old_did, model="linju.switch.sw0a01", name="次卧灯带", mac=mac,
        protocol="mesh", token="1" * 32, online=True, extra={"room": "次卧", "home": "佳佳的家"},
    )
    rebound_info = DeviceInfo(
        did=new_did, model="linju.switch.sw0a01", name="邻居住智能灯带", mac=mac,
        protocol="mesh", token="2" * 32, online=True, extra={"room": ""},
    )
    acct_devs = [orig_info]
    hub_devs = {old_did: orig_info}
    sync_calls = {"n": 0}
    wd_ops: list[str] = []

    async def _sync_incremental() -> dict[str, Any]:
        sync_calls["n"] += 1
        acct_devs[:] = [rebound_info]
        return {"ok": True, "added_dids": [new_did], "updated_key_dids": [new_did]}

    async def _get_props(keys: list[Any], *, max_age: float | None = 0.0) -> list[PropValue]:
        assert max_age is None
        return [PropValue(key=keys[0], value=False, code=0)]

    rt = SimpleNamespace(
        _stopped=False,
        hass=None,
        entry=SimpleNamespace(entry_id="e1"),
        excluded=set(),
        account=SimpleNamespace(
            api=SimpleNamespace(_call=lambda *_a: None),
            data={"devices": [], "bindkeys": {}, "ble_mesh_keys": {}},
            devices=lambda: list(acct_devs),
            cloud=lambda: {},
            async_record_device_room=lambda *_a: None,
            async_refresh_devices_incremental=_sync_incremental,
        ),
        option=lambda _k, d=None: d,
        value=lambda *_a: None,
        hub=SimpleNamespace(
            devices=hub_devs,
            device=lambda d: hub_devs.get(d),
            spec_for=lambda _d: None,
            merge_devices=lambda _s, rows: [hub_devs.__setitem__(r.did, r) for r in rows],
            get_props=_get_props,
        ),
        stack=SimpleNamespace(ble=SimpleNamespace(_unknown_seen={}), apply_account=None),
        async_add_device=lambda *_a, **_kw: None,
        async_set=lambda *_a: None,
        stop_ble_mesh_self_heal_watchdog=lambda: wd_ops.append("stop"),
        start_ble_mesh_self_heal_watchdog=lambda: wd_ops.append("start"),
        _flex_applied=set(),
        panel_push=lambda *_a: None,
        _spawn=lambda c: c.close() if hasattr(c, "close") else None,
    )
    healer = MeshResetSelfHealer(rt, rpc_fn=lambda *_a: None, poll_delays=(0.0,), rescan_delay_s=0.0)
    assert healer.note_reset_detected(mac) is not None
    assert wd_ops == ["stop", "start"]

    # Mesh 1.0 router scan finds no connect_type=16 hits, yet watchdog syncs cloud and restores automatically.
    res = asyncio.run(healer.async_check_and_heal(force=False))
    assert sync_calls["n"] == 1
    assert res["ok"] is True
    assert res["healed_count"] == 1
    assert res["healed"][0]["did"] == new_did
    assert res["healed"][0]["name"] == "次卧灯带"
    assert res["healed"][0]["room"] == "次卧"
    assert res["healed"][0]["gateway"] == "mi_home_app"
    assert not healer._pending_reset_macs
def test_cooldown_deferred_to_mesh_v1_flex_val_empty_name_and_multi_mac_debounce(monkeypatch) -> None:
    from types import SimpleNamespace as _NS

    from custom_components.unihome.core.mesh_self_heal import _is_flex_currently_on
    from custom_components.unihome.runtime import UniHomeRuntime
    from unihome.ble.mesh_provision import ProvisionResult

    # 1. Non-1 flex target value comparisons
    assert _is_flex_currently_on(2, 2) is True
    assert _is_flex_currently_on(1, 2) is False
    assert _is_flex_currently_on(True) is True

    # 2. Failed MiIO gateway attempt must NOT stamp cooldown before Mesh 1.0 fallback runs
    mac = "AA:BB:CC:99:88:77"
    old_did = "9900112233"
    new_did = "9900112244"
    orig_info = DeviceInfo(
        did=old_did, model="lemesh.switch.sw0a02", name="客厅灯带", mac=mac,
        protocol="mesh", token="1" * 32, online=True, extra={"room": "客厅", "home": "我的家"},
    )
    gw_info = DeviceInfo(
        did="gw_1", model="xiaomi.router.rd08", name="书房BE6500", ip="10.20.30.99",
        token="a" * 32, protocol="lan", online=True,
    )
    rebound_info = DeviceInfo(
        did=new_did, model="lemesh.switch.sw0a02", name="", mac=mac,
        protocol="mesh", token="2" * 32, online=True, extra={"room": ""},
    )
    acct_devs = [orig_info, gw_info]
    hub_devs = {old_did: orig_info, gw_info.did: gw_info}
    meta_calls: list[tuple[str, str, int | None]] = []

    async def _fail_rpc(_ip: str, _tok: str, method: str, _params: Any, _timeout: float = 5.0) -> dict[str, Any]:
        if method == "miIO.miot_scan_device":
            return {"id": 1, "result": [{"mac": mac.lower(), "did": "blt.4.x", "pdid": 3169, "rssi": -55}]}
        return {"id": 2, "error": {"code": -1, "message": "bind rejected"}}

    async def _sync_inc() -> dict[str, Any]:
        acct_devs[:] = [rebound_info, gw_info]
        return {"ok": True, "added_dids": [new_did]}

    rt = _NS(
        _stopped=False,
        hass=None,
        entry=_NS(entry_id="e1"),
        excluded=set(),
        account=_NS(
            api=_NS(_call=lambda *_a: None),
            data={"devices": [], "bindkeys": {}, "ble_mesh_keys": {}},
            devices=lambda: list(acct_devs),
            cloud=lambda: {},
            async_record_device_room=lambda *_a: None,
            async_refresh_devices_incremental=_sync_inc,
            async_restore_cloud_device_metadata=lambda did, name="", subclass_id=None: asyncio.sleep(
                0, result=meta_calls.append((did, name, subclass_id)) or {"ok": True}
            ),
        ),
        option=lambda _k, d=None: d,
        value=lambda *_a: None,
        hub=_NS(
            devices=hub_devs,
            device=lambda d: hub_devs.get(d),
            spec_for=lambda _d: None,
            merge_devices=lambda _s, rows: [hub_devs.__setitem__(r.did, r) for r in rows],
            get_props=lambda keys, max_age=None: asyncio.sleep(0, result=[PropValue(key=keys[0], value=True, code=0)]),
        ),
        stack=_NS(ble=_NS(_unknown_seen={}), apply_account=None),
        _lookup_ha_device=lambda *_a: None,
        async_add_device=lambda *_a, **_kw: asyncio.sleep(0, result=1),
        async_set=lambda *_a: asyncio.sleep(0, result=True),
        stop_ble_mesh_self_heal_watchdog=lambda: None,
        start_ble_mesh_self_heal_watchdog=lambda: None,
        _flex_applied=set(),
        panel_push=lambda *_a: None,
        _spawn=lambda c: c.close() if hasattr(c, "close") else None,
    )
    healer = MeshResetSelfHealer(rt, rpc_fn=_fail_rpc, poll_delays=(0.0,), rescan_delay_s=0.0)
    healer.refresh_known_snapshots()
    assert healer.note_reset_detected(mac) is not None

    async def _fake_v1_prov(_self, snap):
        return ProvisionResult(ok=True, mac=snap.mac, did=new_did, device_confirmed=True, cloud_done_confirmed=True), "rn01"

    monkeypatch.setattr(MeshResetSelfHealer, "_try_mesh_v1_secure_provision", _fake_v1_prov)
    res = asyncio.run(healer.async_check_and_heal(force=False))
    assert res["healed_count"] == 1
    assert res["healed"][0]["gateway"] == "rn01"
    # Even with rebound_info.name == "", original snap.name ("客厅灯带") is restored
    assert meta_calls == [(new_did, "客厅灯带", None)]

    # 3. schedule_ble_mesh_self_heal accumulates multiple reset MACs across debounce window
    async def _check_sched() -> None:
        mock_rt = _NS(
            _stopped=False,
            _self_heal_trigger_handle=None,
            _self_heal_pending_mac_set=set(),
            _self_heal_pending_force=False,
            option=lambda k, d=None: True if k == "ble_mesh_reset_self_heal" else d,
            _spawn=lambda c: c.close() if hasattr(c, "close") else None,
        )
        UniHomeRuntime.schedule_ble_mesh_self_heal(mock_rt, target_mac="AA:BB:CC:00:00:01", delay_s=5.0)
        UniHomeRuntime.schedule_ble_mesh_self_heal(mock_rt, target_mac="AA:BB:CC:00:00:02", delay_s=5.0)
        assert mock_rt._self_heal_pending_mac_set == {"AA:BB:CC:00:00:01", "AA:BB:CC:00:00:02"}
        if mock_rt._self_heal_trigger_handle is not None:
            mock_rt._self_heal_trigger_handle.cancel()

    asyncio.run(_check_sched())
def test_false_positive_reset_prevention_and_auto_clearance() -> None:
    """Regression suite for false-positive '已重置 · 待米家重绑' on provisioned lightstrips."""
    import time
    from custom_components.unihome.core.proximity_room import is_ble_or_mesh_device
    from unihome.ble.mibeacon import build_frame, parse_frame
    from unihome.ble.sources import BleakSource, NativeMacosBleSource
    from unihome.core.types import TransportKind

    mac = "54:EF:44:AA:BB:01"
    did = "1088776655"
    key16 = b"\x5a" * 16

    # 1. Encrypted v5 Mesh frame with mesh_info=0x0000 and trailer-less v5 Mesh frame are NEVER unprovisioned
    enc_zero_info = parse_frame(
        build_frame(
            version=5,
            product_id=3169,
            frame_cnt=4,
            mac=mac,
            objects=b"\x04\x10\x02\xf5\x00",
            bindkey=key16,
            registered=True,
            mesh_info=0x0000,
        )
    )
    assert enc_zero_info.encrypted is True
    assert enc_zero_info.mesh_unprovisioned is False

    # Header-only v5 is_mesh=1 frame without 2-byte mesh_info trailer (11 bytes total: 5 hdr + 6 mac)
    hdr_only_v5 = struct.pack("<HHB", (5 << 12) | 0x0080 | 0x0010, 3169, 5) + bytes.fromhex(mac.replace(":", ""))[::-1]
    parsed_hdr_only = parse_frame(hdr_only_v5)
    assert parsed_hdr_only.has_mesh_info is False
    assert parsed_hdr_only.mesh_unprovisioned is False

    # 2. CoreBluetooth BleakSource & NativeMacosBleSource: provisioned FE95 followed by cached bare 0x1827 UUID
    adp = BleAdapter(EventBus(), _MapKeyProvider({mac: BleKeyInfo(mac=mac, did=did, model="yeelink.light.strip8", bindkey=key16)}))
    unknown_events: list[dict[str, Any]] = []
    prov_events: list[str] = []
    adp.on_unknown_device = lambda rec: unknown_events.append(dict(rec))
    adp.on_provisioned_device = lambda m: prov_events.append(m)

    bsrc = BleakSource(adp)
    cb_dev = SimpleNamespace(address="CB-STRIP-UUID-1", name="BedroomStrip")
    reg_raw = build_frame(version=5, product_id=3169, frame_cnt=1, mac=mac, mesh_info=0x0028, registered=True)
    bsrc._process_detect(cb_dev, SimpleNamespace(service_data={"0000fe95-0000-1000-8000-00805f9b34fb": reg_raw}, service_uuids=[], rssi=-52))
    assert adp.has_fresh_registered(mac) is True
    assert mac in prov_events

    # Cached bare 0x1827 GATT UUID arrives on next CoreBluetooth scan response -> must NOT mark unprovisioned!
    bsrc._process_detect(cb_dev, SimpleNamespace(service_data={}, service_uuids=["00001827-0000-1000-8000-00805f9b34fb"], rssi=-53))
    assert adp.has_fresh_registered(mac) is True
    assert not any(c.get("unprovisioned") for c in adp.unknown_candidates())
    assert not any(e.get("unprovisioned") for e in unknown_events)

    # NativeMacosBleSource with simultaneous 0x1827 + 0x1828 or fresh registered also suppresses bare 0x1827 & fake 0x00 beacon
    nsrc = NativeMacosBleSource(adp, scanner_factory=lambda **_kw: None)
    fake_bcn = b"\x00\x03\x8f\x0c\x61" + b"\x00" * 13
    nsrc._ingest_drained([("CB-STRIP-UUID-1", int(mac.replace(":", ""), 16), -54, "BedroomStrip", (0x1827, 0x1828), [], [], [fake_bcn])])
    assert adp.has_fresh_registered(mac) is True
    assert not any(c.get("unprovisioned") for c in adp.unknown_candidates())

    # 3. Wi-Fi / LAN dual-mode lightstrip with ':ble' in URN and IP address is excluded from BLE/Mesh self-heal
    wifi_strip = DeviceInfo(
        did="55667788",
        model="yeelink.light.strip6",
        name="主卧WiFi灯带",
        mac="54:EF:44:AA:BB:99",
        ip="192.168.31.88",
        protocol="wifi",
        urn="urn:miot-spec-v2:device:light:0000A001:yeelink-strip6:1:ble",
        online=True,
    )
    assert is_ble_or_mesh_device(wifi_strip) is False

    # 4. Live transport activity & reloaded .storage auto-purge for poisoned '主卧背景灯'
    mesh_strip = DeviceInfo(
        did=did,
        model="yeelink.light.strip8",
        name="主卧背景灯",
        mac=mac,
        protocol="mesh",
        online=True,
        extra={"room": "主卧", "home": "我的家"},
    )
    hub_devs = {did: mesh_strip, wifi_strip.did: wifi_strip}
    central_tr = SimpleNamespace(
        kind=TransportKind.CENTRAL_MIPS,
        can_reach=lambda d: d == did,
        get_props=lambda keys: asyncio.sleep(0, result=[PropValue(key=keys[0], value=True, code=0, source=TransportKind.CENTRAL_MIPS)]),
    )
    saved_payloads: list[dict[str, Any]] = []
    persisted = {
        "pending": {
            mac.lower(): {"ts": time.time() - 30.0, "stage": "mesh_v1_prov_failed", "target_did": "", "last_error": "timeout"},
            wifi_strip.mac.lower(): {"ts": time.time() - 30.0, "stage": "detected", "target_did": "", "last_error": ""},
        },
        "snapshots": {
            mac.lower(): {"old_did": did, "mac": mac.lower(), "model": mesh_strip.model, "name": "主卧背景灯", "room": "主卧", "home": "我的家"},
            wifi_strip.mac.lower(): {"old_did": wifi_strip.did, "mac": wifi_strip.mac.lower(), "model": wifi_strip.model, "name": wifi_strip.name, "room": "主卧", "home": "我的家"},
        },
        "history": [],
    }

    async def _store_load() -> dict[str, Any]:
        return persisted

    async def _store_save(data: dict[str, Any]) -> None:
        saved_payloads.append(data)

    fake_store = SimpleNamespace(async_load=_store_load, async_save=_store_save)
    pushes: list[str] = []
    rt = SimpleNamespace(
        _stopped=False,
        hass=None,
        entry=SimpleNamespace(entry_id="e1"),
        excluded=set(),
        account=SimpleNamespace(
            api=object(),
            data={"devices": [], "bindkeys": {}, "ble_mesh_keys": {}},
            devices=lambda: [mesh_strip, wifi_strip],
            async_refresh_devices_incremental=lambda **_kw: asyncio.sleep(0, result={"ok": True, "added_dids": [], "updated_key_dids": []}),
        ),
        option=lambda _k, d=None: d,
        value=lambda *_a: None,
        hub=SimpleNamespace(devices=hub_devs, device=lambda d: hub_devs.get(d), spec_for=lambda _d: None),
        stack=SimpleNamespace(ble=SimpleNamespace(_unknown_seen={}), transports=(central_tr,)),
        ble_discovered_candidates=lambda: [],
        panel_push=lambda ev, _p=None: pushes.append(ev),
        devices_payload=lambda: [],
        _notify=lambda *_a: None,
        _spawn=lambda c: c.close() if hasattr(c, "close") else None,
    )
    healer = MeshResetSelfHealer(rt, store=fake_store, rpc_fn=lambda *_a: asyncio.sleep(0, result={"result": []}), poll_delays=(0.0,), rescan_delay_s=0.0)
    asyncio.run(healer.async_load())
    # Wi-Fi device was dropped immediately on async_load!
    assert wifi_strip.mac.lower() not in healer._pending_reset_macs
    assert healer.is_pending_reset_did(wifi_strip.did) is False

    # Mesh strip is cleared by async_check_and_heal when zero unprovisioned ads exist and Central Hub answers live!
    assert healer.is_pending_reset_did(did) is True
    res = asyncio.run(healer.async_check_and_heal(force=False))
    assert res["ok"] is True
    assert healer.is_pending_reset_did(did) is False
    assert not healer._pending_reset_macs
    assert res["pending_manual"] == []
    assert "devices" in pushes

    # 5. metadata_pending stage never marks is_pending_reset_did=True or pending_manual
    healer._snapshots[mac.lower()] = healer.refresh_known_snapshots()[mac.lower()]
    healer._pending_reset_macs[mac.lower()] = {"ts": time.time(), "stage": "metadata_pending", "target_did": did}
    assert healer.is_pending_reset_did(did) is False
    assert healer._pending_manual_rows() == []

    # 6. Instant live activity clears detected stage (but cloud_http shadow poll does NOT)
    healer._pending_reset_macs[mac.lower()] = {"ts": time.time(), "mono_ts": time.monotonic() - 2.0, "stage": "detected", "target_did": ""}
    assert healer.is_pending_reset_did(did) is True
    assert healer.note_live_device_activity(did=did, source="cloud_http") is False
    assert healer.is_pending_reset_did(did) is True
    assert healer.note_live_device_activity(did=did, source="central_mips") is True
    assert healer.is_pending_reset_did(did) is False
