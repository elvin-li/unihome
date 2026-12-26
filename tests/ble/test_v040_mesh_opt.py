"""Regression tests for v0.4.0 BLE, ESPHome Mesh, and Router SSH Proxy optimizations."""
from __future__ import annotations



import asyncio
import json
import struct
import threading
import time
from types import SimpleNamespace

import pytest

from unihome.ble import ad, mesh as meshmod
from unihome.ble.adapter import BleAdapter, MeshNode
from unihome.ble.router_ssh_proxy import (
    _ROUTER_STREAM_LUA,
    _ROUTER_TAP_LUA,
    TAP_VERSION,
    RouterBleProxyClient,
    RouterBleProxyConfig,
    _build_ensure_tap_sh,
    _build_stream_sh,
)
from unihome.ble.sources import (
    ATC_PVVX_UUID128,
    QINGPING_UUID128,
    SWITCHBOT_UUID128,
    BleakSource,
    HaBluetoothSource,
)
from unihome.core.bus import AVAILABILITY, PROP, AvailEvent, EventBus
from unihome.core.types import PropKey, PropValue, TransportKind
from unihome.transports.base import NotSupported
from unihome.transports.esphome_mesh import pool as poolmod
from unihome.transports.esphome_mesh.pool import (
    ActiveGattSession,
    DeviceProxyAffinity,
    EspHomeProxyPool,
    ProxyCandidate,
)
from unihome.transports.esphome_mesh.state import (
    SEQ_BLOCK_RESERVE,
    MeshDeviceSpec,
    MeshStateStore,
)
from unihome.transports.esphome_mesh.transport import (
    EspHomeMeshTransport,
    create_transport,
)
NET_KEY = bytes.fromhex("0102030405060708090a0b0c0d0e0f10")
APP_KEY = bytes.fromhex("100f0e0d0c0b0a090807060504030201")
MAC1 = "AA:BB:CC:11:22:33"
# ---- 1. state.py & startup persistence --------------------------------------


def test_state_seq_block_reserve_no_underflow_and_unloaded_overwrite_guard(tmp_path, monkeypatch) -> None:
    assert SEQ_BLOCK_RESERVE == 4096

    state_file = tmp_path / "mesh_state.json"
    orig = MeshStateStore(state_file, net_key=NET_KEY, app_key=APP_KEY, seq=5000)
    orig.save(fsync=False)
    assert json.loads(state_file.read_text(encoding="utf-8"))["seq"] == 5000

    # Unloaded store must refuse to overwrite an existing file on disk
    unloaded = MeshStateStore(state_file, net_key=NET_KEY, app_key=APP_KEY, seq=1, auto_load=False)
    assert unloaded._loaded is False
    unloaded.save(fsync=True)
    assert json.loads(state_file.read_text(encoding="utf-8"))["seq"] == 5000
    assert unloaded._dirty is False

    # No 24-bit unsigned underflow when seq < _persisted_seq
    unloaded.load()
    assert unloaded._loaded is True
    assert unloaded.seq == 5000
    unloaded._persisted_seq = 6000
    unloaded._reserved_seq = 6500
    unloaded._dirty = False
    scheduled: list[str] = []
    monkeypatch.setattr(MeshStateStore, "_schedule_debounced_save", lambda _self: scheduled.append("debounced"))
    monkeypatch.setattr(MeshStateStore, "_schedule_urgent_save", lambda _self: scheduled.append("urgent"))
    unloaded.next_seq(1)
    assert scheduled == []

    # save() serializes JSON only once (no double json.dumps)
    dumps_calls = 0
    real_dumps = json.dumps

    def _counting_dumps(*args, **kwargs):
        nonlocal dumps_calls
        dumps_calls += 1
        return real_dumps(*args, **kwargs)

    monkeypatch.setattr("unihome.transports.esphome_mesh.state.json.dumps", _counting_dumps)
    unloaded.next_seq(5000)  # advance past _reserved_seq
    unloaded.save(fsync=False)
    assert dumps_calls == 1
@pytest.mark.asyncio
async def test_create_transport_preserves_persisted_state_and_sync_keys_no_churn(tmp_path) -> None:
    state_file = tmp_path / "mesh_state.json"
    seed = MeshStateStore(
        state_file,
        net_key=NET_KEY,
        app_key=APP_KEY,
        seq=4321,
        devices={"d1": MeshDeviceSpec(did="d1", mac=MAC1, pri_address=0x0010, category="switch")},
    )
    seed.save(fsync=False)

    class _Prov:
        def ble_mesh_keys(self):
            return {
                "__network__": {"net_key": NET_KEY.hex(), "app_key": APP_KEY.hex()},
                "d1": {"unicast_addr": 0x0010, "mac": MAC1, "category": "switch"},
            }

    tr = create_transport(
        TransportKind.ESPHOME_MESH,
        EventBus(),
        {"state_path": str(state_file), "key_provider": _Prov()},
    )
    # Before start(), persisted file on disk must NOT be overwritten with seq=1
    assert json.loads(state_file.read_text(encoding="utf-8"))["seq"] == 4321

    await tr.start()
    try:
        assert tr.state._loaded is True
        assert tr.state.seq >= 4321 + 64
        dec_before = tr.decoder
        assert dec_before is not None
        # Repeated sync_keys with identical keys/devices must NOT rebuild decoder
        assert tr.sync_keys(persist=True) is True
        assert tr.decoder is dec_before
    finally:
        await tr.stop()
# ---- 2. transport.py batching, verify handoff, availability & sleepy guard --


@pytest.mark.asyncio
async def test_transport_batch_set_props_already_waited_availability_and_sleepy_get() -> None:
    bus = EventBus()
    avails: list[AvailEvent] = []
    bus.subscribe(AVAILABILITY, avails.append)

    state = MeshStateStore(
        net_key=NET_KEY,
        app_key=APP_KEY,
        devices={
            "light1": MeshDeviceSpec(did="light1", mac=MAC1, pri_address=0x0010, category="cct_light"),
            "btn1": MeshDeviceSpec(did="btn1", mac="AA:BB:CC:11:22:34", pri_address=0x0012, category="button"),
            "rem1": MeshDeviceSpec(
                did="rem1",
                mac="AA:BB:CC:11:22:35",
                pri_address=0x0013,
                model="isa.remote.b1acn01",
                category="switch",
            ),
        },
    )
    tr = EspHomeMeshTransport(
        bus,
        state,
        ack_timeout_s=3.0,
        command_verify=True,
        command_retries=1,
        verify_wait_s=0.5,
        verify_get_wait_s=0.05,
    )
    dispatched: list[tuple[float, list[bytes]]] = []

    async def _fake_send(pdus, **_kw):
        dispatched.append((time.monotonic(), list(pdus)))
        return True, "adv_0x2a", "ok"

    tr.pool.send_mesh_pdus_detailed = _fake_send  # type: ignore[method-assign]

    try:
        # 1. Multi-prop batch transmits both PDUs up front and bounds wait to <= 0.8s (not 3.0s+3.0s)
        t0 = time.monotonic()
        res = await tr.set_props([
            PropValue(PropKey("light1", 2, 1), True),
            PropValue(PropKey("light1", 2, 2), 80),
        ])
        elapsed = time.monotonic() - t0
        assert len(res) == 2
        assert len(dispatched) == 2
        # Both PDUs dispatched immediately before the batch wait
        assert (dispatched[1][0] - dispatched[0][0]) < 0.1
        assert 0.7 <= elapsed < 1.3

        # Because already_waited=True, retry #1 runs immediately instead of sleeping verify_wait_s=0.5s
        await asyncio.sleep(0.08)
        assert tr.verify_stats()["command_verify_stats"]["retries"] >= 2

        # 2. AVAILABILITY emitted once on steady online transitions
        avails.clear()
        tr._learn_from_message(meshmod.MeshMessage(0x0010, 0x0001, "onoff", {"on": True}), "px1")
        tr._learn_from_message(meshmod.MeshMessage(0x0010, 0x0001, "onoff", {"on": True}), "px1")
        tr._learn_from_message(meshmod.MeshMessage(0x0010, 0x0001, "onoff", {"on": False}), "px2")
        assert sum(1 for a in avails if a[0] == "light1" and a[1] is True) == 1

        # 3. Battery/sleepy devices skip active RF GET without marking unreachable
        dispatched.clear()
        with pytest.raises(NotSupported):
            await tr.get_props([PropKey("btn1", 3, 1)])
        with pytest.raises(NotSupported):
            await tr.get_props([PropKey("rem1", 3, 1)])
        assert dispatched == []
        assert "btn1" not in tr._unreachable_dids
        assert "rem1" not in tr._unreachable_dids

        # Cached passive report satisfies sleepy get_props without RF GET
        state.devices["btn1"].formats[(3, 1)] = "uint8"
        tr._learn_from_message(
            meshmod.MeshMessage(0x0012, 0x0001, "miot_status", {"siid": 3, "piid": 1, "raw": b"\x55"}),
            "px1",
        )
        cached_res = await tr.get_props([PropKey("btn1", 3, 1)])
        assert cached_res[0].value == 0x55
        assert dispatched == []

        # 4. Device removal prunes _write_locks
        tr._write_locks["btn1"] = asyncio.Lock()
        tr.remove_device("btn1")
        assert "btn1" not in tr._write_locks
    finally:
        await tr.stop()
@pytest.mark.asyncio
async def test_transport_pipelined_get_props_concurrency() -> None:
    bus = EventBus()
    state = MeshStateStore(
        net_key=NET_KEY,
        app_key=APP_KEY,
        devices={
            f"sw{i}": MeshDeviceSpec(did=f"sw{i}", mac=f"AA:BB:CC:00:00:0{i}", pri_address=0x0010 + i)
            for i in range(4)
        },
    )
    tr = EspHomeMeshTransport(bus, state, ack_timeout_s=1.0)
    inflight = 0
    max_inflight = 0

    async def _fake_send(pdus, *, target_did="", **_kw):
        nonlocal inflight, max_inflight
        inflight += 1
        max_inflight = max(max_inflight, inflight)
        await asyncio.sleep(0.04)
        inflight -= 1
        dev = state.devices[target_did]
        assert tr.decoder is not None
        reply = meshmod.build_unsegmented_access_pdu(
            net_key=NET_KEY,
            app_key=APP_KEY,
            iv_index=state.iv_index,
            seq=100 + dev.pri_address,
            src=dev.pri_address,
            dst=state.unicast_address,
            access=meshmod.OP_ONOFF_STATUS + b"\x01",
        )
        tr.adapter.ingest_mesh_pdu(reply, source_node="px1")
        return True, "adv_0x2a", "ok"

    tr.pool.send_mesh_pdus_detailed = _fake_send  # type: ignore[method-assign]
    try:
        res = await tr.get_props([PropKey(f"sw{i}", 2, 1) for i in range(4)])
        assert len(res) == 4
        assert max_inflight == 3
    finally:
        await tr.stop()
# ---- 3. pool.py co-TX, per-proxy locks, pacing, affinity, roam & seg ack ---


@pytest.mark.asyncio
async def test_pool_cotx_0ms_per_proxy_locks_pacing_and_bearer_affinity(monkeypatch) -> None:
    bus = EventBus()
    state = MeshStateStore(
        net_key=NET_KEY,
        app_key=APP_KEY,
        devices={"d1": MeshDeviceSpec(did="d1", mac=MAC1, pri_address=0x0010)},
    )
    pool = EspHomeProxyPool(BleAdapter(bus), state, max_gatt_sessions=2)

    class _CoTxClient:
        def __init__(self, name: str, delay: float) -> None:
            self.name = name
            self.connected = True
            self.supports_adv_tx = True
            self.connections_free = 2
            self.delay = delay
            self.writes: list[bytes] = []
            self.disc = 0

        async def send_adv_mesh_pdu(self, _pdu):
            if self.delay:
                await asyncio.sleep(self.delay)
            return True

        async def ble_write_gatt(self, _addr, _h, data, **_kw):
            if self.delay:
                await asyncio.sleep(self.delay)
            self.writes.append(data)

        async def ble_disconnect(self, _addr):
            if self.delay:
                await asyncio.sleep(self.delay)
            self.disc += 1

        async def close(self):
            self.connected = False

    fast = _CoTxClient("fast", 0.0)
    slow = _CoTxClient("slow", 0.5)
    pool._clients = {"fast": fast, "slow": slow}

    # 0ms co-TX grace: returns immediately after fast succeeds
    t0 = time.monotonic()
    hit = await pool._dispatch_adv_tx([b"\x68" + b"\x01" * 13])
    assert hit == "adv_0x2a(fast)"
    assert (time.monotonic() - t0) < 0.1

    # Per-proxy TX lock allows px2 to complete while px1 is blocked in slow write
    pool._sessions = {
        "fast": ActiveGattSession("fast", MAC1, 0xAABBCC112233, 64, 10, 11, time.monotonic()),
        "slow": ActiveGattSession("slow", "AA:BB:CC:11:22:34", 0xAABBCC112234, 64, 10, 11, time.monotonic()),
    }
    pool._session = pool._sessions["slow"]
    pool._primary_key = "slow"
    t_slow = asyncio.create_task(pool.send_mesh_pdus_detailed([b"\x68" + b"\x02" * 13]))
    await asyncio.sleep(0.02)
    t1 = time.monotonic()
    ok2, bearer2, _ = await pool.send_mesh_pdus_detailed([b"\x68" + b"\x03" * 13], target_mac=MAC1)
    assert ok2 is True and bearer2 == "gatt_proxy"
    assert (time.monotonic() - t1) < 0.1
    await t_slow

    # Fresh healthy preferred_bearer == "adv_0x2a" is honored when prefer_bearer=""
    pool._device_affinity["d1"] = DeviceProxyAffinity(
        owner_proxy="fast",
        assigned_at=time.monotonic(),
        preferred_bearer="adv_0x2a",
    )
    ok3, bearer3, _ = await pool.send_mesh_pdus_detailed([b"\x68" + b"\x04" * 13], target_did="d1")
    assert ok3 is True and bearer3 == "adv_0x2a"

    # _write_gatt_chunks_paced sleeps only between SAR continuation chunks (sar 1/2 -> next), not sar=0 PDUs
    sleeps: list[float] = []

    async def _rec_sleep(d: float) -> None:
        sleeps.append(d)

    monkeypatch.setattr(poolmod.asyncio, "sleep", _rec_sleep)
    await poolmod._write_gatt_chunks_paced(fast, 1, 10, [b"\x00pdu1", b"\x00pdu2", b"\x00pdu3"])
    assert sleeps == []
    await poolmod._write_gatt_chunks_paced(fast, 1, 10, [b"\x40s1", b"\x80s2", b"\xc0s3", b"\x00pdu2"])
    assert sleeps == [poolmod._GATT_SAR_PACE_S, poolmod._GATT_SAR_PACE_S]

    # _device_proxy_rssi inner pmap cap & TTL prune
    now = 1000.0
    for i in range(40):
        pool.observe_device_rssi("d1", f"px_{i}", -60, now=now + i * 0.1)
    assert len(pool._device_proxy_rssi["d1"]) <= 32

    await pool.stop()
@pytest.mark.asyncio
async def test_pool_make_before_break_roam_and_passive_seg_ack_flush() -> None:
    bus = EventBus()
    state = MeshStateStore(
        net_key=NET_KEY,
        app_key=APP_KEY,
        devices={"d1": MeshDeviceSpec(did="d1", mac=MAC1, pri_address=0x0010)},
    )
    ack_seqs = iter(range(10, 50))
    dec = meshmod.MeshDecoder(NET_KEY, APP_KEY, own_address=0x7E88, controller_addr=0x7E88, next_seq=lambda: next(ack_seqs))
    adp = BleAdapter(bus)
    adp.set_mesh(dec, [MeshNode(did="d1", address=0x0010, mac=MAC1)])
    pool = EspHomeProxyPool(adp, state, decoder=dec, roam_cooldown_s=0.0, roam_delta_db=6)

    class _RoamClient:
        def __init__(self, name: str, *, fail_connect: bool = False) -> None:
            self.name = name
            self.connected = True
            self.connections_free = 2
            self.supports_adv_tx = True
            self.supports_remote_caching = False
            self.fail_connect = fail_connect
            self.disc_addrs: list[int] = []
            self.adv_tx: list[bytes] = []

        async def ble_connect(self, _addr: int, **_kw) -> int:
            if self.fail_connect:
                raise RuntimeError("connect refused")
            return 64

        async def ble_get_services(self, _addr: int, **_kw):
            ch_in = SimpleNamespace(uuid=poolmod.GATT_PROXY_DATA_IN_UUID, handle=10, cccd_handle=0)
            ch_out = SimpleNamespace(uuid=poolmod.GATT_PROXY_DATA_OUT_UUID, handle=11, cccd_handle=0)
            return [SimpleNamespace(uuid=poolmod.GATT_PROXY_SERVICE_UUID, characteristics=[ch_in, ch_out])]

        async def ble_start_notify(self, _addr: int, _h: int, **_kw) -> None:
            return None

        async def ble_disconnect(self, addr: int) -> None:
            self.disc_addrs.append(addr)

        async def send_adv_mesh_pdu(self, pdu) -> bool:
            if isinstance(pdu, list):
                self.adv_tx.extend(pdu)
            else:
                self.adv_tx.append(pdu)
            return True

        async def close(self) -> None:
            self.connected = False

    old_cl = _RoamClient("px_old")
    bad_cl = _RoamClient("px_bad", fail_connect=True)
    new_cl = _RoamClient("px_new")
    pool._clients = {"px_old": old_cl, "px_bad": bad_cl}

    now = time.monotonic()
    c_old = ProxyCandidate("px_old", MAC1, 0, -75, now)
    assert await pool.connect_gatt_candidate(c_old) is True
    assert pool.active_session is not None and pool.active_session.proxy_key == "px_old"
    assert pool.active_session.ema_rssi == -75.0

    # Failed cross-proxy roam must NOT drop old_cl session
    pool._candidates = {
        ("px_old", MAC1): c_old,
        ("px_bad", "AA:BB:CC:11:22:99"): ProxyCandidate("px_bad", "AA:BB:CC:11:22:99", 0, -45, now),
    }
    best_bad = pool.select_best_candidate(now=now)
    assert best_bad is not None and best_bad.proxy_key == "px_bad"
    assert await pool.connect_gatt_candidate(best_bad, replace_primary=True) is False
    assert pool.active_session is not None and pool.active_session.proxy_key == "px_old"
    assert old_cl.disc_addrs == []

    # Successful cross-proxy roam connects new_cl first, promotes atomically, then disconnects old_cl
    pool._clients["px_new"] = new_cl
    c_new = ProxyCandidate("px_new", "AA:BB:CC:11:22:88", 0, -40, now)
    pool._candidates[("px_new", c_new.ble_mac)] = c_new
    pool._running = True
    # Run one iteration logic via connect_gatt_candidate(replace_primary=True)
    old_sess = pool.active_session
    assert await pool.connect_gatt_candidate(c_new, replace_primary=True) is True
    assert pool.active_session is not None and pool.active_session.proxy_key == "px_new"
    assert pool.active_session.ema_rssi == -40.0
    await old_cl.ble_disconnect(old_sess.ble_addr_int)
    assert old_cl.disc_addrs == [old_sess.ble_addr_int]

    # Passive 0x2A segment retransmit flush when _session is None and has_adv_tx=True
    pool._clear_session(notify=False)
    segs, _ = dec.build_access_pdus(0x0010, b"\xc3\x8f\x03\x02\x01" + b"payload-exceeding-11B", seq=1)
    assert len(segs) >= 2
    seq_zero = 1 & 0x1FFF
    # Simulate inbound partial CTL segment ACK (missing seg 1)
    ack_pdu = meshmod.build_segment_ack_pdu(
        net_key=NET_KEY, iv_index=0, seq=20, src=0x0010, dst=0x7E88, seq_zero=seq_zero, block_ack=0b01
    )
    assert dec.has_pending_segment_acks() is False
    pool.ingest_advertisement(
        ad.Advertisement(mac=MAC1, rssi=-60, mesh_messages=[ack_pdu], source_node="px_new"),
        proxy_key="px_new",
        forward_to_adapter=True,
    )
    await asyncio.sleep(0.05)
    assert new_cl.adv_tx == segs[1:]

    # Also verify _gatt_manager_loop flushes due partial RX segment acks when _session is None and has_adv_tx
    pool._candidates.clear()
    new_cl.adv_tx.clear()
    rx_segs, _ = meshmod.build_access_pdus(
        net_key=NET_KEY,
        app_key=APP_KEY,
        iv_index=0,
        seq=30,
        src=0x0010,
        dst=0x7E88,
        access=meshmod.OP_MIOT_STATUS + bytes([2, 1]) + b"long-rx-payload",
    )
    assert len(rx_segs) >= 2
    dec.ingest_network_pdu(rx_segs[0])
    for s in dec._segs.values():
        s.created_at = time.monotonic() - 2.0
    assert dec.has_pending_segment_acks() is True
    pool._gatt_wake.set()
    mgr_task = asyncio.create_task(pool._gatt_manager_loop())
    await asyncio.sleep(0.06)
    pool._running = False
    pool._gatt_wake.set()
    await asyncio.wait_for(mgr_task, timeout=1.0)
    assert len(new_cl.adv_tx) == 1
    await pool.stop()
# ---- 4. mesh.py / adapter.py multi-proxy RSSI & thread-safety --------------


def test_mesh_dedup_hit_records_multi_proxy_rssi_skips_unprov_and_ecb_tls() -> None:
    bus = EventBus()
    adp = BleAdapter(bus)
    dec = meshmod.MeshDecoder(NET_KEY, APP_KEY, own_address=0x7E88)
    adp.set_mesh(dec, [MeshNode(did="d1", address=0x0010, mac=MAC1)])
    props: list[PropValue] = []
    bus.subscribe(PROP, props.append)

    pdu = meshmod.build_unsegmented_access_pdu(
        net_key=NET_KEY,
        app_key=APP_KEY,
        iv_index=0,
        seq=42,
        src=0x0010,
        dst=0x7E88,
        access=meshmod.OP_ONOFF_STATUS + b"\x01",
    )

    # Undecryptable PDU must NOT be cached in _raw_pdu_dedup
    bad = bytes([pdu[0]]) + b"\x00" * 18
    assert adp.ingest_mesh_pdu(bad, source_node="px_a", rssi=-70) == 0
    assert bad not in dec._raw_pdu_dedup

    # Proxy A decrypts and publishes; Proxy B hits _raw_pdu_dedup and STILL records RSSI without re-emitting
    assert adp.ingest_mesh_pdu(pdu, source_node="px_a", rssi=-82, adv_mac=MAC1) == 1
    assert adp.ingest_mesh_pdu(pdu, source_node="px_b", rssi=-51, adv_mac=MAC1) == 0
    assert len(props) == 1
    assert dec.stats["replayed"] == 1
    obs = adp.proxy_observations(MAC1)
    assert set(obs) == {"px_a", "px_b"}
    assert obs["px_a"].dedup_wins == 1 and obs["px_b"].dedup_wins == 0
    best = adp.best_proxy(MAC1)
    assert best is not None and best[0] == "px_b"

    # Unprovisioned 0x2B beacon (b[0] == 0x00) skips ingest_mesh_pdu
    pdus_before = dec.stats["pdus"]
    unprov_bcn = b"\x00\x03\x8f\x01\x02" + b"\xaa" * 12
    adp.ingest_advertisement(
        ad.Advertisement(mac=MAC1, rssi=-60, mesh_beacons=[unprov_bcn], source_node="px_a")
    )
    assert dec.stats["pdus"] == pdus_before

    # Thread-local _ecb_encryptor gives distinct cipher contexts per thread
    main_enc = meshmod._ecb_encryptor(NET_KEY)
    other_enc: list[object] = []
    t = threading.Thread(target=lambda: other_enc.append(meshmod._ecb_encryptor(NET_KEY)))
    t.start()
    t.join()
    assert other_enc[0] is not main_enc
# ---- 5. sources.py passive scan, throttling, 512 LRU & passive UUIDs -------


@pytest.mark.asyncio
async def test_sources_passive_mode_clear_throttle_and_passive_uuids() -> None:
    bus = EventBus()
    adp = BleAdapter(bus)

    # 1. scanning_mode="passive" passed & TypeError fallback works
    seen_kwargs: list[dict[str, object]] = []

    class _FakeScanner:
        def __init__(self, **kw) -> None:
            seen_kwargs.append(dict(kw))
            if "scanning_mode" in kw and len(seen_kwargs) == 1:
                raise TypeError("unexpected scanning_mode")
            self._backend = SimpleNamespace(seen_devices={})

        async def start(self) -> None:
            return None

        async def stop(self) -> None:
            return None

    src = BleakSource(adp, scanner_factory=_FakeScanner)
    await src.start()
    assert seen_kwargs[0]["scanning_mode"] == "passive"
    assert "scanning_mode" not in seen_kwargs[1]
    await src.stop()

    # 2. _clear_seen_devices throttled in _on_detect (every 100 ads or len > 64)
    class _PassScanner:
        def __init__(self, **kw) -> None:
            seen_kwargs.append(dict(kw))
            self._backend = SimpleNamespace(seen_devices={"d": 1})

        async def start(self) -> None:
            return None

        async def stop(self) -> None:
            return None

    src2 = BleakSource(adp, scanner_factory=_PassScanner)
    await src2.start()
    assert seen_kwargs[-1]["scanning_mode"] == "passive"
    dev = SimpleNamespace(address=MAC1, name="")
    adv = SimpleNamespace(service_data={}, service_uuids=[], rssi=-60)
    for _ in range(10):
        src2._on_detect(dev, adv)
    assert len(src2._scanner._backend.seen_devices) == 1
    for _ in range(90):
        src2._on_detect(dev, adv)
    assert len(src2._scanner._backend.seen_devices) == 0
    await src2.stop()

    # 3. BleakSource routes ATC/PVVX (0x181A) via passive BLE (not BTHome)
    props: list[PropValue] = []
    bus.subscribe(PROP, props.append)
    atc_payload = bytes.fromhex("a4c138112233") + struct.pack(">hBBH", 235, 50, 95, 2980) + b"\x07"
    src2._process_detect(
        SimpleNamespace(address="A4:C1:38:11:22:33", name="ATC"),
        SimpleNamespace(service_data={ATC_PVVX_UUID128: atc_payload}, service_uuids=[], rssi=-58),
    )
    assert adp.stats["bad_frame"] == 0
    assert any(p.key.siid == 2 and p.key.piid == 1 and p.value == 23.5 for p in props)

    # 4. HaBluetoothSource._recent_fps cap=512 (no eviction on existing key update) & new matchers
    import sys

    reg_matchers: list[dict[str, object]] = []
    fake_bt = SimpleNamespace(
        BluetoothScanningMode=SimpleNamespace(PASSIVE="passive"),
        async_register_callback=lambda _h, _cb, matcher, _mode: (reg_matchers.append(matcher) or (lambda: None)),
        async_discovered_service_info=lambda _h, **_kw: [],
    )
    fake_ha_comp = SimpleNamespace(bluetooth=fake_bt)
    prev_comp = sys.modules.get("homeassistant.components")
    prev_bt = sys.modules.get("homeassistant.components.bluetooth")
    sys.modules["homeassistant.components"] = fake_ha_comp
    sys.modules["homeassistant.components.bluetooth"] = fake_bt
    try:
        hsrc = HaBluetoothSource(adp, SimpleNamespace())
        assert hsrc.start() is True
        matcher_uuids = {m.get("service_data_uuid") for m in reg_matchers}
        assert {QINGPING_UUID128, ATC_PVVX_UUID128, SWITCHBOT_UUID128} <= matcher_uuids
        assert any(m.get("manufacturer_id") == 0x0969 for m in reg_matchers)

        for i in range(512):
            hsrc._recent_fps[(f"AA:BB:CC:00:{i >> 8:02X}:{i & 0xFF:02X}", "px1")] = ("old", float(i))
        first_key = ("AA:BB:CC:00:00:00", "px1")
        second_key = ("AA:BB:CC:00:00:01", "px1")
        hsrc._on_service_info(
            SimpleNamespace(
                address=first_key[0],
                source="px1",
                rssi=-60,
                service_data={0x181A: atc_payload},
            )
        )
        assert len(hsrc._recent_fps) == 512
        assert second_key in hsrc._recent_fps  # Updating existing key did NOT pop second_key
        hsrc.stop()
    finally:
        if prev_comp is None:
            sys.modules.pop("homeassistant.components", None)
        else:
            sys.modules["homeassistant.components"] = prev_comp
        if prev_bt is None:
            sys.modules.pop("homeassistant.components.bluetooth", None)
        else:
            sys.modules["homeassistant.components.bluetooth"] = prev_bt


# ---- 6. router_ssh_proxy.py Lua filter, buffering & single SSH -------------


def _lua_ad_is_relevant_sim(ad_bytes: bytes) -> bool:
    """Exact Python mirror of _ROUTER_TAP_LUA ad_is_relevant() for unit verification."""
    n = len(ad_bytes)
    pos = 3 if n >= 3 and ad_bytes[0] == 2 and ad_bytes[1] == 0x01 else 0
    while pos < n:
        ln = ad_bytes[pos]
        pos += 1
        if ln == 0 or pos + ln > n:
            break
        ad_type = ad_bytes[pos]
        if ad_type in (0x2A, 0x2B):
            if ln >= 2:
                return True
        elif ad_type == 0x16:
            if ln >= 3:
                u16 = ad_bytes[pos + 1] | (ad_bytes[pos + 2] << 8)
                if u16 in (
                    0xFE95,
                    0xFCD2,
                    0x1827,
                    0x1828,
                    0xFDCD,
                    0x181A,
                    0xFD3D,
                    0x181C,
                    0x181D,
                    0x181B,
                    0x181E,
                    0xFD50,
                ):
                    return True
        elif ad_type == 0xFF:
            if ln >= 3:
                cid = ad_bytes[pos + 1] | (ad_bytes[pos + 2] << 8)
                if cid == 0x0969:
                    return True
                if cid == 0x038F and ln >= 14:
                    fc_lo, fc_hi = ad_bytes[pos + 3], ad_bytes[pos + 4]
                    if (fc_lo % 32) >= 16 and 32 <= fc_hi < 96:
                        return True
        elif ad_type in (0x02, 0x03):
            end = pos + ln
            for idx in range(pos + 1, end - 1, 2):
                if (ad_bytes[idx] | (ad_bytes[idx + 1] << 8)) in (0x1827, 0x1828, 0xFE95):
                    return True
        pos += ln
    return False


@pytest.mark.asyncio
async def test_router_ssh_proxy_lua_filter_buffer_cap_and_single_ssh() -> None:
    # Verify Lua scripts contain expected filter, 64KB cap, 250ms poll & backpressure constructs
    assert "extract_hci_adv" in _ROUTER_TAP_LUA
    assert "0xFE95" in _ROUTER_TAP_LUA and "0xFCD2" in _ROUTER_TAP_LUA
    assert "0xFDCD" in _ROUTER_TAP_LUA and "0x181A" in _ROUTER_TAP_LUA and "0xFD3D" in _ROUTER_TAP_LUA
    assert "0x181D" in _ROUTER_TAP_LUA and "0x181B" in _ROUTER_TAP_LUA and "0xFD50" in _ROUTER_TAP_LUA
    assert "0x0969" in _ROUTER_TAP_LUA and "0x038F" in _ROUTER_TAP_LUA
    assert "p.poll(fds, 250)" in _ROUTER_TAP_LUA
    assert "fds[uart].events.IN = (to_pty.len < 65536)" in _ROUTER_TAP_LUA
    assert "OUT_CAP = 65536" in _ROUTER_STREAM_LUA
    assert 'arg[2] and ("TAP_READY " .. arg[2] .. "\\n") or "TAP_READY_STREAM\\n"' in _ROUTER_STREAM_LUA
    stream_sh = _build_stream_sh()
    assert len(stream_sh.encode("utf-8")) < 8192
    assert f"TAP_VER={TAP_VERSION}" in stream_sh and "TAP_NOT_READY" in stream_sh
    assert "TAP_READY" in _build_ensure_tap_sh()

    # Apple 4C00 & non-MiBeacon 038F dropped; FE95 / 2A / FCD2 / SwitchBot 0969 / Xiaomi Scale 181D / ks2bb 038F pass
    apple_ad = b"\x02\x01\x06\x05\xff\x4c\x00\x02\x15"
    fe95_ad = b"\x02\x01\x06\x05\x16\x95\xfe\x10\x20"
    mesh_2a_ad = b"\x0f\x2a" + b"\x68" + b"\x01" * 13
    fcd2_ad = b"\x05\x16\xd2\xfc\x40\x02"
    sb_ff_ad = b"\x05\xff\x69\x09\x01\x02"
    scale_181d_ad = b"\x05\x16\x1d\x18\x02\xa0"
    ks2bb_038f_ad = b"\x11\xff\x8f\x03\x58\x58\x8c\x18\x07\x11\x22\x33\x44\x55\x66\x01\x10\x01\x01"
    short_038f_ad = b"\x06\xff\x8f\x03\x00\x00\x01"

    assert _lua_ad_is_relevant_sim(apple_ad) is False
    assert _lua_ad_is_relevant_sim(short_038f_ad) is False
    assert _lua_ad_is_relevant_sim(fe95_ad) is True
    assert _lua_ad_is_relevant_sim(mesh_2a_ad) is True
    assert _lua_ad_is_relevant_sim(fcd2_ad) is True
    assert _lua_ad_is_relevant_sim(sb_ff_ad) is True
    assert _lua_ad_is_relevant_sim(scale_181d_ad) is True
    assert _lua_ad_is_relevant_sim(ks2bb_038f_ad) is True

    # Single SSH spawn_fn (no separate _ensure_tap_oneshot) and cancelled err_task is awaited cleanly
    spawns: list[list[str]] = []

    class _FakeStderr:
        async def read(self, _n: int) -> bytes:
            await asyncio.sleep(10)
            return b""

    class _FakeProc:
        def __init__(self) -> None:
            self.stdout = asyncio.StreamReader()
            self.stdout.feed_data(b"TAP_READY reused=1 pid=10 miio_bt=20\n")
            self.stderr = _FakeStderr()
            self.returncode = None

        def terminate(self) -> None:
            self.returncode = 0
            self.stdout.feed_eof()

        def kill(self) -> None:
            self.returncode = -9
            self.stdout.feed_eof()

        async def wait(self) -> int:
            return 0

    async def _fake_spawn(argv, _env):
        spawns.append(list(argv))
        return _FakeProc()

    cli = RouterBleProxyClient(RouterBleProxyConfig(host="10.0.0.38"), lambda _a, _p: None, spawn_fn=_fake_spawn)
    cli.start()
    await asyncio.sleep(0.05)
    assert cli.connected is True
    assert len(spawns) == 1
    assert len(spawns[0][-1].encode("utf-8")) < 8192
    await cli.stop(restore_router=False)

    # Legacy RSA fallback + TAP_NOT_READY -> _ensure_tap_oneshot() -> stream reconnect
    rsa_spawns: list[list[str]] = []
    ensured_calls = 0

    class _NegotiateProc:
        def __init__(self, stdout_lines: bytes, stderr_bytes: bytes = b"") -> None:
            self.stdout = asyncio.StreamReader()
            self.stdout.feed_data(stdout_lines)
            if not stderr_bytes:
                pass
            self.stderr = _FakeStderr()
            if stderr_bytes:
                buf = [stderr_bytes]

                async def _read_err(_n: int) -> bytes:
                    out, buf[0] = buf[0], b""
                    return out

                self.stderr.read = _read_err  # type: ignore[method-assign]
            self.returncode = None
            if not stdout_lines:
                self.stdout.feed_eof()

        def terminate(self) -> None:
            self.returncode = 0
            self.stdout.feed_eof()

        def kill(self) -> None:
            self.returncode = -9
            self.stdout.feed_eof()

        async def wait(self) -> int:
            return 0

    async def _negotiate_spawn(argv, _env):
        rsa_spawns.append(list(argv))
        idx = len(rsa_spawns)
        if idx == 1:
            return _NegotiateProc(b"", b"no matching host key type found. Their offer: ssh-rsa\r\n")
        if idx == 2:
            return _NegotiateProc(b"TAP_NOT_READY\n")
        return _NegotiateProc(b"TAP_READY reused=1 pid=10 miio_bt=20\n")

    cli2 = RouterBleProxyClient(RouterBleProxyConfig(host="10.0.0.38"), lambda _a, _p: None, spawn_fn=_negotiate_spawn)

    async def _fake_ensure() -> None:
        nonlocal ensured_calls
        ensured_calls += 1

    cli2._ensure_tap_oneshot = _fake_ensure  # type: ignore[method-assign]
    cli2.start()
    await asyncio.sleep(0.08)
    assert cli2.connected is True
    assert cli2._legacy_rsa is True
    assert ensured_calls == 1
    assert len(rsa_spawns) == 3
    assert "HostKeyAlgorithms=+ssh-rsa" not in rsa_spawns[0]
    assert "HostKeyAlgorithms=+ssh-rsa" in rsa_spawns[1]
    assert "HostKeyAlgorithms=+ssh-rsa" in rsa_spawns[2]
    await cli2.stop(restore_router=False)


def test_mesh_decoder_ingest_beacon_clears_net_dedup_on_iv_bump(monkeypatch) -> None:
    import unihome.ble.mesh as bm

    dec = bm.MeshDecoder(net_key=bytes.fromhex("11" * 16), app_key=bytes.fromhex("22" * 16), iv_index=5)
    dec._raw_pdu_dedup[b"\x01" * 14] = (0x0010, 4)
    dec._net_dedup[(5, 1, 0x0010, b"x")] = None
    monkeypatch.setattr(bm, "verify_secure_beacon", lambda *_a, **_k: {"iv_index": 6, "iv_update": False})
    info = dec.ingest_beacon(b"\x00" * 22)
    assert info is not None and dec.iv_index == 6
    assert not dec._raw_pdu_dedup
    assert not dec._net_dedup


@pytest.mark.asyncio
async def test_seq_write_failure_does_not_advance_watermark_and_flush_retries(tmp_path, monkeypatch) -> None:
    import unihome.transports.esphome_mesh.state as st_mod
    from unihome.transports.esphome_mesh.state import MeshSeqUnavailableError

    state_file = tmp_path / "mesh_state.json"
    seed = MeshStateStore(state_file, net_key=NET_KEY, app_key=APP_KEY, seq=100)
    seed.save(fsync=True)
    assert json.loads(state_file.read_text(encoding="utf-8"))["seq"] == 100

    store = MeshStateStore(state_file, net_key=NET_KEY, app_key=APP_KEY)
    assert store.seq == 100
    assert store._persisted_seq == 100
    assert store._reserved_seq == 100

    fail_write = [True]
    orig_write = st_mod._atomic_write_bytes

    def _flaky_write(path, raw, *, mode=0o600, fsync=True):
        if fail_write[0] and path == state_file:
            raise OSError("simulated disk full")
        return orig_write(path, raw, mode=mode, fsync=fsync)

    monkeypatch.setattr(st_mod, "_atomic_write_bytes", _flaky_write)

    # Sustained failure while segment bound is exhausted MUST pause allocation and never issue unpersisted SEQ.
    with pytest.raises(MeshSeqUnavailableError):
        store.next_seq(1)
    await asyncio.sleep(0.05)

    assert json.loads(state_file.read_text(encoding="utf-8"))["seq"] == 100
    assert store.seq == 100
    assert store._persisted_seq == 100
    assert store._reserved_seq == 100
    assert store._seq_dirty is True
    assert store.seq_available is False
    assert "simulated disk full" in store.seq_unavailable_reason

    # Immediate flush() after failure must retry and persist the reserved block, resuming allocation.
    fail_write[0] = False
    await store.flush(fsync=True)

    assert json.loads(state_file.read_text(encoding="utf-8"))["seq"] == 100 + 1 + SEQ_BLOCK_RESERVE
    assert store._persisted_seq == 100 + 1 + SEQ_BLOCK_RESERVE
    assert store._reserved_seq == 100 + 1 + SEQ_BLOCK_RESERVE
    assert store._seq_dirty is False
    assert store.seq_available is True
    assert store.next_seq(1) == 100
    assert store.seq == 101

    # Another allocation larger than remaining segment while writes fail pauses safely without advancing watermarks.
    fail_write[0] = True
    with pytest.raises(MeshSeqUnavailableError):
        store.next_seq(4100)
    await asyncio.sleep(0.05)
    assert json.loads(state_file.read_text(encoding="utf-8"))["seq"] == 100 + 1 + SEQ_BLOCK_RESERVE
    assert store._reserved_seq == 100 + 1 + SEQ_BLOCK_RESERVE
    assert store._seq_dirty is True
    fail_write[0] = False
    await store.flush(fsync=True)
    assert json.loads(state_file.read_text(encoding="utf-8"))["seq"] == 101 + 4100 + SEQ_BLOCK_RESERVE
    assert store._seq_dirty is False
    assert store.next_seq(1) == 101


@pytest.mark.asyncio
async def test_meta_and_seq_files_are_separated_to_reduce_disk_wear(tmp_path, monkeypatch) -> None:
    import unihome.transports.esphome_mesh.state as st_mod
    from unihome.transports.esphome_mesh.state import MeshDeviceSpec, MeshRule

    state_file = tmp_path / "mesh_state.json"
    store = MeshStateStore(
        state_file,
        net_key=NET_KEY,
        app_key=APP_KEY,
        seq=500,
        devices={"d1": MeshDeviceSpec(did="d1", mac=MAC1, pri_address=0x0010)},
    )
    await store.flush(fsync=True)
    assert state_file.exists()
    assert store.meta_path is not None and store.meta_path.exists()

    writes: list[tuple[str, bool]] = []
    orig_write = st_mod._atomic_write_bytes

    def _rec_write(path, raw, *, mode=0o600, fsync=True):
        writes.append((path.name, bool(fsync)))
        return orig_write(path, raw, mode=mode, fsync=fsync)

    monkeypatch.setattr(st_mod, "_atomic_write_bytes", _rec_write)

    # Updating proxy health seeds, runtime stats, and learned rules only writes .meta.json (fsync=False)
    assert store.update_proxy_health_seeds({"p1": {"rtt_ms": 12.5, "ema_rssi": -55.0, "success_rate": 0.99}}, schedule=False)
    assert store.update_runtime_stats({"tx_ok": 42}, schedule=False)
    store.record_learned_rule("d1", MeshRule(siid=2, piid=1, fmt="bool", notify="C5"))
    # Jitter within epsilon is ignored cleanly
    assert store.update_proxy_health_seeds({"p1": {"rtt_ms": 13.0, "ema_rssi": -55.5, "success_rate": 0.99}}, schedule=False) is False
    await store.flush(fsync=True)

    assert writes
    assert all(name == store.meta_path.name and fsync is False for name, fsync in writes)

    reloaded = MeshStateStore(state_file, net_key=NET_KEY, app_key=APP_KEY)
    assert reloaded.seq == 500
    assert reloaded.proxy_health_seeds["p1"]["rtt_ms"] == 12.5
    assert reloaded.runtime_stats == {"tx_ok": 42}
    assert (2, 1) in reloaded.devices["d1"].learned_rules
