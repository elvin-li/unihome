"""Regression tests for UniHome audit slice S12a_tr_mesh."""
from __future__ import annotations



import asyncio
import base64
import contextlib
import json
import struct
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography.exceptions import InvalidTag

from unihome.ble import ad, mesh
from unihome.ble.adapter import BleAdapter
from unihome.core.bus import EventBus
from unihome.core.types import PropKey, PropValue, TransportKind
from unihome.router.router import _is_ambiguous, _is_timeout
from unihome.transports.base import AmbiguousTransportError, TransportError
from unihome.transports.central_mips import protocol as mips_proto
from unihome.transports.central_mips.certs import CertBundle, StaticCertProvider
from unihome.transports.central_mips.ssh_bridge import CentralSshBridge, CentralSshError, CentralSshProbe
from unihome.transports.central_mips.transport import (
    CentralMipsTransport,
    _build_ssl_context_and_pins,
)
from unihome.transports.cloud.api import fold_split_devices, parse_device
from unihome.transports.cloud.mqtt_client import MqttClient as CloudMqttClient
from unihome.transports.cloud.mqtt_transport import CloudMqttTransport, device_topics
from unihome.transports.esphome_mesh import (
    EspHomeMeshTransport,
    EspHomeProxyClient,
    EspHomeProxyPool,
    MeshDeviceSpec,
    MeshRule,
    MeshStateStore,
    NoiseCipherState,
    NoiseNNpsk0Handshake,
    ProxyCandidate,
    create_transport as create_mesh_transport,
)
from unihome.transports.esphome_mesh import transport as esphome_transport_mod
from unihome.transports.esphome_mesh.api import (
    MSG_BLE_CONN_FREE_RESP,
    MSG_BLE_DEVICE_CONN_RESP,
    MSG_BLE_GATT_ERROR_RESP,
    MSG_BLE_GATT_NOTIFY_DATA_RESP,
    MSG_BLE_GATT_SERVICES_DONE,
    MSG_BLE_GATT_SERVICES_REQ,
    MSG_BLE_GATT_SERVICES_RESP,
    MSG_BLE_GATT_WRITE_RESP,
    MSG_BLE_RAW_ADV_RESP,
    MSG_BLE_SCANNER_STATE_RESP,
    MSG_BLE_SUB_ADV_REQ,
    MSG_DEVICE_INFO_REQ,
    MSG_DEVICE_INFO_RESP,
    MSG_HELLO_REQ,
    MSG_HELLO_RESP,
    MSG_LIST_ENTITIES_DONE,
    MSG_LIST_ENTITIES_REQ,
    MSG_LIST_ENTITIES_SERVICE_RESP,
    MSG_PING_REQ,
    MSG_PING_RESP,
    NOISE_CLIENT_HELLO,
    _parse_gatt_descriptor,
    pb_encode_varint,
    pb_field_bytes,
    pb_field_fixed32,
    pb_field_str,
    pb_field_varint,
)
NET = bytes.fromhex("0102030405060708090a0b0c0d0e0f10")
APP = bytes.fromhex("100f0e0d0c0b0a090807060504030201")
# ---------------------------------------------------------------------------
# R1[34] + R1[192] — central_mips set_props/get_props exception chain
# ---------------------------------------------------------------------------


async def test_r1_34_set_props_preserves_ambiguous_and_timeout_chain(monkeypatch) -> None:
    tr = CentralMipsTransport(EventBus(), {"host": "127.0.0.1", "port": 18883})
    tr._mqtt = SimpleNamespace(connected=True)  # type: ignore[assignment]
    tr._devlist_known = False
    tr.state = "connected"

    # Case 1: AmbiguousTransportError from sent timeout
    async def raise_ambig(*_a, **_kw):
        try:
            raise TimeoutError("wire timeout")
        except TimeoutError as exc:
            raise AmbiguousTransportError("set_properties timed out") from exc

    monkeypatch.setattr(tr, "_request", raise_ambig)
    with pytest.raises(AmbiguousTransportError) as exc_info:
        await tr.set_props([PropValue(PropKey("1001", 2, 1), True)])
    assert _is_ambiguous(exc_info.value) is True
    assert _is_timeout(exc_info.value) is True

    # Case 2: Non-ambiguous TransportError with timeout
    async def raise_timeout_tr(*_a, **_kw):
        try:
            raise TimeoutError("pre-send timeout")
        except TimeoutError as exc:
            raise TransportError("set_properties timed out") from exc

    monkeypatch.setattr(tr, "_request", raise_timeout_tr)
    with pytest.raises(TransportError) as exc_info2:
        await tr.set_props([PropValue(PropKey("1001", 2, 1), True)])
    assert not isinstance(exc_info2.value, AmbiguousTransportError)
    assert _is_timeout(exc_info2.value) is True

    # Case 3: Hub returns CODE_HUB_TIMEOUT (-10006) without local exception
    async def return_hub_timeout(*_a, **_kw):
        return {"result": {"code": -10006}}

    monkeypatch.setattr(tr, "_request", return_hub_timeout)
    with pytest.raises(TransportError) as exc_info3:
        await tr.set_props([PropValue(PropKey("1001", 2, 1), True)])
    assert _is_timeout(exc_info3.value) is True

    # Case 4: get_props preserves cause chain
    monkeypatch.setattr(tr, "_request", raise_timeout_tr)
    with pytest.raises(TransportError) as get_exc:
        await tr.get_props([PropKey("1001", 2, 1)])
    assert get_exc.value.__cause__ is not None
    assert _is_timeout(get_exc.value) is True
# ---------------------------------------------------------------------------
# R1[35] + R1[192] — CloudMqttTransport.watch subscribe failure recovery
# ---------------------------------------------------------------------------


async def test_r1_35_cloud_mqtt_watch_subscribe_failure_recovers_on_reconnect() -> None:
    class _FakeClient:
        def __init__(self) -> None:
            self.connected = True
            self._subs: dict[str, int] = {}
            self.subscribe_calls: list[dict[str, int]] = []
            self.fail_next = True

        def add_subscription(self, topic: str, qos: int = 0) -> None:
            self._subs[topic] = qos

        async def subscribe_many(self, subs: dict[str, int]) -> list[int]:
            self.subscribe_calls.append(dict(subs))
            if self.fail_next:
                self.fail_next = False
                raise TimeoutError("suback timeout")
            return [1] * len(subs)

        async def start(self) -> None:
            pass

        async def stop(self) -> None:
            pass

    client = _FakeClient()
    tr = CloudMqttTransport(
        EventBus(),
        oauth=SimpleNamespace(
            client_id="cid",
            endpoints=SimpleNamespace(mqtt_tls=False, mqtt_host="127.0.0.1", mqtt_port=1883),
        ),  # type: ignore[arg-type]
        client_factory=lambda *_a, **_kw: client,
    )
    await tr.watch(["did_a", "did_b"])

    # Subscriptions remain queued in _subs for reconnect, while not falsely marked watched yet.
    for did in ("did_a", "did_b"):
        for t in device_topics(did):
            assert t in client._subs
    assert "did_a" not in tr.watched and "did_b" not in tr.watched

    # Simulate MqttClient._after_connect() + _on_connect() on reconnect:
    await client.subscribe_many(dict(client._subs))
    tr._on_connect()
    assert tr.watched >= {"did_a", "did_b"}
    assert tr.has_push("did_a") is True and tr.has_push("did_b") is True
# ---------------------------------------------------------------------------
# R1[36] — esphome_mesh start() refreshes decoder after state.load()
# ---------------------------------------------------------------------------


async def test_r1_36_esphome_mesh_start_refreshes_decoder_after_state_load(tmp_path: Path) -> None:
    state_path = tmp_path / "mesh_state.json"
    seed = MeshStateStore(state_path, net_key=NET, app_key=APP, iv_index=0)
    seed.load()
    seed.unicast_address = 0x7E99
    seed.update_iv_index(7, persist=False)
    seed.register_device(
        MeshDeviceSpec(
            did="light1",
            mac="AA:BB:CC:DD:EE:01",
            pri_address=0x0040,
            ele_num=1,
            model="yeelink.light.color5",
            category="light",
            learned_rules={(2, 1): MeshRule(2, 1, "bool", 0, "8204")},
        )
    )
    seed.save(fsync=False)

    bus = EventBus()
    adapter = BleAdapter(bus)

    def _keys():
        return {"__mesh__": {"net_key": NET.hex(), "app_key": APP.hex()}}

    tr = create_mesh_transport(
        TransportKind.ESPHOME_MESH,
        bus,
        {"state_path": str(state_path), "adapter": adapter, "key_provider": _keys},
    )
    # create_transport synced keys before state.load() -> stale iv_index=0 / default addr
    assert tr.decoder is not None
    assert tr.decoder.iv_index == 0

    await tr.start()
    try:
        assert tr.decoder is not None
        assert tr.decoder.iv_index == 7
        assert tr.decoder.own_address == 0x7E99
        assert tr.pool.decoder is tr.decoder
        assert "AA:BB:CC:DD:EE:01" in adapter.mesh_macs()
    finally:
        await tr.stop()
# ---------------------------------------------------------------------------
# R1[49] — MeshStateStore lock ordering & rotate_src_addr safety
# ---------------------------------------------------------------------------


async def test_r1_49_mesh_state_lock_order_and_rotate_src_addr(tmp_path: Path, monkeypatch) -> None:
    state_path = tmp_path / "mesh_lock.json"
    store = MeshStateStore(state_path, net_key=NET, app_key=APP, iv_index=1)
    store.load()
    store.save(fsync=False)

    lock_held_during_io: list[bool] = []
    orig_save_seq = MeshStateStore.save_seq
    orig_save_meta = MeshStateStore.save_meta

    def wrapped_save_seq(self, *, fsync: bool = True) -> None:
        lock_held_during_io.append(self._lock._is_owned())  # type: ignore[attr-defined]
        orig_save_seq(self, fsync=fsync)

    def wrapped_save_meta(self, *, fsync: bool = False) -> None:
        lock_held_during_io.append(self._lock._is_owned())  # type: ignore[attr-defined]
        orig_save_meta(self, fsync=fsync)

    monkeypatch.setattr(MeshStateStore, "save_seq", wrapped_save_seq)
    monkeypatch.setattr(MeshStateStore, "save_meta", wrapped_save_meta)

    # Run off-loop in a worker thread so _running_loop() is None (synchronous save paths)
    def _exercise_off_loop() -> None:
        store.ensure_rpl_isolation(persist=True)
        store.apply_startup_stride(persist=True)
        store.update_iv_index(2, persist=True)
        store.update_proxy_health_seeds({"p1": {"rtt_ms": 12.0}}, schedule=True)
        store.update_runtime_stats({"ok": 1}, schedule=True)
        store.register_device(MeshDeviceSpec(did="d1", mac="AA:BB:CC:DD:EE:02", pri_address=0x0020))
        store.record_learned_rule("d1", MeshRule(2, 1, "bool", 0, "8204"))
        store.next_seq(1)

    await asyncio.to_thread(_exercise_off_loop)
    assert lock_held_during_io and not any(lock_held_during_io)

    # Restore original save_seq and verify rotate_src_addr safety inside event loop
    monkeypatch.setattr(MeshStateStore, "save_seq", orig_save_seq)
    monkeypatch.setattr(MeshStateStore, "save_meta", orig_save_meta)
    tr = EspHomeMeshTransport(EventBus(), store)
    prev_addr = store.unicast_address
    fsync_calls: list[bool] = []

    def spy_save_seq(self, *, fsync: bool = True) -> None:
        # Must run on worker thread, never on the event loop thread!
        fsync_calls.append(threading.current_thread() is threading.main_thread())
        orig_save_seq(self, fsync=fsync)

    monkeypatch.setattr(MeshStateStore, "save_seq", spy_save_seq)
    res = tr.rotate_src_addr()
    await store.flush(fsync=False)
    assert store.unicast_address != prev_addr and store.unicast_address != 0
    assert res["unicast_address"] == f"0x{store.unicast_address:04X}"
    assert fsync_calls and not any(fsync_calls)

    # Corrupted state must NOT zero unicast_address
    before_corrupt = store.unicast_address
    store._seq_corrupted = True
    res_bad = tr.rotate_src_addr()
    assert store.unicast_address == before_corrupt
    assert res_bad["unicast_address"] == f"0x{before_corrupt:04X}"
# ---------------------------------------------------------------------------
# R1[60] — SharedProxyAdapter cleanup & alias resolution
# ---------------------------------------------------------------------------


async def test_r1_60_shared_proxy_adapter_cleanup_and_alias_notify() -> None:
    class _SharedClient:
        def __init__(self) -> None:
            self.name = "Friendly Proxy Name"  # differs from node_id alias!
            self._on_gatt_notify: Any = None
            self.ble_connected_addrs = {0x112233445566}
            self.disconnects: list[int] = []

        async def ble_start_notify(self, addr: int, handle: int, *, enable: bool = True, timeout: float = 6.0) -> None:
            pass

        async def ble_disconnect(self, addr: int) -> None:
            self.disconnects.append(addr)

    shared_client = _SharedClient()

    class _FakeMgr:
        def get_client(self, node_id: str) -> Any:
            return shared_client if node_id == "node_1" else None

        def node_health(self, node_id: str) -> dict[str, Any]:
            return {"bluetooth_proxy_feature_flags": 0x07, "ble_slots_free": 2, "name": "Friendly Proxy Name"}

        def subscribe_node_changes(self, cb: Any) -> Any:
            return lambda: None

        def subscribe_advertisements(self, cb: Any) -> Any:
            return lambda: None

        def list_nodes(self) -> list[Any]:
            return [SimpleNamespace(node_id="node_1", host="10.0.0.5", name="Friendly Proxy Name", mac="AA:BB:CC:00:00:01")]

        def node_ids(self) -> list[str]:
            return ["node_1"]

        def add_node_listener(self, cb: Any) -> Any:
            return lambda: None

        def add_ble_adv_listener(self, cb: Any) -> Any:
            return lambda: None

        def device_info(self, node_id: str) -> dict[str, Any]:
            return {"name": "Friendly Proxy Name", "mac_address": "AA:BB:CC:00:00:01"}

    bus = EventBus()
    adapter = BleAdapter(bus)
    state = MeshStateStore(None, net_key=NET, app_key=APP)
    pool = EspHomeProxyPool(adapter, state)
    mgr = _FakeMgr()
    detach = pool.attach_esphome_manager(mgr)
    try:
        sh = pool._clients["node_1"]
        await sh.ble_start_notify(0x112233445566, 0x0012)
        assert shared_client._on_gatt_notify == pool._handle_gatt_notify

        # Verify alias resolution in _handle_gatt_notify when client.name != node_id
        from unihome.transports.esphome_mesh.pool import ActiveGattSession

        sess = ActiveGattSession(
            proxy_key="node_1",
            ble_mac="11:22:33:44:55:66",
            ble_addr_int=0x112233445566,
            mtu=23,
            handle_data_in=0x0011,
            handle_data_out=0x0012,
            connected_at=time.monotonic(),
            rssi=-55,
        )
        pool._sessions["node_1"] = sess
        pool._session = sess
        # Handle=0 empty data should clear session even when called with alias "Friendly Proxy Name"
        pool._handle_gatt_notify("Friendly Proxy Name", 0x112233445566, 0, b"")
        assert "node_1" not in pool._sessions
    finally:
        detach()
        await pool.stop()

    assert shared_client._on_gatt_notify is None
# ---------------------------------------------------------------------------
# R1[70] + R1[192] — _build_ssl_context_and_pins fail-closed on empty/bad CA
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_ca",
    [
        "",
        "   \n  ",
        "not a pem at all",
        "-----BEGIN PUBLIC KEY-----\nMCowBQYDK2VwAyEAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA==\n-----END PUBLIC KEY-----\n",
    ],
)
def test_r1_70_build_ssl_context_and_pins_fails_closed(bad_ca: str) -> None:
    bundle = CertBundle(ca_pem=bad_ca, cert_pem="unused", key_pem="unused")
    with pytest.raises(ValueError, match="no PEM certificate"):
        _build_ssl_context_and_pins(bundle)
# ---------------------------------------------------------------------------
# R1[142] — CentralSshBridge explicit TLS remote_port enforces TLS
# ---------------------------------------------------------------------------


async def test_r1_142_ssh_bridge_explicit_tls_port_enforces_tls() -> None:
    spawned: list[list[str]] = []

    async def fake_spawn(argv, env):
        spawned.append(list(argv))
        return SimpleNamespace(returncode=None, terminate=lambda: None, kill=lambda: None, wait=lambda: asyncio.sleep(0))

    async def fake_wait(host, port, timeout, proc):
        return None

    b_tls = CentralSshBridge(
        {"enabled": True, "host": "10.0.0.2", "mode": "lan_direct", "remote_port": 18883},
        spawn_fn=fake_spawn,
        wait_fn=fake_wait,
    )
    ep = await b_tls.start()
    try:
        assert ep[0] == "127.0.0.1"
        assert b_tls.use_tls is True
        assert b_tls.remote_port == 18883
        assert b_tls.active_mode == "ssh_tunnel"
    finally:
        await b_tls.stop()
# ---------------------------------------------------------------------------
# R1[143] — _async_verify_command catches TransportError without unhandled task err
# ---------------------------------------------------------------------------


async def test_r1_143_verify_command_handles_transport_error_cleanly(monkeypatch) -> None:
    state = MeshStateStore(None, net_key=NET, app_key=APP)
    state.register_device(MeshDeviceSpec(did="d1", mac="AA:BB:CC:DD:EE:03", pri_address=0x0010))
    tr = EspHomeMeshTransport(EventBus(), state, verify_wait_s=0.01)

    async def boom(*_a, **_kw):
        raise TransportError("pdu build failed")

    monkeypatch.setattr(tr, "_prepare_and_build_pdus", boom)
    from unihome.transports.esphome_mesh.transport import _PendingMeshVerify

    pending = _PendingMeshVerify(
        did="d1",
        siid=2,
        piid=1,
        target=True,
        category="light",
        already_waited=True,
    )
    tr._pending_cmd_verify[("d1", 2, 1)] = pending
    await tr._async_verify_command(pending)
    assert ("d1", 2, 1) not in tr._pending_cmd_verify
# ---------------------------------------------------------------------------
# R1[168] — MeshStateStore propagates CancelledError without cancelling shared save
# ---------------------------------------------------------------------------


async def test_r1_168_mesh_state_propagates_cancelled_error(tmp_path: Path) -> None:
    state_path = tmp_path / "mesh_cancel.json"
    store = MeshStateStore(state_path, net_key=NET, app_key=APP)
    store.load()
    store.save(fsync=False)

    gate = asyncio.Event()
    finished = False

    async def slow_save() -> None:
        nonlocal finished
        await gate.wait()
        finished = True

    shared_task = asyncio.create_task(slow_save())
    store._save_task = shared_task

    waiter = asyncio.create_task(store.flush(fsync=False))
    await asyncio.sleep(0.02)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter

    # Shared save task must NOT have been cancelled by the waiter's cancellation
    assert not shared_task.cancelled()
    gate.set()
    await shared_task
    assert finished is True
# ---------------------------------------------------------------------------
# R1[179] — pool.stop() ble_disconnect before closing; same-proxy roam fail notifies
# ---------------------------------------------------------------------------


async def test_r1_179_pool_stop_disconnects_and_roam_fail_notifies() -> None:
    events: list[str] = []

    class _FakeClient:
        def __init__(self) -> None:
            self.connected = True

        async def ble_disconnect(self, addr: int) -> None:
            events.append(f"disconnect:{addr}")

        async def close(self) -> None:
            events.append("close")
            self.connected = False

    from unihome.transports.esphome_mesh.pool import ActiveGattSession

    state = MeshStateStore(None, net_key=NET, app_key=APP)
    disc_calls: list[int] = []
    pool = EspHomeProxyPool(
        BleAdapter(EventBus()),
        state,
        on_gatt_disconnected=lambda: disc_calls.append(1),
    )
    cl = _FakeClient()
    pool._clients["p1"] = cl
    sess = ActiveGattSession(
        proxy_key="p1",
        ble_mac="AA:BB:CC:DD:EE:04",
        ble_addr_int=0xAABBCCDDEE04,
        mtu=23,
        handle_data_in=0x01,
        handle_data_out=0x02,
        connected_at=time.monotonic(),
        rssi=-50,
    )
    pool._sessions["p1"] = sess
    pool._session = sess

    await pool.stop()
    assert events == [f"disconnect:{0xAABBCCDDEE04}", "close"]

    # Same-proxy roam failure when no secondary exists triggers _notify_gatt_disconnected
    pool2 = EspHomeProxyPool(
        BleAdapter(EventBus()),
        state,
        on_gatt_disconnected=lambda: disc_calls.append(2),
    )
    pool2._running = True
    pool2._clients["p1"] = _FakeClient()
    pool2._sessions["p1"] = sess
    pool2._session = sess
    cand = ProxyCandidate("p1", "AA:BB:CC:DD:EE:04", 0xAABBCCDDEE04, -40, 0, time.monotonic())
    pool2._candidates[("p1", "AA:BB:CC:DD:EE:04")] = cand

    async def fail_connect(*_a, **_kw) -> bool:
        return False

    pool2.connect_gatt_candidate = fail_connect  # type: ignore[method-assign]
    pool2.should_roam = lambda *_a, **_kw: True  # type: ignore[method-assign]
    pool2.select_best_candidate = lambda *_a, **_kw: cand  # type: ignore[method-assign]
    pool2._gatt_wake.set()
    task = asyncio.create_task(pool2._gatt_manager_loop())
    await asyncio.sleep(0.05)
    pool2._running = False
    pool2._gatt_wake.set()
    await task
    assert 2 in disc_calls
# ---------------------------------------------------------------------------
# R1[203] — notify_cert_changed wakes _supervise without wait_changed
# ---------------------------------------------------------------------------


async def test_r1_203_notify_cert_changed_wakes_supervise_without_wait_changed() -> None:
    class _NoWaitProvider:
        def __init__(self) -> None:
            self.ready = False

        async def get_certs(self) -> CertBundle:
            if not self.ready:
                from unihome.transports.central_mips.certs import CertsUnavailable

                raise CertsUnavailable("not ready")
            return CertBundle(ca_pem="ca", cert_pem="cert", key_pem="key")

    prov = _NoWaitProvider()
    tr = CentralMipsTransport(
        EventBus(),
        {"host": "127.0.0.1", "port": 18883, "reconnect_min": 0.05, "reconnect_max": 30.0},
        cert_provider=prov,
    )
    connect_attempts = 0
    woken = asyncio.Event()

    async def fake_do_connect(_label: str) -> bool:
        nonlocal connect_attempts
        connect_attempts += 1
        woken.set()
        tr._stopping = True
        return True

    tr._do_connect = fake_do_connect  # type: ignore[method-assign]
    tr.state = "waiting_certs"
    sup = asyncio.create_task(tr._supervise())
    try:
        await asyncio.sleep(0.03)
        assert connect_attempts == 0  # still sleeping for 30s waiting_certs backoff
        prov.ready = True
        tr.notify_cert_changed()
        await asyncio.wait_for(woken.wait(), timeout=1.0)
        assert connect_attempts == 1
    finally:
        tr._stopping = True
        tr._cert_poke.set()
        sup.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await sup
# ---------------------------------------------------------------------------
# R1[215] — bg task exception retrieval & CloudMqttClient.stop cleanup
# ---------------------------------------------------------------------------


async def test_r1_215_bg_tasks_and_cloud_mqtt_stop_cleanup(monkeypatch) -> None:
    # Part 1: _report_auth_failure & _schedule_refresh retrieve task exceptions
    class _AuthFailProv(StaticCertProvider):
        async def report_auth_failure(self) -> None:
            raise RuntimeError("hook boom")

    tr = CentralMipsTransport(
        EventBus(),
        {"host": "127.0.0.1", "port": 18883},
        cert_provider=_AuthFailProv(CertBundle("ca", "c", "k")),
    )
    tr._report_auth_failure()
    await asyncio.sleep(0.02)
    assert not tr._bg_tasks

    async def bad_refresh(_dids: list[str]) -> None:
        raise RuntimeError("refresh boom")

    tr._refresh_changed = bad_refresh  # type: ignore[method-assign]
    tr._schedule_refresh(["1001"])
    await asyncio.sleep(0.25)
    assert tr._refresh_task is None

    # Part 2: CloudMqttClient.stop() cancels _tasks even if super().stop() is cancelled
    mc = CloudMqttClient("127.0.0.1", 1883, client_id="cid")
    pending_deliver = asyncio.create_task(asyncio.sleep(10.0))
    mc._tasks.add(pending_deliver)

    async def cancelled_super_stop(_self) -> None:
        raise asyncio.CancelledError()

    from unihome.net import mqtt as base_mqtt

    monkeypatch.setattr(base_mqtt.MqttClient, "stop", cancelled_super_stop)
    with pytest.raises(asyncio.CancelledError):
        await mc.stop()
    assert pending_deliver.cancelled()
    assert not mc._tasks
# ---------------------------------------------------------------------------
# R1[216] — dead constants removed from esphome_mesh.transport
# ---------------------------------------------------------------------------


def test_r1_216_dead_constants_removed() -> None:
    for name in (
        "_SLEEPY_MESH_CATEGORIES",
        "_MAINS_MESH_SENSOR_MODELS",
        "_MAINS_MODEL_TOKENS",
        "_SLEEPY_MODEL_TOKENS",
    ):
        assert not hasattr(esphome_transport_mod, name)


# ---------------------------------------------------------------------------
# R2[2] — EspHomeProxyClient._read_packet InvalidTag not masked by BufferError
# ---------------------------------------------------------------------------


async def test_r2_2_read_packet_invalid_tag_not_masked_by_buffer_error() -> None:
    for bad_hex in ("010000", "010010" + "00" * 16):
        client = EspHomeProxyClient("127.0.0.1")
        reader = asyncio.StreamReader()
        reader.feed_data(bytes.fromhex(bad_hex))
        reader.feed_eof()
        client._reader = reader
        client._dec_cs = NoiseCipherState(b"\x11" * 32)
        with pytest.raises(InvalidTag):
            await client._read_packet()
        assert len(reader._buffer) == 0


# ---------------------------------------------------------------------------
# R2[14] — UNIHOME_IO_HUB=0 loopback tests (Rust EsphomeStreamCodec & Python Noise)
# ---------------------------------------------------------------------------


async def _run_noise_loopback(monkeypatch, *, force_python_noise: bool) -> None:
    monkeypatch.setenv("UNIHOME_IO_HUB", "0")
    monkeypatch.setenv("UNIHOME_DISABLE_IO_HUB", "1")
    psk = b"\x22" * 32
    psk_b64 = base64.b64encode(psk).decode("ascii")
    received_advs: list[ad.Advertisement] = []

    def _frame(msg_type: int, payload: bytes, enc_cs: Any) -> bytes:
        hdr = struct.pack(">HH", msg_type, len(payload))
        ct = enc_cs.encrypt_with_ad(b"", hdr + payload)
        return bytes((0x01, (len(ct) >> 8) & 0xFF, len(ct) & 0xFF)) + ct

    async def _serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            hello = await reader.readexactly(3)
            assert hello == NOISE_CLIENT_HELLO
            fhdr = await reader.readexactly(3)
            fbody = await reader.readexactly((fhdr[1] << 8) | fhdr[2])
            assert fbody[0] == 0x00
            hs = NoiseNNpsk0Handshake(psk, initiator=False)
            hs.read_message_1(fbody[1:])
            msg2, srv_enc, srv_dec = hs.write_message_2(b"")
            srv_hello = b"\x01server\x00"
            writer.write(bytes((0x01, 0, len(srv_hello))) + srv_hello)
            hs_resp = b"\x00" + msg2
            writer.write(bytes((0x01, 0, len(hs_resp))) + hs_resp)
            await writer.drain()

            while True:
                rh = await reader.readexactly(3)
                ct = await reader.readexactly((rh[1] << 8) | rh[2])
                pt = srv_dec.decrypt_with_ad(b"", ct)
                mtype, _mlen = struct.unpack_from(">HH", pt, 0)
                if mtype == MSG_HELLO_REQ:
                    resp = pb_field_varint(1, 1) + pb_field_varint(2, 10) + pb_field_str(4, "loop_px")
                    pkt = _frame(MSG_HELLO_RESP, resp, srv_enc)
                    # Fragment the first packet to exercise partial-read buffering
                    writer.write(pkt[:5])
                    await writer.drain()
                    await asyncio.sleep(0.01)
                    writer.write(pkt[5:])
                elif mtype == MSG_DEVICE_INFO_REQ:
                    resp = (
                        pb_field_str(2, "loop_px")
                        + pb_field_str(3, "AA:BB:CC:00:00:02")
                        + pb_field_str(4, "2026.9.0")
                        + pb_field_varint(15, 0x07)
                    )
                    writer.write(_frame(MSG_DEVICE_INFO_RESP, resp, srv_enc))
                elif mtype == MSG_LIST_ENTITIES_REQ:
                    svc = pb_field_str(1, "send_mesh_pdu") + pb_field_fixed32(2, 0x11112222)
                    writer.write(_frame(MSG_LIST_ENTITIES_SERVICE_RESP, svc, srv_enc))
                    writer.write(_frame(MSG_LIST_ENTITIES_DONE, b"", srv_enc))
                elif mtype == MSG_BLE_SUB_ADV_REQ:
                    raw_adv = ad.build_service_data_ad(0x1828, b"\x00" + mesh.k3(NET))
                    item = pb_field_varint(1, 0xA4C138112233) + pb_field_varint(2, 100) + pb_field_bytes(4, raw_adv)
                    writer.write(_frame(MSG_BLE_RAW_ADV_RESP, pb_field_bytes(1, item), srv_enc))
                elif mtype == MSG_BLE_GATT_SERVICES_REQ:
                    desc_pb = pb_field_varint(3, 0x2902) + pb_field_varint(2, 0x0013)
                    chr_pb = (
                        pb_field_varint(5, 0x2A00)
                        + pb_field_varint(2, 0x0012)
                        + pb_field_varint(3, 0x10)
                        + pb_field_bytes(4, desc_pb)
                    )
                    svc_pb = pb_field_varint(4, 0x1828) + pb_field_varint(2, 0x0010) + pb_field_bytes(3, chr_pb)
                    writer.write(_frame(MSG_BLE_GATT_SERVICES_RESP, pb_field_varint(1, 0x1122) + pb_field_bytes(2, svc_pb), srv_enc))
                    writer.write(_frame(MSG_BLE_GATT_SERVICES_DONE, pb_field_varint(1, 0x1122), srv_enc))
                elif mtype == MSG_PING_REQ:
                    writer.write(_frame(MSG_PING_RESP, b"", srv_enc))
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionResetError):
            pass
        finally:
            writer.close()

    srv = await asyncio.start_server(_serve, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]

    if force_python_noise:
        orig_open = asyncio.open_connection

        class _NoReadReader:
            def __init__(self, inner: asyncio.StreamReader) -> None:
                self._inner = inner

            async def readexactly(self, n: int) -> bytes:
                return await self._inner.readexactly(n)

            @property
            def _buffer(self) -> bytearray:
                return self._inner._buffer

            @property
            def _eof(self) -> bool:
                return self._inner._eof

            @property
            def _exception(self) -> BaseException | None:
                return self._inner._exception

            async def _wait_for_data(self, func_name: str) -> None:
                await self._inner._wait_for_data(func_name)

            def _maybe_resume_transport(self) -> None:
                self._inner._maybe_resume_transport()

        async def open_no_read(host: str, p: int):
            r, w = await orig_open(host, p)
            return _NoReadReader(r), w

        monkeypatch.setattr(asyncio, "open_connection", open_no_read)

    client = EspHomeProxyClient(
        "127.0.0.1",
        port,
        noise_psk=psk_b64,
        on_raw_adv=lambda _n, adv: received_advs.append(adv),
    )
    try:
        info = await client.connect(timeout=12.0)
        assert info.name == "loop_px"
        assert client._native_conn_id == 0
        if force_python_noise:
            assert client._codec is None and client._dec_cs is not None
        else:
            assert client._codec is not None and client._codec.is_ready()
        await client.subscribe_bluetooth()
        for _ in range(30):
            if received_advs:
                break
            await asyncio.sleep(0.02)
        assert len(received_advs) == 1
        svcs = await client.ble_get_services(0x1122, timeout=3.0)
        assert len(svcs) == 1 and len(svcs[0].characteristics) == 1
    finally:
        await client.close()
        srv.close()
        await srv.wait_closed()


async def test_r2_14_esphome_non_io_hub_loopback_rust_and_python_noise(monkeypatch) -> None:
    await _run_noise_loopback(monkeypatch, force_python_noise=False)
    await _run_noise_loopback(monkeypatch, force_python_noise=True)

    # Plaintext multi-byte varint _read_packet + _parse_gatt_descriptor + _ping_loop timeout
    c = EspHomeProxyClient("127.0.0.1")
    reader = asyncio.StreamReader()
    big_payload = b"\xab" * 200
    pkt = b"\x00" + pb_encode_varint(len(big_payload)) + pb_encode_varint(300) + big_payload
    reader.feed_data(pkt)
    reader.feed_eof()
    c._reader = reader
    mtype, pl = await c._read_packet()
    assert mtype == 300 and pl == big_payload

    desc = _parse_gatt_descriptor(pb_field_varint(3, 0x2902) + pb_field_varint(2, 42))
    assert desc.handle == 42 and desc.uuid.startswith("00002902-")

    # _ping_loop timeout disconnect
    disc_reasons: list[str] = []
    c2 = EspHomeProxyClient("127.0.0.1", on_disconnect=lambda _n, r: disc_reasons.append(r))
    c2._connected = True
    c2._effective_ping_timing = lambda: (0.01, 0.02)  # type: ignore[method-assign]

    async def timeout_req(*_a, **_kw):
        raise TimeoutError("no pong")

    c2._request_one = timeout_req  # type: ignore[method-assign]
    await c2._ping_loop(c2._session_gen)
    assert disc_reasons and "ping timeout" in disc_reasons[0]


# ---------------------------------------------------------------------------
# R2[28] — EspHomeProxyClient._dispatch_packet skips malformed frames
# ---------------------------------------------------------------------------


def test_r2_28_esphome_dispatch_packet_skips_malformed_frames(caplog) -> None:
    client = EspHomeProxyClient("127.0.0.1")
    client._connected = True
    bad_payload = bytes.fromhex("00")  # truncated protobuf varint
    for msg_type in (
        MSG_BLE_RAW_ADV_RESP,
        MSG_BLE_GATT_NOTIFY_DATA_RESP,
        MSG_LIST_ENTITIES_SERVICE_RESP,
        MSG_BLE_SCANNER_STATE_RESP,
        MSG_BLE_CONN_FREE_RESP,
        MSG_BLE_DEVICE_CONN_RESP,
        MSG_BLE_GATT_SERVICES_RESP,
        MSG_BLE_GATT_SERVICES_DONE,
        MSG_BLE_GATT_WRITE_RESP,
        MSG_BLE_GATT_ERROR_RESP,
    ):
        client._dispatch_packet(msg_type, bad_payload)
    assert client._connected is True
    # Valid service frame still dispatches cleanly afterwards
    client._dispatch_packet(
        MSG_LIST_ENTITIES_SERVICE_RESP,
        pb_field_str(1, "send_mesh_pdu") + pb_field_fixed32(2, 0x1234),
    )
    assert "send_mesh_pdu" in client.services


# ---------------------------------------------------------------------------
# R2[50] — CentralMipsTransport._probe_ssh_upgrade coverage
# ---------------------------------------------------------------------------


async def test_r2_50_central_mips_probe_ssh_upgrade(monkeypatch) -> None:
    # 1. Disabled / missing host / existing bridge
    tr_disabled = CentralMipsTransport(EventBus(), {"host": "127.0.0.1"})
    assert await tr_disabled._probe_ssh_upgrade() is False

    tr_no_host = CentralMipsTransport(EventBus(), {"ssh": {"enabled": True, "host": ""}})
    assert await tr_no_host._probe_ssh_upgrade() is False

    # 2. _ssh_bridge_factory success and failure
    stopped: list[int] = []

    class _OkBridge:
        def __init__(self, cfg):
            pass

        async def start(self):
            return ("127.0.0.1", 18883)

        async def stop(self):
            stopped.append(1)

    tr_fac = CentralMipsTransport(
        EventBus(),
        {"ssh": {"enabled": True, "host": "10.0.0.2"}},
        ssh_bridge_factory=_OkBridge,
    )
    assert await tr_fac._probe_ssh_upgrade() is True
    assert stopped == [1]
    tr_fac._ssh_bridge = object()
    assert await tr_fac._probe_ssh_upgrade() is False

    class _FailBridge:
        def __init__(self, cfg):
            pass

        async def start(self):
            raise CentralSshError("unreachable")

        async def stop(self):
            stopped.append(2)

    tr_fail = CentralMipsTransport(
        EventBus(),
        {"ssh": {"enabled": True, "host": "10.0.0.2"}},
        ssh_bridge_factory=_FailBridge,
    )
    assert await tr_fail._probe_ssh_upgrade() is False
    assert stopped == [1, 2]

    # 3. lan_direct tcp_probe fast path
    import unihome.transports.central_mips.transport as cm_mod

    async def fake_tcp_open(host: str, port: int, timeout: float = 1.0):
        return 1.0 if port == 18889 else None

    monkeypatch.setattr(cm_mod, "tcp_probe", fake_tcp_open)
    tr_lan = CentralMipsTransport(
        EventBus(),
        {"ssh": {"enabled": True, "host": "10.0.0.2", "mode": "lan_direct", "lan_port": 18889}},
    )
    assert await tr_lan._probe_ssh_upgrade() is True
    assert tr_lan._upgraded_ssh_probe is not None
    assert tr_lan._upgraded_ssh_probe.recommended_mode == "lan_direct"

    # 4. SSH port 22 closed -> False
    async def fake_tcp_closed(*_a, **_kw):
        return None

    monkeypatch.setattr(cm_mod, "tcp_probe", fake_tcp_closed)
    tr_ssh = CentralMipsTransport(EventBus(), {"ssh": {"enabled": True, "host": "10.0.0.2"}})
    assert await tr_ssh._probe_ssh_upgrade() is False

    # 5. SSH port 22 open -> probe_central_ssh reachable / unreachable
    async def fake_tcp_ssh(host: str, port: int, timeout: float = 1.0):
        return 1.0 if port == 22 else None

    monkeypatch.setattr(cm_mod, "tcp_probe", fake_tcp_ssh)

    async def fake_probe_ok(_cfg):
        return CentralSshProbe(reachable=True, host="10.0.0.2", local_mips_port=1883, recommended_mode="ssh_tunnel")

    monkeypatch.setattr(cm_mod, "probe_central_ssh", fake_probe_ok)
    assert await tr_ssh._probe_ssh_upgrade() is True
    assert tr_ssh._upgraded_ssh_probe is not None

    async def fake_probe_fail(_cfg):
        return CentralSshProbe(reachable=False, host="10.0.0.2", error="refused")

    monkeypatch.setattr(cm_mod, "probe_central_ssh", fake_probe_fail)
    assert await tr_ssh._probe_ssh_upgrade() is False


# ---------------------------------------------------------------------------
# R2[52] — fold_split_devices huge digit suffix guard
# ---------------------------------------------------------------------------


def test_r2_52_cloud_fold_split_devices_huge_digit_suffix() -> None:
    huge_did = "1.s" + "9" * 4301
    devs = [
        parse_device({"did": "1", "model": "m", "name": "Parent"}),
        parse_device({"did": "1.s2", "model": "m", "name": "Ch2"}),
        parse_device({"did": huge_did, "model": "m", "name": "Huge"}),
    ]
    folded = fold_split_devices(devs)
    by_did = {d.did: d for d in folded}
    assert "1" in by_did and by_did["1"].extra["split_names"] == {2: "Ch2"}
    assert "1.s2" not in by_did
    assert huge_did in by_did


# ---------------------------------------------------------------------------
# DUP[3] — central_mips protocol bytearray inputs
# ---------------------------------------------------------------------------


def test_dup_3_central_mips_protocol_bytearray() -> None:
    assert mips_proto.unpack_frame(bytearray.fromhex("00")) is None
    raw = mips_proto.pack_frame(99, json.dumps({"id": 99, "result": {"ok": True}}))
    fr = mips_proto.unpack_frame(bytearray(raw))
    assert fr is not None and fr.mid == 99
    rep = mips_proto.decode_reply(bytearray(raw))
    assert rep == (99, {"id": 99, "result": {"ok": True}})
