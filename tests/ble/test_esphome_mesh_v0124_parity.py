"""Parity tests for ESPHome Mesh cluster election, multi-GATT, co-TX, and Issue #3 SIG lighting."""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from unihome.ble import mesh as meshmod
from unihome.ble.adapter import BleAdapter
from unihome.core.bus import PROP, EventBus
from unihome.core.types import PropKey, PropValue
from unihome.transports.esphome_mesh.api import EspHomeProxyClient, EspHomeServiceDef
from unihome.transports.esphome_mesh.pool import (
    ActiveGattSession,
    EspHomeProxyPool,
    ProxyCandidate,
    ProxyConfig,
    proxy_seeds_within_epsilon,
)
from unihome.transports.esphome_mesh.state import (
    MeshDeviceSpec,
    MeshRule,
    MeshStateStore,
    normalize_single_light_sig_rules,
)
from unihome.transports.esphome_mesh.transport import EspHomeMeshTransport

NET_KEY = bytes.fromhex("0102030405060708090a0b0c0d0e0f10")
APP_KEY = bytes.fromhex("100f0e0d0c0b0a090807060504030201")


class _FakeWriter:
    def __init__(self) -> None:
        self.writes: list[bytes] = []
        self.writelines_called = 0

    def write(self, data: bytes) -> None:
        self.writes.append(bytes(data))

    def writelines(self, _chunks: object) -> None:
        self.writelines_called += 1
        raise AssertionError("writelines must not be called")

    async def drain(self) -> None:
        return None


def test_esphome_api_send_packet_avoids_writelines_and_batches_adv_pdus() -> None:
    client = EspHomeProxyClient("192.0.2.10", 6053)
    writer = _FakeWriter()
    client._writer = writer  # type: ignore[assignment]
    client._connected = True
    client.services["send_mesh_pdu"] = EspHomeServiceDef(key=42, name="send_mesh_pdu")

    # Plaintext empty payload uses single write()
    client._send_packet(7, b"")
    assert writer.writelines_called == 0
    assert writer.writes[-1] == b"\x00\x00\x07"

    # Batched ADV PDUs flush inside a single _write_and_drain pass
    async def _run() -> None:
        writer.writes.clear()
        ok = await client.send_adv_mesh_pdu([b"\xaa\xbb\xcc", b"\x11\x22\x33"])
        assert ok is True
        assert writer.writelines_called == 0
        assert len(writer.writes) == 2

    asyncio.run(_run())


class _FakePoolClient:
    def __init__(
        self,
        name: str,
        *,
        connected: bool = True,
        supports_adv_tx: bool = True,
        connections_free: int = 3,
        rtt_ms: float = 12.0,
        room: str = "",
        adv_delay_s: float = 0.0,
        adv_ok: bool = True,
    ) -> None:
        self.name = name
        self.connected = connected
        self.supports_adv_tx = supports_adv_tx
        self.connections_free = connections_free
        self.rtt_ms = rtt_ms
        self.room = room
        self.supports_remote_caching = False
        self.subscription_conflict = False
        self.adv_delay_s = adv_delay_s
        self.adv_ok = adv_ok
        self.adv_sent: list[bytes] = []
        self.gatt_writes: list[bytes] = []
        self.disconnected_addrs: list[int] = []

    async def send_adv_mesh_pdu(self, net_pdu: bytes) -> bool:
        if self.adv_delay_s > 0:
            await asyncio.sleep(self.adv_delay_s)
        self.adv_sent.append(bytes(net_pdu))
        return self.adv_ok

    async def ble_connect(self, _addr: int, **_kw: object) -> int:
        return 64

    async def ble_get_services(self, _addr: int, **_kw: object) -> list[object]:
        ch_in = SimpleNamespace(uuid="00002add-0000-1000-8000-00805f9b34fb", handle=10, cccd_handle=0)
        ch_out = SimpleNamespace(uuid="00002ade-0000-1000-8000-00805f9b34fb", handle=11, cccd_handle=0)
        return [SimpleNamespace(uuid="00001828-0000-1000-8000-00805f9b34fb", characteristics=[ch_in, ch_out])]

    async def ble_start_notify(self, _addr: int, _handle: int, **_kw: object) -> None:
        return None

    async def ble_write_gatt(self, _addr: int, _handle: int, data: bytes, **_kw: object) -> None:
        self.gatt_writes.append(bytes(data))

    async def ble_disconnect(self, addr: int) -> None:
        self.disconnected_addrs.append(addr)

    async def close(self) -> None:
        self.connected = False


def test_cluster_election_hysteresis_failover_and_zone_diversity() -> None:
    bus = EventBus()
    state = MeshStateStore(net_key=NET_KEY, app_key=APP_KEY)
    pool = EspHomeProxyPool(BleAdapter(bus), state)
    pool.set_proxies([
        ProxyConfig("192.0.2.1", name="px_living", room="客厅"),
        ProxyConfig("192.0.2.2", name="px_living_2", room="客厅"),
        ProxyConfig("192.0.2.3", name="px_bed", room="卧室"),
    ])
    c1 = _FakePoolClient("px_living", rtt_ms=8.0, connections_free=3, supports_adv_tx=True)
    c2 = _FakePoolClient("px_living_2", rtt_ms=10.0, connections_free=2, supports_adv_tx=True)
    c3 = _FakePoolClient("px_bed", rtt_ms=14.0, connections_free=2, supports_adv_tx=True)
    pool._clients = {"px_living": c1, "px_living_2": c2, "px_bed": c3}

    now = 1000.0
    pool.observe_device_rssi("d_bed", "px_bed", -52, now=now)
    pri, sec = pool.elect_cluster_roles(now=now)
    assert pri == "px_living"
    assert sec == "px_bed"  # Distinct room + disjoint device bonus beats same-room px_living_2
    assert pool.cluster_epoch == 1

    # Modest score improvement inside hold window does not flap Primary
    c2.connections_free = 4
    c2.rtt_ms = 5.0
    pri2, _ = pool.elect_cluster_roles(now=now + 10.0)
    assert pri2 == "px_living"
    assert pool.cluster_epoch == 1

    # Huge advantage after hold window preempts Primary cleanly
    c2._preempt = True  # noqa: SLF001
    c1.supports_adv_tx = False
    c1.connections_free = 0
    c1.rtt_ms = 240.0
    pri3, _ = pool.elect_cluster_roles(now=now + 80.0)
    assert pri3 == "px_living_2"
    assert pool.cluster_epoch == 2

    # Disconnect triggers immediate failover
    c2.connected = False
    pri4, _ = pool.elect_cluster_roles(now=now + 81.0)
    assert pri4 == "px_bed"
    snap = pool.cluster_snapshot(now=now + 81.0)
    assert snap["reason"] == "failover"
    assert snap["roles"]["px_living_2"] == "standby"


def test_soft_cap_affinity_and_ack_latency_feedback() -> None:
    bus = EventBus()
    state = MeshStateStore(net_key=NET_KEY, app_key=APP_KEY)
    pool = EspHomeProxyPool(BleAdapter(bus), state)
    pool._clients = {
        "px_a": _FakePoolClient("px_a", rtt_ms=10.0),
        "px_b": _FakePoolClient("px_b", rtt_ms=10.0),
    }

    now = 200.0
    # First 5 devices bind to px_a (px_a is 2 dB stronger); by 7+ devices, soft-cap penalty shifts overflow to px_b.
    owners: list[str] = []
    for i in range(10):
        did = f"dev_{i}"
        pool.observe_device_rssi(did, "px_a", -60, now=now)
        pool.observe_device_rssi(did, "px_b", -62, now=now)
        owner, _ = pool.resolve_device_proxy_assignment(target_did=did, require_adv_tx=True, now=now)
        owners.append(owner)
    assert "px_a" in owners and "px_b" in owners

    pool.record_device_ack("dev_0", 42.5, proxy_key="px_a", bearer="adv_0x2a")
    assert pool._health["px_a"].ema_ack_ms == pytest.approx(42.5)
    snap = pool.device_assignments_snapshot(now=now)
    assert snap["dev_0"]["ema_ack_ms"] == pytest.approx(42.5)
    assert snap["dev_0"]["preferred_bearer"] == "adv_0x2a"


@pytest.mark.asyncio
async def test_multi_gatt_secondary_promotion_idle_roam_and_staggered_adv_cotx() -> None:
    bus = EventBus()
    state = MeshStateStore(
        net_key=NET_KEY,
        app_key=APP_KEY,
        devices={"d1": MeshDeviceSpec(did="d1", mac="AA:BB:CC:00:00:01", pri_address=0x0010)},
    )
    pool = EspHomeProxyPool(BleAdapter(bus), state, max_gatt_sessions=2)
    fast_adv = _FakePoolClient("px_fast", connections_free=3, rtt_ms=6.0, adv_delay_s=0.0)
    slow_adv = _FakePoolClient("px_slow", connections_free=3, rtt_ms=8.0, adv_delay_s=1.5)
    pool._clients = {"px_fast": fast_adv, "px_slow": slow_adv}

    now = time.monotonic()
    c1 = ProxyCandidate("px_fast", "AA:BB:CC:00:00:01", 0, -58, now)
    c2 = ProxyCandidate("px_slow", "AA:BB:CC:00:00:02", 0, -60, now)
    pool._candidates = {("px_fast", c1.ble_mac): c1, ("px_slow", c2.ble_mac): c2}

    assert await pool.connect_gatt_candidate(c1) is True
    sec_cand = pool.select_secondary_candidate(now=now)
    assert sec_cand is not None and sec_cand.proxy_key == "px_slow"
    assert await pool.connect_gatt_candidate(sec_cand, as_secondary=True) is True
    assert len(pool.active_sessions) == 2

    # Idle-TX guard blocks premature roam even after 35s
    assert pool.active_session is not None
    pool.active_session.connected_at = now - 40.0
    pool.active_session.last_tx_at = now - 2.0
    better = ProxyCandidate("px_other", "AA:BB:CC:00:00:03", 0, -40, now)
    assert pool.should_roam(better, now=now) is False

    # Disconnecting primary promotes secondary automatically
    pool._handle_proxy_disconnect("px_fast")
    assert pool.active_session is not None and pool.active_session.proxy_key == "px_slow"

    # Bring px_fast back healthy so both proxies participate in staggered parallel ADV Co-TX
    pool._breaker_for("px_fast").record_success()
    t0 = time.monotonic()
    ok, bearer, detail = await pool.send_mesh_pdus_detailed(
        [b"\x68" + b"\x01" * 13],
        prefer_bearer="adv_0x2a",
    )
    elapsed = time.monotonic() - t0
    assert ok is True and bearer == "adv_0x2a" and "px_fast" in detail
    assert elapsed < 0.6
    await pool.stop()


@pytest.mark.asyncio
async def test_transport_cross_bearer_retry_and_multi_element_issue3_lighting() -> None:
    bus = EventBus()
    state = MeshStateStore(
        net_key=NET_KEY,
        app_key=APP_KEY,
        devices={
            "sw3": MeshDeviceSpec(did="sw3", mac="AA:BB:CC:11:22:01", pri_address=0x0020, ele_num=3, category="switch"),
            "cct1": MeshDeviceSpec(
                did="cct1",
                mac="AA:BB:CC:11:22:02",
                pri_address=0x0030,
                ele_num=2,
                category="cct_light",
                learned_rules={(3, 3): MeshRule(siid=3, piid=3, fmt="uint16", index=1, notify="8266")},
            ),
        },
    )
    # Normalization relocates stale sub-element SIG CTL rule onto (2, 3) preserving index=1
    assert normalize_single_light_sig_rules(state.devices["cct1"]) is True
    assert (2, 3) in state.devices["cct1"].learned_rules
    assert state.devices["cct1"].learned_rules[(2, 3)].index == 1

    tr = EspHomeMeshTransport(
        bus,
        state,
        ack_timeout_s=0.05,
        command_verify=True,
        command_retries=2,
        verify_wait_s=0.06,
        verify_get_wait_s=0.06,
    )
    tr.pool._clients = {"px1": _FakePoolClient("px1", supports_adv_tx=True)}
    tr.pool._session = ActiveGattSession("px1", "AA:BB:CC:11:22:01", 0xAABBCC112201, 64, 10, 11, time.monotonic())
    tr.pool._sessions["px1"] = tr.pool._session

    calls: list[tuple[str, int]] = []

    async def _fake_send(_pdus, *, prefer_bearer="", retry_attempt=0, **_kw):
        calls.append((prefer_bearer, retry_attempt))
        return True, (prefer_bearer or "gatt_proxy"), "ok"

    tr.pool.send_mesh_pdus_detailed = _fake_send  # type: ignore[method-assign]
    await tr.set_props([PropValue(PropKey("sw3", 2, 1), True)])
    await asyncio.sleep(0.18)
    assert ("adv_0x2a", 1) in calls

    # Multi-element switch on element 1 (addr 0x0021) publishes onto siid=3, piid=1
    props: list[PropValue] = []
    bus.subscribe(PROP, props.append)
    dec = tr.decoder
    assert dec is not None
    tr._learn_from_message(meshmod.MeshMessage(0x0021, 0x0001, "onoff", {"on": True}), "px1")
    node = tr.adapter._mesh_nodes[0x0021]
    assert node.did == "sw3" and tr.adapter._mesh_elem_idx[0x0021] == 1
    tr.adapter._publish_mesh(node, meshmod.MeshMessage(0x0021, 0x0001, "onoff", {"on": True}), None, elem_idx=1)
    assert any(p.key == PropKey("sw3", 3, 1) and p.value is True for p in props)

    # Element-0 CTL status (0x8260) preserves existing Element-1 CTL Temp index=1 on (2, 3)
    tr._learn_from_message(meshmod.MeshMessage(0x0030, 0x0001, "ctl", {"lightness": 32768, "temperature": 4000}), "px1")
    assert state.devices["cct1"].learned_rules[(2, 3)].index == 1

    # uint16 1..65535 lightness tolerance check (2%)
    assert meshmod.mesh_values_match(64800, 65535, category="cct_light", piid=2) is True

    await tr.stop()


def test_proxy_seeds_within_epsilon_and_match_cache() -> None:
    s1 = {"px1": {"rtt_ms": 10.0, "ema_rssi": -60.0, "success_rate": 0.95}}
    s_jit = {"px1": {"rtt_ms": 10.4, "ema_rssi": -60.5, "success_rate": 0.96}}
    s_diff = {"px1": {"rtt_ms": 15.0, "ema_rssi": -60.0, "success_rate": 0.95}}
    assert proxy_seeds_within_epsilon(s_jit, s1) is True
    assert proxy_seeds_within_epsilon(s_diff, s1) is False


def test_v0126_audit_api_ble_connected_addrs_peer_disc_and_close_from_bg() -> None:
    import struct

    from unihome.transports.esphome_mesh.api import (
        MSG_BLE_DEVICE_CONN_RESP,
        MSG_DISCONNECT_REQ,
        pb_field_varint,
    )

    client = EspHomeProxyClient("192.0.2.20", 6053)
    client._connected = True

    async def _run() -> None:
        addr = 0x112233445566
        payload_on = pb_field_varint(1, addr) + pb_field_varint(2, 1) + pb_field_varint(3, 64) + pb_field_varint(4, 0)
        client._dispatch_packet(MSG_BLE_DEVICE_CONN_RESP, payload_on)
        assert addr in client.ble_connected_addrs

        payload_off = pb_field_varint(1, addr) + pb_field_varint(2, 0) + pb_field_varint(3, 23) + pb_field_varint(4, 0)
        client._dispatch_packet(MSG_BLE_DEVICE_CONN_RESP, payload_off)
        assert addr not in client.ble_connected_addrs

        class _CloseWriter:
            def __init__(self) -> None:
                self.closed = False
                self.writes: list[bytes] = []

            def write(self, data: bytes) -> None:
                self.writes.append(bytes(data))

            async def drain(self) -> None:
                return None

            def close(self) -> None:
                self.closed = True

            async def wait_closed(self) -> None:
                return None

        w = _CloseWriter()
        client._writer = w  # type: ignore[assignment]
        client._connected = True
        client._dispatch_packet(MSG_DISCONNECT_REQ, b"")
        assert client._peer_disconnecting is True
        await asyncio.sleep(0.05)
        assert w.closed is True

        # Calling close() from inside a tracked background task must not self-deadlock
        client._connected = True
        client._closing = False
        client._writer = _CloseWriter()  # type: ignore[assignment]

        async def _self_close() -> None:
            await client.close()

        t = asyncio.create_task(_self_close())
        client._bg_tasks.add(t)
        await asyncio.wait_for(t, timeout=2.0)

    del struct
    asyncio.run(_run())


@pytest.mark.asyncio
async def test_v0126_audit_pool_liveness_roam_stale_isolation_affinity_and_cancel() -> None:
    from unihome.ble.ad import Advertisement

    bus = EventBus()
    state = MeshStateStore(
        net_key=NET_KEY,
        app_key=APP_KEY,
        devices={"d1": MeshDeviceSpec(did="d1", mac="AA:BB:CC:00:00:01", pri_address=0x0010)},
    )
    pool = EspHomeProxyPool(BleAdapter(bus), state, max_gatt_sessions=2)

    # 1. Peripheral dropped mid-setup (not in ble_connected_addrs) -> connect_gatt_candidate returns False
    drop_cl = _FakePoolClient("px_drop", connections_free=3)
    drop_cl.ble_connected_addrs = frozenset()  # type: ignore[attr-defined]
    pool._clients = {"px_drop": drop_cl}
    now = time.monotonic()
    cand_drop = ProxyCandidate("px_drop", "AA:BB:CC:00:00:01", 0, -55, now)
    assert await pool.connect_gatt_candidate(cand_drop) is False
    assert pool.active_session is None

    # 2. Roam failover: _clear_session(..., promote=False) + failed roam promotes secondary back
    p1 = _FakePoolClient("px1", connections_free=3)
    p2 = _FakePoolClient("px2", connections_free=3)
    pool._clients = {"px1": p1, "px2": p2}
    c1 = ProxyCandidate("px1", "AA:BB:CC:00:00:01", 0, -70, now)
    c2 = ProxyCandidate("px2", "AA:BB:CC:00:00:02", 0, -68, now)
    assert await pool.connect_gatt_candidate(c1) is True
    assert await pool.connect_gatt_candidate(c2, as_secondary=True) is True
    assert pool.active_session is not None and pool.active_session.proxy_key == "px1"

    bad_roam_cl = _FakePoolClient("px3", connections_free=0)  # will fail connect_gatt_candidate
    pool._clients["px3"] = bad_roam_cl
    bad_cand = ProxyCandidate("px3", "AA:BB:CC:00:00:03", 0, -40, now)
    old = pool._clear_session(proxy_key="px1", notify=False, promote=False)
    assert old is not None and pool.active_session is None
    roamed = await pool.connect_gatt_candidate(bad_cand)
    assert roamed is False
    if not roamed and pool._session is None:
        pool._promote_primary_session()
    assert pool.active_session is not None and pool.active_session.proxy_key == "px2"

    # 3. Stale client callback isolation
    before_adv = pool.adv_total
    pool._on_client_raw_adv("px1", drop_cl, Advertisement(mac="AA:BB:CC:00:00:99", rssi=-60))
    assert pool.adv_total == before_adv
    disc_ev = asyncio.Event()
    pool._on_client_disconnect("px2", drop_cl, disc_ev)
    assert disc_ev.is_set()
    assert pool.active_session is not None and pool.active_session.proxy_key == "px2"

    # 4. require_adv_tx=True lookup must NOT overwrite healthy GATT-only owner affinity
    gatt_only = _FakePoolClient("px_gatt", supports_adv_tx=False, connections_free=2)
    adv_only = _FakePoolClient("px_adv", supports_adv_tx=True, connections_free=0)
    pool._clients = {"px_gatt": gatt_only, "px_adv": adv_only}
    pool.observe_device_rssi("d1", "px_gatt", -50, now=now)
    pool.observe_device_rssi("d1", "px_adv", -65, now=now)
    own1, _ = pool.resolve_device_proxy_assignment(target_did="d1", require_adv_tx=False, now=now)
    assert own1 == "px_gatt"
    pool.record_device_ack("d1", 18.0, proxy_key="px_gatt", bearer="gatt_proxy")
    own_adv, _ = pool.resolve_device_proxy_assignment(target_did="d1", require_adv_tx=True, now=now)
    assert own_adv == "px_adv"
    assert pool._device_affinity["d1"].owner_proxy == "px_gatt"
    assert pool._device_affinity["d1"].preferred_bearer == "gatt_proxy"
    assert pool._device_affinity["d1"].ema_ack_ms == pytest.approx(18.0)

    # 5. set_proxies removal purges affinity, RSSI, and health seeds
    pool.set_proxies([ProxyConfig("192.0.2.1", name="px_gatt"), ProxyConfig("192.0.2.2", name="px_adv")])
    pool._health_seeds["px_gatt"] = {"rtt_ms": 10.0}
    pool.set_proxies([ProxyConfig("192.0.2.2", name="px_adv")])
    assert "px_gatt" not in pool._health_seeds
    assert "d1" not in pool._device_affinity

    # 6. _dispatch_adv_tx CancelledError cleans up staggered pending tasks cleanly
    slow1 = _FakePoolClient("px_s1", adv_delay_s=5.0)
    slow2 = _FakePoolClient("px_s2", adv_delay_s=5.0)
    pool._clients = {"px_s1": slow1, "px_s2": slow2}
    tx_task = asyncio.create_task(pool._dispatch_adv_tx([b"\x68" + b"\x01" * 13]))
    await asyncio.sleep(0.03)
    tx_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await tx_task
    await pool.stop()


def test_v0126_audit_nearby_topo_cache_sar_seq_iv_io_and_proximity(tmp_path, monkeypatch) -> None:
    import importlib.util
    import os
    import sys
    from pathlib import Path

    if importlib.util.find_spec("homeassistant") is None:
        ha_stubs = str(Path(__file__).resolve().parents[1] / "ha" / "stubs")
        if ha_stubs not in sys.path:
            sys.path.insert(0, ha_stubs)
    from custom_components.unihome.core import proximity_room as pr
    from unihome.ble.ad import Advertisement
    from unihome.core._io import atomic_write_json

    # 1. _NearbyProxy cache invalidates on state._rev even when device count is unchanged
    bus = EventBus()
    state = MeshStateStore(
        net_key=NET_KEY,
        app_key=APP_KEY,
        devices={"d1": MeshDeviceSpec(did="d1", mac="AA:BB:CC:00:00:01", pri_address=0x0010)},
    )
    dec = meshmod.MeshDecoder(NET_KEY, APP_KEY, iv_index=0, device_keys={0x0010: b"\x00" * 16})
    pool = EspHomeProxyPool(BleAdapter(bus), state, decoder=dec)
    id_key = meshmod.identity_key(NET_KEY)
    adv_rand = b"\x01\x02\x03\x04\x05\x06\x07\x08"
    h10 = meshmod.aes_ecb(id_key, meshmod._ST_NODE_ID.pack(adv_rand, 0x0010))[8:16]
    svc_data = b"\x01" + h10 + adv_rand
    now = time.monotonic()
    pool.ingest_advertisement(
        Advertisement(mac="AA:BB:CC:00:00:01", rssi=-60, service_data={0x1828: svc_data}, rx_mono=now),
        proxy_key="px1",
        forward_to_adapter=False,
    )
    assert ("px1", "AA:BB:CC:00:00:01") in pool._candidates
    # Replace device address 0x0010 -> 0x0020 (len(devices) unchanged, _rev increments)
    dec.device_keys = {0x0020: b"\x00" * 16}
    state.register_device(MeshDeviceSpec(did="d1", mac="AA:BB:CC:00:00:01", pri_address=0x0020))
    pool.recheck_nearby_network_matches()
    assert pool._nearby_proxies[("px1", "AA:BB:CC:00:00:01")].cached_topo_key[0] == state._rev
    assert pool._nearby_proxies[("px1", "AA:BB:CC:00:00:01")].cached_matched is False

    # 2. ProxyAssembler rejects oversized sar=1 start chunk
    asm = meshmod.ProxyAssembler()
    oversized = bytes([0x40]) + (b"\xaa" * (meshmod.ProxyAssembler.MAX + 1))
    assert asm.feed(oversized) is None
    assert asm._type == -1 and len(asm._buf) == 0

    # 3. MeshStateStore SEQ clamp/exhaustion & IV update guard
    st2 = MeshStateStore(net_key=NET_KEY, app_key=APP_KEY, iv_index=10, seq=0xFFFFF0)
    assert st2.apply_startup_stride(64, persist=False) == 0xFFFFFF
    with pytest.raises(RuntimeError):
        st2.next_seq(1)
    st2.update_iv_index(10, iv_update=True, persist=False)
    assert st2.iv_update_in_progress is False and st2.tx_iv_index == 10

    # 4. atomic_write_json calls fsync on byte-identical short-circuit when fsync=True
    target = tmp_path / "same.json"
    atomic_write_json(target, {"a": 1}, fsync=False)
    fsync_calls: list[int] = []
    orig_fsync = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: fsync_calls.append(fd))
    try:
        atomic_write_json(target, {"a": 1}, fsync=True)
        assert len(fsync_calls) == 1
    finally:
        monkeypatch.setattr(os, "fsync", orig_fsync)

    # 5. proximity_room ignores NaN / inf RSSI values
    adp = BleAdapter(EventBus())
    adp._proxy_obs["AA:BB:CC:00:00:01"] = {
        "px_nan": SimpleNamespace(rssi_ewma=float("nan"), last_rssi=float("nan"), last_seen=now),
        "px_inf": SimpleNamespace(rssi_ewma=float("inf"), last_rssi=float("inf"), last_seen=now),
        "px_ok": SimpleNamespace(rssi_ewma=-65.0, last_rssi=-65, last_seen=now),
    }
    rt = SimpleNamespace(mesh_pool=SimpleNamespace(adapter=adp, _candidates={}), stack=None)
    scores = pr._collect_proxy_rssi(rt, "AA:BB:CC:00:00:01", "d1")
    assert scores == {"px_ok": -65.0}
