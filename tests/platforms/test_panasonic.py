"""Comprehensive tests for Panasonic platform (Mainland China Cloud + Overseas ECHONET Lite & TaiSEIA 101)."""
from __future__ import annotations



import asyncio
import contextlib
import hashlib
from pathlib import Path
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

import aiohttp

from custom_components.unihome.ecosystems.aqara import platform_options
from custom_components.unihome.ecosystems.lan_brands import (
    LAN_BRANDS,
    async_handle_lan_brands_action,
    async_scan_lan_brands,
    build_lan_brands_summary,
    extract_ha_brand_hints,
)
from custom_components.unihome.ecosystems.panasonic_cloud import panasonic_manager
from unihome.core.bus import PROP, EventBus
from unihome.core.entities import Platform as EntityPlatform, build_entities
from unihome.core.spec import SpecLoader, parse_spec
from unihome.core.types import PropKey, PropValue
from unihome.platforms.panasonic import (
    ALL_PANASONIC_MODELS,
    AUTH_ERROR_CODES,
    CHINA_PROTOCOLS,
    ECHONET_PORT,
    PANASONIC_MANUFACTURER_CODE,
    PSMARTCLOUD_CERT_SHA256,
    TAISEIA_PORT,
    EchonetDiscoveryInfo,
    PanasonicChinaCloudTransport,
    PanasonicChinaCredentials,
    PanasonicChinaSession,
    PanasonicCloudDeviceConfig,
    PanasonicLanConfig,
    PanasonicLanTransport,
    TaiseiaClient,
    TaiseiaDiscoveryInfo,
    async_discover_echonet,
    async_discover_panasonic,
    async_discover_taiseia,
    decode_eoj_state,
    decode_frame,
    decode_taiseia_state,
    detect_device_subtype,
    encode_eoj_command,
    encode_frame,
    encode_taiseia_commands,
    entry_platform_options,
    filter_invalid_sentinels,
    make_did,
    make_pdu,
    parse_all_states,
    parse_pdu_hex,
    probe_panasonic_lan,
    resolve_protocol,
    spec_doc_for,
    triple_md5_password,
)
from unihome.platforms.panasonic.echonet import (
    DEOJ_NODE_PROFILE,
    ESV_GET,
    ESV_GET_RES,
    ESV_SET_RES,
    ESV_SETC,
)
from unihome.platforms.registry import default_registry
_ROOT = Path(__file__).resolve().parents[2]
_ECO_VIEW = _ROOT / "custom_components" / "unihome" / "frontend" / "ecosystems-view.js"
# --------------------------------------------------------------------------- Helpers


class _FakeUdpTransport:
    def __init__(self, proto: asyncio.DatagramProtocol, responder) -> None:
        self.proto = proto
        self.responder = responder
        self.sent: list[tuple[bytes, tuple[str, int] | None]] = []
        self.closed = False

    def sendto(self, data: bytes, addr=None) -> None:
        self.sent.append((bytes(data), addr))
        self.responder(self.proto, bytes(data), addr)

    def close(self) -> None:
        self.closed = True
def _fake_udp_endpoint_factory(responder):
    async def _factory(proto_cls, **kwargs):
        proto = proto_cls()
        tr = _FakeUdpTransport(proto, responder)
        proto.connection_made(tr)
        return tr, proto

    return _factory
class _MockHttpResp:
    def __init__(self, payload: dict, status: int = 200) -> None:
        self._payload = payload
        self.status = status

    async def json(self):
        return self._payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None
class _MockCloudHttpSession:
    def __init__(self, handler) -> None:
        self.handler = handler
        self.closed = False
        self.calls: list[tuple[str, dict, dict, object]] = []

    def post(self, url: str, *, json=None, headers=None, ssl=None):
        self.calls.append((url, dict(json or {}), dict(headers or {}), ssl))
        payload = self.handler(url, json or {}, headers or {}, ssl)
        return _MockHttpResp(payload)
# --------------------------------------------------------------------------- ECHONET Lite


def test_echonet_frame_codec_and_malformed_guards() -> None:
    pkt = encode_frame(
        0x1234,
        (0x01, 0x30, 0x01),
        ESV_GET,
        ((0x80, b""), (0xB3, b"\x19")),
    )
    frame = decode_frame(pkt)
    assert frame is not None
    assert frame.tid == 0x1234
    assert frame.deoj == (0x01, 0x30, 0x01)
    assert frame.esv == ESV_GET
    assert frame.props == ((0x80, b""), (0xB3, b"\x19"))

    assert decode_frame(b"short") is None
    assert decode_frame(b"\x10\x82" + b"\x00" * 10) is None
    # OPC claims 3 properties but payload truncated
    assert decode_frame(pkt[:-2] + b"\x05") is None
def test_echonet_state_codecs_across_appliances() -> None:
    # AC with signed negative outdoor temp (-5 C) and 0x7E sentinel
    st = decode_eoj_state(
        (0x01, 0x30, 0x01),
        {
            0x80: b"\x30",
            0xB0: b"\x42",
            0xB3: b"\x18",
            0xBB: b"\x1A",
            0xBE: (-5).to_bytes(1, "big", signed=True),
            0xBA: b"\x37",
            0xA0: b"\x41",
        },
    )
    assert st == {
        "power": True,
        "mode": "cool",
        "target_temp": 24.0,
        "indoor_temp": 26.0,
        "outdoor_temp": -5.0,
        "humidity": 55.0,
        "fan_level": "auto",
    }
    sent_st = decode_eoj_state((0x01, 0x30, 0x01), {0xBE: b"\x7E", 0xB3: b"\xFF"})
    assert sent_st == {}

    pairs = encode_eoj_command((0x01, 0x30, 0x01), {"power": False, "mode": "heat", "target_temp": 22, "fan_level": "high"})
    assert (0x80, b"\x31") in pairs
    assert (0xB0, b"\x43") in pairs
    assert (0xB3, b"\x16") in pairs
    assert (0xA0, b"\x36") in pairs

    # EcoCute & Fridge
    eco = decode_eoj_state((0x02, 0x72, 0x01), {0x80: b"\x30", 0xB0: b"\x41", 0xC2: b"\x41", 0xE1: b"\x32"})
    assert eco == {"power": True, "mode": "auto", "heating": True, "water_temp": 50.0}
    frg = decode_eoj_state((0x03, 0xB7, 0x01), {0xE2: b"\x04", 0xE3: (-18).to_bytes(1, "big", signed=True)})
    assert frg == {"fridge_temp": 4.0, "freezer_temp": -18.0}
async def test_echonet_discovery_and_transport_roundtrip() -> None:
    def _responder(proto, data: bytes, addr) -> None:
        req = decode_frame(data)
        assert req is not None
        if req.deoj == DEOJ_NODE_PROFILE and req.esv == ESV_GET:
            # First packet: Daikin/other vendor (filtered out); Second: Panasonic multi-EOJ node
            other = encode_frame(
                req.tid,
                req.seoj,
                ESV_GET_RES,
                ((0x8A, b"\x00\x00\x08"), (0xD6, b"\x01\x01\x30\x01"), (0x83, b"\xAA")),
                seoj=DEOJ_NODE_PROFILE,
            )
            proto.datagram_received(other, ("10.0.0.99", ECHONET_PORT))

            pana = encode_frame(
                req.tid,
                req.seoj,
                ESV_GET_RES,
                (
                    (0x8A, PANASONIC_MANUFACTURER_CODE),
                    (0xD6, b"\x03\x01\x30\x01\x01\x35\x01\x02\x72\x01"),
                    (0x83, b"\xFE\x00\x01\x02"),
                ),
                seoj=DEOJ_NODE_PROFILE,
            )
            proto.datagram_received(pana, ("10.0.0.50", ECHONET_PORT))
        elif req.deoj == (0x01, 0x30, 0x01) and req.esv == ESV_GET:
            rsp = encode_frame(
                req.tid,
                req.seoj,
                ESV_GET_RES,
                ((0x80, b"\x30"), (0xB0, b"\x42"), (0xB3, b"\x19"), (0xBB, b"\x1A"), (0xA0, b"\x33")),
                seoj=(0x01, 0x30, 0x01),
            )
            proto.datagram_received(rsp, ("10.0.0.50", ECHONET_PORT))
        elif req.deoj == (0x01, 0x30, 0x01) and req.esv == ESV_SETC:
            rsp = encode_frame(req.tid, req.seoj, ESV_SET_RES, (), seoj=(0x01, 0x30, 0x01))
            proto.datagram_received(rsp, ("10.0.0.50", ECHONET_PORT))

    factory = _fake_udp_endpoint_factory(_responder)
    found = await async_discover_echonet(timeout=0.08, create_datagram_endpoint=factory)
    assert len(found) == 1
    assert found[0].host == "10.0.0.50"
    assert found[0].manufacturer_code == "00000B"
    assert found[0].primary_eoj == (0x01, 0x30, 0x01)
    assert found[0].model == "panasonic.ac.lan"

    bus = EventBus()
    specs = SpecLoader(fetcher=None, cache_dir=None)
    seen_props: list[PropValue] = []
    bus.subscribe(PROP, lambda pv: seen_props.append(pv))

    tr = PanasonicLanTransport(
        bus,
        [PanasonicLanConfig(host="10.0.0.50", protocol="echonet", poll_interval=60.0)],
        spec_loader=specs,
        create_datagram_endpoint=factory,
    )
    await tr.start()
    await tr.ping(make_did("10.0.0.50"))
    vals = await tr.get_props([PropKey(make_did("10.0.0.50"), 2, 3)])
    assert vals[0].value == 25.0

    set_res = await tr.set_props([PropValue(PropKey(make_did("10.0.0.50"), 2, 3), 23.0)])
    assert set_res[0].code == 0
    await tr.stop()
    assert tr._poll_task is None
# --------------------------------------------------------------------------- TaiSEIA 101


def test_taiseia_pdu_and_register_codecs() -> None:
    pkt = make_pdu(0x00, 0x08, 0xFFFF, write=False)
    assert pkt.hex().upper() == "060008FFFF0E"

    wr = make_pdu(1, 0x03, 25, write=True)
    assert wr[0] == 0x06 and wr[1] == 1 and wr[2] == 0x83 and wr[4] == 25
    assert parse_pdu_hex("FFFFFFFFFFFF") is None
    # Bit 0x7F rejection
    rej = bytes((0x06, 0x01, 0xFF, 0x00, 0x00))
    rej_cs = 0
    for b in rej:
        rej_cs ^= b
    assert parse_pdu_hex((rej + bytes((rej_cs,))).hex()) is None

    # AllStates response: sid 0=1, 1=0 (cool), 3=26, 4=28
    body = bytearray((0x04, 0x01, 0x08, 0x00, 0x00, 0x01, 0x01, 0x00, 0x00, 0x03, 0x00, 0x1A, 0x04, 0x00, 0x1C))
    cs = 0
    for b in body:
        cs ^= b
    parsed = parse_pdu_hex((bytes(body) + bytes((cs,))).hex())
    assert parsed is not None
    regs = parse_all_states(parsed)
    assert decode_taiseia_state(1, regs) == {
        "power": True,
        "mode": "cool",
        "target_temp": 26.0,
        "indoor_temp": 28.0,
    }
    dehum = decode_taiseia_state(4, {0x00: 1, 0x04: 55, 0x07: 62, 0x0A: 0, 0x0D: 1, 0x0E: 2, 0x53: 18})
    assert dehum["target_humidity"] == 55 and dehum["tank_full"] is False and dehum["pm25"] == 18
    assert (0x03, 24) in encode_taiseia_commands(1, {"power": True, "mode": "heat", "target_temp": 24, "nanoe": True})
    assert encode_taiseia_commands(4, {"target_humidity": 50}) == [(0x04, 50)]
    assert encode_taiseia_commands(8, {"fan_level": "level_3"}) == [(0x01, 3)]
    assert encode_taiseia_commands(0x0E, {"fan_level": "auto"}) == [(0x02, 0)]
async def test_taiseia_bare_lf_server_and_ssdp_and_transport() -> None:
    writes: list[str] = []

    def _build_all_states_hex() -> str:
        raw = bytearray((0x12, 0x01, 0x08, 0x00, 0x00, 0x01, 0x01, 0x00, 0x00, 0x02, 0x00, 0x02, 0x03, 0x00, 0x18, 0x04, 0x00, 0x1B))
        cs = 0
        for b in raw:
            cs ^= b
        return (bytes(raw) + bytes((cs,))).hex().upper()

    async def _handle_conn(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw_req = await reader.readuntil(b"\r\n\r\n")
            head = raw_req.decode("ascii", errors="replace")
            if "GET /device.xml" in head:
                xml = b"<root><device><modelName>CZ-T006</modelName><modelDescription>SW_VER 1.2</modelDescription><UDN>uuid:upnp-112233AABBCC</UDN></device></root>"
                # Bare-LF headers just like real CZ-T006 firmware
                rsp = (
                    f"HTTP/1.1 200 OK\nContent-Type: text/xml\nContent-Length: {len(xml)}\n\n"
                ).encode("ascii") + xml
                writer.write(rsp)
                await writer.drain()
            elif "POST /SmartHome/Control" in head:
                clen = 0
                for ln in head.splitlines():
                    if ln.lower().startswith("content-length:"):
                        clen = int(ln.split(":", 1)[1].strip())
                body = (await reader.readexactly(clen)).decode("utf-8", errors="replace")
                hex_val = body.split("<NewSaanetValue>", 1)[1].split("</NewSaanetValue>", 1)[0]
                if hex_val == "060008FFFF0E":
                    ret_hex = _build_all_states_hex()
                else:
                    writes.append(hex_val)
                    # Echo back valid write-ack PDU
                    ret_hex = "060103001612"
                    raw_b = bytearray.fromhex(hex_val)
                    raw_b[2] &= 0x7F
                    cs = 0
                    for b in raw_b[:-1]:
                        cs ^= b
                    raw_b[-1] = cs
                    ret_hex = raw_b.hex().upper()
                soap = f"<s:Envelope><s:Body><u:SetSaanetResponse><RetSaanetValue>{ret_hex}</RetSaanetValue></u:SetSaanetResponse></s:Body></s:Envelope>".encode()
                rsp = (
                    f"HTTP/1.1 200 OK\nContent-Type: text/xml\nContent-Length: {len(soap)}\n\n"
                ).encode("ascii") + soap
                writer.write(rsp)
                await writer.drain()
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    srv = await asyncio.start_server(_handle_conn, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    try:
        cli = TaiseiaClient("127.0.0.1", port, timeout=2.0)
        info = await cli.probe()
        assert info.mac == "11:22:33:aa:bb:cc"
        assert info.type_id == 1
        assert info.model == "panasonic.ac.lan"

        # SSDP discovery with vendor typo ST 'airconditonDevice:1'
        def _ssdp_resp(proto, data: bytes, addr) -> None:
            if b"airconditonDevice:1" in data:
                pkt = (
                    f"HTTP/1.1 200 OK\r\nLOCATION: http://127.0.0.1:{port}/device.xml\r\n"
                    "ST: urn:schemas-upnp-org:device:airconditonDevice:1\r\n\r\n"
                ).encode("ascii")
                proto.datagram_received(pkt, ("127.0.0.1", 1900))

        ssdp_devs = await async_discover_taiseia(
            timeout=0.05,
            create_datagram_endpoint=_fake_udp_endpoint_factory(_ssdp_resp),
        )
        assert len(ssdp_devs) == 1 and ssdp_devs[0].port == port

        # Concurrent unified LAN discovery (ECHONET + TaiSEIA)
        uni = await async_discover_panasonic(
            echonet_fn=lambda: asyncio.sleep(0, result=[
                EchonetDiscoveryInfo(
                    host="10.0.0.50", port=3610, manufacturer_code="00000B",
                    uid="U1", eojs=((0x01, 0x30, 0x01),), primary_eoj=(0x01, 0x30, 0x01),
                    model="panasonic.ac.lan", name="Echo",
                )
            ]),
            taiseia_fn=lambda: asyncio.sleep(0, result=ssdp_devs),
        )
        assert {d.protocol for d in uni} == {"echonet", "taiseia"}

        # Auto-probe & Transport roundtrip on TaiSEIA
        probe_res = await probe_panasonic_lan(
            "127.0.0.1",
            port=port,
            protocol="taiseia",
            timeout=1.5,
        )
        assert probe_res["reachable"] is True and probe_res["protocol"] == "taiseia"

        bus = EventBus()
        tr = PanasonicLanTransport(
            bus,
            [PanasonicLanConfig(host="127.0.0.1", port=port, protocol="taiseia", poll_interval=60.0)],
            spec_loader=SpecLoader(fetcher=None, cache_dir=None),
        )
        await tr.start()
        did = make_did("127.0.0.1")
        await tr.ping(did)
        got = await tr.get_props([PropKey(did, 2, 3)])
        assert got[0].value == 24.0
        wr = await tr.set_props([PropValue(PropKey(did, 2, 3), 22.0)])
        assert wr[0].code == 0
        assert writes and writes[-1].startswith("0601830016")
        await tr.stop()
    finally:
        srv.close()
        await srv.wait_closed()
# --------------------------------------------------------------------------- Mainland China Cloud


def test_china_all_9_categories_and_3tier_detection_and_payloads() -> None:
    expected_cases = [
        ("AA_0100_01", {"devSubTypeId": "NR-W461BF"}, "FRIDGE_0100"),
        ("AA_0600_01", {}, "WASHER_0600"),
        ("AA_0610_01", {}, "DRYER_0610"),
        ("AA_0630_01", {}, "KNOB_0630"),
        ("AA_0800_01", {"devSubTypeId": "LD5C-X01"}, "LD5C_X"),
        ("AA_0850_01", {"statusAll": {"oaFilExPM": 1, "filSet": 2}}, "SMALLERV"),
        ("AA_0810_01", {"devSubTypeId": "F-VXR110C"}, "VXR110C"),
        ("AA_0810_02", {"devSubTypeId": "F-PXP60C"}, "PXP60C"),
        ("AA_0820_01", {"devSubTypeId": "FV-54BA1C"}, "YUBA_54BA1C"),
        ("AA_0830_01", {"devSubTypeId": "AIRCLE"}, "AIR_CLEANER_0830"),
        ("AA_0840_01", {"devSubTypeId": "FE-Z16C"}, "HUMIDIFIER_0840"),
        ("AA_0900_01", {"devSubTypeId": "AIRCONCOMMON"}, "AC_SPLIT_0900"),
        ("AA_0900_02", {}, "AC_DUCTED_0900"),
        ("AA_9999_01", {}, "UNSUPPORTED"),
    ]
    for did, info, expected in expected_cases:
        assert detect_device_subtype(did, info) == expected
    assert len(CHINA_PROTOCOLS) == 23

    # Sparse payload (0840 humidifier / 0630 knob)
    humi_p = resolve_protocol("AA_0840_01", "HUMIDIFIER_0840")
    from unihome.platforms.panasonic import build_control_request

    req_h, _ = build_control_request(
        humi_p, usr_id="u1", device_id="AA_0840_01", token="t1", changes={"humidSet": 5}
    )
    assert set(req_h["params"].keys()) == {"humidSet", "deviceId", "token", "usrId"}
    assert "tH1" not in req_h["params"]

    # Full-bean RMW + status_to_set_snapshot_map (0600 washer)
    wsh_p = resolve_protocol("AA_0600_01", "WASHER_0600")
    req_w, _ = build_control_request(
        wsh_p,
        usr_id="u1",
        device_id="AA_0600_01",
        token="t1",
        changes={"powerStatus": 1},
        current_state={"washCycleOrg": 2, "rinseCycleOrg": 3},
    )
    assert req_w["usrId"] == "u1"
    assert req_w["params"]["washCycle"] == 2
    assert req_w["params"]["rinseCycle"] == 3
    assert req_w["params"]["powerStatus"] == 1

    # Sentinel filtering (127/255/65535 -> None)
    filtered = filter_invalid_sentinels({"oaTeC": 127, "raHumC": 255, "pm": 65535, "ok": 42, "flag": False})
    assert filtered == {"oaTeC": None, "raHumC": None, "pm": None, "ok": 42, "flag": False}
async def test_china_single_session_triple_md5_cooldown_and_cloud_transport() -> None:
    # Verify exact triple-MD5 formula
    t_md5 = triple_md5_password("13800138000", "secret123", "SALT")
    p1 = hashlib.md5(b"secret123").hexdigest().upper()
    p2 = hashlib.md5((p1 + "13800138000").encode()).hexdigest().upper()
    assert t_md5 == hashlib.md5((p2 + "SALT").encode()).hexdigest().upper()

    login_calls = 0
    now_clock = [1000.0]
    persisted: list[PanasonicChinaCredentials] = []
    status_calls = 0

    def _handler(url: str, body: dict, headers: dict, ssl_obj):
        nonlocal login_calls, status_calls
        assert isinstance(ssl_obj, aiohttp.Fingerprint)
        assert ssl_obj.fingerprint == bytes.fromhex(PSMARTCLOUD_CERT_SHA256)
        if url.endswith("/UsrGetToken"):
            return {"results": {"token": "TOK1"}}
        if url.endswith("/UsrLogin"):
            login_calls += 1
            return {
                "results": {
                    "usrId": "usr_1",
                    "ssId": f"SSID_{login_calls}",
                    "familyId": "fam_1",
                    "realFamilyId": "rfam_1",
                }
            }
        if url.endswith("/UsrGetBindDevInfo"):
            return {
                "results": {
                    "devList": [
                        {
                            "deviceId": "AA_0900_01",
                            "params": {
                                "token": "dev_tok_1",
                                "deviceName": "Living Room AC",
                                "devSubTypeId": "AIRCONCOMMON",
                            },
                        }
                    ]
                }
            }
        if url.endswith("/ACDevGetStatusInfoAW"):
            status_calls += 1
            if status_calls == 1:
                return {"errorCode": "4102"}
            if status_calls == 3:
                return {"errorCode": "3003"}
            return {
                "results": {
                    "runStatus": 48,
                    "runMode": 66,
                    "setTemperature": 50,
                    "inhaleTemperature": 54,
                    "nanoe": 1,
                }
            }
        if url.endswith("/ACDevSetStatusNewProtocol"):
            return {"errorCode": "0"}
        raise AssertionError(f"unexpected URL {url}")

    http_sess = _MockCloudHttpSession(_handler)
    sess = PanasonicChinaSession(
        http_sess,
        on_update=lambda c: persisted.append(c),
        clock=lambda: now_clock[0],
        relogin_cooldown_s=300.0,
    )
    creds, devs = await sess.async_login("13800138000", "secret123")
    assert creds.ss_id == "SSID_1" and creds.device_tokens["AA_0900_01"] == "dev_tok_1"
    assert len(devs) == 1 and len(persisted) == 1
    assert "4102" in AUTH_ERROR_CODES

    bus = EventBus()
    specs = SpecLoader(fetcher=None, cache_dir=None)
    tr = PanasonicChinaCloudTransport(
        bus,
        [
            PanasonicCloudDeviceConfig(
                device_id="AA_0900_01",
                name="Living Room AC",
                subtype="AC_SPLIT_0900",
                dev_sub_type_id="AIRCONCOMMON",
                model="panasonic.ac.cloud",
            )
        ],
        session=sess,
        spec_loader=specs,
        poll_interval=60.0,
    )

    # First poll gets 4102 -> past cooldown? No, advance 305s so silent re-login runs ONCE
    now_clock[0] = 1305.0
    await tr.poll_once()
    assert login_calls == 2
    did = make_did("AA_0900_01")
    vals = await tr.get_props([PropKey(did, 2, 1), PropKey(did, 2, 3)])
    assert vals[0].value is True and vals[1].value == 25.0

    # Immediate 3003 inside 300s cooldown must NOT trigger a 3rd UsrLogin
    now_clock[0] = 1350.0
    await tr.poll_once()
    assert login_calls == 2

    # Write target temp 23.0 -> 46 in half-degrees
    res = await tr.set_props([PropValue(PropKey(did, 2, 3), 23.0)])
    assert res[0].code == 0
    await tr.stop()
# --------------------------------------------------------------------------- UniHome Registry, Spec Compilation, Ecosystem & UI


def test_registry_specs_and_platform_options() -> None:
    reg = default_registry()
    assert not reg.errors
    assert "panasonic" in set(reg.names())
    assert "panasonic" in LAN_BRANDS

    plat = reg.get("panasonic")
    assert {t.name for t in plat.transports()} == {"lan", "cloud"}
    assert len(plat.catalog()) == len(ALL_PANASONIC_MODELS) == 17

    # Compile every SPEC_DOC through UniHome's real MIoT entity compiler
    compiled_platforms: dict[str, set[EntityPlatform]] = {}
    for model, _, _, _ in ALL_PANASONIC_MODELS:
        spec = parse_spec(spec_doc_for(model))
        ents = build_entities(spec, model=model)
        assert ents, f"no entities compiled for {model}"
        compiled_platforms[model] = {e.platform for e in ents}
    assert EntityPlatform.CLIMATE in compiled_platforms["panasonic.ac.lan"]
    assert EntityPlatform.FAN in compiled_platforms["panasonic.purifier.lan"]
    assert EntityPlatform.HUMIDIFIER in compiled_platforms["panasonic.humidifier.cloud"]
    assert EntityPlatform.WATER_HEATER in compiled_platforms["panasonic.water_heater.lan"]

    # entry_platform_options & platform_options
    opts = {
        "panasonic": {
            "enabled": True,
            "devices": [{"host": "10.0.0.50", "protocol": "echonet"}],
            "cloud_devices": [{"device_id": "AA_0900_01", "subtype": "AC_SPLIT_0900", "model": "panasonic.ac.cloud"}],
        }
    }
    ep = entry_platform_options(opts)
    assert ep is not None
    assert len(ep["transports"]["lan"]) == 1
    assert ep["transports"]["lan"][0]["port"] == ECHONET_PORT
    assert len(ep["transports"]["cloud"]["devices"]) == 1
    assert platform_options(opts)["panasonic"] == ep
async def test_ecosystem_lan_brands_and_cloud_store_isolation(tmp_path) -> None:
    from homeassistant.helpers.storage import Store

    # Stub Store in-memory for tests/ha/stubs if needed
    saved_stores: dict[str, dict] = {}

    async def _store_load(self):
        return saved_stores.get(self.key)

    async def _store_save(self, data):
        saved_stores[self.key] = dict(data)

    entry = SimpleNamespace(entry_id="e_pana", data={}, options={})
    hass = SimpleNamespace(
        data={},
        config_entries=SimpleNamespace(
            async_entries=lambda dom: (
                [SimpleNamespace(entry_id="e_ech", title="Panasonic AC", data={"host": "10.0.0.60"}, options={}, source="user")]
                if dom == "echonetlite"
                else []
            ),
            async_update_entry=lambda ent, options=None: setattr(ent, "options", options or {}),
        ),
    )

    hints = extract_ha_brand_hints(hass)
    assert any(h["brand"] == "panasonic" and h["ready_zero_key"] is True for h in hints)

    async def _none():
        return []

    scan = await async_scan_lan_brands(
        hass,
        {},
        discoverers={
            b: (
                (lambda: asyncio.sleep(0, result=[
                    EchonetDiscoveryInfo(
                        host="10.0.0.61",
                        port=3610,
                        manufacturer_code="00000B",
                        uid="UID1",
                        eojs=((0x01, 0x30, 0x01),),
                        primary_eoj=(0x01, 0x30, 0x01),
                        model="panasonic.ac.lan",
                        name="Panasonic ECHONET AC",
                    ),
                    TaiseiaDiscoveryInfo(
                        host="10.0.0.62",
                        port=TAISEIA_PORT,
                        mac="11:22:33:44:55:66",
                        device_id="112233445566",
                        type_id=1,
                        model="panasonic.ac.lan",
                        name="CZ-T006",
                    ),
                ]))
                if b == "panasonic"
                else _none
            )
            for b in (*LAN_BRANDS, "aqara")
        },
    )
    pana_rows = [r for r in scan["discovered"] if r["brand"] == "panasonic"]
    assert len(pana_rows) == 2
    assert all(r["ready_zero_key"] is True for r in pana_rows)

    def _cloud_handler(url: str, body: dict, headers: dict, ssl_obj):
        if url.endswith("/UsrGetToken"):
            return {"results": {"token": "T1"}}
        if url.endswith("/UsrLogin"):
            return {"results": {"usrId": "u_cn", "ssId": "ss_secret", "familyId": "f1", "realFamilyId": "rf1"}}
        if url.endswith("/UsrGetBindDevInfo"):
            return {
                "results": {
                    "devList": [
                        {
                            "deviceId": "AA_0820_01",
                            "params": {"token": "secret_dev_tok", "devSubTypeId": "FV-54BA1C", "deviceName": "Bath Heater"},
                        }
                    ]
                }
            }
        raise AssertionError(url)

    mock_http = _MockCloudHttpSession(_cloud_handler)
    sess = PanasonicChinaSession(mock_http)
    hass.data["unihome"] = {"panasonic_cloud_session": sess}

    with patch.object(Store, "async_load", _store_load), patch.object(Store, "async_save", _store_save):
        res = await async_handle_lan_brands_action(
            hass,
            entry,
            None,
            "panasonic_cloud_login",
            {"protocol": "lan_brands", "action": "panasonic_cloud_login", "config": {"username": "13800138000", "password": "pw"}},
        )
        assert res["ok"] is True and res["synced"] == 1
        assert res["panasonic_account"]["logged_in"] is True
        # Secrets must ONLY be in Store, NEVER in entry.options or WS return
        opts_dump = repr(entry.options)
        res_dump = repr(res)
        for secret in ("secret_dev_tok", "ss_secret", '"pw"'):
            assert secret not in opts_dump
            assert secret not in res_dump

        # Save a LAN device and confirm cloud_devices are preserved
        save_res = await async_handle_lan_brands_action(
            hass,
            entry,
            None,
            "save",
            {"protocol": "lan_brands", "action": "save", "brand": "panasonic", "config": {"host": "10.0.0.62", "port": TAISEIA_PORT, "protocol": "taiseia"}},
        )
        assert save_res["ok"] is True
        assert len(entry.options["panasonic"]["cloud_devices"]) == 1
        assert len(entry.options["panasonic"]["devices"]) == 1
        assert "panasonic" in build_lan_brands_summary(hass, entry.options)["brands"]

        # Logout clears Store & cloud_devices while preserving LAN device
        out_res = await async_handle_lan_brands_action(
            hass,
            entry,
            None,
            "panasonic_cloud_logout",
            {"protocol": "lan_brands", "action": "panasonic_cloud_logout"},
        )
        assert out_res["ok"] is True
        assert entry.options["panasonic"]["cloud_devices"] == []
        assert len(entry.options["panasonic"]["devices"]) == 1
        assert entry.options["panasonic"]["enabled"] is True

        # Confirm manager singleton reuse without error
        assert panasonic_manager(hass, entry) is panasonic_manager(hass, entry)


def test_ecosystems_view_renders_panasonic_zh_and_en() -> None:
    js = f"""
import {{ renderEcosystems }} from '{_ECO_VIEW.as_uri()}';
const payload = {{
  data: {{
    counts: {{ lan_brands: 1 }},
    lan_brands: {{
      total_configured: 1,
      brands: {{ panasonic: {{ devices: [{{ host: "10.0.0.61", port: 3610, name: "Living AC" }}] }} }},
      discovered: [
        {{ brand: "panasonic", host: "10.0.0.62", port: 57223, name: "CZ-T006", ready_zero_key: true, configured: false }}
      ],
      ha_hints: []
    }},
    panasonic_account: {{
      logged_in: true,
      account_hint: "138****00",
      cloud_devices: [{{ device_id: "AA_0820_01", name: "Yuba", subtype: "YUBA_54BA1C" }}]
    }},
    esphome: {{ enabled: false, nodes: [] }},
    protocols: {{}},
    appliances: [],
    cameras: []
  }},
  busy: new Set(),
  icon: (n) => `<i data-icon="${{n}}"></i>`,
  lang: "__LANG__",
  draft: {{ lb_brand: "panasonic", lb_host: "10.0.0.61" }},
}};
console.log(renderEcosystems(payload));
"""
    for lang, needle in (("zh", "松下智能家电（中国大陆云端"), ("en", "Panasonic Smart China Cloud")):
        out = subprocess.run(
            ["node", "--input-type=module", "-e", js.replace("__LANG__", lang)],
            check=True,
            capture_output=True,
            text=True,
        )
        assert needle in out.stdout
        assert 'data-fn="panasonic_login"' in out.stdout
        assert "10.0.0.61" in out.stdout


def test_panasonic_cloud_converter_all_models_roundtrip() -> None:
    from unihome.core.types import DeviceInfo, PropKey, PropValue
    from unihome.platforms.panasonic.converter import (
        CONVERTERS,
        MODEL_AC_CLOUD,
        MODEL_DRYER_CLOUD,
        MODEL_ERV_CLOUD,
        MODEL_FRIDGE_CLOUD,
        MODEL_HUMIDIFIER_CLOUD,
        MODEL_KNOB_CLOUD,
        MODEL_PURIFIER_CLOUD,
        MODEL_WASHER_CLOUD,
        MODEL_YUBA_CLOUD,
    )

    def _pvs(model: str, payload: dict, *, subtype: str = "") -> dict[tuple[int, int], object]:
        dev = DeviceInfo(did=f"panasonic:{model}", model=model, name=model, extra={"subtype": subtype})
        pvs, _ = CONVERTERS[model].decode(payload, device=dev)
        return {(pv.key.siid, pv.key.piid): pv.value for pv in pvs}

    def _enc(model: str, kv: dict[tuple[int, int], object], *, subtype: str = "") -> dict:
        dev = DeviceInfo(did=f"panasonic:{model}", model=model, name=model, extra={"subtype": subtype})
        vals = [PropValue(PropKey(dev.did, s, p), v) for (s, p), v in kv.items()]
        return CONVERTERS[model].encode_set(dev.did, vals, device=dev)

    # AC split & ducted (including windSet)
    assert _pvs(MODEL_AC_CLOUD, {"runStatus": 48, "runMode": 67, "setTemperature": 47, "windSet": 52, "inhaleTemperature": 50, "outsideTemperature": 16, "insideHumidity": 55, "nanoe": 1}, subtype="AC_SPLIT_0900") == {
        (2, 1): True, (2, 2): 4, (2, 3): 23.5, (3, 1): 3, (4, 1): 25.0, (4, 3): 8.0, (4, 2): 55.0, (5, 1): True,
    }
    assert _enc(MODEL_AC_CLOUD, {(2, 1): False, (2, 2): 4, (2, 3): 23.5, (3, 1): 3, (5, 1): True}, subtype="AC_SPLIT_0900") == {
        "runStatus": 49, "runMode": 67, "setTemperature": 47, "windSet": 52, "nanoe": 1,
    }
    assert _pvs(MODEL_AC_CLOUD, {"runStatus": 1, "runMode": 3, "setTemperature": 52, "windSet": 10}, subtype="AC_DUCTED_0900") == {
        (2, 1): True, (2, 2): 1, (2, 3): 26.0, (3, 1): 0,
    }
    assert _enc(MODEL_AC_CLOUD, {(2, 1): True, (2, 2): 1, (2, 3): 26.0, (3, 1): 0}, subtype="AC_DUCTED_0900") == {
        "runStatus": 1, "runMode": 3, "setTemperature": 52, "windSet": 10,
    }

    # ERV & Purifier
    assert _pvs(MODEL_ERV_CLOUD, {"runSta": 1, "airVo": 3, "runM": 2, "raPMC": 18, "raHumC": 48.5, "raTeC": 22.0}) == {
        (2, 1): True, (2, 2): 3, (2, 3): 2, (4, 1): 18, (4, 2): 48.5, (4, 3): 22.0,
    }
    assert _enc(MODEL_ERV_CLOUD, {(2, 1): True, (2, 2): 4, (2, 3): 1}) == {"runSta": 1, "airVo": 4, "runM": 1}
    assert _pvs(MODEL_PURIFIER_CLOUD, {"runningStatus": 1, "airVolume": 2, "runningMode": 5, "PM25Cur": 12}) == {
        (2, 1): True, (2, 2): 2, (2, 3): 5, (4, 1): 12,
    }

    # Humidifier
    assert _pvs(MODEL_HUMIDIFIER_CLOUD, {"runSta": 1, "humidSet": 4, "windVoSet": 3, "raHumC": 51}) == {
        (2, 1): True, (2, 2): 50, (2, 3): 3, (4, 1): 51.0,
    }
    assert _enc(MODEL_HUMIDIFIER_CLOUD, {(2, 1): True, (2, 2): 55, (2, 3): 2}) == {"runSta": 1, "humidSet": 5, "windVoSet": 2}

    # Fridge
    assert _pvs(MODEL_FRIDGE_CLOUD, {"PCTempSet": 4, "FCTempSet": -18, "PCTempCur": 5, "FCTempCur": -17}) == {
        (2, 1): 4.0, (2, 2): -18.0, (2, 3): 5.0, (2, 4): -17.0,
    }
    assert _enc(MODEL_FRIDGE_CLOUD, {(2, 1): 3.0, (2, 2): -20.0}) == {"PCTempSet": 3, "FCTempSet": -20}

    # Yuba (default & YUBA_54BA1C)
    assert _pvs(MODEL_YUBA_CLOUD, {"runM": 32, "warmTempset": 36, "lightSet": 1}) == {
        (2, 1): False, (2, 2): 32, (2, 3): 36.0, (3, 1): True,
    }
    assert _enc(MODEL_YUBA_CLOUD, {(2, 1): True, (2, 3): 38, (3, 1): False}, subtype="YUBA_54BA1C") == {
        "runM": 37, "warmTempset": 38, "lightSet": 0,
    }
    assert _enc(MODEL_YUBA_CLOUD, {(2, 1): False, (2, 2): 38}) == {"runM": 38}

    # Washer, Dryer, Knob
    assert _pvs(MODEL_WASHER_CLOUD, {"powerStatus": 1, "runingStage": 2, "remainTimeInMin": 45}) == {
        (2, 1): True, (2, 2): 2, (2, 3): 45,
    }
    assert _enc(MODEL_DRYER_CLOUD, {(2, 1): False}) == {"powerStatus": 0}
    assert _pvs(MODEL_KNOB_CLOUD, {"findStatus": 1, "electricity": 88}) == {(2, 1): True, (2, 2): 88}
    assert _enc(MODEL_KNOB_CLOUD, {(2, 1): True}) == {"findStatus": 1}
