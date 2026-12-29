"""Regression tests for platform bug fixes and resource cleanup (v0.1.9 audit)."""
from __future__ import annotations

import asyncio
import datetime as dt
import io
import json
import socket
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import urllib.error

import pytest

from unihome.core.bus import DEVICES, EventBus
from unihome.core.types import DeviceInfo, PropKey, PropValue
from unihome.platforms.aqara.lan import AqaraLanConfig, AqaraLanTransport, UdpLanSocket
from unihome.platforms.esphome import EspHomeManager, EspHomeNodeSpec
from unihome.platforms.esphome.updater import _run_exec
from unihome.platforms.haier import HaierLanClient, HaierLanConfig, HaierLanTransport
from unihome.platforms.haier.protocol import MSG_HELLO, MSG_HELLO_ACK, MSG_SET_REQ, MSG_SET_RSP, decode_json_payload, pack_frame, unpack_frame
from unihome.platforms.sgcc import ApiError, SGCCApi, SgccStore, Tariff, smcrypto
from unihome.platforms.sgcc.client import urllib_transport_factory
from unihome.platforms.sgcc.store import atomic_write_json
from unihome.platforms.sgcc.tariff import complete_months, month_status


# ---------------------------------------------------------------------------
# ESPHome
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_esphome_updater_run_exec_kills_proc_on_cancel() -> None:
    killed = False
    waited = False

    started = asyncio.Event()

    class _SlowProc:
        returncode = None

        async def communicate(self):
            started.set()
            await asyncio.Event().wait()      # parked until the task is cancelled
            return b"", b""

        def kill(self) -> None:
            nonlocal killed
            killed = True

        async def wait(self) -> int:
            nonlocal waited
            waited = True
            return -9

    async def fake_exec(*_a, **_kw):
        return _SlowProc()

    with patch("unihome.platforms.esphome.updater.asyncio.create_subprocess_exec", side_effect=fake_exec):
        task = asyncio.create_task(_run_exec(["esphome", "version"], timeout_s=30.0))
        await asyncio.wait_for(started.wait(), 10)    # the process is running and being awaited
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert killed is True and waited is True


@pytest.mark.asyncio
async def test_esphome_manager_unsubs_failed_start_persistent_and_bg_tasks() -> None:
    unsub_calls = 0

    class _UnsubClient:
        connected = True

        async def connect(self, login: bool = True) -> None:
            self.connected = True

        async def disconnect(self) -> None:
            self.connected = False

        async def list_entities_services(self):
            return [SimpleNamespace(key=1, name="A1.开关", object_id="a1")], []

        def subscribe_states(self, cb):
            cb(SimpleNamespace(key=1, state=False))

            def _unsub() -> None:
                nonlocal unsub_calls
                unsub_calls += 1

            return _unsub

    mgr = EspHomeManager(client_factory=lambda _s: _UnsubClient())
    mgr.set_specs([EspHomeNodeSpec(node_id="n1", name="n1", friendly_name="N1", host="10.0.0.10")])
    await mgr.connect("n1")
    await mgr.disconnect("n1")
    assert unsub_calls == 1

    # Start persistent failure cleans up client & reconnect_logic
    disconnected = False

    class _FailStartClient:
        connected = False

        async def connect(self, login: bool = True) -> None:
            pass

        async def disconnect(self) -> None:
            nonlocal disconnected
            disconnected = True

    class _BoomRunner:
        def __init__(self, *a, **kw) -> None:
            pass

        async def start(self) -> None:
            raise RuntimeError("boom")

    mgr2 = EspHomeManager(persistent=True, client_factory=lambda _s: _FailStartClient())
    mgr2.set_specs([EspHomeNodeSpec(node_id="n2", name="n2", friendly_name="N2", host="10.0.0.11")])
    with patch("unihome.platforms.esphome.manager._SimpleReconnectLoop", _BoomRunner):
        with pytest.raises(RuntimeError, match="boom"):
            await mgr2.start_persistent()
    assert disconnected is True
    assert mgr2._nodes["n2"].reconnect_logic is None
    assert mgr2._nodes["n2"].client is None

    # Async state listener exception is safely handled & async_close cancels pending bg tasks
    seen_bg: list[str] = []

    async def _slow_listener(_nid: str, _k: int, _st) -> None:
        seen_bg.append("started")
        await asyncio.sleep(5)

    mgr2.add_node_listener(lambda *_a: _slow_listener("n", 0, None))
    mgr2._emit_node("n2", True)
    await asyncio.sleep(0.01)
    assert seen_bg == ["started"]
    await mgr2.async_close()
    assert mgr2._bg_tasks == set()


# ---------------------------------------------------------------------------
# SGCC
# ---------------------------------------------------------------------------


def test_sgcc_http_error_closes_fp_and_transient_login_does_not_brick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed = False

    class _FakeErr(urllib.error.HTTPError):
        def __init__(self) -> None:
            super().__init__("https://example.invalid", 502, "Bad Gateway", {}, io.BytesIO(b"bad gateway"))

        def close(self) -> None:
            nonlocal closed
            closed = True
            super().close()

    class _FakeOpener:
        def open(self, _req, timeout=30):
            raise _FakeErr()

    monkeypatch.setattr("urllib.request.build_opener", lambda *_a: _FakeOpener())
    tr = urllib_transport_factory()
    status, body = tr("POST", "https://example.invalid/api", {}, b"{}")
    assert status == 502 and body == "bad gateway"
    assert closed is True
    tr.close()

    # Transient network error during login must NOT permanently set _fatal_login
    priv = 0xCAFEBABE1234567890
    pub = smcrypto.sm2_public_from_private(priv)
    monkeypatch.setattr("unihome.platforms.sgcc.client.SERVER_PUBLIC_KEY", pub)
    key_code = "0123456789abcdef0123456789abcdef"
    attempts = 0

    def flaky_transport(_m: str, url: str, _h: dict, body_bytes: bytes | None) -> tuple[int, str]:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return 0, "URLError"
        if url.endswith("/c02/f02"):
            req = json.loads(body_bytes.decode("utf-8"))
            c = bytes.fromhex(req["skey"][2:])
            lkey = bytes.fromhex(smcrypto.sm2_decrypt_raw(c, priv).decode("ascii")).decode("utf-8")
            return 200, json.dumps({
                "encryptData": smcrypto.sm4_encrypt_b64(
                    json.dumps({"code": "1", "data": {"bizrt": {"keyCode": key_code, "publicKey": pub}}}), lkey
                )
            })
        return 200, json.dumps({
            "encryptData": smcrypto.sm4_encrypt_b64(
                json.dumps({"code": "1", "data": {"bizrt": {"token": "tok_ok", "userInfo": [{"userId": "u1"}]}}}),
                key_code,
            )
        })

    with SGCCApi("13800000000", "secret", transport=flaky_transport, state_path=tmp_path / "s.json", gap_range=(0, 0)) as api:
        with pytest.raises(ApiError):
            api.login()
        api.login()
        assert api.token == "tok_ok"


def test_sgcc_atomic_write_cleans_tmp_and_tariff_guards(tmp_path: Path) -> None:
    target = tmp_path / "store.json"
    with pytest.raises(TypeError):
        atomic_write_json(target, {"bad": object()})
    assert list(tmp_path.iterdir()) == []

    store = SgccStore(target)
    store.put_meta("k", 1)
    assert (target.stat().st_mode & 0o777) == 0o600

    # Malformed month key and short tier_prices do not crash
    assert complete_months({"bad": [{}], "2026-13": [{}]}, {"bad": {"total_usage": 10, "total_charge": 5}}) == []
    t = Tariff(key="custom", name="Custom", tier_limits=(100.0, 200.0), tier_prices=(0.5,))
    assert t.price(5, "flat") == 0.5
    ms = month_status(t, [{"date": "2026-11", "total_usage": 12.0}], today=dt.date(2026, 11, 5))
    assert ms["days_covered"] == 0


# ---------------------------------------------------------------------------
# Aqara LAN
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_aqara_udp_socket_closes_on_bind_error_and_transport_cleans_up_on_non_transport_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed_socks = 0
    real_socket = socket.socket

    class _TrackedSocket(real_socket):
        def bind(self, _addr):
            raise OSError("address already in use")

        def close(self) -> None:
            nonlocal closed_socks
            closed_socks += 1
            super().close()

    monkeypatch.setattr(socket, "socket", lambda *a, **kw: _TrackedSocket(*a, **kw))
    udp = UdpLanSocket(bind_host="127.0.0.1", port=0, join_multicast=False)
    with pytest.raises(OSError, match="already in use"):
        await udp.open()
    assert closed_socks == 1

    # A send failure during AqaraLanTransport.start() is retried in the background;
    # stop() must still close the socket.
    class _BrokenSock:
        closed = False

        def on_message(self, _h) -> None:
            pass

        async def open(self) -> None:
            pass

        async def send(self, _msg, _addr) -> None:
            raise OSError("network unreachable")

        async def close(self) -> None:
            self.closed = True

    sock = _BrokenSock()
    tr = AqaraLanTransport(EventBus(), AqaraLanConfig(host="10.0.0.5"), sock=sock)
    await tr.start()
    assert tr.health.state == "connecting" and not tr.health.connected
    assert tr.health.last_error_type == "OSError"
    await tr.stop()
    assert sock.closed is True


# ---------------------------------------------------------------------------
# Haier LAN
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_haier_connect_closes_on_handshake_fail_and_exchange_respects_deadline() -> None:
    # Server that accepts TCP and sends partial garbage slowly without ever completing handshake
    async def slow_partial(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await reader.read(1024)
            writer.write(b"\xaa\x55\x01")
            await writer.drain()
            await asyncio.sleep(1.0)
        except Exception:
            pass
        finally:
            writer.close()

    srv = await asyncio.start_server(slow_partial, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    try:
        client = HaierLanClient(HaierLanConfig(host="127.0.0.1", port=port, timeout=0.15))
        with pytest.raises(TimeoutError):
            await client.connect()
        assert client._writer is None and client._reader is None
    finally:
        srv.close()
        await srv.wait_closed()


@pytest.mark.asyncio
async def test_haier_transport_publishes_device_info_and_batches_set_props() -> None:
    conn_count = 0
    state = {"power": False, "target_temp": 45.0}

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal conn_count
        conn_count += 1
        buf = bytearray()
        try:
            while True:
                data = await reader.read(4096)
                if not data:
                    break
                buf.extend(data)
                frame, consumed = unpack_frame(bytes(buf))
                del buf[:consumed]
                body = decode_json_payload(frame)
                if frame.msg_type == MSG_HELLO:
                    rsp = pack_frame(frame.seq, MSG_HELLO_ACK, {"model": "LHPA200-1.0HU1", "mac": "aabbccddeeff"})
                elif frame.msg_type == MSG_SET_REQ:
                    state.update(body.get("attrs") or {})
                    rsp = pack_frame(frame.seq, MSG_SET_RSP, {"ok": True, "attrs": state})
                else:
                    continue
                writer.write(rsp)
                await writer.drain()
        finally:
            writer.close()

    srv = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    try:
        bus = EventBus()
        seen_devices = []
        bus.subscribe(DEVICES, seen_devices.append)
        cfg = HaierLanConfig(host="127.0.0.1", port=port, mac="aabbccddeeff")
        tr = HaierLanTransport(bus, [cfg])
        await tr.start()
        assert len(seen_devices) == 1
        _kind, devs = seen_devices[0]
        assert all(isinstance(d, DeviceInfo) for d in devs)

        did = "haier:aabbccddeeff"
        # Two writes to same device should share 1 TCP connection
        res = await tr.set_props([PropValue(PropKey(did, 1, 1), True), PropValue(PropKey(did, 1, 3), 52.0)])
        assert [r.code for r in res] == [0, 0]
        assert conn_count == 1
        assert state == {"power": True, "target_temp": 52.0}
        await tr.stop()
    finally:
        srv.close()
        await srv.wait_closed()
