"""Tests for Haier uHome TCP 56800 LAN protocol, profiles, loopback client, and transport."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from custom_components.unihome.ecosystems import build_ecosystems_payload
from unihome.core.bus import EventBus
from unihome.core.types import PropKey, PropValue
from unihome.platforms.esphome import EspHomeManager
from unihome.platforms.haier import (
    HaierLanClient,
    HaierLanConfig,
    HaierLanTransport,
    HaierPlatform,
    probe_haier_lan,
    profile_descriptors,
)
from unihome.platforms.haier.protocol import (
    MSG_HELLO,
    MSG_HELLO_ACK,
    MSG_SET_REQ,
    MSG_SET_RSP,
    MSG_STATUS_REQ,
    MSG_STATUS_RSP,
    HaierProtocolError,
    decode_json_payload,
    derive_aes_key,
    pack_frame,
    unpack_frame,
)


def test_uhome_frame_roundtrip_and_crc_rejection() -> None:
    key = derive_aes_key("00112233445566778899aabbccddeeff")
    pkt = pack_frame(7, MSG_STATUS_REQ, {"op": "status", "mac": "aabbccddeeff"}, aes_key=key, iv=b"\x01" * 16)
    frame, consumed = unpack_frame(pkt, aes_key=key)
    assert consumed == len(pkt)
    assert frame.msg_type == MSG_STATUS_REQ
    assert frame.seq == 7
    assert frame.encrypted is True
    assert decode_json_payload(frame) == {"op": "status", "mac": "aabbccddeeff"}

    # Flip last byte -> CRC16 mismatch.
    bad = pkt[:-1] + bytes([pkt[-1] ^ 0xFF])
    with pytest.raises(HaierProtocolError, match="CRC16 mismatch"):
        unpack_frame(bad, aes_key=key)


def test_lhpa200_profile_and_platform_registry() -> None:
    descs = profile_descriptors("LHPA200-1.0HU1")
    keys = {d["key"]: d for d in descs}
    assert keys["target_temp"]["min"] == 35.0
    assert keys["target_temp"]["max"] == 75.0
    assert keys["target_temp"]["writable"] is True
    assert "current_temp" in keys and "heating" in keys and "power_w" in keys

    plat = HaierPlatform()
    assert plat.name == "haier"
    assert plat.catalog().get("LHPA200-1.0HU1") is not None


async def _start_fake_haier_server(aes_key: bytes | None):
    state = {"power": True, "target_temp": 48.0, "current_temp": 46.5, "heating": True, "mode": "eco"}

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        buf = bytearray()
        try:
            while True:
                data = await reader.read(4096)
                if not data:
                    break
                buf.extend(data)
                frame, consumed = unpack_frame(bytes(buf), aes_key=aes_key)
                del buf[:consumed]
                body = decode_json_payload(frame)
                if frame.msg_type == MSG_HELLO:
                    rsp = pack_frame(frame.seq, MSG_HELLO_ACK, {"model": "LHPA200-1.0HU1", "mac": "001122334455"}, aes_key=aes_key)
                elif frame.msg_type == MSG_STATUS_REQ:
                    rsp = pack_frame(frame.seq, MSG_STATUS_RSP, {"attrs": state}, aes_key=aes_key)
                elif frame.msg_type == MSG_SET_REQ:
                    state.update(body.get("attrs") or {})
                    rsp = pack_frame(frame.seq, MSG_SET_RSP, {"ok": True, "attrs": state}, aes_key=aes_key)
                else:
                    continue
                writer.write(rsp)
                await writer.drain()
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return server, port, state


@pytest.mark.asyncio
async def test_loopback_haier_client_probe_and_transport() -> None:
    key_hex = "00112233445566778899aabbccddeeff"
    aes_key = derive_aes_key(key_hex)
    server, port, state = await _start_fake_haier_server(aes_key)
    try:
        probe = await probe_haier_lan("127.0.0.1", port=port, mac="001122334455", key=key_hex)
        assert probe["reachable"] is True
        assert probe["model"] == "LHPA200-1.0HU1"
        assert probe["attrs"]["current_temp"] == 46.5

        cfg = HaierLanConfig(host="127.0.0.1", port=port, mac="001122334455", key=key_hex)
        client = HaierLanClient(cfg)
        await client.connect()
        await client.set_property("target_temp", 55)
        assert state["target_temp"] == 55.0
        await client.close()

        bus = EventBus()
        tr = HaierLanTransport(bus, [cfg])
        devs_events: list = []
        bus.subscribe("devices", devs_events.append)
        await tr.start()
        assert len(devs_events) == 1
        did = "haier:001122334455"
        assert tr.can_reach(did)
        # target_temp is index 2 -> piid 3
        pvs = await tr.get_props([PropKey(did, 1, 3), PropKey(did, 1, 4)])
        assert [p.value for p in pvs] == [55.0, 46.5]
        await tr.set_props([PropValue(PropKey(did, 1, 3), 60.0)])
        assert state["target_temp"] == 60.0
        await tr.stop()
    finally:
        server.close()
        await server.wait_closed()


def test_ecosystems_payload_redacts_haier_key() -> None:
    mgr = EspHomeManager()
    hass = SimpleNamespace(config_entries=SimpleNamespace(async_entries=lambda *a: []))
    payload = build_ecosystems_payload(
        hass,
        mgr,
        {"haier": {"enabled": True, "devices": [{"host": "10.0.0.88", "port": 56800, "key": "secret-aes-key", "model": "LHPA200-1.0HU1"}]}},
    )
    assert payload["haier_lan"][0]["has_key"] is True
    assert "secret-aes-key" not in str(payload)
