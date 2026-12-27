"""Multi-brand passive BLE advertisement decoders for Qingping, ATC1441/PVVX, and SwitchBot."""
from __future__ import annotations

import struct
from dataclasses import dataclass

from unihome.core.native import NativeKernelUnavailableError, get_native_core

from .ad import ATC_PVVX_UUID16, MFR_SWITCHBOT, QINGPING_UUID16, SWITCHBOT_UUID16, Advertisement
from .mibeacon import mac_str_from_be, mac_str_from_le, try_normalize_mac
from .objects import Reading

try:
    _nc_passive = get_native_core()
    _NATIVE_DECODE_QINGPING = getattr(_nc_passive, "decode_qingping_py", None)
    _NATIVE_DECODE_ATC_PVVX = getattr(_nc_passive, "decode_atc_pvvx_py", None)
    _NATIVE_DECODE_SWITCHBOT = getattr(_nc_passive, "decode_switchbot_py", None)
    _NATIVE_DECODE_PASSIVE_ADV = getattr(_nc_passive, "decode_passive_ble_adv_py", None)
    _NATIVE_DECODE_PASSIVE_RAW_AD = getattr(_nc_passive, "decode_passive_ble_raw_ad_py", None)
except NativeKernelUnavailableError:
    _NATIVE_DECODE_QINGPING = None
    _NATIVE_DECODE_ATC_PVVX = None
    _NATIVE_DECODE_SWITCHBOT = None
    _NATIVE_DECODE_PASSIVE_ADV = None
    _NATIVE_DECODE_PASSIVE_RAW_AD = None

_ST_TEMP_HUM = struct.Struct("<hH")
_ST_U16_LE = struct.Struct("<H")
_ST_I16_LE = struct.Struct("<h")
_ST_U32_LE = struct.Struct("<I")
_ST_I16_BE = struct.Struct(">h")
_ST_U16_BE = struct.Struct(">H")
_ZERO_MAC = b"\x00\x00\x00\x00\x00\x00"

_SWITCHBOT_METER_MODELS: dict[int, str] = {
    0x54: "switchbot.meter",
    0x69: "switchbot.meter_plus",
    0x77: "switchbot.outdoor_meter",
    0x35: "switchbot.meter_pro_co2",
}


@dataclass(frozen=True, slots=True)
class PassiveBleFrame:
    """Decoded multi-brand passive BLE sensor payload."""

    mac: str
    brand: str
    model: str
    protocol: str
    frame_cnt: int | None
    readings: tuple[Reading, ...]
    encrypted: bool = False


def _emit_temp(out: list[Reading], val: float, *, ndigits: int = 1) -> None:
    if -40.0 <= val <= 100.0:
        out.append(Reading("temperature", round(val, ndigits)))


def _emit_hum(out: list[Reading], val: float, *, ndigits: int = 1) -> None:
    if 0.0 <= val <= 100.0:
        r = round(val, ndigits)
        out.append(Reading("humidity", int(r) if ndigits == 0 else r))


def _emit_bat(out: list[Reading], val: int) -> None:
    if 0 <= val <= 100:
        out.append(Reading("battery", val))


def _emit_voltage_mv(out: list[Reading], mv: int) -> None:
    if 1000 <= mv <= 5500:
        out.append(Reading("voltage", round(mv / 1000.0, 3)))


def _decode_switchbot_th(th_buf: bytes, out: list[Reading]) -> None:
    if len(th_buf) != 3:
        return
    sign = 1.0 if (th_buf[1] & 0x80) else -1.0
    temp = sign * ((th_buf[1] & 0x7F) + (th_buf[0] & 0x0F) * 0.1)
    _emit_temp(out, temp)
    _emit_hum(out, float(th_buf[2] & 0x7F), ndigits=0)


def _native_tuple_to_frame(tup: tuple) -> PassiveBleFrame:
    mac, brand, model, protocol, frame_cnt, readings_raw, encrypted = tup
    return PassiveBleFrame(
        mac=mac,
        brand=brand,
        model=model,
        protocol=protocol,
        frame_cnt=frame_cnt,
        readings=tuple(Reading(k, v) for k, v in readings_raw),
        encrypted=encrypted,
    )


def decode_qingping(raw: bytes, fallback_mac: str = "") -> PassiveBleFrame | None:
    """Decode Qingping (``0xFDCD``) passive BLE service data."""
    if not raw or len(raw) < 8:
        return None
    if _NATIVE_DECODE_QINGPING is not None:
        hit = _NATIVE_DECODE_QINGPING(raw, fallback_mac or "")
        return _native_tuple_to_frame(hit) if hit is not None else None
    fctrl = raw[0]
    pid = raw[1]
    mac_bytes = raw[2:8]
    if mac_bytes == _ZERO_MAC:
        mac = try_normalize_mac(fallback_mac) if fallback_mac else ""
        if not mac:
            return None
    else:
        mac = mac_str_from_le(mac_bytes)
    model = f"qingping.cgpd_{pid:02x}"
    if fctrl & 0x01:
        return PassiveBleFrame(
            mac=mac,
            brand="Qingping",
            model=model,
            protocol="qingping",
            frame_cnt=None,
            readings=(),
            encrypted=True,
        )
    out: list[Reading] = []
    frame_cnt: int | None = None
    pos, n = 8, len(raw)
    while pos + 2 <= n:
        xid, xlen = raw[pos], raw[pos + 1]
        vpos = pos + 2
        pos = vpos + xlen
        if pos > n:
            break
        if xid == 0x01 and xlen >= 4:
            ti, hu = _ST_TEMP_HUM.unpack_from(raw, vpos)
            _emit_temp(out, ti / 10.0)
            _emit_hum(out, hu / 10.0)
        elif xid == 0x02 and xlen >= 1:
            _emit_bat(out, raw[vpos])
        elif xid == 0x04 and xlen >= 1:
            code = raw[vpos]
            if code in (0, 1, 2):
                out.append(Reading("door_open", code != 0))
            if code == 2:
                out.append(Reading("door_left_open", True))
        elif xid == 0x07 and xlen >= 2:
            hpa = _ST_U16_LE.unpack_from(raw, vpos)[0] / 10.0
            if 300.0 <= hpa <= 1200.0:
                out.append(Reading("pressure", round(hpa, 1)))
        elif xid == 0x08 and xlen >= 4:
            out.append(Reading("motion", raw[vpos] != 0))
            lux = raw[vpos + 1] | (raw[vpos + 2] << 8) | (raw[vpos + 3] << 16)
            out.append(Reading("illuminance", lux))
        elif xid == 0x09 and xlen >= 4:
            lux = _ST_U32_LE.unpack_from(raw, vpos)[0]
            out.append(Reading("illuminance", lux))
        elif xid == 0x0F and xlen >= 1:
            frame_cnt = raw[vpos]
        elif xid == 0x11 and xlen >= 1:
            out.append(Reading("bright", raw[vpos] != 0))
        elif xid == 0x12 and xlen >= 4:
            pm25 = _ST_U16_LE.unpack_from(raw, vpos)[0]
            pm10 = _ST_U16_LE.unpack_from(raw, vpos + 2)[0]
            if pm25 <= 2000:
                out.append(Reading("pm25", pm25))
            if pm10 <= 2000:
                out.append(Reading("pm10", pm10))
        elif xid == 0x13 and xlen >= 2:
            co2 = _ST_U16_LE.unpack_from(raw, vpos)[0]
            if 200 <= co2 <= 10000:
                out.append(Reading("co2", co2))
    if not out:
        return None
    return PassiveBleFrame(
        mac=mac,
        brand="Qingping",
        model=model,
        protocol="qingping",
        frame_cnt=frame_cnt,
        readings=tuple(out),
    )


def decode_atc_pvvx(raw: bytes, fallback_mac: str = "") -> PassiveBleFrame | None:
    """Decode ATC1441 (13B) and PVVX (15-18B) custom thermometer (``0x181A``) payloads."""
    if not raw:
        return None
    if _NATIVE_DECODE_ATC_PVVX is not None:
        hit = _NATIVE_DECODE_ATC_PVVX(raw, fallback_mac or "")
        return _native_tuple_to_frame(hit) if hit is not None else None
    n = len(raw)
    out: list[Reading] = []
    if n == 13:
        mac = mac_str_from_be(raw[0:6])
        _emit_temp(out, _ST_I16_BE.unpack_from(raw, 6)[0] / 10.0)
        _emit_hum(out, float(raw[8]), ndigits=0)
        _emit_bat(out, raw[9])
        _emit_voltage_mv(out, _ST_U16_BE.unpack_from(raw, 10)[0])
        if not out:
            return None
        return PassiveBleFrame(
            mac=mac,
            brand="PVVX/ATC",
            model="atc.lywsd03mmc",
            protocol="atc1441",
            frame_cnt=raw[12],
            readings=tuple(out),
        )
    if 15 <= n <= 19:
        mac = mac_str_from_le(raw[0:6])
        _emit_temp(out, _ST_I16_LE.unpack_from(raw, 6)[0] / 100.0, ndigits=2)
        _emit_hum(out, _ST_U16_LE.unpack_from(raw, 8)[0] / 100.0, ndigits=2)
        _emit_voltage_mv(out, _ST_U16_LE.unpack_from(raw, 10)[0])
        _emit_bat(out, raw[12])
        if not out:
            return None
        return PassiveBleFrame(
            mac=mac,
            brand="PVVX/ATC",
            model="pvvx.lywsd03mmc",
            protocol="pvvx",
            frame_cnt=raw[13],
            readings=tuple(out),
        )
    if fallback_mac and n in (8, 11, 12, 14):
        mac = try_normalize_mac(fallback_mac)
        if mac:
            return PassiveBleFrame(
                mac=mac,
                brand="PVVX/ATC",
                model="pvvx.encrypted",
                protocol="pvvx",
                frame_cnt=None,
                readings=(),
                encrypted=True,
            )
    return None


def decode_switchbot(
    service_data: bytes | None,
    manufacturer_data: bytes | None = None,
    *,
    mac: str = "",
) -> PassiveBleFrame | None:
    """Decode SwitchBot (``0xFD3D`` / manufacturer ``0x0969``) advertisements."""
    if not mac:
        return None
    if _NATIVE_DECODE_SWITCHBOT is not None:
        hit = _NATIVE_DECODE_SWITCHBOT(service_data, manufacturer_data, mac)
        return _native_tuple_to_frame(hit) if hit is not None else None
    norm_mac = try_normalize_mac(mac)
    if not norm_mac:
        return None
    svc = service_data or b""
    mfr = manufacturer_data or b""
    out: list[Reading] = []
    dev_type = (svc[0] & 0x7F) if svc else 0
    model = "switchbot.ble"

    if dev_type in _SWITCHBOT_METER_MODELS:
        model = _SWITCHBOT_METER_MODELS[dev_type]
        if len(svc) >= 3:
            _emit_bat(out, svc[2] & 0x7F)
        th_buf = mfr[8:11] if len(mfr) >= 11 else (svc[3:6] if len(svc) >= 6 else b"")
        _decode_switchbot_th(th_buf, out)
        if dev_type == 0x35 and len(mfr) >= 15:
            co2 = _ST_U16_BE.unpack_from(mfr, 13)[0]
            if 200 <= co2 <= 10000:
                out.append(Reading("co2", co2))
    elif dev_type == 0x64 and len(svc) >= 4:
        model = "switchbot.contact"
        _emit_bat(out, svc[2] & 0x7F)
        out.append(Reading("motion", bool(svc[1] & 0x40)))
        out.append(Reading("door_open", bool(svc[3] & 0x06)))
        out.append(Reading("bright", bool(svc[3] & 0x01)))
    elif dev_type == 0x73 and len(svc) >= 6:
        model = "switchbot.motion"
        _emit_bat(out, svc[2] & 0x7F)
        out.append(Reading("motion", bool(svc[1] & 0x40)))
        out.append(Reading("bright", bool(svc[5] & 0x02)))
    elif dev_type == 0x26 and len(svc) >= 3:
        model = "switchbot.water_leak"
        _emit_bat(out, svc[2] & 0x7F)
        out.append(Reading("moisture_leak", bool(svc[1] & 0x01)))
    elif dev_type == 0x48 and len(svc) >= 3:
        model = "switchbot.bot"
        _emit_bat(out, svc[2] & 0x7F)
    elif len(mfr) >= 11 and not svc:
        model = "switchbot.outdoor_meter"
        _decode_switchbot_th(mfr[8:11], out)

    if not out:
        return None
    return PassiveBleFrame(
        mac=norm_mac,
        brand="SwitchBot",
        model=model,
        protocol="switchbot",
        frame_cnt=None,
        readings=tuple(out),
    )


def decode_passive_raw_ad(mac: str, raw_ad: bytes) -> list[PassiveBleFrame]:
    """Single-pass LTV scan + multi-brand passive BLE decode from raw BLE AD bytes."""
    if not raw_ad:
        return []
    if _NATIVE_DECODE_PASSIVE_RAW_AD is not None:
        return [_native_tuple_to_frame(t) for t in _NATIVE_DECODE_PASSIVE_RAW_AD(mac or "", raw_ad)]
    from .ad import parse_ad_structures

    return decode_passive_adv(parse_ad_structures(mac, 0, raw_ad))


def decode_passive_adv(adv: Advertisement) -> list[PassiveBleFrame]:
    """Decode passive non-MiBeacon multi-brand payloads present in *adv*."""
    svc = adv.service_data
    qp = svc.get(QINGPING_UUID16)
    atc = svc.get(ATC_PVVX_UUID16)
    sb_svc = svc.get(SWITCHBOT_UUID16)
    sb_mfr = adv.manufacturer_data.get(MFR_SWITCHBOT)
    if qp is None and atc is None and sb_svc is None and sb_mfr is None:
        return []
    if _NATIVE_DECODE_PASSIVE_ADV is not None:
        return [
            _native_tuple_to_frame(t)
            for t in _NATIVE_DECODE_PASSIVE_ADV(adv.mac or "", qp, atc, sb_svc, sb_mfr)
        ]
    out: list[PassiveBleFrame] = []
    if qp is not None and (frame := decode_qingping(qp, fallback_mac=adv.mac)) is not None:
        out.append(frame)
    if atc is not None and (frame := decode_atc_pvvx(atc, fallback_mac=adv.mac)) is not None:
        out.append(frame)
    if (sb_svc is not None or sb_mfr is not None) and (
        frame := decode_switchbot(sb_svc, sb_mfr, mac=adv.mac)
    ) is not None:
        out.append(frame)
    return out
