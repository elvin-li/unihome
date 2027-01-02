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


@pytest.mark.asyncio
async def test_haier_v140_product_code_running_mode_and_electric_water_heater() -> None:
    from unihome.core.entities import Platform, build_entities
    from unihome.core.spec import parse_spec
    from unihome.platforms.haier.profiles import decode_cloud_value, profile_from_digital_model, profile_spec_doc
    from unihome.platforms.haier.uss import _is_lhpa200_target, encode_lhpa200_command

    assert _is_lhpa200_target("gk0gxp009") is True
    frame = encode_lhpa200_command("running_mode", "eco")
    assert b"\x5d\x04\x00\x00" in frame

    # Electric storage water heater: targetTemperature readonly + scourTargetTemp writable + heatingMode with "0"
    raw_dm = [
        {"name": "onOffStatus", "desc": "开关", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "true"}, {"data": "false"}]}},
        {"name": "targetTemperature", "desc": "目标温度", "readable": True, "writable": False, "valueRange": {"type": "STEP", "dataStep": {"minValue": 35, "maxValue": 75, "step": 1, "dataType": "int"}}},
        {"name": "currentTemperature", "desc": "当前水温", "readable": True, "writable": False, "valueRange": {"type": "STEP", "dataStep": {"minValue": 0, "maxValue": 99, "step": 1, "dataType": "int"}}},
        {"name": "scourTargetTemp", "desc": "洗浴温度", "readable": True, "writable": True, "valueRange": {"type": "STEP", "dataStep": {"minValue": 35, "maxValue": 75, "step": 1, "dataType": "int"}}},
        {"name": "heatingMode", "desc": "加热模式", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "0", "desc": "未设置"}, {"data": "1", "desc": "半胆加热"}, {"data": "2", "desc": "整胆加热"}]}},
    ]
    prof = profile_from_digital_model("EC60-EWH", "储水式电热水器", raw_dm)
    hm = next(a for a in prof.attrs if a.key == "heating_mode")
    assert hm.options == ("半胆加热", "整胆加热")
    assert decode_cloud_value(hm, "0") == "整胆加热"

    ents = build_entities(parse_spec(profile_spec_doc(prof)), prof.model, hide_non_standard=False)
    wh = next(e for e in ents if e.platform is Platform.WATER_HEATER)
    assert wh.props["target_temperature"].piid == 4  # scourTargetTemp

    # Cloud WS powers on before sending heatingMode when device is off
    sent_cmds: list[tuple[str, dict]] = []

    class _FakeWs:
        connected = True

        async def send_command(self, did: str, attrs: dict) -> bool:
            sent_cmds.append((did, dict(attrs)))
            return True

    bus = EventBus()
    tr = HaierLanTransport(bus, [HaierLanConfig(host="", mac="001122334455", model="EC60-EWH")])
    did = "haier:001122334455"
    tr._profiles[did] = prof
    tr._cloud_ws = _FakeWs()  # type: ignore[assignment]
    tr._started = True
    dev = tr._devs[did]
    dev.attrs["on_off_status"] = False
    tr._on_cloud_attrs("001122334455", {"targetTemperature": "55"})
    assert dev.attrs["scour_target_temp"] == 55.0

    hm_idx = next(i for i, a in enumerate(prof.attrs, 1) if a.key == "heating_mode")
    await tr.set_props([PropValue(PropKey(did, 2, hm_idx), "整胆加热")])
    assert sent_cmds == [("001122334455", {"onOffStatus": "true"}), ("001122334455", {"heatingMode": "2"})]
    assert frame.startswith(b"\xff\xff")


async def test_haier_self_heals_misdetected_lhpa200_washer_into_hub() -> None:
    """A Casarte washer initially saved as LHPA200-1.0HU1 self-heals to washer URN on digital-model schema."""
    from unihome.core.bus import DEVICES, EventBus
    from unihome.core.hub import Hub
    from unihome.core.spec import SpecLoader
    from unihome.platforms.haier import HaierLanConfig, HaierLanTransport
    from unihome.router import TransportRouter

    bus = EventBus()
    specs = SpecLoader(fetcher=None)
    hub = Hub(bus, TransportRouter([], bus), spec_loader=specs)
    hub.start()
    persisted: list[tuple[str, object]] = []

    def _persist(k: str, v: object) -> None:
        persisted.append((k, v))

    tr = HaierLanTransport(
        bus,
        [
            HaierLanConfig(
                host="192.0.2.215",
                mac="3429EFD175EA",
                model="LHPA200-1.0HU1",
                name="卡萨帝洗衣机",
            )
        ],
        spec_loader=specs,
        persist=_persist,
    )
    did = "haier:3429EFD175EA"
    bus.publish(DEVICES, (tr.kind, [tr._devs[did].info]))
    assert ":water-heater:" in (hub.device(did).urn or "")

    washer_dm = [
        {"name": "onOffStatus", "desc": "开关", "readable": True, "writable": True, "valueRange": {"type": "BOOLEAN"}},
        {
            "name": "washProg",
            "desc": "洗涤程序",
            "readable": True,
            "writable": True,
            "valueRange": {"type": "LIST", "dataList": [{"data": "1", "desc": "混合洗"}, {"data": "2", "desc": "快洗"}]},
        },
        {"name": "spinSpeed", "desc": "脱水转速", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "800", "desc": "800转"}]}},
        {"name": "washTemp", "desc": "洗涤温度", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "40", "desc": "40℃"}]}},
        {"name": "runningMode", "desc": "运行状态", "readable": True, "writable": False, "valueRange": {"type": "LIST", "dataList": [{"data": "1", "desc": "运行中"}]}},
    ]
    tr._on_cloud_schema("3429EFD175EA", washer_dm)
    info = hub.device(did)
    assert info is not None
    assert ":washer:" in (info.urn or "")
    assert info.model != "LHPA200-1.0HU1"
    assert ("haier_models", {did: info.model}) in persisted
    assert any(
        k == "haier_digital_model" and isinstance(v, dict) and v.get("model") == info.model
        for k, v in persisted
    )


def test_casarte_cyzw2267yyu1_dishwasher_classification() -> None:
    """Casarte CYZW2267YYU1 must classify as dishwasher (not washer) across model & digitalModel."""
    from unihome.platforms.haier.profiles import (
        fallback_profile_for_model,
        infer_haier_category_from_model,
        profile_from_digital_model,
    )

    assert infer_haier_category_from_model("CYZW2267YYU1") == "dishwasher"
    fb = fallback_profile_for_model("CYZW2267YYU1")
    assert fb.category == "dishwasher"
    assert ":dishwasher:" in fb.urn
    assert "洗碗机" in fb.title

    dm_attrs = [
        {"name": "onOffStatus", "desc": "开关", "readable": True, "writable": True, "valueRange": {"type": "BOOLEAN"}},
        {"name": "washProg", "desc": "洗涤程序", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "1", "desc": "智能洗"}]}},
        {"name": "runningMode", "desc": "运行状态", "readable": True, "writable": False, "valueRange": {"type": "LIST", "dataList": [{"data": "0", "desc": "待机"}]}},
    ]
    prof = profile_from_digital_model("CYZW2267YYU1", "卡萨帝设备", dm_attrs)
    assert prof.category == "dishwasher"
    assert ":dishwasher:" in prof.urn

    stale_prof = profile_from_digital_model(
        "CYZW2267YYU1",
        "海尔/卡萨帝洗衣机",
        [
            *dm_attrs,
            {
                "name": "dishWashProg",
                "desc": "洗涤程序",
                "readable": True,
                "writable": False,
                "valueRange": {"type": "LIST", "dataList": [{"data": "1", "desc": "智能洗"}, {"data": "2", "desc": "超净洗"}]},
            },
        ],
    )
    assert stale_prof.title == "海尔/卡萨帝洗碗机"
    assert any(a.key == "dish_wash_prog_sel" and a.platform == "select" for a in stale_prof.attrs)


async def test_fetch_china_local_key_tls_loopback_and_errors(tmp_path, monkeypatch) -> None:
    import base64
    import datetime as dt
    import ipaddress
    import json
    import ssl
    import struct
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    from unihome.platforms.haier import uss as uss_mod
    from unihome.platforms.haier.uss import _mqtt_encode_len, fetch_china_local_key

    def _make_cert(san_hosts: tuple[str, ...], cn: str):
        priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
        now = dt.datetime.now(dt.UTC)
        builder = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(priv.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5))
            .not_valid_after(now + dt.timedelta(days=1))
        )
        if san_hosts:
            sans: list[x509.GeneralName] = []
            for h in san_hosts:
                try:
                    sans.append(x509.IPAddress(ipaddress.ip_address(h)))
                except ValueError:
                    sans.append(x509.DNSName(h))
            builder = builder.add_extension(x509.SubjectAlternativeName(sans), critical=False)
        cert = builder.sign(priv, hashes.SHA256())
        cert_pem = cert.public_bytes(serialization.Encoding.PEM)
        key_pem = priv.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
        return cert_pem, key_pem

    def _mqtt_str(s: str) -> bytes:
        b = s.encode("utf-8")
        return struct.pack("!H", len(b)) + b

    async def _run_tls_server(cert_pem: bytes, key_pem: bytes, handler):
        cert_file = tmp_path / "srv.pem"
        key_file = tmp_path / "srv.key"
        cert_file.write_bytes(cert_pem)
        key_file.write_bytes(key_pem)
        srv_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        srv_ctx.load_cert_chain(certfile=str(cert_file), keyfile=str(key_file))
        cli_ctx = ssl.create_default_context(cadata=cert_pem.decode("ascii"))
        cli_ctx.check_hostname = False
        cli_ctx.verify_mode = ssl.CERT_REQUIRED
        server = await asyncio.start_server(handler, "127.0.0.1", 0, ssl=srv_ctx)
        port = server.sockets[0].getsockname()[1]
        return server, port, cli_ctx

    # 1. Happy path: QoS 1 PUBLISH with >127 byte Remaining Length delivered in small chunks.
    cert_pem, key_pem = _make_cert(("localhost", "127.0.0.1"), "localhost")

    async def _ok_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            # Read CONNECT
            hdr = await reader.readexactly(2)
            assert hdr[0] == 0x10
            rem = hdr[1] & 0x7F
            if hdr[1] & 0x80:
                b2 = await reader.readexactly(1)
                rem += (b2[0] & 0x7F) * 128
            await reader.readexactly(rem)
            writer.write(b"\x20\x02\x00\x00")
            await writer.drain()
            # Read SUBSCRIBE + PUBLISH
            for _ in range(2):
                await reader.readexactly(1)
                rlen, mult = 0, 1
                while True:
                    b = (await reader.readexactly(1))[0]
                    rlen += (b & 0x7F) * mult
                    if not (b & 0x80):
                        break
                    mult *= 128
                await reader.readexactly(rlen)
            inner = json.dumps({"key": "0123456789abcdef0123456789abcdef", "vers": 2, "errNo": 0, "pad": "x" * 120}).encode("utf-8")
            outer = json.dumps({"type": "devLocalkey", "data": base64.b64encode(inner).decode("ascii")}).encode("utf-8")
            pub_body = _mqtt_str("Client/c/Business/Down") + b"\x00\x07" + outer
            frame = b"\x32" + _mqtt_encode_len(len(pub_body)) + pub_body
            # Send fragmented so multi-byte varint reader exercises partial reads.
            for idx in range(0, len(frame), 7):
                writer.write(frame[idx : idx + 7])
                await writer.drain()
                await asyncio.sleep(0.002)
        finally:
            writer.close()

    srv, port, cli_ctx = await _run_tls_server(cert_pem, key_pem, _ok_handler)
    try:
        monkeypatch.setattr(uss_mod, "_CHINA_GW_SSL_CTX", cli_ctx)
        key, vers = await fetch_china_local_key("tok_1", "AA11BB22CC33", host="127.0.0.1", port=port, sni="localhost", timeout=3.0)
        assert key == "0123456789abcdef0123456789abcdef" and vers == 2
    finally:
        srv.close()
        await srv.wait_closed()

    # 2. CONNACK rejected
    async def _connack_rej(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.read(512)
        writer.write(b"\x20\x02\x00\x05")
        await writer.drain()
        writer.close()

    srv2, port2, cli_ctx2 = await _run_tls_server(cert_pem, key_pem, _connack_rej)
    try:
        monkeypatch.setattr(uss_mod, "_CHINA_GW_SSL_CTX", cli_ctx2)
        with pytest.raises(HaierProtocolError, match="CONNACK rejected"):
            await fetch_china_local_key("tok_1", "AA11BB22CC33", host="127.0.0.1", port=port2, sni="localhost", timeout=2.0)
    finally:
        srv2.close()
        await srv2.wait_closed()

    # 3. Hostname mismatch
    bad_cert, bad_key = _make_cert(("wrong.example.com",), "wrong.example.com")
    srv3, port3, cli_ctx3 = await _run_tls_server(bad_cert, bad_key, _connack_rej)
    try:
        monkeypatch.setattr(uss_mod, "_CHINA_GW_SSL_CTX", cli_ctx3)
        with pytest.raises(HaierProtocolError, match="hostname mismatch"):
            await fetch_china_local_key("tok_1", "AA11BB22CC33", host="127.0.0.1", port=port3, sni="localhost", timeout=2.0)
    finally:
        srv3.close()
        await srv3.wait_closed()

    # 4. Non-zero errNo rejected
    async def _err_no_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await reader.read(512)
            writer.write(b"\x20\x02\x00\x00")
            await writer.drain()
            await reader.read(512)
            inner = json.dumps({"errNo": 4001}).encode("utf-8")
            outer = json.dumps({"type": "devLocalkey", "data": base64.b64encode(inner).decode("ascii")}).encode("utf-8")
            pub_body = _mqtt_str("Client/c/Business/Down") + outer
            writer.write(b"\x30" + _mqtt_encode_len(len(pub_body)) + pub_body)
            await writer.drain()
        finally:
            writer.close()

    srv4, port4, cli_ctx4 = await _run_tls_server(cert_pem, key_pem, _err_no_handler)
    try:
        monkeypatch.setattr(uss_mod, "_CHINA_GW_SSL_CTX", cli_ctx4)
        with pytest.raises(HaierProtocolError, match="errNo=4001"):
            await fetch_china_local_key("tok_1", "AA11BB22CC33", host="127.0.0.1", port=port4, sni="localhost", timeout=2.0)
    finally:
        srv4.close()
        await srv4.wait_closed()

    # 5. Empty access_token rejected before connecting
    with pytest.raises(HaierProtocolError, match="access_token"):
        await fetch_china_local_key("", "AA11BB22CC33")


def test_haier_digital_model_boolean_and_readonly_power_does_not_hijack_primary() -> None:
    from unihome.core.entities import Platform, build_entities
    from unihome.core.spec import parse_spec
    from unihome.platforms.haier.profiles import profile_from_digital_model, profile_spec_doc

    dm = [
        {"name": "powerStatus", "desc": "供电状态", "readable": True, "writable": False, "valueRange": {"type": "BOOLEAN"}},
        {"name": "onOffStatus", "desc": "开关", "readable": True, "writable": True, "valueRange": {"type": "BOOLEAN"}},
        {
            "name": "dishWashProg",
            "desc": "洗涤程序",
            "readable": True,
            "writable": True,
            "valueRange": {"type": "LIST", "dataList": [{"data": "1", "desc": "智能洗"}]},
        },
    ]
    prof = profile_from_digital_model("EYBW15266K-T1", "海尔洗碗机", dm)
    by_key = {a.key: a for a in prof.attrs}
    assert by_key["power_status"].platform == "binary_sensor"
    assert by_key["on_off_status"].platform == "switch"

    spec = parse_spec(profile_spec_doc(prof))
    ents = build_entities(spec, prof.model, hide_non_standard=True)
    sw = next(e for e in ents if e.platform is Platform.SWITCH)
    bs = next(e for e in ents if e.platform is Platform.BINARY_SENSOR)
    assert sw.primary is True
    assert bs.primary is False


async def test_haier_transport_forwards_on_creds_updated(monkeypatch: pytest.MonkeyPatch) -> None:
    from unihome.core.bus import EventBus
    from unihome.platforms.haier import HaierLanConfig, HaierLanTransport, transport as haier_transport

    captured: dict[str, object] = {}

    class _FakeWsSession:
        def __init__(self, get_creds, device_ids, **kw) -> None:
            captured["get_creds"] = get_creds
            captured["device_ids"] = device_ids
            captured.update(kw)
            self.connected = False

        def start(self) -> None:
            captured["started"] = True

        async def stop(self) -> None:
            captured["stopped"] = True

    monkeypatch.setattr(haier_transport, "HaierCloudWsSession", _FakeWsSession)

    cb = lambda creds: creds  # noqa: E731
    bridge = lambda: None  # noqa: E731
    tr = HaierLanTransport(
        EventBus(),
        [HaierLanConfig(host="", mac="001122334455", model="EC60-EWH")],
        cloud_bridge=bridge,
        on_creds_updated=cb,
    )
    await tr.start()
    try:
        assert captured.get("started") is True
        assert captured.get("on_creds_updated") is cb
    finally:
        await tr.stop()


