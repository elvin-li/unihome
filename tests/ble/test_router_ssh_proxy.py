"""Tests for SSH-assisted coexisting Xiaomi router BLE proxy."""
from __future__ import annotations

import asyncio
import json
import struct

import pytest

from unihome.ble.adapter import BleAdapter, BleSettings
from unihome.ble.router_ssh_proxy import (
    RouterBleProxyConfig,
    RouterBleProxyManager,
    TapFrameReader,
    parse_hci_le_adv_reports,
    parse_router_ble_probe,
    probe_router_ble_ssh,
    restore_router_ble_ssh,
)
from unihome.core.bus import EventBus


def _mac_le(mac: str) -> bytes:
    return bytes.fromhex(mac.replace(":", ""))[::-1]


def _ad_svc16(uuid16: int, data: bytes) -> bytes:
    body = struct.pack("<BH", 0x16, uuid16) + data
    return bytes([len(body)]) + body


def _legacy_le_adv_payload(reports: list[tuple[int, int, str, bytes, int]]) -> bytes:
    out = bytearray([0x02, len(reports)])
    for evt_type, addr_type, mac, ad_data, rssi in reports:
        out.append(evt_type)
        out.append(addr_type)
        out.extend(_mac_le(mac))
        out.append(len(ad_data))
        out.extend(ad_data)
        out.append(rssi & 0xFF)
    return bytes(out)


def _ext_le_adv_payload(addr_type: int, mac: str, ad_data: bytes, rssi: int) -> bytes:
    hdr = bytearray(24)
    hdr[2] = addr_type
    hdr[3:9] = _mac_le(mac)
    hdr[13] = rssi & 0xFF
    hdr[23] = len(ad_data)
    return bytes([0x0D, 0x01]) + bytes(hdr) + ad_data


def _frame_uh(payload: bytes) -> bytes:
    return b"UH" + struct.pack("<H", len(payload)) + payload


def test_parse_hci_le_adv_reports_legacy_and_filtering() -> None:
    # Unprovisioned MiBeacon v5 reset frame (fc=0x54b0, pdid=0x0c61, mesh_info=0x0002 -> unprov)
    mac1 = "AA:BB:CC:11:22:33"
    mibeacon_reset = bytes.fromhex("b054610c01") + _mac_le(mac1) + b"\x02\x00"
    ad1 = b"\x02\x01\x06" + _ad_svc16(0xFE95, mibeacon_reset)

    # Normal BTHome v2 payload
    mac2 = "AA:BB:CC:44:55:66"
    ad2 = _ad_svc16(0xFCD2, bytes.fromhex("4002ca09"))

    # Unavailable RSSI (127) must be skipped, and unrelated AD (only flags) skipped when filter_relevant=True
    mac3 = "AA:BB:CC:77:88:99"
    ad3 = b"\x02\x01\x06\x05\xff\x4c\x00\x02\x15"

    payload = _legacy_le_adv_payload([
        (0x00, 0x00, mac1, ad1, -68),
        (0x03, 0x01, mac2, ad2, -79),
        (0x00, 0x00, mac3, ad3, -50),
        (0x00, 0x00, mac1, ad1, 127),
    ])
    advs = parse_hci_le_adv_reports(payload, source_node="rn01", rx_mono=12.5)
    assert len(advs) == 2
    assert advs[0].mac == mac1
    assert advs[0].rssi == -68
    assert advs[0].source_node == "rn01"
    assert advs[0].rx_mono == 12.5
    assert advs[0].mibeacon == mibeacon_reset
    assert advs[1].mac == mac2
    assert advs[1].rssi == -79
    assert advs[1].bthome_v2 is not None


def test_parse_hci_le_adv_reports_extended_and_truncated() -> None:
    mac = "11:22:33:44:55:66"
    ad = _ad_svc16(0x1828, b"\x00\x11\x22\x33\x44\x55\x66\x77\x88")
    payload = _ext_le_adv_payload(1, mac, ad, -61)
    advs = parse_hci_le_adv_reports(payload, source_node="rp03")
    assert len(advs) == 1
    assert advs[0].mac == mac
    assert advs[0].rssi == -61
    assert advs[0].mesh_proxy is not None

    # Truncated / empty / unknown subevents must not raise
    assert parse_hci_le_adv_reports(b"") == []
    assert parse_hci_le_adv_reports(b"\x02\x05\x00") == []
    assert parse_hci_le_adv_reports(b"\x0d\x01\x00\x00") == []
    assert parse_hci_le_adv_reports(b"\x99\x01\x00\x00") == []


def test_tap_frame_reader_chunks_heartbeats_and_resync() -> None:
    reader = TapFrameReader()
    p1 = b"\x02\x01\x00\xaa"
    p2 = b"\x0d\x01\xbb"
    stream = b"GARBAGE" + _frame_uh(b"") + _frame_uh(p1) + b"UH\xff\x7f" + _frame_uh(p2)
    got: list[bytes] = []
    # Feed 3 bytes at a time across magic/length boundaries
    for i in range(0, len(stream), 3):
        got.extend(reader.feed(stream[i : i + 3]))
    assert reader.heartbeats == 1
    assert got == [p1, p2]


def test_config_validation_and_redaction() -> None:
    cfg = RouterBleProxyConfig.from_dict({
        "proxy_id": "rn01",
        "host": "10.0.0.38",
        "port": 22,
        "user": "root",
        "password": "secret-router-password",
        "room": "Hall",
        "name": "RN01",
    }).validated()
    red = cfg.redacted_dict()
    assert red["has_password"] is True
    assert "secret-router-password" not in json.dumps(red)
    assert "secret-router-password" not in repr(cfg)

    with pytest.raises(ValueError):
        RouterBleProxyConfig(host="-oProxyCommand=evil").validated()
    with pytest.raises(ValueError):
        RouterBleProxyConfig(host="10.0.0.1", user="-bad").validated()
    with pytest.raises(ValueError):
        RouterBleProxyConfig(host="10.0.0.1", port=70000).validated()
    with pytest.raises(ValueError):
        RouterBleProxyConfig(host="10.0.0.1", known_hosts="relative/path").validated()


async def test_probe_and_restore_retry_legacy_rsa() -> None:
    calls: list[list[str]] = []

    async def fake_runner(argv, _env, _timeout):
        calls.append(list(argv))
        if not any("+ssh-rsa" in a for a in argv):
            return 255, "", "Unable to negotiate: no matching host key type found. Their offer: ssh-rsa"
        if "RESTORE" in argv[-1] or "RESTORED" in argv[-1]:
            return 0, "RESTORED miio_bt=12345\n", ""
        return 0, "MODEL=xiaomi.router.rn01\nARCH=armv7l\nMIIO_BT_PID=991\nTTY=/dev/ttyMSM1\nLUA_POSIX=1\nTAP_RUNNING=0\n", ""

    probe = await probe_router_ble_ssh(
        {"host": "10.0.0.38", "password": "pw"},
        runner=fake_runner,
    )
    assert probe.reachable is True
    assert probe.supported is True
    assert probe.legacy_rsa is True
    assert probe.miio_bt_pid == 991
    assert probe.tty_device == "/dev/ttyMSM1"
    assert len(calls) == 2

    res = await restore_router_ble_ssh({"host": "10.0.0.38", "password": "pw"}, runner=fake_runner)
    assert res["ok"] is True
    assert res["miio_bt_pid"] == 12345

    parsed = parse_router_ble_probe("10.0.0.38", "MODEL=test\nTTY=\nLUA_POSIX=0\n")
    assert parsed.supported is False


async def test_client_streams_factory_reset_into_ble_adapter_and_room() -> None:
    mac = "AA:BB:CC:DD:EE:01"
    mibeacon_reset = bytes.fromhex("b054610c01") + _mac_le(mac) + b"\x02\x00"
    ad = b"\x02\x01\x06" + _ad_svc16(0xFE95, mibeacon_reset)
    hci_payload = _legacy_le_adv_payload([(0x00, 0x00, mac, ad, -64)])
    wire = b"TAP_READY reused=0 pid=420 miio_bt=777\n" + _frame_uh(b"") + _frame_uh(hci_payload)

    reader = asyncio.StreamReader()
    reader.feed_data(wire)

    class _FakeProc:
        def __init__(self) -> None:
            self.stdout = reader
            self.stderr = None
            self.returncode = None

        def terminate(self) -> None:
            self.returncode = 0
            reader.feed_eof()

        def kill(self) -> None:
            self.returncode = -9
            reader.feed_eof()

        async def wait(self) -> int:
            return 0 if self.returncode is None else self.returncode

    async def fake_spawn(_argv, _env):
        return _FakeProc()

    bus = EventBus()
    adapter = BleAdapter(bus, settings=BleSettings(enabled=True, accept_unknown_plain=True))
    unknown_events: list[dict] = []
    adapter.on_unknown_device = unknown_events.append

    mgr = RouterBleProxyManager(
        lambda adv, pkey: adapter.ingest_advertisement(adv, source_node=pkey),
        spawn_fn=fake_spawn,
    )
    mgr.set_proxies([{"proxy_id": "rn01", "host": "10.0.0.38", "room": "走廊", "name": "RN01"}])
    await mgr.start()
    try:
        for _ in range(40):
            if unknown_events:
                break
            await asyncio.sleep(0.02)
        snap = mgr.snapshot()
        assert len(snap) == 1
        assert snap[0]["connected"] is True
        assert snap[0]["miio_bt_pid"] == 777
        assert snap[0]["adv_count"] == 1
        assert snap[0]["last_rssi"] == -64
        assert unknown_events and unknown_events[0]["mac"] == mac
        assert unknown_events[0]["unprovisioned"] is True
        assert mgr.room_for("rn01") == "走廊"
    finally:
        await mgr.stop(restore_router=False)


async def test_probe_miio_rpc_and_control_only_apply() -> None:
    both = parse_router_ble_probe(
        "10.0.0.38",
        "MODEL=xiaomi.router.rn01\nMIIO_BT_PID=991\nTTY=/dev/ttyMSM1\nLUA_POSIX=1\nTAP_RUNNING=0\nMIIO_RPC_OK=1\n",
    )
    assert both.supported is True
    assert both.listen_supported is True
    assert both.control_supported is True
    assert both.miio_rpc_ok is True
    assert both.to_dict()["miio_rpc_ok"] is True

    ctl_only = parse_router_ble_probe(
        "10.0.0.38",
        "MODEL=xiaomi.router.rd08\nMIIO_BT_PID=0\nTTY=\nLUA_POSIX=0\nTAP_RUNNING=0\nMIIO_RPC_OK=1\n",
    )
    assert ctl_only.supported is True
    assert ctl_only.listen_supported is False
    assert ctl_only.control_supported is True

    cfg = RouterBleProxyConfig.from_dict({"host": "10.0.0.38", "control_enabled": False}).validated()
    assert cfg.redacted_dict()["control_enabled"] is False

    # Toggling only control_enabled must update config in-place without stopping active client
    stop_calls = 0

    class _FakeProc:
        def __init__(self) -> None:
            self.stdout = asyncio.StreamReader()
            self.stdout.feed_data(b"TAP_READY reused=0 pid=1 miio_bt=2\n")
            self.stderr = None
            self.returncode = None

        def terminate(self) -> None:
            self.returncode = 0
            self.stdout.feed_eof()

        def kill(self) -> None:
            self.returncode = -9
            self.stdout.feed_eof()

        async def wait(self) -> int:
            return 0

    async def fake_spawn(_argv, _env):
        return _FakeProc()

    async def fake_restore(_cfg):
        nonlocal stop_calls
        stop_calls += 1
        return {"ok": True}

    mgr = RouterBleProxyManager(lambda _a, _p: None, spawn_fn=fake_spawn, restore_fn=fake_restore)
    await mgr.async_apply([{"proxy_id": "rn01", "host": "10.0.0.38", "enabled": True, "control_enabled": True}])
    await mgr.start()
    try:
        cli_before = mgr._clients["rn01"]
        await mgr.async_apply([{"proxy_id": "rn01", "host": "10.0.0.38", "enabled": True, "control_enabled": False}])
        assert mgr._clients["rn01"] is cli_before
        assert mgr.snapshot()[0]["control_enabled"] is False
        assert stop_calls == 0
    finally:
        await mgr.stop(restore_router=False)


def test_tap_and_restore_scripts_preserve_tty_across_exit() -> None:
    from unihome.ble.router_ssh_proxy import _ROUTER_RESTORE_SH, _build_ensure_tap_sh

    tap_sh = _build_ensure_tap_sh()
    assert "/tmp/unihome_bt_tap.tty" in tap_sh
    assert "RESTORE_TTYS" in _ROUTER_RESTORE_SH
    assert "/tmp/unihome_bt_tap.pid" in _ROUTER_RESTORE_SH
    assert "sleep 1" in _ROUTER_RESTORE_SH

