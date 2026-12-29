"""Red-first regression tests for Gemini review items U1 (SEQ durability) and P1-A (proxy pool generation)."""
from __future__ import annotations

import asyncio
import dataclasses
import json
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from unihome.ble.adapter import BleAdapter
from unihome.core.bus import EventBus
from unihome.core.types import PropKey, PropValue
from unihome.transports.base import TransportError
from unihome.transports.esphome_mesh import pool as poolmod, state as statemod
from unihome.transports.esphome_mesh.pool import ActiveGattSession, EspHomeProxyPool, ProxyConfig
from unihome.transports.esphome_mesh.state import SEQ_BLOCK_RESERVE, MeshDeviceSpec, MeshStateStore
from unihome.transports.esphome_mesh.transport import EspHomeMeshTransport

NET_KEY = bytes([1]) * 16
APP_KEY = bytes([2]) * 16


async def _boot_store(path: Path) -> MeshStateStore:
    s = MeshStateStore(path, net_key=NET_KEY, app_key=APP_KEY)
    s.ensure_rpl_isolation(persist=False)
    s.apply_startup_stride(persist=False)
    if s._dirty:
        await s.flush(fsync=True)
    return s


@pytest.mark.asyncio
async def test_u1_sustained_write_failure_pauses_allocation_and_prevents_restart_overlap(tmp_path: Path) -> None:
    """Reproduces disk_restart.py: exhausted segment + write failure must pause SEQ allocation."""
    path = tmp_path / "test.json"
    s = await _boot_store(path)
    used: list[int] = []

    with patch.object(statemod, "_atomic_write_bytes", side_effect=OSError("simulated")):
        for _ in range(70):
            try:
                used.append(s.next_seq())
            except RuntimeError:
                if s._save_task:
                    await asyncio.gather(s._save_task, return_exceptions=True)
                break
            if s._save_task:
                await asyncio.gather(s._save_task, return_exceptions=True)

        assert not s.seq_available
        assert s.seq_unavailable_reason
        with pytest.raises(RuntimeError):
            s.next_seq()

    # Restart after abrupt stop must never allocate any previously issued SEQ under same (net_key, src, iv).
    restarted = await _boot_store(path)
    assert (s.unicast_address, s.iv_index) == (restarted.unicast_address, restarted.iv_index)
    assert restarted.seq not in used

    # Mid-segment test: pre-reserve segment -> 200 allocations within reserved window must do 0 writes.
    writes = 0
    orig_write = statemod._atomic_write_bytes

    def _count_write(p: Path, raw: bytes, *, mode: int = 0o600, fsync: bool = True) -> None:
        nonlocal writes
        if p == path:
            writes += 1
        return orig_write(p, raw, mode=mode, fsync=fsync)

    await restarted.ensure_seq_reserved(1, fsync=True)
    writes_before = writes
    mid_used: set[int] = set()
    with patch.object(statemod, "_atomic_write_bytes", side_effect=_count_write):
        for _ in range(200):
            mid_used.add(restarted.next_seq())
    assert writes == writes_before

    # Drain to exact segment upper bound, then fail renewal writes -> must pause & restart cleanly without overlap.
    restarted.seq = restarted._reserved_seq
    with patch.object(statemod, "_atomic_write_bytes", side_effect=OSError("disk full")):
        with pytest.raises(RuntimeError):
            restarted.next_seq()
        assert not restarted.seq_available
        assert "disk full" in restarted.seq_unavailable_reason.lower() or restarted.seq_unavailable_reason

    after_fail_boot = await _boot_store(path)
    assert (restarted.unicast_address, restarted.iv_index) == (
        after_fail_boot.unicast_address,
        after_fail_boot.iv_index,
    )
    assert after_fail_boot.seq not in mid_used
    assert after_fail_boot.seq > max(mid_used)

    # Recovery after disk clears resumes allocation.
    await restarted.ensure_seq_reserved(1, fsync=True)
    assert restarted.seq_available is True
    assert restarted.seq_unavailable_reason == ""
    resumed = restarted.next_seq()
    assert resumed not in mid_used


@pytest.mark.asyncio
async def test_u1_corrupted_seq_file_with_intact_meta_fails_closed_and_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reproduces uni_corrupt.py: intact .meta.json must never mask a corrupted critical SEQ file."""
    p = tmp_path / "demo.json"
    kw = {"net_key": NET_KEY, "app_key": APP_KEY, "unicast_address": 420, "iv_index": 2}
    old = MeshStateStore(p, seq=800, **kw)
    old.save(fsync=True)
    old.runtime_stats = {"test": 1}
    old.save_meta(fsync=True)
    assert old.meta_path is not None and old.meta_path.exists()

    # Corrupt ONLY the critical SEQ file while keeping .meta.json valid. Moving the file aside
    # fails here, so the store must stay fail-closed (P201 recovery is covered separately).
    p.write_bytes(b"{")
    monkeypatch.setattr(MeshStateStore, "_quarantine_corrupt_seq_file", lambda self: None)
    recovered = MeshStateStore(p, **kw)
    recovered.ensure_rpl_isolation(persist=False)
    recovered.apply_startup_stride(persist=False)
    await recovered.flush(fsync=True)

    assert recovered._loaded is False
    assert recovered.seq_corrupted is True
    assert recovered.seq_available is False
    assert recovered.seq_unavailable_reason
    assert p.read_bytes() == b"{"
    with pytest.raises(RuntimeError):
        recovered.next_seq()

    # Transport exposes unavailability and refuses RF transmission when SEQ state is corrupted.
    recovered.devices["d1"] = MeshDeviceSpec(did="d1", mac="AA:BB:CC:11:22:33", pri_address=0x0010)
    tr = EspHomeMeshTransport(EventBus(), recovered)
    try:
        assert tr.can_reach("d1") is False
        stats = tr.verify_stats()
        assert stats["seq_available"] is False
        assert stats["seq_unavailable_reason"]
        with pytest.raises(TransportError):
            await tr.get_props([PropKey("d1", 2, 1)])
        with pytest.raises(TransportError):
            await tr.set_props([PropValue(PropKey("d1", 2, 1), True)])
    finally:
        await tr.stop()

    # Corrupted file stays intact after transport stop too!
    assert p.read_bytes() == b"{"

    # Trusted explicit recovery restores operation cleanly.
    recovered.recover_corrupted_state(seq=900, persist=True)
    assert recovered.seq_corrupted is False
    assert recovered.seq_available is True
    assert recovered.next_seq() == 900
    assert json.loads(p.read_text(encoding="utf-8"))["seq"] >= 901

    # Legacy schema-1 single file without .meta.json migrates cleanly preserving seq & devices.
    legacy_path = tmp_path / "legacy.json"
    legacy_path.write_text(
        json.dumps(
            {
                "iv_index": 5,
                "iv_update_in_progress": False,
                "unicast_address": 420,
                "seq": 1200,
                "devices": [{"did": "m1", "mac": "AA:BB:CC:00:00:01", "pri_address": 16}],
                "proxy_health_seeds": {"px1": {"rtt_ms": 12.0, "ema_rssi": -55.0, "success_rate": 0.9}},
            }
        ),
        encoding="utf-8",
    )
    migrated = MeshStateStore(legacy_path, net_key=NET_KEY, app_key=APP_KEY)
    assert migrated._loaded is True
    assert migrated.seq == 1200
    assert migrated.iv_index == 5
    assert "m1" in migrated.devices
    await migrated.flush(fsync=True)
    assert migrated.meta_path is not None and migrated.meta_path.exists()
    assert json.loads(legacy_path.read_text(encoding="utf-8"))["schema"] == 2
    assert json.loads(legacy_path.read_text(encoding="utf-8"))["seq"] == 1200


@pytest.mark.asyncio
async def test_u1_transient_write_failure_recovers_on_flush(tmp_path: Path) -> None:
    """Reproduces ucheck.py: single write failure leaves dirty flag & old file seq; flush retries cleanly."""
    path = tmp_path / "synthetic.json"
    s = MeshStateStore(path, net_key=bytes(16), app_key=bytes(16), seq=100)
    s.save(fsync=True)

    with patch.object(statemod, "_atomic_write_bytes", side_effect=OSError("simulated")):
        with pytest.raises(RuntimeError):
            s.next_seq()
        if s._save_task:
            await asyncio.gather(s._save_task, return_exceptions=True)
        assert s._dirty is True
        assert s._persisted_seq == 100
        assert json.loads(path.read_text(encoding="utf-8"))["seq"] == 100

    await s.flush(fsync=True)
    assert s._dirty is False
    assert json.loads(path.read_text(encoding="utf-8"))["seq"] >= 100 + SEQ_BLOCK_RESERVE
    assert s.next_seq() == 100


@pytest.mark.asyncio
async def test_p1a_equivalent_config_reuses_task_and_reconnects(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reproduces proxy9.py part 1 using Events: equivalent config keeps task alive & reconnects."""
    orig_cb = poolmod.ConnectionBackoff
    orig_pcb = poolmod.ProxyCircuitBreaker
    monkeypatch.setattr(
        poolmod,
        "ConnectionBackoff",
        lambda *_a, **_kw: orig_cb(0.01, 0.02, spread=0.0, settle_s=0.01),
    )
    monkeypatch.setattr(
        poolmod,
        "ProxyCircuitBreaker",
        lambda: orig_pcb(cooldown=0.01, max_cooldown=0.02),
    )
    connected_count = 0
    reconnected_ev = asyncio.Event()
    first_conn_ev = asyncio.Event()

    class _Client:
        def __init__(self, *a, **kw) -> None:
            self.connected = False
            self.name = "fixture"
            self.rtt_ms = 1.0
            self._on_disconnect = kw.get("on_disconnect")

        async def connect(self, timeout: float = 10.0) -> None:
            nonlocal connected_count
            connected_count += 1
            self.connected = True
            if connected_count == 1:
                first_conn_ev.set()
            else:
                reconnected_ev.set()

        async def subscribe_bluetooth(self) -> None:
            pass

        async def close(self) -> None:
            self.connected = False

    pool = EspHomeProxyPool(BleAdapter(EventBus()), MeshStateStore(None))
    cfg = ProxyConfig(host="sample.invalid")
    key = cfg.key
    with patch.object(poolmod, "EspHomeProxyClient", _Client):
        pool.set_proxies([cfg])
        await pool.start()
        try:
            await asyncio.wait_for(first_conn_ev.wait(), timeout=2.0)
            cl = pool._clients[key]
            assert cl.connected
            t = pool._tasks[key]
            pool.set_proxies([dataclasses.replace(cfg)])
            assert pool._configs[key] is cfg
            assert pool._tasks[key] is t
            cl.connected = False
            cl._on_disconnect("sample", "disconnect")
            await asyncio.wait_for(reconnected_ev.wait(), timeout=3.0)
            assert pool._tasks[key] is t
            assert not t.done()
        finally:
            await pool.stop()


@pytest.mark.asyncio
async def test_p1a_stale_proxy_runner_exit_preserves_replacement_client_and_session() -> None:
    """Reproduces proxy9.py part 2: delayed stale runner must not clear replacement client or session."""
    old_entered = asyncio.Event()
    old_release = asyncio.Event()
    new_connected = asyncio.Event()
    gen_seen = 0

    class _DelayedClient:
        def __init__(self, *a, **kw) -> None:
            nonlocal gen_seen
            gen_seen += 1
            self.idx = gen_seen
            self.connected = False
            self.name = "fixture"
            self.rtt_ms = 1.0

        async def connect(self, timeout: float = 10.0) -> None:
            if self.idx == 1:
                old_entered.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    await old_release.wait()
                    raise
            self.connected = True
            new_connected.set()

        async def subscribe_bluetooth(self) -> None:
            pass

        async def close(self) -> None:
            self.connected = False

    pool = EspHomeProxyPool(BleAdapter(EventBus()), MeshStateStore(None))
    cfg = ProxyConfig(host="sample.invalid")
    key = cfg.key
    with patch.object(poolmod, "EspHomeProxyClient", _DelayedClient):
        pool.set_proxies([cfg])
        await pool.start()
        try:
            await asyncio.wait_for(old_entered.wait(), timeout=2.0)
            old_task = pool._tasks[key]
            pool.set_proxies([dataclasses.replace(cfg, noise_psk="changed-fixture")])
            await asyncio.wait_for(new_connected.wait(), timeout=2.0)
            new_client = pool._clients[key]
            assert new_client.connected
            assert pool._tasks[key] is not old_task
            assert len(pool._tasks) == 1

            sess = ActiveGattSession(key, "01:02:03:04:05:06", 1, 23, 1, 2, time.monotonic())
            pool._sessions[key] = sess
            pool._session = sess
            pool._primary_key = key

            old_release.set()
            await asyncio.wait_for(old_task, timeout=2.0)

            assert pool._clients.get(key) is new_client and new_client.connected
            assert pool._sessions.get(key) is sess
            assert pool._session is sess
            assert pool._primary_key == key
        finally:
            old_release.set()
            await pool.stop()


@pytest.mark.asyncio
async def test_p1a_rapid_refreshes_disconnect_recovery_and_unload(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify rapid refreshes, stale exits, current-gen disconnect session clear, and clean unload."""
    orig_cb = poolmod.ConnectionBackoff
    orig_pcb = poolmod.ProxyCircuitBreaker
    monkeypatch.setattr(
        poolmod,
        "ConnectionBackoff",
        lambda *_a, **_kw: orig_cb(0.01, 0.02, spread=0.0, settle_s=0.01),
    )
    monkeypatch.setattr(
        poolmod,
        "ProxyCircuitBreaker",
        lambda: orig_pcb(cooldown=0.01, max_cooldown=0.02),
    )
    gate_by_psk: dict[str, asyncio.Event] = {
        "psk-1": asyncio.Event(),
        "psk-2": asyncio.Event(),
    }
    entered_by_psk: dict[str, asyncio.Event] = {
        "psk-1": asyncio.Event(),
        "psk-2": asyncio.Event(),
        "psk-3": asyncio.Event(),
    }
    reconnected_3 = asyncio.Event()
    conn3_count = 0

    class _SeqClient:
        def __init__(self, *a, **kw) -> None:
            self.psk = kw.get("noise_psk", "")
            self.connected = False
            self.name = "fixture"
            self.rtt_ms = 1.0
            self._on_disconnect = kw.get("on_disconnect")

        async def connect(self, timeout: float = 10.0) -> None:
            nonlocal conn3_count
            entered_by_psk[self.psk].set()
            if self.psk in gate_by_psk:
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    await gate_by_psk[self.psk].wait()
                    raise
            self.connected = True
            conn3_count += 1
            if conn3_count >= 2:
                reconnected_3.set()

        async def subscribe_bluetooth(self) -> None:
            pass

        async def close(self) -> None:
            self.connected = False

    pool = EspHomeProxyPool(BleAdapter(EventBus()), MeshStateStore(None))
    base_cfg = ProxyConfig(host="sample.invalid", noise_psk="psk-1")
    key = base_cfg.key
    with patch.object(poolmod, "EspHomeProxyClient", _SeqClient):
        pool.set_proxies([base_cfg])
        await pool.start()
        try:
            await asyncio.wait_for(entered_by_psk["psk-1"].wait(), timeout=2.0)
            t1 = pool._tasks[key]
            pool.set_proxies([dataclasses.replace(base_cfg, noise_psk="psk-2")])
            await asyncio.wait_for(entered_by_psk["psk-2"].wait(), timeout=2.0)
            t2 = pool._tasks[key]
            assert len(pool._tasks) == 1 and t2 is not t1

            pool.set_proxies([dataclasses.replace(base_cfg, noise_psk="psk-3")])
            await asyncio.wait_for(entered_by_psk["psk-3"].wait(), timeout=2.0)
            # Wait until t3 marks client connected.
            for _ in range(50):
                if pool._clients.get(key) and pool._clients[key].connected:
                    break
                await asyncio.sleep(0.01)
            c3 = pool._clients[key]
            assert c3.connected

            sess = ActiveGattSession(key, "01:02:03:04:05:06", 1, 23, 1, 2, time.monotonic())
            pool._sessions[key] = sess
            pool._session = sess
            pool._primary_key = key

            # Release both stale tasks -> c3 & sess must survive.
            gate_by_psk["psk-1"].set()
            gate_by_psk["psk-2"].set()
            await asyncio.wait_for(asyncio.gather(t1, t2), timeout=2.0)
            assert pool._clients.get(key) is c3 and c3.connected
            assert pool._sessions.get(key) is sess

            # Disconnect on CURRENT generation clears its session and triggers reconnect.
            c3.connected = False
            c3._on_disconnect("fixture", "drop")
            await asyncio.wait_for(reconnected_3.wait(), timeout=3.0)
            assert key not in pool._sessions
        finally:
            for ev in gate_by_psk.values():
                ev.set()
            await pool.stop()

    assert pool._clients == {}
    assert pool._sessions == {}
    assert pool._tasks == {}


@pytest.mark.asyncio
async def test_u1_p1a_combo_proxy_refresh_and_seq_write_failure_restart(tmp_path: Path) -> None:
    """Combo test: proxy replacement survives stale exit while SEQ write failure pauses TX safely."""
    path = tmp_path / "combo.json"
    state = MeshStateStore(
        path,
        net_key=NET_KEY,
        app_key=APP_KEY,
        devices={"d1": MeshDeviceSpec(did="d1", mac="AA:BB:CC:00:00:01", pri_address=0x0010)},
    )
    old_entered = asyncio.Event()
    old_release = asyncio.Event()
    new_connected = asyncio.Event()
    idx = 0

    class _ComboClient:
        def __init__(self, *a, **kw) -> None:
            nonlocal idx
            idx += 1
            self.idx = idx
            self.connected = False
            self.supports_adv_tx = True
            self.connections_free = 2
            self.name = "combo"
            self.rtt_ms = 2.0

        async def connect(self, timeout: float = 10.0) -> None:
            if self.idx == 1:
                old_entered.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    await old_release.wait()
                    raise
            self.connected = True
            new_connected.set()

        async def subscribe_bluetooth(self) -> None:
            pass

        async def send_adv_mesh_pdu(self, _pdu: bytes) -> bool:
            return True

        async def close(self) -> None:
            self.connected = False

    cfg = ProxyConfig(host="sample.invalid", noise_psk="old")
    tr = EspHomeMeshTransport(EventBus(), state, proxies=[cfg], ack_timeout_s=0.1, command_verify=False)
    try:
        with patch.object(poolmod, "EspHomeProxyClient", _ComboClient):
            await tr.start()
            await asyncio.wait_for(old_entered.wait(), timeout=2.0)
            old_task = tr.pool._tasks[cfg.key]
            tr.pool.set_proxies([dataclasses.replace(cfg, noise_psk="new")])
            await asyncio.wait_for(new_connected.wait(), timeout=2.0)
            new_client = tr.pool._clients[cfg.key]
            sess = ActiveGattSession(cfg.key, "AA:BB:CC:00:00:01", 1, 23, 1, 2, time.monotonic())
            tr.pool._sessions[cfg.key] = sess
            tr.pool._session = sess
            tr.pool._primary_key = cfg.key
            old_release.set()
            await asyncio.wait_for(old_task, timeout=2.0)

            assert tr.pool._clients.get(cfg.key) is new_client
            assert tr.pool._sessions.get(cfg.key) is sess

            # Exhaust current reserved segment then inject write failure -> TX pauses safely.
            state.seq = state._reserved_seq
            with patch.object(statemod, "_atomic_write_bytes", side_effect=OSError("io fail")):
                with pytest.raises(TransportError):
                    await tr.get_props([PropKey("d1", 2, 1)])
                assert tr.can_reach("d1") is False
                assert tr.verify_stats()["seq_available"] is False
    finally:
        old_release.set()
        await tr.stop()


def test_shared_proxy_adapter_properties_zero_slots_and_io_hub_rssi_snapshot() -> None:
    """Verify SharedProxyAdapter exposes limits/zero-slots cleanly and SmartCoreIoHub records RSSI pre-dedup."""
    from types import SimpleNamespace
    from unihome.core.native import get_native_core
    from unihome.transports.esphome_mesh.pool import SharedProxyAdapter

    client = SimpleNamespace(
        device_info_obj=SimpleNamespace(name="p1"),
        supports_active_ble=True,
        connections_free=0,
        connections_limit=3,
        subscription_confirmed=True,
        subscription_conflict=False,
        scanner_state="running",
        scanner_mode="passive",
        host="192.168.1.50",
        port=6053,
        rtt_ms=12.4,
    )
    mgr = SimpleNamespace(
        get_client=lambda _name: client,
        ble_connections_free=lambda _name: 0,
        node_health=lambda _name: {"ble_slots_free": 0, "ble_slots_limit": 3, "host": "192.168.1.50", "port": 6053},
        ble_feature_flags=lambda _name: 0x02,
        has_service=lambda _n, _s: True,
        list_services=lambda _n: ["send_mesh_pdu"],
    )
    sa = SharedProxyAdapter(mgr, "p1", lambda *_a: None)
    assert sa.connections_free == 0
    assert sa.connections_limit == 3
    assert sa.supports_active_ble is True
    assert sa.supports_active_connections is True
    assert sa.device_info_obj is client.device_info_obj
    assert sa.subscription_confirmed is True
    assert sa.scanner_state == "running"
    assert sa.scanner_mode == "passive"
    assert sa.host == "192.168.1.50" and sa.port == 6053
    assert sa.rtt_ms == pytest.approx(12.4)

    pool = EspHomeProxyPool(BleAdapter(EventBus()), MeshStateStore())
    assert pool.is_excluded_source("Core Bluetooth") is True
    staggered = pool.coalesce_stagger_batch([("d1", "b", 10, "ble", "g1"), ("d1", "b", 80, "ble", "g1")], now_ms=1000)
    assert len(staggered) == 1 and staggered[0]["value"] == 80

    hub = get_native_core().SmartCoreIoHub(None, 1500, 10)
    try:
        hub.set_allow_discovery_ads(True)
        # MiBeacon 0xFE95 payload accepted once, duplicate external observation still updates RSSI
        mibeacon = bytes([0x09, 0x16, 0x95, 0xFE, 0x50, 0x30, 0x01, 0x00, 0x00, 0x01])
        assert hub.ingest_external_ble(1, 0x112233445566, -58, mibeacon) is True
        assert hub.ingest_external_ble(1, 0x112233445566, -58, mibeacon) is False
        snap = hub.rssi_snapshot(60_000)
        assert any(mac == 0x112233445566 and -60.0 < rssi < -55.0 and count == 2 for mac, _sid, rssi, _age, count in snap)
    finally:
        hub.shutdown()


@pytest.mark.asyncio
async def test_meta_cap_boundary_and_corrupt_meta_write_protection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Metadata exact cap loads cleanly; +1 byte or corrupt JSON is preserved read-only on flush."""
    import unihome.transports.esphome_mesh.state as state_mod

    p = tmp_path / "mesh_meta_cap.json"
    st = MeshStateStore(
        p,
        seq=500,
        net_key=NET_KEY,
        app_key=APP_KEY,
        unicast_address=420,
        iv_index=2,
        devices={"d1": MeshDeviceSpec(did="d1", mac="AA:BB:CC:11:22:33", pri_address=0x0010)},
    )
    st.save(fsync=True)
    assert st.meta_path is not None
    raw_bytes = st.meta_path.read_bytes()

    # Exact cap loads cleanly.
    monkeypatch.setattr(state_mod, "_MAX_META_BYTES", len(raw_bytes))
    exact = MeshStateStore(p, net_key=NET_KEY, app_key=APP_KEY, unicast_address=420, iv_index=2)
    assert exact.meta_corrupted is False
    assert "d1" in exact.devices

    # 1 byte below file size -> oversize -> fail-closed read-only protection across seed update & flush.
    monkeypatch.setattr(state_mod, "_MAX_META_BYTES", len(raw_bytes) - 1)
    over = MeshStateStore(p, net_key=NET_KEY, app_key=APP_KEY, unicast_address=420, iv_index=2)
    assert over.meta_corrupted is True
    assert over.meta_unavailable_reason
    over.update_proxy_health_seeds({"p1": {"rtt_ms": 120}}, schedule=False)
    await over.flush(fsync=False)
    assert st.meta_path.read_bytes() == raw_bytes

    # Corrupt `{` metadata -> meta_corrupted=True and preserved intact.
    st.meta_path.write_bytes(b"{")
    corrupt = MeshStateStore(p, net_key=NET_KEY, app_key=APP_KEY, unicast_address=420, iv_index=2)
    assert corrupt.meta_corrupted is True
    corrupt.update_proxy_health_seeds({"p1": {"rtt_ms": 120}}, schedule=False)
    await corrupt.flush(fsync=False)
    assert st.meta_path.read_bytes() == b"{"
