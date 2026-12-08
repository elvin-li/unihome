"""Tests for TP-Link Kasa & Tapo LAN protocol, KLAP crypto, discovery, client, converter, and transport."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import struct
from typing import Any

from aiohttp import web
from cryptography.hazmat.primitives import padding as sym_padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
import pytest

from unihome.core.bus import AVAILABILITY, DEVICES, PROP, EventBus
from unihome.core.entities import Platform as EntityPlatform
from unihome.core.entities import build_entities
from unihome.core.hub import Hub
from unihome.core.spec import SpecLoader, parse_spec
from unihome.core.types import PropKey, PropValue
from unihome.platforms import (
    DiscoveryContext,
    PlatformRegistry,
    ServiceInfo,
    build_platform_transports,
)
import unihome.platforms.tplink as tplink_pkg
from unihome.platforms.tplink import (
    DEFAULT_PORT,
    DID_PREFIX,
    KLAP_PORT,
    MODEL_BULB,
    MODEL_PLUG,
    SPEC_DOC_BULB,
    SPEC_DOC_PLUG,
    URN_BULB,
    URN_PLUG,
    KlapSession,
    TpLinkAuthError,
    TpLinkConfig,
    TpLinkConverter,
    TpLinkLanClient,
    TpLinkPlatform,
    TpLinkProtocolError,
    TpLinkTransport,
    async_discover_tplink,
    entry_platform_options,
    klap_auth_hash,
    probe_tplink_lan,
    xor_decrypt,
    xor_encrypt,
)
from unihome.platforms.tplink.converter import (
    LIGHT_BRIGHTNESS,
    LIGHT_COLOR_RGB,
    LIGHT_COLOR_TEMP,
    LIGHT_ON,
    PLUG_CURRENT_A,
    PLUG_ENERGY_KWH,
    PLUG_ON,
    PLUG_POWER_W,
    PLUG_VOLTAGE_V,
    hsv_to_rgb_int,
    rgb_int_to_hsv,
)
from unihome.platforms.tplink.protocol import (
    GET_SYSINFO_QUERY,
    decode_json_response,
    encode_json_command,
    pack_tcp_frame,
    read_tcp_frame,
    unpack_tcp_frame,
)
from unihome.router import TransportRouter


def test_kasa_xor_cipher_and_tcp_framing() -> None:
    plain = b'{"system":{"get_sysinfo":{}}}'
    cipher = xor_encrypt(plain)
    assert cipher != plain
    assert xor_decrypt(cipher) == plain

    frame = pack_tcp_frame(plain)
    assert len(frame) == 4 + len(cipher)
    assert struct.unpack(">I", frame[:4])[0] == len(cipher)
    assert unpack_tcp_frame(frame) == plain

    with pytest.raises(TpLinkProtocolError, match="truncated"):
        unpack_tcp_frame(b"\x00\x00")
    with pytest.raises(TpLinkProtocolError, match="truncated"):
        unpack_tcp_frame(frame[:-2])


@pytest.mark.asyncio
async def test_read_tcp_frame_and_errors() -> None:
    plain = encode_json_command({"system": {"get_sysinfo": {"err_code": 0}}})
    reader = asyncio.StreamReader()
    reader.feed_data(pack_tcp_frame(plain))
    reader.feed_eof()
    decoded = decode_json_response(await read_tcp_frame(reader))
    assert decoded["system"]["get_sysinfo"]["err_code"] == 0

    empty_reader = asyncio.StreamReader()
    empty_reader.feed_eof()
    with pytest.raises(TpLinkProtocolError, match="incomplete"):
        await read_tcp_frame(empty_reader)


def test_klap_v2_session_handshake_and_aes_cbc_roundtrip() -> None:
    auth = klap_auth_hash("user@example.com", "super-secret")
    local_seed = b"\x01" * 16
    remote_seed = b"\x02" * 16

    client = KlapSession(auth_hash=auth, local_seed=local_seed)
    assert client.handshake1_payload() == local_seed

    server_hash = hashlib.sha256(local_seed + remote_seed + auth).digest()
    hs2 = client.verify_handshake1(remote_seed + server_hash, session_id="SID-123")
    assert hs2 == hashlib.sha256(remote_seed + local_seed + auth).digest()
    assert client.session_id == "SID-123"

    # Tampered server hash is rejected.
    bad_client = KlapSession(auth_hash=auth, local_seed=local_seed)
    with pytest.raises(TpLinkAuthError, match="server hash"):
        bad_client.verify_handshake1(remote_seed + b"\xff" * 32)

    # Peer session initialized with the same seeds decrypts and replies cleanly.
    peer = KlapSession(auth_hash=auth, local_seed=local_seed, remote_seed=remote_seed)
    req_bytes = b'{"method":"get_device_info"}'
    enc_req, seq = client.encrypt(req_bytes)
    assert peer.decrypt(enc_req, seq=seq) == req_bytes

    resp_bytes = b'{"error_code":0,"result":{"device_on":true}}'
    enc_resp, resp_seq = peer.encrypt(resp_bytes)
    assert resp_seq == seq
    assert client.decrypt(enc_resp, seq=seq) == resp_bytes

    with pytest.raises(TpLinkAuthError, match="signature"):
        client.decrypt(b"\x00" * 32 + enc_resp[32:], seq=seq)


class _FakeKasaUdpResponder(asyncio.DatagramProtocol):
    def __init__(self, sysinfos: list[dict[str, Any]]) -> None:
        self.transport: asyncio.DatagramTransport | None = None
        self.received: list[tuple[bytes, tuple[str, int]]] = []
        self._sysinfos = sysinfos

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self.received.append((data, addr))
        if xor_decrypt(data) == GET_SYSINFO_QUERY and self.transport is not None:
            for info in self._sysinfos:
                reply = xor_encrypt(encode_json_command({"system": {"get_sysinfo": info}}))
                self.transport.sendto(reply, addr)


@pytest.mark.asyncio
async def test_udp_9999_discovery_real_socket_and_injected_factory() -> None:
    plug_info = {
        "err_code": 0,
        "mac": "50:C7:BF:11:22:33",
        "deviceId": "8006PLUG01",
        "model": "KP115(US)",
        "alias": "Office Plug",
        "mic_type": "IOT.SMARTPLUGSWITCH",
        "feature": "TIM:ENE",
        "relay_state": 1,
    }
    bulb_info = {
        "err_code": 0,
        "mac": "50:C7:BF:44:55:66",
        "deviceId": "8012BULB01",
        "model": "KL130(US)",
        "alias": "Desk Bulb",
        "mic_type": "IOT.SMARTBULB",
        "is_dimmable": 1,
        "is_color": 1,
        "is_variable_color_temp": 1,
        "light_state": {"on_off": 1, "brightness": 80, "hue": 120, "saturation": 100, "color_temp": 0},
    }

    loop = asyncio.get_running_loop()
    transport, responder = await loop.create_datagram_endpoint(
        lambda: _FakeKasaUdpResponder([plug_info, bulb_info]),
        local_addr=("127.0.0.1", 0),
    )
    udp_port = transport.get_extra_info("sockname")[1]
    try:
        found = await async_discover_tplink(hosts=("127.0.0.1",), port=udp_port, timeout=0.15)
    finally:
        transport.close()

    assert responder.received
    by_mac = {item.mac: item for item in found}
    assert set(by_mac) == {"50C7BF112233", "50C7BF445566"}
    assert by_mac["50C7BF112233"].device_type == "plug"
    assert by_mac["50C7BF112233"].has_emeter is True
    assert by_mac["50C7BF445566"].device_type == "bulb"
    assert by_mac["50C7BF445566"].is_color is True

    # Verify custom create_datagram_endpoint injection path.
    sent: list[tuple[bytes, tuple[str, int]]] = []

    class _FakeDgramTransport:
        def sendto(self, data: bytes, addr: tuple[str, int]) -> None:
            sent.append((data, addr))

        def close(self) -> None:
            pass

    async def _fake_endpoint(proto_factory, **_kwargs):
        proto = proto_factory()
        proto.datagram_received(
            xor_encrypt(encode_json_command({"system": {"get_sysinfo": plug_info}})),
            ("192.0.2.50", DEFAULT_PORT),
        )
        return _FakeDgramTransport(), proto

    injected = await async_discover_tplink(
        hosts=("192.0.2.50",),
        timeout=0.02,
        create_datagram_endpoint=_fake_endpoint,
    )
    assert any(addr == ("192.0.2.50", DEFAULT_PORT) and xor_decrypt(d) == GET_SYSINFO_QUERY for d, addr in sent)
    assert len(injected) == 1
    assert injected[0].host == "192.0.2.50"
    assert injected[0].mac == "50C7BF112233"


async def _start_fake_kasa_plug_server():
    state: dict[str, Any] = {
        "sysinfo": {
            "err_code": 0,
            "sw_ver": "1.0.20",
            "hw_ver": "1.0",
            "model": "KP115(US)",
            "deviceId": "8006ABCDEF123456",
            "mac": "50:C7:BF:AA:BB:CC",
            "alias": "Kettle Plug",
            "mic_type": "IOT.SMARTPLUGSWITCH",
            "feature": "TIM:ENE",
            "relay_state": 1,
        },
        "emeter": {
            "err_code": 0,
            "voltage_mv": 230500,
            "current_ma": 4250,
            "power_mw": 975400,
            "total_wh": 12345,
        },
        "calls": [],
    }

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw = await read_tcp_frame(reader)
            cmd = decode_json_response(raw)
            state["calls"].append(cmd)
            resp: dict[str, Any] = {}
            if "system" in cmd:
                sys_cmd = cmd["system"]
                if "get_sysinfo" in sys_cmd:
                    resp = {"system": {"get_sysinfo": dict(state["sysinfo"])}}
                elif "set_relay_state" in sys_cmd:
                    state["sysinfo"]["relay_state"] = int(sys_cmd["set_relay_state"]["state"])
                    resp = {"system": {"set_relay_state": {"err_code": 0}}}
            elif "emeter" in cmd and "get_realtime" in cmd["emeter"]:
                resp = {"emeter": {"get_realtime": dict(state["emeter"])}}
            writer.write(pack_tcp_frame(encode_json_command(resp)))
            await writer.drain()
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return server, port, state


async def _start_fake_kasa_bulb_server():
    state: dict[str, Any] = {
        "sysinfo": {
            "err_code": 0,
            "sw_ver": "1.8.11",
            "hw_ver": "1.0",
            "model": "KL130(US)",
            "deviceId": "8012FEDCBA654321",
            "mac": "50:C7:BF:11:22:99",
            "alias": "Bedroom Bulb",
            "mic_type": "IOT.SMARTBULB",
            "is_dimmable": 1,
            "is_color": 1,
            "is_variable_color_temp": 1,
            "light_state": {
                "on_off": 1,
                "mode": "normal",
                "hue": 240,
                "saturation": 100,
                "color_temp": 0,
                "brightness": 65,
            },
        },
        "calls": [],
    }

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw = await read_tcp_frame(reader)
            cmd = decode_json_response(raw)
            state["calls"].append(cmd)
            resp: dict[str, Any] = {}
            if "system" in cmd and "get_sysinfo" in cmd["system"]:
                resp = {"system": {"get_sysinfo": dict(state["sysinfo"])}}
            elif "smartlife.iot.smartbulb.lightingservice" in cmd:
                ls = cmd["smartlife.iot.smartbulb.lightingservice"]
                if "get_light_state" in ls:
                    resp = {
                        "smartlife.iot.smartbulb.lightingservice": {
                            "get_light_state": {"err_code": 0, **state["sysinfo"]["light_state"]}
                        }
                    }
                elif "transition_light_state" in ls:
                    updates = ls["transition_light_state"]
                    cur = state["sysinfo"]["light_state"]
                    for k, v in updates.items():
                        if k != "transition_period":
                            cur[k] = v
                    resp = {
                        "smartlife.iot.smartbulb.lightingservice": {
                            "transition_light_state": {"err_code": 0, **cur}
                        }
                    }
            writer.write(pack_tcp_frame(encode_json_command(resp)))
            await writer.drain()
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return server, port, state


@pytest.mark.asyncio
async def test_kasa_plug_probe_client_and_emeter() -> None:
    server, port, state = await _start_fake_kasa_plug_server()
    try:
        probe = await probe_tplink_lan("127.0.0.1", port=port, timeout=2.0)
        assert probe["reachable"] is True
        assert probe["protocol"] == "kasa"
        assert probe["mac"] == "50C7BFAABBCC"
        assert probe["model"] == "KP115(US)"
        assert probe["name"] == "Kettle Plug"
        assert probe["device_type"] == "plug"
        assert probe["has_emeter"] is True

        client = TpLinkLanClient(TpLinkConfig(host="127.0.0.1", port=port))
        status = await client.query_status()
        assert status["emeter"]["power_mw"] == 975400

        await client.set_relay_state(False)
        assert state["sysinfo"]["relay_state"] == 0
        await client.set_relay_state(True)
        assert state["sysinfo"]["relay_state"] == 1
    finally:
        server.close()
        await server.wait_closed()

    bad = await probe_tplink_lan("127.0.0.1", port=1, timeout=0.25)
    assert bad["reachable"] is False


@pytest.mark.asyncio
async def test_kasa_bulb_probe_and_light_commands() -> None:
    server, port, state = await _start_fake_kasa_bulb_server()
    try:
        probe = await probe_tplink_lan("127.0.0.1", port=port, timeout=2.0)
        assert probe["reachable"] is True
        assert probe["device_type"] == "bulb"
        assert probe["mac"] == "50C7BF112299"

        client = TpLinkLanClient(TpLinkConfig(host="127.0.0.1", port=port))
        await client.query_status()
        await client.set_brightness(42)
        assert state["sysinfo"]["light_state"]["brightness"] == 42

        await client.set_light_state(on=True, hue=120, saturation=100)
        assert state["sysinfo"]["light_state"]["hue"] == 120
        assert state["sysinfo"]["light_state"]["saturation"] == 100
        assert state["sysinfo"]["light_state"]["color_temp"] == 0

        await client.set_light_state(color_temp=4000)
        assert state["sysinfo"]["light_state"]["color_temp"] == 4000
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_tapo_klap_v2_http_client_end_to_end() -> None:
    auth = klap_auth_hash("tapo@example.com", "tapo-pass")
    device_state = {
        "device_id": "8022TAPO1234",
        "mac": "AA-BB-CC-11-22-33",
        "model": "P110",
        "type": "SMART.TAPOPLUG",
        "nickname": "VGFwbyBQbHVn",  # base64("Tapo Plug")
        "device_on": True,
    }
    sessions: dict[str, dict[str, Any]] = {}

    async def handle_hs1(request: web.Request) -> web.Response:
        local_seed = await request.read()
        remote_seed = os.urandom(16)
        sid = "SESSION42"
        material = local_seed + remote_seed + auth
        iv_hash = hashlib.sha256(b"iv" + material).digest()
        sessions[sid] = {
            "local_seed": local_seed,
            "remote_seed": remote_seed,
            "key": hashlib.sha256(b"lsk" + material).digest()[:16],
            "iv_prefix": iv_hash[:12],
            "sig_key": hashlib.sha256(b"ldk" + material).digest()[:28],
        }
        server_hash = hashlib.sha256(local_seed + remote_seed + auth).digest()
        resp = web.Response(body=remote_seed + server_hash)
        resp.set_cookie("TP_SESSIONID", sid)
        return resp

    async def handle_hs2(request: web.Request) -> web.Response:
        sid = request.cookies.get("TP_SESSIONID", "")
        sess = sessions.get(sid)
        body = await request.read()
        if not sess:
            return web.Response(status=403)
        expected = hashlib.sha256(sess["remote_seed"] + sess["local_seed"] + auth).digest()
        if body != expected:
            return web.Response(status=403)
        return web.Response(status=200)

    async def handle_req(request: web.Request) -> web.Response:
        sid = request.cookies.get("TP_SESSIONID", "")
        sess = sessions.get(sid)
        if not sess:
            return web.Response(status=403)
        seq = int(request.query["seq"])
        seq_bytes = struct.pack(">i", seq)
        iv = sess["iv_prefix"] + seq_bytes
        raw = await request.read()
        sig, ct = raw[:32], raw[32:]
        if sig != hashlib.sha256(sess["sig_key"] + seq_bytes + ct).digest():
            return web.Response(status=403)
        dec = Cipher(algorithms.AES(sess["key"]), modes.CBC(iv)).decryptor()
        padded = dec.update(ct) + dec.finalize()
        unpadder = sym_padding.PKCS7(128).unpadder()
        req_json = json.loads((unpadder.update(padded) + unpadder.finalize()).decode("utf-8"))

        method = req_json.get("method")
        if method == "get_device_info":
            out = {"error_code": 0, "result": dict(device_state)}
        elif method == "get_energy_usage":
            out = {"error_code": 0, "result": {"current_power": 15400, "today_energy": 250}}
        elif method == "set_device_info":
            device_state.update(req_json.get("params") or {})
            out = {"error_code": 0}
        else:
            out = {"error_code": -1001}

        out_bytes = json.dumps(out).encode("utf-8")
        padder = sym_padding.PKCS7(128).padder()
        out_pad = padder.update(out_bytes) + padder.finalize()
        enc = Cipher(algorithms.AES(sess["key"]), modes.CBC(iv)).encryptor()
        out_ct = enc.update(out_pad) + enc.finalize()
        out_sig = hashlib.sha256(sess["sig_key"] + seq_bytes + out_ct).digest()
        return web.Response(body=out_sig + out_ct)

    app = web.Application()
    app.router.add_post("/app/handshake1", handle_hs1)
    app.router.add_post("/app/handshake2", handle_hs2)
    app.router.add_post("/app/request", handle_req)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    try:
        client = TpLinkLanClient(
            TpLinkConfig(
                host="127.0.0.1",
                port=port,
                username="tapo@example.com",
                password="tapo-pass",
                protocol="klap",
            )
        )
        status = await client.query_status()
        assert status["protocol"] == "klap"
        assert client.name == "Tapo Plug"
        assert client.mac == "AABBCC112233"
        assert status["emeter"]["current_power"] == 15400

        await client.set_relay_state(False)
        assert device_state["device_on"] is False
    finally:
        await runner.cleanup()


def test_converter_specs_rgb_hsv_and_dft_on_state() -> None:
    # Verify RGB <-> HSV roundtrips for primary colors and white.
    for rgb in (0xFF0000, 0x00FF00, 0x0000FF, 0xFFFFFF):
        hue, sat = rgb_int_to_hsv(rgb)
        assert hsv_to_rgb_int(hue, sat) == rgb

    # Plug SPEC_DOC generates primary switch + 4 power-consumption sensors.
    plug_entities = build_entities(parse_spec(SPEC_DOC_PLUG), MODEL_PLUG, hide_non_standard=False)
    plug_switch = next(e for e in plug_entities if e.platform is EntityPlatform.SWITCH)
    assert plug_switch.primary is True
    assert plug_switch.siid == 2
    sensors = {e.device_class for e in plug_entities if e.platform is EntityPlatform.SENSOR}
    assert {"energy", "power", "voltage", "current"} <= sensors

    # Bulb SPEC_DOC generates light entity with brightness, CT, and RGB.
    bulb_entities = build_entities(parse_spec(SPEC_DOC_BULB), MODEL_BULB, hide_non_standard=False)
    light = next(e for e in bulb_entities if e.platform is EntityPlatform.LIGHT)
    assert light.options["brightness_range"] == (1.0, 100.0)
    assert light.options["color_temp_kelvin"] == (2500.0, 9000.0)
    assert light.options["color_mode_rgb"] is True

    # Verify dft_on_state decoding when Kasa bulb is off.
    conv = TpLinkConverter()
    pvs, _ = conv.decode(
        {
            "is_bulb": True,
            "light_state": {
                "on_off": 0,
                "dft_on_state": {"brightness": 35, "color_temp": 3200, "hue": 0, "saturation": 0},
            },
        }
    )
    by_prop = {(pv.key.siid, pv.key.piid): pv.value for pv in pvs}
    assert by_prop[LIGHT_ON] is False
    assert by_prop[LIGHT_BRIGHTNESS] == 35
    assert by_prop[LIGHT_COLOR_TEMP] == 3200


@pytest.mark.asyncio
async def test_tplink_transport_plug_and_bulb_bus_hub() -> None:
    plug_srv, plug_port, plug_state = await _start_fake_kasa_plug_server()
    bulb_srv, bulb_port, bulb_state = await _start_fake_kasa_bulb_server()
    try:
        bus = EventBus()
        specs = SpecLoader(fetcher=None)
        tr = TpLinkTransport(
            bus,
            [
                TpLinkConfig(
                    host="127.0.0.1",
                    port=plug_port,
                    mac="50:c7:bf:aa:bb:cc",
                    poll_interval=10.0,
                ),
                TpLinkConfig(
                    host="127.0.0.1",
                    port=bulb_port,
                    mac="50:c7:bf:11:22:99",
                    model=MODEL_BULB,
                    password="hidden-password",
                    poll_interval=10.0,
                ),
            ],
            spec_loader=specs,
        )
        hub = Hub(bus, TransportRouter([tr], bus), spec_loader=specs)
        hub.start()

        dev_events: list = []
        avail_events: list = []
        prop_events: list = []
        bus.subscribe(DEVICES, dev_events.append)
        bus.subscribe(AVAILABILITY, avail_events.append)
        bus.subscribe(PROP, prop_events.append)

        await tr.start()
        plug_did = f"{DID_PREFIX}50C7BFAABBCC"
        bulb_did = f"{DID_PREFIX}50C7BF112299"
        assert tr.can_reach(plug_did)
        assert tr.can_reach(bulb_did)
        assert hub.device(plug_did).urn == URN_PLUG
        assert hub.device(bulb_did).urn == URN_BULB

        plug_pvs = await tr.get_props(
            [
                PropKey(plug_did, *PLUG_ON),
                PropKey(plug_did, *PLUG_ENERGY_KWH),
                PropKey(plug_did, *PLUG_POWER_W),
                PropKey(plug_did, *PLUG_VOLTAGE_V),
                PropKey(plug_did, *PLUG_CURRENT_A),
            ]
        )
        assert [p.value for p in plug_pvs] == [True, 12.345, 975.4, 230.5, 4.25]

        res_plug = await tr.set_props([PropValue(PropKey(plug_did, *PLUG_ON), False)])
        assert [r.code for r in res_plug] == [0]
        assert plug_state["sysinfo"]["relay_state"] == 0

        bulb_pvs = await tr.get_props(
            [
                PropKey(bulb_did, *LIGHT_ON),
                PropKey(bulb_did, *LIGHT_BRIGHTNESS),
                PropKey(bulb_did, *LIGHT_COLOR_RGB),
            ]
        )
        assert [p.value for p in bulb_pvs] == [True, 65, 0x0000FF]

        res_bulb = await tr.set_props(
            [
                PropValue(PropKey(bulb_did, *LIGHT_BRIGHTNESS), 85),
                PropValue(PropKey(bulb_did, *LIGHT_COLOR_RGB), 0xFF0000),
            ]
        )
        assert [r.code for r in res_bulb] == [0, 0]
        assert bulb_state["sysinfo"]["light_state"]["brightness"] == 85
        assert bulb_state["sysinfo"]["light_state"]["hue"] == 0
        assert bulb_state["sysinfo"]["light_state"]["saturation"] == 100

        res_ct = await tr.set_props([PropValue(PropKey(bulb_did, *LIGHT_COLOR_TEMP), 3000)])
        assert [r.code for r in res_ct] == [0]
        assert bulb_state["sysinfo"]["light_state"]["color_temp"] == 3000

        snap = tr.snapshot()
        assert len(snap["devices"]) == 2
        assert "hidden-password" not in json.dumps(snap)
        assert any(pv.key == PropKey(bulb_did, *LIGHT_BRIGHTNESS) and pv.value == 85 for pv in prop_events)
        assert any(ev[0] == plug_did and ev[1] is True for ev in avail_events)
        await tr.stop()
    finally:
        plug_srv.close()
        bulb_srv.close()
        await plug_srv.wait_closed()
        await bulb_srv.wait_closed()


@pytest.mark.asyncio
async def test_tplink_platform_registry_discovery_and_entry_options() -> None:
    plat = tplink_pkg.platform
    assert isinstance(plat, TpLinkPlatform)
    assert plat.name == "tplink"
    assert plat.title == "TP-Link"
    assert plat.handles(MODEL_PLUG)
    assert plat.handles(MODEL_BULB)
    assert plat.converter_for(MODEL_PLUG) is not None
    assert plat.converter_for(MODEL_BULB) is not None

    reg = PlatformRegistry()
    reg.register(plat)
    assert reg.for_model(MODEL_PLUG) is not None
    assert reg.for_model(MODEL_BULB) is not None

    assert entry_platform_options({}) is None
    assert entry_platform_options({"tplink": {"enabled": False, "host": "192.0.2.10"}}) is None
    assert entry_platform_options({"tplink": {"devices": []}}) is None

    opts = entry_platform_options(
        {
            "tplink": {
                "enabled": True,
                "devices": [
                    {"host": "192.0.2.10", "mac": "50c7bfaabbcc", "name": "Desk Plug"},
                    {
                        "host": "192.0.2.11",
                        "protocol": "klap",
                        "username": "u@example.com",
                        "password": "secret",
                        "model": MODEL_BULB,
                    },
                    {"host": "192.0.2.12", "enabled": False},
                ],
            }
        }
    )
    assert opts == {
        "enabled": True,
        "transports": {
            "lan": [
                {
                    "host": "192.0.2.10",
                    "port": DEFAULT_PORT,
                    "mac": "50c7bfaabbcc",
                    "name": "Desk Plug",
                },
                {
                    "host": "192.0.2.11",
                    "port": KLAP_PORT,
                    "username": "u@example.com",
                    "password": "secret",
                    "model": MODEL_BULB,
                    "protocol": "klap",
                },
            ]
        },
    }

    rep = build_platform_transports(reg, {"tplink": opts}, EventBus())
    assert not rep.errors
    assert len(rep.transports) == 2
    assert isinstance(rep.transports[0].transport, TpLinkTransport)
    devs = await rep.transports[0].transport.list_devices()
    assert [d.did for d in devs] == [f"{DID_PREFIX}50C7BFAABBCC"]

    # Active discovery is gated by allow_active=True.
    assert await plat.discover(DiscoveryContext(allow_active=False)) == []

    class _DummyDgram:
        def sendto(self, _data: bytes, _addr: tuple[str, int]) -> None:
            pass

        def close(self) -> None:
            pass

    async def _fake_ep(proto_factory, **_kw):
        return _DummyDgram(), proto_factory()

    async def _fake_browse(svc_type: str, _timeout: float) -> list[ServiceInfo]:
        if svc_type == "_tplink._tcp.local.":
            return [
                ServiceInfo(
                    type=svc_type,
                    name="Hallway Bulb",
                    host="192.0.2.30",
                    port=9999,
                    properties={"mac": "50:C7:BF:77:88:99", "model": "KL130"},
                )
            ]
        return []

    discovered = await plat.discover(
        DiscoveryContext(
            allow_active=True,
            timeout=0.02,
            browse=_fake_browse,
            extra={"create_datagram_endpoint": _fake_ep},
        )
    )
    assert len(discovered) == 1
    assert discovered[0].did == f"{DID_PREFIX}50C7BF778899"
    assert discovered[0].model == MODEL_BULB
