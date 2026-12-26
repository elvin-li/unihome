"""Raw BLE advertisement parsing and ESPHome Bluetooth proxy message decoding.

Only the pieces UniHome needs: LTV (length/type/value) AD structures with
16-bit service data, local name and the SIG Mesh AD types, plus a minimal
protobuf reader for the ESPHome native API advertisement messages.

ESPHome message ids handled by :func:`parse_esphome_message`:

* 67 ``BluetoothLEAdvertisementResponse`` (legacy, pre-parsed service data)
* 93 ``BluetoothLERawAdvertisementsResponse`` (batched raw AD bytes)
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from unihome.core.native import get_native_core

_CORE = get_native_core()
_HAS_RELEVANT_BLE_AD = _CORE.has_relevant_ble_ad
_PARSE_BLE_AD_LTV = _CORE.parse_ble_ad_ltv
_DECODE_ESPHOME_RAW_ADVS = _CORE.decode_esphome_raw_advs

AD_SERVICE_DATA_16 = 0x16
AD_UUID16_INCOMPLETE = 0x02
AD_UUID16_COMPLETE = 0x03
AD_COMPLETE_NAME = 0x09
AD_SHORT_NAME = 0x08
AD_MESH_MESSAGE = 0x2A
AD_MESH_BEACON = 0x2B
AD_MANUFACTURER_DATA = 0xFF

QINGPING_UUID16 = 0xFDCD
ATC_PVVX_UUID16 = 0x181A
SWITCHBOT_UUID16 = 0xFD3D
MFR_SWITCHBOT = 0x0969
MFR_XIAOMI = 0x038F

_RELEVANT_SVC_UUID16 = frozenset({
    0xFE95, 0x1828, 0x1827, 0xFCD2, 0x181C, 0x181E,
    QINGPING_UUID16, ATC_PVVX_UUID16, SWITCHBOT_UUID16,
})
_RELEVANT_LIST_UUID16 = frozenset({0x1828, 0x1827, 0xFE95})
_KNOWN_UUID_STR_TO_16: dict[str, int] = {
    k: u16
    for u16 in _RELEVANT_SVC_UUID16
    for hx in (f"{u16:04x}", f"{u16:04X}")
    for k in (hx, f"0000{hx}-0000-1000-8000-00805f9b34fb", f"0000{hx}-0000-1000-8000-00805F9B34FB")
}

ESPHOME_MSG_LE_ADV = 67
ESPHOME_MSG_LE_RAW_ADVS = 93

_U16_LE = struct.Struct("<H")
_U32_LE = struct.Struct("<I")
_U64_LE = struct.Struct("<Q")


@dataclass(slots=True)
class Advertisement:
    mac: str                                  # upper case, colon separated
    rssi: int
    address_type: int = 0
    name: str = ""
    service_data: dict[int, bytes] = field(default_factory=dict)  # uuid16 -> data
    manufacturer_data: dict[int, bytes] = field(default_factory=dict)  # company_id -> data
    mesh_messages: list[bytes] = field(default_factory=list)      # AD type 0x2A
    mesh_beacons: list[bytes] = field(default_factory=list)       # AD type 0x2B
    source_node: str = ""
    rx_mono: float = 0.0

    @property
    def mibeacon(self) -> bytes | None:
        return self.service_data.get(0xFE95)

    @property
    def mesh_proxy(self) -> bytes | None:
        return self.service_data.get(0x1828)

    @property
    def bthome_v2(self) -> bytes | None:
        return self.service_data.get(0xFCD2)


@lru_cache(maxsize=512)
def mac_from_int(address: int) -> str:
    return int(address).to_bytes(6, "big").hex(":").upper()


def _as_byteslike(raw: bytes | bytearray | memoryview) -> bytes | bytearray | memoryview:
    return raw if isinstance(raw, (bytes, bytearray, memoryview)) else bytes(raw)


def has_relevant_ble_ad(raw: bytes | bytearray | memoryview) -> bool:
    """Zero-copy LTV scan delegated to Rust ``unihome_core.has_relevant_ble_ad``."""
    return bool(_HAS_RELEVANT_BLE_AD(_as_byteslike(raw)))


def parse_ad_structures(
    mac: str,
    rssi: int,
    raw: bytes,
    address_type: int = 0,
    *,
    source_node: str = "",
    rx_mono: float = 0.0,
) -> Advertisement:
    """Parse LTV structures via Rust ``unihome_core.parse_ble_ad_ltv``."""
    name, svc, mfr, mesh_msgs, mesh_bcns, _ = _PARSE_BLE_AD_LTV(_as_byteslike(raw))
    return Advertisement(
        mac=mac if mac.isupper() else mac.upper(),
        rssi=int(rssi),
        address_type=address_type,
        name=name,
        service_data=svc,
        manufacturer_data=mfr,
        mesh_messages=mesh_msgs,
        mesh_beacons=mesh_bcns,
        source_node=source_node,
        rx_mono=rx_mono,
    )


def parse_relevant_ad_structures(
    mac: str | int,
    rssi: int,
    raw: bytes,
    address_type: int = 0,
    *,
    source_node: str = "",
    rx_mono: float = 0.0,
) -> Advertisement | None:
    """Single-pass LTV parser returning ``None`` unless MiBeacon, BTHome, SwitchBot, or SIG Mesh AD data is present."""
    raw_b = _as_byteslike(raw)
    if not _HAS_RELEVANT_BLE_AD(raw_b):
        return None
    name, svc, mfr, mesh_msgs, mesh_bcns, _ = _PARSE_BLE_AD_LTV(raw_b)
    mac_str = mac_from_int(mac) if isinstance(mac, int) else (mac if mac.isupper() else mac.upper())
    return Advertisement(
        mac=mac_str,
        rssi=int(rssi),
        address_type=address_type,
        name=name,
        service_data=svc,
        manufacturer_data=mfr,
        mesh_messages=mesh_msgs,
        mesh_beacons=mesh_bcns,
        source_node=source_node,
        rx_mono=rx_mono,
    )


def build_ad_structure(ad_type: int, value: bytes) -> bytes:
    val_b = value if type(value) is bytes else bytes(value)
    return bytes([len(val_b) + 1, ad_type]) + val_b


def build_service_data_ad(uuid16: int, data: bytes) -> bytes:
    data_b = data if type(data) is bytes else bytes(data)
    return build_ad_structure(AD_SERVICE_DATA_16, _U16_LE.pack(uuid16) + data_b)


# ---- minimal protobuf -------------------------------------------------------

def _varint(buf: bytes, pos: int) -> tuple[int, int]:
    shift = val = 0
    while True:
        if pos >= len(buf) or shift > 63:
            raise ValueError("bad varint")
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not b & 0x80:
            return val, pos
        shift += 7


def iter_fields(buf: bytes):
    """Yield ``(field_number, wire_type, value)``; value is int or bytes."""
    pos = 0
    while pos < len(buf):
        key, pos = _varint(buf, pos)
        num, wt = key >> 3, key & 7
        if wt == 0:
            val, pos = _varint(buf, pos)
        elif wt == 2:
            ln, pos = _varint(buf, pos)
            if pos + ln > len(buf):
                raise ValueError("truncated field")
            val, pos = buf[pos:pos + ln], pos + ln
        elif wt == 5:
            if pos + 4 > len(buf):
                raise ValueError("truncated field")
            val, pos = _U32_LE.unpack_from(buf, pos)[0], pos + 4
        elif wt == 1:
            if pos + 8 > len(buf):
                raise ValueError("truncated field")
            val, pos = _U64_LE.unpack_from(buf, pos)[0], pos + 8
        else:
            raise ValueError("unsupported wire type")
        yield num, wt, val


def _zigzag(v: int) -> int:
    return (v >> 1) ^ -(v & 1)


def _put_varint(v: int) -> bytes:
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def pb_varint(num: int, v: int) -> bytes:
    return _put_varint(num << 3) + _put_varint(v)


def pb_bytes(num: int, b: bytes) -> bytes:
    b_raw = b if type(b) is bytes else bytes(b)
    return _put_varint(num << 3 | 2) + _put_varint(len(b_raw)) + b_raw


def _parse_raw_adv(
    buf: bytes,
    *,
    source_node: str = "",
    rx_mono: float = 0.0,
    relevant_only: bool = False,
) -> Advertisement | None:
    addr, rssi, atype, data = 0, -75, 0, b""
    for num, wt, val in iter_fields(buf):
        if num == 1 and wt == 0:
            addr = int(val)
        elif num == 2 and wt == 0:
            rssi = _zigzag(int(val))
        elif num == 3 and wt == 0:
            atype = int(val)
        elif num == 4 and wt == 2:
            data = val if type(val) is bytes else bytes(val)
    if not addr or addr >> 48:   # 0 = absent; a BLE address is 48 bits
        return None
    if relevant_only and not has_relevant_ble_ad(data):
        return None
    return parse_ad_structures(
        mac_from_int(addr), rssi, data, atype, source_node=source_node, rx_mono=rx_mono
    )


def uuid_to_u16(text: Any) -> int | None:
    """Convert a 16-bit/128-bit Bluetooth UUID string or integer to uint16."""
    if isinstance(text, int) and not isinstance(text, bool):
        return text if 0 <= text <= 0xFFFF else None
    if not isinstance(text, str):
        text = str(text)
    hit = _KNOWN_UUID_STR_TO_16.get(text)
    if hit is not None:
        return hit
    t = text.lower().strip()
    hit = _KNOWN_UUID_STR_TO_16.get(t)
    if hit is not None:
        return hit
    try:
        if len(t) == 4 and all(c in "0123456789abcdefABCDEF" for c in t):
            return int(t, 16)
        if len(t) == 36 and t.startswith("0000") and t.endswith("-0000-1000-8000-00805f9b34fb"):
            h = t[4:8]
            if all(c in "0123456789abcdefABCDEF" for c in h):
                return int(h, 16)
    except ValueError:
        return None
    return None


_uuid_to_u16 = uuid_to_u16


def _parse_legacy_adv(
    buf: bytes,
    *,
    source_node: str = "",
    rx_mono: float = 0.0,
    relevant_only: bool = False,
) -> Advertisement | None:
    addr, rssi, atype, name = 0, -75, 0, b""
    service_data: dict[int, bytes] = {}
    manufacturer_data: dict[int, bytes] = {}
    for num, wt, val in iter_fields(buf):
        if num == 1 and wt == 0:
            addr = int(val)
        elif num == 2 and wt == 2:
            name = bytes(val)
        elif num == 3 and wt == 0:
            rssi = _zigzag(int(val))
        elif num in (5, 6) and wt == 2:
            uuid, data, legacy = "", b"", bytearray()
            for n2, w2, v2 in iter_fields(bytes(val)):
                if n2 == 1 and w2 == 2:
                    uuid = bytes(v2).decode("ascii", "replace")
                elif n2 == 2 and w2 == 0:
                    legacy.append(int(v2) & 0xFF)
                elif n2 == 3 and w2 == 2:
                    data = bytes(v2)
            u16 = _uuid_to_u16(uuid)
            if u16 is not None:
                payload_bytes = data or bytes(legacy)
                if num == 5:
                    service_data[u16] = payload_bytes
                else:
                    manufacturer_data[u16] = payload_bytes
        elif num == 7 and wt == 0:
            atype = int(val)
    if not addr or addr >> 48:   # 0 = absent; a BLE address is 48 bits
        return None
    if relevant_only:
        x_mfr = manufacturer_data.get(MFR_XIAOMI)
        has_rel = MFR_SWITCHBOT in manufacturer_data or (
            x_mfr is not None
            and len(x_mfr) >= 11
            and bool(x_mfr[0] & 0x10)
            and 2 <= ((x_mfr[1] >> 4) & 0x0F) <= 5
        )
        if not has_rel:
            for k in service_data:
                if k in _RELEVANT_SVC_UUID16:
                    has_rel = True
                    break
        if not has_rel:
            return None
    return Advertisement(
        mac=mac_from_int(addr),
        rssi=rssi,
        address_type=atype,
        name=name.decode("utf-8", "replace"),
        service_data=service_data,
        manufacturer_data=manufacturer_data,
        source_node=source_node,
        rx_mono=rx_mono,
    )


def parse_esphome_message(
    msg_type: int,
    payload: bytes,
    *,
    source_node: str = "",
    rx_mono: float = 0.0,
    relevant_only: bool = False,
) -> list[Advertisement]:
    """Decode an ESPHome advertisement message payload. Bad input returns ``[]``."""
    try:
        if msg_type == ESPHOME_MSG_LE_RAW_ADVS:
            raw_payload = _as_byteslike(payload)
            return [
                parse_ad_structures(
                    mac_from_int(addr),
                    rssi,
                    raw_bytes,
                    atype,
                    source_node=source_node,
                    rx_mono=rx_mono,
                )
                for addr, rssi, atype, raw_bytes in _DECODE_ESPHOME_RAW_ADVS(
                    raw_payload, relevant_only
                )
            ]
        if msg_type == ESPHOME_MSG_LE_ADV:
            adv = _parse_legacy_adv(
                payload,
                source_node=source_node,
                rx_mono=rx_mono,
                relevant_only=relevant_only,
            )
            return [adv] if adv is not None else []
    except (ValueError, struct.error):
        return []
    return []


def build_esphome_raw_advs(items: list[tuple[str, int, bytes]]) -> bytes:
    """Encode a message 93 payload from ``(mac, rssi, raw_ad)`` tuples (test helper)."""
    parts: list[bytes] = []
    for mac, rssi, raw in items:
        addr = int(mac.replace(":", ""), 16)
        zz = (rssi << 1) ^ (rssi >> 63)
        item = pb_varint(1, addr) + pb_varint(2, zz) + pb_varint(3, 0) + pb_bytes(4, raw)
        parts.append(pb_bytes(1, item))
    return b"".join(parts)
