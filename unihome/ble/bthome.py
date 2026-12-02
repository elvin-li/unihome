"""BTHome v1 (0x181C/0x181E) and v2 (0xFCD2) BLE advertisement decoder."""
from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Any

from unihome.core.types import Event, PropKey, PropValue, TransportKind

from .mibeacon import is_mac, normalize_mac

BTHOME_V2_UUID16 = 0xFCD2
BTHOME_V2_UUID128 = "0000fcd2-0000-1000-8000-00805f9b34fb"
BTHOME_V1_UUID16 = 0x181C
BTHOME_V1_UUID128 = "0000181c-0000-1000-8000-00805f9b34fb"
BTHOME_V1_ENC_UUID16 = 0x181E
BTHOME_V1_ENC_UUID128 = "0000181e-0000-1000-8000-00805f9b34fb"

BTHOME_UUID16S: frozenset[int] = frozenset({
    BTHOME_V2_UUID16,
    BTHOME_V1_UUID16,
    BTHOME_V1_ENC_UUID16,
})
BTHOME_UUID128_TO_16: dict[str, int] = {
    BTHOME_V2_UUID128: BTHOME_V2_UUID16,
    BTHOME_V1_UUID128: BTHOME_V1_UUID16,
    BTHOME_V1_ENC_UUID128: BTHOME_V1_ENC_UUID16,
}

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


def _decrypt_ccm(nonce: bytes, ciphertext_and_tag: bytes, key: bytes) -> bytes:
    if len(key) != 16:
        raise BTHomeError(f"BTHome encryption requires 16-byte key, got {len(key)}")
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESCCM
    except ImportError as exc:
        raise BTHomeError("cryptography library unavailable") from exc
    try:
        return AESCCM(key, tag_length=4).decrypt(nonce, ciphertext_and_tag, None)
    except Exception as exc:
        raise BTHomeError("BTHome decryption failed") from exc


def _mac_bytes_be(mac: str) -> bytes:
    if not mac or not is_mac(mac):
        raise BTHomeError(f"valid MAC address required for encrypted BTHome: {mac!r}")
    return bytes.fromhex(normalize_mac(mac).replace(":", ""))


def _decode_v2_objects(buf: bytes) -> list[BTHomeMeasurement]:
    out: list[BTHomeMeasurement] = []
    pos, n = 0, len(buf)
    while pos < n:
        oid = buf[pos]
        pos += 1
        if oid in _BINARY_SPECS:
            if pos >= n:
                raise BTHomeError("truncated binary object")
            out.append(BTHomeMeasurement(oid, _BINARY_SPECS[oid], "binary", bool(buf[pos])))
            pos += 1
        elif oid == 0x3A:
            if pos >= n:
                raise BTHomeError("truncated button event")
            ev_val = buf[pos]
            pos += 1
            ev_name = _BUTTON_EVENTS.get(ev_val)
            if ev_name and ev_name != "none":
                out.append(BTHomeMeasurement(oid, "button", "event", ev_name, args={"event_type": ev_name}))
        elif oid == 0x3C:
            if pos + 2 > n:
                raise BTHomeError("truncated dimmer event")
            ev_code, steps = buf[pos], buf[pos + 1]
            pos += 2
            ev_name = _DIMMER_EVENTS.get(ev_code)
            if ev_name and ev_name != "none":
                out.append(BTHomeMeasurement(oid, "dimmer", "event", ev_name, args={"event_type": ev_name, "steps": steps}))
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
            out.append(BTHomeMeasurement(oid, "text" if oid == 0x53 else "raw", "sensor", val))
        elif oid in _NUMERIC_SPECS:
            name, sz, signed, factor, unit = _NUMERIC_SPECS[oid]
            if pos + sz > n:
                raise BTHomeError(f"truncated BTHome object 0x{oid:02x}")
            raw_int = int.from_bytes(buf[pos:pos + sz], "little", signed=signed)
            pos += sz
            val_num: float | int = round(raw_int * factor, 6) if factor != 1.0 else raw_int
            if factor != 1.0 and isinstance(val_num, float) and val_num.is_integer():
                val_num = round(val_num, 2)
            out.append(BTHomeMeasurement(oid, name, "sensor", val_num, unit=unit))
        else:
            # Unknown fixed-length object prevents framing further fields safely.
            break
    return out


def _decode_v1_objects(buf: bytes) -> list[BTHomeMeasurement]:
    out: list[BTHomeMeasurement] = []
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
        if oid in _BINARY_SPECS:
            val_b = bool(int.from_bytes(raw, "little")) if raw else False
            out.append(BTHomeMeasurement(oid, _BINARY_SPECS[oid], "binary", val_b))
            continue
        if oid == 0x3A and raw:
            ev_name = _BUTTON_EVENTS.get(raw[0])
            if ev_name and ev_name != "none":
                out.append(BTHomeMeasurement(oid, "button", "event", ev_name, args={"event_type": ev_name}))
            continue
        if dtype == 0:
            raw_v: Any = int.from_bytes(raw, "little", signed=False)
        elif dtype == 1:
            raw_v = int.from_bytes(raw, "little", signed=True)
        elif dtype == 2 and len(raw) in (2, 4):
            raw_v = struct.unpack("<f", raw)[0] if len(raw) == 4 else struct.unpack("<e", raw)[0]
        elif dtype == 3:
            raw_v = raw.decode("utf-8", "replace")
        else:
            raw_v = raw.hex()
        if oid in _NUMERIC_SPECS and isinstance(raw_v, (int, float)):
            name, _sz, _signed, factor, unit = _NUMERIC_SPECS[oid]
            scaled = round(raw_v * factor, 6) if factor != 1.0 else raw_v
            out.append(BTHomeMeasurement(oid, name, "sensor", scaled, unit=unit))
        else:
            out.append(BTHomeMeasurement(oid, f"obj_{oid:02x}", "sensor", raw_v))
    return out


def parse_bthome(
    uuid16: int,
    payload: bytes,
    *,
    mac: str = "",
    bindkey: bytes | None = None,
) -> BTHomeFrame:
    """Parse a BTHome v1 (`0x181C`/`0x181E`) or v2 (`0xFCD2`) service data payload."""
    if len(payload) < 2:
        raise BTHomeError("empty BTHome payload")
    clean_mac = normalize_mac(mac) if (mac and is_mac(mac)) else ""

    if uuid16 == BTHOME_V2_UUID16:
        dev_info = payload[0]
        version = (dev_info >> 5) & 0x07
        if version != 2:
            raise BTHomeError(f"unsupported BTHome version {version}")
        encrypted = bool(dev_info & 0x01)
        has_mac = bool(dev_info & 0x02)
        trigger_based = bool(dev_info & 0x04)
        idx = 1
        if has_mac:
            if len(payload) < 7:
                raise BTHomeError("truncated BTHome MAC")
            clean_mac = ":".join(f"{b:02X}" for b in reversed(payload[1:7]))
            idx = 7
        counter: int | None = None
        if encrypted:
            if bindkey is None:
                raise BTHomeError("encrypted BTHome frame requires bindkey")
            if len(payload) - idx < 9:
                raise BTHomeError("truncated encrypted BTHome v2 payload")
            ciphertext = payload[idx:-8]
            cnt_bytes = payload[-8:-4]
            mic = payload[-4:]
            counter = int.from_bytes(cnt_bytes, "little")
            nonce = _mac_bytes_be(clean_mac) + struct.pack("<HB", BTHOME_V2_UUID16, dev_info) + cnt_bytes
            obj_bytes = _decrypt_ccm(nonce, ciphertext + mic, bindkey)
        else:
            obj_bytes = payload[idx:]
        meas = tuple(_decode_v2_objects(obj_bytes))
        pkt_id = next((int(m.value) for m in meas if m.obj_id == 0x00 and isinstance(m.value, int)), None)
        return BTHomeFrame(2, clean_mac, encrypted, trigger_based, pkt_id, counter, meas)

    if uuid16 in (BTHOME_V1_UUID16, BTHOME_V1_ENC_UUID16):
        encrypted = uuid16 == BTHOME_V1_ENC_UUID16
        counter = None
        if encrypted:
            if bindkey is None:
                raise BTHomeError("encrypted BTHome v1 frame requires bindkey")
            if len(payload) < 9:
                raise BTHomeError("truncated encrypted BTHome v1 payload")
            ciphertext = payload[:-8]
            cnt_bytes = payload[-8:-4]
            mic = payload[-4:]
            counter = int.from_bytes(cnt_bytes, "little")
            nonce = _mac_bytes_be(clean_mac) + struct.pack("<H", uuid16) + cnt_bytes
            obj_bytes = _decrypt_ccm(nonce, ciphertext + mic, bindkey)
        else:
            obj_bytes = payload
        meas = tuple(_decode_v1_objects(obj_bytes))
        pkt_id = next((int(m.value) for m in meas if m.obj_id == 0x00 and isinstance(m.value, int)), None)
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
