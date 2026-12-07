"""Tests for Broadlink / AUX LAN-direct UDP protocol, converters, client, and transport."""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import struct
from typing import Any

import pytest

from unihome.core.bus import AVAILABILITY, DEVICES, PROP, EventBus
from unihome.core.entities import Platform as EntityPlatform
from unihome.core.entities import build_entities
from unihome.core.spec import parse_spec
from unihome.core.types import PropKey, PropValue
from unihome.platforms._lan_common import crc16_ansi
from unihome.platforms.broadlink import (
    BROADLINK_PORT,
    DID_PREFIX,
    MODEL_AC,
    MODEL_PLUG,
    SPEC_DOC_AC,
    SPEC_DOC_PLUG,
    BroadlinkAcConverter,
    BroadlinkConfig,
    BroadlinkLanClient,
    BroadlinkPlatform,
    BroadlinkPlugConverter,
    BroadlinkProtocolError,
    BroadlinkTransport,
    async_discover_broadlink,
    entry_platform_options,
    probe_broadlink_lan,
)
from unihome.platforms.broadlink.converter import (
    AC_AMBIENT_TEMP,
    AC_CLEAN,
    AC_DISPLAY,
    AC_FAN_LEVEL,
    AC_HEALTH,
    AC_MODE,
    AC_ON,
    AC_PRESET,
    AC_SLEEP,
    AC_SWING_H,
    AC_SWING_V,
    AC_TARGET_TEMP,
    PLUG_ON,
    PLUG_POWER_W,
    make_did,
)
from unihome.platforms.broadlink.protocol import (
    AUX_FRAME_MAGIC,
    AUX_RSP_SUBTYPE,
    INIT_IV,
    INIT_KEY,
    PACKET_AUTH,
    PACKET_CMD,
    PACKET_MAGIC,
    AuxHvacState,
    HvacMode,
    HvacPreset,
    HvacSpeed,
    HvacSwHoriz,
    HvacSwVert,
    aes_decrypt,
    aes_encrypt,
    build_auth_payload,
    build_aux_get_ac_info,
    build_aux_get_state,
    build_aux_set_state,
    build_hello_packet,
    build_plug_check_power,
    build_plug_get_energy,
    build_plug_set_power,
    encode_aux_state_bytes,
    pack_packet,
    parse_auth_payload,
    parse_aux_ac_info_response,
    parse_aux_state_response,
    parse_hello_response,
    parse_plug_energy_response,
    parse_plug_power_response,
    unpack_packet,
)
from unihome.platforms.builder import build_platform_transports
from unihome.platforms.registry import PlatformRegistry


class _FakeBroadlinkUdpServer(asyncio.DatagramProtocol):
    """Loopback fake Broadlink UDP responder implementing 0x30 hello, 0x0065 auth, and 0x006A."""

    def __init__(
        self,
        *,
        devtype: int,
        mac: bytes,
        name: str,
        is_locked: bool = False,
        session_id: int = 0x01020304,
        session_key: bytes = b"0123456789abcdef",
    ) -> None:
        self.devtype = devtype
        self.mac = mac
        self.name = name
        self.is_locked = is_locked
        self.session_id = session_id
        self.session_key = session_key
        self.transport: asyncio.DatagramTransport | None = None
        self.port: int = 0
        self.seen_packets: list[int] = []

        self.hvac_state = AuxHvacState(
            power=True,
            target_temp=24.5,
            mode=HvacMode.COOL,
            speed=HvacSpeed.AUTO,
            preset=HvacPreset.NORMAL,
            swing_h=HvacSwHoriz.OFF,
            swing_v=HvacSwVert.POS2,
            sleep=False,
            ifeel=False,
            display=True,
            health=True,
            clean=False,
            mildew=False,
        )
        self.ambient_temp: float = 26.4
        self.plug_power: bool = True
        self.plug_watts: float = 123.456
        self.sp4_state: dict[str, Any] = {"pwr": 1, "ntlight": 0}
        self.mp1_mask: int = 0b0101

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]
        self.port = int(self.transport.get_extra_info("sockname")[1])

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if self.transport is None:
            return
        if len(data) == 0x30 and data[0x26] == 6:
            self._handle_hello(data, addr)
            return
        if len(data) >= 0x38 and data[:8] == PACKET_MAGIC:
            self._handle_framed(data, addr)

    def _handle_hello(self, data: bytes, addr: tuple[str, int]) -> None:
        nom = int.from_bytes(data[0x20:0x22], "little")
        real = (sum(data, 0xBEAF) - sum(data[0x20:0x22])) & 0xFFFF
        if nom != real or self.transport is None:
            return
        self.seen_packets.append(0x30)
        resp = bytearray(0x80)
        resp[0x34:0x36] = self.devtype.to_bytes(2, "little")
        resp[0x3A:0x40] = self.mac[::-1]
        name_b = self.name.encode("utf-8")[:0x3E]
        resp[0x40 : 0x40 + len(name_b)] = name_b
        resp[0x7F] = 1 if self.is_locked else 0
        self.transport.sendto(bytes(resp), addr)

    def _build_reply(self, packet_type: int, count: int, payload: bytes, *, key: bytes) -> bytes:
        pkt = bytearray(0x38)
        pkt[0x00:0x08] = PACKET_MAGIC
        pkt[0x24:0x26] = self.devtype.to_bytes(2, "little")
        pkt[0x26:0x28] = packet_type.to_bytes(2, "little")
        pkt[0x28:0x2A] = count.to_bytes(2, "little")
        pkt[0x2A:0x30] = self.mac[::-1]
        pkt[0x30:0x34] = self.session_id.to_bytes(4, "little")
        pkt[0x34:0x36] = (sum(payload, 0xBEAF) & 0xFFFF).to_bytes(2, "little")
        pkt.extend(aes_encrypt(payload, key=key, iv=INIT_IV))
        pkt[0x20:0x22] = (sum(pkt, 0xBEAF) & 0xFFFF).to_bytes(2, "little")
        return bytes(pkt)

    def _handle_framed(self, data: bytes, addr: tuple[str, int]) -> None:
        if self.transport is None:
            return
        packet_type = int.from_bytes(data[0x26:0x28], "little")
        count = int.from_bytes(data[0x28:0x2A], "little")
        self.seen_packets.append(packet_type)

        if packet_type == PACKET_AUTH:
            req = unpack_packet(data, key=INIT_KEY, iv=INIT_IV, check_error=False)
            if len(req.payload) < 0x30:
                return
            rsp_payload = bytearray(0x20)
            rsp_payload[0x00:0x04] = self.session_id.to_bytes(4, "little")
            rsp_payload[0x04:0x14] = self.session_key
            self.transport.sendto(
                self._build_reply(0x03E9, count, bytes(rsp_payload), key=INIT_KEY),
                addr,
            )
            return

        if packet_type != PACKET_CMD:
            return

        req = unpack_packet(data, key=self.session_key, iv=INIT_IV, check_error=False)
        if req.device_id != self.session_id:
            err_pkt = bytearray(self._build_reply(0x03EE, count, b"", key=self.session_key))
            err_pkt[0x22:0x24] = (-1).to_bytes(2, "little", signed=True)
            err_pkt[0x20:0x22] = (
                (sum(err_pkt, 0xBEAF) - sum(err_pkt[0x20:0x22])) & 0xFFFF
            ).to_bytes(2, "little")
            self.transport.sendto(bytes(err_pkt), addr)
            return

        if self.devtype in (0x4E2A, 0x4F20):
            rsp_payload = self._handle_aux_cmd(req.payload)
        else:
            rsp_payload = self._handle_plug_cmd(req.payload)
        self.transport.sendto(
            self._build_reply(0x03EE, count, rsp_payload, key=self.session_key),
            addr,
        )

    def _wrap_aux_rsp(self, inner: bytes) -> bytes:
        p_len = 10 + len(inner)
        buf = bytearray(10)
        struct.pack_into("<HHHHH", buf, 0, p_len, AUX_FRAME_MAGIC, AUX_RSP_SUBTYPE, 0, len(inner))
        buf.extend(inner)
        crc = crc16_ansi(buf[0x02:], polynomial=0x9BE4)
        buf.extend(crc.to_bytes(2, "little"))
        return bytes(buf)

    def _handle_aux_cmd(self, payload: bytes) -> bytes:
        p_len = int.from_bytes(payload[:2], "little")
        d_len = int.from_bytes(payload[8:10], "little")
        inner = payload[10 : 10 + d_len]
        assert p_len >= 10
        cmd = (inner[0] >> 4) & 0x0F
        if cmd == 0:
            self.hvac_state = parse_aux_state_response(
                self._wrap_aux_rsp(bytes([0x01, 0x01]) + inner[2:])
            )
            return self._wrap_aux_rsp(bytes([0x01, 0x01]) + encode_aux_state_bytes(self.hvac_state))
        if cmd == 1:
            return self._wrap_aux_rsp(bytes([0x11, 0x01]) + encode_aux_state_bytes(self.hvac_state))
        if cmd == 2:
            info = bytearray(22)
            info[0x01] = 1 if self.hvac_state.power else 0
            whole = int(self.ambient_temp)
            tenths = int(round((self.ambient_temp - whole) * 10))
            info[0x05] = whole & 0b11111
            info[0x15] = tenths & 0b11111
            return self._wrap_aux_rsp(bytes([0x21, 0x01]) + bytes(info))
        raise AssertionError(f"unexpected AUX cmd {cmd}")

    def _handle_plug_cmd(self, payload: bytes) -> bytes:
        # SP4 / SP4B JSON commands
        if self.devtype in (0x7579, 0x7568) and payload[0:4] == b"\xa5\xa5\x5a\x5a":
            flag = payload[6]
            js_len = struct.unpack_from("<I", payload, 0x08)[0]
            body = json.loads(payload[0x0C : 0x0C + js_len].decode("utf-8"))
            if flag == 2:
                self.sp4_state.update(body)
            raw_json = json.dumps(self.sp4_state, separators=(",", ":")).encode("utf-8")
            out = bytearray(12)
            struct.pack_into("<HHHBBI", out, 0, 0xA5A5, 0x5A5A, 0, flag, 0x0B, len(raw_json))
            out.extend(raw_json)
            return bytes(out)

        # MP1 socket strip
        if self.devtype == 0x4EB5:
            if payload[0x00] == 0x0D:
                sid_mask = payload[0x0D]
                pwr = payload[0x0E]
                if pwr:
                    self.mp1_mask |= sid_mask
                else:
                    self.mp1_mask &= ~sid_mask
                return bytes(16)
            if payload[0x00] == 0x0A:
                out = bytearray(16)
                out[0x0E] = self.mp1_mask
                return bytes(out)

        # SP2 / SP2S / SP3 / SP3S
        cmd = payload[0x00]
        if cmd == 0x01:
            out = bytearray(16)
            out[0x04] = 1 if self.plug_power else 0
            return bytes(out)
        if cmd == 0x02:
            self.plug_power = bool(payload[0x04] & 1)
            return bytes(16)
        if cmd == 0x04:
            # SP2S energy in milliwatts (3 bytes little-endian)
            out = bytearray(16)
            mw = int(round(self.plug_watts * 1000.0))
            out[0x04:0x07] = mw.to_bytes(3, "little")
            return bytes(out)
        if cmd == 0x08:
            # SP3S BCD energy in centiwatts (reversed 3 bytes)
            out = bytearray(16)
            cw = int(round(self.plug_watts * 100.0))
            bcd = bytes.fromhex(f"{cw:06d}")
            out[0x05:0x08] = bcd[::-1]
            return bytes(out)
        return bytes(16)


async def _start_fake_udp(
    *,
    devtype: int,
    mac: bytes,
    name: str,
    is_locked: bool = False,
) -> tuple[asyncio.DatagramTransport, _FakeBroadlinkUdpServer]:
    loop = asyncio.get_running_loop()
    transport, proto = await loop.create_datagram_endpoint(
        lambda: _FakeBroadlinkUdpServer(
            devtype=devtype,
            mac=mac,
            name=name,
            is_locked=is_locked,
        ),
        local_addr=("127.0.0.1", 0),
    )
    return transport, proto  # type: ignore[return-value]


# ------------------------------------------------------------------ protocol unit tests


def test_hello_packet_and_response_parser() -> None:
    now = dt.datetime(2026, 12, 7, 15, 30, 0, tzinfo=dt.timezone(dt.timedelta(hours=8)))
    pkt = build_hello_packet("192.0.2.10", 45678, now=now)
    assert len(pkt) == 0x30
    assert pkt[0x26] == 6
    assert pkt[0x18:0x1C] == bytes([10, 2, 0, 192])
    assert int.from_bytes(pkt[0x1C:0x1E], "little") == 45678
    expected_sum = (sum(pkt, 0xBEAF) - sum(pkt[0x20:0x22])) & 0xFFFF
    assert int.from_bytes(pkt[0x20:0x22], "little") == expected_sum

    mac = bytes.fromhex("34ea34b12233")
    rsp = bytearray(0x80)
    rsp[0x34:0x36] = (0x4E2A).to_bytes(2, "little")
    rsp[0x3A:0x40] = mac[::-1]
    rsp[0x40:0x46] = b"AUX-AC"
    rsp[0x7F] = 1
    parsed = parse_hello_response(bytes(rsp), host="192.0.2.50", port=BROADLINK_PORT)
    assert parsed.devtype == 0x4E2A
    assert parsed.mac == mac
    assert parsed.mac_hex == "34EA34B12233"
    assert parsed.mac_colon == "34:ea:34:b1:22:33"
    assert parsed.name == "AUX-AC"
    assert parsed.is_locked is True

    with pytest.raises(BroadlinkProtocolError, match="short"):
        parse_hello_response(b"\x00" * 16)


def test_framed_packet_aes_and_auth_roundtrip() -> None:
    mac = "AA:BB:CC:DD:EE:FF"
    auth_req = build_auth_payload("UniHome")
    assert len(auth_req) == 0x50
    wire = pack_packet(0x4E2A, PACKET_AUTH, 0x8001, mac, 0, auth_req, key=INIT_KEY, iv=INIT_IV)
    assert wire[:8] == PACKET_MAGIC
    unpacked = unpack_packet(wire, key=INIT_KEY, iv=INIT_IV)
    assert unpacked.devtype == 0x4E2A
    assert unpacked.packet_type == PACKET_AUTH
    assert unpacked.count == 0x8001
    assert unpacked.mac == bytes.fromhex("aabbccddeeff")
    assert unpacked.payload[:0x50] == auth_req

    # Corrupted overall checksum is rejected.
    bad_sum = wire[:-1] + bytes([wire[-1] ^ 0xFF])
    with pytest.raises(BroadlinkProtocolError, match="checksum"):
        unpack_packet(bad_sum, key=INIT_KEY, iv=INIT_IV)

    # Non-zero error code in header is rejected.
    err_pkt = bytearray(wire)
    err_pkt[0x22:0x24] = (-7).to_bytes(2, "little", signed=True)
    err_pkt[0x20:0x22] = (
        (sum(err_pkt, 0xBEAF) - sum(err_pkt[0x20:0x22])) & 0xFFFF
    ).to_bytes(2, "little")
    with pytest.raises(BroadlinkProtocolError, match="-7"):
        unpack_packet(bytes(err_pkt), key=INIT_KEY, iv=INIT_IV)

    session_blob = (0x11223344).to_bytes(4, "little") + b"0123456789abcdef"
    session = parse_auth_payload(session_blob)
    assert session.device_id == 0x11223344
    assert session.session_key == b"0123456789abcdef"

    # AES decrypt checks padding length.
    plain = b"hello broadlink!"
    enc = aes_encrypt(plain, key=session.session_key)
    assert aes_decrypt(enc, key=session.session_key) == plain


def test_aux_hvac_00bb_crc16_codec_and_validation() -> None:
    get_state_pkt = build_aux_get_state()
    assert int.from_bytes(get_state_pkt[0x02:0x04], "little") == AUX_FRAME_MAGIC
    p_len = int.from_bytes(get_state_pkt[0x00:0x02], "little")
    assert int.from_bytes(get_state_pkt[p_len : p_len + 2], "little") == crc16_ansi(
        get_state_pkt[0x02:p_len], polynomial=0x9BE4
    )

    state = AuxHvacState(
        power=True,
        target_temp=22.5,
        mode=HvacMode.HEAT,
        speed=HvacSpeed.MID,
        preset=HvacPreset.TURBO,
        swing_h=HvacSwHoriz.ON,
        swing_v=HvacSwVert.POS4,
        sleep=True,
        ifeel=True,
        display=False,
        health=True,
        clean=True,
        mildew=True,
    )
    set_pkt = build_aux_set_state(state)
    # Emulate device echo frame (subtype 0x0007).
    inner = set_pkt[10 : len(set_pkt) - 2]
    rsp = bytearray(10 + len(inner) + 2)
    struct.pack_into("<HHHHH", rsp, 0, 10 + len(inner), AUX_FRAME_MAGIC, AUX_RSP_SUBTYPE, 0, len(inner))
    rsp[10 : 10 + len(inner)] = inner
    crc = crc16_ansi(rsp[0x02 : 10 + len(inner)], polynomial=0x9BE4)
    rsp[10 + len(inner) :] = crc.to_bytes(2, "little")

    parsed = parse_aux_state_response(bytes(rsp))
    assert parsed.power is True
    assert parsed.target_temp == 22.5
    assert parsed.mode == HvacMode.HEAT
    assert parsed.speed == HvacSpeed.HIGH  # TURBO forces HIGH
    assert parsed.preset == HvacPreset.TURBO
    assert parsed.swing_h == HvacSwHoriz.ON
    assert parsed.swing_v == HvacSwVert.POS4
    assert parsed.sleep is True
    assert parsed.ifeel is True
    assert parsed.display is False
    assert parsed.health is True
    assert parsed.clean is True
    assert parsed.mildew is True

    # Corrupted CRC-16 is rejected.
    bad_rsp = bytes(rsp[:-1]) + bytes([rsp[-1] ^ 0xFF])
    with pytest.raises(BroadlinkProtocolError, match="CRC-16"):
        parse_aux_state_response(bad_rsp)

    # MUTE only allowed in FAN mode; TURBO only in COOL/HEAT.
    with pytest.raises(ValueError, match="mute"):
        build_aux_set_state(AuxHvacState(True, 24.0, HvacMode.COOL, HvacSpeed.LOW, preset=HvacPreset.MUTE))
    with pytest.raises(ValueError, match="turbo"):
        build_aux_set_state(AuxHvacState(True, 24.0, HvacMode.DRY, HvacSpeed.HIGH, preset=HvacPreset.TURBO))

    # cmd=2 ambient temp response
    ac_info_cmd = build_aux_get_ac_info()
    assert ac_info_cmd[10] == 0x21
    raw_info = bytearray(22)
    raw_info[0x01] = 1
    raw_info[0x05] = 27
    raw_info[0x15] = 5
    info_inner = bytes([0x21, 0x01]) + bytes(raw_info)
    info_rsp = bytearray(10 + len(info_inner) + 2)
    struct.pack_into(
        "<HHHHH", info_rsp, 0, 10 + len(info_inner), AUX_FRAME_MAGIC, AUX_RSP_SUBTYPE, 0, len(info_inner)
    )
    info_rsp[10 : 10 + len(info_inner)] = info_inner
    info_crc = crc16_ansi(info_rsp[0x02 : 10 + len(info_inner)], polynomial=0x9BE4)
    info_rsp[10 + len(info_inner) :] = info_crc.to_bytes(2, "little")
    parsed_info = parse_aux_ac_info_response(bytes(info_rsp))
    assert parsed_info.power is True
    assert parsed_info.ambient_temp == 27.5


def test_plug_codecs_sp2_sp2s_sp3_sp3s_sp4_mp1() -> None:
    # SP2 / SP2S
    assert build_plug_check_power(0x2711)[0] == 0x01
    set_sp2 = build_plug_set_power(0x2711, True)
    assert set_sp2[0] == 0x02 and set_sp2[4] == 1
    assert parse_plug_power_response(0x2711, bytes([0, 0, 0, 0, 1])).power is True
    assert build_plug_get_energy(0x2711)[0] == 0x04  # type: ignore[index]
    sp2s_rsp = bytearray(16)
    sp2s_rsp[0x04:0x07] = (45678).to_bytes(3, "little")
    assert parse_plug_energy_response(0x2711, bytes(sp2s_rsp)) == pytest.approx(45.678)

    # SP3 nightlight
    set_sp3 = build_plug_set_power(0x2733, True, nightlight=True)
    assert set_sp3[4] == 0b11
    sp3_state = parse_plug_power_response(0x2733, bytes([0, 0, 0, 0, 0b10]))
    assert sp3_state.power is False and sp3_state.nightlight is True

    # SP3S BCD wattage
    assert build_plug_get_energy(0x947A) == bytes([8, 0, 254, 1, 5, 1, 0, 0, 0, 45])
    sp3s_rsp = bytearray(16)
    sp3s_rsp[0x05:0x08] = bytes.fromhex("012345")[::-1]
    assert parse_plug_energy_response(0x947A, bytes(sp3s_rsp)) == pytest.approx(123.45)

    # SP4 JSON
    sp4_set = build_plug_set_power(0x7579, True)
    assert sp4_set[:4] == b"\xa5\xa5\x5a\x5a"
    js_len = struct.unpack_from("<I", sp4_set, 0x08)[0]
    assert json.loads(sp4_set[0x0C : 0x0C + js_len].decode()) == {"pwr": 1}
    assert parse_plug_power_response(0x7579, sp4_set).power is True

    # MP1
    mp1_set = build_plug_set_power(0x4EB5, True, sid=3)
    assert mp1_set[0x00] == 0x0D and mp1_set[0x0D] == 0x04 and mp1_set[0x0E] == 0x04
    mp1_rsp = bytearray(16)
    mp1_rsp[0x0E] = 0b0101
    mp1_state = parse_plug_power_response(0x4EB5, bytes(mp1_rsp))
    assert mp1_state.power is True
    assert mp1_state.sockets == {"s1": True, "s2": False, "s3": True, "s4": False}


# ------------------------------------------------------------------ specs, converters, platform


def test_specs_entities_platform_and_options() -> None:
    ac_ents = build_entities(parse_spec(SPEC_DOC_AC), MODEL_AC, hide_non_standard=False)
    climate = next(e for e in ac_ents if e.platform is EntityPlatform.CLIMATE)
    assert climate.options["temp_range"] == (16.0, 32.0, 0.5)
    assert "Cool" in climate.options["hvac_modes"]
    assert "Turbo" in climate.options["preset_modes"]
    assert "swing" in climate.props
    assert "swing_horizontal" in climate.props
    switch_names = {e.name for e in ac_ents if e.platform is EntityPlatform.SWITCH}
    assert {
        "Air Conditioner Sleep Mode",
        "Air Conditioner Health Mode",
        "Air Conditioner Self Clean",
        "Air Conditioner Display",
    } <= switch_names

    plug_ents = build_entities(parse_spec(SPEC_DOC_PLUG), MODEL_PLUG, hide_non_standard=False)
    outlet = next(e for e in plug_ents if e.platform is EntityPlatform.SWITCH)
    assert outlet.device_class == "outlet"
    power_sensor = next(e for e in plug_ents if e.platform is EntityPlatform.SENSOR)
    assert power_sensor.device_class == "power"
    assert power_sensor.unit == "W"

    plat = BroadlinkPlatform()
    assert plat.name == "broadlink"
    assert plat.title == "AUX / Broadlink"
    assert plat.handles(MODEL_AC) and plat.handles(MODEL_PLUG)

    reg = PlatformRegistry()
    reg.register(plat)
    assert reg.for_model(MODEL_AC)[0].name == "broadlink"  # type: ignore[index]

    assert entry_platform_options({}) is None
    assert entry_platform_options({"broadlink": {"enabled": False, "host": "192.0.2.10"}}) is None
    opts = entry_platform_options(
        {
            "broadlink": {
                "enabled": True,
                "devices": [
                    {"host": "192.0.2.20", "mac": "aa:bb:cc:dd:ee:01", "devtype": "0x4E2A"},
                    {"host": "192.0.2.21", "mac": "aa:bb:cc:dd:ee:02", "devtype": 0x2711},
                ],
            }
        }
    )
    assert opts is not None
    rep = build_platform_transports(reg, {"broadlink": opts}, EventBus())
    assert not rep.errors
    assert len(rep.transports) == 2

    # Converter unit round-trip
    ac_conv = BroadlinkAcConverter()
    next_state = ac_conv.encode_set(
        "broadlink:AABBCCDDEE01",
        [
            PropValue(PropKey("broadlink:AABBCCDDEE01", *AC_ON), True),
            PropValue(PropKey("broadlink:AABBCCDDEE01", *AC_MODE), "heat"),
            PropValue(PropKey("broadlink:AABBCCDDEE01", *AC_TARGET_TEMP), 23.5),
            PropValue(PropKey("broadlink:AABBCCDDEE01", *AC_FAN_LEVEL), "high"),
            PropValue(PropKey("broadlink:AABBCCDDEE01", *AC_PRESET), "turbo"),
        ],
    )
    assert next_state.mode == HvacMode.HEAT
    assert next_state.target_temp == 23.5
    assert next_state.speed == HvacSpeed.HIGH

    plug_conv = BroadlinkPlugConverter()
    assert plug_conv.encode_set(
        "broadlink:AABBCCDDEE02",
        [PropValue(PropKey("broadlink:AABBCCDDEE02", *PLUG_ON), "on")],
    ) == {"power": True}


# ------------------------------------------------------------------ loopback async UDP tests


@pytest.mark.asyncio
async def test_loopback_discover_probe_and_hvac_transport_roundtrip() -> None:
    mac = bytes.fromhex("34ea34b12233")
    srv_tr, srv = await _start_fake_udp(devtype=0x4E2A, mac=mac, name="Living AUX AC")
    try:
        found = await async_discover_broadlink(
            hosts=("127.0.0.1",),
            port=srv.port,
            timeout=0.12,
        )
        assert len(found) == 1
        assert found[0].devtype == 0x4E2A
        assert found[0].mac == "34EA34B12233"
        assert found[0].name == "Living AUX AC"
        assert found[0].model == MODEL_AC

        probe = await probe_broadlink_lan("127.0.0.1", port=srv.port, timeout=1.0)
        assert probe["reachable"] is True
        assert probe["model"] == MODEL_AC
        assert probe["mac"] == "34EA34B12233"
        assert probe["state"]["state"].target_temp == 24.5
        assert probe["state"]["ac_info"].ambient_temp == 26.4

        # Unreachable probe returns structured offline dict.
        bad_probe = await probe_broadlink_lan("127.0.0.1", port=srv.port + 1, mac="34ea34b12233", timeout=0.15)
        assert bad_probe["reachable"] is False
        assert bad_probe["error"]

        bus = EventBus()
        devs_events: list[Any] = []
        avail_events: list[Any] = []
        prop_events: list[PropValue] = []
        bus.subscribe(DEVICES, devs_events.append)
        bus.subscribe(AVAILABILITY, avail_events.append)
        bus.subscribe(PROP, prop_events.append)

        cfg = BroadlinkConfig(
            host="127.0.0.1",
            port=srv.port,
            mac="34:EA:34:B1:22:33",
            devtype=0x4E2A,
            poll_interval=0.25,
            timeout=1.0,
        )
        tr = BroadlinkTransport(bus, cfg)
        did = make_did(mac)
        assert did == f"{DID_PREFIX}34EA34B12233"

        await tr.start()
        try:
            assert len(devs_events) == 1
            assert tr.can_reach(did)
            # Wait for initial poll to complete and publish online + initial props.
            for _ in range(40):
                if tr.has_push(did) and any(p.key.siid == 4 for p in prop_events):
                    break
                await asyncio.sleep(0.02)
            assert tr.has_push(did)
            assert avail_events and avail_events[-1][1] is True

            pvs = await tr.get_props(
                [
                    PropKey(did, *AC_ON),
                    PropKey(did, *AC_MODE),
                    PropKey(did, *AC_TARGET_TEMP),
                    PropKey(did, *AC_FAN_LEVEL),
                    PropKey(did, *AC_SWING_V),
                    PropKey(did, *AC_SWING_H),
                    PropKey(did, *AC_AMBIENT_TEMP),
                ]
            )
            assert [p.value for p in pvs] == [True, 1, 24.5, 5, 2, 7, 26.4]

            prop_events.clear()
            write_res = await tr.set_props(
                [
                    PropValue(PropKey(did, *AC_MODE), int(HvacMode.HEAT)),
                    PropValue(PropKey(did, *AC_TARGET_TEMP), 21.5),
                    PropValue(PropKey(did, *AC_FAN_LEVEL), int(HvacSpeed.HIGH)),
                    PropValue(PropKey(did, *AC_SWING_V), int(HvacSwVert.ON)),
                    PropValue(PropKey(did, *AC_SWING_H), int(HvacSwHoriz.ON)),
                    PropValue(PropKey(did, *AC_SLEEP), True),
                    PropValue(PropKey(did, *AC_HEALTH), False),
                    PropValue(PropKey(did, *AC_CLEAN), True),
                    PropValue(PropKey(did, *AC_DISPLAY), False),
                ]
            )
            assert all(r.code == 0 for r in write_res)
            assert srv.hvac_state.mode == HvacMode.HEAT
            assert srv.hvac_state.target_temp == 21.5
            assert srv.hvac_state.speed == HvacSpeed.HIGH
            assert srv.hvac_state.swing_v == HvacSwVert.ON
            assert srv.hvac_state.swing_h == HvacSwHoriz.ON
            assert srv.hvac_state.sleep is True
            assert srv.hvac_state.health is False
            assert srv.hvac_state.clean is True
            assert srv.hvac_state.display is False

            published = {(p.key.siid, p.key.piid): p.value for p in prop_events}
            assert published[AC_TARGET_TEMP] == 21.5
            assert published[AC_MODE] == int(HvacMode.HEAT)

            snap = tr.snapshot()
            assert snap["devices"][0]["authenticated"] is True
            assert snap["devices"][0]["model"] == MODEL_AC
        finally:
            await tr.stop()
    finally:
        srv_tr.close()


@pytest.mark.asyncio
async def test_loopback_sp2s_plug_client_and_transport_roundtrip() -> None:
    mac = bytes.fromhex("b4430d112233")
    srv_tr, srv = await _start_fake_udp(devtype=0x2711, mac=mac, name="Desk SP2S")
    try:
        cfg = BroadlinkConfig(
            host="127.0.0.1",
            port=srv.port,
            mac="b4:43:0d:11:22:33",
            devtype=0x2711,
            poll_interval=0.25,
            timeout=1.0,
        )
        client = BroadlinkLanClient(cfg)
        await client.auth()
        assert client.authenticated
        state = await client.check_power()
        assert state.power is True
        watts = await client.get_energy()
        assert watts == pytest.approx(123.456)

        bus = EventBus()
        prop_events: list[PropValue] = []
        bus.subscribe(PROP, prop_events.append)
        tr = BroadlinkTransport(bus, cfg)
        did = make_did(mac)

        await tr.start()
        try:
            for _ in range(40):
                if tr.has_push(did) and any((p.key.siid, p.key.piid) == PLUG_POWER_W for p in prop_events):
                    break
                await asyncio.sleep(0.02)
            assert tr.has_push(did)

            pvs = await tr.get_props([PropKey(did, *PLUG_ON), PropKey(did, *PLUG_POWER_W)])
            assert pvs[0].value is True
            assert pvs[1].value == pytest.approx(123.456)

            prop_events.clear()
            res = await tr.set_props([PropValue(PropKey(did, *PLUG_ON), False)])
            assert res[0].code == 0
            assert srv.plug_power is False
            assert any((p.key.siid, p.key.piid) == PLUG_ON and p.value is False for p in prop_events)

            srv.plug_watts = 0.0
            await tr.set_props([PropValue(PropKey(did, *PLUG_ON), True)])
            assert srv.plug_power is True
        finally:
            await tr.stop()
    finally:
        srv_tr.close()


@pytest.mark.asyncio
async def test_loopback_sp4_mp1_and_reauth_recovery() -> None:
    # SP4 JSON plug loopback + automatic re-auth when server rotates session_id.
    sp4_mac = bytes.fromhex("780f77001122")
    sp4_tr, sp4_srv = await _start_fake_udp(devtype=0x7579, mac=sp4_mac, name="SP4 Plug")
    try:
        sp4_client = BroadlinkLanClient(
            BroadlinkConfig(host="127.0.0.1", port=sp4_srv.port, devtype=0x7579, timeout=1.0)
        )
        await sp4_client.hello()
        assert sp4_client.mac == "780F77001122"
        st = await sp4_client.set_power(False)
        assert st.power is False
        assert sp4_srv.sp4_state["pwr"] == 0

        # Rotate session_id on fake server; client must auto-reauth and succeed.
        sp4_srv.session_id = 0xAABBCCDD
        st2 = await sp4_client.set_power(True)
        assert st2.power is True
        assert sp4_client.session_id == 0xAABBCCDD
    finally:
        sp4_tr.close()

    # MP1 power strip loopback.
    mp1_mac = bytes.fromhex("c8f742001122")
    mp1_tr, mp1_srv = await _start_fake_udp(devtype=0x4EB5, mac=mp1_mac, name="MP1 Strip")
    try:
        mp1_client = BroadlinkLanClient(
            BroadlinkConfig(
                host="127.0.0.1",
                port=mp1_srv.port,
                mac="C8F742001122",
                devtype=0x4EB5,
                timeout=1.0,
            )
        )
        state = await mp1_client.check_power()
        assert state.sockets == {"s1": True, "s2": False, "s3": True, "s4": False}
        await mp1_client.set_power(True, sid=2)
        state2 = await mp1_client.check_power()
        assert state2.sockets == {"s1": True, "s2": True, "s3": True, "s4": False}
    finally:
        mp1_tr.close()
