"""BTHome v1 (0x181C/0x181E) and v2 (0xFCD2) BLE advertisement decoder."""
from __future__ import annotations

import math
import struct
import sys
from dataclasses import dataclass
from typing import Any

from unihome.core.native import NativeKernelUnavailableError, get_native_core
from unihome.core.types import Event, PropKey, PropValue, TransportKind

from .mibeacon import resolve_mac_be

_AESCCM_CLS: Any = None

try:
    _nc = get_native_core()
    _NATIVE_AES_CCM_DECRYPT = getattr(_nc, "aes_ccm_decrypt", None)
    _NATIVE_BTHOME_PARSE = getattr(_nc, "bthome_parse_service_data", None)
except NativeKernelUnavailableError:
    _NATIVE_AES_CCM_DECRYPT = None
    _NATIVE_BTHOME_PARSE = None

BTHOME_V2_UUID16 = 0xFCD2
BTHOME_V2_UUID128 = "0000fcd2-0000-1000-8000-00805f9b34fb"
BTHOME_V1_UUID16 = 0x181C
BTHOME_V1_UUID128 = "0000181c-0000-1000-8000-00805f9b34fb"
BTHOME_V1_ENC_UUID16 = 0x181E
BTHOME_V1_ENC_UUID128 = "0000181e-0000-1000-8000-00805f9b34fb"

BTHOME_UUID128_TO_16: dict[str, int] = {
    BTHOME_V2_UUID128: BTHOME_V2_UUID16,
    BTHOME_V1_UUID128: BTHOME_V1_UUID16,
    BTHOME_V1_ENC_UUID128: BTHOME_V1_ENC_UUID16,
}

_NONCE_V2_FULL = struct.Struct("<6sHBI")
_NONCE_V1_FULL = struct.Struct("<6sHI")
_U16_LE = struct.Struct("<H")
_I16_LE = struct.Struct("<h")
_U32_LE = struct.Struct("<I")
_I32_LE = struct.Struct("<i")
_I8 = struct.Struct("<b")
_F32_LE = struct.Struct("<f")
_F16_LE = struct.Struct("<e")

_CCM_CACHE: dict[bytes, Any] = {}

SIID_NUMERIC = 100
SIID_BINARY = 101
SIID_EVENT = 102

_BUTTON_EVENTS: dict[int, str] = {
    0x00: "none",
    0x01: "press",
    0x02: "double_press",
    0x03: "triple_press",
    0x04: "long_press",
    0x05: "long_double_press",
    0x06: "long_triple_press",
    0x80: "hold_press",
}

_DIMMER_EVENTS: dict[int, str] = {
    0x00: "none",
    0x01: "rotate_left",
    0x02: "rotate_right",
}

# obj_id -> (name, size_bytes_or_-1_var, signed, factor, unit)
_NUMERIC_SPECS: dict[int, tuple[str, int, bool, float, str]] = {
    0x00: ("packet_id", 1, False, 1.0, ""),
    0x01: ("battery", 1, False, 1.0, "%"),
    0x02: ("temperature", 2, True, 0.01, "°C"),
    0x03: ("humidity", 2, False, 0.01, "%"),
    0x04: ("pressure", 3, False, 0.01, "hPa"),
    0x05: ("illuminance", 3, False, 0.01, "lx"),
    0x06: ("mass_kg", 2, False, 0.01, "kg"),
    0x07: ("mass_lb", 2, False, 0.01, "lb"),
    0x08: ("dewpoint", 2, True, 0.01, "°C"),
    0x09: ("count", 1, False, 1.0, ""),
    0x0A: ("energy", 3, False, 0.001, "kWh"),
    0x0B: ("power", 3, False, 0.01, "W"),
    0x0C: ("voltage", 2, False, 0.001, "V"),
    0x0D: ("pm25", 2, False, 1.0, "µg/m³"),
    0x0E: ("pm10", 2, False, 1.0, "µg/m³"),
    0x12: ("co2", 2, False, 1.0, "ppm"),
    0x13: ("tvoc", 2, False, 1.0, "µg/m³"),
    0x14: ("moisture", 2, False, 0.01, "%"),
    0x2E: ("humidity", 1, False, 1.0, "%"),
    0x2F: ("moisture", 1, False, 1.0, "%"),
    0x3D: ("count", 2, False, 1.0, ""),
    0x3E: ("count", 4, False, 1.0, ""),
    0x3F: ("rotation", 2, True, 0.1, "°"),
    0x40: ("distance_mm", 2, False, 1.0, "mm"),
    0x41: ("distance_m", 2, False, 0.1, "m"),
    0x42: ("duration", 3, False, 0.001, "s"),
    0x43: ("current", 2, False, 0.001, "A"),
    0x44: ("speed", 2, False, 0.01, "m/s"),
    0x45: ("temperature", 2, True, 0.1, "°C"),
    0x46: ("uv_index", 1, False, 0.1, ""),
    0x47: ("volume_l", 2, False, 0.1, "L"),
    0x48: ("volume_ml", 2, False, 1.0, "mL"),
    0x49: ("volume_flow_rate", 2, False, 0.001, "m³/h"),
    0x4A: ("voltage", 2, False, 0.1, "V"),
    0x4B: ("gas", 3, False, 0.001, "m³"),
    0x4C: ("gas", 4, False, 0.001, "m³"),
    0x4D: ("energy", 4, False, 0.001, "kWh"),
    0x4E: ("volume", 4, False, 0.001, "L"),
    0x4F: ("water", 4, False, 0.001, "L"),
    0x50: ("timestamp", 4, False, 1.0, "s"),
    0x51: ("acceleration", 2, False, 0.001, "m/s²"),
    0x52: ("gyroscope", 2, False, 0.001, "°/s"),
    0x55: ("volume_storage", 4, False, 0.001, "L"),
    0x56: ("conductivity", 2, False, 1.0, "µS/cm"),
    0x57: ("temperature", 1, True, 1.0, "°C"),
    0x58: ("temperature", 1, True, 0.35, "°C"),
    0x59: ("count", 1, True, 1.0, ""),
    0x5A: ("count", 2, True, 1.0, ""),
    0x5B: ("count", 4, True, 1.0, ""),
    0x5C: ("power", 4, True, 0.01, "W"),
    0x5D: ("current", 2, True, 0.001, "A"),
    0x5E: ("direction", 2, False, 0.01, "°"),
    0x5F: ("precipitation", 2, False, 0.1, "mm"),
    0x60: ("channel", 1, False, 1.0, ""),
    0x62: ("speed", 4, True, 0.000001, "m/s"),
    0x63: ("acceleration", 4, True, 0.000001, "m/s²"),
    0x64: ("light_level", 1, False, 1.0, ""),
    0x65: ("settings_revision", 1, False, 1.0, ""),
    0x66: ("frequency", 2, False, 0.01, "Hz"),
    0x67: ("progress", 1, False, 1.0, "%"),
}

_BINARY_SPECS: dict[int, str] = {
    0x0F: "generic_boolean",
    0x10: "power",
    0x11: "opening",
    0x15: "battery_low",
    0x16: "battery_charging",
    0x17: "co",
    0x18: "cold",
    0x19: "connectivity",
    0x1A: "door",
    0x1B: "garage_door",
    0x1C: "gas",
    0x1D: "heat",
    0x1E: "light",
    0x1F: "lock",
    0x20: "moisture",
    0x21: "motion",
    0x22: "moving",
    0x23: "occupancy",
    0x24: "plug",
    0x25: "presence",
    0x26: "problem",
    0x27: "running",
    0x28: "safety",
    0x29: "smoke",
    0x2A: "sound",
    0x2B: "tamper",
    0x2C: "vibration",
    0x2D: "window",
}


class BTHomeError(ValueError):
    """Malformed or undecryptable BTHome advertisement payload."""


@dataclass(frozen=True, slots=True)
class BTHomeMeasurement:
    obj_id: int
    name: str
    kind: str               # "sensor" | "binary" | "event"
    value: Any
    unit: str = ""
    args: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class BTHomeFrame:
    version: int            # 1 or 2
    mac: str
    encrypted: bool
    trigger_based: bool
    packet_id: int | None
    counter: int | None
    measurements: tuple[BTHomeMeasurement, ...]


def _make_unpacker(sz: int, signed: bool) -> Any:
    if sz == 1:
        return _I8.unpack_from if signed else None
    if sz == 2:
        return (_I16_LE if signed else _U16_LE).unpack_from
    if sz == 4:
        return (_I32_LE if signed else _U32_LE).unpack_from
    return None


# obj_id -> (name, size_bytes, unpack_from_or_None, signed, factor, unit)
_NUMERIC_DECODERS: dict[int, tuple[str, int, Any, bool, float, str]] = {
    oid: (name, sz, _make_unpacker(sz, signed), signed, factor, unit)
    for oid, (name, sz, signed, factor, unit) in _NUMERIC_SPECS.items()
}


def _as_byteslike(raw: bytes | bytearray | memoryview) -> bytes | bytearray | memoryview:
    return raw if isinstance(raw, (bytes, bytearray, memoryview)) else bytes(raw)


def _get_ccm(key: bytes) -> Any:
    global _AESCCM_CLS
    key_b = key if type(key) is bytes else bytes(key)
    if len(key_b) != 16:
        raise BTHomeError(f"BTHome encryption requires 16-byte key, got {len(key_b)}")
    if sys.modules.get("cryptography.hazmat.primitives.ciphers.aead", True) is None:
        raise BTHomeError("cryptography library unavailable")
    if _AESCCM_CLS is None:
        try:
            from cryptography.hazmat.primitives.ciphers.aead import AESCCM as _cls
            _AESCCM_CLS = _cls
        except ImportError:
            raise BTHomeError("cryptography library unavailable") from None
    ccm = _CCM_CACHE.get(key_b)
    if ccm is None:
        if len(_CCM_CACHE) >= 256:
            _CCM_CACHE.pop(next(iter(_CCM_CACHE)))
        ccm = _AESCCM_CLS(key_b, tag_length=4)
        _CCM_CACHE[key_b] = ccm
    return ccm


def _decrypt_ccm_parts(nonce: bytes, ciphertext: bytes, tag: bytes, key: bytes) -> bytes:
    if len(key) != 16:
        raise BTHomeError(f"BTHome encryption requires 16-byte key, got {len(key)}")
    if sys.modules.get("cryptography.hazmat.primitives.ciphers.aead", True) is None:
        raise BTHomeError("cryptography library unavailable")
    if len(tag) != 4:
        raise BTHomeError("BTHome decryption failed")
    if _NATIVE_AES_CCM_DECRYPT is not None:
        try:
            return _NATIVE_AES_CCM_DECRYPT(
                _as_byteslike(key),
                _as_byteslike(nonce),
                b"",
                _as_byteslike(ciphertext),
                _as_byteslike(tag),
            )
        except Exception as exc:
            raise BTHomeError("BTHome decryption failed") from exc
    ccm = _get_ccm(key)
    try:
        nonce_b = nonce if type(nonce) is bytes else bytes(nonce)
        ct_b = ciphertext if type(ciphertext) is bytes else bytes(ciphertext)
        tag_b = tag if type(tag) is bytes else bytes(tag)
        return ccm.decrypt(nonce_b, ct_b + tag_b, None)
    except Exception as exc:
        raise BTHomeError("BTHome decryption failed") from exc


def _decrypt_ccm(nonce: bytes, ciphertext_and_tag: bytes, key: bytes) -> bytes:
    return _decrypt_ccm_parts(nonce, ciphertext_and_tag[:-4], ciphertext_and_tag[-4:], key)


def _mac_bytes_be(mac: str) -> bytes:
    _, mac_be = resolve_mac_be(mac)
    if not mac_be:
        raise BTHomeError("BTHome encrypted frame requires a valid MAC address")
    return mac_be


def _decode_v2_objects(buf: bytes) -> tuple[tuple[BTHomeMeasurement, ...], int | None]:
    out: list[BTHomeMeasurement] = []
    append = out.append
    pkt_id: int | None = None
    pos, n = 0, len(buf)
    while pos < n:
        oid = buf[pos]
        pos += 1
        bname = _BINARY_SPECS.get(oid)
        if bname is not None:
            if pos >= n:
                raise BTHomeError("truncated binary object")
            append(BTHomeMeasurement(oid, bname, "binary", bool(buf[pos])))
            pos += 1
        elif oid == 0x3A:
            if pos >= n:
                raise BTHomeError("truncated button event")
            ev_val = buf[pos]
            pos += 1
            ev_name = _BUTTON_EVENTS.get(ev_val)
            if ev_name and ev_name != "none":
                append(BTHomeMeasurement(oid, "button", "event", ev_name, args={"event_type": ev_name}))
        elif oid == 0x3C:
            if pos + 2 > n:
                raise BTHomeError("truncated dimmer event")
            ev_code, steps = buf[pos], buf[pos + 1]
            pos += 2
            ev_name = _DIMMER_EVENTS.get(ev_code)
            if ev_name and ev_name != "none":
                append(BTHomeMeasurement(oid, "dimmer", "event", ev_name, args={"event_type": ev_name, "steps": steps}))
        elif oid in (0x53, 0x54):
            if pos >= n:
                raise BTHomeError("truncated variable-length BTHome object")
            ln = buf[pos]
            pos += 1
            if pos + ln > n:
                raise BTHomeError("truncated variable-length BTHome payload")
            raw_v = buf[pos:pos + ln]
            pos += ln
            val: Any = raw_v.decode("utf-8", "replace") if oid == 0x53 else raw_v.hex()
            append(BTHomeMeasurement(oid, "text" if oid == 0x53 else "raw", "sensor", val))
        elif (nspec := _NUMERIC_DECODERS.get(oid)) is not None:
            name, sz, unpack_from, signed, factor, unit = nspec
            if pos + sz > n:
                raise BTHomeError(f"truncated BTHome object 0x{oid:02x}")
            if unpack_from is not None:
                raw_int = unpack_from(buf, pos)[0]
            elif sz == 1:
                raw_int = buf[pos]
            elif sz == 3:
                raw_int = buf[pos] | (buf[pos + 1] << 8) | (buf[pos + 2] << 16)
                if signed and raw_int >= 0x800000:
                    raw_int -= 0x1000000
            else:
                raw_int = int.from_bytes(buf[pos:pos + sz], "little", signed=signed)
            pos += sz
            val_num: float | int = round(raw_int * factor, 6) if factor != 1.0 else raw_int
            if pkt_id is None and oid == 0x00 and isinstance(val_num, int):
                pkt_id = val_num
            append(BTHomeMeasurement(oid, name, "sensor", val_num, unit=unit))
        elif oid in (0xF0, 0xF1, 0xF2):
            skip = 2 if oid == 0xF0 else 4 if oid == 0xF1 else 3
            if pos + skip > n:
                raise BTHomeError(f"truncated BTHome metadata object 0x{oid:02x}")
            pos += skip
        else:
            # Unknown fixed-length object prevents framing further fields safely.
            break
    return tuple(out), pkt_id


def _decode_v1_objects(buf: bytes) -> tuple[tuple[BTHomeMeasurement, ...], int | None]:
    out: list[BTHomeMeasurement] = []
    append = out.append
    pkt_id: int | None = None
    pos, n = 0, len(buf)
    while pos < n:
        ctrl = buf[pos]
        pos += 1
        ln = ctrl & 0x1F
        dtype = (ctrl >> 5) & 0x07
        if ln < 1 or pos + ln > n:
            raise BTHomeError("malformed BTHome v1 element")
        oid = buf[pos]
        raw = buf[pos + 1:pos + ln]
        pos += ln
        bname = _BINARY_SPECS.get(oid)
        if bname is not None:
            val_b = any(raw) if raw else False
            append(BTHomeMeasurement(oid, bname, "binary", val_b))
            continue
        if oid == 0x3A and raw:
            ev_name = _BUTTON_EVENTS.get(raw[0])
            if ev_name and ev_name != "none":
                append(BTHomeMeasurement(oid, "button", "event", ev_name, args={"event_type": ev_name}))
            continue
        if dtype == 0:
            raw_v: Any = int.from_bytes(raw, "little", signed=False)
        elif dtype == 1:
            raw_v = int.from_bytes(raw, "little", signed=True)
        elif dtype == 2 and len(raw) in (2, 4):
            raw_v = _F32_LE.unpack_from(raw, 0)[0] if len(raw) == 4 else _F16_LE.unpack_from(raw, 0)[0]
            if not math.isfinite(raw_v):
                raise BTHomeError("non-finite float in BTHome v1 payload")
        elif dtype == 3:
            raw_v = raw.decode("utf-8", "replace")
        else:
            raw_v = raw.hex()
        nspec = _NUMERIC_SPECS.get(oid)
        if nspec is not None and isinstance(raw_v, (int, float)):
            name, _sz, _signed, factor, unit = nspec
            scaled = round(raw_v * factor, 6) if factor != 1.0 else raw_v
            if pkt_id is None and oid == 0x00 and isinstance(scaled, int):
                pkt_id = scaled
            append(BTHomeMeasurement(oid, name, "sensor", scaled, unit=unit))
        else:
            if pkt_id is None and oid == 0x00 and isinstance(raw_v, int):
                pkt_id = raw_v
            append(BTHomeMeasurement(oid, f"obj_{oid:02x}", "sensor", raw_v))
    return tuple(out), pkt_id


def parse_bthome(
    uuid16: int,
    payload: bytes,
    *,
    mac: str = "",
    bindkey: bytes | None = None,
) -> BTHomeFrame:
    """Parse a BTHome v1 (`0x181C`/`0x181E`) or v2 (`0xFCD2`) service data payload."""
    if (
        _NATIVE_BTHOME_PARSE is not None
        and _NATIVE_AES_CCM_DECRYPT is not None
        and sys.modules.get("cryptography.hazmat.primitives.ciphers.aead", True) is not None
    ):
        if isinstance(uuid16, bool) or not isinstance(uuid16, int) or not (0 <= uuid16 <= 0xFFFF):
            raise BTHomeError(f"unknown BTHome service UUID {uuid16!r}")
        try:
            ver, clean_mac, enc, trig, pkt_id, cnt, meas_raw = _NATIVE_BTHOME_PARSE(
                int(uuid16),
                _as_byteslike(payload),
                mac,
                _as_byteslike(bindkey) if bindkey is not None else None,
            )
        except Exception as exc:
            raise BTHomeError(str(exc)) from exc
        meas = tuple(
            BTHomeMeasurement(
                oid,
                name,
                kind,
                val,
                unit=unit,
                args=(
                    None
                    if kind != "event"
                    else ({"event_type": val} if steps is None else {"event_type": val, "steps": steps})
                ),
            )
            for oid, name, kind, val, unit, steps in meas_raw
        )
        return BTHomeFrame(ver, clean_mac, enc, trig, pkt_id, cnt, meas)
    payload = payload if type(payload) is bytes else bytes(payload)
    if len(payload) < 2:
        raise BTHomeError("empty BTHome payload")
    clean_mac, mac_be = resolve_mac_be(mac)

    if uuid16 == BTHOME_V2_UUID16:
        dev_info = payload[0]
        version = (dev_info >> 5) & 0x07
        if version != 2:
            raise BTHomeError(f"unsupported BTHome version {version}")
        if dev_info & 0x02:
            raise BTHomeError("reserved BTHome v2 device info bit 1 is set")
        encrypted = bool(dev_info & 0x01)
        trigger_based = bool(dev_info & 0x04)
        idx = 1
        counter: int | None = None
        if encrypted:
            if bindkey is None:
                raise BTHomeError("encrypted BTHome frame requires bindkey")
            if not mac_be:
                raise BTHomeError(f"BTHome encrypted frame requires a valid MAC address: {clean_mac!r}")
            if len(payload) - idx < 9:
                raise BTHomeError("truncated encrypted BTHome v2 payload")
            counter = _U32_LE.unpack_from(payload, len(payload) - 8)[0]
            nonce = _NONCE_V2_FULL.pack(mac_be, BTHOME_V2_UUID16, dev_info, counter)
            obj_bytes = _decrypt_ccm_parts(nonce, payload[idx:-8], payload[-4:], bindkey)
        else:
            obj_bytes = payload[idx:]
        meas, pkt_id = _decode_v2_objects(obj_bytes)
        return BTHomeFrame(2, clean_mac, encrypted, trigger_based, pkt_id, counter, meas)

    if uuid16 in (BTHOME_V1_UUID16, BTHOME_V1_ENC_UUID16):
        encrypted = uuid16 == BTHOME_V1_ENC_UUID16
        counter = None
        if encrypted:
            if bindkey is None:
                raise BTHomeError("encrypted BTHome v1 frame requires bindkey")
            if not mac_be:
                raise BTHomeError(f"BTHome encrypted frame requires a valid MAC address: {clean_mac!r}")
            if len(payload) < 9:
                raise BTHomeError("truncated encrypted BTHome v1 payload")
            counter = _U32_LE.unpack_from(payload, len(payload) - 8)[0]
            nonce = _NONCE_V1_FULL.pack(mac_be, uuid16, counter)
            obj_bytes = _decrypt_ccm_parts(nonce, payload[:-8], payload[-4:], bindkey)
        else:
            obj_bytes = payload
        meas, pkt_id = _decode_v1_objects(obj_bytes)
        return BTHomeFrame(1, clean_mac, encrypted, False, pkt_id, counter, meas)

    raise BTHomeError(f"unknown BTHome service UUID 0x{uuid16:04x}")


def bthome_to_updates(
    did: str,
    frame: BTHomeFrame,
    source: TransportKind = TransportKind.BLE,
) -> tuple[list[PropValue], list[Event]]:
    """Convert a parsed :class:`BTHomeFrame` into UniHome PropValues and Events."""
    props: list[PropValue] = []
    events: list[Event] = []
    for m in frame.measurements:
        if m.obj_id == 0x00:
            continue
        if m.kind == "event":
            events.append(Event(did, SIID_EVENT, m.obj_id, [m.args or {"event_type": m.value}], source=source))
        elif m.kind == "binary":
            props.append(PropValue(PropKey(did, SIID_BINARY, m.obj_id), bool(m.value), source=source))
        else:
            props.append(PropValue(PropKey(did, SIID_NUMERIC, m.obj_id), m.value, source=source))
    return props, events
