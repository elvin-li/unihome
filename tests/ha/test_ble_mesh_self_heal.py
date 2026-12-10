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
from unihome.core.types import DeviceInfo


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
    assert nick_calls == [("/v2/device/set_device_nick", {"did": new_did, "name": "儿童房主灯开关"})]
    assert room_calls == [(new_did, "儿童房", "我的家")]
    assert add_calls == [new_did]
    assert len(apply_calls) == 1
    assert (new_did, {(3, 5): 1}) in set_calls
    assert (new_did, {(3, 8): 2}) in set_calls
    assert len(healer.history_list()) == 1
    assert any(m == "miIO.miot_bind_device" and ip == "10.20.30.11" for ip, m, _ in rpc_calls)
